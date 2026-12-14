"""机器人侧桥接：把收发消息写入助手数据层，并执行 WebUI 排队的指令。

铁律：这里的任何函数都不能让机器人主流程出错——所有异常自行吞掉并记日志。
接入点（bot.py）：
  1. message_listener 收到原始消息   → record_from_message（凡监听必留档，含富媒体）
  2. 语音转写 / 识图描述加工完        → enrich_incoming（回写同一条，不新增）
  3. send_reply 之前                 → should_hold / hold_reply / record_outgoing
  4. 启动线程区                      → start(wx, logger, model_fn)
"""
from __future__ import annotations

import json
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

# WxMessage.type（wxbot._TYPE_MAP + _classify 的产出）→ 消息中心用的类型词表。
# 旧表漏了 emotion/file/location/recall，这四类以前全被兜成 text。
MSG_TYPE_MAP = {
    "text": "text", "image": "image", "voice": "voice", "video": "video",
    "emotion": "emoji", "emoji": "emoji", "animation": "emoji",
    "location": "location", "file": "file", "link": "card", "card": "card",
    "quote": "quote", "merge": "merge", "system": "system", "tickle": "system",
    "recall": "recall", "call": "call",
}

# 需要把本体（图片/音频/视频/文件）解密落盘的类型
MEDIA_KINDS = ("image", "voice", "video", "file")

# 兼容层喂模型时故意把图片/语音正文折成空串，消息中心得有可读的占位标签
TYPE_LABEL = {
    "image": "[图片]", "voice": "[语音]", "video": "[视频]", "emoji": "[动画表情]",
    "location": "[位置]", "merge": "[聊天记录]", "file": "[文件]",
    "card": "[卡片]", "link": "[链接]", "mparticle": "[公众号文章]",
    "miniprogram": "[小程序]", "call": "[音视频通话]", "system": "[系统消息]",
    "recall": "[撤回的消息]", "contact": "[名片]",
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
    threading.Thread(target=_media_loop, name="AssistantMedia", daemon=True).start()
    _log("桥接线程已启动（消息留档 + 媒体下载）")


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

_fail_logged: dict[str, float] = {}
_media_q: list = []
_media_lock = threading.Lock()
_MEDIA_RETRY_MAX = 4


def _warn_once(key: str, msg: str) -> None:
    """记录/下载失败要能看见，但同会话 60s 只报一次，别把日志刷爆。"""
    now = time.time()
    if now - _fail_logged.get(key, 0) < 60:
        return
    _fail_logged[key] = now
    _log(msg, "warning")


def _txt(v) -> str:
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "ignore")
    return str(v or "")


def _tagv(text: str, *names: str) -> str:
    """取微信 XML 里第一个标签值：正文、CDATA、属性三种写法都认。"""
    text = text or ""
    for name in names:
        pats = (
            r"<%s>\s*(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?\s*</%s>" % (name, name),
            r"<%s\s[^>]*>([^<]*)<" % name,
        )
        for pat in pats:
            m = re.search(pat, text, re.S)
            if m and m.group(1).strip():
                return m.group(1).strip()
        m = re.search(r'<%s\b[^>]*\bdata="([^"]+)"' % name, text)
        if m:
            return m.group(1).strip()
    return ""


def _attrv(text: str, tag: str, *attrs: str) -> str:
    """取 <tag ... k="v" ...> 上的属性值（videomsg/playlength 这类信息都在属性里）。"""
    text = text or ""
    m = re.search(r"<%s\b([^>]*)/?>" % re.escape(tag), text, re.S)
    if not m:
        return ""
    head = m.group(1)
    for a in attrs:
        mm = re.search(r'\b%s="([^"]*)"' % re.escape(a), head)
        if mm and mm.group(1).strip():
            return mm.group(1).strip()
    return ""


def _raw_xml(msg) -> str:
    """原始 XML 全文（兼容层喂模型前折成了「[卡片] 标题」，字段只能从这里取）。"""
    try:
        full = msg._full_row() or {}
    except Exception:
        return ""
    out = _txt(full.get("content"))
    if "<" not in out:
        out = "\n".join(t for t in (_txt(full.get("source")),
                                    _txt(full.get("packed_info")), out) if t)
    return out[:store._XML_MAX]


