#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书事件 verify_token 校验回归（隔离单测，不触网 / 不读写真实配置）。

覆盖：
  · vt_check：未配置 verify_token 时保持放行（兼容）；配置后缺失/错误拒绝、正确通过
  · url_verification：配置后缺 token / 错 token -> 403，正确 -> 200 + challenge；
    未配置时仍按旧行为 200 回显 challenge
  · 事件推送：配置后 header.token 缺失/错误不落去重、不派发；正确才派发；
    未配置时保持旧行为可派发
  · 全程走临时目录里的假配置/假日志与假线程，不调用真实飞书接口或账户

运行（仓库根目录）：
    python3 -m unittest discover -s qc_board/tests -p 'test_feishu_event_security.py' -v
"""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import feishu_bot as bot  # noqa: E402

TOKEN = "verify-token-for-test"
CHALLENGE = "challenge-for-test"
_OMIT = object()


def _challenge(token=_OMIT):
    """url_verification 回调体；token=_OMIT 表示字段整体缺失。"""
    body = {"type": "url_verification", "challenge": CHALLENGE}
    if token is not _OMIT:
        body["token"] = token
    return body


def _event(token=_OMIT, event_id="evt-test-1",
           event_type="im.message.receive_v1"):
    """飞书 v2 事件体（假账号、假 chat）；token=_OMIT 表示 header 不含 token。"""
    header = {"event_id": event_id, "event_type": event_type,
              "create_time": "0"}
    if token is not _OMIT:
        header["token"] = token
    return {
        "schema": "2.0",
        "header": header,
        "event": {
            "sender": {"sender_id": {"open_id": "ou_test_only"},
                       "sender_type": "user"},
            "message": {"chat_id": "oc_test_only", "message_type": "text",
                        "content": json.dumps({"text": "状态"},
                                              ensure_ascii=False)},
        },
    }


class _ThreadSpy:
    """替代 feishu_bot.threading：只记录待派发的线程，不执行 target。"""

    def __init__(self):
        started = []
        self.started = started

        class _Thread:
            def __init__(self, target=None, args=(), kwargs=None, daemon=None):
                self.target = target
                self.args = args
                self.kwargs = kwargs or {}
                self.daemon = daemon

            def start(self):
                started.append(self)

        self.Thread = _Thread


class VtCheckTest(unittest.TestCase):
    """vt_check 纯函数：配置后必须严格比对；未配置保持放行。"""

    def test_unconfigured_allows_missing_or_any_token(self):
        for cfg in ({}, {"verify_token": ""}, {"verify_token": "   "},
                    {"verify_token": None}):
            for got in (None, "", "anything"):
                with self.subTest(cfg=cfg, got=got):
                    self.assertTrue(bot.vt_check(cfg, got))

    def test_configured_allows_exact_token(self):
        self.assertTrue(bot.vt_check({"verify_token": TOKEN}, TOKEN))
        # 配置值两端空白沿用旧逻辑 strip
        self.assertTrue(bot.vt_check({"verify_token": "  %s  " % TOKEN}, TOKEN))

    def test_configured_rejects_missing_token(self):
        cfg = {"verify_token": TOKEN}
        for got in (None, ""):
            with self.subTest(got=got):
                self.assertFalse(bot.vt_check(cfg, got))

    def test_configured_rejects_wrong_token(self):
        cfg = {"verify_token": TOKEN}
        for got in ("wrong", TOKEN + "x", " " + TOKEN, TOKEN.upper()):
            with self.subTest(got=got):
                self.assertFalse(bot.vt_check(cfg, got))


class _IsolatedEventTest(unittest.TestCase):
    """临时配置/日志/去重文件 + 假线程 + 禁止网络。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="qc-feishu-vt-")
        self.addCleanup(self._tmp.cleanup)
        d = self._tmp.name
        self.cfg_path = os.path.join(d, "feishu.json")
        self.seen_path = os.path.join(d, "feishu_seen.json")
        self.log_path = os.path.join(d, "feishu_cmd_log.jsonl")
        self.threads = _ThreadSpy()

        patches = [
            mock.patch.object(bot, "CFG_PATH", self.cfg_path),
            mock.patch.object(bot, "SEEN_PATH", self.seen_path),
            mock.patch.object(bot, "PEND_PATH", os.path.join(d, "pending.json")),
            mock.patch.object(bot, "CMD_LOG", self.log_path),
            mock.patch.object(bot, "DEMO_PATH", os.path.join(d, "demo.json")),
            # 兜底：任何真实网络/发消息调用都让测试直接失败
            mock.patch.object(bot, "_http",
                              side_effect=AssertionError("单测禁止访问飞书接口")),
            mock.patch.object(bot, "send",
                              side_effect=AssertionError("单测禁止发送飞书消息")),
            mock.patch.object(bot, "threading",
                              types.SimpleNamespace(Thread=self.threads.Thread)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def write_cfg(self, **kw):
        with open(self.cfg_path, "w", encoding="utf-8") as f:
            json.dump(kw, f)

    def post(self, body):
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        return bot.handle_event(raw)

    def logs(self):
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def seen_ids(self):
        if not os.path.exists(self.seen_path):
            return []
        with open(self.seen_path, encoding="utf-8") as f:
            return json.load(f)


class UrlVerificationTest(_IsolatedEventTest):

    def test_configured_correct_token_returns_challenge(self):
        self.write_cfg(verify_token=TOKEN)
        code, payload = self.post(_challenge(TOKEN))
        self.assertEqual((code, payload), (200, {"challenge": CHALLENGE}))
        self.assertEqual(self.threads.started, [])

    def test_configured_missing_token_rejected(self):
        self.write_cfg(verify_token=TOKEN)
        for body in (_challenge(), _challenge(""), _challenge(None)):
            with self.subTest(body=body):
                code, payload = self.post(body)
                self.assertEqual((code, payload), (403, {"code": 403}))
        logs = self.logs()
        self.assertTrue(any(r.get("kind") == "verify" for r in logs), logs)
        self.assertEqual(self.threads.started, [])

    def test_configured_wrong_token_rejected(self):
        self.write_cfg(verify_token=TOKEN)
        for bad in ("wrong", TOKEN + "x", " " + TOKEN, TOKEN.upper()):
            with self.subTest(token=bad):
                code, payload = self.post(_challenge(bad))
                self.assertEqual((code, payload), (403, {"code": 403}))
        self.assertEqual(self.threads.started, [])

    def test_unconfigured_keeps_legacy_200_challenge(self):
        # 未配置 verify_token：不改变旧行为，缺 token / 任意 token 都回显 challenge
        for cfg in ({}, {"verify_token": ""}, {"verify_token": "   "}):
            with self.subTest(cfg=cfg):
                self.write_cfg(**cfg)
                for body in (_challenge(), _challenge(""),
                             _challenge("anything")):
                    code, payload = self.post(body)
                    self.assertEqual((code, payload),
                                     (200, {"challenge": CHALLENGE}))


class EventPushTest(_IsolatedEventTest):

    def test_configured_correct_token_dispatches(self):
        self.write_cfg(verify_token=TOKEN)
        body = _event(TOKEN)
        code, payload = self.post(body)
        self.assertEqual((code, payload), (200, {"code": 0}))
        self.assertEqual(len(self.threads.started), 1)
        t = self.threads.started[0]
        self.assertIs(t.target, bot._process)
        self.assertEqual(t.args, (body,))
        self.assertEqual(self.seen_ids(), ["evt-test-1"])

    def test_configured_missing_token_does_not_dispatch(self):
        self.write_cfg(verify_token=TOKEN)
        for i, token in enumerate((_OMIT, None, "")):
            with self.subTest(token=token):
                code, payload = self.post(
                    _event(token, event_id="evt-missing-%d" % i))
                self.assertEqual((code, payload), (200, {"code": 0}))
        self.assertEqual(self.threads.started, [])
        self.assertEqual(self.seen_ids(), [])
        self.assertTrue(any(r.get("kind") == "event" for r in self.logs()))

    def test_configured_wrong_token_does_not_dispatch(self):
        self.write_cfg(verify_token=TOKEN)
        for i, bad in enumerate(("wrong", TOKEN + "x", " " + TOKEN)):
            with self.subTest(token=bad):
                code, payload = self.post(
                    _event(bad, event_id="evt-wrong-%d" % i))
                self.assertEqual((code, payload), (200, {"code": 0}))
        self.assertEqual(self.threads.started, [])
        self.assertEqual(self.seen_ids(), [])

    def test_configured_missing_token_blocks_non_message_event(self):
        self.write_cfg(verify_token=TOKEN)
        body = _event(event_id="evt-menu-1",
                      event_type="application.bot.menu_v6")
        code, payload = self.post(body)
        self.assertEqual((code, payload), (200, {"code": 0}))
        self.assertEqual(self.threads.started, [])
        self.assertEqual(self.seen_ids(), [])

    def test_unconfigured_keeps_legacy_dispatch(self):
        # 未配置 verify_token：不改变旧行为，无 token / 任意 token 仍可派发
        seq = 0
        for cfg in ({}, {"verify_token": ""}, {"verify_token": "   "}):
            with self.subTest(cfg=cfg):
                self.write_cfg(**cfg)
                self.threads.started.clear()
                for token in (_OMIT, "", "anything"):
                    seq += 1
                    code, payload = self.post(
                        _event(token, event_id="evt-legacy-%d" % seq))
                    self.assertEqual((code, payload), (200, {"code": 0}))
                self.assertEqual(len(self.threads.started), 3)


if __name__ == "__main__":
    unittest.main()
