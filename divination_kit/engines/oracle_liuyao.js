#!/usr/bin/env node
'use strict';

/**
 * oracle_liuyao.js —— 六爻（京房纳甲）本地离线排盘 CLI
 * ============================================================================
 * 用法（与包内 README 的协议一致，供 divination_kit 调用）：
 *
 *   node oracle_liuyao.js liuyao            # stdin 读 UTF-8 JSON，stdout 最后一行纯 JSON
 *   node oracle_liuyao.js liuyao '<json>'   # 也可把同一份 JSON 作为单个参数传入
 *   node oracle_liuyao.js --help
 *
 * 输入（backend 规范化后）：
 *   {
 *     "mode": "manual" | "coins",
 *     "lines": [6|7|8|9, ... 共 6 个] ,        // 初爻→上爻，mode=manual 必填
 *     "coin_lines": [[0|1,0|1,0|1], ... 共 6 行], // 每行三枚；0=字/阴，1=背/阳；mode=coins 必填
 *     "seed": "可选字符串",                    // 仅原样放回 board.seed；不参与排盘
 *     "question": "可选字符串",                 // 仅原样回显 board.question；不参与排盘
 *     "time": {"year":2026,"month":12,"day":27,"hour":12,"minute":0}
 *                                              // 公历北京时间（UTC+08:00）；缺省时才取上海 now
 *   }
 *
 * 字背口径（见 vendor/liuyao/README.md）：
 *   - 0 = 字/阴，1 = 背/阳；每行三枚，自下而上（初爻→上爻）。
 *   - 一背（如 1,0,0）→ 少阳 7；两背 → 少阴 8；
 *     三背 → 老阳 9（动）；三字 → 老阴 6（动）。
 *   - 不接受 `coins` 字段，也不接受「正/反/字/背」等字符串作为 coin_lines 元素；
 *     若 0/1 与字/背映射由 UI 或后端完成。lines 与 coin_lines 都提供时必须一致。
 *
 * 排盘规则（不自行发明，全部来自已核实研究模块 vendor/liuyao/liuyao.mjs）：
 *   - 京房八宫、世应、纳甲、六亲、六神、旬空、月建日辰、动变、伏神提示、六冲六合、三合。
 *   - 六亲以本卦宫五行为「我」；变卦六亲仍按本卦宫五行。
 *   - 六神按日干起、初爻→上爻顺排；空亡按日柱旬空。
 *   - 判断文案只来自 analysis.signals / analysis.summary，启发式标签，无概率、无总分。
 *
 * 历法（lunar-javascript@1.7.8，vendor 锁版，离线；只用于取月支与日柱）：
 *   - time 固定按公历北京时间 UTC+08:00 解释；不读服务器本地时区。
 *   - 月支按精确节令（EightChar 月柱地支；不用 lunar.getMonthZhi()，后者是农历月）。
 *   - 日柱按「子初换日 23:00」：23:00–23:59 用次日日柱；00:00–22:59 用当日日柱。
 *     实现：EightChar.setSect(1).getDay()，并与独立对象的 getDayInGanZhiExact() 交叉核对。
 *   - 输入精度到分钟，秒按 0 处理；节气/换日边界（如 2026-02-04 04:02:08 立春）按 HH:MM:00 判定。
 *     距交节 30 分钟内会在 warnings 给出提示（不改变规则）。
 *   - 只把 dayGanzhi / monthBranch（及其他地支名）传给 buildChart/explainChart；
 *     不下传 calendarInput/time。
 *
 * 输出（成功）：
 *   {
 *     ok: true,
 *     module: "liuyao",
 *     engine: {name:"liuyao-rules", version:"1.0.0", rule_set:"京房纳甲/用户字背口径"},
 *     board: {
 *       chart: {meta, primary, changed|null},   // buildChart 原样快照
 *       analysis: {engine, version, disclaimer, fixedUseSpirits, useSpirits, signals, summary},
 *       question: "...",
 *       time: {year,month,day,hour,minute},
 *       calendar: {calendarInput, datetime, timezone, utcOffset, dayGanzhi, monthBranch,
 *                  monthGanzhi, yearGanzhi, timeGanzhi, ziRule, ziSect, monthRule,
 *                  solarTerm, nextSolarTerm, timeSource, ...},
 *       seed: "..."|null
 *     },
 *     rule_tags: [...],
 *     warnings: [...],
 *     meta: {schema_version, calendarInput, dayGanzhi, monthBranch, ziRule, ...}
 *   }
 *
 * 输出（失败）：{ok:false, error:"可读中文错误", code:"INVALID_INPUT"|...}；退出码 0
 *   （backend 以 ok:false 判断，与契约一致；不把 stderr 当协议通道）。
 *
 * 确定性：同一输入 + 同一 time 的 chart/analysis 逐字节一致；seed 不影响任何结果，
 * 只原样放在 board 顶层；question 只回显；本引擎不生成随机数。time 缺省时会改用
 * 上海当前时刻并在 warnings 说明，此时 meta.deterministic 为 false。
 *
 * 依赖：仅 Node 内置模块 + ./vendor/lunar-javascript/lunar.js（1.7.8 锁版）+
 * ./vendor/liuyao/liuyao.mjs（ESM；CJS 中通过动态 import 加载）。不联网。
 * 支持公历年份：1900–2100。
 *
 * 退出码：0 = 已输出协议 JSON（含业务 ok:false）；2 = 未预期内部异常（仍尽力输出 JSON）。
 */

