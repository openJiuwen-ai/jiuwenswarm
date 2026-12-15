---
id: B_20261201_1720_pane-borrows-desktop-login
title: Office 侧边栏连接不带登录身份，登录送的免费模型不可选
type: B
modules:
  - jiuwenswarm/channels/web
  - jiuwenswarm/channels/desktop/office_addins
files:
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/pane_logins.py
  - jiuwenswarm/channels/desktop/office_addins/__init__.py
  - jiuwenswarm/channels/desktop/office_addins/listener.py
  - tests/unit_tests/channels/web/test_app_web_pane_login.py
  - packages/jiuwenswarm-office-addin/src/clientAttachment.ts
  - packages/jiuwenswarm-office-addin/src/sessionFacade.ts
  - packages/jiuwenswarm-office-addin/src/paneController.ts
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
- WPS 侧边栏不经过 HTTPS 监听器：WPS 用普通 HTTP 从桌面本地服务本身加载侧边栏，它的握手 `Origin` 就是本地服务自己的来源，且不带桌面 cookie。桌面模式下（有桌面 token），`Host` 为回环名、`Origin` 等于 `http://<Host>`、自己不带登录的握手，同样补上登录。无桌面 token 的本机回环启动模式（`jiuwenswarm-start` / `jiuwenswarm-web`）下，本地服务依然开放安装与卸载；此时通过 `/ws` 查询参数里的 `app_id`（`office_powerpoint`、`office_word`、`office_excel`）区分 WPS 侧边栏与网页主窗口，并保持相同的回环 `Host` 与精确 `http://<Host>` `Origin` 校验，使侧边栏既能借用登录又不被误认成主窗口。同一来源下不会运行别的页面：本地服务内联返回的工作区文档都带 `sandbox`，其 `Origin` 为 `null`，在转发前即被拒绝；把自己的域名解析到 127.0.0.1 的站点因 `Host` 不是回环名而不补。
- 恢复一轮的请求也要点名模型：网关只在请求带 `model_name` 且是登录送的模型时，才给它附上该账号的模型凭据。侧边栏把工具结果交回（`source: client_tool_interrupt`）和回答提问的 `chat.send` 此前不带 `model_name`，免费模型的一轮在第一次工具调用之后就以 `login_required` 失败，Office 和 WPS 侧边栏都是如此。现在这两种请求和网页对话一样，带上当前选中的模型。
- 只有桌面窗口的对话连接（`/ws`、`/ws/gateway`）更新记录。桌面窗口的其他连接（代码模式的 `/ws/git`）不带登录，此前每打开一次就把记录清空，之后新开的侧边栏都拿不到免费模型。
- 记录变化（登录、退出、换账号）时，本地服务断开借用旧登录的侧边栏连接；侧边栏自动重连，带上新的登录，并在重连后重新拉取模型列表。登录前已打开的侧边栏不再需要关掉重开。

[Issue #7386](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7386) 的 WPS 部分用同一份连接登记：卸载 WPS 加载项后，本地服务断开已打开的 WPS 侧边栏连接；WPS 已没有注册时，WPS 侧边栏的握手被拒绝（403），侧边栏停在连接中断。Office 侧边栏由 HTTPS 监听器关闭时断开，行为不变。

未采用的方案：网关对无登录的本机连接回落到唯一已登录用户（网关明确不做这种回落，且会影响所有本机客户端）；让侧边栏自己走一遍登录（Office 浏览器里无法复用桌面已完成的登录）。

## 回归证据与适用范围

- `test_app_web_pane_login.py`（真实本地 HTTP 服务与 Office HTTPS 监听器，记录网关收到的握手）：桌面窗口以查询参数或 cookie 带登录时，侧边栏握手被补上同一登录；桌面窗口退出后不再补；其他来源的页面不补；侧边栏自带登录时不覆盖；桌面窗口自己的握手原样转发。去掉修复后核心用例失败。
- `test_app_web_pane_login.py` 中带桌面 token 的用例：WPS 侧边栏握手补上桌面窗口的登录，且不覆盖已记录的登录；`Origin: null` 的沙箱文档到不了网关；其他来源、非回环 `Host` 的握手不补。去掉 WPS 部分的修复后核心用例失败。
- `clientAttachment.test.ts`、`paneController.test.ts`：交回工具结果和回答提问的 `chat.send` 带上选中的模型；没有选中模型时不带。
- 真机（Mac WPS 演示，侧边栏从 `http://127.0.0.1:5373/office/wps/` 加载，在 Chrome 打开的桌面页登录华为账号）：修复前侧边栏模型列表只有本地配置的 3 个模型；加上 WPS 握手补登录后列出 4 个免费模型，但选 GLM-5.2 问"一共有几页"，读取演示文稿后交回结果时报"免费模型的登录已失效"（后端 `login_required`）；再加上恢复请求点名模型后，同一问题读取演示文稿后回答"4"，与文档页数一致。
- 真机（Mac Excel，生产路径 `https://localhost:5543`，在 Chrome 打开的桌面页登录华为账号）：修复前侧边栏模型列表无免费模型；修复后列出 DeepSeek-V4.1-Flash-1017、GLM-5.3、GLM-5.2、openPangu-2.0-Pro，选 GLM-5.2 发消息正常回复，后端日志有该模型的成功调用。
- 测试打回后的第二轮（`test_app_web_pane_login.py` 新增用例，去掉修复后其中 4 个失败）：桌面窗口打开 `/ws/git` 后侧边栏仍借到登录；登录前已连上的侧边栏在登录后被断开，重连时带上登录；桌面窗口退出时侧边栏被断开；桌面窗口以同一登录重连时侧边栏不受影响；卸载 WPS 后已打开的 WPS 侧边栏被断开，再次握手被拒绝，桌面窗口的连接不受影响。`paneController.test.ts`：侧边栏重连后重新拉取模型列表。
- 第二轮真机（Mac，Chrome 中的桌面页已登录）：修复前，用桌面 cookie 打开一次 `/ws/git` 后，模拟侧边栏的 `models.list` 从 4 个免费模型变为 0；修复后打开 `/ws/git` 前后都是 4 个。模拟桌面窗口退出时，4 条真实 WPS 侧边栏连接全部断开并在数秒内重连，借到的登录随之清空；重启本地服务、各连接以任意顺序重连后，真实 WPS 演示侧边栏的模型列表列出 4 个免费模型。经桌面接口卸载 WPS 后，4 条 WPS 侧边栏连接全部断开，之后 24 秒内没有一条重新连上；重新安装后数秒内自动重连。
- 第三轮修复（[Issue #7386](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7386) Windows `jiuwenswarm-start` 复现，无桌面 token 模式）：`test_app_web_pane_login.py` 新增 3 个无桌面 token 用例，修复前其中 2 个失败（已打开 WPS 连接未被断开、WPS 侧边栏未借到登录），修复后全部 19 个用例通过；`test_app_web_office_addins.py` 全部通过。
