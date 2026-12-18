"""微信助手数据层：本地 SQLite，WebUI 进程与机器人进程共享。

设计要点：
- 两个进程同时读写，统一走 WAL + busy_timeout，避免 database is locked。
- 机器人侧只写（消息、回复、待办、心跳），WebUI 侧读写（待办决策、档案、知识、授权）。
- 统计全部由 messages / replies / online_daily 现算，不做冗余计数。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "assistant.db"
# 媒体本体落在工作区内，WebUI 才能用 send_from_directory 直接发出去
MEDIA_DIR = BASE_DIR.parent / "04-output" / "media"

_XML_MAX = 200_000  # 合并转发的 XML 能到几十 KB，封顶保护数据库体积

_init_lock = threading.Lock()
_initialized = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          INTEGER NOT NULL,
    chat_name   TEXT    NOT NULL,
    chat_type   TEXT    NOT NULL DEFAULT 'private',
    sender      TEXT    NOT NULL DEFAULT '',
    sender_wxid TEXT    NOT NULL DEFAULT '',
    direction   TEXT    NOT NULL,
    msg_type    TEXT    NOT NULL DEFAULT 'text',
    content     TEXT    NOT NULL DEFAULT '',
    todo_id     INTEGER,
    recalled    INTEGER NOT NULL DEFAULT 0,
    local_id    INTEGER,
    sort_seq    INTEGER,
    title       TEXT    NOT NULL DEFAULT '',
    url         TEXT    NOT NULL DEFAULT '',
    media_kind  TEXT    NOT NULL DEFAULT '',
    media_path  TEXT    NOT NULL DEFAULT '',
    media_meta  TEXT    NOT NULL DEFAULT '{}',
    xml         TEXT    NOT NULL DEFAULT '',
    payload     TEXT    NOT NULL DEFAULT '',
    screened_at  INTEGER NOT NULL DEFAULT 0,
    extracted_at INTEGER NOT NULL DEFAULT 0,
    chat_wxid   TEXT    NOT NULL DEFAULT '',
    meta        TEXT    NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_messages_ts   ON messages(ts);
CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_name, ts);
-- 记忆侧按 chat_wxid 取会话窗口（改昵称不断档）；无此索引则每条消息全表扫描
CREATE INDEX IF NOT EXISTS idx_messages_chat_wxid ON messages(chat_wxid, id);

CREATE TABLE IF NOT EXISTS replies (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER,
    ts         INTEGER NOT NULL,
    chat_name  TEXT    NOT NULL,
    content    TEXT    NOT NULL DEFAULT '',
    source     TEXT    NOT NULL DEFAULT 'auto',
    model      TEXT    NOT NULL DEFAULT '',
    latency_ms INTEGER NOT NULL DEFAULT 0,
    todo_id    INTEGER
);
CREATE INDEX IF NOT EXISTS idx_replies_ts   ON replies(ts);
CREATE INDEX IF NOT EXISTS idx_replies_chat ON replies(chat_name, ts);

CREATE TABLE IF NOT EXISTS todos (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            INTEGER NOT NULL,
    chat_name     TEXT    NOT NULL,
    chat_type     TEXT    NOT NULL DEFAULT 'private',
    sender        TEXT    NOT NULL DEFAULT '',
    recv_content  TEXT    NOT NULL DEFAULT '',
    suggest       TEXT    NOT NULL DEFAULT '',
    risk          TEXT    NOT NULL DEFAULT '[]',
    status        TEXT    NOT NULL DEFAULT 'pending',
    decided_ts    INTEGER,
    final_content TEXT,
    message_id    INTEGER
);
CREATE INDEX IF NOT EXISTS idx_todos_status ON todos(status, ts);

CREATE TABLE IF NOT EXISTS contacts (
    chat_name  TEXT PRIMARY KEY,
    chat_type  TEXT    NOT NULL DEFAULT 'private',
    wxid       TEXT    NOT NULL DEFAULT '',
    remark     TEXT    NOT NULL DEFAULT '',
    tags       TEXT    NOT NULL DEFAULT '[]',
    auto_reply INTEGER NOT NULL DEFAULT 1,
    reply_without_at INTEGER NOT NULL DEFAULT 0,
    last_ts    INTEGER NOT NULL DEFAULT 0,
    profile    TEXT    NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS knowledge (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT    NOT NULL,
    category   TEXT    NOT NULL DEFAULT '',
    keywords   TEXT    NOT NULL DEFAULT '[]',
    content    TEXT    NOT NULL DEFAULT '',
    refs       INTEGER NOT NULL DEFAULT 0,
    updated_ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_rules (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    keyword TEXT    NOT NULL,
    action  TEXT    NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS heartbeat (
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    ts             INTEGER NOT NULL DEFAULT 0,
    status         TEXT    NOT NULL DEFAULT 'offline',
    pid            INTEGER NOT NULL DEFAULT 0,
    wechat_version TEXT    NOT NULL DEFAULT '',
    latency_ms     INTEGER NOT NULL DEFAULT 0,
    started_ts     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS online_daily (
    day     TEXT PRIMARY KEY,
    seconds INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS outbox (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts        INTEGER NOT NULL,
    kind      TEXT    NOT NULL,
    chat_name TEXT    NOT NULL DEFAULT '',
    payload   TEXT    NOT NULL DEFAULT '{}',
    status    TEXT    NOT NULL DEFAULT 'pending',
    result    TEXT    NOT NULL DEFAULT '',
    done_ts   INTEGER,
    next_ts   INTEGER NOT NULL DEFAULT 0,
    tries     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, id);

CREATE TABLE IF NOT EXISTS calls (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         INTEGER NOT NULL,
    chat_name  TEXT    NOT NULL,
    direction  TEXT    NOT NULL DEFAULT 'in',
    duration   INTEGER NOT NULL DEFAULT 0,
    recording  TEXT    NOT NULL DEFAULT '',
    transcript TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_calls_ts ON calls(ts);

-- ---------------------------------------------------------------- 记忆体系 v3
-- 设计依据：02-doc/02-design/20261215-002-记忆体系设计v3-离线批处理.md
-- T1 会话态：每 chat_key 一行，可由 messages 重放重建（rolling_summary 除外）
CREATE TABLE IF NOT EXISTS sessions (
    chat_key        TEXT PRIMARY KEY,
    rolling_summary TEXT,
    topic_key       TEXT,
    anchors         TEXT,
    window_from_id  INTEGER,
    last_ts         INTEGER,
    last_summary_ts INTEGER NOT NULL DEFAULT 0,
    last_profile_ts INTEGER NOT NULL DEFAULT 0
);

-- T2 事实：画像也是其中一类 kind，不另设画像层
CREATE TABLE IF NOT EXISTS memories (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    scope          TEXT    NOT NULL,
    kind           TEXT    NOT NULL,
    text           TEXT    NOT NULL,
    confidence     REAL    NOT NULL DEFAULT 0.6,
    supersedes     INTEGER,
    importance     REAL    NOT NULL DEFAULT 3.0,
    use_count      INTEGER NOT NULL DEFAULT 0,
    last_used_ts   INTEGER,
    source_ids     TEXT,
    expires_ts     INTEGER,
    pinned         INTEGER NOT NULL DEFAULT 0,
    status         TEXT    NOT NULL DEFAULT 'active',
    created_ts     INTEGER NOT NULL,
    updated_ts     INTEGER NOT NULL,
    vec            BLOB,
    meta           TEXT,
    schema_version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_memories_scope  ON memories(scope, status);
CREATE INDEX IF NOT EXISTS idx_memories_kind   ON memories(kind);
CREATE INDEX IF NOT EXISTS idx_memories_updated ON memories(updated_ts);

-- 中文检索必须存 bigram 预切分文本：默认 unicode61 分词器对中文零命中
-- （实测见设计文 §14.3）。mid 只取值不参与检索。
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(mid UNINDEXED, grams);

-- 度量薄表：命中率/无效率/纠错率与批处理重试的唯一依据
CREATE TABLE IF NOT EXISTS memory_trace (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         INTEGER NOT NULL,
    chat_key   TEXT    NOT NULL DEFAULT '',
    kind       TEXT    NOT NULL,
    reply_id   INTEGER,
    memory_ids TEXT,
    tokens_in  INTEGER NOT NULL DEFAULT 0,
    tokens_out INTEGER NOT NULL DEFAULT 0,
    hit        INTEGER NOT NULL DEFAULT 0,
    attempt    INTEGER NOT NULL DEFAULT 0,
    reason     TEXT
);
CREATE INDEX IF NOT EXISTS idx_memory_trace_ts   ON memory_trace(ts);
CREATE INDEX IF NOT EXISTS idx_memory_trace_kind ON memory_trace(kind, ts);
"""