const { Solar } = require('./vendor/lunar-javascript/lunar.js');
const { buildProfessional, professionalMeta } = require('./liuyao_professional.js');

const MODULE = 'liuyao';
const ENGINE_NAME = 'liuyao-rules';
const ENGINE_VERSION = '1.0.0';
const RULE_VERSION = '1.0.0';
const RULE_SET = '京房纳甲/用户字背口径';
const SCHEMA_VERSION = '1.0.0';

const TIMEZONE = 'Asia/Shanghai';
const UTC_OFFSET = '+08:00';
const SUPPORTED_YEARS = Object.freeze([1900, 2100]);
const ZI_RULE = '子初换日 23:00';
const MONTH_RULE = '月支按精确节令（EightChar 月柱地支；非农历月）';
const DAY_RULE =
  '日柱按子初换日 23:00：EightChar.setSect(1).getDay()，与独立对象 getDayInGanZhiExact() 交叉核对';

const BRANCHES = Object.freeze(['子', '丑', '寅', '卯', '辰', '巳', '午', '未', '申', '酉', '戌', '亥']);
const SOLAR_TERMS_THAT_CHANGE_MONTH = new Set([
  '立春', '惊蛰', '清明', '立夏', '芒种', '小暑',
  '立秋', '白露', '寒露', '立冬', '大雪', '小寒',
]);
const ALLOWED_TIMEZONES = new Set([
  'Asia/Shanghai', 'UTC+8', 'UTC+08', 'UTC+08:00', '+08:00', '+8', 'GMT+8', 'GMT+08:00',
]);
const YAO_VALUES = Object.freeze([6, 7, 8, 9]);
const VALUE_NAMES = Object.freeze({ 6: '老阴', 7: '少阳', 8: '少阴', 9: '老阳' });
const VALUE_MOVING = Object.freeze({ 6: true, 7: false, 8: false, 9: true });

// 固定规则标签（与包内规则口径一致；启发式文案只来自 analysis）。
const RULE_TAGS = Object.freeze([
  '字=阴背=阳',
  '自下而上初→上',
  '京房八宫世应',
  '纳甲六亲六神',
  '用神官鬼=核心事项/父母=信息文本材料通知',
  '世=自己应=对方',
  '启发式无概率',
  '六亲以本卦宫五行为我；变卦六亲仍按本卦宫',
  '六神按日干起、初爻至上爻',
  '空亡按日柱旬空',
  '月建按精确节令；日柱按子初换日 23:00',
  '动爻：老阴6/老阳9；静爻：少阳7/少阴8',
]);

const USAGE = [
  'oracle_liuyao.js —— 六爻（京房纳甲）离线排盘 CLI',
  '',
  '用法：',
  '  node oracle_liuyao.js liuyao            # 从 stdin 读 UTF-8 JSON，stdout 最后一行输出纯 JSON',
  '  node oracle_liuyao.js liuyao \'<json>\'   # 也可把输入 JSON 作为单个参数传入',
  '  node oracle_liuyao.js --help',
  '',
  '输入：{mode:"manual"|"coins", lines?:[6|7|8|9 ×6] (初→上),',
  '       coin_lines?:[[0|1 ×3] ×6] (0=字/阴,1=背/阳；一背7/两背8/三背9动/三字6动),',
  '       seed?:str, question?:str, time?:{year,month,day,hour,minute} (公历北京时间 UTC+8)}',
  '约定：mode=manual 必须给 lines；mode=coins 必须给 coin_lines；两者都给时必须一致。',
  '      不接受 coins 字段/正反字背字符串；time 缺省时才取上海当前时刻（meta.deterministic=false）。',
  '输出：{ok:true,module:"liuyao",engine,board:{chart,analysis,question,time,calendar,seed},rule_tags,warnings,meta}',
  '      {ok:false,error,code}；退出码 0（业务错误也以 JSON 表达）。',
].join('\n');

class EngineError extends Error {
  constructor(message, code) {
    super(message);
    this.name = 'EngineError';
    this.code = code || 'ENGINE_ERROR';
  }
}

function isPlainObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function describeValue(value) {
  if (value === undefined) return 'undefined';
  if (value === null) return 'null';
  if (typeof value === 'string') {
    const short = value.length > 48 ? value.slice(0, 48) + '…' : value;
    return '字符串 ' + JSON.stringify(short);
  }
  if (typeof value === 'number') return Number.isFinite(value) ? '数字 ' + String(value) : '非有限数字 ' + String(value);
  if (typeof value === 'boolean') return '布尔值 ' + String(value);
  if (Array.isArray(value)) return '数组（长度 ' + value.length + '）';
  if (typeof value === 'object') return '对象';
  return typeof value + ' 值';
}

function pad2(n) {
  return String(n).padStart(2, '0');
}

function formatDateTime(time) {
  return (
    String(time.year).padStart(4, '0') + '-' + pad2(time.month) + '-' + pad2(time.day) +
    ' ' + pad2(time.hour) + ':' + pad2(time.minute)
  );
}

