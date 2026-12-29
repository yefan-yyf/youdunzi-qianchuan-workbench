#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R12 AI 页 UI 合同测试（ai.js / ai.css / ai.html）。

覆盖（纯静态切片 + 本地 Node 行为，零网络、不读真实配置、不调用模型）：
1. 自然叙事与校验：narrativeHTML 只渲染字符串/对象文本，忽略旧记录 evidence；
   renderSections / PNG / 导出确认文案不再出现证据列表与证据编号。
2. 直播诊断：kindLabel / isRoomRecord 识别 subject.room_id 与 display.kind_label；
   parseURL 解析 room_id/day/show_id/ctx_name；account target 带直播上下文；plan 不带。
3. 追问 UI：仅 plan/account（含直播）且 AI ok 时出现；POST /api/ai/followup 请求体、
   成功/失败处理、400 字限制、防重复提交、回车发送、XSS 转义、聊天同步、错误文案映射。
4. 入口参数判定：embed / view=cast / module / room_id 组合；六爻/奇门/embed 既有布局保留。

Node 行为测试在没有 node 时自动 skip（与仓库现有 ai UI 测试一致）；node 可通过
环境变量 NODE_BIN 或 DSH 自带 node 路径提供。
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
WEB = os.path.join(ROOT, "qc_board", "web")
BUNDLED_NODE = "/opt/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node"


def _read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


def _branch(text, start, end):
    """按出现顺序取两个标记之间的源码（仅用于静态切片与行为注入）。"""
    i = text.index(start)
    j = text.index(end, i + len(start))
    return text[i:j]


def _node_bin():
    candidates = [
        os.environ.get("NODE_BIN"),
        shutil.which("node"),
        shutil.which("nodejs"),
        BUNDLED_NODE,
        os.path.expanduser("~/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node"),
    ]
    for p in candidates:
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


# ======================================================================
# 静态契约
# ======================================================================

class AiR12StaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read("ai.html")
        cls.js = _read("ai.js")
        cls.css = _read("ai.css")

    def _js(self, start, end):
        return _branch(self.js, start, end)

    # ---- 入口与既有布局 ----
    def test_ai_html_versions_bumped_and_layout_kept(self):
        # R16：静态版本号同步升级（AI 失败/拒收/旧 local_fallback 不再展示本地规则文案）
        self.assertEqual(self.html.count("ai.css?v=20261228r20"), 1)
        self.assertEqual(self.html.count("ai.js?v=20261228r20"), 1)
        self.assertEqual(self.html.count("20261228r20"), 2)
        for i in ("sec-liuyao", "sec-qimen", "sec-diag", "sec-records", "sec-settings",
                  "lyResult", "qmResult", "lyAI", "qmAI", "castCtxBar",
                  "diagResult", "diagAdv", "diagAdId", "diagGo", "diagType", "embedBar"):
            self.assertIn('id="%s"' % i, self.html, i)

    # ---- 1. 自然叙事 / 不再渲染证据 ----
    def test_no_legacy_evidence_render_tokens(self):
        for bad in ("narr-ev", "ev-list", "ev-code", ".evidence", "【证据", "[证据", "evArr"):
            self.assertNotIn(bad, self.js, bad)

    def test_narrative_html_renders_text_only(self):
        b = self._js("  function narrativeHTML(narr) {", "  // R12：追问")
        self.assertNotIn("evidence", b)
        self.assertNotIn("ev-", b)
        self.assertIn("typeof o === 'string' ? o : pick(o, ['text', 'desc'], '')", b)
        self.assertIn("if (!t) return;", b)
        self.assertIn("esc(t)", b)
        self.assertIn("narr.next_steps", b)
        self.assertIn("narr.caveat", b)

    def test_render_sections_has_no_evidence_block(self):
        b = self._js("  function renderSections(display, opts) {", "  // 六爻 / 奇门页面结果")
        self.assertNotIn("evidence", b)
        self.assertNotIn("证据", b)
        self.assertIn("renderSecLines(sec.lines)", b)
        self.assertIn("esc(title)", b)

    def test_png_has_no_evidence_and_room_copy(self):
        b = self._js("  function drawCardPNG(rec) {", "  var PROVIDERS = [")
        for bad in ("evArr", "disp.evidence", "narr-ev", "【证据", "[证据", "ev-list", "evidence"):
            self.assertNotIn(bad, b, bad)
        self.assertIn("'· ' + t", b)
        self.assertIn("本图不含 AI 文案", b)
        self.assertIn("AI 解读（已通过校验）", b)
        self.assertIn("免责声明", b)
        self.assertIn("isRoomRecord(rec) ? '直播诊断'", b)

    def test_rec_export_copy_no_evidence(self):
        b = self._js("  function recExport(records) {", "  /* ============================ Canvas 导出")
        self.assertNotIn("证据", b)
        self.assertIn("类型 / 问事 / 时间 / 倾向 / 规则盘面", b)
        self.assertIn("PNG", b)

    # ---- 2. 直播 kind_label / target ----
    def test_kind_label_static(self):
        b = self._js("  function isRoomRecord(rec) {", "  function kindLabel(rec) {")
        self.assertIn("(rec.artifact && rec.artifact.subject)", b)
        self.assertIn("subj && subj.room_id", b)
        self.assertIn("String(disp.kind_label || '') === '直播诊断'", b)
        k = self._js("  function kindLabel(rec) {", "  /* ============================ 奇门盘")
        self.assertIn("if (isRoomRecord(rec)) return '直播诊断';", k)
        for pair in ("k === 'liuyao' ? '六爻'", "k === 'qimen' ? '奇门'",
                     "k === 'plan' ? '计划诊断'", "k === 'account' ? '账户诊断'"):
            self.assertIn(pair, k, pair)

    def test_room_target_static(self):
        b = self._js("  function roomTargetFor(adv) {", "  function interpretPayload(module, rec) {")
        for m in (
            "var r = S.room;",
            "if (!r || !r.room_id) return {};",
            "if (r.adv && String(r.adv)",
            "var rid = String(r.room_id)",
            # R15：19 位 room_id 不再进 Number，纯数字字符串原样传后端（避免丢精度）
            "var t = { room_id: rid };",
            "if (r.day) t.day = String(r.day);",
            "if (r.show_id) t.show_id = String(r.show_id);",
            "if (r.name) t.ctx_name = String(r.name).slice(0, 60);",
            "return t;",
        ):
            self.assertIn(m, b, m)

    def test_interpret_payload_static(self):
        b = self._js("  function interpretPayload(module, rec) {", "  var FU_ERR_TEXT = {")
        for m in (
            "if (module === 'liuyao' || module === 'qimen') {",
            # R16：历史记录重试用同一 record / artifact_id（rec.id 兜底 artifact_id / rec.record.id）
            "var aid = rec.id || rec.artifact_id || (rec.record && rec.record.id);",
            "if (!aid) return null;",
            "return { module: module, artifact_id: aid };",
            # R16：历史记录重试优先用记录自带的 subject（同一账户/计划/直播间）
            "var subj = (rec.subject && typeof rec.subject === 'object') ? rec.subject : null;",
            "var pAdv = subj && subj.adv != null ? subj.adv : S.dg.adv;",
            "var pAd = subj && subj.ad_id != null ? subj.ad_id : S.dg.adId;",
            "return { module: 'plan', target: { adv: castCtxId(pAdv), ad_id: castCtxId(pAd) } };",
            "var aAdv = subj && subj.adv != null ? subj.adv : S.dg.adv;",
            "var target = { adv: castCtxId(aAdv) };",
            "extra = roomTargetFor(aAdv);",
            "for (var k in extra) if (Object.prototype.hasOwnProperty.call(extra, k)) target[k] = extra[k];",
            "return { module: 'account', target: target };",
        ):
            self.assertIn(m, b, m)

    def test_dgcast_static(self):
        b = self._js("  function dgCast() {", "  // plan/account 未开启")
        for m in (
            "var target = (S.dg.type === 'plan')",
            "? { adv: castCtxId(adv), ad_id: castCtxId(S.dg.adId) }",
            "if (S.dg.type !== 'plan') {",
            "var extra = roomTargetFor(adv);",
            "body: { module: S.dg.type, target: target }",
            "renderCommon('#diagResult', rec, kindLabel(rec), S.dg.type);",
        ):
            self.assertIn(m, b, m)

    # ---- 4. 入口参数判定 ----
    def test_parse_url_static(self):
        b = self._js("  function parseURL() {", "  // 内嵌模式的状态条")
        for m in (
            "var embed = p.get('embed') === '1';",
            "var viewCast = p.get('view') === 'cast';",
            # R15：modal=1（非 embed）也允许 autorun；仍保留 embed 语义
            "var modal = !embed && p.get('modal') === '1';",
            "S.embed = { on: embed, modal: modal, autorun: (embed || modal) && p.get('autorun') === '1', started: false };",
            "if (modal) {",
            "document.body.classList.add('modal-in-host');",
            "requestHostClose();",
            "var roomId = (p.get('room_id') || '').replace(/^\\s+|\\s+$/g, '');",
            "var roomDay = (p.get('day') || '').replace(/^\\s+|\\s+$/g, '');",
            "var roomShow = (p.get('show_id') || '').replace(/^\\s+|\\s+$/g, '');",
            "var roomName = (p.get('ctx_name') || '').replace(/^\\s+|\\s+$/g, '');",
            "S.room = roomId ? {",
            "room_id: roomId,",
            "day: roomDay,",
            "show_id: roomShow,",
            "name: roomName,",
            "if (ctxMod && viewCast) {",
            "if (!S.ctx && viewCast && S.room && S.room.room_id) {",
            "var mod = p.get('module') || (embed ? 'plan' : 'liuyao');",
            "if (S.room && S.room.room_id) mod = 'account';",
            "dtype: S.room && S.room.room_id ? 'account' :",
            "if (embed && viewCast) {",
            "document.body.classList.add('cast-embed');",
            "S.tab = 'diag';",
            "S.dg.type = mod;",
            "$('#diagAdv').value = S.url.adv;",
            "$('#diagAdId').value = S.url.ad_id;",
        ):
            self.assertIn(m, b, m)

    def test_room_cast_context_uses_live_room_title(self):
        """R12 收口：直播间入口的起卦预填与上下文条必须用直播间标题，不再只显示账户编号。"""
        pre = self._js("  function castPrefillQuestion() {", "  function fillQuestionIfEmpty(el, val) {")
        self.assertIn("if (c.name) who.push(c.name);", pre)
        self.assertIn("else if (c.adv && !c.name) who.push('账户 ' + c.adv);", pre)
        ctx = self._js("  function applyCastContextUI() {", "  function parseURL() {")
        self.assertIn("if (c.name) {", ctx)
        self.assertIn("title = c.name;", ctx)
        self.assertIn("(c.name ? '直播间起卦' : '账户起卦')", ctx)

    # ---- 3. 追问 UI ----
    def test_followup_ui_static(self):
        fu = self._js("  function followupHTML(rec, module) {", "  function aiCardHTML(rec, module) {")
        for m in (
            "if (!followupEligible(rec, module)) return '';",
            "aiChatOf(rec)",
            "'<div class=\"ai-followup\" data-ai-followup=\"1\">'",
            "data-fu-list=\"1\"",
            "data-fu-input=\"1\"",
            "data-fu-count=\"1\"",
            "data-fu-send=\"1\"",
            "maxlength=\"400\"",
            "aria-label=\"追问内容\"",
            "只基于本次诊断快照回答",
            "还没有追问",
            ">发送</button>",
        ):
            self.assertIn(m, fu, m)
        card = self._js("  function aiCardHTML(rec, module) {", "  function roomTargetFor(adv) {")
        self.assertIn("hs += followupHTML(rec, module);", card)
        self.assertIn("hs += '<div class=\"ai-foot hint\">", card)
        self.assertNotIn("evidence", card)
        self.assertNotIn("证据", card)

    def test_followup_send_and_bind_static(self):
        fs = self._js("  function followupSend(containerId, rec, module) {",
                      "  function bindAiCard(containerId, rec, module, targetContainerId) {")
        for m in (
            "api('/api/ai/followup', { method: 'POST', body: { record_id: String(rec.id), message: message } })",
            "box.__fuBusy = true;",
            "box.__fuBusy = false;",
            "message.length > 400",
            "inp.value = message.slice(0, 400);",
            "toast('请先输入追问内容', 'err')",
            "toast('追问内容最多 400 字，请精简后再发', 'err')",
            "toast('缺少记录 ID，无法追问；请重新生成一次 AI 诊断', 'err')",
            "j && Array.isArray(j.chat)",
            "rec.ai.chat = chat;",
            "S.dg && S.dg.record && S.dg.record.id === rec.id",
            "renderFollowupIn(containerId, rec, module);",
            "toast('已收到回答', 'ok')",
            "toast(followupErrText(e), 'err')",
            "nbtn.textContent = '发送';",
            "ninp.disabled = false;",
            "ninp.value = message;",
            "fuFocus(containerId, message);",
            "btn.innerHTML = '<span class=\"spin\"></span> 思考中…';",
        ):
            self.assertIn(m, fs, m)
        bd = self._js("  function bindAiCard(containerId, rec, module, targetContainerId) {", "  // 新出盘时：")
        for m in (
            "box.querySelector('[data-ai-followup]')",
            "inp.addEventListener('input', syncCount);",
            "e.key === 'Enter' && !e.shiftKey && !e.isComposing",
            "e.preventDefault();",
            "followupSend(containerId, rec, module);",
            "send.addEventListener('click'",
            "inp.value.length > 400",
            "inp.value = inp.value.slice(0, 400);",
            "count.textContent = inp.value.length + '/400';",
            "list.scrollTop = list.scrollHeight;",
        ):
            self.assertIn(m, bd, m)

    def test_followup_error_copy_static(self):
        ec = self._js("  var FU_ERR_TEXT = {", "  function fuFocus(")
        for m in (
            "ai_not_ready: '请先生成一次 AI 诊断再追问。',",
            "bad_request: '追问内容不合要求（最多 400 字，且不能为空），请修改后再发。',",
            "forbidden: '对应 AI 模块当前未开启，请先到「AI 设置」开启后再追问。',",
            "not_found: '这条记录不存在或已删除，请刷新记录列表后再试。',",
            "unauthorized: '登录已失效，请重新登录后再试。',",
            "rate_limited: '追问太频繁，请稍后再试。'",
            "var raw = String(errText(err) || '').replace(/^\\s+|\\s+$/g, '');",
            "if (raw && !generic) return raw;",
            "if (code && FU_ERR_TEXT[code]) return FU_ERR_TEXT[code];",
            "return raw || '追问失败，请稍后再试';",
        ):
            self.assertIn(m, ec, m)

    def test_css_followup_styles(self):
        css = self.css
        for m in (
            ".ai-followup{",
            ".fu-head{",
            ".fu-head b{",
            ".fu-list{",
            ".fu-empty{",
            ".fu-msg{",
            ".fu-msg.user{",
            ".fu-role{",
            ".fu-msg.user .fu-role{",
            ".fu-text{",
            ".fu-msg.ai .fu-text{",
            ".fu-msg.user .fu-text{",
            ".fu-form{",
            ".fu-form:focus-within{",
            ".fu-input{",
            ".fu-input::placeholder{",
            ".fu-input[disabled]{",
            ".fu-row{",
            ".fu-tip{",
            ".fu-count{",
            ".fu-row .btn[disabled]{",
            "@media (max-width:640px){",
            ".fu-list{max-height:220px}",
            ".fu-tip{display:none}",
            ".fu-row{justify-content:space-between}",
            ".fu-text{font-size:12px;padding:7px 10px}",
        ):
            self.assertIn(m, css, m)
        for bad in (".ev-list{", ".ev-code{", ".narr-ev{"):
            self.assertNotIn(bad, css, bad)


