---
id: F_20261220_2330_webui-service-requests
title: 页内插件的单次 HTTP 服务请求
type: F
author: xiaoyao42
author_email: xiaoyao42@huawei.com
modules: [extension-webui, web-channel, web-ui]
files:
  - jiuwenswarm/extensions_v2/management/webui_package_manager.py
  - jiuwenswarm/extensions_v2/webui/README.md
  - jiuwenswarm/extensions_v2/webui/README_EN.md
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/service_requests.py
  - jiuwenswarm/channels/web/frontend/vite.config.ts
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/
  - jiuwenswarm/channels/web/frontend/tests/fixtures/webuiEvents.ts
  - jiuwenswarm/channels/web/frontend/tests/webuiExtensionLifecycle.test.mjs
  - tests/unit_tests/channels/web/test_webui_service_requests.py
designs: []
design_note: 根据 MindAgent 设备探测和登录流程确定第一阶段范围，复用 0.2.10 服务声明与单次请求，不沿用旧版的入口和工作区身份设计。
migration_source: .agents/agent-docs/features/F_20261220_2330_webui-service-requests.md
migration_revision: 19547a49f30c641c6a7b946b1df5d5bef4c59056
migration_blob: 446bc6b2a2bd0300f6b0e0759eb437eb20ce5996
migration_sha256: 0012228f792331b1867880d6162e6fe6fbc31d2d36fe550f1c290748b3a65261
---

# 页内插件的单次 HTTP 服务请求

## 独立交付范围（2026-12-22）

基于 `d1e7d0f004` 单独交付普通视图的 `frontend.services` 和 `ops.services.request()`。复用现有插件发布、视图挂载和事件处理流程，不依赖两阶段启动、前置入口、桌面定制或多服务连接。只支持 HTTP 和 HTTPS，绑定只接受 `phase: "http"`，拒绝连接声明和错误映射。设备的 HTTP 状态作为结果传递，避免浏览器对 421 自动重试和对 407 的特殊处理。同步处理函数返回时立即撤销请求权限；异步处理函数可等待结果。凭据绑定只替换指定的查询字段。

在 macOS、Node 22 和 Python 3.11 上，独立候选的前端 `test:webui-events`、`test:webui-ws-events`、`test:webui-page-instances`、`test:webui-integration`、`test:webui-client` 共 301 项通过；单次请求、发布、Web 资源、静态缓存、恢复入口、代理和隧道相关的 9 个 pytest 文件共 209 项通过。Core、Gateway 和 E2A 采用仓库锁定的源码。

另以 Node 加载实际发布的普通侧栏插件，经 `ui.ready` 调用真实 Python Web 和回环设备。根路径及 `/swarm` 各 5 次 POST，设备各收到 5 次；421、407、302、401、200 依次交付，保留原始查询串和声明的请求头，范围外请求被拒绝。初次使用 `/portal` 时，既有 Memory Portal 路由截获了清单请求并返回 404，本次未调整该路由。未用此独立版本验证真实设备、图形浏览器或桌面安装包。

下文为此前与启动功能共同开发时的历史记录，前置入口和混合服务不属于此次独立提交。

## 初版能力边界

工作台启动前，插件需要探测设备并登录或恢复已有会话。进入工作台后，普通视图还可执行退出等操作。这些请求均可独立完成，无须在登录前建立 Gateway 连接。个人版桌面窗口和本机浏览器可调用此能力，目标设备可以在远端。使用示例与参数约束见 `jiuwenswarm/extensions_v2/webui/README.md` 的“单次 HTTP 服务请求”。

## 复用与取舍

- 初版从 0.2.10（4256c9c715）沿用 `frontend.nativeServices`、`requestBindings`、`ops.services.request` 和单次请求路径。允许插件继续声明混合服务。WebSocket 字段和失败映射只做声明校验。未迁入旧版入口、连接登记、账号状态、工作区路由或模型导入。
- 发布器校验服务和写入目标，同一路径命中的绑定不能重复写入同一位置的同名字段。浏览器只提取 HTTP 服务名。Web 从当前发布索引读取协议、端口、路径前缀和凭据绑定，不根据产品名称、槽位或账号选择策略。
- 调用方来自当前挂载的视图。事件处理器结束、挂载离开、入口放行或调用方取消时，未完成的请求不能交付成功结果。公共消息不转授视图的请求权限。同源 ESM 共享页面信任边界，发布标识不能用于隔离同源恶意脚本。
- Python Web 核验页面来源和本机访问条件，按包、版本、激活代次和桌面启动会话读取已提交发布。网络调用期间释放发布锁，交付响应前再次核验。每次仅接受当前路径需要的凭据，不登记连接、不保留凭据、不跟随重定向。已到达设备的操作无法撤回。
- 插件解释上游状态码、决定登录是否成功并持有令牌。Gateway、AgentServer、Agent Harness、Team、WebClient 和正式产品插件均未改变。

## 验证与限制

- 143 项 Python 定向测试通过，覆盖服务声明、真实回环 HTTP、凭据覆盖、停用时的在途响应、桌面访问、静态资源、企业代理与既有隧道。278 项前端测试通过，覆盖事件、视图实例、集成与工作台消息。交叉检视发现的六种重叠绑定及普通处理器结束后迟到响应均先复现，再用回归测试确认修复。
- Chrome 经 Vite 根路径、Python Web 和模拟设备运行临时入口。复用 mindagent.workbench 1.0.0 的服务声明和业务函数，端口改为本机测试端口。设备探测返回 404，登录、恢复时刷新和退出成功。仅退出携带授权头，设备未收到浏览器 Cookie，未建立工作台 WebSocket。Python Web 另测部署路径前缀。
- 未运行完整 MindAgent 工作台、真实一体机、打包桌面端或带部署前缀的 Vite。正式插件仍需迁移旧入口；连接失败触发的自动续期、切换工作区和退出后模型密钥的实际有效性均未验收。

## 2026-12-21 · 服务声明改名

为与 `ops.services.request()` 对应，改用 `frontend.services` 表示插件声明的服务，不再使用容易被理解为限于本机的名称。清单、发布索引和两端读者使用同一个名称；SDK 类型改为 `ServiceRequest` 和 `ServiceResponse`。服务 ID、绑定、Ops 调用、事件与错误码不变。旧清单需替换字段并重新打包，不接受旧名或两者混用。当前规则见 [WebUI 插件宿主契约](../specs/jiuwenswarm/channels/web/S_01_webui_plugin_host.md#单次-http-服务请求)。

- 在 `bcd9ff07b2` 工作区基线上，先使用新字段验证改名前的发布器拒绝清单、前端无法请求，再验证改名后的 Python Web 接入与包管理定向测试 165 项、前端 `test:webui-events`、`test:webui-page-instances`、`test:webui-integration` 共 303 项通过。
- AgenticHub 当时公开的 15 个系统插件最新版安装包未使用旧字段。另在仓外复制 `mindagent.workbench.single` 1.0.0 和 `mindagent.workbench` 1.0.2 的包内容，仅替换清单字段后，发布与前端读取 HTTP 服务名均通过。未修改原插件，未验证真实设备登录或工作台连接。