function daysInMonth(year, month) {
  if (month === 2) {
    const leap = (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
    return leap ? 29 : 28;
  }
  return [4, 6, 9, 11].includes(month) ? 30 : 31;
}

/** 上海当前时刻（北京时间 UTC+08:00），与主机本地时区无关。 */
function shanghaiNow() {
  const d = new Date(Date.now() + 8 * 60 * 60 * 1000);
  return {
    year: d.getUTCFullYear(),
    month: d.getUTCMonth() + 1,
    day: d.getUTCDate(),
    hour: d.getUTCHours(),
    minute: d.getUTCMinutes(),
  };
}

/** 把 wall-clock 字段视为 UTC 毫秒，仅用于求差（两个北京时间相减，时区共同项抵消）。 */
function wallClockMs(fields) {
  return Date.UTC(
    fields.year,
    fields.month - 1,
    fields.day,
    fields.hour,
    fields.minute,
    fields.second || 0
  );
}

// ---------------------------------------------------------------------------
// 输入校验（严格；错误消息面向调用方，便于 backend 透传/日志）
// ---------------------------------------------------------------------------

function validateTimeInput(raw) {
  if (!isPlainObject(raw)) {
    return {
      code: 'INVALID_INPUT',
      error:
        'time 必须是对象 {year,month,day,hour,minute}（公历北京时间 UTC+8），收到：' +
        describeValue(raw) +
        '。可省略 minute（默认 0）；不接受日期字符串或数组。',
    };
  }
  if (raw.timezone !== undefined && raw.timezone !== null) {
    if (typeof raw.timezone !== 'string' || !ALLOWED_TIMEZONES.has(raw.timezone.trim())) {
      return {
        code: 'UNSUPPORTED_TIMEZONE',
        error:
          'time.timezone 只支持 Asia/Shanghai / UTC+8 / +08:00 等固定 UTC+08:00 写法（本引擎固定按北京时间排盘）；收到：' +
          describeValue(raw.timezone),
      };
    }
  }
  const missing = ['year', 'month', 'day', 'hour'].filter(
    (key) => raw[key] === undefined || raw[key] === null
  );
  if (missing.length > 0) {
    return {
      code: 'INVALID_INPUT',
      error:
        'time 缺少必填字段：' +
        missing.join('、') +
        '（需要整数 year、month、day、hour；minute 可省略，默认 0；公历北京时间 UTC+8）。',
    };
  }
  const fields = {
    year: raw.year,
    month: raw.month,
    day: raw.day,
    hour: raw.hour,
    minute: raw.minute === undefined || raw.minute === null ? 0 : raw.minute,
  };
  for (const key of ['year', 'month', 'day', 'hour', 'minute']) {
    const value = fields[key];
    if (typeof value !== 'number' || !Number.isInteger(value)) {
      return {
        code: 'INVALID_INPUT',
        error:
          'time.' +
          key +
          ' 必须是整数，收到：' +
          describeValue(value) +
          (typeof value === 'string' ? '（不接受字符串数字，请传 JSON 数字）' : ''),
      };
    }
  }
  const { year, month, day, hour, minute } = fields;
  if (year < SUPPORTED_YEARS[0] || year > SUPPORTED_YEARS[1]) {
    return {
      code: 'OUT_OF_RANGE',
      error:
        'time.year 超出支持范围：支持公历 ' +
        SUPPORTED_YEARS[0] +
        '–' +
        SUPPORTED_YEARS[1] +
        ' 年（含首尾），收到 ' +
        String(year) +
        '。',
    };
  }
  if (month < 1 || month > 12) {
    return { code: 'OUT_OF_RANGE', error: 'time.month 必须在 1–12 之间，收到 ' + String(month) + '。' };
  }
  const dim = daysInMonth(year, month);
  if (day < 1 || day > dim) {
    return {
      code: 'INVALID_DATE',
      error:
        'time.day 不合法：公历 ' + year + ' 年 ' + month + ' 月只有 ' + dim + ' 天，收到 ' + String(day) + '。',
    };
  }
  if (hour < 0 || hour > 23) {
    return { code: 'OUT_OF_RANGE', error: 'time.hour 必须在 0–23 之间，收到 ' + String(hour) + '。' };
  }
  if (minute < 0 || minute > 59) {
    return { code: 'OUT_OF_RANGE', error: 'time.minute 必须在 0–59 之间，收到 ' + String(minute) + '。' };
  }
  return { value: fields };
}

function validateMode(input) {
  const mode = input.mode;
  if (mode !== 'manual' && mode !== 'coins') {
    return {
      code: 'INVALID_INPUT',
      error:
        'mode 必须是 "manual" 或 "coins"；收到：' +
        describeValue(mode) +
        (mode === undefined ? '（缺少必填字段 mode）' : ''),
    };
  }
  return { value: mode };
}

/** 字背口径：0=字/阴，1=背/阳；一背7、两背8、三背9动、三字6动。 */
function backsToValue(backs) {
  if (backs === 0) return 6;
  if (backs === 1) return 7;
  if (backs === 2) return 8;
  return 9;
}

function validateLines(raw) {
  if (!Array.isArray(raw)) {
    return {
      code: 'INVALID_INPUT',
      error:
        'lines 必须是数组：长度 6（初→上，自下而上），元素只能是整数 6/7/8/9；收到：' +
        describeValue(raw),
    };
  }
  if (raw.length !== 6) {
    return {
      code: 'INVALID_INPUT',
      error:
        'lines 长度必须恰好为 6（初→上，自下而上，第 1 个是最下爻）；收到长度 ' +
        raw.length +
        '：' +
        JSON.stringify(raw),
    };
  }
  const value = [];
  for (let i = 0; i < raw.length; i += 1) {
    const item = raw[i];
    if (typeof item !== 'number' || !Number.isInteger(item) || !YAO_VALUES.includes(item)) {
      return {
        code: 'INVALID_INPUT',
        error:
          'lines[' +
          i +
          ']（第 ' +
          (i + 1) +
          ' 爻，初→上）必须是 6/7/8/9 的整数（6=老阴动，7=少阳，8=少阴，9=老阳动）；收到：' +
          describeValue(item),
      };
    }
    value.push(item);
  }
  return { value };
}

function validateCoinLines(raw) {
  if (!Array.isArray(raw)) {
    return {
      code: 'INVALID_INPUT',
      error:
        'coin_lines 必须是数组：6 行 × 每行 3 枚（初→上，自下而上），元素只能是整数 0（字/阴）或 1（背/阳）；收到：' +
        describeValue(raw),
    };
  }
  if (raw.length !== 6) {
    return {
      code: 'INVALID_INPUT',
      error:
        'coin_lines 长度必须恰好为 6（初→上，自下而上，第 1 行是最下爻，每行三枚）；收到长度 ' +
        raw.length +
        '。',
    };
  }
  const rows = [];
  const values = [];
  for (let i = 0; i < raw.length; i += 1) {
    const row = raw[i];
    if (!Array.isArray(row)) {
      return {
        code: 'INVALID_INPUT',
        error:
          'coin_lines[' +
          i +
          ']（第 ' +
          (i + 1) +
          ' 爻）必须是长度 3 的数组（每枚 0=字/阴，1=背/阳）；收到：' +
          describeValue(row),
      };
    }
    if (row.length !== 3) {
      return {
        code: 'INVALID_INPUT',
        error:
          'coin_lines[' +
          i +
          ']（第 ' +
          (i + 1) +
          ' 爻）必须恰好有 3 枚，收到 ' +
          row.length +
          ' 枚：' +
          JSON.stringify(row) +
          '。',
      };
    }
    const coins = [];
    let backs = 0;
    for (let j = 0; j < row.length; j += 1) {
      const coin = row[j];
      if (coin !== 0 && coin !== 1) {
        const isText = typeof coin === 'string';
        return {
          code: 'INVALID_INPUT',
          error:
            'coin_lines[' +
            i +
            '][' +
            j +
            '] 只能是整数 0（字/阴）或 1（背/阳）；收到：' +
            describeValue(coin) +
            (isText
              ? '（不接受「正/反/字/背」等字符串；请由后端或 UI 映射为 0=字/阴、1=背/阳 的整数）'
              : ''),
        };
      }
      coins.push(coin === 1 ? '背' : '字');
      backs += coin;
    }
    rows.push(coins);
    values.push(backsToValue(backs));
  }
  return { rows, coins: rows, value: values, values };
}

function validateOptionalString(input, key) {
  const raw = input[key];
  if (raw === undefined || raw === null) return { value: null };
  if (typeof raw !== 'string') {
    return {
      code: 'INVALID_INPUT',
      error: key + ' 必须是字符串（可不传）；收到：' + describeValue(raw),
    };
  }
  // 契约未规定上限：不裁剪、不转义、不参与规则，只原样回显。
  return { value: raw };
}

/**
 * 校验并规范化输入。成功返回 {value:{mode, lines, coinLines, time, timeSource, question, seed}}；
 * 失败返回 {code, error}。
 */
function validateInput(input) {
  if (!isPlainObject(input)) {
    return {
      code: 'INVALID_INPUT',
      error:
        '输入必须是 JSON 对象（例如 {"mode":"manual","lines":[7,7,7,7,7,7],"time":{"year":2026,"month":12,"day":27,"hour":12,"minute":0}}）；收到：' +
        describeValue(input),
    };
  }

  // 契约只认 coin_lines；遇到别的别名/原始硬币文本要明确拒绝，避免「正/反」被悄悄反读。
  if (input.coins !== undefined && input.coins !== null) {
    return {
      code: 'INVALID_INPUT',
      error:
        '不接受 coins 字段：本引擎契约只接受 coin_lines（6 行 × 3 枚，初→上；每枚整数 0=字/阴、1=背/阳）；不接受「正/反/字/背」字符串或硬币对象。',
    };
  }

  const modeResult = validateMode(input);
  if (modeResult.error) return modeResult;
  const mode = modeResult.value;

  const hasLines = input.lines !== undefined && input.lines !== null;
  const hasCoinLines = input.coin_lines !== undefined && input.coin_lines !== null;

  if (mode === 'manual' && !hasLines) {
    return {
      code: 'INVALID_INPUT',
      error:
        'mode="manual" 时必须提供 lines（长度 6 的数组，初→上；元素只能是 6/7/8/9 的整数）。' +
        (hasCoinLines ? '已收到 coin_lines 也不会自动推导 lines：请显式给出 lines，或改用 mode="coins"。' : ''),
    };
  }
  if (mode === 'coins' && !hasCoinLines) {
    return {
      code: 'INVALID_INPUT',
      error:
        'mode="coins" 时必须提供 coin_lines（6 行 × 每行 3 枚，初→上；每枚整数 0=字/阴、1=背/阳）。不接受 coins 字段或「正/反/字/背」字符串。' +
        (hasLines ? '已收到 lines 也不会从 lines 反推字背：请显式给出 coin_lines，或改用 mode="manual"。' : ''),
    };
  }

  let lines = null;
  let coinLines = null;
  let coinValues = null;
  if (hasCoinLines) {
    const coinResult = validateCoinLines(input.coin_lines);
    if (coinResult.error) return coinResult;
    coinLines = coinResult.rows;
    coinValues = coinResult.values;
  }
  if (hasLines) {
    const linesResult = validateLines(input.lines);
    if (linesResult.error) return linesResult;
    lines = linesResult.value;
  }

  if (hasLines && hasCoinLines) {
    for (let i = 0; i < 6; i += 1) {
      if (lines[i] !== coinValues[i]) {
        return {
          code: 'INCONSISTENT_INPUT',
          error:
            'lines 与 coin_lines 不一致：第 ' +
            (i + 1) +
            ' 爻（初→上）lines=' +
            lines[i] +
            '（' +
            VALUE_NAMES[lines[i]] +
            '），但 coin_lines 推得 ' +
            coinValues[i] +
            '（' +
            VALUE_NAMES[coinValues[i]] +
            '）。请检查 0/1 映射（0=字/阴、1=背/阳；一背7、两背8、三背9动、三字6动）与初→上顺序。',
        };
      }
    }
  }

  const finalLines = mode === 'manual' ? lines : coinValues;

  let timeSource = 'input';
  let time;
  if (input.time === undefined || input.time === null) {
    timeSource = 'server_now_asia_shanghai';
    time = shanghaiNow();
    const nowResult = validateTimeInput(time);
    if (nowResult.error) {
      return {
        code: 'OUT_OF_RANGE',
        error: '服务器当前上海时间超出支持年份范围 ' + SUPPORTED_YEARS[0] + '–' + SUPPORTED_YEARS[1] + '：' + nowResult.error,
      };
    }
    time = nowResult.value;
  } else {
    const timeResult = validateTimeInput(input.time);
    if (timeResult.error) return timeResult;
    time = timeResult.value;
  }

  const questionResult = validateOptionalString(input, 'question');
  if (questionResult.error) return questionResult;
  const seedResult = validateOptionalString(input, 'seed');
  if (seedResult.error) return seedResult;

  return {
    value: {
      mode,
      lines: finalLines,
      coinLines,
      time,
      timeSource,
      question: questionResult.value === null ? '' : questionResult.value,
      seed: seedResult.value,
    },
  };
}

// ---------------------------------------------------------------------------
// 历法：北京时间 → 月支（精确节令）+ 日柱（子初换日 23:00）
// ---------------------------------------------------------------------------

function jieQiInfo(jieQi) {
  if (!jieQi) return null;
  const solar = jieQi.getSolar();
  return {
    name: jieQi.getName(),
    time: solar.toYmdHms(),
    _parts: {
      year: solar.getYear(),
      month: solar.getMonth(),
      day: solar.getDay(),
      hour: solar.getHour(),
      minute: solar.getMinute(),
      second: solar.getSecond(),
    },
  };
}

/**
 * 计算历法信息。只使用 lunar-javascript 1.7.8 的公开 API：
 *   Solar.fromYmdHms(...).getLunar().getEightChar()（setSect(1)）取月柱/日柱；
 *   独立对象的 getDayInGanZhiExact() 交叉核对日柱（子初换日）。
 * 月支必须来自 EightChar.getMonth()，不使用 lunar.getMonthZhi()（那是农历月支）。
 */
function computeCalendar(time) {
  const { year, month, day, hour, minute } = time;
  const datetime = formatDateTime(time);

  let lunar;
  try {
    lunar = Solar.fromYmdHms(year, month, day, hour, minute, 0).getLunar();
  } catch (err) {
    throw new EngineError(
      '历法换算失败：lunar-javascript 无法处理 time=' + datetime + '（' + (err && err.message ? err.message : String(err)) + '）。',
      'CALENDAR_ERROR'
    );
  }

  const eightChar = lunar.getEightChar();
  eightChar.setSect(1); // 子初换日：23:00 起用次日日柱
  const yearGanzhi = eightChar.getYear();
  const monthGanzhi = eightChar.getMonth();
  const dayGanzhi = eightChar.getDay();
  const timeGanzhi = eightChar.getTime();

  for (const [label, value] of [
    ['年柱', yearGanzhi],
    ['月柱', monthGanzhi],
    ['日柱', dayGanzhi],
    ['时柱', timeGanzhi],
  ]) {
    if (typeof value !== 'string' || Array.from(value).length !== 2) {
      throw new EngineError('历法换算异常：' + label + '应为 2 个汉字，实际为 ' + describeValue(value) + '。', 'CALENDAR_ERROR');
    }
  }
  const monthBranch = monthGanzhi.slice(-1);
  if (!BRANCHES.includes(monthBranch)) {
    throw new EngineError('历法换算异常：月柱「' + monthGanzhi + '」的地支「' + monthBranch + '」不在十二支中。', 'CALENDAR_ERROR');
  }

  // 独立对象、独立 API 交叉核对日柱（不在同一个 EightChar 上复用，避免 setSect 状态污染）。
  let dayGanzhiExact;
  try {
    const lunarExact = Solar.fromYmdHms(year, month, day, hour, minute, 0).getLunar();
    dayGanzhiExact = lunarExact.getDayInGanZhiExact();
  } catch (err) {
    throw new EngineError(
      '日柱交叉核对失败：' + (err && err.message ? err.message : String(err)),
      'CALENDAR_ERROR'
    );
  }
  if (dayGanzhi !== dayGanzhiExact) {
    throw new EngineError(
      '日柱交叉核对不一致：EightChar.setSect(1).getDay()=' +
        dayGanzhi +
        '，getDayInGanZhiExact()=' +
        dayGanzhiExact +
        '，time=' +
        datetime +
        '。已停止排盘以避免给出错误日柱。',
      'CALENDAR_ERROR'
    );
  }

  let prevJieQi = null;
  let nextJieQi = null;
  try {
    prevJieQi = jieQiInfo(lunar.getPrevJieQi(false));
    nextJieQi = jieQiInfo(lunar.getNextJieQi(false));
  } catch (err) {
    // 节气仅用于展示/边界 warning，不影响月支/日柱；失败时不阻断排盘。
    prevJieQi = null;
    nextJieQi = null;
  }

  const calendar = {
    calendarInput: { year, month, day, hour, minute },
    datetime,
    timezone: TIMEZONE,
    utcOffset: UTC_OFFSET,
    yearGanzhi,
    monthGanzhi,
    monthBranch,
    dayGanzhi,
    timeGanzhi,
    ziRule: ZI_RULE,
    ziSect: 1,
    dayRule: DAY_RULE,
    monthRule: MONTH_RULE,
    solarTerm: prevJieQi
      ? { name: prevJieQi.name, time: prevJieQi.time }
      : null,
    nextSolarTerm: nextJieQi
      ? { name: nextJieQi.name, time: nextJieQi.time }
      : null,
  };

  return {
    calendar,
    prevJieQi,
    nextJieQi,
  };
}

/**
 * 交节边界提示（不改变排盘）：距「节」（会换月支的节气）30 分钟内给出 warning。
 * 输入按 HH:MM:00 处理。
 */
function boundaryWarnings(time, calendar, prevJieQi, nextJieQi) {
  const warnings = [];
  const inMs = wallClockMs({ ...time, second: 0 });
  const branch = calendar.monthBranch;

  if (prevJieQi && prevJieQi._parts && SOLAR_TERMS_THAT_CHANGE_MONTH.has(prevJieQi.name)) {
    const diffMin = (inMs - wallClockMs(prevJieQi._parts)) / 60000;
    // diffMin === 0：恰好交节时刻（输入秒按 0）；已按交节后的月支。上限 30 分钟。
    if (diffMin >= 0 && diffMin <= 30) {
      const ago = diffMin < 1 ? '不足 1' : String(Math.floor(diffMin));
      warnings.push(
        '交节边界：' +
          calendar.datetime +
          ' 距「' +
          prevJieQi.name +
          '」交节（' +
          prevJieQi.time +
          '）' +
          ago +
          ' 分钟，交节已过，月支按交节后的「' +
          branch +
          '」排盘（输入秒按 0 处理）。'
      );
    }
  }
  if (nextJieQi && nextJieQi._parts && SOLAR_TERMS_THAT_CHANGE_MONTH.has(nextJieQi.name)) {
    const diffMin = (wallClockMs(nextJieQi._parts) - inMs) / 60000;
    if (diffMin > 0 && diffMin <= 30) {
      const until = diffMin < 1 ? '不足 1' : String(Math.floor(diffMin));
      warnings.push(
        '交节边界：' +
          calendar.datetime +
          ' 距下一节「' +
          nextJieQi.name +
          '」交节（' +
          nextJieQi.time +
          '）' +
          until +
          ' 分钟，尚未交节，月支仍按「' +
          branch +
          '」排盘；交节后月支才会变（输入秒按 0 处理）。'
      );
    }
  }
  return warnings;
}

// ---------------------------------------------------------------------------
// 研究模块（ESM）动态加载 + JSON 安全校验
// ---------------------------------------------------------------------------

let _vendorPromise = null;

function loadVendor() {
  if (!_vendorPromise) {
    _vendorPromise = import('./vendor/liuyao/liuyao.mjs').catch((err) => {
      _vendorPromise = null;
      throw new EngineError(
        '无法加载本地六爻规则模块 vendor/liuyao/liuyao.mjs：' +
          (err && err.message ? err.message : String(err)) +
          '。请确认 vendor/liuyao 已随项目复制完整（无需网络，Node 需支持 ESM 动态 import）。',
        'ENGINE_UNAVAILABLE'
      );
    });
  }
  return _vendorPromise;
}

/** 递归确认结果只含可 JSON 序列化的有限值：无 undefined / NaN / Infinity / 函数 / 循环引用。 */
function assertJsonSafe(value, path = '$', seen = new Set()) {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return;
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) {
      throw new EngineError('引擎输出含非有限数字（' + path + '=' + String(value) + '），拒绝输出。', 'INTERNAL_ERROR');
    }
    return;
  }
  if (Array.isArray(value)) {
    if (seen.has(value)) {
      throw new EngineError('引擎输出含循环引用（' + path + '），拒绝输出。', 'INTERNAL_ERROR');
    }
    seen.add(value);
    for (let i = 0; i < value.length; i += 1) {
      if (value[i] === undefined) {
        throw new EngineError('引擎输出数组含 undefined（' + path + '[' + i + ']），拒绝输出。', 'INTERNAL_ERROR');
      }
      assertJsonSafe(value[i], path + '[' + i + ']', seen);
    }
    seen.delete(value);
    return;
  }
  if (typeof value === 'object') {
    if (seen.has(value)) {
      throw new EngineError('引擎输出含循环引用（' + path + '），拒绝输出。', 'INTERNAL_ERROR');
    }
    seen.add(value);
    for (const key of Object.keys(value)) {
      if (value[key] === undefined) {
        throw new EngineError(
          '引擎输出对象含 undefined 字段（' + path + '.' + key + '），拒绝输出。',
          'INTERNAL_ERROR'
        );
      }
      assertJsonSafe(value[key], path + '.' + key, seen);
    }
    seen.delete(value);
    return;
  }
  throw new EngineError(
    '引擎输出含不可 JSON 序列化的类型 ' + typeof value + '（' + path + '），拒绝输出。',
    'INTERNAL_ERROR'
  );
}

