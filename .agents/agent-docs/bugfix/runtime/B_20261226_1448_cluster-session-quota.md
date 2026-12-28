---
id: B_20261226_1448_cluster-session-quota
title: 企业版从侧栏删除集群会话后释放配额并刷新新建任务页
type: B
author: 垚垚
author_email: 932255951@qq.com
modules: [session-management, agent-server, quota-management, web-ui]
files:
  - jiuwenswarm/server/runtime/session/session_archive.py
  - jiuwenswarm/server/handlers/session.py
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - jiuwenswarm/channels/web/frontend/src/multi-session/sidebar/useSidebarMenu.tsx
  - jiuwenswarm/channels/web/frontend/src/services/teamApi.ts
  - tests/unit_tests/server/test_archive_lifecycle.py
  - tests/unit_tests/server/test_cron_sessions_delete_team_purge.py
  - jiuwenswarm/channels/web/frontend/tests/appMount.test.mjs
designs: []
design_note: 根据问题 9065 复现并沿用现有会话删除和配额契约，无独立设计文档。
---

# 企业版侧栏删除集群会话后 Teams 用量未下降

## 现象与根因

企业版 Full 从工作台侧栏删除集群会话，列表项消失后，新建任务页仍显示旧用量。在问题 9065 的复现环境中，刷新后仍占用配额，直到在 Teams 页单独删除团队。

Web 在新建任务页未订阅删除结果。服务端的普通会话删除请求可能仅完成逻辑受理。Full 的 Worker 通过 SessionArchiveService 异步删除，没有在完成后清理占用。另一条处理路径在受理后就清理，后续实际删除失败时可能提前释放。定时任务批量删除也有同样的问题，HTTP 和 Worker 两个入口都把单项的 `ok=true` 当成了删除完成。

## 修复决策

普通会话和定时任务的执行会话统一在 Runtime 删除成功和邮箱清理完成后释放配额。使用生命周期中持久化的删除前元数据判断企业版集群模式。使用会话 ID 定位并校验所有者，不按团队名称清理。仍有其他会话绑定的团队只解除本会话占用。恢复流程复用这一完成点。前端在侧栏删除成功后重新查询，必要时延迟复查，按服务端返回更新配额和创建限制。

连续删除时，第一次用量下降可能来自前一个会话。新建任务页不再据此停止复查。只要已用量仍大于零，页面就按 1 秒、3 秒的间隔最多再查两次。后续删除会取消上一次的定时器，旧请求晚到时不覆盖当前结果。缺少模式的旧会话仍触发刷新。

## 回归证据与边界

新增的独占、共享、恢复三项用例在原实现均未观察到清理调用。回归同时覆盖删除失败、归档、普通会话、个人版与用户不匹配。定时任务回归验证 HTTP 和 Worker 在受理时不清理。同一批次内，删除失败的会话保留占用，成功的会话仅清理一次并保留共享团队。用户手册已同步中英文说明。

行外 OpenShift 在原镜像临时加载 release 候选后端和前端变更。工作台创建两条独立集群会话，第一条删除后用量从 3/20 降至 2/20，刷新后保持。第二条继续对话收到新回复，删除后回到 1/20，刷新后保持。未在工作台构造共享同一团队的会话。截图与分支级测试结果见关联 PR。

本修复不追溯处理历史遗留占用。配额接口超时应单独排查。
