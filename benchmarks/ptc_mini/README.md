# JiuwenSwarm PTC Mini Benchmark (`benchmarks/ptc_mini`)

面向 **JiuwenSwarm PTC（Programmatic Tool Calling）模式** 的 5 题本地自闭环小规模成对评测套件（**ON vs OFF**）。

设计严格对齐《PTC 与 Code Mode 官方及第三方评测数据集与结论对比》4.2 节的高甜区选型原则，全部任务均可在本地执行、零侵入 `jiuwenswarm` 与 `agent-gateway` 主业务代码，并同时采集**输出结果（确定性规则 Verifier）**与**会话历史（Token / 轮次 / 耗时 / PTC 编排行为审计）**。

---

## 1. 任务矩阵（5 题全正例甜区）

所有任务均通过 `agent-gateway` WebSocket 流式 `chat.send` 入口成对执行（`ptc.work.normal` vs `agent.work.normal`；`ptc.code.normal` vs `agent.code.normal`）：

| ID | Profile | 场景名称 | 命中的 4.2 甜区特征 | 覆盖的工具组合与编排形态 |
|---|---|---|---|---|
| **T1** | `work` | 重度 MCP 分页审计与 Skill 规则汇总 | 高扇出（20 条分页 / 15 条详情）、低信噪比（~48 KB JSON 噪音）、双 MCP 联动、确定性计算 | `skill_tool`（`ptc-expense-audit`）+ `ptc_bench_ops`（分页/详情）+ `ptc_bench_calc`（汇率/签名校验）+ `write_file` |
| **T2** | `work` | 离线多跳 Web 检索、并发抓取与能效计算（迷你 GAIA-Text L2） | 3 跳检索编排、高噪音长 HTML 过滤、并发网页抓取、语义否定判断 | `mcp_paid_search`（Bocha）+ `fetch_webpage`（并发抓 `127.0.0.1` 长报告 & 芯片页）+ `ptc_bench_calc` + `write_file` |
| **T3** | `code` | 多文件复合条件代码审计、批量重构与单测回归 | 36 文件高扇出、3 重复合条件防盲改、批量重构与单测闭环 | `glob` + `grep` + `read_file`（并发）+ `edit_file` + `write_file` + `bash`（`pytest`） |
| **T4** | `work` | 跨源线上故障根因联查（全工具大满贯） | 日志 + 双 MCP + Web 检索 + Runbook 抓取 + Skill 定级 + SLA 赔付全链路多跳 | `skill_tool` + `glob`/`grep`/`read_file`（12 份 ~5000 行日志）+ `ptc_bench_ops` + `mcp_paid_search` + `fetch_webpage` + `ptc_bench_calc` + `write_file` |
| **T5** | `code` | 跨层调用链影响面追踪与精准定向修复（Code Graph Multi-hop BFS） | 39 文件分层服务仓、别名重导出 + JSON 动态映射（V8 原生 `JSON.parse()`，防单次 `grep` 捷径）、4 跳并发 BFS（3 暴露 + 3 剪枝）+ 精准修复 | `ptc_bench_ops`（废弃符号 & 激活租户）+ `glob` + `grep` + `read_file`（分层并发 BFS）+ `edit_file` + `write_file` + `bash`（`pytest`） |

---

## 2. 目录结构

