'use strict';

/**
 * qimen_professional.js — 奇门遁甲本地专业规则层（确定性、无网络、无时钟、无随机）。
 *
 * 仅做三件事：
 *   1) 茅山定局表与算法（复现 vendor/bigfish-qimen/src/engines/maoshan.ts，MIT）；
 *   2) 十干克应（81 组，qimen_professional_tables.js）、三奇得使、玉女守门、
 *      门迫、六仪击刑、入墓、空亡、旺相休囚的透明判断；
 *   3) 按所问事项（question）做关键词分类并给出常见用神落宫与状态。
 *
 * 本层只产出象意参考，不给分数、概率或吉凶总分；所有口径均写入 professional.notes。
 */

const SHI_GAN = require('./qimen_professional_tables.js');

const PRO_VERSION = '1.0.0';

// 洛书宫号：1坎北、2坤西南、3震东、4巽东南、5中、6乾西北、7兑西、8艮东北、9离南
const PALACE = {
  1: { label: '坎一宫', el: '水', branches: ['子'] },
  2: { label: '坤二宫', el: '土', branches: ['未', '申'] },
  3: { label: '震三宫', el: '木', branches: ['卯'] },
  4: { label: '巽四宫', el: '木', branches: ['辰', '巳'] },
  5: { label: '中五宫', el: '土', branches: [] },
  6: { label: '乾六宫', el: '金', branches: ['戌', '亥'] },
  7: { label: '兑七宫', el: '金', branches: ['酉'] },
  8: { label: '艮八宫', el: '土', branches: ['丑', '寅'] },
  9: { label: '离九宫', el: '火', branches: ['午'] },
};

const DOOR_EL = { 开门: '金', 休门: '水', 生门: '土', 伤门: '木', 杜门: '木', 景门: '火', 死门: '土', 惊门: '金' };
const STAR_EL = { 天蓬: '水', 天任: '土', 天冲: '木', 天辅: '木', 天英: '火', 天芮: '土', 天柱: '金', 天心: '金', 天禽: '土' };
const STEM_EL = { 甲: '木', 乙: '木', 丙: '火', 丁: '火', 戊: '土', 己: '土', 庚: '金', 辛: '金', 壬: '水', 癸: '水' };

const KE = { 木: '土', 火: '金', 土: '水', 金: '木', 水: '火' }; // 我克者
const SHENG = { 木: '火', 火: '土', 土: '金', 金: '水', 水: '木' }; // 我生者

// 六仪击刑：甲子戊→震三、甲戌己→坤二、甲申庚→艮八、甲午辛→离九、甲辰壬→巽四、甲寅癸→巽四
const JI_XING = {
  戊: { palace: 3, desc: '甲子戊落震三宫，子卯相刑' },
  己: { palace: 2, desc: '甲戌己落坤二宫，戌未相刑' },
  庚: { palace: 8, desc: '甲申庚落艮八宫，申寅相刑' },
  辛: { palace: 9, desc: '甲午辛落离九宫，午午自刑' },
  壬: { palace: 4, desc: '甲辰壬落巽四宫，辰辰自刑' },
  癸: { palace: 4, desc: '甲寅癸落巽四宫，寅巳相刑' },
};

// 入墓（通行“四害入墓”口诀）：乙丙戊→乾（戌）、丁己庚→艮（丑）、辛壬→巽（辰）、癸→坤（未）
const RU_MU = {
  乙: { palace: 6, desc: '乙墓在戌，落乾六宫' },
  丙: { palace: 6, desc: '丙墓在戌，落乾六宫' },
  戊: { palace: 6, desc: '戊墓在戌，落乾六宫' },
  丁: { palace: 8, desc: '丁墓在丑，落艮八宫' },
  己: { palace: 8, desc: '己墓在丑，落艮八宫' },
  庚: { palace: 8, desc: '庚墓在丑，落艮八宫' },
  辛: { palace: 4, desc: '辛墓在辰，落巽四宫' },
  壬: { palace: 4, desc: '壬墓在辰，落巽四宫' },
  癸: { palace: 2, desc: '癸墓在未，落坤二宫' },
};

// 三奇得使：乙逢犬马（己、辛）、丙鼠猴（戊、庚）、丁骑龙虎（壬、癸）
const SAN_QI_DE_SHI = {
  乙己: '甲戌己', 乙辛: '甲午辛',
  丙戊: '甲子戊', 丙庚: '甲申庚',
  丁壬: '甲辰壬', 丁癸: '甲寅癸',
};

// 旬首六甲所隐六仪（甲子戊、甲戌己、甲申庚、甲午辛、甲辰壬、甲寅癸）
const XUN_HIDDEN = { 甲子: '戊', 甲戌: '己', 甲申: '庚', 甲午: '辛', 甲辰: '壬', 甲寅: '癸' };

const CATEGORY_KEYWORDS = [
  {
    key: 'finance', label: '财物/报酬',
    keywords: ['薪资', '工资', '待遇', '薪水', '收入', '奖金', '提成', '福利', '年薪', '月薪', '底薪', '涨薪', '加薪', '报酬', '薪酬', '预算', '费用', '成本', '报价', '价格', '款项', '利润', '收益', '财物', '钱'],
  },
  {
    key: 'competition', label: '竞争/对手',
    keywords: ['竞争', '对手', '同行', '竞品', '竞聘', '比稿', '比较', '排名', '胜算'],
  },
  {
    key: 'expression', label: '表达/临场/表现',
    keywords: ['表现', '发挥', '沟通', '谈吐', '表达', '自我介绍', '答辩', '演讲', '临场', '展示', '汇报', '演示', '谈判'],
  },
  {
    key: 'document', label: '组织/通知/合同/流程材料',
    keywords: ['公司', '通知', '合同', '流程', '材料', '文书', '证件', '证明', '申请', '审批', '对接', '手续'],
  },
  {
    key: 'matter', label: '目标/事项/机会',
    keywords: ['机会', '目标', '事项', '项目', '合作', '计划', '发展', '决策'],
  },
];

