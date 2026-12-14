# -*- coding: utf-8 -*-
"""临时上下文（chat_contexts.json）与核心记忆（CoreMemory/*.json）的读写。

两边都是机器人自己在用的文件：bot.py 每次调用模型前会重新加载 chat_contexts.json，
所以从助手改完，下一条消息就生效；核心记忆同样按需读取，不需要重启。
"""

import json
import os
import shutil
import sqlite3
import time

from filelock import FileLock

ROOT = os.path.dirname(os.path.abspath(__file__))
CONTEXTS_FILE = os.path.join(ROOT, "chat_contexts.json")
CONTEXTS_LOCK = CONTEXTS_FILE + ".lock"
CORE_SUFFIX = "_core_memory.json"


def core_dir() -> str:
    """核心记忆目录跟随 config.py 的 CORE_MEMORY_DIR（相对路径按程序根目录算）。"""
    name = "CoreMemory"
    try:
        import config_editor

        name = str(config_editor.parse_config().get("CORE_MEMORY_DIR") or "CoreMemory")
    except Exception:
        pass
    return name if os.path.isabs(name) else os.path.join(ROOT, name)


def _safe(name: str) -> bool:
    return bool(name) and not any(c in name for c in '\\/:*?"<>|') and ".." not in name


# ---------------------------------------------------------------- 临时上下文

def context_users() -> list:
    if not os.path.exists(CONTEXTS_FILE):
        return []
    data = _read_json(CONTEXTS_FILE, {})
    if not isinstance(data, dict):
        return []
    rows = []
    for name, msgs in data.items():
        if not isinstance(msgs, list) or not msgs:
            continue
        rows.append({"name": name, "count": len(msgs), "updated": _mtime(CONTEXTS_FILE)})
    rows.sort(key=lambda r: (-r["count"], r["name"]))
    return rows


def get_context(user: str):
    data = _read_json(CONTEXTS_FILE, {})
    msgs = data.get(user) if isinstance(data, dict) else None
    return msgs if isinstance(msgs, list) else None


def save_context(user: str, messages: list) -> int:
    """整份覆盖某个用户的上下文；连续同角色会被合并，保证 user/assistant 交替。"""
    cleaned = _merge([{"role": str(m.get("role") or ""), "content": str(m.get("content") or "")}
                      for m in messages if isinstance(m, dict) and m.get("content")])
    with FileLock(CONTEXTS_LOCK, timeout=10):
        data = _read_json(CONTEXTS_FILE, {})
        if not isinstance(data, dict):
            data = {}
        if cleaned:
            data[user] = cleaned
        else:
            data.pop(user, None)
        _atomic_write(CONTEXTS_FILE, data, indent=4)
    return len(cleaned)


def clear_context(user: str) -> bool:
    with FileLock(CONTEXTS_LOCK, timeout=10):
        data = _read_json(CONTEXTS_FILE, {})
        if not isinstance(data, dict) or user not in data:
            return False
        data.pop(user, None)
        _atomic_write(CONTEXTS_FILE, data, indent=4)
    return True


def _merge(items: list) -> list:
    out = []
    for it in items:
        if out and out[-1]["role"] == it["role"]:
            out[-1]["content"] = out[-1]["content"] + "\n" + it["content"]
        else:
            out.append(dict(it))
    return [m for m in out if m.get("role") in ("user", "assistant", "system")]


# ---------------------------------------------------------------- 核心记忆

def core_files() -> list:
    base = core_dir()
    if not os.path.isdir(base):
        return []
    rows = []
    for fn in os.listdir(base):
        if not fn.endswith(CORE_SUFFIX) or not _safe(fn):
            continue
        path = os.path.join(base, fn)
        items = _read_json(path, [])
        stem = fn[: -len(CORE_SUFFIX)]
        user, _, persona = stem.partition("_")
        rows.append({
            "filename": fn,
            "user": user or stem,
            "persona": persona or "",
            "count": len(items) if isinstance(items, list) else 0,
            "updated": _mtime(path),
        })
    rows.sort(key=lambda r: -r["updated"])
    return rows


def _core_path(filename: str):
    if not filename.endswith(CORE_SUFFIX) or not _safe(filename):
        return None
    return os.path.join(core_dir(), filename)


def get_core(filename: str):
    path = _core_path(filename)
    if not path or not os.path.exists(path):
        return None
    items = _read_json(path, [])
    out = []
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        if "timestamp" not in it and it.get("time"):
            it["timestamp"], it["time"] = str(it.pop("time")), None
        out.append(it)
    return out


def save_core(filename: str, memories: list) -> int:
    path = _core_path(filename)
    if not path:
        raise ValueError("文件名不合法")
    rows = []
    for m in memories:
        if not isinstance(m, dict):
            continue
        ts = str(m.get("timestamp") or "").strip()
        summary = str(m.get("summary") or "").strip()
        if not ts or not summary:
            continue
        try:
            imp = int(m.get("importance", 5))
        except (TypeError, ValueError):
            imp = 5
        rows.append({"timestamp": ts, "summary": summary, "importance": max(1, min(10, imp))})
    os.makedirs(core_dir(), exist_ok=True)
    _atomic_write(path, rows, indent=2)
    return len(rows)


def delete_core(filename: str) -> bool:
    path = _core_path(filename)
    if not path or not os.path.exists(path):
        return False
    os.remove(path)
    return True


# ---------------------------------------------------------------- 撤回镜像

def recall_dir() -> str:
    try:
        from wechatauto.recall import DEFAULT_RECALL_DIR

        return DEFAULT_RECALL_DIR
    except Exception:
        return os.path.join(os.path.expanduser("~"), "Documents", "wechatauto_recall")


def recall_events(limit: int = 50, names: dict | None = None) -> list:
    """只读防撤回镜像库里的撤回事件（新的在前）。

    镜像库的 chat 是会话 username，助手侧一律按昵称记录，所以给名字映射表把它换回来。
    """
    path = os.path.join(recall_dir(), "recall.db")
    if not os.path.exists(path):
        return []
    uri = "file:" + path.replace("\\", "/") + "?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True, timeout=3)
    except sqlite3.Error:
        return []
    try:
        rows = con.execute(
            "SELECT chat, revoke_time, revoker, original_content FROM recall_events "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    names = names or {}
    out = []
    for chat, ts, revoker, orig in rows:
        out.append({
            "chat": names.get(chat, chat),
            "username": chat,
            "time": int(ts or 0),
            "revoker": revoker or "",
            "content": orig or "",
        })
    return out


# ---------------------------------------------------------------- 工具

def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except (json.JSONDecodeError, OSError):
        return default


def _atomic_write(path, data, indent=2):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=indent)
    shutil.move(tmp, path)


def _mtime(path):
    try:
        return int(os.path.getmtime(path))
    except OSError:
        return 0


def now_stamp() -> str:
    weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    d = time.localtime()
    return "%04d-%02d-%02d %s %02d:%02d" % (
        d.tm_year, d.tm_mon, d.tm_mday, weekdays[d.tm_wday], d.tm_hour, d.tm_min)
