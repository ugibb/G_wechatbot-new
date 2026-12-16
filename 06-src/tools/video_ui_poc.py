# -*- coding: utf-8 -*-
"""UI 驱动视频截获 POC：点微信里的视频气泡，逼它下载本体，验证落盘链路。

用法（用仓库 .venv 的 python 跑）：
  python tools/video_ui_poc.py probe <会话名>              # 探查：列出视频气泡 + UI 子控件（看下载/播放按钮长啥样）
  python tools/video_ui_poc.py click <会话名> <时长> [mid] # 点击时长匹配(如 0:32)的视频气泡；给了 mid 就等它的本体落盘
  python tools/video_ui_poc.py watch <mid> [秒]            # 只盯某条消息：微信目录落盘 + 机器人归档两段都报

前提：PC 微信已登录且窗口未最小化到托盘（UIA 找得到控件）。
"""
import glob
import json
import os
import re
import sqlite3
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

DB = os.path.join(BASE, "data", "assistant.db")


def _db():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def msg_row(mid: int) -> dict:
    con = _db()
    try:
        r = con.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
        return dict(r) if r else {}
    finally:
        con.close()


def video_id(media, wxid: str, lid: int) -> str:
    """从 DB 行的 packed_info 提取微信视频文件名用的 32 位 hex id。"""
    try:
        row = media.db.get_message_row(str(wxid), int(lid), local_type=43) or {}
        pi = row.get("packed_info")
        if not isinstance(pi, bytes):
            return ""
        m = re.search(rb"([0-9a-fA-F]{32})", pi)
        return m.group(1).decode().lower() if m else ""
    except Exception as e:
        print("取 vid 失败:", e)
        return ""


def mp4_path(media, vid: str) -> str:
    if not vid:
        return ""
    base = os.path.join(str(media.db.account_dir), "msg", "video")
    hits = glob.glob(os.path.join(base, "**", vid + ".mp4"), recursive=True)
    return hits[0] if hits else ""


def archive_state(mid: int):
    r = msg_row(mid)
    return r.get("media_path") or "", r.get("media_meta") or ""


def dump_tree(ctrl, depth=0, max_depth=3):
    name = (getattr(ctrl, "Name", "") or "").replace("\n", "|")[:60]
    print("  " * depth + "- %s cls=%s name=%r rect=%s" % (
        getattr(ctrl, "ControlTypeName", "?"),
        getattr(ctrl, "ClassName", "?"), name,
        getattr(ctrl, "BoundingRectangle", None)))
    if depth >= max_depth:
        return
    try:
        for c in ctrl.GetChildren():
            dump_tree(c, depth + 1, max_depth)
    except Exception:
        pass


def connect():
    from wechatauto.db import WeChatDB
    from wechatauto.media import MediaDownloader
    return MediaDownloader(WeChatDB())


def ui_chatbox(who: str):
    """真 UIA 路径：主窗口 → 切会话 → 拿消息列表控件。"""
    from wechatauto.ui.main import WeChatMainWnd
    wnd = WeChatMainWnd()
    box = wnd._chat_api
    try:
        cur = box.who or ""
    except Exception:
        cur = ""
    if cur != who:
        try:
            if not wnd.switch_chat(who):
                raise SystemExit("切不到会话 [%s]，检查微信里的显示名" % who)
        except SystemExit:
            raise
        except Exception as e:
            raise SystemExit("切会话失败: %s" % e)
        time.sleep(1.0)
    return wnd, box


VID_NAME_RE = re.compile(r"视频\s*(下载)?\s*\d+[:：]?\d*")


def video_msgs_ui(box):
    """4.2.1.11 实测：视频气泡名是「视频 0:32」，库正则不认，按内容匹配。"""
    try:
        msgs = box.get_msgs() or []
    except Exception as e:
        print("读 UIA 消息列表失败:", e)
        msgs = []
    return [m for m in msgs if VID_NAME_RE.search(m.content or "")]


