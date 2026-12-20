# -*- coding: utf-8 -*-
"""今日新闻插件（每日早报推送）。

数据源：ALAPI「60秒读懂世界」（v3.alapi.cn/api/zaobao），每日 15 条 + 微语。
1. 微信发「/新闻」（/news、/今日新闻）即时回当日简报（单条微信消息）；
2. 每天早上按设置的时间自动推送同一份简报到指定对象。
已下线：天行分类新闻/头条热搜、聚合 AI 新闻简报、新浪快讯兜底。ALAPI 无分类，
「/新闻 财经」这类分类参数不支持，会回当日完整简报。

设置（data/settings.json）：
{
  "alapi_token": "ALAPI 控制台 token（免费注册 alapi.cn 获取）",
  "num": 10,               # /新闻 默认条数（1~15，早报不受限恒为全量）
  "cache_ttl": 600,        # 抓取失败后的最短重试间隔（秒），防着接口连续失败时刷额度
  "push": {
    "enabled": true,       # 是否开启定时早报
    "time": "07:00",       # 推送时刻
    "grace": 180,          # 到点没推成时的补推时限（分钟），超时当天放弃
    "targets": ["用户A"],  # 主动推送白名单：群名/个人名可多个，名单内才推
  }
}

额度：ALAPI「60秒读懂世界」每天只出一版（响应里的 data.date 就是版期），所以简报内容当天不会变。
所有入口（/新闻、定时早报、/试推）共用 `data/kv.json` 里的当日缓存，正常一天只调 1 次接口；
唯一会多调一次的情况是「缓存里还是昨天的版、而现在已经过了 _FRESH_HOUR」——升级重取，仍标上限一次。
当日实际调用次数记在 kv.json 的 api_calls 里并写进日志，便于核对免费额度。
"""
import os
import re
import time
from datetime import datetime, timedelta

import requests

_host = None
_skip_logged = ""  # 当日只打一次的提示日志标记
_GRACE_DEFAULT = 180   # 补推时限默认值（分钟）
_RETRY_MIN = 10        # 发送失败后的退避间隔（分钟）
_CACHE_KEY = "digest"  # kv.json 里的当日简报缓存
_DAY_LIMIT = 10        # 每天最多真实调用接口次数（远低于免费额度，纯粹防意外循环）
_FRESH_HOUR = 6        # 过了这个点，昨天的版就算旧版，允许当天升级重取一次

_ALAPI = "https://v3.alapi.cn/api/zaobao"


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def _calls_today():
    c = _host.load("api_calls") or {}
    return int(c.get("n") or 0) if c.get("date") == _today() else 0


def _bump_calls():
    """请求发出前先计数（超时也算一次），返回当日累计。"""
    n = _calls_today() + 1
    _host.store("api_calls", {"date": _today(), "n": n})
    return n


def _settings():
    s = _host.settings() if _host else {}
    # 设置里没填时用 06-src/.env 的 ALAPI_TOKEN（secrets_env 已导出到环境变量）
    token = (s.get("alapi_token") or "").strip() or os.environ.get("ALAPI_TOKEN", "").strip()
    return {
        "alapi_token": token,
        "num": max(1, min(15, int(s.get("num") or 10))),
        "cache_ttl": max(60, int(s.get("cache_ttl") or 600)),
        "push": s.get("push") or {},
    }


def _alapi_fetch(cfg):
    """抓取 ALAPI 当日简报原始条目，失败返回 None。"""
    token = cfg.get("alapi_token")
    if not token:
        return None
    used = _calls_today()
    if used >= _DAY_LIMIT:
        _host.log.warning(f"ALAPI 今日已调 {used} 次，到上限 {_DAY_LIMIT}，本次直接跳过")
        return None
    n = _bump_calls()
    _host.log.info(f"ALAPI 实际调用（今日第 {n}/{_DAY_LIMIT} 次）")
    try:
        r = requests.get(_ALAPI, params={"token": token, "format": "json"}, timeout=12)
        j = r.json()
        if j.get("code") != 200:
            _host.log.warning(f"ALAPI code={j.get('code')} {j.get('message')}")
            return None
        d = j.get("data") or {}
        news = d.get("news") or []
        if not news:
            return None
        return d
    except Exception as e:
        _host.log.warning(f"ALAPI 请求失败: {e}")
        return None


