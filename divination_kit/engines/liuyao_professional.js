'use strict';

/**
 * liuyao_professional.js —— 六爻「专业盘解」确定性扩展（task-94）
 * ---------------------------------------------------------------------------
 * 只读取 oracle_liuyao.js 已生成的 chart（vendor/liuyao 排盘结果），不联网、不读
 * 文件、不用随机数、不修改 chart/analysis/rule_tags。输入问题只用于把日常事务类问法
 * 映射为六亲用神，不回显、不改写问题原文。
 *
 * 统一输出（board.professional）：
 *   { version, title, school, sections:[{id,title,items,kind}], highlights, notes,
 *     disclaimer, useSpirit, spiritRelations, candidates, dynamics, hexagramHint }
 *
 * 文本只作传统规则的机械提示，每个结论都带「非命结论」边界，不给分数/概率/结果承诺。
 */

const PROFESSIONAL_VERSION = '1.0.0';
const PROFESSIONAL_SCHEMA_VERSION = '1.0.0';
const PROFESSIONAL_TITLE = '六爻专业盘解';
const PROFESSIONAL_SCHOOL = '京房八宫纳甲（传统六爻规则，本地确定性推导）';

const HARD = '〔规则机械推导，口径明确；非命结论〕';
const SOFT = '〔规则机械推导，口径有流派差异；非命结论〕';
const BOUNDARY = '〔规则边界说明，机械推导；非命结论〕';
const HL = '〔规则推导；非命结论〕';

const WUXING = Object.freeze(['木', '火', '土', '金', '水']);
const SHENG = Object.freeze({ 木: '火', 火: '土', 土: '金', 金: '水', 水: '木' });
const KE = Object.freeze({ 木: '土', 土: '水', 水: '火', 火: '金', 金: '木' });
const CHONG = Object.freeze({
  子: '午', 午: '子', 丑: '未', 未: '丑', 寅: '申', 申: '寅',
  卯: '酉', 酉: '卯', 辰: '戌', 戌: '辰', 巳: '亥', 亥: '巳',
});
const STRENGTH = Object.freeze({ 旺: 3, 相: 2, 休: 1, 囚: 0, 死: 0 });

const POSITION_NAMES = Object.freeze(['', '初爻', '二爻', '三爻', '四爻', '五爻', '上爻']);
const POSITION_HINTS = Object.freeze({
  1: '初爻动：事情处于起步、基层或开端，变化多先落在方向与行动上。',
  2: '二爻动：内部执行、事务落实或合作面起变化，多与具体执行细节有关。',
  3: '三爻动：内卦之末，过程推进到转折点，注意内外衔接与节奏。',
  4: '四爻动：外卦之初，外部环境、对接环节或门面展示易有变化。',
  5: '五爻动：君位、主导位或核心条件动，关注负责人、决策与关键门槛。',
  6: '上爻动：事情收尾或远层变化，关注结果、后续安排与退场节奏。',
});

const TRIGRAM_INFO = Object.freeze({
  乾: { name: '乾', nature: '天', element: '金', image: '刚健、主动、开创' },
  坤: { name: '坤', nature: '地', element: '土', image: '承载、包容、稳守' },
  震: { name: '震', nature: '雷', element: '木', image: '发动、惊醒、行动' },
  巽: { name: '巽', nature: '风', element: '木', image: '渗透、渐进、传达' },
  坎: { name: '坎', nature: '水', element: '水', image: '险阻、流动、智慧' },
  离: { name: '离', nature: '火', element: '火', image: '光明、展示、依附' },
  艮: { name: '艮', nature: '山', element: '土', image: '停止、边界、积累' },
  兑: { name: '兑', nature: '泽', element: '金', image: '沟通、喜悦、表达' },
});

const DARK_MOVE_MONTH_STATES = Object.freeze(['旺', '相']);

const SANHE_GROUPS = Object.freeze([
  { element: '水', branches: ['申', '子', '辰'], center: '子' },
  { element: '木', branches: ['亥', '卯', '未'], center: '卯' },
  { element: '火', branches: ['寅', '午', '戌'], center: '午' },
  { element: '金', branches: ['巳', '酉', '丑'], center: '酉' },
]);

// 固定优先级；同一问题命中多个类别时取数组中更靠前的一类为主用神。
const QUESTION_CATEGORIES = Object.freeze([
  {
    id: 'finance',
    label: '财物/报酬/预算',
    liuqin: '妻财',
    keywords: ['财物', '财务', '财产', '资金', '报酬', '收益', '奖金', '收入', '预算', '费用', '成本', '报价', '款项', '利润', '支出', '开销', '花费', '进账', '回报', '利息', '红包', '账目', '金额', '钱财'],
    rule: '财物、报酬、预算、费用与收益取妻财（我克者为妻财，主财物、资源与可支配成果）。',
  },
  {
    id: 'document',
    label: '文书/通知/合同/流程/表现',
    liuqin: '父母',
    keywords: ['通知', '合同', '协议', '文书', '材料', '证书', '证明', '申请', '审批', '流程', '进展', '反馈', '回复', '结果', '表现', '报告', '文件', '手续', '记录', '公告', '批复'],
    rule: '通知、合同、协议、文书、流程材料及表现取父母（生我者为父母，主文书、证明、表达与承载）。',
  },
  {
    id: 'competition',
    label: '竞争/同行/同类',
    liuqin: '兄弟',
    keywords: ['竞争', '对手', '同行', '竞争者', '比拼', '比较', '排名', '同类', '竞品', 'pk'],
    rule: '竞争、对手、同行与同类比较取兄弟（同我者为兄弟，主同类、竞争与分夺）。',
  },
  {
    id: 'learning',
    label: '学习/培训/表达',
    liuqin: '父母',
    keywords: ['培训', '学习', '课程', '考试', '备考', '复习', '练习', '进修', '读书', '表达', '演讲', '沟通', '能力', '技能', '知识'],
    rule: '学习、培训、考试、表达与沟通取父母（主知识、文书与表达载体）；本版不以子孙为用，若要问发挥状态、才艺或身心状态，应另取用神。',
  },
  {
    id: 'matter',
    label: '目标/事项/考核/机会',
    liuqin: '官鬼',
    keywords: ['目标', '任务', '事项', '项目', '合作', '考核', '约束', '机会', '决策', '计划', '安排', '推进', '规则', '制度', '要求', '门槛'],
    rule: '目标、事项、项目、合作、考核、机会与外部约束取官鬼（克我者为官鬼，主目标、管束与考核）。',
  },
  {
    id: 'organization',
    label: '组织/平台/团队',
    liuqin: '父母',
    keywords: ['公司', '企业', '单位', '团队', '平台', '组织', '机构', '部门', '业务线'],
    rule: '组织、平台与团队实体取父母（主承载、契约与组织文书）；若具体问目标或事项本身，仍以官鬼为主。',
  },
]);

const CATEGORY_PRIORITY_TEXT = '财物/报酬/预算 → 文书/通知/合同/流程/表现 → 竞争/同行/同类 → 学习/培训/表达 → 目标/事项/考核/机会 → 组织/平台/团队';
const DEFAULT_USE_RULE = '问题为空或未命中细分关键词时，按通用默认口径取官鬼为用（主目标、事项、规则与外部约束）。';
const ROLE_USE_MEANING = Object.freeze({
  兄弟: '主同类、竞争、同行、协作与分夺。',
  父母: '主文书、通知、合同、学习、表达、证明与承载。',
  子孙: '主发挥、输出、解忧与生财之源；本版未把它作为主用神类别。',
  妻财: '主财物、报酬、资源、成果与可支配收益。',
  官鬼: '主目标、事项、考核、管束、机会与外部约束。',
});
const LIUQIN_RELATION = Object.freeze({
  兄弟: '同我者为兄弟',
  父母: '生我者为父母',
  子孙: '我生者为子孙',
  妻财: '我克者为妻财',
  官鬼: '克我者为官鬼',
});

