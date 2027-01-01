---
id: B_20261128_1329_group-reinstall-team-memory
title: 专家团重装后恢复团队记忆访问
type: B
author: zhengpeng
author_email: zhengpeng47@huawei.com
modules: [jiuwenswarm/agents/harness/common/memory, jiuwenswarm/server/runtime]
files: [jiuwenswarm/server/runtime/extension_package_manager.py, jiuwenswarm/server/runtime/managed_memory_http.py, jiuwenswarm/agents/harness/common/memory/team_memory_members.py, tests/unit_tests/server/extensions/test_extension_package_manager.py]
designs: []
design_note: 沿用稳定团队身份和显式成员管理契约。
---

# 专家团重装后恢复团队记忆访问

#7244 的团队记忆仍在，卸载已将团队成员标记为离队。重新安装后仅执行普通会话初始化，因而保留了离队状态。

Swarm 在包安装成功时恢复已验证名单内的团队资格，沿用已有成员管理队列处理离线重装。普通会话重建保留显式移出结果。见 [Team 成员管理契约](../../../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md)。

回归用例 `test_reinstalled_group_recalls_previous_team_memory` 在基线复现空名册。用例从真实内置 HTTP 工具写入评审要求，通过卸载及重装模拟新会话，并验证找回原条目 ID、旧临时成员保持离队。
安装后的记忆异常单独记录。配置读取或队列写入失败时，修复故障后可卸载再安装；事件入队后调用 Memory API 失败时沿用队列重放。故障注入覆盖内置专家团安装标记和监听器重启后的历史记忆检索。

## Local 服务回归（#557）

Local 卸载直接撤销成员资格，重装却仍向内置 HTTP 服务提交恢复请求。两个服务使用不同的存储，Local 普通登记保留离队状态。复现时搜索为空，专家读取团队记忆返回 HTTP 403。

修复后安装入口按连接方式选择恢复路径。Local 使用安装凭据查询该项目和团队的离队成员，只恢复与当前安装包名单相交的身份。服务离线时保存待恢复名单，在团队登记前重试。再次卸载或移除成员时撤销相应的待恢复操作。

在 releases/0.2.12 基线 51aa29336c 上使用 AgentMemory 55e135e5 和 AgentCore f0d2d0fb5 验证。tests/integration/test_local_memory_rails.py 中的 test_local_group_reinstall_restores_only_current_experts 使用真实 Local 服务和模拟抽取结果，分别覆盖在线安装与安装时服务不可发现。重装后搜索及读取均返回原条目 ID，已移除的临时专家没有恢复，重复安装保留显式移出结果。

## Local 待恢复名单异常

在 1144a3a026 上，同一安装 ID 下连接器变更会使旧名单静默残留，损坏的名单或重试时读取安装记录的异常会阻断成员登记。重试现在会告警并清除身份不符或损坏的名单，临时读取失败则保留名单并继续登记。不同安装 ID 使用不同路径，互不重放。

Windows、Python 3.13.9 和本地 AgentMemory 040adde1 下，工作区 test_local_rejoin.py 的 14 个用例从 13 个失败变为全部通过。真实 Local 服务的在线与离线重装回归均通过，手动移出的成员保持离队。

## 异步安装期间的记忆恢复

在 a4b45526df 上，本地导入、启动时安装内置专家团、设计器会话绑定和画布重跑均在事件循环线程调用同步恢复。该分支已将目录解析函数改名为 resolve_local_memory_home，旧引用导致 Local 恢复在网络请求前失败。修正引用后，这四个入口与 Hub 安装一样等待工作线程完成安装。

并发导入同一专家团时，失败请求的回滚可能清除另一请求刚写入的目录。现在同一工作区的导入在进程内串行写入定义，随后释放锁再安装。设计器会话绑定和画布重跑也会串行检查和刷新同一份内置包。

Windows 上的 test_agent_group_async_install.py 覆盖五个入口和并发场景，六个用例均通过。真实 Local 服务的在线和离线重装回归均通过。扩展回归中有五项在原提交上同样失败，涉及 Windows 扩展路径前缀、默认编码和上传路径分隔符。
