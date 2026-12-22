# -*- coding: utf-8 -*-
"""插件加载器：扫描 plugins/<id>/，按 state.json 启停，安全调度钩子。

安全铁律（违反任何一条的插件代码不允许存在）：
1. 任何插件钩子异常必须被吞掉并记入该插件日志，主流程永不因插件出错。
2. 每个钩子有超时（可在 plugin.json 的 timeouts 里覆盖），超时计入失败但不阻断。
3. 连续失败达到阈值 → 该插件自动停用（failed），管理页标红；手动启用可恢复。
4. 插件只通过 _sdk.Host 与宿主交互。
5. state.json 可能被 WebUI 进程并发改写 → 每次调度前按 mtime 重读（无缓存脏读）。
"""
from __future__ import annotations

import importlib.util
import json
import queue
import re
import sys
import threading
import time
from pathlib import Path

from plugins._sdk import Host

PKG_DIR = Path(__file__).resolve().parent            # plugins/
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")

# bot.py 内置指令，插件不允许占用
BUILTIN_COMMANDS = {
    "/重启", "/re", "/关闭主动消息", "/da", "/开启主动消息", "/ea",
    "/清除临时记忆", "/cl", "/允许语音通话", "/ev", "/禁止语音通话", "/dv",
    "/撤回", "/rc", "/撤回统计", "/rcs", "/朋友圈", "/pyq",
    "/朋友圈互动", "/pyqi", "/总结", "/ms", "/记忆",
}

DEFAULT_TIMEOUTS = {
    "on_incoming": 8, "augment_prompt": 1.5,
    "on_before_send": 10, "on_after_send": 60,
    "command": 120, "on_startup": 60,
}
FAIL_THRESHOLD = 5

HOST_CAPS: dict = {}
_entries: "dict[str, _Entry]" = {}
_lock = threading.RLock()
_last_scan = 0.0

_after_q: "threading.Queue | None" = None
_after_thread = None


