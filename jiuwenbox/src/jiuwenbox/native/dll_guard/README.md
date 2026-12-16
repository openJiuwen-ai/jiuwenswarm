# DLL Guard Windows 集成模块

CP4/CP5 增量见仓库 `docs/cp4-cp5-implementation.md`。新版 manifest 除协议 4 外增加
`behavior_events: 1`。Desktop 行为链路启用时，即使严格 DLL 沙箱关闭也可启用独立的
CP5 采集；其降级、注入排除范围与等待开关以增量文档为准。下文保留原严格 Guard 的说明。

共用 `sandbox.enabled` 总开关，以 `sandbox.startup_mode: dll` 选择 DLL。
默认模板保持关闭并使用 `internal`；`internal/external` 沿用 Box。DLL 模式不启动 Box，
资源规则直接使用 `permissions`。前端不新增开关。
启动要求 Windows x64、完整 DLL/manifest、协议 4 及匹配校验和；启动校验失败时，
`sandbox.auto_fallback: true`（默认）允许本进程退回无 DLL 的 LOCAL 执行，`false` 阻断启动。
降级保留 YAML 中的启用意图，下次启动或显式重新开启时重试；显式开启校验失败仍返回错误。
工具执行中的注入失败或权限拒绝保持报错，不在宿主重放命令。
SDK 只提供 subprocess/实际工具调用的薄上下文和直接资源判断，DLL、Job、IPC、审批与保存均在 Swarm。

## 构建和测试

仅修改原生源码或升级原生依赖时需要重新编译；日常使用及应用打包复用现成产物。
原生构建沿用软删除 DLL 的 Visual Studio 2022 C++ Build Tools + Windows 10/11 SDK 工具链。
先打开 x64 Native Tools Command Prompt（或执行 `vcvars64.bat`），再启动 PowerShell，
在仓库根目录执行（不在线下载依赖）：

```powershell
./jiuwenbox/src/jiuwenbox/native/dll_guard/build.ps1 -BuildTestClient
$env:JIUWENSWARM_LOG_DIR = "$PWD/logs/dll-sandbox-tests"
$cases = (Get-ChildItem tests/integration/test_dll_guard_*.py).FullName
./.venv/Scripts/python.exe -m pytest @cases -q -o addopts= -o log_cli=false --basetemp="$PWD/.pytest_cache/dll-process"
```

产物与软删除同放在上一级 `jiuwenbox/native/`：`jiuwen_runtime_guard.dll`、
`jiuwen_runtime_guard.manifest.json`；源码与 MinHook 保持在 `dll_guard/` 子目录。
`dll_guard/build/client.exe` 仅用于测试；编译缓存也留在 `build/` 并排除出发布包。
与软删除一致，发布用 DLL 和配套 manifest 纳入版本管理；原生源码变更后，重新编译、验证并一起提交更新。
测试客户端、调试文件及编译中间文件不提交。包资源只收 DLL、清单和许可证，不收客户端或 MSVC 中间文件。
构建使用 `cl.exe` / `link.exe`，静态链接 CRT；运行机器不需要安装编译器或额外的 VC 运行库。
`-Diagnostics` 可临时输出原生拒绝路径用于诊断；正式构建不带该参数。
MinHook 1.3.4 源码及许可证随源码保存。构建和运行不依赖旧 Box 服务。
应用打包直接使用仓库上述 native 目录中已验证且配套的 DLL 和 manifest。
`scripts/build-exe.ps1` 和直接运行 PyInstaller 都由 spec 校验文件存在、协议 4、
x64 PE 架构及 SHA256，再原样收集产物；缺失或校验失败立即停止，不自动编译、
不重写 manifest。打包机器无需安装 MSVC 或 Zig；只有原生构建环境需要 MSVC。
Python 包与冻结包按明确的发布文件清单收集 native 资源，不使用 DLL 通配符或收集原生源码目录；
临时 DLL、LIB/PDB 和编译缓存不入包。Windows spec 在冻结收集完成后再次校验输出 DLL/manifest。

## 已接入的执行路径

