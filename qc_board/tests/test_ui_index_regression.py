#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""UI 回归护栏：qc_board/web/index.html 的 v3.8 浅色主题 + 计划抽屉分时柱值直标。

只做静态 / 结构断言（可选 node 行为冒烟），零网络、零真实配置、不启动 board.py：
1. 原 DOM 元素 / ID / 业务函数一个不少（对比改造前 HEAD 2cbb0ee 的清单与标签计数）；
2. 品牌 logo、名称与 pet.js 原样未动（SHA-256 与改造前一致）；
3. 主题是追加式 CSS 覆盖：原暗色底规则仍在，文末新增浅蓝灰底 / 深色区块 /
   荧光黄绿强调 / 青色蓝色图表 token 与选择器；Canvas 旧暗色不出现在 drawCombo；
4. 计划抽屉「今日分时」柱值直标：paintHourly 用 showVal:'auto'，drawCombo 只给
   有数（>0）的柱标金额，0 / 空槽不标（不谎报）；金额与 tooltip 的 money() 同口径
   显示完整数字（>=10万也不压成无标记的「万」），窄图 / 多柱竖排 + 缩字号防压字，
   x 轴刻度抽稀；hover / 点按的 tip 仍输出 消耗 / 净成交 / 净ROI / 净单 全部指标；
   产品页原有 showVal 逻辑不动；24 格 / 空槽逻辑不动；
5. 桌面顶栏账户胶囊下拉（首次点只展开）与窄屏原行为都在。

真实浏览器截图验证不在此文件（无浏览器环境时 pytest 也能跑；node 不在时行为冒烟自动 skip）。
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
INDEX = WEB / "index.html"

# 改造前 HEAD（2cbb0ee）的静态/模板 id 清单：一个都不能少。
BASELINE_IDS = {
    "acctCard", "cardDay", "cardHour", "cmt-at",
    "cmt-list", "ct-dmat", "ct-e-budget", "ct-e-dur",
    "ct-e-enable", "ct-e-end", "ct-e-name", "ct-e-pause",
    "ct-e-roi", "ct-e-save", "ct-e-st", "ct-eg",
    "ct-title", "ct-x", "ctbody", "ctbox",
    "cthead", "ctl-ack", "ctl-aud", "ctl-aud-age",
    "ctl-aud-btn", "ctl-aud-city", "ctl-aud-cityrow", "ctl-aud-dist",
    "ctl-aud-excl", "ctl-aud-fanacc", "ctl-aud-fanb", "ctl-aud-fancat",
    "ctl-aud-fandays", "ctl-aud-gender", "ctl-aud-loc", "ctl-aud-sum",
    "ctl-bid", "ctl-bid-wrap", "ctl-bmode", "ctl-bmode-hint",
    "ctl-budget", "ctl-budget-lab", "ctl-cnt", "ctl-dur",
    "ctl-dur-hint", "ctl-dur-lab", "ctl-dur-m", "ctl-dur-p",
    "ctl-dur-wrap", "ctl-extra", "ctl-go", "ctl-goal",
    "ctl-goal-wrap", "ctl-mats", "ctl-mtab", "ctl-name",
    "ctl-name-row", "ctl-name-rst", "ctl-opt", "ctl-opt-hint",
    "ctl-opt-wrap", "ctl-plan", "ctl-pv-img", "ctl-roi",
    "ctl-roi-wrap", "ctl-sbt", "ctl-st", "ctl-sum",
    "ctl-title", "ctl-x", "ctlbody", "ctlbox",
    "ctlhead", "ctlwrap", "ctwrap", "custbar",
    "cv-day", "cv-hour", "cv-ov", "d-apply",
    "d-close", "d-from", "d-to", "drawer",
    "drw-bd", "drw-hd", "drw-nm", "drw-sub",
    "drw-ttl", "drw-x", "errbar", "ex-accs",
    "ex-allrange", "ex-close", "ex-from", "ex-go",
    "ex-incr", "ex-tip", "ex-to", "exp-panel",
    "expinfo", "export-btn", "h-curve", "h-curve-sub",
    "h-day", "h-live", "h-live-trend", "h-plan",
    "h-prod", "h-rooms", "hdr-ops", "hour-list",
    "k-cost", "k-cost-sub", "k-flag", "k-gap",
    "k-gap-sub", "k-gmv", "k-gmv-sub", "k-netgmv",
    "k-netorders", "k-netroi", "k-netroi-sub", "k-payorders",
    "k-plan", "k-plan-sub", "k-roi", "k-roi-sub",
    "legend1", "live-list", "live-subseg", "liveCard",
    "liveTrendCard", "lv-hint", "lv-plans", "lv-rooms",
    "mat-${esc(p.id)}", "matadd-${esc(String(ad || ''))}", "matadd-go-${ad}", "matadd-in-${ad}",
    "matadd-st-${ad}", "mataw-${ad}", "mataw-go-${ad}", "mataw-hd-${ad}",
    "mataw-reload-${ad}", "mataw-st-${ad}", "matfile-${ad}", "matlib-${ad}",
    "matlib-go-${ad}", "matlib-kw-${ad}", "matlib-reload-${ad}", "matlib-st-${ad}",
    "matlist-${ad}", "matlist-${esc(ad)}", "matup-${ad}", "matup-go-${ad}",
    "matup-list-${ad}", "matup-st-${ad}", "menu-admin", "menu-demo-exit",
    "nav-live", "ov-trend-hint", "ov-upd", "ovgrid",
    "ovmetrics", "ovtab-live", "ovtabs", "pagenav",
    "pct-ack", "pct-budget", "pct-cnt", "pct-dchips",
    "pct-dur", "pct-go", "pct-mats", "pct-name",
    "pct-name-rst", "pct-st", "pct-sum", "pet-sw",
    "pg-live", "pg-overview", "pg-product", "pin-ico",
    "pkw", "pkw-wrap", "pkw-x", "plist",
    "prod-list", "prodCard", "ranges", "reload",
    "room-kpis", "room-list", "roomCard", "rp-btn",
    "rp-menu", "scenes", "scr-acct", "scr-at",
    "scr-live", "scr-refresh", "scr-title", "scr-x",
    "scrbody", "scrbox", "scrhead", "scrmain",
    "scrwrap", "seg", "seg-cmt", "seg-hour-adv",
    "seg-live", "seg-rooms", "settings-btn", "settings-menu",
    "side-foot", "side-pin", "sidebar", "tabs",
    "tbody", "tip", "top-menu", "topbtn",
    "topseg", "toptxt", "trd-rng", "trd-rp-btn",
    "trd-rp-menu", "upd", "updline", "vbadge",
    "vidbody", "vidbox", "vidhead", "vidimg",
    "vidload", "vidmsg", "vidplay", "vidstage",
    "vidt", "vidwrap", "vidx", "why-${esc(String(o.ad_id))}",
}

