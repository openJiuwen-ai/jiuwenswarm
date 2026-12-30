# SendFileToolkit 会话级去重与交付候选集契约（send-file-dedup-and-direct-delivery）

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_30 / send-file-dedup-and-direct-delivery |
| 关联模块 | `jiuwenswarm/agents/harness/common/tools/send_file_to_user.py`（`_SENT_FILE_PATHS_BY_SESSION` / `_SENT_CONTENT_BY_SESSION` / `_INFLIGHT_CONTENT_BY_SESSION` / `_partition_sent_files` / `_collapse_same_content_paths` / `resolve_delivery_candidates`）、`jiuwenswarm/agents/harness/common/rails/artifact_delivery.py`（交付判定的纯函数与模型调用）、`jiuwenswarm/agents/harness/common/rails/deep_artifact_delivery_rail.py`（Flash 与 Deep 共用候选和回执处理）、`jiuwenswarm/agents/harness/flash/rails/flash_artifact_delivery_rail.py`（Flash 组合类）、`flash/rails/flash_turn_guard_rail.py`（主会话一次性提醒）、`jiuwenswarm/agents/harness/common/prompt/prompt_builder.py`（文件发送提示） |
| 最近一次修订日期 | 2026-12-29 |
| 关联 bugfix | [[B_21]]（文件身份去重 + 同请求单次投递闸）、[[B_25]]（已投递文件改名后补发）、[[B_26]]（同内容异名副本收敛 + 并发预占/失败释放）、[[B_41]]（判定调用改为流式） |

## 范围 / 边界

### 本规约管什么

- 会话级发送去重注册表（`_SENT_FILE_PATHS_BY_SESSION` 及其伴生的请求标记表）的键语义、判定顺序与生命周期。
- 会话级内容指纹账本（`_SENT_CONTENT_BY_SESSION` / `_INFLIGHT_CONTENT_BY_SESSION`）与 `_collapse_same_content_paths` 的同内容异名副本收敛规则（单调用内、同请求跨调用、并发预占、失败释放）。
- `resolve_delivery_candidates`（交付候选集 = 本回合产物登记 − 推送回执）的排除规则，含内容指纹收敛与 inflight 过滤。
- 交付候选集的消费方（Flash / Deep 交付守卫）经上述函数获得候选集的间接契约（rail 自身不实现第二套去重）。`TurnFinalizerRail` 不做文件交付：没有系统直发，也没有改名补发。
- `send_file` 三条投递分支（OBS / 分布式 / push）在内容收敛后的实际发送数量与终态结果提示契约。

### 本规约不管什么

- 推送通道本身（PushRegistry / OBS / file_transfer，见各自模块文档）。
- 云端 relay 侧的帧队列与终态聚合（平台责任，仓外）。
- 执行契约（`execution_contract`）的记账语义（skill_turbo 域 [[S_14]]）。
- 模型是否复制产物的提示词策略细节（归 [[B_26]] 与 prompt_builder；本 spec 只约束工具层兜底）。

## 不变量

