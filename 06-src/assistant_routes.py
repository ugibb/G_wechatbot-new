"""微信助手 WebUI：页面与 JSON 接口。

约定：所有接口返回 {"ok": true, ...} 或 {"ok": false, "error": "..."}。
数据来源只有两个：assistant_store（机器人进程实时写入）与项目里的真实文件
（config.py / prompts / HistoryProfiles / CoreMemory / logs）。
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

import psutil
from flask import jsonify, render_template, request, send_from_directory

import assistant_store as store

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR.parent / "05-log" / "logs"
PROMPTS_DIR = BASE_DIR / "assets" / "prompts"

LOG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) - (\w+) - (.*)$")

# 人设文件要求的固定骨架：只有「输出示例」用 \ 分隔短句，其余正常成文。
PROMPT_TEMPLATE = (
    "\n请严格按照以下格式生成提示词（仅参考以下格式，将...替换为合适的内容，不要输出其他多余内容）。"
    "\n注意：仅在<# 输出示例>部分需要输出以'\\'进行分隔的短句，且不输出逗号和句号，其它部分应当正常输出。"
    "\n\n# 任务"
    "\n你需要扮演指定角色，根据角色的经历，模仿她的语气进行线上的日常对话。"
    "\n\n# 角色"
    "\n你将扮演...。"
    "\n\n# 外表"
    "\n...。"
    "\n\n# 经历"
    "\n...。"
    "\n\n# 性格"
    "\n...。"
    "\n# 输出示例"
    "\n...\\...\\..."
    "\n...\\..."
    "\n\n# 喜好"
    "\n...。\n"
)


# ---------------------------------------------------------------- 小工具

def _ce():
    """取正在运行的那份 config_editor 模块。

    start_webui.bat 是直接 `python config_editor.py` 启动的，Flask 应用和它的
    bot_process / current_bot_pid / 守护线程都挂在 `__main__` 上；此处再
    `import config_editor` 会加载出第二份模块，两份状态互不可见——页面起的
    机器人守护线程不认识（崩溃后不拉起），页面停止也清不掉守护线程的句柄
    （被当成意外退出，反复拉起抢不到单实例锁的重复进程）。
    """
    main = sys.modules.get("__main__")
    if main is not None and hasattr(main, "bot_process"):
        return main
    import config_editor
    return config_editor


def _cfg() -> dict:
    try:
        return _ce().parse_config()
    except Exception:
        return {}


def _body() -> dict:
    return request.get_json(silent=True) or {}


def _ok(**kw):
    return jsonify({"ok": True, **kw})


def _err(msg: str, code: int = 400):
    return jsonify({"ok": False, "error": str(msg)}), code


def _today_start() -> int:
    now = time.localtime()
    return int(time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1)))


def _account() -> dict:
    return {
        "name": str(store.get_setting("account_name", "") or ""),
        "wxid": str(store.get_setting("account_wxid", "") or ""),
    }


def _bot_reminders() -> list[dict]:
    """读取机器人自己保存的提醒（recurring_reminders.json），只读展示。"""
    try:
        rows = json.loads((BASE_DIR / "data" / "recurring_reminders.json").read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(rows, list):
        return []
    out = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("content"):
            continue
        out.append({
            "reminder_type": str(r.get("reminder_type") or ""),
            "user_id": str(r.get("user_id") or ""),
            "content": str(r.get("content") or ""),
            "target_datetime_str": str(r.get("target_datetime_str") or ""),
            "time_str": str(r.get("time_str") or ""),
        })
    return out


def _listen_pairs() -> list[list[str]]:
    """config.py 里的 LISTEN_LIST，统一成 [[昵称, 人设], ...]。"""
    out = []
    for e in (_cfg().get("LISTEN_LIST") or []):
        if isinstance(e, (list, tuple)) and e:
            out.append([str(e[0]), str(e[1] if len(e) > 1 and e[1] else e[0])])
    return out


def _default_persona(pairs: list[list[str]]) -> str:
    """新联系人默认用哪个人设：优先跟现有监听列表里用得最多的那个。"""
    if pairs:
        counts: dict[str, int] = {}
        for _, persona in pairs:
            counts[persona] = counts.get(persona, 0) + 1
        return max(counts, key=lambda k: (counts[k], k))
    files = sorted(PROMPTS_DIR.glob("*.md")) if PROMPTS_DIR.exists() else []
    return files[0].stem if files else "默认"


def _ensure_listening(chat: str) -> dict:
    """把联系人加进 LISTEN_LIST；机器人运行中会自动补加监听，不用重启。"""
    pairs = _listen_pairs()
    for pair in pairs:
        if pair[0] == chat:
            return {"listening": True, "persona": pair[1], "added": False}
    persona = _default_persona(pairs)
    pairs.append([chat, persona])
    _ce().update_config({"LISTEN_LIST": pairs})
    return {"listening": True, "persona": persona, "added": True}


def _drop_listening(chat: str) -> bool:
    """删联系人时同步移出监听列表，否则昵称失效会让机器人启动失败。"""
    pairs = _listen_pairs()
    rest = [p for p in pairs if p[0] != chat]
    if len(rest) == len(pairs):
        return False
    _ce().update_config({"LISTEN_LIST": rest})
    return True


def _bot_state() -> dict:
    hb = store.get_heartbeat() or {}
    state = {
        "alive": bool(hb.get("alive")),
        "pid": int(hb.get("pid") or 0),
        "last_ts": int(hb.get("ts") or 0),
        "started_ts": int(hb.get("started_ts") or 0),
        "wechat_version": str(hb.get("wechat_version") or ""),
    }
    try:
        ce = _ce()
        state["running"] = bool(ce.bot_process is not None and ce.bot_process.poll() is None) or state["alive"]
    except Exception:
        state["running"] = state["alive"]
    return state


def _kill_bot_fallback() -> None:
    """WebUI 丢失进程句柄时，按助手心跳记录的 PID 结束机器人。"""
    pid = int((store.get_heartbeat() or {}).get("pid") or 0)
    if not pid or not psutil.pid_exists(pid):
        return
    try:
        proc = psutil.Process(pid)
        parent = proc.parent()
        proc.terminate()
        proc.wait(timeout=5)
        if parent is not None and "bot.py" in " ".join(parent.cmdline() or []):
            parent.terminate()
    except Exception:
        pass


def _read_marks() -> dict:
    marks = store.get_setting("read_marks", {})
    return marks if isinstance(marks, dict) else {}


def _unread_map(convs: list[dict]) -> dict:
    marks = _read_marks()
    return store.unread_counts({c["chat_name"]: int(marks.get(c["chat_name"], 0)) for c in convs})


def _contact_names() -> list[str]:
    """通讯录名单：联系人表 + 有过消息的会话。"""
    names = [c.get("chat_name") for c in store.list_contacts(limit=1000)]
    names += [c.get("chat_name") for c in store.conversations(300)]
    out = []
    for n in names:
        n = str(n or "").strip()
        if n and n not in out:
            out.append(n)
    return out


def _reconcile_listening(chats: list[str] | None = None) -> list[str]:
    """在名单里就该监听：把缺失的会话补进 LISTEN_LIST，返回本次新增的昵称。

    跳过「影子旧名」：备注加了前缀（如 买菜-张三）后，旧名（张三）在
    消息史里仍然存在，若不跳过会把改名前的会话一次次塞回名单，监听添加永远失败。
    """
    pairs = _listen_pairs()
    known = {p[0] for p in pairs}
    missing = [c for c in (chats if chats is not None else _contact_names())
               if c not in known and not any(k != c and k.endswith(c) for k in known)]
    if not missing:
        return []
    persona = _default_persona(pairs)
    pairs.extend([[c, persona] for c in missing])
    _ce().update_config({"LISTEN_LIST": pairs})
    return missing


def _persona_name(chat: str) -> str:
    mapping = {}
    for entry in (_cfg().get("LISTEN_LIST") or []):
        if isinstance(entry, (list, tuple)) and entry:
            mapping[str(entry[0])] = str(entry[1] or entry[0])
    return mapping.get(chat, chat)


def _persona_text(chat: str) -> str:
    path = PROMPTS_DIR / f"{_persona_name(chat)}.md"
    if path.exists():
        try:
            return path.read_text(encoding="utf-8")
        except Exception:
            return ""
    return ""


def _call_model(system: str, user: str, timeout: int = 45) -> str:
    cfg = _cfg()
    key = str(cfg.get("DEEPSEEK_API_KEY") or "").strip()
    base = str(cfg.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").rstrip("/")
    model = str(cfg.get("MODEL") or "deepseek-chat")
    if not key:
        raise RuntimeError("未配置模型 API Key")
    import requests
    resp = requests.post(
        f"{base}/chat/completions",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": 0.7,
            "max_tokens": 600,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    return str(data["choices"][0]["message"]["content"] or "").strip()


def _all_contacts(chat_type: str | None = None, keyword: str = "") -> list[dict]:
    """联系人表 + 有消息但未建档的会话，合并成一份通讯录。"""
    rows = {c["chat_name"]: c for c in store.list_contacts(limit=1000)}
    for c in store.conversations(300):
        name = c["chat_name"]
        if name in rows:
            if not rows[name].get("last_ts"):
                rows[name]["last_ts"] = c.get("ts") or 0
            continue
        rows[name] = {
            "chat_name": name,
            "chat_type": c.get("chat_type") or "private",
            "wxid": "", "remark": "", "tags": [], "auto_reply": 1,
            "last_ts": c.get("ts") or 0, "profile": {},
            "msg_count": c.get("msg_count") or 0,
        }
    out = list(rows.values())
    if chat_type:
        out = [c for c in out if (c.get("chat_type") or "private") == chat_type]
    if keyword:
        kw = keyword.lower()
        out = [c for c in out
               if kw in str(c["chat_name"]).lower() or kw in str(c.get("remark") or "").lower()
               or kw in str(c.get("wxid") or "").lower()]
    out.sort(key=lambda c: -(int(c.get("last_ts") or 0)))
    return out


def _tail_lines(path: Path, max_bytes: int = 1_200_000) -> list[str]:
    if not path.exists():
        return []
    size = path.stat().st_size
    with open(path, "rb") as f:
        if size > max_bytes:
            f.seek(size - max_bytes)
        data = f.read()
    return data.decode("utf-8", errors="replace").splitlines()


def _read_log(name: str, limit: int = 300, level: str = "", keyword: str = "") -> list[dict]:
    out: list[dict] = []
    for line in _tail_lines(LOG_DIR / name):
        m = LOG_RE.match(line)
        if not m:
            if out:
                out[-1]["text"] += "\n" + line
            continue
        ts, lv, tx = m.groups()
        if level and lv != level:
            continue
        if keyword and keyword.lower() not in tx.lower():
            continue
        out.append({"ts": ts, "level": lv, "text": tx})
    return out[-limit:][::-1]


def register_assistant_routes(app):
    try:
        login_required = _ce().login_required
    except Exception:
        def login_required(f):
            return f

    # ------------------------------------------------------------ 页面与总览

    _ASSET_FILES = ("assistant.css", "assistant-extra.css", "assistant.js",
                    "assistant2.js", "assistant3.js", "assistant4.js")

    def _asset_v():
        # 静态资源按最大 mtime 做 cache-buster，改完文件刷新页面即生效
        try:
            return int(max(os.path.getmtime(
                os.path.join(app.static_folder, f)) for f in _ASSET_FILES))
        except OSError:
            return 0

    @app.route("/assistant")
    @login_required
    def assistant_page():
        return render_template("assistant.html", asset_v=_asset_v())

    @app.route("/assistant/api/overview")
    @login_required
    def api_overview():
        convs = store.conversations(200)
        unread = _unread_map(convs)
        return _ok(account=_account(), bot=_bot_state(),
                   todo_pending=store.count_todos("pending"),
                   unread_total=sum(unread.values()),
                   conv_count=len(convs))

    # ------------------------------------------------------------ 数据统计

    @app.route("/assistant/api/stats")
    @login_required
    def api_stats():
        rng = request.args.get("range", "week")
        if rng not in ("today", "week", "month"):
            rng = "week"
        s = store.stats(rng)
        s.update(store.metrics_extra(s["start_ts"]))
        s["todo"] = store.todo_metrics(s["start_ts"])
        return _ok(stats=s, account=_account(), bot=_bot_state())

    # ------------------------------------------------------------ 消息中心

    @app.route("/assistant/api/conversations")
    @login_required
    def api_conversations():
        convs = store.conversations(120)
        unread = _unread_map(convs)
        contacts = {c["chat_name"]: c for c in store.list_contacts(limit=1000)}
        out = []
        for c in convs:
            ct = contacts.get(c["chat_name"]) or {}
            out.append({
                "chat_name": c["chat_name"],
                "chat_type": ct.get("chat_type") or c.get("chat_type") or "private",
                "last_ts": int(c.get("ts") or 0),
                "last_content": c.get("content") or "",
                "last_direction": c.get("direction") or "in",
                "last_msg_type": c.get("msg_type") or "text",
                "msg_count": int(c.get("msg_count") or 0),
                "unread": int(unread.get(c["chat_name"], 0)),
                "auto_reply": int(ct.get("auto_reply", 1)),
                "remark": ct.get("remark") or "",
                "tags": ct.get("tags") or [],
            })
        return _ok(conversations=out)

    @app.route("/assistant/api/messages")
    @login_required
    def api_messages():
        chat = (request.args.get("chat") or "").strip()
        if not chat:
            return _err("缺少 chat 参数")
        limit = min(500, max(20, int(request.args.get("limit") or 200)))
        rows = store.list_messages(chat, limit=limit)[::-1]
        marks = _read_marks()
        if rows:
            marks[chat] = int(rows[-1]["id"])
            store.set_setting("read_marks", marks)
        return _ok(chat=chat, messages=[_light_msg(r) for r in rows],
                   contact=store.get_contact(chat) or {},
                   bot=_bot_state())

    @app.route("/assistant/api/message/<int:mid>")
    @login_required
    def api_message_detail(mid):
        row = store.get_message(mid)
        if not row:
            return _err("消息不存在", 404)
        return _ok(message=row)

    # 媒体重试：下载在机器人进程里做，WebUI 只往 outbox 投指令
    @app.route("/assistant/api/message/<int:mid>/media-retry", methods=["POST"])
    @login_required
    def api_message_media_retry(mid):
        row = store.get_message(mid)
        if not row:
            return _err("消息不存在", 404)
        kind = row.get("media_kind") or row.get("msg_type")
        try:
            meta = json.loads(row.get("media_meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        if row.get("media_path") and not (kind == "image" and meta.get("tier") != "original"):
            return _ok(status="done", message="媒体已归档")
        oid = store.create_outbox("retry_media",
                                  chat_name=row.get("chat_name") or "",
                                  payload={"mid": mid})
        return _ok(outbox_id=oid)

    # 媒体本体：下载后落在 04-output/media，这里按相对路径原样发给前端
    @app.route("/assistant/media/<path:rel>")
    @login_required
    def assistant_media(rel):
        root = store.MEDIA_DIR
        target = (root / rel).resolve()
        if not str(target).startswith(str(root.resolve()) + os.sep) or not target.is_file():
            return _err("文件不存在", 404)
        return send_from_directory(str(root), rel)

    @app.route("/assistant/api/read-all", methods=["POST"])
    @login_required
    def api_read_all():
        marks = _read_marks()
        for c in store.conversations(300):
            marks[c["chat_name"]] = int(c.get("id") or 0)
        store.set_setting("read_marks", marks)
        return _ok(count=len(marks))

    @app.route("/assistant/api/send", methods=["POST"])
    @login_required
    def api_send():
        b = _body()
        chat = str(b.get("chat_name") or "").strip()
        content = str(b.get("content") or "").strip()
        if not chat or not content:
            return _err("缺少联系人或内容")
        oid = store.create_outbox("send", chat_name=chat, payload={"content": content})
        return _ok(outbox_id=oid)

    @app.route("/assistant/api/outbox")
    @login_required
    def api_outbox():
        chat = (request.args.get("chat") or "").strip()
        rows = store.list_outbox(30)
        if chat:
            rows = [r for r in rows if r.get("chat_name") == chat]
        return _ok(items=rows[:10])

    @app.route("/assistant/api/suggest", methods=["POST"])
    @login_required
    def api_suggest():
        b = _body()
        chat = str(b.get("chat_name") or "").strip()
        if not chat:
            return _err("缺少联系人")
        rows = store.list_messages(chat, limit=12)[::-1]
        if not rows:
            return _err("该会话还没有消息记录")
        history = "\n".join(
            f"{'对方' if r['direction'] == 'in' else '我'}：{r['content']}" for r in rows)
        persona = _persona_text(chat)
        system = (persona.strip() + "\n\n" if persona.strip() else "") + (
            "你现在要替「我」回复微信好友。请只输出回复正文本身，不要解释、不要加引号、"
            "不要写「好的，这是回复：」之类的前缀，语气自然口语化，长度控制在 2-3 句。")
        try:
            text = _call_model(system, f"与「{chat}」的最近聊天记录：\n{history}\n\n请给出我下一条回复：")
        except Exception as e:
            return _err(f"生成建议失败：{e}", 500)
        if not text:
            return _err("模型没有返回内容", 500)
        return _ok(suggest=text)

    # ------------------------------------------------------------ 待办处理

    @app.route("/assistant/api/todos")
    @login_required
    def api_todos():
        status = request.args.get("status", "pending")
        if status == "pending":
            rows = store.list_todos("pending", 200)
        elif status == "ignored":
            rows = store.list_todos("ignored", 100)
        else:
            rows = []
            for st in ("passed", "edited", "sent", "sending"):
                rows += store.list_todos(st, 100)
            rows.sort(key=lambda r: -(int(r.get("decided_ts") or r.get("ts") or 0)))
            rows = rows[:150]
        return _ok(todos=rows,
                   counts={"pending": store.count_todos("pending"),
                           "passed": store.count_todos("passed"),
                           "edited": store.count_todos("edited"),
                           "sent": store.count_todos("sent"),
                           "ignored": store.count_todos("ignored")},
                   metrics=store.todo_metrics(_today_start()),
                   settings=store.effective_settings())

    @app.route("/assistant/api/todos/<int:tid>/decide", methods=["POST"])
    @login_required
    def api_todo_decide(tid):
        b = _body()
        action = str(b.get("action") or "")
        content = b.get("content")
        if action == "pass":
            status = "passed"
        elif action == "edit":
            status = "edited"
            if not str(content or "").strip():
                return _err("编辑后的内容不能为空")
        elif action == "ignore":
            status = "ignored"
        else:
            return _err("未知操作")
        todo = store.decide_todo(tid, status, str(content) if status == "edited" else None)
        if not todo:
            return _err("待办不存在", 404)
        if todo["status"] != status:
            return _err("该待办已被机器人取走，无法再修改", 409)
        return _ok(todo=todo)

    @app.route("/assistant/api/todos/batch", methods=["POST"])
    @login_required
    def api_todo_batch():
        action = str(_body().get("action") or "pass")
        if action not in ("pass", "ignore"):
            return _err("未知操作")
        target = "passed" if action == "pass" else "ignored"
        n = 0
        for row in store.list_todos("pending", 200):
            done = store.decide_todo(row["id"], target)
            if done and done["status"] == target:
                n += 1
        return _ok(count=n)

    # ------------------------------------------------------------ 机器人提醒（recurring_reminders.json）

    @app.route("/assistant/api/reminders")
    @login_required
    def api_reminders():
        cfg = _cfg()
        return _ok(reminders=_bot_reminders(), bot=_bot_state(),
                   voice_call=bool(cfg.get("USE_VOICE_CALL_FOR_REMINDERS")),
                   enabled=bool(cfg.get("ENABLE_REMINDERS")))

    @app.route("/assistant/api/reminders/voice", methods=["POST"])
    @login_required
    def api_reminder_voice():
        """提醒改用语音通话的开关（挂在提醒卡片上，不单独占一个配置页）。"""
        on = bool(_body().get("enabled"))
        try:
            _ce().update_config({"USE_VOICE_CALL_FOR_REMINDERS": on})
        except Exception as e:
            return _err(f"写入配置失败：{e}", 500)
        return _ok(voice_call=on, need_restart=True)

    @app.route("/assistant/api/reminders", methods=["POST"])
    @login_required
    def api_reminder_add():
        """新建提醒：走 outbox 交给机器人写内存列表，改完即时生效，不用重启。"""
        b = _body()
        user = str(b.get("user_id") or "").strip()
        content = str(b.get("content") or "").strip()
        rtype = str(b.get("reminder_type") or "one-off").strip()
        if not user:
            return _err("先选提醒发给谁")
        if not content:
            return _err("提醒内容不能为空")
        if rtype not in ("one-off", "recurring"):
            return _err("提醒类型只能是一次性或每日")
        when = {"reminder_type": rtype, "user_id": user, "content": content}
        if rtype == "recurring":
            ts = str(b.get("time_str") or "").strip()
            if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", ts):
                return _err("每日提醒时间要写成 HH:MM")
            when["time_str"] = ts
        else:
            ts = str(b.get("target_datetime_str") or "").strip()
            try:
                target = datetime.strptime(ts, "%Y-%m-%d %H:%M")
            except ValueError:
                return _err("提醒时间要写成 YYYY-MM-DD HH:MM")
            if target <= datetime.now():
                return _err("这个时间已经过了，换一个未来的时间")
            when["target_datetime_str"] = ts
        if not _bot_state().get("alive"):
            return _err("机器人没在运行，提醒要等机器人启动后才会写入")
        outbox_id = store.create_outbox("add_reminder", chat_name=user, payload={"reminder": when})
        return _ok(outbox_id=outbox_id, reminder=when)

    @app.route("/assistant/api/reminders/cancel", methods=["POST"])
    @login_required
    def api_reminder_cancel():
        match = _body().get("match")
        if not isinstance(match, dict) or not str(match.get("content") or "").strip():
            return _err("缺少提醒标识")
        return _ok(outbox_id=store.create_outbox("cancel_reminder", payload={"match": match}))

    # ------------------------------------------------------------ 通讯管理

    @app.route("/assistant/api/contacts")
    @login_required
    def api_contacts():
        ctype = request.args.get("type") or None
        keyword = (request.args.get("keyword") or "").strip()
        _reconcile_listening()          # 名单里的一律在监听，缺的补进 config.py
        rows = _all_contacts(ctype, keyword)
        return _ok(contacts=rows,
                   total=len(rows),
                   private=sum(1 for c in rows if (c.get("chat_type") or "private") == "private"),
                   group=sum(1 for c in rows if c.get("chat_type") == "group"),
                   bot=_bot_state())

    @app.route("/assistant/api/contacts", methods=["POST"])
    @login_required
    def api_contact_save():
        b = _body()
        name = str(b.get("chat_name") or "").strip()
        if not name:
            return _err("缺少联系人名称")
        cur = store.get_contact(name) or {}
        tags = b.get("tags")
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.replace("，", ",").split(",") if t.strip()]
        saved = store.save_contact(
            name,
            chat_type=b.get("chat_type") or cur.get("chat_type") or "private",
            wxid=b.get("wxid") if b.get("wxid") is not None else cur.get("wxid", ""),
            remark=b.get("remark") if b.get("remark") is not None else cur.get("remark", ""),
            tags=tags if tags is not None else cur.get("tags", []),
            auto_reply=int(b["auto_reply"]) if b.get("auto_reply") is not None
            else int(cur.get("auto_reply", 1)),
            reply_without_at=b["reply_without_at"] if b.get("reply_without_at") is not None
            else int(cur.get("reply_without_at", 0) or 0),
            profile=b.get("profile") if b.get("profile") is not None else cur.get("profile", {}),
        )
        # 在名单里就是监听：三种状态都进监听列表，区别只在要不要开口
        return _ok(contact=saved, listen=_ensure_listening(name))

    @app.route("/assistant/api/contacts/delete", methods=["POST"])
    @login_required
    def api_contact_delete():
        name = str(_body().get("chat_name") or "").strip()
        if not name:
            return _err("缺少联系人名称")
        store.delete_contact(name)
        return _ok(unlistened=_drop_listening(name))

    @app.route("/assistant/api/contacts/refresh", methods=["POST"])
    @login_required
    def api_contacts_refresh():
        return _ok(outbox_id=store.create_outbox("refresh_contacts"))

    # ------------------------------------------------------------ 客户档案

    @app.route("/assistant/api/profile")
    @login_required
    def api_profile():
        chat = (request.args.get("chat") or "").strip()
        if not chat:
            return _err("缺少 chat 参数")
        contact = store.get_contact(chat) or {
            "chat_name": chat, "chat_type": "private", "wxid": "", "remark": "",
            "tags": [], "auto_reply": 1, "profile": {}, "last_ts": 0,
        }
        msgs = store.list_messages(chat, limit=400)
        in_n = sum(1 for m in msgs if m["direction"] == "in")
        recent = sorted(msgs, key=lambda m: (m["ts"], m["id"]), reverse=True)[:20]
        todos = [t for t in store.list_todos("pending", 200) if t["chat_name"] == chat]
        return _ok(contact=contact,
                   stats={"in": in_n, "out": len(msgs) - in_n, "total": len(msgs),
                          "last_ts": int(max((m["ts"] for m in msgs), default=0)),
                          "pending_todos": len(todos)},
                   recent=[_light_msg(m) for m in recent])

    # ------------------------------------------------------------ 语音通话

    @app.route("/assistant/api/calls")
    @login_required
    def api_calls():
        cfg = _cfg()
        return _ok(calls=store.list_calls(100),
                   reminder={"enabled": bool(cfg.get("ENABLE_REMINDERS")),
                             "voice": bool(cfg.get("USE_VOICE_CALL_FOR_REMINDERS"))},
                   note="微信语音通话无法被程序录音或读取，所以这里只会有机器人主动拨出的提醒通话；"
                        "如果以后接入通话记录，会自动出现在下方列表。")

    # ------------------------------------------------------------ 人设管理

    @app.route("/assistant/api/personas")
    @login_required
    def api_personas():
        cfg = _cfg()
        listen = []
        for entry in (cfg.get("LISTEN_LIST") or []):
            if isinstance(entry, (list, tuple)) and entry:
                listen.append({"chat_name": str(entry[0]), "prompt": str(entry[1] or entry[0])})
        files = []
        for p in sorted(PROMPTS_DIR.glob("*.md")):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                text = ""
            files.append({"name": p.stem, "chars": len(text),
                          "mtime": int(p.stat().st_mtime),
                          "users": [u["chat_name"] for u in listen if u["prompt"] == p.stem]})
        return _ok(files=files, listen=listen,
                   history_users=[str(u) for u in (cfg.get("HISTORY_STYLE_USERS") or [])])

    @app.route("/assistant/api/personas/file")
    @login_required
    def api_persona_file():
        name = (request.args.get("name") or "").strip()
        if not _safe_name(name):
            return _err("非法的文件名")
        path = PROMPTS_DIR / f"{name}.md"
        if not path.exists():
            return _err("人设文件不存在", 404)
        return _ok(name=name, content=path.read_text(encoding="utf-8", errors="replace"),
                   mtime=int(path.stat().st_mtime))

    @app.route("/assistant/api/personas/file", methods=["POST"])
    @login_required
    def api_persona_save():
        b = _body()
        name = str(b.get("name") or "").strip()
        if not _safe_name(name):
            return _err("非法的文件名")
        content = str(b.get("content") or "")
        if not content.strip():
            return _err("人设内容不能为空")
        PROMPTS_DIR.mkdir(parents=True, exist_ok=True)
        (PROMPTS_DIR / f"{name}.md").write_text(content, encoding="utf-8")
        return _ok(name=name, chars=len(content))

    @app.route("/assistant/api/personas/file/delete", methods=["POST"])
    @login_required
    def api_persona_delete():
        name = str(_body().get("name") or "").strip()
        if not _safe_name(name):
            return _err("非法的文件名")
        path = PROMPTS_DIR / f"{name}.md"
        if not path.exists():
            return _err("人设文件不存在", 404)
        used = []
        for row in _cfg().get("LISTEN_LIST") or []:
            if isinstance(row, (list, tuple)) and len(row) > 1 and row[1] == name:
                used.append(row[0])
        path.unlink()
        return _ok(name=name, used=used)

    @app.route("/assistant/api/personas/generate", methods=["POST"])
    @login_required
    def api_persona_generate():
        cfg = _cfg()
        idea = str(_body().get("idea") or "").strip()
        if len(idea) < 4:
            return _err("先用一句话描述这个角色，比如「25 岁插画师，慢热但嘴硬」")
        api_key = str(cfg.get("DEEPSEEK_API_KEY") or "")
        if not api_key:
            return _err("DEEPSEEK_API_KEY 是空的，先去「模型与 API」填好并保存")
        try:
            import openai

            client = openai.OpenAI(base_url=cfg.get("DEEPSEEK_BASE_URL") or None, api_key=api_key)
            completion = client.chat.completions.create(
                model=str(cfg.get("MODEL") or "deepseek-chat"),
                messages=[{"role": "user", "content": idea + PROMPT_TEMPLATE}],
                temperature=float(cfg.get("TEMPERATURE") or 0.7),
                max_tokens=5000,
                timeout=120,
            )
            text = completion.choices[0].message.content or ""
        except Exception as e:
            return _err("生成失败：%s" % str(e)[:180])
        if "</think>" in text:
            text = text.split("</think>", 1)[1]
        text = text.strip()
        if not text:
            return _err("模型没有返回内容，换一个说法再试")
        return _ok(text=text, model=str(cfg.get("MODEL") or "deepseek-chat"))

    @app.route("/assistant/api/personas/listen", methods=["POST"])
    @login_required
    def api_persona_listen():
        b = _body()
        chat = str(b.get("chat_name") or "").strip()
        prompt = str(b.get("prompt") or "").strip()
        if not chat or not prompt:
            return _err("缺少联系人或人设名")
        if not (PROMPTS_DIR / f"{prompt}.md").exists():
            return _err(f"人设文件 {prompt}.md 不存在，请先创建")
        cfg = _cfg()
        listen = [[str(e[0]), str(e[1] if len(e) > 1 and e[1] else e[0])]
                  for e in (cfg.get("LISTEN_LIST") or []) if isinstance(e, (list, tuple)) and e]
        found = False
        for pair in listen:
            if pair[0] == chat:
                pair[1] = prompt
                found = True
        if not found:
            listen.append([chat, prompt])
        _ce().update_config({"LISTEN_LIST": listen})
        return _ok(listen=listen)

    @app.route("/assistant/api/personas/listen/delete", methods=["POST"])
    @login_required
    def api_persona_listen_delete():
        chat = str(_body().get("chat_name") or "").strip()
        if not chat:
            return _err("缺少联系人")
        cfg = _cfg()
        listen = [[str(e[0]), str(e[1] if len(e) > 1 and e[1] else e[0])]
                  for e in (cfg.get("LISTEN_LIST") or []) if isinstance(e, (list, tuple)) and e]
        new = [p for p in listen if p[0] != chat]
        if len(new) == len(listen):
            return _err("该联系人不在监听列表中", 404)
        _ce().update_config({"LISTEN_LIST": new})
        return _ok(listen=new)

    # ------------------------------------------------------------ 知识管理

    @app.route("/assistant/api/knowledge")
    @login_required
    def api_knowledge():
        rows = store.list_knowledge(category=request.args.get("category") or None,
                                    keyword=(request.args.get("keyword") or "").strip())
        cats = sorted({r["category"] for r in store.list_knowledge(limit=1000) if r.get("category")})
        return _ok(items=rows, categories=cats,
                   enabled=bool(store.effective_settings().get("knowledge_enabled")))

    @app.route("/assistant/api/knowledge", methods=["POST"])
    @login_required
    def api_knowledge_save():
        b = _body()
        title = str(b.get("title") or "").strip()
        content = str(b.get("content") or "").strip()
        if not title or not content:
            return _err("标题和内容不能为空")
        keywords = b.get("keywords")
        if isinstance(keywords, str):
            keywords = [k.strip() for k in keywords.replace("，", ",").split(",") if k.strip()]
        kid = store.save_knowledge(title=title, content=content,
                                   category=str(b.get("category") or "").strip(),
                                   keywords=keywords or [], kid=b.get("id") or None)
        return _ok(id=kid)

    @app.route("/assistant/api/knowledge/delete", methods=["POST"])
    @login_required
    def api_knowledge_delete():
        kid = _body().get("id")
        if not kid:
            return _err("缺少 id")
        store.delete_knowledge(int(kid))
        return _ok()

    # ------------------------------------------------------------ 历史学习

    @app.route("/assistant/api/learning")
    @login_required
    def api_learning():
        cfg = _cfg()
        prof_dir = BASE_DIR / str(cfg.get("HISTORY_PROFILE_DIR") or "data/history_profiles")
        core_dir = BASE_DIR / str(cfg.get("CORE_MEMORY_DIR") or "data/core_memory")
        enabled = [str(u) for u in (cfg.get("HISTORY_STYLE_USERS") or [])]
        profiles = []
        if prof_dir.exists():
            for p in sorted(prof_dir.glob("*.md")):
                meta = p.parent / (p.name + ".meta")
                ts = 0
                if meta.exists():
                    try:
                        ts = int((meta.read_text(encoding="utf-8") or "0").strip() or 0)
                    except Exception:
                        ts = 0
                try:
                    chars = len(p.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    chars = 0
                profiles.append({"chat_name": p.stem, "chars": chars,
                                 "ts": ts or int(p.stat().st_mtime),
                                 "enabled": p.stem in enabled})
        core = []
        if core_dir.exists():
            for p in sorted(core_dir.glob("*_core_memory.json")):
                try:
                    data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
                except Exception:
                    data = []
                items = data if isinstance(data, list) else []
                core.append({
                    "chat_name": p.name.replace("_core_memory.json", ""),
                    "count": len(items),
                    "latest": max((str(d.get("timestamp") or "") for d in items
                                   if isinstance(d, dict)), default=""),
                })
        tasks = [o for o in store.list_outbox(20) if o.get("kind") == "learn_style"]
        return _ok(profiles=profiles, core=core, enabled_users=enabled, tasks=tasks[:8],
                   read_limit=int(cfg.get("HISTORY_READ_LIMIT") or 60))

    @app.route("/assistant/api/learning/profile")
    @login_required
    def api_learning_profile():
        chat = (request.args.get("chat") or "").strip()
        if not _safe_name(chat):
            return _err("非法的联系人名称")
        cfg = _cfg()
        path = BASE_DIR / str(cfg.get("HISTORY_PROFILE_DIR") or "data/history_profiles") / f"{chat}.md"
        if not path.exists():
            return _err("还没有生成风格档案", 404)
        return _ok(chat=chat, content=path.read_text(encoding="utf-8", errors="replace"))

    @app.route("/assistant/api/learning/start", methods=["POST"])
    @login_required
    def api_learning_start():
        chat = str(_body().get("chat_name") or "").strip()
        if not chat:
            return _err("缺少联系人")
        return _ok(outbox_id=store.create_outbox("learn_style", chat_name=chat))

    @app.route("/assistant/api/learning/toggle", methods=["POST"])
    @login_required
    def api_learning_toggle():
        b = _body()
        chat = str(b.get("chat_name") or "").strip()
        if not chat:
            return _err("缺少联系人")
        users = [str(u) for u in (_cfg().get("HISTORY_STYLE_USERS") or [])]
        if b.get("enabled"):
            if chat not in users:
                users.append(chat)
        else:
            users = [u for u in users if u != chat]
        _ce().update_config({"HISTORY_STYLE_USERS": users})
        return _ok(enabled_users=users)

    # ------------------------------------------------------------ 回复记录

    @app.route("/assistant/api/replies")
    @login_required
    def api_replies():
        source = request.args.get("source") or None
        rows = store.list_replies(limit=200, source=source)
        week = store.stats("week")
        return _ok(replies=rows,
                   breakdown=week["reply_breakdown"],
                   week_reply=week["reply"],
                   avg_latency_ms=store.metrics_extra(week["start_ts"])["avg_latency_ms"])

    # ------------------------------------------------------------ 微信账号

    @app.route("/assistant/api/account")
    @login_required
    def api_account():
        cfg = _cfg()
        listen = [str(e[0]) for e in (cfg.get("LISTEN_LIST") or [])
                  if isinstance(e, (list, tuple)) and e]
        return _ok(account=_account(), bot=_bot_state(), listen=listen,
                   model=str(cfg.get("MODEL") or ""),
                   online_today=round(store.online_seconds_between(_today_start()) / 3600, 1),
                   outbox=store.list_outbox(8))

    @app.route("/assistant/api/account/name", methods=["POST"])
    @login_required
    def api_account_name():
        name = str(_body().get("name") or "").strip()
        store.set_setting("account_name", name)
        return _ok(account=_account())

    @app.route("/assistant/api/bot/<action>", methods=["POST"])
    @login_required
    def api_bot_action(action):
        ce = _ce()
        try:
            if action == "start":
                ce.start_bot()
            elif action == "stop":
                ce.stop_bot()
                _kill_bot_fallback()
            elif action == "restart":
                ce.stop_bot()
                _kill_bot_fallback()
                time.sleep(2)
                ce.start_bot()
            else:
                return _err("未知操作")
        except Exception as e:
            return _err(f"操作失败：{e}", 500)
        return _ok(bot=_bot_state())

    # ------------------------------------------------------------ 自动授权

    @app.route("/assistant/api/auth")
    @login_required
    def api_auth():
        contacts = [{"chat_name": c["chat_name"], "chat_type": c.get("chat_type") or "private",
                     "auto_reply": int(c.get("auto_reply", 1)), "remark": c.get("remark") or "",
                     "tags": c.get("tags") or [], "last_ts": int(c.get("last_ts") or 0)}
                    for c in _all_contacts()]
        return _ok(settings=store.effective_settings(), rules=store.list_auth_rules(),
                   contacts=contacts)

    @app.route("/assistant/api/auth/settings", methods=["POST"])
    @login_required
    def api_auth_settings():
        b = _body()
        if "auto_reply_master" in b:
            store.set_setting("auto_reply_master", bool(b["auto_reply_master"]))
        if "knowledge_enabled" in b:
            store.set_setting("knowledge_enabled", bool(b["knowledge_enabled"]))
        if "quiet_hold" in b:
            store.set_setting("quiet_hold", bool(b["quiet_hold"]))
        if "confirm_mode" in b:
            mode = str(b["confirm_mode"])
            if mode not in ("off", "risk", "all"):
                return _err("确认模式只能是 off / risk / all")
            store.set_setting("confirm_mode", mode)
        if "risk_keywords" in b:
            kws = b["risk_keywords"]
            if isinstance(kws, str):
                kws = [k.strip() for k in kws.replace("，", ",").split(",") if k.strip()]
            store.set_setting("risk_keywords", [str(k) for k in (kws or [])])
        for key in ("quiet_start", "quiet_end"):
            if key in b:
                store.set_setting(key, str(b[key]))
        if "max_per_minute" in b:
            try:
                store.set_setting("max_per_minute", max(0, int(b["max_per_minute"])))
            except (TypeError, ValueError):
                return _err("每分钟上限必须是数字")
        return _ok(settings=store.effective_settings())

    @app.route("/assistant/api/auth/rules", methods=["POST"])
    @login_required
    def api_auth_rule_save():
        b = _body()
        keyword = str(b.get("keyword") or "").strip()
        action = str(b.get("action") or "").strip()
        if not keyword or not action:
            return _err("关键词和动作不能为空")
        rid = store.save_auth_rule(keyword=keyword, action=action,
                                   enabled=bool(b.get("enabled", True)), rid=b.get("id") or None)
        return _ok(id=rid, rules=store.list_auth_rules())

    @app.route("/assistant/api/auth/rules/delete", methods=["POST"])
    @login_required
    def api_auth_rule_delete():
        rid = _body().get("id")
        if not rid:
            return _err("缺少 id")
        store.delete_auth_rule(int(rid))
        return _ok(rules=store.list_auth_rules())

    @app.route("/assistant/api/auth/contact", methods=["POST"])
    @login_required
    def api_auth_contact():
        b = _body()
        chat = str(b.get("chat_name") or "").strip()
        if not chat:
            return _err("缺少联系人")
        try:
            level = int(b.get("auto_reply"))
        except (TypeError, ValueError):
            return _err("授权状态必须是 0 / 1 / 2")
        if level not in (0, 1, 2):
            return _err("授权状态必须是 0 / 1 / 2")
        cur = store.get_contact(chat) or {}
        store.save_contact(chat, chat_type=cur.get("chat_type") or "private",
                           wxid=cur.get("wxid", ""), remark=cur.get("remark", ""),
                           tags=cur.get("tags", []), auto_reply=level,
                           profile=cur.get("profile", {}))
        return _ok(chat_name=chat, auto_reply=level, listen=_ensure_listening(chat))

    # ------------------------------------------------------------ 运行记录

    @app.route("/assistant/api/logs")
    @login_required
    def api_logs():
        files = sorted(p.name for p in LOG_DIR.glob("*.log"))
        name = request.args.get("file") or (files[0] if files else "webui.log")
        if name not in files:
            return _err("日志文件不存在", 404)
        level = request.args.get("level") or ""
        keyword = (request.args.get("keyword") or "").strip()
        limit = min(800, max(50, int(request.args.get("limit") or 300)))
        path = LOG_DIR / name
        return _ok(file=name, files=files, lines=_read_log(name, limit, level, keyword),
                   size=int(path.stat().st_size), mtime=int(path.stat().st_mtime))

    # ------------------------------------------------------------ 模型与 API

    PROVIDERS = [
        {"name": "DeepSeek 官方", "url": "https://api.deepseek.com"},
        {"name": "硅基流动", "url": "https://api.siliconflow.cn/v1/"},
        {"name": "WeAPIs", "url": "https://vg.v1api.cc/v1"},
        {"name": "月之暗面", "url": "https://api.moonshot.cn/v1"},
        {"name": "OpenCode", "url": "https://opencode.ai/zen/v1"},
    ]

    MODEL_SLOTS = [
        {"id": "chat", "title": "Chat 模型", "hint": "日常回复用的主模型",
         "fields": [
             {"key": "MODEL", "label": "模型名", "type": "model"},
             {"key": "DEEPSEEK_BASE_URL", "label": "API 地址", "type": "url"},
             {"key": "DEEPSEEK_API_KEY", "label": "API Key", "type": "secret"},
             {"key": "TEMPERATURE", "label": "温度（0-2）", "type": "float", "min": 0, "max": 2},
             {"key": "MAX_TOKEN", "label": "单次最大输出", "type": "int", "min": 1, "max": 8192},
             {"key": "MAX_GROUPS", "label": "上下文轮数", "type": "int", "min": 1, "max": 50},
             {"key": "REMOVE_PARENTHESES", "label": "丢弃括号内的动作描写", "type": "bool"},
         ]},
        {"id": "assistant", "title": "辅助模型", "hint": "记忆整理、上下文判断等杂活；关闭则复用 Chat 模型",
         "primary": "ENABLE_ASSISTANT_MODEL",
         "fields": [
             {"key": "ENABLE_ASSISTANT_MODEL", "label": "启用辅助模型", "type": "bool"},
             {"key": "ASSISTANT_MODEL", "label": "模型名", "type": "model"},
             {"key": "ASSISTANT_BASE_URL", "label": "API 地址", "type": "url"},
             {"key": "ASSISTANT_API_KEY", "label": "API Key", "type": "secret"},
             {"key": "ASSISTANT_TEMPERATURE", "label": "温度（0-2）", "type": "float", "min": 0, "max": 2},
             {"key": "ASSISTANT_MAX_TOKEN", "label": "单次最大输出", "type": "int", "min": 1, "max": 8192},
             {"key": "USE_ASSISTANT_FOR_MEMORY_SUMMARY", "label": "记忆整理交给辅助模型", "type": "bool"},
         ]},
        {"id": "vision", "title": "图片 / 表情识别模型", "hint": "需要能看图的多模态模型",
         "primary": "ENABLE_IMAGE_RECOGNITION",
         "fields": [
             {"key": "ENABLE_IMAGE_RECOGNITION", "label": "识别图片", "type": "bool"},
             {"key": "ENABLE_EMOJI_RECOGNITION", "label": "识别表情包", "type": "bool"},
             {"key": "MOONSHOT_MODEL", "label": "模型名", "type": "model"},
             {"key": "MOONSHOT_BASE_URL", "label": "API 地址", "type": "url"},
             {"key": "MOONSHOT_API_KEY", "label": "API Key", "type": "secret"},
             {"key": "MOONSHOT_TEMPERATURE", "label": "温度（0-2）", "type": "float", "min": 0, "max": 2},
             {"key": "ENABLE_URL_FETCHING", "label": "抓取消息里的链接内容", "type": "bool"},
         ]},
        {"id": "online", "title": "联网搜索", "hint": "本机直接抓 Bing 结果和网页正文，不需要 API Key",
         "primary": "ENABLE_ONLINE_API",
         "fields": [
             {"key": "ENABLE_ONLINE_API", "label": "启用联网搜索", "type": "bool"},
             {"key": "WEB_SEARCH_RESULT_COUNT", "label": "搜索结果条数（1-10）", "type": "int", "min": 1, "max": 10},
             {"key": "WEB_FETCH_PAGE_COUNT", "label": "抓取正文的条数（0 = 只用摘要）", "type": "int", "min": 0, "max": 5},
             {"key": "SEARCH_DETECTION_PROMPT", "label": "何时该联网（判断提示词）", "type": "text"},
             {"key": "ONLINE_FIXED_PROMPT", "label": "追加到搜索词的内容", "type": "text"},
         ]},
        {"id": "online_forum", "title": "论坛热点检索模型",
         "hint": "只有角色论坛的「热点开场」用这个模型；机器人本体联网走上面的本机抓取，不经过这里",
         "fields": [
             {"key": "ONLINE_MODEL", "label": "模型名", "type": "model"},
             {"key": "ONLINE_BASE_URL", "label": "API 地址", "type": "url"},
             {"key": "ONLINE_API_KEY", "label": "API Key", "type": "secret"},
             {"key": "ONLINE_API_TEMPERATURE", "label": "温度（0-2）", "type": "float", "min": 0, "max": 2},
             {"key": "ONLINE_API_MAX_TOKEN", "label": "单次最大输出", "type": "int", "min": 1, "max": 8192},
         ]},
        {"id": "forum", "title": "论坛 NPC 模型", "hint": "角色论坛发帖与 NPC 互动用；关闭则沿用 Chat 模型",
         "primary": "ENABLE_FORUM_CUSTOM_MODEL",
         "fields": [
             {"key": "ENABLE_FORUM_CUSTOM_MODEL", "label": "论坛用独立模型", "type": "bool"},
             {"key": "FORUM_MODEL", "label": "模型名", "type": "model"},
             {"key": "FORUM_BASE_URL", "label": "API 地址", "type": "url"},
             {"key": "FORUM_API_KEY", "label": "API Key", "type": "secret"},
             {"key": "FORUM_TEMPERATURE", "label": "温度（0-2）", "type": "float", "min": 0, "max": 2},
             {"key": "FORUM_MAX_TOKEN", "label": "单次最大输出", "type": "int", "min": 1, "max": 8192},
         ]},
    ]

    @app.route("/assistant/api/models")
    @login_required
    def api_models():
        cfg = _cfg()
        slots = []
        for slot in MODEL_SLOTS:
            fields = [{**f, "value": _mask_secret(cfg.get(f["key"])) if f["type"] == "secret"
                       else cfg.get(f["key"])} for f in slot["fields"]]
            slots.append({"id": slot["id"], "title": slot["title"], "hint": slot.get("hint", ""),
                          "primary": slot.get("primary", ""), "fields": fields})
        return _ok(slots=slots, providers=PROVIDERS, bot=_bot_state())

    @app.route("/assistant/api/models", methods=["POST"])
    @login_required
    def api_models_save():
        values = _body().get("values") or {}
        schema = {f["key"]: f for s in MODEL_SLOTS for f in s["fields"]}
        new = {}
        for key, raw in values.items():
            f = schema.get(key)
            if f is None:
                return _err(f"不允许从这里写入的配置项：{key}")
            val, err = _coerce_field(f, raw)
            if err:
                return _err(err)
            if val is not None:
                new[key] = val
        if not new:
            return _err("没有需要保存的改动")
        # update_config 只改写 config.py 里已存在的行，键不在文件里会静默丢失
        cfg = _cfg()
        missing = [k for k in new if k not in cfg]
        if missing:
            return _err("config.py 里缺少这些配置项，无法写入：" + "、".join(missing), 500)
        try:
            _ce().update_config(new)
        except Exception as e:
            return _err(f"写入配置失败：{e}", 500)
        return _ok(updated=sorted(new), bot=_bot_state(), need_restart=True)

    @app.route("/assistant/api/models/probe", methods=["POST"])
    @login_required
    def api_models_probe():
        b = _body()
        url = str(b.get("url") or "").strip().rstrip("/")
        key = str(b.get("key") or "").strip()
        if _is_masked(key):
            key = str(_cfg().get(str(b.get("key_from") or "")) or "")
        if not url.startswith(("http://", "https://")):
            return _err("先填一个 http(s):// 开头的 API 地址")
        try:
            import requests

            headers = {"Accept": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            r = requests.get(f"{url}/models", headers=headers, timeout=8)
        except Exception as e:
            return _err(f"连不上这个地址：{type(e).__name__}")
        if r.status_code != 200:
            return _err(f"接口返回 {r.status_code}：{r.text[:150]}")
        try:
            data = r.json()
        except Exception:
            return _err("接口没返回 JSON，模型名手填即可")
        rows = data.get("data") if isinstance(data, dict) else None
        ids = sorted({str(x.get("id")) for x in (rows or []) if isinstance(x, dict) and x.get("id")})
        if not ids:
            return _err("接口没有给出模型列表，模型名手填即可")
        return _ok(models=ids)

    @app.route("/assistant/api/models/search_test", methods=["POST"])
    @login_required
    def api_models_search_test():
        """试搜：按当前 config.py 的条数设置抓一次，看机器人实际能拿到的参考资料。"""
        q = str(_body().get("query") or "").strip()
        if not q:
            return _err("先输入一个要搜的问题")
        try:
            import websearch

            cfg = _cfg()
            material = websearch.build_online_material(
                q, cfg.get("WEB_SEARCH_RESULT_COUNT", 6), cfg.get("WEB_FETCH_PAGE_COUNT", 2))
        except Exception as e:
            return _err(f"抓取失败：{type(e).__name__}: {str(e)[:120]}")
        if not material:
            return _err("一个结果都没抓到，换个说法再试")
        return _ok(material=material[:4000], length=len(material))

    # ------------------------------------------------------------ 配置页（写 config.py）

    def _coerce_field(f: dict, raw):
        """按字段类型校验并转换；返回 (值, 错误信息)，掩码 Key 返回 (None, "") 表示不改动。"""
        t = f["type"]
        if t == "secret":
            if _is_masked(raw):
                return None, ""
            val = str(raw or "").strip()
            return (val, "") if val else (None, f"{f['label']}不能为空")
        if t == "bool":
            return bool(raw), ""
        if t in ("int", "float"):
            try:
                val = int(raw) if t == "int" else float(raw)
            except (TypeError, ValueError):
                return None, f"{f['label']}必须是数字"
            lo, hi = f.get("min"), f.get("max")
            if (lo is not None and val < lo) or (hi is not None and val > hi):
                return None, f"{f['label']}需要在 {lo}-{hi} 之间"
            return val, ""
        if t == "url":
            val = str(raw or "").strip().rstrip("/")
            if not val.startswith(("http://", "https://")):
                return None, f"{f['label']}要以 http:// 或 https:// 开头"
            return val, ""
        if t == "list":
            if isinstance(raw, str):
                parts = re.split(r"[,，\s]+", raw.strip())
            else:
                parts = [str(v) for v in (raw or [])]
            return [p.strip() for p in parts if p and p.strip()], ""
        if t == "time":
            val = str(raw or "").strip()
            if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", val):
                return None, f"{f['label']}要写成 HH:MM"
            return val, ""
        if t == "choice":
            val = str(raw or "").strip()
            if val not in [str(o) for o in f.get("options", [])]:
                return None, f"{f['label']}只能从给定选项里选"
            return val, ""
        val = str(raw or "").strip()
        if t in ("model", "text_required") and not val:
            return None, f"{f['label']}不能为空"
        return val, ""

    CONFIG_PAGES = {
        "reply": {
            "title": "回复行为",
            "groups": [
                {"id": "group", "title": "群聊触发", "hint": "群里什么情况下才开口", "fields": [
                    {"key": "ACCEPT_ALL_GROUP_CHAT_MESSAGES", "label": "接收所有群的消息", "type": "bool",
                     "hint": "关掉后只有「通讯管理」里勾选的群才会被处理"},
                    {"key": "ENABLE_GROUP_AT_REPLY", "label": "被 @ 时回复", "type": "bool"},
                    {"key": "ENABLE_GROUP_KEYWORD_REPLY", "label": "命中关键词时回复", "type": "bool"},
                    {"key": "GROUP_KEYWORD_LIST", "label": "关键词", "type": "list",
                     "hint": "逗号分隔，命中任意一个即触发"},
                    {"key": "GROUP_KEYWORD_REPLY_IGNORE_PROBABILITY", "label": "命中关键词必回（跳过概率）", "type": "bool"},
                    {"key": "GROUP_CHAT_RESPONSE_PROBABILITY", "label": "触发后的回复概率（%）", "type": "int",
                     "min": 0, "max": 100, "hint": "100 = 每次触发都回"},
                ]},
                {"id": "quote", "title": "引用消息", "hint": "对方引用图片/语音时，模型能看到什么", "fields": [
                    {"key": "ENABLE_QUOTE_MEDIA_RESOLUTION", "label": "解析被引用的媒体内容", "type": "bool",
                     "hint": "开启后引用的图片/语音优先复用之前的识别结果；没有缓存会对归档本体补做一次识别"
                             "（旧图送视觉 API，语音本地转写）。即时生效无需重启；视频暂只显示占位"},
                ]},
                {"id": "typing", "title": "回复节奏", "hint": "模拟真人打字，也决定连续消息怎么合并", "fields": [
                    {"key": "QUEUE_WAITING_TIME", "label": "连续消息合并等待（秒）", "type": "int", "min": 0, "max": 120},
                    {"key": "AVERAGE_TYPING_SPEED", "label": "打字基准速度（秒/字）", "type": "float", "min": 0, "max": 3},
                    {"key": "RANDOM_TYPING_SPEED_MIN", "label": "随机抖动下限（秒/字）", "type": "float", "min": 0, "max": 3},
                    {"key": "RANDOM_TYPING_SPEED_MAX", "label": "随机抖动上限（秒/字）", "type": "float", "min": 0, "max": 3},
                    {"key": "SEPARATE_ROW_SYMBOLS", "label": "长回复拆成多条发送", "type": "bool"},
                ]},
                {"id": "emoji", "title": "表情包", "fields": [
                    {"key": "ENABLE_EMOJI_SENDING", "label": "回复时附带表情包", "type": "bool"},
                    {"key": "EMOJI_SENDING_PROBABILITY", "label": "发图概率（%）", "type": "int", "min": 0, "max": 100},
                    {"key": "EMOJI_DIR", "label": "表情包目录", "type": "text", "hint": "相对程序根目录"},
                ]},
                {"id": "auto", "title": "主动消息", "hint": "机器人隔一段时间主动找你说话", "fields": [
                    {"key": "ENABLE_AUTO_MESSAGE", "label": "启用主动消息", "type": "bool"},
                    {"key": "AUTO_MESSAGE", "label": "主动开场提示词", "type": "textarea"},
                    {"key": "MIN_COUNTDOWN_HOURS", "label": "最短间隔（小时）", "type": "float", "min": 0.1, "max": 72},
                    {"key": "MAX_COUNTDOWN_HOURS", "label": "最长间隔（小时）", "type": "float", "min": 0.1, "max": 168},
                    {"key": "IGNORE_GROUP_CHAT_FOR_AUTO_MESSAGE", "label": "不对群发主动消息", "type": "bool"},
                    {"key": "QUIET_TIME_START", "label": "免打扰开始", "type": "time"},
                    {"key": "QUIET_TIME_END", "label": "免打扰结束", "type": "time"},
                ]},
                {"id": "vidfetch", "title": "视频自动截获",
                 "hint": "自动点视频气泡上的下载按钮逼微信落盘本体（会短暂占用微信窗口）", "fields": [
                    {"key": "VIDEO_AUTO_FETCH", "label": "启用视频自动截获", "type": "bool",
                     "hint": "开启后视频到达一段时间自动切会话点「⬇」，本体到位即归档；"
                             "失败仍回落「重试下载」按钮。关闭则维持只等自动落盘的旧行为"},
                    {"key": "VIDEO_FETCH_PRIVATE", "label": "私聊生效", "type": "bool"},
                    {"key": "VIDEO_FETCH_GROUP", "label": "群聊生效", "type": "bool",
                     "hint": "群里视频多时排队逐个点，每条占用窗口几秒，介意安静可关"},
                    {"key": "VIDEO_FETCH_DELAY", "label": "点击延迟（秒）", "type": "int", "min": 3, "max": 120,
                     "hint": "视频到达后等这么久再点，避开机器人正在回复的时刻"},
                ]},
                {"id": "safety", "title": "敏感内容", "fields": [
                    {"key": "ENABLE_SENSITIVE_CONTENT_CLEARING", "label": "遇到敏感词时清空上下文与临时记忆", "type": "bool"},
                ]},
            ],
        },
        "memory": {
            "title": "记忆",
            "groups": [
                {"id": "core", "title": "长期记忆", "hint": "机器人记住你是谁、聊过什么", "fields": [
                    {"key": "ENABLE_MEMORY", "label": "启用记忆", "type": "bool"},
                    {"key": "MAX_MEMORY_NUMBER", "label": "每人最多保留条数", "type": "int", "min": 1, "max": 500},
                    {"key": "UPLOAD_MEMORY_TO_AI", "label": "每次对话都带上记忆", "type": "bool"},
                    {"key": "SAVE_MEMORY_TO_SEPARATE_FILE", "label": "记忆存成独立 JSON", "type": "bool",
                     "hint": "关掉则写进人设 Prompt 文件"},
                    {"key": "CORE_MEMORY_DIR", "label": "核心记忆目录", "type": "text"},
                ]},
                {"id": "ctx", "title": "临时上下文", "hint": "近期对话原文，按轮数滚动丢弃（上下文轮数在「模型与 API」里改）", "fields": [
                    {"key": "MAX_MESSAGE_LOG_ENTRIES", "label": "临时日志保留条数", "type": "int", "min": 1, "max": 500},
                    {"key": "MEMORY_TEMP_DIR", "label": "临时记忆目录", "type": "text"},
                ]},
                {"id": "fetch", "title": "读聊天记录", "hint": "把微信本地记录喂给模型做背景", "fields": [
                    {"key": "ENABLE_CONTEXT_FETCH", "label": "按需读取聊天上下文", "type": "bool",
                     "hint": "每条消息多一次模型判断，默认关"},
                    {"key": "CONTEXT_MESSAGE_LIMIT", "label": "每次读取最近多少条", "type": "int", "min": 1, "max": 500},
                    {"key": "CONTEXT_MAX_CHARS", "label": "注入背景的字数上限", "type": "int", "min": 200, "max": 20000},
                ]},
                {"id": "style", "title": "说话风格档案", "hint": "「模仿我」：从聊天记录提炼口吻", "fields": [
                    {"key": "HISTORY_READ_LIMIT", "label": "生成档案时读取条数", "type": "int", "min": 5, "max": 500},
                    {"key": "HISTORY_PROFILE_MODEL", "label": "档案生成模型", "type": "text",
                     "hint": "留空 = 用 Chat 模型；地址和 Key 沿用 Chat 那一套"},
                    {"key": "HISTORY_PROFILE_MAX_CHARS", "label": "档案字数上限", "type": "int", "min": 500, "max": 20000},
                    {"key": "HISTORY_PROFILE_DIR", "label": "档案目录", "type": "text"},
                ]},
            ],
        },
        "system": {
            "title": "系统配置",
            "groups": [
                {"id": "command", "title": "文字指令与网络", "fields": [
                    {"key": "ENABLE_TEXT_COMMANDS", "label": "启用 / 开头的微信文字指令", "type": "bool"},
                    {"key": "REQUESTS_TIMEOUT", "label": "网络请求超时（秒）", "type": "int", "min": 1, "max": 120},
                    {"key": "MAX_WEB_CONTENT_LENGTH", "label": "网页正文截断（字）", "type": "int", "min": 200, "max": 20000},
                    {"key": "REQUESTS_USER_AGENT", "label": "抓取用的 User-Agent", "type": "text"},
                ]},
                {"id": "remind", "title": "提醒", "fields": [
                    {"key": "ENABLE_REMINDERS", "label": "启用提醒", "type": "bool"},
                    {"key": "ALLOW_REMINDERS_IN_QUIET_TIME", "label": "免打扰时间内也发提醒", "type": "bool"},
                ]},
                {"id": "recall", "title": "防撤回", "hint": "只读微信本地库，把消息镜像到自己的目录", "fields": [
                    {"key": "ENABLE_RECALL_GUARD", "label": "启用防撤回", "type": "bool"},
                    {"key": "RECALL_BACKFILL", "label": "启动时补录历史条数", "type": "int", "min": 0, "max": 500,
                     "hint": "0 = 不补"},
                    {"key": "RECALL_SCAN_INTERVAL", "label": "撤回轮询间隔（秒）", "type": "float", "min": 0.5, "max": 60},
                    {"key": "RECALL_SCAN_LIMIT", "label": "每轮重读消息条数", "type": "int", "min": 5, "max": 200},
                    {"key": "ENABLE_RECALL_NOTICE", "label": "发现撤回后主动发消息提醒", "type": "bool",
                     "hint": "会替机器人主动发消息，默认关"},
                ]},
                {"id": "moments", "title": "朋友圈", "fields": [
                    {"key": "ENABLE_MOMENTS_COMMAND", "label": "启用 /朋友圈 指令", "type": "bool"},
                    {"key": "MOMENTS_QUERY_LIMIT", "label": "默认返回条数", "type": "int", "min": 1, "max": 50},
                    {"key": "ENABLE_MOMENTS_INTERACTIONS", "label": "启用 /朋友圈互动（谁赞了评论了）", "type": "bool"},
                    {"key": "ENABLE_MOMENTS_WATCH", "label": "监听监听对象的新动态", "type": "bool"},
                    {"key": "MOMENTS_WATCH_INTERVAL", "label": "监听轮询间隔（秒）", "type": "int", "min": 30, "max": 3600},
                ]},
                {"id": "login", "title": "登录与端口", "hint": "改这里要重启 WebUI 才生效", "webui_restart": True, "fields": [
                    {"key": "ENABLE_LOGIN_PASSWORD", "label": "给配置页加登录密码", "type": "bool"},
                    {"key": "LOGIN_PASSWORD", "label": "登录密码", "type": "secret"},
                    {"key": "PORT", "label": "WebUI 端口", "type": "int", "min": 1, "max": 65535},
                ]},
            ],
        },
    }

    @app.route("/assistant/api/config/<page>")
    @login_required
    def api_config_page(page):
        spec = CONFIG_PAGES.get(page)
        if spec is None:
            return _err("没有这个配置页", 404)
        cfg = _cfg()
        groups = []
        for g in spec["groups"]:
            fields = [{**f, "value": _mask_secret(cfg.get(f["key"])) if f["type"] == "secret"
                       else cfg.get(f["key"])} for f in g["fields"]]
            groups.append({**g, "fields": fields})
        return _ok(page=page, title=spec["title"], groups=groups, bot=_bot_state())

    @app.route("/assistant/api/config/<page>", methods=["POST"])
    @login_required
    def api_config_page_save(page):
        spec = CONFIG_PAGES.get(page)
        if spec is None:
            return _err("没有这个配置页", 404)
        schema = {f["key"]: f for g in spec["groups"] for f in g["fields"]}
        values = _body().get("values") or {}
        new = {}
        for key, raw in values.items():
            f = schema.get(key)
            if f is None:
                return _err(f"不允许从这里写入的配置项：{key}")
            val, err = _coerce_field(f, raw)
            if err:
                return _err(err)
            if val is None:
                continue
            new[key] = val
        if not new:
            return _err("没有需要保存的改动")
        cfg = _cfg()
        missing = [k for k in new if k not in cfg]
        if missing:
            return _err("config.py 里缺少这些配置项，无法写入：" + "、".join(missing), 500)
        try:
            _ce().update_config(new)
        except Exception as e:
            return _err(f"写入配置失败：{e}", 500)
        webui = any(k in {"PORT", "LOGIN_PASSWORD", "ENABLE_LOGIN_PASSWORD"} for k in new)
        return _ok(updated=sorted(new), bot=_bot_state(), need_restart=True, need_webui_restart=webui)

    # ------------------------------------------------------------ 应用设置

    # 配置项已拆到「模型与 API / 回复行为 / 记忆 / 系统配置」四个页面，这里只留清空数据。


    @app.route("/assistant/api/settings/clear", methods=["POST"])
    @login_required
    def api_settings_clear():
        if str(_body().get("confirm") or "") != "清空":
            return _err("请输入「清空」确认")
        con = store._connect()
        try:
            for table in ("messages", "replies", "todos", "outbox", "calls", "online_daily"):
                con.execute(f"DELETE FROM {table}")
            con.commit()
        finally:
            con.close()
        store.set_setting("read_marks", {})
        return _ok()

    # ------------------------------------------------------------ 记忆 v3（assistant.db）

    def _mem3_scope_name(key: str, names: dict) -> str:
        wxid = key.split(":", 1)[1] if ":" in key else ""
        return names.get(wxid) or wxid or key

    @app.route("/assistant/api/memory3/overview")
    @login_required
    def api_mem3_overview():
        import memory_service as ms

        names = store.wxid_names()
        con = store._connect()
        try:
            sessions = [dict(r) for r in con.execute(
                "SELECT * FROM sessions ORDER BY last_ts DESC")]
            kinds = [dict(r) for r in con.execute(
                "SELECT kind, status, COUNT(*) c FROM memories GROUP BY kind, status")]
            usage = [dict(r) for r in con.execute(
                "SELECT kind, COUNT(*) calls, COALESCE(SUM(tokens_in),0) tin,"
                " COALESCE(SUM(tokens_out),0) tout FROM memory_trace GROUP BY kind")]
            pending = con.execute(
                "SELECT COUNT(*) FROM messages WHERE screened_at>0 AND extracted_at=0").fetchone()[0]
            total_msg = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        finally:
            con.close()
        for s in sessions:
            s["name"] = _mem3_scope_name(s["chat_key"], names)
            try:
                s["anchors"] = json.loads(s.get("anchors") or "{}")
            except (TypeError, ValueError):
                s["anchors"] = {}
        return _ok(read_on=ms.read_enabled(), read_cfg=ms.read_configured(),
                   observe=ms.enabled(),
                   instant=ms.instant_enabled(), batch=ms.batch_enabled(),
                   batch_state=ms.batch_state(), sessions=sessions,
                   kinds=kinds, usage=usage, pending=pending, total_msg=total_msg,
                   budgets={"working": ms.WORKING_BUDGET, "recall": ms.RECALL_BUDGET,
                            "profile": ms.PROFILE_BUDGET, "turns": ms.WORKING_TURNS})

    @app.route("/assistant/api/memory3/settings", methods=["POST"])
    @login_required
    def api_mem3_settings():
        import memory_service as ms

        body = _body()
        if "observe" in body:
            ms.set_enabled(bool(body.get("observe")))
        if "instant" in body:
            ms.set_instant(bool(body.get("instant")))
        if "batch" in body:
            ms.set_batch(bool(body.get("batch")))
        if "read" in body:
            try:
                _ce().update_config({"MEMORY_V3_READ": bool(body.get("read"))})
            except Exception as e:
                return _err("写入配置失败：%s" % e, 500)
            ms.refresh_read_cache()
        return _ok(read_on=ms.read_enabled(), read_cfg=ms.read_configured(),
                   observe=ms.enabled(),
                   instant=ms.instant_enabled(), batch=ms.batch_enabled())

    @app.route("/assistant/api/memory3/facts")
    @login_required
    def api_mem3_facts():
        names = store.wxid_names()
        scope = str(request.args.get("scope") or "").strip()
        kind = str(request.args.get("kind") or "").strip()
        status = str(request.args.get("status") or "").strip()
        q = str(request.args.get("q") or "").strip()
        ids = [int(x) for x in str(request.args.get("ids") or "").split(",") if x.strip().isdigit()][:50]
        try:
            limit = max(1, min(500, int(request.args.get("limit") or 200)))
        except (TypeError, ValueError):
            limit = 200
        sql, args = "SELECT * FROM memories", []
        where = []
        if ids:
            where.append("id IN (%s)" % ",".join("?" * len(ids)))
            args.extend(ids)
        if scope:
            where.append("scope=?"); args.append(scope)
        if kind:
            where.append("kind=?"); args.append(kind)
        if status:
            where.append("status=?"); args.append(status)
        if q:
            where.append("text LIKE ?"); args.append("%" + q + "%")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_ts DESC, id DESC LIMIT ?"
        args.append(limit)
        con = store._connect()
        try:
            rows = [dict(r) for r in con.execute(sql, tuple(args))]
        finally:
            con.close()
        for r in rows:
            r["name"] = _mem3_scope_name(r["scope"], names)
            for col in ("source_ids",):
                try:
                    r[col] = json.loads(r.get(col) or "[]")
                except (TypeError, ValueError):
                    r[col] = []
            try:
                r["meta"] = json.loads(r.get("meta") or "{}")
            except (TypeError, ValueError):
                r["meta"] = {}
        return _ok(facts=rows)

    @app.route("/assistant/api/memory3/sources")
    @login_required
    def api_mem3_sources():
        raw = str(request.args.get("ids") or "")
        ids = [int(x) for x in raw.split(",") if x.strip().isdigit()][:50]
        if not ids:
            return _ok(messages=[])
        marks = ",".join("?" * len(ids))
        con = store._connect()
        try:
            rows = [dict(r) for r in con.execute(
                f"SELECT id, ts, chat_name, chat_wxid, sender, direction, msg_type,"
                f" content, recalled FROM messages WHERE id IN ({marks}) ORDER BY id",
                tuple(ids))]
        finally:
            con.close()
        return _ok(messages=rows)

    @app.route("/assistant/api/memory3/trace")
    @login_required
    def api_mem3_trace():
        try:
            limit = max(1, min(300, int(request.args.get("limit") or 60)))
        except (TypeError, ValueError):
            limit = 60
        con = store._connect()
        try:
            rows = [dict(r) for r in con.execute(
                "SELECT * FROM memory_trace ORDER BY id DESC LIMIT ?", (limit,))]
        finally:
            con.close()
        return _ok(trace=rows)

    @app.route("/assistant/api/memory3/batch", methods=["POST"])
    @login_required
    def api_mem3_batch():
        import memory_service as ms

        try:
            return _ok(stats=ms.batch(force=True))
        except Exception as e:
            return _err("结账失败：%s" % e)

    @app.route("/assistant/api/memory3/maintain", methods=["POST"])
    @login_required
    def api_mem3_maintain():
        import memory_service as ms

        return _ok(stats=ms.maintain())

    @app.route("/assistant/api/memory3/facts/<int:mid>", methods=["POST"])
    @login_required
    def api_mem3_fact_edit(mid):
        body = _body()
        sets, args = [], []
        if "pinned" in body:
            sets.append("pinned=?"); args.append(1 if body.get("pinned") else 0)
        if "status" in body:
            st = str(body.get("status") or "")
            if st not in ("active", "archived", "folded"):
                return _err("status 只能是 active / archived / folded")
            sets.append("status=?"); args.append(st)
        if not sets:
            return _err("没有要改的字段")
        sets.append("updated_ts=?"); args.append(int(time.time()))
        args.append(mid)
        con = store._connect()
        try:
            cur = con.execute(f"UPDATE memories SET {', '.join(sets)} WHERE id=?", tuple(args))
            con.commit()
            if not cur.rowcount:
                return _err("记忆条不存在", 404)
        finally:
            con.close()
        return _ok(id=mid)

    # ------------------------------------------------------------ 防撤回记录

    @app.route("/assistant/api/recall")
    @login_required
    def api_recall():
        import recall_files

        try:
            limit = max(1, min(200, int(request.args.get("limit") or 50)))
        except (TypeError, ValueError):
            limit = 50
        events = recall_files.recall_events(limit, store.wxid_names())
        marked = 0
        for ev in events:
            try:
                marked += store.mark_recalled(ev["chat"], ev["content"])
            except Exception:
                pass
        return _ok(events=events, marked=marked,
                   enabled=bool(_cfg().get("ENABLE_RECALL_GUARD")),
                   db=recall_files.recall_dir())

    # ---------------------------------------------------- config.py 导出 / 导入

    @app.route("/assistant/api/config/export")
    @login_required
    def api_config_export():
        from flask import Response

        path = BASE_DIR / "config.py"
        if not path.exists():
            return _err("找不到 config.py", 404)
        name = "config-%s.py" % time.strftime("%Y%m%d-%H%M")
        return Response(
            path.read_text(encoding="utf-8", errors="replace"),
            mimetype="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="%s"' % name},
        )

    @app.route("/assistant/api/config/import", methods=["POST"])
    @login_required
    def api_config_import():
        text = str(_body().get("text") or "")
        if len(text.strip()) < 20:
            return _err("请选择之前导出的 config.py，或把内容粘贴进来")
        try:
            tree = ast.parse(text)
        except SyntaxError as e:
            return _err("这不是一份合法的 Python 配置（第 %s 行：%s）" % (e.lineno, e.msg))
        want = {}
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            target = node.targets[0]
            if not isinstance(target, ast.Name):
                continue
            try:
                want[target.id] = ast.literal_eval(node.value)
            except (ValueError, SyntaxError):
                continue
        if not want:
            return _err("文件里没有读到任何配置项")
        current = _cfg()
        picked = {k: v for k, v in want.items() if k in current and k != "LISTEN_LIST"}
        skipped = [k for k in want if k not in picked]
        if not picked:
            return _err("这份配置里没有当前程序认识的参数")
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            backup_dir = BASE_DIR / "数据备份" / (stamp + "_导入配置备份")
            backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(BASE_DIR / "config.py", backup_dir / "config.py")
            _ce().update_config(picked)
        except Exception as e:
            return _err("写入失败：%s" % str(e)[:180])
        return _ok(applied=len(picked), skipped=skipped, bot=_bot_state(), need_restart=True)


def _light_msg(row: dict) -> dict:
    """列表接口只回气泡需要的字段；原始 XML / 数据库快照留给详情接口，否则一次轮询几十 MB。"""
    out = dict(row)
    out["has_xml"] = bool(out.pop("xml", ""))
    out.pop("payload", None)
    try:
        out["media_meta"] = json.loads(out.get("media_meta") or "{}")
    except (TypeError, ValueError):
        out["media_meta"] = {}
    return out


def _safe_name(name: str) -> bool:
    return bool(name) and not any(c in name for c in '\\/:*?"<>|') and not name.startswith(".")


def _mask_secret(val) -> str:
    s = str(val or "")
    if len(s) <= 8:
        return "*" * len(s)
    return s[:4] + "*" * 6 + s[-4:]


def _is_masked(val) -> bool:
    return "*" in str(val or "")

