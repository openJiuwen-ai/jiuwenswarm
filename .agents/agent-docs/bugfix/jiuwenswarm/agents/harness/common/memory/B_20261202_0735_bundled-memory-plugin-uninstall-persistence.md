---
title: 卸载内置 Agent Memory 插件后重启被自动重装
author: CharlesWang2030
author_email: 93426525@qq.com
id: B_20261202_0735_bundled-memory-plugin-uninstall-persistence
type: B
modules: [jiuwenswarm/agents/harness/common/memory, jiuwenswarm/server/runtime, jiuwenswarm/runtime]
files: [jiuwenswarm/agents/harness/common/memory/plugin.py, jiuwenswarm/server/runtime/extension_package_manager.py, jiuwenswarm/runtime/service.py, jiuwenswarm/server/runtime/agent_adapter/interface_deep.py, tests/unit_tests/agentserver/memory/test_bundled_memory_plugin.py, tests/unit_tests/server/extensions/test_extension_package_manager.py]
designs: []
design_note: 无独立设计文档；修复沿用内置 AgentGroup 的 .builtin_seeded 播种契约。
---

# 卸载内置 Agent Memory 插件后重启被自动重装

| 项 | 值 |
| --- | --- |
| 日期 | 2026-12-02 |
| Issue | [#7596](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7596) |
| PR | [#11458](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/11458) |
| 范围 | 内置记忆插件启动播种、插件包卸载标记、会话默认插件选择 |
| 关联 spec | [S_04_coding-document-memory](../../../../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_04_coding-document-memory.md) |

## 现象与根因

个人版 WorkSwarm 中，用户从插件市场卸载内置 `agent-memory-plugin` 后，本次运行内插件消失，新建 Work/Code 会话也不再默认开启记忆；重启服务后插件重新出现，新会话又默认启用记忆。插件详情页对已安装的内置包同样显示“卸载”，用户看到的是卸载成功，实际只在当前进程内生效。

服务启动的 `_ensure_extensions` 每次都会调用 `ensure_memory_plugin_installed()`。该函数只判断插件目录是否存在，缺了就从发行资源重新安装；`uninstall_plugin_package()` 只删除目录和市场条目，没有记录“用户已卸载”。安装后 `marketplace.json` 的 `installed` 重新为 true，`memory_plugin_selected_by_default()` 依赖的 `is_plugin_allowed()` 随之恢复，新会话再次选中记忆插件。

同一仓库的内置 AgentGroup 已有“每 home 播种一次”的实现：`ensure_builtin_agent_groups_installed()` 读写 `agent_groups/.builtin_seeded`，卸载后启动不会恢复。记忆插件缺少对应标记，两个内置资源的卸载语义不一致。

会话侧还有一处依赖：`default_memory_plugins()` 对已有会话直接返回 `session_equipment.plugin_names`。插件被卸载后，这个快照仍可能包含 `agent-memory-plugin`。当前会话装配入口会再按 `is_plugin_allowed()` 过滤一次，所以没有直接抛错，但默认选择函数本身把不可用插件交给了上层。

## 决策

1. 在插件 kind 根目录增加 `.builtin_seeded` 标记，与 AgentGroup 使用同一格式和读写助手。`ensure_memory_plugin_installed()` 改为每 home 只播种一次：已记录则返回；旧 home 包已存在时补写标记；安装成功后写标记，安装失败不写，下次启动仍可重试。
2. `uninstall_plugin_package()` 卸载内置记忆插件成功后写入标记，覆盖“先手动装过、后卸载”的 home。标记写入失败只记录告警，不把已完成的卸载报成失败；该 home 下次启动可能重新播种。重新从市场安装不需要清标记：安装会重建目录并写 `installed=true`，启动早退不影响重装，保持“每 home 只自动播种一次”。
3. `default_memory_plugins()` 的已保存分支按 `is_plugin_allowed()` 过滤 `MEMORY_PLUGIN_ID`，不再依赖会话装配入口兜底；同一列表中的其他插件保持原样，会话快照不改写。
4. 同步 S_04：明确首次启动从发行资源播种一次，卸载后启动不再自动恢复，与内置 AgentGroup 一致。

## 拒绝的方案

- 隐藏内置插件的卸载入口：S_04 已把卸载作为合法动作，并明确“卸载插件不删除存量数据”；AgentGroup 也尊重显式卸载。隐藏入口会改变产品语义，不是本缺陷的最小修复。
- 保持每次启动无条件安装：用户每次重启都要重复卸载，且与 AgentGroup 契约相反。
- 卸载时清除播种标记：会让下次启动重新播种，回到缺陷行为。标记表达的是“这个 home 已经自动播种过”，重装本身不需要清除。

## 验证

新增 `TestBuiltinMemoryPluginSeeding` 覆盖首次播种、卸载后重启保持未安装、卸载后市场重装再重启保持安装，以及未经启动播种的手动安装后卸载同样写入标记。记忆插件套件新增两条用例：保存过记忆选择的会话在卸载后默认插件返回空列表；卸载记忆插件后同一会话的其他插件选择保留。

Windows 11、Python 3.13、隔离 `JIUWENSWARM_HOME` 实际运行：

- `tests/unit_tests/server/extensions/test_extension_package_manager.py::TestBuiltinMemoryPluginSeeding`：4 passed；
- `tests/unit_tests/agentserver/memory/test_bundled_memory_plugin.py`：23 passed，3 skipped；
- `tests/unit_tests/server/extensions/test_extension_package_manager.py` 全量：145 passed，3 skipped，5 failed。5 条失败均已在未修改的基线 `94b81394e` 上复跑确认同样失败：4 条为 AgentGroup 用例在 Windows 上比较 `//?/` 扩展路径前缀与 `.resolve()` 结果，1 条为测试用 `read_text()` 默认 GBK 解码 UTF-8 元数据，与本修复无关；
- `test_extension_package_hub.py` + `test_ttse_plugin_package.py`：90 passed。

复现脚本使用真实的 `ensure_memory_plugin_installed()`、`uninstall_plugin_package()` 和 `default_memory_plugins()`：修复前卸载后重启为 `exists=True / installed=True / 默认插件=['agent-memory-plugin']`，修复后为 `exists=False / installed=False / 默认插件=[]`。

## 限制

- 修复发布前已经卸载过、且没有标记的 home，升级后首次启动会再播种一次；之后卸载即持久。这与 AgentGroup 对存量 home 的播种语义一致。
- 播种一次后，新版本内置包不会自动覆盖已安装副本；运行时通过 `resolve_plugin_runtime_dir()` 优先使用发行资源，代码升级不受影响。若产品要求升级后重新播种，需要给标记增加版本号并重新确认卸载语义。
- 记忆插件仅个人版默认启用；企业版租户路径未纳入本次验证。
