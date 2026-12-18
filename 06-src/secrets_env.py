# -*- coding: utf-8 -*-
"""密钥外置：把 06-src/.env 里的真实值填进 config.py 的空白项。

为什么不在 config.py 里写 `KEY = _env("KEY")`：配置编辑器是按「`名字 = 字面量`」这种行
去解析和回写 config.py 的（见 config_editor.parse_config / update_config），一旦那行变成
函数调用，WebUI 保存设置时就会把调用式原样写成字符串字面量，密钥直接失效。所以 config.py
里的密钥行始终是普通字面量，真实值由本模块在 config 模块体执行完之前补上。

规则（保守，避免 .env 反过来改动程序行为）：
  - 只补 config.py 里**已存在**且值为空/还是占位符的大写项，已有真值的一律以 config.py 为准；
  - 同时把 .env 全部键导出到 os.environ，供插件和子进程读取；
  - .env 不存在就当没这回事（保持原有行为），不抛异常拖垮启动。
"""
from __future__ import annotations

import os
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent / ".env"

# 历史占位符：这些等于没填，让 .env 顶上
_BLANKS = {"", "your_api_key", "your_password", "your-api-key", "sk-xxx", "YOUR_KEY"}


def _strip_quote(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def read_env_file(path: Path | None = None) -> dict:
    """极简 .env 解析：KEY=VALUE，# 注释，空行忽略，允许 export 前缀和引号。"""
    p = path or ENV_PATH
    out = {}
    try:
        text = p.read_text(encoding="utf-8-sig")
    except Exception:
        return out
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k:
            out[k] = _strip_quote(v)
    return out


def apply(ns: dict, path: Path | None = None) -> list:
    """把 .env 的值补进 config 的命名空间，返回实际填充的键名。"""
    data = read_env_file(path)
    if not data:
        return []
    filled = []
    for k, v in data.items():
        os.environ.setdefault(k, v)
        if k not in ns or not v:
            continue
        cur = ns[k]
        if not isinstance(cur, str):
            continue
        if cur.strip().lower() in _BLANKS:
            ns[k] = v
            filled.append(k)
    return filled
