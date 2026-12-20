"""买菜好友观察器：备注带指定前缀的新好友 → 自动进监听 + 发欢迎语。

用法（assistant_bridge 循环每 30s 调一次 scan_once）：
  人工在微信里通过好友申请并把备注改成「买菜-张三」，这里轮询 contact.db
  发现后依次做三件事：LISTEN_LIST 追加 [显示名, 买菜助手]（bot 的 keep_alive
  5 秒内自动补监听，不用重启）、contacts 建档、outbox 排一条欢迎语直发。

去重以 wxid 为键（存在 contacts.profile 的 grocery_watch 标记里）：改备注
不会重复发欢迎语；只进不出——前缀被摘掉也不踢出监听、不改人设。
"""
from __future__ import annotations

import os
import re
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PERSONA_DIR = os.path.join(BASE_DIR, "assets", "prompts")

DEFAULTS = {
    "enabled": False,
    "prefixes": ["买菜-"],
    "persona": "买菜助手",
    "welcome": "",
    "card": None,
}

# 微信通讯录里的非好友/功能号，一律不碰
_SKIP_RE = re.compile(r"(@chatroom$|^gh_|^wxidfilehelper|^filehelper$)")


def _cfg(cfg_io=None) -> dict:
    raw = {}
    try:
        if cfg_io is None:
            import config_editor as cfg_io
        parsed = cfg_io.parse_config() or {}
        raw = parsed.get("FRIEND_WATCH") or {}
    except Exception:
        raw = {}
    merged = dict(DEFAULTS)
    if isinstance(raw, dict):
        merged.update(raw)
    if not isinstance(merged.get("prefixes"), (list, tuple)):
        merged["prefixes"] = list(DEFAULTS["prefixes"])
    merged["prefixes"] = [str(p).strip() for p in merged["prefixes"] if str(p or "").strip()]
    return merged


def match_prefix(display: str, prefixes) -> bool:
    name = str(display or "").strip()
    return name != "" and not _SKIP_RE.search(name) and any(
        name.startswith(p) for p in prefixes)


def persona_exists(persona: str, persona_dir: str | None = None) -> bool:
    return os.path.exists(os.path.join(persona_dir or PERSONA_DIR, f"{persona}.md"))


def _listen_pairs(cfg_io) -> list[list[str]]:
    out = []
    for e in ((cfg_io.parse_config() or {}).get("LISTEN_LIST") or []):
        if isinstance(e, (list, tuple)) and e:
            out.append([str(e[0]), str(e[1] if len(e) > 1 and e[1] else e[0])])
    return out


def _match_prefix(display: str, prefixes) -> str:
    """命中前缀则返回去掉前缀后的底子名，否则返回空串。"""
    name = str(display or "").strip()
    if not name or _SKIP_RE.search(name):
        return ""
    for p in prefixes:
        if name.startswith(p):
            return name[len(p):].strip()
    return ""


def match_prefix(display: str, prefixes) -> bool:
    name = str(display or "").strip()
    return name != "" and _match_prefix(name, prefixes) != ""


def _watched_by_wxid(store) -> tuple[dict[str, dict], set[str], set[str]]:
    """已接入过的好友（wxid -> contacts 行）+ 老熟人（有聊天历史的 wxid / 显示名）。

    老熟人 = 观察器上线前就聊过的存量好友（如手动试过的 买菜-老王）：
    只纠人设、补登记，不给他们补发欢迎语；真·新好友（无历史）才发。
    按名字兜底是因为存量 contacts 行未必落过 wxid，只认 wxid 会误判成新人。
    """
    done, familiar_wx, familiar_name = {}, set(), set()
    try:
        for c in store.list_contacts(limit=2000) or []:
            prof = c.get("profile") or {}
            wxid = str(c.get("wxid") or "")
            if int(c.get("last_ts") or 0) > 0 or int(c.get("msg_count") or 0) > 0:
                if wxid:
                    familiar_wx.add(wxid)
                name = str(c.get("chat_name") or "").strip()
                if name:
                    familiar_name.add(name)
            if isinstance(prof, dict) and prof.get("grocery_watch") and wxid:
                done[wxid] = c
    except Exception:
        pass
    return done, familiar_wx, familiar_name