1. **去重键 = 文件身份键组，不是路径字符串**：注册、查询、版本比对统一经 `_file_keys(path)` 返回的身份键组——`rp:{realpath}`（realpath 别名键，不随 inode 漂移）+ `dev:{st_dev}:{st_ino}`（stat 可得时追加）；**任一键命中即视为同一已登记文件**。inode 单键不设防两类场景：原子替换式改写（写临时文件后 `os.replace`，inode 变化）会漏判双发；inode 复用会误吞新交付物——realpath 键补前者，闸的存活校验补后者（不变量 2）。同一物理文件经不同挂载别名（如沙箱内 `/home/service/...` 与宿主 `/data/chats/...`）访问时必须归一；纯字面 abspath 键会让两条投递通道互不可见（[[B_21]] 根因一）。
2. **同请求至多投递一次（身份粒度）**：首次成功投递时以发送时的请求 id 打伴生标记；同请求内的任何后续发送/直发尝试，只要身份命中即跳过，**与文件内容是否被改写无关**（含替换式改写）。请求 id 取可信路由，三级来源：调用方显式传参（`route.request_id`）→ 请求级 ContextVar（`send_file_request_context`）→ 会话态路由镜像（原生交互模式下回合任务读不到 ContextVar，同 `_registry_session_id` 既有事实）；仅 inode 键命中（别名访问）时，须与该 inode 键**配对登记**的原大小写 realpath 路径仍在盘上——登记时按键留存原路径（`_SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION`），不得由小写化键反推（大小写敏感文件系统上小写串恒不存在，[[B_21]] 第二轮 CR-2）；别名共存则命中，配对登记路径已删除视为 inode 复用，放行新交付物。存活校验不得取本请求其它登记路径的存活状态代替——多文件同请求下会把 inode 复用的新交付物误判成已投递。交付候选集的解析（`resolve_delivery_candidates`）与模型显式发送发生在同一请求生命周期内（适配层在流结束后的 finally 才重置请求上下文），已由模型投递的文件不再进入候选集。
3. **跨请求按版本与目标放行**：不同请求间的重发先按文件版本比对——`(size, mtime_ns, sha256)` 三元组与原始回执或已验证的 Flash 发送后处理版本相等，视为同版本（跳过，返回下载链接提示）；版本变化视为"改版后可以重发"（设计意图：内容真实重生成场景）。同版本跳过还需目标维度覆盖：本次显式 `target_channels` 非空时，须全部出现在该文件已投递目标中（按身份键累计，`_SENT_FILE_DELIVERY_TARGETS_BY_SESSION`），缺一即放行——同文件发往新目标必须可达，新目标端收不到文件比已投递端多收一份更不可接受（[[B_21]] 第二轮 CR-3）；未显式指定目标（默认全渠道路由）不参与比对，维持既有跳过行为。版本比对取自投递回执或对应后处理快照（`capture_delivery` 的 `_file_record`），比对双方按身份键匹配，禁止整 dict 相等比较（路径别名会让同文件的两个记录永远不等）。
4. **候选集与工具去重同源**：交付候选集经 `resolve_delivery_candidates` 计算，与 `SendFileToolkit.send_file` 的 `_partition_sent_files` 消费同一注册表与同一套判定；同内容收敛复用同一 `_collapse_same_content_paths`（`resolve_delivery_candidates` 为 `force=False, reserve=False` 的只读过滤）；禁止在 rail 侧另建第二套去重（单一真相源）。
5. **`force=True` 只放行同一文件身份/版本重发，内容副本不旁路**：显式 force 重发只跳过同一文件身份/版本的重复投递保护（用户明确要求重发同一文件场景）；内容指纹收敛在 `send_file` 中无条件执行，force 不得放行同内容异名副本，也不得放行当前请求 inflight 的同内容并行副本。同一次 force 调用混合 `[副本, 原件]` 且原件为当前请求已登记身份时，只保留并重发原件、副本进入 `copy_skipped_files`。
6. **注册表生命周期随会话**：`clear_sent_files_for_session` 必须同时清理主表、请求标记表、原路径表、目标表，以及 `_SENT_CONTENT_BY_SESSION` / `_INFLIGHT_CONTENT_BY_SESSION`（内容表清理在 `_CONTENT_LEDGER_LOCK` 内）；登记对象"更换"（对象身份不同）即本次新投递。
7. **已投递文件改名后不再由系统补发**：用户的文件卡片绑定发送时的路径，原路径消失后旧卡片打不开属于预期，由客户端提示；改名后的文件依赖提示词约束模型用新路径重新发送（[[B_25]] 的收尾补发已于 2026-12-17 随 `TurnFinalizerRail` 的文件交付逻辑一并移除）。
   - **为什么不能只靠产物登记**：flash / code 的产物检测按命令输出提取路径并以 mtime 过滤，`mv` 不更新 mtime，天然看不到改名。
   - 曾用于识别改名的 `find_moved_deliveries` / `moved_file_lookup` 及其版本快照表已于 2026-12-17 一并删除（无调用方）。
