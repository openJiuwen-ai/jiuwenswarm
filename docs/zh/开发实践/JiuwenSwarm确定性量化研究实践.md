# 将智能体作为可替换组件：基于 JiuwenSwarm 构建确定性守门量化研究流水线

## 引言

多数基于大模型的金融或量化原型，习惯将整条流水线（数据清洗、回测计算、指标统计与结果自评）全部交给 Agent 对话循环。在真实工程实践中，这种模式往往会触发三类严重的量化失效：

1. **隐性前视偏差（Look-Ahead Leakage）** — 免费行情源的 `adjusted_close` 会用未来分红与拆股逆向调整历史价格；未受约束的模型生成代码极易泄露未来信息。
2. **未记录的多重检验（P-Hacking）** — 多轮对话容易遗忘先前失败的策略尝试，只汇报幸存回测会严重虚高夏普比率。
3. **自我证实偏差** — 当同一 Agent 既提出策略又评审自身结果时，容易弱化样本外衰减、高换手与交易成本拖累。

本文总结了来自 284 次提交的 **Autonomous Trading System（ATS）** 真实工程经验，并开源了独立的第三方社区参考工具包（[ats-quant-kit](https://github.com/rairurairu/ats-quant-kit)，固定提交 `496c823196c3e39ede2d06f15e451c4b4a98fa0d`，非 JiuwenSwarm 官方维护或受支持组件）：**由确定性 Python 宿主掌控外层控制流、数据时钟、数学计算、实验台账与统计闸门；JiuwenSwarm（`jiuwenswarm-process`、`jiuwenswarm chat` 或本地 Gateway WebSocket）仅作为可替换、受 Schema 校验的推理组件接入。**

---

## 架构设计：量化场景下的“脑手分离”

```mermaid
flowchart LR
    H["确定性宿主<br/>(时钟、OHLCV 校验、台账、统计闸门)"] -->|"带时间戳的 JSON 上下文<br/>(无未来数据、无密钥)"| A["可替换 Agent 组件<br/>(JiuwenSwarm / Copilot / Codex / API)"]
    A -->|"不可信 JSON 提案"| V["确定性 Schema 与 AST 校验<br/>(禁止 adjusted_close、负延迟、安慰剂)"]
    V -->|"合法因果 AST"| E["去泄漏滚动验证 Walk-Forward CV<br/>+ 前缀截断因果校验 <= 1e-12<br/>+ 2x 成本压力与换手缓冲"]
    E -->|"只追加 SQLite"| L["实验台账 Experiment Ledger<br/>(累计有效检验次数 N_eff)"]
    L --> G["统计准入闸门<br/>(CSCV/PBO、DSR、Hansen SPA)"]
    G -->|"仅传实测结果"| R["质疑式 Agent 复盘<br/>(不可覆盖未通过的闸门)"]
```

| 层级 | 负责方 | 核心职责 |
| --- | --- | --- |
| **推理组件层** | JiuwenSwarm（或任意可替换 CLI 适配器） | 在查看样本外收益前提出可证伪的经济假设与因果因子 AST 表达式；对确定性实测结果与风险给出诚实解读。 |
| **确定性守门层** | Python（`ats-quant-kit`） | 执行 OHLCV/拆股校验、AST 因果不变性（`verify_causal_invariance`）、前缀截断因果复算（`<= 1e-12`）、去泄漏滚动回测、成本压力、只追加 SQLite 试验台账、CSCV/PBO、自相关修正 DSR、Hansen SPA 与安慰剂拦截。 |
| **执行边界层** | 脱离 Agent 控制的人工操作边界 | 模拟/纸上研究优先；未实现且严禁授权实盘自动下单。 |


---

## 将 JiuwenSwarm 作为组件接入的三种方式

1. **进程式一次性 CLI（`jiuwenswarm-process --run-json`）与 Python SDK（`sdks/python/`）**：适合定时任务与 CI，无需常驻 Gateway，可在单次请求中强制约束 `output_schema`、`max_turns` 与**按工具显式声明的单次 `permissions.tools` 策略**（`run_shell: deny`、`write_file: deny`、`edit_file: deny`）。注意：全局工具安全护栏（`permissions.enabled`）为 opt-in（默认 `false`）且无“未列出即默认拒绝”兜底；在 CI 或无头无人值守场景中，必须显式列出全部需要拒绝的副作用工具（并配合窄化 `agent.tools` 白名单），避免未声明工具回落到全局默认策略（`allow`/`ask`，其中 `ask` 在无交互审批方时会失败）。
2. **Gateway CLI（`jiuwenswarm chat --json`）**：通过隔离的 `--session` UUID 连接已有 Gateway 执行单轮推理。
3. **本地 Gateway WebSocket（`ws://127.0.0.1:19001/tui`）**：让 Windows/macOS 桌面端安装的 JiuwenSwarm 也能直接通过标准 `connection.ack` -> `chat.send` 帧协议作为可插拔组件运行。注意：`channel_id="tui"` 同一时间仅允许**单个活跃 WebSocket 客户端**，新连接会顶替该路由上已打开的 TUI 或 `jiuwenswarm chat` 连接；因此 `/tui` 仅适合独占式本地单客户端运行，并发或 CI 自动化请优先使用 `jiuwenswarm-process`。

第三方社区参考仓库（[ats-quant-kit](https://github.com/rairurairu/ats-quant-kit)，**非 JiuwenSwarm 官方受支持组件**；请在本地或 CI 执行前先自行审计源码，并固定到下方实测所使用的精确提交）复现命令：

```bash
# 固定到精确的第三方提交，并在执行前审计源码
git clone https://github.com/rairurairu/ats-quant-kit.git
cd ats-quant-kit
git checkout 496c823196c3e39ede2d06f15e451c4b4a98fa0d

# 运行独立二套实现算术校验与前视/安慰剂负向对照测试
python -m ats_kit.cli verify-independent --data examples/sample_multi_asset_panel.csv --benchmark BMK

# 以 JiuwenSwarm 作为可替换组件运行完整确定性闭环
python -m ats_kit.cli propose-and-test \
  --adapter workswarm-ws \
  --data examples/sample_multi_asset_panel.csv \
  --benchmark BMK \
  --ledger-dir outputs/my_run/ledger \
  --family my_family \
  --output outputs/my_run/result.json
```

---

## 跨 Harness 实测验证结果

在 Windows 11（Python 3.12.16）上使用固定提交 `496c823196c3e39ede2d06f15e451c4b4a98fa0d` 的 `ats-quant-kit`，针对同一份公开的 9 标的面板（8 只可交易 ETF：`XLK, XLF, XLE, XLV, XLI, TLT, GLD, IWM`，外加基准 `SPY`，共 626 个交易日，`2024-06-03..2026-11-30`，10 bps 手续费 + 5 bps 滑点，2x 成本压力，5% 换手死区）以及离线合成 240 交易日面板实测结果如下：

| 测试用例 | 组件适配器 | 提出因子（持仓周期） | 净收益 | 2x 成本压力收益 | 等权基准 | 前缀因果误差 | CPCV PBO / DSR / SPA p | 闸门结论 |
| --- | --- | --- | ---: | ---: | ---: | ---: | :---: | :---: |
| 8 ETF + SPY（626日） | `deterministic` | `vol_scaled_excess_mom_20d`（5日） | +26.69% | +22.88% | +27.49% | `0.0` | 60.7% / 0.360 / 0.523 | **拒绝** |
| 8 ETF + SPY（626日） | `copilot`（1.0.88） | `risk_scaled_relative_momentum`（5日） | +26.69% | +22.88% | +27.49% | `0.0` | 60.7% / 0.360 / 0.523 | **拒绝** |
| 8 ETF + SPY（626日） | **JiuwenSwarm**（`workswarm-ws`） | `risk_adj_momentum_60`（10日） | +23.71% | +21.49% | +26.37% | `0.0` | 32.1% / 0.361 / 0.590 | **拒绝** |
| 离线合成面板（240日） | **JiuwenSwarm**（`workswarm-ws`） | `vol_adj_rel_momentum_20`（5日） | +13.01% | +12.00% | +22.29% | `0.0` | 0.0% / 0.018 / 0.464 | **拒绝** |

核心发现：
- **诚实识别“伪盈利”**：上述策略虽呈现 +13% 至 +27% 的表观正收益，但全部未通过等权基准、2x 成本压力、CPCV/PBO 与 DSR 统计闸门；在接收确定性实测结果后，JiuwenSwarm 明确给出“假设未获支持（Hypothesis NOT supported）”的复盘结论。
- **跨时钟防误算**：当台账中同时存在 5 日与 10 日不同调仓时钟的试验时，实验台账自动返回 `abstain_unaligned_clocks` 弃权，避免跨时钟强行计算无效的 PBO。

---

## 踩坑记录与工程启示

1. **不要仅靠提示词约束 JSON 长度与结构**：实测中模型偶尔会返回超出数组上限的条目或包裹 Markdown 代码块，宿主端必须做确定性 Schema 校验并采用 fail-closed 策略。
2. **禁止在因子表达式中直接使用 `adjusted_close`**：改用前向复利因果总收益 `tr_close` 并辅以内部截断前缀复算（`<= 1e-12`），可彻底杜绝分红拆股带来的隐性前视泄漏。
3. **区分桌面端 Gateway 与进程式 CLI**：Windows 桌面端默认暴露 `ws://127.0.0.1:19001/tui`（Gateway）与 `ws://127.0.0.1:19000/ws`（WebChannel），无头环境则使用 `jiuwenswarm-process --run-json`，同时适配两者可实现笔记本与服务器无缝迁移。
4. **第三方社区参考仓库**：完整代码、单元测试与跨框架 `SKILL.md` 见 [https://github.com/rairurairu/ats-quant-kit](https://github.com/rairurairu/ats-quant-kit)（固定提交 `496c823196c3e39ede2d06f15e451c4b4a98fa0d`；由社区维护，非 JiuwenSwarm 官方受支持组件，执行前请先自行审计源码）。
