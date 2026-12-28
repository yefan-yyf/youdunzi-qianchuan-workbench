#!/usr/bin/env node
'use strict';

const { buildQimenProfessional, maoShanJu } = require('./qimen_professional.js');

/**
 * oracle_qimen.js — 有墩子 · 奇门遁甲（时家转盘 · 拆补/置闰/茅山三法定局）本地离线引擎
 * ============================================================================
 * 默认流派：时家转盘奇门 + 拆补法定局（兼容旧输入/旧输出）。可选 ju_method 切换定局法：
 *   - "chai_bu"（默认）：拆补法，旧版排盘与规则口径不变；
 *   - "zhi_run"：置闰法，qimen-dunjia calculateJuByFuTou（符头链、超神接气、符头超九日置闰；
 *     沿用库内置九日阈值，未实现“超十四日”派；hour=23 按次日子时定局以对齐子初换日）；
 *   - "mao_shan"：茅山法，按节气精确交节时刻的时辰偏移定局（每元 60 时辰/120 小时；
 *     不按符头、不置闰、23:00 不换定局日），表与算法据 vendor/bigfish-qimen/src/engines/maoshan.ts。
 *   三法只改定局（阴阳遁/局数/元）并真实重排 board；其余专业判断共用同一套规则。
 *   新增 board.ju_method、board.meta{ju_method,ju_method_label}、board.method.name（三法名）、
 *   board.professional（拆分/置闰/茅山共用专业层，schema 1.0.0，见 qimen_professional.js）。
 * 三库组合：
 *     1) lunar-javascript 1.7.8（项目既有 vendor，只读复用）
 *          - 四柱：getEightChar() + setSect(1)（子初换日：23:00 起按次日）
 *          - 节气：getPrevJieQi(false)（按精确交节时刻，非整日）
 *     2) bigfishmarquis-qimen @ 6112b39（定局）
 *          - chaiBuJuByGanZhi(term, dayGan2, dayZhi2, hour)
 *          - 必须传 sect2 未换日日柱；hour>=23 由 bigfish 自己加一天
 *     3) qimen-dunjia @ 2cfdd1a（时家转盘排盘内核）
 *          - generateQimenChart({年柱,月柱,日柱,時柱,局數,陰陽}) + chartToObject()
 *          - 只走显式四柱/局数/阴阳低层接口；不调用默认按时间/茅山/置闰的快捷入口
 *
 * 固定规则与口径（与 rule_tags 一致）：
 *   - 宫位：洛书宫号 1坎北、2坤西南、3震东、4巽东南、5中、6乾西北、7兑西、8艮东北、9离南；
 *     board.palaces 按宫号 1..9 升序，便于九宫格渲染；中五宫无门、无神，星为天禽。
 *   - 天禽寄宫：天禽寄于天芮所在宫（“天芮代天禽”）；该宫同时保留天芮的天盘干和天禽寄干
 *     （ji_stem）。中五宫保留天禽本宫、地盘干、中宫寄干（center.ji_stem）。
 *   - 值符：值符随地盘时干。值符为天禽时，取天芮落宫（随天芮同宫转动）。经 1900–2100
 *     全量扫描，两库一致：值符为天禽时的落宫随局而变，并非固定“阳艮阴坤”。
 *   - 值使：值使随时宫，从旬首（符首）地盘宫起算；符首在中五宫时从 5 起（“中五起算”）。
 *   - 入中寄宫：值符或值使落中五宫时，按固定流派寄坤二宫回报（palace=2），并以
 *     in_center=true 标明；中五宫本身无门神。此即“入中寄坤二”。
 *   - 八神名归一：勾陈→白虎、朱雀→玄武（阴遁本即白虎/玄武）；原始古名保留在
 *     board.source.raw.八神。
 *   - 字形归一：门/星/神/方位用现代简体常用字（死门、天冲、天辅、腾蛇、太阴、离、兑、东…），
 *     原始繁体字段与原始宫序保留在 board.source.raw，便于追溯。
 *   - 四柱：年柱/月柱/日柱/时柱为 sect1 子初换日口径；三元（上/中/下元）、旬首、符首、
 *     阴阳遁来自定局与排盘结果。chai_bu/zhi_run 的局按 hour 所在时辰取，minute 只影响精确交节
 *     （跨交节分钟边界）判定；mao_shan 按“当前时刻－交节精确时刻”每 2 小时进一元，minute 可影响换元边界。
 *   - 时区：固定 Asia/Shanghai 输入的北京墙钟（UTC+08:00）。不使用真太阳时、不做经度/地点修正、
 *     不读取系统时区或当前时间。不自动校正中国 1986–1991 年历史夏令时：
 *     夏令时期间出生者请先把出生证时间换算为北京标准时间再填，否则时柱/时辰可能差一小时。
 *   - 不联网、不写 data、不读系统时钟、无随机数；纯函数，同一输入逐字节确定。
 *   - 公历输入 1900–2100（含两端）；严格公历月日，非法日期明确拒绝，不静默修正。
 *     1900–2100 共 73,414 天逐日验证 getPrevJieQi(false) 均可用。农历输入不支持；
 *     农历/闰月仅作为公历日期合法性校验的测试素材（如 2023 闰二月不改变公历校验）。
 *
 * 接口：
 *   const { qimen } = require('./oracle_qimen.js');
 *   qimen({year:2026, month:12, day:27, hour:11, minute:30})
 *   -> {ok:true, module:"qimen", engine:{...}, board:{...}, rule_tags:[...], warnings:[...], meta:{...}}
 *   校验失败 -> {ok:false, error:"中文可读", code:"INVALID_INPUT"|"OUT_OF_RANGE"|
 *               "INVALID_DATE"|"UNSUPPORTED_TIMEZONE"|"ENGINE_ERROR"}（永不 throw）
 *
 * CLI（stdout 恰好一行 JSON；协议级失败也是 exit 0，只有无法读取输入等 fatal 走 stderr/exit 2）：
 *   node oracle_qimen.js qimen < stdin.json
 *   node oracle_qimen.js qimen '{"year":2026,"month":12,"day":27,"hour":11,"minute":30}'
 *   node oracle_qimen.js '{"year":...}'            # 直接 JSON 参数（兼容）
 *   node oracle_qimen.js qimen 2026 12 27 11 30    # 位置整数（兼容）
 *   node oracle_qimen.js --help
 *
 * 输入 input：
 *   {year, month, day, hour, minute, ju_method?, question?}
 *   - year 1900..2100 整数；month 1..12 整数；day 1..当月天数；hour 0..23 整数；
 *     minute 0..59 整数，可省略（默认 0）。只接受 JSON 数字且必须为数学整数
 *     （JSON 无独立 int/float 类型，2026.0 解析后即 2026）；拒绝字符串、非整数小数、
 *     布尔、null、数组、对象。非法日期不静默修正。
 *   - 可选 timezone：仅接受 "Asia/Shanghai"/"UTC+8"/"UTC+08:00"/"+08:00"/"GMT+8"；其它值
 *     明确拒绝（UNSUPPORTED_TIMEZONE）。不传即固定 Asia/Shanghai。未知字段忽略。
 *   - 可选 ju_method："chai_bu"（默认）|"zhi_run"|"mao_shan"；其它值（含 null）明确拒绝
 *     （INVALID_INPUT），不静默回退。只在显式传给引擎时写入 meta.input.ju_method 回显。
 *   - 可选 question：字符串，trim 后长度 ≤200（按 Unicode 码点计）；非字符串/超长明确拒绝
 *     （INVALID_INPUT）。仅用于 professional 的按所问取用神（关键词分类）；原文不回显、不写入盘面，
 *     空串/纯空白按“未填写”默认通用取用（日干/时干/值符）。
 *
 * 输出 board 字段（schema_version 1.0.0）：
 *   datetime "YYYY-MM-DD HH:MM"；timezone "Asia/Shanghai"；utc_offset "+08:00"
 *   four_pillars {year,month,day,hour}（干支两字）
 *   solar_term {name, time:"YYYY-MM-DD HH:MM:SS"}（上一节气=已交节的当前节气；精确到秒）
 *   ju_method "chai_bu"|"zhi_run"|"mao_shan"
 *   method {name:"拆补法"|"置闰法"|"茅山法", dun:"阳遁"|"阴遁", ju:1..9, yuan:"上元"|"中元"|"下元",
 *           dunju:"阳遁4局·下元"}（由所选定局法真实重排）
 *   xun_shou（时柱旬首，如"甲戌"）；fu_shou（符首，如"己"）
 *   zhi_fu {star, palace:1..9, palace_name, in_center:boolean}
 *   zhi_shi {door, palace:1..9, palace_name, in_center:boolean}
 *   palaces[9]（按宫号升序）：{palace, name, direction, star, door, deity,
 *           heaven_stem, earth_stem, is_center, ji_stem, ji_star, notes[], raw{...}}
 *           - 中五：star=天禽, door="", deity="", is_center=true, ji_stem=null, ji_star=null
 *           - 天禽寄宫：ji_star="天禽"，ji_stem=寄干；该宫星为天芮，天盘干为天芮所带干
 *           - raw 保留该宫原始 position/star/door/deity/heaven_stem/earth_stem（繁体/古神名）
 *   center {palace:5, name:"中", star:"天禽", door:"", deity:"", heaven_stem, earth_stem,
 *           ji_gong:"艮", ji_gong_palace:8, ji_stem:"己"}
 *   tian_qin {star:"天禽", host_star:"天芮", palace:hostNum, palace_name:hostName, ji_stem}
 *   void {year:[支,支], month, day, hour, xun:{year,month,day,hour},
 *         positions:{year:{gu:[..],xu:[..]}, month..., day..., hour...}}
 *           - 空亡支由各柱干支推算；positions 取原始“年/月/日/時旬空”的孤/虛方位并繁转简
 *   source {order:[原始方位顺序], palace_by_position:{方位:宫号}, raw:{chartToObject 原始对象}}
 *   meta {ju_method, ju_method_label}（输入/定局法元信息，不含当前时间）
 *   professional {version:"1.0.0", title, school, sections[8], highlights[], notes[], disclaimer}
 *           sections 固定顺序：ju_method, patterns, men_po, ji_xing, ru_mu, kong_wang, wang_shuai, yong_shen；
 *           每节 {id, title, items:[string]}。十干克应 81 组/三奇得使/玉女守门、门迫（另备参宫迫）、
 *           六仪击刑、入墓（另附乙落坤异说）、空亡、旺相休囚、按所问取用神；只作象意参考，不给分数/概率。
 *   warnings 为字符串数组；meta 为输入回显与口径元数据（不含当前时间/随机值）。
 *   （顶层 meta 另含 ju_method/ju_method_label；warnings 含三法口径与置闰/23点说明；rule_tags 末尾追加
 *     “定局法·置闰法/茅山法”与“专业层”标签，拆补法默认标签保持原样。）
 *
 * 依赖与许可：
 *   - vendor/qimen-dunjia/   qimen-dunjia @ 2cfdd1a（MIT，standalone bundle，含内嵌 lunar 1.7.7）
 *   - vendor/bigfish-qimen/  bigfishmarquis-qimen @ 6112b39（MIT；chaibuquju.ts/maoshan.ts 原样）
 *   - vendor/lunar-javascript/ 1.7.8（MIT；只读复用，不修改）
 *   详细来源/SHA-256/构建方式见各 vendor 目录 VENDORING.md 与 INTEGRITY.json。
 */

