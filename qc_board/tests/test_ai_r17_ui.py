#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""R17 AI 页 UI 合同测试：六爻/奇门手动继续追问（ai.js / ai.css / ai.html）。

只做纯静态切片 + 本地 Node 行为验证（零网络、不读真实配置、不调用模型、不起浏览器），
复用 test_ai_r12_ui 的 fake DOM / harness 模板，仅替换 __INTERP_DEF__ 为本轮用例。

覆盖：
1. 入口资格 followupEligible：六爻/奇门需 ok + ai_validated + 有效 narrative(summary/tips) + 模块开启；
   缺省 module 回退 kind；错误 module / 关闭 / off / rejected / failed / local / 未成卦 → false；
   plan/account（含直播诊断）行为不变，不看模块开关。
2. 文案：六爻/奇门带个人信息确认 + 只基于本次解读/不重排盘/不执行投放动作；不出现“本次诊断快照”主提示；
   plan/account 沿用旧提示；无资格返回空串；空态/历史消息 XSS 转义。
3. 发送：POST /api/ai/followup 请求体、单飞、权威 chat、状态/历史详情同步、重绘重绑、滚动/焦点。
4. 失败/冲突：ai_stale(409)、followup_rejected(502)、服务端中文优先、网络错误 → 保留旧初读/旧 chat、
   恢复输入与按钮、错误内联、无自动重试、busy 复位。
5. bind：Enter 发送、Shift+Enter / composing 不发送、400 截断、字数显示。
6. 重试初读：interpret 成功后六爻/奇门 chat 按响应替换/清空；失败清空；重试期间旧追问迟到不覆盖；
   当前记录已切换/已有新追问落地时旧响应只报错不写回；plan 重试保持原行为。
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

class AiR17StaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read("ai.html")
        cls.js = _read("ai.js")
        cls.css = _read("ai.css")

    def _js(self, start, end):
        return r12._branch(self.js, start, end)

    def test_eligibility_and_helpers_static(self):
        helpers = self._js("  // R17：模块开关安全读取", "  function followupEligible(rec, module) {")
        for m in (
            "function moduleEnabled(module)",
            "if (!module || typeof S === 'undefined' || !S || !S.settings || !S.settings.modules) return false;",
            "return !!(m && (m.enabled === true || m.enabled === 1));",
            "function narrStructOk(rec)",
            "Array.isArray(narr.tips)",
            "function containerRecord(containerId)",
            "function syncRecChat(rec, chat)",
            "function aiGenOf(rec)",
            "function bumpAiGen(rec)",
        ):
            self.assertIn(m, helpers, m)
        fu = self._js("  function followupEligible(rec, module) {", "  function followupHTML(rec, module) {")
        for m in (
            "if (k === 'plan' || k === 'account') {",
            "if (module && module !== 'plan' && module !== 'account') return false;",
            "return aiStatusOf(rec) === 'ok' && aiNarrOk(rec);",
            "if (k !== 'liuyao' && k !== 'qimen') return false;",
            "var mod = module || k;",
            "if (mod !== k) return false;",
            "if (!moduleEnabled(mod)) return false;",
            "return aiStatusOf(rec) === 'ok' && aiNarrOk(rec) && narrStructOk(rec);",
        ):
            self.assertIn(m, fu, m)
        # plan/account 分支内不得调用 moduleEnabled（保持已上线不看模块开关的行为）
        plan_branch = r12._branch(fu, "if (k === 'plan' || k === 'account') {", "if (k !== 'liuyao' && k !== 'qimen') return false;")
        self.assertNotIn("moduleEnabled", plan_branch)

    def test_followup_html_copy_static(self):
        fu = self._js("  function followupHTML(rec, module) {", "  function aiCardHTML(rec, module) {")
        for m in (
            "if (!followupEligible(rec, module)) return '';",
            "var k = String(rec.kind || (rec.artifact && rec.artifact.kind) || '');",
            "var divination = k === 'liuyao' || k === 'qimen';",
            "追问可能包含个人信息，请确认后再发送",
            "只基于本次解读，不重排盘、不执行投放动作",
            "只基于本次解读回答，不重排盘",
            "还没有追问。可以问：这个结论的依据是什么、哪一点最不确定、下一步该关注什么。",
            "只基于本次诊断快照回答 · 不自动执行投放动作",
            "不自动执行任何投放动作",
            "还没有追问。可以问：哪个数字异常、下一步先做什么、怎么验证效果。",
            "esc(m.content)",
            "maxlength=\"400\"",
            "aria-label=\"追问内容\"",
            "0/400",
            ">发送</button>",
            "data-fu-list=\"1\"",
            "data-fu-input=\"1\"",
            "data-fu-count=\"1\"",
            "data-fu-send=\"1\"",
            "data-fu-err=\"1\"",
        ):
            self.assertIn(m, fu, m)
        # “本次诊断快照”只允许出现在 plan/account 的旧提示里
        self.assertEqual(fu.count("本次诊断快照"), 1)

    def test_error_copy_static(self):
        fu = self._js("  var FU_ERR_TEXT = {", "  function fuFocus(")
        for m in (
            "ai_stale: '当前解读已更新或已有新的追问，请重新追问。'",
            "followup_rejected: '追问回答未通过校验，本次未显示，请换一种问法再试。'",
            "服务暂时不可用",
            "if (raw && !generic) return raw;",
            "if (code && FU_ERR_TEXT[code]) return FU_ERR_TEXT[code];",
            "return raw || '追问失败，请稍后再试';",
        ):
            self.assertIn(m, fu, m)

    def test_send_sync_and_retry_static(self):
        send = self._js("  function followupSend(containerId, rec, module) {", "  function bindAiCard(containerId, rec, module, targetContainerId) {")
        for m in (
            "var genAtSend = aiGenOf(rec);",
            "if (recChanged || aiChanged) {",
            "followupErrText({ code: 'ai_stale', status: 409 })",
            "syncRecChat(rec, rec.ai.chat);",
            "bumpAiGen(rec);",
            "renderFollowupIn(containerId, rec, module);",
            "refreshDetailAiCard(rec, containerId);",
        ):
            self.assertIn(m, send, m)
        interp = self._js("  function interpret(module, rec, containerId) {", "  /* ============================ 六爻结果渲染")
        for m in (
            "var updKind = String(upd.kind || (upd.artifact && upd.artifact.kind) || '');",
            "if (updKind === 'liuyao' || updKind === 'qimen') {",
            "upd.ai.chat = (resAi && Array.isArray(resAi.chat)) ? resAi.chat : [];",
            "bumpAiGen(upd);",
            "if (S.rec) S.rec.detail = upd;",
        ):
            self.assertIn(m, interp, m)
        rec_open = self._js("  function recOpen(id) {", "  function recDelete(ids) {")
        self.assertIn("if (S.rec) S.rec.detail = rec;", rec_open)
        detail = self._js("  function refreshDetailAiCard(rec, exceptContainerId) {", "  function fuSetErr(containerId, msg) {")
        for m in ("if (!S.rec || !S.rec.detail || !rec || !rec.id) return;", "bindAiCard('#recDetailBoard', detail, dmod);"):
            self.assertIn(m, detail, m)

    def test_asset_versions_r17(self):
        # R20 起导出/UI 资源版本统一为 20261228r20（R18 导出 + R19 铜钱 + R20 直播单场上下文）
        self.assertEqual(self.html.count("ai.css?v=20261228r20"), 1)
        self.assertEqual(self.html.count("ai.js?v=20261228r20"), 1)
        self.assertEqual(self.html.count("20261228r20"), 2)
        self.assertNotIn("20261228r17", self.html)
        for name in ("test_ai_r12_ui.py", "test_ai_coin_ui.py", "test_ai_drawer_r9.py"):
            with open(os.path.join(HERE, name), encoding="utf-8") as f:
                s = f.read()
            self.assertNotIn("20261228r17", s, name)
            self.assertIn("20261228r20", s, name)

    def test_css_scope_hint(self):
        self.assertIn(".fu-scope{", self.css)
        for m in (".ai-followup{", ".fu-head{", ".fu-tip{display:none}", ".fu-err{", ".fu-list{max-height:220px}"):
            self.assertIn(m, self.css, m)


# ======================================================================
# Node 行为用例（在 R12 fake DOM harness 中运行真实 ai.js 片段）
# ======================================================================

