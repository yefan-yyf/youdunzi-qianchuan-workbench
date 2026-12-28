#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v3.8.4 用户实测反馈的静态/几何回归护栏（qc_board/web/index.html）。

覆盖本轮四类反馈：
1. 直播大屏「售卖商品 / 分时」两表：表头与数字列统一右对齐（带 good-txt / risk-txt /
   muted class 的 ROI 列也不跑偏），只有商品 / 状态 / 时间列左对齐；有 Chrome 时用
   headless 真字体度量做列几何回归（表头文本边 vs 数据文本边）。
2. 计划抽屉：浅色页面上的深色撞色抽屉（墨蓝底 + 亮色文字 + 荧光黄绿选中态），
   覆盖抽屉内文字 / 标签 / 输入框 / 按钮 / 选中态 / hover / focus / disabled /
   素材行 / 删除按钮 / 区间下拉 / 趋势画布配色；并校验深色气泡与触屏 tap 浮窗。
3. 悬浮提示：主概览图 renderOverview() 必须 drawCombo(...dark/tip) 后 bindChart(cv)；
   全部指标都在 tip 里；触屏点开标题的 .tip-open 不被 @media(hover:none) 压掉；
   #tip 的 z-index 高于抽屉。
4. 桌面头部：>=1280 固定头部的 meta 限宽 230、#upd 单行、1280–1439 右内边距收紧、
   指针事件只给可交互区；窄屏 ovbody 轨道允许收缩。

只读 index.html、零网络、零真实配置、不启动 board.py；node / Chrome 缺失时相应
用例自动 skip（结构断言仍会跑）。真实整页截图与 CDP 交互由外部探针完成，不在本文件。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "web" / "index.html"

PROD_HEADERS = ["商品", "状态", "价格", "GPM", "点击-成交率", "讲解", "库存", "消耗", "成交", "成单", "ROI"]
HOUR_HEADERS = ["时间", "消耗", "成交", "ROI"]
PROD_ALIGN = ["left", "left"] + ["right"] * 9
HOUR_ALIGN = ["left", "right", "right", "right"]


def _balanced(src: str, marker: str) -> str:
    """从 marker 开始，返回后面第一对 {} 之间的内容（支持嵌套花括号）。"""
    i = src.index(marker)
    j = src.index("{", i)
    depth = 0
    for k in range(j, len(src)):
        if src[k] == "{":
            depth += 1
        elif src[k] == "}":
            depth -= 1
            if depth == 0:
                return src[j + 1:k]
    raise AssertionError("unbalanced CSS block for " + marker)


def _lum(h: str) -> float:
    h = h.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))

    def f(v: float) -> float:
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def _contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _node_cmd():
    """返回 (argv, env) 或 (None, None)：PATH node 优先，其次 DSH 自带 Node。"""
    exe = os.environ.get("NODE_BIN") or shutil.which("node")
    if exe and Path(exe).exists():
        return [exe], os.environ.copy()
    dsh = os.environ.get("DSH_NODE_EXECUTABLE") or "/Applications/DeepSeek Harness.app/Contents/MacOS/DeepSeek Harness"
    if Path(dsh).exists():
        env = os.environ.copy()
        env["ELECTRON_RUN_AS_NODE"] = "1"
        return [dsh], env
    return None, None


