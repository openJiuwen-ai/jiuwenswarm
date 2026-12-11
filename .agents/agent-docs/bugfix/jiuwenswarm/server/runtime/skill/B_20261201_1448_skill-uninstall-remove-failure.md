---
id: B_20261201_1448_skill-uninstall-remove-failure
title: 技能卸载删除目录失败仍返回成功
type: B
author: liujiayu75
author_email: liujiayu29@huawei.com
designs: []
design_note: 无独立 D；在既有 skills.uninstall 返回契约内补齐删除失败语义，不改变成功路径。
modules:
  - jiuwenswarm/server/runtime/skill
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - tests/unit_tests/agentserver/test_skill_uninstall_remove_failure.py
---

# 技能卸载删除目录失败仍返回成功

## 现象与影响

Windows 下 `SKILL.md` 被其他进程占用时，Web 端卸载技能会显示“已卸载”，但技能仍在“已添加技能”列表，技能目录和 `SKILL.md` 也仍在磁盘上。资源管理器删除 `SKILL.md` 提示文件正在被进程占用。

后端实际已出现 `删除目录失败（已重试 3 次）`，但 `skills.uninstall` 仍返回 `{"success": true, "restorable": false}`；账本记录被删除后，下一次 `_register_unmanaged_local_skills` 扫描因 `SKILL.md` 仍在而重新登记该技能。用户会误以为技能已移除，实际仍可被 Agent 加载和使用，残留文件也无法通过重复卸载清理。

关联 Issue：[#7555](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7555)。

## 关联契约

无独立设计文档。`skills.uninstall` 的成功语义是技能目录已移除且账本已清理；失败时应返回 `success=false` 并保留安装态。`_safe_rmtree` 已负责 Windows 文件占用的重试，并通过布尔返回值表达最终结果；调用方此前未消费该结果。

## 根因与修复决策

- **根因**：`SkillManager._handle_enterprise_skills_uninstall`（安装记录路径）与 `_uninstall_skill_body`（普通路径）都直接调用 `_safe_rmtree(dest)`，忽略返回值，随后继续删除 `local_skills` / `installed_plugins` / enabled 配置并返回成功。
- **修复**：新增 `_remove_skill_copies`，先删除主目录；主目录删除失败时立即返回 `SKILL_REMOVE_FAILED`，保留账本和配置。主目录成功后再清理 mirror 副本，mirror 失败仅记录 warning，不把已删除的主技能重新登记。
- **错误信息**：`_skill_remove_failed_result` 返回失败的技能名和可读原因，不把本机绝对路径回传给前端；完整失败路径只写 SkillManager warning 日志。Web 卸载包装层会把它映射为 `error_code` / `error_message`，前端展示失败而不是成功 toast。
- **未采用**：在主目录删除失败后仍清账本、由下次扫描自愈。这正是原缺陷的假成功路径，无法让用户知道文件仍被占用。

## 回归证据与适用范围

新增 `tests/unit_tests/agentserver/test_skill_uninstall_remove_failure.py`：

```text
pytest tests/unit_tests/agentserver/test_skill_uninstall_remove_failure.py -q --no-cov
4 passed
```

覆盖：

- 普通卸载路径在 `_safe_rmtree` 返回 `False` 时返回失败，目录与本地技能账本保留；
- 普通卸载正常删除时仍返回成功并清账本；
- 安装记录/企业路径删除失败时返回失败，安装记录保留；
- 主目录删除成功但 mirror 副本删除失败时仍返回成功并清账本，mirror 残留由 warning 追踪。

0.2.11 分支已包含原始修复提交 `80220b234`；本 PR 补齐 mirror 清理失败边界回归，作为对应 0.2.10 PR 的 0.2.11 独立交付。

同时回归技能管理相关用例：

```text
pytest tests/unit_tests/agentserver/test_skill_manager_enterprise_state.py \
  tests/unit_tests/agentserver/test_skill_manager_path_safety.py \
  tests/unit_tests/agentserver/test_skill_manager_enable_disable.py -q --no-cov
125 passed, 1 skipped
```

修复前已在本地 Web UI 复现（技能 `skill-demo`，`SKILL.md` 被 Python 进程占用）：页面提示“已卸载: skill-demo”，列表仍显示该技能，资源管理器提示文件正在使用。修复后在本地重启 AgentServer，通过 Web UI 复测失败语义：锁定 `skill-demo/SKILL.md` 时卸载返回失败提示和 `error_code=SKILL_REMOVE_FAILED`，技能、目录和账本均保留；释放文件后再次卸载成功，技能从列表消失，目录与账本均已清理。随后错误文案改为不包含本机绝对路径（完整路径只写后端日志），该返回内容由单测覆盖；另用真实文件占用直接调用卸载接口验证，结果与 UI 一致。

适用范围：普通技能、安装记录/企业路径及 Web/Agent 卸载入口；不涉及技能包成员备份、mirror 内容修复或 Windows 文件句柄管理。
