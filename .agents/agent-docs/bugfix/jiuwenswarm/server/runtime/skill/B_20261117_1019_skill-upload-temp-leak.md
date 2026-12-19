---
id: B_20261117_1019_skill-upload-temp-leak
title: 技能导入的两阶段上传临时目录永久残留
type: B
author: mengliang0116
author_email: mengliang6@huawei.com
modules:
  - jiuwenswarm/server/runtime/skill
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/server/runtime/skill/skills_multipart_http.py
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/management_requests.py
  - jiuwenswarm/server/runtime/agent_adapter/interface.py
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/tests/skillHubEndpointContract.test.mjs
  - tests/unit_tests/test_app_web_skill_upload.py
designs: []
design_note: 两阶段上传缺少文件生命周期归属，属实现缺陷的小范围修复，不引入新的架构设计；接口与生命周期契约记录在本文。
---

# 技能导入的两阶段上传临时目录永久残留

## 现象

每次通过 Web 导入技能包，系统临时目录（Windows `%TEMP%`，POSIX `/tmp`）都会留下一个
上传目录及其中的 zip，进程重启、导入成功与否都不会删除。长期使用后临时盘被占满。

## 根因

技能导入采用两阶段协议：

1. `POST /file-api/skills/upload-temp` 落盘并返回绝对路径（规避 WebSocket 8MB 帧限制）；
2. 前端通过 WebSocket 调用 `skills.import_upload` 传入该路径完成解压安装。

原实现里这条链路上没有任何一方拥有临时文件生命周期：创建端只在写入失败时删除目录；
消费端解压后不删源 zip；前端没有回收通知；全仓没有 discard 接口、TTL 或启动清理。
因此正常导入、导入失败、同名覆盖取消、关闭页面四条路径都会残留。开发模式下
`vite.config.ts` 另有一份 upload-temp 实现，写入 `<tmp>/jiuwenswarm_skill_upload/<ts>_<name>`，
同样无人回收。

## 修复决策

- 每次上传用 `tempfile.mkdtemp(prefix="jiuwenswarm_skill_upload_")` 建立独立目录，
  目录前缀同时作为归属标识；消费端、discard 与 TTL 清理都只认这个布局。
- `discard_skill_upload`：解析符号链接后要求父目录就是系统临时目录且目录名带固定前缀，
  删除整目录，幂等；其余路径一律拒绝。由 `POST /file-api/skills/upload-discard`（前端 finally）
  与导入终态清理共同调用。
- `handle_skills_import_upload`：导入成功或终态失败后删除源 zip；同名冲突
  （`SKILL_ALREADY_EXISTS` / `SKILL_IMPORT_OVERWRITE_REQUIRED`）保留文件以支持覆盖确认后的二次导入，
  用户取消覆盖时由前端 finally 的 discard 回收。
- `cleanup_stale_skill_uploads`：启动后台线程与每次上传前各执行一次，按 24h TTL 回收；
  用 `lstat` 读 mtime，悬空符号链接同样能按 TTL 回收。
- 前端 `SkillPanel.handleSkillUpload`：首次导入、覆盖确认及 `overwrite=true` 二次导入都在同一个
  `handleSkillUpload` 调用链内完成；首次与二次导入均串行 `await`，覆盖确认当前为同步 `window.confirm`。
  只有该调用链进入 `finally` 后才对本次上传路径发起 discard，不等待 discard 结果，避免网络异常拖住上传按钮的
  loading 态。因此覆盖确认与二次导入期间不会提前清理。未来若将覆盖确认改为异步流程，仍须在同一调用链内
  `await` 确认及后续二次导入，完成后才进入 `finally`，不得在确认前或二次导入未完成时触发 discard；
  discard 失败由 TTL 兜底。
- 请求体大小早检：upload-temp 在读取 body 前校验 Content-Length，超限直接 413。
- 保持既有本地服务安全边界：默认绑定 `FRONTEND_HOST`（缺省 localhost），
  `/file-api` POST 统一拒绝 `Sec-Fetch-Site: cross-site`。

## 接口契约

`POST /file-api/skills/upload-temp`

- 请求：`multipart/form-data`，字段 `file`（zip，≤50MB；请求体上限 52MB）。
- 响应：`200 {"path": "<绝对路径>"}`；`413 {"code": "SKILL_FILE_TOO_LARGE", "message", "error"}`。
- 生命周期：文件保留到 `skills.import_upload` 终态、前端 discard 或 24h TTL 到期；
  同名冲突待覆盖确认期间保留。

`POST /file-api/skills/upload-discard`

- 请求：`application/json`，`{"path": "<upload-temp 返回的绝对路径>"}`；
  请求体上限 64KB（`SKILL_UPLOAD_DISCARD_MAX_REQUEST_BYTES`），超限时先消费请求体再返回 413，
  避免未读完就应答导致连接复位、浏览器收不到错误响应；`path` 不参与任何拼接。
