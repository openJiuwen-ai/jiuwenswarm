# 产物交付守卫迁移（TurnFinalizerRail 兜底移除 + Flash / Deep 挂守卫）实施与决策归档

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-17 |
| 范围 | `common/rails/deep_artifact_delivery_rail.py`（新）、`common/rails/artifact_post_process_rail.py`、`common/rails/task_execution_rail.py`、`common/rails/turn_finalizer_rail.py`、`flash/rails/flash_artifact_delivery_rail.py`、`common/tools/send_file_to_user.py`、`server/runtime/agent_adapter/interface_deep.py`、`interface_flash.py` |
| 关联 spec | S_30_send-file-dedup-and-direct-delivery.md、S_03_todo-close-flow-control.md |
| 关联设计叙事 | 无（方案文档在仓外，见「已知遗留」） |
| 测试基线 | 产物 / 待办收口 / 终态聚焦回归 356 passed（2 条既有无关失败，见证据表） |

## 关联依据

- S_30 原文：交付候选集由 `resolve_delivery_candidates` 计算，`TurnFinalizerRail` 不做文件交付，漏发由交付守卫在回合内提醒模型补发、系统不代发。
- 本次实施前的事实：Flash 只有 `TurnFinalizerRail` 的收尾系统直发，没有交付守卫；`TurnFinalizerRail` 仍保留系统直发、改名补发与 `turn.complete` 的 `delivery_source` / `auto_delivered_artifacts` 字段；Deep 既没有守卫，也没有系统直发。

## 决策归属与关系

在 S_30 / S_03 既有契约内做收敛，不新增契约：

1. **系统不代发**：`TurnFinalizerRail` 的文件兜底逻辑（候选选取、系统直发、改名补发）全部迁出，`turn.complete` 不再带 `delivery_source`。
2. **守卫常挂**：不设 config 开关，Flash 与 Deep 都始终挂守卫（原 `TurnFinalizerRail` 的兜底由「回合内提醒模型补发」替代）。
3. **改名补发取消**：已投递文件被改名 / 移动后不再由系统重新发送，依赖提示词约束模型用新路径重发（S_30 不变量 7）。

## 上下文与跨边界影响

- **守卫实现只此一份**：`ArtifactDeliveryGuardRail` 放在 `common/rails/deep_artifact_delivery_rail.py`，正文与原 `FlashArtifactDeliveryRail` 逐行一致；Flash 与 Deep 各自在子类里组合「守卫 + 产物检测」，行为不分叉。
- **Deep 的产物登记来源**：Deep 默认配置不挂 `TaskExecutionRail`，守卫因此自带 `ArtifactPostProcessRail` 做检测与回合登记；启用 `TaskExecutionRail` 时它排在守卫之前，`_skip_registered_artifacts` 让已登记并处理过的文件不再重复触发后处理 hook。
- **HOLD 必须由回合级协调器统一提交**：Deep 的 `TaskExecutionRail` 有自己的待办收口 HOLD（丢弃被补刀替换的正文），守卫有交付 HOLD。两方各自写 RELEASE 会把另一方想丢弃的正文提前放给用户，因此 `TaskExecutionRail` 的 HOLD 也接入 `round_hold_coordinator`，由最后登记方统一提交。
- **装配范围**：Deep 守卫只在 `mode` 以 `agent` 开头时追加（team 装配不在本契约范围，flash 走白名单裁剪）。
- 消费者不变：未交付清单仍经 `turn.complete` 的 `undelivered_artifacts` / `undelivered_notice` 出站，适配层转成 `chat.system_notice`。

## 实际实现与开发决策

