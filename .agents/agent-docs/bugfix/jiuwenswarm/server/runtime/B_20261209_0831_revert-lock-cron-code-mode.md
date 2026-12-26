---
id: B_20261209_0831_revert-lock-cron-code-mode
title: 工具撤销的工作区锁随轮次释放，定时任务不记录，code 模式接入
type: B
author: Song Haoran

modules: [jiuwenswarm/server/runtime]
files: [jiuwenswarm/server/runtime/tool_revert_runtime.py, jiuwenswarm/server/runtime/gateway_adapter/tool_revert_adapter.py, jiuwenswarm/server/runtime/agent_adapter/interface_deep.py, jiuwenswarm/server/runtime/agent_adapter/interface_code.py, tests/unit_tests/test_tool_revert_runtime.py, tests/unit_tests/test_tool_revert_session_rounds.py, docs/zh/项目与会话管理.md, docs/en/Project-Session-Management.md]
designs: [D-20261129-1937-tool-undo]
design_note: null
---

# 工具撤销的工作区锁随轮次释放，定时任务不记录，code 模式接入

下文以项目 `shop` 为例：聊天 A 和聊天 B 都在这个项目里工作，另有一个定时任务"每晚汇总订单"也在这个项目里运行。

## 现象与影响

- **锁一直不放**：聊天 A 跑完一轮后，一直占着 `shop` 的工作区锁，直到删除聊天或重启服务。之后聊天 B 的每一轮都不记录，看板一直提示"另一个会话在记录"。用户文档写的"持锁会话释放工作区后"在代码里不会发生，因为 swarm 从不调用 core 的 `release_session`。
- **定时任务也接入撤销**：
  - 每次运行都是一个新会话，ID 形如 `__cron___<时间>_<id>`。如果它先跑，就先拿到锁，之后用户的聊天都不记录。
  - 每次运行都在 `_SESSIONS` 里留下一个管理器，越积越多。
  - 模型发起的撤销要人确认，但定时任务运行时没有人来确认。
- **code 模式没有撤销**：code 模式重写了 `_update_runtime_config`，里面没有接入撤销。面板一直提示"先发一条消息"。
- **Core 没有 Revert 模块时删不掉聊天**：
  - 场景：以前用过撤销，存储目录里还留着 `revert.db`，后来装的 Core 没有 Revert 模块。
  - 结果：删除聊天时，`delete_session` 抛出 `ModuleNotFoundError`，删除清理一直重试到放弃。

## 关联设计与当前契约

- 撤销的设计是 agent-core 的 D-20261129-1937-tool-undo，契约在 core 的 S_20。
- core 的工作区锁保证同一时间只有一个会话在一个目录里记录。锁一直持有到宿主调用 `release_session`，或者进程退出。
- 什么时候释放由宿主决定。swarm 现在的选择是：一轮在跑、或者一个人发起的撤销在执行时持有锁，其余时间不持有。

## 根因与修复决策

1. **锁随轮次释放**（`tool_revert_runtime._listener`、`tool_revert_adapter`）
   - 根因：swarm 只在删除聊天时间接释放锁。
   - 一轮结束时 core 发出 `round_ready`，swarm 收到后调用 `release_session`。等确认而暂停的轮次也算结束；恢复时重新取锁。
   - 页面的 `revert.apply` 执行完以后，不管成功还是失败，也会释放锁。
   - 为什么安全：
     - 每次工具调用前后都会各扫一次，A 两轮之间 B 改的文件不会算到 A 的调用上。
     - A 以后撤销时，确认单会在 `overwrites` 里标出 B 的改动。
   - 只在没有轮次运行的地方释放：
     - `round_ready` 在本轮计数归零后才发出。
     - 有轮次在跑时，core 会拒绝人发起的撤销。
     - 例外：A 的模型撤销在等确认，确认之前 B 先拿到了锁。这时执行会被拒绝，原因是"another session holds the workspace"。
   - 放弃的方案：
     - 空闲一段时间后释放：要多维护计时状态，效果和每轮释放一样。
     - 保持原样：同一目录里的其他聊天一直不能记录。