# ======================================================================
# 行为测试：把 ai.js 的真实函数片段跑在本地 Node 里（零网络、零真实配置）
# ======================================================================

_HARNESS_TMPL = r'''
(function () {
  var realSetTimeout = global.setTimeout;
  var out = { calls: [], toasts: [], fillTexts: [], focusCount: 0, blobs: 0, interpretCalls: [], seq: 0,
    synced: 0, ctxApplied: 0, diagClosed: false, diagError: false };
  var els = {};
  var body = {
    classes: [],
    classList: {
      add: function (c) { if (body.classes.indexOf(c) < 0) body.classes.push(c); },
      remove: function (c) { var i = body.classes.indexOf(c); if (i >= 0) body.classes.splice(i, 1); },
      toggle: function () {}, contains: function (c) { return body.classes.indexOf(c) >= 0; }
    },
    appendChild: function () {}, removeChild: function () {}, setAttribute: function () {}
  };
  function noop() {}
  function makeEl(id, extra) {
    var e = {
      id: String(id || ''), value: '', innerHTML: '', textContent: '', disabled: false, hidden: false,
      scrollTop: 0, scrollHeight: 321, checked: false, href: '', download: '', style: {}, attrs: {}, listeners: {},
      classList: { add: noop, remove: noop, toggle: noop, contains: function () { return false; } },
      setAttribute: function (k, v) { e.attrs[k] = v; },
      getAttribute: function (k) { return e.attrs[k] || ''; },
      addEventListener: function (ev, fn) { (e.listeners[ev] = e.listeners[ev] || []).push(fn); },
      removeEventListener: noop,
      focus: function () { out.focusCount += 1; },
      click: noop, appendChild: noop, removeChild: noop, replaceChild: noop,
      querySelector: function () { return null; },
      querySelectorAll: function () { return []; }
    };
    for (var k in (extra || {})) e[k] = extra[k];
    els['#' + String(id || '')] = e;
    return e;
  }
  function makeSub() {
    var s = {
      value: '', disabled: false, innerHTML: '', scrollTop: 0, scrollHeight: 321, listeners: {},
      addEventListener: function (ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
      focus: function () { out.focusCount += 1; },
      blur: noop
    };
    Object.defineProperty(s, 'textContent', {
      get: function () { return s._tc || ''; },
      set: function (v) { s._tc = String(v); s.innerHTML = String(v); }
    });
    return s;
  }
  function makeBox(id, withFu) {
    var box = makeEl(id);
    box.__fu = { visible: withFu !== false, inp: makeSub(), send: makeSub(), count: makeSub(), list: makeSub() };
    box.querySelector = function (sel) {
      var f = box.__fu;
      if (!f.visible) return null;
      if (sel === '[data-ai-followup]') return box;
      if (sel === '[data-fu-input]') return f.inp;
      if (sel === '[data-fu-send]') return f.send;
      if (sel === '[data-fu-count]') return f.count;
      if (sel === '[data-fu-list]') return f.list;
      return null;
    };
    return box;
  }
  function ctx2d() {
    var c = { fillStyle: '', strokeStyle: '', lineWidth: 0, font: '', textAlign: 'left', textBaseline: 'alphabetic', globalAlpha: 1 };
    ['scale', 'fillRect', 'strokeRect', 'clearRect', 'beginPath', 'closePath', 'fill', 'stroke', 'moveTo',
      'lineTo', 'arcTo', 'arc', 'quadraticCurveTo', 'bezierCurveTo', 'save', 'restore', 'setLineDash', 'clip',
      'translate', 'rotate', 'drawImage'].forEach(function (m) { c[m] = function () {}; });
    c.fillText = function (text) { out.fillTexts.push(String(text)); };
    c.measureText = function (t) { return { width: String(t == null ? '' : t).length * 12 }; };
    c.createLinearGradient = function () { return { addColorStop: function () {} }; };
    return c;
  }
  var document = {
    body: body,
    readyState: 'complete',
    getElementById: function (id) { return els['#' + id] || null; },
    querySelector: function (sel) { return els[sel] || null; },
    querySelectorAll: function () { return []; },
    addEventListener: noop,
    createElement: function (tag) {
      if (tag === 'canvas') {
        return {
          width: 0, height: 0,
          getContext: function () { return ctx2d(); },
          toBlob: function (cb) { out.blobs += 1; cb({ size: 1 }); }
        };
      }
      return makeEl('__' + tag + '__' + (out.seq = (out.seq || 0) + 1));
    }
  };
  var window = { location: { search: '', href: 'http://127.0.0.1/ai', pathname: '/ai', hash: '' },
    addEventListener: noop, open: function () { return null; }, setTimeout: function (fn) { fn(); return 0; } };
  var URL = { createObjectURL: function () { return 'blob:fake'; }, revokeObjectURL: noop };
  var S = {
    tab: 'cast', settings: null, embed: null, room: null, url: null, ctx: null, castView: false,
    dg: { type: 'plan', busy: false, record: null, adv: null, adId: null, autorun: false },
    ly: { question: '', record: null }, qm: { question: '', record: null }
  };
  global.S = S;
  global.document = document;
  global.window = window;
  global.URL = URL;
  global.setTimeout = function (fn) { fn(); return 0; };
  global.clearTimeout = noop;
  ['diagAdv', 'diagAdId', 'diagGo', 'diagType', 'diagResult', 'diagResultCard', 'lyResult', 'lyAI',
    'qmResult', 'qmAI'].forEach(function (id) { makeEl(id); });
  out.bodyClasses = body.classes;

  var STUB = {
    api: function (path, opts) {
      out.calls.push({ path: path, opts: opts });
      return out.apiImpl ? out.apiImpl(path, opts) : Promise.resolve({});
    },
    toast: function (msg, type) { out.toasts.push({ msg: String(msg), type: type || 'ok' }); },
    switchTab: function (name) { S.tab = name; },
    syncDiagType: function () { out.synced = (out.synced || 0) + 1; },
    applyCastContextUI: function () { out.ctxApplied = (out.ctxApplied || 0) + 1; },
    maybeServiceBar: noop,
    renderDiagError: function () { out.diagError = true; },
    embedSay: noop,
    embedPlaceholder: noop,
    loadSettings: function () { return Promise.resolve(S.settings); },
    bindEvents: noop,
    renderDiagClosed: function () { out.diagClosed = true; },
    interpret: function (module, payload, containerId) { out.interpretCalls.push({ module: module, payload: payload, cid: containerId }); },
    closeModal: noop,
    confirmModal: function () { return Promise.resolve(true); },
    copyText: function () { return Promise.resolve(); }
  };

  var PRE_NAMES = ['api', 'toast', 'switchTab', 'applyCastContextUI', 'syncDiagType', 'maybeServiceBar',
    'renderDiagError', 'embedSay', 'embedPlaceholder', 'loadSettings', 'bindEvents', 'renderDiagClosed',
    'interpret', 'closeModal', 'confirmModal', 'copyText'];
  var pre = PRE_NAMES.map(function (n) { return 'var ' + n + ' = STUB.' + n + ';'; }).join('\n');
  var PARTS = __PARTS__;
  var EXPORTS = __EXPORTS__;
  var F = new Function('STUB', pre + '\n' + PARTS.join('\n') + '\nreturn ' + EXPORTS + ';')(STUB);

  function tick() { return new Promise(function (r) { realSetTimeout(r, 0); }); }
  function deferred() {
    var d = {};
    d.promise = new Promise(function (res, rej) { d.resolve = res; d.reject = rej; });
    return d;
  }
  function roomObj(over) {
    var r = { room_id: '2002', day: '2026-12-27', show_id: 'show_9', name: '直播间A', adv: '1001' };
    for (var k in (over || {})) r[k] = over[k];
    return r;
  }
  function legacyNarr() {
    return {
      summary: '自然叙事摘要',
      observations: ['观察一', { text: '观察二', evidence: ['E1', 'E2'] }, { text: '字符串观察三', evidence: ['E3'] }],
      next_steps: ['先查定向'],
      caveat: '数据口径以平台为准',
      tone_label: '表现良好',
      source: 'ai_validated',
      tone: 'good'
    };
  }
  function okRec() {
    var r = {
      id: 'rec-plan-1', kind: 'plan', title: '', question: '为什么点击率低', tone_label: '表现良好',
      created_at: '2026-12-27T10:00:00+08:00',
      subject: { adv: 1001, ad_id: 999 },
      artifact: {
        module: 'plan', title: '计划复盘',
        display: {
          kind: 'plan', kind_label: '计划诊断', title: '计划复盘', tone_label: '表现良好',
          sections: [
            { key: 'basic', title: '基础数据', lines: [{ label: '消耗', value: '1200.5 元' }, { label: '点击率', value: '1.8%' }], evidence: ['E1 消耗=1200.5'] },
            { key: 'params', title: '账户参数', lines: ['预算 300 元', '出价 1.20 元'] }
          ],
          caveat: '数据仅供参考',
          evidence: ['E1 消耗=1200.5', 'E2 点击率=1.8%']
        }
      },
      ai_status: 'ok',
      ai: { status: 'ok', narrative: legacyNarr() }
    };
    return r;
  }
  function mk(over) {
    var r = okRec();
    for (var k in (over || {})) r[k] = over[k];
    return r;
  }
  function roomRec() {
    var r = okRec();
    r.kind = 'account';
    r.subject = { adv: 1001, room_id: 2002, day: '2026-12-27', show_id: 'show_9', ctx_name: '直播间A' };
    r.artifact.module = 'account';
    r.artifact.title = '直播复盘';
    r.artifact.display.kind = 'account';
    r.artifact.display.kind_label = '直播诊断';
    r.artifact.display.title = '直播复盘';
    return r;
  }

  var D = {};

  // ---------- 1. kindLabel ----------
  D.kind = {
    liuyao: F.kindLabel({ kind: 'liuyao' }),
    qimen: F.kindLabel({ kind: 'qimen' }),
    plan: F.kindLabel({ kind: 'plan' }),
    accountNoRoom: F.kindLabel({ kind: 'account', subject: { adv: 1001 } }),
    roomLegacy: F.kindLabel({ kind: 'account', subject: { adv: 1001, room_id: 2002 } }),
    roomNew: F.kindLabel({ kind: 'account', subject: { adv: 1001 }, artifact: { display: { kind_label: '直播诊断' } } }),
    roomLegacyNoKind: F.kindLabel({ artifact: { display: { kind_label: '直播诊断' } } }),
    roomArtifactSubject: F.kindLabel({ kind: 'account', artifact: { subject: { room_id: 2002 }, display: { kind: 'account', kind_label: '账户诊断' } } }),
    oldLiuyaoWithDisplayLabel: F.kindLabel({ kind: 'liuyao', subject: { adv: 1 }, artifact: { display: { kind: 'liuyao', kind_label: '账户诊断', title: '六爻' } } }),
    unknown: F.kindLabel({})
  };

  // ---------- 2. renderSections / narrativeHTML ----------
  D.sections = {
    planBlock: F.renderSections(okRec().artifact.display, {}),
    legacyWithEvidence: F.renderSections({ evidence: ['E9 旧证据'], sections: [{ title: '旧区块', lines: ['旧行'], evidence: ['E9'] }] }, {}),
    skipRe: F.renderSections({ sections: [{ title: '六爻盘面', lines: ['x'] }, { title: '基础数据', lines: ['y'] }] }, { skipRe: /六爻/ }),
    empty: F.renderSections(null, {})
  };
  D.narr = {
    legacy: F.narrativeHTML(legacyNarr()),
    mixed: F.narrativeHTML({ summary: '新摘要', observations: ['观察甲', { text: '观察乙' }, { desc: '观察丙' }, null, '', { evidence: ['E2'] }, 5], next_steps: ['先查定向', '再查素材'], caveat: '数据口径以平台为准' }),
    plain: F.narrativeHTML('一句话结论'),
    empty: F.narrativeHTML(null)
  };

  // ---------- 3. 追问资格 / 聊天过滤 / 文案 ----------
  D.fuElig = {
    planOk: F.followupEligible(okRec(), 'plan'),
    planOkNoModule: F.followupEligible(okRec()),
    planOkWrongModule: F.followupEligible(okRec(), 'liuyao'),
    planRejected: F.followupEligible(mk({ id: 'r2', ai_status: 'rejected', ai: { status: 'rejected', narrative: legacyNarr() } }), 'plan'),
    planFailed: F.followupEligible(mk({ id: 'r3', ai_status: 'failed', ai: { status: 'failed' } }), 'plan'),
    planOff: F.followupEligible(mk({ id: 'r4', ai_status: 'off', ai: { status: 'off' } }), 'plan'),
    planLocal: F.followupEligible(mk({ id: 'r5', ai_status: 'local_fallback', ai: { status: 'local_fallback' } }), 'plan'),
    accountOk: F.followupEligible(roomRec(), 'account'),
    accountWrongModule: F.followupEligible(roomRec(), 'liuyao'),
    liuyao: F.followupEligible(mk({ id: 'r6', kind: 'liuyao', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } }), 'liuyao'),
    qimen: F.followupEligible(mk({ id: 'r7', kind: 'qimen', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } }), 'qimen'),
    nullRec: F.followupEligible(null, 'plan'),
    roomLegacy: F.followupEligible({ id: 'r8', kind: 'account', subject: { adv: 1001, room_id: 2002 }, ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } }, 'account'),
    artifactKindOnly: F.followupEligible({ id: 'r9', artifact: { kind: 'plan', display: { kind: 'plan', sections: [] } }, ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } }, 'plan'),
    // R16：ok 但 narrative 缺失/非 ai_validated 不再算可追问
    roomLegacyNoNarr: F.followupEligible({ id: 'r10', kind: 'account', subject: { adv: 1001, room_id: 2002 }, ai_status: 'ok', ai: { status: 'ok', narrative: { summary: '旧本地摘要', source: 'local_template' } } }, 'account')
  };
  D.aiChat = {
    malformed: F.aiChatOf((function () {
      var r = mk({ id: 'r-chat-mal' });
      r.ai = { status: 'ok', narrative: legacyNarr(), chat: [
        null, undefined, 42, 'str', [], {},
        { role: 'system', content: '系统提示' },
        { role: 'tool', content: '工具' },
        { role: 'user', content: '  保留问题  ' },
        { content: '缺角色' },
        { role: 'assistant', content: '有效回答' },
        { role: 'user', content: '   ' },
        { role: 'assistant', content: 5 },
        { role: 'user', content: '<img src=x onerror=1>' }
      ] };
      return r;
    })()),
    noAi: F.aiChatOf({ id: 'x' }),
    chatNotArray: F.aiChatOf({ id: 'x', ai: { chat: 'nope' } }),
    empty: F.aiChatOf({ id: 'x', ai: {} }),
    nullRec: F.aiChatOf(null)
  };

  D.err = {
    serverNotReady: F.followupErrText({ code: 'ai_not_ready', status: 409, message: '请先生成一次 AI 诊断再追问' }),
    codeNotReady: F.followupErrText({ code: 'ai_not_ready' }),
    syncNotReady: F.followupErrText({ code: 'ai_not_ready', message: '请求失败（409）' }),
    serverForbidden: F.followupErrText({ code: 'forbidden', status: 403, message: '对应 AI 模块未开启' }),
    codeForbidden: F.followupErrText({ code: 'forbidden' }),
    serverBadReq: F.followupErrText({ code: 'bad_request', status: 400, message: '追问内容不能为空' }),
    codeBadReq: F.followupErrText({ code: 'bad_request' }),
    genericBadReq: F.followupErrText({ code: 'bad_request', message: '请求失败（400）' }),
    tooLong: F.followupErrText({ code: 'bad_request', message: '追问内容最多 400 字' }),
    status400Unknown: F.followupErrText({ code: 'something_else', status: 400 }),
    status500: F.followupErrText({ code: 'boom', status: 500 }),
    notFoundMessage: F.followupErrText({ code: 'not_found', status: 404, message: '记录不存在' }),
    codeNotFound: F.followupErrText({ code: 'not_found' }),
    unauthorized: F.followupErrText({ status: 401, message: '登录已失效' }),
    codeUnauthorized: F.followupErrText({ code: 'unauthorized' }),
    rateLimited: F.followupErrText({ code: 'rate_limited' }),
    networkMsg: F.followupErrText({ message: '网络连接失败，请稍后重试' }),
    unknown: F.followupErrText({}),
    undef: F.followupErrText(undefined),
    plain: F.followupErrText('失败'),
    networkError: F.followupErrText(new Error('network')),
    genericHttp: F.followupErrText({ message: 'HTTP 502' })
  };

  // ---------- 4. interpretPayload / roomTargetFor ----------
  function ip(module, recId) { return F.interpretPayload(module, { id: recId || 'rec-1' }); }
  D.interpret = {
    liuyao: ip('liuyao', 'ly-1'),
    qimen: ip('qimen', 'qm-1'),
    plan: (function () { S.room = roomObj(); S.dg.adv = '1001'; S.dg.adId = '999'; return ip('plan', 'p-1'); })(),
    accountRoom: (function () { S.room = roomObj(); S.dg.adv = '1001'; S.dg.adId = ''; return ip('account', 'a-1'); })(),
    accountRoomAdvSpaces: (function () { S.room = roomObj({ adv: ' 1001 ' }); S.dg.adv = '1001'; return ip('account', 'a-1'); })(),
    accountRoomMismatch: (function () { S.room = roomObj(); S.dg.adv = '1002'; return ip('account', 'a-1'); })(),
    accountRoomNoUrlAdv: (function () { S.room = roomObj({ adv: '' }); S.dg.adv = '1001'; return ip('account', 'a-1'); })(),
    accountNoRoom: (function () { S.room = null; S.dg.adv = '1001'; return ip('account', 'a-1'); })(),
    accountRoomNoDayShow: (function () { S.room = { room_id: '2002', day: '', show_id: '', name: '' }; S.dg.adv = '1001'; return ip('account', 'a-1'); })(),
    accountRoomNonNumericId: (function () { S.room = { room_id: 'room-abc', day: '2026-12-27', show_id: 'show_9', name: '直播间A' }; S.dg.adv = '1001'; return ip('account', 'a-1'); })(),
    accountRoomShowIdNumericString: (function () { S.room = { room_id: '2002', day: '2026-12-27', show_id: '9000000000000000001', name: '直播间A' }; S.dg.adv = '1001'; return ip('account', 'a-1'); })(),
    accountRoomCtxTrunc: (function () { S.room = { room_id: '2002', day: '', show_id: '', name: new Array(81).join('直') }; S.dg.adv = '1001'; return ip('account', 'a-1'); })(),
    accountRoomZeroPaddedId: (function () { S.room = { room_id: '002002', day: '', show_id: '', name: '' }; S.dg.adv = '1001'; return ip('account', 'a-1'); })()
  };
  S.room = null; S.dg.adv = null; S.dg.adId = null;

  // ---------- 5. maybeAutoAI ----------
  D.maybeAuto = (function () {
    var r = {};
    function reset(settings, rec) {
      S.settings = settings;
      S.dg.record = rec || null;
      S.ly.record = null;
      S.qm.record = null;
      out.interpretCalls = [];
    }
    function run() { return out.interpretCalls.slice(); }
    reset(null); F.maybeAutoAI('plan', { adv: 1 }, '#diagResult'); r.settingsNull = run();
    reset({ modules: { plan: { enabled: true, auto: true } } }); F.maybeAutoAI('plan', { adv: 1 }, '#diagResult'); r.enabledAuto = run();
    reset({ modules: { plan: { enabled: true, auto: false } } }); F.maybeAutoAI('plan', { adv: 1 }, '#diagResult'); r.autoOff = run();
    reset({ modules: { plan: { enabled: false, auto: true } } }); F.maybeAutoAI('plan', { adv: 1 }, '#diagResult'); r.enabledOff = run();
    reset({ modules: { plan: { enabled: 1, auto: 1 } } }); F.maybeAutoAI('plan', { adv: 1 }, '#diagResult'); r.enabledOne = run();
    reset({ modules: { plan: { enabled: true, auto: true } } }, okRec()); F.maybeAutoAI('plan', { adv: 1 }, '#diagResult'); r.alreadyOk = run();
    reset({ modules: { plan: { enabled: true, auto: true } } }, mk({ id: 'r-rej', ai_status: 'rejected', ai: { status: 'rejected' } })); F.maybeAutoAI('plan', { adv: 1 }, '#diagResult'); r.rejectedRec = run();
    reset({ modules: { account: { enabled: true, auto: true } } }); S.room = roomObj(); S.dg.adv = '1001'; S.dg.adId = '';
    F.maybeAutoAI('account', { adv: 1001 }, '#diagResult'); r.account = run();
    S.room = null; S.dg.adv = null; S.dg.adId = null; S.dg.record = null; S.settings = null;
    // R17 热修：另一模块遗留的上一条 ok 记录不能让本次新出盘跳过自动解读。
    var autoDiv = { modules: { liuyao: { enabled: true, auto: true }, qimen: { enabled: true, auto: true } } };
    reset(autoDiv);
    S.ly.record = mk({ id: 'ly-old-ok', kind: 'liuyao', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } });
    S.qm.record = mk({ id: 'qm-new', kind: 'qimen', ai_status: 'off', ai: { status: 'off' } });
    F.maybeAutoAI('qimen', { module: 'qimen', artifact_id: 'qm-new' }, '#qmResult');
    r.crossModuleQimen = run();
    reset(autoDiv);
    S.qm.record = mk({ id: 'qm-old-ok', kind: 'qimen', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } });
    S.ly.record = mk({ id: 'ly-new', kind: 'liuyao', ai_status: 'off', ai: { status: 'off' } });
    F.maybeAutoAI('liuyao', { module: 'liuyao', artifact_id: 'ly-new' }, '#lyResult');
    r.crossModuleLiuyao = run();
    reset(autoDiv);
    S.qm.record = mk({ id: 'qm-ok', kind: 'qimen', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } });
    F.maybeAutoAI('qimen', { module: 'qimen', artifact_id: 'qm-ok' }, '#qmResult');
    r.currentOk = run();
    reset(autoDiv);
    S.qm.record = mk({ id: 'qm-old-ok', kind: 'qimen', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } });
    F.maybeAutoAI('qimen', { module: 'qimen', artifact_id: 'qm-new' }, '#qmResult');
    r.staleSameModuleId = run();
    S.settings = null; S.ly.record = null; S.qm.record = null; S.dg.record = null;
    return r;
  })();

  // ---------- 6. AI 卡（ok / rejected / failed / local / off / 追问） ----------
  D.card = {
    okPlan: F.aiCardHTML(okRec(), 'plan'),
    okRoom: F.aiCardHTML(roomRec(), 'account'),
    okLiuyao: F.aiCardHTML(mk({ id: 'ly-1', kind: 'liuyao', subject: { question: '起卦' }, ai_status: 'ok', ai: { status: 'ok', narrative: { summary: '卦象摘要', observations: ['爻象观察'], next_steps: ['按规则'], caveat: '', source: 'ai_validated' } }, artifact: { kind: 'liuyao', display: { kind: 'liuyao', title: '本卦' } } }), 'liuyao'),
    okQimen: F.aiCardHTML(mk({ id: 'qm-1', kind: 'qimen', subject: {}, ai_status: 'ok', ai: { status: 'ok', narrative: { summary: '局象摘要', observations: ['九宫观察'], source: 'ai_validated' } }, artifact: { kind: 'qimen', display: { kind: 'qimen', title: '阳遁九局' } } }), 'qimen'),
    rejected: F.aiCardHTML(mk({ id: 'r-rej', ai_status: 'rejected', ai: { status: 'rejected', rejection_codes: ['tone_mismatch'], message: '模型给出的倾向判断与规则盘面不一致，本次未通过校验，未生成解读。', narrative: { summary: '本地回退摘要', observations: ['规则观察'], source: 'local_template' } } }), 'plan'),
    failed: F.aiCardHTML(mk({ id: 'r-fail', ai_status: 'failed', ai: { status: 'failed', message: '模型请求超时', narrative: null } }), 'plan'),
    local: F.aiCardHTML(mk({ id: 'r-local', ai_status: 'local_fallback', ai: { status: 'local_fallback', message: '尚未配置模型', narrative: null } }), 'plan'),
    off: F.aiCardHTML(mk({ id: 'r-off', ai_status: 'off', ai: { status: 'off', narrative: null } }), 'plan'),
    chatPlan: F.aiCardHTML(mk({ id: 'r-chat', ai: { status: 'ok', narrative: legacyNarr(), chat: [{ role: 'user', content: '为何点击率低' }, { role: 'assistant', content: '先查人群定向。' }] } }), 'plan'),
    chatXss: F.aiCardHTML(mk({ id: 'r-xss', ai: { status: 'ok', narrative: legacyNarr(), chat: [{ role: 'user', content: '<b>为何<b>' }, { role: 'assistant', content: '<img src=x onerror=1>' }] } }), 'plan'),
    chatMalformed: F.aiCardHTML(mk({ id: 'r-mal', ai: { status: 'ok', narrative: legacyNarr(), chat: [null, 'x', { role: 'system', content: '系统' }, { role: 'tool', content: '工具' }, { role: 'user', content: '  保留问题  ' }, { role: 'assistant', content: '有效回答' }, { role: 'user', content: '   ' }, { role: 'assistant', content: 5 }, { role: 'user', content: '<img src=x onerror=1>' }] } }), 'plan'),
    chatNotArray: F.aiCardHTML(mk({ id: 'r-na', ai: { status: 'ok', narrative: legacyNarr(), chat: 'not-array' } }), 'plan'),
    chatEmpty: F.aiCardHTML(mk({ id: 'r-empty', ai: { status: 'ok', narrative: legacyNarr(), chat: [] } }), 'plan'),
    accountNoRoom: F.aiCardHTML({ id: 'r-acct', kind: 'account', subject: { adv: 1001 }, artifact: { kind: 'account', display: { kind: 'account', kind_label: '账户诊断', title: '账户复盘', sections: [], tone_label: '' } }, ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } }, 'account'),
    legacyArtifactKind: F.aiCardHTML({ id: 'legacy-art', artifact: { kind: 'plan', display: { title: '计划复盘', kind_label: '计划诊断', sections: [], tone_label: '' } }, subject: { adv: 1001 }, ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } }, 'plan')
  };
  S.settings = { modules: { plan: { enabled: true }, account: { enabled: true } } };
  D.card.rejectedEnabled = F.aiCardHTML(mk({ id: 'r-rej2', ai_status: 'rejected', ai: { status: 'rejected', rejection_codes: ['tone_mismatch'], message: '模型给出的倾向判断与规则盘面不一致，本次未通过校验，未生成解读。', narrative: { summary: '本地回退摘要', source: 'local_template' } } }), 'plan');
  D.card.okPlanEnabled = F.aiCardHTML(okRec(), 'plan');
  S.settings = null;

  // ---------- 7. parseURL ----------
  function parse(url) {
    window.location.search = url;
    body.classes.length = 0;
    out.ctxApplied = 0; out.synced = 0;
    S.embed = null; S.room = null; S.url = null; S.ctx = null; S.castView = false; S.tab = 'cast';
    S.dg.type = 'plan'; S.dg.autorun = false;
    els['#diagAdv'].value = ''; els['#diagAdId'].value = '';
    F.parseURL();
    return {
      tab: S.tab, dtype: S.dg.type, urlDtype: S.url && S.url.dtype,
      adv: els['#diagAdv'].value, adId: els['#diagAdId'].value,
      room: S.room, ctx: S.ctx, embed: S.embed, body: body.classes.slice(),
      ctxApplied: out.ctxApplied || 0, synced: out.synced || 0
    };
  }
  D.parse = {
    embedRoom: parse('?embed=1&autorun=1&room_id=2002&day=2026-12-27&show_id=show_9&ctx_name=%E7%9B%B4%E6%92%AD%E9%97%B4A&adv=1001'),
    embedAuto0: parse('?embed=1&autorun=0&room_id=2002&adv=1001'),
    embedAuto2: parse('?embed=1&autorun=2&room_id=2002&adv=1001'),
    embedNoModule: parse('?embed=1&adv=1001'),
    embedPlan: parse('?embed=1&module=plan&adv=1001&ad_id=999'),
    embedCast: parse('?embed=1&view=cast&window=popup&adv=1001'),
    embedCastRoom: parse('?embed=1&view=cast&room_id=2002&adv=1001&ctx_name=roomA'),
    castRoom: parse('?view=cast&room_id=2002&adv=1001'),
    castRoomWithModule: parse('?view=cast&module=plan&adv=1001&room_id=2002'),
    castPlan: parse('?view=cast&module=plan&adv=1001&ad_id=999&ctx_name=name'),
    castAccount: parse('?view=cast&module=account&adv=1001&ctx_name=name&ctx_acct=acct'),
    planNoView: parse('?module=plan&adv=1001&ad_id=999&ctx_name=name'),
    accountNoView: parse('?module=account&adv=1001'),
    roomOnly: parse('?room_id=2002'),
    roomAdvOnly: parse('?room_id=2002&adv=1001'),
    roomWithModulePlan: parse('?room_id=2002&module=plan&adv=1001&ad_id=999'),
    roomPadded: parse('?room_id=%20%202002%20%20&day=%202026-12-27%20&show_id=%20show_9%20&ctx_name=%20%20roomA%20%20&adv=%201001%20'),
    empty: parse(''),
    qimen: parse('?module=qimen'),
    records: parse('?module=records'),
    settings: parse('?module=settings')
  };

  // ---------- 8. 追问行为（异步） ----------
  async function fuCases() {
    var r = {};
    function resetOut() { out.calls = []; out.toasts = []; out.focusCount = 0; out.apiImpl = null; S.dg.record = null; }

    // bind：截断、计数、滚动、Shift+Enter / IME / 回车发送
    resetOut();
    var recBind = mk({ id: 'rec-bind', ai: { status: 'ok', narrative: legacyNarr() } });
    makeBox('fuBind', true);
    F.bindAiCard('#fuBind', recBind, 'plan');
    var inp = RES.fu('fuBind', 'inp'), send = RES.fu('fuBind', 'send'), count = RES.fu('fuBind', 'count'), list = RES.fu('fuBind', 'list');
    var rb = { truncLen: null, count0: '', listScrollTop: null, inputCount: '', shiftCalls: 0, composingCalls: 0 };
    inp.value = new Array(406).join('问');
    inp.listeners.input[0]();
    rb.truncLen = inp.value.length;
    rb.count0 = count.textContent;
    rb.listScrollTop = list.scrollTop;
    inp.value = '短问题';
    inp.listeners.input[0]();
    rb.inputCount = count.textContent;
    var prevented = 0;
    var ev = { key: 'Enter', shiftKey: true, isComposing: false, preventDefault: function () { prevented += 1; } };
    inp.listeners.keydown[0](ev);
    rb.shiftCalls = out.calls.length;
    rb.shiftPrevented = prevented;
    ev = { key: 'Enter', shiftKey: false, isComposing: true, preventDefault: function () { prevented += 1; } };
    inp.listeners.keydown[0](ev);
    rb.composingCalls = out.calls.length;
    rb.composingPrevented = prevented;
    var dEnter = deferred();
    out.apiImpl = function () { return dEnter.promise; };
    inp.listeners.keydown[0]({ key: 'Enter', shiftKey: false, isComposing: false, preventDefault: function () { prevented += 1; } });
    rb.enterPrevented = prevented;
    rb.busyAfterEnter = !!RES.q('fuBind').__fuBusy;
    rb.sendInnerAfterEnter = send.innerHTML;
    rb.inpDisabledAfterEnter = inp.disabled;
    rb.enterCall = out.calls.slice();
    dEnter.resolve({ ok: true, record_id: 'rec-bind', reply: '回车回答', chat: [{ role: 'user', content: '短问题' }, { role: 'assistant', content: '回车回答' }] });
    await tick();
    rb.chatAfterEnter = recBind.ai.chat;
    rb.toastsAfterEnter = out.toasts.slice();
    rb.busyFinal = !!RES.q('fuBind').__fuBusy;
    r.bind = rb;

    // 空消息
    resetOut();
    var recEmpty = mk({ id: 'rec-empty' });
    makeBox('fuEmpty', true);
    F.bindAiCard('#fuEmpty', recEmpty, 'plan');
    RES.fu('fuEmpty', 'inp').value = '   ';
    RES.fu('fuEmpty', 'send').listeners.click[0]();
    r.empty = { calls: out.calls.length, toasts: out.toasts.slice(), focus: out.focusCount };

    // 超长（401 字）截断到 400 并提示
    resetOut();
    var recLong = mk({ id: 'rec-long' });
    makeBox('fuLong', true);
    F.bindAiCard('#fuLong', recLong, 'plan');
    RES.fu('fuLong', 'inp').value = new Array(402).join('长');
    RES.fu('fuLong', 'send').listeners.click[0]();
    r.tooLong = { calls: out.calls.length, toasts: out.toasts.slice(), inpLen: RES.fu('fuLong', 'inp').value.length, focus: out.focusCount };

    // 缺记录 ID
    resetOut();
    makeBox('fuNoId', true);
    F.bindAiCard('#fuNoId', { id: '', kind: 'plan', ai_status: 'ok', ai: { status: 'ok' } }, 'plan');
    RES.fu('fuNoId', 'inp').value = '问题';
    RES.fu('fuNoId', 'send').listeners.click[0]();
    r.noId = { calls: out.calls.length, toasts: out.toasts.slice(), inpDisabled: RES.fu('fuNoId', 'inp').disabled, focus: out.focusCount };

    // 成功：服务端返回完整 chat；发送中禁用 + 双击防抖；同步 S.dg.record.ai.chat
    resetOut();
    var recOk = mk({ id: 'rec-plan-1', ai: { status: 'ok', narrative: legacyNarr(), chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] } });
    S.dg.record = { id: 'rec-plan-1', kind: 'plan', ai: { status: 'ok', chat: [] } };
    makeBox('fuOk', true);
    F.bindAiCard('#fuOk', recOk, 'plan');
    var boxOk = RES.q('fuOk');
    RES.fu('fuOk', 'inp').value = ' 新问题 \r\n第二行 ';
    var d1 = deferred();
    out.apiImpl = function () { return d1.promise; };
    RES.fu('fuOk', 'send').listeners.click[0]();
    var mid = {
      busy: !!boxOk.__fuBusy, inpDisabled: RES.fu('fuOk', 'inp').disabled,
      sendDisabled: RES.fu('fuOk', 'send').disabled, sendInner: RES.fu('fuOk', 'send').innerHTML,
      calls: out.calls.slice()
    };
    RES.fu('fuOk', 'send').listeners.click[0]();
    mid.callsAfterSecondClick = out.calls.length;
    d1.resolve({ ok: true, record_id: 'rec-plan-1', reply: '新回答', chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }, { role: 'user', content: '新问题\n第二行' }, { role: 'assistant', content: '新回答' }] });
    await tick();
    r.okChat = { mid: mid, chat: recOk.ai.chat, sameRefAsDg: S.dg.record.ai.chat === recOk.ai.chat, busyFinal: !!boxOk.__fuBusy, toasts: out.toasts.slice() };

    // 成功但服务端只回 reply（无 chat）：本地追加 user + assistant
    resetOut();
    var recRep = mk({ id: 'rec-reply', ai: { status: 'ok', narrative: legacyNarr(), chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] } });
    makeBox('fuReply', true);
    F.bindAiCard('#fuReply', recRep, 'plan');
    RES.fu('fuReply', 'inp').value = '只问一句';
    out.apiImpl = function () { return Promise.resolve({ ok: true, record_id: 'rec-reply', reply: '仅回复' }); };
    RES.fu('fuReply', 'send').listeners.click[0]();
    await tick();
    r.replyOnly = { chat: recRep.ai.chat, toasts: out.toasts.slice() };

    // 成功但连 reply 都没有：assistant 内容补空串
    resetOut();
    var recNoRep = mk({ id: 'rec-noreply', ai: { status: 'ok', narrative: legacyNarr(), chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] } });
    makeBox('fuNoRep', true);
    F.bindAiCard('#fuNoRep', recNoRep, 'plan');
    RES.fu('fuNoRep', 'inp').value = '无回复内容';
    out.apiImpl = function () { return Promise.resolve({ ok: true }); };
    RES.fu('fuNoRep', 'send').listeners.click[0]();
    await tick();
    r.replyMissing = { chat: recNoRep.ai.chat, toasts: out.toasts.slice() };

    // 失败：服务端中文 message 优先；恢复输入框、按钮、焦点；聊天不变
    resetOut();
    var recErr = mk({ id: 'rec-err', ai: { status: 'ok', narrative: legacyNarr(), chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] } });
    makeBox('fuErr', true);
    F.bindAiCard('#fuErr', recErr, 'plan');
    RES.fu('fuErr', 'inp').value = '再问一次';
    var d2 = deferred();
    out.apiImpl = function () { return d2.promise; };
    RES.fu('fuErr', 'send').listeners.click[0]();
    var eMid = { busy: !!RES.q('fuErr').__fuBusy, inpDisabled: RES.fu('fuErr', 'inp').disabled, sendDisabled: RES.fu('fuErr', 'send').disabled };
    d2.reject({ code: 'ai_not_ready', status: 409, message: '请先生成一次 AI 诊断再追问' });
    await tick();
    r.errServer = {
      mid: eMid,
      after: {
        busy: !!RES.q('fuErr').__fuBusy, inpDisabled: RES.fu('fuErr', 'inp').disabled,
        inpValue: RES.fu('fuErr', 'inp').value, sendDisabled: RES.fu('fuErr', 'send').disabled,
        sendText: RES.fu('fuErr', 'send').textContent, sendInner: RES.fu('fuErr', 'send').innerHTML,
        focus: out.focusCount, toasts: out.toasts.slice(), chat: recErr.ai.chat
      }
    };

    // 失败：只有错误码（无中文 message）→ FU_ERR_TEXT 兜底
    resetOut();
    var recErr2 = mk({ id: 'rec-err2', ai: { status: 'ok', narrative: legacyNarr(), chat: [] } });
    makeBox('fuErr2', true);
    F.bindAiCard('#fuErr2', recErr2, 'plan');
    RES.fu('fuErr2', 'inp').value = '问题二';
    out.apiImpl = function () { return Promise.reject({ code: 'ai_not_ready' }); };
    RES.fu('fuErr2', 'send').listeners.click[0]();
    await tick();
    r.errCode = { toasts: out.toasts.slice(), busy: !!RES.q('fuErr2').__fuBusy, inpDisabled: RES.fu('fuErr2', 'inp').disabled, chat: recErr2.ai.chat };

    // 防重复提交：__fuBusy 时直接返回
    resetOut();
    var boxBusy = makeBox('fuBusy', true);
    boxBusy.__fuBusy = true;
    F.followupSend('#fuBusy', mk({ id: 'rec-busy' }), 'plan');
    r.busyGuard = { calls: out.calls.length, toasts: out.toasts.slice(), stillBusy: !!boxBusy.__fuBusy };

    // 非 plan/account（无追问 UI）：不绑定任何监听
    resetOut();
    makeBox('fuNone', false);
    F.bindAiCard('#fuNone', okRec(), 'plan');
    r.noUi = {
      inpListeners: Object.keys(RES.fu('fuNone', 'inp').listeners).length,
      sendListeners: Object.keys(RES.fu('fuNone', 'send').listeners).length,
      calls: out.calls.length
    };
    return r;
  }

  // ---------- 9. dgCast（异步） ----------
  async function dgCases() {
    var r = {};
    function setup(room, type, adv, adId, impl) {
      S.embed = null; S.room = room; S.url = null; S.ctx = null; S.castView = false;
      S.dg.type = type; S.dg.busy = false; S.dg.record = null; S.dg.adv = null; S.dg.adId = null;
      out.calls = []; out.toasts = []; out.diagClosed = false; out.diagError = false;
      els['#diagAdv'].value = adv; els['#diagAdId'].value = adId;
      els['#diagGo'].disabled = false; els['#diagGo'].innerHTML = ''; els['#diagGo'].textContent = '';
      els['#diagResult'].innerHTML = '';
      out.apiImpl = impl;
      F.dgCast();
    }
    function snap() {
      return {
        calls: out.calls.slice(), toasts: out.toasts.slice(), html: els['#diagResult'].innerHTML,
        recordId: S.dg.record && S.dg.record.id, busy: S.dg.busy,
        goDisabled: els['#diagGo'].disabled, goText: els['#diagGo'].textContent,
        room: S.room, adv: S.dg.adv, adId: S.dg.adId
      };
    }
    var room = roomObj();
    // 1. 账户 + 直播间：target 带直播上下文，标题/标签“直播诊断”
    setup(room, 'account', '1001', '999', function (path, opts) {
      return Promise.resolve({ record: { id: 'rec-room-1', kind: opts.body.module, subject: opts.body.target, artifact: { display: { kind: 'account', kind_label: '直播诊断', title: '直播复盘', sections: [] } }, ai_status: 'ok', ai: { status: 'ok', narrative: { summary: '直播摘要', observations: ['观看 12 人'], next_steps: [], caveat: '', source: 'ai_validated' } } } });
    });
    await tick();
    r.roomAccount = snap();
    // 2. R20：URL 有直播间时，即使 S.dg.type 是 plan 也强制走 account 并带直播上下文
    setup(room, 'plan', '1001', '999', function (path, opts) {
      return Promise.resolve({ record: { id: 'rec-plan-9', kind: 'account', subject: opts.body.target, artifact: { display: { kind: 'account', kind_label: '直播诊断', title: '直播复盘', sections: [] } }, ai_status: 'ok', ai: { status: 'ok', narrative: { summary: '直播摘要', observations: ['点击率 1.8%'], next_steps: [], caveat: '', source: 'ai_validated' } } } });
    });
    await tick();
    r.planWithRoomCtx = snap();
    // 3. 无直播间：账户诊断不带直播字段，标签“账户诊断”
    setup(null, 'account', '1001', '', function (path, opts) {
      return Promise.resolve({ record: { id: 'rec-acct-1', kind: 'account', subject: opts.body.target, artifact: { display: { kind: 'account', kind_label: '账户诊断', title: '账户复盘', sections: [] } }, ai_status: 'ok', ai: { status: 'ok', narrative: { summary: '账户摘要', observations: ['花费稳定'], next_steps: [], caveat: '', source: 'ai_validated' } } } });
    });
    await tick();
    r.accountNoRoom = snap();
    // 4. 直播间 URL 的 adv 与输入不一致：不附直播字段
    setup(room, 'account', '1002', '', function (path, opts) {
      return Promise.resolve({ record: { id: 'rec-acct-2', kind: 'account', subject: opts.body.target, artifact: { display: { kind: 'account', kind_label: '账户诊断', title: '账户复盘', sections: [] } }, ai_status: 'ok', ai: { status: 'ok' } } });
    });
    await tick();
    r.advMismatch = snap();
    // 5. room_id 非纯数字：原样字符串传给后端
    setup({ room_id: 'room-abc', day: '2026-12-27', show_id: 'show_9', name: '直播间A', adv: '1001' }, 'account', '1001', '', function (path, opts) {
      return Promise.resolve({ record: { id: 'rec-room-2', kind: 'account', subject: opts.body.target, artifact: { display: { kind: 'account', kind_label: '直播诊断', title: '直播复盘', sections: [] } }, ai_status: 'ok', ai: { status: 'ok' } } });
    });
    await tick();
    r.roomNonNumeric = snap();
    // 6. 缺 ad_id 的计划诊断：不发请求（R20：roomMode 会强制 account，这里用非直播计划验证）
    setup(null, 'plan', '1001', '', function () { return Promise.resolve({}); });
    await tick();
    r.planNoAdId = snap();
    // 7. 缺 adv：不发请求
    setup(room, 'account', '   ', '', function () { return Promise.resolve({}); });
    await tick();
    r.noAdv = snap();
    // 8. 后端旧记录：subject.room_id 在、display 无 kind_label → 仍显示“直播诊断”
    setup({ room_id: '2002', day: '', show_id: '', name: '', adv: '1001' }, 'account', '1001', '', function (path, opts) {
      return Promise.resolve({ record: { id: 'rec-legacy-room', kind: 'account', subject: { adv: 1001, room_id: 2002 }, artifact: { display: { kind: 'account', title: '直播复盘', sections: [] } }, ai_status: 'ok', ai: { status: 'ok' } } });
    });
    await tick();
    r.legacyRoom = snap();
    // 9. R15：19 位 adv / ad_id 必须以纯数字字符串原样发送（不进 Number，避免丢精度导致 not_found）
    setup(null, 'plan', '9000000000000000002', '9000000000000000003', function (path, opts) {
      return Promise.resolve({ record: { id: 'rec-plan-big', kind: 'plan', subject: opts.body.target, artifact: { display: { kind: 'plan', title: '计划复盘', sections: [] } }, ai_status: 'ok', ai: { status: 'ok' } } });
    });
    await tick();
    r.planBigId = snap();
    S.room = null; S.embed = null;
    return r;
  }

  // ---------- 10. PNG 导出（异步） ----------
  async function pngCase(rec) {
    out.fillTexts = [];
    out.blobs = 0;
    try {
      await F.drawCardPNG(rec);
      return { ok: true, texts: out.fillTexts.slice(), joined: out.fillTexts.join('\n'), blobs: out.blobs };
    } catch (e) {
      return { ok: false, error: String(e && e.message || e), texts: out.fillTexts.slice(), joined: out.fillTexts.join('\n'), blobs: out.blobs };
    }
  }
  async function pngCases() {
    var r = {};
    var base = okRec();
    base.artifact.display.title = '复盘';
    base.artifact.display.tone_label = '';
    base.tone_label = '';
    base.question = '';
    base.ai = { status: 'off' };
    base.ai_status = 'off';
    base.kind = 'plan';
    base.title = '';
    var roomBase = roomRec();
    roomBase.artifact.display.title = '复盘';
    roomBase.artifact.display.tone_label = '';
    roomBase.tone_label = '';
    roomBase.question = '';
    roomBase.ai = { status: 'off' };
    roomBase.ai_status = 'off';
    r.plan = await pngCase(okRec());
    r.room = await pngCase(roomRec());
    r.off = await pngCase(base);
    r.roomOff = await pngCase(roomBase);
    var legacy = okRec();
    legacy.ai_status = 'ok';
    legacy.ai = { status: 'ok', narrative: { summary: '旧摘要', observations: ['字符串观察三', { text: '对象观察', evidence: ['E1', 'E2'] }, { evidence: ['E3'] }], next_steps: [], caveat: '', source: 'ai_validated' } };
    r.legacy = await pngCase(legacy);
    return r;
  }

__INTERP_DEF__
  var RES = {
    F: F, S: S, STUB: STUB, out: out, els: els,
    box: makeBox,
    q: function (id) { return els['#' + id]; },
    fu: function (id, part) { var b = els['#' + id]; return b && b.__fu ? b.__fu[part] : null; },
    data: D
  };

  RES.ready = (async function () {
    D.fu = await fuCases();
    D.dg = await dgCases();
    D.png = await pngCases();
__INTERP_CALL__
    return D;
  })();

  RES.ready.then(function (data) {
    process.stdout.write(JSON.stringify(data));
  }).catch(function (e) {
    process.stdout.write(JSON.stringify({ __error: String(e && e.stack || e) }));
    process.exitCode = 1;
  });
})();
'''