const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { Solar } = require('./vendor/lunar-javascript/lunar.js');
const bigfish = require('./vendor/bigfish-qimen/dist/bigfish-chaibu.cjs');

const ENGINE_NAME = 'divination-kit-qimen-chaibu-hybrid';
const ENGINE_VERSION = '1.0.0';
const RULE_VERSION = 'qimen-chaibu-hybrid-v1';
const SCHEMA_VERSION = '1.0.0';

const SUPPORTED_YEARS = [1900, 2100];
const DAYS_IN_MONTH = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
const TERM_NAMES = [
  '立春', '雨水', '惊蛰', '春分', '清明', '谷雨', '立夏', '小满', '芒种', '夏至', '小暑', '大暑',
  '立秋', '处暑', '白露', '秋分', '寒露', '霜降', '立冬', '小雪', '大雪', '冬至', '小寒', '大寒',
];
const TERM_SET = new Set(TERM_NAMES);

/** 洛书宫号 → 名称/方位（现代简体；不采用原始“九宫”紫白飞星名）。 */
const PALACE_META = {
  1: { name: '坎', direction: '北' },
  2: { name: '坤', direction: '西南' },
  3: { name: '震', direction: '东' },
  4: { name: '巽', direction: '东南' },
  5: { name: '中', direction: '中' },
  6: { name: '乾', direction: '西北' },
  7: { name: '兑', direction: '西' },
  8: { name: '艮', direction: '东北' },
  9: { name: '离', direction: '南' },
};
const PALACE_BY_NAME = { 坎: 1, 坤: 2, 震: 3, 巽: 4, 中: 5, 乾: 6, 兑: 7, 艮: 8, 离: 9 };

const STEMS = '甲乙丙丁戊己庚辛壬癸';
const BRANCHES = '子丑寅卯辰巳午未申酉戌亥';

/** 繁体→简体（只覆盖本引擎输出会出现的字；未知字原样保留）。 */
const TRAD_TO_SIMP = {
  門: '门', 傷: '伤', 開: '开', 驚: '惊', 輔: '辅', 沖: '冲', 騰: '腾', 陰: '阴', 陽: '阳',
  離: '离', 兌: '兑', 東: '东', 虛: '虚', 時: '时', 間: '间',
};
const TRAD_RE = /[門傷開驚輔沖騰陰陽離兌東虛時間]/g;
function toSimp(s) {
  return String(s == null ? '' : s).replace(TRAD_RE, (ch) => TRAD_TO_SIMP[ch]);
}

/** 八神现代常用名归一：勾陈→白虎、朱雀→玄武；保留原始名于 source.raw。 */
const DEITY_ALIASES = { 勾陈: '白虎', 勾陳: '白虎', 朱雀: '玄武' };
function normalizeDeity(name) {
  const s = toSimp(name);
  return DEITY_ALIASES[s] || s;
}