/**
 * 仅展示层文案修正，不改变任何判断/规则。
 *
 * vendor/liuyao/liuyao.mjs 的 addChangeSignal 用 `${subject}化${relationLabel}` 拼标签，
 * 而 huitouRelation 的 label 里「化泄 / 化耗 / 化进神 / 化退神 / 化比和」本身已以「化」开头，
 * 于是世爻/应爻/官鬼/父母 动而化这些关系时会出现「世爻化化泄」「官鬼化化进神」等叠字。
 * vendor 文件与规则保持原样（不改 hash、不改判断），只把 label 和由 label 派生的
 * summary.*Labels 中重复的「化化」还原为单个「化」。detail 只用一次 relationLabel，无需处理。
 */
function dedupeHuaLabel(text) {
  return typeof text === 'string' ? text.replace(/化化/g, '化') : text;
}

function normalizeChangeLabels(analysis) {
  if (!analysis || typeof analysis !== 'object') return;
  if (Array.isArray(analysis.signals)) {
    for (const signal of analysis.signals) {
      if (signal && typeof signal === 'object' && typeof signal.label === 'string') {
        signal.label = dedupeHuaLabel(signal.label);
      }
    }
  }
  const summary = analysis.summary;
  if (summary && typeof summary === 'object') {
    for (const key of ['favorableLabels', 'cautionLabels', 'neutralLabels', 'infoLabels']) {
      if (Array.isArray(summary[key])) summary[key] = summary[key].map(dedupeHuaLabel);
    }
  }
}

