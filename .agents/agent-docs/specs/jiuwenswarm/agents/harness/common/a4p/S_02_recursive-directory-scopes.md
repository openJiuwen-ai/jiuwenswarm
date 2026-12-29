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

会话和定时任务按工具分别授权。当前目录以 `runtime.paths.cwd` 为准。普通会话仅当用户要求包含子目录时才申请递归范围。没有匹配文件时，不自行扩大到父目录或同级目录。

## 范围与匹配

- `list_files.path` 的具体路径只匹配指定目录，`/dir/**` 包含该目录及所有子目录。
- `read_file`、`write_file` 和 `edit_file` 的 `file_path` 支持具体文件和同层文件名模式。`/dir/**` 匹配各层文件，`/dir/**/*.md` 匹配该目录及各级子目录中的 Markdown 文件。非递归写入和修改兼容相对路径。`glob` 和 `grep` 保持原有搜索根规则。
- 递归起点必须是文件系统根目录之下的固定绝对目录。申请时固定解析后的授权根，执行时检查具体路径，拒绝 `..` 和越界链接。同一动作必须同时满足路径与其余约束。

## 定时任务仅指定文件名时

- `cron_create_job` 和 `cron_get_job` 沿用原有返回结构。Web Agent 按目标任务的 `mode` 和 `project_id` 判断项目归属。新会话为已有任务授权时，按需用 `cron_list_jobs` 确认 ID，再调用 `cron_get_job(job_id)` 查询详情。授权前仍通过权威查询核对任务归属和禁用状态。
- Web 交互回合注入 A4P 授权提示时，`runtime.paths.projectless_tasks_root` 来自当前租户的 `get_projectless_tasks_dir()`。该字段独立于当前会话的 `task_root`、`cwd` 和项目绑定，不增加可信目录。解析失败或目录无法用作递归起点时省略该字段。
- 仅无项目单 Agent 任务（`project_id` 为空串、`default` 或 `default_code`）使用此任务根目录。固定项目按目标项目定位，团队任务不套用无项目根目录。缺少必要信息时先确认，不从授权会话的目录推断。
- 运行目录变化且仅指定文件名时，Agent 可按任务根构造 `write_file` 或 `edit_file` 的范围（例如 `/projects/**/1.txt`），由用户确认跨会话的同名文件权限。固定项目和用户指定路径按具体目标申请。后端沿用既有校验和签名规则，单个文件名不会自动获得递归权限。
- 执行提示提供本轮可用的 `cwd` 和 `outputs`。递归范围要求工具传具体绝对路径。按任务指定位置解析，未指定位置的成品优先放入本轮 `outputs`。不猜测授权会话的目录。

## 凭证与展示

新递归授权在签名动作的路径字段中使用 `{"recursivePath": "/dir/**"}` 等对象。旧字符串凭证不会自动获得递归权限。执行时仍验证原凭证的签名、主体和有效期。

Web 卡片、工具和定时任务摘要显示可读路径。卡片标明包含子目录，部分勾选后按选中的原始动作重新准备凭证。

回归证据见[目录汇总重复申请与递归文件范围](../../../../../../bugfix/jiuwenswarm/agents/harness/common/a4p/B_20261228_2227_a4p-recursive-directory-scopes.md)。
