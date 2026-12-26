---
id: B_20261130_1510_context-snapshot-lock
title: 上下文快照慢刷盘占用会话锁，导致原生消息落盘超时
type: B
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - jiuwenswarm/server/runtime/session
files:
  - jiuwenswarm/server/runtime/session/context_snapshot.py
  - jiuwenswarm/server/runtime/session/session_history_ops.py
  - tests/unit_tests/test_context_snapshots.py
  - tests/unit_tests/test_session_history_diagnostics.py
designs: []
design_note: 修正现有持久化锁的范围，保留快照格式、原生 checkpoint 提交权威及生命周期围栏，无独立设计文档。
---

# 上下文快照慢刷盘占用会话锁

## 现象与影响

关联 [Issue #7202](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7202)，合入后保持 issue 打开。
附件中两次 `chat.send` 的终态错误为 `HISTORY_IO_FAILED`。缺少事故时 Worker 原始日志，不能将本次受控复现直接认定为附件故障的唯一根因。

在 Windows 上控制快照序列化暂停 11 秒，并让原生 `session.append` 在 preflight 之后进入提交：未修复版本在 10 秒后因 `timeout acquiring resource file lock` 失败，转换为相同的 `HISTORY_IO_FAILED` / `runtime.error`；提交等待期间还占用全局历史锁，其他会话游标读取被拖住约 9.94 秒。正常小快照无需达到该时序。

## 关联设计与当前契约

本次依据 `context_snapshot.py` 的原生 checkpoint 引用、不可变文件和有界序列化约束，以及 `lifecycle.write_guard` 的代次和归档/删除隔离语义。继续沿用既有公开事件 `session.append`、提交回执和稳定错误码；不改变 Core 依赖、快照 schema、16 MiB 限制或历史文件内容。当前集中 specs 中没有覆盖该内部锁时序的独立规约。

## 根因与修复决策

原实现持有会话生命周期文件锁完成快照序列化、写入及 fsync，连提示文件也在锁内 fsync；慢 I/O 因而占用消息提交需要的围栏。

修改为三阶段：短锁捕获边界；释放锁，在 sessions 根目录的隐藏临时文件中完成有界编码、哈希、文件和提示的 fsync；重新持锁，校验代次、当前历史路径/文件身份、长度和既有边界锚点后，以原子替换发布文件及提示。正常 JSONL 追加不改变已覆盖前缀，可继续通过校验；主历史与语音游标分别校验。暂存句柄置于各会话树之外，使 Windows 归档/删除可在写入暂停时完成；发布前的写围栏防止删除后重建会话。

不采用延长文件锁超时，这不能消除跨会话阻塞。也不将会话锁前移到全局写队列 drain 之前，避免阻挡队列中仍需取得同一围栏的写入。提示仅用于预检优化，不能取代原生 checkpoint 引用。

历史读写包装器在转换 `OSError` 前记录 operation、session ID 和原始异常栈；对调用方仍返回原有 `HISTORY_IO_FAILED`，不泄露内部路径。异常、校验失败及取消都保留已有 checkpoint 引用，取消继续等待已接纳文件操作结束。正常异常路径清理本次临时文件；进程被强杀后的残留临时文件不属于本次清理保证。

## 回归证据与适用范围

验证环境为 Windows、Python 3.12，分别在隔离 worktree 上以各分支 `uv.lock` 安装依赖：

- develop 基线：`d73ecacc81d711ffff2262d77d2ab3f761361b0d`；Core `4f6a92b48f07da9b483f6eb3d6429c50aa1d3ca1`。
- releases/0.2.10 基线：`1192af306cd177d4e9d8fb067df46c25507f3ea0`；Core `76b5a0a6128bf959bcf91bcc46a0ee4b01ab0ac9`。

新增测试在真实 `ExtensionEventBus -> session.append CORE -> commit_history_record` 及真实 JSONL 文件上，分别暂停序列化、快照 fsync、提示 fsync，断言同会话提交回执、独立文件内容和其他会话读取；同时覆盖代次变化、文件替换、截断、原位改写、语音前缀变化、Windows 删除/归档、序列化/fsync/大小限制失败清理和取消后旧 checkpoint 可恢复。日志测试断言内部原始异常栈和公共错误边界。

定向入口为 `test_context_snapshots.py` 与 `test_session_history_diagnostics.py`；相关回归包含 context checkpoint/migration、history replay/cursor、恢复队列/取消、原生生命周期、归档及 Extensions V2 历史读写。带异步 fixture 的 Extensions V2 测试使用 `--asyncio-mode=auto`；不修改其既有 fixture。

上述两个基线上的完整受影响文件集分别通过 443 项（develop）和 440 项（releases/0.2.10）。将新增测试放到未修复 develop 基线运行，三个慢快照并发用例和两个内部日志用例均按预期失败，证明测试能够区分修复前后。

额外的受控进程探针保持原生 Windows 10 秒锁超时，将快照暂停 11 秒：修复前原生提交约 10 秒失败；修复后 develop/release 原生提交约 15–16 毫秒完成，独立历史文件含新消息，其他会话读取约 16 毫秒完成，发布后快照可加载且临时文件已清理。探针仅控制时序，未替换 EventBus CORE、文件提交或锁实现。

## 防错模式与资料同步

慢序列化和刷盘在围栏外准备，围栏内重新核对资源身份并原子发布；不要将准备阶段旧身份直接用于提交。此约束由本次并发回归保护。已同步中英文 `session-restart-recovery.md` 及文档索引。

## 遗留与后续

原始 EXE、真实模型和事故数据的完整用户场景尚未重跑，Linux/macOS 未实测；事故根因仍需原始 Worker 日志核对。因此两个 PR 均只关联 #7202，不设置合入自动关闭。

## 评审反馈补充

- !11309 的异常边界用例原先只检查 `str(error)` 和 `__suppress_context__`，不能识别从 `from None` 退化为 `from error` 的泄露。补充 `__cause__ is None` 及完整 `traceback.format_exception` 文本不含内部路径的断言。两个读/写用例在显式异常链变体上均按预期失败，现有公共异常实现无需修改。
- !11310 指出的跨卷问题成立，且两个分支共有：先前 sessions 同级目录可能处于另一文件系统或只读父目录。改用 sessions 根目录中的隐藏临时文件，沿用 sessions 的挂载卷，并避免新建目录被会话枚举误识别。新增独立卷 EXDEV/父目录 EROFS 的受控边界回归；旧实现均失败，新实现均通过。
- Windows 真实跨卷对照：agent 父目录在 C 盘，sessions 为指向 D 盘的 junction，设备号确实不同。评审前实现触发 `errno=18 / WinError 17`；两个修复分支均成功发布并加载快照，临时文件清理且目录枚举只有真实会话。只读父目录场景采用 EROFS 注入，未修改真实 ACL。
- 去掉捕获边界阶段重复的 `_validate_snapshot_publication`，保留显式代次/文件身份校验和边界锚点捕获，将完整复核留在发布阶段，减少锁内重复读取。
- legacy JSON 在暂存期间追加会原子替换整个历史文件，旧边界将被安全拒绝，可能返回 `HISTORY_RESTORE_CHANGED`；未新增自动重试。语音前缀继续保守校验。强杀残留文件治理、断电后的目录持久性仍保持原有验证边界；未引入可能误删活跃暂存文件的按 mtime 清扫，也未将目录 fsync 加回会话锁内。
