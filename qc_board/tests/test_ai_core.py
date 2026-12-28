# -*- coding: utf-8 -*-
"""ai_core 回归测试（完全离线：临时状态目录 + 127.0.0.1 fake provider）。

覆盖：
  · 设置：默认值、保存/校验、Key 永不回显/日志、clear_key、config_rev 与测试失效、
    notice_ack_version/enabled 门禁、0600/0700、损坏 fail-closed、原子写失败不破坏旧文件。
  · 记录：new/get/list/delete/update_ai/public_record、跨 uid 隔离、摘要不含盘面、
    全有或全无删除、失败更新不破坏原文件。
  · 用量/额度：own 不设每日硬限额（历史超限记录仍可调用，仅记录用量）、
    共享池/per_sub 仍限流、跨日滚存、invoke_model 记账、账本不含内容/Key。
  · 凭据解析：own/shared/none 全部路径，绝不静默回退。
  · 模型调用：Bearer/无鉴权、max_tokens=16 测试、temperature、错误码映射、上游 body
    不透传、禁重定向、超时、响应体过大、非 JSON、截断、估算 usage、busy。
  · URL 安全：https-only 公网、allow_local、元数据/链路本地/组播/未指定/保留/IPv4-mapped、
    DNS rebinding（保存与调用两次校验）、DNS 失败容忍策略、userinfo/query/fragment/反斜杠。
  · test_connection：限频（5/h、20/day、失败也计数、未配置不计数）、配置变更竞态。

运行：python3 qc_board/tests/test_ai_core.py -v
      （或 python3 -m unittest qc_board.tests.test_ai_core -v）
"""
import io
import json
import logging
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(os.path.dirname(_HERE))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from qc_board import ai_core  # noqa: E402

NOTICE = ai_core.NOTICE_VERSION
SECRET = "sk-test-secret-KEY-9f3a"
UPSTREAM_SECRET = "UPSTREAM_SECRET_BODY_should_never_leak"


# --------------------------------------------------------------------------- #
# Fake OpenAI-compatible provider（仅 127.0.0.1，随机端口）
# --------------------------------------------------------------------------- #
class FakeProvider(object):
    def __init__(self):
        self.requests = []
        self.mode = "ok"
        self.delay = 0.0
        self.target_hits = 0
        self.lock = threading.Lock()
        self.request_event = threading.Event()
        self.port = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # 安静
                pass

            def _body(self, obj):
                return json.dumps(obj, ensure_ascii=False).encode("utf-8")

            def _send(self, status, body=b"", headers=None, ctype="application/json"):
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    for k, v in (headers or {}).items():
                        self.send_header(k, v)
                    self.end_headers()
                    if body:
                        self.wfile.write(body)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def _ok_payload(self, content="OK", with_usage=True, finish="stop"):
                msg = {"role": "assistant", "content": content}
                obj = {"id": "chatcmpl-test", "choices": [{"index": 0, "message": msg, "finish_reason": finish}]}
                if with_usage:
                    obj["usage"] = {"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13}
                return obj

            def do_POST(self):
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                raw = self.rfile.read(n) if n > 0 else b""
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    parsed = None
                with outer.lock:
                    outer.requests.append({
                        "path": self.path,
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                        "raw_headers": dict(self.headers),
                        "json": parsed,
                        "raw": raw,
                    })
                outer.request_event.set()
                if "/target/" in self.path:
                    with outer.lock:
                        outer.target_hits += 1
                mode = outer.mode
                if mode == "slow":
                    time.sleep(outer.delay)
                if mode == "redirect":
                    self._send(302, b"", {"Location": "http://127.0.0.1:%d/target/chat/completions" % outer.port})
                    return
                if mode in ("400", "401", "403", "404", "429", "500", "503"):
                    self._send(int(mode), self._body({"error": {"message": UPSTREAM_SECRET, "type": "test_err"}}))
                    return
                if mode == "invalid_json":
                    self._send(200, b"this is not json UPSTREAM_SECRET_BODY")
                    return
                if mode == "bad_shape":
                    self._send(200, self._body({"hello": "world"}))
                    return
                if mode == "empty_content":
                    self._send(200, self._body(self._ok_payload(content="   ")))
                    return
                if mode == "truncated":
                    self._send(200, self._body(self._ok_payload(content="部分输出", finish="length")))
                    return
                if mode == "huge":
                    self._send(200, self._body(self._ok_payload(content="x" * 300000)))
                    return
                if mode == "huge_nolen":
                    body = self._body(self._ok_payload(content="x" * 300000))
                    try:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.end_headers()
                        self.wfile.write(body)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    self.close_connection = True
                    return
                if mode == "no_usage":
                    self._send(200, self._body(self._ok_payload(with_usage=False)))
                    return
                if mode == "body_secret_error":
                    # 200 但结构错误，body 中有标记；错误文案也不应包含它
                    self._send(200, self._body({"error": {"message": UPSTREAM_SECRET}}))
                    return
                self._send(200, self._body(self._ok_payload()))

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def base_url(self, prefix="/v1"):
        return "http://127.0.0.1:%d%s" % (self.port, prefix)

    def stop(self):
        try:
            self.httpd.shutdown()
        except Exception:
            pass
        try:
            self.httpd.server_close()
        except Exception:
            pass


def _gai_for(ip):
    def _gai(host, port, family=0, type=0, proto=0, flags=0):
        fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(fam, socket.SOCK_STREAM, 6, "", (ip, port))]
    return _gai


# --------------------------------------------------------------------------- #
# 基础类
# --------------------------------------------------------------------------- #
class AITestBase(unittest.TestCase):
    def setUp(self):
        self._old_env = os.environ.pop("QC_AI_STATE_DIR", None)
        self._old_state_dir = ai_core.STATE_DIR
        self.tmp = tempfile.mkdtemp(prefix="qc_ai_core_test_")
        os.environ["QC_AI_STATE_DIR"] = self.tmp
        ai_core.reset_test_rate_limit()

    def tearDown(self):
        ai_core.reset_test_rate_limit()
        os.environ.pop("QC_AI_STATE_DIR", None)
        if self._old_env is not None:
            os.environ["QC_AI_STATE_DIR"] = self._old_env
        ai_core.STATE_DIR = self._old_state_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- helpers ----
    def configure(self, base_url, uid="primary", key=SECRET, model="test-model",
                  modules=None, **extra):
        body = {"provider": "custom", "base_url": base_url, "model": model, "allow_local": True}
        if key is not None:
            body["api_key"] = key
        if modules is not None:
            body["modules"] = modules
            body.setdefault("notice_ack_version", NOTICE)
        body.update(extra)
        return ai_core.save_settings(uid, body)

    def settings_path(self):
        return os.path.join(self.tmp, "settings.json")

    def set_mode(self, mode, delay=0.0):
        self.provider.mode = mode
        self.provider.delay = delay

    def assertNoSecret(self, text, *secrets):
        for s in (secrets or (SECRET,)):
            self.assertNotIn(s, text, "secret leaked: %r" % (s,))
        self.assertNotIn(UPSTREAM_SECRET, text)


