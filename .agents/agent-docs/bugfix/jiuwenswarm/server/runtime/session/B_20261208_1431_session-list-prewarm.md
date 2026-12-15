---
id: B_20261208_1431_session-list-prewarm
title: 预热标记目录进入会话列表
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/server/runtime/session/session_metadata.py
  - tests/unit_tests/server/test_session_metadata.py
designs: []
design_note: 恢复现有会话 ID 契约的小范围修复。
---

# 预热标记目录进入会话列表

个人版默认 Web Work 预热会在会话根目录创建 .prewarm。会话扫描会为缺少元数据的旧会话合成记录，因此也会把该内部目录返回为会话，并计入分页总数。Gateway 会话 ID 契约禁止以点号开头。关闭预热后，已存在的标记目录仍会触发问题。

普通列表、聚合列表及置顶顺序扫描沿用同一前缀过滤，在读取生命周期状态和元数据前跳过点号开头的内部目录及探测会话。旧会话的缺失元数据兼容逻辑仍适用于名称中间含点的会话，预热标记继续由预热池管理。

Windows 项目 .venv 定向验证覆盖分页列表、聚合列表、探测会话与持久化临时会话。回归用例在修复前得到两条会话，修复后只列出旧会话且总数为一。两条分支各通过三项，CI WebSocket 分片未重跑。
