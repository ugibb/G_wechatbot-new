# -*- coding: utf-8 -*-
"""小票式执行回执渲染器（微信侧适配层，不属于 grocery_core 领域层）。

领域层只交出结构化 dict，二期换成 HTML/卡片渲染时把本文件整块替换掉即可。

receipt dict 契约：
    action   大动作词，如「记下了」「划掉了」「已更新」
    title    小票抬头，默认「买菜清单」
    time     执行时间文本，如「2026-12-17 11:20 周三」
    rid      凭据编号，如「MC-1120-7F3」
    fields   [(标签, 值), ...]  单实体时的键值区
    items    [{"name","qty","date"}, ...]  多实体明细（不分组的简写）
    groups   [{"label","items":[...]}, ...]  带小标题的明细区（采购单用）
    note     一句汇总，如「清单待买 3 样」
    note_lines 汇总区最多几行（默认 2；采购单的理由给 4）
    footer   底部说明（有效期这类参数只出现在小票上，不进聊天气泡）
"""
from __future__ import annotations

import os

_FONTS = (
    ("bold", r"C:\Windows\Fonts\msyhbd.ttc"),
    ("bold", r"C:\Windows\Fonts\msyh.ttc"),
    ("bold", r"C:\Windows\Fonts\simhei.ttf"),
    ("regular", r"C:\Windows\Fonts\msyh.ttc"),
    ("regular", r"C:\Windows\Fonts\simhei.ttf"),
)

_INK = (32, 36, 40)
_GRAY = (128, 136, 144)
_LINE = (214, 220, 226)
_BG = (255, 255, 255)
_PAPER = (248, 249, 251)
_ACCENT = (22, 132, 96)
_ACCENT_BG = (233, 247, 240)


class ReceiptError(RuntimeError):
    pass


def _load_fonts(base):
    """按 bold/regular 各挑一个能加载的字体；全失败就退回 PIL 自带（会丢中文，直接判失败）。"""
    from PIL import ImageFont
    got = {}
    for role, path in _FONTS:
        if role in got or not os.path.exists(path):
            continue
        try:
            def make(size, p=path):
                return ImageFont.truetype(p, int(size))
            got[role] = make
        except Exception:
            continue
    if "regular" not in got:
        raise ReceiptError("没找到可用的中文字体，小票改走纯文本")
    got.setdefault("bold", got["regular"])
    return got


def _dashed(draw, x0, x1, y, seg, w, fill):
    x = int(x0)
    while x < x1:
        draw.line([(x, y), (min(x + seg, x1), y)], fill=fill, width=int(w))
        x += seg * 2


_NO_HEAD = "，。、；：！？）》”’.,;!?"      # 行首禁则标点：宁可超一点也不换行到开头


def _wrap(dr, text, font, maxw, max_lines=3):
    """按实测像素折行：微信气泡是比例字体，中文长值不折就顶到右边框外。"""
    lines, cur = [], ""
    for ch in text:
        if cur and dr.textlength(cur + ch, font=font) > maxw:
            if ch in _NO_HEAD:               # 标点跟着上一个字留在行尾
                cur += ch
                continue
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1][:-1] + "…"
    return lines or [""]


# 版式基准宽度：文件里所有尺寸常量都按 720 设计，输出去按 out_w 等比放大。
# 手机上微信全宽气泡约有 1170 物理像素，出图低于这个宽度就是被拉伸放大，字必然发虚。
DESIGN_W = 720
# 小票最少要竖到这个比例（高/宽）：短回执摊成竖幅，手机上不用双指放大就能读
MIN_ASPECT = 4.0 / 3.0


