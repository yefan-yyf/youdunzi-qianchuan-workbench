/**
 * liuyao.mjs — 京房六爻纳甲排盘最小规则引擎（纯 ES Module，零依赖；Node >= 18 / 现代浏览器）
 *
 * 只做「确定性排盘事实」＋「明确口径的通用启发式标签」，不做历法换算、不摇随机数、不输出概率。
 *
 * 主要入口：
 *   buildChart({ coins | values, dayGanzhi, monthBranch })
 *     -> { meta, primary, changed }
 *   explainChart(chart) -> { signals, summary, useSpirits, ... }      // 启发式标签，非概率
 *   coinGroupToYao(['背','字','字']) -> { backs: 1, value: 7, name: '少阳', ... }
 *   getXunKong('辛酉') -> { kong: ['子','丑'], xunName: '甲寅旬', ... }
 *   hexagramByBits('111111') -> 乾为天；hexagramByName('乾为天') -> ...
 *
 * 约定（用户指定，不得反推改字）：
 *   字 = 阴；背 = 阳。
 *   一背两字 = 少阳(7，静)；两背一字 = 少阴(8，静)；三背 = 老阳(9，动)；三字 = 老阴(6，动)。
 *   bits 字符串按「初爻 → 上爻」排列（index 0 = 初爻）。
 *   六亲一律以「本卦宫」五行为我，变卦六亲仍按本卦宫五行（不是变卦自己的宫）。
 *   变卦的宫/卦型/世应 用变卦自身；变卦六亲 用本卦宫。二者不可混。
 *   六神从初爻排到上爻；用字「腾蛇」（部分库写「螣蛇」，同神）。
 *
 * 规则和数字的独立对拍见 REPORT.md / evidence/；本文件不直接拷贝第三方源码。
 * 本文件建议随项目保留 REPORT.md 的「来源与许可」引用。
 */

export const LIUYAO_VERSION = '1.0.0';

export const STEMS = Object.freeze(['甲', '乙', '丙', '丁', '戊', '己', '庚', '辛', '壬', '癸']);
export const BRANCHES = Object.freeze(['子', '丑', '寅', '卯', '辰', '巳', '午', '未', '申', '酉', '戌', '亥']);
export const WUXING = Object.freeze(['木', '火', '土', '金', '水']);
export const LIUQINS = Object.freeze(['父母', '兄弟', '官鬼', '妻财', '子孙']);

export const STEM_ELEMENT = Object.freeze({
  甲: '木', 乙: '木', 丙: '火', 丁: '火', 戊: '土', 己: '土', 庚: '金', 辛: '金', 壬: '水', 癸: '水',
});
export const BRANCH_ELEMENT = Object.freeze({
  子: '水', 丑: '土', 寅: '木', 卯: '木', 辰: '土', 巳: '火',
  午: '火', 未: '土', 申: '金', 酉: '金', 戌: '土', 亥: '水',
});

// 五行相生 / 相克：我生者、我克者
export const SHENG = Object.freeze({ 木: '火', 火: '土', 土: '金', 金: '水', 水: '木' });
export const KE = Object.freeze({ 木: '土', 土: '水', 水: '火', 火: '金', 金: '木' });

export const LIUHE_PAIRS = Object.freeze([
  ['子', '丑'], ['寅', '亥'], ['卯', '戌'], ['辰', '酉'], ['巳', '申'], ['午', '未'],
]);
export const LIUCHONG_PAIRS = Object.freeze([
  ['子', '午'], ['丑', '未'], ['寅', '申'], ['卯', '酉'], ['辰', '戌'], ['巳', '亥'],
]);
const LIUHE = {};
const LIUCHONG = {};
for (const [a, b] of LIUHE_PAIRS) { LIUHE[a] = b; LIUHE[b] = a; }
for (const [a, b] of LIUCHONG_PAIRS) { LIUCHONG[a] = b; LIUCHONG[b] = a; }
export { LIUHE, LIUCHONG };
export function isLiuhe(a, b) { return LIUHE[a] === b; }
export function isLiuchong(a, b) { return LIUCHONG[a] === b; }

// 三合局。半合按 yaomancy/divicast 的常用口径：两支且必须含中神（子/卯/午/酉）。
export const SANHE_GROUPS = Object.freeze([
  { element: '水', branches: ['申', '子', '辰'], center: '子' },
  { element: '木', branches: ['亥', '卯', '未'], center: '卯' },
  { element: '火', branches: ['寅', '午', '戌'], center: '午' },
  { element: '金', branches: ['巳', '酉', '丑'], center: '酉' },
]);

// 六神（按日干起）；腾蛇/螣蛇为同神异写，这里统一用「腾蛇」。
export const LIUSHEN = Object.freeze(['青龙', '朱雀', '勾陈', '腾蛇', '白虎', '玄武']);
export const LIUSHEN_START = Object.freeze({
  甲: '青龙', 乙: '青龙', 丙: '朱雀', 丁: '朱雀', 戊: '勾陈',
  己: '腾蛇', 庚: '白虎', 辛: '白虎', 壬: '玄武', 癸: '玄武',
});

// 三爻卦 bits 按「初→上」排；例如兑 = 阳阳阴 = '110'，巽 = 阴阳阳 = '011'。
export const TRIGRAM_BITS = Object.freeze({
  乾: '111', 兑: '110', 离: '101', 震: '100', 巽: '011', 坎: '010', 艮: '001', 坤: '000',
});
export const BITS_TO_TRIGRAM = Object.freeze(
  Object.fromEntries(Object.entries(TRIGRAM_BITS).map(([name, bits]) => [bits, name])),
);
export const TRIGRAM_ELEMENT = Object.freeze({ 乾: '金', 兑: '金', 离: '火', 震: '木', 巽: '木', 坎: '水', 艮: '土', 坤: '土' });

// 京房纳甲：每卦内卦三爻、外卦三爻，均从下往上。 [天干, 地支]
function gz(gan, zhi) { return { gan, zhi }; }
export const NAJIA = Object.freeze({
  乾: { inner: [gz('甲', '子'), gz('甲', '寅'), gz('甲', '辰')], outer: [gz('壬', '午'), gz('壬', '申'), gz('壬', '戌')] },
  坤: { inner: [gz('乙', '未'), gz('乙', '巳'), gz('乙', '卯')], outer: [gz('癸', '丑'), gz('癸', '亥'), gz('癸', '酉')] },
  震: { inner: [gz('庚', '子'), gz('庚', '寅'), gz('庚', '辰')], outer: [gz('庚', '午'), gz('庚', '申'), gz('庚', '戌')] },
  巽: { inner: [gz('辛', '丑'), gz('辛', '亥'), gz('辛', '酉')], outer: [gz('辛', '未'), gz('辛', '巳'), gz('辛', '卯')] },
  坎: { inner: [gz('戊', '寅'), gz('戊', '辰'), gz('戊', '午')], outer: [gz('戊', '申'), gz('戊', '戌'), gz('戊', '子')] },
  离: { inner: [gz('己', '卯'), gz('己', '丑'), gz('己', '亥')], outer: [gz('己', '酉'), gz('己', '未'), gz('己', '巳')] },
  艮: { inner: [gz('丙', '辰'), gz('丙', '午'), gz('丙', '申')], outer: [gz('丙', '戌'), gz('丙', '子'), gz('丙', '寅')] },
  兑: { inner: [gz('丁', '巳'), gz('丁', '卯'), gz('丁', '丑')], outer: [gz('丁', '亥'), gz('丁', '酉'), gz('丁', '未')] },
});