def _chrome_bin():
    cands = [
        os.environ.get("CHROME_BIN"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
    ]
    for c in cands:
        if c and Path(c).exists():
            return c
    return None


GEOM_JS = r"""
<script>
(function(){
  var out = [];
  document.querySelectorAll('.sc-tbl').forEach(function(t){
    var ths = Array.prototype.slice.call(t.querySelectorAll('thead th'));
    var rows = Array.prototype.slice.call(t.querySelectorAll('tbody tr'));
    var rg = document.createRange();
    function rect(e){ rg.selectNodeContents(e); return rg.getBoundingClientRect(); }
    var cols = ths.map(function(th, i){
      var tr = rect(th);
      var cells = rows.map(function(r){
        var c = r.children[i]; var cr = rect(c);
        return {a:getComputedStyle(c).textAlign, left:cr.left, right:cr.right, cls:String(c.className||'')};
      });
      return {i:i, n:th.innerText, a:getComputedStyle(th).textAlign, left:tr.left, right:tr.right, cells:cells};
    });
    out.push({cls:t.className, cols:cols});
  });
  var pre = document.getElementById('geom');
  pre.textContent = JSON.stringify({vw: window.innerWidth, tables: out});
})();
</script>
"""


def _fixture_html(style: str) -> str:
    prod = (
        '<div class="sc-scroll" style="max-width:1000px;margin:16px auto">'
        '<table class="sc-tbl prod"><thead><tr>'
        + "".join("<th>%s</th>" % h for h in PROD_HEADERS)
        + "</tr></thead><tbody>"
        '<tr><td class="nm"><div class="prod"><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt=""><span>合成商品甲</span></div></td>'
        '<td><span class="pill ok">讲解中</span></td><td>99.00</td><td>123.45</td><td>12.34%</td>'
        '<td>3 次</td><td>99</td><td>1,234</td><td>5,678</td><td>12</td><td class="good-txt">2.50</td></tr>'
        '<tr><td class="nm"><div class="prod"><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt=""><span>合成商品乙的较长标题</span></div></td>'
        '<td><span class="pill vio">已讲解</span></td><td>—</td><td>—</td><td>—</td>'
        '<td>—</td><td>—</td><td>0</td><td>0</td><td>0</td><td class="muted">—</td></tr>'
        '<tr><td class="nm"><div class="prod"><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" alt=""><span>合成商品丙</span></div></td>'
        '<td><span class="pill none">未讲解</span></td><td>0.10</td><td>0</td><td>0.00%</td>'
        '<td>0 次</td><td>5</td><td>12</td><td>0</td><td>0</td><td class="risk-txt">0.50</td></tr>'
        "</tbody></table></div>"
    )
    hour = (
        '<div class="sc-scroll" style="max-width:760px;margin:16px auto">'
        '<table class="sc-tbl hour"><thead><tr>'
        + "".join("<th>%s</th>" % h for h in HOUR_HEADERS)
        + "</tr></thead><tbody>"
        '<tr><td>09:00</td><td>1,234</td><td>5,678</td><td class="good-txt">2.50</td></tr>'
        '<tr><td>10:00</td><td>0</td><td>0</td><td class="muted">—</td></tr>'
        '<tr><td>11:00</td><td>500</td><td>1,200</td><td class="risk-txt">0.50</td></tr>'
        '<tr><td>12:00</td><td>88</td><td>120</td><td class="good-txt">1.36</td></tr>'
        "</tbody></table></div>"
    )
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>'
        + style
        + "</style></head><body>"
        + prod
        + hour
        + '<pre id="geom"></pre>'
        + GEOM_JS
        + "</body></html>"
    )


