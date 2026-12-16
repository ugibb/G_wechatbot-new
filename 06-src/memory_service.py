"""记忆体系 v3 门面：规则筛选 + 会话态 + 按需召回。

设计依据：02-doc/02-design/20261215-002-记忆体系设计v3-离线批处理.md
当前阶段 M2：**已切读**——回复走 memories 召回 + messages 原文窗口，
旧 chat_contexts.json / memory_temp / core_memory JSON 通路停用（config.MEMORY_V3_READ 可一键回退）。
提炼分两路：每日批处理（兜底全量）+ 三类例外消息的即时小调用。

铁律：本模块由 assistant_store 的留档钩子调用，任何异常都不得影响收发消息主流程
（钩子侧已吞异常并只警告一次）。
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime

import assistant_store as store

# ---------------------------------------------------------------- 参数（设计文 §9）
WORKING_TURNS = 8          # 原文窗口轮数；一轮 = 一条 in + 其后连续的 out
TOPIC_IDLE_MIN = 30        # 空闲超过即视为新话题
TOPIC_SIM = 0.15           # 话题切换的字符 bigram Jaccard 阈值
RECALL_BUDGET = 400        # 事实注入 token 上限（保守按 1 字 ≈ 1 token 估）
PROFILE_BUDGET = 80
CONFIDENCE_MIN_INJECT = 0.5
DEDUP_SIM = 0.62           # 写前去重判据（M1 提炼阶段用）
RECENCY_HALF_DAYS = 30     # recency_decay 半衰期
SCREEN_TYPES = ("text", "quote", "voice")
MIN_SCREEN_CHARS = 4

_SWITCH_KEY = "memory_v3_observe"
_switch_cache: tuple[float, bool] = (0.0, True)

# 语音占位串：兼容层不做转写时写的就是这句，不能当事实原料
_VOICE_PLACEHOLDER = "不做语音转文字"
_VOICE_PREFIX = "[语音消息]:"

# 识图/表情描述前缀（bot.py:1945/1947）。实测有 3 行以 msg_type='text' 落库，
# 光靠类型白名单挡不住，必须按前缀再挡一道——AI 产物提炼成"用户事实"会自我污染。
_AI_DESC_PREFIXES = ("发送了图片：", "发送了表情包：")

# 槽位规则（免费筛选）。命中任一即入候选；显式 /记一下 无条件入。
_SLOT_PATTERNS = (
    r"(今天|明天|后天|昨天|前天|下周|本周|上周|下个月|这个月|周[一二三四五六日天]|礼拜[一二三四五六日天])",
    r"\d+\s*(号|月|点|日|年|块|元|万|千|百|个|次|天|周|小时|分钟|斤|公斤|米|公里)",
    r"(喜欢|讨厌|爱吃|不吃|不喝|想要|不想|习惯|偏好|最爱|受不了)",
    r"(我会|我一定|我保证|答应|承诺|回头给|明天给|稍后发|晚点发|记得发)",
    r"(在|去|到|从)\s*[\u4e00-\u9fa5]{2,}(市|省|区|县|路|街|店|医院|公司|机场|站)",
    r"(我|我们|咱|咱们)(?!们哈)",
)
_SLOT_RE = re.compile("|".join(_SLOT_PATTERNS))
_QUESTION_RE = re.compile(r"[？?]|吗[？?。]?$|呢[？?。]?$|什么|怎么|为什么|能不能|是不是|有没有")
_REFERENT_RE = re.compile(r"(上次|上回|之前|昨天说的|你说的|那个|这家|那家|上次那)")
_NOISE_RE = re.compile(r"^[哈呵嘿嗯哦噢啊呀嗨 okOK了的好吧收到明白了解知道行嗯嗯]+$")


def enabled() -> bool:
    """双写开关（settings 里可关，30 秒缓存）。关掉即完全回到旧行为。"""
    global _switch_cache
    now = time.time()
    if now - _switch_cache[0] < 30:
        return _switch_cache[1]
    try:
        val = store.get_setting(_SWITCH_KEY, True)
    except Exception:
        val = True
    if isinstance(val, str):
        val = val.strip().lower() not in ("false", "0", "off", "no")
    _switch_cache = (now, bool(val))
    return _switch_cache[1]


def set_enabled(on: bool) -> None:
    global _switch_cache
    store.set_setting(_SWITCH_KEY, bool(on))
    _switch_cache = (time.time(), bool(on))


# ---------------------------------------------------------------- 文本工具
def grams(text: str) -> str:
    """字符 bigram 预切分。FTS5 默认分词器对中文零命中，必须这样存（设计文 §14.3）。"""
    s = re.sub(r"\s+", "", str(text or ""))
    if len(s) < 2:
        return s
    return " ".join(s[i:i + 2] for i in range(len(s) - 1))


def _bigram_set(text: str) -> set[str]:
    s = re.sub(r"\s+", "", str(text or ""))
    return {s[i:i + 2] for i in range(len(s) - 1)}


def jaccard(a: str, b: str) -> float:
    sa, sb = _bigram_set(a), _bigram_set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def token_estimate(text: str) -> int:
    """保守估算：中文按 1 字 ≈ 1 token。宁可高估，避免注入超预算。"""
    return len(str(text or ""))


MATCH_MAX_TERMS = 64


def _match_expr(query: str) -> str:
    """查询侧必须用 OR 连接 bigram。

    grams() 是给写入侧用的：整串切分会产生跨词边界的 bigram（「护照 权益」→「照权」），
    FTS5 默认 AND 语义下这些不存在的词会让整条查询零命中。
    query 是「用户原文 + 话题锚点」拼接，边界更多，必须 OR。
    """
    s = re.sub(r"\s+", "", str(query or ""))
    terms = sorted({s[i:i + 2] for i in range(len(s) - 1)})[:MATCH_MAX_TERMS]
    return " OR ".join('"%s"' % t.replace('"', '""') for t in terms)


# ---------------------------------------------------------------- 会话定位
def chat_key_of(chat_name: str, chat_type: str, chat_wxid: str) -> str:
    """三级推导（设计文 §2）。wxid 为空时降级并留痕，不猜、不静默合并。"""
    wxid = str(chat_wxid or "").strip()
    if wxid.endswith("@chatroom"):
        return f"group:{wxid}"
    if wxid:
        return f"private:{wxid}"
    return f"name:{chat_type or 'private'}:{chat_name}"


def resolve_chat_wxid(chat_name: str, chat_type: str) -> str:
    """历史行与只有 chat_name 的写入点：靠 contacts 补 wxid，补不到就留空。"""
    try:
        c = store.get_contact(chat_name) or {}
    except Exception:
        return ""
    wxid = str(c.get("wxid") or "").strip()
    if not wxid:
        return ""
    # 同名群/私冲突：wxid 是 chatroom 但本行是 private，不能硬套
    if wxid.endswith("@chatroom") and chat_type != "group":
        return ""
    if not wxid.endswith("@chatroom") and chat_type == "group":
        return ""
    return wxid


def _message_query(row: dict) -> tuple[str, tuple]:
    """会话内取消息的 WHERE：有 chat_wxid 用它（改昵称不断档），否则退回名字+类型。

    排除微信回显的拆句行：同一段话已由 record_outgoing 的合并全文留档，
    两者内容不等故 has_recent_message 挡不住，放进窗口会重复占预算。
    """
    keep = " COALESCE(json_extract(meta,'$.echo_split'),0)=0"
    wxid = str(row.get("chat_wxid") or "").strip()
    if wxid:
        return "chat_wxid=? AND" + keep, (wxid,)
    return "chat_name=? AND chat_type=? AND" + keep, (row["chat_name"], row.get("chat_type") or "private")


# ---------------------------------------------------------------- 筛选（免费）
def screen_text(content: str, msg_type: str) -> str:
    """返回用于筛选的正文；不合格返回空串。语音须是真转写，占位串排除。"""
    text = str(content or "").strip()
    if msg_type == "voice":
        if text.startswith(_VOICE_PREFIX):
            text = text[len(_VOICE_PREFIX):].strip()
        if not text or _VOICE_PLACEHOLDER in text:
            return ""
    return text


def is_candidate(row: dict) -> bool:
    """入候选口径（设计文 §3）：只 in、未撤回、限定类型、含槽位或显式指令。

    图片/表情的模型描述不入——那是 AI 产物，再提炼成"用户事实"会自我污染。
    """
    if row.get("direction") != "in" or int(row.get("recalled") or 0):
        return False
    if str(row.get("msg_type") or "") not in SCREEN_TYPES:
        return False
    try:
        meta = json.loads(row.get("meta") or "{}") if row.get("meta") else {}
    except (TypeError, ValueError):
        meta = {}
    if meta.get("legacy_seed"):
        return False
    text = screen_text(row.get("content"), str(row.get("msg_type") or ""))
    if not text or text.startswith(_AI_DESC_PREFIXES):
        return False
    if "/记一下" in text:
        return True
    if len(text) < MIN_SCREEN_CHARS or _NOISE_RE.match(text):
        return False
    return bool(_SLOT_RE.search(text))


# ---------------------------------------------------------------- 会话态（T1）
def _is_question(text: str) -> bool:
    return bool(_QUESTION_RE.search(text))


def _turn_window(con, row: dict, turns: int = WORKING_TURNS) -> list[dict]:
    """最近 turns 轮原文。一轮 = 一条 in + 其后连续的 out（拆句连发算同一轮）。"""
    where, args = _message_query(row)
    rows = con.execute(
        f"SELECT id, ts, direction, content, msg_type FROM messages WHERE {where}"
        " ORDER BY id DESC LIMIT ?", (*args, turns * 6),
    ).fetchall()
    rows = [dict(r) for r in reversed(rows)]
    picked: list[dict] = []
    seen_in = 0
    for r in reversed(rows):
        if r["direction"] == "in":
            if seen_in >= turns:
                break
            seen_in += 1
        picked.append(r)
    picked.reverse()
    return picked


def _update_session(con, row: dict, key: str) -> None:
    now = int(time.time())
    ts = int(row.get("ts") or now)
    prev = con.execute("SELECT * FROM sessions WHERE chat_key=?", (key,)).fetchone()
    prev = dict(prev) if prev else {}
    try:
        anchors = json.loads(prev.get("anchors") or "{}")
    except (TypeError, ValueError):
        anchors = {}

    text = screen_text(row.get("content"), str(row.get("msg_type") or ""))
    topic_key = prev.get("topic_key") or f"t{ts}"
    # 话题以 in 为锚，out 跟随同一轮：bot 拆句连发不得改写话题（设计文 §4「轮」的定义）
    if row.get("direction") == "in" and text:
        idle_min = (ts - int(prev.get("last_ts") or 0)) / 60.0 if prev.get("last_ts") else 1e9
        topic_text = str(anchors.get("topic_text") or "")
        if (not topic_text) or idle_min > TOPIC_IDLE_MIN or jaccard(text, topic_text) < TOPIC_SIM:
            anchors["topic_text"] = text[:120]
            anchors["topic_since"] = ts
            topic_key = f"t{ts}"

    # 未决追问：in 里的问句挂起，out（机器人已答）清掉
    if row.get("direction") == "in" and text and _is_question(text):
        anchors["pending_question"] = {"id": int(row["id"]), "ts": ts, "text": text[:120]}
    elif row.get("direction") == "out":
        anchors.pop("pending_question", None)

    # 指代锚点：留下可点回原文的 id，最多 3 条
    if row.get("direction") == "in" and text and _REFERENT_RE.search(text):
        refs = [r for r in (anchors.get("referents") or []) if r.get("id") != int(row["id"])]
        refs.append({"id": int(row["id"]), "ts": ts, "text": text[:80]})
        anchors["referents"] = refs[-3:]

    window = _turn_window(con, row)
    con.execute(
        "INSERT INTO sessions (chat_key, topic_key, anchors, window_from_id, last_ts)"
        " VALUES (?,?,?,?,?)"
        " ON CONFLICT(chat_key) DO UPDATE SET topic_key=excluded.topic_key,"
        " anchors=excluded.anchors, window_from_id=excluded.window_from_id,"
        " last_ts=excluded.last_ts",
        (key, topic_key, json.dumps(anchors, ensure_ascii=False),
         int(window[0]["id"]) if window else int(row["id"]), ts),
    )


def observe(message_id: int) -> None:
    """留档钩子入口：打筛选水位 + 更新会话态。**零模型调用。**"""
    if not enabled():
        return
    con = store._connect()
    try:
        r = con.execute("SELECT * FROM messages WHERE id=?", (int(message_id),)).fetchone()
        if r is None:
            return
        row = dict(r)
        if not str(row.get("chat_wxid") or "").strip():
            wxid = resolve_chat_wxid(row["chat_name"], row.get("chat_type") or "private")
            if wxid:
                con.execute("UPDATE messages SET chat_wxid=? WHERE id=?", (wxid, int(message_id)))
                row["chat_wxid"] = wxid
        key = chat_key_of(row["chat_name"], row.get("chat_type") or "private",
                          row.get("chat_wxid") or "")
        if key.startswith("name:"):
            trace(key, "key_fallback", reason="chat_wxid 缺失，降级为名字键", con=con)
        if is_candidate(row):
            con.execute("UPDATE messages SET screened_at=? WHERE id=? AND screened_at=0",
                        (int(time.time()), int(message_id)))
        else:
            # 撤回/补写后不再合格的行要收回水位，否则次日批处理会把撤回内容当事实原料
            con.execute("UPDATE messages SET screened_at=0 WHERE id=? AND screened_at<>0",
                        (int(message_id),))
        _update_session(con, row, key)
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------- 度量
def trace(chat_key: str, kind: str, *, reply_id: int | None = None,
          memory_ids: list[int] | None = None, tokens_in: int = 0, tokens_out: int = 0,
          hit: int = 0, attempt: int = 0, reason: str = "", con=None) -> None:
    """度量落库。调用方已有写事务时必须传 con——另开连接写会撞 WAL 单写者锁。"""
    sql = ("INSERT INTO memory_trace (ts, chat_key, kind, reply_id, memory_ids,"
           " tokens_in, tokens_out, hit, attempt, reason) VALUES (?,?,?,?,?,?,?,?,?,?)")
    args = (int(time.time()), chat_key, kind, reply_id,
            json.dumps(memory_ids or [], ensure_ascii=False),
            int(tokens_in), int(tokens_out), int(hit), int(attempt), reason)
    if con is not None:
        con.execute(sql, args)
        return
    own = store._connect()
    try:
        own.execute(sql, args)
        own.commit()
    finally:
        own.close()


# ---------------------------------------------------------------- 按需召回
def recall(chat_key: str, query: str, budget: int = RECALL_BUDGET,
           reply_id: int | None = None) -> list[dict]:
    """检索每次都跑，"按需"指注入内容按需（设计文 §4.1）。零模型成本。

    四道过滤 → 排序 → 预算截断（不硬凑）→ 命中写回 use_count / trace。
    `pinned=1` 可越过置信度/版本/过期三道，但**绝不越过 scope 白名单**（契约 C4）。
    """
    query = str(query or "").strip()
    if not chat_key or not query:
        return []
    con = store._connect()
    try:
        if len(re.sub(r"\s+", "", query)) >= 2:
            hits = con.execute(
                "SELECT mid, bm25(memories_fts) AS rel FROM memories_fts"
                " WHERE grams MATCH ? ORDER BY rel LIMIT 40", (_match_expr(query),),
            ).fetchall()
            pairs = [(int(h["mid"]), -float(h["rel"])) for h in hits]
        else:
            # 单字切不出 bigram，FTS 必然零命中，降级 LIKE（设计文 §2）
            hits = con.execute(
                "SELECT id FROM memories WHERE text LIKE ? LIMIT 20", (f"%{query}%",),
            ).fetchall()
            pairs = [(int(h["id"]), 1.0) for h in hits]
        if not pairs:
            trace(chat_key, "recall", reply_id=reply_id, hit=0, reason="no_match")
            return []
        rel_by_id = dict(pairs)
        marks = ",".join("?" * len(pairs))
        rows = con.execute(
            f"SELECT * FROM memories WHERE id IN ({marks})", tuple(rel_by_id),
        ).fetchall()
        now = int(time.time())
        superseded = {int(r["supersedes"]) for r in con.execute(
            "SELECT supersedes FROM memories WHERE supersedes IS NOT NULL")}
        picked: list[tuple[float, dict]] = []
        for r in rows:
            d = dict(r)
            mid = int(d["id"])
            if d["scope"] != chat_key:
                continue                      # C4：scope 是硬约束，pinned 也不能越
            if d["kind"] == "profile":
                continue                      # 画像走常驻块，事实块里再带一遍纯属重复占预算
            pinned = int(d.get("pinned") or 0) == 1
            if not pinned:
                if d.get("status") != "active":
                    continue
                if float(d.get("confidence") or 0) < CONFIDENCE_MIN_INJECT:
                    continue
                if mid in superseded:
                    continue
                exp = d.get("expires_ts")
                if exp and int(exp) <= now:
                    continue
            age_days = max(0.0, (now - int(d.get("updated_ts") or now)) / 86400.0)
            decay = 0.5 ** (age_days / RECENCY_HALF_DAYS)
            score = (rel_by_id.get(mid, 1.0) * float(d.get("importance") or 3.0)
                     * decay * (1 + int(d.get("use_count") or 0)))
            picked.append((score, d))
        picked.sort(key=lambda x: x[0], reverse=True)

        out: list[dict] = []
        used = 0
        for _, d in picked:
            cost = token_estimate(d["text"])
            if used + cost > budget:
                break                          # 不硬凑
            used += cost
            out.append(d)
        if out:
            ids = [int(d["id"]) for d in out]
            marks = ",".join("?" * len(ids))
            con.execute(
                f"UPDATE memories SET use_count=use_count+1, last_used_ts=? WHERE id IN ({marks})",
                (now, *ids),
            )
            con.commit()
        trace(chat_key, "recall", reply_id=reply_id,
              memory_ids=[int(d["id"]) for d in out], tokens_out=used,
              hit=1 if out else 0, reason="" if out else "filtered_out")
        return out
    finally:
        con.close()


def profile_text(chat_key: str, budget: int = PROFILE_BUDGET) -> str:
    """画像常驻：取该 scope 的 kind='profile'，超预算截断。M0 尚无画像，返回空串。"""
    con = store._connect()
    try:
        rows = con.execute(
            "SELECT text FROM memories WHERE scope=? AND kind='profile' AND status='active'"
            " ORDER BY pinned DESC, updated_ts DESC LIMIT 3", (chat_key,),
        ).fetchall()
    finally:
        con.close()
    parts: list[str] = []
    used = 0
    for r in rows:
        t = str(r["text"] or "").strip()
        if not t or used + token_estimate(t) > budget:
            continue
        parts.append(t)
        used += token_estimate(t)
    return "\n".join(parts)


# ---------------------------------------------------------------- M1 提炼批处理
BATCH_HOUR = 3             # 凌晨；DeepSeek 空闲时段半价，且落在免打扰窗口内（只写库不发消息）
BATCH_MAX_INPUT = 2000     # 单次调用输入上限，超出按 chat 边界切
BATCH_RETRY_MAX = 3        # 当日追加尝试上限（首跑算第 1 次，不计入）
BATCH_RETRY_MIN = 60
FACT_KINDS = ("pref", "event", "promise", "core")
FACT_MAX_CHARS = 60        # 单条事实上限：太长会一条吃满注入预算
_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_STATE_KEY = "memory_batch_state"
_BATCH_SWITCH = "memory_v3_batch"


def _cfg_value(key: str, default=None):
    """现读 config.py。WebUI 保存会覆盖该文件，`import config` 拿到的是过期值。"""
    import ast

    path = store.DB_PATH.parent.parent / "config.py"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return default
    m = re.search(rf"^{re.escape(key)}\s*=\s*(.+)$", text, re.M)
    if not m:
        return default
    try:
        return ast.literal_eval(m.group(1).strip())
    except (ValueError, SyntaxError):
        return m.group(1).strip().strip("'\"")


def batch_enabled() -> bool:
    try:
        val = store.get_setting(_BATCH_SWITCH, True)
    except Exception:
        return True
    if isinstance(val, str):
        val = val.strip().lower() not in ("false", "0", "off", "no")
    return bool(val)


def batch_state() -> dict:
    try:
        raw = store.get_setting(_STATE_KEY, {})
    except Exception:
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            raw = {}
    return raw if isinstance(raw, dict) else {}


def _save_state(st: dict) -> None:
    store.set_setting(_STATE_KEY, json.dumps(st, ensure_ascii=False))


def _pending(con) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT * FROM messages WHERE screened_at>0 AND extracted_at=0 ORDER BY id")]


def _segments(con, rows: list[dict], with_context: bool) -> list[dict]:
    """按 chat_key 分段，超 BATCH_MAX_INPUT 按 chat 边界切，不截断单个 chat 的候选。

    每段保留 per-chat 分块：合并调用时若把各会话消息平铺，模型无法分辨归属，
    会把 A 群的事记到 B 群名下（实测发生过）。
    """
    by_key: dict[str, list[dict]] = {}
    for r in rows:
        key = chat_key_of(r["chat_name"], r.get("chat_type") or "private",
                          r.get("chat_wxid") or "")
        by_key.setdefault(key, []).append(r)

    segments: list[dict] = []
    cur: dict = {"keys": [], "ids": [], "cost": 0, "blocks": []}
    for key, cand in by_key.items():
        lines, ids = [], []
        for r in cand:
            picked = _with_context(con, r) if with_context else [r]
            for p in picked:
                if p["id"] in ids:
                    continue
                ids.append(p["id"])
                lines.append(_line(p))
        cost = sum(token_estimate(x) for x in lines)
        if cur["blocks"] and cur["cost"] + cost > BATCH_MAX_INPUT:
            segments.append(cur)
            cur = {"keys": [], "ids": [], "cost": 0, "blocks": []}
        cur["keys"].append(key)
        cur["ids"].extend(ids)
        cur["cost"] += cost
        cur["blocks"].append({"key": key, "lines": lines, "ids": ids})
    if cur["blocks"]:
        segments.append(cur)
    return segments


def _with_context(con, row: dict) -> list[dict]:
    """候选前后各 1 条同 chat 消息；out 只作上下文，不当事实原料。"""
    where, args = _message_query(row)
    prev = con.execute(f"SELECT * FROM messages WHERE {where} AND id<? ORDER BY id DESC LIMIT 1",
                       (*args, row["id"])).fetchone()
    nxt = con.execute(f"SELECT * FROM messages WHERE {where} AND id>? ORDER BY id LIMIT 1",
                      (*args, row["id"])).fetchone()
    return [dict(x) for x in (prev, row, nxt) if x is not None]


def _line(row: dict) -> str:
    if row.get("direction") == "in":
        who = "用户"
        if row.get("chat_type") == "group" and str(row.get("sender") or "").strip():
            who = f"用户「{row['sender']}」"
    else:
        who = "我"
    stamp = time.strftime("%m-%d %H:%M", time.localtime(int(row.get("ts") or 0)))
    text = screen_text(row.get("content"), str(row.get("msg_type") or "")) or str(row.get("content") or "")
    return f"[{row['id']}] {stamp} {who}：{text}"


_PROMPT = """你在为一个微信聊天机器人整理长期记忆。下面是若干会话的候选消息原文。
每行格式：[消息id] 月-日 时:分 说话人：内容。「我」是机器人自己，只作上下文，不要从「我」的话里提取用户事实。

