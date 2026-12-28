# -*- coding: utf-8 -*-
"""AI 超时热修回归：ai_http 构造的本次调用超时覆盖必须能通过 ai_core 规范化。

线上现象（2026-12-29）：保存 timeout_sec=60 后，四类 AI 初读/追问仍约 30.1s
timeout。根因是 ai_http 把 cfg["timeout_sec"] 写成 float(120.0)，而
ai_core._merge_identity 只接受 int 的 timeout_sec，float 被忽略后回退
DEFAULT_TIMEOUT_SEC=30。本文件覆盖三条构造覆盖的路径：

  * _run_ai（六爻/奇门/plan 初读）
  * _run_followup（plan/account 追问）
  * _run_divination_followup（R17 六爻/奇门追问）

全部离线：mock ai_core.invoke_model 捕获经 ai_http 覆盖后的请求配置，
再用真实的 ai_core._normalize_call_config 计算实际 socket 超时，不访问真实模型。
运行：python3 qc_board/tests/test_ai_timeout_hotfix.py -v
"""
import os
import sys
import unittest
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO = os.path.dirname(os.path.dirname(_HERE))
_BOARD = os.path.join(_REPO, "qc_board")
for _p in (_REPO, _BOARD):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    from qc_board.tests import test_ai_http as T
except Exception:  # 兼容直接运行单文件
    import test_ai_http as T

import ai_core  # noqa: E402

QUESTIONS = {"liuyao": "今天适合上新品吗？", "qimen": "今天财运如何"}
GOOD_Q = "这份解读里最需要先核实什么？"
GOOD_REPLY = (
    "仅凭本次既有盘面和已校验初读，能确认的是先把待核实的事项逐条写下来，再与相关方核对；"
    "更具体的结论无法确认，也不会自动执行任何投放或业务动作。"
)
PLAN_REPLY = (
    "当前快照里计划净 ROI 为 2.40，不低于目标 2.00；"
    "建议先复核出价与素材表现，再决定下一步。"
)
ACCOUNT_REPLY = (
    "当前快照里能看到的信息有限，建议先复核消耗与成交表现，再决定下一步。"
)