// 八宫：每宫 8 卦的顺序固定为 本宫、一世、二世、三世、四世、五世、游魂、归魂。
export const STAGES = Object.freeze(['本宫', '一世', '二世', '三世', '四世', '五世', '游魂', '归魂']);
// 相对本宫纯卦的翻爻位置（0-based：初=0 … 上=5）。
export const STAGE_FLIPS = Object.freeze([
  [], [0], [0, 1], [0, 1, 2], [0, 1, 2, 3], [0, 1, 2, 3, 4], [0, 1, 2, 4], [4],
]);
// 世爻位（1-based）；应爻恒与世相隔三位：世 1↔应4、2↔5、3↔6、4↔1、5↔2、6↔3。
export const STAGE_SHI = Object.freeze([6, 1, 2, 3, 4, 5, 4, 3]);

export const PALACE_ELEMENT = Object.freeze({ 乾: '金', 坎: '水', 艮: '土', 震: '木', 巽: '木', 离: '火', 坤: '土', 兑: '金' });
export const PALACE_ORDER = Object.freeze(['乾', '坎', '艮', '震', '巽', '离', '坤', '兑']);

// 八宫六十四卦全名（每宫：本宫→归魂）。与 bits 的对应在模块加载时由「纯卦 bits + 翻爻位置」生成，
// 并已与 three 方库对拍（见 REPORT.md）。
export const PALACE_NAMES = Object.freeze({
  乾: ['乾为天', '天风姤', '天山遁', '天地否', '风地观', '山地剥', '火地晋', '火天大有'],
  坎: ['坎为水', '水泽节', '水雷屯', '水火既济', '泽火革', '雷火丰', '地火明夷', '地水师'],
  艮: ['艮为山', '山火贲', '山天大畜', '山泽损', '火泽睽', '天泽履', '风泽中孚', '风山渐'],
  震: ['震为雷', '雷地豫', '雷水解', '雷风恒', '地风升', '水风井', '泽风大过', '泽雷随'],
  巽: ['巽为风', '风天小畜', '风火家人', '风雷益', '天雷无妄', '火雷噬嗑', '山雷颐', '山风蛊'],
  离: ['离为火', '火山旅', '火风鼎', '火水未济', '山水蒙', '风水涣', '天水讼', '天火同人'],
  坤: ['坤为地', '地雷复', '地泽临', '地天泰', '雷天大壮', '泽天夬', '水天需', '水地比'],
  兑: ['兑为泽', '泽水困', '泽地萃', '泽山咸', '水山蹇', '地山谦', '雷山小过', '雷泽归妹'],
});

export const YAO_VALUES = Object.freeze({
  6: { name: '老阴', yinYang: '阴', moving: true },
  7: { name: '少阳', yinYang: '阳', moving: false },
  8: { name: '少阴', yinYang: '阴', moving: false },
  9: { name: '老阳', yinYang: '阳', moving: true },
});

// 通用用神取象：把六亲映射到「所问事项」的结构角色，不绑定任何具体行业或场景。
export const GENERAL_USE_SPIRITS = Object.freeze({
  official: Object.freeze({ liuqin: '官鬼', meaning: '所问事项的核心对象/推进条件' }),
  parent: Object.freeze({ liuqin: '父母', meaning: '信息/文本/材料/通知' }),
  self: Object.freeze({ liuqin: '世爻', meaning: '自己' }),
  other: Object.freeze({ liuqin: '应爻', meaning: '对方或外部环境' }),
});

// 六亲：我 = 本宫五行。
export function liuqinOf(lineElement, palaceElement) {
  if (lineElement === palaceElement) return '兄弟';
  if (SHENG[lineElement] === palaceElement) return '父母'; // 生我者父母
  if (SHENG[palaceElement] === lineElement) return '子孙'; // 我生者子孙
  if (KE[lineElement] === palaceElement) return '官鬼';     // 克我者官鬼
  if (KE[palaceElement] === lineElement) return '妻财';     // 我克者妻财
  throw new Error(`无法判定六亲: line=${lineElement}, palace=${palaceElement}`);
}

/**
 * 五行关系，统一以 subject 为「我」：
 *   'same' | 'subjectGeneratesObject' | 'objectGeneratesSubject'
 *          | 'subjectControlsObject' | 'objectControlsSubject'
 */
export function elementRelation(subject, object) {
  if (subject === object) return 'same';
  if (SHENG[subject] === object) return 'subjectGeneratesObject';
  if (SHENG[object] === subject) return 'objectGeneratesSubject';
  if (KE[subject] === object) return 'subjectControlsObject';
  if (KE[object] === subject) return 'objectControlsSubject';
  throw new Error(`无法判定五行关系: ${subject} / ${object}`);
}

const MONTH_STATE = { same: '旺', objectGeneratesSubject: '相', subjectGeneratesObject: '休', subjectControlsObject: '囚', objectControlsSubject: '死' };
const MONTH_REL_CODE = {
  same: 'same', objectGeneratesSubject: 'monthGeneratesLine', subjectGeneratesObject: 'lineGeneratesMonth',
  subjectControlsObject: 'lineControlsMonth', objectControlsSubject: 'monthControlsLine',
};
const DAY_REL_CODE = {
  same: 'same', objectGeneratesSubject: 'dayGeneratesLine', subjectGeneratesObject: 'lineGeneratesDay',
  subjectControlsObject: 'lineControlsDay', objectControlsSubject: 'dayControlsLine',
};

function monthRelationLabel(rel, isValue) {
  switch (rel) {
    case 'same': return isValue ? '临月建（旺）' : '月建同五行（旺）';
    case 'objectGeneratesSubject': return '月建生爻（相）';
    case 'subjectGeneratesObject': return '爻生月建（休）';
    case 'subjectControlsObject': return '爻克月建（囚）';
    case 'objectControlsSubject': return '月建克爻（死）';
    default: throw new Error(`未知月建关系: ${rel}`);
  }
}
function dayRelationLabel(rel, isValue) {
  switch (rel) {
    case 'same': return isValue ? '临日辰（值）' : '日辰同五行（扶）';
    case 'objectGeneratesSubject': return '日辰生爻';
    case 'subjectGeneratesObject': return '爻生日辰（泄）';
    case 'subjectControlsObject': return '爻克日辰（耗）';
    case 'objectControlsSubject': return '日辰克爻';
    default: throw new Error(`未知日辰关系: ${rel}`);
  }
}

function hexTrigrams(bits) {
  return { lower: BITS_TO_TRIGRAM[bits.slice(0, 3)], upper: BITS_TO_TRIGRAM[bits.slice(3, 6)] };
}

/** 取某卦某爻（1..6）的纳甲干支。 */
export function najiaAt(bits, position) {
  if (!/^[01]{6}$/.test(bits)) throw new Error(`bits 必须为 6 位 0/1（初→上）: ${bits}`);
  if (!Number.isInteger(position) || position < 1 || position > 6) throw new Error(`position 必须为 1..6: ${position}`);
  const { lower, upper } = hexTrigrams(bits);
  const outer = position >= 4;
  const trigram = outer ? upper : lower;
  const idx = (position - 1) % 3;
  const pair = NAJIA[trigram][outer ? 'outer' : 'inner'][idx];
  return { gan: pair.gan, zhi: pair.zhi, ganzhi: pair.gan + pair.zhi, wuxing: BRANCH_ELEMENT[pair.zhi] };
}