# 老库缺列时按这里补（executescript 只建表，不会改已存在的表）
_MIGRATION_COLUMNS = [
    ("contacts", "reply_without_at", "INTEGER NOT NULL DEFAULT 0"),
    ("messages", "recalled", "INTEGER NOT NULL DEFAULT 0"),
    # 全类型留档：微信原始字段 + 媒体本体 + XML/整行快照
    ("messages", "sender_wxid", "TEXT NOT NULL DEFAULT ''"),
    ("messages", "local_id", "INTEGER"),
    ("messages", "sort_seq", "INTEGER"),
    ("messages", "title", "TEXT NOT NULL DEFAULT ''"),
    ("messages", "url", "TEXT NOT NULL DEFAULT ''"),
    ("messages", "media_kind", "TEXT NOT NULL DEFAULT ''"),
    ("messages", "media_path", "TEXT NOT NULL DEFAULT ''"),
    ("messages", "media_meta", "TEXT NOT NULL DEFAULT '{}'"),
    ("messages", "xml", "TEXT NOT NULL DEFAULT ''"),
    ("messages", "payload", "TEXT NOT NULL DEFAULT ''"),
    # 记忆体系 v3：两个水位列取代 memory_temp 整文件清空；chat_wxid 定位会话
    # （messages 原本只有 chat_name，而 chat_name 存在群/私同名冲突）
    ("messages", "screened_at", "INTEGER NOT NULL DEFAULT 0"),
    ("messages", "extracted_at", "INTEGER NOT NULL DEFAULT 0"),
    ("messages", "chat_wxid", "TEXT NOT NULL DEFAULT ''"),
    # legacy_seed / speaker 等留档侧标记。不能挪用 media_meta：那列会被媒体补写覆盖
    ("messages", "meta", "TEXT NOT NULL DEFAULT '{}'"),
    # 发送队列退避：桌面不可用（锁屏/RDP 掉线）期间不算失败，压后重投
    ("outbox", "next_ts", "INTEGER NOT NULL DEFAULT 0"),
    ("outbox", "tries", "INTEGER NOT NULL DEFAULT 0"),
]


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB_PATH), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=15000")
    con.execute("PRAGMA synchronous=NORMAL")
    return con


