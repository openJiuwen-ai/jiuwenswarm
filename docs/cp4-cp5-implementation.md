# CP4 / CP5 九问侧实现与 Mock 联调说明

依据 2026-11-19 的《CP4_CP5工具行为上报与授权需求及分工》和《Desktop_CP4_CP5对接改动说明及管道样例》实现。当前迁移以 toc-stable 为底座；除 file-guard defaults 按本文规定回退外，CP4/CP5/CP6 的同步失败统一为 unavailable 并封闭执行，不能转成用户确认后放行。

## 1. 配套源码

当前迁移基线：

| 仓库 | 基线/来源 | 本次职责 |
| --- | --- | --- |
| JiuwenSwarm | toc-stable，功能迁移分支 | CP4 载荷、七类 CP5 保守合并、CP6 输出恢复、CP7 完整材料审核 |
| claw_desktop | 配套桌面主链 | 协议校验与组包、云端请求取消、严格结果归一、风险通知 |
| Agent Core | 普通 hotfix 合入提交 `28b75853054f624bb4381656caacd3881ab8ec12` | 权限匹配明细、执行观察、审批输出流接口 |

当前依赖已切换到上游 `openJiuwen/agent-core` 普通 hotfix 的合入提交。Desktop 的运行时打包脚本从上述 JiuwenSwarm 工作区复制源码并排除 `__pycache__` / `.pyc`；发布时必须成对重建 Desktop 与运行时，不能只替换用户安装目录中的单个 Python 文件。

## 2. 交付行为

- **CP4**：现有权限流程不变。新增 `body`，携带 function/id/index/type、整数 `autonomyLevel: 3`、targets、scopeMatch、localResult、localMatch。CLI 不解析 targets；空目标按整次本地结果填 1/2。有结构化资源目标时逐个判定并取最小值。
- **CP5**：`stage: tool.exec`；每次实际操作单独 eventId；`body.autonomyLevel: "3"`；events 数组固定一条、一个目标。调用身份来自宿主上下文，原生事件 PID 使用管道认证的进程 PID。
- **本地结论**：ALLOW → accept/2，ASK → clarify/1，DENY → reject/1，UNDETERMINED → unknown/1。body 保留云端和本次确认之前的本地结果；已经保存、且此次命中的本地授权会参与判断。
- **默认允许**：网络默认 allow 可以产生 accept/2；没有用户规则命中时不生成 user_allow 标签。
- **等待**：七类 CP5 事件均为内置行为，不读取云端授权与 CP5 等待两个旧开关。本地 DENY 立即拒绝且仅 report；file-guard 具体规则（含 workspace）命中后采用本地 ALLOW/ASK/DENY 且仅 report；defaults 及其他非文件操作的 ALLOW/ASK/UNDETERMINED 同步请求云端 authorize。
- **目录外删除**：仅对显式 `file_delete` 事件追加工作区边界。默认、自动批准和完全访问权限下，工作区外、工作区根目录本身或无法证明位于区内的删除均为本地 ASK；普通写入、编辑、截断和无显式删除事件的复合操作不追加该规则。历史永久/会话授权不能跳过，本地确认仅保留当前执行内的精确路径一次性回执。
- **返回**：file-guard defaults 直接采用云端 ACCEPT/CLARIFY/REJECT；云端超时、断网、非法响应、材料不完整、载荷超限和队列满回退该资源的 defaults，defaults 为 ASK 时才生成本地确认卡。具体规则的 ASK/DENY 不被云端覆盖，多资源仍按各资源最终结果做 DENY > ASK > ALLOW 合并。完全访问模式下，永久授权删除仍须经云端裁决，但异常同样回退真正的 file-guard defaults，而不是永久授权或目录外删除保护生成的临时 ASK。非文件操作继续按 DENY > ASK > ALLOW 保守合并，authorize unavailable 直接阻断。七类 CP5 authorize 的云端预算固定 10 秒，运行时只增加少量管道调度余量；其他事件沿用 `timeout_ms`。

