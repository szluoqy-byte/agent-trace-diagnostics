# 运行日志与问题定位

日志供部署和研发人员排查 API 请求、队列任务和外部模型调用。应用与诊断子进程使用同一份 UTF-8 JSONL 日志，每行一条事件，时间使用 UTC。诊断结论和业务数据继续通过工作台、SQLite 及算法运行产物查看。

## 存储与保留

| 环境变量 | 用途 | 默认值 |
| --- | --- | --- |
| `TRACELENS_LOG_DIR` | 日志目录 | `TRACELENS_DATA_DIR/logs` |
| `TRACELENS_LOG_LEVEL` | 记录级别，支持 `DEBUG`、`INFO`、`WARNING`、`ERROR` | `INFO` |
| `TRACELENS_LOG_MAX_BYTES` | 单文件轮转阈值 | 10 MiB |
| `TRACELENS_LOG_BACKUPS` | 归档文件数量 | 5 |
| `TRACELENS_LOG_CONSOLE` | 同时将服务主进程的结构化事件输出到标准错误 | `false` |

当前文件为 `service.jsonl`，轮转后最近的归档为 `service.jsonl.1`。默认约保留 60 MiB，按体积替换最旧的归档。子进程和后台线程写入与轮转共用文件锁。服务主进程无法写入文件时会将结构化事件输出到标准错误。部署应为日志目录提供可写的本地持久卷。

仓库启动脚本使用结构化 API 日志。直接启动 Uvicorn 时可按 README 添加 `--no-access-log`，避免原生访问日志重复，并防止它记录原始请求路径和查询字符串。默认级别记录 API 写操作和所有 API 错误，成功的 GET、HEAD 和 OPTIONS 在 `DEBUG` 记录，避免页面轮询挤占日志。Uvicorn 自己的启动信息仍可从终端或进程管理器查看。

## 事件和关联字段

| 位置 | 事件 | 排查信息 |
| --- | --- | --- |
| 服务和队列 | `service.*`、`queue.recovered`、`queue.workers_changed` | 启停、启动故障、重启时发现的中断作业计数、后台并发变化 |
| API 与接入 | `api.request`、`api.exception`、`trace.import*`、`task.created`、`task.run_scheduled` | 路由模板、HTTP 状态、耗时、上传大小和校验计数、创建的任务及轮次标识 |
| 后台作业 | `job.started`、`job.finished`、`job.failed`、`job.interrupted` | 作业标识、轨迹标识、所属任务与轮次、耗时、工作进程的调度槽、处理结果和异常栈位置 |
| 诊断与建议 | `engine.*`、`worker.*`、`synthesis.*`、`improvement.*` | 引擎启停、缓存命中、TrajDebug 阶段、子进程 PID 与退出码、综合状态和建议生成结果。新综合的 `synthesis.finished` 记录策略、解释状态和请求数，复用时请求数为 0 |
| 结果质检 | `inspection.created`、`inspection.scheduled`、`inspection.retry` | 创建、启动草稿、重试时的任务标识和状态。创建时记录去重后的选择数，包含已跳过项 |
| 模型请求 | `model.request.started`、`model.request.finished`、`model.request.failed`、`model.response_rejected` | 操作、可用的阶段标识、HTTP 状态、UTF-8 请求体字节数、并发槽等待、请求耗时、异常类型、服务端请求 ID、响应类型及已返回的 token 用量 |

API 响应的 `X-Request-ID` 由服务端生成。后台任务用 `job_id`、`task_id`、`run_id` 和 `trace_id` 关联。请求入队时的操作日志记录生成的任务、轮次或作业 ID，后续可用这些 ID 查询。单个模型 HTTP 尝试有独立 `model_request_id`。模型 SDK 的同一次生成及其重试共用 `model_call_id`。模型供应商提供认可格式的请求标识时，记录为 `provider_request_id`。模型使用的鉴权信息与业务输入不会随请求标识写入。

