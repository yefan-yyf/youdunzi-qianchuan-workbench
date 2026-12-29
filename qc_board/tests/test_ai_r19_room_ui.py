#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R20 直播单场上下文前端合同测试（ai.js / ai.html / ai.css）。

只做静态切片 + 本地 Node 行为验证（零网络、不读真实配置、不调用模型、不起浏览器）。
复用 test_ai_r12_ui 的 fake DOM/harness 模板，加载真实的 castContextPayload、
castPrefillQuestion、applyCastContextUI、syncDiagType、dgCast、isRoomRecord、
recContextText、exportKindCn。

覆盖：
1. 起卦 room context：view=cast + room 时 payload 带 adv/room_id/day/show_id/ctx_name（字符串保真、
   ctx_name 截 60）；无 room 的 account/plan 旧 payload 不变；/cast 仍只 count。
2. 起卦界面：room 模式上下文条/副文案/预填明确「本场直播」；非 room 旧文案不变。
3. 诊断页：room 模式隐藏 diagType/diagAdField、adv 只读、标题/副标题/上下文条/按钮切换；
   非 room 恢复；room 名称用 textContent 写入防 XSS。
4. dgCast：request target 含 room 字段（字符串）；plan/account 无 room 不带；room 强制 account。
5. isRoomRecord / kindLabel / exportKindCn / recContextText：room+liuyao/qimen 不被误判为直播诊断，
   room+account 仍为直播诊断；起卦记录的直播间归属仍显示。
