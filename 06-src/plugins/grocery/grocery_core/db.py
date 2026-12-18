# -*- coding: utf-8 -*-
"""存储层：三张表 + TTL 惰性过期。

只依赖标准库；db_path 与 clock 由外部注入——二期整体搬进服务域时不改这里，
只需要加一个 PG 方言（列名与语义保持一致）。
"""
from __future__ import annotations

import re
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

DAY = 86400

_SCHEMA = """
CREATE TABLE IF NOT EXISTS grocery_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id     TEXT NOT NULL DEFAULT 'default_home',
    source_member TEXT,
    source_chat   TEXT,
    item_name     TEXT NOT NULL,
    quantity      TEXT,
    target_date   TEXT,
    raw_text      TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'pending',
    created_ts    INTEGER NOT NULL,
    expire_ts     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gi_active ON grocery_items(family_id, status, expire_ts);

CREATE TABLE IF NOT EXISTS member_profiles (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id    TEXT NOT NULL DEFAULT 'default_home',
    member_name  TEXT NOT NULL,
    health_goals TEXT,
    preferences  TEXT,
    taboos       TEXT,
    updated_ts   INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_mp_member ON member_profiles(family_id, member_name);

CREATE TABLE IF NOT EXISTS family_context_events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id     TEXT NOT NULL DEFAULT 'default_home',
    target_member TEXT NOT NULL DEFAULT '全家',
    event_type    TEXT NOT NULL,
    content       TEXT NOT NULL,
    source_chat   TEXT,
    created_ts    INTEGER NOT NULL,
    expire_ts     INTEGER NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS idx_fce_active ON family_context_events(family_id, status, expire_ts);

-- 提案里推荐过的加购菜，只用来做「近 5 天不重样」。不是清单，删了不影响业务。
CREATE TABLE IF NOT EXISTS grocery_plan_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    family_id  TEXT NOT NULL DEFAULT 'default_home',
    item_name  TEXT NOT NULL,
    created_ts INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_gpl_recent ON grocery_plan_log(family_id, created_ts);
"""

_SPLIT = re.compile(r"[、,，;；/\s]+")


def parse_date(text, base_year=None):
    """支持 YYYY-MM-DD / YYYY/M/D / MM-DD，缺年份时按 base_year 补。"""
    if not text:
        return None
    text = str(text).strip().replace("年", "-").replace("月", "-").replace("日", "")
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m-%d", "%m/%d"):
        try:
            dt = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if dt.year < 1970:
            dt = dt.replace(year=base_year or datetime.now().year)
        return dt
    return None


def fmt_date(dt) -> str:
    if dt is None:
        return ""
    if isinstance(dt, str):
        dt = parse_date(dt)
    return dt.strftime("%Y-%m-%d") if dt else ""