结果质检的后台作业按 `operation=inspection` 记录，使用 `task_id`、`trace_id`、`job_id` 和 `attempt` 追踪单条轨迹的各次尝试。已有业务分析的轨迹在领取前跳过，不产生模型请求日志。重启时 `queue.recovered` 中的 `recovered_inspections` 表示发现的中断质检项数，排队中的记录保留。

`queue.resumed` 表示工作项重新入队，`queue.resume_rejected` 表示恢复时原任务无法通过复核。用 `queue.storage_busy` 排查数据库写锁等待，用 `queue.job_stalled` 排查长时间无进展。完整分析按版本查看 `analysis.poll_failed` 和 `analysis.advance_failed`。详见[故障处置](task-reliability.md)。

普通退避记为 `model.retry`，临时限流记为 `model.rate_limited`，其中 `retry_after_seconds` 为等待时间，`wait_exhausted` 表示已达到重发次数或等待上限。输出预留下调记为 `model.output_budget_reduced`，输入缩小或拆分见 `inspection.context_reduced`、`engine.assessment_batch_split` 和 `improvement.batch_split`。

共性挖掘按任务筛选 `operation=issue_discovery`。在 `model.request.finished` 核对阶段 `stage`、请求输出上限 `output_limit`、实际输入输出及可用的推理 token 用量。`finish_reason=length` 表示回答被截断，仅凭它不能确定供应商的总上下文大小。若推理占据绝大多数输出，查看 `discovery.output_budget_raised` 后的请求是否使用了任务配置。该事件的 `reasoning_limit` 表明服务报告了推理用量，`empty_length` 仅表明截断时正文为空。网关拒绝过大的输出预留会记录 `discovery.output_budget_reduced`。HTTP 413 或明确报告上下文超限且无法再下调输出预留的 400、422 记作 `error_code=context`。出现 `discovery.window_split` 后可查看同任务缩小请求后的结果。请求日志不保存轨迹正文、提示词和模型回答。

质检复查没有覆盖所有候选时，`model.response_rejected` 的 `error_code` 为 `incomplete_inspection_review`。已有风险时的独立断言补查若请求失败，会记录 `comparison_unavailable`，先前已核验的发现仍会保留。报告中的 `pair_candidates` 记录本次尝试核对的空回执与后续说明配对数，`pair_added` 记录新增项数。没有新增项不代表所有候选均已核实。

与上述补查互斥的追问影响核验请求失败时，记录 `impact_unavailable`，仍保留原风险。报告 `impact_checked` 表示已尝试核验，`clarification_notes` 表示核实后保留措辞说明的项数。原话和追问不写入运行日志。

草稿启动时记录当前质检引擎版本。服务升级后，队列先检查有无新补充的业务分析，再核对启动时保存的引擎版本和模型配置。原引擎不可用、版本缺失或模型配置不完整的待检项会标为失败，不增加尝试次数，也不会发起模型请求。此时可通过「复制任务」使用当前版本重新质检。旧任务的报告、证据与复核仍可查看。

各引擎、结果质检、综合分析、任务改进建议、连接测试和 Playground 共用模型日志。传输事件记录请求体大小和返回的响应元数据，模型输出格式或证据校验由后续事件说明。TrajDebug 上游的阶段产物继续保存在数据目录，用于查看完整诊断结果。

连接测试只发送一次请求，按所选响应方式设置 `stream`，并指定 `response_format={"type":"json_object"}`。流式成功时 `response_type=stream`，耗时覆盖分片接收过程，用量取自接口返回的 `usage`。若测试失败，在同一 `request_id` 下查找 `operation=model_connection_test` 的 `model.response_rejected`。日志仅记录错误类别，不写入回复正文。

