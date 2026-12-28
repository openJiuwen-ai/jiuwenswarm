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
  1. `document.persist` 的三个入口（base64、本地路径、大文件已落盘）读取文件头，内容是压缩包或可执行文件、
     而文件名不是压缩包类型时拒绝。按压缩包类型命名的文件，以及 zip 容器格式的办公文档（docx、pptx、odt 等）照常接受。
  2. 新增 `rejection_reason_for_deliverable`，以下路径不予交付：
     - 最后一级是软链接；
     - 位于用户目录内，但解析后落到用户目录之外；
     - 解析后位于系统目录（`/etc`、`/proc`、`/sys`、`/dev`、`/boot`、`/run`），用户目录内的路径除外；
     - 属于凭据文件：`.ssh`、`.aws`、`.gnupg` 目录下的文件，`.kube/config`、`.docker/config.json`、
       `.git-credentials`、`.netrc`、`.npmrc`、`.pypirc`、`.env`、私钥文件。

     `send_file_to_user` 在普通模式和智能审批模式下都调用它，下载接口在本机读取之前也调用它。
- `/root` 不列入系统目录：进程以 root 运行时用户目录就在 `/root` 下，Agent 的产出文件也可能在这里。
  系统目录规则对用户目录内的路径不生效。
- 没有采用“只允许用户目录”的做法：临时目录等位置的普通文件是合法交付物，存量测试也依赖这一点。
  macOS 的 `/tmp`、`/var` 本身经过软链接，所以只拒绝最后一级的软链接，以及“用户目录内的路径解析后逃逸”这一种情况。

## 回归证据与适用范围

- 候选版本：develop `046aa78579` 之上的修复分支。环境：Windows、Python 3.11。
- `tests/unit_tests/gateway/test_document_attachments.py` 和
  `tests/unit_tests/channels/web/test_web_file_download.py` 共 59 个用例通过。新增 2 个：
  - 伪装成 `.pdf` 的 gzip 内容被拒绝，按 `.tar.gz` 命名时和 `.odt` 文档被接受；
  - 交付路径判断拒绝软链接、`.ssh/config`、`.aws/credentials`、`.git-credentials` 和 `/etc/passwd`，
    放行普通文件和用户目录内的文件。
- 智能审批模式下，已授权发送的 `.ssh/config` 同样被拒绝，没有产生推送（临时脚本验证，未入库）。
- 文件发送与下载相关的 13 个既有测试文件、消息文案测试和上述两个文件共 263 个用例通过。
  `test_gateway_adapter.py::test_upload_chunk_concurrent_same_name_does_not_clobber` 在本机时序偶发失败，
  未改动的基线同样偶发。
- 未覆盖：Agent 先把文件复制进工作区再发送，或直接在回复里输出文件内容；AgentOS 多用户模式下由容器一侧读取文件的路径。
- 检视后的修正：凭据规则原先把 `.ssh/`、`.aws/` 两个目录分支和文件分支写在同一个行尾锚定的分组里，
  目录分支永不命中；现已拆开。系统目录规则原先包含 `/root`，以 root 运行时会拒绝全部交付物；现已去掉。

## 遗留与后续

AgentOS 模式下文件由容器侧接口读取，网关只能按路径字符串拒绝，需要在容器侧实现同样的校验。
