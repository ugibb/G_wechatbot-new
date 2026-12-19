# -*- coding: utf-8 -*-
"""插件 SDK：宿主能力的受控封装。

插件代码只允许通过 on_startup(host) 拿到的 Host 对象与宿主交互；
禁止 import bot / wxbot / config_editor 内部符号——这是「删文件夹即卸载、
不留悬空引用」的结构性保证。
"""
from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

_PKG_ROOT = Path(__file__).resolve().parent          # plugins/


class Host:
    """每个插件一个实例，所有落盘路径锁定在该插件自己的目录内。"""

    def __init__(self, plugin_id: str, caps: dict):
        self.id = plugin_id
        self._caps = caps
        self.plugin_dir = _PKG_ROOT / plugin_id
        self.data_dir = self.plugin_dir / "data"
        self.log_dir = self.plugin_dir / "logs"
        self._logger = None

    # ---------- 日志 ----------
    @property
    def log(self) -> logging.Logger:
        if self._logger is None:
            lg = logging.getLogger(f"plugins.{self.id}")
            lg.setLevel(logging.DEBUG)
            lg.propagate = False
            if not lg.handlers:
                try:
                    self.log_dir.mkdir(parents=True, exist_ok=True)
                    h = RotatingFileHandler(
                        self.log_dir / "plugin.log", maxBytes=2_000_000,
                        backupCount=3, encoding="utf-8")
                    h.setFormatter(logging.Formatter(
                        "%(asctime)s %(levelname)s %(message)s"))
                    lg.addHandler(h)
                except Exception:
                    lg.addHandler(logging.NullHandler())
            self._logger = lg
        return self._logger

    # ---------- 能力（bot 进程内可用；WebUI 进程调用会抛 RuntimeError） ----------
    def _cap(self, name):
        fn = self._caps.get(name)
        if fn is None:
            raise RuntimeError(f"宿主能力 {name} 在当前进程不可用（仅 bot 进程有）")
        return fn

    def send_text(self, user: str, text: str) -> None:
        self._cap("send_text")(user, text)

    def send_file(self, user: str, path) -> None:
        self._cap("send_file")(user, str(path))

    def llm(self, messages: list, ) -> str:
        return self._cap("llm")(messages)

    def vision(self, image_path) -> str:
        return self._cap("vision")(str(image_path))

    def config(self, key: str, default=None):
        fn = self._caps.get("get_config")
        return fn(key, default) if fn else default

    def auto_reply(self, chat: str) -> int:
        """contacts.auto_reply 原值（0/1/2）；能力不可用时按 1（自动回复）放行。"""
        fn = self._caps.get("contact_auto_reply")
        try:
            return int(fn(chat)) if fn else 1
        except Exception:
            return 1

    # ---------- 持久化（两进程都可用，读写 plugins/<id>/data/settings.json） ----------
    def settings(self) -> dict:
        try:
            return json.loads((self.data_dir / "settings.json").read_text("utf-8"))
        except Exception:
            return {}

    def save_settings(self, new: dict) -> None:
        cur = self.settings()
        cur.update(new or {})
        self._atomic_write(self.data_dir / "settings.json",
                           json.dumps(cur, ensure_ascii=False, indent=2))

    def store(self, key: str, value) -> None:
        kv = self._load_kv()
        kv[key] = value
        self._atomic_write(self.data_dir / "kv.json",
                           json.dumps(kv, ensure_ascii=False))

    def load(self, key: str, default=None):
        return self._load_kv().get(key, default)

    def _load_kv(self) -> dict:
        try:
            return json.loads((self.data_dir / "kv.json").read_text("utf-8"))
        except Exception:
            return {}

    def data_path(self, *parts) -> Path:
        """在 data/ 内安全拼路径（拒绝 .. 与绝对路径）。"""
        p = self.data_dir.joinpath(*parts) if parts else self.data_dir
        resolved = p.resolve()
        if not str(resolved).startswith(str(self.data_dir.resolve())):
            raise ValueError("插件数据路径越界")
        resolved.parent.mkdir(parents=True, exist_ok=True)
        return resolved

    def tmp_path(self, name: str) -> Path:
        return self.data_path("tmp", name)

    @staticmethod
    def _atomic_write(p: Path, text: str) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(p)