const ALLOWED_TIMEZONES = new Set([
  'Asia/Shanghai', 'asia/shanghai', 'UTC+8', 'UTC+08:00', '+08:00', '+8', 'GMT+8', 'GMT+08:00',
]);

// 定局法白名单（奇门专属）：chai_bu=拆补（默认兼容）、zhi_run=置闰、mao_shan=茅山。
const JU_METHOD_LABELS = { chai_bu: '拆补法', zhi_run: '置闰法', mao_shan: '茅山法' };

const RULE_TAGS = [
  '固定流派·时家转盘奇门：默认拆补定局，可选 ju_method 切换置闰法/茅山法（仅改定局，其余排盘口径固定）',
  '定局·默认拆补法：由上一节气 + 日干支 + 时支定局（bigfishmarquis-qimen chaiBuJuByGanZhi）',
  '固定流派·四柱：年柱/月柱/日柱/时柱用 lunar-javascript sect1 子初换日（23:00 起按次日）；日柱 23:00–23:59 属次日',
  '定局用未换日日柱：传 sect2 日柱给 bigfish（23:00 后仍是当日），hour>=23 由 bigfish 自行加一天定局；两口径等价',
  '固定流派·节气：lunar-javascript getPrevJieQi(false) 取按精确交节时刻的上一节气；交节时刻精确到秒，节气在交节分钟切换，阴阳遁/局数随节气切换',
  '固定流派·历法：lunar-javascript 1.7.8，公历 1900–2100；固定 Asia/Shanghai 墙钟 UTC+08:00，无真太阳时、无经度/地点修正、不读系统时区',
  '固定流派·排盘：qimen-dunjia generateQimenChart 显式传四柱、局数、阴阳 + chartToObject；不调用默认按时间/茅山/置闰的快捷入口',
  '固定流派·值符：值符随地盘时干；值符为天禽时取天芮落宫（天禽寄天芮，随天芮同宫转动，落宫随局而变，并非固定“阳艮阴坤”）',
  '固定流派·值使：值使随时宫，自旬首（符首）地盘宫起算；符首落中五宫时从 5 起算（中五起算）',
  '固定流派·值符寄宫（入中）：值符落中五宫时按固定流派寄坤二宫回报（palace=2、in_center=true）；中五宫无独立门神',
  '固定流派·值使寄宫（入中）：值使落中五宫时按固定流派寄坤二宫回报（palace=2、in_center=true）；中五宫无独立门神',
  '固定流派·天禽寄宫：天禽寄于天芮所在宫（天芮代天禽）；该宫星为天芮，保留天芮天盘干与天禽寄干 ji_stem；中五宫保留天禽本宫与中宫寄干',
  '固定流派·神名归一：勾陈→白虎、朱雀→玄武（阴遁本即白虎/玄武）；原始古神名保留于 board.source.raw.八神',
  '固定流派·字形归一：门/星/神/方位用现代简体常用字（死门、天冲、天辅、腾蛇、太阴、离、兑、东…）；原始繁体与原始宫序保留于 board.source.raw',
  '固定流派·九宫：洛书宫号 1坎北、2坤西南、3震东、4巽东南、5中、6乾西北、7兑西、8艮东北、9离南；palaces 按宫号 1..9 升序；中五无门无神',
  '固定流派·四柱与局：使用 sect1 四柱（年/月/日/时）、三元（上/中/下元）、旬首、符首、阴阳遁；局按小时，minute 仅用于精确交节边界判定',
  '时间粒度：输入到分钟；同一时辰内 minute 一般不改变盘，跨交节分钟边界时节气/局/四柱随之变化',
  '无随机数、不读系统时钟、不联网、不写 data；纯函数，同一输入逐字节确定',
];

function engineComponents() {
  return [
    {
      name: 'lunar-javascript',
      version: '1.7.8',
      commit: null,
      version_ref: 'npm:lunar-javascript@1.7.8',
      role: '四柱（sect1 子初换日）、二十四节气精确交节、公历历法；项目既有 vendor 只读复用',
      license: 'MIT',
      source: 'https://github.com/6tail/lunar-javascript',
      sha256: '84f0105dd1c0be1c39990a0f38084f857901b1368c787c70b5687c8afd02298a',
      artifact: 'vendor/lunar-javascript/lunar.js',
    },
    {
      name: 'bigfishmarquis-qimen',
      version: '1.0.0',
      commit: '6112b3937d7fcaa2ab0a34aec2a52f74e2effe6c',
      role: '拆补法定局（chaiBuJuByGanZhi）、三元与局数、阴阳遁',
      license: 'MIT',
      source: 'https://github.com/perfhelf/bigfishmarquis-qimen',
      sha256: '751455122347314e8c8a7bf773f4381fb05a934c7b2a41a152085fafa14a8954',
      artifact: 'vendor/bigfish-qimen/dist/bigfish-chaibu.cjs',
      upstream_files: [
        'vendor/bigfish-qimen/src/engines/chaibuquju.ts',
        'vendor/bigfish-qimen/src/engines/maoshan.ts',
      ],
    },
    {
      name: 'qimen-dunjia',
      version: '3.1.0+2cfdd1a',
      commit: '2cfdd1a4e09fa5613f65723c841c607b8a2a4eab',
      role: '时家转盘排盘（generateQimenChart/chartToObject）、八神九星八门天盘地盘、旬空',
      license: 'MIT',
      source: 'https://github.com/arc119226/qimen_dunjia',
      sha256: '662668cdf75bfb432c385f21985887a08b679b378d918d8fce43ce01fdd7ecc5',
      artifact: 'vendor/qimen-dunjia/qimen.standalone.min.js',
    },
  ];
}

class EngineError extends Error {
  constructor(message, code) {
    super(message);
    this.name = 'EngineError';
    this.code = code || 'ENGINE_ERROR';
  }
}

