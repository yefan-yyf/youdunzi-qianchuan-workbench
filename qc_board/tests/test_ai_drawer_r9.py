# -*- coding: utf-8 -*-
"""R9 起卦带计划/账户上下文：抽屉内嵌起卦 + 真实 /ai 页 embed cast 契约测试.

覆盖（静态契约 + 真实 headless Chrome）：
  1. 计划抽屉头、账户行各有「AI 诊断」+「起卦」两个入口；全局顶栏/菜单入口已改为「AI 设置」。
  2. 起卦 iframe src：/ai?embed=1&view=cast&module=plan|account&adv=...（plan 带 ad_id）
     + ctx_name/ctx_acct（encodeURIComponent），绝无 autorun=1；诊断 iframe src 保持 R8 原样。
  3. 普通左键留在 #drawer 内（不 window.open）；Cmd/Ctrl/中键保留普通链接兜底。
  4. 账户模式不再隐藏 #drw-ai；计划/账户模式点两按钮固定当前 ctx 不串 plan；
     关闭/逃离恢复头和两按钮链接；DRW.cache 不被 iframe 覆盖；关闭重开计划缓存恢复。
  5. 真实 ai.html + ai.js + ai.css（127.0.0.1 临时端口 mock）：
     - embed cast 只显示六爻/奇门紧凑切换，不暴露诊断/记录/设置 tab；
     - 上下文条 + 问事预填（空值才填），六爻/奇门 POST context 精确（plan / account）；
     - 打开页面不自动 POST（mock 开启 plan 模块 + configured，若带 autorun 会立刻被抓到）；
     - 旧无 context / 诊断 embed（含 autorun=1）行为不变；
     - 非 embed view=cast 也预填 + 上下文条，顶部页签仍可用；
     - 记录列表对 subject 起卦记录显示归属标签（计划 ad_id / 账户 adv），不绕过服务端回收。

可选环境变量：QC_SKIP_CHROME=1、QC_CHROME_BIN=...（与 R8 一致）。
真实页面只用临时 mock（127.0.0.1 随机端口），不读写真实 qc_board/board.json、不联网、不触生产。
"""
import json
import os
import re
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from test_ai_drawer_r8 import (  # noqa: E402
    _BROWSER,
    _fixture,
    _render_fixture,
    _source,
    _snap_helpers,
    _render_table_js,
    _drawer_markup,
    _between,
    _func,
)

ROOT = Path(__file__).resolve().parents[1]


def _jsfunc(source, name):
    """取 ai.js（IIFE 内两格缩进）里的函数体：起始 `) {`，闭合花括号为行首两格 `  }`。"""
    pattern = r"(?:async )?function " + re.escape(name) + r"\([^)]*\)\s*\{(.*?)\n  \}"
    m = re.search(pattern, source, re.S)
    if not m:
        raise AssertionError("找不到函数 %s" % name)
    return m.group(1)

WEB = ROOT / "web"
INDEX_TEXT = (WEB / "index.html").read_text(encoding="utf-8")
AI_HTML = (WEB / "ai.html").read_text(encoding="utf-8")
AI_JS = (WEB / "ai.js").read_text(encoding="utf-8")
AI_CSS = (WEB / "ai.css").read_text(encoding="utf-8")

# R15：所有入口改为居中宽弹窗 + iframe 完整 /ai 工作台（非 embed、modal=1）；
# 诊断弹窗带 autorun=1，起卦弹窗绝不带 autorun；兜底链接与弹窗 src 同一套参数。
PLAN1_CAST_SRC = (
    "/ai?modal=1&view=cast&module=plan&adv=2001&ad_id=9001"
    "&ctx_name=%E8%AE%A1%E5%88%92%E4%B8%80&ctx_acct=%E8%B4%A6%E6%88%B7%E7%94%B2"
)
PLAN2_CAST_SRC = (
    "/ai?modal=1&view=cast&module=plan&adv=2001&ad_id=9002"
    "&ctx_name=%E8%AE%A1%E5%88%92%E4%BA%8C&ctx_acct=%E8%B4%A6%E6%88%B7%E7%94%B2"
)
PLAN1_FALLBACK = PLAN1_CAST_SRC
PLAN2_FALLBACK = PLAN2_CAST_SRC
ACCT1_CAST_SRC = (
    "/ai?modal=1&view=cast&module=account&adv=2001&ctx_acct=%E8%B4%A6%E6%88%B7%E7%94%B2"
)
ACCT2_CAST_SRC = (
    "/ai?modal=1&view=cast&module=account&adv=2002&ctx_acct=%E8%B4%A6%E6%88%B7%E4%B9%99"
)
ACCT1_FALLBACK = ACCT1_CAST_SRC
ACCT2_FALLBACK = ACCT2_CAST_SRC
PLAN1_DIAG_SRC = "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001"
PLAN2_DIAG_SRC = "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9002"
PLAN1_DIAG_HREF = PLAN1_DIAG_SRC
PLAN2_DIAG_HREF = PLAN2_DIAG_SRC
ACCT1_DIAG_SRC = "/ai?modal=1&autorun=1&module=account&adv=2001"
ACCT1_DIAG_HREF = ACCT1_DIAG_SRC
ACCT2_DIAG_SRC = "/ai?modal=1&autorun=1&module=account&adv=2002"
ACCT2_DIAG_HREF = ACCT2_DIAG_SRC


# ══════════════════════════════════════════════════════════════════════════════
# 一、静态契约
# ══════════════════════════════════════════════════════════════════════════════
class DrawerCastStaticContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = INDEX_TEXT

    # ---------- 入口：计划抽屉头 + 账户行 各两个入口 ----------
    def test_plan_header_and_account_rows_have_both_entries(self):
        src = self.src
        markup = _drawer_markup(src)
        # R15：抽屉头两个入口打开居中宽弹窗，href 为完整 /ai 工作台兜底链接（不新标签）
        self.assertIn('<a id="drw-ai" href="/ai?module=plan" title="打开计划 AI 诊断（弹窗）">AI 诊断</a>', markup)
        self.assertIn('<a id="drw-cast" href="/ai?view=cast&module=plan" title="打开计划起卦（弹窗）">起卦</a>', markup)
        self.assertNotIn('id="drw-cast" href="/ai?view=cast&module=plan" target=', src)
        self.assertNotIn('id="drw-ai" href="/ai?module=plan" target=', src)

        op = _func(src, "openPlan")
        self.assertIn("e.ai.href = '/ai?modal=1&autorun=1&module=plan&adv=' + encodeURIComponent(adv == null ? '' : adv)", op)
        self.assertIn("+ '&ad_id=' + encodeURIComponent(ad);", op)
        self.assertIn("e.cast.href = castFallbackHref('plan', adv, ad, (p && p.name) || '',", op)
        self.assertIn("ctxAcctOfPlan(p) || (p && p.acct) || '');", op)

        table = _render_table_js(src)
        self.assertIn('class="acct-ai"', table)
        self.assertIn('class="acct-cast"', table)
        self.assertIn('onclick="return openAcctAI(event,this)"', table)
        self.assertIn('onclick="return openAcctCast(event,this)"', table)
        self.assertIn('href="/ai?modal=1&autorun=1&module=account&adv=${encodeURIComponent(a.adv)}"', table)
        self.assertIn('href="/ai?modal=1&view=cast&module=account&adv=${encodeURIComponent(a.adv)}&ctx_acct=${encodeURIComponent(a.alias || \'\')}"', table)
        self.assertIn('data-adv="${esc(a.adv)}" onclick="return openAcctCast(event,this)"', table)
        self.assertIn('带这个账户的上下文起卦（弹窗内展示）', table)

        oac = _func(src, "openAcctCast")
        self.assertIn("openAccountCast(el.getAttribute('data-adv') || '', el);", oac)
        self.assertIn("return true;", oac, "Cmd/Ctrl/中键应返回 true 保留普通链接兜底")
        self.assertNotIn("window.open", oac)
        self.assertNotIn("location.href", oac)
        # 账户起卦固定用 account 模式，带当前账户上下文，不串 plan
        self.assertIn("return openAIFor('account', adv == null ? '' : String(adv), '', 'cast', null, trigger);",
                      _func(src, "openAccountCast"))

    # ---------- 弹窗 src 契约：完整 /ai 工作台、cast 不带 autorun ----------
    def test_modal_src_contract_cast_vs_diag(self):
        body = _func(self.src, "aiModalSrc")
        self.assertIn("if(view === 'cast'){", body)
        cast_branch = body[body.index("if(view === 'cast'){"):body.index("let src = '/ai?modal=1&autorun=1&module='")]
        self.assertIn("return '/ai?modal=1&view=cast&module=' + encodeURIComponent(mode)", cast_branch)
        self.assertIn("+ '&adv=' + encodeURIComponent(adv == null ? '' : adv)", cast_branch)
        self.assertIn("(ad != null && ad !== '' ? '&ad_id=' + encodeURIComponent(ad) : '')", cast_branch)
        self.assertIn("+ rq", cast_branch)
        self.assertIn("(ctxName ? '&ctx_name=' + encodeURIComponent(ctxName) : '')", cast_branch)
        self.assertIn("(ctxAcct ? '&ctx_acct=' + encodeURIComponent(ctxAcct) : '')", cast_branch)
        self.assertNotIn("autorun", cast_branch, "起卦弹窗 URL 绝不能带 autorun")
        self.assertNotIn("embed=1", cast_branch, "弹窗内是完整 /ai 工作台，不是 embed")
        self.assertNotIn("Number(", body, "19 位 adv/ad_id 必须字符串原样传，不能 Number")
        fb = _func(self.src, "castFallbackHref")
        self.assertNotIn("autorun", fb)
        self.assertNotIn("embed=1", fb, "兜底链接也走完整 /ai 工作台（modal=1），不进 embed")
        self.assertIn("let href = '/ai?modal=1&view=cast&module=' + encodeURIComponent(mode)", fb)
        self.assertNotIn("Number(", fb)

        diag_branch = body[body.index("let src = '/ai?modal=1&autorun=1&module='") :]
        self.assertIn("let src = '/ai?modal=1&autorun=1&module=' + encodeURIComponent(mode)", diag_branch)
        self.assertNotIn("view=", diag_branch, "诊断弹窗 src 保持不带 view")
        self.assertNotIn("ctx_name=", diag_branch, "非直播间诊断 URL 不带 ctx_name")
        # R12/R15：直播间诊断经 aiRoomCtx 追加 ctx_name（仅带 room_id 时）
        self.assertIn("if(rq) src += rq + aiRoomCtx(room, ctxName);", diag_branch)
        openfor = _func(self.src, "openAIFor")
        self.assertIn("const src = aiModalSrc(m, advS, adS, v, ctxName, ctxAcct, rm);", openfor)
        self.assertIn("const title = aiModalTitle(m, adS, v, rm);", openfor)
        self.assertIn("return openAIModal(src, trigger);", openfor)
        title_fn = _func(self.src, "aiModalTitle")
        self.assertIn("'直播间起卦' : '直播间 AI 诊断'", title_fn)
        self.assertIn("(mode === 'account') ? '账户起卦' : '计划起卦'", title_fn)
        self.assertIn("(mode === 'account') ? '账户 AI 诊断' : '计划 AI 诊断'", title_fn)
        # 弹窗底层只接收完整 /ai 工作台 URL；若误带 embed=1 会剔除并补 modal=1
        open_modal = _func(self.src, "openAIModal")
        self.assertIn("src = src.replace(/([?&])embed=1(&?)/, '$1')", open_modal)
        self.assertIn("if(!/[?&]modal=1(&|$)/.test(src))", open_modal)

    # ---------- 弹窗状态机：打开/切换/关闭后抽屉保留、缓存干净 ----------
    def test_open_close_modal_cast_keeps_drawer_and_clean_cache(self):
        src = self.src
        # 旧抽屉内嵌 AI 模式彻底移除：不再有 DRW.aiMode 写入 / enterAIDrawer / resetDrwAIHead
        self.assertNotIn("function enterAIDrawer", src)
        self.assertNotIn("function resetDrwAIHead", src)
        self.assertNotIn("DRW.aiMode =", src)
        self.assertNotIn("aiFrameHTML", src)
        self.assertIn("function leaveAIDrawer(){ return closeAIModal(); }", src)
        # openAIModal：锁滚动、加 on/aria-hidden、焦点进关闭按钮；closeAIModal：清 iframe、还原焦点
        op = _func(src, "openAIModal")
        self.assertIn("if(e.frame.getAttribute('src') !== src) e.frame.src = src;", op)
        self.assertIn("document.documentElement.style.overflow = 'hidden';", op)
        self.assertIn("document.body.classList.add('ai-modal-open');", op)
        self.assertIn("e.box.classList.add('on');", op)
        self.assertIn("e.box.setAttribute('aria-hidden', 'false');", op)
        self.assertNotIn("window.open", op)
        cl = _func(src, "closeAIModal")
        self.assertIn("if(e.frame && e.frame.getAttribute('src') !== 'about:blank') e.frame.src = 'about:blank';", cl)
        self.assertIn("document.body.classList.remove('ai-modal-open');", cl)
        self.assertIn("if(was && t && t.isConnected && t.focus)", cl)
        self.assertIn("AIM.on = false;", cl)
        self.assertNotIn("window.open", cl)
        # openPlan 开场先关闭弹窗、再保存滚动/重绘；切计划不残留 iframe
        op_body = _func(src, "openPlan")
        self.assertIn("leaveAIDrawer();", op_body)
        self.assertNotIn("enterAIDrawer", op_body)
        # 关闭抽屉时关弹窗；iframe 挂在 #aiModalFrame，不在抽屉体内，缓存只存普通抽屉 HTML
        cd = _func(src, "closeDrawer")
        self.assertIn("leaveAIDrawer();", cd)
        self.assertLess(cd.index("leaveAIDrawer();"), cd.index("e.box.classList.remove('on');"))
        self.assertLess(cd.index("leaveAIDrawer();"), cd.index("document.body.classList.remove('drawer-open');"))
        save = _func(src, "saveDrwScroll")
        self.assertIn("if(e.bd.querySelector('iframe.drw-ai-frame')) return;", save)
        self.assertIn("const c = DRW.cache[DRW.ad] || (DRW.cache[DRW.ad] = {});", save)
        # 账户/计划模式都不再隐藏抽屉头的两个入口
        self.assertNotIn("e.ai.style.display = 'none'", src)
        self.assertNotIn("e.cast.style.display = 'none'", src)

    def test_cast_handlers_keep_current_ctx_and_no_popup(self):
        src = self.src
        opc = _func(src, "openPlanCast")
        self.assertIn("if(ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || (typeof ev.button === 'number' && ev.button !== 0)) return;", opc)
        self.assertIn("if(typeof ev.preventDefault === 'function') ev.preventDefault();", opc)
        self.assertIn("if(!DRW.on) return;", opc)
        self.assertIn("const ad = DRW.ad;", opc)
        self.assertIn("return openAIFor('plan', DRW.adv, ad, 'cast', null, trigger);", opc)
        self.assertNotIn("window.open", opc)
        self.assertNotIn("location", opc)

        opa = _func(src, "openPlanAI")
        self.assertIn("if(!DRW.on) return;", opa)
        self.assertIn("return openAIFor('plan', DRW.adv, ad, 'diag', null, trigger);", opa)
        self.assertNotIn("window.open", opa)

        openfor = _func(src, "openAIFor")
        self.assertIn("const v = (view === 'cast') ? 'cast' : 'diag';", openfor)
        self.assertIn("let m = (mode === 'plan') ? 'plan' : 'account';", openfor)
        self.assertIn("if(rm) m = 'account';", openfor, "直播间上下文固定走 account，不串 plan")
        self.assertIn("const advS = adv == null ? '' : String(adv);", openfor)
        self.assertIn("const adS = ad == null ? '' : String(ad);", openfor)
        self.assertIn("AIM.mode = m;", openfor)
        self.assertIn("AIM.view = v;", openfor)
        self.assertIn("AIM.ad = (m === 'plan') ? adS : null;", openfor)
        self.assertIn("const src = aiModalSrc(m, advS, adS, v, ctxName, ctxAcct, rm);", openfor)
        self.assertIn("return openAIModal(src, trigger);", openfor)
        for fn_name, target in (("openAcctAI", "openAccountAI"), ("openAcctCast", "openAccountCast")):
            fn = _func(src, fn_name)
            self.assertIn("return true;", fn, "修饰键必须返回 true 保留普通链接兜底")
            self.assertIn("if(typeof ev.stopPropagation === 'function') ev.stopPropagation();", fn)
            self.assertIn(target + "(el.getAttribute('data-adv') || '', el);", fn)
            self.assertIn("return false;", fn)
            self.assertNotIn("window.open", fn)

        # 切换按钮：两个都走当前模式
        self.assertIn("if(e.ai) e.ai.onclick = openPlanAI;", src)
        self.assertIn("if(e.cast) e.cast.onclick = openPlanCast;", src)
        # 弹窗挂在全站顶层（body 末尾），不放进 #drawer / 不在 #drawer 内生成 iframe
        self.assertIn('id="aiModal"', src)
        self.assertIn('id="aiModalFrame"', src)
        self.assertNotIn('<iframe class="drw-ai-frame"', src)

    def test_global_nav_points_to_ai_settings(self):
        src = self.src
        self.assertIn('<a class="btn" id="menu-ai" href="/ai?modal=1&module=settings">AI 设置</a>', src)
        # R11：顶栏不再单独放 AI 设置按钮，只在齿轮设置菜单里保留一个入口。
        self.assertNotIn('id="hdr-ai"', src)
        self.assertEqual(src.count('href="/ai?modal=1&module=settings"'), 1)
        self.assertNotIn('id="menu-ai" href="/ai"', src)
        self.assertNotIn('id="menu-ai" href="/ai?embed', src)
        # R15：顶栏常驻历史记录入口（起卦/AI 解读/诊断记录），不再藏在抽屉里
        self.assertIn('id="menu-ai-records"', src)
        self.assertIn("openAIModal('/ai?modal=1&module=records'", src)

    def test_account_rows_no_window_open_handlers(self):
        table = _render_table_js(self.src)
        self.assertIn("openAcctAI(event,this)", table)
        self.assertIn("openAcctCast(event,this)", table)
        self.assertNotIn("window.open", table)
        self.assertNotIn("target=\"_blank\"", table.split("acct-cast")[0][-300:])


class AiCastPageStaticContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = AI_HTML
        cls.js = AI_JS
        cls.css = AI_CSS

    def test_html_has_context_bar_and_compact_switch(self):
        h = self.html
        self.assertIn('id="castCtxBar"', h)
        self.assertIn('id="castCtxKind"', h)
        self.assertIn('id="castCtxTitle"', h)
        self.assertIn('id="castCtxSub"', h)
        self.assertIn('id="castSwitch"', h)
        self.assertIn('data-cast="liuyao"', h)
        self.assertIn('data-cast="qimen"', h)
        self.assertIn("ai.js?v=20261228r20", h)
        self.assertIn("ai.css?v=20261228r20", h)
        self.assertNotIn("ai.js?v=20261227r12", h)
        self.assertNotIn("ai.css?v=20261227r12", h)
        # 诊断/记录/设置页签仍保留给独立 /ai 页管理
        for tab in ('data-tab="liuyao"', 'data-tab="qimen"', 'data-tab="diag"',
                    'data-tab="records"', 'data-tab="settings"'):
            self.assertIn(tab, h)

    def test_parse_url_cast_branches(self):
        js = self.js
        body = _jsfunc(js, "parseURL")
        self.assertIn("var embed = p.get('embed') === '1';", body)
        self.assertIn("var modal = !embed && p.get('modal') === '1';", body)
        self.assertIn("S.embed = { on: embed, modal: modal, autorun: (embed || modal) && p.get('autorun') === '1', started: false };", body)
        self.assertIn("if (embed) document.body.classList.add('embed');", body)
        self.assertIn("if (modal) {", body)
        self.assertIn("document.body.classList.add('modal-in-host');", body)
        self.assertIn("var viewCast = p.get('view') === 'cast';", body)
        self.assertIn("S.castView = viewCast;", body)
        self.assertIn("S.ctx = null;", body)
        self.assertIn("if (ctxMod && viewCast) {", body, "仅 view=cast 才设置起卦上下文，普通诊断页切起卦不会悄悄带 context")
        self.assertIn("S.ctx = { module: ctxMod, adv: p.get('adv') || '', name: p.get('ctx_name') || '', acct: p.get('ctx_acct') || '' };", body)
        self.assertIn("if (ctxMod === 'plan') S.ctx.ad_id = p.get('ad_id') || '';", body)
        embed_branch = _between(
            body,
            "if (embed && viewCast) {",
            "// R9：非 embed 的 view=cast",
        )
        self.assertIn("document.body.classList.add('cast-embed');", embed_branch)
        self.assertIn("S.tab = 'liuyao';", embed_branch)
        self.assertIn("switchTab('liuyao');", embed_branch)
        self.assertIn("applyCastContextUI();", embed_branch)
        self.assertIn("return;", embed_branch)
        self.assertNotIn("maybeEmbedAuto", embed_branch, "cast 分支不得触发自动诊断/自动起卦")
        self.assertLess(
            body.index("if (embed && viewCast) {"),
            body.index("if (mod === 'plan' || mod === 'account') {"),
            "embed cast 必须在诊断分支之前返回",
        )
        self.assertIn("if (viewCast) {", body)
        self.assertNotIn("view=cast&autorun", js)
        self.assertIn("var mod = p.get('module') || (embed ? 'plan' : 'liuyao');", body)
        self.assertIn("if (S.embed && (S.embed.on || S.embed.modal) && S.embed.autorun) maybeEmbedAuto();", js)
        self.assertEqual(js.count("maybeEmbedAuto()"), 2, "maybeEmbedAuto 只应定义 + 在 init 里按 autorun 调一次")
        auto = _jsfunc(js, "maybeEmbedAuto")
        self.assertIn("if (!S.embed || (!S.embed.on && !S.embed.modal) || S.embed.started) return;", auto)
        self.assertIn("if (!S.embed.autorun) return;", auto)
        self.assertIn("if (S.castView) return;", auto, "view=cast 永不自动诊断，即使误带 autorun")

    def test_post_bodies_attach_context_only_when_ctx(self):
        js = self.js
        ctx_body = _jsfunc(js, "castContextPayload")
        self.assertIn("if (S.ctx.module === 'plan') {", ctx_body)
        self.assertIn("return { module: 'plan', adv: castCtxId(S.ctx.adv), ad_id: castCtxId(S.ctx.ad_id) };", ctx_body)
        # R20：account 起卦在带 room_id 时附加本场直播字段；无 room_id 仍返回仅 {module, adv}
        self.assertIn("var ctx = { module: 'account', adv: castCtxId(S.ctx.adv) };", ctx_body)
        self.assertIn("var rid = castCtxId(S.ctx.room_id);", ctx_body)
        self.assertIn("ctx.room_id = rid;", ctx_body)
        self.assertIn("if (rday) ctx.day = rday;", ctx_body)
        self.assertIn("if (rshow) ctx.show_id = rshow;", ctx_body)
        self.assertIn("if (rname) ctx.ctx_name = rname.slice(0, 60);", ctx_body)
        self.assertIn("return ctx;", ctx_body)
        self.assertIn("return null;", ctx_body)
        post_body = _jsfunc(js, "castPostBody")
        self.assertIn("var c = castContextPayload();", post_body)
        self.assertIn("if (c) base.context = c;", post_body)
        self.assertIn("body: castPostBody({ question: q, method: method, lines: lines })", js)
        # R16：奇门 POST 仍走 castPostBody（context 只在此附加），并带上定局法 ju_method
        self.assertIn("var body = castPostBody({ question: q, ju_method: juMethod });", js)
        self.assertNotIn("var body = { question: q };", js)

    def test_cast_context_ids_stay_strings_no_precision_loss(self):
        # 19 位 ad_id/adv 超 JS 安全整数：context 的 id 必须保留字符串，不做 Number 转换
        js = self.js
        self.assertNotIn("castCtxNum", js)
        cid = _jsfunc(js, "castCtxId")
        self.assertIn("return String(v == null ? '' : v).trim();", cid)
        self.assertNotIn("Number", cid)
        self.assertNotIn("parseInt", cid)
        self.assertNotIn("parseFloat", cid)
        ctx_body = _jsfunc(js, "castContextPayload")
        self.assertNotIn("Number(", ctx_body)
        self.assertNotIn("parseInt", ctx_body)
        self.assertNotIn("+c.", ctx_body)
        self.assertIn("castCtxId(S.ctx.adv)", ctx_body)
        self.assertIn("castCtxId(S.ctx.ad_id)", ctx_body)

    def test_prefill_only_when_empty_and_both_inputs(self):
        js = self.js
        fill = _jsfunc(js, "fillQuestionIfEmpty")
        self.assertIn("if (!el || !val || el.value) return;", fill)
        self.assertIn("el.value = val;", fill)
        self.assertIn("el.dispatchEvent(new Event('input', { bubbles: true }));", fill)
        apply = _jsfunc(js, "applyCastContextUI")
        self.assertIn("fillQuestionIfEmpty($('#lyQ'), q);", apply)
        self.assertIn("fillQuestionIfEmpty($('#qmQ'), q);", apply)
        self.assertIn("if (!S.ctx) { bar.hidden = true; return; }", apply)
        self.assertIn("if (sw) sw.hidden = !(S.embed && S.embed.on);", apply)
        self.assertIn("if (S.castView) syncCastSwitch();", _jsfunc(js, "switchTab"))
        self.assertIn("$$('#castSwitch .seg-btn').forEach", js)

    def test_records_badge_uses_subject_without_bypassing_history(self):
        js = self.js
        row = _jsfunc(js, "recRow")
        self.assertIn("var subj = (rec.subject && typeof rec.subject === 'object') ? rec.subject : null;", row)
        self.assertIn("if (subj && (kind === 'liuyao' || kind === 'qimen') && subj.adv != null) {", row)
        self.assertIn("'<span class=\"rec-ctx\" title=\"起卦时带入的计划/账户上下文\">'", row)
        self.assertIn("(subj.ad_id != null ? '计划 ' + esc(subj.ad_id) + ' · ' : '')", row)
        self.assertIn("'账户 ' + esc(subj.adv)", row)
        load = _jsfunc(js, "recLoad")
        self.assertIn("var url = '/api/ai/history';", load)
        self.assertNotIn("subject", load, "列表请求不得绕过服务端按 subject 回收，只展示服务端返回的记录")

    def test_embed_cast_css_hides_other_tabs_and_tabs_nav(self):
        css = self.css
        self.assertRegex(
            css,
            r"body\.cast-embed\s+#sec-diag,\s*body\.cast-embed\s+#sec-records,\s*body\.cast-embed\s+#sec-settings\{display:none!important\}",
        )
        self.assertIn("body.cast-embed .panel-head{display:none!important}", css)
        self.assertIn("body.embed .tabs", css)
        self.assertIn(".cast-ctx-bar{", css)
        self.assertIn(".rec-row .rec-ctx{", css)
        self.assertIn("body.cast-embed .cast-ctx-bar{", css)