class LiveScreenColumnAlignmentTests(unittest.TestCase):
    """直播大屏两表：表头 + 数值列统一右对齐，文字列左对齐。"""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        cls.css = re.search(r"<style>(.*?)</style>", cls.html, re.S).group(1)

    def test_th_default_is_right_not_the_old_left_override(self):
        body = _balanced(self.html, ".sc-tbl th{")
        self.assertIn("text-align:right", body, "表头默认必须右对齐，与数值 td 同向")
        self.assertNotIn("text-align:left", body, "旧 th{text-align:left} 覆盖会重新造成表头数字错位")

    def test_td_default_right_and_only_text_columns_left(self):
        body = _balanced(self.html, ".sc-tbl td{")
        self.assertIn("text-align:right", body)
        self.assertIn(".sc-tbl th:first-child,.sc-tbl td:first-child{text-align:left}", self.html)
        self.assertIn(".sc-tbl.prod th:nth-child(2),.sc-tbl.prod td:nth-child(2){text-align:left}", self.html)
        nm = _balanced(self.html, ".sc-tbl td.nm{")
        self.assertIn("text-align:left", nm)

    def test_no_good_risk_muted_class_turns_numeric_column_left(self):
        # 带 class 的 ROI 单元格不能被某个 .good-txt/.risk-txt/.muted 规则拽成左对齐
        bad = re.findall(
            r"[^{}]*\.(?:good-txt|risk-txt|muted)[^{}]*\{[^{}]*text-align\s*:\s*left[^{}]*\}",
            self.css,
        )
        self.assertEqual(bad, [], "ROI 数值列 class 不应改变 text-align")
        for cls in ("good-txt", "risk-txt", "muted"):
            self.assertIn('class="${roi>=1.5?\'good-txt\':(roi>0?\'risk-txt\':\'muted\')}"', self.html)

    def test_header_contract_matches_actual_templates(self):
        prod = re.search(r'<table class="sc-tbl prod">.*?<thead><tr>(.*?)</tr></thead>', self.html, re.S)
        hour = re.search(r'<table class="sc-tbl hour">.*?<thead><tr>(.*?)</tr></thead>', self.html, re.S)
        self.assertIsNotNone(prod, "直播大屏售卖商品表头模板缺失")
        self.assertIsNotNone(hour, "直播大屏分时表头模板缺失")
        self.assertEqual(re.findall(r"<th>(.*?)</th>", prod.group(1)), PROD_HEADERS)
        self.assertEqual(re.findall(r"<th>(.*?)</th>", hour.group(1)), HOUR_HEADERS)
        # 分时表第一列是时间，其余数值 → 左 1 右 3；商品表前两列是商品/状态 → 左 2 右 9
        self.assertEqual(PROD_ALIGN, ["left", "left"] + ["right"] * 9)
        self.assertEqual(HOUR_ALIGN, ["left", "right", "right", "right"])

    def test_table_geometry_in_headless_chrome(self):
        chrome = _chrome_bin()
        if not chrome:
            self.skipTest("本机无 Chrome，跳过真字体/列几何回归（结构断言已跑）")
        html = _fixture_html(self.css)
        contract = {"sc-tbl prod": PROD_ALIGN, "sc-tbl hour": HOUR_ALIGN}
        for vw, vh in ((1440, 900), (390, 844)):
            with self.subTest(viewport="%dx%d" % (vw, vh)):
                with tempfile.TemporaryDirectory(prefix="r6_ui_geom_") as td:
                    fp = Path(td) / "fixture.html"
                    fp.write_text(html, encoding="utf-8")
                    argv = [
                        chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
                        "--hide-scrollbars", "--no-first-run", "--no-default-browser-check",
                        "--disable-background-networking", "--user-data-dir=" + td,
                        "--window-size=%d,%d" % (vw, vh), "--virtual-time-budget=2000",
                        "--dump-dom", "file://" + str(fp),
                    ]
                    r = subprocess.run(argv, capture_output=True, text=True, timeout=90)
                    self.assertEqual(r.returncode, 0, "Chrome 几何探针失败: " + r.stderr[-600:])
                    m = re.search(r'<pre id="geom">(.*?)</pre>', r.stdout, re.S)
                    self.assertIsNotNone(m, "页面没有产出几何结果 pre#geom")
                    data = json.loads(m.group(1))
                    by_cls = {t["cls"]: t for t in data["tables"]}
                    self.assertEqual(set(by_cls), set(contract), "渲染表数量/class 不符合契约")
                    for cls, want in contract.items():
                        cols = by_cls[cls]["cols"]
                        self.assertEqual(len(cols), len(want), cls + " 列数")
                        for col, exp in zip(cols, want):
                            self.assertEqual(col["a"], exp, "%s 表头 %s 的 text-align" % (cls, col["n"]))
                            self.assertGreater(len(col["cells"]), 0, cls + " 没有数据行")
                            for c in col["cells"]:
                                self.assertEqual(c["a"], exp, "%s 列 %s 单元 class=%r 对齐" % (cls, col["n"], c["cls"]))
                                if exp == "left":
                                    self.assertLessEqual(
                                        abs(c["left"] - col["left"]), 1.6,
                                        "%s 左侧文字列 %s 文本左缘与表头不齐: %r" % (cls, col["n"], c),
                                    )
                                else:
                                    self.assertLessEqual(
                                        abs(c["right"] - col["right"]), 1.6,
                                        "%s 数值列 %s 文本右缘与表头不齐: %r" % (cls, col["n"], c),
                                    )


