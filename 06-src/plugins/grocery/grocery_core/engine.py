# -*- coding: utf-8 -*-
"""编排层：把 tools + prompts 串成「指令可直接调用」的领域服务。

对外只暴露 4 类动作：登记、记状态、出方案、路由判断。
所有 LLM 调用都走注入的 `llm(messages)->str`，异常一律吞掉返回 None——
插件侧的钩子绝不能因为模型挂了而拖住回复链路。
"""
from __future__ import annotations

import json
import re

from . import prompts as P
from . import tools as T
from .db import Store

_SPLIT = re.compile(r"[、,，;；\n]|\s+且\s+")
_QTY = re.compile(
    r"\d+(?:\.\d+)?\s*(?:斤|公斤|kg|g|G|两|个|盒|袋|瓶|包|块|条|只|份|箱|打|支|根|把|头|颗|棵|筒|听|罐|桶|提)?"
    r"|[一二两三四五六七八九十半]+(?:斤|个|盒|袋|瓶|包|块|条|只|份|箱|打|支|根|把|颗|棵|桶)")
_DATE_RE = re.compile(r"今天|今晚|明早|明晚|明天|后天|大后天|(?:下)?(?:周|星期|礼拜)[一二三四五六日天]")
_HEAD = re.compile(r"^(?:记得|帮我|顺便|另外|还有|对了|那个|买点|买|要买|想买|需要|记一下|登记|补货|加点|家里|快|差不多|已经|不够|缺|没了)+")
_TAIL = re.compile(r"[的了呢啊呀哈嘛呗～~。！!？?、,，\s]+$")
_NAME_STOP = set("今天 今晚 明天 明早 明晚 昨天 前天 刚才 最近 这周 周末 有点 感觉 好像 可能 "
                 "家里 全家 早上 中午 晚上 医生 体检 咱们 我们 你们 一下 一直 还是".split())
_GONE = re.compile(r"[也就]*?(?:快|差不多)?(?:用?完|没了|没有了|见底|不够)$")
_DIET_HINT = re.compile(r"吃|喝|菜|饭|点心|水果|零食|海鲜|肉")


def split_items(text):
    """`/记缺 鸡蛋2斤、牛奶 明天` 的确定性拆解，不花模型钱。"""
    out = []
    for chunk in _SPLIT.split(text or ""):
        chunk = chunk.strip()
        if not chunk:
            continue
        date = T.parse_relative_date(chunk, _now())
        m = _QTY.search(chunk)
        qty = re.sub(r"\s+", "", m.group(0)) if m else ""
        name = _clean(chunk)
        if not name or len(name) > 20:
            continue
        out.append({"item_name": name, "quantity": qty,
                    "target_date": date.strftime("%Y-%m-%d") if date else ""})
    return out


def _now():
    from datetime import datetime
    return datetime.now()


def _looks_like_name(word):
    """句首短称呼判定：2~4 个汉字、不在时间/口语停止词里。宁可少认，别把「昨天」当人。"""
    return (2 <= len(word) <= 4 and re.fullmatch(r"[一-龥]+", word)
            and word not in _NAME_STOP and not _GONE.match(word))


def _clean(s):
    s = _QTY.sub("", s)
    s = _DATE_RE.sub("", s)
    s = _HEAD.sub("", s)
    s = _GONE.sub("", s)
    s = _TAIL.sub("", s)
    return s.strip()


