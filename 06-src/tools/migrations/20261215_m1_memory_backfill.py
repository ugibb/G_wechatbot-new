"""M1 回填与数据修正（设计文 v3 §10 M1）。默认 dry-run，加 --apply 才写。

用法：
  .venv\\Scripts\\python.exe -X utf8 06-src/tools/migrations/20261215_m1_memory_backfill.py
  .venv\\Scripts\\python.exe -X utf8 06-src/tools/migrations/20261215_m1_memory_backfill.py --apply

做五件事，全部可回滚（原值写 05-log/logs/m1_migration_<ts>.json）：
 1. 群/私误标行修正 chat_type，并标 messages.meta.legacy_seed=1（seed 行不作提炼原料）
 2. 按 id 顺序重放 observe：回填 chat_wxid、重打筛选水位、重建 sessions
 3. out 方向微信回显拆句标 meta.echo_split=1（合并全文更完整，保留合并行）
 4. core_memory/*.json 全迁为 memories(kind='core')
 5. memory_bridge/*.db 节点导出到 data/exports/（弃用由 VL_MEMORY_ENABLED=False 收口）
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

SRC = Path(__file__).resolve().parents[2]
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

import assistant_store as store          # noqa: E402
import memory_service as ms              # noqa: E402

DATA = SRC / "data"
EXPORTS = DATA / "exports"
LOGDIR = ROOT / "05-log" / "logs"
APPLY = "--apply" in sys.argv
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S")
ROLLBACK: dict = {"stamp": STAMP, "chat_type_fix": [], "echo_split": [], "core_imported": []}


def say(s=""):
    print(s, flush=True)


def rows(con, sql, args=()):
    return [dict(r) for r in con.execute(sql, args).fetchall()]


def meta_of(row) -> dict:
    try:
        return json.loads(row.get("meta") or "{}")
    except (TypeError, ValueError):
        return {}


def put_meta(con, mid, meta):
    con.execute("UPDATE messages SET meta=? WHERE id=?",
                (json.dumps(meta, ensure_ascii=False), mid))


# ---------------------------------------------------------------- 1 误标修正
def plan_type_fix(con):
    contacts = {r["chat_name"]: r for r in rows(con, "SELECT * FROM contacts")}
    out = []
    for r in rows(con, "SELECT * FROM messages ORDER BY id"):
        c = contacts.get(r["chat_name"])
        if not c or not c["wxid"]:
            continue
        want = "group" if str(c["wxid"]).endswith("@chatroom") else "private"
        if r["chat_type"] == want:
            continue
        out.append({"id": r["id"], "chat_name": r["chat_name"], "was": r["chat_type"],
                    "now": want, "sender": r["sender"], "meta_was": r["meta"],
                    "content": r["content"][:40]})
    return out


def apply_type_fix(con, plan):
    for p in plan:
        con.execute("UPDATE messages SET chat_type=? WHERE id=?", (p["now"], p["id"]))
        row = rows(con, "SELECT meta FROM messages WHERE id=?", (p["id"],))[0]
        meta = meta_of(row)
        meta["legacy_seed"] = 1
        put_meta(con, p["id"], meta)
        ROLLBACK["chat_type_fix"].append(p)
    con.commit()


# ---------------------------------------------------------------- 3 回显拆句
def plan_echo_split(con):
    """判据不依赖昵称：短 out 行若等于其后某条多句合并 out 行的一句，则为微信回显。

    实测回显先到、record_outgoing 的合并行后到（id 332/333/335 → 336）。
    合并行更完整（341 有 4 句而回显只到 340 的 3 句），故保留合并行。
    """
    out = []
    chats = rows(con, "SELECT DISTINCT chat_name, chat_type FROM messages")
    for ch in chats:
        seq = rows(con, "SELECT id, ts, content, meta FROM messages"
                        " WHERE chat_name=? AND chat_type=? AND direction='out' ORDER BY id",
                   (ch["chat_name"], ch["chat_type"]))
        for i, a in enumerate(seq):
            text = (a["content"] or "").strip()
            if not text or "\n" in text:
                continue
            if meta_of(a).get("echo_split"):
                continue
            for b in seq[i + 1:i + 13]:
                if int(b["ts"]) - int(a["ts"]) > 180:
                    break
                parts = [p.strip() for p in (b["content"] or "").split("\n") if p.strip()]
                if len(parts) >= 2 and text in parts:
                    out.append({"id": a["id"], "combined_id": b["id"],
                                "chat_name": ch["chat_name"], "content": text[:40]})
                    break
    return out


def apply_echo_split(con, plan):
    for p in plan:
        row = rows(con, "SELECT meta FROM messages WHERE id=?", (p["id"],))[0]
        meta = meta_of(row)
        meta["echo_split"] = 1
        meta["echo_of"] = p["combined_id"]
        put_meta(con, p["id"], meta)
        ROLLBACK["echo_split"].append(p["id"])
    con.commit()


# ---------------------------------------------------------------- 4 core_memory
def parse_ts(s: str) -> int:
    for fmt in ("%Y-%m-%d %A %H:%M", "%Y-%m-%d %H:%M"):
        try:
            return int(datetime.strptime(str(s).strip(), fmt).timestamp())
        except ValueError:
            continue
    return 0


def plan_core(con):
    contacts = {r["chat_name"]: r for r in rows(con, "SELECT * FROM contacts")}
    plan = []
    for p in sorted((DATA / "core_memory").glob("*_core_memory.json")):
        chat_name = p.name.split("_")[0]
        c = contacts.get(chat_name) or {}
        wxid = str(c.get("wxid") or "")
        ctype = "group" if wxid.endswith("@chatroom") else "private"
        key = ms.chat_key_of(chat_name, ctype, wxid)
        try:
            items = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            say(f"  !! {p.name} 解析失败：{e}")
            continue
        prev_ts = 0
        for it in items if isinstance(items, list) else []:
            ts = parse_ts(it.get("timestamp"))
            text = str(it.get("summary") or "").strip()
            if not text:
                continue
            src = [r["id"] for r in rows(
                con, "SELECT id FROM messages WHERE chat_name=? AND chat_type=?"
                     " AND ts>? AND ts<=? ORDER BY id LIMIT 50",
                (chat_name, ctype, prev_ts, ts or int(time.time())))]
            plan.append({"file": p.name, "chat_name": chat_name, "scope": key,
                         "text": text, "importance": float(it.get("importance") or 3),
                         "ts": ts, "timestamp_raw": it.get("timestamp"),
                         "source_ids": src})
            if ts:
                prev_ts = ts
    return plan


def apply_core(con, plan):
    for p in plan:
        dup = rows(con, "SELECT id FROM memories WHERE scope=? AND kind='core' AND text=?",
                   (p["scope"], p["text"]))
        if dup:
            say(f"  跳过已存在：{p['chat_name']} {p['timestamp_raw']}")
            continue
        now = int(time.time())
        created = p["ts"] or now
        meta = {"legacy": 1, "origin": "core_memory", "file": p["file"],
                "timestamp_raw": p["timestamp_raw"], "align": "time_range"}
        cur = con.execute(
            "INSERT INTO memories (scope,kind,text,confidence,importance,use_count,pinned,"
            "status,created_ts,updated_ts,supersedes,expires_ts,source_ids,meta)"
            " VALUES (?,?,?,?,?,0,0,'active',?,?,NULL,NULL,?,?)",
            (p["scope"], "core", p["text"], 0.8, p["importance"], created, created,
             json.dumps(p["source_ids"]), json.dumps(meta, ensure_ascii=False)))
        mid = int(cur.lastrowid)
        con.execute("INSERT INTO memories_fts (mid, grams) VALUES (?,?)",
                    (mid, ms.grams(p["text"])))
        ROLLBACK["core_imported"].append(mid)
    con.commit()


# ---------------------------------------------------------------- 5 bridge 导出
def export_bridge():
    EXPORTS.mkdir(parents=True, exist_ok=True)
    total = 0
    for p in sorted((DATA / "memory_bridge").glob("*.db")):
        src = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        src.row_factory = sqlite3.Row
        nodes = [dict(r) for r in src.execute("SELECT * FROM nodes ORDER BY id")]
        src.close()
        dst = EXPORTS / f"memory_bridge-{p.stem}-{STAMP}.json"
        if APPLY:
            dst.write_text(json.dumps({"source": p.name, "exported_at": STAMP,
                                       "count": len(nodes), "nodes": nodes},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
        total += len(nodes)
        say(f"  {p.name}: {len(nodes)} 节点 -> {dst.name}")
    return total


# ---------------------------------------------------------------- main
def main():
    say(f"== M1 回填 {'APPLY' if APPLY else 'DRY-RUN'} {STAMP} ==")
    if APPLY:
        LOGDIR.mkdir(parents=True, exist_ok=True)
        bak = DATA / f"assistant.db.bak-{STAMP}"
        src = sqlite3.connect(f"file:{store.DB_PATH}?mode=ro", uri=True)
        dst = sqlite3.connect(str(bak))
        src.backup(dst)
        dst.close()
        src.close()
        say(f"备份：{bak.name} {bak.stat().st_size}B")

    con = store._connect()
    try:
        say("\n-- 1 群/私误标行 --")
        tf = plan_type_fix(con)
        for p in tf:
            say(f"  id={p['id']:4} {p['chat_name']} {p['was']}->{p['now']} "
                f"sender={p['sender']!r} {p['content']!r}")
        say(f"  合计 {len(tf)} 行" + ("（sender 非空的行请人工复核）"
                                     if any(p["sender"] for p in tf) else "（sender 全空，seed 行）"))
        if APPLY:
            apply_type_fix(con, tf)

        say("\n-- 3 out 回显拆句 --")
        es = plan_echo_split(con)
        for p in es:
            say(f"  id={p['id']:4} 合并行 {p['combined_id']:4} {p['chat_name']} {p['content']!r}")
        say(f"  合计 {len(es)} 行")
        if APPLY:
            apply_echo_split(con, es)

        say("\n-- 4 core_memory 迁移 --")
        cp = plan_core(con)
        for p in cp:
            say(f"  {p['chat_name']:8} {p['timestamp_raw']:28} imp={p['importance']} "
                f"{len(p['text'])}字 source_ids={len(p['source_ids'])}条 scope={p['scope']}")
        say(f"  合计 {len(cp)} 条")
        if APPLY:
            apply_core(con, cp)
    finally:
        con.close()

    say("\n-- 2 重放 observe（回填 chat_wxid / 水位 / sessions）--")
    con = store._connect()
    ids = [r["id"] for r in rows(con, "SELECT id FROM messages ORDER BY id")]
    con.close()
    if APPLY:
        for mid in ids:
            ms.observe(mid)
        say(f"  已重放 {len(ids)} 行")
    else:
        say(f"  待重放 {len(ids)} 行（dry-run 不写）")

    say("\n-- 5 memory_bridge 导出 --")
    n = export_bridge()
    say(f"  合计 {n} 节点")

    if APPLY:
        rp = LOGDIR / f"m1_migration_{STAMP}.json"
        rp.write_text(json.dumps(ROLLBACK, ensure_ascii=False, indent=1), encoding="utf-8")
        say(f"\n回滚记录：{rp}")
        con = store._connect()
        try:
            say("\n-- 结果 --")
            for sql in ("SELECT COUNT(*) c FROM messages WHERE chat_wxid<>''",
                        "SELECT COUNT(*) c FROM messages WHERE screened_at>0",
                        "SELECT COUNT(*) c FROM messages WHERE extracted_at>0",
                        "SELECT COUNT(*) c FROM memories",
                        "SELECT COUNT(*) c FROM sessions",
                        "SELECT COUNT(*) c FROM messages WHERE json_extract(meta,'$.echo_split')=1",
                        "SELECT COUNT(*) c FROM messages WHERE json_extract(meta,'$.legacy_seed')=1"):
                say(f"  {sql.split('FROM')[1].strip():60} = "
                    f"{con.execute(sql).fetchone()[0]}")
            for r in rows(con, "SELECT chat_key, window_from_id, last_ts FROM sessions"):
                say(f"  session {r['chat_key']:44} window_from={r['window_from_id']}")
        finally:
            con.close()
    else:
        say("\ndry-run 结束，未写任何数据。加 --apply 执行。")


if __name__ == "__main__":
    main()