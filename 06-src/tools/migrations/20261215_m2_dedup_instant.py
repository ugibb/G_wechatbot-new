"""M2 收尾：折叠即时通道双触发产出的重复记忆条（设计文 v3 §18.6）。

默认 dry-run，加 --apply 才写。只改 status/meta，不删行，原值记回滚日志。

  .venv\\Scripts\\python.exe -X utf8 06-src/tools/migrations/20261215_m2_dedup_instant.py
  .venv\\Scripts\\python.exe -X utf8 06-src/tools/migrations/20261215_m2_dedup_instant.py --apply

判重口径：同 scope + kind + text + supersedes 且 status='active' 的行视为同一条，
保留最小 id，其余置 status='folded' + meta.dup_of=<保留的 id>。
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "06-src"))

import assistant_store as store  # noqa: E402

DATA = ROOT / "06-src" / "data"
LOGDIR = ROOT / "05-log" / "logs"
STAMP = time.strftime("%Y%m%d-%H%M%S")
APPLY = "--apply" in sys.argv


def say(msg):
    print(msg, flush=True)


def plan(con):
    rows = [dict(r) for r in con.execute(
        "SELECT id, scope, kind, text, supersedes, status, meta FROM memories"
        " WHERE status='active' ORDER BY id")]
    seen, dups = {}, []
    for r in rows:
        sig = (r["scope"], r["kind"], r["text"], r["supersedes"])
        if sig in seen:
            r["dup_of"] = seen[sig]
            dups.append(r)
        else:
            seen[sig] = r["id"]
    return dups


def main():
    say(f"== M2 重复条折叠 {'APPLY' if APPLY else 'DRY-RUN'} {STAMP} ==")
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
        dups = plan(con)
        for d in dups:
            say(f"  id={d['id']} → folded, dup_of={d['dup_of']} "
                f"{d['scope']} {d['kind']} sup={d['supersedes']} :: {d['text']}")
        say(f"  合计 {len(dups)} 条")
        if APPLY and dups:
            rollback = []
            now = int(time.time())
            for d in dups:
                meta = json.loads(d["meta"] or "{}")
                rollback.append({"id": d["id"], "status": d["status"], "meta": d["meta"],
                                 "updated_ts": con.execute(
                                     "SELECT updated_ts FROM memories WHERE id=?",
                                     (d["id"],)).fetchone()["updated_ts"]})
                meta["dup_of"] = d["dup_of"]
                con.execute(
                    "UPDATE memories SET status='folded', meta=?, updated_ts=? WHERE id=?",
                    (json.dumps(meta, ensure_ascii=False), now, d["id"]))
            con.commit()
            rp = LOGDIR / f"m2_dedup_{STAMP}.json"
            rp.write_text(json.dumps({"stamp": STAMP, "folded": rollback},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
            say(f"回滚记录：{rp}")
            say("已提交。回滚方式：按 json 里的 status/meta/updated_ts 逐行写回。")
        elif not dups:
            say("无重复条，未写任何数据。")
        else:
            say("\ndry-run 结束，未写任何数据。加 --apply 执行。")
    finally:
        con.close()


if __name__ == "__main__":
    main()