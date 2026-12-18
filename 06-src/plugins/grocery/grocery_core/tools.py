# -*- coding: utf-8 -*-
"""三个原子工具：一份实现 + 一份 OpenAI tools schema。

一期（wxBot）：schema 渲染成文本喂给「路由器 prompt」，由它输出 JSON，再回手调这里的函数。
二期（服务域）：TOOLS 原样传给 `client.chat.completions.create(messages, tools=TOOLS)`，
                模型直接返回 tool_calls，函数不用动。
"""
from __future__ import annotations

import re

from . import db as _db

_DATE_WORDS = {
    "今天": 0, "今晚": 0, "明天": 1, "明早": 1, "明晚": 1, "后天": 2, "大后天": 3,
}
_WEEK_WORDS = "一二三四五六日天"


def parse_relative_date(text, now):
    """把"明天/周六/下周三"换算成 date 对象；没有则 None。"""
    if not text:
        return None
    for w, off in _DATE_WORDS.items():
        if w in text:
            from datetime import timedelta
            return now + timedelta(days=off)
    m = re.search(r"(?:下)?(?:周|星期|礼拜)([%s])" % _WEEK_WORDS, text)
    if m:
        from datetime import timedelta
        w = m.group(1)
        want = 6 if w == "天" else _WEEK_WORDS.index(w)
        delta = (want - now.weekday()) % 7
        if m.group(0).startswith("下"):
            delta += 7
        if delta == 0:
            delta = 7
        return now + timedelta(days=delta)
    return _db.parse_date(text, now.year)


# ---------------------------------------------------------------- 工具函数
def add_grocery_items(store, arguments, *, family_id="default_home", ttl_days=5,
                      source_member=None, source_chat=None) -> dict:
    """登记缺货项，支持一次多个。返回 {"added": [...], "skipped": n}。"""
    arguments = arguments or {}
    raw = str(arguments.get("raw_text") or "").strip()
    items = arguments.get("items") or []
    if isinstance(items, dict):
        items = [items]
    added, skipped = [], 0
    for it in items:
        if isinstance(it, str):
            it = {"item_name": it}
        if not isinstance(it, dict):
            skipped += 1
            continue
        name = str(it.get("item_name") or "").strip()
        if not name:
            skipped += 1
            continue
        target = it.get("target_date") or ""
        if not target:
            guessed = parse_relative_date(raw, store.clock())
            target = _db.fmt_date(guessed) if guessed else ""
        dup = store.find_active(name, family_id)
        row = store.renew_item(dup["id"], quantity=it.get("quantity"),
                               target_date=target, ttl_days=ttl_days) if dup else             store.add_item(name, quantity=it.get("quantity"), target_date=target,
                           raw_text=raw or name, source_member=source_member,
                           source_chat=source_chat, family_id=family_id,
                           ttl_days=ttl_days)
        if row:
            added.append(row)
    return {"added": added, "skipped": skipped}


def log_family_context(store, arguments, *, family_id="default_home", ttl_days=7,
                       source_chat=None) -> dict:
    """记录家庭短期动态（health / diet）。"""
    arguments = arguments or {}
    row = store.add_event(arguments.get("target_member") or "全家",
                          arguments.get("event_type") or "health",
                          arguments.get("content") or "",
                          source_chat=source_chat, family_id=family_id, ttl_days=ttl_days)
    return {"event": row} if row else {"event": None}


def get_smart_grocery_context(store, arguments=None, *, family_id="default_home",
                              item_limit=30, event_limit=10, dedup_days=5) -> dict:
    """一次性拉齐四层数据：有效缺货 + 长期档案 + 近期动态 + 近 N 天推荐过的加购。"""
    arguments = arguments or {}
    now = store.clock()
    store.sweep(family_id)
    query_date = arguments.get("query_date") or _db.fmt_date(now)
    return {
        "query_date": query_date,
        "now": now.strftime("%Y-%m-%d %H:%M"),
        "weekday": "一二三四五六日"[now.weekday()],
        "items": store.active_items(family_id, item_limit),
        "profiles": store.profiles(family_id),
        "events": store.active_events(family_id, event_limit),
        "taboos": store.taboo_words(family_id),
        "members": store.member_names(family_id),
        "recent_5d": store.recent_plan_items(family_id, dedup_days),
    }


# ---------------------------------------------------------------- schema
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "add_grocery_items",
            "description": "当用户提到家里缺什么、快吃完了、或计划买什么东西时调用，支持一次拆解多个商品。",
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "item_name": {"type": "string", "description": "标准化的商品名称，如：鸡蛋"},
                                "quantity": {"type": "string", "description": "数量和单位，如：2斤、1盒，未提及留空"},
                                "target_date": {"type": "string", "description": "YYYY-MM-DD，结合当前时间推算，未提及留空"},
                            },
                            "required": ["item_name"],
                        },
                    },
                    "raw_text": {"type": "string", "description": "用户的原始原话"},
                },
                "required": ["items", "raw_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "log_family_context",
            "description": "当用户随口提到家人的近期身体状态（如积食、咳嗽、上火）或近期饮食情况（如昨天吃过红烧肉）时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_member": {"type": "string", "description": "涉及的家庭成员，如：老大、老二、全家"},
                    "event_type": {"type": "string", "enum": ["health", "diet"]},
                    "content": {"type": "string", "description": "提炼后的简短状态描述"},
                },
                "required": ["target_member", "event_type", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_smart_grocery_context",
            "description": "当用户询问今天买什么、去菜场/超市买啥时调用。一次性拉取有效缺货清单、家庭长期档案和近期动态。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query_date": {"type": "string", "description": "YYYY-MM-DD，默认今天"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_grocery_items",
            "description": "当用户说某样东西不用买了、已经买过了、家里其实还有、或让把某样从清单划掉时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "item_name": {"type": "string", "description": "要划掉的商品名称"},
                            },
                            "required": ["item_name"],
                        },
                    },
                },
                "required": ["items"],
            },
        },
    },
]


def tools_spec_text() -> str:
    """路由器 prompt 用的紧凑工具说明（一期没有 tools 参数，只能这样喂）。"""
    lines = []
    for t in TOOLS:
        fn = t["function"]
        props = fn["parameters"]["properties"]
        args = []
        for k, v in props.items():
            if k == "items":
                fields = list(((v.get("items") or {}).get("properties") or {}).keys()) or ["item_name"]
                args.append("items=[{%s}, ...]" % ",".join(fields))
            else:
                enum = "|".join(v.get("enum") or [])
                args.append("%s:%s" % (k, enum or v.get("type", "string")))
        lines.append("- %s(%s)：%s" % (fn["name"], ", ".join(args), fn["description"]))
    return "\n".join(lines)