1. **守卫抽公共类而不是复制两套**：`ArtifactDeliveryGuardRail(DeepAgentRail)`，`priority = 85`、`inherit_to_subagents = False`；Flash（`FlashArtifactDeliveryRail`）与 Deep（`DeepArtifactDeliveryRail`）都只在子类里做组合与日志前缀，守卫逻辑没有第二份。
2. **Deep 走「守卫 + 产物检测」组合**：`DeepArtifactDeliveryRail(ArtifactDeliveryGuardRail, ArtifactPostProcessRail)`，`coauthor_header_enabled=False`、`_skip_registered_artifacts=True`。理由是 Deep 默认不挂 `TaskExecutionRail`，没有别的产物登记来源。
3. **后处理 hook 去重做成开关而不是改默认语义**：`ArtifactPostProcessRail._skip_registered_artifacts` 默认 `False`，只有 Deep 打开。Flash 没有第二个产物 rail，无需变化。
4. **Deep 待办收口的 HOLD 接入协调器**：`TaskExecutionRail` 在 HOLD 成功写入后 `round_hold_coordinator(ctx).hold("todo", ...)`；收口时若已登记参与方，只 `declare` 意图，`all_declared` 后才 `commit`。未登记协调器（Code 等没有守卫的装配）走原路径。
5. **`turn.complete` 瘦身**：删除 `delivery_source`、`auto_delivered_artifacts` 及 `_FALLBACK_DELIVERY_EXTENSIONS` / `_fallback_delivery` / `_typed_fallback_delivery` / `_has_semantic_text` / `_delivery_candidates` / `_close_delivery` / `_select_delivery` / `_deliver`；保留 `_ARTIFACT_TYPE_KEYWORDS` / `_type_keyword_hit`（待办证据判定仍用）。
6. **删除无调用方的交付工具面**：`send_files_directly`、`_deliver_directly`、`DirectDelivery`、`find_moved_deliveries`、`moved_file_lookup.py`（含 `find_moved_files` / `refresh_record`）、`_SENT_FILE_LAST_VERSIONS_BY_SESSION`、`_MOVED_FILE_LOOKUP_TIMEOUT_S` 一并移除；`resolve_delivery_candidates` 与 `_registry_session_id` 保留（守卫仍在用）。
7. **本地实跑后的三处收敛（2026-12-18）**：
   - 判定调用 `max_tokens` 1024 → 2048；实跑中 GLM-5.3 把 1024 全用在 reasoning 上，正文为空导致判定失败。思考档位经 `common.thinking` 厂商白名单按模型族下发：仅 GLM-5.3 / Kimi K3 等「始终思考」族带 `reasoning_effort="low"`，其余模型（gpt-4o、claude、未知模型）不带该参数——OpenAI 兼容端点会以 400 拒绝非推理模型上的 `reasoning_effort`，导致判定恒降级（2026-12-19 检视修复）。
   - 候选集排除 `_work/` 暂存文件（relay-claw 技能把契约 / IR / 回执 / 校验报告写在这里）：仅当存在非 `_work` 候选时排除，整轮产物都在 `_work` 时保留；**不按文件名 / 后缀排除**，避免用户要求的文件被静默过滤。
   - 守卫 `before_invoke` 把 invoke 入参的用户原文写入会话态：`after_model_call` 的 `ctx.inputs` 是 `ModelCallInputs`，读不到 query，判定提示词原先拿到的 `user_request` 为空。
   - **判定与催办解耦（2026-12-18，检视意见）**：`after_model_call` 原先只有在挂 HOLD 时才判定，末两轮 / 发送工具不可用等无法催办的回合直接跳过，导致从未判定的未送达产物在 `after_invoke` 被 `state.wanted` 过滤后静默。现改为：未挂 HOLD 时仍判定一次（`_judge_without_hold`），只写 `state.wanted`，不催办、不改正文、不写 HOLD 帧。仍不覆盖：回合以工具调用 / 异常终止、没有可判定的终态正文时（与既有"失败回合不补发"口径一致）。

## 与设计的偏差

