# -*- coding: utf-8 -*-
"""R8 看板抽屉 AI 内嵌回归（只读真实 index.html 的源码/样式/DOM 片段）。

覆盖：
  1. 计划抽屉头「AI 诊断」不再 target=_blank，点击后在当前 #drawer 的 #drw-bd 里
     嵌 /ai?embed=1&autorun=1&module=plan&adv=<adv>&ad_id=<ad>（用真实抽屉 JS 跑合成夹具）。
  2. 账户行「AI」入口复用同一个 #drawer，嵌 /ai?embed=1&autorun=1&module=account&adv=<adv>；
     抽屉头显示账户 alias + 只读快照副标题；不触发账户行选择。
  3. AI 模式下 saveDrwScroll/closeDrawer 不把 iframe HTML 写进 DRW.cache；
     关闭/切回计划/换账户会清 iframe、恢复头部按钮与标题，计划再次打开仍是正常内容。
  4. 异步 loadCt/loadTrend/paintMat 的 aiMode/存在性守卫；iframe 在 390/899/900/1440 下吃满抽屉体。

不启动服务、不读取真实数据、不访问网络、不连真实模型；iframe src 指向 file:///ai 会加载失败，
这里只验收容器与状态（/ai?embed=1 页面由 r8-ai-page 另测）。缺少 Chrome 时跳过浏览器断言，
源码级断言保留。可选环境变量：QC_SKIP_CHROME=1、QC_CHROME_BIN=...
"""
import atexit
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "web" / "index.html"


def _source():
    return INDEX.read_text(encoding="utf-8")


def _style(source):
    matches = re.findall(r"<style[^>]*>(.*?)</style>", source, re.S)
    if len(matches) != 1:
        raise AssertionError("index.html 应只有一个内联 <style> 块，实际 %d" % len(matches))
    return matches[0]


def _between(text, start_marker, end_marker):
    start = text.index(start_marker)
    end = text.index(end_marker, start)
    return text[start:end]


def _func(source, name):
    """取顶层函数函数体（函数尾花括号在行首，内部嵌套块均缩进）。"""
    pattern = r"(?:async )?function " + re.escape(name) + r"\([^)]*\)\{(.*?)\n\}"
    m = re.search(pattern, source, re.S)
    if not m:
        raise AssertionError("找不到函数 %s" % name)
    return m.group(1)


def _drawer_markup(source):
    m = re.search(
        r'<div id="drawer" aria-hidden="true">.*?<div id="drw-bd"></div>\s*</div>',
        source,
        re.S,
    )
    if not m:
        raise AssertionError("找不到 #drawer 标记")
    return m.group(0)


def _drawer_js(source):
    return _between(source, "const DRW = {", "function toggleMat(ad, adv){")


def _modal_markup(source):
    m = re.search(
        r'<div id="aiModal" class="ai-modal" aria-hidden="true">.*?<iframe id="aiModalFrame"[^>]*></iframe>\s*</div>\s*</div>',
        source,
        re.S,
    )
    if not m:
        raise AssertionError("找不到 #aiModal 标记")
    return m.group(0)


def _esc_def(source):
    m = re.search(r"^const esc = .*$", source, re.M)
    if not m:
        raise AssertionError("找不到 esc 定义")
    return m.group(0)


def _render_table_js(source):
    return _between(source, "function renderTable(){", "function renderAuditTab(){")


# ── headless Chrome（复用 test_login_theme 的纯标准库 CDP 客户端） ──────────────
def _find_chrome():
    override = os.environ.get("QC_CHROME_BIN")
    candidates = [override] if override else []
    candidates += [
        shutil.which("google-chrome"),
        shutil.which("google-chrome-stable"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/usr/bin/google-chrome",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


_BROWSER = {}


def _get_browser():
    exe = _find_chrome()
    if os.environ.get("QC_SKIP_CHROME") == "1" or not exe:
        raise unittest.SkipTest("未启用/未找到本地 headless Chrome")
    if "chrome" not in _BROWSER:
        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        from test_login_theme import _Chrome
        tmp = tempfile.mkdtemp(prefix="qc-ui-r8-drawer-")
        os.makedirs(os.path.join(tmp, "profile"))
        chrome = _Chrome(exe, os.path.join(tmp, "profile"), timeout=20)
        _BROWSER.update({"chrome": chrome, "tmp": tmp})
        atexit.register(_close_browser)
    return _BROWSER["chrome"]


def _close_browser():
    chrome = _BROWSER.pop("chrome", None)
    tmp = _BROWSER.pop("tmp", None)
    if chrome is not None:
        try:
            chrome.close()
        except Exception:
            pass
    if tmp:
        shutil.rmtree(tmp, ignore_errors=True)


def _render_fixture(document, width, height=1000, tag="x"):
    chrome = _get_browser()
    page = Path(_BROWSER["tmp"]) / ("fixture-%s-%d.html" % (tag, width))
    page.write_text(document, encoding="utf-8")
    try:
        chrome.events.clear()
        chrome.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 1, "mobile": False,
        })
        chrome.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
        chrome.call("Page.navigate", {"url": page.as_uri()})
        chrome.wait("Page.loadEventFired", timeout=20)
        chrome.eval(
            "new Promise(function(resolve){requestAnimationFrame(function(){setTimeout(resolve, 80);});})",
            await_promise=True,
        )
        raw = chrome.eval("document.getElementById('result').textContent")
    except Exception as exc:
        raise AssertionError("Chrome 夹具渲染失败: %s" % exc)
    if not raw:
        raise AssertionError("夹具未输出 #result；页面 JS 可能抛错")
    try:
        data = json.loads(raw)
    except ValueError:
        raise AssertionError("夹具 #result 不是 JSON: %r" % raw[:500])
    if isinstance(data, dict) and data.get("__error"):
        raise AssertionError("夹具内 JS 异常: %s" % data["__error"])
    if isinstance(data, dict) and data.get("errors"):
        raise AssertionError("页面有未捕获 JS 错误: %s" % data["errors"])
    return data


# ── 合成夹具：真实 CSS + 真实 #drawer 标记 + 真实抽屉/账户表 JS；其余最小桩 ──────
_ACCOUNTS = [
    {"adv": "2001", "alias": "账户甲", "mark": "ok", "cost": 100, "net_gmv": 200,
     "net_roi": 2.0, "warn": 0, "gap": 0, "n_on": 1, "n_live": 0},
    {"adv": "2002", "alias": "账户乙", "mark": "bad", "cost": 50, "net_gmv": 80,
     "net_roi": 1.2, "warn": 1, "gap": 10, "n_on": 0, "n_live": 0},
]
_PLANS = [
    {"id": "9001", "adv": "2001", "name": "计划一", "acct": "账户甲", "scene": "cf",
     "cost": 100, "net_gmv": 200, "net_roi": 2.0},
    {"id": "9002", "adv": "2001", "name": "计划二", "acct": "账户甲", "scene": "all",
     "cost": 80, "net_gmv": 120, "net_roi": 1.5},
]


