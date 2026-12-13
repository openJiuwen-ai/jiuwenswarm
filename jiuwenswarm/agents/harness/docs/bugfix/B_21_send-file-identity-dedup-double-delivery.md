# SendFileToolkit 去重键路径别名不归一 + 收尾"改版可重发"语义叠加导致同一 PPT 双发

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_21 / send-file-identity-dedup-double-delivery |
| 关联模块 | `jiuwenswarm/agents/harness/common/tools/send_file_to_user.py`、`jiuwenswarm/agents/harness/common/rails/turn_finalizer_rail.py`（候选集消费） |
| 归档日期 | 2026-12-13 |
| 关联 spec | [[S_28]]（新增，本修复确立的契约） |
| 外部材料 | 26.12.1 移动端问题单 BUG20261212438033（一次发送 2 个 PPT）；agent 日志 L32377/L32420/L32427/L32640/L32655/L29068；任务详情 sharegray 链接见问题单 |
| 发现渠道 | PPT 交付物问题单专家团交叉定位（2026-12-13）：两独立 worker 分别定位到两机制，主会话读代码仲裁确认双因并存、各自独立充分 |

## 复现场景

26.12.1 构建单请求内（req `336e66c8…`）：15:47:19 模型显式 `send_file_to_user` 发送 pptx，路径为沙箱别名 `/home/service/.jiuwenswarm/.../workspace/20261212_071611_000/INSPIRE…pptx`（`delivered=1`，去重注册表记 `/home/...` 键）；15:47:22 服务端给该文件首页写入 textbox marker（文件字节变化）；15:47:57 TurnFinalizerRail 收尾计算交付候选集，产物登记侧以宿主别名 `/data/chats/chat1/...` 命中该文件——去重两级全部放行（第二次 `跳过重复=0`），直发第二次（`delivered=1`）。用户收到 2 个相同 PPT。

## 根因（双因并存，各自独立充分，修一不可）

1. **去重键是纯字面 abspath**：`_normalize_sent_file_path` 只做 `abspath + 斜杠归一 + lower`，不解析挂载别名、不比对 inode。同一物理文件的两条命名空间路径（模型侧沙箱视图 vs 产物登记侧宿主视图）归一为两个键——首推登记 `/home` 键，收尾查询 `/data/chats` 键未命中，`_partition_sent_files` 与 `resolve_delivery_candidates` 的去重双双失效。
2. **"改版后可以重发"版本语义无同请求边界**：`resolve_delivery_candidates` 按投递回执记录整体相等判版本（且 `resolve_delivery_candidates` 的比对完全不带 source/task 边界；`_partition_sent_files` 的同版本判定也只在同 source+task 时生效），marker 改写后 sha256/mtime 变化 → 判为"改版"→ 放行重发。系统侧后处理改写（marker/水印）与用户侧真实重生成在该语义下不可区分。

两因的成立性经当前代码核验：日志中首推键为 `/home`、直发键为 `/data/chats`（因 1 实际生效）；若键归一后版本比对仍会因 marker 变化放行（因 2 独立充分）。

## 修复口径

1. **去重键文件身份键组化**：`_file_keys` 返回 `rp:{realpath}` + `dev:{st_dev}:{st_ino}` 双键，**任一键命中即同一已登记文件**；注册表键、版本比对双方的路径匹配统一走键组（S_28 不变量 1）。realpath 键补"原子替换式改写（inode 变化）"场景。
2. **同请求单次投递闸**：首推时以发送时的请求 id 打伴生标记；同请求内身份命中即跳过，与版本无关（S_28 不变量 2）。收尾直发与显式发送同处一个请求生命周期，闸直接命中。
3. **跨请求版本比对改为内容版本三元组**：`(size, mtime_ns, sha256)` 相等才算同版本；比对双方按身份键组匹配，废除整 dict 相等（S_28 不变量 3）。跨回合"改版后可以重发"语义保留。
4. TurnFinalizerRail 不新增第二套去重（S_28 不变量 4）——候选集经修复后的 `resolve_delivery_candidates` 自动排除。

## 检视修复（2026-12-13，PR #12340 检视意见）

首版实现经 PR 检视（atomgit-bot P2 ×2 + 人工确认）补齐两处：

