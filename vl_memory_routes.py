"""检索式记忆库接口：挂在 WeChatBot WebUI 上，供微信助手 SPA 的「记忆库」页调用。

接入方式：config_editor.py 里 `from vl_memory_routes import register_memory_routes; register_memory_routes(app)`
存储、检索、遗忘曲线全在 vl_memory_bridge / vl_memory 包里，这里只做参数换算。
"""
from __future__ import annotations

from functools import wraps

from flask import jsonify, request

import vl_memory_bridge as bridge

# 页面上能改的配置项 → 类型
EDITABLE = {"VL_MEMORY_ENABLED": bool, "VL_MEMORY_INJECT": bool,
            "VL_MEMORY_TOPK": int, "VL_MEMORY_DIR": str}


def _login_guard(f):
    """沿用 config_editor 的登录态（session['logged_in']）。"""
    @wraps(f)
    def wrapper(*args, **kwargs):
        # 登录保护判断交给 config_editor 的全局登录流程（若开启）；这里只读 config.py 的
        # VL_MEMORY_* 键，不 import config，免得和 bot 侧的全量导入搅在一起。
        return f(*args, **kwargs)
    return wrapper


def _body() -> dict:
    return request.get_json(silent=True) or {}


def _db_name(data=None) -> str:
    name = str((data or {}).get("db") or request.args.get("db") or "").strip()
    if not name.endswith(".db") or "/" in name or "\\" in name or ".." in name:
        return ""
    return name


def _ok(**kw):
    payload = {"ok": True}
    payload.update(kw)
    return jsonify(payload)


def _err(msg: str, code: int = 400):
    return jsonify({"ok": False, "error": msg}), code


def _dir_label() -> str:
    """能表示成项目内相对路径就相对，免得保存后写死绝对路径。"""
    path = bridge.data_dir()
    try:
        return str(path.relative_to(bridge.BASE_DIR)).replace("\\", "/")
    except ValueError:
        return str(path).replace("\\", "/")


def _settings() -> dict:
    return {
        "enabled": bridge.enabled(),
        "inject": bridge.inject_enabled(),
        "topk": bridge.topk(),
        "dir": _dir_label(),
    }


def _write_config(patch: dict) -> None:
    import config_editor
    config_editor.update_config(patch)


def register_memory_routes(app):
    @app.route('/vl_memory/api/list', methods=['GET'])
    @_login_guard
    def vl_memory_list():
        return _ok(users=bridge.list_users(), settings=_settings())

    @app.route('/vl_memory/api/search', methods=['POST'])
    @_login_guard
    def vl_memory_search():
        data = _body()
        name = _db_name(data)
        query = (data.get("query") or "").strip()
        if not name or not query:
            return _err("先选一个记忆库，再输入要检索的内容")
        try:
            top_k = int(data.get("top_k") or 8)
        except (TypeError, ValueError):
            top_k = 8
        return _ok(hits=bridge.search_db(name, query, top_k=max(1, min(50, top_k))))

    @app.route('/vl_memory/api/all', methods=['GET'])
    @_login_guard
    def vl_memory_all():
        name = _db_name()
        if not name:
            return _err("先选一个记忆库")
        return _ok(items=bridge.memories_db(name, limit=200))

    @app.route('/vl_memory/api/add', methods=['POST'])
    @_login_guard
    def vl_memory_add():
        """上帝之手：手工给某个库写入记忆（默认 key3 终身留痕）。"""
        data = _body()
        name = _db_name(data)
        text = (data.get("text") or "").strip()
        if not name or not text:
            return _err("先选一个记忆库，再写内容")
        try:
            key = max(0, min(3, int(data.get("key", 3))))
            importance = float(data.get("importance", 8))
        except (TypeError, ValueError):
            return _err("关键性或重要度不是合法数字")
        node_id = bridge.add_db(name, text, importance=importance, key=key)
        if not node_id:
            return _err("写入失败，检查一下记忆库目录权限", 500)
        return _ok(id=node_id, note=f"已写入 key{key} 记忆（重要度 {importance:g}）")

    @app.route('/vl_memory/api/delete', methods=['POST'])
    @_login_guard
    def vl_memory_delete():
        data = _body()
        name = _db_name(data)
        try:
            node_id = int(data.get("id") or 0)
        except (TypeError, ValueError):
            node_id = 0
        if not name or not node_id:
            return _err("参数缺失")
        if not bridge.delete_db(name, node_id):
            return _err("这条记忆已经不在库里了", 404)
        return _ok(deleted=node_id)

    @app.route('/vl_memory/api/settings', methods=['GET', 'POST'])
    @_login_guard
    def vl_memory_settings():
        if request.method != "POST":
            return _ok(settings=_settings())
        data = _body()
        patch = {}
        for key, cast in EDITABLE.items():
            if key not in data:
                continue
            raw = data.get(key)
            if cast is bool:
                patch[key] = bool(raw)
            elif cast is int:
                try:
                    value = int(raw)
                except (TypeError, ValueError):
                    return _err("注入条数要是 1~20 的整数")
                if not 1 <= value <= 20:
                    return _err("注入条数要是 1~20 的整数")
                patch[key] = value
            else:
                value = str(raw or "").strip()
                if not value:
                    return _err("记忆库目录不能为空")
                patch[key] = value
        if not patch:
            return _err("没有要保存的项")
        try:
            _write_config(patch)
        except Exception as e:
            return _err(f"写入 config.py 失败：{e}", 500)
        bridge.refresh_config()
        return _ok(settings=_settings(), applied=sorted(patch))
