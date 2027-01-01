---
id: B_20261223_0939_memory-portal-endpoint-self-healing
title: 记忆 Portal 发现记录残留与 psutil 探测失效导致代理反复不可用
type: B
author: ZHANgPP_
author_email: zhangpu161@163.com

designs: []
design_note: 修复实现层缺陷，每请求身份校验契约不变，无独立设计文档。
modules: [jiuwenswarm/common, jiuwenswarm/channels/web]
files:
  - jiuwenswarm/common/memory_portal_endpoint.py
  - tests/unit_tests/channels/web/test_memory_portal_proxy.py
---

# 记忆 Portal 发现记录残留与 psutil 探测失效导致代理反复不可用

## 现象与根因

**现象**

个人版 Web 的记忆页面反复出现 `{"error": "portal_unavailable", "message": "Memory Portal is not running"}`（503），且同一台机器上以两种形态重复发生：

1. **残留记录形态**：`run/memory-portal.json` 中的 pid 已不存在、端口无人监听，代理按 stale 记录拒绝。常见于重启/崩溃（`kill`、异常退出）之后——优雅停止路径会调用 `PortalEndpoint.remove()` 清理，但进程非优雅退出时没有任何清理时机，残留记录一直挡住发现路径，直到下一次 Portal open 重新发布才恢复。
2. **psutil 探测失效形态**：listener 健康（直连端口 200）、endpoint 记录一致，甚至用外部进程调用 `read_portal_port()` 都能正确返回端口，但长期运行的 web 进程内部对任意 pid 的 psutil 探测持续抛异常，所有 `/portal/` 代理请求被误判为"未运行"，且只能重启 web 进程恢复。py-spy 定位过异常发生在 psutil 身份校验行，进程内 psutil 运行时状态损坏的原因未定（代码逻辑、psutil 版本、pyc、sandbox、desktop token 均已排除）。

**根因**

`read_portal_port()` 的身份校验完全绑定 psutil，且对"记录已失效"只有拒绝没有收敛：

- owner pid 已死（`psutil.NoSuchProcess`）时只记录拒绝，残留记录永不清理，发现路径停留在坏状态。
- psutil 本身不可用时直接放弃，没有第二验证手段——身份校验需要的事实（"pid 对应的进程是否还是发布记录的那个进程"）操作系统本身就能回答，却因为一个库的进程内状态损坏而整体不可用。

## 修复与不变量

- **身份校验契约不变**：仍然每个请求校验"记录的 pid + started 与操作系统观察一致且非 zombie"，只是验证手段增加了降级路径。
- **owner 确认已死即收敛**：`psutil.NoSuchProcess`、OS 探测确认死亡、zombie 三种"确定性死亡"下，带 `generation` 守卫和文件锁删除残留记录（并发发布者写入的新记录因 generation 不同而幸存），下次 Portal open 自然重新发布，发现路径自愈。started 不匹配（可能是 WSL 时钟伪差）仍保守拒绝、不清理。
- **删除前 OS 仲裁**：psutil 的进程内状态已被观察到会损坏、可能把活进程误报为死亡/僵尸，因此所有"确定性死亡"判定都经 OS 直接探测交叉确认后才执行不可逆的记录删除；OS 探测到 owner 存活且 started 匹配则直接恢复服务，OS 探测不可用则保守拒绝并保留记录。
- **发布记录消失后打开必收敛**：`ensure_portal_endpoint`（managed 路径）原先只在内存句柄为 None 时重发布，记录被清理后健康的监听器在下次 Portal open 不会重新发布，代理持续 503 直到重启；现与 local 路径对称，增加 `is_current()` 检查，发布记录缺失/被覆盖时自动重发布。
- **psutil 失效时降级到 OS 直接探测**：Linux 直接读 `/proc/<pid>/stat`（内核 ticks + boot_id，与发布时同源），macOS 通过 `/bin/ps -p <pid> -o lstart= -o state=`（绝对路径规避 PATH 依赖，`LC_ALL=C` 固定输出格式，手动解析避免 locale 问题，秒级精度用 ±2 秒容差比对）；OS 探测确认存活即放行，web 进程无需重启。两种探测都不可用时保持拒绝并保留记录。
- 内核计数器 token 只做精确相等，不与时间戳混比；类型不符、解析失败一律按无法验证处理。

没有采用的做法：缓存校验结果（pid 复用窗口内可能误路由，现有契约明确要求每请求校验）；或绕过身份校验直接连端口（削弱"记录的端口确实属于记录的进程"这一防线）。

## 行为验证

- 基线为 origin/develop `b2cebf33`（该基点已含前次可观测性修复 bde44179）。验证环境为 macOS（仓库 `.venv`）与 `python:3.11-slim` Linux 容器。
- `tests/unit_tests/channels/web/test_memory_portal_proxy.py` 86 passed, 1 skipped（含 managed 路径发布记录消失后 open 重发布收敛回归）：新增 owner 死亡清理并重发布恢复、psutil 谎报死亡时 OS 仲裁（存活恢复 / 确认死亡清理 / 探测不可用保留记录）、zombie owner 清理、psutil 失效存活 owner 经 OS 探测恢复、双探测皆不可用保守拒绝、容差比对等回归；原参数化 liveness 用例改写为新契约（死亡→清理、不匹配→保留拒绝、psutil 失效→OS 恢复）。
- Linux 容器定向验证发布/读取往返（内核 ticks token）、死 owner 清理、psutil 失效降级 7 用例 PASSED。
- 真实环境（本机 jiuwenswarm 实例）：正常记录下代理请求穿透到 Portal（Portal 返回自身会话鉴权 401，非 503）；手工构造死 pid 残留记录后，一次代理请求即触发 `Removed stale Memory Portal endpoint record (pid=..., port=...)` 告警并删除残留文件，恢复真实记录后代理恢复正常。
- 遗留：psutil 进程内状态损坏的底层原因仍未定位（本次修复使其不再影响可用性）；Windows 无 OS 级降级探测，维持保守拒绝。