def init_db() -> None:
    global _initialized
    if _initialized:
        return
    with _init_lock:
        if _initialized:
            return
        con = _connect()
        try:
            con.executescript(SCHEMA)
            for table, column, decl in _MIGRATION_COLUMNS:
                have = {r[1] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
                if column not in have:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            con.execute("INSERT OR IGNORE INTO heartbeat (id, ts, status) VALUES (1, 0, 'offline')")
            con.commit()
            _initialized = True
        finally:
            con.close()


def _json_loads(raw: str, fallback):
    try:
        return json.loads(raw) if raw else fallback
    except (TypeError, ValueError):
        return fallback


def _row_to_dict(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in row.keys()}


_memory_hook_warned = False


def _notify_memory(message_id: int) -> None:
    """双写钩子：新消息/补写交给记忆门面（规则筛选与会话态同步做，即时例外另起线程）。

    记忆侧任何异常都不得影响留档主流程，所以吞掉并只警告一次。
    """
    global _memory_hook_warned
    if not message_id:
        return
    try:
        import memory_service
        memory_service.on_recorded(int(message_id))
    except Exception as e:
        if not _memory_hook_warned:
            _memory_hook_warned = True
            logging.getLogger(__name__).warning(f"记忆双写钩子失败（后续不再重复告警）: {e}")


# ---------------------------------------------------------------- 消息与回复

def record_message(chat_name: str, direction: str, content: str, *,
                   chat_type: str = "private", sender: str = "",
                   msg_type: str = "text", ts: int | None = None,
                   todo_id: int | None = None, sender_wxid: str = "",
                   chat_wxid: str = "",
                   local_id: int | None = None, sort_seq: int | None = None,
                   title: str = "", url: str = "", media_kind: str = "",
                   media_path: str = "", media_meta: dict | str | None = None,
                   xml: str = "", payload: str = "") -> int:
    """写入一条消息（in=收到 / out=我方发出）。返回消息 id。

    local_id 是微信消息在原库里的编号，同一会话同一方向重复投递时靠它去重，
    避免监听回调重放把消息中心灌成双份。
    """
    init_db()
    ts = int(ts or time.time())
    if not isinstance(media_meta, str):
        media_meta = json.dumps(media_meta or {}, ensure_ascii=False)
    if len(xml) > _XML_MAX:
        xml = xml[:_XML_MAX]
    con = _connect()
    try:
        if local_id is not None:
            dup = con.execute(
                "SELECT id FROM messages WHERE chat_name=? AND local_id=? AND direction=?"
                " AND ts=? AND content=?",
                (chat_name, int(local_id), direction, ts, content),
            ).fetchone()
            if dup:
                return dup["id"]
        cur = con.execute(
            "INSERT INTO messages (ts, chat_name, chat_type, sender, sender_wxid, direction,"
            " msg_type, content, todo_id, local_id, sort_seq, title, url, media_kind,"
            " media_path, media_meta, xml, payload, chat_wxid)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, chat_name, chat_type, sender, sender_wxid, direction, msg_type, content,
             todo_id, local_id, sort_seq, title, url, media_kind, media_path,
             media_meta, xml, payload, chat_wxid),
        )
        con.execute(
            "INSERT INTO contacts (chat_name, chat_type, last_ts) VALUES (?,?,?)"
            " ON CONFLICT(chat_name) DO UPDATE SET last_ts=excluded.last_ts, chat_type=excluded.chat_type",
            (chat_name, chat_type, ts),
        )
        con.commit()
        mid = int(cur.lastrowid)
        _notify_memory(mid)
        return mid
    finally:
        con.close()


def get_message(message_id: int) -> dict | None:
    init_db()
    con = _connect()
    try:
        row = con.execute("SELECT * FROM messages WHERE id=?", (int(message_id),)).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        con.close()


def update_message_media(message_id: int, *, media_kind: str = "", media_path: str = "",
                         media_meta: dict | str | None = None, xml: str = "",
                         title: str = "", url: str = "") -> None:
    """媒体落盘后回填（下载在工作线程里做，写库时消息行已经存在）。"""
    init_db()
    if not isinstance(media_meta, str):
        media_meta = json.dumps(media_meta or {}, ensure_ascii=False)
    if len(xml) > _XML_MAX:
        xml = xml[:_XML_MAX]
    sets, args = [], []
    for col, val in (("media_kind", media_kind), ("media_path", media_path),
                     ("media_meta", media_meta), ("xml", xml),
                     ("title", title), ("url", url)):
        if val:
            sets.append(f"{col}=?")
            args.append(val)
    if not sets:
        return
    args.append(int(message_id))
    con = _connect()
    try:
        con.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id=?", args)
        con.commit()
    finally:
        con.close()


def has_recent_message(chat_name: str, content: str, direction: str = "out",
                       window: int = 180) -> bool:
    """近期是否已记过同会话同内容的消息 —— 给自己发的消息去重用。

    send_reply 会把多行回复按行拆成好几个气泡发出，入库时却是拼成一条；微信原库
    回显的是每个气泡各一条。所以判据是「整条相等，或等于对方那条的某一行」，
    不做子串匹配（"好的" 这种短句会被误判成重复）。
    """
    init_db()
    if not content:
        return False
    want = content.strip()
    want_lines = {x.strip() for x in want.splitlines() if x.strip()}
    con = _connect()
    try:
        rows = con.execute(
            "SELECT content FROM messages WHERE chat_name=? AND direction=? AND ts>=?"
            " ORDER BY id DESC LIMIT 30",
            (chat_name, direction, int(time.time()) - int(window)),
        ).fetchall()
        for r in rows:
            have = (r["content"] or "").strip()
            if not have:
                continue
            if have == want:
                return True
            have_lines = {x.strip() for x in have.splitlines() if x.strip()}
            if want_lines & have_lines:
                return True
        return False
    finally:
        con.close()


