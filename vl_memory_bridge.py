"""检索式记忆桥接：给 bot.py 和 WebUI 用的统一入口。

引擎已经平移进本项目的 vl_memory/ 包，不再依赖任何外部目录。
库路径、开关、注入条数都读 config.py（VL_MEMORY_*），改完最多 5 秒生效，不用重启。
所有对外函数都静默容错——记忆挂了不能影响聊天。
"""
from __future__ import annotations

import ast
import re
import time
from datetime import datetime
from pathlib import Path

from vl_memory import forgetting
from vl_memory.store import MemoryStore

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.py"

DEFAULTS = {
    "VL_MEMORY_ENABLED": True,      # 是否把聊天写进检索式记忆库
    "VL_MEMORY_DIR": "data/memory_bridge",  # 记忆库目录，相对项目根或绝对路径
    "VL_MEMORY_INJECT": False,      # 回复时是否用检索结果替换提示词里的「## 记忆片段」
    "VL_MEMORY_TOPK": 5,            # 注入时取几条
}

_conf_cache: tuple[float, dict] = (0.0, {})
_STORES: dict[str, MemoryStore] = {}
_MAX_STORES = 32


def _conf() -> dict:
    """轻量读 config.py，带 5 秒缓存；读不到就用默认值。"""
    global _conf_cache
    now = time.time()
    if now - _conf_cache[0] < 5 and _conf_cache[1]:
        return _conf_cache[1]
    values = dict(DEFAULTS)
    try:
        text = CONFIG_PATH.read_text(encoding="utf-8")
        for key, default in DEFAULTS.items():
            m = re.search(rf"^{key}\s*=\s*(.+?)\s*(#.*)?$", text, re.M)
            if not m:
                continue
            try:
                parsed = ast.literal_eval(m.group(1))
            except (ValueError, SyntaxError):
                continue
            if isinstance(default, bool) and not isinstance(parsed, bool):
                continue
            if isinstance(default, int) and not isinstance(default, bool) and not isinstance(parsed, int):
                continue
            if isinstance(default, str) and not isinstance(parsed, str):
                continue
            values[key] = parsed
    except OSError:
        pass
    _conf_cache = (now, values)
    return values


def refresh_config() -> None:
    """config.py 被写过就把缓存丢掉，下一次调用立刻用新值。"""
    global _conf_cache
    _conf_cache = (0.0, {})


def data_dir() -> Path:
    raw = str(_conf().get("VL_MEMORY_DIR") or DEFAULTS["VL_MEMORY_DIR"]).strip() or DEFAULTS["VL_MEMORY_DIR"]
    path = Path(raw)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def enabled() -> bool:
    return bool(_conf().get("VL_MEMORY_ENABLED", True))


def inject_enabled() -> bool:
    return enabled() and bool(_conf().get("VL_MEMORY_INJECT", False))


def topk(default: int = 5) -> int:
    try:
        value = int(_conf().get("VL_MEMORY_TOPK", default))
    except (TypeError, ValueError):
        return default
    return max(1, min(20, value))


def _key(user_id: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in str(user_id or ""))[:30]


def get_store(user_id: str) -> MemoryStore:
    """每个用户一个独立记忆库。"""
    return open_db(_key(user_id) + ".db")


def open_db(db_name: str) -> MemoryStore:
    """按库文件名打开（页面用），库名不许带路径。"""
    name = str(db_name or "").strip()
    if not name.endswith(".db") or "/" in name or "\\" in name or ".." in name:
        raise ValueError("非法库名")
    path = data_dir() / name
    store = _STORES.get(str(path))
    if store is None:
        if len(_STORES) >= _MAX_STORES:
            for old in list(_STORES)[:4]:
                try:
                    _STORES.pop(old).close()
                except Exception:
                    pass
        path.parent.mkdir(parents=True, exist_ok=True)
        store = MemoryStore(db_path=path)
        _STORES[str(path)] = store
    return store


def remember(user_id: str, text: str, kind: str = "chat",
             importance: float = 4.0, key: int = 1) -> None:
    """记一条消息/事件。key: 0 琐事 1 普通 2 重要 3 终身留痕。失败静默（不影响聊天主流程）。"""
    if not enabled():
        return
    try:
        get_store(user_id).add(kind, text, importance=importance, key=key)
    except Exception:
        pass


