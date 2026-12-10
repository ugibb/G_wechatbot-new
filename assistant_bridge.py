"""机器人侧桥接：把收发消息写入助手数据层，并执行 WebUI 排队的指令。

铁律：这里的任何函数都不能让机器人主流程出错——所有异常自行吞掉并记日志。
接入点（bot.py）：
  1. handle_wxauto_message 开头      → record_incoming
  2. send_reply 之前                 → should_hold / hold_reply / record_outgoing
  3. 启动线程区                      → start(wx, logger, model_fn)
"""
from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

import assistant_store as store

BASE_DIR = Path(__file__).resolve().parent

_wx = None
_logger = None
_model_fn = None
_reminder_ops = None
_started = False
_start_lock = threading.Lock()

_last_incoming_ts: dict[str, float] = {}
_sent_times: list[float] = []

MSG_TYPE_MAP = {
    "text": "text", "image": "image", "voice": "voice", "video": "video",
    "link": "card", "quote": "text", "merge": "card", "emoji": "emoji",
    "animation": "emoji", "tickle": "system", "system": "system", "call": "call",
}

STYLE_PROMPT = (
    "你是聊天风格分析专家。下面是「本人」与他人的微信聊天记录。"
    "请只总结本人（发送方）的说话风格，输出 Markdown，包含：语气特征、常用口头禅、"
    "句子长度习惯、标点与表情习惯、回复节奏、应当避免的表达。"
    "只写结论，不要复述聊天内容，不要编造。"
)


def _log(msg: str, level: str = "info") -> None:
    try:
        if _logger is not None:
            getattr(_logger, level, _logger.info)(f"[助手] {msg}")
    except Exception:
        pass


def start(wx=None, logger=None, model_fn=None, reminder_ops=None) -> None:
    """启动桥接后台线程（幂等）。wx 用于发消息/读会话，model_fn 用于生成风格档案。"""
    global _wx, _logger, _model_fn, _reminder_ops, _started
    with _start_lock:
        _wx = wx
        _logger = logger
        _model_fn = model_fn
        _reminder_ops = reminder_ops
        if _started:
            return
        _started = True
    try:
        store.init_db()
        store.record_heartbeat(status="online", pid=os.getpid(), started_ts=int(time.time()))
    except Exception as e:
        _log(f"初始化数据库失败: {e}", "warning")
    threading.Thread(target=_loop, name="AssistantBridge", daemon=True).start()
    _log("桥接线程已启动")


def _settings() -> dict:
    try:
        return store.effective_settings()
    except Exception:
        return dict(store.DEFAULT_SETTINGS)


def _model_name() -> str:
    try:
        import config
        return str(getattr(config, "MODEL", "") or "")
    except Exception:
        return ""


# ---------------------------------------------------------------- 消息记录

def record_incoming(chat_name: str, content: str, msg_type: str = "text",
                    sender: str = "", is_group: bool = False) -> None:
    if not chat_name or not content:
        return
    try:
        _last_incoming_ts[chat_name] = time.time()
        store.record_message(
            chat_name, "in", str(content),
            chat_type="group" if is_group else "private",
            sender=str(sender or ""),
            msg_type=MSG_TYPE_MAP.get(str(msg_type or "text"), "text"),
        )
    except Exception as e:
        _log(f"记录收到的消息失败: {e}", "debug")


def record_outgoing(chat_name: str, content: str, *, sender: str = "",
                    is_group: bool = False, source: str = "auto") -> None:
    if not chat_name or not content:
        return
    try:
        started = _last_incoming_ts.get(chat_name)
        latency = int((time.time() - started) * 1000) if started else 0
        mid = store.record_message(chat_name, "out", str(content),
                                   chat_type="group" if is_group else "private",
                                   sender=str(sender or ""), msg_type="text")
        store.record_reply(chat_name, str(content), source=source,
                           model=_model_name(), latency_ms=latency, message_id=mid)
    except Exception as e:
        _log(f"记录发出的回复失败: {e}", "debug")


# ---------------------------------------------------------------- 知识注入

def knowledge_block(chat_name: str, message: str) -> str:
    """命中知识库时返回要追加到系统提示词的参考资料块；未命中返回空串。

    走系统提示词而不是改写用户消息，避免把参考资料写进聊天上下文。
    """
    try:
        if not _settings().get("knowledge_enabled"):
            return ""
        hits = store.match_knowledge(str(message or ""), limit=2)
        if not hits:
            return ""
        for h in hits:
            store.bump_knowledge_refs(h["id"])
        refs = "\n".join(f"- {h['title']}：{str(h['content'])[:300]}" for h in hits)
        _log(f"命中知识库 {len(hits)} 条（{chat_name}）")
        return f"【参考资料（请据此回答，不要编造）】\n{refs}"
    except Exception as e:
        _log(f"知识检索失败: {e}", "debug")
        return ""


# ---------------------------------------------------------------- 待确认判定

