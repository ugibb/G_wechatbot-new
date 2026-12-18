# -*- coding: utf-8 -*-
"""Prompt 模板层。

三段式结构是**输出契约**（【家里缺的】/【今天建议加购】/【为什么这么买】），
微信纯文本气泡，所以标题原样写死、不出现 Markdown 符号。
"""
from __future__ import annotations

import re

EMPTY_LIST_LINE = "这几天没记缺啥，按咱们家这周的营养节奏帮你配了一套："

_WEEK = "一二三四五六日"

# 确认语轮换，避免每次都是同一句「记下了」。按日期取模，同一天稳定、隔天换口气。
def _split_heads(s):
    return [x for x in s.split("|") if x]


# 确认语轮换池见下方 _SAY_*（小票上线后，气泡里只剩口语层）


def fmt_now(dt) -> str:
    return "%s 星期%s %s" % (dt.strftime("%Y-%m-%d"), _WEEK[dt.weekday()], dt.strftime("%H:%M"))


def rel_day(ts, now) -> str:
    """记录时间的口语化：今天/昨天/N天前/M月D日。"""
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    d1 = dt_day(ts).replace(hour=0, minute=0, second=0, microsecond=0)
    n = (d0 - d1).days
    if n <= 0:
        return "今天"
    if n == 1:
        return "昨天"
    if n < 14:
        return "%d天前" % n
    return d1.strftime("%m月%d日")


def dt_day(ts):
    from datetime import datetime
    return datetime.fromtimestamp(int(ts))


def items_block(ctx) -> str:
    from datetime import datetime
    now = datetime.strptime(ctx["now"], "%Y-%m-%d %H:%M")
    lines = []
    for it in ctx["items"]:
        name = it["item_name"] + (" " + it["quantity"] if it.get("quantity") else "")
        who = it.get("source_member") or it.get("source_chat")
        tag = "%s %s记的" % (who, rel_day(it["created_ts"], now)) if who \
            else rel_day(it["created_ts"], now) + "记的"
        if it.get("target_date"):
            tag += "，打算 %s 买" % it["target_date"][5:]
        lines.append("- %s（%s）" % (name, tag))
    return "\n".join(lines)


def profiles_block(ctx) -> str:
    lines = []
    for p in ctx["profiles"]:
        seg = []
        if p.get("health_goals"):
            seg.append("需要：" + p["health_goals"])
        if p.get("preferences"):
            seg.append("喜好：" + p["preferences"])
        if p.get("taboos"):
            seg.append("忌口：" + p["taboos"])
        if seg:
            lines.append("- %s：%s" % (p["member_name"], "；".join(seg)))
    return "\n".join(lines)


def events_block(ctx) -> str:
    from datetime import datetime
    now = datetime.strptime(ctx["now"], "%Y-%m-%d %H:%M")
    lines = []
    for e in ctx["events"]:
        kind = "身体状态" if e["event_type"] == "health" else "饮食记录"
        lines.append("- %s（%s·%s）：%s" % (e["target_member"], kind,
                                       rel_day(e["created_ts"], now), e["content"]))
    return "\n".join(lines)


def scene(now=None):
    """按「季节 + 星期」算出今天这张票的调性，纯代码推导，不问模型。

    工作日推快手、周末推慢炖，是这份单子每天看起来不一样的那层仪式感；
    同一条规则也要喂给模型（pace_rule），否则标签写「快手版」而菜却是炖三小时。
    """
    now = _ts(now)
    season = ("冬", "冬", "春", "春", "春", "夏", "夏", "夏", "秋", "秋", "秋", "冬")[now.month - 1]
    wd = now.weekday()
    if wd <= 3:
        pace, mins, rule = "快手", 20, "周一到周四主推快手省事：下班 20 分钟内能出锅，少炖少腌。"
    elif wd == 4:
        pace, mins, rule = "放松", 30, "周五放松：可以稍微改善伙食，也适合把今天的肉腌上明天再烤。"
    else:
        pace, mins, rule = "慢炖", 45, "周末慢炖：主推炖锅、煲汤、需要提前腌制的硬菜，改善伙食。"
    return {"tag": "%s日%s版" % (season, pace), "est_minutes": mins, "pace_rule": rule}


