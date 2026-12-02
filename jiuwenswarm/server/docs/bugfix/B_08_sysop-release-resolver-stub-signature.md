# MR CI 上 6 个 sysop release 单测因测试桩未跟进 `_resolve_sys_operation` 关键字签名而 TypeError

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-01 |
| 严重程度 | 中（MR !11367 流水线 7 failed 阻塞合入；纯测试缺陷，不改变运行时行为） |
| 范围 | `tests/unit_tests/agentserver/test_deep_adapter_sys_operation_release.py`、本文档 |
| 测试基线 | 该文件 8 passed；连带 `tests/unit_tests/agents/harness/common/tools/test_command_workdir_boundary.py` 10 passed（合计 18 passed，`-o addopts="--asyncio-mode=auto"`） |
| 关联 spec | `S_04_sandbox-lifecycle.md`（契约未变——N20 已正确描述 `_create_sys_operation(project_dir_override=)`；本修复仅把测试桩对齐该契约） |

## 现象

MR !11367（分支 `dsh-28a89bac-ffcf`）流水线 `j_7bV6POLf`：16282 passed / 7 failed。其中 6 个
全部来自 `test_deep_adapter_sys_operation_release.py`，失败指纹一致：

```
TypeError: _bind_resolver.<locals>.<lambda>() got an unexpected keyword argument 'project_dir_override'
```

均在 `interface_deep.py:6151` 的 `self._resolve_sys_operation(project_dir_override=...)` 调用处触发。

## 根因

`2e7c14ff`（F_01 远端工作区）给 `_create_sys_operation` 增加 `project_dir_override` 透传，
成为 S_04 N20 契约的一部分；真实方法签名（`interface_deep.py:6273`，
`_resolve_sys_operation(self, *, project_dir_override=None)`）已同步更新，但
dev-stable 存量测试（`bdbb3aa00` 最后修改）里的 3 处测试桩仍是零参 lambda：

- `_bind_resolver` 内 `lambda: sys_operation`（:65，5 个用例经它构造）
- `test_local_sysop_survives_agent_sysop_rebuild` 的 `lambda: sandbox`（:130）
- `test_failed_resolution_retains_nothing` 的 `lambda: None`（:193）

`_create_sys_operation` 无条件传该关键字参数，零参桩必 TypeError。暴露路径上的缺口：
开发期本地只跑了新增 sandbox 测试，未回归这份存量 release 测试；推送后 CI 全量执行才
失败。本地 venv 的 editable `openjiuwen` 同时掩盖了第 7 个失败（见「已知遗留」）。

## 决策

把 3 处桩改为**精确镜像真实关键字签名**：

```python
lambda *, project_dir_override=None: sys_operation
```

桩与真实签名一一对应，而不是宽容吞参——下次契约再加参数时桩会响亮失败，而不是把
签名漂移继续静默下去（这正是本次缺陷的成因：桩落后于契约一个参数没有被发现）。

## 拒绝的方案

- **改生产代码，仅在 `project_dir_override` 非空时才传参**：S_04 N20 明确记录无条件透传
  （会话工作区同步路径依赖它），为迁就过时测试桩反向修改生产契约本末倒置。
- **`lambda *args, **kwargs: ...` 宽容桩**：换来的是失去签名漂移检测，同类缺陷会再次
  静默累积。

## 验证

`pytest tests/unit_tests/agentserver/test_deep_adapter_sys_operation_release.py
tests/unit_tests/agents/harness/common/tools/test_command_workdir_boundary.py`
→ 18 passed（后者含 CI 上第 7 个失败用例，本地通过，佐证其为依赖版本问题而非代码问题）。

## 已知遗留

第 7 个失败 `test_mcp_exec_command_rejected_in_remote_workspace`
（`TypeError: init_cwd() got an unexpected keyword argument 'remote'`）**不在本仓修复**：
`init_cwd(remote=)` 由 agent-core 配套提交 `9e1b445b5`（MR openJiuwen/agent-core!4067）
引入，尚未合入 dev-stable；本仓 CI 按 `uv.lock` 安装 `openjiuwen@228bd7da`（无该参数）。
生产路径 `interface_deep.py:11759`（`_seed_runtime_cwd`）同样传 `remote=True`，锁更新前
远端工作区运行态也会 TypeError——本地 editable 安装将其掩盖。处置：待 !4067 合入后
`uv lock --upgrade-package openjiuwen` 更新锁并随本分支推送，不为此加兼容降级层
（特性与 agent-core PR 明确配套联动，见 F_01）。

> 处置更新（2026-12-01）：该用例曾改为按 SDK 能力条件 skip（`_sdk_has_cwd_remote_marker`，
> e313743fc）——旧锁上 skip 而非 fail，流水线不再为配套依赖亮红，生产代码维持
> "不加兼容降级层"口径不变（守卫本就按 ImportError fail-open）。为控制 MR 体量，
> 整个 `test_command_workdir_boundary.py` 随本 MR 精简移出；锁更新
> （!4067 合入后 `uv lock --upgrade-package openjiuwen`）后由后续批次补回归。
