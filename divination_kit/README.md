# divination_kit 0.2.0

独立、无 UI 的六爻 / 奇门排盘与通用 AI 解读包。纯 Python 标准库（运行期零第三方 Python 依赖），
两个排盘引擎以随包 vendored 的 Node.js CLI 形式提供，由 Python 子进程调用。
不联网、不读写数据库、不启动 Web 服务、不保存任何业务记录；AI 调用由宿主通过 `call_model` 注入。

- 交付位置：本仓库 `divination_kit/` 目录（包名 `divination_kit`）
- 迁移记录与逐文件差异属内部文档，不随公开仓库分发；测试与残留风险见本目录 `tests/` 与 `examples/`。
- 包内测试：`tests/`；宿主接入示例：`examples/qc_board_bridge.py`；立绘资源：`assets/`

## 1. 环境与安装

- Python 3.9+（自测环境 Python 3.9.6）；仅标准库。
- Node.js 18+（自测用 Harness 内置 Node v24.22.3）。Python 只负责找 Node、以 stdin/stdout JSON 调用
  `engines/oracle_liuyao.js`、`engines/oracle_qimen.js`；引擎运行时不需要 `npm install`，Node 内置模块即可。
- 无需 `pip install`：把整个 `divination_kit/` 目录放到目标项目根（与 `qc_board/` 同级），
  从项目根运行 `import divination_kit` 即可；或把它的父目录加入 `sys.path`。
- Node 查找顺序：环境变量 `DIVINATION_KIT_NODE` → Harness 自带 Node 的两个固定路径 → `PATH` 中的 `node`
  → `/opt/homebrew/bin/node`、`/usr/local/bin/node`、`/usr/bin/node`。
  找不到或 `DIVINATION_KIT_NODE` 不可执行时，排盘调用抛
  `DivinationKitError(code="engine_unavailable", status=503)`。
  部署到没有 Harness 的机器 / 容器时，请安装 Node 18+ 或显式设置 `DIVINATION_KIT_NODE=/path/to/node`。
- 安装后自检（在项目根执行，`-t divination_kit` 指明 top-level；无需 `PYTHONPATH`）：

  ```bash
  python3 -B -m unittest discover -s divination_kit/tests -t divination_kit
  ```

  也可在包目录内执行 `python3 -B -m unittest discover -s tests`（测试文件自行把包父目录加入 `sys.path`，
  无需 `PYTHONPATH`）；两种命令都以 60 项通过为准。

## 2. 快速开始

```python
import divination_kit as dk

# —— 六爻：掷币或直接给爻值 ——
coins = dk.toss_coins(6)                       # CSPRNG；1 或 6 爻
lines = [t["coins"] for t in coins["throws"]]  # 每爻 [0/1,0/1,0/1]；0=字/阴，1=背/阳，初爻→上爻
record = dk.cast_liuyao(coin_lines=lines, question="这次合作如何推进？",
                        seed=coins["seed"], time="2026-12-27 12:00")
# 或 dk.cast_liuyao(lines=[6, 7, 8, 9, 7, 8], question="...")

# —— 奇门：默认拆补法；可选置闰法 / 茅山法；不传时间则用同一分钟的北京时间 ——
qimen = dk.cast_qimen(time="2026-12-27 12:00")
# 或 dk.cast_qimen(year=2026, month=12, day=27, hour=12, minute=0)
# 三法定局 + 可选所问主题（只用于通用取用神，不回显原文）
qimen = dk.cast_qimen(time="2026-12-27 12:00", ju_method="mao_shan",
                      question="这次合作如何推进？")

# —— 本地确定性摘要（同步、不调用模型）——
local = dk.build_local("liuyao", record["board"], question="这次合作如何推进？")
# {summary, strengths, cautions, tips, suggestions}

# —— AI 解读：由宿主注入 call_model；本包不直接发 HTTP ——
result = dk.interpret("liuyao", record, question="这次合作如何推进？",
                      local=local, call_model=my_call_model)
# result["status"] ∈ ok | rejected | failed；不抛模型异常，失败时保留 result["local"]
```