- 响应 `200`：`{"ok": true, "discarded": <bool>}`。`discarded` 表示本次是否删除了目标目录；
  路径不存在（已回收、重复调用）返回 `false`，属正常幂等结果，不是错误。
- 错误响应：
  - `400 {"code": "SKILL_INVALID_PACKAGE"}`：请求体不是合法 JSON 或非 UTF-8。
  - `400 {"code": "SKILL_UNSAFE_PATH"}`：缺少 `path` 字段或不是字符串。
  - `413 {"code": "SKILL_FILE_TOO_LARGE"}`：请求体超限。
  错误体统一为 `{code, message, error}`。
- 归属校验：`path` 解析符号链接后，其父目录必须直接位于系统临时目录下且目录名以
  `jiuwenswarm_skill_upload_` 开头，否则返回 `discarded: false` 且不产生任何删除副作用；
  目录内的文件与目录一律整体回收。
- 调用方：仅前端 `SkillPanel`。上传导入结束（成功、失败、用户取消覆盖均覆盖）后在 `finally`
  发起且不等待；浏览器直接退出等场景请求可能未送达，由 24h TTL 兜底。
- 为何是 POST：`/file-api` 静态服务层只实现 GET/POST/HEAD，`do_DELETE` 命中即 405，
  故沿用 POST 表达删除语义，而非新增 DELETE 路由。

## 验证

- `tests/unit_tests/test_app_web_skill_upload.py`：上传后可导入并回收、同名冲突保留与覆盖回收、
  越界路径拒绝、TTL 回收、悬空符号链接回收；discard 接口删除成功与重复调用幂等、64KB 超限 413
  且无删除副作用、非法 JSON 与缺 `path` 的 400、越界路径返回 `discarded: false` 且文件保留；
  NUL 路径及临时根下无前缀目录均在直接函数与 HTTP 接口层返回 `discarded: false`，不删除文件、不产生 500。
- `jiuwenswarm/channels/web/frontend/tests/skillHubEndpointContract.test.mjs`：校验 discard 使用
  `gatewayFetch` 并检查 `response.ok`；`npm run test:skill-hub-endpoint` 3 项测试通过。
- 本次复核（Windows / Python 3.12.16）：`python -m pytest tests/unit_tests/test_app_web_skill_upload.py --no-cov -q`
  21 项通过、1 项符号链接平台用例跳过。
- 本地 default 实例冒烟：upload-temp 返回 `<tmp>/jiuwenswarm_skill_upload_<rand>/smoke.zip`，
  导入终态后文件与专属目录均被删除。

## 遗留

- `vite.config.ts` 开发中间件的上传实现仍写入 `<tmp>/jiuwenswarm_skill_upload/<ts>_<name>` 扁平布局，
  既不按前缀目录归属，也无 discard 与 TTL；`npm run dev` 下的上传残留需另行处理（仅开发期生效，
  不参与打包）。
- 浏览器直接退出、崩溃或网络中断时前端 discard 请求可能未送达，此时依赖 24h TTL 回收，
  不是即时清理。
- 部署侧若把 `FRONTEND_HOST` 改为非 localhost 地址，需要自行在入口增加鉴权。

## 批次 3：知识转技能输入文档泄漏（2026-12-05）

### 现象

技能页「文档转技能」上传任意 `.md` 后，无论成功失败，系统临时目录都会残留本次上传的知识
文档。Web 前端两步上传链路的残留目录为 `jiuwenswarm_skill_upload_*`（批次 1 已按 24h TTL
回收：启动后台线程与每次上传前各扫描一次，进程存活期间不再上传时最长滞留到下一次扫描）；
HTTP 直传端点
`POST /file-api/skills/create-from-knowledge` 的残留目录为 `jiuwenswarm_knowledge_upload_*`，
该前缀不在任何清理范围内，属永久泄漏。

### 根因

知识转技能两条链路的清理有四层缺席：

1. 前端 `SkillPanel.handleCreateFromKnowledge` 的 `finally` 只重置 UI 计数，不发起 discard
   （zip 导入链路批次 1 已接入，本链路漏掉）。
2. Agent 侧 `_cleanup_knowledge_upload_file` 只认父路径含 `jiuwenswarm_knowledge_upload_`；
   而 Web 前端复用 upload-temp 两步上传，父目录是 `jiuwenswarm_skill_upload_*`，前缀永不
   匹配，清理逻辑对该链路完全落空（死代码）。
3. `cleanup_stale_skill_uploads` 由启动后台线程与每次 upload-temp 前各扫描一次（批次 1
   已接入），但只扫 `jiuwenswarm_skill_upload_*` 前缀，knowledge 前缀完全不在覆盖范围。
