---
id: B_20261221_1122_team-catalog-quota-deleted-session
title: 企业版新建任务与团队面板报「配额状态不可用 / session was permanently deleted」
type: B
author: zmingh
author_email: sicilyzhu@foxmail.com
modules:
  - jiuwenswarm/server/worker
  - jiuwenswarm/server/handlers
  - jiuwenswarm/enterprise/team
files:
  - jiuwenswarm/server/worker/execution_requests.py
  - jiuwenswarm/server/management/teams.py
  - jiuwenswarm/server/handlers/team.py
  - jiuwenswarm/enterprise/team/session_cleanup.py
  - tests/unit_tests/agentserver/test_team_catalog_quota_worker_dispatch.py
designs: []
design_note: 无独立 D，跨两仓定点修复；网关侧目录态分流见 agent-gateway B_20261221_1122_team-catalog-quota-deleted-session。
---

# 企业版新建任务与团队面板报「配额状态不可用 / session was permanently deleted」

## 故障现象

企业版（镜像 `0.1.0.beta01`）网页端：新建任务显示「配额状态不可用」，团队面板显示「配额状态不可用：session was permanently deleted」「部分团队数据加载失败，已显示可获取的数据」。界面发出的 `team.quota.get` 与目录态 `team.list` 被网关附带了共享路由亲和号会话（已永久删除），同时暴露配额方法未分发、目录态空会话号报错等问题。

## 根因

1. **配额方法未分发**：`jiuwenswarm/server/worker/execution_requests.py` 的请求分发没有 `TEAM_QUOTA_GET` 分支，请求落到聊天兜底并返回 `unknown method: team.quota.get`。
2. **目录态被亲和号拦截**：顶层 `lifecycle.guard` 取 `params.session_id or request.session_id`，目录态无业务 `session_id`，却把网关信封里的已删除亲和号送去校验，被 `runtime/session/lifecycle.py:559` 抛 `NOT_FOUND: session was permanently deleted`；`team.quota.get` 是纯身份配额查询，不携带会话状态。
3. **旧团队列表空会话号报错**：无会话 `team.list` 落到 `management/teams.py:1277` 旧版 `_handle_team_list`，其无条件调用 `get_session_metadata("")` 报 `invalid resource ID`。

## 通俗根因（G1）

小区门卫把快递单上的「临时访客登记号」当成了「户主门牌号」：业主早已搬走，门卫却因此把公告栏也一起锁了。同时，前台压根没装「查配额」这个窗口，另一个旧前台拿到空门牌号又去硬翻住户名册，于是三处一起报错。一句话：目录查询用了不该用的亲和号做存活校验，配额方法又没接上分发。

## 修复方案与通俗解释（G2）

采用跨两仓定点小改。