class _Entry:
    def __init__(self, path: Path):
        self.path = path
        self.id = path.name
        self.manifest = {}
        self.module = None
        self.host: Host | None = None
        self.load_error = ""
        self.load_fail_ts = 0.0
        self.hooks: dict = {}
        self.commands: dict = {}
        self._state = {"enabled": True, "failed": False, "last_error": "",
                       "consec_fail": 0, "installed_at": ""}
        self._state_ts = 0.0
        self._read_manifest()
        self._read_state(force=True)

    # ---------- 清单与状态 ----------
    def _read_manifest(self):
        try:
            self.manifest = json.loads((self.path / "plugin.json").read_text("utf-8"))
        except Exception as e:
            self.manifest = {}
            self.load_error = f"plugin.json 解析失败: {e}"

    def state_file(self) -> Path:
        return self.path / "state.json"

    def _read_state(self, force=False):
        try:
            ts = self.state_file().stat().st_mtime
            if force or ts != self._state_ts:
                self._state_ts = ts
                data = json.loads(self.state_file().read_text("utf-8"))
                if isinstance(data, dict):
                    self._state.update(data)
        except FileNotFoundError:
            pass
        except Exception:
            pass

    @property
    def state(self) -> dict:
        self._read_state()
        return self._state

    def write_state(self, **kw):
        self._state.update(kw)
        try:
            self.state_file().write_text(
                json.dumps(self._state, ensure_ascii=False, indent=2), "utf-8")
            self._state_ts = self.state_file().stat().st_mtime
        except Exception:
            pass

    def usable(self) -> bool:
        st = self.state
        return bool(st.get("enabled", True)) and not st.get("failed") and bool(self.manifest)

    def timeout(self, name: str) -> float:
        try:
            return float(self.manifest.get("timeouts", {}).get(name,
                       DEFAULT_TIMEOUTS.get(name if not name.startswith("/") else "command", 10)))
        except Exception:
            return 10.0

    # ---------- 模块加载 ----------
    def ensure_loaded(self) -> bool:
        if self.module is not None:
            return True
        if self.load_error and time.time() - self.load_fail_ts < 120:
            return False
        entry = self.manifest.get("entry", "main.py")
        f = self.path / entry
        if not f.exists():
            self._mark_load_error(f"入口文件缺失: {entry}")
            return False
        mod_name = f"plugins_{self.id.replace('-', '_').replace('.', '_')}_main"
        try:
            if str(self.path) not in sys.path:
                sys.path.insert(0, str(self.path))
            spec = importlib.util.spec_from_file_location(mod_name, f)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            self.module = mod
            self.load_error = ""
            self.hooks = {h: getattr(mod, h) for h in
                          ("on_incoming", "augment_prompt", "on_before_send",
                           "on_after_send") if callable(getattr(mod, h, None))}
            cmds = {}
            for name, fn in (getattr(mod, "COMMANDS", {}) or {}).items():
                if name in BUILTIN_COMMANDS:
                    self._log("warning", f"指令 {name} 与内置冲突，已忽略")
                    continue
                if callable(fn):
                    cmds[name] = fn
            self.commands = cmds
            self.host = Host(self.id, HOST_CAPS)
            if callable(getattr(mod, "on_startup", None)):
                _call_with_timeout(mod.on_startup, (self.host,), self.timeout("on_startup"),
                                   f"plugins.{self.id}")
            self._log("info", f"已加载（钩子: {','.join(self.hooks) or '-'}; "
                              f"指令: {','.join(self.commands) or '-'}）")
            return True
        except Exception as e:
            sys.modules.pop(mod_name, None)
            self._mark_load_error(f"加载失败: {e!r}")
            return False

    def _mark_load_error(self, msg: str):
        self.load_error = msg
        self.load_fail_ts = time.time()
        self.write_state(failed=True, last_error=msg)
        self._log("error", msg)

    def _log(self, level, msg):
        if self.host:
            getattr(self.host.log, level)(msg)

    def on_success(self):
        if self._state.get("consec_fail"):
            self.write_state(consec_fail=0)

    def on_fail(self, where: str, err: Exception | str):
        n = int(self._state.get("consec_fail", 0)) + 1
        msg = f"{where} 异常: {err}"
        kw = {"consec_fail": n, "last_error": msg[:500]}
        if n >= FAIL_THRESHOLD and not self._state.get("failed"):
            kw["failed"] = True
            msg += f"（连续失败 {n} 次，已自动停用）"
        self.write_state(**kw)
        self._log("error", msg)


# ---------- 基础工具 ----------
def _call_with_timeout(fn, args, timeout, thread_name):
    box = {}

    def _run():
        try:
            box["ret"] = fn(*args)
        except Exception as e:
            box["err"] = e

    t = threading.Thread(target=_run, name=thread_name, daemon=True)
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise TimeoutError(f"执行超时(>{timeout:g}s)")
    if "err" in box:
        raise box["err"]
    return box.get("ret")


def make_ctx(**kw) -> dict:
    ctx = {"username": None, "user_id": None, "content": None, "reply": None,
           "msg": None, "is_group": False, "sender": None, "suppress": False}
    ctx.update(kw)
    ctx.setdefault("user_id", ctx.get("username"))
    return ctx


def scan(force=False):
    """扫描插件目录，登记新插件、移除已删除的。返回 entries。"""
    global _last_scan
    if not force and time.time() - _last_scan < 5:
        return list(_entries.values())
    _last_scan = time.time()
    with _lock:
        found = set()
        for d in sorted(PKG_DIR.iterdir()):
            if not d.is_dir() or d.name.startswith(("_", ".")):
                continue
            if not _ID_RE.match(d.name) or not (d / "plugin.json").exists():
                continue
            found.add(d.name)
            if d.name not in _entries:
                e = _Entry(d)
                _entries[d.name] = e
                if e.usable() and HOST_CAPS.get("send_text"):
                    e.ensure_loaded()
        for pid in list(_entries):
            if pid not in found:
                drop_plugin(pid)
    return list(_entries.values())


def get_module(pid: str):
    """取指定插件已加载的模块（宿主复用插件能力用）；未加载/停用返回 None。"""
    with _lock:
        e = _entries.get(pid)
        if e is None or not e.usable():
            return None
        if e.module is None and not e.ensure_loaded():
            return None
        return e.module