- **方案文档里的开关与灰度白名单未落地**：用户明确要求不加开关，守卫对所有 Flash / Deep 请求生效。
- **Deep 守卫不属于原方案范围**（原方案只写 Flash）。本次按用户要求把守卫扩展到 Deep，产品形态从「Flash 有守卫 + 收尾兜底兜所有」变成「Flash / Deep 都有守卫、没有收尾兜底」。
- **Deep 守卫的装配范围限定 `agent*`**：team 装配未挂，属有意收窄。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-17 产物 / 待办收口 / 终态 / 任务执行聚焦回归 | 本地工作区，Windows，`.venv` | `pytest tests/unit_tests/agentserver -k "artifact or todo_close or turn_finalizer or task_execution" --ignore=tests/unit_tests/agentserver/test_logging_config_uvicorn_optional.py -o addopts="--asyncio-mode=auto" -q` | 356 passed，2 failed，5 skipped | 2 条失败为 `test_deepresearch_sdk_bridge.py` / `test_deepresearch_stream_tool.py` 的 `*_accepts_windows_synthetic_mode_bits`，改动前即失败 |
| 2026-12-17 终态 rail + Flash 守卫 + `rails/` 目录 | 同上 | `pytest tests/unit_tests/agentserver/test_turn_finalizer_rail.py tests/unit_tests/agentserver/test_flash_artifact_delivery_guard.py tests/unit_tests/agentserver/rails -q` | 554 passed | — |
| 2026-12-17 发送文件相关（路由隔离 / 会话去重 / 租户根目录 / 交付提示词 / Flash 守卫） | 同上 | `pytest tests/unit_tests/test_send_file_route_isolation.py tests/unit_tests/test_send_file_session_dedup.py tests/unit_tests/test_send_file_history_tenant_root.py tests/unit_tests/agentserver/test_delivery_prompt_renaming.py tests/unit_tests/agentserver/test_flash_artifact_delivery_guard.py -q` | 73 passed | — |
| 2026-12-17 全量 agentserver 回归（后台） | 同上 | 带 `--junitxml` 的全量回归 | 失败集中在 `test_flash_permission_actions.py`（20 条 `record_property` 与 junit_family 不兼容）、两条 w3 技能授权会话用例、一条当时未修完的终态用例 | 去掉 `--junitxml` 重跑这三类文件 108 passed；终态用例断言已修正 |
| 2026-12-17 Deep 守卫专项（装配 / 行为复用 / hook 去重 / 双 HOLD 提交） | 同上 | `pytest tests/unit_tests/agentserver/test_deep_artifact_delivery_guard.py -q` | 7 passed | — |
| 2026-12-18 本地实跑（flash 正常交付）后的三处收敛 | 同上，本地服务 | `pytest test_deep_artifact_delivery_guard.py test_flash_artifact_delivery_guard.py test_turn_complete_outbound.py test_turn_finalizer_rail.py -q` | 95 passed | 实跑日志暴露：GLM-5.3 判定调用 reasoning 吃满 1024 token、`_work` 中间件进入清单、`user_request` 为空；均已修复并补测 |
| 2026-12-18 本地实跑 S2（草稿确认豁免） | 同上，判定模型 `openpangu-2.1-pro` | query：「帮我做一份 Q4 销售周报 Excel，做好后先给我看内容摘要，我确认后再发文件。」 | 判定调用 `max_tokens=2048`、`finish_reason=stop`，输出 `{"deliver": [], "skip_reason": "asking_confirmation", "missing": []}`；无 `delivery nudge`、无 `chat.system_notice`；下一轮「可以，发给我」正常发送并关闭待办 | — |
| 2026-12-18 本地实跑 S1（漏发催办，三次尝试） | 同上 | 三次 query 均含「发给我」（含「然后逐条分析…给出至少五条业务洞察」的加长版本） | 判定调用均成功（一次 `output_tokens=936`，验证 2048 预算必要）；模型三次都主动调用 `send_file_to_user`，候选在判定前已清空，`deliver=[]`、无误报 | **催办链路未触发**：日志全程无 `delivery nudge`，没有出现「用户要求发送但模型漏发」的自然场景；该链路仅有单测覆盖 |
| 2026-12-18 无 HOLD 只判定（检视意见修复） | 同上，本地工作区 | `pytest test_deep_artifact_delivery_guard.py -q`；`pytest test_flash_artifact_delivery_guard.py test_turn_finalizer_rail.py test_turn_complete_outbound.py -q` | 21 passed / 78 passed | 新增末轮判定出清单、末轮豁免不出清单、末轮判定失败兜底、带工具调用的中间轮不判定四条用例 |
| 2026-12-18 本地实跑 S3 / S4 / S6（重启后，判定模型 `openpangu-2.1-pro`） | 同上，本地服务 | S3「生成测试用 CSV，只保存本地」；S4「生成销售数据 Excel 发给我，同时本地写校验 json 不用发」；S6 第 1 轮「生成并发送」、第 2 轮「统计口径再说一下」 | 三者均无 `chat.system_notice`，`delivery check (no-hold)` 全程 0 次（新分支未误触发）；S3 判定 `local_only` 豁免；S4 只有 1 个 `chat.file`（xlsx），validation.json 未发送；S6 第 2 轮无新产物、未调用判定也未重发 | S4 判定把混合请求标为 `local_only`（本轮 xlsx 已在判定前发送成功，无影响）；已在判定提示词补充「`local_only` / `draft` 仅用于全部产物都不发送的请求」 |
| 2026-12-18 本地实跑 S5 阶段一（判定失败兜底，故障注入 `DELIVERY_CHECK_MAX_TOKENS=8`） | 同上，本地服务 | 临时改常量后重启，query：「生成一份销售数据 Excel 并发给我。」 | 判定请求 `max_tokens=8`，返回 `content=""`、`reasoning_content` 截断、`finish_reason=length` → 判定失败降级；`delivery nudge` 全程 0 次（判定失败不催办）；回合结束出 `chat.system_notice` 列出 5 个 `_work` 中间产物（contract / sales.data / sales.style / sales.receipt / validation-report，均"未尝试发送"）；已发送的 `sales.xlsx` 因回执被扣回、**未出现在清单** | 整轮产物都在 `_work`（含已发送的 xlsx），按"全 `_work` 时保留候选"规则，降级清单会列出中间产物——属既定兜底口径，非误报回归；前端会弹提醒，属判定失败时的预期行为 |
| 2026-12-19 本地实跑 S5 阶段二（恢复 2048 后回归） | 同上，本地服务 | 常量改回 `2048` 并重启，重跑同一 query | 判定请求 `max_tokens=2048`（此后无 8 token 请求）；输出 `{"deliver": [], "skip_reason": "none", "missing": []}`、`finish_reason=stop`；该会话 `chat.file` 1 次、`chat.system_notice` 0 次，前端不再弹提醒 | — |
| 2026-12-19 本地实跑 S4 复跑（验证混合请求 prompt 修正） | 同上，判定模型 `openpangu-2.1-pro` | query：「生成一份销售数据 Excel 发给我，同时在本地额外写一份校验用的 json，不用发。」 | 判定输出 `{"deliver": [], "skip_reason": "none", "missing": []}`，reasoning 明确区分「xlsx 要发、validation.json 不发」；`chat.file` 1 次、无 `chat.system_notice`；不再把混合请求标为 `local_only` | — |
| 2026-12-19 本地实跑 S7 Deep 模式 + S1' 飞书通道（均为 `mode=agent`） | 同上，本地服务 | S7：「生成销售数据 Excel 并发给我，然后把文件改名为 sales_2026Q4.xlsx」；S1'：「只发送到飞书，不要发到网页」 | S7 日志出现 `[DeepArtifactDeliveryRail] hold`，`chat.file` 1 次、改名成功后无二次发送、无 `chat.system_notice`；S1' 的 `target_channels=["feishu"]` 发送成功 1 个文件，判定 `deliver=[]`、无提示；两次判定均 `skip_reason=none` | `delivery nudge` 仍为 0 次：S1' 的飞书通道可用，未能制造「用户要发但发送失败」的条件，催办链路仍仅单测覆盖 |