def _in_quiet_hours(s: dict) -> bool:
    try:
        now = time.strftime("%H:%M")
        start, end = str(s.get("quiet_start") or "22:00"), str(s.get("quiet_end") or "08:00")
        return start <= now < end if start <= end else (now >= start or now < end)
    except Exception:
        return False


def _rate_limited(s: dict) -> bool:
    try:
        limit = int(s.get("max_per_minute") or 0)
        if limit <= 0:
            return False
        cutoff = time.time() - 60
        _sent_times[:] = [t for t in _sent_times if t >= cutoff]
        return len(_sent_times) >= limit
    except Exception:
        return False


def should_hold(chat_name: str, incoming: str, reply: str) -> tuple[bool, list[str]]:
    """判断这条回复是否要先挂起等人工确认。返回 (是否挂起, 风险标签)。"""
    try:
        s = _settings()
        tags: list[str] = []
        contact = store.get_contact(chat_name) or {}
        auth = int(contact.get("auto_reply", 1))

        if not s.get("auto_reply_master", True):
            tags.append("自动回复总开关已关闭")
        if auth == 0:
            tags.append("未授权联系人")
        elif auth == 2:
            tags.append("该联系人需人工确认")

        mode = str(s.get("confirm_mode") or "risk")
        if mode == "all":
            tags.append("全部回复需确认")
        elif mode == "risk":
            text = f"{incoming or ''}\n{reply or ''}"
            hits = [k for k in (s.get("risk_keywords") or []) if k and k in text]
            if hits:
                tags.append("敏感词：" + "、".join(hits[:3]))

        for rule in store.list_auth_rules():
            if not rule.get("enabled"):
                continue
            kw = str(rule.get("keyword") or "")
            action = str(rule.get("action") or "")
            if kw and kw in f"{incoming or ''}\n{reply or ''}" and ("确认" in action or "confirm" in action):
                tags.append(f"规则：{kw}")

        if s.get("quiet_hold") and _in_quiet_hours(s):
            tags.append("免打扰时段")
        if _rate_limited(s):
            tags.append("超出每分钟回复上限")

        return bool(tags), tags
    except Exception as e:
        _log(f"判定是否挂起失败: {e}", "debug")
        return False, []


def hold_reply(chat_name: str, incoming: str, reply: str, *, sender: str = "",
               is_group: bool = False, tags: list[str] | None = None) -> None:
    try:
        todo_id = store.create_todo(
            chat_name, str(incoming or ""), str(reply or ""),
            chat_type="group" if is_group else "private",
            sender=str(sender or ""), risk=tags or [],
        )
        _log(f"回复已挂起为待办 #{todo_id}（{chat_name}）：{'; '.join(tags or [])}")
    except Exception as e:
        _log(f"创建待办失败: {e}", "warning")


# ---------------------------------------------------------------- 后台循环

def _loop() -> None:
    last_beat = time.time()
    tick = 0
    while True:
        try:
            now = time.time()
            delta = int(min(30, max(0, now - last_beat)))
            last_beat = now
            tick += 1
            if tick % 10 == 1:
                _refresh_self_info()
            store.record_heartbeat(status="online", pid=os.getpid(),
                                   wechat_version=_wechat_version())
            store.add_online_seconds(delta)
            _process_todos()
            _process_outbox()
        except Exception as e:
            _log(f"桥接循环异常: {e}", "warning")
        time.sleep(3)


_wechat_ver_cache: tuple[str, float] = ("", 0.0)


def _wechat_version() -> str:
    """读取正在运行的微信客户端文件版本（10 分钟缓存）。"""
    global _wechat_ver_cache
    ver, ts = _wechat_ver_cache
    if time.time() - ts < 600:
        return ver
    _wechat_ver_cache = ("", time.time())
    try:
        import psutil
        import win32api
        for proc in psutil.process_iter(["name", "exe"]):
            if (proc.info.get("name") or "").lower() not in ("wechat.exe", "weixin.exe"):
                continue
            exe = proc.info.get("exe")
            if not exe:
                continue
            info = win32api.GetFileVersionInfo(exe, "\\")
            ms, ls = info["FileVersionMS"], info["FileVersionLS"]
            ver = (f"{win32api.HIWORD(ms)}.{win32api.LOWORD(ms)}."
                   f"{win32api.HIWORD(ls)}.{win32api.LOWORD(ls)}")
            _wechat_ver_cache = (ver, time.time())
            return ver
    except Exception:
        pass
    return ""


def _refresh_self_info() -> None:
    """从微信本地库读取当前登录账号昵称/微信号，写进设置供界面展示。"""
    try:
        db = getattr(_wx, "_db", None)
        if db is None:
            return
        info = db.get_self_info() or {}
        nick = str(info.get("nick_name") or "").strip()
        wxid = str(info.get("username") or "").strip()
        if nick and store.get_setting("account_name") != nick:
            store.set_setting("account_name", nick)
            _log(f"识别到微信账号：{nick}")
        if wxid and store.get_setting("account_wxid") != wxid:
            store.set_setting("account_wxid", wxid)
    except Exception:
        pass