# R16：interpret() 失败/拒收/成功与历史重试的行为用例（在 interpret harness 中执行）
_INTERP_DEF_TMPL = r"""
  // ---------- 11. R16 interpret / 历史重试（异步） ----------
  async function interpretCases() {
    var r = {};
    var origCreate = document.createElement;
    document.createElement = function (tag) {
      if (tag === 'div') {
        return { set innerHTML(v) { this._h = String(v); this.firstChild = { innerHTML: String(v) }; } };
      }
      return origCreate(tag);
    };
    function reset() {
      out.calls = []; out.toasts = []; out.apiImpl = null; out.replaced = [];
      els['#diagResult'].innerHTML = ''; S.dg.record = null; S.rec = { detailBusy: false, detail: null };
      S.settings = { modules: { plan: { enabled: true }, account: { enabled: true }, liuyao: { enabled: true }, qimen: { enabled: true } } };
    }
    function btnMake() {
      return { disabled: false, textContent: '重试 AI 解读', innerHTML: '重试 AI 解读', listeners: {},
        addEventListener: function (ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); } };
    }
    var newNarr = { source: 'ai_validated', summary: '本次新的模型叙事。', tips: ['先查定向', '再查素材', '检查出价', '观察两天'], next_steps: ['先观察两天'], caveat: '仅辅助复盘' };

    // A. 失败响应：旧 ai_validated narrative 必须被清掉，错误 toast，只有一次请求，按钮 loading 正确
    reset();
    var recA = mk({ id: 'rec-plan-fail', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } });
    S.dg.record = recA;
    var defA = deferred();
    out.apiImpl = function () { return defA.promise; };
    var boxA = els['#diagResult'];
    var btnA = btnMake();
    boxA.querySelector = function (sel) { return sel === '[data-ai-regen]' ? btnA : null; };
    F.interpret('plan', recA, '#diagResult');
    var duringA = { calls: out.calls.length, disabled: btnA.disabled, btnHtml: btnA.innerHTML };
    defA.resolve({ ok: true, record_id: 'rec-plan-fail', ai_status: 'failed', ai: { status: 'failed', message: '模型这次输出过长，没有完整返回，本次未生成解读。请重试。', fallback_reason: 'truncated', narrative: null } });
    await tick(); await tick();
    r.failed = {
      during: duringA,
      calls: out.calls.slice(),
      toasts: out.toasts.slice(),
      html: boxA.innerHTML,
      ai: recA.ai, aiStatus: recA.ai_status,
      sameRecord: S.dg.record === recA, btnDisabled: btnA.disabled
    };
    await tick();
    r.failed.callsAfterWait = out.calls.length;

    // B. 拒收响应：旧本地 narrative 不残留、不渲染，错误 toast
    reset();
    var recB = mk({ id: 'rec-plan-rej', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } });
    S.dg.record = recB;
    out.apiImpl = function () {
      return Promise.resolve({ ok: true, record_id: 'rec-plan-rej', ai_status: 'rejected', ai: { status: 'rejected', message: '模型输出包含绝对化或承诺性表述，本次未通过校验，未生成解读。', fallback_reason: 'banned_phrase', rejection_codes: ['banned_phrase'], narrative: null } });
    };
    F.interpret('plan', recB, '#diagResult');
    await tick(); await tick();
    r.rejected = { calls: out.calls.slice(), toasts: out.toasts.slice(), html: boxA.innerHTML, ai: recB.ai, aiStatus: recB.ai_status, sameRecord: S.dg.record === recB };
    // 后端若违反契约仍带了旧 local_template narrative：前端也不渲染旧本地内容
    reset();
    var recB2 = mk({ id: 'rec-plan-rej2', ai_status: 'ok', ai: { status: 'ok', narrative: legacyNarr() } });
    S.dg.record = recB2;
    out.apiImpl = function () {
      return Promise.resolve({ ok: true, record_id: 'rec-plan-rej2', ai_status: 'rejected', ai: { status: 'rejected', message: '模型输出未通过校验，本次未生成解读。', rejection_codes: ['schema'], narrative: { source: 'local_template', summary: '旧本地规则摘要正文' } } });
    };
    F.interpret('plan', recB2, '#diagResult');
    await tick(); await tick();
    r.rejectedOldLocal = { calls: out.calls.slice(), toasts: out.toasts.slice(), html: boxA.innerHTML, ai: recB2.ai, aiStatus: recB2.ai_status };

    // C. ok 响应（只回 record_id + ai）：成功 toast、新叙事、追问入口出现、旧 narrative 被替换
    reset();
    var recC = mk({ id: 'rec-plan-ok', ai_status: 'failed', ai: { status: 'failed', message: '模型调用失败，请稍后重试。', fallback_reason: 'model_error', narrative: null } });
    S.dg.record = recC;
    out.apiImpl = function () {
      return Promise.resolve({ ok: true, record_id: 'rec-plan-ok', ai_status: 'ok', ai: { status: 'ok', narrative: newNarr } });
    };
    F.interpret('plan', recC, '#diagResult');
    await tick(); await tick();
    r.ok = { calls: out.calls.slice(), toasts: out.toasts.slice(), html: boxA.innerHTML, ai: recC.ai, aiStatus: recC.ai_status, sameRecord: S.dg.record === recC };

    // D. 网络/接口异常：按钮 loading 结束并可重试，错误 toast，不自动重试
    reset();
    var recD = mk({ id: 'rec-plan-err', ai_status: 'failed', ai: { status: 'failed', message: '模型调用失败，请稍后重试。' } });
    S.dg.record = recD;
    var btnD = btnMake();
    var boxD = makeEl('diagErrBox');
    boxD.querySelector = function (sel) { return sel === '[data-ai-regen]' ? btnD : null; };
    out.apiImpl = function () { return Promise.reject({ code: 'http_500', message: '服务异常' }); };
    F.interpret('plan', recD, '#diagErrBox');
    var durD = { disabled: btnD.disabled, html: btnD.innerHTML };
    await tick(); await tick();
    r.netErr = { during: durD, calls: out.calls.slice(), toasts: out.toasts.slice(), disabled: btnD.disabled, text: btnD.textContent, html: btnD.innerHTML, aiStatus: recD.ai_status };

    // E. 历史失败记录（奇门）重试：同一 record/artifact_id，成功后卡片替换、S.qm.record 更新
    reset();
    var histQ = {
      id: 'rec-qm-1', kind: 'qimen', question: '这单能成吗', created_at: '2026-12-27T10:00:00+08:00',
      artifact: { module: 'qimen', title: '奇门', display: { kind: 'qimen', kind_label: '奇门', title: '奇门', sections: [{ key: 'basic', title: '盘面', lines: ['值符 天蓬'] }], evidence: ['E1 值符天蓬'] } },
      ai_status: 'failed', ai: { status: 'failed', message: '模型调用失败，请稍后重试。', fallback_reason: 'model_error', narrative: null }
    };
    S.qm.record = null;
    makeEl('recDetail');
    var detBox = makeEl('recDetailBoard');
    var detRegen = btnMake();
    var oldCard = { parentNode: { replaceChild: function (fresh, old) { out.replaced.push(fresh && fresh.innerHTML); } } };
    detBox.querySelector = function (sel) {
      if (sel === '[data-ai-regen]') return detRegen;
      if (sel === '.ai-card') return oldCard;
      return null;
    };
    out.apiImpl = function (path, opts) {
      if (path === '/api/ai/history/rec-qm-1') return Promise.resolve({ record: histQ });
      if (path === '/api/ai/interpret') {
        return Promise.resolve({ ok: true, record_id: 'rec-qm-1', ai_status: 'ok', ai: { status: 'ok', narrative: newNarr } });
      }
      return Promise.resolve({});
    };
    F.recOpen('rec-qm-1');
    await tick(); await tick();
    var histBefore = { detailHtml: els['#recDetail'].innerHTML, regenListeners: (detRegen.listeners.click || []).length, calls: out.calls.slice(), toasts: out.toasts.slice() };
    if ((detRegen.listeners.click || []).length) detRegen.listeners.click[0]();
    await tick(); await tick(); await tick();
    r.histQimen = {
      before: histBefore,
      calls: out.calls.slice(),
      toasts: out.toasts.slice(),
      replaced: out.replaced.slice(),
      ai: histQ.ai, aiStatus: histQ.ai_status,
      qmRecord: S.qm.record ? { id: S.qm.record.id, aiStatus: S.qm.record.ai_status, ai: S.qm.record.ai } : null,
      sameRecord: S.qm.record === histQ,
      detailHtml: els['#recDetail'].innerHTML
    };

    // F. 历史失败记录（计划）重试：成功后追问入口出现、S.dg.record 更新
    reset();
    var histP = {
      id: 'rec-plan-h1', kind: 'plan', question: '为什么点击率低', created_at: '2026-12-27T10:00:00+08:00',
      subject: { adv: 1001, ad_id: 999 },
      artifact: { module: 'plan', title: '计划复盘', display: { kind: 'plan', kind_label: '计划诊断', title: '计划复盘', sections: [{ key: 'basic', title: '基础数据', lines: [{ label: '消耗', value: '1200.5 元' }], evidence: ['E1 消耗=1200.5'] }], evidence: ['E1 消耗=1200.5'] } },
      ai_status: 'failed', ai: { status: 'failed', message: '模型调用失败，请稍后重试。', fallback_reason: 'model_error', narrative: null }
    };
    var detBox2 = makeEl('recDetailBoard');
    var detRegen2 = btnMake();
    var oldCard2 = { parentNode: { replaceChild: function (fresh, old) { out.replaced.push(fresh && fresh.innerHTML); } } };
    detBox2.querySelector = function (sel) {
      if (sel === '[data-ai-regen]') return detRegen2;
      if (sel === '.ai-card') return oldCard2;
      return null;
    };
    out.apiImpl = function (path, opts) {
      if (path === '/api/ai/history/rec-plan-h1') return Promise.resolve({ record: histP });
      if (path === '/api/ai/interpret') {
        return Promise.resolve({ ok: true, record_id: 'rec-plan-h1', ai_status: 'ok', ai: { status: 'ok', narrative: newNarr } });
      }
      return Promise.resolve({});
    };
    F.recOpen('rec-plan-h1');
    await tick(); await tick();
    if ((detRegen2.listeners.click || []).length) detRegen2.listeners.click[0]();
    await tick(); await tick(); await tick();
    r.histPlan = {
      calls: out.calls.slice(),
      toasts: out.toasts.slice(),
      replaced: out.replaced.slice(),
      ai: histP.ai, aiStatus: histP.ai_status,
      dgRecord: S.dg.record ? { id: S.dg.record.id, aiStatus: S.dg.record.ai_status, ai: S.dg.record.ai } : null,
      sameRecord: S.dg.record === histP
    };
    document.createElement = origCreate;
    return r;
  }
"""


