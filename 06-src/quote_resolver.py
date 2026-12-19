# -*- coding: utf-8 -*-
"""引用媒体解析：让被引用的图片/语音内容对模型可见。

闭环：定位原消息 → 复用识别缓存 → 按需补解析 → 结果回写 → 拼装/降级。
开关 ENABLE_QUOTE_MEDIA_RESOLUTION（默认关），由 bot.py 动态读取后调用。
方案与验收见 02-doc/00-issue/20261219-001。
"""
import logging
import os
import threading
import time

import assistant_bridge as bridge
import assistant_store as store

logger = logging.getLogger(__name__)

_QUOTE_TEXT_MAX = 300
_QUOTE_PARSE_TIMEOUT = 30

_inflight_lock = threading.Lock()
_inflight: set = set()

_KIND_LABEL = {"image": "图片", "voice": "语音", "emoji": "动画表情",
               "video": "视频"}


def _media_abs(row: dict) -> str:
    rel = str(row.get("media_path") or "")
    if not rel:
        return ""
    p = os.path.join(str(store.MEDIA_DIR), rel)
    return p if os.path.isfile(p) else ""


def _strip_prefix(text):
    for prefix in ("发送了图片：", "发送了表情包："):
        if text.startswith(prefix):
            return text[len(prefix):].strip()
    return text


def _parse_image(path, recognize_image):
    text = recognize_image(path, False, timeout=_QUOTE_PARSE_TIMEOUT) or ""
    return _strip_prefix(text)


def _parse_voice(path):
    from plugins import _loader as _plg
    mod = _plg.get_module("whisper-stt")
    fn = getattr(mod, "transcribe_file", None) if mod else None
    if not callable(fn):
        return ""
    return fn(path) or ""


# 按需补解析 dispatch。视频解析预留口：后期视频文件解析功能落地后
# 在此注册 "video": handler（归档本体在 row.media_path）。
_PARSERS = {"image": _parse_image, "emoji": _parse_image, "voice": _parse_voice}


def _save_recognition(row_id: int, text: str, source: str):
    try:
        cur = store.get_message(row_id) or {}
        meta = store._json_loads(cur.get("media_meta") or "{}", {}) or {}
        meta["recognized_text"] = text[:2000]
        meta["recognized_source"] = source
        meta["recognized_ts"] = int(time.time())
        store.update_message_media(row_id, media_meta=meta)
    except Exception as e:
        logger.debug(f"引用解析回写失败(忽略): {e}")


def resolve(msg, chat_name: str, recognize_image, *, image_enabled: bool):
    """返回引用前缀文本（bot 侧再拼「: 用户新话」）；返回 None 走原朴素引用路径。

    只处理媒体类引用；文本/链接/文件引用维持原行为。
    """
    ref = bridge._refermsg_of(bridge._raw_xml(msg))
    kind = str(ref.get("kind") or "")
    if kind not in _KIND_LABEL:
        return None
    label = _KIND_LABEL[kind]
    who = ref.get("name") or bridge._name_of_wxid(ref.get("wxid") or "") or ""
    owner = f"{who}的" if who else ""

    row = bridge._quote_original(chat_name, ref)
    if row is None:
        return f"[引用了一条{label}消息，原文不可考]"

    meta = store._json_loads(row.get("media_meta") or "{}", {}) or {}
    cached = _strip_prefix(str(meta.get("recognized_text") or "").strip())
    if cached:
        return f"[引用{owner}{label}，内容：{cached[:_QUOTE_TEXT_MAX]}]"

    if kind == "video":
        return f"[引用了一条{label}消息]"

    parser = _PARSERS.get(kind)
    if parser is None:
        return f"[引用了一条{label}消息]"
    if kind in ("image", "emoji") and not image_enabled:
        return f"[引用了一条{label}消息，识图未开启]"
    path = _media_abs(row)
    if not path:
        return f"[引用了一条{label}消息，本体文件缺失]"

    rid = int(row["id"])
    with _inflight_lock:
        if rid in _inflight:
            return f"[引用了一条{label}消息，正在识别中]"
        _inflight.add(rid)
    try:
        text = (_parse_voice(path) if kind == "voice"
                else _parse_image(path, recognize_image))
        text = (text or "").strip()
        if not text:
            return f"[引用了一条{label}消息，无法识别内容]"
        _save_recognition(rid, text, "quote-resolver")
        logger.info(f"引用媒体补解析成功（{kind}，{len(text)}字），已回写原消息")
        return f"[引用{owner}{label}，内容：{text[:_QUOTE_TEXT_MAX]}]"
    except Exception as e:
        logger.warning(f"引用媒体补解析失败（{kind}）: {e}")
        return f"[引用了一条{label}消息，无法识别内容]"
    finally:
        with _inflight_lock:
            _inflight.discard(rid)