- **运行中配置变化**：沿用 CP4 的配置刷新和策略版本复核；不单独实现“重启才生效”。
- **取消与拒绝**：拒绝当前操作；取消任务清理等待、管道与受管进程，不重跑脚本。不增加事后结果或确认后的第二次事件。
- **上报损失**：沿用 64 个在途报告上限；队列满、断连、退出可以丢失并记录日志，不新增重启补发。
- **CP6**：保持输出审核不加入 CP4 body 和范围判断；明确 CLARIFY 才暂存输出并弹当次确认，批准恢复原输出、拒绝屏蔽且不重复执行工具。超时、断网、非法响应、材料不完整和队列满同样为 unavailable，原输出不回流模型。
- **CP7**：`skills.import_local`、Git marketplace、`plugins.install`、SkillNet、ClawHub、TeamSkillsHub 和对话内本地安装在生效前审核完整材料。事件携带完整材料 SHA-256，落盘及镜像再次核对；审核 unavailable、非法响应或材料变化均不激活。无会话入口只有明确 ACCEPT 可继续，不能把 CLARIFY 或 unavailable 当作放行。

配置项：

```yaml
xiaoyi_work_security:
  cloud_authorization:
    enabled: true                    # CP4 等其他云端行为的原有开关；CP5 不读取
    tool_exec_wait_enabled: false     # 旧 CP5 等待开关，仅为配置兼容保留；七类 CP5 不读取
    timeout_ms: 4000                  # 其他行为事件预算；七类 CP5 authorize 固定云端 10 秒
```

七类 CP5 的同步等待不新增配置键，不做存量配置迁移，也不提供用户关闭入口。Desktop 接受 `tool.exec` 后必须保留实际操作 body，并将来源标为 `toolExec`；authorize 只承认明确的 ACCEPT/CLARIFY/REJECT。file-guard defaults 遇到未知结果、超时和传输错误时恢复对应 defaults，非文件操作继续封闭执行且不生成 ASK，不能归一为 allow。网络发送正文可按现有上限压缩；若压缩后仍超过云端 8192 字符限制，不截断实际目标、调用身份或本地结果，Desktop 返回 `payload_too_large`。同步裁决通知绑定接收事件时的对话轮次，迟到结果不得写入后续任务。

## 3. 七类事件与采集入口

| name | arguments | targets[].type / value |
| --- | --- | --- |
| file_read | 文件绝对路径字符串 | file / 路径字符串 |
| file_write | 文件绝对路径字符串，不含正文 | file / 路径字符串 |
| file_delete | 文件绝对路径字符串 | file / 路径字符串 |
| network_fetch | URL 字符串，不做正文正则 | domain / 主机名或 IP |
| network_send | `{ "url": "...", "data": "..." }` | domain / 主机名或 IP |
| process_spawn | 实际可执行文件路径字符串 | process / 路径字符串 |
| process_kill | 被终止的 PID 字符串 | process / 被终止的 PID 字符串 |

事件顶层 pid 是发起操作的进程，process_kill 的 arguments/target 是被终止的进程。根进程创建事件的 actor 是 Swarm，子进程操作的 actor 是对应子进程。

程序正常退出时使用的底层自终止路径不作为 process_kill 发起授权；显式终止进程仍执行检查。原生网络事件复用连接端点的授权身份，避免连接获批后因新增收发事件重复询问。

Agent Core 提供工具上下文内的 I/O 观察接口；Swarm 绑定实际权限判断、用户确认和上报：

