# -*- coding: utf-8 -*-
"""登录页撞色主题回归测试（不读取真实配置、不访问外网）。

运行：python3 qc_board/tests/test_login_theme.py -v
可选环境变量：
  QC_SKIP_CHROME=1   跳过本地 headless Chrome 视觉/交互检查（只跑静态 + handler）
  QC_CHROME_BIN=...  指定 Chrome/Chromium 可执行文件

Chrome 测试只加载临时目录里的合成登录页，把 /logo.png、/gongan.png 指到本仓库的
静态图片；用假 window.YourCat 替代真实的 /pet.js（避免加载 40MB 脚本），不发起网络请求。
"""
import base64
import hashlib
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
import urllib.request
from email.message import Message
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve()
BOARD_ROOT = HERE.parents[1]
if str(BOARD_ROOT) not in sys.path:
    sys.path.insert(0, str(BOARD_ROOT))

import board  # noqa: E402

# 撞色主题上线前 LOGIN_HTML 去掉 <style>…</style> 后的 SHA-256（charset: utf-8）。
# 它锁定 form/action/input/按钮、备案链接、品牌名、logo、宠物脚本与状态全部不变；
# 只允许 <style> 块变化。
NON_CSS_SHA256 = "509d177ec97d50b54955d7ce4ea613988c5a5a97acba38cb1938dd3e80b7e350"

_STYLE_RE = re.compile(r"<style>(.*?)</style>", re.S)


def _extract_css(html=None):
    html = board.LOGIN_HTML if html is None else html
    matches = _STYLE_RE.findall(html)
    if len(matches) != 1:
        raise AssertionError("LOGIN_HTML 应恰好包含一个内联 <style> 块，实际 %d 个" % len(matches))
    return matches[0]


def _strip_style(html=None):
    html = board.LOGIN_HTML if html is None else html
    _extract_css(html)
    return _STYLE_RE.sub("<style></style>", html)


# ---------------------------------------------------------------------------
# 静态 HTML 结构解析
# ---------------------------------------------------------------------------


