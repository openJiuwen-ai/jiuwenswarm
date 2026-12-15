# 定时调度与 Gateway 接通

本次接通独立于 [Swarm !12509](https://gitcode.com/openJiuwen/jiuwenswarm/merge_requests/12509) 的其余修复。先合入该修复 PR，再整合本依赖升级；同时需要 [Gateway !908](https://gitcode.com/openJiuwen/agent-gateway/merge_requests/908) 的生产方修复。它闭环 #8454 中 !12161 第 2 项及“正式调度未传任务超时和可信身份”的补充反馈。

正式 Git 依赖使用已推送的 `alan_cheng/agent-gateway` 提交 `d75cbc8900791d4330f2f9677e2a20e5afb68118`。Gateway 合入后应改为官方远端中包含该修复的版本。普通部署在合入本升级之前仍使用原 Gateway 依赖，其他修复可先独立发布。

Gateway 在分配本次执行会话后，把有效任务 `timeout_seconds` 与任务、运行身份同时放入两份 cron 上下文。两端一致配置 `JIUWENSWARM_CRON_RUN_SECRET` 后，既有 v1 HMAC 绑定 run/job/session；没有有效签名时只能收紧预算，不能修改检查点。该签名不认证任意附加元数据，预算始终受服务端上限约束。

`tests/integration/agentserver/test_cron_gateway_transport.py` 依赖 !12509 的流式护栏与测试夹具，不能先于该 PR 单独合入。实际调度器通过本机 WS、企业 REST/SSE 发包，由实际 Swarm 解码与 facade 验证可信身份、服务端收紧限时、唯一错误终态、tripped 台账，以及 SQLite 检查点隔离并保留原内容。任务预算为 60 秒，测试服务端策略为 0.2 秒。辅助会话分配和模型使用隔离替身；不宣称生产模型、远程数据库或 mTLS 部署验收。
