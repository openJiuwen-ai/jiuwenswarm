---
id: F_20261224_2158_enterprise-expert-self-create
title: 企业版用户自建与上传专家包
type: F
author: whds5279
author_email: 2755136018@qq.com
modules:
  - agent-server
  - enterprise
  - web-gateway
  - web-ui
files:
  - jiuwenswarm/server/runtime/assets/contract.py
  - jiuwenswarm/server/runtime/assets/errors.py
  - jiuwenswarm/server/runtime/assets/service.py
  - jiuwenswarm/server/handlers/assets.py
  - jiuwenswarm/server/dispatch.py
  - jiuwenswarm/common/schema/message.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/server/runtime/agent_adapter/management_requests.py
  - jiuwenswarm/server/runtime/extension_package_manager.py
  - jiuwenswarm/enterprise/capabilities/experts/request_packages.py
  - jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py
  - jiuwenswarm/channels/web/enterprise_web_server/enterprise_catalog.py
  - jiuwenswarm/channels/web/frontend/src/features/assetTransfer.ts
  - jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts
  - jiuwenswarm/channels/web/frontend/src/services/enterpriseContext.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentEditor.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/CatalogPage.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/GroupCatalogPage.tsx
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/skillPanelUtils.ts
  - tests/unit_tests/server/assets/test_enterprise_import.py
  - tests/unit_tests/server/assets/test_errors.py
  - tests/unit_tests/gateway/test_pod_rest_map.py
  - tests/unit_tests/server/extensions/test_extension_package_hub.py
  - tests/unit_tests/server/extensions/test_extension_package_manager.py
  - jiuwenswarm/channels/web/frontend/tests/assetTransfer.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/expertHttpClientRoutes.test.mjs
designs: []
design_note: 无独立 D：在既有 assets.import / 专家包白名单契约上开放企业版用户自建入口；Gateway 侧路径与上传门禁契约见 agent-gateway S_02_user_plane_expert_http，管理面开关见 agent-runtime 专家包设计。
---

# 企业版用户自建与上传专家包实施与决策归档

## 关联依据

- 设计：无独立设计。跨仓契约：agent-gateway `specs/enterprise/S_02_user_plane_expert_http.md`（用户面专家包 HTTP 路径、上传门禁与 `ASSET_*` 状态码）；agent-runtime `docs/jiuwenswarm-ee/zh/开发文档/设计文档/专家包设计.md`（`upload_local_expert` 模板开关）。
- spec：本仓无 spec 变更。
- 日期：2026-12-24。
- 实际实施范围：企业版用户面开放专家/专家团的表单创建、编辑、删除和 zip 上传导入；新增 `assets.stage_url`；企业版 `assets.import` 强制 `kind`；移除企业版隐藏 Hub 资产；专家团导入判重顺序调整。个人版行为不变。

## 决策归属与关系

新决定，不替代既有记录。专家包请求级白名单（`request_packages.py` 的 `allows` / `filter_cards` / `require_allowed`）继续有效，并成为企业版 Hub 专家/专家团唯一的可见与可装门槛。

## 上下文与跨边界影响

上传导入链路（企业版）：

1. 浏览器经用户面后端调用 `/file-api/upload-obs`，把 zip 写入本租户 OBS，得到预签名 URL。
2. 浏览器调用 `assets.stage_url`（`POST /gateway-api/v1/assets/actions/stage-url`，Body `{url, name}`）。Gateway 先做上传门禁，AgentServer 按请求身份三元组计算本租户对象前缀，只读取该前缀下的对象，写入受控暂存根，返回 `{path}`。
3. 浏览器调用 `assets.import`（Body `{path, kind}`）。Gateway 再次做上传门禁，AgentServer 解包、校验 `kind`，按类型导入。
4. 前端无论成败都会删除 OBS 对象。

