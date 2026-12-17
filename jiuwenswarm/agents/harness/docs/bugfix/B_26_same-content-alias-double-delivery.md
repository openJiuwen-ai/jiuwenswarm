# send_file 同内容异名副本双发（内容指纹收敛 + 并发预占）

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_26 / same-content-alias-double-delivery |
| 关联模块 | `jiuwenswarm/agents/harness/common/tools/send_file_to_user.py`、`jiuwenswarm/agents/harness/common/prompt/prompt_builder.py`；`turn_finalizer_rail.py`（候选集消费方，无独立逻辑改动） |
| 归档日期 | 2026-12-16 |
| 关联 spec | [[S_30]]（内容指纹维度、force 边界、并发预占与结果语义） |
| 外部材料 | 问题单 BUG20261215440078（26.12.1 / OfficeAce / 云端 / APP）；证据包 `证据/对话导出/conversation.jsonl`、`证据/全量日志/e54a588808634413bcdfc6b5d1f6083c.log` |
| 测试基线 | 本地 Python 3.11 + pytest；新增/扩展用例全绿，send_file / TurnFinalizer / execution_contract / 改名补发 / 提示词 composer / 渠道 fanout 合并回归 378 passed；灰度 APP 端到端待发布前执行 |

## 现象与影响

2026-12-15 16:38 轮（`invocation_id=7cdbe39b49824e6a99ab7c913035a6fc`）模型在生成 PPT 的脚本里用
`shutil.copyfile(OUT, ASCII)` 复制出 `weekly-finance-20261215.pptx`，随后一次 `send_file_to_user`
同时传入中文原件与英文副本两个路径并带 `"force": true`；工具返回“成功发送 2 个文件”，APP 同一轮
出现两张内容相同的 PPT 卡片，用户追问“为什么你发了两个PPT给我？”。

两端核验：两个 PPTX 均为 12,733,712 字节、75 个 ZIP 条目解压内容全部一致；`conversation.jsonl`
事件 [795]/[808]/[814]/[815]/[821] 与 chat-service 日志两条 `DownloadChatFile ... saved: true`
相互印证。分享页 5 个 PPTX 是 4 轮真实产出的累积（10:59 原始版、14:48 增补版、15:12 增补版2、
16:38 增补版3 + 同名内容副本），不是 chat-service/资源侧重复注册，也不涉及 relay-claw/APP 重复渲染。

影响面：任何模型为“兼容性/英文名/备份”主动复制产物并同发送的场景都会让用户收到同内容多份文件；
工具层 `force` 会绕过全部去重，收尾自动补发也可能把候选池里的同内容副本补发出来。

## 关联契约

- [[S_30]]：文件身份键组、同请求身份闸、跨请求版本/目标比对、`force` 边界、内容指纹收敛与
  并发预占/失败释放、收尾候选集同源、三通道结果语义。
- `prompt_builder.py` 中英文“文件发送/Sending Files”约束与 `send_file_to_user` 工具说明：
  同一份内容只交付一个文件、用户明确要求的多个不同文件（如 PPT 加 Excel）照常全部发送、
  禁止复制同内容异名副本、`force` 只用于明确要求重发同一文件。

## 根因与修复决策

### 根因

1. **模型行为**：把用户连续重复的相同请求误判为附件通道故障，猜测客户端对中国全角文件名截断，
   主动 `shutil.copyfile` 生成英文名副本并同时发送；原提示词缺少“同一份内容只交付一个文件、
   禁止复制副本”的明确约束，且 `force` 文案可被理解为“重发时可随意附加副本”。
2. **运行时兜底缺失**：`send_file_to_user` 原有去重只按文件身份（realpath/inode）与版本三元组
   `(size, mtime_ns, sha256)`，没有跨路径 `(size, sha256)` 内容比较；`force=True` 直接清空
   `skipped_files`，内容收敛也不存在；`resolve_delivery_candidates` 同样不排除同内容异名副本，
   因此一次调用传入两个同内容文件或收尾补发候选含副本时会全部下发。

### 修复决策