- DeepAdapter 装配 `RuntimeGuardManager`；实际 AbilityManager 调用点建立可信上下文。
  每次工具调用读取开关；调用 ID/会话来自 SDK 参数，不从模型输入或子进程环境取得。
  同时绑定外层 DeepAgent 和内层 ReActAgent 的执行入口，覆盖 Desktop 的常驻
  `start/send_input` 任务循环；审批通道及根请求来自逐轮 `InvocationContext`。
  `full.log` 中 `DLL Guard bound` 表示入口装配，`DLL Guard ready … pid=…` 表示真实进程注入就绪。
  权限快照按配置/会话 overlay 的文件指纹、环境变量、权限档位及受信任目录复用；
  每次检查指纹，不使用 TTL，变化后重新构建；完整策略哈希仅在有效状态变化时计算。
  同步文件/网络检查只取一次快照；可能挂起的程序/宿主判断返回后仍复核版本。
  审批目标通过既有 `tool_args.call_goal` 展示。
- Shell 普通、流式和后台，以及 Code 普通/流式共用启动适配。挂起启动后取得实际 EXE、
  加入 KILL_ON_JOB_CLOSE Job、判定程序、注入 DLL、检查就绪。子孙进程继续注入。
  所有执行加载固定的预编译 DLL；每次注入将 1028 字节配置放入导入表分配的第二页，
  DLL 初始化直接从本进程内存读取，子孙进程注入时复制同一配置。不复制 DLL、不写 `.cfg`，
  不创建执行目录，也不依赖或修改进程环境变量。协议 4 增加独立删除动作，与旧宿主/DLL 不混用。
  程序的本地未决结果通过 SDK 薄接口复用原宿主默认/云端决策，最终 ASK 才弹卡。
  显式 DENY 与实际 FileGuard exec 检查先于批准复用；未匹配批准时保留原判定，批准后的复核仍走同一链路。
  独立子程序检查点不污染父调用，宿主策略变化使执行批准失效；日志记录本地规则及最终决定。
- 后台工具返回后保留 Job 与审批通道，进程树退出或取消后回收；关闭时清理 pending、管道、
  进程与事件句柄。清理失败继续处理其他执行，并保留失败执行用于重试。
- IPC 校验 Windows 返回的客户端 PID 与 Job 成员关系，协议检查长度、序号及头部期限。
  请求上限为 128 KiB，覆盖 Windows 有效长命令行转换为 UTF-8 后的程序/参数/cwd；
  短请求复用栈缓冲，长请求按实际长度分配并释放，完整参数仍进入同一权限判定。
  `dll-runtime:` 回答在 Agent 准入前完成 Future；Web/Desktop 均不重跑工具。
  claw_desktop 零改动；服务端接续原版 Desktop 流式回答的输出标识及终帧，
  同时清理旧标识，并将取消映射回原任务。保存失败使用已有正文事件。
- 关闭态保留工具上下文装配，但不定位、导入或校验 native 包；真正启用并首次启动
  进程时才定位并验证 DLL。DLL/manifest 成功校验按两者文件指纹缓存，修改或缺失即失效。
- 文件真实路径与动作、实际程序、完整 URL、数值 IP/端口分别判定。使用现有权限快照、
  operation grants 和增量保存；DENY 优先、批准后复核、策略变化使临时授权失效。
  实际动作交给原权限流程；不另设目录禁写或设备白名单，也不绕过原有控制面、删除阈值及授权判断。
  解释器读取脚本按 read，实际 EXE 按 exec；保留可信来源工具名、别名及 Shell 语法。
  非文件设备、命名管道保留原 OS 行为；实际文件的 NT/卷名/GLOBALROOT 别名还原后使用同一 FileGuard。