class TimeoutOverrideHotfixHttpTest(T._HttpBase):
    """保存 timeout_sec=60 时，三条路径到达 socket 的真实超时都应是 120s。"""

    def setUp(self):
        super().setUp()
        self._configure(
            enabled=("plan", "account", "liuyao", "qimen"),
            extra={"timeout_sec": 60, "max_output_tokens": 2048},
        )
        saved = self._settings_get(self.primary)["settings"]
        self.assertEqual(saved["timeout_sec"], 60)
        self.assertEqual(saved["max_output_tokens"], 2048)

    def _assert_timeout_reaches_120(self, calls, label):
        self.assertTrue(calls, label)
        for call in calls:
            cfg = call["config"]
            # 必须是 int：_merge_identity 对 float 会静默回退默认 30s。
            self.assertIs(type(cfg.get("timeout_sec")), int, "%s: %r" % (label, cfg.get("timeout_sec")))
            self.assertEqual(cfg.get("timeout_sec"), 120, label)
            merged, max_tokens, timeout = ai_core._normalize_call_config(cfg, None, None)
            self.assertEqual(merged.get("timeout_sec"), 120, label)
            self.assertEqual(timeout, 120.0, label)
            self.assertEqual(max_tokens, ai_core.MAX_OUTPUT_TOKENS, label)

    def _assert_saved_settings_untouched(self):
        saved = self._settings_get(self.primary)["settings"]
        self.assertEqual(saved["timeout_sec"], 60)
        self.assertEqual(saved["max_output_tokens"], 2048)

    def _create_divination(self, kind):
        r = self._post("/api/divination/" + kind, {"question": QUESTIONS[kind]},
                       cookie=self.primary)
        return self._ok(r)["record"]

    def _create_plan(self):
        with mock.patch.object(ai_core, "invoke_model", side_effect=self._fake_invoke()):
            j = self._ok(self._interpret(
                {"module": "plan", "target": {"adv": T.ADV, "ad_id": T.PLAN_ID}}))
        self.assertEqual(j["ai_status"], "ok")
        return j["record"]

    def _create_account(self):
        import ai_diagnose
        try:
            from qc_board.tests import test_ai_r12_backend as R12
        except Exception:  # 兼容直接运行单文件
            import test_ai_r12_backend as R12
        fake = mock.MagicMock()
        fake.screen.return_value = R12._screen()
        body = {"module": "account", "target": {
            "adv": T.ADV, "room_id": R12.ROOM_ID, "day": R12.ROOM_DAY}}
        with mock.patch.object(ai_diagnose, "_get_live_room", return_value=fake), \
                mock.patch.object(ai_core, "invoke_model", side_effect=self._fake_invoke()):
            j = self._ok(self._interpret(body))
        self.assertEqual(j["ai_status"], "ok", j.get("ai", {}).get("message"))
        return j["record"]

    # ---- _run_ai（初读） -------------------------------------------------- #
    def test_run_ai_divination_timeout_override_normalizes_to_120(self):
        for kind in ("liuyao", "qimen"):
            with self.subTest(kind=kind):
                rec = self._create_divination(kind)
                calls = []
                text = T._kit_good_text(rec)
                with mock.patch.object(
                    ai_core, "invoke_model",
                    side_effect=self._fake_invoke(calls=calls, text=text),
                ):
                    j = self._ok(self._interpret(
                        {"module": kind, "artifact_id": rec["id"]}))
                self.assertEqual(j["ai_status"], "ok", j.get("ai", {}).get("message"))
                self.assertEqual(len(calls), 1)
                self._assert_timeout_reaches_120(calls, "run_ai:" + kind)
        self._assert_saved_settings_untouched()

    def test_run_ai_plan_timeout_override_normalizes_to_120(self):
        calls = []
        with mock.patch.object(
            ai_core, "invoke_model",
            side_effect=self._fake_invoke(calls=calls),
        ):
            j = self._ok(self._interpret(
                {"module": "plan", "target": {"adv": T.ADV, "ad_id": T.PLAN_ID}}))
        self.assertEqual(j["ai_status"], "ok", j.get("ai", {}).get("message"))
        self.assertEqual(len(calls), 1)
        self._assert_timeout_reaches_120(calls, "run_ai:plan")
        self._assert_saved_settings_untouched()

    # ---- _run_followup（plan/account 追问） ------------------------------- #
    def test_run_followup_plan_and_account_timeout_override_normalizes_to_120(self):
        cases = (
            ("plan", self._create_plan, PLAN_REPLY, "这个计划的净 ROI 是怎么来的？"),
            ("account", self._create_account, ACCOUNT_REPLY, "接下来先复核什么？"),
        )
        for kind, factory, reply, question in cases:
            with self.subTest(kind=kind):
                rec = factory()
                calls = []
                with mock.patch.object(
                    ai_core, "invoke_model",
                    side_effect=self._fake_invoke(calls=calls, text=reply),
                ):
                    j = self._ok(self._post(
                        "/api/ai/followup",
                        {"record_id": rec["id"], "message": question},
                        cookie=self.primary,
                    ))
                self.assertEqual(j["reply"], reply)
                self.assertEqual(len(calls), 1)
                self._assert_timeout_reaches_120(calls, "followup:" + kind)
        self._assert_saved_settings_untouched()

    # ---- _run_divination_followup（R17 六爻/奇门追问） -------------------- #
    def test_run_divination_followup_timeout_override_normalizes_to_120(self):
        for kind in ("liuyao", "qimen"):
            with self.subTest(kind=kind):
                rec = self._create_divination(kind)
                with mock.patch.object(
                    ai_core, "invoke_model",
                    side_effect=self._fake_invoke(text=T._kit_good_text(rec)),
                ):
                    j = self._ok(self._interpret(
                        {"module": kind, "artifact_id": rec["id"]}))
                self.assertEqual(j["ai_status"], "ok", j.get("ai", {}).get("message"))
                calls = []
                with mock.patch.object(
                    ai_core, "invoke_model",
                    side_effect=self._fake_invoke(calls=calls, text=GOOD_REPLY),
                ):
                    j = self._ok(self._post(
                        "/api/ai/followup",
                        {"record_id": rec["id"], "message": GOOD_Q},
                        cookie=self.primary,
                    ))
                self.assertEqual(j["reply"], GOOD_REPLY)
                self.assertEqual(len(calls), 1)
                self._assert_timeout_reaches_120(calls, "r17_followup:" + kind)
        self._assert_saved_settings_untouched()


if __name__ == "__main__":
    unittest.main(verbosity=2)
