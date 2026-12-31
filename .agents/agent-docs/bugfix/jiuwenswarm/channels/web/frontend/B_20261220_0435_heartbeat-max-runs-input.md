---
id: B_20261220_0435_heartbeat-max-runs-input
title: 清空心跳任务的最大触发次数会意外开启不限次数
type: B
author: taozhenyu
author_email: taozhenyu4@huawei.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/components/HeartbeatPanel/HeartbeatTaskDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/types/heartbeat.ts
  - jiuwenswarm/channels/web/frontend/tests/heartbeatOnceUI.test.mjs
  - docs/zh/会话.md
  - docs/en/Session.md
designs: []
design_note: 沿用心跳任务的次数上限和不限次数开关契约，仅修正表单编辑行为，无独立设计。
---

# 清空心跳任务的最大触发次数会意外开启不限次数

## 现象与影响

新建按间隔触发的心跳任务，填好任务名称和续跑提示词，全选默认次数 12 并按退格键，准备改为 3。此时“不限次数”自动打开，输入框被禁用，仍能创建任务。编辑上限为 8 的任务也能复现，直接保存会移除原有次数上限。

## 关联设计与当前契约

心跳任务创建和更新接口用 `max_runs: null` 表示不限次数。单次任务隐藏次数控件。周期任务允许显式切换到不限次数，服务端的 `default_max_runs` 也可能为 `null`。

## 根因与修复决策

抽屉根据 `form.maxRuns === null` 推导开关状态，无法区分临时空值和用户主动选择不限。清空后立即回填默认值也会打断键盘替换。改为用初始值初始化开关，之后由开关独立控制。按间隔和 Cron 任务在有限模式下留空时复用缺项提示并禁止提交。关闭开关时沿用服务端默认值，默认不限时允许直接填写次数。

## 回归证据与适用范围

在 Windows 上用 Chrome 加载 WorkSwarm 0.2.10 安装包中的前端资源及 develop `683b7372c` 的本地构建，使用隔离会话和模拟 WebSocket 服务记录请求。两者清空后新建和编辑均可提交 `null`。同一基线应用本次修复后，清空会保留输入焦点并禁用提交，键入 3 后创建和更新请求均携带 3，手动打开开关后提交 `null`。未实际启动定时任务。

`heartbeatOnceUI.test.mjs` 新增的间隔任务改写次数、Cron 任务关闭默认不限两例在原实现上失败，修复后文件内 9 例全部通过。变更抽屉初始化、调度模式或请求映射时需重验上述路径。

## 防错模式与资料同步

表单提交前区分暂时清空和显式不限，测试同时检查开关、可编辑性、提交状态和提交值。已同步中英文会话文档。

## 遗留与后续

无。