const YONG_RULES = {
  matter: [
    { symbol: '开门', role: '事项/机会之门', basis: '开门为公开、开创之门，事项/机会场景常取为用神' },
    { symbol: '值符', role: '可借资源/主导方', basis: '值符为尊长、主导方，此处代表可借资源或核心主导方' },
    { symbol: '日干', role: '求测人自己', basis: '日干为求测人（通行取用）' },
    { symbol: '时干', role: '事体进展', basis: '时干为所问之事（通行取用）' },
  ],
  finance: [
    { symbol: '生门', role: '财利/收益', basis: '生门为财利、利润之门，财物/报酬场景常取为用神' },
    { symbol: '戊', role: '款项/财物（甲子戊）', basis: '戊为甲子戊，奇门常用财星，此处代表款项或财物' },
    { symbol: '日干', role: '求测人自己', basis: '日干为求测人（通行取用）' },
    { symbol: '时干', role: '事体/财务进展', basis: '时干为所问之事（通行取用）' },
  ],
  document: [
    { symbol: '开门', role: '平台/组织/入口', basis: '开门为公开、开创之门，此处代表平台、组织或入口' },
    { symbol: '景门', role: '通知/文书/信息', basis: '景门主文书、信息、消息' },
    { symbol: '丁', label: '丁奇', role: '文书/证件/细节', basis: '丁奇主文书、证件、信息' },
    { symbol: '六合', role: '合作/对接/中介', basis: '六合主合作、中介、和合' },
    { symbol: '日干', role: '求测人自己', basis: '日干为求测人（通行取用）' },
  ],
  expression: [
    { symbol: '景门', role: '表达/展示', basis: '景门主言辞、表现、文书' },
    { symbol: '丁', label: '丁奇', role: '表达细节/文书', basis: '丁奇主言辞、文书、信息' },
    { symbol: '值符', role: '对方/主导方', basis: '值符为尊长、主导方' },
    { symbol: '日干', role: '求测人自己', basis: '日干为求测人（通行取用）' },
  ],
  competition: [
    { symbol: '庚', role: '竞争对手/竞争阻力', basis: '庚为阻隔、对手，竞争场景取为竞争对手' },
    { symbol: '开门', role: '机会/事项', basis: '开门为公开、开创之门，此处代表机会或事项' },
    { symbol: '日干', role: '求测人自己', basis: '日干为求测人（通行取用）' },
    { symbol: '时干', role: '事体/竞争进展', basis: '时干为所问之事（通行取用）' },
  ],
  general: [
    { symbol: '日干', role: '求测人自己', basis: '日干为求测人（通行取用）' },
    { symbol: '时干', role: '所问之事/进展', basis: '时干为所问之事（通行取用）' },
    { symbol: '值符', role: '主导方/大环境', basis: '值符为尊长、主导方，通用取用代表大环境或可借资源' },
  ],
};

// 茅山法局数表：与 vendor/bigfish-qimen/src/engines/maoshan.ts 一致（MIT）。
const MAO_SHAN_YANG = {
  冬至: [1, 7, 4], 惊蛰: [1, 7, 4], 小寒: [2, 8, 5], 大寒: [3, 9, 6], 春分: [3, 9, 6],
  立春: [8, 5, 2], 雨水: [9, 6, 3], 清明: [4, 1, 7], 立夏: [4, 1, 7], 谷雨: [5, 2, 8],
  小满: [5, 2, 8], 芒种: [6, 3, 9],
};
const MAO_SHAN_YIN = {
  夏至: [9, 3, 6], 白露: [9, 3, 6], 小暑: [8, 2, 5], 大暑: [7, 1, 4], 秋分: [7, 1, 4],
  立秋: [2, 5, 8], 处暑: [1, 4, 7], 寒露: [6, 9, 3], 立冬: [6, 9, 3], 霜降: [5, 8, 2],
  小雪: [5, 8, 2], 大雪: [4, 7, 1],
};

/**
 * 茅山法取局：纯节气时辰偏移，每元 60 时辰（120 小时）；不按符头、不置闰、不做 23:00 换日。
 * @param {string} termName 当前节气名（简体）
 * @param {number} elapsedHours 距精确交节时刻经过的小时数（>=0）
 * @returns {{isYangDun:boolean, juNumber:number, yuan:string, yuanShort:string, elapsedShichen:number, table:string}}
 */
function maoShanJu(termName, elapsedHours) {
  const isYang = Object.prototype.hasOwnProperty.call(MAO_SHAN_YANG, termName);
  const table = isYang ? MAO_SHAN_YANG[termName] : MAO_SHAN_YIN[termName];
  if (!table) throw new Error('茅山法未知节气：' + String(termName));
  const hours = Math.max(0, Number(elapsedHours) || 0);
  const elapsedShichen = Math.floor(hours / 2);
  let idx;
  if (elapsedShichen < 60) idx = 0;
  else if (elapsedShichen < 120) idx = 1;
  else idx = 2;
  const names = ['上元', '中元', '下元'];
  const shorts = ['上', '中', '下'];
  return { isYangDun: isYang, juNumber: table[idx], yuan: names[idx], yuanShort: shorts[idx], elapsedShichen, table: 'maoshan.ts' };
}