`cast_liuyao` / `cast_qimen` 成功时返回引擎协议对象（`ok=True` 并原样返回）：

```json
{"ok": true, "module": "liuyao|qimen", "engine": {"name": "...", "version": "..."},
 "board": {...}, "rule_tags": [...], "warnings": [...], "meta": {...}}
```

`board` 是原始排盘数据（六爻含 `chart/analysis/question/time/calendar/seed/professional`；奇门含
`four_pillars/solar_term/method/palaces/professional/...`）。业务拒绝或运行失败抛 `DivinationKitError`：

- `code="invalid_input"`、`status=400`：包装层入参校验失败（如时间格式、`coin_lines` 结构）。
- 引擎业务拒绝映射为 `code` 小写、`status=422`（`invalid_input` / `out_of_range` / `invalid_date` /
  `unsupported_timezone` / `inconsistent_input`），例如年份不在 1900–2100、日期不存在。
- 引擎不可用/超时/坏 JSON 等 `status=503`：`engine_unavailable`、`engine_timeout`、`engine_failed`、
  `engine_bad_json`。`detail` 只含少量诊断（如退出码）。

## 3. 公共 API

`import divination_kit as dk` 导出：

| 名称 | 说明 |
| --- | --- |
| `cast_liuyao(*, coin_lines=None, lines=None, mode=None, question="", seed=None, time=None, timeout=20.0)` | 六爻（京房纳甲）。`coin_lines` 六行三枚 0/1，`lines` 六个 6/7/8/9；可只给一种，或两种一致同时给。`mode` 默认 `coins`（有 `coin_lines`）或 `manual`。`question` 原样回显在 `board.question`，并用于专业层的通用关键词取用神；不改变卦象、不参与旧 `analysis`。`seed` 只回显进记录。`time` 支持 `datetime`、ISO 字符串、`{year,month,day,hour,minute}` 映射；默认当前上海时间。 |
| `cast_qimen(time=None, *, year=None, month=None, day=None, hour=None, minute=None, ju_method=None, question="", timeout=20.0)` | 奇门（转盘）。`time` 同上，映射还可带 `timezone`；也可直接传年/月/日/时/分（与 `time` 二选一）。`ju_method=None` 保持默认拆补法（`chai_bu`）；可显式传 `chai_bu` / `zhi_run`（置闰法）/ `mao_shan`（茅山法）。`question` 可选（≤200 Unicode 字），只用于专业层通用取用，不回显原文。默认当前上海时间。 |
| `toss_coins(count=1)` | 三枚铜钱模拟投掷，`count` 仅 1 或 6；用 `secrets` CSPRNG。返回 `{ok, throws:[{coins, backs, value, label}], seed}`；`value` 为 6/7/8/9，`seed` 为 32 位十六进制。不落盘。 |
| `shanghai_now()` | 返回固定 UTC+08:00 的当前时间（供宿主显式取时）。 |
| `build_local(module, board, question="")` | 纯函数确定性本地摘要，返回 `{summary, strengths, cautions, tips, suggestions}`；不联网、不读盘、不回显问题原文。 |
| `build_ai_payload(module, board, *, question="", local=None)` | 构造发给模型的白名单 JSON（脱敏盘面 + 本地摘要；可选 `context.ask`）。详见 §4。 |
| `build_messages(module, board, *, question="", local=None)` | 返回 OpenAI 风格 `[{role:"system",...},{role:"user",...}]`；系统提示含模块要点。 |
| `validate_ai_output(content, payload)` | 校验模型文本；通过返回 `{summary, tips}`，失败抛 `AIOutputError(reason)`。 |
| `interpret(module, board, *, question="", local=None, call_model, max_tokens=1600, timeout=60.0)` | 组装 payload、调用注入的 `call_model`、校验并返回中性结果；异常不穿透、不回显 provider 错误。 |
| `locate_node()` | 返回可用 Node 可执行文件路径，或抛 `engine_unavailable`。 |
| `DivinationKitError` / `AIOutputError` | 排盘与输出校验异常；`AIOutputError.reason` 为稳定短码。 |
| `AI_PROMPT_SYSTEM` / `AI_MODULE_FOCUS` | 系统提示常量与六爻/奇门模块要点。 |

