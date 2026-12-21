---
id: B_20261217_2030_stream-completion
title: 集群流式任务异常后挂起（#8544）
type: B
author: wangxiaolong100
author_email: wangxiaolong100@huawei.com
modules:
  - jiuwenswarm/runtime/session
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/runtime/session/coordinator.py
  - jiuwenswarm/server/runtime/session/lifecycle.py
  - tests/unit_tests/agentserver/test_execution_state_store.py
  - tests/unit_tests/runtime/test_session_stream_completion.py
  - tests/unit_tests/server/test_lifecycle_write_retry.py
designs:
  - D-20261207-1057-session-execution-state-boundaries
---

# 集群首轮无响应（#8544）

## 现象与影响

Windows 回滚再升级后，一次集群请求排队 533 秒后取消。其他请求在替换生命周期 JSON 时出现 WinError 5。挂起请求本身缺少异常栈，不能认定唯一原因或断言升级迁移出错。

## 根因与修复决策

基线 a625f02aa 的流消费者先等队列结束标记，后等调度任务。启动、状态提交或清理抛错可能让任务已退出而队列永远没有结束标记。改以任务完成为准，唤醒空队列，先交付缓冲项再传播结果。二次清理的普通异常记录日志。清理抛取消、失败与取消竞态和连续写失败遗留活跃记录仍待处理。终态写入失败不能假报成功。

发布基线 1ec04abdd 已对 Windows 5/32/33 重试原子替换，沿用该实现并适配测试。

## 回归证据与适用范围

macOS，临时 HOME 和独立数据目录。真实 Team 调度与状态存储在提交 running 时模拟替换失败：基线 1 秒后仍 busy；候选一次冲突恢复，持续阻断 running 时返回 PermissionError，允许写 failed 后不再 busy。若所有写入都失败，不能保证磁盘投影更新。

`.venv/bin/python -m pytest --no-cov` 定向运行 test_execution_state_store、test_runtime_session_coordinator、test_session_stream_completion 及 test_lifecycle_read_retry、test_lifecycle_write_retry：发布基线恢复修改后 96 通过。旧基线扩大后端回归时遇到 openjiuwen 导入缺失和测试替身缺 team，Team 控制组合测试超时中断。未做 Windows 安装包、真实模型或浏览器验收。

## 防错模式与后续

遵循[执行状态契约](../../../../specs/jiuwenswarm/server/runtime/session/S_01_session-execution-state-contract.md)，持续覆盖调度失败、满缓冲取消和清理失败。Windows 验收需在保留数据的回滚再升级路径分别验证正常首轮请求、短暂文件占用和持续写失败。