def recall_scored(user_id: str, query: str, top_k: int = 0) -> list[dict]:
    """检索相关记忆（BM25 + 遗忘曲线加权），带保留度。"""
    try:
        return hits_of(get_store(user_id), query, top_k or topk())
    except Exception:
        return []


def render_memories_block(user_id: str, query: str, top_k: int | None = None) -> str:
    """渲染成 wechatbot-new 的记忆片段格式——替换它的全量 50 条塞 prompt。"""
    if not inject_enabled():
        return ""
    hits = recall_scored(user_id, query, top_k or topk())
    if not hits:
        return ""
    lines = []
    for h in hits:
        blur = "（有点模糊）" if h["retention"] < 0.5 else ""
        when = datetime.fromtimestamp(h["ts"]).strftime("%Y-%m-%d") if h.get("ts") else datetime.now().strftime("%Y-%m-%d")
        lines.append(f"## 记忆片段 [{when}]\n"
                     f"**保留度**: {h['retention']}\n"
                     f"**摘要**: {blur}{h['text']}\n\n")
    return "".join(lines)


def list_users() -> list[dict]:
    """扫目录列出所有记忆库（页面用）。"""
    root = data_dir()
    out = []
    if not root.exists():
        return out
    for db in sorted(root.glob("*.db")):
        try:
            store = open_db(db.name)
            rows = store.rows(limit=2000)
        except Exception:
            continue
        kinds: dict[str, int] = {}
        keys: dict[int, int] = {}
        for r in rows:
            kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
            keys[int(r.get("mem_key") or 0)] = keys.get(int(r.get("mem_key") or 0), 0) + 1
        last = max((r["ts"] for r in rows), default=0)
        out.append({
            "user": db.stem.replace("_", " ") if db.stem.count("_") <= 2 else db.stem,
            "db": db.name,
            "total": len(rows),
            "kinds": kinds,
            "key3": keys.get(3, 0),
            "last": datetime.fromtimestamp(last).strftime("%m-%d %H:%M") if last else "-",
        })
    return out


def delete_memory(user_id: str, node_id: int) -> bool:
    try:
        return get_store(user_id).delete(node_id)
    except Exception:
        return False


def hits_of(store: MemoryStore, query: str, top_k: int) -> list[dict]:
    out = []
    for n, s in store.retrieve(query, top_k=top_k):
        out.append({"id": n["id"], "text": n["text"], "kind": n["kind"],
                    "ts": n.get("ts") or 0, "key": n.get("mem_key", 0),
                    "importance": n.get("importance", 3.0),
                    "access": n.get("access_count", 0),
                    "retention": round(n.get("retention", 1.0), 2),
                    "score": round(s, 4)})
    return out


def search_db(db_name: str, query: str, top_k: int = 8) -> list[dict]:
    """页面检索：直接按库名。"""
    try:
        return hits_of(open_db(db_name), query, top_k)
    except Exception:
        return []


def memories_db(db_name: str, limit: int = 200) -> list[dict]:
    try:
        store = open_db(db_name)
    except Exception:
        return []
    now = time.time()
    items = []
    for r in store.rows(limit=limit):
        ret = forgetting.retention(r.get("mem_key", 0), r.get("ts") or 0,
                                   r.get("importance", 3.0), r.get("access_count", 0),
                                   r.get("poignancy", 0.0), now=now)
        items.append({"id": r["id"], "kind": r["kind"], "text": r["text"],
                      "importance": r.get("importance", 3.0), "key": r.get("mem_key", 0),
                      "access": r.get("access_count", 0), "ts": r.get("ts") or 0,
                      "retention": round(ret, 2)})
    return items


def delete_db(db_name: str, node_id: int) -> bool:
    try:
        return open_db(db_name).delete(node_id)
    except Exception:
        return False


def add_db(db_name: str, text: str, importance: float = 8.0, key: int = 3) -> int:
    """上帝之手写入，返回记忆 id；失败返回 0。"""
    try:
        return open_db(db_name).add("thought", text, importance=importance, key=key)
    except Exception:
        return 0