# ══════════════════════════════════════════════════════════════════════════════
# 二、真实浏览器：抽屉夹具（真实 index.html 的 CSS + #drawer 标记 + 抽屉/账户表 JS）
# ══════════════════════════════════════════════════════════════════════════════
def _snap9_helpers():
    return r"""
function __snap9(){
  var d=__snap(), m=__modalSnap();
  var aiEl=document.getElementById('drw-ai'), castEl=document.getElementById('drw-cast');
  return {
    drawerOn:d.on, drawerAiMode:d.aiMode, ad:d.ad, adv:d.adv, title:d.title, sub:d.sub,
    aiDisplay:aiEl?getComputedStyle(aiEl).display:'', castDisplay:castEl?getComputedStyle(castEl).display:'',
    aiHref:aiEl?aiEl.getAttribute('href'):null, castHref:castEl?castEl.getAttribute('href'):null,
    hasNormal:d.hasNormal, hasMatlist:d.hasMatlist, drawerIframes:d.iframes,
    cacheKeys:d.cacheKeys, cache9001:d.cache9001, cache9002:d.cache9002,
    cache9001HasIframe: /<iframe/i.test((DRW.cache['9001']||{}).html||''),
    modalOn:m.on, ariaHidden:m.ariaHidden, label:m.label, mode:m.mode, view:m.view,
    mAdv:m.adv, mAd:m.ad, frameSrc:m.frameSrc, activeFrames:m.activeFrames,
    modalIframes:m.iframes, frameTitle:m.frameTitle, bodyLocked:m.bodyLocked,
    htmlOverflow:m.htmlOverflow, bodyOverflow:m.bodyOverflow,
    focusReturned:m.focusReturned, opened:m.opened,
    cur:d.cur, renderCalls:window.__renderCalls, errors:d.errors
  };
}
"""


_PROBE_PLAN_CAST = r"""
(function(){
  var out={};
  try{
    renderTable();
    out.initial=__snap9();
    var tableLinks=function(sel){
      return [].slice.call(document.querySelectorAll('#tbody ' + sel)).map(function(a){
        return {text:(a.textContent||'').trim(), href:a.getAttribute('href'), target:a.getAttribute('target'),
                dataAdv:a.getAttribute('data-adv'), onclick:a.getAttribute('onclick')};
      });
    };
    out.acctAI=tableLinks('a.acct-ai');
    out.acctCast=tableLinks('a.acct-cast');

    openPlan('9001','2001',null);
    out.planOpen=__snap9();
    document.getElementById('drw-cast').click();
    out.planCast=__snap9();
    document.getElementById('drw-ai').click();
    out.planCastToDiag=__snap9();
    document.getElementById('drw-cast').click();
    out.planDiagToCast=__snap9();
    document.getElementById('drw-cast').click();
    out.planCastSecond=__snap9();

    document.getElementById('aiModalClose').click();
    out.closed=__snap9();
    closeDrawer();
    out.closedDrawer=__snap9();
    out.matCallsAfterClose=window.__matCalls.slice();
    openPlan('9001','2001',null);
    out.reopened=__snap9();
    out.matCallsAfterReopen=window.__matCalls.slice();

    document.getElementById('drw-cast').click();
    out.reCast=__snap9();
    openPlan('9002','2001',document.getElementById('plrow-9002'));
    out.plan2=__snap9();
    document.getElementById('drw-cast').click();
    out.plan2Cast=__snap9();
    document.getElementById('drw-ai').click();
    out.plan2Diag=__snap9();
    // 计划诊断中点账户行「起卦」→ 切到当前账户（2002），不串 plan
    document.querySelectorAll('#tbody a.acct-cast')[1].click();
    out.planDiagToAcct2Cast=__snap9();

    closeDrawer();
    out.closedFromAcct=__snap9();
    out.final=__snap9();
    out.opened=window.__opened;
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
"""

_PROBE_ACCOUNT_CAST = r"""
(function(){
  var out={};
  try{
    renderTable();
    out.renderCallsInitial=window.__renderCalls;
    var castLinks=document.querySelectorAll('#tbody a.acct-cast');
    out.castCount=castLinks.length;
    out.castHrefs=[castLinks[0].getAttribute('href'), castLinks[1].getAttribute('href')];
    out.castTargets=[castLinks[0].getAttribute('target'), castLinks[1].getAttribute('target')];
    out.castTexts=[(castLinks[0].textContent||'').trim(), (castLinks[1].textContent||'').trim()];
    out.castDataAdv=[castLinks[0].getAttribute('data-adv'), castLinks[1].getAttribute('data-adv')];
    out.initial=__snap9();

    castLinks[0].click();
    out.acct1Cast=__snap9();
    out.curAfterAcct1=S.cur;
    out.renderCallsAfterAcct1=window.__renderCalls;

    // 账户起卦 → 同账户 AI 诊断（账户行 AI 入口）
    document.querySelectorAll('#tbody a.acct-ai')[0].click();
    out.acct1Diag=__snap9();
    castLinks[0].click();
    out.acct1CastAgain=__snap9();

    castLinks[1].click();
    out.acct2Cast=__snap9();
    out.curAfterAcct2=S.cur;
    out.renderCallsAfterAcct2=window.__renderCalls;

    document.getElementById('plrow-9002').click();
    out.planFromAcctCast=__snap9();
    out.finalErrors=window.__errors.slice();
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
"""

_PROBE_MODIFIER_FALLBACK = r"""
(function(){
  var out={};
  try{
    renderTable();
    openPlan('9001','2001',null);
    out.beforeCtrlPlan=__snap9();
    var rec1={};
    var cast=document.getElementById('drw-cast');
    cast.addEventListener('click', function(e){ rec1.atTarget=e.defaultPrevented; e.preventDefault(); }, {once:true});
    var ev1=new MouseEvent('click',{bubbles:true,cancelable:true,button:0,ctrlKey:true});
    cast.dispatchEvent(ev1);
    out.ctrlPlan={rec:rec1, dispatchPrevented:ev1.defaultPrevented, snap:__snap9()};

    // 中键（button=1）同理
    var rec1b={};
    cast.addEventListener('click', function(e){ rec1b.atTarget=e.defaultPrevented; e.preventDefault(); }, {once:true});
    var ev1b=new MouseEvent('click',{bubbles:true,cancelable:true,button:1});
    cast.dispatchEvent(ev1b);
    out.midPlan={rec:rec1b, snap:__snap9()};

    closeDrawer();
    out.closedBeforeAcct=__snap9();
    var renderBefore=window.__renderCalls;
    var link=document.querySelectorAll('#tbody a.acct-cast')[0];
    var rec2={};
    link.addEventListener('click', function(e){ rec2.atTarget=e.defaultPrevented; e.preventDefault(); }, {once:true});
    var ev2=new MouseEvent('click',{bubbles:true,cancelable:true,button:0,metaKey:true});
    link.dispatchEvent(ev2);
    out.metaAcct={rec:rec2, dispatchPrevented:ev2.defaultPrevented, snap:__snap9(),
                  renderCallsBefore:renderBefore, renderCallsAfter:window.__renderCalls};

    var rec3={};
    link.addEventListener('click', function(e){ rec3.atTarget=e.defaultPrevented; e.preventDefault(); }, {once:true});
    var ev3=new MouseEvent('click',{bubbles:true,cancelable:true,button:1});
    link.dispatchEvent(ev3);
    out.midAcct={rec:rec3, snap:__snap9()};

    var rec4={};
    var aiLink=document.querySelectorAll('#tbody a.acct-ai')[0];
    aiLink.addEventListener('click', function(e){ rec4.atTarget=e.defaultPrevented; e.preventDefault(); }, {once:true});
    var ev4=new MouseEvent('click',{bubbles:true,cancelable:true,button:0,ctrlKey:true});
    aiLink.dispatchEvent(ev4);
    out.ctrlAcctAI={rec:rec4, dispatchPrevented:ev4.defaultPrevented, snap:__snap9()};

    out.opened=window.__opened;
    out.errors=window.__errors.slice();
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
"""