_EXPORTS = [
    "esc", "pick", "fmtTime", "aiStatusOf", "narrativeHTML", "aiChatOf", "followupEligible",
    "followupHTML", "aiCardHTML", "renderSections", "isLiuYao", "isQiMen", "isRoomRecord",
    "kindLabel", "roomTargetFor", "interpretPayload", "followupErrText", "followupSend",
    "bindAiCard", "maybeAutoAI", "dgCast", "parseURL", "drawCardPNG", "renderCommon",
    "aiBoxIdFor", "aiMessageOf", "castCtxId",
]


def _build_harness(js):
    parts = [
        _branch(js, "  function $(sel, root) {", "  function api(path, opts) {"),
        _branch(js, "  function normSections(display) {", "  function interpret(module, rec, containerId) {"),
        _branch(js, "  function dgCast() {", "  // plan/account 未开启"),
        _branch(js, "  function diagGoLabel() {", "  function syncDiagType() {"),
        _branch(js, "  function castCtxId(v) {", "  function castContextPayload() {"),
        _branch(js, "  function parseURL() {", "  // 内嵌模式的状态条"),
        _branch(js, "  function drawCardPNG(rec) {", "  var PROVIDERS = ["),
    ]
    exports = "{" + ", ".join("%s: %s" % (n, n) for n in _EXPORTS) + "}"
    return (_HARNESS_TMPL
            .replace("__PARTS__", json.dumps(parts, ensure_ascii=False))
            .replace("__EXPORTS__", json.dumps(exports))
            .replace("__INTERP_DEF__", "")
            .replace("__INTERP_CALL__", ""))


