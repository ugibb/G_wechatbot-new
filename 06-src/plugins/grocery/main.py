# -*- coding: utf-8 -*-
"""买菜与营养管家 · 微信侧适配层。

领域逻辑全在 `grocery_core/`（二期整体搬服务域），本文件只做三件事：
绑定 Host 能力、注册指令、把消息钩子接进 bot 的回复链路。

指令（微信里发）：
  /买菜            三段式采购提案（家里缺的 / 建议加购 / 为什么这么买）
  /记缺 鸡蛋2斤、牛奶 明天     登记缺货
  /状态 老大 有点积食          记家庭近期动态
  /清单            看有效清单；`/清单 删 鸡蛋` 作废单项；`/清单 清` 全清
  /档案            看档案；`/档案 目标 全家 需易消化`、`/档案 忌口 香菜`、`/档案 喜好 老二 爱吃虾`

回复形态（两层，见 §16、§18）：执行类动作**和采购提案**都 = 一张小票 PNG（标准化结果：动作/品名/数量/计划/有效期/凭据编号）
+ 一句口语气泡。有效期天数、清单余量这类参数只上小票，绝不写进聊天气泡，也不出现斜杠指令。
提案的小票是「今日买菜单」：家里缺的、今天建议加购分两组明细，推荐理由整段进备注区，
不再像以前那样把三段拆成 4 个气泡刷屏（一次提案少 2 次 UI 调用）。

设置（data/settings.json，WebUI「插件管理 → 买菜管家 → 设置」）：
  family_id / ttl_days / event_ttl_days
  nl.enabled 自然语言随口记开关，nl.keywords 预筛词，nl.min_chars 最短字数
  inject.enabled 日常聊天注入家庭备忘，inject.max_items 注入条数上限
  plan.recommend_n 建议加购样数，plan.taboo_retry 忌口违规时重写一次
  receipt.enabled 执行回执走 PNG 小票（关掉则退回行式文字），receipt.width 小票输出像素宽
                  （默认 1080：竖幅 + 手机全宽气泡的分辨率，短回执会自动放大字号填满竖幅）
  receipt.plan 采购提案也出「今日买菜单」（关掉退回三段纯文字）
"""
import re
import threading
import time

import grocery_receipt as RC
from grocery_core import GroceryCore

_host = None
_core = None
_core_lock = threading.Lock()
_seen = {}
_SEEN_TTL = 120

_DEFAULTS = {
    "family_id": "default_home",
    "members": ["全家", "老大", "老二"],
    "ttl_days": 5,
    "event_ttl_days": 7,
    "nl": {
        "enabled": True,
        "min_chars": 2,
        "max_chars": 120,
        "keywords": ["缺", "没了", "用完", "快用完", "见底", "买", "菜场", "超市",
                     "积食", "咳嗽", "上火", "拉肚子", "发烧", "忌口", "不吃",
                     "吃过", "做饭", "晚饭", "早饭", "不用买", "别买", "买过了",
                     "已经有了", "划掉"],
    },
    "inject": {"enabled": True, "max_items": 6},
    "plan": {"recommend_n": 3, "taboo_retry": True},
    "receipt": {"enabled": True, "width": 1080, "plan": True},
}


# ---------------------------------------------------------------- 基础设施
def _seed_settings():
    """只补缺失键（分组里新加的一级子键也要补，否则设置表单看不到），绝不覆盖用户改过的值。"""
    try:
        cur = _host.settings()
        missing = {}
        for k, v in _DEFAULTS.items():
            if k not in cur:
                missing[k] = v
            elif isinstance(v, dict) and isinstance(cur.get(k), dict):
                sub = {sk: sv for sk, sv in v.items() if sk not in cur[k]}
                if sub:
                    merged = dict(cur[k])
                    merged.update(sub)
                    missing[k] = merged
        if missing:
            _host.save_settings(missing)
    except Exception as e:
        if _host:
            _host.log.warning(f"默认设置写入失败: {e}")


def _settings():
    try:
        return _host.settings() if _host else {}
    except Exception:
        return {}


def _core_get():
    global _core
    if _core is not None:
        return _core
    with _core_lock:
        if _core is None and _host:
            _core = GroceryCore(_host.data_path("grocery.db"),
                                llm=lambda messages: _host.llm(messages),
                                settings=_settings)
    return _core


def _chat(ctx):
    return (ctx or {}).get("username") or (ctx or {}).get("user_id")


