# -*- coding: utf-8 -*-
"""买菜管家离线断言集：小票数据、渲染、降级、口语层，全程不发微信、不调真模型。

跑法（本目录）：python -X utf8 grocery_tests.py
真机验证在微信里发 /买菜，看是否「一张今日买菜单 + 一句口语」。
"""
import datetime
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import grocery_receipt as RC                       # noqa: E402
from grocery_core import GroceryCore               # noqa: E402
from grocery_core import prompts as P              # noqa: E402
import main                                        # noqa: E402

_OK = []
_FAIL = []


def check(label, cond, extra=""):
    (_OK if cond else _FAIL).append(label)
    if not cond:
        _FAIL[-1] += "  <- %s" % (extra,)


class Log:
    def info(self, *a, **k):
        pass

    warning = error = debug = critical = info


class FakeWx:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def SendMsg(self, msg="", who=""):
        if self.fail:
            raise RuntimeError("屏幕截图失败：screen grab failed")
        self.sent.append(("text", who, msg))
        return True


class FakeHost:
    def __init__(self, data_dir, settings, wx=None, send_file_fail=False):
        self.data_dir = Path(data_dir)
        (self.data_dir / "tmp").mkdir(parents=True, exist_ok=True)
        self._settings = settings
        self._caps = {"wx": wx}
        self.log = Log()
        self.send_file_fail = send_file_fail
        self.files = []

    def settings(self):
        return dict(self._settings)

    def save_settings(self, d):
        self._settings.update(d)

    def data_path(self, name):
        return self.data_dir / name

    def tmp_path(self, name):
        return self.data_dir / "tmp" / name

    def send_file(self, user, path):
        self.files.append((user, str(path), Path(str(path)).exists()))
        if self.send_file_fail:
            raise RuntimeError("发文件失败")
        return True

    def send_text(self, user, text):
        self.files.append(("text", user, text))

    def llm(self, messages):
        raise AssertionError("离线断言不该调模型")


PLAN_TEXT = """【家里缺的】
- 猪肉（你今天记的）
- 鸡蛋（你今天记的）
- 牛奶（你今天记的，说喝光了）
- 鸡翅（你今天记的，打算 12-18 买）

【今天建议加购】
铁棍山药、排骨（炖汤）、菠菜

【为什么这么买】
猪肉鸡蛋牛奶都见底了，明早顺手把鸡翅带上。山药排骨汤温和好消化，菠菜补点绿叶菜，这两天家里还没正经吃过青菜。"""

EMPTY_PLAN = """【家里缺的】
（这几天没记缺啥）

【今天建议加购】
番茄、虾仁、娃娃菜

【为什么这么买】
清单空着，但全家这两天没吃过海鲜和绿叶菜，虾仁娃娃菜补蛋白和纤维，番茄做汤开胃。"""

BLANK_PLAN = ("【家里缺的】\n（这几天没记缺啥）\n\n【今天建议加购】\n（这次没找到合适的搭配，先按上面缺的买）\n\n"
              "【为什么这么买】\n（理由我再想想，下次补给你）")

CFG_BASE = {"family_id": "test_home", "members": ["全家", "老大"], "ttl_days": 5,
            "event_ttl_days": 7, "plan": {"recommend_n": 3, "taboo_retry": True},
            "receipt": {"enabled": True, "width": 1080, "plan": True}}


def new_core(data_dir, llm=None):
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    return GroceryCore(Path(data_dir) / "g.db", llm=llm, settings=lambda: dict(CFG_BASE))


def seed_items(core):
    core.add_items("猪肉、鸡蛋、牛奶")
    core.add_items("鸡翅 明天")


class FixedLLM:
    def __init__(self, text):
        self.text = text
        self.calls = 0

    def __call__(self, messages):
        self.calls += 1
        return self.text


class TabooLLM:
    """第一版推荐排骨，被忌口校验拦下后第二版换成香菜——两轮都不该出现香菜。"""

    def __init__(self):
        self.calls = 0

    def __call__(self, messages):
        self.calls += 1
        return PLAN_TEXT if self.calls == 1 else PLAN_TEXT.replace("排骨", "香菜")