- SDK 文件读写、上传/下载及流式文件传输在 I/O 和文件锁之前判断。拒绝写入不会先创建目标父目录。
- Core 的同步和异步 HTTP 出口逐次检查请求和重定向。Swarm 搜索/网页获取已有的 `asyncio.to_thread` 路径可把同步 I/O 的授权交给所属事件循环；禁止在同一个事件循环中同步等待它自己处理授权。
- Windows DLL 捕获 NtReadFile/NtWriteFile、创建/截断、删除和重命名、进程创建/终止、WinHTTP 以及 Winsock 收发。重命名拆成单目标操作，不合并 scopeMatch。
- file-guard 使用匹配明细中的默认标记区分 defaults 与具体规则，而不是用 scopeMatch 或本地 ALLOW 猜测。workspace 会生成非默认具体规则；云端也可通过受信策略入口整份发布带版本的 file-guard paths，发布后同样按具体规则仅 report。路径移除、版本回退或冲突按既有云策略校验处理，运行时只消费已发布快照。
- 云端澄清或异常回退 defaults ASK 后，用户仅本次、会话和永久授权沿用现有审批链路。多资源长期授权只覆盖仍需确认的资源，云端已允许的邻居不得混入；同一路径 write+delete 按写入轴比较时也必须保留原生 delete 审批项。重命名和硬链接按原子组合处理，不能拆用授权。
- 同一工具调用内，同一进程对同一未变化文件的重复 ReadFile 复用首次允许结论，后续不再发送 authorize 或 report。
  每次读取仍重新执行本地权限判断和真实文件读取；文件写删或版本变化、进程创建时间变化、策略变化、工具调用结束都会使复用失效。
  ASK、DENY 和 cloud unavailable 不缓存，取证失败退回逐次审核。进程内 SDK 文件读取遵循同一规则。
- 对精确名单内系统 DLL 的 read+exec 映像加载，只有实际进程为预期 PowerShell、规范化路径精确匹配、文件身份和全部硬链接均位于可信系统目录时才本地允许且不再送云。
  当前名单仅包括 clr.dll、mscoreei.dll、kernel.appcore.dll、version.dll、rpcss.dll、cryptsp.dll 的既定系统路径。
  非默认 ASK/DENY 不被覆盖，证据查询后重新核对策略版本和进程创建时间，且不生成后续原生操作可消费的授权。
  exec-only、其他进程、其他路径和多资源操作不适用；本批不做 Authenticode 校验，事件也不能区分自动依赖加载与脚本显式加载同一可信系统 DLL。
- 对 `__PSScriptPolicyTest_[a-z0-5]{8}.[a-z0-5]{3}.(ps1|psm1)`，仅在当前用户 Temp/LocalLow Temp 内新建文件、实际访问范围不含执行或删除、一次完整写入精确的 60 字节注释、随后以同一 File ID 和内容读取或删除时，跳过本地审批和云端 authorize/report。创建、写入使用内部 action 70/71（协议 6），不向桌面或云端发送正文。
  创建时核对实际 read/write 掩码，偏移必须从 0 开始；已有同名文件、错误内容、分片或非零偏移、文件被替换、无写入记录、硬链接、错误进程、错误目录、跨执行、跨进程或非默认 ASK/DENY 均回退原审核；普通工作区外删除保护不因此变成通用豁免。
- 文件、命令、网络继续使用已有 PermissionEngine 和运行时授权链路，未新建独立的策略优先级。

### 覆盖边界

采集使用 Windows x64 DLL。仅采集模式沿用软删除的镜像排除规则：不注入控制台宿主、Explorer、MinGW，以及会 fork 的 MSYS/Cygwin 程序；原有 POSIX 删除辅助程序例外保留。32 位等不支持的镜像不注入。被排除的父进程内部及其自行启动的后代不能保证采集。已有严格 DLL Guard 模式的安全检查仍保留。

SDK HTTP 出口、WinHTTP 可以取得 URL 与发送正文；**仅在 network_send 对取得的正文前 8192 个 UTF-8 字节做正则，并上报相同前缀**。Winsock 层仅能可靠取得网络端点，使用 `tcp://IP:port` / `udp://IP:port`；TLS 加密记录、二进制或无法解码的数据使用空 data，不把密文当作正文，也不声称已检测。任意第三方 OpenSSL、私有 TLS 栈、内存映射 I/O、直接系统调用绕过、远端 MCP/WSL/容器内部不在本次通用捕获保证内。真实 Desktop 联调时应使用实际工具检查这些边界。

