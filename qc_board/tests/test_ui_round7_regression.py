# -*- coding: utf-8 -*-
"""整体看板（7 日）两项实测回归：指标卡横向溢出、从 TOP 下拉返回预警页签高亮。

只读真实 index.html 的样式与事件代码，在本机 headless Chrome 中运行合成夹具，
不启动服务、不读取真实数据、不访问网络。缺少 Chrome 时跳过浏览器断言，仍保留
源码级回归。可选环境变量：
  QC_SKIP_CHROME=1   跳过浏览器断言
  QC_CHROME_BIN=...  指定 Chrome/Chromium 可执行文件
"""
import json
import os
import re
import shutil
import atexit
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
    return text[start:end].rstrip()


def _plan_sort_code(source):
    return _between(source, "const TOP_SORTS = [", "function plansFiltered(){")


def _view_tab_handler(source):
    return _between(
        source,
        "document.querySelectorAll('#seg button[data-v]').forEach(b=>{",
        "// v3.7.10：TOP 下拉交互",
    )


def _top_menu_handler(source):
    return _between(
        source,
        "// v3.7.10：TOP 下拉交互",
        "/* v3.7.4 TOP 消耗搜索",
    )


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
    """复用同一次测试进程里的 Chrome；夹具只写入临时目录。"""
    exe = _find_chrome()
    if os.environ.get("QC_SKIP_CHROME") == "1" or not exe:
        raise unittest.SkipTest("未启用/未找到本地 headless Chrome")
    if "chrome" not in _BROWSER:
        # 直接复用同目录既有视觉测试的纯标准库 CDP 客户端；无需额外依赖。
        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        try:
            from test_login_theme import _Chrome
            tmp = tempfile.mkdtemp(prefix="qc-ui-r7-")
            os.makedirs(os.path.join(tmp, "profile"))
            chrome = _Chrome(exe, os.path.join(tmp, "profile"), timeout=20)
        except Exception as exc:
            raise unittest.SkipTest("本地 headless Chrome 启动失败: %s" % exc)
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


def _render_result(document, width, height=1000):
    """只渲染本地临时 HTML；返回页面里 <pre id=result> 的 JSON。"""
    chrome = _get_browser()
    page = Path(_BROWSER["tmp"]) / ("fixture-%d.html" % width)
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
        return json.loads(raw)
    except ValueError:
        raise AssertionError("夹具 #result 不是 JSON: %r" % raw[:500])


def _plan_fixture(source):
    css = _style(source)
    scripts = "\n".join([
        _plan_sort_code(source),
        _view_tab_handler(source),
        _top_menu_handler(source),
    ])
    # 只复刻事件涉及的 DOM；applyView/renderPlans 用记录器代替真实渲染，
    # 所以不会加载 pet.js、账号数据或任何网络资源。
    document = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>
