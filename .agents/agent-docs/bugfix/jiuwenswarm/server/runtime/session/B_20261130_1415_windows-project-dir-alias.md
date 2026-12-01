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

Windows 普通路径分量末尾的点和空格通常会被忽略，`<root>\alpha` 与 `<root>\alpha.` 因而可指向同一目录。原创建查重只使用 `normcase(normpath(...))`，允许同一 `work_mode` 登记两个项目 ID，却共同写入一个物理工作区。

真实 `_create_project` 隔离探针在 `v0.2.9` 与 `develop@7837dd232` 均复现：两次创建成功、两个项目 ID、`Path.samefile=True`、落库两条。

## 修复范围与决策

保留原 `_normalize_path_for_match` 作为存量调用方的比较键，新增仅供创建查重、TUI 目录复用和显式会话绑定使用的别名比较键。Cron、会话迁移和生命周期逻辑不扩大别名接受范围。

别名比较键遵循以下边界：

- 普通 Windows 绝对路径通过 `abspath()` 消除尾点/尾空格别名；POSIX 保持原语义。
- `\\?\` 扩展长度路径保留其命名空间语义，不调用 `abspath()`。
- 分隔符前、可选尾点后的空格可寻址真实尾空格目录。比较时用外部路径不可含的控制符暂代这些空格，再对整条路径调用 `abspath()`，同时保留父目录单尾点别名与多尾点真实目录的区别，并兼容多个末尾分隔符。
- 比较键只用于匹配，不覆盖保存或运行时使用的原始 `project_dir`。

`create_project_checked` 仍在原有文件锁内查重：同模式可见别名项目阻止创建；只有旧路径匹配或唯一别名匹配确定的隐藏记录才可恢复。TUI 查询优先沿用旧路径绑定，再复用唯一可见别名；新增别名命中隐藏项目时进入既有恢复流程。查询直接检查原始记录，仅反序列化实际命中项，避免无关损坏记录影响正常目录。

未采用 `realpath`，避免引入额外链接解析语义。存量重复项目不自动合并。

## 验证

真实创建探针最终结果为：第二次 `alpha.` 返回 `CONFLICT`，仅保留一个项目 ID 和一条项目记录，二者仍指向同一物理目录，临时数据删除成功。

补充真实 `_create_project` 探针确认：`alpha \` / `alpha .\` 的第二次创建返回 `CONFLICT`，显式绑定接受该别名；`alpha\leaf \` / `alpha..\leaf \` 可独立创建不同项目，跨项目显式绑定返回 `BAD_REQUEST`。两项新增回归在旧实现上为 2 failed，修复后通过。

回归覆盖普通尾点/尾空格、扩展路径、真实尾空格的一个/两个末尾分隔符、`alpha \` / `alpha .\` 同目录冲突、父目录单尾点别名、`alpha..` 真实父目录独立创建与显式绑定校验、可见/隐藏重复记录、多隐藏别名候选冲突且不恢复、TUI 可见复用与隐藏恢复，以及无关非法记录不影响目录查询。POSIX 分支继续验证同名目录可独立存在。

静态门禁报告 `sanitize_project_dir_name` 的局部 `import re` 覆盖新增模块级导入（G.VAR.03）；已删除局部导入并复用模块级依赖。同步校正 legacy/Cron docstring，明确其与显式会话绑定的别名键边界。该轮 UT 门禁通过，本地最终复验为下述 430 项。

```text
python -m pytest tests/unit_tests/test_project_store.py \
  tests/unit_tests/server/test_project_handlers.py \
  tests/unit_tests/server/test_archive_lifecycle.py \
  tests/unit_tests/server/test_session_metadata.py -o addopts='' -q
430 passed in 85.28s
```

`session_metadata.py`、`lifecycle.py` 和对应会话测试与基线 `f38d1220b` 无差异。`py_compile`、`git diff --check` 和 `git diff --cached --check` 通过。验证环境为 Windows 11、Python 3.13.13；未运行完整仓测试、本地静态检查工具或真实模型调用。

## 资料同步

保留本 B 记录及必要索引条目，不包含其他文档的重排或失效链接清理。无需新增 spec 或 feature。
