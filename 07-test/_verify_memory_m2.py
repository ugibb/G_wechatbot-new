"""M2 验收：切读（原文窗口 + 召回注入）+ 即时例外通道 + 纯规则维护。

全程临时库 + 假模型，**不写线上一个字节、不花一分钱**。
运行：.venv\\Scripts\\python.exe -X utf8 07-test\\_verify_memory_m2.py
"""
import json
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "06-src"))

import assistant_store as store          # noqa: E402
import memory_service as ms              # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="m2_verify_"))
RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   | {detail}" if detail else ""), flush=True)


store.DB_PATH = TMP / "m2.db"
store._initialized = False
store.init_db()
ms.set_enabled(True)
ms._read_cache = (0.0, True)

# 留档钩子会自动起即时线程；本脚本要自己控制调用时机，故先把钩子降回纯 observe
_orig_on_recorded = ms.on_recorded
ms.on_recorded = lambda mid: ms.observe(int(mid))

PK = "private:wxid_m2person"
GK = "group:88888@chatroom"
store.save_contact("小美", chat_type="private", wxid="wxid_m2person")
store.save_contact("测试群", chat_type="group", wxid="88888@chatroom")


def rec(chat, wxid, ctype, direction, content, ts=None, msg_type="text", sender=""):
    return store.record_message(chat, direction, content, chat_type=ctype, chat_wxid=wxid,
                                msg_type=msg_type, sender=sender,
                                ts=ts or int(time.time()))


def cq(sql, args=()):
    con = store._connect()
    try:
        return [dict(r) for r in con.execute(sql, args).fetchall()]
    finally:
        con.close()


def ex(sql, args=()):
    con = store._connect()
    try:
        con.execute(sql, args)
        con.commit()
    finally:
        con.close()


CALLS = []
FAKE = {"payload": {"facts": []}, "tin": 77, "tout": 11}


def fake_llm(prompt, **kw):
    CALLS.append((prompt, kw))
    return json.dumps(FAKE["payload"]), FAKE["tin"], FAKE["tout"]


_orig_llm = ms._llm_call
ms._llm_call = fake_llm

print("\n== A 切读：会话定位与原文窗口 ==", flush=True)

check("A1 MEMORY_V3_READ 默认开", ms.read_enabled())
_orig_cfg = ms._cfg_value
ms._cfg_value = lambda k, d=None: False if k == "MEMORY_V3_READ" else _orig_cfg(k, d)
ms._read_cache = (0.0, True)
check("A2 config 开关关掉即回旧路径", not ms.read_enabled())
ms._cfg_value = _orig_cfg
ms._read_cache = (0.0, True)
check("A2b 开关恢复", ms.read_enabled())

check("A3 私聊 key 走 wxid", ms.reply_key("小美") == PK, ms.reply_key("小美"))
check("A4 群聊 key 走 chatroom", ms.reply_key("测试群") == GK, ms.reply_key("测试群"))
check("A5 未知会话降级 name: 键", ms.reply_key("查无此人").startswith("name:"),
      ms.reply_key("查无此人"))

base = int(time.time()) - 7200
ids = []
for i in range(12):
    ids.append(rec("小美", "wxid_m2person", "private", "in", f"第{i}轮我说点事情", ts=base + i * 60))
    ids.append(rec("小美", "wxid_m2person", "private", "out", f"第{i}轮我回复了", ts=base + i * 60 + 5))
cur = rec("小美", "wxid_m2person", "private", "in", "这是本轮的新消息", ts=base + 900)

hist = ms.window_history("小美")
check("A6 窗口剥掉当前轮 in 行（否则同一句进两遍）",
      all("这是本轮的新消息" not in h["content"] for h in hist))
check("A7 窗口 role 只有 user/assistant 且末条为 assistant",
      hist and hist[-1]["role"] == "assistant" and {h["role"] for h in hist} <= {"user", "assistant"})
check("A8 窗口不超 WORKING_BUDGET",
      sum(len(h["content"]) for h in hist) <= ms.WORKING_BUDGET,
      f"{sum(len(h['content']) for h in hist)} 字 / 预算 {ms.WORKING_BUDGET}")