class DrawerDarkThemeTests(unittest.TestCase):
    """浅色页面 + 深色抽屉；色值对比度与抽屉内各组件覆盖。"""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        start = cls.html.index("v3.8.3 右侧计划抽屉")
        cls.theme = cls.html[start:cls.html.index("</style>", start)]

    def test_drawer_redefines_theme_tokens_dark(self):
        body = _balanced(self.theme, "#drawer{")
        for token in ("--card:#141f30", "--card2:#1c2b40", "--t1:#f2f6fc", "--t2:#c9d5e4",
                      "--t3:#a6b5c9", "--t4:#8b9cb2"):
            self.assertIn(token, body, "深色抽屉主题变量缺失: " + token)
        self.assertIn("background:var(--card)", body)
        self.assertIn("color:var(--t2)", body)
        self.assertIn("color-scheme:dark", body)
        self.assertIn("--lime:#d7f24a", self.html, "荧光黄绿强调色（全局 token）缺失")
        # 浅色页面自身主题不被抽屉染色（仅 #drawer 内重定义）
        self.assertIn("--card:#ffffff", self.html)

    def test_drawer_header_is_not_white(self):
        body = _balanced(self.theme, "#drawer #drw-hd{")
        self.assertIn("linear-gradient(180deg,#1b2a3f 0%,#141f30 100%)", body)
        self.assertNotIn("#fff", body.lower())
        self.assertIn("#drawer #drw-nm{color:var(--t1)}", self.theme)
        self.assertIn("#drawer #drw-sub{color:var(--t3)}", self.theme)

    def test_palette_pairs_meet_wcag_aa(self):
        pairs = {
            "t1 / card": ("#f2f6fc", "#141f30", 7.0),
            "t2 / card": ("#c9d5e4", "#141f30", 7.0),
            "t3 / card": ("#a6b5c9", "#141f30", 4.5),
            "t4 / card": ("#8b9cb2", "#141f30", 4.5),
            "t4 / card2": ("#8b9cb2", "#1c2b40", 4.5),
            "lime / ink": ("#d7f24a", "#16202f", 7.0),
            "green tag": ("#63e0a4", "#141f30", 4.5),
            "red tag": ("#ff8a80", "#141f30", 4.5),
            "orange tag": ("#ffbe73", "#141f30", 4.5),
            "blue": ("#77baff", "#141f30", 4.5),
            "deep bubble": ("#e8eef6", "#0e1624", 7.0),
        }
        for name, (fg, bg, floor) in pairs.items():
            with self.subTest(pair=name):
                self.assertGreaterEqual(round(_contrast(fg, bg), 2), floor)

    def test_component_overrides_are_present(self):
        need = [
            "#drawer .mat-r2-b .m2-v", "#drawer .mat-ops .ops-lab", "#drawer .matbtn",
            "#drawer .matin", "#drawer .matin::placeholder", "#drawer .matin:focus",
            "#drawer .matbtn:hover", "#drawer .matbtn:active", "#drawer .matbtn:disabled",
            "#drawer .matbtn.go:disabled", "#drawer .tag.ok", "#drawer .tag.bad",
            "#drawer .tag.idle", "#drawer .tag.risk", "#drawer .matdel",
            "#drawer .matdel:hover", "#drawer .mat-src-b.on", "#drawer .mat-src-b:hover",
            "#drawer .mat-lib-it:hover", "#drawer .mat-vid-it:hover", "#drawer .rp-btn",
            "#drawer .rp-btn:hover", "#drawer .rp-menu", "#drawer .rp-menu button.on",
            "#drawer .trd-rng .seg button.on", "#drawer .mat-sort .ms-seg button.on",
            "#drawer .trd-sec", "#drawer .empty", "#drawer .ct-tbl tr.ct-today td",
            "#drawer th", "#drawer td", "#drawer .mat-play", "#drawer .mat-play.playable:hover",
            "#drawer #drw-x:hover", "#drawer button:focus-visible", "#drawer .mat-r2:hover",
        ]
        for sel in need:
            self.assertIn(sel, self.theme, "深色抽屉缺少组件覆盖: " + sel)

    def test_disabled_controls_keep_readable_text(self):
        body = _balanced(self.theme, "#drawer .matbtn:disabled{")
        self.assertIn("opacity:.45", body)
        go = _balanced(self.theme, "#drawer .matbtn.go:disabled{")
        self.assertIn("color:var(--t2)", go)
        self.assertIn("background:rgba(215,242,74,.16)", go)

    def test_tooltip_bubbles_dark_with_light_text(self):
        body = _balanced(self.theme, ".mat-title[data-tip]:hover::after,.mat-title[data-tip].tip-open::after{")
        self.assertIn("background:#0e1624", body)
        self.assertIn("color:#e8eef6", body)
        self.assertIn("border-color:#33475f", body)

    def test_touch_tap_tip_open_survives_hover_none(self):
        # 原 @media(hover:none) 的 :hover::after{display:none} 会把已点开的 .tip-open 一起压掉；
        # 现在触屏上点一下必须真正显示浮窗，且第二次点击（移除 tip-open）后仍恢复隐藏。
        # 触屏规则放在「v3.8 桌宠让位」块之前：级联上仍晚于原始 @media(hover:none)，
        # 又不会污染既有 test_pet_yields_while_drawer_open_and_returns_on_close 的区域切片。
        self.assertIn("@media (hover:none)", self.html)
        self.assertIn(".mat-title[data-tip]:hover:not(.tip-open)::after{display:none}", self.html)
        self.assertIn(".mat-title[data-tip].tip-open::after{display:block}", self.html)
        self.assertLess(
            self.html.index(".mat-title[data-tip].tip-open::after"),
            self.html.index("v3.8 桌宠让位"),
            "触屏 .tip-open 规则必须位于桌宠让位块之前（见既有 pet 测试的区域断言）",
        )
        self.assertIn(".mat-title.tip-open", self.html)
        self.assertIn("t.classList.toggle('tip-open')", self.html)

    def test_tip_layers_above_drawer_and_is_readable(self):
        drawer = _balanced(self.html, "#drawer{")
        self.assertIn("z-index:800", drawer)
        # 全局 .tip 的浅色皮肤在 v3.8 主题段（深色抽屉追加段之前）：取最后一次定义
        tip = _balanced(self.html[self.html.rindex(".tip{"):], ".tip{")
        self.assertIn("z-index:860", tip)
        self.assertIn("background:rgba(255,255,255,.98)", tip)
        self.assertIn(".tip b{color:#16202f}", self.html)
        self.assertGreaterEqual(round(_contrast("#16202f", "#ffffff"), 2), 16.0)  # 浅色主题 .tip 的深字/白底
        self.assertGreaterEqual(int(re.search(r"z-index:(\d+)", tip).group(1)), 801)


