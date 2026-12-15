---
id: B_20261215_1242_prefer-system-ui-font
title: 界面字体改为系统 UI 优先并移除全局负字距
type: B
author: yuhaiquan
author_email: 384127717@qq.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/channels/web/frontend/src/styles
  - jiuwenswarm/channels/web/frontend/src
files:
  - jiuwenswarm/common/system_plugin_recovery_sidecar.py
  - jiuwenswarm/channels/web/frontend/src/styles/foundation.css
  - jiuwenswarm/channels/web/frontend/src/index.css
designs: []
design_note: 按外部字体显示优化提案与 WorkBuddy 同机对比结论直接实施，无独立设计文档；取舍决策记录于正文。
---

## 复现与影响

Windows 环境下 JiuwenSwarm 界面文字的衬线感和锯齿感较明显，整体阅读体验偏生硬；与 WorkBuddy 同机同缩放对比差距明显。`body` 继承链全局生效，聊天正文、侧边栏、输入框、设置页等全部页面受影响；系统插件状态恢复紧急页（`system_plugin_recovery_sidecar.py` 内嵌 HTML 的 `_PAGE_STYLE`）复制了同一份 body 样式，观感与主界面一致地偏紧。来源为用户反馈，归档至 [GitCode openJiuwen/jiuwenswarm Bug #8472](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8472)。

## 根因与处理

根因有两点：

1. `foundation.css` 全局字体栈微软雅黑优先。雅黑自带拉丁字形，Windows 上英文和数字也命中雅黑字形，混排观感生硬。
2. `index.css` 的 `body` 上声明 `letter-spacing: -0.02em`，作为继承属性全站收紧字距，小字号下发虚。

处理：`--font-body` 前置 `system-ui`，拉丁与数字字形命中系统 UI 字体（Windows 为 Segoe UI），CJK 字形逐级回退 Microsoft YaHei / PingFang SC；删除 `body` 全局负字距，字距回归字体默认；`--font-display` 收敛为 `var(--font-body)` 单源引用，唯一 CSS 消费点为 `tailwind.config.js` 的 display 档。用户自定义字体与字体预设机制（`appearancePreferences.ts` 的 `UI_FONT_PROPERTIES` 成对内联覆盖）不受影响，用户有偏好时覆盖仍生效，默认档位才落到新栈。

有意不做：调整 Electron 渲染参数（留待实机验证后再评估）、逐处补偿字距（影响面大且破坏现有局部字距设计）。同步修复内嵌副本：`system_plugin_recovery_sidecar.py` 的 `_PAGE_STYLE` body 改为同一字体栈并删除负字距，`test_system_plugin_recovery.py` 的页面字体断言同步更新。releases/0.2.11 侧的同构变更经姊妹 PR !12521 投放，GitHub 侧配对 PR 为 openJiuwen-ai/jiuwenswarm#15809。

## 回归验证

- 候选 `b599e99d62` 上全量 `git grep letter-spacing` 复核：剩余 3 处负值（`WebUISplashGate.css:46` 的 -0.3px、`index.css:834/896` 的 -0.01em）均为局部显式声明，不依赖 `body` 继承，删除全局负字距无级联回归。
- `--font-display: var(--font-body)` 在 CSS 自定义属性计算值阶段链式替换，渲染与字面值等价；`appearancePreferences.ts` 对两变量成对 setProperty/removeProperty，无单边歧义状态；`WebUIThemeProvider.tsx` 读取 `--font-body` 声明值赋 antd token 合法。
- 无用户可见文案变更，不涉及国际化；前端两个 CSS 无对应前端测试面，sidecar 恢复页由 `test_system_plugin_recovery.py` 覆盖（12 用例含字体栈断言；本机 venv 缺 `agent_gateway.common.extension_workspace`，7 个依赖该导入的用例为与本次改动无关的既有失败，页面渲染用例通过）。
- 修改前界面截图与 WorkBuddy 同机 100% 缩放对照已留档；Windows 100%/125%/150% 显示缩放下的清晰度对比、聊天正文/侧边栏/输入框/设置页前后对比及 macOS 回归待实机验收后补充。
- openJiuwen-bot AI 检视结论 PASS（Must Fix 0）；本文档即行内意见 CR-12524-001（Should Fix：bugfix 未登记 B_ 文档）的整改登记，登记范围随 sidecar 修复提交扩展（由 !12524 后续行内意见指出并同步修正）。