class DrawerCastStateTests(unittest.TestCase):
    def _run(self, probe, tag):
        document = _fixture(_source(), _snap_helpers() + _snap9_helpers() + probe)
        return _render_fixture(document, 1440, tag="r9-" + tag)

    def test_plan_cast_entry_opens_modal_iframe_and_restores_after_close(self):
        r = self._run(_PROBE_PLAN_CAST, "plan")
        self.assertNotIn("__error", r, r.get("__error"))
        i = r["initial"]
        self.assertEqual(i["drawerOn"], False)
        self.assertEqual(i["modalOn"], False)
        self.assertEqual(i["activeFrames"], 0)
        # 两个入口都在：账户行 = AI + 起卦
        self.assertEqual([x["text"] for x in r["acctAI"]], ["AI", "AI"])
        self.assertEqual([x["text"] for x in r["acctCast"]], ["起卦", "起卦"])
        self.assertEqual([x["href"] for x in r["acctAI"]], [
            "/ai?modal=1&autorun=1&module=account&adv=2001",
            "/ai?modal=1&autorun=1&module=account&adv=2002",
        ])
        self.assertEqual([x["href"] for x in r["acctCast"]], [ACCT1_FALLBACK, ACCT2_FALLBACK])
        self.assertEqual([x["target"] for x in r["acctCast"]], [None, None])
        self.assertEqual([x["dataAdv"] for x in r["acctCast"]], ["2001", "2002"])
        self.assertIn("openAcctCast(event,this)", r["acctCast"][0]["onclick"])
        self.assertIn("openAcctAI(event,this)", r["acctAI"][0]["onclick"])

        p = r["planOpen"]
        self.assertEqual(p["drawerOn"], True)
        self.assertEqual(p["modalOn"], False)
        self.assertEqual(p["title"], "计划一")
        self.assertEqual(p["aiHref"], PLAN1_DIAG_HREF)
        self.assertEqual(p["castHref"], PLAN1_FALLBACK)
        self.assertEqual(p["activeFrames"], 0)
        self.assertEqual(p["drawerIframes"], 0)
        self.assertEqual(p["cacheKeys"], [], "首次打开尚未关闭，不应提前写入缓存")

        c = r["planCast"]
        self.assertEqual(c["modalOn"], True)
        self.assertEqual(c["ariaHidden"], "false")
        self.assertEqual(c["mode"], "plan")
        self.assertEqual(c["view"], "cast")
        self.assertEqual(c["mAdv"], "2001")
        self.assertEqual(c["mAd"], "9001")
        self.assertEqual(c["label"], "计划起卦")
        self.assertEqual(c["frameTitle"], "计划起卦")
        self.assertEqual(c["frameSrc"], PLAN1_CAST_SRC)
        self.assertNotIn("autorun", c["frameSrc"], "起卦弹窗绝不能带 autorun")
        self.assertNotIn("embed=1", c["frameSrc"], "弹窗内是完整 /ai 工作台，不是窄 embed")
        self.assertIn("modal=1", c["frameSrc"])
        self.assertIn("view=cast", c["frameSrc"])
        self.assertIn("module=plan", c["frameSrc"])
        self.assertIn("ad_id=9001", c["frameSrc"])
        self.assertEqual(c["modalIframes"], 1)
        self.assertEqual(c["activeFrames"], 1)
        self.assertEqual(c["drawerIframes"], 0, "iframe 不再塞进抽屉体，而是居中宽弹窗")
        self.assertEqual(c["drawerOn"], True, "弹窗打开时背景抽屉保留")
        self.assertEqual(c["title"], "计划一")
        self.assertTrue(c["hasNormal"])
        self.assertEqual(c["bodyLocked"], True)
        self.assertEqual(c["htmlOverflow"], "hidden")
        self.assertEqual(c["opened"], 0, "不得 window.open 新开页面")
        self.assertNotEqual(c["aiDisplay"], "none", "抽屉头「AI 诊断」仍可点，用于切换")
        self.assertEqual(c["aiHref"], PLAN1_DIAG_HREF)
        self.assertEqual(c["castHref"], PLAN1_FALLBACK)
        self.assertEqual(c["cacheKeys"], [], "打开弹窗不得把 iframe/计划 HTML 写进缓存")

        d = r["planCastToDiag"]
        self.assertEqual(d["modalOn"], True)
        self.assertEqual(d["mode"], "plan")
        self.assertEqual(d["view"], "diag")
        self.assertEqual(d["mAdv"], "2001")
        self.assertEqual(d["mAd"], "9001")
        self.assertEqual(d["frameSrc"], PLAN1_DIAG_SRC)
        self.assertEqual(d["frameTitle"], "计划 AI 诊断")
        self.assertEqual(d["label"], "计划 AI 诊断")
        self.assertEqual(d["activeFrames"], 1, "诊断↔起卦切换只保留一个活动 iframe")
        self.assertEqual(d["drawerOn"], True)
        self.assertEqual(d["title"], "计划一")

        k = r["planDiagToCast"]
        self.assertEqual(k["mode"], "plan")
        self.assertEqual(k["view"], "cast")
        self.assertEqual(k["frameSrc"], PLAN1_CAST_SRC)
        self.assertEqual(k["activeFrames"], 1)
        self.assertEqual(k["modalIframes"], 1)

        s = r["planCastSecond"]
        self.assertEqual(s["frameSrc"], PLAN1_CAST_SRC)
        self.assertEqual(s["activeFrames"], 1, "重复点起卦不应叠加 iframe")
        self.assertEqual(s["modalIframes"], 1)

        cl = r["closed"]
        self.assertEqual(cl["modalOn"], False)
        self.assertEqual(cl["ariaHidden"], "true")
        self.assertEqual(cl["activeFrames"], 0)
        self.assertEqual(cl["frameSrc"], "about:blank")
        self.assertEqual(cl["bodyLocked"], False)
        self.assertEqual(cl["htmlOverflow"], "")
        self.assertEqual(cl["drawerOn"], True, "关闭弹窗不关闭背景抽屉")
        self.assertIsNone(cl["mode"])
        self.assertIsNone(cl["view"])
        self.assertEqual(cl["focusReturned"], True, "关闭后焦点回到触发入口")
        self.assertEqual(cl["aiHref"], PLAN1_DIAG_HREF, "关闭后兜底链接保持计划上下文")
        self.assertEqual(cl["castHref"], PLAN1_FALLBACK)
        self.assertFalse(cl["cache9001"] and cl["cache9001"]["hasIframe"])

        cd = r["closedDrawer"]
        self.assertEqual(cd["drawerOn"], False)
        self.assertFalse(cd["cache9001"]["hasIframe"], "iframe HTML 不得进入计划缓存")
        self.assertTrue(cd["cache9001"]["hasNormal"])
        self.assertTrue(cd["cache9001"]["hasMatlist"])

        o = r["reopened"]
        self.assertEqual(o["drawerOn"], True)
        self.assertEqual(o["modalOn"], False)
        self.assertEqual(o["activeFrames"], 0, "重开计划不得贴回 iframe")
        self.assertTrue(o["hasNormal"])
        self.assertTrue(o["hasMatlist"], "关闭重开计划缓存恢复（含素材列表）")
        self.assertEqual(o["title"], "计划一")
        self.assertEqual(o["aiHref"], PLAN1_DIAG_HREF)
        self.assertEqual(o["castHref"], PLAN1_FALLBACK)
        self.assertFalse(o["cache9001"]["hasIframe"])
        self.assertEqual(r["matCallsAfterClose"], ["9001"])
        self.assertEqual(r["matCallsAfterReopen"], ["9001", "9001"], "重开计划应重新加载素材")

        rc = r["reCast"]
        self.assertEqual(rc["frameSrc"], PLAN1_CAST_SRC)
        self.assertEqual(rc["modalOn"], True)
        self.assertEqual(rc["activeFrames"], 1)

        p2 = r["plan2"]
        self.assertEqual(p2["drawerOn"], True)
        self.assertEqual(p2["modalOn"], False, "切计划应关闭起卦弹窗")
        self.assertEqual(p2["activeFrames"], 0, "切计划不得残留 iframe")
        self.assertIsNone(p2["drawerAiMode"])
        self.assertEqual(p2["ad"], "9002")
        self.assertEqual(p2["adv"], "2001")
        self.assertEqual(p2["title"], "计划二")
        self.assertEqual(p2["drawerIframes"], 0)
        self.assertTrue(p2["hasNormal"])
        self.assertEqual(p2["aiHref"], PLAN2_DIAG_HREF)
        self.assertEqual(p2["castHref"], PLAN2_FALLBACK)
        self.assertEqual(p2["cacheKeys"], ["9001"], "计划二尚未关闭，不应提前写入缓存")
        self.assertFalse(p2["cache9001"]["hasIframe"])
        self.assertFalse(p2["cache9001HasIframe"], "iframe 不得被写进计划缓存")

        c2 = r["plan2Cast"]
        self.assertEqual(c2["modalOn"], True)
        self.assertEqual(c2["mode"], "plan")
        self.assertEqual(c2["view"], "cast")
        self.assertEqual(c2["mAd"], "9002")
        self.assertEqual(c2["mAdv"], "2001")
        self.assertEqual(c2["frameSrc"], PLAN2_CAST_SRC, "切计划后再起卦应使用新计划 ctx")
        self.assertIn("ctx_name=%E8%AE%A1%E5%88%92%E4%BA%8C", c2["frameSrc"])
        self.assertNotIn("9001", c2["frameSrc"])
        self.assertNotIn("autorun", c2["frameSrc"])
        self.assertEqual(c2["title"], "计划二")
        self.assertEqual(c2["activeFrames"], 1)
        self.assertIsNone(c2["cache9002"], "打开起卦弹窗不应把计划 HTML 提前写入缓存")

        g2 = r["plan2Diag"]
        self.assertEqual(g2["view"], "diag")
        self.assertEqual(g2["frameSrc"], PLAN2_DIAG_SRC)
        self.assertEqual(g2["label"], "计划 AI 诊断")

        a2 = r["planDiagToAcct2Cast"]
        self.assertEqual(a2["mode"], "account", "计划诊断中点账户起卦 → 固定当前账户 ctx，不串回 plan")
        self.assertEqual(a2["view"], "cast")
        self.assertIsNone(a2["mAd"])
        self.assertEqual(a2["mAdv"], "2002")
        self.assertEqual(a2["label"], "账户起卦")
        self.assertEqual(a2["frameTitle"], "账户起卦")
        self.assertEqual(a2["frameSrc"], ACCT2_CAST_SRC)
        self.assertNotIn("plan", a2["frameSrc"])
        self.assertNotIn("ad_id", a2["frameSrc"])
        self.assertNotIn("9001", a2["frameSrc"])
        self.assertNotIn("9002", a2["frameSrc"])
        self.assertNotIn("autorun", a2["frameSrc"])
        self.assertEqual(a2["activeFrames"], 1)
        self.assertEqual(a2["drawerOn"], True)
        self.assertEqual(a2["title"], "计划二", "账户入口不篡改背景抽屉的计划标题")
        self.assertEqual(a2["cacheKeys"], ["9001"])
        self.assertFalse(a2["cache9001"]["hasIframe"])
        self.assertEqual(a2["opened"], 0)
        self.assertEqual(a2["renderCalls"], 0)
        self.assertEqual(a2["cur"], "all")

        cf = r["closedFromAcct"]
        self.assertEqual(cf["modalOn"], False)
        self.assertEqual(cf["activeFrames"], 0)
        self.assertEqual(cf["drawerOn"], False)
        self.assertFalse(cf["cache9002"]["hasIframe"], "账户 iframe 不得写进计划二缓存")
        self.assertEqual(r["final"]["errors"], [], "不得有未捕获 JS 错误")
        self.assertEqual(r["opened"], 0)

    def test_account_cast_entry_keeps_row_and_switches_context(self):
        r = self._run(_PROBE_ACCOUNT_CAST, "acct")
        self.assertNotIn("__error", r, r.get("__error"))
        self.assertEqual(r["castCount"], 2)
        self.assertEqual(r["castHrefs"], [ACCT1_FALLBACK, ACCT2_FALLBACK])
        self.assertEqual(r["castTargets"], [None, None])
        self.assertEqual(r["castTexts"], ["起卦", "起卦"])
        self.assertEqual(r["castDataAdv"], ["2001", "2002"])
        init = r["initial"]
        self.assertEqual(init["modalOn"], False)
        self.assertEqual(init["drawerOn"], False)
        self.assertEqual(init["activeFrames"], 0)

        a1 = r["acct1Cast"]
        self.assertEqual(a1["modalOn"], True)
        self.assertEqual(a1["mode"], "account")
        self.assertEqual(a1["view"], "cast")
        self.assertIsNone(a1["mAd"])
        self.assertEqual(a1["mAdv"], "2001")
        self.assertEqual(a1["label"], "账户起卦")
        self.assertEqual(a1["frameTitle"], "账户起卦")
        self.assertEqual(a1["frameSrc"], ACCT1_CAST_SRC)
        self.assertNotIn("autorun", a1["frameSrc"])
        self.assertNotIn("ad_id", a1["frameSrc"], "账户上下文不带 ad_id")
        self.assertNotIn("plan", a1["frameSrc"])
        self.assertNotIn("embed=1", a1["frameSrc"])
        self.assertEqual(a1["activeFrames"], 1)
        self.assertEqual(a1["modalIframes"], 1)
        self.assertEqual(a1["drawerOn"], False, "账户起卦不依赖抽屉，弹窗挂在全站顶层")
        self.assertEqual(a1["drawerIframes"], 0)
        self.assertEqual(a1["bodyLocked"], True)
        self.assertEqual(a1["opened"], 0, "不得 window.open 新开页面")
        self.assertEqual(a1["cur"], "all", "点账户起卦不得改变当前账户筛选")
        self.assertEqual(a1["renderCalls"], r["renderCallsInitial"], "点账户起卦不得触发表格重绘")
        self.assertEqual(r["curAfterAcct1"], "all")
        self.assertEqual(r["renderCallsAfterAcct1"], r["renderCallsInitial"])
        self.assertFalse(a1["cache9001"]["hasIframe"] if a1["cache9001"] else False)

        d1 = r["acct1Diag"]
        self.assertEqual(d1["modalOn"], True)
        self.assertEqual(d1["mode"], "account")
        self.assertEqual(d1["view"], "diag")
        self.assertEqual(d1["mAdv"], "2001")
        self.assertIsNone(d1["mAd"])
        self.assertEqual(d1["frameSrc"], ACCT1_DIAG_SRC)
        self.assertEqual(d1["frameTitle"], "账户 AI 诊断")
        self.assertEqual(d1["label"], "账户 AI 诊断")
        self.assertEqual(d1["activeFrames"], 1)
        self.assertEqual(d1["drawerOn"], False)
        self.assertEqual(d1["opened"], 0)

        back = r["acct1CastAgain"]
        self.assertEqual(back["view"], "cast")
        self.assertEqual(back["frameSrc"], ACCT1_CAST_SRC)
        self.assertEqual(back["activeFrames"], 1)

        a2 = r["acct2Cast"]
        self.assertEqual(a2["modalOn"], True)
        self.assertEqual(a2["mode"], "account")
        self.assertEqual(a2["view"], "cast")
        self.assertEqual(a2["mAdv"], "2002")
        self.assertIsNone(a2["mAd"])
        self.assertEqual(a2["label"], "账户起卦")
        self.assertEqual(a2["frameSrc"], ACCT2_CAST_SRC)
        self.assertNotIn("2001", a2["frameSrc"])
        self.assertNotIn("plan", a2["frameSrc"])
        self.assertNotIn("autorun", a2["frameSrc"])
        self.assertEqual(a2["activeFrames"], 1)
        self.assertEqual(a2["drawerOn"], False)
        self.assertEqual(r["curAfterAcct2"], "all")
        self.assertEqual(r["renderCallsAfterAcct2"], r["renderCallsInitial"])

        p = r["planFromAcctCast"]
        self.assertEqual(p["drawerOn"], True)
        self.assertEqual(p["modalOn"], False, "从账户起卦切计划应关闭弹窗")
        self.assertEqual(p["activeFrames"], 0, "切计划不得残留 iframe")
        self.assertEqual(p["frameSrc"], "about:blank")
        self.assertIsNone(p["mode"])
        self.assertEqual(p["ad"], "9002")
        self.assertEqual(p["adv"], "2001")
        self.assertEqual(p["title"], "计划二")
        self.assertEqual(p["drawerIframes"], 0)
        self.assertTrue(p["hasNormal"])
        self.assertEqual(p["aiHref"], PLAN2_DIAG_HREF)
        self.assertEqual(p["castHref"], PLAN2_FALLBACK, "切回计划后起卦链接恢复为计划 ctx")
        self.assertEqual(p["opened"], 0)
        self.assertEqual(p["cacheKeys"], [], "账户起卦弹窗不得写入计划缓存")
        self.assertEqual(r["finalErrors"], [])

    def test_modifier_clicks_keep_normal_link_fallback(self):
        r = self._run(_PROBE_MODIFIER_FALLBACK, "mod")
        self.assertNotIn("__error", r, r.get("__error"))
        b = r["beforeCtrlPlan"]
        self.assertEqual(b["drawerOn"], True)
        self.assertEqual(b["modalOn"], False)
        self.assertEqual(b["activeFrames"], 0)

        c = r["ctrlPlan"]
        self.assertIs(c["rec"]["atTarget"], False, "Cmd/Ctrl 点击不得 preventDefault，应保留普通链接兜底")
        s = c["snap"]
        self.assertEqual(s["modalOn"], False, "修饰键点击不得打开起卦弹窗")
        self.assertIsNone(s["mode"])
        self.assertIsNone(s["view"])
        self.assertEqual(s["activeFrames"], 0)
        self.assertTrue(s["drawerOn"])
        self.assertTrue(s["hasNormal"])
        self.assertEqual(s["title"], "计划一")
        self.assertEqual(s["opened"], 0)

        m = r["midPlan"]
        self.assertIs(m["rec"]["atTarget"], False, "中键点击不得 preventDefault")
        self.assertEqual(m["snap"]["modalOn"], False)
        self.assertEqual(m["snap"]["activeFrames"], 0)
        self.assertEqual(m["snap"]["opened"], 0)

        self.assertEqual(r["closedBeforeAcct"]["drawerOn"], False)
        self.assertEqual(r["closedBeforeAcct"]["modalOn"], False)

        a = r["metaAcct"]
        self.assertIs(a["rec"]["atTarget"], False, "Cmd 点击账户起卦不得 preventDefault")
        self.assertIs(a["dispatchPrevented"], True)
        sa = a["snap"]
        self.assertEqual(sa["drawerOn"], False, "修饰键点击账户起卦不得打开抽屉")
        self.assertEqual(sa["modalOn"], False, "修饰键点击账户起卦不得打开弹窗")
        self.assertIsNone(sa["mode"])
        self.assertIsNone(sa["view"])
        self.assertEqual(sa["activeFrames"], 0)
        self.assertEqual(sa["cur"], "all")
        self.assertEqual(a["renderCallsAfter"], a["renderCallsBefore"], "修饰键点击不得触发行选择/重绘")
        self.assertEqual(sa["opened"], 0)

        m2 = r["midAcct"]
        self.assertIs(m2["rec"]["atTarget"], False, "中键点击账户起卦不得 preventDefault")
        self.assertEqual(m2["snap"]["drawerOn"], False)
        self.assertEqual(m2["snap"]["modalOn"], False)
        self.assertEqual(m2["snap"]["activeFrames"], 0)

        ai = r["ctrlAcctAI"]
        self.assertIs(ai["rec"]["atTarget"], False, "Ctrl 点击账户 AI 不得 preventDefault")
        self.assertEqual(ai["snap"]["modalOn"], False, "修饰键点击账户 AI 不得打开弹窗")
        self.assertEqual(ai["snap"]["activeFrames"], 0)
        self.assertEqual(r["opened"], 0)
        self.assertEqual(r["errors"], [])