def record_reply(chat_name: str, content: str, *, source: str = "auto",
                 model: str = "", latency_ms: int = 0, message_id: int | None = None,
                 ts: int | None = None, todo_id: int | None = None) -> int:
    init_db()
    con = _connect()
    try:
        cur = con.execute(
            "INSERT INTO replies (message_id, ts, chat_name, content, source, model, latency_ms, todo_id)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (message_id, int(ts or time.time()), chat_name, content, source, model, latency_ms, todo_id),
        )
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def list_messages(chat_name: str | None = None, *, limit: int = 200,
                  before_id: int | None = None) -> list[dict]:
    init_db()
    sql = "SELECT * FROM messages"
    args: list = []
    if chat_name:
        sql += " WHERE chat_name=?"
        args.append(chat_name)
        if before_id:
            sql += " AND id<?"
            args.append(before_id)
    elif before_id:
        sql += " WHERE id<?"
        args.append(before_id)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    con = _connect()
    try:
        return [_row_to_dict(r) for r in con.execute(sql, args).fetchall()]
    finally:
        con.close()


def enrich_message(chat_name: str, local_id: int | None, *, content: str,
                   msg_type: str | None = None) -> int:
    """把入口记下的原始消息补写成加工后的正文（语音转写、识图描述等）。

    返回受影响行数；0 表示入口那条没记上（本地库拿不到 local_id 等），调用方
    应当回退成直接插入，别把消息弄丢。
    """
    init_db()
    if not content or local_id is None:
        return 0
    con = _connect()
    try:
        row = con.execute(
            "SELECT id FROM messages WHERE chat_name=? AND local_id=?"
            "   AND direction='in' ORDER BY id DESC LIMIT 1",
            (chat_name, int(local_id)),
        ).fetchone()
        if row is None:
            return 0
        cur = con.execute(
            "UPDATE messages SET content=?, msg_type=COALESCE(?, msg_type) WHERE id=?",
            (content, msg_type, row["id"]),
        )
        con.commit()
        # 语音转写/识图描述补写后，筛选口径可能变了（占位串 → 真转写），要重筛
        _notify_memory(int(row["id"]))
        return cur.rowcount
    finally:
        con.close()


def mark_recalled(chat_name: str, content: str) -> int:
    """把防撤回镜像里看到的原文，标回助手自己那条消息（消息中心显示「对方已撤回」）。"""
    init_db()
    if not content:
        return 0
    con = _connect()
    try:
        cur = con.execute(
            "UPDATE messages SET recalled=1 WHERE chat_name=? AND content=? AND recalled=0",
            (chat_name, content),
        )
        con.commit()
        return cur.rowcount
    finally:
        con.close()


def wxid_names() -> dict[str, str]:
    """会话 username -> 助手里的会话名，给只读外部库（撤回镜像）换算名字用。"""
    init_db()
    con = _connect()
    try:
        return {r[0]: r[1] for r in con.execute(
            "SELECT wxid, chat_name FROM contacts WHERE wxid != ''")}
    finally:
        con.close()


def list_replies(*, limit: int = 100, source: str | None = None) -> list[dict]:
    init_db()
    sql = "SELECT * FROM replies"
    args: list = []
    if source:
        sql += " WHERE source=?"
        args.append(source)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    con = _connect()
    try:
        return [_row_to_dict(r) for r in con.execute(sql, args).fetchall()]
    finally:
        con.close()