class _Markup(HTMLParser):
    """只收集登录页关心的标签；不引入第三方解析库。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.forms = []
        self.inputs = []
        self.buttons = []
        self.anchors = []
        self.images = []
        self.scripts = []
        self.spans = []
        self.titles = []
        self.metas = []
        self.h1s = []
        self.paragraphs = []
        self.style_count = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "img":
            self.images.append({"tag": tag, "attrs": attrs, "text": ""})
            return
        if tag == "input":
            self.inputs.append({"tag": tag, "attrs": attrs, "text": ""})
            return
        if tag in ("meta", "link", "br", "hr"):
            if tag == "meta":
                self.metas.append({"tag": tag, "attrs": attrs, "text": ""})
            return
        rec = {"tag": tag, "attrs": attrs, "text": ""}
        self.stack.append(rec)
        if tag == "form":
            self.forms.append(rec)
        elif tag == "button":
            self.buttons.append(rec)
        elif tag == "a":
            self.anchors.append(rec)
        elif tag == "script":
            self.scripts.append(rec)
        elif tag == "span":
            self.spans.append(rec)
        elif tag == "title":
            self.titles.append(rec)
        elif tag == "h1":
            self.h1s.append(rec)
        elif tag == "p":
            self.paragraphs.append(rec)
        elif tag == "style":
            self.style_count += 1

    def handle_startendtag(self, tag, attrs):
        # HTMLParser 对 <img ... />、<input ... /> 走这个回调；它们都是空元素。
        if tag == "img":
            self.images.append({"tag": tag, "attrs": dict(attrs), "text": ""})
        elif tag == "input":
            self.inputs.append({"tag": tag, "attrs": dict(attrs), "text": ""})
        else:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if self.stack:
            self.stack[-1]["text"] += data


def _parse_markup(html=None):
    html = board.LOGIN_HTML if html is None else html
    parser = _Markup()
    parser.feed(html)
    parser.close()
    return parser


# ---------------------------------------------------------------------------
# 对比度（WCAG 2.x relative luminance）
# ---------------------------------------------------------------------------


def _rgb(color):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def _luminance(color):
    r, g, b = (c / 255.0 for c in _rgb(color))
    f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)


def _contrast(fg, bg):
    a, b = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def _blend(bg_hex, fg_rgb, alpha):
    bg = _rgb(bg_hex)
    return "#%02x%02x%02x" % tuple(
        int(round(bg[i] * (1 - alpha) + fg_rgb[i] * alpha)) for i in range(3)
    )


# ---------------------------------------------------------------------------
# 静态/主题测试
# ---------------------------------------------------------------------------


class LoginThemeStaticTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = board.LOGIN_HTML
        cls.css = _extract_css(cls.html)
        cls.markup = _parse_markup(cls.html)

    def test_only_style_block_differs_from_pre_theme_baseline(self):
        actual = hashlib.sha256(_strip_style(self.html).encode("utf-8")).hexdigest()
        self.assertEqual(
            actual,
            NON_CSS_SHA256,
            "LOGIN_HTML 的 <style> 之外内容被改动了；撞色主题只允许改 CSS",
        )
        self.assertTrue(self.css.strip(), "主题 CSS 不能为空")

    def test_login_markup_and_branding_are_unchanged(self):
        m = self.markup
        self.assertEqual(m.style_count, 1)
        self.assertEqual(m.titles[0]["text"], "登录 · 油墩子千川投放助手")

        self.assertEqual(len(m.forms), 1)
        self.assertEqual(
            m.forms[0]["attrs"],
            {"class": "box", "method": "post", "action": "/login"},
        )

        self.assertEqual(len(m.inputs), 1)
        self.assertEqual(
            m.inputs[0]["attrs"],
            {
                "type": "password",
                "name": "password",
                "placeholder": "密码",
                "autofocus": None,
                "autocomplete": "current-password",
            },
        )
        self.assertNotIn("required", m.inputs[0]["attrs"])

        self.assertEqual(len(m.buttons), 1)
        self.assertEqual(m.buttons[0]["attrs"], {"type": "submit"})
        self.assertEqual(m.buttons[0]["text"].strip(), "进入")

        self.assertEqual([t["text"].strip() for t in m.h1s], ["油墩子千川投放助手"])
        self.assertEqual([p["text"].strip() for p in m.paragraphs], ["请输入访问密码"])

        self.assertEqual(
            [(i["attrs"].get("src"), i["attrs"].get("alt")) for i in m.images],
            [("/logo.png", "油墩子")],
        )

        links = [
            (
                a["attrs"].get("href"),
                a["attrs"].get("target"),
                a["attrs"].get("rel"),
                a["attrs"].get("title"),
                a["text"].strip(),
            )
            for a in m.anchors
        ]
        self.assertEqual(links, [], "公开导出已移除备案链接")

        self.assertEqual(len(m.spans), 1)
        self.assertEqual(m.spans[0]["text"].strip(), "© 2026 油墩子千川投放助手")
        self.assertEqual(m.spans[0]["attrs"].get("style"), "margin-left:10px")

        self.assertEqual(len(m.scripts), 1)
        self.assertEqual(m.scripts[0]["attrs"], {})
        script = m.scripts[0]["text"]
        self.assertIn("window.YourCat.say('你好呀，我是油墩子 🐱', 3200);", script)
        self.assertIn("/pet.js?v=353", script)
        self.assertIn("yc-pet-login-css", script)
        self.assertIn("yc-pet-mobile", script)

        self.assertEqual(self.html.count("{{ERR}}"), 1)
        self.assertRegex(self.html, r"</button>\s*\{\{ERR\}\}\s*</form>")
        self.assertNotIn('class="err"', self.html)

    def test_collision_theme_is_applied_and_old_dark_palette_is_gone(self):
        for token in (
            "#e9eef6",
            "#eef2f8",
            "#1b2433",
            "#d7f24a",
            "#e4ff5c",
            "#a9c41c",
            "#14181c",
            "rgba(215,242,74,",
        ):
            self.assertIn(token, self.css)
        for old in ("#0d1014", "#161a20", "#242a33", "#4d8dff", "#e9ecf1"):
            self.assertNotIn(old, self.css)
        self.assertIn("radial-gradient", self.css)
        self.assertIn("linear-gradient", self.css)

    def test_css_is_scoped_to_login_and_cannot_restyle_pet_widget(self):
        self.assertNotIn("#yc-", self.css)
        self.assertNotIn("yc-toggle", self.css)
        self.assertNotIn("YourCat", self.css)
        # 旧版有裸 button{...}，会串到 #yc-toggle；现在 input/button 规则必须都挂在 .box 下。
        self.assertIsNone(
            re.search(r"(?m)^\s*(?:input|button)\s*(?:[,{:]|$)", self.css),
            "不应存在裸 input/button 选择器，避免污染登录页宠物控件",
        )
        self.assertIn(".box input{", self.css)
        self.assertIn(".box button{", self.css)

    def test_responsive_and_reduced_motion_rules_are_present(self):
        for needle in (
            "min-height:100vh;min-height:100svh",
            "width:min(396px,100%)",
            "padding:clamp(28px,8vh,72px) 14px 96px",
            "@media (max-width:520px)",
            "@media (max-height:620px)",
            "@media (prefers-reduced-motion:reduce)",
            "align-items:flex-start",
        ):
            self.assertIn(needle, self.css)

        mobile = re.search(r"@media \(max-width:520px\)\{(.*?)\n\}", self.css, re.S)
        self.assertIsNotNone(mobile)
        self.assertIn("body{align-items:flex-start", mobile.group(1))
        self.assertIn(".box{padding:32px 24px 28px;border-radius:24px}", mobile.group(1))
        self.assertIn(".logo img{width:64px;height:64px;border-radius:19px}", mobile.group(1))

        short = re.search(r"@media \(max-height:620px\)\{(.*?)\n\}", self.css, re.S)
        self.assertIsNotNone(short)
        self.assertIn(
            "body{align-items:flex-start;padding-top:20px;padding-bottom:96px}",
            short.group(1),
        )

    def test_footer_links_get_readable_light_theme_overrides(self):
        footer = re.search(
            r'body>div\[style\*="position:fixed"\]\{([^}]*)\}', self.css, re.S
        )
        self.assertIsNotNone(footer)
        self.assertIn("color:#46546b!important", footer.group(1))
        self.assertIn("background:linear-gradient(180deg,rgba(238,242,248,0)", footer.group(1))
        self.assertIn(
            'body>div[style*="position:fixed"] a{color:#3e4858!important;',
            self.css,
        )
        self.assertIn(
            'body>div[style*="position:fixed"] a{color:#3e4858!important;'
            "text-decoration:none!important;white-space:nowrap!important}",
            self.css,
        )
        self.assertIn(
            'body>div[style*="position:fixed"] span{white-space:nowrap}',
            self.css,
        )

    def test_error_state_has_high_contrast_badge_and_text(self):
        self.assertRegex(self.css, r"\.err\{[^}]*color:#ffc9c4")
        self.assertRegex(self.css, r"\.err\{[^}]*background:rgba\(255,93,93,\.14\)")
        self.assertRegex(
            self.css,
            r'\.err::before\{[^}]*background:#ff8d86;color:#2a1214',
        )

    def test_theme_contrast_pairs_meet_wcag_aa(self):
        pairs = [
            ("h1", "#f5f7fb", "#1b2433", 4.5),
            ("sub", "#a9b8cc", "#1b2433", 4.5),
            ("placeholder", "#5f6e86", "#f7f9fc", 4.5),
            ("input text", "#14181c", "#f7f9fc", 4.5),
            ("button text", "#14181c", "#d7f24a", 4.5),
            ("button hover text", "#14181c", "#e4ff5c", 4.5),
            ("footer text", "#46546b", "#eef2f8", 4.5),
            ("footer link", "#3e4858", "#eef2f8", 4.5),
            ("error badge", "#2a1214", "#ff8d86", 4.5),
        ]
        for name, fg, bg, minimum in pairs:
            with self.subTest(name=name):
                self.assertIn(fg, self.css, "%s 前景色未接线到 CSS" % name)
                self.assertIn(bg, self.css, "%s 背景色未接线到 CSS" % name)
                self.assertGreaterEqual(_contrast(fg, bg), minimum)

        # 错误文字在卡片三个渐变色端点 + 14% 红底上都必须可读。
        self.assertIn("#ffc9c4", self.css)
        self.assertIn("rgba(255,93,93,.14)", self.css)
        for base in ("#29384d", "#1b2433", "#17202d"):
            with self.subTest(error_base=base):
                self.assertGreaterEqual(
                    _contrast("#ffc9c4", _blend(base, (255, 93, 93), 0.14)), 4.5
                )

    def test_css_does_not_pull_remote_assets(self):
        self.assertNotRegex(self.css, r"url\s*\(")
        self.assertNotIn("@import", self.css)
        self.assertNotIn("http://", self.css)
        self.assertNotIn("https://", self.css)


# ---------------------------------------------------------------------------
# Handler 行为（假 handler / 临时合成配置，不监听端口、不触网、不读真实账户）
# ---------------------------------------------------------------------------


class _FakeHandler(board.Handler):
    """不调用 BaseHTTPRequestHandler.__init__，只实现 do_GET/do_POST 依赖的字段。"""

    def __init__(self, path="/login", body=b"", ip="203.0.113.10"):
        self.path = path
        self.client_address = (ip, 5555)
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.close_connection = False
        self.headers = Message()
        self.headers["Host"] = "board.test"
        self.headers["Content-Length"] = str(len(body))
        self.headers["Content-Type"] = "application/x-www-form-urlencoded"
        self.headers["X-Real-IP"] = ip
        self.status = None
        self.headers_out = []
        self._headers_sent = False
        self._user_calls = 0

    def send_response(self, code, message=None):
        self.status = code

    def send_header(self, key, value):
        self.headers_out.append((key, value))

    def end_headers(self):
        self._headers_sent = True

    def _user(self):
        self._user_calls += 1
        return None

    def header(self, name):
        for key, value in self.headers_out:
            if key.lower() == name.lower():
                return value
        return None

    def header_values(self, name):
        return [v for k, v in self.headers_out if k.lower() == name.lower()]


SYNTHETIC_PASSWORD = "fictional-pass-123"
SYNTHETIC_CONF = {
    "password": SYNTHETIC_PASSWORD,
    "owner_name": "虚构测试用户",
    "pw_ver": 2,
}


class LoginHandlerBehaviorTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(
            os.environ,
            {"QC_DEMO_ENABLE": "", "QC_DEMO_KEY": "", "QC_BOARD_HTTPS": ""},
        )
        env.start()
        self.addCleanup(env.stop)

        conf = mock.patch.object(board, "_conf", return_value=dict(SYNTHETIC_CONF))
        conf.start()
        self.addCleanup(conf.stop)

        fails = mock.patch.dict(board.LOGIN_FAIL, {}, clear=True)
        fails.start()
        self.addCleanup(fails.stop)

        locks = mock.patch.dict(board.LOGIN_LOCK, {}, clear=True)
        locks.start()
        self.addCleanup(locks.stop)

    def _dispatch(self, method, path, body=b"", ip="203.0.113.10"):
        handler = _FakeHandler(path=path, body=body, ip=ip)
        if method == "GET":
            handler.do_GET()
        elif method == "POST":
            handler.do_POST()
        else:
            raise ValueError(method)
        return handler

    def _post_password(self, password, ip="203.0.113.10", path="/login"):
        body = urllib.parse.urlencode({"password": password}).encode("utf-8")
        return self._dispatch("POST", path, body=body, ip=ip)

    def test_get_login_returns_collision_theme_html(self):
        h = self._dispatch("GET", "/login")
        body = h.wfile.getvalue().decode("utf-8")
        self.assertEqual(h.status, 200)
        self.assertEqual(h.header("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(h.header("Cache-Control"), "no-store")
        self.assertEqual(int(h.header("Content-Length")), len(body.encode("utf-8")))
        self.assertIn("#d7f24a", body)
        self.assertIn("radial-gradient(1000px 560px", body)
        self.assertIn('class="box"', body)
        self.assertNotIn("{{ERR}}", body)
        self.assertNotIn('class="err"', body)

    def test_wrong_password_renders_error_without_echoing_or_cookie(self):
        attempted = "definitely-wrong-synthetic"
        h = self._post_password(attempted)
        body = h.wfile.getvalue().decode("utf-8")
        self.assertEqual(h.status, 200)
        self.assertEqual(h.header("Content-Type"), "text/html; charset=utf-8")
        self.assertEqual(h.header("Cache-Control"), "no-store")
        self.assertEqual(int(h.header("Content-Length")), len(body.encode("utf-8")))
        self.assertIn('<div class="err">密码不对</div>', body)
        self.assertNotIn("{{ERR}}", body)
        self.assertNotIn(attempted, body)
        self.assertIsNone(h.header("Set-Cookie"))
        self.assertIsNone(h.header("Location"))
        self.assertIn("203.0.113.10", board.LOGIN_FAIL)

    def test_correct_password_still_redirects_and_sets_session_cookie(self):
        h = self._post_password(SYNTHETIC_PASSWORD, ip="203.0.113.11")
        self.assertEqual(h.status, 302)
        self.assertEqual(h.header("Location"), "/")
        self.assertEqual(h.header("Content-Length"), "0")
        self.assertEqual(h.wfile.getvalue(), b"")
        cookie = h.header("Set-Cookie")
        self.assertIsNotNone(cookie)
        self.assertTrue(cookie.startswith("qb="), cookie)
        for attr in ("Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=2592000"):
            self.assertIn(attr, cookie)
        self.assertEqual(len(h.header_values("Set-Cookie")), 1)
        self.assertNotIn("203.0.113.11", board.LOGIN_FAIL)
        self.assertNotIn("203.0.113.11", board.LOGIN_LOCK)

    def test_repeated_failures_lock_ip_then_block_even_correct_password(self):
        ip = "203.0.113.77"
        for i in range(4):
            h = self._post_password("wrong-%d" % i, ip=ip)
            body = h.wfile.getvalue().decode("utf-8")
            self.assertEqual(h.status, 200, "第 %d 次失败" % (i + 1))
            self.assertIn("密码不对", body)
            self.assertNotIn("次数过多", body)

        fifth = self._post_password("wrong-4", ip=ip)
        fifth_body = fifth.wfile.getvalue().decode("utf-8")
        self.assertEqual(fifth.status, 200)
        self.assertIn("密码错误次数过多，已锁定 15 分钟", fifth_body)

        sixth = self._post_password("wrong-5", ip=ip)
        sixth_body = sixth.wfile.getvalue().decode("utf-8")
        self.assertEqual(sixth.status, 200)
        self.assertRegex(sixth_body, r"密码错误次数过多，请 \d+ 分钟后再试")
        self.assertNotIn("密码不对", sixth_body)

        # 锁定后即使输入正确密码也只返回锁定提示，不签发 cookie，不泄露密码是否正确。
        correct_while_locked = self._post_password(SYNTHETIC_PASSWORD, ip=ip)
        body = correct_while_locked.wfile.getvalue().decode("utf-8")
        self.assertEqual(correct_while_locked.status, 200)
        self.assertRegex(body, r"密码错误次数过多，请 \d+ 分钟后再试")
        self.assertIsNone(correct_while_locked.header("Set-Cookie"))
        self.assertIsNone(correct_while_locked.header("Location"))


# ---------------------------------------------------------------------------
# 纯标准库 CDP 客户端：用于本地 headless Chrome 的响应式/交互/宠物状态检查
# ---------------------------------------------------------------------------


class _WS:
    def __init__(self, url, timeout=20):
        from urllib.parse import urlsplit

        u = urlsplit(url)
        self.sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        path = u.path + ("?" + u.query if u.query else "")
        request = (
            "GET %s HTTP/1.1\r\nHost: %s:%s\r\nUpgrade: websocket\r\n"
            "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
            % (path, u.hostname, u.port, key)
        )
        self.sock.sendall(request.encode("ascii"))
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket 握手连接被关闭")
            self.buf += chunk
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise RuntimeError("CDP WebSocket 握手失败: %r" % (head[:200],))

    def _take(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("CDP WebSocket 连接关闭")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n:]
        return data

    def _send_frame(self, opcode, payload=b""):
        mask = os.urandom(4)
        length = len(payload)
        header = bytes([0x80 | opcode])
        if length < 126:
            header += bytes([0x80 | length])
        elif length < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", length)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", length)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(header + mask + masked)

    def send_json(self, obj):
        self._send_frame(0x1, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def recv_json(self):
        while True:
            first, second = self._take(2)
            opcode = first & 0x0F
            length = second & 0x7F
            masked = bool(second & 0x80)
            if length == 126:
                length = struct.unpack("!H", self._take(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._take(8))[0]
            mask = self._take(4) if masked else None
            payload = self._take(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x9:  # ping → pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x8:  # close
                raise EOFError("CDP WebSocket 被浏览器关闭")
            if opcode in (0x1, 0x2):
                return json.loads(payload.decode("utf-8"))

    def close(self):
        try:
            if self.sock.fileno() >= 0:
                self._send_frame(0x8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class _Chrome:
    """本地 headless Chrome 的极简 CDP 封装（只用标准库）。"""

    def __init__(self, exe, profile_dir, timeout=20):
        self.events = []
        self._next_id = 0
        self.ws = None
        args = [
            exe,
            "--headless=new",
            "--no-sandbox",
            "--disable-gpu",
            "--hide-scrollbars",
            "--mute-audio",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-sync",
            "--disable-extensions",
            "--disable-default-apps",
            "--disable-breakpad",
            "--disable-domain-reliability",
            "--disable-client-side-phishing-detection",
            "--no-pings",
            "--disable-features=Translate,MediaRouter,OptimizationHints",
            "--metrics-recording-only",
            "--remote-debugging-port=0",
            "--remote-allow-origins=*",
            "--user-data-dir=" + profile_dir,
            "about:blank",
        ]
        self.proc = subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        port_file = os.path.join(profile_dir, "DevToolsActivePort")
        port = None
        ws_path = None
        deadline = time.time() + 20
        while time.time() < deadline:
            if os.path.exists(port_file):
                try:
                    lines = Path(port_file).read_text(encoding="utf-8").splitlines()
                    if len(lines) >= 2:
                        port = int(lines[0])
                        ws_path = lines[1]
                        break
                except (OSError, ValueError):
                    pass
            if self.proc.poll() is not None:
                raise RuntimeError("Chrome 提前退出，returncode=%s" % self.proc.returncode)
            time.sleep(0.1)
        if port is None:
            self.close()
            raise RuntimeError("等待 DevToolsActivePort 超时")

        targets = None
        last_error = None
        for _ in range(30):
            try:
                with urllib.request.urlopen(
                    "http://127.0.0.1:%d/json/list" % port, timeout=3
                ) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                break
            except Exception as exc:  # 端口刚开时可能短暂失败
                last_error = exc
                time.sleep(0.1)
        if targets is None:
            self.close()
            raise RuntimeError("读取 /json/list 失败: %s" % (last_error,))

        page = next(
            (t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")),
            None,
        )
        if page is None:
            self.close()
            raise RuntimeError("没有可用的 page target")
        self.ws = _WS(page["webSocketDebuggerUrl"], timeout=timeout)
        self.call("Page.enable")
        self.call("Runtime.enable")
        self.call("Network.enable")

    def call(self, method, params=None, timeout=20):
        self._next_id += 1
        mid = self._next_id
        old_timeout = self.ws.sock.gettimeout()
        self.ws.sock.settimeout(timeout)
        try:
            self.ws.send_json({"id": mid, "method": method, "params": params or {}})
            while True:
                msg = self.ws.recv_json()
                if msg.get("id") == mid:
                    if "error" in msg:
                        raise RuntimeError("%s 失败: %s" % (method, msg["error"]))
                    return msg.get("result", {})
                if "method" in msg:
                    self.events.append(msg)
        finally:
            self.ws.sock.settimeout(old_timeout)

    def wait(self, method, timeout=20):
        deadline = time.time() + timeout
        while True:
            for i, event in enumerate(self.events):
                if event.get("method") == method:
                    return self.events.pop(i)
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError("等待 CDP 事件 %s 超时" % method)
            old_timeout = self.ws.sock.gettimeout()
            self.ws.sock.settimeout(min(remaining, 1.0))
            try:
                msg = self.ws.recv_json()
            except socket.timeout:
                continue
            except EOFError as exc:
                raise TimeoutError("等待 CDP 事件 %s 时连接关闭: %s" % (method, exc))
            finally:
                self.ws.sock.settimeout(old_timeout)
            if "method" in msg:
                self.events.append(msg)

    def eval(self, expression, await_promise=False):
        result = self.call(
            "Runtime.evaluate",
            {
                "expression": expression,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
        )
        if "exceptionDetails" in result:
            raise RuntimeError("页面 JS 异常: %s" % (result["exceptionDetails"],))
        return result.get("result", {}).get("value")

    def close(self):
        if self.ws is not None:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None
        if getattr(self, "proc", None) is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=5)
                except Exception:
                    pass


def _find_chrome():
    env = os.environ.get("QC_CHROME_BIN") or os.environ.get("CHROME_BIN")
    candidates = [env] if env else []
    candidates += [
        shutil.which("google-chrome"),
        shutil.which("google-chrome-stable"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("chrome"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _render_login(error=False):
    """把真实 LOGIN_HTML 渲染成临时页：唯一变量是假错误块；图片指向本地文件。"""
    html = board.LOGIN_HTML.replace(
        "{{ERR}}", '<div class="err">密码不对</div>' if error else ""
    )
    web = BOARD_ROOT / "web"
    logo_uri = (web / "logo.png").resolve().as_uri()
    gongan_uri = (web / "gongan.png").resolve().as_uri()
    html = html.replace('href="/logo.png?v=20261204b"', 'href="%s"' % logo_uri)
    html = html.replace('src="/logo.png"', 'src="%s"' % logo_uri)
    html = html.replace('src="/gongan.png"', 'src="%s"' % gongan_uri)
    return html


_METRICS_JS = r"""
JSON.stringify((function(){
  function r(el){var b=el.getBoundingClientRect();return {x:+b.x.toFixed(2),y:+b.y.toFixed(2),width:+b.width.toFixed(2),height:+b.height.toFixed(2),top:+b.top.toFixed(2),bottom:+b.bottom.toFixed(2),left:+b.left.toFixed(2),right:+b.right.toFixed(2)};}
  var box=document.querySelector('.box');
  var input=document.querySelector('.box input');
  var button=document.querySelector('.box button');
  var logo=document.querySelector('.logo img');
  var footer=document.querySelector('body > div[style*="position:fixed"]');
  var err=document.querySelector('.err');
  var probe=document.createElement('div');
  probe.style.cssText='position:absolute;left:0;top:0;width:100vw;height:100vh;visibility:hidden;pointer-events:none;';
  document.documentElement.appendChild(probe);
  var p=probe.getBoundingClientRect(); probe.remove();
  var cs=getComputedStyle(input), cb=getComputedStyle(button), cbox=getComputedStyle(box), clogo=getComputedStyle(logo), cbody=getComputedStyle(document.body), cfoot=getComputedStyle(footer);
  return {innerWidth:innerWidth,innerHeight:innerHeight,docScrollWidth:document.documentElement.scrollWidth,docScrollHeight:document.documentElement.scrollHeight,bodyScrollWidth:document.body.scrollWidth,probeWidth:+p.width.toFixed(2),probeHeight:+p.height.toFixed(2),box:r(box),input:r(input),button:r(button),logo:r(logo),footer:r(footer),err:err?r(err):null,activeTag:document.activeElement&&document.activeElement.tagName,styles:{bodyAlign:cbody.alignItems,boxRadius:cbox.borderRadius,boxWidth:cbox.width,boxBg:cbox.backgroundImage,inputBg:cs.backgroundColor,inputColor:cs.color,inputBorder:cs.borderColor,inputShadow:cs.boxShadow,inputRadius:cs.borderRadius,buttonBg:cb.backgroundColor,buttonColor:cb.color,buttonRadius:cb.borderRadius,buttonShadow:cb.boxShadow,logoRadius:clogo.borderRadius,footerColor:cfoot.color,footerPosition:cfoot.position,errColor:err?getComputedStyle(err).color:null,errBg:err?getComputedStyle(err).backgroundColor:null}};
})())
"""

_PET_STUB = r"""
(function(){
  window.__petSaid = [];
  window.YourCat = { say: function(msg, ms){ window.__petSaid.push([msg, ms]); } };
  document.addEventListener('DOMContentLoaded', function(){
    var st=document.createElement('style'); st.id='__stub_pet_style';
    st.textContent='#yc-cat{position:fixed;right:24px;bottom:24px;width:100px;height:110px;z-index:9998}#yc-bubble{position:fixed;right:24px;bottom:104px;width:120px;height:30px;z-index:9999}#yc-toggle{position:fixed;right:24px;bottom:24px;z-index:9999}';
    document.head.appendChild(st);
    var cat=document.createElement('div'); cat.id='yc-cat'; document.body.appendChild(cat);
    var bubble=document.createElement('div'); bubble.id='yc-bubble'; document.body.appendChild(bubble);
    var t=document.createElement('button'); t.id='yc-toggle'; t.textContent='x'; document.body.appendChild(t);
  });
})();
"""


class ChromeLoginThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("QC_SKIP_CHROME") == "1":
            raise unittest.SkipTest("QC_SKIP_CHROME=1，跳过 headless Chrome 检查")
        exe = _find_chrome()
        if not exe:
            raise unittest.SkipTest("未找到本地 Chrome/Chromium，跳过 headless 检查")
        cls.tmp = tempfile.mkdtemp(prefix="qc-login-theme-")
        cls.profile = os.path.join(cls.tmp, "profile")
        cls.pages = os.path.join(cls.tmp, "pages")
        os.makedirs(cls.profile)
        os.makedirs(cls.pages)
        try:
            cls.chrome = _Chrome(exe, cls.profile)
        except Exception as exc:
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise unittest.SkipTest("headless Chrome 无法启动，跳过: %s" % (exc,))

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "chrome", None) is not None:
            cls.chrome.close()
        if getattr(cls, "tmp", None):
            shutil.rmtree(cls.tmp, ignore_errors=True)

    def _load(self, width, height, error=False, settle_ms=300):
        html = _render_login(error=error)
        fd, path = tempfile.mkstemp(suffix=".html", dir=self.pages)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(html)
        self.chrome.events.clear()
        self.chrome.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
        )
        self.chrome.call("Emulation.setFocusEmulationEnabled", {"enabled": True})
        self.chrome.call("Page.navigate", {"url": Path(path).as_uri()})
        self.chrome.wait("Page.loadEventFired", timeout=20)
        self.chrome.eval(
            "new Promise(function(resolve){requestAnimationFrame(function(){setTimeout(resolve, %d);});})"
            % settle_ms,
            await_promise=True,
        )
        return json.loads(self.chrome.eval(_METRICS_JS))

    def _assert_no_horizontal_overflow(self, m):
        self.assertEqual(m["docScrollWidth"], m["innerWidth"], "页面出现横向滚动")
        self.assertEqual(m["bodyScrollWidth"], m["innerWidth"], "body 超出视口宽度")
        self.assertLessEqual(m["probeWidth"], m["innerWidth"] + 0.5)

    def test_mobile_layout_390x844(self):
        m = self._load(390, 844)
        self._assert_no_horizontal_overflow(m)
        self.assertEqual(m["innerWidth"], 390)
        self.assertEqual(m["innerHeight"], 844)
        self.assertIn(m["styles"]["bodyAlign"], ("flex-start", "flow-start"))
        self.assertEqual(m["styles"]["boxRadius"], "24px")
        self.assertEqual(m["styles"]["logoRadius"], "19px")
        self.assertEqual(m["styles"]["buttonRadius"], "999px")
        self.assertEqual(m["styles"]["buttonBg"], "rgb(215, 242, 74)")
        # 输入框带 autofocus；focus 样式在 180ms 过渡结束后是白底。
        self.assertEqual(m["activeTag"], "INPUT")
        self.assertEqual(m["styles"]["inputBg"], "rgb(255, 255, 255)")
        self.assertIsNone(m["err"])

        box = m["box"]
        self.assertGreaterEqual(box["left"], 13.9)
        self.assertLessEqual(box["right"], 376.1)
        self.assertLessEqual(abs((box["left"] + box["right"]) / 2 - 195), 0.6)
        self.assertGreaterEqual(box["top"], 27.5)
        self.assertLess(box["bottom"], m["footer"]["top"])

        # 输入框、按钮都完整在视口内且便于点按。
        for key in ("input", "button"):
            rect = m[key]
            self.assertGreaterEqual(rect["left"], box["left"])
            self.assertLessEqual(rect["right"], box["right"])
            self.assertGreaterEqual(rect["height"], 44, key)
        self.assertGreaterEqual(m["input"]["width"], 250)
        self.assertGreaterEqual(m["button"]["width"], 250)
        self.assertLess(m["button"]["bottom"], m["footer"]["top"])

        footer = m["footer"]
        self.assertEqual(footer["left"], 0)
        self.assertEqual(footer["right"], 390)
        self.assertLessEqual(footer["bottom"], 844.5)
        self.assertGreaterEqual(footer["top"], 760)

    def test_mobile_error_and_short_viewports(self):
        cases = [
            (360, 600, True),
            (320, 568, True),
            (360, 640, False),
        ]
        for width, height, error in cases:
            with self.subTest(width=width, height=height, error=error):
                m = self._load(width, height, error=error)
                self._assert_no_horizontal_overflow(m)
                self.assertEqual(m["innerWidth"], width)
                self.assertEqual(m["innerHeight"], height)
                self.assertIn(m["styles"]["bodyAlign"], ("flex-start", "flow-start"))
                self.assertEqual(m["styles"]["boxRadius"], "24px")
                box = m["box"]
                self.assertGreaterEqual(box["left"], 13.9)
                self.assertLessEqual(box["right"], width - 13.9)
                self.assertGreaterEqual(box["top"], 19.5)
                self.assertLess(box["bottom"], m["footer"]["top"])
                self.assertLessEqual(box["bottom"], height - 96)
                self.assertGreaterEqual(m["button"]["height"], 44)
                self.assertLessEqual(m["button"]["right"], m["box"]["right"])
                self.assertGreaterEqual(m["footer"]["top"], height - 120)
                self.assertLessEqual(m["footer"]["bottom"], height + 0.5)
                if error:
                    self.assertIsNotNone(m["err"])
                    self.assertGreater(m["err"]["bottom"], m["button"]["bottom"])
                    self.assertLess(m["err"]["bottom"], m["footer"]["top"])
                    self.assertEqual(m["styles"]["errColor"], "rgb(255, 201, 196)")
                    self.assertEqual(m["styles"]["errBg"], "rgba(255, 93, 93, 0.14)")

    def test_desktop_layout_1024x768(self):
        m = self._load(1024, 768)
        self._assert_no_horizontal_overflow(m)
        self.assertEqual(m["innerWidth"], 1024)
        self.assertEqual(m["innerHeight"], 768)
        self.assertEqual(m["styles"]["bodyAlign"], "center")
        self.assertEqual(m["styles"]["boxWidth"], "396px")
        self.assertEqual(m["styles"]["boxRadius"], "28px")
        self.assertEqual(m["styles"]["logoRadius"], "22px")
        self.assertEqual(m["styles"]["buttonBg"], "rgb(215, 242, 74)")

        box = m["box"]
        self.assertGreaterEqual(box["width"], 395.5)
        self.assertLessEqual(box["width"], 396.5)
        self.assertLessEqual(abs((box["left"] + box["right"]) / 2 - 512), 0.6)
        self.assertLess(box["bottom"], m["footer"]["top"])
        self.assertEqual(m["logo"]["width"], 76)
        self.assertEqual(m["logo"]["height"], 76)
        self.assertGreaterEqual(m["input"]["height"], 44)
        self.assertGreaterEqual(m["button"]["height"], 44)
        self.assertLess(m["button"]["bottom"], m["footer"]["top"])
        self.assertLessEqual(m["footer"]["bottom"], 768.5)

    def test_input_focus_and_button_hover_styles_apply(self):
        m = self._load(1024, 768)
        self.chrome.eval("document.querySelector('.box input').focus()")
        self.chrome.eval(
            "new Promise(function(resolve){setTimeout(resolve, 300);})",
            await_promise=True,
        )
        focus = json.loads(
            self.chrome.eval(
                "JSON.stringify((function(){var i=document.querySelector('.box input');"
                "var s=getComputedStyle(i);return {matches:i.matches(':focus'),"
                "border:s.borderColor,shadow:s.boxShadow,bg:s.backgroundColor};})())"
            )
        )
        self.assertTrue(focus["matches"], "输入框应处于 :focus 状态")
        self.assertEqual(focus["border"], "rgb(215, 242, 74)")
        self.assertIn("rgba(215, 242, 74, 0.24)", focus["shadow"])
        self.assertEqual(focus["bg"], "rgb(255, 255, 255)")

        button = m["button"]
        cx = button["x"] + button["width"] / 2
        cy = button["y"] + button["height"] / 2
        self.chrome.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": cx, "y": cy})
        self.chrome.eval(
            "new Promise(function(resolve){setTimeout(resolve, 300);})",
            await_promise=True,
        )
        hover = json.loads(
            self.chrome.eval(
                "JSON.stringify((function(){var b=document.querySelector('.box button');"
                "var s=getComputedStyle(b);return {matches:b.matches(':hover'),"
                "bg:s.backgroundColor,border:s.borderColor};})())"
            )
        )
        self.assertTrue(hover["matches"], "按钮应处于 :hover 状态")
        self.assertEqual(hover["bg"], "rgb(228, 255, 92)")
        self.assertEqual(hover["border"], "rgb(148, 174, 18)")

    def test_click_submits_existing_form_contract_with_synthetic_password(self):
        self._load(390, 844)
        result = json.loads(
            self.chrome.eval(
                r"""(function(){
                  var f=document.querySelector('form.box');
                  var inp=f.elements.password;
                  var btn=f.querySelector('button[type=submit]');
                  var seen=null;
                  f.addEventListener('submit', function(e){
                    e.preventDefault();
                    seen={action:f.getAttribute('action'), method:f.getAttribute('method'),
                          passwordName:inp.name, passwordType:inp.type,
                          passwordValue:inp.value, required:!!inp.required,
                          buttonType:btn.type, buttonText:btn.textContent};
                  }, {once:true});
                  inp.value='虚构测试口令';
                  btn.click();
                  return JSON.stringify(seen);
                })()"""
            )
        )
        self.assertIsNotNone(result, "点击“进入”后表单没有触发 submit 事件")
        self.assertEqual(result["action"], "/login")
        self.assertEqual(result["method"], "post")
        self.assertEqual(result["passwordName"], "password")
        self.assertEqual(result["passwordType"], "password")
        self.assertEqual(result["passwordValue"], "虚构测试口令")
        self.assertFalse(result["required"])
        self.assertEqual(result["buttonType"], "submit")
        self.assertEqual(result["buttonText"], "进入")

    def test_pet_script_states_are_not_broken_by_login_css(self):
        ident = self.chrome.call(
            "Page.addScriptToEvaluateOnNewDocument", {"source": _PET_STUB}
        )["identifier"]
        try:
            m = self._load(390, 844, settle_ms=100)
            pet = json.loads(
                self.chrome.eval(
                    r"""new Promise(function(resolve){
                      setTimeout(function(){
                        var cs=function(el){return getComputedStyle(el);};
                        var box=document.querySelector('.box').getBoundingClientRect();
                        var cat=document.getElementById('yc-cat').getBoundingClientRect();
                        resolve(JSON.stringify({
                          said:window.__petSaid,
                          loginCss:!!document.getElementById('yc-pet-login-css'),
                          mobileCss:!!document.getElementById('yc-pet-mobile'),
                          toggleDisplay:cs(document.getElementById('yc-toggle')).display,
                          transform:cs(document.getElementById('yc-cat')).transform,
                          bottom:cs(document.getElementById('yc-cat')).bottom,
                          right:cs(document.getElementById('yc-cat')).right,
                          boxBottom:box.bottom, petTop:cat.top,
                          petLeft:cat.left, petRight:cat.right
                        }));
                      }, 1800);
                    })""",
                    await_promise=True,
                )
            )
            self.assertEqual(pet["said"], [["你好呀，我是油墩子 🐱", 3200]])
            self.assertTrue(pet["loginCss"], "应注入 #yc-pet-login-css 隐藏 #yc-toggle")
            self.assertTrue(pet["mobileCss"], "390px 视口应注入 #yc-pet-mobile")
            self.assertEqual(pet["toggleDisplay"], "none")
            self.assertEqual(pet["transform"], "matrix(0.72, 0, 0, 0.72, 0, 0)")
            self.assertEqual(pet["bottom"], "64px")
            self.assertEqual(pet["right"], "12px")
            self.assertGreaterEqual(pet["petTop"], pet["boxBottom"], "宠物不应压到登录卡片")
            self.assertGreater(pet["petLeft"], 0)
            self.assertLessEqual(pet["petRight"], 390)

            urls = [
                e["params"]["request"]["url"]
                for e in self.chrome.events
                if e.get("method") == "Network.requestWillBeSent"
            ]
            self.assertTrue(urls, "应捕获到页面本地资源请求")
            self.assertEqual(
                [u for u in urls if u.startswith(("http://", "https://"))],
                [],
                "登录页不应发起任何外网请求: %r" % (urls,),
            )
            self.assertFalse(any("/pet.js" in u for u in urls), "测试不应加载真实 /pet.js")
            self.assertTrue(any(u.endswith("/logo.png") or "/logo.png?" in u for u in urls))
            # 公开导出已脱敏掉备案号与 gongan.png 引用，不再断言该图片被请求。

            # 桌面视口：不注入移动样式，其余宠物状态不变。
            self.chrome.events.clear()
            desktop = self._load(1024, 768, settle_ms=350)
            state = json.loads(
                self.chrome.eval(
                    "JSON.stringify({loginCss:!!document.getElementById('yc-pet-login-css'),"
                    "mobileCss:!!document.getElementById('yc-pet-mobile'),"
                    "toggleDisplay:getComputedStyle(document.getElementById('yc-toggle')).display,"
                    "transform:getComputedStyle(document.getElementById('yc-cat')).transform})"
                )
            )
            self.assertTrue(state["loginCss"])
            self.assertFalse(state["mobileCss"])
            self.assertEqual(state["toggleDisplay"], "none")
            self.assertEqual(state["transform"], "none")
            self.assertGreaterEqual(desktop["box"]["bottom"], 0)
        finally:
            try:
                self.chrome.call(
                    "Page.removeScriptToEvaluateOnNewDocument", {"identifier": ident}
                )
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