# ══════════════════════════════════════════════════════════════════════════════
# 三、真实浏览器：真实 ai.html / ai.js / ai.css + 127.0.0.1 临时 mock 服务
# ══════════════════════════════════════════════════════════════════════════════
_LY_FOURS = [7, 8, 7, 8, 7, 8]


def _rec(kind, question, subject=None, rid=None):
    if kind == "liuyao":
        rec = {
            "id": rid or "rec-ly-1", "kind": "liuyao", "question": question,
            "created_at": "2026-12-27T12:00:00", "ai_status": "off",
            "artifact": {
                "kind": "liuyao",
                "display": {"title": "测试卦", "sections": []},
                "canonical": {
                    "lines": [{"position": i + 1, "four": f} for i, f in enumerate(_LY_FOURS)],
                    "ben_name": "乾",
                    "ben_gua": {"lines": [], "name": "乾"},
                },
            },
        }
    else:
        rec = {
            "id": rid or "rec-qm-1", "kind": "qimen", "question": question,
            "created_at": "2026-12-27T12:00:00", "ai_status": "off",
            "artifact": {
                "kind": "qimen",
                "display": {"title": "测试局", "sections": []},
                "canonical": {},
            },
        }
    if subject is not None:
        rec["subject"] = subject
    return rec


_HISTORY = [
    _rec("liuyao", "计划起卦的问题", {"module": "plan", "adv": 2001, "ad_id": 9001}, rid="rec-ly-1"),
    _rec("qimen", "账户起卦的问题", {"module": "account", "adv": 2002}, rid="rec-qm-1"),
    _rec("liuyao", "无上下文的问题", None, rid="rec-ly-2"),
    {
        "id": "h-plan-diag", "kind": "plan", "question": "计划诊断的问题",
        "created_at": "2026-12-27T12:00:00", "ai_status": "off",
        "subject": {"module": "plan", "adv": 2001, "ad_id": 9001},
        "artifact": {"kind": "plan", "display": {"title": "计划诊断", "sections": []}, "canonical": {}},
    },
]


def _mock_settings():
    # 故意把 plan 模块设为 enabled + configured：若起卦 URL 误带 autorun=1，
    # maybeEmbedAuto 会立刻 POST /api/ai/interpret，被「打开页面零 POST」断言抓到。
    return {
        "ok": True,
        "user": {"name": "测试用户", "is_primary": False},
        "settings": {
            "configured": True,
            "source": "own",
            "has_key": True,
            "modules": {
                "liuyao": {"enabled": True, "auto": False},
                "qimen": {"enabled": True, "auto": False},
                "plan": {"enabled": True, "auto": False},
                "account": {"enabled": True, "auto": False},
            },
        },
    }


class _MockAiState(object):
    def __init__(self):
        self.posts = []
        self.gets = []
        self.lock = threading.Lock()

    def add_post(self, path, body, headers):
        with self.lock:
            self.posts.append({"path": path, "body": body, "csrf": headers.get("X-QC-CSRF")})

    def add_get(self, path):
        with self.lock:
            self.gets.append(path)

    def snapshot(self):
        with self.lock:
            return list(self.posts)

    def paths(self):
        return [p["path"] for p in self.snapshot()]


def _make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 静默
            pass

        def _send(self, code, ctype, body):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False))

        def do_GET(self):
            u = urlparse(self.path)
            path = u.path
            state.add_get(self.path)
            if path in ("/ai", "/ai/"):
                return self._send(200, "text/html; charset=utf-8", (WEB / "ai.html").read_text(encoding="utf-8"))
            if path == "/ai.js":
                return self._send(200, "application/javascript; charset=utf-8", (WEB / "ai.js").read_text(encoding="utf-8"))
            if path == "/ai.css":
                return self._send(200, "text/css; charset=utf-8", (WEB / "ai.css").read_text(encoding="utf-8"))
            if path == "/logo.png":
                return self._send(204, "image/png", b"")
            if path == "/favicon.ico":
                return self._send(204, "image/x-icon", b"")
            if path == "/api/ai/settings":
                return self._json(_mock_settings())
            if path == "/api/ai/history":
                qs = parse_qs(u.query)
                kind = (qs.get("kind") or ["all"])[0]
                rows = [x for x in _HISTORY if kind in ("", "all") or x.get("kind") == kind]
                return self._json({"ok": True, "records": rows, "has_more": False})
            return self._json({"error": {"code": "not_found", "message": "mock 未实现: " + path}}, 404)

        def do_POST(self):
            u = urlparse(self.path)
            path = u.path
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n).decode("utf-8") if n else ""
            try:
                body = json.loads(raw) if raw else None
            except ValueError:
                body = {"__raw": raw}
            state.add_post(path, body, self.headers)
            if path == "/api/divination/liuyao/cast":
                count = (body or {}).get("count", 6)
                lines = [
                    {"position": i + 1, "coins": [1, 2, 2], "backs": 1, "four": _LY_FOURS[i]}
                    for i in range(min(int(count), 6))
                ]
                return self._json({"ok": True, "lines": lines})
            if path == "/api/divination/liuyao":
                return self._json({"ok": True, "record": _rec("liuyao", (body or {}).get("question", ""))})
            if path == "/api/divination/qimen":
                return self._json({"ok": True, "record": _rec("qimen", (body or {}).get("question", ""))})
            if path == "/api/ai/interpret":
                rec = _rec("plan", "", (body or {}).get("target"))
                rec["ai_status"] = "ok"
                rec["ai"] = {"status": "ok", "narrative": "测试诊断"}
                return self._json({"ok": True, "record": rec})
            return self._json({"error": {"code": "not_found", "message": "mock 未实现: " + path}}, 404)

    return Handler


