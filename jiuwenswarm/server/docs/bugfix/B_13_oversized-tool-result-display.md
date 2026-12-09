# 超大工具结果的展示消息导致执行中断

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_13 / oversized-tool-result-display |
| 日期 | 2026-12-03 |
| 关联规约 | [请求流水线与 Sink 契约](../specs/S_02_request-pipeline-dispatch.md) |

## 现象与根因

OfficeAce 1.9.0 的 2026-11-30 安全漏洞周报任务成功抓取 NVD 数据，但 `chat.tool_result` 编码后为 6,607,395 字节，超过 6,291,456 字节发送预算。展示 `result` 已截到 60000 字符，完整 `raw_output` 仍附在同一帧。发送层替换为终止错误并停止消费智能体输出。

原请求已带 `resultsPerPage=2000`，返回总数 3101 条中的第一页，不能将本次故障归因为没有分页。relay-claw 对 `response_too_large` 的错误分类不在本次修改范围内。

## 决策

在统一发送预算入口处理客户端消息副本，不改工具执行结果、模型工具消息或共享对象。正常帧保持原样。只缩减已知结果契约的非终止工具结果：

- `fetch_webpage` / `mcp_fetch_webpage`：省略 `raw_output` / `rawOutput`，带 `raw_output_omitted`。
- `deepresearch_execute` / `deepresearch_stream`：对已识别的终态或交互信封保留 `schema_version`、`kind`、`status`、`success`、`is_error` / `isError`、`error`、`error_code` / `errorCode`、`error_message`、`returncode`、`prepared_brief_report`、`conversation_id`、`timing`、`workflow_llm_token_usage`，带 `raw_output_truncated`。有版本字段时只接受已核对的 `openjiuwen.deepresearch.execute.v1`。
- 其他工具或未知信封不猜测裁剪；必需字段本身无法容纳时仍发送终止错误。

缩减后移除重复的 `display`，`result` 保留最多 60000 字符的前缀并追加可见提示；不足以容纳时按最终 JSON 编码字节数二分缩短。整帧保留原有身份、路由、序号、真实状态和终止标志，并带 `result_truncated`。

`SendBudgetStatus` 区分原样、缩减、终止错误。Sink 的布尔值改为是否可继续；HTTP/SSE 必须存储缩减后的消息，不能因返回 True 而重新输出原始大对象。

## 消费依据与拒绝的方案

relay-claw 的 `packages/shared/src/deepresearch-terminal.ts` 从原始信封读取终态与交互态；`packages/api/src/domains/agents/services/agents/providers/relayclaw-event-transform.ts` 投影错误、返回码和 `prepared_brief_report`。这些字段不能随正文一起删除。JiuwenSwarm 前端还从其他工具的 raw_output 读取技能树与搜索过程，故不能对未知工具统一删除。

不提高 6 MiB 预算，不引入需要客户端重组的新分片协议，不直接裁剪 JSON 字节流，不重试已执行的工具。保留原工具数据也意味着本修复不减少模型处理大结果的开销，不保证报告内容或其他工具执行一定成功。

## 验证证据

环境为 Windows、现有 `.venv` Python 3.13；测试通过 `PYTHONPATH` 使用 `uv.lock` 指定的 agent-core 源码快照，不更换现有安装包。范围为本分支相对同步后的 dev-stable 的发送层修改。

1. 原实现运行新增发送回归：7 项失败、9 项通过，失败点均为应继续时却返回 False。
2. 执行以下范围，结果为 **557 项通过、2 项基线已有失败**：

   ```powershell
   .venv/Scripts/python.exe -m pytest tests/unit_tests/agentserver/test_ws_send.py tests/transport/test_dispatch_matrix.py tests/transport/test_push_registry.py tests/transport/test_default_path.py tests/transport/test_outbound_stream_hook.py -q -o addopts='--asyncio-mode=auto' --log-cli-level=CRITICAL --tb=short
   ```

   环境设置 `OPENJIUWEN_RUNTIME_LOG_FILE=none`，`PYTHONPATH` 为仓库及锁定依赖快照目录。两项既有失败为 `test_table_covers_expected_method_set`（新路由未同步预期表）和 `test_no_orphan_handler_methods`（`_handle_mcp_app` 未登记）；用基线版本的测试文件回放得到同样两项失败。没有修改这些无关问题。
3. 附件 NVD 记录离线回放：重新构造的消息 6,607,598 字节，原逻辑终止；修复后为 72,997 字节、`chat.tool_result`、非终止，源对象内容不变。该字节数来自脱敏附件重新编码，与原现场帧存在外壳及脱敏差异，不当作原帧逐字节重现。
4. 生成缩减前后信封，调用本地 relay-claw 实际 `extractDeepResearchTerminalKind`：completed/error/cancelled 判断一致，interaction 前后均非终态。仅只读调用，没有修改 relay-claw。

普通和租户流式 handler 的回归均验证后续 delta、最终 complete 及连续序号；WS、HTTP、SSE 验证发送内容一致且不超预算。上述开发阶段未联网重跑 NVD 或真实模型周报。

### 2026-12-03 本地 OfficeAce 真实运行验证

用户在已有定时任务对话中手动要求 `fetch_webpage` 直连 NVD API，`resultsPerPage=2000`、`max_chars=0`。会话记录为普通 `agent` 模式、`glm-5.3-flash`。服务实际记录两次 `AgentServer tool result display reduced`：

| 时间（北京时间） | 原始帧字节数 | 发送字节数 | 预算字节数 |
| --- | ---: | ---: | ---: |
| 10:01:43 | 7,291,604 | 72,409 | 6,291,456 |
| 10:02:14 | 7,367,732 | 70,236 | 6,291,456 |

缩减后继续抓取、读取 offload 文件并输出最终回复，运行摘要为 `status=ok`、`chat_errors=0`。独立解析三份落盘 `.json` 得到 2000 + 2000 + 268 条记录，共 4268 个唯一 CVE ID，与接口 `totalResults` 一致。这证明该入口在真实大结果下已命中发送保护，并保留可供后续分析使用的完整数据。

本轮模型通过正则扫描折行 `.txt` 得到的严重度统计有误，最后一条分析命令耗时约 237 秒；这些属于后续数据分析和命令效率问题，不是客户端发送缩减造成的数据丢失。本轮未覆盖 Flash 模式的 `web_flash`，当前缩减规则不支持该工具名；也未进行 OfficeAce 安装包端到端验证。后续变更字段契约、codec 或 Sink 时需重验。

### 2026-12-03 CodeCheck 条件复杂度修订

PR !11617 的 CodeCheck 导出报告指出工具结果识别条件包含 7 个布尔判断，超过 G.CTL.03 的 3 个限制。将原条件拆为非最终分片、自定义事件、文本工具结果三个命名判断，再组合判断；每处最多 3 个条件，不增加工具范围或改变缩减行为。

沿用上述依赖环境，运行 `test_ws_send.py`、`test_dispatch_matrix.py`、`test_default_path.py`，使用 `-k 'not test_table_covers_expected_method_set and not test_no_orphan_handler_methods'` 排除上述已确认的基线失败，结果为 **498 项通过、2 项排除**。覆盖缩减后继续执行、原对象保持不变、终态字段保留及 WS/HTTP/SSE 行为；远端 CodeCheck 结果以平台重新执行为准。