1. **双键身份**（检视意见：inode 单键对原子替换式改写不设防 / inode 复用误吞新交付物）：`_file_keys` 双键（realpath 别名键 + inode 键），任一命中即去重；同请求闸仅在 inode 键命中（别名访问）时校验登记 realpath 路径仍在盘上——别名共存则命中，已删除视为 inode 复用放行。S_28 边界 case 表补齐替换式改写、inode 复用（同路径 / 异路径）三种情形。
2. **请求 id 来源可信化**（检视意见：`_current_send_request_id` 只读 ContextVar，原生交互模式下回合任务读不到 → 闸恒失效）：三级来源——调用方显式传参（`send_file` 解析出的 `route.request_id` 显式传入 `_partition_sent_files` / `_mark_files_sent`）→ ContextVar → 会话态路由镜像（`_current_send_request_id(session)` 回读 `_send_file_route_from_session`，与 `_registry_session_id` 同源）；`resolve_delivery_candidates` 经 `session` 参数取镜像。补 ContextVar 未绑定场景用例。
3. 顺带：`resolve_delivery_candidates` 内局部变量 `requests` 更名 `request_marks`——ruff ASYNC210 把 `requests.get` 误判为 HTTP 库同步调用，CI 静态门禁失败（PR #12340 UT 唯一失败项）。

## 第二轮检视修复（2026-12-13，PR !12340 重新检视）

skill_turbo 修复拆分后本 PR 收窄为 send_file 单修复，第二轮检视意见逐项闭环：

1. **Python 3.11 SyntaxError（KevinLLLove CR-1，Must Fix）**：`_file_keys` 的 realpath 键在 f-string 表达式内做 `.replace('\\', '/')`——表达式含反斜杠为 3.12+（PEP 701）语法，CI 解释器 3.11.5 编译失败、模块无法导入，UT 997 失败 / 629 error 全部由该单一错误连锁产生。修复：realpath 先算后拼。本机 3.11.4 `py_compile` 验证。
2. **存活校验大小写与配对（KevinLLLove CR-2，Must Fix；同源 openjiuwen-AIReview R2-001）**：原实现用小写化的 rp 键做 `os.path.exists`——大小写敏感 FS 上含大写字母的登记路径恒判不存在，挂载别名场景（本单生产路径）退回双发；且取"本请求全部 rp 键"任一存在即命中，多文件同请求下 inode 复用会被其它文件的存活状态误拦。修复：新增伴生表 `_SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION` 登记时按键留存**原大小写 realpath**，存活判定经独立出口 `_registered_path_alive` 且**只查与命中 inode 键配对登记**的那条路径。
3. **投递目标维度（KevinLLLove CR-3，Should Fix）**：注册表原不记录投递目标——跨请求把同一文件发往新 `target_channels`（如 web 已发、再发 IM）被同版本闸拦截，新目标端收不到文件。修复：新增伴生表 `_SENT_FILE_DELIVERY_TARGETS_BY_SESSION` 按身份键累计已投递目标，`_partition_sent_files` 增 targets 参数，同版本跳过前经 `_targets_covered` 比对目标覆盖（缺一即放行）；未显式指定目标（默认全渠道路由）不参与比对，B_21 同请求闸不受影响。S_28 不变量 3 扩展目标维度。
4. **CI 收敛**：UT 首次绿跑暴露 `test_execution_contract.py::test_confirmed_send_repairs_missing_ledger_on_dedup_without_resending` 与同请求闸的语义冲突——该用例"改版重发"步骤复用同一请求 id，恰落在闸的拦截面内；按 S_28 不变量 2（同请求内改写一律拦截，系统 marker 改写正是本单根因二要封死的路径）修正用例：真实重生成步骤换新请求路由（生产 toolkit 按请求刷新），同请求闸语义不变。另清零新增行 ruff 命中（F401/I001/SIM201），并修复 openlibing 静态检查唯一报项——G.CTL.03（`_partition_sent_files` 的 if 含 4 个布尔表达式超上限 3，CR-3 目标条件所致）：同版本判定提为局部变量、与目标覆盖闸拆开。

回归用例（先红后绿）：`test_gate_liveness_uses_original_case_registered_path`（大小写敏感存活模拟，旧代码缺伴生表机制无法运行）、`test_inode_reuse_gate_scoped_to_paired_registration`（多文件 + inode 复用，旧行为 gate 误命中由检视期独立复现脚本证实）、`test_cross_request_new_target_channel_is_delivered`（新目标放行 / 覆盖跳过 / 并集累计）。

## 顺带发现（未在本单修）

- `[artifact-detect] artifact hook failed 3 times, give up: /data/chats/...`（agent 日志 L29068/L6062）：产物检测 hook 对宿主别名路径连续失败后放弃，独立缺陷，待单独立项。

## 验证

- 复现原故障的用例（先红后绿）：`tests/unit_tests/test_send_file_session_dedup.py` 新增身份/请求闸用例；`tests/unit_tests/agentserver/test_send_file_direct_delivery.py` 新增"同请求 marker 改写后候选集排除"用例（修复前：候选集含该文件 → 直发第二次；修复后：候选集为空）。
- 回归：既有会话去重、直发、TurnFinalizerRail 全套测试。
