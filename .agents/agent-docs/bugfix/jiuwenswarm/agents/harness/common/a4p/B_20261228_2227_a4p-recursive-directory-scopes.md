---
id: B_20261228_2227_a4p-recursive-directory-scopes
title: A4P 目录汇总重复申请与递归文件范围
type: B
author: yukuanj
author_email: jiayukuan@huawei.com
modules: [agent-harness, cron, web-ui]
files:
  - jiuwenswarm/agents/harness/common/a4p/file_scope.py
  - jiuwenswarm/agents/harness/common/a4p/runtime.py
  - jiuwenswarm/agents/harness/common/tools/a4p_tools.py
  - jiuwenswarm/agents/harness/common/rails/runtime_prompt_rail.py
  - jiuwenswarm/channels/web/frontend/src/features/A4PAuthorizationModal.tsx
  - jiuwenswarm/channels/web/frontend/tests/a4pAuthorization.test.mjs
  - tests/unit_tests/agentserver/test_a4p_read_scope.py
  - tests/unit_tests/agentserver/test_a4p_runtime.py
  - tests/unit_tests/agentserver/test_system_prompt_restructure.py
designs: []
design_note: 按问题 GitHub-16341 的截图、现有文件授权逻辑与用户确认的四工具递归范围修复，无独立设计文档。
---

# A4P 目录汇总重复申请与递归文件范围

## 现象与定位

[问题 #16341](https://github.com/openJiuwen-ai/jiuwenswarm/issues/16341) 中，用户要求汇总当前目录。第一次批准了浏览 `work` 与读取 `work/*`，第二次申请浏览其父目录和同级的 `outputs`。这两个目录均超出原授权。截图没有证明同一范围的凭证失效。

## 修复决策

按[递归目录授权规约](../../../../../../specs/jiuwenswarm/agents/harness/common/a4p/S_02_recursive-directory-scopes.md)区分当前目录与递归任务。提示模型按 cwd 定位当前目录，无匹配时告知用户。需要遍历子目录时，按工具分别申请递归范围。即使批准 `work/**`，也不覆盖父目录和同级目录。

SDK 的字符串匹配允许星号跨分隔符，旧版读取凭证又可能把末尾双星号用作单层文件名模式。新递归范围使用独立的签名对象，在实际路径匹配后按同一动作核对其他约束，再交给 SDK 验证原凭证。这样可避免升级后扩大旧授权，并可让递归文件名模式匹配根目录本层。写入和修改的普通文件名模式也按单层检查。

## 回归与边界

基线为 `4dd89fb846`。macOS、Python 3.13，使用仓库锁定的 agent-core 和 agent-security 源码。定向 pytest 500 项通过，覆盖实际签发、会话与定时任务、部分勾选、重载、旧凭证、目录替换、外链、同名前缀目录和中英文提示。Web 授权卡、设置、语言资源测试共 38 项通过。离线 Chromium 用模拟审批数据检查中英文卡片在 320 和 560 像素宽度下的展开与收起。

未重放报障企业集群或真实模型会话。路径校验与文件操作之间仍需由文件系统沙箱防范并发替换。

## 定时任务同名文件的补充验证

[问题 #16370](https://github.com/openJiuwen-ai/jiuwenswarm/issues/16370) 的截图显示授权申请列出了当前会话的 `work/1.txt` 和 `outputs/1.txt`。后续运行可能分配到另一个目录，当前会话的两个精确路径都不能覆盖新目录。截图本身未记录后续运行的校验结果。

首版在审批前由后端将单个文件名扩展为递归范围。后续按用户确认的职责划分，改由 Agent 显式构造范围，保留审批卡展示、签名格式和运行时的具体路径校验。

首版验证基线 `582fe23911`，macOS、Python 3.13。定向 pytest 512 项通过，Web 授权卡和设置测试 28 项通过。另以模拟任务查询及内存网关存储回放 Web 授权、重载凭证和权限确认。两个后续会话分别通过 `write_file` 写入 `1.txt`，读回内容均为 `11`，授权会话未写入。其他任务、其他文件名及根目录外的路径未命中。未连接真实企业集群或在线模型。

### 新会话为已有任务授权

授权会话可能绑定其他项目，无法据此推断目标任务的目录。`cron_create_job` 和 `cron_get_job` 保持原有返回结构。Web Agent 根据目标任务的模式和项目归属识别无项目单 Agent 任务，使用 `runtime.paths.projectless_tasks_root` 提供的当前租户任务根目录。Agent 根据[递归目录授权规约](../../../../../../specs/jiuwenswarm/agents/harness/common/a4p/S_02_recursive-directory-scopes.md)提交完整范围。若仍提交 `1.txt`，审批卡和重载后的凭证都保留相对路径。

基线 `83766ae8ad`，macOS、Python 3.13，使用锁定的 agent-gateway `7c541de9`。定向 pytest 738 项通过，Web 授权卡和设置测试 28 项通过。覆盖在另一项目会话中按名称查找禁用任务、查询详情和申请授权，另验证租户切换、授权开关、重复刷新与目录不可用时的处理。使用模拟网关和审批回放创建、跨会话查询、从 `runtime.paths` 读取根目录、显式申请和重载凭证，两个运行会话的 `work/1.txt` 分别读回 `11`。未使用真实集群或在线模型。