__CSS__
</style></head><body><script>
window.addEventListener('error', function(e){
  var pre=document.getElementById('result');
  if(pre) pre.textContent=JSON.stringify({__error:e.message, line:e.lineno, col:e.colno,
    stack:e.error && e.error.stack || ''});
});
</script><div class="wrap"><section class="card">
<div class="card-hd"><div class="pkw-wrap" id="pkw-wrap"><input id="pkw"></div>
<div class="seg" id="seg"><span class="topseg" id="topseg">
<button type="button" id="topbtn" data-v="top" class="on"><span id="toptxt">TOP 消耗</span> <span class="rp-arrow">▾</span></button>
<div class="top-menu" id="top-menu">
<button type="button" data-k="cost" class="on">TOP 消耗</button>
<button type="button" data-k="gmv">TOP 成交金额</button>
<button type="button" data-k="net_gmv">TOP 净成交金额</button>
<button type="button" data-k="net_orders">TOP 净成交订单</button>
<button type="button" data-k="net_roi">TOP 净ROI</button>
</div></span>
<button type="button" data-v="alert">预警</button>
<button type="button" data-v="audit">素材审核</button>
</div></div><div id="plist"></div></section></div>
<pre id="result"></pre>
<script>
let S = {view:'top', topk:'cost', pkw:'', cur:'all', data:{plans:[]}};
window.__calls=[];
function applyView(){ window.__calls.push('apply:'+S.view); }
function renderPlans(){ window.__calls.push('render:'+S.view); document.getElementById('plist').textContent=S.view; }
function pet(name){ window.__calls.push('pet:'+name); }
__SCRIPTS__
window.__snap=function(){
  return {
    view:S.view, topk:S.topk,
    label:document.getElementById('toptxt').textContent.trim(),
    on:Array.from(document.querySelectorAll('#seg button[data-v]'))
      .filter(x=>x.classList.contains('on')).map(x=>x.dataset.v),
    menu:document.getElementById('top-menu').classList.contains('show'),
    kw:document.getElementById('pkw-wrap').style.display,
    list:document.getElementById('plist').textContent
  };
};
const res={initial:window.__snap()};
const topBtn=document.getElementById('topbtn');
topBtn.click(); res.topOpensMenu=window.__snap();
document.querySelector('#top-menu button[data-k="gmv"]').click(); res.menuGmv=window.__snap();
document.querySelector('#seg button[data-v="alert"]').click(); res.alert=window.__snap();
topBtn.click(); res.returnFromAlert=window.__snap();
document.querySelector('#seg button[data-v="audit"]').click(); res.audit=window.__snap();
topBtn.click(); res.returnFromAudit=window.__snap();
document.querySelector('#top-menu button[data-k="net_roi"]').click(); res.menuNetRoi=window.__snap();
topBtn.click(); document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
res.afterEsc=window.__snap();
topBtn.click(); document.body.click(); res.afterOutside=window.__snap();
topBtn.click(); topBtn.click(); res.afterSecondClick=window.__snap();
document.getElementById('result').textContent=JSON.stringify(res);
</script></body></html>"""
    return document.replace("__CSS__", css).replace("__SCRIPTS__", scripts)


def _geometry_fixture(source):
    css = _style(source)
    cells = [
        ("整体消耗（元）", "938", "up", "相比上周期 -86.61%"),
        ("净成交ROI", "1.80", "down", "相比上周期 -15.28%"),
        ("净成交金额（元）", "1,684", "up", "相比上周期 -88.66%"),
        ("净成交订单数", "28", "up", "相比上周期 -87.88%"),
        ("净成交金额结算率", "93.98%", "", ""),
    ]
    metrics = "".join(
        '<div class="ovm click%s"><div class="lab">%s</div><div class="val">%s</div>'
        '<div class="sub">%s</div></div>'
        % (
            " sel" if i == 0 else "",
            label,
            value,
            ('<span class="cmp %s">%s</span>' % (tone, cmp_text)) if cmp_text else "",
        )
        for i, (label, value, tone, cmp_text) in enumerate(cells)
    )
    # 29px 与线上 320/360 视口下 #ovmetrics 左右边界实测一致；只复刻概览 DOM。
    document = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><style>
__CSS__
.wrap{padding:0 29px 40px}
</style></head><body><div class="shell"><main class="main"><div class="wrap">
<div id="pg-overview" class="page"><section class="card">
<div class="card-hd"><h2>数据概览</h2></div>
<div class="ovtabs" id="ovtabs"><button class="on">全部</button></div>
<div class="ovbody"><div class="ovmetrics" id="ovmetrics">__METRICS__</div>
<div class="ovchart"><canvas class="chart" style="display:block;width:100%;height:180px"></canvas></div></div>
</section></div></div></main></div>
<pre id="result"></pre>
<script>
function audit(){
  const panel=document.getElementById('ovmetrics'), parent=panel.parentElement;
  const pr=panel.getBoundingClientRect(), par=parent.getBoundingClientRect();
  const cs=getComputedStyle(panel);
  const pl=parseFloat(cs.paddingLeft), prp=parseFloat(cs.paddingRight);
  const bad=[];
  if(pr.left<par.left-.75 || pr.right>par.right+.75) bad.push('panel outside ovbody');
  const cells=Array.from(panel.querySelectorAll('.ovm'));
  cells.forEach((cell,i)=>{
    const r=cell.getBoundingClientRect(), st=getComputedStyle(cell);
    const insideL=r.left+parseFloat(st.borderLeftWidth)+parseFloat(st.paddingLeft);
    const insideR=r.right-parseFloat(st.borderRightWidth)-parseFloat(st.paddingRight);
    if(r.left<pr.left+pl-.75 || r.right>pr.right-prp+.75) bad.push('cell '+i+' outside panel padding');
    if(cell.scrollWidth>cell.clientWidth+1) bad.push('cell '+i+' scrollW '+cell.scrollWidth+' > '+cell.clientWidth);
    cell.querySelectorAll('.lab,.val,.sub,.cmp').forEach(el=>{
      const x=el.getBoundingClientRect();
      if(x.left<insideL-.75 || x.right>insideR+.75) bad.push('cell '+i+' '+el.className+' ['+Math.round(x.left)+','+Math.round(x.right)+'] outside ['+Math.round(insideL)+','+Math.round(insideR)+']');
    });
    for(let j=i+1;j<cells.length;j++){
      const b=cells[j].getBoundingClientRect();
      if(Math.min(r.right,b.right)-Math.max(r.left,b.left)>.75 && Math.min(r.bottom,b.bottom)-Math.max(r.top,b.top)>.75) bad.push('cells '+i+'/'+j+' overlap');
    }
  });
  const cols=getComputedStyle(panel).gridTemplateColumns.split(' ').filter(Boolean);
  return {bad:bad, innerWidth:window.innerWidth, panelWidth:+pr.width.toFixed(1), cols:cols.length,
    cells:cells.map(c=>+c.getBoundingClientRect().width.toFixed(1)),
    pageOverflow:document.documentElement.scrollWidth-window.innerWidth};
}
const res={width:window.innerWidth, normal:audit()};
const cmp=document.querySelector('#ovmetrics .cmp');
cmp.textContent='相比上周期 +900000000000001.67%';
document.querySelector('#ovmetrics .val').textContent='123,456,789,012,345,678';
res.extreme=audit();
document.getElementById('result').textContent=JSON.stringify(res);
</script></body></html>"""
    return document.replace("__CSS__", css).replace("__METRICS__", metrics)