# --------------------------------------------------------------------------- #
# 设置
# --------------------------------------------------------------------------- #
class SettingsTests(AITestBase):
    def test_defaults_public_shape_and_no_secret(self):
        p = ai_core.public_settings("primary")
        for k in ("provider", "base_url", "model", "has_key", "auth_mode", "allow_local",
                  "timeout_sec", "max_output_tokens", "daily_call_limit", "daily_token_limit",
                  "config_rev", "test", "modules", "notice_ack_version", "notice_version",
                  "configured", "has_config", "usage"):
            self.assertIn(k, p)
        self.assertFalse(p["configured"])
        self.assertFalse(p["has_config"])
        self.assertFalse(p["has_key"])
        self.assertEqual(p["notice_version"], NOTICE)
        self.assertEqual(p["test"]["status"], "untested")
        self.assertFalse(p["test"]["valid"])
        self.assertEqual(set(p["modules"]), set(ai_core.MODULES))
        for m in ai_core.MODULES:
            self.assertEqual(p["modules"][m], {"enabled": False, "auto": False})
        # 输出预算默认 2048；自有 Key 每日限额字段仍兼容返回，但用量语义为不限
        self.assertEqual(p["max_output_tokens"], 2048)
        self.assertEqual((p["daily_call_limit"], p["daily_token_limit"]), (20, 60000))
        self.assertIs(p["usage"]["unlimited"], True)
        self.assertIsNone(p["usage"]["limits"])
        self.assertIsNone(p["usage"]["remaining_calls"])
        self.assertIsNone(p["usage"]["remaining_tokens"])
        self.assertNotIn("api_key", p)
        self.assertNotIn("key", p)
        # 默认不写文件
        self.assertFalse(os.path.exists(self.settings_path()))

    def test_legacy_max_output_tokens_500_normalized_to_2048(self):
        # 模拟生产历史 settings.json：旧版本保存的 max_output_tokens=500
        doc = {
            "schema": ai_core.SETTINGS_SCHEMA,
            "identities": {"primary": {
                "provider": "custom",
                "base_url": "http://127.0.0.1:9999/v1",
                "model": "legacy-model",
                "api_key": SECRET,
                "auth_mode": "bearer",
                "allow_local": True,
                "timeout_sec": 17,
                "max_output_tokens": 500,
                "daily_call_limit": 20,
                "daily_token_limit": 60000,
                "config_rev": 3,
                "test": None,
                "modules": {"plan": {"enabled": True, "auto": False},
                            "account": {"enabled": False, "auto": False},
                            "liuyao": {"enabled": False, "auto": False},
                            "qimen": {"enabled": False, "auto": False}},
                "notice_ack_version": NOTICE,
            }},
        }
        with open(self.settings_path(), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        os.chmod(self.settings_path(), 0o600)
        p = ai_core.public_settings("primary")
        self.assertEqual(p["max_output_tokens"], 2048)
        # 不丢用户其他设置与 key
        self.assertTrue(p["has_key"])
        self.assertTrue(p["configured"])
        self.assertEqual((p["model"], p["base_url"]), ("legacy-model", "http://127.0.0.1:9999/v1"))
        self.assertEqual((p["timeout_sec"], p["config_rev"]), (17, 3))
        self.assertEqual((p["daily_call_limit"], p["daily_token_limit"]), (20, 60000))
        self.assertTrue(p["modules"]["plan"]["enabled"])
        # 读取出的调用配置与归一化结果都是 2048，不会再继续发 500
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        self.assertEqual(cfg["max_output_tokens"], 2048)
        self.assertEqual(cfg["api_key"], SECRET)
        merged, mt, _ = ai_core._normalize_call_config(doc["identities"]["primary"], None, None)
        self.assertEqual(merged["max_output_tokens"], 2048)
        self.assertEqual(mt, 2048)
        # 再保存任意其他字段：归一后的 2048 落盘，key 与其他设置不丢，非连接字段不升 config_rev
        p2 = ai_core.save_settings("primary", {"timeout_sec": 21})
        self.assertEqual(p2["max_output_tokens"], 2048)
        self.assertEqual(p2["config_rev"], 3)
        self.assertTrue(p2["has_key"])
        with open(self.settings_path(), encoding="utf-8") as f:
            stored = json.load(f)["identities"]["primary"]
        self.assertEqual(stored["max_output_tokens"], 2048)
        self.assertEqual(stored["api_key"], SECRET)
        self.assertEqual(stored["model"], "legacy-model")
        self.assertEqual(stored["timeout_sec"], 21)
        # 低于 MIN 或越界的历史值同样归一为默认 2048；新范围内取值原样保留
        for legacy in (100, 500, 1599, 20000):
            self.assertEqual(
                ai_core._merge_identity({"max_output_tokens": legacy})["max_output_tokens"],
                2048, "legacy=%r" % (legacy,))
        for okv in (1600, 2048, 4096, 16384):
            self.assertEqual(
                ai_core._merge_identity({"max_output_tokens": okv})["max_output_tokens"], okv)

    def test_save_key_never_echoed_and_permissions(self):
        p = self.configure("http://127.0.0.1:9999/v1")
        self.assertTrue(p["has_key"])
        self.assertTrue(p["configured"])
        self.assertEqual(p["config_rev"], 1)
        self.assertEqual(p["test"]["status"], "untested")
        dumped = json.dumps(p, ensure_ascii=False)
        self.assertNotIn(SECRET, dumped)
        self.assertNotIn("api_key", dumped)
        # 不存在掩码/前缀/哈希字段
        self.assertFalse(any("key" in k and k != "has_key" for k in p.keys()))
        # 文件：0600；目录：0700；文件内确实存了 key（服务端自用）
        st = os.stat(self.settings_path())
        self.assertEqual(st.st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.tmp).st_mode & 0o777, 0o700)
        with open(self.settings_path(), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["identities"]["primary"]["api_key"], SECRET)
        self.assertEqual(doc["schema"], ai_core.SETTINGS_SCHEMA)
        # 另一个 uid 看不到、has_key=false
        other = ai_core.public_settings("u_other")
        self.assertFalse(other["has_key"])
        self.assertFalse(other["configured"])
        self.assertNotIn(SECRET, json.dumps(other, ensure_ascii=False))

    def test_key_keep_clear_and_validation(self):
        self.configure("http://127.0.0.1:9999/v1")
        # 不传 api_key（或传空串）→ 保留
        p = ai_core.save_settings("primary", {"model": "m2"})
        self.assertTrue(p["has_key"])
        self.assertEqual(p["model"], "m2")
        self.assertEqual(p["config_rev"], 2)
        p = ai_core.save_settings("primary", {"api_key": "   "})
        self.assertTrue(p["has_key"])
        self.assertEqual(p["config_rev"], 2)
        # clear_key 清空
        p = ai_core.save_settings("primary", {"clear_key": True})
        self.assertFalse(p["has_key"])
        self.assertFalse(p["configured"])
        self.assertEqual(p["config_rev"], 3)
        # 清除 + 同时给非空 key → 冲突
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"clear_key": True, "api_key": "sk-x"})
        self.assertEqual(cm.exception.code, "bad_request")
        # 非法 key：控制字符 / 非 ASCII / 超长
        for bad in ("sk-a\nb", "sk-a\rb", "sk-中文", "sk-" + "a" * 501, "sk-a b"):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.save_settings("primary", {"api_key": bad})
            self.assertEqual(cm.exception.code, "bad_request")
        # 非法 key 后原配置未变
        p = ai_core.public_settings("primary")
        self.assertFalse(p["has_key"])
        self.assertEqual(p["config_rev"], 3)
        # 非法输入类型
        for body in (None, [], "x", {"clear_key": "yes"}, {"model": 3},
                     {"base_url": 3}, {"auth_mode": "basic"}, {"allow_local": "true"},
                     {"provider": 1}, {"modules": []}, {"modules": {"nope": {"enabled": True}}},
                     {"modules": {"liuyao": {"enabled": "yes"}}},
                     {"modules": {"liuyao": {"enabled": True, "extra": 1}}}):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.save_settings("primary", body)
            self.assertEqual(cm.exception.code, "bad_request", "body=%r" % (body,))
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("../bad", {})
        self.assertEqual(cm.exception.code, "bad_uid")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"model": "bad model name"})
        self.assertEqual(cm.exception.code, "bad_request")

    def test_numeric_bounds_and_model_rules(self):
        self.configure("http://127.0.0.1:9999/v1")
        bad = [
            {"timeout_sec": 4}, {"timeout_sec": 121}, {"timeout_sec": 0},
            {"timeout_sec": True}, {"timeout_sec": "abc"}, {"timeout_sec": 5.5},
            {"max_output_tokens": 99}, {"max_output_tokens": 500}, {"max_output_tokens": 1599},
            {"max_output_tokens": 16385},
            {"daily_call_limit": 0}, {"daily_call_limit": 51},
            {"daily_token_limit": 999}, {"daily_token_limit": 200001},
            {"model": "m" * 121}, {"model": "bad\nmodel"}, {"provider": "p" * 41},
        ]
        for body in bad:
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.save_settings("primary", body)
            self.assertEqual(cm.exception.code, "bad_request", "body=%r" % (body,))
        p = self.configure("http://127.0.0.1:9999/v1", timeout_sec=5, max_output_tokens=1600,
                           daily_call_limit=1, daily_token_limit=1000)
        self.assertEqual((p["timeout_sec"], p["max_output_tokens"]), (5, 1600))
        self.assertEqual((p["daily_call_limit"], p["daily_token_limit"]), (1, 1000))
        p = ai_core.save_settings("primary", {"timeout_sec": 60, "max_output_tokens": 4096,
                                              "daily_call_limit": 50, "daily_token_limit": 200000,
                                              "unknown_field": "ignored"})
        self.assertEqual((p["timeout_sec"], p["max_output_tokens"]), (60, 4096))
        # R16：上限放开到 16384 输出 / 120s 超时，仍拒绝越界值
        p = ai_core.save_settings("primary", {"timeout_sec": 120, "max_output_tokens": 16384})
        self.assertEqual((p["timeout_sec"], p["max_output_tokens"]), (120, 16384))
        self.assertEqual((p["daily_call_limit"], p["daily_token_limit"]), (50, 200000))
        self.assertEqual(p["config_rev"], 1)  # 非连接字段不升版本
        # 中间值也可保存
        p = ai_core.save_settings("primary", {"max_output_tokens": 2048})
        self.assertEqual(p["max_output_tokens"], 2048)

    def test_config_rev_and_test_staleness(self):
        self.configure("http://127.0.0.1:9999/v1")
        # 直接写入一个绑定当前 rev 的通过测试记录（模拟 test_connection 成功）
        with open(self.settings_path(), encoding="utf-8") as f:
            doc = json.load(f)
        doc["identities"]["primary"]["test"] = {
            "rev": 1, "ok": True, "at": "2026-01-01T00:00:00.000+08:00",
            "latency_ms": 12, "error_code": None, "message": "连接成功",
        }
        with open(self.settings_path(), "w", encoding="utf-8") as f:
            json.dump(doc, f)
        os.chmod(self.settings_path(), 0o600)
        p = ai_core.public_settings("primary")
        self.assertEqual(p["test"]["status"], "passed")
        self.assertTrue(p["test"]["valid"])
        self.assertTrue(p["test"]["ok"])
        self.assertEqual(p["test"]["latency_ms"], 12)

        # 非连接字段：rev 不变，测试仍有效
        p = ai_core.save_settings("primary", {"timeout_sec": 20, "daily_call_limit": 5})
        self.assertEqual(p["config_rev"], 1)
        self.assertEqual(p["test"]["status"], "passed")
        self.assertTrue(p["test"]["valid"])

        # 改 model → rev+1，旧测试 stale（不删除记录，但 valid=false）
        p = ai_core.save_settings("primary", {"model": "another-model"})
        self.assertEqual(p["config_rev"], 2)
        self.assertEqual(p["test"]["status"], "stale")
        self.assertFalse(p["test"]["valid"])
        self.assertFalse(p["test"]["ok"])
        # 改 base_url / key / auth_mode / allow_local 都升版本
        p = ai_core.save_settings("primary", {"base_url": "http://127.0.0.1:9998/v1"})
        self.assertEqual(p["config_rev"], 3)
        p = ai_core.save_settings("primary", {"api_key": "sk-new-key"})
        self.assertEqual(p["config_rev"], 4)
        self.assertEqual(p["test"]["status"], "stale")
        p = ai_core.save_settings("primary", {"auth_mode": "none"})
        self.assertEqual(p["config_rev"], 5)
        # base_url 仍为 loopback，单独把 allow_local 关掉必须被拒绝，且配置不被破坏
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"allow_local": False})
        self.assertEqual(cm.exception.code, "url_not_allowed")
        self.assertEqual(ai_core.public_settings("primary")["config_rev"], 5)
        self.assertTrue(ai_core.public_settings("primary")["allow_local"])
        # 同时换成公网 https 并关闭 allow_local → 成功
        p = ai_core.save_settings("primary", {"base_url": "https://93.184.216.34/v1", "allow_local": False})
        self.assertEqual(p["config_rev"], 6)
        self.assertFalse(p["allow_local"])

    def test_modules_notice_gate_and_persistence(self):
        self.configure("http://127.0.0.1:9999/v1")
        p = ai_core.public_settings("primary")
        self.assertEqual(p["notice_ack_version"], None)
        self.assertFalse(ai_core.module_enabled("primary", "liuyao"))

        # 未带 ack 开启 → 409 notice_required，且原来配置/模块不变
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"modules": {"liuyao": {"enabled": True}}})
        self.assertEqual(cm.exception.code, "notice_required")
        self.assertFalse(ai_core.public_settings("primary")["modules"]["liuyao"]["enabled"])
        # 错误 ack
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"modules": {"liuyao": {"enabled": True}},
                                              "notice_ack_version": "ai_notice_v0"})
        self.assertEqual(cm.exception.code, "notice_required")
        # 正确 ack → 开启，持久化
        p = ai_core.save_settings("primary", {"modules": {"liuyao": {"enabled": True}},
                                              "notice_ack_version": NOTICE})
        self.assertTrue(p["modules"]["liuyao"]["enabled"])
        self.assertFalse(p["modules"]["liuyao"]["auto"])
        self.assertEqual(p["notice_ack_version"], NOTICE)
        self.assertTrue(ai_core.module_enabled("primary", "liuyao"))
        self.assertTrue(ai_core.notice_acknowledged("primary"))
        self.assertFalse(ai_core.module_enabled("primary", "qimen"))
        self.assertFalse(ai_core.module_enabled("u_other", "liuyao"))

        # auto=true 在未显式 enabled=false 时强制 enabled=true（新模块需 ack）
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"modules": {"qimen": {"auto": True}}})
        self.assertEqual(cm.exception.code, "notice_required")
        p = ai_core.save_settings("primary", {"modules": {"qimen": {"auto": True}},
                                              "notice_ack_version": NOTICE})
        self.assertEqual(p["modules"]["qimen"], {"enabled": True, "auto": True})
        # 已在运行的模块加 auto 不需要重新带 ack
        p = ai_core.save_settings("primary", {"modules": {"liuyao": {"auto": True}}})
        self.assertEqual(p["modules"]["liuyao"], {"enabled": True, "auto": True})
        # 显式 enabled=false + auto=true → 以 enabled=false 为准，auto 被清
        p = ai_core.save_settings("primary", {"modules": {"liuyao": {"enabled": False, "auto": True}},
                                              "notice_ack_version": NOTICE})
        self.assertEqual(p["modules"]["liuyao"], {"enabled": False, "auto": False})
        # 再开启仍需本次请求带 ack
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"modules": {"liuyao": {"enabled": True}}})
        self.assertEqual(cm.exception.code, "notice_required")
        p = ai_core.save_settings("primary", {"modules": {"liuyao": {"enabled": True, "auto": True}},
                                              "notice_ack_version": NOTICE})
        self.assertEqual(p["modules"]["liuyao"], {"enabled": True, "auto": True})

        # 若存储的告知版本不是当前版本（例如告知升级），module_enabled 返回 False
        with open(self.settings_path(), encoding="utf-8") as f:
            doc = json.load(f)
        doc["identities"]["primary"]["notice_ack_version"] = "ai_notice_v0"
        with open(self.settings_path(), "w", encoding="utf-8") as f:
            json.dump(doc, f)
        os.chmod(self.settings_path(), 0o600)
        self.assertFalse(ai_core.module_enabled("primary", "liuyao"))
        self.assertFalse(ai_core.notice_acknowledged("primary"))
        # 重新确认当前版本即可恢复
        p = ai_core.save_settings("primary", {"notice_ack_version": NOTICE})
        self.assertTrue(ai_core.module_enabled("primary", "liuyao"))
        # 模块互不影响
        self.assertTrue(ai_core.module_enabled("primary", "qimen"))
        self.assertFalse(ai_core.module_enabled("primary", "plan"))

    def test_corrupt_settings_fail_closed(self):
        garbage = "{not valid json " + SECRET
        with open(self.settings_path(), "w", encoding="utf-8") as f:
            f.write(garbage)
        os.chmod(self.settings_path(), 0o644)
        p = ai_core.public_settings("primary")
        self.assertEqual(p.get("state_error"), "state_corrupt")
        self.assertFalse(p["configured"])
        self.assertFalse(p["has_key"])
        self.assertNotIn(SECRET, json.dumps(p, ensure_ascii=False))
        for call in (
            lambda: ai_core.save_settings("primary", {"api_key": "sk-other"}),
            lambda: ai_core.save_settings("primary", {"notice_ack_version": NOTICE}),
        ):
            with self.assertRaises(ai_core.AIError) as cm:
                call()
            self.assertEqual(cm.exception.code, "state_corrupt")
        # 损坏文件不被静默覆盖
        with open(self.settings_path(), encoding="utf-8") as f:
            self.assertEqual(f.read(), garbage)
        res = ai_core.test_connection("primary")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "state_corrupt")
        r = ai_core.resolve_credentials("primary", {})
        self.assertEqual((r["source"], r["configured"], r["reason"]), ("none", False, "state_corrupt"))
        self.assertIsNone(r["config"])
        self.assertFalse(ai_core.module_enabled("primary", "liuyao"))

    def test_symlink_and_permissive_files_rejected_or_tightened(self):
        # 他处文件 + 符号链接 → 不得读取
        target = os.path.join(self.tmp, "outside.json")
        with open(target, "w", encoding="utf-8") as f:
            json.dump({"identities": {"primary": {"api_key": "sk-evil"}}}, f)
        if os.path.lexists(self.settings_path()):
            os.unlink(self.settings_path())
        os.symlink(target, self.settings_path())
        p = ai_core.public_settings("primary")
        self.assertEqual(p.get("state_error"), "state_corrupt")
        self.assertFalse(p["has_key"])
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"model": "x"})
        self.assertEqual(cm.exception.code, "state_corrupt")

    def test_permissive_settings_tightened_on_read(self):
        doc = {"schema": ai_core.SETTINGS_SCHEMA, "identities": {"primary": {
            "base_url": "https://93.184.216.34/v1", "model": "m", "api_key": SECRET,
            "auth_mode": "bearer", "allow_local": False, "config_rev": 1,
            "modules": ai_core._default_modules(), "notice_ack_version": NOTICE,
        }}}
        with open(self.settings_path(), "w", encoding="utf-8") as f:
            json.dump(doc, f)
        os.chmod(self.settings_path(), 0o644)
        p = ai_core.public_settings("primary")
        self.assertTrue(p["has_key"])
        self.assertEqual(os.stat(self.settings_path()).st_mode & 0o777, 0o600)

    def test_atomic_write_failure_preserves_old_state_and_no_temp_left(self):
        self.configure("http://127.0.0.1:9999/v1")
        with open(self.settings_path(), encoding="utf-8") as f:
            before = f.read()
        names_before = sorted(os.listdir(self.tmp))
        with mock.patch.object(ai_core.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.save_settings("primary", {"model": "changed-model", "api_key": "sk-new"})
        self.assertEqual(cm.exception.code, "save_failed")
        with open(self.settings_path(), encoding="utf-8") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(sorted(os.listdir(self.tmp)), names_before)
        p = ai_core.public_settings("primary")
        self.assertEqual(p["model"], "test-model")
        self.assertTrue(p["has_key"])

    def test_key_never_in_logs(self):
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        lg = logging.getLogger("qc_board.ai_core")
        old_level = lg.level
        lg.addHandler(h)
        lg.setLevel(logging.DEBUG)
        try:
            self.configure("http://127.0.0.1:9999/v1")
            self.configure("http://127.0.0.1:9999/v1")
            # 触发权限收紧告警
            os.chmod(self.settings_path(), 0o644)
            ai_core.public_settings("primary")
            # 触发保存失败路径
            with mock.patch.object(ai_core.os, "replace", side_effect=OSError("x")):
                try:
                    ai_core.save_settings("primary", {"model": "m2"})
                except ai_core.AIError:
                    pass
            # 触发凭据解析/测试预检失败
            ai_core.resolve_credentials("primary", {})
            self.assertNotIn(SECRET, buf.getvalue())
        finally:
            lg.removeHandler(h)
            lg.setLevel(old_level)


# --------------------------------------------------------------------------- #
# 记录
# --------------------------------------------------------------------------- #
class RecordTests(AITestBase):
    def test_new_record_shape_question_and_list(self):
        artifact = {
            "question": "这个月业绩如何？",
            "display": {"title": "六爻 · 业绩", "tone": "good", "tone_label": "吉"},
            "canonical": {"secret": "canonical-should-not-be-in-list"},
            "raw": {"big": "x" * 100},
        }
        rec = ai_core.new_record("u_a", "liuyao", artifact, subject={"name": "店", "ad_id": "123"})
        self.assertEqual(set(rec.keys()), {"id", "uid", "kind", "created_at", "question", "subject", "artifact", "ai"})
        self.assertRegex(rec["id"], r"^[0-9a-f]{24}$")
        self.assertEqual(rec["uid"], "u_a")
        self.assertEqual(rec["kind"], "liuyao")
        self.assertEqual(rec["question"], "这个月业绩如何？")
        self.assertEqual(rec["subject"], {"name": "店", "ad_id": "123"})
        self.assertEqual(rec["artifact"], artifact)
        self.assertEqual(rec["ai"], {"status": "off", "narrative": None, "message": "",
                                     "attempts": 0, "updated_at": None})
        self.assertRegex(rec["created_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\+08:00$")
        # 文件落盘 0600，在 history/<uid>/<id>.json
        path = os.path.join(self.tmp, "history", "u_a", rec["id"] + ".json")
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(path)).st_mode & 0o777, 0o700)

        # get_record 返回同样内容（深拷贝语义，不受返回对象修改影响）
        got = ai_core.get_record("u_a", rec["id"])
        self.assertEqual(got, rec)
        got["artifact"]["question"] = "tampered"
        self.assertEqual(ai_core.get_record("u_a", rec["id"])["artifact"]["question"], "这个月业绩如何？")

        # list 摘要：不含 artifact/canonical/raw/uid，含 display 字段
        lst = ai_core.list_records("u_a")
        self.assertEqual(len(lst), 1)
        s = lst[0]
        self.assertEqual(set(s.keys()), {"id", "kind", "created_at", "question", "subject", "ai",
                                         "ai_status", "title", "tone", "tone_label"})
        self.assertEqual(s["id"], rec["id"])
        self.assertEqual(s["ai"], {"status": "off"})
        self.assertEqual(s["ai_status"], "off")
        self.assertEqual((s["title"], s["tone"], s["tone_label"]), ("六爻 · 业绩", "good", "吉"))
        self.assertEqual(s["question"], "这个月业绩如何？")
        self.assertEqual(s["subject"], {"name": "店", "ad_id": "123"})
        dumped = json.dumps(lst, ensure_ascii=False)
        self.assertNotIn("canonical-should-not-be-in-list", dumped)
        self.assertNotIn("u_a", dumped)
        self.assertNotIn("artifact", dumped)

    def test_new_record_validation_and_missing_display(self):
        rec = ai_core.new_record("u_a", "plan", {"question": "预算怎么分？"})
        self.assertEqual(rec["subject"], None)
        self.assertEqual(rec["question"], "预算怎么分？")
        s = ai_core.list_records("u_a")[0]
        self.assertEqual((s["title"], s["tone"], s["tone_label"]), ("", "", ""))
        # question 缺失/非字符串 → ""
        r2 = ai_core.new_record("u_a", "account", {"foo": "bar"})
        self.assertEqual(r2["question"], "")
        r3 = ai_core.new_record("u_a", "account", {"question": 123})
        self.assertEqual(r3["question"], "")
        # 超长 question 截断 1000
        r4 = ai_core.new_record("u_a", "liuyao", {"question": "问" * 1500})
        self.assertEqual(len(r4["question"]), 1000)
        # 各种非法输入
        bad_calls = [
            lambda: ai_core.new_record("../x", "liuyao", {}),
            lambda: ai_core.new_record("u_a", "unknown", {}),
            lambda: ai_core.new_record("u_a", "liuyao", "not-dict"),
            lambda: ai_core.new_record("u_a", "liuyao", {"x": float("nan")}),
            lambda: ai_core.new_record("u_a", "liuyao", {"x": {1, 2}}),
            lambda: ai_core.new_record("u_a", "liuyao", {}),
        ]
        bad_calls[2] = lambda: ai_core.new_record("u_a", "liuyao", "not-dict")
        bad_calls = [bad_calls[0], bad_calls[1], bad_calls[2], bad_calls[3], bad_calls[4]]
        for i, call in enumerate(bad_calls):
            with self.assertRaises(ai_core.AIError) as cm:
                call()
            expected = "bad_uid" if i == 0 else "bad_request"
            self.assertEqual(cm.exception.code, expected, "case %d" % i)
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.new_record("u_a", "liuyao", {"blob": "x" * (1024 * 1024 + 10)})
        self.assertEqual(cm.exception.code, "bad_request")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.new_record("u_a", "liuyao", {}, subject={"blob": "x" * 9000})
        self.assertEqual(cm.exception.code, "bad_request")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.new_record("u_a", "liuyao", {}, subject="not-dict")
        self.assertEqual(cm.exception.code, "bad_request")
        # 失败的新建不留下文件
        self.assertEqual(len(ai_core.list_records("u_a")), 4)
        self.assertEqual(len(os.listdir(os.path.join(self.tmp, "history", "u_a"))), 4)

    def test_cross_uid_isolation(self):
        ra = ai_core.new_record("u_a", "liuyao", {"question": "A"})
        rb = ai_core.new_record("u_b", "qimen", {"question": "B"})
        self.assertIsNone(ai_core.get_record("u_b", ra["id"]))
        self.assertIsNone(ai_core.get_record("u_a", rb["id"]))
        self.assertEqual([x["id"] for x in ai_core.list_records("u_b")], [rb["id"]])
        # 伪造归属：把 A 的记录复制进 B 的目录，claim uid=u_a
        bdir = os.path.join(self.tmp, "history", "u_b")
        shutil.copyfile(os.path.join(self.tmp, "history", "u_a", ra["id"] + ".json"),
                        os.path.join(bdir, ra["id"] + ".json"))
        self.assertIsNone(ai_core.get_record("u_b", ra["id"]))
        self.assertEqual([x["id"] for x in ai_core.list_records("u_b")], [rb["id"]])
        # 跨 uid 更新 / 删除必须被拒绝且不破坏原记录
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.update_ai("u_b", ra["id"], {"status": "ok"})
        self.assertIn(cm.exception.code, ("not_found",))
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_records("u_b", [ra["id"]])
        self.assertEqual(cm.exception.code, "not_found")
        # u_a 原记录仍在且未被修改
        self.assertEqual(ai_core.get_record("u_a", ra["id"])["ai"]["status"], "off")
        # 非法 uid / id
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.new_record("UPPER", "liuyao", {})
        self.assertEqual(cm.exception.code, "bad_uid")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.list_records("bad uid")
        self.assertEqual(cm.exception.code, "bad_uid")
        for bad_uid in ("../x", "primary/../u_a", "", "a" * 41):
            self.assertIsNone(ai_core.get_record(bad_uid, ra["id"]))
        for bad_id in ("", "../" + ra["id"], ra["id"].upper(), ra["id"][:-1] + "g", "a" * 24):
            self.assertIsNone(ai_core.get_record("u_a", bad_id))
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_records("u_a", ["../" + ra["id"]])
        self.assertEqual(cm.exception.code, "bad_id")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.update_ai("u_a", "bad-id", {"status": "ok"})
        self.assertEqual(cm.exception.code, "bad_id")

    def test_list_ordering_filter_and_garbage_skipped(self):
        times = ["2026-01-01T10:00:00.000+08:00", "2026-01-01T10:00:01.000+08:00",
                 "2026-01-01T10:00:02.000+08:00"]
        records = []
        for i, kind in enumerate(("liuyao", "qimen", "plan")):
            with mock.patch.object(ai_core, "_now_iso", return_value=times[i]):
                records.append(ai_core.new_record("u_a", kind, {"question": "q%d" % i}))
        lst = ai_core.list_records("u_a")
        self.assertEqual([r["id"] for r in lst], [records[2]["id"], records[1]["id"], records[0]["id"]])
        self.assertEqual([r["id"] for r in ai_core.list_records("u_a", "qimen")], [records[1]["id"]])
        self.assertEqual(ai_core.list_records("u_a", "account"), [])
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.list_records("u_a", "nope")
        self.assertEqual(cm.exception.code, "bad_request")

        # 目录里的垃圾：非 24hex、损坏 JSON、错误结构、他人 uid 的记录、24hex 的符号链接
        d = os.path.join(self.tmp, "history", "u_a")
        with open(os.path.join(d, "notes.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        with open(os.path.join(d, "0" * 24 + ".json"), "w", encoding="utf-8") as f:
            f.write("{broken")
        with open(os.path.join(d, "1" * 24 + ".json"), "w", encoding="utf-8") as f:
            json.dump({"id": "1" * 24, "uid": "u_a", "kind": "liuyao", "ai": {}}, f)
        with open(os.path.join(d, "2" * 24 + ".json"), "w", encoding="utf-8") as f:
            json.dump({"id": "2" * 24, "uid": "u_b", "kind": "liuyao", "ai": {}}, f)
        outside = os.path.join(self.tmp, "outside-record.json")
        with open(outside, "w", encoding="utf-8") as f:
            json.dump({"id": "3" * 24, "uid": "u_a", "kind": "liuyao"}, f)
        os.symlink(outside, os.path.join(d, "3" * 24 + ".json"))
        lst2 = ai_core.list_records("u_a")
        self.assertEqual([r["id"] for r in lst2], [r["id"] for r in lst])
        self.assertIsNone(ai_core.get_record("u_a", "3" * 24))
        self.assertIsNone(ai_core.get_record("u_a", "0" * 24))

    def test_get_record_corrupt_and_invalid(self):
        rec = ai_core.new_record("u_a", "liuyao", {"question": "Q"})
        path = os.path.join(self.tmp, "history", "u_a", rec["id"] + ".json")
        with open(path, "w", encoding="utf-8") as f:
            f.write("{corrupt")
        self.assertIsNone(ai_core.get_record("u_a", rec["id"]))
        self.assertEqual(ai_core.list_records("u_a"), [])
        # 损坏记录更新：state_corrupt 且不覆盖坏文件
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.update_ai("u_a", rec["id"], {"status": "ok"})
        self.assertEqual(cm.exception.code, "state_corrupt")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{corrupt")
        # 不存在的记录
        self.assertIsNone(ai_core.get_record("u_a", "f" * 24))
        self.assertIsNone(ai_core.get_record("u_none", rec["id"]))
        self.assertEqual(ai_core.list_records("u_none"), [])
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.update_ai("u_a", "f" * 24, {"status": "ok"})
        self.assertEqual(cm.exception.code, "not_found")

    def test_delete_records_all_or_none_and_validation(self):
        r1 = ai_core.new_record("u_a", "liuyao", {"question": "1"})
        r2 = ai_core.new_record("u_a", "liuyao", {"question": "2"})
        r3 = ai_core.new_record("u_a", "qimen", {"question": "3"})
        d = os.path.join(self.tmp, "history", "u_a")
        # 包含不存在/跨 uid 的记录 → 全部不删
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_records("u_a", [r1["id"], "f" * 24])
        self.assertEqual(cm.exception.code, "not_found")
        self.assertEqual(len(os.listdir(d)), 3)
        rb = ai_core.new_record("u_b", "liuyao", {"question": "B"})
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_records("u_a", [r1["id"], rb["id"]])
        self.assertEqual(cm.exception.code, "not_found")
        self.assertEqual(len(os.listdir(d)), 3)
        self.assertIsNotNone(ai_core.get_record("u_b", rb["id"]))
        # 参数校验
        for ids in ([], "x", [1], [r1["id"], r1["id"]], [r1["id"]] * 101, ["bad"]):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.delete_records("u_a", ids)
            self.assertIn(cm.exception.code, ("bad_request", "bad_id", "not_found"))
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_records("bad uid", [r1["id"]])
        self.assertEqual(cm.exception.code, "bad_uid")
        # 正常删除两条
        res = ai_core.delete_records("u_a", [r1["id"], r3["id"]])
        self.assertEqual(res, {"ok": True, "deleted": 2})
        self.assertIsNone(ai_core.get_record("u_a", r1["id"]))
        self.assertIsNone(ai_core.get_record("u_a", r3["id"]))
        self.assertEqual([x["id"] for x in ai_core.list_records("u_a")], [r2["id"]])
        # 再删已删 → not_found
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_records("u_a", [r1["id"]])
        self.assertEqual(cm.exception.code, "not_found")
        # 全部删除后目录可空
        self.assertEqual(ai_core.delete_records("u_a", [r2["id"]])["deleted"], 1)
        self.assertEqual(ai_core.list_records("u_a"), [])
        # 空 uid 删除 → not_found
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_records("u_none", ["a" * 24])
        self.assertEqual(cm.exception.code, "not_found")

    def test_delete_records_rename_failure_rolls_back_everything(self):
        r1 = ai_core.new_record("u_a", "liuyao", {"question": "1"})
        r2 = ai_core.new_record("u_a", "liuyao", {"question": "2"})
        r3 = ai_core.new_record("u_a", "qimen", {"question": "3"})
        d = os.path.join(self.tmp, "history", "u_a")
        real_rename = os.rename
        calls = []

        def flaky_rename(src, dst):
            calls.append((src, dst))
            if len(calls) == 2:
                raise OSError("simulated rename failure")
            return real_rename(src, dst)

        with mock.patch.object(ai_core.os, "rename", side_effect=flaky_rename):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.delete_records("u_a", [r1["id"], r3["id"]])
        self.assertEqual(cm.exception.code, "delete_failed")
        # 第一次 rename 已暂存，第二次失败后必须恢复；三条记录与目录都保持原样
        self.assertEqual(sorted(os.listdir(d)), sorted(r["id"] + ".json" for r in (r1, r2, r3)))
        self.assertEqual(len(ai_core.list_records("u_a")), 3)
        for r in (r1, r2, r3):
            self.assertIsNotNone(ai_core.get_record("u_a", r["id"]))

    def test_update_ai_lifecycle_raw_text_and_failure_safety(self):
        rec = ai_core.new_record("u_a", "liuyao", {"question": "Q", "display": {"title": "T"}})
        rid = rec["id"]
        narrative = {"summary": "总体平稳", "sections": [{"title": "事业", "text": "..."}]}
        updated = ai_core.update_ai("u_a", rid, {
            "status": "ok", "narrative": narrative, "message": "完成",
            "attempts": 1, "source": "own", "fallback_reason": None,
            "rejection_codes": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            "latency_ms": 321, "requested_at": "2026-01-01T00:00:00.000+08:00",
            "validator_version": "v1", "validated": True, "template_id": "liuyao_v1",
            "raw_text": "RAW_MODEL_TEXT_SHOULD_NOT_REACH_FRONTEND",
        })
        self.assertEqual(updated["ai"]["status"], "ok")
        self.assertEqual(updated["ai"]["narrative"], narrative)
        self.assertEqual(updated["ai"]["attempts"], 1)
        self.assertEqual(updated["ai"]["raw_text"], "RAW_MODEL_TEXT_SHOULD_NOT_REACH_FRONTEND")
        self.assertRegex(updated["ai"]["updated_at"], r"^\d{4}-\d{2}-\d{2}T.*\+08:00$")
        self.assertEqual(ai_core.get_record("u_a", rid)["ai"]["status"], "ok")
        self.assertEqual(ai_core.list_records("u_a")[0]["ai_status"], "ok")

        # public_record：无 uid、无 raw_text、不修改入参
        pub = ai_core.public_record(updated)
        self.assertNotIn("uid", pub)
        self.assertNotIn("raw_text", pub["ai"])
        self.assertEqual(pub["ai_status"], "ok")
        self.assertEqual(pub["artifact"]["display"]["title"], "T")
        self.assertEqual(updated["ai"]["raw_text"], "RAW_MODEL_TEXT_SHOULD_NOT_REACH_FRONTEND")
        self.assertEqual(updated["uid"], "u_a")
        self.assertNotIn("RAW_MODEL_TEXT_SHOULD_NOT_REACH_FRONTEND", json.dumps(pub, ensure_ascii=False))
        self.assertIsNone(ai_core.public_record(None))

        # attempt_count 别名 + rejected 状态
        u2 = ai_core.update_ai("u_a", rid, {"status": "rejected", "attempt_count": 2,
                                            "rejection_codes": ["not_json", "missing_field"],
                                            "message": "校验未通过", "narrative": None})
        self.assertEqual(u2["ai"]["attempts"], 2)
        self.assertEqual(u2["ai"]["status"], "rejected")
        self.assertEqual(u2["ai"]["raw_text"], "RAW_MODEL_TEXT_SHOULD_NOT_REACH_FRONTEND")
        # local_fallback
        u3 = ai_core.update_ai("u_a", rid, {"status": "local_fallback", "fallback_reason": "quota_exceeded"})
        self.assertEqual(u3["ai"]["fallback_reason"], "quota_exceeded")

        # 失败更新不破坏原文件：未知字段 / 非法状态 / 类型错误 / 超大 raw_text
        before = ai_core.get_record("u_a", rid)
        bad_patches = [
            {"bogus": 1},
            {"status": "hacked"},
            {"status": "ok", "attempts": -1},
            {"status": "ok", "attempts": True},
            {"status": "ok", "message": 123},
            {"status": "ok", "narrative": "string"},
            {"status": "ok", "fallback_reason": "x" * 65},
            {"status": "ok", "rejection_codes": "not-a-list"},
            {"status": "ok", "source": "other"},
            {"status": "ok", "latency_ms": -1},
            {"status": "ok", "raw_text": "x" * 16001},
            {"status": "ok", "narrative": {"bad": float("nan")}},
        ]
        for patch in bad_patches:
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.update_ai("u_a", rid, patch)
            self.assertEqual(cm.exception.code, "bad_request", "patch=%r" % (patch,))
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.update_ai("u_a", rid, "not-dict")
        self.assertEqual(cm.exception.code, "bad_request")
        after = ai_core.get_record("u_a", rid)
        self.assertEqual(after["ai"], before["ai"])

        # 写失败：原文件保持
        with mock.patch.object(ai_core.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.update_ai("u_a", rid, {"status": "failed", "message": "x"})
        self.assertEqual(cm.exception.code, "save_failed")
        self.assertEqual(ai_core.get_record("u_a", rid)["ai"], before["ai"])
        self.assertEqual(sorted(os.listdir(os.path.dirname(os.path.join(
            self.tmp, "history", "u_a", rid + ".json")))), [rid + ".json"])

    def test_delete_identity_state(self):
        self.configure("http://127.0.0.1:9999/v1")
        self.configure("http://127.0.0.1:9999/v1", uid="u_sub")
        self.configure("https://93.184.216.34/v1", uid="u_sub2")
        ai_core.save_shared_policy("primary", {"per_sub": {"u_sub": {"daily_calls": 3, "daily_tokens": 3000},
                                                           "u_sub2": {"daily_calls": 4, "daily_tokens": 4000}}})
        r_sub = ai_core.new_record("u_sub", "liuyao", {"question": "S"})
        r_sub2 = ai_core.new_record("u_sub2", "liuyao", {"question": "S2"})
        r_pri = ai_core.new_record("primary", "plan", {"question": "P"})
        ai_core.record_usage("u_sub", "primary", "liuyao", usage={"total_tokens": 100})
        ai_core.record_usage("u_sub2", "primary", "liuyao", usage={"total_tokens": 200})
        ai_core.record_usage("primary", "primary", "plan", usage={"total_tokens": 300})

        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_identity_state("primary")
        self.assertEqual(cm.exception.code, "forbidden")

        res = ai_core.delete_identity_state("u_sub")
        self.assertEqual(res, {"ok": True})
        self.assertIsNone(ai_core.get_record("u_sub", r_sub["id"]))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "history", "u_sub")))
        self.assertNotIn("u_sub", ai_core._load_settings()[0]["identities"])
        sp = ai_core.get_shared_policy()
        self.assertNotIn("u_sub", sp["per_sub"])
        self.assertIn("u_sub2", sp["per_sub"])
        # 其他 uid 的数据未受影响
        self.assertIsNotNone(ai_core.get_record("u_sub2", r_sub2["id"]))
        self.assertIsNotNone(ai_core.get_record("primary", r_pri["id"]))
        self.assertIn("u_sub2", ai_core._load_settings()[0]["identities"])
        ledger = ai_core.usage_ledger_for_primary()
        self.assertEqual([e["uid"] for e in ledger], ["u_sub2"])
        # 重复清理幂等
        self.assertEqual(ai_core.delete_identity_state("u_sub"), {"ok": True})
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.delete_identity_state("Bad UID")
        self.assertEqual(cm.exception.code, "bad_uid")

    def test_share_children_strips_sensitive_fields(self):
        conf = {"users": [
            {"uid": "primary", "name": "主号", "password": "p", "scope": "all"},
            {"uid": "u_a", "name": "店A", "password": "hash-a", "pw_ver": 3, "scope": "sub",
             "allow_primary_ai": True, "parent": "primary"},
            {"uid": "u_b", "name": "店B", "password": "hash-b"},
            {"uid": "u_a", "name": "重复"},
            {"uid": "../bad", "name": "bad"},
            {"name": "没有 uid"},
            "not-a-dict",
        ]}
        out = ai_core.share_children(conf)
        self.assertEqual(out, [
            {"uid": "u_a", "name": "店A", "allow_primary_ai": True},
            {"uid": "u_b", "name": "店B", "allow_primary_ai": False},
        ])
        dumped = json.dumps(out, ensure_ascii=False)
        for secret in ("hash-a", "hash-b", "password", "scope", "pw_ver", "parent"):
            self.assertNotIn(secret, dumped)
        self.assertEqual(ai_core.share_children(None), [])
        self.assertEqual(ai_core.share_children({}), [])
        self.assertEqual(ai_core.share_children({"users": "x"}), [])


# --------------------------------------------------------------------------- #
# 用量 / 额度
# --------------------------------------------------------------------------- #
class UsageQuotaTests(AITestBase):
    def test_record_usage_entry_shape_and_file_permissions(self):
        e = ai_core.record_usage("u_a", module="liuyao", status="ok",
                                 usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
                                 latency_ms=50, config_rev=2)
        self.assertEqual(e["uid"], "u_a")
        self.assertEqual(e["source"], "own")
        self.assertEqual(e["source_uid"], "u_a")
        self.assertEqual(e["module"], "liuyao")
        self.assertEqual(e["status"], "ok")
        self.assertEqual((e["prompt_tokens"], e["completion_tokens"], e["total_tokens"]), (100, 20, 120))
        self.assertFalse(e["estimated"])
        self.assertEqual(e["config_rev"], 2)
        path = os.path.join(self.tmp, "usage.jsonl")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.tmp).st_mode & 0o777, 0o700)
        with open(path, encoding="utf-8") as f:
            lines = [json.loads(x) for x in f if x.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["total_tokens"], 120)
        # 不存提示词/响应/key
        with open(path, encoding="utf-8") as f:
            raw = f.read()
        for forbidden in ("messages", "content", "secret", "api_key"):
            self.assertNotIn(forbidden, raw)
        # 缺 usage → 估算；有 total 但缺分量也估算
        e2 = ai_core.record_usage("u_a", module="liuyao", usage=None, prompt_est=300)
        self.assertTrue(e2["estimated"])
        self.assertEqual(e2["prompt_tokens"], 300)
        self.assertEqual(e2["completion_tokens"], 0)
        self.assertEqual(e2["total_tokens"], 300)
        e3 = ai_core.record_usage("u_a", module="liuyao", usage={"total_tokens": 7})
        self.assertTrue(e3["estimated"])
        self.assertEqual(e3["total_tokens"], 7)
        # 非法 uid / module / source / status
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.record_usage("Bad UID")
        self.assertEqual(cm.exception.code, "bad_uid")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.record_usage("u_a", module="nope")
        self.assertEqual(cm.exception.code, "bad_request")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.record_usage("u_a", source="weird")
        self.assertEqual(cm.exception.code, "bad_request")
        e4 = ai_core.record_usage("u_a", status="weird-status", usage={"total_tokens": 1})
        self.assertEqual(e4["status"], "failed")  # 非规范 status 降级

    def test_own_quota_unlimited_and_usage_still_recorded(self):
        # 自有 Key：即使历史保存过 daily_*（2 次 / 1000 token），也不再作为硬限额阻断调用
        self.configure("http://127.0.0.1:9999/v1", daily_call_limit=2, daily_token_limit=1000)
        self.configure("http://127.0.0.1:9999/v1", uid="u_b", daily_call_limit=5, daily_token_limit=5000)
        q = ai_core.check_quota("primary")
        self.assertTrue(q)
        self.assertTrue(bool(q))
        self.assertEqual(q["source"], "own")
        self.assertIs(q["unlimited"], True)
        self.assertIsNone(q["code"])
        self.assertIsNone(q["limits"])
        self.assertIsNone(q["remaining"])
        self.assertEqual(q["used"], {"calls": 0, "tokens": 0})
        # 超过旧调用次数上限（2）与旧 token 上限（1000）后仍放行
        ai_core.record_usage("primary", module="liuyao", usage={"total_tokens": 400})
        q = ai_core.check_quota("primary", "primary", "liuyao")
        self.assertTrue(q)
        self.assertEqual(q["used"], {"calls": 1, "tokens": 400})
        self.assertIsNone(q["limits"])
        self.assertIsNone(q["remaining"])
        # u_b 的用量互不影响
        self.assertEqual(ai_core.usage_summary("u_b")["calls"], 0)
        self.assertEqual(ai_core.check_quota("u_b")["used"]["calls"], 0)
        ai_core.record_usage("primary", module="liuyao", usage={"total_tokens": 300})
        q = ai_core.check_quota("primary")
        self.assertTrue(q)
        self.assertIsNone(q["code"])
        self.assertEqual(q["used"], {"calls": 2, "tokens": 700})
        self.assertIs(q["unlimited"], True)
        ai_core.record_usage("primary", module="liuyao", usage={"total_tokens": 400})
        q = ai_core.check_quota("primary")
        self.assertTrue(q)
        self.assertIsNone(q["code"])
        self.assertEqual(q["used"], {"calls": 3, "tokens": 1100})
        # 用量仍如实记账（calls/tokens 不丢）
        u = ai_core.usage_summary("primary")
        self.assertEqual((u["calls"], u["tokens"]), (3, 1100))
        self.assertIs(u["unlimited"], True)
        self.assertIsNone(u["limits"])
        self.assertIsNone(u["remaining_calls"])
        self.assertIsNone(u["remaining_tokens"])
        self.assertEqual(ai_core.usage_summary("u_b")["calls"], 0)
        self.assertEqual(ai_core.public_settings("primary")["usage"]["unlimited"], True)
        ai_core.record_usage("u_b", module="liuyao", usage={"total_tokens": 100})
        self.assertTrue(ai_core.check_quota("u_b"))
        self.assertEqual(ai_core.usage_summary("u_b")["tokens"], 100)

    def test_own_historical_over_limit_records_still_callable(self):
        # 生产现场：默认 20 次 / 60000 tokens 的旧当日记录已超限；升级后 own 仍可调用
        self.configure("http://127.0.0.1:9999/v1", daily_call_limit=20, daily_token_limit=60000)
        for _ in range(21):
            ai_core.record_usage("primary", module="plan", usage={"total_tokens": 3000})
        u = ai_core.usage_summary("primary")
        self.assertEqual((u["calls"], u["tokens"]), (21, 63000))
        self.assertIs(u["unlimited"], True)
        self.assertIsNone(u["limits"])
        self.assertIsNone(u["remaining_calls"])
        self.assertIsNone(u["remaining_tokens"])
        q = ai_core.check_quota("primary", "primary", "plan")
        self.assertTrue(q)
        self.assertIsNone(q["code"])
        self.assertIs(q["unlimited"], True)
        self.assertEqual(q["used"], {"calls": 21, "tokens": 63000})
        self.assertIsNone(q["limits"])
        self.assertIsNone(q["remaining"])
        # 公共设置里仍保留历史限额字段（兼容），但额度语义为不限
        p = ai_core.public_settings("primary")
        self.assertEqual((p["daily_call_limit"], p["daily_token_limit"]), (20, 60000))
        self.assertEqual((p["usage"]["calls"], p["usage"]["tokens"]), (21, 63000))
        self.assertIs(p["usage"]["unlimited"], True)
        self.assertIsNone(p["usage"]["limits"])
        self.assertIsNone(p["usage"]["remaining_calls"])
        self.assertIsNone(p["usage"]["remaining_tokens"])

    def test_shared_quota_still_limits_even_if_sub_has_own_daily_fields(self):
        # 原 own 限额语义改为共享场景验证：子账号即使保存过自己的 daily_* 字段，
        # 只要凭据来源是主账号共享池（shared），仍按 per_sub/pool 限流。
        self.configure("https://93.184.216.34/v1", uid="primary")
        self.configure("https://93.184.216.34/v1", uid="u_sub",
                       daily_call_limit=1, daily_token_limit=1000)
        ai_core.save_shared_policy("primary", {
            "pool": {"daily_calls": 100, "daily_tokens": 200000},
            "per_sub": {"u_sub": {"daily_calls": 2, "daily_tokens": 1000}},
        })
        q = ai_core.check_quota("u_sub", "primary", "plan")
        self.assertTrue(q)
        self.assertEqual(q["source"], "shared")
        self.assertIs(q["unlimited"], False)
        self.assertEqual(q["limits"], {"calls": 2, "tokens": 1000})
        self.assertEqual(q["remaining"], {"calls": 2, "tokens": 1000})
        # 子账号自己的 own 用量不占 shared 额度
        ai_core.record_usage("u_sub", module="plan", usage={"total_tokens": 5000})
        q = ai_core.check_quota("u_sub", "primary", "plan")
        self.assertEqual(q["used"], {"calls": 0, "tokens": 0})
        # shared 次数超 per_sub → quota_exceeded
        ai_core.record_usage("u_sub", "primary", "plan", usage={"total_tokens": 400})
        ai_core.record_usage("u_sub", "primary", "plan", usage={"total_tokens": 400})
        q = ai_core.check_quota("u_sub", "primary", "plan")
        self.assertFalse(q)
        self.assertEqual(q["code"], "quota_exceeded")
        self.assertEqual(q["remaining"], {"calls": 0, "tokens": 200})
        # shared token 超 per_sub → token_limit_exceeded（另一次子账号，次数未满）
        ai_core.save_shared_policy("primary", {
            "per_sub": {"u_tok": {"daily_calls": 10, "daily_tokens": 500}},
        })
        self.configure("https://93.184.216.34/v1", uid="u_tok")
        ai_core.record_usage("u_tok", "primary", "plan", usage={"total_tokens": 499})
        q = ai_core.check_quota("u_tok", "primary")
        self.assertTrue(q)
        self.assertEqual(q["remaining"], {"calls": 9, "tokens": 1})
        ai_core.record_usage("u_tok", "primary", "plan", usage={"total_tokens": 1})
        q = ai_core.check_quota("u_tok", "primary")
        self.assertFalse(q)
        self.assertEqual(q["code"], "token_limit_exceeded")
        self.assertEqual(q["remaining"]["tokens"], 0)
        self.assertEqual(q["remaining"]["calls"], 8)  # 2 次 shared 调用已用，10-2=8
        # 主账号自身（primary）的 own 调用不受 shared 限制
        q = ai_core.check_quota("primary")
        self.assertTrue(q)
        self.assertEqual(q["source"], "own")
        self.assertIs(q["unlimited"], True)

    def test_shared_quota_pool_and_per_sub(self):
        self.configure("https://93.184.216.34/v1", uid="primary")
        self.configure("https://93.184.216.34/v1", uid="u_sub", daily_call_limit=7)
        # 默认 per_sub 10 次/20000 tokens, pool 100/200000
        q = ai_core.check_quota("u_sub", "primary", "liuyao")
        self.assertTrue(q)
        self.assertEqual(q["source"], "shared")
        self.assertEqual(q["limits"], {"calls": 10, "tokens": 20000})
        self.assertEqual(q["pool"]["limits"], {"calls": 100, "tokens": 200000})
        # 子账号 own 用量不占 shared 额度
        ai_core.record_usage("u_sub", module="liuyao", usage={"total_tokens": 500})
        q = ai_core.check_quota("u_sub", "primary", "liuyao")
        self.assertEqual(q["used"], {"calls": 0, "tokens": 0})
        # u_sub 即使配了自己的额度，只要解析来源是 shared 就按 shared 计
        ai_core.record_usage("u_sub", "primary", "liuyao", usage={"total_tokens": 600})
        q = ai_core.check_quota("u_sub", "primary", "liuyao")
        self.assertEqual(q["source"], "shared")
        self.assertEqual(q["used"], {"calls": 1, "tokens": 600})
        self.assertEqual(q["pool"]["used"], {"calls": 1, "tokens": 600})
        self.assertEqual(q["remaining"], {"calls": 9, "tokens": 19400})
        # 自己调用自己（source_uid=uid）算 own
        q_own = ai_core.check_quota("u_sub", "u_sub", "liuyao")
        self.assertEqual(q_own["source"], "own")
        self.assertEqual(q_own["used"], {"calls": 1, "tokens": 500})

        # 主账号设置 per_sub + pool
        sp = ai_core.save_shared_policy("primary", {"pool": {"daily_calls": 2, "daily_tokens": 5000},
                                                    "per_sub": {"u_sub": {"daily_calls": 5, "daily_tokens": 3000}}})
        self.assertEqual(sp["pool"], {"daily_calls": 2, "daily_tokens": 5000})
        self.assertEqual(sp["per_sub"]["u_sub"], {"daily_calls": 5, "daily_tokens": 3000})
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_shared_policy("u_sub", {"pool": {"daily_calls": 10}})
        self.assertEqual(cm.exception.code, "forbidden")
        for bad in ({"pool": {"daily_calls": -1}}, {"pool": {"x": 1}}, {"per_sub": {"primary": {"daily_calls": 1}}},
                    {"per_sub": {"../x": {"daily_calls": 1}}}, {"unknown": 1}, {"pool": "x"}):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.save_shared_policy("primary", bad)
            self.assertEqual(cm.exception.code, "bad_request", "body=%r" % (bad,))
        # 默认 per_sub 10 但 pool 只有 2 → 第二次后池满，另一个子账号也受限
        self.configure("https://93.184.216.34/v1", uid="u_other")
        self.assertTrue(ai_core.check_quota("u_sub", "primary"))
        ai_core.record_usage("u_sub", "primary", "liuyao", usage={"total_tokens": 100})
        q = ai_core.check_quota("u_sub", "primary")
        self.assertFalse(q)
        self.assertEqual(q["code"], "quota_exceeded")
        self.assertEqual(q["pool"]["used"], {"calls": 2, "tokens": 700})
        # per_sub 上限 100
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_shared_policy("primary", {"per_sub": {"u_sub": {"daily_calls": 101}}})
        self.assertEqual(cm.exception.code, "bad_request")

    def test_shared_token_limit_per_sub(self):
        self.configure("https://93.184.216.34/v1")
        self.configure("https://93.184.216.34/v1", uid="u_sub")
        ai_core.save_shared_policy("primary", {"per_sub": {"u_sub": {"daily_calls": 5, "daily_tokens": 700}}})
        ai_core.record_usage("u_sub", "primary", "plan", usage={"total_tokens": 699})
        self.assertTrue(ai_core.check_quota("u_sub", "primary"))
        ai_core.record_usage("u_sub", "primary", "plan", usage={"total_tokens": 1})
        q = ai_core.check_quota("u_sub", "primary")
        self.assertFalse(q)
        self.assertEqual(q["code"], "token_limit_exceeded")
        self.assertEqual(q["remaining"]["tokens"], 0)

    def test_day_rollover(self):
        # own 无硬限额；跨日后当日用量重新从 0 计
        self.configure("http://127.0.0.1:9999/v1", daily_call_limit=1, daily_token_limit=1000)
        with mock.patch.object(ai_core, "_today_str", return_value="2026-01-01"):
            ai_core.record_usage("primary", module="liuyao", usage={"total_tokens": 500})
            q = ai_core.check_quota("primary")
            self.assertTrue(q)
            self.assertEqual(q["used"], {"calls": 1, "tokens": 500})
            self.assertEqual(ai_core.usage_summary("primary")["date"], "2026-01-01")
            self.assertEqual(ai_core.usage_summary("primary")["calls"], 1)
        with mock.patch.object(ai_core, "_today_str", return_value="2026-01-02"):
            q = ai_core.check_quota("primary")
            self.assertTrue(q)
            self.assertEqual(q["used"], {"calls": 0, "tokens": 0})
            self.assertEqual(ai_core.usage_summary("primary")["date"], "2026-01-02")
            self.assertEqual(ai_core.usage_summary("primary")["calls"], 0)

    def test_usage_ledger_only_shared_metadata(self):
        self.configure("https://93.184.216.34/v1")
        self.configure("https://93.184.216.34/v1", uid="u_sub")
        ai_core.record_usage("u_sub", "primary", "liuyao", status="ok", usage={"total_tokens": 111})
        ai_core.record_usage("u_other", "primary", "qimen", status="failed", usage={"total_tokens": 222},
                             error_code="http_429")
        ai_core.record_usage("u_sub", module="liuyao", usage={"total_tokens": 333})  # own，不进共享账本
        ai_core.record_usage("primary", "primary", "plan", usage={"total_tokens": 444})  # own
        ai_core.record_usage("u_sub", "primary", "liuyao", kind="test", usage={"total_tokens": 555})  # test 不计
        ledger = ai_core.usage_ledger_for_primary({"users": [
            {"uid": "u_sub", "name": "店A", "password": "hash"},
            {"uid": "u_other", "name": "店B"},
        ]})
        self.assertEqual(len(ledger), 2)
        self.assertEqual([e["uid"] for e in ledger], ["u_other", "u_sub"])
        self.assertEqual([e["name"] for e in ledger], ["店B", "店A"])
        for e in ledger:
            self.assertEqual(set(e.keys()), {"uid", "name", "time", "date", "module", "tokens",
                                             "status", "error_code"})
        self.assertEqual(ledger[0]["error_code"], "http_429")
        self.assertEqual(ledger[0]["status"], "failed")
        self.assertEqual(ledger[1]["tokens"], 111)
        dumped = json.dumps(ledger, ensure_ascii=False)
        self.assertNotIn("hash", dumped)
        self.assertNotIn("555", dumped)
        # limit / date
        self.assertEqual(len(ai_core.usage_ledger_for_primary(None, limit=1)), 1)
        self.assertEqual(ai_core.usage_ledger_for_primary(None, date="1999-01-01"), [])

    def test_usage_summary_own_and_shared(self):
        self.configure("http://127.0.0.1:9999/v1", daily_call_limit=9, daily_token_limit=9000)
        today = ai_core._today_str()
        ai_core.record_usage("primary", module="plan",
                             usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
        ai_core.record_usage("primary", module="liuyao", usage={"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30})
        ai_core.record_usage("primary", "primary", "plan", kind="test", usage={"total_tokens": 999})
        ai_core.record_usage("primary", "primary", "plan", source="shared", usage={"total_tokens": 7})
        u = ai_core.usage_summary("primary")
        self.assertEqual(u["date"], today)
        self.assertEqual(u["calls"], 2)
        self.assertEqual(u["tokens"], 45)
        self.assertEqual(u["prompt_tokens"], 30)
        self.assertEqual(u["completion_tokens"], 15)
        # own 不限每日额度：limits/remaining 为 None，unlimited=True
        self.assertIs(u["unlimited"], True)
        self.assertIsNone(u["limits"])
        self.assertIsNone(u["remaining_calls"])
        self.assertIsNone(u["remaining_tokens"])
        self.assertEqual(u["shared"], {"calls": 1, "tokens": 7})
        self.assertEqual(u["total_calls"], 3)
        self.assertEqual(u["total_tokens"], 52)
        # public_settings.usage 与 usage_summary 同步
        pu = ai_core.public_settings("primary")["usage"]
        self.assertEqual(pu["calls"], 2)
        self.assertIs(pu["unlimited"], True)
        self.assertIsNone(pu["limits"])
        self.assertIsNone(pu["remaining_calls"])
        self.assertIsNone(pu["remaining_tokens"])


# --------------------------------------------------------------------------- #
# 凭据解析 / 模块
# --------------------------------------------------------------------------- #
class ResolveTests(AITestBase):
    def test_primary_paths(self):
        r = ai_core.resolve_credentials("primary", {})
        self.assertEqual((r["source"], r["configured"], r["reason"]), ("none", False, "not_configured"))
        self.assertIsNone(r["config"])
        self.assertNotIn("api_key", json.dumps({k: v for k, v in r.items() if k != "config"}))
        # 不完整：只有地址和模型，无 key
        ai_core.save_settings("primary", {"base_url": "https://93.184.216.34/v1", "model": "m"})
        r = ai_core.resolve_credentials("primary", {})
        self.assertEqual((r["source"], r["configured"], r["reason"]), ("own", False, "own_config_incomplete"))
        self.assertIsNone(r["config"])
        # 无 key 但 auth_mode=none → 完整
        p = ai_core.save_settings("primary", {"auth_mode": "none"})
        self.assertTrue(p["configured"])
        r = ai_core.resolve_credentials("primary", {})
        self.assertEqual((r["source"], r["configured"], r["reason"]), ("own", True, None))
        self.assertEqual(r["config"]["auth_mode"], "none")
        self.assertEqual(r["config"]["api_key"], "")
        # bearer 且 key 存在 → 完整，config 含 key（仅内存）
        self.configure("https://93.184.216.34/v1")
        r = ai_core.resolve_credentials("primary", None)
        self.assertEqual((r["source"], r["configured"], r["reason"], r["source_uid"]), ("own", True, None, "primary"))
        self.assertEqual(r["config"]["api_key"], SECRET)
        self.assertEqual(r["provider"], "custom")
        self.assertEqual(r["host"], "93.184.216.34")
        self.assertEqual(r["model"], "test-model")
        # 公开视图/错误文案绝不含 key
        pub = ai_core.public_settings("primary")
        self.assertNotIn(SECRET, json.dumps(pub, ensure_ascii=False))

    def test_subaccount_no_silent_fallback(self):
        self.configure("https://93.184.216.34/v1", uid="primary")
        conf = {"users": [
            {"uid": "u_none", "name": "未配", "allow_primary_ai": False},
            {"uid": "u_allow", "name": "允许", "allow_primary_ai": True},
            {"uid": "u_own", "name": "自配", "allow_primary_ai": True},
            {"uid": "u_half", "name": "半配", "allow_primary_ai": True},
            {"uid": "u_none_noflag", "name": "缺字段"},
        ]}
        # 无 own、未允许 → none/not_configured
        r = ai_core.resolve_credentials("u_none", conf)
        self.assertEqual((r["source"], r["configured"], r["reason"]), ("none", False, "not_configured"))
        r = ai_core.resolve_credentials("u_none_noflag", conf)
        self.assertEqual(r["source"], "none")
        r = ai_core.resolve_credentials("u_unknown", conf)
        self.assertEqual((r["source"], r["reason"]), ("none", "not_configured"))
        # 无 own、允许、主账号完整 → shared
        r = ai_core.resolve_credentials("u_allow", conf)
        self.assertEqual((r["source"], r["configured"], r["source_uid"], r["reason"]),
                         ("shared", True, "primary", None))
        self.assertEqual(r["config"]["api_key"], SECRET)
        self.assertEqual(r["model"], "test-model")
        self.assertEqual(r["host"], "93.184.216.34")
        # 子账号 own 完整 → own，即使允许共享也不用主账号
        ai_core.save_settings("u_own", {"base_url": "https://93.184.216.34/v1", "model": "own-model",
                                        "api_key": "sk-own-sub", "auth_mode": "bearer", "allow_local": False})
        r = ai_core.resolve_credentials("u_own", conf)
        self.assertEqual((r["source"], r["configured"], r["source_uid"]), ("own", True, "u_own"))
        self.assertEqual(r["config"]["api_key"], "sk-own-sub")
        self.assertEqual(r["model"], "own-model")
        # 子账号 own 不完整 → own/incomplete，绝不共享回退
        ai_core.save_settings("u_half", {"base_url": "https://93.184.216.34/v1", "model": "half"})
        r = ai_core.resolve_credentials("u_half", conf)
        self.assertEqual((r["source"], r["configured"], r["reason"]), ("own", False, "own_config_incomplete"))
        self.assertIsNone(r["config"])
        # 主账号未配置/不完整 → 允许共享的子账号得到 primary_ai_not_configured
        ai_core.save_settings("primary", {"clear_key": True})
        self.assertFalse(ai_core.public_settings("primary")["configured"])
        r = ai_core.resolve_credentials("u_allow", conf)
        self.assertEqual((r["source"], r["configured"], r["reason"]),
                         ("none", False, "primary_ai_not_configured"))
        self.assertIsNone(r["config"])
        # 主账号记录被清空（不存在）同样
        os.unlink(self.settings_path())
        r = ai_core.resolve_credentials("u_allow", conf)
        self.assertEqual((r["source"], r["configured"], r["reason"]),
                         ("none", False, "primary_ai_not_configured"))
        # conf 非 dict / users 非 list 不崩
        r = ai_core.resolve_credentials("u_allow", None)
        self.assertEqual(r["source"], "none")
        r = ai_core.resolve_credentials("u_allow", {"users": "bad"})
        self.assertEqual(r["source"], "none")
        # 非法 uid
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.resolve_credentials("Bad UID", conf)
        self.assertEqual(cm.exception.code, "bad_uid")

    def test_resolve_uses_fresh_config(self):
        self.configure("http://127.0.0.1:9999/v1")
        ai_core.save_shared_policy("primary", {"per_sub": {"u_sub": {"daily_calls": 1}}})
        # 配置变化后 resolve 立即反映
        ai_core.save_settings("primary", {"model": "new-model"})
        r = ai_core.resolve_credentials("u_sub", {"users": [{"uid": "u_sub", "allow_primary_ai": True}]})
        self.assertEqual(r["config"]["model"], "new-model")
        self.assertEqual(r["config"]["config_rev"], 2)
        self.assertEqual(ai_core.get_shared_policy()["per_sub"]["u_sub"]["daily_calls"], 1)

    def test_module_only_save_by_sub_does_not_block_shared(self):
        self.configure("https://93.184.216.34/v1", uid="primary")
        conf = {"users": [{"uid": "u_allow", "name": "允许", "allow_primary_ai": True}]}
        # 子账号在共享模式下只保存模块开关（表单连接字段为空）→ 仍可用主账号共享
        ai_core.save_settings("u_allow", {
            "base_url": "", "model": "", "auth_mode": "bearer", "allow_local": False,
            "modules": {"liuyao": {"enabled": True}},
            "notice_ack_version": ai_core.NOTICE_VERSION,
        })
        self.assertTrue(ai_core.module_enabled("u_allow", "liuyao"))
        r = ai_core.resolve_credentials("u_allow", conf)
        self.assertEqual((r["source"], r["configured"], r["source_uid"]), ("shared", True, "primary"))
        pub = ai_core.public_settings("u_allow", conf)
        self.assertEqual(pub["source"], "shared")
        self.assertEqual(pub["allow_primary_ai"], True)
        self.assertFalse(pub["has_key"])
        # 一旦填了任意一个连接字段（哪怕不完整）→ 锁定为 own，绝不回退共享
        ai_core.save_settings("u_allow", {"base_url": "https://93.184.216.34/v1"})
        r = ai_core.resolve_credentials("u_allow", conf)
        self.assertEqual((r["source"], r["configured"], r["reason"]),
                         ("own", False, "own_config_incomplete"))

    def test_public_settings_with_conf_source(self):
        # 不传 conf：只返回自身配置视图（无 source）
        self.assertNotIn("source", ai_core.public_settings("u_allow"))
        conf = {"users": [
            {"uid": "u_allow", "name": "允许", "allow_primary_ai": True},
            {"uid": "u_none", "name": "未配", "allow_primary_ai": False},
            {"uid": "u_allow_off", "name": "不允许", "allow_primary_ai": False},
        ]}
        self.configure("https://93.184.216.34/v1", uid="primary")
        p = ai_core.public_settings("u_allow", conf)
        self.assertEqual(p["source"], "shared")
        self.assertTrue(p["allow_primary_ai"])
        self.assertFalse(p["has_key"])
        self.assertFalse(p["configured"])
        self.assertNotIn(SECRET, json.dumps(p, ensure_ascii=False))
        p = ai_core.public_settings("u_none", conf)
        self.assertEqual(p["source"], "none")
        self.assertFalse(p["allow_primary_ai"])
        p = ai_core.public_settings("u_allow_off", conf)
        self.assertEqual(p["source"], "none")
        p = ai_core.public_settings("primary", conf)
        self.assertEqual(p["source"], "own")
        self.assertFalse(p["allow_primary_ai"])
        # 子账号保存自己的配置后 → own，即使 allow 为 true
        ai_core.save_settings("u_allow", {"base_url": "https://93.184.216.34/v1", "model": "own-model",
                                          "api_key": "sk-own-sub-12345"})
        p = ai_core.public_settings("u_allow", conf)
        self.assertEqual(p["source"], "own")
        self.assertTrue(p["has_key"])
        self.assertNotIn("sk-own-sub-12345", json.dumps(p, ensure_ascii=False))
        # 主账号清空 key 后：u_allow 仍是 own（不会因主账号配置变化被降级为 shared）
        ai_core.save_settings("primary", {"clear_key": True})
        p = ai_core.public_settings("u_allow", conf)
        self.assertEqual(p["source"], "own")
        self.assertTrue(p["configured"])
        # 子账号自己清空 key → own/incomplete，也绝不变成 shared
        ai_core.save_settings("u_allow", {"clear_key": True})
        p = ai_core.public_settings("u_allow", conf)
        self.assertEqual(p["source"], "own")
        self.assertFalse(p["configured"])
        # conf 非 dict 不崩
        p = ai_core.public_settings("u_none", "bad")
        self.assertEqual(p["source"], "none")
        self.assertFalse(p["allow_primary_ai"])


# --------------------------------------------------------------------------- #
# 出站调用（fake provider）
# --------------------------------------------------------------------------- #
class NetworkTests(AITestBase):
    def setUp(self):
        super(NetworkTests, self).setUp()
        self.provider = FakeProvider()

    def tearDown(self):
        self.provider.stop()
        super(NetworkTests, self).tearDown()

    def test_call_model_request_contract_and_success(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5, max_output_tokens=1600)
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        res = ai_core.call_model(cfg, [{"role": "system", "content": "你是助手"},
                                       {"role": "user", "content": "你好"}])
        self.assertEqual(res["text"], "OK")
        self.assertEqual(res["usage"], {"prompt_tokens": 11, "completion_tokens": 2,
                                        "total_tokens": 13, "estimated": False})
        self.assertEqual(res["attempts"], 1)
        self.assertIsInstance(res["latency_ms"], int)
        self.assertEqual(len(self.provider.requests), 1)
        req = self.provider.requests[0]
        self.assertEqual(req["path"], "/v1/chat/completions")
        self.assertEqual(req["headers"].get("authorization"), "Bearer " + SECRET)
        self.assertEqual(req["headers"].get("content-type"), "application/json")
        self.assertNotIn("cookie", req["headers"])
        body = req["json"]
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["max_tokens"], 1600)
        self.assertEqual(body["temperature"], 0.2)
        self.assertIs(body["stream"], False)
        self.assertEqual(body["messages"], [{"role": "system", "content": "你是助手"},
                                            {"role": "user", "content": "你好"}])
        # override max_tokens/timeout
        res2 = ai_core.call_model(cfg, [{"role": "user", "content": "hi"}], max_tokens=64, timeout=6)
        self.assertEqual(self.provider.requests[-1]["json"]["max_tokens"], 64)
        self.assertEqual(res2["usage"]["total_tokens"], 13)
        # 无 usage 字段 → 估算（estimated=True，total=p+c，各字段非负）
        self.set_mode("no_usage")
        res3 = ai_core.call_model(cfg, [{"role": "user", "content": "估算一下"}])
        self.assertEqual(res3["text"], "OK")
        u = res3["usage"]
        self.assertTrue(u["estimated"])
        self.assertGreater(u["prompt_tokens"], 0)
        self.assertEqual(u["total_tokens"], u["prompt_tokens"] + u["completion_tokens"])
        self.assertGreaterEqual(u["completion_tokens"], 1)
        # 调用不写解读用量（由 invoke_model/上层记录）
        self.assertEqual(ai_core.usage_summary("primary")["calls"], 0)

    def test_payload_max_tokens_floor_default_and_override(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5, max_output_tokens=2048)
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        msgs = [{"role": "user", "content": "hi"}]
        ai_core.call_model(cfg, msgs)
        self.assertEqual(self.provider.requests[-1]["json"]["max_tokens"], 2048)
        self.assertGreaterEqual(self.provider.requests[-1]["json"]["max_tokens"], 1600)
        # 绕过 resolve 直接给 call_model 传旧值 500：仍归一为默认 2048，而非发 500
        legacy_cfg = dict(cfg, max_output_tokens=500)
        ai_core.call_model(legacy_cfg, msgs)
        self.assertEqual(self.provider.requests[-1]["json"]["max_tokens"], 2048)
        # 未显式指定 max_output_tokens 的新配置 → 默认 2048
        self.configure(self.provider.base_url("/v1"), uid="u_default", timeout_sec=5)
        cfg_u = ai_core.resolve_credentials("u_default", {})["config"]
        ai_core.call_model(cfg_u, msgs)
        self.assertEqual(self.provider.requests[-1]["json"]["max_tokens"], 2048)
        # 显式 override 调用方仍可指定更低值（test_connection 固定 16）
        ai_core.call_model(cfg, msgs, max_tokens=64)
        self.assertEqual(self.provider.requests[-1]["json"]["max_tokens"], 64)
        res = ai_core.test_connection("u_default")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.provider.requests[-1]["json"]["max_tokens"], 16)
        # override 上限为 MAX_OUTPUT_TOKENS=16384；超界拒绝
        ai_core.call_model(cfg, msgs, max_tokens=16384)
        self.assertEqual(self.provider.requests[-1]["json"]["max_tokens"], 16384)
        before = len(self.provider.requests)
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model(cfg, msgs, max_tokens=16385)
        self.assertEqual(cm.exception.code, "bad_request")
        self.assertEqual(len(self.provider.requests), before)

    def test_no_auth_mode_omits_authorization(self):
        self.configure(self.provider.base_url("/v1"), key=None, auth_mode="none")
        p = ai_core.public_settings("primary")
        self.assertFalse(p["has_key"])
        self.assertTrue(p["configured"])
        res = ai_core.test_connection("primary")
        self.assertTrue(res["ok"], res)
        req = self.provider.requests[-1]
        self.assertNotIn("authorization", req["headers"])
        self.assertEqual(req["json"]["max_tokens"], 16)
        self.assertEqual(req["json"]["temperature"], 0.0)

    def test_test_connection_success_and_staleness(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        self.assertEqual(ai_core.public_settings("primary")["test"]["status"], "untested")
        res = ai_core.test_connection("primary")
        self.assertTrue(res["ok"])
        self.assertIsNone(res["code"])
        self.assertEqual(res["message"], "连接成功")
        self.assertIsInstance(res["latency_ms"], int)
        self.assertEqual(res["config_rev"], 1)
        self.assertRegex(res["at"], r"\+08:00$")
        self.assertEqual(ai_core.public_settings("primary")["usage"]["calls"], 0)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "usage.jsonl")))
        p = ai_core.public_settings("primary")
        self.assertEqual(p["test"]["status"], "passed")
        self.assertTrue(p["test"]["valid"])
        self.assertTrue(p["test"]["ok"])
        self.assertEqual(p["test"]["rev"], 1)
        self.assertEqual(p["test"]["latency_ms"], res["latency_ms"])
        self.assertNotIn(SECRET, json.dumps(p, ensure_ascii=False))
        req = self.provider.requests[-1]
        self.assertEqual(req["headers"].get("authorization"), "Bearer " + SECRET)
        self.assertEqual(req["json"]["max_tokens"], 16)
        self.assertEqual(req["json"]["stream"], False)
        self.assertEqual(req["json"]["temperature"], 0.0)
        self.assertEqual(req["json"]["messages"][0]["role"], "user")
        # 修改非连接字段：测试仍有效
        ai_core.save_settings("primary", {"daily_call_limit": 7})
        p = ai_core.public_settings("primary")
        self.assertEqual(p["test"]["status"], "passed")
        self.assertTrue(p["test"]["valid"])
        # 修改连接字段：stale，valid=false，ok=false
        ai_core.save_settings("primary", {"model": "m2"})
        p = ai_core.public_settings("primary")
        self.assertEqual(p["test"]["status"], "stale")
        self.assertFalse(p["test"]["valid"])
        self.assertFalse(p["test"]["ok"])
        self.assertEqual(p["test"]["at"], res["at"])
        # 重新测试 → 新 rev 通过
        res2 = ai_core.test_connection("primary")
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["config_rev"], 2)
        p = ai_core.public_settings("primary")
        self.assertEqual(p["test"]["status"], "passed")
        self.assertEqual(p["test"]["rev"], 2)

    def test_http_error_mapping_and_no_upstream_body_leak(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        expected = {"400": "http_400", "401": "http_401", "403": "http_403",
                    "404": "http_404", "429": "http_429", "500": "http_5xx", "503": "http_5xx"}
        for mode, code in expected.items():
            self.set_mode(mode)
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
            exc = cm.exception
            self.assertEqual(exc.code, code, "mode=%s" % mode)
            self.assertTrue(exc.attempted)
            self.assertNotIn(UPSTREAM_SECRET, exc.message)
            self.assertNotIn(UPSTREAM_SECRET, str(exc))
            self.assertNotIn(SECRET, exc.message)
            self.assertIsNotNone(exc.usage)
            self.assertGreaterEqual(exc.usage["total_tokens"], 0)
            self.assertEqual(exc.usage["completion_tokens"], 0)
            self.assertIsInstance(exc.latency_ms, int)
            self.assertNotIn("sk-", exc.message)
        # 401 时 test_connection 记录 failed 且不写 key/上游 body
        self.set_mode("401")
        res = ai_core.test_connection("primary")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "http_401")
        self.assertNotIn(UPSTREAM_SECRET, res["message"])
        self.assertNotIn(SECRET, json.dumps(res, ensure_ascii=False))
        p = ai_core.public_settings("primary")
        self.assertEqual(p["test"]["status"], "failed")
        self.assertFalse(p["test"]["valid"])
        self.assertFalse(p["test"]["ok"])
        self.assertEqual(p["test"]["error_code"], "http_401")
        self.assertNotIn(UPSTREAM_SECRET, json.dumps(p, ensure_ascii=False))
        with open(self.settings_path(), encoding="utf-8") as f:
            raw_settings = f.read()
        self.assertNotIn(UPSTREAM_SECRET, raw_settings)
        # 失败请求不写 usage
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "usage.jsonl")))

    def test_invalid_json_bad_shape_truncated(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        cases = [("invalid_json", "invalid_json"), ("bad_shape", "bad_response"),
                 ("empty_content", "bad_response"), ("body_secret_error", "bad_response"),
                 ("truncated", "truncated")]
        for mode, code in cases:
            self.set_mode(mode)
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
            self.assertEqual(cm.exception.code, code, "mode=%s" % mode)
            self.assertTrue(cm.exception.attempted)
            self.assertNotIn(UPSTREAM_SECRET, cm.exception.message)
            self.assertNotIn(UPSTREAM_SECRET, str(cm.exception))
        # truncated 的响应内容（部分输出）不进入错误信息
        self.set_mode("truncated")
        before = len(self.provider.requests)
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
        self.assertNotIn("部分输出", cm.exception.message)
        # call_model 自身仍只做单次调用（解读链路的自动重试在 ai_http 负责，避免 core 偷偷重复计费）；
        # 文案说明已自动重试一次；R16 去掉让用户手动改输出上限的旧提示。
        self.assertEqual(len(self.provider.requests), before + 1)
        self.assertIn("已自动重试一次", cm.exception.message)
        self.assertNotIn("4096", cm.exception.message)
        self.assertNotIn("未自动重试", cm.exception.message)
        # 截断调用也保留服务端上报的 usage（prompt/completion/total 11/2/13），不是只记估算的 prompt
        self.assertEqual(cm.exception.usage["prompt_tokens"], 11)
        self.assertEqual(cm.exception.usage["completion_tokens"], 2)
        self.assertEqual(cm.exception.usage["total_tokens"], 13)
        self.assertFalse(cm.exception.usage["estimated"])

    def test_redirect_is_blocked_and_target_never_called(self):
        self.configure(self.provider.base_url("/redir"), timeout_sec=5)
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        self.set_mode("redirect")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
        self.assertEqual(cm.exception.code, "redirect_blocked")
        self.assertTrue(cm.exception.attempted)
        self.assertEqual(self.provider.target_hits, 0)
        self.assertEqual(len(self.provider.requests), 1)
        # test_connection 同样拒绝重定向
        res = ai_core.test_connection("primary")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "redirect_blocked")
        self.assertEqual(self.provider.target_hits, 0)
        p = ai_core.public_settings("primary")
        self.assertEqual(p["test"]["status"], "failed")
        self.assertEqual(p["test"]["error_code"], "redirect_blocked")
        self.assertNotIn("target", p["test"]["message"])

    def test_timeout(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        self.set_mode("slow", delay=1.2)
        started = time.monotonic()
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model(cfg, [{"role": "user", "content": "hi"}], timeout=0.25)
        elapsed = time.monotonic() - started
        self.assertEqual(cm.exception.code, "timeout")
        self.assertTrue(cm.exception.attempted)
        self.assertLess(elapsed, 1.1)
        self.assertIsInstance(cm.exception.latency_ms, int)
        # 超时错误信息不含上游内容/地址/key
        self.assertNotIn(SECRET, cm.exception.message)
        self.assertNotIn("127.0.0.1", cm.exception.message)

    def test_response_too_large_content_length_and_streamed(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        for mode in ("huge", "huge_nolen"):
            self.set_mode(mode)
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
            self.assertEqual(cm.exception.code, "response_too_large", "mode=%s" % mode)
            self.assertTrue(cm.exception.attempted)
            self.assertNotIn("x" * 100, cm.exception.message)

    def test_busy_when_concurrency_slots_exhausted(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        cfg = ai_core.resolve_credentials("primary", {})["config"]
        acquired = 0
        try:
            for _ in range(4):
                self.assertTrue(ai_core._OUTBOUND_SEM.acquire(blocking=False))
                acquired += 1
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
            self.assertEqual(cm.exception.code, "busy")
            self.assertFalse(cm.exception.attempted)
            self.assertEqual(len(self.provider.requests), 0)
            res = ai_core.test_connection("primary")
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "busy")
            self.assertEqual(len(self.provider.requests), 0)
            p = ai_core.public_settings("primary")
            self.assertEqual(p["test"]["error_code"], "busy")
        finally:
            for _ in range(acquired):
                ai_core._OUTBOUND_SEM.release()
        # 释放后恢复
        self.set_mode("ok")
        res = ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
        self.assertEqual(res["text"], "OK")

    def test_preflight_not_attempted(self):
        cfg = {"base_url": "http://169.254.169.254/v1", "model": "m", "api_key": "k",
               "allow_local": True, "auth_mode": "bearer"}
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
        self.assertEqual(cm.exception.code, "url_not_allowed")
        self.assertFalse(cm.exception.attempted)
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model({"base_url": "", "model": "m"}, [{"role": "user", "content": "hi"}])
        self.assertEqual(cm.exception.code, "not_configured")
        self.assertFalse(cm.exception.attempted)
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model({"base_url": "http://127.0.0.1:9/v1", "model": "m", "allow_local": True},
                               [{"role": "user", "content": "hi"}])
        self.assertEqual(cm.exception.code, "key_required")
        self.assertFalse(cm.exception.attempted)
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model(self.provider.base_url("/v1"), "not-a-list")
        self.assertEqual(cm.exception.code, "not_configured")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.call_model({"base_url": self.provider.base_url("/v1"), "model": "m",
                                "api_key": "k", "allow_local": True},
                               [{"role": "user", "content": "x" * 70000}])
        self.assertEqual(cm.exception.code, "bad_request")
        self.assertFalse(cm.exception.attempted)
        self.assertEqual(len(self.provider.requests), 0)

    def test_test_connection_rate_limit_and_reset(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        for i in range(ai_core.TEST_LIMIT_PER_HOUR):
            res = ai_core.test_connection("primary")
            self.assertTrue(res["ok"], "call %d: %r" % (i, res))
        self.assertEqual(len(self.provider.requests), 5)
        res = ai_core.test_connection("primary")
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "rate_limited")
        self.assertEqual(len(self.provider.requests), 5)  # 未发出请求
        # 限频不覆盖已有测试结果
        p = ai_core.public_settings("primary")
        self.assertEqual(p["test"]["status"], "passed")
        # 其他 uid 不受影响（未配置 → not_configured）
        res_other = ai_core.test_connection("u_other")
        self.assertFalse(res_other["ok"])
        self.assertEqual(res_other["code"], "not_configured")
        # 重置后恢复
        ai_core.reset_test_rate_limit("primary")
        res = ai_core.test_connection("primary")
        self.assertTrue(res["ok"])
        self.assertEqual(len(self.provider.requests), 6)

    def test_test_connection_failures_count_but_preflight_does_not(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        self.set_mode("500")
        for i in range(ai_core.TEST_LIMIT_PER_HOUR):
            res = ai_core.test_connection("primary")
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "http_5xx")
        res = ai_core.test_connection("primary")
        self.assertEqual(res["code"], "rate_limited")
        self.assertEqual(len(self.provider.requests), 5)
        # 未配置/缺 key 的预检失败不消耗次数
        for _ in range(8):
            r = ai_core.test_connection("u_pre")
            self.assertEqual(r["code"], "not_configured")
        self.set_mode("ok")
        self.configure(self.provider.base_url("/v1"), uid="u_pre")
        r = ai_core.test_connection("u_pre")
        self.assertTrue(r["ok"], r)
        # 缺 key 也不消耗
        for _ in range(8):
            r = ai_core.test_connection("u_nokey")
            self.assertNotEqual(r["code"], "rate_limited")
        # 日上限 20：直接注入时间戳验证
        ai_core.reset_test_rate_limit("u_day")
        now = time.time()
        ai_core._TEST_HISTORY["u_day"] = [now - 4000 - 3600 * k for k in range(20)]
        self.configure(self.provider.base_url("/v1"), uid="u_day")
        r = ai_core.test_connection("u_day")
        self.assertFalse(r["ok"])
        self.assertEqual(r["code"], "rate_limited")

    def test_test_connection_config_change_during_flight(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5)
        self.set_mode("slow", delay=0.6)
        result = {}

        def run():
            try:
                result["res"] = ai_core.test_connection("primary")
            except Exception as exc:  # noqa: BLE001
                result["exc"] = exc

        t = threading.Thread(target=run)
        t.start()
        self.assertTrue(self.provider.request_event.wait(3.0), "fake provider did not receive request")
        p = ai_core.save_settings("primary", {"model": "other-model"})
        self.assertEqual(p["config_rev"], 2)
        t.join(5.0)
        self.assertFalse(t.is_alive())
        self.assertNotIn("exc", result)
        res = result["res"]
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "config_changed")
        self.assertEqual(res["config_rev"], 2)
        # 旧 rev 的慢结果不得写回新配置的 test
        p = ai_core.public_settings("primary")
        self.assertEqual(p["config_rev"], 2)
        self.assertEqual(p["test"]["status"], "untested")
        self.assertEqual(p["test"]["rev"], 2)
        # 之后正常测试可成功
        self.set_mode("ok")
        res2 = ai_core.test_connection("primary")
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["config_rev"], 2)

    def test_invoke_model_own_unlimited_usage_flow(self):
        # own 自有 Key：历史保存的 daily_*（2 次/10000 token）不再阻断调用，用量仍如实记账
        self.configure(self.provider.base_url("/v1"), timeout_sec=5,
                       daily_call_limit=2, daily_token_limit=10000)
        r = ai_core.resolve_credentials("primary", {})
        cfg = r["config"]
        msgs = [{"role": "user", "content": "hi"}]
        for expected in (1, 2, 3):
            # 第 3 次已超过旧 daily_call_limit=2，仍正常出站
            res = ai_core.invoke_model("primary", "primary", "liuyao", cfg, msgs)
            self.assertTrue(res["usage_recorded"])
            self.assertEqual(res["usage"]["total_tokens"], 13)
            u = ai_core.usage_summary("primary")
            self.assertEqual((u["calls"], u["tokens"]), (expected, 13 * expected))
            self.assertEqual(res["usage_entry"]["status"], "ok")
            self.assertIs(u["unlimited"], True)
            self.assertIsNone(u["limits"])
            self.assertIsNone(u["remaining_calls"])
        self.assertEqual(len(self.provider.requests), 3)
        # 出站失败但 attempted=True → 记 failed；仍消耗次数/记录 token
        self.set_mode("500")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.invoke_model("primary", "primary", "liuyao", cfg, msgs)
        self.assertEqual(cm.exception.code, "http_5xx")
        self.assertTrue(cm.exception.attempted)
        u = ai_core.usage_summary("primary")
        self.assertEqual(u["calls"], 4)
        self.assertGreater(u["tokens"], 13 * 3)
        # 截断（finish_reason=length）同样是真实出站：记 failed，且按服务端上报的 usage 记账
        self.set_mode("truncated")
        before_calls = ai_core.usage_summary("primary")["calls"]
        before_tokens = ai_core.usage_summary("primary")["tokens"]
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.invoke_model("primary", "primary", "qimen", cfg, msgs)
        self.assertEqual(cm.exception.code, "truncated")
        self.assertEqual(cm.exception.usage,
                         {"prompt_tokens": 11, "completion_tokens": 2,
                          "total_tokens": 13, "estimated": False})
        u = ai_core.usage_summary("primary")
        self.assertEqual(u["calls"], before_calls + 1)
        self.assertEqual(u["tokens"], before_tokens + 13)
        # 预检失败（坏 URL）不入账
        bad_cfg = dict(cfg, base_url="http://169.254.169.254/v1", allow_local=True)
        before = ai_core.usage_summary("primary")["calls"]
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.invoke_model("primary", "primary", "liuyao", bad_cfg, msgs)
        self.assertEqual(cm.exception.code, "url_not_allowed")
        self.assertEqual(ai_core.usage_summary("primary")["calls"], before)
        # 非法 module
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.invoke_model("primary", "primary", "nope", cfg, msgs)
        self.assertEqual(cm.exception.code, "bad_request")

    def test_invoke_model_shared_counts_for_sub(self):
        self.configure(self.provider.base_url("/v1"), timeout_sec=5, daily_call_limit=5)
        ai_core.save_shared_policy("primary", {"per_sub": {"u_sub": {"daily_calls": 1, "daily_tokens": 5000}}})
        conf = {"users": [{"uid": "u_sub", "name": "店", "allow_primary_ai": True}]}
        r = ai_core.resolve_credentials("u_sub", conf)
        self.assertEqual(r["source"], "shared")
        res = ai_core.invoke_model("u_sub", r["source_uid"], "qimen", r["config"],
                                   [{"role": "user", "content": "hi"}])
        self.assertTrue(res["usage_recorded"])
        self.assertEqual(res["usage_entry"]["source"], "shared")
        self.assertEqual(ai_core.usage_summary("u_sub")["shared"]["calls"], 1)
        self.assertEqual(ai_core.usage_summary("u_sub")["calls"], 0)  # own 仍为 0
        self.assertEqual(ai_core.usage_summary("primary")["calls"], 0)  # 主账号 own 不算
        q = ai_core.check_quota("u_sub", "primary", "qimen")
        self.assertFalse(q)
        self.assertEqual(q["code"], "quota_exceeded")
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.invoke_model("u_sub", "primary", "qimen", r["config"],
                                 [{"role": "user", "content": "hi"}])
        self.assertEqual(cm.exception.code, "quota_exceeded")
        self.assertEqual(len(self.provider.requests), 1)
        ledger = ai_core.usage_ledger_for_primary(conf)
        self.assertEqual(len(ledger), 1)
        self.assertEqual(ledger[0]["name"], "店")