def conversations(limit: int = 60) -> list[dict]:
    """会话列表：每个联系人最近一条消息 + 未读数（未读数由 WebUI 侧本地状态维护）。"""
    init_db()
    con = _connect()
    try:
        rows = con.execute(
            "SELECT m.* FROM messages m"
            " JOIN (SELECT chat_name, MAX(id) AS mid FROM messages GROUP BY chat_name) t"
            "   ON m.id = t.mid"
            " ORDER BY m.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        out = []
        for r in rows:
            d = _row_to_dict(r)
            d["msg_count"] = con.execute(
                "SELECT COUNT(*) FROM messages WHERE chat_name=?", (r["chat_name"],)
            ).fetchone()[0]
            out.append(d)
        return out
    finally:
        con.close()


# ---------------------------------------------------------------- 待办

def create_todo(chat_name: str, recv_content: str, suggest: str, *,
                chat_type: str = "private", sender: str = "", risk: list[str] | None = None,
                message_id: int | None = None, ts: int | None = None) -> int:
    init_db()
    con = _connect()
    try:
        cur = con.execute(
            "INSERT INTO todos (ts, chat_name, chat_type, sender, recv_content, suggest, risk, status, message_id)"
            " VALUES (?,?,?,?,?,?,?, 'pending', ?)",
            (int(ts or time.time()), chat_name, chat_type, sender, recv_content, suggest,
             json.dumps(risk or [], ensure_ascii=False), message_id),
        )
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def list_todos(status: str = "pending", limit: int = 100) -> list[dict]:
    init_db()
    con = _connect()
    try:
        rows = con.execute(
            "SELECT * FROM todos WHERE status=? ORDER BY ts DESC LIMIT ?", (status, limit)
        ).fetchall()
        out = []
        for r in rows:
            d = _row_to_dict(r)
            d["risk"] = _json_loads(d["risk"], [])
            out.append(d)
        return out
    finally:
        con.close()


def count_todos(status: str = "pending") -> int:
    init_db()
    con = _connect()
    try:
        return con.execute("SELECT COUNT(*) FROM todos WHERE status=?", (status,)).fetchone()[0]
    finally:
        con.close()


def get_todo(todo_id: int) -> dict | None:
    init_db()
    con = _connect()
    try:
        row = con.execute("SELECT * FROM todos WHERE id=?", (todo_id,)).fetchone()
        if not row:
            return None
        d = _row_to_dict(row)
        d["risk"] = _json_loads(d["risk"], [])
        return d
    finally:
        con.close()


def decide_todo(todo_id: int, status: str, final_content: str | None = None) -> dict | None:
    """标记待办为 passed / ignored / edited。仅当机器人尚未取走时才生效。"""
    init_db()
    con = _connect()
    try:
        con.execute(
            "UPDATE todos SET status=?, decided_ts=?, final_content=?"
            " WHERE id=? AND status='pending'",
            (status, int(time.time()), final_content, todo_id),
        )
        con.commit()
        row = con.execute("SELECT * FROM todos WHERE id=?", (todo_id,)).fetchone()
        if not row:
            return None
        d = _row_to_dict(row)
        d["risk"] = _json_loads(d["risk"], [])
        return d
    finally:
        con.close()


def claim_passed_todos(limit: int = 20) -> list[dict]:
    """机器人侧取走已通过/已改写的待办，准备发送。

    用 UPDATE ... WHERE status IN ('passed','edited') RETURNING 保证并发下不重复发送。
    """
    init_db()
    con = _connect()
    try:
        rows = con.execute(
            "UPDATE todos SET status='sending'"
            " WHERE id IN (SELECT id FROM todos WHERE status IN ('passed','edited')"
            "              ORDER BY decided_ts LIMIT ?)"
            " RETURNING *",
            (limit,),
        ).fetchall()
        con.commit()
        out = []
        for r in rows:
            d = _row_to_dict(r)
            d["risk"] = _json_loads(d["risk"], [])
            out.append(d)
        return out
    finally:
        con.close()


def mark_todo_sent(todo_id: int) -> None:
    init_db()
    con = _connect()
    try:
        con.execute("UPDATE todos SET status='sent' WHERE id=?", (todo_id,))
        con.commit()
    finally:
        con.close()


def mark_todo_failed(todo_id: int) -> None:
    """发送失败退回 pending，避免待办凭空消失。"""
    init_db()
    con = _connect()
    try:
        con.execute("UPDATE todos SET status='pending' WHERE id=?", (todo_id,))
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------- 联系人与档案

def list_contacts(*, chat_type: str | None = None, keyword: str = "",
                  limit: int = 500) -> list[dict]:
    init_db()
    sql = ("SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.chat_name=c.chat_name) AS msg_count"
           " FROM contacts c WHERE 1=1")
    args: list = []
    if chat_type:
        sql += " AND c.chat_type=?"
        args.append(chat_type)
    if keyword:
        sql += " AND (c.chat_name LIKE ? OR c.remark LIKE ? OR c.wxid LIKE ?)"
        args += [f"%{keyword}%"] * 3
    sql += " ORDER BY c.last_ts DESC LIMIT ?"
    args.append(limit)
    con = _connect()
    try:
        out = []
        for r in con.execute(sql, args).fetchall():
            d = _row_to_dict(r)
            d["tags"] = _json_loads(d["tags"], [])
            d["profile"] = _json_loads(d["profile"], {})
            out.append(d)
        return out
    finally:
        con.close()


def get_contact(chat_name: str) -> dict | None:
    init_db()
    con = _connect()
    try:
        row = con.execute("SELECT * FROM contacts WHERE chat_name=?", (chat_name,)).fetchone()
        if not row:
            return None
        d = _row_to_dict(row)
        d["tags"] = _json_loads(d["tags"], [])
        d["profile"] = _json_loads(d["profile"], {})
        return d
    finally:
        con.close()


def save_contact(chat_name: str, *, chat_type: str | None = None, wxid: str | None = None,
                 remark: str | None = None, tags: list[str] | None = None,
                 auto_reply: bool | None = None, profile: dict | None = None,
                 reply_without_at: bool | int | None = None) -> dict:
    """建档或更新档案；未传的字段保持原值。"""
    init_db()
    cur = get_contact(chat_name) or {"chat_type": "private", "wxid": "", "remark": "",
                                     "tags": [], "auto_reply": 0, "profile": {},
                                     "reply_without_at": 0}
    merged = {
        "chat_type": chat_type if chat_type is not None else cur["chat_type"],
        "wxid": wxid if wxid is not None else cur["wxid"],
        "remark": remark if remark is not None else cur["remark"],
        "tags": tags if tags is not None else cur["tags"],
        "auto_reply": int(auto_reply) if auto_reply is not None else cur["auto_reply"],
        "profile": profile if profile is not None else cur["profile"],
        "reply_without_at": (1 if reply_without_at else 0) if reply_without_at is not None
        else int(cur.get("reply_without_at", 0) or 0),
    }
    con = _connect()
    try:
        con.execute(
            "INSERT INTO contacts (chat_name, chat_type, wxid, remark, tags, auto_reply, profile,"
            " reply_without_at) VALUES (?,?,?,?,?,?,?,?)"
            " ON CONFLICT(chat_name) DO UPDATE SET chat_type=excluded.chat_type, wxid=excluded.wxid,"
            " remark=excluded.remark, tags=excluded.tags, auto_reply=excluded.auto_reply,"
            " profile=excluded.profile, reply_without_at=excluded.reply_without_at",
            (chat_name, merged["chat_type"], merged["wxid"], merged["remark"],
             json.dumps(merged["tags"], ensure_ascii=False), merged["auto_reply"],
             json.dumps(merged["profile"], ensure_ascii=False), merged["reply_without_at"]),
        )
        con.commit()
    finally:
        con.close()
    return get_contact(chat_name) or merged


def delete_contact(chat_name: str) -> None:
    init_db()
    con = _connect()
    try:
        con.execute("DELETE FROM contacts WHERE chat_name=?", (chat_name,))
        con.commit()
    finally:
        con.close()


# ---------------------------------------------------------------- 知识库

def list_knowledge(*, category: str | None = None, keyword: str = "",
                   limit: int = 500) -> list[dict]:
    init_db()
    sql = "SELECT * FROM knowledge WHERE 1=1"
    args: list = []
    if category:
        sql += " AND category=?"
        args.append(category)
    if keyword:
        sql += " AND (title LIKE ? OR content LIKE ? OR keywords LIKE ?)"
        args += [f"%{keyword}%"] * 3
    sql += " ORDER BY updated_ts DESC LIMIT ?"
    args.append(limit)
    con = _connect()
    try:
        out = []
        for r in con.execute(sql, args).fetchall():
            d = _row_to_dict(r)
            d["keywords"] = _json_loads(d["keywords"], [])
            out.append(d)
        return out
    finally:
        con.close()


def save_knowledge(*, title: str, content: str, category: str = "",
                   keywords: list[str] | None = None, kid: int | None = None) -> int:
    init_db()
    con = _connect()
    try:
        if kid:
            con.execute(
                "UPDATE knowledge SET title=?, category=?, keywords=?, content=?, updated_ts=? WHERE id=?",
                (title, category, json.dumps(keywords or [], ensure_ascii=False), content,
                 int(time.time()), kid),
            )
            con.commit()
            return kid
        cur = con.execute(
            "INSERT INTO knowledge (title, category, keywords, content, refs, updated_ts)"
            " VALUES (?,?,?,?,0,?)",
            (title, category, json.dumps(keywords or [], ensure_ascii=False), content,
             int(time.time())),
        )
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def delete_knowledge(kid: int) -> None:
    init_db()
    con = _connect()
    try:
        con.execute("DELETE FROM knowledge WHERE id=?", (kid,))
        con.commit()
    finally:
        con.close()


def bump_knowledge_refs(kid: int) -> None:
    init_db()
    con = _connect()
    try:
        con.execute("UPDATE knowledge SET refs=refs+1 WHERE id=?", (kid,))
        con.commit()
    finally:
        con.close()


def match_knowledge(text: str, limit: int = 3) -> list[dict]:
    """按关键词命中知识条目，供机器人回复前检索。"""
    init_db()
    con = _connect()
    try:
        rows = con.execute("SELECT * FROM knowledge ORDER BY refs DESC").fetchall()
    finally:
        con.close()
    hits = []
    for r in rows:
        kws = _json_loads(r["keywords"], [])
        if any(k and k in text for k in kws):
            hits.append({**_row_to_dict(r), "keywords": kws})
        if len(hits) >= limit:
            break
    return hits


# ---------------------------------------------------------------- 授权规则与设置

def list_auth_rules() -> list[dict]:
    init_db()
    con = _connect()
    try:
        return [_row_to_dict(r) for r in con.execute("SELECT * FROM auth_rules ORDER BY id").fetchall()]
    finally:
        con.close()


def save_auth_rule(*, keyword: str, action: str, enabled: bool = True, rid: int | None = None) -> int:
    init_db()
    con = _connect()
    try:
        if rid:
            con.execute("UPDATE auth_rules SET keyword=?, action=?, enabled=? WHERE id=?",
                        (keyword, action, int(enabled), rid))
            con.commit()
            return rid
        cur = con.execute("INSERT INTO auth_rules (keyword, action, enabled) VALUES (?,?,?)",
                          (keyword, action, int(enabled)))
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def delete_auth_rule(rid: int) -> None:
    init_db()
    con = _connect()
    try:
        con.execute("DELETE FROM auth_rules WHERE id=?", (rid,))
        con.commit()
    finally:
        con.close()


def get_setting(key: str, default=None):
    init_db()
    con = _connect()
    try:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return _json_loads(row["value"], default) if row else default
    finally:
        con.close()


def set_setting(key: str, value) -> None:
    init_db()
    con = _connect()
    try:
        con.execute("INSERT INTO settings (key, value) VALUES (?,?)"
                    " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(value, ensure_ascii=False)))
        con.commit()
    finally:
        con.close()


def all_settings() -> dict:
    init_db()
    con = _connect()
    try:
        return {r["key"]: _json_loads(r["value"], None) for r in con.execute("SELECT * FROM settings")}
    finally:
        con.close()


DEFAULT_SETTINGS = {
    "auto_reply_master": True,
    "confirm_mode": "risk",          # off | risk | all
    "risk_keywords": ["转账", "红包", "借钱", "还钱", "银行卡", "身份证", "密码", "验证码"],
    "quiet_hold": False,
    "quiet_start": "22:00",
    "quiet_end": "08:00",
    "max_per_minute": 20,
    "knowledge_enabled": True,
    "offline_alert": True,           # 重新上线后把失联空窗发到文件传输助手（不动登录设置）
}


def effective_settings() -> dict:
    """默认值 + 用户在页面上改过的值。"""
    merged = dict(DEFAULT_SETTINGS)
    merged.update({k: v for k, v in all_settings().items() if v is not None})
    return merged


# ---------------------------------------------------------------- 心跳与在线时长

def record_heartbeat(*, status: str = "online", pid: int = 0, wechat_version: str = "",
                     latency_ms: int = 0, started_ts: int | None = None) -> None:
    init_db()
    now = int(time.time())
    con = _connect()
    try:
        con.execute(
            "UPDATE heartbeat SET ts=?, status=?, pid=?, wechat_version=?, latency_ms=?,"
            " started_ts=COALESCE(?, started_ts) WHERE id=1",
            (now, status, pid, wechat_version, latency_ms, started_ts),
        )
        con.commit()
    finally:
        con.close()


def get_heartbeat() -> dict:
    init_db()
    con = _connect()
    try:
        row = con.execute("SELECT * FROM heartbeat WHERE id=1").fetchone()
        d = _row_to_dict(row) if row else {"ts": 0, "status": "offline"}
        d["alive"] = bool(d.get("ts")) and (int(time.time()) - d["ts"]) <= 90
        return d
    finally:
        con.close()


def add_online_seconds(seconds: int) -> None:
    """按自然日累加在线托管时长（心跳间隔累计，调用方负责限幅）。"""
    if seconds <= 0:
        return
    init_db()
    day = time.strftime("%Y-%m-%d", time.localtime())
    con = _connect()
    try:
        con.execute("INSERT INTO online_daily (day, seconds) VALUES (?,?)"
                    " ON CONFLICT(day) DO UPDATE SET seconds=seconds+excluded.seconds",
                    (day, int(seconds)))
        con.commit()
    finally:
        con.close()


def online_seconds_between(start_ts: int, end_ts: int | None = None) -> int:
    init_db()
    end_day = time.strftime("%Y-%m-%d", time.localtime(end_ts or time.time()))
    start_day = time.strftime("%Y-%m-%d", time.localtime(start_ts))
    con = _connect()
    try:
        row = con.execute("SELECT COALESCE(SUM(seconds),0) FROM online_daily WHERE day>=? AND day<=?",
                          (start_day, end_day)).fetchone()
        return int(row[0])
    finally:
        con.close()


# ---------------------------------------------------------------- 统计

def _range_start(rng: str) -> int:
    now = time.localtime()
    midnight = int(time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1)))
    if rng == "today":
        return midnight
    if rng == "month":
        return midnight - 29 * 86400
    return midnight - 6 * 86400


