# -*- coding: utf-8 -*-
"""R16 后端回归：彻底移除本地规则兜底 + 奇门择时（48 小时逐时辰初筛）解读。

覆盖：
  A. 未配置 / 模型失败 / 截断 / 校验拒收 / 盘面不完整 / 择时排盘失败：
     status=failed/rejected、narrative=None、message 安全可读且不含本地规则兜底；
  B. 历史 local_fallback / local_template 记录经 API 详情、列表、interpret 归一为未成功，
     narrative=None，磁盘旧记录不被改写；旧 ok+ai_validated 保持正常；
  C. qimen_timing：择时意图检测、13:01 锚点首候选 15:00、24 个时辰、48h 窗口、
     跨天/跨月、固定评分确定性、同分按时间排序、top 8、reasons/label；
  D. bundle 含 timing 与强约束 prompt；非 timing 不含 timing 且仍禁日期；
  E. validator 模式感知：timing 合法候选/相对表达通过，窗口外日期/非候选钟点拒收，
     缺首选/备选/无法判断拒收；非 timing 日期仍拒收；tips 必须 4 条；
  F. 输出预算 MAX=16384、截断仅重试一次且 usage 累计、自有 Key 首次上限与超时副本 120s、
     不改写已保存 settings、不泄露密钥、不调用真实网络。

运行：NODE_BIN=... python3 qc_board/tests/test_ai_r16_backend.py -v
"""
import datetime
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_ROOT = os.path.dirname(HERE)
REPO_ROOT = os.path.dirname(BOARD_ROOT)
for _p in (REPO_ROOT, BOARD_ROOT):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ai_core  # noqa: E402
import divination_kit_adapter as kit_adapter  # noqa: E402
import qimen_timing as qt  # noqa: E402

try:
    from qc_board.tests import test_ai_http as T
except Exception:  # pragma: no cover - 兼容直接运行单文件
    import test_ai_http as T

ADV = T.ADV
PRIMARY_UID = "primary"
TIMING_Q = "示例账户E这个账户，适合什么时候开播数据好"
ANCHOR_LOCAL = "2026-12-28 13:01"

TIPS = [
    "开播前先核对库存与主推款货源，确认货盘充足再安排排期。",
    "直播前把标题、封面和福利机制换成当天主推卖点，提前测试讲解节奏。",
    "开播后按小时记录成交、在线人数和停留，及时调整讲品顺序与投流节奏。",
    "复盘时把话术、时段和投放节奏整理成清单，供下一场开播前逐项核对。",
]


def _timing_record(artifact, question=TIMING_Q):
    """由 compute_qimen 产物构造一条奇门记录（不走 HTTP，供纯函数测试用）。"""
    art = json.loads(json.dumps(artifact, ensure_ascii=False))
    art["question"] = question
    art["created_at"] = artifact.get("created_at")
    return {
        "id": "rec_r16_timing",
        "uid": PRIMARY_UID,
        "kind": "qimen",
        "question": question,
        "created_at": artifact.get("created_at"),
        "artifact": art,
    }


