# NOTICE · vendor/liuyao

本目录的运行时文件（`liuyao.mjs`、`hexagram-table.json`、`test-vectors.json`）
是**独立实现/独立整理的规则与测试数据**，不包含任何第三方项目的源码或数据副本：

- 京房八宫、世应、纳甲、六亲、六神、旬空、六冲六合三合等均为传统公开规则；
- 64 卦表与 6 个黄金向量由上游独立研究在 2026-12-27 生成，
  并用下列开源库**仅作开发期对拍**；
- 对拍库及其仓库快照不在产品运行时中（调研时的 `repos/`、`.venv*` 未复制进本目录）。

## 开发期对拍来源（不随运行时分发）

| 项目 | 许可 | commit | 用途 |
| --- | --- | --- | --- |
| [wangsquirrel/divicast](https://github.com/wangsquirrel/divicast) | MIT | `15df8bbd16d5fb1923a316de41340a8143682f11`（v0.3.0） | 六爻盘面对拍（月/日关系、旬空、伏神、向量） |
| [songgoldenwind-crypto/liuyao-skills](https://github.com/songgoldenwind-crypto/liuyao-skills) | MIT | `d3f4575d449c0872aac23a04fbd80e5f690506e6` | 64 卦数据/盘面字段对拍 |
| yaomancy | Apache-2.0 | 见 REPORT.md §6 | 64 卦静态盘与向量对拍 |
| [kentang2017/ichingshifa](https://github.com/kentang2017/ichingshifa) | MIT | `6526fe475b48d5daea99393fb2fa238aff8b9c9e` | 仅八宫规则旁证；其四世卦世应表有误，未用作真值 |
| [HenryCoo/liuyao-paipan](https://github.com/HenryCoo/liuyao-paipan) | MIT | `0d48302bdbf42851f182be84e0bbf4928ea9eee5` | 仅集成方式参考；内核与上游同源，不作为独立对拍 |

以下项目**无 LICENSE 或字背口径与用户要求相反**，仅阅读规则说明，**未复制任何代码/数据/表**：

- [weihus/liuyao](https://github.com/weihus/liuyao)（无 LICENSE，保留所有权利；字背口径与用户一致，仅规则参考）
- [ikan-source/LiuYao](https://github.com/ikan-source/LiuYao)（无 LICENSE；字=阳/背=阴，与用户指定相反，不采用）

第三方名称与链接仅为来源说明；其许可证/版权归各自作者所有。本目录内的许可证是项目
自身原创内容的 MIT 许可（见 `LICENSE`），不是上述第三方代码的再许可。

规则口径与迁移改写记录见本目录 `README.md`、`REPORT.md` 及包内 `HANDOFF.md`。
