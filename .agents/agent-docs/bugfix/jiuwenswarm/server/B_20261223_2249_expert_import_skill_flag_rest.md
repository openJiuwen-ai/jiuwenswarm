---
id: B_20261223_2249_expert_import_skill_flag_rest
title: 企业版含技能专家包导入 403 与暂存包回收 404
type: B
author: whds5279
author_email: 2755136018@qq.com
modules:
  - agent-server
  - web-gateway
  - web-ui
files:
  - jiuwenswarm/server/runtime/assets/service.py
  - jiuwenswarm/channels/web/frontend/src/features/assetTransfer.ts
  - jiuwenswarm/channels/web/frontend/tests/assetTransfer.test.mjs
  - tests/unit_tests/server/assets/test_enterprise_import.py
designs: []
design_note: 移除企业版专家包导入对包内技能上传开关的校验，并按版本分流前端暂存包回收请求，沿用既有 assets.import 契约。
---

# 企业版含技能专家包导入 403 与暂存包回收 404

## 现象与影响

企业版用户面（`whd`，2026-12-23 17:37:32）上传含技能的专家团 zip，Agent 模板已在管理面开启「允许本地技能上传」，用户面仍提示「专家包内含技能，但当前模板未开启本地技能上传」。用户面页面脚本发出两条失败请求：

1. `POST /gateway-api/v1/assets/import` → 403 `ASSET_UPLOAD_SKILL_DISABLED`。
2. 导入失败后 `finally` 中的 `POST /file-api/assets/upload-discard` → 404 `{"detail":"Not Found"}`。

两者是独立问题。第二条只 `console.warn`，不影响用户流程。

## 根因与修复决策

### 导入 403

- 根因（已核实）：用户面 Gateway 把本地技能上传开关写入消息 metadata，但企业版 REST 南向只传 `params`，`identity_headers()` 没有对应头；AgentServer `_rebuild_identity_from_headers()` 也无从还原，导致 `service.py` 判定「未开启」。原测试直接传 `metadata={"allow_local_skill_upload": True}`，跳过了这一段，因此没测出来。
- 决策：专家包中携带的 skill 加载后不会在「我的技能」下展示，校验本身没有业务价值。因此不再透传该开关，直接移除企业版 `assets.import` 对包内技能的 `allow_local_skill_upload` 校验及 `ASSET_UPLOAD_SKILL_DISABLED`。独立技能上传（「我的技能」）的开关保持不变。
- 安全边界：专家包上传仍受 Gateway `upload_guard` 的 `allow_local_expert_upload` 模板开关约束；包内代码执行与跨租户文件访问防护属于用户自建包通用安全边界，单独立项治理，不依赖该技能开关。

修复（jiuwenswarm 侧）：`server/runtime/assets/service.py` 的 `_resolve_import_kind` 只校验 kind，不再读取包内技能与 metadata；`import_asset(params)` 签名与基线一致。

### 暂存回收 404

`assetTransfer.ts` 的上传按版本分流（企业版走 `/file-api/upload-obs` + `assets.stage_url`），回收 `discardAssetPackage` 却一律请求 `/file-api/assets/upload-discard`。该路由只在个人版 `app_web.py` 注册，企业版用户面 Gateway 没有。

修复：`discardAssetPackage` 开头 `if (isEnterprise()) return;`。两处调用方（`AgentManagementPanel` 导入终态、`UploadFileCreateModal` 取消上传）都生效。企业版导入终态的暂存包由 AgentServer 在 `import_asset` 的 `finally` 中删除；未发起导入的暂存包由 1 小时 TTL 回收。

## 回归证据

本机 Windows，`jiuwenswarm/.venv`，2026-12-24：

```bash
./.venv/Scripts/python.exe -m pytest tests/unit_tests/server/assets tests/unit_tests/agentserver/test_http_agent_identity_rebuild.py tests/unit_tests/gateway/test_pod_rest_map.py -q --no-cov -p no:cacheprovider -o log_cli=false --basetemp=../dev-local/temp/202612240950-cleanup/pytest
```

结果：278 passed，7 failed。7 条失败为 `test_adapters.py`（5 条，路径含盘符 `:` 被 `_validate_import_path` 拒绝）、`test_service.py::test_service_roundtrip_export_then_import`（CRLF）、`test_upload_http.py::test_prune_symlink_to_dir_only_removes_link`（`utime follow_symlinks` 不可用），均为 Windows 环境问题。本次未在干净基线上对照复跑，不能据此断言与改动无关。

`test_enterprise_import.py` 中「企业版允许包内含技能的专家包导入」用例不再依赖 metadata，已通过。

前端 `assetTransfer.test.mjs` 本次未重跑。新增用例「企业版不发 discard、个人版仍发」由上次运行确认通过，本次改动未涉及前端代码。

未验证：`whd` 部署后含技能专家团包的导入成功路径，以及前端不再发出 discard 请求。

## 防错模式

- 只直接构造 metadata 调业务函数的测试，覆盖不到 Gateway 与 AgentServer 之间的南向链路。涉及跨进程透传的字段，要么两端都测，要么在实现前确认字段确实能到达业务层。
- 前端按版本分流上传时，配套的清理/回收请求也要按版本分流。

## 遗留

- 企业版主动回收暂存包（`assets.discard_staged`）未做，单独立项。
- `SkillPanel` 的 `discardTempFile` 同样无条件请求 `/file-api/skills/upload-discard`。企业版当前 UI 走不到，若以后在企业版打开相关入口需单独处理。
- 企业版用户自建包的代码执行与跨租户读文件风险防护单独立项，未在本记录处理。