turns = sum(1 for h in hist if h["role"] == "user")
check("A9 窗口轮数不超 WORKING_TURNS", turns <= ms.WORKING_TURNS, f"{turns} 轮")
check("A10 窗口保留最新几轮而非最旧", "第11轮" in hist[-1]["content"], hist[-1]["content"])

merged = []
for h in hist:
    if merged and merged[-1]["role"] == h["role"]:
        merged[-1]["content"] += "\n" + h["content"]
    else:
        merged.append(dict(h))
check("A11 合并后 user/assistant 严格交替",
      all(merged[i]["role"] != merged[i + 1]["role"] for i in range(len(merged) - 1)))

# 回显拆句不得进窗口
host = rec("小美", "wxid_m2person", "private", "out", "第一句\n第二句", ts=base + 1000)
echo = rec("小美", "wxid_m2person", "private", "out", "第一句", ts=base + 1001)
ex("UPDATE messages SET meta=? WHERE id=?", (json.dumps({"echo_split": 1, "echo_of": host}), echo))
hist2 = ms.window_history("小美", budget=2000)
check("A12 窗口排除微信回显拆句", all("第一句" != h["content"].strip() for h in hist2))

store.save_contact("小美改名了", chat_type="private", wxid="wxid_m2person")
check("A13 改昵称不断档（新名仍取到同一会话历史）",
      ms.reply_key("小美改名了") == PK and len(ms.window_history("小美改名了")) > 0)

print("\n== A2 切读：记忆块注入 ==", flush=True)
now = int(time.time())
con = store._connect()
ms._write_profile(con, PK, "注重健康，常出差", now)
ms._upsert_fact(con, {"chat_key": PK, "kind": "event", "text": "小美周三要去医院复查",
                      "importance": 4, "source_ids": [ids[0]]}, now)
ms._upsert_fact(con, {"chat_key": GK, "kind": "event", "text": "群里有人抢票去广州",
                      "importance": 4, "source_ids": []}, now)
con.commit()
con.close()

blk = ms.memory_block(PK, ms.recall_query(PK, "周三复查医院"))
check("A14 记忆块含画像与相关事实",
      "### 用户画像" in blk and "### 相关记忆" in blk and "复查" in blk, blk.replace("\n", " | "))
check("A15 记忆块以 ## 记忆片段 开头（bot 按此标记整段替换）", blk.startswith("## 记忆片段"))
gblk = ms.memory_block(GK, ms.recall_query(GK, "复查医院"))
check("A16 群聊块不含私聊事实（C4）", "复查" not in gblk, gblk.replace("\n", " | "))
check("A17 无命中且无画像 → 空串（调用方保留 prompt 原段）",
      ms.memory_block("private:wxid_陌生人", "随便说点什么") == "")
q = ms.recall_query(PK, "那家店还打折吗")
check("A18 query 带话题锚点而不只有本轮原文", len(q) > len("那家店还打折吗"), q)
prof_len = len(ms.profile_text(PK))
fact_len = sum(len(d["text"]) for d in ms.recall(PK, "周三复查医院"))
check("A19 注入总量不超 画像+事实 预算",
      prof_len <= ms.PROFILE_BUDGET and fact_len <= ms.RECALL_BUDGET,
      f"画像 {prof_len} / 事实 {fact_len}")
check("A20 画像不在事实块里重复出现（常驻一次就够）",
      all(d["kind"] != "profile" for d in ms.recall(PK, "注重健康 常出差", budget=2000)))

# 单条超预算：实测一条早报就能吃满 350 字，不能因此丢掉整个窗口
long_out = rec("小美", "wxid_m2person", "private", "out", "早报正文" * 200, ts=base + 1100)
hist3 = ms.window_history("小美")
check("A21 最新单条超预算 → 截断该条而非整窗清空",
      bool(hist3) and sum(len(h["content"]) for h in hist3) <= ms.WORKING_BUDGET,
      f"{len(hist3)} 条 / {sum(len(h['content']) for h in hist3)} 字")
check("A22 截断条带省略号且保留最新一条", hist3 and hist3[-1]["content"].endswith("…"),
      hist3[-1]["content"][-12:] if hist3 else "(空)")
check("A23 长单条不挤掉历史轮次（单条占比上限）",
      len(hist3) >= 2 and max(len(h["content"]) for h in hist3)
      <= max(ms.MIN_WINDOW_SNIPPET, int(ms.WORKING_BUDGET * ms.WINDOW_ROW_SHARE)),
      f"{len(hist3)} 条，最长 {max(len(h['content']) for h in hist3)} 字")

