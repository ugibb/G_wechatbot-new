"""防撤回镜像库的只读访问（页面「防撤回记录」用）。"""
from __future__ import annotations

import os
import sqlite3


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