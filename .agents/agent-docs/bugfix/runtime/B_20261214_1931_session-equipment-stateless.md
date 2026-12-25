---
id: B_20261214_1931_session-equipment-stateless
title: 默认 MCP 配置查询产生未命名会话
type: B
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/runtime
files:
  - jiuwenswarm/runtime/service.py
  - tests/unit_tests/server/extensions/test_chat_send_extension_mount.py
designs: []
design_note: 恢复默认配置接口已有的无状态语义。
---

# 默认 MCP 配置查询产生未命名会话

#8318 和 #8101 的 Web 日志中，6 次 session_equipment.defaults.get 请求均在随后数百毫秒内对应一条空标题、零消息的新会话。网关为请求分配临时 ID 后，Runtime 未将该方法识别为无状态请求，准备聊天轮次时为临时 ID 创建了会话元数据。

将默认配置的 get 和 set 一并注册为无状态方法。两者只访问用户配置，无需初始化会话。保留网关 ID 分配和聊天隐式建会话行为，不删除历史记录。

定向验证覆盖 WebSocket Server 和 Runtime 对两种默认配置方法及普通聊天的分类，3 个用例通过。未执行桌面端端到端验证。