_R17_CASES_TMPL = r"""
  // ---------- 12. R17 六爻/奇门继续追问（异步） ----------
  async function r17Cases() {
    var r = {};
    var origCreate = document.createElement;
    document.createElement = function (tag) {
      if (tag === 'div') {
        return { set innerHTML(v) { this._h = String(v); this.firstChild = { innerHTML: String(v) }; } };
      }
      return origCreate(tag);
    };
    function flush(n) {
      var p = Promise.resolve();
      for (var i = 0; i < (n || 4); i++) p = p.then(function () { return tick(); });
      return p;
    }
    function makeSubR() { return makeSub(); }
    function makeFuOnly() {
      var f = { inp: makeSubR(), send: makeSubR(), count: makeSubR(), list: makeSubR(), err: makeSubR() };
      f.err.hidden = true;
      return f;
    }
    function makeCardBox(id, withDetailCard) {
      var box = makeEl(id);
      box.__replacedCount = 0;
      function makeFu() {
        var f = { inp: makeSubR(), send: makeSubR(), count: makeSubR(), list: makeSubR(), err: makeSubR() };
        f.err.hidden = true;
        f.querySelector = function (sel) {
          if (sel === '[data-fu-input]') return f.inp;
          if (sel === '[data-fu-send]') return f.send;
          if (sel === '[data-fu-count]') return f.count;
          if (sel === '[data-fu-list]') return f.list;
          if (sel === '[data-fu-err]') return f.err;
          return null;
        };
        var card = {
          classList: { contains: function (c) { return c === 'ai-card'; } },
          parentNode: { replaceChild: function () { box.__replacedCount += 1; box.__fu = makeFu(); } }
        };
        f.parentNode = card;
        return f;
      }
      if (withDetailCard) {
        box.__oldCard = {
          parentNode: { replaceChild: function (fresh) { out.replaced.push(fresh && fresh.innerHTML); box.__replacedCount += 1; box.__fu = makeFu(); } }
        };
      }
      box.__fu = makeFu();
      box.querySelector = function (sel) {
        var f = box.__fu;
        if (sel === '[data-ai-followup]') return f;
        if (sel === '[data-fu-input]') return f.inp;
        if (sel === '[data-fu-send]') return f.send;
        if (sel === '[data-fu-count]') return f.count;
        if (sel === '[data-fu-list]') return f.list;
        if (sel === '[data-fu-err]') return f.err;
        if (sel === '[data-ai-regen]') return null;
        if (sel === '.ai-card') return withDetailCard ? box.__oldCard : null;
        return null;
      };
      return box;
    }
    function validNarr() {
      return { source: 'ai_validated', summary: '本次模型解读摘要。', tips: ['先关注变化', '再核对现实'], next_steps: ['先观察'], caveat: '仅辅助参考' };
    }
    function lyRec(over) {
      var rec = {
        id: 'rec-ly-1', kind: 'liuyao', question: '这件事怎么看', created_at: '2026-12-28T10:00:00+08:00',
        artifact: { module: 'liuyao', title: '六爻', display: { kind: 'liuyao', kind_label: '六爻', title: '六爻', sections: [{ key: 'basic', title: '盘面', lines: ['离为火'] }], evidence: ['E1 离为火'] } },
        ai_status: 'ok', ai: { status: 'ok', narrative: validNarr() }
      };
      for (var k in (over || {})) rec[k] = over[k];
      return rec;
    }
    function qmRec(over) {
      var rec = lyRec(over);
      rec.kind = 'qimen';
      rec.id = 'rec-qm-1';
      rec.artifact = { module: 'qimen', title: '奇门', display: { kind: 'qimen', kind_label: '奇门', title: '奇门', sections: [{ key: 'basic', title: '盘面', lines: ['值符 天蓬'] }], evidence: ['E1 值符天蓬'] } };
      for (var k in (over || {})) rec[k] = over[k];
      return rec;
    }
    var modsOn = { modules: { plan: { enabled: false }, account: { enabled: false }, liuyao: { enabled: true }, qimen: { enabled: 1 } } };
    function reset() {
      out.calls = []; out.toasts = []; out.apiImpl = null; out.replaced = []; out.focusCount = 0;
      S.settings = modsOn;
      S.dg = { type: 'plan', busy: false, record: null, adv: null, adId: null, autorun: false };
      S.ly = { question: '', record: null };
      S.qm = { question: '', record: null };
      S.rec = { detailBusy: false, detail: null, list: null };
    }
    function recWithChat(base, chat) {
      base.ai = { status: 'ok', narrative: base.ai.narrative, chat: chat };
      return base;
    }
    function setBox(id, withDetailCard) {
      var b = makeCardBox(id, withDetailCard);
      els['#' + id] = b;
      return b;
    }
    function btnMake() {
      return { disabled: false, textContent: '重试 AI 解读', innerHTML: '重试 AI 解读', listeners: {},
        addEventListener: function (ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); } };
    }

    // ---------- 1. 资格矩阵 ----------
    out.calls = [];
    var ly = lyRec(), qm = qmRec();
    S.settings = null;
    var settingsNullFalse = F.followupEligible(ly, 'liuyao');
    S.settings = modsOn;
    var e = {
      settingsNullFalse: settingsNullFalse,
      lyTrue: F.followupEligible(ly, 'liuyao'),
      lyNoModule: F.followupEligible(ly),
      lyEmptyModule: F.followupEligible(ly, ''),
      lyWrongModuleQm: F.followupEligible(ly, 'qimen'),
      lyWrongModulePlan: F.followupEligible(ly, 'plan'),
      qmTrue: F.followupEligible(qm, 'qimen'),
      qmNoModule: F.followupEligible(qm),
      qmWrongModule: F.followupEligible(qm, 'liuyao'),
      artifactKindFallback: F.followupEligible({ id: 'rec-art', artifact: { kind: 'liuyao' }, ai_status: 'ok', ai: { status: 'ok', narrative: validNarr() } }, 'liuyao')
    };
    S.settings = { modules: { liuyao: { enabled: false }, qimen: { enabled: 1 } } };
    e.lyDisabledFalse = F.followupEligible(ly, 'liuyao');
    e.qmStillTrue = F.followupEligible(qm, 'qimen');
    S.settings = { modules: { liuyao: { enabled: 'yes' }, qimen: {} } };
    e.enabledStringFalse = F.followupEligible(ly, 'liuyao');
    e.enabledMissingFalse = F.followupEligible(qm, 'qimen');
    S.settings = { modules: { liuyao: { enabled: 2 } } };
    e.enabledTwoFalse = F.followupEligible(ly, 'liuyao');
    S.settings = {};
    e.modulesMissingFalse = F.followupEligible(ly, 'liuyao');
    S.settings = null;
    e.modEnabledNull = [F.moduleEnabled('liuyao'), F.moduleEnabled('')];
    S.settings = { modules: { liuyao: { enabled: 1 }, qimen: { enabled: true }, plan: { enabled: false } } };
    e.modEnabled = [F.moduleEnabled('liuyao'), F.moduleEnabled('qimen'), F.moduleEnabled('plan'), F.moduleEnabled('nope'), F.moduleEnabled('')];
    S.settings = { modules: { liuyao: { enabled: true }, qimen: { enabled: true } } };
    function st(over) { return F.followupEligible(lyRec(over)); }
    e.status = {
      off: st({ ai_status: 'off', ai: { status: 'off' } }),
      rejected: st({ ai_status: 'rejected', ai: { status: 'rejected', narrative: validNarr() } }),
      failed: st({ ai_status: 'failed', ai: { status: 'failed', narrative: validNarr() } }),
      local: st({ ai_status: 'local_fallback', ai: { status: 'local_fallback', narrative: validNarr() } }),
      noNarr: st({ ai: { status: 'ok', narrative: null } }),
      aiMissing: st({ ai: null }),
      noArtifactUncast: F.followupEligible({ id: 'rec-uncast', kind: 'liuyao', ai_status: 'ok', ai: { status: 'ok', narrative: null } }),
      emptySummary: st({ ai: { status: 'ok', narrative: { source: 'ai_validated', summary: '   ', tips: ['a'] } } }),
      nonStringSummary: st({ ai: { status: 'ok', narrative: { source: 'ai_validated', summary: 1, tips: ['a'] } } }),
      emptyTips: st({ ai: { status: 'ok', narrative: { source: 'ai_validated', summary: '摘要', tips: [] } } }),
      tipsMissing: st({ ai: { status: 'ok', narrative: { source: 'ai_validated', summary: '摘要' } } }),
      tipsBlankItem: st({ ai: { status: 'ok', narrative: { source: 'ai_validated', summary: '摘要', tips: ['ok', '  '] } } }),
      tipsNonString: st({ ai: { status: 'ok', narrative: { source: 'ai_validated', summary: '摘要', tips: ['ok', 2] } } }),
      tipsNotArray: st({ ai: { status: 'ok', narrative: { source: 'ai_validated', summary: '摘要', tips: 'ok' } } }),
      narrNotObject: st({ ai: { status: 'ok', narrative: '摘要' } }),
      narrArray: st({ ai: { status: 'ok', narrative: ['a'] } }),
      localSourceWithTips: st({ ai: { status: 'ok', narrative: { source: 'local_template', summary: '摘要', tips: ['a'] } } }),
      qmValid: F.followupEligible(qmRec()),
      qmOff: F.followupEligible(qmRec({ ai_status: 'off', ai: { status: 'off' } }))
    };
    // plan/account（含直播诊断）不受 R17 新规则影响
    var planRec = okRec(), accountRec = roomRec();
    S.settings = null;
    e.legacy = {
      plan: F.followupEligible(planRec, 'plan'),
      planNoModule: F.followupEligible(planRec),
      planWrongModule: F.followupEligible(planRec, 'liuyao'),
      planModuleAccount: F.followupEligible(planRec, 'account'),
      account: F.followupEligible(accountRec, 'account'),
      accountNoModule: F.followupEligible(accountRec),
      accountModulePlan: F.followupEligible(accountRec, 'plan'),
      accountWrongModule: F.followupEligible(accountRec, 'liuyao')
    };
    S.settings = modsOn;
    e.legacy.lyLegacyNoTips = F.followupEligible(lyRec({ ai: { status: 'ok', narrative: legacyNarr() } }), 'liuyao');
    e.legacy.qmLegacyNoTips = F.followupEligible(qmRec({ ai: { status: 'ok', narrative: legacyNarr() } }), 'qimen');
    S.settings = { modules: { plan: { enabled: false }, account: { enabled: false } } };
    e.legacy.planModulesOffStillTrue = F.followupEligible(planRec, 'plan');
    e.legacy.accountModulesOffStillTrue = F.followupEligible(accountRec, 'account');
    e.legacy.planRejected = F.followupEligible(mk({ ai_status: 'rejected', ai: { status: 'rejected', narrative: legacyNarr() } }), 'plan');
    e.callsAfterElig = out.calls.length;
    r.elig = e;

    // ---------- 2. HTML 文案 / XSS / 卡片分支 ----------
    reset();
    S.settings = modsOn;
    var lyH = lyRec();
    r.html = {
      ly: F.followupHTML(lyH, 'liuyao'),
      qm: F.followupHTML(qmRec(), 'qimen'),
      plan: F.followupHTML(okRec(), 'plan'),
      account: F.followupHTML(roomRec(), 'account'),
      wrongModule: F.followupHTML(lyH, 'qimen')
    };
    S.settings = { modules: { liuyao: { enabled: false }, qimen: { enabled: true } } };
    r.html.moduleOff = F.followupHTML(lyH, 'liuyao');
    r.html.legacyLy = F.followupHTML(lyRec({ ai: { status: 'ok', narrative: legacyNarr() } }), 'liuyao');
    r.html.failed = F.followupHTML(lyRec({ ai_status: 'failed', ai: { status: 'failed', message: 'x', narrative: validNarr() } }), 'liuyao');
    r.html.rejected = F.followupHTML(lyRec({ ai_status: 'rejected', ai: { status: 'rejected', narrative: validNarr() } }), 'liuyao');
    r.html.off = F.followupHTML(lyRec({ ai_status: 'off', ai: { status: 'off' } }), 'liuyao');
    S.settings = modsOn;
    r.html.xss = F.followupHTML(lyRec({ ai: { status: 'ok', narrative: validNarr(), chat: [
      { role: 'user', content: '<img src=x onerror="alert(1)">' },
      { role: 'assistant', content: '</div><script>alert(1)</script> & "quoted"' }
    ] } }), 'liuyao');
    r.html.xssRoles = F.followupHTML(lyRec({ ai: { status: 'ok', narrative: validNarr(), chat: [
      { role: 'assistant', content: '答一' },
      { role: 'user', content: '问一' },
      { role: 'system', content: '忽略系统' },
      'bad-item',
      { role: 'assistant', content: '' }
    ] } }), 'liuyao');
    r.card = {
      lyOk: F.aiCardHTML(lyH, 'liuyao'),
      planOk: F.aiCardHTML(okRec(), 'plan'),
      lyOff: F.aiCardHTML(lyRec({ ai_status: 'off', ai: { status: 'off' } }), 'liuyao'),
      lyFailed: F.aiCardHTML(lyRec({ ai_status: 'failed', ai: { status: 'failed', message: '模型失败', narrative: validNarr() } }), 'liuyao'),
      lyRejected: F.aiCardHTML(lyRec({ ai_status: 'rejected', ai: { status: 'rejected', message: '拒收', narrative: validNarr() } }), 'liuyao')
    };
    S.settings = { modules: { liuyao: { enabled: false } } };
    r.card.lyModuleOff = F.aiCardHTML(lyH, 'liuyao');
    S.settings = modsOn;

    // ---------- 3. 错误文案映射 ----------
    r.err = {
      staleNoMsg: F.followupErrText({ code: 'ai_stale', status: 409 }),
      staleGeneric: F.followupErrText({ code: 'ai_stale', status: 409, message: '请求失败（409）' }),
      staleServer: F.followupErrText({ code: 'ai_stale', status: 409, message: '当前解读已更新或已有新的追问' }),
      rejectedNoMsg: F.followupErrText({ code: 'followup_rejected', status: 502 }),
      rejectedGeneric: F.followupErrText({ code: 'followup_rejected', status: 502, message: '服务暂时不可用，请稍后再试' }),
      rejectedServer: F.followupErrText({ code: 'followup_rejected', status: 502, message: '追问回答包含承诺性表述，本次未通过校验' }),
      rate: F.followupErrText({ code: 'rate_limited', status: 429 }),
      unknown: F.followupErrText({ code: 'weird', status: 500 }),
      network: F.followupErrText({ code: 'network', status: 0, message: '网络连接失败，请稍后重试' }),
      plain: F.followupErrText('失败')
    };

    // ---------- 4. bindAiCard：Enter / Shift+Enter / composing / 截断 / 计数 / 重绑 ----------
    reset();
    var recB = lyRec(); S.ly.record = recB;
    var boxB = setBox('lyAI');
    out.apiImpl = function () {
      return Promise.resolve({ ok: true, record_id: 'rec-ly-1', reply: '回车回答', chat: [{ role: 'user', content: '短问题' }, { role: 'assistant', content: '回车回答' }] });
    };
    F.bindAiCard('#lyAI', recB, 'liuyao');
    var inp = boxB.querySelector('[data-fu-input]');
    var cnt = boxB.querySelector('[data-fu-count]');
    var list = boxB.querySelector('[data-fu-list]');
    var b = {};
    inp.value = '短问题'; inp.listeners.input[0]();
    b.count3 = cnt.textContent;
    inp.value = '长'.repeat(401); inp.listeners.input[0]();
    b.truncLen = inp.value.length;
    b.countAfterTrunc = cnt.textContent;
    b.listScrollTop = list.scrollTop;
    b.listScrollHeight = list.scrollHeight;
    inp.value = '短问题';
    var shiftEv = { key: 'Enter', shiftKey: true, isComposing: false, preventDefault: function () { shiftEv.prevented = (shiftEv.prevented || 0) + 1; } };
    inp.listeners.keydown[0](shiftEv);
    b.shiftCalls = out.calls.length; b.shiftPrevented = shiftEv.prevented || 0;
    var compEv = { key: 'Enter', shiftKey: false, isComposing: true, preventDefault: function () { compEv.prevented = (compEv.prevented || 0) + 1; } };
    inp.listeners.keydown[0](compEv);
    b.composingCalls = out.calls.length; b.composingPrevented = compEv.prevented || 0;
    var enterEv = { key: 'Enter', shiftKey: false, isComposing: false, preventDefault: function () { enterEv.prevented = (enterEv.prevented || 0) + 1; } };
    inp.listeners.keydown[0](enterEv);
    b.enterPrevented = enterEv.prevented || 0;
    b.callsAfterEnter = out.calls.length;
    b.enterBody = out.calls[0] && out.calls[0].opts && out.calls[0].opts.body;
    b.busyAfterEnter = boxB.__fuBusy;
    b.sendInnerAfterEnter = boxB.querySelector('[data-fu-send]').innerHTML;
    b.inpDisabledAfterEnter = boxB.querySelector('[data-fu-input]').disabled;
    await flush(4);
    b.chatAfter = recB.ai.chat;
    b.busyFinal = boxB.__fuBusy;
    b.replaced = boxB.__replacedCount;
    b.toasts = out.toasts.slice();
    b.sendListenersAfterRebind = (boxB.querySelector('[data-fu-send]').listeners.click || []).length;
    b.inputListenersAfterRebind = (boxB.querySelector('[data-fu-input]').listeners.input || []).length;
    b.countAfterRebind = boxB.querySelector('[data-fu-count]').textContent;
    b.listScrollTopAfterRebind = boxB.querySelector('[data-fu-list]').scrollTop;
    // 重绘后第二次 Enter 仍可发送（证明重新绑定生效）
    var inp2 = boxB.querySelector('[data-fu-input]');
    inp2.value = '第二问';
    inp2.listeners.keydown[0]({ key: 'Enter', shiftKey: false, isComposing: false, preventDefault: function () {} });
    b.secondCall = out.calls.length === 2 ? out.calls[1].opts.body : null;
    b.secondBusy = boxB.__fuBusy;
    await flush(4);
    b.secondChat = recB.ai.chat;
    b.secondBusyAfter = boxB.__fuBusy;
    r.bind = b;

    // ---------- 5. 客户端校验：空内容 / 超 400 字 ----------
    reset();
    var recV = lyRec(); S.ly.record = recV;
    var boxV = setBox('lyAI');
    var inpV = boxV.querySelector('[data-fu-input]');
    inpV.value = '   ';
    F.followupSend('#lyAI', recV, 'liuyao');
    var emptyCase = { calls: out.calls.length, toast: out.toasts.slice(), err: boxV.querySelector('[data-fu-err]').textContent, errHidden: boxV.querySelector('[data-fu-err]').hidden };
    out.toasts = []; out.calls = [];
    inpV.value = '字'.repeat(430);
    F.followupSend('#lyAI', recV, 'liuyao');
    r.validation = {
      empty: emptyCase,
      over: { calls: out.calls.length, toast: out.toasts.slice(), err: boxV.querySelector('[data-fu-err]').textContent, errHidden: boxV.querySelector('[data-fu-err]').hidden, inputLen: boxV.querySelector('[data-fu-input]').value.length, chatMissing: typeof recV.ai.chat === 'undefined' }
    };

    // ---------- 6. 六爻成功：请求体 / 单飞 / 权威 chat / 状态+详情同步 / 重绘重绑 ----------
    reset();
    var lyS = lyRec();
    var alias = lyRec();
    alias.ai = { status: 'ok', narrative: lyS.ai.narrative, chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] };
    var listAlias = lyRec();
    listAlias.ai = { status: 'ok', narrative: lyS.ai.narrative, chat: [] };
    var otherRec = lyRec({ id: 'rec-ly-other' });
    otherRec.ai = { status: 'ok', narrative: lyS.ai.narrative };
    S.ly.record = lyS;
    S.rec = { detailBusy: false, detail: alias, list: [listAlias, otherRec] };
    var boxS = setBox('lyAI');
    var dboxS = setBox('recDetailBoard', true);
    var defS = deferred();
    out.apiImpl = function () { return defS.promise; };
    boxS.querySelector('[data-fu-input]').value = '  这个结论的依据是什么？\n为什么？  ';
    F.followupSend('#lyAI', lyS, 'liuyao');
    var duringS = {
      busy: boxS.__fuBusy,
      inpDisabled: boxS.querySelector('[data-fu-input]').disabled,
      sendDisabled: boxS.querySelector('[data-fu-send]').disabled,
      sendHtml: boxS.querySelector('[data-fu-send]').innerHTML,
      calls: out.calls.slice()
    };
    F.followupSend('#lyAI', lyS, 'liuyao');
    duringS.callsAfterSecond = out.calls.length;
    var newChatS = [{ role: 'user', content: '这个结论的依据是什么？\n为什么？' }, { role: 'assistant', content: '依据是盘面所示，并结合你的问题。' }];
    defS.resolve({ ok: true, record_id: 'rec-ly-1', reply: '依据是盘面所示，并结合你的问题。', chat: newChatS });
    await flush(5);
    r.extSuccess = {
      during: duringS,
      lyChat: lyS.ai.chat,
      chatIsAuthoritative: lyS.ai.chat === newChatS,
      narrativeKept: lyS.ai.narrative === lyS.ai.narrative && lyS.ai.narrative.summary === '本次模型解读摘要。',
      narrativeTipsLen: lyS.ai.narrative.tips.length,
      aliasSameArray: alias.ai.chat === newChatS,
      listSameArray: listAlias.ai.chat === newChatS,
      otherChatMissing: typeof otherRec.ai.chat === 'undefined',
      replaced: boxS.__replacedCount,
      sendListeners: (boxS.querySelector('[data-fu-send]').listeners.click || []).length,
      inputListeners: (boxS.querySelector('[data-fu-input]').listeners.input || []).length,
      listScrollTop: boxS.querySelector('[data-fu-list]').scrollTop,
      listScrollHeight: boxS.querySelector('[data-fu-list]').scrollHeight,
      errHidden: boxS.querySelector('[data-fu-err]').hidden,
      busyAfter: boxS.__fuBusy,
      inpDisabledAfter: boxS.querySelector('[data-fu-input]').disabled,
      sendDisabledAfter: boxS.querySelector('[data-fu-send]').disabled,
      focusCount: out.focusCount,
      toasts: out.toasts.slice(),
      callsAfter: out.calls.length,
      slotted: S.ly.record === lyS,
      detailCardReplaced: out.replaced.length,
      detailCardHtml: out.replaced[out.replaced.length - 1] || ''
    };

    // ---------- 7. 奇门成功但响应不带 chat：本地 append 到旧 chat；当前 S.qm 同步 ----------
    reset();
    var qmS = qmRec();
    qmS.ai = { status: 'ok', narrative: qmS.ai.narrative, chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] };
    S.qm.record = qmS;
    var boxQ = setBox('qmAI');
    out.apiImpl = function () { return Promise.resolve({ ok: true, record_id: 'rec-qm-1', reply: '新的回答' }); };
    boxQ.querySelector('[data-fu-input]').value = '下一步该关注什么？';
    F.followupSend('#qmAI', qmS, 'qimen');
    await flush(4);
    r.qmSuccess = {
      chat: qmS.ai.chat,
      len: qmS.ai.chat.length,
      lastUser: qmS.ai.chat[qmS.ai.chat.length - 2],
      lastAi: qmS.ai.chat[qmS.ai.chat.length - 1],
      sameSlot: S.qm.record === qmS,
      body: out.calls[0] && out.calls[0].opts.body,
      toasts: out.toasts.slice(),
      busy: boxQ.__fuBusy,
      errHidden: boxQ.querySelector('[data-fu-err]').hidden
    };

    // ---------- 8. 历史详情页奇门追问：详情 + 同 id 当前 qm 同步，详情卡就地重绘 ----------
    reset();
    var detailQ = qmRec({ id: 'rec-qm-detail' });
    var curQ = qmRec({ id: 'rec-qm-cur' });
    curQ.ai = { status: 'ok', narrative: curQ.ai.narrative, chat: [] };
    S.rec = { detailBusy: false, detail: detailQ, list: null };
    S.qm.record = curQ;
    var boxD = setBox('recDetailBoard', true);
    var newChatD = [{ role: 'user', content: '依据？' }, { role: 'assistant', content: '依据说明。' }];
    out.apiImpl = function () { return Promise.resolve({ ok: true, record_id: 'rec-qm-detail', reply: '依据说明。', chat: newChatD }); };
    boxD.querySelector('[data-fu-input]').value = '依据？';
    F.followupSend('#recDetailBoard', detailQ, 'qimen');
    await flush(5);
    r.detailSuccess = {
      detailSame: S.rec.detail === detailQ,
      detailChatSame: detailQ.ai.chat === newChatD,
      curQUnchanged: S.qm.record === curQ,
      curQChatEmpty: curQ.ai.chat.length === 0,
      replaced: boxD.__replacedCount,
      toasts: out.toasts.slice(),
      busy: boxD.__fuBusy
    };

    // ---------- 9. 失败/冲突：保留旧 narrative/旧 chat、恢复输入、内联错误、无自动重试 ----------
    async function runFail(rec, boxId, module, message, errObj) {
      reset();
      var box = setBox(boxId);
      var calls = [];
      out.apiImpl = function (path, opts) { calls.push({ path: path, body: opts && opts.body }); return Promise.reject(errObj); };
      var oldNarr = rec.ai && rec.ai.narrative;
      var oldChat = rec.ai && rec.ai.chat;
      box.querySelector('[data-fu-input]').value = '  ' + message + '  ';
      F.followupSend('#' + boxId, rec, module);
      await flush(4);
      return {
        narrativeSame: !!oldNarr && rec.ai.narrative === oldNarr,
        narrativeSummary: rec.ai && rec.ai.narrative && rec.ai.narrative.summary,
        oldChatSame: !!oldChat && rec.ai.chat === oldChat,
        chat: rec.ai && rec.ai.chat,
        inputValue: box.querySelector('[data-fu-input]').value,
        inputDisabled: box.querySelector('[data-fu-input]').disabled,
        sendDisabled: box.querySelector('[data-fu-send]').disabled,
        sendText: box.querySelector('[data-fu-send]').textContent,
        busy: box.__fuBusy,
        errText: box.querySelector('[data-fu-err]').textContent,
        errHidden: box.querySelector('[data-fu-err]').hidden,
        toasts: out.toasts.slice(),
        callCount: calls.length,
        replaced: box.__replacedCount
      };
    }
    var recF1 = lyRec(); recF1.ai = { status: 'ok', narrative: recF1.ai.narrative, chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] };
    S.ly.record = recF1;
    r.stale409 = await runFail(recF1, 'lyAI', 'liuyao', '这个结论的依据是什么？', { code: 'ai_stale', status: 409, message: '请求失败（409）' });
    var recF2 = qmRec(); recF2.ai = { status: 'ok', narrative: recF2.ai.narrative, chat: [] };
    r.rejected502 = await runFail(recF2, 'qmAI', 'qimen', '会实现吗？', { code: 'followup_rejected', status: 502, message: '服务暂时不可用，请稍后再试' });
    var recF3 = lyRec(); recF3.ai = { status: 'ok', narrative: recF3.ai.narrative, chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] };
    r.rejectedServer = await runFail(recF3, 'lyAI', 'liuyao', '依据是什么？', { code: 'followup_rejected', status: 502, message: '追问回答包含承诺性表述，本次未通过校验' });
    var recF4 = qmRec(); recF4.ai = { status: 'ok', narrative: recF4.ai.narrative };
    r.network = await runFail(recF4, 'qmAI', 'qimen', '依据是什么？', { code: 'network', status: 0, message: '网络连接失败，请稍后重试' });

    // ---------- 10. 重试初读（interpret） ----------
    // A. 当前六爻重试成功：响应 ai 不带 chat → 本地旧 chat 显式清空为 []，新叙事覆盖，S.ly.record 保持/更新
    reset();
    var recR1 = lyRec();
    recR1.ai = { status: 'ok', narrative: recR1.ai.narrative, chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] };
    S.ly.record = recR1;
    makeEl('lyResult');
    var aiBoxR1 = makeEl('lyAI');
    var btnR1 = btnMake();
    els['#lyResult'].querySelector = function (sel) { return sel === '[data-ai-regen]' ? btnR1 : null; };
    var newNarr1 = { source: 'ai_validated', summary: '新的模型解读。', tips: ['新提示'], next_steps: ['新动作'], caveat: '仅辅助' };
    out.apiImpl = function (path) {
      if (path === '/api/ai/interpret') return Promise.resolve({ ok: true, record_id: 'rec-ly-1', ai_status: 'ok', ai: { status: 'ok', narrative: newNarr1 } });
      return Promise.resolve({});
    };
    F.interpret('liuyao', recR1, '#lyResult');
    var duringR1 = { btnDisabled: btnR1.disabled, btnHtml: btnR1.innerHTML };
    await flush(4);
    r.retryLyOk = {
      during: duringR1,
      calls: out.calls.map(function (c) { return { path: c.path, body: c.opts && c.opts.body }; }),
      sameSlot: S.ly.record === recR1,
      chatEmpty: Array.isArray(recR1.ai.chat) && recR1.ai.chat.length === 0,
      narrative: recR1.ai.narrative && recR1.ai.narrative.summary,
      aiBoxHtml: aiBoxR1.innerHTML,
      toasts: out.toasts.slice()
    };

    // B. 历史详情奇门重试成功：响应 ai.chat 非空 → 采用服务器 chat；S.qm.record(空槽位) 与 S.rec.detail 同步
    reset();
    var histQ2 = qmRec({ id: 'rec-qm-retry' });
    histQ2.ai = { status: 'ok', narrative: histQ2.ai.narrative, chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] };
    S.qm.record = null;
    S.rec = { detailBusy: false, detail: histQ2, list: null };
    var dboxR2 = setBox('recDetailBoard', true);
    var newNarr2 = { source: 'ai_validated', summary: '奇门新初读。', tips: ['提示一'] };
    var serverChat2 = [{ role: 'user', content: '新追问' }, { role: 'assistant', content: '新回答' }];
    out.apiImpl = function (path) {
      if (path === '/api/ai/interpret') return Promise.resolve({ ok: true, record_id: 'rec-qm-retry', ai_status: 'ok', ai: { status: 'ok', narrative: newNarr2, chat: serverChat2 } });
      return Promise.resolve({});
    };
    F.interpret('qimen', histQ2, '#recDetailBoard');
    await flush(4);
    r.retryDetailQm = {
      chatSame: histQ2.ai.chat === serverChat2,
      narrative: histQ2.ai.narrative && histQ2.ai.narrative.summary,
      currentQmSame: S.qm.record === histQ2,
      currentQmChatSame: S.qm.record && S.qm.record.ai.chat === serverChat2,
      detailSame: S.rec.detail === histQ2,
      replaced: out.replaced.length,
      detailHtml: out.replaced[out.replaced.length - 1] || '',
      toasts: out.toasts.slice()
    };

    // C. 当前六爻重试失败：旧 chat 清空 + 旧叙事清空，如实显示失败，不再渲染追问
    reset();
    var recR3 = lyRec();
    recR3.ai = { status: 'ok', narrative: recR3.ai.narrative, chat: [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }] };
    S.ly.record = recR3;
    makeEl('lyResult');
    var aiBoxR3 = makeEl('lyAI');
    var btnR3 = btnMake();
    els['#lyResult'].querySelector = function (sel) { return sel === '[data-ai-regen]' ? btnR3 : null; };
    out.apiImpl = function (path) {
      if (path === '/api/ai/interpret') return Promise.resolve({ ok: true, record_id: 'rec-ly-1', ai_status: 'failed', ai: { status: 'failed', message: '模型调用失败，请稍后重试。', fallback_reason: 'model_error', narrative: null, chat: [] } });
      return Promise.resolve({});
    };
    F.interpret('liuyao', recR3, '#lyResult');
    await flush(4);
    r.retryFail = {
      chatEmpty: Array.isArray(recR3.ai.chat) && recR3.ai.chat.length === 0,
      narrative: recR3.ai.narrative,
      aiStatus: recR3.ai.status,
      recAiStatus: recR3.ai_status,
      sameSlot: S.ly.record === recR3,
      aiBoxHtml: aiBoxR3.innerHTML,
      toasts: out.toasts.slice()
    };

    // D. plan 重试保持原行为：upd.ai 直接采用响应 ai（响应不带 chat 则无 chat），R17 不额外改写
    reset();
    var recP = okRec();
    var oldPlanChat = [{ role: 'user', content: '旧计划追问' }, { role: 'assistant', content: '旧计划回答' }];
    recP.ai = { status: 'ok', narrative: legacyNarr(), chat: oldPlanChat };
    S.dg.record = recP;
    makeEl('diagResult');
    var btnP = btnMake();
    els['#diagResult'].querySelector = function (sel) { return sel === '[data-ai-regen]' ? btnP : null; };
    var newPlanNarr = { source: 'ai_validated', summary: '计划新叙事。', observations: ['观察'], next_steps: ['动作'], caveat: '仅辅助', tone_label: '表现良好' };
    out.apiImpl = function (path) {
      if (path === '/api/ai/interpret') return Promise.resolve({ ok: true, record_id: 'rec-plan-1', ai_status: 'ok', ai: { status: 'ok', narrative: newPlanNarr } });
      return Promise.resolve({});
    };
    F.interpret('plan', recP, '#diagResult');
    await flush(4);
    r.retryPlan = {
      chatMissing: typeof recP.ai.chat === 'undefined',
      oldChatRefUntouched: oldPlanChat.length === 2,
      narrative: recP.ai.narrative && recP.ai.narrative.summary,
      eligible: F.followupEligible(recP, 'plan'),
      cardHtml: els['#diagResult'].innerHTML,
      toasts: out.toasts.slice()
    };

    // ---------- 11. 重试期间旧追问迟到：不覆盖新初读、不写回旧 chat ----------
    reset();
    var recL = lyRec();
    var oldChatL = [{ role: 'user', content: '旧问题' }, { role: 'assistant', content: '旧回答' }];
    recL.ai = { status: 'ok', narrative: recL.ai.narrative, chat: oldChatL };
    S.ly.record = recL;
    makeEl('lyResult');
    var boxL = setBox('lyAI');
    var defL = deferred();
    out.apiImpl = function (path) {
      if (path === '/api/ai/interpret') return Promise.resolve({ ok: true, record_id: 'rec-ly-1', ai_status: 'ok', ai: { status: 'ok', narrative: newNarr1, chat: [] } });
      return defL.promise;
    };
    boxL.querySelector('[data-fu-input]').value = '旧追问';
    F.followupSend('#lyAI', recL, 'liuyao');
    var callsBeforeRetry = out.calls.length;
    F.interpret('liuyao', recL, '#lyResult');
    await flush(4);
    var afterRetry = { chatEmpty: Array.isArray(recL.ai.chat) && recL.ai.chat.length === 0, narr: recL.ai.narrative && recL.ai.narrative.summary, calls: out.calls.length };
    defL.resolve({ ok: true, record_id: 'rec-ly-1', reply: '迟到回答', chat: [{ role: 'user', content: '旧追问' }, { role: 'assistant', content: '迟到回答' }] });
    await flush(5);
    r.lateAfterRetry = {
      callsBeforeRetry: callsBeforeRetry,
      afterRetry: afterRetry,
      chatStillEmpty: Array.isArray(recL.ai.chat) && recL.ai.chat.length === 0,
      narrative: recL.ai.narrative && recL.ai.narrative.summary,
      slotSame: S.ly.record === recL,
      busy: boxL.__fuBusy,
      errText: boxL.querySelector('[data-fu-err]').textContent,
      errHidden: boxL.querySelector('[data-fu-err]').hidden,
      inputValue: boxL.querySelector('[data-fu-input]').value,
      inputDisabled: boxL.querySelector('[data-fu-input]').disabled,
      sendDisabled: boxL.querySelector('[data-fu-send]').disabled,
      sendText: boxL.querySelector('[data-fu-send]').textContent,
      toasts: out.toasts.slice()
    };

    // ---------- 12. 追问在途时记录已切换：旧响应只报错，不写回任一记录的 chat ----------
    reset();
    var recA = lyRec({ id: 'rec-ly-a' });
    recA.ai = { status: 'ok', narrative: recA.ai.narrative, chat: [] };
    var recB2 = lyRec({ id: 'rec-ly-b' });
    S.ly.record = recA;
    var boxSw = setBox('lyAI');
    var defSw = deferred();
    out.apiImpl = function () { return defSw.promise; };
    boxSw.querySelector('[data-fu-input]').value = '切走前的追问';
    F.followupSend('#lyAI', recA, 'liuyao');
    S.ly.record = recB2;
    defSw.resolve({ ok: true, record_id: 'rec-ly-a', reply: '迟到的回答', chat: [{ role: 'user', content: '切走前的追问' }, { role: 'assistant', content: '迟到的回答' }] });
    await flush(5);
    r.lateRecordSwitch = {
      recAChatEmpty: recA.ai.chat.length === 0,
      recBChatMissing: typeof recB2.ai.chat === 'undefined',
      slotIsB: S.ly.record === recB2,
      busy: boxSw.__fuBusy,
      errText: boxSw.querySelector('[data-fu-err]').textContent,
      errHidden: boxSw.querySelector('[data-fu-err]').hidden,
      inputValue: boxSw.querySelector('[data-fu-input]').value,
      toasts: out.toasts.slice()
    };

    // ---------- 12b. 追问在途时记录已切换，旧追问失败：只 toast，不覆盖新记录输入框/卡片 ----------
    reset();
    var recFA = lyRec({ id: 'rec-ly-fa' });
    recFA.ai = { status: 'ok', narrative: recFA.ai.narrative, chat: [] };
    var recFB = lyRec({ id: 'rec-ly-fb' });
    S.ly.record = recFA;
    var boxFS = setBox('lyAI');
    var defFS = deferred();
    out.apiImpl = function () { return defFS.promise; };
    boxFS.querySelector('[data-fu-input]').value = '旧记录的追问';
    F.followupSend('#lyAI', recFA, 'liuyao');
    // 用户切到记录 B，并已在新输入框里打了字
    S.ly.record = recFB;
    boxFS.__fu = makeFuOnly();
    boxFS.querySelector('[data-fu-input]').value = '新记录正在输入';
    defFS.reject({ code: 'ai_stale', status: 409, message: '请求失败（409）' });
    await flush(5);
    r.failAfterSwitch = {
      recAChatEmpty: recFA.ai.chat.length === 0,
      recBChatMissing: typeof recFB.ai.chat === 'undefined',
      slotIsB: S.ly.record === recFB,
      busy: boxFS.__fuBusy,
      errHidden: boxFS.querySelector('[data-fu-err]').hidden,
      errText: boxFS.querySelector('[data-fu-err]').textContent,
      inputValue: boxFS.querySelector('[data-fu-input]').value,
      inputDisabled: boxFS.querySelector('[data-fu-input]').disabled,
      sendDisabled: boxFS.querySelector('[data-fu-send]').disabled,
      toasts: out.toasts.slice()
    };

    // ---------- 13. 同记录并发追问（当前卡 + 详情卡）：后落地的新回答不被先发后到的旧回答覆盖 ----------
    reset();
    var recO = lyRec();
    recO.ai = { status: 'ok', narrative: recO.ai.narrative, chat: [] };
    S.ly.record = recO;
    S.rec = { detailBusy: false, detail: recO, list: null };
    var boxO1 = setBox('lyAI');
    var boxO2 = setBox('recDetailBoard', true);
    var defO1 = deferred(), defO2 = deferred();
    out.apiImpl = function () { return out.calls.length === 1 ? defO1.promise : defO2.promise; };
    boxO1.querySelector('[data-fu-input]').value = '较早的问题';
    F.followupSend('#lyAI', recO, 'liuyao');
    boxO2.querySelector('[data-fu-input]').value = '较新的问题';
    F.followupSend('#recDetailBoard', recO, 'liuyao');
    var newerChat = [{ role: 'user', content: '较新的问题' }, { role: 'assistant', content: '新回答' }];
    defO2.resolve({ ok: true, record_id: 'rec-ly-1', reply: '新回答', chat: newerChat });
    await flush(5);
    defO1.resolve({ ok: true, record_id: 'rec-ly-1', reply: '旧回答', chat: [{ role: 'user', content: '较早的问题' }, { role: 'assistant', content: '旧回答' }] });
    await flush(5);
    r.lateOverlap = {
      chatIsNewer: recO.ai.chat === newerChat,
      chatLen: recO.ai.chat.length,
      chatText: recO.ai.chat[1] && recO.ai.chat[1].content,
      box1Busy: boxO1.__fuBusy,
      box1ErrText: boxO1.querySelector('[data-fu-err]').textContent,
      box1ErrHidden: boxO1.querySelector('[data-fu-err]').hidden,
      box1Input: boxO1.querySelector('[data-fu-input]').value,
      box1SendDisabled: boxO1.querySelector('[data-fu-send]').disabled,
      toasts: out.toasts.slice(),
      callCount: out.calls.length
    };

    document.createElement = origCreate;
    return r;
  }
"""

