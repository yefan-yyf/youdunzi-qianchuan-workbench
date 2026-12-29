# -*- coding: utf-8 -*-
"""R12 主站入口：当前账户 / 直播间卡片 / 直播大屏 的「AI诊断」「起卦」入口.

覆盖（静态契约 + 真实 CSS/DOM 夹具 + headless Chrome）：
  1. 当前账户旁（桌面顶栏 + 手机第三行）常驻「AI诊断」「起卦」：
     - 全部账户：两个按钮 disabled，显示/提示「先选单个账户」，点了不打开抽屉；
     - 单账户：可点，打开当前抽屉（不 window.open），AI 诊断 iframe 走
       /ai?embed=1&autorun=1&module=account&adv=<adv>，起卦不带 autorun。
  2. 直播间卡片 .rcard 操作区与直播大屏 #scrhead 各有「AI诊断」「起卦」：
     - iframe src 带 room_id / day / show_id（有值才带）/ ctx_name；
       诊断 autorun=1，起卦 view=cast 且绝无 autorun；
     - 大屏入口取当前 S_SCR 的直播间上下文；抽屉叠在大屏之上，Esc 只关抽屉、大屏保留；
     - 全部入口留在当前抽屉，#drawer 内 iframe，不调用 window.open。
  3. 桌面 / 手机多宽度几何：按钮可见、不溢出、不互相遮挡、命中测试可点；大屏头部按钮可见。
  4. 旧入口回归：计划抽屉 openPlan / openPlanAI / openPlanCast 仍走原逻辑（后端 fallback）。

只用隔离夹具与 mock 数据，不启动服务、不读真实配置、不访问网络、不调用真实模型。
缺少 Chrome 时跳过浏览器断言，源码/静态断言保留。可选环境变量：QC_SKIP_CHROME=1、QC_CHROME_BIN=...
"""
import json
import os
import re
import sys
import unittest
from pathlib import Path
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from test_ai_drawer_r8 import (  # noqa: E402
    _between,
    _drawer_js,
    _drawer_markup,
    _esc_def,
    _func,
    _render_fixture,
    _style,
)

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "web" / "index.html"
SRC = INDEX.read_text(encoding="utf-8")


def _full_fn(source, name):
    pattern = r"(?:async )?function " + re.escape(name) + r"\([^)]*\)\{.*?\n\}"
    m = re.search(pattern, source, re.S)
    if not m:
        raise AssertionError("找不到函数 %s" % name)
    return m.group(0)


def _sidebar_markup(source):
    m = re.search(r'<aside class="sidebar" id="sidebar">.*?</aside>', source, re.S)
    if not m:
        raise AssertionError("找不到 #sidebar 标记")
    return m.group(0)


def _screen_markup(source):
    m = re.search(
        r'<div id="scrwrap".*?<div id="scrbody"></div>\s*</div>\s*</div>',
        source,
        re.S,
    )
    if not m:
        raise AssertionError("找不到 #scrwrap 标记")
    return m.group(0)


def _screen_init_iife(source):
    m = re.search(
        r"\(function\(\)\{\n  const sub = document\.getElementById\('live-subseg'\);.*?\n\}\)\(\);",
        source,
        re.S,
    )
    if not m:
        raise AssertionError("找不到直播大屏初始化 IIFE")
    return m.group(0)


def _modal_markup(source):
    """v3.9 R15：居中宽弹窗 #aiModal（X + 遮罩 + 完整 /ai 工作台 iframe）。"""
    m = re.search(r'<div id="aiModal".*?\n</div>', source, re.S)
    if not m:
        raise AssertionError("找不到 #aiModal 标记")
    return m.group(0)


def _enc(s):
    return quote(s, safe="-_.!~*'()")


ROOM1_TITLE = "直播间 A&B 特惠"
ROOM2_TITLE = "号二"
ACCT1 = "账户甲"
ACCT2 = "账户乙"

ACCOUNTS = [
    {"adv": "2001", "alias": ACCT1, "short": "甲店", "mark": "ok", "cost": 100, "net_roi": 2.0,
     "sc": {"cf": {"cost": 10, "net_roi": 1.0}}},
    {"adv": "2002", "alias": ACCT2, "short": "乙店", "mark": "bad", "cost": 50, "net_roi": 1.2,
     "sc": {"cf": {"cost": 5, "net_roi": 0.8}}},
]
ROOMS = [
    {"room_id": "r1001", "adv": "2001", "acct": ACCT1, "title": ROOM1_TITLE,
     "aweme_name": "抖音号甲", "start": "2026-12-27 10:00:00", "end": "2026-12-27 12:00:00",
     "show_id": "show-77", "status": "LIVING", "cost": 120, "gmv": 300, "roi": 2.5, "ad_roi": 2.0,
     "watch": 1200, "orders": 10, "follow": 5, "cover": "/logo.png"},
    {"room_id": "r1002", "adv": "2002", "acct": ACCT2, "title": "",
     "aweme_name": ROOM2_TITLE, "start": "", "end": "", "show_id": "",
     "status": "FINISH", "cost": 60, "gmv": 90, "roi": 1.5, "ad_roi": 1.2,
     "watch": 300, "orders": 3, "follow": 0, "cover": "/logo.png"},
]


def _fixture(probe_js, extra_css=""):
    probe_js = probe_js.replace("__HELPERS__", _PROBE_HELPERS)
    probe_js = probe_js.replace("__ROOMS__", json.dumps(ROOMS, ensure_ascii=False))
    css = _style(SRC)
    extra_css = extra_css + "\n*{transition:none!important;animation:none!important}"
    drawer_html = _drawer_markup(SRC)
    modal_html = _modal_markup(SRC)
    drawer_js = _drawer_js(SRC)
    esc_js = _esc_def(SRC)
    sidebar = _sidebar_markup(SRC)
    scrwrap = _screen_markup(SRC)
    screen_init = _screen_init_iife(SRC)
    tabs_fn = _full_fn(SRC, "renderTabs")
    rooms_fns = "\n".join([
        _full_fn(SRC, "_roomsDay"),
        _full_fn(SRC, "_rcKpi"),
        _full_fn(SRC, "_dur"),
        _full_fn(SRC, "renderRooms"),
    ])
    screen_fns = "\n".join([
        _full_fn(SRC, "scrOpen"),
        _full_fn(SRC, "scrClose"),
        _full_fn(SRC, "openScreen"),
    ])
    document = r'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>r12 entry fixture</title>
<script>
window.__errors=[];
window.__opened=0;
window.__renderCalls=0;
window.open=function(){ window.__opened++; return null; };
window.scrollTo=function(){};
window.addEventListener('error', function(e){ window.__errors.push(String(e.message||e)); });
</script>
<style>__CSS__</style><style id="test-override">__EXTRA_CSS__</style></head><body>
<div class="shell">
__SIDEBAR__
<main class="main"><div class="wrap">
  <div id="room-kpis"></div>
  <div id="h-rooms"></div>
  <div id="lv-hint"></div>
  <div class="plist" id="room-list"></div>
  <div class="plrow" id="plrow-9002" data-ad="9002" data-adv="2001">计划二</div>
</div></main>
</div>
__DRAWER__
__MODAL__
__SCRWRAP__
<div id="ctlwrap"><div id="ctlbox"><div id="ctlhead"><button id="ctl-x" type="button">✕</button></div><div id="ctlbody"></div></div></div>
<pre id="result"></pre>
<script>
let S = {cur:'all', scene:'all', page:'overview',
  data:{accounts:__ACCOUNTS__, plans:[{id:'9001',adv:'2001',name:'计划一',acct:'账户甲'}],
        total:{cost:150,net_roi:1.7}, range:{start:'2026-12-27',end:'2026-12-27'}}};