def do_probe(who: str):
    _media = connect()
    _wnd, box = ui_chatbox(who)
    vids = video_msgs_ui(box)
    print("会话 [%s] 里可见 %d 条视频气泡：" % (who, len(vids)))
    for i, m in enumerate(vids):
        print("\n[%d] content=%r exists=%s" % (i, (m.content or "")[:40], m.exists()))
        try:
            dump_tree(m.control, max_depth=2)
        except Exception as e:
            print("  子树读取失败:", e)


def do_click(who: str, dur: str, mid: int = 0):
    media = connect()
    _wnd, box = ui_chatbox(who)
    vids = video_msgs_ui(box)
    hit = None
    cands = [m for m in vids if dur in (m.content or "") and m.exists()]
    pending = [m for m in cands if "下载" in (m.content or "")]
    hit = (pending or cands)[-1] if (cands) else None
    if hit is None:
        print("没找到已渲染的 %s 视频气泡；当前可见: %s" % (
            dur, [(m.content or "")[:24] for m in vids]))
        return
    vid = ""
    expect = ""
    if mid:
        r = msg_row(mid)
        ct = r.get("chat_name") or who
        con = _db()
        try:
            w = con.execute("SELECT wxid FROM contacts WHERE chat_name=?", (ct,)).fetchone()
        finally:
            con.close()
        wxid = (w["wxid"] if w else "") or ""
        lid = r.get("local_id")
        vid = video_id(media, wxid, lid)
        expect = mp4_path(media, vid)
        print("目标 mid=%s lid=%s vid=%s 当前已落盘=%s" % (mid, lid, vid, bool(expect)))

    print("点击气泡 %r ..." % (hit.content or "")[:30])
    hit.roll_into_view()
    t0 = time.time()
    if hasattr(hit, "click"):
        hit.click()
    else:
        hit.control.Click()
    time.sleep(1.5)

    from wechatauto.ui.component import WeChatImage
    try:
        preview = WeChatImage(hit)
    except Exception as e:
        class _NoPreview:
            control = None
        preview = _NoPreview()
        print("探测预览窗出错:", e)
    print("预览窗口:", "已打开 type=%s" % getattr(preview, "type", "?") if preview.control else "未出现")

    timeout = int(sys.argv[5]) if len(sys.argv) > 5 else 120
    while time.time() - t0 < timeout:
        got = mp4_path(media, vid) if mid else ""
        if got:
            print("本体落盘: %s (%s B, +%.1fs)" % (got, os.path.getsize(got), time.time() - t0))
            break
        time.sleep(2)
    else:
        if mid:
            print("超时未见本体。手动在微信里点一下这个视频看看是否能播。")

    if preview.control:
        try:
            preview.control.Close()
            print("预览窗口已关闭")
        except Exception as e:
            print("关预览窗失败(可手工关):", e)


def do_watch(mid: int, sec: int = 300):
    media = connect()
    r = msg_row(mid)
    con = _db()
    try:
        w = con.execute("SELECT wxid FROM contacts WHERE chat_name=?", (r.get("chat_name") or "",)).fetchone()
    finally:
        con.close()
    vid = video_id(media, (w["wxid"] if w else "") or "", r.get("local_id"))
    print("watch mid=%s vid=%s（Ctrl+C 退出，最多 %ds）" % (mid, vid, sec))
    t0 = time.time()
    landed = False
    while time.time() - t0 < sec:
        if not landed:
            got = mp4_path(media, vid)
            if got:
                landed = True
                print("[%s] 微信本体落盘: %s" % (time.strftime("%H:%M:%S"), got))
        path, meta = archive_state(mid)
        if path:
            print("[%s] 机器人已归档: %s meta=%s" % (time.strftime("%H:%M:%S"), path, meta[:160]))
            return
        if landed:
            print("[%s] 等机器人重试截获中..." % time.strftime("%H:%M:%S"))
        time.sleep(3)
    print("超时：落盘=%s 归档=%s" % (landed, bool(archive_state(mid)[0])))


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("probe", "click", "watch"):
        print(__doc__)
        return
    mode = sys.argv[1]
    if mode == "probe":
        do_probe(sys.argv[2])
    elif mode == "click":
        do_click(sys.argv[2], sys.argv[3], int(sys.argv[4]) if len(sys.argv) > 4 else 0)
    else:
        do_watch(int(sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 300)


if __name__ == "__main__":
    main()