def drop_plugin(pid: str):
    """从内存中摘除插件（卸载/目录被删时调用）。"""
    with _lock:
        e = _entries.pop(pid, None)
    if not e:
        return
    safe = pid.replace('-', '_').replace('.', '_')
    for m in [m for m in list(sys.modules) if m.startswith(f"plugins_{safe}")]:
        sys.modules.pop(m, None)
    try:
        if str(e.path) in sys.path:
            sys.path.remove(str(e.path))
    except Exception:
        pass


# ---------- 宿主初始化（bot 进程调用） ----------
def init_host(**caps):
    HOST_CAPS.update(caps)


def load_all():
    n = 0
    for e in scan(force=True):
        if e.usable() and e.ensure_loaded():
            n += 1
    _info = f"插件系统就绪：{n} 个插件已加载"
    if HOST_CAPS.get("logger"):
        HOST_CAPS["logger"].info(_info)


# ---------- 调度 ----------
def dispatch(hook: str, ctx: dict):
    """同步调度；返回是否发生拦截/改写，异常全部内部消化。"""
    for e in scan():
        try:
            if not e.usable():
                continue
            if (e.module is None or e.load_error) and not e.ensure_loaded():
                continue
            fn = e.hooks.get(hook)
            if not fn:
                continue
            _call_with_timeout(fn, (ctx,), e.timeout(hook), f"plg-{e.id}-{hook}")
            e.on_success()
        except Exception as ex:
            try:
                e.on_fail(hook, ex)
            except Exception:
                pass


def dispatch_capture(hook: str, ctx: dict) -> bool:
    """on_incoming 用：调度后返回 ctx 是否可继续（未被 suppress）。"""
    dispatch(hook, ctx)
    return not ctx.get("suppress")


def dispatch_before_send(ctx: dict) -> list:
    """返回拦截该回复的插件 id 列表；插件可通过 ctx['reply']=新文本改写。"""
    blocked = []
    for e in scan():
        try:
            if not e.usable():
                continue
            if (e.module is None or e.load_error) and not e.ensure_loaded():
                continue
            fn = e.hooks.get("on_before_send")
            if not fn:
                continue
            ret = _call_with_timeout(fn, (ctx,), e.timeout("on_before_send"),
                                     f"plg-{e.id}-bs")
            e.on_success()
            if ret is False:
                blocked.append(e.id)
        except Exception as ex:
            try:
                e.on_fail("on_before_send", ex)
            except Exception:
                pass
    return blocked


def dispatch_prompt_augment(user_id: str, message: str) -> str:
    parts = []
    ctx = make_ctx(user_id=user_id, username=user_id, content=message)
    for e in scan():
        try:
            if not e.usable():
                continue
            if (e.module is None or e.load_error) and not e.ensure_loaded():
                continue
            fn = e.hooks.get("augment_prompt")
            if not fn:
                continue
            out = _call_with_timeout(fn, (ctx,), e.timeout("augment_prompt"),
                                     f"plg-{e.id}-ap")
            e.on_success()
            if isinstance(out, str) and out.strip():
                parts.append(out.strip())
        except Exception as ex:
            try:
                e.on_fail("augment_prompt", ex)
            except Exception:
                pass
    return "\n\n".join(parts)


def dispatch_async(hook: str, ctx: dict):
    """on_after_send 等不阻塞管线的钩子：丢给后台单线程队列。"""
    global _after_q, _after_thread
    with _lock:
        if _after_q is None:
            _after_q = queue.Queue()
            _after_thread = threading.Thread(target=_after_worker,
                                             name="PluginAfterSend", daemon=True)
            _after_thread.start()
        _after_q.put((hook, ctx))


def _after_worker():
    while True:
        try:
            hook, ctx = _after_q.get(timeout=30)
        except Exception:
            continue
        try:
            dispatch(hook, dict(ctx, _async=True))
        except Exception:
            pass