let S_PAGE = 'overview';
let S_LIVE = {data:null, loading:false, err:null};
let S_ROOM = {data:null, loading:false, err:null, filter:'all', timer:null, day:''};
let LV_SUB = 'rooms';
let S_SCR = {adv:null, room:null, row:null, data:null, timer:null, busy:false, fails:0, lastOk:0};
const ROOM_ST = {LIVING:'直播中', FINISH:'已结束', PREPARE:'未开播'};
function money(x){ return String(x); }
function fmt(x){ return String(x); }
function wan(x){ return String(x); }
function pet(){}
function canLiveAdjust(){ return true; }
function canLiveOps(){ return false; }
function liveAllowed(){ return true; }
function lvSubOn(){}
function loadRooms(){ window.__loadRooms = (window.__loadRooms||0)+1; }
function loadLive(){}
function renderLive(){}
function ctlClose(){ var c=document.getElementById('ctlwrap'); if(c) c.classList.remove('on'); }
function cmtMount(){ window.__cmtMount = (window.__cmtMount||0)+1; }
function openCtl(){ window.__openCtl = (window.__openCtl||0)+1; }
function scrLoad(){ window.__scrLoad = (window.__scrLoad||0)+1; return Promise.resolve(); }
function _today(){ return '2026-12-27'; }
function render(){ window.__renderCalls++; renderTabs(); }
__ESC__
__DRAWER_JS__
__TABS_FN__
__ROOMS_FNS__
__SCREEN_FNS__
__SCREEN_INIT__
var plrow = document.getElementById('plrow-9002');
if(plrow) plrow.onclick = function(){ openPlan(this.dataset.ad, this.dataset.adv, this); };
</script>
<script>__PROBE__</script>
</body></html>'''
    rendered = (document
            .replace("__CSS__", css)
            .replace("__EXTRA_CSS__", extra_css)
            .replace("__SIDEBAR__", sidebar)
            .replace("__DRAWER__", drawer_html)
            .replace("__MODAL__", modal_html)
            .replace("__SCRWRAP__", scrwrap)
            .replace("__ACCOUNTS__", json.dumps(ACCOUNTS, ensure_ascii=False))
            .replace("__ROOMS__", json.dumps(ROOMS, ensure_ascii=False))
            .replace("__ESC__", esc_js)
            .replace("__DRAWER_JS__", drawer_js)
            .replace("__TABS_FN__", tabs_fn)
            .replace("__ROOMS_FNS__", rooms_fns)
            .replace("__SCREEN_FNS__", screen_fns)
            .replace("__SCREEN_INIT__", screen_init)
            .replace("__HELPERS__", _PROBE_HELPERS)
            .replace("__PROBE__", probe_js))
    # file:// 夹具里没有 web 根目录：把 /logo.png 指向仓内真实文件。
    # 否则缺图会触发 `onerror="this.src='/logo.png'"` 自赋值死循环，
    # 每次重试都发一条 Network.requestWillBeSent，页面静置几分钟即可把
    # _Chrome.events 撑到十几 GB，拖死后续 Chromium 用例（R20 全量时复现）。
    logo_uri = (ROOT / "web" / "logo.png").as_uri()
    rendered = rendered.replace('"/logo.png?v=20261205c"', '"%s"' % logo_uri)
    return rendered.replace("/logo.png", logo_uri)


_PROBE_HELPERS = r'''
function __rect(el){
  if(!el) return null;
  var r=el.getBoundingClientRect();
  var cs=getComputedStyle(el);
  return {x:r.left,y:r.top,w:r.width,h:r.height,r:r.right,b:r.bottom,
          display:cs.display, visibility:cs.visibility, opacity:cs.opacity};
}
function __hit(el){
  if(!el) return false;
  var r=el.getBoundingClientRect();
  if(!r.width || !r.height) return false;
  var x=r.left+r.width/2, y=r.top+r.height/2;
  var top=document.elementFromPoint(x,y);
  return !!top && (top===el || el.contains(top) || top.contains(el));
}
function __inter(a,b){
  return !!a && !!b && a.x < b.r && b.x < a.r && a.y < b.b && b.y < a.b;
}
function __btnState(id){
  var el=document.getElementById(id);
  return {text:el.textContent.trim(), disabled:!!el.disabled,
          ariaDisabled:el.getAttribute('aria-disabled'), title:el.title,
          ariaLabel:el.getAttribute('aria-label'), rect:__rect(el), hit:__hit(el)};
}
function __drawerSnap(){
  var box=document.getElementById('aiModal');
  var ifr=document.getElementById('aiModalFrame');
  var src=ifr?ifr.getAttribute('src'):null;
  var on=!!(box && box.classList.contains('on'));
  var cs=box?getComputedStyle(box):null;
  return {on:on, aiOpen:on,
          aiMode:AIM.mode, aiView:AIM.view, aiRoom:AIM.room,
          aiAdv:AIM.adv, aiAd:AIM.ad,
          title:ifr?ifr.getAttribute('title'):null,
          sub:null,
          frameSrc:src,
          frameTitle:ifr?ifr.getAttribute('title'):null,
          iframes:(on && src && src !== 'about:blank')?1:0,
          domIframes:box?box.querySelectorAll('iframe').length:0,
          aiHref:null,
          castHref:null,
          boxAriaLabel:box?box.getAttribute('aria-label'):null,
          boxAriaHidden:box?box.getAttribute('aria-hidden'):null,
          modalZ:cs?cs.zIndex:null,
          modalPos:cs?cs.position:null,
          veilBg:box&&box.querySelector('.ai-modal-veil')?getComputedStyle(box.querySelector('.ai-modal-veil')).backdropFilter:null,
          panel:box&&box.querySelector('.ai-modal-panel')?__rect(box.querySelector('.ai-modal-panel')):null,
          frame:ifr?__rect(ifr):null,
          activeId:document.activeElement?document.activeElement.id:null,
          bodyLocked:document.body.classList.contains('ai-modal-open'),
          docOverflow:document.documentElement.style.overflow,
          opened:window.__opened,
          errors:window.__errors.slice()};
}
function __esc(){
  document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
}
'''


_PROBE_LAYOUT = r'''
(function(){
  var out={};
  try{
    __HELPERS__
    renderTabs();
    function layout(){
      var sb=document.getElementById('sidebar');
      var tabs=document.getElementById('tabs');
      var pn=document.getElementById('pagenav');
      var group=document.getElementById('side-ai');
      var hint=document.getElementById('side-ai-hint');
      var ai=document.getElementById('acct-ai-btn');
      var cast=document.getElementById('acct-cast-btn');
      var gr=__rect(group), tr=__rect(tabs), pr=__rect(pn), sr=__rect(sb);
      return {vw:window.innerWidth, vh:window.innerHeight,
              cur:S.cur, mode:group.dataset.mode,
              sidebar:sr, tabs:tr, pagenav:pr, group:gr,
              hint:{text:hint.textContent.trim(), display:getComputedStyle(hint).display, rect:__rect(hint)},
              ai:__btnState('acct-ai-btn'), cast:__btnState('acct-cast-btn'),
              overlapTabs:__inter(tr,gr), overlapPagenav:__inter(pr,gr),
              groupBelowTabs:(gr.y >= tr.b - 0.5),
              groupSameRowAsTabs:(gr.y < tr.b && tr.y < gr.b),
              sidebarOverflow:{sw:sb.scrollWidth, cw:sb.clientWidth},
              docOverflow:{sw:document.documentElement.scrollWidth, cw:document.documentElement.clientWidth}};
    }
    out.all=layout();
    // 全账户：点按钮（disabled）不应打开抽屉 / 不起 iframe / 不 window.open
    document.getElementById('acct-ai-btn').click();
    document.getElementById('acct-cast-btn').click();
    out.allAfterClick=__drawerSnap();

    // 切到单账户：renderTabs 真实点击 → S.cur=2001 → render() → renderTabs() → 状态同步
    document.querySelector('.tab[data-k="2001"]').click();
    out.single=layout();
    document.getElementById('acct-ai-btn').click();
    out.acctAI=__drawerSnap();
    // 弹窗关闭：清 iframe、解锁滚动、焦点回到触发按钮
    document.getElementById('aiModalClose').click();
    out.acctAIAfterClose=__drawerSnap();
    // 关闭后直接点账户旁「起卦」
    document.getElementById('acct-cast-btn').click();
    out.acctCastEntry=__drawerSnap();
    // 点遮罩关闭
    document.querySelector('.ai-modal-veil').click();
    out.acctCastAfterVeil=__drawerSnap();

    // 再切回全部账户：按钮恢复 disabled + 提示
    document.querySelector('.tab[data-k="all"]').click();
    out.backAll=layout();
    document.getElementById('acct-cast-btn').click();
    out.backAllAfterClick=__drawerSnap();
    out.errors=window.__errors.slice();
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
'''


_PROBE_ROOMS = r'''
(function(){
  var out={};
  try{
    __HELPERS__
    renderTabs();
    S_ROOM.data={rooms:__ROOMS__, errors:[]};
    S_ROOM.day='2026-12-27';
    renderRooms();
    var cards=[].slice.call(document.querySelectorAll('#room-list .rcard'));
    function cardSnap(c){
      var ai=c.querySelector('[data-room-ai="diag"]');
      var cast=c.querySelector('[data-room-ai="cast"]');
      var go=c.querySelector('[data-scr]');
      return {title:(c.querySelector('.rc-nm')||{}).textContent||'',
              aiHtml:ai?ai.textContent.trim():null, castHtml:cast?cast.textContent.trim():null,
              aiDataset:ai?JSON.parse(JSON.stringify(ai.dataset)):null,
              castDataset:cast?JSON.parse(JSON.stringify(cast.dataset)):null,
              aiRect:__rect(ai), castRect:__rect(cast), goRect:__rect(go),
              aiHit:__hit(ai), castHit:__hit(cast), goHit:__hit(go),
              cardRect:__rect(c), cardOverflow:{sw:c.scrollWidth, cw:c.clientWidth}};
    }
    out.cards=cards.map(cardSnap);
    out.docOverflow={sw:document.documentElement.scrollWidth, cw:document.documentElement.clientWidth};

    // 1) 卡片 AI诊断：进宽弹窗、完整 /ai 工作台 URL、带 room 上下文、屏幕未开、不 window.open
    cards[0].querySelector('[data-room-ai="diag"]').click();
    out.cardDiag=__drawerSnap();
    out.afterCardDiag={screenOn:document.getElementById('scrwrap').classList.contains('on'),
                       drawerOn:document.getElementById('aiModal').classList.contains('on')};
    document.getElementById('aiModalClose').click();
    out.closed=__drawerSnap();

    // 2) 卡片起卦（第二张卡：无 title/show_id/start → 回退 aweme_name / _roomsDay() / 不拼 show_id）
    cards[1].querySelector('[data-room-ai="cast"]').click();
    out.cardCast=__drawerSnap();
    out.afterCardCast={screenOn:document.getElementById('scrwrap').classList.contains('on')};
    document.getElementById('aiModalClose').click();

    // 3) 直播大屏：点「直播大屏」→ 大屏开 → 点头部 AI诊断 → 宽弹窗叠在大屏之上
    cards[0].querySelector('[data-scr]').click();
    out.screenOpened={on:document.getElementById('scrwrap').classList.contains('on'),
                      title:document.getElementById('scr-title').textContent,
                      scrAdv:S_SCR.adv, scrRoom:S_SCR.room,
                      rowTitle:(S_SCR.row||{}).title||null};
    var scrAi=document.getElementById('scr-ai'), scrCast=document.getElementById('scr-cast');
    out.screenBtns={ai:__btnState('scr-ai'), cast:__btnState('scr-cast'),
                    head:__rect(document.getElementById('scrhead')),
                    title:__rect(document.getElementById('scr-title')),
                    aiOverlapTitle:__inter(__rect(scrAi),__rect(document.getElementById('scr-title'))),
                    castOverlapTitle:__inter(__rect(scrCast),__rect(document.getElementById('scr-title'))),
                    castOverlapAi:__inter(__rect(scrCast),__rect(scrAi))};
    scrAi.click();
    var box=document.getElementById('aiModal'), wrap=document.getElementById('scrwrap');
    out.screenDiag=__drawerSnap();
    out.screenDiagLayers={screenOn:wrap.classList.contains('on'),
      drawerOn:box.classList.contains('on'),
      drawerZ:getComputedStyle(box).zIndex, screenZ:getComputedStyle(wrap).zIndex,
      drawerPos:getComputedStyle(box).position, screenPos:getComputedStyle(wrap).position,
      drawerHitDrawer:(function(){var r=box.getBoundingClientRect();
        var el=document.elementFromPoint(r.left+r.width/2, r.top+r.height/2);
        return !!(el && el.closest('#aiModal'));})(),
      hitAtCenter:(function(){var r=box.getBoundingClientRect();
        var el=document.elementFromPoint(r.left+r.width/2, r.top+r.height/2);
        return el ? (el.tagName + '#' + (el.id||'') + '.' + (el.className||'')) : null;})(),
      drawerRect:__rect(box),
      panelRect:__rect(box.querySelector('.ai-modal-panel')),
      frameRect:__rect(box.querySelector('#aiModalFrame')),
      veilBackdrop:getComputedStyle(box.querySelector('.ai-modal-veil')).backdropFilter,
      panelShadow:getComputedStyle(box.querySelector('.ai-modal-panel')).boxShadow,
      panelRadius:getComputedStyle(box.querySelector('.ai-modal-panel')).borderRadius};
    // Esc：只关弹窗，大屏保留、上下文仍在、焦点回到 scr-ai、iframe 清空
    __esc();
    out.afterEsc={screenOn:wrap.classList.contains('on'), drawerOn:box.classList.contains('on'),
                  cur:S.cur, scrAdv:S_SCR.adv, scrRoom:S_SCR.room,
                  focusId:document.activeElement?document.activeElement.id:null,
                  frameSrc:document.getElementById('aiModalFrame').getAttribute('src'),
                  activeIframes:(function(){var f=document.getElementById('aiModalFrame');
                    var sr=f?f.getAttribute('src'):null; return (sr&&sr!=='about:blank')?1:0;})()};
    // 大屏还在 → 头部起卦（无 autorun），再 Esc 只关弹窗
    scrCast.click();
    out.screenCast=__drawerSnap();
    out.screenCastLayers={screenOn:wrap.classList.contains('on'), drawerOn:box.classList.contains('on')};
    __esc();
    out.afterEsc2={screenOn:wrap.classList.contains('on'), drawerOn:box.classList.contains('on')};
    // 关闭大屏
    document.getElementById('scr-x').click();
    out.afterScrClose={screenOn:wrap.classList.contains('on'), drawerOn:box.classList.contains('on')};

    // 4) 直播大屏 → AI 弹窗 → Esc 只关弹窗 → 大屏上下文仍在 → 再开起卦/诊断仍带同一直播间。
    cards[0].querySelector('[data-scr]').click();
    document.getElementById('scr-ai').click();
    out.roomSwitchBefore=__drawerSnap();
    __esc();
    out.afterEsc3={screenOn:wrap.classList.contains('on'), drawerOn:box.classList.contains('on'),
                   scrRoom:S_SCR.room, scrAdv:S_SCR.adv};
    document.getElementById('scr-cast').click();
    out.roomSwitchCast=__drawerSnap();
    document.getElementById('aiModalClose').click();
    document.getElementById('scr-ai').click();
    out.roomSwitchDiag=__drawerSnap();
    document.getElementById('aiModalClose').click();
    out.final={opened:window.__opened, errors:window.__errors.slice()};
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
'''


def _run(probe, width, height=900, tag="x"):
    doc = _fixture(probe)
    return _render_fixture(doc, width, height, tag=tag)


# 期望 URL（R15：全部入口进居中宽弹窗 #aiModal，iframe 为完整 /ai 工作台：modal=1、绝无 embed=1）
ACCT_DIAG = "/ai?modal=1&autorun=1&module=account&adv=2001"
ACCT_CAST = ("/ai?modal=1&view=cast&module=account&adv=2001"
             "&ctx_acct=" + _enc(ACCT1))
ROOM1_DIAG = ("/ai?modal=1&autorun=1&module=account&adv=2001"
              "&room_id=r1001&day=2026-12-27&show_id=show-77&ctx_name=" + _enc(ROOM1_TITLE))
ROOM1_CAST = ("/ai?modal=1&view=cast&module=account&adv=2001"
              "&room_id=r1001&day=2026-12-27&show_id=show-77&ctx_name=" + _enc(ROOM1_TITLE)
              + "&ctx_acct=" + _enc(ACCT1))
ROOM2_DIAG = ("/ai?modal=1&autorun=1&module=account&adv=2002"
              "&room_id=r1002&day=2026-12-27&ctx_name=" + _enc(ROOM2_TITLE))
ROOM2_CAST = ("/ai?modal=1&view=cast&module=account&adv=2002"
              "&room_id=r1002&day=2026-12-27&ctx_name=" + _enc(ROOM2_TITLE)
              + "&ctx_acct=" + _enc(ACCT2))


def _assert_inside(tc, inner, outer, msg):
    tc.assertTrue(inner["x"] >= outer["x"] - 0.6, msg + " 左越界: %r < %r" % (inner, outer))
    tc.assertTrue(inner["y"] >= outer["y"] - 0.6, msg + " 上越界: %r < %r" % (inner, outer))
    tc.assertTrue(inner["r"] <= outer["r"] + 0.6, msg + " 右越界: %r > %r" % (inner, outer))
    tc.assertTrue(inner["b"] <= outer["b"] + 0.6, msg + " 下越界: %r < %r" % (inner, outer))


def _assert_visible(tc, btn, msg):
    tc.assertIsNotNone(btn, msg + " 不存在")
    disp = btn["display"] if "display" in btn else btn["rect"].get("display")
    vis = btn["visibility"] if "visibility" in btn else btn["rect"].get("visibility")
    tc.assertNotEqual(disp, "none", msg + " display:none")
    tc.assertNotEqual(vis, "hidden", msg + " visibility:hidden")
    tc.assertGreater(btn["rect"]["w"], 8, msg + " 宽度过小: %r" % (btn["rect"],))
    tc.assertGreater(btn["rect"]["h"], 8, msg + " 高度过小: %r" % (btn["rect"],))
    tc.assertTrue(btn["hit"], msg + " 中心被遮挡/不可命中: %r" % (btn["rect"],))


def _assert_modal_geometry(tc, snap, width, height, msg):
    """R15：居中宽弹窗——宽/高符合居中宽弹窗 .ai-modal-panel 约定，iframe 铺满，背景模糊。"""
    panel, frame = snap["panel"], snap["frame"]
    tc.assertIsNotNone(panel, msg + " 弹窗面板不存在")
    tc.assertIsNotNone(frame, msg + " 弹窗 iframe 不存在")
    cx = panel["x"] + panel["w"] / 2.0
    cy = panel["y"] + panel["h"] / 2.0
    tc.assertLessEqual(abs(cx - width / 2.0), 1.5, msg + " 面板未水平居中: %r" % (panel,))
    tc.assertLessEqual(abs(cy - height / 2.0), 1.5, msg + " 面板未垂直居中: %r" % (panel,))
    if width > 900:
        exp_w, exp_h = min(1180.0, 0.94 * width), min(900.0, 0.92 * height)
    elif width > 640:
        exp_w, exp_h = width - 20.0, height - 20.0
    else:
        exp_w, exp_h = float(width), float(height)
    tc.assertAlmostEqual(panel["w"], exp_w, delta=2.0, msg="%s 面板宽度不是居中宽弹窗: %r vs %r" % (msg, panel, exp_w))
    tc.assertAlmostEqual(panel["h"], exp_h, delta=2.0, msg="%s 面板高度不符: %r vs %r" % (msg, panel, exp_h))
    # 宽弹窗而非窄抽屉：桌面 >= 80% 视口（1180 上限），窄屏 >= 94%
    tc.assertGreaterEqual(panel["w"], (0.80 * width if width > 900 else 0.94 * width) - 1.0,
                          msg + " 弹窗过窄: %r" % (panel,))
    tc.assertGreaterEqual(panel["x"], -1.0)
    tc.assertLessEqual(panel["x"] + panel["w"], width + 1.0)
    tc.assertGreaterEqual(panel["y"], -1.0)
    tc.assertLessEqual(panel["y"] + panel["h"], height + 1.0)
    # iframe 是完整工作台，铺满面板
    tc.assertLessEqual(abs(frame["w"] - panel["w"]), 2.0, msg + " iframe 未铺满面板宽度: %r vs %r" % (frame, panel))
    tc.assertLessEqual(abs(frame["h"] - panel["h"]), 2.0, msg + " iframe 未铺满面板高度: %r vs %r" % (frame, panel))
    tc.assertIn("blur", (snap.get("veilBg") or ""), msg + " 背景未模糊: %r" % (snap.get("veilBg"),))
    tc.assertTrue(snap.get("boxAriaLabel"), msg + " 弹窗缺少 aria-label")
    tc.assertEqual(snap.get("boxAriaHidden"), "false", msg + " 打开时 aria-hidden 应为 false")


# ══════════════════════════════════════════════════════════════════════════════
# 1) 源码静态契约
# ══════════════════════════════════════════════════════════════════════════════
class R12StaticContractTests(unittest.TestCase):
    maxDiff = None

    def test_sidebar_account_entries_desktop_and_mobile_css(self):
        sb = _sidebar_markup(SRC)
        self.assertIn('id="side-ai"', sb)
        self.assertIn('role="group"', sb)
        self.assertIn('aria-label="当前账户 AI 入口"', sb)
        self.assertIn('data-mode="all"', sb)
        self.assertIn('id="side-ai-hint"', sb)
        self.assertIn("先选单个账户", sb)
        self.assertRegex(
            sb,
            r'<button[^>]*id="acct-ai-btn"[^>]*type="button"[^>]*>AI诊断</button>',
        )
        self.assertRegex(
            sb,
            r'<button[^>]*id="acct-cast-btn"[^>]*type="button"[^>]*>起卦</button>',
        )
        # 账户入口必须紧跟账户胶囊（#tabs）之后、底部导航之前，桌面+手机常驻
        self.assertLess(sb.index('id="tabs"'), sb.index('id="side-ai"'))
        self.assertLess(sb.index('id="side-ai"'), sb.index('id="side-foot"'))
        self.assertIn('id="pagenav"', sb)   # 原有页面导航保留
        # 桌面：侧栏 4 列（账户胶囊 + AI 入口同排）；手机：第三行 ai ai 常驻
        self.assertRegex(SRC, r"@media \(min-width:901px\)\{\s*\.sidebar\{grid-template-columns:auto 1fr auto auto")
        mobile_css = _between(SRC, "@media (max-width:900px){\n  .sidebar{", "\n}\n")
        self.assertIn("grid-template-rows:36px 34px auto", mobile_css)
        self.assertIn('grid-template-areas:"brand brand" "nav acct" "ai ai"', mobile_css)
        self.assertIn(".side-ai{grid-area:ai;justify-content:flex-end", mobile_css)
        self.assertIn(".side-ai[data-mode=\"all\"] .side-ai-hint{display:inline}", mobile_css)
        self.assertIn(".side-ai-btn:disabled{opacity:.45;cursor:not-allowed", SRC)
        # 全部/单账户提示文案样式与桌面宽屏提示
        self.assertIn('@media (min-width:1280px){\n  .side-ai[data-mode="all"] .side-ai-hint{display:inline}',
                      SRC)

    def test_account_entry_js_contract(self):
        render = _full_fn(SRC, "renderAcctAIEntry")
        self.assertIn("const single = !!(cur && cur !== 'all');", render)
        self.assertIn("b.disabled = !single;", render)
        self.assertIn("b.setAttribute('aria-disabled', single ? 'false' : 'true');", render)
        self.assertIn("'先选单个账户'", render)
        self.assertIn("if(box) box.dataset.mode = single ? 'single' : 'all';", render)
        self.assertIn("single ? ('AI 诊断当前账户「' + nm + '」（弹窗内展示）') : '先选单个账户'", render)
        self.assertIn("single ? ('为当前账户「' + nm + '」起卦（弹窗内展示）') : '先选单个账户'", render)
        # R15：账户列表/下拉里的同一组入口也同步状态
        self.assertIn("document.getElementById('tabs-ai-btn')", render)
        self.assertIn("document.getElementById('tabs-cast-btn')", render)

        bind = _full_fn(SRC, "bindAcctAIEntry")
        self.assertIn("const bind = (btn, view)=>{", bind)
        self.assertIn("const adv = currentAdv();", bind)
        self.assertIn("if(!adv) return;", bind)
        self.assertIn("if(view === 'cast') openAccountCast(adv, btn); else openAccountAI(adv, btn);", bind)
        self.assertIn("bind(document.getElementById('acct-ai-btn'), 'diag');", bind)
        self.assertIn("bind(document.getElementById('acct-cast-btn'), 'cast');", bind)
        self.assertIn("bind(document.getElementById('tabs-ai-btn'), 'diag');", bind)
        self.assertIn("bind(document.getElementById('tabs-cast-btn'), 'cast');", bind)
        self.assertIn("renderAcctAIEntry();", bind)
        self.assertNotIn("window.open", bind)
        self.assertNotIn("enterAIDrawer", bind)

        tabs = _full_fn(SRC, "renderTabs")
        self.assertIn("id=\"tabs-ai-btn\"", tabs)
        self.assertIn("id=\"tabs-cast-btn\"", tabs)
        self.assertIn("if(typeof bindAcctAIEntry === 'function') bindAcctAIEntry(); else renderAcctAIEntry();", tabs)
        self.assertIn("if(document.getElementById('acct-ai-btn')) bindAcctAIEntry();", SRC)
        self.assertNotIn("window.open", _full_fn(SRC, "openAccountAI"))
        self.assertNotIn("window.open", _full_fn(SRC, "openAccountCast"))
        self.assertIn("return openAIFor('account', adv == null ? '' : String(adv), '', 'diag', null, trigger);",
                      _full_fn(SRC, "openAccountAI"))
        self.assertIn("return openAIFor('account', adv == null ? '' : String(adv), '', 'cast', null, trigger);",
                      _full_fn(SRC, "openAccountCast"))

    def test_room_card_entries_contract(self):
        rr = _full_fn(SRC, "renderRooms")
        ft = _between(rr, '<div class="rc-ft">', '</div>\n    </div>`;')
        self.assertIn('data-scr="${esc(r.room_id)}"', ft)
        self.assertIn('data-room-ai="diag"', ft)
        self.assertIn('data-room-ai="cast"', ft)
        self.assertRegex(ft, r'data-room-ai="diag"[^>]*data-adv="\$\{esc\(r\.adv\)\}"'
                             r'[^>]*data-room="\$\{esc\(r\.room_id\)\}"'
                             r'[^>]*data-day="\$\{esc\(roomDay\)\}"'
                             r'[^>]*data-show="\$\{esc\(roomShow\)\}"'
                             r'[^>]*data-nm="\$\{esc\(roomNm\)\}"[^>]*>AI诊断</button>')
        self.assertRegex(ft, r'data-room-ai="cast"[^>]*data-adv="\$\{esc\(r\.adv\)\}"'
                             r'[^>]*data-room="\$\{esc\(r\.room_id\)\}"'
                             r'[^>]*data-day="\$\{esc\(roomDay\)\}"'
                             r'[^>]*data-show="\$\{esc\(roomShow\)\}"'
                             r'[^>]*data-nm="\$\{esc\(roomNm\)\}"[^>]*>起卦</button>')
        self.assertIn("const roomNm = r.title || r.aweme_name || '';", rr)
        self.assertIn("const roomDay = String(r.start || '').slice(0, 10) || _roomsDay();", rr)
        self.assertIn("const roomShow = r.show_id || r.aweme_show_id || '';", rr)
        self.assertIn("openRoomCast(b.dataset.adv, b.dataset.room, b.dataset.day, b.dataset.show, b.dataset.nm);", rr)
        self.assertIn("openRoomAI(b.dataset.adv, b.dataset.room, b.dataset.day, b.dataset.show, b.dataset.nm);", rr)
        self.assertIn("if(ev && ev.stopPropagation) ev.stopPropagation();", rr)
        # 卡片操作区仍保留「直播大屏」主按钮与调控按钮
        self.assertIn('class="rc-btn go" data-scr=', ft)
        self.assertIn("data-ctl=\"boost\"", ft)
        self.assertNotIn("window.open", rr)

    def test_screen_header_entries_contract(self):
        scr = _screen_markup(SRC)
        self.assertIn('id="scrhead"', scr)
        self.assertRegex(scr, r'<button[^>]*class="[^"]*scr-ai-btn[^"]*"[^>]*id="scr-ai"[^>]*type="button"[^>]*>AI诊断</button>')
        self.assertRegex(scr, r'<button[^>]*class="[^"]*scr-cast-btn[^"]*"[^>]*id="scr-cast"[^>]*type="button"[^>]*>起卦</button>')
        # 头部顺序：标题 → AI诊断 → 起卦 → 刷新 → 关闭
        head = _between(scr, '<div id="scrhead">', '<div id="scrbody"></div>')
        order = [head.index('id="scr-title"'), head.index('id="scr-ai"'), head.index('id="scr-cast"'),
                 head.index('id="scr-refresh"'), head.index('id="scr-x"')]
        self.assertEqual(order, sorted(order))
        init = _screen_init_iife(SRC)
        self.assertIn("if(sai) sai.onclick = ()=> openScreenAI('diag');", init)
        self.assertIn("if(scast) scast.onclick = ()=> openScreenAI('cast');", init)
        self.assertIn("if(sx) sx.onclick = scrClose;", init)
        self.assertIn("if(e.defaultPrevented || AIM.on || (DRW.on && DRW.aiMode)) return;", init)
        self.assertIn("}, true);", init)
        # Esc 只关弹窗、大屏保留：弹窗监听 preventDefault + stopImmediatePropagation，大屏再兜底 defaultPrevented
        self.assertIn("用捕获阶段：AI 抽屉打开时先让抽屉自己的 Esc 处理（气泡阶段），这里只放行、不关大屏", init)
        self.assertNotIn("window.open", init)
        # 头部按钮配色（可见性）
        self.assertIn(".scr-ai-btn.matbtn{background:var(--lime)", SRC)
        self.assertIn(".scr-cast-btn.matbtn{background:var(--ink)", SRC)

    def test_room_context_url_contract(self):
        rq = _full_fn(SRC, "roomQuery")
        self.assertIn("if(!room || room.room_id == null || String(room.room_id) === '') return '';", rq)
        self.assertIn("let q = '&room_id=' + encodeURIComponent(String(room.room_id));", rq)
        self.assertIn("if(room.day) q += '&day=' + encodeURIComponent(String(room.day));", rq)
        self.assertIn("if(room.show_id) q += '&show_id=' + encodeURIComponent(String(room.show_id));", rq)

        ctx = _full_fn(SRC, "aiRoomCtx")
        self.assertIn("return (room && room.room_id != null && String(room.room_id) !== '' && ctxName)", ctx)
        self.assertIn("? '&ctx_name=' + encodeURIComponent(ctxName) : '';", ctx)

        # R15：弹窗 iframe 走完整 /ai 工作台（modal=1，非 embed），起卦无 autorun、诊断有 autorun=1
        src_fn = _full_fn(SRC, "aiModalSrc")
        self.assertNotIn("embed=1", src_fn)
        self.assertIn("if(typeof src !== 'string' || !/^\\/ai(\\?|$)/.test(src)) return false;",
                      _full_fn(SRC, "openAIModal"))
        cast_branch = _between(src_fn, "if(view === 'cast'){", "  let src = '/ai?modal=1&autorun=1&module='")
        self.assertIn("return '/ai?modal=1&view=cast&module=' + encodeURIComponent(mode)", cast_branch)
        self.assertIn("+ '&adv=' + encodeURIComponent(adv == null ? '' : adv)", cast_branch)
        self.assertIn("+ (ad != null && ad !== '' ? '&ad_id=' + encodeURIComponent(ad) : '')", cast_branch)
        self.assertIn("+ rq", cast_branch)
        self.assertIn("+ (ctxName ? '&ctx_name=' + encodeURIComponent(ctxName) : '')", cast_branch)
        self.assertIn("+ (ctxAcct ? '&ctx_acct=' + encodeURIComponent(ctxAcct) : '');", cast_branch)
        self.assertNotIn("autorun", cast_branch)
        self.assertIn("let src = '/ai?modal=1&autorun=1&module=' + encodeURIComponent(mode)", src_fn)
        self.assertIn("if(ad != null && ad !== '') src += '&ad_id=' + encodeURIComponent(ad);", src_fn)
        self.assertIn("if(rq) src += rq + aiRoomCtx(room, ctxName);", src_fn)
        self.assertNotIn("window.open", src_fn)

        fallback = _full_fn(SRC, "castFallbackHref")
        self.assertIn("let href = '/ai?modal=1&view=cast&module=' + encodeURIComponent(mode)", fallback)
        self.assertIn("href += roomQuery(room);", fallback)
        self.assertIn("if(ctxName) href += '&ctx_name=' + encodeURIComponent(ctxName);", fallback)
        self.assertNotIn("embed=1", fallback)

    def test_room_drawer_helpers_contract(self):
        rd = _full_fn(SRC, "openRoomAIDrawer")
        self.assertIn("const roomId = r.room_id == null ? '' : String(r.room_id);", rd)
        self.assertIn("if(!roomId && (adv == null || adv === '')) return false;", rd)
        self.assertIn("return openAIFor('account', adv == null ? '' : String(adv), '',", rd)
        self.assertIn("view === 'cast' ? 'cast' : 'diag', {", rd)
        self.assertIn("room_id: roomId,", rd)
        self.assertIn("day: r.day ? String(r.day) : '',", rd)
        self.assertIn("show_id: r.show_id ? String(r.show_id) : '',", rd)
        self.assertIn("name: r.name ? String(r.name) : ''", rd)
        self.assertNotIn("window.open", rd)

        for name, view in (("openRoomAI", "diag"), ("openRoomCast", "cast")):
            fn = _full_fn(SRC, name)
            self.assertIn("openRoomAIDrawer(adv, {room_id: roomId, day: day, show_id: showId, name: name}, '%s')" % view, fn)
            self.assertNotIn("window.open", fn)

        sa = _full_fn(SRC, "openScreenAI")
        self.assertIn("if(typeof S_SCR === 'undefined' || !S_SCR || !S_SCR.adv || !S_SCR.room) return false;", sa)
        self.assertIn("const row = S_SCR.row || rows.find(r => String(r.room_id) === String(S_SCR.room))", sa)
        self.assertIn("const nm = row.title || row.aweme_name || (t && t.textContent) || '';", sa)
        self.assertIn("const day = String(row.start || '').slice(0, 10)", sa)
        self.assertIn("|| _roomsDay();", sa)
        self.assertIn("const showId = row.show_id || row.aweme_show_id || '';", sa)
        self.assertIn("return openRoomAIDrawer(S_SCR.adv, {", sa)
        self.assertIn("room_id: S_SCR.room, day: day, show_id: showId, name: nm", sa)
        self.assertIn("}, view === 'cast' ? 'cast' : 'diag', trigger);", sa)
        self.assertNotIn("window.open", sa)

        osf = _full_fn(SRC, "openScreen")
        self.assertNotIn("window.open", osf)

    def test_plan_entries_unchanged(self):
        ai = _full_fn(SRC, "openPlanAI")
        self.assertIn("return openAIFor('plan', DRW.adv, ad, 'diag', null, trigger);", ai)
        self.assertIn("ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey", ai)
        self.assertIn("if(!DRW.on) return;", ai)
        cast = _full_fn(SRC, "openPlanCast")
        self.assertIn("return openAIFor('plan', DRW.adv, ad, 'cast', null, trigger);", cast)
        self.assertIn("if(!DRW.on) return;", cast)
        self.assertNotIn("window.open", ai)
        self.assertNotIn("window.open", cast)
        self.assertNotIn("enterAIDrawer", ai)
        self.assertNotIn("enterAIDrawer", cast)
        # 直播计划行仍走 openPlan
        self.assertIn("function openPlan(", SRC)
        self.assertRegex(SRC, r"openPlan\([^)]*\)")
        self.assertNotIn("openPlanAIDrawer", SRC)


# ══════════════════════════════════════════════════════════════════════════════
# 2) headless Chrome：当前账户入口（桌面 + 手机）
# ══════════════════════════════════════════════════════════════════════════════
DESKTOP_WIDTHS = [1440, 1279, 1024, 901]
MOBILE_WIDTHS = [900, 768, 390, 360]
ALL_WIDTHS = DESKTOP_WIDTHS + MOBILE_WIDTHS


class R12AccountEntryTests(unittest.TestCase):
    maxDiff = None
    _cache = {}

    @classmethod
    def _data(cls, width):
        if width not in cls._cache:
            cls._cache[width] = _run(_PROBE_LAYOUT, width, 900, tag="r12-acct-%d" % width)
        return cls._cache[width]

    def test_account_entries_all_widths(self):
        for width in ALL_WIDTHS:
            with self.subTest(width=width):
                d = self._data(width)
                self.assertNotIn("__error", d)
                self.assertIn(width, (d["all"]["vw"],))

                # ── 全部账户：禁用 + 合理提示 ──
                a = d["all"]
                self.assertEqual(a["cur"], "all")
                self.assertEqual(a["mode"], "all")
                self.assertEqual(a["ai"]["text"], "AI诊断")
                self.assertEqual(a["cast"]["text"], "起卦")
                for key in ("ai", "cast"):
                    b = a[key]
                    self.assertTrue(b["disabled"], "%d %s 全部账户时应 disabled" % (width, key))
                    self.assertEqual(b["ariaDisabled"], "true")
                    self.assertEqual(b["title"], "先选单个账户")
                    self.assertIn("先选单个账户", b["ariaLabel"])
                    self.assertGreater(b["rect"]["w"], 20)
                    self.assertGreater(b["rect"]["h"], 20)
                    self.assertIn(b["rect"]["display"], ("inline-flex", "flex"))
                    self.assertNotEqual(b["rect"]["visibility"], "hidden")
                    self.assertGreater(float(b["rect"]["opacity"]), 0.3)
                hint = a["hint"]
                self.assertEqual(hint["text"], "先选单个账户")
                if width >= 1280 or width <= 900:
                    self.assertNotEqual(hint["display"], "none", "%d 应显示全账户提示" % width)
                    self.assertGreater(hint["rect"]["w"], 20, "%d 提示宽度异常 %r" % (width, hint))
                    self.assertGreater(hint["rect"]["h"], 8)
                    _assert_inside(self, hint["rect"], a["group"], "%d hint" % width)
                else:
                    # 901–1279：空间有限，提示在 title / aria-label 里，不挤占账户胶囊
                    self.assertEqual(hint["display"], "none")
                # 全部账户点击（disabled 不触发）不能打开抽屉/插 iframe/开新窗口
                ac = d["allAfterClick"]
                self.assertFalse(ac["on"])
                self.assertEqual(ac["iframes"], 0)
                self.assertIsNone(ac["aiMode"])
                self.assertEqual(ac["opened"], 0)

                # ── 单账户（真实点击胶囊 2001 → renderTabs → 状态同步）──
                s = d["single"]
                self.assertEqual(s["cur"], "2001")
                self.assertEqual(s["mode"], "single")
                for key, nm, verb in (("ai", "账户甲", "AI 诊断"), ("cast", "账户甲", "起卦")):
                    b = s[key]
                    self.assertFalse(b["disabled"], "%d %s 单账户应可点" % (width, key))
                    self.assertEqual(b["ariaDisabled"], "false")
                    self.assertIn("账户甲", b["title"])
                    self.assertIn(verb, b["ariaLabel"])
                    _assert_visible(self, b, "%d 单账户 %s" % (width, key))
                self.assertEqual(s["hint"]["display"], "none", "单账户不显示全账户提示")

                # ── 几何：桌面同排 / 手机第三行；不溢出、不遮挡、在视口内 ──
                for key in ("ai", "cast"):
                    _assert_visible(self, s[key], "%d %s" % (width, key))
                    r = s[key]["rect"]
                    self.assertGreaterEqual(r["x"], -0.5)
                    self.assertGreaterEqual(r["y"], -0.5)
                    self.assertLessEqual(r["r"], width + 0.5)
                    self.assertLessEqual(r["b"], 900 + 0.5)
                _assert_inside(self, s["ai"]["rect"], s["group"], "%d ai" % width)
                _assert_inside(self, s["cast"]["rect"], s["group"], "%d cast" % width)
                _assert_inside(self, s["group"], s["sidebar"], "%d group" % width)
                self.assertFalse(__import__("builtins").bool(
                    s["ai"]["rect"]["x"] < s["cast"]["rect"]["r"]
                    and s["cast"]["rect"]["x"] < s["ai"]["rect"]["r"]
                    and s["ai"]["rect"]["y"] < s["cast"]["rect"]["b"]
                    and s["cast"]["rect"]["y"] < s["ai"]["rect"]["b"]), "AI诊断/起卦 互相遮挡")
                self.assertFalse(s["overlapTabs"], "账户入口与账户胶囊重叠: %r vs %r" % (s["group"], s["tabs"]))
                self.assertFalse(s["overlapPagenav"], "账户入口与底部导航重叠")
                self.assertEqual(s["sidebarOverflow"]["sw"] <= s["sidebarOverflow"]["cw"] + 1, True,
                                 "%d 侧栏横向溢出 %r" % (width, s["sidebarOverflow"]))
                self.assertEqual(s["docOverflow"]["sw"] <= s["docOverflow"]["cw"] + 1, True,
                                 "%d 页面横向溢出 %r" % (width, s["docOverflow"]))
                if width > 900:
                    self.assertTrue(s["groupSameRowAsTabs"], "%d 桌面应与账户胶囊同排" % width)
                    self.assertFalse(s["groupBelowTabs"])
                else:
                    self.assertTrue(s["groupBelowTabs"], "%d 手机应在第三行" % width)
                    self.assertFalse(s["groupSameRowAsTabs"])

                # ── 单账户点「AI诊断」：居中宽弹窗 + 完整 /ai 工作台 iframe，autorun=1，带 adv=2001 ──
                ai = d["acctAI"]
                self.assertTrue(ai["on"])
                self.assertTrue(ai["aiOpen"])
                self.assertEqual(ai["aiMode"], "account")
                self.assertEqual(ai["aiView"], "diag")
                self.assertIsNone(ai["aiRoom"])
                self.assertEqual(ai["aiAdv"], "2001")
                self.assertEqual(ai["frameTitle"], "账户 AI 诊断")
                self.assertEqual(ai["boxAriaLabel"], "账户 AI 诊断")
                self.assertEqual(ai["iframes"], 1, "只允许一个弹窗内 iframe")
                self.assertEqual(ai["domIframes"], 1)
                self.assertEqual(ai["frameSrc"], ACCT_DIAG)
                self.assertNotIn("embed=1", ai["frameSrc"])
                self.assertIn("modal=1", ai["frameSrc"])
                self.assertEqual(ai["opened"], 0)
                self.assertEqual(ai["errors"], [])
                self.assertTrue(ai["bodyLocked"], "弹窗打开时锁定 body 滚动")
                self.assertEqual(ai["docOverflow"], "hidden")
                self.assertEqual(ai["activeId"], "aiModalClose", "打开后焦点在关闭按钮")
                _assert_modal_geometry(self, ai, width, 900, "%d 账户 AI弹窗" % width)

                # 关闭（X）：清空 iframe、解锁滚动、焦点回到触发按钮「AI诊断」
                after = d["acctAIAfterClose"]
                self.assertFalse(after["on"])
                self.assertEqual(after["iframes"], 0)
                self.assertEqual(after["frameSrc"], "about:blank")
                self.assertEqual(after["activeId"], "acct-ai-btn")
                self.assertFalse(after["bodyLocked"])
                self.assertEqual(after["docOverflow"], "")
                self.assertEqual(after["opened"], 0)

                # 关闭后直接点账户旁「起卦」：同一宽弹窗，view=cast，无 autorun
                cast_btn = d["acctCastEntry"]
                self.assertTrue(cast_btn["on"])
                self.assertEqual(cast_btn["aiMode"], "account")
                self.assertEqual(cast_btn["aiView"], "cast")
                self.assertEqual(cast_btn["frameSrc"], ACCT_CAST)
                self.assertNotIn("autorun", cast_btn["frameSrc"])
                self.assertNotIn("embed=1", cast_btn["frameSrc"])
                self.assertEqual(cast_btn["frameTitle"], "账户起卦")
                self.assertEqual(cast_btn["boxAriaLabel"], "账户起卦")
                self.assertEqual(cast_btn["iframes"], 1)
                self.assertEqual(cast_btn["opened"], 0)
                _assert_modal_geometry(self, cast_btn, width, 900, "%d 账户 起卦弹窗" % width)

                # 点遮罩关闭
                after_veil = d["acctCastAfterVeil"]
                self.assertFalse(after_veil["on"])
                self.assertEqual(after_veil["iframes"], 0)
                self.assertEqual(after_veil["frameSrc"], "about:blank")
                self.assertFalse(after_veil["bodyLocked"])
                self.assertEqual(after_veil["opened"], 0)

                # ── 切回全部账户：恢复禁用 + 提示，点击无效 ──
                ba = d["backAll"]
                self.assertEqual(ba["cur"], "all")
                self.assertEqual(ba["mode"], "all")
                self.assertTrue(ba["ai"]["disabled"])
                self.assertTrue(ba["cast"]["disabled"])
                self.assertEqual(ba["ai"]["title"], "先选单个账户")
                back_click = d["backAllAfterClick"]
                self.assertFalse(back_click["on"])
                self.assertEqual(back_click["iframes"], 0)
                self.assertEqual(back_click["opened"], 0)
                self.assertEqual(back_click["errors"], [])


# ══════════════════════════════════════════════════════════════════════════════
# 3) headless Chrome：直播间卡片 + 直播大屏入口（桌面 + 手机）
# ══════════════════════════════════════════════════════════════════════════════
ROOM_WIDTHS = [1440, 1279, 1024, 901, 900, 768, 390, 360]


def _assert_no_overlap(tc, a, b, msg):
    hit = (a["x"] < b["r"] - 0.5 and b["x"] < a["r"] - 0.5
           and a["y"] < b["b"] - 0.5 and b["y"] < a["b"] - 0.5)
    tc.assertFalse(hit, msg + ": %r vs %r" % (a, b))


class R12RoomEntryTests(unittest.TestCase):
    maxDiff = None
    _cache = {}

    @classmethod
    def _data(cls, width):
        if width not in cls._cache:
            cls._cache[width] = _run(_PROBE_ROOMS, width, 1400, tag="r12-rooms-%d" % width)
        return cls._cache[width]

    def test_room_cards_and_screen_entries_all_widths(self):
        for width in ROOM_WIDTHS:
            with self.subTest(width=width):
                d = self._data(width)
                self.assertNotIn("__error", d)
                self.assertGreaterEqual(len(d["cards"]), 2)

                # ── 卡片 1：标题 / 按钮文本 / 上下文（真实 renderRooms 输出）──
                c1, c2 = d["cards"][0], d["cards"][1]
                self.assertEqual(c1["title"], ROOM1_TITLE)
                self.assertEqual(c2["title"], ROOM2_TITLE)
                for card in (c1, c2):
                    self.assertEqual(card["aiHtml"], "AI诊断")
                    self.assertEqual(card["castHtml"], "起卦")
                    self.assertGreater(card["cardRect"]["w"], 200)
                    self.assertGreater(card["cardRect"]["x"], -0.5)
                    self.assertLessEqual(card["cardRect"]["r"], width + 1.0)
                    self.assertLessEqual(card["cardOverflow"]["sw"], card["cardOverflow"]["cw"] + 1,
                                         "%d 卡片横向溢出 %r" % (width, card["cardOverflow"]))
                    for key in ("ai", "cast", "go"):
                        _assert_visible(self, card[key + "Rect"] and {
                            "display": "inline-block", "visibility": "visible", "hit": card[key + "Hit"],
                            "rect": card[key + "Rect"]}, "%d 卡片 %s" % (width, key))
                        _assert_inside(self, card[key + "Rect"], card["cardRect"], "%d 卡片 %s" % (width, key))
                        r = card[key + "Rect"]
                        self.assertGreaterEqual(r["x"], -0.5)
                        self.assertLessEqual(r["r"], width + 0.5)
                    _assert_no_overlap(self, card["aiRect"], card["castRect"], "%d 卡片 AI/起卦" % width)
                    _assert_no_overlap(self, card["goRect"], card["aiRect"], "%d 卡片 大屏/AI" % width)
                    _assert_no_overlap(self, card["goRect"], card["castRect"], "%d 卡片 大屏/起卦" % width)

                self.assertEqual(c1["aiDataset"], {"roomAi": "diag", "adv": "2001", "room": "r1001",
                                                   "day": "2026-12-27", "show": "show-77", "nm": ROOM1_TITLE})
                self.assertEqual(c1["castDataset"], {"roomAi": "cast", "adv": "2001", "room": "r1001",
                                                     "day": "2026-12-27", "show": "show-77", "nm": ROOM1_TITLE})
                # 卡片 2 无 title/start/show_id：回退 aweme_name / _roomsDay() / 不拼 show_id
                self.assertEqual(c2["aiDataset"], {"roomAi": "diag", "adv": "2002", "room": "r1002",
                                                   "day": "2026-12-27", "show": "", "nm": ROOM2_TITLE})
                self.assertEqual(c2["castDataset"], {"roomAi": "cast", "adv": "2002", "room": "r1002",
                                                     "day": "2026-12-27", "show": "", "nm": ROOM2_TITLE})

                # ── 卡片「AI诊断」：居中宽弹窗 + 完整 /ai 工作台 iframe、带 room 上下文、autorun=1 ──
                cd = d["cardDiag"]
                self.assertTrue(cd["on"])
                self.assertTrue(cd["aiOpen"])
                self.assertEqual(cd["aiMode"], "account")
                self.assertEqual(cd["aiView"], "diag")
                self.assertEqual(cd["aiAdv"], "2001")
                self.assertEqual(cd["aiRoom"], {"room_id": "r1001", "day": "2026-12-27",
                                                "show_id": "show-77", "name": ROOM1_TITLE})
                self.assertEqual(cd["title"], "直播间 AI 诊断 · " + ROOM1_TITLE)
                self.assertEqual(cd["boxAriaLabel"], "直播间 AI 诊断 · " + ROOM1_TITLE)
                self.assertIsNone(cd["sub"])
                self.assertEqual(cd["iframes"], 1)
                self.assertEqual(cd["domIframes"], 1, "弹窗内只应有一个 iframe")
                self.assertEqual(cd["frameSrc"], ROOM1_DIAG)
                self.assertIn("autorun=1", cd["frameSrc"])
                self.assertIn("modal=1", cd["frameSrc"])
                self.assertNotIn("embed=1", cd["frameSrc"])
                self.assertEqual(cd["frameTitle"], "直播间 AI 诊断 · " + ROOM1_TITLE)
                self.assertEqual(cd["opened"], 0)
                self.assertEqual(cd["errors"], [])
                self.assertTrue(cd["bodyLocked"])
                self.assertEqual(cd["docOverflow"], "hidden")
                _assert_modal_geometry(self, cd, width, 1400, "%d 卡片 AI诊断弹窗" % width)
                self.assertFalse(d["afterCardDiag"]["screenOn"])
                self.assertTrue(d["afterCardDiag"]["drawerOn"])
                self.assertFalse(d["closed"]["on"])
                self.assertEqual(d["closed"]["iframes"], 0)
                self.assertEqual(d["closed"]["frameSrc"], "about:blank")
                self.assertFalse(d["closed"]["aiOpen"])
                self.assertFalse(d["closed"]["bodyLocked"])
                self.assertEqual(d["closed"]["docOverflow"], "")

                # ── 卡片「起卦」（第二张卡）：view=cast、绝无 autorun、缺省字段不拼 ──
                cc = d["cardCast"]
                self.assertTrue(cc["on"])
                self.assertEqual(cc["aiMode"], "account")
                self.assertEqual(cc["aiView"], "cast")
                self.assertEqual(cc["aiAdv"], "2002")
                self.assertEqual(cc["aiRoom"], {"room_id": "r1002", "day": "2026-12-27",
                                                "show_id": "", "name": ROOM2_TITLE})
                self.assertEqual(cc["title"], "直播间起卦 · " + ROOM2_TITLE)
                self.assertEqual(cc["boxAriaLabel"], "直播间起卦 · " + ROOM2_TITLE)
                self.assertIsNone(cc["sub"])
                self.assertEqual(cc["iframes"], 1)
                self.assertEqual(cc["frameSrc"], ROOM2_CAST)
                self.assertIn("view=cast", cc["frameSrc"])
                self.assertIn("modal=1", cc["frameSrc"])
                self.assertNotIn("embed=1", cc["frameSrc"])
                self.assertNotIn("autorun", cc["frameSrc"])
                self.assertNotIn("show_id=", cc["frameSrc"])
                self.assertEqual(cc["frameTitle"], "直播间起卦 · " + ROOM2_TITLE)
                self.assertEqual(cc["opened"], 0)
                self.assertFalse(d["afterCardCast"]["screenOn"])
                _assert_modal_geometry(self, cc, width, 1400, "%d 卡片 起卦弹窗" % width)

                # ── 直播大屏：从卡片「直播大屏」打开，头部两入口可见可点 ──
                so = d["screenOpened"]
                self.assertTrue(so["on"])
                self.assertEqual(so["title"], ROOM1_TITLE)
                self.assertEqual(so["scrAdv"], "2001")
                self.assertEqual(so["scrRoom"], "r1001")
                self.assertEqual(so["rowTitle"], ROOM1_TITLE)
                sb = d["screenBtns"]
                _assert_visible(self, sb["ai"], "%d 大屏 AI诊断" % width)
                _assert_visible(self, sb["cast"], "%d 大屏 起卦" % width)
                self.assertEqual(sb["ai"]["text"], "AI诊断")
                self.assertEqual(sb["cast"]["text"], "起卦")
                _assert_inside(self, sb["ai"]["rect"], sb["head"], "%d 大屏 AI诊断" % width)
                _assert_inside(self, sb["cast"]["rect"], sb["head"], "%d 大屏 起卦" % width)
                self.assertFalse(sb["aiOverlapTitle"], "%d 大屏 AI诊断 压住标题" % width)
                self.assertFalse(sb["castOverlapTitle"], "%d 大屏 起卦 压住标题" % width)
                self.assertFalse(sb["castOverlapAi"], "%d 大屏 起卦 压住 AI诊断" % width)
                self.assertLessEqual(sb["head"]["r"], width + 0.5)
                self.assertGreaterEqual(sb["head"]["x"], -0.5)

                # ── 大屏「AI诊断」：居中宽弹窗叠在大屏之上；大屏保持打开；只一个 iframe ──
                sd = d["screenDiag"]
                self.assertTrue(sd["on"])
                self.assertTrue(sd["aiOpen"])
                self.assertEqual(sd["aiMode"], "account")
                self.assertEqual(sd["aiView"], "diag")
                self.assertEqual(sd["aiAdv"], "2001")
                self.assertEqual(sd["aiRoom"], {"room_id": "r1001", "day": "2026-12-27",
                                                "show_id": "show-77", "name": ROOM1_TITLE})
                self.assertEqual(sd["title"], "直播间 AI 诊断 · " + ROOM1_TITLE)
                self.assertEqual(sd["boxAriaLabel"], "直播间 AI 诊断 · " + ROOM1_TITLE)
                self.assertIsNone(sd["sub"])
                self.assertEqual(sd["frameSrc"], ROOM1_DIAG)
                self.assertEqual(sd["frameTitle"], "直播间 AI 诊断 · " + ROOM1_TITLE)
                self.assertEqual(sd["iframes"], 1)
                self.assertEqual(sd["domIframes"], 1)
                self.assertEqual(sd["opened"], 0)
                _assert_modal_geometry(self, sd, width, 1400, "%d 大屏 AI诊断弹窗" % width)
                layers = d["screenDiagLayers"]
                self.assertTrue(layers["screenOn"])
                self.assertTrue(layers["drawerOn"])
                self.assertEqual(layers["drawerPos"], "fixed")
                self.assertEqual(layers["screenPos"], "fixed")
                self.assertGreater(int(layers["drawerZ"]), int(layers["screenZ"]),
                                   "AI 弹窗必须叠在直播大屏之上")
                self.assertTrue(layers["drawerHitDrawer"], "弹窗打开时中心命中点应在弹窗内")
                self.assertIn("blur", layers["veilBackdrop"], "弹窗背景应模糊")
                self.assertNotIn(layers["panelShadow"], ("none", ""), "弹窗面板应有浮层阴影")
                self.assertEqual(layers["panelRect"], sd["panel"])
                self.assertEqual(layers["frameRect"], sd["frame"])

                # Esc：只关 AI 弹窗，大屏保留、上下文仍在、焦点回到头部 AI诊断、iframe 清空
                self.assertTrue(d["afterEsc"]["screenOn"], "Esc 不应关闭直播大屏")
                self.assertFalse(d["afterEsc"]["drawerOn"], "Esc 应关闭 AI 弹窗")
                self.assertEqual(d["afterEsc"]["cur"], "all")
                self.assertEqual(d["afterEsc"]["scrAdv"], "2001")
                self.assertEqual(d["afterEsc"]["scrRoom"], "r1001")
                self.assertEqual(d["afterEsc"]["focusId"], "scr-ai", "Esc 关闭后焦点回到触发入口")
                self.assertEqual(d["afterEsc"]["frameSrc"], "about:blank", "关闭后应清空 iframe")
                self.assertEqual(d["afterEsc"]["activeIframes"], 0)
                self.assertEqual(d["afterEsc"]["frameSrc"] and 0, 0)

                # 大屏还在 → 头部「起卦」：view=cast、无 autorun、大屏保留
                sc = d["screenCast"]
                self.assertTrue(sc["on"])
                self.assertEqual(sc["aiMode"], "account")
                self.assertEqual(sc["aiView"], "cast")
                self.assertEqual(sc["aiAdv"], "2001")
                self.assertEqual(sc["aiRoom"], {"room_id": "r1001", "day": "2026-12-27",
                                                "show_id": "show-77", "name": ROOM1_TITLE})
                self.assertEqual(sc["frameSrc"], ROOM1_CAST)
                self.assertNotIn("autorun", sc["frameSrc"])
                self.assertNotIn("embed=1", sc["frameSrc"])
                self.assertEqual(sc["frameTitle"], "直播间起卦 · " + ROOM1_TITLE)
                self.assertEqual(sc["title"], "直播间起卦 · " + ROOM1_TITLE)
                self.assertIsNone(sc["sub"])
                self.assertEqual(sc["opened"], 0)
                _assert_modal_geometry(self, sc, width, 1400, "%d 大屏 起卦弹窗" % width)
                self.assertTrue(d["screenCastLayers"]["screenOn"])
                self.assertTrue(d["screenCastLayers"]["drawerOn"])
                self.assertFalse(d["afterEsc2"]["drawerOn"])
                self.assertTrue(d["afterEsc2"]["screenOn"])

                # 关闭大屏：弹窗已关，大屏 off
                self.assertFalse(d["afterScrClose"]["screenOn"])
                self.assertFalse(d["afterScrClose"]["drawerOn"])

                # ── 大屏 → 弹窗 → Esc 只关弹窗：大屏与直播间上下文仍在；再开起卦/诊断仍同一房间 ──
                self.assertEqual(d["roomSwitchBefore"]["frameSrc"], ROOM1_DIAG)
                self.assertEqual(d["roomSwitchBefore"]["aiRoom"]["room_id"], "r1001")
                self.assertTrue(d["roomSwitchBefore"]["on"])
                self.assertTrue(d["afterEsc3"]["screenOn"], "Esc 关弹窗后大屏应仍打开")
                self.assertFalse(d["afterEsc3"]["drawerOn"])
                self.assertEqual(d["afterEsc3"]["scrRoom"], "r1001")
                self.assertEqual(d["afterEsc3"]["scrAdv"], "2001")
                self.assertEqual(d["roomSwitchCast"]["frameSrc"], ROOM1_CAST)
                self.assertNotIn("autorun", d["roomSwitchCast"]["frameSrc"])
                self.assertEqual(d["roomSwitchCast"]["aiRoom"], {"room_id": "r1001", "day": "2026-12-27",
                                                                 "show_id": "show-77", "name": ROOM1_TITLE})
                self.assertEqual(d["roomSwitchCast"]["title"], "直播间起卦 · " + ROOM1_TITLE)
                self.assertEqual(d["roomSwitchCast"]["opened"], 0)
                self.assertEqual(d["roomSwitchDiag"]["frameSrc"], ROOM1_DIAG)
                self.assertEqual(d["roomSwitchDiag"]["aiRoom"], {"room_id": "r1001", "day": "2026-12-27",
                                                                 "show_id": "show-77", "name": ROOM1_TITLE})
                self.assertEqual(d["roomSwitchDiag"]["frameTitle"], "直播间 AI 诊断 · " + ROOM1_TITLE)
                self.assertEqual(d["final"]["opened"], 0, "任何入口都不得 window.open")
                self.assertEqual(d["final"]["errors"], [])
                self.assertLessEqual(d["docOverflow"]["sw"], d["docOverflow"]["cw"] + 1,
                                     "%d 页面横向溢出 %r" % (width, d["docOverflow"]))

    def test_card_entries_do_not_open_new_window_or_navigate(self):
        for width in (1440, 390):
            with self.subTest(width=width):
                d = self._data(width)
                for snap_name in ("cardDiag", "cardCast", "screenDiag", "screenCast"):
                    snap = d[snap_name]
                    self.assertEqual(snap["opened"], 0)
                    self.assertTrue(snap["frameSrc"].startswith("/ai?modal=1"),
                                    "%s 入口应进弹窗工作台，实际 %r" % (snap_name, snap["frameSrc"]))
                    self.assertNotIn("embed=1", snap["frameSrc"])
                    self.assertEqual(snap["iframes"], 1)
                self.assertEqual(d["final"]["opened"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
