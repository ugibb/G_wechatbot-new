"""检索式记忆库：每用户一个 SQLite 文件，BM25 召回 + 遗忘曲线加权。

表结构与原 virtual-life 引擎一致（nodes 表），所以已有的记忆库文件可以直接读。
中文没有分词器依赖，用「双字 gram + 单字」近似词，标点和空白自动丢弃。
全表扫描打分，量级在几万条以内够用；单用户日常聊天记忆远不到这个量。
"""
from __future__ import annotations

import math
import re
import sqlite3
import threading
import time
from pathlib import Path

from vl_memory import forgetting

SCHEMA = """
CREATE TABLE IF NOT EXISTS nodes(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,            -- event/thought/chat
    text TEXT NOT NULL,
    ts REAL NOT NULL,              -- unix ts
    importance REAL DEFAULT 3.0,   -- 1-10
    poignancy REAL DEFAULT 0,      -- 0-150
    access_count INTEGER DEFAULT 0,
    last_access REAL DEFAULT 0,
    mem_key INTEGER DEFAULT 0,     -- 关键性 0-3（遗忘曲线分级）
    vec BLOB)
"""

_TOKEN_HAN = re.compile(r"[\u4e00-\u9fff]+")
_TOKEN_ASCII = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """中文取相邻双字 + 单字，英文数字按词；双字权重更高（出现两次）。"""
    raw = (text or "").lower()
    terms = _TOKEN_ASCII.findall(raw)
    for seg in _TOKEN_HAN.findall(raw):
        if len(seg) == 1:
            terms.append(seg)
            continue
        terms.extend(seg)
        terms.extend(seg[i:i + 2] for i in range(len(seg) - 1))
    return terms


class MemoryStore:
    """一个用户的记忆库。线程内复用连接，跨进程靠 WAL + busy_timeout。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._con = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA busy_timeout=8000")
        self._con.execute(SCHEMA)
        self._con.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._con.close()
            except Exception:
                pass

    # ------------------------------------------------------------------ 写

    def add(self, kind: str, text: str, importance: float = 3.0, key: int = 1,
            poignancy: float = 0.0, ts: float | None = None) -> int:
        body = (text or "").strip()
        if not body:
            return 0
        with self._lock:
            cur = self._con.execute(
                "INSERT INTO nodes(kind, text, ts, importance, poignancy, mem_key) "
                "VALUES(?,?,?,?,?,?)",
                (str(kind or "chat"), body, float(ts if ts else time.time()),
                 float(importance or 3.0), float(poignancy or 0.0), int(key or 0)))
            self._con.commit()
            return int(cur.lastrowid or 0)

    def delete(self, node_id: int) -> bool:
        with self._lock:
            cur = self._con.execute("DELETE FROM nodes WHERE id=?", (int(node_id or 0),))
            self._con.commit()
            return cur.rowcount > 0

    def touch(self, node_id: int) -> None:
        with self._lock:
            self._con.execute(
                "UPDATE nodes SET access_count = access_count + 1, last_access = ? WHERE id = ?",
                (time.time(), int(node_id or 0)))
            self._con.commit()

    # ------------------------------------------------------------------ 读

    def count(self) -> int:
        with self._lock:
            return int(self._con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0])

    def rows(self, limit: int = 500) -> list[dict]:
        with self._lock:
            got = self._con.execute(
                "SELECT id, kind, text, ts, importance, poignancy, access_count, mem_key "
                "FROM nodes ORDER BY ts DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in got]

    def _all_for_search(self) -> list[dict]:
        with self._lock:
            got = self._con.execute(
                "SELECT id, kind, text, ts, importance, poignancy, access_count, mem_key "
                "FROM nodes").fetchall()
        return [dict(r) for r in got]

    def retrieve(self, query: str, top_k: int = 5) -> list[tuple[dict, float]]:
        """BM25 命中 × 保留度权重，返回 [(节点含 retention, 最终分)]，新的/相关的在前。"""
        terms = tokenize(query)
        if not terms or top_k <= 0:
            return []
        docs = self._all_for_search()
        if not docs:
            return []

        now = time.time()
        tokenized = [tokenize(d["text"]) for d in docs]
        avg_len = (sum(len(t) for t in tokenized) / len(tokenized)) or 1.0

        df: dict[str, int] = {}
        for toks in tokenized:
            for term in set(toks):
                df[term] = df.get(term, 0) + 1
        total = len(docs)
        k1, b = 1.5, 0.75

        scored: list[tuple[dict, float]] = []
        for doc, toks in zip(docs, tokenized):
            if not toks:
                continue
            tf: dict[str, int] = {}
            for term in toks:
                tf[term] = tf.get(term, 0) + 1
            score = 0.0
            for term in set(terms):
                f = tf.get(term)
                if not f:
                    continue
                idf = math.log(1.0 + (total - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * len(toks) / avg_len))
            if score <= 0:
                continue
            ret = forgetting.retention(doc["mem_key"], doc["ts"], doc["importance"],
                                       doc["access_count"], doc["poignancy"], now=now)
            blended = score * (0.35 + 0.65 * ret)
            item = dict(doc)
            item["retention"] = ret
            scored.append((item, blended))

        scored.sort(key=lambda x: (-x[1], -x[0]["ts"]))
        hits = scored[:int(top_k)]
        for item, _ in hits:
            self.touch(item["id"])
        return hits
