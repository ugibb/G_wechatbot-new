# -*- coding: utf-8 -*-
"""补发自愈断言：指令超时的真实原因要透出来，且只有「这次发不出去」才值得退避重投。

对应 2026-12-20 三处修好的漏：
  1. plugin_cmd 失败被记成终态死信（图片/小票类永不补投）；
  2. 超时被误报成「没有插件接这条指令」，重试判定跟着失效；
  3. 网关降级话术当正文发给真人（本脚本只验第 1、2 条，第 3 条是删代码）。

跑法：06-src 下 `python tools/outbox_heal_check.py`，全绿退出码 0。全程假对象，不碰微信、不碰库。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PASS = FAIL = 0


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {label}")
    else:
        FAIL += 1
        print(f"  NOK {label}  {extra}")


# ---------------------------------------------------------------- _loader
def loader_cases():
    from plugins import _loader as L

    class FakeEntry:
        def __init__(self, eid, fn, ms=0.05):
            self.id = eid
            self.commands = {"/x": fn}
            self.module = object()
            self.load_error = None
            self._ms = ms

        def usable(self):
            return True

        def ensure_loaded(self):
            return True

        def timeout(self, name):
            return self._ms

        def on_success(self):
            pass

        def on_fail(self, where, ex):
            pass

    sent = []
    old_scan, old_caps = L.scan, L.HOST_CAPS.get("send_cmd")
    L.HOST_CAPS["send_cmd"] = lambda who, label, text: sent.append((who, text))
    try:
        L.scan = lambda *a, **k: []
        check("没人接的指令：说明诚实",
              L.try_handle_command("/x", "", "小明") == (False, "没有插件接这条指令"))

        L.scan = lambda *a, **k: [FakeEntry("slow", lambda arg, ctx: time.sleep(5))]
        ok, note = L.try_handle_command("/x", "", "小明")
        check("超时不再冒充「没人接」", ok is False and "执行超时" in note, note)
        check("超时说明带上插件异常前缀", note.startswith("插件执行异常："), note)

        def boom(arg, ctx):
            raise ValueError("库里没这张表")

        L.scan = lambda *a, **k: [FakeEntry("err", boom, ms=2)]
        ok, note = L.try_handle_command("/x", "", "小明")
        check("真报错不被洗成超时", ok is False and "库里没这张表" in note, note)

        L.scan = lambda *a, **k: [FakeEntry("ok", lambda arg, ctx: "小票已寄", ms=2)]
        check("跑通即已处理", L.try_handle_command("/x", "", "小明") == (True, "已处理"))
        check("返回值自己发过一条", sent == [("小明", "小票已寄")], sent)

        # 前一个插件炸了，后一个接手：不能因为前面报错就判死
        L.scan = lambda *a, **k: [FakeEntry("err", boom, ms=2),
                                  FakeEntry("ok", lambda arg, ctx: "补上", ms=2)]
        sent.clear()
        check("前插件异常后插件仍能接",
              L.try_handle_command("/x", "", "小明")[0] is True and sent)
    finally:
        L.scan, L.HOST_CAPS["send_cmd"] = old_scan, old_caps


# ---------------------------------------------------------------- bridge
def bridge_cases():
    import assistant_bridge as ab

    check("超时值得重投",
          ab._retryable_send("插件执行异常：TimeoutError: 执行超时(>120s)") is True)
    check("桌面没了值得重投", ab._retryable_send("抓不到屏幕") is True)
    check("没人接指令不值得重投", ab._retryable_send("没有插件接这条指令") is False)
    check("内容报错不值得重投", ab._retryable_send("插件执行异常：KeyError: 'xx'") is False)

    class FakeStore:
        def __init__(self, item):
            self.item = item
            self.deferred = []
            self.done = []

        def claim_outbox(self):
            return [dict(self.item)]

        def defer_outbox(self, iid, delay=0, result=""):
            self.deferred.append((delay, result))
            return True

        def complete_outbox(self, iid, ok=False, result=""):
            self.done.append((ok, result))

    def run(kind, result, ok=False, tries=0):
        item = {"id": 1, "kind": kind, "ts": int(time.time()) - 30, "tries": tries,
                "chat_name": "小明", "payload": {"cmd": "/清单", "content": "小明"}}
        st = FakeStore(item)
        old_store, old_plugin, old_send = ab.store, ab._cmd_plugin, ab._cmd_send
        old_welcome, old_log = ab._cmd_welcome_card, ab._log
        ab.store = st
        ab._log = lambda *a, **k: None
        ab._cmd_plugin = lambda it: (ok, result)
        ab._cmd_send = lambda it: (ok, result)
        ab._cmd_welcome_card = lambda it: (ok, result)
        try:
            ab._process_outbox()
        finally:
            (ab.store, ab._cmd_plugin, ab._cmd_send,
             ab._cmd_welcome_card, ab._log) = old_store, old_plugin, old_send, old_welcome, old_log
        return st

    st = run("plugin_cmd", "插件执行异常：TimeoutError: 执行超时(>120s)")
    check("指令超时进退避队列", len(st.deferred) == 1 and not st.done,
          f"deferred={st.deferred} done={st.done}")
    check("重投说明带上真实原因", "执行超时" in (st.deferred[0][1] if st.deferred else ""),
          st.deferred)
    check("图片类指令重投至少隔 180s", st.deferred and st.deferred[0][0] >= 180, st.deferred)

    st = run("plugin_cmd", "插件执行异常：TimeoutError: 执行超时(>120s)", tries=6)
    check("超过退避次数就收口", len(st.deferred) == 0 and st.done and st.done[0][0] is False,
          f"deferred={st.deferred} done={st.done}")
    check("收口时结果不再是假说法", st.done and "没有插件接" not in st.done[0][1], st.done)

    st = run("plugin_cmd", "没有插件接这条指令")
    check("没人接的指令直接判死", not st.deferred and st.done and st.done[0][0] is False)

    st = run("plugin_cmd", "已执行 /清单", ok=True)
    check("成功不再压后", not st.deferred and st.done and st.done[0][0] is True)

    # 老口径不能回退：文本与欢迎卡仍按原样重投
    st = run("send", "发送超时（45s）")
    check("文本发送仍会重投", len(st.deferred) == 1)
    st = run("welcome_card", "抓不到屏幕")
    check("欢迎卡仍会重投", len(st.deferred) == 1 and st.deferred[0][0] >= 180)


if __name__ == "__main__":
    loader_cases()
    bridge_cases()
    print(f"\nPASS {PASS} / FAIL {FAIL}")
    sys.exit(1 if FAIL else 0)
