# -*- coding: utf-8 -*-
"""R8 AI 页前端契约测试（静态契约 + 隔离 HTTP/真实规则链路，不联网、不触真实配置）.

覆盖：
  1. 静态契约：六爻/奇门「结果卡在左、AI 在右」、起卦/手工/表格上爻在上、AI 错误文案安全化、
     设置页移除每日限额并限制单次输出 1600–4096、embed 隐藏外壳样式。
  2. 隔离 HTTP：/ai 页面与 ?embed=1&autorun=1 参数可用；设置页新 payload（不含 daily_* 字段）可保存、
     旧限额字段被后端保留；单次输出越界（1000/5000）被拒；用量按「不限次数」呈现数据。
  3. 真实规则 + 本地 mock 模型链路：embed 自动诊断一次（plan/account）、模块关闭 0 调用返回 off、
     模型失败降级为 failed 且 ai.message 为安全字符串（非对象/非 [object Object]）。
"""
import json
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from test_ai_http import (  # noqa: E402
    _HttpBase, ADV, PLAN_ID, NOTICE, MODULES, SECRET_KEY, _modules,
)

ROOT = os.path.dirname(os.path.dirname(HERE))
WEB = os.path.join(ROOT, "qc_board", "web")


def _read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


class AiUiStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read("ai.html")
        cls.js = _read("ai.js")
        cls.css = _read("ai.css")

    # ---------- 布局：结果在左栏，AI 在右栏 ----------
    def test_liuyao_result_left_ai_right(self):
        h = self.html
        i_grid = h.index('id="lyGrid"')
        i_left = h.index('class="cast-col-left"', i_grid)
        i_res = h.index('id="lyResult"', i_left)
        i_right = h.index('class="cast-col-right"', i_res)
        i_ai = h.index('id="lyAI"', i_right)
        self.assertTrue(i_left < i_res < i_right < i_ai,
                        "六爻结果应位于左栏 (#lyResult)，AI 位于右栏 (#lyAI)")
        # 左栏结果容器内不预置 AI 挂载点
        left_block = h[i_left:i_right]
        self.assertIn('id="lyResult"', left_block)
        self.assertNotIn('id="lyAI"', left_block)

    def test_qimen_result_left_ai_right(self):
        h = self.html
        i_grid = h.index('id="qmGrid"')
        i_left = h.index('class="cast-col-left"', i_grid)
        i_res = h.index('id="qmResult"', i_left)
        i_right = h.index('class="cast-col-right"', i_res)
        i_ai = h.index('id="qmAI"', i_right)
        self.assertTrue(i_left < i_res < i_right < i_ai,
                        "奇门结果应位于左栏 (#qmResult)，AI 位于右栏 (#qmAI)")
        left_block = h[i_left:i_right]
        self.assertIn('id="qmResult"', left_block)
        self.assertNotIn('id="qmAI"', left_block)

    def test_js_ai_mounts_are_separate_boxes(self):
        js = self.js
        self.assertIn("if (containerId === '#lyResult') return '#lyAI';", js)
        self.assertIn("if (containerId === '#qmResult') return '#qmAI';", js)
        # 六爻/奇门结果渲染时不得把 AI 卡塞进结果容器
        self.assertIn("var aiBox = $('#lyAI');", js)

    # ---------- 起卦显示顺序：上爻在上、初爻在下 ----------
    def test_cast_manual_and_table_are_top_to_bottom(self):
        js = self.js
        self.assertIn("for (var idx = S.ly.manual.length - 1; idx >= 0; idx--)", js,
                      "手工录入行应按上爻→初爻渲染")
        self.assertIn("for (var i = defRows - 1; i >= 0; i--)", js,
                      "起卦台行应按上爻→初爻渲染")
        # R18：旧六爻表（.ly-table）已替换为卦象卡 `.ly-gua`，行序仍上爻→初爻。
        self.assertIn("for (var i = m.rows.length - 1; i >= 0; i--)", js,
                      "六爻卦象行应按上爻→初爻渲染")

    def test_tab_switch_sets_body_data_tab(self):
        self.assertIn("document.body.setAttribute('data-tab', name)", self.js)

    # ---------- AI 文案安全（不出现 [object Object]） ----------
    def test_ai_message_sanitizer_exists(self):
        js = self.js
        self.assertIn("function safeMsg(v)", js)
        self.assertIn("function aiMessageOf(rec)", js)
        # aiMessageOf 不得直接 String(ai.message) / 裸拼对象
        self.assertNotIn("String(ai.message)", js)
        self.assertNotIn("String(rec.ai.message)", js)
        self.assertIn("if (msg && typeof msg === 'object')", js)
        self.assertIn("if (code && typeof code === 'object')", js)
        # R9/R16：aiCodeText 改为先 safeMsg 归一到 raw 再输出，仍只输出安全中文码
        self.assertIn("模型返回异常（' + raw + '）", js)

    def test_err_text_never_stringifies_objects(self):
        js = self.js
        self.assertIn("function errText(err)", js)
        self.assertIn("function errMsgOf(v)", js)
        self.assertIn("if (msg && typeof msg === 'object')", js)
        # 不允许把对象直接送进 String()
        for bad in ("String(err)", "String(e)", "String(err.message)"):
            self.assertNotIn(bad, js, "禁止直接 String(%s) 产生 [object Object]" % bad)

    # ---------- 设置页：移除每日限额、保留单次输出范围 ----------
    def test_settings_has_no_daily_limit_fields(self):
        h = self.html
        self.assertNotIn('id="stDailyCalls"', h)
        self.assertNotIn('id="stDailyTokens"', h)
        # 提示文案可解释「不设每日调用 / token 上限」，但不得再有可编辑的每日限额输入项
        for label in ("每日调用上限", "每日调用次数", "每日 token 上限（", "每日次数"):
            self.assertNotIn(label, h, "设置页仍残留每日限额字段：%s" % label)
        self.assertRegex(
            h, r'id="stMaxOut"[^>]*min="1600"[^>]*max="4096"',
            "单次输出输入框应限制 1600–4096")

    def test_settings_gather_omits_daily_fields_and_validates_range(self):
        js = self.js
        self.assertIn("s.max_output_tokens = parseInt($('#stMaxOut').value, 10);", js)
        self.assertNotIn("s.daily_call_limit", js)
        self.assertNotIn("s.daily_token_limit", js)
        self.assertIn("s.max_output_tokens < 1600 || s.max_output_tokens > 4096", js)
        self.assertIn("单次最多输出需在 1600–4096 之间", js)

    def test_usage_ui_supports_unlimited(self):
        js = self.js
        self.assertIn("usage.unlimited === true", js)
        self.assertIn("不限次数", js)

    # ---------- embed 页面外壳 ----------
    def test_embed_hides_shell_and_auto_runs(self):
        css = self.css
        self.assertIn("body.embed{background:transparent", css)
        self.assertRegex(css, r"body\.embed\s+\.tabs\s*\{\s*display:none")
        self.assertRegex(css, r"body\.embed\s+\.hero[^{]*\{\s*display:none")
        js = self.js
        self.assertIn("function embedSay(txt)", js)
        self.assertIn("embed=1&autorun=1", js)
        self.assertIn("S.embed.on", js)
        self.assertIn("诊断完成 · AI 状态：", js)
        self.assertIn("diagResult", js)


