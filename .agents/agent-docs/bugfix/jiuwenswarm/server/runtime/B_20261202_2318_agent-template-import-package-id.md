---
id: B_20261202_2318_agent-template-import-package-id
title: 专家导出后导入把显示名当包 ID 导致非法名导入失败且标识漂移
type: B
author: CharlesWang2030
author_email: 93426525@qq.com
modules: [jiuwenswarm/server/runtime]
files: [jiuwenswarm/server/runtime/extension_package_manager.py, tests/unit_tests/server/extensions/test_extension_package_manager.py, tests/unit_tests/server/assets/test_adapters.py]
designs: []
design_note: 本次为专家包身份解析缺陷修复，沿用既有 agent_template 包规范，无独立设计文档
---

# 专家导出后导入把显示名当包 ID 导致非法名导入失败且标识漂移

## 现象与根因

用户创建的专家包统一存放在 `local/{id}/`，`id` 由前端生成，形如 `expert-<uuid>`。创建与更新链路写 manifest 时把显示名同时写入 `name` 和 `display_name`，而导出 zip 的根目录始终是包 ID。

导入链路 `_package_id_from_manifest` 对 `agent_template` 读取 `manifest.name` 作为落库目录名，于是导出包重新导入后出现两类问题：

- 显示名包含冒号等 Windows 非法文件名字符时（如「示例: 专家」），`_commit_imported_package` 以该值创建 staging 目录，Windows 抛 `WinError 267`（目录名无效），导入直接失败；
- 显示名为合法名称时，包被导入为 `local/{显示名}/`，与导出前的包 ID 不一致。同一资产再次导入或按原 ID 更新时找不到原包，标识发生漂移，marketplace 中也留下两个不同 ID 的条目。

包规范要求 manifest 的 `name` 等于包目录名，显示名放在 `display_name`；专家团创建链路已按 `name=package_id` 写入，专家包创建链路是唯一偏离点。

## 修复与决策

1. `_write_agent_template_package` 将 `manifest.name` 写为 `package_id`，显示名继续写入 `display_name`。创建与更新共用该函数，新建和已编辑包都会回到规范形态。
2. 导入身份改为包目录名。新增 `_agent_template_import_package_id`：目录导入与带根目录的归档导入使用包根目录名，落库目录必然在当前平台合法；无根目录的扁平归档没有可用目录名，回退 `manifest.name` 保持既有行为。`_commit_imported_package` 增加仅关键字参数 `package_id_hint`，仅对 `agent_template` 生效，插件与专家团路径不变。
3. 存量兼容按“导出包根目录即原包 ID”处理。旧包 manifest 中的 `name` 仍是显示名，但导出 zip 的根目录没有变化，因此按目录名导入即可保持原 ID；不迁移已安装目录，存量包在下一次编辑时由修复后的写入逻辑自然改写。
4. 落库前统一 manifest 身份：`_agent_template_import_manifest` 在包 ID 与 `manifest.name` 不一致时改写 `name`，并让显示名判重使用改写后的值。显示名可用性按 `_i18n` 口径判断：仅有缺失、空串、全空 dict、`null` 或空白值时，才把旧 `name` 保留为显示名，避免界面退化为内部目录名。落库包、目录名与市场条目因此保持一致，与专家团分支“目录名即身份”的约束对齐。
5. 包名校验按落库方式区分：存在合法包根目录时，`manifest.name` 只要求非空字符串，斜杠、点开头等合法标签字符不再阻断导入，落库前会统一改写为包 ID；无目录名、需要回退到 manifest 作为目录名时，才执行完整的 `reject_package_name` 校验。

未采用“清洗显示名后继续作为包 ID”的方案：清洗只能规避非法字符，无法消除不同显示名映射到不同 ID、同一包重复导入生成新标识的问题，也会让运行时 AgentCard 名称继续与包目录 ID 脱节。

影响范围：新建及编辑后的专家 manifest `name` 变为包 ID，运行时 `AgentCard.name` 与包 ID 一致；专家列表、详情和任务展示继续读取 `display_name`，界面文案不变。专家团、插件的导入逻辑未改动。

## 回归证据

- `tests/unit_tests/server/extensions/test_extension_package_manager.py`：163 项通过、5 项失败。5 项均为专家团路径断言中 Windows `\\?\` 扩展路径前缀与预期路径不一致，移除本次改动后同样失败，与本修复无关。新增用例覆盖：目录导入保留包 ID、归档根目录名优先于旧版显示名、扁平归档回退 manifest 名称、创建-导出-删包-导入往返保持包 ID 与显示名、落库后 manifest 包名同步为目录 ID、全空显示名形态下保留旧名、部分可用显示名不被覆盖、含斜杠或点开头的旧显示名可正常导入、目录名兜底时空/`null`/非字符串名称仍被拒绝。
- `tests/unit_tests/server/assets/test_adapters.py`：21 项通过、5 项失败。失败项在基线同样存在，原因是 `//?/` 路径前缀比较以及 Windows 反斜杠暂存路径被 `assets.import` 契约拒绝。导入夹具目录已改为与 manifest 包 ID 同名，与导出包结构一致。
- `tests/unit_tests/server/extensions/test_agent_template_long_paths.py`：20 项通过。

未运行完整测试套件；Windows 下的真实导出、导入界面操作未复测。