"""

import json
import os
import unittest

from qc_board.tests import test_ai_r12_ui as r12

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
WEB = os.path.join(ROOT, "qc_board", "web")


def _read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


# ======================================================================
# 静态契约
# ======================================================================

class AiR20RoomStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read("ai.html")
        cls.js = _read("ai.js")
        cls.css = _read("ai.css")

    def _js(self, start, end):
        return r12._branch(self.js, start, end)

    def test_html_diag_ids_defaults_and_versions(self):
        self.assertEqual(self.html.count("ai.css?v=20261228r20"), 1)
        self.assertEqual(self.html.count("ai.js?v=20261228r20"), 1)
        self.assertEqual(self.html.count("20261228r20"), 2)
        self.assertNotIn("20261228r19", self.html)
        for m in (
            'id="diagTitle"', 'id="diagSub"', 'id="diagRoomCtx"', 'id="diagHint"',
            "数据诊断：<em>只读快照 + 可选 AI 复盘</em>",
            "只读的确定性诊断 + 可选 AI 复盘文案 · 不自动执行任何投放动作",
            'id="diagGo" type="button">开始诊断</button>',
        ):
            self.assertIn(m, self.html, m)
        b = r12._branch(self.html, '<section class="panel" id="sec-diag"', "<!-- ============ 记录 ============ -->")
        self.assertIn('id="diagRoomCtx" hidden', b)
        self.assertIn('id="diagType"', b)
        self.assertIn('id="diagAdField"', b)

    def test_cast_context_payload_static(self):
        b = self._js("  function castContextPayload() {", "  function castPostBody(base) {")
        for m in (
            "if (S.ctx.module === 'plan') {",
            "return { module: 'plan', adv: castCtxId(S.ctx.adv), ad_id: castCtxId(S.ctx.ad_id) };",
            "var ctx = { module: 'account', adv: castCtxId(S.ctx.adv) };",
            "var rid = castCtxId(S.ctx.room_id);",
            "if (rid) {",
            "ctx.room_id = rid;",
            "if (rday) ctx.day = rday;",
            "if (rshow) ctx.show_id = rshow;",
            "if (rname) ctx.ctx_name = rname.slice(0, 60);",
            "return ctx;",
        ):
            self.assertIn(m, b, m)
        self.assertNotIn("Number(", b)
        self.assertNotIn("parseInt", b)
        self.assertNotIn("+c.", b)
        post = self._js("  function castPostBody(base) {", "  function castTabName()")
        self.assertIn("var c = castContextPayload();", post)
        self.assertIn("if (c) base.context = c;", post)

    def test_parse_url_room_cast_static(self):
        b = self._js("  function parseURL() {", "  // 内嵌模式的状态条")
        for m in (
            "if (S.ctx && S.ctx.module === 'account' && S.room && S.room.room_id) {",
            "S.ctx.room_id = S.room.room_id;",
            "S.ctx.day = S.room.day || '';",
            "S.ctx.show_id = S.room.show_id || '';",
            "S.ctx.name = S.room.name || '';",
        ):
            self.assertIn(m, b, m)
        # 旧入口仍保留
        self.assertIn("if (ctxMod && viewCast) {", b)
        self.assertIn("if (!S.ctx && viewCast && S.room && S.room.room_id) {", b)

    def test_cast_ui_room_copy_static(self):
        pre = self._js("  function castPrefillQuestion() {", "  function fillQuestionIfEmpty(el, val) {")
        self.assertIn("who.push('本场直播');", pre)
        self.assertIn("if (c.name) who.push(c.name);", pre)
        self.assertIn("else if (c.adv && !c.name) who.push('账户 ' + c.adv);", pre)
        ctx = self._js("  function applyCastContextUI() {", "  function parseURL() {")
        for m in (
            "var isRoom = !isPlan && !!(c.room_id || (S.room && S.room.room_id));",
            "title = '本场直播 · ' + c.name;",
            "title = '本场直播';",
            "sub = '起卦记录归入本场直播上下文（只读）';",
            "isRoom ? '本场直播起卦' : (c.name ? '直播间起卦' : '账户起卦')",
            "sub = '起卦记录归入该账户上下文（只读）';",
        ):
            self.assertIn(m, ctx, m)

    def test_sync_diag_type_static(self):
        b = self._js("  function diagGoLabel() {", "  // URL: ?module=")
        for m in (
            "return (S.room && S.room.room_id) ? '诊断本场直播' : '开始诊断';",
            "var roomMode = !!(S.room && S.room.room_id);",
            "S.dg.type = 'account';",
            "typeSeg.hidden = true;",
            "adField.hidden = true;",
            "advEl.readOnly = true;",
            "titleEl.innerHTML = '直播诊断：<em>本场实时快照 + 可选 AI 复盘</em>';",
            "只读本场直播实时快照 + 可选 AI 复盘文案 · 不自动执行任何投放动作",
            "ctxEl.textContent = '本场直播：' + rmName + (rmDay ? ' · ' + rmDay : '') + ' · 只读本场实时快照';",
            "ctxEl.hidden = false;",
            "goEl.textContent = '诊断本场直播';",
            "titleEl2.innerHTML = '数据诊断：<em>只读快照 + 可选 AI 复盘</em>';",
            "只读的确定性诊断 + 可选 AI 复盘文案 · 不自动执行任何投放动作",
            "advEl2.readOnly = false;",
            "ctxEl2.hidden = true;",
            "goEl2.textContent = '开始诊断';",
        ):
            self.assertIn(m, b, m)
        # 直播名称/日期只允许 textContent，不允许拼 innerHTML
        self.assertNotIn("diagRoomCtx').innerHTML", b)
        self.assertNotIn("rmName + ' · ' + rmDay + '</", b)

    def test_dgcast_room_static(self):
        b = self._js("  function dgCast() {", "  // plan/account 未开启")
        for m in (
            "if (S.room && S.room.room_id) S.dg.type = 'account';",
            "var extra = roomTargetFor(adv);",
            "$('#diagGo').textContent = diagGoLabel();",
            "body: { module: S.dg.type, target: target }",
        ):
            self.assertIn(m, b, m)

    def test_is_room_record_only_account_static(self):
        b = self._js("  function isRoomRecord(rec) {", "  function kindLabel(rec) {")
        self.assertIn("var k = String(rec.kind || (rec.artifact && rec.artifact.kind) || '');", b)
        self.assertIn("if (k !== 'account') return false;", b)
        self.assertIn("return !!(subj && subj.room_id) || String(disp.kind_label || '') === '直播诊断';", b)
        self.assertIn("if (isRoomRecord(rec)) return '直播诊断';", self._js("  function kindLabel(rec) {", "  /* ============================ 奇门盘"))
        ex = self._js("  function exportKindCn(rec) {", "  // 按真实测量宽度折行")
        self.assertIn("return isRoomRecord(rec) ? '直播诊断' :", ex)
        rc = self._js("  function recContextText(rec) {", "  function recSearchText(rec) {")
        self.assertIn("var hasRoom = subj.room_id != null && subj.room_id !== '';", rc)
        self.assertIn("bits.push('直播间 ' + subj.room_id);", rc)

    def test_css_room_ctx_wrap(self):
        self.assertIn(".diag-room-ctx{", self.css)
        self.assertIn("overflow-wrap:anywhere", self.css)


# ======================================================================
# Node 行为
# ======================================================================

_R20_CASES_TMPL = r"""
  async function r20Cases() {
    var r = {};
    function tick() { return new Promise(function (res) { realSetTimeout(res, 0); }); }
    function resetUi() {
      S.embed = null; S.room = null; S.url = null; S.ctx = null; S.castView = false; S.tab = 'cast';
      S.dg.type = 'plan'; S.dg.busy = false; S.dg.record = null; S.dg.adv = null; S.dg.adId = null; S.dg.autorun = false;
      S.settings = null; S.ly.record = null; S.qm.record = null;
      els['#diagAdv'].value = ''; els['#diagAdId'].value = '';
      els['#lyQ'].value = ''; els['#qmQ'].value = '';
      els['#diagType'].hidden = false; els['#diagType'].style.display = '';
      els['#diagAdField'].hidden = false; els['#diagAdField'].style.display = '';
      els['#diagAdv'].readOnly = false;
      els['#diagGo'].textContent = ''; els['#diagGo'].disabled = false;
      els['#diagTitle'].innerHTML = ''; els['#diagSub'].textContent = '';
      els['#diagRoomCtx'].hidden = true; els['#diagRoomCtx'].textContent = ''; els['#diagRoomCtx'].innerHTML = '';
      els['#diagHint'].textContent = '';
      els['#castCtxBar'].hidden = true; els['#castCtxKind'].textContent = '';
      els['#castCtxTitle'].textContent = ''; els['#castCtxSub'].textContent = '';
      out.calls = []; out.toasts = []; out.apiImpl = null;
    }
    function snapDiag() {
      return {
        hiddenType: !!els['#diagType'].hidden, typeDisplay: els['#diagType'].style.display || '',
        hiddenAdField: !!els['#diagAdField'].hidden, adFieldDisplay: els['#diagAdField'].style.display || '',
        adv: els['#diagAdv'].value, advReadOnly: !!els['#diagAdv'].readOnly,
        adId: els['#diagAdId'].value,
        title: els['#diagTitle'].innerHTML, sub: els['#diagSub'].textContent,
        roomCtxHidden: !!els['#diagRoomCtx'].hidden, roomCtx: els['#diagRoomCtx'].textContent,
        roomCtxHtml: els['#diagRoomCtx'].innerHTML,
        go: els['#diagGo'].textContent, hint: els['#diagHint'].textContent,
        dtype: S.dg.type
      };
    }
    function parse(url) {
      window.location.search = url;
      body.classes.length = 0;
      resetUi();
      F.parseURL();
      return {
        tab: S.tab, dtype: S.dg.type, ctx: S.ctx, room: S.room,
        payload: F.castContextPayload(),
        postBody: F.castPostBody({ question: '问事', method: 'auto', lines: ['x'] }),
        prefill: { ly: els['#lyQ'].value, qm: els['#qmQ'].value },
        castUi: {
          hidden: !!els['#castCtxBar'].hidden, kind: els['#castCtxKind'].textContent,
          title: els['#castCtxTitle'].textContent, sub: els['#castCtxSub'].textContent
        },
        diagUi: snapDiag()
      };
    }

    // ---------- A. 起卦 room context payload / 文案 ----------
    r.cast = {
      room: parse('?view=cast&module=account&adv=1001&room_id=9000000000000000001&day=2026-12-27&show_id=9000000000000002&ctx_name=%E7%9B%B4%E6%92%AD%E9%97%B4A&ctx_acct=%E8%B4%A6%E6%88%B7%E7%94%B2'),
      roomNoModule: parse('?view=cast&room_id=2002&adv=1001'),
      roomNoName: parse('?view=cast&module=account&adv=1001&room_id=2002&ctx_acct=%E8%B4%A6%E6%88%B7%E4%B9%99'),
      roomLongName: parse('?view=cast&module=account&adv=1001&room_id=2002&ctx_name=' + new Array(81).join('%E7%9B%B4')),
      account: parse('?view=cast&module=account&adv=1001&ctx_name=name&ctx_acct=acct'),
      plan: parse('?view=cast&module=plan&adv=1001&ad_id=999&ctx_name=name'),
      planWithRoom: parse('?view=cast&module=plan&adv=1001&ad_id=999&room_id=2002')
    };
    // 直接构造 S.ctx 的字段 trim / 空值省略
    resetUi();
    S.ctx = { module: 'account', adv: ' 1001 ', room_id: ' 2002 ', day: ' 2026-12-27 ', show_id: ' show_9 ', name: ' roomA ' };
    r.directCtx = { payload: F.castContextPayload(), postBody: F.castPostBody({ count: 6 }) };
    resetUi();
    S.ctx = { module: 'account', adv: '1001', room_id: '2002', day: '', show_id: '', name: '' };
    r.directCtxMinimal = F.castContextPayload();
    resetUi();
    S.ctx = { module: 'plan', adv: '1001', ad_id: '999', room_id: '2002', name: 'roomA' };
    r.directPlanWithRoom = F.castContextPayload();
    resetUi();
    S.ctx = null;
    r.directNull = F.castContextPayload();

    // ---------- B. 诊断页 room / 非 room UX ----------
    r.diag = {
      room: parse('?embed=1&autorun=1&module=account&adv=1001&room_id=2002&day=2026-12-27&show_id=show_9&ctx_name=%E7%9B%B4%E6%92%AD%E9%97%B4A'),
      roomNoName: parse('?embed=1&module=account&adv=1001&room_id=2002'),
      roomXss: parse('?embed=1&module=account&adv=1001&room_id=2002&day=2026-12-27&ctx_name=%3Cimg%20src%3Dx%20onerror%3D1%3E'),
      account: parse('?embed=1&module=account&adv=1001'),
      plan: parse('?embed=1&module=plan&adv=1001&ad_id=999')
    };
    // 运行中切换：room → 非 room 恢复，再 room 强制 account/只读
    parse('?embed=1&module=plan&adv=1001&ad_id=999');
    S.room = { room_id: '2002', day: '2026-12-27', show_id: 'show_9', name: '直播间A', adv: '1001' };
    S.dg.type = 'plan';
    F.syncDiagType();
    r.diagRoomAfterPlan = snapDiag();
    S.room = null; S.dg.type = 'account';
    F.syncDiagType();
    r.diagBackToAccount = snapDiag();

    // ---------- C. dgCast / target room 字段 ----------
    function dgSetup(room, type, adv, adId, impl) {
      resetUi();
      S.embed = null; S.room = room; S.url = null; S.ctx = null; S.castView = false;
      S.dg.type = type; S.dg.busy = false; S.dg.record = null; S.dg.adv = null; S.dg.adId = null;
      els['#diagAdv'].value = adv; els['#diagAdId'].value = adId;
      els['#diagGo'].disabled = false; els['#diagGo'].innerHTML = ''; els['#diagGo'].textContent = '';
      els['#diagResult'].innerHTML = '';
      out.apiImpl = impl;
      F.dgCast();
    }
    function dgSnap() {
      return {
        calls: out.calls.map(function (c) { return { path: c.path, body: c.opts && c.opts.body }; }),
        toasts: out.toasts.slice(), busy: S.dg.busy, dtype: S.dg.type,
        goDisabled: !!els['#diagGo'].disabled, go: els['#diagGo'].textContent,
        recordId: S.dg.record && S.dg.record.id
      };
    }
    var room = { room_id: '9000000000000000001', day: '2026-12-27', show_id: '9000000000000002', name: '直播间A', adv: '1001' };
    var okImpl = function (path, opts) {
      return Promise.resolve({ record: { id: 'rec-room-1', kind: opts.body.module, subject: opts.body.target, artifact: { kind: 'account', display: { kind: 'account', kind_label: '直播诊断', title: '直播复盘', sections: [] } }, ai_status: 'off', ai: { status: 'off' } } });
    };
    dgSetup(room, 'account', '1001', '', okImpl);
    await tick();
    r.dgRoom = dgSnap();
    dgSetup({ room_id: '2002', day: '', show_id: '', name: '', adv: '1001' }, 'account', '1001', '', okImpl);
    await tick();
    r.dgRoomMinimal = dgSnap();
    dgSetup(room, 'plan', '1001', '', okImpl);
    await tick();
    r.dgRoomPlanType = dgSnap();
    dgSetup(null, 'plan', '1001', '999', okImpl);
    await tick();
    r.dgPlan = dgSnap();
    dgSetup(null, 'account', '1001', '', okImpl);
    await tick();
    r.dgAccount = dgSnap();
    dgSetup(room, 'account', '1002', '', okImpl);
    await tick();
    r.dgMismatch = dgSnap();

    // ---------- D. isRoomRecord / kindLabel / exportKindCn / recContextText ----------
    var C = {
      roomLiuyao: { kind: 'liuyao', subject: { adv: '1001', room_id: '2002', day: '2026-12-27', ctx_name: '直播间A' }, artifact: { kind: 'liuyao', display: { kind: 'liuyao', kind_label: '直播诊断', title: '六爻' } } },
      roomQimen: { kind: 'qimen', subject: { adv: '1001', room_id: '2002', day: '2026-12-27', ctx_name: '直播间A' }, artifact: { kind: 'qimen', display: { kind: 'qimen', kind_label: '直播诊断', title: '奇门' } } },
      roomLiuyaoNoCtxName: { kind: 'liuyao', subject: { adv: '1001', room_id: '2002' } },
      planLiuyao: { kind: 'liuyao', subject: { adv: '1001', ad_id: '999' } },
      roomAccount: { kind: 'account', subject: { adv: '1001', room_id: '2002', day: '2026-12-27', ctx_name: '直播间A' }, artifact: { kind: 'account', display: { kind: 'account', kind_label: '直播诊断', title: '直播复盘' } } },
      legacyRoomAccount: { kind: 'account', subject: { adv: '1001', room_id: '2002' }, artifact: { kind: 'account', display: { kind: 'account', title: '直播复盘' } } },
      accountNoRoom: { kind: 'account', subject: { adv: '1001' }, artifact: { kind: 'account', display: { kind: 'account', kind_label: '账户诊断' } } },
      plan: { kind: 'plan', subject: { adv: '1001', ad_id: '999' } },
      labelOnlyNoKind: { artifact: { display: { kind_label: '直播诊断' } } },
      artifactKindAccountRoom: { artifact: { kind: 'account', display: { kind: 'account', kind_label: '直播诊断' } } }
    };
    r.kind = {};
    for (var ck in C) {
      r.kind[ck] = {
        isRoom: F.isRoomRecord(C[ck]), kindLabel: F.kindLabel(C[ck]),
        exportKind: F.exportKindCn(C[ck]), ctxText: F.recContextText(C[ck])
      };
    }
    S.room = null; S.embed = null; S.ctx = null; S.dg.record = null; S.settings = null;
    return r;
  }
