---
author: yukuanj
author_email: jiayukuan@huawei.com
id: S_02_recursive-directory-scopes
title: A4P 文件工具递归目录授权
type: S
modules: [agent-harness, cron, web-ui]
files:
  - jiuwenswarm/agents/harness/common/a4p/file_scope.py
  - jiuwenswarm/agents/harness/common/a4p/runtime.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/agents/harness/common/tools/a4p_tools.py
  - jiuwenswarm/channels/web/frontend/src/features/A4PAuthorizationModal.tsx
---

# A4P 文件工具递归目录授权

会话和定时任务按工具分别授权。当前目录以 `runtime.paths.cwd` 为准。仅当用户要求包含子目录时才申请递归范围。没有匹配文件时，不自行扩大到父目录或同级目录。

## 范围与匹配

- `list_files.path` 的具体路径只匹配指定目录，`/dir/**` 包含该目录及所有子目录。
- `read_file`、`write_file` 和 `edit_file` 的 `file_path` 支持具体文件和同层文件名模式。`/dir/**` 匹配各层文件，`/dir/**/*.md` 匹配该目录及各级子目录中的 Markdown 文件。非递归写入和修改兼容相对路径。`glob` 和 `grep` 保持原有搜索根规则。
- 递归起点必须是文件系统根目录之下的固定绝对目录。申请时固定解析后的授权根，执行时检查具体路径，拒绝 `..` 和越界链接。同一动作必须同时满足路径与其余约束。

## 凭证与展示

新递归授权在签名动作的路径字段中使用 `{"recursivePath": "/dir/**"}` 等对象。旧字符串凭证不会自动获得递归权限。执行时仍验证原凭证的签名、主体和有效期。

Web 卡片、工具和定时任务摘要显示可读路径。卡片标明包含子目录，部分勾选后按选中的原始动作重新准备凭证。

回归证据见[目录汇总重复申请与递归文件范围](../../../../../../bugfix/jiuwenswarm/agents/harness/common/a4p/B_20261228_2227_a4p-recursive-directory-scopes.md)。