function classifyQuestion(question) {
  const raw = typeof question === 'string' ? question.trim() : '';
  if (!raw) {
    return {
      category: 'general', label: '通用（未填写所问事项）', defaulted: true, matched: [],
      basis: '未填写所问事项（question 为空或未传），按通用取用（日干/时干/值符）',
    };
  }
  const lower = raw.toLowerCase();
  for (const c of CATEGORY_KEYWORDS) {
    const matched = c.keywords.filter((k) => lower.includes(k.toLowerCase()));
    if (matched.length) {
      return {
        category: c.key, label: c.label, defaulted: false, matched,
        basis: '按所问关键词命中「' + matched.join('、') + '」归入「' + c.label + '」主题（关键词优先级：财物/报酬＞竞争/对手＞表达/临场＞组织/通知/合同/流程材料＞目标/事项/机会）',
      };
    }
  }
  return {
    category: 'general', label: '通用（未识别到专项主题）', defaulted: false, matched: [],
    basis: '所问未命中专项关键词，按通用取用（日干/时干/值符）',
  };
}

function seasonOfMonth(monthBranch) {
  if (['寅', '卯'].includes(monthBranch)) return { el: '木', season: '春', text: '春·木旺' };
  if (['巳', '午'].includes(monthBranch)) return { el: '火', season: '夏', text: '夏·火旺' };
  if (['申', '酉'].includes(monthBranch)) return { el: '金', season: '秋', text: '秋·金旺' };
  if (['亥', '子'].includes(monthBranch)) return { el: '水', season: '冬', text: '冬·水旺' };
  return { el: '土', season: '四季', text: '四季·土旺' };
}

/** 当令者旺、我生者相、生我者休、克我者囚、我克者死 */
function stateOf(element, seasonEl) {
  if (element === seasonEl) return '旺';
  if (element === SHENG[seasonEl]) return '相';
  if (SHENG[element] === seasonEl) return '休';
  if (KE[element] === seasonEl) return '囚';
  return '死';
}

function palaceLabel(num) {
  return PALACE[num] ? PALACE[num].label : '未知宫';
}

function normalizeMethod(input) {
  if (input === 'zhi_run' || input === 'mao_shan' || input === 'chai_bu') return input;
  return 'chai_bu';
}

function shiganLabel(ji) {
  if (ji === '吉') return '吉格';
  if (ji === '凶') return '凶格';
  return '中性格（须合参门星）';
}

function locateYongShen(board, rule) {
  const stemLocate = (stem) => {
    const p = board.palaces.find((x) => x.heaven_stem === stem);
    if (p) return { palace: p.palace, via: 'heaven', stem };
    const j = board.palaces.find((x) => x.ji_stem === stem);
    if (j) return { palace: j.palace, via: 'ji', stem };
    return null;
  };
  // 日干/时干为甲时，甲为旬首不现于天盘，按旬首所隐六仪定位
  const dayStem = board.four_pillars.day[0];
  const hourStem = board.four_pillars.hour[0];
  const hiddenOf = (pillar) => XUN_HIDDEN[pillar] || null;
  switch (rule.symbol) {
    case '值符':
      return { palace: board.zhi_fu.palace, starOverride: board.zhi_fu.star, inCenter: Boolean(board.zhi_fu.in_center), symbolLabel: '值符' };
    case '六合': {
      const p = board.palaces.find((x) => x.deity === '六合');
      return p ? { palace: p.palace, symbolLabel: '六合' } : null;
    }
    case '日干': {
      const eff = dayStem === '甲' ? hiddenOf(board.four_pillars.day) : dayStem;
      const loc = stemLocate(eff);
      return loc ? Object.assign({}, loc, { symbolLabel: '日干' + dayStem, hiddenBy: dayStem === '甲' ? eff : null }) : null;
    }
    case '时干': {
      const eff = hourStem === '甲' ? hiddenOf(board.four_pillars.hour) : hourStem;
      const loc = stemLocate(eff);
      return loc ? Object.assign({}, loc, { symbolLabel: '时干' + hourStem, hiddenBy: hourStem === '甲' ? eff : null }) : null;
    }
    default: {
      if (DOOR_EL[rule.symbol]) {
        const p = board.palaces.find((x) => x.door === rule.symbol);
        return p ? { palace: p.palace, symbolLabel: rule.symbol } : null;
      }
      const loc = stemLocate(rule.symbol);
      return loc ? Object.assign({}, loc, { symbolLabel: rule.label || rule.symbol }) : null;
    }
  }
}

