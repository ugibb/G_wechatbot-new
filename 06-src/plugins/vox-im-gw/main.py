# -*- coding: utf-8 -*-
"""inFlow 中控网关（L2 inflow-vox）· 微信侧适配层。

只做三件事：把命中的会话消息整条投给 L2、把 L2 回的文本发回微信、留一条
`/网关` 自检指令。判定意图/选技能/组织答复全在 L3，本文件不含任何业务判断。

接管是**让路**：网关受理即 `ctx["suppress"]=True`，bot 本地的人格/大模型链路不再处理
这条消息——「要不要回、回什么」由中控决定，中控说没话说也算它判过。

降级只在**网关没接上**时发生：那时不 suppress，消息原样落回 bot 自己的管线，微信照样
能聊（方案 §8 的 B-wxauto 判据）。这也是投递放在钩子里同步做的原因——异步就没法在
"投不出去"之后再把消息交回原流程了。代价是监听线程会被一条消息占住最长 `timeout_s`
秒，家庭量级下换得起这个正确性。

方向单一：**L2 路由表是唯一事实源**，这里只拉镜像（`GET /v1/im/route`），拉不到就沿用
上一份。清空镜像等于让全部会话瞬间失联，比路由表旧一层危害大得多。

指令（微信里发）：
  /网关              连通性 + 路由镜像 + 本进程累计计数
  /网关 开 | 关       接管总开关
  /网关 按表 | 全接    接管范围（mirror / all）
  /网关 加进来        把当前会话登记进 L2 路由表
  /网关 移出去        把当前会话从 L2 路由表摘掉

设置（data/settings.json，WebUI「插件管理 → inFlow 中控网关 → 设置」）：
  enabled / base_url / token / mode / pull_interval_s / timeout_s / notify_on_error
"""
import logging
import threading
import time

try:
    import requests
except Exception:                                   # 宿主缺 requests 时插件整体让路
    requests = None

_host = None
_session = None
_started = False
_puller = None

_lock = threading.RLock()
_mirror = {}                                        # chat 昵称 -> L2 路由行
_mirror_fetched_at = 0.0
_mirror_error = ""
_notice_at = {}                                     # chat -> 上次提示时间

_stats = {"taken": 0, "replied": 0, "silent": 0, "failed": 0}

#: 宿主没绑上时的退路 logger：日志本身不该成为故障源
_fallback_log = logging.getLogger("plugins.vox-im-gw")


def _log():
    """永远拿得到一个 logger。

    拉取线程里 ``_host.log`` 一旦抛 ``AttributeError``，线程直接死掉，之后镜像再也不刷新，
    表现是"微信怎么都不进中控"——比丢一条日志严重得多，所以这里给个不会失败的出口。
    """
    return _host.log if _host else _fallback_log

DEFAULTS = {
    "enabled": True,
    # 占位默认值：真实网关地址在 data/settings.json（不入库），每台机器自配
    "base_url": "http://127.0.0.1:8000",
    "token": "",
    "mode": "mirror",
    "pull_interval_s": 30,
    "timeout_s": 8,
    "notify_on_error": True,
}

#: 同一会话两次降级提示的最小间隔：中控挂了不该把家人的聊天刷屏
NOTICE_COOLDOWN_S = 300


# ---------------------------------------------------------------- 基础设施
def _settings():
    """每次都读盘：WebUI 进程改 data/settings.json 要即时生效，两进程没有共享内存。"""
    cur = dict(DEFAULTS)
    try:
        got = _host.settings() if _host else {}
        if isinstance(got, dict):
            cur.update({k: v for k, v in got.items() if k in DEFAULTS})
    except Exception:
        pass
    cur["base_url"] = str(cur.get("base_url") or "").strip().rstrip("/") or DEFAULTS["base_url"]
    try:
        cur["timeout_s"] = min(20.0, max(1.0, float(cur.get("timeout_s"))))
    except Exception:
        cur["timeout_s"] = float(DEFAULTS["timeout_s"])
    try:
        cur["pull_interval_s"] = max(5, int(cur.get("pull_interval_s")))
    except Exception:
        cur["pull_interval_s"] = int(DEFAULTS["pull_interval_s"])
    cur["mode"] = "all" if str(cur.get("mode")).strip().lower() == "all" else "mirror"
    return cur