const CANDIDATE_RANK_RULE = '排序顺序：不月破 → 不旬空 → 本卦优先于变卦化出 → 持世 → 临应 → 动爻（含暗动）→ 月令旺相 → 日辰生扶 → 爻位自下而上。';

function posName(position) {
  return POSITION_NAMES[position] || ('第' + position + '爻');
}

function finish(text, suffix) {
  return text + (suffix || HARD);
}

function classifyQuestion(question) {
  const raw = typeof question === 'string' ? question.trim() : '';
  const norm = raw.toLowerCase();
  if (!raw) {
    return {
      question_status: 'empty',
      is_fallback: true,
      fallback_reason: 'empty',
      category: 'general',
      category_label: '通用默认',
      liuqin: '官鬼',
      matched_keywords: [],
      matched_categories: [],
      rule: DEFAULT_USE_RULE,
      basis: '问题为空或仅空白字符；按固定回退规则取官鬼为用。',
      fallback_text: '旧记录未填写，按通用默认口径取官鬼为用',
      uncertainty: '未提供问题背景，无法核实用神是否切题；这是规则回退，不是对现实问题的判断。',
    };
  }
  const matched = [];
  for (const cat of QUESTION_CATEGORIES) {
    const hit = cat.keywords.filter((k) => norm.includes(k.toLowerCase()));
    if (hit.length) {
      matched.push({ id: cat.id, label: cat.label, liuqin: cat.liuqin, matched_keywords: hit, rule: cat.rule });
    }
  }
  if (!matched.length) {
    return {
      question_status: 'unmatched',
      is_fallback: true,
      fallback_reason: 'unmatched',
      category: 'general',
      category_label: '通用默认',
      liuqin: '官鬼',
      matched_keywords: [],
      matched_categories: [],
      rule: DEFAULT_USE_RULE,
      basis: '问题文本未命中任何通用用神关键词；按固定回退规则取官鬼为用。',
      fallback_text: '问题未命中通用用神关键词，按通用默认口径取官鬼为用',
      uncertainty: '关键词未覆盖该问法，用神可能不贴合原意；这是规则回退，不是对现实问题的判断。',
    };
  }
  const primary = matched[0];
  const allKeywords = [];
  for (const cat of matched) {
    for (const k of cat.matched_keywords) {
      if (!allKeywords.includes(k)) allKeywords.push(k);
    }
  }
  const others = matched.slice(1).map((c) => '「' + c.label + '」→' + c.liuqin);
  return {
    question_status: 'matched',
    is_fallback: false,
    fallback_reason: null,
    category: primary.id,
    category_label: primary.label,
    liuqin: primary.liuqin,
    matched_keywords: allKeywords,
    matched_categories: matched.map((c) => ({
      id: c.id, label: c.label, liuqin: c.liuqin, matched_keywords: c.matched_keywords.slice(),
    })),
    rule: primary.rule,
    basis: '命中关键词「' + primary.matched_keywords.join('、') + '」；按固定优先级（' + CATEGORY_PRIORITY_TEXT + '）取「' + primary.label + '」→ ' + primary.liuqin + '为用。'
      + (others.length ? '同时命中' + others.join('、') + '，因优先级靠后未取为主用神。' : ''),
    fallback_text: '',
    uncertainty: '用神由关键词与固定优先级映射，属常见生活与事务语境下的程序化取用；同一问题在不同流派或语境中可能取不同用神，请结合实际所问核对。',
  };
}

function liuqinElement(palaceElement, liuqin) {
  if (liuqin === '兄弟') return palaceElement;
  if (liuqin === '父母') return WUXING.find((e) => SHENG[e] === palaceElement) || null;
  if (liuqin === '子孙') return SHENG[palaceElement] || null;
  if (liuqin === '官鬼') return WUXING.find((e) => KE[e] === palaceElement) || null;
  if (liuqin === '妻财') return KE[palaceElement] || null;
  return null;
}

function roleElements(useElement) {
  const yuan = WUXING.find((e) => SHENG[e] === useElement);
  const ji = WUXING.find((e) => KE[e] === useElement);
  const chou = WUXING.find((e) => KE[e] === yuan);
  const xian = WUXING.find((e) => ![useElement, yuan, ji, chou].includes(e));
  return [
    { role: 'yuan', label: '原神', element: yuan, relation: '生用神', why: '生用神者为原神，是用神之助力/来源。' },
    { role: 'ji', label: '忌神', element: ji, relation: '克用神', why: '克用神者为忌神。' },
    { role: 'chou', label: '仇神', element: chou, relation: '克原神', why: '克原神、生忌神者为仇神。' },
    { role: 'xian', label: '闲神', element: xian, relation: '其余五行', why: '不属用神、原神、忌神、仇神的其余五行为闲神（此口径下为用神所生之泄神）。' },
  ];
}

function isDarkMoveCandidate(line, chart, darkStates) {
  const states = darkStates || DARK_MOVE_MONTH_STATES;
  return !!(line && !line.moving && line.flags && line.flags.dayClash
    && !line.flags.monthBreak && !line.flags.void && states.includes(line.monthState));
}

function darkNonReasons(line, darkStates) {
  const states = darkStates || DARK_MOVE_MONTH_STATES;
  if (!line || line.moving || !line.flags || !line.flags.dayClash || isDarkMoveCandidate(line, null, states)) return [];
  const reasons = [];
  if (line.flags.monthBreak) reasons.push('月破');
  if (line.flags.void) reasons.push('旬空');
  if (!states.includes(line.monthState)) reasons.push('月令' + line.monthState + '（休囚死）');
  if (!reasons.length) reasons.push('不满足暗动条件');
  return reasons;
}

function makeRef(line, source, chart, darkStates) {
  const isPrimary = source === 'primary';
  const isMoving = isPrimary ? !!line.moving : true;
  const dark = isPrimary && isDarkMoveCandidate(line, chart, darkStates);
  let movingLabel = '静爻';
  if (!isPrimary) movingLabel = '变卦化出';
  else if (line.moving) movingLabel = '动爻';
  else if (dark) movingLabel = '暗动（旺相静爻逢日冲）';
  else if (line.flags && line.flags.dayClash) movingLabel = '静爻逢日冲';
  return {
    source,
    source_label: isPrimary ? '本卦' : '变卦化出',
    position: line.position,
    position_name: posName(line.position),
    liuqin: line.liuqin,
    gan: line.gan || '',
    zhi: line.zhi,
    ganzhi: line.ganzhi || ((line.gan || '') + line.zhi),
    wuxing: line.wuxing,
    is_moving: isMoving,
    is_dark_move: dark,
    moving_label: movingLabel,
    is_shi: isPrimary && line.shiYing === '世',
    is_ying: isPrimary && line.shiYing === '应',
    is_void: !!(line.flags && line.flags.void),
    is_month_break: !!(line.flags && line.flags.monthBreak),
    is_day_clash: !!(line.flags && line.flags.dayClash),
    is_day_value: !!(line.flags && line.flags.dayValue),
    is_day_combine: !!(line.flags && line.flags.dayCombine),
    month_state: line.monthState || '',
    month_relation: line.monthRelationLabel || '',
    month_relation_code: line.monthRelation || '',
    day_relation: line.dayRelationLabel || '',
    day_relation_code: line.dayRelation || '',
  };
}

function shiYingText(ref) {
  if (ref.is_shi) return '，持世';
  if (ref.is_ying) return '，临应';
  return '';
}

function flagsText(ref) {
  const parts = [];
  parts.push(ref.is_month_break ? '月破' : '不月破');
  parts.push(ref.is_void ? '旬空' : '不旬空');
  if (ref.is_day_clash) parts.push('日冲');
  if (ref.is_dark_move) parts.push('暗动');
  parts.push('月令' + ref.month_state);
  if (ref.day_relation) parts.push(ref.day_relation);
  return parts.join('、');
}

function describeRef(ref) {
  return ref.source_label + ref.position_name + ref.liuqin + ref.ganzhi + ref.wuxing
    + '（' + ref.moving_label + shiYingText(ref) + '）';
}

