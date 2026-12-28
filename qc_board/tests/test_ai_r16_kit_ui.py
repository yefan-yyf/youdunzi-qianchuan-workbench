# -*- coding: utf-8 -*-
"""R16 前端：奇门定局法三选一（chai_bu / zhi_run / mao_shan）与专业盘解渲染。

覆盖：
1. ai.html 选择控件三选项、默认拆补法、label/hint、旧「拆补法固定/不提供置闰」文案消失；
2. ai.js qmCast 读取 #qmMethod 并在 POST body 带 ju_method（默认 + 非默认 + 控件缺失回退）；
3. skipRe 只跳过标题开头的旧段，`专业盘解 · ...` 全部进入结果卡与记录详情；
4. <select> 在 .field 内宽度、聚焦样式与箭头保留。
"""
import json
import re
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

TESTS = Path(__file__).resolve().parent
WEB = TESTS.parent / "web"
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))

OLD_COPY = [
    "拆补法固定",
    "不提供置闰",
    "不提供置闰切换",
    "不提供置闰 / 拆补切换",
    "时家转盘 · 拆补法固定",
]


def _read(name):
    return (WEB / name).read_text(encoding="utf-8")


def _jsfunc(js, name):
    """提取 `function name(...) { ... }` 源码（简单花括号匹配，足以覆盖本文件）。"""
    m = re.search(r"function\s+" + re.escape(name) + r"\s*\([^)]*\)\s*\{", js)
    assert m, "ai.js 缺少函数 " + name
    i = m.end() - 1
    depth = 0
    quote = None
    esc = False
    while i < len(js):
        c = js[i]
        if quote:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
        else:
            if c in "'\"":
                quote = c
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return js[m.start():i + 1]
        i += 1
    raise AssertionError("ai.js 函数花括号不匹配: " + name)


