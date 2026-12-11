---
id: F_20261210_2259_post_model_lock_wakeup
title: 会话文件锁唤醒与 token 记账配置读取
type: F
author: huanghongyun
author_email: huanghongyun1@huawei.com
modules:
  - jiuwenswarm/common
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/common/config.py
  - jiuwenswarm/server/runtime/session/project_store.py
  - jiuwenswarm/server/runtime/session/session_token_usage.py
  - tests/unit_tests/test_project_store.py
  - tests/unit_tests/agentserver/test_session_token_usage.py
designs: []
design_note: 依据模型请求后阶段的分段实测及原型对照，保留可独立验证的两处局部优化。
---

# 会话文件锁唤醒与 token 记账配置读取

POSIX 同进程线程竞争伴生文件锁时，释放者通知等待者重试 flock。按 inode 分配有限数量的条件变量，碰撞只会提前触发一次重试。跨进程仍按最多 2 ms 轮询，fork 后重建条件变量，Windows 保留原锁实现。token 账本读取和写入共用 journal mode 解析。当前 YAML 缓存命中且无 workspace_sqlite 节时直接使用 WAL；其他情况走完整加载流程，显式模式、环境变量与错误处理保持原语义。两项改动均适用于普通和评测请求。

## 实测与取舍

macOS，release 基线 28a7be9f1，评测模式，每题新会话，单并发。原版与候选按 A/B/B/A 四批执行，各模式每批剔除一题预热。以下是模型请求后至客户端收到最终答案的时延，单位 ms。固定流起点取代理结束，DeepSeek 官方 API 起点取最终模型请求的 finish_reason。

| 模式 | 固定流均值，原版 → 候选（各 50 题） | 真实 API 均值，原版 → 候选（各 30 题） | 真实 API P50，原版 → 候选 |
|---|---:|---:|---:|
| Work | 22.26 → 18.81 | 32.03 → 26.71 | 25.70 → 18.91 |
| Code | 20.64 → 19.82 | 22.88 → 21.87 | 21.48 → 22.47 |
| Normal（Minimal 别名） | 29.27 → 25.84 | 38.81 → 27.43 | 34.37 → 25.95 |

保留全部样本。Work 真实模型两组最大值分别为 149 和 222 ms，Code 中位数略升。不能将均值变化外推为高并发吞吐收益。账本、最终历史、完成记录均通过数量核验。固定流试验核对每次调用 token 数；候选版服务重启后 12 个会话全部取回上一轮随机标记。

在候选版额外记录 Work 的同步历史队列等待。单并发 50 题，模型请求后每题累计 join 平均约 0.001 ms。五并发 50 题，200 次同步提交 join 的 P90 约 0.002 ms、最大 13.96 ms。本轮没有引入按会话重构队列、缩短轮询间隔、合并 SQLite 事务或修改 checkpoint 的方案。

402 项定向测试通过。额外验证同进程及跨进程超时、非阻塞拒绝、进程退出后重获，以及 spawn 和 fork 分别 4 进程 × 4 线程竞争下 480 次写入无丢失。未在 Windows 实机、多实例网络盘或断电环境验证。

关闭评测模式后重复服务重启实验，12/12 个会话取回标记，24 次调用均可查到模型结束事件、完成记录与 token 账本记录。
