---
id: B_20261203_1645_queue-turn-ownership
title: 旧请求结束事件导致等待队列连续出队并取消首条消息
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/hooks/useWebSocket.ts
  - jiuwenswarm/channels/web/frontend/tests/webSocketStreamBoundary.test.mjs
designs: []
design_note: 修复既有等待队列按序执行契约，无独立设计；复用普通聊天请求身份，不改变 Goal 或 Gateway 协议。
---

# 旧请求结束事件导致等待队列连续出队并取消首条消息

## 现象与影响

Issue #7660 的 Code 单 Agent 用例先执行旅游攻略，再将 hello 和天气查询入队。
2026-12-03 测试报告中，两条消息到达 AgentServer 的间隔仅 468ms；hello 被 Gateway
取消，total_chunks=0，且没有进入 runner 的记录。队列计数从 2 很快降到 0，首条消息未执行。

## 当前契约与修复决策

普通等待队列一次只启动一条消息，下一条须等待当前消息结束。已有发送路径会同步置 busy，
但首轮迟到的空 final 又把会话置为 idle，触发下一次 drain；Gateway 的新普通消息会取消
旧请求，因此提前出队最终造成消息丢失。

- 普通发送取得 request_id 时记录当前 owner，并记住被该发送实际替代的旧请求，登记发生在
  processing_status(true) 之前；保留至多 256 个旧身份，避免长期运行时无界增长。
- 旧身份的普通 final 和 processing_status(false) 不得关闭新轮或继续出队；附件尚在上传、
  新发送尚未分配 request_id 时同样不接受上一轮的结束事件。
- 只拒绝实际被本地新普通发送替代的请求，不把任何不同 request_id 一概判旧。历史恢复、
  后端将补充输入准入为普通消息等路径允许独立 request_id，保持已有行为。
- Goal steer 不替换物理 owner；Goal 的专用终态、后台消息与成员输出继续按既有分支处理。

未采用固定延时或单纯增加 busy 标记：迟到事件仍可能越过它们。未去掉 Gateway 的自动取消：
该语义负责普通新消息替换旧任务，问题发生在前端错误地发出了下一条消息。未扩大到跨仓依赖
修改；前端应独立防止已替代请求的结束事件改变当前轮状态。

相关历史记录 B_20261130_2154_goal-stream-terminal-busy 处理 Goal 终态，本记录修复普通聊天
队列，保留其物理流与逻辑 Goal 分离的约束。

## 回归证据与适用范围

2026-12-03，Windows / Node 24，使用分支锁定的前端依赖，在真实 React hook、store、
WebClient 上替换原生 WebSocket 传输，重放协议事件：

- 新增 8 项：Work/Code × 旧空 final/旧 idle × 新消息待启动/已运行。两个目标分支的修复前
  版本均 8 项失败；修复后全部通过。验证 hello 完成前天气查询不会发送、三个回复均保留、
  队列最终清空，且没有前端 interrupt 请求。
- webSocketStreamBoundary 整文件：develop 64/64；releases/0.2.10 61/61。
- interrupt-settle：develop 7/7；releases/0.2.10 8/8。
- session-input：develop 124/129；releases/0.2.10 129/134。对应原始分支的同环境对照
  各有完全相同的 5 项失败：两项 forwarding error、一项 MoA disconnect、两项历史
  reconciliation guidance；本修复没有新增失败。Goal、历史恢复和补充输入的兼容场景通过。
- 两分支的 Vite 生产构建通过；未运行本仓禁止的本地类型检查或格式化。
- 额外执行 runtime-ack 套件，develop 29/30、release 10/28，未通过。develop 的失败为
  测试提取 App 回调时缺少 isAuthRequiredError 绑定；release 有请求夹具未发送及超时等
  失败。该入口不加载本次修改的 hook，其 WebClient、App、store、测试和依赖文件与
  各自基线源码一致；这些结果不计入通过项，也不扩展本次队列修复范围。

测试命令：node --test tests/webSocketStreamBoundary.test.mjs、npm run test:session-input、
npm run test:interrupt-settle。修复前对照使用目标分支原始 hook，其他源码及依赖保持一致。
诊断日志与精确基线保存在本地 artifacts/issue7660-fix-20261203，不提交运行产物。

## 遗留与重验条件

未重跑事故 WHL 的真实模型及浏览器全量用例；本证据证明实际前端组装链的队列时序。
原分支的 5 项会话测试失败保留，远端 CI 状态另行核对。跨仓空事件默认映射 final 的兼容
路径未修改。请求身份、恢复协议或队列发送路径变化时，需重验上述竞态与恢复兼容场景。