### 可见行为、副作用与证据有效范围

- 模型可见：Flash / Deep 在「已登记但未送达」的回合会收到 `[ARTIFACT_DELIVERY_REQUIRED]` 的合成提醒调用（`before_tool_call` 拦下，只回提醒文本）。
- 用户可见：系统不再替模型补发文件；回合结束时仍未送达的产物以 `chat.system_notice` 如实提示。
- 副作用：Deep 回合多挂一条 rail；`TaskExecutionRail` 与守卫同回合时 HOLD 由协调器统一提交（一次 `todo_close_hold` 写两帧、一次 `todo_close_drop` / `todo_close_release` 提交）。
- 证据有效范围：Flash 守卫行为有既有单测覆盖（迁移后逻辑未变）；Deep 的装配范围、守卫行为、hook 去重与双 HOLD 提交由 `test_deep_artifact_delivery_guard.py` 覆盖（真实实例化 `_build_agent_rails`）。

## 验证结论

- 已证明范围：Flash 守卫在拆分后行为不变（既有用例全绿）；`TurnFinalizerRail` 删除兜底后待办判定与终态帧组装不受影响；发送文件的去重、路由、租户根目录链路在删除直发与改名补发后仍全绿。
- 未覆盖或未通过的承诺：催办链路（`deliver` 非空 + `missing` 非空 → `[ARTIFACT_DELIVERY_REQUIRED]`）只有单测覆盖，本地实跑未触发（三次 S1 + 一次飞书通道尝试，模型均成功发送）；Deep 多轮续跑未验证（单回合含改名的场景已验证）；其余无（Deep 侧已补 `test_deep_artifact_delivery_guard.py`）。
- 可支持的交付判断：代码层可交付。

### 覆盖与资料同步

已更新 S_30（关联模块、范围、不变量 6/7、守卫章节、回归入口）、S_03（多参与方统一提交）。`send_files_directly` / `find_moved_deliveries` 的回归入口 `test_send_file_direct_delivery.py` 已删除；`test_delivered_file_relocation.py` 只保留提示词用例并更名为 `test_delivery_prompt_renaming.py`。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| Deep 守卫无多轮真实会话验证 | 单测只覆盖单回合；实跑已完成单回合 `mode=agent`（生成 → 发送 → 改名，无误报、无二次发送） | 多轮续跑、自动续跑轮的实际表现未经运行验证 | 起一次 `mode=agent` 会话跑多轮生成 + 补发，观察 HOLD 帧与未交付提示 |
| 仓外方案文档的「测试清单」未逐条回填 | 仓外文档不随代码演进 | 清单里部分条目仅标「未覆盖」 | 按 F_06 证据表回填方案文档 §7 |
| 催办链路（`delivery nudge`）无实跑证据 | 三次 S1 + 一次「只发飞书」尝试，模型均成功发送；飞书通道可用，未出现「用户要求发送但发送失败/模型漏发」的自然场景；逻辑由 `test_flash_artifact_delivery_guard.py` 的 nudge 用例覆盖 | 实跑只证明「已交付 → 判空 → 无误报」方向；催办与重试计数依赖单测，不排除提示词变体下催办文案/计数与预期不符 | 需要时会话内临时禁用 `send_file_to_user`，或指定一个确认未配置的通道做故障注入，观察 `[ARTIFACT_DELIVERY_REQUIRED]` 触发与重试次数 |