1. **工具层内容指纹收敛**：新增 `_SENT_CONTENT_BY_SESSION`（每会话 `request_id -> 指纹集合` 多请求槽，保留最近 128 个请求槽）、
   `_INFLIGHT_CONTENT_BY_SESSION`（进行中预占）与 `_collapse_same_content_paths` 公共同步 helper；
   指纹仅取 `(int(size), sha256)` 且要求 `size > 0` 与 `sha256` 非空，不包含 `mtime_ns`/路径。
   同一调用内先分组收敛，再进入三条投递分支（OBS/分布式/push）；`send_file` 无条件执行，
   `force=True` 仅放行“当前请求已登记文件身份的同一文件重发”，不放行同内容异名副本。
2. **同请求跨调用与并发**：同请求另一调用遇到当前请求已成功指纹（不同路径）或 inflight 预占时
   整组跳过并返回终态提示；判定与预占在同一把 `threading.Lock` 的纯同步临界区内完成（不使用
   `asyncio.Lock`，避免跨事件循环 `RuntimeError`）；锁不覆盖上传/推送 await。
3. **失败释放与成功登记**：`send_file` 用 `try/finally` 对异常/取消/`AbortError`/投递失败释放
   本次调用的 inflight 预占；仅成功路径经 `_mark_files_sent → _register_content_fingerprints`
   写入内容表；`clear_sent_files_for_session` 在锁内一并清理两张内容表。
4. **收尾候选同源**：`resolve_delivery_candidates` 复用 `_collapse_same_content_paths`（`force=False`,
   `reserve=False` 只读），排除当前请求已投递/inflight 的同内容候选并收敛候选内部副本。
5. **结果语义**：身份跳过与副本跳过同时存在且无新文件时返回 `build_terminal_tool_result`
   （不出现 `[ERROR]` 触发重试）；有实际发送时成功数量只计收敛后的文件数，三条通道统一追加
   “已检测到同内容副本，仅发送首份；无需重复调用。”；发送失败结果（以 `[ERROR]` 开头或未实际
   发出文件）只追加中性提示“已合并同内容副本；重试时只需发送：<保留文件名>”，不得出现
   “无需重复调用”，避免模型放弃重试；不提供绕过参数或提示。
6. **提示词与工具说明**：中英文提示词补充“同一份内容只交付一个文件；用户明确要求的多个不同
   文件（如 PPT 加 Excel）照常全部发送；禁止为英文名、兼容性或备份复制产物文件；重复提交
   相同任务指令不等于重发”；恢复并明确 `force=true` 仅用于用户明确要求重发（没收到/再发一次/
   重新发送/文件呢），重复提交相同任务指令不得设置 force 或复制文件；工具描述同步禁止发送
   同内容改名副本。
7. **子代理核实（实施第一步）**：`send_file_to_user` 在主 Agent 专属剔除集 `EXCLUDED_TOOLS_SPAWN`
   中，GP 子 Agent 经 `filter_excluded_spawn_tools` 过滤，授权 rail N12 也兜底拒绝；
   不存在“主代理与子代理同请求各发一份”的额外路径。

### 考虑过但未采用

- **只改提示词**：模型仍可能复制副本，工具层必须兜底；提示词只作为第一道防线。
- **新增 `allow_same_content_copies` 参数**：会把绕过能力暴露给模型/外部契约，且问题现场模型
  已经在滥用 `force`，不新增外部参数，保持 `force` 只承担同文件重发语义。
- **直接复用版本三元组/按文件名或大小单独去重**：`mtime_ns` 不同会漏拦 `cp` 副本，文件名/大小
  单独判同会误杀不同内容文件；必须 `(size, sha256)` 精确内容匹配。
- **用 `asyncio.Lock`**：`send_file` 可能在不同事件循环/线程执行，`asyncio.Lock` 跨 loop 会报
  `RuntimeError`；临界区是纯内存同步操作，改用 `threading.Lock`。
- **同请求同内容并行时允许后到者重试**：原方案由预占直接跳过并返回终态，若第一调用失败，模型
  收到失败结果后可重试；避免两个并行调用同时上传造成双发。

### 二次检视修复（2026-12-16）

