#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书卡片回调安全回归（qc_board/feishu_card.py）。

覆盖 task-10 的加固：
  · 未配置 encrypt_key 时不再跳过验签：有 encrypt_key 必须验签；否则可用
    verify_token 校验新版 header.token；两者都没配时拒绝所有非 challenge 请求；
  · 点击人必须在 open_id / allow_open_ids 白名单内，且白名单校验先于 tok
    占坑（未授权点击不能烧掉确认令牌）；按钮 value 伪造的 _open_id/_chat 无效。
  · /feishu/card 只接受新版 schema 2.0 / card.action.trigger 信封；旧版
    card.action.trigger_v1 认证协议未实现，统一 fail closed（501）并明确报错；
    event.token 和旧版顶层 token 是更新卡片凭证，不能当 Verification Token。
  · 新版回调响应里的替换卡片必须是 {"type":"raw","data": 卡片JSON}；不能把
    裸卡片（旧版结构）直接放 card（新版会报 200672）。toast-only 仍合法。
  · HTTP 新版点击人/会话只认 event.operator(.operator_id).open_id 与
    event.context：顶层/event 根/按钮 value 的伪造字段无效；缺 operator 或
    open_id 一律 403 且不占 tok；event.context 缺失时不强制拒绝、不借用脏会话。

另外覆盖新版信封与既有幂等语义。全部离线：不读真实配置、不访问飞书/网络，
调用 handle_callback 时都显式传 cfg。

运行：
    cd qc_board && python3 -m unittest tests.test_feishu_card_security -v
