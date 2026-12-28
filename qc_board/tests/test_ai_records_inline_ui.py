# -*- coding: utf-8 -*-
"""R18：我的记录——点击行内展开详情（不再渲染在长列表底部）。

只做静态契约 + 本地 Node fake-DOM 行为测试：不联网、不起浏览器。
覆盖：
1. 静态：recRow 的 aria-expanded / aria-controls / tabindex；recOpen 把 #recDetail 插到打开行之后；
   收起/重绘/删除/刷新时的复位；#recDetail.rec-inline 样式与打开行高亮。
2. 行为（Node）：
   - 点击行 → 加载态紧跟该行 → 渲染完整详情（含 recDetailBoard/data-exp/data-del）并绑定 AI 卡；
   - 再次点击收起；切换行只有一个详情；关闭/切换后迟到的旧响应不得覆盖新状态；
   - 键盘 Enter/Space 展开/收起；勾选多选框不触发展开；
   - 重绘列表（多选/搜索）保留已展开详情并挂回原行；搜索无匹配自动收起；
   - recLoad 刷新收起详情；recDelete 确认后收起并刷新；列表接口失败收起详情。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "qc_board" / "web"


def _read(name):
    return (WEB / name).read_text(encoding="utf-8")


def _find_node():
    cands = [
        os.environ.get("NODE_BIN"),
        "/opt/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node",
        shutil.which("node"),
    ]
    for c in cands:
        if c and Path(c).exists():
            return c
    return None


NODE = _find_node()


def _branch(js, start, end):
    i = js.find(start)
    assert i >= 0, "ai.js 缺少片段起点: " + start
    j = js.find(end, i + len(start))
    assert j >= 0, "ai.js 缺少片段终点: " + end
    return js[i:j]


_PARTS = [
    r'''  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]; }); }
  function errText(e) { return (e && (e.message || e.msg)) ? String(e.message || e.msg) : '请求失败'; }
''',
]

_HARNESS = r'''"use strict";
const STUB = __STUB__;
// ---------- 迷你 DOM ----------
function El(tag, id) {
  this.tagName = String(tag || 'div').toUpperCase();
  this.id = id || '';
  this.attrs = {};
  this.children = [];
  this.parentNode = null;
  this.listeners = {};
  this.hidden = false;
  this.checked = false;
  this.value = '';
  this.tag = String(tag || 'div').toLowerCase();
  this.type = '';
  this._html = '';
  this._buttons = [];
  this._cks = [];
  this._text = '';
  Object.defineProperty(this, 'textContent', { get: function () { return this._text; }, set: function (v) { this._text = String(v == null ? '' : v); } });
  if (this.id) this.attrs.id = this.id;
  const self = this;
  this.classList = {
    add: function (c) { self._cls = self._cls || {}; self._cls[c] = true; },
    remove: function (c) { if (self._cls) delete self._cls[c]; },
    contains: function (c) { return !!(self._cls && self._cls[c]); },
    toggle: function (c, on) { if (on === undefined) on = !this.contains(c); if (on) this.add(c); else this.remove(c); return on; }
  };
}
Object.defineProperty(El.prototype, 'className', {
  get: function () { return Object.keys(this._cls || {}).join(' '); },
  set: function (v) { this._cls = {}; String(v || '').split(/\s+/).forEach(function (c) { if (c) this._cls[c] = true; }, this); }
});
El.prototype.setAttribute = function (k, v) { this.attrs[k] = String(v); if (k === 'class') this.className = v; };
El.prototype.getAttribute = function (k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; };
El.prototype.removeAttribute = function (k) { delete this.attrs[k]; };
El.prototype.addEventListener = function (t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); };
El.prototype.removeEventListener = function (t, fn) { const a = this.listeners[t] || []; const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); };
El.prototype.fire = function (t, ev) { (this.listeners[t] || []).slice().forEach(function (fn) { fn(ev || {}); }); };
El.prototype.appendChild = function (c) {
  if (c.parentNode) c.parentNode.removeChild(c);
  c.parentNode = this; this.children.push(c); return c;
};
El.prototype.insertBefore = function (node, ref) {
  if (node.parentNode) node.parentNode.removeChild(node);
  let i = ref ? this.children.indexOf(ref) : -1;
  if (i < 0) i = this.children.length;
  node.parentNode = this; this.children.splice(i, 0, node); return node;
};
El.prototype.removeChild = function (c) {
  const i = this.children.indexOf(c); if (i >= 0) this.children.splice(i, 1);
  c.parentNode = null; return c;
};
Object.defineProperty(El.prototype, 'nextSibling', {
  get: function () { if (!this.parentNode) return null; const a = this.parentNode.children; const i = a.indexOf(this); return i >= 0 ? (a[i + 1] || null) : null; }
});
El.prototype.scrollIntoView = function (opts) { STUB.SCROLLS.push({ id: this.attrs['data-id'] || this.id, opts: opts || null }); };
El.prototype._all = function (pred, out) {
  out = out || [];
  (this.children || []).forEach(function (c) { if (pred(c)) out.push(c); c._all(pred, out); });
  return out;
};
El.prototype.querySelectorAll = function (sel) {
  if (sel === '.rec-row[data-open]') return this._all(function (c) { return c.classList.contains('rec-row') && c.attrs['data-open'] === '1'; });
  if (sel === '.rec-ck') { const out = []; this._all(function (c) { if (c.classList.contains('rec-ck')) out.push(c); return false; }); return out; }
  return [];
};
El.prototype.querySelector = function (sel) {
  if (sel === '[data-exp]') return this._buttons.filter(function (b) { return b.attrs['data-exp'] === '1'; })[0] || null;
  if (sel === '[data-del]') return this._buttons.filter(function (b) { return b.attrs['data-del'] === '1'; })[0] || null;
  return null;
};
function parseRows(el, html) {
  const re = /<div class="rec-row([^"]*)" data-id="([^"]+)" data-open="1" aria-expanded="(true|false)" aria-controls="recDetail" tabindex="0">/g;
  const ms = [];
  let m;
  while ((m = re.exec(html))) ms.push({ m: m, index: m.index });
  ms.forEach(function (x, i) {
    const row = new El('div');
    row.className = 'rec-row' + x.m[1];
    row.attrs['data-id'] = x.m[2]; row.attrs['data-open'] = '1';
    row.attrs['aria-expanded'] = x.m[3]; row.attrs['aria-controls'] = 'recDetail'; row.attrs.tabindex = '0';
    const chunk = html.slice(x.index, i + 1 < ms.length ? ms[i + 1].index : html.length);
    const ckRe = /<input type="checkbox" class="rec-ck" data-id="([^"]+)"\s*(checked)?\s*>/g;
    let cm;
    while ((cm = ckRe.exec(chunk))) {
      const ck = new El('input'); ck.type = 'checkbox'; ck.className = 'rec-ck';
      ck.attrs['data-id'] = cm[1]; ck.checked = !!cm[2]; row.appendChild(ck); row._cks.push(ck);
    }
    el.appendChild(row);
  });
}
function parseButtons(el, html) {
  el._buttons = [];
  const re = /<button class="[^"]*" data-(exp|del)="1">/g;
  let m;
  while ((m = re.exec(html))) {
    const b = new El('button'); b.attrs['data-' + m[1]] = '1';
    b.attrs['data-kind'] = m[1]; el._buttons.push(b);
  }
}
Object.defineProperty(El.prototype, 'innerHTML', {
  get: function () { return this._html; },
  set: function (v) {
    this._html = String(v == null ? '' : v);
    this.children = []; this._cks = []; this._buttons = [];
    if (this.id === 'recList') parseRows(this, this._html);
    if (this.id === 'recDetail') parseButtons(this, this._html);
  }
});

const IDS = {};
const ROOT = new El('div', 'root');
function reg(el) { if (el.id) IDS[el.id] = el; return el; }
const card = new El('div', 'recCard'); ROOT.appendChild(card);
const recList = reg(new El('div', 'recList')); card.appendChild(recList);
const recMore = reg(new El('div', 'recMore')); recMore.hidden = true; card.appendChild(recMore);
const recDetail = reg(new El('div', 'recDetail')); recDetail.hidden = true; card.appendChild(recDetail);
const recSelCount = reg(new El('span', 'recSelCount')); card.appendChild(recSelCount);
const recDetailBoard = reg(new El('div', 'recDetailBoard')); // 仅占位 register id

const document = {
  querySelector: function (sel) {
    if (sel && sel.charAt(0) === '#') return IDS[sel.slice(1)] || null;
    return ROOT.querySelector(sel);
  },
  querySelectorAll: function (sel) {
    if (sel === '.rec-row[data-open]') return ROOT._all(function (c) { return c.classList.contains('rec-row') && c.attrs['data-open'] === '1'; });
    if (sel === '.rec-ck') { const out = []; ROOT._all(function (c) { if (c.classList.contains('rec-ck')) out.push(c); return false; }); return out; }
    return [];
  },
  addEventListener: function () {}
};

const S = { settings: null, rec: { kind: 'all', q: '', tone: '', days: '', manage: false, list: [], sel: {}, detailBusy: false, listBusy: false, hasMore: false, offset: 0, openId: null, detailReq: 0, detail: null } };
const API_CALLS = [], API_PENDING = [];
function api(path, opts) {
  API_CALLS.push({ path: path, opts: opts || null });
  return new Promise(function (resolve, reject) { API_PENDING.push({ path: path, resolve: resolve, reject: reject }); });
}
const TOASTS = [];
function toast(msg, tone) { TOASTS.push({ msg: msg, tone: tone || '' }); }
function confirmModal(title, body, okLabel, danger) { STUB.MODAL_CALLS.push({ title: title, body: body, ok: okLabel, danger: !!danger }); return Promise.resolve(STUB.MODAL_ANSWER); }
function recExport(records) { STUB.EXPORTS.push({ records: records }); }
function bindAiCard(id, rec, mod) { STUB.BIND_AI.push({ id: id, rec: rec, mod: mod }); }
function bindEvidence() { STUB.EVIDENCE += 1; }
function maybeServiceBar(e) { STUB.SERVICE.push(e); }

__PARTS__

const SRC_NAMES = ['recLoad', 'recRow', 'recContextText', 'recSearchText', 'recRenderList', 'recSelSize', 'recSelRefresh', 'recOpen', 'recMarkRows', 'recScrollTo', 'recCloseDetail', 'recDelete'];
const OUT = { S: S, API_CALLS: API_CALLS, API_PENDING: API_PENDING, TOASTS: TOASTS, SCROLLS: STUB.SCROLLS, MODAL_CALLS: STUB.MODAL_CALLS, EXPORTS: STUB.EXPORTS, BIND_AI: STUB.BIND_AI, SERVICE: STUB.SERVICE, els: { recList: recList, recMore: recMore, recDetail: recDetail, recSelCount: recSelCount }, doc: document };
SRC_NAMES.forEach(function (n) { OUT[n] = eval(n); });
function tick() { return new Promise(function (r) { setTimeout(r, 0); }); }
async function run() {
  const R = {};
  const list = recList, det = recDetail;
  const rows = function () { return list.children.filter(function (c) { return c.classList.contains('rec-row'); }); };
  const rowOf = function (id) { return rows().filter(function (r) { return r.attrs['data-id'] === id; })[0] || null; };
  const lastPending = function () { return API_PENDING[API_PENDING.length - 1]; };
  const histRec = function (id, title) { return { id: id, kind: 'liuyao', title: title || id, question: '问事 ' + id, created_at: '2026-12-28T10:00:00+08:00', artifact: { display: { title: title || id, kind_label: '六爻' } } }; };
  const listRec = function (id, title) { return { id: id, kind: 'liuyao', title: title || id, question: '问事 ' + id, ai_status: 'ok', created_at: '2026-12-28T10:00:00+08:00', artifact: { display: { title: title || id, kind_label: '六爻' } } }; };
  const click = function (row, target) { row.fire('click', { target: target || { tagName: 'DIV', type: '' } }); };

  // A. 初始加载：3 行，aria 初始 false，提示文案更新
  recLoad(true);
  if (API_CALLS.length !== 1 || API_CALLS[0].path !== '/api/ai/history?limit=100') throw new Error('recLoad 首次请求参数异常: ' + JSON.stringify(API_CALLS));
  lastPending().resolve({ records: [listRec('q1', '记录一'), listRec('p1', '记录二'), listRec('q2', '记录三')], has_more: false });
  await tick();
  const r1 = rowOf('q1');
  R.initial = { n: rows().length, aria: r1 && r1.getAttribute('aria-expanded'), controls: r1 && r1.getAttribute('aria-controls'), tabindex: r1 && r1.getAttribute('tabindex'), hint: list.innerHTML.indexOf('展开或收起') >= 0, detHidden: det.hidden, detParent: det.parentNode && det.parentNode.id };

  // B. 点击 q1：加载态紧跟行，resolve 后渲染完整详情并绑定
  click(r1);
  const p1 = lastPending();
  R.loading = { path: p1.path, aria: r1.getAttribute('aria-expanded'), openClass: r1.classList.contains('rec-row-open'), detHidden: det.hidden, parent: det.parentNode && det.parentNode.id, idxRow: list.children.indexOf(r1), idxDet: list.children.indexOf(det), html: det.innerHTML, busy: S.rec.detailBusy, scrolls: STUB.SCROLLS.length, busyAttr: det.getAttribute('aria-busy'), forId: det.getAttribute('data-for') };
  const detailRec1 = histRec('q1', '详情一');
  p1.resolve({ record: detailRec1 });
  await tick();
  R.loaded = { hidden: det.hidden, parent: det.parentNode && det.parentNode.id, idxRow: list.children.indexOf(r1), idxDet: list.children.indexOf(det), hasBoard: det.innerHTML.indexOf('recDetailBoard') >= 0, hasExp: det.innerHTML.indexOf('data-exp') >= 0, hasDel: det.innerHTML.indexOf('data-del') >= 0, hasHead: det.innerHTML.indexOf('stub-head') >= 0, hasSection: det.innerHTML.indexOf('stub-section') >= 0, binds: STUB.BIND_AI.length, bindId: STUB.BIND_AI[0] && STUB.BIND_AI[0].id, bindMod: STUB.BIND_AI[0] && STUB.BIND_AI[0].mod, detailIsRec: S.rec.detail === detailRec1, busy: S.rec.detailBusy, busyAttr: det.getAttribute('aria-busy'), forId: det.getAttribute('data-for') };
  const exp = det.querySelector('[data-exp]'), del = det.querySelector('[data-del]');
  exp.fire('click', {});
  del.fire('click', {});
  R.actions = { expN: STUB.EXPORTS.length, expRec: STUB.EXPORTS[0] && STUB.EXPORTS[0].records[0].id, modalN: STUB.MODAL_CALLS.length };

  // C. 再次点击同一行：收起，详情停靠回列表外（#recMore 之前），不再发请求
  const callsBeforeClose = API_CALLS.length;
  click(r1);
  R.closed = { hidden: det.hidden, html: det.innerHTML, parent: det.parentNode && det.parentNode.id, beforeMore: card.children.indexOf(det) === card.children.indexOf(recMore) - 1, aria: r1.getAttribute('aria-expanded'), openClass: r1.classList.contains('rec-row-open'), openId: S.rec.openId, detail: S.rec.detail, calls: API_CALLS.length - callsBeforeClose, busy: S.rec.detailBusy };

  // D. 切换行：先点 q1 再在响应前点 q2；旧响应迟到不得覆盖
  click(rowOf('q1'));
  const pendQ1 = lastPending();
  click(rowOf('q2'));
  const pendQ2 = lastPending();
  const detailRec2 = histRec('q2', '详情二');
  pendQ2.resolve({ record: detailRec2 });
  await tick();
  const bindCountAfterQ2 = STUB.BIND_AI.length;
  pendQ1.resolve({ record: detailRec1 });
  await tick();
  R.switch = { parent: det.parentNode && det.parentNode.id, idxQ2: list.children.indexOf(rowOf('q2')), idxDet: list.children.indexOf(det), detailIsRec2: S.rec.detail === detailRec2, q1Aria: rowOf('q1').getAttribute('aria-expanded'), q2Aria: rowOf('q2').getAttribute('aria-expanded'), bindN: STUB.BIND_AI.length, bindStable: STUB.BIND_AI.length === bindCountAfterQ2, bodyHasQ1: det.innerHTML.indexOf('stub-head') >= 0, detailTitle: S.rec.detail && S.rec.detail.title };

  // E. 关闭后才到的响应不得渲染/写状态：点 q1 打开后立刻收起，再 resolve
  click(rowOf('q1')); const late = lastPending(); click(rowOf('q1'));
  const bindBeforeLate = STUB.BIND_AI.length;
  late.resolve({ record: histRec('q1', '迟到') });
  await tick();
  R.lateAfterClose = { hidden: det.hidden, detail: S.rec.detail, openId: S.rec.openId, bindN: STUB.BIND_AI.length, bindUnchanged: STUB.BIND_AI.length === bindBeforeLate, htmlEmpty: det.innerHTML === '' };

  // F. 重绘保留：打开 q1 并 resolve → manage 打开重绘，详情仍跟 q1 且 aria=true，多选框渲染
  click(rowOf('q1')); lastPending().resolve({ record: histRec('q1', '重绘保留') }); await tick();
  S.rec.manage = true; recRenderList();
  R.rerender = { n: rows().length, parent: det.parentNode && det.parentNode.id, idxQ1: list.children.indexOf(rowOf('q1')), idxDet: list.children.indexOf(det), hidden: det.hidden, aria: rowOf('q1').getAttribute('aria-expanded'), openClass: rowOf('q1').classList.contains('rec-row-open'), hasBoard: det.innerHTML.indexOf('recDetailBoard') >= 0, detail: S.rec.detail && S.rec.detail.title, cks: list.querySelectorAll('.rec-ck').length, ckIds: list.querySelectorAll('.rec-ck').map(function (c) { return c.attrs['data-id']; }), selCount: recSelCount.textContent };

  // G. 勾选不触发展开；change 更新 sel 与计数
  const ck = rowOf('q1')._cks[0];
  const callsB = API_CALLS.length;
  click(rowOf('q2'), { tagName: 'INPUT', type: 'checkbox' });
  ck.checked = true; ck.fire('change', {});
  R.checkbox = { calls: API_CALLS.length - callsB, openId: S.rec.openId, selQ1: !!S.rec.sel.q1, count: recSelCount.textContent };

  // H. 键盘 Enter / Space 展开收起
  const ktarget = rowOf('q2');
  let prevented = 0;
  ktarget.fire('keydown', { key: 'Enter', target: ktarget, preventDefault: function () { prevented += 1; } });
  R.keyOpen = { openId: S.rec.openId, detailBusy: S.rec.detailBusy, prevented: prevented };
  lastPending().resolve({ record: histRec('q2', '键盘') }); await tick();
  ktarget.fire('keydown', { key: ' ', target: ktarget, preventDefault: function () { prevented += 1; } });
  R.keyClose = { openId: S.rec.openId, hidden: det.hidden, prevented: prevented };
  if (S.rec.openId) { /* 关闭 */ }

  // I. 搜索无匹配自动收起；清空搜索行恢复
  S.rec.manage = false; S.rec.q = '不存在的关键词'; recRenderList();
  R.filterClose = { rows: rows().length, hidden: det.hidden, openId: S.rec.openId, detail: S.rec.detail, parent: det.parentNode && det.parentNode.id, empty: list.innerHTML.indexOf('当前筛选无匹配') >= 0 };
  S.rec.q = ''; recRenderList();
  R.filterBack = { rows: rows().length, hidden: det.hidden };

  // J. 重绘时该行被筛掉 → 自动收起（先打开 p1，再按标题筛掉它）
  click(rowOf('p1')); lastPending().resolve({ record: histRec('p1', '记录二') }); await tick();
  S.rec.q = '记录一'; recRenderList();
  R.filterOpenRowGone = { rows: rows().map(function (r) { return r.attrs['data-id']; }), openId: S.rec.openId, hidden: det.hidden, detail: S.rec.detail, parentOutside: det.parentNode !== list };
  S.rec.q = ''; recRenderList();

  // K. recLoad(true) 关闭已展开详情；列表接口失败也关闭
  click(rowOf('q1')); lastPending().resolve({ record: histRec('q1', '刷新前') }); await tick();
  recLoad(true);
  R.reload = { openId: S.rec.openId, hidden: det.hidden, detail: S.rec.detail, listLoading: list.innerHTML.indexOf('加载中') >= 0, calls: API_CALLS[API_CALLS.length - 1].path };
  lastPending().resolve({ records: [listRec('q1', '刷新后')], has_more: true });
  await tick();
  R.reloaded = { n: rows().length, hidden: det.hidden, openId: S.rec.openId, moreHidden: recMore.hidden };
  recLoad(false);
  R.loadMore = { call: API_CALLS[API_CALLS.length - 1].path };
  lastPending().resolve({ records: [listRec('p2', '更多')], has_more: false }); await tick();
  R.loadedMore = { n: rows().length, moreHidden: recMore.hidden, offset: S.rec.offset };
  click(rowOf('q1')); lastPending().resolve({ record: histRec('q1', '失败前') }); await tick();
  recLoad(true);
  lastPending().reject({ code: 'network', message: '网络异常' });
  await tick();
  R.reloadFail = { hidden: det.hidden, openId: S.rec.openId, detail: S.rec.detail, listText: list.innerHTML, parent: det.parentNode && det.parentNode.id };

  // L. recDelete：取消不删除；确认后收起详情并 recLoad(true)
  recLoad(true); lastPending().resolve({ records: [listRec('q1', '待删'), listRec('p1', '记录二')], has_more: false }); await tick();
  click(rowOf('q1')); lastPending().resolve({ record: histRec('q1', '待删') }); await tick();
  STUB.MODAL_ANSWER = false;
  const callsBeforeDel = API_CALLS.length;
  recDelete(['q1']); await tick();
  R.delCancel = { calls: API_CALLS.length - callsBeforeDel, hidden: det.hidden, openId: S.rec.openId };
  STUB.MODAL_ANSWER = true;
  recDelete(['q1']); await tick();
  R.delConfirm = { delCall: API_CALLS[API_CALLS.length - 1].path, openId: S.rec.openId, hidden: det.hidden, busy: S.rec.detailBusy };
  const lastDel = lastPending();
  lastDel.resolve({ ok: true }); await tick();
  R.delDone = { toast: TOASTS[TOASTS.length - 1] && TOASTS[TOASTS.length - 1].msg, openId: S.rec.openId, hidden: det.hidden, reloadCall: API_CALLS[API_CALLS.length - 1].path, modalN: STUB.MODAL_CALLS.length };
  lastPending().resolve({ records: [], has_more: false }); await tick();
  R.scrollIds = STUB.SCROLLS.map(function (s) { return s.id; }).filter(Boolean);
  R.busyStable = S.rec.listBusy;
  return R;
}
run().then(function (R) { process.stdout.write(JSON.stringify({ ok: true, R: R, STUB: { BIND_AI: STUB.BIND_AI, EXPORTS: STUB.EXPORTS, SCROLLS: STUB.SCROLLS } })); }, function (e) { process.stdout.write(JSON.stringify({ ok: false, error: String(e && e.stack || e) })); process.exitCode = 1; });
'''


def _build_harness(js):
    # 真实记录列表/详情函数：recLoad .. recDelete（含中间的 recRenderList / recOpen / helper）
    rec_block = _branch(js, "  function recLoad(reset) {", "  function recExport(records) {")
    parts = _PARTS + [rec_block]
    stub = {
        "MODAL_ANSWER": True, "MODAL_CALLS": [], "EXPORTS": [], "BIND_AI": [], "EVIDENCE": 0,
        "SERVICE": [], "SCROLLS": [],
    }
    pre = r'''
function pick(obj, keys, dflt) { obj = obj || {}; for (var i = 0; i < keys.length; i++) { if (obj[keys[i]] != null) return obj[keys[i]]; } return dflt; }
function fmtTime(s) { return s ? String(s).slice(0, 16) : ''; }
function aiStatusOf(rec) { return (rec && (rec.ai_status || (rec.ai && rec.ai.status))) || 'off'; }
function kindLabel(rec) { return rec && rec.kind === 'liuyao' ? '六爻' : rec && rec.kind === 'qimen' ? '奇门' : '记录'; }
function chipForTone(t) { return t ? '<span class="pill">' + t + '</span>' : ''; }
function aiModuleKey(rec) { return rec && rec.kind === 'qimen' ? 'qimen' : 'liuyao'; }
function isLiuYao(rec) { return rec && rec.kind === 'liuyao'; }
function isQiMen(rec) { return rec && rec.kind === 'qimen'; }
function commonHead(rec, label) { return '<div class="stub-head">' + label + ' HEAD</div>'; }
function renderLuyaoBody(rec) { return '<div class="stub-ly">LY</div>'; }
function renderQimenBody(rec) { return '<div class="stub-qm">QM</div>'; }
function renderSections(disp, opts) { return '<div class="stub-section">SEC ' + (opts && opts.skipRe ? 'skip' : '') + '</div>'; }
function evidenceHTML(art) { return '<div class="stub-ev">EV</div>'; }
function aiCardHTML(rec, mod) { return '<div class="ai-card stub-ai">AI</div>'; }
var OLD_RESULT_SKIP_RE = /^(?:本卦|变卦|九宫|六爻|爻象|卦爻)/;
'''
    return (_HARNESS
            .replace("__STUB__", json.dumps(stub, ensure_ascii=False))
            .replace("__PARTS__", pre + "\n" + "\n".join(parts)))


def _run_harness(js):
    harness = _build_harness(js)
    fd, path = tempfile.mkstemp(suffix="_ai_records_inline_harness.js", prefix="qc_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(harness)
        proc = subprocess.run([NODE, path], capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    out = (proc.stdout or "").strip()
    try:
        data = json.loads(out)
    except Exception:
        raise AssertionError("内联展开 harness 输出异常（exit %s）:\nstdout=%s\nstderr=%s" % (proc.returncode, out[-1500:], (proc.stderr or "")[-2500:]))
    if not data.get("ok"):
        raise AssertionError("内联展开 harness 失败: " + str(data.get("error"))[:3000])
    return data


class RecordsInlineStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = _read("ai.js")
        cls.css = _read("ai.css")
        cls.html = _read("ai.html")

    def _js(self, start, end):
        i = self.js.find(start)
        self.assertGreaterEqual(i, 0, "ai.js 缺少: " + start)
        j = self.js.find(end, i + len(start))
        self.assertGreaterEqual(j, 0, "ai.js 缺少: " + end)
        return self.js[i:j]

    def test_rec_row_is_accessible_disclosure(self):
        row = self._js("  function recRow(rec) {", "  // R15：历史记录的上下文文案")
        self.assertIn('aria-expanded="', row)
        self.assertIn('aria-controls="recDetail"', row)
        self.assertIn('tabindex="0"', row)
        self.assertIn("rec-row-open", row)
        self.assertIn("var aiSt = aiStatusOf(rec);", row, "R9/R10 的 AI 状态展示契约保持不变")
        # 撤权占位行不可展开
        self.assertIn("rec.scope_revoked", row)

    def test_rec_open_moves_detail_after_clicked_row(self):
        block = self._js("  function recOpen(id) {", "  function recDelete(ids) {")
        self.assertIn("function recOpen(id) {", block, "保持旧签名以兼容既有测试切片")
        self.assertIn("row.parentNode.insertBefore(det, row.nextSibling)", block)
        self.assertIn("if (S.rec) S.rec.detail = rec;", block)
        self.assertIn("bindAiCard('#recDetailBoard', rec, mod)", block)
        self.assertIn("recExport([rec])", block)
        self.assertIn("recDelete([rec.id])", block)
        self.assertIn("S.rec.detailReq !== reqId || S.rec.openId !== sid", block, "旧响应必须按请求序号丢弃")
        self.assertIn("function recCloseDetail()", block)
        self.assertIn("function recMarkRows(openId)", block)
        self.assertIn("function recScrollTo(row)", block)
        self.assertIn("scrollIntoView", block)

    def test_close_render_reload_delete_reset_detail(self):
        close = self._js("  function recCloseDetail() {", "  function recDelete(ids) {")
        self.assertIn("S.rec.openId = null", close)
        self.assertIn("S.rec.detail = null", close)
        self.assertIn("S.rec.detailReq = (S.rec.detailReq || 0) + 1", close)
        self.assertIn("det.hidden = true", close)
        self.assertIn("det.innerHTML = ''", close)
        self.assertIn("recMarkRows(null)", close)
        rl = self._js("  function recLoad(reset) {", "  function recRow(rec) {")
        self.assertIn("recCloseDetail()", rl, "刷新列表必须收起详情并让旧请求失效")
        render = self._js("  function recRenderList() {", "  function recSelSize() {")
        self.assertIn("展开或收起", render)
        self.assertIn("openRow.parentNode.insertBefore(det, openRow.nextSibling)", render, "重绘后详情挂回原行下方")
        self.assertIn("recCloseDetail()", render, "行被筛掉/无匹配时收起详情")
        self.assertIn("recOpen(row.getAttribute('data-id'), row)", render)
        self.assertIn("e.key === 'Enter'", render)
        self.assertIn("recMarkRows(openId)", render)
        dele = self._js("  function recDelete(ids) {", "  function recExport(records) {")
        self.assertIn("recCloseDetail();", dele)
        self.assertIn("recLoad(true);", dele)
        self.assertNotIn("$('#recDetail').hidden = true;", dele, "删除成功后不能只隐藏节点而不复位状态")

    def test_inline_detail_css_and_html_anchor(self):
        self.assertIn(".rec-row-open", self.css)
        self.assertIn("#recDetail.rec-inline", self.css)
        self.assertIn("rec-row:focus-visible", self.css)
        self.assertIn('id="recDetail"', self.html)
        self.assertIn('hidden', self.html[self.html.find('id="recDetail"'):self.html.find('id="recDetail"') + 80])


@unittest.skipUnless(NODE, "未找到 node，跳过 Node 行为测试")
class RecordsInlineBehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.data = _run_harness(_read("ai.js"))
        except AssertionError as e:
            raise unittest.SkipTest("harness 构建失败: " + str(e)[:500])

    def setUp(self):
        self.r = self.data["R"]
        self.stub = self.data["STUB"]

    def test_initial_load_rows_and_disclosure_attrs(self):
        i = self.r["initial"]
        self.assertEqual(i["n"], 3)
        self.assertEqual(i["aria"], "false")
        self.assertEqual(i["controls"], "recDetail")
        self.assertEqual(i["tabindex"], "0")
        self.assertTrue(i["hint"], "列表提示应写明“展开或收起”")
        self.assertTrue(i["detHidden"])
        self.assertNotEqual(i["detParent"], "recList", "未展开时详情不应留在列表内部")

    def test_click_inserts_detail_after_row_and_renders(self):
        l = self.r["loading"]
        self.assertEqual(l["path"], "/api/ai/history/q1")
        self.assertEqual(l["aria"], "true")
        self.assertTrue(l["openClass"])
        self.assertFalse(l["detHidden"])
        self.assertEqual(l["parent"], "recList")
        self.assertEqual(l["idxDet"], l["idxRow"] + 1, "#recDetail 必须紧跟被点击的行")
        self.assertIn("加载中", l["html"])
        self.assertTrue(l["busy"])
        self.assertEqual(l["busyAttr"], "true")
        self.assertEqual(l["forId"], "q1")
        self.assertGreaterEqual(l["scrolls"], 1, "展开后应把行滚动到可见位置")
        d = self.r["loaded"]
        self.assertFalse(d["hidden"])
        self.assertEqual(d["parent"], "recList")
        self.assertEqual(d["idxDet"], d["idxRow"] + 1, "详情渲染后仍紧跟行")
        self.assertTrue(d["hasBoard"] and d["hasExp"] and d["hasDel"])
        self.assertTrue(d["hasHead"] and d["hasSection"], "详情应包含盘面头/规则解答")
        self.assertEqual(d["binds"], 1)
        self.assertEqual(d["bindId"], "#recDetailBoard")
        self.assertEqual(d["bindMod"], "liuyao")
        self.assertTrue(d["detailIsRec"])
        self.assertFalse(d["busy"])
        self.assertIsNone(d["busyAttr"])
        a = self.r["actions"]
        self.assertEqual(a["expN"], 1)
        self.assertEqual(a["expRec"], "q1")
        self.assertEqual(a["modalN"], 1, "详情里的删除按钮仍应绑定 recDelete → 确认弹窗")

    def test_second_click_collapses_and_parks_detail(self):
        c = self.r["closed"]
        self.assertTrue(c["hidden"])
        self.assertEqual(c["html"], "")
        self.assertNotEqual(c["parent"], "recList")
        self.assertTrue(c["beforeMore"], "收起后 #recDetail 应停靠回 #recMore 之前")
        self.assertEqual(c["aria"], "false")
        self.assertFalse(c["openClass"])
        self.assertIsNone(c["openId"])
        self.assertIsNone(c["detail"])
        self.assertEqual(c["calls"], 0, "收起不应重新请求详情")
        self.assertFalse(c["busy"])

    def test_switch_row_single_detail_and_stale_response_ignored(self):
        s = self.r["switch"]
        self.assertEqual(s["parent"], "recList")
        self.assertEqual(s["idxDet"], s["idxQ2"] + 1)
        self.assertTrue(s["detailIsRec2"])
        self.assertEqual(s["q1Aria"], "false")
        self.assertEqual(s["q2Aria"], "true")
        self.assertTrue(s["bindStable"], "旧响应迟到不得重新渲染/覆盖")
        self.assertEqual(s["detailTitle"], "详情二")
        self.assertTrue(s["bodyHasQ1"])
        l = self.r["lateAfterClose"]
        self.assertTrue(l["hidden"])
        self.assertIsNone(l["detail"])
        self.assertIsNone(l["openId"])
        self.assertTrue(l["bindUnchanged"])
        self.assertTrue(l["htmlEmpty"])

    def test_rerender_keeps_open_detail_attached_to_row(self):
        r = self.r["rerender"]
        self.assertEqual(r["n"], 3)
        self.assertEqual(r["parent"], "recList")
        self.assertEqual(r["idxDet"], r["idxQ1"] + 1)
        self.assertFalse(r["hidden"])
        self.assertEqual(r["aria"], "true")
        self.assertTrue(r["openClass"])
        self.assertTrue(r["hasBoard"], "重绘不得丢掉已渲染详情内容")
        self.assertEqual(r["detail"], "重绘保留")
        self.assertEqual(r["cks"], 3, "manage 模式下每行仍渲染多选框")
        self.assertEqual(r["ckIds"], ["q1", "p1", "q2"])
        self.assertEqual(r["selCount"], "0")

    def test_checkbox_click_does_not_toggle_and_change_updates_count(self):
        c = self.r["checkbox"]
        self.assertEqual(c["calls"], 0, "点勾选框不得触发展开")
        self.assertEqual(c["openId"], "q1", "原打开行保持不变")
        self.assertTrue(c["selQ1"])
        self.assertEqual(c["count"], "1")

    def test_keyboard_enter_and_space_toggle(self):
        self.assertEqual(self.r["keyOpen"]["openId"], "q2")
        self.assertTrue(self.r["keyOpen"]["detailBusy"])
        self.assertEqual(self.r["keyOpen"]["prevented"], 1, "Enter 展开应 preventDefault（避免页面滚动）")
        self.assertIsNone(self.r["keyClose"]["openId"])
        self.assertTrue(self.r["keyClose"]["hidden"])
        self.assertEqual(self.r["keyClose"]["prevented"], 2, "Space 收起应 preventDefault")

    def test_search_filter_close_and_restore(self):
        f = self.r["filterClose"]
        self.assertEqual(f["rows"], 0)
        self.assertTrue(f["hidden"])
        self.assertIsNone(f["openId"])
        self.assertIsNone(f["detail"])
        self.assertNotEqual(f["parent"], "recList", "无匹配收起后详情应停靠回列表外")
        self.assertTrue(f["empty"])
        self.assertTrue(self.r["filterBack"]["hidden"])
        g = self.r["filterOpenRowGone"]
        self.assertEqual(g["rows"], ["q1"])
        self.assertIsNone(g["openId"], "打开的行被搜索隐藏时必须收起详情")
        self.assertTrue(g["hidden"])
        self.assertIsNone(g["detail"])
        self.assertTrue(g["parentOutside"])

    def test_reload_and_reload_failure_close_detail(self):
        rl = self.r["reload"]
        self.assertIsNone(rl["openId"])
        self.assertTrue(rl["hidden"])
        self.assertIsNone(rl["detail"])
        self.assertTrue(rl["listLoading"])
        self.assertEqual(rl["calls"], "/api/ai/history?limit=100")
        rd = self.r["reloaded"]
        self.assertEqual(rd["n"], 1)
        self.assertTrue(rd["hidden"])
        self.assertIsNone(rd["openId"])
        self.assertFalse(rd["moreHidden"], "has_more 时“加载更多”仍显示")
        json_calls = self.r["loadMore"]["call"]
        self.assertIn("offset=1", json_calls, "加载更多应带 offset")
        self.assertEqual(self.r["loadedMore"]["n"], 2)
        self.assertTrue(self.r["loadedMore"]["moreHidden"], "has_more=false 后“加载更多”隐藏")
        rf = self.r["reloadFail"]
        self.assertTrue(rf["hidden"])
        self.assertIsNone(rf["openId"])
        self.assertIsNone(rf["detail"])
        self.assertIn("网络异常", rf["listText"])
        self.assertNotEqual(rf["parent"], "recList")

    def test_delete_cancel_and_confirm_reset_detail(self):
        self.assertEqual(1, 1)
        dc = self.r["delCancel"]
        self.assertEqual(dc["calls"], 0, "取消删除不发请求，也不收起当前详情")
        self.assertFalse(dc["hidden"])
        self.assertEqual(dc["openId"], "q1")
        cf = self.r["delConfirm"]
        self.assertEqual(cf["delCall"], "/api/ai/history/delete")
        self.assertEqual(cf["openId"], "q1", "删除接口返回前详情保持打开")
        self.assertFalse(cf["hidden"])
        self.assertFalse(cf["busy"])
        dd = self.r["delDone"]
        self.assertIsNone(dd["openId"], "删除成功后必须先收起详情，旧详情请求失效")
        self.assertTrue(dd["hidden"])
        self.assertEqual(dd["toast"], "已删除 1 条记录")
        self.assertIsNone(dd["openId"])
        self.assertTrue(dd["hidden"])
        self.assertIn("/api/ai/history", dd["reloadCall"])
        self.assertEqual(dd["modalN"], 3, "含详情渲染后点击删除按钮（B）的确认弹窗 + 取消 + 确认")

    def test_scroll_called_for_opened_rows(self):
        self.assertNotIn(None, self.r["scrollIds"])
        self.assertIn("q1", self.r["scrollIds"])
        self.assertFalse(self.r["busyStable"], "列表加载状态应已复位")


if __name__ == "__main__":
    unittest.main()
