"""记忆批处理手动运行器（首次回填 / 当日最终失败后的补跑入口）。

  .venv\\Scripts\\python.exe -X utf8 06-src/tools/memory_batch_run.py --dry
  .venv\\Scripts\\python.exe -X utf8 06-src/tools/memory_batch_run.py --backfill
  .venv\\Scripts\\python.exe -X utf8 06-src/tools/memory_batch_run.py

--dry 只打印待提炼原料与预估输入量，不调模型。
--backfill 历史回填：按设计文 §6 不额外带上下文。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

import assistant_store as store          # noqa: E402
import memory_service as ms              # noqa: E402

DRY = "--dry" in sys.argv
BACKFILL = "--backfill" in sys.argv
RESET = "--reset" in sys.argv


def reset_products():
    """清除提炼产物以便重跑：只删非 legacy 的 memories（core 迁移条保留）+ 清水位与摘要。"""
    con = store._connect()
    try:
        ids = [r[0] for r in con.execute(
            "SELECT id FROM memories WHERE COALESCE(json_extract(meta,'$.legacy'),0)=0")]
        if ids:
            marks = ",".join("?" * len(ids))
            con.execute(f"DELETE FROM memories_fts WHERE mid IN ({marks})", ids)
            con.execute(f"DELETE FROM memories WHERE id IN ({marks})", ids)
        n = con.execute("UPDATE messages SET extracted_at=0 WHERE extracted_at>0").rowcount
        con.execute("UPDATE sessions SET rolling_summary=NULL, last_summary_ts=0, last_profile_ts=0")
        con.commit()
        print(f"已清除提炼产物：memories {len(ids)} 条 / 水位 {n} 行 / 摘要与画像时标已归零")
    finally:
        con.close()


def main():
    if RESET:
        reset_products()
    con = store._connect()
    try:
        rows = ms._pending(con)
        segs = ms._segments(con, rows, with_context=not BACKFILL)
    finally:
        con.close()
    print(f"待提炼候选 {len(rows)} 行，分 {len(segs)} 次调用", flush=True)
    for s in segs:
        print(f"  keys={s['keys']} 行数={len(s['ids'])} 正文={s['cost']} 字 "
              f"+提示词 {len(ms._PROMPT)} 字", flush=True)
    if DRY:
        for s in segs:
            print("\n--- 输入预览 ---")
            for b in s["blocks"]:
                print(f"\n### {b['key']}")
                print("\n".join(b["lines"]))
        return
    if not rows:
        print("无候选，0 调用。")
        return

    t0 = time.time()
    stats = ms.batch(backfill=BACKFILL)
    print(f"\n耗时 {time.time() - t0:.1f}s  {json.dumps(stats, ensure_ascii=False)}", flush=True)

    con = store._connect()
    try:
        print("\n-- 事实 --")
        for r in con.execute("SELECT id, scope, kind, text, importance, source_ids"
                             " FROM memories WHERE kind<>'core' ORDER BY id"):
            print(f"  [{r['id']}] {r['scope']} {r['kind']} imp={r['importance']} "
                  f"src={r['source_ids']}\n      {r['text']}")
        print("\n-- 画像 --")
        for r in con.execute("SELECT scope, text FROM memories WHERE kind='profile'"):
            print(f"  {r['scope']}: {r['text']}")
        print("\n-- 会话摘要 --")
        for r in con.execute("SELECT chat_key, rolling_summary FROM sessions"
                             " WHERE rolling_summary IS NOT NULL"):
            print(f"  {r['chat_key']}: {r['rolling_summary']}")
        print("\n-- 度量 --")
        for r in con.execute("SELECT kind, attempt, tokens_in, tokens_out, hit, reason"
                             " FROM memory_trace ORDER BY id DESC LIMIT 8"):
            print(f"  {dict(r)}")
        left = con.execute("SELECT COUNT(*) FROM messages WHERE screened_at>0"
                           " AND extracted_at=0").fetchone()[0]
        print(f"\n未回填候选剩余 {left} 行")
    finally:
        con.close()


if __name__ == "__main__":
    main()