"""
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import feishu_card as fc  # noqa: E402


KEY = "test-encrypt-key"
VT = "test-verify-token"
OWNER = "ou_owner"
CFG_KEY = {"encrypt_key": KEY, "open_id": OWNER}
CFG_VT = {"verify_token": VT, "open_id": OWNER}


def _raw(body):
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


def _signed(raw, key=KEY, ts="1700000000", nonce="nonce-1", sig=None):
    if sig is None:
        sig = fc.sign(ts, nonce, key, raw)
    return {
        "X-Lark-Request-Timestamp": ts,
        "X-Lark-Request-Nonce": nonce,
        "X-Lark-Signature": sig,
    }


def _v2(act, operator=OWNER, chat="oc_chat", token=None, value=None,
        event_token="card-update-token"):
    """构造官方新版 schema 2.0 / card.action.trigger 回调 body。

    token 是 header.token（应用 Verification Token）；event.token 是更新卡片
    凭证（官方字段，默认放一个与 Verification Token 不同的值）。
    """
    v = {"act": act}
    if value:
        v.update(value)
    ev = {"token": event_token,
          "action": {"tag": "button", "value": v}}
    if operator is not None:
        ev["operator"] = {"open_id": operator}
    if chat is not None:
        ev["context"] = {"open_chat_id": chat, "open_message_id": "om_test"}
    header = {"event_id": "evt-1", "event_type": "card.action.trigger",
              "create_time": "9000000000000001",
              "tenant_key": "tenant-1", "app_id": "cli_test"}
    if token is not None:
        header["token"] = token
    return {"schema": "2.0", "header": header, "event": ev}


def _v1(act, operator=OWNER, token=None, value=None):
    """构造官方旧版 card.action.trigger_v1 顶层回调 body（无 open_chat_id）。"""
    v = {"act": act}
    if value:
        v.update(value)
    return {
        "open_id": operator,
        "user_id": "u_legacy",
        "tenant_key": "tenant-1",
        "open_message_id": "om_legacy",
        "token": token if token is not None else "legacy-card-update-token",
        "action": {"tag": "button", "value": v},
    }


class _Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._old_state = fc.STATE_PATH
        fc.STATE_PATH = os.path.join(cls._tmp.name, "state.json")

    @classmethod
    def tearDownClass(cls):
        fc.STATE_PATH = cls._old_state
        cls._tmp.cleanup()

    def setUp(self):
        try:
            os.remove(fc.STATE_PATH)
        except OSError:
            pass
        self.last_err = ""

    # ---------- 小工具 ----------
    def _act(self, tag):
        return "sec_%s_%s" % (self._testMethodName, tag)

    def _register(self, act):
        """注册会记录调用参数的 handler，返回 calls 列表。"""
        calls = []

        def handler(value):
            calls.append(dict(value))
            return {"toast": {"type": "success", "content": "done"}}

        fc.register(act, handler)
        return calls

    def _post(self, raw, headers, cfg):
        if not isinstance(raw, (bytes, bytearray)):
            raw = _raw(raw)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, out = fc.handle_callback(raw, headers or {}, cfg=cfg)
        self.last_err = err.getvalue()
        return code, out

    def _signed_post(self, body, cfg, key=KEY):
        raw = _raw(body)
        return self._post(raw, _signed(raw, key=key), cfg)


class TestFailClosed(_Base):
    def test_missing_key_and_token_rejects_even_whitelisted_clicker(self):
        act = self._act("noauth")
        calls = self._register(act)
        body = _v2(act)
        code, out = self._post(_raw(body), {}, cfg={"open_id": OWNER})
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "error")
        self.assertEqual(out.get("code"), 503)
        self.assertIn("encrypt_key", out["toast"]["content"])
        self.assertIn("not configured", out.get("msg", ""))
        self.assertEqual(calls, [])
        # 不能静默：运维必须能从 stderr 审计日志看到拒绝原因
        self.assertIn("auth not configured", self.last_err)

    def test_forged_signature_headers_without_key_do_not_authenticate(self):
        act = self._act("forge")
        calls = self._register(act)
        body = _v2(act)
        headers = {
            "X-Lark-Request-Timestamp": "1",
            "X-Lark-Request-Nonce": "n",
            "X-Lark-Signature": "deadbeef",
        }
        code, out = self._post(_raw(body), headers, cfg={"open_id": OWNER})
        self.assertEqual(out.get("code"), 503)
        self.assertEqual(calls, [])
        self.assertIn("auth not configured", self.last_err)

    def test_challenge_is_echoed_without_auth_or_whitelist(self):
        for body in ({"type": "url_verification", "challenge": "c-1"},
                     {"challenge": "c-2"}):
            code, out = self._post(_raw(body), {}, cfg={})
            self.assertEqual(code, 200)
            self.assertEqual(out, {"challenge": body["challenge"]})

    def test_challenge_is_echoed_even_when_key_configured_but_unsigned(self):
        body = {"type": "url_verification", "challenge": "c-key"}
        raw = _raw(body)
        self.assertEqual(self._post(raw, {}, CFG_KEY),
                         (200, {"challenge": "c-key"}))
        self.assertEqual(self._post(raw, _signed(raw), CFG_KEY),
                         (200, {"challenge": "c-key"}))

    def test_encrypted_callback_without_key_is_rejected(self):
        code, out = self._post({"encrypt": "Zm9v"}, {}, cfg={"open_id": OWNER})
        self.assertEqual(out.get("code"), 503)
        self.assertIn("encrypt_key", out["toast"]["content"])
        self.assertIn("encrypt callback without encrypt_key", self.last_err)

    def test_verify_signature_require_key_fails_closed_but_legacy_default_remains(self):
        # 旧调用签名不传 require_key 时保留原有语义（现有回归测试依赖它）
        self.assertTrue(fc.verify_signature("", "", "", b"{}", ""))
        self.assertFalse(fc.verify_signature("", "", "", b"{}", "",
                                             require_key=True))
        ok, why = fc._check_signature({}, b"{}", "")
        self.assertFalse(ok)
        self.assertIn("encrypt_key", why)
        ok, _why = fc._check_signature({"X-Lark-Signature": "x"}, b"{}", "")
        self.assertFalse(ok)


class TestVerifyTokenFallback(_Base):
    def test_v2_header_token_allows_whitelisted_operator(self):
        act = self._act("vt")
        calls = self._register(act)
        body = _v2(act, token=VT, chat="oc_vt")
        code, out = self._post(_raw(body), {}, CFG_VT)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], OWNER)
        self.assertEqual(calls[0]["_chat"], "oc_vt")

    def test_only_header_token_counts_as_verification_token(self):
        act = self._act("tok-source")
        calls = self._register(act)
        # event.token 是更新卡片凭证；即使值恰好等于 VT，也不能当认证令牌
        self.assertEqual(fc._extract_token(_v2(act, event_token=VT)), "")
        code, out = self._post(_raw(_v2(act, event_token=VT)), {}, CFG_VT)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "error")
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])
        self.assertIn("bad verification token", self.last_err)

        # 旧版顶层 token、或 v2 信封里额外的顶层 token，同样不参与认证
        body = _v2(act, event_token="card-update-token")
        body["token"] = VT
        self.assertEqual(fc._extract_token(body), "")
        code, out = self._post(_raw(body), {}, CFG_VT)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])
        self.assertEqual(fc._extract_token(_v1(act, token=VT)), "")

        # 真正的 header.token 才是 Verification Token
        self.assertEqual(fc._extract_token(_v2(act, token=VT)), VT)

    def test_v2_missing_or_wrong_header_token_denied(self):
        act = self._act("bad")
        calls = self._register(act)
        for body in (_v2(act), _v2(act, token="wrong"),
                     _v2(act, token="wrong", event_token=VT)):
            code, out = self._post(_raw(body), {}, CFG_VT)
            self.assertEqual(code, 200)
            self.assertEqual(out["toast"]["type"], "error")
            self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])

    def test_token_mode_still_enforces_whitelist(self):
        act = self._act("vt-wl")
        calls = self._register(act)
        # 只有 verify_token、没配白名单 → 503，不放行
        code, out = self._post(_raw(_v2(act, token=VT)), {},
                               cfg={"verify_token": VT})
        self.assertEqual(out.get("code"), 503)
        self.assertIn("白名单", out["toast"]["content"])
        # 有白名单但不是点击人 → 403
        code, out = self._post(_raw(_v2(act, operator="ou_intruder", token=VT)),
                               {}, CFG_VT)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])

    def test_key_takes_precedence_over_verify_token(self):
        cfg = {"encrypt_key": KEY, "verify_token": VT, "open_id": OWNER}
        act = self._act("prec")
        calls = self._register(act)
        # 令牌正确但没有签名 → 拒绝（不能拿 token 绕过验签）
        code, out = self._post(_raw(_v2(act, token=VT)), {}, cfg)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])
        # 签名正确、没有 token → 放行（配了 key 后只认签名）
        code, out = self._signed_post(_v2(act), cfg)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)


class TestSignatureAndWhitelist(_Base):
    def test_signed_v2_whitelisted_success_forwards_context(self):
        act = self._act("ok")
        calls = self._register(act)
        body = _v2(act, chat="oc_real")
        code, out = self._signed_post(body, CFG_KEY)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], OWNER)
        self.assertEqual(calls[0]["_chat"], "oc_real")

    def test_missing_signature_headers_rejected(self):
        act = self._act("nosig")
        calls = self._register(act)
        code, out = self._post(_raw(_v2(act)), {}, CFG_KEY)
        self.assertEqual(out["toast"]["type"], "error")
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(out.get("msg"), "missing signature headers")
        self.assertEqual(calls, [])

    def test_tampered_body_and_wrong_signature_rejected(self):
        act = self._act("tamper")
        calls = self._register(act)
        raw = _raw(_v2(act))
        good = _signed(raw)
        code, out = self._post(raw + b" ", good, CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(out.get("msg"), "signature mismatch")
        code, out = self._post(raw, _signed(raw, sig="deadbeef"), CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])

    def test_valid_signature_but_non_whitelisted_operator_denied(self):
        act = self._act("intruder")
        calls = self._register(act)
        code, out = self._signed_post(_v2(act, operator="ou_intruder"), CFG_KEY)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "error")
        self.assertEqual(out.get("code"), 403)
        self.assertIn("无权", out["toast"]["content"])
        self.assertEqual(calls, [])
        self.assertIn("deny operator", self.last_err)

    def test_valid_signature_but_missing_operator_denied(self):
        act = self._act("no-op")
        calls = self._register(act)
        code, out = self._signed_post(_v2(act, operator=None), CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertIn("无权", out["toast"]["content"])
        self.assertEqual(calls, [])

    def test_empty_whitelist_config_denied(self):
        act = self._act("empty-wl")
        calls = self._register(act)
        code, out = self._signed_post(_v2(act), {"encrypt_key": KEY})
        self.assertEqual(out.get("code"), 503)
        self.assertIn("白名单", out["toast"]["content"])
        self.assertEqual(calls, [])
        self.assertIn("allowlist empty", self.last_err)

    def test_denial_audit_does_not_leak_token_or_signature(self):
        act = self._act("audit")
        calls = self._register(act)
        tok = "tok-super-secret-123"
        raw = _raw(_v2(act, operator="ou_intruder", value={"tok": tok}))
        code, out = self._post(raw, _signed(raw), CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertNotIn(tok, self.last_err)
        sig = "sig-super-secret-456"
        code, out = self._post(raw, _signed(raw, sig=sig), CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertNotIn(sig, self.last_err)
        self.assertNotIn(tok, self.last_err)
        self.assertEqual(calls, [])


class TestOperatorAndValueSpoof(_Base):
    def test_allow_open_ids_secondary_operator_accepted(self):
        act = self._act("second")
        calls = self._register(act)
        cfg = dict(CFG_KEY, allow_open_ids=["ou_second"])
        code, out = self._signed_post(_v2(act, operator="ou_second"), cfg)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], "ou_second")

    def test_string_allow_open_ids_and_list_primary_accepted(self):
        act1 = self._act("str")
        calls1 = self._register(act1)
        cfg1 = {"encrypt_key": KEY, "allow_open_ids": "ou_third"}
        code, out = self._signed_post(_v2(act1, operator="ou_third"), cfg1)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls1), 1)

        act2 = self._act("list")
        calls2 = self._register(act2)
        cfg2 = {"encrypt_key": KEY, "open_id": [OWNER, "ou_fourth"]}
        code, out = self._signed_post(_v2(act2, operator="ou_fourth"), cfg2)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls2), 1)
        self.assertEqual(calls2[0]["_open_id"], "ou_fourth")

    def test_top_level_open_id_cannot_override_event_operator(self):
        act = self._act("decoy")
        calls = self._register(act)
        body = _v2(act, operator="ou_intruder", chat="oc_ev")
        body["open_id"] = OWNER
        body["open_chat_id"] = "oc_top"
        code, out = self._signed_post(body, CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])

        # event.operator 存在但没 open_id 时也不能回退到顶层 open_id
        body2 = _v2(act, operator=None)
        body2["open_id"] = OWNER
        body2["event"]["operator"] = {"user_id": "u_only"}
        code, out = self._signed_post(body2, CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])

    def test_button_value_reserved_keys_cannot_spoof_or_redirect(self):
        act = self._act("spoof")
        calls = self._register(act)
        # 非白名单点击人把 value._open_id 伪造成 owner → 仍拒绝
        body = _v2(act, operator="ou_intruder",
                   value={"_open_id": OWNER, "_chat": "oc_real"})
        code, out = self._signed_post(body, CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])

        # 白名单点击人也不能用 value 改身份或改会话（防确认卡/回执发错地方）
        body2 = _v2(act, operator=OWNER, chat="oc_real",
                    value={"_open_id": "ou_other", "_chat": "oc_evil",
                           "ad_id": "9000000000000002"})
        code, out = self._signed_post(body2, CFG_KEY)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], OWNER)
        self.assertEqual(calls[0]["_chat"], "oc_real")
        self.assertEqual(calls[0]["ad_id"], "9000000000000002")


class TestIdempotency(_Base):
    def test_unauthorized_click_does_not_burn_token_and_allowed_click_is_idempotent(self):
        act = self._act("tok")
        calls = self._register(act)
        tok = "tok-confirm-1"
        fc._put_token(tok, chat="oc_chat", kind="sec")

        bad = _v2(act, operator="ou_intruder", value={"tok": tok})
        code, out = self._signed_post(bad, CFG_KEY)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])
        self.assertFalse(fc._get_token(tok).get("used"))

        good = _v2(act, operator=OWNER, value={"tok": tok})
        code, out = self._signed_post(good, CFG_KEY)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertTrue(fc._get_token(tok).get("used"))

        # 重复点击仍只执行一次
        code, out = self._signed_post(good, CFG_KEY)
        self.assertIn("已经处理", out["toast"]["content"])
        self.assertEqual(len(calls), 1)

    def test_direct_dispatch_whitelist_empty_or_other_denied_and_owner_allowed(self):
        act = self._act("direct")
        calls = self._register(act)
        payload = _v2(act)
        out = fc.dispatch_action(payload, allowed_open_ids=[])
        self.assertEqual(out["toast"]["type"], "error")
        self.assertEqual(out.get("code"), 503)
        self.assertEqual(calls, [])
        out = fc.dispatch_action(payload, allowed_open_ids=["ou_other"])
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(calls, [])
        out = fc.dispatch_action(payload, allowed_open_ids=[OWNER, "  ", None])
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)


class TestV2EnvelopeAndLegacyFailClosed(_Base):
    def test_legacy_v1_callback_fails_closed_with_explicit_not_implemented(self):
        act = self._act("legacy")
        calls = self._register(act)
        tok = "tok-legacy-1"
        fc._put_token(tok, chat="oc_legacy", kind="sec")
        body = _v1(act, token=VT, value={"tok": tok})
        raw = _raw(body)
        # 旧版即使顶层 token 恰好等于 verify_token、或请求带合法新版签名、
        # 或未配置认证，都不进入验签/dispatch，而是明确报旧版兼容未实现。
        for cfg, headers in ((CFG_VT, {}), (CFG_KEY, _signed(raw)), ({}, {})):
            code, out = self._post(raw, headers, cfg)
            self.assertEqual(code, 200)
            self.assertEqual(out["toast"]["type"], "error")
            self.assertEqual(out.get("code"), 501)
            self.assertIn("旧版卡片回调兼容未实现", out["toast"]["content"])
            self.assertIn("legacy card.action.trigger_v1", out.get("msg", ""))
            self.assertEqual(calls, [])
            self.assertFalse(fc._get_token(tok).get("used"))
            self.assertIn("legacy card callback rejected", self.last_err)

    def test_old_v1_top_level_token_never_authenticates(self):
        act = self._act("v1-top-token")
        calls = self._register(act)
        code, out = self._post(_raw(_v1(act, token=VT)), {}, CFG_VT)
        self.assertEqual(code, 200)
        self.assertEqual(out.get("code"), 501)
        self.assertEqual(calls, [])
        self.assertIn("兼容未实现", out["toast"]["content"])

    def test_old_sha1_signature_protocol_is_not_accepted(self):
        act = self._act("v1-sha1")
        calls = self._register(act)
        raw = _raw(_v1(act, token=VT))
        ts, nonce = "1700000000", "nonce-old"
        # 旧版文档的安全校验是 SHA-1(timestamp + nonce + Verification Token
        # + raw_body)；候选明确不实现旧协议，即使头齐全也必须 fail closed。
        sig = hashlib.sha1((ts + nonce + VT + raw.decode("utf-8"))
                           .encode("utf-8")).hexdigest()
        headers = {"X-Lark-Request-Timestamp": ts,
                   "X-Lark-Request-Nonce": nonce,
                   "X-Lark-Signature": sig}
        code, out = self._post(raw, headers,
                               dict(CFG_KEY, verify_token=VT))
        self.assertEqual(code, 200)
        self.assertEqual(out.get("code"), 501)
        self.assertEqual(calls, [])
        self.assertIn("兼容未实现", out["toast"]["content"])
        self.assertIn("legacy card callback rejected", self.last_err)

    def test_old_flat_or_value_wrapper_payloads_fail_closed(self):
        act = self._act("flat")
        calls = self._register(act)
        tok = "tok-flat-1"
        bodies = (
            {"act": act, "open_id": OWNER, "chat_id": "oc_flat", "tok": tok},
            {"open_id": OWNER, "open_chat_id": "oc_wrap",
             "value": {"act": act}},
            {"action": {"value": {"act": act}},
             "open_message_id": "om_legacy", "token": VT},
        )
        for body in bodies:
            code, out = self._signed_post(body, CFG_KEY)
            self.assertEqual(code, 200)
            self.assertEqual(out["toast"]["type"], "error")
            self.assertEqual(out.get("code"), 501)
            self.assertIn("兼容未实现", out["toast"]["content"])
            self.assertEqual(calls, [])
            self.assertIn("legacy card callback rejected", self.last_err)

    def test_non_v2_envelope_rejected_even_with_valid_signature(self):
        act = self._act("envelope")
        calls = self._register(act)
        self.assertTrue(fc._is_v2_card_callback(_v2(act, token=VT)))

        minimal = {"action": {"value": {"act": act}}}
        no_schema = _v2(act)
        no_schema.pop("schema")
        wrong_schema = _v2(act)
        wrong_schema["schema"] = "1.0"
        wrong_type = _v2(act)
        wrong_type["header"]["event_type"] = "im.message.receive_v1"
        no_header = _v2(act)
        no_header.pop("header")
        no_event = _v2(act)
        no_event.pop("event")
        no_action = _v2(act)
        no_action["event"].pop("action")

        for body in (minimal, no_schema, wrong_schema, wrong_type,
                     no_header, no_event, no_action):
            self.assertFalse(fc._is_v2_card_callback(body))
            code, out = self._signed_post(body, CFG_KEY)
            self.assertEqual(code, 200)
            self.assertEqual(out["toast"]["type"], "error")
            self.assertEqual(out.get("code"), 501)
            self.assertIn("仅接受新版 schema 2.0", out["toast"]["content"])
            self.assertEqual(calls, [])
            self.assertIn("unsupported callback envelope", self.last_err)

    def test_official_v2_operator_id_variant_allowed(self):
        act = self._act("opid")
        calls = self._register(act)
        # 官方 v2 信封 + operator_id.open_id 防御性变体；仍受白名单与认证约束。
        body = _v2(act, chat="oc_opid", token=VT)
        body["event"]["operator"] = {"operator_id": {"open_id": OWNER}}
        code, out = self._post(_raw(body), {}, CFG_VT)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], OWNER)
        self.assertEqual(calls[0]["_chat"], "oc_opid")


class TestV2ResponseFormat(_Base):
    """新版回调响应结构：card 必须包成 {"type":"raw","data":...}，不能是旧版裸卡。"""

    def test_resp_card_uses_official_raw_wrapper(self):
        raw_card = fc._done_card("已回执", ["只读确认"])
        out = fc._resp("已收到", card=raw_card)
        self.assertEqual(out["toast"], {"type": "success", "content": "已收到"})
        self.assertEqual(out["card"], {"type": "raw", "data": raw_card})
        # 不是旧版的裸卡片响应：card 内不应直接出现 header/elements。
        self.assertNotIn("elements", out["card"])
        self.assertNotIn("header", out["card"])

    def test_signed_v2_callback_wraps_raw_card_returned_by_handler(self):
        act = self._act("rawcard")
        raw_card = fc._done_card("处理完成", ["可以继续"])

        def handler(value):
            return {"toast": {"type": "success", "content": "ok"},
                    "card": raw_card}

        fc.register(act, handler)
        code, out = self._signed_post(_v2(act, token=VT), CFG_KEY)
        self.assertEqual(code, 200)
        self.assertEqual(out["card"], {"type": "raw", "data": raw_card})
        self.assertEqual(out["card"]["type"], "raw")
        self.assertEqual(out["card"]["data"]["header"]["title"]["content"],
                         "处理完成")
        self.assertNotIn("elements", out["card"])

    def test_signed_v2_toast_only_response_stays_toast_only(self):
        act = self._act("toastonly")

        def handler(value):
            return {"toast": {"type": "success", "content": "done"}}

        fc.register(act, handler)
        code, out = self._signed_post(_v2(act, token=VT), CFG_KEY)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["content"], "done")
        self.assertNotIn("card", out)

    def test_default_alert_ack_response_is_wrapped_for_v2(self):
        # 不注册替身，直接走真实默认 handler，确认生产回执卡响应为 raw 包装。
        code, out = self._signed_post(
            _v2("alert_ack", token=VT, value={"title": "预算预警"}), CFG_KEY)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(out["card"]["type"], "raw")
        self.assertEqual(out["card"]["data"]["header"]["title"]["content"],
                         "✅ 已回执")
        self.assertIn("elements", out["card"]["data"])

    def test_official_v2_example_shape_is_accepted(self):
        # 字段取自官方 card.action.trigger 结构体示例（敏感示例值替换为测试值）。
        act = self._act("official")
        calls = self._register(act)
        body = {
            "schema": "2.0",
            "header": {
                "event_id": "f7984f25108f8137722bb63c_evt",
                "token": VT,
                "create_time": "9000000000000003",
                "event_type": "card.action.trigger",
                "tenant_key": "2df73991750_tenant",
                "app_id": "cli_a5fb0ae6a4_app",
            },
            "event": {
                "operator": {
                    "tenant_key": "2df73991750_tenant",
                    "user_id": "867_user",
                    "open_id": OWNER,
                    "union_id": "on_cad4860e7af_union",
                },
                "token": "c-295ee57216a5dc9de90fefd0_update",
                "action": {
                    "value": {"act": act, "key": "value"},
                    "tag": "button",
                    "timezone": "Asia/Shanghai",
                    "name": "Button_lvkepfu3",
                },
                "host": "im_message",
                "context": {
                    "open_message_id": "om_574d639e4a44e4dd646eaf628e2_msg",
                    "open_chat_id": "oc_e4d2605ca917e695f54f11aaf56_chat",
                },
            },
        }
        code, out = self._post(_raw(body), {}, CFG_VT)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], OWNER)
        self.assertEqual(calls[0]["_chat"],
                         "oc_e4d2605ca917e695f54f11aaf56_chat")
        self.assertEqual(calls[0]["key"], "value")


class TestHttpV2TrustedContextOnly(_Base):
    """task-13：HTTP v2 的点击人与会话只取官方事件信封，缺点击人先于 tok 拒绝。"""

    def setUp(self):
        super().setUp()
        orig_cfg = fc._cfg
        fc._cfg = lambda: self.fail("HTTP 安全回归不应读取真实配置")
        self.addCleanup(setattr, fc, "_cfg", orig_cfg)

    def _with_forged_fields(self, body, forged_open_id="ou_intruder",
                            include_root_operator=True,
                            include_root_context=True):
        """在信封外塞满可伪造的 open_id / 会话字段，均不应被 HTTP v2 采用。"""
        body["open_id"] = forged_open_id
        body["chat_id"] = "oc_top_decoy"
        body["open_chat_id"] = "oc_top_decoy"
        if include_root_operator:
            body["operator"] = {
                "open_id": forged_open_id,
                "operator_id": {"open_id": forged_open_id},
            }
        else:
            body.pop("operator", None)
        if include_root_context:
            body["context"] = {"open_chat_id": "oc_root_ctx_decoy"}
        else:
            body.pop("context", None)
        body["message"] = {"chat_id": "oc_top_msg_decoy"}
        body["value"] = {"act": body["event"]["action"]["value"]["act"],
                         "_open_id": forged_open_id,
                         "_chat": "oc_top_val_decoy"}
        ev = body["event"]
        ev["open_id"] = forged_open_id
        ev["chat_id"] = "oc_event_decoy"
        ev["open_chat_id"] = "oc_event_decoy"
        ev["message"] = {"chat_id": "oc_event_msg_decoy"}
        val = ev["action"]["value"]
        val["_open_id"] = forged_open_id
        val["_chat"] = "oc_value_decoy"
        return body

    def test_valid_v2_ignores_top_level_root_and_value_context_decoys(self):
        act = self._act("strict-ok")
        calls = self._register(act)
        tok = "tok-strict-ok"
        fc._put_token(tok, chat="oc_official", kind="sec")
        body = _v2(act, chat="oc_official", value={"tok": tok})
        body = self._with_forged_fields(body)
        code, out = self._signed_post(body, CFG_KEY)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], OWNER)
        self.assertEqual(calls[0]["_chat"], "oc_official")
        self.assertTrue(fc._get_token(tok).get("used"))

    def test_official_operator_id_variant_ignores_root_and_top_level_decoys(self):
        act = self._act("strict-opid")
        calls = self._register(act)
        body = _v2(act, operator=None, chat="oc_opid", token=VT)
        body["event"]["operator"] = {"user_id": "u_only",
                                     "operator_id": {"open_id": OWNER}}
        body = self._with_forged_fields(body)
        code, out = self._post(_raw(body), {}, CFG_VT)
        self.assertEqual(code, 200)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], OWNER)
        self.assertEqual(calls[0]["_chat"], "oc_opid")

    def test_missing_or_empty_operator_open_id_denied_without_burning_token(self):
        act = self._act("no-op")
        calls = self._register(act)
        # 伪造字段的值故意设为白名单本人 OWNER：旧实现会通过顶层 / event 根
        # 的 open_id 或根 operator 认成本人；修复后必须一律不认。
        variants = (
            ("missing_with_root_operator", None, True, True),
            ("missing_top_level_open_id", None, False, True),
            ("missing_event_root_open_id", None, False, False),
            ("empty_operator", {}, True, True),
            ("user_id_only", {"user_id": "u_only"}, True, True),
            ("operator_id_without_open_id",
             {"operator_id": {"user_id": "u_only"}}, True, True),
            ("empty_open_id", {"operator_id": {"open_id": ""}}, True, True),
        )
        for mode in ("signed", "verify_token"):
            for name, operator, root_op, top_open_id in variants:
                tok = "tok-no-op-%s-%s" % (mode, name)
                fc._put_token(tok, chat="oc_ctx", kind="sec")
                body = _v2(act, operator=None, chat="oc_ctx", token=VT,
                           value={"tok": tok})
                if operator is not None:
                    body["event"]["operator"] = operator
                body = self._with_forged_fields(
                    body, forged_open_id=OWNER,
                    include_root_operator=root_op)
                if not top_open_id:
                    body.pop("open_id", None)
                if mode == "signed":
                    code, out = self._signed_post(body, CFG_KEY)
                else:
                    code, out = self._post(_raw(body), {}, CFG_VT)
                self.assertEqual(code, 200, (mode, name))
                self.assertEqual(out["toast"]["type"], "error", (mode, name))
                self.assertEqual(out.get("code"), 403, (mode, name))
                self.assertIn("无权", out["toast"]["content"], (mode, name))
                self.assertEqual(out.get("msg"),
                                 "missing v2 operator open_id", (mode, name))
                self.assertEqual(calls, [], (mode, name))
                self.assertFalse(fc._get_token(tok).get("used"),
                                 (mode, name))
                self.assertIn("v2 operator open_id missing", self.last_err,
                              (mode, name))

    def test_missing_event_context_does_not_borrow_forged_chat_or_break_dispatch(self):
        # context 缺失/为空时不强制拒绝，也不回退到任何信封外会话字段；
        # dispatch 仍按“无会话”放行（handler 可据 _open_id 走原私聊兜底）。
        cases = (
            ("missing_with_root_context", None, True),
            ("missing_without_root_context", None, False),
            ("empty", {}, True),
        )
        for label, ctx, root_ctx in cases:
            act = self._act("noctx-%s" % label)
            calls = self._register(act)
            tok = "tok-noctx-%s" % label
            fc._put_token(tok, chat="oc_ctx", kind="sec")
            body = _v2(act, chat=None, value={"tok": tok})
            if ctx is not None:
                body["event"]["context"] = ctx
            body = self._with_forged_fields(
                body, include_root_context=root_ctx)
            code, out = self._signed_post(body, CFG_KEY)
            self.assertEqual(code, 200)
            self.assertEqual(out["toast"]["type"], "success")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["_open_id"], OWNER)
            self.assertNotIn("_chat", calls[0], label)
            self.assertTrue(fc._get_token(tok).get("used"))

    def test_inprocess_dispatch_keeps_legacy_fallback_and_direct_strict_option(self):
        # 进程内历史调用（不传 strict_v2、不带白名单）仍兼容旧扁平字段。
        act = self._act("legacy")
        calls = self._register(act)
        payload = {"open_id": "ou_legacy", "chat_id": "oc_legacy",
                   "action": {"tag": "button", "value": {"act": act}}}
        out = fc.dispatch_action(payload)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["_open_id"], "ou_legacy")
        self.assertEqual(calls[0]["_chat"], "oc_legacy")

        # 直接调用同样可显式启用 HTTP 新版权威提取：缺 operator 时顶层 open_id 无效。
        forged = self._with_forged_fields(
            _v2(act, operator=None), forged_open_id=OWNER)
        out = fc.dispatch_action(forged, allowed_open_ids=[OWNER],
                                 strict_v2=True)
        self.assertEqual(out.get("code"), 403)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