function yongShenItem(board, rule, season, monthBranch) {
  const loc = locateYongShen(board, rule);
  if (!loc) {
    return '（异常）' + (rule.label || rule.symbol) + '〔' + rule.role + '〕未能在本盘定位；取用依据：' + rule.basis + '。';
  }
  const p = board.palaces.find((x) => x.palace === loc.palace);
  const effective = p.palace === 5 ? 2 : p.palace;
  const pinfo = PALACE[effective];
  const actual = p.palace;

  // 空亡：时支为主、日支为辅；中五寄坤，坤宫空则寄宫同论
  const hourVoid = Array.isArray(board.void && board.void.hour) ? board.void.hour : [];
  const dayVoid = Array.isArray(board.void && board.void.day) ? board.void.day : [];
  const hourHit = hourVoid.some((b) => pinfo.branches.includes(b));
  const dayHit = dayVoid.some((b) => pinfo.branches.includes(b));
  const centerNote = p.palace === 5 ? '（中五寄坤二宫论）' : '';
  const voidText = (hourHit || dayHit)
    ? '是（' + [hourHit ? '时支旬空' + hourVoid.join('') : '', dayHit ? '日支旬空' + dayVoid.join('') : ''].filter(Boolean).join('；') + '）' + centerNote
    : '否' + centerNote;

  const jxHit = actual !== 5 && JI_XING[p.heaven_stem] && JI_XING[p.heaven_stem].palace === actual;
  const rmHit = actual !== 5 && RU_MU[p.heaven_stem] && RU_MU[p.heaven_stem].palace === actual;
  const poHit = Boolean(p.door) && KE[DOOR_EL[p.door]] === PALACE[actual].el;
  const jxText = jxHit ? '是（' + JI_XING[p.heaven_stem].desc + '）' : '否';
  const rmText = rmHit ? '是（' + RU_MU[p.heaven_stem].desc + '）' : '否';
  const poText = p.door ? (poHit ? '是（' + p.door + '（' + DOOR_EL[p.door] + '）克' + PALACE[actual].label + '（' + PALACE[actual].el + '））' : '否') : '否（中五无门）';

  // 旺衰：按用神自身的星/门/干五行；六合（神将）不论五行旺衰，以落宫气参看
  let stateText;
  const starShown = loc.starOverride || p.star;
  if (rule.symbol === '值符') {
    const el = STAR_EL[starShown] || '土';
    stateText = '值符星' + starShown + '（' + el + '）→ ' + stateOf(el, season.el);
  } else if (rule.symbol === '六合') {
    const el = PALACE[actual].el;
    stateText = '六合所落之宫（' + el + '）→ ' + stateOf(el, season.el) + '（神将不论五行旺衰，以落宫气参看）';
  } else if (DOOR_EL[rule.symbol]) {
    const el = DOOR_EL[rule.symbol];
    stateText = '门' + rule.symbol + '（' + el + '）→ ' + stateOf(el, season.el);
  } else {
    const stemName = rule.symbol === '日干' ? board.four_pillars.day[0]
      : rule.symbol === '时干' ? board.four_pillars.hour[0] : rule.symbol;
    const el = STEM_EL[stemName] || '土';
    if (stemName === '甲' && loc.hiddenBy) {
      stateText = (rule.symbol === '日干' ? '日干' : '时干') + '甲（' + el + '；甲为旬首，隐于' + loc.hiddenBy + '）→ ' + stateOf(el, season.el) + '（按甲' + el + '论）';
    } else {
      const prefix = loc.via === 'ji' ? '天禽寄干' : '天盘';
      stateText = prefix + stemName + '（' + el + '）→ ' + stateOf(el, season.el);
    }
  }

  let palaceText;
  if (p.palace === 5) palaceText = '中五宫（寄坤二宫）';
  else if (loc.inCenter) palaceText = palaceLabel(loc.palace) + '（值符入中，寄坤二宫）';
  else palaceText = palaceLabel(loc.palace);

  const boardText = '天盘' + p.heaven_stem + '＋地盘' + p.earth_stem + '，' + starShown
    + (p.door ? '·' + p.door : '') + (p.deity ? '·' + p.deity : '');
  return loc.symbolLabel + '〔' + rule.role + '〕：落' + palaceText + '；' + boardText
    + '；旺衰：' + stateText + '（月令' + monthBranch + '，' + season.text + '）'
    + '；落宫空亡：' + voidText + '；落宫击刑：' + jxText + '；落宫入墓：' + rmText + '；落宫门迫：' + poText
    + '。取用依据：' + rule.basis + '。';
}

/**
 * 生成 board.professional（schema 1.0.0）。
 * @param {object} ctx
 * @param {object} ctx.board 已组装好的 board（含 palaces/four_pillars/void/zhi_fu/zhi_shi/solar_term）
 * @param {string} ctx.methodKey chai_bu | zhi_run | mao_shan
 * @param {string} ctx.methodLabel 拆补法 | 置闰法 | 茅山法
 * @param {object} [ctx.zhiRun] 置闰定局附加信息
 * @param {object} [ctx.maoShan] 茅山定局附加信息
 * @param {string} [ctx.question] 所问事项（只用于关键词分类，不回显原文）
 */