class HeaderOverflowRegressionTests(unittest.TestCase):
    """>=1280 固定头部不得裁掉/挤换行 #upd；窄屏网格轨道可收缩。"""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        cls.mq = _balanced(cls.html, "@media (min-width:1280px){")

    def test_meta_capped_and_upd_single_line(self):
        meta = _balanced(self.mq, ".meta{")
        self.assertIn("max-width:230px", meta)
        self.assertIn("flex-wrap:wrap", meta)
        upd = _balanced(self.mq, "#upd{")
        self.assertIn("white-space:nowrap", upd)
        self.assertIn("overflow:hidden", upd)
        self.assertIn("text-overflow:ellipsis", upd)
        self.assertIn("min-width:0", upd)
        self.assertIn("flex:0 0 100%", upd)

    def test_header_pointer_events_and_1280_padding(self):
        self.assertIn("pointer-events:none", self.mq)
        self.assertIn(".meta{pointer-events:auto", self.mq)
        narrow = _balanced(self.html, "@media (min-width:1280px) and (max-width:1439px){")
        self.assertIn(".hd{padding-right:12px}", narrow)

    def test_narrow_ovbody_tracks_can_shrink(self):
        self.assertIn(".ovbody{min-width:0}", self.html)
        self.assertIn(".ovbody>*{min-width:0}", self.html)
        self.assertIn("@media (max-width:900px){.ovbody{grid-template-columns:minmax(0,1fr)}}", self.html)
        self.assertIn(".ovmetrics{grid-template-columns:repeat(2,minmax(0,1fr))}", self.html)

    def test_mobile_upd_ellipsis_rule_still_present(self):
        # 窄屏 header 的旧行为不能被 >=1280 覆盖影响：<=900 依然整行并可省略
        sec = self.html[self.html.index("@media (max-width:900px)"):]
        self.assertIn("#upd{flex:1 1 100%;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis", sec)