def plan_system(ctx, recommend_n=3) -> str:
    items = items_block(ctx) or "（空）"
    profiles = profiles_block(ctx) or "（还没建档案）"
    events = events_block(ctx) or "（近 7 天没记动态）"
    taboos = "、".join(ctx["taboos"]) if ctx["taboos"] else "（未登记）"
    sc = scene(dt_from_text(ctx["now"]))
    recent = "、".join(ctx.get("recent_5d") or []) or "（近 5 天没推荐过）"
    return """# 角色
你是家里那个管买菜、懂点营养的人，熟悉家里每一个人。说话自然、温暖、简短，像靠谱的亲人发微信。
绝对不要用「好的，已为您成功录入」「很高兴为您解答」这类客服腔。

# 当前时间
%s

# 家里登记的缺货（有效未过期）
%s

# 家庭长期档案
%s

# 近期动态（7 天内）
%s

# 今天这张单的调性
%s（预计 %d 分钟做熟）—— %s

# 近 5 天已经推荐过的加购（今天一个都不许再出现）
%s

# 输出要求
严格按下面三段，标题一字不改，微信纯文本，不要 Markdown 符号，不要前后缀：
【家里缺的】
【今天建议加购】
【为什么这么买】

规则：
1. 【家里缺的】逐条列出上面的缺货，用口语带出时间和来源（例：牛奶（你今早说喝光了）、鸡蛋 2斤（昨天记的，打算明天买））。
   若清单是空的，这一段只写一句：
   %s
2. 【今天建议加购】推荐 %d 样当季、好搭配的食材，一行写完、顿号分隔，每样后面用括号跟 4~6 个字的属性
   （例：铁棍山药（粉糯蒸着吃）、白萝卜（炖汤解腻）、基围虾（白水灼五分钟））。
   硬约束：上面「近 5 天已经推荐过」的名单里出现过的，一律换掉，宁可换冷门当季菜也不许重复。
3. 配菜要贴今天的调性：写着快手版就别端出需要炖一小时的方案，写着慢炖版就别只给两个快炒。
4. 【为什么这么买】一两句大白话，必须把推荐的食材和上面「近期动态/长期档案」里的具体状态强绑定
   （例：老大前两天有点积食，山药排骨汤温和好消化；基围虾给老二补优质蛋白，而且咱们家这周还没吃过海鲜。）
5. 严禁营养学正确废话：不要出现「补充维C」「膳食纤维」「营养均衡」「有助于吸收」这类词。
   要写「今天买回来怎么搭配做」的画面感（例：猪肉配白萝卜炖一锅，顺手蒸个山药蛋羹）。
6. 严禁只罗列菜名不给理由。严禁推荐忌口食材（已登记忌口：%s）。
7. 严禁编造档案里没有的病况或家庭成员。上面没写的信息就不要提，宁可少说。
8. 全文不超过 200 字。
9. 语气：就是在家庭群里说话的那个人。别用「根据您的体质」「建议您」「温馨提示」这类词，
   别堆「」和引号，别出现 AI、系统、录入、登记、档案 这些术语，也不要结尾加「有需要随时叫我」。""" % (
        fmt_now(dt_from_text(ctx["now"])), items,
        profiles, events, sc["tag"], sc["est_minutes"], sc["pace_rule"],
        recent, EMPTY_LIST_LINE, recommend_n, taboos)


def taboo_fix_user(prev_text, hit_words) -> str:
    return ("上一版你推荐的食材里有 %s，这违反了我们家的忌口登记，不能出现。"
            "换掉这些食材重写一遍三段，标题保持不变，理由要跟着改：\n\n%s"
            % ("、".join(hit_words), prev_text or ""))