```text
benchmarks/ptc_mini/
├── manifest.py                      # T1-T5 元数据与 Prompt 模板
├── fixtures/
│   ├── data_store.py                # 固定种子 (20261211) 单一真源数据、业务公式与 Ground Truth
│   ├── generator.py                 # 每次运行生成隔离干净工作区（含 .agents/skills/、代码仓、日志）
│   ├── local_web_server.py          # 127.0.0.1 线程安全 HTTP 服务（托管 HTML 长文档 + Bocha v1 兼容 /v1/web-search）
│   ├── skills/
│   │   ├── ptc-expense-audit/SKILL.md
│   │   └── ptc-incident-triage/SKILL.md
│   └── mcp_servers/
│       ├── http_mcp_base.py         # 异步 ASGI Streamable HTTP MCP 底座（uvicorn + asyncio.Semaphore(8) 真并发）
│       ├── stdio_mcp_base.py        # 底层 JSON-RPC 2.0 协议核心（同时保留 stdio 兼容入口）
│       ├── ops_data_mcp.py          # 本地 MCP #1（ptc_bench_ops，默认 http://127.0.0.1:18766/mcp）
│       └── policy_calc_mcp.py       # 本地 MCP #2（ptc_bench_calc，默认 http://127.0.0.1:18767/mcp）
├── verifiers/                       # 纯确定性规则判分器（无 LLM judge 噪声；T3/T5 含 AST + pytest 校验）
├── gateway_client.py                # Gateway WebSocket 流式 chat.send 客户端与事件流落盘
├── history_analyzer.py              # history.jsonl + ws_events.jsonl + ptc_outputs/ 解析与 PTC 行为审计
├── report.py                        # ON vs OFF 成对对比报告生成（report.md + summary.json）
├── runner.py                        # CLI 总入口
└── tests/test_benchmark_selfcheck.py # 全链路离线自检测试
```

---

## 3. 零侵入接入说明

本套件**不修改任何 `jiuwenswarm` 或 `agent-gateway` 业务代码**，通过现有标准配置接入：

1. **生成准备目录与配置覆盖片段**（含双本地 `streamable-http` MCP 与全部 Memory 关闭项，不调用任何模型）：
   ```bash
   .venv/Scripts/python.exe -m benchmarks.ptc_mini.runner --prepare-only
   ```
   也可一键将双 `streamable-http` MCP（默认 `18766`/`18767`）及 Memory 关闭项安全写入 `~/.jiuwenswarm/config/config.yaml`（自动先保存 `.bak` 备份）：
   ```bash
   .venv/Scripts/python.exe -m benchmarks.ptc_mini.runner --sync-mcp-in-config ~/.jiuwenswarm/config/config.yaml
   .venv/Scripts/python.exe -m benchmarks.ptc_mini.runner --disable-memory-in-config ~/.jiuwenswarm/config/config.yaml
   ```
   Runner 执行评测时会自动拉起 `ptc_bench_ops`（默认 `127.0.0.1:18766/mcp`）与 `ptc_bench_calc`（默认 `127.0.0.1:18767/mcp`）两个异步 Streamable HTTP MCP 服务（默认 `--mcp-max-concurrency 8`，也可通过 `--ops-mcp-port 0 --calc-mcp-port 0 --sync-mcp-config` 使用随机端口并自动同步配置），并在评测结束时自动关闭。
2. **确认 PTC 与权限前提**（P0 门禁要求）：
   - `JIUWENSWARM_PTC_ENABLED=true`（或在 `config.yaml` 中设置 `ptc.enabled: true`）；
   - 权限档位为 `full_access`（同时确保 `fetch_webpage` 允许抓取 `http://127.0.0.1:<port>/pages/...`）。
3. **Skill 与交替执行顺序**：
   - 每个任务工作区已自带 `<workspace>/.agents/skills/<skill>/SKILL.md`，且 `chat.send` 对齐 Web/TUI 真实入口显式传入 `params.skills`；
   - Runner 默认采用 `--order alternating`（奇数题 ON→OFF，偶数题 OFF→ON），消除冷启动与缓存顺序偏差。
4. **Web Search（Bocha）两种零侵入运行方式**：
   - **离线完全自闭环模式（默认，`--search-mode local`）**：
     启动 `jiuwenswarm` AgentServer 前设置环境变量（仍使用已配好的 `BOCHA_API_KEY`，且建议清空 `PERPLEXITY_API_KEY` 防止 `paid_search(provider="auto")` 优先路由到 Perplexity）：
     ```powershell
     $env:BOCHA_API_URL = "http://127.0.0.1:18765/v1/web-search"
     ```
     Runner 启动时会自动在 `127.0.0.1:18765` 托管 Bocha v1 兼容检索接口与全部高噪音 HTML 长文档，T2/T4 100% 离线确定复现。
   - **直连线上 Bocha + 本地网页模式（`--search-mode live`）**：
     若不想重启已运行的 AgentServer，直接加 `--search-mode live`，`paid_search` 走真实 Bocha API，长文档抓取仍固定指向本地 `127.0.0.1:18765/pages/...`，保持确定性判分。
