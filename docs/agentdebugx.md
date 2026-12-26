# AgentDebugX 接入与运行参考

工作台内置 AgentDebugX 0.5.2 源码，固定到提交 `e180ac2e46e4c1e468336526f67ad122ecaf34ff`。后端在独立进程校验后运行上游检测、DeepDebug 归因和恢复建议。 [AgentDebugX-S 各阶段及改动](algorithms/agentdebugx-s.md) · [固定上游提交](https://github.com/AgentDebugX/AgentDebugX/tree/e180ac2e46e4c1e468336526f67ad122ecaf34ff)

## 使用

AgentDebugX-S 参与 Fast、Standard 和 Deep。新建任务时选择诊断等级、诊断模型和提示词语言。Standard 为默认等级。

在轨迹详情可查看 AgentDebugX-S 的检测、根因原文和恢复建议，并下载原始检测和诊断报告。多引擎任务可从「综合分析」切换到各引擎详情。恢复建议随诊断报告保存，实际修复验证由业务侧执行。

失败详情会区分模型接口状态码、连接超时、输出截断、返回格式异常和运行器异常。多路的状态与失败原因可在「综合分析」查看。错误详情保存工作台生成的提示。 [运行日志与问题定位](operational-logging.md)

## 集成边界

- [已注册的轨迹格式](trajectory-adapters.md#文件职责与注册校验)经工作台适配层导入。每个 AgentDebugX-S 事件回指同一份轨迹中的消息步骤。已采集的父子关系和 Agent 名从来源记录提取。
- 多引擎使用任务保存的模型连接和运行参数，执行时读取该连接的 API Key 和自定义 Header。自定义 `Authorization` 优先于 API Key 生成的 Bearer 认证头。单次 AgentDebugX-S 输出同时受任务配置和上游阶段预算约束。各引擎共用工作台的模型请求并发上限。
- 模型地址可配置为 Base URL 或完整的 `/chat/completions` 地址。两套引擎默认直连模型服务。需要继承服务器代理配置时，可在服务进程环境中设置 `DETECTOR_HTTP_TRUST_ENV=true`。
- 英文逐字沿用上游提示词。中文按全局归因、区间排查、候选选择、分歧裁决和最终结论等阶段装配。中英文共享诊断流程、JSON 字段和值域，工具名、事件 ID 和证据原文保持原样。
- 多引擎结果分别保存。跨引擎综合、选步和人工复核遵循工作台的公共流程。 [系统架构](architecture.md)

## 源码与模板维护

- 上游代码和许可证位于 [源码目录](../backend/tracelens/_vendor/agentdebugx/)。[完整性清单](../backend/tracelens/_vendor/agentdebugx/UPSTREAM.json) 记录固定提交、随项目发布的文件哈希，以及被修改文件的上游哈希。
- 提示词接入补丁记录模板选择入口，中文文案在引擎目录中独立维护。报告和运行快照分别记录采用的模板版本。 [接入补丁](../backend/tracelens/_vendor/agentdebugx/PROMPT_TEMPLATES.patch) · [提示词模块](../backend/tracelens/diagnosis/engines/agentdebugx/prompts.py)
- 升级上游时，从目标提交导出 `src/agentdebug` 与许可证，在暂存目录重放补丁，再更新版本常量和 SHA-256 清单。用本地模型替身验证英文请求、中文分阶段模板、证据回指、双路部分失败和原始报告下载。准确率验收沿用独立的 RSI 流程。

工作台的组件关系见 [系统架构](architecture.md)。