请只输出 JSON，不要解释、不要代码块围栏：
{"facts":[{"chat_key":"会话键","kind":"pref|event|promise|core","text":"不超过60字的事实","importance":1到5,"due":"YYYY-MM-DD，仅 promise 且能定出截止日时填","source_ids":[消息id]}],
 "chats":[{"chat_key":"会话键","rolling_summary":"不超过80字的会话进展摘要","profile":"不超过60字的用户画像"}]}

规则：
1. chat_key 必须原样取自下面给出的会话键，不得自造。
2. text 写成可长期复用的结论，相对时间一律换算成绝对日期（年份按今天推算，不要凭空写成往年）。
3. 语音转写可能有错字或繁体，归一化成简体并纠正明显错字；不要把你自己的推测写成事实。
4. 只记有长期价值的内容：偏好、习惯、承诺、约定、重要事件、决定。闲聊寒暄不记。
5. source_ids 只能取本会话里出现过的消息id。
6. **逐条过一遍所有候选**，每条有长期价值的信息都要产出一条 fact；不要只写进摘要就算完。
   摘要与画像不能替代 facts。每个会话都要各自产出。
7. 确实没有值得记的才返回空数组，不要硬凑，也不要漏。
8. 群聊里带「用户「昵称」」的是不同说话人，事实要写清是谁（如「小明要买30号的车票」），不要把几个人的事混成一个人。
9. kind 只能是 pref / event / promise / core 四选一；画像只写在 chats[].profile 里，不要放进 facts。