8. **内容指纹收敛（单调用 / 同请求 / 收尾三入口同源）**：内容指纹只取 `(int(size), sha256)`，要求 `size > 0` 且 `sha256` 非空；0 字节或无法读取的文件不生成内容指纹、不参与内容去重（各自独立保留）。key 不包含 `mtime_ns` / 路径 / 文件名。同一调用内同内容异名路径只保留一份代表（代表选择：`force=True` 且当前请求已登记该路径文件身份时优先该已登记身份路径，否则组内首个），其余进入 `copy_skipped_files`（不调用 `_record_confirmed_delivery`、不写入任何注册表）。同一请求跨调用复用 `_SENT_CONTENT_BY_SESSION`：按会话维护 `request_id -> 指纹集合` 多请求槽（每会话保留最近 `_SENT_CONTENT_MAX_REQUESTS_PER_SESSION=128` 个请求槽，超出按插入序淘汰最旧请求），只比对当前 `request_id` 对应槽；同会话多个请求交错时互不覆盖（R1 投递后 R2 写入另一文件，R1 仍能识别自身已投递内容指纹）；`request_id` 为空时只做单次调用内收敛，不查/不写跨调用内容表；不同请求的同内容文件放行。
9. **内容账本并发与失败释放**：`_CONTENT_LEDGER_LOCK` 使用 `threading.Lock`；所有内容账本临界区为纯同步函数、内部不含 `await`（锁内不覆盖上传/推送网络等待）；`_collapse_same_content_paths` 在锁内完成“判定 + inflight 预占”（`_INFLIGHT_CONTENT_BY_SESSION[sid][fp] = request_id`），`reserve=False` 时只读。同请求同内容并行调用第二个看到 inflight 命中即整组跳过；`send_file` 用 `try/finally` 对异常 / `CancelledError` / `AbortError` / 投递失败调用 `_release_inflight_fingerprints` 只释放本次调用持有的预占；仅成功投递路径经 `_mark_files_sent → _register_content_fingerprints` 登记内容表，失败/部分失败中的失败路径不登记内容指纹。
10. **内容副本跳过结果语义**：`valid_files` 因身份跳过与内容副本均被清空且无缺失文件时返回 `build_terminal_tool_result`（不出现 `[ERROR]`），消息含“文件已在本次会话发送过”与/或“已检测到同内容副本，仅发送首份；无需重复调用。”；部分保留时成功数量只使用收敛后实际发出的数量（push 用 `len(valid_files)`、OBS 用上传成功数、分布式用 `success_count`）。**成功结果**在三条通道统一追加 `_COPY_SKIP_NOTICE`（“已检测到同内容副本，仅发送首份；无需重复调用。”）；**发送失败结果**（以 `[ERROR]` 开头或未实际发出文件，如 push 返回 0/抛异常、OBS 写入对话流失败、分布式失败）改为中性提示“已合并同内容副本；重试时只需发送：<保留文件名>”，**不得出现“无需重复调用”**，避免模型因矛盾提示放弃重试；不提示任何绕过方式，也不提供绕过参数。

## 判定顺序（`_partition_sent_files` / `resolve_delivery_candidates` 共同语义）

```
key = 文件身份(path)
previous = 注册表[key]
previous 不存在             → 进入内容指纹收敛
同请求标记命中              → 默认跳过；Flash 提醒只读复核已改稿路径，继续比对版本
receipt 缺失（无法验版本）  → 跳过（保守去重，沿用历史行为）
匹配原始版本或后处理版本，且目标已覆盖 → 跳过（不重复投递）
否则                        → 进入内容指纹收敛

内容指纹收敛（send_file 无条件 reserve=True；resolve_delivery_candidates 只读 reserve=False）：
fp = (size, sha256)（仅 size > 0 且 sha256 非空时存在；无 fp 各自保留）
同调用内按 fp 分组，每组选一个代表路径（force 且当前请求已登记身份时优先该路径，否则组内首个）
同请求 inflight 命中 fp        → 整组进入 copy_skipped
当前请求内容表已有 fp           → 仅当 force 且代表路径是当前请求已登记身份路径时放行代表；否则整组进入 copy_skipped
request_id 为空                 → 不做跨调用内容表比对/预占，只收敛单调用内副本
跨请求（request_id 不同）       → 不比对内容表，放行
保留代表时 reserve=True 且 fp 存在 → 写入 inflight 预占
```

## 边界 case