function describeRefState(ref) {
  return describeRef(ref) + '（' + flagsText(ref) + '）';
}

function dayBasis(ref) {
  const arr = [];
  if (ref.is_day_value) arr.push('临日辰');
  if (ref.is_day_combine) arr.push('日合');
  if (ref.is_day_clash) arr.push('日冲');
  const code = ref.day_relation_code;
  const map = {
    dayGeneratesLine: '日生', same: '日扶', dayControlsLine: '日克',
    lineGeneratesDay: '日泄', lineControlsDay: '日耗',
  };
  const label = map[code];
  if (label) {
    const skip = (ref.is_day_value && code === 'same') || (ref.is_day_clash && code === 'same');
    if (!skip) arr.push(label);
  }
  if (!arr.length) arr.push(ref.day_relation || '日辰无生扶');
  return arr;
}

function dayScore(ref) {
  let s = 0;
  const code = ref.day_relation_code;
  if (ref.is_day_value) s += 2;
  if (ref.is_day_clash) s -= 1;
  if (code === 'dayGeneratesLine') s += 2;
  else if (code === 'same') s += 1;
  else if (code === 'dayControlsLine') s -= 1;
  if (ref.is_day_combine) s += 1;
  return s;
}

function rankInfo(ref) {
  const notBreak = !ref.is_month_break;
  const notVoid = !ref.is_void;
  const sourceFirst = ref.source === 'primary';
  const shiRank = ref.is_shi ? 2 : (ref.is_ying ? 1 : 0);
  const active = ref.is_moving || ref.is_dark_move;
  const priority = [
    notBreak ? 1 : 0,
    notVoid ? 1 : 0,
    sourceFirst ? 1 : 0,
    shiRank,
    active ? 1 : 0,
    STRENGTH[ref.month_state] || 0,
    dayScore(ref),
    6 - ref.position,
  ];
  const hits = [];
  hits.push(notBreak ? '不月破' : '月破');
  hits.push(notVoid ? '不旬空' : '旬空');
  hits.push(sourceFirst ? '本卦用神' : '变卦化出');
  if (ref.is_shi) hits.push('持世');
  else if (ref.is_ying) hits.push('临应');
  if (active) hits.push(ref.is_dark_move ? '暗动（按动意计）' : '动爻');
  hits.push('月令' + ref.month_state);
  hits.push.apply(hits, dayBasis(ref));
  return { priority, hits };
}

function makeHidden(h, chart) {
  const voidZhi = (chart.meta && chart.meta.xunKong) || [];
  const isVoid = voidZhi.includes(h.zhi);
  const under = h.under || {};
  const basis = '伏神' + posName(h.position) + h.liuqin + (h.ganzhi || (h.gan || '') + h.zhi) + h.wuxing
    + '，伏于' + posName(under.position) + under.liuqin + (under.ganzhi || (under.gan || '') + under.zhi) + under.wuxing
    + '之下；伏神关系「' + (h.relationLabel || '') + '」' + (isVoid ? '；伏神逢旬空' : '');
  return {
    liuqin: h.liuqin,
    position: h.position,
    position_name: posName(h.position),
    zhi: h.zhi,
    gan: h.gan || '',
    ganzhi: h.ganzhi || ((h.gan || '') + h.zhi),
    wuxing: h.wuxing,
    is_void: isVoid,
    pure_hexagram: h.pureHexagram || '',
    under: {
      position: under.position,
      position_name: posName(under.position),
      liuqin: under.liuqin,
      gan: under.gan || '',
      zhi: under.zhi,
      ganzhi: under.ganzhi || ((under.gan || '') + under.zhi),
      wuxing: under.wuxing,
    },
    relation: h.relation || '',
    relation_label: h.relationLabel || '',
    basis,
  };
}

function hiddenDesc(h) {
  return '伏神' + h.position_name + h.liuqin + h.ganzhi + h.wuxing + '（伏于' + h.under.position_name
    + h.under.liuqin + h.under.ganzhi + h.under.wuxing + '之下，' + h.relation_label
    + (h.is_void ? '，旬空' : '') + '）';
}