class AiHttpContractTest(_HttpBase):
    # ---------- 页面与资源 ----------
    def test_ai_page_and_embed_query_served(self):
        for path in ("/ai", "/ai?embed=1&autorun=1&module=plan&adv=9876543210&ad_id=9000000000000001"):
            r = self._get(path, cookie=self.primary)
            self.assertEqual(r.status, 200, path)
            self.assertIn("/ai.js", r.text)
            self.assertIn("/ai.css", r.text)
        # 未登录跳登录页，不泄露页面
        r = self._get("/ai")
        self.assertIn(r.status, (302, 303), "未登录访问 /ai 应跳转登录")

    # ---------- 设置：新 payload（无 daily_*）可保存；旧限额保留 ----------
    def test_settings_save_without_daily_fields_preserves_old_limits(self):
        # 1) 旧配置显式写每日限额
        self._ok(self._configure(extra={"daily_call_limit": 7, "daily_token_limit": 5000}))
        before = self._settings_get(self.primary)["settings"]
        self.assertEqual(before["daily_call_limit"], 7)
        self.assertEqual(before["daily_token_limit"], 5000)
        # 2) 新版设置页提交：不含 daily_* 字段、max_output_tokens 在范围内
        body = {
            "provider": "deepseek",
            "base_url": "https://api.example.test/v1",
            "model": "fake-model",
            "auth_mode": "bearer",
            "allow_local": False,
            "timeout_sec": 30,
            "max_output_tokens": 2048,
            "api_key": SECRET_KEY,
            "notice_ack_version": NOTICE,
            "modules": _modules(("plan",)),
        }
        for k in ("daily_call_limit", "daily_token_limit"):
            self.assertNotIn(k, body)
        saved = self._ok(self._settings_post(body))["settings"]
        self.assertEqual(saved["max_output_tokens"], 2048)
        self.assertTrue(saved.get("configured"))
        self.assertNotIn(SECRET_KEY, json.dumps(saved, ensure_ascii=False))
        after = self._settings_get(self.primary)["settings"]
        # 旧限额字段被后端保留（UI 不再展示/修改），且用量按「不限次数」呈现
        self.assertEqual(after["daily_call_limit"], 7)
        self.assertEqual(after["daily_token_limit"], 5000)
        usage = after.get("usage") or {}
        self.assertIs(usage.get("unlimited"), True)
        self.assertIsNone(usage.get("limits"))
        self.assertNotIn(SECRET_KEY, json.dumps(after, ensure_ascii=False))

    def test_max_output_tokens_bounds(self):
        # R16：输出上限提到 1600–16384（默认仍 2048）；后端负责拒绝越界值。
        for bad in (1000, 1599, 16385, 20000):
            r = self._settings_post({
                "provider": "deepseek", "base_url": "https://api.example.test/v1",
                "model": "fake-model", "auth_mode": "bearer", "max_output_tokens": bad,
                "api_key": SECRET_KEY, "notice_ack_version": NOTICE,
                "modules": _modules(("plan",)),
            })
            self._err(r, 400)
            self.assertEqual(r.json()["error"]["code"], "bad_request")
        # 越界提交后旧的有效配置保持不变
        kept = self._settings_get(self.primary)["settings"]
        self.assertEqual(kept["max_output_tokens"], 2048)
        for good in (1600, 4096, 5000, 16384):
            j = self._ok(self._settings_post({
                "provider": "deepseek", "base_url": "https://api.example.test/v1",
                "model": "fake-model", "auth_mode": "bearer", "max_output_tokens": good,
                "api_key": SECRET_KEY, "notice_ack_version": NOTICE,
                "modules": _modules(("plan",)),
            }))["settings"]
            self.assertEqual(j["max_output_tokens"], good)

    # ---------- embed 自动诊断（与 ai.js runEmbedAuto 相同的请求） ----------
    def test_embed_autorun_plan_calls_model_once_and_returns_ok(self):
        self._configure(enabled=("plan",), auto=False)
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            j = self._ok(self._interpret({
                "module": "plan", "target": {"adv": ADV, "ad_id": int(PLAN_ID)},
            }))
        self.assertEqual(len(calls), 1, "embed 自动诊断应恰好调用模型一次")
        self.assertEqual(calls[0]["module"], "plan")
        self.assertTrue(j["ai_status"] in ("ok",), "期望 ok，实际 %s" % j["ai_status"])
        ai = j["ai"]
        self.assertEqual(ai["status"], "ok")
        self.assertIs(ai["validated"], True)
        self.assertTrue(ai["narrative"]["summary"])
        # 前端 embedBar 文案：诊断完成 · AI 状态：ok
        self.assertEqual(j["ai_status"], "ok")

    def test_embed_autorun_account_calls_model_once(self):
        self._configure(enabled=("account",), auto=False)
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            j = self._ok(self._interpret({"module": "account", "target": {"adv": ADV}}))
        self.assertEqual(len(calls), 1, "account 自动诊断应恰好调用模型一次")
        self.assertEqual(calls[0]["module"], "account")
        self.assertEqual(j["ai_status"], "ok")

    def test_embed_module_off_no_model_call_and_off_status(self):
        self._configure(enabled=(), auto=False)
        calls = []
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(calls=calls)):
            r = self._interpret({"module": "plan", "target": {"adv": ADV, "ad_id": int(PLAN_ID)}})
        self.assertEqual(r.status, 200, r.text[:300])
        j = r.json()
        self.assertEqual(calls, [], "模块关闭不得调用模型")
        self.assertEqual(j["ai_status"], "off")
        rec = j.get("record") or {}
        # 前端在 record 无 artifact 时走 renderDiagClosed 占位，不渲染 AI 卡
        art = rec.get("artifact") if isinstance(rec, dict) else None
        if art:
            self.assertNotEqual(rec.get("ai_status"), "ok")

    def test_embed_model_failure_safe_message_not_object(self):
        self._configure(enabled=("plan",), auto=False)
        exc = ai_core.AIError("http_500")
        exc.attempted = True
        exc.attempts = 2
        exc.latency_ms = 450
        with mock.patch.object(ai_core, "invoke_model",
                               side_effect=self._fake_invoke(raises=exc)):
            j = self._ok(self._interpret({
                "module": "plan", "target": {"adv": ADV, "ad_id": int(PLAN_ID)},
            }))
        ai = j["ai"]
        self.assertEqual(j["ai_status"], "failed")
        self.assertEqual(ai["status"], "failed")
        self.assertEqual(ai["fallback_reason"], "http_500")
        self.assertIs(ai["validated"], False)
        # 前端 aiMessageOf 依据 ai.message / fallback_reason 渲染：必须是安全字符串
        self.assertIsInstance(ai.get("message"), str)
        self.assertTrue(ai["message"].strip())
        self.assertNotIn("[object Object]", json.dumps(j, ensure_ascii=False))
        self.assertNotIn("Traceback", json.dumps(j, ensure_ascii=False))
        # R16：模型失败就是没成功，不再产出本地规则叙事。
        self.assertIsNone(ai["narrative"])
        self.assertIn("未生成解读", ai["message"])
        # AI 解读块不得再出现本地规则兜底；盘面 artifact.display 里的「本地规则」
        # 仅描述诊断计算来源，不属于 AI 解读内容。
        self.assertNotIn("本地规则", json.dumps(ai, ensure_ascii=False))
        self.assertNotIn("已降级", json.dumps(j, ensure_ascii=False))

    def test_interpret_bad_target_is_structured_error_not_html(self):
        self._configure(enabled=("plan",), auto=False)
        r = self._interpret({"module": "plan", "target": {"adv": ADV}})
        self.assertEqual(r.status, 400, r.text[:300])
        j = r.json()
        self.assertFalse(j.get("ok"))
        err = j.get("error") or {}
        self.assertIsInstance(err.get("message"), str)
        self.assertTrue(err["message"].strip())
        self.assertNotIn("[object Object]", r.text)


# 延迟导入：test_ai_http 导入时已把仓库根加入 sys.path
from test_ai_http import ai_core  # noqa: E402


if __name__ == "__main__":
    unittest.main(verbosity=2)
