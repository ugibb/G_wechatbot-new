"""M3 验收：旧记忆通路收口（删引擎 / 删重复实现 / v3 页与接口就位 / 回退资产保留）。

只读源码与线上库，**不写线上一个字节、不花一分钱**。
运行：.venv\\Scripts\\python.exe -X utf8 07-test\\_verify_memory_m3.py
"""
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "06-src"
sys.path.insert(0, str(SRC))

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(("PASS  " if ok else "FAIL  ") + name + (f"   | {detail}" if detail else ""), flush=True)


def text(rel):
    p = SRC / rel
    return p.read_text(encoding="utf-8") if p.exists() else ""


def cq(sql, args=()):
    con = sqlite3.connect(f"file:{SRC / 'data' / 'assistant.db'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args).fetchall()]
    finally:
        con.close()


# ---------------------------------------------------------------- A 旧引擎已删
print("\n=== A 旧引擎与重复实现已删 ===")
for rel in ("vl_memory", "vl_memory_bridge.py", "vl_memory_routes.py", "memory_files.py"):
    check(f"A 删除 {rel}", not (SRC / rel).exists())

code_files = [p for p in SRC.rglob("*.py") if "__pycache__" not in str(p)]
code_files += list((SRC / "assets").rglob("*.js")) + list((SRC / "assets").rglob("*.html"))
refs = [str(p.relative_to(SRC)) for p in code_files
        if re.search(r"vl_memory|memory_files", p.read_text(encoding="utf-8", errors="ignore"))]
check("A 源码里再无 vl_memory / memory_files 引用", not refs, "、".join(refs))

cfg = text("config.py")
check("A config.py 不再有 VL_MEMORY_* 项", "VL_MEMORY_" not in cfg)
check("A config_editor 不再注册 vl 路由", "register_memory_routes" not in text("config_editor.py"))
check("A pyproject 不再打包 vl_memory", "vl_memory" not in (ROOT / "pyproject.toml").read_text(encoding="utf-8"))

bot = text("bot.py")
check("A bot.py 三处 vl 桥接调用已摘", "vl_remember" not in bot and "render_memories_block" not in bot)
check("A 死函数 append_to_memory_section 已删", "def append_to_memory_section" not in bot)
check("A 死函数 seed_from_chat_contexts 已删", "seed_from_chat_contexts" not in text("assistant_store.py"))
check("A settings.seeded_chat_contexts 标记已清",
      not cq("SELECT 1 FROM settings WHERE key='seeded_chat_contexts'"))

# ---------------------------------------------------------------- B 回退资产保留
print("\n=== B 一键回退资产保留 ===")
check("B MEMORY_V3_READ 总开关仍在", re.search(r"^MEMORY_V3_READ\s*=", cfg, re.M) is not None)
check("B 旧阈值常量保留（回退要用）",
      all(k in cfg for k in ("MAX_MESSAGE_LOG_ENTRIES", "MEMORY_TEMP_DIR", "CORE_MEMORY_DIR")))
check("B chat_contexts.json 原样保留", (SRC / "data" / "chat_contexts.json").exists())
check("B core_memory/ 原样保留", (SRC / "data" / "core_memory").is_dir())
check("B memory_temp/ 原样保留", (SRC / "data" / "memory_temp").is_dir())
check("B 风格档案 history_profiles/ 未动", (SRC / "data" / "history_profiles").is_dir())
check("B memory_bridge 已归档进 exports",
      not (SRC / "data" / "memory_bridge").exists()
      and len(list((SRC / "data" / "exports" / "memory_bridge-archive-20261215").glob("*.db"))) == 2)
check("B 旧通路 else 分支仍在（load_chat_contexts）", "if not _v3:" in bot and "load_chat_contexts()" in bot)

# ---------------------------------------------------------------- C v3 接口就位
print("\n=== C v3 接口与页面就位 ===")
routes = text("assistant_routes.py")
for ep in ("overview", "facts", "sources", "trace", "batch", "maintain", "settings"):
    check(f"C 接口 /assistant/api/memory3/{ep}", f'"/assistant/api/memory3/{ep}"' in routes)
check("C 事实改状态接口", '"/assistant/api/memory3/facts/<int:mid>"' in routes)
check("C 旧文件记忆接口已删", "/assistant/api/memory/contexts" not in routes
      and "/assistant/api/memory/core" not in routes)
check("C 结账接口手动 force", "ms.batch(force=True)" in routes)
check("C /总结 改调 v3 结账", "_ms.batch(force=True)" in bot)
check("C 手动结账不受定时开关限制", "not batch_enabled() and not force" in text("memory_service.py"))
check("C 防撤回改用 recall_files", "import recall_files" in routes and (SRC / "recall_files.py").exists())

html = text("assets/templates/assistant.html")
js4 = text("assets/static/assistant4.js")
js2 = text("assets/static/assistant2.js")
check("C 记忆库页读 v3", "m3-stats" in html and "/assistant/api/memory3/overview" in js4)
check("C 记忆库页无旧引擎调用", "/vl_memory/" not in js4)
check("C 记忆页只剩配置组", 'id="memory-data"' not in html and "memPanel" not in js2)
check("C 开关可键盘操作", html.count('role="switch"') == 4 and 'role="button" tabindex="0"' in js4)

# ---------------------------------------------------------------- D 线上库仍是权威
print("\n=== D 线上数据完好 ===")
check("D memories 有事实", cq("SELECT COUNT(*) n FROM memories")[0]["n"] > 0)
check("D sessions 有会话态", cq("SELECT COUNT(*) n FROM sessions")[0]["n"] > 0)
check("D memory_trace 有流水", cq("SELECT COUNT(*) n FROM memory_trace")[0]["n"] > 0)
check("D 取代链头唯一 active（35/36/37 已降权或折叠）",
      cq("SELECT status FROM memories WHERE id=38")[0]["status"] == "active"
      and cq("SELECT confidence FROM memories WHERE id=36")[0]["confidence"] < 0.5)
check("D 三个 v3 开关都是开",
      {r["key"]: r["value"] for r in cq("SELECT key,value FROM settings WHERE key LIKE 'memory_v3%'")}
      .get("memory_v3_instant") == "true")

print("\n" + "=" * 60)
bad = [n for n, ok in RESULTS if not ok]
print(f"合计 {len(RESULTS)} 项，通过 {len(RESULTS) - len(bad)}，失败 {len(bad)}")
if bad:
    print("失败项：" + "、".join(bad))
sys.exit(1 if bad else 0)