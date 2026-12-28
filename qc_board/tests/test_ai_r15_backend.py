# -*- coding: utf-8 -*-
"""R15 后端回归：结论前置、计划 enrich 事实、数术 kit 交接包、19 位计划 ID。

覆盖合同 A 线：
  · plan/account 的 prompt 要求明确结论/倾向（不编造、不绝对化）；R16 起本地规则
    叙事生成器已移除，校验测试改用 tests/ai_narrative_fixtures.py 的静态合法 JSON；
  · diagnose_plan(enrich=True) 单日/多日确实带入分时、素材、出价、预算事实，
    缺数据时 limitations 如实说明，不再出现“本版 AI 只基于当前看板数据…”旧限制；
  · 六爻/奇门 AI 使用 divination_kit 交接包 prompt/校验/本地摘要，narrative 为
    {summary, tips, strengths, cautions, source}，【核心判断】缺失/越权/百分比/
    日期/联系方式/承诺词仍被拒收，不削弱安全断言；
  · 19 位 ad_id 以字符串请求可精确命中计划缓存与直播日报回退，被 JS Number 舍入
    后的数字不会误命中，也不会别名到相邻计划。

运行：python3 qc_board/tests/test_ai_r15_backend.py -v
"""
import json
import os
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(BOARD_ROOT)
for _p in (REPO_ROOT, BOARD_ROOT, HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ai_core  # noqa: E402
import ai_narrative_fixtures as F  # noqa: E402
import ai_diagnose  # noqa: E402
import board  # noqa: E402
import divination_kit_adapter as kit_adapter  # noqa: E402
from divination_kit import ai as kit_ai  # noqa: E402

try:
    from qc_board.tests import test_ai_http as T
except Exception:  # pragma: no cover - 兼容直接运行单文件
    import test_ai_http as T

ADV = T.ADV
PLAN_ID = T.PLAN_ID
# 19 位计划 ID（超过 JS Number 的 2^53 安全整数范围）。
BIG_PLAN_ID = 9000000000000000001
# 浏览器 Number(BIG_PLAN_ID) / JSON.stringify 后的典型舍入值。
BIG_PLAN_ROUNDED = 9000000000000000002

HOURS = {
    "ok": True,
    "hours": [
        {"h": 9, "cost": 100.0, "net_gmv": 50.0, "net_roi": 0.5},
        {"h": 10, "cost": 200.0, "net_gmv": 20.0, "net_roi": 0.1},
    ],
}
MATS = {
    "ok": True,
    "materials": [
        {"name": "素材一", "stats": {"cost": 300.0, "gmv": 400.0, "net_gmv": 350.0, "net_roi": 1.2}},
        {"name": "素材二", "stats": {"cost": 200.0, "gmv": 100.0, "net_gmv": 80.0, "net_roi": 0.4}},
        {"name": "素材三", "stats": {"cost": 100.0, "gmv": 50.0, "net_gmv": 30.0, "net_roi": 0.3}},
    ],
}
OLD_LIMIT_PHRASE = "本版 AI 只基于当前看板数据"


def _plan_data(bid=12.5, budget=True):
    data = T._data()
    kw = {}
    if bid is not None:
        kw["bid"] = bid
    if budget:
        kw["budget"] = {"mode": "day", "value": 1000.0}
    data["plans"] = [T._plan(**kw)]
    return data


def _video_stub(materials):
    return mock.MagicMock(materials=mock.MagicMock(return_value=materials))


def _fact_map(artifact):
    return {f["key"]: f["display"] for f in artifact["canonical"]["facts"]}


def _user_payload(artifact):
    msgs = ai_diagnose.build_messages(artifact)
    return json.loads(msgs[1]["content"])


class PlanEnrichFactsTest(unittest.TestCase):
    """直接对 diagnose_plan(enrich=True) 取证：事实、限制、结论与校验。"""

    def _art(self, data, hourly=None, materials=None, enrich=True):
        with mock.patch.object(board, "plan_hourly",
                               return_value=hourly if hourly is not None else {"ok": False}), \
                mock.patch.object(ai_diagnose, "_get_video",
                                  return_value=_video_stub(materials if materials is not None else {"ok": False})):
            return ai_diagnose.diagnose_plan(
                {"uid": "u_r15_test", "scope": None}, ADV, PLAN_ID, data=data, enrich=enrich)

    def test_single_day_enrich_has_hourly_material_bid_and_budget_facts(self):
        art = self._art(_plan_data(), hourly=HOURS, materials=MATS)
        c = art["canonical"]
        fmap = _fact_map(art)
        self.assertEqual(fmap.get("bid"), "出价 12.50 元")
        self.assertEqual(fmap.get("hourly_count"), "2 个小时有消耗")
        self.assertEqual(fmap.get("hourly_peak"), "10:00 消耗 ¥200.00")
        self.assertEqual(fmap.get("mat_count"), "3 条")
        self.assertEqual(fmap.get("mat_share"), "素材一占素材总消耗的 50.0%，素材总数 3 条")
        self.assertEqual(fmap.get("budget_pct"), "50.0%")
        self.assertIn("plan_hourly_low", [f["rule"] for f in c["findings"]])
        self.assertIn("plan_mat_low_roi", [f["rule"] for f in c["findings"]])
        self.assertEqual(c["limitations"], [], "数据齐全时不应有旧限制或占位限制")
        # prompt 里也必须带上这些事实（证明模型确实看到了新事实，不是页面旧文案）
        payload = _user_payload(art)
        pfacts = {f["label"]: f["display"] for f in payload["facts"]}
        self.assertEqual(pfacts.get("计划出价"), "出价 12.50 元")
        pblob = json.dumps(payload, ensure_ascii=False)
        for needle in ("出价 12.50 元", "10:00 消耗 ¥200.00", "3 条", "50.0%"):
            self.assertIn(needle, pblob)
        msgs = ai_diagnose.build_messages(art)
        self.assertIn("明确诊断结论或倾向", msgs[0]["content"])
        self.assertIn("结论方向也要与 tone_label 一致", msgs[0]["content"])
        for blob in (json.dumps(art, ensure_ascii=False), pblob):
            self.assertNotIn(OLD_LIMIT_PHRASE, blob)
            self.assertNotIn("预算进度与分时数据未纳入判断", blob)
            self.assertNotIn("分时数据未纳入", blob)
        # R16：本地叙事生成器已移除；静态合法叙事 fixture 仍通过同一校验器
        ln = F.plan_narrative(art["canonical"]["tone_label"])
        raw = json.dumps({k: ln[k] for k in ("summary", "observations", "next_steps", "caveat")},
                         ensure_ascii=False)
        ok, _clean, code = ai_diagnose.validate_narrative(art, raw)
        self.assertTrue(ok, code)

    def test_multi_day_enrich_keeps_budget_limit_but_not_stale_hourly_limit(self):
        data = _plan_data()
        data["range"] = {"key": "7d", "label": "近7日", "start": "2026-12-21",
                         "end": "2026-12-27", "single": False}
        art = self._art(data, hourly=HOURS, materials=MATS)
        fmap = _fact_map(art)
        for k in ("bid", "hourly_count", "hourly_peak", "mat_count", "mat_top"):
            self.assertIn(k, fmap)
        self.assertNotIn("budget_pct", fmap, "多日窗口不能按窗口直接算日预算消耗进度")
        self.assertEqual(art["canonical"]["limitations"],
                         ["当前为多日窗口，日预算消耗进度无法按窗口直接计算，未判断预算余量。"])
        blob = json.dumps(art, ensure_ascii=False)
        self.assertNotIn(OLD_LIMIT_PHRASE, blob)
        self.assertNotIn("预算进度与分时数据未纳入判断", blob)
        self.assertNotIn("分时数据未纳入", blob)
        ln = F.plan_narrative(art["canonical"]["tone_label"])
        raw = json.dumps({k: ln[k] for k in ("summary", "observations", "next_steps", "caveat")},
                         ensure_ascii=False)
        self.assertTrue(ai_diagnose.validate_narrative(art, raw)[0])

    def test_multi_day_enrich_false_keeps_legacy_limit_for_compatibility(self):
        data = _plan_data(budget=False, bid=None)
        data["range"] = {"key": "7d", "label": "近7日", "start": "2026-12-21",
                         "end": "2026-12-27", "single": False}
        art = self._art(data, enrich=False)
        self.assertIn("当前为多日窗口，预算进度与分时数据未纳入判断。",
                      art["canonical"]["limitations"])
        fmap = _fact_map(art)
        for k in ("bid", "hourly_count", "mat_count"):
            self.assertNotIn(k, fmap)

    def test_missing_enrich_data_is_honest_without_claiming_included(self):
        art = self._art(_plan_data(bid=None, budget=False), hourly={"ok": False},
                        materials={"ok": False})
        fmap = _fact_map(art)
        for k in ("bid", "hourly_count", "hourly_peak", "mat_count", "mat_share", "budget_pct"):
            self.assertNotIn(k, fmap)
        limits = art["canonical"]["limitations"]
        joined = "\n".join(limits)
        self.assertIn("未提供有效日预算，未判断预算余量。", joined)
        self.assertIn("未做出价层面判断", joined)
        self.assertIn("分时数据暂不可用", joined)
        self.assertIn("素材数据暂不可用", joined)
        blob = json.dumps(art, ensure_ascii=False)
        self.assertNotIn(OLD_LIMIT_PHRASE, blob)
        self.assertNotIn("分时数据未纳入", blob)
        self.assertNotIn("素材数据未纳入", blob)
        # 限制也必须进入模型 prompt，避免模型凭空补数据
        pblob = json.dumps(_user_payload(art), ensure_ascii=False)
        for needle in ("未做出价层面判断", "分时数据暂不可用", "素材数据暂不可用"):
            self.assertIn(needle, pblob)
        ln = F.plan_narrative(art["canonical"]["tone_label"])
        raw = json.dumps({k: ln[k] for k in ("summary", "observations", "next_steps", "caveat")},
                         ensure_ascii=False)
        self.assertTrue(ai_diagnose.validate_narrative(art, raw)[0])

    def test_enrich_false_default_does_not_add_new_facts_or_touch_network(self):
        data = _plan_data()
        with mock.patch.object(board, "plan_hourly") as hourly, \
                mock.patch.object(ai_diagnose, "_get_video") as video:
            art = ai_diagnose.diagnose_plan({"uid": "u_r15_test", "scope": None},
                                            ADV, PLAN_ID, data=data)
        hourly.assert_not_called()
        video.assert_not_called()
        fmap = _fact_map(art)
        for k in ("bid", "hourly_count", "mat_count"):
            self.assertNotIn(k, fmap)

    def test_local_narrative_generator_removed_from_diagnose(self):
        # R16：用户明确要求删除「本地规则结论」；生产模块不得再导出本地叙事生成器。
        for name in ("local_narrative", "_local_data", "_local_divination",
                     "_legacy_required", "_strip_ev", "_fit_text"):
            self.assertFalse(hasattr(ai_diagnose, name), name)
        self.assertNotIn("local_narrative", ai_diagnose.__all__)

    def test_conclusion_phrasings_pass_existing_guard_and_real_violations_still_fail(self):
        art = self._art(_plan_data(), hourly=HOURS, materials=MATS)
        ln = F.plan_narrative(art["canonical"]["tone_label"])

        def _raw(summary):
            return json.dumps({"summary": summary, "observations": ln["observations"],
                               "next_steps": ln["next_steps"], "caveat": ln["caveat"]},
                              ensure_ascii=False)

        good = [
            "结论：当前计划整体「偏有利」，可以继续按当前节奏推进，但不建议此时盲目加码；先核对分时与素材。",
            "结论：当前计划「偏有利」，可继续推进，但不要盲目加码，先核实低效时段。",
            "结论：当前计划整体偏有利，不建议此时暂停投放，可继续观察。",
            "结论：当前计划整体偏有利，可继续推进；但需注意部分时段偏低效（数据不足以判断）。",
        ]
        for summary in good:
            with self.subTest(summary=summary):
                ok, _clean, code = ai_diagnose.validate_narrative(art, _raw(summary))
                self.assertTrue(ok, "%s 不应被误拒（%s）" % (summary, code))
        bad = [
            ("结论：当前计划整体偏有利，保证稳赚不赔，继续加码！", "banned_phrase"),
            ("结论：当前计划整体「偏有利」，可继续推进，但需谨慎核实后再加码。", "tone_mismatch"),
            ("结论：当前计划整体「偏有利」，建议把预算提高到 12345 元。", "unsupported_claim"),
        ]
        for summary, want in bad:
            with self.subTest(summary=summary):
                ok, _clean, code = ai_diagnose.validate_narrative(art, _raw(summary))
                self.assertFalse(ok, "%s 应被拒收" % summary)
                self.assertEqual(code, want)

    def test_same_id_is_exact_for_19_digit_plan_ids(self):
        self.assertTrue(ai_diagnose._same_id(BIG_PLAN_ID, str(BIG_PLAN_ID)))
        self.assertTrue(ai_diagnose._same_id(BIG_PLAN_ID, BIG_PLAN_ID))
        self.assertTrue(ai_diagnose._same_id(str(BIG_PLAN_ID), BIG_PLAN_ID))
        self.assertTrue(ai_diagnose._same_id(" %d " % BIG_PLAN_ID, str(BIG_PLAN_ID)))
        # 关键：不能经 float 比较，否则舍入后的 ...3000 会被当作同一条计划。
        self.assertFalse(ai_diagnose._same_id(BIG_PLAN_ID, BIG_PLAN_ROUNDED))
        self.assertFalse(ai_diagnose._same_id(BIG_PLAN_ID, float(BIG_PLAN_ID)))
        self.assertFalse(ai_diagnose._same_id(str(BIG_PLAN_ID), BIG_PLAN_ROUNDED))
        self.assertFalse(ai_diagnose._same_id("", 0))
        self.assertFalse(ai_diagnose._same_id(None, BIG_PLAN_ID))


class PlanConclusionHttpTest(T._HttpBase):
    """HTTP 入口：plan prompt/事实/结论与校验；19 位 ID 与直播回退。"""

    def _plan_context(self, data):
        """同时隔离分时/素材读取，返回可直接用 with 的上下文管理器组。"""
        return (
            mock.patch.object(board, "CACHE", {"data": data, "at": time.time(), "ranges": {}}),
            mock.patch.object(board, "plan_hourly", return_value=HOURS),
            mock.patch.object(ai_diagnose, "_get_video", return_value=_video_stub(MATS)),
        )

    def test_plan_http_prompt_and_enrich_facts_have_conclusion_and_no_old_limit(self):
        self._configure(enabled=("plan",))
        calls = []
        p1, p2, p3 = self._plan_context(_plan_data())
        with p1, p2, p3, mock.patch.object(
                ai_core, "invoke_model", side_effect=self._fake_invoke(calls=calls)):
            j = self._ok(self._interpret(
                {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))
        self.assertEqual(j["ai_status"], "ok")
        ai = j["ai"]
        self.assertEqual(ai["narrative"]["source"], "ai_validated")
        self.assertTrue(ai["narrative"]["summary"].startswith("结论："))
        self.assertIn("偏有利", ai["narrative"]["summary"])
        art = j["record"]["artifact"]
        fmap = _fact_map(art)
        for k in ("bid", "hourly_count", "hourly_peak", "mat_count", "mat_share", "budget_pct"):
            self.assertIn(k, fmap)
        blob = json.dumps(j, ensure_ascii=False)
        self.assertNotIn(OLD_LIMIT_PHRASE, blob)
        self.assertNotIn("分时数据未纳入", blob)
        self.assertEqual(len(calls), 1)
        sysmsg = calls[0]["messages"][0]["content"]
        usermsg = calls[0]["messages"][1]["content"]
        self.assertIn("明确诊断结论或倾向", sysmsg)
        self.assertIn("结论方向也要与 tone_label 一致", sysmsg)
        for needle in ("出价 12.50 元", "10:00 消耗 ¥200.00", "50.0%"):
            self.assertIn(needle, usermsg)
        self.assertNotIn(OLD_LIMIT_PHRASE, usermsg)

    def test_plan_http_conclusion_wording_passes_and_violations_are_rejected(self):
        p1, p2, p3 = self._plan_context(_plan_data())
        with p1, p2, p3:
            with mock.patch.object(ai_core, "invoke_model") as inv:
                base = self._ok(self._interpret(
                    {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))
            inv.assert_not_called()
            self._configure(enabled=("plan",))
            loc = F.plan_narrative(base["record"]["artifact"]["canonical"]["tone_label"])

            def _text(summary):
                return json.dumps({"summary": summary, "observations": loc["observations"],
                                   "next_steps": loc["next_steps"], "caveat": loc["caveat"]},
                                  ensure_ascii=False)

            good = ("结论：当前计划整体「偏有利」，可以继续按当前节奏推进，但不建议此时盲目加码；先核对分时与素材。")
            with mock.patch.object(ai_core, "invoke_model",
                                   side_effect=self._fake_invoke(text=_text(good))):
                j = self._ok(self._interpret(
                    {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))
            self.assertEqual(j["ai_status"], "ok")
            self.assertEqual(j["ai"]["narrative"]["source"], "ai_validated")
            self.assertEqual(j["ai"]["narrative"]["summary"], good)

            bad = [
                ("结论：当前计划整体偏有利，保证稳赚不赔，继续加码！", "banned_phrase"),
                ("结论：当前计划整体「偏有利」，可继续推进，但需谨慎核实后再加码。", "tone_mismatch"),
                ("结论：当前计划整体「偏有利」，建议把预算提高到 12345 元。", "unsupported_claim"),
            ]
            for summary, want in bad:
                with self.subTest(summary=summary):
                    with mock.patch.object(ai_core, "invoke_model",
                                           side_effect=self._fake_invoke(text=_text(summary))):
                        j = self._ok(self._interpret(
                            {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))
                    self.assertEqual(j["ai_status"], "rejected")
                    self.assertEqual(j["ai"]["fallback_reason"], want)
                    self.assertIn(want, j["ai"]["rejection_codes"])
                    # R16：拒收即未成功，不再返回本地规则叙事
                    self.assertIsNone(j["ai"]["narrative"])
                    self.assertIn("未通过校验", j["ai"]["message"])
                    self.assertIn("未生成解读", j["ai"]["message"])
                    # 卡片/盘面展示里的“本地规则”字样可保留；AI 解读与文案不得出现旧兜底。
                    self.assertNotIn("本地规则", j["ai"]["message"])
                    self.assertNotIn("已降级", j["ai"]["message"])
                    self.assertNotIn("本地规则结论", json.dumps(j, ensure_ascii=False))
                    self.assertNotIn(summary, json.dumps(j, ensure_ascii=False))

    def test_plan_http_declared_tone_accepts_natural_caveats_and_rejects_wrong_tone(self):
        p1, p2, p3 = self._plan_context(_plan_data())
        with p1, p2, p3:
            with mock.patch.object(ai_core, "invoke_model") as inv:
                base = self._ok(self._interpret(
                    {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))
            inv.assert_not_called()
            self._configure(enabled=("plan",))
            canon = base["record"]["artifact"]["canonical"]
            tone, label = canon["tone"], canon["tone_label"]
            loc = F.plan_narrative(label)
            good_summary = (
                "结论：当前计划整体倾向为{}，可继续推进，但需谨慎核实后再加码；"
                "部分时段平稳，暂未见明显有利信号，待数据向好后再看。".format(label)
            )

            def _text(declared_tone, summary):
                body = {"summary": summary, "observations": loc["observations"],
                        "next_steps": loc["next_steps"], "caveat": loc["caveat"]}
                if declared_tone is not None:
                    body["tone"] = declared_tone
                return json.dumps(body, ensure_ascii=False)

            calls = []
            with mock.patch.object(
                    ai_core, "invoke_model",
                    side_effect=self._fake_invoke(calls=calls, text=_text(tone, good_summary))):
                j = self._ok(self._interpret(
                    {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))
            self.assertEqual(j["ai_status"], "ok")
            self.assertEqual(j["ai"]["narrative"]["source"], "ai_validated")
            self.assertEqual(j["ai"]["narrative"]["summary"], good_summary)
            # tone 只用于校验，不进入展示/存储 narrative。
            self.assertEqual(set(j["ai"]["narrative"]),
                             {"summary", "observations", "next_steps", "caveat", "source"})
            self.assertNotIn("tone", j["ai"]["narrative"])
            self.assertEqual(len(calls), 1)
            sysmsg = calls[0]["messages"][0]["content"]
            self.assertIn('"tone"', sysmsg)
            self.assertIn("tone 英文 code", sysmsg)
            self.assertIn("需谨慎核实后再加码", sysmsg)

            wrong = next(t for t in ai_diagnose.TONE_ORDER if t != tone)
            with mock.patch.object(
                    ai_core, "invoke_model",
                    side_effect=self._fake_invoke(text=_text(wrong, good_summary))):
                j = self._ok(self._interpret(
                    {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))
            self.assertEqual(j["ai_status"], "rejected")
            self.assertEqual(j["ai"]["fallback_reason"], "tone_mismatch")
            self.assertIn("tone_mismatch", j["ai"]["rejection_codes"])
            self.assertIsNone(j["ai"]["narrative"])
            self.assertIn("未生成解读", j["ai"]["message"])

            # 缺 tone 的旧 4 字段回退仍拒同一句；带正确 tone 才放行（上面已验证）。
            with mock.patch.object(
                    ai_core, "invoke_model",
                    side_effect=self._fake_invoke(text=_text(None, good_summary))):
                j = self._ok(self._interpret(
                    {"module": "plan", "target": {"adv": ADV, "ad_id": PLAN_ID}}))
            self.assertEqual(j["ai_status"], "rejected")
            self.assertEqual(j["ai"]["fallback_reason"], "tone_mismatch")
            self.assertIsNone(j["ai"]["narrative"])

    def test_plan_19_digit_string_resolves_cache_plan(self):
        data = T._data()
        data["plans"] = [T._plan(pid=BIG_PLAN_ID)]
        with mock.patch.object(board, "CACHE", {"data": data, "at": time.time(), "ranges": {}}):
            raw = '{"module":"plan","target":{"adv":%d,"ad_id":"%d"}}' % (ADV, BIG_PLAN_ID)
            j = self._ok(self._post("/api/ai/interpret", raw=raw, cookie=self.primary))
        rec = j["record"]
        self.assertEqual(rec["subject"]["adv"], ADV)
        self.assertEqual(rec["subject"]["ad_id"], BIG_PLAN_ID)
        fmap = _fact_map(rec["artifact"])
        self.assertIn("cost", fmap)
        self.assertEqual(rec["artifact"]["canonical"]["facts"][0]["key"], "window")
        self.assertNotIn(OLD_LIMIT_PHRASE, json.dumps(j, ensure_ascii=False))

    def test_plan_19_digit_json_number_and_string_stored_id_cross_resolve(self):
        # JSON 数字（Python 精确 int）能命中缓存里以字符串保存的 19 位计划 ID；
        # 反过来字符串请求也能命中以 int 保存的 ID（上一个用例）。
        data = T._data()
        data["plans"] = [T._plan(pid=str(BIG_PLAN_ID))]
        with mock.patch.object(board, "CACHE", {"data": data, "at": time.time(), "ranges": {}}):
            raw = '{"module":"plan","target":{"adv":%d,"ad_id":%d}}' % (ADV, BIG_PLAN_ID)
            j = self._ok(self._post("/api/ai/interpret", raw=raw, cookie=self.primary))
        rec = j["record"]
        self.assertEqual(rec["subject"]["ad_id"], BIG_PLAN_ID)
        self.assertIn("cost", _fact_map(rec["artifact"]))

    def test_plan_19_digit_json_number_live_fallback(self):
        data = T._data()
        data["plans"] = []
        seen = []

        def fake_live(ad_id):
            seen.append(ad_id)
            return {"adv": str(ADV),
                    "days": {"2026-12-27": {"cost": 420.0, "gmv": 900.0,
                                            "net_gmv": 1000.0}}}

        with mock.patch.object(board, "CACHE", {"data": data, "at": time.time(), "ranges": {}}), \
                mock.patch.object(board, "_live_plan_info", side_effect=fake_live):
            raw = '{"module":"plan","target":{"adv":%d,"ad_id":%d}}' % (ADV, BIG_PLAN_ID)
            j = self._ok(self._post("/api/ai/interpret", raw=raw, cookie=self.primary))
        self.assertEqual(seen, [str(BIG_PLAN_ID)])
        rec = j["record"]
        self.assertEqual(rec["subject"]["ad_id"], BIG_PLAN_ID)
        fmap = _fact_map(rec["artifact"])
        self.assertEqual(fmap.get("cost"), "¥420.00")
        self.assertIn("该直播计划不在看板计划归档中，本次使用直播日报缓存生成诊断；"
                      "预算、出价与投放开关等明细可能不完整。",
                      rec["artifact"]["canonical"]["limitations"])

    def test_plan_19_digit_rounded_number_does_not_alias_or_resolve(self):
        data = T._data()
        data["plans"] = [T._plan(pid=BIG_PLAN_ID)]
        with mock.patch.object(board, "CACHE", {"data": data, "at": time.time(), "ranges": {}}), \
                mock.patch.object(board, "_live_plan_info", return_value=None):
            raw = '{"module":"plan","target":{"adv":%d,"ad_id":%d}}' % (
                ADV, BIG_PLAN_ROUNDED)
            r = self._post("/api/ai/interpret", raw=raw, cookie=self.primary)
            self._err(r, 404, "not_found")
        # 两个不同 19 位 ID 不能被 float 折叠成同一条计划：相邻 ID 只命中自己的数据
        other = BIG_PLAN_ID + 24
        data = T._data()
        data["plans"] = [T._plan(pid=BIG_PLAN_ID, cost=111.0),
                         T._plan(pid=other, cost=222.0)]
        with mock.patch.object(board, "CACHE", {"data": data, "at": time.time(), "ranges": {}}):
            raw = '{"module":"plan","target":{"adv":%d,"ad_id":"%d"}}' % (ADV, other)
            j = self._ok(self._post("/api/ai/interpret", raw=raw, cookie=self.primary))
        fmap = _fact_map(j["record"]["artifact"])
        self.assertEqual(j["record"]["subject"]["ad_id"], other)
        self.assertEqual(fmap.get("cost"), "¥222.00")

    def test_plan_19_digit_live_fallback_from_live_daily_cache(self):
        data = T._data()
        data["plans"] = []
        seen = []

        def fake_live(ad_id):
            seen.append(ad_id)
            if ad_id != str(BIG_PLAN_ID):
                return None
            return {"adv": ADV, "days": {"2026-12-27": {"cost": 500.0, "gmv": 1000.0,
                                                        "net_gmv": 1200.0}}}

        with mock.patch.object(board, "CACHE", {"data": data, "at": time.time(), "ranges": {}}), \
                mock.patch.object(board, "_live_plan_info", side_effect=fake_live):
            # 先证明被舍入的数字在直播回退里查不到
            raw_bad = '{"module":"plan","target":{"adv":%d,"ad_id":%d}}' % (
                ADV, BIG_PLAN_ROUNDED)
            r = self._post("/api/ai/interpret", raw=raw_bad, cookie=self.primary)
            self._err(r, 404, "not_found")
            self.assertIn(str(BIG_PLAN_ROUNDED), seen)
            seen.clear()
            raw = '{"module":"plan","target":{"adv":%d,"ad_id":"%d"}}' % (ADV, BIG_PLAN_ID)
            j = self._ok(self._post("/api/ai/interpret", raw=raw, cookie=self.primary))
        self.assertEqual(seen, [str(BIG_PLAN_ID)])
        rec = j["record"]
        art = rec["artifact"]
        self.assertEqual(rec["subject"]["ad_id"], BIG_PLAN_ID)
        limits = art["canonical"]["limitations"]
        self.assertIn("该直播计划不在看板计划归档中，本次使用直播日报缓存生成诊断；"
                      "预算、出价与投放开关等明细可能不完整。", limits)
        fmap = _fact_map(art)
        self.assertEqual(fmap.get("cost"), "¥500.00")
        self.assertNotIn(OLD_LIMIT_PHRASE, json.dumps(j, ensure_ascii=False))
        self.assertNotIn("分时数据未纳入", json.dumps(j, ensure_ascii=False))


class DivinationKitHttpTest(T._HttpBase):
    """HTTP 入口：六爻/奇门改用 kit 交接包 prompt、校验与本地摘要。"""

    def test_liuyao_http_uses_kit_prompt_and_new_narrative_shape(self):
        rec = self._liuyao_record()
        self._configure(enabled=("liuyao",))
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "ok")
        self.assertEqual(ai["narrative"]["source"], "ai_validated")
        self.assertEqual(set(ai["narrative"].keys()),
                         {"summary", "tips", "strengths", "cautions", "source"})
        self.assertNotIn("observations", ai["narrative"])
        self.assertNotIn("next_steps", ai["narrative"])
        self.assertTrue(ai["narrative"]["summary"].strip())
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["module"], "liuyao")
        msgs = calls[0]["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["role"], "user")
        # 与 kit 交接包（直断模式）逐字一致：system = 直断 prompt + 模块要点；user = 脱敏盘面 JSON
        bundle = kit_adapter.kit_ai_bundle(rec, direct=True)
        self.assertEqual(msgs, bundle["messages"])
        self.assertIn("按盘面与术数逻辑直断", msgs[0]["content"])
        self.assertNotIn("不承诺或预测结果", msgs[0]["content"])
        self.assertIn("【模块解读要点】", msgs[0]["content"])
        self.assertIn("【核心判断】", msgs[0]["content"])
        self.assertNotIn("投放诊断解读员", msgs[0]["content"])
        self.assertNotIn("evidence", msgs[0]["content"].lower())
        prefix = "以下是脱敏后的盘面数据（JSON），请严格按系统要求解读并只输出约定 JSON：\n"
        self.assertTrue(msgs[1]["content"].startswith(prefix))
        payload = json.loads(msgs[1]["content"][len(prefix):])
        self.assertEqual(payload.get("module"), "liuyao")
        self.assertEqual(payload, bundle["payload"])
        for k in ("board", "local"):
            self.assertIn(k, payload)
        blob = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn(T.SECRET_KEY, blob)
        self.assertNotIn("raw_text", json.dumps(j, ensure_ascii=False))

    def test_unconfigured_liuyao_returns_failed_without_local_narrative(self):
        rec = self._liuyao_record()
        self._ok(self._settings_post({"notice_ack_version": T.NOTICE,
                                      "modules": T._modules(("liuyao",))}))
        with mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "liuyao", "artifact_id": rec["id"]}))
        inv.assert_not_called()
        # R16：未配置模型 → failed + narrative=None，不再给出任何本地规则结论
        self.assertEqual(j["ai_status"], "failed")
        ai = j["ai"]
        self.assertEqual(ai["status"], "failed")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["attempts"], 0)
        self.assertIn("未生成解读", ai["message"])
        # 奇门 0.2.0 起 artifact 带专业盘面免责声明（notes 含「本地规则引擎」）；
        # 这里断言的是 AI 侧不得出现本地规则兜底，而非整个响应体。
        ai_blob = json.dumps(ai, ensure_ascii=False)
        self.assertNotIn("本地规则", ai_blob)
        self.assertNotIn("已降级", ai_blob)
        # 历史/详情仍能读到记录与问题、盘面
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["ai_status"], "failed")
        self.assertIsNone(d["record"]["ai"]["narrative"])
        self.assertTrue(d["record"]["question"])

    def test_qimen_missing_conclusion_rejected_then_valid_new_shape_passes(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        bundle = kit_adapter.kit_ai_bundle(rec)
        good = json.loads(T._kit_good_text(rec))
        self.assertIn("【核心判断】", good["summary"])
        bad = dict(good)
        # 保留【核心判断】标题但正文为空 → kit 必须拒绝 missing-conclusion
        bad["summary"] = "【核心判断】\n\n" + good["summary"].split("\n\n", 1)[1]
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(
                                   text=json.dumps(bad, ensure_ascii=False))):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "rejected")
        ai = j["ai"]
        self.assertEqual(ai["fallback_reason"], "missing_conclusion")
        self.assertIn("missing_conclusion", ai["rejection_codes"])
        # R16：缺结论被拒收后 narrative=None，禁止本地规则兜底
        self.assertIsNone(ai["narrative"])
        self.assertIn("模型输出未通过校验", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        ai_blob = json.dumps(ai, ensure_ascii=False)
        self.assertNotIn("本地规则", ai_blob)
        self.assertNotIn("已降级", ai_blob)
        self.assertNotIn(bad["summary"], json.dumps(j, ensure_ascii=False))
        self.assertEqual(ai["attempts"], 1)

        # 有效 kit 输出通过，形状固定为 {summary, tips, strengths, cautions, source}
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(
                                   text=json.dumps(good, ensure_ascii=False))):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "ok")
        self.assertEqual(j["ai"]["narrative"]["source"], "ai_validated")
        self.assertEqual(set(j["ai"]["narrative"].keys()),
                         {"summary", "tips", "strengths", "cautions", "source"})
        self.assertIn("【核心判断】", j["ai"]["narrative"]["summary"])
        self.assertIsInstance(j["ai"]["narrative"]["tips"], list)
        self.assertIsInstance(j["ai"]["narrative"]["strengths"], list)
        self.assertIsInstance(j["ai"]["narrative"]["cautions"], list)
        self.assertEqual(j["ai"]["attempts"], 2)

    def test_qimen_kit_prompt_truly_used(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        bundle = kit_adapter.kit_ai_bundle(rec, direct=True)
        self.assertEqual(calls[0]["messages"], bundle["messages"])
        self.assertIn("【模块解读要点】", calls[0]["messages"][0]["content"])
        self.assertNotIn("投放诊断解读员", calls[0]["messages"][0]["content"])

    def test_qimen_content_class_outputs_pass_but_contact_still_rejected(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        good = json.loads(T._kit_good_text(rec))
        # 用户口径：日期、百分比、承诺/绝对化等由盘面推导的内容不再拒收。
        cases = [
            ("date", "2017-03-05 再行动。"),
            ("percent", "预计提升 80%。"),
            ("promise", "稳赚不赔。"),
            ("number", "预计多赚8888元。"),
        ]
        for name, suffix in cases:
            with self.subTest(case=name):
                ok = dict(good)
                ok["summary"] = good["summary"] + suffix
                with mock.patch.object(ai_core, "invoke_model",
                                       side_effect=self._fake_invoke(
                                           text=json.dumps(ok, ensure_ascii=False))):
                    j = self._ok(self._interpret(
                        {"module": "qimen", "artifact_id": rec["id"]}))
                self.assertEqual(j["ai_status"], "ok", (name, j["ai"].get("message")))
                self.assertEqual(j["ai"]["narrative"]["source"], "ai_validated")
                self.assertIn(suffix, j["ai"]["narrative"]["summary"])

        # 安全/格式底线仍拒收：联系方式不泄露、不写入 narrative。
        bad = dict(good)
        bad["summary"] = good["summary"] + "可加微信 abc123 详聊。"
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(
                                   text=json.dumps(bad, ensure_ascii=False))):
            j = self._ok(self._interpret(
                {"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "rejected")
        self.assertEqual(j["ai"]["fallback_reason"], "output_guard")
        self.assertIn("output_guard", j["ai"]["rejection_codes"])
        # R16：拒收 → narrative=None，不泄露模型原文，也不出现本地规则内容
        self.assertIsNone(j["ai"]["narrative"])
        self.assertIn("未生成解读", j["ai"]["message"])
        self.assertNotIn("本地规则", j["ai"]["message"])
        self.assertNotIn("已降级", j["ai"]["message"])
        self.assertNotIn("本地规则结论", json.dumps(j, ensure_ascii=False))
        self.assertNotIn("abc123", json.dumps(j, ensure_ascii=False))
        self.assertNotIn(bad["summary"], json.dumps(j, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
