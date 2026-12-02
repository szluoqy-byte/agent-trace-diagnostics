# AgentDebugX-S 算法架构

AgentDebugX-S 用于业务失败轨迹的检测、根因定位与恢复建议，参与 Fast、Standard 和 Deep。上游将诊断组织为 Detect → Attribute → Recover，之后可通过 Rerun 验证修复。工作台从固定提交集成 0.5.2 源码，运行 HeuristicAnalyzer、DeepDebugAnalyzer 和 DeepDebugRecovery。 [AgentDebugX 论文](https://arxiv.org/abs/2607.18754) · [固定上游提交](https://github.com/AgentDebugX/AgentDebugX/tree/e180ac2e46e4c1e468336526f67ad122ecaf34ff) · [源码校验清单](../../backend/tracelens/_vendor/agentdebugx/UPSTREAM.json)

## 原始阶段与服务侧改动

| 阶段 | 原始算法 | AgentDebugX-S 当前实现 |
| --- | --- | --- |
| 接入与 Detect | 将轨迹转换为 `AgentTrajectory`；框架支持规则、模型评审和其他检测器。 | **输入适配与执行路径选择。** 已归库的步骤转换成 `step-N` 事件，保留角色、已采集的 Agent 名、原始 span 或事件及父级关系。GDEClaw 事件类型映射到 AgentDebugX 类型。只运行上游规则检测，将发现作为允许被推翻的先验线索交给 DeepDebug。 [输入适配](../../backend/tracelens/diagnosis/engines/agentdebugx/runner.py) · [运行入口](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py) |
| Attribute · 历史参照 | DeepDebug 可选检索一条历史案例，并可向提示词传入参考答案。 | **使用上游默认关闭选项。** 工作台输入由当前轨迹、任务目标和规则发现组成。 [DeepDebug 源码](../../backend/tracelens/_vendor/agentdebugx/agentdebug/diagnose/profiles/deepdebug.py) |
| Attribute · 全局读取 | All-at-Once 从全局轨迹提出候选 A。 | **提示词接入。** 通过模板钩子选择中英文，保留事件 ID、步骤编号和上游结构。 [模板补丁](../../backend/tracelens/_vendor/agentdebugx/PROMPT_TEMPLATES.patch) |
| Attribute · 结构化排查 | 多 Agent 使用 Cascade，单 Agent 使用 Bisect，逐步缩小区间并提出候选 B。 | **提示词接入。** 区间判断及最终候选选择分别提供中文模板，保留上游路由和取样。 [排查与裁决源码](../../backend/tracelens/_vendor/agentdebugx/agentdebug/diagnose/attribute/moe.py) · [中英文模板](../../backend/tracelens/diagnosis/engines/agentdebugx/prompts.py) |
| Attribute · 交叉裁决 | 两路定位一致或只有一路有效时按上游规则采用候选；分歧时比较两个候选附近的事件，再决定根因。 | **提示词接入。** 复用上游的选步规则、局部窗口和裁决逻辑，中文裁决沿用上游 JSON 契约。此处两路指 DeepDebug 的候选 A/B。 [裁决源码](../../backend/tracelens/_vendor/agentdebugx/agentdebug/diagnose/attribute/moe.py) |
| Attribute · 最终解释 | 围绕已选事件生成摘要、引文和建议，校验事件引用，并在缺少证据时从已确认事件提供回退引文。 | **提示词与证据回指。** 中文覆盖解释、证据线索和回退文案。工作台将事件 ID 映射回实际步骤，允许在该步内用唯一的空白等价匹配恢复原文和字符偏移。 [模板](../../backend/tracelens/diagnosis/engines/agentdebugx/prompts.py) · [报告投影](../../backend/tracelens/diagnosis/engines/agentdebugx/runner.py) |
| Recover 与 Rerun | 恢复阶段给出方案，上游 Rerun 可从检查点分支执行并评估修复。 | **恢复建议接入。** 执行 `DeepDebugRecovery.suggest`，保存只读恢复方案。业务 Agent 的分支执行与修复验收由业务侧处理。页面「重新生成」重新执行诊断。 [运行入口](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py) |

## 运行、结果与验证

- 隔离进程校验源码与模板补丁。英语使用上游模板。统一模型客户端应用任务的自定义 Header、JSON 参数及共用并发限制，模型输出预算同时受任务和上游阶段限制。即使上游返回了回退结果，若全程没有收到可解析 JSON，运行器仍报告模型失败原因，以区分连接、超时、HTTP 状态与格式问题。 [源码加载](../../backend/tracelens/diagnosis/engines/agentdebugx/source.py) · [模型运行入口](../../backend/tracelens/diagnosis/engines/agentdebugx/worker.py)
- 保存原生检测与诊断报告、根因事件和证据校验结果。通过缓存条件的结果可复用，单条重新生成跳过结果缓存。DeepDebug 内部裁决与工作台跨引擎综合各自保存。 [结果缓存](../../backend/tracelens/diagnosis/caching.py) · [跨引擎综合](../../backend/tracelens/diagnosis/synthesis.py)
- 变更模板、IR 或上游版本时，核对阶段请求的语言、步骤映射、唯一引文及部分失败的结果。功能回归使用模型替身。 [引擎回归](../../backend/tests/test_diagnosis_engines.py) · [归档回归](../../backend/tests/test_gdeclaw_archive.py) · [依赖与接入参考](../agentdebugx.md)
