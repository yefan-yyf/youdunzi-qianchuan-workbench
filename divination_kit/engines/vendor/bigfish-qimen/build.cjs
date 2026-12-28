'use strict';
/*
 * build.cjs — 由上游未改动的两个 .ts 文件生成自包含 CommonJS 副本
 * dist/bigfish-chaibu.cjs。
 *
 * 运行时不需要 TypeScript/Node 类型剥离：只加载生成的 CJS。
 * 本脚本仅在升级 vendor 时手动运行（node build.cjs），使用 Node 24 的
 * module.stripTypeScriptTypes() 去掉类型注解，再把两个 ESM 模块拼成一个 CJS。
 * 上游文件保持逐字节原样（见 INTEGRITY.json / VENDORING.md）。
 */
const fs = require('node:fs');
const path = require('node:path');
const { stripTypeScriptTypes } = require('node:module');

const ROOT = __dirname;
const SRC = path.join(ROOT, 'src', 'engines');
const OUT = path.join(ROOT, 'dist', 'bigfish-chaibu.cjs');

function toCjsBody(file) {
  const ts = fs.readFileSync(path.join(SRC, file), 'utf8');
  let js = stripTypeScriptTypes(ts, { mode: 'strip' });
  js = js.replace(/^\s*import\s+[^;]+;\s*$/gm, '');
  js = js.replace(/^\s*export\s+(?=function|const|let|var|class)/gm, '');
  js = js.replace(/\bexport\s*\{[^}]*\};?/g, '');
  return js.trim();
}

// 两个上游模块各自声明了同名常量（YANG_DUN_TABLE / YIN_DUN_TABLE 等），
// 不能直接拼在同一作用域；各自包进函数作用域并返回导出。
const maoshan = toCjsBody('maoshan.ts');
const chaibu = toCjsBody('chaibuquju.ts');

const header = [
  '/*!',
  ' * bigfishmarquis-qimen 拆补定局 — 自包含 CommonJS 生成物（离线、无外部依赖）',
  ' * 上游: https://github.com/perfhelf/bigfishmarquis-qimen',
  ' * 固定 commit: 6112b3937d7fcaa2ab0a34aec2a52f74e2effe6c (package 1.0.0)',
  ' * 源文件: src/engines/chaibuquju.ts + src/engines/maoshan.ts（上游原文见 ../src/engines/）',
  ' * 许可: MIT，Copyright (c) 2026 BigFishMarquis (鲲侯)，见 ../LICENSE',
  ' * 生成: node vendor/bigfish-qimen/build.cjs（Node 24 stripTypeScriptTypes，去除类型并合并模块）',
  ' * 仅暴露 chaiBuJu / chaiBuJuByGanZhi / isYangDunTerm；算法逻辑未作改动。',
  ' */',
  "'use strict';",
  '',
].join('\n');

const body = [
  header,
  '// ─────────────── src/engines/maoshan.ts ───────────────',
  'const __maoshan = (function () {',
  maoshan,
  '  return { isYangDunTerm, maoShanJu };',
  '})();',
  'const { isYangDunTerm } = __maoshan;',
  '',
  '// ─────────────── src/engines/chaibuquju.ts ───────────────',
  'const __chaibu = (function () {',
  chaibu,
  '  return { chaiBuJu, chaiBuJuByGanZhi };',
  '})();',
  'const { chaiBuJu, chaiBuJuByGanZhi } = __chaibu;',
  '',
  'module.exports = { chaiBuJu, chaiBuJuByGanZhi, isYangDunTerm };',
  '',
].join('\n');

fs.mkdirSync(path.dirname(OUT), { recursive: true });
fs.writeFileSync(OUT, body, 'utf8');
console.log('wrote', path.relative(ROOT, OUT), Buffer.byteLength(body), 'bytes');
