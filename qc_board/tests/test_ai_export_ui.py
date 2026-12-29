# -*- coding: utf-8 -*-
"""R18 导出复盘长图：静态契约 + Node 行为（无网络/无浏览器）。

覆盖：
- 起卦结果/记录详情导出入口与提示；
- 导出模型：六爻卦画/六爻表、奇门九宫、规则解答（跳过旧段）、AI 正文（失败不伪造）、免责声明；
- 折行按真实 measureText、动态高度、超长截断提示；
- 不把追问 chat 放进图片。
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
WEB = os.path.join(ROOT, "qc_board", "web")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import test_ai_r12_ui as r12  # noqa: E402


def _read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


def _js(js, start, end):
    return r12._branch(js, start, end)


class ExportUiStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = _read("ai.js")
        cls.css = _read("ai.css")
        cls.html = _read("ai.html")

    def test_result_export_entry(self):
        rc = _js(self.js, "  function renderCommon(", "  /* ============================ 六爻结果渲染")
        self.assertIn("data-export-rec=\"1\"", rc)
        self.assertIn("导出复盘长图 PNG", rc)
        self.assertIn("pageResult && (isLiuYao(rec) || isQiMen(rec))", rc)
        self.assertIn("var cur = containerRecord(containerId) || rec;", rc)
        self.assertIn("recExport([cur]);", rc)
        det = _js(self.js, "  function recOpen(id) {", "  function recDelete(ids) {")
        self.assertIn("data-exp=\"1\"", det)
        self.assertIn(".result-actions{display:flex", self.css)
        self.assertIn(".result-actions .hint{", self.css)

    def test_export_copy_and_model_contract(self):
        rexp = _js(self.js, "  function recExport(records) {", "  /* ============================ Canvas 导出")
        for s in ("卦象图", "六爻", "奇门", "规则解答", "AI 解读", "本次未生成 AI 解读", "免责声明", "不包含 Key、uid"):
            self.assertIn(s, rexp, s)
        d = _js(self.js, "  function drawCardPNG(rec) {", "  var PROVIDERS = [")
        for name in ("function exportCardModel", "function exportAiModel", "function exportSectionsModel",
                     "function exportLiuyaoBoard", "function exportQimenBoard", "function wrapLines",
                     "function exportPaint", "OLD_RESULT_SKIP_RE.test(title)", "measureText"):
            self.assertIn(name, d, name)
        self.assertIn("exportPaint(ctx, W, model, { measure: false", d)
        self.assertIn("exportPaint(mctx, W, model, { measure: true })", d)
        self.assertIn("EXPORT_MAX_H", d)
        self.assertIn("内容较长，已截断显示", d)
        self.assertIn("window.__lastExport", d)
        ai = _js(self.js, "  function exportAiModel(rec) {", "  function exportSectionsModel(rec) {")
        self.assertNotIn("chat", ai)
        self.assertNotIn("evidence", ai)
        self.assertIn("本次未生成 AI 解读", ai)
        card = _js(self.js, "  function exportCardModel(rec, nowDate) {", "  function exportFooterHeight(")
        self.assertNotIn("chat", card)
        self.assertNotIn("evidence", card)
        self.assertIn("if (kind === 'liuyao') model.board = exportLiuyaoBoard(rec);", card)
        self.assertIn("else if (kind === 'qimen') model.board = exportQimenBoard(rec);", card)

    def test_html_version_r19(self):
        self.assertEqual(self.html.count("ai.js?v=20261228r20"), 1)
        self.assertEqual(self.html.count("ai.css?v=20261228r20"), 1)

    def test_liuyao_gua_page_uses_new_board_not_old_table(self):
        ly = _js(self.js, "  function renderLuyaoBody(rec) {", "  // R16：结果卡/记录详情只跳过")
        self.assertIn("renderLiuyaoGuaHTML(rec)", ly)
        self.assertNotIn("ly-table", ly)
        self.assertNotIn("hex-row", ly)
        gua = _js(self.js, "  function liuyaoGuaModel(rec) {", "  // 六爻专用：本卦/变卦 + 六爻卦象（R18）")
        for s in ("ly-gua", "ly-gua-board", "ly-gua-top", "ly-gua-row", "ly-gua-se", "ly-gua-stroke",
                  "ly-gua-void", "ly-gua-fu", "ly-gua-name", "ly-gua-hint", "showBian", "benMeta", "bianMeta",
                  "data-position", "按上爻在上、初爻在下排列", "盘面数据缺失", "renderLiuyaoGuaHTML"):
            self.assertIn(s, gua, s)
        # 输出顺序：DOM 先上爻（position 6）再初爻（position 1）
        self.assertIn("for (var i = m.rows.length - 1; i >= 0; i--)", gua)
        # 导出与页面共用同一模型
        board = _js(self.js, "  function exportLiuyaoBoard(rec) {", "  function exportQimenBoard(rec) {")
        self.assertIn("liuyaoGuaModel(rec)", board)
        # 样式：新卦象卡 + 深色覆盖 + 窄屏隐藏 meta/伏神；旧表样式已移除
        for s in (".ly-gua{", ".result-dark .ly-gua{", ".ly-gua-row.is-two", ".ly-gua-se.is-shi",
                  ".ly-gua-void", ".ly-gua-fu-note", "@media (max-width:520px)", ".ly-gua-meta-text{display:none}",
                  "@media (max-width:380px)", ".ly-gua-fu{display:none}"):
            self.assertIn(s, self.css, s)
        self.assertNotIn(".ly-table{", self.css)
        self.assertNotIn(".hex-row{", self.css)

    def test_r19_coin_cards_contract(self):
        # 共享模型：真实 coins 优先 canonical，兼容明确 raw 结构，不伪造随机币
        coin = _js(self.js, "  var LY_COIN_MISSING_TEXT = '未保存铜钱（手工录入或旧记录）';", "  // R16：结果卡/记录详情只跳过")
        for s in ("function lyCoinSourceLines", "function liuyaoCoinModel", "canonical", "raw",
                  "function renderLiuyaoCoinHTML", "ly-coin", "ly-coin-img", "ly-coin-empty",
                  "liuyao-coin-front.png", "liuyao-coin-back.png", "未保存", "LY_COIN_MISSING_TEXT",
                  "esc(", "exportYaoName", "lyFourOf", "lyShiYing"):
            self.assertIn(s, coin, s)
        # 结果页左列：卦象卡下同一铜钱卡（不挤占 AI 卡，AI 重绘后仍在）
        rc = _js(self.js, "  function renderCommon(", "  /* ============================ 六爻结果渲染")
        self.assertIn("inner += renderLuyaoBody(rec);", rc)
        self.assertIn("inner += renderLiuyaoCoinHTML(rec);", rc)
        # 记录详情：右侧栏「操作」卡之后
        det = _js(self.js, "  function recOpen(id) {", "  function recDelete(ids) {")
        self.assertIn("renderLiuyaoCoinHTML(rec)", det)
        side_at = det.find("detail-side")
        op_at = det.find("操作")
        coin_at = det.find("renderLiuyaoCoinHTML(rec)")
        self.assertGreaterEqual(side_at, 0)
        self.assertLess(op_at, coin_at, "铜钱卡应在操作卡之后")
        self.assertNotIn("ly-table", det)
        # 样式：浅色/深色对比、逐行三图、缺省空位、390/320 收窄
        for s in (".ly-coin{", ".result-dark .ly-coin{", ".ly-coin-row{", ".ly-coin-row.is-missing",
                  ".ly-coin-img{", ".ly-coin-empty{", ".ly-coin-missing{", ".ly-coin-text{",
                  "@media (max-width:420px)", ".ly-coin-img,.ly-coin-empty{width:23px;height:23px}"):
            self.assertIn(s, self.css, s)
        # 导出确认含铜钱说明
        rexp = _js(self.js, "  function recExport(records) {", "  /* ============================ Canvas 导出")
        self.assertIn("逐爻铜钱", rexp)
        # 导出实现：卦象卡后测量+绘制同源；不裁剪
        d = _js(self.js, "  function drawCardPNG(rec) {", "  var PROVIDERS = [")
        for s in ("function exportLyCoinHeadLayout", "function exportLyCoinLayout", "function exportLyCoinHeight",
                  "function exportDrawLyCoin", "exportLyCoinHeight(ctx, model.board.coins, maxW)",
                  "exportDrawLyCoin(ctx, model.board.coins, x, y, maxW)", "本卦逐爻掷币记录 · 字为阴 / 背为阳"):
            self.assertIn(s, d, s)


# ----------------------------------------------------------------------
# Node 行为：复用 R12 fake DOM / fake canvas 夹具，加载真实导出实现
# ----------------------------------------------------------------------

_EXPORT_EXPORTS = r12._EXPORTS + [
    "exportCardModel", "exportLiuyaoBoard", "exportQimenBoard", "exportAiModel",
    "exportSectionsModel", "exportPaint", "exportFooterHeight", "wrapLines",
    "exportLyGuaLayout",
    "liuyaoCoinModel", "renderLiuyaoCoinHTML", "LY_COIN_MISSING_TEXT",
    "exportLyCoinLayout", "exportLyCoinHeight", "exportDrawLyCoin",
    "EXPORT_W", "EXPORT_MIN_H", "EXPORT_MAX_H",
    "liuyaoGuaModel", "renderLiuyaoGuaHTML",
]


def _build_export_harness(js):
    parts = [
        r12._branch(js, "  function $(sel, root) {", "  function api(path, opts) {"),
        r12._branch(js, "  // 服务端的 0/1 → 铜钱面", "  // 落定状态："),
        r12._branch(js, "  function normSections(display) {", "  function interpret(module, rec, containerId) {"),
        r12._branch(js, "  var POS_NAMES = ['初爻', '二爻', '三爻', '四爻', '五爻', '上爻'];", "  function buildManualRows() {"),
        r12._branch(js, "  function dgCast() {", "  // plan/account 未开启"),
        r12._branch(js, "  function diagGoLabel() {", "  function syncDiagType() {"),
        r12._branch(js, "  function castCtxId(v) {", "  function castContextPayload() {"),
        r12._branch(js, "  function parseURL() {", "  // 内嵌模式的状态条"),
        r12._branch(js, "  function drawCardPNG(rec) {", "  var PROVIDERS = ["),
    ]
    exports = "{" + ", ".join("%s: %s" % (n, n) for n in _EXPORT_EXPORTS) + "}"
    return (r12._HARNESS_TMPL
            .replace("__PARTS__", json.dumps(parts, ensure_ascii=False))
            .replace("__EXPORTS__", json.dumps(exports))
            .replace("__INTERP_DEF__", _EXPORT_CASES_JS)
            .replace("__INTERP_CALL__", "    D.exp = await exportCases();"))


_EXPORT_CASES_JS = r'''
  function _mkNarr(tag) {
    return {
      source: 'ai_validated',
      summary: tag + '整体来看，本月宜稳中求进。\n\n先验证素材，再逐步放量。',
      observations: ['父爻持世，已有基础。', { text: '兄弟爻动，注意预算分流。' }],
      tips: ['先测试 2-3 条素材。', '每日复盘 ROI 与转化成本。'],
      strengths: ['团队执行基础较好。'],
      cautions: ['避免一次性大幅加预算。'],
      next_steps: ['本周确认素材方向。'],
      caveat: '本解读仅基于本次盘面，不构成投放承诺。'
    };
  }
  function _mkLy(mode, tag) {
    var fours = [7, 8, 7, 9, 8, 6];
    var castLines = fours.map(function (f, i) { return { position: i + 1, four: f }; });
    var benLines = fours.map(function (f, i) {
      return { position: i + 1, four: f, six_spirit: ['青龙', '朱雀', '勾陈', '腾蛇', '白虎', '玄武'][i],
        relative: ['父母', '兄弟', '子孙', '妻财', '官鬼', '父母'][i], is_shi: i === 0, is_ying: i === 3 };
    });
    var bianLines = fours.map(function (f, i) { return { position: i + 1, four: f, relative: ['父母', '兄弟', '子孙', '妻财', '官鬼', '父母'][i] }; });
    var rec = {
      id: 'rec-ly-' + mode, kind: 'liuyao', title: '六爻复盘',
      question: '本月投放节奏怎么安排？', created_at: '2026-12-28T10:00:00', tone_label: '稳中求进',
      artifact: {
        kind: 'liuyao',
        canonical: {
          cast: { lines: castLines },
          ben_gua: { name: '乾为天', lines: benLines },
          bian_gua: { name: '天风姤', lines: bianLines }
        },
        display: {
          title: '乾为天', subtitle: '天风姤',
          sections: [
            { title: '本卦', lines: ['旧段_本卦_不应进入图片'] },
            { title: '六爻', lines: ['旧段_六爻_不应进入图片'] },
            { title: '专业盘解 · 用神与世应', lines: [{ label: '用神', value: '父母爻' }, '世爻在初爻，宜稳中求进。'] },
            { title: '行动建议', lines: [{ label: '节奏', value: '先小步测试，再逐步放量。' }] },
            { title: '说明', lines: ['旧说明段保留'] }
          ]
        }
      },
      ai_status: mode === 'ok' ? 'ok' : mode,
      ai: mode === 'ok' ? { status: 'ok', narrative: _mkNarr(tag) } : { status: mode }
    };
    if (mode === 'ok') {
      rec.ai.chat = [
        { role: 'user', content: '追问私密内容不应进入导出图片' },
        { role: 'assistant', content: '追问回答也不应进入图片' }
      ];
    }
    return rec;
  }
  function _qmPalaces() {
    return [
      { no: 1, name: '坎一宫', deity: '玄武', star: ['天蓬星'], sky_stems: ['戊'], earth_stem: '乙', men: '休门', flags: ['空亡'] },
      { no: 2, name: '坤二宫', deity: '九地', star: ['天芮星'], sky_stems: ['己'], earth_stem: '丙', men: '死门', flags: ['值符'] },
      { no: 3, name: '震三宫', deity: '六合', star: ['天冲星'], sky_stems: ['庚'], earth_stem: '丁', men: '伤门', flags: [] },
      { no: 4, name: '巽四宫', deity: '太阴', star: ['天辅星'], sky_stems: ['辛'], earth_stem: '戊', men: '杜门', flags: [] },
      { no: 5, name: '中五宫', deity: '', star: ['天禽星'], sky_stems: ['壬'], earth_stem: '己', men: '', flags: [] },
      { no: 6, name: '乾六宫', deity: '白虎', star: ['天心星'], sky_stems: ['癸'], earth_stem: '庚', men: '开门', flags: ['值使'] },
      { no: 7, name: '兑七宫', deity: '玄武', star: ['天柱星'], sky_stems: ['丁'], earth_stem: '辛', men: '惊门', flags: [] },
      { no: 8, name: '艮八宫', deity: '九地', star: ['天任星'], sky_stems: ['丙'], earth_stem: '壬', men: '生门', flags: [] },
      { no: 9, name: '离九宫', deity: '九天', star: ['天英星'], sky_stems: ['乙'], earth_stem: '癸', men: '景门', flags: [] }
    ];
  }
  function _mkQm(mode, tag) {
    var rec = {
      id: 'rec-qm-' + mode, kind: 'qimen', title: '奇门复盘',
      question: '这周适合加大投放吗？', created_at: '2026-12-28T10:30:00', tone_label: '需重点调整',
      artifact: {
        kind: 'qimen',
        canonical: {
          qimen: { ju_method: 'zhi_run' },
          palaces: _qmPalaces(),
          center: { ji_gong: '坤二', ji_gong_palace: 2 }
        },
        display: {
          title: '阳遁4局·下元 · 时家奇门（置闰法）',
          sections: [
            { title: '九宫', lines: ['旧段_九宫_不应进入图片'] },
            { title: '起局（时家奇门 · 转盘 · 置闰法）', lines: ['定局法：置闰法 · 阳遁4局·下元'] },
            { title: '专业盘解 · 定局法', lines: ['定局法：置闰法 · 阳遁1局'] },
            { title: '专业盘解 · 按所问取用神', lines: ['取用神：按所问主题'] }
          ]
        }
      },
      ai_status: mode === 'ok' ? 'ok' : mode,
      ai: mode === 'ok' ? { status: 'ok', narrative: _mkNarr(tag) } : { status: mode }
    };
    return rec;
  }
  function _mkPlan() {
    return {
      id: 'rec-plan-1', kind: 'plan', title: '计划复盘', question: '计划日常诊断',
      created_at: '2026-12-28T11:00:00', tone_label: '需重点调整',
      artifact: {
        kind: 'plan',
        display: {
          title: '计划复盘',
          sections: [
            { title: '诊断', lines: ['消耗偏低，建议检查出价。'] },
            { title: '专业盘解 · 诊断', lines: ['专业内容：计划结构'] }
          ]
        }
      },
      ai_status: 'ok',
      ai: { status: 'ok', narrative: _mkNarr('计划') }
    };
  }
  function _mkShort() {
    return {
      id: 'rec-short', kind: 'plan', title: '短盘', question: '', created_at: '2026-12-28T10:00:00',
      artifact: { kind: 'plan', display: { title: '短盘', sections: [] } },
      ai_status: 'off', ai: { status: 'off' }
    };
  }
  function _wctx() {
    return {
      font: '',
      measureText: function (t) {
        var s = String(t == null ? '' : t), w = 0;
        for (var i = 0; i < s.length; i++) w += s.charCodeAt(i) > 255 ? 20 : 10;
        return { width: w };
      }
    };
  }
  async function _draw(rec) {
    out.fillTexts = [];
    out.blobs = 0;
    try {
      await F.drawCardPNG(rec);
      var ex = global.window && global.window.__lastExport;
      return {
        ok: true, height: ex && ex.height, width: ex && ex.width, truncated: ex && ex.truncated,
        blobs: out.blobs, texts: out.fillTexts.slice(), joined: out.fillTexts.join('\n')
      };
    } catch (e) {
      return { ok: false, error: String(e && e.message || e), texts: out.fillTexts.slice(), joined: out.fillTexts.join('\n') };
    }
  }
  async function exportCases() {
    var r = {};
    var lyOk = _mkLy('ok', '六爻');
    var lyFailed = _mkLy('failed', '六爻');
    var lyOff = _mkLy('off', '六爻');
    var qmOk = _mkQm('ok', '奇门');
    var qmFailed = _mkQm('failed', '奇门');
    var plan = _mkPlan();
    var shortRec = _mkShort();

    r.lyOkModel = F.exportCardModel(lyOk, new Date('2026-12-28T10:00:00Z'));
    r.lyFailedModel = F.exportCardModel(lyFailed, new Date('2026-12-28T10:00:00Z'));
    r.lyOffModel = F.exportCardModel(lyOff, new Date('2026-12-28T10:00:00Z'));
    r.qmOkModel = F.exportCardModel(qmOk, new Date('2026-12-28T10:00:00Z'));
    r.qmFailedModel = F.exportCardModel(qmFailed, new Date('2026-12-28T10:00:00Z'));
    r.planModel = F.exportCardModel(plan, new Date('2026-12-28T10:00:00Z'));
    r.shortModel = F.exportCardModel(shortRec, new Date('2026-12-28T10:00:00Z'));
    r.lyNoBoardModel = F.exportCardModel({
      id: 'rec-old', kind: 'liuyao', title: '旧记录', question: '旧问题', created_at: '2026-12-20T10:00:00',
      artifact: { kind: 'liuyao', display: { title: '旧记录', sections: [{ title: '说明', lines: ['旧记录只有说明'] }] } },
      ai_status: 'off', ai: { status: 'off' }
    }, new Date('2026-12-28T10:00:00Z'));
    r.qmNoBoardModel = F.exportCardModel({
      id: 'rec-qm-old', kind: 'qimen', title: '旧奇门', question: '旧奇门问题', created_at: '2026-12-20T10:00:00',
      artifact: { kind: 'qimen', display: { title: '旧奇门', sections: [{ title: '说明', lines: ['旧奇门只有说明'] }] } },
      ai_status: 'off', ai: { status: 'off' }
    }, new Date('2026-12-28T10:00:00Z'));
    r.sectionsModel = F.exportSectionsModel({
      artifact: { display: { sections: [
        { title: '本卦', lines: ['旧本卦跳过我'] },
        { title: '专业盘解 · 定局法', lines: ['保留专业段'] },
        { title: '键值', lines: [{ k: '门槛', v: '1000' }] },
        { title: '对象', lines: [{ text: '只有 text 字段' }] },
        { title: 'JSON', lines: [{ foo: 'bar' }] },
        { title: '混合', lines: ['字符串行', 12] }
      ] } }
    });

    // 真实 wrapLines：中英文混排 + 超宽英文词 + 换行
    var wc = _wctx();
    function wrapOne(t, w) {
      var ls = F.wrapLines(wc, t, w);
      return { lines: ls, widths: ls.map(function (l) { return wc.measureText(l).width; }), joined: ls.join('') };
    }
    r.wrapMixed = wrapOne('中文测试abcdefghijklmnopqrstuvwxyz结尾', 100);
    r.wrapText = '中文测试abcdefghijklmnopqrstuvwxyz结尾';
    r.wrapShort = wrapOne('中文 abc def 中文', 100);
    r.wrapShortText = '中文 abc def 中文';
    r.wrapPara = wrapOne('第一行\n\n第二行', 100);

    // 动态高度/截断（R12 fake canvas：measureText = 字符数 * 12）
    r.lyOkDraw = await _draw(lyOk);
    r.lyFailedDraw = await _draw(lyFailed);
    r.lyOffDraw = await _draw(lyOff);
    r.qmOkDraw = await _draw(qmOk);
    r.qmFailedDraw = await _draw(qmFailed);
    r.planDraw = await _draw(plan);
    r.shortDraw = await _draw(shortRec);
    r.noBoardDraw = await _draw({
      id: 'rec-old', kind: 'liuyao', title: '旧记录', question: '旧问题', created_at: '2026-12-20T10:00:00',
      artifact: { kind: 'liuyao', display: { title: '旧记录', sections: [{ title: '说明', lines: ['旧记录只有说明'] }] } },
      ai_status: 'off', ai: { status: 'off' }
    });
    r.qmNoBoardDraw = await _draw({
      id: 'rec-qm-old', kind: 'qimen', title: '旧奇门', question: '旧奇门问题', created_at: '2026-12-20T10:00:00',
      artifact: { kind: 'qimen', display: { title: '旧奇门', sections: [{ title: '说明', lines: ['旧奇门只有说明'] }] } },
      ai_status: 'off', ai: { status: 'off' }
    });

    // 超长内容：高度封顶 16000 + 图内截断提示 + 页脚仍完整
    var huge = _mkLy('ok', '大量');
    for (var i = 0; i < 900; i++) {
      huge.artifact.display.sections.push({ title: '压力段' + i, lines: ['这是较长的规则解答文本用于验证折行和动态高度，不应静默截断。' + i] });
    }
    r.hugeDraw = await _draw(huge);
    r.hugeModelSections = F.exportCardModel(huge, new Date('2026-12-28T10:00:00Z')).sections.length;

    // 内容为空/无 sections、AI off：不崩、仍含占位说明与免责声明
    r.emptyModel = F.exportCardModel({ id: 'x', kind: 'plan', created_at: '2026-12-28T10:00:00' }, new Date('2026-12-28T10:00:00Z'));
    r.emptyDraw = await _draw({ id: 'x', kind: 'plan', created_at: '2026-12-28T10:00:00' });

    // R18 六爻卦象新模型/HTML（页面与导出共用 liuyaoGuaModel）
    var benLines = [
      {index:0,position:1,polarity:1,value:7,branch:'子',stem:'甲',relative:'父母',six_spirit:'青龙',is_shi:true,xunkong:false},
      {index:1,position:2,polarity:0,value:8,branch:'寅',stem:'乙',relative:'兄弟',six_spirit:'朱雀',is_ying:false,xunkong:false},
      {index:2,position:3,polarity:1,value:7,branch:'辰',stem:'丙',relative:'子孙',six_spirit:'勾陈',is_shi:false,is_ying:false,xunkong:false},
      {index:3,position:4,polarity:0,value:8,branch:'午',stem:'丁',relative:'妻财',six_spirit:'螣蛇',is_shi:false,is_ying:true,xunkong:false},
      {index:4,position:5,polarity:1,value:9,branch:'申',stem:'戊',relative:'官鬼',six_spirit:'白虎',is_shi:false,is_ying:false,xunkong:true},
      {index:5,position:6,polarity:1,value:7,branch:'戌',stem:'己',relative:'父母',six_spirit:'玄武',is_shi:false,is_ying:false,xunkong:['子','丑']}
    ];
    var bianLines = benLines.map(function(l,i){ return {position:l.position,polarity:l.value===9?0:l.polarity,branch:'亥',stem:'壬',relative:'兄弟',from_moving:l.value===9,hua_kong:i===4,hua_po:false,hui_tou:i===4?'sheng':'none',xunkong:i===4?['子','丑']:false}; });
    function _guaRec() {
      return { kind:'liuyao', id:'rec-gua', artifact:{ kind:'liuyao', canonical:{
        ben_gua:{name:'乾为天',palace:'乾宫',upper_trigram:'乾',lower_trigram:'乾',shi_line:1,ying_line:4,lines:JSON.parse(JSON.stringify(benLines))},
        bian_gua:{name:'风天小畜',palace:'巽宫',upper_trigram:'巽',lower_trigram:'乾',lines:JSON.parse(JSON.stringify(bianLines))},
        yong_shen:{hidden:true,flying_line:{stem:'己',branch:'酉'}}
      }, display:{ title:'乾为天', subtitle:'风天小畜', sections:[] } } };
    }
    var guaRec = _guaRec();
    r.guaModel = F.liuyaoGuaModel(guaRec);
    r.guaHtml = F.renderLiuyaoGuaHTML(guaRec);
    var staticGua = _guaRec();
    staticGua.artifact.canonical.ben_gua.lines.forEach(function(l){ if(l.value===9) l.value=7; l.moving=false; });
    staticGua.artifact.canonical.bian_gua.lines = [];
    r.guaStaticModel = F.liuyaoGuaModel(staticGua);
    r.guaStaticHtml = F.renderLiuyaoGuaHTML(staticGua);
    var oldGua = {kind:'liuyao', artifact:{kind:'liuyao', display:{title:'旧记录',sections:[{title:'说明',lines:['旧记录只有说明']}]}}};
    r.guaOldModel = F.liuyaoGuaModel(oldGua);
    r.guaOldHtml = F.renderLiuyaoGuaHTML(oldGua);
    var xssGua = _guaRec();
    xssGua.artifact.canonical.ben_gua.name = '<img src=x onerror=alert(1)>';
    xssGua.artifact.canonical.ben_gua.lines[0].relative = '<script>alert(1)</script>';
    xssGua.artifact.canonical.yong_shen.flying_line.branch = '<b>x</b>';
    r.guaXssHtml = F.renderLiuyaoGuaHTML(xssGua);

    // R18：导出卦象卡布局（与页面同构：本卦→变卦、六行上爻→初爻、静卦单栏、缺失降级）
    r.lyGuaLayout = F.exportLyGuaLayout(_wctx(), F.exportLiuyaoBoard(lyOk), 1152);
    var staticRec = _mkLy('ok', '六爻');
    staticRec.artifact.canonical.cast.lines.forEach(function (l) { l.four = l.position % 2 ? 7 : 8; });
    staticRec.artifact.canonical.ben_gua.lines.forEach(function (l) { l.four = l.position % 2 ? 7 : 8; });
    staticRec.artifact.canonical.bian_gua.lines = [];
    staticRec.artifact.canonical.bian_gua.name = '';
    staticRec.artifact.display.subtitle = '';
    r.lyStaticBoard = F.exportLiuyaoBoard(staticRec);
    r.lyStaticLayout = F.exportLyGuaLayout(_wctx(), r.lyStaticBoard, 1152);
    r.lyStaticDraw = await _draw(staticRec);
    r.lyNoBoardLayout = F.exportLyGuaLayout(_wctx(), F.exportLiuyaoBoard({
      id: 'old', kind: 'liuyao', artifact: { display: { sections: [] } }
    }), 1152);
    r.guaBoard = F.exportLiuyaoBoard(guaRec);
    r.guaLayout = F.exportLyGuaLayout(_wctx(), r.guaBoard, 1152);

    // R19：铜钱模型/HTML/导出（真实 coins；缺省/部分缺失降级）
    var coinRec = _mkLy('ok', '铜钱');
    var coinFaces = [[1,0,0],[0,0,0],[1,0,0],[1,1,1],[0,0,0],[0,0,0]];
    var coinBacks = [1,0,1,3,0,0];
    coinRec.artifact.canonical.cast.lines.forEach(function (l, i) { l.coins = coinFaces[i].slice(); l.backs = coinBacks[i]; });
    r.coinModel = F.liuyaoCoinModel(coinRec);
    r.coinHtml = F.renderLiuyaoCoinHTML(coinRec);
    r.coinBoard = F.exportLiuyaoBoard(coinRec);
    r.coinLayout = F.exportLyCoinLayout(_wctx(), r.coinBoard.coins, 1152);
    r.coinDraw = await _draw(coinRec);
    r.lyOkBoard = F.exportLiuyaoBoard(lyOk);
    r.coinMissingModel = F.liuyaoCoinModel(lyOk);
    r.coinMissingHtml = F.renderLiuyaoCoinHTML(lyOk);
    r.coinMissingLayout = F.exportLyCoinLayout(_wctx(), r.lyOkBoard.coins, 1152);
    r.coinMissingDraw = await _draw(lyOk);
    var partialCoin = _mkLy('ok', '部分');
    partialCoin.artifact.canonical.cast.lines.forEach(function (l, i) {
      if (i === 0) { l.coins = [1, 0, 0]; l.backs = 1; }
      if (i === 1) { l.coins = [1, 2, 'x']; }
    });
    r.coinPartialModel = F.liuyaoCoinModel(partialCoin);
    r.coinPartialHtml = F.renderLiuyaoCoinHTML(partialCoin);
    r.coinPartialLayout = F.exportLyCoinLayout(_wctx(), F.exportLiuyaoBoard(partialCoin).coins, 1152);
    r.coinPartialDraw = await _draw(partialCoin);
    // 兼容：只有 raw.cast.lines 的旧/原生记录也能取到 coins；非法的 raw 结构被忽略
    var rawCoin = {
      id: 'rec-raw', kind: 'liuyao', title: 'raw 记录', question: 'raw 问题', created_at: '2026-12-20T10:00:00',
      artifact: { kind: 'liuyao', raw: { cast: { lines: [
        { position: 1, four: 8, coins: [0, 0, 0], backs: 0 },
        { position: 2, four: 7, coins: [1, 0, 0], backs: 1 },
        { position: 3, four: 7, coins: [1, 0, 0], backs: 1 },
        { position: 4, four: 8, coins: [0, 0, 0], backs: 0 },
        { position: 5, four: 7, coins: [1, 0, 0], backs: 1 },
        { position: 6, four: 8, coins: [0, 0, 0], backs: 0 }
      ] } }, display: { title: 'raw', sections: [] } }
    };
    r.rawCoinModel = F.liuyaoCoinModel(rawCoin);
    var badRaw = { artifact: { raw: { cast: { lines: 'bad' } } } };
    r.badRawCoinModel = F.liuyaoCoinModel(badRaw);
    var xssCoin = _mkLy('ok', 'xss');
    xssCoin.artifact.canonical.cast.lines[0].coins = [1, 0, 0];
    xssCoin.question = '<img src=x onerror=alert(1)>';
    r.coinXssHtml = F.renderLiuyaoCoinHTML(xssCoin);

    return r;
  }
'''


def _run_export_node(node, js):
    harness = _build_export_harness(js)
    fd, path = tempfile.mkstemp(suffix="_ai_export_ui_harness.js", prefix="qc_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(harness)
        proc = subprocess.run([node, path], capture_output=True, text=True, timeout=120, cwd=ROOT)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    if proc.returncode != 0:
        raise AssertionError("node harness failed (%s):\n%s\n%s" % (proc.returncode, proc.stdout[-3000:], proc.stderr[-3000:]))
    out = proc.stdout.strip()
    data = None
    for line in reversed(out.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
                break
            except ValueError:
                continue
    if data is None:
        raise AssertionError("node harness output is not JSON:\n%s\n%s" % (out[-3000:], proc.stderr[-2000:]))
    return data


class ExportModelNodeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        node = r12._node_bin()
        if not node:
            raise unittest.SkipTest("node not found")
        cls.js = _read("ai.js")
        data = _run_export_node(node, cls.js)
        cls.D = data["exp"]

    def _joined(self, key):
        d = self.D[key]
        self.assertTrue(d.get("ok"), "%s draw failed: %s" % (key, d.get("error")))
        return d["joined"]

    # ---- 模型 ----
    def test_liuyao_model_board_sections_ai(self):
        m = self.D["lyOkModel"]
        self.assertEqual(m["kind"], "liuyao")
        self.assertEqual(m["kindCn"], "六爻")
        self.assertEqual(m["title"], "六爻复盘")
        self.assertEqual(m["question"], "本月投放节奏怎么安排？")
        self.assertEqual(m["tone"], "稳中求进")
        self.assertTrue(m["time"])
        b = m["board"]
        self.assertTrue(b["has"])
        self.assertEqual(b["benName"], "乾为天")
        self.assertEqual(b["bianName"], "天风姤")
        self.assertEqual(len(b["rows"]), 6)
        self.assertEqual(b["rows"][0]["pos"], "上爻")
        self.assertEqual(b["rows"][0]["yaoText"], "老阴（动）")
        self.assertEqual(b["rows"][0]["shen"], "玄武")
        self.assertEqual(b["rows"][0]["qin"], "父母")
        self.assertEqual(b["rows"][5]["pos"], "初爻")
        self.assertEqual(b["rows"][5]["yao"], 7)
        self.assertEqual(b["rows"][5]["shiying"], "世")
        self.assertEqual(b["bianFours"][5], 7)
        self.assertEqual(b["bianFours"][3], 8)
        self.assertNotIn("旧段_本卦_不应进入图片", json.dumps(m, ensure_ascii=False))
        self.assertNotIn("旧段_六爻_不应进入图片", json.dumps(m, ensure_ascii=False))
        titles = [s["title"] for s in m["sections"]]
        self.assertEqual(titles, ["专业盘解 · 用神与世应", "行动建议", "说明"])
        rows = m["sections"][0]["rows"]
        self.assertEqual(rows[0], {"label": "用神", "text": "父母爻"})
        self.assertEqual(rows[1]["text"], "世爻在初爻，宜稳中求进。")
        ai = m["ai"]
        self.assertTrue(ai["ok"])
        self.assertIn("本月宜稳中求进", "".join(ai["summary"]))
        g = {x["title"]: x["items"] for x in ai["groups"]}
        self.assertIn("观察", g)
        self.assertEqual(g["观察"][1], "兄弟爻动，注意预算分流。")
        self.assertIn("行动建议", g)
        self.assertIn("先测试 2-3 条素材。", g["行动建议"])
        self.assertIn("有利信号", g)
        self.assertIn("注意信号", g)
        self.assertIn("下一步", g)
        self.assertEqual(ai["caveat"], "本解读仅基于本次盘面，不构成投放承诺。")
        self.assertIn("免责声明：", m["disclaimer"])
        self.assertIn("不自动执行任何投放动作", m["disclaimer"])
        # 追问 chat 不进模型/图片
        blob = json.dumps(m, ensure_ascii=False)
        self.assertNotIn("追问私密内容不应进入导出图片", blob)
        self.assertNotIn("追问回答也不应进入图片", blob)
        self.assertNotIn("chat", blob)

    def test_liuyao_gua_model_and_html(self):
        m = self.D["guaModel"]
        self.assertTrue(m["has"])
        self.assertTrue(m["showBian"])
        self.assertEqual(m["benName"], "乾为天")
        self.assertEqual(m["bianName"], "风天小畜")
        self.assertEqual(m["benMeta"], "上乾下乾 · 乾宫 · 世在初爻")
        self.assertEqual(m["bianMeta"], "上巽下乾 · 巽宫")
        self.assertEqual([r["position"] for r in m["rows"]], [1, 2, 3, 4, 5, 6])
        self.assertEqual(m["rows"][0]["shiying"], "世")
        self.assertEqual(m["rows"][3]["shiying"], "应")
        self.assertTrue(m["rows"][4]["moving"])
        self.assertEqual(m["rows"][4]["right"]["huiTou"], "回头生")
        self.assertTrue(m["rows"][4]["right"]["huaKong"])
        self.assertEqual(m["rows"][5]["void"], "空 子丑")
        self.assertEqual(m["fuNote"], "伏：己酉")
        self.assertEqual(len(m["rows"]), 6)
        html = self.D["guaHtml"]
        self.assertIn("ly-gua-row", html)
        self.assertIn("乾为天", html)
        self.assertIn("风天小畜", html)
        self.assertIn("→", html)
        self.assertIn("回头生", html)
        self.assertIn("化空", html)
        self.assertIn("伏：己酉", html)
        self.assertIn('data-position="6"', html)
        self.assertIn('data-position="1"', html)
        self.assertLess(html.find('data-position="6"'), html.find('data-position="1"'))
        self.assertNotIn("ly-table", html)
        self.assertIn("按上爻在上、初爻在下排列", html)
        # 静卦只画本卦，不出现变卦/箭头/动标记
        sm = self.D["guaStaticModel"]
        self.assertFalse(sm["showBian"])
        self.assertEqual(sm["movingCount"], 0)
        shtml = self.D["guaStaticHtml"]
        self.assertIn("is-solo", shtml)
        self.assertNotIn('class="ly-gua-who is-right"', shtml)
        self.assertNotIn("ly-gua-arrowhead", shtml)
        self.assertNotIn("ly-gua-change", shtml)
        # 旧记录缺字段友好降级
        om = self.D["guaOldModel"]
        self.assertFalse(om["has"])
        ohtml = self.D["guaOldHtml"]
        self.assertIn("盘面数据缺失", ohtml)
        self.assertNotIn('data-position="', ohtml)
        # XSS 转义
        xhtml = self.D["guaXssHtml"]
        self.assertNotIn("<script>", xhtml)
        self.assertNotIn("<img src=x", xhtml)
        self.assertNotIn("<b>x</b>", xhtml)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", xhtml)

    def test_qimen_model_board_sections_ai(self):
        m = self.D["qmOkModel"]
        self.assertEqual(m["kind"], "qimen")
        self.assertEqual(m["kindCn"], "奇门")
        b = m["board"]
        self.assertTrue(b["has"])
        self.assertEqual(b["kind"], "qimen")
        self.assertEqual(len(b["cells"]), 9)
        self.assertEqual(b["grid"][1][1]["center"], True)
        self.assertIn("天禽寄坤二", b["grid"][1][1]["centerText"])
        by_num = {c["num"]: c for c in b["cells"]}
        self.assertEqual(by_num[1]["star"], "天蓬星")
        self.assertEqual(by_num[1]["tg"], "戊")
        self.assertEqual(by_num[1]["dg"], "乙")
        self.assertEqual(by_num[1]["marks"], ["空亡"])
        self.assertEqual(by_num[2]["marks"], ["值符"])
        self.assertEqual(by_num[6]["marks"], ["值使"])
        self.assertEqual(by_num[6]["men"], "开门")
        titles = [s["title"] for s in m["sections"]]
        self.assertNotIn("九宫", titles)
        self.assertIn("起局（时家奇门 · 转盘 · 置闰法）", titles)
        self.assertIn("专业盘解 · 定局法", titles)
        self.assertIn("专业盘解 · 按所问取用神", titles)
        self.assertTrue(m["ai"]["ok"])

    def test_ai_failed_or_off_not_faked(self):
        for key in ("lyFailedModel", "lyOffModel", "qmFailedModel"):
            m = self.D[key]
            ai = m["ai"]
            self.assertFalse(ai["ok"], key)
            self.assertIn("本图不含 AI 文案", ai["note"])
            self.assertIn("本次未生成 AI 解读", ai["note"])
            self.assertEqual(ai["summary"], [])
            self.assertEqual(ai["groups"], [])
            blob = json.dumps(m, ensure_ascii=False)
            for s in ("整体来看", "先测试 2-3 条素材"):
                self.assertNotIn(s, blob, key)
            self.assertEqual(ai["caveat"], "")
            self.assertIn("免责声明：", m["disclaimer"])

    def test_old_record_missing_board_degrades(self):
        for key, kind in (("lyNoBoardModel", "liuyao"), ("qmFailedModel", "qimen")):
            m = self.D[key]
            self.assertEqual(m["kind"], kind)
            self.assertIn("免责声明：", m["disclaimer"])
        m = self.D["lyNoBoardModel"]
        self.assertFalse(m["board"]["has"])
        self.assertIn("盘面数据缺失", m["board"]["note"])
        self.assertIn("旧记录只有说明", json.dumps(m["sections"], ensure_ascii=False))
        self.assertTrue(m["sections"])
        # 缺 board 的旧奇门同样降级
        q = self.D["qmNoBoardModel"]
        self.assertFalse(q["board"]["has"])
        self.assertIn("盘面数据缺失", q["board"]["note"])
        self.assertIn("旧奇门只有说明", json.dumps(q["sections"], ensure_ascii=False))
        # 有九宫但 AI 失败的奇门：盘面仍在
        qf = self.D["qmFailedModel"]
        self.assertTrue(qf["board"]["has"])
        self.assertFalse(qf["ai"]["ok"])

    def test_plan_board_null_and_legacy_ai(self):
        m = self.D["planModel"]
        self.assertEqual(m["kindCn"], "计划诊断")
        self.assertIsNone(m["board"])
        self.assertTrue(m["ai"]["ok"])
        self.assertIn("观察", [g["title"] for g in m["ai"]["groups"]])
        self.assertEqual(m["sections"][0]["title"], "诊断")
        self.assertEqual(m["sections"][1]["title"], "专业盘解 · 诊断")
        self.assertIn("消耗偏低，建议检查出价。", json.dumps(m["sections"], ensure_ascii=False))
        empty = self.D["emptyModel"]
        self.assertEqual(empty["sections"], [])
        self.assertFalse(empty["ai"]["ok"])
        self.assertIn("本次未生成 AI 解读", empty["ai"]["note"])

    def test_sections_fallbacks(self):
        secs = self.D["sectionsModel"]
        titles = [s["title"] for s in secs]
        self.assertEqual(titles, ["专业盘解 · 定局法", "键值", "对象", "JSON", "混合"])
        self.assertEqual(secs[0]["rows"], [{"label": "", "text": "保留专业段"}])
        self.assertEqual(secs[1]["rows"], [{"label": "门槛", "text": "1000"}])
        self.assertEqual(secs[2]["rows"], [{"label": "", "text": "只有 text 字段"}])
        self.assertEqual(secs[3]["rows"][0]["text"], '{"foo":"bar"}')
        self.assertEqual(secs[4]["rows"], [{"label": "", "text": "字符串行"}, {"label": "", "text": "12"}])

    # ---- wrapLines ----
    def test_wrap_lines_uses_real_width_not_charcount(self):
        w = self.D["wrapMixed"]
        self.assertGreater(len(w["lines"]), 3)
        self.assertTrue(all(x <= 100 for x in w["widths"]), w["widths"])
        self.assertEqual(w["joined"], self.D["wrapText"])
        # 中英文混排/空格：内容不丢
        w2 = self.D["wrapShort"]
        self.assertTrue(all(x <= 100 for x in w2["widths"]))
        self.assertEqual(w2["joined"].replace(" ", ""), self.D["wrapShortText"].replace(" ", ""))
        # 段落换行：空行保留为 1 个空行
        self.assertEqual(self.D["wrapPara"]["lines"], ["第一行", "", "第二行"])

    # ---- drawCardPNG 实际绘制文本/动态高度/截断 ----
    def test_liuyao_png_contains_board_sections_ai_disclaimer(self):
        d = self.D["lyOkDraw"]
        joined = self._joined("lyOkDraw")
        self.assertEqual(d["width"], 1280)
        self.assertGreater(d["height"], 900, "内容丰富时高度应动态增长")
        self.assertFalse(d["truncated"])
        self.assertGreaterEqual(d["blobs"], 1)
        for s in ("油墩子助手 · AI 工作台", "复盘长图 · 仅供内部娱乐参考", "六爻复盘",
                  "问事：本月投放节奏怎么安排？", "时间：", "卦象", "六神 · 六亲 · 纳甲 · 世应 · 动爻",
                  "本卦", "变卦", "乾为天", "天风姤", "玄武", "父母", "官鬼", "世", "应",
                  "动", "→", "按上爻在上、初爻在下排列",
                  "专业盘解 · 用神与世应", "用神：父母爻", "世爻在初爻，宜稳中求进。",
                  "行动建议", "节奏：先小步测试，再逐步放量。", "说明", "旧说明段保留",
                  "AI 解读（已通过校验）", "整体来看，本月宜稳中求进。",
                  "先测试 2-3 条素材。", "有利信号", "注意信号", "下一步",
                  "提示：本解读仅基于本次盘面，不构成投放承诺。",
                  "免责声明：仅供内部娱乐参考", "不自动执行任何投放动作", "生成时间："):
            self.assertIn(s, joined, s)
        # R18 导出改为与页面同构的紧凑卦象卡，不再输出旧六列表格/旧 hex 卡标题/爻位文字。
        for s in ("卦象 · 本卦 / 变卦与六爻表", "六爻表", "老阴（动）", "少阳", "少阴"):
            self.assertNotIn(s, joined, s)
        # 六行按上爻→初爻（页面的六神顺序：position6 玄武 → position1 青龙）。
        order = [joined.find(x) for x in ("玄武", "白虎", "腾蛇", "勾陈", "朱雀", "青龙")]
        self.assertTrue(all(i >= 0 for i in order), order)
        self.assertEqual(order, sorted(order), "卦象行应按上爻→初爻绘制")
        for s in ("旧段_本卦_不应进入图片", "旧段_六爻_不应进入图片",
                  "追问私密内容不应进入导出图片", "追问回答也不应进入图片"):
            self.assertNotIn(s, joined, s)

    def test_liuyao_export_gua_card_layout_matches_page(self):
        # 双栏：本卦→变卦、六行上爻→初爻、世应/动→/右 tokens 进入布局
        lay = self.D["lyGuaLayout"]
        self.assertTrue(lay["has"])
        self.assertTrue(lay["showBian"])
        self.assertIn("六神 · 六亲 · 纳甲 · 世应 · 动爻", json.dumps(lay["head"], ensure_ascii=False))
        self.assertEqual(lay["head"]["title"], "卦象")
        self.assertEqual(len(lay["rows"]), 6)
        self.assertEqual(lay["header"]["left"]["lines"][0]["segs"][0]["text"], "本卦")
        self.assertEqual(lay["header"]["right"]["lines"][0]["segs"][0]["text"], "变卦")
        self.assertIn("乾为天", json.dumps(lay["header"]["left"], ensure_ascii=False))
        self.assertIn("天风姤", json.dumps(lay["header"]["right"], ensure_ascii=False))
        row_texts = []
        for r in lay["rows"]:
            row_texts.append([it["text"] for line in r["infoLines"] for it in line["items"]])
        self.assertIn("玄武", row_texts[0], "第一行应为上爻（六神玄武）")
        self.assertIn("青龙", row_texts[5], "最后一行应为初爻（六神青龙）")
        self.assertGreater(lay["rows"][0]["rightW"], 0)
        self.assertGreater(lay["rows"][0]["strokeW"], 0)
        self.assertEqual(lay["rows"][5]["shiying"], "世")
        self.assertEqual(lay["rows"][2]["shiying"], "应")
        self.assertEqual([r["moving"] for r in lay["rows"]], [True, False, True, False, False, False])
        self.assertEqual([r["position"] for r in lay["rows"]], [6, 5, 4, 3, 2, 1])
        # 动爻行：动→ 与右 tokens（本 fixture 的变爻为四爻/上爻）
        self.assertEqual(lay["rows"][2]["cx"], lay["rows"][2]["bx"] + lay["rows"][2]["badgeW"] + lay["rows"][2]["gap"])

        # 带完整字段（回头生/化空/空亡/伏神）的布局
        gl = self.D["guaLayout"]
        self.assertTrue(gl["has"])
        self.assertEqual(len(gl["rows"]), 6)
        all_right = json.dumps(gl["rows"], ensure_ascii=False)
        for s in ("回头生", "化空", "空 子丑"):
            self.assertIn(s, all_right, s)
        self.assertIn("伏：己酉", json.dumps(gl["notes"], ensure_ascii=False))
        self.assertIn("按上爻在上、初爻在下排列", json.dumps(gl["notes"], ensure_ascii=False))

        # 静卦：只画本卦单栏，不出现变卦/动→/右 tokens
        sl = self.D["lyStaticLayout"]
        self.assertTrue(sl["has"])
        self.assertFalse(sl["showBian"])
        self.assertIsNone(sl["header"]["right"])
        self.assertEqual(len(sl["rows"]), 6)
        for r in sl["rows"]:
            self.assertEqual(r["rightLines"], [])
            self.assertEqual(r["rStrokeW"], 0)
            self.assertEqual(r["rightW"], 0)
        static_joined = self._joined("lyStaticDraw")
        self.assertIn("卦象", static_joined)
        self.assertIn("本卦", static_joined)
        self.assertIn("乾为天", static_joined)
        self.assertNotIn("变卦", static_joined)
        self.assertNotIn("天风姤", static_joined)

        # 缺失盘面：卡内降级为「卦象」+ 说明，不强行画本卦/变卦/六行
        nb = self.D["lyNoBoardLayout"]
        self.assertFalse(nb["has"])
        self.assertIn("盘面数据缺失", nb["note"])
        self.assertNotIn("rows", nb)
        nb_joined = self._joined("noBoardDraw")
        self.assertIn("卦象", nb_joined)
        self.assertIn("盘面数据缺失", nb_joined)
        # R19：铜钱卡标题带「本卦逐爻掷币记录」属于固定说明，不算旧「本卦」九宫段恢复
        nb_core = nb_joined.replace("本卦逐爻掷币记录", "")
        self.assertNotIn("本卦", nb_core)
        self.assertNotIn("变卦", nb_core)

    # ---- R19：铜钱模型 / 页面 HTML / 导出布局与 PNG ----
    def test_liuyao_coin_model_real_coins_order_faces(self):
        m = self.D["coinModel"]
        self.assertTrue(m["hasCoins"])
        self.assertEqual(m["missingText"], "")
        self.assertEqual([r["position"] for r in m["rows"]], [6, 5, 4, 3, 2, 1], "铜钱行应按上爻→初爻")
        self.assertEqual([r["posName"] for r in m["rows"]], ["上爻", "五爻", "四爻", "三爻", "二爻", "初爻"])
        bypos = {r["position"]: r for r in m["rows"]}
        self.assertEqual(bypos[1]["coins"], [1, 0, 0])
        self.assertEqual(bypos[1]["faces"], ["back", "front", "front"], "1=背 / 0=字（正面）")
        self.assertEqual(bypos[1]["backs"], 1)
        self.assertEqual(bypos[1]["yaoText"], "少阳")
        self.assertFalse(bypos[1]["moving"])
        self.assertEqual(bypos[2]["faces"], ["front", "front", "front"])
        self.assertEqual(bypos[4]["coins"], [1, 1, 1])
        self.assertEqual(bypos[4]["backs"], 3)
        self.assertEqual(bypos[4]["yaoText"], "老阳（动）")
        self.assertTrue(bypos[4]["moving"])
        self.assertEqual(bypos[6]["yaoText"], "老阴（动）")
        self.assertTrue(bypos[6]["moving"])
        self.assertEqual(bypos[6]["backs"], 0)
        self.assertEqual(bypos[1]["shiying"], "世")
        self.assertEqual(bypos[4]["shiying"], "应")
        self.assertEqual([r["missing"] for r in m["rows"]], [False] * 6)
        # HTML：18 张真实图（6×3），alt 可读；XSS 被转义
        html = self.D["coinHtml"]
        self.assertIn('class="ly-coin"', html)
        self.assertIn("铜钱", html)
        self.assertIn("本卦逐爻掷币记录 · 字为阴 / 背为阳", html)
        self.assertEqual(html.count("<img"), 18, "六爻铜钱应渲染 6×3=18 张真实图片")
        self.assertEqual(html.count("liuyao-coin-back.png"), 5, "1/1/3 枚背共 5 张背面图")
        self.assertEqual(html.count("liuyao-coin-front.png"), 13, "其余 13 张为正面字图")
        self.assertIn("1背 · 少阳", html)
        self.assertIn("3背 · 老阳（动）", html)
        self.assertIn("0背 · 老阴（动）", html)
        self.assertNotIn("未保存铜钱（手工录入或旧记录）", html)
        xss = self.D["coinXssHtml"]
        self.assertNotIn("<img src=x onerror=alert(1)>", xss)
        # raw 兼容：只有 raw.cast.lines 时也能取到，不合法结构安全降级
        self.assertTrue(self.D["rawCoinModel"]["hasCoins"])
        self.assertEqual(self.D["rawCoinModel"]["rows"][0]["position"], 6)
        self.assertFalse(self.D["badRawCoinModel"]["hasCoins"])

    def test_liuyao_coin_missing_and_partial_degrade(self):
        mm = self.D["coinMissingModel"]
        self.assertFalse(mm["hasCoins"])
        self.assertEqual(mm["missingText"], "未保存铜钱（手工录入或旧记录）")
        self.assertEqual(len(mm["rows"]), 6)
        self.assertTrue(all(r["missing"] for r in mm["rows"]))
        self.assertTrue(all(r["coins"] is None and r["faces"] == [] for r in mm["rows"]))
        mh = self.D["coinMissingHtml"]
        self.assertIn("未保存铜钱（手工录入或旧记录）", mh)
        self.assertEqual(mh.count("is-missing"), 12, "6 行 + 6 个空位容器")
        self.assertEqual(mh.count("ly-coin-empty"), 18)
        self.assertNotIn("<img", mh, "缺数据时不伪造铜钱图片")
        self.assertEqual(mh.count("未保存"), 7, "全缺说明 + 六行「未保存」")
        self.assertEqual(self.D["coinMissingLayout"]["note"], "未保存铜钱（手工录入或旧记录）")
        mj = self._joined("coinMissingDraw")
        self.assertIn("铜钱", mj)
        self.assertIn("本卦逐爻掷币记录 · 字为阴 / 背为阳", mj)
        self.assertIn("未保存铜钱（手工录入或旧记录）", mj)
        self.assertGreaterEqual(mj.count("未保存"), 7, "降级说明 + 六行「未保存」")

        pm = self.D["coinPartialModel"]
        self.assertTrue(pm["hasCoins"], "部分缺失仍展示真实铜钱")
        bypos = {r["position"]: r for r in pm["rows"]}
        self.assertFalse(bypos[1]["missing"])
        self.assertEqual(bypos[1]["faces"], ["back", "front", "front"])
        self.assertTrue(bypos[2]["missing"], "非法 coins 行应降级为未保存")
        self.assertIsNone(bypos[2]["coins"])
        self.assertEqual(bypos[2]["backs"], None)
        self.assertTrue(bypos[3]["missing"])
        ph = self.D["coinPartialHtml"]
        self.assertIn("1背 · 少阳", ph)
        self.assertEqual(ph.count("is-missing"), 10, "5 行 + 5 个空位容器")
        self.assertEqual(ph.count("<img"), 3, "仅第 1 行渲染 3 张真实图")
        self.assertEqual(ph.count("ly-coin-empty"), 15)
        self.assertNotIn("未保存铜钱（手工录入或旧记录）", ph, "部分缺失不显示全缺说明")
        self.assertEqual(ph.count("未保存"), 5)
        pj = self._joined("coinPartialDraw")
        self.assertIn("1背 · 少阳", pj)
        self.assertIn("未保存", pj)

    def test_liuyao_coin_export_layout_and_png(self):
        lay = self.D["coinLayout"]
        self.assertEqual(len(lay["rows"]), 6)
        self.assertEqual([r["row"]["posName"] for r in lay["rows"]], ["上爻", "五爻", "四爻", "三爻", "二爻", "初爻"])
        self.assertEqual(lay["coinD"], 30)
        self.assertEqual(lay["coinAreaW"], 106)
        self.assertEqual(lay["rows"][0]["lines"], ["0背 · 老阴（动）"])
        self.assertEqual(lay["rows"][1]["lines"], ["0背 · 少阴"])
        self.assertEqual(lay["rows"][2]["lines"], ["3背 · 老阳（动）"])
        self.assertEqual(lay["rows"][3]["lines"], ["1背 · 少阳"])
        self.assertEqual(lay["rows"][4]["lines"], ["0背 · 少阴"])
        self.assertEqual(lay["rows"][5]["lines"], ["1背 · 少阳"])
        self.assertGreater(lay["totalH"], 300)
        j = self._joined("coinDraw")
        for s in ("铜钱", "本卦逐爻掷币记录 · 字为阴 / 背为阳",
                  "上爻", "五爻", "四爻", "三爻", "二爻", "初爻",
                  "1背 · 少阳", "3背 · 老阳（动）", "0背 · 老阴（动）",
                  "规则解答", "AI 解读（已通过校验）", "免责声明：仅供内部娱乐参考", "生成时间："):
            self.assertIn(s, j, s)
        self.assertNotIn("未保存铜钱（手工录入或旧记录）", j)
        self.assertNotIn("未保存", j)
        self.assertNotIn("旧段_本卦_不应进入图片", j)
        d = self.D["coinDraw"]
        self.assertTrue(d.get("ok"))
        self.assertFalse(d.get("truncated"))
        # 全缺时有降级说明行，真实币卡为 42px 说明差；两者都按内容动态测高、不截断
        self.assertEqual(d["height"] + 42, self.D["lyOkDraw"]["height"])
        # 导出尺寸仍为 1280 宽，且更多内容不被固定高度截断
        self.assertEqual(d["width"], 1280)
        self.assertGreater(d["height"], 1560)
        # 铜钱布局与卦象卡在同一 1152 内容宽内
        self.assertLessEqual(lay["rowW"] + lay["rowX"], 1152)
        # 规整性：每行在行高内垂直居中且不超过行高
        for r in lay["rows"]:
            self.assertLessEqual(14 + len(r["lines"]) * 30, r["h"])
        # 导出布局同源：绘制与测高调用同一 exportLyCoinLayout
        self.assertIn("var lay = exportLyCoinLayout(ctx, coin, maxW);", self.js)

    def test_qimen_png_contains_nine_palaces_and_legend(self):
        joined = self._joined("qmOkDraw")
        for s in ("奇门复盘", "问事：这周适合加大投放吗？", "卦象 · 九宫", "坎一宫", "坤二宫",
                  "天蓬星", "休门", "戊", "值符", "值使", "空亡", "中五宫", "天禽寄坤二",
                  "专业盘解 · 定局法", "专业盘解 · 按所问取用神", "取用神：按所问主题",
                  "AI 解读（已通过校验）", "免责声明：仅供内部娱乐参考", "生成时间："):
            self.assertIn(s, joined, s)
        self.assertNotIn("旧段_九宫_不应进入图片", joined)

    def test_failed_and_off_png_show_explicit_no_ai(self):
        for key, expect_board in (("lyFailedDraw", "六神 · 六亲 · 纳甲 · 世应 · 动爻"), ("lyOffDraw", "六神 · 六亲 · 纳甲 · 世应 · 动爻"),
                                  ("qmFailedDraw", "卦象 · 九宫")):
            d = self.D[key]
            joined = self._joined(key)
            self.assertIn(expect_board, joined, key)
            self.assertIn("本次未生成 AI 解读", joined, key)
            self.assertIn("本图不含 AI 文案", joined, key)
            self.assertNotIn("整体来看，本月宜稳中求进。", joined, key)
            self.assertIn("免责声明：仅供内部娱乐参考，不构成投放建议；AI 辅助文案不自动执行任何投放动作。", joined, key)
            self.assertIn("生成时间：", joined, key)
            self.assertFalse(d["truncated"], key)

    def test_plan_png_still_works(self):
        joined = self._joined("planDraw")
        self.assertIn("计划诊断", joined)
        self.assertIn("计划复盘", joined)
        self.assertIn("诊断", joined)
        self.assertIn("消耗偏低，建议检查出价。", joined)
        self.assertIn("专业盘解 · 诊断", joined)
        self.assertIn("AI 解读（已通过校验）", joined)
        self.assertIn("观察", joined)
        self.assertIn("免责声明：仅供内部娱乐参考", joined)

    def test_missing_board_png_friendly_note(self):
        joined = self._joined("noBoardDraw")
        self.assertIn("盘面数据缺失", joined)
        self.assertIn("旧记录只有说明", joined)
        self.assertIn("本次未生成 AI 解读", joined)
        joined_qm = self._joined("qmNoBoardDraw")
        self.assertIn("盘面数据缺失", joined_qm)
        self.assertIn("旧奇门只有说明", joined_qm)

    def test_dynamic_height_and_truncation_notice(self):
        self.assertEqual(self.D["shortDraw"]["height"], 900, "内容很少时用最小高度 900，不留大片固定空白")
        self.assertGreater(self.D["lyOkDraw"]["height"], self.D["shortDraw"]["height"])
        self.assertGreater(self.D["qmOkDraw"]["height"], self.D["shortDraw"]["height"])
        huge = self.D["hugeDraw"]
        self.assertTrue(huge["ok"], huge.get("error"))
        self.assertTrue(huge["truncated"])
        self.assertEqual(huge["height"], 16000)
        self.assertIn("内容较长，已截断显示：完整内容请以页面为准，或分条导出。", huge["joined"])
        self.assertIn("免责声明：仅供内部娱乐参考", huge["joined"])
        self.assertIn("生成时间：", huge["joined"])
        self.assertGreater(self.D["hugeModelSections"], 100)

    def test_empty_record_does_not_crash(self):
        joined = self._joined("emptyDraw")
        self.assertIn("本记录没有规则解答正文。", joined)
        self.assertIn("本次未生成 AI 解读", joined)
        self.assertIn("免责声明：仅供内部娱乐参考", joined)
        self.assertEqual(self.D["emptyDraw"]["height"], 900)


# ==========================================================================
# 浏览器端到端（可选）：无头 Chrome 真实生成导出 PNG
# 默认运行；未找到 Chrome 时 SkipTest；可用 QC_SKIP_CHROME=1 显式跳过。
# 设置 QC_EXPORT_ARTIFACT_DIR=/tmp/xxx 会把导出的 PNG 落盘供人工查看。
# ==========================================================================
import base64
import http.server
import threading
import time
import urllib.parse


def _e2e_narr():
    return {
        "source": "ai_validated",
        "summary": "本卦乾为天变天风姤，整体势头偏强，但初爻发动提示起步阶段仍有反复。",
        "tips": ["先稳住节奏，再逐步加码。", "注意合同与退款条款的细节。"],
        "observations": ["世爻在初爻，事情还在起步阶段。"],
        "strengths": ["行动方向明确，团队执行力尚可。"],
        "cautions": ["避免一次性把预算打满。"],
        "next_steps": ["本周先做小规模测试，再按数据放量。"],
    }


def _e2e_ly_record(mode="ok"):
    ai = {"status": "ok" if mode == "ok" else mode, "narrative": _e2e_narr() if mode == "ok" else None}
    if mode == "failed":
        ai["error"] = "模型超时"
    disp = {
        "title": "六爻复盘",
        "subtitle": "本卦乾为天 · 变卦天风姤",
        "tone_label": "偏顺",
        "sections": [
            {"title": "本卦", "lines": ["乾为天：刚健中正，势头偏强。"]},
            {"title": "变卦", "lines": ["天风姤：遇合之象，需防反复。"]},
            {"title": "专业盘解 · 用神与世应", "lines": [{"label": "用神", "value": "父母爻"}, "世爻在初爻，宜稳中求进。"]},
            {"title": "行动建议", "lines": [{"label": "节奏", "value": "先小步测试，再按数据放量。"}]},
            {"title": "说明", "lines": ["以上为规则盘面解读，仅供参考。"]},
        ],
    }
    ben_lines = [
        {"position": 1, "four": 7, "six_spirit": "青龙", "relative": "父母", "stem": "甲", "branch": "子", "is_shi": True, "is_ying": False},
        {"position": 2, "four": 8, "six_spirit": "朱雀", "relative": "兄弟", "stem": "甲", "branch": "寅", "is_shi": False, "is_ying": False},
        {"position": 3, "four": 7, "six_spirit": "勾陈", "relative": "子孙", "stem": "甲", "branch": "辰", "is_shi": False, "is_ying": False},
        {"position": 4, "four": 9, "six_spirit": "螣蛇", "relative": "妻财", "stem": "壬", "branch": "午", "is_shi": False, "is_ying": True, "is_moving": True},
        {"position": 5, "four": 8, "six_spirit": "白虎", "relative": "官鬼", "stem": "壬", "branch": "申", "is_shi": False, "is_ying": False},
        {"position": 6, "four": 6, "six_spirit": "玄武", "relative": "父母", "stem": "壬", "branch": "戌", "is_shi": False, "is_ying": False, "is_moving": True, "xunkong": ["子", "丑"]},
    ]
    cast_lines = [
        {"position": 1, "four": 7, "coins": [1, 0, 0], "backs": 1},
        {"position": 2, "four": 8, "coins": [0, 0, 0], "backs": 0},
        {"position": 3, "four": 7, "coins": [1, 0, 0], "backs": 1},
        {"position": 4, "four": 9, "coins": [1, 1, 1], "backs": 3},
        {"position": 5, "four": 8, "coins": [0, 0, 0], "backs": 0},
        {"position": 6, "four": 6, "coins": [0, 0, 0], "backs": 0},
    ]
    art = {
        "id": "rec-e2e-ly-" + mode,
        "kind": "liuyao",
        "question": "本月投放节奏怎么安排？",
        "created_at": "2026-12-28T10:00:00+08:00",
        "display": disp,
        "canonical": {
            "cast": {"lines": cast_lines},
            "ben_gua": {"name": "乾为天", "palace": "乾宫", "upper_trigram": "乾", "lower_trigram": "乾",
                        "shi_line": 1, "ying_line": 4, "lines": ben_lines},
            "bian_gua": {"name": "天风姤", "palace": "巽宫", "upper_trigram": "巽", "lower_trigram": "乾",
                         "lines": ben_lines},
            "yong_shen": {"hidden": True, "flying_line": {"stem": "己", "branch": "酉"}},
        },
        "evidence": [{"id": "E1", "text": "世爻父母临青龙，主文书与合同。"}],
    }
    return {
        "id": "rec-e2e-ly-" + mode,
        "kind": "liuyao",
        "question": "本月投放节奏怎么安排？",
        "created_at": "2026-12-28T10:00:00+08:00",
        "title": "六爻复盘",
        "tone_label": "偏顺",
        "artifact": art,
        "ai_status": ai["status"],
        "ai": ai,
        "chat": [],
    }


def _e2e_qm_record(mode="failed"):
    ai = {"status": "ok" if mode == "ok" else mode, "narrative": _e2e_narr() if mode == "ok" else None}
    if mode == "failed":
        ai["error"] = "模型超时"
    palaces = []
    for no in range(1, 10):
        palaces.append({
            "no": no, "name": "宫%d" % no,
            "deity": "值符" if no == 2 else ("九地" if no == 1 else "九天"),
            "star": "天蓬星" if no == 1 else ("天芮星" if no == 2 else "天冲星"),
            "tg": "戊" if no == 1 else "乙",
            "men": "开门" if no == 6 else "休门",
            "earth_stem": "乙" if no == 1 else "戊",
            "flags": ["值符"] if no == 2 else (["值使"] if no == 6 else (["空亡"] if no == 1 else [])),
        })
    disp = {
        "title": "奇门复盘",
        "subtitle": "阳遁一局 · 拆补法",
        "tone_label": "偏稳",
        "sections": [
            {"title": "九宫", "lines": ["坎一宫：天蓬星、休门。"]},
            {"title": "专业盘解 · 定局法", "lines": ["拆补法起局，值符落坤二宫。"]},
            {"title": "行动建议", "lines": [{"label": "节奏", "value": "先观察再决策，避免冲动投入。"}]},
        ],
    }
    art = {
        "id": "rec-e2e-qm-" + mode,
        "kind": "qimen",
        "question": "这次合作能不能推进？",
        "created_at": "2026-12-28T11:00:00+08:00",
        "display": disp,
        "canonical": {
            "palaces": palaces,
            "center": {"ji_gong": "坤二", "ji_gong_palace": 2},
        },
    }
    return {
        "id": "rec-e2e-qm-" + mode,
        "kind": "qimen",
        "question": "这次合作能不能推进？",
        "created_at": "2026-12-28T11:00:00+08:00",
        "title": "奇门复盘",
        "tone_label": "偏稳",
        "artifact": art,
        "ai_status": ai["status"],
        "ai": ai,
        "chat": [],
    }


_E2E_SETTINGS = {
    "ok": True,
    "user": {"name": "测试用户", "uid": "u-test", "is_primary": False},
    "settings": {
        "configured": True,
        "source": "own",
        "has_key": True,
        "modules": {
            "liuyao": {"enabled": True, "auto": False},
            "qimen": {"enabled": True, "auto": False},
            "plan": {"enabled": True, "auto": False},
            "account": {"enabled": True, "auto": False},
        },
    },
}


def _e2e_handler():
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode("utf-8")
            elif isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/ai"):
                with open(os.path.join(WEB, "ai.html"), encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/html; charset=utf-8")
            if path == "/ai.js":
                with open(os.path.join(WEB, "ai.js"), encoding="utf-8") as f:
                    return self._send(200, f.read(), "application/javascript; charset=utf-8")
            if path == "/ai.css":
                with open(os.path.join(WEB, "ai.css"), encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/css; charset=utf-8")
            if path == "/logo.png" or path == "/favicon.ico":
                return self._send(200, _PNG_1X1, "image/png")
            if path in ("/api/ai/assets/liuyao-coin-front.png", "/api/ai/assets/liuyao-coin-back.png"):
                fn = "ai-coin-front.png" if path.endswith("front.png") else "ai-coin-back.png"
                with open(os.path.join(WEB, fn), "rb") as f:
                    return self._send(200, f.read(), "image/png")
            if path == "/api/ai/settings":
                return self._send(200, _E2E_SETTINGS)
            if path == "/api/ai/history":
                return self._send(200, {"ok": True, "records": [
                    _e2e_ly_record("ok"),
                    _e2e_qm_record("failed"),
                    _e2e_ly_record("off"),
                ], "has_more": False})
            if path.startswith("/api/ai/history/"):
                rid = urllib.parse.unquote(path[len("/api/ai/history/"):])
                rec = None
                if rid == "rec-e2e-ly-ok":
                    rec = _e2e_ly_record("ok")
                elif rid == "rec-e2e-ly-off":
                    rec = _e2e_ly_record("off")
                elif rid == "rec-e2e-qm-failed":
                    rec = _e2e_qm_record("failed")
                if rec is not None:
                    return self._send(200, {"ok": True, "record": rec})
                return self._send(404, {"ok": False, "error": {"code": "not_found", "message": "记录不存在"}})
            return self._send(404, {"ok": False, "error": {"code": "not_found", "message": "not found"}})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            try:
                req = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                req = {}
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/divination/liuyao/cast":
                lines = [
                    {"position": 1, "four": 7, "coins": [1, 0, 0], "backs": 1},
                    {"position": 2, "four": 8, "coins": [0, 0, 0], "backs": 0},
                    {"position": 3, "four": 7, "coins": [1, 0, 0], "backs": 1},
                    {"position": 4, "four": 9, "coins": [1, 1, 1], "backs": 3},
                    {"position": 5, "four": 8, "coins": [0, 0, 0], "backs": 0},
                    {"position": 6, "four": 6, "coins": [0, 0, 0], "backs": 0},
                ]
                return self._send(200, {"ok": True, "lines": lines})
            if path == "/api/divination/liuyao":
                q = str((req or {}).get("question") or "")
                if "失败重试" in q:
                    return self._send(200, {"ok": True, "record": _e2e_ly_record("failed")})
                return self._send(200, {"ok": True, "record": _e2e_ly_record("ok")})
            if path == "/api/divination/qimen":
                return self._send(200, {"ok": True, "record": _e2e_qm_record("failed")})
            if path == "/api/ai/interpret":
                rid = str((req or {}).get("record_id") or "")
                rec = _e2e_ly_record("ok")
                if rid:
                    rec["id"] = rid
                    rec["artifact"]["id"] = rid
                return self._send(200, {"ok": True, "record": rec, "ai": rec["ai"]})
            if path == "/api/ai/followup":
                rid = str((req or {}).get("record_id") or "")
                msg = str((req or {}).get("message") or "")
                if rid != "rec-e2e-ly-ok":
                    return self._send(404, {"ok": False, "error": {"code": "not_found", "message": "记录不存在"}})
                reply = "这是 AI 追问回答。"
                chat = [{"role": "user", "content": msg}, {"role": "assistant", "content": reply}]
                return self._send(200, {"ok": True, "record_id": rid, "reply": reply, "chat": chat})
            return self._send(404, {"ok": False, "error": {"code": "not_found", "message": "not found"}})

    return Handler


_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


class ExportBrowserTest(unittest.TestCase):
    """无头 Chrome 真实页面：起卦页/记录页导出、1440/390、AI 成功/失败/关闭。"""

    @classmethod
    def setUpClass(cls):
        from test_ai_drawer_r8 import _get_browser
        cls.chrome = _get_browser()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _e2e_handler())
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.art_dir = os.environ.get("QC_EXPORT_ARTIFACT_DIR") or ""
        if cls.art_dir:
            os.makedirs(cls.art_dir, exist_ok=True)
        try:
            cls.chrome.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce"}]})
        except Exception:
            pass

    @classmethod
    def tearDownClass(cls):
        try:
            cls.chrome.call("Emulation.clearDeviceMetricsOverride")
        except Exception:
            pass
        try:
            cls.server.shutdown()
            cls.server.server_close()
        except Exception:
            pass

    # ---- 小工具 ----
    def _wait(self, expr, timeout=25):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                v = self.chrome.eval(expr)
                if v:
                    return v
                last = v
            except Exception as exc:
                last = exc
            time.sleep(0.05)
        raise AssertionError("等待页面条件超时: %s (last=%r)" % (expr, last))

    def _evalj(self, expr):
        raw = self.chrome.eval("JSON.stringify(" + expr + ")")
        return json.loads(raw) if raw else None

    def _metrics(self, width, height, mobile=False):
        self.chrome.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": 1, "mobile": mobile,
        })
        time.sleep(0.15)

    def _goto(self, path):
        self.chrome.call("Page.navigate", {"url": self.base + path})
        self._wait("document.readyState === 'complete' && !!document.getElementById('lyQ') && !!document.getElementById('modalMask')", 20)
        time.sleep(0.25)

    def _export_btn_info(self, scope_sel):
        return self._evalj(
            "(function(){var b=document.querySelector(%s); if(!b) return null;"
            "var r=b.getBoundingClientRect(); var cs=window.getComputedStyle(b);"
            "return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width,height:r.height,"
            "text:(b.textContent||'').trim(),hidden:!!b.hidden,display:cs.display,visibility:cs.visibility,"
            "op:!!b.offsetParent, vw:window.innerWidth, vh:window.innerHeight};})()" % json.dumps(scope_sel)
        )

    def _click_export(self, scope_sel, wait_timeout=25):
        self.chrome.eval("window.__lastExport = null; true")
        clicked = self.chrome.eval(
            "(function(){var b=document.querySelector(%s); if(!b) return false; b.click(); return true;})()" % json.dumps(scope_sel)
        )
        self.assertTrue(clicked, "未找到导出按钮: " + scope_sel)
        self._wait("!!(document.getElementById('modalMask') && !document.getElementById('modalMask').hidden)", 5)
        body = self.chrome.eval("document.getElementById('modalBody').innerText || ''")
        self.assertIn("卦象图", body)
        self.assertIn("本次未生成 AI 解读", body)
        self.assertIn("本地生成", body)
        self.chrome.eval("(function(){var a=document.querySelectorAll('#modalActions .btn'); a[a.length-1].click(); return true;})()")
        self._wait("!!(window.__lastExport && window.__lastExport.canvas && window.__lastExport.height > 0)", wait_timeout)
        return self._evalj(
            "(function(){var e=window.__lastExport; var m=e.model; var url='';"
            "try{url=e.canvas.toDataURL('image/png');}catch(err){url='ERR:'+err;}"
            "var bright=0,seen=0; try{var c=e.canvas, ctx=c.getContext('2d');"
            "var img=ctx.getImageData(0,0,c.width,c.height).data;"
            "for(var y=0;y<c.height;y+=17){for(var x=0;x<c.width;x+=13){var i=(y*c.width+x)*4;seen++;"
            "if(img[i]>120||img[i+1]>120||img[i+2]>120) bright++;}}}catch(err2){bright=-1;}"
            "return {height:e.height,width:e.width,truncated:e.truncated,"
            "kind:m.kind,kindCn:m.kindCn,title:m.title,question:m.question,"
            "boardHas:!!(m.board&&m.board.has),sections:(m.sections||[]).map(function(s){return s.title;}),"
            "sectionRows:(m.sections||[]).reduce(function(n,s){return n+((s.rows||[]).length);},0),"
            "aiOk:!!(m.ai&&m.ai.ok),aiNote:(m.ai&&m.ai.note)||'',"
            "groups:((m.ai&&m.ai.groups)||[]).map(function(g){return g.title;}),"
            "coins:(m.board&&m.board.coins)?{has:!!m.board.coins.hasCoins,missingText:m.board.coins.missingText||'',"
            "rows:(m.board.coins.rows||[]).map(function(r){return {position:r.position,posName:r.posName,missing:!!r.missing,"
            "backs:r.backs,yaoText:r.yaoText,faces:r.faces||[],coins:r.coins};})}:null,"
            "disclaimer:m.disclaimer||'',generatedAt:m.generatedAt||'',url:url,bright:bright,seen:seen};})()"
        )

    def _save_png(self, name, info):
        if not self.art_dir:
            return
        url = info.get("url") or ""
        if url.startswith("data:image/png;base64,"):
            with open(os.path.join(self.art_dir, name), "wb") as f:
                f.write(base64.b64decode(url.split(",", 1)[1]))

    def _save_shot(self, name):
        """保存当前页面截图（用于交付目视）；未指定 QC_EXPORT_ARTIFACT_DIR 时跳过。"""
        if not self.art_dir:
            return
        shot = self.chrome.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True})
        data = shot.get("data") or ""
        if data:
            with open(os.path.join(self.art_dir, name), "wb") as f:
                f.write(base64.b64decode(data))

    def _assert_png(self, info, min_png=20000):
        self.assertTrue(str(info["url"]).startswith("data:image/png;base64,"), "PNG 编码失败: %r" % str(info["url"])[:120])
        self.assertGreater(len(info["url"]), min_png)
        self.assertGreater(info["bright"], 80, "图片疑似空白: bright=%s" % info["bright"])
        self.assertGreater(info["height"], 900)
        self.assertIn("免责声明", info["disclaimer"])
        self.assertTrue(info["generatedAt"], "生成时间缺失")

    def _cast_liuyao(self, question="本月投放节奏怎么安排？"):
        self.chrome.eval(
            "(function(){var q=document.getElementById('lyQ'); q.value=%s;"
            "q.dispatchEvent(new Event('input',{bubbles:true})); document.getElementById('lyGo').click(); return true;})()"
            % json.dumps(question)
        )
        self._wait("!!document.querySelector('#lyResult .result-actions [data-export-rec]')", 25)
        time.sleep(0.15)

    def _gua_info(self, scope_sel):
        return self._evalj(
            "(function(){var scope=document.querySelector(%s); var g=scope?scope.querySelector('.ly-gua'):null; if(!g) return null;"
            "var rows=[].map.call(g.querySelectorAll('.ly-gua-row'),function(x){return {p:x.getAttribute('data-position'),overflow:x.scrollWidth-x.clientWidth};});"
            "var names=[].map.call(g.querySelectorAll('.ly-gua-name'),function(x){return (x.textContent||'').trim();});"
            "var metas=[].map.call(g.querySelectorAll('.ly-gua-meta-text'),function(x){return (x.textContent||'').trim();});"
            "var meta=metas.length?g.querySelector('.ly-gua-meta-text'):null; var hint=g.querySelector('.ly-gua-hint'); var r=g.getBoundingClientRect();"
            "return {exists:true,rows:rows,names:names,metaDisplay:meta?getComputedStyle(meta).display:'',metaText:metas.join(' | '),"
            "hintDisplay:hint?getComputedStyle(hint).display:'',hint:hint?(hint.textContent||'').trim():'',left:r.left,right:r.right,width:r.width,"
            "vw:window.innerWidth,docW:document.documentElement.scrollWidth,text:(g.textContent||'').trim(),oldTable:!!scope.querySelector('.ly-table')};})()"
            % json.dumps(scope_sel)
        )

    def _coin_info(self, scope_sel):
        return self._evalj(
            "(function(){var scope=document.querySelector(%s); var c=scope?scope.querySelector('.ly-coin'):null; if(!c) return null;"
            "var imgsOf=function(root){return [].map.call(root.querySelectorAll('.ly-coin-img'),function(im){var rr=im.getBoundingClientRect();"
            "return {ok:!!(im.complete&&im.naturalWidth>0),nw:im.naturalWidth,w:rr.width,alt:im.getAttribute('alt')||'',src:im.getAttribute('src')||''};});};"
            "var rows=[].map.call(c.querySelectorAll('.ly-coin-row'),function(x){"
            "var im=imgsOf(x); return {p:x.getAttribute('data-position'),missing:x.classList.contains('is-missing'),"
            "pos:((x.querySelector('.ly-coin-pos')||{}).innerText||'').trim(),text:(x.innerText||'').trim(),imgs:im,"
            "overflow:x.scrollWidth-x.clientWidth,html:x.innerHTML};});"
            "var imgs=imgsOf(c); var r=c.getBoundingClientRect(); var side=c.closest('.detail-side'); var prev=c.previousElementSibling;"
            "var hint=c.querySelector('.ly-coin-hint'); var miss=c.querySelector('.ly-coin-missing');"
            "return {exists:true,rows:rows,imgCount:imgs.length,imgOk:imgs.filter(function(i){return i.ok;}).length,imgs:imgs,"
            "missingText:miss?(miss.innerText||'').trim():'',hint:hint?(hint.innerText||'').trim():'',"
            "left:r.left,right:r.right,width:r.width,clientW:c.clientWidth,scrollW:c.scrollWidth,"
            "docW:document.documentElement.scrollWidth,vw:window.innerWidth,visible:!!c.offsetParent,"
            "inDetailSide:!!side,prevText:prev?(prev.innerText||'').trim().slice(0,24):'',text:(c.innerText||'').trim()};})()"
            % json.dumps(scope_sel)
        )

    def _open_first_record(self):
        self._goto("/ai?view=records")
        self.chrome.eval("(function(){var t=document.querySelector('.tab[data-tab=\"records\"]'); t.click(); return true;})()")
        self._wait("document.querySelectorAll('.rec-row[data-open]').length >= 3", 15)
        self.chrome.eval("(function(){document.querySelectorAll('.rec-row[data-open]')[0].click(); return true;})()")
        self._wait("!!document.querySelector('#recDetail [data-exp]')", 10)
        self._wait("(document.querySelector('#recDetail h3')||{}).innerText === '六爻复盘'", 10)
        self._wait("document.querySelectorAll('#recDetail .ly-coin-row').length === 6", 10)
        self._wait("[].every.call(document.querySelectorAll('#recDetail .ly-coin-img'), function(im){return im.complete && im.naturalWidth > 0;})", 10)
        time.sleep(0.15)

    def test_01_cast_liuyao_ok_1440(self):
        self._metrics(1440, 1000)
        self._goto("/ai?view=cast")
        self._cast_liuyao()
        b = self._export_btn_info("#lyResult .result-actions [data-export-rec]")
        self.assertIsNotNone(b, "起卦结果未渲染导出按钮")
        self.assertIn("导出复盘长图 PNG", b["text"])
        self.assertGreater(b["width"], 0)
        self.assertGreater(b["height"], 0)
        self.assertTrue(b["op"])
        self.assertNotEqual(b["display"], "none")
        self.assertNotEqual(b["visibility"], "hidden")
        self.assertGreaterEqual(b["left"], 0)
        self.assertLessEqual(b["right"], 1440 + 1)
        hint = self.chrome.eval("(function(){var h=document.querySelector('#lyResult .result-actions .hint'); return h?(h.innerText||'').trim():'';})()")
        self.assertIn("本地生成", hint)
        self.assertIn("不上传服务器", hint)
        g = self._gua_info("#lyResult")
        self.assertIsNotNone(g, "1440 起卦结果未渲染新六爻卦象卡 .ly-gua")
        self.assertEqual([r["p"] for r in g["rows"]], ["6", "5", "4", "3", "2", "1"], "卦象行应为上爻在上、初爻在下")
        self.assertEqual(g["names"], ["乾为天", "天风姤"])
        self.assertIn("六神 · 六亲 · 纳甲 · 世应 · 动爻", g["hint"])
        self.assertNotEqual(g["metaDisplay"], "none")
        self.assertIn("上乾下乾 · 乾宫 · 世在初爻", g["metaText"])
        self.assertIn("上巽下乾 · 巽宫", g["metaText"])
        self.assertTrue(all(r["overflow"] <= 1 for r in g["rows"]), "1440 卦象行出现横向溢出: %r" % g["rows"])
        self.assertLessEqual(g["right"], 1440 + 1)
        self.assertLessEqual(g["docW"], 1440)
        self.assertFalse(g["oldTable"], "页面仍渲染旧六爻表 .ly-table")
        for s in ("伏：己酉", "空 子丑", "世", "应", "动"):
            self.assertIn(s, g["text"], s)
        info = self._click_export("#lyResult .result-actions [data-export-rec]")
        self.assertEqual(info["kind"], "liuyao")
        self.assertTrue(info["boardHas"])
        self.assertTrue(info["aiOk"])
        self.assertIn("专业盘解 · 用神与世应", info["sections"])
        self.assertIn("行动建议", info["sections"])
        self.assertIn("说明", info["sections"])
        self.assertGreaterEqual(info["sectionRows"], 4, "规则解答正文行缺失")
        self.assertNotIn("本卦", info["sections"])
        self.assertNotIn("变卦", info["sections"])
        self.assertIn("观察", info["groups"])
        self.assertIn("下一步", info["groups"])
        self._assert_png(info)
        self._save_png("cast_liuyao_ok_1440.png", info)

    def test_02_cast_qimen_failed_1440(self):
        self._metrics(1440, 1000)
        self._goto("/ai?view=cast")
        self.chrome.eval("(function(){var t=document.querySelector('.tab[data-tab=\"qimen\"]'); t.click(); return true;})()")
        self._wait("!document.getElementById('sec-qimen').hidden", 5)
        self.chrome.eval(
            "(function(){var q=document.getElementById('qmQ'); q.value='这次合作能不能推进？';"
            "q.dispatchEvent(new Event('input',{bubbles:true})); document.getElementById('qmGo').click(); return true;})()"
        )
        self._wait("!!document.querySelector('#qmResult .result-actions [data-export-rec]')", 20)
        b = self._export_btn_info("#qmResult .result-actions [data-export-rec]")
        self.assertIsNotNone(b, "奇门起局结果未渲染导出按钮")
        self.assertIn("导出复盘长图 PNG", b["text"])
        self.assertTrue(b["op"])
        self.assertGreaterEqual(b["left"], 0)
        self.assertLessEqual(b["right"], 1440 + 1)
        info = self._click_export("#qmResult .result-actions [data-export-rec]")
        self.assertEqual(info["kind"], "qimen")
        self.assertTrue(info["boardHas"])
        self.assertFalse(info["aiOk"])
        self.assertIn("本次未生成 AI 解读", info["aiNote"])
        self.assertIn("本图不含 AI 文案", info["aiNote"])
        self.assertIn("专业盘解 · 定局法", info["sections"])
        self.assertGreaterEqual(info["sectionRows"], 2, "奇门规则解答正文行缺失")
        self.assertNotIn("九宫", info["sections"])
        self.assertEqual(info["groups"], [])
        self._assert_png(info)
        self._save_png("cast_qimen_failed_1440.png", info)

    def test_03_records_detail_exports_1440(self):
        self._metrics(1440, 1000)
        self._goto("/ai?view=records")
        self.chrome.eval("(function(){var t=document.querySelector('.tab[data-tab=\"records\"]'); t.click(); return true;})()")
        self._wait("document.querySelectorAll('.rec-row[data-open]').length >= 3", 15)
        # 1) AI 成功记录
        self.chrome.eval("(function(){document.querySelectorAll('.rec-row[data-open]')[0].click(); return true;})()")
        self._wait("!!document.querySelector('#recDetail [data-exp]')", 10)
        self._wait("(document.querySelector('#recDetail h3')||{}).innerText === '六爻复盘'", 10)
        dg = self._gua_info("#recDetail")
        self.assertIsNotNone(dg, "记录详情未渲染新六爻卦象卡")
        self.assertEqual([r["p"] for r in dg["rows"]], ["6", "5", "4", "3", "2", "1"])
        self.assertEqual(dg["names"], ["乾为天", "天风姤"])
        self.assertTrue(all(r["overflow"] <= 1 for r in dg["rows"]))
        self.assertFalse(dg["oldTable"], "记录详情仍渲染旧六爻表")
        self.assertIn("伏：己酉", dg["text"])
        b = self._export_btn_info("#recDetail [data-exp]")
        self.assertIsNotNone(b)
        self.assertIn("导出复盘长图 PNG", b["text"])
        info = self._click_export("#recDetail [data-exp]")
        self.assertEqual(info["kind"], "liuyao")
        self.assertTrue(info["aiOk"])
        self.assertTrue(info["boardHas"])
        self._assert_png(info)
        self._save_png("detail_liuyao_ok_1440.png", info)
        # 2) AI 失败记录（奇门）
        self.chrome.eval("(function(){document.querySelectorAll('.rec-row[data-open]')[1].click(); return true;})()")
        self._wait("(document.querySelector('#recDetail h3')||{}).innerText === '奇门复盘'", 10)
        info = self._click_export("#recDetail [data-exp]")
        self.assertEqual(info["kind"], "qimen")
        self.assertFalse(info["aiOk"])
        self.assertIn("本次未生成 AI 解读", info["aiNote"])
        self._assert_png(info)
        self._save_png("detail_qimen_failed_1440.png", info)
        # 3) AI 关闭记录（六爻）
        self.chrome.eval("(function(){document.querySelectorAll('.rec-row[data-open]')[2].click(); return true;})()")
        self._wait("(document.querySelector('#recDetail h3')||{}).innerText === '六爻复盘'", 10)
        info = self._click_export("#recDetail [data-exp]")
        self.assertEqual(info["kind"], "liuyao")
        self.assertFalse(info["aiOk"])
        self.assertIn("本次未生成 AI 解读", info["aiNote"])
        self.assertTrue(info["boardHas"])
        self._assert_png(info)
        self._save_png("detail_liuyao_off_1440.png", info)

    def test_04_cast_liuyao_ok_390(self):
        self._metrics(390, 844, mobile=True)
        self._goto("/ai?view=cast")
        self._cast_liuyao()
        b = self._export_btn_info("#lyResult .result-actions [data-export-rec]")
        self.assertIsNotNone(b, "390px 起卦结果未渲染导出按钮")
        self.assertIn("导出复盘长图 PNG", b["text"])
        self.assertGreater(b["width"], 0)
        self.assertGreater(b["height"], 0)
        self.assertTrue(b["op"])
        self.assertNotEqual(b["display"], "none")
        self.assertNotEqual(b["visibility"], "hidden")
        self.assertGreaterEqual(b["left"], 0)
        self.assertLessEqual(b["right"], 390 + 1)
        wrap = self._evalj(
            "(function(){var a=document.querySelector('#lyResult .result-actions'); if(!a) return null;"
            "var r=a.getBoundingClientRect(); return {left:r.left,right:r.right,scrollW:a.scrollWidth,clientW:a.clientWidth};})()"
        )
        self.assertIsNotNone(wrap)
        self.assertGreaterEqual(wrap["left"], 0)
        self.assertLessEqual(wrap["right"], 390 + 1)
        g = self._gua_info("#lyResult")
        self.assertIsNotNone(g, "390px 未渲染新六爻卦象卡")
        self.assertEqual([r["p"] for r in g["rows"]], ["6", "5", "4", "3", "2", "1"])
        self.assertEqual(g["names"], ["乾为天", "天风姤"])
        self.assertEqual(g["metaDisplay"], "none", "390px 应隐藏表头 meta 文案")
        self.assertNotEqual(g["hintDisplay"], "none")
        self.assertTrue(all(r["overflow"] <= 1 for r in g["rows"]), "390 卦象行横向溢出: %r" % g["rows"])
        self.assertLessEqual(g["right"], 390 + 1)
        self.assertLessEqual(g["docW"], 390)
        self.assertFalse(g["oldTable"])
        for s in ("伏：己酉", "空 子丑", "世", "应"):
            self.assertIn(s, g["text"], s)
        info = self._click_export("#lyResult .result-actions [data-export-rec]")
        self.assertEqual(info["kind"], "liuyao")
        self.assertTrue(info["aiOk"])
        self.assertIn("专业盘解 · 用神与世应", info["sections"])
        self._assert_png(info)
        self._save_png("cast_liuyao_ok_390.png", info)

    def test_05_cast_liuyao_after_followup_uses_latest_rec_1440(self):
        """追问更新最新记录后，重新起卦/追问重绘仍导出最新数据（旧闭包不残留）。"""
        self._metrics(1440, 1000)
        self._goto("/ai?view=cast")
        self._cast_liuyao()
        # 起卦后按钮绑定 S.ly.record：确认弹窗出现并导出当前记录的完整内容
        self.chrome.eval("(function(){document.querySelector('#lyResult .result-actions [data-export-rec]').click(); return true;})()")
        self._wait("!document.getElementById('modalMask').hidden", 5)
        self.chrome.eval("(function(){var a=document.querySelectorAll('#modalActions .btn'); a[a.length-1].click(); return true;})()")
        self._wait("!!(window.__lastExport && window.__lastExport.model)", 20)
        self.assertEqual(self.chrome.eval("window.__lastExport.model.question"), "本月投放节奏怎么安排？")
        # 再点一次确认弹窗仍可打开（绑定未丢）
        self.chrome.eval("(function(){window.__lastExport=null;document.querySelector('#lyResult .result-actions [data-export-rec]').click(); return true;})()")
        self._wait("!document.getElementById('modalMask').hidden", 5)
        self.chrome.eval("(function(){var a=document.querySelectorAll('#modalActions .btn'); a[0].click(); return true;})()")
        self._wait("document.getElementById('modalMask').hidden", 5)
        self.assertEqual(self.chrome.eval("window.__lastExport"), None)

    def test_06_cast_failed_retry_then_export_uses_latest_ok_rec_1440(self):
        """AI 失败起卦 → 点重试成功 → 导出应绑定最新 ok 记录（不是失败时的旧闭包）。"""
        self._metrics(1440, 1000)
        self._goto("/ai?view=cast")
        self._cast_liuyao("失败重试：本月投放节奏怎么安排？")
        self._wait("!!document.querySelector('#lyAI .ai-card.failed [data-ai-regen]')", 10)
        self.assertIsNotNone(self._export_btn_info("#lyResult .result-actions [data-export-rec]"), "AI 失败时导出入口仍应存在")
        self.chrome.eval("(function(){document.querySelector('#lyAI .ai-card.failed [data-ai-regen]').click(); return true;})()")
        self._wait("!!document.querySelector('#lyAI .ai-card.on [data-ai-followup]')", 20)
        self._wait("!!document.querySelector('#lyResult .result-actions [data-export-rec]')", 10)
        info = self._click_export("#lyResult .result-actions [data-export-rec]")
        self.assertEqual(info["kind"], "liuyao")
        self.assertTrue(info["aiOk"], "重试成功后导出仍按失败旧记录生成")
        self.assertIn("观察", info["groups"])
        self.assertEqual(info["question"], "本月投放节奏怎么安排？")
        self._assert_png(info)
        self._save_png("cast_liuyao_retry_ok_1440.png", info)

    def test_07_cast_followup_then_export_latest_rec_1440(self):
        """追问成功重绘 AI 卡后，导出按钮仍绑定最新记录；chat 不整段倒进图片。"""
        self._metrics(1440, 1000)
        self._goto("/ai?view=cast")
        self._cast_liuyao()
        self._wait("!!document.querySelector('#lyAI [data-fu-input]')", 10)
        self.chrome.eval(
            "(function(){var i=document.querySelector('#lyAI [data-fu-input]'); i.value='这个结论的依据是什么？';"
            "i.dispatchEvent(new Event('input',{bubbles:true}));"
            "document.querySelector('#lyAI [data-fu-send]').click(); return true;})()"
        )
        self._wait("!!document.querySelector('#lyAI .fu-msg.ai')", 15)
        self._wait("!!document.querySelector('#lyResult .result-actions [data-export-rec]')", 10)
        info = self._click_export("#lyResult .result-actions [data-export-rec]")
        self.assertEqual(info["kind"], "liuyao")
        self.assertTrue(info["aiOk"])
        self.assertIn("观察", info["groups"])
        has_chat = self.chrome.eval("JSON.stringify(window.__lastExport.model).indexOf('这是 AI 追问回答') >= 0")
        self.assertFalse(has_chat, "追问 chat 不应整段进入导出图片")
        self._assert_png(info)
        self._save_png("cast_liuyao_after_followup_1440.png", info)

    def test_08_liuyao_gua_320_no_overflow(self):
        """320px 窄屏：卦象卡不把页面撑出横向滚动，表头 meta 隐藏，行内不溢出。"""
        self._metrics(320, 720, mobile=True)
        self._goto("/ai?view=cast")
        self._cast_liuyao()
        g = self._gua_info("#lyResult")
        self.assertIsNotNone(g, "320px 未渲染新六爻卦象卡")
        self.assertEqual([r["p"] for r in g["rows"]], ["6", "5", "4", "3", "2", "1"])
        self.assertEqual(g["names"], ["乾为天", "天风姤"])
        self.assertEqual(g["metaDisplay"], "none", "320px 应隐藏表头 meta 文案")
        self.assertTrue(all(r["overflow"] <= 1 for r in g["rows"]), "320 卦象行横向溢出: %r" % g["rows"])
        self.assertGreaterEqual(g["left"], 0)
        self.assertLessEqual(g["right"], 320 + 1)
        self.assertLessEqual(g["docW"], 320, "320px 页面出现横向滚动")
        self.assertFalse(g["oldTable"])
        for s in ("伏：己酉", "空 子丑", "世", "应"):
            self.assertIn(s, g["text"], s)
        self._assert_png(self._click_export("#lyResult .result-actions [data-export-rec]"))

    def test_09_coins_cast_and_detail_1440(self):
        """R19：起卦结果页与记录详情右侧都展示逐爻真实铜钱（6 行 / 18 张图），导出同步铜钱。"""
        self._metrics(1440, 1000)
        self._goto("/ai?view=cast")
        self._cast_liuyao()
        self._wait("document.querySelectorAll('#lyResult .ly-coin-row').length === 6", 10)
        self._wait("[].every.call(document.querySelectorAll('#lyResult .ly-coin-img'), function(im){return im.complete && im.naturalWidth > 0;})", 10)
        ci = self._coin_info("#lyResult")
        self.assertIsNotNone(ci, "1440 起卦结果未展示铜钱卡 .ly-coin")
        self.assertEqual([r["p"] for r in ci["rows"]], ["6", "5", "4", "3", "2", "1"], "铜钱行应为上爻在上、初爻在下")
        self.assertEqual(ci["imgCount"], 18, "起卦结果铜钱应为 6 行 × 3 枚")
        self.assertEqual(ci["imgOk"], 18, "起卦结果铜钱有图片未加载: %r" % [i for i in ci["imgs"] if not i["ok"]])
        self.assertTrue(all(not r["missing"] for r in ci["rows"]))
        self.assertEqual(ci["missingText"], "", "真实铜钱记录不应显示降级说明")
        self.assertIn("本卦逐爻掷币记录", ci["text"])
        for s in ("0背 · 老阴（动）", "0背 · 少阴", "3背 · 老阳（动）", "1背 · 少阳"):
            self.assertIn(s, ci["text"], "铜钱行文字缺少：%s" % s)
        self.assertTrue(all(r["overflow"] <= 1 for r in ci["rows"]), "铜钱行横向溢出: %r" % [(r["p"], r["overflow"]) for r in ci["rows"]])
        self.assertLessEqual(ci["right"], 1440 + 1)
        self.assertLessEqual(ci["docW"], 1440)
        self.assertTrue(self.chrome.eval("!!document.querySelector('#lyAI .ai-card')"), "左列加铜钱后 AI 卡不应消失")
        self.assertIsNotNone(self._export_btn_info("#lyResult .result-actions [data-export-rec]"), "起卦结果导出按钮应仍在")
        self.chrome.eval("(function(){var c=document.querySelector('#lyResult .ly-coin'); if(c) c.scrollIntoView({block:'center'}); return true;})()")
        time.sleep(0.25)
        self._save_shot("page_cast_coins_1440.png")
        info = self._click_export("#lyResult .result-actions [data-export-rec]")
        self.assertEqual(info["kind"], "liuyao")
        self.assertIsNotNone(info["coins"], "导出模型缺少铜钱区块")
        self.assertTrue(info["coins"]["has"])
        self.assertEqual(len(info["coins"]["rows"]), 6)
        self.assertEqual([str(r["position"]) for r in info["coins"]["rows"]], ["6", "5", "4", "3", "2", "1"])
        self.assertEqual([r["backs"] for r in info["coins"]["rows"]], [0, 0, 3, 1, 0, 1])
        self.assertTrue(all(not r["missing"] for r in info["coins"]["rows"]))
        self.assertGreater(info["height"], 1560, "含铜钱/卦象/规则/AI 的导出应高于旧固定 1560")
        self._assert_png(info)
        self._save_png("coins_cast_liuyao_1440.png", info)

        self._open_first_record()
        dc = self._coin_info("#recDetail")
        self.assertIsNotNone(dc, "记录详情未展示铜钱卡 .ly-coin")
        self.assertTrue(dc["inDetailSide"], "铜钱卡应位于记录详情右侧 .detail-side 栏")
        self.assertTrue(dc["prevText"].startswith("操作"), "铜钱卡应紧接在「操作」卡之后，实际前块: %r" % dc["prevText"])
        self.assertTrue(dc["visible"], "记录详情铜钱卡应可见")
        self.assertEqual([r["p"] for r in dc["rows"]], ["6", "5", "4", "3", "2", "1"])
        self.assertEqual(dc["imgCount"], 18)
        self.assertEqual(dc["imgOk"], 18, "记录详情铜钱有图片未加载: %r" % [i for i in dc["imgs"] if not i["ok"]])
        self.assertEqual(dc["missingText"], "")
        self.assertTrue(all(r["overflow"] <= 1 for r in dc["rows"]))
        self.assertLessEqual(dc["right"], 1440 + 1)
        self.assertLessEqual(dc["docW"], 1440)
        self.assertIsNotNone(self._export_btn_info("#recDetail [data-exp]"), "记录详情导出按钮应仍在")
        self.chrome.eval("(function(){var c=document.querySelector('#recDetail .ly-coin'); if(c) c.scrollIntoView({block:'center'}); return true;})()")
        time.sleep(0.25)
        self._save_shot("page_detail_coins_1440.png")
        dinfo = self._click_export("#recDetail [data-exp]")
        self.assertIsNotNone(dinfo["coins"], "记录详情导出模型缺少铜钱区块")
        self.assertTrue(dinfo["coins"]["has"])
        self.assertEqual([str(r["position"]) for r in dinfo["coins"]["rows"]], ["6", "5", "4", "3", "2", "1"])
        self.assertEqual([r["backs"] for r in dinfo["coins"]["rows"]], [0, 0, 3, 1, 0, 1])
        self._assert_png(dinfo)
        self._save_png("coins_detail_liuyao_1440.png", dinfo)

    def test_10_coins_cast_390_320_no_overflow(self):
        """390/320：起卦结果页铜钱卡与记录详情铜钱卡均可见、18 图加载、不横向溢出。"""
        for width in (390, 320):
            with self.subTest(width=width):
                self._metrics(width, 844, mobile=True)
                self._goto("/ai?view=cast")
                self._cast_liuyao()
                self._wait("document.querySelectorAll('#lyResult .ly-coin-row').length === 6", 10)
                self._wait("[].every.call(document.querySelectorAll('#lyResult .ly-coin-img'), function(im){return im.complete && im.naturalWidth > 0;})", 10)
                ci = self._coin_info("#lyResult")
                self.assertIsNotNone(ci, "%d 起卦结果未展示铜钱卡" % width)
                self.assertEqual([r["p"] for r in ci["rows"]], ["6", "5", "4", "3", "2", "1"])
                self.assertEqual(ci["imgCount"], 18)
                self.assertEqual(ci["imgOk"], 18, "%d 起卦结果铜钱图未全部加载" % width)
                self.assertTrue(all(r["overflow"] <= 1 for r in ci["rows"]), "%d 铜钱行横向溢出: %r" % (width, [(r["p"], r["overflow"]) for r in ci["rows"]]))
                self.assertGreaterEqual(ci["left"], 0)
                self.assertLessEqual(ci["right"], width + 1)
                self.assertLessEqual(ci["docW"], width, "%d 结果页出现横向滚动" % width)
                self.assertLessEqual(max(i["w"] for i in ci["imgs"]), 24, "%d 窄屏铜钱图应缩小" % width)
                self.chrome.eval("(function(){var c=document.querySelector('#lyResult .ly-coin'); if(c) c.scrollIntoView({block:'center'}); return true;})()")
                time.sleep(0.25)
                self._save_shot("page_cast_coins_%d.png" % width)
                info = self._click_export("#lyResult .result-actions [data-export-rec]")
                self.assertTrue(info["coins"]["has"])
                self._assert_png(info)
                self._save_png("coins_cast_liuyao_%d.png" % width, info)

                self._open_first_record()
                dc = self._coin_info("#recDetail")
                self.assertIsNotNone(dc, "%d 记录详情未展示铜钱卡" % width)
                self.assertTrue(dc["inDetailSide"])
                self.assertTrue(dc["visible"])
                self.assertEqual([r["p"] for r in dc["rows"]], ["6", "5", "4", "3", "2", "1"])
                self.assertEqual(dc["imgCount"], 18)
                self.assertEqual(dc["imgOk"], 18, "%d 记录详情铜钱图未全部加载" % width)
                self.assertTrue(all(r["overflow"] <= 1 for r in dc["rows"]), "%d 详情铜钱行横向溢出: %r" % (width, [(r["p"], r["overflow"]) for r in dc["rows"]]))
                self.assertGreaterEqual(dc["left"], 0)
                self.assertLessEqual(dc["right"], width + 1)
                self.assertLessEqual(dc["docW"], width, "%d 记录详情出现横向滚动" % width)
                self._save_shot("page_detail_coins_%d.png" % width)


if __name__ == "__main__":
    unittest.main()
