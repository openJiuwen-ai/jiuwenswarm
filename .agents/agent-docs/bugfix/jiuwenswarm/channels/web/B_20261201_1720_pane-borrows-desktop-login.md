---
id: B_20261201_1720_pane-borrows-desktop-login
title: Office 侧边栏连接不带登录身份，登录送的免费模型不可选
type: B
modules:
  - jiuwenswarm/channels/web
  - jiuwenswarm/channels/desktop/office_addins
files:
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/desktop/office_addins/listener.py
  - tests/unit_tests/channels/web/test_app_web_pane_login.py
  - packages/jiuwenswarm-office-addin/src/clientAttachment.ts
  - packages/jiuwenswarm-office-addin/src/sessionFacade.ts
designs: []
design_note: 网关按握手读取登录身份的既有约定不变；桌面本地服务在转发侧边栏握手时补上桌面窗口的登录。无独立设计文档，取舍记录在本文。
author: zhiwen
author_email: sunshinehzw@gmail.com
---

# Office 侧边栏借用桌面窗口的登录

## 现象与影响

关联 [Issue #7264](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7264)。WorkSwarm 登录华为账号、领到免费模型后，Excel、Word、PowerPoint 侧边栏的模型列表里没有这些模型，只有本地配置的模型。

[Issue #7372](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7372)（网页对话选了模型 B，侧边栏默认仍是 A）与此相关：网页和侧边栏的每个对话各自选模型，新对话从系统默认模型开始，按设计如此；但 B 是免费模型时，侧边栏此前无法选到它。

## 关联设计与当前契约

网关在 WebSocket 握手时读取一次登录会话 id，顺序为 `X-Auth-Session` 头、`jiuwenswarm_auth` cookie、`auth_session` 查询参数，之后把它带到这条连接的每条消息上；`models.list` 只对带登录的连接列出登录送的模型，免费模型的凭据也靠它解析。网关不会把"本机唯一已登录用户"套用到没有登录身份的连接上。

桌面窗口的网页把登录会话 id 存在本地，握手时以查询参数发出，或由 cookie 带上。侧边栏运行在 Office 自己的浏览器里，由桌面本地服务的 HTTPS 端口提供页面和 `/ws` 代理，拿不到桌面窗口的登录。

## 根因与修复决策

根因：侧边栏的 `/ws` 握手不带任何登录身份，网关把它当作未登录连接。

修复决策：在桌面本地服务转发握手时补上登录，网关不改。

- 本地服务记录桌面窗口最近一次 `/ws` 握手所带的登录（按网关的顺序读取：头、cookie、查询参数）。桌面窗口按桌面 cookie 识别；源码 web 模式下按本机回环地址识别。登录后与退出后，网页都会重连，记录随之更新或清空。只接受 URL 安全字符组成的会话 id，避免写进请求头时被拆行。
- Office HTTPS 监听器标出自己服务的页面来源（`pane_origin`）。经这个监听器进来、`Origin` 正是该来源、且自己不带登录的握手，转发时补一个 `X-Auth-Session` 头。其他来源的页面不补；自带登录的握手原样转发。
- WPS 侧边栏不经过 HTTPS 监听器：WPS 用普通 HTTP 从桌面本地服务本身加载侧边栏，它的握手 `Origin` 就是本地服务自己的来源，且不带桌面 cookie。桌面模式下（有桌面 token），`Host` 为回环名、`Origin` 等于 `http://<Host>`、自己不带登录的握手，同样补上登录。同一来源下不会运行别的页面：本地服务内联返回的工作区文档都带 `sandbox`，其 `Origin` 为 `null`，在转发前即被拒绝；把自己的域名解析到 127.0.0.1 的站点因 `Host` 不是回环名而不补。源码 web 模式没有桌面窗口可借，不补。
- 恢复一轮的请求也要点名模型：网关只在请求带 `model_name` 且是登录送的模型时，才给它附上该账号的模型凭据。侧边栏把工具结果交回（`source: client_tool_interrupt`）和回答提问的 `chat.send` 此前不带 `model_name`，免费模型的一轮在第一次工具调用之后就以 `login_required` 失败，Office 和 WPS 侧边栏都是如此。现在这两种请求和网页对话一样，带上当前选中的模型。
- 已知限制：登录前已打开的侧边栏要重连后才带上登录。

未采用的方案：网关对无登录的本机连接回落到唯一已登录用户（网关明确不做这种回落，且会影响所有本机客户端）；让侧边栏自己走一遍登录（Office 浏览器里无法复用桌面已完成的登录）。

## 回归证据与适用范围

- `test_app_web_pane_login.py`（真实本地 HTTP 服务与 Office HTTPS 监听器，记录网关收到的握手）：桌面窗口以查询参数或 cookie 带登录时，侧边栏握手被补上同一登录；桌面窗口退出后不再补；其他来源的页面不补；侧边栏自带登录时不覆盖；桌面窗口自己的握手原样转发。去掉修复后核心用例失败。
- `test_app_web_pane_login.py` 中带桌面 token 的用例：WPS 侧边栏握手补上桌面窗口的登录，且不覆盖已记录的登录；`Origin: null` 的沙箱文档到不了网关；其他来源、非回环 `Host` 的握手不补。去掉 WPS 部分的修复后核心用例失败。
- `clientAttachment.test.ts`、`paneController.test.ts`：交回工具结果和回答提问的 `chat.send` 带上选中的模型；没有选中模型时不带。
- 真机（Mac WPS 演示，侧边栏从 `http://127.0.0.1:5373/office/wps/` 加载，在 Chrome 打开的桌面页登录华为账号）：修复前侧边栏模型列表只有本地配置的 3 个模型；加上 WPS 握手补登录后列出 4 个免费模型，但选 GLM-5.2 问"一共有几页"，读取演示文稿后交回结果时报"免费模型的登录已失效"（后端 `login_required`）；再加上恢复请求点名模型后，同一问题读取演示文稿后回答"4"，与文档页数一致。
- 真机（Mac Excel，生产路径 `https://localhost:5543`，在 Chrome 打开的桌面页登录华为账号）：修复前侧边栏模型列表无免费模型；修复后列出 DeepSeek-V4.1-Flash-1017、GLM-5.3、GLM-5.2、openPangu-2.0-Pro，选 GLM-5.2 发消息正常回复，后端日志有该模型的成功调用。
