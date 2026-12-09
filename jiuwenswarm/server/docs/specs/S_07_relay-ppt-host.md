# Relay PPT host integration

## 元信息
| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_07 / relay-ppt-host |
| 关联模块 | jiuwenswarm/server/rsi |
| 最近一次修订日期 | 2026-12-08 |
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

## 修改检查单
Changes to generation must cover revision, inspection, persisted backend identity, provider resume and frontend rendering. Protocol changes must preserve existing clients. Vendor changes belong to the nested Jiuwen repository, not a copied Relay override.