def stats(rng: str = "week") -> dict:
    """总览 + 趋势 + 时段分布 + 热门联系人，全部由明细现算。"""
    init_db()
    start = _range_start(rng)
    now = int(time.time())
    con = _connect()
    try:
        recv = con.execute(
            "SELECT COUNT(*) FROM messages WHERE direction='in' AND ts>=?", (start,)
        ).fetchone()[0]
        replies = con.execute("SELECT source, COUNT(*) FROM replies WHERE ts>=? GROUP BY source",
                              (start,)).fetchall()
        in_rows = con.execute(
            "SELECT ts, chat_name FROM messages WHERE direction='in' AND ts>=?", (start,)
        ).fetchall()
    finally:
        con.close()

    reply_breakdown = {r["source"]: r[1] for r in replies}
    reply_total = sum(reply_breakdown.values())

    if rng == "today":
        labels = [f"{h:02d}" for h in range(0, 24, 2)]
        values = [0] * 12
        for r in in_rows:
            values[time.localtime(r["ts"]).tm_hour // 2] += 1
    elif rng == "month":
        labels, values = [], []
        base = _range_start("month")
        for i in range(10):
            b_start = base + i * 3 * 86400
            labels.append(time.strftime("%m-%d", time.localtime(b_start)))
            values.append(0)
        for r in in_rows:
            idx = min(9, max(0, (r["ts"] - base) // (3 * 86400)))
            values[int(idx)] += 1
    else:
        labels, values = [], []
        base = _range_start("week")
        for i in range(7):
            labels.append(time.strftime("%m-%d", time.localtime(base + i * 86400)))
            values.append(0)
        for r in in_rows:
            idx = min(6, max(0, (r["ts"] - base) // 86400))
            values[int(idx)] += 1

    hour_dist = [0] * 7
    buckets = [(0, 6), (6, 9), (9, 12), (12, 14), (14, 18), (18, 21), (21, 24)]
    for r in in_rows:
        h = time.localtime(r["ts"]).tm_hour
        for i, (lo, hi) in enumerate(buckets):
            if lo <= h < hi:
                hour_dist[i] += 1
                break

    counter: dict[str, int] = {}
    for r in in_rows:
        counter[r["chat_name"]] = counter.get(r["chat_name"], 0) + 1
    top = sorted(counter.items(), key=lambda kv: -kv[1])[:5]

    return {
        "range": rng,
        "start_ts": start,
        "now_ts": now,
        "recv": recv,
        "reply": reply_total,
        "reply_breakdown": reply_breakdown,
        "online_hours": round(online_seconds_between(start, now) / 3600, 1),
        "trend": {"labels": labels, "values": values},
        "hour_dist": {"labels": [f"{lo}-{hi}" for lo, hi in buckets], "values": hour_dist},
        "top_contacts": [{"name": n, "count": c} for n, c in top],
    }


def metrics_extra(start_ts: int) -> dict:
    """统计页补充指标：平均响应时间。"""
    init_db()
    con = _connect()
    try:
        row = con.execute(
            "SELECT AVG(latency_ms) FROM replies WHERE ts>=? AND latency_ms>0", (start_ts,)
        ).fetchone()
        return {"avg_latency_ms": int(row[0] or 0)}
    finally:
        con.close()


def todo_metrics(start_ts: int) -> dict:
    """待办页指标：各状态数量、平均处理时长、采纳率。"""
    init_db()
    con = _connect()
    try:
        rows = con.execute(
            "SELECT status, COUNT(*) AS n, AVG(decided_ts - ts) AS wait"
            " FROM todos WHERE ts>=? GROUP BY status", (start_ts,)
        ).fetchall()
        by_status = {r["status"]: r["n"] for r in rows}
        waits = [r["wait"] for r in rows if r["wait"] is not None and r["status"] != "pending"]
        avg_wait = int(sum(waits) / len(waits)) if waits else 0
        adopted = by_status.get("passed", 0) + by_status.get("edited", 0)
        ignored = by_status.get("ignored", 0)
        total = adopted + ignored
        return {
            "by_status": by_status,
            "avg_wait_sec": avg_wait,
            "adopt_rate": round(adopted * 100 / total, 1) if total else 0,
        }
    finally:
        con.close()


def unread_counts(marks: dict) -> dict:
    """按已读位置（{会话名: 已读到的消息 id}）统计各会话未读数。"""
    init_db()
    con = _connect()
    try:
        out = {}
        for name, mid in (marks or {}).items():
            n = con.execute(
                "SELECT COUNT(*) FROM messages WHERE chat_name=? AND id>? AND direction='in'",
                (name, int(mid)),
            ).fetchone()[0]
            if n:
                out[name] = n
        return out
    finally:
        con.close()


# ---------------------------------------------------------------- 发件箱（WebUI → 机器人）

def create_outbox(kind: str, *, chat_name: str = "", payload: dict | None = None) -> int:
    """排队一条要机器人执行的指令（如手动发消息）。机器人轮询领取。"""
    init_db()
    con = _connect()
    try:
        cur = con.execute(
            "INSERT INTO outbox (ts, kind, chat_name, payload, status) VALUES (?,?,?,?, 'pending')",
            (int(time.time()), kind, chat_name, json.dumps(payload or {}, ensure_ascii=False)),
        )
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def claim_outbox(limit: int = 10) -> list[dict]:
    """领取到期的待执行指令（退避未到点的 next_ts 行留着下轮再领）。"""
    init_db()
    con = _connect()
    try:
        rows = con.execute(
            "UPDATE outbox SET status='running'"
            " WHERE id IN (SELECT id FROM outbox WHERE status='pending' AND next_ts<=?"
            " ORDER BY id LIMIT ?)"
            " RETURNING *",
            (int(time.time()), limit),
        ).fetchall()
        con.commit()
        out = []
        for r in rows:
            d = _row_to_dict(r)
            d["payload"] = _json_loads(d["payload"], {})
            out.append(d)
        return out
    finally:
        con.close()


def defer_outbox(oid: int, *, delay: int, result: str = "") -> bool:
    """把这条任务退回队列、压后重试（不算终态失败）。

    桌面不可用期间的发送失败属于「现在发不了」而不是「发错了」：微信侧要等有人把
    会话桌面接回来才能绘制，所以保留内容、按退避重投，别让它像死信一样沉底。
    """
    init_db()
    con = _connect()
    try:
        n = con.execute(
            "UPDATE outbox SET status='pending', next_ts=?, tries=tries+1, result=?"
            " WHERE id=? AND status='running'",
            (int(time.time()) + max(5, int(delay)), result, oid),
        ).rowcount
        con.commit()
        return bool(n)
    finally:
        con.close()


def complete_outbox(oid: int, *, ok: bool = True, result: str = "") -> None:
    init_db()
    con = _connect()
    try:
        con.execute("UPDATE outbox SET status=?, result=?, done_ts=? WHERE id=?",
                    ("done" if ok else "failed", result, int(time.time()), oid))
        con.commit()
    finally:
        con.close()


def reclaim_orphans() -> dict:
    """回收上一次进程领走却没收尾的任务，返回 {"outbox": n, "todos": m}。

    只在新进程启动时调用：此刻还挂着 running/sending 的行必然属于已死进程
    （UI 阻塞看门狗自杀、崩溃、手动重启都算），运行中回收会把正在发的重复投出去。
    """
    init_db()
    con = _connect()
    try:
        ob = con.execute("UPDATE outbox SET status='pending' WHERE status='running'").rowcount
        td = con.execute("UPDATE todos SET status='passed' WHERE status='sending'").rowcount
        con.commit()
        return {"outbox": ob, "todos": td}
    finally:
        con.close()


def list_outbox(limit: int = 50) -> list[dict]:
    init_db()

    con = _connect()
    try:
        rows = con.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = _row_to_dict(r)
            d["payload"] = _json_loads(d["payload"], {})
            out.append(d)
        return out
    finally:
        con.close()


# ---------------------------------------------------------------- 语音通话

def record_call(chat_name: str, *, direction: str = "in", duration: int = 0,
                recording: str = "", transcript: str = "", ts: int | None = None) -> int:
    init_db()
    con = _connect()
    try:
        cur = con.execute(
            "INSERT INTO calls (ts, chat_name, direction, duration, recording, transcript)"
            " VALUES (?,?,?,?,?,?)",
            (int(ts or time.time()), chat_name, direction, int(duration), recording, transcript),
        )
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def list_calls(limit: int = 100) -> list[dict]:
    init_db()
    con = _connect()
    try:
        return [_row_to_dict(r) for r in
                con.execute("SELECT * FROM calls ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()]
    finally:
        con.close()