// ---------------------------------------------------------------------------
// 核心：排盘 + 启发式说明
// ---------------------------------------------------------------------------

/**
 * 纯函数：六爻排盘与通用启发式标签。绝不抛出业务异常（都转为 {ok:false,error,code}）。
 * @param {object} input 见文件头输入说明
 * @returns {Promise<object>} {ok:true,module,engine,board,rule_tags,warnings,meta} 或 {ok:false,error,code}
 */
async function liuyao(input) {
  try {
    const validated = validateInput(input);
    if (validated.error) {
      return { ok: false, error: validated.error, code: validated.code || 'INVALID_INPUT' };
    }
    const { mode, lines, coinLines, time, timeSource, question, seed } = validated.value;

    const { calendar, prevJieQi, nextJieQi } = computeCalendar(time);

    let vendor;
    try {
      vendor = await loadVendor();
    } catch (err) {
      if (err instanceof EngineError) return { ok: false, error: err.message, code: err.code };
      throw err;
    }
    if (!vendor || typeof vendor.buildChart !== 'function' || typeof vendor.explainChart !== 'function') {
      return {
        ok: false,
        error: 'vendor/liuyao/liuyao.mjs 缺少 buildChart / explainChart 导出；请重新复制完整的 vendor/liuyao。',
        code: 'ENGINE_UNAVAILABLE',
      };
    }

    // 只向规则模块传 dayGanzhi / monthBranch（及 lines 或 字背 coins），不下传 time/date/question/seed。
    const buildInput = {
      values: lines.slice(),
      dayGanzhi: calendar.dayGanzhi,
      monthBranch: calendar.monthBranch,
    };
    if (coinLines) buildInput.coins = coinLines;

    let rawChart;
    let rawAnalysis;
    try {
      rawChart = vendor.buildChart(buildInput);
      rawAnalysis = vendor.explainChart(rawChart);
    } catch (err) {
      return {
        ok: false,
        error:
          '六爻规则模块计算失败（' +
          (err && err.message ? err.message : String(err)) +
          '）；输入已通过校验，请检查 vendor/liuyao 完整性与 dayGanzhi/monthBranch。',
        code: 'ENGINE_ERROR',
      };
    }

    // 深拷贝为纯 JSON 值，确保快照与模块内部状态隔离（不共享引用）。
    let chart;
    let analysis;
    try {
      chart = JSON.parse(JSON.stringify(rawChart));
      analysis = JSON.parse(JSON.stringify(rawAnalysis));
    } catch (err) {
      return {
        ok: false,
        error: '规则模块输出不是可 JSON 序列化的值：' + (err && err.message ? err.message : String(err)),
        code: 'ENGINE_ERROR',
      };
    }

    normalizeChangeLabels(analysis);

    // 在既有通用 chart/analysis 完全不变的前提下，生成确定性的专业盘解。
    // question 只用于关键词取用神，不进入 professional 文案回显。
    const professional = buildProfessional(chart, question);

    const warnings = boundaryWarnings(time, calendar, prevJieQi, nextJieQi);
    if (timeSource !== 'input') {
      warnings.unshift(
        '未提供 time：已按 Asia/Shanghai 当前时刻（UTC+08:00）' +
          calendar.datetime +
          ' 排盘；结果随调用时间变化，建议后端传入明确 time 以保证可复现。'
      );
    }
    if (time.hour === 23) {
      warnings.push(
        '子初换日：' +
          calendar.datetime +
          ' 在 23:00–23:59 内，日柱按次日（EightChar.setSect(1)=' +
          calendar.dayGanzhi +
          '）；月支仍按精确节令。'
      );
    }

    const meta = {
      schema_version: SCHEMA_VERSION,
      module: MODULE,
      engine: ENGINE_NAME,
      engine_version: ENGINE_VERSION,
      rule_version: RULE_VERSION,
      rule_set: RULE_SET,
      input_mode: mode,
      deterministic: timeSource === 'input',
      time_source: timeSource,
      timezone: TIMEZONE,
      utc_offset: UTC_OFFSET,
      supported_years: SUPPORTED_YEARS.slice(),
      calendarInput: { ...calendar.calendarInput },
      dayGanzhi: calendar.dayGanzhi,
      monthBranch: calendar.monthBranch,
      monthGanzhi: calendar.monthGanzhi,
      yearGanzhi: calendar.yearGanzhi,
      ziRule: ZI_RULE,
      monthRule: MONTH_RULE,
      calendar_basis: 'lunar-javascript@1.7.8（vendor 锁版）',
      rules_module: 'vendor/liuyao/liuyao.mjs',
      seed_provided: seed !== null,
      question_provided: question.length > 0,
      random_in_engine: false,
      professional: professionalMeta(),
    };

    const board = {
      chart,
      analysis,
      question,
      time: { ...calendar.calendarInput },
      calendar: { ...calendar, timeSource },
      seed: seed === null ? null : seed,
      professional,
    };

    const result = {
      ok: true,
      module: MODULE,
      engine: { name: ENGINE_NAME, version: ENGINE_VERSION, rule_set: RULE_SET },
      board,
      rule_tags: RULE_TAGS.slice(),
      warnings,
      meta,
    };

    assertJsonSafe(result, '$');
    return result;
  } catch (err) {
    if (err instanceof EngineError) {
      return { ok: false, error: err.message, code: err.code };
    }
    return {
      ok: false,
      error: '六爻引擎内部错误：' + (err && err.message ? err.message : String(err)),
      code: 'INTERNAL_ERROR',
    };
  }
}

