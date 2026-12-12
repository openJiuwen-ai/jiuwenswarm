# Intelligence as a Component: Building a Deterministic-Gatekeeper Quantitative Research Pipeline with JiuwenSwarm

## Introduction

Most LLM-driven finance prototypes put an agent chat loop in charge of the entire trading or research pipeline—data loading, backtesting, metric calculation, and self-grading. In practice, that pattern hits three severe quantitative failure modes:

1. **Silent look-ahead leakage** — Free market data feeds (`adjusted_close`) retroactively divide historical prices by future dividends and splits; unguarded model-generated code easily leaks future bars.
2. **Unlogged multiple testing (p-hacking)** — Chat sessions forget prior failed prompts; reporting only the surviving backtest inflates apparent Sharpe ratios.
3. **Self-confirming reviews** — When the same agent designs a strategy and grades its own numbers, it rationalizes weak out-of-sample results, high turnover, and transaction-cost drag.

This practice note documents a real, production-tested alternative distilled from a 284-commit **Autonomous Trading System (ATS)** and packaged as a standalone third-party community reference kit ([ats-quant-kit](https://github.com/rairurairu/ats-quant-kit), pinned at commit `496c823196c3e39ede2d06f15e451c4b4a98fa0d`, not officially maintained or supported by JiuwenSwarm): **deterministic Python owns the outer control loop, clocks, math, ledger, and gates, while JiuwenSwarm (`jiuwenswarm-process`, `jiuwenswarm chat`, or the local Gateway WebSocket) plugs in as a replaceable, schema-validated reasoning component.**

---

## Architecture: Brain-Hand Separation in Finance

```mermaid
flowchart LR
    H["Deterministic Host<br/>(Clocks, OHLCV Checks, Ledger, Gates)"] -->|"Dated JSON context<br/>(no future data, no secrets)"| A["Replaceable Agent Component<br/>(JiuwenSwarm / Copilot / Codex / API)"]
    A -->|"Untrusted JSON proposal"| V["Deterministic Schema & AST Guard<br/>(blocks adjusted_close, neg delay, placebo)"]
    V -->|"Valid causal AST"| E["Purged Walk-Forward CV<br/>+ Prefix Causality <= 1e-12<br/>+ 2x Cost Stress & Turnover Buffer"]
    E -->|"Append-only SQLite"| L["Experiment Ledger<br/>(Cumulative Effective Trials N_eff)"]
    L --> G["Statistical Gate<br/>(CSCV/PBO, DSR, Hansen SPA)"]
    G -->|"Measured facts only"| R["Skeptical Agent Review<br/>(cannot override failed gates)"]
```

| Layer | Owner | Responsibility |
| --- | --- | --- |
| **Reasoning Component** | JiuwenSwarm (or swappable CLI adapter) | Proposes falsifiable economic hypotheses and causal factor AST expressions before seeing out-of-sample returns; interprets measured outcomes and risks. |
| **Deterministic Gatekeeper** | Python (`ats-quant-kit`) | Enforces OHLCV/split checks, AST causality (`verify_causal_invariance`), prefix truncation causality (`<= 1e-12`), purged walk-forward CV, transaction-cost stress, append-only SQLite trial accounting, CSCV/PBO, autocorrelation-adjusted DSR, Hansen SPA, and placebo blocking. |
| **Execution Boundary** | Human operator outside agent control | Paper-first; live real-money order execution is neither implemented nor authorized. |


---

## Integrating JiuwenSwarm as a Component

JiuwenSwarm fits this pattern cleanly through three interfaces:

1. **One-shot Process CLI (`jiuwenswarm-process --run-json`) / Python SDK (`sdks/python/`)**: Best for scheduled or CI runs—enforces per-invocation `output_schema`, `max_turns`, and an **explicit per-run `permissions.tools` policy** (`run_shell: deny`, `write_file: deny`, `edit_file: deny`) with zero daemon overhead. Note that global tool security guardrails (`permissions.enabled`) are opt-in (default `false`) with no implicit deny-all fallback: unattended CI/process runs must explicitly list all denied side-effect tools (and pair them with a narrow `agent.tools` allowlist) so omitted tools do not fall back to global defaults (`allow`/`ask`, where `ask` fails without an interactive approver).
2. **Gateway CLI (`jiuwenswarm chat --json`)**: Connects to an existing Gateway with an isolated `--session` UUID per turn.
3. **Native Gateway WebSocket (`ws://127.0.0.1:19001/tui`)**: Allows Windows/macOS Desktop JiuwenSwarm installations to serve as a drop-in local reasoning component via the standard `connection.ack` -> `chat.send` frame protocol. Note that `channel_id="tui"` allows only **one active WebSocket client at a time**—connecting a new client replaces any open TUI or `jiuwenswarm chat` connection on that route, so reserve `/tui` for dedicated single-client local runs and prefer `jiuwenswarm-process` for concurrent or CI automation.

Example commands from the third-party community repository ([ats-quant-kit](https://github.com/rairurairu/ats-quant-kit), **not officially supported by JiuwenSwarm**; audit the source code before running in local or CI environments, and pin the exact commit used for the measurements below):

```bash
# Pin the exact third-party commit and inspect the source before execution
git clone https://github.com/rairurairu/ats-quant-kit.git
cd ats-quant-kit
git checkout 496c823196c3e39ede2d06f15e451c4b4a98fa0d

# Run independent second-implementation & negative-control checks
python -m ats_kit.cli verify-independent --data examples/sample_multi_asset_panel.csv --benchmark BMK

# Run the full deterministic loop with JiuwenSwarm as the replaceable component
python -m ats_kit.cli propose-and-test \
  --adapter workswarm-ws \
  --data examples/sample_multi_asset_panel.csv \
  --benchmark BMK \
  --ledger-dir outputs/my_run/ledger \
  --family my_family \
  --output outputs/my_run/result.json
```

---

## Measured Cross-Harness Verification Results

Tested on Windows 11 (Python 3.12.16) using `ats-quant-kit` at commit `496c823196c3e39ede2d06f15e451c4b4a98fa0d` against a fresh 626-session 9-symbol public panel (8 tradable ETFs: `XLK, XLF, XLE, XLV, XLI, TLT, GLD, IWM`, plus benchmark `SPY`; `2024-06-03..2026-11-30`, 10 bps fee + 5 bps slippage, 2x cost stress, 5% turnover buffer) and a bundled 240-session offline synthetic panel:

| Case | Component Adapter | Proposed Factor (Horizon) | Net Return | 2x Stress Return | Equal-Weight | Prefix Causality Diff | CPCV PBO / DSR / SPA p | Gate Verdict |
| --- | --- | --- | ---: | ---: | ---: | ---: | :---: | :---: |
| 8 ETFs + SPY (626d) | `deterministic` | `vol_scaled_excess_mom_20d` (5d) | +26.69% | +22.88% | +27.49% | `0.0` | 60.7% / 0.360 / 0.523 | **REJECT** |
| 8 ETFs + SPY (626d) | `copilot` (1.0.88) | `risk_scaled_relative_momentum` (5d) | +26.69% | +22.88% | +27.49% | `0.0` | 60.7% / 0.360 / 0.523 | **REJECT** |
| 8 ETFs + SPY (626d) | **JiuwenSwarm** (`workswarm-ws`) | `risk_adj_momentum_60` (10d) | +23.71% | +21.49% | +26.37% | `0.0` | 32.1% / 0.361 / 0.590 | **REJECT** |
| Synthetic Offline (240d) | **JiuwenSwarm** (`workswarm-ws`) | `vol_adj_rel_momentum_20` (5d) | +13.01% | +12.00% | +22.29% | `0.0` | 0.0% / 0.018 / 0.464 | **REJECT** |

Key takeaways:
- **Reproducible negative findings**: All strategies posted superficially positive raw returns (+13% to +27%), yet failed equal-weight, stressed-cost, CPCV/PBO, and DSR gates. When fed measured gate outputs, JiuwenSwarm explicitly concluded *"Hypothesis NOT supported."*
- **Clock-alignment protection**: Pooling trials across different holding horizons (5d vs. 10d) caused the Experiment Ledger to automatically abstain (`abstain_unaligned_clocks`) rather than computing invalid cross-clock PBO.

---

## Production Pitfalls Hit and Lessons Learned

1. **Never rely on prompt wording alone for JSON bounds**: In real runs, models occasionally return 5 items when asked for `1..4` `key_risks`, or wrap JSON in Markdown fences. Always enforce host-side schema validation and fail closed.
2. **Ban retroactive `adjusted_close` in factor expressions**: Forward-compounded causal total-return series (`tr_close`) + interior prefix-truncation replay (`<= 1e-12`) eliminate hidden corporate-action look-ahead.
3. **Separate Windows Desktop Gateway vs. Process CLI**: Desktop installs expose `ws://127.0.0.1:19001/tui` (Gateway) and `ws://127.0.0.1:19000/ws` (WebChannel), whereas headless Python environments use `jiuwenswarm-process --run-json`. Supporting both makes the same workflow portable across laptops and servers.
4. **Third-party community reference repository**: Full runnable code, unit tests, and framework-agnostic `SKILL.md` are available at [https://github.com/rairurairu/ats-quant-kit](https://github.com/rairurairu/ats-quant-kit) (commit `496c823196c3e39ede2d06f15e451c4b4a98fa0d`; community-maintained and not officially supported by JiuwenSwarm—audit before execution).