def _fixture(source, probe_js, with_table=True, extra_css=""):
    css = _style(source)
    drawer_html = _drawer_markup(source)
    modal_html = _modal_markup(source)
    drawer_js = _drawer_js(source)
    esc_js = _esc_def(source)
    table_js = _render_table_js(source) if with_table else ""
    document = r'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>r8 drawer fixture</title>
<script>
window.__errors=[];
window.__matCalls=[];
window.__bindMatOpsCalls=[];
window.__opened=0;
window.__renderCalls=0;
window.addEventListener('error', function(e){ window.__errors.push(String(e.message||e)); });
window.open=function(){ window.__opened++; return null; };
window.scrollTo=function(){};
</script>
<style>__CSS__</style><style id="test-override">__EXTRA_CSS__</style></head><body>
<main class="main"><div class="wrap">
  <div class="plrow" id="plrow-9002" data-ad="9002" data-adv="2001">计划二</div>
  <div class="tbl-wrap"><table><tbody id="tbody"></tbody></table></div>
</div></main>
__DRAWER__
__MODAL__
<pre id="result"></pre>
<script>
let S = {data:{accounts:__ACCOUNTS__, plans:__PLANS__}, cur:'all'};
let S_LIVE = {data:{rows:[]}};
function money(x){ return String(x); }
function fmt(x){ return String(x); }
function canAdjust(){ return true; }
function canLiveOps(){ return false; }
function render(){ window.__renderCalls++; }
function toggleMat(ad, adv){ window.__toggleMatCalls = (window.__toggleMatCalls||0)+1; }
function trendBlockHTML(ad){ return '<div class="trd-sec" data-ad="'+ad+'"><div class="trd-h">趋势</div></div>'; }
function ctBlockHTML(ad){ return '<div class="ct-sec" data-ad="'+ad+'"><div class="ct-h">台账</div><div class="ct-in"></div></div>'; }
function matOps(ad){ return '<div class="mat-ops" data-ad="'+ad+'">操作</div>'; }
function bindMatOps(ad, adv){ window.__bindMatOpsCalls.push(String(ad)); }
function toggleTrend(ad, forceOpen){}
function toggleCt(ad, forceOpen){}
function loadMat(adv, ad){ window.__matCalls.push(String(ad)); }
__ESC__
__DRAWER_JS__
__TABLE_JS__
bindAIModal();
var plrow = document.getElementById('plrow-9002');
if(plrow) plrow.onclick = function(){ openPlan(this.dataset.ad, this.dataset.adv, this); };
</script>
<script>__PROBE__</script>
</body></html>'''
    return (document
            .replace("__CSS__", css)
            .replace("__EXTRA_CSS__", extra_css)
            .replace("__DRAWER__", drawer_html)
            .replace("__MODAL__", modal_html)
            .replace("__ACCOUNTS__", json.dumps(_ACCOUNTS, ensure_ascii=False))
            .replace("__PLANS__", json.dumps(_PLANS, ensure_ascii=False))
            .replace("__ESC__", esc_js)
            .replace("__DRAWER_JS__", drawer_js)
            .replace("__TABLE_JS__", table_js)
            .replace("__PROBE__", probe_js))

def _snap_helpers():
    """拼进探测脚本的公共快照函数（R15：抽屉快照 + 宽弹窗快照）。"""
    return r"""
function __snap(){
  var box=document.getElementById('drawer');
  var bd=document.getElementById('drw-bd');
  var ai=document.getElementById('drw-ai');
  var ifr=bd.querySelector('iframe.drw-ai-frame');
  var cacheAd=DRW.cache['9001'];
  var cacheAd2=DRW.cache['9002'];
  var aiDisp=getComputedStyle(ai).display;
  return {
    on: box.classList.contains('on'),
    aiOpen: box.classList.contains('ai-open'),
    aiMode: DRW.aiMode,
    ad: DRW.ad,
    adv: DRW.adv,
    title: document.getElementById('drw-nm').textContent,
    sub: document.getElementById('drw-sub').textContent,
    aiDisplay: aiDisp,
    aiHiddenAttr: ai.getAttribute('aria-hidden'),
    aiHref: ai.getAttribute('href'),
    aiTarget: ai.getAttribute('target'),
    iframes: bd.querySelectorAll('iframe').length,
    bdChildren: bd.children.length,
    bdText: (bd.textContent||'').trim(),
    frameSrc: ifr ? ifr.getAttribute('src') : null,
    frameTitle: ifr ? ifr.getAttribute('title') : null,
    hasNormal: !!bd.querySelector('.trd-sec'),
    hasMatlist: !!bd.querySelector('[id^="matlist-"]'),
    hasCt: !!bd.querySelector('.ct-sec'),
    cacheKeys: Object.keys(DRW.cache),
    cache9001: cacheAd ? {hasIframe: /<iframe/i.test(cacheAd.html||''),
                          hasNormal: /trd-sec/.test(cacheAd.html||''),
                          hasMatlist: /matlist-9001/.test(cacheAd.html||'')} : null,
    cache9002: cacheAd2 ? {hasIframe: /<iframe/i.test(cacheAd2.html||''),
                           hasNormal: /trd-sec/.test(cacheAd2.html||'')} : null,
    bodyDrawerOpen: document.body.classList.contains('drawer-open'),
    cur: S.cur,
    opened: window.__opened,
    errors: window.__errors.slice()
  };
}
function __rect(el){ if(!el) return null; var r=el.getBoundingClientRect();
  return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height}; }
function __modalSnap(){
  var box=document.getElementById('aiModal');
  var ifr=document.getElementById('aiModalFrame');
  var x=document.getElementById('aiModalClose');
  var active=document.activeElement;
  return {
    on: !!(box && box.classList.contains('on')),
    ariaHidden: box ? box.getAttribute('aria-hidden') : null,
    label: box ? box.getAttribute('aria-label') : null,
    mode: AIM.mode, view: AIM.view, adv: AIM.adv, ad: AIM.ad, room: AIM.room,
    src: AIM.src,
    frameSrc: ifr ? ifr.getAttribute('src') : null,
    iframes: document.querySelectorAll('#aiModal iframe').length,
    activeFrames: document.querySelectorAll('#aiModal iframe:not([src="about:blank"])').length,
    frameTitle: ifr ? ifr.getAttribute('title') : null,
    bodyLocked: document.body.classList.contains('ai-modal-open'),
    htmlOverflow: document.documentElement.style.overflow,
    bodyOverflow: document.body.style.overflow,
    activeId: active ? (active.id || '') : '',
    activeClass: active ? (active.className || '') : '',
    focusReturned: !!(active && active.matches && active.matches('a.acct-ai, #drw-ai, #drw-cast')),
    opened: window.__opened,
    drawerOn: document.getElementById('drawer').classList.contains('on'),
    drawerAiMode: DRW.aiMode
  };
}
function __modalGeom(){
  var box=document.getElementById('aiModal');
  var panel=box.querySelector('.ai-modal-panel');
  var veil=box.querySelector('.ai-modal-veil');
  var ifr=document.getElementById('aiModalFrame');
  var x=document.getElementById('aiModalClose');
  var fcs=getComputedStyle(ifr);
  var vcs=getComputedStyle(veil);
  return {
    on: box.classList.contains('on'), mode: AIM.mode, view: AIM.view,
    title: ifr.getAttribute('title'), label: box.getAttribute('aria-label'),
    frameSrc: ifr.getAttribute('src'), boxDisplay: getComputedStyle(box).display,
    panel: __rect(panel), frame: __rect(ifr), closeBtn: __rect(x), veil: __rect(veil),
    veilBg: vcs.backgroundColor,
    veilBlur: vcs.backdropFilter || vcs.webkitBackdropFilter || '',
    frameBorder: fcs.borderTopWidth+' '+fcs.borderRightWidth+' '+fcs.borderBottomWidth+' '+fcs.borderLeftWidth,
    frameDisplay: fcs.display,
    drawerIframes: document.querySelectorAll('#drw-bd iframe').length,
    bodyLocked: document.body.classList.contains('ai-modal-open'),
    activeId: document.activeElement ? (document.activeElement.id || '') : '',
    docScrollW: document.documentElement.scrollWidth, innerW: window.innerWidth
  };
}
"""

_PROBE_PLAN_FLOW = r'''
(function(){
  var out={};
  try{
    __SNAP__
    renderTable();
    out.initial=__snap(); out.initialModal=__modalSnap();
    openPlan('9001','2001',null);
    out.planOpen=__snap(); out.planOpenModal=__modalSnap();
    document.getElementById('drw-ai').click();
    out.planAI=__snap(); out.planAIModal=__modalSnap();
    saveDrwScroll();
    var before=DRW.cache['9001'] ? DRW.cache['9001'].html : null;
    out.cacheHtmlBefore = before;
    document.getElementById('drw-ai').click();
    out.secondClick=__snap(); out.secondClickModal=__modalSnap();
    out.manualSaveSame = !!(DRW.cache['9001'] && before !== null && DRW.cache['9001'].html === before);
    saveDrwScroll();
    var afterHtml = (DRW.cache['9001'] || {}).html || '';
    out.afterManualSave = {same: before !== null && afterHtml === before,
                           hasIframe: /<iframe/i.test(afterHtml),
                           hasNormal: /trd-sec/.test(afterHtml),
                           aiMode: DRW.aiMode};
    closeDrawer();
    out.closed=__snap(); out.closedModal=__modalSnap();
    openPlan('9001','2001',null);
    out.reopened=__snap(); out.reopenedModal=__modalSnap();
    out.matCalls=window.__matCalls.slice();
    document.getElementById('drw-ai').click();
    out.planAIAgain=__snap(); out.planAIAgainModal=__modalSnap();
    openPlan('9002','2001',null);
    out.switchPlan=__snap(); out.switchPlanModal=__modalSnap();
    out.cache9001StillClean = /<iframe/i.test((DRW.cache['9001']||{}).html||'');
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
'''

_PROBE_ACCOUNT_FLOW = r'''
(function(){
  var out={};
  try{
    __SNAP__
    renderTable();
    var links=document.querySelectorAll('#tbody a.acct-ai');
    out.linkCount=links.length;
    out.hrefs=[links[0].getAttribute('href'), links[1].getAttribute('href')];
    out.targets=[links[0].getAttribute('target'), links[1].getAttribute('target')];
    out.dataAdv=[links[0].getAttribute('data-adv'), links[1].getAttribute('data-adv')];
    out.linkText=links[0].textContent;
    out.initial=__snap(); out.initialModal=__modalSnap();
    links[0].click();
    out.acct1=__modalSnap(); out.acct1Drawer=__snap();
    out.curAfterAcct1=S.cur;
    out.renderCallsAfterAcct1=window.__renderCalls;
    links[1].click();
    out.acct2=__modalSnap(); out.acct2Drawer=__snap();
    out.curAfterAcct2=S.cur;
    out.renderCallsAfterAcct2=window.__renderCalls;
    document.getElementById('plrow-9002').click();
    out.planFromAcct=__snap(); out.planFromAcctModal=__modalSnap();
    closeDrawer();
    out.closedAfterPlan=__snap(); out.closedAfterPlanModal=__modalSnap();
    links[0].click();
    out.acctAgain=__modalSnap();
    document.getElementById('aiModalClose').click();
    out.closed=__modalSnap(); out.closedDrawer=__snap();
    out.finalErrors=window.__errors.slice();
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
'''

_PROBE_CROSS_FLOW = r'''
(function(){
  var out={};
  try{
    __SNAP__
    renderTable();
    openPlan('9001','2001',null);
    out.planOpen=__snap(); out.planOpenModal=__modalSnap();
    document.querySelectorAll('#tbody a.acct-ai')[0].click();
    out.planToAcct=__modalSnap(); out.planToAcctDrawer=__snap();
    closeDrawer();
    out.closedFromAcct=__snap(); out.closedFromAcctModal=__modalSnap();
    openPlan('9001','2001',null);
    out.reopened=__snap(); out.reopenedModal=__modalSnap();
    document.getElementById('drw-ai').click();
    out.planAI=__snap(); out.planAIModal=__modalSnap();
    document.querySelectorAll('#tbody a.acct-ai')[0].click();
    out.acctFromPlanAI=__modalSnap(); out.acctFromPlanAIDrawer=__snap();
    var x=document.getElementById('aiModalClose');
    out.xVisible=!!(x && x.getBoundingClientRect().width>0);
    var veil=document.querySelector('#aiModal [data-ai-modal-close]');
    out.veilVisible=!!(veil && veil.getBoundingClientRect().width>0);
    x.click();
    out.closedByX=__modalSnap(); out.closedByXDrawer=__snap();
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
'''

_PROBE_ESC_FLOW = r'''
(function(){
  var out={};
  try{
    __SNAP__
    openPlan('9001','2001',null);
    document.getElementById('drw-ai').click();
    out.beforeEsc=__modalSnap(); out.beforeDrawer=__snap();
    document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
    out.afterEsc=__modalSnap(); out.afterDrawer=__snap();
    closeDrawer();
    out.afterEscClose=__snap();
    out.targetAttr = document.getElementById('drw-ai').getAttribute('target');
    out.anchorTag = document.getElementById('drawer').querySelector('#drw-ai').outerHTML;
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
'''

_PROBE_GEOMETRY = r'''
(function(){
  var out={};
  try{
    __SNAP__
    out.width=window.innerWidth; out.height=window.innerHeight;
    out.initialTarget=document.getElementById('drw-ai').getAttribute('target');
    openAccountAI('2001');
    out.account=__modalGeom();
    document.getElementById('aiModalClose').click();
    openPlan('9001','2001',null,true);
    document.getElementById('drw-ai').click();
    out.plan=__modalGeom();
    out.errors=window.__errors.slice();
  }catch(e){ out.__error=String(e && e.stack || e); }
  document.getElementById('result').textContent=JSON.stringify(out);
})();
'''

# ── 源码级回归 ────────────────────────────────────────────────────────────────
def _probe(source, probe, with_table=True):
    """把公共快照函数塞进探测脚本；__SNAP__ 处会被替换。"""
    return probe.replace("__SNAP__", _snap_helpers())


def _runtime_fixture(source, probe):
    body = probe.replace("__SNAP__", _snap_helpers())
    return _fixture(source, body, with_table=True)


def _geometry_fixture(source):
    return _fixture(source, _probe(source, _PROBE_GEOMETRY), with_table=True,
                    extra_css=".ai-modal,.ai-modal-panel,.ai-modal-veil,#drawer{transition:none!important;animation:none!important}")


class DrawerAiStaticContractTests(unittest.TestCase):
    def setUp(self):
        self.src = _source()

    def test_plan_ai_entry_has_no_target_blank_and_keeps_static_fallback(self):
        drawer = _drawer_markup(self.src)
        self.assertIn('id="drw-ai"', drawer)
        self.assertRegex(drawer, r'<a id="drw-ai" href="/ai(\?[^"]*)?"[^>]*>AI 诊断</a>')
        self.assertNotIn('target="_blank"', drawer)
        self.assertNotIn("target='_blank'", drawer)

    def test_top_navigation_still_goes_to_normal_ai_page(self):
        # R15：顶栏「AI 记录」与设置菜单都进宽弹窗；设置链接保留 /ai?modal=1 兜底且不新开标签
        self.assertIn('<a class="btn" id="menu-ai" href="/ai?modal=1&module=settings">AI 设置</a>', self.src)
        self.assertNotIn('id="hdr-ai"', self.src)
        self.assertEqual(self.src.count('href="/ai?modal=1&module=settings"'), 1)
        self.assertIn('id="hdr-ai-records"', self.src)
        self.assertIn('id="menu-ai-records"', self.src)
        bind = _func(self.src, "bindAIModal")
        self.assertIn("if(hdrRec) hdrRec.onclick = ()=> openAIModal('/ai?modal=1&module=records', hdrRec);", bind)
        self.assertIn("openAIModal('/ai?modal=1&module=records', hdrRec || menuRec);", bind)
        self.assertIn("menuAI.setAttribute('href', '/ai?modal=1&module=settings');", bind)
        self.assertIn("openAIModal('/ai?modal=1&module=settings', hdrRec || menuAI);", bind)
    def test_plan_click_is_intercepted_by_openPlanAI(self):
        self.assertIn("if(e.ai) e.ai.onclick = openPlanAI;", self.src)
        body = _func(self.src, "openPlanAI")
        self.assertIn("preventDefault", body)
        self.assertIn("openAIFor('plan', DRW.adv, ad, 'diag', null, trigger)", body)
        self.assertNotIn("window.open", body)
        self.assertNotIn("embed=1", body)
    def test_embed_src_contract(self):
        # R15：入口 iframe 是完整 /ai 工作台（modal=1、非 embed）
        body = _func(self.src, "aiModalSrc")
        self.assertIn("'/ai?modal=1&autorun=1&module='", body)
        self.assertIn("'/ai?modal=1&view=cast&module='", body)
        self.assertIn("'&adv='", body)
        self.assertIn("'&ad_id='", body)
        self.assertIn("encodeURIComponent", body)
        self.assertNotIn("embed=1", body)
        openb = _func(self.src, "openAIModal")
        self.assertIn("src.replace(/([?&])embed=1(&?)/, '$1')", openb)
        self.assertIn("if(!/[?&]modal=1(&|$)/.test(src))", openb)
        self.assertIn("if(typeof src !== 'string' || !/^\\/ai(\\?|$)/.test(src)) return false;", openb)
    def test_account_link_in_table_uses_in_drawer_handler(self):
        body = _func(self.src, "renderTable")
        self.assertIn('class="acct-ai"', body)
        self.assertIn('href="/ai?modal=1&autorun=1&module=account&adv=${encodeURIComponent(a.adv)}"', body)
        self.assertIn('data-adv="${esc(a.adv)}"', body)
        self.assertIn('onclick="return openAcctAI(event,this)"', body)
        self.assertNotIn('target="_blank"', body)
        handler = _func(self.src, "openAcctAI")
        self.assertIn("preventDefault", handler)
        self.assertIn("stopPropagation", handler)
        self.assertIn("openAccountAI(el.getAttribute('data-adv') || '', el);", handler)
    def test_open_ai_for_sets_context_and_opens_modal(self):
        body = _func(self.src, "openAIFor")
        self.assertIn("const src = aiModalSrc(m, advS, adS, v, ctxName, ctxAcct, rm);", body)
        self.assertIn("AIM.mode = m;", body)
        self.assertIn("AIM.view = v;", body)
        self.assertIn("AIM.adv = advS;", body)
        self.assertIn("AIM.ad = (m === 'plan') ? adS : null;", body)
        self.assertIn("AIM.room = rm;", body)
        self.assertIn("return openAIModal(src, trigger);", body)
        self.assertIn("ctxAcctOfPlan(p)", body)
        self.assertNotIn("embed=1", body)
        openb = _func(self.src, "openAIModal")
        self.assertIn("if(e.frame.getAttribute('src') !== src) e.frame.src = src;", openb)
        self.assertIn("document.body.classList.add('ai-modal-open')", openb)
        self.assertIn("e.box.classList.add('on')", openb)
        self.assertIn("e.box.setAttribute('aria-hidden', 'false')", openb)
        self.assertIn("e.x.focus", openb)
    def test_leave_ai_clears_iframe_and_restores_head(self):
        body = _func(self.src, "closeAIModal")
        self.assertIn("if(e.frame && e.frame.getAttribute('src') !== 'about:blank') e.frame.src = 'about:blank';", body)
        self.assertIn("document.body.classList.remove('ai-modal-open')", body)
        self.assertIn("document.documentElement.style.overflow = AIM._prevHtmlOverflow || '';", body)
        self.assertIn("document.body.style.overflow = AIM._prevBodyOverflow || '';", body)
        self.assertIn("document.body.style.paddingRight = AIM._prevPadRight || '';", body)
        self.assertIn("AIM.on = false;", body)
        self.assertIn("AIM.mode = null;", body)
        self.assertIn("t.focus", body)
        leave = _func(self.src, "leaveAIDrawer")
        self.assertIn("return closeAIModal();", leave)
    def test_save_drw_scroll_refuses_ai_and_iframe_html(self):
        body = _func(self.src, "saveDrwScroll")
        guard = "if(DRW.aiMode || !DRW.ad) return;"
        self.assertIn(guard, body)
        self.assertIn("if(e.bd.querySelector('iframe.drw-ai-frame')) return;", body)
        self.assertLess(body.index(guard), body.index("c.html = e.bd.innerHTML"))

    def test_close_drawer_skips_cache_in_ai_mode_and_leaves_ai(self):
        body = _func(self.src, "closeDrawer")
        self.assertIn("if(!DRW.aiMode) saveDrwScroll();", body)
        self.assertIn("leaveAIDrawer();", body)
        self.assertNotRegex(body, r"\n\s*saveDrwScroll\(\);")
        self.assertLess(body.index("if(!DRW.aiMode) saveDrwScroll();"),
                        body.index("leaveAIDrawer();"))

    def test_open_plan_leaves_ai_before_saving_or_reusing_ad(self):
        body = _func(self.src, "openPlan")
        i_leave = body.index("leaveAIDrawer();")
        i_save = body.index("saveDrwScroll();")
        i_ad = body.index("DRW.ad = ad;")
        self.assertLess(i_leave, i_save)
        self.assertLess(i_save, i_ad)

    def test_async_loads_are_guarded_against_ai_iframe(self):
        ct = _func(self.src, "loadCt")
        guard = ct.index("if(DRW.aiMode || !box.isConnected) return;")
        self.assertLess(guard, ct.index("box.innerHTML = ctHTML("))
        tr = _func(self.src, "loadTrend")
        self.assertLess(tr.index("if(DRW.aiMode || !sec.isConnected) return;"),
                        tr.index("DRW.trendCache[ck] = j;"))
        self.assertRegex(_func(self.src, "paintHourly"), r"\A\s*if\(DRW\.aiMode\) return;")
        self.assertRegex(_func(self.src, "paintTrend"),
                         r"if\(!cv\) return;\s*\n\s*if\(DRW\.aiMode\) return;")
        pm = _func(self.src, "paintMat")
        self.assertRegex(pm, r"\A\s*const el = document\.getElementById\('matlist-' \+ ad\);\s*\n\s*if\(!el\) return;")
        self.assertIn("const el = document.getElementById('matlist-' + ad);\n    if(el) el.innerHTML",
                      _func(self.src, "loadMat"))
        tc = _func(self.src, "toggleCt")
        self.assertIn("if(!DRW.on || DRW.aiMode || String(DRW.ad || '') !== String(ad))", tc)

    def test_modal_css_centered_wide_with_blur_and_frame_fill(self):
        style = _style(self.src)
        self.assertRegex(style, r"\.ai-modal\{[^}]*position:fixed;inset:0;z-index:9400;display:none;align-items:center;justify-content:center;padding:24px\}")
        self.assertIn(".ai-modal.on{display:flex}", style)
        self.assertIn(".ai-modal-veil{position:absolute;inset:0;background:rgba(9,16,30,.52);", style)
        self.assertRegex(style, r"-webkit-backdrop-filter:blur\(7px\);backdrop-filter:blur\(7px\)")
        self.assertRegex(style, r"\.ai-modal-panel\{[^}]*width:min\(1180px,94vw\);height:min\(900px,92vh\);")
        self.assertRegex(style, r"\.ai-modal-frame\{[^}]*display:block;width:100%;height:100%;flex:1 1 auto;min-height:0;border:0;")
        self.assertIn("body.ai-modal-open{overflow:hidden!important}", style)
        self.assertIn("@media (max-width:900px){", style)
        self.assertIn("@media (max-width:640px){", style)
# ── 浏览器行为（真实抽屉 JS 跑合成夹具） ───────────────────────────────────────
class DrawerAiStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _source()

    def _run(self, probe, width=1440, height=1000, tag="state"):
        return _render_fixture(_runtime_fixture(self.src, probe), width, height, tag=tag)

    def test_plan_ai_opens_wide_modal_and_preserves_drawer(self):
        r = self._run(_PROBE_PLAN_FLOW)
        self.assertEqual(r["initial"]["on"], False)
        self.assertEqual(r["initial"]["iframes"], 0)
        self.assertEqual(r["initialModal"]["on"], False)
        self.assertFalse(r["initialModal"]["bodyLocked"])

        p = r["planOpen"]; m = r["planOpenModal"]
        self.assertEqual(p["on"], True)
        self.assertIsNone(p["aiMode"])
        self.assertEqual(p["ad"], "9001")
        self.assertEqual(p["title"], "计划一")
        self.assertTrue(p["hasNormal"])
        self.assertTrue(p["hasMatlist"])
        self.assertEqual(p["iframes"], 0)
        self.assertEqual(p["aiTarget"], None)
        self.assertEqual(p["aiHref"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001")
        self.assertNotEqual(p["aiDisplay"], "none")
        self.assertTrue(p["bodyDrawerOpen"])
        self.assertEqual(p["cacheKeys"], [], "首次打开尚未关闭，不应提前写入缓存")
        self.assertFalse(m["on"], "打开计划抽屉本身不应弹出 AI 弹窗")
        self.assertEqual(m["frameSrc"], "about:blank")
        self.assertEqual(m["activeFrames"], 0)

        a = r["planAI"]; am = r["planAIModal"]
        self.assertTrue(am["on"])
        self.assertEqual(am["mode"], "plan")
        self.assertEqual(am["view"], "diag")
        self.assertEqual(am["adv"], "2001")
        self.assertEqual(am["ad"], "9001")
        self.assertIsNone(am["room"])
        self.assertEqual(am["frameSrc"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001")
        self.assertEqual(am["frameTitle"], "计划 AI 诊断")
        self.assertEqual(am["label"], "计划 AI 诊断")
        self.assertEqual(am["ariaHidden"], "false")
        self.assertEqual(am["activeFrames"], 1)
        self.assertTrue(am["bodyLocked"])
        self.assertEqual(am["htmlOverflow"], "hidden")
        self.assertEqual(am["bodyOverflow"], "hidden")
        self.assertEqual(am["activeId"], "aiModalClose", "打开后焦点落在关闭按钮")
        self.assertEqual(am["opened"], 0, "不得 window.open 新开页面")
        self.assertTrue(am["drawerOn"], "宽弹窗盖在计划抽屉上，下层抽屉保留")
        self.assertIsNone(am["drawerAiMode"])
        # 抽屉保留原计划内容，不被 iframe 占用/污染
        self.assertEqual(a["on"], True)
        self.assertIsNone(a["aiMode"])
        self.assertEqual(a["ad"], "9001")
        self.assertEqual(a["title"], "计划一")
        self.assertNotEqual(a["aiDisplay"], "none", "计划抽屉头「AI 诊断」按钮保持可点")
        self.assertEqual(a["iframes"], 0)
        self.assertTrue(a["hasNormal"])
        self.assertTrue(a["hasMatlist"])
        self.assertFalse(a["aiOpen"])
        self.assertTrue(a["bodyDrawerOpen"])
        self.assertEqual(a["cacheKeys"], [], "开关弹窗不应提前写缓存")

        s = r["secondClickModal"]
        self.assertEqual(s["activeFrames"], 1, "重复点 AI 诊断不应叠加 iframe")
        self.assertEqual(s["frameSrc"], am["frameSrc"])
        self.assertIsNotNone(r["cacheHtmlBefore"], "弹窗打开时手动 saveDrwScroll 仍只保存普通抽屉内容")
        self.assertIn("trd-sec", r["cacheHtmlBefore"])
        self.assertTrue(r["manualSaveSame"], "弹窗打开时 saveDrwScroll 不应改写缓存")
        self.assertTrue(r["afterManualSave"]["same"])
        self.assertTrue(r["afterManualSave"]["hasNormal"])
        self.assertFalse(r["afterManualSave"]["hasIframe"])
        self.assertIsNone(r["afterManualSave"]["aiMode"])

        c = r["closed"]; cm = r["closedModal"]
        self.assertEqual(c["on"], False)
        self.assertFalse(cm["on"])
        self.assertEqual(cm["frameSrc"], "about:blank")
        self.assertEqual(cm["activeFrames"], 0)
        self.assertFalse(c["aiOpen"])
        self.assertIsNone(c["aiMode"])
        self.assertEqual(c["iframes"], 0)
        self.assertEqual(c["title"], "计划一")
        self.assertNotEqual(c["aiDisplay"], "none", "关闭后「AI 诊断」按钮必须恢复")
        self.assertEqual(c["aiHref"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001")
        self.assertFalse(c["bodyDrawerOpen"])
        self.assertFalse(cm["bodyLocked"])
        self.assertEqual(cm["htmlOverflow"], "")
        self.assertEqual(cm["bodyOverflow"], "")
        self.assertEqual(cm["activeId"], "drw-ai", "关闭后焦点回到触发按钮")
        self.assertEqual(c["cacheKeys"], ["9001"])
        self.assertFalse(c["cache9001"]["hasIframe"], "iframe HTML 不得进入计划缓存")
        self.assertTrue(c["cache9001"]["hasNormal"])
        self.assertTrue(c["cache9001"]["hasMatlist"])

        o = r["reopened"]; om = r["reopenedModal"]
        self.assertEqual(o["on"], True)
        self.assertIsNone(o["aiMode"])
        self.assertEqual(o["iframes"], 0, "重开计划不得贴回 iframe")
        self.assertTrue(o["hasNormal"])
        self.assertTrue(o["hasMatlist"])
        self.assertEqual(o["title"], "计划一")
        self.assertEqual(o["aiHref"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001")
        self.assertNotEqual(o["aiDisplay"], "none")
        self.assertFalse(om["on"])
        self.assertEqual(om["frameSrc"], "about:blank")
        self.assertFalse(o["cache9001"]["hasIframe"])
        self.assertEqual(r["matCalls"], ["9001", "9001"], "关闭后重开计划应重新加载素材")

        ag = r["planAIAgain"]; agm = r["planAIAgainModal"]
        self.assertTrue(agm["on"])
        self.assertEqual(agm["mode"], "plan")
        self.assertEqual(agm["ad"], "9001")
        self.assertEqual(agm["activeFrames"], 1)
        self.assertEqual(agm["frameSrc"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001")
        self.assertEqual(ag["iframes"], 0)
        self.assertFalse(ag["cache9001"]["hasIframe"])

        sw = r["switchPlan"]; swm = r["switchPlanModal"]
        self.assertEqual(sw["on"], True)
        self.assertIsNone(sw["aiMode"])
        self.assertEqual(sw["ad"], "9002")
        self.assertEqual(sw["adv"], "2001")
        self.assertEqual(sw["title"], "计划二")
        self.assertEqual(sw["iframes"], 0, "从弹窗切计划必须收起弹窗且不得残留 iframe")
        self.assertFalse(swm["on"])
        self.assertEqual(swm["frameSrc"], "about:blank")
        self.assertEqual(swm["activeFrames"], 0)
        self.assertFalse(swm["bodyLocked"])
        self.assertTrue(sw["hasNormal"])
        self.assertTrue(sw["hasMatlist"])
        self.assertNotEqual(sw["aiDisplay"], "none")
        self.assertEqual(sw["aiHref"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9002")
        self.assertEqual(sw["cacheKeys"], ["9001"], "计划二尚未关闭，不应提前写入缓存")
        self.assertFalse(sw["cache9001"]["hasIframe"])
        self.assertFalse(r["cache9001StillClean"])

    def test_account_ai_opens_modal_and_does_not_select_row(self):
        r = self._run(_PROBE_ACCOUNT_FLOW)
        self.assertEqual(r["linkCount"], 2)
        self.assertEqual(r["hrefs"], ["/ai?modal=1&autorun=1&module=account&adv=2001",
                                      "/ai?modal=1&autorun=1&module=account&adv=2002"])
        self.assertEqual(r["targets"], [None, None])
        self.assertEqual(r["dataAdv"], ["2001", "2002"])
        self.assertEqual(r["linkText"], "AI")
        self.assertFalse(r["initialModal"]["on"])

        a1 = r["acct1"]; d1 = r["acct1Drawer"]
        self.assertTrue(a1["on"])
        self.assertTrue(a1["bodyLocked"])
        self.assertEqual(a1["mode"], "account")
        self.assertEqual(a1["view"], "diag")
        self.assertEqual(a1["adv"], "2001")
        self.assertIsNone(a1["ad"])
        self.assertEqual(a1["frameSrc"], "/ai?modal=1&autorun=1&module=account&adv=2001")
        self.assertEqual(a1["frameTitle"], "账户 AI 诊断")
        self.assertEqual(a1["label"], "账户 AI 诊断")
        self.assertEqual(a1["activeFrames"], 1)
        self.assertEqual(a1["activeId"], "aiModalClose")
        self.assertEqual(a1["opened"], 0)
        self.assertFalse(d1["on"], "账户 AI 在弹窗打开，不借用/打开抽屉")
        self.assertIsNone(d1["aiMode"])
        self.assertEqual(d1["cacheKeys"], [], "账户 AI 不应写入计划缓存")
        self.assertEqual(r["curAfterAcct1"], "all", "点账户 AI 不得触发账户行切换")
        self.assertEqual(r["renderCallsAfterAcct1"], 0)

        a2 = r["acct2"]
        self.assertTrue(a2["on"])
        self.assertEqual(a2["mode"], "account")
        self.assertEqual(a2["adv"], "2002")
        self.assertEqual(a2["frameSrc"], "/ai?modal=1&autorun=1&module=account&adv=2002")
        self.assertEqual(a2["activeFrames"], 1, "切换账户 AI 只能保留一个 iframe")
        self.assertEqual(a2["frameTitle"], "账户 AI 诊断")
        self.assertEqual(a2["opened"], 0)
        self.assertEqual(r["curAfterAcct2"], "all")
        self.assertEqual(r["renderCallsAfterAcct2"], 0)

        pf = r["planFromAcct"]; pfm = r["planFromAcctModal"]
        self.assertEqual(pf["on"], True)
        self.assertIsNone(pf["aiMode"])
        self.assertEqual(pf["ad"], "9002")
        self.assertEqual(pf["title"], "计划二")
        self.assertEqual(pf["sub"], "账户甲 · 全域 · 消耗 80 元 · 净成交 120 元 · 净ROI 1.5")
        self.assertEqual(pf["iframes"], 0)
        self.assertTrue(pf["hasNormal"])
        self.assertTrue(pf["hasMatlist"])
        self.assertNotEqual(pf["aiDisplay"], "none")
        self.assertEqual(pf["aiHref"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9002")
        self.assertEqual(pf["cacheKeys"], [])
        self.assertFalse(pfm["on"], "切到计划行应先收起 AI 弹窗")
        self.assertEqual(pfm["frameSrc"], "about:blank")
        self.assertFalse(pfm["bodyLocked"])
        self.assertFalse(pfm["drawerOn"] is False)
        self.assertEqual(r["curAfterAcct2"], "all")

        cp = r["closedAfterPlan"]; cpm = r["closedAfterPlanModal"]
        self.assertEqual(cp["on"], False)
        self.assertEqual(cp["iframes"], 0)
        self.assertEqual(cp["title"], "计划二")
        self.assertEqual(cp["cacheKeys"], ["9002"])
        self.assertFalse(cp["cache9002"]["hasIframe"])
        self.assertTrue(cp["cache9002"]["hasNormal"])
        self.assertFalse(cpm["on"])

        ag = r["acctAgain"]
        self.assertTrue(ag["on"])
        self.assertEqual(ag["mode"], "account")
        self.assertEqual(ag["adv"], "2001")
        self.assertEqual(ag["frameSrc"], "/ai?modal=1&autorun=1&module=account&adv=2001")
        self.assertEqual(ag["activeFrames"], 1)
        self.assertFalse(ag["drawerOn"], "账户 AI 不应把计划抽屉重新打开")
        self.assertIsNone(ag["drawerAiMode"])

        c = r["closed"]; cd = r["closedDrawer"]
        self.assertFalse(c["on"])
        self.assertEqual(c["frameSrc"], "about:blank")
        self.assertEqual(c["activeFrames"], 0)
        self.assertFalse(c["bodyLocked"])
        self.assertTrue(c["focusReturned"], "关闭后焦点回到触发入口")
        self.assertEqual(c["activeClass"], "acct-ai")
        self.assertEqual(c["opened"], 0)
        self.assertFalse(cd["on"])
        self.assertEqual(cd["cacheKeys"], ["9002"])
        self.assertFalse(cd["cache9002"]["hasIframe"])
        self.assertEqual(r["finalErrors"], [])

    def test_plan_to_account_to_plan_and_close_button(self):
        r = self._run(_PROBE_CROSS_FLOW)
        po = r["planOpen"]; pom = r["planOpenModal"]
        self.assertEqual(po["aiMode"], None)
        self.assertEqual(po["iframes"], 0)
        self.assertFalse(pom["on"])

        pa = r["planToAcct"]; pad = r["planToAcctDrawer"]
        self.assertTrue(pa["on"])
        self.assertEqual(pa["mode"], "account")
        self.assertEqual(pa["adv"], "2001")
        self.assertEqual(pa["frameSrc"], "/ai?modal=1&autorun=1&module=account&adv=2001")
        self.assertEqual(pa["frameTitle"], "账户 AI 诊断")
        self.assertEqual(pa["activeFrames"], 1)
        self.assertEqual(pa["opened"], 0)
        self.assertTrue(pad["on"], "弹窗打开时下层计划抽屉保留")
        self.assertEqual(pad["title"], "计划一")
        self.assertIsNone(pad["aiMode"])
        self.assertEqual(pad["iframes"], 0)
        self.assertNotEqual(pad["aiDisplay"], "none")
        self.assertTrue(pad["hasNormal"])
        self.assertTrue(pad["hasMatlist"])
        self.assertEqual(pad["cacheKeys"], [], "弹窗打开时下层抽屉保持正常内容，不提前写缓存")

        cc = r["closedFromAcct"]; ccm = r["closedFromAcctModal"]
        self.assertFalse(cc["on"])
        self.assertIsNone(cc["aiMode"])
        self.assertEqual(cc["iframes"], 0)
        self.assertFalse(ccm["on"])
        self.assertEqual(ccm["frameSrc"], "about:blank")
        self.assertFalse(ccm["bodyLocked"])
        self.assertEqual(cc["cacheKeys"], ["9001"])
        self.assertFalse(cc["cache9001"]["hasIframe"])
        self.assertTrue(cc["cache9001"]["hasNormal"])

        ro = r["reopened"]; rom = r["reopenedModal"]
        self.assertEqual(ro["on"], True)
        self.assertIsNone(ro["aiMode"])
        self.assertEqual(ro["iframes"], 0)
        self.assertTrue(ro["hasNormal"])
        self.assertTrue(ro["hasMatlist"])
        self.assertEqual(ro["title"], "计划一")
        self.assertFalse(rom["on"])

        ai = r["planAI"]; aim = r["planAIModal"]
        self.assertTrue(aim["on"])
        self.assertEqual(aim["mode"], "plan")
        self.assertEqual(aim["ad"], "9001")
        self.assertEqual(aim["frameSrc"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001")
        self.assertEqual(aim["activeFrames"], 1)
        self.assertEqual(ai["iframes"], 0)
        self.assertFalse(ai["cache9001"]["hasIframe"])
        self.assertTrue(ai["cache9001"]["hasNormal"])

        af = r["acctFromPlanAI"]; afd = r["acctFromPlanAIDrawer"]
        self.assertTrue(af["on"])
        self.assertEqual(af["mode"], "account")
        self.assertEqual(af["adv"], "2001")
        self.assertEqual(af["frameSrc"], "/ai?modal=1&autorun=1&module=account&adv=2001")
        self.assertEqual(af["frameTitle"], "账户 AI 诊断")
        self.assertEqual(af["activeFrames"], 1)
        self.assertTrue(afd["on"], "弹窗内切账户不清空下层抽屉")
        self.assertEqual(afd["title"], "计划一")
        self.assertEqual(afd["iframes"], 0)
        self.assertFalse(afd["cache9001"]["hasIframe"])
        self.assertTrue(afd["cache9001"]["hasNormal"])

        self.assertTrue(r["xVisible"], "弹窗关闭按钮可见可点")
        self.assertTrue(r["veilVisible"], "遮罩层覆盖弹窗")
        cb = r["closedByX"]; cbd = r["closedByXDrawer"]
        self.assertFalse(cb["on"])
        self.assertEqual(cb["frameSrc"], "about:blank")
        self.assertEqual(cb["activeFrames"], 0)
        self.assertFalse(cb["bodyLocked"])
        self.assertTrue(cb["focusReturned"])
        self.assertTrue(cbd["on"], "关闭弹窗不应连坐关闭下层计划抽屉")
        self.assertIsNone(cbd["aiMode"])
        self.assertEqual(cbd["title"], "计划一")
        self.assertEqual(cbd["sub"], po["sub"])
        self.assertNotEqual(cbd["aiDisplay"], "none")
        self.assertEqual(cbd["aiHref"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001")
        self.assertFalse(cbd["cache9001"]["hasIframe"])

    def test_escape_closes_ai_and_anchor_has_no_target(self):
        r = self._run(_PROBE_ESC_FLOW)
        self.assertIsNone(r["targetAttr"])
        self.assertNotIn("target=", r["anchorTag"])
        b = r["beforeEsc"]
        self.assertEqual(b["mode"], "plan")
        self.assertEqual(b["activeFrames"], 1)
        self.assertTrue(r["beforeDrawer"]["on"])
        a = r["afterEsc"]; ad = r["afterDrawer"]
        self.assertFalse(a["on"])
        self.assertEqual(a["frameSrc"], "about:blank")
        self.assertEqual(a["activeFrames"], 0)
        self.assertFalse(a["bodyLocked"])
        self.assertEqual(a["htmlOverflow"], "")
        self.assertEqual(a["bodyOverflow"], "")
        self.assertEqual(a["activeId"], "drw-ai", "关闭后焦点回到触发按钮")
        self.assertTrue(ad["on"], "Esc 只关弹窗，不连坐关闭下层抽屉")
        self.assertIsNone(ad["aiMode"])
        self.assertEqual(ad["title"], "计划一")
        self.assertEqual(ad["iframes"], 0)
        self.assertNotEqual(ad["aiDisplay"], "none")
        self.assertEqual(ad["aiHref"], "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001")
        # Esc 只关弹窗；之后再关抽屉时才写缓存，缓存里也必须是普通内容
        ac = r["afterEscClose"]
        self.assertFalse(ac["on"])
        self.assertEqual(ac["cacheKeys"], ["9001"])
        self.assertFalse(ac["cache9001"]["hasIframe"])
        self.assertTrue(ac["cache9001"]["hasNormal"])
        self.assertTrue(ac["cache9001"]["hasMatlist"])


class DrawerAiGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = _source()

    def test_wide_modal_is_centered_and_frame_fills_panel_at_all_widths(self):
        fixture = _geometry_fixture(self.src)
        for width, height in ((390, 844), (899, 844), (900, 1000), (1440, 1000)):
            with self.subTest(width=width):
                r = _render_fixture(fixture, width, height, tag="geom")
                self.assertEqual(r["width"], width)
                self.assertEqual(r["height"], height)
                self.assertIsNone(r["initialTarget"])
                if width <= 640:
                    exp_w, exp_h = width, height
                elif width <= 900:
                    exp_w, exp_h = width - 20, height - 20
                else:
                    exp_w, exp_h = min(1180, width * 0.94), min(900, height * 0.92)
                for label, mode, src, title in (
                    ("account", "account", "/ai?modal=1&autorun=1&module=account&adv=2001", "账户 AI 诊断"),
                    ("plan", "plan", "/ai?modal=1&autorun=1&module=plan&adv=2001&ad_id=9001", "计划 AI 诊断"),
                ):
                    part = r[label]
                    self.assertTrue(part["on"])
                    self.assertEqual(part["mode"], mode)
                    self.assertEqual(part["view"], "diag")
                    self.assertEqual(part["title"], title)
                    self.assertEqual(part["label"], title)
                    self.assertEqual(part["frameSrc"], src)
                    self.assertNotIn("embed=1", part["frameSrc"])
                    self.assertEqual(part["boxDisplay"], "flex")
                    self.assertEqual(part["frameDisplay"], "block")
                    self.assertEqual(part["frameBorder"], "0px 0px 0px 0px")
                    self.assertEqual(part["drawerIframes"], 0)
                    self.assertTrue(part["bodyLocked"])
                    self.assertEqual(part["activeId"], "aiModalClose")
                    p, f, x, v = part["panel"], part["frame"], part["closeBtn"], part["veil"]
                    self.assertIsNotNone(p)
                    self.assertIsNotNone(f)
                    self.assertAlmostEqual(p["width"], exp_w, delta=1.5, msg="宽弹窗宽度")
                    self.assertAlmostEqual(p["height"], exp_h, delta=1.5, msg="宽弹窗高度")
                    self.assertAlmostEqual(p["left"], (width - exp_w) / 2.0, delta=1.5, msg="弹窗水平居中")
                    self.assertAlmostEqual(p["top"], (height - exp_h) / 2.0, delta=1.5, msg="弹窗垂直居中")
                    self.assertAlmostEqual(f["left"], p["left"], delta=1.0)
                    self.assertAlmostEqual(f["right"], p["right"], delta=1.0)
                    self.assertAlmostEqual(f["top"], p["top"], delta=1.0)
                    self.assertAlmostEqual(f["bottom"], p["bottom"], delta=1.0)
                    self.assertGreater(f["width"], 300)
                    self.assertGreater(f["height"], 300)
                    self.assertGreater(x["width"], 0, "关闭按钮可见")
                    self.assertGreaterEqual(x["left"], p["left"] - 1)
                    self.assertLessEqual(x["right"], p["right"] + 1)
                    self.assertLessEqual(p["right"], width + 0.5, "弹窗不得溢出视口")
                    self.assertLessEqual(p["bottom"], height + 0.5)
                    self.assertEqual(v["left"], 0)
                    self.assertEqual(v["top"], 0)
                    self.assertAlmostEqual(v["width"], width, delta=1.0)
                    self.assertAlmostEqual(v["height"], height, delta=1.0)
                    self.assertIn("blur", part["veilBlur"], "背景需模糊")
                    self.assertNotEqual(part["veilBg"], "rgba(0, 0, 0, 0)")
                    self.assertLessEqual(part["docScrollW"], width + 1, "页面不应出现横向溢出")
                self.assertEqual(r["errors"], [])


if __name__ == "__main__":
    unittest.main()
