# json_repair 输入限长、超时与并发闸门（GHSA-xf7x-x43h-rpqh 缓解）

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_19 / json-repair-dos-guard |
| 关联模块 | `jiuwenswarm/common/safe_json_repair.py`（新增）、`common/utils.py::fix_json_arguments`、`symphony/llm.py::_json_content_from_response`、`agents/harness/common/tools/deepresearch/deepresearch_rewrite_fast_path.py::_decode_model_result` |
| 归档日期 | 2026-12-31 |
| 关联 spec | S_01_overview-and-boundaries.md（utils.py 职责分解） |
| 发现渠道 | 依赖安全公告 GHSA-xf7x-x43h-rpqh（`json-repair` 0.58.0 命中 High） |

## 复现场景

`json_repair` 逐字符扫描输入。工具参数解析、LLM 响应解析收到恶意或畸形的超长 JSON 时，修复过程会在请求线程长时间占用 CPU；三个直调入口均无长度、超时或并发约束：

- `common/utils.py::fix_json_arguments`（工具参数解析热路径）
- `symphony/llm.py::_json_content_from_response`（LLM 响应解析）
- `agents/harness/common/tools/deepresearch/deepresearch_rewrite_fast_path.py::_decode_model_result`（模型结果解码）

## 修复口径

新增统一包装模块 `common/safe_json_repair.py`（`safe_repair_loads` / `safe_repair_json`），三道防护：

1. **长度上限**：默认 256 KiB 字符（`JIUWENSWARM_JSON_REPAIR_MAX_CHARS` 可覆盖），超限不调用 `json_repair`，立即返回失败并记 warning；
2. **超时保护**：修复在工作线程执行，默认 5 秒（`JIUWENSWARM_JSON_REPAIR_TIMEOUT_SECONDS` 可覆盖），超时后调用方返回失败并记 warning；Python 无法安全强杀线程，工作线程自然结束；
3. **并发闸门**：在途修复线程（含超时后被遗弃线程）上限 4（`MAX_CONCURRENT_REPAIRS`），槽位满时立即失败不新建线程。

阈值非正值/非法值回退默认（不允许关闭保护）；非 `str` 输入直接失败；任何异常收敛为失败返回值（`loads`/`return_objects=True` 返回 `None`，`repair_json` 返回 `""`），日志仅记异常类名。`json_repair` 惰性导入，避免启动链提前加载。

调用点语义：

- `fix_json_arguments`：`safe_repair_loads` 成功且为 dict 走成功分支，否则回落既有 `_fix_missing_quotes` 降级（stage 名不变）；
- `_json_content_from_response`：`safe_repair_json(..., return_objects=False)`，失败返回 `""`；
- `_decode_model_result`：`safe_repair_loads` 后保留 `_validate_json_value_bounds`。

## 拒绝的方案

- 仅依赖升级 `json_repair`：上游暂无修复版可依赖，且超长输入仍可能造成 CPU 占用；
- 在请求线程直接调用 `json_repair` 不做隔离：超时与并发无法约束。

## 测试

- `tests/unit_tests/common/test_safe_json_repair.py`（22 例）：正常修复、超限拒绝且不调用 `json_repair`、边界值、超时、并发闸门、异常收敛、非 `str`、env 覆盖与非法值回退、超大整数 env 值不抛 `OverflowError`、`fix_json_arguments` 走包装。
