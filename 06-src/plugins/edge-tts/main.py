# -*- coding: utf-8 -*-
"""edge-tts 语音回复插件：文字回复发完后，按概率再补一条语音（mp3 文件）。

设置（data/settings.json，WebUI 插件页可直接编辑）：
  voice        音色，默认 zh-CN-XiaoxiaoNeural
  rate         语速偏移，如 "+10%"
  probability  自动发语音概率 0-100，默认 35
  max_chars    超过此字数不发语音，默认 120
  private_only 仅私聊发语音，默认 true
  auto         总开关，false = 只响应 /语音 指令
"""
import asyncio
import random
import re

_host = None
_edge_tts = None
_warned = False


def _load_settings():
    s = _host.settings() if _host else {}
    return {
        "voice": s.get("voice", "zh-CN-XiaoxiaoNeural"),
        "rate": s.get("rate", "+4%"),
        "probability": float(s.get("probability", 35)),
        "max_chars": int(s.get("max_chars", 120)),
        "private_only": bool(s.get("private_only", True)),
        "auto": bool(s.get("auto", True)),
    }


def _clean(text: str) -> str:
    """去掉表情符号、括号动作、markdown 痕迹，只留适合朗读的话。"""
    text = re.sub(r"[（(\[【][^）)\]】]{1,40}[)）\]】]", "", text)
    text = re.sub(r"[*_`#>~]", "", text)
    text = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _ensure_lib():
    global _edge_tts, _warned
    if _edge_tts is None:
        try:
            import edge_tts as _m
            _edge_tts = _m
        except Exception as e:
            if not _warned and _host:
                _host.log.warning(f"edge-tts 库不可用（pip install edge-tts）: {e}")
                _warned = True
            return None
    return _edge_tts


def _synth(text: str, cfg: dict):
    lib = _ensure_lib()
    if lib is None:
        return None
    out = _host.tmp_path(f"voice_{random.randint(1000, 9999)}.mp3")
    async def _run():
        await lib.Communicate(text, voice=cfg["voice"], rate=cfg["rate"]).save(str(out))
    try:
        asyncio.run(_run())
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(_run())
        finally:
            loop.close()
    return out if out.exists() and out.stat().st_size > 1024 else None


def _voice_for(user: str, text: str) -> bool:
    cfg = _load_settings()
    body = _clean(text)
    if not body or len(body) > cfg["max_chars"]:
        return False
    try:
        mp3 = _synth(body, cfg)
        if not mp3:
            return False
        _host.send_file(user, mp3)
        mp3.unlink(missing_ok=True)
        _host.log.info(f"已发语音给 {user}（{len(body)}字）")
        return True
    except Exception as e:
        if _host:
            _host.log.warning(f"语音发送失败: {e}")
        return False


def on_startup(host):
    global _host
    _host = host
    host.log.info("edge-tts 插件已启动")


def on_after_send(ctx):
    if not _host:
        return
    cfg = _load_settings()
    if not cfg["auto"]:
        return
    if ctx.get("welcome_quiet"):   # 刚接入的新好友静默期：欢迎小票才发完，别追一条语音
        return
    if cfg["private_only"] and ctx.get("is_group"):
        return
    if random.uniform(0, 100) >= cfg["probability"]:
        return
    _voice_for(ctx.get("username") or ctx.get("user_id"), ctx.get("reply") or "")


def cmd_voice(arg, ctx):
    """/语音 [文字]：立刻用语音说话；无参数时朗读上一条回复。"""
    if not _host:
        return "语音插件还没初始化好"
    text = (arg or "").strip() or (ctx.get("content") or "").strip()
    user = ctx.get("username") or ctx.get("user_id")
    if text and _voice_for(user, text):
        return None  # 语音已发出，不再回文字
    return "刚才那句没能变成语音，稍后再试～"


COMMANDS = {"/语音": cmd_voice}