5. **Web Research 抓取预算**：本轮 benchmark 默认使用 `WEB_RESEARCH_MAX_FETCHES=20` 与 `WEB_RESEARCH_TIMEOUT_SECONDS=300`，避免默认预算过小导致批量抓取被当作正常结果继续扩散。
   - `--backend dsh` 时，Runner 会把两个变量注入每个 DSH 子进程：
     ```powershell
     .venv/Scripts/python.exe -m benchmarks.ptc_mini.runner --backend dsh `
       --web-research-max-fetches 20 --web-research-timeout-seconds 300
     ```
   - 默认 `--backend gateway` 连接的是已启动的外部 AgentServer/Gateway，Runner 无法事后修改其环境。启动服务与执行 Runner 前应在同一个 PowerShell 中设置：
     ```powershell
     $env:WEB_RESEARCH_MAX_FETCHES = "20"
     $env:WEB_RESEARCH_TIMEOUT_SECONDS = "300"
     # 在此 shell 中启动 AgentServer/Gateway，再执行 Runner
     ```
     POSIX shell 使用 `export WEB_RESEARCH_MAX_FETCHES=20` 与 `export WEB_RESEARCH_TIMEOUT_SECONDS=300`。Runner 会将请求值与 Gateway 父进程实际环境一起写入报告元数据；环境不匹配时会打印上述启动提示。

---

## 4. 运行命令

### （1）运行本地离线自检（验证 Fixture、两个 MCP Server、本地 HTTP/Bocha、5 个 Verifier 与历史解析）
```bash
.venv/Scripts/python.exe -m pytest benchmarks/ptc_mini/tests/test_benchmark_selfcheck.py --no-cov -v
```

### （2）仅构造全部 5 题工作区与配置片段（不发请求）
```bash
.venv/Scripts/python.exe -m benchmarks.ptc_mini.runner --prepare-only
```

### （3）连接已启动的 Gateway 执行成对评测（默认 ON/OFF 各 1 次）
```bash
.venv/Scripts/python.exe -m benchmarks.ptc_mini.runner \
  --gateway-url ws://127.0.0.1:19000/ws \
  --runs 1 \
  --search-mode local \
  --web-research-max-fetches 20 \
  --web-research-timeout-seconds 300
```
可按需筛选子集，例如只跑 T1 与 T5：
```bash
.venv/Scripts/python.exe -m benchmarks.ptc_mini.runner --tasks T1 T5 --runs 1
```

### （4）离线重跑 Verifier 与会话历史分析
```bash
.venv/Scripts/python.exe -m benchmarks.ptc_mini.runner --verify-existing benchmarks/ptc_mini/runs/<run_id>
```

---

## 5. 输出指标与产物

每次运行会在 `benchmarks/ptc_mini/runs/<run_id>/` 下落盘：
- `report.md` / `summary.json`：ON vs OFF 成对对比总表（Pass Rate、Input Token Δ、LLM Round-Trips Δ、Latency Δ、PTC 内部子调用数与最大观测并发度）；
- `<task>_<variant>_r<n>/workspace/`：隔离后的任务工作区与产出文件；
- `<task>_<variant>_r<n>/ws_events.jsonl`：Gateway 推送的完整事件流；
- 自动关联 `<JIUWENSWARM_DATA_DIR>/profile/agent/sessions/<session_id>/history.jsonl` 与 `ptc_outputs/`，提取 4 维核心指标与 PTC 脚本一次成功率、`tool_search` → `tool_call` 发现合规性。