tmp = tempfile.mkdtemp(prefix="grocery_test_")
try:
    # ------------------------------------------------------------ 1. 三段解析
    secs = P.plan_sections(PLAN_TEXT)
    check("解析出三段标题",
          set(secs) == {"【家里缺的】", "【今天建议加购】", "【为什么这么买】"}, list(secs))
    check("缺的区 4 行", len(secs["【家里缺的】"]) == 4, secs["【家里缺的】"])
    check("理由收成一段", "山药排骨汤" in secs["【为什么这么买】"][0], secs.get("【为什么这么买】"))
    inline = P.plan_sections("【家里缺的】牛奶、鸡蛋\n【今天建议加购】冬瓜\n【为什么这么买】清淡")
    check("标题同行的正文也算内容", inline["【家里缺的】"] == ["牛奶、鸡蛋"], inline)
    check("加购名去掉括号注释", P._plan_names(["铁棍山药、排骨（炖汤）、菠菜"]) == ["铁棍山药", "排骨", "菠菜"],
          P._plan_names(["铁棍山药、排骨（炖汤）、菠菜"]))
    check("占位句不当食材", P._plan_names(["（这次没找到合适的搭配，先按上面缺的买）"]) == [])
    check("超长行不当食材", P._plan_names(["这是一句远远超过十二个字的说明文字不该进明细"]) == [])
    check("加购解析出品名+属性",
          P.plan_suggest(["- 铁棍山药（粉糯蒸着吃）、白萝卜（炖汤解腻）、基围虾"]) ==
          [{"name": "铁棍山药", "tag": "粉糯蒸着吃"}, {"name": "白萝卜", "tag": "炖汤解腻"},
           {"name": "基围虾", "tag": ""}], P.plan_suggest(["- 铁棍山药（粉糯蒸着吃）、白萝卜（炖汤解腻）、基围虾"]))
    check("模型漏写属性时不替它编", P.plan_suggest(["番茄"]) == [{"name": "番茄", "tag": ""}],
          P.plan_suggest(["番茄"]))
    check("同名只留第一次，别出现两种写法", len(P.plan_suggest(["排骨、排骨（炖汤）"])) == 1,
          P.plan_suggest(["排骨、排骨（炖汤）"]))

    # ------------------------------------------------------------ 2. 采购单数据
    core = new_core(Path(tmp) / "db", llm=FixedLLM(PLAN_TEXT))
    seed_items(core)
    rec = P.receipt_plan(core.context(), PLAN_TEXT)
    check("采购单有小票抬头", rec and rec["title"] == "今日买菜单" and rec["action"] == "已配好",
          rec and rec.get("title"))
    check("编号用 PL 前缀", rec["rid"].startswith("PL-"), rec["rid"])
    check("分两组明细", [g["label"] for g in rec["groups"]] == ["家里缺的（你记下的）", "今天顺手加购（为你配齐）"], rec["groups"])
    check("缺的组取库里的 4 样", len(rec["groups"][0]["items"]) == 4, rec["groups"][0]["items"])
    want = (core.clock() + datetime.timedelta(days=1)).strftime("%m-%d")
    dated = [i for i in rec["groups"][0]["items"] if i.get("date")]
    check("计划日跟着品名走", len(dated) == 1 and dated[0]["date"] == want, dated)
    check("加购组取自模型输出",
          [i["name"] for i in rec["groups"][1]["items"]] == ["铁棍山药", "排骨", "菠菜"], rec["groups"][1])
    check("理由进备注区", "山药排骨汤" in rec["note"], rec.get("note"))
    check("备注区给 5 行排版位", rec["note_lines"] == 5, rec.get("note_lines"))
    check("余量参数只在小票", "缺 4 样" in rec["footer"] and "建议加 3 样" in rec["footer"], rec["footer"])

    # ---------------------------------------------------- 2b. 手撕小票的 4 个视觉锚点
    sc = P.scene()
    check("顶部轻标签跟着星期走", rec["scene_tag"] == sc["tag"] and rec["est_minutes"] == sc["est_minutes"],
          (rec.get("scene_tag"), rec.get("est_minutes"), sc))
    check("标签是「季节+节奏」不是裸日期",
          rec["scene_tag"].endswith("版") and any(w in rec["scene_tag"] for w in ("快手", "放松", "慢炖")),
          rec["scene_tag"])
    check("周末改慢炖、工作日改快手",
          P.scene(datetime.datetime(2026, 12, 19))["est_minutes"] == 45
          and P.scene(datetime.datetime(2026, 12, 21))["est_minutes"] == 20)
    check("缺的用空心圈、加购用加号",
          [g.get("kind") for g in rec["groups"]] == ["need", "plus"], rec["groups"])
    check("加购带 4~6 字属性微标签",
          [i.get("tag") for i in rec["groups"][1]["items"]] == ["", "炖汤", ""], rec["groups"][1]["items"])
    check("理由区包灰底色块", rec["note_block"] is True, rec.get("note_block"))
    chip = {"title": "今日买菜单", "action": "已配好", "scene_tag": "冬日放松版", "est_minutes": 30,
            "groups": [{"label": "今天建议加购", "kind": "plus", "items": [
                {"name": "铁棍山药", "tag": "粉糯蒸着吃"},
                {"name": "基围虾", "tag": "白水灼五分钟"},
                {"name": "云南小土豆", "tag": "带皮烤最香"}]}]}
    chip_png = Path(RC.render(chip, Path(tmp) / "chip.png", width=1080))
    check("属性铺浅灰底后长标签不挤掉品名", chip_png.exists()
          and all(w in RC.plain_text(chip) for w in ("铁棍山药", "基围虾", "云南小土豆")), RC.plain_text(chip))
    today_core = new_core(Path(tmp) / "db_due")
    today_core.add_items("豆腐 今天")
    trec = P.receipt_plan(today_core.context(), PLAN_TEXT, today_core.clock())
    due = [i for g in trec["groups"] for i in g["items"] if i.get("urgent")]
    check("今天该买的标「今日必买」并走加急描边",
          len(due) == 1 and due[0]["name"].startswith("豆腐") and due[0]["tag"] == "今日必买", due)
    check("非加急项不落进橙红区",
          all(not i.get("urgent") for g in rec["groups"] for i in g["items"]), rec["groups"])
    check("暖纸皮肤的数据契约",
          rec.get("note_label") == "今日主理人批注" and rec.get("note_hint") == "一句话理由"
          and rec.get("pending") == 7 and not rec["note"].startswith("为什么"),
          (rec.get("note_label"), rec.get("pending"), rec["note"][:12]))

    empty_core = new_core(Path(tmp) / "db_empty")
    rec2 = P.receipt_plan(empty_core.context(), EMPTY_PLAN)
    check("空清单盲盒也出单", rec2 and [g["label"] for g in rec2["groups"]] == ["今天顺手加购（为你配齐）"],
          rec2 and rec2.get("groups"))
    check("空清单不谎报缺货", rec2["footer"].startswith("缺 0 样"), rec2["footer"])
    check("什么都拼不出就不出图", P.receipt_plan({"items": []}, BLANK_PLAN) is None)

    # ------------------------------------------------------------ 3. 渲染与降级
    from PIL import Image as _IM
    png = RC.render(rec, Path(tmp) / "plan.png", width=1080)
    check("采购单渲染成 PNG", Path(png).exists() and Path(png).stat().st_size > 2000,
          Path(png).stat().st_size if Path(png).exists() else "missing")
    with _IM.open(png) as im:
        pw, ph = im.size
    check("手机分辨率：宽按设置出图", pw == 1080, (pw, ph))
    check("提案小票是竖幅", ph / pw >= 4.0 / 3.0, "%.2f" % (ph / pw))
    check("带加急描边的票照常渲染", Path(RC.render(trec, Path(tmp) / "urgent.png", width=1080)).exists())
    with _IM.open(png) as im:
        rgb = im.convert("RGB")
        px = rgb.load()
        near = lambda a, b, t=6: all(abs(a[i] - b[i]) <= t for i in range(3))
        band = max(sum(1 for x in range(0, pw, 3) if px[x, y] == (248, 247, 243)) for y in range(ph))
    check("纸外是暖米色底", near(px[6, 6], (242, 241, 236)), px[6, 6])
    check("纸面本身是白的", near(px[pw // 2, 120], (255, 255, 255)), px[pw // 2, 120])
    check("批注区铺成暖灰卡片", band > 200, band)

    def _span(color, y, t=4):
        xs = [x for x in range(pw) if near(px[x, y], color, t)]
        return (xs[0], xs[-1]) if xs else (0, 0)
    cy = next(y for y in range(ph) if sum(1 for x in range(0, pw, 4)
                                         if near(px[x, y], (248, 247, 243))) > 150) + 30
    dy = next(y for y in range(ph) if sum(1 for x in range(0, pw, 4)
                                         if near(px[x, y], (214, 211, 203))) > 60)
    card_w = _span((248, 247, 243), cy)
    dash_w = _span((214, 211, 203), dy)
    check("批注卡片和虚线同宽（不再比内容栏鼓出来）",
          abs((card_w[1] - card_w[0]) - (dash_w[1] - dash_w[0])) <= 8, (card_w, dash_w))
    with _IM.open(Path(tmp) / "urgent.png") as im5:
        p5, w5, h5 = im5.convert("RGB").load(), im5.size[0], im5.size[1]
    check("今日必买走琥珀填充胶囊",
          sum(1 for y in range(0, h5, 3) for x in range(0, w5, 3)
              if near(p5[x, y], (254, 243, 199))) > 120)
    plain = RC.plain_text(rec)
    check("降级文字带顶部轻标签", rec["scene_tag"] in plain.split("\n")[0], plain.split("\n")[0])
    check("降级文字保留 ○ 与 + 的来源区分",
          any(l.startswith("○ ") for l in plain.split("\n")) and any(l.startswith("+ ") for l in plain.split("\n")),
          plain)
    check("降级文字带属性微标签", "排骨（炖汤）" in plain, plain)
    check("没区别的项右侧留白",
          sum(1 for i in rec["groups"][0]["items"] if not i["tag"]) == 3, rec["groups"][0]["items"])
    t0 = datetime.datetime(2026, 12, 18, 15, 52, 0)
    check("同秒两张不同的票不撞号", P.rid(t0, "PL", "猪肉、鸡蛋") != P.rid(t0, "PL", "牛奶、鸡翅"))
    check("同一份内容编号稳定", P.rid(t0, "PL", "a") == P.rid(t0, "PL", "a"))
    check("降级文字保留两组小标题",
          "家里缺的（你记下的）（4 样）" in plain and "今天顺手加购（为你配齐）（3 样）" in plain, plain)
    check("降级文字保留理由与汇总", "山药排骨汤" in plain and "缺 4 样" in plain, plain)
    check("汇总行短到一行放得下", len(rec["footer"]) <= 24, rec["footer"])
    for it in rec["groups"][0]["items"] + rec["groups"][1]["items"]:
        check("降级不漏明细：%s" % it["name"], it["name"] in plain, plain)
    old = P.receipt_add(core.add_items("香菜 2斤")["added"])
    check("不分组的老小票照常渲染", Path(RC.render(old, Path(tmp) / "old.png")).exists())
    with _IM.open(RC.render(old, Path(tmp) / "short.png", width=1080)) as im2:
        sw, sh = im2.size
    check("内容少的回执也偏竖（靠放大字号，不留大空白）", 1.2 <= sh / sw <= 1.45, "%.2f" % (sh / sw))
    check("短回执输出仍是手机宽度", sw == 1080, sw)

    # ------------------------------------------------------------ 4. 口语层
    bad = []
    for d in range(1, 32):
        say = P.confirm_plan(datetime.datetime(2026, 12, d, 12, 0))
        if ("/" in say or "天有效" in say or any(w in say for w in P._ROBOT_TONE)
                or "【" in say or not say.endswith("。")):
            bad.append((d, say))
    check("口语层整月无斜杠/天数/系统腔/标题", not bad, bad)
    check("口语层提到单子", "单子" in P.confirm_plan() or "单子上" in P.confirm_plan(), P.confirm_plan())

    # ------------------------------------------------------------ 5. 领域层一次调用出三层
    core2 = new_core(Path(tmp) / "db2", llm=FixedLLM(PLAN_TEXT))
    seed_items(core2)
    res = core2.plan_reply()
    check("plan_reply 交齐三层", set(res) == {"text", "say", "receipt"} and res["receipt"], sorted(res))
    check("出图时气泡不念三段", "【家里缺的】" not in res["say"], res["say"])
    check("一次提案只问一次模型", core2._llm.calls == 1, core2._llm.calls)

    # ------------------------------------------------ 5b. 近 5 天不重样（去重名单闭环）
    check("出方案后加购菜自动留痕",
          set(core2.store.recent_plan_items(core2.family_id)) == {"铁棍山药", "排骨", "菠菜"},
          core2.store.recent_plan_items(core2.family_id))
    check("同名只留最近一次，表不会长",
          core2.store.log_plan_items(["排骨"], core2.family_id) == 1
          and core2.store.recent_plan_items(core2.family_id).count("排骨") == 1,
          core2.store.recent_plan_items(core2.family_id))
    with core2.store._lock, core2.store._connect() as con:
        con.execute("UPDATE grocery_plan_log SET created_ts=? WHERE item_name='菠菜'",
                    (core2.store._now() - 9 * 86400,))
    check("超过 5 天的推荐不再算重复", "菠菜" not in core2.store.recent_plan_items(core2.family_id),
          core2.store.recent_plan_items(core2.family_id))
    check("上下文层带回去重名单",
          set(core2.context()["recent_5d"]) == {"铁棍山药", "排骨"}, core2.context()["recent_5d"])
    sysq = P.plan_system(core2.context(), recommend_n=3)
    check("提案 prompt 写进今天调性", "今天这张单的调性" in sysq and P.scene()["tag"] in sysq, sysq[:200])
    check("提案 prompt 硬禁重复推荐", "近 5 天已经推荐过" in sysq and "铁棍山药" in sysq)
    check("提案 prompt 禁营养学废话", "严禁营养学正确废话" in sysq and "营养均衡" in sysq)
    check("提案 prompt 要求属性微标签", "4~6 个字的属性" in sysq)

    junk = new_core(Path(tmp) / "db3", llm=FixedLLM("今天随便吃点就行"))
    seed_items(junk)
    rj = junk.plan_reply()
    check("解析不出明细就不出图", rj["receipt"] is None, rj["receipt"])
    check("退回文字时气泡=全文，不丢内容", rj["say"] == rj["text"] and "【家里缺的】" in rj["text"],
          rj["say"][:40])

    tk = new_core(Path(tmp) / "db4", llm=TabooLLM())
    seed_items(tk)
    tk.set_taboos("全家", ["香菜"])
    tkres = tk.plan_reply()
    trec = tkres["receipt"]
    flat = [i["name"] for g in trec["groups"] for i in g["items"]] + [trec.get("note", ""), trec.get("footer", "")]
    check("忌口词不进小票", all("香菜" not in x for x in flat), flat)
    check("忌口词不进气泡", "香菜" not in tkres["say"], tkres["say"])

    # ------------------------------------------------------------ 6. 适配层
    # 用「内容稳定」的 core：tk 的假模型每次返回不同文案，第二次就撞忌口、单子拼不出来，
    # 适配层测的就不是同一条路径了。
    stable = new_core(Path(tmp) / "db5", llm=FixedLLM(PLAN_TEXT))
    seed_items(stable)
    wx = FakeWx()
    host = FakeHost(Path(tmp) / "h1", dict(CFG_BASE), wx=wx)
    main._host, main._core = host, stable
    ctxm = {"username": "小可", "sender": "小可"}
    out = main._plan_reply(ctxm, stable.plan_reply())
    check("提案只发一张图", len(host.files) == 1, host.files)
    check("图后跟一句口语", len(wx.sent) == 1 and "【" not in wx.sent[0][2], wx.sent)
    check("已自行发送则返回空串", out == "", out)
    left = list((Path(tmp) / "h1" / "tmp").glob("receipt_*.png"))
    check("发完即删临时图", not left and all(Path(p).exists() is False for _, p, _ in host.files), left)

    wx2 = FakeWx()
    cfg2 = dict(CFG_BASE)
    cfg2["receipt"] = {"enabled": True, "width": 1080, "plan": False}
    host2 = FakeHost(Path(tmp) / "h2", cfg2, wx=wx2)
    main._host, main._core = host2, stable
    main._plan_reply(ctxm, stable.plan_reply())
    check("关掉提案出图 → 不发图", host2.files == [], host2.files)
    check("关掉提案出图 → 退回三段文字",
          any("【为什么这么买】" in m for _, _, m in wx2.sent), wx2.sent)

    wx3 = FakeWx()
    host3 = FakeHost(Path(tmp) / "h3", dict(CFG_BASE), wx=wx3, send_file_fail=True)
    main._host, main._core = host3, stable
    main._plan_reply(ctxm, stable.plan_reply())
    sent3 = " ".join(m for _, _, m in wx3.sent)
    check("发图失败降级：明细不丢", "铁棍山药" in sent3 and "鸡翅" in sent3, sent3)
    check("发图失败降级：理由不丢", "山药排骨汤" in sent3, sent3)
    check("发图失败降级：仍带一句口语", "单子" in sent3, sent3)

    wx4 = FakeWx(fail=True)
    host4 = FakeHost(Path(tmp) / "h4", dict(CFG_BASE), wx=wx4)
    main._host, main._core = host4, stable
    main._plan_reply(ctxm, stable.plan_reply())
    check("连文字直发都挂了也不空手", any(f[0] == "text" and "【" not in f[2] for f in host4.files),
          (wx4.sent, host4.files))

    main._host = main._core = None
    # ------------------------------------------------------------ 7. 设置种子
    cfg5 = {"family_id": "test_home", "receipt": {"enabled": True, "width": 720}}
    host5 = FakeHost(Path(tmp) / "h5", cfg5)
    main._host = host5
    main._seed_settings()
    check("老 settings 补上新键 receipt.plan",
          host5.settings()["receipt"].get("plan") is True, host5.settings()["receipt"])
    check("补键不覆盖用户已改的值", host5.settings()["receipt"]["width"] == 720, host5.settings())
    main._host = None
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("PASS %d / FAIL %d" % (len(_OK) - len(_FAIL), len(_FAIL)))
for f in _FAIL:
    print("  FAIL:", f)
sys.exit(1 if _FAIL else 0)
