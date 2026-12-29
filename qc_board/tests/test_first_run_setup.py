# -*- coding: utf-8 -*-
"""首次部署 / 首次设置访问密码回归测试。

背景：公开仓库的 board.json.example 以前带中文占位密码，首次部署照抄后既不是
真实密码，又会让 hmac.compare_digest 对非 ASCII str 抛 TypeError，登录永远失败。

修复后的行为：
  · password 为空或仍是示例占位 → 视为未设置；首次访问进入「首次设置」页，
    设置至少 8 位的访问密码（两次确认）后自动登录；不再暴露登录页。
  · 设置完成（或启动前已填真实密码）→ /setup 不再可用，/login 正常工作。
  · 设置页只替换 LOGIN_HTML 的标题/说明/表单，不改动登录页本体。
  · 主密码与子账号密码的比较支持中文等非 ASCII 字符。

测试只使用临时 board.json 与 127.0.0.1 随机端口，不触网、不读写真实配置。

运行：python3 qc_board/tests/test_first_run_setup.py -v
"""
import http.client
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlencode

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
if BOARD_ROOT not in sys.path:
    sys.path.insert(0, BOARD_ROOT)

import board  # noqa: E402


OLD_PLACEHOLDER = "填这里：改成你的登录密码"
NEW_PLACEHOLDER = "<请改成你自己的登录密码>"
UNICODE_PW = "测试密码Abc123!"
NEW_UNICODE_PW = "新密码Xyz7890!"
SUB_PW = "子账号密码123456"


def _qb_cookie(set_cookie):
    assert set_cookie, "缺少 Set-Cookie"
    pair = set_cookie.split(";", 1)[0].strip()
    assert pair.startswith("qb="), pair
    return pair


class FirstRunSetupUnitTest(unittest.TestCase):
    """纯函数：占位密码识别、非 ASCII 比较、设置页文案。"""

    def test_placeholder_or_blank_needs_setup(self):
        for pw in ("", "   ", NEW_PLACEHOLDER, OLD_PLACEHOLDER):
            conf = {"password": pw}
            self.assertTrue(board._needs_setup(conf), repr(pw))
            self.assertFalse(any(u.get("primary") for u in board._users(conf)), repr(pw))

    def test_real_password_skips_setup(self):
        for pw in ("real-password-123", UNICODE_PW):
            conf = {"password": pw}
            self.assertFalse(board._needs_setup(conf), repr(pw))
            self.assertTrue(any(u.get("primary") for u in board._users(conf)), repr(pw))

    def test_subaccount_alone_does_not_count_as_setup(self):
        conf = {"password": "", "users": [{"name": "运营", "password": SUB_PW, "scope": []}]}
        self.assertTrue(board._needs_setup(conf))
        self.assertIsNotNone(board._find_user(SUB_PW, conf))

    def test_unicode_password_compare_token_and_lookup(self):
        self.assertTrue(board._pw_eq(UNICODE_PW, UNICODE_PW))
        self.assertFalse(board._pw_eq(UNICODE_PW, NEW_UNICODE_PW))
        conf = {"password": UNICODE_PW}
        found = board._find_user(UNICODE_PW, conf)
        self.assertIsNotNone(found)
        self.assertTrue(found["primary"])
        token = board._token(UNICODE_PW, found.get("pw_ver") or 0)
        self.assertEqual(board._user_by_token(token, conf)["name"], "主账号")

    def test_setup_html_is_reused_login_shell_with_setup_form(self):
        html = board._setup_html()
        self.assertIn("<title>首次设置 · 油墩子千川投放助手</title>", html)
        self.assertIn("<p class=\"sub\">首次使用，请设置访问密码</p>", html)
        self.assertIn('action="/setup"', html)
        self.assertNotIn('action="/login"', html)
        self.assertIn('name="password"', html)
        self.assertIn('name="password2"', html)
        self.assertIn("设置密码（至少 8 位）", html)
        self.assertIn("再输入一次密码", html)
        self.assertIn("设置并进入", html)
        self.assertNotIn("{{ERR}}", html)
        err = board._setup_html("<script>x</script>")
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", err)
        self.assertNotIn("<script>x</script>", err)