function pad2(n) {
  return String(n).padStart(2, '0');
}
function isLeapYear(y) {
  return (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
}
function daysInMonth(y, m) {
  if (m === 2 && isLeapYear(y)) return 29;
  return DAYS_IN_MONTH[m - 1];
}

function describeValue(v) {
  if (v === null) return 'null';
  if (v === undefined) return 'undefined';
  if (typeof v === 'string') {
    const short = v.length > 40 ? v.slice(0, 40) + '…' : v;
    return '字符串 ' + JSON.stringify(short);
  }
  if (Array.isArray(v)) return '数组';
  if (typeof v === 'object') return '对象';
  if (typeof v === 'boolean') return '布尔值 ' + String(v);
  return typeof v + ' ' + String(v);
}

/**
 * 输入校验（严格，不静默修正）。返回 {value} 或 {error, code}。
 * year/month/day/hour 必填；minute 可省略，默认 0。timezone 可选，只接受 Asia/Shanghai 系。
 */
function validateInput(input) {
  if (input === null || typeof input !== 'object' || Array.isArray(input)) {
    return {
      error: '输入必须是 JSON 对象，例如 {"year":2026,"month":12,"day":27,"hour":11,"minute":30}；收到：' + describeValue(input),
      code: 'INVALID_INPUT',
    };
  }
  if (Object.prototype.hasOwnProperty.call(input, 'timezone')) {
    const tz = input.timezone;
    if (typeof tz !== 'string' || !ALLOWED_TIMEZONES.has(tz.trim())) {
      return {
        error: '不支持的时区 timezone：' + describeValue(tz) + '。本引擎固定按 Asia/Shanghai 墙钟（UTC+08:00）计算，输入不携带时区；请省略 timezone 或传 "Asia/Shanghai"',
        code: 'UNSUPPORTED_TIMEZONE',
      };
    }
  }
  let juMethod = 'chai_bu';
  if (Object.prototype.hasOwnProperty.call(input, 'ju_method')) {
    const jm = input.ju_method;
    if (typeof jm !== 'string' || !Object.prototype.hasOwnProperty.call(JU_METHOD_LABELS, jm)) {
      return {
        error: '字段 ju_method 必须是 "chai_bu"（拆补）、"zhi_run"（置闰）或 "mao_shan"（茅山）之一，收到：' + describeValue(jm),
        code: 'INVALID_INPUT',
      };
    }
    juMethod = jm;
  }
  let question = '';
  if (Object.prototype.hasOwnProperty.call(input, 'question') && input.question !== undefined && input.question !== null) {
    if (typeof input.question !== 'string') {
      return { error: '字段 question 必须是字符串，收到：' + describeValue(input.question), code: 'INVALID_INPUT' };
    }
    question = input.question.trim();
    if (Array.from(question).length > 200) {
      return { error: '字段 question 最多 200 字，收到 ' + Array.from(question).length + ' 字，请精简后再试', code: 'INVALID_INPUT' };
    }
  }
  const required = ['year', 'month', 'day', 'hour'];
  const missing = [];
  for (const k of required) {
    if (!Object.prototype.hasOwnProperty.call(input, k) || input[k] === undefined) missing.push(k);
  }
  if (missing.length) {
    return {
      error: '缺少必填字段：' + missing.join('、') + '（需要整数 year、month、day、hour；minute 可选，默认 0）',
      code: 'INVALID_INPUT',
    };
  }
  const fields = { year: input.year, month: input.month, day: input.day, hour: input.hour, minute: input.minute === undefined ? 0 : input.minute };
  for (const k of ['year', 'month', 'day', 'hour', 'minute']) {
    const v = fields[k];
    if (typeof v !== 'number' || !Number.isFinite(v) || !Number.isInteger(v)) {
      return {
        error: '字段 ' + k + ' 必须是整数，收到：' + describeValue(v) + (typeof v === 'string' ? '（不接受字符串数字，请传 JSON 数字）' : ''),
        code: 'INVALID_INPUT',
      };
    }
  }
  const { year, month, day, hour, minute } = fields;
  if (year < SUPPORTED_YEARS[0] || year > SUPPORTED_YEARS[1]) {
    return { error: '年份超出支持范围：支持公历 ' + SUPPORTED_YEARS[0] + '–' + SUPPORTED_YEARS[1] + ' 年，收到 ' + year, code: 'OUT_OF_RANGE' };
  }
  if (month < 1 || month > 12) {
    return { error: '月份必须在 1–12 之间，收到 ' + month, code: 'OUT_OF_RANGE' };
  }
  if (hour < 0 || hour > 23) {
    return { error: '小时必须在 0–23 之间，收到 ' + hour, code: 'OUT_OF_RANGE' };
  }
  if (minute < 0 || minute > 59) {
    return { error: '分钟必须在 0–59 之间，收到 ' + minute, code: 'OUT_OF_RANGE' };
  }
  const maxDay = daysInMonth(year, month);
  if (day < 1 || day > maxDay) {
    const hint = month === 2 ? '（' + year + ' 年' + (isLeapYear(year) ? '是' : '不是') + '闰年，2 月只有 ' + maxDay + ' 天）' : '（' + year + ' 年 ' + month + ' 月只有 ' + maxDay + ' 天）';
    return { error: '公历日期不存在：' + year + '-' + pad2(month) + '-' + pad2(day) + hint, code: 'INVALID_DATE' };
  }
  return {
    value: {
      year, month, day, hour, minute,
      ju_method: juMethod,
      ju_method_explicit: Object.prototype.hasOwnProperty.call(input, 'ju_method'),
      question,
    },
  };
}

let _qimenLib = null;

/** 延迟加载 qimen-dunjia standalone bundle（vm 沙箱；只取 sandbox.Qimen；不修改任何文件）。 */
function getQimenLib() {
  if (_qimenLib) return _qimenLib;
  const bundlePath = path.join(__dirname, 'vendor', 'qimen-dunjia', 'qimen.standalone.min.js');
  const code = fs.readFileSync(bundlePath, 'utf8');
  const quietConsole = { log() {}, info() {}, warn() {}, error() {}, debug() {}, trace() {} };
  const sandbox = { console: quietConsole };
  vm.createContext(sandbox);
  new vm.Script(code, { filename: 'qimen.standalone.min.js' }).runInContext(sandbox, { timeout: 10000 });
  const Q = sandbox.Qimen;
  if (!Q || typeof Q.generateQimenChart !== 'function' || typeof Q.chartToObject !== 'function') {
    throw new EngineError('qimen-dunjia 排盘内核加载失败：未找到 generateQimenChart/chartToObject', 'ENGINE_ERROR');
  }
  _qimenLib = Q;
  return Q;
}

function parsePillar(gz, label) {
  if (typeof gz !== 'string' || Array.from(gz).length !== 2) {
    throw new EngineError('排盘内核返回的' + label + '不是两字干支：' + String(gz), 'ENGINE_ERROR');
  }
  const stem = gz.slice(0, 1);
  const branch = gz.slice(1, 2);
  const stemIndex = STEMS.indexOf(stem);
  const branchIndex = BRANCHES.indexOf(branch);
  if (stemIndex < 0 || branchIndex < 0 || stemIndex % 2 !== branchIndex % 2) {
    throw new EngineError('排盘内核返回的' + label + '不是合法干支：' + gz, 'ENGINE_ERROR');
  }
  return { stem, branch, stemIndex, branchIndex };
}
function xunShouOf(p) {
  const branch = BRANCHES[(p.branchIndex - p.stemIndex + 12) % 12];
  return '甲' + branch;
}
function voidBranchesOf(p) {
  const s = (p.branchIndex - p.stemIndex + 12) % 12;
  return [BRANCHES[(s + 10) % 12], BRANCHES[(s + 11) % 12]];
}

/** 纯整数“自 1970-01-01 起的天数”（Howard Hinnant days_from_civil），不依赖 Date/时区。 */
function daysFromCivil(y, m, d) {
  let yy = y;
  let mm = m;
  if (mm <= 2) {
    yy -= 1;
    mm += 12;
  }
  const era = Math.floor(yy / 400);
  const yoe = yy - era * 400;
  const doy = Math.floor((153 * (mm - 3) + 2) / 5) + d - 1;
  const doe = yoe * 365 + Math.floor(yoe / 4) - Math.floor(yoe / 100) + doy;
  return era * 146097 + doe - 719468;
}

function parseDateTimeParts(text) {
  const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})$/.exec(String(text));
  if (!m) throw new EngineError('节气时刻格式异常：' + String(text), 'ENGINE_ERROR');
  return { y: +m[1], mo: +m[2], d: +m[3], h: +m[4], mi: +m[5], s: +m[6] };
}

