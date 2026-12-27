# 北向接口 · 批量导入轨迹 v1

**`POST /api/northbound/v1/traces/batch-import`** 将外部采集的轨迹同步写入轨迹库。一次请求完成格式识别、校验、去重和入库。成功后可直接在工作台查看，不创建分析任务，也不调用模型。

[单接口 OpenAPI 文件](northbound-v1.openapi.json) · [JSON 批量请求示例](../examples/northbound-batch.json)

| 接入项 | 约定 |
| --- | --- |
| 默认服务地址 | `http://127.0.0.1:8017`，部署后替换为实际地址 |
| 请求 | `application/json` 或 `multipart/form-data`，二选一 |
| 响应 | `application/json`。响应头 `X-Request-ID` 用于[查日志](operational-logging.md) |
| 批量上限 | 1–50 个输入项，解析后最多 50 条轨迹，去重前计数 |
| 调试 | 服务本机的 [Swagger UI](http://127.0.0.1:8017/docs) 中展开「北向接口」。[OpenAPI](http://127.0.0.1:8017/openapi.json) 包含两种请求结构 |

## 认证与部署

在服务端 `.env` 或进程环境中设置独立的 `TRACELENS_NORTHBOUND_TOKEN`，重启服务后，请求携带 `Authorization: Bearer <令牌>`。不要使用模型 API Key。默认留空时不检查令牌，适用于受信的本机环境。

**令牌仅保护这个导入接口。** 对外接入时启用令牌，在网关配置 HTTPS、访问控制和限流，仅放行上述 POST 路径。工作台及其他 API 保留原有访问方式。同一实例的工作台用户可以查看导入的轨迹和原件，请在上传前移除敏感内容。

## 方式一 · 直接提交 JSON

下例提交两条 Langfuse 观测。示例默认标注为 `v2.1` 和业务成功，第二条单独标记为失败。

```json
{
  "agent_version": "v2.1",
  "outcome": "succeeded",
  "items": [
    {
      "client_id": "order-101",
      "data": {
        "traceId": "trace-101", "id": "reply-101", "type": "GENERATION", "name": "答复",
        "input": [{"role": "user", "content": "订单 101 发货了吗？"}],
        "output": {"role": "assistant", "content": "已发货。"}
      }
    },
    {
      "client_id": "order-102",
      "outcome": "failed",
      "data": {
        "traceId": "trace-102", "id": "reply-102", "type": "GENERATION", "name": "答复",
        "input": [{"role": "user", "content": "订单 102 发货了吗？"}],
        "output": {"role": "assistant", "content": "未能查询到物流信息。"}
      }
    }
  ]
}
```

以下示例在仓库根目录使用 Bash 执行。启用认证时，调用方将令牌放入环境变量 `TRACELENS_NORTHBOUND_TOKEN`。未启用时可省略 `Authorization` 整行。

```bash
curl -sS -i 'http://127.0.0.1:8017/api/northbound/v1/traces/batch-import' \
  -H "Authorization: Bearer $TRACELENS_NORTHBOUND_TOKEN" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/northbound-batch.json
```

| 字段 | 类型 | 填写规则 |
| --- | --- | --- |
| `items` | 数组 | 必填。每项相当于一个独立 JSON 文件 |
| `items[].data` | 对象或对象数组 | 必填。传原生轨迹数据，保留来源格式。多条观测需要归入同一条轨迹时放在同一项里 |
| `items[].client_id` | 字符串 | 可选。1–128 个字符，不含控制字符。随结果原样返回，仅用于请求内关联，不入库、不参与去重 |
| `agent_version`、`items[].agent_version` | 字符串 | 可选。Agent 发布版本，去除首尾空白后最多 80 字符，不含控制字符。未标注用空字符串，不能填字面值 `未标注` |
| `outcome`、`items[].outcome` | 字符串 | 可选。业务验收结果为 `failed`、`succeeded` 或 `unknown`，默认 `unknown`。不代表请求是否成功 |

**填写优先级** 为适配器从原始轨迹识别出的明确值、单项设置、整批默认值。单项省略时继承整批值，显式填 `""` 或 `"unknown"` 可分别取消版本或结果的继承。JSON 方式按 `data` 的内容重建原件，不保留外层请求字段和原始排版。

## 方式二 · 上传一个或多个文件

在仓库根目录执行下例。重复传递 `files` 字段，curl 会自动生成 multipart 边界。两个模板共解析出 3 条轨迹。

```bash
curl -sS -i 'http://127.0.0.1:8017/api/northbound/v1/traces/batch-import' \
  -H "Authorization: Bearer $TRACELENS_NORTHBOUND_TOKEN" \
  -F 'agent_version=v2.1' \
  -F 'files=@frontend/public/templates/otel-genai-batch-template.json' \
  -F 'files=@frontend/public/templates/gdeclaw-template.zip'
```

`files` 必填。可选文本字段 `agent_version` 和 `outcome` 各传一次，只补充轨迹中缺少的值。不同文件需要不同默认值时可分批请求。

两种方式均使用工作台的格式识别规则。内置来源包括 DeepAgent、[OTel GenAI](otel-genai.md)、[Langfuse](trajectory-adapters.md#langfuse-导出轨迹)、[两种 AMS 会话](trajectory-adapters.md#ams-会话导入) 和 GDEClaw。可参考[原生文件模板](../frontend/public/templates/)。JSONL、Langfuse CSV 和 GDEClaw ZIP 通过文件方式上传。只有 `messages` 的离线评测记录不在支持范围内。

## 成功响应与去重

HTTP `200` 表示整批已处理。首次向空库提交 JSON 示例会得到类似结果，`trace_id` 由服务生成。

```json
{
  "total": 2,
  "added": 2,
  "reused": 0,
  "items": [
    {
      "index": 0, "client_id": "order-101", "source_task_id": "trace-101",
      "trace_id": "a59c65e9ba3f4faf906f5aeae781f9c9", "input_format": "langfuse",
      "status": "created", "agent_version": "v2.1", "outcome": "succeeded", "conflicts": []
    },
    {
      "index": 1, "client_id": "order-102", "source_task_id": "trace-102",
      "trace_id": "520cfac2a52b414084c5b576bf569b02", "input_format": "langfuse",
      "status": "created", "agent_version": "v2.1", "outcome": "failed", "conflicts": []
    }
  ]
}
```

| 字段 | 含义 |
| --- | --- |
| `total`、`added`、`reused` | 解析出的轨迹数、新增数、复用数。`total = added + reused = items.length` |
| `items[].index`、`client_id` | 从 0 开始的输入项或文件序号，以及调用方的关联 ID。文件上传或未指定时 `client_id` 为 `null` |
| `source_task_id`、`trace_id` | 适配器识别的来源任务、会话或追踪 ID，以及轨迹库 ID。后续引用使用 `trace_id` |
| `input_format`、`status` | 识别出的格式 ID 和入库状态。`created` 为新增，`reused` 为复用 |
| `agent_version`、`outcome` | 本次事务结束时库内实际值，包括空版本和未知结果 |
| `conflicts` | 未采纳的字段名数组。可能包含 `agent_version`、`outcome`，无冲突时为 `[]` |

- **一项可产生多条回执。** 按输入顺序返回，同一项内按适配器解析顺序返回。使用 `index`、`client_id` 和 `source_task_id` 对应来源，不能假定每个文件只有一条回执。
- **以采集内容去重。** 同批重复时只有首次新增计入 `added`。重复上传或超时后原样重试会复用已有 ID。仅修改 `client_id` 不会创建新轨迹，相同 `client_id` 也不能阻止不同内容入库。
- **复用时核对 `conflicts`。** 保留库中版本，即使原版本为空也不会自动改写。明确的业务结果可以补全未知结果，已有明确结果或受保护的业务分析会保留。例如库内为 `v1`、`failed`，本次传 `v2`、`succeeded`，返回 `status="reused"` 和 `conflicts=["agent_version","outcome"]`。需要改判时请在轨迹库核对。

## 限制与错误处理

单个文件最多 10 MiB，整批文件合计最多 20 MiB。JSON 按每项 `data` 去掉排版空白后重新编码的 UTF-8 字节计算。包含外层字段和 multipart 边界的完整请求体最多 21 MiB。

一个 GDEClaw ZIP 最多 2000 个条目，解压后最多 40 MiB。不符合归档要求时返回 `422 invalid_trace`。每批归档、事件和索引另受 `TRACELENS_GDECLAW_IMPORT_MAX_MIB` 限制，默认 1024 MiB，超过时返回 `413 limit_exceeded`。

**任一输入无效、超限或写入冲突，整批不落库。** 例如第二项的轨迹无法识别时，HTTP `422` 的响应如下。

```json
{"detail":{"code":"invalid_trace","message":"请检查轨迹格式和必填内容","index":1}}
```

| HTTP | `detail.code` | 调用方处理 |
| --- | --- | --- |
| 400 | `invalid_body` | 检查 JSON 语法、multipart 边界、是否传输完整和表单字段数量 |
| 401 | `unauthorized` | 检查 Bearer 令牌，响应带 `WWW-Authenticate: Bearer` |
| 409 | `write_conflict` | 本次写入被阻止，例如运行中的任务禁止补全业务结果。核实状态后重试 |
| 413 | `limit_exceeded` | 按输入大小或解析条数拆批，保持同一会话的记录完整 |
| 415 | `unsupported_media_type` | 检查 `Content-Type` |
| 422 | `invalid_request` | 检查字段、类型、取值和必填项。不要传未定义的字段 |
| 422 | `invalid_trace` | 核对对应输入的原生格式、必填内容及是否为空 |

按 `detail.code` 判断错误类型。能定位时附带 `detail.index` 或 `detail.field`。服务异常时 HTTP `500` 沿用平台错误结构，`detail` 为提示文本，另有 `request_id`。遇到超时或 5xx 时记录 `X-Request-ID`，可退避后原样重试。