def _send(ctx, text):
    """单气泡直发（宿主会按换行拆多条），失败退回宿主发送。"""
    user = _chat(ctx)
    wx = _host._caps.get("wx") if _host else None
    if wx is not None and user:
        try:
            wx.SendMsg(msg=text, who=user)
            return ""
        except Exception as e:
            _host.log.warning(f"直发失败，改用宿主发送: {e}")
    if user:
        try:
            _host.send_text(user, text)
            return ""
        except Exception as e:
            _host.log.warning(f"宿主发送失败: {e}")
    return text


def _receipt_cfg():
    return _settings().get("receipt") or {}


def _send_receipt(ctx, rec):
    """小票走 PNG（微信气泡是比例字体，排版对不齐）。失败返回 False，由 _reply 降级。"""
    user = _chat(ctx)
    png = None
    if not (user and rec):
        return False
    try:
        name = "receipt_%s_%s.png" % (int(time.time() * 1000) % 1000000, (rec.get("rid") or "x")[-3:])
        png = _host.tmp_path(name)
        RC.render(rec, png, width=int(_receipt_cfg().get("width", 1080)))
        _host.send_file(user, png)
        return True
    except Exception as e:
        _host.log.warning(f"小票渲染或发送失败，改用文字回执: {e}")
        return False
    finally:
        try:
            if png is not None and png.exists():
                png.unlink()
        except Exception:
            pass


def _reply(ctx, say, rec=None):
    """固定回复形态：先小票（标准化执行结果，参数只在这张图上），再一句口语。
    图片这条通道不可用（关了、渲染挂了、发送挂了）就退成行式文字回执，绝不空手回。"""
    if rec:
        if not (_receipt_cfg().get("enabled", True) and _send_receipt(ctx, rec)):
            say = "\n".join(x for x in (RC.plain_text(rec), say or "") if x)
    return _send(ctx, say) if say else ""


def _plan_reply(ctx, res):
    """采购提案的两层回复：一张「今日买菜单」+ 一句口语。

    领域层已经把三段内容解析成明细，所以气泡不必再念一遍；但单子拼不出来、
    或设置里关了提案出图时，必须回退回完整三段文字——宁可刷屏，不能只给一句空话。
    """
    rec = res.get("receipt") if _receipt_cfg().get("plan", True) else None
    return _reply(ctx, res.get("say") if rec else res.get("text"), rec)


def _screen(text):
    nl = _settings().get("nl") or {}
    kws = nl.get("keywords") or _DEFAULTS["nl"]["keywords"]
    return any(str(k) in text for k in kws if k)


def _fresh_duplicate(ctx, text):
    """同一条消息可能被多个接入点各送一次（语音链路 + 回复链路），按内容窗口去重。"""
    key = "%s\x01%s" % (_chat(ctx) or "", text)
    now = time.time()
    if now - _seen.get(key, 0) < _SEEN_TTL:
        return True
    _seen[key] = now
    if len(_seen) > 300:
        for k in [k for k, t in _seen.items() if now - t > _SEEN_TTL][:100]:
            _seen.pop(k, None)
    return False


# ---------------------------------------------------------------- 启动
def _sweep_tmp():
    """上次进程被杀时可能留下没删掉的小票，启动清一次，别让 data/tmp 长毛。"""
    try:
        cutoff = time.time() - 600
        for f in _host.data_path("tmp").glob("receipt_*.png"):
            if f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
    except Exception as e:
        _host.log.warning(f"临时小票清理失败: {e}")


def on_startup(host):
    global _host
    _host = host
    _seed_settings()
    _sweep_tmp()
    core = _core_get()
    host.log.info("买菜管家已启动（/买菜 /记缺 /状态 /清单 /档案；数据在 data/grocery.db）"
                  if core else "买菜管家启动失败：领域层未就绪")


# ---------------------------------------------------------------- 指令
def cmd_plan(arg, ctx):
    core = _core_get()
    if not core:
        return "买菜管家还没就绪"
    return _plan_reply(ctx, core.plan_reply((arg or "").strip() or None))


def cmd_add(arg, ctx):
    core = _core_get()
    if not core:
        return "买菜管家还没就绪"
    if not (arg or "").strip():
        return "用法：/记缺 鸡蛋2斤、牛奶 明天"
    res = core.add_items(arg, source_member=(ctx or {}).get("sender"),
                         source_chat=_chat(ctx))
    if not res.get("added"):
        return "没听出要买啥，说具体点？例：/记缺 鸡蛋2斤"
    return _reply(ctx, core.confirm_add(res["added"]), core.receipt_add(res["added"]))