def _build_interpret_harness(js):
    """R16：与 _build_harness 同一套 fake DOM，但加载真实的 interpret()（不被 STUB.interpret 遮蔽），
    并额外执行 E. 历史失败记录重试用例。"""
    parts = [
        _branch(js, "  function $(sel, root) {", "  function api(path, opts) {"),
        _branch(js, "  function normSections(display) {", "  function interpret(module, rec, containerId) {")
        + _branch(js, "  function interpret(module, rec, containerId) {", "  /* ============================ 六爻结果渲染"),
        _branch(js, "  function dgCast() {", "  // plan/account 未开启"),
        _branch(js, "  function diagGoLabel() {", "  function syncDiagType() {"),
        _branch(js, "  function castCtxId(v) {", "  function castContextPayload() {"),
        _branch(js, "  function parseURL() {", "  // 内嵌模式的状态条"),
        _branch(js, "  function drawCardPNG(rec) {", "  var PROVIDERS = ["),
        _branch(js, "  function recOpen(id) {", "  function recDelete(ids) {"),
    ]
    exports = "{" + ", ".join("%s: %s" % (n, n) for n in (_EXPORTS + ["interpret", "recOpen"])) + "}"
    return (_HARNESS_TMPL
            .replace("__PARTS__", json.dumps(parts, ensure_ascii=False))
            .replace("__EXPORTS__", json.dumps(exports))
            .replace("__INTERP_DEF__", _INTERP_DEF_TMPL)
            .replace("__INTERP_CALL__", "    D.interp = await interpretCases();")
            .replace("'interpret', ", ""))