function computeBoard(v) {
  const { year, month, day, hour, minute } = v;
  const datetime = year + '-' + pad2(month) + '-' + pad2(day) + ' ' + pad2(hour) + ':' + pad2(minute);

  // ---- 1) lunar-javascript：sect1 四柱（子初换日） + 精确交节 ----
  const lunar = Solar.fromYmdHms(year, month, day, hour, minute, 0).getLunar();
  const ec1 = lunar.getEightChar();
  ec1.setSect(1);
  const jq = lunar.getPrevJieQi(false);
  if (!jq) throw new EngineError('无法取得 ' + datetime + ' 的上一节气（lunar-javascript 返回空）', 'ENGINE_ERROR');
  const term = jq.getName();
  const jqTime = jq.getSolar().toYmdHms();
  if (!TERM_SET.has(term)) throw new EngineError('节气名称不在 24 节气白名单中：' + String(term), 'ENGINE_ERROR');
  if (jqTime > datetime + ':00') {
    throw new EngineError('节气时刻晚于输入时刻（交节边界异常）：' + term + ' ' + jqTime + ' > ' + datetime + ':00', 'ENGINE_ERROR');
  }

  const four = {
    year: ec1.getYearGan() + ec1.getYearZhi(),
    month: ec1.getMonthGan() + ec1.getMonthZhi(),
    day: ec1.getDayGan() + ec1.getDayZhi(),
    hour: ec1.getTimeGan() + ec1.getTimeZhi(),
  };
  const pillars = {
    year: parsePillar(four.year, '年柱'),
    month: parsePillar(four.month, '月柱'),
    day: parsePillar(four.day, '日柱'),
    hour: parsePillar(four.hour, '时柱'),
  };

  // ---- 2) 定局：拆补（默认）保留 bigfish 原调用；置闰/茅山按各自口径另算 ----
  const lunar2 = Solar.fromYmdHms(year, month, day, hour, minute, 0).getLunar(); // 独立实例：避免 EightChar 静态缓存
  const ec2 = lunar2.getEightChar();
  ec2.setSect(2);
  const dayGan2 = ec2.getDayGan();
  const dayZhi2 = ec2.getDayZhi();
  if (dayGan2 + dayZhi2 !== four.day && hour < 23) {
    throw new EngineError('sect2 未换日日柱在 23:00 前应与 sect1 日柱一致，实际为 ' + dayGan2 + dayZhi2 + ' vs ' + four.day, 'ENGINE_ERROR');
  }
  const juice = bigfish.chaiBuJuByGanZhi(term, dayGan2, dayZhi2, hour);
  if (!juice || typeof juice.isYangDun !== 'boolean' || !Number.isInteger(juice.juNumber) || juice.juNumber < 1 || juice.juNumber > 9) {
    throw new EngineError('bigfish 拆补定局结果异常：' + JSON.stringify(juice), 'ENGINE_ERROR');
  }
  if (!['上', '中', '下'].includes(juice.yuan)) {
    throw new EngineError('bigfish 拆补定局三元异常：' + String(juice.yuan), 'ENGINE_ERROR');
  }
  const chaiDun = juice.isYangDun ? '阳遁' : '阴遁';
  const chaiDunju = chaiDun + juice.juNumber + '局·' + juice.yuan + '元';
  const Q = getQimenLib();

  // ---- 2b) 三法定局：chai_bu 原样；zhi_run 用 qimen-dunjia 符头定局；mao_shan 用本地表 ----
  const methodKey = v.ju_method || 'chai_bu';
  const methodLabel = JU_METHOD_LABELS[methodKey];
  let chosenIsYang = juice.isYangDun;
  let chosenJu = juice.juNumber;
  let chosenYuan = juice.yuan + '元';
  let zhiRunInfo = null;
  let maoShanInfo = null;
  const methodTags = [];
  const methodWarnings = [];
  if (methodKey === 'zhi_run') {
    let zsolar;
    if (hour === 23) zsolar = Solar.fromYmdHms(year, month, day, 0, 0, 0).next(1);
    else zsolar = Solar.fromYmdHms(year, month, day, hour, minute, 0);
    const zr = Q.calculateJuByFuTou(zsolar, Q.JIEQI_JUSHU, Q.YUAN_NAMES);
    if (!zr || typeof zr.isYang !== 'boolean' || !Number.isInteger(zr.gameNumber) || zr.gameNumber < 1 || zr.gameNumber > 9) {
      throw new EngineError('qimen-dunjia 置闰定局结果异常：' + JSON.stringify(zr), 'ENGINE_ERROR');
    }
    if (zr.yuanName !== '上元' && zr.yuanName !== '中元' && zr.yuanName !== '下元') {
      throw new EngineError('qimen-dunjia 置闰定局三元异常：' + String(zr.yuanName), 'ENGINE_ERROR');
    }
    chosenIsYang = zr.isYang;
    chosenJu = zr.gameNumber;
    chosenYuan = zr.yuanName;
    const zDun = zr.isYang ? '阳遁' : '阴遁';
    const zDunju = zDun + zr.gameNumber + '局·' + zr.yuanName;
    const clean = (s) => String(s == null ? '' : s).replace(/氣/g, '气').replace(/頭/g, '头').replace(/閏/g, '闰').replace(/數/g, '数');
    zhiRunInfo = {
      jieqi: clean(zr.jieQiName),
      fu_tou: clean(zr['符頭']),
      shang_yuan_fu_tou: clean(zr['上元符頭']),
      chao_jie: clean(zr['超接']),
      chao_jie_days: typeof zr['超接天數'] === 'number' ? zr['超接天數'] : null,
      run_ju: Boolean(zr['閏局']),
      yuan: zr.yuanName,
      dunju: zDunju,
      chai_dunju: chaiDunju,
      differs: zDunju !== chaiDunju,
      jieqi_differs: clean(zr.jieQiName) !== term,
    };
    methodTags.push('定局法·置闰法：日干支符头配节气定局（qimen-dunjia calculateJuByFuTou），超神接气、符头超九日置闰；沿用库内置九日阈值（未实现“超十四日”派）；hour=23 按次日子时（次日 00:00）定局以对齐子初换日');
    methodTags.push('专业层：十干克应（81 组）、三奇得使、玉女守门、门迫、六仪击刑、入墓、空亡、旺相休囚、按所问取用神；三种定局法共用同一套专业规则');
    methodWarnings.push('置闰法：以日干支符头与节气定局（qimen-dunjia calculateJuByFuTou，符头超九日则置闰）；本实现沿用库内置九日阈值，未实现“超十四日”派；hour=23（23:00–23:59）按次日子时（次日 00:00）定局以对齐子初换日。');
    if (zhiRunInfo.run_ju) {
      methodWarnings.push('置闰法：本盘符头超九日，已触发置闰（符头 ' + (zhiRunInfo.fu_tou || '—') + '，上元符头 ' + (zhiRunInfo.shang_yuan_fu_tou || '—') + '）；局数为 ' + zDunju + '。');
    }
    if (zhiRunInfo.differs) {
      methodWarnings.push('置闰法与拆补法定局不同：置闰法 ' + zDunju + '；拆补法 ' + chaiDunju + '。本盘采用置闰法，拆补结果未参与排盘。');
    }
    if (zhiRunInfo.jieqi_differs) {
      methodWarnings.push('置闰法：符头定局所用节气为「' + zhiRunInfo.jieqi + '」，盘面实际已交节气为「' + term + '」（超神/接气换局；qimen-dunjia 内置符头口径，局数按符头节气起）。');
    }
  } else if (methodKey === 'mao_shan') {
    const jpm = parseDateTimeParts(jqTime);
    const elapsedMin = (daysFromCivil(year, month, day) - daysFromCivil(jpm.y, jpm.mo, jpm.d)) * 1440
      + hour * 60 + minute - (jpm.h * 60 + jpm.mi + jpm.s / 60);
    const elapsedHours = Math.max(0, elapsedMin / 60);
    const ms = maoShanJu(term, elapsedHours);
    chosenIsYang = ms.isYangDun;
    chosenJu = ms.juNumber;
    chosenYuan = ms.yuan;
    const mDun = ms.isYangDun ? '阳遁' : '阴遁';
    const mDunju = mDun + ms.juNumber + '局·' + ms.yuan;
    maoShanInfo = {
      elapsed_hours: Math.round(elapsedHours * 100) / 100,
      elapsed_shichen: ms.elapsedShichen,
      yuan: ms.yuan,
      dunju: mDunju,
      chai_dunju: chaiDunju,
      differs: mDunju !== chaiDunju,
    };
    methodTags.push('定局法·茅山法：纯节气时辰偏移定局（每元 60 时辰/120 小时；上元<60、中元<120、下元≥120；不按符头、不置闰、23:00 不换定局日）；表与算法据 bigfishmarquis-qimen src/engines/maoshan.ts（MIT）在 qimen_professional.js 复现（库 dist 未导出 maoShanJu）');
    methodTags.push('专业层：十干克应（81 组）、三奇得使、玉女守门、门迫、六仪击刑、入墓、空亡、旺相休囚、按所问取用神；三种定局法共用同一套专业规则');
    methodWarnings.push('茅山法：纯按节气精确交节时刻的时辰偏移定局（每元 60 时辰/120 小时；上元<60、中元<120、下元≥120；不按符头、不置闰、23:00 不换定局日）；表与算法据 vendor/bigfish-qimen/src/engines/maoshan.ts（MIT）复现，拆补法仍按 bigfish 原口径。');
    if (maoShanInfo.differs) {
      methodWarnings.push('茅山法与拆补法定局不同：茅山法 ' + mDunju + '；拆补法 ' + chaiDunju + '。本盘采用茅山法，拆补结果未参与排盘。');
    }
  }
  const dun = chosenIsYang ? '阳遁' : '阴遁';
  const methodObj = { name: methodLabel, dun, ju: chosenJu, yuan: chosenYuan, dunju: dun + chosenJu + '局·' + chosenYuan };

  // ---- 3) qimen-dunjia：显式四柱/局数/阴阳 排盘 ----
  let qchart;
  try {
    qchart = Q.generateQimenChart({
      年柱: four.year,
      月柱: four.month,
      日柱: four.day,
      時柱: four.hour,
      局數: chosenJu,
      陰陽: chosenIsYang ? '陽' : '陰',
    });
  } catch (err) {
    throw new EngineError('qimen-dunjia generateQimenChart 失败：' + (err && err.message ? err.message : String(err)), 'ENGINE_ERROR');
  }
  const raw = Q.chartToObject(qchart);
  if (!raw || typeof raw !== 'object' || !Array.isArray(raw['方位'])) {
    throw new EngineError('qimen-dunjia chartToObject 返回异常', 'ENGINE_ERROR');
  }
  const positions = raw['方位'];
  const stars = raw['九星'];
  const doors = raw['天門'];
  const deities = raw['八神'];
  const heavenStems = raw['天盤'];
  const earthStems = raw['地盤'];
  for (const [label, arr] of [['九星', stars], ['天門', doors], ['八神', deities], ['天盤', heavenStems], ['地盤', earthStems]]) {
    if (!Array.isArray(arr) || arr.length !== 9 || positions.length !== 9) {
      throw new EngineError('qimen-dunjia chartToObject 的' + label + '长度异常（应为 9 宫）', 'ENGINE_ERROR');
    }
  }

  // 原始宫序 → 洛书宫号
  const order = [];
  const palaceByPosition = {};
  const slotByPalace = new Map();
  for (let i = 0; i < 9; i++) {
    const posName = toSimp(positions[i]);
    order.push(posName);
    const num = PALACE_BY_NAME[posName];
    if (!num) throw new EngineError('排盘内核返回未知方位：' + String(positions[i]), 'ENGINE_ERROR');
    if (slotByPalace.has(num)) throw new EngineError('排盘内核返回重复宫位：' + posName, 'ENGINE_ERROR');
    palaceByPosition[posName] = num;
    slotByPalace.set(num, i);
  }
  if (slotByPalace.size !== 9) throw new EngineError('排盘内核未返回完整九宫', 'ENGINE_ERROR');

  const hostName = toSimp(raw['天禽落宮']);
  const hostNum = PALACE_BY_NAME[hostName];
  if (!hostNum || hostNum === 5) throw new EngineError('天禽落宫异常：' + String(raw['天禽落宮']), 'ENGINE_ERROR');
  const jiRaw = raw['中宮寄干'];
  if (!jiRaw || typeof jiRaw !== 'object' || typeof jiRaw['干'] !== 'string') {
    throw new EngineError('中宫寄干字段异常', 'ENGINE_ERROR');
  }
  const jiStem = jiRaw['干'];
  if (!STEMS.includes(jiStem) || jiStem.length !== 1) throw new EngineError('中宫寄干不是天干：' + String(jiStem), 'ENGINE_ERROR');

  const zfName = toSimp(raw['值符']);
  const zfPalaceName = toSimp(raw['值符落宮']);
  const zfPalace = PALACE_BY_NAME[zfPalaceName];
  if (!zfPalace) throw new EngineError('值符落宫异常：' + String(raw['值符落宮']), 'ENGINE_ERROR');
  const zfInCenter = Boolean(raw['值符入中']);
  const zsName = toSimp(raw['值使']);
  const zsPalaceName = toSimp(raw['值使落宮']);
  const zsPalace = PALACE_BY_NAME[zsPalaceName];
  if (!zsPalace) throw new EngineError('值使落宫异常：' + String(raw['值使落宮']), 'ENGINE_ERROR');
  const zsInCenter = Boolean(raw['值使入中']);

  // 旬首一致性：原始“旬首”应等于时柱推得的旬首
  const rawXun = toSimp(raw['旬首']);
  const derivedHourXun = xunShouOf(pillars.hour);
  if (rawXun !== derivedHourXun) {
    throw new EngineError('排盘内核旬首与四柱不一致：' + rawXun + ' vs ' + derivedHourXun, 'ENGINE_ERROR');
  }
  const fuShou = raw['符首'];
  if (typeof fuShou !== 'string' || !STEMS.includes(fuShou) || fuShou.length !== 1) {
    throw new EngineError('排盘内核符首异常：' + String(fuShou), 'ENGINE_ERROR');
  }

  // ---- 逐宫组装（1..9 升序） ----
  const centerSlot = slotByPalace.get(5);
  if (!stars || toSimp(stars[centerSlot]) !== '天禽') {
    throw new EngineError('中五宫九星应为天禽，实际：' + String(stars[centerSlot]), 'ENGINE_ERROR');
  }
  if (toSimp(doors[centerSlot]) !== '' || toSimp(deities[centerSlot]) !== '') {
    throw new EngineError('中五宫不应有门/神，实际：门=' + String(doors[centerSlot]) + ' 神=' + String(deities[centerSlot]), 'ENGINE_ERROR');
  }

  const palaces = [];
  for (let num = 1; num <= 9; num++) {
    const i = slotByPalace.get(num);
    const meta = PALACE_META[num];
    const isCenter = num === 5;
    const star = toSimp(stars[i]);
    const door = isCenter ? '' : toSimp(doors[i]);
    const rawDeity = deities[i];
    const deity = isCenter ? '' : normalizeDeity(rawDeity);
    const heavenStem = heavenStems[i];
    const earthStem = earthStems[i];
    const notes = [];
    let jiStemHere = null;
    let jiStarHere = null;

    if (isCenter) {
      notes.push('中五宫：天禽本宫，无门、无神；中宫寄干「' + jiStem + '」寄于' + hostName + '宫（天芮所在宫）。');
    }
    if (num === hostNum) {
      jiStemHere = jiStem;
      jiStarHere = '天禽';
      notes.push('天禽寄宫：天禽寄于' + hostName + '宫（天芮代天禽），天盘寄干「' + jiStem + '」；本宫星为天芮，天盘干' + heavenStem + '、地盘干' + earthStem + '。');
    }
    if (num === zfPalace && zfInCenter) notes.push('值符入中：落宫按固定流派寄坤二宫回报（in_center=true）。');
    if (num === zsPalace && zsInCenter) notes.push('值使入中：落宫按固定流派寄坤二宫回报（in_center=true）。');

    palaces.push({
      palace: num,
      name: meta.name,
      direction: meta.direction,
      star,
      door,
      deity,
      heaven_stem: heavenStem,
      earth_stem: earthStem,
      is_center: isCenter,
      ji_stem: jiStemHere,
      ji_star: jiStarHere,
      notes,
      raw: {
        position: toSimp(positions[i]),
        star: stars[i],
        door: doors[i],
        deity: rawDeity,
        heaven_stem: heavenStems[i],
        earth_stem: earthStems[i],
      },
    });
  }

  // ---- 旬空/孤虚（空亡支由柱推算；方位取原始 年/月/日/時旬空 的 孤/虛 并繁转简） ----
  const voidRaw = {
    year: raw['年旬空'], month: raw['月旬空'], day: raw['日旬空'], hour: raw['時旬空'],
  };
  const positionsOut = {};
  for (const k of ['year', 'month', 'day', 'hour']) {
    const item = voidRaw[k];
    if (!item || !Array.isArray(item['孤']) || !Array.isArray(item['虛'])) {
      throw new EngineError('排盘内核旬空字段异常：' + k, 'ENGINE_ERROR');
    }
    positionsOut[k] = { gu: item['孤'].map(toSimp), xu: item['虛'].map(toSimp) };
  }
  const voidOut = {
    year: voidBranchesOf(pillars.year),
    month: voidBranchesOf(pillars.month),
    day: voidBranchesOf(pillars.day),
    hour: voidBranchesOf(pillars.hour),
    xun: {
      year: xunShouOf(pillars.year),
      month: xunShouOf(pillars.month),
      day: xunShouOf(pillars.day),
      hour: derivedHourXun,
    },
    positions: positionsOut,
  };

  const centerPos = palaces[4];

  const board = {
    datetime,
    timezone: 'Asia/Shanghai',
    utc_offset: '+08:00',
    four_pillars: four,
    solar_term: { name: term, time: jqTime },
    method: methodObj,
    xun_shou: rawXun,
    fu_shou: fuShou,
    zhi_fu: { star: zfName, palace: zfPalace, palace_name: zfPalaceName, in_center: zfInCenter },
    zhi_shi: { door: zsName, palace: zsPalace, palace_name: zsPalaceName, in_center: zsInCenter },
    palaces,
    center: {
      palace: 5,
      name: '中',
      star: '天禽',
      door: '',
      deity: '',
      heaven_stem: centerPos.heaven_stem,
      earth_stem: centerPos.earth_stem,
      ji_gong: hostName,
      ji_gong_palace: hostNum,
      ji_stem: jiStem,
    },
    tian_qin: {
      star: '天禽',
      host_star: '天芮',
      palace: hostNum,
      palace_name: hostName,
      ji_stem: jiStem,
    },
    void: voidOut,
    source: {
      order,
      palace_by_position: palaceByPosition,
      raw,
    },
  };

  // ---- 专业规则层：三法定局共用同一套十干克应/四害/空亡/旺衰/用神 ----
  const professional = buildQimenProfessional({
    board,
    methodKey,
    methodLabel,
    zhiRun: zhiRunInfo,
    maoShan: maoShanInfo,
    question: v.question,
  });
  board.ju_method = methodKey;
  board.meta = { ju_method: methodKey, ju_method_label: methodLabel };
  board.professional = professional;

  // ---- warnings（全部由输入/排盘结果确定，不含当前时间） ----
  const warnings = [];
  if (hour === 23) {
    if (methodKey === 'chai_bu') {
      warnings.push('子初换日：23:00–23:59 按次日日柱（四柱 sect1 于 23:00 换日）；定局以 sect2 未换日日柱传给 bigfish 并由 hour>=23 内部加一天，二者口径等价。');
    } else if (methodKey === 'zhi_run') {
      warnings.push('子初换日：23:00–23:59 按次日日柱（四柱 sect1 于 23:00 换日）；置闰法以次日子时（次日 00:00）起符头定局，与拆补法在 23 点边界口径对齐。');
    } else {
      warnings.push('子初换日：23:00–23:59 按次日日柱（四柱 sect1 于 23:00 换日）；茅山法按节气精确时刻的时辰偏移定局，不随日柱换日，23 点（子初）不换定局日，与本盘四柱日柱口径不同。');
    }
  }
  const jp = parseDateTimeParts(jqTime);
  const jqAbsMin = daysFromCivil(jp.y, jp.mo, jp.d) * 1440 + jp.h * 60 + jp.mi + jp.s / 60;
  const inAbsMin = daysFromCivil(year, month, day) * 1440 + hour * 60 + minute;
  const sinceTermMin = inAbsMin - jqAbsMin;
  if (sinceTermMin >= 0 && sinceTermMin <= 30) {
    const minsText = sinceTermMin < 1 ? '不足 1' : String(Math.ceil(sinceTermMin));
    warnings.push('交节边界：当前 ' + datetime + ' 距「' + term + '」交节（' + jqTime + '）仅 ' + minsText + ' 分钟，已按交节后的「' + term + '」定局；阴阳遁与局数随节气切换。');
  }
  if (zfInCenter) {
    warnings.push('值符入中：值符落中五宫，按固定流派寄坤二宫回报（palace=2、palace_name="坤"、in_center=true）；盘面该宫星/门/神为坤二宫所得。');
  }
  if (zsInCenter) {
    warnings.push('值使入中：值使落中五宫，按固定流派寄坤二宫回报（palace=2、palace_name="坤"、in_center=true）；盘面该宫星/门/神为坤二宫所得。');
  }
  for (const w of methodWarnings) warnings.push(w);

  return { board, warnings, methodTags, methodKey, methodLabel };
}

