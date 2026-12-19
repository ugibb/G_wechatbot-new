# -*- coding: utf-8 -*-
"""引用媒体解析 P0+P1 离线回归（不碰生产库/不联网/不起微信）。

跑法：.venv\\Scripts\\python.exe -X utf8 07-test/test_quote_resolver.py
配套 issue：02-doc/00-issue/20261219-001-issue-引用媒体解析闭环.md
"""
import os
import pathlib
import sqlite3
import sys
import tempfile
import types

SRC = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "..", "06-src"))
sys.path.insert(0, SRC)
os.chdir(SRC)

import assistant_bridge as bridge
import assistant_store as store
import quote_resolver as qr

store.MEDIA_DIR = pathlib.Path(tempfile.gettempdir())  # 测试文件不落在生产媒体目录

PASS = []
FAIL = []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


# ---------- 1. _refermsg_of ----------
TEXT_XML = """<msg><appmsg type="57"><title>用户的回复</title>
<refermsg><type>1</type><svrid>123</svrid><chatusr>wxid_abc</chatusr>
<displayname>张三</displayname><content>被引用的原文</content>
<createtime>1700000000</createtime></refermsg></appmsg></msg>"""
IMG_XML = """<msg><appmsg type="57"><title>看图</title>
<refermsg><type>3</type><chatusr>wxid_abc</chatusr><displayname>张三</displayname>
<content>&lt;?xml version="1.0"?&gt;&lt;msg&gt;&lt;img md5="abcdef0123456789abcdef0123456789"/&gt;&lt;/msg&gt;</content>
<createtime>1700000000</createtime></refermsg></appmsg></msg>"""
VOICE_XML = IMG_XML.replace('<type>3</type>', '<type>34</type>').replace(
    '&lt;?xml version="1.0"?&gt;&lt;msg&gt;&lt;img md5="abcdef0123456789abcdef0123456789"/&gt;&lt;/msg&gt;', '')

r = bridge._refermsg_of(TEXT_XML)
check("refermsg 文本引用", r.get("kind") == "text" and r.get("text") == "被引用的原文", str(r))
r = bridge._refermsg_of(IMG_XML)
check("refermsg 图片引用 md5", r.get("kind") == "image" and r.get("md5") == "abcdef0123456789abcdef0123456789", str(r))
r = bridge._refermsg_of(VOICE_XML)
check("refermsg 语音引用 kind", r.get("kind") == "voice" and r.get("rts") == "1700000000", str(r))

# ---------- 2. wxbot 引用分类（P0 怪癖修复 + 留档 raw 保真） ----------
import wxbot


def classify(blob_content, packed, summary, user_text):
    d = types.SimpleNamespace()
    d._type_cn = "文件/链接/卡片"
    d.content = user_text
    d._row = {"content": summary}
    d._full_row = lambda: {"content": blob_content, "packed_info": packed}
    d.type = "file"
    d.quote_content = None
    wxbot.WxMessage._classify(d)
    return d


d = classify("", TEXT_XML, "", "我的新话")
check("P0 文本引用取原文不取新话", d.type == "quote" and d.quote_content == "被引用的原文", d.quote_content)
d = classify("", IMG_XML, "", "我的新话")
check("P0 媒体引用给占位不复读新话", d.type == "quote" and d.quote_content == "[引用消息]", d.quote_content)
check("留档raw保留旧推导(媒体)", bool(d.quote_content_raw) and d.quote_content_raw != "[引用消息]", d.quote_content_raw)
d2 = classify("", TEXT_XML, "", "我的新话")
check("留档raw保留旧推导(文本)", d2.quote_content_raw == "被引用的原文", d2.quote_content_raw)

# ---------- 3. 内存库验证 _quote_original / attach_recognition ----------
mem = sqlite3.connect(":memory:")
mem.row_factory = sqlite3.Row
mem.execute("""CREATE TABLE messages (id INTEGER PRIMARY KEY, ts INTEGER, chat_name TEXT,
    msg_type TEXT, local_id INTEGER, media_path TEXT, media_meta TEXT DEFAULT '{}',
    xml TEXT DEFAULT '', payload TEXT DEFAULT '')""")
mem.execute("INSERT INTO messages (id,ts,chat_name,msg_type,local_id,media_path,media_meta,xml) "
            "VALUES (1,1700000000,'测试群','image',55,'received/a.jpg','{}','<img md5=\"abcdef0123456789abcdef0123456789\"/>')")
mem.execute("INSERT INTO messages (id,ts,chat_name,msg_type,local_id,media_path,media_meta) "
            "VALUES (2,1700000000,'测试群','voice',56,'received/b.wav','{}')")
mem.commit()


class _NoClose:
    def __init__(self, con): self._con = con
    def __getattr__(self, k): return getattr(self._con, k)
    def close(self): pass


store._connect = lambda: _NoClose(mem)
store.init_db = lambda: None  # 内存库只建了 messages，跳过全量建表

ref_img = bridge._refermsg_of(IMG_XML)
row = bridge._quote_original("测试群", ref_img)
check("md5 定位原消息", row is not None and row["id"] == 1, str(row))
ref_voice = bridge._refermsg_of(VOICE_XML)
row = bridge._quote_original("测试群", ref_voice)
check("时间+类型定位语音", row is not None and row["id"] == 2, str(row))
check("查不到返回 None", bridge._quote_original("测试群", {"kind": "image", "md5": "f" * 32}) is None)