def _ensure_pair(pairs: list, by_name: dict, display: str, persona: str) -> bool:
    """保证 LISTEN_LIST 里有 [display, persona]，返回是否发生改动。"""
    p = by_name.get(display)
    if p is not None:
        if p[1] != persona:
            p[1] = persona
            return True
        return False
    pairs.append([display, persona])
    by_name[display] = pairs[-1]
    return True


def scan_once(wx, store, log=None, *, cfg_io=None, persona_dir=None,
              db=None, now=None) -> int:
    """扫一轮通讯录。返回本轮新接入的人数。任何异常都吞掉，绝不让调用方出错。"""
    try:
        if cfg_io is None:
            import config_editor as cfg_io
        cfg = _cfg(cfg_io)
        if not cfg["enabled"] or not cfg["prefixes"]:
            return 0
        card = cfg.get("card") if isinstance(cfg.get("card"), dict) else None
        if card and not (card.get("title") or card.get("sections")):
            card = None
        if not persona_exists(cfg["persona"], persona_dir):
            if log:
                log(f"好友观察：人设文件不存在 {cfg['persona']}.md，跳过本轮", "warning")
            return 0
        database = db if db is not None else getattr(wx, "_db", None)
        if database is None:
            return 0
        try:
            names = database.nickname_map(refresh=True) or {}
        except Exception:
            return 0
        now = now or time.time()
        watched, familiar_wx, familiar_name = _watched_by_wxid(store)
        pairs = _listen_pairs(cfg_io)
        by_name = {p[0]: p for p in pairs}
        changed = False
        onboarded = 0
        for wxid, display in names.items():
            wxid = str(wxid or "")
            display = str(display or "").strip()
            if not display or _SKIP_RE.search(wxid) or not match_prefix(display, cfg["prefixes"]):
                continue
            prev = watched.get(wxid)
            if prev is not None:
                old = str(prev.get("chat_name") or "")
                if old and old != display:
                    # 改备注：监听跟人走（原有条目就地改名），欢迎语不重发
                    if old in by_name:
                        by_name[old][0] = display
                        by_name[old][1] = cfg["persona"]
                        changed = True
                    else:
                        changed = _ensure_pair(pairs, by_name, display, cfg["persona"]) or changed
                    prof = dict(prev.get("profile") or {})
                    prof["grocery_watch"] = {"ts": now, "renamed_from": old}
                    store.save_contact(display, chat_type="private", wxid=wxid,
                                       remark=display, profile=prof)
                    if log:
                        log(f"买菜好友改备注：{old} → {display}（监听跟人走，不重发欢迎语）")
                elif not old:
                    changed = _ensure_pair(pairs, by_name, display, cfg["persona"]) or changed
                continue
            # 新熟人（有历史的老朋友改了带前缀备注）：纠人设+登记，不发欢迎语
            base = _match_prefix(display, cfg["prefixes"])
            if wxid in familiar_wx or display in familiar_name or base in familiar_name:
                changed = _ensure_pair(pairs, by_name, display, cfg["persona"]) or changed
                store.save_contact(display, chat_type="private", wxid=wxid,
                                   remark=display, auto_reply=1,
                                   profile={"grocery_watch": {"ts": now, "backfill": True}})
                if log:
                    log(f"买菜好友补登记（有历史，不发欢迎语）：{display}")
                continue
            # 真·新好友接入三件套：监听名单 + 建档 + 欢迎语排队
            changed = _ensure_pair(pairs, by_name, display, cfg["persona"]) or changed
            store.save_contact(
                display, chat_type="private", wxid=wxid, remark=display,
                auto_reply=1, profile={"grocery_watch": {"ts": now}})
            # 红线（12-20 用户拍板）：欢迎只有小票 PNG 一种形态，card 未配置就只接入不发
            if card:
                store.create_outbox("welcome_card", chat_name=display,
                                    payload={"card": card})
            elif log:
                log(f"买菜好友已接入但未发欢迎：card 小票文案未配置（不发文字版）：{display}", "warning")
            onboarded += 1
            if log:
                log(f"买菜好友已接入：{display}（人设：{cfg['persona']}，欢迎语已排队）")
        if changed:
            cfg_io.update_config({"LISTEN_LIST": pairs})
        return onboarded
    except Exception as e:
        if log:
            log(f"好友观察扫描异常（忽略）: {e}", "warning")
        return 0
