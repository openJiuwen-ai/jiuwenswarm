---
id: S_02_jiuwendive
title: jiuwendive 桌面语音控制规约
type: S
author: chuangw494-boop
author_email: 363908361+chuangw494-boop@users.noreply.github.com
updated: 2026-12-29
modules: [desktop, web-ui]
files:
  - jiuwenswarm/channels/desktop/electron/main.cjs
  - jiuwenswarm/channels/desktop/electron/preload.cjs
  - jiuwenswarm/channels/desktop/electron/jiuwendive.cjs
  - jiuwenswarm/channels/desktop/electron/jiuwendive_hud_preload.cjs
  - jiuwenswarm/channels/desktop/electron/jiuwendive_worker.py
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/features/jiuwendive/JiuwenDiveButton.tsx
  - jiuwenswarm/channels/web/frontend/src/features/jiuwendive/session.ts
  - jiuwenswarm/channels/web/frontend/src/features/taskAsr/useTaskAsr.ts
  - jiuwenswarm/channels/web/frontend/src/services/webClient.ts
---

# jiuwendive 桌面语音控制规约

[设计](../../../../designs/proposals/D-20261229-0812-jiuwendive/design.md) · [实施记录](../../../../feature-impl/F_20261229_1023_jiuwendive.md)

## 适用条件

完整桌面端的本机聊天主框架提供 `jiuwenDesktop.jiuwendive`。仅前端、浏览器或不受支持的平台没有该能力。授权以本次文档为单位，首次使用由主进程询问，取消为默认选项。每次开启都需要用户明确点击。子框架、其他端口、非工作区页面和后台窗口不能发起控制。

## 会话和数据

| 参与方 | 职责与限制 |
| --- | --- |
| 输入框 | 独占当前语音入口。生成会话 ID，在控件卸载、切换会话或收到中断时停止采集。 |
| 预加载和主进程 | 只允许一次有效的启动手势，同一时间只维护一个工作进程。检查发送框架、来源、会话 ID 和参数。浮条仅显示文本和发送停止信号。 |
| 语音处理 | 16 kHz 单声道 PCM。流式模式向工作进程发送每批不超过 16,384 个样本。其他情况下通过 `task.asr.transcribe` 发送断句后的 WAV。识别中间结果不执行，短话语只可触发停止。 |
| 工作进程 | 固定 Python 入口，用标准输入输出按行交换请求与结果，不提供可供网页调用的桌面工具或网络端口。每次任务使用新的屏幕观测和动作上下文，最多保留 5 分钟内 6 条历史供后续语句引用。 |
| 风险与反馈 | 变更桌面后在新的观察结果上继续规划。确认或拒绝均停止执行，只有允许才可注入。需要补充信息时返回一个问题，下一句按当前目标继续。 |

## 不变量和故障边界

1. 启动成功才打开麦克风。本机流式模式加载失败不回退到在线转写。开发态 WebSocket 日志仅保留转写请求和响应的元数据。
2. `start` 有 30 秒启动预算，`audio` 每批最多等 5 秒，`run` 最多等 5 分钟。网关最多积压 3 段，本机最多积压 12 批。语音队列积压、识别失败或音频丢帧时停止，迟到响应不能重新开启或发起动作。
3. 说话时先发送 `pause` 暂停旧动作，再处理最新语音。停止口令在规划前判断。模型在同一输入框连续请求写入相同文本时，丢弃重复动作及其余计划。每轮语音只允许一次重新观察，确认焦点未变后再规划，不自动推断回车。回车提交后检查新画面，连续重复回车不再注入，允许一次只读复核。证据不足返回 `uncertain`，不重试。
4. `stop` 可重复调用。当前会话失效后，渲染端取消待处理请求并关闭采集。主进程销毁浮条、关闭工作进程输入管道，等待释放按键和鼠标，超时后终止子进程。关闭、隐藏、锁屏、休眠和用户接管也会中断，不自动重启。
5. macOS 配置排除项时强制使用 ScreenCaptureKit。不能过滤、捕获失败或前台应用被排除时拒绝继续。操作受系统权限和可访问性信息限制，无法保证屏幕其他位置不会出现敏感信息。停止无法撤回已经到达外部服务的数据。

6. 麦克风就绪后，物理按键、点击、拖拽或滚动会中止等待转写中的会话。切换页面路径会立即停止，原主框架携带当前会话 ID 在卸载时仍可撤销。控制进程不能利用这条撤销路径开始新任务。
7. Windows 通过 UI Automation 核验窗口、控件和密码状态，依赖 `comtypes` 和 `pywin32`。应用查找和启动分离，慢查询结束后复核停止状态及窗口。配置 macOS 专用应用排除项时拒绝截屏。两端输入时均逐事件核对目标，始终允许松键。多屏下键盘输入目标须完整位于本轮观测的显示器内。