"""

_R20_EXTRA_EXPORTS = [
    "castContextPayload", "castPostBody", "castPrefillQuestion", "applyCastContextUI",
    "syncDiagType", "recContextText", "exportKindCn",
]


def _build_r20_harness(js):
    parts = [
        r12._branch(js, "  function $(sel, root) {", "  function api(path, opts) {"),
        r12._branch(js, "  function normSections(display) {", "  function interpret(module, rec, containerId) {"),
        r12._branch(js, "  function dgCast() {", "  // plan/account 未开启"),
        r12._branch(js, "  function castCtxId(v) {", "  function syncCastSwitch() {"),
        r12._branch(js, "  function syncCastSwitch() {", "  function switchTab(name) {"),
        r12._branch(js, "  function castPrefillQuestion() {", "  // 起卦上下文条"),
        r12._branch(js, "  function applyCastContextUI() {", "  function parseURL() {"),
        r12._branch(js, "  function syncDiagType() {", "  // URL: ?module="),
        r12._branch(js, "  function diagGoLabel() {", "  function syncDiagType() {"),
        r12._branch(js, "  function parseURL() {", "  // 内嵌模式的状态条"),
        r12._branch(js, "  function drawCardPNG(rec) {", "  var PROVIDERS = ["),
        r12._branch(js, "  function recContextText(rec) {", "  function recSearchText(rec) {"),
        r12._branch(js, "  function exportKindCn(rec) {", "  // 按真实测量宽度折行"),
    ]
    exports = "{" + ", ".join("%s: %s" % (n, n) for n in (r12._EXPORTS + _R20_EXTRA_EXPORTS)) + "}"
    tmpl = r12._HARNESS_TMPL
    # 真实加载 applyCastContextUI / syncDiagType（不被 STUB 遮蔽）
    old_pre = "'applyCastContextUI', 'syncDiagType', "
    assert old_pre in tmpl
    tmpl = tmpl.replace(old_pre, "")
    # 补齐 R20 页面元素与 dispatchEvent（applyCastContextUI 会派发 input 事件）
    old_disp = "listeners: {},\n      classList:"
    assert old_disp in tmpl
    tmpl = tmpl.replace(old_disp, "listeners: {}, dispatchEvent: noop,\n      classList:", 1)
    old_els = "  out.bodyClasses = body.classes;"
    assert old_els in tmpl
    new_els = (
        "  ['diagAdField', 'diagTitle', 'diagSub', 'diagRoomCtx', 'diagHint', 'castCtxBar', 'castCtxKind', "
        "'castCtxTitle', 'castCtxSub', 'castSwitch', 'lyQ', 'qmQ'].forEach(function (id) { makeEl(id); });\n"
        + old_els
    )
    tmpl = tmpl.replace(old_els, new_els, 1)
    # 只运行本轮用例，不跑 R12 的 fu/dg/png 用例
    old_ready = ("    D.fu = await fuCases();\n    D.dg = await dgCases();\n"
                 "    D.png = await pngCases();\n__INTERP_CALL__")
    assert old_ready in tmpl
    tmpl = tmpl.replace(old_ready, "__INTERP_CALL__")
    return (tmpl
            .replace("__PARTS__", json.dumps(parts, ensure_ascii=False))
            .replace("__EXPORTS__", json.dumps(exports))
            .replace("__INTERP_DEF__", _R20_CASES_TMPL)
            .replace("__INTERP_CALL__", "    D.r20 = await r20Cases();"))


class AiR20RoomBehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node = r12._node_bin()
        if not node:
            raise unittest.SkipTest("node 不可用，跳过 ai.js R20 行为测试")
        js = _read("ai.js")
        data, err = r12._run_harness(node, js, harness=_build_r20_harness(js))
        if err:
            raise AssertionError("R20 harness 运行失败：" + err)
        cls.D = data["r20"]

    # ---------- A. 起卦 context / UI ----------
    def test_room_cast_payload_and_string_precision(self):
        c = self.D["cast"]["room"]
        self.assertEqual(c["tab"], "liuyao")
        self.assertEqual(c["payload"], {
            "module": "account", "adv": "1001", "room_id": "9000000000000000001",
            "day": "2026-12-27", "show_id": "9000000000000002", "ctx_name": "直播间A",
        })
        self.assertEqual(c["postBody"]["context"], c["payload"])
        self.assertEqual(c["postBody"]["question"], "问事")
        self.assertEqual(c["postBody"]["method"], "auto")
        self.assertEqual(c["postBody"]["lines"], ["x"])
        self.assertIsInstance(c["payload"]["room_id"], str)
        self.assertIsInstance(c["payload"]["show_id"], str)
        # 无 module 的 room 起卦入口同样带 room 字段
        nm = self.D["cast"]["roomNoModule"]
        self.assertEqual(nm["payload"], {"module": "account", "adv": "1001", "room_id": "2002"})
        self.assertEqual(nm["castUi"]["kind"], "本场直播起卦")
        self.assertEqual(nm["castUi"]["sub"], "起卦记录归入本场直播上下文（只读）")
        # ctx_name 截 60
        ln = self.D["cast"]["roomLongName"]
        self.assertEqual(len(ln["payload"]["ctx_name"]), 60)
        self.assertTrue(ln["payload"]["ctx_name"].startswith("直直"))
        # 直接 S.ctx 字段 trim / 无 day/show/name 时省略空字段
        self.assertEqual(self.D["directCtx"]["payload"], {
            "module": "account", "adv": "1001", "room_id": "2002", "day": "2026-12-27",
            "show_id": "show_9", "ctx_name": "roomA",
        })
        self.assertEqual(self.D["directCtx"]["postBody"]["context"], self.D["directCtx"]["payload"])
        self.assertEqual(self.D["directCtxMinimal"], {"module": "account", "adv": "1001", "room_id": "2002"})
        self.assertIsNone(self.D["directNull"])

    def test_non_room_cast_payload_unchanged(self):
        acc = self.D["cast"]["account"]
        self.assertEqual(acc["payload"], {"module": "account", "adv": "1001"})
        self.assertEqual(acc["postBody"]["context"], {"module": "account", "adv": "1001"})
        pl = self.D["cast"]["plan"]
        self.assertEqual(pl["payload"], {"module": "plan", "adv": "1001", "ad_id": "999"})
        self.assertEqual(pl["postBody"]["context"], {"module": "plan", "adv": "1001", "ad_id": "999"})
        # plan 即使 URL 带 room_id 也不加直播字段、不走本场直播文案
        pr = self.D["cast"]["planWithRoom"]
        self.assertEqual(pr["payload"], {"module": "plan", "adv": "1001", "ad_id": "999"})
        self.assertEqual(pr["castUi"]["kind"], "计划起卦")
        self.assertEqual(pr["castUi"]["sub"], "账户 1001 · 起卦记录归入该计划上下文（只读）")
        self.assertEqual(self.D["directPlanWithRoom"], {"module": "plan", "adv": "1001", "ad_id": "999"})

    def test_cast_ui_and_prefill_room_copy(self):
        c = self.D["cast"]["room"]
        self.assertEqual(c["castUi"]["kind"], "本场直播起卦")
        self.assertEqual(c["castUi"]["title"], "本场直播 · 直播间A · 账户甲")
        self.assertEqual(c["castUi"]["sub"], "起卦记录归入本场直播上下文（只读）")
        self.assertFalse(c["castUi"]["hidden"])
        self.assertEqual(c["prefill"]["ly"], "本场直播 / 直播间A / 账户甲 今天投放要注意什么？")
        self.assertEqual(c["prefill"]["qm"], c["prefill"]["ly"])
        # 无直播名称时也明确本场直播
        nn = self.D["cast"]["roomNoName"]
        self.assertEqual(nn["castUi"]["title"], "本场直播 · 账户乙")
        self.assertEqual(nn["prefill"]["ly"], "本场直播 / 账户乙 今天投放要注意什么？")
        nom = self.D["cast"]["roomNoModule"]
        self.assertEqual(nom["prefill"]["ly"], "本场直播 / 账户 1001 今天投放要注意什么？")
        # 非 room 旧文案保持
        acc = self.D["cast"]["account"]
        self.assertEqual(acc["castUi"]["kind"], "直播间起卦")
        self.assertEqual(acc["castUi"]["sub"], "起卦记录归入该账户上下文（只读）")
        self.assertEqual(acc["prefill"]["ly"], "name / acct 今天投放要注意什么？")
        pl = self.D["cast"]["plan"]
        self.assertEqual(pl["castUi"]["kind"], "计划起卦")
        self.assertEqual(pl["prefill"]["ly"], "name / 账户 1001 今天投放要注意什么？")

    # ---------- B. 诊断页 UX ----------
    def test_diag_room_ui(self):
        d = self.D["diag"]["room"]["diagUi"]
        self.assertEqual(self.D["diag"]["room"]["tab"], "diag")
        self.assertEqual(self.D["diag"]["room"]["dtype"], "account")
        self.assertEqual(d["dtype"], "account")
        self.assertTrue(d["hiddenType"])
        self.assertEqual(d["typeDisplay"], "none")
        self.assertTrue(d["hiddenAdField"])
        self.assertEqual(d["adFieldDisplay"], "none")
        self.assertEqual(d["adv"], "1001")
        self.assertTrue(d["advReadOnly"])
        self.assertEqual(d["title"], "直播诊断：<em>本场实时快照 + 可选 AI 复盘</em>")
        self.assertEqual(d["sub"], "只读本场直播实时快照 + 可选 AI 复盘文案 · 不自动执行任何投放动作")
        self.assertFalse(d["roomCtxHidden"])
        self.assertEqual(d["roomCtx"], "本场直播：直播间A · 2026-12-27 · 只读本场实时快照")
        self.assertEqual(d["go"], "诊断本场直播")
        self.assertIn("点击「诊断本场直播」", d["hint"])
        # 无直播名/日期：给出「直播间」，无多余分隔符
        dn = self.D["diag"]["roomNoName"]["diagUi"]
        self.assertEqual(dn["roomCtx"], "本场直播：直播间 · 只读本场实时快照")
        self.assertEqual(dn["go"], "诊断本场直播")

    def test_diag_room_ctx_uses_text_content(self):
        dx = self.D["diag"]["roomXss"]["diagUi"]
        self.assertIn("<img src=x onerror=1>", dx["roomCtx"])
        self.assertEqual(dx["roomCtxHtml"], "")
        self.assertNotIn("<img", dx["roomCtxHtml"])

    def test_diag_non_room_restores(self):
        acc = self.D["diag"]["account"]["diagUi"]
        self.assertEqual(acc["dtype"], "account")
        self.assertFalse(acc["hiddenType"])
        self.assertEqual(acc["typeDisplay"], "")
        self.assertTrue(acc["hiddenAdField"])
        self.assertFalse(acc["advReadOnly"])
        self.assertEqual(acc["title"], "数据诊断：<em>只读快照 + 可选 AI 复盘</em>")
        self.assertEqual(acc["sub"], "只读的确定性诊断 + 可选 AI 复盘文案 · 不自动执行任何投放动作")
        self.assertTrue(acc["roomCtxHidden"])
        self.assertEqual(acc["roomCtx"], "")
        self.assertEqual(acc["go"], "开始诊断")
        self.assertIn("点击「开始诊断」", acc["hint"])
        pl = self.D["diag"]["plan"]["diagUi"]
        self.assertEqual(pl["dtype"], "plan")
        self.assertFalse(pl["hiddenType"])
        self.assertFalse(pl["hiddenAdField"])
        self.assertEqual(pl["adFieldDisplay"], "")
        self.assertEqual(pl["adId"], "999")
        self.assertFalse(pl["advReadOnly"])
        self.assertEqual(pl["title"], "数据诊断：<em>只读快照 + 可选 AI 复盘</em>")
        self.assertTrue(pl["roomCtxHidden"])
        self.assertEqual(pl["go"], "开始诊断")

    def test_sync_diag_type_transitions(self):
        # 从计划切换到 room：强制 account、隐藏切换、只读 adv
        rp = self.D["diagRoomAfterPlan"]
        self.assertEqual(rp["dtype"], "account")
        self.assertTrue(rp["hiddenType"])
        self.assertTrue(rp["hiddenAdField"])
        self.assertTrue(rp["advReadOnly"])
        self.assertEqual(rp["go"], "诊断本场直播")
        self.assertEqual(rp["title"], "直播诊断：<em>本场实时快照 + 可选 AI 复盘</em>")
        self.assertFalse(rp["roomCtxHidden"])
        # 离开 room：恢复旧诊断页
        ba = self.D["diagBackToAccount"]
        self.assertEqual(ba["dtype"], "account")
        self.assertFalse(ba["hiddenType"])
        self.assertFalse(ba["advReadOnly"])
        self.assertTrue(ba["roomCtxHidden"])
        self.assertEqual(ba["roomCtx"], "")
        self.assertEqual(ba["go"], "开始诊断")
        self.assertEqual(ba["title"], "数据诊断：<em>只读快照 + 可选 AI 复盘</em>")
        self.assertEqual(ba["sub"], "只读的确定性诊断 + 可选 AI 复盘文案 · 不自动执行任何投放动作")

    # ---------- C. dgCast 请求 target ----------
    def test_dgcast_room_target_and_button(self):
        d = self.D["dgRoom"]
        self.assertEqual(len(d["calls"]), 1)
        self.assertEqual(d["calls"][0]["path"], "/api/ai/interpret")
        self.assertEqual(d["calls"][0]["body"], {
            "module": "account",
            "target": {
                "adv": "1001", "room_id": "9000000000000000001", "day": "2026-12-27",
                "show_id": "9000000000000002", "ctx_name": "直播间A",
            },
        })
        self.assertEqual(d["go"], "诊断本场直播")
        self.assertFalse(d["goDisabled"])
        self.assertFalse(d["busy"])
        self.assertEqual(d["recordId"], "rec-room-1")
        # 无名称/日期只带 room_id
        dm = self.D["dgRoomMinimal"]
        self.assertEqual(dm["calls"][0]["body"]["target"], {"adv": "1001", "room_id": "2002"})
        self.assertEqual(dm["go"], "诊断本场直播")
        # 即使 S.dg.type 残留 plan，room 模式也强制走 account 并带 room 字段
        rp = self.D["dgRoomPlanType"]
        self.assertEqual(rp["calls"][0]["body"]["module"], "account")
        self.assertEqual(rp["calls"][0]["body"]["target"]["room_id"], "9000000000000000001")
        self.assertEqual(rp["dtype"], "account")
        self.assertEqual(rp["go"], "诊断本场直播")

    def test_dgcast_non_room_unchanged(self):
        pl = self.D["dgPlan"]
        self.assertEqual(pl["calls"][0]["body"], {"module": "plan", "target": {"adv": "1001", "ad_id": "999"}})
        self.assertEqual(pl["go"], "开始诊断")
        acc = self.D["dgAccount"]
        self.assertEqual(acc["calls"][0]["body"], {"module": "account", "target": {"adv": "1001"}})
        self.assertEqual(acc["go"], "开始诊断")
        # 输入 adv 与直播间 adv 不一致：不附直播字段（不误把别的账户当本场）
        mm = self.D["dgMismatch"]
        self.assertEqual(mm["calls"][0]["body"], {"module": "account", "target": {"adv": "1002"}})
        self.assertEqual(mm["go"], "诊断本场直播")

    # ---------- D. 记录类型判定 ----------
    def test_room_liuyao_qimen_not_misclassified(self):
        k = self.D["kind"]
        ly = k["roomLiuyao"]
        self.assertFalse(ly["isRoom"])
        self.assertEqual(ly["kindLabel"], "六爻")
        self.assertEqual(ly["exportKind"], "六爻")
        self.assertEqual(ly["ctxText"], "直播间A · 直播间 2002 · 2026-12-27 · 账户 1001")
        qm = k["roomQimen"]
        self.assertFalse(qm["isRoom"])
        self.assertEqual(qm["kindLabel"], "奇门")
        self.assertEqual(qm["exportKind"], "奇门")
        self.assertIn("直播间 2002", qm["ctxText"])
        nc = k["roomLiuyaoNoCtxName"]
        self.assertFalse(nc["isRoom"])
        self.assertEqual(nc["kindLabel"], "六爻")
        self.assertEqual(nc["ctxText"], "直播间 2002 · 账户 1001")
        pl = k["planLiuyao"]
        self.assertFalse(pl["isRoom"])
        self.assertEqual(pl["kindLabel"], "六爻")
        self.assertEqual(pl["ctxText"], "计划 999 · 账户 1001")

    def test_room_account_still_room_diagnosis(self):
        k = self.D["kind"]
        ra = k["roomAccount"]
        self.assertTrue(ra["isRoom"])
        self.assertEqual(ra["kindLabel"], "直播诊断")
        self.assertEqual(ra["exportKind"], "直播诊断")
        self.assertEqual(ra["ctxText"], "直播间A · 直播间 2002 · 2026-12-27 · 账户 1001")
        lr = k["legacyRoomAccount"]
        self.assertTrue(lr["isRoom"])
        self.assertEqual(lr["kindLabel"], "直播诊断")
        self.assertEqual(lr["exportKind"], "直播诊断")
        ar = k["artifactKindAccountRoom"]
        self.assertTrue(ar["isRoom"])
        self.assertEqual(ar["kindLabel"], "直播诊断")

    def test_non_room_kinds_unchanged(self):
        k = self.D["kind"]
        an = k["accountNoRoom"]
        self.assertFalse(an["isRoom"])
        self.assertEqual(an["kindLabel"], "账户诊断")
        self.assertEqual(an["exportKind"], "账户诊断")
        self.assertEqual(an["ctxText"], "账户 1001")
        p = k["plan"]
        self.assertFalse(p["isRoom"])
        self.assertEqual(p["kindLabel"], "计划诊断")
        self.assertEqual(p["exportKind"], "计划诊断")
        self.assertEqual(p["ctxText"], "计划 999 · 账户 1001")
        # 无 kind 仅 display.kind_label 不再误判为直播诊断
        lonly = k["labelOnlyNoKind"]
        self.assertFalse(lonly["isRoom"])
        self.assertEqual(lonly["kindLabel"], "记录")
        self.assertEqual(lonly["exportKind"], "记录")


if __name__ == "__main__":
    unittest.main()
