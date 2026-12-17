---
id: B_20261215_2007_remote-image-reference
title: 保留用户消息中的远程图片引用
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules:
  - jiuwenswarm/agents/harness/common/prompt
files:
  - jiuwenswarm/agents/harness/common/prompt/user_prompt_builder.py
  - tests/unit_tests/agents/harness/test_native_image_run_context.py
designs: []
design_note: 恢复既有图片引用的可见性，沿用 Work 和 Code 的消息投影契约。
---

# 保留用户消息中的远程图片引用

## 现象与根因

GitCode #8436 的成功记录中，Agent 自行下载并调用视觉工具。失败记录中，同样的 URL 附件没有触发工具调用。服务日志截断了发给 Runner 的附件字段。用原始参数重放发现，用户消息投影只从本地路径生成图片列表，随后又省略了原始文件字段，导致模型看不到 URL。

## 提交边界

固定 12 月 14 日请求和本机 Core，用各提交的 `user_prompt_builder.py` 重放普通用户消息。父提交 `968445802` 保留 JSON 中的 URL。合入 !11817 的 `32bb93722` 启用了 Work 和 Code 最终窗口的 XML 投影，路径过滤后只剩 `<content>` 和用户属性。`666bb0b65` 改用 `<request_context>`，此时 URL 已缺失。日志未提供成功构建的提交号，无法据此确定当次部署启用的渲染路径。

## 修复与验证

在请求上下文中单独列出 HTTP(S) 图片引用，沿用 XML 转义，不将地址交给本地文件读取器。Windows 上从 e69e65426 验证，纯远程和混合附件测试修复前均失败，修复后均通过。将两份请求送入 Work 模型窗口，均保留了原始地址及文件名。未调用在线模型。回归检查应核对最终用户消息，工具调用数量和附件变化标记均不足以证明图片可见。
