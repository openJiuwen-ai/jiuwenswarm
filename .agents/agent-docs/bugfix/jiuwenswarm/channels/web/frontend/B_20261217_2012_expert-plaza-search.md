---
id: B_20261217_2012_expert-plaza-search
title: 专家广场按关键词搜索时混入无关的已安装专家
type: B
author: dingchi
author_email: dingchi5@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/agentFilePreviewRetry.test.mjs
designs: []
design_note: 修复现有广场搜索与个人目录的展示边界，沿用 agent_templates.list 契约，无独立设计。
---

# 专家广场搜索混入已安装专家

## 现象和根因

[Issue #8230](https://atomgit.com/openJiuwen/jiuwenswarm/issues/8230) 中，用户搜索关键词后仍看到无关的已安装专家。用已安装的“财务专家”和带“旅行”标签的“行程助手”验证，在搜索框输入“旅行”，广场接口返回一项，修复前页面却显示两张卡片。

面板同时拉取广场和个人目录。只有广场请求带关键词。原实现将两个响应按 ID 合并后直接交给广场，个人目录中来源为 Hub 或内置的专家绕过了搜索。安装完成后的刷新也会丢失关键词。

## 修复决策

有关键词时，广场只展示服务端命中项，保留标签命中，不在浏览器二次匹配名称。合并目录继续供详情、安装反馈和成员选择使用。个人目录仍独立加载。无关键词时沿用合并去重逻辑，只有完整目录能回填聊天区共享缓存。

安装完成和重试时读取当前广场关键词。若成功返回的目录已不包含选中分类，清除失效分类。专家团成员选择仍可单独请求完整兼容性目录。

## 回归证据

Windows、Node 22.23.2，基线 `6685c63db7`。在前端目录运行以下测试。

- `npm run test:agent-file-preview-retry` 使用 React、JSDOM 和模拟 RPC。修复前新用例期望 1 张卡片，实际 2 张。修复后 5/5 通过，覆盖标签命中、安装后保留查询、空结果、清空搜索、失效分类和个人目录，以及原有预览重试。
- `npm run test:i18n-locales` 通过 8/8，未新增界面文案。
- `npm run test:agent-management` 通过 116/117，`npm run test:agent-group-management` 通过 13/14。未改动的基线也在相同两项失败，分别为聊天选择器的模式锁源码断言和面板全文件禁止 window.confirm 的断言。

本次没有变更服务端接口。真实浏览器连接 Hub 的端到端验收尚未执行。