上传门禁由 Gateway 执行：读取管理面下发的 Agent 上下文开关 `allow_local_expert_upload`，失败关闭。AgentServer 不重复查询管理面，只做 `kind` 与包内容一致性校验。企业目录接口透传 `allow_local_expert_upload`，前端只用它控制入口展示。

## 实际实现与开发决策

1. **企业版 `assets.import` 强制 `kind`**（`service.py::_resolve_import_kind`）：企业版缺 `kind` 报 `ASSET_KIND_REQUIRED`；`kind` 不是 `agent_template` / `agent_group`，或与包内容嗅探结果不一致，报 `ASSET_KIND_NOT_ALLOWED`。个人版仍允许缺省 `kind` 并按包内容嗅探。原因：企业版这条入口只用于专家包，技能走「我的技能」上传并有独立开关，其他类型不开放；嗅探一致性校验防止声明为专家、实际是技能包的绕过。
2. **专家包导入不检查包内技能的上传开关**：专家包携带的 skill 只在专家运行时加载，不出现在「我的技能」，`allow_local_skill_upload` 对它没有业务含义。专家包上传只受 `allow_local_expert_upload` 约束；独立技能上传仍受 `allow_local_skill_upload` 约束。
3. **新增 `assets.stage_url`**（`contract.py::parse_stage_url_params`、`service.py::stage_url_asset`、`handlers/assets.py`、`dispatch.py`、`pod_rest_map.py`）：企业版浏览器与 AgentServer 不共享本地磁盘，个人版的 `upload-temp` 不可用。对象读取限制在本租户前缀内，越界 URL 报 `ASSET_UNSAFE_PATH`。个人版调用直接拒绝。出参与 `upload-temp` 同构，后续 `assets.import` 无需区分来源。
4. **企业版不发暂存包回收请求**（`assetTransfer.ts::discardAssetPackage`）：回收接口 `/file-api/assets/upload-discard` 只在个人版注册。企业版已发起导入的暂存包由 `import_asset` 的 `finally` 删除，未发起导入的由暂存根 1 小时 TTL 回收。
5. **用户面专家包路由**（`webHttpClient.ts`、`pod_rest_map.py`）：新增 `agent_templates.create`（`POST /agent-templates/actions/create`）、`agent_templates.update`（`PUT /agent-templates/{id}`）、`agent_templates.delete`（`POST /agent-templates/{id}/actions/delete`）；HTTP 映射中移除 `agent_groups.import_local`。创建、删除使用 `/actions/` 子路径，是因为 Gateway 统一 HTTP 面上管理面已占用 `POST`、`DELETE /api/v1/agent-templates`，详见 agent-gateway S_02。
6. **前端入口**：企业版「我的」专家/专家团页显示创建入口；「上传创建」仅在当前 Agent 上下文 `allow_local_expert_upload === true` 时展示（`skillPanelUtils.ts::canUploadLocalExpert`）；企业版编辑器不显示第三方 External Harness 开关。
7. **移除企业版隐藏 Hub 资产**（`extension_package_manager.py`、`request_packages.py`）：删除目录、详情、安装、组合解析上的隐藏判断，只保留专家包白名单过滤。是否可见由管理员在专家包模板中选择决定，不再由代码硬编码。
8. **专家团导入先判 ID 再判显示名**（`extension_package_manager.py`）：与专家导入顺序一致。按 ID 重导入内置专家团时返回 `ASSET_BUILTIN_READ_ONLY`，而不是误导性的显示名冲突。
9. **新增错误码**（`errors.py`）：`ASSET_UPLOAD_DISABLED`（403）、`ASSET_UPLOAD_UNAUTHORIZED`（401）、`ASSET_UPLOAD_FORBIDDEN`（403）、`ASSET_UPLOAD_POLICY_UNAVAILABLE`（503）、`ASSET_KIND_REQUIRED`（400）、`ASSET_KIND_NOT_ALLOWED`（403）。前四个由 Gateway 门禁产生，AgentServer 侧登记以保证错误码与状态码映射一致。

