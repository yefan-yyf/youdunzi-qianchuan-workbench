# vendor/liuyao — 规则来源与改写记录

## 来源

- 六爻规则模块由上游独立研究于 2026-12-27 生成（原记录见冻结快照 `/tmp/youdunzi-final-audit-env-20261227` 的 `vendor/liuyao/`）。
- 规则依据公开传统京房纳甲口径：八宫世应、纳甲、六亲、六神、旬空、月建日辰、动变、伏神、六冲六合三合。
- 开发期曾与若干开源实现仅作盘面对拍；对拍库及研究快照不随本包分发，清单见 `NOTICE.md`。

## 迁移时的改写（2026-12-27）

1. 原求职场景的启发式文案、固定用神说明、免责声明改为通用「所问事项」表述。
2. `explainJobChart` 更名为 `explainChart`，`JOB_USE_SPIRITS` 更名为 `GENERAL_USE_SPIRITS`，`analysis.engine` 变为 `liuyao-heuristic`。
3. 上游自测 `test.mjs`（断言求职标签文案）未纳入本包；包内 `tests/` 以黄金向量和与原引擎的盘面对拍替代。
4. 算法、静态表、黄金向量未改动。

## 文件哈希

见 `INTEGRITY.json`（本包内文件的实际 SHA-256）。
