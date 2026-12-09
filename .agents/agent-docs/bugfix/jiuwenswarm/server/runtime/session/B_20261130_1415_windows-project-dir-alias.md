---
id: B_20261130_1415_windows-project-dir-alias
title: Windows 项目目录尾点/尾空格别名绕过创建查重
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - jiuwenswarm/server/runtime/session
files:
  - tests/unit_tests/test_project_store.py
designs: []
design_note: 对现有项目目录唯一性契约的小范围实现修复，无独立设计文档。
---

# Windows 项目目录尾点/尾空格别名修复记录

## 现象与影响

Issue：#7441。

Windows 普通路径分量末尾的点和空格通常会被忽略，`<root>\alpha` 与 `<root>\alpha.` 因而可指向同一目录。原创建查重只使用 `normcase(normpath(...))`，允许同一 `work_mode` 登记两个项目 ID，却共同写入一个物理工作区。

真实 `_create_project` 隔离探针在 `v0.2.9` 与 `develop@7837dd232` 均复现：两次创建成功、两个项目 ID、`Path.samefile=True`、落库两条。

## 修复范围与决策

原候选在 `_normalize_path_for_match` 之外新增 Windows 别名比较键，只改创建查重、TUI 目录复用和显式会话绑定的匹配规则，不回写原始 `project_dir`。该候选在旧基线 `f38d1220b` 上验证为 430 项定向测试通过。

2026-12-09 通过普通 merge 整合 `upstream/develop`（先至 `c92872ec`，再跟进验证期间发布的 `c15e47c7c`）后，路径安全边界 `resolve_project_dir()` 已在 `create_project_checked` 创建前执行严格 canonicalization。普通 Windows 尾点/尾空格别名因而得到相同的规范路径，既有可见项目路径查重会直接抛出 `ProjectDirConflict`，原 Issue 的重复创建入口已由该安全边界覆盖。

经用户确认，最终 PR 保留 `develop` 的 canonical path 安全契约，不再维护与之重复的原别名比较键和原始路径拼写承诺。最终生产代码相对 `develop` 无差异；本 PR 收敛为原 Issue 的 Windows 回归覆盖，参数化验证 `alpha.`、`alpha ` 和 `alpha .` 三种别名均无法绕过创建查重，且落库仅保留首个项目。

原候选关于保留原始路径拼写、扩展路径与真实尾空格目录独立绑定的测试不属于最终 canonical path 契约，已随冲突实现一并撤下。Cron、会话迁移和生命周期逻辑仍不由本 PR 修改。

## 验证

合并后的新增回归使用真实临时目录，确认首个项目保存的是 `Path.resolve()` 后的规范路径，第二次别名创建抛出 `ProjectDirConflict`，`projects.json` 仅含首条记录。

```text
python -m pytest tests/unit_tests/test_project_store.py -o addopts='' -q
44 passed in 8.78s
```

`uv lock --check --offline` 解析 341 个包成功。完整合并结果的其余定向验证与 CI 状态以最终 merge head 为准，不沿用旧候选结果。

## 资料同步

保留本 B 记录及必要索引条目，不包含其他文档的重排或失效链接清理。无需新增 spec 或 feature。