def _card_of(xml: str, mtype: str, summary: str = "") -> tuple[str, str, str, dict]:
    """解析出 (card_kind, title, url, meta)。card_kind 直接当 msg_type 用。"""
    blob = xml or summary or ""
    meta: dict = {}
    if "<refermsg" in blob:
        return ("quote", _tagv(blob, "title"), "",
                {"quote_from": _tagv(blob, "nickname") or _tagv(blob, "fromusername"),
                 "quote_ts": _tagv(blob, "createtime")})
    if "<record" in blob or mtype == "merge":
        return ("merge", _tagv(blob, "title"), "", {})
    if mtype == "location" or "<location" in blob:
        return ("location", _tagv(blob, "poiname") or _attrv(blob, "location", "poiname", "label"),
                "", {"address": _tagv(blob, "label") or _attrv(blob, "location", "label")})
    # 小程序要排在文件前面判：49 型卡片在兼容层统一叫 file，先判 file 就把小程序吃掉了
    if _tagv(blob, "appid") or "weappiconurl" in blob or _tagv(blob, "username").endswith("@app"):
        return ("miniprogram", _tagv(blob, "title"), _tagv(blob, "pagepath"),
                {"appid": _tagv(blob, "appid"),
                 "appname": _tagv(blob, "appname") or _tagv(blob, "title"),
                 "username": _tagv(blob, "username"),
                 "icon": _tagv(blob, "weappiconurl"),
                 "digest": _tagv(blob, "des")})
    if "<bigheadimgurl" in blob or ("<nickname" in blob and "<appmsg" not in blob):
        return ("contact", _tagv(blob, "nickname"), "",
                {"avatar": _tagv(blob, "bigheadimgurl") or _tagv(blob, "smallheadimgurl")})
    if "<wefilename" in blob or _tagv(blob, "fileext") or _tagv(blob, "totallen"):
        name = _tagv(blob, "wefilename") or _tagv(blob, "title")
        return ("file", name, "",
                {"size": _tagv(blob, "totallen"), "ext": _tagv(blob, "fileext"),
                 "md5": _tagv(blob, "md5"), "digest": _tagv(blob, "des")})
    if mtype == "file" and "<appattach" not in blob and "<appmsg" not in blob:
        return ("file", _tagv(blob, "wefilename") or _tagv(blob, "title"), "", {})
    if mtype == "video" or "<videomsg" in blob:
        return ("video", "", "",
                {"duration": _attrv(blob, "videomsg", "playlength", "length")
                 or _tagv(blob, "playlength"),
                 "md5": _attrv(blob, "videomsg", "md5") or _tagv(blob, "md5")})
    if mtype == "voice" or "<voicelength" in blob:
        return ("voice", "", "", {"duration": _tagv(blob, "voicelength"),
                                  "bytes": _tagv(blob, "length")})
    if mtype == "image" or "<img " in blob or "<imgsrc" in blob:
        return ("image", "", "",
                {"md5": _attrv(blob, "img", "md5") or _tagv(blob, "md5"),
                 "bytes": _attrv(blob, "img", "hdlength", "length"),
                 "w": _attrv(blob, "img", "width"), "h": _attrv(blob, "img", "height")})
    if mtype in ("emotion", "emoji") or "<emoji" in blob.lower():
        return ("emoji", _tagv(blob, "title"),
                _attrv(blob, "emoji", "cdnthumburl", "url") or _tagv(blob, "cdnthumburl"),
                {"pic": _attrv(blob, "emoji", "cdnthumburl", "thumburl")
                 or _tagv(blob, "cdnthumburl"),
                 "desc": _attrv(blob, "emoji", "desc")})
    # 链接/公众号要排在 file 兜底前面：49 型卡片在兼容层一律叫 file
    url = _tagv(blob, "url") or _tagv(blob, "linkurl")
    if url.lower().startswith("http"):
        kind = "mparticle" if ("mp.weixin.qq.com" in url or _tagv(blob, "biz_from")) else "link"
        return (kind, _tagv(blob, "title"), url,
                {"digest": _tagv(blob, "des"), "pic": _tagv(blob, "thumburl")})
    if mtype == "file":
        return ("file", _tagv(blob, "wefilename") or _tagv(blob, "title"), "",
                {"size": _tagv(blob, "totallen"), "ext": _tagv(blob, "fileext"),
                 "digest": _tagv(blob, "des")})
    if mtype == "call" or "<voipmsg" in blob:
        return ("call", _tagv(blob, "title"), "", {})
    return (mtype, "", "", meta)


def _media_dir() -> str:
    try:
        store.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return str(store.MEDIA_DIR)