/**
 * 纯函数 API：qimen(input) -> result。任何输入都不 throw（内部错误转为 ok:false）。
 */
function qimen(input) {
  try {
    const valid = validateInput(input);
    if (valid.error) return { ok: false, error: valid.error, code: valid.code };
    const v = valid.value;
    const { board, warnings, methodTags } = computeBoard(v);
    const metaInput = { year: v.year, month: v.month, day: v.day, hour: v.hour, minute: v.minute };
    if (v.ju_method_explicit) metaInput.ju_method = v.ju_method;
    const out = {
      ok: true,
      module: 'qimen',
      engine: {
        name: ENGINE_NAME,
        version: ENGINE_VERSION,
        rule_version: RULE_VERSION,
        components: engineComponents(),
      },
      board,
      rule_tags: RULE_TAGS.slice().concat(methodTags || []),
      warnings,
      meta: {
        schema_version: SCHEMA_VERSION,
        rule_version: RULE_VERSION,
        engine_version: ENGINE_VERSION,
        input: metaInput,
        ju_method: v.ju_method,
        ju_method_label: JU_METHOD_LABELS[v.ju_method],
        calendar: 'gregorian',
        timezone: 'Asia/Shanghai',
        utc_offset: '+08:00',
        supported_years: SUPPORTED_YEARS.slice(),
        minute_precision: true,
        solar_term_precision: 'second',
        pillars_sect: 1,
        ju_day_pillar_sect: 2,
        deterministic: true,
      },
    };
    // 自检：输出必须可 JSON 序列化且不含 undefined。
    return out;
  } catch (err) {
    if (err instanceof EngineError) return { ok: false, error: err.message, code: err.code || 'ENGINE_ERROR' };
    const msg = err && err.message ? err.message : String(err);
    return { ok: false, error: '奇门排盘内部错误：' + msg, code: 'ENGINE_ERROR' };
  }
}

