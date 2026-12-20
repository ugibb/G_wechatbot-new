# -*- coding: utf-8 -*-
"""小票式执行回执渲染器（微信侧适配层，不属于 grocery_core 领域层）。

版式对齐 `02-doc/04-plugins/AI 家庭买菜小票 · 交互原型.html`（暖纸风）：
米色纸底 + 细噪点、白色纸张双层柔影、上下手撕齿、暖绿主色、琥珀加急、
等宽编号胶囊、编号分区（01 / 02）与带小标题的批注块。二期换成 HTML/卡片
渲染时把本文件整块替换掉即可。

receipt dict 契约：
    action   大动作词，如「记下了」「划掉了」「已配好」——顶部绿色胶囊（带圆点）
    title    小票抬头，如「今日买菜单」
    time     执行时间文本，标题下面那行灰字
    rid      凭据编号，右上角等宽胶囊
    fields   [(标签, 值), ...]  单实体时的键值区
    items    [{"name","qty","date"}, ...]  多实体明细（不分组的简写）
    groups   [{"label","kind","items":[...]}, ...]  带小标题的明细区（采购单用）
             kind="need" 画空心圈（待勾），kind="plus" 画软绿底加号（看心情加购）
             分区标题自动编号「01 / 家里缺的」
    note     一段汇总/理由
    note_lines   理由区最多几行（默认 2；采购单的理由给 5）
    note_label   批注块小标题，如「今日主理人批注」
    note_hint    小标题后面的浅色补语，如「一句话理由」
    footer   底部说明（有效期这类参数只出现在小票上，不进聊天气泡）
    scene_tag / est_minutes  场景胶囊（「冬日暖身版 · 30 分钟做熟」），日历感靠它
    pending  右上角「N 样待购」，不传就从 groups/items 里数
    note_block   True=理由包成暖灰卡片（带描边），False=虚线分隔的老式一行汇总
    items[].tag / items[].urgent  右侧极简微标签；urgent 走琥珀填充胶囊

老字段行为不变：不传新键就是不显示那一块。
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
# 编号/计数这类拉丁数字走等宽，和原型里的 ui-monospace 一个意思；缺 Consolas 就用常规字体
_MONO = (r"C:\Windows\Fonts\consola.ttf", r"C:\Windows\Fonts\lucon.ttf")

# 暖纸调色板
_PAGE = (242, 241, 236)       # 背景米色
_BG = (255, 255, 255)         # 纸面
_INK = (31, 35, 40)           # 主墨
_MUTED = (110, 119, 129)      # 次要灰
_LIGHT = (156, 163, 175)      # 更浅的计数灰
_SOFT = (55, 65, 81)          # 批注正文
_ACCENT = (45, 106, 79)       # 暖绿
_ACC_BG = (233, 242, 237)
_ACC_BD = (205, 227, 215)
_HOT = (180, 83, 9)           # 琥珀加急
_HOT_BG = (254, 243, 199)
_HOT_BD = (253, 230, 138)
_DASH = (214, 211, 203)       # 暖虚线
_CHIP = (247, 246, 242)       # 中性胶囊底
_CHIP_BD = (235, 232, 224)
_BLK = (248, 247, 243)        # 批注块底
_BLK_BD = (236, 234, 226)


class ReceiptError(RuntimeError):
    pass


def _load_fonts(base):
    """按 bold/regular/mono 各挑一个能加载的字体；全失败就退回 PIL 自带（会丢中文，直接判失败）。"""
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
    mono = next((p for p in _MONO if os.path.exists(p)), None)
    if mono:
        try:
            ImageFont.truetype(mono, 10)

            def mk(size, p=mono):
                return ImageFont.truetype(p, int(size))
            got["mono"] = mk
        except Exception:
            pass
    got.setdefault("mono", got["regular"])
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
# 明细行左侧符号（降级文字仍用得上；纸面上画的是真圆圈，比 ○ 这种全角字符稳）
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


def _grain(page, s, alpha=9):
    """背景铺一层极淡的纸感网点（原型是 radial-gradient 点阵），纯装饰，失败就算了。"""
    from PIL import ImageDraw
    try:
        dr = ImageDraw.Draw(page)
        gap = int(32 * s)
        r = max(1, int(1.6 * s))
        tint = tuple(max(0, c - alpha) for c in _PAGE)
        y = gap // 2
        while y < page.height:
            x = gap // 2
            while x < page.width:
                dr.ellipse([x - r, y - r, x + r, y + r], fill=tint)
                x += gap
            y += gap
    except Exception:
        pass


def _shadow(page, mask, ox, oy, blur, alpha, s):
    """柔影叠一层：原型用了「一大柔 + 一小贴」两层 drop-shadow。"""
    from PIL import Image, ImageFilter
    try:
        sh = Image.new("L", page.size, 0)
        sh.paste(mask, (int(ox), int(oy)))
        sh = sh.filter(ImageFilter.GaussianBlur(max(1.0, blur * s)))
        sh = sh.point(lambda a: int(a * alpha))
        page.paste(Image.new("RGB", page.size, _INK), (0, 0), sh)
    except Exception:
        pass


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
    z = out_w / float(DESIGN_W)
    s = 2.0 * z                               # 2x 超采样缩回，微信里字不发虚

    page_margin = int(38 * s)                 # 纸外留白：让「一张纸」有轮廓
    teeth = int(19 * s)
    step = int(26 * s)
    W = int(DESIGN_W * s)                     # 整页宽（含留白）
    paper_w = W - 2 * page_margin
    pad = int(39 * s)                         # 纸面内边距（原型 px-6）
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
    glist = [g for g in groups
             if [i for i in (g.get("items") or []) if str(i.get("name") or "").strip()]]
    try:
        note_lines = max(1, min(6, int(rec.get("note_lines") or 2)))
    except Exception:
        note_lines = 2
    note = str(rec.get("note") or "").strip()
    footer = str(rec.get("footer") or "").strip()
    note_label = str(rec.get("note_label") or "").strip()
    note_hint = str(rec.get("note_hint") or "").strip()
    block = bool(rec.get("note_block"))
    try:
        pending = int(rec.get("pending"))
    except Exception:
        pending = sum(len([i for i in (g.get("items") or []) if str(i.get("name") or "").strip()])
                      for g in glist) if glist else 0

    F = _load_fonts(paper_w)

    def draw(k):
        """按字号倍率 k 画纸面内容（撕齿留给外面），返回 (纸面图, 内容底边 y)。"""
        v = s * k                                 # 纵向节奏跟着字号走
        img = Image.new("RGB", (paper_w, H_MAX), _BG)
        dr = ImageDraw.Draw(img)
        right = paper_w - pad
        lab_f, val_f = F["regular"](24 * v), F["regular"](24 * v)

        def mfont(size, txt):
            """Consolas 没有中文字形，混了中文还走等宽就成豆腐块——纯 ASCII 才用等宽。"""
            return F["mono" if str(txt).isascii() else "regular"](size)

        y = int(32 * s)                       # 纸面顶部留白（原型 pt-5）

        # 抬头：左标题（下面一行日期），右上等宽编号胶囊
        title_f = F["bold"](31 * v)
        tw = dr.textlength(title, font=title_f)
        chip_f = mfont(18 * v, rid)
        ch_w = dr.textlength(rid, font=chip_f) + 26 * s if rid else 0
        dr.text((pad, y), title, font=title_f, fill=_INK)
        if rid:
            cy = y + 4 * v
            dr.rounded_rectangle([right - ch_w, cy, right, cy + 32 * v],
                                 radius=int(10 * s), fill=_CHIP, outline=_CHIP_BD,
                                 width=max(1, int(1.6 * s)))
            dr.text((right - ch_w + 13 * s, cy + 5 * v), rid, font=chip_f, fill=_MUTED)
        y += 46 * v
        if when:
            dr.text((pad, y), when, font=F["regular"](19 * v), fill=_MUTED)
            y += 30 * v

        # 状态胶囊（暖绿带圆点）+ 场景胶囊（中性底）；右侧待购计数
        pill_f = F["bold"](18 * v)
        dot = int(10 * s)

        def pill(x, top, txt, fill, text, bd, dotc):
            """画一枚胶囊，返回它的宽度（圆点算进宽度里）。"""
            w = dr.textlength(txt, font=pill_f) + 32 * s + ((dot + 10 * s) if dotc else 0)
            dr.rounded_rectangle([x, top, x + w, top + 32 * v], radius=int(16 * s),
                                 fill=fill, outline=bd, width=max(1, int(1.6 * s)))
            tx = x + 16 * s
            if dotc:
                dy = top + 16 * v
                dr.ellipse([tx, dy - dot / 2, tx + dot, dy + dot / 2], fill=text)
                tx += dot + 10 * s
            dr.text((tx, top + 6 * v), txt, font=pill_f, fill=text)
            return w

        scene_seg = " · ".join([x for x in [scene, ("%d 分钟做熟" % minutes) if minutes else ""] if x])
        act_w = dr.textlength(action, font=pill_f) + 32 * s + dot + 10 * s
        scn_w = dr.textlength(scene_seg, font=pill_f) + 32 * s if scene_seg else 0
        cnt = F["regular"](19 * v)
        cnt_seg = ("· %d 样待购" % pending) if pending else ""
        cnt_w = dr.textlength(cnt_seg, font=cnt) if cnt_seg else 0
        # 一行放得下就并排，放不下把场景胶囊挪到下一行——别挤到计数上去
        one_line = scene_seg and (act_w + 10 * s + scn_w + 24 * s + cnt_w <= paper_w - 2 * pad)
        py = y + int(23 * s)
        pill(pad, py, action, _ACC_BG, _ACCENT, _ACC_BD, True)
        if one_line:
            pill(pad + act_w + 10 * s, py, scene_seg, _CHIP, _MUTED, _CHIP_BD, False)
        if cnt_seg:
            dr.text((right - cnt_w, py + 5 * v), cnt_seg, font=cnt, fill=_MUTED)
        y = py + 32 * v
        if scene_seg and not one_line:
            sy = y + int(11 * s)
            pill(pad, sy, scene_seg, _CHIP, _MUTED, _CHIP_BD, False)
            y = sy + 32 * v

        def rule(gap_a, gap_b, label=None):
            nonlocal y
            y += gap_a * v
            _dashed(dr, pad, right, y, int(9 * s), max(1, int(1.6 * s)), _DASH)
            y += gap_b * v

        rule(26, 26)

        for lab, val in fields:
            dr.text((pad, y), lab, font=lab_f, fill=_MUTED)
            val_x = pad + 150 * s
            lines = _wrap(dr, val, val_f, right - val_x)
            for i, ln in enumerate(lines):
                dr.text((val_x, y + i * 38 * v), ln, font=val_f, fill=_INK)
            y += 46 * v + (len(lines) - 1) * 38 * v
        if fields:
            y += 6 * v

        # 明细区：分区标题自动编号，组间用虚线分隔（原型的 01 / 02 节奏）
        grp_f = F["bold"](19 * v)
        small_f = F["regular"](18 * v)   # 「4 样」带中文，等宽会画成豆腐
        name_f = F["regular"](24 * v)
        tag_f = F["regular"](18 * v)
        hot_f = F["bold"](17 * v)
        circ = int(26 * s)
        for gi, g in enumerate(glist):
            gitems = [i for i in (g.get("items") or []) if str(i.get("name") or "").strip()]
            label = str(g.get("label") or "").strip()
            kind = str(g.get("kind") or "")
            if label:
                head = "%02d / %s" % (gi + 1, label) if len(glist) > 1 else label
                dr.text((pad, y), head, font=grp_f, fill=_ACCENT)
                cw = dr.textlength("%d 样" % len(gitems), font=small_f)
                dr.text((right - cw, y + 1 * v), "%d 样" % len(gitems), font=small_f, fill=_LIGHT)
                y += 51 * v
            for it in gitems:
                name = it["name"] + (" " + it["qty"] if it.get("qty") else "")
                mx, my = pad, y + int(16 * v)
                if kind == "plus":
                    dr.ellipse([mx, my, mx + circ, my + circ], fill=_ACC_BG)
                    q = int(8 * s)
                    dr.line([(mx + circ / 2, my + circ / 2 - q), (mx + circ / 2, my + circ / 2 + q)],
                            fill=_ACCENT, width=max(1, int(2 * s)))
                    dr.line([(mx + circ / 2 - q, my + circ / 2), (mx + circ / 2 + q, my + circ / 2)],
                            fill=_ACCENT, width=max(1, int(2 * s)))
                else:
                    dr.ellipse([mx, my, mx + circ, my + circ], outline=_LIGHT,
                               width=max(1, int(1.8 * s)))
                dot_x = pad + circ + int(16 * s)
                right_w = 150 * s
                tag = str(it.get("tag") or "").strip()
                if not tag and it.get("date"):
                    tag = "%s 买" % it["date"]
                if tag:
                    tw2 = dr.textlength(tag, font=tag_f)
                    if it.get("urgent"):
                        bw2 = dr.textlength(tag, font=hot_f) + 26 * s
                        bx = right - bw2
                        dr.rounded_rectangle([bx, y + int(10 * v), bx + bw2, y + int(10 * v) + 32 * v],
                                             radius=int(7 * s), fill=_HOT_BG, outline=_HOT_BD,
                                             width=max(1, int(1.6 * s)))
                        dr.text((bx + 13 * s, y + int(15 * v)), tag, font=hot_f, fill=_HOT)
                        right_w = bw2 + 14 * s
                    else:
                        # 加购属性是「可选的口味提示」，铺一层中性暖灰底，和缺货组的
                        # 纯灰字状态标签拉开：一个是属性，一个是处置。
                        if kind == "plus":
                            bw2 = tw2 + 26 * s
                            bx = right - bw2
                            dr.rounded_rectangle([bx, y + int(10 * v), bx + bw2, y + int(10 * v) + 32 * v],
                                                 radius=int(7 * s), fill=_CHIP, outline=_CHIP_BD,
                                                 width=max(1, int(1.6 * s)))
                            dr.text((bx + 13 * s, y + int(15 * v)), tag, font=tag_f, fill=_MUTED)
                            right_w = bw2 + 14 * s
                        else:
                            dr.text((right - tw2, y + int(17 * v)), tag, font=tag_f, fill=_MUTED)
                            right_w = tw2 + 18 * s
                lines = _wrap(dr, name, name_f, right - right_w - dot_x, max_lines=2)
                for i, ln in enumerate(lines):
                    dr.text((dot_x, y + int(13 * v) + i * 38 * v), ln, font=name_f, fill=_INK)
                y += 58 * v + (len(lines) - 1) * 38 * v
            if gi != len(glist) - 1:
                rule(26, 26)

        # 批注区：暖灰卡片夹在两条虚线之间 + 小标题，把「为什么」和清单彻底分层
        dashed = False
        if note:
            if block:
                rule(26, 26)
                fnt = F["regular"](21 * v)
                lines = _wrap(dr, note, fnt, paper_w - 2 * (pad + 26 * s), max_lines=note_lines)
                head_h = 34 * v if note_label else 0
                box_h = int(23 * s) * 2 + head_h + len(lines) * 35 * v
                top = y
                dr.rounded_rectangle([pad, top, right, top + box_h], radius=int(19 * s),
                                     fill=_BLK, outline=_BLK_BD, width=max(1, int(1.6 * s)))
                ty = top + int(23 * s)
                if note_label:
                    dr.text((pad + 26 * s, ty), note_label, font=F["bold"](18 * v), fill=_INK)
                    if note_hint:
                        hx = pad + 26 * s + dr.textlength(note_label, font=F["bold"](18 * v)) + 10 * s
                        dr.text((hx, ty + 2 * v), "· " + note_hint, font=mfont(16 * v, note_hint), fill=_MUTED)
                    ty += head_h
                for i, ln in enumerate(lines):
                    dr.text((pad + 26 * s, ty + i * 35 * v), ln, font=fnt, fill=_SOFT)
                y = top + box_h
                rule(26, 26)
                dashed = True
            else:
                rule(20, 20)
                fnt = F["regular"](24 * v)
                lines = _wrap(dr, note, fnt, paper_w - 2 * pad, max_lines=note_lines)
                for i, ln in enumerate(lines):
                    dr.text((pad, y + i * 38 * v), ln, font=fnt, fill=_SOFT)
                y += len(lines) * 38 * v

        if footer:
            if not dashed:                      # 批注块后面已经铺过一条虚线，别叠着画两遍
                _dashed(dr, pad, right, y, int(9 * s), max(1, int(1.6 * s)), _DASH)
                y += int(20 * s)
            fnt = F["regular"](18 * v)
            lines = _wrap(dr, footer, fnt, paper_w - 2 * pad, max_lines=2)
            for i, ln in enumerate(lines):
                dr.text((pad, y + i * 30 * v), ln, font=fnt, fill=_MUTED)
            y += 30 * v * len(lines)
        return img, int(y + int(39 * s))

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

    # 纸轮廓：上下撕齿 + 两层柔影，缩到手机宽度后仍看得出是「一张纸」
    img = img.crop((0, 0, paper_w, bottom))
    mask = Image.new("L", (paper_w, bottom), 256)
    _torn_edge(mask, paper_w, bottom, teeth, step)

    page_h = bottom + 2 * page_margin
    page = Image.new("RGB", (W, page_h), _PAGE)
    _grain(page, s)
    _shadow(page, mask, page_margin, page_margin + int(26 * s), 22 * s, 0.11, s)
    _shadow(page, mask, page_margin, page_margin + int(3 * s), 4 * s, 0.08, s)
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


def render_welcome(spec, out_path, width=1080):
    """欢迎竖幅（好友接入首图）：居中帽徽胶囊 + 大标题 + 编号分区 + 鼠尾草绿对话气泡。

    版式对齐 02-doc/02-design 参考图：暖纸底/撕齿/柔影与小票同源，正文居中排。
    spec 契约：badge / title / subtitle / sections[{head, quote, desc}] / footer，
    空字段就是不画那块。任何异常抛 ReceiptError，由调用方降级成纯文本欢迎语。
    """
    try:
        from PIL import Image, ImageDraw
    except Exception as e:
        raise ReceiptError("Pillow 不可用: %s" % e)

    rec = spec or {}
    badge = str(rec.get("badge") or "").strip()
    title = str(rec.get("title") or "").strip()
    subtitle = str(rec.get("subtitle") or "").strip()
    footer = str(rec.get("footer") or "").strip()
    sections = []
    for sec in (rec.get("sections") or []):
        if not isinstance(sec, dict):
            continue
        head = str(sec.get("head") or "").strip()
        quote = str(sec.get("quote") or "").strip()
        desc = str(sec.get("desc") or "").strip()
        if head or quote or desc:
            sections.append({"head": head, "quote": quote, "desc": desc})
    if not title and not sections:
        raise ReceiptError("欢迎小票没有任何内容")

    try:
        out_w = int(width)
    except Exception:
        out_w = DESIGN_W
    out_w = max(DESIGN_W, min(1600, out_w))
    z = out_w / float(DESIGN_W)
    s = 2.0 * z
    page_margin = int(38 * s)
    teeth = int(19 * s)
    step = int(26 * s)
    W = int(DESIGN_W * s)
    paper_w = W - 2 * page_margin
    pad = int(46 * s)
    H_MAX = int(3400 * s)
    right = paper_w - pad
    cx = paper_w // 2

    F = _load_fonts(paper_w)

    def draw(k):
        v = s * k
        img = Image.new("RGB", (paper_w, H_MAX), _BG)
        dr = ImageDraw.Draw(img)

        def centered(txt, fnt, y0, fill):
            w = dr.textlength(txt, font=fnt)
            dr.text((cx - w / 2, y0), txt, font=fnt, fill=fill)
            return w

        y = int(58 * s)
        if badge:
            f = F["bold"](20 * v)
            tw = dr.textlength(badge, font=f)
            bw, bh = tw + 46 * s, 42 * v
            dr.rounded_rectangle([cx - bw / 2, y, cx + bw / 2, y + bh],
                                 radius=int(21 * s), outline=_MUTED,
                                 width=max(1, int(1.6 * s)))
            dr.text((cx - tw / 2, y + (bh - 20 * v) / 2 - int(2 * s)), badge, font=f, fill=_INK)
            y += bh + int(36 * s)
        if title:
            tf = F["bold"](38 * v)
            for ln in _wrap(dr, title, tf, paper_w - 2 * pad, max_lines=2):
                centered(ln, tf, y, _INK)
                y += 56 * v
            y += int(8 * s)
        if subtitle:
            centered(subtitle, F["regular"](23 * v), y, _MUTED)
            y += 44 * v

        def rule(gap_a, gap_b):
            nonlocal y
            y += gap_a * v
            _dashed(dr, pad, right, y, int(9 * s), max(1, int(1.6 * s)), _DASH)
            y += gap_b * v

        rule(30, 34)

        num_f = F["bold"](30 * v)
        head_f = F["bold"](28 * v)
        quote_f = F["regular"](24 * v)
        desc_f = F["regular"](21 * v)
        for i, sec in enumerate(sections):
            if sec["head"]:
                nw = dr.textlength("%02d" % (i + 1), font=num_f)
                dr.text((pad, y), "%02d" % (i + 1), font=num_f, fill=_ACCENT)
                dr.text((pad + nw + int(18 * s), y + int(1 * s)), sec["head"], font=head_f, fill=_INK)
                y += 58 * v
            if sec["quote"]:
                qf = "“%s”" % sec["quote"] if not sec["quote"].startswith(("“", "\"")) else sec["quote"]
                lines = _wrap(dr, qf, quote_f, right - pad - int(84 * s), max_lines=3)
                bwid = max(dr.textlength(ln, font=quote_f) for ln in lines) + int(52 * s)
                bhgt = len(lines) * int(40 * v) + int(30 * s)
                top = y
                dr.rounded_rectangle([pad, top, pad + bwid, top + bhgt],
                                     radius=int(18 * s), fill=_ACC_BG)
                tx = pad + int(30 * s)
                dr.polygon([(tx, top + bhgt - int(2 * s)),
                            (tx + int(18 * s), top + bhgt - int(2 * s)),
                            (tx, top + bhgt + int(14 * s))], fill=_ACC_BG)
                for j, ln in enumerate(lines):
                    dr.text((pad + int(26 * s), top + int(15 * s) + j * int(40 * v)),
                            ln, font=quote_f, fill=_INK)
                y = top + bhgt + int(26 * s)
            if sec["desc"]:
                lines = _wrap(dr, sec["desc"], desc_f, right - pad, max_lines=2)
                for j, ln in enumerate(lines):
                    dr.text((pad, y + j * int(34 * v)), ln, font=desc_f, fill=_SOFT)
                y += len(lines) * int(34 * v)
            y += int(28 * s)

        rule(10, 34)
        if footer:
            f = F["regular"](23 * v)
            for ln in _wrap(dr, footer, f, paper_w - 2 * pad, max_lines=2):
                centered(ln, f, y, _INK)
                y += 40 * v
        return img, int(y + int(44 * s))

    img, y = draw(1.0)
    need = int(W * 1.30) - 2 * page_margin      # 参考图约 1.3 的竖幅比例
    if y < need:
        k = min(1.6, (need / float(y)) ** 0.5)
        if k > 1.03:
            img, y = draw(k)
    bottom = max(y + teeth, min(need, int(y * 1.15) + teeth))
    if bottom > H_MAX:
        raise ReceiptError("欢迎小票内容超出画布")
    bottom = int(bottom)

    img = img.crop((0, 0, paper_w, bottom))
    mask = Image.new("L", (paper_w, bottom), 256)
    _torn_edge(mask, paper_w, bottom, teeth, step)

    page_h = bottom + 2 * page_margin
    page = Image.new("RGB", (W, page_h), _PAGE)
    _grain(page, s)
    _shadow(page, mask, page_margin, page_margin + int(26 * s), 22 * s, 0.11, s)
    _shadow(page, mask, page_margin, page_margin + int(3 * s), 4 * s, 0.08, s)
    page.paste(img, (page_margin, page_margin), mask)

    out = str(out_path)
    try:
        page = page.resize((out_w, max(int(page_h * out_w / float(W)), 1)), Image.LANCZOS)
        page.save(out, "PNG", optimize=True)
    except Exception as e:
        raise ReceiptError("欢迎小票写入失败: %s" % e)
    if not os.path.exists(out) or os.path.getsize(out) < 100:
        raise ReceiptError("欢迎小票渲染为空")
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
        note = str(rec["note"])
        label = str(rec.get("note_label") or "").strip()
        # 图上的「为什么」由批注小标题承担，纯文本没有小标题，就把理由本体带出来
        if label and not note.startswith("为什么"):
            note = "为什么这么买：%s" % note
        out.append(note)
    if rec.get("footer"):
        out.append(rec["footer"])
    return "\n".join(out)