SDK HTTP 出口的同步、异步正文采集现已共用有界预览：JSON、字符串/字节、字典和键值对表单、`files`、`aiohttp.FormData` 及可回退文件流均可提供预览。multipart 包含字段、文件名、可取得的大小及内容前缀，总计最多 8192 UTF-8 字节。预读不改原始参数，文件位置在返回前恢复；异步取消也等待位置恢复。不可回退流、生成器、自定义 payload 和二进制使用 `<binary/unavailable>`，区分真正空正文，不据此新增允许或拒绝规则。此标记规则适用于 SDK 出口；上述原生 Winsock 行为保持不变。

采集器缺失、启动失败、可安全回滚的注入失败按非致命问题记录，不重放命令。若 PE 修改无法回滚，不能恢复损坏的进程。已有严格 Guard 的失败策略不因采集降级而放宽。

## 4. 云侧 localMatch 规则预接入

用户规则复用安全中心现有配置。Core 为 PermissionResult 增加不可变的匹配明细，包含维度、目标、规则 ID、来源、动作和默认规则标识；Swarm 据此生成 user_* 和 system_*。builtin 不自动成为 system_*。多个目标取标签去重并集。

云侧正式规则尚未交付，当前提供以下**内部归一化格式**，Desktop 后续负责适配云侧资料：

```json
{
  "policy_version": 1,
  "permissions": {
    "tools": {"example_blocked_tool": "deny"}
  },
  "behavior_rules": {
    "schema_version": 1,
    "file": [
      {"id": "example-path", "pattern": "C:/workspace/reports/*", "label": "user_data"}
    ],
    "content": [
      {"id": "example-test-only", "pattern": "TEST_PRIVATE", "label": "private_key"}
    ]
  }
}
```

以上仅是格式和测试样例，不写入生产默认配置。

- 文件标签允许 protected/sensitive/user_data；内容标签允许 private_key/id_card/bank_card/phone。
- file.pattern 是路径 glob；Windows 路径不区分大小写，斜杠归一化。
- content.pattern 使用 Python regex 语法，可用内联选项；每条匹配有超时保护，失败只记录规则 ID。
- 每类最多 256 条，每条 pattern 最多 4096 字符，ID 在分类内唯一；错误规则在保存前拒绝。
- 入口为受信任内部 `apply_trusted_cloud_policy(..., behavior_rules=...)` / `SecurityConfigService.replace_cloud_policy(...)`，没有把云策略写入权限开放成普通模型工具或公共 RPC。
- 规则先保存到 cloud source，再走现有 publish/apply。匹配只使用已发布到 effective permissions 的快照；保存未应用、禁用云来源时不混入新标签。
- 分类标签只描述命中，不自行改变 ALLOW/ASK/DENY。

## 5. Desktop 对接保持既定分工

命名管道地址、HTTP 路径和鉴权沿用旧接口；业务 body 已由 Swarm 拼好：

```json
{
  "version": 1,
  "eventId": "每次实际操作独立的ID",
  "mode": "report",
  "stage": "tool.exec",
  "sessionId": "session-1",
  "tool": {"id": "call-1", "name": "bash", "arguments": {"command": "python test.py"}},
  "body": {
    "autonomyLevel": "3",
    "events": [{
      "type": "event", "name": "file_read", "arguments": "C:/workspace/a.txt",
      "targets": [{"type": "file", "value": "C:/workspace/a.txt"}],
      "timestamp": 1795080000000, "pid": 12345,
      "callerName": "bash", "callerArgs": "{\"command\":\"python test.py\"}", "callerId": "call-1",
      "localResult": "accept", "scopeMatch": 2, "localMatch": {}
    }]
  }
}
```

Desktop 仍负责公共字段、CP4 附件、最终 questionText 序列化、实际云端请求/长度适配和云端结果转换。本期 mock 验证管道可完整承载包含 8 KB data 的事件；这不是实际云端接口长度验收。

## 6. 可重复测试

在已安装依赖的 Swarm 环境中，先准备新 DLL 和测试客户端。MSVC 构建沿用 `jiuwenbox/src/jiuwenbox/native/dll_guard/build.ps1 -BuildTestClient`；也提供显式传入本地 Zig 编译器的测试构建：