- 同执行一次、同会话记住、永久增量保存和范围授权已接入。保存失败与当前操作批准分别通知；
  前置批准和后续命中的用户记住授权，按 session、调用、参数及策略快照消费一次；
  文件保留原 exact/parent 范围及动作；运行时与原审批共用 scope 默认规则，明确 allow 为 exact；
  命令只复用实际 Shell 计划及可完整核验的字面量 EXE/argv/cwd；不按 basename 放行后代，
  不由“批准脚本”推导其内部访问许可。变量、替换、通配符等不派生子命令许可。
  字面量 Bash 命令按 `cd`、`&&`/`||`、顺序、分组、子 shell 和管道追踪工作目录；
  已选 Bash 安装中的字面量 `bash/sh -c` 内联命令同样解析，子 shell 的目录变化不传播到父层。
  Git Bash 在切换目录后的 fork 续执行也绑定对应的 EXE/原 argv/可达目录，避免重复审批。
  SDK、会话及永久保存共用按授权 ID 原位更新、新项追加的合并函数；保存后同步实际快照。
  精确 URL 同时复用本执行内该主机的 DNS，其他路径/重定向/主机和 IP 端点仍独立检查。
  记住的 URL/domain 范围命中后，为本次具体 URL 的确切主机建立 DNS 许可，不授权整个 DNS 后缀或结果 IP。
  默认阻断时，若主机名命中显式允许规则，DLL 将同一进程紧随解析发起的 TCP/UDP 连接与宿主核实的地址关联。
  每个候选地址供一次新套接字关联，窗口为 10 秒。后续收发按套接字关联的主机名和当前策略判定，显式 IP 规则优先。
  “允许一次”若批准的是 DNS 查询，只授权解析。用户需要允许后续主机连接时，可在 `urls` 中为该主机配置 `allow`。
  工具实际连接的地址须出现在宿主的解析结果中。同一进程在窗口内连接相同地址时，套接字层只能按地址匹配。
  根进程匹配剥离宿主 `root_command_approved` 标志，仍精确比较 exe/argv/cwd；
  命令工具集合含 `pwsh`。保存若只新增本次 grant（含 compose revision 更新），
  保留同次执行内其他临时批准；其他规则、宿主版本或授权撤销变化仍清空旧批准。
  异步宿主决定返回后复核策略版本、执行状态及进程归属，变化时拒绝旧结果；项目执行配置只复用精确的一次批准。

## 原生支持范围

- 文件：NtCreateFile/NtOpenFile、NtDeleteFile、NtSetInformationFile 的删除、大小、属性、
  重命名/链接类变更；源和目标分别进入一次批量判定。DeleteFileW/RemoveDirectoryW
  位于软删除外层，判定早于归档副作用。软删除内部调用只在受控同步调用栈内处理。
  目录 FILE_TRAVERSE/列举/元数据读取映射 read，FILE_DELETE_CHILD 映射 delete；
  文件 FILE_EXECUTE 保持 exec，目录写入与显式 deny 不放宽。
- 协议 4 文件动作位为 read=1、write=2、exec=4、delete=8；删除仍通过 FileGuard write
  策略检查 DENY，但写入授权不能匹配删除动作。重命名检查源 delete、目标 write；链接保留 write 检查。
- 新审批生成独立的文件资源凭据，允许同一范围、同一动作跨工具和脚本复用。
  命令身份使用 SDK 的统一版本 2 结构：实际 EXE、方言、工作目录和有序参数。
  声明式 CommandSchema/OptionSpec 描述选项取值及路径角色；新增命令不修改匹配/保存逻辑。
  Bash 已登记 rm/unlink、cat/head/tail/wc/ls、cp/mv、mkdir/touch、grep；PowerShell 已登记
  Get-Content/Set-Content/Remove-Item/Copy-Item/Move-Item 的显式路径参数。
  只对已识别路径做相对/绝对路径归一化；文件与目录目标不混为一种操作。
  全部开关、值和参数顺序保留：rm 与 rm -f、head -n 1 与 head -n 2、cp A B 与 cp B A 不等价。
  未登记命令按完整字面 argv 匹配，不猜测哪个参数是路径；未知选项取消该次路径推导。
  变量、通配符、复杂表达式和无法确认的 Shell 状态保留原审批。PowerShell 数组、表达式、
  带引号的参数开关及停止解析标记不作为普通 argv 归一化。
  DLL 实际 argv 使用宿主限定、任务隔离的入口，禁止作为 Shell 文本再次改写路径或展开。
  Swarm 在运行时启用 ShellGuard 的 cross_tool_restrictions：命令 DENY/ASK 覆盖全部
  已登记 Shell 工具，兼容旧桌面只保存 Bash/终端工具名的规则，不修改桌面和持久化配置。
  限制规则同时检查完整程序路径、basename 及 Windows 去 .exe 的名称视图；参数逐项引用，
  保留取值、边界和顺序，原生参数直接来自 DLL，不经过 Shell 再解释。
  ALLOW 规则与审批凭据不使用这些扩展视图；精确规则不会把不同选项或额外参数视为等价。
  PowerShell 的启动失败重试可能额外携带程序路径参数；这种实际参数变化保持不同，
  需要覆盖参数变体的限制应使用明确的正则/通配模式，不删除参数来伪造等价。
  文件资源授权只覆盖路径与动作，不再解除命令级 ASK；程序 exec 权限仍独立检查。
  目录复制、递归和条件写入不猜测额外文件效果；脚本中新增的真实资源仍按策略检查。
  脚本内部语言函数/内建命令没有独立程序启动事件，仍按实际文件/网络效果检查，
  不声称逐条审查脚本内部参数。启动脚本也不代表批准所有子程序。
  文件重定向保留在所属子命令，其他静态子命令可独立复用；改变重定向目标须重新审批。
  显式 DENY、控制面保护及批量删除阈值先于新的资源/语义复用。删除不提供父目录扩展范围。
  既有精确命令凭据及旧 rm 专用身份保留原文字面匹配，不自动迁移为更宽授权。
  PowerShell 单条字面量外部命令向实际 EXE/argv/cwd 传递本次审批；动态表达式和复合脚本不推断。
  宿主 CLAW_GIT_EXE 指定的 Git 启动器可传递至同一安装内已知 mingw/ucrt 目标，参数和目录保持一致，
  目标仍检查 DENY/exec；不按同名程序扩展至其他安装，不修改持久化授权。