print("\n== B 即时例外通道 ==", flush=True)


def row_of(mid):
    return cq("SELECT * FROM messages WHERE id=?", (mid,))[0]


m_exp = rec("小美", "wxid_m2person", "private", "in", "/记一下 我对花生过敏")
m_cor = rec("小美", "wxid_m2person", "private", "in", "我不是那个意思，我不喜欢吃辣")
m_pro = rec("小美", "wxid_m2person", "private", "in", "我明天给你发照片")
m_plain = rec("小美", "wxid_m2person", "private", "in", "我下周去南京开会")
m_out = rec("小美", "wxid_m2person", "private", "out", "/记一下 这是机器人自己说的")
m_img = rec("小美", "wxid_m2person", "private", "in", "发送了图片：一张风景照")
check("B1 显式 /记一下 → explicit", ms.instant_kind(row_of(m_exp)) == "explicit")
check("B2 纠正 → correction", ms.instant_kind(row_of(m_cor)) == "correction")
check("B3 承诺（第一人称+时间）→ promise", ms.instant_kind(row_of(m_pro)) == "promise")
check("B4 普通事件不走即时（次日结账）", ms.instant_kind(row_of(m_plain)) == "")
check("B5 out 方向不触发", ms.instant_kind(row_of(m_out)) == "")
check("B6 AI 识图描述不触发", ms.instant_kind(row_of(m_img)) == "")
m_no_time = rec("小美", "wxid_m2person", "private", "in", "我会处理这件事的")
check("B7 承诺无明确时间不触发（避免误判）", ms.instant_kind(row_of(m_no_time)) == "")

FAKE["payload"] = {"facts": [{"kind": "pref", "text": "小美对花生过敏", "importance": 5,
                              "chat_key": "group:越界键", "source_ids": [999999]}]}
CALLS.clear()
stats = ms.instant_extract(m_exp)
check("B8 一次小调用产事实并回填水位",
      stats["calls"] == 1 and stats["insert"] == 1
      and row_of(m_exp)["extracted_at"] > 0, str(stats))
row = cq("SELECT * FROM memories WHERE text LIKE '%花生过敏%'")[0]
check("B9 chat_key/source_ids 由代码填，模型越界值被覆盖",
      row["scope"] == PK and json.loads(row["source_ids"]) == [m_exp],
      f"{row['scope']} {row['source_ids']}")
check("B10 max_tokens 受即时通道上限约束",
      CALLS[-1][1].get("max_tokens", 9999) <= ms.INSTANT_MAX_OUTPUT * 2, str(CALLS[-1][1]))
check("B11 输入正文不超 INSTANT_MAX_INPUT",
      len(CALLS[-1][0]) <= ms.INSTANT_MAX_INPUT + len(ms._INSTANT_PROMPT) + 200,
      f"{len(CALLS[-1][0])} 字")
check("B12 trace 记 instant 与真实 usage",
      cq("SELECT * FROM memory_trace WHERE kind='instant' ORDER BY id DESC")[0]["tokens_in"] == 77)
n0 = len(CALLS)
stats = ms.instant_extract(m_exp)
check("B13 已提炼行不重复调用", stats["calls"] == 0 and len(CALLS) == n0, str(stats))

# 纠正：先立一条旧事实，再纠正
con = store._connect()
_, old_id = ms._upsert_fact(con, {"chat_key": PK, "kind": "pref", "text": "小美喜欢吃辣",
                                  "importance": 4, "source_ids": [ids[2]]}, now)
con.commit()
con.close()
FAKE["payload"] = {"facts": [{"kind": "pref", "text": "小美不喜欢吃辣", "importance": 5}]}
stats = ms.instant_extract(m_cor)
newrow = cq("SELECT * FROM memories WHERE text='小美不喜欢吃辣'")[0]
oldrow = cq("SELECT * FROM memories WHERE id=?", (old_id,))[0]
check("B14 纠正 → 新条 supersedes 旧 id", stats["supersede"] == 1
      and int(newrow["supersedes"]) == old_id, str(stats))
