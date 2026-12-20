# -*- coding: utf-8 -*-
"""friend_watch 断言测试：前缀匹配 / 新好友三件套 / 老熟人只登记 / 改名 / 去重 / 防呆。

跑法：06-src 下 `python tools/friend_watch_tests.py`，全绿退出码 0。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import friend_watch  # noqa: E402

PASS = FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {label}")
    else:
        FAIL += 1
        print(f"  NOK {label}  {extra}")


class FakeCfgIO:
    """替 config_editor：内存版 parse_config / update_config。"""

    def __init__(self, listen, watch):
        self.listen = [list(p) for p in listen]
        self.watch = dict(watch)
        self.writes = 0

    def parse_config(self):
        return {"LISTEN_LIST": [list(p) for p in self.listen],
                "FRIEND_WATCH": dict(self.watch)}

    def update_config(self, new_values):
        if "LISTEN_LIST" in new_values:
            self.listen = [list(p) for p in new_values["LISTEN_LIST"]]
            self.writes += 1


class FakeStore:
    def __init__(self, contacts=None):
        self.rows = {c["chat_name"]: dict(c) for c in (contacts or [])}
        self.outbox = []

    def list_contacts(self, limit=2000):
        out = []
        for c in self.rows.values():
            d = dict(c)
            d.setdefault("msg_count", 0)
            out.append(d)
        return out

    def get_contact(self, name):
        return dict(self.rows[name]) if name in self.rows else None

    def save_contact(self, name, **kw):
        cur = self.rows.get(name, {"chat_name": name})
        cur.update({k: v for k, v in kw.items() if v is not None})
        cur["chat_name"] = name
        self.rows[name] = cur
        return cur

    def create_outbox(self, kind, chat_name="", payload=None):
        self.outbox.append({"kind": kind, "chat_name": chat_name,
                            "payload": payload or {}})
        return len(self.outbox)


class FakeDb:
    def __init__(self, names):
        self.names = names

    def nickname_map(self, refresh=False):
        return dict(self.names)


def run_scan(cfg_io, store, names, persona_dir, now=1000.0):
    logs = []
    n = friend_watch.scan_once(None, store, lambda m, lv="info": logs.append(m),
                               cfg_io=cfg_io, persona_dir=persona_dir,
                               db=FakeDb(names), now=now)
    return n, logs


WATCH_CARD = {"title": "嗨，欢迎小票", "sections": [{"head": "试一句"}]}
WATCH_ON = {"enabled": True, "prefixes": ["买菜-"], "persona": "买菜助手",
            "welcome": "嗨，我是你的买菜小助手～", "card": WATCH_CARD}


def persona_dir():
    d = tempfile.mkdtemp(prefix="fw_prompts_")
    with open(os.path.join(d, "买菜助手.md"), "w", encoding="utf-8") as f:
        f.write("# persona\n")
    return d


print("== 1. 前缀匹配 ==")
check("买菜-张三 命中", friend_watch.match_prefix("买菜-张三", ["买菜-"]))
check("张三 不命中", not friend_watch.match_prefix("张三", ["买菜-"]))
check("有空格也命中", friend_watch.match_prefix(" 买菜-张三 ", ["买菜-"]))
check("裸前缀不算人", not friend_watch.match_prefix("买菜-", ["买菜-"]))

print("== 2. 总开关/防呆 ==")
pd = persona_dir()
cfg_off = FakeCfgIO([], {"enabled": False, "prefixes": ["买菜-"], "persona": "买菜助手",
                         "welcome": "w"})
n, _ = run_scan(cfg_off, FakeStore(), {"w1": "买菜-张三"}, pd)
check("disabled 什么都不做", n == 0 and cfg_off.writes == 0 and not cfg_off.listen)

cfg_nowel = FakeCfgIO([], {"enabled": True, "prefixes": ["买菜-"], "persona": "买菜助手",
                           "welcome": "  "})
st = FakeStore()
n, logs = run_scan(cfg_nowel, st, {"w1": "买菜-张三"}, pd)
check("无 card → 接入但不发文字版欢迎", n == 1 and not st.outbox
      and any("card" in m for m in logs), (n, st.outbox, logs))

cfg_nopers = FakeCfgIO([], {"enabled": True, "prefixes": ["买菜-"], "persona": "不存在人设",
                            "welcome": "w"})
n, logs = run_scan(cfg_nopers, FakeStore(), {"w1": "买菜-张三"}, pd)
check("人设文件缺失 → 跳过并告警", n == 0 and cfg_nopers.writes == 0 and len(logs) == 1)

print("== 3. 真·新好友三件套 + 二扫去重 ==")
cfg = FakeCfgIO([["老周", "买菜助手"]], WATCH_ON)
st = FakeStore()
n, logs = run_scan(cfg, st, {"wx_a": "买菜-张三", "wx_b": "老李",
                             "g1@chatroom": "买菜-测试群"}, pd)
check("接入 1 人（群/无前缀不计）", n == 1, n)
check("LISTEN_LIST 追加且人设正确",
      ["买菜-张三", "买菜助手"] in cfg.listen, cfg.listen)
check("contacts 建档 auto_reply=1 + wxid",
      st.rows.get("买菜-张三", {}).get("auto_reply") == 1
      and st.rows["买菜-张三"].get("wxid") == "wx_a")
check("欢迎小票已入 outbox（仅 PNG，无文字通道）",
      st.outbox == [{"kind": "welcome_card", "chat_name": "买菜-张三",
                     "payload": {"card": WATCH_CARD}}], st.outbox)
n2, _ = run_scan(cfg, st, {"wx_a": "买菜-张三", "wx_b": "老李"}, pd, now=2000.0)
check("二扫不重复接入/重发", n2 == 0 and len(st.outbox) == 1, (n2, st.outbox))

print("== 4. 老熟人（有历史）只纠人设不发欢迎语 ==")
cfg = FakeCfgIO([["老郭", "抽象的女的"], ["买菜-老郭", "抽象的女的"]], WATCH_ON)
st = FakeStore([{"chat_name": "老郭", "wxid": "wx_g", "last_ts": 999, "msg_count": 30,
                 "profile": {}},
                {"chat_name": "买菜-老郭", "wxid": "wx_g", "last_ts": 0, "msg_count": 12,
                 "profile": {}}])
n, logs = run_scan(cfg, st, {"wx_g": "买菜-老郭"}, pd)
check("返回 0（不算新接入）", n == 0, n)
check("人设已纠为 买菜助手",
      ["买菜-老郭", "买菜助手"] in cfg.listen
      and all(p[0] != "买菜-老郭" or p[1] == "买菜助手" for p in cfg.listen), cfg.listen)
check("不发欢迎语", not st.outbox, st.outbox)
check("已登记 grocery_watch",
      st.rows["买菜-老郭"]["profile"].get("grocery_watch", {}).get("backfill") is True)

print("== 5. 改备注：监听跟人走，欢迎语不重发 ==")
cfg = FakeCfgIO([["老周", "买菜助手"]], WATCH_ON)
st = FakeStore([{"chat_name": "买菜-张三", "wxid": "wx_a", "last_ts": 0, "msg_count": 0,
                 "profile": {"grocery_watch": {"ts": 1}}},
                {"chat_name": "老周", "wxid": "wx_h", "last_ts": 5, "msg_count": 9,
                 "profile": {}}])
cfg.listen = [["老周", "买菜助手"], ["买菜-张三", "买菜助手"]]
n, logs = run_scan(cfg, st, {"wx_a": "买菜-张三(回头客)", "wx_h": "老周"}, pd)
check("改名不重发欢迎语", n == 0 and not st.outbox, (n, st.outbox))
check("监听项就地改名",
      ["买菜-张三(回头客)", "买菜助手"] in cfg.listen
      and "买菜-张三" not in [p[0] for p in cfg.listen], cfg.listen)
check("档案跟进新名并记 renamed_from",
      st.rows.get("买菜-张三(回头客)", {}).get("profile", {}).get("grocery_watch", {})
      .get("renamed_from") == "买菜-张三")

print("== 6. 名字撞车：已有同名单条目只换人设 ==")
cfg = FakeCfgIO([["买菜-王五", "抽象的女的"]], WATCH_ON)
st = FakeStore()
n, logs = run_scan(cfg, st, {"wx_w": "买菜-王五"}, pd)
check("条目不重复", sum(1 for p in cfg.listen if p[0] == "买菜-王五") == 1, cfg.listen)
check("人设换成 买菜助手", cfg.listen[0][1] == "买菜助手", cfg.listen)
check("新无历史 → 欢迎语照发", len(st.outbox) == 1)

print("== 7. 老朋友行没落 wxid：按底子名兜底 ==")
cfg = FakeCfgIO([["老郭", "买菜助手"]], WATCH_ON)
st = FakeStore([{"chat_name": "老郭", "wxid": "", "last_ts": 0, "msg_count": 42,
                 "profile": {}}])
n, logs = run_scan(cfg, st, {"wx_g_new": "买菜-老郭"}, pd)
check("按名字认旧人，不发欢迎语", n == 0 and not st.outbox, (n, st.outbox))
check("仍补登记 grocery_watch",
      st.rows["买菜-老郭"]["profile"].get("grocery_watch", {}).get("backfill") is True)

print(f"\n结果: {PASS} 通过 / {FAIL} 失败")
sys.exit(1 if FAIL else 0)
