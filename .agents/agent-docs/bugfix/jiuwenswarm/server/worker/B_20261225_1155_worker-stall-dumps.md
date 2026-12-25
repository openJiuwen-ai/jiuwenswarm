---
id: B_20261225_1155_worker-stall-dumps
title: 移除 Worker 卡顿时的定时全线程抓栈
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules: [agent-server]
files:
  - jiuwenswarm/server/worker/diagnostics.py
  - jiuwenswarm/server/worker/output_logs.py
  - jiuwenswarm/server/worker/service.py
  - jiuwenswarm/server/worker/stub.py
designs: []
design_note: 沿用现有心跳和 Supervisor 恢复协议，仅调整卡顿取证方式。
---

# 移除 Worker 卡顿时的定时全线程抓栈

## 现象与修复

Windows CPython 3.11.9 的隔离实验中，业务循环阻塞时，原来的 25 秒定时全线程抓栈曾触发访问冲突。改由 Python 线程调用同步抓栈后，如果日志写入阻塞，线程会持续占用 GIL，心跳也可能超时。

移除定时抓栈、续期和取消逻辑。致命错误仍由 `faulthandler` 写入独立文件。卡顿时优先查看 Supervisor 快照的 `worker_stall_context`。整个进程无法回应心跳时，快照可能缺少业务栈，仍由 Supervisor 在进程外处理超时。

Windows 上部分可恢复的原生异常也会写入故障文件。后台日志维护默认每 5 秒检查当前 Worker 已打开的故障文件，超过 5 MiB 时原地清空。复用 stderr 轮转线程，未配置该线程时仅做故障文件维护。检查期间使用独立的文件描述符，退出时先停止处理异常，再解除维护并关闭文件。

## 回归证据

在 Windows CPython 3.11.9 下运行 `test_ipc_backpressure.py` 的真实子进程用例。业务阻塞 60 秒时，两种传输的排队请求均完成，故障文件保持为空，快照保留阻塞会话和业务栈。额外将诊断输出管道的读取推迟 58 秒，请求仍完成，Worker 未重启。持续阻塞达到 180 秒后，Supervisor 替换 Worker，新请求成功。验证使用故障注入，未覆盖生产长稳场景。

Windows CPython 3.11.9 和 3.12.10 下，向真实 Worker 连续注入可被捕获的原生异常。超过 5 MiB 后文件被清空，第二轮约 1 MiB 的新记录保留，后续请求成功。另验清理后进程中止仍可记录致命错误。