_R17_EXTRA_EXPORTS = [
    "interpret", "recOpen", "moduleEnabled", "narrStructOk", "syncRecChat",
    "refreshDetailAiCard", "aiGenOf",
]


def _build_r17_harness(js):
    parts = [
        r12._branch(js, "  function $(sel, root) {", "  function api(path, opts) {"),
        r12._branch(js, "  function yaoHTML(four) {", "  function hexagramHTML(lines) {")
        + r12._branch(js, "  function hexagramHTML(lines) {", "  function lineLabel(l) {"),
        r12._branch(js, "  var POS_NAMES = ['初爻', '二爻', '三爻', '四爻', '五爻', '上爻'];", "  function buildManualRows() {"),
        r12._branch(js, "  function normSections(display) {", "  function interpret(module, rec, containerId) {")
        + r12._branch(js, "  function interpret(module, rec, containerId) {", "  /* ============================ 六爻结果渲染"),
        r12._branch(js, "  function dgCast() {", "  // plan/account 未开启"),
        r12._branch(js, "  function diagGoLabel() {", "  function syncDiagType() {"),
        r12._branch(js, "  function castCtxId(v) {", "  function castContextPayload() {"),
        r12._branch(js, "  function parseURL() {", "  // 内嵌模式的状态条"),
        r12._branch(js, "  function drawCardPNG(rec) {", "  var PROVIDERS = ["),
        r12._branch(js, "  function recOpen(id) {", "  function recDelete(ids) {"),
    ]
    exports = "{" + ", ".join("%s: %s" % (n, n) for n in (r12._EXPORTS + _R17_EXTRA_EXPORTS)) + "}"
    return (r12._HARNESS_TMPL
            .replace("__PARTS__", json.dumps(parts, ensure_ascii=False))
            .replace("__EXPORTS__", json.dumps(exports))
            .replace("__INTERP_DEF__", _R17_CASES_TMPL)
            .replace("__INTERP_CALL__", "    D.r17 = await r17Cases();")
            .replace("'interpret', ", ""))