def _get_data(cfg):
    """当天简报条目 dict：一律先吃当日缓存，实在没有才调接口。

    缓存落在 kv.json（重启、bot 被守护拉起都不影响），按「今天取过」而不是「内容是哪天的」存，
    所以凌晨取到的昨天版也算今天已有缓存，不会每问一次刷一次额度。
    """
    now = datetime.now()
    today = _today()
    c = _host.load(_CACHE_KEY) or {}
    data = c.get("data") if c.get("date") == today else None
    if data and (c.get("content_date") == today or now.hour < _FRESH_HOUR or c.get("upgrade")):
        return data
    stale = bool(data)
    if not stale and time.time() < float(_host.load("next_fetch", 0) or 0):
        return None  # 一次都没取到，且还在失败冷却里
    d = _alapi_fetch(cfg)
    if not d:
        # 升级重取失败也要把「今天试过了」记下来，否则旧缓存会被反复拿去触发重试
        if stale:
            _host.store(_CACHE_KEY, dict(c, upgrade=True))
        else:
            _host.store("next_fetch", time.time() + max(60, int(cfg["cache_ttl"])))
        return data  # 有昨天的就先给昨天的，别让早报开天窗
    _host.store(_CACHE_KEY, {
        "date": today,
        "content_date": str(d.get("date") or "")[:10],
        "data": d,
        "upgrade": stale,
    })
    _host.store("next_fetch", 0)
    return d


def _fmt_digest(d, title, num=None, with_weiyu=True):
    # 标题日期跟「版期」走，不是今天——万一拿的是昨天版，用户看标题就知道
    try:
        when = datetime.strptime(str(d.get("date") or "")[:10], "%Y-%m-%d")
    except ValueError:
        when = datetime.now()
    week = "一二三四五六日"[when.weekday()]
    lines = [f"☀️ {title} · {when.month}月{when.day}日 星期{week}"]
    news = d.get("news") or []
    if num:
        news = news[:num]
    for it in news:
        lines.append(str(it).strip())
    if with_weiyu:
        wy = (d.get("weiyu") or "").strip()
        if wy:
            lines.append(wy)
    return "\n".join(lines)


def _alapi_digest(cfg):
    """每日早报全文（15 条 + 微语），抓取失败返回 None。"""
    d = _get_data(cfg)
    if not d:
        return None
    return _fmt_digest(d, "早报")


def cmd_news(arg, ctx):
    if not _host:
        return "新闻插件还没就绪"
    cfg = _settings()
    if not cfg["alapi_token"]:
        return ("还没配置 ALAPI token：WebUI「插件管理 → 今日新闻 → 设置」里填 alapi_token。\n"
                "（免费注册 alapi.cn → 控制台获取 token）")
    m = re.fullmatch(r"\s*(\d{1,2})\s*", arg or "")
    num = max(1, min(15, int(m.group(1)))) if m else cfg["num"]

    # 条数只是渲染时截断，不影响取数——换个数再问也不会多调一次接口
    d = _get_data(cfg)
    if not d:
        return "ALAPI「60秒读懂世界」暂时抓取失败，稍后再试试～"
    text = _fmt_digest(d, "60秒读懂世界", num)

    # 单气泡直发，避免宿主按换行拆成多条
    wx = _host._caps.get("wx")
    user = ctx.get("username") or ctx.get("user_id")
    if wx is not None and user:
        try:
            wx.SendMsg(msg=text, who=user)
            return ""
        except Exception as e:
            _host.log.warning(f"微信直发失败: {e}")
    return text


def on_startup(host):
    global _host
    _host = host
    host.log.info("news 插件已启动（ALAPI 60秒读懂世界 · /新闻 + 定时早报）")
    import threading
    threading.Thread(target=_push_worker, name="news-push", daemon=True).start()


# ---------------- 每日定时早报 ----------------

def _screen_ready(wx):
    """发送前自检：桌面可截图 + 微信窗口在屏幕内。

    宿主走 UIA+坐标路线，RDP 断开/锁屏/窗口被拖出屏幕时截图直接抛错，
    此时硬发会卡满 180s 触发宿主看门狗自杀重启，把整个 bot 一起拖瘫。
    """
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        hwnd = getattr(wx, "main_hwnd", None)
        if hwnd:
            if u.IsIconic(hwnd):
                return False, "微信窗口被最小化"
            r = wintypes.RECT()
            u.GetWindowRect(hwnd, ctypes.byref(r))
            vx, vy = u.GetSystemMetrics(76), u.GetSystemMetrics(77)
            vw, vh = u.GetSystemMetrics(78), u.GetSystemMetrics(79)
            px, py = r.left + 20, r.top + 20
            if not (vx <= px < vx + vw and vy <= py < vy + vh):
                return False, f"微信窗口不在屏幕范围内（位置 {r.left},{r.top}）"
    except Exception:
        pass  # 探测本身出问题不拦截，交给实际发送
    try:
        from PIL import ImageGrab
        ImageGrab.grab(bbox=(0, 0, 32, 32))
        return True, ""
    except Exception as e:
        return False, f"桌面无法截图（{e}），RDP 可能已断开或已锁屏"


