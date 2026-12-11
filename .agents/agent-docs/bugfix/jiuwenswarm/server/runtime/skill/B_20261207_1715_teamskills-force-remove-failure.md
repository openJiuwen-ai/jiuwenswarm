---
id: B_20261207_1715_teamskills-force-remove-failure
title: Team Skills Hub force 初始化删除失败仍返回成功
type: B
author: liujiayu75
author_email: liujiayu29@huawei.com
designs: []
design_note: 无独立 D；在既有 Team Skills Hub init 返回契约内补齐删除失败语义，不改变成功路径。
modules:
  - jiuwenswarm/server/runtime/skill
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - tests/unit_tests/agentserver/test_skill_manager_team_skills_hub.py
---

# Team Skills Hub force 初始化删除失败仍返回成功

## 现象与影响

`skills.teamskillshub.init` 在目标目录非空且 `force=true` 时，应清空目标目录并重新生成脚手架。当前实现忽略 `_safe_rmtree(target_dir)` 的返回值；Windows 文件占用或权限不足导致删除失败时，仍继续创建目录、覆盖 `SKILL.md` 并返回 `success=true`。最终目录保留旧文件和新模板，进入新旧混合状态。

同一入口还存在 `force` 类型问题：`bool(params.get("force", False))` 会把字符串 `"false"` 解析为 `True`，HTTP query 或错误类型的 JSON 值可能意外触发强制删除。

## 关联设计与当前契约

无独立设计。修复保持现有 `skills.teamskillshub.init` 成功返回和路径安全边界不变，只补齐删除失败与参数类型失败语义。关联 Issue #7895；它与 #7555 同属“删除失败被吞”问题，但本缺陷入口是 TeamSkills Hub init，不是技能卸载。

## 根因与修复决策

根因链：

1. 目标目录非空时调用 `_safe_rmtree(target_dir)`；
2. `_safe_rmtree` 在 Windows 重试三次仍失败时返回 `False`，不抛异常；
3. 调用方未检查返回值，继续 `_mkdir_long` 并写入 `SKILL.md`；
4. 删除失败被覆盖为成功；
5. `force` 使用 `bool()`，非空字符串 `"false"` 被当作 true。

修复决策：

- `force` 不再使用 `bool()`：布尔值原样接受；字符串 `"true"` / `"1"` 解析为 true，`"false"` / `"0"` / 空字符串解析为 false；其他形态返回 `invalid_params`，不进入删除路径；
- `_safe_rmtree` 返回 `False` 时返回 `SKILL_REMOVE_FAILED`，不创建目录、不写入 `SKILL.md`、不刷新索引；
- 删除后再次检查目标目录不存在，防止删除函数返回成功但目录仍存在；
- 不新增第二套删除 helper。现有 `_remove_skill_copies` 会按 basename 清理 mirror，不适合可能位于子目录中的 init 目标，因此只复用 `_skill_remove_failed_result` 的稳定错误形状。

## 回归证据与适用范围

候选版本：`upstream/develop@3aae23d5c` 工作区上的修复。

定向测试：

```text
tests/unit_tests/agentserver/test_skill_manager_team_skills_hub.py
53 passed

tests/unit_tests/agentserver/test_skill_index_refresh_nonblocking.py -k team_skills_hub_init
1 passed

tests/unit_tests/agentserver/test_skill_uninstall_remove_failure.py
3 passed
```

新增覆盖：

- 删除失败：返回 `SKILL_REMOVE_FAILED`，旧目录、旧 `SKILL.md`、旧文件均保留；
- 删除函数返回成功但目录仍存在：返回失败，不覆盖旧内容；
- `force` 为 `false` / `"false"` / `"FALSE"` / `"0"` / 空字符串 / `None`：按 false 处理，返回“目标目录非空”，不删除、不写入；
- `force` 为未知字符串：返回 `invalid_params`，不删除、不写入；
- `force=true` / `"true"` / `"1"` 且删除成功：旧文件清除，新模板写入，返回成功。

未覆盖：真实浏览器页面点击和真实 Windows 文件句柄 UI 流程；接口层行为已由 handler 和故障注入覆盖。

## 防错模式与资料同步

删除操作必须检查删除函数的实际结果，并在删除后复核目标状态；会触发破坏性操作的布尔参数不能使用 `bool(value)` 做字符串兼容转换。

本次同步新增本 B 记录并运行文档索引生成；未修改当前 spec，因为现有 RPC 返回形状和路径边界未变。

## 遗留与后续

#7555 已修复卸载路径；本记录补齐 TeamSkills init 的同类入口。后续若引入统一的删除结果 helper，可把两处错误码和日志语义进一步收敛。真实 Windows 文件占用场景可在发布前补一次手工回归。