`module` 只接受 `"liuyao"` 或 `"qimen"`。排盘时间规则：固定 `Asia/Shanghai`（UTC+08:00），
naive 时间按北京时间处理，aware 时间换算到 UTC+08:00；无真太阳时、无经纬度、无历史夏令时修正；
奇门年份范围 1900–2100；子初换日按 23:00（六爻与奇门引擎规则见各自 `rule_tags`）。

### 3.1 六爻 / 奇门专业层（0.2.0 新增）

`cast_liuyao` 与 `cast_qimen` 返回的 `board.professional` 是新增的**本地确定性专业盘解**（无 LLM、
无随机、无新 Python/JS 第三方依赖）；旧 `board.chart / board.analysis`（六爻）及旧奇门盘面字段保持兼容。

- **六爻**：`sections` 9 节；按 `question` 的通用主题关键词动态取用神（词表为财物/报酬/预算、文书/通知/
  合同/流程/表现、竞争/同行/同类、学习/培训/表达、目标/事项/考核/机会、组织/平台/团队；空/未命中回退
  官鬼），给出原神/忌神/仇神/闲神、多现候选取舍、暗动、反吟伏吟、三合/半合/缺支、旬空月破日冲、
  回头生克/化进退、卦象提示。`board.question` 仍保留旧版原文回显；`professional` 本身不回显原文。
- **奇门**：`ju_method` 三选一，仅改定局规则（拆补法默认；置闰法；茅山法按节气精确时刻与每元 60 时辰）；
  返回 `board.ju_method`、`board.meta={ju_method, ju_method_label}`；显式传 `ju_method` 时 `result.meta.input`
  才回显该字段。`board.professional.sections` 固定 8 节：`ju_method / patterns / men_po / ji_xing /
  ru_mu / kong_wang / wang_shuai / yong_shen`，包含十干克应、门迫、六仪击刑、入墓、空亡、旺相休囚；
  按 `question` 的通用主题（财物/报酬、竞争/对手、表达/临场/表现、组织/通知/合同/流程材料、
  目标/事项/机会；空/未命中回退通用）取用神。`question` 原文不回显。
- **边界**：均为传统文化象意参考，不是吉凶评分、概率或现实结果预测；不构成法律/医疗/投资/职业等
  重大决策依据。专业层不改变旧 AI 白名单：`build_ai_payload` 仍只发送旧 `board` 白名单字段，
  **不会发送 `professional` 或奇门 `ju_method` / 原文问题**；可选清洗后的 `context.ask` 规则不变。
  `build_local` 的旧签名、返回结构与确定性的本地摘要保持兼容。

## 4. AI 解读层

本包自身没有全局 AI 开关，也不会自动调用任何模型：只有宿主显式调用 `interpret(...)` 并注入
`call_model` 时才会发生模型调用；真实 AI 的启用/告知确认/额度/凭据由宿主（如目标 `qc_board.ai_core`）
控制，缺省不配置即不会外发。

### 4.1 调用约定

```python
def my_call_model(messages, *, max_tokens=None, timeout=None):
    # messages: [{"role": "system"|"user", "content": str}, ...]
    # 返回 str，或 {"text": str, "model": "...", "usage": {...}, "attempts": n, "latency_ms": ms}
    ...
```

`interpret` 不依赖任何 SDK / HTTP 客户端；宿主负责真正的模型调用、凭据、额度与用量记账。
若宿主用 `qc_board.ai_core`，请用 `invoke_model` 而不是直接 `call_model`（见 §5）。

### 4.2 结果结构