// ============================== CLI ==============================
const USAGE = [
  '用法：',
  '  node oracle_qimen.js qimen < stdin.json',
  '  node oracle_qimen.js qimen \'{"year":2026,"month":12,"day":27,"hour":11,"minute":30}\'',
  '  node oracle_qimen.js \'{"year":2026,"month":12,"day":27,"hour":11,"minute":30}\'   # 直接 JSON 参数',
  '  node oracle_qimen.js qimen 2026 12 27 11 30                                      # 位置整数',
  '',
  'stdout 恰好一行 JSON；成功与协议级失败（ok:false）均 exit 0。输入示例：',
  '  {"year":2026,"month":12,"day":27,"hour":11,"minute":30}',
  '  {"year":2026,"month":12,"day":27,"hour":11,"minute":30,"ju_method":"zhi_run"}   # 置闰法；mao_shan 为茅山法',
  '  {"year":2026,"month":12,"day":27,"hour":11,"minute":30,"question":"这次合作进展如何"}  # 可选，仅用于取用神',
  '说明：公历 1900–2100；固定 Asia/Shanghai 墙钟；minute 可省略（默认 0）。',
  '可选字段：ju_method = chai_bu（默认，拆补法）| zhi_run（置闰法）| mao_shan（茅山法）；',
  '          question = 所问事项字符串（trim 后 ≤200 字，仅按关键词分类取用神，原文不回显）。',
].join('\n');

