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
    groups   [{"label","kind","items":[...]}, ...]  带小标题的明细区（采购单用）
             kind="need" 画 ○（待勾），kind="plus" 画 +（看心情加购），默认画点
    note     一句汇总，如「清单待买 3 样」
    note_lines 汇总区最多几行（默认 2；采购单的理由给 4）
    footer   底部说明（有效期这类参数只出现在小票上，不进聊天气泡）
    scene_tag / est_minutes  顶部轻标签（「冬日快手版 · 20 分钟做熟」），日历感靠它
    note_block               理由区包一层极浅灰底，和清单拉开层级
    items[].tag / items[].urgent  右侧极简微标签；urgent 走橙红描边，加购（kind="plus"）的属性
                                   铺一层和理由同色的浅灰底，缺货组的状态标签仍是纯灰字

除 scene_tag/note_block 外的老字段行为不变：不传新键就是原来那张票。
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
_FAINT = (234, 238, 242)
_BG = (255, 255, 255)
_PAGE = (237, 240, 243)
_SHADE = (170, 176, 184)
_ACCENT = (22, 132, 96)
_ACCENT_BG = (233, 247, 240)
_HOT = (198, 78, 40)
_BLOCK = (246, 248, 250)
_CHIP = (110, 120, 132)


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
MARKS = {"need": "○", "plus": "+"}


def _torn_edge(mask, W, y, teeth, step, top=True, bottom=True):
    """把纸的上下边缘啃成锯齿——只留底边锯齿，读起来像裁过的纸，不像手撕的小票。"""
    from PIL import ImageDraw
    dr = ImageDraw.Draw(mask)
    x = 0
    while x < W:
        if top:
            dr.polygon([(x, -1), (x + step, -1), (x + step / 2, teeth)], fill=0)
        if bottom:
            dr.polygon([(x, y + 1), (x + step, y + 1), (x + step / 2, y - teeth)], fill=0)
        x += step