4. HTTP 直传端点为 multipart 直接建 `jiuwenswarm_knowledge_upload_*` 目录，依赖 Agent 侧
   清理；其 `finally` 在 Agent 路径下无条件保留目录——RPC 未送达 Agent（超时/断连）时无人
   认领，且该前缀不在 TTL 范围，永久泄漏。

### 修复决策

- 前端 `handleCreateFromKnowledge`：RPC 确认终态（收到响应，成功或失败）后在 `finally` 对
  上传路径发起 `discardTempFile`，不等待结果，避免拖住 loading 态。前端 600s 超时、WS
  断连等传输层错误，以及网关等待 Agent 响应超时/断连下发的 Agent 层不确定码
  （`AGENT_SERVER_TIMEOUT` / `AGENT_SERVER_CONNECTION_CLOSED`，与 `commitSessionMode`
  UNCERTAIN_CODES、office-addin `conversationModel` 先例同口径）均不视为终态，不在前端
  释放——此时 RPC 未必到达终态，Agent 静默任务可能仍在按路径读取源文档，该场景交给
  Agent 侧终态清理与 TTL 兜底。知识转技能没有「同名覆盖确认后复用同一路径重试」的流程，
  RPC 终态后临时文档无保留价值，可安全释放。
- 新增纯函数 `discard_knowledge_input_upload`：兼容两类落点——knowledge 前缀目录（HTTP 直传，
  目录内仅本次上传文档，整目录删除）与 skill 前缀目录（Web 复用 upload-temp，交由
  `discard_skill_upload` 兜底）。两类落点与 `discard_skill_upload` 共用同一套符号链接解析
  与临时目录归属校验（解析后父目录必须是系统临时目录且目录名带对应前缀），其余路径一律
  拒绝，避免误删用户文件。Agent 侧 `_cleanup_knowledge_upload_file` 改为纯委托，回收规则
  集中在 skills_multipart_http。
- `cleanup_stale_skill_uploads` 扩为双前缀扫描（`_SKILL_UPLOAD_TTL_PREFIXES`），knowledge
  前缀纳入 24h TTL 兜底。
- HTTP 直传 handler `finally`：`use_local_manager=True`（本地仅准备/单测/无 Agent）时即时
  回收目录；Agent 路径不立即删——请求超时返回后 Agent 可能仍在读文件，存在竞态，交给
  Agent 侧 `_cleanup_knowledge_upload_file`（RPC 送达时）与 TTL 兜底（未送达时有界回收）。
  `_parse_knowledge_upload_fields` 在 mkdtemp 成功但写文件失败时（如文件名含 NUL）立即
  回收空目录，与 upload-temp 口径一致，不留到 TTL。

### 验证

- `tests/unit_tests/test_app_web_skill_upload.py` 新增 4 用例：TTL 双前缀回收（knowledge
  前缀 stale 目录被回收、fresh 保留）；`discard_knowledge_input_upload` 双前缀覆盖与越界
  拒绝（skill 前缀兜底、临时目录内无前缀、路径中段含前缀子串但不在临时目录布局、空串、
  NUL 路径返回 False 且文件保留）；HTTP 直传本地路径（`use_local_manager=True` 直接调
  handler）在成功与 `SKILL_KNOWLEDGE_INPUT_CONFLICT` 冲突终态后目录均被回收；
  mkdtemp 成功但写文件失败（文件名含 NUL）时目录即时回收且返回 500。
- 前端 `tests/skillHubEndpointContract.test.mjs` 新增契约用例：`handleCreateFromKnowledge`
  仅在 RPC 确认终态（收到响应）后发起 `discardTempFile`；`REQUEST_TIMEOUT` / `WS_*` /
  `CONTEXT_CHANGED` 传输层错误与 `AGENT_SERVER_TIMEOUT` / `AGENT_SERVER_CONNECTION_CLOSED`
  等网关 Agent 层不确定码不置终态标志、不在前端释放。
- 变异验证（逐项确认用例可抓回归，验证后还原）：handler `finally` 跳过 `rmtree` → 直传
  本地路径用例失败；TTL 前缀表退回单前缀 → TTL 用例失败（`assert 0 == 1`）；
  `discard_knowledge_input_upload` 去掉 skill 前缀兜底 → 双前缀用例失败；knowledge 分支
  退回父路径子串匹配 → 「路径中段含前缀子串」用例失败；写失败路径不回收 → 写失败用例
  失败（目录残留）。
- 基线（Windows / Python 3.12.16）：25 passed, 1 skipped（符号链接平台用例跳过）。
- 遗留：Agent 路径 RPC 已送达时由 Agent 侧在静默任务终态清理；未送达时由 24h TTL 兜底——
  扫描本身仍是惰性触发（启动后台线程与每次上传前各一次），进程存活期间不再上传时最长
  滞留到下一次扫描或进程重启，不再永久泄漏；前端构建与真实上传功能验证待执行。
