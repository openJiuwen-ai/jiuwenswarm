# Windows 上已存在但无写权限的运行时工作目录炸掉 sidecar（OA.05000050）

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-14 |
| 严重程度 | 高：DEPLOY_DIR/DIST_DIR 指向受限目录时 sidecar 启动即退，前端误报「模型服务繁忙」（OA.05000050） |
| 范围 | jiuwenswarm/runtime_work_dirs.py（含 jiuwenswarm/__init__.py、dotenv_early.py 两处调用点） |
| 测试基线 | tests/unit_tests/test_runtime_work_dirs.py（Windows/Linux 双平台） |
| 关联 bug | BUG20261212437992 |

## 现象与根因

用户机器上 `D:\tmp` 已存在但当前登录用户无写权限（ACL deny 写）。openjiwen_runtime
`Settings()` 在 import 期对 `DEPLOY_DIR=D:\tmp\deploys` 裸 `mkdir(parents=True,
exist_ok=True)`：Windows 上「已存在」目录的 CreateDirectory 返回
ERROR_ACCESS_DENIED（`PermissionError [WinError 5]`），`exist_ok` 只吞
FileExistsError，对此无效——sidecar 进程启动即退出，relay-claw 重试 5 次后把
启动失败映射为 OA.05000050「服务不可用」，误导用户重试。

关键机制：Windows ACL 场景下 `mkdir(exist_ok=True)` 对「可建目录但拒写文件」
的目录可能静默通过（CreateDirectory 不报错），**纯 mkdir 校验判断不了可写性**，
必须实际写入一个探测文件才能暴露拒绝访问。

## 决策

`ensure_runtime_work_dirs` 在侧车进程最早期（import openjiwen_runtime 之前）运行：

1. 新增 `_is_writable_dir`：mkdir 通过后再写带 pid 后缀的探测文件并清理，
   「mkdir 通过 ≠ 可写」；探测文件名固定会截断/删除目录内恰巧同名文件，故带 pid。
2. 显式设置的 `DEPLOY_DIR`/`DIST_DIR` 若为 Windows 语义绝对路径且探测不可写，
   与「未设置/盘根绑定值」一并纳入候选根回退（`%TEMP%\openjiuwen-runtime` →
   `~\.jiuwenswarm\.runtime-tmp`），并以 WARNING 带原值告警，区分「无写权限」与
   「非绝对路径」两种成因。
3. 候选根判定复用同一探测契约（`_try_create` 内逐目录探测），回退终点不会再
   落到另一个不可写目录。
4. 普通相对路径不探测：由 openjiwen_runtime 按其项目根解析创建，进程 cwd 试建
   目录既测不准又有副作用。

## 拒绝的方案

不在 relay-claw 侧做 spawn 前预检（前端仓改动重、发布链路长，Python 侧先行
拦截可独立发版）；不静默吞掉 PermissionError 继续跑（下游写盘仍会炸）；
不固定探测文件名（会破坏目录内同名文件）。

## 验证与已知遗留

单测覆盖：显式值保留（探测桩）、探测失败回退链路（告警含原值）、探测本体
（mkdir 成功 + 写拒绝 ⇒ False 且无残留）、盘根绑定替换、候选根不可写时跳到
下一候选根、全部失败时 ERROR 指引并保持 env 不变；Windows/Linux 双平台跑绿
（显式值用例以 Windows 语义伪盘符路径 + 探测桩规避 POSIX 路径语义差异）。
遗留：relay-claw 侧的 spawn 前预检与错误分流（把启动失败从「服务繁忙」分流为
「目录无写权限」提示）另行排期；仓 1（agent-runtime config.py）的同源修复见
其 PR 的 `_mkdir_with_fallback`。