def render(receipt, out_path, width=1080):
    """渲染小票 PNG（竖幅、手机分辨率），返回路径。

    短回执（只记了一样）本来就只有三四行，硬拉成竖幅会留一大截空白纸尾巴，
    所以先按内容试排一次，偏矮就把字号整体放大重画——手机上字更大，比例也更竖。

    任何异常都抛 ReceiptError，由调用方降级成文字回执。
    """
    try:
        from PIL import Image, ImageDraw, ImageFilter
    except Exception as e:
        raise ReceiptError("Pillow 不可用: %s" % e)

    rec = receipt or {}
    try:
        out_w = int(width)
    except Exception:
        out_w = DESIGN_W
    out_w = max(DESIGN_W, min(1600, out_w))
    z = out_w / float(DESIGN_W)
    s = 2.0 * z                               # 2x 超采样缩回，微信里字不发虚

    page_margin = int(38 * s)                 # 纸外留白：让「一张纸」有轮廓
    teeth = int(15 * s)
    step = int(24 * s)
    W = int(DESIGN_W * s)                     # 整页宽（含留白）
    paper_w = W - 2 * page_margin
    pad = int(40 * s)
    top_band = int(16 * s)
    H_MAX = int(3400 * s)

    title = str(rec.get("title") or "买菜清单")
    action = str(rec.get("action") or "已执行")
    rid = str(rec.get("rid") or "")
    when = str(rec.get("time") or "").strip()
    scene = str(rec.get("scene_tag") or "").strip()
    try:
        minutes = int(rec.get("est_minutes") or 0)
    except Exception:
        minutes = 0
    fields = [(str(a), str(b).strip()) for a, b in (rec.get("fields") or []) if str(b).strip()]
    items = [i for i in (rec.get("items") or []) if str(i.get("name") or "").strip()]
    groups = rec.get("groups") or ([{"items": items}] if items else [])
    try:
        note_lines = max(1, min(6, int(rec.get("note_lines") or 2)))
    except Exception:
        note_lines = 2
    note = str(rec.get("note") or "").strip()
    footer = str(rec.get("footer") or "").strip()

    F = _load_fonts(paper_w)

    def draw(k):
        """按字号倍率 k 画纸面内容（撕齿留给外面），返回 (纸面图, 内容底边 y)。"""
        v = s * k                                 # 纵向节奏跟着字号走
        img = Image.new("RGB", (paper_w, H_MAX), _BG)
        dr = ImageDraw.Draw(img)
        lab_f, val_f = F["regular"](28 * v), F["bold"](30 * v)
        small_f = F["regular"](24 * v)
        val_x = pad + 150 * s
        y = top_band + pad

        # 顶部轻标签：季节+节奏，让每天这张票看起来不是同一张
        if scene or minutes:
            pill_f = F["bold"](24 * v)
            seg = " · ".join([x for x in [scene, ("%d 分钟做熟" % minutes) if minutes else ""] if x])
            pw = dr.textlength(seg, font=pill_f) + 34 * s
            dr.rounded_rectangle([pad, y, pad + pw, y + 42 * v], radius=int(9 * s), fill=_FAINT)
            dr.text((pad + 17 * s, y + 7 * v), seg, font=pill_f, fill=(96, 106, 118))
            y += 58 * v

        # 抬头：左标题，右时间；字号放大后两者会挤到一起，放不下就把时间挪到标题下一行
        title_f = F["bold"](40 * v)
        tw = dr.textlength(title, font=title_f)
        wt = dr.textlength(when, font=small_f) if when else 0
        same_line = when and pad + tw + 28 * s + wt <= paper_w - pad
        dr.text((pad, y), title, font=title_f, fill=_INK)
        if when:
            if same_line:
                dr.text((paper_w - pad - wt, y + 16 * v), when, font=small_f, fill=_GRAY)
            else:
                dr.text((paper_w - pad - wt, y + 58 * v), when, font=small_f, fill=_GRAY)
        y += (112 if not same_line and when else 66) * v

        # 动作徽章 + 凭据编号（同一行，编号右对齐）
        badge = F["bold"](28 * v)
        bw = dr.textlength(action, font=badge) + 36 * s
        dr.rounded_rectangle([pad, y, pad + bw, y + 46 * v], radius=int(10 * s), fill=_ACCENT_BG)
        dr.text((pad + 18 * s, y + 8 * v), action, font=badge, fill=_ACCENT)
        if rid:
            dr.text((paper_w - pad - dr.textlength(rid, font=small_f), y + 12 * v),
                    rid, font=small_f, fill=_GRAY)
        y += 66 * v

        _dashed(dr, pad, paper_w - pad, y, 10 * s, 2 * s, _LINE)
        y += 22 * v

        for lab, val in fields:
            dr.text((pad, y), lab, font=lab_f, fill=_GRAY)
            lines = _wrap(dr, val, val_f, paper_w - pad - val_x)
            for i, ln in enumerate(lines):
                dr.text((val_x, y + i * 44 * v), ln, font=val_f, fill=_INK)
            y += 52 * v + (len(lines) - 1) * 44 * v
        if fields:
            y += 4 * v

        # 明细区：一组明细可带小标题（采购单要分「家里缺的 / 今天建议加购」）
        grp_f = F["bold"](26 * v)
        glist = [g for g in groups if [i for i in (g.get("items") or []) if str(i.get("name") or "").strip()]]
        for gi, g in enumerate(glist):
            gitems = [i for i in (g.get("items") or []) if str(i.get("name") or "").strip()]
            if not gitems:
                continue
            label = str(g.get("label") or "").strip()
            mark = MARKS.get(str(g.get("kind") or ""), "·")
            if label:
                dr.text((pad, y), label, font=grp_f, fill=_ACCENT)
                cnt = "%d 样" % len(gitems)
                cw = dr.textlength(cnt, font=small_f)
                dr.text((paper_w - pad - cw, y + 2 * v), cnt, font=small_f, fill=_GRAY)
                y += 50 * v
            for it in gitems:
                name = it["name"] + (" " + it["qty"] if it.get("qty") else "")
                dr.text((pad, y), mark, font=val_f, fill=_ACCENT)
                dot_x = pad + (30 if mark != "·" else 26) * s
                right_w = 170 * s
                tag = str(it.get("tag") or "").strip()
                if not tag and it.get("date"):
                    tag = "%s 买" % it["date"]
                if tag:
                    tag_f = F["regular"](24 * v)
                    tw2 = dr.textlength(tag, font=tag_f)
                    tx = paper_w - pad - tw2
                    if it.get("urgent"):
                        box_f = F["bold"](22 * v)
                        bw2 = dr.textlength(tag, font=box_f) + 24 * s
                        bx = paper_w - pad - bw2
                        dr.rounded_rectangle([bx, y + 2 * v, bx + bw2, y + 38 * v],
                                             radius=int(8 * s), outline=_HOT, width=int(2 * s))
                        dr.text((bx + 12 * s, y + 7 * v), tag, font=box_f, fill=_HOT)
                        right_w = bw2 + 18 * s
                    else:
                        # 加购的属性是「可选的口味提示」，铺一层和理由同色的浅灰底，
                        # 跟缺货组那种纯灰字的状态标签拉开：一个是属性，一个是处置。
                        if str(g.get("kind") or "") == "plus":
                            bw2 = tw2 + 26 * s
                            bx = paper_w - pad - bw2
                            dr.rounded_rectangle([bx, y + 1 * v, bx + bw2, y + 37 * v],
                                                 radius=int(9 * s), fill=_BLOCK)
                            dr.text((bx + 13 * s, y + 7 * v), tag, font=tag_f, fill=_CHIP)
                            right_w = bw2 + 12 * s
                        else:
                            dr.text((tx, y + 8 * v), tag, font=tag_f, fill=_GRAY)
                            right_w = tw2 + 18 * s
                lines = _wrap(dr, name, val_f, paper_w - dot_x - (pad + right_w), max_lines=2)
                for i, ln in enumerate(lines):
                    dr.text((dot_x, y + i * 44 * v), ln, font=val_f, fill=_INK)
                y += 54 * v + (len(lines) - 1) * 44 * v
            # 组间要比行间的呼吸更宽，否则两组明细糊成一整列
            y += 8 * v if gi == len(glist) - 1 else 30 * v

        # 理由区：灰底色块把它和清单彻底分开——先扫清单，余光看批注
        if note:
            fnt = F["regular"](28 * v)
            lines = _wrap(dr, note, fnt, paper_w - 2 * (pad + 20 * s), max_lines=note_lines)
            box_h = 40 * v + len(lines) * 44 * v
            block = bool(rec.get("note_block"))
            top = y - 6 * v
            if block:
                dr.rounded_rectangle([pad - 14 * s, top, paper_w - pad + 14 * s, top + box_h],
                                     radius=int(12 * s), fill=_BLOCK)
            else:
                _dashed(dr, pad, paper_w - pad, y, 10 * s, 2 * s, _LINE)
            y += 16 * v
            for i, ln in enumerate(lines):
                dr.text((pad + 20 * s if block else pad, y + i * 44 * v), ln, font=fnt, fill=_INK)
            # 色块是有面积的实体，收尾必须落在块外再留一段气口；老版式（虚线分隔）行为不变
            y = top + box_h + 26 * v if block else y + box_h - 24 * v

        if footer:
            _dashed(dr, pad, paper_w - pad, y, 10 * s, 2 * s, _LINE)
            y += 16 * v
            fnt = F["regular"](24 * v)
            lines = _wrap(dr, footer, fnt, paper_w - 2 * pad, max_lines=2)
            for i, ln in enumerate(lines):
                dr.text((pad, y + i * 38 * v), ln, font=fnt, fill=_GRAY)
            y += 52 * v + (len(lines) - 1) * 38 * v
        return img, int(y + 26 * v)

    img, y = draw(1.0)
    need = int(W * MIN_ASPECT) - 2 * page_margin
    if y < need:
        k = min(1.9, (need / float(y)) ** 0.55)
        if k > 1.03:
            img, y = draw(k)
    # 字号放大到上限还是偏矮，就用纸面本身把竖幅补齐——留一截空白纸尾，
    # 比在手机上摊成一条横幅好读；上限 1.3 倍是防止短回执拖出一大段空纸。
    bottom = max(y + teeth, min(need, int(y * 1.3) + teeth))
    if bottom > H_MAX:
        raise ReceiptError("小票内容超出画布")
    bottom = int(bottom)

    # 纸轮廓：上下撕齿 + 一层柔和投影，缩到手机宽度后仍看得出是「一张纸」
    img = img.crop((0, 0, paper_w, bottom))
    mask = Image.new("L", (paper_w, bottom), 256)
    _torn_edge(mask, paper_w, bottom, teeth, step)

    page_h = bottom + 2 * page_margin
    page = Image.new("RGB", (W, page_h), _PAGE)
    sh = Image.new("L", (W, page_h), 0)
    sh.paste(mask, (page_margin, page_margin + int(9 * s)))
    sh = sh.filter(ImageFilter.GaussianBlur(8 * s))
    page.paste(Image.new("RGB", (W, page_h), _SHADE), (0, 0), sh)
    page.paste(img, (page_margin, page_margin), mask)

    out = str(out_path)
    try:
        page = page.resize((out_w, max(int(page_h * out_w / float(W)), 1)), Image.LANCZOS)
        page.save(out, "PNG", optimize=True)
    except Exception as e:
        raise ReceiptError("小票写入失败: %s" % e)
    if not os.path.exists(out) or os.path.getsize(out) < 100:
        raise ReceiptError("小票渲染为空")
    return out


def plain_text(receipt) -> str:
    """降级用：字段行式文本回执（不用框线，微信比例字体会歪）。"""
    rec = receipt or {}
    head = "%s｜%s" % (rec.get("icon") or "🛒", rec.get("action") or "已执行")
    scene = str(rec.get("scene_tag") or "").strip()
    if scene:
        head = "%s｜%s" % (scene, head)
    out = [head]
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
        mark = MARKS.get(str(g.get("kind") or ""), "·")
        if label:
            out.append("%s（%d 样）" % (label, len(rows)))
        for it in rows:
            seg = "%s %s%s" % (mark, it["name"], " " + it["qty"] if it.get("qty") else "")
            tag = str(it.get("tag") or "").strip() or ("%s 买" % it["date"] if it.get("date") else "")
            if tag:
                seg += "（%s）" % tag
            out.append(seg)
    if rec.get("note"):
        out.append(rec["note"])
    if rec.get("footer"):
        out.append(rec["footer"])
    return "\n".join(out)