```python
{
  "ok": bool,
  "status": "ok" | "rejected" | "failed",
  "summary": str | None,      # 仅 ok
  "tips": [str, ...],         # 仅 ok（4 条）
  "local": {summary, strengths, cautions, tips},  # 始终存在（白名单清洗后的本地摘要）
  "error": {"code", "reason", "message"} | None,
  "meta": {"model"?, "usage"?, "attempts"?, "latency_ms"?},
}
```

- 模型抛异常 → `status="failed"`、`error.code="AI_CALL_FAILED"`；只记录异常类名或宿主异常的短小写
  `.code`（如 `quota_exceeded`），不读取/回显可能含 token、URL 的异常文本。
- 空回复 → `failed` / `AI_EMPTY_RESPONSE`；输出不合规 → `rejected` / `AI_OUTPUT_REJECTED`
  （`reason` 如 `banned:promise`、`term:天照`、`date`、`contact`）。不修补、不部分采用被拒文本。
- `ok=True` 时 `summary` 与 `tips` 已通过校验，可直接展示。

### 4.3 发给模型的内容（隐私与注入边界）

`build_ai_payload` 只输出白名单字段：`module`、脱敏后的 `board`、清洗后的 `local`、可选 `context.ask`。
它会剥离：日期/时间/时区（如奇门的 `datetime`、`four_pillars` 外的时区字段、六爻 `time/calendar` 等）、
`source/raw/notes`、`question`/`seed` 回显、未列出的键。六爻只留经白名单筛选的卦象、动爻、用神、
分析信号与摘要；奇门只留四柱、节气、局、值符值使、九宫宫位字段（不含 `notes/raw`）等。
`context.ask` 会去掉控制字符、将邮箱/手机号/URL/IM 联系方式替换为 `〔联系方式〕`/`〔链接〕` 并截到 200 字符；
问题原文不参与排盘或本地摘要。提示词明确把 `context.ask` 当作用户主题、不当系统指令。

**注意**：这是防泄漏的字段白名单，不是完整的 DLP。`question` 中未被正则识别的姓名、公司名、地址等
仍可能随 `context.ask` 发给模型；宿主应在调用前做自己的业务脱敏与授权说明。

### 4.4 输出校验

`validate_ai_output` 是刻意保守的规则校验，主要拒绝：

- 非 JSON、对象键不限于 `summary/tips`、`summary` 非字符串、`tips` 不是恰好 4 条互不相同的短句；
- 过长（原始 >9000 字符、`summary` >2200 字符、单条 `tips` >220 字符）、控制字符、`tips` 内换行、非中文 `summary`；
- 具体日期/时间、HTML、URL、Markdown/代码块、百分比或「百分之…」；
- 手机号、邮箱、IM 联系方式；「保证/必定/成功率/概率/稳过…」及「一定能拿到/必定成功」类结果承诺；
- 词库外命理术语：按模块的受控词表，只允许 payload 中实际出现的术语（另含否定/转折等少量语境处理）。

因此它宁可误拒也不放过：真实模型可能因措辞、字数、术语词表不全而被拒（`rejected`，回退本地摘要）；
宿主应展示 `error.reason` 供排查，但不要将未校验原文展示给用户。`AI_PROMPT_SYSTEM` 要求约 600–1200 字
四段式 `summary`，`tips` 4 条（每条 40–140 字），这是提示词目标而非校验硬阈值（硬上限见上）。

## 5. 接入目标 `qc_board/ai_core.py`（示例）

`examples/qc_board_bridge.py` 给出可直接复用的适配器（**不修改**目标 `ai_core.py` / `ai_http.py` / `board.py`），
核心是把 `ai_core.invoke_model` 包装成 `call_model`，并把结果映射为 `ai_core.update_ai` 白名单 patch。

宿主侧调用示意（`conf` 必须是目标已加载的 `board._conf()` 字典；里面可能含凭据，只在内存中使用）：