class _HTTPBase(unittest.TestCase):
    """本机回环 HTTP 服务：只用临时 board.json，不读真实配置/令牌。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qc_first_run_setup_test_")
        self.conf_path = os.path.join(self.tmp, "board.json")
        self._write_conf(password="")
        self._patches = [
            mock.patch.object(board, "CONF_PATH", self.conf_path),
            mock.patch.object(board.qc_ops, "log"),
        ]
        for p in self._patches:
            p.start()
        board.LOGIN_FAIL.clear()
        board.LOGIN_LOCK.clear()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), board.Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        for p in reversed(self._patches):
            p.stop()
        board.LOGIN_FAIL.clear()
        board.LOGIN_LOCK.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_conf(self, password="", users=None):
        conf = {"password": password, "port": 8899, "owner_name": "主账号"}
        if users is not None:
            conf["users"] = users
        with open(self.conf_path, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False)

    def _read_conf(self):
        with open(self.conf_path, encoding="utf-8") as f:
            return json.load(f)

    def _req(self, method, path, cookie=None, form=None, json_body=None):
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        body = None
        if form is not None:
            body = urlencode(form).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if body is None and method == "POST":
            body = b""
        headers["Content-Length"] = str(len(body or b""))
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, raw
        finally:
            conn.close()


class FirstRunSetupFlowTest(_HTTPBase):
    """端到端：首次部署 → 设置密码 → 自动登录 → 设置入口关闭。"""

    def test_fresh_deployment_goes_to_setup_not_login(self):
        for pw in ("", NEW_PLACEHOLDER):
            self._write_conf(password=pw)
            # 受保护页先按老规矩 302 /login（不读配置），/login 再按需转 /setup
            status, hdrs, _raw = self._req("GET", "/")
            self.assertEqual(status, 302, "空/占位密码的首次访问不应直接显示登录页")
            self.assertEqual(hdrs.get("location"), "/login")

            status, hdrs, _raw = self._req("GET", "/login")
            self.assertEqual(status, 302)
            self.assertEqual(hdrs.get("location"), "/setup")
            status, hdrs, _raw = self._req("GET", "/api/ping")
            self.assertEqual(status, 302)
            self.assertEqual(hdrs.get("location"), "/login")

            status, hdrs, raw = self._req("GET", "/setup")
            self.assertEqual(status, 200)
            text = raw.decode("utf-8")
            self.assertIn("首次使用，请设置访问密码", text)
            self.assertIn('action="/setup"', text)
            self.assertNotIn('action="/login"', text)

    def test_setup_validation_does_not_save(self):
        status, hdrs, raw = self._req(
            "POST", "/setup", form={"password": "short", "password2": "short"})
        self.assertEqual(status, 200)
        self.assertIn("密码至少 8 位", raw.decode("utf-8"))
        self.assertNotIn("set-cookie", hdrs)
        self.assertEqual(self._read_conf()["password"], "")

        status, hdrs, raw = self._req(
            "POST", "/setup", form={"password": "longenough1", "password2": "longenough2"})
        self.assertEqual(status, 200)
        self.assertIn("两次输入的密码不一致", raw.decode("utf-8"))
        self.assertNotIn("set-cookie", hdrs)
        self.assertEqual(self._read_conf()["password"], "")
        self.assertTrue(board._needs_setup(self._read_conf()))

        # 校验失败后仍停留在设置流程（/login 会继续把人送回 /setup）
        status, hdrs, _raw = self._req("GET", "/")
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/login")
        status, hdrs, _raw = self._req("GET", "/login")
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/setup")

    def test_setup_rejects_subaccount_password_collision(self):
        users = [{"name": "运营子账号", "password": SUB_PW, "scope": []}]
        self._write_conf(password="", users=users)
        status, hdrs, raw = self._req(
            "POST", "/setup", form={"password": SUB_PW, "password2": SUB_PW})
        self.assertEqual(status, 200)
        self.assertIn("不能与子账号", raw.decode("utf-8"))
        self.assertEqual(self._read_conf()["password"], "")
        self.assertTrue(board._needs_setup(self._read_conf()))

    def test_setup_saves_password_autologins_and_closes_setup(self):
        status, hdrs, _raw = self._req(
            "POST", "/setup", form={"password": UNICODE_PW, "password2": UNICODE_PW})
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/")
        set_cookie = hdrs.get("set-cookie")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        cookie = _qb_cookie(set_cookie)

        saved = self._read_conf()
        self.assertEqual(saved["password"], UNICODE_PW)
        self.assertEqual(saved["owner_name"], "主账号")
        self.assertFalse(board._needs_setup(saved))
        self.assertIsNotNone(board._find_user(UNICODE_PW, saved))

        # 设置后自动登录：接口与首页都可用
        status, hdrs, _raw = self._req("GET", "/api/ping", cookie=cookie)
        self.assertEqual(status, 200)
        status, hdrs, _raw = self._req("GET", "/", cookie=cookie)
        self.assertEqual(status, 200)

        # 未登录不再进入设置页，而是普通登录页
        status, hdrs, _raw = self._req("GET", "/")
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/login")
        status, hdrs, _raw = self._req("GET", "/setup")
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/login")
        status, hdrs, raw = self._req("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn("请输入访问密码", raw.decode("utf-8"))

        # 不能二次初始化覆盖已有主密码
        other = "另一个密码Abc999"
        status, hdrs, _raw = self._req(
            "POST", "/setup", form={"password": other, "password2": other})
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/login")
        self.assertEqual(self._read_conf()["password"], UNICODE_PW)

        # 原有的普通登录流程恢复
        status, hdrs, _raw = self._req("POST", "/login", form={"password": UNICODE_PW})
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/")
        login_cookie = _qb_cookie(hdrs.get("set-cookie"))
        status, hdrs, _raw = self._req("GET", "/api/ping", cookie=login_cookie)
        self.assertEqual(status, 200)

        # 中文密码修改（原先 compare_digest 对非 ASCII str 会 TypeError）
        status, hdrs, raw = self._req(
            "POST", "/api/admin/password", cookie=login_cookie,
            json_body={"old": UNICODE_PW, "new": NEW_UNICODE_PW})
        self.assertEqual(status, 200, raw)
        self.assertTrue(json.loads(raw.decode("utf-8")).get("ok"))
        self.assertEqual(self._read_conf()["password"], NEW_UNICODE_PW)
        self.assertIsNotNone(board._find_user(NEW_UNICODE_PW, self._read_conf()))
        self.assertIsNone(board._find_user(UNICODE_PW, self._read_conf()))

    def test_preconfigured_password_skips_setup(self):
        self._write_conf(password=UNICODE_PW)
        status, hdrs, _raw = self._req("GET", "/")
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/login")
        status, hdrs, _raw = self._req("GET", "/setup")
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/login")
        # 已有真实密码时，POST /setup 也不能覆盖
        status, hdrs, _raw = self._req(
            "POST", "/setup", form={"password": NEW_UNICODE_PW, "password2": NEW_UNICODE_PW})
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/login")
        self.assertEqual(self._read_conf()["password"], UNICODE_PW)

        status, hdrs, _raw = self._req("POST", "/login", form={"password": UNICODE_PW})
        self.assertEqual(status, 302)
        self.assertEqual(hdrs.get("location"), "/")
        cookie = _qb_cookie(hdrs.get("set-cookie"))
        status, hdrs, _raw = self._req("GET", "/api/ping", cookie=cookie)
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
