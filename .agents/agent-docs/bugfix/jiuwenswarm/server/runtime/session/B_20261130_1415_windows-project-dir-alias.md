---
id: B_20261130_1415_windows-project-dir-alias
title: Windows 项目目录尾点/尾空格别名绕过创建查重
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/server/runtime/session/project_store.py
  - tests/unit_tests/test_project_store.py
designs: []
design_note: 对现有项目目录唯一性契约的小范围实现修复，无独立设计文档。
---

# Windows 项目目录尾点/尾空格别名修复记录

## 现象与影响

Issue：#7441。

Windows 普通路径分量末尾的点和空格会被文件系统忽略，`<root>\alpha` 与 `<root>\alpha.` 指向同一目录。项目创建却只按 `normcase(normpath(...))` 查重，导致同一 `work_mode` 可登记两个不同 `project_id`，但二者共用同一物理工作区，破坏项目间的数据隔离。

使用真实 `_create_project` 在 `%TEMP%` 隔离目录中依次创建上述两个路径，`v0.2.9` 和 `develop@7837dd232` 均得到：两次成功、两个项目 ID、`Path.samefile=True`、落库两条。未修改本机真实项目列表。

## 关联设计与当前契约

无独立 D。现有 `create_project_checked` 契约要求同一 `work_mode` 内可见项目的目录不得重复；`resolve_session_project_binding` 应使用相同的路径等价语义。本修复不改变协议、持久化结构或跨模式隔离规则。

## 根因与修复决策

`_normalize_path_for_match` 的 `normpath` 不处理 Windows 尾点/尾空格别名，使 `create_project_checked` 将同一目录误判为两个不同路径。

修复仅在 Windows 比较键中增加 `os.path.abspath()`，利用系统路径语义消除这些后缀，再执行原有 `normcase`；POSIX 继续走原有 `normpath` 分支，尾点/尾空格目录保持独立。会话绑定改为复用同一内部函数，避免两处规则漂移。

未采用 `realpath`：它会引入额外的链接解析语义，且实测对不存在的尾点路径不能稳定消除后缀。本修复只生成比较键，不回写用户原始 `project_dir`，不改变路径拼写。

## 回归证据与适用范围

新增 `test_project_dir_trailing_suffix_matches_platform_semantics`，参数覆盖 `.`、空格、` .`：

- 修复前：3 failed, 41 deselected，三项均为 `DID NOT RAISE ProjectDirConflict`。
- 修复后：3 passed, 41 deselected；同时验证 Windows 会话绑定接受同一物理目录的别名。
- POSIX 分支断言相同后缀目录仍可独立创建，不改变合法平台语义。

首轮 AI 检视指出 Windows `abspath` 会把空路径和相对路径意外转换为进程 CWD。新增两个非绝对路径用例后，修复前分别得到 CWD 与 CWD 下拼接路径（2 failed）；将调用条件收紧为“Windows 且绝对路径”后，空输入仍返回 `"."`，相对路径保持原样。新增用例合计 5 passed，核心目录别名行为不变。

最终候选已变基到 `develop@f38d1220bca16c3afad63a44d65825955c14704d`；真实 handler 探针在该基线上再次返回 `CONFLICT`。相关测试：

```text
python -m pytest tests/unit_tests/test_project_store.py \
  tests/unit_tests/server/test_project_handlers.py \
  tests/unit_tests/server/test_archive_lifecycle.py -o addopts='' -q
234 passed in 37.37s
```

同一真实 handler 探针修复后输出：首次创建成功，第二次返回 `CONFLICT`，`project_ids_created=1`、`persisted_projects=1`、`same_physical_directory=True`，临时数据删除成功。

`py_compile`、`git diff --check` 和 `git diff --cached --check` 均通过。验证环境为 Windows 11、Python 3.13.13；未运行完整仓测试，未执行真实模型调用。

## 防错模式与资料同步

比较键可以继续规范化，但不得覆盖运行时或持久化的原始路径值。相关资料仅新增本 B 记录并刷新文档索引；无需新增 spec 或 feature。

## 遗留与后续

存量重复项目不会自动合并，避免未经确认迁移用户文件；本修复只阻止后续创建。Issue 与 PR 的 CI/评审状态在提交后跟踪。