- 程序：CreateProcessInternalW 捕获实际 EXE/参数/cwd 并挂起注入。Shell 内建命令没有独立
  EXE 事件，其真实文件和网络效果仍由相应入口判断。
  Python `exec`/`runpy` 同样不创建 OS 子进程，因此没有新的程序启动事件；读取脚本及其后续
  文件/网络操作仍经过相应钩子。此层不逐条审查解释器内部的语言函数调用。
- 网络：同步/异步 WinHTTP HTTP/HTTPS 与逐跳重定向；应用回调设置/清除不移除 Guard 回调。
  connect/WSAConnect、send/WSASend、sendto/WSASendTo、ConnectEx 检查 IPv4/IPv6 TCP/UDP。
  WinHTTP/WebIO 内部 DNS/传输归属已批准的 URL 请求，只复用默认决策，保留显式 deny/ask。
  不产生一般 IP 许可；独立 socket 及应用回调内的连接仍交给 NetGuard。
- 域名：getaddrinfo、GetAddrInfoW、GetAddrInfoExA/W、gethostbyname、DnsQuery_A/W/UTF8、
  DnsQueryEx（请求版本 1～3），含异步准入。域名由系统调用参数上报，复用既有 NetGuard 的域名模式、
  默认值与组合策略；不修改原三个 Guard。域名/URL/端点分别检查，域名批准不兑换 URL 或结果 IP 许可。
  curl 参数临时补丁已删除；curl 配置文件、Python 和 PowerShell 均有真实域名与 HTTP 流量测试。
- HTTP 代理：从实际发送数据提取 HTTP 绝对 URL、HTTPS CONNECT 目标，交给同一 NetGuard；
  支持分片 send 与 WSASend 散射，不按命令行识别应用。拒绝前可能已连接代理并发送不完整行，
  被拒目标的完整请求不送达代理，不将代理连接允许转换为远端域名或一般 IP 允许。
- 共用规则：localhost/127.0.0.1 保留为内置 allow，即使 defaults 为 deny 也可命中；
  显式 deny 优先，ask/allow 的来源优先级保持原组合策略。::1 未增加内置条目。
  公共 CA 的 PEM 按 defaults 读取；内置私钥命名 *key*.pem、*private*.pem 及凭据目录保护保留。
  用户/云侧显式 CA/PEM deny 仍生效，TLS 校验保持开启，不按文件内容识别私钥。
- 运行时兼容：真实 CMD、PowerShell、MSYS、Python、后代与软删除共存已测试。
  设备和 IPC 不冒充文件资源；文件别名还原后仍按已有规则检查，OS 权限不变。
- PE 导入路径使用系统 ANSI 代码页，中文安装目录和两层后代已验证；无法无损表示的路径
  明确失败。当前只支持 x64 PE。

## 验证与发布边界

2026-11-03：已使用 MSVC 19.44 + Windows SDK 10.0.26100 重新生成协议 3 DLL、manifest 和测试客户端。
移除 `DisableThreadLibraryCalls` 以保留静态 CRT 所需的线程通知；文件 Hook 使用的 NTDLL 查询函数
在初始化时解析一次，避免访问文件时反复进入 Windows appcompat 加载器而死锁。
本轮 Guard 相关单测 242 项、分组原生集成测试 265 项通过（启动/并发/子进程 13、
文件/域名 121、兼容 35、工具/软删除/审批传输 96）。并发测试禁止执行期
创建/复制/写入/删除临时文件，并确认固定 DLL 的内容及修改时间不变。
日志保存在 `.pytest_cache/dll-memory-bootstrap/`。当前 DLL SHA256 为
`f3acdc26db806bda72b41ede713c2328ad203c54e40bb93445be552245b31c1c`。
以下旧回归数量为历史记录，不与本轮累计。

