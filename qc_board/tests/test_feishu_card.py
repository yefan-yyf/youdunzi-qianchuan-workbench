#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""飞书卡片层回归（qc_board/feishu_card.py）。

覆盖：
  · status 卡：config/header/elements 结构、红绿染色、千分位
  · plan 卡：三个按钮 value 带 act/ad_id/acct
  · plan 列表卡、confirm 卡双按钮、report/alert 卡可独立渲染
  · dispatch_action：正常分发、未知 action、同 tok 幂等
  · X-Lark-Signature 校验通过/失败、challenge、签名失败不执行
  · send_card 缺 receive_id 时不抛异常

运行：
    cd qc_board && python3 -m unittest discover -s tests -p 'test_feishu_card.py' -v
"""
import json
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(_HERE))   # qc_board/

import feishu_card as fc  # noqa: E402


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

    # ---------- 小工具 ----------
    @staticmethod
    def status_data():
        return {
            "day": "2026-12-07", "updated": "17:20:31", "src": "api",
            "accounts": [
                {"short": "账户B", "roi": 2.31, "net_roi": 2.05,
                 "cost": 3820.5, "gmv": 8835, "warn": 1.8,
                 "bal": {"value": 12600, "date": "12-07"}},
                {"short": "账户E", "roi": 1.42, "net_roi": 1.2,
                 "cost": 1560.8, "gmv": 2216, "warn": 1.8, "bal": None},
            ],
            "total": {"cost": 5381.3, "gmv": 11051, "net_gmv": 9000,
                      "roi": 2.05, "net_roi": 1.67},
            "errors": ["账户 B 快照过期"],
        }

    @staticmethod
    def plan_detail():
        return {
            "acct": "账户B", "ad_id": "9000000000000001",
            "name": "12-02_达人甲_v1", "target": 1.9, "roi": 2.05,
            "budget": 2500, "cost": 1800, "gmv": 3690, "status": "ENABLE",
            "live_ok": True, "snapshot_at": "12-07 17:00",
        }

    @staticmethod
    def buttons(card):
        out = []
        for el in card.get("elements") or []:
            if el.get("tag") == "action":
                out.extend(el.get("actions") or [])
        return out


class TestCardStructure(_Base):
    def test_status_card_structure_and_colors(self):
        card = fc.build_status_card(self.status_data())
        self.assertEqual(card["header"]["template"], "blue")
        self.assertTrue(card["config"]["wide_screen_mode"])
        self.assertIn("2026-12-07", card["header"]["title"]["content"])
        blob = json.dumps(card, ensure_ascii=False)
        # 达标绿、低于目标红
        self.assertIn("color='green'", blob)
        self.assertIn("color='red'", blob)
        # 千分位
        self.assertIn("3,820", blob)
        self.assertIn("12,600", blob)
        # 结构合法：每个元素都有 tag
        for el in card["elements"]:
            self.assertIn("tag", el)

    def test_plan_card_buttons_value(self):
        card = fc.build_plan_card(self.plan_detail())
        btns = self.buttons(card)
        self.assertEqual([b["value"]["act"] for b in btns],
                         ["refresh", "pause", "budget_menu", "roi_menu"])
        for b in btns:
            self.assertEqual(b["value"]["ad_id"], "9000000000000001")
            self.assertEqual(b["value"]["acct"], "账户B")
        blob = json.dumps(card, ensure_ascii=False)
        self.assertIn("目标", blob)
        self.assertIn("█", blob)      # 进度条
        self.assertIn("2.05", blob)
        # 进度条要排在「今日成交」之后、按钮之前（用户要求）
        texts = [json.dumps(el, ensure_ascii=False) for el in card["elements"]]
        i_deal = next(i for i, t in enumerate(texts) if "今日成交" in t)
        i_bar = next(i for i, t in enumerate(texts) if "消耗进度" in t)
        i_act = next(i for i, t in enumerate(texts) if '"action"' in t)
        self.assertTrue(i_deal < i_bar < i_act, (i_deal, i_bar, i_act))

    def test_plan_list_card_renders(self):
        rows = [
            {"id": "9000000000000001", "name": "12-02_达人甲_v1",
             "raw": "12-02_达人甲_v1", "budget": 2500, "opt": "ENABLE"},
            {"id": "9000000000000002", "name": "12-03_停投",
             "raw": "12-03_停投", "budget": 800, "opt": "DISABLE"},
        ]
        live = {"9000000000000001": {"cost": 1800, "gmv": 3690, "roi": 2.05}}
        card = fc.build_plan_list_card("账户B", rows, live=live, live_ok=True)
        blob = json.dumps(card, ensure_ascii=False)
        self.assertIn("计划** 2 个", blob)
        self.assertIn("投放中", blob)
        self.assertIn("已暂停", blob)
        self.assertIn("2.05", blob)

    def test_confirm_card_has_two_buttons_and_token(self):
        card = fc.build_confirm_card("暂停 1 条\n· 300001",
                                     {"tok": "tok123", "chat": "oc_x"})
        btns = self.buttons(card)
        self.assertEqual([b["value"]["act"] for b in btns], ["confirm", "cancel"])
        self.assertTrue(all(b["value"]["tok"] == "tok123" for b in btns))
        rec = fc._get_token("tok123")
        self.assertEqual(rec.get("chat"), "oc_x")
        self.assertEqual(card["header"]["template"], "orange")

    def test_report_card_alerts_shape(self):
        payload = {
            "kind": "day", "title": "📊 千川日报 · 12-07 周日",
            "date": {"start": "2026-12-07", "end": "2026-12-07", "days": 1},
            "accounts": [{
                "short": "账户A", "cost": 123.4, "cost_pct": 23.4,
                "gmv": 200.0, "gmv_pct": 11.1, "net_roi": 1.54,
                "net_roi_delta": -0.16, "roi": 1.62, "warn": 1.8,
                "balance": 4200.0, "balance_label": "共享钱包估算",
                "top3": [{"name": "达人02", "cost": 525.0, "roi": 2.2}],
                "anomaly": "ROI 1.54 低于目标 1.80",
            }],
            "total": {"cost": 123.4, "cost_pct": 23.4, "net_gmv": 190.0,
                      "net_pct": 11.8, "net_roi": 1.54, "roi": 1.62},
            "errors": ["账户B 403"], "anomalies": ["示例账户E ROI 偏低"],
            "auth": "授权续期：正常", "footer": "口径：净成交÷消耗",
        }
        card = fc.build_report_card(payload)
        blob = json.dumps(card, ensure_ascii=False)
        self.assertIn("2026-12-07", blob)
        self.assertIn("账户A", blob)
        self.assertIn("+23.4%", blob)
        self.assertIn("共享钱包估算", blob)
        self.assertIn("账户B 403", blob)
        self.assertIn("授权续期", blob)
        self.assertTrue(self.buttons(card) == [])

    def test_alert_card_alerts_agent_shape(self):
        alerts = [{
            "level": "P1", "type": "空烧", "acct": "账户A",
            "acct_adv": "1829", "ad_id": "123", "plan": "达人02",
            "text": "消耗 80 无成交", "hint": "先降价或暂停",
            "actions": [{"label": "暂停", "act": "pause", "ad_id": "123"}],
        }, {
            "level": "P0", "type": "余额低", "acct": "示例账户E",
            "text": "余额 120，预计 3 小时跑完",
        }]
        card = fc.build_alert_card(alerts)
        blob = json.dumps(card, ensure_ascii=False)
        self.assertEqual(card["header"]["template"], "red")
        self.assertIn("空烧 · 账户A", blob)
        self.assertIn("计划：达人02", blob)
        self.assertIn("建议：先降价或暂停", blob)
        btns = self.buttons(card)
        acts = [b["value"]["act"] for b in btns]
        self.assertIn("pause", acts)
        self.assertEqual(acts.count("alert_ack"), 2)
        # 单条 dict 也要能渲染
        one = fc.build_alert_card(alerts[0])
        self.assertIn("消耗 80 无成交",
                      json.dumps(one, ensure_ascii=False))


class TestDispatch(_Base):
    def test_unknown_action_returns_error_toast(self):
        out = fc.dispatch_action({"action": {"value": {"act": "no_such_act"}}})
        self.assertEqual(out["toast"]["type"], "error")
        self.assertIn("no_such_act", out["toast"]["content"])

    def test_dispatch_idempotent_by_token(self):
        calls = []

        def handler(value):
            calls.append(value)
            return {"toast": {"type": "success", "content": "done"}}

        fc.register("unit_noop", handler)
        payload = {"action": {"value": {"act": "unit_noop", "tok": "same-tok"}}}
        first = fc.dispatch_action(payload)
        second = fc.dispatch_action(payload)
        self.assertEqual(first["toast"]["type"], "success")
        self.assertEqual(second["toast"]["type"], "success")
        self.assertIn("已经处理", second["toast"]["content"])
        self.assertEqual(len(calls), 1)

    def test_dispatch_v2_envelope_and_context(self):
        seen = {}

        def handler(value):
            seen.update(value)
            return "ok"

        fc.register("unit_ctx", handler)
        payload = {"schema": "2.0", "event": {
            "operator": {"open_id": "ou_1"},
            "context": {"open_chat_id": "oc_1"},
            "action": {"value": {"act": "unit_ctx", "x": 1}},
        }}
        out = fc.dispatch_action(payload)
        self.assertEqual(out["toast"]["type"], "success")
        self.assertEqual(seen.get("_open_id"), "ou_1")
        self.assertEqual(seen.get("_chat"), "oc_1")


class TestSignature(_Base):
    KEY = "test-encrypt-key"

    def _headers(self, ts="1700000000", nonce="abc", body=b'{"a":1}',
                 sig=None):
        return {
            "X-Lark-Request-Timestamp": ts,
            "X-Lark-Request-Nonce": nonce,
            "X-Lark-Signature": sig or fc.sign(ts, nonce, self.KEY, body),
        }

    def test_signature_pass_and_fail(self):
        body = b'{"a":1}'
        good = self._headers(body=body)
        self.assertTrue(fc.verify_signature(
            good["X-Lark-Request-Timestamp"], "abc", self.KEY, body,
            good["X-Lark-Signature"]))
        self.assertFalse(fc.verify_signature(
            "1700000000", "abc", self.KEY, body, "deadbeef"))
        self.assertFalse(fc.verify_signature("", "abc", self.KEY, body,
                                             good["X-Lark-Signature"]))
        # 未配置 encrypt_key 时跳过校验
        self.assertTrue(fc.verify_signature("", "", "", body, ""))

    def test_handle_callback_challenge(self):
        body = b'{"type":"url_verification","challenge":"c-1"}'
        code, payload = fc.handle_callback(
            body, self._headers(body=body), cfg={"encrypt_key": self.KEY})
        self.assertEqual(code, 200)
        self.assertEqual(payload.get("challenge"), "c-1")

    def test_handle_callback_bad_signature_does_not_dispatch(self):
        called = []

        def handler(value):
            called.append(value)
            return None

        fc.register("should_not_run", handler)
        body = json.dumps({"action": {"value": {"act": "should_not_run"}}}).encode()
        hdrs = self._headers(body=body, sig="bad")
        code, payload = fc.handle_callback(
            body, hdrs, cfg={"encrypt_key": self.KEY})
        self.assertEqual(code, 200)
        self.assertEqual(payload["toast"]["type"], "error")
        self.assertEqual(payload.get("code"), 403)
        self.assertEqual(called, [])

    def test_send_card_without_receive_id(self):
        out = fc.send_card("", {"config": {}, "elements": []})
        self.assertNotEqual(out.get("code"), 0)


if __name__ == "__main__":
    unittest.main()