# 改造前 HEAD 的函数声明清单：一个都不能丢（防止重写时把开关 / 抽屉 / 动画入口删掉）。
BASELINE_FUNCTIONS = {
    "NARROW_MODE", "_accOf", "_ctBindEdit", "_ctCell",
    "_ctEsc", "_ctLoadMats", "_ctPost", "_ctSetSt",
    "_ctTime", "_ctlAud", "_ctlAudSum", "_ctlBind",
    "_ctlDurStep", "_ctlDurVal", "_ctlLoadExtra", "_ctlLoadMats",
    "_ctlMatCnt", "_ctlMatTab", "_ctlName", "_ctlOn",
    "_ctlPayload", "_ctlPicSrc", "_ctlRenderMats", "_ctlSubmit",
    "_ctlSum", "_ctlSync", "_ctlV", "_dateMinus",
    "_dur", "_flBars", "_matSortVal", "_pctlBind",
    "_pctlChips", "_pctlDefaultName", "_pctlEsc", "_pctlForm",
    "_pctlLabel", "_pctlLoadMats", "_pctlRead", "_pctlReadMats",
    "_pctlRenderMats", "_pctlSubmit", "_pctlSum", "_rcKpi",
    "_refreshLedger", "_roomsDay", "_today", "_trdDay",
    "_trdDef", "_trdLab", "_trdRange", "_trdSpan",
    "_vidEls", "_vidStop", "addAwemeMat", "addLibMat",
    "addPasteMat", "addUploadedMat", "applyCustbar", "applyView",
    "autoHint", "bindChart", "bindCmtSeg", "bindDrawerInner",
    "bindMatOps", "bindPkw", "buildPanel", "canAdjust",
    "canLiveAdjust", "canLiveOps", "closeDrawer", "closeMat",
    "closeRangesMenu", "closeTask", "cmtFromScreen", "cmtMount",
    "countDays", "ctBlockHTML", "ctHTML", "ctStatusLabel",
    "ctlClose", "ctlForm", "ctlOpen", "ctlPreview",
    "curveOf", "dailyOf", "datetime_today", "doExport",
    "doPlanAdjust", "drawCombo", "drawerOK", "drwBd",
    "drwEls", "expOpen", "hideCmt", "hideTip",
    "liveAllowed", "load", "loadAuditReasons", "loadAwemeVideos",
    "loadCt", "loadHourly", "loadLibVideos", "loadLive",
    "loadMat", "loadMatLabels", "loadPetScript", "loadProd",
    "loadRooms", "loadTrend", "lvSubOn", "matOps",
    "matRange", "openCtl", "openCtlPlan", "openCustbar",
    "openPlan", "openProdCtlPlan", "openScreen", "openTask",
    "opsPanel", "ovData", "ovSeriesFor", "paintAttachResult",
    "paintAuditWhy", "paintHourly", "paintMat", "paintMatLabels",
    "paintTopBtn", "paintTrend", "pct", "pet",
    "petExport", "petIsOn", "petJump", "pick",
    "pickedAdvs", "placeTip", "planById", "plansFiltered",
    "playMat", "redrawChart", "refreshOpenCt", "removeMat",
    "render", "renderAuditTab", "renderAwemeVideos", "renderCharts",
    "renderCmt", "renderExport", "renderHourSeg", "renderHourly",
    "renderKpi", "renderLive", "renderOverview", "renderPlans",
    "renderProd", "renderRanges", "renderRooms", "renderScenes",
    "renderScreen", "renderTable", "renderTabs", "renderUploaded",
    "replyCmt", "saveDrwScroll", "scOf", "scrClose",
    "scrLoad", "scrOpen", "scrPoll", "setPage",
    "setPetOn", "setUpline", "sortMats", "syncNavPerm",
    "syncRange", "toast", "toggleAcc", "toggleCt",
    "toggleMat", "toggleTrend", "topSortLabel", "topSortList",
    "topSortOpt", "trendBlockHTML", "trendDays", "tryLoad",
    "updateNavLive", "updateTip", "uploadLocalMat",
}

# 改造前 HEAD 的标签计数：DOM 元素数量基线（只护「不少」，新加元素不受影响）。
BASELINE_TAG_COUNTS = {
    "button": 106, "input": 51, "select": 6, "textarea": 1, "canvas": 4,
    "img": 12, "a": 9, "table": 6, "svg": 7,
}