兼容修复完整回归基线 423 项通过，其中本轮兼容专项 35 项真实进程用例、既有域名专项 68 项；Ruff、定向 Pylint 通过。
localhost/127.0.0.1 条目保留为 allow 后，定向网络权限/出站回归 90 项、真实进程回归 19 项通过；
报告为 `.pytest_cache/dll-loopback-allow-unit.xml`、`.pytest_cache/dll-loopback-allow-process.xml`，未重复全套。
兼容专项覆盖目录遍历/列举/元数据与读写/执行 deny、实际 CA 加载、私钥命名与显式 CA deny、
IPv4/IPv6/localhost 默认及显式 deny、requests 环境代理的 HTTP/HTTPS、分片/散射 CONNECT、
TLS 验证失败，以及 WinHTTP 直连/代理的显式 IP deny。兼容与原生资源合计 83 项通过。
真实进程测试覆盖 11 种解析 API 形式的 ALLOW/DENY/ASK，及同步/异步兼容、数值解析、Unicode、
子进程继承、撤销、超时、取消和同 PID/TID 原地继续。curl 配置文件中的淘宝域名拒绝在解析处生效；
本机 HTTP 服务验证 curl、Python、PowerShell 的允许流量与拒绝时零请求，且域名许可不扩大为 IP 许可。
原 Guard/SDK 权限及上下文回归 1053 项通过、1 项跳过，安全配置组合 34 项通过。程序默认链有 12 项真实 Shell/Code 双轮执行测试，
覆盖默认放行、明确 ASK/DENY、文件执行拒绝及云端各结果；审批复用新增 19 项真实进程场景，
包含原删除规则、未知后代、实际文件访问、精确 URL/DNS、重定向/端点和软删除共存。
同配置对照覆盖工具名/别名与 Shell 语法、完整策略和删除阈值、NetGuard action 格式与默认值、
文件别名、命名管道与设备，以及同步/异步 WinHTTP 允许/拒绝/审批、重定向和独立 socket 隔离。
本轮生产逻辑只改既有 Swarm bridge 和 guard.c/network.c，SDK 只改共用 builtin_rules.yaml；
程序使用完整权限入口及可信文件动作，网络直接复用同一 NetGuard。无新增产品模块，
原三个 Guard、既有控制面规则、Desktop、软删除 DLL 均不改，Guard DLL 已重建。
最终完整回归 423 项通过，结果保存在 `.pytest_cache/dll-compat-regression.log` 和同名 XML；
SDK 报告为 `.pytest_cache/dll-compat-sdk-final.xml`，安全配置报告为 `.pytest_cache/dll-compat-compose.xml`。
实际安装技能目录的 cd 及原托管 Python 的 CA 读取、SSL 加载在 DLL 开/关条件均成功，未复制技能。
结果为 `.pytest_cache/ppt-io-builtin-results.json`，不代替完整 PPT 云端生成验收。
仍保留偶发 PowerShell 启动及长时间压力验收项。

当前 Guard DLL 已重建，完全退出并重启源码应用以加载 Python 改动及新 DLL。
manifest 协议 4 可阻止新宿主加载缺少域名防护或独立删除动作的旧资源。
wheel/冻结包共享资源定位此前已有冒烟证据；本轮不将其视为当前完整安装/升级验收。

域名覆盖限于实际调用上述系统 API。自带解析器/DoH、应用缓存、curl 内建 localhost 或手工地址映射、
  SOCKS/加密代理/HTTP2 CONNECT 及原生 syscall 不保证能取得域名，仍有原 IP/端点检查。
  HTTP 明文代理的上述请求形式按请求目标域名检查。
未覆盖栈不承诺完整 URL 可见。审批前已有句柄/连接不追溯撤销，
文件判定与内核打开之间仍有用户态竞态。本模块不提供内核强隔离。

完整产品界面点击、重连、安装升级和长时间压力仍需验收。具体结论与原有证据见
仓库上级 `docs/dyna/方案一_DLL运行时Guard实现方案.md`。