function buildProfessional(chart, question, options) {
  const opts = options && typeof options === 'object' ? options : {};
  const darkStates = Array.isArray(opts.darkMoveMonthStates) && opts.darkMoveMonthStates.length
    ? opts.darkMoveMonthStates.slice()
    : DARK_MOVE_MONTH_STATES.slice();
  const meta = chart.meta || {};
  const primary = chart.primary;
  const changed = chart.changed || null;

  const q = classifyQuestion(question);
  const useElement = liuqinElement(primary.palaceElement, q.liuqin);
  const primaryRefs = primary.lines.map((line) => makeRef(line, 'primary', chart, darkStates));
  const changedRaw = changed ? changed.lines.filter((line) => line.fromMoving) : [];
  const changedRefs = changedRaw.map((line) => makeRef(line, 'changed', chart, darkStates));
  const allRefs = primaryRefs.concat(changedRefs);
  const hiddenAll = (primary.hidden || []).map((h) => makeHidden(h, chart));
  const hiddenUse = hiddenAll.filter((h) => h.liuqin === q.liuqin);
  const nullValue = null;

  // ------------------------------------------------------------------ 用神候选
  const useRefs = allRefs.filter((r) => r.liuqin === q.liuqin);
  const ranked = useRefs.map((ref) => {
    const info = rankInfo(ref);
    return { ref, priority: info.priority, hits: info.hits };
  });
  ranked.sort((a, b) => {
    for (let i = 0; i < a.priority.length; i += 1) {
      if (a.priority[i] !== b.priority[i]) return b.priority[i] - a.priority[i];
    }
    return 0;
  });
  const candidates = ranked.map((item, i) => {
    const ref = item.ref;
    return {
      rank: i + 1,
      rank_label: i === 0 ? '首选' : '备选',
      selected: i === 0,
      source: ref.source,
      source_label: ref.source_label,
      position: ref.position,
      position_name: ref.position_name,
      liuqin: ref.liuqin,
      gan: ref.gan,
      zhi: ref.zhi,
      ganzhi: ref.ganzhi,
      wuxing: ref.wuxing,
      is_moving: ref.is_moving,
      is_dark_move: ref.is_dark_move,
      moving_label: ref.moving_label,
      is_shi: ref.is_shi,
      is_ying: ref.is_ying,
      is_void: ref.is_void,
      is_month_break: ref.is_month_break,
      is_day_clash: ref.is_day_clash,
      month_state: ref.month_state,
      day_relation: ref.day_relation,
      rank_basis: item.hits.slice(),
      basis: item.hits.join('、'),
      note: ref.source === 'changed'
        ? '系本卦同位动爻所变，作为化出参考；不另起一爻。'
        : '本卦明爻。',
    };
  });
  const primaryCount = candidates.filter((c) => c.source === 'primary').length;
  const changedCount = candidates.filter((c) => c.source === 'changed').length;
  const candidateStatus = candidates.length === 0 ? 'none' : (candidates.length === 1 ? 'single' : 'multiple');

  // ------------------------------------------------------------------ 原神/忌神/仇神/闲神
  const roleDefs = roleElements(useElement);
  const roles = roleDefs.map((def) => {
    const refs = allRefs.filter((r) => r.wuxing === def.element);
    const hiddenRole = hiddenAll.filter((h) => h.wuxing === def.element);
    const status = refs.length === 0 ? 'missing' : (refs.length === 1 ? 'single' : 'multiple');
    const statusLabel = status === 'missing' ? '不现（缺）' : (status === 'single' ? '单现' : '多见');
    let basis;
    if (refs.length) {
      basis = def.label + '（' + def.element + '，' + def.relation + '）：' + statusLabel + '，共' + refs.length + '处。'
        + refs.map(describeRefState).join('；') + '。';
      if (hiddenRole.length) {
        basis += '伏神中另有' + hiddenRole.map((h) => hiddenDesc(h)).join('、') + '，属伏藏、未计入明爻。';
      } else {
        basis += '伏神中未见' + def.element + '爻。';
      }
    } else {
      basis = def.label + '（' + def.element + '，' + def.relation + '）：不现（缺），共0处。'
        + '本卦六爻与变卦动爻化出中均未见' + def.element + '爻；'
        + (hiddenRole.length
          ? '伏神中有' + hiddenRole.map((h) => hiddenDesc(h)).join('、') + '，但伏藏未透，不计入明爻。'
          : '伏神中亦无' + def.element + '爻。');
    }
    return {
      role: def.role,
      label: def.label,
      element: def.element,
      relation_to_use: def.relation,
      why: def.why,
      lines: refs,
      count: refs.length,
      status,
      status_label: statusLabel,
      hidden: hiddenRole,
      hidden_count: hiddenRole.length,
      basis,
      uncertainty: '角色只按用神五行做生克归类，是机械标签，不对应现实中的具体人物、机构或事件，也不单独判断吉凶；明爻不现（缺）不等于该因素在现实中不存在，伏神是否可用需结合所问与流派另核。',
    };
  });

  // ------------------------------------------------------------------ 暗动
  const darkCandidates = [];
  const darkNot = [];
  primary.lines.forEach((line, i) => {
    if (!line.flags || !line.flags.dayClash || line.moving) return;
    const ref = primaryRefs[i];
    if (isDarkMoveCandidate(line, chart, darkStates)) {
      darkCandidates.push(Object.assign({}, ref, {
        reasons: [],
        basis: '静爻、非月破、不旬空、月令' + line.monthState + '（旺/相）、日辰' + meta.dayBranch + '冲' + line.zhi
          + '；按本版口径取暗动（有动意而未见明动）。',
      }));
    } else {
      const reasons = darkNonReasons(line, darkStates);
      darkNot.push(Object.assign({}, ref, {
        reasons,
        basis: '静爻逢日冲；' + reasons.join('、') + '；按本版口径不取暗动。',
      }));
    }
  });
  const darkMove = {
    rule: '仅取本卦静爻；要求非月破、不旬空、月令为旺或相，且被日辰地支所冲。月破、休囚死或旬空之静爻逢日冲，按日破/空冲/弱冲提示，不轻断为暗动。',
    candidates: darkCandidates,
    not_dark: darkNot,
    count: darkCandidates.length,
  };

  // ------------------------------------------------------------------ 反吟 / 伏吟
  const transformDesc = (line) => {
    const ch = line.change;
    return posName(line.position) + line.liuqin + line.ganzhi + line.wuxing + '动化'
      + ch.liuqin + ch.ganzhi + ch.wuxing;
  };
  const lineFan = primary.lines
    .filter((l) => l.moving && l.change && CHONG[l.zhi] === l.change.zhi)
    .map((l) => ({
      position: l.position,
      position_name: posName(l.position),
      from: { liuqin: l.liuqin, zhi: l.zhi, ganzhi: l.ganzhi, wuxing: l.wuxing },
      to: { liuqin: l.change.liuqin, zhi: l.change.zhi, ganzhi: l.change.ganzhi, wuxing: l.change.wuxing },
      description: transformDesc(l),
      basis: '本卦动爻地支' + l.zhi + '与变出地支' + l.change.zhi + '六冲。',
    }));
  const lineFu = primary.lines
    .filter((l) => l.moving && l.change && l.zhi === l.change.zhi)
    .map((l) => ({
      position: l.position,
      position_name: posName(l.position),
      from: { liuqin: l.liuqin, zhi: l.zhi, ganzhi: l.ganzhi, wuxing: l.wuxing },
      to: { liuqin: l.change.liuqin, zhi: l.change.zhi, ganzhi: l.change.ganzhi, wuxing: l.change.wuxing },
      description: transformDesc(l),
      basis: '本卦动爻地支' + l.zhi + '与变出地支' + l.change.zhi + '同支。',
    }));
  const primaryBranches = primary.lines.map((l) => l.zhi);
  const changedBranches = changed ? changed.lines.map((l) => l.zhi) : [];
  const hexFanMatched = !!(changed && primaryBranches.every((z, i) => CHONG[z] === changedBranches[i]));
  const hexFuMatched = !!(changed && primaryBranches.every((z, i) => z === changedBranches[i]));
  const hexStructure = (matched, kind) => ({
    matched,
    primary_name: primary.name,
    changed_name: changed ? changed.name : null,
    primary_branches: primaryBranches.slice(),
    changed_branches: changedBranches.slice(),
    moving_positions: (primary.movingPositions || []).slice(),
    basis: changed
      ? (kind === 'fan'
        ? '六位本卦地支与变卦地支逐位六冲。'
        : '六位本卦地支与变卦地支逐位相同（包含未动之位，仅作提示）。')
      : '本卦无动爻，不变卦。',
  });
  const fanYin = {
    rule: '爻反吟＝本卦动爻地支与变出地支六冲；卦反吟＝六位本卦地支与变卦地支逐位六冲。只按纳甲地支相冲判定，不展开古典卦变反吟的全部流派说法。',
    line: lineFan,
    hexagram: hexStructure(hexFanMatched, 'fan'),
    matched: lineFan.length > 0 || hexFanMatched,
  };
  const fuYin = {
    rule: '爻伏吟＝本卦动爻地支与变出地支同支；卦伏吟＝六位本卦地支与变卦地支逐位相同。六位比较包含未动之位，仅作提示，不展开古典卦伏吟的全部流派说法。',
    line: lineFu,
    hexagram: hexStructure(hexFuMatched, 'fu'),
    matched: lineFu.length > 0 || hexFuMatched,
  };

  // ------------------------------------------------------------------ 三合
  const sanheGroups = SANHE_GROUPS.map((g) => {
    const present = allRefs.filter((r) => g.branches.includes(r.zhi));
    const presentBranches = g.branches.filter((b) => present.some((r) => r.zhi === b));
    const missing = g.branches.filter((b) => !presentBranches.includes(b));
    let status;
    if (presentBranches.length === 3) status = 'full';
    else if (presentBranches.length === 2 && presentBranches.includes(g.center)) status = 'half';
    else if (presentBranches.length === 0) status = 'none';
    else status = 'incomplete';
    let statusLabel;
    if (status === 'full') statusLabel = '三合成局（三支齐全）';
    else if (status === 'half') statusLabel = '半合（两支且含中神' + g.center + '，未成全局）';
    else if (status === 'incomplete') {
      statusLabel = presentBranches.length === 2
        ? '缺中神' + g.center + '，未成局（按破局提示；缺' + missing.join('、') + '）'
        : '缺' + missing.join('、') + '，未成局（按破局提示）';
    } else statusLabel = '三支皆缺，未成局（按破局提示；缺' + missing.join('、') + '）';
    const missingInDayMonth = missing.map((z) => {
      const sources = [];
      if (meta.monthBranch === z) sources.push('月建');
      if (meta.dayBranch === z) sources.push('日辰');
      return { zhi: z, sources };
    }).filter((x) => x.sources.length > 0);
    const dayMonthHint = missingInDayMonth.length
      ? '缺失支' + missingInDayMonth.map((x) => x.zhi + '（' + x.sources.join('、') + '）').join('、')
        + '见于月建/日辰，仅作条件提示；本版不据此补支成局。'
      : '';
    return {
      element: g.element,
      name: g.element + '局',
      branches: g.branches.slice(),
      center: g.center,
      present,
      present_branches: presentBranches,
      missing_branches: missing,
      status,
      status_label: statusLabel,
      complete: status === 'full',
      half: status === 'half',
      broken: status === 'incomplete' || status === 'none',
      missing_in_day_month: missingInDayMonth,
      day_month_hint: dayMonthHint,
    };
  });
  const sanhe = {
    rule: '只按真实存在的支核算：合并本卦六爻（含动、静爻）与变卦动爻化出之支；三支齐全为三合成局，两支且含中神为半合，缺支或两支无中神为未成局（按破局提示）。月建、日辰所见的缺失支只作条件提示，本版不据此补支成局；不把变卦静位复制支计入。',
    groups: sanheGroups,
    full: sanheGroups.filter((g) => g.status === 'full').map((g) => g.element),
    half: sanheGroups.filter((g) => g.status === 'half').map((g) => g.element),
    incomplete: sanheGroups.filter((g) => g.status === 'incomplete').map((g) => g.element),
    none: sanheGroups.filter((g) => g.status === 'none').map((g) => g.element),
  };

  // ------------------------------------------------------------------ 旬空 / 月破 / 日冲 / 动变
  const xunKong = meta.xunKong || [];
  const voidPrimary = primary.lines
    .map((line, i) => ({ line, ref: primaryRefs[i] }))
    .filter((x) => x.ref.is_void)
    .map((x) => Object.assign({}, x.ref, {
      basis: describeRef(x.ref) + '；支' + x.line.zhi + '落入旬空（' + (meta.xunName || '') + '空' + xunKong.join('、') + '）。',
    }));
  const voidChanged = changedRefs.filter((r) => r.is_void).map((r) => Object.assign({}, r, {
    basis: describeRef(r) + '；变出支' + r.zhi + '落入旬空（化空）。',
  }));
  const voidHidden = hiddenAll.filter((h) => h.is_void).map((h) => Object.assign({}, h));

  const monthBreakPrimary = primaryRefs.filter((r) => r.is_month_break).map((r) => Object.assign({}, r, {
    basis: describeRef(r) + '；支' + r.zhi + '被月建' + meta.monthBranch + '所冲（月破）。',
  }));
  const monthBreakChanged = changedRefs.filter((r) => r.is_month_break).map((r) => Object.assign({}, r, {
    basis: describeRef(r) + '；变出支' + r.zhi + '被月建' + meta.monthBranch + '所冲（化月破）。',
  }));
  const dayClashPrimary = primaryRefs.filter((r) => r.is_day_clash).map((r) => Object.assign({}, r, {
    basis: describeRef(r) + '；支' + r.zhi + '被日辰' + meta.dayBranch + '所冲（日冲，不等同暗动）。',
  }));
  const dayClashChanged = changedRefs.filter((r) => r.is_day_clash).map((r) => Object.assign({}, r, {
    basis: describeRef(r) + '；变出支' + r.zhi + '被日辰' + meta.dayBranch + '所冲（化出逢日冲）。',
  }));

  const changes = primary.lines
    .filter((line) => line.moving && line.change)
    .map((line) => {
      const ch = line.change;
      const changedRef = changedRefs.find((r) => r.position === line.position) || null;
      const huaKong = !!(ch.void || (changedRef && changedRef.is_void));
      const huaMonthBreak = !!(changedRef && changedRef.is_month_break);
      const relation = ch.relation || '';
      const flags = [];
      if (relation === 'huitouSheng') flags.push('回头生');
      if (relation === 'huitouKe') flags.push('回头克');
      if (relation === 'huaJin') flags.push('化进神');
      if (relation === 'huaTui') flags.push('化退神');
      if (relation === 'huaXie') flags.push('化泄');
      if (relation === 'huaHao') flags.push('化耗');
      if (relation === 'biHe') flags.push('化比和');
      if (huaKong) flags.push('化空');
      if (huaMonthBreak) flags.push('化月破');
      const basis = posName(line.position) + line.liuqin + line.ganzhi + line.wuxing + '动化'
        + ch.liuqin + ch.ganzhi + ch.wuxing + '，化变关系「' + (ch.relationLabel || '') + '」'
        + (huaKong ? '；变出支' + ch.zhi + '落入旬空（化空）' : '；变出支不空')
        + (huaMonthBreak ? '；变出支逢月破' : '') + '。';
      return {
        position: line.position,
        position_name: posName(line.position),
        from: { liuqin: line.liuqin, zhi: line.zhi, ganzhi: line.ganzhi, wuxing: line.wuxing },
        to: {
          liuqin: ch.liuqin, zhi: ch.zhi, ganzhi: ch.ganzhi, wuxing: ch.wuxing,
          is_void: huaKong, is_month_break: huaMonthBreak,
        },
        relation,
        relation_label: ch.relationLabel || '',
        flags,
        is_return_generate: relation === 'huitouSheng',
        is_return_control: relation === 'huitouKe',
        is_advance: relation === 'huaJin',
        is_retreat: relation === 'huaTui',
        is_hua_kong: ch.void === true || huaKong,
        is_hua_month_break: huaMonthBreak,
        basis,
      };
    });

  const voids = {
    xun_kong: xunKong.slice(),
    xun_name: meta.xunName || '',
    primary: voidPrimary,
    changed: voidChanged,
    hidden: voidHidden,
    has_any: voidPrimary.length + voidChanged.length + voidHidden.length > 0,
  };
  const monthBreak = { month_branch: meta.monthBranch || '', primary: monthBreakPrimary, changed: monthBreakChanged };
  const dayClash = { day_branch: meta.dayBranch || '', primary: dayClashPrimary, changed: dayClashChanged };

  const dynamics = {
    dark_move: darkMove,
    fan_yin: fanYin,
    fu_yin: fuYin,
    sanhe,
    voids,
    month_break: monthBreak,
    day_clash: dayClash,
    changes,
  };

  // ------------------------------------------------------------------ 卦象提示
  const lowerInfo = TRIGRAM_INFO[primary.lowerTrigram] || { name: primary.lowerTrigram, nature: '', element: '', image: '' };
  const upperInfo = TRIGRAM_INFO[primary.upperTrigram] || { name: primary.upperTrigram, nature: '', element: '', image: '' };
  const changedLower = changed ? (TRIGRAM_INFO[changed.lowerTrigram] || { name: changed.lowerTrigram, nature: '', element: '', image: '' }) : null;
  const changedUpper = changed ? (TRIGRAM_INFO[changed.upperTrigram] || { name: changed.upperTrigram, nature: '', element: '', image: '' }) : null;
  const relationFlags = primary.relations || {};
  const movingPositions = (primary.movingPositions || []).slice();
  const movingLinesHint = movingPositions.map((p) => {
    const line = primary.lines[p - 1];
    return {
      position: p,
      position_name: posName(p),
      yin_yang: line ? line.yinYang : '',
      liuqin: line ? line.liuqin : '',
      zhi: line ? line.zhi : '',
      hint: POSITION_HINTS[p] || '',
    };
  });
  const hexagramHint = {
    primary: {
      name: primary.name,
      upper: upperInfo,
      lower: lowerInfo,
      palace: primary.palace,
      palace_element: primary.palaceElement,
      stage: primary.stage,
      shi: primary.shi,
      ying: primary.ying,
      shi_position_name: posName(primary.shi),
      ying_position_name: posName(primary.ying),
      is_liu_chong: !!relationFlags.liuChong,
      is_liu_he: !!relationFlags.liuHe,
      moving_positions: movingPositions,
    },
    changed: changed ? {
      name: changed.name,
      upper: changedUpper,
      lower: changedLower,
      palace: changed.palace,
      palace_element: changed.palaceElement,
      stage: changed.stage,
    } : null,
    moving_lines: movingLinesHint,
    static_note: movingPositions.length === 0 ? '本卦六爻皆静，无动爻位置可提示。' : '',
    text_included: false,
    text_note: '本版不收录《周易》卦辞、爻辞原文：未取得可逐字核实的可靠文本来源，不做猜补或改写；仅提供卦名、上下卦八卦象意、宫位世应与动爻位置等确定信息提示。',
  };

  // ------------------------------------------------------------------ sections
  const sections = [];

  // 1 用神
  const useItems = [];
  if (q.is_fallback) {
    useItems.push(finish('问事分类：通用默认（回退：' + (q.fallback_reason === 'empty' ? '旧记录未填写' : '问题未命中通用用神关键词') + '）。', HARD));
  } else {
    useItems.push(finish('问事分类：' + q.category_label + '；命中关键词：' + q.matched_keywords.join('、') + '。', HARD));
  }
  useItems.push(finish('取用规则：' + q.rule, HARD));
  useItems.push(finish('用神落点：取「' + q.liuqin + '」为用神，五行属' + useElement + '；以本卦' + primary.palace + '宫五行「' + primary.palaceElement + '」为「我」，' + LIUQIN_RELATION[q.liuqin] + '。' + q.liuqin + ROLE_USE_MEANING[q.liuqin], HARD));
  useItems.push(finish('取用依据：' + q.basis, HARD));
  useItems.push(finish('不确定性与边界：' + q.uncertainty + ' 本区块只做用神定位，不判断事情成败。', SOFT));
  sections.push({ id: 'use-spirit', title: '用神取用（按问题动态）', kind: 'rule', items: useItems });

  // 2 原神 / 忌神 / 仇神 / 闲神
  const roleItems = [
    finish('角色口径：以用神五行「' + useElement + '」为中心——生用神者为原神，克用神者为忌神，克原神者为仇神，其余五行为闲神；只统计本卦六爻与变卦动爻化出之明爻，伏神另注、不计入明爻。', HARD),
  ];
  roles.forEach((role) => roleItems.push(finish(role.basis, HARD)));
  roleItems.push(finish('不确定性与边界：角色只按用神五行做生克归类，是机械标签，不对应现实中的具体人物、机构或事件，也不单独判断吉凶；明爻不现（缺）不等于该因素在现实中不存在，伏神是否可用需结合所问与流派另核。 本区块只做五行角色归类，不判断事情成败。', SOFT));
  sections.push({ id: 'spirit-relations', title: '原神 / 忌神 / 仇神 / 闲神', kind: 'rule', items: roleItems });

  // 3 候选
  const candidateItems = [
    finish('候选口径：只统计本卦六爻及变卦动爻化出之爻；变卦只取动爻所化（fromMoving），不重复统计静爻复制位，也不把伏神混入明爻候选。' + CANDIDATE_RANK_RULE, HARD),
  ];
  if (candidates.length === 0) {
    candidateItems.push(finish('用神不现：本卦六爻与变卦动爻化出中均无「' + q.liuqin + '」明爻；' + (hiddenUse.length ? '伏神中见「' + q.liuqin + '」，见下条伏神参考。' : '伏神记录中亦无「' + q.liuqin + '」。') + ' 用神不现只表示明爻缺口，不等于事情无望。', SOFT));
  } else if (candidates.length === 1) {
    candidateItems.push(finish('用神单现：共1处（本卦' + primaryCount + '处、变卦化出' + changedCount + '处）；首选为' + describeRef(candidates[0]) + '。', SOFT));
  } else {
    const first = candidates[0];
    const rest = candidates.slice(1).map((c) => describeRef(c) + '（第' + c.rank + '候选）').join('、');
    candidateItems.push(finish('用神多现：共' + candidates.length + '处（本卦' + primaryCount + '处、变卦化出' + changedCount + '处）；按本版排序规则首选' + describeRef(first) + '（' + first.basis + '）；备选：' + rest + '。', SOFT));
  }
  candidates.forEach((c) => {
    const label = c.rank_label + '（第' + c.rank + '候选）';
    candidateItems.push(finish(label + '：' + c.source_label + c.position_name + c.liuqin + c.ganzhi + c.wuxing + '，' + c.moving_label + shiYingText(c) + '；' + flagsText(c) + '。排序依据：' + c.basis + '。' + c.note, SOFT));
  });
  if (hiddenUse.length) {
    hiddenUse.forEach((h) => {
      candidateItems.push(finish('伏神参考：' + hiddenDesc(h) + '；' + h.basis + '。伏神只作伏藏参考，不单独参与明爻排序；伏神能否引出需结合所问与用神旺衰另核。', SOFT));
    });
  } else if (candidates.length === 0) {
    candidateItems.push(finish('伏神参考：本卦伏神记录中未见「' + q.liuqin + '」。', SOFT));
  }
  sections.push({ id: 'use-spirit-candidates', title: '用神多现与候选取舍', kind: 'interpretive', items: candidateItems });

  // 4 暗动
  const darkItems = [
    finish('暗动口径：' + darkMove.rule + ' 暗动属传统取动意向的规则提示，不等于现实事件已发生。', SOFT),
  ];
  darkCandidates.forEach((d) => darkItems.push(finish('暗动：' + describeRef(d) + '；月令' + d.month_state + '、' + d.day_relation + '，被日辰' + meta.dayBranch + '所冲；' + d.basis, SOFT)));
  darkNot.forEach((d) => darkItems.push(finish('日冲不取暗动：' + describeRef(d) + '；' + d.basis + ' 该爻仍列入日冲清单，不因不取暗动而抹去日冲信息。', SOFT)));
  if (!darkCandidates.length && !darkNot.length) {
    darkItems.push(finish('本盘无静爻被日辰所冲，故不列暗动。', SOFT));
  } else if (!darkCandidates.length) {
    darkItems.push(finish('本盘没有满足「旺相、非月破、不旬空之静爻逢日冲」的暗动命中；上面已列日冲但不取暗动之爻。', SOFT));
  }
  sections.push({ id: 'dark-move', title: '暗动（旺相静爻逢日冲）', kind: 'interpretive', items: darkItems });

  // 5 反吟 / 伏吟
  const fanParts = [];
  if (fanYin.line.length) {
    fanParts.push('爻反吟：' + fanYin.line.map((x) => x.description + '（' + x.from.zhi + '↔' + x.to.zhi + '六冲）').join('；'));
  }
  if (fanYin.hexagram.matched) {
    fanParts.push('卦反吟：本卦「' + fanYin.hexagram.primary_name + '」六位地支（' + fanYin.hexagram.primary_branches.join('、') + '）与变卦「' + fanYin.hexagram.changed_name + '」（' + fanYin.hexagram.changed_branches.join('、') + '）逐位六冲');
  }
  const fanText = fanParts.length ? fanParts.join('；') + '。' : '本盘未见爻反吟，也未见卦反吟。';
  const fuParts = [];
  if (fuYin.line.length) {
    fuParts.push('爻伏吟：' + fuYin.line.map((x) => x.description + '（' + x.from.zhi + '↔' + x.to.zhi + '同支）').join('；'));
  }
  if (fuYin.hexagram.matched) {
    fuParts.push('卦伏吟：本卦「' + fuYin.hexagram.primary_name + '」六位地支（' + fuYin.hexagram.primary_branches.join('、') + '）与变卦「' + fuYin.hexagram.changed_name + '」（' + fuYin.hexagram.changed_branches.join('、') + '）逐位相同');
  }
  const fuText = fuParts.length ? fuParts.join('；') + '。' : '本盘未见爻伏吟，也未见卦伏吟。';
  const fanFuItems = [
    finish('反吟口径：' + fanYin.rule, SOFT),
    finish('伏吟口径：' + fuYin.rule, SOFT),
    finish('反吟：' + fanText, SOFT),
    finish('伏吟：' + fuText, SOFT),
  ];
  sections.push({ id: 'fan-fu-yin', title: '反吟 / 伏吟（提示性口径）', kind: 'interpretive', items: fanFuItems });

  // 6 三合
  const sanheItems = [finish(sanhe.rule, SOFT)];
  sanheGroups.forEach((g) => {
    const presentDesc = g.present.length
      ? g.present.map(describeRefState).join('；')
      : '本卦六爻与变卦动爻化出中均未见' + g.branches.join('、');
    const missingDesc = g.missing_branches.length ? '缺支：' + g.missing_branches.join('、') + '。' : '三支齐全。';
    sanheItems.push(finish(g.name + '（' + g.branches.join('') + '，中神' + g.center + '）：' + g.status_label + '。现支：' + presentDesc + '。' + missingDesc + (g.day_month_hint ? g.day_month_hint : ''), SOFT));
  });
  sections.push({ id: 'sanhe', title: '三合成局 / 半合 / 缺支', kind: 'interpretive', items: sanheItems });

  // 7 月破 / 旬空 / 日冲 / 回头生克与化进退化空
  const vcItems = [
    finish('统计口径：旬空、月破、日冲按本卦六爻全部（含动爻、静爻）列出，变卦只列动爻化出之支；化空、回头生克、化进退化空取自变爻关系字段。本盘' + (meta.xunName || '') + '，空支为' + (xunKong.length ? xunKong.join('、') : '无') + '。', HARD),
  ];
  const voidParts = [];
  voidParts.push('本卦旬空：' + (voidPrimary.length ? voidPrimary.map((v) => describeRef(v)).join('；') : '无'));
  voidParts.push('变卦动爻化出旬空（化空）：' + (voidChanged.length ? voidChanged.map((v) => describeRef(v)).join('；') : '无'));
  voidParts.push('伏神旬空：' + (voidHidden.length ? voidHidden.map((v) => hiddenDesc(v)).join('；') : '无'));
  vcItems.push(finish('旬空：' + voidParts.join('；') + '。旬空只表示空亡状态，出空/逢冲/填实如何论需结合所问与流派，本版不据此单独断成败。', HARD));
  const mbParts = [];
  mbParts.push('本卦：' + (monthBreakPrimary.length ? monthBreakPrimary.map((v) => describeRef(v)).join('；') : '无'));
  mbParts.push('变卦动爻化出：' + (monthBreakChanged.length ? monthBreakChanged.map((v) => describeRef(v)).join('；') : '无'));
  vcItems.push(finish('月破（月建' + meta.monthBranch + '所冲）：' + mbParts.join('；') + '。' + (monthBreakPrimary.length + monthBreakChanged.length === 0 ? '本盘未见月破之爻。' : '月破之爻力量受冲减，是否可用需结合动静与日月另核。'), HARD));
  const dcParts = [];
  dcParts.push('本卦：' + (dayClashPrimary.length ? dayClashPrimary.map((v) => describeRef(v)).join('；') : '无'));
  dcParts.push('变卦动爻化出：' + (dayClashChanged.length ? dayClashChanged.map((v) => describeRef(v)).join('；') : '无'));
  vcItems.push(finish('日冲（日辰' + meta.dayBranch + '所冲，含动爻与静爻；暗动另见专节）：' + dcParts.join('；') + '。' + (dayClashPrimary.length + dayClashChanged.length === 0 ? '本盘未见日冲之爻。' : '日冲只表示当日地支相冲，不直接等同于吉凶或暗动。'), HARD));
  if (!changes.length) {
    vcItems.push(finish('动变关系：本卦无动爻（六爻皆静），无回头生克、化进退化空可列。', HARD));
  } else {
    changes.forEach((c) => vcItems.push(finish('动变关系：' + c.basis + '本版标注：' + (c.flags.length ? c.flags.join('、') : '无特殊关系') + '。', HARD)));
  }
  sections.push({ id: 'voids-and-changes', title: '月破 / 旬空 / 日冲 / 回头生克与化进退化空', kind: 'rule', items: vcItems });

  // 8 卦象
  const hexItems = [];
  const primaryRelWords = [];
  if (hexagramHint.primary.is_liu_he) primaryRelWords.push('六合卦');
  if (hexagramHint.primary.is_liu_chong) primaryRelWords.push('六冲卦');
  hexItems.push(finish('本卦「' + primary.name + '」：上卦' + upperInfo.name + '（' + upperInfo.nature + '，象意' + upperInfo.image + '），下卦' + lowerInfo.name + '（' + lowerInfo.nature + '，象意' + lowerInfo.image + '）；属' + primary.palace + '宫' + primary.palaceElement + '，' + primary.stage + '卦，世在' + posName(primary.shi) + '、应在' + posName(primary.ying) + (primaryRelWords.length ? '，为' + primaryRelWords.join('、') : '') + '。', SOFT));
  if (changed) {
    hexItems.push(finish('变卦「' + changed.name + '」：上卦' + changedUpper.name + '（' + changedUpper.nature + '，象意' + changedUpper.image + '），下卦' + changedLower.name + '（' + changedLower.nature + '，象意' + changedLower.image + '）；属' + changed.palace + '宫' + changed.palaceElement + '，' + changed.stage + '卦。变卦只作动爻变化后的参考。', SOFT));
  } else {
    hexItems.push(finish('变卦：本卦六爻皆静，无变卦。', SOFT));
  }
  if (movingLinesHint.length) {
    hexItems.push(finish('动爻位置提示：' + movingLinesHint.map((m) => m.position_name + '（' + m.liuqin + m.zhi + '）—' + m.hint).join(' '), SOFT));
  } else {
    hexItems.push(finish('动爻位置提示：本卦六爻皆静，无动爻位置可提示。', SOFT));
  }
  hexItems.push(finish('卦辞/爻辞：' + hexagramHint.text_note + ' 上述象意是八卦自然取象的通说提示，不是卦辞、爻辞或逐爻断语。', BOUNDARY));
  sections.push({ id: 'hexagram-image', title: '卦象提示（不含卦爻辞原文）', kind: 'interpretive', items: hexItems });

  // 9 边界
  const limitsItems = [
    finish('起卦信息：本模块只按已给定的爻值或掷币结果与时间排盘，不评估起卦过程、信息真实性或诚心；排盘无误不等于推断成立。', BOUNDARY),
    finish('用神取法：按问题关键词映射六亲，属常见生活与事务语境下的程序化简化；同一问题在不同流派或语境下可取不同用神，关键词未覆盖时已回退并在用神区块标明。', BOUNDARY),
    finish('旺衰、暗动、反吟伏吟、三合成局等均为固定口径下的机械推导；真实断卦需结合日月、动变、空破、先后天与具体事项综合取舍，本模块不做吉凶定论。', BOUNDARY),
    finish('卦爻辞：本版不收录《周易》卦辞、爻辞原文，亦不猜补或改写；如需原文请以可靠校勘本为准。', BOUNDARY),
    finish('输出边界：本模块不提供数值打分、概率或结果承诺，不构成心理、医疗、法律、财务建议或现实重大决策依据；结果只作传统文化与自我梳理参考。', BOUNDARY),
  ];
  sections.push({ id: 'limits', title: '确定性与边界说明', kind: 'boundary', items: limitsItems });

  // ------------------------------------------------------------------ highlights
  const highlights = [];
  if (q.is_fallback) {
    highlights.push('用神回退：' + q.fallback_text + '；回退只表示缺少可用问事信息或关键词未命中，不表示现实结果。' + HL);
  } else {
    highlights.push('用神：' + q.category_label + ' → ' + q.liuqin + '（' + useElement + '）；依据：' + q.basis + HL);
  }
  if (candidates.length === 0) {
    highlights.push('用神不现：明爻中无' + q.liuqin + (hiddenUse.length ? '，伏神见' + hiddenUse.map((h) => h.position_name + h.ganzhi + h.wuxing + '（' + h.relation_label + '）').join('、') + '，伏藏未透' : '，伏神中亦无') + '；需结合所问谨慎核对。' + HL);
  } else if (candidates.length === 1) {
    highlights.push('用神单现：' + describeRef(candidates[0]) + '；排序依据：' + candidates[0].basis + '。' + HL);
  } else {
    highlights.push('用神多现：共' + candidates.length + '处（本卦' + primaryCount + '、变卦化出' + changedCount + '）；首选' + describeRef(candidates[0]) + '；备选' + candidates.slice(1).map((c) => describeRef(c)).join('、') + '。' + HL);
  }
  highlights.push('角色分布：' + roles.map((r) => r.label + '（' + r.element + '）' + r.status_label + '共' + r.count + '处').join('；') + '。' + HL);
  if (darkCandidates.length) {
    highlights.push('暗动：' + darkCandidates.map((d) => describeRef(d)).join('、') + '（旺相静爻逢日冲，仅作动意提示）。' + HL);
  } else if (darkNot.length) {
    highlights.push('日冲不取暗动：' + darkNot.map((d) => describeRef(d) + '（' + d.reasons.join('、') + '）').join('、') + '。' + HL);
  }
  const fanFuBits = [];
  if (fanYin.matched) fanFuBits.push('反吟（' + (fanYin.hexagram.matched ? '卦反吟' : '爻反吟') + (fanYin.line.length && fanYin.hexagram.matched ? '兼爻反吟' : '') + '）');
  if (fuYin.matched) fanFuBits.push('伏吟（' + (fuYin.hexagram.matched ? '卦伏吟' : '爻伏吟') + (fuYin.line.length && fuYin.hexagram.matched ? '兼爻伏吟' : '') + '）');
  if (fanFuBits.length) highlights.push('反吟/伏吟：' + fanFuBits.join('、') + '，详见专节。' + HL);
  const sanheBits = [];
  if (sanhe.full.length) sanheBits.push('成局：' + sanhe.full.map((e) => e + '局').join('、'));
  if (sanhe.half.length) sanheBits.push('半合：' + sanhe.half.map((e) => e + '局').join('、'));
  if (sanhe.incomplete.length) sanheBits.push('缺支未成局：' + sanhe.incomplete.map((e) => e + '局').join('、'));
  if (sanhe.none.length) sanheBits.push('三支皆缺：' + sanhe.none.map((e) => e + '局').join('、'));
  highlights.push('三合成局：' + sanheBits.join('；') + '。' + HL);
  const voidBits = [];
  if (voidPrimary.length) voidBits.push('本卦旬空' + voidPrimary.map((v) => v.position_name + v.liuqin + v.zhi).join('、'));
  if (voidChanged.length) voidBits.push('化空' + voidChanged.map((v) => v.position_name + v.zhi).join('、'));
  if (voidHidden.length) voidBits.push('伏神旬空' + voidHidden.map((h) => h.position_name + h.zhi).join('、'));
  if (voidBits.length) highlights.push('旬空：' + voidBits.join('；') + '。' + HL);
  if (monthBreakPrimary.length || monthBreakChanged.length) {
    highlights.push('月破：' + monthBreakPrimary.concat(monthBreakChanged).map((v) => v.position_name + v.liuqin + v.zhi).join('、') + '（被月建所冲）。' + HL);
  }
  if (dayClashPrimary.length || dayClashChanged.length) {
    highlights.push('日冲：' + dayClashPrimary.concat(dayClashChanged).map((v) => v.position_name + v.liuqin + v.zhi).join('、') + '（含动爻/静爻，暗动另判）。' + HL);
  }
  const notable = changes.filter((c) => c.flags.length);
  if (notable.length) {
    highlights.push('动变：' + notable.map((c) => c.position_name + c.from.liuqin + c.from.zhi + '化' + c.to.liuqin + c.to.zhi + '（' + (c.flags.length ? c.flags.join('、') : '无特殊关系') + '）').join('；') + '。' + HL);
  }

  // ------------------------------------------------------------------ notes
  const notes = [
    '确定性：本专业区块由本地规则引擎按固定口径机械推导，不含随机成分，不使用问题原文生成断语；所有结论均为传统文化提示，非命结论。',
    '用神取用：只看问题关键词与固定优先级，不回显、不改写问题原文；同一问题命中多类时按固定优先级取第一类为主用神，其余命中类别仅作对照。',
    '变卦范围：只统计动爻化出之爻（fromMoving）；变卦静位复制支不计入用神候选、原神/忌神/仇神/闲神、旬空/月破/日冲或动变关系；三合另按本卦六爻与变卦动爻化出支合并核算。',
    '排序限制：候选顺序只反映本版固定规则下的取舍优先级，不代表现实结果的确定先后，也不表示备选爻无效。',
    '经典文本：本版不收录《周易》卦辞、爻辞原文，不猜补、不改写；只提供卦名、上下卦八卦象意、宫位世应与动爻位置等确定信息提示。',
  ];
  if (q.is_fallback) {
    notes.push('回退提示：' + q.fallback_text + '；回退命中的用神契合度需自行核对，不等于所问事项的真实焦点。');
  }

  const disclaimer = '本结果为传统六爻规则的程序化推演与象意提示，仅供文化研究与自我梳理参考；不构成概率评估、结果承诺、心理/医疗/法律/财务建议或任何现实决策依据，亦不替代对具体事实的核实。';

  return {
    version: PROFESSIONAL_VERSION,
    title: PROFESSIONAL_TITLE,
    school: PROFESSIONAL_SCHOOL,
    sections,
    highlights,
    notes,
    disclaimer,
    useSpirit: {
      question_status: q.question_status,
      is_fallback: q.is_fallback,
      fallback_reason: q.fallback_reason,
      category: q.category,
      category_label: q.category_label,
      matched_keywords: q.matched_keywords.slice(),
      matched_categories: q.matched_categories.map((c) => ({
        id: c.id, label: c.label, liuqin: c.liuqin, matched_keywords: c.matched_keywords.slice(),
      })),
      liuqin: q.liuqin,
      element: useElement,
      relation_to_palace: LIUQIN_RELATION[q.liuqin],
      meaning: ROLE_USE_MEANING[q.liuqin],
      rule: q.rule,
      basis: q.basis,
      uncertainty: q.uncertainty,
      occurrence: {
        primary_count: primaryCount,
        changed_count: changedCount,
        count: candidates.length,
        status: candidateStatus,
      },
      hidden: hiddenUse,
    },
    spiritRelations: {
      rule: '生用神者为原神，克用神者为忌神，克原神者为仇神，其余五行为闲神；只统计本卦六爻与变卦动爻化出之明爻，伏神另注不计入。',
      use: { liuqin: q.liuqin, element: useElement },
      roles,
    },
    candidates,
    dynamics,
    hexagramHint,
  };
}