| `error_code` | 排查方向 |
| --- | --- |
| `streaming_response` | 收到 SSE 或增量分片，检查网关是否保留非流式设置。 |
| `non_streaming_response` | 请求流式却收到普通 JSON，检查网关是否转发流式参数，或改选非流式。 |
| `invalid_stream`、`incomplete_stream` | 检查 SSE 事件格式及连接中断情况，确认收到 `[DONE]` 或候选项结束原因。 |
| `empty_response`、`invalid_response_json` | 接口返回空报文或响应体解析失败，核对地址及网关转发。 |
| `provider_error`、`invalid_response_shape` | 响应包含错误对象或缺少 Chat Completions 必要字段。 |
| `filtered`、`length` | 模型拒答、内容过滤或输出被截断。 |
| `empty_content`、`invalid_content_type` | 检查 `choices[0].message.content` 是否为非空字符串。 |
| `invalid_content_json`、`content_not_object` | 回复正文无法解析为 JSON 或解析结果类型不符。检查模型及网关的 JSON 对象输出能力。 |

后台遇到临时限流时，`model.rate_limited` 记录状态码和 `retry_after_seconds`。限流后的 HTTP 尝试使用同一个 `model_call_id`，通过 `rate_limit_retry` 查看为同一请求安排的重发次数。请求发出前的排队和限流等待计入 `queue_wait_ms`。限流日志仅保存运行元数据。 [公共限流策略](algorithms/shared.md#3-引擎运行)

CHIEF-S 阶段编号依次对应任务分解、子任务因果关系、Agent 与步骤数据流、Agent 因果关系、候选失败步骤和关键失败归因。看到 HTTP 413 时，可结合 `stage`、`request_bytes`、`response_type` 和 `provider_request_id` 定位网关或模型服务的拒绝记录。

TRACE-S 用 `stage=trace_batch_<序号>` 关联同批请求和纠正请求。`engine.assessment_batch` 记录证据 JSON 字节数、待评估对象数及纠正次数。`model.response_rejected` 区分 `invalid_json`、`schema_error`、`unknown_subject`、`duplicate_subject`、`invalid_evidence` 和 `missing_recovery`，并提供本次校验的期望数、已确认数和异常计数。完整 HTTP 请求体大小在 `model.request.started` 查看。

首次响应无法解析且存在多个评估对象时，TRACE-S 记录 `engine.assessment_batch_split`。两次补评保留原有批次号，`repair_part` 区分两半。报告里的 `model_invalid_json` 统计最终补评仍无法解析的对象数。

## 查询示例

从仓库根目录、使用服务对应的环境配置运行。查询器会扫描当前文件和已保留的归档，多个条件取交集，也可以通过 `--log-dir` 指定其他目录。

```bash
.venv/bin/python -m tracelens.log_query --job-id '<诊断 ID>'
.venv/bin/python -m tracelens.log_query --task-id '<任务 ID>' --min-level WARNING --tail 30
.venv/bin/python -m tracelens.log_query --operation chief --http-status 413
.venv/bin/python -m tracelens.log_query --request-id '<X-Request-ID>'
```

Windows 上将 Python 路径换为 `.\.venv\Scripts\python.exe`。

如果只有 `model.request.started`，可以按 `model_request_id` 确认请求是否还在等待响应，再查看同一 `job_id` 下的引擎中断、超时和子进程退出事件。HTTP 成功后出现 `model.response_rejected`，说明客户端收到响应并进入了格式、输出长度或证据校验。日志中的输入、输出和总 token 分别读取服务端返回的字段，服务未返回时该字段缺省。

## 日志数据边界

日志由受控字段组成，包含标识、计数、状态、耗时和异常栈位置。原始轨迹、提示词、工具参数、模型响应正文、异常消息、鉴权头、URL 查询参数和模型凭据不进入日志文件。工作台继续提供诊断报告和原文证据。第三方子进程的原始控制台输出保持隔离，关键异常通过结构化事件记录。日志随部署实例保存，查询入口仅运行在部署主机。