会话与消息：
"""


def _llm_call(prompt: str, *, max_tokens: int = 1200, timeout: int = 180) -> tuple[str, int, int]:
    """返回 (文本, 输入tokens, 输出tokens)。懒导入，observe 路径不背这些依赖。"""
    import openai

    key = str(_cfg_value("DEEPSEEK_API_KEY", "") or "")
    if not key:
        raise RuntimeError("DEEPSEEK_API_KEY 为空")
    client = openai.OpenAI(api_key=key, base_url=_cfg_value("DEEPSEEK_BASE_URL") or None)
    resp = client.chat.completions.create(
        model=str(_cfg_value("MODEL", "deepseek-chat") or "deepseek-chat"),
        messages=[{"role": "user", "content": prompt}],
        temperature=0.2, max_tokens=max_tokens, timeout=timeout,
    )
    text = resp.choices[0].message.content or ""
    usage = getattr(resp, "usage", None)
    return text, int(getattr(usage, "prompt_tokens", 0) or 0), int(
        getattr(usage, "completion_tokens", 0) or 0)


def _parse_payload(text: str) -> dict:
    """模型可能返回多段 JSON（NDJSON）或 JSON 后带解释文字，逐段解码后合并。"""
    text = str(text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {}
    except ValueError:
        pass
    dec = json.JSONDecoder()
    merged: dict = {"facts": [], "chats": []}
    idx = 0
    found = False
    while True:
        start = text.find("{", idx)
        if start < 0:
            break
        try:
            obj, end = dec.raw_decode(text, start)
        except ValueError:
            idx = start + 1
            continue
        found = True
        idx = end
        if isinstance(obj, dict):
            merged["facts"].extend(obj.get("facts") or [])
            merged["chats"].extend(obj.get("chats") or [])
    if not found:
        raise ValueError("模型输出里没有可解析的 JSON")
    return merged


def extract_batch(segment: dict) -> tuple[dict, int, int]:
    """一次调用产出 facts + 摘要 + 画像。换模型/提示词只动这里（设计文 §7 切点）。"""
    con = store._connect()
    try:
        blocks = []
        for blk in segment["blocks"]:
            key = blk["key"]
            head = f"### 会话键 {key}"
            prof = profile_text(key)
            sess = con.execute("SELECT rolling_summary FROM sessions WHERE chat_key=?",
                               (key,)).fetchone()
            if prof:
                head += f"\n现有画像：{prof}"
            if sess and sess["rolling_summary"]:
                head += f"\n上次摘要：{sess['rolling_summary']}"
            head += "\n本会话消息（事实只能记到上面这个会话键下）：\n" + "\n".join(blk["lines"])
            blocks.append(head)
    finally:
        con.close()
    body = "\n\n".join(blocks)
    today = datetime.now().strftime("%Y-%m-%d")
    head = f"今天是 {today}（{_WEEKDAYS[datetime.now().weekday()]}）。\n\n"
    text, tin, tout = _llm_call(head + _PROMPT + body)
    try:
        return _parse_payload(text), tin, tout
    except ValueError:
        log = store.DB_PATH.parent.parent.parent / "05-log" / "logs" / "memory_batch_raw.log"
        try:
            log.parent.mkdir(parents=True, exist_ok=True)
            with log.open("a", encoding="utf-8") as f:
                f.write(f"\n=== {datetime.now()} 解析失败 ===\n{text}\n")
        except OSError:
            pass
        raise


def _due_ts(fact: dict) -> int | None:
    """承诺类的到期日 → 当日 23:59:59。只认 promise：给事件设过期会把有用历史提前扔掉。"""
    if str(fact.get("kind") or "") != "promise":
        return None
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", str(fact.get("due") or "").strip())
    if not m:
        return None
    try:
        return int(datetime(int(m[1]), int(m[2]), int(m[3]), 23, 59, 59).timestamp())
    except ValueError:
        return None


def _insert_fact(con, scope: str, kind: str, text: str, imp: float,
                 src: list[int], due: int | None, now: int,
                 supersedes: int | None = None) -> int:
    cur = con.execute(
        "INSERT INTO memories (scope,kind,text,confidence,importance,use_count,pinned,"
        "status,created_ts,updated_ts,supersedes,expires_ts,source_ids,meta)"
        " VALUES (?,?,?,?,?,0,0,'active',?,?,?,?,?,'{}')",
        (scope, kind, text, 0.9, imp, now, now, supersedes, due, json.dumps(src)))
    mid = int(cur.lastrowid)
    con.execute("INSERT INTO memories_fts (mid, grams) VALUES (?,?)", (mid, grams(text)))
    return mid


def _chain_head(con, mid: int) -> int:
    """顺着 supersedes 找链上当前活跃的那条。被取代的行永不注入，UPDATE 它等于白写。"""
    seen = {mid}
    for _ in range(20):
        nxt = con.execute(
            "SELECT id FROM memories WHERE supersedes=? AND status='active'"
            " ORDER BY id DESC LIMIT 1", (mid,)).fetchone()
        if nxt is None or int(nxt["id"]) in seen:
            break
        mid = int(nxt["id"])
        seen.add(mid)
    return mid


def _upsert_fact(con, fact: dict, now: int) -> tuple[str, int]:
    """写前去重（设计文 §4.1 末）：FTS 取候选 → bigram Jaccard ≥ DEDUP_SIM 且同 scope → UPDATE。

    命中的老条若已被取代，改为登记新条取代链上活跃的那条（设计文 §18.7 方案 A）：
    「喜欢 → 纠正成不喜欢 → 再确认喜欢」时，UPDATE 死条会让最新表态永远注入不进去。
    """
    text = str(fact.get("text") or "").strip()[:FACT_MAX_CHARS * 2]
    scope = str(fact.get("chat_key") or "")
    hits = con.execute(
        "SELECT m.* FROM memories_fts f JOIN memories m ON m.id=f.mid"
        " WHERE f.grams MATCH ? AND m.scope=? AND m.status='active'"
        " ORDER BY bm25(memories_fts) LIMIT 5", (_match_expr(text), scope)).fetchall()
    best, best_sim = None, 0.0
    for h in hits:
        sim = jaccard(text, h["text"])
        if sim >= DEDUP_SIM and sim > best_sim:
            best, best_sim = dict(h), sim
    src = [int(x) for x in (fact.get("source_ids") or []) if str(x).isdigit()]
    imp = max(1.0, min(5.0, float(fact.get("importance") or 3)))
    kind = str(fact.get("kind") or "event")
    if kind not in FACT_KINDS:
        kind = "event"
    due = _due_ts(fact)
    if best:
        head = _chain_head(con, int(best["id"]))
        if head != int(best["id"]):
            merged = sorted(set(src) | set(json.loads(best["source_ids"] or "[]")))
            mid = _insert_fact(con, scope, kind, text, imp, merged, due, now, supersedes=head)
            con.execute("UPDATE memories SET confidence=?, updated_ts=? WHERE id=?",
                        (CORRECTED_CONFIDENCE, now, head))
            return "supersede", mid
        old_src = json.loads(best["source_ids"] or "[]")
        merged = sorted(set(old_src) | set(src))
        keep = text if len(text) > len(best["text"]) else best["text"]
        con.execute(
            "UPDATE memories SET text=?, importance=?, confidence=?, updated_ts=?,"
            " source_ids=?, kind=?, expires_ts=COALESCE(?, expires_ts) WHERE id=?",
            (keep, max(imp, float(best["importance"] or 3)), 0.9, now,
             json.dumps(merged), kind, due, best["id"]))
        con.execute("UPDATE memories_fts SET grams=? WHERE mid=?", (grams(keep), best["id"]))
        return "update", int(best["id"])
    return "insert", _insert_fact(con, scope, kind, text, imp, src, due, now)


def _write_profile(con, scope: str, text: str, now: int) -> None:
    text = str(text or "").strip()
    if not text:
        return
    old = con.execute("SELECT id, source_ids FROM memories WHERE scope=? AND kind='profile'"
                      " AND status='active' ORDER BY updated_ts DESC LIMIT 1", (scope,)).fetchone()
    if old:
        con.execute("UPDATE memories SET text=?, updated_ts=? WHERE id=?", (text, now, old["id"]))
        con.execute("UPDATE memories_fts SET grams=? WHERE mid=?", (grams(text), old["id"]))
        return
    cur = con.execute(
        "INSERT INTO memories (scope,kind,text,confidence,importance,use_count,pinned,"
        "status,created_ts,updated_ts,supersedes,expires_ts,source_ids,meta)"
        " VALUES (?, 'profile', ?, 0.9, 4.0, 0, 1, 'active', ?, ?, NULL, NULL, '[]', '{}')",
        (scope, text, now, now))
    con.execute("INSERT INTO memories_fts (mid, grams) VALUES (?,?)",
                (int(cur.lastrowid), grams(text)))


def batch(*, backfill: bool = False, attempt: int = 1, force: bool = False) -> dict:
    """每日提炼主通道。backfill=True 为历史回填，按 §6 不额外带上下文。

    空转守卫：无候选直接 0 调用。进度只落库（水位 + settings），重启按水位续跑。
    force=True 是用户手动催结账（/总结 与页面按钮），不受「定时结账」开关限制。
    """
    stats = {"calls": 0, "insert": 0, "update": 0, "supersede": 0, "dropped": 0,
             "tokens_in": 0, "tokens_out": 0, "candidates": 0, "reason": ""}
    if not enabled() or (not batch_enabled() and not force):
        stats["reason"] = "disabled"
        return stats
    con = store._connect()
    try:
        rows = _pending(con)
    finally:
        con.close()
    stats["candidates"] = len(rows)
    if not rows:
        trace("", "skip", attempt=attempt, reason="no_candidate")
        stats["reason"] = "no_candidate"
        return stats

    con = store._connect()
    try:
        segments = _segments(con, rows, with_context=not backfill)
    finally:
        con.close()
    now = int(time.time())
    for seg in segments:
        allowed = set(seg["keys"])
        ids_by_key = {b["key"]: set(b["ids"]) for b in seg["blocks"]}
        try:
            payload, tin, tout = extract_batch(seg)
        except Exception as e:
            trace(",".join(seg["keys"]), "batch_failed", tokens_in=seg["cost"],
                  attempt=attempt, reason=str(e)[:200])
            stats["reason"] = str(e)[:200]
            return stats
        stats["calls"] += 1
        stats["tokens_in"] += tin
        stats["tokens_out"] += tout
        con = store._connect()
        try:
            kept = []
            for f in payload.get("facts") or []:
                key = str(f.get("chat_key") or "")
                if key not in allowed:
                    stats["dropped"] += 1
                    trace(key, "batch", attempt=attempt, reason="scope_mismatch", con=con)
                    continue
                if not str(f.get("text") or "").strip():
                    continue
                # 第二道闸：溯源 id 必须落在该会话自己的消息里，挡住跨会话张冠李戴
                src = {int(x) for x in (f.get("source_ids") or []) if str(x).isdigit()}
                if src and not src <= ids_by_key[key]:
                    stats["dropped"] += 1
                    trace(key, "batch", attempt=attempt, reason="source_mismatch", con=con)
                    continue
                action, mid = _upsert_fact(con, f, now)
                stats[action] += 1
                kept.append(mid)
            for c in payload.get("chats") or []:
                key = str(c.get("chat_key") or "")
                if key not in allowed:
                    stats["dropped"] += 1
                    continue
                _write_profile(con, key, c.get("profile"), now)
                if str(c.get("rolling_summary") or "").strip():
                    con.execute("UPDATE sessions SET rolling_summary=?, last_summary_ts=?"
                                " WHERE chat_key=?", (str(c["rolling_summary"]).strip(), now, key))
                    con.execute("UPDATE sessions SET last_profile_ts=? WHERE chat_key=?", (now, key))
            marks = ",".join("?" * len(seg["ids"]))
            con.execute(f"UPDATE messages SET extracted_at=? WHERE id IN ({marks})",
                        (now, *seg["ids"]))
            con.commit()
            trace(",".join(seg["keys"]), "batch", memory_ids=kept,
                  tokens_in=tin, tokens_out=tout, hit=1 if kept else 0, attempt=attempt, con=con)
            con.commit()
        finally:
            con.close()
    return stats


def memory_batch_loop() -> None:
    """每日 BATCH_HOUR 跑一次；当日失败每 BATCH_RETRY_MIN 追加尝试，最多 BATCH_RETRY_MAX 次。

    用尽后顺延次日：水位未回填，积压次日自然带上。全程后台自动，不发消息、不露按钮。
    """
    import logging

    log = logging.getLogger(__name__)
    while True:
        try:
            today = time.strftime("%Y-%m-%d")
            st = batch_state()
            if st.get("last_success_date") == today or st.get("deferred_date") == today:
                time.sleep(300)
                continue
            if datetime.now().hour < int(_cfg_value("BATCH_HOUR", BATCH_HOUR) or BATCH_HOUR):
                time.sleep(60)
                continue
            if st.get("date") != today:
                st = {"date": today, "attempts_today": 0, "last_attempt_ts": 0}
            if st.get("last_maintain_date") != today:
                # 维护是纯规则，哪怕当天没有任何新消息也照常执行（§4.2）
                mst = maintain()
                st["last_maintain_date"] = today
                _save_state(st)
                if mst["archived"] or mst["folded"]:
                    log.info("记忆维护：%s", mst)
            attempts = int(st.get("attempts_today") or 0)
            if attempts > BATCH_RETRY_MAX:
                st["deferred_date"] = today
                _save_state(st)
                trace("", "batch_deferred", attempt=attempts,
                      reason=str(st.get("last_error") or "")[:200])
                log.warning("记忆批处理当日重试用尽，顺延次日")
                continue
            wait = int(st.get("last_attempt_ts") or 0) + BATCH_RETRY_MIN * 60
            if attempts and time.time() < wait:
                time.sleep(60)
                continue
            n = attempts + 1
            st["attempts_today"] = n
            st["last_attempt_ts"] = int(time.time())
            _save_state(st)
            stats = batch(attempt=n)
            st = batch_state()
            if stats["reason"] and stats["reason"] not in ("no_candidate", "disabled"):
                st["last_error"] = stats["reason"]
                _save_state(st)
            elif stats["calls"]:
                st["last_success_date"] = today
                st["last_error"] = ""
                _save_state(st)
                log.info("记忆批处理完成：%s", stats)
            else:
                st["last_success_date"] = today
                _save_state(st)
        except Exception as e:
            log.warning("记忆批处理调度异常：%s", e)
        time.sleep(60)


# ---------------------------------------------------------------- M2 切读（回复路径）
WORKING_BUDGET = 350       # 原文窗口注入上限
MIN_WINDOW_SNIPPET = 20    # 剩余预算低于此就不塞半句残渣
WINDOW_ROW_SHARE = 0.4     # 单条最多占窗口预算的比例：一条早报不该挤掉整段对话历史
FACT_FOLD_DAYS = 90        # 零命中折叠天数
INSTANT_MAX_INPUT = 300
INSTANT_MAX_OUTPUT = 120
INSTANT_MAX_AGE = 600      # 只对新鲜消息走即时通道；历史重放不得触发模型调用
CORRECTED_CONFIDENCE = 0.2  # 被纠正的旧条降到注入阈值以下，保留可追

_READ_CFG = "MEMORY_V3_READ"
_INSTANT_SWITCH = "memory_v3_instant"
_read_cache: tuple[float, bool] = (0.0, True)
_INSTANT_LOCK = threading.Lock()
_INSTANT_INFLIGHT: set[int] = set()


def read_configured() -> bool:
    """config.py 里 MEMORY_V3_READ 的原始值（不受「记录聊天」开关影响）。"""
    val = _cfg_value(_READ_CFG, True)
    if isinstance(val, str):
        val = val.strip().lower() not in ("false", "0", "off", "no")
    return bool(val)


def read_enabled() -> bool:
    """切读开关 = config.py 的 MEMORY_V3_READ（30 秒缓存）。关掉即整套回旧回复路径。"""
    global _read_cache
    now = time.time()
    if now - _read_cache[0] < 30:
        return _read_cache[1]
    _read_cache = (now, read_configured() and enabled())
    return _read_cache[1]


def instant_enabled() -> bool:
    try:
        val = store.get_setting(_INSTANT_SWITCH, True)
    except Exception:
        return True
    if isinstance(val, str):
        val = val.strip().lower() not in ("false", "0", "off", "no")
    return bool(val)


def set_instant(on: bool) -> None:
    store.set_setting(_INSTANT_SWITCH, bool(on))


def set_batch(on: bool) -> None:
    store.set_setting(_BATCH_SWITCH, bool(on))


def refresh_read_cache() -> None:
    """config.py 的 MEMORY_V3_READ 被页面改过，丢掉 30 秒缓存。"""
    global _read_cache
    _read_cache = (0.0, True)


def reply_row(chat_name: str, is_group: bool | None = None) -> dict:
    """回复路径只有会话名（bot 的 user_id 就是它），靠 contacts 补类型与 wxid。"""
    try:
        c = store.get_contact(chat_name) or {}
    except Exception:
        c = {}
    ctype = str(c.get("chat_type") or ("group" if is_group else "private"))
    return {"chat_name": chat_name, "chat_type": ctype,
            "chat_wxid": resolve_chat_wxid(chat_name, ctype)}


def reply_key(chat_name: str, is_group: bool | None = None) -> str:
    row = reply_row(chat_name, is_group)
    return chat_key_of(row["chat_name"], row["chat_type"], row["chat_wxid"])


def window_history(chat_name: str, is_group: bool | None = None,
                   budget: int = WORKING_BUDGET) -> list[dict]:
    """原文窗口 → OpenAI 消息列表，取代 chat_contexts.json。

    当前轮的用户消息由调用方自己追加，故剥掉窗口尾部的 in 行，否则同一句进两遍。
    预算从最新往回累加；单条超预算时**截断该条**而不是丢掉整个窗口——
    实测一条早报就能吃满 350 字，直接 break 会让群里历史全空。
    """
    row = reply_row(chat_name, is_group)
    con = store._connect()
    try:
        rows = _turn_window(con, row)
    finally:
        con.close()
    while rows and rows[-1]["direction"] == "in":
        rows.pop()
    out: list[dict] = []
    used = 0
    for r in reversed(rows):
        text = (screen_text(r["content"], str(r["msg_type"] or ""))
                or str(r["content"] or "")).strip()
        if not text:
            continue
        if r["direction"] == "in":
            stamp = time.strftime("%m-%d %H:%M", time.localtime(int(r["ts"] or 0)))
            text = f"[{stamp}] {text}"
        role = "user" if r["direction"] == "in" else "assistant"
        cap = max(MIN_WINDOW_SNIPPET, int(budget * WINDOW_ROW_SHARE))
        if token_estimate(text) > cap:
            text = text[:cap - 1] + "…"
        room = budget - used
        cost = token_estimate(text)
        if cost > room:
            if room >= MIN_WINDOW_SNIPPET:
                out.append({"role": role, "content": text[:room - 1] + "…"})
            break
        used += cost
        out.append({"role": role, "content": text})
    out.reverse()
    return out


def recall_query(chat_key: str, message: str) -> str:
    """query = 本次原文 + 当前话题/未决追问（设计文 §4.1），不拿历史全量当 query。"""
    con = store._connect()
    try:
        r = con.execute("SELECT anchors FROM sessions WHERE chat_key=?", (chat_key,)).fetchone()
    finally:
        con.close()
    extra: list[str] = []
    if r:
        try:
            a = json.loads(r["anchors"] or "{}")
        except (TypeError, ValueError):
            a = {}
        if a.get("topic_text"):
            extra.append(str(a["topic_text"]))
        pq = a.get("pending_question") or {}
        if isinstance(pq, dict) and pq.get("text"):
            extra.append(str(pq["text"]))
    return " ".join([str(message or "")] + extra)[:600]


def memory_block(chat_key: str, query: str, reply_id: int | None = None) -> str:
    """渲染 `## 记忆片段`：画像常驻 + 事实按需。无内容返回空串，调用方保留 prompt 原段。"""
    parts: list[str] = []
    prof = profile_text(chat_key)
    if prof:
        parts.append("### 用户画像\n" + prof)
    facts = recall(chat_key, query, reply_id=reply_id)
    if facts:
        parts.append("### 相关记忆\n" + "\n".join(f"- {d['text']}" for d in facts))
    if not parts:
        return ""
    return "## 记忆片段\n" + "\n\n".join(parts)


# ---------------------------------------------------------------- M2 即时例外通道
_CORRECTION_RE = re.compile(
    r"(不是那个意思|不是这个意思|我说错了|说错了|记错了|你记错|搞错了|不是这样|"
    r"我改主意|改主意了|不用记|别记这个|取消(之前|上次)?的?(约定|计划|安排))")
_PROMISE_RE = re.compile(
    r"(我会|我一定|我保证|我答应|回头(给|发|带)|明天(给|发|带)|晚点(给|发)|"
    r"稍后(给|发)|记得(发|给)|我请|我来付|我负责)")
_TIME_RE = re.compile(
    r"(今天|明天|后天|下周|本周|周[一二三四五六日天]|礼拜[一二三四五六日天]|"
    r"\d+\s*(号|月|点|日|天|小时|分钟))")


def instant_kind(row: dict) -> str:
    """即时例外三类（设计文 §3）：显式 / 纠正 / 承诺。返回空串表示走次日批处理。"""
    if row.get("direction") != "in" or int(row.get("recalled") or 0):
        return ""
    text = screen_text(row.get("content"), str(row.get("msg_type") or ""))
    if not text or text.startswith(_AI_DESC_PREFIXES):
        return ""
    if "/记一下" in text:
        return "explicit"
    if _CORRECTION_RE.search(text):
        return "correction"
    if _PROMISE_RE.search(text) and _TIME_RE.search(text):
        return "promise"
    return ""


_INSTANT_PROMPT = """你在为一个微信聊天机器人即时登记一条长期记忆。只输出 JSON，不要解释、不要代码块围栏：
{"facts":[{"kind":"pref|event|promise|core","text":"不超过60字的事实","importance":1到5,"due":"YYYY-MM-DD，仅 promise 且能定出截止日时填"}]}