### 拒绝的方案

- **企业版沿用 `agent_groups.import_local` 导入**：该方法接收服务端本地路径，企业版浏览器无法提供 AgentServer 可读的路径，且直接接收客户端路径扩大了文件访问面。改为 OBS 暂存加 `assets.import`。
- **专家包内含技能时要求同时开启 `allow_local_skill_upload`**：理由见决策 2；两个开关叠加会让管理员难以理解为何开了专家上传仍被拒。
- **用户面资源整体改名为 `/expert-templates`**：已对外的查询、安装接口需要双路由过渡，且只解决一个资源名，见 agent-gateway S_02。

## 与设计的偏差

无独立设计，不适用。

## 实际执行与证据

[!13272](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13272/discuss) 的合入提交为 `575c234e5`，可用 `git diff 633cd5e4c 575c234e5` 复核交付差异。下表记录的是变基后本地工作区的执行情况，尚未核实当时的分支基点和本地 editable agent-core 提交。合入差异仅供定位实现，不能据此认定下表用例已在锁定依赖上复跑。

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-24 / 资产导入、错误码、REST 映射、专家包目录与管理 | 本地分支已 rebase 至 `origin/develop`；Windows，`jiuwenswarm/.venv`，本地 editable agent-core | `./.venv/Scripts/python.exe -m pytest tests/unit_tests/server/assets/test_enterprise_import.py tests/unit_tests/server/assets/test_errors.py tests/unit_tests/gateway/test_pod_rest_map.py tests/unit_tests/gateway/test_expert_http_edition.py tests/unit_tests/server/extensions/test_extension_package_hub.py tests/unit_tests/server/extensions/test_extension_package_manager.py tests/unit_tests/channels/web/test_web_server_catalog.py tests/unit_tests/server/runtime/test_request_expert_packages.py -q --no-cov` | 418 通过，6 失败，3 跳过 | 6 条失败（`test_extension_package_manager.py` 5 条、`test_request_expert_packages.py` 1 条）均为 `ImportError: cannot import name 'EvolutionManager' from 'openjiuwen.harness.rails.evolution'`，来自本地 agent-core 版本与钉住版本不一致，未在钉住版本上复跑 |
| — / 前端 `assetTransfer`、`expertHttpClientRoutes`、`agentManagementLayout` | — | `npm run test:<功能>` | 未执行 | 前端用例本次未运行 |
| — / 部署联调 | — | 企业版部署后上传含技能的专家团 zip、表单创建/编辑/删除专家 | 未执行 | 需在部署节点验证 |

## 验证结论

- 已证明范围：企业版 `kind` 强校验、新增错误码与状态码映射、`assets.stage_url` 与专家包 REST 映射、隐藏资产移除后的目录与安装行为，在单元测试层通过（除上述环境性导入失败）。
- 未覆盖或未通过的承诺：前端用例与部署联调未执行；6 条用例因本地 agent-core 版本未能运行。
- 可支持的交付判断：后端契约有单元测试支撑；合入前需在钉住依赖版本下复跑，并在部署节点完成端到端验证。

### 覆盖与资料同步

已同步：agent-gateway `S_02_user_plane_expert_http`、agent-runtime 专家包设计与接口文档。本仓 `docs/` 未涉及专家包上传，未改动。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 企业版主动回收暂存包（`assets.discard_staged`） | 范围外 | 取消上传后的暂存包依赖 1 小时 TTL 回收 | 单独立项 |
| `SkillPanel` 的 `discardTempFile` 无条件请求 `/file-api/skills/upload-discard` | 范围外 | 企业版当前 UI 不经过该入口 | 企业版开放相关入口时按版本分流 |
| 用户自建包的代码执行与跨租户文件访问防护 | 范围外 | 依赖既有沙箱与租户隔离 | 单独立项 |