function professionalMeta() {
  return {
    schema_version: PROFESSIONAL_SCHEMA_VERSION,
    rules_version: PROFESSIONAL_VERSION,
    module: 'oracle_liuyao.js + liuyao_professional.js',
    deterministic: true,
    question_dependent: true,
    question_echoed: false,
    default_output: true,
    category_priority: QUESTION_CATEGORIES.map((c) => ({ id: c.id, label: c.label, liuqin: c.liuqin })),
    rule_summary: {
      use_spirit: '按问题关键词命中固定优先级的类别取六亲为用；为空或未命中时回退通用默认官鬼。',
      spirit_roles: '原神=生用神，忌神=克用神，仇神=克原神，闲神=其余五行；只计本卦六爻+变卦动爻化出。',
      changed_scope: '变卦只统计动爻化出（fromMoving），不重复统计静爻复制位。',
      candidate_ranking: CANDIDATE_RANK_RULE,
      dark_move: '只取本卦静爻、非月破、不旬空、月令旺/相且逢日冲；其余日冲不轻断暗动。',
      fan_fu_yin: '爻反吟=本支与变支六冲，爻伏吟=变支同支；卦反吟=六位全冲，卦伏吟=六位全同；均仅提示。',
      sanhe: '本卦六爻+变卦动爻化出支；三支齐成局，两支含中神半合，缺支或无中神未成局；月日缺失支仅提示、不补局。',
      classic_text: '不收录卦辞/爻辞原文，仅卦名、八卦象意、宫位世应与动爻位置提示。',
      boundaries: '每个结论标注确定性与非命结论；不输出分数、概率、保证性判断或结果承诺。',
    },
  };
}

module.exports = {
  buildProfessional,
  professionalMeta,
  PROFESSIONAL_VERSION,
  PROFESSIONAL_SCHEMA_VERSION,
  PROFESSIONAL_TITLE,
  PROFESSIONAL_SCHOOL,
  QUESTION_CATEGORIES,
  DARK_MOVE_MONTH_STATES,
  SANHE_GROUPS,
};
