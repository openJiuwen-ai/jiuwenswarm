---
id: B_20261112_2110_explicit-default-flag-leak
title: 显式默认标记泄漏到模型详情与配置写入
type: B
author: LaiYongQiang
author_email: laiyongqiang1@huawei.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/model_catalog.py
  - jiuwenswarm/common/config.py
  - tests/unit_tests/test_model_resource_fixes.py
  - tests/unit_tests/test_model_routing_placeholder.py
designs: []
design_note: MR !10012 的补充修复，依据既有 models.get / models.upsert 契约，无独立设计。
---

# 显式默认标记泄漏到模型详情与配置写入

## 现象与影响

MR !10012 引入运行时标记 `_explicit_default`，用于让操作员显式设置的默认模型优先于
按 model_name 分组推断出的默认。该标记由 `config._decrypt_model_entries` 写入内存条目，
但 `ModelCatalog.get_public_model_detail` 直接深拷贝 snapshot 条目返回，
`config._merge_model_update` 又按 key 合并写回。两者叠加后，前端「编辑模型」一次保存就会把
`_explicit_default` 持久化进用户 `config.yaml`，成为与运行时状态不一致的陈旧字段。

## 关联设计与当前契约

`models.get` 返回的是可编辑 DTO，`models.upsert` 以合并语义写回，未出现的字段保持不变。
`_merge_model_update` 已明确排除 `source`、`is_agentos`、`read_only`、`write_only_fields`
这类只存在于响应中的字段，`_explicit_default` 属于同一类运行时状态，应同样排除。

## 根因与修复决策

修复分两层，避免只堵一处：

- `ModelCatalog.get_public_model_detail` 在深拷贝后立即 `pop("_explicit_default")`，
  保证对外详情不含运行时标记。
- `config._merge_model_update` 在合并前同样 `pop`，并把该 key 加入跳过集合，
  使即使调用方回传旧响应也不会落盘。

不把标记改名成公开字段：前端不消费它，公开后反而扩大契约面。不在写入阶段重算：
`_decrypt_model_entries` 才是唯一计算点，重复计算会引入两个真相来源。

## 回归证据与适用范围

- 新增 `test_explicit_default_marker_never_reaches_detail_or_config`：先给条目注入标记，
  断言详情不含该键、upsert 返回值不含该键、写回后的配置条目也不含该键。
- 模型路由、Team 配置、模型选择、配方准备、迁移、运行时目录、模型资源与配置共八个测试文件，
  合计 453 passed、2 skipped。
- 命令：工作树 `.venv/bin/python -m pytest`，指定上述文件，使用 `-q -o addopts='' -p no:cacheprovider`。

## 防错模式与资料同步

运行时派生字段必须在对外投影处剥离，不能依赖下游调用方自觉不回传；
合并式写入应维护显式的字段跳过清单，新增内部字段时同步加入。

## 遗留与后续

CI 侧 UT 报告指向的失败用例 `test_choose_prefers_explicit_default_over_list_order`
已在 MR 当前 head 上通过，本记录不覆盖那次失败；其根因是提交遗漏了
`common/model_catalog.py` 的字段投影，已由 MR 内后续提交补上。

## 2026-12-07 重对齐上游并保留 #6853 语义

基线更新为 openJiuwen/jiuwenswarm develop `20a42f3e3`（MR 的实际 base；GitHub 镜像同点后又有 2 个 ipc 提交）。
rebase 冲突两处，均按「上游新增 + 本修复改动」合并：

- `common/config.py`：上游 #6853（`f62940f15`）在 `_infer_is_default` 里为单条目组加了
  「缺省才推断 True、显式 false 原样保留」的分支，与本 MR 的 `_mark_group_defaults` 重写
  冲突。合并后保留占位过滤结构，但单条目组单独成支：占位条目恒为 False；非占位且显式
  `is_default: false` 保持 False；其余推断 True。若直接沿用 MR 原来的
  `chosen = explicit or non_placeholder[0]`，显式 false 会被覆盖，#6853 的行为回退。
- `agents/harness/team/config_loader.py`：上游新增的 `coerce_config_bool` 导入与占位校验
  导入合并为同一 import 块。

回归过程中还发现两处测试基线问题，均已随本次修正：

- `test_upsert_honours_explicit_non_default_on_singleton_group`（develop，#6853）原 fixture
  使用 `api_base=https://example.com/v1`，在占位过滤下该条目恒不为默认，导致「省略
  is_default 应推断为 True」的断言失去意义。改用 `https://example-gw.test/v1` 后，
  两条断言重新分别验证显式 false 与缺省推断。
- `test_enterprise_session_selection_rejects_unknown_template_id`（develop `5dea077c9`）的
  `tpl-allowed` fixture 同样落在 example.com；占位过滤后该模型不可选而失败。同样改为
  非占位域名，测试语义（未知 id 拒绝、已知 id 落盘）不变。

## 回归证据（重对齐后）

- 八个模型相关测试文件 + `agents/harness` + `enterprise/config` 合计
  **757 passed、2 skipped**：`test_model_resource_fixes`、`test_model_routing_placeholder`、
  `test_model_config_null_recovery`、`test_models_replace_all_merge`、`test_reasoning_config`、
  `test_model_compiler_reasoning`、`agentserver/test_team_config_loader`、
  `test_model_selection_migration`，以及 harness 与 enterprise/config 目录。
- 相邻范围：agentserver 模型/Team 选择相关 339 passed、2 skipped；迁移与运行时 64、
  配置 276、其他模型相关 298 均通过。
- 新增 `test_infer_is_default_keeps_explicit_non_default_on_singleton_group`，把
  「占位过滤」与「#6853 显式 false」的组合固化为正负两条断言。
- 环境：按 rebase 后 `uv.lock` 执行 `uv sync --frozen` 得到的独立 `.venv`
  （openjiuwen `15aacd524`、agent-gateway `1055ba299`、JiuwenMemory 0.2.2），
  不再依赖本机旧版依赖。
- 存量噪声：`test_builtin_catalog::test_force_install_preserves_builtin_catalog` 在纯
  develop 上同样失败（`KeyError: 'code'`），与本次变更无关，未在本 MR 处理。
- 未执行：真实模型调用与浏览器端到端验收。
