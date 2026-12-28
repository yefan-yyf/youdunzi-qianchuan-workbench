/* ==========================================================================
   油墩子助手 · AI 工作台 (ai.html / ai.css / ai.js)
   独立 /ai 页：六爻、奇门、计划/账户诊断、记录（导出 PNG / 多选删除）、AI 设置
   纯原生 JS，无外部依赖；不使用原生 alert/confirm。
   说明：后端 ai_http.py 等仍在并行开发，本文件按 /tmp/qc_ai_impl_contract.md
   第 5 节契约对接，并对字段结构做了防御性兼容（见各 norm_ / pick 函数）。
   ========================================================================== */
(function () {
  'use strict';

  /* ============================ 基础工具 ============================ */

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function el(tag, attrs, html) {
    var n = document.createElement(tag);
    if (attrs) for (var k in attrs) {
      if (k === 'class') n.className = attrs[k];
      else if (k === 'text') n.textContent = attrs[k];
      else if (k === 'html') n.innerHTML = attrs[k];
      else n.setAttribute(k, attrs[k]);
    }
    if (html !== undefined && attrs && !attrs.text) n.innerHTML = html;
    return n;
  }

  function debounce(fn, ms) {
    var t = null;
    return function () { var a = arguments; var c = this; clearTimeout(t); t = setTimeout(function () { fn.apply(c, a); }, ms); };
  }

  // 取对象字段（兼容中英文键名）
  function pick(obj, keys, dflt) {
    if (!obj || typeof obj !== 'object') return dflt;
    var list = Array.isArray(keys) ? keys : [keys];
    for (var i = 0; i < list.length; i++) {
      var v = obj[list[i]];
      if (v !== undefined && v !== null && v !== '') return v;
    }
    return dflt;
  }

  function fmtTime(iso) {
    if (!iso) return '';
    var d = new Date(iso);
    if (isNaN(d.getTime())) return String(iso);
    function p(n) { return (n < 10 ? '0' : '') + n; }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  function nowLocalInput() {
    var d = new Date();
    function p(n) { return (n < 10 ? '0' : '') + n; }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + 'T' + p(d.getHours()) + ':' + p(d.getMinutes());
  }

  // 后端统一错误码 → 安全文案
  var ERR_TEXT = {
    unconfigured: '尚未配置模型，也没有启用共享',
    closed: '该模块开关未开启',
    disabled: '该模块开关未开启',
    notice_required: '请先勾选并同意上方告知说明，再开启 AI 模块',
    quota: '今日 AI 调用额度已用完',
    data_unavailable: '诊断数据暂不可用（可能未采集到今日数据）',
    not_found: '记录不存在或无权访问',
    invalid: '参数有误，请检查输入',
    bad_request: '参数有误，请检查输入',
    timeout: '模型请求超时',
    rate_limited: '操作太频繁，请稍后再试',
    network: '网络连接失败，请稍后重试',
    unauthorized: '登录状态已失效，请重新登录'
  };

  function httpMsg(status) {
    if (status === 403) return '没有权限执行该操作';
    if (status === 404) return '请求的接口或记录不存在';
    if (status === 429) return '操作太频繁，请稍后再试';
    if (status >= 500) return '服务暂时不可用，请稍后再试';
    return '请求失败（' + status + '）';
  }

  // 任意形态的错误说明 → 安全中文字符串（绝不输出 [object Object]）
  function errMsgOf(v) {
    if (typeof v === 'string') return v.trim();
    if (typeof v === 'number') return String(v);
    if (v && typeof v === 'object') {
      var t = pick(v, ['message', 'detail', 'reason', 'text', 'msg'], '');
      return (typeof t === 'string') ? t.trim() : '';
    }
    return '';
  }

  function errText(err) {
    if (!err) return '未知错误';
    if (typeof err === 'string') return err;
    var m = errMsgOf(err.message);
    if (m) return m;
    if (err.code) {
      var k = String(err.code).toLowerCase();
      if (Object.prototype.hasOwnProperty.call(ERR_TEXT, k)) return ERR_TEXT[k];
    }
    if (typeof err.status === 'number' && err.status > 0) return httpMsg(err.status);
    return '未知错误';
  }

  /* ============================ API 封装 ============================ */

  function api(path, opts) {
    opts = opts || {};
    var init = { method: opts.method || 'GET', headers: {} };
    var m = init.method.toUpperCase();
    if (m !== 'GET' && m !== 'HEAD') init.headers['X-QC-CSRF'] = '1';
    if (opts.body !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    return fetch(path, init).then(function (res) {
      if (res.status === 401) { window.location.href = '/login'; throw { code: 'unauthorized', status: 401, message: ERR_TEXT.unauthorized }; }
      var ct = res.headers.get('content-type') || '';
      return res.text().then(function (txt) {
        var j = null;
        if (ct.indexOf('application/json') >= 0 || txt.charAt(0) === '{' || txt.charAt(0) === '[') {
          try { j = JSON.parse(txt); } catch (e) { j = null; }
        }
        if (!res.ok) {
          var err = (j && (j.error || j.err)) || {};
          if (typeof err === 'string') err = { message: err };
          throw {
            code: String(err.code || err.err || ('http' + res.status)),
            status: res.status,
            message: errMsgOf(err.message) || httpMsg(res.status)
          };
        }
        return j;
      });
    }).catch(function (e) {
      if (e && e.code && e.message) throw e;
      throw { code: 'network', status: 0, message: ERR_TEXT.network };
    });
  }

  /* ============================ Toast / Modal ============================ */

  var toastTimer = null;
  function toast(msg, type) {
    var t = $('#toast');
    t.textContent = (typeof msg === 'string') ? msg : (errMsgOf(msg) || (msg == null ? '' : String(msg)));
    t.className = 'toast' + (type === 'err' ? ' err' : type === 'ok' ? ' ok' : '');
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.hidden = true; }, 2800);
  }

  function openModal(opts) {
    $('#modalTitle').textContent = opts.title || '确认';
    $('#modalBody').innerHTML = opts.body || '';
    var act = $('#modalActions');
    act.innerHTML = '';
    (opts.actions || []).forEach(function (a) {
      var b = el('button', { class: 'btn ' + (a.cls || 'ghost'), type: 'button' }, esc(a.label));
      b.addEventListener('click', function () {
        if (a.onClick) a.onClick();
        else closeModal();
      });
      act.appendChild(b);
    });
    $('#modalMask').hidden = false;
    var focused = act.querySelector('.btn:last-child');
    if (focused) setTimeout(function () { focused.focus(); }, 30);
  }

  function closeModal() { $('#modalMask').hidden = true; }

  // 自定义确认（代替原生 confirm）；返回 Promise<boolean>
  function confirmModal(title, body, okLabel, danger) {
    return new Promise(function (resolve) {
      var done = false;
      var fin = function (v) { if (done) return; done = true; closeModal(); resolve(v); };
      openModal({
        title: title,
        body: body,
        actions: [
          { label: '取消', cls: 'ghost', onClick: function () { fin(false); } },
          { label: okLabel || '确定', cls: danger ? 'danger' : 'lime', onClick: function () { fin(true); } }
        ]
      });
    });
  }

  /* ============================ 全局状态 ============================ */

  var S = {
    settings: null,
    tab: 'liuyao',
    castView: false,
    ctx: null,
    room: null,
    ly: {
      method: 'auto', lines: [], manual: [], busy: false, record: null, anim: null, cnt: 0,
      flow: 0, animSeq: 0, animating: false, animAbort: null, timers: []
    },
    qm: { busy: false },
    dg: { type: 'plan', busy: false },
    rec: { kind: 'all', q: '', tone: '', days: '', manage: false, list: [], sel: {}, detailBusy: false, listBusy: false, hasMore: false, offset: 0 }
  };

  /* ============================ 页签 & URL ============================ */

  // R9：起卦上下文 → POST 体里的 context 字段。旧入口（无 S.ctx）时返回 null，
  // 请求体保持旧样，不附加 context。
  // id 保留 trim 后的字符串、绝不 Number：19 位 ad_id / adv 超过 JS 安全整数（2^53-1），
  // 转 Number 会丢精度导致记录挂错；后端契约接受纯数字字符串并规范为整数 subject。
  function castCtxId(v) {
    return String(v == null ? '' : v).trim();
  }
  function castContextPayload() {
    if (!S.ctx || !S.ctx.module) return null;
    if (S.ctx.module === 'plan') {
      return { module: 'plan', adv: castCtxId(S.ctx.adv), ad_id: castCtxId(S.ctx.ad_id) };
    }
    if (S.ctx.module === 'account') {
      return { module: 'account', adv: castCtxId(S.ctx.adv) };
    }
    return null;
  }
  function castPostBody(base) {
    var c = castContextPayload();
    if (c) base.context = c;
    return base;
  }

  function castTabName() { return S.tab === 'qimen' ? 'qimen' : 'liuyao'; }
  function syncCastSwitch() {
    var on = castTabName();
    $$('#castSwitch .seg-btn').forEach(function (b) {
      var act = b.getAttribute('data-cast') === on;
      b.classList.toggle('on', act);
      b.setAttribute('aria-selected', act ? 'true' : 'false');
    });
  }
  function switchTab(name) {
    S.tab = name;
    document.body.setAttribute('data-tab', name);
    $$('.tab[data-tab]').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-tab') === name); });
    ['liuyao', 'qimen', 'diag', 'records', 'settings'].forEach(function (id) {
      $('#sec-' + id).hidden = (id !== name);
    });
    if (name === 'records') recLoad(true);
    if (S.castView) syncCastSwitch();
  }

  /* ============================ 爻渲染 ============================ */

  // four: 6 老阴(动) 7 少阳 8 少阴 9 老阳(动)
  function yaoHTML(four) {
    var yang = (four === 7 || four === 9);
    var mv = (four === 6 || four === 9);
    var cls = 'yao ' + (yang ? 'yang' : 'yin') + (mv ? ' mv' : '');
    var segs = '<i></i>' + (yang ? '' : '<i></i>');
    return '<span class="' + cls + '">' + segs + (mv ? '<span class="mv-dot"></span>' : '') + '</span>';
  }

  // lines: [{four}]，数组下标 0 = 初爻
  function hexagramHTML(lines) {
    if (!Array.isArray(lines) || !lines.length) return '<div class="hint">爻象数据缺失</div>';
    return '<div class="hexagram">' + lines.map(function (l) { return yaoHTML(l.four); }).join('') + '</div>';
  }

  function lineLabel(l) {
    var four = pick(l, ['four', 'value'], null);
    var backs = pick(l, ['backs', 'back', 'yang_count'], null);
    var names = { 6: '老阴（动）', 7: '少阳', 8: '少阴', 9: '老阳（动）' };
    var nm = names[four] || '';
    var cn = [];
    if (backs !== null) cn.push(backs + '背');
    var coins = pick(l, ['coins'], null);
    if (Array.isArray(coins)) cn.push(coins.filter(function (c) { return c === 1; }).length + '背');
    if (nm && cn.length) return nm + ' · ' + cn.join(' ');
    return nm || '';
  }

  /* ============================ 六爻：手工录入面板 ============================ */

  var POS_NAMES = ['初爻', '二爻', '三爻', '四爻', '五爻', '上爻'];
  // 0 字(阴) 1 背(阳)
  var FOUR_NAMES = { 0: '老阴', 1: '少阳', 2: '少阴', 3: '老阳' };

  function buildManualRows() {
    var box = $('#lyManualRows');
    box.innerHTML = '';
    S.ly.manual = POS_NAMES.map(function () { return { coins: [null, null, null] }; });
    var coinsLabel = ['左枚', '中枚', '右枚'];
    // 显示顺序：上爻在上、初爻在下（idx 仍为 0=初爻 的数据索引）
    for (var idx = S.ly.manual.length - 1; idx >= 0; idx--) {
      var row = S.ly.manual[idx];
      var rowEl = el('div', { class: 'manual-row' });
      rowEl.setAttribute('data-pos', String(idx + 1));
      var nameEl = el('div', { class: 'mr-name' }, esc(POS_NAMES[idx] + ' · ' + coinsLabel[0]));
      var coinsEl = el('div', { class: 'mr-coins' });
      row.coins.forEach(function (_, ci) {
        var b = el('button', { class: 'ms-btn', type: 'button' }, '·');
        b.addEventListener('click', function () {
          row.coins[ci] = row.coins[ci] === 0 ? 1 : 0; // 未选→字(0)；字→背；背→字
          b.textContent = row.coins[ci] === 0 ? '字' : '背';
          b.classList.toggle('on', row.coins[ci] === 1);
          refreshManualRow(rowEl, row, idx);
        });
        coinsEl.appendChild(b);
      });
      rowEl.appendChild(nameEl);
      rowEl.appendChild(coinsEl);
      var resEl = el('div', { class: 'mr-result' });
      rowEl.appendChild(resEl);
      box.appendChild(rowEl);
    }
    refreshManualCount();
  }

  function refreshManualRow(rowEl, row, idx) {
    var resEl = rowEl.querySelector('.mr-result');
    var bs = row.coins.filter(function (c) { return c === 1; }).length;
    var set = row.coins.every(function (c) { return c !== null; });
    resEl.textContent = set ? (FOUR_NAMES[bs] + (bs === 0 || bs === 3 ? '（动）' : '')) : '未选完';
    resEl.classList.toggle('done', set);
    refreshManualCount();
  }

  function refreshManualCount() {
    var done = S.ly.manual.filter(function (r) { return r.coins.every(function (c) { return c !== null; }); }).length;
    updateLyNeed(done);
    updateLyGoLabel();
  }

  function manualToLines() {
    var lines = [];
    for (var i = 0; i < 6; i++) {
      var r = S.ly.manual[i];
      if (!r.coins.every(function (c) { return c !== null; })) return null;
      var backs = r.coins.filter(function (c) { return c === 1; }).length;
      lines.push({ position: i + 1, coins: r.coins.slice(), backs: backs, four: 6 + backs });
    }
    return lines;
  }

  /* ============================ 六爻：起卦流程 ============================ */

  function lyQuestion() { return $('#lyQ').value.trim(); }

  function updateLyNeed(n) {
    syncLyHead();
    var need = $('#lyNeed');
    if (n >= 6) need.textContent = '六爻已齐 · 可以排盘';
    else if (n === 0) need.textContent = '尚未开始 · 满六爻才会排盘';
    else need.textContent = '已摇 ' + n + ' / 6 爻 · 还需 ' + (6 - n) + ' 爻';
    need.className = 'hint' + (n >= 6 ? ' warn' : '');
  }

  // 同步六爻页顶部药丸 / 起卦台大数字 / 行计数 / 迷你节点 / 布局状态
  function syncLyHead() {
    var n = S.ly.lines.length;
    var done = !!S.ly.record;
    var count = $('#lyCount');
    if (count) count.textContent = '已摇 ' + n + ' / 6 爻';
    var big = $('#lyBigCount');
    if (big) big.textContent = String(n);
    var st = $('#lyState');
    if (st) st.textContent = done ? '已出卦' : (n >= 6 ? '六爻已齐' : (n === 0 ? '尚未起卦' : '未满六爻'));
    var hp = $('#lyHeadPill');
    if (hp) hp.innerHTML = '已摇 <b>' + n + '</b> / 6 爻 · ' + (done ? '已出卦' : (n >= 6 ? '可排盘' : '未满不排盘'));
    var rp = $('#lyRowPill');
    if (rp) rp.textContent = n + ' 爻已落定';
    var grid = $('#lyGrid');
    if (grid) grid.classList.toggle('has-result', done);
    var mn = $('#lyMiniNodes');
    if (mn) {
      var mh = '';
      for (var i = 0; i < 6; i++) {
        var state = i < n ? '落定' : '待摇';
        mh += '<span class="mini-node' + (i < n ? ' on' : '') + (i === n && n < 6 ? ' now' : '') + '">' + (i + 1) + ' ' + state + '</span>';
      }
      mn.innerHTML = mh;
    }
  }

  function updateLyGoLabel() {
    var go = $('#lyGo');
    var n = S.ly.lines.length;
    if (S.ly.method === 'manual') {
      var done = S.ly.manual.filter(function (r) { return r.coins.every(function (c) { return c !== null; }); }).length;
      go.textContent = done >= 6 ? '完成 · 排盘' : '继续选择（' + done + '/6）';
    } else if (S.ly.method === 'step') {
      go.textContent = n >= 6 ? '完成 · 排盘' : (n ? '摇第 ' + (n + 1) + ' 爻' : '摇初爻');
    } else {
      go.textContent = n >= 6 ? '重新摇六次' : '一键摇六次';
    }
  }

  function renderKnots() { // 顶部 6 圆点
    var chain = $('#lyChain');
    chain.innerHTML = '';
    var n = S.ly.lines.length;
    for (var i = 0; i < 6; i++) {
      var c = el('div', { class: 'cnode' + (i < n ? ' done' : i === n ? ' now' : '') });
      var nm = POS_NAMES[i].replace('爻', '');
      c.appendChild(el('small', {}, esc(i === 0 ? '初' : nm)));
      c.appendChild(document.createTextNode(i < n ? '✓' : (i + 1)));
      chain.appendChild(c);
    }
  }

  function renderCastRows() {
    var box = $('#lyRows');
    box.innerHTML = '';
    var defRows = 6;
    // 显示顺序：上爻在上（第 6 次）→ 初爻在下（第 1 次）；数据索引 i 仍为 0=初爻
    for (var i = defRows - 1; i >= 0; i--) {
      var t = S.ly.lines[i];
      var rowEl = el('div', { class: 'cast-row' + (t ? ' on' : ' pending') });
      rowEl.setAttribute('data-pos', String(i + 1));
      rowEl.appendChild(el('span', { class: 'tag' }, esc(POS_NAMES[i])));
      if (t) {
        rowEl.appendChild(el('span', { class: 'desc' }, esc('第 ' + (i + 1) + ' 次 · ' + (lineLabel(t) || '已落定'))));
        rowEl.appendChild(el('span', { class: 'mark' }, '✓'));
      } else {
        rowEl.appendChild(el('span', { class: 'desc' }, '未摇'));
        rowEl.appendChild(el('span', { class: 'mark' }, ''));
      }
      box.appendChild(rowEl);
    }
  }

  /* ============================ 六爻铜钱（墩子通宝） ============================ */
  // 动画节奏：每枚翻转 0.68s、三枚错开 70ms；一爻三枚全部落定后停 100ms 再起下一爻。
  // 兜底计时比 CSS 动画多留 240ms：animationend 没来（后台标签页/样式缺失）也能落定并继续提交。
  var COIN_FLIP_MS = 680;
  var COIN_FLIP_STAGGER_MS = 70;
  var COIN_FLIP_FALLBACK_MS = 240;
  var COIN_REDUCED_MS = 180;
  var COIN_REDUCED_STAGGER_MS = 30;
  var COIN_REDUCED_FALLBACK_MS = 120;
  var COIN_LINE_PAUSE_MS = 100;
  var COIN_REDUCED_LINE_PAUSE_MS = 40;

  function coinSlots() { return $$('.coin-slot'); }

  function prefersReducedMotion() {
    return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  }

  // 服务端的 0/1 → 铜钱面：1 = 背（背面双猫，阳），其余 = 字（正面，阴）
  function coinFaceOf(v) { return v === 1 ? 'back' : 'front'; }

  function coinLabel(i, face) {
    return '第' + (i + 1) + '枚：' + (face === 'back' ? '背（背面双猫）' : '字（正面）');
  }

  // 落定状态：.back 控制 3D 基准朝向（rotateY(180deg)），其余类由动画函数管理
  function setCoinFace(slot, i, face) {
    var back = face === 'back';
    slot.classList.toggle('back', back);
    slot.setAttribute('data-face', back ? 'back' : 'front');
    slot.setAttribute('aria-label', coinLabel(i, face));
  }

  // 回到干净默认：三枚都显示字面（正面），不残留 back / flip 类
  function resetCoinsUI() {
    coinSlots().forEach(function (slot, i) {
      slot.classList.remove('spin-front', 'spin-back', 'back');
      setCoinFace(slot, i, 'front');
    });
  }

  function clearCoinTimers() {
    S.ly.timers.forEach(function (id) { clearTimeout(id); });
    S.ly.timers = [];
  }

  // 中断进行中的铜钱动画：递增 animSeq 让旧 animationend / 兜底计时器回调失效；旧 Promise 以 false 收尾
  function stopCoinAnim() {
    S.ly.animSeq += 1;
    clearCoinTimers();
    var abort = S.ly.animAbort;
    S.ly.animAbort = null;
    S.ly.animating = false;
    coinSlots().forEach(function (slot, i) {
      slot.classList.remove('spin-front', 'spin-back');
      setCoinFace(slot, i, 'front');
    });
    if (abort) { try { abort(); } catch (e) {} }
    return S.ly.animSeq;
  }

  // 取消当前六爻流程（重置/重摇/切换方式/重新起卦）：旧响应、旧动画回调、旧排盘结果一律作废
  function cancelLyRun(resetCoins) {
    S.ly.flow += 1;
    stopCoinAnim();
    if (resetCoins) resetCoinsUI();
    return S.ly.flow;
  }

  function lySleep(ms) {
    return new Promise(function (resolve) {
      var id = setTimeout(resolve, ms);
      S.ly.timers.push(id);
    });
  }

  // 摇币：服务端返回 coins 后调用。返回 Promise<boolean>：
  //   true  = 三枚都按 coins 落定且仍是当前动画；false = 被重置/重摇/切换方式/再次起卦打断。
  function castFlipAnim(coins) {
    var slots = coinSlots();
    var seq = stopCoinAnim();
    // 新一爻都从字面起转（上一爻落定的背面不会带进这一爻）
    slots.forEach(function (slot, i) { setCoinFace(slot, i, 'front'); });
    if (!slots.length) return Promise.resolve(true);
    var reduced = prefersReducedMotion();
    var dur = reduced ? COIN_REDUCED_MS : COIN_FLIP_MS;
    var stagger = reduced ? COIN_REDUCED_STAGGER_MS : COIN_FLIP_STAGGER_MS;
    var fallback = reduced ? COIN_REDUCED_FALLBACK_MS : COIN_FLIP_FALLBACK_MS;

    return new Promise(function (resolve) {
      var settledCount = 0;
      var done = false;

      function finish(ok) {
        if (done) return;
        done = true;
        S.ly.animAbort = null;
        S.ly.animating = false;
        resolve(ok);
      }

      function settleOne(i, face) {
        if (done || seq !== S.ly.animSeq) { finish(false); return; }
        var slot = slots[i];
        if (!slot) { finish(false); return; }
        slot.classList.remove('spin-front', 'spin-back');
        setCoinFace(slot, i, face);
        settledCount += 1;
        if (settledCount >= slots.length) finish(true);
      }

      S.ly.animAbort = function () { finish(false); };
      S.ly.animating = true;

      slots.forEach(function (slot, i) {
        var face = coinFaceOf(coins && coins[i]);
        var inner = slot.querySelector('.coin-inner');
        // 目标面先写入 data-face / aria-label；但落定前不加 .back，避免背面币在被延迟起转前先露出背面
        slot.setAttribute('data-face', face);
        slot.setAttribute('aria-label', coinLabel(i, face));
        if (!inner) { settleOne(i, face); return; }
        var startAt = i * stagger;
        var onEnd = function (e) {
          if (e && e.target !== inner) return;
          inner.removeEventListener('animationend', onEnd);
          settleOne(i, face);
        };
        inner.addEventListener('animationend', onEnd);
        // 起转：错开 stagger，加 flip 类触发 CSS 3D 翻转
        S.ly.timers.push(setTimeout(function () {
          if (done || seq !== S.ly.animSeq) return;
          slot.classList.remove('spin-front', 'spin-back');
          void slot.offsetWidth;
          slot.classList.add(face === 'back' ? 'spin-back' : 'spin-front');
        }, startAt));
        // 兜底落定：animationend 丢失时也按时落定正确面，不卡住后续爻与排盘提交
        S.ly.timers.push(setTimeout(function () {
          if (done || seq !== S.ly.animSeq) return;
          inner.removeEventListener('animationend', onEnd);
          settleOne(i, face);
        }, startAt + dur + fallback));
      });
    });
  }

  function revealLine(t) {
    S.ly.lines.push(t);
    renderKnots();
    renderCastRows();
    updateLyNeed(S.ly.lines.length);
    updateLyGoLabel();
  }

  function busy(b) {
    S.ly.busy = !!b;
    $('#lyGo').disabled = b;
  }

  function lyCast(mode) {  // mode 'auto' | 'step'
    if (!lyQuestion()) { toast('请先填写问什么事', 'err'); $('#lyQ').focus(); return; }
    if (S.ly.busy) return;
    var flow = cancelLyRun(false);
    busy(true);
    var count = (mode === 'step') ? 1 : 6;
    api('/api/divination/liuyao/cast', { method: 'POST', body: { count: count } }).then(function (j) {
      if (flow !== S.ly.flow) return;  // 已被重置/重摇/切换方式：旧响应作废
      var lines = (j && (j.lines || j.records || j.result)) || [];
      if (!Array.isArray(lines) || !lines.length) throw { code: 'invalid', message: '起卦接口未返回爻象' };
      if (mode === 'auto' && lines.length === 6) {
        // 一键六爻：逐爻串行——上一爻三枚全部落定后才起下一爻，六爻全部落定后才提交排盘
        S.ly.lines = [];
        renderKnots(); renderCastRows(); updateLyNeed(0); updateLyGoLabel();
        var pause = prefersReducedMotion() ? COIN_REDUCED_LINE_PAUSE_MS : COIN_LINE_PAUSE_MS;
        var chain = Promise.resolve();
        lines.forEach(function (l) {
          chain = chain.then(function () {
            if (flow !== S.ly.flow) return false;
            return lySleep(pause).then(function () {
              if (flow !== S.ly.flow) return false;
              return castFlipAnim(l.coins);
            }).then(function (ok) {
              if (!ok || flow !== S.ly.flow) return false;
              revealLine(l);
              return true;
            });
          });
        });
        chain.then(function (ok) {
          if (!ok || flow !== S.ly.flow) return;
          // busy(false) 后同步进入 lySubmit 的 busy(true)：按钮不会出现可点的空档
          busy(false);
          lySubmit(S.ly.lines.slice(), 'auto', flow);
        });
      } else if (mode === 'step') {
        // 逐爻：等这一爻的三枚铜钱落定，再登记爻；满 6 爻且落定后才提交排盘
        castFlipAnim(lines[0].coins).then(function (ok) {
          if (!ok || flow !== S.ly.flow) return;
          revealLine(lines[0]);
          if (S.ly.lines.length >= 6) {
            busy(false);
            lySubmit(S.ly.lines.slice(), 'step', flow);
          } else {
            busy(false);
          }
        });
      } else {
        busy(false);
        toast('服务端返回的爻象数量异常，请重试', 'err');
      }
    }).catch(function (e) {
      if (flow !== S.ly.flow) return;
      busy(false);
      maybeServiceBar(e);
      toast(errText(e), 'err');
    });
  }

  function lyManualStart() {
    if (S.ly.busy) return;
    var lines = manualToLines();
    if (!lines) { toast('请把每一爻的三枚硬币都选完（字 / 背）', 'err'); return; }
    // 手动录入不摇币：取消进行中的动画/旧流程，三枚回到干净字面
    var flow = cancelLyRun(true);
    S.ly.lines = lines;
    renderKnots();
    renderCastRows();
    updateLyNeed(6);
    lySubmit(lines, 'manual', flow);
  }

  function lySubmit(lines, method, flow) {
    if (S.ly.busy) return;
    var q = lyQuestion();
    if (!q) { toast('请先填写问什么事', 'err'); return; }
    if (!lines || lines.length !== 6) { toast('六爻未齐，暂不排盘', 'err'); return; }
    if (flow == null) flow = S.ly.flow;
    busy(true);
    $('#lyGo').disabled = true;
    // 提交前已等最后一爻铜钱落定（见 lyCast）；结果只写结果卡，不碰铜钱
    api('/api/divination/liuyao', {
      method: 'POST',
      body: castPostBody({ question: q, method: method, lines: lines })
    }).then(function (j) {
      if (flow !== S.ly.flow) return;  // 已被重置/重摇/切换方式：旧结果作废
      busy(false);
      var rec = j && (j.record || j.data || j);
      if (!rec || !rec.artifact) throw { code: 'invalid', message: '排盘接口返回异常' };
      rec.ai_status = rec.ai_status || (rec.ai && rec.ai.status) || 'off';
      S.ly.record = rec;
      S.ly.lines = lines;
      renderLyResult(rec);
      maybeAutoAI('liuyao', { module: 'liuyao', artifact_id: rec.id }, '#lyResult');
      $('#lyReset').hidden = false;
      $('#lyNeed').textContent = '卦成已锁定 · 不可更改';
      $('#lyNeed').className = 'hint warn';
      toast('起卦成功', 'ok');
    }).catch(function (e) {
      if (flow !== S.ly.flow) return;
      busy(false);
      maybeServiceBar(e);
      toast(errText(e), 'err');
    });
  }

  function lyResetFlow() {
    if (!S.ly.lines.length && S.ly.method !== 'manual') { toast('还没有已摇之爻', 'err'); return; }
    confirmModal('重摇确认', '<p>重摇会<strong>清空当前已摇之爻</strong>，并重新开始。</p><p>已有历史记录不会删除，仍保留在「记录」中。</p>', '确认重摇', true).then(function (ok) {
      if (!ok) return;
      // 中断进行中的动画/排盘，清计时器，并在重置后把三枚铜钱恢复到干净字面
      cancelLyRun(true);
      if (S.ly.busy) busy(false);
      S.ly.lines = [];
      S.ly.record = null;
      $('#lyResult').innerHTML = '';
      $('#lyResult').hidden = true;
      var aiBox = $('#lyAI');
      if (aiBox) { aiBox.innerHTML = ''; aiBox.hidden = true; }
      $('#lyReset').hidden = true;
      buildManualRows();
      renderKnots();
      renderCastRows();
      updateLyNeed(0);
      updateLyGoLabel();
      toast('已清空，重新开始');
    });
  }

  /* ============================ 记录归一化 ============================ */

  function normSections(display) {
    if (!display || !Array.isArray(display.sections)) return [];
    return display.sections;
  }

  function findSec(display, re) {
    var secs = normSections(display);
    for (var i = 0; i < secs.length; i++) {
      if (re.test(String(secs[i].title || ''))) return secs[i];
    }
    return null;
  }

  // display.lines 元素可能是字符串或 {label,value} 对象
  function renderSecLines(lines) {
    if (!Array.isArray(lines)) return '';
    return lines.map(function (ln) {
      if (ln == null) return '';
      if (typeof ln === 'string' || typeof ln === 'number') return '<div class="sec-line">' + esc(String(ln)) + '</div>';
      if (typeof ln === 'object') {
        var label = pick(ln, ['label', 'name', 'k']);
        var val = pick(ln, ['value', 'v', 'text']);
        if (label !== undefined || val !== undefined) {
          return '<div class="kv-line"><span class="kl">' + esc(String(label === undefined ? '' : label)) + '</span><span class="kv">' + esc(String(val === undefined ? '' : val)) + '</span></div>';
        }
        return '<div class="sec-line">' + esc(JSON.stringify(ln)) + '</div>';
      }
      return '';
    }).join('');
  }

  function chipForTone(toneLabel) {
    toneLabel = String(toneLabel || '');
    if (/偏有利|有利|bullish/i.test(toneLabel)) return '<span class="pill green">' + esc(toneLabel || '偏有利') + '</span>';
    if (/重点|谨慎|cautious|注意/i.test(toneLabel)) return '<span class="pill orange">' + esc(toneLabel || '需重点准备') + '</span>';
    if (/中性|neutral|参考/i.test(toneLabel)) return '<span class="pill ink">' + esc(toneLabel || '中性') + '</span>';
    return toneLabel ? '<span class="pill ink">' + esc(toneLabel) + '</span>' : '';
  }

  function aiStatusOf(rec) {
    // R16：ai.status 是本次响应的权威状态；仅当 ai 里没有 status 时才回退到记录级 ai_status
    var ai = rec && rec.ai;
    var st = (ai && ai.status) || (rec && rec.ai_status) || 'off';
    // 旧记录里的 local_fallback 一律按失败处理，不再展示旧本地叙事
    if (st === 'local_fallback') return 'failed';
    return st;
  }

  // R16：只有校验通过的模型叙事（source === 'ai_validated'）才可展示，旧 local_template / 缺失一律不展示
  function aiNarrOk(rec) {
    var narr = rec && rec.ai && rec.ai.narrative;
    return !!(narr && typeof narr === 'object' && narr.source === 'ai_validated');
  }

  function safeMsg(v) {
    return (typeof v === 'string') ? v.trim() : (typeof v === 'number' ? String(v) : '');
  }

  // 截断兜底提示：旧历史记录可能只有 fallback_reason='truncated' 没有 message
  var AI_TRUNC_FALLBACK = '模型这次输出过长，没有完整返回，本次未生成解读。请重试。';
  // 本次未生成解读时的统一兜底（失败/拒收旧记录没有 message 时用）
  var AI_FAIL_DEFAULT = '本次未生成解读，请重试。';

  // 旧历史记录只有校验码 / fallback_reason 时，前端兜底成中文原因（只说未成功，不回退本地兜底）
  var AI_REJECT_REASON = {
    schema: '模型输出格式不符合要求，本次未通过校验，未生成解读。',
    invalid_json: '模型输出不是有效的 JSON，本次未通过校验，未生成解读。',
    banned_phrase: '模型输出包含绝对化或承诺性表述，本次未通过校验，未生成解读。',
    banned_term: '模型输出包含不允许的表述，本次未通过校验，未生成解读。',
    unsupported_claim: '模型输出包含缺乏证据支持的结论，本次未通过校验，未生成解读。',
    tone_mismatch: '模型输出的倾向判断与规则盘面不一致，本次未通过校验，未生成解读。',
    bad_evidence: '模型输出引用了不存在的证据，本次未通过校验，未生成解读。'
  };
  var AI_FALLBACK_REASON = {
    not_configured: '尚未配置模型 Key，未生成解读。请先到 AI 设置中配置后再试。',
    primary_ai_not_configured: '主账号尚未配置可共享的 AI 服务，未生成解读。',
    own_config_incomplete: '当前身份的 AI 配置不完整，未生成解读。',
    canonical_incomplete: '盘面数据不完整，未调用模型，本次未生成解读。',
    state_corrupt: 'AI 配置状态损坏，已停止读取，请到 AI 设置中检查或联系管理员修复。',
    quota_exceeded: '已达到今日 AI 调用次数上限，本次未生成解读。',
    token_limit_exceeded: '已达到今日 AI Token 用量上限，本次未生成解读。',
    model_error: '模型调用失败，请稍后重试。'
  };

  // 拒收后的针对性提示：按 rejection_codes 分类给出下一步（重试/检查配置），不再引导看本地兜底
  var AI_REJECT_HINTS = {
    banned_phrase: '模型这次用了过于绝对/承诺性的说法，系统已拦下；点“重试 AI 解读”再试一次。',
    banned_term: '模型这次用了不允许的表述，系统已拦下；点“重试 AI 解读”再试一次。',
    unsupported_claim: '模型写出了缺乏证据支持的结论（口径不符），系统已拦下；点“重试 AI 解读”再试一次。',
    bad_evidence: '模型引用的证据在本次盘面中找不到，系统已拦下；点“重试 AI 解读”再试一次。',
    schema: '模型输出格式不符合要求（字段缺失或类型不符），系统已拦下；点“重试 AI 解读”再试一次。',
    invalid_json: '模型输出格式不符合要求（不是有效 JSON），系统已拦下；点“重试 AI 解读”再试一次。',
    tone_mismatch: '模型给出的倾向判断与规则盘面不一致，系统已拦下；点“重试 AI 解读”再试一次。'
  };
  var AI_REJECT_DEFAULT_HINT = '模型输出未通过校验，本次未生成解读；点“重试 AI 解读”再试一次。';

  // 把错误码 / fallback_reason 转成可读中文；不是已知错误码的文本原样返回
  function aiCodeText(code) {
    var raw = safeMsg(code);
    if (!raw) return '';
    var k = raw.toLowerCase();
    if (Object.prototype.hasOwnProperty.call(ERR_TEXT, k)) return ERR_TEXT[k];
    if (/trunc|max.?tokens|length|截断/i.test(k)) return AI_TRUNC_FALLBACK;
    if (Object.prototype.hasOwnProperty.call(AI_REJECT_REASON, k)) return AI_REJECT_REASON[k];
    if (Object.prototype.hasOwnProperty.call(AI_FALLBACK_REASON, k)) return AI_FALLBACK_REASON[k];
    if (/^http_(\d{3}|4xx|5xx)$/.test(k)) return '模型服务返回错误（' + k + '），请稍后重试';
    if (/^[a-z][a-z0-9_]{1,40}$/.test(k)) return '模型返回异常（' + raw + '）';
    return raw;
  }

  // 安全提取 AI 状态说明：ai.message 可能是字符串、对象或缺失，绝不输出 [object Object]
  function aiMessageOf(rec) {
    var ai = rec && rec.ai;
    if (!ai) return '';
    if (typeof ai === 'string') return ai.trim();
    if (typeof ai !== 'object') return '';
    var msg = ai.message;
    if (msg && typeof msg === 'object') msg = pick(msg, ['message', 'detail', 'reason', 'text', 'msg'], '');
    msg = safeMsg(msg);
    if (msg) return msg;
    var code = ai.code || ai.error_code;
    if (code && typeof code === 'object') {
      code = pick(code, ['code', 'message', 'detail', 'reason', 'text'], '');
    }
    code = safeMsg(code);
    if (code) return aiCodeText(code);
    var frs = [ai.fallback_reason, ai.error, ai.detail, ai.reason];
    for (var i = 0; i < frs.length; i++) {
      var fr = frs[i];
      if (fr && typeof fr === 'object') fr = pick(fr, ['message', 'detail', 'reason', 'text', 'msg', 'code'], '');
      fr = safeMsg(fr);
      if (fr) return aiCodeText(fr);
    }
    // 旧记录可能只有 rejection_codes，没有 message / fallback_reason
    var rcs = ai.rejection_codes;
    if (Array.isArray(rcs)) {
      for (var j = 0; j < rcs.length; j++) {
        var rc = rcs[j];
        if (rc && typeof rc === 'object') rc = pick(rc, ['code', 'reason', 'type', 'name'], '');
        rc = safeMsg(rc);
        if (rc) return aiCodeText(rc);
      }
    } else if (rcs) {
      var rs = safeMsg(rcs);
      if (rs) return aiCodeText(rs);
    }
    return '';
  }

  // 拒收明细码：rejection_codes（数组/字符串）优先，并保留 fallback_reason，避免吞掉任何一个码
  function aiRejectCodesOf(rec) {
    var ai = (rec && rec.ai) || {};
    if (typeof ai !== 'object') return [];
    var out = [];
    var seen = {};
    function add(v) {
      if (v && typeof v === 'object') v = pick(v, ['code', 'reason', 'type', 'name'], '');
      var s = safeMsg(v);
      if (!s) return;
      s = s.slice(0, 64);
      var k = s.toLowerCase();
      if (seen[k]) return;
      seen[k] = 1;
      out.push(s);
    }
    var raw = ai.rejection_codes;
    if (Array.isArray(raw)) {
      for (var i = 0; i < raw.length; i++) add(raw[i]);
    } else if (raw) {
      add(raw);
    }
    add(ai.rejection_code);
    add(ai.fallback_reason);
    add(ai.code);
    add(ai.error_code);
    return out;
  }

  // 按拒收码给出针对性提示；无匹配时给中性兜底提示
  function aiRejectHintOf(codes) {
    var list = Array.isArray(codes) ? codes : (codes ? [codes] : []);
    var out = [];
    var seen = {};
    for (var i = 0; i < list.length; i++) {
      var k = safeMsg(list[i]).toLowerCase();
      if (!k) continue;
      var hint = AI_REJECT_HINTS[k];
      if (!hint && /^invalid_?json/.test(k)) hint = AI_REJECT_HINTS.invalid_json;
      if (!hint && /^schema/.test(k)) hint = AI_REJECT_HINTS.schema;
      if (!hint && /^banned_phrase/.test(k)) hint = AI_REJECT_HINTS.banned_phrase;
      if (!hint && /^banned_term/.test(k)) hint = AI_REJECT_HINTS.banned_term;
      if (!hint && /^tone_?mismatch/.test(k)) hint = AI_REJECT_HINTS.tone_mismatch;
      if (!hint || seen[hint]) continue;
      seen[hint] = 1;
      out.push(hint);
    }
    return out.length ? out.join(' ') : AI_REJECT_DEFAULT_HINT;
  }

  /* ============================ 结果通用渲染 ============================ */

  // 渲染公共头部：标题/副题/倾向/时间/问事
  function commonHead(rec, kindLabel) {
    var art = rec.artifact || rec;
    var disp = art.display || {};
    var title = pick(disp, ['title'], '') || rec.question || '';
    var subtitle = pick(disp, ['subtitle'], '');
    var tone = pick(disp, ['tone_label'], '') || pick(disp, ['tone'], '');
    var html = '<div class="card p-lg"><div class="result-head">';
    html += '<span class="pill ' + (kindLabel === '奇门' ? 'violet' : 'lime') + '">' + esc(kindLabel) + '</span>';
    html += '<h3>' + esc(title) + '</h3>';
    if (subtitle) html += '<span class="hint">' + esc(subtitle) + '</span>';
    html += chipForTone(tone);
    html += '<span class="hint" style="margin-left:auto">' + esc(fmtTime(rec.created_at || art.created_at)) + '</span>';
    html += '</div>';
    if (rec.question) html += '<p class="result-q">问事：' + esc(rec.question) + '</p>';
    html += '</div>';
    return html;
  }

  // 六爻专用：本卦/变卦 + 六爻表
  function renderLuyaoBody(rec) {
    var art = rec.artifact || rec;
    var canon = art.canonical || {};
    var disp = art.display || {};
    var lines = Array.isArray(canon.lines) ? canon.lines : [];
    // 真实起卦结果：canonical.cast.lines（初爻→上爻），六亲/六神等在本卦逐爻内。
    if (!lines.length && canon.cast && Array.isArray(canon.cast.lines)) {
      lines = canon.cast.lines.slice().sort(function (a, b) { return (a.position || 0) - (b.position || 0); });
    }
    // 防御：display 里 "六爻" 段也可能是结构化 lines
    var sec = findSec(disp, /六爻|爻象|卦爻/);
    if (!lines.length && sec && Array.isArray(sec.lines)) {
      lines = sec.lines.filter(function (l) { return l && typeof l === 'object'; });
    }
    var fours = lines.map(function (l) { return pick(l, ['four', 'value'], l.four); });

    var h = '';
    h += '<div class="card p-lg">';
    h += '<div class="hex-row">';
    // 本卦
    var benGua = canon.ben_gua || {};
    var bianGua = canon.bian_gua || {};
    // 起卦只记 position/coins/backs/four；六亲、六神、世应、旬空等在 ben_gua.lines 对应爻。
    var detailLines = (Array.isArray(benGua.lines) && benGua.lines.length === 6)
      ? benGua.lines.slice().sort(function (a, b) { return (a.position || 0) - (b.position || 0); })
      : lines;
    var benName = pick(canon, ['ben_name', 'ben', 'name'], '') || pick(benGua, ['name'], '') || pick(disp, ['title'], '本卦');
    h += '<div class="hex-card on"><span class="hex-title">本卦</span><span class="hex-name">' + esc(String(benName)) + '</span>' + hexagramHTML(fours.map(function (f) { return { four: f }; })) + '</div>';
    // 变卦（老阴/老阳变；不动不变）
    var bianFours = fours.map(function (f) {
      if (f === 6 || f === 9) return (f === 6) ? 7 : 8; // 老阴→阳(7)、老阳→阴(8)
      return f;
    });
    var bianName = pick(canon, ['bian_name', 'bian'], '') || pick(bianGua, ['name'], '') || pick(disp, ['subtitle'], '变卦');
    h += '<div class="hex-card"><span class="hex-title">变卦</span><span class="hex-name">' + esc(String(bianName)) + '</span>' + hexagramHTML(bianFours.map(function (f) { return { four: f }; })) + '</div>';
    h += '</div>';

    // 六爻表格：从 display 段找 六亲/六神/世应，否则只显示爻
    var rows = '';
    // 显示顺序：上爻在上、初爻在下；数据索引 i 仍为 0=初爻
    for (var i = 5; i >= 0; i--) {
      var l = detailLines[i] || lines[i] || {};
      var bl = (Array.isArray(bianGua.lines) && bianGua.lines[i]) || {};
      var pos = pick(l, ['position', 'pos'], i + 1);
      var qin = pick(l, ['relative', 'qin', 'liuqin', '六亲'], '');
      var shen = pick(l, ['six_spirit', 'shen', 'liushen', '六神'], '');
      var shiying = pick(l, ['shiying', 'shi', '世应'], '');
      if (!shiying) {
        if (l.is_shi) shiying = '世';
        else if (l.is_ying) shiying = '应';
      }
      var four = pick(l, ['four', 'value'], null);
      var mb = pick(l, ['mv', 'moving', 'four', 'value'], null);
      var mv = (mb === 6 || mb === 9 || mb === true || pick(l, ['dong', '动'], '') === true);
      var bian = pick(l, ['bian', 'bianyao', '变'], '');
      var bianQin = pick(bl, ['relative', '六亲'], '');
      var yao = yaoHTML(four);
      rows += '<tr class="' + (mv ? 'mv' : '') + '" data-pos="' + (i + 1) + '"><td>' + esc(POS_NAMES[i]) + '</td><td>' + yao + '</td><td>' + esc(shen) + '</td><td>' + esc(qin) + '</td>' +
        '<td><span class="se-mark">' + (shiying ? '<span class="se-pill' + (shiying === 2 || String(shiying).indexOf('应') >= 0 ? ' se-bian' : '') + '">' + esc(String(shiying)) + '</span>' : '') +
        (mv ? '<span class="mv-cell">·动</span>' : '') + '</span></td>' +
        '<td>' + (bian ? '<span class="mv-cell">' + esc(String(bian)) + '</span>' : yaoHTML(bianFours[i]) + (bianQin ? ' <span class="hint">' + esc(String(bianQin)) + '</span>' : '')) + '</td></tr>';
    }
    h += '<div class="ly-table-wrap"><table class="ly-table"><thead><tr><th>爻位</th><th>本卦</th><th>六神</th><th>六亲</th><th>世应 / 变动</th><th>变卦</th></tr></thead><tbody>' + rows + '</tbody></table></div>';
    h += '<p class="hint ly-table-hint">表格较宽时可左右滑动查看全部列 →</p>';
    h += '<p class="hint ly-order-note">按上爻在上、初爻在下排列 · 数据仍按初爻 → 上爻记录 · 动爻以「·动」标记</p>';
    h += '</div>';
    return h;
  }

  // R16：结果卡/记录详情只跳过「标题以旧盘面段名开头」的旧段（本卦/变卦/九宫/六爻/爻象/卦爻），
  // 新「专业盘解 · ...」段与其子标题（如「专业盘解 · 卦象提示（不含卦爻辞原文）」）必须完整展示。
  var OLD_RESULT_SKIP_RE = /^(?:本卦|变卦|九宫|六爻|爻象|卦爻)/;

  // 通用：display.sections（R12：不再输出证据列表；旧记录里多出来的证据字段直接忽略，
  // 叙事正文里附带的引用编号也不再展示）
  function renderSections(display, opts) {
    var skipRe = opts && opts.skipRe;
    var h = '';
    normSections(display).forEach(function (sec) {
      var title = String(sec.title || '');
      if (skipRe && skipRe.test(title)) return;
      h += '<div class="section-block"><h4>' + esc(title) + '</h4>' + renderSecLines(sec.lines) + '</div>';
    });
    return h;
  }

  // 六爻 / 奇门页面结果：盘面留左列，AI 卡走右列独立容器（与盘面并排）
  function aiBoxIdFor(containerId) {
    if (containerId === '#lyResult') return '#lyAI';
    if (containerId === '#qmResult') return '#qmAI';
    return null;
  }

  // R15：证据编号 legend + 点击定位。只渲染 display / canonical 的 evidence 结构化条目，
  // 每条文本都转义；编号仅接受短的「字母+数字」编号，避免把任意字符串塞进属性。
  function evidenceListOf(art) {
    var a = art || {};
    var disp = a.display || {};
    var canon = a.canonical || {};
    var raw = (Array.isArray(disp['evidence']) && disp['evidence'].length) ? disp['evidence']
      : (Array.isArray(canon['evidence']) ? canon['evidence'] : []);
    var out = [], seen = {};
    raw.forEach(function (it) {
      if (it == null) return;
      var id = '', text = '';
      if (typeof it === 'string') {
        var m = it.match(/^\s*([A-Za-z]{1,2}\d{1,3})(?:[\s:：.、-]+([\s\S]*))?$/);
        if (m) { id = m[1]; text = m[2] || ''; } else { text = it; }
      } else if (typeof it === 'object') {
        id = pick(it, ['id', 'evidence_id', 'eid', 'key'], '');
        text = pick(it, ['text', 'desc', 'label', 'summary', 'value'], '');
        if (text && typeof text === 'object') text = pick(text, ['text', 'desc', 'label', 'summary'], '');
      } else return;
      id = String(id == null ? '' : id).replace(/^\s+|\s+$/g, '');
      text = String(text == null ? '' : text).replace(/^\s+|\s+$/g, '');
      if (!text) return;
      if (!/^[A-Za-z]{1,2}\d{1,3}$/.test(id)) {
        var n = out.length + 1;
        while (seen['E' + n]) n++;
        id = 'E' + n;
      }
      while (seen[id]) {
        var k = out.length + 1;
        while (seen['E' + k]) k++;
        id = 'E' + k;
      }
      seen[id] = true;
      out.push({ id: id, text: text });
    });
    return out;
  }

  function evidenceHTML(art) {
    var list = evidenceListOf(art);
    if (!list.length) return '';
    var h = '<div class="ev-box" data-ev-box="1">';
    h += '<div class="ev-head"><b>盘面证据</b><span class="hint ev-legend">编号 E1、E2… 是本盘原始证据的索引；报告或旧记录里提到的编号对应下方条目，点编号可定位并高亮。</span></div>';
    h += '<div class="ev-items">';
    list.forEach(function (e) {
      h += '<div class="ev-item" data-evidence-id="' + esc(e.id) + '" id="ev-' + esc(e.id) + '">' +
        '<button type="button" class="ev-ref" data-evidence-ref="' + esc(e.id) + '" title="定位到证据 ' + esc(e.id) + '">' + esc(e.id) + '</button>' +
        '<span class="ev-text">' + esc(e.text) + '</span></div>';
    });
    h += '</div></div>';
    return h;
  }

  function evLocate(ref) {
    var rid = String(ref == null ? '' : ref).replace(/^\s+|\s+$/g, '');
    if (!EV_REF_RE.test(rid)) return null;
    var target = null;
    $$('.ev-item[data-evidence-id]').forEach(function (it) {
      if (!target && it.getAttribute('data-evidence-id') === rid) target = it;
    });
    if (!target) return null;
    $$('.ev-item.on').forEach(function (x) { x.classList.remove('on'); });
    try { target.classList.add('on'); } catch (e) {}
    try { target.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (e2) { try { target.scrollIntoView(); } catch (e3) {} }
    return target;
  }

  function bindEvidence() {
    if (S._evBound || !document.addEventListener) return;
    S._evBound = true;
    document.addEventListener('click', function (ev) {
      var el = ev && ev.target;
      while (el && el.getAttribute) {
        var ref = el.getAttribute('data-evidence-ref');
        if (ref) {
          if (ev.preventDefault) ev.preventDefault();
          evLocate(ref);
          return;
        }
        el = el.parentNode;
      }
    });
  }

  function renderCommon(containerId, rec, kindLabel, module) {
    var art = rec.artifact || rec;
    var disp = art.display || {};
    var aiBoxId = aiBoxIdFor(containerId);
    var pageResult = !!aiBoxId;
    var inner = '';
    if (isLiuYao(rec)) inner += renderLuyaoBody(rec);
    else if (isQiMen(rec)) inner += renderQimenBody(rec);
    inner += renderSections(disp, { skipRe: OLD_RESULT_SKIP_RE });
    inner += evidenceHTML(art);
    if (!aiBoxId) inner += aiCardHTML(rec, module);
    var h;
    if (pageResult) {
      // 盘面 + 证据合成一张深海军蓝结果卡（对齐预览 03 / 04）
      h = '<div class="result-dark">' + commonHead(rec, kindLabel) + '<div class="result-wrap">' + inner + '</div></div>';
    } else {
      h = commonHead(rec, kindLabel) + '<div class="result-wrap">' + inner + '</div>';
    }
    var box = $(containerId);
    box.innerHTML = h;
    box.hidden = false;
    if (aiBoxId) {
      var ab = $(aiBoxId);
      if (ab) {
        ab.innerHTML = aiCardHTML(rec, module);
        ab.hidden = false;
        bindAiCard(aiBoxId, rec, module, containerId);
      }
    }
    bindAiCard(containerId, rec, module);
    bindEvidence();
  }

  function isLiuYao(rec) { return String(rec.kind || (rec.artifact && rec.artifact.kind) || '') === 'liuyao'; }
  function isQiMen(rec) { return String(rec.kind || (rec.artifact && rec.artifact.kind) || '') === 'qimen'; }
  // R12：直播诊断复用 account 模块；旧记录无 artifact.display.kind_label 时用 subject.room_id 兜底。
  function isRoomRecord(rec) {
    if (!rec) return false;
    var subj = rec.subject || (rec.artifact && rec.artifact.subject) || {};
    var disp = (rec.artifact && rec.artifact.display) || {};
    return !!(subj && subj.room_id) || String(disp.kind_label || '') === '直播诊断';
  }
  function kindLabel(rec) {
    if (isRoomRecord(rec)) return '直播诊断';
    var k = String(rec.kind || (rec.artifact && rec.artifact.kind) || '');
    return k === 'liuyao' ? '六爻' : k === 'qimen' ? '奇门' : k === 'plan' ? '计划诊断' : k === 'account' ? '账户诊断' : (k || '记录');
  }

  /* ============================ 奇门盘 ============================ */

  var PALACE_ORDER = [[4, 9, 2], [3, 5, 7], [8, 1, 6]];

  function qimenPalace(rec) {
    var art = rec.artifact || rec;
    var canon = art.canonical || {};
    var disp = art.display || {};
    var cells = null;
    // 1) canonical.palace
    if (Array.isArray(canon.palace) && canon.palace.length === 9) cells = canon.palace.slice();
    else if (Array.isArray(canon.qimen && canon.qimen.palace) && canon.qimen.palace.length === 9) cells = canon.qimen.palace;
    // 真实起局结果：canonical.palaces（no=1..9，star/sky_stems 为数组）。
    else if (Array.isArray(canon.palaces) && canon.palaces.length === 9) cells = canon.palaces.slice();
    // 2) display "九宫" 段
    if (!cells) {
      var sec = findSec(disp, /九宫/);
      if (sec && Array.isArray(sec.lines) && sec.lines.length === 9) {
        cells = sec.lines.map(function (l) {
          if (typeof l === 'string') return { '宫': l };
          return l;
        });
      }
    }
    return cells;
  }

  function renderQimenBody(rec) {
    var art = rec.artifact || rec;
    var canon = art.canonical || {};
    var disp = art.display || {};
    var cells = qimenPalace(rec);
    var center = canon.center || {};
    var h = '<div class="card p-lg">';
    if (cells && cells.length === 9) {
      h += '<div class="palace">';
      PALACE_ORDER.forEach(function (row) {
        row.forEach(function (num) {
          var c = null;
          for (var i = 0; i < cells.length; i++) {
            var cn = Number(pick(cells[i], ['no', 'num', 'n', '宫', 'position'], null));
            if (cn === num) { c = cells[i]; break; }
          }
          if (num === 5) {
            var jiGong = pick(center, ['ji_gong'], '');
            var jiPalace = pick(center, ['ji_gong_palace'], null);
            // 新排盘按天禽实际随天芮落宫显示；旧记录没有 center，保留原说明。
            var centerText = (jiGong && jiPalace !== null && jiPalace !== '')
              ? ('天禽寄' + esc(String(jiGong)) + esc(String(jiPalace)))
              : '寄坤二 · 天禽星随局落宫';
            h += '<div class="palace-cell zhong">中五宫<br>' + centerText + '</div>';
            return;
          }
          if (!c) { h += '<div class="palace-cell"><div class="p-top"><span class="p-num">' + num + '</span></div></div>'; return; }
          var name = pick(c, ['name', '宫名'], '');
          var shen = pick(c, ['deity', 'shen', '八神', 'god'], '');
          var tg = pick(c, ['tg', '天盘干', '天盘', 'tian', 'sky_stems'], '');
          var star = pick(c, ['star', '九星', 'xing'], '');
          var men = pick(c, ['men', '八门', 'door'], '');
          var dg = pick(c, ['earth_stem', 'dg', '地盘干', '地盘', 'di'], '');
          if (Array.isArray(tg)) tg = tg.join(' · ');
          if (Array.isArray(star)) star = star.join(' · ');
          var flags = pick(c, ['flags', '标记'], []);
          if (!Array.isArray(flags)) flags = [flags];
          var hasFlag = function (word) { return flags.some(function (f) { return String(f).indexOf(word) >= 0; }); };
          var fu = hasFlag('值符') || (pick(c, ['fu', '值符'], '') !== undefined && pick(c, ['fu', '值符'], '') !== '');
          var shi = hasFlag('值使') || (pick(c, ['shi', '值使'], '') !== undefined && pick(c, ['shi', '值使'], '') !== '');
          var kong = hasFlag('空亡') || (pick(c, ['kong', '空亡', 'void'], '') !== undefined && pick(c, ['kong', '空亡', 'void'], '') !== '');
          h += '<div class="palace-cell">';
          h += '<div class="p-top"><span class="p-num">' + num + '</span>'; if (name) h += '<span class="p-name">' + esc(name) + '</span>'; if (shen) h += '<span class="p-shen">' + esc(shen) + '</span>'; h += '</div>';
          h += '<div class="p-main"><span class="p-tg">' + (tg ? esc(String(tg)) : '·') + '<small>天盘</small></span>';
          h += '<span class="p-star">' + (star ? '<b>' + esc(star) + '</b>' : '') + (men ? '<span>' + esc(men) + '</span>' : '') + '</span></div>';
          h += '<div class="p-bottom"><span class="p-dg">' + (dg ? esc(String(dg)) + ' · 地盘' : '') + '</span>';
          h += '<span class="p-marks">' + (shi ? '<span class="p-mark shi">值使</span>' : '') + (fu ? '<span class="p-mark fu">值符</span>' : '') + (kong ? '<span class="p-mark kong">空亡</span>' : '') + '</span></div>';
          h += '</div>';
        });
      });
      h += '</div><div class="palace-legend"><span>● 值符</span><span>● 值使</span><span>● 空亡</span></div>';
    }
    h += '</div>';
    return h;
  }

  /* ============================ AI 卡片 ============================ */

  function aiModuleKey(rec) {
    if (isLiuYao(rec)) return 'liuyao';
    if (isQiMen(rec)) return 'qimen';
    var k = String(rec.kind || '').toLowerCase();
    if (k === 'plan') return 'plan';
    if (k === 'account') return 'account';
    return 'liuyao';
  }

  // R15：叙事兼容两套形状：
  //   新（liuyao/qimen）：{ summary(四段中文), tips[], strengths[], cautions[], source }
  //   旧（含 plan/account）：{ summary, observations[], next_steps[], caveat }
  // 所有文本只做转义，不解析 Markdown/HTML。旧 observations 的结构化 evidence 仅接受
  // /^[EF]\d{1,3}$/ 的编号并渲染为可点击定位的小标签；自由文本不自动识别编号。
  var EV_REF_RE = /^[EF]\d{1,3}$/;
  // R15：叙事里出现的证据编号（E1/F2…）变成可点击定位按钮；输入必须是已 esc() 的纯文本 HTML。
  // 只认独立编号（前后不是字母/数字），避免误伤普通英文单词；编号本身由白名单正则约束。
  var REF_TOKEN_RE = /(^|[^A-Za-z0-9_])([EF]\d{1,3})(?![A-Za-z0-9_])/g;
  function refLink(html) {
    if (!html || typeof html !== 'string') return '';
    return html.replace(REF_TOKEN_RE, function (m, pre, rid) {
      return pre + '<button type="button" class="ref-jump" data-evidence-ref="' + rid +
        '" title="点击定位到证据 ' + rid + '">' + rid + '</button>';
    });
  }

  function narrItems(v) {
    if (typeof v === 'string') {
      var one = v.replace(/^\s+|\s+$/g, '');
      return one ? [one] : [];
    }
    if (!Array.isArray(v)) return [];
    var out = [];
    v.forEach(function (it) {
      var t = typeof it === 'string' ? it : (it && typeof it === 'object' ? pick(it, ['text', 'desc', 'tip', 'content'], '') : '');
      if (typeof t !== 'string') return;
      t = t.replace(/^\s+|\s+$/g, '');
      if (t) out.push(t);
    });
    return out;
  }

  function narrParaHTML(v) {
    var s = typeof v === 'string' ? v.replace(/\r\n?/g, '\n') : '';
    s = s.replace(/^\s+|\s+$/g, '');
    if (!s) return '';
    return s.split(/\n{2,}/).map(function (p) {
      var one = p.split('\n').map(function (l) { return refLink(esc(l)); }).join('<br>');
      return '<p class="ai-summary">' + one + '</p>';
    }).join('');
  }

  function narrativeHTML(narr) {
    if (!narr) return '';
    if (typeof narr === 'string') {
      var ps = narrParaHTML(narr);
      return ps ? '<div class="ai-narrative">' + ps + '</div>' : '';
    }
    if (typeof narr !== 'object') return '';
    var h = '<div class="ai-narrative">';
    h += narrParaHTML(narr.summary);
    var obs = narr.observations;
    if (Array.isArray(obs) && obs.length) {
      h += '<ul>';
      obs.forEach(function (o) {
        if (o == null) return;
        // R12：observations 允许字符串或 {text} 对象；文本只做转义，不解析 Markdown/HTML。
        var t = typeof o === 'string' ? o : pick(o, ['text', 'desc'], '');
        if (!t) return;
        t = String(t);
        h += '<li><span>' + refLink(esc(t)) + '</span></li>';
      });
      h += '</ul>';
    }
    var tips = narrItems(narr.tips);
    if (tips.length) h += '<div class="ai-next ai-tips"><b>行动建议</b><ul>' + tips.map(function (s) { return '<li>' + refLink(esc(s)) + '</li>'; }).join('') + '</ul></div>';
    var goods = narrItems(narr.strengths);
    if (goods.length) h += '<div class="ai-good"><b>有利信号</b><ul>' + goods.map(function (s) { return '<li>' + refLink(esc(s)) + '</li>'; }).join('') + '</ul></div>';
    var warns = narrItems(narr.cautions);
    if (warns.length) h += '<div class="ai-warn"><b>注意信号</b><ul>' + warns.map(function (s) { return '<li>' + refLink(esc(s)) + '</li>'; }).join('') + '</ul></div>';
    if (Array.isArray(narr.next_steps) && narr.next_steps.length) {
      h += '<div class="ai-next"><b>下一步</b><ul>' + narr.next_steps.map(function (s) { return '<li>' + esc(s) + '</li>'; }).join('') + '</ul></div>';
    }
    if (narr.caveat) h += '<div class="ai-caveat" style="margin-left:0">' + esc(narr.caveat) + '</div>';
    h += '</div>';
    return h;
  }

  // R12：追问（仅 plan/account 且 AI 状态 ok）。聊天记录来自 rec.ai.chat（后端最多保留 12 条）。
  function aiChatOf(rec) {
    var raw = rec && rec.ai && rec.ai.chat;
    if (!Array.isArray(raw)) return [];
    var out = [];
    raw.forEach(function (m) {
      if (!m || typeof m !== 'object') return;
      var role = m.role === 'user' ? 'user' : (m.role === 'assistant' ? 'assistant' : '');
      if (!role) return;
      var content = typeof m.content === 'string' ? m.content.replace(/^\s+|\s+$/g, '') : '';
      if (!content) return;
      out.push({ role: role, content: content });
    });
    return out;
  }

  // R17：模块开关安全读取（S/settings 缺失一律视为关闭）。
  function moduleEnabled(module) {
    if (!module || typeof S === 'undefined' || !S || !S.settings || !S.settings.modules) return false;
    var m = S.settings.modules[module];
    return !!(m && (m.enabled === true || m.enabled === 1));
  }

  // R17：六爻/奇门初读结构校验：narrative 为对象，summary 非空字符串，tips 为非空字符串数组。
  function narrStructOk(rec) {
    var narr = rec && rec.ai && rec.ai.narrative;
    if (!narr || typeof narr !== 'object' || Array.isArray(narr)) return false;
    if (typeof narr.summary !== 'string' || !narr.summary.replace(/^\s+|\s+$/g, '')) return false;
    if (!Array.isArray(narr.tips) || !narr.tips.length) return false;
    for (var i = 0; i < narr.tips.length; i++) {
      if (typeof narr.tips[i] !== 'string' || !narr.tips[i].replace(/^\s+|\s+$/g, '')) return false;
    }
    return true;
  }

  // R17：当前各状态槽位/详情缓存中与 rec 同 id 的记录引用（用于追问/重试后的同步与代次判断）。
  function containerRecord(containerId) {
    if (containerId === '#lyAI' || containerId === '#lyResult') return S.ly && S.ly.record ? S.ly.record : null;
    if (containerId === '#qmAI' || containerId === '#qmResult') return S.qm && S.qm.record ? S.qm.record : null;
    if (containerId === '#diagResult' || containerId === '#diagAI') return S.dg && S.dg.record ? S.dg.record : null;
    if (containerId === '#recDetailBoard') return (S.rec && S.rec.detail) ? S.rec.detail : null;
    return null;
  }

  // R17：把同一条记录的 chat 同步到当前状态、历史列表与已打开的历史详情缓存。
  function syncRecChat(rec, chat) {
    if (!rec) return;
    rec.ai = rec.ai || {};
    rec.ai.chat = chat;
    var rid = rec.id ? String(rec.id) : '';
    function adopt(other) {
      if (!other || other === rec || !rid || !other.id || String(other.id) !== rid) return;
      other.ai = other.ai || {};
      other.ai.chat = chat;
    }
    if (S.dg) adopt(S.dg.record);
    if (S.ly) adopt(S.ly.record);
    if (S.qm) adopt(S.qm.record);
    if (S.rec) {
      adopt(S.rec.detail);
      if (Array.isArray(S.rec.list)) {
        for (var i = 0; i < S.rec.list.length; i++) adopt(S.rec.list[i]);
      }
    }
  }

  // R17：每条记录的“解读代次”。interpret() 成功会 bump；在途追问响应若发现代次/ai/chat 已变，
  // 说明重试或另一条追问先落地，迟到的旧响应只能提示错误，不能写回旧 chat。
  var AI_REQ_GEN = {};
  function aiGenOf(rec) {
    var id = rec && rec.id ? String(rec.id) : '';
    return id ? (AI_REQ_GEN[id] || 0) : 0;
  }
  function bumpAiGen(rec) {
    var id = rec && rec.id ? String(rec.id) : '';
    if (id) AI_REQ_GEN[id] = (AI_REQ_GEN[id] || 0) + 1;
  }

  function followupEligible(rec, module) {
    if (!rec) return false;
    var k = String(rec.kind || (rec.artifact && rec.artifact.kind) || '');
    if (k === 'plan' || k === 'account') {
      // 已上线行为保持不变：plan/account（含直播诊断）只看 kind/module 与 AI ok + ai_validated 叙事，不看模块开关。
      if (module && module !== 'plan' && module !== 'account') return false;
      return aiStatusOf(rec) === 'ok' && aiNarrOk(rec);
    }
    // R17：六爻/奇门仅在 AI 开启、初读有效（ai_validated + summary + 非空 tips）时允许继续追问。
    if (k !== 'liuyao' && k !== 'qimen') return false;
    var mod = module || k;
    if (mod !== k) return false;
    if (!moduleEnabled(mod)) return false;
    return aiStatusOf(rec) === 'ok' && aiNarrOk(rec) && narrStructOk(rec);
  }

  function followupHTML(rec, module) {
    if (!followupEligible(rec, module)) return '';
    var chat = aiChatOf(rec);
    var k = String(rec.kind || (rec.artifact && rec.artifact.kind) || '');
    var divination = k === 'liuyao' || k === 'qimen';
    var h = '<div class="ai-followup" data-ai-followup="1">';
    if (divination) {
      h += '<div class="fu-head"><b>继续追问</b><span class="hint">追问可能包含个人信息，请确认后再发送</span></div>';
      h += '<div class="fu-scope hint">只基于本次解读，不重排盘、不执行投放动作</div>';
    } else {
      h += '<div class="fu-head"><b>继续追问</b><span class="hint">只基于本次诊断快照回答 · 不自动执行投放动作</span></div>';
    }
    h += '<div class="fu-list" data-fu-list="1">';
    if (chat.length) {
      chat.forEach(function (m) {
        var isUser = m.role === 'user';
        h += '<div class="fu-msg ' + (isUser ? 'user' : 'ai') + '">' +
          '<span class="fu-role">' + (isUser ? '你' : 'AI') + '</span>' +
          '<div class="fu-text">' + esc(m.content) + '</div></div>';
      });
    } else if (divination) {
      h += '<div class="fu-empty hint">还没有追问。可以问：这个结论的依据是什么、哪一点最不确定、下一步该关注什么。</div>';
    } else {
      h += '<div class="fu-empty hint">还没有追问。可以问：哪个数字异常、下一步先做什么、怎么验证效果。</div>';
    }
    h += '</div>';
    h += '<div class="fu-form">';
    h += '<textarea class="fu-input" data-fu-input="1" rows="2" maxlength="400" placeholder="输入追问（最多 400 字）· 回车发送，Shift+回车换行" aria-label="追问内容"></textarea>';
    var tip = divination ? '只基于本次解读回答，不重排盘' : '不自动执行任何投放动作';
    h += '<div class="fu-row"><span class="fu-tip hint">' + tip + '</span><span class="fu-count" data-fu-count="1">0/400</span>' +
      '<button type="button" class="btn sm blue" data-fu-send="1">发送</button></div>';
    h += '</div>';
    h += '<div class="fu-err" data-fu-err="1" role="alert" hidden></div></div>';
    return h;
  }

  function aiCardHTML(rec, module) {
    var status = aiStatusOf(rec);
    var narr = null;
    if (rec.ai && rec.ai.narrative) narr = rec.ai.narrative;
    // R16：只有 ok 且来源为 ai_validated 的模型叙事才渲染；旧 local_template / 无 narrative 一律不展示
    var narrOk = !!(status === 'ok' && narr && narr.source === 'ai_validated');
    var m = null;
    if (S.settings && S.settings.modules) m = S.settings.modules[module] || null;
    var enabled = !!(m && (m.enabled === true || m.enabled === 1));
    var msg = aiMessageOf(rec);
    function tail(s) {
      s = safeMsg(s) || AI_FAIL_DEFAULT;
      return /[。！？.!?]$/.test(s) ? s : s + '。';
    }
    var note = isLiuYao(rec)
      ? '卦名 / 本卦变卦 / 六亲六神 / 世应 / 月建日辰 / 空亡 / 动爻 / 用神倾向'
      : (isQiMen(rec)
        ? '局数 / 阴阳遁 / 值符值使 / 空亡马星 / 九宫'
        : '只读快照 / 规则诊断 / 规则发现');
    var hs = '';
    if (status === 'ok' && narrOk) {
      hs = '<div class="ai-card on">';
      hs += '<div class="ai-head"><span class="icon-box lime">开</span><div class="ai-h-main"><h4>AI 解读 <span class="pill green">开 · 已校验</span></h4><p class="hint">基于只读快照 · 仅辅助复盘，不自动执行投放动作</p></div></div>';
      hs += '<div class="ai-strip good">✓ 校验通过：解读以自然语言表达，无盘外字段。基于只读快照 · 仅辅助复盘，不自动执行投放动作。</div>';
      hs += narrativeHTML(narr);
    } else if (status === 'rejected') {
      var codes = aiRejectCodesOf(rec);
      var hint = aiRejectHintOf(codes);
      hs = '<div class="ai-card rejected">';
      hs += '<div class="ai-head"><span class="icon-box red">拒</span><div class="ai-h-main"><h4>AI 解读 <span class="pill red">未通过校验 · 未生成解读</span></h4><p class="hint">模型输出未通过校验，本次未生成解读</p></div></div>';
      hs += '<div class="ai-strip"><div class="ai-strip-reason">原因：' + esc(tail(msg || '模型输出未通过校验，本次未生成解读')) + '</div><div class="ai-strip-hint">' + esc(hint) + '</div></div>';
      if (codes.length) hs += '<p class="ai-rej-codes">校验码：' + codes.map(function (c) { return '<code>' + esc(c) + '</code>'; }).join(' ') + '</p>';
      if (enabled) hs += '<div class="ai-step"><button class="btn sm blue" data-ai-regen="1">重试 AI 解读</button></div>';
    } else if (status === 'failed' || status === 'ok' || status === 'local_fallback') {
      // 失败 / 旧 local_fallback / ok 但没有有效模型叙事：都按“未成功”展示，绝不渲染旧本地叙事
      var failMsg = tail(msg || '本次未生成解读，请重试。');
      hs = '<div class="ai-card failed">';
      hs += '<div class="ai-head"><span class="icon-box red">!</span><div class="ai-h-main"><h4>AI 解读 <span class="pill red">失败 · 未生成解读</span></h4><p class="hint">本次没有成功生成 AI 解读，盘面与规则仍然保留</p></div></div>';
      hs += '<div class="ai-strip">' + esc(failMsg) + '</div>';
      if (enabled) hs += '<div class="ai-step"><button class="btn sm blue" data-ai-regen="1">重试 AI 解读</button></div>';
    } else { // off
      hs = '<div class="ai-card off">';
      hs += '<div class="ai-head"><span class="icon-box ink">关</span><div class="ai-h-main"><h4>AI 解读 <span class="pill ink">关 · 未调用模型</span></h4><p class="hint">开关为关：只展示规则盘面与标签，不生成解读文本</p></div></div>';
      hs += '<div class="ai-strip">本屏内容 = 规则盘面 + 标签 + 规则发现，全部来自规则引擎；开关关闭时不向模型发送任何内容。</div>';
      hs += '<p class="ai-note">规则字段：' + esc(note) + '。</p>';
      if (enabled) hs += '<div class="ai-step"><button class="btn sm blue" data-ai-regen="1">生成 AI 解读（手动）</button></div>';
      else hs += '<p class="hint" style="margin:8px 0 0">需在「AI 设置」中开启对应模块开关后，才能请求 AI 解读。</p>';
    }
    // R17：追问只在 AI 状态 ok 且已校验时出现：plan/account（含直播诊断），或六爻/奇门（有效初读 + 模块开启）。
    hs += followupHTML(rec, module);
    hs += '<div class="ai-foot hint">未自动轮询 · 只在你手动点击或新出盘时顺带一次</div></div>';
    return hs;
  }

  // module: 'liuyao' | 'qimen' | 'plan' | 'account'
  // R12：直播诊断（S.room 有 room_id）走 account 模块，target 额外带 room_id/day/show_id/ctx_name。
  // 只有当前诊断账户与直播间 URL 里的 adv 一致（或 URL 未带 adv）时才附直播上下文，
  // 避免用户在诊断页手动换成别的账户后仍把旧直播间字段发出去。
  function roomTargetFor(adv) {
    var r = S.room;
    if (!r || !r.room_id) return {};
    if (r.adv && String(r.adv).replace(/^\s+|\s+$/g, '') !== String(adv == null ? '' : adv).replace(/^\s+|\s+$/g, '')) return {};
    var rid = String(r.room_id).replace(/^\s+|\s+$/g, '');
    // 19 位 room_id 同样不能进 Number（丢精度）；后端接受纯数字字符串。
    var t = { room_id: rid };
    if (r.day) t.day = String(r.day);
    if (r.show_id) t.show_id = String(r.show_id);
    if (r.name) t.ctx_name = String(r.name).slice(0, 60);
    return t;
  }

  function interpretPayload(module, rec) {
    rec = rec || {};
    if (module === 'liuyao' || module === 'qimen') {
      var aid = rec.id || rec.artifact_id || (rec.record && rec.record.id);
      if (!aid) return null;
      return { module: module, artifact_id: aid };
    }
    // 历史记录重试时优先用记录自带的 subject（同一账户/计划/直播间），旧调用（无 subject）再退回当前诊断上下文
    var subj = (rec.subject && typeof rec.subject === 'object') ? rec.subject : null;
    if (module === 'plan') {
      var pAdv = subj && subj.adv != null ? subj.adv : S.dg.adv;
      var pAd = subj && subj.ad_id != null ? subj.ad_id : S.dg.adId;
      return { module: 'plan', target: { adv: castCtxId(pAdv), ad_id: castCtxId(pAd) } };
    }
    if (module === 'account') {
      var aAdv = subj && subj.adv != null ? subj.adv : S.dg.adv;
      var target = { adv: castCtxId(aAdv) };
      var extra;
      if (subj) {
        extra = {};
        if (subj.room_id != null && subj.room_id !== '') extra.room_id = String(subj.room_id);
        if (subj.day) extra.day = String(subj.day);
        if (subj.show_id != null && subj.show_id !== '') extra.show_id = String(subj.show_id);
        if (subj.ctx_name) extra.ctx_name = String(subj.ctx_name).slice(0, 60);
      } else {
        extra = roomTargetFor(aAdv);
      }
      for (var k in extra) if (Object.prototype.hasOwnProperty.call(extra, k)) target[k] = extra[k];
      return { module: 'account', target: target };
    }
    return null;
  }

  var FU_ERR_TEXT = {
    ai_not_ready: '请先生成一次 AI 诊断再追问。',
    bad_request: '追问内容不合要求（最多 400 字，且不能为空），请修改后再发。',
    message_too_long: '追问内容最多 400 字，请精简后再发。',
    message_empty: '请先输入追问内容。',
    forbidden: '对应 AI 模块当前未开启，请先到「AI 设置」开启后再追问。',
    ai_disabled: '对应 AI 模块当前未开启，请先到「AI 设置」开启后再追问。',
    module_disabled: '对应 AI 模块当前未开启，请先到「AI 设置」开启后再追问。',
    not_found: '这条记录不存在或已删除，请刷新记录列表后再试。',
    unauthorized: '登录已失效，请重新登录后再试。',
    rate_limited: '追问太频繁，请稍后再试。',
    // R17：重试/重新生成初读后旧追问迟到，或追问回答未通过校验（服务端无中文 message 时的兜底）。
    ai_stale: '当前解读已更新或已有新的追问，请重新追问。',
    followup_rejected: '追问回答未通过校验，本次未显示，请换一种问法再试。'
  };

  function followupErrText(err) {
    var code = err && err.code ? String(err.code) : '';
    var raw = String(errText(err) || '').replace(/^\s+|\s+$/g, '');
    // 服务端已给可读中文原因时优先原样展示；通用/空文案再按错误码兜底。
    // R17：errText 对 5xx 无 message 会合成“服务暂时不可用…”，也应让位给 followup_rejected 等具体 code。
    var generic = !raw || raw === '未知错误' || /^(请求失败|服务返回异常|服务暂时不可用|网络|HTTP|http)/.test(raw);
    if (raw && !generic) return raw;
    if (code && FU_ERR_TEXT[code]) return FU_ERR_TEXT[code];
    return raw || '追问失败，请稍后再试';
  }

  function fuFocus(containerId, keepValue) {
    var box = $(containerId);
    if (!box) return;
    var inp = box.querySelector('[data-fu-input]');
    if (!inp) return;
    if (keepValue !== undefined) inp.value = keepValue;
    try { inp.focus(); } catch (e) { /* 忽略聚焦失败 */ }
  }

  // 追问成功后：只替换 AI 卡，保留外层盘面与滚动位置，并把聊天列表滚到底、焦点放回输入框。
  function renderFollowupIn(containerId, rec, module) {
    var box = $(containerId);
    if (!box) return;
    var fu = box.querySelector('[data-ai-followup]');
    if (!fu) return;
    var card = fu.parentNode;
    while (card && !(card.classList && card.classList.contains('ai-card'))) card = card.parentNode;
    if (!card || !card.parentNode) return;
    var tmp = document.createElement('div');
    tmp.innerHTML = aiCardHTML(rec, module);
    var fresh = tmp.firstChild;
    if (!fresh) return;
    card.parentNode.replaceChild(fresh, card);
    bindAiCard(containerId, rec, module);
    var nbox = $(containerId);
    var list = nbox && nbox.querySelector('[data-fu-list]');
    if (list) list.scrollTop = list.scrollHeight;
    fuFocus(containerId);
  }

  // R17：在当前位置追问成功时，如历史详情正开着同一条记录，也把详情里的 AI 卡刷到最新 chat（不抢焦点）。
  function refreshDetailAiCard(rec, exceptContainerId) {
    if (!S.rec || !S.rec.detail || !rec || !rec.id) return;
    var detail = S.rec.detail;
    if (!detail.id || String(detail.id) !== String(rec.id)) return;
    if (exceptContainerId === '#recDetailBoard') return;
    var dbox = $('#recDetailBoard');
    if (!dbox) return;
    var dmod = aiModuleKey(detail);
    var oldCard = dbox.querySelector('.ai-card');
    if (!oldCard || !oldCard.parentNode) return;
    var tmp = document.createElement('div');
    tmp.innerHTML = aiCardHTML(detail, dmod);
    var fresh = tmp.firstChild;
    if (!fresh) return;
    oldCard.parentNode.replaceChild(fresh, oldCard);
    bindAiCard('#recDetailBoard', detail, dmod);
  }

  function fuSetErr(containerId, msg) {
    var box = $(containerId);
    var el = box ? box.querySelector('[data-fu-err]') : null;
    if (!el) return;
    if (msg) { el.textContent = String(msg); el.hidden = false; }
    else { el.textContent = ''; el.hidden = true; }
  }

  function followupSend(containerId, rec, module) {
    var box = $(containerId);
    if (!box || !rec) return;
    if (box.__fuBusy) return;
    var inp = box.querySelector('[data-fu-input]');
    var btn = box.querySelector('[data-fu-send]');
    var message = inp ? String(inp.value == null ? '' : inp.value).replace(/\r\n?/g, '\n').replace(/^\s+|\s+$/g, '') : '';
    if (!message) { toast('请先输入追问内容', 'err'); fuSetErr(containerId, '请先输入追问内容'); if (inp) inp.focus(); return; }
    if (message.length > 400) {
      if (inp) inp.value = message.slice(0, 400);
      toast('追问内容最多 400 字，请精简后再发', 'err');
      fuSetErr(containerId, '追问内容最多 400 字，请精简后再发');
      if (inp) inp.focus();
      return;
    }
    if (!rec.id) { toast('缺少记录 ID，无法追问；请重新生成一次 AI 诊断', 'err'); fuSetErr(containerId, '缺少记录 ID，无法追问；请重新生成一次 AI 诊断'); return; }
    // R17：记录发送时的解读代次/ai/chat 引用；响应到达时任一已变（重试初读、另一条追问先落地、切到别的记录）
    // 都视为迟到旧响应：只提示错误，不覆盖新初读，也不把旧 chat 写回。
    var genAtSend = aiGenOf(rec);
    var aiAtSend = rec.ai || null;
    var chatAtSend = aiAtSend ? aiAtSend.chat : null;
    box.__fuBusy = true;
    if (inp) inp.disabled = true;
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spin"></span> 思考中…'; }
    api('/api/ai/followup', { method: 'POST', body: { record_id: String(rec.id), message: message } }).then(function (j) {
      box.__fuBusy = false;
      var liveBox = $(containerId);
      if (liveBox) liveBox.__fuBusy = false;
      var liveRec = containerRecord(containerId);
      var recChanged = !!(liveRec && rec.id && liveRec.id && String(liveRec.id) !== String(rec.id));
      var aiChanged = aiGenOf(rec) !== genAtSend || (rec.ai || null) !== aiAtSend || ((rec.ai ? rec.ai.chat : null) !== chatAtSend);
      if (recChanged || aiChanged) {
        var staleText = followupErrText({ code: 'ai_stale', status: 409 });
        if (!recChanged && liveBox) {
          // 同一条记录的新卡片：恢复输入框与按钮，保留用户刚输入的内容，但绝不写入旧回答。
          var sbtn = liveBox.querySelector('[data-fu-send]');
          var sinp = liveBox.querySelector('[data-fu-input]');
          if (sbtn) { sbtn.disabled = false; sbtn.textContent = '发送'; }
          if (sinp) { sinp.disabled = false; sinp.value = message; }
          fuFocus(containerId, message);
          fuSetErr(containerId, staleText);
        }
        toast(staleText, 'err');
        return;
      }
      // 同一条记录：以当前状态中的权威对象为准（详情重试后状态槽位可能已换成新对象），重绘时展示新初读。
      if (liveRec && liveRec !== rec && liveRec.id && String(liveRec.id) === String(rec.id)) rec = liveRec;
      rec.ai = rec.ai || {};
      var chat = j && Array.isArray(j.chat) ? j.chat : null;
      if (chat) rec.ai.chat = chat;
      else {
        if (!Array.isArray(rec.ai.chat)) rec.ai.chat = [];
        rec.ai.chat.push({ role: 'user', content: message });
        rec.ai.chat.push({ role: 'assistant', content: String((j && j.reply) || '') });
      }
      // 同步当前诊断记录里的 chat，切页签/重绘后不丢对话（后端已落库，刷新也能读回）。
      if (S.dg && S.dg.record && S.dg.record.id === rec.id) {
        S.dg.record.ai = S.dg.record.ai || {};
        S.dg.record.ai.chat = rec.ai.chat;
      }
      syncRecChat(rec, rec.ai.chat);
      bumpAiGen(rec);
      renderFollowupIn(containerId, rec, module);
      var nb = $(containerId);
      if (nb) nb.__fuBusy = false;
      refreshDetailAiCard(rec, containerId);
      toast('已收到回答', 'ok');
    }).catch(function (e) {
      box.__fuBusy = false;
      var liveBox = $(containerId);
      if (liveBox) liveBox.__fuBusy = false;
      // R17：失败时若当前已切到另一条记录，不要用旧追问的内容/错误覆盖新记录的输入框与卡片，只 toast 提示。
      var catchRec = containerRecord(containerId);
      if (catchRec && rec.id && catchRec.id && String(catchRec.id) !== String(rec.id)) {
        toast(followupErrText(e), 'err');
        return;
      }
      var nb = liveBox || box;
      var nbtn = nb.querySelector('[data-fu-send]');
      var ninp = nb.querySelector('[data-fu-input]');
      if (nbtn) { nbtn.disabled = false; nbtn.textContent = '发送'; }
      if (ninp) { ninp.disabled = false; ninp.value = message; }
      fuFocus(containerId, message);
      fuSetErr(containerId, followupErrText(e));
      toast(followupErrText(e), 'err');
    });
  }

  function bindAiCard(containerId, rec, module, targetContainerId) {
    var box = $(containerId);
    if (!box) return;
    var regenBtn = box.querySelector('[data-ai-regen]');
    if (regenBtn) {
      regenBtn.addEventListener('click', function () {
        interpret(module, rec, targetContainerId || containerId);
      });
    }
    var fu = box.querySelector('[data-ai-followup]');
    if (!fu) return;
    var inp = fu.querySelector('[data-fu-input]');
    var send = fu.querySelector('[data-fu-send]');
    var count = fu.querySelector('[data-fu-count]');
    var list = fu.querySelector('[data-fu-list]');
    if (list) list.scrollTop = list.scrollHeight;
    function syncCount() {
      if (!inp) return;
      if (inp.value.length > 400) inp.value = inp.value.slice(0, 400);
      if (count) count.textContent = inp.value.length + '/400';
    }
    if (inp) {
      inp.addEventListener('input', syncCount);
      inp.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
          e.preventDefault();
          followupSend(containerId, rec, module);
        }
      });
      syncCount();
    }
    if (send) {
      send.addEventListener('click', function () {
        followupSend(containerId, rec, module);
      });
    }
  }

  // 新出盘时：模块开启且 auto 才顺带一次（契约 §5.1）
  function maybeAutoAI(module, payload, containerId) {
    if (!S.settings || !S.settings.modules) return;
    var m = S.settings.modules[module];
    if (!(m && (m.enabled === true || m.enabled === 1))) return;
    if (!(m.auto === true || m.auto === 1)) return;
    // R17 热修：只认本次模块对应的记录，不能用另一个模块遗留的 ok 记录跳过自动解读。
    // 若调用方带了新记录 id，还要确认不是同模块上一次的旧记录。
    var rec = module === 'liuyao'
      ? (S.ly && S.ly.record)
      : (module === 'qimen' ? (S.qm && S.qm.record) : (S.dg && S.dg.record));
    var wantId = payload && payload.artifact_id != null ? String(payload.artifact_id) : '';
    if (rec && (!wantId || String(rec.id || '') === wantId) && aiStatusOf(rec) === 'ok') return;
    interpret(module, payload, containerId);
  }

  function interpret(module, rec, containerId) {
    var payload = interpretPayload(module, rec);
    if (!payload) { toast('缺少诊断参数', 'err'); return; }
    var box = $(containerId);
    var btn = box ? box.querySelector('[data-ai-regen]') : null;
    if (!btn) {
      var ab = aiBoxIdFor(containerId);
      if (ab) btn = $(ab) ? $(ab).querySelector('[data-ai-regen]') : null;
    }
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spin"></span> 生成中…'; }
    api('/api/ai/interpret', { method: 'POST', body: payload }).then(function (j) {
      var upd;
      if (j && j.record) upd = j.record;
      else if (j && j.record_id && rec && typeof rec === 'object') upd = rec;
      if (!upd) throw { code: 'invalid', message: '解读接口返回异常' };
      // R16：以本次响应为准，旧的 narrative / message / fallback_reason 全部丢弃，失败时不再残留旧本地内容
      var resAi = (j && j.ai && typeof j.ai === 'object') ? j.ai : null;
      if (resAi) upd.ai = resAi;
      // R17：六爻/奇门重试或重新生成初读后，追问历史以本次响应为准：响应带 chat 用之，未带则显式清空；
      // 失败/拒收同样丢弃旧 chat，避免旧追问挂在新初读上。plan/account 维持原逻辑（响应可能无 ai，旧 chat 保留）。
      var updKind = String(upd.kind || (upd.artifact && upd.artifact.kind) || '');
      if (updKind === 'liuyao' || updKind === 'qimen') {
        upd.ai = upd.ai || {};
        upd.ai.chat = (resAi && Array.isArray(resAi.chat)) ? resAi.chat : [];
      }
      if (upd.ai && typeof upd.ai === 'object') {
        if (upd.ai.status === 'local_fallback') upd.ai.status = 'failed';
        var st = upd.ai.status || (j && j.ai_status) || upd.ai_status || 'off';
        if (st === 'local_fallback') st = 'failed';
        upd.ai_status = st;
      } else if (j && j.ai_status) {
        upd.ai_status = j.ai_status === 'local_fallback' ? 'failed' : j.ai_status;
      }
      // 历史详情重试：把响应合并回原记录对象，保证详情闭包（再次重试 / 导出 PNG）看到最新状态
      if (rec && typeof rec === 'object' && rec !== upd && rec.artifact) {
        for (var rk in upd) if (Object.prototype.hasOwnProperty.call(upd, rk)) rec[rk] = upd[rk];
        upd = rec;
      }
      // R17：初读成功/失败落地即推进代次；在途追问响应（旧代次）到达时只提示 ai_stale，不覆盖新初读。
      bumpAiGen(upd);
      var rid = upd.id ? String(upd.id) : '';
      if (containerId === '#lyResult' && isLiuYao(upd)) S.ly.record = upd;
      if (containerId === '#qmResult' && isQiMen(upd)) S.qm.record = upd;
      if (containerId === '#diagResult') S.dg.record = upd;
      if (containerId === '#recDetailBoard' && rid) {
        var slots = [['ly', isLiuYao(upd)], ['qm', isQiMen(upd)], ['dg', !isLiuYao(upd) && !isQiMen(upd)]];
        for (var si = 0; si < slots.length; si++) {
          if (!slots[si][1]) continue;
          var curRec = S[slots[si][0]] && S[slots[si][0]].record;
          if (!curRec || (curRec.id && String(curRec.id) === rid)) S[slots[si][0]].record = upd;
        }
      }
      if (containerId === '#recDetailBoard') {
        if (S.rec) S.rec.detail = upd;
        // 历史详情只替换 AI 卡，保留盘面与右侧操作区
        var dbox = $(containerId);
        var oldCard = dbox ? dbox.querySelector('.ai-card') : null;
        if (oldCard && oldCard.parentNode) {
          var tmp = document.createElement('div');
          tmp.innerHTML = aiCardHTML(upd, module);
          var fresh = tmp.firstChild;
          if (fresh) {
            oldCard.parentNode.replaceChild(fresh, oldCard);
            bindAiCard(containerId, upd, module);
          }
        } else {
          renderCommon(containerId, upd, kindLabel(upd), module);
        }
      } else {
        renderCommon(containerId, upd, kindLabel(upd), module);
      }
      // 只有真正拿到校验通过的模型叙事才算成功；失败/拒收明确报错，绝不提示“AI 解读完成”
      var stNow = aiStatusOf(upd);
      if (stNow === 'ok' && aiNarrOk(upd)) {
        toast('AI 解读完成', 'ok');
      } else if (stNow === 'rejected') {
        toast('AI 解读未通过校验，本次未生成解读', 'err');
      } else {
        var failMsg = aiMessageOf(upd);
        toast(failMsg ? ('AI 解读未成功：' + failMsg) : 'AI 解读未成功，本次未生成解读', 'err');
      }
    }).catch(function (e) {
      // 结果卡会整块重绘，按钮需按当前 DOM 重新查找
      var ab2 = aiBoxIdFor(containerId);
      var rb = ab2 ? ($(ab2) ? $(ab2).querySelector('[data-ai-regen]') : null) : (box ? box.querySelector('[data-ai-regen]') : null);
      if (rb) { rb.disabled = false; rb.textContent = '重试 AI 解读'; }
      maybeServiceBar(e);
      toast(errText(e), 'err');
    });
  }

  /* ============================ 六爻结果渲染 ============================ */

  function renderLyResult(rec) {
    renderCommon('#lyResult', rec, '六爻', 'liuyao');
    syncLyHead();
  }

  /* ============================ 奇门 ============================ */

  function qmCast() {
    if (S.qm.busy) return;
    var q = $('#qmQ').value.trim();
    if (!q) { toast('请先填写问什么事', 'err'); $('#qmQ').focus(); return; }
    S.qm.busy = true;
    $('#qmGo').disabled = true;
    // R16：定局法三选一；控件缺失/空值（旧 HTML 缓存）安全回退默认拆补法。
    var methodEl = $('#qmMethod');
    var juMethod = methodEl && methodEl.value ? String(methodEl.value).replace(/^\s+|\s+$/g, '') : '';
    if (!juMethod) juMethod = 'chai_bu';
    var body = castPostBody({ question: q, ju_method: juMethod });
    var dt = $('#qmDT').value;
    if (dt) body.local_datetime = dt;
    api('/api/divination/qimen', { method: 'POST', body: body }).then(function (j) {
      S.qm.busy = false;
      $('#qmGo').disabled = false;
      var rec = j && (j.record || j.data || j);
      if (!rec || !rec.artifact) throw { code: 'invalid', message: '起局接口返回异常' };
      rec.ai_status = rec.ai_status || (rec.ai && rec.ai.status) || 'off';
      S.qm.record = rec;
      renderCommon('#qmResult', rec, '奇门', 'qimen');
      var qmGrid = $('#qmGrid');
      if (qmGrid) qmGrid.classList.add('has-result');
      maybeAutoAI('qimen', { module: 'qimen', artifact_id: rec.id }, '#qmResult');
      toast('奇门盘已生成', 'ok');
    }).catch(function (e) {
      S.qm.busy = false;
      $('#qmGo').disabled = false;
      maybeServiceBar(e);
      toast(errText(e), 'err');
    });
  }

  /* ============================ 计划 / 账户诊断 ============================ */

  function dgCast() {
    if (S.dg.busy) return;
    var adv = $('#diagAdv').value.trim();
    if (!adv) { toast('请填写商家 ID（adv）', 'err'); $('#diagAdv').focus(); return; }
    S.dg.adv = adv;
    S.dg.adId = $('#diagAdId').value.trim();
    var target = (S.dg.type === 'plan')
      ? { adv: castCtxId(adv), ad_id: castCtxId(S.dg.adId) }
      : { adv: castCtxId(adv) };
    if (S.dg.type !== 'plan') {
      var extra = roomTargetFor(adv);
      for (var rk in extra) if (Object.prototype.hasOwnProperty.call(extra, rk)) target[rk] = extra[rk];
    }
    if (S.dg.type === 'plan' && !S.dg.adId) { toast('计划诊断需要计划 ID（ad_id）', 'err'); $('#diagAdId').focus(); return; }
    S.dg.busy = true;
    $('#diagGo').disabled = true;
    $('#diagGo').innerHTML = '<span class="spin"></span> 诊断中…';
    api('/api/ai/interpret', { method: 'POST', body: { module: S.dg.type, target: target } }).then(function (j) {
      S.dg.busy = false;
      $('#diagGo').disabled = false;
      $('#diagGo').textContent = '开始诊断';
      var rec = j && (j.record || j.data || j);
      // 防御：plan/account 关闭时服务端可能不建记录（record_id 为 null 且无 record）
      if (!rec || !rec.artifact) {
        var offSt = (j && (j.ai_status || (j.ai && j.ai.status))) || 'off';
        renderDiagClosed(offSt, j && (j.ai || null));
        return;
      }
      rec.ai_status = rec.ai_status || (rec.ai && rec.ai.status) || 'off';
      S.dg.record = rec;
      renderCommon('#diagResult', rec, kindLabel(rec), S.dg.type);
      if (S.embed && (S.embed.on || S.embed.modal)) embedSay('诊断完成 · AI 状态：' + aiStatusOf(rec));
      toast('诊断完成', 'ok');
    }).catch(function (e) {
      S.dg.busy = false;
      $('#diagGo').disabled = false;
      $('#diagGo').textContent = '开始诊断';
      maybeServiceBar(e);
      // 数据不可用等业务错误直接在结果区展示，而不是只弹 toast
      renderDiagError(e);
    });
  }

  // plan/account 未开启（不调用模型、不建记录）时的占位结果
  function renderDiagClosed(status, ai) {
    var box = $('#diagResult');
    box.hidden = false;
    var msg = aiMessageOf({ ai: ai || {} });
    var isRoom = !!(S.room && S.room.room_id);
    var label = isRoom ? '直播诊断' : (S.dg.type === 'plan' ? '计划诊断' : '账户诊断');
    var swHint = isRoom
      ? '直播诊断复用「账户诊断」模块开关（不新增独立模块）；开启后再次诊断会自动带上规则解读 + AI 解读。'
      : '可在「AI 设置」页开启对应模块（开关默认关闭）；开启后再次诊断会自动带上规则解读 + AI 解读。';
    box.innerHTML =
      '<div class="card dark">' +
      '<div class="sec-head"><strong>AI 诊断未开启</strong>' +
      '<span class="pill smoke">开关：' + esc(status || 'off') + '</span></div>' +
      '<div class="info-box">' +
      '<p>「' + esc(label) + '」模块当前未开启，未调用模型、未生成记录。</p>' +
      (msg ? '<p>' + esc(msg) + '</p>' : '') +
      '<p>' + esc(swHint) + '</p>' +
      '</div>' +
      '<button class="btn lime sm" data-goto-settings="1">去 AI 设置开启</button>' +
      '</div>';
    var btn = box.querySelector('[data-goto-settings]');
    if (btn) btn.addEventListener('click', function () { switchTab('settings'); });
    if (S.embed && (S.embed.on || S.embed.modal)) embedSay('未调用模型：' + (msg || '模块未开启或未配置'));
  }

  // 诊断接口业务错误（如 409 data_unavailable）的结果区展示
  function renderDiagError(e) {
    var box = $('#diagResult');
    box.hidden = false;
    box.innerHTML =
      '<div class="card dark">' +
      '<div class="sec-head"><strong>诊断未完成</strong><span class="pill red">错误</span></div>' +
      '<div class="info-box"><p>' + esc(errText(e)) + '</p>' +
      (e && e.code ? '<p class="hint">错误码：' + esc(e.code) + '</p>' : '') +
      '</div>' +
      '<button class="btn lime sm" data-goto-again="1">重试</button>' +
      '</div>';
    var btn = box.querySelector('[data-goto-again]');
    if (btn) btn.addEventListener('click', function () { dgCast(); });
    if (S.embed && (S.embed.on || S.embed.modal)) embedSay('诊断未完成：' + errText(e));
    toast(errText(e), 'err');
  }

  /* ============================ 记录列表 / 详情 ============================ */

  function recLoad(reset) {
    if (S.rec.listBusy) return;
    S.rec.listBusy = true;
    var list = $('#recList');
    if (reset) { S.rec.list = []; S.rec.offset = 0; S.rec.sel = {}; }
    list.innerHTML = '<div class="rec-empty">加载中…</div>';
    var url = '/api/ai/history';
    var params = [];
    var kind = S.rec.kind;
    // 防御：kind=all 不传；其余传 kind
    if (kind && kind !== 'all') params.push('kind=' + encodeURIComponent(kind));
    if (S.rec.offset) params.push('offset=' + S.rec.offset);
    params.push('limit=100');
    if (params.length) url += '?' + params.join('&');

    api(url).then(function (j) {
      S.rec.listBusy = false;
      var arr = Array.isArray(j) ? j : (j && (j.records || j.items || j.list || j.data)) || [];
      S.rec.hasMore = !!(j && (j.has_more || j.next));
      if (reset || S.rec.offset === 0) S.rec.list = arr;
      else S.rec.list = S.rec.list.concat(arr);
      S.rec.offset = S.rec.list.length;
      $('#recMore').hidden = !S.rec.hasMore;
      recRenderList();
    }).catch(function (e) {
      S.rec.listBusy = false;
      list.innerHTML = '<div class="rec-empty">' + esc(errText(e)) + '</div>';
      maybeServiceBar(e);
    });
  }

  function recRow(rec) {
    var kind = String(rec.kind || '');
    var art = rec.artifact || {};
    var disp = art.display || {};
    var title = rec.title || pick(disp, ['title'], '');
    var tone = rec.tone_label || pick(disp, ['tone_label'], '');
    var question = rec.question || '';
    var aiSt = aiStatusOf(rec);
    var kindColor = kind === 'liuyao' ? 'lime' : kind === 'qimen' ? 'violet' : kind === 'plan' ? 'blue' : kind === 'account' ? 'cyan' : 'ink';
    var aiText = aiSt === 'ok' ? '· 已校验' : aiSt === 'rejected' ? '· 未通过校验' : aiSt === 'failed' ? '· 失败' : '· 关闭';

    // 撤权占位（契约：只返回 {id, scope_revoked, created_at}）
    if (rec.scope_revoked) {
      return '<div class="rec-row" style="opacity:.55;cursor:not-allowed"><span class="rec-bar" style="background:#cbd6e4"></span>' +
        '<div class="rec-main"><div class="rec-q">该记录对你已不可见（权限已收回）</div></div>' +
        '<span class="rec-right"><span class="pill ink">占位</span></span></div>';
    }
    var check = S.rec.manage ? '<input type="checkbox" class="rec-ck" data-id="' + esc(rec.id) + '" ' + (S.rec.sel[rec.id] ? 'checked' : '') + '>' : '';
    // R9：带起卦上下文的六爻/奇门记录显示归属标签（subject 由服务端按 scope 过滤后才返回；
    // 不展示 uid，也不改变列表/详情的可见范围，只做文案展示）。
    var subj = (rec.subject && typeof rec.subject === 'object') ? rec.subject : null;
    var ctxBadge = '';
    if (subj && (kind === 'liuyao' || kind === 'qimen') && subj.adv != null) {
      ctxBadge = '<span class="rec-ctx" title="起卦时带入的计划/账户上下文">' +
        (subj.ad_id != null ? '计划 ' + esc(subj.ad_id) + ' · ' : '') +
        '账户 ' + esc(subj.adv) + '</span>';
    }
    // R15：诊断类记录（计划/账户/直播）也展示归属上下文，便于在历史里辨认；
    // 用独立的 .rec-context 类，保持旧 .rec-ctx（仅起卦记录）行为不变。
    var ctxDiag = recContextText(rec);
    if (!ctxBadge && ctxDiag) {
      ctxBadge = '<span class="rec-context" title="诊断时的账户/计划/直播间上下文">' + esc(ctxDiag) + '</span>';
    }
    return '<div class="rec-row" data-id="' + esc(rec.id) + '" data-open="1">' +
      '<span class="rec-bar" style="background:' + (kind === 'liuyao' ? '#d7f24a' : kind === 'qimen' ? '#6554e0' : kind === 'plan' ? '#2f6fed' : kind === 'account' ? '#198f8b' : '#95a2b5') + '"></span>' +
      check +
      '<span class="rec-date">' + esc(fmtTime(rec.created_at)) + '</span>' +
      '<div class="rec-main"><div class="rec-q">' + esc(title || question || '（无标题）') + '</div>' + ctxBadge +
      '<div class="rec-t">' + esc(question) + '</div></div>' +
      '<div class="rec-right"><span class="pill ' + kindColor + '">' + esc(kindLabel(rec)) + '</span>' +
      chipForTone(tone) + '<span class="pill ink">' + esc(kindLabel(rec) === '记录' ? '' : aiText) + '</span>' +
      '<span class="chev">›</span></div></div>';
  }

  // R15：历史记录的上下文文案（直播标题/直播间 ID/日期/计划/账户），只读展示，不放宽可见范围。
  function recContextText(rec) {
    if (!rec) return '';
    var kind = String(rec.kind || '');
    var art = rec.artifact || {};
    var subj = (rec.subject && typeof rec.subject === 'object') ? rec.subject
      : ((art.subject && typeof art.subject === 'object') ? art.subject : null);
    if (!subj) return '';
    if ((kind === 'liuyao' || kind === 'qimen') && subj.adv != null) {
      return (subj.ad_id != null ? '计划 ' + subj.ad_id + ' · ' : '') + '账户 ' + subj.adv;
    }
    if (kind === 'liuyao' || kind === 'qimen') return '';
    var bits = [];
    if (subj.ctx_name) {
      bits.push(String(subj.ctx_name));
      if (subj.room_id != null && subj.room_id !== '') bits.push('直播间 ' + subj.room_id);
    } else if (subj.room_id != null && subj.room_id !== '') {
      bits.push('直播间 ' + subj.room_id);
    }
    if (subj.day) bits.push(String(subj.day));
    if (subj.ad_id != null && subj.ad_id !== '') bits.push('计划 ' + subj.ad_id);
    if (subj.adv != null && subj.adv !== '') bits.push('账户 ' + subj.adv);
    if (!bits.length && subj.module) bits.push('来源 ' + subj.module);
    return bits.join(' · ');
  }

  // R15：历史搜索文本 = 标题/问事/类型/倾向/上下文 + AI 摘要，不包含原始 HTML/证据原文。
  function recSearchText(rec) {
    if (!rec) return '';
    var art = rec.artifact || {};
    var disp = art.display || {};
    var title = rec.title || pick(disp, ['title'], '');
    var toneL = rec.tone_label || pick(disp, ['tone_label'], '');
    var bits = [title, rec.question || '', kindLabel(rec), toneL, recContextText(rec)];
    var narr = rec.ai && rec.ai.narrative;
    if (narr && typeof narr === 'object') {
      bits.push(typeof narr.summary === 'string' ? narr.summary : '');
      (Array.isArray(narr.observations) ? narr.observations : []).forEach(function (o) {
        var t = typeof o === 'string' ? o : pick(o || {}, ['text', 'desc'], '');
        if (t) bits.push(String(t));
      });
      narrItems(narr.tips).forEach(function (s) { bits.push(s); });
    } else if (typeof narr === 'string') {
      bits.push(narr);
    }
    var subj = (rec.subject && typeof rec.subject === 'object') ? rec.subject : null;
    if (subj) {
      ['ctx_name', 'room_id', 'day', 'show_id', 'ad_id', 'adv'].forEach(function (k) {
        if (subj[k] != null && subj[k] !== '') bits.push(String(subj[k]));
      });
    }
    return bits.filter(function (s) { return s != null && s !== ''; }).join(' ').toLowerCase();
  }

  function recRenderList() {
    var list = $('#recList');
    var q = S.rec.q.trim().toLowerCase();
    var tone = S.rec.tone;
    var days = S.rec.days;
    var cutoff = null;
    if (days) {
      cutoff = Date.now() - Number(days) * 86400000;
    }
    var rows = S.rec.list.filter(function (r) {
      var art = r.artifact || {};
      var disp = art.display || {};
      var toneL = r.tone_label || pick(disp, ['tone_label'], '');
      if (q && recSearchText(r).indexOf(q) < 0) return false;
      if (tone) {
        if (/有利|bullish/i.test(tone)) { if (!/偏有利|有利/i.test(String(toneL))) return false; }
        else if (/谨慎|cautious|重点/i.test(tone)) { if (!/重点|谨慎/i.test(String(toneL))) return false; }
        else { if (!/中性|neutral/i.test(String(toneL))) return false; }
      }
      if (cutoff) {
        var t = new Date(r.created_at).getTime();
        if (!isNaN(t) && t < cutoff) return false;
      }
      return true;
    });
    if (!rows.length) {
      list.innerHTML = '<div class="rec-empty">暂无记录' + (S.rec.list.length ? '（当前筛选无匹配）' : '') + '</div>';
      return;
    }
    list.innerHTML = '<div class="rec-count hint">匹配 ' + rows.length + ' 条' + (S.rec.list.length !== rows.length ? ' / 共 ' + S.rec.list.length + ' 条' : '') + ' · 点击任一记录查看盘面与 AI 解读</div>' + rows.map(recRow).join('');
    // 绑定
    $$('.rec-row[data-open]', list).forEach(function (row) {
      row.addEventListener('click', function (e) {
        if (e.target.tagName === 'INPUT' && e.target.type === 'checkbox') return;
        recOpen(row.getAttribute('data-id'));
      });
    });
    $$('.rec-ck', list).forEach(function (ck) {
      ck.addEventListener('change', function () {
        var id = ck.getAttribute('data-id');
        if (ck.checked) S.rec.sel[id] = true;
        else delete S.rec.sel[id];
        recSelRefresh();
      });
    });
    $('#recSelCount').textContent = recSelSize();
  }

  function recSelSize() { var n = 0; for (var k in S.rec.sel) if (S.rec.sel[k]) n++; return n; }
  function recSelRefresh() {
    $('#recSelCount').textContent = recSelSize();
  }

  function recOpen(id) {
    if (S.rec.detailBusy) return;
    S.rec.detailBusy = true;
    $('#recDetail').innerHTML = '<div class="card p-lg"><div class="rec-empty">加载中…</div></div>';
    $('#recDetail').hidden = false;
    api('/api/ai/history/' + encodeURIComponent(id)).then(function (j) {
      S.rec.detailBusy = false;
      var rec = j && (j.record || j.data || j);
      if (!rec || !rec.artifact) throw { code: 'invalid', message: '详情接口返回异常' };
      rec.ai_status = rec.ai_status || (rec.ai && rec.ai.status) || 'off';
      var box = $('#recDetail');
      var mod = aiModuleKey(rec);
      var h = '';
      h += '<div class="detail-grid"><div class="result-wrap" id="recDetailBoard">' +
        commonHead(rec, kindLabel(rec)) +
        (isLiuYao(rec) ? renderLuyaoBody(rec) : isQiMen(rec) ? renderQimenBody(rec) : '') +
        renderSections(rec.artifact.display || {}, { skipRe: OLD_RESULT_SKIP_RE }) +
        evidenceHTML(rec.artifact || rec) +
        aiCardHTML(rec, mod) +
        '</div><div class="detail-side"><div class="card p-lg"><p class="d-label" style="color:var(--ink2)">操作</p>' +
        '<div class="detail-actions">' +
        '<button class="btn lime sm" data-exp="1">导出复盘长图 PNG</button>' +
        '<button class="btn danger sm" data-del="1">删除这条记录</button>' +
        '</div></div></div></div>';
      box.innerHTML = h;
      var exp = box.querySelector('[data-exp]');
      if (exp) exp.addEventListener('click', function () { recExport([rec]); });
      var del = box.querySelector('[data-del]');
      if (del) del.addEventListener('click', function () { recDelete([rec.id]); });
      bindAiCard('#recDetailBoard', rec, mod);
      if (S.rec) S.rec.detail = rec;
      bindEvidence();
    }).catch(function (e) {
      S.rec.detailBusy = false;
      $('#recDetail').innerHTML = '<div class="card p-lg"><div class="rec-empty">' + esc(errText(e)) + '</div></div>';
      maybeServiceBar(e);
    });
  }

  function recDelete(ids) {
    if (!ids || !ids.length) return;
    confirmModal('删除确认',
      '<p>将删除 <strong>' + ids.length + ' 条</strong>起卦 / 诊断记录。</p>' +
      '<div class="warn-box">删除后无法恢复；已导出 / 已转发的图片不受影响，但也无法撤回。</div>' +
      '<div class="info-box">不会删除任何计划、账户数据、AI 配置或投放历史。</div>',
      '确认删除', true).then(function (ok) {
      if (!ok) return;
      api('/api/ai/history/delete', { method: 'POST', body: { ids: ids } }).then(function () {
        toast('已删除 ' + ids.length + ' 条记录', 'ok');
        S.rec.detail = null;
        $('#recDetail').hidden = true;
        recLoad(true);
      }).catch(function (e) {
        maybeServiceBar(e);
        toast(errText(e), 'err');
      });
    });
  }

  function recExport(records) {
    var list = records.filter(Boolean);
    if (!list.length) return;
    confirmModal('导出长图确认',
      '<p>将导出 <strong>' + list.length + '</strong> 张复盘长图（PNG）。</p>' +
      '<ul><li>内容固定：类型 / 问事 / 时间 / 倾向 / 规则盘面</li>' +
      '<li>AI 文案仅在校验通过（AI 解读 · 开）时进入图片</li>' +
      '<li>图片自带固定免责声明，不包含 Key、uid、ID 与原始模型返回</li></ul>' +
      '<div class="warn-box">图片在浏览器本地生成，不上传服务器；但 <strong>导出后转发即无法撤回</strong>，请自行斟酌。</div>',
      '导出 PNG').then(function (ok) {
      if (!ok) return;
      (async function () {
        for (var i = 0; i < list.length; i++) {
          try { await drawCardPNG(list[i]); } catch (e) { toast('导出第 ' + (i + 1) + ' 张失败', 'err'); }
          if (i < list.length - 1) await new Promise(function (r) { setTimeout(r, 350); });
        }
      })();
    });
  }

  /* ============================ Canvas 导出 ============================ */

  function drawCardPNG(rec) {
    if (!rec) return Promise.reject(new Error('no record'));
    return new Promise(function (resolve, reject) {
      var W = 1280, H = 1560;
      var canvas = document.createElement('canvas');
      canvas.width = W; canvas.height = H;
      var ctx = canvas.getContext('2d');
      if (!ctx) { reject(new Error('no canvas')); return; }
      ctx.scale(1, 1);

      var art = rec.artifact || {};
      var disp = art.display || {};
      var kind = String(rec.kind || art.kind || '');
      var kindCn = isRoomRecord(rec) ? '直播诊断' : kind === 'liuyao' ? '六爻' : kind === 'qimen' ? '奇门' : kind === 'plan' ? '计划诊断' : kind === 'account' ? '账户诊断' : '记录';
      var title = rec.title || pick(disp, ['title'], '') || '复盘';
      var tone = rec.tone_label || pick(disp, ['tone_label'], '');
      var question = rec.question || '';
      var aiStatus = aiStatusOf(rec);
      var narr = (rec.ai && rec.ai.narrative) || null;
      var aiOk = aiStatus === 'ok' && aiNarrOk(rec);

      // 背景
      var g = ctx.createLinearGradient(0, 0, W, H);
      g.addColorStop(0, '#131f32');
      g.addColorStop(1, '#0c1523');
      ctx.fillStyle = g;
      ctx.fillRect(0, 0, W, H);
      // 顶部品牌条
      ctx.fillStyle = '#d7f24a';
      ctx.font = 'bold 40px ' + cvFont();
      ctx.fillText('油墩子助手 · AI 工作台', 64, 84);
      ctx.fillStyle = '#7a8da6';
      ctx.font = '24px ' + cvFont();
      ctx.fillText('复盘长图 · 仅供内部娱乐参考', 64, 124);

      var y = 180;
      var x = 64, maxW = W - 128;
      // 类型徽标 + 倾向
      var pillX = drawPill(ctx, kindCn, '#d7f24a', '#16202f', 64, y - 8);
      if (tone) drawPill(ctx, tone, tone.match(/有利/) ? '#e1f5ea' : tone.match(/重点|谨慎/) ? '#fcf0df' : '#eef1f6',
        tone.match(/有利/) ? '#168a5c' : tone.match(/重点|谨慎/) ? '#b26a18' : '#45566f', pillX, y - 8);

      // 徽标本身高 56px；标题另起一行，避免压在徽标上。
      y += 120;
      ctx.fillStyle = '#f3f7fc';
      ctx.font = 'bold 52px ' + cvFont();
      y = wrapText(ctx, title, x, y, maxW, 56);
      if (question) { ctx.fillStyle = '#c8d4e4'; ctx.font = '28px ' + cvFont(); y = wrapText(ctx, '问事：' + question, x, y, maxW, 40); }
      // 时间
      ctx.fillStyle = '#7a8da6';
      ctx.font = '24px ' + cvFont();
      y = wrapText(ctx, fmtTime(rec.created_at), x, y, maxW, 34);
      y += 26;

      // R12：PNG 不再绘制“证据”列表与证据编号；旧记录里多出来的证据字段直接忽略。
      // AI 文案（仅 ok）
      if (aiOk && narr) {
        ctx.strokeStyle = '#2b3e58';
        ctx.lineWidth = 2;
        roundedRect(ctx, x - 8, y - 12, maxW + 16, Math.min(H - y - 260, 500), 18);
        ctx.stroke();
        ctx.fillStyle = '#168a5c';
        ctx.font = 'bold 26px ' + cvFont();
        y += 20;
        y = wrapText(ctx, 'AI 解读（已通过校验）', x, y, maxW, 36);
        ctx.fillStyle = '#e1f5ea';
        ctx.font = '25px ' + cvFont();
        if (narr.summary) y = wrapText(ctx, narr.summary, x, y, maxW, 36);
        var obs = narr.observations;
        if (Array.isArray(obs)) {
          obs.slice(0, 5).forEach(function (o) {
            if (y > H - 320) return;
            var t = typeof o === 'string' ? o : pick(o, ['text', 'desc'], '');
            y = wrapText(ctx, '· ' + t, x, y, maxW, 34);
          });
        }
        y += 26;
      } else {
        ctx.fillStyle = '#7a8da6';
        ctx.font = '24px ' + cvFont();
        y = wrapText(ctx, '本图不含 AI 文案（AI 解读未开启 / 未通过校验），展示规则盘面。', x, y, maxW, 32);
        y += 20;
      }

      // 免责
      var fy = H - 190;
      ctx.strokeStyle = '#2b3e58';
      ctx.lineWidth = 2;
      ctx.beginPath(); ctx.moveTo(x - 8, fy - 8); ctx.lineTo(x + maxW + 8, fy - 8); ctx.stroke();
      ctx.fillStyle = '#7a8da6';
      ctx.font = '22px ' + cvFont();
      var fy2 = wrapText(ctx, '免责声明：仅供内部娱乐参考，不构成投放建议；AI 仅作翻译式辅助文案，不编造吉凶、不自动执行任何投放动作。', x, fy + 14, maxW, 30);
      wrapText(ctx, '生成时间：' + fmtTime(new Date().toISOString()) + ' · 油墩子助手', x, fy2 + 8, maxW, 30);

      canvas.toBlob(function (blob) {
        if (!blob) { reject(new Error('toBlob failed')); return; }
        var a = document.createElement('a');
        var d = new Date();
        function p(n) { return (n < 10 ? '0' : '') + n; }
        var fn = '油墩子复盘_' + kindCn + '_' + d.getFullYear() + p(d.getMonth() + 1) + p(d.getDate()) + '.png';
        var url = URL.createObjectURL(blob);
        a.href = url; a.download = fn;
        document.body.appendChild(a); a.click();
        setTimeout(function () { document.body.removeChild(a); URL.revokeObjectURL(url); }, 400);
        resolve();
      }, 'image/png');
    });
  }

  function cvFont() { return '"PingFang SC","Microsoft YaHei",sans-serif'; }

  function drawPill(ctx, text, bg, fg, x, y) {
    ctx.font = 'bold 26px ' + cvFont();
    var w = ctx.measureText(text).width + 34;
    var pad = 2;
    roundedRect(ctx, x - pad, y, w + pad, 56, 28);
    ctx.fillStyle = bg;
    ctx.fill();
    ctx.fillStyle = fg;
    ctx.fillText(text, x + 17, y + 38);
    return x + w + 26;
  }

  function roundedRect(ctx, x, y, w, h, r) {
    r = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function wrapText(ctx, text, x, y, maxW, lineH) {
    var chars = String(text).split('');
    var line = '', fontStyle = ctx.font;
    var m = ctx.measureText.bind(ctx);
    for (var i = 0; i < chars.length; i++) {
      if (m(line).width > maxW) break;
      line += chars[i];
    }
    var maxLineChars = Math.max(16, Math.floor(maxW / (ctx.font.indexOf('bold') >= 0 ? 26 : 24)));
    // 简化：按字符数折行（中文为主）
    for (var j = 0; j < text.length; j += maxLineChars) {
      ctx.fillText(text.substring(j, j + maxLineChars), x, y);
      y += lineH;
      if (y >= 1700) break;
    }
    void fontStyle;
    return y;
  }

  /* ============================ AI 设置 ============================ */

  var PROVIDERS = [
    { v: 'openai', t: 'OpenAI', base: 'https://api.openai.com/v1', m: 'gpt-4o-mini' },
    { v: 'deepseek', t: 'DeepSeek', base: 'https://api.deepseek.com/v1', m: 'deepseek-chat' },
    { v: 'moonshot', t: 'Kimi（月之暗面）', base: 'https://api.moonshot.cn/v1', m: 'moonshot-v1-8k' },
    { v: 'zhipu', t: '智谱 GLM', base: 'https://open.bigmodel.cn/api/paas/v4', m: 'glm-4-flash' },
    { v: 'dashscope', t: '阿里百炼', base: 'https://dashscope.aliyuncs.com/compatible-mode/v1', m: 'qwen-plus' },
    { v: 'ollama', t: 'Ollama（本地）', base: 'http://127.0.0.1:11434/v1', m: 'llama3' },
    { v: 'custom', t: '自定义 / 其他', base: '', m: '' }
  ];

  function loadSettings() {
    return api('/api/ai/settings').then(function (s) {
      // 防御：内层可能是 settings 子对象（.settings），也可能扁平返回
      var inner = (s && s.settings) ? s.settings : (s || {});
      S.user = (s && s.user) || inner.user || null;
      S.children = (s && s.children) || [];
      S.settings = inner;
      renderUserChip();
      fillSettingsForm(inner);
      return s;
    }).catch(function (e) {
      if (e.status === 401) return null;
      maybeServiceBar(e);
      var chip = $('#userChip');
      chip.textContent = '未知身份';
      chip.title = '未能读取身份信息';
      return null;
    });
  }

  function renderUserChip() {
    var u = S.user;
    var chip = $('#userChip');
    if (!u) return;
    chip.textContent = (u.name || ('身份 ' + (u.uid || ''))) + (u.is_primary ? ' · 主账号' : ' · 子账号');
    chip.title = '当前身份';
    var ib = $('#identityBar');
    if (ib && !ib.getAttribute('data-built')) {
      ib.setAttribute('data-built', '1');
      ib.innerHTML = '<span class="av">' + esc((u.name || '?').charAt(0).toUpperCase()) + '</span>' +
        '<span><span class="i-name">' + esc(u.name || '未知身份') + '</span><span class="i-sub">' + (u.is_primary ? '主账号 · 管理本机共享配置' : '子账号 · 只管理这一身份的 AI 配置') + '</span></span>' +
        '<span class="pill d-lime i-pill">' + (u.is_primary ? '主账号' : '子账号') + '</span>';
    }
    $('#shareCard').hidden = !u.is_primary;
    $('#subHintCard').hidden = !!u.is_primary;
    if (u.is_primary) loadShareList();
  }

  function fillSettingsForm(s) {
    var p = s.provider || 'custom';
    var sel = $('#stProvider');
    sel.innerHTML = '';
    PROVIDERS.forEach(function (pr) {
      var o = el('option', { value: pr.v }, esc(pr.t));
      sel.appendChild(o);
    });
    sel.value = PROVIDERS.some(function (pr) { return pr.v === p; }) ? p : 'custom';

    $('#stBase').value = s.base_url || '';
    $('#stModel').value = s.model || '';
    $('#stAuth').value = s.auth_mode === 'none' ? 'none' : 'bearer';
    $('#stAllowLocal').checked = !!(s.allow_local);
    if (s.timeout_sec) $('#stTimeout').value = s.timeout_sec;
    // 单次输出：合法 1600–4096，默认 2048；自有 Key 服务端自动用 4096，共享模型按此设置；历史低值由服务端按默认 2048 下发
    $('#stMaxOut').value = s.max_output_tokens || 2048;
    // Key
    var hasKey = !!(s.has_key);
    $('#stKeyHint').textContent = hasKey ? '已保存 Key · 留空保持不变；重新输入则整串替换' : '未保存 Key';
    $('#stKey').value = '';
    $('#stKey').placeholder = hasKey ? '••••••••（已保存，留空保持不变）' : '输入 Key（只写入服务器，不回显）';
    $('#stClearKey').hidden = !hasKey;
    // 模块
    var mods = s.modules || {};
    ['liuyao', 'qimen', 'plan', 'account'].forEach(function (m) {
      var mm = mods[m] || {};
      var sw = $('input[data-mod="' + m + '"]');
      if (sw) sw.checked = !!(mm.enabled === true || mm.enabled === 1);
      var aw = $('input[data-mod-auto="' + m + '"]');
      if (aw) aw.checked = !!(mm.auto === true || mm.auto === 1);
    });
    // 同意
    // 服务端告知版本：用公开的 notice_version，不要硬编码
    S.noticeVersion = s.notice_version || 'ai_notice_v1';
    var ack = $('#stAck');
    ack.checked = !!(s.notice_ack_version && String(s.notice_ack_version) === String(S.noticeVersion));
    // 来源信息
    if (!(S.user && S.user.is_primary)) {
      var src = s.source || (s.configured ? 'own' : s.allow_primary_ai ? 'shared' : 'unconfigured');
      var own = $('#srcOwn'), sh = $('#srcShared');
      if (src === 'own') { own.textContent = '使用中（自己的配置优先）'; }
      else if (src === 'shared') { sh.textContent = '使用中（主账号共享，费用记在主账号）'; }
      else { own.textContent = '未配置'; sh.textContent = '未开启（需主账号允许 + 你自己没有配置才会用）'; }
    }
    // 上次测试状态（服务端缓存结果）
    var tst = s.test || null;
    if (tst && tst.status && tst.status !== 'untested') {
      var tc = tst.status === 'passed' ? 'green' : 'red';
      $('#stTestResult').className = 'test-result ' + tc;
      $('#stTestResult').innerHTML = '<div class="tr-line">上次测试：' + esc(tst.status) +
        (tst.latency_ms ? ' · ' + tst.latency_ms + 'ms' : '') +
        (tst.at ? ' · ' + esc(fmtTime(tst.at)) : '') + '</div>';
    }
    // 用量
    var usage = s.usage;
    if (usage) {
      var lim = usage.limits || {};
      var sh = usage.shared || {};
      var parts = [];
      // 自有 Key：用量不限次数/不限 tokens（unlimited=true、limits=null、remaining_* 为 null）
      // 共享配置：仍受主账号每日限额约束，保留剩余额度展示
      if (usage.unlimited === true || !lim || (!lim.calls && !lim.tokens)) {
        parts.push('自有 Key，不限次数');
        parts.push('今日调用：' + esc(usage.calls || 0) + ' 次');
        parts.push('今日 tokens：' + esc(usage.tokens || 0));
        if (sh.calls || sh.tokens) parts.push('共享消耗：' + esc(sh.calls || 0) + ' 次 / ' + esc(sh.tokens || 0));
      } else {
        parts.push('今日调用：' + esc(usage.calls || 0) + ' 次' + (usage.remaining_calls != null ? '（剩 ' + esc(usage.remaining_calls) + '）' : ''));
        parts.push('今日 tokens：' + esc(usage.tokens || 0) + (usage.remaining_tokens != null ? '（剩 ' + esc(usage.remaining_tokens) + '）' : ''));
        if (lim.calls || lim.tokens) parts.push('上限：' + esc(lim.calls || '?') + ' 次 / ' + esc(lim.tokens || '?'));
        if (sh.calls || sh.tokens) parts.push('共享消耗：' + esc(sh.calls || 0) + ' 次 / ' + esc(sh.tokens || 0));
      }
      if (s.config_rev) parts.push('配置版本：' + esc(s.config_rev));
      $('#stUsage').innerHTML = parts.map(function (t2) { return '<span>' + t2 + '</span>'; }).join('');
    }
  }

  function loadShareList() {
    api('/api/ai/share').then(function (j) {
      var arr = Array.isArray(j) ? j : (j && (j.children || j.list)) || [];
      S.children = arr;
      renderShareList(arr);
    }).catch(function (e) {
      maybeServiceBar(e);
    });
  }

  function renderShareList(children) {
    var box = $('#shareList');
    if (!children || !children.length) { box.innerHTML = '<p class="hint">暂无子账号</p>'; return; }
    box.innerHTML = '';
    children.forEach(function (c) {
      var row = el('div', { class: 'share-row' });
      var allow = c.allow_primary_ai !== undefined ? !!c.allow_primary_ai : !!c.allow;
      var st = (c.self_configured || c.has_own_config) ? '使用自己的配置' : (allow ? '允许共享' : '未开启共享');
      row.appendChild(el('span', { class: 's-name' }, esc(c.name || c.uid || '子账号')));
      row.appendChild(el('span', { class: 's-state' }, esc(st)));
      var swLabel = el('label', { class: 'switch' });
      var inp = el('input', { type: 'checkbox' });
      inp.checked = allow;
      swLabel.appendChild(inp);
      swLabel.appendChild(el('span'));
      swLabel.title = '允许此子账号使用主账号 AI（须子账号自己同意且无自有配置）';
      swLabel.addEventListener('click', function (ev) {
        ev.stopPropagation();
        setTimeout(function () {
          confirmModal('共享确认',
            '<p>将' + (inp.checked ? '允许' : '禁止') + '「' + esc(c.name || c.uid) + '」使用主账号 AI 配置。</p>' +
            '<div class="info-box">子账号若已配置自己的模型，则优先用自己的；' + (inp.checked ? '共享' : '解除') + '后其调用费用记在主账号。</div>',
            inp.checked ? '开启共享' : '解除共享', !inp.checked).then(function (ok) {
            if (!ok) { inp.checked = !inp.checked; return; }
            api('/api/ai/share', { method: 'POST', body: { uid: c.uid, allow: inp.checked } }).then(function () {
              toast('已更新共享设置', 'ok');
              if (c.allow_primary_ai !== undefined) c.allow_primary_ai = inp.checked; else c.allow = inp.checked;
            }).catch(function (e) {
              inp.checked = !inp.checked;
              maybeServiceBar(e);
              toast(errText(e), 'err');
            });
          });
        }, 10);
      });
      row.appendChild(swLabel);
      box.appendChild(row);
    });
  }

  function gatherSettings() {
    var s = {};
    s.provider = $('#stProvider').value;
    s.base_url = $('#stBase').value.trim();
    s.model = $('#stModel').value.trim();
    s.auth_mode = $('#stAuth').value;
    s.allow_local = $('#stAllowLocal').checked;
    s.timeout_sec = parseInt($('#stTimeout').value, 10);
    s.max_output_tokens = parseInt($('#stMaxOut').value, 10);
    // 每日次数/token 上限已从本页移除：旧字段不提交（由后端保留旧值）；共享策略由主账号单独管理
    if (isNaN(s.timeout_sec) || s.timeout_sec < 5 || s.timeout_sec > 60) { toast('请求超时需在 5–60 之间', 'err'); return null; }
    if (isNaN(s.max_output_tokens) || s.max_output_tokens < 1600 || s.max_output_tokens > 4096) { toast('单次最多输出需在 1600–4096 之间', 'err'); return null; }
    // Key
    var key = $('#stKey').value;
    if (key) s.api_key = key;
    // 模块
    var mods = {};
    var anyOn = false;
    ['liuyao', 'qimen', 'plan', 'account'].forEach(function (m) {
      var sw = $('input[data-mod="' + m + '"]');
      var aw = $('input[data-mod-auto="' + m + '"]');
      var enabled = !!(sw && sw.checked);
      var auto = !!(aw && aw.checked);
      if (auto) enabled = true; // 服务端约定：auto=true 时强制 enabled=true
      if (enabled) anyOn = true;
      mods[m] = {
        enabled: enabled,
        auto: auto
      };
    });
    s.modules = mods;
    // 同意版本：开启任意模块必须先同意当前告知版本，否则服务端 409 notice_required
    if (anyOn && !$('#stAck').checked) {
      toast('请先勾选并同意上方告知说明，再开启 AI 模块', 'err');
      return null;
    }
    if ($('#stAck').checked) {
      s.notice_ack_version = S.noticeVersion || 'ai_notice_v1';
    }
    return s;
  }

  function stSave(test) {
    var body = gatherSettings();
    if (!body) return;
    var btn = test ? $('#stSaveTest') : $('#stSave');
    btn.disabled = true;
    var old = btn.innerHTML;
    btn.innerHTML = '<span class="spin"></span> ' + (test ? '保存并测试中…' : '保存中…');
    api('/api/ai/settings', { method: 'POST', body: body }).then(function () {
      return loadSettings().then(function () {
        if (test) {
          return api('/api/ai/settings/test', { method: 'POST', body: {} }).then(function (t) {
            var box = $('#stTestResult');
            var r = (t && t.result) || t || {};
            var msg = r.message || '';
            var ms = r.latency_ms ? ' · ' + r.latency_ms + 'ms' : '';
            var failed = r.status === 'failed' || (r.error_code && r.error_code !== 'ok') || (r.code && r.code !== 'ok');
            if (t && t.ok === true && !failed) {
              box.className = 'test-result green';
              box.innerHTML = '<div class="tr-line">✓ 连接成功' + ms + '</div>';
              toast('配置已保存，测试连接成功', 'ok');
            } else {
              box.className = 'test-result red';
              box.innerHTML = '<div class="tr-line">✗ 连接失败：' + esc(msg || '未返回原因') + ms + '</div>' +
                ((r.error_code || r.code) ? '<div class="tr-line">错误码：' + esc(String(r.error_code || r.code)) + '</div>' : '');
              toast('测试连接失败', 'err');
            }
          }).catch(function (e) {
            var box = $('#stTestResult');
            box.className = 'test-result red';
            box.innerHTML = '<div class="tr-line">✗ 测试失败：' + esc(errText(e)) + '</div>';
            if (e.code) box.innerHTML += '<div class="tr-line">错误码：' + esc(e.code) + '</div>';
          });
        }
        return Promise.resolve();
      });
    }).catch(function (e) {
      toast(errText(e), 'err');
    }).then(function () {
      btn.disabled = false;
      btn.innerHTML = old;
    });
  }

  function stClearKeyFlow() {
    confirmModal('清除 Key', '<p>将删除本身份已保存的 API Key，之后 AI 功能回到未配置状态。</p><div class="warn-box">此操作无法撤销；清除后如无共享，模型将不再可用。</div>', '清除 Key', true).then(function (ok) {
      if (!ok) return;
      var body = { clear_key: true };
      api('/api/ai/settings', { method: 'POST', body: body }).then(function () {
        toast('已清除 Key', 'ok');
        loadSettings();
      }).catch(function (e) { toast(errText(e), 'err'); });
    });
  }

  /* ============================ 服务条 / 降级 ============================ */

  function maybeServiceBar(e) {
    var bar = $('#serviceBar');
    if (!e) return;
    if (e.status === 404) {
      bar.textContent = 'AI 服务接口暂不可用（可能处于演示模式或服务升级中），部分功能不可用。';
      bar.hidden = false;
    }
    // 其它错误：下方 toast 已提示
  }

  /* ============================ 初始化 ============================ */

  // R15：在宿主弹窗 iframe 内按 Esc 或点“返回看板”时，通知父页收起弹窗；
  // 独立打开时回看板首页。只向同源父页 postMessage 一个关闭信号，不带任何数据。
  function requestHostClose() {
    try {
      if (window.parent && window.parent !== window) {
        var origin = (window.location && window.location.origin && window.location.origin !== 'null') ? window.location.origin : '*';
        window.parent.postMessage({ type: 'qc-ai-modal-close' }, origin);
        return;
      }
    } catch (e) {}
    try { window.location.href = '/'; } catch (e2) {}
  }

  function bindEvents() {
    bindEvidence();
    // 页签
    $$('.tab[data-tab]').forEach(function (t) {
      t.addEventListener('click', function () {
        var name = t.getAttribute('data-tab');
        if (name === 'diag') {
          // 也同步看待今日诊断类型
        }
        switchTab(name);
        // 选中「诊断」时默认类型与从 URL 带入字段一致
        if (name === 'diag') {
          $('#diagAdv').value = S.url.adv || $('#diagAdv').value || '';
          $('#diagAdId').value = S.url.ad_id || $('#diagAdId').value || '';
          S.dg.type = S.url.dtype || S.dg.type;
          syncDiagType();
        }
      });
    });
    // R9：起卦视图内的紧凑六爻/奇门切换（embed cast）
    $$('#castSwitch .seg-btn').forEach(function (b) {
      b.addEventListener('click', function () { switchTab(b.getAttribute('data-cast')); });
    });
    // 六爻
    $$('#lyMode .seg-btn').forEach(function (b) {
      b.addEventListener('click', function () {
        var next = b.getAttribute('data-mode');
        if (next === S.ly.method) return;
        // 切换方式即取消进行中的摇币/排盘（旧响应与旧动画回调失效），三枚回到干净字面
        cancelLyRun(true);
        if (S.ly.busy) busy(false);
        S.ly.method = next;
        $$('#lyMode .seg-btn').forEach(function (x) { x.classList.toggle('on', x === b); });
        $('#lyManual').hidden = S.ly.method !== 'manual';
        if (S.ly.method === 'manual') buildManualRows();
        updateLyGoLabel();
      });
    });
    $('#lyGo').addEventListener('click', function () {
      if (S.ly.method === 'manual') lyManualStart();
      else if (S.ly.method === 'step') lyCast('step');
      else lyCast('auto');
    });
    $('#lyReset').addEventListener('click', lyResetFlow);
    $('#lyQ').addEventListener('input', function () {
      $('#lyQHint').textContent = $('#lyQ').value.length + ' / 300';
    });
    // 奇门
    $('#qmGo').addEventListener('click', qmCast);
    $('#qmQ').addEventListener('input', function () {
      $('#qmQHint').textContent = $('#qmQ').value.length + ' / 300';
    });
    // 诊断
    $$('#diagType .seg-btn').forEach(function (b) {
      b.addEventListener('click', function () {
        S.dg.type = b.getAttribute('data-dtype');
        syncDiagType();
      });
    });
    $('#diagGo').addEventListener('click', dgCast);
    // 记录
    $$('#recFilter .tab').forEach(function (t) {
      t.addEventListener('click', function () {
        S.rec.kind = t.getAttribute('data-kind');
        $$('#recFilter .tab').forEach(function (x) { x.classList.toggle('on', x === t); });
        recLoad(true);
      });
    });
    $('#recQ').addEventListener('input', debounce(function () { S.rec.q = $('#recQ').value; recRenderList(); }, 300));
    $('#recTone').addEventListener('change', function () { S.rec.tone = $('#recTone').value; recRenderList(); });
    $('#recDays').addEventListener('change', function () { S.rec.days = $('#recDays').value; recRenderList(); });
    $('#recManage').addEventListener('click', function () {
      S.rec.manage = !S.rec.manage;
      $('#recMulti').hidden = !S.rec.manage;
      $('#recManage').classList.toggle('on', S.rec.manage);
      if (!S.rec.manage) S.rec.sel = {};
      recRenderList();
    });
    $('#recSelAll').addEventListener('click', function () {
      var rows = $$('.rec-row[data-open]');
      rows.forEach(function (r) {
        var id = r.getAttribute('data-id');
        if (!id) return;
        S.rec.sel[id] = true;
        var ck = r.querySelector('.rec-ck');
        if (ck) ck.checked = true;
      });
      recSelRefresh();
    });
    $('#recSelClear').addEventListener('click', function () {
      S.rec.sel = {};
      recRenderList();
    });
    $('#recDelSel').addEventListener('click', function () {
      var ids = Object.keys(S.rec.sel).filter(function (k) { return S.rec.sel[k]; });
      if (!ids.length) { toast('请先勾选要删除的记录', 'err'); return; }
      recDelete(ids);
    });
    $('#recExportSel').addEventListener('click', function () {
      var ids = Object.keys(S.rec.sel).filter(function (k) { return S.rec.sel[k]; });
      if (!ids.length) { toast('请先勾选要导出的记录', 'err'); return; }
      // 从已加载列表取记录对象
      var recs = ids.map(function (id) {
        var found = null;
        S.rec.list.forEach(function (r) { if (r.id === id) found = r; });
        return found;
      }).filter(Boolean);
      recExport(recs);
    });
    $('#recLoadMore').addEventListener('click', function () { recLoad(false); });
    // 设置
    $('#stProvider').addEventListener('change', function () {
      var v = $('#stProvider').value;
      var pr = null;
      PROVIDERS.forEach(function (p) { if (p.v === v) pr = p; });
      if (pr && pr.base) {
        var curBase = $('#stBase').value.trim();
        var curModel = $('#stModel').value.trim();
        if (!curBase || /^http/.test(curBase)) $('#stBase').value = pr.base;
        if (!curModel || curModel.indexOf(' ') >= 0 || curModel.indexOf('-') < 0) $('#stModel').value = pr.m;
      }
    });
    $('#stSave').addEventListener('click', function () { stSave(false); });
    $('#stSaveTest').addEventListener('click', function () { stSave(true); });
    $('#stClearKey').addEventListener('click', stClearKeyFlow);
    // 模态关闭
    $('#modalX').addEventListener('click', closeModal);
    $('#modalMask').addEventListener('click', function (e) {
      if (e.target === $('#modalMask')) closeModal();
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        if (!$('#modalMask').hidden) closeModal();
        else if (S.embed && S.embed.modal) requestHostClose();
      }
    });
  }

  function syncDiagType() {
    $$('#diagType .seg-btn').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-dtype') === S.dg.type); });
    $('#diagAdField').hidden = S.dg.type !== 'plan';
    // 账户模式可以不带 ad_id
    var adv = $('#diagAdv').value.trim();
    $('#diagAdField').style.display = S.dg.type === 'plan' ? '' : 'none';
  }

  // URL: ?module=liuyao|qimen|diag|records|settings 或 ?module=plan&adv=..&ad_id=.. / ?module=account&adv=..
  //      看板内嵌：?embed=1&autorun=1&module=plan|account&adv=..&ad_id=..
  //      R9 起卦：?embed=1&view=cast&module=plan|account&adv=..[&ad_id=..]&ctx_name=..&ctx_acct=..
  //      （非 embed 的 ?view=cast&module=.. 也走起卦视图：上下文条 + 问事预填，无内嵌紧凑切换）
  function castPrefillQuestion() {
    var c = S.ctx;
    if (!c) return '';
    var who = [];
    if (c.module === 'plan') {
      if (c.name) who.push(c.name); else if (c.ad_id) who.push('计划 ' + c.ad_id);
      if (c.acct) who.push(c.acct); else if (c.adv) who.push('账户 ' + c.adv);
    } else {
      // R12：直播间入口把直播间标题放在 ctx_name（c.name）；
      // 没有标题的普通账户入口保持原来的账户名 / 账户 ID 预填。
      if (c.name) who.push(c.name);
      if (c.acct) who.push(c.acct); else if (c.adv && !c.name) who.push('账户 ' + c.adv);
    }
    return (who.length ? who.join(' / ') : '当前账户') + ' 今天投放要注意什么？';
  }
  function fillQuestionIfEmpty(el, val) {
    if (!el || !val || el.value) return;
    el.value = val;
    el.dispatchEvent(new Event('input', { bubbles: true }));
  }
  // 起卦上下文条 + 两处问事预填（仅空值才填，不覆盖用户已输入的内容）。
  function applyCastContextUI() {
    var bar = $('#castCtxBar');
    if (!bar) return;
    if (!S.ctx) { bar.hidden = true; return; }
    var c = S.ctx;
    var isPlan = c.module === 'plan';
    var title, sub;
    if (isPlan) {
      title = (c.name || ('计划 ' + (c.ad_id || '—')));
      if (c.ad_id) title += ' · 计划 ' + c.ad_id;
      var acctText = c.acct ? (c.acct + (c.adv ? ' · 账户 ' + c.adv : '')) : (c.adv ? '账户 ' + c.adv : '');
      sub = acctText ? (acctText + ' · 起卦记录归入该计划上下文（只读）') : '起卦记录归入该计划上下文（只读）';
    } else {
      // R12：直播间入口带 ctx_name（直播间标题）时，上下文条显示直播间标题，
      // 否则维持账户名 / 账户 ID 的旧展示。记录仍归入该账户（起卦 context 仅支持 plan/account）。
      if (c.name) {
        title = c.name;
        if (c.acct) title += ' · ' + c.acct;
      } else {
        title = c.acct || ('账户 ' + (c.adv || '—'));
        if (c.adv) title += ' · 账户 ' + c.adv;
      }
      sub = '起卦记录归入该账户上下文（只读）';
    }
    $('#castCtxKind').textContent = isPlan ? '计划起卦' : (c.name ? '直播间起卦' : '账户起卦');
    $('#castCtxTitle').textContent = title;
    $('#castCtxSub').textContent = sub;
    bar.hidden = false;
    // 紧凑六爻/奇门切换：只在 embed cast 下显示；诊断/记录/设置页签保持隐藏。
    var sw = $('#castSwitch');
    if (sw) sw.hidden = !(S.embed && S.embed.on);
    syncCastSwitch();
    var q = castPrefillQuestion();
    fillQuestionIfEmpty($('#lyQ'), q);
    fillQuestionIfEmpty($('#qmQ'), q);
  }

  function parseURL() {
    var p = new URLSearchParams(window.location.search);
    var embed = p.get('embed') === '1';
    var modal = !embed && p.get('modal') === '1';
    var viewCast = p.get('view') === 'cast';
    var modRaw = p.get('module');
    var ctxMod = (modRaw === 'plan' || modRaw === 'account') ? modRaw : null;
    // R15：弹窗内仍是完整 /ai 工作台（非 embed）。modal=1 只标记「在宿主弹窗 iframe 里」，
    // 用于 autorun 自动诊断、状态条更新与关闭时通知父页。
    S.embed = { on: embed, modal: modal, autorun: (embed || modal) && p.get('autorun') === '1', started: false };
    if (embed) document.body.classList.add('embed');
    if (modal) {
      document.body.classList.add('modal-in-host');
      $$('.top a').forEach(function (a) {
        a.addEventListener('click', function (ev) { ev.preventDefault(); requestHostClose(); });
      });
    }
    // R12：直播诊断上下文。room_id 存在时模块固定走 account、标题/标签显示“直播诊断”；
    // day/show_id/ctx_name 仅为上下文，ctx_name 只做展示与记录（前端截断到 60 字）。
    var roomId = (p.get('room_id') || '').replace(/^\s+|\s+$/g, '');
    var roomDay = (p.get('day') || '').replace(/^\s+|\s+$/g, '');
    var roomShow = (p.get('show_id') || '').replace(/^\s+|\s+$/g, '');
    var roomName = (p.get('ctx_name') || '').replace(/^\s+|\s+$/g, '');
    S.room = roomId ? {
      room_id: roomId,
      day: roomDay,
      show_id: roomShow,
      name: roomName,
      adv: (p.get('adv') || '').replace(/^\s+|\s+$/g, '')
    } : null;
    // R9：解析起卦上下文（ctx_name/ctx_acct 仅用于展示与预填，不进 POST 的 context）。
    S.castView = viewCast;
    S.ctx = null;
    // 只有 view=cast 才建立起卦上下文：普通诊断页（?module=plan/account）即使用户切到
    // 六爻/奇门，也不会在「无上下文条」的情况下悄悄给 POST 附 context；无条 = 无 context。
    if (ctxMod && viewCast) {
      S.ctx = { module: ctxMod, adv: p.get('adv') || '', name: p.get('ctx_name') || '', acct: p.get('ctx_acct') || '' };
      if (ctxMod === 'plan') S.ctx.ad_id = p.get('ad_id') || '';
    }
    // R12：直播间上下文进入起卦视图时（URL 带 room_id 但省略 module），用直播间标题预填问事。
    if (!S.ctx && viewCast && S.room && S.room.room_id) {
      S.ctx = { module: 'account', adv: p.get('adv') || '', name: p.get('ctx_name') || '', acct: p.get('ctx_acct') || '' };
    }
    // 内嵌页只承载诊断：未带 module 时也默认落在诊断页，避免空白 iframe。
    var mod = p.get('module') || (embed ? 'plan' : 'liuyao');
    if (S.room && S.room.room_id) mod = 'account';
    S.url = {
      adv: p.get('adv') || '',
      ad_id: p.get('ad_id') || '',
      dtype: S.room && S.room.room_id ? 'account' : (p.get('module') === 'account' ? 'account' : (p.get('module') === 'plan' ? 'plan' : null))
    };
    // R9：embed cast —— 紧凑起卦视图，只显示六爻/奇门（默认六爻），不走诊断、不自动起卦/不自动解读。
    if (embed && viewCast) {
      document.body.classList.add('cast-embed');
      S.tab = 'liuyao';
      switchTab('liuyao');
      applyCastContextUI();
      return;
    }
    // R9：非 embed 的 view=cast（如 ?view=cast&module=plan&adv=..）同样预填 + 上下文条；
    // 不因为 module=plan/account 而误入诊断页；顶部页签照常可用。
    if (viewCast) {
      S.tab = 'liuyao';
      switchTab('liuyao');
      applyCastContextUI();
      return;
    }
    if (mod === 'plan' || mod === 'account') {
      S.tab = 'diag';
      S.dg.type = mod;
      $('#diagAdv').value = S.url.adv;
      $('#diagAdId').value = S.url.ad_id;
      syncDiagType();
      switchTab('diag');
      return;
    }
    if (mod === 'records') S.tab = 'records';
    else if (mod === 'settings') S.tab = 'settings';
    else if (mod === 'qimen') S.tab = 'qimen';
    else S.tab = 'liuyao';
    switchTab(S.tab);
  }

  // 内嵌模式的状态条（只有 #embedBar 可见）
  function embedSay(txt) {
    var bar = $('#embedBar');
    if (!bar) return;
    bar.textContent = txt;
    bar.hidden = false;
  }

  // 内嵌模式未调用模型时的中文占位（绝不发 POST）
  function embedPlaceholder(title, lines, pill) {
    var box = $('#diagResult');
    if (!box) return;
    box.hidden = false;
    box.innerHTML = '<div class="card dark embed-card"><div class="sec-head"><strong>' + esc(title) + '</strong>' +
      (pill ? '<span class="pill smoke">' + esc(pill) + '</span>' : '') + '</div>' +
      '<div class="info-box">' + lines.map(function (l) { return '<p>' + esc(l) + '</p>'; }).join('') + '</div></div>';
  }

  // 看板内嵌自动诊断：设置加载完成后，只有「autorun=1 + 模块开启 + 模型已配置 + 目标齐全」才自动调用一次。
  // 其余情况只显示中文状态与原因，不调用模型。
  function maybeEmbedAuto() {
    if (!S.embed || (!S.embed.on && !S.embed.modal) || S.embed.started) return;
    S.embed.started = true;
    if (!S.embed.autorun) return;
    if (S.castView) return;
    var roomMode = !!(S.room && S.room.room_id);
    var mod = S.dg.type === 'account' ? 'account' : 'plan';
    var label = roomMode ? '直播诊断' : (mod === 'plan' ? '计划诊断' : '账户诊断');
    var s = S.settings || {};
    var m = (s.modules || {})[mod] || {};
    var enabled = !!(m.enabled === true || m.enabled === 1);
    var configured = !!(s.configured === true || s.source === 'shared' || s.source === 'own' ||
      s.has_key === true || (s.configured === true));
    var adv = ($('#diagAdv').value || '').trim();
    var adId = ($('#diagAdId').value || '').trim();
    if (!enabled) {
      var why = roomMode ? '「直播诊断」模块当前未开启（复用账户诊断开关）' : ('「' + label + '」模块当前未开启');
      embedSay(why + ' · 未调用模型');
      embedPlaceholder('AI 解读未开启', [
        why + '，未调用模型，未生成记录。',
        '可在「AI 设置」页开启对应模块后再试。'
      ], '开关：off');
      return;
    }
    if (!configured) {
      embedSay('尚未配置可用的 AI 模型 · 未调用模型');
      embedPlaceholder('尚未配置 AI 模型', [
        '当前没有可用的自有 Key 或共享配置，未调用模型。',
        '可在「AI 设置」页完成配置后再试。'
      ], '未调用');
      return;
    }
    if (!adv || (mod === 'plan' && !adId)) {
      var miss = !adv ? '缺少商家 ID（adv）' : '缺少计划 ID（ad_id）';
      embedSay(miss + ' · 未调用模型');
      embedPlaceholder('缺少诊断参数', [
        miss + '，未调用模型。',
        '请从看板重新打开本「' + label + '」。'
      ], '未调用');
      return;
    }
    embedSay(roomMode ? '正在读取实时快照并生成 AI 诊断…' : '正在读取只读快照并生成 AI 诊断…');
    dgCast();
  }

  function init() {
    $('#qmDT').value = nowLocalInput();
    bindEvents();
    parseURL();
    buildManualRows();
    renderKnots();
    renderCastRows();
    updateLyNeed(0);
    updateLyGoLabel();
    // 首屏/重新进入：三枚铜钱默认干净的「字」面（正面）
    resetCoinsUI();
    // 身份 / 设置（失败不阻塞页面）
    loadSettings().then(function () {
      if (S.embed && (S.embed.on || S.embed.modal) && S.embed.autorun) maybeEmbedAuto();
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
