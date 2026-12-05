# B_15 AgentServer 配额用量后台落库链断链

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 归档日期 | 2026-12-05 |
| 模块 | server/runtime |
| 关联 issue | GitCode #7832 |
| 影响范围 | 企业版 AgentServer 用量后台统计的落库链路（`usage_reconciler` → `upsert_usage_cache`） |
| 状态 | 已修复 |

## 现象

`workspace_quota_usage` 表的用量数据只在 Web 前端查询用量/删除文件等操作时
由网关写入（快照）；AgentServer 后台统计任务统计完成后的落库调用在
AgentServer 进程内是静默 no-op。BFF 集成客户（用户流量不经过平台 Web 前端）
对应身份的库内行从未写入，配额门禁的库内一腿为空。

## 定位证据

- `upsert_usage_cache`（`gateway/workspace/quota.py`）经
  `get_enterprise_record_repository` 取仓储，未装配时静默 return；
- 仓储注册表的唯一装配方是网关 `storage_assembly/setup.py`
  （`set_enterprise_record_repositories`，由 app_gateway 启动触发），
  AgentServer 进程从不装配；
- AgentServer 并非无法访问网关库：`server/runtime/enterprise_config/db_queries`
  已通过 `gateway/storage/backends/db/reader` + 共享 `Database` 单例直读网关库
  （连接实测可用），缺的只是写侧装配。

## 根因

写侧仓储注册表按进程装配，但落库调用方（AgentServer 的后台统计任务）与
装配方（网关启动链）不在同一进程——分体部署下调用链静默断开。

## 修复决策

AgentServer 启动时（企业版）为 `workspace_quota_usage` 单表装配写侧仓储：

- 连接：`PersistentDbConnection` 协议适配复用进程共享 `Database` 单例
  （与企业配置读取同源，`ensure_ready` 幂等，退出不单独关闭）；
- 后端：复用网关 `DbPersistentBackend`（完整 CRUD），`StoreRegistry` 仅注册
  该表的 DB 布局；
- 注入 `set_enterprise_record_repository`；幂等、fail-open（装配失败仅告警，
  行为回落现状，不阻断启动）；进程退出时清理注入；
- 现有统计任务 → `upsert_usage_cache` 链路零改动即开始真正落库。

伴生修复（网关侧分流）：网关进程的 Web 通道注册此前也无条件启动同一统计
任务——企业版网关不挂工作空间存储，量到的是本地空根，会把库内真实用量
覆盖成 0，与 AgentServer 的真实写入互相振荡。改为企业版仅 AgentServer 启
动统计任务（网关跳过）；个人版单进程部署网关即本进程，照常启动。AgentServer
退出清理注入同样补了企业版守卫。

- 拒绝的替代方案：AgentServer 全量装配网关仓储体系（拉入网关装配链，影响面
  不可控）；经网关 RPC 上报（新增跨进程接口与鉴权，复杂度不成比例）。

## 验证

- 单测：`tests/unit_tests/server/runtime/test_usage_report_wiring.py`
  （非企业版不装配 / 企业版注入 / 幂等 / 退出清理）+
  `test_gateway_reconciler_edition_gate.py`（企业版网关不启动 / 个人版启动）；
- 113 实测（真实网关库）：接线后 `upsert_usage_cache` 真正写入、
  `db_queries` 读回一致、读侧门禁（#7786）库内一腿拿到新值——见
  issue #7832 评论区。