2. **定时任务不接入**（`JiuWenSwarmDeepAdapter._attach_tool_revert`）
   - 判断方法沿用 `_is_cron_execution_session`：会话 ID 以 `__cron__` 或 `cron` 开头，或者会话元数据里有 `cron_id`。
   - 是定时任务就不接入撤销，所以 `_SESSIONS` 里不再出现定时任务的条目。
   - 先检查撤销开关。开关关闭时，不会去读会话元数据。
3. **code 模式接入**：code 适配器的 `_update_runtime_config` 在最后调用同一个辅助方法，传入这一轮的项目目录。这时这一轮的 rail 和工具都已经设好。
4. **缺少 Revert 模块**（`_manager_class`）
   - 导入 `openjiuwen.harness.revert` 失败时返回 `None`，各处这样处理：
     - 接入撤销时：和以前一样记为永久原因，在面板上说明。
     - `has_stored_session`：返回 `False`。
     - `delete_session`：跳过清理，记一条警告，说明记录留在存储目录里。
   - 放弃的方案：不经 Core 直接删 KV 行和备份目录。键的格式和备份目录名都由 Core 计算，没有这个模块就算不出来。

服务重启后要先发一条消息才能看到清单，这一点没有改。原因：`list_rounds` 只列出已绑定工作区的记录，而聊天的工作目录要等智能体跑起来才知道。

## 回归证据与适用范围

**环境**
- swarm 的 `.venv`，Core 用本地 agent-core-undo（`feature/tool-revert-pr`）。
- `agent_shield` 通过 `PYTHONPATH` 指向 Core 虚拟环境里的版本。
- `JIUWENSWARM_HOME` 用临时目录。

**新增和改写的测试**
- 新文件 `tests/unit_tests/test_tool_revert_session_rounds.py`：
  - A、B 先后各跑一轮，两边的清单都可用。这条就是检视时的复现。
  - deep 和 code 两种模式下，普通聊天会接入撤销；按 ID 识别的定时任务、按元数据识别的定时任务都不接入；开关关闭时都不接入。
  - 缺少 Revert 模块时，查询已存记录和删除聊天都能正常结束。
- `tests/unit_tests/test_tool_revert_runtime.py`：
  - 第二个会话的用例改成两轮同时进行。A 的轮次结束后，锁已经放开。
  - 网关请求用例断言：`revert.apply` 之后会用记录用的会话 ID 释放锁。
  - 缺少 Core 模块的用例改成真实的导入失败。

**旧代码对照**
- 用旧代码 `cd44abfb3` 跑这些测试。Core 用 swarm 锁定的 `786194219` 加上 Core 撤销 PR，因为旧代码导入不了当前 Core 的权限模块。
- 结果：新文件 4 项全部失败，第二个会话用例 2 项失败，网关请求用例失败。失败原因分别是：后跑的会话拿不到锁、定时任务被接入、code 模式没接入、`ModuleNotFoundError`、锁没释放。

**本次结果**
- 撤销运行时和新文件：19 项通过。
- 另有 2 项失败，都是工作区里别的会话尚未提交的权限用例 `test_chat_and_revert_use_the_same_session_deny_rule`，不在本次提交内。
- 扩大范围（再加上无项目工作区、心跳、cron 运行时、归档生命周期、会话装配）：333 项通过，18 项失败，1 项跳过。
  - 18 项失败中，2 项是上面那条权限用例。
  - 其余 16 项在未改动的 HEAD 上同样失败，报错是 `project_dir must not be a home, system ... directory`。这是本机临时目录触发的路径边界检查，和本次修改无关。

**没有做的验证**：真实页面验收。

## 防错模式与资料同步

- 宿主每接入一种对话模式，都要检查它的每轮配置入口有没有接入撤销。code 模式重写了这个入口，所以漏掉了。
- 已同步的资料：
  - 用户文档中英文的"工具撤销"一节：锁什么时候放开，定时任务不记录。
  - `tool_revert_runtime` 的模块说明。
  - 看板特性文档 F_20261130_1549 增加一节，链接到这里。

## 遗留与后续

- **重启后的清单**：需要先知道聊天的工作目录，才能不经智能体读出清单。
- **依赖**：swarm 已提交的代码还在用 Core 旧的权限模块路径。要等权限 API 迁移提交后，才能直接配当前 Core 运行。
