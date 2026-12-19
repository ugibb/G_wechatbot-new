# -*- coding: utf-8 -*-
"""faster-whisper 本地语音转文字。

微信语音 → 从本地库取 SILK → silkdec 解成 WAV → whisper 转文字，
回填消息正文，后续对话流程无感知（不再依赖微信转文字）。

设置（data/settings.json）：
  model_size   tiny/base/small/medium，默认 base（首次会自动下模型，约 150MB）
  compute_type int8 / int8_float16 / float16，默认 int8（CPU 友好）
  language     语言，默认 zh；留空自动检测
  vad          语音活动过滤（跳过长静音），默认 true
  preload      启动时后台预热模型（避免第一条语音卡在下载），默认 true
"""
import os
import threading

# 国内直连 huggingface.co 超时，模型下载走镜像（已缓存则不联网）
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

_host = None
_model = None
_model_lock = threading.Lock()
_model_name = None
_fail_count = 0


def _cfg():
    s = _host.settings() if _host else {}
    return {
        "model_size": s.get("model_size", "base"),
        "compute_type": s.get("compute_type", "int8"),
        "language": s.get("language", "zh") or None,
        "vad": bool(s.get("vad", True)),
        "preload": bool(s.get("preload", True)),
    }


def _get_model(size, compute_type):
    """懒加载 + 进程内复用；模型换了名字会自动重载。"""
    global _model, _model_name
    with _model_lock:
        if _model is not None and _model_name == size:
            return _model
        from faster_whisper import WhisperModel
        _host.log.info(f"加载 whisper 模型 {size}（{compute_type}）…")
        _model = WhisperModel(size, compute_type=compute_type)
        _model_name = size
        _host.log.info("whisper 模型就绪")
        return _model


def _extract_audio(msg):
    """从消息对象取本地音频路径（.wav，解码器缺失时退回 .silk）。"""
    media = getattr(msg, "_media", None)
    chat = getattr(msg, "_chat", None)
    local_id = getattr(msg, "local_id", None)
    wxid = getattr(chat, "_wxid", None)
    if not (media and wxid and local_id is not None):
        return None
    save_dir = str(_host.data_path("voice"))
    return media.download_voice(wxid, local_id, save_dir=save_dir, to_wav=True)


def _transcribe(path, cfg):
    global _fail_count
    model = _get_model(cfg["model_size"], cfg["compute_type"])
    segments, _info = model.transcribe(
        path, language=cfg["language"], vad_filter=cfg["vad"], beam_size=1)
    text = "".join(seg.text for seg in segments).strip()
    _fail_count = 0
    return text


def transcribe_file(path):
    """供宿主引用解析复用：转写已归档的 wav。不可用/失败抛异常，调用方降级。"""
    if not _host or _fail_count >= 5:
        raise RuntimeError("whisper-stt 不可用")
    return _transcribe(path, _cfg())


def on_startup(host):
    global _host
    _host = host
    host.log.info("whisper-stt 插件已启动")
    if _cfg()["preload"]:
        def _warm():
            try:
                c = _cfg()
                _get_model(c["model_size"], c["compute_type"])
            except Exception as e:
                host.log.warning(f"模型预热失败（首次转文字时再试）: {e}")
        threading.Thread(target=_warm, daemon=True, name="whisper-warm").start()


def on_incoming(ctx):
    global _fail_count
    if not _host or _fail_count >= 5:
        return
    msg = ctx.get("msg")
    if msg is None or getattr(msg, "type", None) != "voice":
        return
    if (ctx.get("content") or "").strip():
        return  # 微信自带转文字已给出内容，不重复劳动
    try:
        cfg = _cfg()
        path = _extract_audio(msg)
        if not path:
            note = ""
            try:
                note = msg.voice_note()
            except Exception:
                pass
            _host.log.info(f"语音消息无可用音频，跳过转写（{note or '原因未知'}）")
            return
        try:
            text = _transcribe(path, cfg)
        finally:
            try:
                import os
                if path.endswith(".wav"):
                    os.remove(path)
            except Exception:
                pass
        if text:
            ctx["content"] = text
            _host.log.info(f"语音转文字成功（{len(text)}字）")
    except Exception as e:
        _fail_count += 1
        _host.log.warning(f"语音转文字失败: {e}")