function buildQimenProfessional(ctx) {
  const board = ctx.board;
  const methodKey = normalizeMethod(ctx.methodKey);
  const methodLabel = ctx.methodLabel || ({ chai_bu: '拆补法', zhi_run: '置闰法', mao_shan: '茅山法' })[methodKey];
  const monthBranch = board.four_pillars.month.slice(1, 2);
  const season = seasonOfMonth(monthBranch);
  const outer = board.palaces.filter((p) => p.palace !== 5);
  const byNum = (n) => board.palaces.find((p) => p.palace === n);
  const m = board.method;

  const notes = [];
  const highlights = [];
  const sections = [];

  // ---------- 定局法 ----------
  let methodNote = '';
  if (methodKey === 'chai_bu') {
    methodNote = '拆补法（chai_bu，默认）：以节气＋日干支符头拆补定局（bigfishmarquis-qimen chaiBuJuByGanZhi），日柱取未换日 sect2 口径，hour≥23 由库内部按次日子时处理；不置闰、不按茅山。';
    notes.push('定局口径：' + methodNote);
  } else if (methodKey === 'zhi_run') {
    const z = ctx.zhiRun || {};
    methodNote = '置闰法（zhi_run）：以日干支符头配节气定局（qimen-dunjia calculateJuByFuTou），超神接气、符头超九日则置闰；本实现沿用库内置九日阈值，未实现“超十四日”派；hour=23 按次日子时（次日 00:00）定局以对齐子初换日。';
    notes.push('定局口径：' + methodNote);
    if (z.differs) {
      notes.push('置闰法与拆补法在同一时刻的定局不同：置闰法为' + (z.dunju || m.dunju) + '，拆补法为' + (z.chai_dunju || '—') + '；本盘采用置闰法，拆补结果未参与排盘。');
    } else if (z.chai_dunju) {
      notes.push('本时刻置闰法与拆补法定局相同（' + (z.dunju || m.dunju) + '）；两法口径不同但此盘结果一致。');
    }
  } else {
    const mm = ctx.maoShan || {};
    methodNote = '茅山法（mao_shan）：纯按节气精确交节时刻的时辰偏移定局，每元 60 时辰（120 小时），上元<60、中元<120、下元≥120；不按符头、不置闰、23:00 不换定局日。表与算法据 vendor/bigfish-qimen/src/engines/maoshan.ts（MIT）复现（该库 dist 未导出 maoShanJu）。';
    notes.push('定局口径：' + methodNote);
    if (mm.differs) {
      notes.push('茅山法与拆补法在同一时刻的定局不同：茅山法为' + (mm.dunju || m.dunju) + '，拆补法为' + (mm.chai_dunju || '—') + '；本盘采用茅山法，拆补结果未参与排盘。');
    } else if (mm.chai_dunju) {
      notes.push('本时刻茅山法与拆补法定局相同（' + (mm.dunju || m.dunju) + '）；两法口径不同但此盘结果一致。');
    }
  }
  const juItems = [];
  const zrInfo = (methodKey === 'zhi_run' && ctx.zhiRun) ? ctx.zhiRun : null;
  const termLabel = (zrInfo && zrInfo.jieqi) ? zrInfo.jieqi : board.solar_term.name;
  juItems.push('本盘定局：' + methodLabel + ' · ' + m.dunju + '（' + termLabel + '；四柱 ' + board.four_pillars.year + ' ' + board.four_pillars.month + ' ' + board.four_pillars.day + ' ' + board.four_pillars.hour + '；定局按所给时刻与节气精确时刻计算，minute 主要影响交节/换元边界）。');
  if (methodKey === 'zhi_run' && ctx.zhiRun) {
    const z = ctx.zhiRun;
    juItems.push('置闰法过程：符头定局节气「' + (z.jieqi || termLabel) + '」'
      + (z.jieqi_differs ? '（盘面实际已交节气为「' + board.solar_term.name + '」，符头超神/接气先换局，属 qimen-dunjia 符头口径）' : '')
      + '，符头 ' + (z.fu_tou || '—') + '，上元符头 ' + (z.shang_yuan_fu_tou || '—') + '，超接 ' + (z.chao_jie || '—')
      + (typeof z.chao_jie_days === 'number' ? '（' + z.chao_jie_days + ' 天）' : '')
      + '，置闰：' + (z.run_ju ? '是' : '否') + '；拆补法对照：' + (z.chai_dunju || '—') + '。'
      + '本层只按符头九日阈值实现；《奇门遁甲秘笈大全》所述“过九日而闰/过十四日而闰”未实现十四日派。');
  } else if (methodKey === 'mao_shan' && ctx.maoShan) {
    const mm = ctx.maoShan;
    juItems.push('茅山法过程：距「' + board.solar_term.name + '」交节已过 ' + (typeof mm.elapsed_shichen === 'number' ? mm.elapsed_shichen : '—')
      + ' 个时辰（每元 60 时辰），取' + (mm.yuan || m.yuan)
      + '；拆补法对照：' + (mm.chai_dunju || '—') + '。茅山法不随日柱换日（23:00 不换定局日）。');
  } else {
    juItems.push('拆补法过程：以节气「' + board.solar_term.name + '」与日干支符头拆补定局，按 hour 所在时辰取上/中/下元；拆补法不置闰、不按茅山。');
  }
  juItems.push('定局法只决定阴阳遁与局数（再由此排九星八门八神）；本盘其余专业判断（十干克应、四害、空亡、旺衰、用神）对三种定局法使用同一套规则，不因定局法改变门派口径。');
  sections.push({ id: 'ju_method', title: '定局法', items: juItems });
  highlights.push('定局：' + methodLabel + ' · ' + m.dunju + '（' + termLabel + '；四柱 ' + board.four_pillars.year + ' ' + board.four_pillars.month + ' ' + board.four_pillars.day + ' ' + board.four_pillars.hour + '）。');

  // ---------- 十干克应 + 三奇得使 + 玉女守门 ----------
  const patternItems = [];
  let jiCount = 0;
  let xiongCount = 0;
  let zhongCount = 0;
  const jiNames = [];
  const xiongNames = [];
  for (const p of outer) {
    const hit = SHI_GAN[p.heaven_stem + p.earth_stem];
    if (!hit) {
      patternItems.push('（缺表）' + palaceLabel(p.palace) + '：天盘' + p.heaven_stem + '＋地盘' + p.earth_stem + ' 未收录于十干克应 81 组表。');
      continue;
    }
    if (hit[1] === '吉') { jiCount++; if (jiNames.length < 3) jiNames.push(hit[0] + '（' + palaceLabel(p.palace) + '）'); }
    else if (hit[1] === '凶') { xiongCount++; if (xiongNames.length < 3) xiongNames.push(hit[0] + '（' + palaceLabel(p.palace) + '）'); }
    else zhongCount++;
    patternItems.push(hit[0] + '（' + shiganLabel(hit[1]) + '）｜' + palaceLabel(p.palace) + '：天盘' + p.heaven_stem + '＋地盘' + p.earth_stem + '；断语：' + hit[2]);
  }
  let sanQiCount = 0;
  for (const p of outer) {
    const key = p.heaven_stem + p.earth_stem;
    if (SAN_QI_DE_SHI[key]) {
      sanQiCount++;
      patternItems.push('三奇得使（吉格）｜' + palaceLabel(p.palace) + '：天盘' + p.heaven_stem + '奇＋地盘' + p.earth_stem + '（' + SAN_QI_DE_SHI[key] + '）；属通行三奇得使组合，仍须合参门、星、神与旺衰。');
    }
  }
  const zhiShiPalace = board.zhi_shi && board.zhi_shi.palace;
  const zhiShiDoor = board.zhi_shi && board.zhi_shi.door;
  let yuNvCount = 0;
  const zsP = byNum(zhiShiPalace);
  if (zsP && zsP.palace !== 5 && zsP.earth_stem === '丁') {
    yuNvCount++;
    patternItems.push('玉女守门（吉格）｜' + palaceLabel(zsP.palace) + '：值使' + (zhiShiDoor || zsP.door) + '落宫，地盘丁奇同宫（值使门加临地盘丁奇）；仍须合参门、星、神与旺衰。');
  }
  const patternNote = '口径：十干克应采用 qimen-dunjia 内置 d3 表（81 组天盘干＋地盘干；逐条对照《奇门旨归》卷五与《奇门遁甲秘笈大全》十干克应诀），本层仅繁转简并做索引；中五宫寄坤不论十干克应，天禽寄干（ji_stem）不重复参与。同一宫可同时命中吉格与凶格（如乙＋辛既是青龙逃走，又属三奇得使），须合参门、星、神与旺衰，不单凭一格定吉凶。三奇得使按“乙逢犬马（己、辛）、丙鼠猴（戊、庚）、丁骑龙虎（壬、癸）”口径；玉女守门按“值使门落宫与地盘丁奇同宫”口径。';
  patternItems.push(patternNote);
  sections.push({ id: 'patterns', title: '十干克应（天盘干＋地盘干）与特殊吉格', items: patternItems });
  notes.push(patternNote);
  highlights.push('十干克应命中 ' + (jiCount + xiongCount + zhongCount) + ' 组（吉 ' + jiCount + '／凶 ' + xiongCount + '／中性 ' + zhongCount + '）'
    + (jiNames.length ? '；吉格如 ' + jiNames.join('、') : '；未见吉格')
    + (xiongNames.length ? '；凶格如 ' + xiongNames.join('、') : '；未见凶格')
    + '；三奇得使 ' + sanQiCount + ' 组；玉女守门 ' + yuNvCount + ' 组。');

  // ---------- 门迫 / 宫迫 ----------
  const menPoHits = [];
  const gongPoHits = [];
  for (const p of outer) {
    if (!p.door || !DOOR_EL[p.door]) continue;
    const de = DOOR_EL[p.door];
    const pe = PALACE[p.palace].el;
    if (KE[de] === pe) menPoHits.push(p);
    else if (KE[pe] === de) gongPoHits.push(p);
  }
  const menPoItems = [];
  if (menPoHits.length) {
    for (const p of menPoHits) {
      menPoItems.push('门迫｜' + palaceLabel(p.palace) + '：' + p.door + '（' + DOOR_EL[p.door] + '）克' + PALACE[p.palace].label + '（' + PALACE[p.palace].el + '），门克宫为门迫；象意上主该宫所主之事受迫、推进易受阻，吉门被迫吉不就、凶门被迫事更凶（须合参）。');
    }
  } else {
    menPoItems.push('未见门迫：本盘八门均未克所落之宫。');
  }
  menPoItems.push('口径：门克宫为门迫；宫克门为宫迫（门受制，不并入本条，避免与门迫混称）。备参：宫迫' + (gongPoHits.length ? '有 ' + gongPoHits.map((p) => palaceLabel(p.palace) + '·' + p.door).join('、') : '未见') + '。五行生克按通行口径（木克土、土克水、水克火、火克金、金克木）。');
  sections.push({ id: 'men_po', title: '门迫', items: menPoItems });
  notes.push('门迫：门克宫为门迫，宫克门为宫迫（门受制），本层只把门迫计入；五行生克按通行口径（木克土、土克水、水克火、火克金、金克木）。');
  highlights.push('门迫：' + (menPoHits.length ? menPoHits.map((p) => p.door + '迫' + palaceLabel(p.palace)).join('、') : '未见') + '。');

  // ---------- 六仪击刑 ----------
  const jiXingHits = [];
  for (const p of outer) {
    if (JI_XING[p.heaven_stem] && JI_XING[p.heaven_stem].palace === p.palace) jiXingHits.push(p);
  }
  const jiXingItems = [];
  if (jiXingHits.length) {
    for (const p of jiXingHits) {
      jiXingItems.push('六仪击刑｜' + palaceLabel(p.palace) + '：天盘' + p.heaven_stem + '落' + palaceLabel(p.palace) + '（' + JI_XING[p.heaven_stem].desc + '）；象意上主该宫所主之事易有刑伤、冲突或自我掣肘，须合参。');
    }
  } else {
    jiXingItems.push('未见六仪击刑：本盘八宫天盘六仪均未落入所刑之宫。');
  }
  jiXingItems.push('口径：六仪击刑取甲子戊→震三（子卯刑）、甲戌己→坤二（戌未刑）、甲申庚→艮八（申寅刑）、甲午辛→离九（午午自刑）、甲辰壬→巽四（辰辰自刑）、甲寅癸→巽四（寅巳刑）；只取天盘六仪，中五与天禽寄干不论。');
  sections.push({ id: 'ji_xing', title: '六仪击刑', items: jiXingItems });
  notes.push('六仪击刑：甲子戊→震三（子卯刑）、甲戌己→坤二（戌未刑）、甲申庚→艮八（申寅刑）、甲午辛→离九（午午自刑）、甲辰壬→巽四（辰辰自刑）、甲寅癸→巽四（寅巳刑）；只取天盘六仪，中五与寄干不论。');
  highlights.push('六仪击刑：' + (jiXingHits.length ? jiXingHits.map((p) => p.heaven_stem + '刑' + palaceLabel(p.palace)).join('、') : '未见') + '。');

  // ---------- 入墓 ----------
  const ruMuHits = [];
  for (const p of outer) {
    if (RU_MU[p.heaven_stem] && RU_MU[p.heaven_stem].palace === p.palace) ruMuHits.push(p);
  }
  const ruMuItems = [];
  if (ruMuHits.length) {
    for (const p of ruMuHits) {
      ruMuItems.push('入墓｜' + palaceLabel(p.palace) + '：天盘' + p.heaven_stem + '落' + palaceLabel(p.palace) + '（' + RU_MU[p.heaven_stem].desc + '）；象意上主该宫所主之事受困、收藏、力气难伸，须合参旺衰，不直接断吉凶。');
    }
  } else {
    ruMuItems.push('未见入墓：本盘八宫天盘干均未落入上述墓宫。');
  }
  const yiAtKun = outer.some((p) => p.palace === 2 && p.heaven_stem === '乙');
  if (yiAtKun) {
    ruMuItems.push('异说提示｜坤二宫：天盘乙奇落坤二宫。按十干墓库“宝鉴/本库三奇入墓”（乙→坤、丙→乾、丁→艮）口径，乙墓在坤；本层主表从通行四害入墓口诀（乙丙戊→乾），故不把乙落坤计入主命中，仅在此备参异说，不重复计数。');
  }
  ruMuItems.push('口径：主表取通行“四害入墓”（乙丙戊→乾、丁己庚→艮、辛壬→巽、癸→坤），只取天盘干；与十干墓库“宝鉴/本库三奇入墓”（乙→坤、丙→乾、丁→艮）相比仅乙奇有异，遇天盘乙落坤二宫时另附异说。中五不落入墓（寄宫不论）；入墓须合参旺衰，不直接断吉凶。');
  sections.push({ id: 'ru_mu', title: '入墓', items: ruMuItems });
  notes.push('入墓：主表取通行四害入墓口诀（乙丙戊→乾、丁己庚→艮、辛壬→巽、癸→坤），只取天盘干；与十干墓库“宝鉴/本库三奇入墓”（乙→坤、丙→乾、丁→艮）相比仅乙奇有异；遇天盘乙落坤二宫时另附异说，不重复计入主命中；中五与寄干不论。');
  highlights.push('入墓：' + (ruMuHits.length ? ruMuHits.map((p) => p.heaven_stem + '入墓' + palaceLabel(p.palace)).join('、') : '未见') + (yiAtKun ? '；另有乙落坤二宫之异说提示' : '') + '。');

  // ---------- 空亡 ----------
  const hourVoid = Array.isArray(board.void && board.void.hour) ? board.void.hour : [];
  const dayVoid = Array.isArray(board.void && board.void.day) ? board.void.day : [];
  const yearVoid = Array.isArray(board.void && board.void.year) ? board.void.year : [];
  const monthVoid = Array.isArray(board.void && board.void.month) ? board.void.month : [];
  const voidPalacesOf = (branches) => outer.filter((p) => branches.some((b) => PALACE[p.palace].branches.includes(b))).map((p) => p.palace);
  const hourPalaces = voidPalacesOf(hourVoid);
  const dayPalaces = voidPalacesOf(dayVoid);
  const yearPalaces = voidPalacesOf(yearVoid);
  const monthPalaces = voidPalacesOf(monthVoid);
  const kongItems = [];
  const hitPalaceSet = Array.from(new Set(hourPalaces.concat(dayPalaces))).sort((a, b) => a - b);
  if (hitPalaceSet.length) {
    for (const num of hitPalaceSet) {
      const isHour = hourPalaces.includes(num);
      const isDay = dayPalaces.includes(num);
      const labels = [];
      if (isHour) labels.push('时支旬空' + hourVoid.join('') + '落宫');
      if (isDay) labels.push('日支旬空' + dayVoid.join('') + '落宫');
      kongItems.push('空亡｜' + palaceLabel(num) + '：' + labels.join('；') + '；按“时支为主、日支为辅”论空。'
        + (num === 2 ? '中五寄坤二宫，坤宫空则寄宫同论。' : '')
        + '空亡象意主网罗、虚耗、事多落空或延迟，须合参用神旺衰与格局，不直接断吉凶。');
    }
  } else {
    kongItems.push('未见时/日空亡落宫：时支旬空（' + hourVoid.join('') + '）与日支旬空（' + dayVoid.join('') + '）未落入八宫；空亡只论八宫，中五寄坤二宫、随坤宫同论。');
  }
  const backup = '备参：年支旬空（' + yearVoid.join('') + '）落' + (yearPalaces.length ? yearPalaces.map(palaceLabel).join('、') : '八宫之外')
    + '；月支旬空（' + monthVoid.join('') + '）落' + (monthPalaces.length ? monthPalaces.map(palaceLabel).join('、') : '八宫之外') + '；年/月空不计入命中。';
  kongItems.push('口径：以时支旬空为主、日支旬空为辅，只列八宫；中五寄坤二宫，坤宫空则寄宫同论。' + backup);
  sections.push({ id: 'kong_wang', title: '空亡', items: kongItems });
  notes.push('空亡：时支旬空为主、日支旬空为辅，只列八宫；中五寄坤二宫，坤宫空则寄宫同论；年支/月支旬空只在备参中列出，不计入空亡命中。');
  highlights.push('空亡：时支旬空（' + hourVoid.join('') + '）落' + (hourPalaces.length ? hourPalaces.map(palaceLabel).join('、') : '八宫之外')
    + '；日支旬空（' + dayVoid.join('') + '）落' + (dayPalaces.length ? dayPalaces.map(palaceLabel).join('、') : '八宫之外') + '。');

  // ---------- 旺相休囚 ----------
  const wangItems = [];
  wangItems.push('总则：以月支定月令（寅卯木、巳午火、申酉金、亥子水、辰戌丑未土），当令者旺、我生者相、生我者休、克我者囚、我克者死。本盘月令为「' + monthBranch + '」，' + season.text + '（' + season.el + '旺，' + SHENG[season.el] + '相，' + (Object.keys(KE).find((k) => SHENG[k] === season.el) || '—') + '休，' + (Object.keys(KE).find((k) => KE[k] === season.el) || '—') + '囚，' + KE[season.el] + '死）。');
  for (let num = 1; num <= 9; num++) {
    const p = byNum(num);
    if (!p) continue;
    const parts = [];
    const starEl = STAR_EL[p.star] || '土';
    parts.push(p.star + '（' + starEl + '）→ ' + stateOf(starEl, season.el));
    if (p.door && DOOR_EL[p.door]) {
      const dEl = DOOR_EL[p.door];
      parts.push(p.door + '（' + dEl + '）→ ' + stateOf(dEl, season.el));
    }
    const hEl = STEM_EL[p.heaven_stem] || '土';
    parts.push('天盘' + p.heaven_stem + '（' + hEl + '）→ ' + stateOf(hEl, season.el));
    if (p.earth_stem && p.earth_stem !== p.heaven_stem) {
      const eEl = STEM_EL[p.earth_stem] || '土';
      parts.push('地盘' + p.earth_stem + '（' + eEl + '）→ ' + stateOf(eEl, season.el));
    }
    wangItems.push(palaceLabel(num) + (num === 5 ? '（寄坤二宫）' : '') + '：' + parts.join('；') + '。');
  }
  wangItems.push('口径：按月的五行生克给出各宫星、门、奇仪（天盘干、地盘干）的旺相休囚死；九星另有烟波/法窍/统宗/三元经等门派异说，本层不采用，统一按五行取旺相休囚死。中五宫无门，天禽本宫星按土论；天禽寄干不重复列。');
  sections.push({ id: 'wang_shuai', title: '旺相休囚', items: wangItems });
  notes.push('旺相休囚：以月支五行定月令（寅卯木、巳午火、申酉金、亥子水、辰戌丑未土），按“当令者旺、我生者相、生我者休、克我者囚、我克者死”逐宫给出星、门、天盘干、地盘干的旺相休囚死；九星另有烟波/法窍/统宗/三元经等门派异说，本层不采用，统一按五行取旺相休囚死。');
  highlights.push('月令：' + monthBranch + '（' + season.text + '），' + season.el + '旺、' + SHENG[season.el] + '相。');

  // ---------- 用神 ----------
  const cls = classifyQuestion(ctx.question);
  const rules = YONG_RULES[cls.category] || YONG_RULES.general;
  const yongItems = [];
  yongItems.push('取用类别：' + cls.label + '（' + cls.category + '）。' + cls.basis + '。question 原文不回显、不写入盘面。');
  for (const rule of rules) yongItems.push(yongShenItem(board, rule, season, monthBranch));
  yongItems.push('口径：按 question 关键词匹配主题（优先级：财物/报酬＞竞争/对手＞表达/临场＞组织/通知/合同/流程材料＞目标/事项/机会；无 question 按通用取用；有 question 但未命中专项关键词时亦按通用取用）；用神落宫以天盘干、八门、八神位置为准（日干/时干为甲时按旬首所隐六仪定位），值符取值符星落宫，中五寄坤二宫；空亡、击刑、入墓、门迫、旺衰均为落宫状态，只作象意参考，不构成吉凶评分或结果预测。本取用为常见简化体系，未覆盖年命、主客、多取用等全部门派方法。');
  sections.push({ id: 'yong_shen', title: '按所问取用神', items: yongItems });
  notes.push('用神：按 question 关键词匹配主题（优先级：财物/报酬＞竞争/对手＞表达/临场＞组织/通知/合同/流程材料＞目标/事项/机会；无 question 按通用取用；有 question 但未命中专项关键词时亦按通用取用）；question 原文不回显、不写入盘面。用神取法为常见简化体系，未覆盖年命、主客、多取用等全部门派方法。');
  const firstRule = rules[0];
  const firstLoc = locateYongShen(board, firstRule);
  let firstBrief = '';
  if (firstLoc) {
    const p = byNum(firstLoc.palace);
    const effective = p.palace === 5 ? 2 : p.palace;
    firstBrief = (firstRule.label || firstRule.symbol || '用神') + '落' + (p.palace === 5 ? '中五宫（寄坤二宫）' : palaceLabel(effective));
  }
  highlights.push('用神：按「' + cls.label + '」取 ' + rules.map((r) => r.label || r.symbol).join('、')
    + (firstBrief ? '；首取' + firstBrief : '') + '。');

  // 整体提示
  const disclaimer = '本盘为本地确定性规则生成的传统文化象意参考，不构成结果、收益、健康、法律、投资等现实决策依据，不预测结果、不给概率或分数；请以实际信息与专业意见为准。';
  notes.push('整体限制：' + disclaimer);
  highlights.push('提示：' + disclaimer);

  return {
    version: PRO_VERSION,
    title: '奇门遁甲专业盘解',
    school: methodLabel + ' · 时家转盘 · 十干克应/门迫/击刑/入墓/空亡/旺衰/用神',
    sections,
    highlights,
    notes,
    disclaimer,
  };
}

module.exports = {
  PRO_VERSION,
  buildQimenProfessional,
  classifyQuestion,
  maoShanJu,
  normalizeMethod,
  YONG_RULES,
  PALACE,
  DOOR_EL,
  STAR_EL,
  STEM_EL,
  JI_XING,
  RU_MU,
  SAN_QI_DE_SHI,
};
