# Chat 路径连接器发现移出会话 MCP 生命周期锁（prep）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-25 |
| 严重程度 | 高：同会话每条请求前置阶段串行阻塞 ~150-215s，重试被会话忙误伤 |
| 范围 | server/runtime/agent_adapter/interface_deep.py、common/mcp_config.py |
| 关联问题单 | BUG20261224447158（【1.14.0】【officeace】【PC】任务中使用契约锁连接器报错，会话 officeclaw_7ba2b15dc90c7cfcc23c6bcb） |
| 关联文档 | [common B_18](../../../common/docs/bugfix/B_18_mcp-discovery-lifecycle.md)、[server B_21](B_21_chat-error-structured-codes.md)、extensions/pptx_session_scope（relay-claw F-027） |
| 测试基线 | 新增 `test_deep_adapter_mcp_prep.py` 19 用例；相关回归 test_mcp_server_registry / test_request_scoped_office_claw_mcp / test_mcp_remote_lifecycle / test_request_scoped_remote_mcp / test_office_chat_startup / test_deep_adapter_interrupt 等 639 passed |

## 现象与根因

会话首条请求在 `register_request_scoped_office_claw_mcp` 内串行真实发现全部内联连接器；
extensions/pptx_session_scope 的会话 MCP 生命周期锁从注册一直持有到清理，发现期间锁被占用。
一个绑定 ~100 个连接器（多为同名工具的重复测试连接器）的线程实测发现段 ~169s
（request_summary `prep_ms=177680`，其中 `llm_ms=3618`），期间同会话 3 次「继续执行任务」
等锁 5s 被拒（`jiuwen_session_busy`），以 `code=mcp_registry_error` 上报，前端显示误导文案。
日志证据见 gateway.log（acquired/released session MCP lifecycle 时间差）与 agent_server.log
的 `skipping duplicate/invalid MCP tool` 连续刷屏（每个重复连接器一次完整网络发现）。

用户停止（chat.interrupt）在 prep 阶段同样无效：`_collect_cancelled_tools_for_session`
明确不取消 stream producer / 注册协程，原请求在停止后继续跑完并持锁。

## 决策

1. **发现移出锁外（prep）**：`prepare_request_mcp_connector_discovery` 在调用注册（进锁）
   之前并行完成发现并暂存（stash）；锁内 `_append_request_mcp_server_tools` 优先消费
   stash（零网络 IO），锁的持有区间从「发现前→清理」缩短为「安装→清理」。发现不触碰
   适配器共享状态，本不需要锁。
2. **指纹去重**：remote 连接器按 config 指纹（含 auth、tool_filter；剔除 name/timeout_s）
   分组，每组只发现一次；成员离线推导各自 connect_params（`_build_remote_connector_
   connect_params` 与发现路径共用 `_remote_connector_connect_params` 组装），tool schema
   复用代表结果。stdio 连接器不参与共享（保留独立冷启动语义与 300s 超时）。
3. **超时与预算**：remote 单任务默认 45s（注册面周期扫描为 30s 同量级）、全局预算 90s
   （仅约束 remote）；到点取消并记 `CONNECTOR_DISCOVERY_TIMEOUT`，本轮继续（目录注解
   既有机制告知模型该连接器不可用）。stdio 外层兜底取 `2*max(300, 下发 timeout_s)+10`
   ——内层 anyio.fail_after 先触发，保留 stdio cancel-scope 不变量（asyncio 层取消会
   打进 anyio cancel scope，见 _list_request_mcp_server_tools_inner 注释），连接器下发
   timeout_s「只放宽不收紧」的语义不受影响。
4. **停止可打断**：prep 发现任务挂入 `_session_agent_tasks`（chat.interrupt 既有取消
   通道），并新增 `_session_interrupt_epoch` 纪元计数（覆盖「发现已完成、无可取消任务」
   的窄竞态窗）。prep 检测到中断即终止本轮：流式路径对齐取消惯例**静默收尾**（前端
   已经过 interrupt_result 关闭，不补发 chat.error 等终态帧，与 impl 的 CancelledError
   分支一致）；非流式路径返回 `code=chat_interrupted` 的 AgentResponse（网关据此收尾）。
5. **会话忙专用错误码**：`_mcp_registry_chat_error_code` 按异常文本中的
   jiuwen_session_busy 标记上报 `code=jiuwen_session_busy`，其余注册面错误保持
   `mcp_registry_error`。relay-claw 侧既有文本兜底（isJiuwenSessionBusyError）不受影响。
