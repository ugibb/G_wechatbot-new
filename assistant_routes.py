"""微信助手 WebUI：页面与 JSON 接口。

约定：所有接口返回 {"ok": true, ...} 或 {"ok": false, "error": "..."}。
数据来源只有两个：assistant_store（机器人进程实时写入）与项目里的真实文件
（config.py / prompts / HistoryProfiles / CoreMemory / logs）。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

import psutil
from flask import jsonify, render_template, request

import assistant_store as store

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "logs"
PROMPTS_DIR = BASE_DIR / "prompts"

LOG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) - (\w+) - (.*)$")


# ---------------------------------------------------------------- 小工具

def _ce():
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
        rows = json.loads((BASE_DIR / "recurring_reminders.json").read_text(encoding="utf-8"))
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


def _is_listening(chat: str) -> bool:
    return any(p[0] == chat for p in _listen_pairs())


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

    @app.route("/assistant")
    @login_required
    def assistant_page():
        return render_template("assistant.html")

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
        return _ok(chat=chat, messages=rows, contact=store.get_contact(chat) or {},
                   bot=_bot_state())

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
        return _ok(reminders=_bot_reminders())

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
            profile=b.get("profile") if b.get("profile") is not None else cur.get("profile", {}),
        )
        # 「自动回复 / 每条都需确认」才需要监听；选「不自动回复」的只留档案，不进监听列表
        if int(saved.get("auto_reply") or 0) in (1, 2):
            listen = _ensure_listening(name)
        else:
            listen = {"listening": _is_listening(name), "persona": "", "added": False}
        return _ok(contact=saved, listen=listen)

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
        recent = msgs[:20][::-1]
        todos = [t for t in store.list_todos("pending", 200) if t["chat_name"] == chat]
        return _ok(contact=contact,
                   stats={"in": in_n, "out": len(msgs) - in_n, "total": len(msgs),
                          "last_ts": int(msgs[0]["ts"]) if msgs else 0,
                          "pending_todos": len(todos)},
                   recent=recent)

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
        prof_dir = BASE_DIR / str(cfg.get("HISTORY_PROFILE_DIR") or "HistoryProfiles")
        core_dir = BASE_DIR / str(cfg.get("CORE_MEMORY_DIR") or "CoreMemory")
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
        path = BASE_DIR / str(cfg.get("HISTORY_PROFILE_DIR") or "HistoryProfiles") / f"{chat}.md"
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
        listen = _ensure_listening(chat) if level in (1, 2) else \
            {"listening": _is_listening(chat), "persona": "", "added": False}
        return _ok(chat_name=chat, auto_reply=level, listen=listen)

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

    # ------------------------------------------------------------ 应用设置

    settings_fields = [
        {"key": "MODEL", "label": "主模型", "type": "text", "group": "模型"},
        {"key": "DEEPSEEK_BASE_URL", "label": "模型接口地址", "type": "text", "group": "模型"},
        {"key": "DEEPSEEK_API_KEY", "label": "API Key", "type": "secret", "group": "模型"},
        {"key": "TEMPERATURE", "label": "温度（0-1）", "type": "number", "group": "模型"},
        {"key": "MAX_TOKEN", "label": "单次最大输出字数", "type": "number", "group": "模型"},
        {"key": "MAX_GROUPS", "label": "上下文轮数", "type": "number", "group": "模型"},
        {"key": "QUEUE_WAITING_TIME", "label": "消息合并等待（秒）", "type": "number", "group": "回复"},
        {"key": "ENABLE_AUTO_MESSAGE", "label": "主动发消息", "type": "bool", "group": "回复"},
        {"key": "ENABLE_GROUP_AT_REPLY", "label": "群聊被@时回复", "type": "bool", "group": "回复"},
        {"key": "ENABLE_GROUP_KEYWORD_REPLY", "label": "群聊关键词回复", "type": "bool", "group": "回复"},
        {"key": "GROUP_KEYWORD_LIST", "label": "群聊关键词", "type": "list", "group": "回复"},
        {"key": "ENABLE_IMAGE_RECOGNITION", "label": "图片识别", "type": "bool", "group": "能力"},
        {"key": "ENABLE_EMOJI_RECOGNITION", "label": "表情识别", "type": "bool", "group": "能力"},
        {"key": "ENABLE_EMOJI_SENDING", "label": "发送表情包", "type": "bool", "group": "能力"},
        {"key": "ENABLE_ONLINE_API", "label": "联网搜索", "type": "bool", "group": "能力"},
        {"key": "ENABLE_URL_FETCHING", "label": "链接内容抓取", "type": "bool", "group": "能力"},
        {"key": "ENABLE_MEMORY", "label": "记忆功能", "type": "bool", "group": "记忆"},
        {"key": "ENABLE_CONTEXT_FETCH", "label": "注入聊天记录背景", "type": "bool", "group": "记忆"},
        {"key": "ENABLE_REMINDERS", "label": "提醒功能", "type": "bool", "group": "提醒"},
        {"key": "USE_VOICE_CALL_FOR_REMINDERS", "label": "提醒改用语音通话", "type": "bool", "group": "提醒"},
        {"key": "QUIET_TIME_START", "label": "免打扰开始", "type": "text", "group": "免打扰"},
        {"key": "QUIET_TIME_END", "label": "免打扰结束", "type": "text", "group": "免打扰"},
        {"key": "PORT", "label": "WebUI 端口", "type": "number", "group": "系统"},
    ]

    @app.route("/assistant/api/settings")
    @login_required
    def api_settings():
        cfg = _cfg()
        fields = []
        for f in settings_fields:
            val = cfg.get(f["key"])
            if f["type"] == "secret":
                val = _mask_secret(val)
            fields.append({**f, "value": val})
        return _ok(fields=fields, bot=_bot_state())

    @app.route("/assistant/api/settings", methods=["POST"])
    @login_required
    def api_settings_save():
        values = _body().get("values") or {}
        new = {}
        for f in settings_fields:
            key = f["key"]
            if key not in values:
                continue
            val = values[key]
            if f["type"] == "secret":
                if _is_masked(val):
                    continue
                val = str(val).strip()
            elif f["type"] == "bool":
                val = bool(val)
            elif f["type"] == "number":
                try:
                    val = int(val)
                except (TypeError, ValueError):
                    try:
                        val = float(val)
                    except (TypeError, ValueError):
                        return _err(f"{f['label']} 必须是数字")
            elif f["type"] == "list":
                if isinstance(val, str):
                    val = [v.strip() for v in val.replace("，", ",").split(",") if v.strip()]
                else:
                    val = [str(v) for v in (val or [])]
            new[key] = val
        if not new:
            return _err("没有需要保存的改动")
        try:
            _ce().update_config(new)
        except Exception as e:
            return _err(f"写入配置失败：{e}", 500)
        return _ok(updated=sorted(new))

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
        store.set_setting("seeded_chat_contexts", int(time.time()))
        return _ok()


def _safe_name(name: str) -> bool:
    return bool(name) and not any(c in name for c in '\\/:*?"<>|') and not name.startswith(".")


def _mask_secret(val) -> str:
    s = str(val or "")
    if len(s) <= 8:
        return "*" * len(s)
    return s[:4] + "*" * 6 + s[-4:]


def _is_masked(val) -> bool:
    return "*" in str(val or "")

