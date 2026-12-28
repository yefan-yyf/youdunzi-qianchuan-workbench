# vendor/bigfish-qimen — 只读拆补定局引擎

固定版本：**main @ `6112b3937d7fcaa2ab0a34aec2a52f74e2effe6c`**（package version `1.0.0`，上游无 tag/release）
上游仓库：<https://github.com/perfhelf/bigfishmarquis-qimen>
许可：MIT，Copyright (c) 2026 BigFishMarquis (鲲侯) —— 原样保留于 `LICENSE`。

## 只复制了用到的两个引擎文件（逐字节原样，未修改）

| 文件 | 上游路径 | 字节 | sha256 |
| --- | --- | ---: | --- |
| `src/engines/chaibuquju.ts` | `src/engines/chaibuquju.ts` | 5518 | `265426ed0ab1ad9614d938d7e0cf675a7a744622fda092dbf63894157dbd7e02` |
| `src/engines/maoshan.ts` | `src/engines/maoshan.ts` | 2735 | `da74acdbef5592e32a968b1455f2858694ac6ea6a9224919f9b0a61de08e7865` |
| `LICENSE` | `LICENSE` | 1080 | `2d226077757b257cddca3685f4c565d3f060fb63004a903e99299f9b3aab066b` |

`chaibuquju.ts` 仅 `import { isYangDunTerm } from './maoshan'`；`maoshan.ts` 提供 `isYangDunTerm` 与
`maoShanJu`（后者本项目不用）。上游其余文件未纳入：`shiJiaGenerate` 等（只作研究阶段对拍参考）、
`rijia.ts`（依赖未安装的 `lunar-typescript`）、示例/数据等。上游 **无测试**；本项目测试见
`tests/test_oracle_qimen_engine.py`。

## 自包含副本（生成物）

- `build.cjs`：用 Node 24 的 `module.stripTypeScriptTypes` 去掉两个 `.ts` 的类型注解并删掉 ESM 的
  `import`/`export`，把两个模块各自包进函数作用域（避免同名常量冲突），合并为 CommonJS：
  `dist/bigfish-chaibu.cjs`。**只暴露** `{ chaiBuJu, chaiBuJuByGanZhi, isYangDunTerm }`，算法未改动。
  - 升级 vendor 时运行：`node vendor/bigfish-qimen/build.cjs`（仅生成 `dist/bigfish-chaibu.cjs`）。
  - 生成工具：Node **v24.22.3**；运行时不需要 TypeScript，不引入任何外部运行依赖。
- `dist/bigfish-chaibu.cjs`：9364 B，sha256
  `751455122347314e8c8a7bf773f4381fb05a934c7b2a41a152085fafa14a8954`（`oracle_qimen.js` 的
  `engine.components[1]` 记录同一 hash）。

## 用法与关键口径（23:00 子初换日）

`oracle_qimen.js` 调：

```js
chaiBuJuByGanZhi(term, dayGan, dayZhi, hour)
```

- `term`：`lunar-javascript getPrevJieQi(false)` 的上一节气名（按精确交节时刻；如“立春”）。
- `dayGan` / `dayZhi`：**sect2 未换日**的日柱天干/地支（23:00 后仍是当日日柱）。
- `hour`：0–23。**hour >= 23 时 bigfish 自己加一天**（内部按次日日柱取符头定局），因此
  “sect2 未换日 + hour>=23 让 bigfish 加一天”与 sect1 的 23:00 子初换日四柱口径等价；
  两者不能同时用“已换日的 sect1 日柱 + hour=23”（会多加一天）。`tests/test_oracle_qimen_engine.py`
  的 `test_zi_hour_switch_and_sect2_equivalence`、`test_golden_matrix` 的 23:00/23:30 行固定此行为。
- 报告 §3.2 缓存坑：lunar/EightChar 每次需独立实例；`oracle_qimen.js` 建两个独立 lunar 实例
  （`sect1` 用于输出四柱、`sect2` 用于取未换日日柱）。
- 不用 bigfish 的 `shiJiaGenerate` 作为主盘；它是研究阶段单库对拍的参考。

## 核对结果（摘要）

- 研究阶段（报告 §4.4）：bigfish 单库 `shiJiaGenerate` 与 `qimen-dunjia` 复合盘 2026 每 2 天 × 4 时辰共
  **732/732 零差异**。
- 本实现（2026-12-27，研发验证脚本，不随交付）：1900–2100 每 37 天 × 5 时辰 9,925 例；全量每天 4 时辰
  共 **293,656 例**与独立 hybrid 参考实现逐字段一致（0 差异）；负向对照（人为改一星）能检出。
  `oracle_qimen.js` 的测试与结果摘要见 `tests/test_oracle_qimen_engine.py` 与交付报告。
- 用户指定金标（2026-12-27 11:30 等 18 组）见测试 `GOLDEN` 表；其中 2026-02-04 05:00 的真值是
  值符天任入中寄坤 2，不是 10:00 的“天任 9 离 / 生门 4 巽”。

## 完整性

`INTEGRITY.json` 记录上游源文件/许可证的 `bytes`+`sha256`、生成物与生成器；`oracle_qimen.js` 的
`engine.components[1]`（`commit`、`upstream_files`、`sha256`、`artifact`）与本目录一致，
`VendorIntegrityTests` 逐项核对。手工校验：

```bash
shasum -a 256 vendor/bigfish-qimen/src/engines/chaibuquju.ts vendor/bigfish-qimen/src/engines/maoshan.ts vendor/bigfish-qimen/dist/bigfish-chaibu.cjs vendor/bigfish-qimen/LICENSE
```
