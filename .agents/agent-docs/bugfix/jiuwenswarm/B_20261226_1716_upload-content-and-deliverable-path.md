---
id: B_20261226_1716_upload-content-and-deliverable-path
title: 伪装成文档的压缩包可借软链接下载服务器文件
type: B
author: yuzengjie01
author_email: yuzengjie@huawei.com
modules:
  - agent-server
  - agent-harness
files:
  - jiuwenswarm/server/runtime/attachments/document_attachments.py
  - jiuwenswarm/agents/harness/common/tools/web_file_download.py
  - jiuwenswarm/agents/harness/common/tools/send_file_to_user.py
  - jiuwenswarm/channels/web/app_web.py
  - tests/unit_tests/gateway/test_document_attachments.py
  - tests/unit_tests/channels/web/test_web_file_download.py
designs: []
design_note: 修复既有上传校验与文件交付缺少路径校验的缺陷，不引入新方案。
---

# 伪装成文档的压缩包可借软链接下载服务器文件

关联 issue：#8973。

## 现象与影响

上传只按扩展名黑名单判断。把含软链接的 tar.gz 改名为 `ln_test.pdf` 可以通过上传；
Agent 用 shell 解压后，会话目录里出现指向服务器文件的软链接；
再通过 `send_file_to_user` 发送该软链接，下载接口会读出链接指向的文件。
issue 中链接指向 `/etc/passwd`，进程权限更高时可读范围更大。

## 根因与修复决策

- 上传入口只看扩展名，不看内容。
- `send_file_to_user` 对路径只判断文件是否存在；下载接口校验令牌后直接 `open()`，不区分软链接，也不看路径位置。
- 修复分两处：
  1. `document.persist` 的三个入口（base64、本地路径、大文件已落盘）读取文件头，内容是压缩包或可执行文件、而文件名不是压缩包类型时拒绝。
  2. 新增 `rejection_reason_for_deliverable`。最后一级是软链接、位于用户目录内但解析后落到用户目录外、
     解析后位于系统目录或凭据文件的路径不予交付。
     `send_file_to_user` 接受路径之前和下载接口本机读取之前都调用它。
- 没有采用“只允许用户目录”的做法：临时目录等位置的普通文件是合法交付物，存量测试也依赖这一点。macOS 的 `/tmp`、`/var` 本身经过软链接，所以只拒绝最后一级的软链接，以及“用户目录内的路径解析后逃逸”这一种情况。

## 回归证据与适用范围

- 候选版本：develop `046aa78579` 之上的修复分支。环境：Windows、Python 3.11。
- `tests/unit_tests/gateway/test_document_attachments.py` 和
  `tests/unit_tests/channels/web/test_web_file_download.py` 共 59 个用例通过。新增 2 个：
  伪装成 `.pdf` 的 gzip 内容被拒绝、按 `.tar.gz` 命名时被接受；交付路径判断拒绝软链接和凭据文件，放行普通文件。
- 文件发送与下载相关的 13 个既有测试文件中 228 个用例通过。
  `test_gateway_adapter.py::test_upload_chunk_concurrent_same_name_does_not_clobber` 在本机时序偶发失败，
  未改动的基线同样偶发。
- 未覆盖：Agent 先把文件复制进工作区再发送，或直接在回复里输出文件内容；AgentOS 多用户模式下由容器一侧读取文件的路径。

## 遗留与后续

AgentOS 模式下文件由容器侧接口读取，网关只能按路径字符串拒绝，需要在容器侧实现同样的校验。
