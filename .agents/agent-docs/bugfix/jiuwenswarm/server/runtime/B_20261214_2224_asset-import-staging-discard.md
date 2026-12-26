---
id: B_20261214_2224_asset-import-staging-discard
title: 资产两阶段导入失败后暂存包残留到 TTL 才回收
type: B
author: mengliang0116
author_email: mengliang6@huawei.com
modules:
  - jiuwenswarm/server/runtime/assets
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/server/runtime/assets/staging.py
  - jiuwenswarm/server/runtime/assets/service.py
  - jiuwenswarm/server/runtime/assets/upload_http.py
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/frontend/src/features/assetTransfer.ts
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/AgentGroupUploadDialog.tsx
  - jiuwenswarm/channels/web/frontend/tests/assetTransfer.test.mjs
  - tests/unit_tests/server/assets/test_upload_http.py
  - tests/unit_tests/server/assets/test_service.py
designs: []
design_note: 修复方案由 issue 8399 给出并选定 discard 端点方向（方案 2），与技能上传既有回收链路（#6707 / f61f5ee23）同构，无独立设计文档。
---

# 资产两阶段导入失败后暂存包残留到 TTL 才回收

## 现象与根因

专家/专家团资产导入走两阶段：前端先经 `/file-api/assets/upload-temp` 把 zip 持久化到受控暂存根 `<workspace>/temp/asset_uploads/<uuid>/<包>.zip`（`staging.store_staged_package`），再调 `assets.import` 读取解析。manifest 缺失或非法时 `assets.import` 抛 `AssetError` 导入失败，但失败路径没有任何分支清理暂存 zip。

暂存目录的 TTL 回收（`prune_stale_entries`，1 小时）是惰性触发——只在下一次上传/导出入口顺带执行。用户导入一次失败后，`asset_uploads/<uuid>/` 残留直至下次上传或 1 小时 TTL 到期；若期间没有新的上传/导出，残留持续存在。Windows 实测路径 `~/.jiuwenswarm/profile/agent/workspace/temp/asset_uploads/<uuid>/`。

对照技能上传链路：#6707（f61f5ee23）已为 skills 补了 `/file-api/skills/upload-discard` 端点 + 前端导入终态显式回收，assets 链路当时未同步补齐——本修复即补齐这一缺环。

## 修复与决策

按 issue #8399 推荐方案（新增 discard 端点 + 前端终态回收），与技能上传回收链路逐点同构：