function computeGuaRelations(bits, movingPositions = []) {
  const branches = [1, 2, 3, 4, 5, 6].map((p) => najiaAt(bits, p).zhi);
  const pairs = [[0, 3], [1, 4], [2, 5]];
  const liuChong = pairs.every(([a, b]) => isLiuchong(branches[a], branches[b]));
  const liuHe = pairs.every(([a, b]) => isLiuhe(branches[a], branches[b]));
  const sanHe = [];
  for (const g of SANHE_GROUPS) {
    const positions = [];
    branches.forEach((br, i) => { if (g.branches.includes(br)) positions.push(i + 1); });
    const present = new Set(positions.map((p) => branches[p - 1]));
    if (present.size === 3) {
      sanHe.push({
        type: 'full', element: g.element, center: g.center, branches: g.branches.slice(), positions,
        includesMoving: positions.some((p) => movingPositions.includes(p)),
      });
    } else if (present.size === 2 && present.has(g.center)) {
      sanHe.push({
        type: 'half', element: g.element, center: g.center, branches: g.branches.slice(), positions,
        includesMoving: positions.some((p) => movingPositions.includes(p)),
      });
    }
  }
  return { liuChong, liuHe, sanHe };
}

function buildHexagramTable() {
  const byBits = {};
  const byName = {};
  for (const palace of PALACE_ORDER) {
    const names = PALACE_NAMES[palace];
    const pureBits = TRIGRAM_BITS[palace].repeat(2);
    for (let s = 0; s < STAGES.length; s++) {
      const chars = [...pureBits];
      for (const idx of STAGE_FLIPS[s]) chars[idx] = chars[idx] === '1' ? '0' : '1';
      const bits = chars.join('');
      const shi = STAGE_SHI[s];
      const ying = shi <= 3 ? shi + 3 : shi - 3;
      const { lower, upper } = hexTrigrams(bits);
      const rec = {
        name: names[s], bits, lowerTrigram: lower, upperTrigram: upper,
        palace, palaceElement: PALACE_ELEMENT[palace], stage: STAGES[s], stageIndex: s,
        shi, ying,
      };
      byBits[bits] = rec;
      byName[rec.name] = rec;
    }
  }
  for (const rec of Object.values(byBits)) rec.relations = computeGuaRelations(rec.bits);
  return { byBits, byName };
}
const TABLE = buildHexagramTable();
/** bits（初→上）→ 卦记录 {name,bits,lowerTrigram,upperTrigram,palace,palaceElement,stage,shi,ying,relations} */
export const HEXAGRAM_BY_BITS = Object.freeze(TABLE.byBits);
/** 全名（如「乾为天」）→ 卦记录。 */
export const HEXAGRAM_BY_NAME = Object.freeze(TABLE.byName);
/** 全名 → 卦记录，别名。 */
export function hexagramByName(name) {
  const r = HEXAGRAM_BY_NAME[name];
  if (!r) throw new Error(`未知卦名: ${name}`);
  return r;
}
/** bits（初→上）→ 卦记录。 */
export function hexagramByBits(bits) {
  const r = HEXAGRAM_BY_BITS[bits];
  if (!r) throw new Error(`未知 bits: ${bits}`);
  return r;
}

const JIAZI_60 = Array.from({ length: 60 }, (_, i) => STEMS[i % 10] + BRANCHES[i % 12]);
export { JIAZI_60 };

/** 校验并解析日柱（必须为六十甲子之一）。 */
export function parseDayGanzhi(dayGanzhi) {
  const s = String(dayGanzhi ?? '').trim().replace(/日$/, '');
  if (!/^[\u4e00-\u9fff]{2}$/.test(s)) throw new Error(`dayGanzhi 必须是两字干支（如 '辛酉'）: ${dayGanzhi}`);
  const gan = s[0]; const zhi = s[1];
  const gi = STEMS.indexOf(gan); const bi = BRANCHES.indexOf(zhi);
  if (gi < 0 || bi < 0) throw new Error(`dayGanzhi 含未知干支: ${s}`);
  const idx = JIAZI_60.indexOf(s);
  if (idx < 0) throw new Error(`dayGanzhi 不是六十甲子中的合法日柱（阳干配阳支/阴干配阴支）: ${s}`);
  return { dayGanzhi: s, dayStem: gan, dayBranch: zhi, dayStemElement: STEM_ELEMENT[gan], dayBranchElement: BRANCH_ELEMENT[zhi], idx };
}

/** 旬空：按日柱求所在旬及空亡二支。例：辛酉 → 甲寅旬 → 空子丑。 */
export function getXunKong(dayGanzhi) {
  const p = parseDayGanzhi(dayGanzhi);
  const startIdx = Math.floor(p.idx / 10) * 10;
  const xunStart = JIAZI_60[startIdx];
  const startBranchIdx = BRANCHES.indexOf(xunStart[1]);
  const kong = [BRANCHES[(startBranchIdx + 10) % 12], BRANCHES[(startBranchIdx + 11) % 12]];
  return { kong, xunName: `${xunStart}旬`, xunStart, xunIndex: startIdx / 10 };
}

/** 六神（从初爻到上爻）：按日干起。返回 6 个神名。 */
export function getLiushen(dayStem) {
  if (!(dayStem in LIUSHEN_START)) throw new Error(`未知日干: ${dayStem}`);
  const start = LIUSHEN.indexOf(LIUSHEN_START[dayStem]);
  return Array.from({ length: 6 }, (_, i) => LIUSHEN[(start + i) % 6]);
}

function normCoin(c) {
  if (c === '背' || c === '阳') return '背';
  if (c === '字' || c === '阴') return '字';
  throw new Error(`硬币面只能是 '背'(阳) 或 '字'(阴)；收到: ${JSON.stringify(c)}。如上游用 正/反，请先显式映射。`);
}

/**
 * 一组三枚硬币 → 一爻。coins 为长度 3 的数组（顺序无关），元素只接受 '背'/'字'（或 '阳'/'阴' 别名）。
 * 返回 { coins, backs, value, name, yinYang, moving }；back 个数 0/1/2/3 → 6/7/8/9。
 */
export function coinGroupToYao(coins) {
  let arr;
  if (typeof coins === 'string') arr = [...coins];
  else if (Array.isArray(coins)) arr = coins.slice();
  else throw new Error(`一组硬币必须是 3 个元素的数组或 3 字字符串: ${JSON.stringify(coins)}`);
  if (arr.length !== 3) throw new Error(`一组必须恰好 3 枚硬币，收到 ${arr.length}: ${JSON.stringify(coins)}`);
  const norm = arr.map(normCoin);
  const backs = norm.filter((c) => c === '背').length;
  const map = {
    0: { value: 6, name: '老阴', yinYang: '阴', moving: true },
    1: { value: 7, name: '少阳', yinYang: '阳', moving: false },
    2: { value: 8, name: '少阴', yinYang: '阴', moving: false },
    3: { value: 9, name: '老阳', yinYang: '阳', moving: true },
  }[backs];
  return { coins: norm, backs, ...map };
}

