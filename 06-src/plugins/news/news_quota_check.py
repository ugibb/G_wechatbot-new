# -*- coding: utf-8 -*-
"""news 早报的 ALAPI 额度/缓存断言（打桩：不发微信、不真连接口，只数调用次数）。

跑法：python -X utf8 06-src/plugins/news/news_quota_check.py → 期望 PASS 24 / FAIL 0
契约：一天一版内容 → 全天最多 1 次真实调用；唯一例外是缓存停在昨天版且已过 06 点，
允许「升级重取」这 1 次，所以硬上限 2 次/天，再加 _DAY_LIMIT=10 的护栏兜底。
"""
import importlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main  # noqa: E402

OK = FAIL = 0


def check(name, cond, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("PASS  %s" % name)
    else:
        FAIL += 1
        print("FAIL  %s  %s" % (name, extra))


class Log:
    def info(self, m): pass
    def warning(self, m): pass
    def error(self, m): pass


class FakeHost:
    def __init__(self, kv=None):
        self.log = Log()
        self.kv = dict(kv or {})
        self._caps = {}

    def settings(self):
        return {"alapi_token": "t", "num": 10, "cache_ttl": 600, "push": {}}

    def load(self, key, default=None):
        return self.kv.get(key, default)

    def store(self, key, value):
        self.kv[key] = value


class FakeNow(datetime):
    _val = datetime(2026, 12, 20, 8, 0, 0)

    @classmethod
    def now(cls, tz=None):
        return cls._val

    @classmethod
    def set(cls, s):
        cls._val = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


CALLS = []
FAKE_PAYLOAD = {}


class Resp:
    def __init__(self, payload):
        self._p = payload

    def json(self):
        return self._p


def fake_get(url, params=None, timeout=None):
    CALLS.append(1)
    return Resp(FAKE_PAYLOAD)


class FakeTime:
    shift = 0

    @classmethod
    def time(cls):
        return time.time() + cls.shift

    @staticmethod
    def sleep(s):
        time.sleep(s)


def payload(day, n=15):
    return {"code": 200, "message": "success", "data": {
        "date": day, "weiyu": "【微语】测试", "news": ["%d、条目%d" % (i, i) for i in range(1, n + 1)]}}


def boot(kv=None, at=None, body=None, shift=0):
    """模拟 bot 重启：重载模块（内存态清零）+ 注入落盘 kv。"""
    global FAKE_PAYLOAD
    importlib.reload(main)
    main.datetime = FakeNow
    main.requests.get = fake_get
    main.time = FakeTime
    FakeTime.shift = shift
    if at:
        FakeNow.set(at)
    if body is not None:
        FAKE_PAYLOAD = body
    CALLS[:] = []
    h = FakeHost(kv)
    main._host = h
    return h


def news(arg=""):
    return main.cmd_news(arg, {"username": None})


print("=== A. 同一天多入口混用 ===")
h = boot(at="2026-12-20 08:00:00", body=payload("2026-12-20"))
news()
news("5")
news("15")
news()
main._alapi_digest(h.settings())
check("一天内 5 次触发只调 1 次接口", len(CALLS) == 1, len(CALLS))
check("条数只影响渲染不影响取数", len(news("3").splitlines()) == 5, news("3"))
check("早报恒为全量 15 条+微语+标题",
      len(main._alapi_digest(h.settings()).splitlines()) == 17)
check("标题用的是当天日期", "12月20日 星期日" in news(), news()[:40])
check("渲染完仍未再调接口", len(CALLS) == 1, len(CALLS))

print("=== B. 重启后仍吃缓存 ===")
h2 = boot(h.kv, at="2026-12-20 15:00:00")
news()
main._alapi_digest(h2.settings())
check("重启（内存清空）后一次接口都不调", len(CALLS) == 0, len(CALLS))

print("=== C. 凌晨拿到昨天版 → 白天升级重取 ===")
h = boot(at="2026-12-21 00:30:00", body=payload("2026-12-20"))
t1 = news()
news()
check("凌晨问两次只调 1 次（昨天版也算当日已有缓存）", len(CALLS) == 1, len(CALLS))
check("标题诚实标出昨天版期", "12月20日" in t1 and "12月21日" not in t1, t1.splitlines()[0])
FAKE_PAYLOAD = payload("2026-12-21")
FakeNow.set("2026-12-21 08:00:00")
t3 = main._alapi_digest(h.settings())
check("过了 06 点允许升级重取一次", len(CALLS) == 2, len(CALLS))
check("升级取到当天版后标题跟着变", "12月21日 星期一" in t3, t3.splitlines()[0])
news()
main._alapi_digest(h.settings())
check("已是当天版后不再调", len(CALLS) == 2, len(CALLS))

print("=== D. 升级重取失败：不刷额度、不开天窗 ===")
h = boot(at="2026-12-22 00:20:00", body=payload("2026-12-21"))
news()
check("跨天后允许新的一天首取", len(CALLS) == 1, len(CALLS))
FAKE_PAYLOAD = {"code": 429, "message": "今日调用次数已达上限"}
FakeNow.set("2026-12-22 08:00:00")
d1 = main._alapi_digest(h.settings())
d2 = main._alapi_digest(h.settings())
news()
news("5")
check("失败后当天不再试第三次", len(CALLS) == 2, len(CALLS))
check("接口挂了仍用昨天版兜底", bool(d1) and d1 == d2 and "12月21日" in d1, d1)

print("=== E. 一次都没取到 → 失败冷却 ===")
h = boot(at="2026-12-22 08:00:00", body={"code": 500, "message": "boom"})
check("全失败时给出提示文字", "暂时抓取失败" in news(), news())
check("失败也计一次调用（请求确实发出去了）", len(CALLS) == 1, len(CALLS))
news()
news()
check("冷却期内再问不打接口", len(CALLS) == 1, len(CALLS))
FAKE_PAYLOAD = payload("2026-12-22")
FakeNow.set("2026-12-22 09:00:00")
FakeTime.shift = 700  # 时钟往前推过 cache_ttl（600s）
check("冷却过后自动恢复", "12月22日" in news(), news()[:40])
check("恢复后只多调一次", len(CALLS) == 2, len(CALLS))

print("=== F. 日调用上限（护栏） ===")
h = boot({"api_calls": {"date": "2026-12-22", "n": main._DAY_LIMIT}},
         at="2026-12-22 10:00:00", body=payload("2026-12-22"))
news()
check("达到 _DAY_LIMIT 后彻底不发请求", len(CALLS) == 0, len(CALLS))

print("=== G. kv.json 键名与体量 ===")
h = boot(at="2026-12-20 08:00:00", body=payload("2026-12-20"))
news()
news("3")
raw = json.dumps(h.kv, ensure_ascii=False)
check("只写这三个键", set(h.kv) <= {"digest", "next_fetch", "api_calls"}, sorted(h.kv))
check("一天的缓存体量在几 KB 内", len(raw) < 8192, len(raw))
c = h.kv["digest"]
check("缓存记下版期与升级状态", c["content_date"] == "2026-12-20" and c["upgrade"] is False, c)
check("api_calls 记的是当日累计", h.kv["api_calls"] == {"date": "2026-12-20", "n": 1}, h.kv)

print("\nPASS %d / FAIL %d" % (OK, FAIL))
sys.exit(1 if FAIL else 0)