```powershell
./scripts/build-cp5-test-native.ps1 -ZigPath '<本地 Zig 0.15.2>/zig.exe'
./scripts/run-cp5-mock-tests.ps1 -LocalCorePath '<配套 Agent Core worktree>'
```

使用 MSVC 默认输出位置时，给测试脚本增加 `-NativeDirectory './jiuwenbox/src/jiuwenbox/native'`。脚本检查配套 Core、DLL 和两类原生测试程序都存在，再执行测试，避免因缺少产物而跳过原生验证。

脚本不自行下载编译器，测试使用临时文件、本机 HTTP 和模拟 Desktop；不访问实际云风控。包括权限引擎回归、localMatch 来源/发布、CP5 开关与异常、并发隔离、取消、文件拒绝无副作用、真实注入的七类事件，以及 Windows 实际命名管道的请求和返回。

没有执行完整 Desktop 打包和真实云端联调。

## 7. 本次验证记录（2026-11-19）

已从头执行上述 `run-cp5-mock-tests.ps1`，脚本退出码为 0：

| 验证组 | 最终结果 | 范围 |
| --- | --- | --- |
| Agent Core | 1641 passed，5 skipped，3 warnings；54.84 秒 | 权限引擎、宿主回调、网络出口及文件操作回归 |
| JiuwenSwarm | 614 passed；166.94 秒 | CP4/CP5 body、配置发布、开关、异常、取消、原有 DLL 进程/资源回归、实际命名管道 |
| 静态检查 | 通过 | 两仓库 `git diff --check`；38 个变更 Python 文件语法；4 个 PowerShell 脚本语法 |
| 产物检查 | 通过 | 配套 Core 实际导入路径、新 API、Windows x64 DLL 清单及 SHA-256 |

原生测试实际启动受控进程，使用临时文件、本机 TCP/UDP/HTTP/HTTPS 服务和 Mock Desktop。覆盖七类事件、actor/target PID、父工具关联、独立事件 ID、正文匹配、允许/拒绝、取消、注入失败降级，以及超过 8 KB 的完整管道请求。没有用真实云风控返回代替 mock。

回归中修复了正常进程退出被误判为终止授权，以及原生网络连接/收发重复询问的问题。Core 原有文件锁清理用例曾出现一次时序失败；随后单独文件操作组及最终完整脚本均通过。最终 Core 的三个 warning 来自已有 Pydantic 配置写法和一个同步测试的 asyncio 标记。

最终日志保存在本地：`C:/Users/newcs/data/code/jiuwenswarm/.worktrees/cp4-cp5-20261118/.venv/cp5-delivery-test.log`。

本次 DLL 使用 Zig 0.15.2 构建；MSVC 构建脚本已同步更新，但本机未执行 MSVC 构建。已更新仓库内 DLL 和 manifest，产物 SHA-256：

```text
e8cb7639375653b90706a60e08f632ea04c623abea57d8a167ebdb9d03354bee
```

正式云侧规则、实际工具的网络覆盖范围、Desktop 转换后的请求长度及完整 App 打包，按第 3、4、5 节说明在后续配套集成中验证。

2026-11-20 提交前重新检查两仓库 diff，无空白错误；实现与上述测试版本一致。Agent Core 的 `make check` 因本机缺少 `make` 未能启动，不计为通过。

## 8. 远端合并与回归（2026-11-26）

本次在原有 `codex/cp4-cp5-20261118` worktree 合并，不推送远端。合入的远端快照：

| 仓库 | 远端分支 | 本次合入提交 |
| --- | --- | --- |
| JiuwenSwarm | `origin-zhengshangyi/security` | `4094648cc8ac7e2b6b581af15a74e1b84e437309` |
| Agent Core | `origin/br_0.1.16.post2.hotfix.security` | `2b3ec7a32f0aa014c9b20828796e9937bef4cb94` |

Agent Core 自动合并；JiuwenSwarm 的 5 处冲突涉及原生网络 hook、DLL/manifest、运行时桥接和执行管理。解决时保留了远端的单次精确授权、硬链接身份校验、同会话 Git 原样重跑授权，以及任务中断时的所属进程清理。CP5 文件事件沿用硬链接检查与批准后的身份复核；网络采集保留进程内唤醒豁免。