/** 六个硬币组（初→上）→ { values, yaos }。 */
export function valuesFromCoins(coinGroups) {
  if (!Array.isArray(coinGroups) || coinGroups.length !== 6) throw new Error('coins 必须是 6 组（初爻→上爻），每组 3 枚');
  const yaos = coinGroups.map(coinGroupToYao);
  return { values: yaos.map((y) => y.value), yaos };
}

function validateValue(v, i) {
  if (![6, 7, 8, 9].includes(v)) throw new Error(`values[${i}] 必须是 6/7/8/9，收到 ${JSON.stringify(v)}`);
  return v;
}

/** 动爻变爻的回头关系（变爻相对本爻）。 */
const ADVANCING = Object.freeze({ 亥: '子', 寅: '卯', 巳: '午', 申: '酉', 丑: '辰', 辰: '未', 未: '戌' });
export function huitouRelation(benWuxing, benZhi, bianWuxing, bianZhi) {
  if (benWuxing === bianWuxing) {
    if (ADVANCING[benZhi] === bianZhi) return { code: 'huaJin', label: '化进神' };
    if (ADVANCING[bianZhi] === benZhi) return { code: 'huaTui', label: '化退神' };
    if (benZhi === bianZhi) return { code: 'biHe', label: '化比和（同支）' };
    return { code: 'biHe', label: '化比和' };
  }
  if (SHENG[bianWuxing] === benWuxing) return { code: 'huitouSheng', label: '回头生' };
  if (SHENG[benWuxing] === bianWuxing) return { code: 'huaXie', label: '化泄' };
  if (KE[bianWuxing] === benWuxing) return { code: 'huitouKe', label: '回头克' };
  if (KE[benWuxing] === bianWuxing) return { code: 'huaHao', label: '化耗' };
  throw new Error(`无法判定动变关系: ${benWuxing}/${benZhi} -> ${bianWuxing}/${bianZhi}`);
}

export function feifuRelation(feiWuxing, fuWuxing) {
  if (feiWuxing === fuWuxing) return { code: 'same', label: '比和' };
  if (SHENG[feiWuxing] === fuWuxing) return { code: 'feiShengFu', label: '飞来生伏' };
  if (SHENG[fuWuxing] === feiWuxing) return { code: 'fuShengFei', label: '伏去生飞' };
  if (KE[feiWuxing] === fuWuxing) return { code: 'feiKeFu', label: '飞来克伏' };
  if (KE[fuWuxing] === feiWuxing) return { code: 'fuKeFei', label: '伏克飞' };
  throw new Error('无法判定飞伏关系');
}

function buildHexChart(bits, env, options = {}) {
  const info = HEXAGRAM_BY_BITS[bits];
  if (!info) throw new Error(`未知 bits: ${bits}`);
  const liuqinBasisPalace = options.liuqinBasisPalace ?? info.palace;
  const liuqinBasisPalaceElement = options.liuqinBasisPalaceElement ?? PALACE_ELEMENT[liuqinBasisPalace];
  const movingPositions = options.movingPositions ?? [];
  const fromMoving = options.fromMoving ?? null;
  const values = options.values ?? null;
  const yaos = options.yaos ?? null;
  const liushen = getLiushen(env.dayStem);

  const lines = [];
  for (let i = 0; i < 6; i++) {
    const position = i + 1;
    const yinYang = bits[i] === '1' ? '阳' : '阴';
    const nj = najiaAt(bits, position);
    const wuxing = nj.wuxing;
    const relMonth = elementRelation(wuxing, env.monthElement);
    const relDay = elementRelation(wuxing, env.dayElement);
    const monthIsValue = nj.zhi === env.monthBranch;
    const dayIsValue = nj.zhi === env.dayBranch;
    const monthBreak = isLiuchong(nj.zhi, env.monthBranch);
    const monthCombine = isLiuhe(nj.zhi, env.monthBranch);
    const dayClash = isLiuchong(nj.zhi, env.dayBranch);
    const dayCombine = isLiuhe(nj.zhi, env.dayBranch);
    const line = {
      position, yinYang,
      ...nj,
      liuqin: liuqinOf(wuxing, liuqinBasisPalaceElement),
      liushen: liushen[i],
      shiYing: position === info.shi ? '世' : position === info.ying ? '应' : null,
      void: env.xunKong.includes(nj.zhi),
      monthState: MONTH_STATE[relMonth],
      monthRelation: MONTH_REL_CODE[relMonth],
      monthRelationLabel: monthRelationLabel(relMonth, monthIsValue),
      dayRelation: DAY_REL_CODE[relDay],
      dayRelationLabel: dayRelationLabel(relDay, dayIsValue),
      flags: {
        void: env.xunKong.includes(nj.zhi),
        monthValue: monthIsValue,
        monthBreak,
        monthCombine,
        dayValue: dayIsValue,
        dayClash,
        dayCombine,
        monthSameElement: wuxing === env.monthElement,
        daySameElement: wuxing === env.dayElement,
      },
    };
    if (values) {
      const v = values[i];
      line.value = v;
      line.valueName = YAO_VALUES[v].name;
      line.moving = v === 6 || v === 9;
      if (yaos) line.coins = yaos[i].coins;
    }
    if (fromMoving) line.fromMoving = fromMoving.has(position);
    lines.push(line);
  }

  const relations = {
    liuChong: info.relations.liuChong,
    liuHe: info.relations.liuHe,
    sanHe: info.relations.sanHe.map((s) => ({
      ...s,
      includesMoving: s.positions.some((p) => movingPositions.includes(p)),
    })),
  };

  return {
    name: info.name,
    bits,
    lowerTrigram: info.lowerTrigram,
    upperTrigram: info.upperTrigram,
    palace: info.palace,
    palaceElement: info.palaceElement,
    stage: info.stage,
    shi: info.shi,
    ying: info.ying,
    liuqinBasisPalace,
    liuqinBasisPalaceElement,
    movingPositions: movingPositions.slice(),
    relations,
    lines,
  };
}

function findHidden(primary, env) {
  const present = new Set(primary.lines.map((l) => l.liuqin));
  const missing = LIUQINS.filter((q) => !present.has(q));
  if (!missing.length) return [];
  const palace = primary.palace;
  const pureBits = TRIGRAM_BITS[palace].repeat(2);
  const pureInfo = HEXAGRAM_BY_BITS[pureBits];
  const hidden = [];
  for (let i = 0; i < 6; i++) {
    const position = i + 1;
    const nj = najiaAt(pureBits, position);
    const wx = nj.wuxing;
    const q = liuqinOf(wx, primary.palaceElement);
    if (!missing.includes(q)) continue;
    const under = primary.lines[i];
    const rel = feifuRelation(under.wuxing, wx);
    hidden.push({
      liuqin: q,
      position,
      gan: nj.gan, zhi: nj.zhi, ganzhi: nj.ganzhi, wuxing: wx,
      pureHexagram: pureInfo.name,
      under: {
        position: under.position, liuqin: under.liuqin,
        gan: under.gan, zhi: under.zhi, ganzhi: under.ganzhi, wuxing: under.wuxing,
      },
      relation: rel.code,
      relationLabel: rel.label,
    });
  }
  hidden.sort((a, b) => a.position - b.position);
  return hidden;
}

