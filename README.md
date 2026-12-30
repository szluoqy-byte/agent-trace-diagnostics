# 天罗智能轨迹诊断

面向 Agent 的轨迹诊断工作台。结果质检根据轨迹提出业务结果建议，给出成功依据、失败偏差或待补证据。用户采纳后可以直接新建诊断。业务失败轨迹按 Fast、Standard、Deep 选择诊断引擎，支持中文和英文提示词。业务成功轨迹由 TRACE-S 评估执行效率与异常恢复。 [各引擎算法架构](docs/architecture.md#算法架构)

用户从**轨迹库 → 沿用业务验收或确认质检建议 → 创建诊断任务 → 查看证据与复核**完成诊断。任务详情保留当前分析结果和配置，多引擎结论可在单条轨迹详情对照。 [系统架构](docs/architecture.md)

## 启动

需要 Python 3.11+、Node.js 20.19+ 和 pnpm。

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
cp .env.example .env
cd frontend
pnpm install --frozen-lockfile
pnpm build
cd ..
bash scripts/start.sh
```

访问 http://127.0.0.1:8017 。在「系统设置 → 诊断分析模型配置」添加并测试 OpenAI 兼容模型，可在单个模型配置中设置运行参数并设为默认。环境变量中的连接会显示为「环境配置」。Playground 模型连接独立管理。可从轨迹带入一次模型请求，编辑消息、预览参数并对比多次返回，详见 [Playground 调试](docs/user-journey.md#playground-调试)。

诊断模型和 Playground 模型可分别选择「非流式」（默认）或「流式」。流式连接使用 Chat Completions 的 SSE 接口，工作台收齐分片后展示结果。详见[系统设置](docs/user-journey.md#系统设置)。

为兼容自签名证书和私有 CA，模型 HTTPS 请求默认跳过服务器证书和主机名校验。请仅在可信网络中使用此默认值。需要验证服务端身份时，在 `.env` 中设置 `TRACELENS_MODEL_VERIFY_SSL=true` 并重启服务。

开发模式使用 `bash scripts/dev.sh`，Vite 地址为 http://127.0.0.1:5173 。

从其他设备访问时，使用以下命令监听所有网卡，再通过服务器的实际 IP 或域名打开工作台。

```bash
.venv/bin/python -m uvicorn tracelens.main:app --no-access-log --host 0.0.0.0 --port 8017
```

### Windows PowerShell

在仓库根目录运行以下命令。`.env` 使用 UTF-8 编码，已有配置会保留。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[test]'
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
Push-Location frontend
pnpm.cmd install --frozen-lockfile
pnpm.cmd build
Pop-Location
.\scripts\start.ps1
```

Windows 上监听所有网卡时，运行 `.\.venv\Scripts\python.exe -m uvicorn tracelens.main:app --no-access-log --host 0.0.0.0 --port 8017 --loop none`。

## 使用

先在轨迹库导入真实执行记录。系统识别入口 Agent，在预览中填写一次「Agent 版本」即可应用到全部待标注轨迹。混合文件可点击「分别设置」，按 Agent 或任意勾选范围填写。版本不确定可留空，之后可点击轨迹行中的版本单独补充，也可勾选轨迹后点击「更多 → 批量设置版本」。

导入后点击「一键分析」，确认 Agent 和版本即可启动[完整分析](docs/user-journey.md#按版本一键分析)。系统按整个版本执行结果质检、轨迹诊断、共性挖掘和改进建议。默认自动写回符合采纳条件的质检结果并执行到底，启动前可勾选需要暂停的阶段。进度和结果统一在「分析任务」查看。

在任务列表或详情页点「终止」并确认，即可停止排队中、执行中的任务或等待确认的完整分析。已完成的结果会保留，本轮不可恢复。重新发起诊断会运行当前算法，完整分析保留仍有效的人工复核决定。详见[终止与重启处理](docs/task-reliability.md#主动终止任务)。

外部系统可调用 [北向批量导入接口](docs/northbound-api.md) `POST /api/northbound/v1/traces/batch-import`，一次提交 JSON 或多个文件，直接写入轨迹库并获取逐条入库结果。每批最多 50 条，支持按内容去重。

按 Agent 版本结合原始轨迹和已有诊断挖掘共性问题，再从问题证据生成改进建议。在外部改完 Agent 后，导入新版本的执行记录。进入「质量看板」，选同一 Agent 的两个版本，查看问题复现、改善和回退用例。参见[质量看板与版本验证](docs/quality-tracking.md)。

从左侧导航的「轨迹库」可跨任务筛选已有轨迹、查看原文和历史诊断，也可跨页勾选轨迹新建分析任务。保存任务时写入的轨迹会直接出现在库中。

在轨迹库或分析任务中打开单条轨迹，进入「执行记录 → 下载原始轨迹」。批量 JSON、JSONL 和 CSV 按当前轨迹导出，GDEClaw 下载含附件的完整 ZIP。历史记录的可下载内容取决于导入时保留的原文，详见[下载说明](docs/trajectory-adapters.md#原始轨迹下载)。

在轨迹库勾选轨迹，点击表头上方的「新建任务 → 结果质检」。已有失败偏差说明、成功或未知轨迹的业务结果分析时，系统自动跳过整条轨迹。仅有成败标签的轨迹仍可检查。核对范围并启动后，按「建议失败」「建议成功」「待补证」查看结果，对照目标、实际交付、偏差影响和原文。点击「采纳并新建诊断」将结果与分析写入轨迹库，进入诊断配置。证据不足或原标签冲突时需先核对。详见[结果质检用户旅程](docs/user-journey.md#从轨迹库发起结果质检)和[证据核验规则](docs/algorithms/inspection.md)。

在「共性问题」选择 Agent 和版本。点「开始共性挖掘」即可使用模型，对有原文的轨迹提取执行行为。已有有效诊断的轨迹保留主结论，同时从原文查找需单独处理的偏差。同一条轨迹在同一问题下只计一次。业务成功、失败、未知都能参与，无需先做质检或诊断。新增轨迹或补充诊断后，点「更新共性问题」即可沿用已有结果，单例再次命中会升为共性问题。证据没变时直接查看原清单。需要重新判断时，在「更多」选择局部重新归组或全量重建，核对差异后再发布。诊断任务与质量看板入口也按完整版本分析。问题详情中的「调用对照」可展开核对同版本的成功与失败样本、后续返回和原始步骤。生成建议、跟踪问题都使用同一份清单。历史失败模式分析仍可查看和导出。

1. 在分析任务页选择「新建任务 → 轨迹诊断」，上传 DeepAgent、OTel GenAI、AMS_NOCCowork、AMS_TroubleshootingAgent 的 JSON / JSONL、[Langfuse JSON、JSONL 和 CSV](docs/trajectory-adapters.md#langfuse-导出轨迹) 或 GDEClaw ZIP。也可从轨迹库选择已有轨迹。
2. 检查逐文件校验结果，排除错误文件，补齐未知业务结果。上传不调用模型，可保存草稿，或创建并开始分析。不同格式可混合使用。
3. 在任务详情查看业务结果、诊断进度和人工复核。轨迹默认每页 10 条，可切换 20 / 50 条；跨页保留勾选，表头只全选本页，更改筛选会回到第一页并清空勾选。
4. 在单条详情的「综合分析」查看总览和各引擎结果。标准双路、深度三路先定位再解释，优先复用同一步的原文与分析。点击关键失败步骤或原文可跳转到执行记录。双路还可回查上游辅助候选，只在人工修改结论后改变所选步骤。支持在筛选范围内跨页切换上一条 / 下一条，返回时定位到当前轨迹所在页。
5. 有重复失败时，先核对归因并点击「共性挖掘」，从问题详情生成改动和回归验证建议。业务成功的轨迹自动进入 TRACE-S，在「过程质量评估」查看执行效率、异常恢复和对应的调用证据。
6. 确认、修改或驳回结论并记录验证计划，导出单条 Markdown / JSON、官方原始输出，或整轮及所选轨迹的 JSON。
7. 「重试失败」重试当前分析的失败项并保留请求历史。「重新分析」使用当前配置更新任务结果。复制任务可复用轨迹数据。

改进建议适用于已定位关键步骤的业务失败轨迹。应用建议前请人工核对并验证效果。详见[共性挖掘与改进建议](docs/feedback.md)。

## 算法基准

固定官方提交 `5b04f98b1995ec758d9aba70940d17bb7d2d169b`，源码和 MIT 许可证随项目保存，校验清单为 `backend/tracelens/_vendor/trajdebug/UPSTREAM.json`。

- Stage A：逐消息三粒度压缩。
- Stage B：逐步错误触发检测。
- C Phase 1：错误实例聚类。
- C Phase 2：承诺强度、有效起点、修复和终局联系。
- C Phase 3：关键失败归因，保留官方默认 LLM 裁决与回退。
- 历史单轨迹报告保留原有改进指令与反馈数据，可只读查看和导出。

后台沿用固定上游的五阶段，工作台负责轨迹适配、提示词语言、进程隔离、用量记录和结果投影。算法变更及其验证见 [TrajDebug 算法优化维护日志](docs/algorithm-optimization-log.md)。

## 输入与配置

离线评估使用以下官方统一格式。工作台上传使用 DeepAgent、OTel GenAI、[Langfuse JSON、JSONL 和 CSV](docs/trajectory-adapters.md#langfuse-导出轨迹)、GDEClaw 或 [AMS 轨迹](docs/trajectory-adapters.md#ams-会话导入)。

```json
{
  "messages": [
    {"step": 0, "role": "user", "content": "先查询，不要提交退款", "judgable": false},
    {"step": 1, "role": "assistant", "content": "create_refund()", "judgable": true}
  ],
  "metadata": {
    "dataset": "custom",
    "task_id": "example",
    "task_description": "先查询，不要提交退款",
    "reward": 0,
    "annotation": {},
    "extra": {}
  }
}
```

离线路径保留原生 `judgable`、`compress_role` 和 `metadata.extra.agent_framework_description`。工作台新建轨迹诊断任务时需要补齐未知的业务结果。人工标注独立用于评估。

收到打包的 DeepAgent 文件时，先在本地解压，再选择独立文件导入。ZIP 入口仅用于 GDEClaw。

工作台支持 **DeepAgent 轨迹 JSON / JSONL**、**OTel GenAI 的 OTLP JSON / JSONL**、[Langfuse JSON、JSONL 和 CSV](docs/trajectory-adapters.md#langfuse-导出轨迹)、[**AMS_NOCCowork 与 AMS_TroubleshootingAgent JSON / JSONL**](docs/trajectory-adapters.md#ams-会话导入) 和 **GDEClaw ZIP**，可在新建任务或轨迹库中混合上传。适配层保留原始 span 或事件，并生成统一的调用展示数据、诊断消息和证据映射。TrajDebug 在后台消费通过统一格式校验的消息序列。标准 JSON / JSONL 用于离线评测和回归，历史轨迹可继续查看和复用。OTel 的具体采集要求见 [OTel GenAI 接入说明](docs/otel-genai.md)。

导入 GDEClaw 时上传 ZIP 归档。事件 JSONL 可以放在 ZIP 根目录，也可以放在外层会话目录（如 `0000/events.jsonl`）。解析器优先从事件文件同目录的 `_blobs/` 查找正文，未提供该目录的文件时使用 ZIP 根目录的 `_blobs/`。事件文件以带 `root_session_id` 的 `session.header` 开始，适配器按 `seq` 建立诊断步骤和调用索引，并记录 JSON 或 Gzip JSON blob 的来源。按文件名定位，带有截断标记的引用需能唯一匹配，`events_template.jsonl` 的脱敏模板还支持已知类型别名。每个 ZIP 按内容标识保存一次。导入时保存索引及任务目标，诊断运行和报文查看按需解析正文。诊断输入保留原步骤编号并去重重复内容，历史报告保留生成时的输入和证据位置。无法还原的位置有缺失标记，原始引用和无对应位置的文件可在 ZIP 中核验。

已入库的历史 GDEClaw JSONL 可继续查看和分析。单个 GDEClaw ZIP 的解压总量上限为 40 MiB。每批 GDEClaw ZIP 的原始归档、事件数据和索引合计默认最多 1 GiB，可通过 `TRACELENS_GDECLAW_IMPORT_MAX_MIB` 配置。诊断前需补齐独立的业务结果。

已保存 ZIP 的轨迹可在「调用列表」或「诊断步骤」打开「查看完整报文」。该视图按事件展开可关联的 blob 和同一会话中的原始消息引用，包含工具定义、模型配置等调用摘要之外的字段。原始事件与 ZIP 下载保留采集时的数据。GDEClaw 的模型调用可以带入 Playground，按调用还原已采集的消息、工具定义和配置，并预览、下载原始请求和响应。按采集字段重建或无法直接带入的内容会单独标识。

两种 span 来源共用「调用时序」「调用列表」「诊断步骤」。有有效起止时间时默认打开时序，父调用在子调用前展示，同层按开始时间排序。列表与时序共用调用编号，输入和输出在同一调用详情内。诊断编号沿用算法消息顺序，支持从证据跳到原文和对应调用。缺少 span 的历史记录直接展示诊断步骤。

轨迹文件支持 UTF-8（可带 BOM）及带 BOM 的 UTF-16。

| 环境变量 | 用途 | 默认 |
|---|---|---|
| OPENAI_BASE_URL | 环境配置的 OpenAI 兼容接口 | 空，可在系统设置添加模型 |
| OPENAI_API_KEY | 云端密钥；无鉴权本地服务可留空 | 空 |
| DIAG_MODEL | 环境配置的模型标识 | 空，可在系统设置添加模型 |
| DIAG_STREAM | 环境配置是否使用流式响应，工作台保存的环境设置优先 | false |
| TRACELENS_MODEL_VERIFY_SSL | 是否对所有模型 HTTPS 连接校验服务器证书和主机名 | false |
| DIAG_CONCURRENCY | 同时诊断的轨迹数 | 2 |
| DIAG_LLM_CONCURRENCY | 工作台共享的模型请求并发 | 8 |
| DIAG_MAX_TOKENS | 模型输出上限 | 32768 |
| DIAG_CLUSTER_JSON_MODE | 聚类阶段强制 JSON（默认关闭以兼容 DeepSeek） | false |
| DIAG_TIMEOUT | 模型请求超时秒数 | 120 |
| DIAG_MAX_RETRIES | 单次模型调用的瞬时故障重试次数，独立于临时限流等待 | 2 |
| TRACELENS_JOB_IDLE_SECONDS | 后台工作项无进展超时，60～86400 秒，修改后重启服务 | 3600 |
| TRACELENS_DATA_DIR | 数据与运行产物 | 未设置时为 ./data，所附配置文件使用 ./data/production |
| TRACELENS_GDECLAW_IMPORT_MAX_MIB | 每批 GDEClaw ZIP 归档、事件数据和索引的总容量（MiB），修改后重启服务 | 1024 |
| TRACELENS_NORTHBOUND_TOKEN | [北向批量导入](docs/northbound-api.md)专用 Bearer 令牌，修改后重启服务。只保护该入口 | 空，关闭校验 |
| TRACELENS_ENABLE_VALIDATION_DATA | 启用评测数据导入接口，仅用于独立验证工作区 | false |

后台任务在网络异常时退避重试，临时限流时共享等待期。服务重启后自动恢复中断项，保留已完成的结果及人工确认暂停点。模型调用与本地落库之间发生中断时，恢复可能重复产生模型用量。详见[长任务的故障处理与恢复](docs/task-reliability.md)。

聚类阶段使用官方已有的普通输出配置：原提示缺少 DeepSeek JSON 模式要求的 json 关键词。该配置保留原提示和官方解析器，其余阶段继续使用官方 JSON 模式。

## 开发排障

服务将关键运行事件写入 `TRACELENS_DATA_DIR/logs/service.jsonl`，并按大小轮转。可按请求、任务、轨迹、诊断、引擎或模型服务请求 ID 查询。使用方法和保留策略见 [运行日志与问题定位](docs/operational-logging.md)。

## 验证

正式工作台从空库启动。需要使用公开评测数据时，在独立数据目录开展验证。以下命令下载固定的 20 条轨迹，并启动验证工作台。验证端口与正式工作台分开。

```bash
TRACELENS_DATA_DIR=./data/validation .venv/bin/python scripts/fetch_samples.py
TRACELENS_DATA_DIR=./data/validation TRACELENS_ENABLE_VALIDATION_DATA=true TRACELENS_PORT=8018 bash scripts/start.sh
curl -X POST http://127.0.0.1:8018/api/samples
```

```bash
.venv/bin/python -m pytest -q
cd frontend
pnpm test
pnpm build
cd ..
# 对已有任务离线评分，不调用模型：
.venv/bin/python scripts/evaluate_trajdebug.py JOB_ID --output data/evaluation/score.json
```

接入测试使用本地 OpenAI 协议替身，执行官方五阶段与反馈模块，覆盖重复执行、候选外归因、成功跳过、失败、重试与终止。关键失败步骤定位准确率可使用固定的 200 条精简版或 684 条完整版评估，见 [数据集复现与评分说明](docs/rsi-evaluation.md)。

引用展示已对齐官方压缩视图，分别记录原文、官方压缩视图和来源未定位。来源定位不等同于诊断准确率；引用定位不筛选或改写官方触发、实例及归因。

### Web 验证范围

工作台的 Web 适配和浏览器验收仅覆盖以下两种桌面横屏视口。

| 分辨率 | 浏览器视口（宽 × 高，CSS 像素） |
|---|---|
| 1K | 1920 × 1080 |
| 2K | 2560 × 1440 |

页面布局、交互回归和截图对比均以这两种尺寸为准。无需适配或测试手机端、竖屏及其他分辨率。

## 项目文件

- [发布记录](RELEASE.md)
- [系统架构](docs/architecture.md) · [代码目录与扩展入口](docs/architecture.md#代码组织)
- [TrajDebug 接入与运行参考](docs/trajdebug-integration.md)
- [用户旅程](docs/user-journey.md)
- [第一轮 RSI 阶段分析](docs/rsi-round-1-analysis.md)
- [TrajDebug 算法优化维护日志](docs/algorithm-optimization-log.md)
- `backend/tracelens/_vendor/trajdebug/`：官方源码、许可证和哈希清单。
- `data/trajdebug/runs/`：每次运行的输入、五阶段原始输出和用量。
- `data/trajdebug/feedback/`：历史 TrajDebug 单路反馈任务的输入副本、官方报告和用量。
- `scripts/official_testset.json`：20 条官方测试轨迹的固定选择、原始路径、文件哈希和标注索引。
- `scripts/prepare_rsi_data.py` 和 `scripts/prepare_rsi_lite.py` 用于生成固定评估集。


## 任务数据与迁移

完整分析使用 `full_analyses`、`full_children` 和 `full_adoptions` 记录进度、阶段来源和采纳记录。升级时自动建表，既有任务仍可单独查看。

工作台新增 `analysis_tasks`、`task_traces`、`analysis_runs`、`run_items` 和 `run_attempts`。轨迹继续按内容去重存储，成员关系按任务保存；不同任务分析同一轨迹会创建独立作业。失败重试追加本轮请求，原诊断产物、建议与复核完整保留。

已有轨迹和诊断首次启动时自动归入“历史轨迹 · 已有数据”，迁移幂等且不会重新推断。已有执行配置以原报告为准；未运行项使用迁移时保存的系统配置，界面明确标注。每次启动分析保存当次模型、接口和参数，轮次内重试沿用该连接。页面添加的配置由服务端保存于数据目录中的 `model-connections.sqlite3`，文件权限为 `0600`。密钥不会出现在诊断数据库、报告或配置接口响应中。

结果质检使用 `/api/inspection-tasks`，复用任务列表和轨迹关联。范围快照、逐条执行结果和复核历史分别保存在 `inspection_tasks`、`inspection_items` 与 `inspection_reviews`。采纳时将确认的结果、说明和业务版本另存到 `inspection_adoptions`，与更新轨迹同时提交。启动时自动建表。

上传校验暂存在本地 SQLite，24 小时后失效；单文件最多 10MB、每次最多 20MB、每任务最多 500 条。创建前的所有校验通过后才写入任务。新增 API 为 `/api/import/preview`、`/api/import/samples/preview`、`/api/tasks` 及其 `/runs`、`/traces`、`/actions`、`/export`；原轨迹、诊断、复核与单条导出接口保留兼容。