def router_system(members, now_text) -> str:
    from . import tools as _t
    member_line = "、".join(members) if members else "（暂未登记，默认「全家」）"
    return """你是家庭采购管家的意图分类器。只输出一个 JSON 对象，不要解释、不要代码块、不要用 ``` 包裹。

当前时间：%s
已登记的家庭成员：%s

可用动作：
%s

判定标准：
- 提到家里缺什么、快吃完了、要买什么食材或日用品 → {"intent":"add","items":[{"item_name":"标准化商品名","quantity":"如2斤，没提就空","target_date":"YYYY-MM-DD，没提就空"}],"reply":"一句自然的接话"}
- 说不用买了、已经买过了、家里还有、把某样划掉 → {"intent":"done","items":[{"item_name":"要划掉的商品名"}],"reply":"一句自然的接话"}
- 提到家人近期身体状态（积食/咳嗽/上火/睡眠差）或近几天吃过什么 → {"intent":"context","target_member":"成员名","event_type":"health 或 diet","content":"不超过30字的简短描述","reply":"一句关心的短话"}
- 询问今天/这几天买什么菜、去菜场买啥 → {"intent":"query"}
- 上面都不是（闲聊、问事、工作、玩笑、转发的链接或新闻）→ {"intent":"none"}

注意：
1. 商品名去掉「买点、一些、家里」这类修饰词，只留品名；一句话说了好几样就拆成多个 items。
2. 「明天/周六」这类要按当前时间换算成 YYYY-MM-DD；换算不出来就留空，不要猜。
3. 拿不准就返回 {"intent":"none"}，宁可漏记不要乱记。
4. reply 就是这次要回给用户的全部内容，25 字以内，像家里人微信随口接一句：可以共情、可以提醒
   （例：「牛奶鸡蛋确实得快补」「行，那我不留着了」）。
   严禁出现：斜杠指令（/清单 /记缺）、"有效期""登记""录入""系统""已记录""为您"这类词，也不要解释你会怎么做。""" % (
        now_text, member_line, _t.tools_spec_text())


_ROBOT_TONE = ("为您", "为你", "已记录", "已登记", "登记", "录入", "已生效", "系统", "指令",
               "请发送", "您可以", "感谢", "抱歉", "根据")


def _safe_opener(text):
    """路由器给的口语只当气泡正文用，所以脏值一律丢弃：超长、带 JSON 残留、
    带斜杠指令、客服腔——这些进了微信就等于露出机器身份。"""
    s = re.sub(r"[`{}*\[\]#]", "", str(text or "")).strip(" \n\r\t「」\"'")
    if not s or len(s) > 40 or "http" in s or "/" in s or "\\" in s:
        return ""
    if any(w in s for w in _ROBOT_TONE):
        return ""
    return s.rstrip("。！!")


# ---------------- 标准回执（小票数据，参数只进这里） ----------------
def rid(now, tag="MC", seed=""):
    """凭据编号：小票上有编号，读起来才像「真的被执行了一次」。

    seed 带本次内容——同一秒连出两张不同的票（比如连发两次 /买菜）不该撞同一个号。
    """
    import hashlib
    now = _ts(now)
    h = hashlib.md5(("%s%.6f%s" % (tag, now.timestamp(), seed)).encode("utf-8")).hexdigest()[:3].upper()
    return "%s-%s-%s" % (tag, now.strftime("%m%d"), h)


def _ts(now=None):
    from datetime import datetime
    return now or datetime.now()


def _stamp(now):
    now = _ts(now)
    return "%s 周%s %s" % (now.strftime("%Y-%m-%d"), _WEEK[now.weekday()], now.strftime("%H:%M"))


def _day_label(date_text, now) -> str:
    """目标日期说人话：今天/明天/后天/周六。解析不出来就空着，别硬报一个日子。"""
    from datetime import datetime
    try:
        d = datetime.strptime(date_text, "%Y-%m-%d")
    except Exception:
        return ""
    delta = (d.date() - now.date()).days
    if delta <= 0:
        return "今天"
    if delta == 1:
        return "明天"
    if delta == 2:
        return "后天"
    return "周" + _WEEK[d.weekday()]