function normalizeDayGanzhiInput(input) {
  return input.dayGanzhi ?? input.dayPillar ?? input.day ?? null;
}
function normalizeMonthBranchInput(input) {
  let s = input.monthBranch ?? input.month ?? null;
  if (s == null && input.monthGanzhi != null) s = String(input.monthGanzhi).trim().slice(-1);
  if (s == null) return null;
  s = String(s).trim().replace(/月$/, '');
  return s;
}

/**
 * 排盘（唯一核心入口）。
 *
 * @param {object} input
 *   - coins?: Array<Array<'背'|'字'>>  六组，初→上；每组 3 枚。与 values 至少给一个。
 *   - values?: number[]               六个数 6/7/8/9，初→上。若同时给 coins，必须一致。
 *   - dayGanzhi: string               日柱，如 '辛酉'（也接受 dayPillar / day）。
 *   - monthBranch: string             月支，如 '申'（也接受 month / 两字 monthGanzhi）。
 * @returns {{meta: object, primary: object, changed: object|null}}
 *
 * 说明：本函数不换算公历日期、不判断节气/换日/真太阳时；dayGanzhi 与 monthBranch 必须由调用方
 * （已核对历法模块）传入。输出为可 JSON.stringify 的普通对象。
 */
export function buildChart(input) {
  if (!input || typeof input !== 'object') throw new Error('buildChart(input) 需要一个对象');
  let values;
  let yaos = null;
  if (input.coins != null) {
    const fromCoins = valuesFromCoins(input.coins);
    values = fromCoins.values;
    yaos = fromCoins.yaos;
    if (input.values != null) {
      if (!Array.isArray(input.values) || input.values.length !== 6) throw new Error('values 必须是 6 个 6/7/8/9');
      input.values.forEach(validateValue);
      for (let i = 0; i < 6; i++) {
        if (input.values[i] !== values[i]) {
          throw new Error(`coins 与 values 不一致（第 ${i + 1} 爻：coins→${values[i]}，values→${input.values[i]}）`);
        }
      }
    }
  } else if (input.values != null) {
    if (!Array.isArray(input.values) || input.values.length !== 6) throw new Error('values 必须是 6 个 6/7/8/9');
    values = input.values.map(validateValue);
  } else {
    throw new Error('必须提供 coins（6组×3枚）或 values（6个 6/7/8/9）');
  }

  const dayRaw = normalizeDayGanzhiInput(input);
  if (dayRaw == null) throw new Error('缺少 dayGanzhi（日柱，如 辛酉）');
  const day = parseDayGanzhi(dayRaw);
  const monthBranch = normalizeMonthBranchInput(input);
  if (!monthBranch || !BRANCHES.includes(monthBranch)) throw new Error(`monthBranch 必须是十二地支之一（如 申）: ${monthBranch}`);
  const monthElement = BRANCH_ELEMENT[monthBranch];
  const xun = getXunKong(day.dayGanzhi);

  const env = {
    dayStem: day.dayStem, dayBranch: day.dayBranch,
    dayElement: day.dayBranchElement, dayStemElement: day.dayStemElement, // dayElement = 日支（日辰）五行
    monthBranch, monthElement, xunKong: xun.kong,
  };

  const bits = values.map((v) => (v === 7 || v === 9 ? '1' : '0')).join('');
  const movingPositions = values.map((v, i) => (v === 6 || v === 9 ? i + 1 : 0)).filter(Boolean);

  const primary = buildHexChart(bits, env, {
    movingPositions, values, yaos,
    liuqinBasisPalace: HEXAGRAM_BY_BITS[bits].palace,
    liuqinBasisPalaceElement: HEXAGRAM_BY_BITS[bits].palaceElement,
  });

  let changed = null;
  if (movingPositions.length) {
    const cbits = [...bits].map((ch, i) => (movingPositions.includes(i + 1) ? (ch === '1' ? '0' : '1') : ch)).join('');
    const primaryInfo = HEXAGRAM_BY_BITS[bits];
    changed = buildHexChart(cbits, env, {
      movingPositions: [],
      fromMoving: new Set(movingPositions),
      liuqinBasisPalace: primaryInfo.palace,
      liuqinBasisPalaceElement: primaryInfo.palaceElement,
    });
    changed.note = '变卦六亲按本卦宫五行；变卦自己的宫/卦型/世应保留在 palace/stage/shi/ying；改卦六神为同法机械排出，主流断卦通常仅用本卦六神。';
    for (const pos of movingPositions) {
      const pLine = primary.lines[pos - 1];
      const cLine = changed.lines[pos - 1];
      const rel = huitouRelation(pLine.wuxing, pLine.zhi, cLine.wuxing, cLine.zhi);
      pLine.change = {
        position: pos,
        yinYang: cLine.yinYang,
        gan: cLine.gan, zhi: cLine.zhi, ganzhi: cLine.ganzhi, wuxing: cLine.wuxing,
        liuqin: cLine.liuqin,
        void: cLine.void,
        relation: rel.code,
        relationLabel: rel.label,
      };
    }
  }

  primary.hidden = findHidden(primary, env);

  return {
    meta: {
      dayGanzhi: day.dayGanzhi,
      dayStem: day.dayStem,
      dayBranch: day.dayBranch,
      dayElement: day.dayBranchElement, dayStemElement: day.dayStemElement, // dayElement = 日支（日辰）五行
      monthBranch,
      monthElement,
      xunKong: xun.kong,
      xunName: xun.xunName,
      xunStart: xun.xunStart,
      movingPositions,
      coinConvention: '字=阴、背=阳；一背两字=少阳(7)、两背一字=少阴(8)、三背=老阳(9)、三字=老阴(6)',
    },
    primary,
    changed,
  };
}

// ─────────────────────────────────────────────────────────────────────────────
// 通用启发式标签（README/REPORT 里逐条列口径；这里保持简单、确定、可审计）
// ─────────────────────────────────────────────────────────────────────────────

const POSITION_LABEL = Object.freeze({ 1: '初爻', 2: '二爻', 3: '三爻', 4: '四爻', 5: '五爻', 6: '上爻' });
const TONE_WEIGHT = Object.freeze({ favorable: 3, caution: 2, neutral: 1, info: 0 });
const CHANGE_TONE = Object.freeze({
  huitouSheng: 'favorable', huitouKe: 'caution',
  huaJin: 'favorable', huaTui: 'caution',
  huaXie: 'neutral', huaHao: 'neutral', biHe: 'neutral',
});
const CHANGE_HINT = Object.freeze({
  huitouSheng: '变爻生本爻：后续有助益/回补',
  huitouKe: '变爻克本爻：后续受制或易有反复',
  huaJin: '同五行化进：力量/意向趋强',
  huaTui: '同五行化退：力量/意向趋弱',
  huaXie: '本爻生变爻：泄气/付出',
  huaHao: '本爻克变爻：耗力/被消耗',
  biHe: '同五行比和：变化不大/合力',
});

function lineTag(l) { return `${POSITION_LABEL[l.position]} ${l.gan}${l.zhi}${l.wuxing}·${l.liuqin}`; }
function hiddenTag(h) { return `伏神 ${POSITION_LABEL[h.position]} ${h.gan}${h.zhi}${h.wuxing}·${h.liuqin}（${h.relationLabel}）`; }