1. **失败结果文案矛盾**：三条通道在发送失败时仍追加“无需重复调用”，与 `[ERROR]` 的“请重试”
   矛盾，模型可能放弃重试导致用户收不到文件。`_append_copy_skip_notice` 按结果是否为
   `[ERROR]`/空串分流：成功仍用 `_COPY_SKIP_NOTICE`；失败改为中性提示“已合并同内容副本；
   重试时只需发送：<保留文件名>”，不出现“无需重复调用”。
2. **提示词口径过宽**：“同一轮只交付一个最终主产物”可能误伤用户明确要求的多个不同文件
   （如 PPT 加 Excel），改为“同一份内容只交付一个文件；用户明确要求的多个不同文件照常全部
   发送”，中英文同步。
3. **并行用例防卡死**：`test_parallel_send_file_same_content_alias_only_one_delivered` 增加
   `asyncio.wait_for(..., timeout=10)` 与 `try/finally: release.set()`，代码改坏时快速失败。
4. **补充回归**：push 失败（`send_push` 返回 0）与 OBS 写入对话流失败场景覆盖“含副本跳过 +
   首份失败”的文案与首份重试成功。

### 交错请求内容表修复（2026-12-16 检视）

- **检视问题**：原 `_SENT_CONTENT_BY_SESSION` 每会话只存单槽 `(request_id, fps)`，R1 投递后
  R2 同会话投递另一文件会覆盖 R1 槽；R1 在同请求生命周期内再发同内容异名副本或收尾
  `resolve_delivery_candidates` 时查不到自己的 fp，会重复下发（team/共享会话、连发消息交错）。
- **修复口径**：改为 `session_id -> {request_id: 指纹集合}` 多请求槽；`_collapse_same_content_paths`
  只取当前 `request_id` 槽；`_register_content_fingerprints` 更新当前请求槽并保留其它请求槽，
  每会话最多保留 `_SENT_CONTENT_MAX_REQUESTS_PER_SESSION=128` 个请求槽（按插入序淘汰最旧）。
- **回归**：新增 `test_content_fingerprint_ledger_preserves_interleaved_requests`（send_file 路径）
  与 `test_delivery_candidates_preserve_interleaved_request_content`（收尾候选集路径）；
  原单槽替换断言改为多请求槽断言。

## 回归证据与适用范围

- **候选**：分支 `fix_bug20261215440078`，已 rebase 到 `upstream/dev-stable` `11f2e91ca4`。上游同名
  记录 `B_25_delivered-file-rename-redelivery.md` 保留，本记录顺延编号为 B_26；S_30 不变量合并为 1~10。
- **新增/扩展单测**：
  - `tests/unit_tests/test_send_file_session_dedup.py`：同调用同内容收敛（含/不含 force）、
    同请求跨调用跳过（含 force 副本，断言终态 JSON）、跨请求放行、force 混合组优先已登记身份、
    不同内容多文件、0 字节不参与去重、空 request_id 不建跨调用闸、内容表按请求分槽保留与清理、
    请求交错内容表不覆盖、并行 inflight 单发 + 跨事件循环锁 + wait_for 超时保护、失败释放
    （push=0/异常）、含副本跳过时 push 失败中性提示与首份重试成功、缺失文件 + 同内容副本跳过时
    错误提示无“无需重复调用”、request_id 会话镜像一致性、混合身份/副本跳过终态。
  - `tests/unit_tests/agentserver/test_send_file_direct_delivery.py`：候选集排除当前请求同内容副本、
    候选内部同内容异名收敛、inflight 同内容候选排除、请求交错后的同内容候选排除、
    `resolve_delivery_candidates` 只读不写 inflight/内容表。
  - `tests/unit_tests/test_send_file_obs_download.py`：OBS 分支上传前收敛、分布式分支发送前收敛、
    OBS 写入对话流失败时的中性提示与首份重试成功、分布式部分失败后 inflight 释放与失败文件重试成功。
  - 既有用例回归；为适配新契约调整测试隔离与夹具：
    `test_turn_finalizer_rail.py` 的 `send_state`、`test_send_file_history_tenant_root.py` 清理内容账本；
    `test_punctuation_body_with_ambiguous_artifacts_does_not_deliver` 两个同类型产物改为不同字节
    （原 `b"artifact"` 同内容会被新内容收敛为一个候选，夹具改为 `b"artifact-backup"` 保持“歧义不发”
    用例意图）；上游 `test_delivered_file_relocation.py::test_relocated_file_is_sent_even_if_model_selects_nothing`
    的草稿夹具改为独立内容，避免与改名文件同内容时被内容收敛误合并。