class Store:
    """短连接 + WAL：bot 主线程、插件后台线程、WebUI 进程会并发访问同一个库。"""

    def __init__(self, db_path, clock=None):
        self.db_path = Path(db_path)
        self.clock = clock or datetime.now
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as con:
            con.executescript(_SCHEMA)

    def _connect(self):
        con = sqlite3.connect(str(self.db_path), timeout=15, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=15000")
        return con

    def _now(self) -> int:
        return int(self.clock().timestamp())

    # ---------------- TTL ----------------
    def sweep(self, family_id: str) -> None:
        """惰性过期：只改 status 不 DELETE，误过期项还能在 WebUI 复活。"""
        now = self._now()
        with self._lock, self._connect() as con:
            con.execute("UPDATE grocery_items SET status='expired'"
                        " WHERE family_id=? AND status='pending' AND expire_ts<?",
                        (family_id, now))
            con.execute("UPDATE family_context_events SET status='expired'"
                        " WHERE family_id=? AND status='pending' AND expire_ts<?",
                        (family_id, now))

    # ---------------- 缺货清单 ----------------
    def add_item(self, item_name, *, quantity=None, target_date=None, raw_text="",
                 source_member=None, source_chat=None, family_id="default_home",
                 ttl_days=5) -> dict:
        item_name = (item_name or "").strip()
        if not item_name:
            return None
        now_dt = self.clock()
        created = int(now_dt.timestamp())
        target = parse_date(target_date, now_dt.year) if target_date else None
        if target:
            expire = int((target + timedelta(days=2)).timestamp())
        else:
            expire = created + int(ttl_days) * DAY
        with self._lock, self._connect() as con:
            cur = con.execute(
                "INSERT INTO grocery_items (family_id,source_member,source_chat,item_name,"
                "quantity,target_date,raw_text,status,created_ts,expire_ts)"
                " VALUES (?,?,?,?,?,?,?,'pending',?,?)",
                (family_id, source_member, source_chat, item_name,
                 (quantity or "").strip() or None, fmt_date(target),
                 (raw_text or item_name).strip(), created, expire))
            row = con.execute("SELECT * FROM grocery_items WHERE id=?",
                              (cur.lastrowid,)).fetchone()
        return dict(row)

    def active_items(self, family_id="default_home", limit=50) -> list:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM grocery_items WHERE family_id=? AND status='pending'"
                " AND expire_ts>=? ORDER BY target_date IS NULL, target_date, id DESC"
                " LIMIT ?", (family_id, self._now(), limit)).fetchall()
        return [dict(r) for r in rows]

    def set_item_status(self, item_id, status) -> bool:
        with self._lock, self._connect() as con:
            cur = con.execute("UPDATE grocery_items SET status=? WHERE id=?",
                              (status, item_id))
            return cur.rowcount > 0

    def drop_active(self, family_id="default_home", item_name=None) -> int:
        names = [item_name] if item_name else None
        with self._lock, self._connect() as con:
            if names:
                cur = con.execute(
                    "UPDATE grocery_items SET status='removed' WHERE family_id=?"
                    " AND status='pending' AND item_name=?", (family_id, item_name))
            else:
                cur = con.execute("UPDATE grocery_items SET status='removed'"
                                  " WHERE family_id=? AND status='pending'", (family_id,))
            return cur.rowcount

    def find_active(self, item_name, family_id="default_home"):
        with self._connect() as con:
            row = con.execute("SELECT * FROM grocery_items WHERE family_id=?"
                              " AND status='pending' AND item_name=? AND expire_ts>=?"
                              " ORDER BY id DESC LIMIT 1",
                              (family_id, item_name, self._now())).fetchone()
        return dict(row) if row else None

    def renew_item(self, item_id, *, quantity=None, target_date=None, ttl_days=5):
        """同名未过期项：不重复插行，只顺延有效期。created_ts 保留，来源仍是原话。"""
        cur = dict(zip(*[[], []]))
        with self._connect() as con:
            row = con.execute("SELECT * FROM grocery_items WHERE id=?", (item_id,)).fetchone()
            if not row:
                return None
            cur = dict(row)
            now_dt = self.clock()
            target = parse_date(target_date, now_dt.year) if target_date else                 parse_date(cur.get("target_date"), now_dt.year)
            expire = int((target + timedelta(days=2)).timestamp()) if target                 else cur["created_ts"] + int(ttl_days) * DAY
            qty = (quantity or "").strip() or cur.get("quantity")
            with self._lock, self._connect() as con:
                con.execute("UPDATE grocery_items SET quantity=?, target_date=?, expire_ts=?,"
                            " status='pending' WHERE id=?",
                            (qty, fmt_date(target), expire, item_id))
        cur.update({"quantity": qty, "target_date": fmt_date(target), "expire_ts": expire})
        cur["renewed"] = True
        return cur

    # ---------------- 提案去重 ----------------
    def log_plan_items(self, names, family_id="default_home", keep_days=14) -> int:
        """记下这次推荐过的加购菜。同一品名在保留窗口内只留最近一次，表不会长。"""
        now = self._now()
        cut = now - int(keep_days) * DAY
        kept = 0
        with self._lock, self._connect() as con:
            for name in names or []:
                name = (name or "").strip()
                if not name:
                    continue
                con.execute("DELETE FROM grocery_plan_log WHERE family_id=? AND item_name=?"
                            " AND created_ts>=?", (family_id, name, cut))
                con.execute("INSERT INTO grocery_plan_log (family_id,item_name,created_ts)"
                            " VALUES (?,?,?)", (family_id, name, now))
                kept += 1
            con.execute("DELETE FROM grocery_plan_log WHERE created_ts<?", (cut,))
        return kept

    def recent_plan_items(self, family_id="default_home", days=5) -> list:
        """近 N 天推荐过的加购菜名——用来堵「天天推西兰花」的审美疲劳。"""
        cut = self._now() - int(days) * DAY
        with self._connect() as con:
            rows = con.execute("SELECT item_name, MAX(created_ts) AS ts FROM grocery_plan_log"
                               " WHERE family_id=? AND created_ts>=? GROUP BY item_name"
                               " ORDER BY ts DESC", (family_id, cut)).fetchall()
        return [r["item_name"] for r in rows]

    # ---------------- 家庭档案 ----------------
    def profiles(self, family_id="default_home") -> list:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM member_profiles WHERE family_id=?"
                               " ORDER BY member_name<>'全家', member_name",
                               (family_id,)).fetchall()
        return [dict(r) for r in rows]

    def profile(self, member_name, family_id="default_home") -> dict:
        with self._connect() as con:
            row = con.execute("SELECT * FROM member_profiles WHERE family_id=?"
                              " AND member_name=?", (family_id, member_name)).fetchone()
        return dict(row) if row else None

    def upsert_profile(self, member_name, *, health_goals=None, preferences=None,
                       taboos=None, family_id="default_home") -> dict:
        """传 None 的字段保持原值，传空串才是清空。"""
        member_name = (member_name or "全家").strip()
        cur = self.profile(member_name, family_id) or {}
        goals = health_goals if health_goals is not None else cur.get("health_goals")
        prefs = preferences if preferences is not None else cur.get("preferences")
        taboos = taboos if taboos is not None else cur.get("taboos")
        with self._lock, self._connect() as con:
            con.execute(
                "INSERT INTO member_profiles (family_id,member_name,health_goals,"
                " preferences,taboos,updated_ts) VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(family_id,member_name) DO UPDATE SET"
                "  health_goals=excluded.health_goals,"
                "  preferences=excluded.preferences,"
                "  taboos=excluded.taboos, updated_ts=excluded.updated_ts",
                (family_id, member_name, goals, prefs, taboos, self._now()))
        return self.profile(member_name, family_id)

    def taboo_words(self, family_id="default_home") -> list:
        """忌口并集，供输出后置硬校验——prompt 里写"严禁"不可信。"""
        words = []
        for p in self.profiles(family_id):
            for w in _SPLIT.split(p.get("taboos") or ""):
                if w and w not in words:
                    words.append(w)
        return words

    def member_names(self, family_id="default_home") -> list:
        return [p["member_name"] for p in self.profiles(family_id)]

    # ---------------- 近期动态 ----------------
    def add_event(self, target_member, event_type, content, *, source_chat=None,
                  family_id="default_home", ttl_days=7) -> dict:
        content = (content or "").strip()
        if not content:
            return None
        if event_type not in ("health", "diet"):
            event_type = "health"
        created = self._now()
        with self._lock, self._connect() as con:
            cur = con.execute(
                "INSERT INTO family_context_events (family_id,target_member,event_type,"
                "content,source_chat,created_ts,expire_ts,status)"
                " VALUES (?,?,?,?,?,?,?,'pending')",
                (family_id, (target_member or "全家").strip(), event_type, content,
                 source_chat, created, created + int(ttl_days) * DAY))
            row = con.execute("SELECT * FROM family_context_events WHERE id=?",
                              (cur.lastrowid,)).fetchone()
        return dict(row)

    def active_events(self, family_id="default_home", limit=10) -> list:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM family_context_events WHERE family_id=?"
                " AND status='pending' AND expire_ts>=?"
                " ORDER BY created_ts DESC LIMIT ?", (family_id, self._now(), limit)).fetchall()
        return [dict(r) for r in rows]