/**
 * 通用启发式标签（固定用神：官鬼=核心事项，父母=信息/文本/材料/通知，世=自己，应=对方或外部环境）。
 * 所有条目均为「传统六爻规则的机械提示」，不是概率、不是结果预测，也不构成任何单一吉凶结论。
 * 未命中标签 ≠ 负面；空亡/伏藏/受克/失令只提示条件或信息状态，不能读成「没戏」。
 *
 * tone: favorable（有支撑/契合）/ caution（有阻力或未落定、需核实）/ neutral（需付出或两面性）/ info（事实提示）。
 * 不输出总分，toneCounts 仅便于界面分组，不能当概率。
 */
export function explainChart(chart) {
  if (!chart || !chart.primary || !chart.meta) throw new Error('explainChart(chart) 需要 buildChart 的返回值');
  const p = chart.primary;
  const m = chart.meta;
  const shi = p.lines[p.shi - 1];
  const ying = p.lines[p.ying - 1];
  const officialLines = p.lines.filter((l) => l.liuqin === '官鬼');
  const parentLines = p.lines.filter((l) => l.liuqin === '父母');
  const hiddenOfficial = p.hidden.filter((h) => h.liuqin === '官鬼');
  const hiddenParent = p.hidden.filter((h) => h.liuqin === '父母');
  const signals = [];
  const used = new Set();
  const add = (id, domain, tone, label, detail, positions = []) => {
    if (used.has(id)) return;
    used.add(id);
    signals.push({ id, domain, tone, label, detail, positions: positions.slice() });
  };
  const addChangeSignal = (domain, prefix, line, subject) => {
    const c = line.change;
    if (!c) return;
    const tone = CHANGE_TONE[c.relation] ?? 'info';
    add(
      `${prefix}-change-${line.position}`, domain, tone, `${subject}化${c.relationLabel}`,
      `${lineTag(line)} 动化 ${c.gan}${c.zhi}${c.wuxing}（${c.liuqin}）· ${c.relationLabel}：${CHANGE_HINT[c.relation] ?? '结合用神判断'}。`,
      [line.position],
    );
    if (c.void) {
      add(
        `${prefix}-huakong-${line.position}`, domain, 'caution', `${subject}化空`,
        `${lineTag(line)} 的变爻 ${c.gan}${c.zhi} 落旬空：变化指向的事项目前未落定/易延后；不等于没机会。`,
        [line.position],
      );
    }
  };

  // ── 世应 ──────────────────────────────────────────────────────────────────
  {
    const rel = elementRelation(shi.wuxing, ying.wuxing); // 以世为我
    const pair = `世 ${lineTag(shi)}；应 ${lineTag(ying)}。`;
    if (rel === 'objectGeneratesSubject') add('shiying-ying-sheng-shi', '世应', 'favorable', '应生世', `${pair}应爻五行生世爻：对方或外部环境对你有支持或兴趣线索。`, [p.shi, p.ying]);
    else if (rel === 'subjectGeneratesObject') add('shiying-shi-sheng-ying', '世应', 'neutral', '世生应', `${pair}世爻生应爻：自己主动投入较多，回报仍要结合官鬼、父母与动变。`, [p.shi, p.ying]);
    else if (rel === 'objectControlsSubject') add('shiying-ying-ke-shi', '世应', 'caution', '应克世', `${pair}应爻克世爻：外部要求/压力偏高，注意目标匹配与沟通节奏。`, [p.shi, p.ying]);
    else if (rel === 'subjectControlsObject') add('shiying-shi-ke-ying', '世应', 'neutral', '世克应', `${pair}世爻克应爻：自己有争取/主导空间，但需实力与条件支撑。`, [p.shi, p.ying]);
    else add('shiying-bihe', '世应', 'favorable', '世应比和', `${pair}世应同五行：沟通/气质较接近，容易同频。`, [p.shi, p.ying]);
    if (isLiuhe(shi.zhi, ying.zhi)) add('shiying-liuhe', '世应', 'favorable', '世应六合', `${pair}世应地支六合：契合/共识信号；合也可能带来牵连，需结合用神。`, [p.shi, p.ying]);
    if (isLiuchong(shi.zhi, ying.zhi)) add('shiying-liuchong', '世应', 'caution', '世应六冲', `${pair}世应地支相冲：节奏/立场易错位，沟通过程或反馈易有反复。`, [p.shi, p.ying]);
  }

  // ── 世爻（自己） ──────────────────────────────────────────────────────────
  {
    if (shi.moving) add('shi-moving', '世爻', 'info', '世爻发动', `${lineTag(shi)} 发动：自己会主动争取/调整；动而化变，需结合化爻与用神。`, [p.shi]);
    if (shi.void) add('shi-void', '世爻', 'caution', '世爻旬空', `${lineTag(shi)} 旬空：自身准备/意愿/信息可能未就绪或摇摆，建议先补齐材料与预期；空不等于没机会。`, [p.shi]);
    if (shi.flags.monthBreak) add('shi-yuepo', '世爻', 'caution', '世爻月破', `${lineTag(shi)} 月破：当前状态受月建冲，节奏易被打断；先稳住，不据此断无望。`, [p.shi]);
    if (shi.monthState === '旺' || shi.monthState === '相') {
      add('shi-deling', '世爻', 'favorable', '世得月令', `${lineTag(shi)} 月令状态「${shi.monthState}」${shi.flags.monthValue ? '（临月建）' : ''}：自身状态/准备较有底气。`, [p.shi]);
    } else if (shi.monthState === '死' || shi.monthState === '囚') {
      add('shi-shiling', '世爻', 'caution', '世失月令', `${lineTag(shi)} 月令状态「${shi.monthState}」：当前精力/准备或受环境牵制，先补短板；不据此断无望。`, [p.shi]);
    }
    if (shi.flags.dayClash) {
      add('shi-richong', '世爻', 'caution', '世爻日冲', `${lineTag(shi)} 被日辰冲：当下压力较大或节奏被打断；静爻是否作暗动需按旺衰/流派，本引擎不自动定性。`, [p.shi]);
    } else if (shi.dayRelation === 'dayGeneratesLine' || (shi.dayRelation === 'same' && !shi.flags.dayClash)) {
      add('shi-deri', '世爻', 'favorable', '日辰生扶世', `${lineTag(shi)}：${shi.dayRelationLabel}${shi.flags.dayValue ? '（临日辰）' : ''}，当下状态/外部支持较有利。`, [p.shi]);
    }
    if (shi.dayRelation === 'dayControlsLine') add('shi-rike', '世爻', 'caution', '日辰克世', `${lineTag(shi)} 受日辰克：当下压力或外部约束偏大，先准备抗压与节奏。`, [p.shi]);
    addChangeSignal('世爻', 'shi', shi, '世爻');
  }

  // ── 官鬼（核心事项） ─────────────────────────────────────────────────────
  {
    if (!officialLines.length) {
      if (hiddenOfficial.length) {
        add('official-hidden', '官鬼', 'caution', '官鬼不上卦（伏神）',
          `本卦无官鬼，伏神见：${hiddenOfficial.map(hiddenTag).join('、')}。核心事项信息或承诺尚未明朗，需主动确认/补充信息；伏藏不等于没机会。`,
          hiddenOfficial.map((h) => h.position));
      } else {
        add('official-absent', '官鬼', 'info', '官鬼未现', '本卦与伏神均未见官鬼：核心事项线索暂未进入卦象，可先回到信息核实与主动沟通；不下负面判断。', []);
      }
    }
    for (const line of officialLines) {
      const pos = line.position;
      const tag = lineTag(line);
      if (pos === p.shi) add(`official-at-shi-${pos}`, '官鬼', 'info', '官鬼持世', `${tag} 持世：核心事项与自己联系紧密，压力也由自己承接；仍需看旺衰与日月支持。`, [pos]);
      if (pos === p.ying) add(`official-at-ying-${pos}`, '官鬼', 'info', '官鬼临应', `${tag} 临应：核心事项的主导在对方，需要争取对方或环境认可。`, [pos]);
      if (line.moving) add(`official-moving-${pos}`, '官鬼', 'info', '官鬼发动', `${tag} 发动：核心事项环节在推进或有变数，需跟进节点与反馈。`, [pos]);
      if (line.void) add(`official-void-${pos}`, '官鬼', 'caution', '官鬼旬空', `${tag} 旬空：核心事项信息或承诺可能尚未落定，需核实进度；空不等于没戏。`, [pos]);
      if (line.flags.monthBreak) add(`official-yuepo-${pos}`, '官鬼', 'caution', '官鬼月破', `${tag} 月破：目标/机会当前可能有调整、反复或口径变化。`, [pos]);
      if (line.monthState === '旺' || line.monthState === '相') {
        add(`official-deling-${pos}`, '官鬼', 'favorable', '官鬼得月令', `${tag} 月令状态「${line.monthState}」：核心事项议题有支撑或信息较充分。`, [pos]);
      } else if (line.monthState === '死' || line.monthState === '囚') {
        add(`official-shiling-${pos}`, '官鬼', 'caution', '官鬼失月令', `${tag} 月令状态「${line.monthState}」：当前核心事项条件或节奏不占优，需补强条件；不等于没戏。`, [pos]);
      }
      if (line.flags.dayClash) add(`official-richong-${pos}`, '官鬼', 'caution', '官鬼日冲', `${tag} 被日辰冲：核心事项信息或节奏有变动、易被催动；冲不等于坏，需结合旺衰。`, [pos]);
      else if (line.dayRelation === 'dayGeneratesLine' || (line.dayRelation === 'same' && !line.flags.dayClash)) {
        add(`official-deri-${pos}`, '官鬼', 'favorable', '日辰生扶官鬼', `${tag}：${line.dayRelationLabel}，核心事项条件或外部支持较有利。`, [pos]);
      }
      if (line.dayRelation === 'dayControlsLine') add(`official-rike-${pos}`, '官鬼', 'caution', '官鬼受日克', `${tag} 受日辰克：核心事项条件或推进受制，留意门槛与流程阻力。`, [pos]);
      addChangeSignal('官鬼', 'official', line, '官鬼');

      const rel = elementRelation(line.wuxing, shi.wuxing); // 以官鬼为主语、世为宾语
      if (rel === 'subjectGeneratesObject') add(`official-sheng-shi-${pos}`, '官鬼', 'favorable', '官鬼生世', `${tag} 生世爻：核心事项机会对你有助益或向你看齐。`, [pos, p.shi]);
      else if (rel === 'objectGeneratesSubject') add(`shi-sheng-official-${pos}`, '官鬼', 'neutral', '世生官鬼', `${tag} 受世爻生：自己为争取目标投入较多，回报仍需看对方与流程。`, [pos, p.shi]);
      else if (rel === 'subjectControlsObject') add(`official-ke-shi-${pos}`, '官鬼', 'caution', '官鬼克世', `${tag} 克世爻：目标压力/门槛偏高，注意匹配与承压。`, [pos, p.shi]);
      else if (rel === 'objectControlsSubject') add(`shi-ke-official-${pos}`, '官鬼', 'neutral', '世克官鬼', `${tag} 受世爻克：可主动争取/驾驭目标，但较费心力。`, [pos, p.shi]);
      else add(`official-shi-bihe-${pos}`, '官鬼', 'favorable', '官鬼与世比和', `${tag} 与世爻同五行：目标/自己气场较接近。`, [pos, p.shi]);
      if (isLiuhe(line.zhi, shi.zhi)) add(`official-he-shi-${pos}`, '官鬼', 'favorable', '官鬼合世', `${tag} 与世爻地支六合：核心事项与自己有契合/牵合信号；合也可能牵绊，需看整体。`, [pos, p.shi]);
      if (isLiuchong(line.zhi, shi.zhi)) add(`official-chong-shi-${pos}`, '官鬼', 'caution', '官鬼冲世', `${tag} 与世爻地支相冲：核心事项带来压力、变动或节奏冲突。`, [pos, p.shi]);
    }
  }

  // ── 父母（信息/文本/材料/通知） ────────────────────────────────────────────────
  {
    if (!parentLines.length) {
      if (hiddenParent.length) {
        add('parent-hidden', '父母', 'caution', '父母不上卦（伏神）',
          `本卦无父母，伏神见：${hiddenParent.map(hiddenTag).join('、')}。信息/文本/材料/通知线索未明或未落定，建议主动补材料、确认流程；伏藏不等于没机会。`,
          hiddenParent.map((h) => h.position));
      } else {
        add('parent-absent', '父母', 'info', '父母未现', '本卦与伏神均未见父母：信息/材料/通知线索暂未进入卦象，可先主动确认材料与流程；不下负面判断。', []);
      }
    }
    for (const line of parentLines) {
      const pos = line.position;
      const tag = lineTag(line);
      if (pos === p.shi) add(`parent-at-shi-${pos}`, '父母', 'info', '父母持世', `${tag} 持世：信息/文本/材料/通知是本次所问事项的关键抓手。`, [pos]);
      if (pos === p.ying) add(`parent-at-ying-${pos}`, '父母', 'info', '父母临应', `${tag} 临应：对方或外部环境重视材料、流程或书面环节。`, [pos]);
      if (line.moving) add(`parent-moving-${pos}`, '父母', 'info', '父母发动', `${tag} 发动：材料/表达/通知环节在推进或有变化，注意跟进。`, [pos]);
      if (line.void) add(`parent-void-${pos}`, '父母', 'caution', '父母旬空', `${tag} 旬空：通知/材料可能尚未落地或反馈延迟，需跟进；不等于没戏。`, [pos]);
      if (line.flags.monthBreak) add(`parent-yuepo-${pos}`, '父母', 'caution', '父母月破', `${tag} 月破：信息/材料/通知或表达环节当前易受冲击、口径变化。`, [pos]);
      if (line.monthState === '旺' || line.monthState === '相') {
        add(`parent-deling-${pos}`, '父母', 'favorable', '父母得月令', `${tag} 月令状态「${line.monthState}」：信息/文本/材料/通知有支撑。`, [pos]);
      } else if (line.monthState === '死' || line.monthState === '囚') {
        add(`parent-shiling-${pos}`, '父母', 'caution', '父母失月令', `${tag} 月令状态「${line.monthState}」：信息/表达或通知环节偏弱，建议补强材料与表达；不等于没戏。`, [pos]);
      }
      if (line.flags.dayClash) add(`parent-richong-${pos}`, '父母', 'caution', '父母日冲', `${tag} 被日辰冲：材料/通知或表达节奏有变、易被催动。`, [pos]);
      else if (line.dayRelation === 'dayGeneratesLine' || (line.dayRelation === 'same' && !line.flags.dayClash)) {
        add(`parent-deri-${pos}`, '父母', 'favorable', '日辰生扶父母', `${tag}：${line.dayRelationLabel}，信息/文本/材料/通知较得助。`, [pos]);
      }
      if (line.dayRelation === 'dayControlsLine') add(`parent-rike-${pos}`, '父母', 'caution', '父母受日克', `${tag} 受日辰克：信息/文本或通知环节有阻力，注意细节与时限。`, [pos]);
      addChangeSignal('父母', 'parent', line, '父母');

      const rel = elementRelation(line.wuxing, shi.wuxing);
      if (rel === 'subjectGeneratesObject') add(`parent-sheng-shi-${pos}`, '父母', 'favorable', '父母生世', `${tag} 生世爻：信息/文本/材料/通知对你有助益。`, [pos, p.shi]);
      else if (rel === 'objectGeneratesSubject') add(`shi-sheng-parent-${pos}`, '父母', 'neutral', '世生父母', `${tag} 受世爻生：自己为信息/文本/材料/通知投入较多。`, [pos, p.shi]);
      else if (rel === 'subjectControlsObject') add(`parent-ke-shi-${pos}`, '父母', 'caution', '父母克世', `${tag} 克世爻：信息/文本/材料/通知可能给你压力或限制。`, [pos, p.shi]);
      else if (rel === 'objectControlsSubject') add(`shi-ke-parent-${pos}`, '父母', 'neutral', '世克父母', `${tag} 受世爻克：自己可主导材料/表达，但较费心。`, [pos, p.shi]);
      else add(`parent-shi-bihe-${pos}`, '父母', 'neutral', '父母与世比和', `${tag} 与世爻同五行：信息/表达/自己较同频。`, [pos, p.shi]);
      if (isLiuhe(line.zhi, shi.zhi)) add(`parent-he-shi-${pos}`, '父母', 'favorable', '父母合世', `${tag} 与世爻地支六合：信息/文本/材料/通知与自己有契合或牵合信号。`, [pos, p.shi]);
      if (isLiuchong(line.zhi, shi.zhi)) add(`parent-chong-shi-${pos}`, '父母', 'caution', '父母冲世', `${tag} 与世爻地支相冲：信息/文本/材料/通知易带来压力或节奏冲突。`, [pos, p.shi]);
    }
  }

  // ── 应爻（对方或外部环境） ───────────────────────────────────────────────────
  {
    const tag = lineTag(ying);
    if (ying.void) add('ying-void', '应爻', 'caution', '应爻旬空', `${tag} 旬空：对方或外部环境的反馈或安排尚未落定，建议主动跟进；空不等于没戏。`, [p.ying]);
    if (ying.flags.monthBreak) add('ying-yuepo', '应爻', 'caution', '应爻月破', `${tag} 月破：对方或外部环境当前可能有变动或安排不稳。`, [p.ying]);
    if (ying.moving) add('ying-moving', '应爻', 'info', '应爻发动', `${tag} 发动：对方或外部环境主动变化、推进或态度有变，需留意反馈。`, [p.ying]);
    if (ying.flags.dayClash) add('ying-richong', '应爻', 'caution', '应爻日冲', `${tag} 被日辰冲：对方安排或反馈节奏易变。`, [p.ying]);
    if (ying.monthState === '旺' || ying.monthState === '相') add('ying-deling', '应爻', 'info', '应得月令', `${tag} 月令状态「${ying.monthState}」：对方或外部环境当前较稳或条件较明确。`, [p.ying]);
    else if (ying.monthState === '死' || ying.monthState === '囚') add('ying-shiling', '应爻', 'caution', '应失月令', `${tag} 月令状态「${ying.monthState}」：对方或外部环境推进意愿或资源偏弱，反馈可能偏慢；不等于没戏。`, [p.ying]);
    if (ying.dayRelation === 'dayGeneratesLine' || (ying.dayRelation === 'same' && !ying.flags.dayClash)) {
      add('ying-deri', '应爻', 'info', '日辰生扶应', `${tag}：${ying.dayRelationLabel}，对方或外部环境有外部支持或状态较稳。`, [p.ying]);
    }
    if (ying.dayRelation === 'dayControlsLine') add('ying-rike', '应爻', 'caution', '应受日克', `${tag} 受日辰克：对方或外部环境当前承压或受限。`, [p.ying]);
    addChangeSignal('应爻', 'ying', ying, '应爻');
  }

  // ── 卦体信息（只做 info，不单凭卦体断吉凶） ───────────────────────────────
  if (p.relations.liuChong) add('gua-liuchong', '卦象', 'info', '本卦六冲', '本卦为六冲卦：过程节奏偏快、易有反复；成事与否仍看用神与动变，不单凭六冲断。', []);
  if (p.relations.liuHe) add('gua-liuhe', '卦象', 'info', '本卦六合', '本卦为六合卦：事项有牵连/契合或偏慢；成事与否仍看用神与动变，不单凭六合断。', []);
  for (const s of p.relations.sanHe) {
    if (s.type === 'full') {
      add(`gua-sanhe-full-${s.element}`, '卦象', 'info', '三合局', `本卦出现三合${s.element}局（${s.branches.join('、')}，爻位 ${s.positions.join('、')}${s.includesMoving ? '，含动爻' : ''}）：只提示合局/牵引，是否成局仍看用神旺衰与动变。`, s.positions);
    }
  }

  const toneCounts = { favorable: 0, caution: 0, neutral: 0, info: 0 };
  for (const s of signals) toneCounts[s.tone] += 1;
  const pick = (tone) => signals.filter((s) => s.tone === tone).map((s) => s.label);
  return {
    engine: 'liuyao-heuristic',
    version: LIUYAO_VERSION,
    disclaimer: '传统六爻规则的机械启发式标签，非概率、非结果预测，不构成任何单一吉凶结论。空亡、伏藏、失令、受克、月破等只提示条件/信息/节奏状态，不等于没机会；未命中标签也不等于负面。',
    fixedUseSpirits: GENERAL_USE_SPIRITS,
    useSpirits: {
      official: { liuqin: '官鬼', meaning: '所问事项的核心对象/推进条件', positions: officialLines.map((l) => l.position), present: officialLines.length > 0, hiddenPositions: hiddenOfficial.map((h) => h.position) },
      parent: { liuqin: '父母', meaning: '信息/文本/材料/通知', positions: parentLines.map((l) => l.position), present: parentLines.length > 0, hiddenPositions: hiddenParent.map((h) => h.position) },
      self: { position: p.shi, meaning: '自己', ganzhi: shi.ganzhi, liuqin: shi.liuqin },
      other: { position: p.ying, meaning: '对方或外部环境', ganzhi: ying.ganzhi, liuqin: ying.liuqin },
    },
    signals,
    summary: {
      toneCounts,
      favorableLabels: pick('favorable'),
      cautionLabels: pick('caution'),
      neutralLabels: pick('neutral'),
      infoLabels: pick('info'),
      note: 'toneCounts 仅供界面分组/排序，不是分数，不能换算为概率；不存在由标签数量决定的结果结论。',
    },
  };
}

export default {
  buildChart,
  explainChart,
  coinGroupToYao,
  valuesFromCoins,
  getXunKong,
  getLiushen,
  hexagramByBits,
  hexagramByName,
  elementRelation,
  liuqinOf,
};
