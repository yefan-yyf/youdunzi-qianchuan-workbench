# -*- coding: utf-8 -*-
"""R9/R16 AI 解读卡错误文案与设置说明回归（静态契约 + 可选 Node 行为测试；不联网、不触真实配置）.

R16 契约：AI 解读没成功就直说没成功，不再展示任何“本地规则结论 / 本地规则摘要 / 已降级 / 已改用本地”。
覆盖：
  1. rejected 卡：展示后台原始 ai.message（或旧记录的错误码中文兜底）作为原因，按 rejection_codes /
     fallback_reason 给出针对性提示；即使旧记录还带着 local_template narrative 也绝不渲染；
     校验码不丢失；重试按钮在模块开启时存在。
  2. failed 卡：明确“失败 · 未生成解读”，展示可读原因；旧记录只有 fallback_reason='truncated' 时
     得到“模型这次输出过长，没有完整返回，本次未生成解读。请重试。”；不渲染任何 narrative。
  3. 旧 local_fallback 记录按失败处理；ok 但 narrative 缺失 / source 非 ai_validated 也不展示旧本地文本。
  4. ai.message / code / fallback_reason 为对象或畸形值时绝不输出 [object Object]；HTML 一律转义。
  5. 设置页 max_output_tokens 说明与 R9 后端一致：自有 Key 自动 4096；共享模型按设置（建议 4096）。
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
WEB = os.path.join(ROOT, "qc_board", "web")

BUNDLED_NODE = "/opt/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node"

# 任何用户可见位置都不该再出现这些旧文案
FORBIDDEN_LOCAL_COPY = (
    "本地规则结论",
    "本地规则摘要",
    "已改用本地",
    "已降级",
    "改用本地规则",
    "参考本地规则",
    "本地回退",
    "· 本地",
)


def _read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


def _branch(js, start_marker, end_marker):
    """取 ai.js 中两个标记之间的源码（仅用于静态切片断言，按出现顺序配对）。"""
    i = js.index(start_marker)
    j = js.index(end_marker, i + len(start_marker))
    return js[i:j]


def _node_bin():
    candidates = [
        os.environ.get("NODE_BIN"),
        shutil.which("node"),
        BUNDLED_NODE,
        os.path.expanduser("~/.dsh/dsh-runtimes/dsh-primary-runtime/dependencies/node/bin/node"),
    ]
    for p in candidates:
        if p and os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    return None


class AiErrorCopyStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = _read("ai.html")
        cls.js = _read("ai.js")
        cls.css = _read("ai.css")

    # ---------- rejected 卡：真实原因 + 针对性提示，不再展示本地内容 ----------
    def test_rejected_branch_shows_real_reason_and_targeted_hint(self):
        b = _branch(
            self.js,
            "} else if (status === 'rejected') {",
            "} else if (status === 'failed' || status === 'ok' || status === 'local_fallback') {",
        )
        # 明确“未通过校验 / 未生成解读”，不再出现降级/本地摘要
        self.assertIn("未通过校验 · 未生成解读", b)
        self.assertIn("模型输出未通过校验，本次未生成解读", b)
        for bad in FORBIDDEN_LOCAL_COPY:
            self.assertNotIn(bad, b)
        self.assertNotIn("narrativeHTML(narr)", b)
        self.assertNotIn("本地规则", b)
        # 重试按钮在模块开启时存在
        self.assertIn('data-ai-regen="1"', b)
        self.assertIn("重试 AI 解读", b)
        self.assertNotIn("重新生成 AI 解读", b)
        # 展示后台原始 msg 作为可读原因（转义后输出）
        self.assertIn("var msg = aiMessageOf(rec);", self.js)
        self.assertIn("原因：' + esc(tail(msg", b)
        self.assertIn("模型输出未通过校验，本次未生成解读", b)
        # 针对性提示 + 校验码披露
        self.assertIn("aiRejectCodesOf(rec)", b)
        self.assertIn("aiRejectHintOf(codes)", b)
        self.assertIn("esc(hint)", b)
        self.assertIn("ai-rej-codes", b)
        self.assertIn("校验码：", b)
        self.assertIn("codes.map", b)
        self.assertIn("esc(c)", b)
        # 旧的一刀切归咎文案已从 rejected 分支移除
        for forbidden in ("盘外字段", "不实数字", "不符口径", "输出含盘外字段"):
            self.assertNotIn(forbidden, b)

    def test_reject_hint_table_is_targeted_and_old_blame_removed(self):
        js = self.js
        for code in ("banned_phrase", "banned_term", "unsupported_claim", "bad_evidence",
                     "schema", "invalid_json", "tone_mismatch"):
            self.assertRegex(js, r"\b" + code + r":\s*'")
        # banned_phrase 提示针对“绝对化/承诺性表述”，引导重试，不再说盘外字段/不实数字/本地摘要
        self.assertIn(
            "banned_phrase: '模型这次用了过于绝对/承诺性的说法，系统已拦下；点“重试 AI 解读”再试一次。'",
            js,
        )
        self.assertIn("AI_REJECT_DEFAULT_HINT", js)
        self.assertIn("AI_REJECT_REASON", js)
        hints = _branch(js, "var AI_REJECT_HINTS = {", "var AI_REJECT_DEFAULT_HINT")
        for forbidden in ("盘外字段", "不实数字", "不符口径", "本地规则", "已改用", "降级", "参考本地"):
            self.assertNotIn(forbidden, hints)
        self.assertIn("模型输出未通过校验，本次未生成解读；点“重试 AI 解读”再试一次。", js)
        # 旧静态拒收句与“不实数字”字样不再残留在任何卡片文案/注释里
        self.assertNotIn("输出含盘外字段 / 不实数字 / 不符口径", js)
        self.assertNotIn("不实数字", js)
        for bad in FORBIDDEN_LOCAL_COPY:
            self.assertNotIn(bad, js)
        self.assertNotIn("本地规则", js)
        # 旧 AI 状态/原因表不能再引导用户看本地内容
        tables = _branch(js, "var AI_REJECT_REASON = {", "function aiCodeText(code)")
        for bad in FORBIDDEN_LOCAL_COPY + ("本地规则", "参考本地"):
            self.assertNotIn(bad, tables)
        # ok 分支的正常校验提示保留（只在 rejected 分支去掉误伤归咎）
        self.assertIn("无盘外字段", js)

    def test_reject_codes_keep_all_codes_and_legacy_fallback(self):
        js = self.js
        self.assertIn("function aiRejectCodesOf(rec)", js)
        self.assertIn("var raw = ai.rejection_codes;", js)
        self.assertIn("if (Array.isArray(raw))", js)
        self.assertIn("add(ai.rejection_code);", js)
        self.assertIn("add(ai.fallback_reason);", js)
        self.assertIn("add(ai.code);", js)
        self.assertIn("add(ai.error_code);", js)
        self.assertIn("function aiRejectHintOf(codes)", js)
        self.assertIn("AI_REJECT_HINTS.invalid_json", js)
        self.assertIn("AI_REJECT_HINTS.schema", js)

    # ---------- failed 卡：可读 + 可重试 + 截断兜底，不渲染 narrative ----------
    def test_failed_branch_readable_and_retryable(self):
        b = _branch(
            self.js,
            "} else if (status === 'failed' || status === 'ok' || status === 'local_fallback') {",
            "} else { // off",
        )
        self.assertIn("失败 · 未生成解读", b)
        self.assertIn("本次没有成功生成 AI 解读", b)
        self.assertIn("重试 AI 解读", b)
        self.assertIn('data-ai-regen="1"', b)
        self.assertIn("esc(failMsg)", b)
        self.assertIn("本次未生成解读，请重试。", b)
        self.assertIn("AI_FAIL_DEFAULT", self.js)
        # 失败卡绝不渲染 narrative（旧 local_template 也不行），不再拼“模型调用失败：”前缀
        self.assertNotIn("narrativeHTML(narr)", b)
        self.assertNotIn("已降级", b)
        self.assertNotIn("模型调用失败：", b)
        self.assertNotIn("暂未返回具体原因", b)
        self.assertNotIn("（未返回原因）", b)
        self.assertNotIn("[object Object]", b)
        for bad in FORBIDDEN_LOCAL_COPY:
            self.assertNotIn(bad, b)
        self.assertNotIn("本地规则", b)

    def test_truncated_fallback_hint_matches_contract(self):
        js = self.js
        self.assertIn(
            "AI_TRUNC_FALLBACK = '模型这次输出过长，没有完整返回，本次未生成解读。请重试。'",
            js,
        )
        self.assertIn("if (/trunc|max.?tokens|length|截断/i.test(k)) return AI_TRUNC_FALLBACK;", js)
        # fallback_reason / code 路径必须走 aiCodeText，旧历史只有 truncated 也能得到可读提示
        self.assertIn("if (code) return aiCodeText(code);", js)
        self.assertIn("if (fr) return aiCodeText(fr);", js)
        self.assertIn("AI_FAIL_DEFAULT = '本次未生成解读，请重试。'", js)

    # ---------- [object Object] 防护 ----------
    def test_ai_message_never_stringifies_objects(self):
        js = self.js
        self.assertIn("function safeMsg(v)", js)
        self.assertIn("function aiMessageOf(rec)", js)
        self.assertIn("function aiCodeText(code)", js)
        self.assertIn("if (msg && typeof msg === 'object')", js)
        self.assertIn("if (code && typeof code === 'object')", js)
        for bad in (
            "String(ai.message)",
            "String(rec.ai.message)",
            "String(ai.fallback_reason)",
            "String(ai.code)",
            "'[object Object]'",
        ):
            self.assertNotIn(bad, js)

    def test_legacy_local_fallback_mapped_to_failed(self):
        js = self.js
        # aiStatusOf 把旧 local_fallback 归一为 failed；卡片不再有单独的“未调用 + 本地摘要”分支
        self.assertIn("if (st === 'local_fallback') return 'failed';", js)
        self.assertIn("status === 'failed' || status === 'ok' || status === 'local_fallback'", js)
        self.assertNotIn("} else if (status === 'local_fallback') {", js)
        self.assertNotIn("未调用模型：' + esc(msg", js)
        self.assertNotIn("'· 本地'", js)
        # 列表标签：旧 local_fallback 走 failed → “· 失败”
        rec_row = _branch(js, "function recRow(rec) {", "// R15：历史记录的上下文文案")
        self.assertIn("var aiSt = aiStatusOf(rec);", rec_row)
        self.assertIn("'· 失败'", rec_row)
        self.assertNotIn("'· 本地'", rec_row)
        self.assertNotIn("local_fallback", rec_row)

    def test_ok_narrative_only_rendered_when_ai_validated(self):
        js = self.js
        self.assertIn("function aiNarrOk(rec)", js)
        self.assertIn("narr.source === 'ai_validated'", js)
        self.assertIn("var narrOk = !!(status === 'ok' && narr && narr.source === 'ai_validated');", js)
        self.assertIn("if (status === 'ok' && narrOk) {", js)
        card = _branch(js, "function aiCardHTML(rec, module) {", "// module: 'liuyao' | 'qimen' | 'plan' | 'account'")
        # ok 卡之外不得再出现 narrativeHTML(narr)；只有 ok+ai_validated 分支渲染
        self.assertEqual(card.count("narrativeHTML(narr)"), 1)

    # ---------- 设置页：4096 口径说明 ----------
    def test_settings_copy_explains_own_4096_and_shared_setting(self):
        h = self.html
        self.assertIn("自有 Key 解读自动使用 4096；共享模型按此上限，建议 4096", h)
        self.assertIn("自有 Key 解读自动使用 4096 tokens", h)
        self.assertIn("共享模型按下方「单次最多输出」上限设置", h)
        self.assertIn("共享模型上限", h)
        # 旧口径（只提 1600–4096 / 默认 2048，不区分 own/shared）已移除
        self.assertNotIn("结构化解读建议 ≥2048", h)
        self.assertNotIn("单次最多输出 token（1600–4096，默认 2048）", h)
        self.assertNotIn("单次最多输出 1600–4096 tokens", h)
        # 输入框仍是合法范围与合法默认值
        m = re.search(r'<input[^>]*id="stMaxOut"[^>]*>', h)
        self.assertIsNotNone(m)
        tag = m.group(0)
        self.assertLess(tag.index('min="1600"'), tag.index('max="4096"'))
        vm = re.search(r'value="(\d+)"', tag)
        self.assertIsNotNone(vm)
        self.assertTrue(1600 <= int(vm.group(1)) <= 4096)

    def test_settings_validation_and_daily_fields_contract_kept(self):
        js = self.js
        self.assertIn("s.max_output_tokens = parseInt($('#stMaxOut').value, 10);", js)
        self.assertIn("单次最多输出需在 1600–4096 之间", js)
        self.assertIn("$('#stMaxOut').value = s.max_output_tokens || 2048;", js)

    # ---------- 样式 ----------
    def test_error_copy_styles_exist(self):
        css = self.css
        for sel in (
            ".ai-card .ai-strip-reason",
            ".ai-card.rejected .ai-strip-hint",
            ".ai-rej-codes",
            ".ai-rej-codes code",
        ):
            self.assertIn(sel, css)


_NODE_HARNESS = r'''
'use strict';
var fs = require('fs');
var src = fs.readFileSync(process.argv[2], 'utf8');
function between(a, b) {
  var i = src.indexOf(a);
  if (i < 0) throw new Error('missing start: ' + a);
  var j = src.indexOf(b, i);
  if (j < 0) throw new Error('missing end: ' + b);
  return src.slice(i, j);
}
var code = [
  "'use strict';",
  between("function esc(s)", "function el(tag, attrs, html)"),
  between("function pick(obj, keys, dflt)", "function fmtTime(iso)"),
  between("var ERR_TEXT = {", "function httpMsg(status)"),
  between("function aiStatusOf(rec)", "/* ============================ 结果通用渲染"),
  between("function isLiuYao(rec)", "function interpretPayload(module, rec)"),
  "var S = { settings: { modules: { plan: { enabled: true }, account: { enabled: true }, liuyao: { enabled: true }, qimen: { enabled: true } } } };",
  "return { aiMessageOf: aiMessageOf, aiRejectCodesOf: aiRejectCodesOf, aiRejectHintOf: aiRejectHintOf, aiCardHTML: aiCardHTML, aiCodeText: aiCodeText, aiStatusOf: aiStatusOf, setModule: function (m, v) { S.settings.modules[m].enabled = v; } };"
].join('\n');
var api = new Function(code)();

var LOCAL = {
  source: 'local_template',
  summary: '本地规则摘要：建议先观察两天再决定是否加价。',
  observations: [{ text: '点击率偏低，先优化素材', evidence: ['E1'] }],
  next_steps: ['先观察两天'],
  caveat: '不构成投放承诺'
};
var out = {};
function run(name, rec, module) {
  var m = module || 'plan';
  out[name] = {
    html: api.aiCardHTML(rec, m),
    msg: api.aiMessageOf(rec),
    codes: api.aiRejectCodesOf(rec),
    hint: api.aiRejectHintOf(api.aiRejectCodesOf(rec)),
    status: api.aiStatusOf(rec)
  };
}

run('rejected_banned_phrase', {
  kind: 'plan', ai_status: 'rejected',
  ai: {
    status: 'rejected',
    message: '模型输出包含绝对化或承诺性表述，本次未通过校验，未生成解读。',
    fallback_reason: 'banned_phrase',
    rejection_codes: ['banned_phrase'],
    narrative: LOCAL
  }
});
run('rejected_multi_codes', {
  kind: 'plan', ai_status: 'rejected',
  ai: {
    status: 'rejected',
    message: '模型输出包含缺乏证据支持的结论，本次未通过校验，未生成解读。',
    fallback_reason: 'unsupported_claim',
    rejection_codes: ['unsupported_claim', 'bad_evidence'],
    narrative: LOCAL
  }
});
run('rejected_old_fallback_only', {
  kind: 'plan', ai_status: 'rejected',
  ai: { status: 'rejected', fallback_reason: 'banned_phrase', narrative: LOCAL }
});
run('rejected_message_object', {
  kind: 'plan', ai_status: 'rejected',
  ai: {
    status: 'rejected',
    message: { message: '模型输出含不允许的表述', detail: 'ignored' },
    rejection_codes: ['banned_term'],
    narrative: LOCAL
  }
});
run('rejected_empty', {
  kind: 'plan', ai_status: 'rejected',
  ai: { status: 'rejected', narrative: LOCAL }
});
run('rejected_no_narrative', {
  kind: 'plan', ai_status: 'rejected',
  ai: { status: 'rejected', fallback_reason: 'schema', narrative: null }
});
run('rejected_xss', {
  kind: 'plan', ai_status: 'rejected',
  ai: {
    status: 'rejected',
    message: '<img src=x onerror=alert(1)>',
    rejection_codes: ['<b>bad</b>'],
    narrative: LOCAL
  }
});
run('failed_truncated_backend_msg', {
  kind: 'plan', ai_status: 'failed',
  ai: {
    status: 'failed',
    message: '模型这次输出过长，没有完整返回，本次未生成解读。请重试。',
    fallback_reason: 'truncated',
    narrative: LOCAL
  }
});
run('failed_truncated_old_fallback', {
  kind: 'plan', ai_status: 'failed',
  ai: { status: 'failed', fallback_reason: 'truncated', narrative: LOCAL }
});
run('failed_message_object', {
  kind: 'plan', ai_status: 'failed',
  ai: {
    status: 'failed',
    message: { foo: 'bar' },
    code: { code: 'timeout' },
    narrative: LOCAL
  }
});
run('failed_empty', {
  kind: 'plan', ai_status: 'failed',
  ai: { status: 'failed', narrative: LOCAL }
});
run('failed_xss', {
  kind: 'plan', ai_status: 'failed',
  ai: {
    status: 'failed',
    message: '<script>alert(1)</script>',
    narrative: LOCAL
  }
});
run('failed_not_configured_backend_msg', {
  kind: 'plan', ai_status: 'failed',
  ai: {
    status: 'failed',
    message: '尚未配置模型 Key，未生成解读。请先到 AI 设置中配置后再试。',
    fallback_reason: 'not_configured',
    narrative: LOCAL
  }
});
run('local_fallback_old_reason', {
  kind: 'plan', ai_status: 'local_fallback',
  ai: { status: 'local_fallback', fallback_reason: 'canonical_incomplete', narrative: LOCAL }
});
run('local_fallback_only_status', {
  kind: 'plan',
  ai: { status: 'local_fallback', narrative: LOCAL }
});
run('ok_branch', {
  kind: 'plan', ai_status: 'ok',
  ai: { status: 'ok', message: '', narrative: { source: 'ai_validated', summary: 'AI 校验通过的解读。' } }
});
run('ok_local_template', {
  kind: 'plan', ai_status: 'ok',
  ai: { status: 'ok', message: '', narrative: LOCAL }
});
run('ok_local_template_plain', {
  kind: 'plan', ai_status: 'ok',
  ai: { status: 'ok', narrative: { source: 'local_template', summary: '本地回退摘要：先观察两天。' } }
});
run('ok_missing_narrative', {
  kind: 'plan', ai_status: 'ok',
  ai: { status: 'ok', message: '' }
});
run('ok_missing_source', {
  kind: 'plan', ai_status: 'ok',
  ai: { status: 'ok', narrative: { summary: '无来源的旧摘要文本' } }
});
run('off_branch', {
  kind: 'plan', ai_status: 'off',
  ai: { status: 'off' }
});
api.setModule('account', false);
run('rejected_disabled_module', {
  kind: 'account', ai_status: 'rejected',
  ai: {
    status: 'rejected',
    message: '模型输出格式不符合要求，本次未通过校验，未生成解读。',
    fallback_reason: 'schema',
    narrative: LOCAL
  }
}, 'account');
run('failed_disabled_module', {
  kind: 'account', ai_status: 'failed',
  ai: { status: 'failed', message: '模型调用失败，请稍后重试。', narrative: LOCAL }
}, 'account');
api.setModule('account', true);

out.__code__ = {
  trunc: api.aiCodeText('truncated'),
  http: api.aiCodeText('http_502'),
  unknown: api.aiCodeText('weird_code_xyz'),
  text: api.aiCodeText('这是一段普通的中文说明'),
  quota: api.aiCodeText('quota_exceeded'),
  not_configured: api.aiCodeText('not_configured'),
  canonical_incomplete: api.aiCodeText('canonical_incomplete'),
  token_limit_exceeded: api.aiCodeText('token_limit_exceeded'),
  state_corrupt: api.aiCodeText('state_corrupt'),
  model_error: api.aiCodeText('model_error')
};
process.stdout.write(JSON.stringify(out));
'''


class AiErrorCopyBehaviorTest(unittest.TestCase):
    """用 ai.js 真实函数（Node 沙箱拼接抽取）验证卡片渲染结果，不依赖浏览器。"""

    @classmethod
    def setUpClass(cls):
        node = _node_bin()
        cls.data = None
        if not node:
            return
        with tempfile.TemporaryDirectory(prefix="qc_ai_r9_") as tmp:
            script = os.path.join(tmp, "harness.js")
            with open(script, "w", encoding="utf-8") as f:
                f.write(_NODE_HARNESS)
            proc = subprocess.run(
                [node, script, os.path.join(WEB, "ai.js")],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
            )
        if proc.returncode != 0:
            raise AssertionError(
                "node harness failed: " + proc.stderr.decode("utf-8", "replace")
            )
        cls.data = json.loads(proc.stdout.decode("utf-8"))

    def setUp(self):
        if not self.data:
            self.skipTest("node not available")

    def _clean(self, html):
        self.assertNotIn("[object Object]", html)
        self.assertNotIn("undefined", html)
        self.assertNotIn("NaN", html)

    def _assert_no_local(self, html, *extra):
        for bad in FORBIDDEN_LOCAL_COPY + extra:
            self.assertNotIn(bad, html)
        # 旧本地 narrative 的正文绝不出现
        self.assertNotIn("本地规则摘要：建议先观察两天", html)
        self.assertNotIn("点击率偏低，先优化素材", html)
        self.assertNotIn("本地回退摘要", html)

    # ---------- rejected ----------
    def test_rejected_banned_phrase_card(self):
        r = self.data["rejected_banned_phrase"]
        html = r["html"]
        self.assertIn('class="ai-card rejected"', html)
        self.assertIn("未通过校验 · 未生成解读", html)
        self.assertIn("原因：模型输出包含绝对化或承诺性表述，本次未通过校验，未生成解读。", html)
        self.assertIn("过于绝对/承诺性的说法", html)
        self.assertIn("重试 AI 解读", html)
        self.assertIn('data-ai-regen="1"', html)
        self.assertIn("校验码：", html)
        self.assertIn("<code>banned_phrase</code>", html)
        # 即使旧记录带着 local_template narrative，也绝不渲染
        self.assertNotIn("ai-narr", html)
        self._assert_no_local(html)
        # 不再一刀切归咎
        for forbidden in ("盘外字段", "不实数字", "不符口径", "重新生成 AI 解读"):
            self.assertNotIn(forbidden, html)
        self._clean(html)
        self.assertEqual(r["msg"], "模型输出包含绝对化或承诺性表述，本次未通过校验，未生成解读。")
        self.assertEqual(r["codes"], ["banned_phrase"])
        self.assertEqual(r["status"], "rejected")
        self.assertIn("过于绝对/承诺性", r["hint"])
        self.assertNotIn("证据", r["hint"])

    def test_rejected_multiple_codes_not_swallowed(self):
        r = self.data["rejected_multi_codes"]
        html = r["html"]
        self.assertEqual(r["codes"], ["unsupported_claim", "bad_evidence"])
        self.assertIn("<code>unsupported_claim</code>", html)
        self.assertIn("<code>bad_evidence</code>", html)
        self.assertIn("原因：模型输出包含缺乏证据支持的结论", html)
        # 两个码各自的针对性提示都出现
        self.assertIn("缺乏证据支持的结论（口径不符）", html)
        self.assertIn("证据在本次盘面中找不到", html)
        self.assertIn("重试 AI 解读", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_rejected_old_history_with_only_fallback_reason(self):
        r = self.data["rejected_old_fallback_only"]
        html = r["html"]
        self.assertEqual(r["msg"], "模型输出包含绝对化或承诺性表述，本次未通过校验，未生成解读。")
        self.assertIn("原因：模型输出包含绝对化或承诺性表述，本次未通过校验，未生成解读。", html)
        self.assertIn("过于绝对/承诺性的说法", html)
        self.assertIn("<code>banned_phrase</code>", html)
        self.assertIn("重试 AI 解读", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_rejected_message_object_never_prints_object_object(self):
        r = self.data["rejected_message_object"]
        html = r["html"]
        self.assertEqual(r["msg"], "模型输出含不允许的表述")
        self.assertIn("原因：模型输出含不允许的表述。", html)
        self.assertIn("模型这次用了不允许的表述", html)
        self.assertNotIn("[object Object]", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_rejected_empty_message_gets_neutral_copy(self):
        r = self.data["rejected_empty"]
        html = r["html"]
        self.assertEqual(r["msg"], "")
        self.assertIn("原因：模型输出未通过校验，本次未生成解读。", html)
        self.assertIn("模型输出未通过校验，本次未生成解读；点“重试 AI 解读”再试一次。", html)
        self.assertIn("重试 AI 解读", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_rejected_without_narrative_still_retryable(self):
        r = self.data["rejected_no_narrative"]
        html = r["html"]
        self.assertIn("原因：模型输出格式不符合要求，本次未通过校验，未生成解读。", html)
        self.assertIn("模型输出格式不符合要求", html)
        self.assertIn("重试 AI 解读", html)
        self.assertNotIn("ai-narr", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_rejected_escapes_html_from_message_and_codes(self):
        r = self.data["rejected_xss"]
        html = r["html"]
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)
        self.assertNotIn("<img src=x", html)
        self.assertIn("<code>&lt;b&gt;bad&lt;/b&gt;</code>", html)
        self.assertNotIn("<b>bad</b>", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_rejected_disabled_module_hides_button_but_keeps_reason(self):
        r = self.data["rejected_disabled_module"]
        html = r["html"]
        self.assertIn("原因：模型输出格式不符合要求，本次未通过校验，未生成解读。", html)
        self.assertIn("模型输出格式不符合要求", html)
        self.assertNotIn("data-ai-regen", html)
        self.assertNotIn("<button", html)
        self._assert_no_local(html)
        self._clean(html)

    # ---------- failed ----------
    def test_failed_truncated_backend_message_and_retry(self):
        r = self.data["failed_truncated_backend_msg"]
        html = r["html"]
        self.assertIn('class="ai-card failed"', html)
        self.assertIn("失败 · 未生成解读", html)
        self.assertIn("模型这次输出过长，没有完整返回，本次未生成解读。请重试。", html)
        # 不再叠加“模型调用失败：”前缀，也不重复追加句号
        self.assertNotIn("模型调用失败：", html)
        self.assertNotIn("。。", html)
        self.assertIn("重试 AI 解读", html)
        self.assertIn('data-ai-regen="1"', html)
        self.assertNotIn("重新生成 AI 解读", html)
        self.assertNotIn("ai-narr", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_failed_not_configured_backend_message(self):
        r = self.data["failed_not_configured_backend_msg"]
        html = r["html"]
        self.assertIn("失败 · 未生成解读", html)
        self.assertIn("尚未配置模型 Key，未生成解读。请先到 AI 设置中配置后再试。", html)
        self.assertIn("重试 AI 解读", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_failed_old_truncated_fallback_reason_only(self):
        r = self.data["failed_truncated_old_fallback"]
        html = r["html"]
        self.assertEqual(r["msg"], "模型这次输出过长，没有完整返回，本次未生成解读。请重试。")
        self.assertIn("模型这次输出过长，没有完整返回，本次未生成解读。请重试。", html)
        self.assertIn("失败 · 未生成解读", html)
        self.assertIn("重试 AI 解读", html)
        self.assertIn('data-ai-regen="1"', html)
        self.assertNotIn("ai-narr", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_failed_object_message_and_code_readable(self):
        r = self.data["failed_message_object"]
        html = r["html"]
        self.assertEqual(r["msg"], "模型请求超时")
        self.assertIn("模型请求超时。", html)
        self.assertNotIn("模型调用失败：", html)
        self.assertIn("重试 AI 解读", html)
        self.assertNotIn("ai-narr", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_failed_empty_message_readable(self):
        r = self.data["failed_empty"]
        html = r["html"]
        self.assertEqual(r["msg"], "")
        self.assertIn("失败 · 未生成解读", html)
        self.assertIn("本次未生成解读，请重试。", html)
        self.assertIn("重试 AI 解读", html)
        self.assertIn('data-ai-regen="1"', html)
        self.assertNotIn("（未返回原因）", html)
        self.assertNotIn("ai-narr", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_failed_escapes_html_in_message(self):
        r = self.data["failed_xss"]
        html = r["html"]
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_failed_disabled_module_hides_button(self):
        r = self.data["failed_disabled_module"]
        html = r["html"]
        self.assertIn("失败 · 未生成解读", html)
        self.assertIn("模型调用失败，请稍后重试。", html)
        self.assertNotIn("data-ai-regen", html)
        self._assert_no_local(html)
        self._clean(html)

    # ---------- 旧 local_fallback 记录 / ok 防御 ----------
    def test_local_fallback_old_reason_is_shown_as_failed(self):
        r = self.data["local_fallback_old_reason"]
        html = r["html"]
        self.assertEqual(r["status"], "failed")
        self.assertIn('class="ai-card failed"', html)
        self.assertNotIn("ai-card local", html)
        self.assertIn("失败 · 未生成解读", html)
        self.assertEqual(r["msg"], "盘面数据不完整，未调用模型，本次未生成解读。")
        self.assertIn("盘面数据不完整，未调用模型，本次未生成解读。", html)
        self.assertNotIn(">未调用<", html)
        self.assertIn("重试 AI 解读", html)
        self.assertIn('data-ai-regen="1"', html)
        self.assertNotIn("ai-narr", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_local_fallback_only_ai_status_is_failed_with_default_msg(self):
        r = self.data["local_fallback_only_status"]
        html = r["html"]
        self.assertEqual(r["status"], "failed")
        self.assertIn('class="ai-card failed"', html)
        self.assertIn("失败 · 未生成解读", html)
        self.assertIn("本次未生成解读，请重试。", html)
        self.assertIn("重试 AI 解读", html)
        self.assertNotIn("ai-narr", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_ok_ai_validated_branch_still_shows_validated_strip(self):
        r = self.data["ok_branch"]
        html = r["html"]
        self.assertIn('class="ai-card on"', html)
        self.assertIn("开 · 已校验", html)
        self.assertIn("无盘外字段", html)
        self.assertIn("AI 校验通过的解读。", html)
        self.assertNotIn("本次未生成解读", html)
        self.assertNotIn("data-ai-regen", html)
        self._assert_no_local(html)
        self._clean(html)

    def test_ok_with_local_template_narrative_never_renders_local_text(self):
        for name in ("ok_local_template", "ok_local_template_plain", "ok_missing_narrative", "ok_missing_source"):
            r = self.data[name]
            html = r["html"]
            self.assertNotIn('class="ai-card on"', html, name)
            self.assertNotIn("开 · 已校验", html, name)
            self.assertNotIn("ai-narr", html, name)
            self.assertIn('class="ai-card failed"', html, name)
            self.assertIn("失败 · 未生成解读", html, name)
            self.assertIn("本次未生成解读，请重试。", html, name)
            self.assertIn("重试 AI 解读", html, name)
            self.assertNotIn("无来源的旧摘要文本", html, name)
            self._assert_no_local(html, "无来源的旧摘要文本")
            self._clean(html)

    def test_off_branch_kept(self):
        r = self.data["off_branch"]
        html = r["html"]
        self.assertIn('class="ai-card off"', html)
        self.assertIn("关 · 未调用模型", html)
        self.assertIn("生成 AI 解读（手动）", html)
        self.assertNotIn("ai-narr", html)
        self.assertNotIn("本地规则", html)
        self._clean(html)

    # ---------- code 文案映射 ----------
    def test_ai_code_text_mapping(self):
        c = self.data["__code__"]
        self.assertEqual(c["trunc"], "模型这次输出过长，没有完整返回，本次未生成解读。请重试。")
        self.assertEqual(c["http"], "模型服务返回错误（http_502），请稍后重试")
        self.assertEqual(c["unknown"], "模型返回异常（weird_code_xyz）")
        self.assertEqual(c["text"], "这是一段普通的中文说明")
        self.assertEqual(c["quota"], "已达到今日 AI 调用次数上限，本次未生成解读。")
        self.assertEqual(c["not_configured"], "尚未配置模型 Key，未生成解读。请先到 AI 设置中配置后再试。")
        self.assertEqual(c["canonical_incomplete"], "盘面数据不完整，未调用模型，本次未生成解读。")
        self.assertEqual(c["token_limit_exceeded"], "已达到今日 AI Token 用量上限，本次未生成解读。")
        self.assertIn("AI 配置状态损坏", c["state_corrupt"])
        self.assertEqual(c["model_error"], "模型调用失败，请稍后重试。")
        for v in c.values():
            for bad in FORBIDDEN_LOCAL_COPY + ("本地规则", "已改用本地"):
                self.assertNotIn(bad, v)


if __name__ == "__main__":
    unittest.main()