def _wait_until(fn, timeout=10.0, interval=0.08, msg="等待超时"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = fn()
        except Exception:
            last = None
        else:
            if last:
                return last
        time.sleep(interval)
    raise AssertionError("%s（最后结果: %r）" % (msg, last))


# ============================ 静态检查 ============================


class KitQimenUiStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read("ai.html")
        cls.js = _read("ai.js")
        cls.css = _read("ai.css")

    def test_qimen_method_select_options_default_and_copy(self):
        m = re.search(r'<select\b[^>]*\bid="qmMethod"[^>]*>(.*?)</select>', self.html, re.S)
        self.assertIsNotNone(m, "ai.html 必须提供 <select id=\"qmMethod\">")
        tag = re.match(r'<select\b[^>]*>', self.html[m.start():]).group(0)
        self.assertIn('class="sel"', tag, "定局法选择控件应复用 .sel 样式")
        options = re.findall(r'<option\b([^>]*)>(.*?)</option>', m.group(1), re.S)
        parsed = []
        for attrs, text in options:
            vm = re.search(r'value="([^"]*)"', attrs)
            self.assertIsNotNone(vm, "option 缺少 value: " + text)
            parsed.append((vm.group(1), text.strip(), "selected" in attrs))
        self.assertEqual(
            parsed,
            [
                ("chai_bu", "拆补法（默认）", True),
                ("zhi_run", "置闰法", False),
                ("mao_shan", "茅山法", False),
            ],
            "三法选项顺序、value、文案与默认选中必须严格符合契约",
        )
        self.assertRegex(self.html, r'<label\b[^>]*\bfor="qmMethod"[^>]*>\s*定局法\s*</label>')
        hint = re.search(r'<p\b[^>]*\bid="qmMethodHint"[^>]*>(.*?)</p>', self.html, re.S)
        self.assertIsNotNone(hint, "缺少 #qmMethodHint 说明")
        hint_text = hint.group(1)
        for piece in ("只决定阴阳遁与局数", "最多读取前 200 字", "专业盘解供参考"):
            self.assertIn(piece, hint_text, "定局法 hint 缺少约定说明: " + piece)

        # 旧文案彻底移除
        for old in OLD_COPY:
            self.assertNotIn(old, self.html, "ai.html 仍出现过时文案: " + old)
            self.assertNotIn(old, self.js, "ai.js 仍出现过时文案: " + old)
        self.assertIn("三法可选（默认拆补法）", self.html)
        self.assertIn("定局法可选", self.html)
        self.assertIn("定局法三选一：拆补法（默认）/ 置闰法 / 茅山法", self.html)
        self.assertIn("最多读取前 200 字", self.html)

        # 既有输入、按钮、ID、结果容器与版式锚点保留
        for anchor in ('id="sec-qimen"', 'id="qmQ"', 'id="qmQHint"', 'id="qmDT"', 'id="qmGo"',
                       'id="qmResult"', 'id="qmAI"', 'id="qmGrid"', 'id="lyQ"', 'id="diagGo"'):
            self.assertIn(anchor, self.html, "既有页面锚点被破坏: " + anchor)
        self.assertLess(self.html.index('id="qmQ"'), self.html.index('id="qmMethod"'),
                        "定局法控件应位于奇门问题字段附近")
        self.assertLess(self.html.index('id="qmMethod"'), self.html.index('id="qmGo"'))

    def test_qmcast_reads_qm_method_and_sends_ju_method(self):
        src = _jsfunc(self.js, "qmCast")
        self.assertIn("#qmMethod", src, "qmCast 必须读取 #qmMethod")
        self.assertIn("chai_bu", src, "qmCast 必须对缺失/空值回退默认 chai_bu")
        self.assertRegex(src, r"ju_method\s*:\s*juMethod", "qmCast 必须把 ju_method 写进请求 body")
        self.assertIn("castPostBody", src)
        self.assertIn("local_datetime", src)
        self.assertIn("question", src)
        self.assertIn("'/api/divination/qimen'", src)
        self.assertIn("maybeAutoAI('qimen'", src, "自动 AI 入口应保持不变")
        self.assertIn("catch", src, "错误处理应保持不变")

        cast_src = _jsfunc(self.js, "castPostBody")
        self.assertIn("context", cast_src, "castPostBody 仍负责 context")
        self.assertNotIn("ju_method", cast_src, "显式传参的 ju_method 不应混入 castPostBody")

    def test_skip_re_keeps_professional_titles_and_skips_legacy_prefixes(self):
        m = re.search(r"var\s+OLD_RESULT_SKIP_RE\s*=\s*/(.+?)/;", self.js)
        self.assertIsNotNone(m, "缺少 OLD_RESULT_SKIP_RE 定义")
        pattern = m.group(1)
        rx = re.compile(pattern)
        legacy = [
            "本卦", "本卦 · 乾为天", "变卦", "变卦 · 坤为地", "九宫", "九宫盘面",
            "六爻", "六爻盘面", "爻象", "爻象提示", "卦爻旧段",
        ]
        for title in legacy:
            self.assertTrue(rx.search(title), "旧段仍应在标题开头被跳过: " + title)
        professional = [
            "专业盘解 · 定局法",
            "专业盘解 · 卦象提示（不含卦爻辞原文）",
            "专业盘解 · 十干克应（天盘干＋地盘干）与特殊吉格",
            "专业盘解 · 门迫",
            "专业盘解 · 六仪击刑",
            "专业盘解 · 入墓",
            "专业盘解 · 空亡",
            "专业盘解 · 旺相休囚",
            "专业盘解 · 按所问取用神",
            "专业盘解 · 九宫",
            "专业盘解 · 六爻",
            "专业盘解 · 本卦",
            "起局（时家奇门 · 转盘 · 拆补法）",
            "说明",
            "用神取用（按问题动态）",
        ]
        for title in professional:
            self.assertIsNone(rx.search(title), "专业盘解/新段不得被 skipRe 跳过: " + title)
        # 仅跳过「标题开头」的旧段：旧词出现在标题中后段时不再误伤
        self.assertIsNone(rx.search("说明：六爻与奇门对照"), "只应匹配标题开头的旧段前缀")
        self.assertIsNotNone(rx.search("本卦"), "旧「本卦」开头仍跳过")

        self.assertEqual(self.js.count("skipRe: OLD_RESULT_SKIP_RE"), 2,
                         "结果卡与记录详情两处 renderSections 都必须改用 OLD_RESULT_SKIP_RE")
        self.assertNotIn("skipRe: /六爻|爻象|卦爻|九宫/", self.js, "旧宽泛 skipRe 必须移除")
        # 不改 normSections / 证据渲染语义：renderSections 仍按 title + skipRe 过滤后渲染
        rs = _jsfunc(self.js, "renderSections")
        self.assertIn("if (skipRe && skipRe.test(title)) return;", rs)

    def test_select_focus_rule_keeps_chevron_background_image(self):
        m = re.search(r"\.inp:focus,\.sel:focus,textarea:focus\{([^}]*)\}", self.css)
        self.assertIsNotNone(m, "缺少聚焦规则")
        body = m.group(1)
        self.assertIn("background-color:#fff", body,
                      "聚焦时只改背景色，避免 shorthand 清掉 .sel 的下拉箭头 background-image")
        self.assertNotRegex(body, r"background:#fff", "聚焦规则不应使用 background shorthand")
        base = re.search(r"\.inp,\.sel,textarea\{([^}]*)\}", self.css)
        self.assertIsNotNone(base, "缺少 .inp/.sel/textarea 共用规则")
        self.assertIn("width:100%", base.group(1), ".sel 在 .field 内应占满宽度")
        sel_rule = re.search(r"\.sel\{([^}]*)\}", self.css)
        self.assertIsNotNone(sel_rule)
        self.assertIn("appearance:none", sel_rule.group(1))


# ============================ 浏览器夹具 ============================

_QM_METHOD_LABEL = {"chai_bu": "拆补法", "zhi_run": "置闰法", "mao_shan": "茅山法"}

_QM_PRO_TITLES = [
    "定局法",
    "十干克应（天盘干＋地盘干）与特殊吉格",
    "门迫",
    "六仪击刑",
    "入墓",
    "空亡",
    "旺相休囚",
    "按所问取用神",
]


def _pro(title, line):
    return {"title": "专业盘解 · " + title, "lines": [line]}


def _qm_kit_record(question, method, rid):
    label = _QM_METHOD_LABEL.get(method, "拆补法")
    sections = [
        {"title": "起局（时家奇门 · 转盘 · %s）" % label,
         "lines": ["定局法：%s · 阳遁4局·下元" % label]},
        {"title": "值符值使", "lines": ["值符：天心星（旧段保留）"]},
        {"title": "九宫", "lines": ["旧九宫段不应渲染"]},
        {"title": "说明", "lines": ["盘面旧说明段保留"]},
    ]
    for t in _QM_PRO_TITLES:
        sections.append(_pro(t, "专业内容：" + t + "：" + label))
    sections.append(_pro("卦象提示（不含卦爻辞原文）", "卦象提示仅供文化参考"))
    return {
        "id": rid,
        "kind": "qimen",
        "question": question,
        "created_at": "2026-12-28T10:00:00",
        "ai_status": "off",
        "artifact": {
            "kind": "qimen",
            "display": {
                "title": "阳遁4局·下元 · 时家奇门（%s）" % label,
                "subtitle": "内部参考",
                "sections": sections,
            },
            "canonical": {"qimen": {"ju_method": method}, "professional": {"qimen": {}}},
        },
    }


# 记录详情：同时含旧段（应跳过）与专业段（应保留，含曾误跳过「卦爻」标题）
_DETAIL_REC = {
    "id": "rec-qm-pro",
    "kind": "qimen",
    "question": "记录详情里的奇门问题",
    "created_at": "2026-12-27T09:30:00",
    "ai_status": "off",
    "artifact": {
        "kind": "qimen",
        "display": {
            "title": "阳遁4局·下元 · 时家奇门（置闰法）",
            "sections": [
                {"title": "本卦", "lines": ["旧本卦段不应渲染"]},
                {"title": "变卦", "lines": ["旧变卦段不应渲染"]},
                {"title": "九宫", "lines": ["旧九宫段不应渲染"]},
                {"title": "六爻盘面", "lines": ["旧六爻段不应渲染"]},
                {"title": "爻象", "lines": ["旧爻象段不应渲染"]},
                {"title": "卦爻旧段", "lines": ["旧卦爻段不应渲染"]},
                {"title": "起局（时家奇门 · 转盘 · 置闰法）",
                 "lines": ["定局法：置闰法 · 阳遁4局·下元"]},
                {"title": "说明", "lines": ["盘面旧说明段保留"]},
                _pro("定局法", "定局法：置闰法 · 阳遁4局·下元"),
                _pro("卦象提示（不含卦爻辞原文）", "卦象提示仅供文化参考"),
                _pro("按所问取用神", "取用神：按所问主题"),
            ],
        },
        "canonical": {"qimen": {"ju_method": "zhi_run"}, "professional": {"qimen": {}}},
    },
}


def _kit_settings():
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


class _KitState(object):
    def __init__(self):
        self.posts = []
        self.gets = []
        self.lock = threading.Lock()
        self.records = [
            _qm_kit_record("历史奇门问题", "chai_bu", "rec-qm-kit-1"),
            _DETAIL_REC,
        ]
        self.cast_seq = 0

    def add_post(self, path, body):
        with self.lock:
            self.posts.append({"path": path, "body": body})

    def add_get(self, path):
        with self.lock:
            self.gets.append(path)

    def snapshot(self):
        with self.lock:
            return list(self.posts)

    def add_record(self, rec):
        with self.lock:
            self.cast_seq += 1
            self.records.insert(0, rec)
            return self.cast_seq


def _make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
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
                return self._json(_kit_settings())
            if path == "/api/ai/history":
                qs = parse_qs(u.query)
                kind = (qs.get("kind") or ["all"])[0]
                rows = [x for x in state.records if kind in ("", "all") or x.get("kind") == kind]
                return self._json({"ok": True, "records": rows, "has_more": False})
            if path.startswith("/api/ai/history/"):
                rid = unquote(path[len("/api/ai/history/"):])
                for rec in state.records:
                    if rec.get("id") == rid:
                        return self._json({"ok": True, "record": rec})
                return self._json({"ok": False, "error": {"code": "not_found", "message": "mock 无此记录"}}, 404)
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
            state.add_post(path, body)
            if path == "/api/divination/qimen":
                body = body or {}
                method = body.get("ju_method")
                if method not in _QM_METHOD_LABEL:
                    return self._json(
                        {"ok": False, "error": {"code": "bad_request", "message": "非法定局法"}}, 400)
                rec = _qm_kit_record(body.get("question", ""), method, "rec-qm-kit-cast-%d" % (state.cast_seq + 1))
                state.add_record(rec)
                return self._json({"ok": True, "record": rec})
            if path == "/api/ai/interpret":
                return self._json({"ok": False, "error": {"code": "unexpected", "message": "测试不应触发自动解读"}}, 500)
            return self._json({"error": {"code": "not_found", "message": "mock 未实现: " + path}}, 404)

    return Handler


class _KitServer(object):
    def __init__(self):
        self.state = _KitState()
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


class KitQimenUiBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_ai_drawer_r8 import _get_browser
        cls.server = _KitServer().start()
        cls.addClassCleanup(cls.server.stop)
        cls.chrome = _get_browser()

    def setUp(self):
        self.server.state.posts = []
        self.server.state.gets = []

    # ---- helpers ----
    def _posts(self, path=None):
        posts = self.server.state.snapshot()
        if path:
            posts = [p for p in posts if p["path"] == path]
        return posts

    def _wait_post(self, path, count=1, timeout=12.0):
        return _wait_until(
            lambda: self._posts(path) if len(self._posts(path)) >= count else None,
            timeout=timeout,
            msg="等待 POST %s ×%d 超时（已有 %r）" % (path, count, [p["path"] for p in self.server.state.snapshot()]),
        )

    def _open_qimen(self):
        chrome = self.chrome
        _goto(chrome, self.server.base + "/ai")
        _evalj(chrome, "(function(){document.querySelector('.tab[data-tab=\"qimen\"]').click(); return true;})()")
        _wait_until(
            lambda: chrome.eval("(function(){var s=document.querySelector('#sec-qimen');return s && !s.hidden && document.getElementById('qmMethod').offsetParent!==null;})()"),
            timeout=8, msg="奇门面板/定局法选择框未显示",
        )

    def _wait_result_method(self, method_label, timeout=10.0):
        chrome = self.chrome
        _wait_until(
            lambda: chrome.eval(
                "(function(){var h=document.querySelector('#qmResult h3');"
                "return document.getElementById('qmGo').disabled===false && h && h.textContent.indexOf(%s)>=0;})()"
                % json.dumps(method_label, ensure_ascii=False)
            ),
            timeout=timeout, msg="奇门结果未按所选定局法渲染: " + method_label,
        )

    def _cast_with_method(self, method, count, label, question, dt="2026-12-27T12:00"):
        chrome = self.chrome
        _evalj(chrome, "(function(){"
                        "var q=document.getElementById('qmQ'); q.value=%s;"
                        "q.dispatchEvent(new Event('input',{bubbles:true}));"
                        "document.getElementById('qmDT').value=%s;"
                        "if(%s){document.getElementById('qmMethod').value=%s;}"
                        "return true;})()"
                % (json.dumps(question, ensure_ascii=False), json.dumps(dt),
                   "true" if method is not None else "false",
                   json.dumps(method or "", ensure_ascii=False)))
        _evalj(chrome, "(function(){document.getElementById('qmGo').click(); return true;})()")
        posts = self._wait_post("/api/divination/qimen", count)[-1]
        self._wait_result_method(label)
        return posts["body"]

    # ---- tests ----
    def test_qimen_select_visible_width_focus_and_copy(self):
        chrome = self.chrome
        self._open_qimen()
        ui = _evalj(chrome, r'''(function(){
          var sel=document.getElementById('qmMethod');
          if(!sel) return {missing:true};
          var field=sel.closest('.field');
          var r=sel.getBoundingClientRect();
          var fr=field?field.getBoundingClientRect():null;
          var cs=getComputedStyle(sel);
          var out={
            tag:sel.tagName, cls:sel.className, value:sel.value,
            options:[].map.call(sel.options,function(o){return {v:o.value,t:o.textContent.trim(),s:o.selected};}),
            label:(function(){var l=document.querySelector('label[for="qmMethod"]');return l?l.textContent.trim():null;})(),
            hint:(function(){var h=document.getElementById('qmMethodHint');return h?h.textContent.trim():null;})(),
            inField:!!field, visible:sel.offsetParent!==null,
            width:r.width, height:r.height,
            fieldWidth:fr?fr.width:0, fieldClientWidth:field?field.clientWidth:0,
            withinField:!!field && r.left>=fr.left-1 && r.right<=fr.right+1,
            display:cs.display, bg:cs.backgroundColor, color:cs.color,
            bgImage:cs.backgroundImage, opacity:cs.opacity,
            sectText:document.getElementById('sec-qimen').textContent
          };
          return out;
        })()''')
        self.assertFalse(ui.get("missing"), "奇门面板缺少 #qmMethod")
        self.assertEqual(ui["tag"], "SELECT")
        self.assertIn("sel", ui["cls"].split())
        self.assertEqual(ui["value"], "chai_bu", "默认必须选中拆补法")
        self.assertEqual(
            [(o["v"], o["t"], o["s"]) for o in ui["options"]],
            [("chai_bu", "拆补法（默认）", True), ("zhi_run", "置闰法", False), ("mao_shan", "茅山法", False)],
        )
        self.assertEqual(ui["label"], "定局法")
        for piece in ("只决定阴阳遁与局数", "最多读取前 200 字", "专业盘解供参考"):
            self.assertIn(piece, ui["hint"] or "")
        # 版式与可见性（浅色卡片内，宽 100%，不溢出字段）
        self.assertTrue(ui["inField"], "定局法选择框应位于 .field 内")
        self.assertTrue(ui["visible"], "奇门面板下选择框应可见")
        self.assertGreater(ui["height"], 24, "选择框高度应可点击")
        self.assertGreater(ui["width"], 120, "选择框宽度应占满字段（实际 %r / 字段 %r）" % (ui["width"], ui["fieldWidth"]))
        self.assertTrue(ui["withinField"], "选择框不应溢出 .field")
        self.assertGreaterEqual(ui["width"], ui["fieldWidth"] * 0.9,
                                "选择框宽度应占满 .field（实际 %r / 字段 %r）" % (ui["width"], ui["fieldWidth"]))
        self.assertEqual(ui["display"], "inline-block")
        self.assertNotEqual(ui["color"], "rgb(255, 255, 255)", "文字颜色应适配浅色表单卡片")
        self.assertEqual(ui["opacity"], "1")
        self.assertIn("svg", ui["bgImage"], "选择框常态应保留下拉箭头")
        # 聚焦：可见 focus 环，且箭头 background-image 不被 shorthand 清掉（等过渡结束再读）
        _evalj(chrome, "(function(){var s=document.getElementById('qmMethod'); s.focus(); return document.activeElement===s;})()")
        _wait_until(
            lambda: chrome.eval("(function(){var s=document.getElementById('qmMethod'); if(document.activeElement!==s) return false; var cs=getComputedStyle(s); return cs.boxShadow && cs.boxShadow.indexOf('47, 111, 237')>=0;})()"),
            timeout=3, msg="选择框聚焦后未出现 focus ring",
        )
        focus = _evalj(chrome, r'''(function(){
          var s=document.getElementById('qmMethod');
          var fs=getComputedStyle(s);
          return {boxShadow:fs.boxShadow, borderColor:fs.borderColor, bgImage:fs.backgroundImage,
                  bg:fs.backgroundColor, outline:fs.outlineStyle, focused:document.activeElement===s};
        })()''')
        self.assertTrue(focus["focused"], "选择框应能通过键盘/点击获得焦点")
        self.assertNotEqual(focus["boxShadow"], "none", "聚焦时应有可见 focus ring")
        self.assertIn("47, 111, 237", focus["boxShadow"])
        self.assertIn("svg", focus["bgImage"], "聚焦时下拉箭头应保留")
        _evalj(chrome, "(function(){document.getElementById('qmMethod').blur(); return true;})()")
        # 旧文案不再出现在页面任何位置；新文案在奇门面板
        text = ui["sectText"]
        for old in OLD_COPY:
            self.assertNotIn(old, text, "奇门面板仍出现过时文案: " + old)
        for new in ("拆补法（默认）", "置闰法", "茅山法", "定局法", "拆补法 / 置闰法 / 茅山法三法可选（默认拆补法）",
                    "定局法三选一：拆补法（默认）/ 置闰法 / 茅山法"):
            self.assertIn(new, text)
        self.assertEqual(self._posts(), [], "打开/切换奇门面板不得自动 POST")

    def test_qmcast_posts_selected_ju_method_and_falls_back_when_select_missing(self):
        chrome = self.chrome
        self._open_qimen()
        question = "测试问题：今天是否适合上新计划？"

        # 1) 默认：不改选择框 → chai_bu
        body = self._cast_with_method(None, 1, "拆补法", question)
        self.assertEqual(set(body.keys()), {"question", "local_datetime", "ju_method"},
                         "非 embed 奇门 POST body 应精确为 question/local_datetime/ju_method")
        self.assertEqual(body["ju_method"], "chai_bu", "默认必须发送拆补法")
        self.assertEqual(body["question"], question)
        self.assertEqual(body["local_datetime"], "2026-12-27T12:00")

        # 2) 置闰法
        body = self._cast_with_method("zhi_run", 2, "置闰法", question)
        self.assertEqual(set(body.keys()), {"question", "local_datetime", "ju_method"})
        self.assertEqual(body["ju_method"], "zhi_run", "选置闰法必须发送 zhi_run")
        self.assertEqual(body["question"], question)
        self.assertEqual(body["local_datetime"], "2026-12-27T12:00")

        # 3) 茅山法
        body = self._cast_with_method("mao_shan", 3, "茅山法", question)
        self.assertEqual(set(body.keys()), {"question", "local_datetime", "ju_method"})
        self.assertEqual(body["ju_method"], "mao_shan", "选茅山法必须发送 mao_shan")
        self.assertEqual(body["question"], question)
        self.assertEqual(body["local_datetime"], "2026-12-27T12:00")

        # 结果卡展示后端按实际定局法返回的标题与 E1，而非前端自造
        res = _evalj(chrome, r'''(function(){
          var box=document.getElementById('qmResult');
          return {title:(box.querySelector('h3')||{}).textContent||'',
                  text:box.textContent,
                  hasMethodRow:[].some.call(box.querySelectorAll('.section-block'),function(b){return b.textContent.indexOf('定局法：茅山法')>=0;})};
        })()''')
        self.assertIn("时家奇门（茅山法）", res["title"])
        self.assertTrue(res["hasMethodRow"], "专业盘解 · 定局法 应在结果卡渲染出后端内容")

        # 4) 旧 HTML 缓存无 #qmMethod → 安全回退 chai_bu，其余字段不变
        _evalj(chrome, "(function(){var s=document.getElementById('qmMethod'); if(s && s.parentNode) s.parentNode.removeChild(s); return true;})()")
        body = self._cast_with_method(None, 4, "拆补法", question)
        self.assertEqual(set(body.keys()), {"question", "local_datetime", "ju_method"})
        self.assertEqual(body["ju_method"], "chai_bu", "控件缺失时必须回退 chai_bu")
        self.assertEqual(body["question"], question)
        self.assertEqual(body["local_datetime"], "2026-12-27T12:00")

        self.assertEqual(self._posts("/api/ai/interpret"), [], "自动 AI 开关关闭时不得触发自动解读")
        self.assertEqual([p["body"]["ju_method"] for p in self._posts("/api/divination/qimen")],
                         ["chai_bu", "zhi_run", "mao_shan", "chai_bu"])

    def test_result_card_renders_all_professional_sections(self):
        chrome = self.chrome
        self._open_qimen()
        question = "结果卡专业盘解问题"
        self._cast_with_method(None, 1, "拆补法", question)
        res = _evalj(chrome, r'''(function(){
          var box=document.getElementById('qmResult');
          var titles=[].map.call(box.querySelectorAll('.section-block h4'),function(h){return h.textContent;});
          return {titles:titles, text:box.textContent, h3:(box.querySelector('h3')||{}).textContent||''};
        })()''')
        expected = ["起局（时家奇门 · 转盘 · 拆补法）", "值符值使", "说明"] + \
                   ["专业盘解 · " + t for t in _QM_PRO_TITLES] + \
                   ["专业盘解 · 卦象提示（不含卦爻辞原文）"]
        self.assertEqual(res["titles"], expected, "结果卡应渲染全部专业盘解段，仅跳过旧「九宫」段")
        self.assertIn("专业盘解 · 卦象提示（不含卦爻辞原文）", res["titles"],
                      "标题含「卦爻」的专业段不得被误跳过")
        self.assertIn("专业盘解 · 定局法", res["titles"])
        self.assertNotIn("九宫", res["titles"], "旧「九宫」段仍应跳过")
        self.assertIn("专业内容：按所问取用神：拆补法", res["text"])
        self.assertIn("卦象提示仅供文化参考", res["text"])
        self.assertNotIn("旧九宫段不应渲染", res["text"], "被跳过的旧段正文不应进入结果卡")
        self.assertIn("时家奇门（拆补法）", res["h3"])

    def test_record_detail_renders_professional_sections_and_skips_legacy(self):
        chrome = self.chrome
        _goto(chrome, self.server.base + "/ai")
        _evalj(chrome, "(function(){document.querySelector('.tab[data-tab=\"records\"]').click(); return true;})()")
        _wait_until(
            lambda: chrome.eval("!!document.querySelector('.rec-row[data-id=\"rec-qm-pro\"]')"),
            timeout=10, msg="记录列表未出现 rec-qm-pro",
        )
        _evalj(chrome, "(function(){document.querySelector('.rec-row[data-id=\"rec-qm-pro\"]').click(); return true;})()")
        _wait_until(
            lambda: chrome.eval("(function(){var b=document.getElementById('recDetailBoard');return b && b.querySelectorAll('.section-block h4').length>0;})()"),
            timeout=10, msg="记录详情未渲染",
        )
        detail = _evalj(chrome, r'''(function(){
          var box=document.getElementById('recDetailBoard');
          return {titles:[].map.call(box.querySelectorAll('.section-block h4'),function(h){return h.textContent;}),
                  text:box.textContent,
                  h3:(box.querySelector('h3')||{}).textContent||'',
                  recDetailHidden:document.getElementById('recDetail').hidden};
        })()''')
        self.assertFalse(detail["recDetailHidden"], "记录详情面板应显示")
        self.assertEqual(
            detail["titles"],
            [
                "起局（时家奇门 · 转盘 · 置闰法）",
                "说明",
                "专业盘解 · 定局法",
                "专业盘解 · 卦象提示（不含卦爻辞原文）",
                "专业盘解 · 按所问取用神",
            ],
            "记录详情应保留全部专业盘解段并跳过旧段",
        )
        for legacy in ("本卦", "变卦", "九宫", "六爻盘面", "爻象", "卦爻旧段"):
            self.assertNotIn(legacy, detail["titles"], "旧段仍应被跳过: " + legacy)
        for skipped_text in ("旧本卦段不应渲染", "旧变卦段不应渲染", "旧九宫段不应渲染",
                             "旧六爻段不应渲染", "旧爻象段不应渲染", "旧卦爻段不应渲染"):
            self.assertNotIn(skipped_text, detail["text"], "被跳过的旧段正文不应进入记录详情")
        self.assertIn("定局法：置闰法 · 阳遁4局·下元", detail["text"])
        self.assertIn("卦象提示仅供文化参考", detail["text"])
        self.assertIn("取用神：按所问主题", detail["text"])
        self.assertIn("阳遁4局·下元 · 时家奇门（置闰法）", detail["h3"])
        # 历史记录格式未被前端改写：列表仍走 /api/ai/history，详情仍走 /api/ai/history/<id>
        self.assertTrue(any(g.startswith("/api/ai/history/rec-qm-pro") for g in self.server.state.gets))


if __name__ == "__main__":
    unittest.main()
