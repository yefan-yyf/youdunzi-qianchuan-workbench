# -*- coding: utf-8 -*-
"""登录 / 会话版本号（pw_ver）回归测试。

背景：/api/admin/logout-all 会把 board.json 的 pw_ver +1，让所有旧 cookie 失效；
但 /login 以前仍然签发 ver=0 的 cookie，导致登出后重新登录（主账号与子账号）立刻
被判未登录。

覆盖：
  · 纯函数：_users 给主/子账号带规范化后的同一 pw_ver；_user_by_token 只认当前版本
  · 本机 HTTP 端到端（127.0.0.1 随机端口 + 临时 board.json，不触网、不读真实配置）：
    - pw_ver=0 时主/子账号登录均可用
    - 主账号 logout-all 后：旧主/子 cookie 失效；响应里重签的主账号 cookie 可用
    - 主账号、子账号都能用密码重新登录，且新 cookie 可用（本次修复点）
    - 连续第二次 logout-all 后同样成立（版本号累计）
    - 子账号不能调用 logout-all，现有会话不受影响
    - 改密码（pw_ver 已 > 0）后重签 cookie 与重新登录均可用

运行：python3 qc_board/tests/test_session_version.py -v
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


PRIMARY_PW = "test-primary-pw-123"
SUB_PW = "test-sub-pw-456"
NEW_PW = "test-primary-pw-789"


def _conf_data(pw_ver=0):
    """临时配置：主账号 + 一个子账号。都是测试专用假口令，不读真实 board.json。"""
    return {
        "password": PRIMARY_PW,
        "owner_name": "主账号",
        "pw_ver": pw_ver,
        "users": [{
            "name": "子账号",
            "password": SUB_PW,
            "scope": [],
            "ops": {"auth": False, "create": False, "adjust": False},
            "view": {"pet": True, "live": False},
        }],
    }


def _qb_cookie(set_cookie):
    """从 Set-Cookie 里取出 qb=<值>，忽略 Path/HttpOnly 等属性。"""
    assert set_cookie, "缺少 Set-Cookie"
    pair = set_cookie.split(";", 1)[0].strip()
    assert pair.startswith("qb="), pair
    return pair


class SessionVersionUnitTest(unittest.TestCase):
    """不启动服务的纯函数约束。"""

    def test_token_depends_on_pw_ver(self):
        self.assertNotEqual(board._token(PRIMARY_PW), board._token(PRIMARY_PW, 1))

    def test_users_carry_normalized_pw_ver_for_primary_and_sub(self):
        conf = _conf_data(3)
        users = board._users(conf)
        self.assertEqual([u["primary"] for u in users], [True, False])
        self.assertEqual([u["pw_ver"] for u in users], [3, 3])
        for u in users:
            tok_now = board._token(u["password"], u["pw_ver"])
            tok_old = board._token(u["password"], 0)
            self.assertEqual(board._user_by_token(tok_now, conf)["name"], u["name"])
            self.assertIsNone(board._user_by_token(tok_old, conf))
            found = board._find_user(u["password"], conf)
            self.assertEqual(found["name"], u["name"])
            self.assertEqual(found["pw_ver"], 3)

    def test_missing_or_invalid_pw_ver_normalizes_to_zero(self):
        for bad in (None, "", "abc", -5):
            conf = _conf_data(0)
            if bad is None:
                conf.pop("pw_ver")
            else:
                conf["pw_ver"] = bad
            users = board._users(conf)
            self.assertEqual([u["pw_ver"] for u in users], [0, 0], "pw_ver=%r" % (bad,))
            tok = board._token(PRIMARY_PW, 0)
            self.assertEqual(board._user_by_token(tok, conf)["name"], "主账号")


class _HTTPBase(unittest.TestCase):
    """本机回环 HTTP 服务：只用临时 board.json，不读真实配置/令牌。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="qc_session_version_test_")
        self.conf_path = os.path.join(self.tmp, "board.json")
        self._write_conf(0)
        self._patches = [
            mock.patch.object(board, "CONF_PATH", self.conf_path),
            # 不写真实 ops 日志（board.json 的 _save_conf 也只会落到临时目录）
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

    def _write_conf(self, pw_ver):
        with open(self.conf_path, "w", encoding="utf-8") as f:
            json.dump(_conf_data(pw_ver), f, ensure_ascii=False)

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

    def _login(self, password):
        """正常登录：必须 302 + 种 qb cookie，返回 Cookie 请求头的值。"""
        status, hdrs, _raw = self._req("POST", "/login", form={"password": password})
        self.assertEqual(status, 302, "登录应 302 跳转首页")
        self.assertEqual(hdrs.get("location"), "/")
        return _qb_cookie(hdrs.get("set-cookie"))

    def _ping(self, cookie):
        """带 cookie 访问 /api/ping：200=会话有效；302 /login=会话失效。"""
        status, hdrs, _raw = self._req("GET", "/api/ping", cookie=cookie)
        if status == 302:
            self.assertEqual(hdrs.get("location"), "/login")
        return status

    def _logout_all(self, cookie):
        """主账号踢设备：返回 (status, 响应 JSON, 重签的主账号 cookie)。"""
        status, hdrs, raw = self._req("POST", "/api/admin/logout-all", cookie=cookie)
        payload = json.loads(raw.decode("utf-8")) if raw else {}
        fresh = _qb_cookie(hdrs.get("set-cookie")) if status == 200 else None
        return status, payload, fresh


class LoginPwVerFlowTest(_HTTPBase):
    """端到端回归：本次 bug 的直接场景（登出后重登 + 旧会话失效）。"""

    def test_initial_login_works_for_primary_and_sub(self):
        for password in (PRIMARY_PW, SUB_PW):
            cookie = self._login(password)
            self.assertEqual(self._ping(cookie), 200)

    def test_logout_all_invalidates_old_sessions_and_allows_relogin(self):
        primary = self._login(PRIMARY_PW)
        sub = self._login(SUB_PW)
        self.assertEqual(self._ping(primary), 200)
        self.assertEqual(self._ping(sub), 200)

        status, payload, fresh_primary = self._logout_all(primary)
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("ver"), 1)

        # 本机主账号被重签，继续可用；退出前的旧主/子 cookie 立即失效
        self.assertEqual(self._ping(fresh_primary), 200)
        self.assertEqual(self._ping(primary), 302)
        self.assertEqual(self._ping(sub), 302)
        self.assertNotEqual(fresh_primary, primary)

        # 本次修复点：登出后主账号、子账号重新登录都必须拿到当前版本的 cookie
        relogin_primary = self._login(PRIMARY_PW)
        relogin_sub = self._login(SUB_PW)
        self.assertNotEqual(relogin_primary, primary)
        self.assertNotEqual(relogin_sub, sub)
        self.assertEqual(self._ping(relogin_primary), 200)
        self.assertEqual(self._ping(relogin_sub), 200)

        # 旧版本 cookie 不会因为重新登录而复活
        self.assertEqual(self._ping(primary), 302)
        self.assertEqual(self._ping(sub), 302)

    def test_repeated_logout_all_keeps_login_working(self):
        primary = self._login(PRIMARY_PW)
        sub = self._login(SUB_PW)
        for expected_ver in (1, 2):
            old_primary, old_sub = primary, sub
            status, payload, fresh_primary = self._logout_all(old_primary)
            self.assertEqual(status, 200)
            self.assertEqual(payload.get("ver"), expected_ver)

            self.assertEqual(self._ping(fresh_primary), 200)
            self.assertEqual(self._ping(old_primary), 302)
            self.assertEqual(self._ping(old_sub), 302)

            primary = self._login(PRIMARY_PW)
            sub = self._login(SUB_PW)
            self.assertEqual(self._ping(primary), 200)
            self.assertEqual(self._ping(sub), 200)
            self.assertEqual(self._ping(old_primary), 302)
            self.assertEqual(self._ping(old_sub), 302)

    def test_subaccount_cannot_logout_all_and_sessions_remain(self):
        primary = self._login(PRIMARY_PW)
        sub = self._login(SUB_PW)
        status, _hdrs, _raw = self._req("POST", "/api/admin/logout-all", cookie=sub)
        self.assertEqual(status, 403)
        self.assertEqual(self._ping(primary), 200)
        self.assertEqual(self._ping(sub), 200)
        # 版本号没有被子账号改动，主账号仍然可以正常踢设备
        status, payload, fresh = self._logout_all(primary)
        self.assertEqual(status, 200)
        self.assertEqual(payload.get("ver"), 1)
        self.assertEqual(self._ping(fresh), 200)
        self.assertEqual(self._ping(sub), 302)

    def test_non_positive_or_malformed_pw_ver_login_uses_normalized_zero(self):
        """pw_ver 为 -3 / "abc" 时 _users 归 0；登录签发也必须是 0，否则自己签的 cookie 自己验不过。"""
        for bad in (-3, "abc"):
            self._write_conf(bad)
            cookie = self._login(PRIMARY_PW)
            self.assertEqual(self._ping(cookie), 200, "pw_ver=%r" % (bad,))
            sub_cookie = self._login(SUB_PW)
            self.assertEqual(self._ping(sub_cookie), 200, "pw_ver=%r" % (bad,))

    def test_password_change_with_bumped_version_allows_relogin(self):
        primary = self._login(PRIMARY_PW)
        # 真实用户可能先点过「全设备下线」，此时 pw_ver 已经是 1
        status, payload, _fresh = self._logout_all(primary)
        self.assertEqual(status, 200)
        self.assertEqual(payload.get("ver"), 1)
        primary = self._login(PRIMARY_PW)
        self.assertEqual(self._ping(primary), 200)

        status, hdrs, raw = self._req(
            "POST", "/api/admin/password", cookie=primary,
            json_body={"old": PRIMARY_PW, "new": NEW_PW})
        self.assertEqual(status, 200, raw)
        changed = _qb_cookie(hdrs.get("set-cookie"))
        self.assertEqual(self._ping(changed), 200)
        self.assertEqual(self._ping(primary), 302)

        # 新密码重新登录（pw_ver 仍是 1）必须可用；旧密码不再可用
        relogin = self._login(NEW_PW)
        self.assertEqual(self._ping(relogin), 200)
        status, hdrs, _raw = self._req("POST", "/login", form={"password": PRIMARY_PW})
        self.assertEqual(status, 200)
        self.assertNotIn("set-cookie", hdrs)

    def test_wrong_password_still_rejected_without_cookie(self):
        status, hdrs, _raw = self._req("POST", "/login", form={"password": "wrong-password"})
        self.assertEqual(status, 200)
        self.assertNotIn("set-cookie", hdrs)


if __name__ == "__main__":
    unittest.main()