bridge.attach_recognition("测试群", 55, "发送了图片：一只橘猫", "vision")
meta = store._json_loads(mem.execute("SELECT media_meta FROM messages WHERE id=1").fetchone()[0], {})
check("attach_recognition 回写", meta.get("recognized_text") == "发送了图片：一只橘猫"
      and meta.get("recognized_source") == "vision", str(meta))

# ---------- 4. quote_resolver.resolve ----------
def fake_msg(xml):
    d = types.SimpleNamespace()
    d._full_row = lambda: {"content": xml, "packed_info": ""}
    return d


calls = []
def fake_recognize(path, is_emoji=False, timeout=None):
    calls.append((path, timeout))
    return "发送了图片：一只橘猫在沙发上"


# 4a 缓存命中（id=1 已回写）
out = qr.resolve(fake_msg(IMG_XML), "测试群", fake_recognize, image_enabled=True)
check("缓存复用零调用", out == "[引用张三的图片，内容：一只橘猫]", out)
check("缓存命中不调模型", len(calls) == 0, str(calls))

# 4b 无缓存补解析（清掉缓存，media_path 指向真实存在的临时文件）
mem.execute("UPDATE messages SET media_meta='{}' WHERE id=1")
mem.commit()
tmpimg = os.path.join(str(store.MEDIA_DIR), "qr_test_img.jpg")
with open(tmpimg, "wb") as f:
    f.write(b"\xff\xd8\xff\xd9")
mem.execute("UPDATE messages SET media_path='qr_test_img.jpg' WHERE id=1")
mem.commit()
out = qr.resolve(fake_msg(IMG_XML), "测试群", fake_recognize, image_enabled=True)
check("补解析成功拼装", "橘猫在沙发上" in out and out.startswith("[引用张三的图片"), out)
check("补解析用30s短超时", calls and calls[-1][1] == 30, str(calls))
meta = store._json_loads(mem.execute("SELECT media_meta FROM messages WHERE id=1").fetchone()[0], {})
check("补解析结果回写", meta.get("recognized_source") == "quote-resolver" and "橘猫" in meta.get("recognized_text", ""), str(meta))
n = len(calls)
out2 = qr.resolve(fake_msg(IMG_XML), "测试群", fake_recognize, image_enabled=True)
check("二次引用纯复用", len(calls) == n and "橘猫" in out2, out2)

# 4c 降级路径
mem.execute("UPDATE messages SET media_meta='{}', media_path='' WHERE id=1")
mem.commit()
out = qr.resolve(fake_msg(IMG_XML), "测试群", fake_recognize, image_enabled=True)
check("本体缺失降级", out == "[引用了一条图片消息，本体文件缺失]", out)
out = qr.resolve(fake_msg(IMG_XML.replace("abcdef0123456789abcdef0123456789", "f" * 32)
                          .replace("<createtime>1700000000", "<createtime>1600000000")),
                 "测试群", fake_recognize, image_enabled=True)
check("原文不可考降级", out == "[引用了一条图片消息，原文不可考]", out)
out = qr.resolve(fake_msg(IMG_XML), "测试群", fake_recognize, image_enabled=False)
check("识图关闭降级", out == "[引用了一条图片消息，识图未开启]", out)
VID_XML = IMG_XML.replace('<type>3</type>', '<type>43</type>')
out = qr.resolve(fake_msg(VID_XML), "测试群", fake_recognize, image_enabled=True)
check("视频占位(预留口)", out == "[引用了一条视频消息]", out)
out = qr.resolve(fake_msg(TEXT_XML), "测试群", fake_recognize, image_enabled=True)
check("文本引用交回原路径", out is None, str(out))

# 4d 语音补解析走插件共享函数（打桩 _loader.get_module）
mem.execute("UPDATE messages SET media_meta='{}' WHERE id=2")
mem.commit()
tmpwav = os.path.join(str(store.MEDIA_DIR), "qr_test_voice.wav")
with open(tmpwav, "wb") as f:
    f.write(b"RIFF")
mem.execute("UPDATE messages SET media_path='qr_test_voice.wav' WHERE id=2")
mem.commit()
fake_mod = types.SimpleNamespace(transcribe_file=lambda p: "明天记得买菜")
import plugins._loader as _plg
_plg.get_module = lambda pid: fake_mod if pid == "whisper-stt" else None
out = qr.resolve(fake_msg(VOICE_XML), "测试群", fake_recognize, image_enabled=True)
check("语音补解析+拼装", out == "[引用张三的语音，内容：明天记得买菜]", out)
meta = store._json_loads(mem.execute("SELECT media_meta FROM messages WHERE id=2").fetchone()[0], {})
check("语音结果回写", meta.get("recognized_text") == "明天记得买菜", str(meta))

for p in (tmpimg, tmpwav):
    try:
        os.remove(p)
    except OSError:
        pass

print(f"\n{len(PASS)} PASS / {len(FAIL)} FAIL")
if FAIL:
    print("失败项:", FAIL)
    sys.exit(1)