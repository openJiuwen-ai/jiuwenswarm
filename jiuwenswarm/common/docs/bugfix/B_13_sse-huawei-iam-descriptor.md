# SSE IAM 描述符在 SDK 配置转换中丢失

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-10 |
| 范围 | common/mcp_config.py、mcp_server_registry.py、server/handlers/mcp.py、uv.lock；配套 agent-core 原生 IAM |
| 严重程度 | 高：IAM SSE 连接器不能取得所需鉴权，静态头连接器不涉及此缺陷 |
| 关联 spec | S_09_mcp-integration.md N26 |

## 现象与根因

Relay 输出含 auth.kind=huawei_cloud_iam，但转换函数只提取静态头与查询参数。
SDK 的原配置模型没有 auth，SSE 客户端也没有对应策略，未形成明确拒绝。
最初复现仅证明配置丢失，不证明真实 IAM HTTP 状态码。

## 决策

本次按用户确认的双仓库方案替代先前未提交的单仓库方案。单仓库改动先全部撤销，
重新实现正式字段传递：create_mcp_tool 与 build_mcp_server_config 共用 SDK 边界
校验；发现 connect_params 和 _build_remote_mcp_config 保留 auth；列表整段脱敏。
鉴权配置进入既有 config_fingerprint，凭据轮换使旧 worker 退役。

agent-core 提供结构化描述符、SDK/V11 算法、可信域策略及 SSE 原生鉴权。
Swarm 无 mcp_iam 模块、_jws_auth 或专用客户端子类。缺正式 auth 字段的旧 SDK
在联网前明确拒绝，静态连接继续兼容。没有增加凭据刷新、v3 自动降级或新 POST 重试。

## 拒绝的方案

不保留单仓库实现作为自动降级，不复制 SDK 内部方法，不只保存字段而不验证实际出口，
不以“旧复现用例通过”作为验收：旧用例断言的是缺陷存在。

## 验证与本地环境

原生 SDK 配置回归在修复前失败于 model_dump 缺 auth；修复后与配置重建一起验证。
联合测试使用真实 SseClient/MCP ClientSession 与模拟 HTTP/SSE 字节流，覆盖发现、
initialize、list、call、重连、静态头兼容、外域 endpoint 零 POST、缺 Provider 零 GET。
算法正确性由 SDK 中的独立 Relay 固定向量回归验证。

本地测试使用 Swarm 的 .venv Python，并在该进程设置
`PYTHONPATH=E:/Agent-core-zqh/agent-core`、`OPENJIUWEN_RUNTIME_LOG_FILE=off`。
这不修改已安装依赖。agent-core 基线 upstream/dev-stable 14c28e9a4，Swarm 基线
f88b433a2。原 SDK 留作旧版兼容测试。

定向联合回归最终 318 项通过（含新增凭据轮换 worker 退役、模板 ToolMgr 原生
客户端出口两项），IAM 文件独立 14 项通过。原已安装 SDK 环境下，配置转换与旧版
拒绝/静态兼容检查 113 项通过（10 项需要新 SDK 的场景未选择执行）。SDK 自身的
算法、鉴权、SSE 生命周期与 ToolMgr 去重回归 103 项通过、7 项 subtest 通过；
1 项原有 SSL 环境用例保持其已有跳过标记。未运行格式化或静态检查。
原附件 sse-iam-wire.json 在本地原生 SDK 下再次验证：auth 与输入完整一致，worker
重建后仍保留。只打印类型/通过结果及实际导入路径，没有输出原始凭据。

提交前将 Swarm 分支基线更新到 upstream/dev-stable d0d0ebc5b（变更文件未与新基线
冲突），联合回归重新执行，318 项通过；SDK 分支仍基于 dev-stable 14c28e9a4。

## PR12162 检视修复

批量构建未捕获新增的鉴权 ValueError，会中断后续条目；鉴权校验还抢先覆盖了缺 URL、
缺 command 和企业版拒绝 stdio 的分支。本轮将鉴权校验移到基础检查之后、稳定 ID
计算之前，由批量入口逐条捕获 ValueError 并记录仅含名称的 warning。单条入口仍明确
报错，不捕获所有异常，也不输出完整配置或异常对象。

配置管理 handler 使用另一套递归脱敏，原来只按 secret/token 等关键词识别，导致
access_key 与嵌套 v3 AK 回显。本轮在原函数内将 auth 整段遮蔽，不替换其他脱敏规则。
测试同时覆盖注册表脱敏、handler 函数及真实 list 响应，并确认输入未被修改。

agent-core 的 IAM 实现及后续 HTTPS、重定向修正已合入 upstream/dev-stable；uv.lock
更新至实际合入提交 2f702c241eabcff6619f7ba8c86b6a41bb97e1a2，仅改变 openjiuwen
的 Git 提交号。通过 `uv sync --frozen --inexact --no-install-project` 安装锁定 SDK，
不再使用本地 agent-core 的 PYTHONPATH 覆盖。

默认锁定环境完整执行 IAM 用例，缺能力应失败，不加模块级跳过。旧 SDK 的明确拒绝、
静态兼容及批量隔离通过 OldConfig 替身验证；非法描述符按具体错误原因断言，避免
“SDK 不支持”的 ValueError 误充校验通过。HTTP fixture 仅注入 MockTransport，保留
SDK 的 HTTP 工厂、request hook 与默认重定向策略，不再替换 SSE 工厂绕过实际出口。

锁定 SDK 下的定向验证命令：

```powershell
$env:OPENJIUWEN_RUNTIME_LOG_FILE = 'off'
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
.venv/Scripts/python.exe -m pytest tests/unit_tests/common/test_mcp_iam.py tests/unit_tests/common/test_mcp_handler_uses_shared_builder.py -o addopts='--asyncio-mode=auto' -q
```

结果为 22 项通过、零跳过，其中 IAM 文件 18 项。安装元数据中的 commit_id 为上述
锁定提交，实际导入来自 Swarm .venv/site-packages，而非本地 agent-core 工作区。

扩展回归包含 common/test_mcp_*.py 全部文件，以及 agentserver 下的
test_apply_enterprise_mcp、test_mcp_server_registry、test_request_scoped_remote_mcp、
test_mcp_worker_retire、test_mcp_rescan、test_mcp_group_worker_pool、
test_mcp_runtime_param_delivery 和 gateway/test_mcp_template_transport_alias。
使用相同 pytest 参数，首次 405 项通过、2 项失败；两项失败均为 Windows subprocess
按 cp936 解码输出导致的 UnicodeDecodeError，子进程实际 returncode 为 0。
进程级设置 `PYTHONUTF8=1` 后重跑 test_mcp_patch_test_isolation.py，4 项全部通过，
未修改该文件或忽略 warning。本轮 407 个相关场景均已取得通过证据；未运行全仓 UT、
格式化或静态检查。

## 遗留与发布

真实网关的 UNSIGNED-PAYLOAD 接受情况和实际 IAM 响应未验证；需要真实凭据联调。
上文原 SDK 下未选择执行的记录是首次提交时的历史证据，不代表本轮锁定 SDK 的验收。
