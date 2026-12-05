---
id: B_20261202_1755_canvas-runtime-push
title: 建图成功后画布没有收到图和执行进度
type: B
author: "Huang, Zeyu"
author_email: fhfuih@outlook.com
modules:
  - jiuwenswarm/server/runtime/design
files:
  - jiuwenswarm/server/runtime/design/team_bridge.py
  - tests/unit_tests/design/test_event_bridge.py
designs: []
design_note: 沿用 Worker 已安装的运行时推送接口和既有画布事件协议。
---

# 建图成功后画布没有收到图和执行进度

建图工具已保存执行图并启动工作流，前端仍显示空图。提交 8ee15e7e4 拆分 Worker 执行宿主后，画布事件仍通过旧 WebSocket 单例发送，日志报告没有活跃的 Gateway 连接。

画布事件桥现在通过 send_runtime_push 交给当前运行时宿主。保留原会话、请求标识以及语音画布事件映射到 Web 通道的行为。

现有事件桥用例通过安装运行时推送处理器，覆盖 Web 和语音两个入口的图、运行、节点与 leader 活动事件。事件桥、运行时宿主服务及 Gateway 传输的定向测试共 24 项通过。