# --------------------------------------------------------------------------- #
# URL 安全
# --------------------------------------------------------------------------- #
class UrlPolicyTests(AITestBase):
    def _try_save(self, url, allow_local=False, uid="primary"):
        return ai_core.save_settings(uid, {"base_url": url, "allow_local": allow_local})

    def test_public_https_only(self):
        p = self._try_save("https://93.184.216.34/v1/", allow_local=False)
        self.assertEqual(p["base_url"], "https://93.184.216.34/v1")
        # 公网明文 http → 拒绝（即使 allow_local=true）
        for al in (False, True):
            with self.assertRaises(ai_core.AIError) as cm:
                self._try_save("http://93.184.216.34/v1", allow_local=al)
            self.assertEqual(cm.exception.code, "url_not_allowed")
        # 公网 https + allow_local=true 仍允许
        p = self._try_save("https://8.8.8.8/v1", allow_local=True)
        self.assertEqual(p["base_url"], "https://8.8.8.8/v1")
        # 8.8.8.8 的 base 仍公网：后续保存 http 也拒绝
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"base_url": "http://8.8.8.8/v1"})
        self.assertEqual(cm.exception.code, "url_not_allowed")
        self.assertEqual(ai_core.public_settings("primary")["base_url"], "https://8.8.8.8/v1")

    def test_local_http_requires_allow_local(self):
        for url in ("http://127.0.0.1:11434/v1", "http://localhost:11434/v1",
                    "http://10.0.0.5:8000/v1", "http://192.168.1.9/v1", "http://[::1]:8000/v1"):
            with mock.patch("socket.getaddrinfo", side_effect=_gai_for("127.0.0.1")):
                with self.assertRaises(ai_core.AIError) as cm:
                    self._try_save(url, allow_local=False)
                self.assertEqual(cm.exception.code, "url_not_allowed", url)
                p = self._try_save(url, allow_local=True)
                self.assertTrue(p["base_url"].startswith(("http://", "https://")), url)
        # 保存了本机地址后，关掉 allow_local（不传 base_url）→ 重新校验拒绝，旧配置保留
        p = ai_core.public_settings("primary")
        self.assertTrue(p["allow_local"])
        with self.assertRaises(ai_core.AIError) as cm:
            ai_core.save_settings("primary", {"allow_local": False})
        self.assertEqual(cm.exception.code, "url_not_allowed")
        self.assertTrue(ai_core.public_settings("primary")["allow_local"])
        # 关闭 allow_local 同时换成公网 https → 成功
        p = ai_core.save_settings("primary", {"allow_local": False, "base_url": "https://93.184.216.34/v1"})
        self.assertFalse(p["allow_local"])
        self.assertEqual(p["base_url"], "https://93.184.216.34/v1")

    def test_blocked_addresses_even_with_allow_local(self):
        urls = [
            "http://169.254.169.254/latest/meta-data",
            "http://100.100.100.200/latest/meta-data",
            "http://[fd00:ec2::254]/latest/meta-data",
            "http://[fe80::1]/v1",
            "http://[::ffff:169.254.169.254]/v1",
            "http://0.0.0.0:80/v1",
            "http://[::]:80/v1",
            "http://224.0.0.1:80/v1",
            "http://255.255.255.255/v1",
            "https://169.254.169.254/v1",
            "https://metadata.google.internal/v1",
            "https://metadata/v1",
        ]
        for url in urls:
            with mock.patch("socket.getaddrinfo", side_effect=_gai_for("93.184.216.34")):
                with self.assertRaises(ai_core.AIError) as cm:
                    self._try_save(url, allow_local=True)
                self.assertEqual(cm.exception.code, "url_not_allowed", url)
            self.assertFalse(ai_core.public_settings("primary")["base_url"])
        # 带 zone 的 IPv6 不接受
        with self.assertRaises(ai_core.AIError) as cm:
            self._try_save("http://[fe80::1%25eth0]/v1", allow_local=True)
        self.assertEqual(cm.exception.code, "url_not_allowed")

    def test_url_syntax_rejections(self):
        bad = [
            "ftp://93.184.216.34/v1",
            "file:///etc/passwd",
            "gopher://93.184.216.34/",
            "https://user:pass@93.184.216.34/v1",
            "https://user@93.184.216.34/v1",
            "https://93.184.216.34/v1?x=1",
            "https://93.184.216.34/v1#frag",
            "https://93.184.216.34/a/../b",
            "https://93.184.216.34/a/./b",
            "https://93.184.216.34:99999/v1",
            "https://93.184.216.34:0/v1",
            "https://exa mple.com/v1",
            "https://exa\nmple.com/v1",
            "https://93.184.216.34\\@evil.com/v1",
            "https://",
            "https:///v1",
            "https://-bad.example.com/v1",
            "https://bad_.example.com/v1",
            "https://exa%20mple.com/v1",
            "https://" + "a" * 260 + ".com/v1",
            "https://example.com/" + "a" * 300,
        ]
        for url in bad:
            with self.assertRaises(ai_core.AIError) as cm:
                self._try_save(url, allow_local=True)
            self.assertEqual(cm.exception.code, "url_not_allowed", url)
        # 允许的形态：无路径 / 带路径 / localhost / 端口 / IPv6 字面量
        with mock.patch("socket.getaddrinfo", side_effect=_gai_for("93.184.216.34")):
            p = self._try_save("HTTPS://Example.COM:443/v1/", allow_local=False)
            self.assertEqual(p["base_url"], "https://example.com:443/v1")
            p = self._try_save("https://example.com", allow_local=False)
            self.assertEqual(p["base_url"], "https://example.com")
        p = self._try_save("http://127.0.0.1:11434", allow_local=True)
        self.assertEqual(p["base_url"], "http://127.0.0.1:11434")

    def test_dns_checks_and_rebinding(self):
        # 域名解析到公网：https 保存成功
        with mock.patch("socket.getaddrinfo", side_effect=_gai_for("93.184.216.34")):
            p = self._try_save("https://ai.example.test/v1", allow_local=False)
            self.assertEqual(p["base_url"], "https://ai.example.test/v1")
        # 域名解析到内网：allow_local=false 拒绝；true 允许
        with mock.patch("socket.getaddrinfo", side_effect=_gai_for("127.0.0.1")):
            with self.assertRaises(ai_core.AIError) as cm:
                self._try_save("https://ai.example.test/v1", allow_local=False)
            self.assertEqual(cm.exception.code, "url_not_allowed")
            # 明文 http 域名解析到内网，allow_local=true → 允许
            p = self._try_save("http://ai.example.test:11434/v1", allow_local=True)
            self.assertEqual(p["base_url"], "http://ai.example.test:11434/v1")
        # 多个解析结果中混入内网/受限地址：任一不合规即拒绝
        def mixed(host, port, *a, **k):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
        with mock.patch("socket.getaddrinfo", side_effect=mixed):
            with self.assertRaises(ai_core.AIError) as cm:
                self._try_save("https://mix.example.test/v1", allow_local=False)
            self.assertEqual(cm.exception.code, "url_not_allowed")
        # DNS rebinding：保存时公网，调用时变内网 → 调用前校验拒绝，不发请求
        with mock.patch("socket.getaddrinfo", side_effect=_gai_for("93.184.216.34")):
            ai_core.save_settings("primary", {"base_url": "https://ai.example.test/v1",
                                              "model": "m", "api_key": "sk-x", "allow_local": False})
            cfg = ai_core.resolve_credentials("primary", {})["config"]
            self.assertIsNotNone(cfg)
        with mock.patch("socket.getaddrinfo", side_effect=_gai_for("127.0.0.1")):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
            self.assertEqual(cm.exception.code, "url_not_allowed")
            self.assertFalse(cm.exception.attempted)
        # 保存时公网，调用时解析到元数据地址 → 拒绝
        with mock.patch("socket.getaddrinfo", side_effect=_gai_for("169.254.169.254")):
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
            self.assertEqual(cm.exception.code, "url_not_allowed")
            self.assertFalse(cm.exception.attempted)

    def test_dns_failure_policy(self):
        def fail(*a, **k):
            raise socket.gaierror(-2, "Name or service not known")
        # https 域名解析失败：保存阶段容忍（允许先保存），调用时再严格报 network
        with mock.patch("socket.getaddrinfo", side_effect=fail):
            p = ai_core.save_settings("primary", {"base_url": "https://unresolved.example.test/v1",
                                                  "model": "m", "api_key": "sk-x", "allow_local": False})
            self.assertEqual(p["base_url"], "https://unresolved.example.test/v1")
            self.assertTrue(p["configured"])
            cfg = ai_core.resolve_credentials("primary", {})["config"]
            self.assertIsNotNone(cfg)
            with self.assertRaises(ai_core.AIError) as cm:
                ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
            self.assertEqual(cm.exception.code, "network")
            self.assertFalse(cm.exception.attempted)
        # 明文 http 域名解析失败：保存阶段直接拒绝
        with mock.patch("socket.getaddrinfo", side_effect=fail):
            with self.assertRaises(ai_core.AIError) as cm:
                self._try_save("http://unresolved.example.test:11434/v1", allow_local=True)
            self.assertEqual(cm.exception.code, "url_not_allowed")
        # DNS 超时：https 保存容忍，调用时 timeout
        def slow(*a, **k):
            time.sleep(1.0)
            raise socket.gaierror(-2, "slow fail")
        with mock.patch.object(ai_core, "DNS_TIMEOUT_SEC", 0.15):
            with mock.patch("socket.getaddrinfo", side_effect=slow):
                p = ai_core.save_settings("primary", {"base_url": "https://slowdns.example.test/v1",
                                                      "model": "m", "api_key": "sk-x", "allow_local": False})
                self.assertEqual(p["base_url"], "https://slowdns.example.test/v1")
                cfg = ai_core.resolve_credentials("primary", {})["config"]
                with self.assertRaises(ai_core.AIError) as cm:
                    ai_core.call_model(cfg, [{"role": "user", "content": "hi"}])
                self.assertEqual(cm.exception.code, "timeout")
                self.assertFalse(cm.exception.attempted)


if __name__ == "__main__":
    unittest.main(verbosity=2)
