# -*- coding: utf-8 -*-
"""插件管理后端：/plugins 页面 + /api/plugins* REST（运行在 WebUI 进程）。

bot 进程与本进程通过 plugins/<id>/state.json 协调：启停即时生效于消息管线
（加载器每次调度前按 mtime 重读）；页面路由变更需重启 WebUI。
"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from pathlib import Path

from flask import jsonify, request, send_file

from plugins import _loader
from plugins._sdk import Host

PKG_DIR = _loader.PKG_DIR
STAGING = PKG_DIR / ".staging"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,40}$")
_JOBS: dict = {}
_market_cache: dict = {}
_MARKET_TTL = 600

_GITHUB_URL = re.compile(
    r"github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?(?:$|/tree/|/releases)")


def _bad(msg, code=400):
    return jsonify({"ok": False, "error": msg}), code


def _valid_id(pid):
    return bool(pid and _ID_RE.match(pid)) and (PKG_DIR / pid).is_dir()


# ==================== 路由注册 ====================
def register_routes(app):
    @app.route("/api/plugins")
    def plg_api_list():
        return jsonify({"ok": True, "plugins": _loader.list_installed()})

    @app.route("/api/plugins/scan", methods=["POST"])
    def plg_api_scan():
        _loader.scan(force=True)
        return jsonify({"ok": True, "plugins": _loader.list_installed()})

    @app.route("/api/plugins/<pid>/enable", methods=["POST"])
    def plg_api_enable(pid):
        try:
            _loader.set_enabled(pid, True)
            return jsonify({"ok": True})
        except Exception as e:
            return _bad(str(e))

    @app.route("/api/plugins/<pid>/disable", methods=["POST"])
    def plg_api_disable(pid):
        try:
            _loader.set_enabled(pid, False)
            return jsonify({"ok": True})
        except Exception as e:
            return _bad(str(e))

    @app.route("/api/plugins/<pid>/uninstall", methods=["POST"])
    def plg_api_uninstall(pid):
        if not _valid_id(pid):
            return _bad("插件不存在")
        backup = bool((request.json or {}).get("backup", True))
        body = None
        if backup:
            body = _zip_dir(PKG_DIR / pid, f"{pid}-{time.strftime('%Y%m%d-%H%M%S')}.zip")
        _loader.drop_plugin(pid)
        shutil.rmtree(PKG_DIR / pid, ignore_errors=True)
        if body is not None:
            resp = send_file(body[0], mimetype="application/zip",
                             as_attachment=True, download_name=body[1])
            resp.call_on_close(body[0].close)
            return resp
        return jsonify({"ok": True})

    @app.route("/api/plugins/<pid>/export")
    def plg_api_export(pid):
        if not _valid_id(pid):
            return _bad("插件不存在")
        buf, name = _zip_dir(PKG_DIR / pid, f"{pid}.zip")
        resp = send_file(buf, mimetype="application/zip",
                         as_attachment=True, download_name=name)
        resp.call_on_close(buf.close)
        return resp

    @app.route("/api/plugins/<pid>/log")
    def plg_api_log(pid):
        if not _valid_id(pid):
            return _bad("插件不存在")
        tail = min(int(request.args.get("tail", 200)), 2000)
        f = PKG_DIR / pid / "logs" / "plugin.log"
        if not f.exists():
            return jsonify({"ok": True, "log": ""})
        try:
            lines = f.read_text("utf-8", errors="replace").splitlines()
            return jsonify({"ok": True, "log": "\n".join(lines[-tail:])})
        except Exception as e:
            return _bad(str(e))

    @app.route("/api/plugins/<pid>/settings", methods=["GET", "POST"])
    def plg_api_settings(pid):
        if not _valid_id(pid):
            return _bad("插件不存在")
        h = Host(pid, {})
        if request.method == "GET":
            return jsonify({"ok": True, "settings": h.settings()})
        data = request.json or {}
        if not isinstance(data, dict):
            return _bad("设置必须是 JSON 对象")
        h.save_settings(data)
        return jsonify({"ok": True})

    # ---------- 市场 / 源 ----------
    @app.route("/api/plugins/sources", methods=["GET", "POST", "DELETE"])
    def plg_api_sources():
        f = PKG_DIR / "_sources.json"
        try:
            srcs = json.loads(f.read_text("utf-8"))
        except Exception:
            srcs = []
        if request.method == "GET":
            return jsonify({"ok": True, "sources": srcs})
        body = request.json or {}
        if request.method == "DELETE":
            srcs = [s for s in srcs if s.get("name") != body.get("name")]
        else:
            name, url = body.get("name", "").strip(), body.get("url", "").strip()
            if not name or not url.startswith(("http://", "https://")):
                return _bad("需要名称和 http(s) 的 index.json 地址")
            probe = _fetch_index(url)
            if probe is None:
                return _bad("该地址拉取/解析 index.json 失败，请检查内容格式")
            srcs = [s for s in srcs if s.get("name") != name]
            srcs.append({"name": name, "url": url})
        f.write_text(json.dumps(srcs, ensure_ascii=False, indent=2), "utf-8")
        return jsonify({"ok": True, "sources": srcs})

    @app.route("/api/plugins/market")
    def plg_api_market():
        q = (request.args.get("q") or "").strip().lower()
        src = request.args.get("source") or ""
        items = []
        for s in _load_sources():
            if src and s["name"] != src:
                continue
            plugins = _fetch_index(s["url"]) or []
            for p in plugins:
                text = " ".join(str(p.get(k, "")) for k in
                                ("name", "id", "description", "tags", "author")).lower()
                if q and q not in text:
                    continue
                p = dict(p)
                p["_source"] = s["name"]
                items.append(p)
        installed = {x["id"]: x.get("version") for x in _loader.list_installed()}
        for p in items:
            p["installed_version"] = installed.get(p.get("id"))
        return jsonify({"ok": True, "items": items})

    @app.route("/api/plugins/install", methods=["POST"])
    def plg_api_install():
        body = request.json or {}
        itype = body.get("type")  # url | github | dir
        ref = (body.get("ref") or "").strip()
        if itype not in ("url", "github", "dir"):
            return _bad("type 需为 url/github/dir")
        if itype == "dir" and not (PKG_DIR / ref).is_dir():
            return _bad("本地目录不存在（应为已拷入 plugins/ 的文件夹名，先点扫描）")
        if itype == "url" and not ref.startswith(("http://", "https://")):
            return _bad("需要 http(s) 直链")
        if itype == "github" and not _GITHUB_URL.search(ref):
            return _bad("需要 GitHub 仓库地址")
        jid = uuid.uuid4().hex[:8]
        _set_job(jid, status="running", step="下载", error="")
        if itype == "dir":
            threading.Thread(target=_install_job_dir, args=(jid, ref),
                             daemon=True, name=f"plg-install-{jid}").start()
        else:
            threading.Thread(target=_install_job_url, args=(jid, ref),
                             daemon=True, name=f"plg-install-{jid}").start()
        return jsonify({"ok": True, "job": jid})

    @app.route("/api/plugins/install_upload", methods=["POST"])
    def plg_api_install_upload():
        file = request.files.get("file")
        if not file or not file.filename.lower().endswith(".zip"):
            return _bad("请上传 .zip 插件包")
        jid = uuid.uuid4().hex[:8]
        tmp = Path(tempfile.mkdtemp(prefix="plg_upload_"))
        upath = tmp / "upload.zip"
        file.save(str(upath))
        _set_job(jid, status="running", step="校验", error="")
        threading.Thread(target=_install_job_pkg, args=(jid, upath, tmp),
                         daemon=True, name=f"plg-install-{jid}").start()
        return jsonify({"ok": True, "job": jid})

    @app.route("/api/plugins/jobs/<jid>")
    def plg_api_job(jid):
        return jsonify({"ok": True, "job": _JOBS.get(jid, {"status": "unknown"})})

    # ---------- 插件自带页面（enabled 且含 routes.py 时挂载） ----------
    for info in _loader.list_installed():
        if not info["enabled"] or not info["has_routes"]:
            continue
        try:
            import importlib.util as _ilu
            rp = PKG_DIR / info["id"] / "routes.py"
            spec = _ilu.spec_from_file_location(f"plugins_{info['id']}_routes", rp)
            mod = _ilu.module_from_spec(spec)
            spec.loader.exec_module(mod)
            if callable(getattr(mod, "register", None)):
                mod.register(app, Host(info["id"], {}))
        except Exception as e:
            print(f"[插件] {info['id']} 页面路由注册失败: {e}")


# ==================== 工具 ====================
def _load_sources():
    try:
        return json.loads((PKG_DIR / "_sources.json").read_text("utf-8"))
    except Exception:
        return []


def _fetch_index(url):
    now = time.time()
    hit = _market_cache.get(url)
    if hit and now - hit[0] < _MARKET_TTL:
        return hit[1]
    try:
        import requests
        r = requests.get(url, timeout=15)
        r.raise_for_status()
        data = r.json()
        plugins = data.get("plugins") if isinstance(data, dict) else data
        if not isinstance(plugins, list):
            return None
        out = [p for p in plugins if isinstance(p, dict) and p.get("id")]
    except Exception:
        return None
    _market_cache[url] = (now, out)
    return out


def _zip_dir(d: Path, name: str):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in d.rglob("*"):
            if f.is_file():
                z.write(f, f.relative_to(d.parent))
    buf.seek(0)
    return buf, name


def _set_job(jid, **kw):
    job = _JOBS.setdefault(jid, {"status": "running", "step": "", "error": "",
                                 "steps_done": [], "ts": time.time()})
    job.update(kw)
    if job.get("status") in ("done", "failed"):
        job["finished_at"] = time.time()
    if kw.get("step") and kw.get("status") == "running":
        if kw["step"] not in job["steps_done"]:
            job["steps_done"].append(kw["step"])
    threading.Timer(600, lambda: _JOBS.pop(jid, None)).start()


def _safe_extract(zpath, dest: Path):
    with zipfile.ZipFile(zpath) as z:
        total = sum(i.file_size for i in z.infolist())
        if total > 300 * 1024 * 1024:
            raise ValueError("解压体积超过 300MB，拒绝")
        for info in z.infolist():
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or ".." in Path(name).parts:
                raise ValueError(f"zip 含非法路径: {name}")
        z.extractall(dest)


def _find_plugin_root(base: Path):
    """在解包目录里找含 plugin.json 的目录（容忍仓库 zip 的外层文件夹）。"""
    cands = []
    for mf in base.rglob("plugin.json"):
        p = mf.parent
        if p == base or len(p.relative_to(base).parts) <= 2:
            cands.append(p)
    return cands


def _validate(pdir: Path):
    try:
        mf = json.loads((pdir / "plugin.json").read_text("utf-8"))
    except Exception as e:
        raise ValueError(f"plugin.json 不合法: {e}")
    pid = pdir.name
    if not _ID_RE.match(pid):
        raise ValueError(f"目录名不是合法插件 id: {pid}")
    if not (pdir / mf.get("entry", "main.py")).exists():
        raise ValueError(f"入口文件缺失: {mf.get('entry', 'main.py')}")
    return mf


def _finalize(jid, pdir: Path, mf: dict):
    pid = pdir.name
    dest = PKG_DIR / pid
    if (dest / "state.json").exists():
        st = json.loads((dest / "state.json").read_text("utf-8"))
        st.update({"failed": False, "last_error": "", "consec_fail": 0})
        (pdir / "state.json").write_text(
            json.dumps(st, ensure_ascii=False, indent=2), "utf-8")
    else:
        (pdir / "state.json").write_text(json.dumps(
            {"enabled": True, "installed_at": time.strftime("%Y-%m-%d %H:%M:%S")},
            ensure_ascii=False, indent=2), "utf-8")
    _set_job(jid, step="安装依赖")
    req = pdir / "requirements.txt"
    if req.exists():
        r = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", str(req), "-q"],
            capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise ValueError("pip 依赖安装失败: "
                             + (r.stderr or r.stdout)[-400:])
    old_data = dest / "data"
    keep = None
    if dest.exists() and old_data.exists():          # 升级：保留数据
        keep = Path(tempfile.mkdtemp(prefix="plg_data_")) / "data"
        shutil.move(str(old_data), str(keep))
    had = dest.exists()
    if had:
        shutil.rmtree(dest)
    shutil.move(str(pdir), str(dest))
    if keep:
        shutil.move(str(keep), str(dest / "data"))
    _loader.scan(force=True)
    _set_job(jid, status="done", step="启用",
             error="", plugin=pid, version=mf.get("version", ""))


def _install_job_url(jid, ref):
    work = Path(tempfile.mkdtemp(prefix="plg_job_"))
    try:
        m = _GITHUB_URL.search(ref)
        if m and "github" in ref:
            o, r = m.group(1), m.group(2)
            ref = f"https://codeload.github.com/{o}/{r}/zip/refs/heads/main"
        _set_job(jid, step="下载", url=ref)
        import requests
        r = requests.get(ref, timeout=180, stream=True)
        r.raise_for_status()
        zpath = work / "pkg.zip"
        size = 0
        with open(zpath, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                size += len(chunk)
                if size > 300 * 1024 * 1024:
                    raise ValueError("下载体积超过 300MB，中止")
                f.write(chunk)
        _install_job_pkg(jid, zpath, work)
    except Exception as e:
        _set_job(jid, status="failed", error=str(e)[:500])
        shutil.rmtree(work, ignore_errors=True)


def _install_job_pkg(jid, zpath: Path, work: Path):
    try:
        _set_job(jid, step="校验")
        base = work / "ext"
        base.mkdir()
        _safe_extract(zpath, base)
        cands = _find_plugin_root(base)
        if not cands:
            raise ValueError("包里找不到 plugin.json（不是有效插件包）")
        if len(cands) > 1:
            raise ValueError(f"包里有多个插件目录({len(cands)}个)，请分别打包")
        pdir = cands[0]
        mf = _validate(pdir)
        _finalize(jid, pdir, mf)
    except Exception as e:
        _set_job(jid, status="failed", error=str(e)[:500])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _install_job_dir(jid, pid):
    work = Path(tempfile.mkdtemp(prefix="plg_job_"))
    try:
        _set_job(jid, step="校验")
        src = PKG_DIR / pid
        pdir = work / pid
        shutil.copytree(src, pdir)
        mf = _validate(pdir)
        _finalize(jid, pdir, mf)
    except Exception as e:
        _set_job(jid, status="failed", error=str(e)[:500])
    finally:
        shutil.rmtree(work, ignore_errors=True)