规则：
1. 只依据「本条消息」写事实，上下文只用来理解指代，不要从上下文里另提事实。
2. 相对时间一律换算成绝对日期（年份按今天推算）。语音转写的错字与繁体归一化成简体。
3. 用户在纠正之前的说法时，写纠正后的正确说法，不要复述旧的错误说法。
4. 确实没有值得长期记的内容就返回 {"facts":[]}，不要硬凑。
"""


def _supersede_fact(con, fact: dict, now: int) -> tuple[str, int]:
    """纠正：新条取代旧条并把旧条降权（设计文 §4.1 规则 5）。

    不走 Jaccard 合并——「我喜欢吃辣」与「我不喜欢吃辣」bigram 高度重叠，
    按同事实合并会把纠正直接吞掉。
    """
    text = str(fact.get("text") or "").strip()[:FACT_MAX_CHARS * 2]
    scope = str(fact.get("chat_key") or "")
    old = con.execute(
        "SELECT m.id FROM memories_fts f JOIN memories m ON m.id=f.mid"
        " WHERE f.grams MATCH ? AND m.scope=? AND m.status='active' AND m.kind<>'profile'"
        " ORDER BY bm25(memories_fts) LIMIT 1", (_match_expr(text), scope)).fetchone()
    old_id = _chain_head(con, int(old["id"])) if old else None
    src = [int(x) for x in (fact.get("source_ids") or []) if str(x).isdigit()]
    imp = max(1.0, min(5.0, float(fact.get("importance") or 3)))
    kind = str(fact.get("kind") or "event")
    if kind not in FACT_KINDS:
        kind = "event"
    mid = _insert_fact(con, scope, kind, text, imp, src, _due_ts(fact), now, supersedes=old_id)
    if old_id:
        con.execute("UPDATE memories SET confidence=?, updated_ts=? WHERE id=?",
                    (CORRECTED_CONFIDENCE, now, old_id))
    return "supersede", mid


def instant_extract(message_id: int) -> dict:
    """即时例外：单条小调用（输入 ≤300 / 输出 ≤120 tokens）。在后台线程里跑。

    chat_key 与 source_ids 由代码填，不让模型自己写——即时通道天然没有跨会话风险。
    """
    stats = {"calls": 0, "insert": 0, "update": 0, "supersede": 0, "reason": ""}
    if not enabled() or not instant_enabled():
        stats["reason"] = "disabled"
        return stats
    con = store._connect()
    try:
        r = con.execute("SELECT * FROM messages WHERE id=?", (int(message_id),)).fetchone()
        if r is None:
            stats["reason"] = "no_message"
            return stats
        row = dict(r)
        if int(row.get("extracted_at") or 0):
            stats["reason"] = "already_extracted"
            return stats
        kind = instant_kind(row)
        if not kind:
            stats["reason"] = "not_instant"
            return stats
        key = chat_key_of(row["chat_name"], row.get("chat_type") or "private",
                          row.get("chat_wxid") or "")
        lines = [_line(p) for p in _with_context(con, row)]
    finally:
        con.close()

    body = "\n".join(lines)
    if len(body) > INSTANT_MAX_INPUT:
        body = body[-INSTANT_MAX_INPUT:]
    today = datetime.now()
    prompt = (f"今天是 {today.strftime('%Y-%m-%d')}（{_WEEKDAYS[today.weekday()]}）。\n"
              f"会话键 {key}\n本条消息 id={int(message_id)}\n\n" + _INSTANT_PROMPT + body)
    try:
        text, tin, tout = _llm_call(prompt, max_tokens=INSTANT_MAX_OUTPUT * 2, timeout=60)
        payload = _parse_payload(text)
    except Exception as e:
        # 即时通道失败不回填水位，次日批处理自然带上（设计文 §3 静默兜底）
        trace(key, "instant_failed", tokens_in=len(prompt), reason=str(e)[:200])
        stats["reason"] = str(e)[:200]
        return stats
    stats["calls"] = 1
    now = int(time.time())
    con = store._connect()
    try:
        kept = []
        for f in payload.get("facts") or []:
            if not str(f.get("text") or "").strip():
                continue
            f["chat_key"] = key
            f["source_ids"] = [int(message_id)]
            if kind == "correction":
                action, mid = _supersede_fact(con, f, now)
            else:
                action, mid = _upsert_fact(con, f, now)
            stats[action] += 1
            kept.append(mid)
        con.execute(
            "UPDATE messages SET extracted_at=?,"
            " screened_at=CASE WHEN screened_at>0 THEN screened_at ELSE ? END WHERE id=?",
            (now, now, int(message_id)))
        con.commit()
        trace(key, "instant", memory_ids=kept, tokens_in=tin, tokens_out=tout,
              hit=1 if kept else 0, reason=kind, con=con)
        con.commit()
    finally:
        con.close()
    return stats


def on_recorded(message_id: int) -> None:
    """留档钩子入口：规则筛选与会话态同步做，即时例外另起线程，绝不阻塞收发消息。"""
    observe(int(message_id))
    if not read_enabled() or not instant_enabled():
        return
    con = store._connect()
    try:
        r = con.execute("SELECT * FROM messages WHERE id=?", (int(message_id),)).fetchone()
        if r is None:
            return
        row = dict(r)
    finally:
        con.close()
    if int(row.get("extracted_at") or 0):
        return
    if time.time() - int(row.get("ts") or 0) > INSTANT_MAX_AGE:
        return
    if not instant_kind(row):
        return
    # 留档钩子每条消息会触发两次（record_message + enrich_message 补写），
    # 两次都在对方提交 extracted_at 之前读到 0，必须靠进程内在途集合去重。
    with _INSTANT_LOCK:
        if int(message_id) in _INSTANT_INFLIGHT:
            return
        _INSTANT_INFLIGHT.add(int(message_id))
    threading.Thread(target=_instant_worker, args=(int(message_id),),
                     name="MemoryInstant", daemon=True).start()


def _instant_worker(message_id: int) -> None:
    import logging

    try:
        instant_extract(int(message_id))
    except Exception as e:
        logging.getLogger(__name__).warning("即时记忆提炼失败（次日批处理兜底）：%s", e)
    finally:
        with _INSTANT_LOCK:
            _INSTANT_INFLIGHT.discard(int(message_id))


# ---------------------------------------------------------------- M2 纯规则维护
def maintain() -> dict:
    """承诺到期归档 + 90 天零命中折叠。0 模型成本，**不受空转守卫拦截**（设计文 §4.2）。

    只改 status，不删行，source_ids 保留可追。core 与 pinned 条永不折叠。
    """
    now = int(time.time())
    stats = {"archived": 0, "folded": 0}
    con = store._connect()
    try:
        stats["archived"] = con.execute(
            "UPDATE memories SET status='archived' WHERE status='active' AND pinned=0"
            " AND expires_ts IS NOT NULL AND expires_ts<=?", (now,)).rowcount
        stats["folded"] = con.execute(
            "UPDATE memories SET status='folded' WHERE status='active' AND pinned=0"
            " AND kind NOT IN ('profile','core') AND use_count=0 AND last_used_ts IS NULL"
            " AND created_ts<?", (now - FACT_FOLD_DAYS * 86400,)).rowcount
        con.commit()
        if stats["archived"] or stats["folded"]:
            trace("", "maintain", reason=json.dumps(stats), con=con)
            con.commit()
    finally:
        con.close()
    return stats