class _MockAiServer(object):
    def __init__(self):
        self.state = _MockAiState()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.port

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()


def _wait_until(fn, timeout=10.0, interval=0.08, msg="等待超时"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = fn()
        except Exception as exc:  # 页面切换中读取失败可重试
            last = None
            err = exc
        else:
            if last:
                return last
        time.sleep(interval)
    raise AssertionError("%s（最后结果: %r）" % (msg, last))


def _goto(chrome, url, ready_js=None, timeout=20):
    chrome.events.clear()
    chrome.call("Emulation.setDeviceMetricsOverride", {
        "width": 1440, "height": 1000, "deviceScaleFactor": 1, "mobile": False,
    })
    chrome.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
    chrome.call("Page.navigate", {"url": url})
    chrome.wait("Page.loadEventFired", timeout=timeout)
    _wait_until(
        lambda: chrome.eval("document.readyState === 'complete' && !!document.getElementById('lyQ')"),
        timeout=timeout, msg="页面未加载完成: " + url,
    )
    if ready_js:
        _wait_until(lambda: chrome.eval(ready_js), timeout=timeout, msg="页面条件未满足: " + ready_js)
    time.sleep(0.15)


def _evalj(chrome, expr):
    raw = chrome.eval("JSON.stringify(" + expr + ")")
    if raw is None:
        raise AssertionError("页面表达式返回 undefined: %s" % expr[:120])
    return json.loads(raw)


class _AiPageBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_ai_drawer_r8 import _get_browser
        cls.server = _MockAiServer().start()
        cls.addClassCleanup(cls.server.stop)
        cls.chrome = _get_browser()

    def setUp(self):
        self.server.state.posts = []
        self.server.state.gets = []

    def _posts(self, path=None):
        posts = self.server.state.snapshot()
        if path:
            posts = [p for p in posts if p["path"] == path]
        return posts

    def _wait_post(self, path, count=1, timeout=12.0):
        return _wait_until(
            lambda: self._posts(path) if len(self._posts(path)) >= count else None,
            timeout=timeout, msg="等待 POST %s ×%d 超时（已有 %r）" % (path, count, self.server.state.paths()),
        )


class AiPageEmbedCastBrowserTests(_AiPageBase):
    def test_plan_embed_cast_shows_compact_cast_prefills_and_posts_plan_context(self):
        chrome = self.chrome
        base = self.server.base
        url = base + "/ai?" + urlencode({
            "embed": "1", "view": "cast", "module": "plan", "adv": "2001", "ad_id": "9001",
            "ctx_name": "计划一", "ctx_acct": "账户甲",
        })
        _goto(chrome, url)
        time.sleep(0.6)  # 等 loadSettings 完成；若误带 autorun 此时会自动 POST

        pre = _evalj(chrome, r'''(function(){
          var cs=function(sel){var el=document.querySelector(sel);return el?getComputedStyle(el).display:null;};
          var sw=document.querySelectorAll('#castSwitch .seg-btn');
          return {
            bodyClass: document.body.className,
            dataTab: document.body.getAttribute('data-tab'),
            tabsDisplay: cs('#tabs'),
            diagDisplay: cs('#sec-diag'),
            recDisplay: cs('#sec-records'),
            setDisplay: cs('#sec-settings'),
            lyDisplay: cs('#sec-liuyao'),
            qmDisplay: cs('#sec-qimen'),
            castBarHidden: document.getElementById('castCtxBar').hidden,
            castBarHeight: document.getElementById('castCtxBar').getBoundingClientRect().height,
            kind: document.getElementById('castCtxKind').textContent,
            title: document.getElementById('castCtxTitle').textContent,
            sub: document.getElementById('castCtxSub').textContent,
            switchHidden: document.getElementById('castSwitch').hidden,
            switchButtons: [].map.call(sw, function(b){return {t:b.textContent.trim(), cast:b.getAttribute('data-cast'), on:b.classList.contains('on'), selected:b.getAttribute('aria-selected')};}),
            lyQ: document.getElementById('lyQ').value,
            qmQ: document.getElementById('qmQ').value,
            embedBar: (document.getElementById('embedBar')||{}).hidden
          };
        })()''')
        self.assertIn("embed", pre["bodyClass"].split())
        self.assertIn("cast-embed", pre["bodyClass"].split())
        self.assertEqual(pre["dataTab"], "liuyao")
        self.assertEqual(pre["tabsDisplay"], "none", "embed cast 不暴露诊断/记录/设置页签")
        self.assertEqual(pre["diagDisplay"], "none")
        self.assertEqual(pre["recDisplay"], "none")
        self.assertEqual(pre["setDisplay"], "none")
        self.assertNotEqual(pre["lyDisplay"], "none")
        self.assertEqual(pre["qmDisplay"], "none")
        self.assertEqual(pre["castBarHidden"], False, "应显示上下文条")
        self.assertGreater(pre["castBarHeight"], 0)
        self.assertEqual(pre["kind"], "计划起卦")
        self.assertEqual(pre["title"], "计划一 · 计划 9001")
        self.assertEqual(pre["sub"], "账户甲 · 账户 2001 · 起卦记录归入该计划上下文（只读）")
        self.assertEqual(pre["switchHidden"], False)
        self.assertEqual([b["t"] for b in pre["switchButtons"]], ["六爻", "奇门"])
        self.assertEqual([b["cast"] for b in pre["switchButtons"]], ["liuyao", "qimen"])
        self.assertEqual([b["on"] for b in pre["switchButtons"]], [True, False])
        self.assertEqual([b["selected"] for b in pre["switchButtons"]], ["true", "false"])
        self.assertEqual(pre["lyQ"], "计划一 / 账户甲 今天投放要注意什么？", "六爻问事应预填计划上下文")
        self.assertEqual(pre["qmQ"], "计划一 / 账户甲 今天投放要注意什么？", "奇门问事同样预填（空值才填）")
        self.assertEqual(self.server.state.snapshot(), [], "打开起卦 iframe 不得自动起卦/诊断/POST（零 POST）")
        self.assertEqual(self.server.state.gets.count("/api/ai/interpret"), 0)

        # 切到奇门：只显示奇门面板，紧凑切换按钮状态跟随；不产生 POST
        _evalj(chrome, "(function(){document.querySelector('#castSwitch [data-cast=\"qimen\"]').click(); return true;})()")
        sw = _evalj(chrome, r'''(function(){
          var cs=function(sel){var el=document.querySelector(sel);return el?getComputedStyle(el).display:null;};
          var btns=document.querySelectorAll('#castSwitch .seg-btn');
          return {dataTab:document.body.getAttribute('data-tab'), lyDisplay:cs('#sec-liuyao'), qmDisplay:cs('#sec-qimen'),
                  on:[btns[0].classList.contains('on'), btns[1].classList.contains('on')],
                  sel:[btns[0].getAttribute('aria-selected'), btns[1].getAttribute('aria-selected')],
                  qmQ:document.getElementById('qmQ').value, lyQ:document.getElementById('lyQ').value,
                  barHidden:document.getElementById('castCtxBar').hidden};
        })()''')
        self.assertEqual(sw["dataTab"], "qimen")
        self.assertEqual(sw["lyDisplay"], "none")
        self.assertNotEqual(sw["qmDisplay"], "none", "奇门面板应可见")
        self.assertEqual(sw["on"], [False, True])
        self.assertEqual(sw["sel"], ["false", "true"])
        self.assertEqual(sw["qmQ"], "计划一 / 账户甲 今天投放要注意什么？")
        self.assertEqual(sw["lyQ"], "计划一 / 账户甲 今天投放要注意什么？")
        self.assertEqual(sw["barHidden"], False)
        self.assertEqual(self.server.state.snapshot(), [], "切换六爻/奇门不得产生 POST")

        # 奇门起局：POST 带 plan context
        _evalj(chrome, "(function(){document.getElementById('qmGo').click(); return true;})()")
        qm_posts = self._wait_post("/api/divination/qimen", 1)
        body = qm_posts[0]["body"]
        # id 保留字符串（不转 Number），避免 19 位 id 丢精度；与后端契约（接受纯数字字符串）一致
        self.assertEqual(body.get("context"), {"module": "plan", "adv": "2001", "ad_id": "9001"}, "奇门 POST context 必须精确为 plan{module,adv,ad_id}（id 为字符串）")
        self.assertIsInstance(body["context"]["adv"], str)
        self.assertIsInstance(body["context"]["ad_id"], str)
        self.assertEqual(set(body.keys()), {"question", "local_datetime", "context", "ju_method"})
        self.assertEqual(body["ju_method"], "chai_bu", "奇门未改定局法时默认必须拆补法（chai_bu）")
        self.assertEqual(body["question"], "计划一 / 账户甲 今天投放要注意什么？")
        self.assertIsInstance(body["local_datetime"], str)
        _wait_until(
            lambda: chrome.eval("(document.getElementById('qmResult')||{}).textContent.trim().length > 0"),
            timeout=8, msg="奇门结果未渲染",
        )

        # 切回六爻并起卦：先 cast 再提交记录，记录 POST 带 plan context
        _evalj(chrome, "(function(){document.querySelector('#castSwitch [data-cast=\"liuyao\"]').click(); return true;})()")
        _evalj(chrome, "(function(){document.getElementById('lyGo').click(); return true;})()")
        rec_posts = self._wait_post("/api/divination/liuyao", 1, timeout=15.0)
        cast_posts = self._posts("/api/divination/liuyao/cast")
        self.assertEqual(len(cast_posts), 1, "自动起卦只应调用一次 cast 接口")
        self.assertEqual(cast_posts[0]["body"], {"count": 6}, "抽爻接口不带 context/question")
        body = rec_posts[0]["body"]
        self.assertEqual(set(body.keys()), {"question", "method", "lines", "context"})
        self.assertEqual(body["question"], "计划一 / 账户甲 今天投放要注意什么？")
        self.assertEqual(body["method"], "auto")
        self.assertEqual(len(body["lines"]), 6)
        self.assertEqual(body["context"], {"module": "plan", "adv": "2001", "ad_id": "9001"}, "六爻 POST context 必须精确为 plan{module,adv,ad_id}（id 为字符串）")
        self.assertEqual([p["path"] for p in self.server.state.snapshot()].count("/api/divination/qimen"), 1)
        self.assertEqual([p["path"] for p in self.server.state.snapshot()].count("/api/divination/liuyao"), 1)
        _wait_until(
            lambda: chrome.eval("(document.getElementById('lyResult')||{}).textContent.trim().length > 0"),
            timeout=8, msg="六爻结果未渲染",
        )
        time.sleep(0.25)
        # 不自动 interpret（settings.auto=false，且 URL 无 autorun）
        self.assertEqual(self._posts("/api/ai/interpret"), [], "起卦后不得自动触发 AI interpret")
        self.assertEqual(self._posts("/api/ai/diagnose"), [])
        self.assertEqual(self._posts() and sorted(p["path"] for p in self._posts()),
                         ["/api/divination/liuyao", "/api/divination/liuyao/cast", "/api/divination/qimen"])
        rendered = _evalj(chrome, r'''(function(){
          return {ly:document.getElementById('lyResult').textContent.trim().length,
                  qm:document.getElementById('qmResult').textContent.trim().length,
                  lyAI:document.getElementById('lyAI').textContent.trim().length,
                  qmAI:document.getElementById('qmAI').textContent.trim().length,
                  tab:document.body.getAttribute('data-tab'),
                  castBar:document.getElementById('castCtxBar').hidden};
        })()''')
        self.assertGreater(rendered["ly"], 0)
        self.assertGreater(rendered["qm"], 0)
        self.assertEqual(rendered["castBar"], False, "结果渲染后上下文条仍在")

    def test_account_embed_cast_prefills_and_posts_account_context(self):
        chrome = self.chrome
        base = self.server.base
        url = base + "/ai?" + urlencode({
            "embed": "1", "view": "cast", "module": "account", "adv": "2002", "ctx_acct": "账户乙",
        })
        _goto(chrome, url)
        time.sleep(0.6)
        pre = _evalj(chrome, r'''(function(){
          var sw=document.querySelectorAll('#castSwitch .seg-btn');
          return {
            bodyClass: document.body.className,
            kind: document.getElementById('castCtxKind').textContent,
            title: document.getElementById('castCtxTitle').textContent,
            sub: document.getElementById('castCtxSub').textContent,
            barHidden: document.getElementById('castCtxBar').hidden,
            switchHidden: document.getElementById('castSwitch').hidden,
            switchButtons: [].map.call(sw, function(b){return b.getAttribute('data-cast');}),
            lyQ: document.getElementById('lyQ').value,
            qmQ: document.getElementById('qmQ').value,
            tabsDisplay: getComputedStyle(document.getElementById('tabs')).display,
            diagDisplay: getComputedStyle(document.getElementById('sec-diag')).display,
            recDisplay: getComputedStyle(document.getElementById('sec-records')).display,
            setDisplay: getComputedStyle(document.getElementById('sec-settings')).display,
            dataTab: document.body.getAttribute('data-tab')
          };
        })()''')
        self.assertIn("embed", pre["bodyClass"].split())
        self.assertIn("cast-embed", pre["bodyClass"].split())
        self.assertEqual(pre["kind"], "账户起卦")
        self.assertEqual(pre["title"], "账户乙 · 账户 2002")
        self.assertEqual(pre["sub"], "起卦记录归入该账户上下文（只读）")
        self.assertEqual(pre["barHidden"], False)
        self.assertEqual(pre["switchHidden"], False)
        self.assertEqual(pre["switchButtons"], ["liuyao", "qimen"])
        self.assertEqual(pre["lyQ"], "账户乙 今天投放要注意什么？")
        self.assertEqual(pre["qmQ"], "账户乙 今天投放要注意什么？")
        self.assertNotIn("计划", pre["lyQ"])
        self.assertEqual(pre["tabsDisplay"], "none")
        self.assertEqual(pre["diagDisplay"], "none")
        self.assertEqual(pre["recDisplay"], "none")
        self.assertEqual(pre["setDisplay"], "none")
        self.assertEqual(pre["dataTab"], "liuyao")
        self.assertEqual(self.server.state.snapshot(), [], "账户起卦打开时同样零 POST")
        self.assertEqual(self._posts("/api/ai/interpret"), [], "无 autorun：不得自动诊断")

        # 奇门：account context 只有 {module,adv}，无 ad_id
        _evalj(chrome, "(function(){document.querySelector('#castSwitch [data-cast=\"qimen\"]').click(); document.getElementById('qmGo').click(); return true;})()")
        qm_posts = self._wait_post("/api/divination/qimen", 1)
        qbody = qm_posts[0]["body"]
        self.assertEqual(qbody.get("context"), {"module": "account", "adv": "2002"})
        self.assertIsInstance(qbody["context"]["adv"], str)
        self.assertNotIn("ad_id", qbody["context"])
        self.assertEqual(set(qbody["context"].keys()), {"module", "adv"})
        self.assertEqual(qbody["question"], "账户乙 今天投放要注意什么？")
        self.assertEqual(set(qbody.keys()), {"question", "local_datetime", "context", "ju_method"})
        self.assertEqual(qbody["ju_method"], "chai_bu", "奇门未改定局法时默认必须拆补法（chai_bu）")
        _wait_until(
            lambda: chrome.eval("(document.getElementById('qmResult')||{}).textContent.trim().length > 0"),
            timeout=8, msg="奇门结果未渲染",
        )

        # 六爻：自动起卦 + 记录 POST 均带 account context
        _evalj(chrome, "(function(){document.querySelector('#castSwitch [data-cast=\"liuyao\"]').click(); document.getElementById('lyGo').click(); return true;})()")
        rec_posts = self._wait_post("/api/divination/liuyao", 1, timeout=15.0)
        body = rec_posts[0]["body"]
        self.assertEqual(body.get("context"), {"module": "account", "adv": "2002"}, "六爻 POST context 必须精确为 account{module,adv}（id 为字符串）")
        self.assertNotIn("ad_id", body["context"])
        self.assertEqual(set(body.keys()), {"question", "method", "lines", "context"})
        self.assertEqual(body["question"], "账户乙 今天投放要注意什么？")
        self.assertEqual(body["method"], "auto")
        cast_posts = self._posts("/api/divination/liuyao/cast")
        self.assertEqual(len(cast_posts), 1)
        self.assertEqual(cast_posts[0]["body"], {"count": 6})
        _wait_until(
            lambda: chrome.eval("(document.getElementById('lyResult')||{}).textContent.trim().length > 0"),
            timeout=8, msg="六爻结果未渲染",
        )
        time.sleep(0.25)
        self.assertEqual(self._posts("/api/ai/interpret"), [], "账户起卦不得自动 interpret")
        self.assertEqual(sorted(self.server.state.paths()),
                         ["/api/divination/liuyao", "/api/divination/liuyao/cast", "/api/divination/qimen"])

    def test_cast_preserves_large_ids_without_precision_loss(self):
        # 19 位 adv / 17 位 ad_id 都 > 2^53-1：JS Number 会舍入，context 的 id 必须保持字符串原样。
        # 特别取一个「若转 Number 会被舍入成不同值」的 id：90000000000000001 → 90000000000000002。
        chrome = self.chrome
        base = self.server.base
        big_adv = "9000000000000000003"
        big_ad = "90000000000000001"
        self.assertNotEqual(int(float(big_ad)), int(big_ad), "前提：该 ad_id 转 JS Number 会丢精度")
        url = base + "/ai?" + urlencode({
            "embed": "1", "view": "cast", "module": "plan", "adv": big_adv, "ad_id": big_ad,
            "ctx_name": "大ID计划", "ctx_acct": "大ID账户",
        })
        _goto(chrome, url)
        time.sleep(0.6)
        pre = _evalj(chrome, r'''(function(){
          return {kind:document.getElementById('castCtxKind').textContent,
                  title:document.getElementById('castCtxTitle').textContent,
                  barHidden:document.getElementById('castCtxBar').hidden,
                  lyQ:document.getElementById('lyQ').value, qmQ:document.getElementById('qmQ').value};
        })()''')
        self.assertEqual(pre["barHidden"], False)
        self.assertEqual(pre["kind"], "计划起卦")
        self.assertEqual(pre["title"], "大ID计划 · 计划 " + big_ad)
        self.assertEqual(pre["lyQ"], "大ID计划 / 大ID账户 今天投放要注意什么？")
        self.assertEqual(pre["qmQ"], "大ID计划 / 大ID账户 今天投放要注意什么？")
        self.assertEqual(self.server.state.snapshot(), [], "打开超大 id 计划起卦 iframe 不得自动 POST")

        # 奇门：context 字符串精确
        _evalj(chrome, "(function(){document.querySelector('#castSwitch [data-cast=\"qimen\"]').click(); document.getElementById('qmGo').click(); return true;})()")
        qm_posts = self._wait_post("/api/divination/qimen", 1)
        qctx = qm_posts[0]["body"].get("context")
        self.assertEqual(qctx, {"module": "plan", "adv": big_adv, "ad_id": big_ad}, "奇门 POST context 的超大 adv/ad_id 必须字符串精确、不丢精度")
        self.assertEqual(qctx["ad_id"], "90000000000000001")
        self.assertEqual(qctx["adv"], "9000000000000000003")
        self.assertIsInstance(qctx["ad_id"], str)
        self.assertIsInstance(qctx["adv"], str)
        _wait_until(
            lambda: chrome.eval("(document.getElementById('qmResult')||{}).textContent.trim().length > 0"),
            timeout=8, msg="奇门结果未渲染",
        )

        # 六爻：记录 POST 的 context 同样精确
        _evalj(chrome, "(function(){document.querySelector('#castSwitch [data-cast=\"liuyao\"]').click(); document.getElementById('lyGo').click(); return true;})()")
        rec_posts = self._wait_post("/api/divination/liuyao", 1, timeout=15.0)
        lctx = rec_posts[0]["body"].get("context")
        self.assertEqual(lctx, {"module": "plan", "adv": big_adv, "ad_id": big_ad}, "六爻 POST context 的超大 adv/ad_id 必须字符串精确、不丢精度")
        self.assertEqual(lctx["ad_id"], "90000000000000001")
        self.assertEqual(lctx["adv"], "9000000000000000003")
        self.assertEqual(self._posts("/api/divination/liuyao/cast")[0]["body"], {"count": 6})
        _wait_until(
            lambda: chrome.eval("(document.getElementById('lyResult')||{}).textContent.trim().length > 0"),
            timeout=8, msg="六爻结果未渲染",
        )
        time.sleep(0.2)
        self.assertEqual(self._posts("/api/ai/interpret"), [], "超大 id 起卦不得自动 interpret")

        # 账户：超大 adv 字符串精确，且不出现 ad_id
        self.server.state.posts = []
        aurl = base + "/ai?" + urlencode({
            "embed": "1", "view": "cast", "module": "account", "adv": big_adv, "ctx_acct": "大ID账户",
        })
        _goto(chrome, aurl)
        time.sleep(0.6)
        apre = _evalj(chrome, r'''(function(){
          return {title:document.getElementById('castCtxTitle').textContent,
                  qmQ:document.getElementById('qmQ').value,
                  barHidden:document.getElementById('castCtxBar').hidden};
        })()''')
        self.assertEqual(apre["title"], "大ID账户 · 账户 " + big_adv)
        self.assertEqual(apre["qmQ"], "大ID账户 今天投放要注意什么？")
        self.assertEqual(self.server.state.snapshot(), [], "打开超大 id 账户起卦 iframe 不得自动 POST")
        _evalj(chrome, "(function(){document.querySelector('#castSwitch [data-cast=\"qimen\"]').click(); document.getElementById('qmGo').click(); return true;})()")
        aq = self._wait_post("/api/divination/qimen", 1)[0]["body"].get("context")
        self.assertEqual(aq, {"module": "account", "adv": big_adv})
        self.assertNotIn("ad_id", aq)

    def test_plan_diag_modal_preserves_19_digit_ad_id_in_interpret_target(self):
        # R15 根因回归：直播计划 ad_id 是 19 位（超 JS 安全整数），诊断 POST target 必须用
        # 纯数字字符串原样发送；旧实现 Number(ad_id) 会把 ...7123 舍入成 ...7040 → 后端 not_found。
        chrome = self.chrome
        base = self.server.base
        big_adv = "9000000000000000003"
        big_ad = "9000000000000000004"
        self.assertNotEqual(int(float(big_ad)), int(big_ad), "前提：19 位 ad_id 转 JS Number 会丢精度")
        self.assertNotEqual(int(float(big_adv)), int(big_adv), "前提：19 位 adv 转 JS Number 会丢精度")
        _goto(chrome, base + "/ai?" + urlencode({
            "modal": "1", "autorun": "1", "module": "plan", "adv": big_adv, "ad_id": big_ad,
        }))
        interp = self._wait_post("/api/ai/interpret", 1, timeout=12.0)
        body = interp[0]["body"]
        self.assertEqual(body.get("module"), "plan")
        self.assertEqual(
            body.get("target"),
            {"adv": big_adv, "ad_id": big_ad},
            "modal 自动诊断 POST target 的 19 位 adv/ad_id 必须字符串精确、不丢精度",
        )
        self.assertIsInstance(body["target"]["ad_id"], str)
        self.assertIsInstance(body["target"]["adv"], str)
        time.sleep(0.4)
        self.assertEqual(self._posts("/api/ai/interpret"), interp, "autorun 自动诊断只调用一次")
        self.assertEqual(
            [p["path"] for p in self._posts() if p["path"].startswith("/api/divination/")],
            [],
            "诊断弹窗不得自动起卦",
        )

        # 账户诊断：19 位 adv 字符串精确，且 target 不带 ad_id
        self.server.state.posts = []
        _goto(chrome, base + "/ai?" + urlencode({
            "modal": "1", "autorun": "1", "module": "account", "adv": big_adv,
        }))
        ainterp = self._wait_post("/api/ai/interpret", 1, timeout=12.0)
        abody = ainterp[0]["body"]
        self.assertEqual(abody.get("module"), "account")
        self.assertEqual(abody.get("target"), {"adv": big_adv}, "账户诊断 target 的 19 位 adv 必须字符串精确")
        self.assertIsInstance(abody["target"]["adv"], str)
        self.assertNotIn("ad_id", abody["target"])

    def test_old_diag_embed_unchanged_and_non_embed_cast_prefills(self):
        chrome = self.chrome
        base = self.server.base

        # 1) 旧诊断 embed（无 view/无 context）：布局/预填/上下文条都不变
        _goto(chrome, base + "/ai?" + urlencode({"embed": "1", "module": "plan", "adv": "2001", "ad_id": "9001"}))
        time.sleep(0.4)
        old = _evalj(chrome, r'''(function(){
          var cs=function(sel){var el=document.querySelector(sel);return el?getComputedStyle(el).display:null;};
          return {bodyClass:document.body.className, dataTab:document.body.getAttribute('data-tab'),
                  diagDisplay:cs('#sec-diag'), lyDisplay:cs('#sec-liuyao'), tabsDisplay:cs('#tabs'),
                  barHidden:document.getElementById('castCtxBar').hidden,
                  switchHidden:document.getElementById('castSwitch').hidden,
                  lyQ:document.getElementById('lyQ').value, qmQ:document.getElementById('qmQ').value,
                  diagAdv:document.getElementById('diagAdv').value, diagAdId:document.getElementById('diagAdId').value};
        })()''')
        self.assertIn("embed", old["bodyClass"].split())
        self.assertNotIn("cast-embed", old["bodyClass"].split(), "旧诊断 embed 不应进入 cast-embed 紧凑模式")
        self.assertEqual(old["dataTab"], "diag")
        self.assertNotEqual(old["diagDisplay"], "none")
        self.assertEqual(old["lyDisplay"], "none")
        self.assertEqual(old["tabsDisplay"], "none")
        self.assertEqual(old["barHidden"], True, "无 view=cast 不显示起卦上下文条")
        self.assertEqual(old["switchHidden"], True)
        self.assertEqual(old["lyQ"], "", "旧入口不预填六爻问事")
        self.assertEqual(old["qmQ"], "", "旧入口不预填奇门问事")
        self.assertEqual(old["diagAdv"], "2001")
        self.assertEqual(old["diagAdId"], "9001")
        self.assertEqual(self.server.state.snapshot(), [], "旧诊断 embed 无 autorun：零 POST")
        # R8 内嵌诊断只展示结果区：#sec-diag 仍可见；按 R8 既有约定，embed 下诊断表单
        # (.grid-cast，含 #diagGo) 隐藏，且本页没有 R9 起卦紧凑模式的类/上下文条。
        diag_layout = _evalj(chrome, r'''(function(){
          var sec=document.getElementById('sec-diag');
          var go=document.getElementById('diagGo');
          var bar=document.getElementById('castCtxBar');
          return {secHeight: sec ? sec.offsetHeight : -1,
                  formHidden: !go || go.offsetParent === null,
                  barHeight: bar ? bar.offsetHeight : -1,
                  tabsHidden: getComputedStyle(document.getElementById('tabs')).display === 'none'};
        })()''')
        self.assertTrue(diag_layout["secHeight"] > 0, "旧诊断 embed 的 #sec-diag 应可见")
        self.assertTrue(diag_layout["formHidden"], "旧诊断 embed 按 R8 约定隐藏诊断表单（只展结果区）")
        self.assertEqual(diag_layout["barHeight"], 0, "旧诊断 embed 的起卦上下文条不占位")
        self.assertTrue(diag_layout["tabsHidden"], "旧诊断 embed 仍隐藏顶部页签（R8 原样）")

        # 2) 旧诊断 embed 带 autorun=1：仍按 R8 自动诊断一次，POST 不带 context（旧行为不变）
        self.server.state.posts = []
        _goto(chrome, base + "/ai?" + urlencode({"embed": "1", "autorun": "1", "module": "plan", "adv": "2001", "ad_id": "9001"}))
        interp = self._wait_post("/api/ai/interpret", 1, timeout=10.0)
        ibody = interp[0]["body"]
        # R15：target 的 adv/ad_id 用纯数字字符串发送（19 位 ad_id 不能 Number 丢精度）
        self.assertEqual(ibody, {"module": "plan", "target": {"adv": "2001", "ad_id": "9001"}}, "旧诊断 embed 的 autorun 仍按 R8 只调一次 interpret，且不带 context")
        time.sleep(0.5)
        self.assertEqual(self._posts("/api/ai/interpret"), interp, "autorun 诊断只调用一次")
        self.assertEqual([p["path"] for p in self._posts() if p["path"].startswith("/api/divination/")], [], "诊断 embed 不得自动起卦")

        # 3) 非 embed view=cast：预填 + 上下文条 + 顶部页签照常可用
        self.server.state.posts = []  # 清掉步骤 2 autorun 诊断的 POST，单独验证步骤 3 打开时不发请求
        _goto(chrome, base + "/ai?" + urlencode({
            "view": "cast", "module": "plan", "adv": "2001", "ad_id": "9001",
            "ctx_name": "计划一", "ctx_acct": "账户甲",
        }))
        time.sleep(0.4)
        ne = _evalj(chrome, r'''(function(){
          var cs=function(sel){var el=document.querySelector(sel);return el?getComputedStyle(el).display:null;};
          return {bodyClass:document.body.className, dataTab:document.body.getAttribute('data-tab'),
                  tabsDisplay:cs('#tabs'), lyDisplay:cs('#sec-liuyao'),
                  barHidden:document.getElementById('castCtxBar').hidden,
                  barHeight:document.getElementById('castCtxBar').getBoundingClientRect().height,
                  kind:document.getElementById('castCtxKind').textContent,
                  title:document.getElementById('castCtxTitle').textContent,
                  switchHidden:document.getElementById('castSwitch').hidden,
                  switchDisplay:cs('#castSwitch'),
                  lyQ:document.getElementById('lyQ').value, qmQ:document.getElementById('qmQ').value};
        })()''')
        self.assertNotIn("embed", ne["bodyClass"].split(), "非 embed view=cast 不应加 embed 外壳")
        self.assertNotIn("cast-embed", ne["bodyClass"].split(), "非 embed view=cast 不隐藏页签")
        self.assertEqual(ne["dataTab"], "liuyao")
        self.assertNotEqual(ne["tabsDisplay"], "none", "非 embed 时诊断/记录/设置页签仍可管理")
        self.assertNotEqual(ne["lyDisplay"], "none")
        self.assertEqual(ne["barHidden"], False)
        self.assertGreater(ne["barHeight"], 0)
        self.assertEqual(ne["kind"], "计划起卦")
        self.assertEqual(ne["title"], "计划一 · 计划 9001")
        self.assertEqual(ne["switchHidden"], True, "非 embed 不需要紧凑六爻/奇门切换（顶部页签已有）")
        self.assertEqual(ne["switchDisplay"], "none")
        self.assertEqual(ne["lyQ"], "计划一 / 账户甲 今天投放要注意什么？")
        self.assertEqual(ne["qmQ"], "计划一 / 账户甲 今天投放要注意什么？")
        self.assertEqual(self.server.state.snapshot(), [], "非 embed view=cast 打开时也不自动 POST")

        # 顶部页签仍可用：切诊断再切回六爻，预填值不被清空/覆盖
        _evalj(chrome, "(function(){document.querySelector('.tab[data-tab=\"diag\"]').click(); return true;})()")
        d = _evalj(chrome, "(function(){return {tab:document.body.getAttribute('data-tab'), diag:getComputedStyle(document.getElementById('sec-diag')).display, barHidden:document.getElementById('castCtxBar').hidden};})()")
        self.assertEqual(d["tab"], "diag")
        self.assertNotEqual(d["diag"], "none")
        _evalj(chrome, "(function(){document.querySelector('.tab[data-tab=\"liuyao\"]').click(); return true;})()")
        back = _evalj(chrome, "(function(){return {tab:document.body.getAttribute('data-tab'), lyQ:document.getElementById('lyQ').value, qmQ:document.getElementById('qmQ').value};})()")
        self.assertEqual(back["tab"], "liuyao")
        self.assertEqual(back["lyQ"], "计划一 / 账户甲 今天投放要注意什么？")
        self.assertEqual(back["qmQ"], "计划一 / 账户甲 今天投放要注意什么？")
        self.assertEqual(self._posts("/api/ai/interpret"), [], "非 embed view=cast 切页签不得触发自动诊断")

        # 4) 用户已输入的问事不被预填覆盖（空值才填，两输入都照顾）
        # 先切到奇门输入内容，再刷新同 URL → 六爻/奇门仍各自按空值预填；此处用 DOM 直接验证填充函数语义：
        # 通过再次导航无法保留输入，所以用页面内脚本在切换页签后再回看预填；覆盖保护由静态测试
        # fillQuestionIfEmpty 的 `if (!el || !val || el.value) return;` 保证。

    def test_records_list_shows_subject_attribution_badges(self):
        chrome = self.chrome
        base = self.server.base
        _goto(chrome, base + "/ai?module=records", ready_js="document.querySelectorAll('#recList .rec-row').length >= 4", timeout=12)
        rows = _evalj(chrome, r'''(function(){
          var cs=function(sel){var el=document.querySelector(sel);return el?getComputedStyle(el).display:null;};
          return {tab:document.body.getAttribute('data-tab'), recDisplay:cs('#sec-records'),
                  rows:[].slice.call(document.querySelectorAll('#recList .rec-row')).map(function(r){
                    var b=r.querySelector('.rec-ctx');
                    return {id:r.getAttribute('data-id'), badge:b?b.textContent:null,
                            badgeTitle:b?b.getAttribute('title'):null,
                            q:(r.querySelector('.rec-q')||{}).textContent||''};
                  })};
        })()''')
        self.assertEqual(rows["tab"], "records")
        self.assertNotEqual(rows["recDisplay"], "none")
        by_id = {x["id"]: x for x in rows["rows"]}
        self.assertEqual(len(by_id), 4)
        self.assertEqual(by_id["rec-ly-1"]["badge"], "计划 9001 · 账户 2001", "计划起卦记录应显示归属标签（ad_id + adv）")
        self.assertIn("计划/账户上下文", by_id["rec-ly-1"]["badgeTitle"] or "")
        self.assertEqual(by_id["rec-qm-1"]["badge"], "账户 2002", "账户起卦记录应显示归属标签（adv）")
        self.assertIsNone(by_id["h-plan-diag"]["badge"], "诊断类记录不显示起卦归属标签")
        self.assertEqual([x["badge"] for x in rows["rows"] if x["id"] not in ("rec-ly-1", "rec-qm-1", "h-plan-diag")], [None],
                         "无 subject 的旧记录不显示归属标签")
        # 前端列表只消费 /api/ai/history 服务端返回，不自行按 subject 过滤/重拉
        history_gets = [g for g in self.server.state.gets if g.startswith("/api/ai/history")]
        self.assertEqual(len(history_gets), 1, "记录页只应请求一次服务端回收后的 /api/ai/history")
        self.assertNotIn("subject", history_gets[0], "前端不把 subject 透传给列表接口，服务端回收口径不变")
        self.assertEqual(rows["rows"][0]["q"], "测试卦")


if __name__ == "__main__":
    unittest.main()