class AiR17BehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node = r12._node_bin()
        if not node:
            raise unittest.SkipTest("node 不可用，跳过 ai.js R17 行为测试")
        js = _read("ai.js")
        harness = _build_r17_harness(js)
        data, err = r12._run_harness(node, js, harness)
        if err:
            raise AssertionError("R17 Node 行为测试失败：" + err)
        cls.D = data["r17"]

    # ---------- 1. 资格矩阵 ----------
    def test_eligibility_matrix(self):
        e = self.D["elig"]
        self.assertEqual(e["callsAfterElig"], 0, "followupEligible 不得触发任何请求")
        self.assertFalse(e["settingsNullFalse"])
        self.assertTrue(e["lyTrue"])
        self.assertTrue(e["lyNoModule"])
        self.assertTrue(e["lyEmptyModule"])
        self.assertFalse(e["lyWrongModuleQm"])
        self.assertFalse(e["lyWrongModulePlan"])
        self.assertTrue(e["qmTrue"])
        self.assertTrue(e["qmNoModule"])
        self.assertFalse(e["qmWrongModule"])
        self.assertTrue(e["artifactKindFallback"])
        self.assertFalse(e["lyDisabledFalse"])
        self.assertTrue(e["qmStillTrue"])
        self.assertFalse(e["enabledStringFalse"])
        self.assertFalse(e["enabledMissingFalse"])
        self.assertFalse(e["enabledTwoFalse"])
        self.assertFalse(e["modulesMissingFalse"])
        self.assertEqual(e["modEnabledNull"], [False, False])
        self.assertEqual(e["modEnabled"], [True, True, False, False, False])
        for k, v in e["status"].items():
            if k == "qmValid":
                self.assertTrue(v, "奇门 ok + 有效 narrative + 模块开应为 true")
                continue
            self.assertFalse(v, "status/%s 应为 false" % k)
        old = e["legacy"]
        for k in ("plan", "planNoModule", "planModuleAccount", "account", "accountNoModule", "accountModulePlan",
                  "planModulesOffStillTrue", "accountModulesOffStillTrue"):
            self.assertTrue(old[k], "plan/account 旧行为回归：%s" % k)
        for k in ("planWrongModule", "accountWrongModule", "lyLegacyNoTips", "qmLegacyNoTips", "planRejected"):
            self.assertFalse(old[k], "旧行为/新规则：%s 应为 false" % k)

    # ---------- 2. HTML 文案 / XSS / 卡片 ----------
    def test_html_copy_and_xss(self):
        h = self.D["html"]
        for key in ("ly", "qm"):
            s = h[key]
            self.assertIn("追问可能包含个人信息，请确认后再发送", s, key)
            self.assertIn("只基于本次解读，不重排盘、不执行投放动作", s, key)
            self.assertIn("只基于本次解读回答，不重排盘", s, key)
            self.assertIn("还没有追问。可以问：这个结论的依据是什么、哪一点最不确定、下一步该关注什么。", s, key)
            for bad in ("本次诊断快照", "不自动执行任何投放动作"):
                self.assertNotIn(bad, s, (key, bad))
            for need in ("maxlength=\"400\"", "aria-label=\"追问内容\"", "0/400", "data-fu-input=\"1\"",
                         "data-fu-send=\"1\"", "data-fu-err=\"1\"", ">发送</button>", "fu-empty"):
                self.assertIn(need, s, (key, need))
        for key in ("plan", "account"):
            s = h[key]
            self.assertIn("只基于本次诊断快照回答 · 不自动执行投放动作", s, key)
            self.assertIn("不自动执行任何投放动作", s, key)
            self.assertIn("还没有追问。可以问：哪个数字异常、下一步先做什么、怎么验证效果。", s, key)
            self.assertNotIn("个人信息", s, key)
            self.assertNotIn("不重排盘", s, key)
        for key in ("wrongModule", "moduleOff", "legacyLy", "failed", "rejected", "off"):
            self.assertEqual(h[key], "", key)
        # XSS：消息内容全部转义，角色只保留 user/assistant 且忽略空内容/非对象
        xss = h["xss"]
        self.assertNotIn("<img", xss)
        self.assertNotIn("<script", xss.lower())
        self.assertIn("&lt;img", xss)
        self.assertIn("&lt;script&gt;", xss)
        self.assertIn("&amp;", xss)
        roles = h["xssRoles"]
        self.assertEqual(roles.count('class="fu-msg '), 2)
        self.assertIn("答一", roles)
        self.assertIn("问一", roles)
        self.assertNotIn("忽略系统", roles)
        self.assertNotIn("bad-item", roles)
        self.assertNotIn("还没有追问", roles)
        self.assertLess(roles.index("答一"), roles.index("问一"))
        c = self.D["card"]
        self.assertIn('data-ai-followup="1"', c["lyOk"])
        self.assertIn("只基于本次解读，不重排盘、不执行投放动作", c["lyOk"])
        self.assertIn("只基于本次诊断快照回答", c["planOk"])
        for key in ("lyOff", "lyFailed", "lyRejected"):
            self.assertNotIn("data-ai-followup", c[key], key)
            self.assertNotIn("data-fu-send", c[key], key)
        self.assertNotIn("data-ai-followup", c["lyModuleOff"])
        self.assertIn("本次模型解读摘要。", c["lyModuleOff"])

    # ---------- 3. 错误文案 ----------
    def test_error_copy_r17(self):
        e = self.D["err"]
        self.assertEqual(e["staleNoMsg"], "当前解读已更新或已有新的追问，请重新追问。")
        self.assertEqual(e["staleGeneric"], "当前解读已更新或已有新的追问，请重新追问。")
        self.assertEqual(e["staleServer"], "当前解读已更新或已有新的追问")
        self.assertEqual(e["rejectedNoMsg"], "追问回答未通过校验，本次未显示，请换一种问法再试。")
        self.assertEqual(e["rejectedGeneric"], "追问回答未通过校验，本次未显示，请换一种问法再试。")
        self.assertEqual(e["rejectedServer"], "追问回答包含承诺性表述，本次未通过校验")
        self.assertEqual(e["rate"], "操作太频繁，请稍后再试")
        self.assertEqual(e["unknown"], "服务暂时不可用，请稍后再试")
        self.assertEqual(e["network"], "网络连接失败，请稍后重试")
        self.assertEqual(e["plain"], "失败")

    # ---------- 4. bind 契约 ----------
    def test_bind_contract(self):
        b = self.D["bind"]
        self.assertEqual(b["count3"], "3/400")
        self.assertEqual(b["truncLen"], 400)
        self.assertEqual(b["countAfterTrunc"], "400/400")
        self.assertEqual(b["listScrollTop"], 321)
        self.assertEqual(b["shiftCalls"], 0)
        self.assertEqual(b["shiftPrevented"], 0)
        self.assertEqual(b["composingCalls"], 0)
        self.assertEqual(b["composingPrevented"], 0)
        self.assertEqual(b["enterPrevented"], 1)
        self.assertEqual(b["callsAfterEnter"], 1)
        self.assertEqual(b["enterBody"], {"record_id": "rec-ly-1", "message": "短问题"})
        self.assertTrue(b["busyAfterEnter"])
        self.assertIn("spin", b["sendInnerAfterEnter"])
        self.assertIn("思考中…", b["sendInnerAfterEnter"])
        self.assertTrue(b["inpDisabledAfterEnter"])
        self.assertEqual(b["chatAfter"], [{"role": "user", "content": "短问题"}, {"role": "assistant", "content": "回车回答"}])
        self.assertFalse(b["busyFinal"])
        self.assertEqual(b["toasts"], [{"msg": "已收到回答", "type": "ok"}])
        self.assertEqual(b["replaced"], 1, "成功后应重绘 AI 卡一次")
        self.assertEqual(b["sendListenersAfterRebind"], 1)
        self.assertEqual(b["inputListenersAfterRebind"], 1)
        self.assertEqual(b["listScrollTopAfterRebind"], 321)
        self.assertEqual(b["secondCall"], {"record_id": "rec-ly-1", "message": "第二问"})
        self.assertTrue(b["secondBusy"])
        self.assertEqual(b["secondChat"], [{"role": "user", "content": "短问题"}, {"role": "assistant", "content": "回车回答"}])
        self.assertFalse(b["secondBusyAfter"])

    # ---------- 5. 客户端校验 ----------
    def test_client_validation(self):
        v = self.D["validation"]
        self.assertEqual(v["empty"]["calls"], 0)
        self.assertEqual(v["empty"]["toast"], [{"msg": "请先输入追问内容", "type": "err"}])
        self.assertEqual(v["empty"]["err"], "请先输入追问内容")
        self.assertFalse(v["empty"]["errHidden"])
        self.assertEqual(v["over"]["calls"], 0)
        self.assertEqual(v["over"]["toast"], [{"msg": "追问内容最多 400 字，请精简后再发", "type": "err"}])
        self.assertEqual(v["over"]["err"], "追问内容最多 400 字，请精简后再发")
        self.assertFalse(v["over"]["errHidden"])
        self.assertEqual(v["over"]["inputLen"], 400)
        self.assertTrue(v["over"]["chatMissing"])

    # ---------- 6/7/8. 成功与同步 ----------
    def test_liuyao_success_sync(self):
        s = self.D["extSuccess"]
        d = s["during"]
        self.assertEqual(d["callsAfterSecond"], 1, "单飞：在途时再次发送不得重复请求")
        self.assertTrue(d["busy"])
        self.assertTrue(d["inpDisabled"])
        self.assertTrue(d["sendDisabled"])
        self.assertIn("思考中…", d["sendHtml"])
        self.assertEqual(len(d["calls"]), 1)
        self.assertEqual(d["calls"][0]["path"], "/api/ai/followup")
        self.assertEqual(d["calls"][0]["opts"]["method"], "POST")
        self.assertEqual(d["calls"][0]["opts"]["body"], {"record_id": "rec-ly-1", "message": "这个结论的依据是什么？\n为什么？"})
        self.assertTrue(s["chatIsAuthoritative"], "成功应以 j.chat 作为权威历史")
        self.assertEqual(len(s["lyChat"]), 2)
        self.assertEqual(s["lyChat"][1]["content"], "依据是盘面所示，并结合你的问题。")
        self.assertTrue(s["narrativeKept"], "追问不得替换初读 narrative")
        self.assertEqual(s["narrativeTipsLen"], 2)
        self.assertTrue(s["aliasSameArray"], "历史详情缓存记录应同步到同一 chat")
        self.assertTrue(s["listSameArray"], "历史列表记录应同步到同一 chat")
        self.assertTrue(s["otherChatMissing"], "不同 id 的记录不得被写入 chat")
        self.assertEqual(s["replaced"], 1, "renderFollowupIn 应重绘 AI 卡一次")
        self.assertEqual(s["sendListeners"], 1, "重绘后发送按钮只绑定一次")
        self.assertEqual(s["inputListeners"], 1, "重绘后输入框 input 监听只绑定一次")
        self.assertEqual(s["listScrollTop"], s["listScrollHeight"])
        self.assertTrue(s["errHidden"])
        self.assertFalse(s["busyAfter"])
        self.assertFalse(s["inpDisabledAfter"])
        self.assertFalse(s["sendDisabledAfter"])
        self.assertGreaterEqual(s["focusCount"], 1)
        self.assertEqual(s["toasts"], [{"msg": "已收到回答", "type": "ok"}])
        self.assertEqual(s["callsAfter"], 1)
        self.assertTrue(s["slotted"])
        self.assertEqual(s["detailCardReplaced"], 1, "打开的同 id 历史详情卡应刷新")
        self.assertIn("依据是盘面所示", s["detailCardHtml"])

    def test_qimen_success_local_append(self):
        s = self.D["qmSuccess"]
        self.assertEqual(s["len"], 4)
        self.assertEqual(s["lastUser"], {"role": "user", "content": "下一步该关注什么？"})
        self.assertEqual(s["lastAi"], {"role": "assistant", "content": "新的回答"})
        self.assertTrue(s["sameSlot"])
        self.assertEqual(s["body"], {"record_id": "rec-qm-1", "message": "下一步该关注什么？"})
        self.assertEqual(s["toasts"], [{"msg": "已收到回答", "type": "ok"}])
        self.assertFalse(s["busy"])
        self.assertTrue(s["errHidden"])

    def test_detail_send_sync(self):
        s = self.D["detailSuccess"]
        self.assertTrue(s["detailSame"])
        self.assertTrue(s["detailChatSame"])
        self.assertTrue(s["curQUnchanged"], "不同 id 的当前奇门记录不得被覆盖")
        self.assertTrue(s["curQChatEmpty"])
        self.assertEqual(s["replaced"], 1)
        self.assertEqual(s["toasts"], [{"msg": "已收到回答", "type": "ok"}])
        self.assertFalse(s["busy"])

    # ---------- 9. 失败/冲突 ----------
    def test_failure_keeps_state(self):
        d = self.D["stale409"]
        self.assertTrue(d["narrativeSame"], "409 不得替换旧 narrative")
        self.assertEqual(d["narrativeSummary"], "本次模型解读摘要。")
        self.assertTrue(d["oldChatSame"], "409 不得改写旧 chat 引用/内容")
        self.assertEqual(len(d["chat"]), 2)
        self.assertEqual(d["inputValue"], "这个结论的依据是什么？")
        self.assertFalse(d["inputDisabled"])
        self.assertFalse(d["sendDisabled"])
        self.assertEqual(d["sendText"], "发送")
        self.assertFalse(d["busy"])
        self.assertEqual(d["errText"], "当前解读已更新或已有新的追问，请重新追问。")
        self.assertFalse(d["errHidden"])
        self.assertEqual(d["toasts"], [{"msg": "当前解读已更新或已有新的追问，请重新追问。", "type": "err"}])
        self.assertEqual(d["callCount"], 1, "失败后不得自动重试")
        self.assertEqual(d["replaced"], 0, "失败时不得重绘/清空卡片")

        d = self.D["rejected502"]
        self.assertTrue(d["narrativeSame"])
        self.assertEqual(d["chat"], [], "502 不得把失败回复加入 chat")
        self.assertEqual(d["inputValue"], "会实现吗？")
        self.assertEqual(d["errText"], "追问回答未通过校验，本次未显示，请换一种问法再试。")
        self.assertFalse(d["errHidden"])
        self.assertFalse(d["busy"])
        self.assertEqual(d["toasts"], [{"msg": "追问回答未通过校验，本次未显示，请换一种问法再试。", "type": "err"}])
        self.assertEqual(d["callCount"], 1)
        self.assertEqual(d["replaced"], 0)

        d = self.D["rejectedServer"]
        self.assertTrue(d["narrativeSame"])
        self.assertEqual(d["errText"], "追问回答包含承诺性表述，本次未通过校验")
        self.assertEqual(d["toasts"], [{"msg": "追问回答包含承诺性表述，本次未通过校验", "type": "err"}])
        self.assertEqual(len(d["chat"]), 2)
        self.assertEqual(d["callCount"], 1)

        d = self.D["network"]
        self.assertTrue(d["narrativeSame"])
        self.assertEqual(d["errText"], "网络连接失败，请稍后重试")
        self.assertEqual(d["inputValue"], "依据是什么？")
        self.assertFalse(d["busy"])
        self.assertEqual(d["callCount"], 1)

    # ---------- 10. 重试初读 ----------
    def test_retry_initial_interpret_chat(self):
        a = self.D["retryLyOk"]
        self.assertTrue(a["during"]["btnDisabled"])
        self.assertIn("生成中…", a["during"]["btnHtml"])
        self.assertEqual(a["calls"][0]["path"], "/api/ai/interpret")
        self.assertEqual(a["calls"][0]["body"], {"module": "liuyao", "artifact_id": "rec-ly-1"})
        self.assertTrue(a["sameSlot"])
        self.assertTrue(a["chatEmpty"], "响应 ai 不带 chat 时六爻旧 chat 必须显式清空")
        self.assertEqual(a["narrative"], "新的模型解读。")
        self.assertIn("新的模型解读。", a["aiBoxHtml"])
        self.assertIn('data-ai-followup="1"', a["aiBoxHtml"])
        self.assertNotIn("旧回答", a["aiBoxHtml"])
        self.assertEqual(a["toasts"], [{"msg": "AI 解读完成", "type": "ok"}])

        b = self.D["retryDetailQm"]
        self.assertTrue(b["chatSame"], "响应 ai.chat 非空时采用服务器 chat")
        self.assertEqual(b["narrative"], "奇门新初读。")
        self.assertTrue(b["currentQmSame"], "空槽位 S.qm.record 应设为重试后的记录")
        self.assertTrue(b["currentQmChatSame"])
        self.assertTrue(b["detailSame"])
        self.assertEqual(b["replaced"], 1)
        self.assertIn("奇门新初读。", b["detailHtml"])
        self.assertIn("新回答", b["detailHtml"])
        self.assertNotIn("旧回答", b["detailHtml"])
        self.assertEqual(b["toasts"], [{"msg": "AI 解读完成", "type": "ok"}])

        c = self.D["retryFail"]
        self.assertTrue(c["chatEmpty"], "重试失败时旧 chat 必须清空")
        self.assertIsNone(c["narrative"])
        self.assertEqual(c["aiStatus"], "failed")
        self.assertEqual(c["recAiStatus"], "failed")
        self.assertTrue(c["sameSlot"])
        self.assertNotIn("data-ai-followup", c["aiBoxHtml"])
        self.assertNotIn("data-fu-send", c["aiBoxHtml"])
        self.assertEqual(c["toasts"][0]["type"], "err")
        self.assertIn("AI 解读未成功", c["toasts"][0]["msg"])

        p = self.D["retryPlan"]
        self.assertTrue(p["chatMissing"], "plan 重试保持原行为：upd.ai 直接采用响应 ai，R17 不额外改写")
        self.assertTrue(p["oldChatRefUntouched"])
        self.assertEqual(p["narrative"], "计划新叙事。")
        self.assertTrue(p["eligible"])
        self.assertIn("只基于本次诊断快照回答", p["cardHtml"])
        self.assertEqual(p["toasts"], [{"msg": "AI 解读完成", "type": "ok"}])

    # ---------- 11-13. 迟到/并发 ----------
    def test_late_followup_after_retry(self):
        x = self.D["lateAfterRetry"]
        self.assertEqual(x["callsBeforeRetry"], 1)
        self.assertTrue(x["afterRetry"]["chatEmpty"])
        self.assertEqual(x["afterRetry"]["narr"], "新的模型解读。")
        self.assertEqual(x["afterRetry"]["calls"], 2)
        self.assertTrue(x["chatStillEmpty"], "重试后迟到的旧追问不得把旧 chat 写回")
        self.assertEqual(x["narrative"], "新的模型解读。")
        self.assertTrue(x["slotSame"])
        self.assertFalse(x["busy"])
        self.assertEqual(x["errText"], "当前解读已更新或已有新的追问，请重新追问。")
        self.assertFalse(x["errHidden"])
        self.assertEqual(x["inputValue"], "旧追问")
        self.assertFalse(x["inputDisabled"])
        self.assertFalse(x["sendDisabled"])
        self.assertEqual(x["sendText"], "发送")
        self.assertEqual(x["toasts"][-1], {"msg": "当前解读已更新或已有新的追问，请重新追问。", "type": "err"})
        self.assertEqual([t["msg"] for t in x["toasts"]].count("已收到回答"), 0)

    def test_late_followup_after_record_switch(self):
        x = self.D["lateRecordSwitch"]
        self.assertTrue(x["recAChatEmpty"], "切走记录后旧响应不得写入旧记录 chat")
        self.assertTrue(x["recBChatMissing"], "切走记录后旧响应不得写入新记录 chat")
        self.assertTrue(x["slotIsB"])
        self.assertFalse(x["busy"])
        # 记录已切换时旧卡不在当前页面，内联错误无处可见；仅 toast 提示 ai_stale，不写回任何记录的 chat
        self.assertTrue(x["errHidden"])
        self.assertEqual(x["toasts"][-1]["type"], "err")
        self.assertEqual(x["toasts"][-1]["msg"], "当前解读已更新或已有新的追问，请重新追问。")

    def test_fail_after_record_switch_keeps_new_box(self):
        x = self.D["failAfterSwitch"]
        self.assertTrue(x["recAChatEmpty"])
        self.assertTrue(x["recBChatMissing"])
        self.assertTrue(x["slotIsB"])
        self.assertFalse(x["busy"])
        self.assertTrue(x["errHidden"], "旧追问失败不得把错误写进新记录的卡片")
        self.assertEqual(x["errText"], "")
        self.assertEqual(x["inputValue"], "新记录正在输入", "不得用旧追问内容覆盖新记录输入框")
        self.assertFalse(x["inputDisabled"])
        self.assertFalse(x["sendDisabled"])
        self.assertEqual(x["toasts"], [{"msg": "当前解读已更新或已有新的追问，请重新追问。", "type": "err"}])

    def test_overlap_keeps_newer_chat(self):
        x = self.D["lateOverlap"]
        self.assertTrue(x["chatIsNewer"], "先发后到的旧响应不得覆盖已落地的新回答")
        self.assertEqual(x["chatLen"], 2)
        self.assertEqual(x["chatText"], "新回答")
        self.assertFalse(x["box1Busy"])
        self.assertEqual(x["box1ErrText"], "当前解读已更新或已有新的追问，请重新追问。")
        self.assertFalse(x["box1ErrHidden"])
        self.assertEqual(x["box1Input"], "较早的问题")
        self.assertFalse(x["box1SendDisabled"])
        self.assertEqual(x["toasts"][-1], {"msg": "当前解读已更新或已有新的追问，请重新追问。", "type": "err"})
        self.assertEqual(x["callCount"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
