# vendor/qimen-dunjia — 只读第三方排盘内核

固定版本：**main @ `2cfdd1a4e09fa5613f65723c841c607b8a2a4eab`**（2026-10-30）
上游仓库：<https://github.com/arc119226/qimen_dunjia>

> package.json 里的 `version` 仍是 `3.1.0`，不代表这个 commit。研究报告 §2 指出 npm 3.1.0 旧于
> `main`、缺少 3.1.0 之后的中宫/守卫修复；本目录固定到 `main` 的 `2cfdd1a`。

## 许可

- 本包：MIT，Copyright (c) 2026 Arc. —— 原样保留于 `LICENSE`。
- `qimen.standalone.min.js` 内嵌 `lunar-javascript` **1.7.7**（MIT）；上游 `build.mjs` 生成的
  `THIRD-PARTY-LICENSES.txt` 原样随附（standalone 分发必须带）。见 `THIRD-PARTY-LICENSES.txt`。
- 本目录公开再分发时请同时保留 `LICENSE` 与 `THIRD-PARTY-LICENSES.txt`。
- `oracle_qimen.js` 自身的四柱/节气不依赖这里内嵌的 lunar 1.7.7，而是用项目既有的
  `vendor/lunar-javascript/lunar.js` 1.7.8（独立实例）；内嵌 1.7.7 仅服务排盘内核内部。

## 文件（原样复制，未修改）

| 文件 | 上游路径 | 字节 | sha256 |
| --- | --- | ---: | --- |
| `qimen.standalone.min.js` | `dist/qimen.standalone.min.js` | 408569 | `662668cdf75bfb432c385f21985887a08b679b378d918d8fce43ce01fdd7ecc5` |
| `LICENSE` | `LICENSE` | 1061 | `755492b998c35531be98e6af2f8f0ec8ff11281568b3d3a319d43f246f998147` |
| `THIRD-PARTY-LICENSES.txt` | `THIRD-PARTY-LICENSES.txt` | 1526 | `e8fb34fdc7674ea66598eba0b4bc70520046609798d4cec8aba3a1070d8b9136` |

上游 tarball（研究阶段缓存，不属于交付）：`/tmp/youdunzi-oracle-research/qimen/tarballs/qimen_dunjia-main.tar.gz`。
未纳入 `vendor/`：`test.js`、`patterns.js`（断语/解读，本项目只排盘）、高层自动定局与示例页面等。

## 用法与边界

- `oracle_qimen.js` 在 `vm` 沙箱中加载 standalone bundle（IIFE 暴露全局 `Qimen`），只调用排盘内核：
  `Qimen.generateQimenChart({年柱, 月柱, 日柱, 時柱, 局數, 陰陽})`，再用 `Qimen.chartToObject(chart)`；
  九星/八门/八神/天盘/地盘/旬空等取 `chartToObject` 的原字段。不调用默认按时间/茅山/置闰的快捷入口。
- **不用它自带的自动定局**：其默认“拆補”按交节后经过天数分元，不是本项目需要的符头拆补（报告 §1.3）。
  定局由 `vendor/bigfish-qimen` 的 `chaiBuJuByGanZhi` 完成，本包只接受显式四柱+局数+阴阳。
- `qimen.standalone.min.js` 自包含（含 lunar 1.7.7），离线可运行、无外部 npm 运行依赖；运行时不需要
  `node_modules`。`oracle_qimen.js` 只用 Node 内置 `vm` 读取它，不将其作为模块 `require`。
- 上游测试：研究报告 §2/§6/§9 记录其 `test.js` **105/105 通过**（Node v24.22.3 + lunar-javascript 1.7.7；
  1 项语料/引用类检查按上游逻辑跳过；覆盖值使入中、旬首入中、夜子时等）。**本任务未重测**，仅作为选型与
  许可/commit 说明存档；本项目新增验证见 `tests/test_oracle_qimen_engine.py` 与 `oracle_qimen.js` 文件头。

## 完整性

`INTEGRITY.json` 记录每个文件的 `bytes` 与 `sha256`；`oracle_qimen.js` 的 `engine.components[2]`
（`name: qimen-dunjia`、`version: 3.1.0+2cfdd1a`、`commit`、`source`、`sha256`）与本目录一致，
`tests/oracle_qimen_engine` 的 `VendorIntegrityTests` 会逐项核对。手工校验：

```bash
shasum -a 256 vendor/qimen-dunjia/qimen.standalone.min.js vendor/qimen-dunjia/LICENSE vendor/qimen-dunjia/THIRD-PARTY-LICENSES.txt
```
