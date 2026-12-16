# -*- coding: utf-8 -*-
"""OpenAI 兼容文生图插件：/画图 <描述>。

设置（data/settings.json）：
  base_url  API 地址，默认 https://api.siliconflow.cn/v1
  api_key   Key（必填，WebUI 插件设置里填 sk-xxx）
  model     模型名，默认 Kwai-Kolors/Kolors
  size      尺寸，默认 1024x1024
  steps     推理步数（SiliconFlow 生效），默认 20
"""
import base64
import random

_host = None


def _cfg():
    s = _host.settings() if _host else {}
    return {
        "base_url": (s.get("base_url") or "https://api.siliconflow.cn/v1").rstrip("/"),
        "api_key": s.get("api_key") or "",
        "model": s.get("model") or "Kwai-Kolors/Kolors",
        "size": s.get("size") or "1024x1024",
        "steps": int(s.get("steps", 20)),
    }


def _generate(prompt, cfg):
    import requests
    body = {
        "model": cfg["model"],
        "prompt": prompt,
        "size": cfg["size"],
        "image_size": cfg["size"],
        "batch_size": 1,
        "num_inference_steps": cfg["steps"],
        "response_format": "b64_json",
    }
    r = requests.post(cfg["base_url"] + "/images/generations",
                      headers={"Authorization": f"Bearer {cfg['api_key']}"},
                      json=body, timeout=150)
    if r.status_code != 200:
        raise RuntimeError(f"API {r.status_code}: {r.text[:200]}")
    items = (r.json() or {}).get("data") or []
    if not items:
        raise RuntimeError("接口没返回图片")
    it = items[0]
    out = _host.tmp_path(f"img_{random.randint(100000, 999999)}.png")
    if it.get("b64_json"):
        out.write_bytes(base64.b64decode(it["b64_json"]))
    elif it.get("url"):
        img = requests.get(it["url"], timeout=60)
        img.raise_for_status()
        out.write_bytes(img.content)
    else:
        raise RuntimeError("返回里既无 b64_json 也无 url")
    return out


def on_startup(host):
    global _host
    _host = host
    host.log.info("image-gen 插件已启动")


def cmd_draw(arg, ctx):
    prompt = (arg or "").strip()
    if not _host:
        return "画图插件还没就绪"
    cfg = _cfg()
    if not cfg["api_key"]:
        return ("画图功能还没配 API Key：打开 WebUI「插件管理 → AI 文生图 → 设置」，"
                "填入 api_key（默认走 SiliconFlow，免费注册就能用）")
    if not prompt:
        return "想画什么？例如：/画图 一只戴墨镜的柴犬，赛博朋克风"
    user = ctx.get("username") or ctx.get("user_id")
    try:
        png = _generate(prompt, cfg)
        _host.send_file(user, png)
        _host.log.info(f"已发图给 {user}: {prompt[:40]}")
        try:
            png.unlink(missing_ok=True)
        except Exception:
            pass
        return None  # 图已发出，不再回文字
    except Exception as e:
        _host.log.warning(f"画图失败: {e}")
        return f"这张没画出来（{str(e)[:80]}），要不再试一次？"


COMMANDS = {"/画图": cmd_draw, "/draw": cmd_draw}