合并兼容修复：

- CP5 采集器降级前复核任务取消状态；已经停止的任务不能通过降级分支重新启动进程。
- 未接入 CP5 观察器的旧 DLL Guard 保持原有子进程清理行为；接入 CP5 后，终止进程继续执行本地策略和云端等待开关逻辑。
- 已保存的授权在 CP5 上报前参与本地判断；本次新批准仍只记录原始判断，不补发第二条事件。
- 原生软删除测试保留显式本地 Core 路径，并使用本次构建的客户端；父目录授权测试改为明确的“记住父目录”确认，保留远端“单次批准仅精确授权”的修复。
- Agent Core 文件锁过期测试显式设置已过期的修改时间，消除 Windows 文件时间戳舍入导致的偶发失败；生产锁逻辑不变。

最终测试按 `run-cp5-mock-tests.ps1` 的三个测试集合分组执行。Core 使用上文的本地合并版本，Swarm mock 和原生集成分别启动独立 pytest 进程。

| 验证组 | 最终结果 | 日志（Swarm worktree 下） |
| --- | --- | --- |
| Agent Core 权限及文件操作回归 | 1649 passed，5 skipped，3 warnings；42.79 秒 | `.venv/cp5-merge-regression-final-20261126.log` 的 Core 部分 |
| Swarm mock、运行时/配置单测及真实命名管道 | 666 passed；176.23 秒 | `.venv/cp5-merge-unit-pipe-20261126.log` |
| Windows 原生 DLL 集成回归 | 425 passed，9 skipped；819.75 秒 | `.venv/cp5-merge-native-final-20261126.log` |

原生集成的 9 项跳过均因为本机未安装产品托管的 Git（Managed Git）；系统 Git 的适用用例已经执行。三个集合均完成，已执行用例没有失败。不是整个仓库所有测试的全量运行。

同时完成 154 个 Swarm 变更 Python 文件语法检查、4 个 PowerShell 脚本语法检查、相对最新远端的空白错误检查，以及 DLL manifest/hash 和 Core 锁文件检查。远端自带 CRLF 文件按 CRLF 规则校验，未为消除其格式提示改写无关文件。

本次重新编译并提交 Windows x64 DLL 与对应 manifest：protocol 4，behavior_events 1，SHA-256：

```text
87618d5d345434e2105225be84c22a208411bbb10f884f0a31bcb87fdde181fe
```

DLL 使用本地 Zig 0.15.2 构建。未执行 MSVC 构建、完整 App 打包及实际 Desktop/云风控联调。Agent Core 的 `make check` 因本机缺少 `make` 未能执行，不计为通过。后续打包/联调继续显式使用上述配套 Core worktree，直至功能提交发布并更新依赖锁。

## 9. SDK 文件操作重复审批修复（2026-11-27）

问题场景：文件规则要求询问，用户在 CP4 对 `read_file(A)` 选择“仅本次允许”；执行阶段的 SDK 文件观察器没有收到这次批准，又为读取 A 发起一次审批。原有授权传递只覆盖 DLL 执行对象。此问题在 CP5 云端等待关闭时同样存在。

修复后，JiuwenSwarm 在本次工具调用入口消费一次 CP4 授权记录，供 SDK 观察器和随后启动的 DLL 执行对象共同使用。授权仍限定于已批准的路径、操作及本次调用，不写入永久或会话规则。规则版本发生变化时批准失效；DLL 初始化等待期间也不能把旧批准重新标记为有效。未启用 CP5 采集的旧 DLL 路径保留原有授权传递时机。

SDK 复用本次批准后仍正常生成 CP5 事件，记录 `localResult=accept`、`scopeMatch=2`。换文件、把已批准的读取改为写入、换工具调用或会话，均继续检查权限。本次复用 Agent Core 已有授权记录接口，没有修改 Agent Core 或 Desktop。