- **Worker 分发**（`execution_requests.py`）：补 `TEAM_QUOTA_GET` 分发到企业 handler，并把团队目录/控制面方法（`team.list` / `team.quota.get` / `team.create` / `team.get` / `team.stop` / `team.member.join` / `team.member.leave` / `team.members.list`）与 `org.expert_teams.add` 统一走 `dispatch.HANDLERS`；`TEAM_LIST` 按会话来源分流：显式 `params.session_id` 或非企业版（个人版/桌面/直连 WS，无企业网关亲和号）保留旧处理器；企业版仅在信封会话号为空（网关目录态已剥离会话头）或为企业网关亲和号（`shared_user_*` / `webhttp_*`）时转企业目录 handler，企业版真实信封会话号仍走旧处理器（维持 `expert_requests` / `organization_requests` / `organization_owner_stopped` 契约）；所有 `try_dispatch` 分支未命中时统一回 `METHOD_NOT_FOUND`，不再落聊天兜底。
- **生命周期守卫**（`execution_requests.py`）：`team.quota.get` 加入纯身份只读白名单；`team.list` 守卫与分流同口径：显式 `params.session_id` 或走旧处理器的真实会话号照常做存活校验（显式已删除会话仍被拦截），企业目录态（亲和号或空信封会话号）用 `guard("")` 跳过亲和号校验。
- **控制面守卫收紧**（`execution_requests.py`，PR #12923）：团队控制面不再只认 `params.session_id`，改为复用与 `team.list` 同口径的 `_team_control_plane_guard_session_id`：显式 `params.session_id` 始终校验；信封会话号仅在为空或属于网关合成亲和号（`shared_user_*` / `webhttp_*`）时忽略，其余真实业务会话号照常做存活校验，避免下游 handler 通过 `request.session_id` 兜底绕过已删除/归档会话拦截。
- **旧列表兜底**（`teams.py:1280-1293`）：空 `session_id` 跳过 `get_session_metadata`，`organization_owner_stopped` 返回 `False`。
- **团队删除兜底**（`management/teams.py`）：`delete_team` 报 `NOT_FOUND` 时查控制面行，行存在且未删除即按删除成功并立即 purge，避免创建期或本地资源缺失团队删不掉、行残留。
- **个人版**：`enterprise_only_denial` 与 `TEAM_CONTROL_METHODS` 门禁未改，个人版 `team.quota.get` 仍返回 `FORBIDDEN`；`team.list` 原本不在控制面门禁内，个人版保留旧处理器路径（仅信封会话号也会按会话态列出团队并校验会话存活），不进入企业目录实现。改后用户新建任务可读到配额，团队面板目录态不再被已删除亲和号拦截。

## 测试与验证（G3）

涉及测试调整：新增 `tests/unit_tests/agentserver/test_team_catalog_quota_worker_dispatch.py`（22 个测试函数 / 55 个参数化用例），覆盖配额分发跳过会话守卫、企业版目录态忽略 `shared_user_*` / `webhttp_*` 亲和号与空信封会话号、企业版仅信封真实会话号保留旧处理器及真实存活校验、个人版仅信封会话号/空会话号保留旧处理器与守卫、显式会话保留旧处理器且已删除会话仍被拦、6 个控制面方法经 `try_dispatch` 分发、12 个目录/控制面方法忽略已删除信封会话、控制面守卫会话号选择（空信封/`webhttp_*` 忽略、真实信封校验、显式参数优先且显式亲和号仍校验）、真实信封会话号被控制面 guard 拦截与放行、显式已删除会话优先于真实信封拦截、分发未命中回 `METHOD_NOT_FOUND` 不落聊天兜底（含 `org.expert_teams.add`）、旧列表空会话跳过元数据读取与有会话保留 `organization_owner_stopped`、团队删除 runtime 返回 `NOT_FOUND` 时控制面兜底与无行/已删行保持 `NOT_FOUND`、runtime 删除成功后立即 purge 控制面、partial 失败仅清理已删除会话（`session_only=True`）。个人版 `team.quota.get` 拒绝由既有 `test_front_method_validation.py` 参数化门禁用例覆盖，不重复新增。


```bash
python3 -m pytest -o addopts= -o asyncio_mode=auto -p no:warnings \
  tests/unit_tests/agentserver/test_team_catalog_quota_worker_dispatch.py \
  tests/unit_tests/agentserver/test_team_list_catalog_http.py \
  tests/unit_tests/agentserver/test_front_method_validation.py
```

结果 `88 passed`（168 agentserver 容器内验证：`/usr/local/bin/python3 -m pytest <三文件> -o addopts= --asyncio-mode=auto -p no:warnings -q`，develop 侧双合 `release_v0.1.0_teamdelete@4da70f999` 后实测；容器基线先经 sha256 核对，验证后已还原）。


## 网页复验（G4）

- 用户在部署环境网页端复验新建任务配额与团队面板显示正常（OK）。
- API 级复核：带已删除会话头的 `GET /api/v1/teams/quota`、`/api/v1/teams` 均 `200` 且 `ok:true`（返回 `used=2, limit=5` 与 2 个团队）；显式 `GET /api/v1/sessions/shared_user_userz/teams` 仍返回 `NOT_FOUND: session was permanently deleted`，未误放行。