check("B15 旧条降权到注入阈值以下",
      float(oldrow["confidence"]) < ms.CONFIDENCE_MIN_INJECT, str(oldrow["confidence"]))
check("B16 旧条保留可追（不删行）", bool(oldrow) and oldrow["status"] == "active")
got = ms.recall(PK, "喜欢吃辣", budget=2000)
check("B17 纠正后召回不再返回旧事实（C3）",
      all(int(d["id"]) != old_id for d in got), f"{[(d['id'], d['text']) for d in got]}")

# 方案 A：被取代的老条不能被「再次确认」复活成死行（设计文 §18.7）
con = store._connect()
act_a, mid_a = ms._upsert_fact(con, {"chat_key": PK, "kind": "pref", "text": "小美喜欢吃辣",
                                     "importance": 4, "source_ids": [ids[3]]}, now)
con.commit()
con.close()
chain = cq("SELECT * FROM memories WHERE id=?", (mid_a,))[0]
check("B17a 再次确认已被取代的事实 → INSERT 新条而非 UPDATE 死条",
      act_a == "supersede" and mid_a not in (old_id, int(newrow["id"])), f"{act_a} id={mid_a}")
check("B17b 新条取代的是链上活跃的那条（不是已死的旧条）",
      int(chain["supersedes"]) == int(newrow["id"]), str(chain["supersedes"]))
check("B17c 被取代的活跃条降权",
      float(cq("SELECT confidence FROM memories WHERE id=?", (newrow["id"],))[0]["confidence"])
      < ms.CONFIDENCE_MIN_INJECT)
check("B17d source_ids 并入历史来源（可追到最初那次表态）",
      set(json.loads(chain["source_ids"])) >= {ids[2], ids[3]}, chain["source_ids"])
got_a = ms.recall(PK, "喜欢吃辣", budget=2000)
check("B17e 最新表态能注入，旧的相反表态退出（链条按时间往前走）",
      [int(d["id"]) for d in got_a] == [mid_a], f"{[(d['id'], d['text']) for d in got_a]}")
con = store._connect()
cyc1 = ms._insert_fact(con, PK, "event", "环测试甲", 3, [], None, now)
cyc2 = ms._insert_fact(con, PK, "event", "环测试乙", 3, [], None, now, supersedes=cyc1)
con.execute("UPDATE memories SET supersedes=? WHERE id=?", (cyc2, cyc1))
con.commit()
cyc_head = ms._chain_head(con, cyc1)
con.close()
check("B17f 链头查找有环保护（互相取代不死循环）", cyc_head in (cyc1, cyc2), str(cyc_head))

FAKE["payload"] = {"facts": [{"kind": "promise", "text": "小美明天发照片",
                              "importance": 4, "due": "2026-12-16"}]}
ms.instant_extract(m_pro)
prow = cq("SELECT * FROM memories WHERE text='小美明天发照片'")[0]
import datetime as _dt                   # noqa: E402
want = int(_dt.datetime(2026, 12, 16, 23, 59, 59).timestamp())
check("B18 promise 的 due → 当日 23:59:59", int(prow["expires_ts"]) == want,
      f"{prow['expires_ts']} vs {want}")
con = store._connect()
_, evid = ms._upsert_fact(con, {"chat_key": PK, "kind": "event", "text": "小美明年去日本旅游",
                                "importance": 3, "due": "2026-12-16", "source_ids": []}, now)
con.commit()
con.close()
check("B19 非 promise 的 due 被忽略（不提前扔掉有用历史）",
      cq("SELECT expires_ts FROM memories WHERE id=?", (evid,))[0]["expires_ts"] is None)


def boom(_prompt, **kw):
    raise RuntimeError("模拟模型故障")


m_fail = rec("小美", "wxid_m2person", "private", "in", "/记一下 我换工作了")
ms._llm_call = boom
stats = ms.instant_extract(m_fail)
check("B20 即时失败不回填水位（次日批处理兜底）",
      stats["calls"] == 0 and row_of(m_fail)["extracted_at"] == 0)
check("B21 失败写 instant_failed 度量",
      cq("SELECT COUNT(*) c FROM memory_trace WHERE kind='instant_failed'")[0]["c"] >= 1)
ms._llm_call = fake_llm

