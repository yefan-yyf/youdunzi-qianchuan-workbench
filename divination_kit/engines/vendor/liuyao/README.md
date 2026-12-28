# vendor/liuyao — 京房六爻纳甲规则模块（通用化改写版）

本目录是 `divination_kit` 随包复制的六爻规则引擎。运行时不联网、不摇随机数、不输出概率。

## 文件

| 文件 | 说明 |
| --- | --- |
| `liuyao.mjs` | 纯 ESM 规则引擎（`LIUYAO_VERSION = '1.0.0'`）；导出 `buildChart`、`explainChart`、`coinGroupToYao`、`valuesFromCoins`、`getXunKong`、`getLiushen` 等 |
| `hexagram-table.json` | 64 卦静态表（与上游逐字节一致） |
| `test-vectors.json` | 6 个黄金向量（与上游逐字节一致，供包内测试对照） |
| `NOTICE.md` / `LICENSE` / `INTEGRITY.json` | 来源说明、许可、文件哈希 |

上游来源、复制与改写清单见包根目录 `HANDOFF.md`。

## 口径

- 字 = 阴，背 = 阳；一背两字 = 少阳(7)，两背一字 = 少阴(8)，三背 = 老阳(9)，三字 = 老阴(6)。
- `bits` 与 `values` 均按「初爻 → 上爻」排列；六亲以本卦宫五行为「我」，变卦六亲仍按本卦宫。
- 六神按日干起、初爻→上爻；空亡按日柱旬空；月建按精确节令；日柱按子初换日 23:00。
- 通用用神取象（`GENERAL_USE_SPIRITS`）：官鬼 = 所问事项的核心对象/推进条件；父母 = 信息/文本/材料/通知；世 = 自己；应 = 对方或外部环境。
- `explainChart(chart)` 的 `signals[].tone` 仅 `favorable / caution / neutral / info`；`summary` 只有标签计数与免责声明，没有概率、总分、吉凶断语或结果预测。

## 迁移改写说明

为让引擎脱离原求职场景，本包只改写了启发式标签的文案、用神取象说明、内部函数名与注释：

- `explainJobChart` → `explainChart`；`JOB_USE_SPIRITS` → `GENERAL_USE_SPIRITS`；
- `analysis.engine` 由 `liuyao-job-heuristic` 改为 `liuyao-heuristic`；
- 文案中的职位/录取/招聘/面试等措辞改为「所问事项/核心事项/目标/对方或外部环境/沟通」等通用表述；
- 排盘算法、64 卦表、纳甲/六亲/六神/世应/动变/伏神/月日关系逻辑未改动。

因此 `chart`（盘面事实）与原版逐字段一致；`analysis` 的 `signals` 的 id/domain/tone/label/positions 与 toneCounts 一致，仅 detail 文本不同。

## 许可

本目录规则引擎为原创独立实现（MIT，见 `LICENSE`）；第三方对拍库未随运行时分发，详见 `NOTICE.md`。
