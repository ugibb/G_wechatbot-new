"""验证 WebUI 机器人守护链：页面启停与守护线程共用同一份模块状态。"""
import datetime
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

import psutil

ROOT = str(Path(__file__).resolve().parents[1])
W = ROOT + r"\05-log\logs\webui.log"
B = ROOT + r"\05-log\logs\bot.log"
DB = ROOT + r"\06-src\data\assistant.db"
BASE = "http://127.0.0.1:5000"
SELF_CHAIN = {a.pid for a in psutil.Process().parents()} | {psutil.Process().pid}
results = []


def log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)


def post(path, payload=None):
    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(BASE + path, data=data,
                                headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=120).read().decode())


def bot_procs():
    """返回 [(外壳PID, 解释器PID, 外壳起始时间)]，只认真正的 bot.py 进程。"""
    out = []
    for p in psutil.process_iter():
        try:
            if p.pid in SELF_CHAIN or p.ppid() in SELF_CHAIN:
                continue
            if not any(a.lower().endswith("bot.py") for a in p.cmdline()):
                continue
            if ".venv" not in p.exe().lower():
                continue
            kids = [c.pid for c in p.children()]
            out.append((p.pid, kids[0] if kids else None,
                        datetime.datetime.fromtimestamp(p.create_time()).strftime("%H:%M:%S")))
        except Exception:
            pass
    return out


def count(path, pat):
    with open(path, "rb") as f:
        return f.read().decode("utf-8", "replace").count(pat)


def heartbeat():
    r = sqlite3.connect(DB).execute(
        'select pid, datetime(ts,"unixepoch","localtime") from heartbeat order by id desc limit 1').fetchone()
    return r


def wait_bot(timeout=90):
    end = time.time() + timeout
    while time.time() < end:
        procs = bot_procs()
        if procs and procs[0][1]:
            hb = heartbeat()
            if hb[0] == procs[0][1]:
                return procs[0], hb
        time.sleep(2)
    return None, heartbeat()


def check(name, ok, detail=""):
    results.append((name, ok))
    log(("PASS  " if ok else "FAIL  ") + name + ("  " + detail if detail else ""))


# ---- 前置 ----
log("当前 bot:", bot_procs(), "| 心跳:", heartbeat())

# ---- A/B: 页面启动，守护线程应认识这个进程 ----
log("步骤 A 页面启动 bot")
post("/assistant/api/bot/start")
started, hb = wait_bot()
check("A 页面启动后有存活实例并通过心跳", bool(started), f"{started} 心跳{hb}")

# ---- C: 硬杀解释器，守护线程应自动拉起 ----
log("步骤 C 模拟崩溃")
before = (count(W, "检测到 bot 进程意外退出"), count(B, "同一目录下已有一个机器人进程在运行"))
old_interp = started[1]
psutil.Process(old_interp).kill()
pulled, hb2 = wait_bot(timeout=90)
after_c = (count(W, "检测到 bot 进程意外退出"), count(B, "同一目录下已有一个机器人进程在运行"))
check("C1 守护线程检测到意外退出并拉起", after_c[0] - before[0] >= 1, f"+{after_c[0]-before[0]}")
check("C2 拉起后仍是单实例", bool(pulled) and len(bot_procs()) == 1, str(bot_procs()))
check("C3 拉起未触发单实例冲突", after_c[1] - before[1] == 0, f"+{after_c[1]-before[1]}")
check("C4 新实例心跳正常", bool(pulled) and hb2[0] == pulled[1], f"{pulled} 心跳{hb2}")

# ---- D: 页面重启，不应再出现误判与重复进程 ----
log("步骤 D 页面重启")
before = (count(W, "检测到 bot 进程意外退出"), count(B, "同一目录下已有一个机器人进程在运行"))
post("/assistant/api/bot/restart")
time.sleep(80)
after_d = (count(W, "检测到 bot 进程意外退出"), count(B, "同一目录下已有一个机器人进程在运行"))
procs = bot_procs()
hb3 = heartbeat()
check("D1 重启不误判为意外退出", after_d[0] - before[0] == 0, f"+{after_d[0]-before[0]}")
check("D2 重启不产生抢锁重复进程", after_d[1] - before[1] == 0, f"+{after_d[1]-before[1]}")
check("D3 重启后单实例且心跳新鲜", len(procs) == 1 and procs[0][1] == hb3[0], f"{procs} 心跳{hb3}")

# ---- E: 页面停止，守护线程不得拉起 ----
log("步骤 E 页面停止")
before = count(W, "检测到 bot 进程意外退出")
post("/assistant/api/bot/stop")
time.sleep(70)
check("E1 停止后无残留实例", len(bot_procs()) == 0, str(bot_procs()))
check("E2 手动停止不被当成意外退出", count(W, "检测到 bot 进程意外退出") - before == 0, "")

# ---- F: 收尾恢复运行 ----
log("步骤 F 恢复运行")
post("/assistant/api/bot/start")
final, hb4 = wait_bot()
check("F 机器人已恢复", bool(final), f"{final} 心跳{hb4}")

bad = [n for n, ok in results if not ok]
log("=" * 46)
log(f"结果: {len(results) - len(bad)}/{len(results)} 通过", ("| 失败: " + ", ".join(bad)) if bad else "")
sys.exit(1 if bad else 0)
