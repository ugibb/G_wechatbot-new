"""机器人侧桥接：把收发消息写入助手数据层，并执行 WebUI 排队的指令。

铁律：这里的任何函数都不能让机器人主流程出错——所有异常自行吞掉并记日志。
接入点（bot.py）：
  1. message_listener 收到原始消息   → record_from_message（凡监听必留档，含富媒体）
  2. 语音转写 / 识图描述加工完        → enrich_incoming（回写同一条，不新增）
  3. send_reply 之前                 → should_hold / hold_reply / record_outgoing
  4. 启动线程区                      → start(wx, logger, model_fn)
"""
from __future__ import annotations

import html
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import assistant_store as store

BASE_DIR = Path(__file__).resolve().parent

_wx = None
_logger = None
_model_fn = None
_reminder_ops = None
_ensure_window = None
_started = False
_start_lock = threading.Lock()

_last_incoming_ts: dict[str, float] = {}
_sent_times: list[float] = []

# 失联告警（方案 C：只告警，不动自动登录、不碰会话权限）
_ALERT_CHAT = "文件传输助手"   # 只发给自己，不惊动任何联系人
_ALERT_GAP = 600              # 掉线 10 分钟以上才说，手动重启不刷屏

# 桌面不可用（锁屏 / RDP 会话断开）时的补发退避。告警和漏掉的回复都只靠 outbox
# 这一张表活着：进程重启、看门狗自杀都不会把它们从内存里带走。
# 第 0 档刻意 ≥60s：假超时的场景里，同一条消息的 self 回显落库可能滞后 1~2 分钟，
# 给 _cmd_send 的防重闸门留出读到流水的时间窗，别把已投递的消息再发一遍。
_SEND_BACKOFF = (60, 90, 180, 300, 600, 900)    # 第 n 次失败后隔这么久再试
_SEND_MAX_AGE = 7200                          # 超过 2 小时的回复已经不合时宜，不再补
_DEAD_DESKTOP = ("screen grab", "抓不到屏幕", "桌面不可用", "no rendering", "会话不可用")
# 宿主看门狗在 UI 卡满 180s 时直接自杀重启，会把整个 bot 拖瘫。补发自己先在 45s 撒手，
# 把「卡住」变「这次没发出去」，退避重投的账才轮得到我们来算。通道未就绪同理：启动头几秒
# wx 还没挂上，这时判死等于把刚重启回来的补发回复丢掉。
_SEND_WAIT = 45
_STUCK_UI = ("发送超时", "通道未就绪", "执行超时")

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


def _queue_alert(text: str) -> None:
    store.create_outbox("send", chat_name=_ALERT_CHAT, payload={"content": text})


def _dead_desktop(result: str) -> bool:
    """区分「现在发不出去」和「这条内容有问题」——只有前者值得退避重投。"""
    low = str(result or "").lower()
    return any(m in low or m in str(result or "") for m in _DEAD_DESKTOP)


def _defer_send(item: dict, result: str) -> bool:
    """桌面不可用／UI 卡死导致的失败：压后退避重投，别把它记成终态失败。

    等有人把会话桌面接回来（重连 RDP / 解锁）就能自动补上，用户看到的不再是永远沉默。
    超过 2 小时的回复已经不合时宜，那时宁可让它失败在队列里可查。
    """
    tries = int(item.get("tries") or 0)
    age = int(time.time()) - int(item.get("ts") or 0)
    if age > _SEND_MAX_AGE or tries >= len(_SEND_BACKOFF):
        return False
    delay = _SEND_BACKOFF[tries]
    if item.get("kind") in ("welcome_card", "plugin_cmd"):
        # 图片回显比文本慢得多（实测滞后 3 分钟）：这类重投至少隔 180s，
        # 给首张的 [图片] 回显赶在闸门前落库，别把「没等到确认」变成给用户发两遍。
        delay = max(180, delay)
    why = str(result or "").strip()[:40] or "桌面不可用"
    if not store.defer_outbox(item["id"], delay=delay,
                              result="%s，%d 秒后重投（第 %d 次）" % (why, delay, tries + 1)):
        return False
    _log("发送通道暂不可用，已压后重投 #%s（%ds 后第 %d 次）：%s"
         % (item["id"], delay, tries + 1, str(item.get("payload", {}).get("content") or "")[:24]))
    return True


def _offline_alert(prev: dict, back: dict) -> None:
    """重新上线后把失联空窗说清楚。

    电脑重启/进程被杀期间机器人不在微信里，用户只能从「它没回消息」反推。
    这里只在恢复后给自己发一条提醒（文件传输助手），不改自动登录、不碰会话权限。
    """
    try:
        if not _settings().get("offline_alert", True):
            return
        last = int((prev or {}).get("ts") or 0)
        now = int(time.time())
        gap = now - last
        if last and gap < _ALERT_GAP:
            return
        orphans = int((back or {}).get("outbox") or 0) + int((back or {}).get("todos") or 0)
        if last:
            span = "%s → %s" % (time.strftime("%m-%d %H:%M", time.localtime(last)),
                                time.strftime("%m-%d %H:%M", time.localtime(now)))
            head = "我重新上线了，中间断了 %d 分钟（%s）。" % (int(round(gap / 60.0)), span)
        else:
            head = "我刚上线，之前没有在线记录（电脑重启后一直没人登录）。"
        tail = ("有 %d 条当时没发出去，已经退回队列重发。" % orphans) if orphans \
            else "没发现积压没发出去的消息。"
        msg = head + tail
        _queue_alert(msg)
        _log("失联告警已排队：%s" % msg)
    except Exception as e:
        _log(f"失联告警写入失败: {e}", "warning")


def start(wx=None, logger=None, model_fn=None, reminder_ops=None,
          ensure_window=None) -> None:
    """启动桥接后台线程（幂等）。wx 用于发消息/读会话，model_fn 用于生成风格档案。

    ensure_window 由 bot 注入：微信主窗最小化时 UIA 抓不到渲染区，收消息走本地库照常，
    回消息却会静默失败甚至把全局 UI 锁冻住，所以每次驱动界面之前都还原一次。
    """
    global _wx, _logger, _model_fn, _reminder_ops, _ensure_window, _started
    with _start_lock:
        _wx = wx
        _logger = logger
        _model_fn = model_fn
        _reminder_ops = reminder_ops
        if ensure_window is not None:
            _ensure_window = ensure_window
        if _started:
            return
        _started = True
    try:
        store.init_db()
        prev = store.get_heartbeat()          # 先取上一次心跳，才能算出这段空窗
        store.record_heartbeat(status="online", pid=os.getpid(), started_ts=int(time.time()))
        back = store.reclaim_orphans()
        if back.get("outbox") or back.get("todos"):
            _log(f"上次进程遗留的任务已退回队列：补发 {back.get('outbox', 0)} 条、待办 {back.get('todos', 0)} 条")
        _offline_alert(prev, back)
    except Exception as e:
        _log(f"初始化数据库失败: {e}", "warning")
    threading.Thread(target=_loop, name="AssistantBridge", daemon=True).start()
    threading.Thread(target=_media_loop, name="AssistantMedia", daemon=True).start()
    threading.Thread(target=_vidfetch_loop, name="AssistantVideoFetch", daemon=True).start()
    _log("桥接线程已启动（消息留档 + 媒体下载 + 视频截获）")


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
# 视频本体要等「播放」才落盘，落盘后要能马上截住：前密后疏的重试节奏
_VIDEO_RETRY_MAX = 10
_VIDEO_BACKOFF = (15, 30, 60, 120, 300, 600, 600, 900, 900)