- **实际命令与结果**：
  - 先写新增用例并确认修复前失败（修复前同内容副本原样双发/候选不排除）；
  - 合并回归（13 个测试文件：send_file 会话去重/OBS/路由隔离/直发候选集、TurnFinalizer、history 租户根、
    execution_contract 主/请求、batch parity、channel fanout、system prompt、已投递文件改名补发、
    flash prompt composer）：
    `tests/unit_tests/test_send_file_session_dedup.py`、`tests/unit_tests/test_send_file_obs_download.py`、
    `tests/unit_tests/test_send_file_route_isolation.py`、`tests/unit_tests/agentserver/test_send_file_direct_delivery.py`、
    `tests/unit_tests/agentserver/test_turn_finalizer_rail.py`、`tests/unit_tests/test_send_file_history_tenant_root.py`、
    `tests/unit_tests/server/runtime/skill_turbo/test_execution_contract.py`、
    `tests/unit_tests/server/runtime/skill_turbo/test_batch_finish_parity.py`、
    `tests/unit_tests/server/runtime/skill_turbo/test_execution_contract_requests.py`、
    `tests/unit_tests/gateway/test_channel_manager_file_fanout.py`、
    `tests/unit_tests/agentserver/test_system_prompt_restructure.py`、
    `tests/unit_tests/agentserver/test_delivered_file_relocation.py`、
    `tests/unit_tests/agentserver/test_flash_prompt_composer_rail.py`
    -o addopts="--asyncio-mode=auto" -o log_cli=false --tb=short --show-capture=no -q
    → **378 passed**（1 条既有第三方 authlib 弃用 warning）。
- **覆盖范围**：工具层 push/OBS/分布式三条分支、TurnFinalizer 候选集、会话去重、执行契约记账、
  并发预占与失败释放、请求上下文/会话镜像一致性。
- **未验证范围**：灰度 26.12.1 APP 的端到端验收（同一轮 1 张卡片、仅 1 条新文件
  `DownloadChatFile ... saved: true`、OBS/分享页只增 1 个产物、稳定触发“让模型生成英文名副本
  一起发”专项、不同内容多文件与明确要求重发回归、最终回复副本表述 3~5 次软门禁统计）尚未执行；
  需在发布前由测试/产品按方案 §7.3 完成并留存截图与同一 invocation 日志。线上灰度构建的
  jiuwenswarm commit 需由构建侧确认与 `d0bab8aecf` 的对应关系。

## 防错模式与资料同步

- **防错模式**：文件去重必须区分“文件身份/版本”与“内容指纹”两个维度；`force` 只能放行同一身份
  的版本重发，不能旁路内容副本收敛；任何跨调用/并发去重状态都需明确 request 边界、inflight
  预占与失败释放，并保持锁为纯同步短临界区。
- **已同步资料**：[[S_30]] 更新元信息、不变量 4~6、8~10、判定顺序、边界 case；本 [[B_26]] 归档；中英文
  提示词与工具描述更新；`jiuwenswarm/agents/harness/AGENTS.md` 的 S_30 摘要补内容指纹副本收敛。
- **未新增**：不新增外部工具参数、不改 chat-service/relay-claw/APP、不改存储结构、无数据库迁移。

## 遗留与后续

- 灰度 APP 端到端验收（硬门禁/软门禁）按方案 §7.3 待执行；如 APP 仍展示 1 张卡片但模型最终回复
  继续提及副本文件名，按软门禁统计 3~5 次后决定是否进一步调整提示词。
- 同轮用户确实要求两份完全一样副本的极罕见场景按评审决策默认收敛为一份，不提供绕过开关；如需
  两份可在下一请求再发或产品后续单独立项。
- 灰度 26.12.1 线上 jiuwenswarm 版本 commit 需构建侧上线前对齐。