// ---------------------------------------------------------------------------
// CLI
// ---------------------------------------------------------------------------

function cliError(error, code) {
  return { ok: false, error, code: code || 'INVALID_INPUT' };
}

/**
 * 解析并向 stdout 输出协议 JSON。
 * 返回退出码：0=已输出 JSON（含 ok:false）；2=内部异常兜底。
 */
async function runCli(argv) {
  const args = argv.slice();
  try {
    if (args.length === 1 && (args[0] === '--help' || args[0] === '-h' || args[0] === 'help')) {
      process.stdout.write(USAGE + '\n');
      return 0;
    }

    let rest = args;
    if (args.length > 0 && args[0] === 'liuyao') {
      rest = args.slice(1);
    } else if (args.length > 0 && !args[0].trim().startsWith('{') && args[0].trim() !== '') {
      process.stdout.write(
        JSON.stringify(
          cliError('未知子命令：' + args[0] + '。本 CLI 只支持：node oracle_liuyao.js liuyao（stdin JSON）；--help 查看用法。', 'INVALID_INPUT')
        ) + '\n'
      );
      return 0;
    }

    let text;
    if (rest.length > 1) {
      process.stdout.write(
        JSON.stringify(cliError('参数过多：只接受 `liuyao` 子命令，输入 JSON 从 stdin 或作为单个参数传入。', 'INVALID_INPUT')) + '\n'
      );
      return 0;
    } else if (rest.length === 1) {
      text = rest[0];
    } else {
      text = await readStdin();
    }

    if (typeof text !== 'string') text = String(text);
    text = text.replace(/^\uFEFF/, '');
    if (text.trim() === '') {
      process.stdout.write(
        JSON.stringify(
          cliError(
            'stdin 为空：请通过 stdin 传入 UTF-8 JSON（例如 {"mode":"manual","lines":[7,7,7,7,7,7],"time":{"year":2026,"month":12,"day":27,"hour":12,"minute":0}}）。',
            'INVALID_INPUT'
          )
        ) + '\n'
      );
      return 0;
    }

    let input;
    try {
      input = JSON.parse(text);
    } catch (err) {
      process.stdout.write(
        JSON.stringify(
          cliError(
            '输入不是合法 JSON：' + (err && err.message ? err.message : String(err)) + '。请确认 stdin 是单个 UTF-8 JSON 对象，无日志/多余文本。',
            'INVALID_JSON'
          )
        ) + '\n'
      );
      return 0;
    }

    const result = await liuyao(input);
    process.stdout.write(JSON.stringify(result) + '\n');
    return 0;
  } catch (err) {
    const fallback = cliError(
      '六爻 CLI 未预期异常：' + (err && err.message ? err.message : String(err)),
      'INTERNAL_ERROR'
    );
    try {
      process.stdout.write(JSON.stringify(fallback) + '\n');
    } catch (_) {
      // stdout 本身不可写时只能放弃。
    }
    return 2;
  }
}

function readStdin() {
  return new Promise((resolve, reject) => {
    let data = '';
    process.stdin.setEncoding('utf8');
    process.stdin.on('data', (chunk) => {
      data += chunk;
    });
    process.stdin.on('end', () => resolve(data));
    process.stdin.on('error', reject);
  });
}

if (require.main === module) {
  runCli(process.argv.slice(2))
    .then((code) => {
      process.exitCode = code;
    })
    .catch((err) => {
      process.stderr.write((err && err.stack ? err.stack : String(err)) + '\n');
      process.exitCode = 2;
    });
}

module.exports = {
  liuyao,
  RULE_TAGS,
  ZI_RULE,
  ENGINE_NAME,
  ENGINE_VERSION,
  RULE_SET,
};