def _seed_settings():
    try:
        cur = _host.settings() if _host else {}
        missing = {k: v for k, v in DEFAULTS.items() if k not in (cur or {})}
        if missing:
            _host.save_settings(missing)
    except Exception as e:
        if _host:
            _log().warning(f"默认设置写入失败: {e}")


def _http():
    global _session
    if requests is None:
        return None
    if _session is None:
        _session = requests.Session()
        # 网关在局域网，不能被系统/环境变量代理半路截走
        _session.trust_env = False
    return _session


def _call(method, url, st, payload=None):
    """返回 ``(status_code, JSON 或 None, 错误串)``。超时不重试——契约 4.4 明确不重试。"""
    s = _http()
    if s is None:
        return 0, None, "宿主无 requests 库"
    headers = {"Content-Type": "application/json"}
    if st["token"]:
        headers["X-Vox-Token"] = str(st["token"]).strip()
    try:
        r = (s.get if method == "GET" else s.post)(
            url, json=payload, headers=headers, timeout=st["timeout_s"])
    except Exception as e:
        return 0, None, "%s: %s" % (type(e).__name__, e)
    try:
        data = r.json()
    except Exception:
        data = None
    if r.status_code >= 400:
        detail = str(data.get("detail") or "") if isinstance(data, dict) else ""
        return r.status_code, data, (detail or (r.text or ""))[:120].strip()
    return r.status_code, data, ""


# ---------------------------------------------------------------- 身份取值
def _ids(ctx):
    """会话与发言人的稳定身份：昵称只是显示名，锚人必须靠 wxid。

    ``msg._chat._wxid`` 是 wechatauto 的内部属性名（和 ``assistant_bridge`` 取的同一路）；
    取不到就退回昵称——网关侧按昵称匹配镜像，带不上 wxid 只是少一层抗改名。
    """
    msg = ctx.get("msg")
    chat_wxid = sender_wxid = ""
    try:
        chat_wxid = str(getattr(getattr(msg, "_chat", None), "_wxid", "") or "").strip()
        sender_wxid = str(getattr(msg, "sender_wxid", "") or "").strip()
    except Exception:
        pass
    return chat_wxid, sender_wxid


# ---------------------------------------------------------------- 路由镜像
def _pull_once(st=None):
    global _mirror_error, _mirror_fetched_at
    st = st or _settings()
    code, data, err = _call("GET", st["base_url"] + "/v1/im/route", st)
    if code == 200 and isinstance(data, dict) and isinstance(data.get("routes"), list):
        rows = {str(r["chat"]).strip(): r for r in data["routes"]
                if isinstance(r, dict) and r.get("chat")}
        with _lock:
            changed = len(rows) != len(_mirror)
            _mirror.clear()
            _mirror.update(rows)
            _mirror_fetched_at = time.time()
            _mirror_error = ""
        if changed:
            _log().info("路由镜像已刷新：%d 条 / active %d" % (
                len(rows), sum(1 for r in rows.values() if r.get("active", True))))
        return True
    _mirror_error = ("拉取路由表失败 HTTP %s %s" % (code, err)).strip()
    _log().warning(_mirror_error + "（沿用上一份镜像，不清空）")
    return False


def _puller_loop():
    while True:
        try:
            st = _settings()
            _pull_once(st)
            time.sleep(st["pull_interval_s"])
        except Exception as e:
            _log().error("路由拉取线程异常（继续）: %r" % (e,))
            time.sleep(10)


def _ensure_puller():
    """镜像从没拉到过就先补一次，顺手把死掉的拉取线程重新起起来。

    线程只在 `on_startup` 起一次。宿主热重载插件、或某个异常把它带走之后，没人会再
    刷新镜像——路由表在网关侧改了微信却永远不变，比多等 30 秒难查得多。这里以"一条
    消息"为代价自愈：同步拉一次（上限 `timeout_s`），并把线程续上。
    """
    global _puller
    if requests is None:
        return
    if _puller is None or not _puller.is_alive():
        _puller = threading.Thread(target=_puller_loop, name="vox-im-gw-pull", daemon=True)
        _puller.start()
    if _mirror_fetched_at == 0:
        _pull_once()


def _match(chat, chat_wxid):
    with _lock:
        row = _mirror.get(chat)
        if row is None and chat_wxid:
            row = next((r for r in _mirror.values()
                        if chat_wxid == str(r.get("chat_wxid") or "")), None)
        return dict(row) if isinstance(row, dict) else None


