# 接入新的轨迹格式

[系统架构](architecture.md#轨迹接入与引擎适配) · [注册契约](../backend/tracelens/trajectories/registry.py) · [完整扩展示例和回归测试](../backend/tests/test_adapter_registry.py)

## 最小接入

在 `backend/tracelens/trajectories/adapters/` 放置一个非私有的 `*_adapter.py` 文件，导出 `ADAPTER`。重新启动所有服务进程后，工作台从 `/api/config` 读取格式名称和文件扩展名。导入、预览、筛选、轨迹详情和诊断任务共用这一份注册信息。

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

服务只发现随应用安装的可信 Python 模块。上传文件不能指定模块或运行代码。新增文件需要重启，不支持运行中热加载。格式 ID 会持久化，应长期保持不变。用小写字母开头，允许小写字母、数字和下划线，最多 64 个字符。`all` 和 `messages` 为保留值。无效声明或重复 ID 会阻止启动，同时命中多个同级识别器的上传会报错。

## 接入能力

| 采集数据 | 适配器提供的能力 | 使用方 |
| --- | --- | --- |
| 独立 JSON 对象、数组成员或 JSONL 行 | `matches` 识别单条，`convert` 返回轨迹列表。平台补齐格式 ID 和默认来源 | 轨迹库、工作台、三个失败引擎 |
| 同一文件内多条记录构成一个会话 | 用 `convert_batch` 代替 `convert`。同格式记录保持文件内相对顺序，先按组转换，再处理独立记录 | 例如 OTel 按 Trace ID 关联跨行的 span |
| 专用归档或二进制文件 | 声明 `extensions`、`matches_file` 和 `parse_file(content, filename, remaining_bytes)`。先匹配专用签名，最后匹配仅识别容器的 `file_fallback`。按解包预算读取，使用 `expanded_bytes` 统计跨文件用量 | 例如 GDEClaw ZIP。仅上传其中的 JSONL 会因缺少归档而被拒绝 |
| 私有原文、调用和来源索引 | 在 `Trajectory.adapter_source` 填写版本、可选 `payload` 和 `calls`。原文默认不拼入提示词，详情摘要仅返回版本与调用可用性 | 存储、指纹、回查、通用调用视图 |
| 调用父子关系、工具与交付 | `CapturedCall` 记录唯一 ID、名称、类型、映射步骤，可附输入输出、相对微秒和状态。父调用在子调用之前，同一个步骤可关联多个调用，按录入顺序以第一个为主关联。单个调用中不得重复填写同一步骤 | 调用时序、失败证据、TRACE-S。通用类型使用 `AGENT`、`LLM`、`TOOL` |
| 多阶段或特殊报文 | `prepare_failure` 提供本次失败诊断正文与快照，`diagnosis_sources` 提供按步骤索引的来源事实。`quality` 提供成功评估的证据读取上下文，输入规则变化时更新 `quality_profile` | 引擎仍自行转换原生输入，调度器无需识别来源 |
| 原生调用或事件结构 | `normalize(data, hydrate)` 构建 [ExecutionTrace](trajectory-dsl.md)，提供调用、事件、步骤与原始记录映射。未实现时复用通用调用结构 | 原文、工作台与引擎证据。默认读取索引，归档正文按用途读取 |
| 特殊阅读语义 | `conversation` 可覆盖对话视图。已有 `execution` 回调在未提供 `normalize` 时保留兼容 | 工作台展示。标准 `LLM` 调用若记录了 `input.messages`，可将该次请求带入 Playground |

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
- 多条轨迹共用 JSON / JSONL 时，DeepAgent 按原导出结构和当前轨迹的 span 还原。OTel 按 `traceId` 拆分同一 scope 内的 span，保留资源和作用域。AMS 使用 `adapter_source.payload.records` 中按会话分组的原始记录，保留节点顺序和各次快照。GDEClaw ZIP 沿用完整归档，历史独立事件导出 JSONL。
- 扩展适配器按批次生成多条轨迹时，可在各自的 `payload.records` 中保存原始记录数组。单条记录输出为 JSON 对象，多条输出为数组，JSONL 则每条一行。没有原文件和原始记录时，导出已保存的消息、任务上下文及已有的适配器来源。详见[下载回归测试](../backend/tests/test_original_download.py)。

## 边界与验证

- 可采集与可串行归因分别判断。仅有非线性调用索引时设置 `linear_error` 并保留来源，避免把索引当作执行消息。成功评估应为无法可靠排序的来源提供保守的取证逻辑。

- `Trajectory` 记录稳定的任务、运行时输入和连续步骤。消息的 `source_step` 定位到采集来源。失败诊断投影不能重排、删除或新增步骤。投影发生变化时返回新轨迹与含版本和消息的快照。历史报告用当次快照回查。
- 只把执行时可见的文本放进消息。禁止将事后验收、标注答案、凭据或内部请求头作为模型可见内容。调用的输入输出可在工作台显示，`DiagnosisSource.metadata` 可能随引擎事件发送，适配器需主动筛选。
- 若只有对话文本，仍能进行失败诊断。TRACE-S 需要可核对的调用证据，缺少时按证据不足处理。平台不会根据对话虚构工具调用。非标准协议回放或独立大文件存储需要实现相应能力。
- 旧的三个格式沿用原始来源字段和归档存储，避免重写已入库数据。新格式通过通用来源接入。删除已安装的适配器前应处理存量记录，缺少适配器时诊断会明确报错。
- 执行 `python -m pytest backend/tests/test_adapter_registry.py backend/tests/test_engine_inputs.py`。用真实样本检查导入去重、调用与步骤映射、可见性、模型输入、交付识别和回查，尤其是未采集工具调用的场景。