6. **单一发现路径**（检视修复）：prep 启用时，请求入口的 eager 预取（pipeline
   `_chat_scope` 与 `_get_or_create_session_adapter`）发起的 prefetch 任务由 prep 的
   drain **复用**——in-flight 与已完成均不重复建连（被取消的预取不复用、重新发现；
   prefetch 元组结果归一化为 outcome；快照 config 与当前不一致的预取同样不复用、
   现场按新配置重发现，与锁内 take 守卫对齐），同一连接器只真实发现一次。
7. **孤儿回收**（检视修复）：drain 在 finally 中取消并等待所有未完成的发现任务
   （cancel + gather return_exceptions=True）后再注销中断注册表，异常/取消路径
   不留孤儿任务。
8. **prep 异常降级**（检视修复）：prep 任何异常（含 drain 内部未消化的异常）都
   降级为「未准备」，锁内走既有发现路径，本轮不失败；半途 stash 与已注册发现
   任务一并清理。

## 拒绝的方案

- 不改 extensions/pptx_session_scope 的锁语义（属 relay-claw 仓库；本方案保持扩展契约
  不变，兼容旧 vendored 扩展——prep 缺失时自动回退锁内发现）。
- 不把 stdio 连接器并入指纹共享：离线 params 推导仅实现 remote 分支，且 stdio 冷启动
  语义（npx 首次可远超 300s）不应被预算截断。
- 不在锁内重试 prep 失败的连接器：重试会把长等待退化回锁内（正是本次事故形态），
  失败统一折算 unavailable_connectors。

## 验证

- `tests/unit_tests/agentserver/test_deep_adapter_mcp_prep.py`：指纹规则、去重共享、
  单任务超时、预算取消、interrupt（任务取消 + 纪元两条路径）、stash 消费（超时降级 /
  ok 装载 / 配置漂移忽略）、prep 开关、epoch 自增、错误码映射；检视修复回归——
  prefetch 元组结果归一化（in-flight 复用 + consumed 标记）、prep 异常降级、
  drain 取消时孤儿任务回收。
- 相关回归：test_mcp_server_registry、test_request_scoped_office_claw_mcp、
  test_mcp_remote_lifecycle、test_mcp_iam、test_request_scoped_remote_mcp、
  test_deepresearch_mcp_search、test_deepresearch_mcp_review_regressions、
  test_mcp_chat_runtime_params、test_mcp_registry_declarations、
  test_mcp_runtime_param_delivery、test_mcp_rescan、test_mcp_worker_retire、
  test_team_request_mcp_visibility、test_flash_request_scope、
  test_stream_mcp_completion_boundary、test_office_chat_startup、
  test_deep_adapter_interrupt、test_deep_adapter_session_teardown、
  test_subagent_runtime_acceptance —— 639 passed / 1 skipped。
- **V1 压测（事故形态复现）**：直连 sidecar ws 注入 24 个内联连接器
  （deepwiki×12 + mslearn×12 真实端点重复副本），同会话按事故重试节奏三连发
  （A@T0 / B@+15s / C@+30s）——三请求全部 status=ok、零 busy、零 5s 等锁拒绝；
  prep 锁外 3.8s（24/24 ok，去重后 6 工具）、锁内注册 0.1ms、锁持有仅运行段
  （2.7~6.0s）。脚本：`tests/manual/stress_v1_inline_connectors.py`。
- 可回退：`OFFICE_CLAW_MCP_CHAT_PREPARE=0` 恢复旧行为（锁内串行 300s）；
  其余参数（`OFFICE_CLAW_MCP_CHAT_DISCOVERY_REMOTE_TIMEOUT_S / _BUDGET_S /
  _CONCURRENCY / _DEDUP`）独立可调。

## 已知遗留

- extensions/pptx_session_scope 的锁仍覆盖「安装→清理」全程（F-027 设计），上一轮真正
  运行期间的同会话新请求仍按 5s 等待语义拒绝——这是预期行为，不是本缺陷。
- 注册面（relay-claw）对账失败时的全量内联回落不在本仓范围；回落期间 prep 仍显著
  优于旧路径（去重 + 并行 + 超时降级）。
- 远端场景下 relay-claw 侧 mcp_registry_error → service_unavailable 的呈现归类需在
  relay 仓核对（本仓已上报会话忙专用码）。