def _notify(chat, st, text):
    if not st.get("notify_on_error"):
        return
    now = time.time()
    if now - _notice_at.get(chat, 0) < NOTICE_COOLDOWN_S:
        return
    _notice_at[chat] = now
    try:
        _host.send_text(chat, text)
    except Exception as e:
        _log().warning("提示消息发送失败: %r" % (e,))


# ---------------------------------------------------------------- 钩子
def on_startup(host):
    global _host, _started, _puller
    # 先绑 host 再干任何事：拉取线程一上来就要读设置、写日志，_host 还是 None 的话
    # 它拿到的全是 DEFAULTS（token 空 → 网关 401），并在第一条日志上抛
    # AttributeError 把线程带走——之后镜像再也不刷新，微信侧表现为"整条通道没反应"。
    _host = host
    _seed_settings()
    if _started:
        _ensure_puller()
        return
    _started = True
    if requests is not None:
        _puller = threading.Thread(target=_puller_loop, name="vox-im-gw-pull", daemon=True)
        _puller.start()
    st = _settings()
    host.log.info("中控网关适配层就绪：网关 %s（%s，范围 %s，镜像每 %ds，单次上限 %.0fs）%s" % (
        st["base_url"], "已开" if st["enabled"] else "总开关关着",
        "全部会话" if st["mode"] == "all" else "按路由表",
        st["pull_interval_s"], st["timeout_s"],
        "" if requests is not None else "；宿主缺 requests，暂不可用"))


def on_incoming(ctx):
    """闸门判断 → 同步投网关 → 受理才让路。任何"投不出去"都交回 bot 原流程。"""
    if _host is None or requests is None:
        return
    st = _settings()
    if not st["enabled"]:
        return
    content = (ctx.get("content") or "").strip()
    if not content or content.startswith("/"):
        return                                      # 空正文（语音占位）与斜杠指令归 bot
    chat = str(ctx.get("username") or "").strip()
    if not chat:
        return
    chat_wxid, sender_wxid = _ids(ctx)
    source = None
    if st["mode"] == "mirror":
        _ensure_puller()                              # 拉取线程没在跑 / 镜像从没到手：先补
        row = _match(chat, chat_wxid)
        if row is None or not row.get("active", True):
            return
        source = str(row.get("source") or "").strip() or None

    payload = {"channel": "wechat", "chat": chat, "text": content, "via": "wxauto",
               "sender": str(ctx.get("sender") or ""),
               # 原值透传 contacts.auto_reply（0/1/2），投不投不看它；
               # 由 L2 决定「收录上下文但不回话」，保证 L3 聊天流不断。
               "auto_reply": _host.auto_reply(chat)}
    if source:
        payload["source"] = source
    if chat_wxid:
        payload["chat_wxid"] = chat_wxid
    if sender_wxid:
        payload["sender_wxid"] = sender_wxid

    code, data, err = _call("POST", st["base_url"] + "/v1/im/message", st, payload)
    if code != 200 or not isinstance(data, dict):
        _stats["failed"] += 1
        _log().warning("网关未受理（%s）: HTTP %s %s——这条交回 bot 本地回复" % (
            chat, code, err))
        _notify(chat, st, "中控网关没接上（%s），这条我用原人设回。" % (code or "连接失败"))
        return

    ctx["suppress"] = True
    _stats["taken"] += 1
    reply = str(data.get("reply") or "").strip()
    _log().info("网关回话 %s: turn=%s status=%s %d 字%s%s" % (
        chat, data.get("turn_id"), data.get("status"), len(reply),
        " 未发动作=" + ",".join(data.get("unsupported_actions") or [])
        if data.get("unsupported_actions") else "",
        " 预计延迟=%sms" % data.get("eta_ms") if data.get("deferred") else ""))
    if not reply:
        _stats["silent"] += 1
        return
    _stats["replied"] += 1
    try:
        _host.send_text(chat, reply)
    except Exception as e:
        _log().error("回复发送失败（%s）: %r" % (chat, e))
        _stats["failed"] += 1