- 首推路径 A（沙箱别名）+ 收尾候选路径 B（宿主别名）+ 首推后文件被系统改写：身份键组命中 → 同请求闸命中 → 不直发（BUG20261212438033 场景）。
- **替换式改写**（写临时文件后 `os.replace` 覆盖同路径，inode 变化）：realpath 别名键不变 → 同请求闸仍命中（单靠 inode 键会漏判双发，[[B_21]] 检视修复）。
- **inode 复用·同路径重建**（删除已投递文件后同路径新建，复用 inode）：realpath 键命中 → 同请求闸仍命中（同请求同路径至多投递一次的语义不变）。
- **inode 复用·异路径新文件**（登记路径已删除，新路径文件复用 inode）：仅 inode 键命中且配对登记的原大小写路径已不在盘上 → 闸不命中，新交付物放行，不被静默吞掉（[[B_21]] 检视修复）。
- **大写路径 + 别名访问 + 同请求改写**：登记路径含大写字母时存活校验取原大小写登记路径（非小写化键反推）→ 命中 → 不直发；小写串在大小写敏感 FS 上恒不存在会把该场景退回双发（[[B_21]] 第二轮 CR-2）。
- **inode 复用·多文件同请求**：A、B 同请求投递后 A 删除、C 复用 A 的 inode → 只查 A 的配对登记路径（已删）→ 放行 C；不得因 B 仍在盘而误拦（[[B_21]] 第二轮 CR-2 / AIReview R2-001）。
- **跨请求同版本 + 新 target_channels**：web 已投后同版本显式发 feishu → 目标未覆盖 → 放行投递；目标已覆盖 → 跳过；目标按身份键累计并集（[[B_21]] 第二轮 CR-3）。
- 跨回合用户要求"再发一次"（同版本）：身份命中 + 版本三元组相等 → 跳过 + 下载链接提示（与既有良性跳过文案一致）。
- 跨回合文件真实重生成（同路径新内容，无论原地写还是替换式写）：身份命中 + 版本变化 → 放行重发。
- 文件已删除：`capture_delivery` 无法取记录 → 不进候选集（既有行为，不变）。
- stat 失败（文件此刻不存在但注册表有历史项）：身份键组只剩 realpath 键，按键比对。
- **同一回合内改写和改名先后发生**：改写发生在改名之后时，新文件 mtime 已更新，走产物登记与交付判定；其余依赖提示词约束模型重新发送。
- **改名又改回原路径**：卡片恢复可用，无需重发。
- **复制并保留原件**：原卡片仍可用，不算改名；是否发送副本由模型或既有候选集流程决定。
- **大小写敏感文件系统上只改文件名大小写**：`rp:` 键不区分大小写，去重会视为同一文件而跳过补发，依赖提示词。
- **进程重启后改名**：投递回执在内存中，重启前投递的文件查不到，同样依赖提示词。
- **同调用同内容异名副本（含 force=True）**：内容指纹相同 → 仅保留首份，副本进 `copy_skipped_files`，三通道均只下发 1 个文件并追加副本跳过提示（[[B_26]]）。
- **同请求跨调用同内容异名副本（含 force=True 的副本）**：`_SENT_CONTENT_BY_SESSION[sid][request_id]` 当前 request_id 槽命中该 fp；不同路径无已登记身份 → 整组跳过并返回终态提示，不发 `[ERROR]`。
- **同会话请求交错**：R1 投递 deck X → R2 同会话投递另一文件 Y → R1 再发同内容异名副本或 R1 收尾 `resolve_delivery_candidates`：内容表按 request_id 分槽保存，R1 槽仍保留 fp(X)，副本被跳过，不得因 R2 写入而覆盖丢失（[[B_26]] 检视修复）。
- **同文件 `force=True` 重发**：内容表 fp 命中当前请求，但代表路径是当前请求已登记身份的同一文件 → 允许重发（保留既有能力）；混合 `[副本, 原件]` 时优先原件、副本跳过。
- **同请求并行两次 send_file（各带一个同内容异名文件）**：第一个调用在锁内预占 inflight 后等待上传/推送；第二个调用看到 inflight 命中整组跳过；总 `send_push` 仅 1 次。第一调用失败/取消时 `finally` 释放预占，后续可重试。
- **失败/部分失败**：push 返回 0 / 异常、OBS 全失败或部分失败、写入流失败、`CancelledError` / `AbortError` → 未成功路径不写内容表、预占在 `finally` 释放；仅成功路径登记内容表。
- **0 字节文件 / 无法读取文件**：指纹为 None，不参与内容去重，多个同扩展名空文件仍各自发送。
- **`request_id` 为空**：只做单次调用内收敛，两次独立调用不因空 request 互相拦截。
- **跨请求同内容**：内容表只比对当前 request_id → 新请求允许发送同内容文件。
- **混合身份跳过 + 内容副本跳过**：`valid_files` 为空且无缺失文件时返回终态 JSON（含两类提示，无 `[ERROR]`）；部分保留时成功数量为实际发送数。
- **含副本跳过但发送失败**：push 返回 0/抛异常、OBS 写入对话流失败、分布式失败等 `[ERROR]` 结果，以及同调用同时含缺失文件（`valid_files` 被清空且 `missing_files` 非空）的 `[ERROR]` 结果，都只附加中性提示“已合并同内容副本；重试时只需发送：首份文件名/首份文件”，不出现“无需重复调用”；失败路径 inflight 预占在 `finally` 释放且未登记内容表，重试首份文件可成功（[[B_26]]）。
- **交付候选集**：当前请求已投递内容指纹（即使不同路径）或 inflight 命中的候选被排除；候选内部同内容异名只保留首份。
- **投递通道一致性**：OBS / 分布式 / push 三通道均在分支前完成内容收敛；OBS 只上传保留文件、分布式只发送保留文件、push 的 `chat.file.files` 只含保留文件。
- **子代理**：子 Agent 工具列表已剔除 `send_file_to_user`（`EXCLUDED_TOOLS_SPAWN` / `filter_excluded_spawn_tools`），不存在主/子代理各自发送同内容文件的并发路径；异常注入该工具仍被授权 rail 拒绝。

