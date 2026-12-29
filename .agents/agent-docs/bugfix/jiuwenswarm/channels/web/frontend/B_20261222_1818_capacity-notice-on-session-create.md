---
id: B_20261222_1818_capacity-notice-on-session-create
title: 并发名额已满时新建对话只提示创建失败，不给容量原因
type: B
author: wangmingqi
author_email: wangmingqi@huawei.com
modules:
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/App.tsx
  - jiuwenswarm/channels/web/frontend/src/multi-session/state/createConversationSession.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/createConversationSession.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/i18nLocales.test.mjs
designs: []
design_note: 只在 Web 界面给已有的容量类错误补一条可辨认的提示，不改前后端契约，无独立设计。
---

# 并发名额已满时新建对话只提示「创建失败」

[Issue #7969](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7969)：企业版里专用模板的 Scope 并发设为 3，占满后新建对话，页面只显示「创建对话失败 / Failed to create conversation」，用户分不清是容量限制还是普通故障。报告者认可容量拦截本身，只报界面缺少容量原因。

## 现象与影响

- 触发条件：同一 Scope 的并发名额被占满（本例是两个可见对话加一个按用户共用的只读路由会话 `shared_user_<用户id>`），再新建对话并发送。
- 实际：没有新会话，弹窗只有「创建对话失败」。
- 预期：提示能认出是容量已满。
- 范围：企业版用户面 Web，Runtime Manager 管理的 Scope；个人版没有并发名额，不受影响。

## 关联设计与当前契约

无独立设计。本修复依赖三处现有行为：

- agent-runtime 对 route 请求返回 503 `SCOPE_FULL`，文案 `scope <id> at concurrency limit (N)`；没有可用 Pod 时返回 `NO_POD_AVAILABLE`，文案有「Pod 冷启动中」「reached max_pods=N」「外部供给池已耗尽」几种。都带 `retry_after`。
- 网关 `agent_gateway/routing/e2a_proxy.py` 的 `proxy_unary_request` 用一个 `except Exception` 把转发异常统一回成 `SERVICE_UNAVAILABLE`，只保留 `error=str(exc)`。Web 的 WS 和 HTTP 两个入口的 `session.create` 都经过这里。
- 前端 `createConversationSession.ts` 已有 `isNoPodAvailableError`，按文案兜底识别冷启动并在 30 秒预算内重试；`App.tsx` 的新建失败弹窗只分「工作空间配额 / JEV 未配置 / 其它」。

## 根因与修复决策

容量原因丢了两处：错误码丢在网关（折叠成 `SERVICE_UNAVAILABLE`），文案丢在 Web 界面（新建失败的 catch 里没有容量分支，也不展示服务端原因）。前端拿到的其实是 `{code: 'SERVICE_UNAVAILABLE', message: 'scope … at concurrency limit (3)'}`，文案一直都在。

本次只改 Web 前端：

- 新增 `isRuntimeCapacityError`，按错误码（`SCOPE_FULL`、`NO_POD_AVAILABLE`）或文案线索（`at concurrency limit`、`reached max_pods`、`外部供给池已耗尽`，以及既有的 `NO_POD_AVAILABLE`、`Pod 冷启动中`）识别容量类错误。线索取自 agent-runtime 的对外错误消息原文；同时接受未折叠的原码，是为了网关将来透传时不用再改。
- `App.tsx` 两处新建失败的 catch 增加容量分支，弹「并发已满 / Concurrency limit reached」和一句说明。
- 没有可用 Pod 的几种情况一并纳入：达到 max_pods 时立即提示；冷启动在前端 30 秒重试预算耗尽后提示。此前它们都落通用提示。

重试行为没有改：Scope 满仍然快速失败不重试，冷启动仍在 30 秒预算内重试。

考虑过、没有采用的备选：

- 网关透传 `SCOPE_FULL` 等原码，前端按码判断。更干净，但 `proxy_unary_request` 是 Web / TUI / IM 共用入口，还要补 HTTP 状态映射；与用户确认后这次只改前端。
- 只按 `code === 'SERVICE_UNAVAILABLE'` 判断。不行：AgentServer 不可达等普通故障也是这个码，会把非容量错误误报成并发已满。

## 回归证据与适用范围

候选：jiuwenswarm develop `d6fbfd716` 之上的本地未提交改动。

- `npm run test:create-conversation-session`：15 项通过，其中新增 4 项（折叠与未折叠两种形态都能识别、其它创建失败不误判、Scope 满不重试且仍按容量错误上抛、冷启动预算耗尽后仍按容量错误上抛）。改动前是 11 项，源码里没有 `isRuntimeCapacityError`。
- `npm run test:i18n-locales`：10 项通过，其中新增 1 项断言两条新文案 zh / en 都在。改动前 `multiSession.errors` 下没有 `capacityTitle` / `capacity`。
- `npm run build`：通过。
- 真实界面：本地起构建产物，`index.html` 占位符按企业版 web 镜像的 nginx 模板填入（enterprise、http、模拟登录），后端接口全部用 Playwright 桩掉，不连任何集群。在欢迎页输入文字回车，把 `POST /gateway-api/v1/sessions` 桩成 issue 证据里的 503 响应体。
  - `at concurrency limit (3)`：0.5 秒弹出「并发已满」和说明；英文界面是「Concurrency limit reached」；未发出的文字保留在输入框；点确定关闭。
  - `reached max_pods=1`：同上，不重试。
  - `Pod 冷启动中`：30 秒内重试 17 次，随后弹同一提示。
  - 不含容量文案的 503：仍是「创建对话失败 / Failed to create conversation」，与改动前一致。

未验证：

- 应用插件入口的新建对话（`App.tsx` 另一处 catch，分支写法相同，只过了类型检查和构建）。
- 真实集群端到端，没有往用户环境里造满额条件。
- WS 传输。企业版默认 HTTP，识别逻辑不依赖传输方式。

## 防错模式与资料同步

网关折叠错误码之后，前端要区分服务端错误只能靠文案线索。再新增这类判断时，线索取 agent-runtime 的对外错误消息原文，并同时接受未折叠的原码。本次没有改 AGENTS / spec。

重验条件：agent-runtime 改了这几条错误文案，或网关开始透传原码时，重跑 `test:create-conversation-session`。

## 遗留与后续

- 识别依赖 agent-runtime 的错误文案，文案一改就会退回通用提示。
- 已有会话发消息时遇到容量满，界面显示什么，本次没有查。
- 网关透传原码可以作为后续改进，未立项。