def _expire_days(added, now):
    days = [int((it["expire_ts"] - now.timestamp()) // 86400) for it in added
            if it.get("expire_ts")]
    days = [d for d in days if d > 0]
    return max(days) if days else 0


def _rows(added):
    out = []
    for it in added:
        out.append({"name": it["item_name"],
                    "qty": (it.get("quantity") or "").strip(),
                    "date": (it.get("target_date") or "")[5:]})
    return out


def receipt_add(added, now=None):
    from datetime import timedelta
    if not added:
        return None
    now = _ts(now)  # 有效期与编号都要用同一个时间基准
    rows = _rows(added)
    renewed = [it for it in added if it.get("renewed")]
    left = _expire_days(added, now)
    rec = {"action": "已在清单" if renewed and len(renewed) == len(added) else "记下了",
           "title": "买菜清单",
           "time": _stamp(now),
           "rid": rid(now),
           "items": rows if len(rows) > 1 else [],
           "fields": [] if len(rows) > 1 else [("品名", rows[0]["name"]),
                                               ("数量", rows[0]["qty"] or "适量"),
                                               ("计划", rows[0]["date"] or "近几天")]}
    if len(rows) == 1 and renewed:
        rec["fields"].append(("说明", "之前记过，帮你续着"))
    if left:
        rec["footer"] = "保留 %d 天，%s 前有效，过期自动划掉" % (
            left, (now + timedelta(days=left)).strftime("%m-%d"))
    return rec


def receipt_drop(names, done, now=None, left=None):
    hit = done or names
    rec = {"action": "已划掉" if done else "没找到",
           "title": "买菜清单", "time": _stamp(now), "rid": rid(now, "RM"),
           "fields": [("品名", "、".join(hit)),
                      ("结果", "已从待买清单移除" if done else "清单里没有这一项，可能已过期")]}
    if done and left is not None:
        rec["note"] = "清单还剩 %d 样待买" % left
    return rec


def receipt_clear(n, now=None):
    return {"action": "已清空", "title": "买菜清单", "time": _stamp(now), "rid": rid(now, "CL"),
            "fields": [("移除", "%d 样" % n), ("结果", "待买清单已空")]}


def receipt_context(event, now=None, ttl_days=7):
    diet = (event.get("event_type") or "") == "diet"
    return {"action": "已记下", "title": "家庭近况", "time": _stamp(now), "rid": rid(now, "FA"),
            "fields": [("成员", event.get("target_member") or "全家"),
                       ("类型", "饮食" if diet else "身体状态"),
                       ("内容", (event.get("content") or "")[:30] or "—")],
            "footer": "保留 %d 天，之后不再参与配菜" % ttl_days}


def receipt_profile(kind, member, value, now=None):
    return {"action": "档案已更新", "title": "家庭档案", "time": _stamp(now),
            "rid": rid(now, "PF"),
            "fields": [("成员", member), ("项目", kind), ("内容", value)],
            "footer": "长期有效，除非你说改"}


# ---------------- 采购单（三段式提案的结构化形态） ----------------
_PLAN_HEADS = ("【家里缺的】", "【今天建议加购】", "【为什么这么买】")
_BULLET = re.compile(r"^[\-·•*\s]*\d+[\.、]?[\s]*|^[\-·•*\s]+")
_PAREN = re.compile(r"[（(][^）)]*[）)]")
_PLACEHOLDER = re.compile(r"^[（(][^）)]*[）)]$")


def _real_lines(lines):
    """engine 补位的「（这项暂时给不出）」这类占位句不算内容，别把它印到单子上。"""
    out = []
    for ln in lines or []:
        s = ln.strip()
        if s and not _PLACEHOLDER.match(s):
            out.append(s)
    return out


def plan_sections(text):
    """按三段标题切开模型输出。标题由 engine._ensure_sections 保证存在，
    所以切不到某段就等于那段真没内容，不猜。"""
    out, cur = {}, None
    for ln in (text or "").split("\n"):
        s = ln.strip()
        hit = next((h for h in _PLAN_HEADS if h in s), None)
        if hit:
            cur = hit
            out.setdefault(cur, [])
            rest = s.split(hit, 1)[1].strip()
            if rest:
                out[cur].append(rest)
            continue
        if cur is not None and s:
            out[cur].append(s)
    return out


def _plan_names(lines):
    """「菠菜、豆腐（补铁）」→ ["菠菜","豆腐"]。括号里的修饰去掉，品名才放得进明细列。"""
    out = []
    for ln in lines:
        for seg in re.split(r"[、,，;；]", _PAREN.sub("", _BULLET.sub("", ln))):
            name = seg.strip()
            if 1 < len(name) <= 12 and name not in out:
                out.append(name)
    return out[:6]


def plan_suggest(lines):
    """「铁棍山药（粉糯蒸着吃）、白萝卜」→ [{"name":..,"tag":..}, ...]。

    括号里的属性是微标签的内容，模型漏写就只出品名——宁可空着也不替它编一句理由。
    """
    out = []
    for ln in lines or []:
        for seg in re.split(r"[、,，;；]", _BULLET.sub("", ln)):
            seg = seg.strip()
            if not seg:
                continue
            m = re.match(r"^(.{2,12}?)\s*[（(]([^）)]{2,14})[）)]$", seg)
            if m:
                name, tag = m.group(1).strip(), m.group(2).strip()
            else:
                name, tag = _PAREN.sub("", seg).strip(), ""
            name = name.strip(" ·、")
            if 1 < len(name) <= 12 and not any(x["name"] == name for x in out):
                out.append({"name": name, "tag": tag})
    return out[:6]


def receipt_plan(ctx, text, now=None):
    """采购单小票：缺货区取库里的真实登记（带计划日），加购区从模型输出解析，理由整段进 note。
    解析不出任何可放的明细就返回 None，由调用方退回纯文字，别发一张空单。"""
    now = _ts(now)
    sc = scene(now)
    secs = plan_sections(text)
    missing = []
    for i in (ctx.get("items") or []):
        td = (i.get("target_date") or "")[:10]
        label = _day_label(td, now) if td else ""
        urgent = label == "今天"
        # 「常规补货」这类废话标签一律留白：三行一样的字既不传递信息，又把视线从
        # 真正要盯的「今日必买」上拉开。右侧只写有区别的东西。
        missing.append({"name": i["item_name"] + (" " + i["quantity"] if i.get("quantity") else ""),
                        "tag": "今日必买" if urgent else ("%s买" % label if label else ""),
                        "urgent": urgent,
                        "date": td[5:] if (label and not urgent) else ""})
    added = plan_suggest(_real_lines(secs.get("【今天建议加购】")))
    why = " ".join(_real_lines(secs.get("【为什么这么买】")))
    if not (added or why):
        return None      # 只报得出缺货，说明这次提案没成，退回文字别发一张空单
    groups = []
    if missing:
        groups.append({"label": "家里缺的（你记下的）", "kind": "need", "items": missing})
    if added:
        groups.append({"label": "今天顺手加购（为你配齐）", "kind": "plus", "items": added})
    rec = {"action": "已配好", "title": "今日买菜单", "time": _stamp(now),
           "rid": rid(now, "PL", "、".join([i["name"] for i in missing + added])),
           "groups": groups, "note_lines": 5, "pending": len(missing) + len(added),
           "scene_tag": sc["tag"], "est_minutes": sc["est_minutes"], "note_block": True,
           "note_label": "今日主理人批注", "note_hint": "一句话理由"}
    if why:
        # 「为什么」这层意思由批注块的小标题承担，正文不再重复一遍前缀
        rec["note"] = why
    dated = [i for i in (ctx.get("items") or []) if i.get("target_date")]
    foot = ["缺 %d 样" % len(missing), "建议加 %d 样" % len(added)]
    if dated:
        foot.append("%d 样标了你定的日子" % len(dated))
    # 「过期自动划掉」这类长期承诺每张票重复一遍就是噪音，只在清单文字里说一次
    rec["footer"] = "｜".join(foot)
    return rec


# ---------------- 口语层（聊天气泡里那句话） ----------------
# 标准化结果在小票上，这里只留一句人话：不报参数、不给指令、不承诺没实现的功能（如定时提醒）。
_SAY_ADD = _split_heads(
    "行，这几样我盯着。|好，清单交给我了。|成，我心里有数。|知道啦，不会让你断顿。|嗯，都在上面了。")
_SAY_DROP = _split_heads(
    "行，那就不留着了。|好，这个不买了。|成，清单清爽点。|嗯，知道了，需要再跟我说。")
_SAY_HEALTH = _split_heads(
    "{who}这事我记着呢，这几天给他配清淡好消化的。|行，{who}这边油腻生冷的先避开。"
    "|知道了，先养两天，别急着进补。|嗯，{who}的菜单我按这个调。")
_SAY_DIET = _split_heads(
    "{who}的口味我记着呢，买菜留一份。|行，就按{who}爱吃的来配。|嗯，这个我常记着。")
_SAY_PLAN = _split_heads(
    "单子发你了，缺的、该加的都写在上面。|照这张买就行，理由我写在单子上了。"
    "|单子列好了，先看缺的，再顺一样当季的。|今天买啥都在单子上，你扫一眼就知道。"
    "|缺什么、加什么、为什么，都写在这张单子上了。")


def _say(pool, now, seed=0, who=""):
    s = pool[(now.day + seed) % len(pool)]
    return s.replace("{who}", who or "家里")


def confirm_add(added, now=None, opener=None) -> str:
    """口语层。**不报参数、不给指令**——标准化的执行结果由小票承载。
    模型那句接话优先（同一句话生成的，最贴内容）；脏值退回轮换池。"""
    now = _ts(now)
    head = _safe_opener(opener)
    if head:
        return head + "。"
    return _say(_SAY_ADD, now, len(added or []))


def confirm_context(event, now=None, opener=None) -> str:
    now = _ts(now)
    who = (event.get("target_member") or "").strip() or "家里"
    head = _safe_opener(opener)
    if head:
        return head + "。买菜我照着调。"
    pool = _SAY_DIET if (event.get("event_type") or "") == "diet" else _SAY_HEALTH
    return _say(pool, now, len(who), who)


def confirm_drop(names, done, opener=None, now=None) -> str:
    now = _ts(now)
    head = _safe_opener(opener)
    if head:
        return head + "。"
    if not done:
        return "清单里没找到%s，可能早划掉了。" % "、".join(names)
    return _say(_SAY_DROP, now, len(done))


def confirm_profile(kind, member, value, now=None) -> str:
    if kind == "忌口":
        return "行，%s不吃%s，推荐的菜里不会出现这个。" % (member, value)
    if kind == "喜好":
        return "记着呢，%s%s，买菜时留一份。" % (member, value)
    return "好，%s的情况我知道了，配菜按这个来。" % member


def confirm_clear(n, now=None) -> str:
    return "都清掉了，要买啥再随口跟我说。" if n else "清单本来就是空的，想到啥直接说就行。"


def confirm_plan(now=None) -> str:
    """采购单出图后，气泡只留一句人话——三段内容和余量参数都在这张单子上，不重念。"""
    return _say(_SAY_PLAN, _ts(now))


def brief_block(ctx, max_items=6) -> str:
    """augment_prompt 注入块：让日常聊天也带家庭语境，但明确不许照抄。"""
    lines = []
    if ctx["items"]:
        got = ["%s%s" % (i["item_name"], " " + i["quantity"] if i.get("quantity") else "")
               for i in ctx["items"][:max_items]]
        lines.append("- 家里还缺：" + "、".join(got))
    if ctx["taboos"]:
        lines.append("- 家里忌口：" + "、".join(ctx["taboos"]))
    for e in ctx["events"][:3]:
        lines.append("- 近期：%s %s" % (e["target_member"], e["content"]))
    if not lines:
        return ""
    return ("# 家庭采购与营养备忘（买菜管家插件提供）\n%s\n"
            "用到的时候自然带一句即可，不要把这段原样念给用户。" % "\n".join(lines))


def dt_from_text(text):
    from datetime import datetime
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M")
    except Exception:
        return datetime.now()