def _media_retry_max(kind: str) -> int:
    return _VIDEO_RETRY_MAX if kind == "video" else _MEDIA_RETRY_MAX


def _retry_delay(kind: str, tries: int) -> int:
    if kind == "video":
        return _VIDEO_BACKOFF[min(max(int(tries), 1) - 1, len(_VIDEO_BACKOFF) - 1)]
    return 180 * int(tries)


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


_REF_TYPE_KIND = {"3": "image", "34": "voice", "43": "video",
                  "47": "emoji", "41": "link", "6": "file"}
_REF_TYPE_LABEL = {"3": "[图片]", "34": "[语音]", "43": "[视频]",
                   "47": "[动画表情]", "41": "[链接]", "6": "[文件]"}


def _refermsg_of(blob: str) -> dict:
    """解析引用卡片的 <refermsg>：被引用者 wxid/昵称、类型、正文（转义 XML 会解开）。"""
    m = re.search(r"<refermsg>(.*?)</refermsg>", blob or "", re.S)
    if not m:
        return {}
    rm = m.group(1)
    ref = {"wxid": _tagv(rm, "chatusr") or _tagv(rm, "fromusr"),
           "name": _tagv(rm, "displayname"),
           "rtype": _tagv(rm, "type").strip(),
           "rts": _tagv(rm, "createtime")}
    cm = re.search(r"<content>(.*?)</content>", rm, re.S)
    inner = html.unescape(cm.group(1)).strip() if cm else ""
    kind = _REF_TYPE_KIND.get(ref["rtype"], "")
    xmlish = inner.startswith("<?xml") or "<msg" in inner[:200]
    if xmlish or not inner:
        # 文档/名片等引用（type 49/6…）XML 里没 md5 也要按本体处理，绝不能当纯文本
        if not kind:
            kind = "file" if "<appmsg" in inner or "<fileext" in inner else "other"
        ref["kind"] = kind
        md5 = re.search(r'md5="([0-9a-fA-F]{32})"', inner)
        if md5:
            ref["md5"] = md5.group(1).lower()
        if kind == "file":
            ttl = _tagv(inner, "title")
            ref["label"] = ("[文件] " + ttl) if ttl else "[文件]"
        elif kind == "other":
            ref["label"] = "[消息]"
    else:
        ref["kind"] = "text"
        ref["text"] = inner
    return ref


def _name_of_wxid(wxid: str) -> str:
    """wxid → 昵称：通讯录表优先，其次历史消息里登记过的 sender。查不到回空。"""
    if not wxid:
        return ""
    try:
        for c in store.list_contacts(keyword=wxid, limit=50):
            if str(c.get("wxid") or "").lower() == wxid.lower():
                nm = str(c.get("remark") or c.get("chat_name") or "").strip()
                if nm:
                    return nm
        con = store._connect()
        try:
            row = con.execute(
                "SELECT sender FROM messages WHERE sender_wxid=? "
                "AND sender<>'' AND sender<>? ORDER BY ts DESC LIMIT 1",
                (wxid, wxid)).fetchone()
        finally:
            con.close()
        if row:
            return str(row[0])
    except Exception:
        pass
    return ""


def _quote_thumb(chat_name: str, md5: str) -> tuple[str, str]:
    """被引用的图片/视频若已归档在本会话，按 XML md5 找回本体（缩略展示用）。"""
    if not chat_name or not md5:
        return "", ""
    try:
        con = store._connect()
        try:
            row = con.execute(
                "SELECT media_path, msg_type FROM messages WHERE chat_name=? "
                "AND media_path<>'' AND (xml LIKE ? OR payload LIKE ?) "
                "ORDER BY ts DESC LIMIT 1",
                (chat_name, f'%md5="{md5}"%', f'%md5="{md5}"%')).fetchone()
        finally:
            con.close()
        if row:
            return str(row[0]), str(row[1])
    except Exception:
        pass
    return "", ""


def _quote_by_time(chat_name: str, kind: str, ts: int) -> tuple[str, str]:
    """语音等引用 XML 里没有 md5，按引用时间 ±3 秒回查本会话同类型已归档本体。"""
    if not chat_name or not kind or not ts:
        return "", ""
    try:
        con = store._connect()
        try:
            row = con.execute(
                "SELECT media_path, msg_type FROM messages WHERE chat_name=? "
                "AND msg_type=? AND media_path<>'' AND ABS(ts-?)<=3 "
                "ORDER BY ABS(ts-?) LIMIT 1",
                (chat_name, kind, ts, ts)).fetchone()
        finally:
            con.close()
        if row:
            return str(row[0]), str(row[1])
    except Exception:
        pass
    return "", ""


def _quote_original(chat_name: str, ref: dict) -> dict | None:
    """查被引用消息的留档原行：md5 优先，其次引用时间±3s＋类型。

    与 _quote_thumb 不同，不要求 media_path 非空——本体下载失败时
    识别文本缓存仍可能在，引用解析优先吃缓存。
    """
    if not chat_name or not ref:
        return None
    try:
        con = store._connect()
        try:
            row = None
            md5 = str(ref.get("md5") or "")
            if md5:
                row = con.execute(
                    "SELECT id, msg_type, media_path, media_meta FROM messages "
                    "WHERE chat_name=? AND (xml LIKE ? OR payload LIKE ?) "
                    "ORDER BY ts DESC LIMIT 1",
                    (chat_name, f'%md5="{md5}"%', f'%md5="{md5}"%')).fetchone()
            if row is None:
                kind = str(ref.get("kind") or "")
                ts = int(ref.get("rts") or 0)
                if kind and ts:
                    row = con.execute(
                        "SELECT id, msg_type, media_path, media_meta FROM messages "
                        "WHERE chat_name=? AND msg_type=? AND ABS(ts-?)<=3 "
                        "ORDER BY ABS(ts-?) LIMIT 1",
                        (chat_name, kind, ts, ts)).fetchone()
            return dict(row) if row else None
        finally:
            con.close()
    except Exception:
        return None


def attach_recognition(chat_name: str, local_id, text: str, source: str) -> None:
    """把识图/语音转写文本回写进原消息 media_meta（尽力而为，绝不影响主流程）。

    之后这条媒体被引用时 quote_resolver 直接复用，不再调模型。
    """
    if not chat_name or local_id is None or not text:
        return
    try:
        con = store._connect()
        try:
            row = con.execute(
                "SELECT id, media_meta FROM messages WHERE chat_name=? AND local_id=? "
                "ORDER BY ts DESC LIMIT 1", (chat_name, int(local_id))).fetchone()
            if not row:
                return
            meta = store._json_loads(row["media_meta"] or "{}", {}) or {}
            meta["recognized_text"] = str(text)[:2000]
            meta["recognized_source"] = source
            meta["recognized_ts"] = int(time.time())
            con.execute("UPDATE messages SET media_meta=? WHERE id=?",
                        (json.dumps(meta, ensure_ascii=False), row["id"]))
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def _card_of(xml: str, mtype: str, summary: str = "") -> tuple[str, str, str, dict]:
    """解析出 (card_kind, title, url, meta)。card_kind 直接当 msg_type 用。"""
    blob = xml or summary or ""
    meta: dict = {}
    if "<refermsg" in blob:
        ref = _refermsg_of(blob)
        qmeta = {"quote_ts": ref.get("rts") or _tagv(blob, "createtime")}
        if ref.get("wxid"):
            qmeta["quote_wxid"] = ref["wxid"]
            qmeta["quote_from"] = (ref.get("name")
                                   or _name_of_wxid(ref["wxid"]) or ref["wxid"])
        qmeta["quote_kind"] = ref.get("kind") or "text"
        if ref.get("kind") == "text":
            qmeta["quote_text"] = ref.get("text", "")[:2000]
        elif ref.get("md5"):
            qmeta["quote_md5"] = ref["md5"]
        if ref.get("label"):
            qmeta["quote_label"] = ref["label"]
        if ref.get("rtype"):
            qmeta["quote_ref_type"] = ref["rtype"]
        return ("quote", _tagv(blob, "title"), "", qmeta)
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


