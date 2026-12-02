---
id: B_20261202_1056_detect-query-language-provider
title: 查询语言检测清洗、en 守卫与可选 lingua 后端
type: B
author: whds5279
author_email: 2755136018@qq.com
designs: []
design_note: 沿用 7491 的回合语言决议链与 UserTurn 信封契约；本次修复检测器误判并接入可选 lingua，不新增独立设计。
modules:
  - jiuwenswarm/common/i18n
  - jiuwenswarm/common/schema
  - jiuwenswarm/server/runtime/agent_adapter
  - jiuwenswarm/server/worker
files:
  - jiuwenswarm/common/i18n/__init__.py
  - jiuwenswarm/common/i18n/translate.py
  - jiuwenswarm/common/i18n/language_detection/__init__.py
  - jiuwenswarm/common/i18n/language_detection/heuristic.py
  - jiuwenswarm/common/i18n/language_detection/lingua_backend.py
  - jiuwenswarm/common/schema/chat_send.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/worker/execution_host.py
  - tests/unit_tests/common/test_i18n_translate.py
  - tests/unit_tests/common/test_query_language_detector.py
  - tests/unit_tests/agentserver/test_request_language_context.py
  - pyproject.toml
---

# 查询语言检测清洗、en 守卫与可选 lingua 后端

## 现象与影响

Issue #7625（7491 遗留）：`detect_query_language()` 按「汉字 / ASCII 字母」占比二分类，导致：

- 中文 query 夹英文报错栈、URL、长标识符时被稀释成 `en`；若发生在首轮，
  `session_language` 固化后整会话文案语言错误。
- `en` 是「非中文 ASCII 字母」的 else 兜底：法语/德语、纯代码/URL/标识符、
  短含糊输入都可能判 `en`。
- 日文含汉字被判 `zh`；英文引用中文短语被判 `zh`。
- 已有固化语言没有会话内纠正通道（显式参数被存值覆盖）。

## 根因

1. 未剥离非自然语言（代码、URL、报错栈、代码 token）即统计分母。
2. `en` 缺少低置信 abstain 与自然语言证据守卫。
3. 日文假名不计入，含汉字日文直接落入 `zh`。
4. 入口 `_resolve_session_language()` 优先返回存量，显式值无法覆盖。

## 修复决策

采用 A + B 两态，共用契约 `detect_query_language(text) -> "zh" | "en" | None`，
`None` 表示 abstain（回退显式/上一轮/偏好链）。

### A. 未引入 lingua（默认，零新增依赖）

- 新增 `language_detection.heuristic`：
  - 清洗 fenced/inline code、URL、报错栈区域、代码行、代码 token 与代码关键字；
  - 计数前过滤 `def/async/await/return` 等关键字；
  - `cjk/latin >= 0.25` → `zh`；`en` 需自然语言英文证据（功能词 + 最少字母数）；
  - 纯 URL/标识符/代码、短输入、含糊混排 → `None`；
  - 假名占比不低于汉字时 → `None`，不再硬判 `zh`。
- 阈值保持 `0.25`，不孤立调参。

### B. 引入 lingua（可选依赖）

- `pyproject.toml` 新增 optional extra `language-detection`：
  `lingua-language-detector==2.1.1; python_version < "3.14"`。
  - 2.1.1 覆盖 CPython 3.11–3.13；3.14 不安装该 extra，自动回退 A。
- 运行时 provider 选择：
  - `JIUWENSWARM_QUERY_LANGUAGE_DETECTOR=auto|heuristic|lingua`，默认 `auto`；
  - lingua 不可用或初始化/运行异常时回退 heuristic，不阻断请求；
  - `from_all_languages()` + `with_minimum_relative_distance`（默认 0.05，
    可由 `JIUWENSWARM_QUERY_LANGUAGE_MIN_RELATIVE_DISTANCE` 覆盖）；
  - 只接受 `CHINESE` / `ENGLISH`；日/韩/其它拉丁语 → `None`。
