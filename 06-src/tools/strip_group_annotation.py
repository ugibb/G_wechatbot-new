# -*- coding: utf-8 -*-
"""一次性清洗：把已入库的「[群聊消息-...]」模型侧标注从正文里剥掉。

起因见 assistant_bridge._strip_group_annotation —— bot.py 会把给大模型看的群聊
归属标注覆写回 msg.content，处理链回写留档时跟着进了库。本脚本改写 messages.content；
其中整段被引用 XML 混进正文的早期引用消息，顺带补回 msg_type/title/media_meta，
让前端按引用卡片渲染。备份同目录 .bak，可反复执行（第二次跑没有命中就什么也不改）。

用法（在项目根 wechatbot-new/ 下）：
    .venv\\Scripts\\python.exe -X utf8 06-src\\tools\\strip_group_annotation.py
    .venv\\Scripts\\python.exe -X utf8 06-src\\tools\\strip_group_annotation.py --dry
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DB = BASE / "data" / "assistant.db"

# 与 assistant_bridge._GROUP_ANNOT_RE 保持一致
ANNOT_RE = re.compile(r"^\s*\[群聊消息[^\]]*\]\s*[:：]?\s*")
# 「微信号:\n」/「昵称:\n」前缀行（正文里重复一遍发送者，微信客户端不显示）
WXID_PREFIX_RE = re.compile(r"^([A-Za-z0-9_\-]{5,}?):[ \t]*\r?\n?")
NAME_PREFIX_RE = re.compile(r"^(.{1,40}?):[ \t]*\r?\n")
# sender/sender_wxid 都可能为空，退而求其次认形状：纯 ASCII 微信号独占一行
SHAPE_PREFIX_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_\-]{4,19}):[ \t]*\r?\n")
# 兼容层给引用消息拼的原始串：[引用<被引用内容，可能是整段 XML>消息]: [引用消息] 真正的正文
QUOTE_WRAP_RE = re.compile(r"^\s*\[引用<(.*?)>消息\]\s*[:：]?\s*\[引用消息\]\s*", re.S)


def _ref_of(inner: str) -> tuple[str, str, str]:
    """被引用那一段拆成 (kind, 直接可显示的文字, 媒体类短标签)。"""
    if "<msg" not in inner and "<?xml" not in inner:
        return "text", inner.strip(), ""
    if "<img" in inner:
        return "image", "", "[图片]"
    if "<videomsg" in inner or "<video " in inner:
        return "video", "", "[视频]"
    if "<voicemsg" in inner or "<voice" in inner:
        return "voice", "", "[语音]"
    if "<location" in inner:
        return "location", "", "[位置]"
    m = re.search(r"<title>(.*?)</title>", inner, re.S)
    title = re.sub(r"<[^>]+>", "", m.group(1)).strip() if m else ""
    return "link", "", (title[:60] or "[链接]")


def clean(content, sender, sender_wxid, msg_type, title, meta):
    """返回 (正文, msg_type, media_meta)；msg_type/meta 为 None 表示不动。"""
    out = content or ""
    for _ in range(3):
        nxt = ANNOT_RE.sub("", out, count=1)
        if nxt == out:
            break
        out = nxt

    m = WXID_PREFIX_RE.match(out)
    if m and sender_wxid and m.group(1).lower() == sender_wxid.lower():
        out = out[m.end():].lstrip("\n\u2005 ")
    else:
        m = NAME_PREFIX_RE.match(out)
        if m and m.group(1).strip() == (sender or "").strip():
            out = out[m.end():].lstrip("\n\u2005 ")
        else:
            m = SHAPE_PREFIX_RE.match(out)
            if m and out[m.end():].strip():
                out = out[m.end():].lstrip("\n\u2005 ")

    new_type, new_meta = None, None
    if msg_type == "quote" and (title or "").strip():
        # 引用类：入口留档的 title 本来就是干净正文
        out = title.strip()
    else:
        m = QUOTE_WRAP_RE.match(out)
        if m:
            # 早期没有「剥标注后再判 XML」的护栏，整段被引用 XML 跟着正文进了库
            kind, text, label = _ref_of(m.group(1))
            out = out[m.end():]
            new_type = "quote"
            new_meta = dict(meta or {})
            new_meta["quote_kind"] = kind
            if kind == "text":
                new_meta["quote_text"] = text[:2000]
            else:
                new_meta["quote_label"] = label

    return out.strip("\n\u2005 "), new_type, new_meta


def main() -> int:
    dry = "--dry" in sys.argv
    if not DB.exists():
        print(f"找不到数据库: {DB}")
        return 1
    con = sqlite3.connect(str(DB), timeout=15)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "select id, content, sender, sender_wxid, msg_type, title, media_meta"
            " from messages where content like '[群聊消息%'").fetchall()
        print(f"命中带标注的行: {len(rows)}")
        changed = []
        for r in rows:
            try:
                meta = json.loads(r["media_meta"] or "{}")
                if not isinstance(meta, dict):
                    meta = {}
            except ValueError:
                meta = {}
            new, ntype, nmeta = clean(
                r["content"], r["sender"] or "", r["sender_wxid"] or "",
                r["msg_type"] or "", r["title"] or "", meta)
            if not new or (new == r["content"] and not ntype):
                print(f"  #{r['id']} 跳过（剥完为空或无变化）: {r['content'][:60]!r}")
                continue
            changed.append((r["id"], new, ntype,
                            json.dumps(nmeta, ensure_ascii=False) if nmeta else None,
                            r["content"]))
            print(f"  #{r['id']} {r['content'][:56]!r}\n      -> {new[:56]!r}"
                  + (f"  [{ntype}]" if ntype else ""))
        if dry:
            print(f"[dry-run] 将改写 {len(changed)} 行，未落库")
            return 0
        if not changed:
            print("没有需要改的")
            return 0
        bak = DB.with_name(f"assistant.db.bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(DB, bak)
        print(f"已备份: {bak.name}")
        for mid, new, ntype, nmeta, _old in changed:
            sets, args = ["content=?"], [new]
            if ntype:
                sets += ["msg_type=?", "title=CASE WHEN title='' THEN ? ELSE title END"]
                args += [ntype, new]
            if nmeta:
                sets.append("media_meta=?")
                args.append(nmeta)
            args.append(mid)
            con.execute(f"update messages set {', '.join(sets)} where id=?", args)
        con.commit()
        left = con.execute(
            "select count(*) from messages where content like '[群聊消息%'").fetchone()[0]
        print(f"改写 {len(changed)} 行；剩余仍带标注 {left} 行")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