1. `staging.discard_staged_package(path_value)`：幂等回收某次上传的独立子目录。防误删约束——`Path.resolve(strict=True)` 解析符号链接后，要求文件父目录是上传根的直接子目录（`<uuid 子目录>/<包>.zip` 两级布局）；根外路径、根直属文件、不存在路径、解析后物理位置离开上传根的符号链接逃逸一律返回 `False` 拒绝删除；子目录内仅含本次上传包文件，整目录 `rmtree`。
2. `upload_http.handle_assets_upload_discard_http`：`POST /file-api/assets/upload-discard`，请求体 `{"path": ...}`。64KB 请求体上限；非法 JSON（含 UnicodeDecodeError 等 ValueError 子类）按 `ASSET_INVALID_PACKAGE` 400、缺 `path` 按 `ASSET_UNSAFE_PATH` 400 拒绝；布局不匹配按幂等未命中返回 `200 {"ok": true, "discarded": false}`，不暴露校验细节（与技能版一致）。
3. `app_web.py` 路由接线在 `do_POST` 的 Sec-Fetch-Site 跨站防护段内（与 upload-temp / skills upload-discard 同一防护面）；413 预检先 `_discard_request_body` 消费请求体再应答，浏览器才能收到 413 JSON。
4. 前端 `assetTransfer.discardAssetPackage`：best-effort 调用（非 2xx 与网络异常仅 `console.warn` 静默），服务端 TTL 兜底，不打断用户流程。终态判定在父组件 `AgentManagementPanel.handleUpload` 内完成：`assets.import` 收到明确响应（成功或业务失败）即置 `importSettled`，`finally` 中以 fire-and-forget 方式回收；`REQUEST_*` / `WS_*` / `CONTEXT_CHANGED_*` / `AGENT_SERVER_*` 等传输不确定码下 import 未必到达终态（服务端可能仍在读取暂存 zip），不在前端释放，与 SkillPanel `rpcSettled` 判定（#6707 / f61f5ee23）同构。浏览器 File 与桌面本机路径双通道统一走该上传对话框，重试确认会重新上传换取新 uuid 子目录，不复用被删路径。
5. 服务端导入终态自清理（`service.import_asset` `finally`，与 skills.import_upload 的服务端三路终态回收同构）：无论导入成功、业务失败还是异常，只要 RPC 处理到达终态即尝试 `discard_staged_package` 清理暂存包。这是对前端 discard 的纵深补强——前端超时/断连（不确定码下 RPC 未必到达终态、前端不释放）后服务端仍会继续读取并在终态回收；discard 请求本身丢失时也由本清理兜底，不再残留到 TTL。assets 无"同名覆盖确认后复用同一路径二次导入"流程（前端提示删除后重试会重新上传换取新 uuid 子目录），故无 skills 版的保留分支；`discard_staged_package` 幂等且自带防误删校验，清理失败仅告警、不掩盖导入结果。
6. 惰性 TTL 回收保留不变，作为前端 discard 未送达（浏览器中途关闭等）且服务端未到达导入终态（进程崩溃等）时的兜底。

不采用 issue 方案 1（以 import_asset 内部清理**替代**显式 discard 端点）的原因：显式 discard 契约与技能链路同构，前端可感知回收结果，且桌面 `stage_local` 通道的暂存包在导入前由前端持有，服务端单点清理无法覆盖"上传后未发起导入即取消"的窗口——因此保留 discard 端点，服务端自清理仅作为导入终态的纵深兜底而非替代。

## 回归证据

- `tests/unit_tests/server/assets/test_upload_http.py`：新增 8 个 discard 用例（整目录回收、幂等未命中、根外与根直属拒绝、符号链接逃逸拒绝且不删根外内容、非两级布局拒绝、空/缺失 path、非法 JSON 400、超限 413）全部通过；`test_discard_rejects_symlink_escape` 在无符号链接权限的环境自动 skip。整文件其余既有用例中仅 `test_prune_symlink_to_dir_only_removes_link` 在 Windows 非提权环境失败，回退基线同样失败，与本修复无关。
- 前端 `npm run test:asset-transfer`：14 项通过，含 discard best-effort 用例（端点/方法/请求体断言 + 非 2xx 与网络异常不抛出）。
- 真实服务端到端验证：`jiuwenswarm-start debug` 后 curl 上传非法 zip（无 manifest）→ 暂存目录存在；POST upload-discard → `{"ok": true, "discarded": true}` 且 uuid 子目录删除；上传根外路径 discard 返回 `discarded=false` 且文件存活；验证后暂存根 0 残留。
- 服务端自清理回归（`tests/unit_tests/server/assets/test_service.py`）：新增 `test_import_terminal_state_discards_staged_package`（导入成功后 uuid 子目录整目录消失）与 `test_import_failure_discards_staged_package`（业务失败后同样回收）通过。测试夹具 `_stage_upload` 改用 uuid4().hex 子目录名，与 `store_staged_package` 真实落位布局及自清理的防误删校验一致；既有 import 用例的 path 改为 `as_posix()` 契约形式（Windows 反斜杠路径会被 contract 层拒绝）。整文件 45/46 通过，唯一失败为既有 roundtrip 用例的 Windows CRLF 基线差异，与本修复无关。
- 红绿对照：回退业务文件后后端 collection error（handler 不存在）、前端 1 failed（导出不存在），测试真实锁定非恒真（AI 检视 #12454 复核结论 PASS，无 Must Fix）。
