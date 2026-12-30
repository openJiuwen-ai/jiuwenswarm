---
id: B_20261229_1155_enterprise-agent-picker
title: 企业版历史会话的 Agent 选择页无法滚动到列表末尾
type: B
author: yandong1109
author_email: yandong@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/EnterpriseEntry.tsx
  - jiuwenswarm/channels/web/frontend/src/index.css
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/enterpriseUserEntry.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/enterpriseEntryLayout.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/fixtures/enterpriseEntry.html
  - jiuwenswarm/channels/web/frontend/README.md
  - jiuwenswarm/channels/web/frontend/README_en.md
designs: []
design_note: 企业版历史会话选择页的局部修复，沿用原有身份匹配和跳转规则，无独立设计。
---

# 企业版历史会话的 Agent 选择页无法滚动到列表末尾

## 现象与根因

[问题 #9213](https://gitcode.com/openJiuwen/jiuwenswarm/issues/9213) 中，用户刷新历史会话链接后需要重新选择 Agent。在 1366 × 768 的浏览器窗口中，模拟 Manager 返回 40 个可用选项。页面渲染了全部按钮，但鼠标滚轮无法将最后一项和底部操作滚入视口。

聊天工作区禁用了文档纵向滚动。选择页仅设置最小高度，长列表会撑高整页，列表和页面都没有可滚动的容器。

## 修复与行为边界

- 选择页占满可用高度，允许在小窗口内滚动。候选列表独立滚动，每行按内容高度排版，长名称可换行。仅在选择页显示期间放宽工作区的最小宽度限制。
- 历史链接匹配不到原 Agent 与匹配到多项时分别说明原因。用户可以按显示名称筛选已取得的候选。没有搜索结果时可以清空搜索，账号没有任何可用 Agent 时仍显示授权提示。
- 使用界面语言显示提示和无障碍标签。只有保留组织标识 `__none__` 的占位名称跟随语言切换，业务名称保持原文。
- [聊天中主动切换 Agent](../B_20261126_1940_enterprise-agent-switch-route.md) 与恢复历史链接使用不同的导航规则。此处沿用历史链接路径，只有唯一匹配才自动进入。搜索不请求新授权，也不改变选择后的身份参数。

## 回归验证

在前端目录下运行 `node tests/enterpriseUserEntry.test.mjs`，覆盖有效、失效及有歧义的历史链接、同名候选、无授权和身份参数隔离。用 `TEST_APP_BASE=/subpath` 重跑以检查子路径。

运行 `node --test tests/enterpriseEntryLayout.test.mjs`，使用 Playwright Chromium 和模拟的身份、Manager 响应。先用滚轮到达第 40 项，再检查筛选、清空、双向语言切换及重新打开页面后的语言。缩至 320 × 400 时检查换行文字边界和键盘访问底部操作。可通过 `WEBUI_PLAYWRIGHT_MODULE` 和 `WEBUI_CHROME_PATH` 指定已有的 Playwright 和浏览器。

在 Chromium 145 中，滚轮可以到达最后一项。窗口缩至 320 × 400 后，从搜索框连续按 Tab 可依次访问第 40 项、返回登录页和重试按钮。选择 Agent 后保留原会话路径。能否读取原会话内容仍由服务端权限和会话归属决定。

![模拟 40 个候选时，列表末项与底部操作均可见](B_20261229_1155_enterprise-agent-picker.png)