## 待办收尾与文件交付的分工

- `TurnFinalizerRail` 只做待办判定：有未完成待办时发起一次独立模型调用
  （`todo_verdicts`），没有未完成待办时不调用模型。该 rail 不取交付候选、不做交付判定、
  不发送任何文件，`turn.complete` 帧不再带 `delivery_source` / `auto_delivered_artifacts`。
- Deep 的交付守卫按需发起独立交付判定（`deliver` / `skip_reason` / `missing`）。Flash 主会话由主模型直接判断。
- Deep 交付判定的 `skip_reason` 不等于 `none` 时（正文征询是否发送 / 草稿待确认 / 用户只要本地保存 /
  中间版本）视为豁免：不催办、不追加未交付清单。

## Flash 主会话的文件提醒

`FlashTurnGuardRail` 在待办催办之后、最终正文放出之前复用本轮产物登记和 `resolve_delivery_candidates`。同一会话和同一请求 ID 的连续执行段共用产物登记与本请求回执，切换请求或会话时重建。未发送候选为空时直接结束。有候选且可以续接时，每个用户请求最多向主模型注入一条 `[FILE_DELIVERY_CHECK]`，不另调交付核对模型。模板副本等中间文件可能进入候选，是否需要发送由主模型结合用户需求决定。

- 已发送清单仅列本次请求逐文件确认且版本匹配的产物。若 `send_file_to_user` 的同步后处理成功，处理前版本匹配发送回执、处理后版本匹配当前文件，则原回执仍有效。会话台账保留原回执及后处理后的大小、修改时间与 SHA256，用于去重。跳过重复投递时不重复加标。
- 未发送清单按登记顺序列出候选，逐路径去重。已发送的文件被后续成功的非发送工具再次登记时，按现有产物检测返回的有效工具名和路径记录改稿证据。收尾时统一复核最终版本、原发送回执、已知后处理版本和内容指纹。只有最终版本仍未送达才进入提醒，不能同时列入已发送清单。单纯磁盘版本变化（包括可能的延迟加标）不触发改稿提醒。候选清单的差集不能证明送达。
- 跳过、失败、异常或远端调用不提供本地改稿证据。命令工具可能只回显已有路径，对这类工具还要求同一调用前后该已发文件的大小或修改时间发生变化。版本比较只涉及本请求有回执的文件，不扫描工作区。未检出路径或无法核对命令前版本时，不据此触发改稿提醒。
- 同一请求内多次改写只核对收尾时的文件。已消耗文件提醒次数后，即使继续改稿也不追加提醒。`resolve_delivery_candidates` 的 `recheck_edits` 仅影响只读筛选，`send_file_to_user` 的同请求去重、权限和强制重发条件不变。后续独立请求按新登记和会话台账重新判定。
- 守卫不执行发送、不追加未确认清单，不新增文件通知或终态事件。只有主模型主动调用 `send_file_to_user` 才进入原权限、去重、路由和回执链路。模型不发、工具失败或部分成功时均不追加第二次提醒。

正文缓冲与异常分支见 [S_03](S_03_todo-close-flow-control.md)，变更边界见 [B_36](../bugfix/B_36_file-delivery-reminder.md)。

## Deep 交付守卫及公共回执约定

Deep 的 agent 模式沿用 DeepArtifactDeliveryRail 提醒主模型。Code 不挂载交付守卫。以下催办和终态清单仅适用于原有路径。