def try_handle_command(cmd_name: str, cmd_arg: str, user_id: str) -> tuple[bool, str]:
    """命中插件指令则执行并自行发送回复，返回 (已处理, 未处理的原因)。

    原因不是给人看的装饰：补发队列要靠它分清「有插件接、这次卡死了」和「压根没人接」——
    前者值得退避重投，后者重投一万次也是沉默。以前两者都只返回 False，超时被记成
    「没有插件接这条指令」，一条本该重发的小票就此变成死信。
    """
    matched, err = False, ""
    for e in scan():
        try:
            if not e.usable():
                continue
            if (e.module is None or e.load_error) and not e.ensure_loaded():
                continue
            if cmd_name not in e.commands:
                continue
            matched = True
            ctx = make_ctx(username=user_id, content=cmd_arg)
            ret = _call_with_timeout(e.commands[cmd_name], (cmd_arg, ctx),
                                     e.timeout(cmd_name), f"plg-{e.id}-cmd")
            e.on_success()
            if isinstance(ret, str) and ret.strip():
                HOST_CAPS["send_cmd"](user_id, f"[命令]{cmd_name}", ret.strip())
            return True, "已处理"
        except Exception as ex:
            try:
                e.on_fail(f"指令{cmd_name}", ex)
            except Exception:
                pass
            err = f"{type(ex).__name__}: {ex}"
    return False, (f"插件执行异常：{err}" if matched else "没有插件接这条指令")


# ---------- 管理侧共用（_manager 用，不要求模块已加载） ----------
def list_installed():
    out = []
    for d in sorted(PKG_DIR.iterdir()):
        if not d.is_dir() or d.name.startswith(("_", ".")):
            continue
        if not _ID_RE.match(d.name) or not (d / "plugin.json").exists():
            continue
        try:
            mf = json.loads((d / "plugin.json").read_text("utf-8"))
        except Exception as e:
            mf = {"name": d.name, "_manifest_error": str(e)}
        try:
            st = json.loads((d / "state.json").read_text("utf-8"))
        except Exception:
            st = {}
        st.setdefault("enabled", True)
        st.setdefault("failed", False)
        size = 0
        for f in d.rglob("*"):
            if f.is_file():
                try:
                    size += f.stat().st_size
                except Exception:
                    pass
        ent = _entries.get(d.name)
        out.append({
            "id": d.name,
            "name": mf.get("name", d.name),
            "version": mf.get("version", ""),
            "author": mf.get("author", ""),
            "description": mf.get("description", ""),
            "permissions": mf.get("permissions", []),
            "settings_ui": mf.get("settings_ui", {}),
            "entry_exists": (d / mf.get("entry", "main.py")).exists(),
            "has_routes": (d / mf.get("routes", "routes.py")).exists(),
            "commands": sorted(ent.commands.keys()) if ent and ent.module else [],
            "hooks": sorted(ent.hooks.keys()) if ent and ent.module else
                     [h for h in mf.get("hooks", []) if h in
                      ("on_incoming", "augment_prompt", "on_before_send", "on_after_send")],
            "enabled": st.get("enabled", True),
            "failed": st.get("failed", False),
            "last_error": st.get("last_error", ""),
            "installed_at": st.get("installed_at", ""),
            "size_kb": round(size / 1024, 1),
        })
    return out


def set_enabled(pid: str, enabled: bool):
    if not _ID_RE.match(pid):
        raise ValueError("非法插件 id")
    f = PKG_DIR / pid / "state.json"
    if not (PKG_DIR / pid / "plugin.json").exists():
        raise FileNotFoundError("插件不存在")
    if not f.exists():   # 手工放入的插件还没有 state.json
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(
            {"installed_at": time.strftime("%Y-%m-%d %H:%M:%S")},
            ensure_ascii=False, indent=2), "utf-8")
    try:
        st = json.loads(f.read_text("utf-8"))
    except Exception:
        st = {}
    st.update({"enabled": bool(enabled)})
    if enabled:
        st.update({"failed": False, "consec_fail": 0, "last_error": ""})
    f.write_text(json.dumps(st, ensure_ascii=False, indent=2), "utf-8")
    e = _entries.get(pid)
    if e:
        e._read_state(force=True)
        if enabled and e.load_error:
            e.load_fail_ts = 0
            e.module = None
    return st