def _run_harness(node, js, harness=None):
    harness = harness if harness is not None else _build_harness(js)
    fd, path = tempfile.mkstemp(suffix="_ai_r12_ui_harness.js", prefix="qc_")
    tmp = None
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(harness)
        tmp = path
        proc = subprocess.run([node, tmp], capture_output=True, text=True, timeout=90, cwd=ROOT)
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    if proc.returncode != 0:
        return None, "node 退出 %s:\n%s\n%s" % (proc.returncode, proc.stdout[-3000:], proc.stderr[-3000:])
    try:
        data = json.loads(proc.stdout)
    except Exception as e:  # noqa: BLE001
        return None, "node 输出无法解析: %s\n%s\n%s" % (e, proc.stdout[-3000:], proc.stderr[-3000:])
    if isinstance(data, dict) and data.get("__error"):
        return None, "harness 异常:\n" + str(data["__error"])
    return data, None


class AiR12BehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node = _node_bin()
        if not node:
            raise unittest.SkipTest("node 不可用，跳过 ai.js 行为测试")
        data, err = _run_harness(node, _read("ai.js"))
        if err:
            raise AssertionError("R12 harness 运行失败：" + err)
        cls.D = data

    # ---------- kindLabel / 直播标签 ----------
    def test_kind_label_behavior(self):
        k = self.D["kind"]
        self.assertEqual(k["liuyao"], "六爻")
        self.assertEqual(k["qimen"], "奇门")
        self.assertEqual(k["plan"], "计划诊断")
        self.assertEqual(k["accountNoRoom"], "账户诊断")
        self.assertEqual(k["roomLegacy"], "直播诊断")
        self.assertEqual(k["roomNew"], "直播诊断")
        # R20：直播诊断判定收窄为 kind==='account'；无 kind 的记录不再误判为直播诊断
        self.assertEqual(k["roomLegacyNoKind"], "记录")
        self.assertEqual(k["roomArtifactSubject"], "直播诊断")
        self.assertEqual(k["oldLiuyaoWithDisplayLabel"], "六爻")
        self.assertEqual(k["unknown"], "记录")

    # ---------- 1. 自然叙事 / 证据 ----------
    def test_sections_drop_evidence(self):
        s = self.D["sections"]
        plan = s["planBlock"]
        for t in ("基础数据", "账户参数", "消耗", "1200.5 元", "点击率", "1.8%", "预算 300 元", "出价 1.20 元"):
            self.assertIn(t, plan, t)
        for bad in ("E1", "E2", "证据", "evidence"):
            self.assertNotIn(bad, plan, bad)
        legacy = s["legacyWithEvidence"]
        self.assertIn("旧区块", legacy)
        self.assertIn("旧行", legacy)
        self.assertNotIn("E9", legacy)
        self.assertNotIn("证据", legacy)
        skip = s["skipRe"]
        self.assertNotIn("六爻盘面", skip)
        self.assertIn("基础数据", skip)
        self.assertEqual(s["empty"], "")

    def test_narrative_behavior(self):
        n = self.D["narr"]
        lg = n["legacy"]
        self.assertEqual(lg.count("<li>"), 4)
        for t in ("自然叙事摘要", "观察一", "观察二", "字符串观察三", "先查定向", "数据口径以平台为准"):
            self.assertIn(t, lg, t)
        for bad in ("E1", "E2", "E3", "evidence", "narr-ev", "ev-code", "【证据", "证据"):
            self.assertNotIn(bad, lg, bad)
        mx = n["mixed"]
        self.assertEqual(mx.count("<li>"), 5)
        for t in ("新摘要", "观察甲", "观察乙", "观察丙", "先查定向", "再查素材", "数据口径以平台为准"):
            self.assertIn(t, mx, t)
        for bad in ("E2", "evidence", "narr-ev", "【证据", "证据"):
            self.assertNotIn(bad, mx, bad)
        self.assertIn("一句话结论", n["plain"])
        self.assertIn('class="ai-summary"', n["plain"])
        self.assertEqual(n["empty"], "")

    # ---------- 2/4. interpret / target ----------
    def test_interpret_payload_behavior(self):
        p = self.D["interpret"]
        self.assertEqual(p["liuyao"], {"module": "liuyao", "artifact_id": "ly-1"})
        self.assertEqual(p["qimen"], {"module": "qimen", "artifact_id": "qm-1"})
        # R15：adv/ad_id/room_id 全部是字符串 ID（19 位也不丢精度；后端 _parse_target_id 再转 int）
        self.assertEqual(p["plan"], {"module": "plan", "target": {"adv": "1001", "ad_id": "999"}})
        self.assertEqual(p["accountRoom"], {"module": "account", "target": {"adv": "1001", "room_id": "2002", "day": "2026-12-27", "show_id": "show_9", "ctx_name": "直播间A"}})
        self.assertEqual(p["accountRoomAdvSpaces"], p["accountRoom"])
        self.assertEqual(p["accountRoomMismatch"], {"module": "account", "target": {"adv": "1002"}})
        self.assertEqual(p["accountRoomNoUrlAdv"], p["accountRoom"])
        self.assertEqual(p["accountNoRoom"], {"module": "account", "target": {"adv": "1001"}})
        self.assertEqual(p["accountRoomNoDayShow"], {"module": "account", "target": {"adv": "1001", "room_id": "2002"}})
        self.assertEqual(p["accountRoomNonNumericId"], {"module": "account", "target": {"adv": "1001", "room_id": "room-abc", "day": "2026-12-27", "show_id": "show_9", "ctx_name": "直播间A"}})
        self.assertEqual(p["accountRoomShowIdNumericString"], {"module": "account", "target": {"adv": "1001", "room_id": "2002", "day": "2026-12-27", "show_id": "9000000000000000001", "ctx_name": "直播间A"}})
        self.assertEqual(p["accountRoomCtxTrunc"]["target"]["ctx_name"], "直" * 60)
        # R15：字符串 ID 原样保留（含前导 0；后端 _parse_target_id 再转 int）
        self.assertEqual(p["accountRoomZeroPaddedId"]["target"]["room_id"], "002002")

    # ---------- 3. 追问 ----------
    def test_followup_eligibility_behavior(self):
        e = self.D["fuElig"]
        for k in ("planOk", "planOkNoModule", "accountOk", "roomLegacy", "artifactKindOnly"):
            self.assertTrue(e[k], k)
        for k in ("planOkWrongModule", "planRejected", "planFailed", "planOff", "planLocal",
                  "accountWrongModule", "liuyao", "qimen", "nullRec", "roomLegacyNoNarr"):
            self.assertFalse(e[k], k)

    def test_ai_chat_filtering_behavior(self):
        c = self.D["aiChat"]
        self.assertEqual([m["content"] for m in c["malformed"]], ["保留问题", "有效回答", "<img src=x onerror=1>"])
        self.assertEqual([m["role"] for m in c["malformed"]], ["user", "assistant", "user"])
        for k in ("noAi", "chatNotArray", "empty", "nullRec"):
            self.assertEqual(c[k], [], k)

    def test_followup_cards_behavior(self):
        c = self.D["card"]
        ok = c["okPlan"]
        for t in ("AI 解读", "已校验", "自然叙事摘要", "观察一", "先查定向", "继续追问",
                  "data-ai-followup", "data-fu-input", "data-fu-send", "data-fu-count",
                  'maxlength="400"', "还没有追问", "发送"):
            self.assertIn(t, ok, t)
        for bad in ("E1", "E2", "E3", "证据", "narr-ev", "ev-code", "data-ai-regen"):
            self.assertNotIn(bad, ok, bad)

        self.assertIn("data-ai-followup", c["okRoom"])
        self.assertIn("继续追问", c["okRoom"])
        self.assertIn("data-ai-followup", c["accountNoRoom"])
        self.assertIn("data-ai-followup", c["legacyArtifactKind"])

        ly = c["okLiuyao"]
        for t in ("AI 解读", "卦象摘要", "爻象观察"):
            self.assertIn(t, ly, t)
        for bad in ("data-ai-followup", "继续追问", "data-fu-input", "data-ai-regen", "证据"):
            self.assertNotIn(bad, ly, bad)
        qm = c["okQimen"]
        for t in ("局象摘要", "九宫观察"):
            self.assertIn(t, qm, t)
        for bad in ("data-ai-followup", "继续追问", "data-ai-regen", "证据"):
            self.assertNotIn(bad, qm, bad)

        rej = c["rejected"]
        for t in ("未通过校验 · 未生成解读", "模型给出的倾向判断与规则盘面不一致，本次未通过校验，未生成解读。",
                  "tone_mismatch", "系统已拦下", "重试 AI 解读"):
            self.assertIn(t, rej, t)
        # R16：旧记录即使还带着 local_template narrative 也不渲染本地文本
        for bad in ("data-ai-followup", "继续追问", "data-ai-regen", "证据", "E1",
                    "已拒收", "本地回退摘要", "本地规则", "规则观察", "已改用", "已降级"):
            self.assertNotIn(bad, rej, bad)
        self.assertIn("data-ai-regen", c["rejectedEnabled"])
        self.assertNotIn("data-ai-followup", c["rejectedEnabled"])
        self.assertNotIn("本地回退摘要", c["rejectedEnabled"])
        self.assertIn("data-ai-followup", c["okPlanEnabled"])
        self.assertNotIn("data-ai-regen", c["okPlanEnabled"])

        f = c["failed"]
        for t in ("失败 · 未生成解读", "模型请求超时。", "本次没有成功生成 AI 解读"):
            self.assertIn(t, f, t)
        for bad in ("data-ai-followup", "继续追问", "证据", "模型调用失败：", "已改用本地规则摘要", "已降级", "本地规则"):
            self.assertNotIn(bad, f, bad)
        lc = c["local"]
        for t in ("失败 · 未生成解读", "尚未配置模型。"):
            self.assertIn(t, lc, t)
        for bad in ("data-ai-followup", "继续追问", "证据", "未调用", "本地规则", "已降级", "已改用"):
            self.assertNotIn(bad, lc, bad)
        off = c["off"]
        for t in ("关 · 未调用模型", "规则字段：", "只读快照 / 规则诊断 / 规则发现"):
            self.assertIn(t, off, t)
        for bad in ("data-ai-followup", "继续追问", "data-ai-regen", "证据"):
            self.assertNotIn(bad, off, bad)

    def test_followup_card_chat_rendering_behavior(self):
        c = self.D["card"]
        cp = c["chatPlan"]
        self.assertEqual(cp.count('class="fu-msg '), 2)
        self.assertEqual(cp.count('class="fu-msg user"'), 1)
        self.assertEqual(cp.count('class="fu-msg ai"'), 1)
        for t in ("为何点击率低", "先查人群定向。"):
            self.assertIn(t, cp, t)
        self.assertNotIn("还没有追问", cp)

        x = c["chatXss"]
        self.assertIn("&lt;b&gt;为何&lt;b&gt;", x)
        self.assertIn("&lt;img src=x onerror=1&gt;", x)
        self.assertNotIn("<img src=x onerror=1>", x)
        self.assertNotIn("<b>为何", x)

        m = c["chatMalformed"]
        self.assertEqual(m.count('class="fu-msg '), 3)
        for t in ("保留问题", "有效回答", "&lt;img src=x onerror=1&gt;"):
            self.assertIn(t, m, t)
        for bad in ("  保留问题  ", "系统", "工具", "<img src=x onerror=1>"):
            self.assertNotIn(bad, m, bad)

        for name in ("chatEmpty", "chatNotArray"):
            h = c[name]
            self.assertIn("还没有追问", h, name)
            self.assertNotIn('class="fu-msg ', h, name)
            self.assertIn("data-ai-followup", h, name)

    def test_followup_error_copy_behavior(self):
        x = self.D["err"]
        self.assertEqual(x["serverNotReady"], "请先生成一次 AI 诊断再追问")
        self.assertEqual(x["codeNotReady"], "请先生成一次 AI 诊断再追问。")
        self.assertEqual(x["syncNotReady"], "请先生成一次 AI 诊断再追问。")
        self.assertEqual(x["serverForbidden"], "对应 AI 模块未开启")
        self.assertEqual(x["codeForbidden"], "对应 AI 模块当前未开启，请先到「AI 设置」开启后再追问。")
        self.assertEqual(x["serverBadReq"], "追问内容不能为空")
        self.assertEqual(x["codeBadReq"], "参数有误，请检查输入")
        self.assertEqual(x["genericBadReq"], "追问内容不合要求（最多 400 字，且不能为空），请修改后再发。")
        self.assertEqual(x["tooLong"], "追问内容最多 400 字")
        self.assertEqual(x["status400Unknown"], "请求失败（400）")
        self.assertEqual(x["status500"], "服务暂时不可用，请稍后再试")
        self.assertEqual(x["notFoundMessage"], "记录不存在")
        self.assertEqual(x["codeNotFound"], "记录不存在或无权访问")
        self.assertEqual(x["unauthorized"], "登录已失效")
        self.assertEqual(x["codeUnauthorized"], "登录状态已失效，请重新登录")
        self.assertEqual(x["rateLimited"], "操作太频繁，请稍后再试")
        self.assertEqual(x["networkMsg"], "网络连接失败，请稍后重试")
        self.assertEqual(x["unknown"], "未知错误")
        self.assertEqual(x["undef"], "未知错误")
        self.assertEqual(x["plain"], "失败")
        self.assertEqual(x["networkError"], "network")
        self.assertEqual(x["genericHttp"], "HTTP 502")
        for k, v in x.items():
            self.assertIsInstance(v, str, k)
            self.assertNotIn("[object Object]", v, k)
            self.assertTrue(v.strip() == v and v, k)

    def test_maybe_auto_ai_behavior(self):
        m = self.D["maybeAuto"]
        self.assertEqual(m["settingsNull"], [])
        self.assertEqual(m["enabledAuto"], [{"module": "plan", "payload": {"adv": 1}, "cid": "#diagResult"}])
        self.assertEqual(m["autoOff"], [])
        self.assertEqual(m["enabledOff"], [])
        self.assertEqual(m["enabledOne"], [{"module": "plan", "payload": {"adv": 1}, "cid": "#diagResult"}])
        self.assertEqual(m["alreadyOk"], [])
        self.assertEqual(m["rejectedRec"], [{"module": "plan", "payload": {"adv": 1}, "cid": "#diagResult"}])
        self.assertEqual(m["account"], [{"module": "account", "payload": {"adv": 1001}, "cid": "#diagResult"}])
        self.assertEqual(
            m["crossModuleQimen"],
            [{"module": "qimen", "payload": {"module": "qimen", "artifact_id": "qm-new"}, "cid": "#qmResult"}],
        )
        self.assertEqual(
            m["crossModuleLiuyao"],
            [{"module": "liuyao", "payload": {"module": "liuyao", "artifact_id": "ly-new"}, "cid": "#lyResult"}],
        )
        self.assertEqual(m["currentOk"], [])
        self.assertEqual(
            m["staleSameModuleId"],
            [{"module": "qimen", "payload": {"module": "qimen", "artifact_id": "qm-new"}, "cid": "#qmResult"}],
        )

    # ---------- 3. 追问行为 ----------
    def test_followup_bind_enter_and_success(self):
        b = self.D["fu"]["bind"]
        self.assertEqual(b["truncLen"], 400)
        self.assertEqual(b["count0"], "400/400")
        self.assertEqual(b["listScrollTop"], 321)
        self.assertEqual(b["inputCount"], "3/400")
        self.assertEqual(b["shiftCalls"], 0)
        self.assertEqual(b["shiftPrevented"], 0)
        self.assertEqual(b["composingCalls"], 0)
        self.assertEqual(b["composingPrevented"], 0)
        self.assertEqual(b["enterPrevented"], 1)
        self.assertTrue(b["busyAfterEnter"])
        self.assertIn("spin", b["sendInnerAfterEnter"])
        self.assertIn("思考中…", b["sendInnerAfterEnter"])
        self.assertTrue(b["inpDisabledAfterEnter"])
        self.assertEqual(len(b["enterCall"]), 1)
        c = b["enterCall"][0]
        self.assertEqual(c["path"], "/api/ai/followup")
        self.assertEqual(c["opts"]["method"], "POST")
        self.assertEqual(c["opts"]["body"], {"record_id": "rec-bind", "message": "短问题"})
        self.assertEqual(b["chatAfterEnter"], [{"role": "user", "content": "短问题"}, {"role": "assistant", "content": "回车回答"}])
        self.assertEqual(b["toastsAfterEnter"], [{"msg": "已收到回答", "type": "ok"}])
        self.assertFalse(b["busyFinal"])

    def test_followup_client_validation(self):
        f = self.D["fu"]
        e = f["empty"]
        self.assertEqual(e["calls"], 0)
        self.assertEqual(e["toasts"], [{"msg": "请先输入追问内容", "type": "err"}])
        self.assertEqual(e["focus"], 1)
        l = f["tooLong"]
        self.assertEqual(l["calls"], 0)
        self.assertEqual(l["toasts"], [{"msg": "追问内容最多 400 字，请精简后再发", "type": "err"}])
        self.assertEqual(l["inpLen"], 400)
        self.assertEqual(l["focus"], 1)
        n = f["noId"]
        self.assertEqual(n["calls"], 0)
        self.assertEqual(n["toasts"], [{"msg": "缺少记录 ID，无法追问；请重新生成一次 AI 诊断", "type": "err"}])
        self.assertFalse(n["inpDisabled"])
        self.assertEqual(n["focus"], 0)

    def test_followup_success_and_guard(self):
        f = self.D["fu"]
        o = f["okChat"]
        mid = o["mid"]
        self.assertTrue(mid["busy"])
        self.assertTrue(mid["inpDisabled"])
        self.assertTrue(mid["sendDisabled"])
        self.assertIn("spin", mid["sendInner"])
        self.assertIn("思考中…", mid["sendInner"])
        self.assertEqual(len(mid["calls"]), 1)
        self.assertEqual(mid["callsAfterSecondClick"], 1)
        call = mid["calls"][0]
        self.assertEqual(call["path"], "/api/ai/followup")
        self.assertEqual(call["opts"], {"method": "POST", "body": {"record_id": "rec-plan-1", "message": "新问题 \n第二行"}})
        self.assertEqual(o["chat"], [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
            {"role": "user", "content": "新问题\n第二行"},
            {"role": "assistant", "content": "新回答"},
        ])
        self.assertTrue(o["sameRefAsDg"])
        self.assertFalse(o["busyFinal"])
        self.assertEqual(o["toasts"], [{"msg": "已收到回答", "type": "ok"}])

        p = f["replyOnly"]
        self.assertEqual(p["chat"], [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
            {"role": "user", "content": "只问一句"},
            {"role": "assistant", "content": "仅回复"},
        ])
        self.assertEqual(p["toasts"], [{"msg": "已收到回答", "type": "ok"}])
        q = f["replyMissing"]
        self.assertEqual(q["chat"], [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
            {"role": "user", "content": "无回复内容"},
            {"role": "assistant", "content": ""},
        ])

        g = f["busyGuard"]
        self.assertEqual(g["calls"], 0)
        self.assertEqual(g["toasts"], [])
        self.assertTrue(g["stillBusy"])

        nu = f["noUi"]
        self.assertEqual(nu["inpListeners"], 0)
        self.assertEqual(nu["sendListeners"], 0)
        self.assertEqual(nu["calls"], 0)

    def test_followup_failure_restores_ui(self):
        f = self.D["fu"]
        es = f["errServer"]
        self.assertTrue(es["mid"]["busy"])
        self.assertTrue(es["mid"]["inpDisabled"])
        self.assertTrue(es["mid"]["sendDisabled"])
        a = es["after"]
        self.assertFalse(a["busy"])
        self.assertFalse(a["inpDisabled"])
        self.assertEqual(a["inpValue"], "再问一次")
        self.assertFalse(a["sendDisabled"])
        self.assertEqual(a["sendText"], "发送")
        self.assertEqual(a["focus"], 1)
        self.assertEqual(a["toasts"], [{"msg": "请先生成一次 AI 诊断再追问", "type": "err"}])
        self.assertEqual(a["chat"], [{"role": "user", "content": "旧问题"}, {"role": "assistant", "content": "旧回答"}])
        self.assertNotIn("思考中", a["sendInner"])

        ec = f["errCode"]
        self.assertEqual(ec["toasts"], [{"msg": "请先生成一次 AI 诊断再追问。", "type": "err"}])
        self.assertFalse(ec["busy"])
        self.assertFalse(ec["inpDisabled"])
        self.assertEqual(ec["chat"], [])

    # ---------- 4. 入口参数 ----------
    def test_parse_url_embed_and_room(self):
        p = self.D["parse"]
        r = p["embedRoom"]
        self.assertEqual(r["tab"], "diag")
        self.assertEqual(r["dtype"], "account")
        self.assertEqual(r["urlDtype"], "account")
        self.assertEqual(r["adv"], "1001")
        self.assertEqual(r["adId"], "")
        self.assertEqual(r["room"], {"room_id": "2002", "day": "2026-12-27", "show_id": "show_9", "name": "直播间A", "adv": "1001"})
        self.assertIsNone(r["ctx"])
        self.assertEqual(r["embed"], {"on": True, "modal": False, "autorun": True, "started": False})
        self.assertEqual(r["body"], ["embed"])
        self.assertEqual(r["ctxApplied"], 0)
        self.assertEqual(r["synced"], 1)

        for name in ("embedAuto0", "embedAuto2"):
            self.assertEqual(p[name]["embed"], {"on": True, "modal": False, "autorun": False, "started": False}, name)
            self.assertEqual(p[name]["tab"], "diag", name)
            self.assertEqual(p[name]["room"]["room_id"], "2002", name)

        e = p["embedNoModule"]
        self.assertEqual(e["tab"], "diag")
        self.assertEqual(e["dtype"], "plan")
        self.assertIsNone(e["urlDtype"])
        self.assertEqual(e["adv"], "1001")
        self.assertEqual(e["adId"], "")
        self.assertIsNone(e["room"])
        self.assertIsNone(e["ctx"])
        self.assertEqual(e["embed"], {"on": True, "modal": False, "autorun": False, "started": False})
        self.assertEqual(e["body"], ["embed"])
        self.assertEqual(e["synced"], 1)
        self.assertEqual(e["ctxApplied"], 0)

        ep = p["embedPlan"]
        self.assertEqual(ep["tab"], "diag")
        self.assertEqual(ep["dtype"], "plan")
        self.assertEqual(ep["urlDtype"], "plan")
        self.assertEqual(ep["adv"], "1001")
        self.assertEqual(ep["adId"], "999")
        self.assertEqual(ep["body"], ["embed"])

    def test_parse_url_cast_and_module(self):
        p = self.D["parse"]
        ec = p["embedCast"]
        self.assertEqual(ec["tab"], "liuyao")
        self.assertEqual(ec["dtype"], "plan")
        self.assertIsNone(ec["urlDtype"])
        self.assertIsNone(ec["ctx"])
        self.assertIsNone(ec["room"])
        self.assertEqual(ec["body"], ["embed", "cast-embed"])
        self.assertEqual(ec["ctxApplied"], 1)
        self.assertEqual(ec["synced"], 0)

        ecr = p["embedCastRoom"]
        self.assertEqual(ecr["tab"], "liuyao")
        self.assertEqual(ecr["urlDtype"], "account")
        self.assertEqual(ecr["room"]["room_id"], "2002")
        # R20：直播单场起卦的 S.ctx 带上 room 字段（ctx_name 取直播间名称）
        self.assertEqual(ecr["ctx"], {"module": "account", "adv": "1001", "name": "roomA", "acct": "",
                                      "room_id": "2002", "day": "", "show_id": ""})
        self.assertEqual(ecr["body"], ["embed", "cast-embed"])
        self.assertEqual(ecr["ctxApplied"], 1)

        cr = p["castRoom"]
        self.assertEqual(cr["tab"], "liuyao")
        self.assertEqual(cr["body"], [])
        self.assertEqual(cr["urlDtype"], "account")
        self.assertEqual(cr["room"]["room_id"], "2002")
        self.assertEqual(cr["ctx"], {"module": "account", "adv": "1001", "name": "", "acct": "",
                                     "room_id": "2002", "day": "", "show_id": ""})
        self.assertEqual(cr["embed"], {"on": False, "modal": False, "autorun": False, "started": False})
        self.assertEqual(cr["ctxApplied"], 1)

        crm = p["castRoomWithModule"]
        self.assertEqual(crm["tab"], "liuyao")
        self.assertEqual(crm["urlDtype"], "account")
        self.assertEqual(crm["ctx"], {"module": "plan", "adv": "1001", "name": "", "acct": "", "ad_id": ""})
        self.assertEqual(crm["body"], [])

        cp = p["castPlan"]
        self.assertEqual(cp["tab"], "liuyao")
        self.assertIsNone(cp["room"])
        self.assertEqual(cp["urlDtype"], "plan")
        self.assertEqual(cp["ctx"], {"module": "plan", "adv": "1001", "name": "name", "acct": "", "ad_id": "999"})
        self.assertEqual(cp["body"], [])
        self.assertEqual(cp["ctxApplied"], 1)

        ca = p["castAccount"]
        self.assertEqual(ca["tab"], "liuyao")
        self.assertEqual(ca["urlDtype"], "account")
        self.assertEqual(ca["ctx"], {"module": "account", "adv": "1001", "name": "name", "acct": "acct"})

        pn = p["planNoView"]
        self.assertEqual(pn["tab"], "diag")
        self.assertEqual(pn["dtype"], "plan")
        self.assertEqual(pn["urlDtype"], "plan")
        self.assertEqual(pn["adv"], "1001")
        self.assertEqual(pn["adId"], "999")
        self.assertIsNone(pn["room"])
        self.assertIsNone(pn["ctx"])
        self.assertEqual(pn["body"], [])
        self.assertEqual(pn["embed"], {"on": False, "modal": False, "autorun": False, "started": False})
        self.assertEqual(pn["synced"], 1)
        self.assertEqual(pn["ctxApplied"], 0)

        an = p["accountNoView"]
        self.assertEqual(an["tab"], "diag")
        self.assertEqual(an["dtype"], "account")
        self.assertEqual(an["urlDtype"], "account")
        self.assertEqual(an["adv"], "1001")
        self.assertEqual(an["adId"], "")
        self.assertIsNone(an["ctx"])
        self.assertIsNone(an["room"])
        self.assertEqual(an["synced"], 1)

    def test_parse_url_room_only_and_defaults(self):
        p = self.D["parse"]
        ro = p["roomOnly"]
        self.assertEqual(ro["room"], {"room_id": "2002", "day": "", "show_id": "", "name": "", "adv": ""})
        self.assertEqual(ro["tab"], "diag")
        self.assertEqual(ro["dtype"], "account")
        self.assertEqual(ro["urlDtype"], "account")
        self.assertEqual(ro["adv"], "")
        self.assertEqual(ro["adId"], "")
        self.assertIsNone(ro["ctx"])
        self.assertEqual(ro["body"], [])
        self.assertEqual(ro["synced"], 1)

        ra = p["roomAdvOnly"]
        self.assertEqual(ra["room"], {"room_id": "2002", "day": "", "show_id": "", "name": "", "adv": "1001"})
        self.assertEqual(ra["adv"], "1001")
        self.assertEqual(ra["tab"], "diag")
        self.assertEqual(ra["dtype"], "account")
        self.assertEqual(ra["urlDtype"], "account")

        rm = p["roomWithModulePlan"]
        self.assertEqual(rm["tab"], "diag")
        self.assertEqual(rm["dtype"], "account")
        self.assertEqual(rm["urlDtype"], "account")
        self.assertEqual(rm["adv"], "1001")
        self.assertEqual(rm["adId"], "999")
        self.assertEqual(rm["room"]["room_id"], "2002")
        self.assertEqual(rm["synced"], 1)

        rp = p["roomPadded"]
        self.assertEqual(rp["room"], {"room_id": "2002", "day": "2026-12-27", "show_id": "show_9", "name": "roomA", "adv": "1001"})
        self.assertEqual(rp["adv"], " 1001 ")
        self.assertEqual(rp["tab"], "diag")
        self.assertEqual(rp["dtype"], "account")
        self.assertEqual(rp["urlDtype"], "account")

        em = p["empty"]
        self.assertEqual(em["tab"], "liuyao")
        self.assertEqual(em["dtype"], "plan")
        self.assertIsNone(em["urlDtype"])
        self.assertIsNone(em["room"])
        self.assertIsNone(em["ctx"])
        self.assertEqual(em["embed"], {"on": False, "modal": False, "autorun": False, "started": False})
        self.assertEqual(em["body"], [])
        self.assertEqual(em["ctxApplied"], 0)
        self.assertEqual(em["synced"], 0)

        self.assertEqual(p["qimen"]["tab"], "qimen")
        self.assertIsNone(p["qimen"]["ctx"])
        self.assertEqual(p["records"]["tab"], "records")
        self.assertEqual(p["settings"]["tab"], "settings")

    # ---------- 2. dgCast 行为 ----------
    def test_dgcast_room_and_account(self):
        d = self.D["dg"]
        r = d["roomAccount"]
        self.assertEqual(len(r["calls"]), 1)
        c = r["calls"][0]
        self.assertEqual(c["path"], "/api/ai/interpret")
        self.assertEqual(c["opts"]["method"], "POST")
        self.assertEqual(c["opts"]["body"], {"module": "account", "target": {"adv": "1001", "room_id": "2002", "day": "2026-12-27", "show_id": "show_9", "ctx_name": "直播间A"}})
        self.assertEqual(r["recordId"], "rec-room-1")
        self.assertEqual(r["adv"], "1001")
        self.assertEqual(r["adId"], "999")
        self.assertIn("直播诊断", r["html"])
        self.assertNotIn("账户诊断", r["html"])
        self.assertNotIn("计划诊断", r["html"])
        self.assertIn("直播摘要", r["html"])
        self.assertIn("data-ai-followup", r["html"])
        self.assertEqual(r["toasts"], [{"msg": "诊断完成", "type": "ok"}])
        self.assertFalse(r["busy"])
        self.assertFalse(r["goDisabled"])
        self.assertEqual(r["goText"], "诊断本场直播")

        rn = d["roomNonNumeric"]
        self.assertEqual(rn["calls"][0]["opts"]["body"], {"module": "account", "target": {"adv": "1001", "room_id": "room-abc", "day": "2026-12-27", "show_id": "show_9", "ctx_name": "直播间A"}})
        self.assertIn("直播诊断", rn["html"])
        self.assertNotIn("账户诊断", rn["html"])

        lg = d["legacyRoom"]
        self.assertEqual(lg["calls"][0]["opts"]["body"], {"module": "account", "target": {"adv": "1001", "room_id": "2002"}})
        self.assertIn("直播诊断", lg["html"])
        self.assertNotIn("账户诊断", lg["html"])

        # R20：roomMode 下强制走 account 并带直播上下文（旧 plan-with-room 行为已由需求替换）
        p = d["planWithRoomCtx"]
        self.assertEqual(p["calls"][0]["opts"]["body"], {"module": "account", "target": {"adv": "1001", "room_id": "2002", "day": "2026-12-27", "show_id": "show_9", "ctx_name": "直播间A"}})
        self.assertIn("直播诊断", p["html"])
        self.assertNotIn("计划诊断", p["html"])
        self.assertNotIn("账户诊断", p["html"])

        a = d["accountNoRoom"]
        self.assertEqual(a["calls"][0]["opts"]["body"], {"module": "account", "target": {"adv": "1001"}})
        self.assertIn("账户诊断", a["html"])
        self.assertNotIn("直播诊断", a["html"])

        m = d["advMismatch"]
        self.assertEqual(m["calls"][0]["opts"]["body"], {"module": "account", "target": {"adv": "1002"}})
        self.assertIn("账户诊断", m["html"])
        self.assertNotIn("直播诊断", m["html"])

    def test_dgcast_validation(self):
        d = self.D["dg"]
        pa = d["planNoAdId"]
        self.assertEqual(pa["calls"], [])
        self.assertEqual(pa["toasts"], [{"msg": "计划诊断需要计划 ID（ad_id）", "type": "err"}])
        self.assertFalse(pa["busy"])
        self.assertFalse(pa["goDisabled"])
        self.assertEqual(pa["html"], "")
        self.assertEqual(pa["adv"], "1001")
        self.assertEqual(pa["adId"], "")

        na = d["noAdv"]
        self.assertEqual(na["calls"], [])
        self.assertEqual(na["toasts"], [{"msg": "请填写商家 ID（adv）", "type": "err"}])
        self.assertFalse(na["busy"])
        self.assertIsNone(na["adv"])
        self.assertIsNone(na["adId"])
        self.assertEqual(na["html"], "")

    def test_plan_19digit_ids_sent_as_exact_strings(self):
        """R15：19 位 adv/ad_id 以纯数字字符串发送，JS Number 精度丢失不再发生。"""
        r = self.D["dg"]["planBigId"]
        self.assertEqual(len(r["calls"]), 1)
        c = r["calls"][0]
        self.assertEqual(c["path"], "/api/ai/interpret")
        self.assertEqual(c["opts"]["method"], "POST")
        self.assertEqual(c["opts"]["body"], {
            "module": "plan",
            "target": {"adv": "9000000000000000002", "ad_id": "9000000000000000003"},
        })
        self.assertEqual(c["opts"]["body"]["target"]["ad_id"], "9000000000000000003")
        self.assertEqual(c["opts"]["body"]["target"]["adv"], "9000000000000000002")
        self.assertNotEqual(c["opts"]["body"]["target"]["ad_id"], "9000000000000000004")  # 不是 Number 后的值
        self.assertEqual(r["recordId"], "rec-plan-big")
        self.assertIn("计划诊断", r["html"])
        self.assertEqual(r["adv"], "9000000000000000002")
        self.assertEqual(r["adId"], "9000000000000000003")

    # ---------- 1/2. PNG 导出 ----------
    def test_png_export(self):
        p = self.D["png"]
        for name in ("plan", "room", "off", "roomOff", "legacy"):
            self.assertTrue(p[name]["ok"], "%s: %s" % (name, p[name].get("error")))
            self.assertGreaterEqual(p[name]["blobs"], 1, name)
            self.assertNotIn("证据", p[name]["joined"], name)
            for bad in ("E1", "E2", "E3", "【证据", "证据：", "narr-ev", "ev-code"):
                self.assertNotIn(bad, p[name]["joined"], "%s %s" % (name, bad))

        plan = p["plan"]["joined"]
        for t in ("油墩子助手 · AI 工作台", "复盘长图 · 仅供内部娱乐参考", "计划诊断", "表现良好",
                  "计划复盘", "问事：为什么点击率低", "AI 解读（已通过校验）", "自然叙事摘要",
                  "· 观察一", "· 观察二", "· 字符串观察三", "免责声明：仅供内部娱乐参考"):
            self.assertIn(t, plan, t)
        self.assertNotIn("直播诊断", plan)
        self.assertNotIn("账户诊断", plan)

        room = p["room"]["joined"]
        for t in ("直播诊断", "直播复盘", "自然叙事摘要", "AI 解读（已通过校验）"):
            self.assertIn(t, room, t)
        self.assertNotIn("账户诊断", room)
        self.assertNotIn("计划诊断", room)

        off = p["off"]["joined"]
        for t in ("计划诊断", "复盘", "本图不含 AI 文案（AI 解读未开启 / 未通过校验），展示规则盘面。"):
            self.assertIn(t, off, t)
        for bad in ("AI 解读（已通过校验）", "自然叙事摘要", "直播诊断", "账户诊断"):
            self.assertNotIn(bad, off, bad)

        roff = p["roomOff"]["joined"]
        for t in ("直播诊断", "复盘", "本图不含 AI 文案（AI 解读未开启 / 未通过校验），展示规则盘面。"):
            self.assertIn(t, roff, t)
        for bad in ("AI 解读（已通过校验）", "自然叙事摘要", "账户诊断", "计划诊断"):
            self.assertNotIn(bad, roff, bad)

        legacy = p["legacy"]["joined"]
        for t in ("旧摘要", "· 字符串观察三", "· 对象观察"):
            self.assertIn(t, legacy, t)