- **候选集**：本回合产物登记 − 推送回执。回执 = `send_file_to_user` 真实送达的
  「路径 + 发送时版本指纹 `(size, mtime_ns)`」；候选解析复用 `resolve_delivery_candidates`
  （台账已送达 / 同请求已投递 / 不存在的文件不计入）。
- **逐文件回执**（[[B_32]]）　`confirmed_delivery_versions` 在本会话成功表中核对请求、文件身份及显式目标覆盖，版本取自发送时的回执。批量文件采样记录本身不能证明其中任一项已送达。候选集还会排除进行中的预占和同内容副本，禁止根据候选差集登记成功。
- **逐文件尝试**　记录当前回合实际调用发送工具的路径，内部提醒不记为尝试。对仍应交付的候选，按路径区分发送失败和未尝试。只有当前缺失项中仍有尝试后未确认送达的文件，才允许消耗第二次提醒。
- **过程文件排除**：`_work/` 下的技能运行暂存文件（契约 / IR / 回执 / 校验报告）在
  本回合存在非 `_work` 候选时不进候选集；整轮产物都在 `_work` 时保留，避免用户确实
  要求在该目录产出时静默漏交付。按文件名 / 后缀排除中间产物不在本规约内。
- **判定调用**：独立模型调用 `max_tokens=2048`；思考档位按 `common.thinking` 厂商白名单
  下发——仅「始终思考」族（GLM-5.3 / Kimi K3）带 `reasoning_effort="low"`（reasoning
  计入输出预算），非推理模型（gpt-4o 等）不带该参数，避免端点 400 导致判定恒降级；
  DeepArtifactDeliveryRail 保存用户原文，公共守卫读取会话态用于判定。
  判定调用走 `llm.stream`：首包与空闲超时取模型配置（与对话循环同一套策略）；
  整次调用另套宽松总上限 `DELIVERY_CHECK_TOTAL_BUDGET_SECONDS`（120 秒），超时返回 `None`
  按未交付处理；分片拼接后再解析（[[B_41]]）。
- **提醒**：模型给出纯文本结尾且存在未送达候选时，做一次交付判定；`deliver` ∪ `missing`
  内的未送达路径非空则挂 HOLD 并丢弃该正文，补一条合成的 `send_file_to_user` 调用
  （id 前缀 `artifact-delivery-nudge-`）。该调用在 `before_tool_call` 被拦下并标记
  skipped，只回一条提醒，不执行真实发送。
- **预算**：每回合最多 2 次；第 2 次只在模型尝试发送且失败后才给。没有提醒预算时
  不再挂 HOLD。
- **放行**：判定豁免、模型判 `deliver` 为空、响应带工具调用 / 被截断 / 为空、已有中断
  或异常时直接 RELEASE。判定失败（超时 / 不可用 / 输出非法）不催办。
- **无 HOLD 判定**：末两轮、发送工具不可用等无法催办的回合，模型以纯文本收尾时仍做一次
  判定并记下结论；只影响收尾未交付清单，不催办、不改正文。否则这些回合的候选会在收尾时
  被静默过滤（检视意见：未判定产物在回合结束时静默）。
- **未交付清单**：判定应交付（或判定失败）但回合结束时仍未送达的产物写入
  `turn.complete` 的 `undelivered_artifacts`（`path` + `reason`：`not_attempted` /
  `send_failed` / `version_updated`）与 `undelivered_notice`；适配层在 `chat.final`
  之后、`turn.complete` 之前以 `chat.system_notice` 追加该文案。
- **先发后改**：已送达的文件之后又被改写，不触发补发循环，只以 `version_updated`
  进清单。
- **后处理版本**（[[B_42]]）　发送后的后处理（加水印等）不是改稿。公共守卫
  `ArtifactDeliveryGuardRail` 只对本次真实送达且磁盘版本仍等于发送回执的文件执行后处理，
  并记下「发送版本 → 后处理版本」：回合状态供回合末比对识别，会话台账
  （`remember_postprocessed_versions`）供跨请求去重。当前版本等于后处理版本的已送达文件
  不进 `version_updated`；发送回执本身不改写。Flash 的改稿提醒在同一位置清除对应路径的改稿登记。
- 回归入口：`test_flash_artifact_delivery_guard.py`（守卫行为）、`test_deep_artifact_delivery_guard.py`（Deep 装配 / hook 去重 / 双 HOLD 提交）、`test_turn_finalizer_rail.py`、`test_delivery_prompt_renaming.py`。
