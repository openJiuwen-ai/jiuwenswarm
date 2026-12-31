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

移除定时抓栈、续期和取消逻辑。卡顿时优先查看 Supervisor 快照的 `worker_stall_context`。整个进程无法回应心跳时，快照可能缺少业务栈，仍由 Supervisor 在进程外处理超时。

Windows 上部分可恢复的原生异常也会触发 `faulthandler`。处理异常时，其他线程的栈帧可能正在变化，全线程抓栈曾在压力测试中引发二次访问冲突。Worker 对独立故障文件和 stderr 回退路径均设置 `all_threads=False`，只保留当前线程的 Python 调用栈。

直接清空超限文件会丢掉最近的故障栈。独立线程每 5 秒检查一次当前故障文件，超过 5 MiB 时分块复制末尾 5 MiB，刷盘后原子替换同名的 `.fault.log.1`，再原地清空当前文件。启动时按最近八组清理，历史副本随所属文件一起过期。

维护线程单独打开文件并核对文件标识，避免改变 `faulthandler` 的写入位置。归档失败或发现复制期间文件大小改变时，保留原件，下次检查重试。最后一次检查和截断之间仍有极短的并发写入窗口。心跳回调和 stderr 轮转均不参与归档。退出时先停用处理器，再通知线程停止，最多等待 0.2 秒后关闭处理器的文件。

## 回归证据

Windows CPython 3.11.9 和 3.12.10 下，在其他线程处理回调时向 Worker 注入可恢复的原生异常。全线程对照组在两个版本都捕获过额外的访问冲突。只记录当前线程后，两种 IPC 传输均未复现，后续异常仍有调用栈，心跳和业务请求正常。另在子进程的非主线程中调用 `os.abort()`，故障文件和 stderr 回退测试均保留了触发函数，未包含其他线程的栈。

在 Windows CPython 3.11.9 下运行 `test_ipc_backpressure.py` 的真实子进程用例。业务阻塞 60 秒时，两种传输的排队请求均完成，故障文件保持为空，快照保留阻塞会话和业务栈。额外将诊断输出管道的读取推迟 58 秒，请求仍完成，Worker 未重启。持续阻塞达到 180 秒后，Supervisor 替换 Worker，新请求成功。验证使用故障注入，未覆盖生产长稳场景。

Windows CPython 3.11.9 和 3.12.10 下，向真实 Worker 连续注入可被捕获的原生异常。超限后，历史副本的 SHA-256 与轮转前文件末尾 5 MiB 的 SHA-256 一致，当前文件归零。第二轮约 1 MiB 的新记录保留，后续请求成功。另验清理后进程中止仍可记录致命错误。

在 3.11.9 的真实 Worker 中将故障日志的刷盘操作暂停 35 秒。期间心跳探测收到对应回复，业务请求成功，stderr 正常轮转，Worker 没有重启。解除阻塞后历史副本为 5 MiB，当前文件归零。单元测试另覆盖重复归档、写入失败重试、复制期间追加和退出并发。
