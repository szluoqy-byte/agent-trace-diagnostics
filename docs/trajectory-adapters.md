# 接入新的轨迹格式

[系统架构](architecture.md#轨迹接入与引擎适配) · [注册契约](../backend/tracelens/trajectories/registry.py) · [完整扩展示例和回归测试](../backend/tests/test_adapter_registry.py)

## 最小接入

在 [`adapters/`](../backend/tracelens/trajectories/adapters/) 新增一个 `<格式 ID>_adapter.py`，在同一文件内定义识别、转换、特有的分组规则，导出唯一的 `ADAPTER`。只提供消息或通用调用时，一个 Python 文件即可完成接入。服务重启后，轨迹库和新建任务从 `/api/config` 读取格式名称、文件扩展名和可选模板。上传文件无法指定要导入的模块。

以下文件可接入带有明确格式标记、任务 ID、用户问题和最终答复的 JSON 或 JSONL。它只提供消息证据。业务结果在轨迹库补充。

```python
# dialogue_adapter.py
from tracelens.trajectories.models import Message, Trajectory
from tracelens.trajectories.registry import TrajectoryAdapter


def convert(row, filename):
    for key in ("id", "question", "answer"):
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError(f"缺少非空字符串字段 {key}")
    return [Trajectory(
        title=row["id"], task_id=row["id"], source=filename,
        task_description=row["question"],
        messages=[
            Message(step=0, role="user", content=row["question"], source_step="question"),
            Message(step=1, role="assistant", content=row["answer"], source_step="answer"),
        ],
    )]


ADAPTER = TrajectoryAdapter(
    id="dialogue", label="Dialogue", matches=lambda row: row.get("format") == "dialogue-v1",
    convert=convert,
)
```

## 文件职责与注册校验

| 格式 ID | 入口脚本 | 入口负责的决定 |
| --- | --- | --- |
| `ams_noc_cowork` | [ams_noc_cowork_adapter.py](../backend/tracelens/trajectories/adapters/ams_noc_cowork_adapter.py) | 区分直接导出与工作流节点，按底层会话归组 |
| `ams_troubleshooting` | [ams_troubleshooting_adapter.py](../backend/tracelens/trajectories/adapters/ams_troubleshooting_adapter.py) | 关联工作流和会话，补回节点输入中的用户轮次 |
| `deepagent` | [deepagent_adapter.py](../backend/tracelens/trajectories/adapters/deepagent_adapter.py) | 按 trace 分组，将完成的 span 转成步骤，恢复原导出结构 |
| `gdeclaw` | [gdeclaw_adapter.py](../backend/tracelens/trajectories/adapters/gdeclaw_adapter.py) | 校验 ZIP 和展开预算，按会话建索引，绑定归档读取能力 |
| `langfuse` | [langfuse_adapter.py](../backend/tracelens/trajectories/adapters/langfuse_adapter.py) | 按 trace ID 关联观测、还原请求与工具返回，拆分批量原件 |
| `otel_genai` | [otel_genai_adapter.py](../backend/tracelens/trajectories/adapters/otel_genai_adapter.py) | 合并 OTLP 信封，判断能否串行归因，按 trace 拆分原文 |

- `adapters/` 除包初始化文件外只放注册脚本。其他模块通过[注册表](../backend/tracelens/trajectories/registry.py)分派，适配器之间也避免直接导入。多处使用的字段解析放在 [protocols/](../backend/tracelens/trajectories/protocols/)，归档读取、消息展开与证据投影放在 [gdeclaw/](../backend/tracelens/trajectories/gdeclaw/)。这些模块不参与发现。
- 服务启动时只发现可信包中非私有的 `*_adapter.py`，注册表在进程内只读缓存。修改后重启所有服务进程。内置脚本名与 ID 一一对应，已安装扩展仍按导出的 ID 寻址。ID 持久化后应长期保持不变，使用小写字母开头，允许小写字母、数字和下划线，最多 64 个字符。`all` 与 `messages` 为保留值。
- 重名模块、重复 ID、单文件多份声明、非法扩展名、回调签名错误或能力不配对都会使启动失败。JSON 识别器必须配一个转换函数，文件识别器必须配文件解析函数。上传同时命中多个同级识别器时提示冲突，专用签名优先于通用容器签名。
- 如需提供示例，在 `frontend/public/templates/` 放置静态文件，在脚本的 `TrajectoryAdapter` 中声明 `template=UploadTemplate("dialogue.json", "Dialogue JSON")`。`UploadTemplate` 从 `tracelens.trajectories.registry` 导入。文件名以英文字母或数字开头，后续可使用英文字母、数字、点、下划线和连字符，扩展名需在 `extensions` 中声明。部署时一并发布模板。未声明模板的格式仍能正常上传和筛选。

## 接入能力

| 采集数据 | 适配器提供的能力 | 使用方 |
| --- | --- | --- |
| 独立 JSON 对象、数组成员或 JSONL 行 | `matches` 识别单条，`convert` 返回轨迹列表。平台补齐格式 ID 和默认来源 | 轨迹库、工作台、三个失败引擎 |
| 同一文件内多条记录构成一个会话 | 用 `convert_batch` 代替 `convert`。同格式记录保持文件内相对顺序，先按组转换，再处理独立记录 | 例如 OTel 按 Trace ID 关联跨行的 span |
| 专用归档或二进制文件 | 声明 `extensions`、`matches_file` 和 `parse_file(content, filename, remaining_bytes)`。先匹配专用签名，最后匹配仅识别容器的 `file_fallback`。按解包预算读取，使用 `expanded_bytes` 统计跨文件用量 | 例如 GDEClaw ZIP。仅上传其中的 JSONL 会因缺少归档而被拒绝 |
| 私有原文、调用和来源索引 | 在 `Trajectory.adapter_source` 填写版本、可选 `payload` 和 `calls`。原文默认不拼入提示词，详情摘要仅返回版本与调用可用性 | 存储、指纹、回查、通用调用视图 |
| 调用父子关系、工具与交付 | `CapturedCall` 记录唯一 ID、名称、类型、映射步骤，可附输入输出、相对微秒和状态。`raw` 只放允许在详情展示的原生字段。父调用在子调用之前，同一步关联多个调用时以第一个为主。单个调用中不得重复填写同一步骤，没有对应消息的容器可传 `steps=[]` | 调用时序、失败证据、TRACE-S。通用类型使用 `AGENT`、`LLM`、`TOOL` |
| 多阶段或特殊报文 | `prepare_failure` 提供本次失败诊断正文与快照，`diagnosis_sources` 提供按步骤索引的来源事实。`quality` 提供成功评估的证据读取上下文，输入规则变化时更新 `quality_profile` | 引擎仍自行转换原生输入，调度器无需识别来源 |
| 原生调用或事件结构 | `normalize(data, hydrate)` 构建 [ExecutionTrace](trajectory-dsl.md)，提供调用、事件、步骤与原始记录映射。未实现时复用通用调用结构 | 原文、工作台与引擎证据。默认读取索引，归档正文按用途读取 |
| 工作台展示 | `present(data, execution, summary)` 生成执行视图，`conversation(data, offset)` 生成对话分页。旧 `execution` 与 `normalize` 二选一 | 概览只返回必要字段，归档仅展开所选页 |
| 模型请求回放 | 标准 `LLM` 调用带有 `input.messages` 时直接回放。其他结构可用 `replay` 声明 [ReplaySource](../backend/tracelens/trajectories/replay.py) 子类，覆盖调用选择、请求构造或分段报文读取 | Playground 统一校验可回放参数，连接地址、凭据与流式选项来自当前模型配置 |
| 拆分与恢复原件 | `partition_records(records)` 以唯一的 `task_id` 为键，返回各条轨迹的原始记录列表。`restore_original(data, jsonl)` 从已保存的来源恢复 `OriginalFile`，返回 `None` 时沿用通用导出 | [原始轨迹下载](#原始轨迹下载) |

## Langfuse 导出轨迹

在 Langfuse 轨迹详情点击 **Download JSON**，将下载文件直接上传到「轨迹库 → 导入轨迹」或「新建分析任务」。需要检查模型请求和工具返回时，优先使用含输入输出的单条轨迹或观测明细。可先导入[订单配送查询示例](../frontend/public/templates/langfuse-template.json)，核对一次工具查询和两次模型调用。[单条与会话导出](https://langfuse.com/faq/all/export-single-trace-or-session) · [表格导出](https://langfuse.com/docs/api-and-data-platform/features/export-from-ui)

| 来源 | 可上传的文件与字段 | 归库方式 |
| --- | --- | --- |
| 轨迹详情 | JSON 中的 `trace` 与 `observations`、带 `observations` 的轨迹对象，或只有 `observations` 与 `scores` 的下载文件 | 从轨迹或观测的 `traceId` 取标识。内外两层重复出现的观测按 `id` 合并，保留有内容的字段 |
| 会话、轨迹表 | 会话 JSON 的 `traces`，或带 `id`、`timestamp`、会话或项目等列的轨迹表 | 一个会话可包含多条独立轨迹。仅导出输入输出时保留问答，调用明细需从源端另行导出 |
| 观测表、API 响应 | JSON 数组、JSONL、带表头的 UTF-8 CSV，或保存在 JSON 中的 `data` 列表。每条观测提供 `id`、`traceId`、`type`。支持 SDK 的 `trace_id`、`parent_observation_id` 等写法 | 同一文件内按轨迹归组。保持父子关系和采集时间，缺少父调用时保留原始父 ID。跨项目重用相同轨迹 ID 时分文件上传 |

业务结果默认为未知，保存任务前请按实际验收情况补齐。`level=ERROR` 标记调用异常。评分、评论和评估器子树留在原件中，不进入诊断正文。Playground 根据所选模型调用的消息和参数重建请求，模型连接与流式设置来自本地配置。仅有任务问答时，可从用户输入开始调试。

并行模型调用、未选定的多个候选回复或缺少可用正文时，工作台保留记录供回查，并限制失败归因。并行分支需在 Playground 中选择具体调用。Langfuse 可能省略大型观测的输入输出，此时请重新导出包含 `input`、`output` 的明细。详见[导入、回放和证据验证](../backend/tests/test_langfuse.py)。

## AMS 会话导入

轨迹库和新建任务都接受 JSON 对象、对象数组和逐行对象的 JSONL。内容决定格式，文件名不参与判断。

| 导出 | 识别与归库 | 模板 |
| --- | --- | --- |
| [AMS_NOCCowork](../backend/tracelens/trajectories/adapters/ams_noc_cowork_adapter.py) | 直接读取 `outputs.output[]` 中带 `info` 和 `parts` 的消息，按底层 `session_id` 归组。Agent 显示为 NOCCowork。 | [JSON](../frontend/public/templates/ams-noc-cowork-template.json) |
| [AMS_TroubleshootingAgent](../backend/tracelens/trajectories/adapters/ams_troubleshooting_adapter.py) | 识别 `type=node` 和 `process_data.node_type=deepagent`。底层会话相同的多轮运行共用一条轨迹。仅带外层标识的节点通过外层会话和 `flow_id` 关联，关联不唯一时拒绝导入。Agent 显示为 TroubleshootingAgent。 | [JSON](../frontend/public/templates/ams-troubleshooting-template.json) |

同一会话的快照按消息 ID 去重，保留原始记录。用户输入优先读取消息正文。工作流缺少用户消息时，用助手的 `parent_id` 匹配缺口，从同一流程的 `inputs.message` 补回。系统中的历史、重复节点和问答工具恢复不产生额外轮次。不同 ID 的相同提问仍为独立轮次。

工具请求引用 `call_id`，关联 `state.input`、`state.output` 或 `state.error`。工具报告完成但退出码非零时标为执行异常。返回正文缺失时保留调用，模型不会收到虚构的结果。原始消息和工具字段可在调用详情核对。导出没有完整的逐次模型请求，Playground 只提供从初始系统上下文和用户输入发起的新调试。外层 `status` 与业务结果分开，用户可在轨迹库设置业务结果。

## 原始轨迹下载

轨迹库与任务详情都通过 `GET /api/traces/{trace_id}/original` 下载附件。服务端只读取工作区内保存的内容，不根据文件名或来源 URL 另行取回文件。详情摘要、模型输入和指纹不包含下载用的文件副本。

- [导入](../backend/tracelens/trajectories/ingest.py)时，单条轨迹独占的文件按原字节保存。独立 JSON 记录与其他记录共用文件时，按当前记录生成附件。任务预览在服务端暂存原件，确认入库后与轨迹在同一事务中写入。重复导入保留已有副本。
- Langfuse 批量文件按 trace ID 分离，JSON 和 JSONL 仅导出该轨迹的记录。CSV 保留表头、对应行、引号和换行。原件可能包含私有字段，请按来源数据的权限要求保存。
- 多条轨迹共用 JSON / JSONL 时，DeepAgent 按原导出结构和当前轨迹的 span 还原。OTel 按 `traceId` 拆分同一 scope 内的 span，保留资源和作用域。AMS 使用 `adapter_source.payload.records` 中按会话分组的原始记录，保留节点顺序和各次快照。GDEClaw ZIP 沿用完整归档，历史独立事件导出 JSONL。
- 扩展适配器按批次生成多条轨迹时，可在各自的 `payload.records` 中保存原始记录数组。若会过滤记录或拆分同一对象内的多条轨迹，使用 `partition_records` 明确原件归属。只有选中的内容覆盖整个文件时才保留完整文件。已自行保存二进制原件的适配器可设置 `stores_file=True` 并提供 `restore_original`，避免重复存储。单条记录输出为 JSON 对象，多条输出为数组，JSONL 则每条一行。没有原文件和原始记录时，导出已保存的消息、任务上下文及已有的适配器来源。详见[下载回归测试](../backend/tests/test_original_download.py)。

## 边界与验证

- 可采集与可串行归因分别判断。仅有非线性调用索引时设置 `linear_error` 并保留来源，避免把索引当作执行消息。成功评估应为无法可靠排序的来源提供保守的取证逻辑。
- `Trajectory` 记录稳定的任务、运行时输入和连续步骤。消息的 `source_step` 定位到采集来源。失败诊断投影不能重排、删除或新增步骤。投影发生变化时返回新轨迹与含版本和消息的快照。历史报告用当次快照回查。
- 只把执行时可见的文本放进消息。禁止将事后验收、标注答案、凭据或内部请求头作为模型可见内容。调用的输入输出可在工作台显示，`DiagnosisSource.metadata` 可能随引擎事件发送，适配器需主动筛选。
- 若只有对话文本，仍能进行失败诊断。TRACE-S 需要可核对的调用证据，缺少时按证据不足处理。平台不会根据对话虚构工具调用。非标准协议回放或独立大文件存储需要实现相应能力。
- 旧的三个格式沿用原始来源字段和归档存储，避免重写已入库数据。新格式通过通用来源接入。删除已安装的适配器前应处理存量记录，缺少适配器时仍可下载已保存的原件、查看通用消息和调用，再次诊断会明确报错。
- 执行 `python -m pytest backend/tests/test_adapter_registry.py backend/tests/test_original_download.py backend/tests/test_source_identity.py backend/tests/test_engine_inputs.py`。用真实样本检查导入去重、调用与步骤映射、可见性、模型输入、交付识别和回查，尤其是未采集工具调用的场景。