def record_from_message(msg, chat_name: str, *, is_group: bool | None = None) -> int:
    """监听入口的统一留档：凡进入监听的会话，收到/发出的消息一律入库。

    和「要不要回复」无关 —— 群里没 @ 机器人的消息同样记，这是消息中心能
    对上微信客户端的前提。返回消息 id，失败返回 0（绝不让主流程出错）。
    """
    if not chat_name or msg is None:
        return 0
    try:
        raw_type = str(getattr(msg, "type", "") or "text")
        mtype = MSG_TYPE_MAP.get(raw_type, "text")
        attr = str(getattr(msg, "attr", "") or "")
        if attr == "tickle":
            mtype = "system"
        direction = "out" if attr == "self" else "in"
        content = str(getattr(msg, "content", "") or "")
        if is_group is None:
            is_group = str(getattr(getattr(msg, "_chat", None), "_wxid", "") or "") \
                .endswith("@chatroom")
        # 自己发的消息：send_reply / WebUI 手动发送已经记过，微信原库回显别再记一遍
        if direction == "out" and content and store.has_recent_message(
                chat_name, content, "out"):
            return 0
        xml = _raw_xml(msg) if raw_type != "text" else ""
        card, title, url, meta = _card_of(xml, mtype, content)
        if not content and title:
            content = title
        if not content:
            label = TYPE_LABEL.get(card) or TYPE_LABEL.get(mtype) or ""
            dur = str(meta.get("duration") or "").strip()
            if label and dur and card in ("voice", "video"):
                label = f"{label} {dur}″"
            content = label
        if mtype == "quote":
            q = getattr(msg, "quote_content", "") or ""
            if q:
                meta["quote_content"] = str(q)
        if mtype == "merge":
            try:
                recs = msg.get_messages() or []
                meta["records"] = [{"sender": r.get("sender", ""),
                                    "content": str(r.get("content", ""))[:2000]}
                                   for r in recs[:50]]
            except Exception:
                pass
        if mtype == "link":
            url = url or str(getattr(msg, "get_url", lambda: "")() or "")
        ts = int(getattr(msg, "create_time", 0) or time.time())
        row = getattr(msg, "_row", None) or {}
        mid = store.record_message(
            chat_name, direction, content,
            chat_type="group" if is_group else "private",
            sender=str(getattr(msg, "sender", "") or ""),
            sender_wxid=str(getattr(msg, "sender_wxid", "") or ""),
            msg_type=card or mtype, ts=ts,
            local_id=getattr(msg, "local_id", None),
            sort_seq=getattr(msg, "sort_seq", None),
            title=title, url=url, media_meta=meta, xml=xml,
            payload=json.dumps({k: _txt(v)[:2000] for k, v in row.items()},
                               ensure_ascii=False) if row else "",
        )
        if mtype in MEDIA_KINDS or card in MEDIA_KINDS:
            _queue_media(mid, msg, mtype if mtype in MEDIA_KINDS else card)
        if direction == "in":
            _last_incoming_ts[chat_name] = time.time()
        return mid
    except Exception as e:
        _warn_once(f"record:{chat_name}", f"记录消息失败({chat_name}): {e}")
        return 0


def record_incoming(chat_name: str, content: str, msg_type: str = "text",
                    sender: str = "", is_group: bool = False) -> None:
    """兼容旧调用：只有一句话可记的场合（指令、提醒命中）走这里。"""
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
        _warn_once(f"record-in:{chat_name}", f"记录收到的消息失败: {e}")


def enrich_incoming(msg, chat_name: str, content: str, msg_type: str | None = None) -> None:
    """处理链加工完（语音转写、识图描述）后回写入口记下的那条消息。

    入口记录保证「凡监听必留档」，这里只负责让留档内容跟客户端看到的一样全；
    回写不上就退化成直接插入，总之不能丢。
    """
    if not chat_name or not content:
        return
    try:
        raw_type = str(getattr(msg, "type", "") or "text")
        mtype = MSG_TYPE_MAP.get(raw_type, "text")
        n = store.enrich_message(chat_name, getattr(msg, "local_id", None),
                                 content=str(content),
                                 msg_type=MSG_TYPE_MAP.get(str(msg_type or ""), None))
        if n:
            return
        is_group = str(getattr(getattr(msg, "_chat", None), "_wxid", "") or "") \
            .endswith("@chatroom")
        store.record_message(chat_name, "in", str(content),
                             chat_type="group" if is_group else "private",
                             sender=str(getattr(msg, "sender", "") or ""),
                             sender_wxid=str(getattr(msg, "sender_wxid", "") or ""),
                             msg_type=mtype,
                             ts=int(getattr(msg, "create_time", 0) or time.time()),
                             local_id=getattr(msg, "local_id", None),
                             sort_seq=getattr(msg, "sort_seq", None))
    except Exception as e:
        _warn_once(f"enrich:{chat_name}", f"回写消息失败: {e}")