验证使用本地合并后的 Core `933d0f3298b2dd57f3ff5e8b1909db7bb6edda4e`：

| 验证组 | 结果 | 日志（Swarm worktree 下） |
| --- | --- | --- |
| 新增单次授权传递用例 | 20 passed；包含实际 SDK 文件读取、旧 Desktop 拒收上报模拟、调用隔离和规则失效 | `.venv/cp5-approval-handoff-focused-20261127.log` |
| Swarm mock、权限及真实命名管道回归 | 686 passed；包含上述 20 项用例 | `.venv/cp5-approval-handoff-regression-20261127.log` |
| Windows 原生 DLL 集成回归 | 26 passed；包含 SDK 与真实子进程共用批准、文件/网络范围限制及策略变更 | `.venv/cp5-approval-handoff-native-20261127.log` |

新增回归在修复前已复现：CP4 批准后仍出现第二次请求，测试拒绝该重复请求时 SDK 读取失败；修复后读取成功且没有第二次请求。实际 Desktop/云风控联调仍待对接版本完成后进行。

## 10. SDK HTTP 正文预览修复（2026-11-27）

修复 Agent Core 同步/异步 HTTP 出口把字典表单转换为空正文、忽略文件上传内容的问题。
新增 `outbound/body_preview.py`，统一支持 JSON、URL 编码表单、字节/字符串、multipart、
`aiohttp.FormData` 和可回退文件流。整个预览最多 8192 UTF-8 字节；未采集值使用明确标记。
文件从当前游标预读后恢复位置；异步取消等待恢复完成；恢复失败时不发送已被消耗的上传体。
没有观察器时不预读。现有授权规则继续生效，Desktop 的最终格式转换与长度适配分工不变。

Swarm 新增 8 个 mock 用例，验证表单/文件正文依次进入本地内容标签和 Desktop 授权请求，
allow 后发送、deny 时不发送，并验证文件游标未变化。测试脚本增加本机 HTTP 上传对照。

| 验证集合 | 最终结果 | 本地日志 |
| --- | --- | --- |
| Agent Core 权限、网络出口、文件操作及上传对照 | 1717 passed，5 skipped，3 warnings | `.venv/cp5-body-preview-core-final-20261127.log` |
| Swarm mock、运行时、配置及真实命名管道 | 694 passed | `.venv/cp5-body-preview-regression-20261127.log` |
| 正文预览专项及真实 HTTP 对照 | 68 passed；新模块覆盖率 90.86% | `.venv/cp5-body-preview-coverage-20261127.log` |
| Windows 原生 DLL 首轮全量 | 421 passed，9 failed，9 skipped；失败处置见下文 | `.venv/cp5-body-preview-regression-20261127.log` |
| 原生失败项及相关域名、单次授权回归 | 83 passed，覆盖首轮全部失败项 | `.venv/cp5-body-preview-native-recheck-20261127.log` |

专项包含 14 个真实 HTTP 上传对照场景：分别用 requests、aiohttp 发送表单、JSON、文本、
字节、二进制、从非零位置读取的文件流和 multipart，确认开启观察前后服务端收到的内容一致。
Core 的 5 个跳过项为符号链接权限、POSIX 语义及既有性能用例；warning 为既有 Pydantic 和测试标记。
Core 本次 Python 修改通过 Ruff lint、导入顺序和格式检查，两个仓库通过 `git diff --check`。

原生首轮中的 8 个失败来自既有测试替身：`test_dll_guard_tools.py` 的 `seed(approval)`
未接收当前 `seed_approved_operation()` 的 `policy_version` 关键字参数，导致执行提前退出。
本次同步修正测试替身的签名和参数转发，保留原有断言；对应 14 个参数化用例全部复测通过。
另 1 个 PowerShell 域名允许用例首次失败，进程返回 1、未观察到网络请求；其运行代码未修改，
包含该项的整份域名用例复测通过，首次失败原因尚未确定。原生 9 个跳过项均因未安装 Managed Git。
未再次运行整套原生回归，不将首轮记录表述为全量通过。Desktop 仍使用 mock，未做实际云端联调。