class OverviewTooltipRegressionTests(unittest.TestCase):
    """主概览图：深色配色 + 全指标 hover tip + 幂等 bindChart。"""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        start = cls.html.index("function renderOverview(")
        cls.ov = cls.html[start:cls.html.index("function ", start + 30)]

    def test_render_overview_draws_dark_and_binds_chart(self):
        self.assertIn("drawCombo(cv, O.labels, ser.bars, ser.rois || []", self.ov)
        self.assertIn("noRoi: !!ser.noRoi, top: 16, dark: true", self.ov)
        self.assertRegex(self.ov, r"drawCombo\(cv[\s\S]*?bindChart\(cv\)")

    def test_overview_tip_contains_all_metrics(self):
        for word in ("消耗", "净成交金额", "净成交 ROI", "净成交订单数", "净成交金额结算率"):
            self.assertIn(word, self.ov, "主图 tip 缺指标: " + word)
        self.assertIn("tip: i =>", self.ov)
        self.assertIn("const k = scope === 'all' ? '' : scope + '_';", self.ov,
                      "tip 必须按当前 OV_SCOPE 取数，不能写死全账户")

    def test_bind_chart_idempotent_guard(self):
        body = _balanced(self.html, "function bindChart(cv){")
        self.assertIn("if(cv.__bound) return;", body)
        self.assertIn("cv.__bound = true;", body)
        self.assertIn("pointermove", body)
        self.assertIn("pointerleave", body)

    def test_drawcombo_has_dark_palette(self):
        body = _balanced(self.html, "function drawCombo(cv, labels, bars, rois, opt){")
        self.assertIn("const K = opt.dark ?", body)
        self.assertIn("card:'#172233'", body)
        self.assertIn("txt:'#e6edf7'", body)

    def test_drawer_trend_hover_and_overview_hover_are_bound(self):
        # 趋势图（抽屉）与主图都必须真实调用 bindChart；不允许只 drawCombo 不绑事件
        self.assertGreaterEqual(self.html.count("bindChart("), 4)
        self.assertIn("bindChart(cv);", self.ov)


class JsSyntaxRegressionTests(unittest.TestCase):
    """页面内联 JS 语法护栏（优先用 DSH 自带 Node，不必 PATH 有 node）。"""

    def test_all_inline_scripts_parse(self):
        html = INDEX.read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
        self.assertGreaterEqual(len(scripts), 3)
        argv, env = _node_cmd()
        if not argv:
            self.skipTest("未找到 node / DSH 内置 Node，跳过 JS 语法检查")
        for idx, js in enumerate(scripts):
            if not js.strip():
                continue
            with self.subTest(script=idx):
                with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
                    f.write(js)
                    tmp = f.name
                try:
                    r = subprocess.run(argv + ["--check", tmp], capture_output=True, text=True, timeout=90, env=env)
                    self.assertEqual(r.returncode, 0, "内联脚本 #%d 语法错误：\n%s" % (idx, r.stderr[-1200:]))
                finally:
                    os.unlink(tmp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