# 改造前 HEAD 的品牌素材 SHA-256：logo / brand / pet.js 不得改动。
BASELINE_ASSET_SHA256 = {
    "pet.js": "b10446a9f6de6ec55a324a39498068e29fbea9d3a676a1c99ab330834815afc5",
    "logo.png": "6209d02c5e4984b2dcf9713d444acb254384439af33cbe35a21e9dbc86947b56",
    "logo.svg": "0f1d5aba362d0a0b4328fccd45442cb77e31fe5c9a2a0a81d43a30884a05fc19",
    "logo.ico": "2a3e2861f19318402405335604aefda3caca2993d5d648c289f084afd91cc3f5",
}

# 页面 / 抽屉 / 弹窗 / 开关的关键锚点（除基线 ID 外再显式点一遍名，失败信息更好读）。
KEY_ANCHORS = [
    "sidebar", "pagenav", "tabs", "side-pin", "pg-overview", "pg-product", "pg-live",
    "ovgrid", "ovmetrics", "ovtabs", "cv-ov", "cv-hour", "cv-day", "h-curve", "h-curve-sub",
    "h-prod", "h-live", "h-rooms", "h-plan", "seg", "top-menu", "seg-live", "seg-rooms",
    "liveCard", "liveTrendCard", "roomCard", "prodCard", "acctCard", "ranges", "hour-list",
    "reload", "hdr-ops", "settings-btn", "settings-menu", "pet-sw", "menu-admin",
    "exp-panel", "export-btn", "tip", "drawer", "drw-bd", "drw-x", "drw-nm", "drw-sub",
    "trd-rng", "trd-rp-btn", "trd-rp-menu", "scrbox", "ctlbox", "vidbox", "lv-rooms",
    "live-list", "prod-list", "room-list", "mat-", "topbtn", "upd", "updline", "vbadge",
]


def _region(src: str, start: str, end: str) -> str:
    """取 [start, end) 之间的源码片段；找不到就抛断言便于定位。"""
    i = src.index(start)
    j = src.index(end, i)
    return src[i:j]


def _node_bin() -> str | None:
    cand = os.environ.get("NODE_BIN") or shutil.which("node")
    if cand and Path(cand).exists():
        return cand
    return None