# on_recorded：只对新鲜消息起线程，历史重放不得触发模型
WORKED = []
_orig_worker = ms._instant_worker
ms._instant_worker = lambda mid: WORKED.append(mid)
m_fresh = rec("小美", "wxid_m2person", "private", "in", "/记一下 我喜欢喝美式")
_orig_on_recorded(m_fresh)
for _ in range(40):
    if WORKED:
        break
    time.sleep(0.05)
check("B22 新鲜即时消息 → 起后台线程", WORKED == [m_fresh], str(WORKED))
WORKED.clear()
m_old = rec("小美", "wxid_m2person", "private", "in", "/记一下 这是很久以前的话",
            ts=int(time.time()) - ms.INSTANT_MAX_AGE - 60)
_orig_on_recorded(m_old)
time.sleep(0.3)
check("B23 历史行重放不触发即时调用", not WORKED, str(WORKED))
WORKED.clear()
_orig_on_recorded(m_plain)
time.sleep(0.3)
check("B24 普通消息不触发即时调用", not WORKED, str(WORKED))
ms._instant_worker = _orig_worker

# 留档钩子每条消息触发两次（record_message + enrich_message），只能提炼一次
ms._INSTANT_INFLIGHT.clear()
SLOW = []
_orig_extract = ms.instant_extract


def slow_extract(mid):
    SLOW.append(int(mid))
    time.sleep(0.4)
    return {"calls": 0}


ms.instant_extract = slow_extract
m_dup = rec("小美", "wxid_m2person", "private", "in", "/记一下 我住在深圳南山")
_orig_on_recorded(m_dup)
_orig_on_recorded(m_dup)
time.sleep(1.0)
check("B25 同一条消息被钩子触发两次 → 只提炼一次", SLOW == [m_dup], str(SLOW))
check("B26 在途集合用完即清（失败也不留死 id）",
      m_dup not in ms._INSTANT_INFLIGHT, str(ms._INSTANT_INFLIGHT))
ms.instant_extract = _orig_extract

print("\n== C 纯规则维护（0 模型调用） ==", flush=True)
ms._llm_call = boom                      # 维护若调模型会直接炸
old_ts = now - (ms.FACT_FOLD_DAYS + 5) * 86400
con = store._connect()
cur = con.execute(
    "INSERT INTO memories (scope,kind,text,confidence,importance,use_count,pinned,status,"
    "created_ts,updated_ts,supersedes,expires_ts,source_ids,meta)"
    " VALUES (?, 'promise', '过期承诺', 0.9, 3, 0, 0, 'active', ?, ?, NULL, ?, '[1]', '{}')",
    (PK, now, now, now - 3600))
expired_id = int(cur.lastrowid)
cur = con.execute(
    "INSERT INTO memories (scope,kind,text,confidence,importance,use_count,pinned,status,"
    "created_ts,updated_ts,supersedes,expires_ts,source_ids,meta)"
    " VALUES (?, 'promise', '未过期承诺', 0.9, 3, 0, 0, 'active', ?, ?, NULL, ?, '[2]', '{}')",
    (PK, now, now, now + 86400))
live_id = int(cur.lastrowid)
cur = con.execute(
    "INSERT INTO memories (scope,kind,text,confidence,importance,use_count,pinned,status,"
    "created_ts,updated_ts,supersedes,expires_ts,source_ids,meta)"
    " VALUES (?, 'event', '九十天前零命中的事', 0.9, 3, 0, 0, 'active', ?, ?, NULL, NULL, '[3]', '{}')",
    (PK, old_ts, old_ts))
fold_id = int(cur.lastrowid)
cur = con.execute(
    "INSERT INTO memories (scope,kind,text,confidence,importance,use_count,last_used_ts,pinned,"
    "status,created_ts,updated_ts,supersedes,expires_ts,source_ids,meta)"
    " VALUES (?, 'event', '九十天前但被用过的事', 0.9, 3, 2, ?, 0, 'active', ?, ?, NULL, NULL, '[4]', '{}')",
    (PK, now - 86400, old_ts, old_ts))
used_id = int(cur.lastrowid)
cur = con.execute(
    "INSERT INTO memories (scope,kind,text,confidence,importance,use_count,pinned,status,"
    "created_ts,updated_ts,supersedes,expires_ts,source_ids,meta)"
    " VALUES (?, 'core', '九十天前的核心结论', 0.9, 5, 0, 0, 'active', ?, ?, NULL, NULL, '[5]', '{}')",
    (PK, old_ts, old_ts))
