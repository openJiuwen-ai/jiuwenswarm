# Relay PPT host integration

## 元信息
| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_07 / relay-ppt-host |
| 关联模块 | jiuwenswarm/server/rsi |
| 最近一次修订日期 | 2026-12-14 |
| 关联 feature | F_09_relay-ppt-host.md |

## 范围 / 边界
Optional relay_native PPT RSI adapter. Relay owns the existing native editor; Core owns evaluation and version selection. Default HTML tasks must not connect to Relay.

## 不变量
N1. Explicit relay selection never starts a host or falls back to HTML.
N2. Each write attempt bootstraps its own capability and edits a candidate copy. Accepted artifacts are immutable.
N3. Native evaluation and preview use images of the saved, hash-identified PPTX. Missing evidence never counts as a pass. DOM-only checks are explicitly unavailable/non-required for native coverage; the nonempty native applicable set remains mandatory.
N4. Only task-owned sessions are released. Credentials never enter prompts or artifacts.
N5. Skill resources and script executables are explicit; no global PATH/Python mutation.

## 接口契约
Task option ppt_backend: html (default) or relay_native. Server environment JIUWENSWARM_RELAY_PPT_CONNECTION points to Relay's protected connection descriptor. It supplies endpoint, credential file, Skill and executable paths. Core receives a process-local artifact backend, not Relay configuration.

Each bootstrap capability is renewed every 20 seconds and released on completion/cancellation. Requests never start the host. Native candidate requests are journaled by input identity and saved file hash. Resume rejects backend/Skill/host-build drift. Saved artifacts are inspected through receipt-backed input copies, not by opening unprepared publication paths.

Relay Web 可以在 `rsi.task.create` 传入已上传的 `reference_asset_ids`。Relay API 以登录身份和 RSI 会话计算暂存范围，AgentServer 从同机暂存目录复制并校验 PPTX，任务以自己的副本运行。带参考文件的新任务固定使用 `relay_native`。

`ppt.rsi.workbench.get` 的 `reference_ppts` 返回文件 ID、名称、建议用途和已确认用途。现有问卷的 `ppt.rsi.brief.answer` 接收以文件 ID 为键的 `reference_choices`。每份文件必须确认。最多一份提供版式，最多一份可选 `edit_original`，界面禁用其他文件的改稿选项，后端校验唯一性。选中原稿时同一请求提交非空的 `reference_edit_request`。可预填的修改建议必须来自用户指令原文，最终以问卷答案为准。

生成新稿沿用大纲、正文和 `fill-direct` 路径。修改原稿跳过大纲和正文，把任务内归档的上传文件逐字节发布为 V0，再评估并从独立工作副本执行改稿。原稿及后续版本共用已有下载和版本对比。若未能改稿，保留已登记的 V0，并单独返回 `edit_failure` 显示原因。

修改原稿时，模型根据问卷确认的完整 `edit_request` 判断应改和应保留的页面，为每条编辑填写从 1 开始的 `target.slide`。适配器校验页码在原稿范围内、页数和页序不变、实际变化的页面均在编辑计划中。计划是否符合自然语言要求由模型判断。详见 [B_14](../bugfix/B_14_relay-ppt-core-compatibility.md)。

## 修改检查单
Changes to generation must cover revision, inspection, persisted backend identity, provider resume and frontend rendering. Protocol changes must preserve existing clients. Vendor changes belong to the nested Jiuwen repository, not a copied Relay override.