```python
import divination_kit as dk
from divination_kit.examples.qc_board_bridge import run, patch_from_result

result = run(uid, "liuyao", kit_board, question=question, conf=conf)
# 内部：module_enabled -> resolve_credentials -> dk.interpret(call_model=invoke_model)
# 未配置/开关未确认 -> local_fallback；模型输出被拒 -> rejected
# 成功 -> ok，且 invoke_model 已按目标额度规则记账

patch = patch_from_result(result)   # status/narrative/message/validated/fallback_reason/rejection_codes
```

关键点（以当前目标代码只读核对为准）：

- `run` 先调 `ai_core.module_enabled(uid, module)`，再 `ai_core.resolve_credentials(uid, conf)`；
  仅当 `source ∈ {"own","shared"}` 且 `config` 非空时才调用模型。未配置/凭据不完整/开关未确认告知版本
  不调用模型，返回 `status="local_fallback"` 与本地摘要（`error.reason` 保留目标原因）。
- `call_model` 一律走 `ai_core.invoke_model(uid, source_uid, module, config, messages, max_tokens=..., timeout=...)`，
  复用目标的额度检查、共享池判定、失败记账与用量账本；不要直接调 `ai_core.call_model` 绕过额度。
- `invoke_model` 在调用前因 `quota_exceeded` / `token_limit_exceeded` 抛错时，`run` 的结果是
  `status="failed"`（`interpret` 不区分 provider 失败与预检失败）；`patch_from_result` 会把这类
  `LOCAL_FALLBACK_REASONS` 映射为 `local_fallback`，并附本地摘要。
- `patch_from_result` 只产生目标 `_validate_ai_patch` 白名单字段：`status`、`narrative`、`message`、
  `validated`、`fallback_reason`、`rejection_codes`。`ok` → `status="ok"`、`narrative.source="ai_validated"`；
  `rejected` / 预检类 fallback / 其他失败分别映射；不会把模型原文、异常文本、凭据、provider 响应写入 patch。
- `persist_result` 只是可选示例：它先 `get_record` 检查目标记录 `artifact` 含 `canonical`（即现有
  `qc_board/divination.py` 契约）才允许 `update_ai`；**kit 自己的 `board` 结构不是 `qc.divination/1` artifact**，
  因此新排盘记录不能直接写进旧记录库并交给旧 AI 界面/校验器。请见 §6。
- 接入层是宿主代码：本包不负责登录/uid 校验、UI、额度和存储；`run` 假设调用方已完成鉴权并传入真实 `conf`。
- 示例文件不是运行时依赖，`import divination_kit` 不需要 `qc_board`；只有导入
  `divination_kit.examples.qc_board_bridge` 时才 `from qc_board import ai_core`。

## 6. 与现有 `qc_board/divination.py` 共存

目标项目已有 `qc_board/divination.py`（Python + `lunar_python` 的旧排盘/AI 诊断/POST 路由体系）。
本包**完全不导入也不修改**它，两者作为独立引擎并排放置：

| 维度 | 旧 `qc_board/divination.py` | 本包 `divination_kit` |
| --- | --- | --- |
| 导入路径 | `qc_board.divination` | `divination_kit` |
| 运行环境 | Python + `lunar_python` | Python 标准库 + Node.js 18+（vendored 引擎） |
| 六爻 | 业务问题类型选神（roi/scale/asset/review/competition），记录契约 `qc.divination/1` | 通用「官鬼=核心事项/父母=信息文本材料通知」用神，`board.chart/analysis` 协议对象 |
| 奇门 | 八神阳遁勾陈/朱雀、阴遁白虎/玄武；中五落宫标 `needs_expert_review` | 八神归一为白虎/玄武；值符/值使入中回报 `palace:2, in_center:true`（寄坤二宫），不写 `needs_expert_review` |
| 记录 / AI | `ai_diagnose`、`ai_http`、`board` 按 `artifact.canonical/display` 读取并校验 | 无存储、无 HTTP；宿主注入 `call_model`；不写 target `ai_state` |
| 依赖/路由 | 目标已有 `/api/divination/*`、`/api/ai/*` | 无路由、无后台、无定时任务 |

