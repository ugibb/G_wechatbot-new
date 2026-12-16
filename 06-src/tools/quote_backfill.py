# -*- coding: utf-8 -*-
"""一次性回填：引用消息去掉 XML 正文，改用 refermsg 解析结果（临时脚本）。"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sqlite3

import assistant_bridge as ab
import assistant_store as store

con = sqlite3.connect("data/assistant.db", timeout=15)
con.row_factory = sqlite3.Row
rows = con.execute("SELECT id, chat_name, content, media_meta, xml FROM messages "
                   "WHERE msg_type='quote'").fetchall()
for r in rows:
    blob = r["xml"] or ""
    ref = ab._refermsg_of(blob)
    if not ref:
        print(r["id"], "no refermsg, skip")
        continue
    meta = json.loads(r["media_meta"] or "{}")
    title = ab._tagv(blob, "title")
    meta.pop("quote_content", None)
    meta["quote_ts"] = ref.get("rts") or meta.get("quote_ts", "")
    if ref.get("wxid"):
        meta["quote_wxid"] = ref["wxid"]
        meta["quote_from"] = (ref.get("name")
                              or ab._name_of_wxid(ref["wxid"]) or ref["wxid"])
    meta["quote_kind"] = ref.get("kind") or "text"
    if ref.get("label"):
        meta["quote_label"] = ref["label"]
    else:
        meta.pop("quote_label", None)
    if ref.get("kind") == "text":
        meta["quote_text"] = ref.get("text", "")[:2000]
        meta.pop("quote_md5", None)
    else:
        meta.pop("quote_text", None)
        if ref.get("md5"):
            meta["quote_md5"] = ref["md5"]
        else:
            meta.pop("quote_md5", None)
    if meta.get("quote_md5"):
        th, tk = ab._quote_thumb(r["chat_name"], meta["quote_md5"])
        if not th:
            th, tk = ab._quote_by_time(r["chat_name"], meta["quote_kind"],
                                       int(meta.get("quote_ts") or 0))
        if th:
            meta["quote_thumb"] = th
            meta["quote_thumb_kind"] = tk
        else:
            meta.pop("quote_thumb", None)
            meta.pop("quote_thumb_kind", None)
    elif meta.get("quote_kind") and meta["quote_kind"] != "text":
        th, tk = ab._quote_by_time(r["chat_name"], meta["quote_kind"],
                                   int(meta.get("quote_ts") or 0))
        if th:
            meta["quote_thumb"] = th
            meta["quote_thumb_kind"] = tk
        else:
            meta.pop("quote_thumb", None)
            meta.pop("quote_thumb_kind", None)
    import re as _re
    content = title or _re.sub(r"^\[引用.*?消息\]:\s*", "", r["content"] or "",
                               count=1, flags=_re.S).strip()
    con.execute("UPDATE messages SET content=?, media_meta=? WHERE id=?",
                (content, json.dumps(meta, ensure_ascii=False), r["id"]))
    print(r["id"], "->", content[:30], "|", {k: v for k, v in meta.items() if k != "quote_text"})
con.commit()
con.close()