class AiR16InterpretBehaviorTest(unittest.TestCase):
    """R16：interpret() 失败/拒收/成功与历史失败记录重试（真实 ai.js 函数 + fake DOM）。"""

    @classmethod
    def setUpClass(cls):
        node = _node_bin()
        if not node:
            raise unittest.SkipTest("node 不可用，跳过 ai.js 行为测试")
        data, err = _run_harness(node, _read("ai.js"), harness=_build_interpret_harness(_read("ai.js")))
        if err:
            raise AssertionError("R16 interpret harness 运行失败：" + err)
        cls.D = data["interp"]

    # ---------- 5. interpret() 失败/拒收/成功 ----------
    def test_failed_response_clears_old_narrative_and_toasts_error(self):
        f = self.D["failed"]
        # 点击后立即进入 loading（按钮禁用 + 生成中），且只发一次请求
        self.assertEqual(f["during"]["calls"], 1)
        self.assertTrue(f["during"]["disabled"])
        self.assertIn("生成中", f["during"]["btnHtml"])
        self.assertEqual(len(f["calls"]), 1)
        self.assertEqual(f["calls"][0]["path"], "/api/ai/interpret")
        self.assertEqual(f["calls"][0]["opts"]["method"], "POST")
        self.assertEqual(f["calls"][0]["opts"]["body"]["module"], "plan")
        # 以响应为准：旧 ai_validated narrative 被清掉，ai.status / ai_status 同步
        self.assertEqual(f["ai"]["status"], "failed")
        self.assertIsNone(f["ai"].get("narrative"))
        self.assertNotIn("自然叙事摘要", f["html"])
        self.assertEqual(f["aiStatus"], "failed")
        self.assertTrue(f["sameRecord"])
        # 卡片：明确失败 + 后端 message + 重试入口；不出现旧文案/旧叙事
        html = f["html"]
        self.assertIn("失败 · 未生成解读", html)
        self.assertIn("模型这次输出过长，没有完整返回，本次未生成解读。请重试。", html)
        self.assertIn("重试 AI 解读", html)
        self.assertIn('data-ai-regen="1"', html)
        self.assertNotIn("开 · 已校验", html)
        self.assertNotIn("本地规则", html)
        self.assertNotIn("已降级", html)
        # toast 为错误，不是“AI 解读完成”
        self.assertEqual(len(f["toasts"]), 1)
        self.assertEqual(f["toasts"][0]["type"], "err")
        self.assertIn("AI 解读未成功", f["toasts"][0]["msg"])
        self.assertIn("模型这次输出过长", f["toasts"][0]["msg"])
        self.assertNotIn("AI 解读完成", f["toasts"][0]["msg"])
        # 不会自动重试
        self.assertEqual(f["callsAfterWait"], 1)

    def test_rejected_response_clears_narrative_and_hides_local(self):
        r = self.D["rejected"]
        self.assertEqual(len(r["calls"]), 1)
        self.assertEqual(r["ai"]["status"], "rejected")
        self.assertIsNone(r["ai"].get("narrative"))
        self.assertEqual(r["aiStatus"], "rejected")
        self.assertTrue(r["sameRecord"])
        html = r["html"]
        self.assertIn("未通过校验 · 未生成解读", html)
        self.assertIn("原因：模型输出包含绝对化或承诺性表述，本次未通过校验，未生成解读。", html)
        self.assertIn("过于绝对/承诺性的说法", html)
        self.assertIn("<code>banned_phrase</code>", html)
        self.assertIn("重试 AI 解读", html)
        self.assertNotIn("自然叙事摘要", html)
        self.assertNotIn("本地规则", html)
        self.assertNotIn("开 · 已校验", html)
        self.assertEqual(len(r["toasts"]), 1)
        self.assertEqual(r["toasts"][0]["type"], "err")
        self.assertEqual(r["toasts"][0]["msg"], "AI 解读未通过校验，本次未生成解读")

    def test_rejected_response_with_legacy_local_narrative_not_rendered(self):
        r = self.D["rejectedOldLocal"]
        self.assertEqual(len(r["calls"]), 1)
        self.assertEqual(r["ai"]["status"], "rejected")
        self.assertEqual(r["aiStatus"], "rejected")
        html = r["html"]
        self.assertIn("未通过校验 · 未生成解读", html)
        self.assertNotIn("旧本地规则摘要正文", html)
        self.assertNotIn("本地规则", html)
        self.assertNotIn("自然叙事摘要", html)
        self.assertNotIn("ai-narr", html)
        self.assertIn("重试 AI 解读", html)
        self.assertEqual(r["toasts"][0]["type"], "err")
        self.assertNotIn("AI 解读完成", r["toasts"][0]["msg"])

    def test_ok_response_toasts_success_and_shows_followup(self):
        o = self.D["ok"]
        self.assertEqual(len(o["calls"]), 1)
        self.assertEqual(o["calls"][0]["path"], "/api/ai/interpret")
        self.assertEqual(o["calls"][0]["opts"]["body"]["module"], "plan")
        self.assertEqual(o["ai"]["status"], "ok")
        self.assertEqual(o["ai"]["narrative"]["summary"], "本次新的模型叙事。")
        self.assertEqual(o["ai"]["narrative"]["source"], "ai_validated")
        self.assertEqual(o["aiStatus"], "ok")
        self.assertTrue(o["sameRecord"])
        html = o["html"]
        self.assertIn('class="ai-card on"', html)
        self.assertIn("开 · 已校验", html)
        self.assertIn("本次新的模型叙事。", html)
        self.assertIn("先查定向", html)
        # 失败时的旧 message 不再残留；成功后追问入口出现，重试按钮消失
        self.assertNotIn("模型调用失败", html)
        self.assertNotIn("失败 · 未生成解读", html)
        self.assertNotIn("data-ai-regen", html)
        self.assertIn("data-ai-followup", html)
        self.assertIn("继续追问", html)
        self.assertEqual(o["toasts"], [{"msg": "AI 解读完成", "type": "ok"}])

    def test_network_error_restores_retry_button_and_toasts_error(self):
        e = self.D["netErr"]
        self.assertEqual(e["during"]["disabled"], True)
        self.assertIn("生成中", e["during"]["html"])
        self.assertEqual(len(e["calls"]), 1)
        self.assertEqual(len(e["toasts"]), 1)
        self.assertEqual(e["toasts"][0]["type"], "err")
        self.assertNotIn("AI 解读完成", e["toasts"][0]["msg"])
        # loading 状态正确结束，按钮恢复可点
        self.assertFalse(e["disabled"])
        self.assertEqual(e["text"], "重试 AI 解读")
        self.assertEqual(e["aiStatus"], "failed")

    # ---------- 6. 历史失败记录重试 ----------
    def test_history_qimen_failed_retry_same_record_updates_card(self):
        h = self.D["histQimen"]
        before = h["before"]
        # 旧失败记录（历史详情）：显示失败原因与重试按钮，不渲染本地内容
        self.assertIn("失败 · 未生成解读", before["detailHtml"])
        self.assertIn("模型调用失败，请稍后重试。", before["detailHtml"])
        self.assertIn("重试 AI 解读", before["detailHtml"])
        self.assertIn('data-ai-regen="1"', before["detailHtml"])
        self.assertNotIn("自然叙事摘要", before["detailHtml"])
        self.assertNotIn("本地规则", before["detailHtml"])
        self.assertEqual(len(before["calls"]), 1)
        self.assertEqual(before["calls"][0]["path"], "/api/ai/history/rec-qm-1")
        self.assertEqual(before["toasts"], [])
        self.assertEqual(before["regenListeners"], 1)
        # 点击重试：同一 record 的 artifact_id，恰好一次请求
        self.assertEqual(len(h["calls"]), 2)
        self.assertEqual(h["calls"][1]["path"], "/api/ai/interpret")
        self.assertEqual(h["calls"][1]["opts"]["method"], "POST")
        self.assertEqual(h["calls"][1]["opts"]["body"], {"module": "qimen", "artifact_id": "rec-qm-1"})
        self.assertEqual(h["toasts"], [{"msg": "AI 解读完成", "type": "ok"}])
        # 成功后卡片更新为已校验的新叙事，旧失败文案消失
        self.assertEqual(len(h["replaced"]), 1)
        fresh = h["replaced"][0]
        self.assertIn('class="ai-card on"', fresh)
        self.assertIn("开 · 已校验", fresh)
        self.assertIn("本次新的模型叙事。", fresh)
        self.assertNotIn("失败 · 未生成解读", fresh)
        self.assertNotIn("模型调用失败", fresh)
        self.assertNotIn("本地规则", fresh)
        self.assertEqual(h["ai"]["status"], "ok")
        self.assertEqual(h["aiStatus"], "ok")
        # 本地记录状态同步更新（S.qm.record）
        self.assertTrue(h["sameRecord"])
        self.assertIsNotNone(h["qmRecord"])
        self.assertEqual(h["qmRecord"]["id"], "rec-qm-1")
        self.assertEqual(h["qmRecord"]["aiStatus"], "ok")
        self.assertEqual(h["qmRecord"]["ai"]["status"], "ok")
        self.assertEqual(h["qmRecord"]["ai"]["narrative"]["summary"], "本次新的模型叙事。")

    def test_history_plan_failed_retry_updates_record_and_followup(self):
        h = self.D["histPlan"]
        self.assertEqual(len(h["calls"]), 2)
        self.assertEqual(h["calls"][0]["path"], "/api/ai/history/rec-plan-h1")
        self.assertEqual(h["calls"][1]["path"], "/api/ai/interpret")
        self.assertEqual(h["calls"][1]["opts"]["body"], {"module": "plan", "target": {"adv": "1001", "ad_id": "999"}})
        self.assertEqual(h["toasts"], [{"msg": "AI 解读完成", "type": "ok"}])
        self.assertEqual(len(h["replaced"]), 1)
        fresh = h["replaced"][0]
        self.assertIn("开 · 已校验", fresh)
        self.assertIn("本次新的模型叙事。", fresh)
        self.assertNotIn("失败 · 未生成解读", fresh)
        # 重试成功后追问入口出现
        self.assertIn("data-ai-followup", fresh)
        self.assertIn("继续追问", fresh)
        self.assertEqual(h["ai"]["status"], "ok")
        self.assertEqual(h["aiStatus"], "ok")
        self.assertTrue(h["sameRecord"])
        self.assertIsNotNone(h["dgRecord"])
        self.assertEqual(h["dgRecord"]["id"], "rec-plan-h1")
        self.assertEqual(h["dgRecord"]["aiStatus"], "ok")
        self.assertEqual(h["dgRecord"]["ai"]["status"], "ok")
        self.assertEqual(h["dgRecord"]["ai"]["narrative"]["source"], "ai_validated")


if __name__ == "__main__":
    unittest.main()