def _push_worker():
    import datetime as _dt
    global _skip_logged
    while True:
        time.sleep(30)
        try:
            cfg = _settings()
            push = cfg.get("push") or {}
            if not push.get("enabled"):
                continue
            hh, mm = [int(x) for x in (push.get("time") or "07:00").split(":")]
            now = _dt.datetime.now()
            start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            grace = max(10, int(push.get("grace") or _GRACE_DEFAULT))
            deadline = start + _dt.timedelta(minutes=grace)
            if now < start:
                continue
            today = now.strftime("%Y-%m-%d")
            if _host.load("last_push", "") == today:
                if _skip_logged != today:
                    _skip_logged = today
                    _host.log.info("今日早报已推送完成，本时段不再重复"
                                   "（新配置自下一窗口起生效）")
                continue
            if now > deadline:
                mark = "timeout-" + today
                if _skip_logged != mark:
                    _skip_logged = mark
                    _host.log.warning(f"今日早报错过 {start:%H:%M} 且超出补推时限"
                                      f"（{grace} 分钟，至 {deadline:%H:%M}），今天不再重试")
                continue
            targets = push.get("targets")
            if not targets:
                targets = [push.get("target") or "用户A"]
            targets = [str(t).strip() for t in targets if str(t).strip()]
            wx = _host._caps.get("wx")
            if wx is None:
                _host.log.warning("无 wx 直发能力，早报未推送")
                continue
            if time.time() < float(_host.load("next_try", 0) or 0):
                continue
            done = _host.load("push_done", None) or {}
            got = [str(t) for t in (done.get("targets") or [])] \
                if done.get("date") == today else []
            pending = [t for t in targets if t not in got]
            if not pending:
                _host.store("last_push", today)
                continue
            ready, why = _screen_ready(wx)
            if not ready:
                _host.store("next_try", time.time() + _RETRY_MIN * 60)
                _host.log.warning(f"早报补推暂缓：{why}。{_RETRY_MIN} 分钟后重试"
                                  f"（补推截止 {deadline:%H:%M}）")
                continue
            digest = _alapi_digest(cfg)
            if not digest:
                _host.store("next_try", time.time() + _RETRY_MIN * 60)
                _host.log.warning(f"早报无内容，{_RETRY_MIN} 分钟后重试")
                continue
            ok, failed = [], []
            for t in pending:
                try:
                    wx.SendMsg(msg=digest, who=t)
                    ok.append(t)
                    _host.log.info(f"早报已推送给 {t}（{len(digest)}字）")
                except Exception as e:
                    failed.append(t)
                    _host.log.warning(f"早报推送给 {t} 失败: {e}")
            if ok:
                _host.store("push_done", {"date": today, "targets": got + ok})
            if not failed:
                _host.store("last_push", today)
                _host.store("push_done", {})
                _host.store("next_try", 0)
            else:
                _host.store("next_try", time.time() + _RETRY_MIN * 60)
                _host.log.warning(f"早报有 {len(failed)} 个目标未送达"
                                  f"（{'、'.join(failed)}），{_RETRY_MIN} 分钟后只补这些")
        except Exception as e:
            try:
                _host.log.warning(f"早报推送失败: {e}")
            except Exception:
                pass


def cmd_trial(arg, ctx):
    """/试推：无视时间窗口与当日去重，按当前白名单立即推一轮（验证配置用）。"""
    if not _host:
        return "新闻插件还没就绪"
    cfg = _settings()
    push = cfg.get("push") or {}
    targets = [str(t).strip() for t in (push.get("targets") or []) if str(t).strip()]
    if not targets:
        return "推送白名单是空的，先在 WebUI「插件管理 → 今日新闻 → 设置」里勾选目标"
    wx = _host._caps.get("wx")
    if wx is None:
        return "微信直发通道暂不可用"
    ready, why = _screen_ready(wx)
    if not ready:
        return f"试推已取消：{why}"
    digest = _alapi_digest(cfg)
    if not digest:
        return "ALAPI 抓取失败，稍后再试（详见插件日志）"
    ok = []
    for t in targets:
        try:
            wx.SendMsg(msg=digest, who=t)
            ok.append(t)
            _host.log.info(f"试推已发送给 {t}（{len(digest)}字）")
        except Exception as e:
            _host.log.warning(f"试推 {t} 失败: {e}")
    if not ok:
        return "试推全部失败，详见插件日志"
    lost = [t for t in targets if t not in ok]
    tip = f"已试推 {len(ok)}/{len(targets)} 个目标：{'、'.join(ok)}"
    if lost:
        tip += f"；失败：{'、'.join(lost)}"
    return tip


COMMANDS = {"/新闻": cmd_news, "/news": cmd_news, "/今日新闻": cmd_news,
            "/试推": cmd_trial}