def render(receipt, out_path, width=1080):
    """渲染小票 PNG（竖幅、手机分辨率），返回路径。

    短回执（只记了一样）本来就只有三四行，硬拉成竖幅会留一大截空白纸尾巴，
    所以先按内容试排一次，偏矮就把字号整体放大重画——手机上字更大，比例也更竖。

    任何异常都抛 ReceiptError，由调用方降级成文字回执。
    """
    try:
        from PIL import Image, ImageDraw
    except Exception as e:
        raise ReceiptError("Pillow 不可用: %s" % e)

    rec = receipt or {}
    try:
        out_w = int(width)
    except Exception:
        out_w = DESIGN_W
    out_w = max(DESIGN_W, min(1600, out_w))
    z = out_w / float(DESIGN_W)               # 版式随输出宽度一起放大，保证每行字数不变
    s = 2.0 * z                               # 2x 超采样缩回，微信里字不发虚
    W = int(DESIGN_W * s)
    pad = 44 * s
    F = _load_fonts(W)
    H_MAX = int(3200 * s)

    title = str(rec.get("title") or "买菜清单")
    action = str(rec.get("action") or "已执行")
    rid = str(rec.get("rid") or "")
    when = str(rec.get("time") or "").strip()
    fields = [(str(a), str(b).strip()) for a, b in (rec.get("fields") or []) if str(b).strip()]
    items = [i for i in (rec.get("items") or []) if str(i.get("name") or "").strip()]
    groups = rec.get("groups") or ([{"items": items}] if items else [])
    try:
        note_lines = max(1, min(6, int(rec.get("note_lines") or 2)))
    except Exception:
        note_lines = 2
    note = str(rec.get("note") or "").strip()
    footer = str(rec.get("footer") or "").strip()

    def draw(k):
        """按字号倍率 k 画到内容结束（撕齿留给外面），返回内容底边 y。"""
        v = s * k                                 # 纵向节奏跟着字号走
        img = Image.new("RGB", (W, H_MAX), _PAPER)
        dr = ImageDraw.Draw(img)
        lab_f, val_f = F["regular"](28 * v), F["bold"](30 * v)
        small_f = F["regular"](24 * v)
        val_x = pad + 150 * s
        y = pad

        # 抬头：左标题，右时间；字号放大后两者会挤到一起，放不下就把时间挪到标题下一行
        title_f = F["bold"](40 * v)
        tw = dr.textlength(title, font=title_f)
        wt = dr.textlength(when, font=small_f) if when else 0
        same_line = when and pad + tw + 28 * s + wt <= W - pad
        dr.text((pad, y), title, font=title_f, fill=_INK)
        if when:
            if same_line:
                dr.text((W - pad - wt, y + 16 * v), when, font=small_f, fill=_GRAY)
            else:
                dr.text((W - pad - wt, y + 58 * v), when, font=small_f, fill=_GRAY)
        y += (112 if not same_line and when else 66) * v

        # 动作徽章 + 凭据编号（同一行，编号右对齐）
        badge = F["bold"](28 * v)
        bw = dr.textlength(action, font=badge) + 36 * s
        dr.rounded_rectangle([pad, y, pad + bw, y + 46 * v], radius=int(10 * s), fill=_ACCENT_BG)
        dr.text((pad + 18 * s, y + 8 * v), action, font=badge, fill=_ACCENT)
        if rid:
            dr.text((W - pad - dr.textlength(rid, font=small_f), y + 12 * v),
                    rid, font=small_f, fill=_GRAY)
        y += 66 * v

        _dashed(dr, pad, W - pad, y, 10 * s, 2 * s, _LINE)
        y += 22 * v

        for lab, val in fields:
            dr.text((pad, y), lab, font=lab_f, fill=_GRAY)
            lines = _wrap(dr, val, val_f, W - pad - val_x)
            for i, ln in enumerate(lines):
                dr.text((val_x, y + i * 44 * v), ln, font=val_f, fill=_INK)
            y += 52 * v + (len(lines) - 1) * 44 * v
        if fields:
            y += 4 * v

        # 明细区：一组明细可带小标题（采购单要分「家里缺的 / 今天建议加购」）
        grp_f = F["bold"](26 * v)
        for g in groups:
            gitems = [i for i in (g.get("items") or []) if str(i.get("name") or "").strip()]
            if not gitems:
                continue
            label = str(g.get("label") or "").strip()
            if label:
                dr.text((pad, y), label, font=grp_f, fill=_ACCENT)
                cnt = "%d 样" % len(gitems)
                cw = dr.textlength(cnt, font=small_f)
                dr.text((W - pad - cw, y + 2 * v), cnt, font=small_f, fill=_GRAY)
                y += 50 * v
            for it in gitems:
                name = it["name"] + (" " + it["qty"] if it.get("qty") else "")
                dr.text((pad, y), "·", font=val_f, fill=_ACCENT)
                lines = _wrap(dr, name, val_f, W - (pad + 26 * s) - (pad + 170 * s), max_lines=2)
                for i, ln in enumerate(lines):
                    dr.text((pad + 26 * s, y + i * 44 * v), ln, font=val_f, fill=_INK)
                if it.get("date"):
                    d = "%s 买" % it["date"]
                    w = dr.textlength(d, font=F["regular"](26 * v))
                    dr.text((W - pad - w, y + 4 * v), d, font=F["regular"](26 * v), fill=_GRAY)
                y += 54 * v + (len(lines) - 1) * 44 * v
            y += 8 * v

        for text, fnt, fill, lh, ml in ((note, F["regular"](28 * v), _INK, 44 * v, note_lines),
                                        (footer, F["regular"](24 * v), _GRAY, 38 * v, 2)):
            if not text:
                continue
            _dashed(dr, pad, W - pad, y, 10 * s, 2 * s, _LINE)
            y += 16 * v
            lines = _wrap(dr, text, fnt, W - 2 * pad, max_lines=ml)
            for i, ln in enumerate(lines):
                dr.text((pad, y + i * lh), ln, font=fnt, fill=fill)
            y += 52 * v + (len(lines) - 1) * lh
        return img, dr, y + 26 * v

    img, dr, y = draw(1.0)
    need = int(round(W * MIN_ASPECT))
    if y < need:
        k = min(1.6, (need / float(y)) ** 0.55)
        if k > 1.03:
            img, dr, y = draw(k)

    # 撕齿底边：纸色卡面 + 白色缺口，缩回后仍是「一张小票」的轮廓
    teeth = 16 * s
    bottom = max(y + teeth, min(need, y * 1.3 + teeth))
    if bottom > H_MAX:
        raise ReceiptError("小票内容超出画布")
    bottom = int(bottom)
    step = 24 * s
    x = 0
    while x < W:
        dr.polygon([(x, bottom), (x + step / 2, bottom - teeth), (x + step, bottom)], fill=_BG)
        x += step
    img = img.crop((0, 0, W, bottom))
    img = img.resize((max(int(W / 2.0), 1), max(int(bottom / 2.0), 1)), Image.LANCZOS)

    out = str(out_path)
    try:
        img.save(out, "PNG", optimize=True)
    except Exception as e:
        raise ReceiptError("小票写入失败: %s" % e)
    if not os.path.exists(out) or os.path.getsize(out) < 100:
        raise ReceiptError("小票渲染为空")
    return out


def plain_text(receipt) -> str:
    """降级用：字段行式文本回执（不用框线，微信比例字体会歪）。"""
    rec = receipt or {}
    out = ["%s｜%s" % (rec.get("icon") or "🛒", rec.get("action") or "已执行")]
    for k, v in (rec.get("fields") or []):
        if str(v).strip():
            out.append("%s: %s" % (k, v))
    items = [i for i in (rec.get("items") or []) if str(i.get("name") or "").strip()]
    groups = rec.get("groups") or ([{"items": items}] if items else [])
    for g in groups:
        rows = [i for i in (g.get("items") or []) if str(i.get("name") or "").strip()]
        if not rows:
            continue
        label = str(g.get("label") or "").strip()
        if label:
            out.append("%s（%d 样）" % (label, len(rows)))
        for it in rows:
            seg = "· %s%s" % (it["name"], " " + it["qty"] if it.get("qty") else "")
            if it.get("date"):
                seg += "（%s 买）" % it["date"]
            out.append(seg)
    if rec.get("note"):
        out.append(rec["note"])
    if rec.get("footer"):
        out.append(rec["footer"])
    return "\n".join(out)