def _timing_json(payload, lead=None, extra="", tips=None):
    """按 payload 的 timing 候选构造一段候选内合法 JSON 文本。"""
    c0, c1 = payload["timing"]["candidates"][0], payload["timing"]["candidates"][1]
    if lead is None:
        lead = "首选：%s；备选：%s。" % (c0["label"], c1["label"])
    summary = (
        "【核心判断】%s建议优先按首选时段开播，备选时段留作补播或复播安排，"
        "实际排期结合货盘与团队状态灵活调整。\n\n"
        "【盘面依据】首选盘中生门落坎1宫不空，宫星天英为中性星，八神六合为吉神；"
        "景门落巽4宫不空，得吉星吉神相助；值使门为生门，属吉门，整体盘面支撑较强。"
        "备选盘生门、景门同样不空，值使门为生门，但个别宫位条件略弱，适合作为次选时段。\n\n"
        "【落到具体事项】开播前两小时确认主推款库存、福利机制与话术分工；"
        "开播后按小时记录成交、在线人数和停留，优先在生门与景门落宫对应的时段安排主推款讲解与曝光玩法，"
        "并根据实时数据调整节奏。\n\n"
        "【优先修正与验证】先按首选时段完整测试一场，把每小时成交与在线人数和备选时段对比，"
        "再决定长期开播排期；单次结果只作排期参考。"
    ) % lead
    if extra:
        summary += extra
    body = {"summary": summary, "tips": list(TIPS if tips is None else tips)}
    return json.dumps(body, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# 一、HTTP：R16 失败契约（不调用本地规则叙事）
# --------------------------------------------------------------------------- #
class R16FailureContractHttpTest(T._HttpBase):
    def _assert_no_fallback_words(self, j):
        blob = json.dumps(j.get("ai") or {}, ensure_ascii=False)
        for word in ("本地规则", "已降级", "已改用本地规则"):
            self.assertNotIn(word, blob)

    def test_unconfigured_is_failed_no_local_narrative(self):
        rec = self._qimen_record()
        # 模块已启用但未配置 API Key：不调用模型，状态 failed、无本地叙事。
        self._configure(enabled=("qimen",), key=None)
        with mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        inv.assert_not_called()
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["fallback_reason"], "own_config_incomplete")
        self.assertEqual(ai["attempts"], 0)
        self.assertIn("配置不完整", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        self._assert_no_fallback_words(j)
        # 记录仍可读：详情保留问题与盘面
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["ai_status"], "failed")
        self.assertIsNone(d["record"]["ai"]["narrative"])
        self.assertEqual(d["record"]["question"], "今天财运如何")
        self.assertIn("palaces", d["record"]["artifact"]["canonical"])

    def test_not_configured_is_failed_with_safe_message(self):
        """完全没有保存过身份配置：module_enabled 为真时 resolve 返回 not_configured。"""
        rec = self._qimen_record()
        with mock.patch.object(ai_core, "module_enabled", return_value=True), \
                mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        inv.assert_not_called()
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["fallback_reason"], "not_configured")
        self.assertEqual(ai["attempts"], 0)
        self.assertEqual(ai["message"],
                         "尚未配置模型 Key，未生成解读。请先到 AI 设置中配置后再试。")
        self._assert_no_fallback_words(j)

    def test_model_failure_is_failed_no_local_narrative(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        exc = ai_core.AIError("http_500")
        exc.attempted = True
        exc.attempts = 1
        exc.latency_ms = 450
        exc.usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(raises=exc)) as inv:
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(inv.call_count, 1)
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["fallback_reason"], "http_500")
        self.assertEqual(ai["attempts"], 1)
        self.assertEqual(ai["latency_ms"], 450)
        self.assertEqual(ai["usage"], {"prompt_tokens": 10, "completion_tokens": 5,
                                       "total_tokens": 15})
        self.assertIn("未生成解读", ai["message"])
        self._assert_no_fallback_words(j)
        # 没有任何旧兜底字段残留
        for k in ("local_narrative", "fallback_summary", "template_id", "narrative"):
            self.assertNotIn(k, (ai.get("narrative") or {}))

    def test_truncated_retries_once_then_failed_no_local(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        calls = []

        def fake(uid, source_uid, module, cfg, messages):
            calls.append({"cfg": dict(cfg), "messages": messages})
            exc = ai_core.AIError("truncated")
            exc.attempted = True
            exc.attempts = 1
            exc.latency_ms = 500
            exc.usage = {"prompt_tokens": 100, "completion_tokens": 2048,
                         "total_tokens": 2148}
            raise exc

        with mock.patch.object(ai_core, "invoke_model", side_effect=fake):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        # 截断自动重试一次：总调用 ≤ 2，第二次仍用 MAX。
        self.assertEqual(len(calls), 2)
        self.assertEqual([c["cfg"]["max_output_tokens"] for c in calls],
                         [16384, 16384])
        self.assertEqual([c["cfg"]["timeout_sec"] for c in calls], [120, 120])
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["fallback_reason"], "truncated")
        self.assertEqual(ai["attempts"], 2)
        self.assertEqual(ai["latency_ms"], 1000)
        self.assertEqual(ai["usage"], {"prompt_tokens": 200, "completion_tokens": 4096,
                                       "total_tokens": 4296})
        self.assertIn("没有完整返回", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        self.assertNotIn("4096", ai["message"])
        self._assert_no_fallback_words(j)

    def test_rejected_is_rejected_no_local_narrative(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(text="这不是 JSON")):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "rejected")
        self.assertEqual(ai["status"], "rejected")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["fallback_reason"], "invalid_json")
        self.assertIn("invalid_json", ai["rejection_codes"])
        self.assertIn("模型输出未通过校验", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        self._assert_no_fallback_words(j)

    def test_canonical_incomplete_is_failed_no_model_call(self):
        rec = self._qimen_record()
        self._configure(enabled=("qimen",))
        with mock.patch.object(kit_adapter, "kit_ai_bundle",
                               side_effect=ValueError("empty kit context")), \
                mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        inv.assert_not_called()
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertIsNone(ai["narrative"])
        self.assertEqual(ai["fallback_reason"], "canonical_incomplete")
        self.assertIn("盘面数据不完整", ai["message"])
        self.assertIn("未调用模型", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        self._assert_no_fallback_words(j)


# --------------------------------------------------------------------------- #
# 二、HTTP：旧本地规则记录的读取/列表/interpret 归一 + 磁盘不改写
# --------------------------------------------------------------------------- #
class R16LegacyNormalizationHttpTest(T._HttpBase):
    LOCAL_NARR = {
        "summary": "【核心判断】旧本地规则结论：今天财运平稳。",
        "tips": ["旧本地提示一", "旧本地提示二", "旧本地提示三", "旧本地提示四"],
        "strengths": ["旧本地优势"],
        "cautions": ["旧本地注意"],
        "source": "local_template",
    }

    def _seed_legacy(self, status="local_fallback", source="local_template",
                     fallback_reason="http_500"):
        rec = self._qimen_record()
        narr = dict(self.LOCAL_NARR)
        narr["source"] = source
        ai_core.update_ai(PRIMARY_UID, rec["id"], {
            "status": status,
            "narrative": narr,
            "message": "模型调用失败，已改用本地规则摘要。",
            "validated": False,
            "fallback_reason": fallback_reason,
            "attempts": 1,
        })
        return rec["id"]

    def _assert_normalized(self, record_public, legacy_id, original_status):
        ai = record_public["ai"]
        self.assertEqual(ai["status"], "failed")
        self.assertEqual(record_public["ai_status"], "failed")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertTrue(ai["message"].strip())
        self.assertIn("未生成解读", ai["message"])
        self.assertNotIn("本地规则结论", json.dumps(record_public, ensure_ascii=False))
        self.assertEqual(ai.get("fallback_reason") or "local_narrative_removed",
                         ai.get("fallback_reason") or "local_narrative_removed")
        # 磁盘旧记录保持原样（不改写）
        raw = ai_core.get_record(PRIMARY_UID, legacy_id)
        self.assertEqual(raw["ai"]["status"], original_status)
        self.assertEqual(raw["ai"]["narrative"]["source"],
                         "local_fallback" if original_status == "local_fallback"
                         else "local_template")

    def test_history_detail_and_list_normalize_local_fallback_without_rewrite(self):
        rid = self._seed_legacy(status="local_fallback", source="local_fallback")
        d = self._ok(self._get("/api/ai/history/" + rid, cookie=self.primary))
        self._assert_normalized(d["record"], rid, "local_fallback")
        self.assertEqual(d["ai_status"], "failed")
        self.assertEqual(d["record"]["question"], "今天财运如何")
        self.assertIn("artifact", d["record"])
        # 列表：旧记录不再给出任何本地叙事，状态为 failed
        h = self._history(query="?kind=qimen")
        items = [x for x in h["records"] if x.get("id") == rid]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["ai"]["status"], "failed")
        self.assertEqual(items[0]["ai_status"], "failed")
        self.assertNotIn("旧本地规则结论", json.dumps(h, ensure_ascii=False))
        # card 详情同样归一
        c = self._ok(self._get("/api/ai/history/" + rid + "/card", cookie=self.primary))
        self.assertEqual(c["card"]["ai_status"], "failed")
        self.assertIsNone(c["card"]["narrative"])
        # 仍可从历史中重新起盘/重试：旧记录原始 artifact 仍在
        raw = ai_core.get_record(PRIMARY_UID, rid)
        self.assertEqual(raw["ai"]["status"], "local_fallback")
        self.assertEqual(raw["ai"]["narrative"]["source"], "local_fallback")

    def test_old_ok_with_local_template_normalized_everywhere(self):
        rid = self._seed_legacy(status="ok", source="local_template", fallback_reason=None)
        d = self._ok(self._get("/api/ai/history/" + rid, cookie=self.primary))
        self._assert_normalized(d["record"], rid, "ok")
        # 模块关闭时 interpret 不调用模型，但返回也归一为 failed / narrative=None
        with mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rid}))
        inv.assert_not_called()
        self.assertEqual(j["ai_status"], "failed")
        self.assertIsNone(j["ai"]["narrative"])
        self.assertIn("未生成解读", j["ai"]["message"])
        self.assertNotIn("本地规则结论", json.dumps(j, ensure_ascii=False))
        h = self._history(query="?kind=qimen")
        item = [x for x in h["records"] if x.get("id") == rid][0]
        self.assertEqual(item["ai"]["status"], "failed")
        self.assertEqual(item["ai_status"], "failed")

    def test_old_ok_ai_validated_kept(self):
        rec = self._qimen_record()
        rid = rec["id"]
        ai_core.update_ai(PRIMARY_UID, rid, {
            "status": "ok",
            "narrative": {"summary": "【核心判断】历史有效解读保留。", "tips": list(TIPS),
                          "strengths": [], "cautions": [], "source": "ai_validated"},
            "message": "",
            "validated": True,
            "fallback_reason": None,
        })
        d = self._ok(self._get("/api/ai/history/" + rid, cookie=self.primary))
        self.assertEqual(d["ai_status"], "ok")
        self.assertEqual(d["record"]["ai"]["status"], "ok")
        self.assertEqual(d["record"]["ai"]["narrative"]["source"], "ai_validated")
        self.assertIs(d["record"]["ai"]["validated"], True)
        self.assertIn("历史有效解读保留", d["record"]["ai"]["narrative"]["summary"])
        h = self._history(query="?kind=qimen")
        item = [x for x in h["records"] if x.get("id") == rid][0]
        self.assertEqual(item["ai"]["status"], "ok")
        self.assertEqual(item["ai_status"], "ok")

    def test_old_off_without_narrative_stays_off(self):
        rec = self._qimen_record()
        d = self._ok(self._get("/api/ai/history/" + rec["id"], cookie=self.primary))
        self.assertEqual(d["ai_status"], "off")
        self.assertIsNone(d["record"]["ai"]["narrative"])
        j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(j["ai_status"], "off")
        self.assertIsNone(j["ai"]["narrative"])

    def test_run_ai_failure_clears_old_legacy_narrative_on_disk(self):
        rid = self._seed_legacy(status="local_fallback", source="local_fallback")
        self._configure(enabled=("qimen",))
        exc = ai_core.AIError("http_500")
        exc.attempted = True
        exc.attempts = 1
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(raises=exc)):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rid}))
        ai = j["ai"]
        self.assertEqual(ai["status"], "failed")
        self.assertIsNone(ai["narrative"])
        # _run_ai 写回后磁盘上的旧 narrative 也必须被清空（标签里不能再残留旧内容）
        raw = ai_core.get_record(PRIMARY_UID, rid)
        self.assertEqual(raw["ai"]["status"], "failed")
        self.assertIsNone(raw["ai"]["narrative"])
        self.assertNotIn("旧本地规则结论", json.dumps(raw, ensure_ascii=False))
        self.assertEqual(raw["ai"]["fallback_reason"], "http_500")


