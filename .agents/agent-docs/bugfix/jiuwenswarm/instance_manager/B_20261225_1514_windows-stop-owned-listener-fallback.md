---
id: B_20261225_1514_windows-stop-owned-listener-fallback
title: Windows 下 launcher 已死而子服务存活时 stop 永远失败且不清理孤儿
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules: [jiuwenswarm/instance_manager]
files:
  - jiuwenswarm/instance_manager/status.py
  - tests/unit_tests/test_instance_manager.py
designs: []
design_note: 局部缺陷修复，无独立设计；修复将 Windows 停止分支对齐到 POSIX 已有的 owned-listener 兜底语义，复用既有归属校验机制。
---

# Windows 下 launcher 已死而子服务存活时 stop 永远失败且不清理孤儿

## 现象与影响

基线为 upstream/develop 的 2fa2861f1b（2026-12-25）。Windows 上实例的 launcher
进程自行退出（崩溃、OOM、任务管理器结束）而其直接子服务（gateway/web 等，
Windows 子进程不随父死亡）存活并占用实例端口时：

1. `stop_instance_process` 对死 PID 调 `terminate_service_tree`——psutil 对
   死 PID 枚举不到进程树，返回空目标完全空操作；
2. `stopped = not is_process_alive(pid)` 对死 PID 恒为 True，但端口仍被孤儿
   占用，`_ports_are_clear` 恒 False → 返回 False，仅告警
   "could not be confirmed stopped"；
3. 重试 stop 永远得到同样结果（PID 文件在、PID 死、端口被占），孤儿服务永不
   被停止，只能用户手动 taskkill；
4. PID 文件残留，实例状态面与真实状态脱节。

无提示、无归因、无自愈，属崩溃恢复路径的永久性死角。

## 根因

`stop_instance_process`（status.py）的平台分支不对称：

- POSIX 分支对「PID 文件在 + PID 已死」场景有两条兜底：
  `_has_live_group_witness`（记录在册的见证者证明私有组仍活着 → 组停）与
  else 的 `_stop_owned_listeners`（按 bootstrap env 路径 + jiuwenswarm 标记
  逐个外科式停止归属监听者，陌生人绝不动）；
- `pid_data is None` 分支在两个平台都调 `_stop_owned_listeners`；
- **唯独 Windows 分支没有死 PID 兜底**——Windows 子进程不随父退出，恰好是
  最需要这条兜底的平台。

关联面说明：`_find_owned_listener_pids` 的归属校验（cmdline 同时含
"jiuwenswarm" 与本实例 bootstrap env 路径，检视失败即拒绝击杀）是既有机制，
本修复只复用，不改变击杀授权语义。

## 修复决策

最小 diff，仅动 Windows 分支：在 `terminate_service_tree` 之后、确认
launcher 已死（`stopped=True`）且端口未清时，回扫
`_stop_owned_listeners(config, timeout, extra_ports=extra_ports)`。

- 门控为 `stopped and not _ports_are_clear(...)`：launcher 仍活时不扫（避免
  在活实例下越权清理）；正常停止端口已清时也不扫（零额外开销、零行为变化）；
- 兜底同时覆盖「launcher 先于 stop 自行死亡」与「terminate 后 launcher 死但
  子树残留」两种形态，均由归属校验兜住陌生人；
- POSIX 分支与成功判定尾部一字未动。

## 测试与验证

新增 3 用例（`TestWindowsDeadLauncherOwnedListeners`，红绿双向）：

1. `test_windows_dead_launcher_sweeps_owned_listeners`：基线红（stop 返回
   False、不回扫、PID 文件残留）→ 修复后绿（回扫执行、stop True、PID 文件
   随停清理）；
2. `test_windows_orphan_sweep_leaves_strangers_alive`：基线红（回扫不发生）
   → 修复后绿（回扫发生但陌生人零击杀，stop 仍 False 不虚报成功）；
3. `test_windows_live_launcher_stop_does_not_sweep`：守卫，基线即绿（活
   launcher 正常树停，不触发回扫）。

全文件回归（Windows 真机，uv venv）：131 passed / 9 failed，9 条失败均为
POSIX-only 行为测试在 Windows 真机上的环境性既有红（pristine 2fa2861f1b
基线树同跑同样 9 failed，根因如 `os.getpgid` 在 Windows 缺失），与本次修复
无关；Linux CI 为准。新增 3 用例全绿。

真机复现证据（Windows 11，两树同脚本同 venv 同场景）：launcher 硬杀（无
/T）→ 子服务存活占口 → 调真实 `stop_instance_process`——基线返回 False、
端口持续被占、孤儿存活、PID 文件残留；修复后返回 True、端口释放、孤儿被
清扫、PID 文件随停清理。装置在
`output/缺陷检视/复现/jiuwenswarm-pr-win-stop-orphan/`（run_evidence.py +
gen_html.py + win-stop-orphan.png）。