def _media_dir(kind: str = "image") -> str:
    d = store.MEDIA_DIR / ("stickers" if kind == "emoji" else "received")
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return str(d)


def _flatten_media(path: str, base_dir: str) -> str:
    """wechatauto 的 download_file 会把文件类本体放进 <保存目录>/<md5>/ 子目录；
    统一上移平铺到桶目录，让 received/ 下所有本体同层。
    同名同尺寸视为同一文件复用旧本体；同名不同内容保留子目录，绝不覆盖。"""
    try:
        parent = os.path.dirname(path)
        if os.path.normcase(os.path.abspath(parent)) == os.path.normcase(os.path.abspath(base_dir)):
            return path
        target = os.path.join(base_dir, os.path.basename(path))
        if os.path.exists(target):
            try:
                if os.path.getsize(target) == os.path.getsize(path):
                    os.remove(path)
                    return target
            except OSError:
                return path
            return path
        shutil.move(path, target)
        try:
            if not os.listdir(parent):
                os.rmdir(parent)
        except OSError:
            pass
        return target
    except Exception:
        return path


_IMG_TIERS = ("thumb", "mid", "original")
_MEDIA_UPGRADE_MAX = 3


def _img_tier(path: str) -> str:
    """download_image(tier='best') 把档位标在文件名后缀上：_h=原图、_thumb=缩略图。"""
    stem = os.path.splitext(os.path.basename(path))[0]
    if stem.endswith("_h"):
        return "original"
    if stem.endswith("_thumb"):
        return "thumb"
    return "mid"


def _video_poster(media, wxid: str, lid: int, save_dir: str) -> str:
    """视频本体不在时归档微信已落的封面 <vid>_thumb.jpg，消息中心至少能看到画面。"""
    try:
        row = media.db.get_message_row(str(wxid), int(lid), local_type=43) or {}
        pi = row.get("packed_info")
        if not isinstance(pi, bytes):
            return ""
        m = re.search(rb"([0-9a-fA-F]{32})", pi)
        if not m:
            return ""
        vid = m.group(1).decode().lower()
        import glob as _glob
        import shutil
        base = os.path.join(str(media.db.account_dir), "msg", "video")
        hits = _glob.glob(os.path.join(base, "**", vid + "_thumb.jpg"), recursive=True)
        if not hits:
            return ""
        os.makedirs(save_dir, exist_ok=True)
        dst = os.path.join(save_dir, "%s_%s_poster.jpg" % (wxid, lid))
        shutil.copy2(hits[0], dst)
        return dst
    except Exception:
        return ""


# ---------------------------------------------------------------- 视频自动截获
# 微信「自动下载100MB」对视频不生效（20261214 实测），本体只认点开/点⬇。
# POC 验通的方案：UIA 找「视频 下载m:ss」气泡，物理鼠标点 ⬇（位置=rect.left+150,
# rect.top+115；⬇ 是画上去的不是子控件，uiautomation 的 Click() 无效）。
# 截到落盘后交 _media_q 现有链路归档；一切失败静默回落「重试下载」按钮。
_vidq: list = []
_vid_lock = threading.Lock()
_vid_wnd = None
_VID_BUBBLE_RE = re.compile(r"视频\s*下载\s*\d+\s*[:：]?\s*\d*")
_VID_WAIT_MAX = 40   # 机器人 UI 忙时最多让路 ~2 分钟（3s/次）


def _queue_vidfetch(mid: int, chat_name: str, is_group: bool, meta: dict | None,
                    *, wxid: str = "", lid=None, md5: str = "") -> None:
    """视频到达时排一个「点⬇」任务（总开关关 / 队列满则直接跳过）。"""
    if not mid or not chat_name:
        return
    try:
        import config
        if not bool(getattr(config, "VIDEO_AUTO_FETCH", False)):
            return
        if is_group and not bool(getattr(config, "VIDEO_FETCH_GROUP", False)):
            return
        if (not is_group) and not bool(getattr(config, "VIDEO_FETCH_PRIVATE", True)):
            return
        delay = max(3, int(getattr(config, "VIDEO_FETCH_DELAY", 8) or 8))
    except Exception:
        return
    with _vid_lock:
        if len(_vidq) >= 100:
            return
        _vidq.append({"mid": mid, "chat": chat_name, "group": bool(is_group),
                      "dur": str((meta or {}).get("duration") or "").strip(),
                      "wxid": wxid, "lid": lid, "md5": md5,
                      "not_before": time.time() + delay, "tries": 0, "waits": 0})


def _vidfetch_loop() -> None:
    """独立线程串行处理截获任务：同一时刻只操作一次微信窗口。"""
    while True:
        job = None
        with _vid_lock:
            now = time.time()
            for i, j in enumerate(_vidq):
                if j["not_before"] <= now:
                    job = _vidq.pop(i)
                    break
        if job is None:
            time.sleep(1.0)
            continue
        try:
            _do_vidfetch(job)
        except Exception as e:
            _warn_once(f"vidfetch:{job.get('mid')}", f"视频截获任务异常: {e}")


def _ui_busy() -> bool:
    """机器人自己的 UI 操作（发送/取图）进行中时给主流程让路。"""
    try:
        import wxbot
        ts = float(wxbot.ui_op_state().get("ts") or 0)
        return bool(ts) and (time.time() - ts) < 180
    except Exception:
        return False


def _video_landed(wxid: str, lid) -> bool:
    """视频本体是否已在 msg/video 落盘（packed_info 取 32 位 hex id 对照文件名）。"""
    media = getattr(_wx, "_media", None)
    if media is None or not wxid or lid is None:
        return False
    try:
        import glob as _glob
        row = media.db.get_message_row(str(wxid), int(lid), local_type=43) or {}
        pi = row.get("packed_info")
        if not isinstance(pi, bytes):
            return False
        m = re.search(rb"([0-9a-fA-F]{32})", pi)
        if not m:
            return False
        vid = m.group(1).decode().lower()
        base = os.path.join(str(media.db.account_dir), "msg", "video")
        return bool(_glob.glob(os.path.join(base, "**", vid + ".mp4"), recursive=True))
    except Exception:
        return False


def _physical_click(x: int, y: int, root_hint: int = 0) -> bool:
    """真实鼠标事件点屏幕坐标；先置前台，再校验命中的确实是目标窗口，防止点到别人。"""
    import ctypes

    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    u = ctypes.windll.user32
    if root_hint:
        u.ShowWindow(root_hint, 9)        # SW_RESTORE
        u.SetForegroundWindow(root_hint)
        time.sleep(0.35)
    if not u.SetCursorPos(int(x), int(y)):
        return False
    hit = u.WindowFromPoint(_POINT(int(x), int(y)))
    if not hit:
        return False
    if root_hint and u.GetAncestor(hit, 2) != u.GetAncestor(root_hint, 2):
        return False                      # 被别的窗口挡着，宁可这次不点
    u.mouse_event(0x0002, 0, 0, 0, 0)     # LEFTDOWN
    time.sleep(0.06)
    u.mouse_event(0x0004, 0, 0, 0, 0)     # LEFTUP
    return True