def _send(chat_name: str, content: str) -> bool:
    if _wx is None:
        return False
    try:
        return bool(_wx.SendMsg(msg=content, who=chat_name))
    except Exception as e:
        _log(f"发送失败（{chat_name}）: {e}", "warning")
        return False


def _process_todos() -> None:
    for todo in store.claim_passed_todos():
        content = (todo.get("final_content") or todo.get("suggest") or "").strip()
        if not content:
            store.mark_todo_failed(todo["id"])
            continue
        if _send(todo["chat_name"], content):
            _sent_times.append(time.time())
            source = "edited" if todo.get("final_content") and todo["final_content"] != todo["suggest"] else "confirmed"
            mid = store.record_message(todo["chat_name"], "out", content,
                                       chat_type=todo.get("chat_type") or "private")
            store.record_reply(todo["chat_name"], content, source=source,
                               model=_model_name(), message_id=mid, todo_id=todo["id"])
            store.mark_todo_sent(todo["id"])
            _log(f"待办 #{todo['id']} 已发送（{todo['chat_name']}）")
        else:
            store.mark_todo_failed(todo["id"])
            _log(f"待办 #{todo['id']} 发送失败，已退回待处理", "warning")


def _process_outbox() -> None:
    for item in store.claim_outbox():
        kind = item.get("kind")
        try:
            if kind == "send":
                ok, result = _cmd_send(item)
            elif kind == "refresh_contacts":
                ok, result = _cmd_refresh_contacts()
            elif kind == "learn_style":
                ok, result = _cmd_learn(item)
            elif kind == "cancel_reminder":
                ok, result = _cmd_cancel_reminder(item)
            else:
                ok, result = False, f"未知指令：{kind}"
        except Exception as e:
            ok, result = False, str(e)
        store.complete_outbox(item["id"], ok=ok, result=str(result))


def _cmd_send(item: dict) -> tuple[bool, str]:
    payload = item.get("payload") or {}
    chat_name = item.get("chat_name") or payload.get("chat_name") or ""
    content = str(payload.get("content") or "").strip()
    if not chat_name or not content:
        return False, "缺少联系人或内容"
    if not _send(chat_name, content):
        return False, "微信发送失败"
    _sent_times.append(time.time())
    mid = store.record_message(chat_name, "out", content, chat_type="private")
    store.record_reply(chat_name, content, source="manual", model="", message_id=mid)
    return True, "已发送"


def _cmd_cancel_reminder(item: dict) -> tuple[bool, str]:
    match = (item.get("payload") or {}).get("match") or {}
    if not _reminder_ops or "remove" not in _reminder_ops:
        return False, "机器人未提供提醒接口"
    if not str(match.get("content") or "").strip():
        return False, "缺少提醒标识"
    return _reminder_ops["remove"](match)


def _cmd_refresh_contacts() -> tuple[bool, str]:
    if _wx is None:
        return False, "微信未连接"
    chats = _wx.GetAllSubWindow() or []
    count = 0
    for chat in chats:
        name = (getattr(chat, "who", "") or getattr(chat, "nickname", "") or "").strip()
        wxid = str(getattr(chat, "_wxid", "") or "")
        if not name:
            continue
        store.save_contact(name, chat_type="group" if wxid.endswith("@chatroom") else "private",
                           wxid=wxid)
        count += 1
    return True, f"已同步 {count} 个会话"


def _profile_dir() -> Path:
    try:
        import config
        folder = str(getattr(config, "HISTORY_PROFILE_DIR", "HistoryProfiles") or "HistoryProfiles")
    except Exception:
        folder = "HistoryProfiles"
    return BASE_DIR / folder


def _cmd_learn(item: dict) -> tuple[bool, str]:
    payload = item.get("payload") or {}
    chat_name = item.get("chat_name") or payload.get("chat_name") or ""
    if not chat_name:
        return False, "缺少联系人"
    if _wx is None:
        return False, "微信未连接"
    if _model_fn is None:
        return False, "未配置模型"
    _uname, text = _wx.GetHistoryText(chat_name, limit=200, max_chars=20000)
    if not text:
        return False, "读不到该会话的聊天记录"
    messages = [
        {"role": "system", "content": STYLE_PROMPT},
        {"role": "user", "content": f"以下是本人与「{chat_name}」的聊天记录：\n\n{text}"},
    ]
    profile = str(_model_fn(messages, "style_profile") or "").strip()
    if not profile:
        return False, "模型未返回内容"
    safe = re.sub(r'[\\/:*?"<>|]', "_", chat_name)
    folder = _profile_dir()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{safe}.md").write_text(profile, encoding="utf-8")
    (folder / f"{safe}.md.meta").write_text(str(int(time.time())), encoding="utf-8")
    _log(f"风格档案已生成：{chat_name}（{len(profile)} 字）")
    return True, f"已生成风格档案（{len(profile)} 字）"