# ---------------------------------------------------------------- 指令
def _ping_gateway(st):
    code, data, err = _call("GET", st["base_url"] + "/healthz", st)
    if code != 200 or not isinstance(data, dict):
        return "不通（HTTP %s）%s" % (code or "连接失败", err)
    im = (data.get("channels") or {}).get("im_message") or {}
    routes = (data.get("channels") or {}).get("im_routes") or {}
    return "通｜IM 入口 %s｜网关路由表 %s 条（active %s）" % (
        im.get("state", "?"), routes.get("count", "?"), routes.get("active", "?"))


def cmd_gw(arg, ctx):
    if requests is None:
        return "宿主缺 requests，中控网关插件不可用"
    st = _settings()
    ctx = ctx or {}
    sub = (arg or "").strip()
    chat = str(ctx.get("username") or "").strip()

    if sub in ("开", "on"):
        _host.save_settings({"enabled": True})
        return "中控接管已开。范围=%s｜网关=%s" % (
            "全部会话" if _settings()["mode"] == "all" else "按 L2 路由表", _settings()["base_url"])
    if sub in ("关", "off"):
        _host.save_settings({"enabled": False})
        return "中控接管已关，消息交回 bot 本地回复。（重开：/网关 开）"
    if sub in ("按表", "mirror"):
        _host.save_settings({"mode": "mirror"})
        return "接管范围＝按 L2 路由表：只有表里 active 的会话进中控"
    if sub in ("全接", "all"):
        _host.save_settings({"mode": "all"})
        return "接管范围＝全部文本消息进中控（网关说了算）"
    if sub in ("加进来", "加", "登记"):
        if not chat:
            return "拿不到当前会话名，无法登记"
        payload = {"chat": chat, "channel": "wechat", "note": "由微信侧登记"}
        chat_wxid, _ = _ids(ctx)
        if chat_wxid:
            payload["chat_wxid"] = chat_wxid
        code, data, err = _call("POST", st["base_url"] + "/v1/im/route", _settings(), payload)
        if code == 200 and isinstance(data, dict) and data.get("ok"):
            _pull_once()
            return "已登记进网关路由表：%s（本会话的文本消息即刻进中控）" % chat
        return "登记失败：HTTP %s %s" % (code or "连接失败", err)
    if sub in ("移出去", "移", "摘掉"):
        code, data, err = _call("POST", st["base_url"] + "/v1/im/route/remove",
                                _settings(), {"chat": chat})
        if code == 200 and isinstance(data, dict) and data.get("removed"):
            _pull_once()
            return "已从网关路由表摘掉：%s（交回 bot 本地回复）" % chat
        if code == 200:
            return "本会话不在网关路由表里，无需摘除"
        return "摘除失败：HTTP %s %s" % (code or "连接失败", err)
    if sub and sub not in ("状态", "status", "帮助", "help"):
        return "用法：/网关 ｜ /网关 开|关 ｜ /网关 按表|全接 ｜ /网关 加进来|移出去"

    st = _settings()
    with _lock:
        rows = dict(_mirror)
        fetched = _mirror_fetched_at
        mirror_err = _mirror_error
    hit = sorted((c for c, r in rows.items() if r.get("hits")),
                 key=lambda c: -int(rows[c].get("hits") or 0))
    me = rows.get(chat)
    lines = [
        "中控网关：" + _ping_gateway(st),
        "接管：%s｜范围=%s｜地址=%s" % (
            "开" if st["enabled"] else "关",
            "全部会话" if st["mode"] == "all" else "按路由表", st["base_url"]),
        "本地镜像：%d 条（active %d）｜%s｜拉取线程 %s" % (
            len(rows), sum(1 for r in rows.values() if r.get("active", True)),
            "%d 秒前刷新" % int(time.time() - fetched) if fetched else "尚未成功拉取过",
            "在跑" if (_puller and _puller.is_alive()) else "已停"),
    ]
    if mirror_err:
        lines.append("镜像上次异常：" + mirror_err)
    if hit:
        lines.append("进过中控的会话：" + "、".join("%s(%s)" % (c, rows[c].get("hits"))
                                              for c in hit[:8]))
    if st["mode"] == "mirror" and chat and me is None:
        lines.append("本会话不在路由表里 → 发「/网关 加进来」登记")
    lines.append("本进程累计：接管 %d｜有回复 %d｜中控判无话 %d｜投不通 %d" % (
        _stats["taken"], _stats["replied"], _stats["silent"], _stats["failed"]))
    return "\n".join(lines)


COMMANDS = {"/网关": cmd_gw, "/gw": cmd_gw, "/中控": cmd_gw}