def cmd_context(arg, ctx):
    core = _core_get()
    if not core:
        return "买菜管家还没就绪"
    if not (arg or "").strip():
        return "用法：/状态 老大 前两天有点积食"
    ev = core.log_status(arg, source_chat=_chat(ctx))
    if not ev:
        return "这句我没记上，再说具体点？"
    return _reply(ctx, core.confirm_context(ev), core.receipt_context(ev))


def cmd_list(arg, ctx):
    core = _core_get()
    if not core:
        return "买菜管家还没就绪"
    arg = (arg or "").strip()
    if arg.startswith("删"):
        name = arg[1:].strip()
        if not name:
            return "删哪样？例：/清单 删 鸡蛋"
        names, done = core.drop_names([name])
        return _reply(ctx, core.confirm_drop(names, done), core.receipt_drop(names, done))
    if arg in ("清", "清空", "all"):
        n = core.drop()
        return _reply(ctx, core.confirm_clear(n), core.receipt_clear(n) if n else None)
    return _send(ctx, core.list_text())


def cmd_profile(arg, ctx):
    core = _core_get()
    if not core:
        return "买菜管家还没就绪"
    arg = (arg or "").strip()
    if not arg:
        return _send(ctx, core.profile_text())
    parts = re.split(r"\s+", arg, maxsplit=1)
    sub, rest = parts[0], (parts[1] if len(parts) > 1 else "").strip()
    names = core.members()
    member, text = "全家", rest
    if rest:
        head = re.split(r"[\s,，、:：]", rest, maxsplit=1)[0]
        if head in names:
            member = head
            text = rest[len(head):].strip(" ,，、:：")
    if sub in ("目标", "健康", "需要"):
        if not text:
            return "用法：/档案 目标 全家 需易消化"
        core.set_profile(member, goals=text)
        return _reply(ctx, core.confirm_profile("目标", member, text),
                      core.receipt_profile("健康目标", member, text))
    if sub in ("喜好", "爱吃", "偏好"):
        if not text:
            return "用法：/档案 喜好 老二 爱吃虾"
        core.set_profile(member, preferences=text)
        return _reply(ctx, core.confirm_profile("喜好", member, text),
                      core.receipt_profile("喜好", member, text))
    if sub in ("忌口", "不吃"):
        words = [w for w in re.split(r"[、,，;；\s]+", text) if w]
        if not words:
            return "用法：/档案 忌口 香菜 折耳根"
        core.set_taboos(member, words)
        value = "、".join(words)
        return _reply(ctx, core.confirm_profile("忌口", member, value),
                      core.receipt_profile("忌口", member, value))
    return "档案设置支持三类：/档案 目标 …、/档案 忌口 …、/档案 喜好 …"


COMMANDS = {
    "/买菜": cmd_plan, "/今天买什么": cmd_plan, "/买什么": cmd_plan, "/mc": cmd_plan,
    "/记缺": cmd_add, "/缺货": cmd_add, "/jq": cmd_add,
    "/状态": cmd_context, "/zt": cmd_context,
    "/清单": cmd_list,
    "/档案": cmd_profile,
}


# ---------------------------------------------------------------- 钩子
def on_incoming(ctx):
    """自然语言随口记：预筛命中才问模型，命中家庭意图就自己回并 suppress。"""
    if not _host:
        return
    nl = _settings().get("nl") or {}
    if not nl.get("enabled", True):
        return
    content = (ctx.get("content") or "").strip()
    if len(content) < int(nl.get("min_chars", 2)) or len(content) > int(nl.get("max_chars", 120)):
        return
    if not _screen(content) or _fresh_duplicate(ctx, content):
        return
    core = _core_get()
    if not core:
        return
    res = core.handle_message(content, source_member=ctx.get("sender"),
                              source_chat=_chat(ctx))
    if not res:
        return
    ctx["suppress"] = True
    out = _plan_reply(ctx, res) if res.get("text") else _reply(ctx, res.get("say"),
                                                              res.get("receipt"))
    said = out or res.get("say") or ""
    _host.log.info("随口记命中（%s）：%s" % (len(said), said.replace("\n", " ")[:60]))


def augment_prompt(ctx):
    """日常回复里注入家庭备忘。1.5s 钩子超时——只做关键词闸门 + 本地 SQL，不调模型。"""
    if not _host or not (_settings().get("inject") or {}).get("enabled", True):
        return None
    content = (ctx.get("content") or "").strip()
    if not content or not _screen(content):
        return None
    core = _core_get()
    if not core:
        return None
    return core.brief() or None
