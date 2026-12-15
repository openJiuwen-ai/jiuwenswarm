---
id: B_20261203_2259_resolve-selection-live-config
title: 个人版 resolve_selection 恢复按实时配置解析模型
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/server/runtime/agent_adapter
files:
  - jiuwenswarm/server/runtime/agent_adapter/model_factory.py
  - tests/unit_tests/test_model_resource_fixes.py
designs: []
design_note: 恢复 `_resolve_stable_model` 已有的“编辑无需重启即生效”契约，企业版模板 catalog 行为不变，无独立设计。
---

## 故障现象

个人版 adapter 执行过 `_create_model()` → `ModelFactory.configure()` 后，修改已有模型（api_base、api_key、model_name 等）或新增模型并在会话中选中，只要该 adapter 还没有重跑 `configure()`，请求仍按旧参数构建客户端；选中新模型时报 `ModelSelectionError: unknown model_id`，这一轮对话失败。root adapter 未构建实例时的 reload 分支、session adapter 懒 reload 的提前返回分支、配置写回到 reload 之间的窗口期以及直接编辑 `config.yaml` 都会进入这种状态。

## 根因与修复

提交 `5dea077c9` 为企业版 Manager 模板在 `ModelFactory.resolve_selection` 中加入回退：调用方不传 `catalog` 且 `self.configuration` 非空时，用 `configure()` 存下的配置快照构建 `ModelCatalog`。每个正常 adapter 都会执行 `configure()`，所以个人版也改用了快照，而上游 `_requested_model_name` 仍按实时 `ModelCatalog()` 决定请求的模型，两边数据来源不一致。

`model_factory.py` 中的快照回退增加 `is_enterprise()` 条件：企业版条件与原来完全一致，个人版在 `catalog` 为 None 时回到 `ModelSelectionResolver()` 默认的实时 `ModelCatalog()`。显式传入 `catalog` 的调用（如 `_configured_default_model`）不变。

实时 catalog 经 `get_config()` 读取，该函数按 `config.yaml` 的文件戳缓存解析结果，每次只做一次 stat 和一次 deepcopy。这与 `5dea077c9` 之前的行为以及 `_requested_model_name` 每轮已有的 `ModelCatalog()` 调用开销相同。系统提示词不变。

## 验证

- `tests/unit_tests/test_model_resource_fixes.py` 新增三项：执行过 `configure()` 的 adapter 在个人版热编辑 api_base 和新增模型后按实时配置解析；未知 model_id 仍报错且不构建模型；企业版在 yaml 清空后仍按 `configure()` 的 catalog 解析。第一项在 `yuan/develop` 上失败，修复后通过；后两项是守护用例，修复前后都通过。
- 定向回归：`test_model_resource_fixes.py` 全部 71 项通过；`tests/unit_tests/agentserver/` 中模型与 deep adapter 相关文件 448 项通过；`test_model_kernel_session_headers.py`、`test_adapter_execution_services.py`、`test_moa_*`、`test_model_recipe_preparation.py`、`enterprise/config/test_apply_models.py` 共 209 项通过。
- 问题复现脚本 `C10_model_factory_stale_configuration.py` 修复后两项均通过，exit=0。

## 遗留

- 企业版仍按 `configure()` 快照解析：Manager 模板改动后，未重新 `configure()` 的 adapter 仍用旧模板（C10 spike 在 `JIUWENSWARM_EDITION=enterprise` 下仍报 FAIL）。本次按“不改企业行为”的约束保留，后续由企业侧统一 catalog 来源。
- 个人版上游 `_requested_model_name` 与下游解析各读一次实时配置；两次读取之间删除模型时该轮报 unknown model_id，属 fail-closed，与修复前一致。