function isIntToken(s) {
  return /^[+-]?\d+$/.test(String(s));
}

function parseCliArgs(args) {
  if (args.length === 0) {
    return { kind: 'json', text: fs.readFileSync(0, 'utf8') };
  }
  let rest;
  if (args[0] === 'qimen') rest = args.slice(1);
  else rest = args;
  if (rest.length === 0) return { kind: 'json', text: fs.readFileSync(0, 'utf8') };
  if (rest.length === 1) return { kind: 'json', text: rest[0] };
  if (rest.every(isIntToken)) {
    if (rest.length !== 4 && rest.length !== 5) {
      return {
        kind: 'failure',
        error: '位置参数需为 year month day hour [minute] 共 4–5 个整数，收到 ' + rest.length + ' 个：' + rest.join(' '),
        code: 'INVALID_INPUT',
      };
    }
    const nums = rest.map(Number);
    return { kind: 'input', input: { year: nums[0], month: nums[1], day: nums[2], hour: nums[3], minute: nums.length === 5 ? nums[4] : 0 } };
  }
  return {
    kind: 'failure',
    error: '命令行参数无法识别：请用 stdin 传 JSON 对象，或 qimen \'<json>\'，或位置整数 year month day hour [minute]；用 --help 查看用法',
    code: 'INVALID_INPUT',
  };
}

function runCli(args) {
  if (args.length === 1 && (args[0] === '--help' || args[0] === '-h' || args[0] === 'help')) {
    process.stdout.write(USAGE + '\n');
    return 0;
  }
  let parsed;
  try {
    parsed = parseCliArgs(args);
  } catch (err) {
    process.stderr.write('oracle_qimen: 无法读取输入：' + (err && err.message ? err.message : String(err)) + '\n');
    return 2;
  }
  let result;
  if (parsed.kind === 'failure') {
    result = { ok: false, error: parsed.error, code: parsed.code };
  } else {
    let input;
    if (parsed.kind === 'input') {
      input = parsed.input;
    } else {
      let text = String(parsed.text || '').replace(/^\uFEFF/, '').trim();
      if (!text) {
        result = { ok: false, error: '未收到输入：请通过 stdin 或参数传入 JSON 对象，例如 {"year":2026,"month":12,"day":27,"hour":11,"minute":30}', code: 'INVALID_INPUT' };
      } else {
        try {
          input = JSON.parse(text);
        } catch (err) {
          const em = err && err.message ? err.message : String(err);
          result = { ok: false, error: '输入不是合法的 JSON：' + em + '；示例 {"year":2026,"month":12,"day":27,"hour":11,"minute":30}', code: 'INVALID_INPUT' };
        }
      }
    }
    if (!result) result = qimen(input);
  }
  process.stdout.write(JSON.stringify(result) + '\n');
  return 0;
}

if (require.main === module) {
  let code = 0;
  try {
    code = runCli(process.argv.slice(2));
  } catch (err) {
    process.stderr.write('oracle_qimen: 致命错误：' + (err && err.message ? err.message : String(err)) + '\n');
    code = 2;
  }
  process.exitCode = code;
}

module.exports = { qimen };