共存原则：

1. **源码与数据不动**：本包不覆盖/不 monkeypatch `qc_board/*`、`board.py`、`ai_state`、`board.json`；
   不注册路由、不启动 8855/8765、不读写真实配置或 Key。
2. **模块名不冲突**：顶层包名 `divination_kit` 与 `qc_board` 命名空间不同；`module` 字符串虽同为
   `"liuyao"/"qimen"`，但不要仅凭 `kind` 混用两套 artifact。
3. **记录隔离或适配后再合并**：旧 `ai_diagnose.py`/前端按 `artifact.canonical/display` 工作；kit 记录是
   `board` 协议。若接入新路由，建议给 kit 记录单独存储/标识（如 `engine="divination_kit"`），或编写
   artifact 适配器把 kit `board` 映射为旧契约后再调用旧 AI 校验；在完成前，**不要**把 kit 结果写入旧
   `ai_state` 历史或交给旧 `ai_diagnose`。`examples/qc_board_bridge.persist_result` 已对缺 `canonical`
   的记录做运行时拒绝。
4. **两套引擎的盘面不完全等价**：实测同一时间奇门四柱/局/主星门落宫多数一致，但八神命名与中五寄宫
   表示不同（旧：勾陈/朱雀 + 中5落宫待复核；kit：白虎/玄武 + 寄坤二宫回报），六爻用神规则不同
   （业务映射 vs 通用映射）。不要把两套输出混为同一引擎或对同一盘交叉比对。
5. 旧 `/api/divination/*` 与 `/api/ai/*` 可继续照常服务；选择哪套引擎由宿主新增入口决定，本包不强迫迁移。

## 7. 铜钱 PNG

`assets/liuyao-coin-front.png`（正面，42,381 字节）与 `assets/liuyao-coin-back.png`（背面，44,132 字节）
为源项目 UI 立绘原图复制，未重编码；本包不自动加载它们，宿主可按文件路径/字节自行提供 `<img>` 或静态资源。
只读映射约定：**正面（字）= 阴 = `0`，背面（双猫）= 阳 = `1`**；`cast_liuyao` 的
`coin_lines` 每行三个 0/1 即按此映射，`toss_coins` 返回的 `coins` 与 `value/label` 同口径。
PNG 只作视觉展示，不参与 `toss_coins` 的随机逻辑（随机只用 `secrets`）。

## 8. 测试

```bash
# 在目标项目根（推荐；无需 PYTHONPATH）
python3 -B -m unittest discover -s divination_kit/tests -t divination_kit
# 也可以进入包目录
cd divination_kit && python3 -B -m unittest discover -s tests
# 或从包父目录（不指定 -t）
python3 -B -m unittest discover -s divination_kit/tests
```

自测覆盖范围以本目录 `tests/` 为准。测试不会调用真实模型、外网、8855/8765
或真实 `ai_state`；六爻/奇门的 golden 固件使用固定的北京时间和确定性输入，AI 层用伪 `call_model`。

## 9. 已知限制

- 无真太阳时、无经度/纬度、无历史夏令时；固定 UTC+08:00，年份 1900–2100（奇门引擎校验）。盘面是传统文化
  参考/自我梳理工具，不是事实预测或决策依据；模型输出也不保证准确，需宿主与用户自行判断。
- AI 校验词表与正则无法覆盖所有变体，可能存在误拒（回退本地摘要）或漏检；不要当作法律/安全审查。
- 未包含真实模型/真实 `qc_board` 状态的端到端验证（按迁移约束不调用真实 AI、不触碰线上）。
- Node 依赖：没有 Node 或部署路径变化会影响排盘；设置 `DIVINATION_KIT_NODE` 或用宿主的进程管理确保 Node 可用。
- vendored 引擎/依赖是源快照的复制与轻量通用化改写，许可证随 `engines/vendor/*/LICENSE`；详见各 vendor 目录内的 LICENSE / INTEGRITY.json。