class GroceryCore:
    def __init__(self, db_path, llm=None, clock=None, settings=None):
        self.store = Store(db_path, clock)
        self.clock = self.store.clock
        self._llm = llm
        self._settings = settings or (lambda: {})

    # ---------------- 设置 ----------------
    def opt(self, path, default=None):
        cur = self._settings() or {}
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur if cur not in (None, "") else default

    @property
    def family_id(self):
        return str(self.opt("family_id", "default_home"))

    def members(self):
        """设置里的成员名 ∪ 已建档案的成员名——没建档案也能认出「老大」。"""
        names = [str(x).strip() for x in (self.opt("members", []) or []) if str(x).strip()]
        for n in self.store.member_names(self.family_id):
            if n not in names:
                names.append(n)
        if "全家" not in names:
            names.append("全家")
        return names

    # ---------------- 登记 ----------------
    def add_items(self, text, source_member=None, source_chat=None, raw_text=None):
        items = split_items(text)
        if not items:
            return {"added": [], "skipped": 0}
        return T.add_grocery_items(
            self.store, {"items": items, "raw_text": (raw_text or text or "").strip()},
            family_id=self.family_id, ttl_days=int(self.opt("ttl_days", 5)),
            source_member=source_member, source_chat=source_chat)

    def log_status(self, text, member=None, source_chat=None):
        text = (text or "").strip()
        if not text:
            return None
        names = self.members()
        if not member:
            head = re.split(r"[\s,，、:：]", text, maxsplit=1)[0]
            # 没登记过成员名时，句首的短称呼（老大/妈妈）也当成员，并顺手建档案
            if head and head not in names and _looks_like_name(head):
                names.append(head)
            if head and head in names:
                member = head
                text = text[len(head):].strip(" ,，、:：")
        event_type = "diet" if _DIET_HINT.search(text) and not re.search(
            r"积食|咳嗽|上火|发烧|感冒|拉肚子|肚子|睡不好|过敏|牙", text) else "health"
        res = T.log_family_context(
            self.store, {"target_member": member or "全家",
                         "event_type": event_type, "content": text[:80]},
            family_id=self.family_id, ttl_days=int(self.opt("event_ttl_days", 7)),
            source_chat=source_chat)
        return res.get("event")

    # ---------------- 采购方案（高光场景） ----------------
    def context(self):
        return T.get_smart_grocery_context(self.store, family_id=self.family_id)

    def plan(self, query_date=None):
        ctx = self.context()
        if not self._llm:
            return _ensure_sections(self._plain_plan(ctx))
        system = P.plan_system(ctx, recommend_n=int(self.opt("plan.recommend_n", 3)))
        user = "今天买什么？" if not query_date else "%s 买什么？" % query_date
        text = self._call([{"role": "system", "content": system},
                           {"role": "user", "content": user}])
        if not text:
            return _ensure_sections(self._plain_plan(ctx))
        text = _ensure_sections(text)
        hit = [w for w in ctx["taboos"] if w and w in text]
        if hit and self.opt("plan.taboo_retry", True):
            again = self._call([{"role": "system", "content": system},
                                {"role": "user", "content": P.taboo_fix_user(text, hit)}])
            if again:
                text = _ensure_sections(again)
                hit = [w for w in ctx["taboos"] if w and w in text]
        if hit:
            text = _drop_lines(text, hit)
        text = _fill_empty(text)
        self._log_plan(text)
        return text

    def _log_plan(self, text) -> None:
        """把这次推荐的加购菜记进去重名单——「近 5 天不重样」靠这条留痕才成立。"""
        try:
            names = [x["name"] for x in
                     P.plan_suggest(P._real_lines(P.plan_sections(text).get("【今天建议加购】")))]
            if names:
                self.store.log_plan_items(names, family_id=self.family_id)
        except Exception:
            pass

    def _plain_plan(self, ctx):
        """无模型可用/生成失败的兜底：只报缺货，不编推荐理由。"""
        if ctx["items"]:
            return "【家里缺的】\n%s" % P.items_block(ctx)
        return ("【家里缺的】\n（这几天没记缺啥）\n\n【为什么这么买】\n"
                "采购通道暂时不可用，等恢复了我再按家里人的状态给你配一套。")

    def confirm_add(self, added, opener=None):
        return P.confirm_add(added, self.clock(), opener=opener)

    def confirm_context(self, event, opener=None):
        return P.confirm_context(event, self.clock(), opener=opener)

    def confirm_drop(self, names, done, opener=None):
        return P.confirm_drop(names, done, opener=opener, now=self.clock())

    def confirm_clear(self, n):
        return P.confirm_clear(n, self.clock())

    def confirm_profile(self, kind, member, value):
        return P.confirm_profile(kind, member, value, self.clock())

    # ---------------- 小票（标准化执行回执，参数只出现在这里，不进聊天气泡） ----------------
    def receipt_add(self, added):
        return P.receipt_add(added, self.clock())

    def receipt_drop(self, names, done):
        return P.receipt_drop(names, done, self.clock(),
                              len(self.store.active_items(self.family_id)))

    def receipt_clear(self, n):
        return P.receipt_clear(n, self.clock())

    def receipt_context(self, event):
        return P.receipt_context(event, self.clock(), int(self.opt("event_ttl_days", 7)))

    def receipt_profile(self, kind, member, value):
        return P.receipt_profile(kind, member, value, self.clock())

    # ---------------- 采购单（高光场景的两层回复） ----------------
    def plan_reply(self, query_date=None):
        """出一次方案，交齐三层：`{"text": 三段文字, "say": 一句口语, "receipt": 采购单 dict 或 None}`。

        只调一次 `plan()`——提案要 1~2 次模型调用，适配层不许为了拿小票再问一遍模型。
        解析不出明细时 receipt 为 None，此时调用方必须发 text，别只甩一句口语。
        """
        text = self.plan(query_date)
        rec = P.receipt_plan(self.context(), text, self.clock())
        return {"text": text, "say": P.confirm_plan(self.clock()) if rec else text,
                "receipt": rec}

    # ---------------- 清单 / 档案 ----------------
    def list_text(self):
        ctx = self.context()
        if not ctx["items"]:
            return "清单上空着呢。想吃什么随口说一句就行，比如「家里鸡蛋没了」。"
        lines = ["还缺 %d 样：" % len(ctx["items"])]
        now = _now()
        for it in ctx["items"]:
            left = max(int((it["expire_ts"] - now.timestamp()) // 86400), 0)
            seg = "· %s%s" % (it["item_name"], " " + it["quantity"] if it.get("quantity") else "")
            who = it.get("source_member") or it.get("source_chat")
            notes = []
            if who:
                notes.append("%s %s记的" % (who, P.rel_day(it["created_ts"], now)))
            if it.get("target_date"):
                notes.append("打算 %s 买" % it["target_date"][5:])
            notes.append("还有 %d 天" % left)
            seg += "（%s）" % "，".join(notes)
            lines.append(seg)
        lines.append("\n不想买了跟我说一声，过期的我自己划掉。")
        return "\n".join(lines)

    def drop(self, name=None):
        if name:
            return len(self.drop_names([name])[1])
        return self.store.drop_active(self.family_id)

    def profile_text(self):
        ctx = self.context()
        block = P.profiles_block(ctx)
        head = "家庭档案（%s）" % self.family_id
        if not block:
            return (head + "\n还没给家里人建档案。随口说一句就行："
                    "/档案 忌口 香菜 折耳根、/档案 目标 全家 最近吃得清淡")
        return head + "\n" + block + "\n\n近期动态：\n" + (P.events_block(ctx) or "（7 天内没记动态）")

    def set_profile(self, member, goals=None, preferences=None, taboos=None):
        return self.store.upsert_profile(member, health_goals=goals, preferences=preferences,
                                         taboos=taboos, family_id=self.family_id)

    def set_taboos(self, member, words):
        old = (self.store.profile(member, self.family_id) or {}).get("taboos") or ""
        merged = [w for w in re.split(r"[、,，;；\s]+", old) if w]
        for w in words:
            if w and w not in merged:
                merged.append(w)
        return self.store.upsert_profile(member, taboos="、".join(merged),
                                         family_id=self.family_id)

    def brief(self, max_items=None):
        if not self.opt("inject.enabled", True):
            return ""
        ctx = self.context()
        return P.brief_block(ctx, max_items or int(self.opt("inject.max_items", 6)))

    # ---------------- 自然语言路由（一期替代 function calling） ----------------
    def route(self, message):
        if not self._llm:
            return None
        ctx_now = self.clock()
        system = P.router_system(self.members(), P.fmt_now(ctx_now))
        raw = self._call([{"role": "system", "content": system},
                          {"role": "user", "content": (message or "")[:300]}])
        data = _first_json(raw)
        if not isinstance(data, dict):
            return None
        intent = str(data.get("intent") or "none").strip().lower()
        return data if intent in ("add", "context", "query", "done", "remove") else None

    def handle_message(self, message, source_member=None, source_chat=None):
        """命中家庭意图就执行并返回两层：`{"say": 口语气泡, "receipt": 小票 dict 或 None}`；
        返回 None 表示这条消息交回主流程。"""
        data = self.route(message)
        if not data:
            return None
        intent = data.get("intent")
        spoken = data.get("reply")
        if intent == "query":
            res = self.plan_reply()
            return {"say": res["say"], "receipt": res["receipt"], "text": res["text"]}
        if intent == "add":
            res = T.add_grocery_items(
                self.store, data, family_id=self.family_id,
                ttl_days=int(self.opt("ttl_days", 5)),
                source_member=source_member, source_chat=source_chat)
            added = res.get("added") or []
            if not added:
                return None
            return {"say": self.confirm_add(added, opener=spoken),
                    "receipt": self.receipt_add(added)}
        if intent == "context":
            res = T.log_family_context(
                self.store, data, family_id=self.family_id,
                ttl_days=int(self.opt("event_ttl_days", 7)), source_chat=source_chat)
            ev = res.get("event")
            if not ev:
                return None
            return {"say": self.confirm_context(ev, opener=spoken),
                    "receipt": self.receipt_context(ev)}
        if intent in ("done", "remove"):
            names = [str((i or {}).get("item_name") or "").strip()
                     for i in (data.get("items") or [])]
            names = [n for n in names if n]
            if not names:
                return None
            _, done = self.drop_names(names)
            return {"say": self.confirm_drop(names, done, opener=spoken),
                    "receipt": self.receipt_drop(names, done)}
        return None

    def drop_names(self, names):
        """自然语言划清单：能精确对上就只划那一样（说「鸡蛋」绝不顺手动「土鸡蛋」）；
        对不上才退到包含关系（「牛奶」划掉「纯牛奶」）。返回 (说的名字, 划掉的名字)。"""
        active = [it["item_name"] for it in self.store.active_items(self.family_id)]
        done = []
        for n in names:
            hits = [a for a in active if a == n]
            if not hits:
                hits = [a for a in active if n in a or a in n]
            if not hits:
                continue
            for h in hits:
                if self.store.drop_active(self.family_id, h):
                    done.append(h)
                    active.remove(h)
        return names, done

    # ---------------- LLM ----------------
    def _call(self, messages):
        try:
            text = self._llm(messages) or ""
            return text.strip()
        except Exception:
            return None


def _first_json(text):
    if not text:
        return None
    text = re.sub(r"^```[a-zA-Z]*|```$", "", text.strip(), flags=re.M).strip()
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        return json.loads(text[a:b + 1])
    except Exception:
        return None


def _ensure_sections(text):
    """模型偶尔会把三段标题写成 Markdown 加粗或漏掉，这里补位，保证输出契约。"""
    t = re.sub(r"[*#`]", "", text).strip()
    for sec in ("【家里缺的】", "【今天建议加购】", "【为什么这么买】"):
        if sec not in t:
            t += "\n\n%s\n（这项暂时给不出）" % sec
    return t


SECTION_NOTES = {
    "【家里缺的】": "（这几天没记缺啥）",
    "【今天建议加购】": "（这次没找到合适的搭配，先按上面缺的买）",
    "【为什么这么买】": "（理由我再想想，下次补给你）",
}


def _fill_empty(text):
    """剔掉忌口行后可能留下空段，补一句实话，别甩个光标题给用户。"""
    lines = text.split("\n")
    out = []
    for i, ln in enumerate(lines):
        out.append(ln)
        note = SECTION_NOTES.get(ln.strip())
        if not note:
            continue
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        if j >= len(lines) or lines[j].strip() in SECTION_NOTES:
            out.append(note)
    return "\n".join(out)


def _drop_lines(text, words):
    keep = [ln for ln in text.split("\n") if not any(w in ln for w in words)]
    return "\n".join(keep).strip() or text