class OverviewMetricsLayoutTests(unittest.TestCase):
    def test_source_keeps_metrics_grid_inside_a_track(self):
        source = _source()
        self.assertRegex(
            source,
            r"\.ovmetrics\{[^}]*grid-template-columns:repeat\(2,minmax\(0,1fr\)\)",
        )
        self.assertRegex(source, r"\.ovmetrics \.cmp\{[^}]*max-width:100%[^}]*white-space:normal")
        desktop = re.search(r"\.ovbody\{grid-template-columns:(\d+)px minmax\(0,1fr\)", source)
        self.assertIsNotNone(desktop, "缺少桌面 .ovbody 双列规则")
        self.assertGreaterEqual(int(desktop.group(1)), 340, "左侧指标列不足以放下实测环比胶囊")

    def test_real_chrome_widths_and_extreme_values_do_not_overflow(self):
        source = _source()
        for width in (320, 360, 390, 901, 1024, 1280, 1440):
            with self.subTest(width=width):
                result = _render_result(_geometry_fixture(source), width)
                self.assertEqual(result["width"], width)
                self.assertEqual(result["normal"]["bad"], [])
                self.assertEqual(result["extreme"]["bad"], [])
                self.assertEqual(result["normal"]["pageOverflow"], 0)
                self.assertEqual(result["extreme"]["pageOverflow"], 0)
                if width <= 600:
                    self.assertEqual(result["normal"]["cols"], 2)
                    widths = result["normal"]["cells"]
                    self.assertEqual(len(widths), 5)
                    self.assertGreater(widths[4], widths[0] * 1.75,
                                       "结算率应独占最后一行，不应只占半格")


class TopViewSelectionRegressionTests(unittest.TestCase):
    def test_top_button_branch_explicitly_clears_other_tab_highlights(self):
        handler = _top_menu_handler(_source())
        branch = _between(handler, "btn.onclick = (e)=>{", "menu.onclick = (e)=>{")
        self.assertRegex(
            branch,
            r"seg\.querySelectorAll\('button\[data-v\]'\)\.forEach\(x=>x\.classList\.toggle\('on',\s*x\.dataset\.v==='top'\)\)",
        )

    def test_returning_from_alert_or_audit_leaves_exactly_one_active_tab(self):
        r = _render_result(_plan_fixture(_source()), 1100, height=800)
        self.assertEqual(r["initial"]["on"], ["top"])
        self.assertEqual(r["topOpensMenu"]["menu"], True)
        self.assertEqual(r["topOpensMenu"]["on"], ["top"])
        self.assertEqual(r["menuGmv"]["topk"], "gmv")
        self.assertEqual(r["menuGmv"]["label"], "TOP 成交金额")
        self.assertEqual(r["menuGmv"]["menu"], False)
        self.assertEqual(r["alert"]["view"], "alert")
        self.assertEqual(r["alert"]["on"], ["alert"], "切到预警后 TOP 不应仍亮")
        self.assertEqual(r["alert"]["kw"], "none")
        # 原 bug 的重现点：此前返回后 on=['top','alert']，菜单与 TOP 搜索框又出现。
        self.assertEqual(r["returnFromAlert"]["view"], "top")
        self.assertEqual(r["returnFromAlert"]["on"], ["top"])
        self.assertEqual(r["returnFromAlert"]["menu"], True)
        self.assertEqual(r["returnFromAlert"]["kw"], "")
        self.assertEqual(r["returnFromAlert"]["label"], "TOP 成交金额")
        self.assertEqual(r["audit"]["view"], "audit")
        self.assertEqual(r["audit"]["on"], ["audit"])
        self.assertEqual(r["audit"]["menu"], False, "点其它页签应触发文档点击收起菜单")
        self.assertEqual(r["returnFromAudit"]["view"], "top")
        self.assertEqual(r["returnFromAudit"]["on"], ["top"])
        self.assertEqual(r["returnFromAudit"]["menu"], True)
        self.assertEqual(r["menuNetRoi"]["topk"], "net_roi")
        self.assertEqual(r["menuNetRoi"]["label"], "TOP 净ROI")
        self.assertEqual(r["menuNetRoi"]["on"], ["top"])
        self.assertEqual(r["afterEsc"]["menu"], False)
        self.assertEqual(r["afterOutside"]["menu"], False)
        self.assertEqual(r["afterSecondClick"]["menu"], False)
        self.assertEqual(r["returnFromAlert"]["list"], "top")


if __name__ == "__main__":
    unittest.main()