def record_outgoing(chat_name: str, content: str, *, sender: str = "",
                    is_group: bool = False, source: str = "auto",
                    ts: int | None = None) -> None:
    if not chat_name or not content:
        return
    try:
        started = _last_incoming_ts.get(chat_name)
        latency = int((time.time() - started) * 1000) if started else 0
        mid = store.record_message(chat_name, "out", str(content),
                                   chat_type="group" if is_group else "private",
                                   sender=str(sender or ""), msg_type="text",
                                   ts=ts)
        store.record_reply(chat_name, str(content), source=source,
                           model=_model_name(), latency_ms=latency, message_id=mid)
    except Exception as e:
        _warn_once(f"record-out:{chat_name}", f"记录发出的回复失败: {e}")


def _queue_media(mid: int, msg, kind: str) -> None:
    if not mid:
        return
    with _media_lock:
        if len(_media_q) >= 500:
            del _media_q[:len(_media_q) - 500]
        _media_q.append({"mid": mid, "msg": msg, "kind": kind, "tries": 0,
                         "not_before": 0.0})


def _rel_media(path: str) -> tuple[str, int]:
    """把落盘路径换算成 data/media 下的相对路径，供 WebUI 静态路由发文件。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    root = str(store.MEDIA_DIR)
    try:
        if os.path.commonpath([os.path.abspath(path), root]) == os.path.abspath(root):
            return (os.path.relpath(path, root).replace("\\", "/"), size)
    except (ValueError, OSError):
        pass
    dst = os.path.join(root, os.path.basename(path))
    try:
        import shutil
        os.makedirs(root, exist_ok=True)
        shutil.copy2(path, dst)
        return (os.path.basename(dst), size)
    except Exception as e:
        _warn_once("media:copy", f"媒体归档失败({os.path.basename(path)}): {e}")
        return ("", size)


def _do_media(job: dict) -> bool:
    """下载一条消息的本体。返回 True 表示不再重试。"""
    msg = job.get("msg")
    kind = job.get("kind") or "image"
    mid = int(job.get("mid") or 0)
    chat = getattr(msg, "_chat", None)
    wxid = str(getattr(chat, "_wxid", "") or "")
    lid = getattr(msg, "local_id", None)
    media = getattr(_wx, "_media", None)
    if not (mid and wxid and lid and media is not None):
        return True
    try:
        if kind == "voice":
            path = media.download_voice(wxid, lid, _media_dir(), to_wav=True)
        else:
            path = media.download_media(wxid, lid, _media_dir())
    except Exception as e:
        _warn_once(f"media:{kind}", f"{kind} 下载异常({wxid}/{lid}): {e}")
        path = None
    if not path:
        tries = int(job.get("tries", 0)) + 1
        if tries >= _MEDIA_RETRY_MAX:
            _warn_once(f"media-missing:{wxid}", f"{kind} 本体不在本地（已试 {tries} 次）")
            return True
        job["tries"] = tries
        job["not_before"] = time.time() + 180 * tries
        return False
    rel, size = _rel_media(str(path))
    meta = {}
    try:
        cur = store.get_message(mid) or {}
        meta = store._json_loads(cur.get("media_meta") or "{}", {}) or {}
    except Exception:
        meta = {}
    meta["bytes"] = size
    store.update_message_media(mid, media_kind=kind, media_path=rel, media_meta=meta)
    return True


def _process_media(max_jobs: int = 3) -> None:
    now = time.time()
    with _media_lock:
        jobs = [j for j in _media_q if j.get("not_before", 0) <= now][:max_jobs]
    if not jobs:
        return
    for job in jobs:
        try:
            done = _do_media(job)
        except Exception as e:
            _warn_once("media:loop", f"媒体任务失败: {e}")
            done = True
        if done:
            with _media_lock:
                if job in _media_q:
                    _media_q.remove(job)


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


def reply_without_at(chat_name: str) -> bool:
    """这个群是否允许不 @ 也自动回复（默认关闭 = 必须 @ 或命中关键词）。"""
    try:
        contact = store.get_contact(chat_name) or {}
        return bool(int(contact.get("reply_without_at", 0) or 0))
    except Exception:
        return False


def should_drop(chat_name: str) -> bool:
    """该联系人设成「不回复」：只记录消息，既不发也不进待办。"""
    try:
        contact = store.get_contact(chat_name) or {}
        return int(contact.get("auto_reply", 1)) == 0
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

def _media_loop() -> None:
    """媒体下载单独一条线程：解密落盘是阻塞 IO，不能拖累待办/outbox。"""
    while True:
        try:
            _process_media()
        except Exception as e:
            _warn_once("media:loop", f"媒体线程异常: {e}")
        time.sleep(2)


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
            elif kind == "add_reminder":
                ok, result = _cmd_add_reminder(item)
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


def _cmd_add_reminder(item: dict) -> tuple[bool, str]:
    payload = item.get("payload") or {}
    if not _reminder_ops or "add" not in _reminder_ops:
        return False, "机器人未提供提醒接口"
    return _reminder_ops["add"](payload.get("reminder") or {})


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
