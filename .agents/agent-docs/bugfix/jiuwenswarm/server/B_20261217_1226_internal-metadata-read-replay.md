---
id: B_20261217_1226_internal-metadata-read-replay
title: 内部例行读取会话元数据时重复回放状态帧，追加型 IM 渠道出重复气泡
type: B
author: liangfuqi
author_email: liangfuqi1@h-partners.com
modules:
  - jiuwenswarm/server/front
files:
  - jiuwenswarm/server/front/router.py
  - tests/unit_tests/agentserver/test_front_state_replay.py
designs: []
design_note: 本修复收窄既有「恢复查询统一回放」契约的触发条件，不引入新协议；回放窗口与版本化状态帧语义见 S_01_session-execution-state-contract，无独立设计。
---

# 内部例行读取会话元数据时重复回放状态帧，追加型 IM 渠道出重复气泡

## 现象与影响

`MethodRouter._dispatch_control` 在 `session.get_metadata` 响应成功后，会回放该会话
Front 自产帧窗口内的全部 `chat.processing_status` 状态帧。该回放原本只服务于
「客户端重新回到会话」——用户在 Web 界面切换或刷新页面时发起的一次恢复查询。

但同一个方法也被非 UI 的内部调用方频繁使用，它们并不是恢复信号：

- Gateway 为每个非 Web 入站轮次读取会话模型（登录提示判定，
  `message_handler.py::_effective_session_model`），channel 为 `gateway`，
  且 `cache_bust=True`；
- 视频任务内部读取会话元数据做任务对账，channel 为 `video_tool`。

这些读取同样命中回放分支，把该会话窗口里已经结束的历史 request 状态帧重新
投递给发起查询的连接。Web 前端有 `runtime_state_revision` 单调门，重放幂等；
追加型 IM 渠道每个状态帧渲染成一条消息，于是表现为同一轮次反复出现状态气泡。

## 根因与修复决策

根因是回放触发条件只看「方法名 + 响应成功 + 会话已确定 + 快照未处于
recovery_pending」，没有区分查询来源。方法名本身不携带「恢复」语义，
`channel_id` 才是请求上现成的来源标识。

修复：新增模块级 `_REPLAY_CHANNEL_IDS = frozenset({"web"})`，回放条件追加
`request.channel_id in _REPLAY_CHANNEL_IDS`。窗口记录（`record`）与
`replay_committed_state` 实现均不改动，Web 恢复查询仍按原语义回放；
`recovery_pending` 期间跳过回放的既有约束保持不变。

未采用「按方法参数区分恢复查询」：恢复查询与例行读取的入参形态一致
（都只有 `session_id`，例行读取额外带 `enable_writeback`），以参数判定会把
Gateway 的带写回读取误分类，且新增参数需要跨仓协议变更。channel 判定是
零协议成本的收敛点。

## 回归证据

2026-12-17 在 Windows 目标工作区执行：

- `uv run pytest tests/unit_tests/agentserver/test_front_state_replay.py -q --no-cov`：
  7 passed。新增 `test_metadata_from_internal_channel_does_not_replay`，参数化覆盖
  `gateway` / `video_tool` / `tui` 三个通道只收到响应本身、不回放窗口帧，
  并断言窗口内容不受影响、Web 恢复查询仍能取回同一帧；原有 6 项窗口语义、
  投递失败补发、recovery_pending 跳过回放用例保持通过。

本次为代码路径分析与单测验证，未做真实 IM 渠道的端到端复现。

未执行格式化或静态检查工具，符合仓库本地协作约束。

## 遗留与后续

`tui` 当前一并排除在回放之外。TUI 是交互式渲染而非追加型渠道，其断线重连
是否依赖该回放未在本次验证；若后续确认需要，应显式加入 `_REPLAY_CHANNEL_IDS`，
而不是放宽为「非 gateway 即回放」。
