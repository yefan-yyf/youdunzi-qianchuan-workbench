# -*- coding: utf-8 -*-
"""Offline tests for payload minimisation, local drafts, guards and interpret().

No provider or network is used: every model reply is a local fake.
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

PACKAGE_PARENT = Path(__file__).resolve().parents[2]
if str(PACKAGE_PARENT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_PARENT))

import divination_kit as dk
from divination_kit.errors import AIOutputError

QIMEN_TIME = "2026-12-27T12:00:00+08:00"
LIUYAO_TIME = "2026-12-27T11:30:00+08:00"
COINS = [[1, 1, 0], [0, 0, 0], [0, 0, 1], [1, 0, 1], [0, 1, 0], [1, 1, 1]]

SUMMARY = (
    "【核心判断】值符与值使的组合提示先稳住节奏，再推进沟通。\n\n"
    "【盘面依据】值符天禽落艮宫与值使死门落巽宫，两者一主资源一主执行，"
    "提示先确认关键条件。\n\n"
    "【落到具体事项】先列清三项事实，再约对方确认口径与节点。\n\n"
    "【优先修正与验证】先修正信息不全的盲点，逐条核实后再承诺。"
)
TIPS = [
    "先列出三项待确认事实，再联系对方逐条核实，得到明确答复算完成。",
    "把值符提示的核心变量写进沟通开场，确认对方最看重的条件。",
    "给值使死门的等待设一个截止时间，到期前主动确认一次进展。",
    "沟通后当天发出一页纪要，列清已确认与待定项，收到回复算完成。",
]
VALID = json.dumps({"summary": SUMMARY, "tips": TIPS}, ensure_ascii=False)


class AITestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qimen = dk.cast_qimen(QIMEN_TIME)
        cls.liuyao = dk.cast_liuyao(coin_lines=COINS, question="这件事能推进吗？",
                                    time=LIUYAO_TIME)
        cls.qpayload = dk.build_ai_payload("qimen", cls.qimen)
        cls.lpayload = dk.build_ai_payload("liuyao", cls.liuyao,
                                          question="这件事能推进吗？")


class TestBuildLocal(AITestCase):
    def test_qimen_local_draft(self):
        local = dk.build_local("qimen", self.qimen["board"])
        self.assertEqual(set(local), {"summary", "strengths", "cautions", "tips",
                                      "suggestions"})
        self.assertIn("阳遁4局·下元", local["summary"])
        self.assertIn("天禽", local["summary"])
        self.assertIn("死门", local["summary"])
        self.assertNotIn("这件事能推进吗", local["summary"])
        for key in ("strengths", "cautions", "tips"):
            self.assertIsInstance(local[key], list)
            self.assertTrue(local[key])
            self.assertTrue(all(isinstance(x, str) and x for x in local[key]))
        self.assertEqual(local["tips"], local["suggestions"] + local["tips"][2:])
        self.assertEqual(local["suggestions"], local["tips"][:2])

    def test_liuyao_local_draft_uses_chart_and_keywords(self):
        local = dk.build_local("liuyao", self.liuyao["board"], "这件事能推进吗？")
        self.assertIn("风山渐", local["summary"])
        self.assertIn("水风井", local["summary"])
        self.assertEqual(len(local["tips"]), 3)
        self.assertEqual(local["suggestions"], local["tips"][:2])
        # The question never gets echoed into the deterministic draft.
        raw = "我的邮箱 raw@example.com 这件事能推进吗？"
        local2 = dk.build_local("liuyao", self.liuyao["board"], raw)
        self.assertNotIn("raw@example.com", local2["summary"])
        self.assertNotIn("raw@example.com", "".join(local2["tips"]))

    def test_qimen_local_ignores_question(self):
        a = dk.build_local("qimen", self.qimen["board"], "完全不同的问法")
        b = dk.build_local("qimen", self.qimen["board"])
        self.assertEqual(a, b)

    def test_bad_inputs(self):
        with self.assertRaises(ValueError):
            dk.build_local("tarot", self.qimen["board"])
        with self.assertRaises(ValueError):
            dk.build_local("qimen", "not-a-board")


class TestPayloadMinimisation(AITestCase):
    def test_qimen_payload_whitelist(self):
        payload = self.qpayload
        self.assertEqual(set(payload), {"module", "board", "local"})
        self.assertEqual(payload["module"], "qimen")
        self.assertEqual(set(payload["board"]), {
            "four_pillars", "method", "xun_shou", "fu_shou", "zhi_fu", "zhi_shi",
            "center", "tian_qin", "void", "palaces", "solar_term",
        })
        self.assertEqual(payload["board"]["solar_term"], {"name": "冬至"})
        self.assertEqual(set(payload["local"]),
                         {"summary", "strengths", "cautions", "tips"})
        dumped = json.dumps(payload, ensure_ascii=False)
        for forbidden in ("2026", "12:00", "Asia/Shanghai", '"datetime"',
                          '"timezone"', '"source"', '"raw"', '"question"', '"seed"'):
            self.assertNotIn(forbidden, dumped)
        for palace in payload["board"]["palaces"]:
            self.assertNotIn("raw", palace)
            self.assertNotIn("notes", palace)

    def test_liuyao_payload_whitelist(self):
        payload = self.lpayload
        self.assertEqual(set(payload["board"]), {"chart", "analysis"})
        self.assertEqual(set(payload["board"]["chart"]),
                         {"meta", "primary", "changed"})
        dumped = json.dumps(payload, ensure_ascii=False)
        for forbidden in ("2026", "11:30", '"question"', '"seed"', '"calendar"',
                          '"time"', '"source"', '"disclaimer"'):
            self.assertNotIn(forbidden, dumped)
        self.assertNotIn("engine", payload["board"]["analysis"])
        self.assertIn("useSpirits", payload["board"]["analysis"])

    def test_professional_layer_and_ju_method_are_not_sent_to_model(self):
        qimen = dk.cast_qimen(QIMEN_TIME, ju_method="mao_shan",
                              question="这次合作如何推进？")
        qpayload = dk.build_ai_payload("qimen", qimen,
                                       question="这次合作如何推进？")
        self.assertTrue(qimen["board"]["professional"]["sections"])
        self.assertEqual(set(qpayload["board"]), {
            "four_pillars", "method", "xun_shou", "fu_shou", "zhi_fu", "zhi_shi",
            "center", "tian_qin", "void", "palaces", "solar_term",
        })
        dumped = json.dumps(qpayload, ensure_ascii=False)
        for forbidden in ('"professional"', '"ju_method"', '"disclaimer"',
                          '"highlights"', '"sections"'):
            self.assertNotIn(forbidden, dumped)

        liuyao = dk.cast_liuyao(coin_lines=COINS, time=LIUYAO_TIME,
                                question="这次合作如何推进？")
        lpayload = dk.build_ai_payload("liuyao", liuyao,
                                       question="这次合作如何推进？")
        self.assertTrue(liuyao["board"]["professional"]["sections"])
        self.assertEqual(set(lpayload["board"]), {"chart", "analysis"})
        dumped = json.dumps(lpayload, ensure_ascii=False)
        for forbidden in ('"professional"', '"disclaimer"', '"highlights"',
                          '"sections"', '"useSpirit"'):
            self.assertNotIn(forbidden, dumped)

    def test_liuyao_payload_drops_raw_question_but_ask_is_sanitised(self):
        raw = ("我的邮箱 raw@example.com，手机 13800000001，微信: wx_12345，"
               "链接 https://example.com/abc 这件事能推进吗？")
        result = dk.cast_liuyao(coin_lines=COINS, question=raw, time=LIUYAO_TIME)
        # The engine record intentionally keeps the raw question for local
        # history; only build_ai_payload is the egress boundary.
        self.assertEqual(result["board"]["question"], raw)
        payload = dk.build_ai_payload("liuyao", result, question=raw)
        dumped = json.dumps(payload, ensure_ascii=False)
        for secret in ("raw@example.com", "13800000002", "wx_12345",
                       "https://example.com/abc"):
            self.assertNotIn(secret, dumped)
        self.assertIn("〔联系方式〕", payload["context"]["ask"])
        self.assertIn("〔链接〕", payload["context"]["ask"])
        self.assertNotIn("question", payload)

    def test_question_is_capped_and_control_chars_removed(self):
        payload = dk.build_ai_payload("qimen", self.qimen, question="问" * 300)
        self.assertEqual(len(payload["context"]["ask"]), 200)
        payload2 = dk.build_ai_payload("qimen", self.qimen,
                                       question="\x00第一行\n第二行\t末尾")
        ask = payload2["context"]["ask"]
        self.assertNotIn("\x00", ask)
        self.assertEqual(ask, "第一行 第二行 末尾")

    def test_empty_question_omits_context(self):
        for q in ("", "   ", None):
            with self.subTest(q=q):
                payload = dk.build_ai_payload("qimen", self.qimen, question=q)
                self.assertNotIn("context", payload)

    def test_custom_local_is_whitelisted(self):
        local = {"summary": "本地", "strengths": ["a"], "cautions": ["b"],
                 "tips": ["c"], "suggestions": ["d"], "secret": "DO-NOT-SEND"}
        payload = dk.build_ai_payload("qimen", self.qimen, local=local)
        self.assertEqual(set(payload["local"]),
                         {"summary", "strengths", "cautions", "tips"})
        self.assertNotIn("DO-NOT-SEND", json.dumps(payload, ensure_ascii=False))
        self.assertEqual(payload["local"]["tips"], ["c"])

    def test_accepts_full_result_or_board_or_engine_artifact(self):
        a = dk.build_ai_payload("qimen", self.qimen)
        b = dk.build_ai_payload("qimen", self.qimen["board"])
        engine_artifact = {"ok": True, "module": "qimen", "board": self.qimen["board"],
                           "meta": {"timestamp": "2026-12-27T12:00:00+08:00"}}
        c = dk.build_ai_payload("qimen", engine_artifact)
        self.assertEqual(a, b)
        self.assertEqual(a, c)

    def test_bad_module_and_payload(self):
        with self.assertRaises(ValueError):
            dk.build_ai_payload("tarot", self.qimen)
        with self.assertRaises(ValueError):
            dk.build_ai_payload("qimen", "not-a-board")

    def test_build_messages_shape(self):
        messages = dk.build_messages("qimen", self.qimen, question="这件事能推进吗？")
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertIn("模块解读要点", messages[0]["content"])
        self.assertIn("值符", messages[0]["content"])
        self.assertNotIn("求职", messages[0]["content"])
        self.assertIn("脱敏后的盘面数据", messages[1]["content"])
        sent = json.loads(messages[1]["content"].split("JSON：\n", 1)[1])
        self.assertEqual(sent["context"]["ask"], "这件事能推进吗？")
        self.assertEqual(sent, dk.build_ai_payload("qimen", self.qimen,
                                                   question="这件事能推进吗？"))


class TestValidateOutput(AITestCase):
    def assertReject(self, content, reason, payload=None):
        with self.assertRaises(AIOutputError) as cm:
            dk.validate_ai_output(content, payload or self.qpayload)
        self.assertEqual(cm.exception.reason, reason)
        self.assertEqual(cm.exception.code, "ai_output_rejected")
        self.assertEqual(cm.exception.status, 422)

    def test_valid_and_fenced_and_extra_keys(self):
        out = dk.validate_ai_output(VALID, self.qpayload)
        self.assertEqual(out["summary"], SUMMARY)
        self.assertEqual(out["tips"], TIPS)
        fenced = "```json\n" + VALID + "\n```"
        self.assertEqual(dk.validate_ai_output(fenced, self.qpayload), out)
        with_prose = "说明：\n" + VALID + "\n以上，请参考。"
        self.assertEqual(dk.validate_ai_output(with_prose, self.qpayload), out)
        extra = json.dumps({"summary": SUMMARY, "tips": TIPS, "extra": 1},
                           ensure_ascii=False)
        self.assertEqual(dk.validate_ai_output(extra, self.qpayload), out)
        relaxed = "{\"summary\": " + json.dumps(SUMMARY, ensure_ascii=False) + \
            ",\n\"tips\": " + json.dumps(TIPS, ensure_ascii=False) + "}"
        # Literal newlines inside a string are tolerated by the strict=False
        # fallback, but keys/types still go through every guard.
        self.assertEqual(dk.validate_ai_output(relaxed, self.qpayload), out)

    def test_bad_json_and_shape(self):
        self.assertReject("", "empty")
        self.assertReject("   ", "empty")
        self.assertReject("not json at all", "bad-json")
        self.assertReject("[]", "not-object")
        self.assertReject("null", "not-object")
        self.assertReject(json.dumps({"summary": SUMMARY}), "keys")
        self.assertReject(json.dumps({"summary": 1, "tips": TIPS}), "keys")
        self.assertReject(json.dumps({"summary": SUMMARY, "tips": "x"}), "keys")
        self.assertReject(json.dumps({"summary": SUMMARY, "tips": TIPS[:2]}),
                          "tips")
        self.assertReject(json.dumps({"summary": SUMMARY, "tips": TIPS + ["额外一条"]}),
                          "tips")
        self.assertReject(json.dumps({"summary": SUMMARY, "tips": [1, 2, 3, 4]}),
                          "type:tips")
        self.assertReject(json.dumps({"summary": " ", "tips": TIPS}), "empty:summary")
        self.assertReject(json.dumps({"summary": SUMMARY, "tips": ["", *TIPS[1:]]}),
                          "empty:tips")
        self.assertReject(json.dumps({"summary": SUMMARY, "tips": [TIPS[0]] * 4}),
                          "duplicate-tips")
        self.assertReject(json.dumps({"summary": "A" * 2500, "tips": TIPS}),
                          "too-long:summary")
        self.assertReject(json.dumps({"summary": SUMMARY,
                                      "tips": ["字" * 221, *TIPS[1:]]}),
                          "too-long:tips")
        self.assertReject("x" * 9001, "too-long-raw")
        self.assertReject(None, "not-string")

    def test_content_guards(self):
        def with_summary(text):
            return json.dumps({"summary": text, "tips": TIPS}, ensure_ascii=False)
        self.assertReject(with_summary("核心判断\t含制表符。"), "control")
        self.assertReject(with_summary("This is entirely English."), "not-chinese")
        self.assertReject(with_summary("【核心判断】2026年12月27日之后再看。"), "date")
        self.assertReject(with_summary("【核心判断】<b>加粗</b>。"), "html")
        self.assertReject(with_summary("【核心判断】详见 https://example.com/x 。"),
                          "link")
        self.assertReject(with_summary("【核心判断】`代码` 与 **加粗**。"), "markdown")
        self.assertReject(with_summary("【核心判断】提升50%的空间。"), "percent")
        self.assertReject(with_summary("【核心判断】提升百分之五十的空间。"), "percent")
        self.assertReject(with_summary("【核心判断】请致电 13800000003 沟通。"),
                          "contact")
        self.assertReject(with_summary("【核心判断】发到 a@b.com 沟通。"), "contact")
        self.assertReject(with_summary("【核心判断】加我微信 abc_123 沟通。"), "contact")
        # Only the board's own terms may be named; a valid term from the
        # lexicon that is absent from this chart is still rejected.
        self.assertReject(with_summary("【核心判断】当前是阴遁的格局，先稳住。"),
                          "term:阴遁")

    def test_outcome_guarantees_and_soft_promises(self):
        def with_summary(text):
            return json.dumps({"summary": text, "tips": TIPS}, ensure_ascii=False)
        self.assertReject(with_summary("【核心判断】保证能成，按此执行。"),
                          "banned:保证")
        self.assertReject(with_summary("【核心判断】这件事一定能够达成。"),
                          "banned:promise")
        self.assertReject(with_summary("【核心判断】成功率很高。"), "banned:成功率")
        self.assertReject(with_summary("【核心判断】万无一失。"), "banned:万无一失")
        # A negation in the same sentence is a disclaimer, not a promise.
        safe = with_summary("【核心判断】不作绝对判断，也不保证结果，先把事实和条件核实清楚。")
        out = dk.validate_ai_output(safe, self.qpayload)
        self.assertIn("不保证结果", out["summary"])

    def test_payload_must_be_mapping(self):
        with self.assertRaises(ValueError):
            dk.validate_ai_output(VALID, "not-a-payload")


class TestInterpret(AITestCase):
    def test_success_calls_model_once_with_expected_messages(self):
        calls = []

        def fake(messages, *, max_tokens=None, timeout=None):
            calls.append((messages, max_tokens, timeout))
            return {"text": VALID, "model": "fake-model",
                    "usage": {"prompt_tokens": 10, "completion_tokens": 20},
                    "attempts": 1, "latency_ms": 123, "secret": "sk-nope"}

        res = dk.interpret("qimen", self.qimen, question="这件事能推进吗？",
                           call_model=fake)
        self.assertEqual(len(calls), 1)
        messages, max_tokens, timeout = calls[0]
        self.assertEqual(max_tokens, 1600)
        self.assertEqual(timeout, 60.0)
        self.assertEqual([m["role"] for m in messages], ["system", "user"])
        self.assertIs(res["ok"], True)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["summary"], SUMMARY)
        self.assertEqual(res["tips"], TIPS)
        self.assertIsNone(res["error"])
        self.assertEqual(res["meta"], {
            "model": "fake-model", "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            "attempts": 1, "latency_ms": 123,
        })
        self.assertEqual(res["local"], self.qpayload["local"])
        self.assertEqual(res["local"], dk.build_ai_payload("qimen", self.qimen)["local"])

    def test_local_is_kept_when_model_fails(self):
        class ProviderError(Exception):
            pass

        def boom(messages, **kwargs):
            raise ProviderError("Bearer sk-secret at https://internal.example/v1")

        res = dk.interpret("qimen", self.qimen, call_model=boom)
        self.assertIs(res["ok"], False)
        self.assertEqual(res["status"], "failed")
        self.assertIsNone(res["summary"])
        self.assertEqual(res["tips"], [])
        self.assertEqual(res["error"]["code"], "AI_CALL_FAILED")
        self.assertEqual(res["error"]["reason"], "ProviderError")
        self.assertEqual(res["error"]["message"], "模型调用失败，请稍后重试或仅使用本地摘要。")
        self.assertEqual(res["local"], dk.build_ai_payload("qimen", self.qimen)["local"])
        self.assertNotIn("sk-secret", json.dumps(res, ensure_ascii=False))
        self.assertNotIn("internal.example", json.dumps(res, ensure_ascii=False))

    def test_safe_error_code_from_adapter_is_kept(self):
        class AdapterError(Exception):
            code = "quota_exceeded"

        def boom(messages, **kwargs):
            raise AdapterError("secret-token")

        res = dk.interpret("qimen", self.qimen, call_model=boom)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["error"]["reason"], "quota_exceeded")
        self.assertNotIn("secret-token", json.dumps(res, ensure_ascii=False))

    def test_unsafe_error_code_is_not_copied(self):
        class AdapterError(Exception):
            code = "sk-secret/token"

        def boom(messages, **kwargs):
            raise AdapterError("secret-token")

        res = dk.interpret("qimen", self.qimen, call_model=boom)
        self.assertEqual(res["error"]["reason"], "AdapterError")
        self.assertNotIn("sk-secret", json.dumps(res, ensure_ascii=False))

    def test_empty_and_nonstring_responses(self):
        for raw in ({"text": "   "}, {"text": ""}, {"text": None}, ["x"], None, ""):
            with self.subTest(raw=raw):
                res = dk.interpret("qimen", self.qimen,
                                   call_model=lambda messages, **kwargs: raw)
                self.assertEqual(res["status"], "failed")
                self.assertEqual(res["error"]["code"], "AI_EMPTY_RESPONSE")
                self.assertEqual(res["error"]["reason"], "empty-response")
                self.assertEqual(res["local"],
                                 dk.build_ai_payload("qimen", self.qimen)["local"])

    def test_rejected_output_keeps_local_and_reason(self):
        bad = json.dumps({"summary": "【核心判断】保证能成。", "tips": TIPS},
                         ensure_ascii=False)
        res = dk.interpret("qimen", self.qimen,
                           call_model=lambda messages, **kwargs: {"text": bad})
        self.assertIs(res["ok"], False)
        self.assertEqual(res["status"], "rejected")
        self.assertIsNone(res["summary"])
        self.assertEqual(res["tips"], [])
        self.assertEqual(res["error"]["code"], "AI_OUTPUT_REJECTED")
        self.assertEqual(res["error"]["reason"], "banned:保证")
        self.assertEqual(res["error"]["message"], "模型输出未通过安全校验，已保留本地摘要。")
        self.assertEqual(res["local"], dk.build_ai_payload("qimen", self.qimen)["local"])

    def test_plain_text_reply_is_rejected(self):
        res = dk.interpret("qimen", self.qimen,
                           call_model=lambda messages, **kwargs: "直接一段文字")
        self.assertEqual(res["status"], "rejected")
        self.assertEqual(res["error"]["reason"], "bad-json")

    def test_bad_arguments(self):
        with self.assertRaises(ValueError):
            dk.interpret("tarot", self.qimen, call_model=lambda *a, **k: VALID)
        with self.assertRaises(ValueError):
            dk.interpret("qimen", self.qimen, call_model="not callable")

    def test_question_is_not_leaked_to_provider(self):
        raw = ("我的邮箱 raw@example.com，手机 13800000004，微信: wx_12345，"
               "链接 https://example.com/abc 这件事能推进吗？")
        captured = {}

        def fake(messages, **kwargs):
            captured["messages"] = messages
            return {"text": VALID}

        result = dk.cast_liuyao(coin_lines=COINS, question=raw, time=LIUYAO_TIME)
        res = dk.interpret("liuyao", result, question=raw, call_model=fake)
        self.assertEqual(res["status"], "ok")
        sent = json.dumps(captured["messages"], ensure_ascii=False)
        for secret in ("raw@example.com", "13800000005", "wx_12345",
                       "https://example.com/abc"):
            self.assertNotIn(secret, sent)
        self.assertIn("〔联系方式〕", sent)
        self.assertIn("〔链接〕", sent)

    def test_explicit_local_is_used(self):
        local = {"summary": "自定义本地摘要", "strengths": [], "cautions": [],
                 "tips": ["自定义提示"], "suggestions": ["不应发送"]}
        res = dk.interpret("qimen", self.qimen, local=local,
                           call_model=lambda messages, **kwargs: {"text": VALID})
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["local"]["summary"], "自定义本地摘要")
        self.assertEqual(res["local"]["tips"], ["自定义提示"])
        self.assertNotIn("suggestions", res["local"])


class TestRuntimeHygiene(unittest.TestCase):
    PACKAGE_DIR = Path(__file__).resolve().parents[1]

    def _python_runtime_files(self):
        return [p for p in self.PACKAGE_DIR.glob("*.py")]

    def test_runtime_python_has_no_job_specific_words(self):
        pattern = __import__("re").compile(
            r"求职|面试|岗位|招聘|简历|录用|录取|offer|job|Job|interview|Interview|工作")
        for path in self._python_runtime_files():
            with self.subTest(path=path.name):
                self.assertIsNone(pattern.search(path.read_text(encoding="utf-8")))

    def test_oracle_wrappers_have_no_job_specific_words(self):
        pattern = __import__("re").compile(
            r"求职|面试|岗位|招聘|简历|录用|录取|offer|job|Job|interview|Interview|工作")
        for path in (self.PACKAGE_DIR / "engines").glob("oracle_*.js"):
            with self.subTest(path=path.name):
                self.assertIsNone(pattern.search(path.read_text(encoding="utf-8")))

    def test_python_runtime_has_no_network_imports(self):
        import ast
        banned = {"urllib", "requests", "http", "httpx", "socket", "aiohttp"}
        for path in self._python_runtime_files():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module.split(".")[0]]
                for name in names:
                    self.assertNotIn(name, banned, "%s imports %s" % (path.name, name))

    def test_oracle_wrappers_do_not_use_network_apis(self):
        for path in (self.PACKAGE_DIR / "engines").glob("oracle_*.js"):
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                for needle in ("fetch(", "http.request", "https.request",
                               "net.connect", "dgram.createSocket"):
                    self.assertNotIn(needle, text)

    def test_coin_png_assets_are_present(self):
        assets = self.PACKAGE_DIR / "assets"
        for name in ("liuyao-coin-front.png", "liuyao-coin-back.png"):
            data = (assets / name).read_bytes()
            self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"), name)
            self.assertGreater(len(data), 1000)

    def test_node_js_requirement_is_documented(self):
        readme = (self.PACKAGE_DIR / "README.md").read_text(encoding="utf-8")
        # 内部 HANDOFF.md 不随公开仓库分发；README 的 Node/DIVINATION_KIT_NODE 说明仍需保留。
        self.assertIn("Node", readme)
        self.assertIn("DIVINATION_KIT_NODE", readme)


if __name__ == "__main__":
    unittest.main()
