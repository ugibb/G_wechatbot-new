"""M0 线上双写观察窗：只读盯 assistant.db，新消息到达即取证。

用法：.venv\\Scripts\\python.exe -X utf8 07-test\\_watch_memory_live.py [分钟数=110]
到期打印 EXPIRED 便于续跑；取证同时追加到 05-log/logs/memory_m0_watch.log（跨续跑留存）。
全程只读连接，不写业务库。
"""
import json
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "06-src" / "data" / "assistant.db"
LOG = ROOT / "05-log" / "logs" / "memory_m0_watch.log"
MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 110.0
SETTLE = 20          # 命中后等机器人回复落库，凑齐一轮 in+out


def ro():
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def emit(text):
    print(text, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(text + "\n")


def snapshot(base):
    c = ro()
    try:
        rows = [dict(r) for r in c.execute(
            "SELECT id,ts,chat_name,chat_type,direction,msg_type,chat_wxid,"
            "screened_at,extracted_at,meta,substr(content,1,80) content"
            " FROM messages WHERE id>? ORDER BY id", (base,))]
        sess = [dict(r) for r in c.execute("SELECT * FROM sessions ORDER BY chat_key")]
        tr = [dict(r) for r in c.execute(
            "SELECT kind,COUNT(*) n FROM memory_trace GROUP BY kind")]
        tot = c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        scr = c.execute("SELECT COUNT(*) FROM messages WHERE screened_at>0").fetchone()[0]
        wx = c.execute("SELECT COUNT(*) FROM messages WHERE chat_wxid<>''").fetchone()[0]
        return rows, sess, tr, tot, scr, wx
    finally:
        c.close()


def main():
    c = ro()
    base = c.execute("SELECT MAX(id) FROM messages").fetchone()[0] or 0
    c.close()
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    emit(f"[{started}] WATCH START base_id={base} window={MINUTES}min")
    deadline = time.time() + MINUTES * 60
    while time.time() < deadline:
        c = ro()
        mx = c.execute("SELECT MAX(id) FROM messages").fetchone()[0] or 0
        c.close()
        if mx > base:
            time.sleep(SETTLE)
            rows, sess, tr, tot, scr, wx = snapshot(base)
            emit(f"[{datetime.now().strftime('%H:%M:%S')}] === NEW MESSAGES ===")
            emit(json.dumps(rows, ensure_ascii=False, indent=1))
            emit("SESSIONS: " + json.dumps(sess, ensure_ascii=False))
            emit("TRACE: " + json.dumps(tr, ensure_ascii=False))
            emit(f"TOTALS messages={tot} screened>0={scr} chat_wxid_filled={wx}")
            # 取实际报告过的最大 id：settle 期间新到的行已包含在内，
            # 用探测时的 mx 会让下一轮把同一批行再报一遍
            base = max([r["id"] for r in rows] + [mx])
        time.sleep(5)
    emit(f"[{datetime.now().strftime('%H:%M:%S')}] WATCH EXPIRED base_id={base} "
         f"— 续跑：python -X utf8 07-test/_watch_memory_live.py")


if __name__ == "__main__":
    main()