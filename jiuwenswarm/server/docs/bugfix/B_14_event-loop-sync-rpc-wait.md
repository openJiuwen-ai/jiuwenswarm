# 权限 RPC 在事件循环上同步等待 cached manager 导致流式会话卡顿

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_14 / event-loop-sync-rpc-wait |
| 日期 | 2026-12-09 |
| 严重程度 | 中（企业版租户路径权限面板轮询期间全部会话停顿至超时） |
| 范围 | `jiuwenswarm/server/handlers/permissions.py`、`tests/unit_tests/agentserver/test_permissions_tools_list.py` |
| 测试基线 | 2026-12-09：`test_permissions_tools_list.py` + `test_utils.py` 共 61 项通过 |
| 关联 spec | S_02_request-pipeline-dispatch.md（permissions.* 注册与 HandlerSpec 契约不变） |

## 现象

企业版租户路径下，权限面板高频轮询 `permissions.tools.list` 期间，AgentServer 事件循环上所有流式会话的 delta 停止推进，直到 RPC 超时才恢复；下一次轮询再次触发同样卡顿。另：静态扫描在该文件报 G.EXP.03（不应将 lambda 表达式赋值给变量）。

## 根因

`permissions.tools.list` 的 handler 运行在事件循环线程上。企业版走 `TenantAgentPool`，agent manager 实例存放在 async LRU cache 中，读取入口 `get_cached_agent_manager` 是协程。修复前 handler 沿用了同步上下文的 `run_coroutine_threadsafe(...).result(timeout)` 模式等待该协程——但提交任务的线程就是目标 loop 本身：`result()` 阻塞事件循环，协程永远得不到调度，future 与 loop 双侧互相等待直到超时；超时窗口内 loop 上全部会话的流式输出一并停摆。

次要问题：`tools.list` 每次轮询都调用 `collect_tools_catalog_from_swarms` 重建全量工具目录，目录内容在短窗口内不变，重复重建纯属开销。

lambda 赋值问题来自同文件为 `dispatch_permissions_config_request` 组装回调时的 `get_runtime_tools_catalog = lambda: catalog` 写法。

## 决策

1. handler 保持 async 契约（`async def (ctx: RequestContext) -> None`，符合 [[S_02]] HandlerSpec 不变量），租户路径直接 `await pool.get_cached_agent_manager(...)`；单租户路径经 `ctx.services.agent_manager` 门面取 cached manager（只读，无等待）。
2. 为工具目录增加 2 秒 TTL 缓存，仅影响展示层；权限判定的实时性仍由 `permissions.tools.get` 与实际工具调用保证。容量上限 128，超限按插入序淘汰最旧条目（`OrderedDict.popitem(last=False)`）而不是整表清空，避免多租户同时失效造成集中重建。
3. 空 catalog（agent 未就绪窗口）不写缓存，避免负缓存让 agent 创建 / 重启后 `tools.list` 持续返回空列表一个 TTL 周期。
4. 缓存写入前重新采样 `time.monotonic()`：await 之后落库的时间戳才是有效缓存窗口的下界，慢 await 不能缩短窗口。
5. lambda 改为常规嵌套函数 `def get_runtime_tools_catalog()`。

## 拒绝的方案

- **把同步等待挪到工作线程**（`to_thread` + future 等待）：仍需跨线程提交回同一 loop，只是把死锁窗口换成排队延迟，且 timeout 后留下悬挂协程；handler 本身是 async，直接 await 是唯一无副作用的路径。
- **缓存失效用 `clear()` 整表清空**：多租户场景一次失效触发全部租户集中重建；插入序淘汰只挤掉最旧条目。
- **缓存空 catalog**：agent 创建 / 重启后的轮询会吃满一个 TTL 的空结果。
- **TTL 内主动清理过期条目**：条目上限 128 且值是小 dict，读取命中时惰性判断 + 容量淘汰已经够用，不值得引入后台清理任务。

## 验证

环境为 Windows、vendor venv Python 3.13.12；`JIUWENSWARM_DATA_DIR` 指向隔离目录，避免真实 `~/.jiuwenswarm` 工作区迁移在导入期被其他进程的 sqlite 锁阻断。

```powershell
JIUWENSWARM_DATA_DIR=<scratch>/.jiuwenswarm-test-data .venv/Scripts/python.exe -m pytest tests/unit_tests/agentserver/test_permissions_tools_list.py tests/unit_tests/test_utils.py -o addopts="--asyncio-mode=auto" -q
```

结果 **61 passed**（2026-12-09）。新增回归：租户路径必须 await cached manager（`get_cached_agent_manager` 恰好被 await 一次）；容量超限按插入序淘汰最旧条目而非整表清空；空 catalog 不写缓存。

## 已知遗留

- 租户 / 单租户两个分支结构相似，未做去重重构（AIReview NT-001）：未申请的重构不动，保持现状。
- 过期条目不会被主动移除：读取命中时惰性判断、容量满时按插入序淘汰，驻留内容是小体量 dict，可接受。
