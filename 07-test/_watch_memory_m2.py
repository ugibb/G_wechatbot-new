"""M2 线上观察窗（只读）：等真实流量，打印切读/即时通道/旧文件停写的证据。

  .venv\\Scripts\\python.exe -X utf8 07-test/_watch_memory_m2.py [分钟]

只以 mode=ro 打开线上库，绝不写入。到期打印 EXPIRED，可续跑。
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "06-src" / "data" / "assistant.db"
LOG = ROOT / "05-log" / "logs" / "memory_m2_watch.log"
MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 30.0
OLD = [ROOT / "06-src" / "data" / "chat_contexts.json"] + sorted(
    (ROOT / "06-src" / "data" / "memory_temp").glob("*_log.txt"))


def ro():
    c = sqlite3.connect(f"file:{LIVE}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def q(sql, args=()):
    c = ro()
    try:
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


def emit(line):
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def stamp(p):
    try:
        s = p.stat()
        return f"{p.name}={s.st_size}B@{time.strftime('%H:%M:%S', time.localtime(s.st_mtime))}"
    except OSError:
        return f"{p.name}=missing"


base_msg = q("SELECT COALESCE(MAX(id),0) m FROM messages")[0]["m"]
base_trace = q("SELECT COALESCE(MAX(id),0) m FROM memory_trace")[0]["m"]
base_mem = q("SELECT COALESCE(MAX(id),0) m FROM memories")[0]["m"]
emit(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] M2 WATCH START "
     f"msg={base_msg} trace={base_trace} mem={base_mem} window={MINUTES}min")
emit("  旧文件基线: " + " | ".join(stamp(p) for p in OLD))

deadline = time.time() + MINUTES * 60
seen_msg, seen_trace, seen_mem = base_msg, base_trace, base_mem
while time.time() < deadline:
    time.sleep(5)
    try:
        for r in q("SELECT * FROM messages WHERE id>? ORDER BY id", (seen_msg,)):
            seen_msg = r["id"]
            emit(f"  MSG [{r['id']}] {r['direction']} {r['chat_name']} "
                 f"screened={r['screened_at']} extracted={r['extracted_at']} "
                 f"wxid={r['chat_wxid']} :: {str(r['content'])[:70]}")
        for r in q("SELECT * FROM memory_trace WHERE id>? ORDER BY id", (seen_trace,)):
            seen_trace = r["id"]
            emit(f"  TRACE [{r['id']}] {r['kind']} key={r['chat_key']} hit={r['hit']} "
                 f"in={r['tokens_in']} out={r['tokens_out']} ids={r['memory_ids']} "
                 f"reason={r['reason']}")
        for r in q("SELECT * FROM memories WHERE id>? ORDER BY id", (seen_mem,)):
            seen_mem = r["id"]
            emit(f"  MEM [{r['id']}] {r['kind']} {r['scope']} sup={r['supersedes']} "
                 f"conf={r['confidence']} exp={r['expires_ts']} src={r['source_ids']} "
                 f":: {r['text'][:80]}")
    except sqlite3.Error as e:
        emit(f"  (读取异常，继续观察) {e}")

emit(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] EXPIRED 观察窗到期，可续跑")
emit("  旧文件收尾: " + " | ".join(stamp(p) for p in OLD))
emit("  停写判据: 上面两行的 size@mtime 完全一致即证明 chat_contexts / memory_temp 未再被写")