class IndexDomRegression(unittest.TestCase):
    """结构护栏：原 DOM / ID / 函数 / 品牌资源一个不少。"""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        cls.ids = set(re.findall(r'\bid="([^"]+)"', cls.html))

    def test_all_baseline_dom_ids_preserved(self):
        missing = sorted(BASELINE_IDS - self.ids)
        self.assertFalse(missing, "原 DOM id 被删了：" + ", ".join(missing))

    def test_key_pages_drawers_and_switches_present(self):
        missing = [x for x in KEY_ANCHORS if x not in self.ids and x != "mat-"]
        self.assertFalse(missing, "关键页面/抽屉/开关锚点缺失：" + ", ".join(missing))

    def test_dom_tag_counts_not_reduced(self):
        for tag, base in BASELINE_TAG_COUNTS.items():
            cur = len(re.findall(r"<" + tag + r"\b", self.html))
            self.assertGreaterEqual(cur, base, f"<{tag}> 元素比改造前少：{base} → {cur}")

    def test_business_functions_all_present(self):
        cur = set(re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", self.html))
        missing = sorted(BASELINE_FUNCTIONS - cur)
        self.assertFalse(missing, "原 JS 函数被删了：" + ", ".join(missing))

    def test_brand_logo_and_pet_assets_untouched(self):
        # 文字 / 图标 / 动画脚本原样：不能为了换主题改品牌。
        self.assertIn('<a class="brand" href="/" title="油墩子千川投放助手">', self.html)
        self.assertIn('<img class="logo" src="/logo.png" alt="油墩子">', self.html)
        self.assertIn('<span class="lbl">油墩子千川投放助手</span>', self.html)
        self.assertIn("s.src='/pet.js?v=353'", self.html)
        for name, want in BASELINE_ASSET_SHA256.items():
            got = hashlib.sha256((WEB / name).read_bytes()).hexdigest()
            self.assertEqual(got, want, f"{name} 被改动了（主题改造不应改 logo / pet.js）")

    def test_existing_pet_animation_and_toggle_kept(self):
        # 桌宠开关仍联动 YourCat，不能藏掉；动画加载路径原样。
        self.assertIn("function petIsOn(", self.html)
        self.assertIn("function setPetOn(", self.html)
        self.assertIn("window.YourCat.toggle()", self.html)
        self.assertIn("loadPetScript", self.html)
        self.assertIn("隐藏油墩子", self.html)

    def test_old_business_flow_hooks_kept(self):
        # 权限 / 数据口径 / 导出 / 抽屉关闭 等关键流程入口没有因主题改动消失。
        for fn in ("canAdjust", "canLiveOps", "canLiveAdjust", "openPlan", "closeDrawer",
                   "openPlan", "loadTrend", "paintHourly", "paintTrend", "toggleTrend",
                   "toggleCt", "loadMat", "loadCt", "renderTabs", "renderExport", "loadLive",
                   "loadProd", "loadRooms", "loadHourly"):
            self.assertRegex(self.html, r"\bfunction\s+" + fn + r"\s*\(", f"业务入口 {fn} 丢失")
        for hook in ('id="hdr-ops"', 'id="menu-admin"', 'id="pet-sw"', 'id="reload"',
                     'id="export-btn"', 'id="ex-go"', 'id="ctl-go"'):
            self.assertIn(hook, self.html)


class ThemeRegression(unittest.TestCase):
    """主题护栏：F2 浅蓝灰底 / 深色区块 / 荧光黄绿 / 青蓝图表；追加覆盖、不改旧结构。"""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        cls.theme = _region(cls.html, "v3.8 视觉主题（对齐 F2 确认稿）", "</style>")
        i = cls.html.index("const C = {")
        cls.c_palette = cls.html[i:cls.html.index("};", i) + 2]

    def test_theme_is_appended_not_rewrite(self):
        # 旧暗色底样式原样保留（只是被文末主题块覆盖），证明是增量改造而不是重写。
        self.assertIn("--bg:#141416; --card:#1d1d21; --card2:#26262b;", self.html)
        self.assertLess(self.html.index("--bg:#141416"), self.html.index("v3.8 视觉主题（对齐 F2 确认稿）"))
        # 主题块必须位于最后，压过旧规则；且原有内部样式/脚本区未被推倒。
        self.assertIn("v3.8 视觉主题（对齐 F2 确认稿）", self.html)
        self.assertIn("仅 CSS 覆盖，不改 DOM / ID / 数据口径 / 交互", self.theme)
        self.assertIn("浮层/弹窗（白底；视频区保持黑底）", self.theme)

    def test_css_braces_balanced(self):
        style = _region(self.html, "<style>", "</style>")
        clean = re.sub(r"/\*.*?\*/", "", style, flags=re.S)
        self.assertEqual(clean.count("{"), clean.count("}"), "style 花括号不配平，CSS 可能被截断")
        self.assertGreater(len(self.theme), 5000, "主题块太短，可能没写完整")

    def test_light_blue_gray_canvas_and_white_cards(self):
        for tok in ("--bg:#eef2f8", "--card:#ffffff", "--card2:#f4f7fb", "--line:#e4eaf2",
                    "--t1:#16202f", "--t2:#46546b", "--t3:#5f6e86"):
            self.assertIn(tok, self.theme, f"缺浅蓝灰主题 token {tok}")
        self.assertIn("background-color:#e9eef6", self.theme)
        self.assertIn("linear-gradient(180deg,#e6edf7 0%,#eef2f8 38%,#f1f4f9 100%)", self.theme)
        self.assertIn("color-scheme:light", self.theme)

    def test_dark_blocks_and_neon_lime_accent(self):
        self.assertIn("--lime:#d7f24a", self.theme)
        self.assertIn("--ink:#1b2433", self.theme)
        self.assertIn(".pagenav{", self.theme)
        self.assertIn("background:var(--ink);padding:4px;border-radius:999px", self.theme)
        self.assertIn(".pagenav button.on{color:#1b2433;background:var(--lime)", self.theme)
        # 首页深色区块（KPI 深色条、按场景/账户深色条）与白卡分隔
        self.assertIn(".ovmetrics", self.theme)
        self.assertIn(".rc-kpi", self.theme)
        self.assertIn("--shadow:0 6px 24px rgba(43,66,101,.07)", self.theme)

    def test_cyan_blue_chart_palette_and_no_dark_canvas_left(self):
        for tok in ("bar1:'#42c3c7'", "bar1b:'#9de4e5'", "today1:'#5b8def'",
                    "today1b:'#2f6ad9'", "roi:'#f0a23c'", "card:'#ffffff'",
                    "red:'#e0524c'", "grid:'#e9eef5'", "axis:'#67768c'"):
            self.assertIn(tok, self.c_palette, f"Canvas 调色板缺 {tok}")
        # 旧暗色 Canvas 配色不应残留（白卡上会糊）
        for old in ("#0a1f3d", "#2b2258", "#1a2130", "#1d1d21", "'#f5f5f7'", "#8d97a6"):
            self.assertNotIn(old, self.c_palette, f"Canvas 仍是旧暗色 {old}")
        for old in ("#0a1f3d", "#2b2258", "#1a2130"):
            self.assertNotIn(old, self.html, f"页面残留旧暗色 {old}")

    def test_tooltip_and_overlay_surfaces_are_white(self):
        self.assertIn(".tip{", self.theme)
        self.assertIn(".tip{", self.theme)
        self.assertIn("#drawer{", self.theme)
        # 弹窗 / 抽屉被统一刷成白底 + 深色字 + 浅描边
        self.assertIn("#ctlbox,#ctbox{background:#fff", self.theme)
        self.assertIn("background:#fff", self.theme)

    def test_tooltip_above_drawer_and_header_does_not_overlap(self):
        # 读数 tooltip 必须在抽屉（z-index:800）之上，否则悬停 / 点按有数据也看不到
        self.assertIn("box-shadow:0 16px 44px rgba(28,45,72,.18);z-index:860", self.theme)
        self.assertIn("#drawer{\n  position:fixed;top:0;right:0;bottom:0;z-index:800;", self.html)
        # 关抽屉时收起 tooltip，避免浮层落在页面上
        self.assertIn("if(typeof hideTip === 'function') hideTip();", self.html)
        # 桌面 1280+：顶栏右侧更新文案独占一行、按钮行折行，不再压住 tabs / 导航。
        # v3.8.2：真实 Handler 的 updated 含日期（数据 2026-12-26 23:34:02 · 后台自动刷新），
        # 200px 内会折成两行把 meta 撑到 74px（#upd top:-5）。现 230px + 11.5px + nowrap 单行完整，
        # 1280 收紧右内边距 12px，与 tabs 仍留 8px；1440/1600 保持 28px。
        self.assertIn("max-width:230px", self.theme)
        self.assertIn("#upd{flex:0 0 100%;min-width:0;font-size:11.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}", self.theme)
        self.assertIn("@media (min-width:1280px) and (max-width:1439px){", self.theme)
        self.assertIn(".hd{padding-right:12px}", self.theme)
        self.assertIn(".sidebar{padding-right:250px}", self.theme)
        self.assertIn("left:50%;top:50%;transform:translate(-50%,-50%)", self.theme)

    def test_pet_yields_while_drawer_open_and_returns_on_close(self):
        # 抽屉打开时（body.drawer-open 仍由原 openPlan / closeDrawer 维护）桌宠 / 气泡 /
        # 隐藏按钮让位，不再压住抽屉底部的预算 / ROI 输入与操作按钮；关闭抽屉即自动恢复。
        self.assertIn("document.body.classList.add('drawer-open');", self.html)
        self.assertIn("document.body.classList.remove('drawer-open');", self.html)
        # 只切出桌宠让位这一段 CSS：R15 的 `.ai-modal{display:none}` 等规则在更后面，
        # 与桌宠无关，不能因为用「从 pet 注释切到样式末尾」而把弹窗规则误算进来。
        pet_rule = self.theme[self.theme.index("v3.8 桌宠让位"):self.theme.index("v3.8.3 右侧计划抽屉")]
        for sel in ("#yc-cat", "#yc-bubble", "#yc-toggle"):
            self.assertIn("body.drawer-open " + sel, pet_rule, f"缺抽屉打开时隐藏 {sel} 的规则")
        self.assertIn("opacity:0 !important;visibility:hidden !important;pointer-events:none !important", pet_rule)
        # 仅用 CSS 展示层互斥、只在 drawer-open 时生效；不改 pet.js（哈希已校验）、
        # 不用 display:none 删宠物、不覆盖用户原隐藏状态（pet.js 的 inline opacity / pet_on 仍生效）。
        self.assertNotIn("display:none", pet_rule)
        self.assertIn("window.YourCat.toggle()", self.html)
        self.assertIn("function petJump(", self.html)
        self.assertIn("window.YourCat && window.YourCat.jumpTo", self.html)

    def test_responsive_breakpoints_kept(self):
        # 原 900px 窄屏断点 / 新桌面顶栏断点都在，不能把手机端样式冲掉
        self.assertIn("@media (min-width:901px)", self.theme)
        self.assertIn("@media (max-width:900px)", self.theme)
        self.assertIn("@media (min-width:1280px)", self.theme)
        self.assertIn("@media (min-width:1440px)", self.theme)


class HourlyBarValueLabelRegression(unittest.TestCase):
    """小时图护栏：计划抽屉分时柱直接标消耗金额，窄图不压字、不谎报、hover 仍全指标。"""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX.read_text(encoding="utf-8")
        cls.draw = _region(cls.html, "function drawCombo(", "/* ---------- 图表交互")
        cls.hourly = _region(cls.html, "function paintHourly(", "function paintTrend")

    def test_paint_hourly_uses_showval_auto(self):
        self.assertIn("showVal: 'auto'", self.hourly)
        self.assertNotIn("showVal: false", self.hourly)
        self.assertIn("valFmt:", self.hourly)
        # 全页面只有计划抽屉分时这一处用 auto，产品页主图逻辑保持原样
        self.assertEqual(self.html.count("showVal: 'auto'"), 1)
        self.assertIn("showVal: !single && pts.length <= 12", self.html)

    def test_only_positive_bars_get_amount_label(self):
        # 有数（>0）才标金额；0 / 空槽不标，绝不把 0 说成有消耗
        self.assertIn("const valLabels = autoVal ? bars.map(v => (v > 0 ? valText(v) : null)) : null;", self.draw)
        self.assertIn("if(!txt || !(v > 0)) return;", self.draw)

    def test_amount_format_is_exact_full_amount_even_over_100k(self):
        # 与 tooltip 的 money 同口径（到元 + 千分位）；>=10万也显示完整金额，不压成无标记的「万」
        self.assertIn("valFmt: v => '¥' + money(v),", self.hourly)
        self.assertNotIn("toFixed(1)", self.hourly)
        self.assertNotIn("v >= 100000", self.hourly)

    def test_narrow_many_bars_rotate_and_shrink(self):
        # 横排放不下（slot < 22 或最宽金额 + 8 > slot）→ 竖排：字号按 slot/1.22 缩，顶距按最宽金额留
        self.assertIn("baseSlot >= 22 && maxW + 8 <= baseSlot", self.draw)
        self.assertIn("valFs = Math.max(6, Math.min(10.5, baseSlot / 1.22));", self.draw)
        self.assertIn("rotate(-Math.PI/2)", self.draw)
        self.assertIn("valTop = maxW + 8;", self.draw)
        self.assertIn("Math.max(opt.top ?? 20, valMode ? valTop + 2 : 0)", self.draw)

    def test_x_axis_ticks_thinned_when_narrow(self):
        self.assertIn("every = Math.max(every, Math.ceil(34 / Math.max(1, slot)));", self.draw)
        self.assertIn("(n-1 - shown[shown.length-1]) * slot < 32", self.draw)
        self.assertIn("shown.pop()", self.draw)

    def test_hover_tap_tip_still_all_metrics(self):
        # 悬停 / 点按仍走同一条 tip：消耗 / 净成交 / 净ROI / 净单 全部指标都在
        for label in ("消耗", "净成交", "净ROI", "净单"):
            self.assertIn(label, self.hourly)
        self.assertIn("无消耗", self.hourly)  # 空槽 tip 仍明确说无消耗
        self.assertIn("bindChart(cv);", self.hourly)

    def test_24_slot_and_empty_hour_logic_untouched(self):
        self.assertIn("for(let i = 0; i < 24; i++) slots.push(byH[i] || { h: i, _empty: true });", self.hourly)
        self.assertIn("const bars = slots.map(x => x._empty ? null : (Number(x.cost) || 0));", self.hourly)
        self.assertIn("if(x._empty || !x.cost) return null;", self.hourly)

    def test_legacy_showval_path_kept(self):
        # 旧 showVal:true / hover 高亮 路径不动，避免回归产品页 / 趋势图
        self.assertIn("if(!autoVal && (opt.showVal || on) && slot > 22 && v > 0){", self.draw)
        self.assertIn("if(hi >= 0){", self.draw)

    def test_desktop_account_dropdown(self):
        # 桌面顶栏账户胶囊可点开；首次点击只展开，不能顺手把账户切了
        self.assertNotIn("if(window.innerWidth > 900) return;", self.html)
        self.assertIn("const wide = window.innerWidth > 900;", self.html)
        self.assertIn("if(wide) e.stopPropagation();", self.html)
        self.assertIn(".sidebar.acc-open .tabs{", self.theme if hasattr(self, "theme") else self.html)
        self.assertIn("window.addEventListener('resize', () => { if(window.innerWidth > 900) close(); });", self.html)

    def test_canvas_js_syntax_if_node_available(self):
        node = _node_bin()
        if not node:
            self.skipTest("本机 PATH 无 node，跳过 JS 语法冒烟（不影响结构断言）")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", self.html, re.S)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write("\n;\n".join(scripts))
            tmp = f.name
        try:
            r = subprocess.run([node, "--check", tmp], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, "index.html 内联 JS 语法错误：" + (r.stderr or "")[-800:])
        finally:
            os.unlink(tmp)

    def test_drawcombo_label_behavior_if_node_available(self):
        """用假 Canvas 跑真 drawCombo：验证金额只标有数柱、窄图竖排不压字、hover 不丢标签。
        没有 node 时 skip；真实浏览器截图验证另行执行（见交付说明）。"""
        node = _node_bin()
        if not node:
            self.skipTest("本机 PATH 无 node，跳过 drawCombo 行为冒烟（不影响结构断言）")
        script = r"""
const fs = require('fs');
const assert = require('assert');
const src = fs.readFileSync(process.argv[2], 'utf8');
globalThis.window = { devicePixelRatio: 1 };
function between(a, b) {
  const i = src.indexOf(a); if (i < 0) throw new Error('missing ' + a);
  const j = src.indexOf(b, i); if (j < 0) throw new Error('missing ' + b);
  return src.slice(i, j);
}
const cStart = src.indexOf('const C = {');
const C = new Function(src.slice(cStart, src.indexOf('};', cStart) + 2) + '; return C;')();
const drawCombo = new Function('C', between('function drawCombo(', '/* ---------- 图表交互') + '; return drawCombo;')(C);
const hourly = between('function paintHourly(', 'function paintTrend');
const money = v => (v == null || isNaN(v)) ? '—' : Number(v).toLocaleString('zh-CN', { maximumFractionDigits: 0 });
// 不再用正则猜 valFmt：在最小作用域里真跑 paintHourly，让 mock drawCombo 接住实际传入的 opt。
// 这样 valFmt 后面的选项增删（例如本轮新增 dark:true）不会破坏提取，也不会改变标签契约。
let hourlyOpt = null;
const fakeEl = () => ({ textContent: '', innerHTML: '', classList: { remove() {}, toggle() {} } });
const paintHourly = new Function(
  'document', '_trdRange', 'esc', 'money', 'fmt', 'drawCombo', 'bindChart', 'datetime_today', 'DRW',
  hourly + '\n; return paintHourly;'
)(
  { querySelector: () => fakeEl() },
  () => 'today', s => String(s), money, (v, d) => Number(v).toFixed(d),
  (cv, labels, bars, rois, opt) => { hourlyOpt = opt; },
  () => {}, () => '2026-12-26', { aiMode: null }
);
paintHourly(
  { width: 300, height: 100, getContext: () => ({ clearRect() {} }) },
  { textContent: '' }, { innerHTML: '' },
  { day: '2026-12-26', hours: [{ h: 0, cost: 123456, net_gmv: 246912 }],
    total: { cost: 123456, net_gmv: 246912 } }, null
);
assert(hourlyOpt && typeof hourlyOpt.valFmt === 'function', 'paintHourly valFmt not captured');
assert.strictEqual(hourlyOpt.dark, true, 'paintHourly 应传入 dark:true');
const valFmt = hourlyOpt.valFmt;

// 0) 合成大额：>=100000 不压缩、不加近似标记，显示与 tooltip money() 同口径的完整金额
for (const v of [99999.6, 100000, 100001, 120000, 123000, 123456, 123456.7, 999999, 1000000, 1234567.8, 123456789]) {
  const s = valFmt(v);
  assert.strictEqual(s, '¥' + money(v), '大额应与 tooltip 同为完整金额: ' + v + ' => ' + s);
  assert(!/[≈万]/.test(s), '大额标签不应含近似标记或「万」: ' + s);
}
assert.strictEqual(valFmt(123456), '¥123,456', '123456 必须完整显示');
assert.strictEqual(valFmt(999999), '¥999,999', '999999 必须完整显示');
assert.notStrictEqual(valFmt(123456), '¥12.3万', '禁止无标记近似');

function makeCtx() {
  const texts = [];
  let state = { tx: 0, ty: 0, rot: 0 };
  const stack = [];
  const ctx = {
    font: '11px -apple-system,PingFang SC,sans-serif', fillStyle: '', strokeStyle: '', lineWidth: 1,
    lineJoin: '', lineCap: '', textAlign: 'left', textBaseline: 'alphabetic', globalAlpha: 1,
    setTransform() {}, clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {}, fill() {},
    rect() {}, roundRect() {}, arc() {}, setLineDash() {},
    createLinearGradient() { return { addColorStop() {} }; },
    save() { stack.push({ ...state }); }, restore() { state = stack.pop() || { tx: 0, ty: 0, rot: 0 }; },
    translate(x, y) { state.tx += x; state.ty += y; }, rotate(r) { state.rot += r; },
    _fs() { return parseFloat((this.font.match(/(\d+(?:\.\d+)?)px/) || [])[1] || 11); },
    measureText(t) { const fs_ = this._fs(); let w = 0; for (const ch of String(t)) w += ch.charCodeAt(0) > 127 ? fs_ : fs_ * 0.62; return { width: w }; },
    fillText(t, x, y) { const fs_ = this._fs(); texts.push({ t: String(t), x: x + state.tx, y: y + state.ty, rot: state.rot, fs: fs_, font: this.font, align: this.textAlign, tWidth: this.measureText(t).width }); },
    strokeText() {}, _texts: texts,
  };
  return ctx;
}
function run(W, H, bars, extra) {
  const ctx = makeCtx();
  const cv = { clientWidth: W, clientHeight: H, width: 0, height: 0, getContext() { return ctx; } };
  const labels = Array.from({ length: 24 }, (_, i) => String(i).padStart(2, '0') + ':00');
  const rois = bars.map(v => (v == null ? null : (v > 0 ? 2.5 : null)));
  // 沿用真实 paintHourly 的选项（含 dark:true），证明深色抽屉配色不改变金额标签契约
  const opt = Object.assign({}, hourlyOpt, { top: 22, labelEvery: 3, showVal: 'auto', openLast: false, valFmt }, extra || {});
  if (extra && extra.__hi != null) cv.__hi = extra.__hi;
  drawCombo(cv, labels, bars, rois, opt);
  return { ctx, cv, texts: ctx._texts };
}
const isVal = t => t.t.charAt(0) === '¥';
const isTime = t => /^\d\d:\d\d$/.test(t.t);

// 1) 有数才标：空槽 null / 0 / 负数不标，正数（含小数）全标，金额口径正确
const barsA = [null, 12.5, 0, 320, null, null, 88.8, 0, 12345, 1.5, 9999.6, 0,
               null, 500, 0, 0, 23456, null, 777, 0, 0, null, 0, 45];
let r = run(1508, 248, barsA);
let val = r.texts.filter(isVal);
let exp = barsA.filter(v => v > 0).map(valFmt);
assert.deepStrictEqual(val.map(x => x.t), exp, 'value labels mismatch: ' + JSON.stringify(val.map(x => x.t)) + ' != ' + JSON.stringify(exp));
assert(!val.some(x => x.t === '¥0' || x.t === '¥0.0'), 'zero labelled');
assert.strictEqual(val.length, barsA.filter(v => v > 0).length);
// hover 时：所有有数柱的金额仍在，只高亮当前柱（700 字重仅 1 条），不因 hover 消失
r = run(1508, 248, barsA, { __hi: 8 });
val = r.texts.filter(isVal);
assert.strictEqual(val.length, barsA.filter(v => v > 0).length, 'hover removed value labels');
assert.strictEqual(val.filter(x => /^700 /.test(x.font)).length, 1, 'hover should bold exactly 1 label');

// 2) 全空 / 全 0：一个金额都不标
r = run(332, 248, Array(24).fill(null).map((v, i) => (i % 3 === 0 ? 0 : null)));
assert.strictEqual(r.texts.filter(isVal).length, 0, 'empty/zero chart must not label anything');

// 3) 窄图 + 24 根全有数：竖排、字号按 slot/1.22 缩、互不压字、不顶出画布
const wide = [5.5, 120, 340, 880, 1234, 4321, 9999, 12345, 23456, 43210, 88888, 99999,
              123456, 234567, 345678, 456789, 12345, 999, 4321, 222, 111, 88, 12.5, 3.3];
const W = 332, H = 248;
r = run(W, H, wide);
val = r.texts.filter(isVal);
assert.strictEqual(val.length, 24, 'all 24 positive bars must be labelled');
const slot = (W - 34 - 22) / 24; // drawCombo 窄屏 base pad l=34 r=22
const fsWant = Math.min(10.5, slot / 1.22);
for (const t of val) {
  assert(Math.abs(t.rot + Math.PI / 2) < 1e-6, 'narrow value label must be rotated -90deg');
  assert(Math.abs(t.fs - fsWant) < 0.01, 'font ' + t.fs + ' != ' + fsWant);
  // 竖排字高（横向占位）≈ 1.22×字号，压在 slot 内
  assert(t.fs * 1.22 <= slot + 0.02, 'label glyph height overflows slot');
  assert(t.x - t.fs * 0.62 >= 0 && t.x + t.fs * 0.62 <= W, 'rotated label x out of canvas');
}
// 相邻柱值标签中心距 = slot（相邻柱间距），不重叠
for (let i = 1; i < val.length; i++) {
  const d = val[i].x - val[i - 1].x;
  if (Math.abs(d - slot) < 0.6) continue;
  // 无数据柱会跳过，所以只要求「有标签的相邻柱」间距 ≥ slot
  assert(d >= slot - 0.6, 'value labels overlap: dx=' + d + ' slot=' + slot);
}
// 竖排标签不顶出画布顶部 / 不压到横轴
const sorted = val.slice().sort((a, b) => a.x - b.x);
assert(!val.some(t => /[≈万]/.test(t.t)), 'narrow labels must be exact full amounts');
for (const t of sorted) {
  assert(t.y - t.tWidth >= 0, 'narrow label clipped top: ' + t.t);
  assert(t.y - t.fs > 0 && t.y <= H, 'rotated label y out of plot');
}
// x 轴时间刻度：抽稀后任意两条间隔 >= 32px，且不是 24 条全画
const tl = r.texts.filter(isTime).sort((a, b) => a.x - b.x);
assert(tl.length >= 4 && tl.length < 24, 'x labels not thinned: ' + tl.length);
for (let i = 1; i < tl.length; i++) assert(tl[i].x - tl[i - 1].x >= 31.4, 'x tick overlap: ' + (tl[i].x - tl[i - 1].x));

// 4) 桌面宽图：24 条完整金额（最长 ¥456,789）按 slot 自动横排或竖排，二者都不得压字
r = run(1508, 248, wide);
val = r.texts.filter(isVal);
assert.strictEqual(val.length, 24);
assert(!val.some(t => /[≈万]/.test(t.t)), 'wide labels must be exact full amounts');
const slotW = (1508 - 46 - 42) / 24;
const allHoriz = val.every(t => Math.abs(t.rot) < 1e-9);
assert(allHoriz || val.every(t => Math.abs(t.rot + Math.PI / 2) < 1e-6), 'wide labels must share one auto mode');
if (allHoriz) {
  // 横排准入：drawCombo 只在 maxW + 8 <= slot 时走横排 → 每条都该装在 slot 内
  for (const t of val) assert(t.tWidth + 8 <= slotW + 0.6, 'wide horizontal label wider than slot: ' + t.t);
} else {
  for (const t of val) assert(t.fs * 1.22 <= slotW + 0.02, 'wide vertical glyph overflows slot');
}
for (const t of val) {
  assert(t.y - (allHoriz ? 0 : t.tWidth) >= 0, 'wide label clipped top: ' + t.t);
  assert(t.y - t.fs > 0 && t.y <= 248, 'wide label y out of plot');
}
for (let i = 1; i < val.length; i++) {
  const a = val[i - 1], b = val[i];
  const d = b.x - a.x;
  assert(d >= slotW - 0.6, 'wide label spacing too tight: ' + d);
  if (allHoriz) assert(d - (a.tWidth + b.tWidth) / 2 >= -0.01, 'wide horizontal labels overlap: ' + a.t + ' / ' + b.t);
}

// 4b) 实际桌面抽屉图表宽约 527：24 根大额柱（最长 ¥456,789）必须自动竖排、不压字、不越界
r = run(527, 248, wide);
val = r.texts.filter(isVal);
assert.strictEqual(val.length, 24);
const slotD = (527 - 46 - 42) / 24;
for (const t of val) {
  assert(Math.abs(t.rot + Math.PI / 2) < 1e-6, 'drawer-width labels should rotate');
  assert(t.fs * 1.22 <= slotD + 0.02, 'drawer-width glyph overflows slot');
  assert(t.y - t.tWidth >= 0, 'drawer-width label clipped top: ' + t.t);
}
for (let i = 1; i < val.length; i++) assert(val[i].x - val[i - 1].x >= slotD - 0.6, 'drawer-width labels overlap');

// 5) 极小画布（320 视口裁出的窄 canvas 也能不重叠）
r = run(250, 220, wide);
val = r.texts.filter(isVal);
assert.strictEqual(val.length, 24);
const slot2 = (250 - 34 - 22) / 24;
for (const t of val) {
  assert(t.rot < -1.5, 'tiny canvas should rotate');
  assert(t.fs * 1.22 <= slot2 + 0.05, 'tiny canvas label overlaps: fs=' + t.fs + ' slot=' + slot2);
  assert(t.y - t.tWidth >= 0, 'tiny canvas label clipped top: ' + t.t);
}

// 6) 合成极大额（10万～近亿，含小数）+ 0 / 空槽：完整金额精确、空槽不标、窄图全竖排不越界
const huge = Array.from({ length: 24 }, (_, i) => i % 7 === 0 ? null : (i % 5 === 0 ? 0 : 100000 + i * 4321987.25));
r = run(332, 248, huge);
val = r.texts.filter(isVal);
assert.deepStrictEqual(val.map(x => x.t), huge.filter(v => v > 0).map(valFmt), 'huge labels must equal exact full amounts');
assert.strictEqual(val.length, huge.filter(v => v > 0).length, 'huge chart must label only positive bars');
assert(!val.some(x => /[≈万]/.test(x.t)), 'huge labels must not be approximations');
for (const t of val) {
  assert(Math.abs(t.rot + Math.PI / 2) < 1e-6, 'huge labels should rotate on narrow canvas');
  assert(t.y - t.tWidth >= 0, 'huge label clipped top: ' + t.t);
  assert(t.x - t.fs * 0.62 >= 0 && t.x + t.fs * 0.62 <= 332, 'huge label x out of canvas');
  assert(t.y <= 248, 'huge label y out of canvas');
}
console.log('DRAWCOMBO_OK labels=' + val.length + ' narrowFs=' + fsWant.toFixed(2) + ' xLabels=' + r.texts.filter(isTime).length + ' huge=' + huge.filter(v => v > 0).length);
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as f:
            f.write(script)
            tmp = f.name
        try:
            r = subprocess.run([node, tmp, str(INDEX)], capture_output=True, text=True, timeout=90)
            self.assertEqual(r.returncode, 0, "drawCombo 行为冒烟失败：\n" + (r.stderr or "")[-1500:] + (r.stdout or "")[-500:])
            self.assertIn("DRAWCOMBO_OK", r.stdout)
        finally:
            os.unlink(tmp)


if __name__ == "__main__":
    unittest.main(verbosity=2)