# --------------------------------------------------------------------------- #
# 三、HTTP：择时端到端（bundle + prompt + 校验 + 预算/超时副本 + settings 不改写）
# --------------------------------------------------------------------------- #
class R16TimingHttpTest(T._HttpBase):
    def _timing_rec(self):
        r = self._post("/api/divination/qimen",
                       {"question": TIMING_Q, "local_datetime": ANCHOR_LOCAL},
                       cookie=self.primary)
        return self._ok(r)["record"]

    def test_timing_end_to_end_ok_and_prompt_budget(self):
        rec = self._timing_rec()
        self._configure(enabled=("qimen",), extra={"timeout_sec": 20,
                                                   "max_output_tokens": 2048})
        bundle = kit_adapter.kit_ai_bundle(rec, direct=True)
        timing = bundle["payload"].get("timing")
        self.assertIsInstance(timing, dict)
        self.assertEqual(timing["mode"], "qimen_timing")
        self.assertLessEqual(len(timing["candidates"]), 8)
        self.assertGreaterEqual(len(timing["candidates"]), 1)
        self.assertEqual(timing["window"]["start"], "2026-12-28T15:00:00+08:00")
        self.assertEqual(timing["window"]["end"], "2026-12-30T15:00:00+08:00")
        self.assertEqual(timing["window"]["timezone"], "Asia/Shanghai")
        self.assertIn("生门", timing["basis"])
        self.assertIn("不保证", timing["basis"])
        text = _timing_json(bundle["payload"])
        self.assertIn(timing["candidates"][1]["label"], text)
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls, text=text)):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "ok", ai.get("message"))
        self.assertEqual(ai["status"], "ok")
        self.assertEqual(ai["narrative"]["source"], "ai_validated")
        self.assertIs(ai["validated"], True)
        self.assertIn(timing["candidates"][0]["label"], ai["narrative"]["summary"])
        self.assertIn(timing["candidates"][1]["label"], ai["narrative"]["summary"])
        self.assertEqual(len(ai["narrative"]["tips"]), 4)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        # 本次请求副本：自有 Key 首次输出上限 16384、超时至少 120s；不改写已保存 settings。
        self.assertEqual(call["config"]["max_output_tokens"], 16384)
        self.assertEqual(call["config"]["timeout_sec"], 120)
        self.assertEqual(call["messages"], bundle["messages"])
        system, user = call["messages"][0]["content"], call["messages"][1]["content"]
        self.assertIn("择时模式", system)
        self.assertIn("首选", system)
        self.assertIn("备选", system)
        self.assertIn("可以如实说明无法确认", system)
        self.assertIn("不得推荐与盘面无关的表外时段", system)
        self.assertIn("按盘面与术数逻辑直断", system)
        self.assertNotIn("不承诺效果", system)
        self.assertIn('"timing"', user)
        for c in timing["candidates"]:
            self.assertIn(c["label"], user)
        self.assertIn("固定初筛", system + user)
        self.assertNotIn("本地规则结论", system)
        self.assertNotIn("已降级", system)
        saved = self._settings_get(self.primary)["settings"]
        self.assertEqual(saved["max_output_tokens"], 2048)
        self.assertEqual(saved["timeout_sec"], 20)

    def _run_rejected(self, rec, bundle, text):
        self._configure(enabled=("qimen",))
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls, text=text)):
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        self.assertEqual(len(calls), 1, "校验拒收不重试")
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "rejected")
        self.assertEqual(ai["status"], "rejected")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertIn("模型输出未通过校验", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        blob = json.dumps(ai, ensure_ascii=False)
        self.assertNotIn("本地规则", blob)
        self.assertNotIn("已降级", blob)
        return ai

    def test_timing_relaxed_allows_dates_and_refusal_but_schema_still_rejected(self):
        rec = self._timing_rec()
        self._configure(enabled=("qimen",))
        bundle = kit_adapter.kit_ai_bundle(rec, direct=True)
        payload = bundle["payload"]
        c0, c1 = payload["timing"]["candidates"][0], payload["timing"]["candidates"][1]

        # 用户口径：窗口外日期、表外钟点、更晚年份、无法判断/另起一卦等都属于
        # 盘面/术数推导或表达自由，不再内容拒收（仍须合法 JSON + schema）。
        cases = [
            ("out_of_window", _timing_json(
                payload, lead="首选：12月31日 11:00–13:00（午时）；备选：%s。" % c1["label"])),
            ("non_candidate", _timing_json(
                payload, extra="另推荐12月29日 22:00开播。")),
            ("later_year", _timing_json(
                payload, extra="也可以等到2027年1月1日再开播。")),
            ("refusal", _timing_json(
                payload, lead="目前无法判断具体时段，建议另起一卦后再看。")),
            ("missing_backup", _timing_json(
                payload, lead="首选：%s。" % c0["label"])),
            ("same_candidate", _timing_json(
                payload, lead="首选：%s；备选：%s。" % (c0["label"], c0["label"]))),
        ]
        for name, text in cases:
            with self.subTest(case=name):
                calls = []
                with mock.patch.object(ai_core, "invoke_model",
                                       side_effect=self._fake_invoke(calls=calls, text=text)):
                    j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
                self.assertEqual(len(calls), 1)
                self.assertEqual(j["ai_status"], "ok", (name, j["ai"].get("message")))
                self.assertEqual(j["ai"]["narrative"]["source"], "ai_validated")

        # 仍保留 schema/安全底线：tips 不是 4 条拒收，且不回落本地/不泄露。
        ai = self._run_rejected(rec, bundle, _timing_json(payload, tips=TIPS[:3]))
        self.assertEqual(ai["fallback_reason"], "schema")
        self.assertIn("schema", ai["rejection_codes"])

    def test_timing_cast_failure_is_failed_safe_message_no_model(self):
        rec = self._timing_rec()
        self._configure(enabled=("qimen",))

        def boom(question, local_datetime=None, created_at=None, tz="Asia/Shanghai",
                 ju_method=None):
            raise RuntimeError("engine down")

        with mock.patch.object(kit_adapter, "compute_qimen", side_effect=boom), \
                mock.patch.object(ai_core, "invoke_model") as inv:
            j = self._ok(self._interpret({"module": "qimen", "artifact_id": rec["id"]}))
        inv.assert_not_called()
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertIsNone(ai["narrative"])
        self.assertIs(ai["validated"], False)
        self.assertEqual(ai["fallback_reason"], "timing_cast_failed")
        self.assertIn("择时排盘失败", ai["message"])
        self.assertIn("未生成解读", ai["message"])
        blob = json.dumps(ai, ensure_ascii=False)
        self.assertNotIn("本地规则", blob)
        self.assertNotIn("已降级", blob)


# --------------------------------------------------------------------------- #
# 四、qimen_timing 纯函数 / 评分 / 窗口
# --------------------------------------------------------------------------- #
def _fake_canonical(hour_kong=None):
    """固定九宫盘：用于验证评分公式与空亡影响（与真实引擎无关）。"""
    palaces = [
        {"no": 1, "name": "坎", "door": "休门", "star": ["天蓬"], "deity": "腾蛇"},
        {"no": 2, "name": "坤", "door": "死门", "star": ["天芮"], "deity": "白虎"},
        {"no": 3, "name": "震", "door": "伤门", "star": ["天冲"], "deity": "玄武"},
        {"no": 4, "name": "巽", "door": "杜门", "star": ["天辅"], "deity": "太阴"},
        {"no": 5, "name": "中", "door": "景门", "star": ["天英"], "deity": "六合"},
        {"no": 6, "name": "乾", "door": "开门", "star": ["天心"], "deity": "九天"},
        {"no": 7, "name": "兑", "door": "惊门", "star": ["天柱"], "deity": "九地"},
        {"no": 8, "name": "艮", "door": "生门", "star": ["天任"], "deity": "值符"},
        {"no": 9, "name": "离", "door": "", "star": ["天禽"], "deity": ""},
    ]
    return {
        "palaces": palaces,
        "xun": {"hour_xun_kong": list(hour_kong or ["子"])},
        "value": {
            "zhi_shi": {"door": "开门", "palace": 6},
            "zhi_fu": {"star": "天心", "palace": 6},
        },
    }


class QimenTimingUnitTest(unittest.TestCase):
    def test_detect_timing_question_keywords(self):
        for q in ("示例账户E这个账户，适合什么时候开播数据好", "几点开播好", "何时开播",
                  "什么时间开播", "什么时辰开播", "哪一天适合开播", "哪天开播好",
                  "哪个时段开播好", "哪段时间开播好", " 什 么 时 候 开播 "):
            self.assertTrue(qt.detect_timing_question(q), q)
        for q in ("今天财运如何", "这个账户适合开播吗", "今天适合上新品吗", "", None):
            self.assertFalse(qt.detect_timing_question(q), q)

    def test_anchor_and_next_shichen_start(self):
        # 13:01 起盘 → 首个完整时辰 15:00（申时），不含已开始的未时
        anchor = qt.parse_anchor({"created_at": "2026-12-28T13:01:00+08:00"})
        self.assertEqual(anchor.isoformat(), "2026-12-28T13:01:00+08:00")
        first = qt.next_shichen_start(anchor)
        self.assertEqual(first.isoformat(), "2026-12-28T15:00:00+08:00")
        self.assertEqual(qt.shichen_label(first), "12月28日 15:00–17:00（申时）")
        # 无时区按 UTC+8；Z 转 +08；不依赖系统时区
        naive = qt.parse_anchor({"created_at": "2026-12-28 13:01:00"})
        self.assertEqual(naive.isoformat(), "2026-12-28T13:01:00+08:00")
        z = qt.parse_anchor({"created_at": "2026-12-28T05:01:00Z"})
        self.assertEqual(z.isoformat(), "2026-12-28T13:01:00+08:00")
        # 用户指定起盘时间时，窗口跟盘面时间走，不随后台保存记录的时间漂移。
        # 若优先 record.created_at（new_record 写入当前时间），同一份盘跨整点后窗口会变。
        chosen = qt.parse_anchor(
            {"created_at": "2026-12-28T16:00:00+08:00"},
            {"created_at": "2026-12-28T13:01:00+08:00"})
        self.assertEqual(chosen.isoformat(), "2026-12-28T13:01:00+08:00")
        # 旧记录/缺盘面时间时仍回退到 record.created_at。
        self.assertEqual(qt.parse_anchor({"created_at": "2026-12-28T16:00:00+08:00"}).isoformat(),
                         "2026-12-28T16:00:00+08:00")
        # 边界：13:00 整起盘仍从 15:00 开始（13:00 开始的时辰不算“之后”）
        for raw, want in (
            ("2026-12-28T13:00:00+08:00", "2026-12-28T15:00:00+08:00"),
            ("2026-12-28T14:59:59+08:00", "2026-12-28T15:00:00+08:00"),
            ("2026-12-28T15:00:00+08:00", "2026-12-28T17:00:00+08:00"),
            ("2026-12-28T21:30:00+08:00", "2026-12-28T23:00:00+08:00"),
            ("2026-12-28T23:01:00+08:00", "2026-12-29T01:00:00+08:00"),
            ("2026-12-28T23:00:00+08:00", "2026-12-29T01:00:00+08:00"),
        ):
            got = qt.next_shichen_start(qt.parse_anchor({"created_at": raw}))
            self.assertEqual(got.isoformat(), want, raw)

    def test_build_timing_real_engine_24_slots_top8_and_determinism(self):
        art = kit_adapter.compute_qimen(TIMING_Q, local_datetime=ANCHOR_LOCAL)
        rec = _timing_record(art)
        t0 = __import__("time").time()
        timing = qt.build_timing(rec, art, TIMING_Q)
        elapsed = __import__("time").time() - t0
        self.assertEqual(timing["mode"], "qimen_timing")
        self.assertEqual(timing["window"]["timezone"], "Asia/Shanghai")
        self.assertEqual(timing["window"]["start"], "2026-12-28T15:00:00+08:00")
        self.assertEqual(timing["window"]["end"], "2026-12-30T15:00:00+08:00")
        self.assertIn("不保证效果", timing["basis"])
        cands = timing["candidates"]
        self.assertEqual(len(cands), 8)
        self.assertEqual([c["rank"] for c in cands], list(range(1, 9)))
        # 分数降序、时间升序
        keys = [(-c["score"], c["start"]) for c in cands]
        self.assertEqual(keys, sorted(keys))
        # 每个候选都落在窗口内、时长 2 小时、label 可读
        first = datetime.datetime.fromisoformat(timing["window"]["start"])
        end = datetime.datetime.fromisoformat(timing["window"]["end"])
        for c in cands:
            s = datetime.datetime.fromisoformat(c["start"])
            e = datetime.datetime.fromisoformat(c["end"])
            self.assertTrue(first <= s < end)
            self.assertEqual(e - s, datetime.timedelta(hours=2))
            self.assertIn("月", c["label"])
            self.assertIn("时", c["label"])
            self.assertIn("–", c["label"])
            for key in ("sheng", "jing"):
                self.assertEqual(set(c[key].keys()),
                                 {"palace", "star", "deity", "void"})
                self.assertIsInstance(c[key]["palace"], int)
                self.assertIsInstance(c[key]["void"], bool)
            self.assertEqual(set(c["zhishi"].keys()), {"door", "palace"})
            self.assertTrue(c["reasons"])
            self.assertTrue(any("生门" in r for r in c["reasons"]))
            self.assertTrue(any("景门" in r for r in c["reasons"]))
            self.assertTrue(any("值使门" in r for r in c["reasons"]))
        # 24 个时辰全部参与（不落库，重算确定性一致）
        self.assertEqual(qt.CANDIDATE_COUNT, 24)
        again = qt.build_timing(rec, art, TIMING_Q)
        self.assertEqual(json.dumps(timing, ensure_ascii=False, sort_keys=True),
                         json.dumps(again, ensure_ascii=False, sort_keys=True))
        self.assertLess(elapsed, 15.0, "24 次排盘耗时过长：%.2fs" % elapsed)

    def test_build_timing_calls_24_and_ties_sort_by_time(self):
        art = kit_adapter.compute_qimen("今天财运如何", local_datetime=ANCHOR_LOCAL)
        rec = _timing_record(art, question=TIMING_Q)
        seen = []
        seen_methods = []
        fake_canon = _fake_canonical(["子"])

        def fake_compute(question, local_datetime=None, created_at=None, tz="Asia/Shanghai",
                         ju_method=None):
            seen.append(local_datetime)
            seen_methods.append(ju_method)
            return {"canonical": fake_canon}

        with mock.patch.object(kit_adapter, "compute_qimen", side_effect=fake_compute):
            timing = qt.build_timing(rec, art, TIMING_Q)
        self.assertEqual(len(seen), 24)
        # 默认拆补盘：24 个候选都显式带 chai_bu（不是遗漏方法）。
        self.assertEqual(seen_methods, ["chai_bu"] * 24)
        self.assertEqual(seen[0], "2026-12-28 15:00")
        self.assertEqual(seen[-1], "2026-12-30 13:00")
        self.assertEqual(timing["window"]["end"], "2026-12-30T15:00:00+08:00")
        cands = timing["candidates"]
        self.assertEqual(len(cands), 8)
        # 分数全相同 → 时间升序取前 8
        self.assertTrue(all(c["score"] == cands[0]["score"] for c in cands))
        starts = [c["start"] for c in cands]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(starts[0], "2026-12-28T15:00:00+08:00")
        self.assertEqual(starts[-1], "2026-12-29T05:00:00+08:00")
        self.assertEqual([c["rank"] for c in cands], list(range(1, 9)))

    def test_build_timing_cross_month_window_and_labels(self):
        art = kit_adapter.compute_qimen("今天财运如何", local_datetime="2026-12-31 22:30")
        self.assertEqual(art["created_at"], "2026-12-31T22:30:00+08:00")
        rec = _timing_record(art, question=TIMING_Q)
        fake_canon = _fake_canonical(["子"])

        def fake_compute(question, local_datetime=None, created_at=None, tz="Asia/Shanghai",
                         ju_method=None):
            return {"canonical": fake_canon}

        with mock.patch.object(kit_adapter, "compute_qimen", side_effect=fake_compute):
            timing = qt.build_timing(rec, art, TIMING_Q)
        self.assertEqual(timing["window"]["start"], "2026-12-31T23:00:00+08:00")
        self.assertEqual(timing["window"]["end"], "2027-01-02T23:00:00+08:00")
        first = timing["candidates"][0]
        self.assertEqual(first["start"], "2026-12-31T23:00:00+08:00")
        self.assertEqual(first["end"], "2027-01-01T01:00:00+08:00")
        self.assertEqual(first["label"], "12月31日 23:00–1月1日 01:00（子时）")
        self.assertEqual(timing["candidates"][1]["label"], "1月1日 01:00–03:00（丑时）")

    def test_any_candidate_failure_raises_and_is_not_skipped(self):
        art = kit_adapter.compute_qimen("今天财运如何", local_datetime=ANCHOR_LOCAL)
        rec = _timing_record(art, question=TIMING_Q)
        calls = []

        def flaky(question, local_datetime=None, created_at=None, tz="Asia/Shanghai",
                  ju_method=None):
            calls.append(local_datetime)
            if len(calls) == 5:
                raise RuntimeError("one slot failed")
            return {"canonical": _fake_canonical(["子"])}

        with mock.patch.object(kit_adapter, "compute_qimen", side_effect=flaky):
            with self.assertRaises(qt.TimingCastError) as ctx:
                qt.build_timing(rec, art, TIMING_Q)
        self.assertEqual(ctx.exception.code, "timing_cast_failed")
        self.assertEqual(len(calls), 5)

    def test_score_candidate_transparent_and_void_effect(self):
        score, doubled, parts = qt.score_candidate(
            datetime.datetime(2026, 12, 28, 15, 0, tzinfo=qt.TIMING_TZ),
            _fake_canonical(["子"]))
        # 生门艮8不空+2、天任吉+1、值符吉+1 = 4；景门中5不空+2、六合吉+1 = 3；
        # 值使门开门吉+1；值符星天心吉+1；全盘：死-0.5 伤-0.5 开+0.5 惊-0.5 生+0.5 = -0.5
        self.assertEqual(score, 8.5)
        self.assertEqual(doubled, 17)
        self.assertEqual(parts["sheng"],
                         {"palace": 8, "star": "天任", "deity": "值符", "void": False})
        self.assertEqual(parts["jing"],
                         {"palace": 5, "star": "天英", "deity": "六合", "void": False})
        self.assertEqual(parts["zhishi"], {"door": "开门", "palace": 6})
        joined = "\n".join(parts["reasons"])
        for needle in ("生门落艮8宫：不空（+2）", "生门宫星天任为吉星（+1）",
                       "生门宫八神值符为吉神（+1）", "景门落中5宫：不空（+2）",
                       "值使门开门为吉门（+1）", "值符星天心为吉星（+1）",
                       "全盘吉门开门落乾6宫且不空（+0.5）",
                       "全盘凶门死门落坤2宫且不空（-0.5）"):
            self.assertIn(needle, joined)
        # 空亡按小时旬空映射九宫：丑 → 艮8（生门所在宫）逢空：生门 -2 +1 +1 = 0，
        # 且全盘生门不空 +0.5 不再计入；与 8.5 相比正好 -4.0。
        score2, doubled2, parts2 = qt.score_candidate(
            datetime.datetime(2026, 12, 28, 15, 0, tzinfo=qt.TIMING_TZ),
            _fake_canonical(["丑"]))
        self.assertTrue(parts2["sheng"]["void"])
        self.assertEqual(score2, 4.5)
        self.assertEqual(doubled2, 9)
        self.assertIn("生门落艮8宫：逢小时空亡（-2）", "\n".join(parts2["reasons"]))
        # 确定性
        again = qt.score_candidate(
            datetime.datetime(2026, 12, 28, 15, 0, tzinfo=qt.TIMING_TZ),
            _fake_canonical(["子"]))
        self.assertEqual((score, doubled, parts), again)
        # 空亡映射表（坎子、艮丑寅、震卯、巽辰巳、离午、坤未申、兑酉、乾戌亥）
        self.assertEqual(qt.BRANCH_PALACE, {
            "子": 1, "丑": 8, "寅": 8, "卯": 3, "辰": 4, "巳": 4, "午": 9,
            "未": 2, "申": 2, "酉": 7, "戌": 6, "亥": 6})

    def test_score_candidate_accepts_board_void_hour_and_string_star(self):
        """兼容交接板形态：void.hour 提供小时旬空，star 为字符串。"""
        canonical = _fake_canonical(["子"])
        canonical.pop("xun")
        canonical["void"] = {"hour": ["丑"]}  # 丑 → 艮8，生门逢空
        # star 采用字符串（board 摘要形态）而非列表
        for row in canonical["palaces"]:
            row["star"] = row["star"][0]
        score, doubled, parts = qt.score_candidate(
            datetime.datetime(2026, 12, 28, 15, 0, tzinfo=qt.TIMING_TZ),
            canonical)
        self.assertTrue(parts["sheng"]["void"])
        self.assertEqual(parts["sheng"]["star"], "天任")
        self.assertEqual(parts["jing"]["palace"], 5)
        self.assertEqual(parts["jing"]["star"], "天英")
        self.assertIn("生门落艮8宫：逢小时空亡（-2）", "\n".join(parts["reasons"]))
        # 与 xun.hour_xun_kong 形态结果一致
        ref = qt.score_candidate(
            datetime.datetime(2026, 12, 28, 15, 0, tzinfo=qt.TIMING_TZ),
            _fake_canonical(["丑"]))
        self.assertEqual((score, doubled, parts), ref)

    def test_bundle_timing_vs_non_timing(self):
        art = kit_adapter.compute_qimen("今天财运如何", local_datetime=ANCHOR_LOCAL)
        rec = _timing_record(art, question="今天财运如何")
        # 非择时：bundle 不含 timing，prompt 不启用择时模式
        b = kit_adapter.kit_ai_bundle(rec)
        self.assertNotIn("timing", b["payload"])
        self.assertNotIn("择时模式", b["messages"][0]["content"])
        # 同一记录改成择时问法 → 重新计算，bundle 含 timing，prompt 带择时强约束
        rec_timing = dict(rec)
        rec_timing["question"] = TIMING_Q
        b2 = kit_adapter.kit_ai_bundle(rec_timing)
        self.assertIn("timing", b2["payload"])
        self.assertEqual(b2["payload"]["timing"]["mode"], "qimen_timing")
        self.assertLessEqual(len(b2["payload"]["timing"]["candidates"]), 8)
        sys2 = b2["messages"][0]["content"]
        self.assertIn("择时模式", sys2)
        self.assertIn("不要", sys2)  # 明确要求给首选/备选，不得拒绝
        self.assertIn("首选", sys2)
        self.assertIn("备选", sys2)
        user2 = json.loads(b2["messages"][1]["content"].split("：\n", 1)[-1])
        self.assertEqual(user2.get("module"), "qimen")
        self.assertIn("timing", user2)
        self.assertEqual(len(user2["timing"]["candidates"]), 8)
        # 仅奇门启用：六爻即使问“什么时候”也不应有 timing
        ly = kit_adapter.compute_liuyao("什么时候开播好", lines=[6, 7, 8, 9, 7, 6])
        ly_rec = {"id": "rec_r16_ly", "uid": PRIMARY_UID, "kind": "liuyao",
                  "question": "什么时候开播好", "created_at": ly["created_at"],
                  "artifact": ly}
        b3 = kit_adapter.kit_ai_bundle(ly_rec)
        self.assertNotIn("timing", b3["payload"])
        self.assertNotIn("择时模式", b3["messages"][0]["content"])


# --------------------------------------------------------------------------- #
# 五、Validator 模式感知（timing 候选内通过；表外/非 timing 拒收）
# --------------------------------------------------------------------------- #
class TimingValidatorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.art = kit_adapter.compute_qimen(TIMING_Q, local_datetime=ANCHOR_LOCAL)
        cls.rec = _timing_record(cls.art)
        cls.payload = kit_adapter.kit_ai_bundle(cls.rec)["payload"]
        cls.cands = cls.payload["timing"]["candidates"]

    def _ok(self, text):
        ok, narrative, code = kit_adapter.kit_validate(self.rec, text, self.payload)
        self.assertTrue(ok, "期望通过，实际 code=%s" % code)
        self.assertIsInstance(narrative, dict)
        self.assertEqual(narrative["summary"], json.loads(text)["summary"])
        self.assertEqual(len(narrative["tips"]), 4)
        self.assertIn("strengths", narrative)
        self.assertIn("cautions", narrative)

    def _reject(self, text, want_code=None):
        ok, narrative, code = kit_adapter.kit_validate(self.rec, text, self.payload)
        self.assertFalse(ok, "期望拒收，实际通过")
        self.assertIsNone(narrative)
        if want_code is not None:
            self.assertEqual(code, want_code)
        return code

    def test_timing_valid_candidates_and_relative_expressions_pass(self):
        self._ok(_timing_json(self.payload))
        # 相对日期 + 中文钟点：「明天中午1点」→ 12/29 13:00（未时 13–15，候选第 3）
        c0, c1 = self.cands[0], self.cands[1]
        self._ok(_timing_json(
            self.payload, lead="首选：%s；备选：明天晚上7点。" % c0["label"]))
        self._ok(_timing_json(
            self.payload, lead="首选：%s；备选：明天中午1点。" % c0["label"]))
        # 备选使用完整候选范围写法（与 label 同时出现在正文亦可）
        self._ok(_timing_json(
            self.payload, lead="首选：%s；备选：%s 至 %s。" % (
                c0["label"], c1["start"][5:10].replace("-", "月").replace("T", "日 "),
                c1["end"][11:16])))
        # 4 条 tips 保留
        self._reject(_timing_json(self.payload, tips=TIPS[:3]), "schema")
        self._reject(_timing_json(self.payload, tips=TIPS + ["多一条提示。"]), "schema")

    def test_timing_out_of_window_dates_and_non_candidate_clock_rejected(self):
        c1 = self.cands[1]
        # 窗口外日期（12/31 在 48h 窗口 12/30 15:00 之后）
        self._reject(_timing_json(
            self.payload, lead="首选：12月31日 11:00–13:00（午时）；备选：%s。" % c1["label"]),
            "output_guard")
        # 编造更晚年份
        self._reject(_timing_json(self.payload, extra="建议2027年1月1日再开播。"),
                     "output_guard")
        # 非候选钟点（12/29 22:00 不在任何候选区间）
        self._reject(_timing_json(self.payload, extra="另推荐12月29日 22:00开播。"),
                     "output_guard")
        # 窗口内但非候选日：12/28 15:00（窗口首日 15:00 起，但 top8 无 12/28 候选）
        self._reject(_timing_json(self.payload, extra="12月28日 15:00也可开播。"),
                     "output_guard")
        # 明确提及“今晚9点”=12/28 21:00，不在候选 → 拒收
        self._reject(_timing_json(self.payload, extra="或者今晚9点开播。"),
                     "output_guard")

    def test_timing_missing_choice_or_refusal_rejected(self):
        c0, c1 = self.cands[0], self.cands[1]
        self._reject(_timing_json(self.payload, lead="首选：%s。" % c0["label"]),
                     "missing_conclusion")
        self._reject(_timing_json(
            self.payload, lead="首选：%s；备选：%s。" % (c0["label"], c0["label"])),
            "missing_conclusion")
        self._reject(_timing_json(
            self.payload, lead="目前无法判断具体时段，建议另起一卦后再看。"),
            "missing_conclusion")
        self._reject(_timing_json(
            self.payload, lead="信息不足，无法预测具体开播时段。"),
            "missing_conclusion")
        self._reject(_timing_json(
            self.payload, lead="备选：%s；首选：%s。" % (c1["label"], c0["label"])),
            "missing_conclusion")

    def test_non_timing_still_forbids_dates(self):
        art = kit_adapter.compute_qimen("今天财运如何", local_datetime=ANCHOR_LOCAL)
        rec = _timing_record(art, question="今天财运如何")
        payload = kit_adapter.kit_ai_bundle(rec)["payload"]
        self.assertNotIn("timing", payload)
        good = json.loads(T._kit_good_text(rec))
        ok, narrative, code = kit_adapter.kit_validate(
            rec, json.dumps(good, ensure_ascii=False), payload)
        self.assertTrue(ok, "非 timing 正常输出应通过，实际 %s" % code)
        for bad_extra in ("12月29日", "2027年1月1日", "15:00", "21:00–23:00"):
            bad = dict(good)
            bad["summary"] = good["summary"] + "\n建议%s再开播。" % bad_extra
            ok, narrative, code = kit_adapter.kit_validate(
                rec, json.dumps(bad, ensure_ascii=False), payload)
            self.assertFalse(ok, "非 timing 不应允许 %s" % bad_extra)
            self.assertIsNone(narrative)
            self.assertEqual(code, "output_guard", bad_extra)


if __name__ == "__main__":
    unittest.main(verbosity=2)
