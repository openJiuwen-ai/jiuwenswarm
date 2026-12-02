---
id: B_20261130_1120_rea-assigned-issue-closure
title: 负责人名下 REA issue 批次核验与残留修复
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup
  - jiuwenswarm/common
files:
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/composerDraftHydrate.ts
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/ReaSetupPage.tsx
  - jiuwenswarm/channels/web/frontend/src/features/reaSetup/reaSetupProgress.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/common/rea_setup.py
  - jiuwenswarm/channels/web/frontend/tests/fixtures/newConversationDraftPreserveExports.ts
  - jiuwenswarm/channels/web/frontend/tests/skillDraftHandoff.test.mjs
  - tests/reaSetupProgress.test.mjs
  - tests/unit_tests/common/test_rea_setup.py
designs: []
design_note: 批次内均为既有 REA 安装、状态投影和输入协议缺陷修复，不改变能力卡分组、安装模式或平台支持规则。
---

# 负责人名下 REA issue 批次核验与残留修复

## 范围

核验 GitCode `openJiuwen/jiuwenswarm` 中负责人为 `xiaotian077` 的开放 issue。
排除用户明确指定的 `#6560`、`#5870`；macOS 专项 `#7325`、`#7335` 暂不处理。

## 最新 develop 已覆盖

| Issue | 结论 | 现有依据 |
| --- | --- | --- |
| #7057 REA/RSI 开关关闭后又打开 | 已修复 | `6fbd61326` 持久化入口开关并从 `config.get` 返回；Gateway 测试覆盖 false/0/string 与保存后 UI reload |
| #7128 增强取消导致基础能力被卸载 | 已修复 | `c11394eed` 取消保留已完成能力，组件环境写入不再隐式把 `connected` 改成 `registered` |
| #7180 断网取消后卡住、重装不恢复 | 已修复 | `c11394eed` 瞬时错误继续轮询，`REA_SETUP_JOB_NOT_FOUND` 清理陈旧作业并重扫；状态写使用跨进程锁与唯一临时文件 |
| #7231 IDA 上传 JSON 依赖 tkinter | 已修复 | REA 文件选择改走桌面桥接或 `path.select_files`，`reaSetupFilePicker.test.mjs` 覆盖 |
| #7294 重装与连接/解绑并发出现 worker closed | 已修复 | `mcp_change_guard` 按连接器名称串行生命周期变更 |
| #7313 Node 26.13.0 不满足 REA 版本 | 已修复 | Node 范围显式接受 `26.13.0`；不兼容受管运行时重新下载并原子替换 |
| #7345 Linux arm64 的 Node 26.13.0 不兼容 | 已修复 | Node runtime manifest 提供 `linux-arm64` 制品；运行时版本判定接受 26.13.0 |
| #7370 npm 目录缺失时不能自动恢复 | 本次修复 | 已绑定受管运行时先校验完整 npm 树；只剩 `npx.cmd` 时绕过旧判定的问题已封堵 |

## 本次残留修复

### #7370 受管运行时的 npm 目录缺失未触发重装

复现截图确认 `node_modules\npm` 被改名为 `npm-bak` 后，受管 `npm` 和 `npx` 入口都会报
`MODULE_NOT_FOUND`。原实现虽然已有 `node + npx + npx-cli.js` 完整性检查，但
`ensure_node_runtime()` 会先把仍存在的 `npx.cmd` 解析为可用运行时并提前返回，实际的
完整性检查和重装从未执行。

现在仅在首选路径位于 Workswarm 受管 Node 根目录时，先校验整个受管运行时；缺少 npm 树
时重新下载并原子替换。系统 Node、其他非受管路径及组件检测逻辑不变。

Windows 上资源管理器或临时句柄可能阻止重命名受管 Node 根目录。原子替换遇到
`PermissionError` 时，安装器改为从已校验的 staging 只补充缺失文件，保留现有 `node.exe`
不动；npm 树恢复后仍执行完整可用性校验，避免把部分复制误判为成功。

基础环境损坏时，状态检测也不能再等待 REA MCP 的完整探测超时。现在先执行本地基础扫描；
基础未就绪时立即返回空能力卡片和“REA base environment is not ready”，只有基础可用后才
验证 REA MCP。npm 树被改名时，检测可快速结束，再由一键安装执行运行时恢复。

### #7319 Skill marker 位于 query 末尾

发送时 `selectedSkills` 只把缺失 marker 追加到正文末尾。现在统一把已选 Skill marker
去重后放在用户正文之前，保证模型侧输入稳定为 `skill marker + user query`。

### #7353 IDA/JEB 无效配置被当成可用

原实现只校验 JSON 是对象、URL 以 `http://` 开头。现在：

- IDA JSON 必须包含非空 `command` 或非空 `mcpServers`；
- 已登记的 IDA JSON 文件在扫描时也要重新校验；
- JEB URL 必须是带主机名、无内嵌凭据的 HTTP(S) URL；
- 已完成配置的人工/License 组件仍保留“配置”入口，允许修正。

### #7388 所有适用范围完成后仍显示“继续安装”

原统计把 `unsupported` 计入“未安装”，导致按钮永远存在。现在未安装数与完成判定排除
固定平台不适用项；所有适用范围安装完成时隐藏“继续安装”并显示完成提示。

### #7390 切换 REA 时不展示旧缓存

REA 扫描结果按 workspace 写入前端缓存。重新进入页面时先显示旧快照和检测指示，随后由
最新扫描整体替换；缓存无效或作业丢失时清除，缓存不作为最终状态权威。

### 配置失败时弹窗没有可见反馈

配置 IDA/JEB 等人工能力时，前端将弹窗保持打开，并把接口错误写入页面级错误状态。
页面级错误渲染在模态遮罩后，用户只能看到确认按钮恢复，表现为“点击没反应”。

现在错误同时在当前配置弹窗内部以 `role="alert"` 展示；弹窗期间页面级错误不重复渲染。
用户修正路径或 JSON 后可原地再次确认。

## 验证范围

后端：

```text
tests/unit_tests/common/test_rea_setup.py
  89 passed, 3 skipped

tests/unit_tests/gateway/test_rea_setup_handlers.py
  18 passed

AgentServer/MCP targeted tests
  53 passed, 6 skipped

experimental switch focused tests
  68 passed
```

前端：

```text
npm run test:rea-setup-progress
  27 passed

npm run test:new-conversation-draft-preserve
  12 passed

npm run build
  passed
```

## 暂不处理

- `#7325`：报告环境为 macOS，等待 macOS 专项验证。
- `#7335`：macOS 增强能力安装失败，按用户要求暂不处理。
