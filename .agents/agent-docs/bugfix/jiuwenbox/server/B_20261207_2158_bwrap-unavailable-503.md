---
id: B_20261207_2158_bwrap-unavailable-503
title: 宿主机缺少 bwrap 时创建沙箱返回 503，不再 201 + phase=error
type: B
author: Huazijiayou
author_email: yaohua@huawei.com
modules:
  - jiuwenbox/src/jiuwenbox/server
files:
  - jiuwenbox/src/jiuwenbox/server/runtime/errors.py
  - jiuwenbox/src/jiuwenbox/server/runtime/process.py
  - jiuwenbox/src/jiuwenbox/server/sandbox_manager.py
  - jiuwenbox/src/jiuwenbox/server/app.py
  - jiuwenbox/src/jiuwenbox/models/common.py
  - jiuwenbox/tests/unit/test_sandbox_unavailable.py
designs: []
design_note: 针对创建期运行时可用性探测的最小修复，不改 HTTP 成功响应结构、policy 模型与既有 runtime 行为；仅在运行时明确不可用时提前失败。
---

# 宿主机缺少 bwrap 时创建沙箱返回 503，不再 201 + phase=error

## 现象与根因

Linux 宿主机没有安装 `bwrap`（或 `bwrap` 不在 box-server 的 PATH 中）时，`POST /api/v1/sandboxes` 仍返回 **201**，响应里的沙箱 `phase` 随后变成 `error`；`/health` 也没有任何"当前宿主不能创建沙箱"的信号，调用方只能通过创建后再观察 `phase` 才能发现不可用。

根因在创建链路缺少前置探测：

1. `ProcessRuntime.create` 在 Linux 上启动 `bwrap`，二进制缺失时抛 `FileNotFoundError`；
2. `SandboxManager.create_sandbox` 先注册、落盘 `SandboxRef(phase=PROVISIONING)`，再调用 `runtime.create`；
3. 运行时的异常被 `except Exception` 捕获，沙箱被标记为 `SandboxPhase.ERROR`，但方法正常返回；
4. 路由按 `response_model=SandboxRef, status_code=201` 返回，于是调用方看到"创建成功但立刻失败"。

## 修复决策

1. `ProcessRuntime` 新增 `check_available() -> str | None`：Linux 用 `shutil.which("bwrap")` 探测，缺失时返回明确的失败原因；Windows 不做创建期探测，返回 `None`，保持该平台既有行为。
2. `SandboxManager._prepare_and_start` 在 `runtime_name` 解析完成（含 `policy.runtime=lite` 的合成分支与 `normalize_sandbox_runtime`）之后、写入 `_policies` 与 policy 文件之前探测：用 `sandbox_unavailable_reason(self._runtime_for(ref))` 判定，返回原因时抛 `SandboxUnavailableError`，由既有 `_RegistrationRolledBack` 回滚注册，不留下 `PROVISIONING` / `ERROR` 孤儿记录。放在 runtime 解析之后是关键：`lite` / `conch` 沙箱不依赖 `bwrap`，不能被按 process runtime 误拒。
3. `SandboxUnavailableError` 加入 `server/runtime/errors.py`；`app.py` 注册异常处理器，映射为 **503**，响应体 `{"error": "sandbox_unavailable", "detail": <原因>}`。
4. `/health` 的 `sandbox_supported` 复用同一判定函数 `sandbox_unavailable_reason`，反映的是**默认 process runtime** 的可用性：`False` 只说明 `bwrap` 缺失，`lite` / `conch` 沙箱仍可创建；探针抛异常时按不可用处理（记 warning，不让 `/health` 失败）。固定 payload 探针模式（`JIUWENBOX_HEALTH_RESPONSE_BODY`）不受影响。

## 行为变化

- 缺少 `bwrap` 的宿主机：**process** 沙箱创建请求由 `201 + phase=error` 变为 `503 sandbox_unavailable`，且不产生沙箱记录；这是本次修复的目标行为。
- 缺少 `bwrap` 的宿主机：`lite` / `conch` 沙箱创建流程与之前一致（探针按实际 runtime 选择，不会误拒）。
- 具备 `bwrap` 的宿主机：创建流程与成功响应完全不变。
- Windows：`check_available` 返回 `None`（可用），`/health` 的 `sandbox_supported` 为 `True`，行为不变。
- `HealthResponse` 新增 `sandbox_supported` 字段，默认 `True`，不影响已有字段的解析；该字段只反映默认 process runtime。

## 验证与边界

新增 `jiuwenbox/tests/unit/test_sandbox_unavailable.py`，覆盖三层行为：

- `ProcessRuntime.check_available` 在 `shutil.which("bwrap")` 缺失时返回原因、存在时返回 `None`（平台相关用例在 win32 跳过）；
- `SandboxManager.create_sandbox` 在运行时不可用时抛 `SandboxUnavailableError`，且 `list_sandboxes()` 为空（未注册）；
- `POST /api/v1/sandboxes` 返回 503 且 `error=sandbox_unavailable`，`/health` 返回 `sandbox_supported=false`。

验证命令（Linux，Python 3.11）：

```bash
cd jiuwenbox
PYTHONPATH=src python -m pytest tests/unit/test_sandbox_unavailable.py -o addopts="" -q
# 5 passed
```

边界：不涉及 policy 模型、conch/lite runtime 的创建流程、企业版与前端；在已安装 `bwrap` 的宿主上，集成测试的创建路径不受影响。无 `bwrap` 宿主上 `test_sandbox_unavailable.py` 5 passed；`tests/unit` 全量的失败集与 merge-base 逐条一致（28 条为既有环境限制：lite 引擎要求 `/usr/bin/bwrap` 真实存在），本 PR 未新增失败，process 探针也不波及非 bwrap runtime。
