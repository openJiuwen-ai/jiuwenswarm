---
id: B_20261208_1745_revert-delete-abort
title: 放弃删除后恢复聊天接纳，向页面说明撤销依赖缺失
type: B
author: Song Haoran

modules: [jiuwenswarm/runtime, jiuwenswarm/server/runtime]
files: [jiuwenswarm/runtime/session_provisioner.py, jiuwenswarm/server/runtime/tool_revert_runtime.py, jiuwenswarm/agents/harness/common/tools/cron/cron_tools.py, jiuwenswarm/server/runtime/gateway_adapter/tool_revert_adapter.py, tests/unit_tests/runtime/test_runtime_session_provisioner.py, tests/unit_tests/test_tool_revert_runtime.py]
designs: [D-20261129-1937-tool-undo]
design_note: null
---

# 放弃删除后恢复聊天接纳，向页面说明撤销依赖缺失

直接删除聊天时，运行时在释放资源前封锁撤销。如果释放过程中取消，原来保留的封锁会让后续每一轮都失败。现在销毁前放弃删除会查询持久化的删除任务。有任务仍要重试时保持封锁，否则立即恢复新轮次和撤销的接纳，同时保留这段聊天已有的其他不可用原因。

启用撤销但安装的 Core 缺少 Revert 模块时，撤销面板通过 `revert.rounds` 显示依赖原因。发布时需要将 `pyproject.toml` 和 `uv.lock` 一起锁到官方仓库已合入该模块和所需生命周期接口的提交。

回归覆盖直接删除取消后能继续对话、待重试删除继续封锁，以及面板返回缺少 Core 模块的原因。

复审修正了宿主状态和接口。重新取得工作区锁时清除临时占用，保留永久原因。聊天切换会卸载原撤销面板，旧请求的回执留在原聊天。人工单通过 `revert.apply.verified_actions` 确认结果未知的命令已经生效。

普通 cron 的 `delete_job` 继续返回布尔值。新 Core 优先调用 `delete_job_receipt` 区分已删除、待确认和未删除。发布验收须等待含撤销模块的官方 Core 提交，再更新 Swarm 的依赖和锁文件，在干净环境执行 `uv sync` 复验。

若新的 Core 会话在 worker 重建后成功开始一轮，它发出的 `round_ready` 同样清除旧的暂时占用。挂载撤销 rail 时的暂时错误在下次构建时重试，挂载成功清除提示。聊天工作目录改变及缺少 Core 模块仍单独记为永久原因。网页对已建立的聊天不提供热切换撤销工作区的入口。

网关 `revert.apply` 将聊天标识用于路由，再按 Core 的 `RevertApproval` 校验完整请求。测试覆盖未知字段、字段类型和合法请求，非法请求在执行前被拒绝。

### 正式锁定依赖和本地源码验证

2026-12-08 在新建的 Python 3.11 虚拟环境中使用本地包缓存执行 `uv sync --frozen --offline`，安装 295 个包。安装的 WorkSwarm 为 0.2.9b5，Core 为官方提交 `4f6a92b4`，即当时锁文件指向的版本。对齐 develop 后锁文件改为 `786194219`（见下一节），两个提交都没有 Revert 模块。启用撤销后，`revert.rounds` 返回 `enabled=true`、`available=false` 并提示缺少 Core Revert 模块。使用该 Core 的真实 cron 工具、当前 Swarm 后端适配器和模拟任务删除服务，核对了删除成功、失败两种结果。旧版模型工具 `cron_delete_job` 返回布尔值，统一工具 `cron(action="remove")` 的 `deleted` 字段也是布尔值。

检查官方 Git 树时，`develop` 的 `3ff306d6a` 与 `main` 的 `296c5d54f` 均缺少 `openjiuwen/harness/revert`。正式启用仍需锁定包含该模块的官方版本，重新在独立环境确认新接口。使用本地 Core 的本轮回归中，Swarm 后端 209 项通过，撤销面板、回执传输和本地化共 104 项通过。

### 2026-12-08 对齐 develop 后的发布依赖

Swarm 的锁文件指向官方 Core `786194219`。该提交没有 `openjiuwen.harness.revert`。Core 的 `develop` 又将权限实现移至 `agent_shield`，其依赖版本为 0.1.0，Swarm 仍要求 `openjiuwen-security==0.0.1b2`。以新 Core 导入 Swarm 现有自动权限 rail 时，文件权限模块仍导入已经移除的 `openjiuwen.harness.security.permission_engine.fileguard`。该路径也用于普通聊天权限检查。

发布需要包含 Revert 的官方 Core、匹配的权限依赖，以及完成权限 API 迁移的 Swarm 宿主。更新正式锁文件后，应在干净环境验证普通权限、cron 与撤销确认链路。