core_id = int(cur.lastrowid)
for mid in (expired_id, live_id, fold_id, used_id, core_id):
    t = con.execute("SELECT text FROM memories WHERE id=?", (mid,)).fetchone()["text"]
    con.execute("INSERT INTO memories_fts (mid, grams) VALUES (?,?)", (mid, ms.grams(t)))
con.commit()
con.close()

stats = ms.maintain()
check("C1 过期承诺归档", cq("SELECT status FROM memories WHERE id=?", (expired_id,))[0]["status"] == "archived")
check("C2 未过期承诺保持 active", cq("SELECT status FROM memories WHERE id=?", (live_id,))[0]["status"] == "active")
check("C3 90 天零命中折叠", cq("SELECT status FROM memories WHERE id=?", (fold_id,))[0]["status"] == "folded")
check("C4 被用过的老条不折叠", cq("SELECT status FROM memories WHERE id=?", (used_id,))[0]["status"] == "active")
check("C5 core 条永不折叠", cq("SELECT status FROM memories WHERE id=?", (core_id,))[0]["status"] == "active")
check("C6 维护不删行且 source_ids 保留",
      cq("SELECT source_ids FROM memories WHERE id=?", (fold_id,))[0]["source_ids"] == "[3]")
check("C7 维护 0 模型调用（_llm_call 会炸也没炸）", stats["archived"] >= 1 and stats["folded"] >= 1, str(stats))
check("C8 维护写 maintain 度量",
      cq("SELECT COUNT(*) c FROM memory_trace WHERE kind='maintain'")[0]["c"] >= 1)
got = ms.recall(PK, "过期承诺 九十天前零命中", budget=2000)
check("C9 归档/折叠条不再注入",
      all(int(d["id"]) not in (expired_id, fold_id) for d in got),
      f"{[(d['id'], d['text']) for d in got]}")
stats2 = ms.maintain()
check("C10 维护幂等（第二次无新增）", stats2["archived"] == 0 and stats2["folded"] == 0, str(stats2))
ms._llm_call = fake_llm

print("\n== D 旧通路停用闸门（源码结构，运行时另有线上实测） ==", flush=True)
BOT = (ROOT / "06-src" / "bot.py").read_text(encoding="utf-8")
check("D1 回复历史有 v3 分支且走 window_history",
      "if _v3:" in BOT and "_ms.window_history(" in BOT)
check("D2 记忆块有 v3 分支且走 memory_block", "_ms.memory_block(" in BOT)
check("D3 chat_contexts 写入被 v3 关掉",
      "if store_context and not _v3:" in BOT and "if not _v3:\n            load_chat_contexts()" in BOT)
check("D4 旧 core_memory JSON 合并在 v3 下跳过",
      re.search(r"if _v3_read_on\(\):\s*\n\s*return prompt_content", BOT) is not None)
check("D5 memory_temp 三个写入口在 v3 下全部跳过",
      all(re.search(r"def " + fn + r"[\s\S]{0,700}if _v3_read_on\(\):\s*\n\s*return", BOT)
          is not None
          for fn in ("log_user_message_to_memory", "log_ai_reply_to_memory",
                     "log_original_message_to_memory")),
      "user / ai_reply / original 三处")
check("D6 旧抽取线程在 v3 下不启动", "旧 memory_temp 抽取线程不启动" in BOT)
CFG = (ROOT / "06-src" / "config.py").read_text(encoding="utf-8")
check("D7 config.py 有 MEMORY_V3_READ 总开关", re.search(r"^MEMORY_V3_READ\s*=", CFG, re.M) is not None)
HOOK = (ROOT / "06-src" / "assistant_store.py").read_text(encoding="utf-8")
check("D8 留档钩子改调 on_recorded（即时通道入口）", "memory_service.on_recorded(" in HOOK)

ms._llm_call = _orig_llm
print("\n" + "=" * 60, flush=True)
bad = [n for n, ok in RESULTS if not ok]
print(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(bad)}，失败 {len(bad)}", flush=True)
for n in bad:
    print("  FAIL:", n, flush=True)
print(f"临时库目录：{TMP}", flush=True)
sys.exit(1 if bad else 0)