- Worker 启动时后台预热：`execution_host.spawn_background(... asyncio.to_thread(warmup))`，
  避免首个请求承担模型加载延迟。

### 显式覆盖

- `interface.py` 新增 `_explicit_turn_language()` 与 `_resolve_turn_session_language()`；
  `process_message` / `execute_message` / `process_message_stream` 与 `_build_inputs`
  统一 `explicit > CV > stored`。
- `match` 经 `try_normalize` 返回 `None`，表示跟随内容，不覆盖。
- `chat_send.py` 补 `preferred_response_language: Literal["zh","en","match"]` 声明。
- 写入仍由 chat 回合记录搭车完成，入口解析保持只读。

## 改动文件

见 frontmatter `files`。

## 验证

环境：Windows 11 / CPython 3.12.16 / `JIUWENSWARM_DATA_LAYOUT=legacy`（跳过本机
Windows 符号链接迁移前置）/ `--no-cov`（避免全量覆盖率报告耗时）。

定向 UT（`jiuwenswarm/` 下）：

```bash
export JIUWENSWARM_DATA_LAYOUT=legacy
PYTHONPATH=. ./.venv/Scripts/python.exe -m pytest --no-cov -q \
  tests/unit_tests/common/test_i18n_translate.py \
  tests/unit_tests/common/test_query_language_detector.py \
  tests/unit_tests/common/test_i18n_language_defaults.py \
  tests/unit_tests/agentserver/test_request_language_context.py \
  tests/unit_tests/enterprise/test_preferred_language_memo.py \
  tests/unit_tests/server/test_session_metadata.py \
  tests/unit_tests/server/test_user_turn.py
```

结果：**341 passed**。

团队相关：

```text
tests/unit_tests/agentserver/test_team_helpers.py
tests/unit_tests/agentserver/test_team_config_loader.py
→ 373 passed, 2 skipped
```

说明：该批次禁用 addopts 导致一个 async 用例因缺少 `--asyncio-mode=auto` 失败；
按仓库 `pytest.ini` 单独重跑该用例通过，与本次改动无关。

lingua 实际后端（隔离目录安装 2.1.1 后 `auto` 选中 lingua）：

| 样本 | 结果 |
|---|---|
| 中文 + 多行 Traceback | zh |
| `把 process_user_request 改成 async def` | None（回退偏好 zh） |
| `Please fix the login bug.` | en |
| `Why does 无法连接数据库 show up in the logs?` | en |
| 日文 / 法语 / 纯代码 / `ok` | None |
| `Translate 帮我看看这个报错 into English` | zh（#4 已知遗留） |

## 风险与遗留

- **未更新 `uv.lock`**：`uv lock --check` 需刷新 git 依赖，本次环境超时未完成；
  合入前需在可联网环境执行 `uv lock`，否则 `uv sync --extra language-detection`
  可能提示 lock 过期。
- lingua 2.1.1 不覆盖 CPython 3.14；3.14 安装 extra 时不装 lingua，走 A。
- `scripts/build.sh` 使用 `uv sync --all-extras`，因此构建/开发环境会安装 lingua
  （约 +91MB）；若需保持体积，应改用 dependency-group 或调整构建参数。
- `lingua 2.2.0` / Python 3.14 行为未验证。
- `#4`（英文引用大段中文）、纯汉字日文、罗马化中文仍可能误判；需先验或后续 LID/规则。
  专项方案：`dev-local/issue/7625/issue4-matrix-language-plan.md`（目标语言指令、引用剥离、cue language、segment/先验）。
- 团队 persona/rails 已建队后不会因显式覆盖重建，彻底切换仍需新开会话。
- 非英文拉丁语在 A 下依赖英文功能词守卫，个别句子可能仍判 `en`；B 下映射为 `None`。

## 回滚

- 代码回滚 `language_detection/`、`translate.py` 委托、`interface.py` 覆盖逻辑与
  `execution_host.py` 预热即可回到旧实现。
- B 可通过 `JIUWENSWARM_QUERY_LANGUAGE_DETECTOR=heuristic` 立即关闭 lingua；
  或卸载 optional extra。
