# 实现依据

| 能力 | 预期行为 | 宿主接口 | 代码位置 | 验证 |
| --- | --- | --- | --- | --- |
| 请求素材缓存 | 保存 scen/client/session/invocation/message，续跑不覆盖旧值 | `chat.request`、`ops.request.ext_params()` | `extension.py:on_chat_request` | 单元测试 |
| 模型对账头 | 每次模型调用返回 x-officeace-*；MaaS 生成独立 x-span-id | `model.before_http` | `extension.py:on_model_http` | 单元/集成测试 |
| 失败隔离 | 异常、超时、卸载不影响模型请求 | 宿主事件链 fail-open | `extension.py` | 故障测试 |
| 状态清理 | 卸载/重载清理会话与请求缓存 | PackageResourceCleanup | `extension.py:cleanup_officeace_package` | 卸载测试 |

目标宿主需先发布 `chat.request`、`model.before_http`、`ops.request.ext_params()`。