def _click_video_dl(who: str, dur: str) -> tuple[bool, str]:
    """切到会话，给「视频 下载m:ss」气泡的 ⬇ 来一次真实点击。

    返回 (是否点到, 说明)。说明为 "already" 表示气泡已是播放态（本体大概率已下）。
    """
    global _vid_wnd
    want = ""
    if dur:
        try:
            s = int(float(dur))
            want = "%d:%02d" % (s // 60, s % 60)
        except Exception:
            want = str(dur).strip()
    last_err = ""
    for attempt in (1, 2):
        try:
            if _vid_wnd is None:
                from wechatauto.ui.main import WeChatMainWnd
                _vid_wnd = WeChatMainWnd()
            box = _vid_wnd._chat_api
            try:
                cur_who = box.who or ""
            except Exception:
                cur_who = ""
            if cur_who != who:
                if not _vid_wnd.switch_chat(who):
                    return False, "切不到会话"
                time.sleep(1.0)
            vids = []
            for m in (box.get_msgs() or []):
                c = str(m.content or "")
                if "视频" in c and m.exists() and (not want or want in c.replace("：", ":")):
                    vids.append(m)
            if not vids:
                return False, "找不到视频气泡"
            pend = [m for m in vids if "下载" in (m.content or "")]
            if not pend:
                return False, "already"
            m = pend[-1]
            m.roll_into_view()
            time.sleep(0.5)
            rect = getattr(m.control, "BoundingRectangle", None)
            if rect is None:
                return False, "气泡坐标不可用"
            hwnd = int(getattr(m.control, "NativeWindowHandle", 0) or 0)
            # POC 截图核对：UIA rect 偏宽，⬇ 圆心在左上角偏移 (150, 115)
            x, y = int(rect.left) + 150, int(rect.top) + 115
            if _physical_click(x, y, hwnd):
                return True, "已点⬇"
            last_err = "点位未命中微信窗口"
        except Exception as e:
            _vid_wnd = None   # 窗口引用失效，下一轮重建
            last_err = str(e)[:80]
        time.sleep(0.8)
    return False, last_err or "点击未生效"


def _vidfetch_requeue(job: dict, delay: float) -> None:
    with _vid_lock:
        if len(_vidq) < 100:
            job["not_before"] = time.time() + delay
            _vidq.append(job)


def _do_vidfetch(job: dict) -> None:
    mid = int(job.get("mid") or 0)
    if not mid:
        return
    try:
        cur = store.get_message(mid) or {}
    except Exception:
        return
    if not cur or cur.get("media_path"):
        return                      # 已归档，不必再碰窗口
    try:
        import config
        if not bool(getattr(config, "VIDEO_AUTO_FETCH", False)):
            return
    except Exception:
        return
    wxid = str(job.get("wxid") or "")
    lid = job.get("lid")
    if not wxid:
        try:
            wxid = str((store.get_contact(str(job.get("chat") or "")) or {}).get("wxid") or "")
        except Exception:
            pass
    if _video_landed(wxid, lid):
        _queue_media_job(mid, "video", wxid=wxid, lid=lid, md5=str(job.get("md5") or ""))
        return
    if _ui_busy():
        job["waits"] = int(job.get("waits", 0)) + 1
        if job["waits"] <= _VID_WAIT_MAX:
            _vidfetch_requeue(job, 3)
        return
    ok, reason = _click_video_dl(str(job.get("chat") or ""), str(job.get("dur") or ""))
    if ok:
        deadline = time.time() + 10
        while time.time() < deadline and not _video_landed(wxid, lid):
            time.sleep(1)
        # 立刻补投媒体任务（not_before=0，≤2s 就被媒体线程截走）；
        # 即便这一刻还没落盘，原有加密退避重试也会接住
        _queue_media_job(mid, "video", wxid=wxid, lid=lid, md5=str(job.get("md5") or ""))
        _log("视频自动截获 mid=%s chat=%s：已点⬇，%s" % (
            mid, job.get("chat"), "本体已落盘" if _video_landed(wxid, lid) else "等落盘"))
        return
    if reason == "already":
        return
    job["tries"] = int(job.get("tries", 0)) + 1
    if job["tries"] <= 3:
        _vidfetch_requeue(job, 25)
    else:
        _warn_once(f"vidfetch:{mid}", f"视频自动截获放弃(mid={mid}): {reason}")


_GROUP_ANNOT_RE = re.compile(r"^\s*\[群聊消息[^\]]*\]\s*[:：]?\s*")


def _strip_group_annotation(content: str) -> str:
    """剥掉「给大模型看的」群聊归属标注。

    bot.py 为了在群里区分谁在说话，会把 ``[群聊消息-来自群'X'-发送者:Y]:正文``
    覆写回 ``msg.content``（图片另有 ``[群聊消息-发送者:Y] 正文`` 一种形状）。
    处理链末尾拿这个对象回写留档，标注就跟着进了库；而消息中心本来就用 sender
    列显示发送者，这串只会让气泡和微信客户端对不上。提示词链路照旧带标注，
    所以只在留档侧剥。
    """
    out = content or ""
    for _ in range(3):
        nxt = _GROUP_ANNOT_RE.sub("", out, count=1)
        if nxt == out:
            return out
        out = nxt
    return out


def _recordable_text(msg, content: str) -> str:
    """留档正文：去掉模型侧标注与重复的发送者前缀行。"""
    return _strip_sender_prefix(msg, _strip_group_annotation(str(content or "")))


def _strip_sender_prefix(msg, content: str) -> str:
    """剥掉群消息正文开头的「微信号:」/「昵称:」前缀行。

    兼容层把发送者标识拼进了正文；微信号在 sender_wxid 列单独存，
    消息中心只展示群昵称，正文里这份重复的标识没有价值。
    """
    if not content:
        return content
    swxid = str(getattr(msg, "sender_wxid", "") or "")
    m = re.match(r"^([A-Za-z0-9_\-]{5,}?):[ \t]*\r?\n?", content)
    if m and swxid and m.group(1).lower() == swxid.lower():
        return content[m.end():].lstrip("\n\u2005 ")
    m = re.match(r"^(.{1,40}?):[ \t]*\r?\n", content)
    if m and m.group(1).strip() == str(getattr(msg, "sender", "") or "").strip():
        return content[m.end():].lstrip("\n\u2005 ")
    # 库里 sender/sender_wxid 都可能为空（旧行、或兼容层没解析出来），这时靠形状认：
    # 微信号是纯 ASCII 且独占一行，中文句子不会长成「ascii:换行」，所以这条不会误剁正文。
    m = re.match(r"^([A-Za-z][A-Za-z0-9_\-]{4,19}):[ \t]*\r?\n", content)
    if m and content[m.end():].strip():
        return content[m.end():].lstrip("\n\u2005 ")
    return content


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
        # 群消息正文带兼容层拼的「微信号:/昵称:」前缀行；sender_wxid 列单独存，
        # 消息中心只显示群昵称
        content = _recordable_text(msg, getattr(msg, "content", "") or "")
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
        if card == "quote":
            # 兼容层把 57 型引用报成 file/text 等，判定必须用 card（_card_of 结果）；
            # 正文只留自己的话，引用细节全在 meta（_card_of 已解析 refermsg）
            if title:
                content = title
            else:
                m0 = re.match(r"^\[引用.*?消息\]:\s*", content or "", re.S)
                if m0:
                    content = content[m0.end():].strip()
            q = str(getattr(msg, "quote_content_raw", "")
                    or getattr(msg, "quote_content", "") or "")
            if q and not meta.get("quote_text") and not meta.get("quote_md5") \
                    and "<" not in q[:100]:
                meta["quote_text"] = q[:2000]
            if not meta.get("quote_thumb") and (meta.get("quote_kind") or "") != "text":
                th, tk = ("", "")
                if meta.get("quote_md5"):
                    th, tk = _quote_thumb(chat_name, meta["quote_md5"])
                if not th:
                    th, tk = _quote_by_time(chat_name, meta.get("quote_kind") or "",
                                            int(meta.get("quote_ts") or 0))
                if th:
                    meta["quote_thumb"] = th
                    meta["quote_thumb_kind"] = tk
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
        chat_wxid = str(getattr(getattr(msg, "_chat", None), "_wxid", "") or "")
        mid = store.record_message(
            chat_name, direction, content,
            chat_type="group" if is_group else "private",
            chat_wxid=chat_wxid,
            sender=str(getattr(msg, "sender", "") or ""),
            sender_wxid=str(getattr(msg, "sender_wxid", "") or ""),
            msg_type=card or mtype, ts=ts,
            local_id=getattr(msg, "local_id", None),
            sort_seq=getattr(msg, "sort_seq", None),
            title=title, url=url, media_meta=meta, xml=xml,
            payload=json.dumps({k: _txt(v)[:2000] for k, v in row.items()},
                               ensure_ascii=False) if row else "",
        )
        if mtype in MEDIA_KINDS or card in MEDIA_KINDS or card == "emoji":
            kind = mtype if mtype in MEDIA_KINDS else card
            if direction == "out" and (kind == "emoji" or card == "emoji"):
                # 自己发的表情：源文件登记过就直接归档，进下载队列只会拿错库错位
                # （兼容层常把 47 型表情报成 file，判定必须带上 card）
                _attach_sent_media(mid, chat_name, "emoji")
            else:
                _queue_media(mid, msg, kind, meta)
                if kind == "video" and direction == "in":
                    # 仅对方发来的视频才需要截获；自己发的本体必然在本地
                    _queue_vidfetch(
                        mid, chat_name, bool(is_group), meta,
                        wxid=chat_wxid,
                        lid=getattr(msg, "local_id", None),
                        md5=str(meta.get("md5") or ""))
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
    content = _strip_group_annotation(str(content)).strip()
    if not content:
        return
    try:
        _last_incoming_ts[chat_name] = time.time()
        store.record_message(
            chat_name, "in", content,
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
    # 先剥模型侧的群聊标注：剥完才看得出这条其实是引用/XML，下面的护栏才能接住
    content = _recordable_text(msg, content)
    if not content.strip():
        return
    # 兼容层给引用消息拼的原始串（含被引用 XML）会把入口记好的干净正文覆盖回乱码
    if content.startswith("[引用<") or "<msg" in content[:300] \
            or content.lstrip().startswith("<?xml"):
        return
    try:
        raw_type = str(getattr(msg, "type", "") or "text")
        mtype = MSG_TYPE_MAP.get(raw_type, "text")
        n = store.enrich_message(chat_name, getattr(msg, "local_id", None),
                                 content=str(content),
                                 msg_type=MSG_TYPE_MAP.get(str(msg_type or ""), None))
        if n:
            return
        chat_wxid = str(getattr(getattr(msg, "_chat", None), "_wxid", "") or "")
        is_group = chat_wxid.endswith("@chatroom")
        store.record_message(chat_name, "in", str(content),
                             chat_type="group" if is_group else "private",
                             chat_wxid=chat_wxid,
                             sender=str(getattr(msg, "sender", "") or ""),
                             sender_wxid=str(getattr(msg, "sender_wxid", "") or ""),
                             msg_type=mtype,
                             ts=int(getattr(msg, "create_time", 0) or time.time()),
                             local_id=getattr(msg, "local_id", None),
                             sort_seq=getattr(msg, "sort_seq", None))
    except Exception as e:
        _warn_once(f"enrich:{chat_name}", f"回写消息失败: {e}")


_out_media_lock = threading.Lock()
_out_media_pending: dict[str, tuple] = {}   # chat_name -> (kind, path, ts)
_out_media_wait: dict[int, tuple] = {}      # mid -> (chat_name, kind, ts) 回显抢跑待回补


def record_outgoing_media(chat_name: str, kind: str, path: str, *,
                          is_group: bool = False, label: str = "") -> int:
    """机器人自己发出的本体（表情包等）：登记源文件，微信回显到达时直接归档。

    发出的消息 local_id 记在「我」的库里，媒体线程拿对方 wxid 去查必然错位
    （库里那几条卡死的 [动画表情] 就是这么来的），所以根本不走下载队列。
    """
    if not chat_name or not path:
        return 0
    try:
        if not os.path.isfile(str(path)):
            return 0
        with _out_media_lock:
            _out_media_pending[chat_name] = (str(kind), str(path), time.time())
            early = [m for m, (cn, kd, t0) in _out_media_wait.items()
                     if cn == chat_name and kd == kind
                     and time.time() - t0 <= 180]
        for m0 in early:
            with _out_media_lock:
                _out_media_wait.pop(m0, None)
            _attach_sent_media(m0, chat_name, kind)
        return 1
    except Exception:
        return 0


def _attach_sent_media(mid: int, chat_name: str, kind: str) -> bool:
    """回显归档：把刚才发出的源文件复制进 04-output/media 并回填，不进下载队列。"""
    with _out_media_lock:
        got = _out_media_pending.pop(chat_name, None)
        if not got:
            # 回显比 SendFiles 返回还快：挂起，等登记后回补
            for m0, (_, _, t0) in list(_out_media_wait.items()):
                if time.time() - t0 > 180:
                    _out_media_wait.pop(m0, None)
            _out_media_wait[mid] = (chat_name, str(kind), time.time())
            return False
    k, src, ts = got
    if k != kind or time.time() - ts > 180:
        return False
    try:
        import shutil
        ext = os.path.splitext(src)[1].lower() or ".gif"
        dst_dir = store.MEDIA_DIR / "stickers"
        dst = os.path.join(str(dst_dir),
                           "sent_%d%s" % (int(time.time() * 1000), ext))
        os.makedirs(str(dst_dir), exist_ok=True)
        shutil.copy2(src, dst)
        rel, size = _rel_media(dst)
        store.update_message_media(mid, media_kind=kind, media_path=rel,
                                   media_meta={"bytes": size, "sent_local": 1})
        return True
    except Exception as e:
        _warn_once(f"sent-media:{chat_name}", f"发出媒体归档失败: {e}")
        return False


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


def _queue_media(mid: int, msg, kind: str, meta: dict | None = None) -> None:
    """从消息对象提取定位信息后入队。

    wxid/local_id/md5 必须在入队时就拍下来：msg 对象会被主流程回收，
    下载线程晚一步再去摸它就只剩 None 了（老库里一片 local_id 空洞就是这么来的）。
    """
    if not mid:
        return
    chat = getattr(msg, "_chat", None)
    _queue_media_job(
        mid, kind,
        wxid=str(getattr(chat, "_wxid", "") or ""),
        lid=getattr(msg, "local_id", None),
        md5=str((meta or {}).get("md5") or ""),
    )


def _queue_media_job(mid: int, kind: str, *, wxid: str = "", lid=None,
                     md5: str = "", msg=None) -> None:
    if not mid:
        return
    with _media_lock:
        if len(_media_q) >= 500:
            del _media_q[:len(_media_q) - 500]
        _media_q.append({"mid": mid, "msg": msg, "kind": kind, "tries": 0,
                         "not_before": 0.0, "wxid": wxid, "lid": lid, "md5": md5})
    _media_mark_pending(mid, kind)


def _media_mark_pending(mid: int, kind: str) -> None:
    """排队期间给消息打「自动下载中」标记：前端只提示进度，不提前露出人工重试按钮。"""
    try:
        cur = store.get_message(mid) or {}
        meta = store._json_loads(cur.get("media_meta") or "{}", {}) or {}
        meta["media_status"] = "retrying"
        meta.pop("media_error", None)
        store.update_message_media(mid, media_kind=kind, media_meta=meta)
    except Exception:
        pass


def _rel_media(path: str) -> tuple[str, int]:
    """把落盘路径换算成 04-output/media 下的相对路径，供 WebUI 静态路由发文件。"""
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


def _image_by_md5(media, wxid: str, md5: str, save_dir: str):
    """local_id 缺失时的兜底：直接按 md5 在微信附件目录里找 .dat 并解密。

    先查本会话目录（快），查不到再扫整个 attach 根（wxid 没同步过也认得）。
    """
    files = {}
    if wxid:
        try:
            files = media._image_files(wxid, md5) or {}
        except Exception:
            files = {}
    if not files:
        try:
            base = os.path.join(str(media.db.account_dir), "msg", "attach")
            want = {md5 + ".dat": "mid", md5 + "_h.dat": "original",
                    md5 + "_t.dat": "thumb"}
            for root, _, fnames in os.walk(base):
                for f in fnames:
                    tier = want.get(f)
                    if tier and tier not in files:
                        p = os.path.join(root, f)
                        try:
                            files[tier] = (p, os.path.getsize(p))
                        except OSError:
                            continue
        except Exception:
            return None
    tier = "mid" if "mid" in files else ("original" if "original" in files else
                                         ("thumb" if "thumb" in files else None))
    if not tier:
        return None
    try:
        data = media.decrypt_image(files[tier][0])
        if not data:
            return None
        suffix = {"original": "_h", "thumb": "_thumb"}.get(tier, "")
        return media._write_decrypted(data, "%s_%s%s" % (wxid or "img", md5[:8], suffix),
                                      save_dir)
    except Exception as e:
        _warn_once("media:md5", f"按 md5 取图失败({md5[:8]}): {e}")
        return None


def _media_giveup(mid: int, kind: str, reason: str) -> None:
    """放弃时把原因写进 media_meta，前端占位块能直接告诉用户下一步怎么办。"""
    try:
        cur = store.get_message(mid) or {}
        meta = store._json_loads(cur.get("media_meta") or "{}", {}) or {}
        meta["media_error"] = reason
        meta.pop("media_status", None)
        store.update_message_media(mid, media_kind=kind, media_meta=meta)
    except Exception:
        pass
    _warn_once(f"media-giveup:{mid}", f"{kind} 归档失败({mid}): {reason}")


def _do_media(job: dict) -> bool:
    """下载一条消息的本体。返回 True 表示不再重试。"""
    msg = job.get("msg")
    kind = job.get("kind") or "image"
    mid = int(job.get("mid") or 0)
    if not mid:
        return True
    wxid = str(job.get("wxid") or getattr(getattr(msg, "_chat", None), "_wxid", "") or "")
    lid = job.get("lid")
    if lid is None:
        lid = getattr(msg, "local_id", None)
    md5 = str(job.get("md5") or "")
    media = getattr(_wx, "_media", None)
    if media is None:
        tries = int(job.get("tries", 0)) + 1
        if tries >= _media_retry_max(kind):
            _media_giveup(mid, kind, "微信未连接，媒体下载器不可用")
            return True
        job["tries"] = tries
        job["not_before"] = time.time() + _retry_delay(kind, tries)
        return False
    path = None
    err = ""
    reason = ""
    try:
        if lid is not None:
            if kind == "voice":
                path = media.download_voice(wxid, int(lid), _media_dir(kind), to_wav=True)
            elif kind == "image":
                path = media.download_image(wxid, int(lid), _media_dir(kind), tier="best")
            else:
                path = media.download_media(wxid, int(lid), _media_dir(kind))
        elif kind == "image" and md5:
            path = _image_by_md5(media, wxid, md5, _media_dir(kind))
        else:
            err = "缺少消息本地编号(local_id)，无法定位本体"
    except Exception as e:
        _warn_once(f"media:{kind}", f"{kind} 下载异常({wxid}/{lid}): {e}")
        reason = f"下载异常：{e}"
    if path:
        path = _flatten_media(str(path), _media_dir(kind))
        rel, size = _rel_media(str(path))
        meta = {}
        try:
            cur = store.get_message(mid) or {}
            meta = store._json_loads(cur.get("media_meta") or "{}", {}) or {}
        except Exception:
            meta = {}
        meta["bytes"] = size
        meta.pop("media_error", None)
        meta.pop("media_status", None)
        keep = False
        if kind == "image":
            tier = _img_tier(str(path)) if lid is not None else "mid"
            if meta.get("tier") and _IMG_TIERS.index(tier) < _IMG_TIERS.index(meta["tier"]):
                tier = meta["tier"]  # 重试乱序也不能把高档位降回去
            meta["tier"] = tier
            if (lid is not None and tier != "original"
                    and int(job.get("ups", 0)) < _MEDIA_UPGRADE_MAX):
                # 微信是先落缩略图、隔十几秒才补完整图：留几次升级机会
                job["ups"] = int(job.get("ups", 0)) + 1
                job["got"] = True
                job["not_before"] = time.time() + 300 * job["ups"]
                keep = True
        store.update_message_media(mid, media_kind=kind, media_path=rel, media_meta=meta)
        if not keep:
            job["got"] = True
        return not keep
    if job.get("got"):
        return True  # 低档位已经拿到，升级失败就安静收场，别把成功消息标成失败
    if kind == "video" and lid is not None and not job.get("poster"):
        job["poster"] = True
        poster = _video_poster(media, wxid, int(lid), _media_dir(kind))
        if poster:
            rel, _sz = _rel_media(poster)
            try:
                cur = store.get_message(mid) or {}
                pmeta = store._json_loads(cur.get("media_meta") or "{}", {}) or {}
            except Exception:
                pmeta = {}
            pmeta["poster_path"] = rel
            store.update_message_media(mid, media_kind="video", media_meta=pmeta)
    if err:
        _media_giveup(mid, kind, err)
        return True
    tries = int(job.get("tries", 0)) + 1
    if tries >= _media_retry_max(kind):
        r = reason or "本体不在微信本地缓存（在 PC 微信里打开/播放过一次后点重试）"
        if kind == "video" and job.get("poster"):
            r = "视频封面已归档；微信不会自动下载本体，在 PC 微信播放过一次后点重试下载"
        _media_giveup(mid, kind, r)
        return True
    job["tries"] = tries
    job["not_before"] = time.time() + _retry_delay(kind, tries)
    return False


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
            if int(job.get("mid") or 0):
                _media_giveup(int(job["mid"]), job.get("kind") or "image",
                              f"下载任务异常：{e}")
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


def get_auto_reply(chat_name: str) -> int:
    """contacts.auto_reply 原值（0 不回复 / 1 自动 / 2 确认模式）。查不到或异常按 1 放行。"""
    try:
        contact = store.get_contact(chat_name) or {}
        return int(contact.get("auto_reply", 1))
    except Exception:
        return 1


def should_drop(chat_name: str) -> bool:
    """该联系人设成「不回复」：只记录消息，既不发也不进待办。"""
    return get_auto_reply(chat_name) == 0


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

def _resume_pending_media() -> None:
    """机器人重启后内存队列是空的：把仍标着「自动下载中」的消息重新入队，
    定位不了的（早期留档缺 local_id/md5）就摘掉标记，让前端回落到人工重试。"""
    try:
        con = store._connect()
        try:
            rows = con.execute(
                "SELECT id FROM messages WHERE (media_path IS NULL OR media_path='')"
                " AND media_meta LIKE '%\"media_status\"%'").fetchall()
            ids = [int(r["id"]) for r in rows]
        finally:
            con.close()
    except Exception as e:
        _warn_once("media:resume", f"扫描中断媒体失败: {e}")
        return
    for mid in ids[:100]:
        try:
            row = store.get_message(mid) or {}
            kind = row.get("media_kind") or row.get("msg_type") or "image"
            ct = store.get_contact(row.get("chat_name") or "") or {}
            wxid = str(ct.get("wxid") or "")
            meta = store._json_loads(row.get("media_meta") or "{}", {}) or {}
            xml = row.get("xml") or ""
            md5 = (str(meta.get("md5") or "") or _attrv(xml, "img", "md5")
                   or _attrv(xml, "videomsg", "md5") or _tagv(xml, "md5"))
            lid = row.get("local_id")
            if lid is None and not (kind == "image" and md5):
                meta.pop("media_status", None)
                store.update_message_media(mid, media_kind=kind, media_meta=meta)
                continue
            _queue_media_job(mid, kind, wxid=wxid, lid=lid, md5=md5)
        except Exception:
            continue
    if ids:
        _log(f"重启补投媒体任务 {len(ids)} 条")


def _media_loop() -> None:
    """媒体下载单独一条线程：解密落盘是阻塞 IO，不能拖累待办/outbox。"""
    try:
        _resume_pending_media()
    except Exception as e:
        _warn_once("media:resume", f"补投失败: {e}")
    while True:
        try:
            _process_media()
        except Exception as e:
            _warn_once("media:loop", f"媒体线程异常: {e}")
        time.sleep(2)


def _friend_watch_tick() -> None:
    """买菜好友观察：备注带前缀的新好友自动进监听 + 排欢迎语（开关在 FRIEND_WATCH）。"""
    if _wx is None:
        return
    try:
        import friend_watch
        friend_watch.scan_once(_wx, store, _log)
    except Exception as e:
        _warn_once("friend_watch", f"好友观察异常: {e}")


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
            if tick % 10 == 3:
                _friend_watch_tick()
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


def _send(chat_name: str, content: str) -> tuple[bool, str]:
    """发一条文本，返回 (是否成功, 失败原因)。原因要能区分「桌面没回来」和「这条发不出去」。"""
    if _wx is None:
        return False, "发送通道未就绪"
    try:
        if _ensure_window is not None:
            _ensure_window(f"助手补发给 {chat_name}")
        if _wx.SendMsg(msg=content, who=chat_name):
            return True, ""
        return False, "微信未确认送达"
    except Exception as e:
        _log(f"发送失败（{chat_name}）: {e}", "warning")
        return False, str(e)


def _send_guarded(chat_name: str, content: str) -> tuple[bool, str]:
    """限时等待一次 UI 发送，返回 (是否成功, 失败原因)。

    wxauto 一旦卡在 UI 上（微信正忙、弹窗遮挡、会话切换没回音）就不返回，撑到 180s 会
    触发宿主看门狗自杀。这里把调用丢进 daemon 线程自己掐表：超时即撒手，卡死的那次留在
    线程里自生自灭，最多浪费一次 UI 操作，不会带走整个进程。
    """
    box: dict = {}

    def _run():
        try:
            box["ok"], box["why"] = _send(chat_name, content)
        except Exception as e:
            box["ok"], box["why"] = False, str(e)

    t = threading.Thread(target=_run, name="assistant-send", daemon=True)
    t.start()
    t.join(_SEND_WAIT)
    if t.is_alive():
        _log(f"发送阻塞超过 {_SEND_WAIT}s，已放弃本次（{chat_name}）", "warning")
        return False, f"发送超时（{_SEND_WAIT}s）"
    return bool(box.get("ok")), str(box.get("why") or "")


def _retryable_send(result: str) -> bool:
    """值得压后重投的失败：桌面没回来、UI 卡住、通道还没就绪。送达存疑的不算。"""
    low = str(result or "").lower()
    return _dead_desktop(result) or any(m in low or m in str(result or "") for m in _STUCK_UI)


def _send_file(chat_name: str, path) -> tuple[bool, str]:
    """发一个文件/图片，语义与 _send 对齐（微信没确认就当没送达）。"""
    if _wx is None:
        return False, "发送通道未就绪"
    try:
        if _ensure_window is not None:
            _ensure_window(f"助手补发文件给 {chat_name}")
        if _wx.SendFiles(filepath=str(path), who=chat_name):
            return True, ""
        return False, "微信未确认送达"
    except Exception as e:
        _log(f"文件发送失败（{chat_name}）: {e}", "warning")
        return False, str(e)


def _send_file_guarded(chat_name: str, path) -> tuple[bool, str]:
    """文件版 _send_guarded：SendFiles 同样会卡死在 UI 上，45s 撒手交给退避重投。"""
    box: dict = {}

    def _run():
        try:
            box["ok"], box["why"] = _send_file(chat_name, path)
        except Exception as e:
            box["ok"], box["why"] = False, str(e)

    t = threading.Thread(target=_run, name="assistant-send-file", daemon=True)
    t.start()
    t.join(_SEND_WAIT)
    if t.is_alive():
        _log(f"文件发送阻塞超过 {_SEND_WAIT}s，已放弃本次（{chat_name}）", "warning")
        return False, f"发送超时（{_SEND_WAIT}s）"
    return bool(box.get("ok")), str(box.get("why") or "")


_receipt_mod = None


def _receipt_renderer():
    """按需装载买菜小票渲染器（插件目录不在 sys.path，直接按文件加载）。"""
    global _receipt_mod
    if _receipt_mod is None:
        import importlib.util
        p = BASE_DIR / "plugins" / "grocery" / "grocery_receipt.py"
        spec = importlib.util.spec_from_file_location("grocery_receipt_bridge", str(p))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _receipt_mod = mod
    return _receipt_mod


def _process_todos() -> None:
    for todo in store.claim_passed_todos():
        content = (todo.get("final_content") or todo.get("suggest") or "").strip()
        if not content:
            store.mark_todo_failed(todo["id"])
            continue
        sent, why = _send_guarded(todo["chat_name"], content)
        if sent:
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
            _log(f"待办 #{todo['id']} 发送失败，已退回待处理：{why}", "warning")


def _cmd_plugin(item: dict) -> tuple[bool, str]:
    """在机器人进程里跑一条插件指令，等价于对方在微信里发这句话。

    补发（断连期间丢掉的回答）和排查（不用真发消息就能试 /买菜）都得走这条：
    插件的领域逻辑和发送能力只活在 bot 进程内，外部进程自己 new 一个 host 是假的。
    """
    payload = item.get("payload") or {}
    cmd = str(payload.get("cmd") or "").strip()
    arg = str(payload.get("arg") or "").strip()
    who = item.get("chat_name") or payload.get("chat_name") or ""
    if not cmd.startswith("/") or not who:
        return False, "缺少指令或联系人"
    try:
        from plugins import _loader as _plg
        handled, note = _plg.try_handle_command(cmd, arg, who)
        return (True, f"已执行 {cmd}") if handled else (False, note)
    except Exception as e:
        return False, f"指令执行失败: {e}"


def _process_outbox() -> None:
    for item in store.claim_outbox():
        kind = item.get("kind")
        try:
            if kind == "send":
                ok, result = _cmd_send(item)
            elif kind == "welcome_card":
                ok, result = _cmd_welcome_card(item)
            elif kind == "plugin_cmd":
                ok, result = _cmd_plugin(item)
            elif kind == "refresh_contacts":
                ok, result = _cmd_refresh_contacts()
            elif kind == "learn_style":
                ok, result = _cmd_learn(item)
            elif kind == "cancel_reminder":
                ok, result = _cmd_cancel_reminder(item)
            elif kind == "add_reminder":
                ok, result = _cmd_add_reminder(item)
            elif kind == "retry_media":
                ok, result = _cmd_retry_media(item)
            else:
                ok, result = False, f"未知指令：{kind}"
        except Exception as e:
            ok, result = False, str(e)
        if not ok and kind in ("send", "welcome_card", "plugin_cmd") \
                and _retryable_send(result) and _defer_send(item, str(result)):
            # plugin_cmd 只在「卡住／桌面没了」时重投：那种状态下小票根本发不出去，
            # 谈不上重复；插件自己跑通了指令就返回 ok，不会进到这里。
            continue
        store.complete_outbox(item["id"], ok=ok, result=str(result))


def _cmd_send(item: dict) -> tuple[bool, str]:
    payload = item.get("payload") or {}
    chat_name = item.get("chat_name") or payload.get("chat_name") or ""
    content = str(payload.get("content") or "").strip()
    if not chat_name or not content:
        return False, "缺少联系人或内容"
    # 防重闸门：微信慢半拍的「假超时」其实已投递，45s 确认拿不到只是没等到回音。
    # 重投前对一遍消息流水——真投递过的那条（成功记录或 self 回显）必然已落库，
    # 窗口放宽到本条排队时刻，别让退避重投变成同一段话连发两遍。
    try:
        span = max(900, int(time.time()) - int(item.get("ts") or 0) + 60)
        if store.has_recent_message(chat_name, content, "out", window=span):
            return True, "防重闸门：近期已投递，跳过重发"
    except Exception as e:
        _log(f"防重检查异常（放行照发）: {e}", "warning")
    sent, why = _send_guarded(chat_name, content)
    if not sent:
        return False, why or "微信发送失败"
    _sent_times.append(time.time())
    mid = store.record_message(chat_name, "out", content,
                               chat_type=payload.get("chat_type") or "private")
    store.record_reply(chat_name, content, source="manual", model="", message_id=mid)
    return True, "已发送"


def in_welcome_quiet(chat_name: str, seconds: int = 900) -> bool:
    """观察器刚接入的新好友静默期（默认 15 分钟）：欢迎小票才落地，
    首触回复就别再连轰表情/语音——新人刚加上被连发四五条是劝退体验。"""
    try:
        c = store.get_contact(chat_name) or {}
        prof = c.get("profile") or {}
        ts = float((prof.get("grocery_watch") or {}).get("ts") or 0)
        return ts > 0 and (time.time() - ts) < seconds
    except Exception:
        return False


_WELCOME_MARK = "[欢迎小票]"   # out 流水凭证行：闸门靠它认「已发过小票」，消息中心也只见这一行


def _cmd_welcome_card(item: dict) -> tuple[bool, str]:
    """欢迎小票 PNG 直发（friend_watch 接入新好友时用）。

    体验红线（12-20 用户拍板）：欢迎只有这一张 PNG——渲染挂了不回退文字版
    （宁可失败在队列里可查，不轰文字）；重投前过双判据闸门（凭证行 + [图片]
    回显），杜绝接二连三；首档退避另加宽到 180s，给慢回显留到闸门前落库。
    """
    payload = item.get("payload") or {}
    chat_name = item.get("chat_name") or payload.get("chat_name") or ""
    card = payload.get("card") or {}
    if not chat_name or not card:
        return False, "缺少联系人或欢迎文案"
    try:
        span = max(900, int(time.time()) - int(item.get("ts") or 0) + 60)
        if store.has_recent_message(chat_name, _WELCOME_MARK, "out", window=span) \
                or store.has_recent_message(chat_name, "[图片]", "out", window=span):
            return True, "防重闸门：近期已投递，跳过重发"
    except Exception as e:
        _log(f"防重检查异常（放行照发）: {e}", "warning")
    png = None
    try:
        rc = _receipt_renderer()
        tmp_dir = BASE_DIR / "data" / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        png = tmp_dir / ("welcome_%s_%s.png" % (int(time.time() * 1000) % 1000000, item.get("id")))
        rc.render_welcome(card, str(png), width=1080)
    except Exception as e:
        _log(f"欢迎小票渲染失败（{chat_name}）: {e}", "warning")
        return False, f"欢迎小票渲染失败: {e}"
    try:
        sent, why = _send_file_guarded(chat_name, png)
    finally:
        try:
            if png is not None and png.exists():
                png.unlink()
        except Exception:
            pass
    if not sent:
        return False, why or "微信文件发送失败"
    _sent_times.append(time.time())
    mid = store.record_message(chat_name, "out", _WELCOME_MARK, chat_type="private")
    store.record_reply(chat_name, _WELCOME_MARK, source="manual", model="", message_id=mid)
    return True, "已发送欢迎小票"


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


def _cmd_retry_media(item: dict) -> tuple[bool, str]:
    """WebUI 点「重试下载」：用库里的 local_id/md5 重新入队一次媒体任务。"""
    mid = int((item.get("payload") or {}).get("mid") or 0)
    if not mid:
        return False, "缺少消息 id"
    row = store.get_message(mid)
    if not row:
        return False, "消息不存在"
    kind = row.get("media_kind") or row.get("msg_type")
    if kind not in MEDIA_KINDS:
        return False, "这条消息没有可下载的媒体本体"
    try:
        meta = store._json_loads(row.get("media_meta") or "{}", {}) or {}
    except Exception:
        meta = {}
    if row.get("media_path") and not (kind == "image" and meta.get("tier") != "original"):
        return True, "媒体已归档，无需重试"
    ct = store.get_contact(row.get("chat_name") or "") or {}
    wxid = str(ct.get("wxid") or "")
    xml = row.get("xml") or ""
    md5 = (str(meta.get("md5") or "") or _attrv(xml, "img", "md5")
           or _attrv(xml, "videomsg", "md5") or _tagv(xml, "md5"))
    lid = row.get("local_id")
    if lid is None and not (kind == "image" and md5):
        return False, "这条消息缺少本地编号和 md5，无法定位本体（早期留档记录）"
    _queue_media_job(mid, kind, wxid=wxid, lid=lid, md5=md5)
    return True, "已重新排队，下载完成后页面会自动更新"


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
        folder = str(getattr(config, "HISTORY_PROFILE_DIR", "data/history_profiles") or "data/history_profiles")
    except Exception:
        folder = "data/history_profiles"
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
