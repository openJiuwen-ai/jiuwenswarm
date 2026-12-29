---
id: B_20261224_1746_enterprise-file-download-cookie-dead
title: 企业版文件下载与预览纯靠登录 cookie，cookie 失效后 401
type: B
author: zmingh
author_email: sicilyzhu@foxmail.com

designs: []
design_note: 用户面门禁凭据契约沿用 S_01（agent-gateway 仓）；续期与失效重登提示复用
  managerAuthenticatedFetch 刷新通道与 F_20261203_1441 静默续期先例，本次为前端接线缺陷修复，未立独立 D。
modules: [jiuwenswarm/channels/web]
files:
  - jiuwenswarm/channels/web/frontend/src/services/userPlaneAccess.ts
  - jiuwenswarm/channels/web/frontend/src/services/fileDownload.ts
  - jiuwenswarm/channels/web/frontend/src/services/gatewayFetch.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/client/GatewayResources.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/FilePreview.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/MessageItem.tsx
  - jiuwenswarm/channels/web/frontend/src/auth/manager/authSession.ts
  - jiuwenswarm/channels/web/frontend/src/EnterpriseEntry.tsx
---

# 企业版文件下载与预览纯靠登录 cookie，cookie 失效后 401

## 现象与根因

**现象**

企业版用户面对话产物 `test1.txt`：点击下载报「"test1.txt"下载失败，请检查网络和保存
位置后重试」；点击预览报「文件预览加载失败」。同一链接换无痕窗口（等于重新登录）下载
正常。页面其余功能一切正常。

**根因（直接触发）**

企业版用户面门禁（`platform_credential`）只认 `Authorization` 头或 cookie
`openjiuwen_user_access_token`。前端业务 RPC 全部经 `managerAuthenticatedFetch` 带上
`Authorization` 头，所以页面"看似已登录"；而下载与预览是页面里唯一带不上请求头的出口：

- 下载：HEAD 探测 `fileDownloadHead` 是裸 `fetch`，下载本体是 `<a href>` 直跳——都只能靠 cookie。
- 预览：`gatewayFetch` 对 `/file-api/*` 不满足网关 base path 判定退化为裸 `fetch`；
  `GatewayImage/GatewayVideo` 与 html 预览的 `<iframe>` 是直链，同样纯 cookie。

**根因（深层缺陷）**

cookie 是会话 cookie（`syncAccessCookie` 无 Max-Age），浏览器一重启即蒸发；写它的只有
登录 `setManagerTokens` 和 `managerAuthenticatedFetch`（随业务请求补写）。下载链把
"页面已登录"错误等同于"cookie 有效"，而页面登录态实际由请求头令牌维持，两者脱同步——
cookie 失效后资源请求 401，业务请求 200 掩盖了故障。

## 修复方案

不改动下载/预览的直链契约（`<a>`/`<video>` 直链保流式 Range 渐进播放，凭据仍来自
cookie），改为让 cookie 始终活着，并给直链加一道带凭据的预握手：

1. 新增 `services/userPlaneAccess.ts`，承担三件事：
   - **主动续期**（`startUserPlaneKeepAlive`，企业入口随页面生命周期启停）：每 60 秒一跳，
     页面重新可见立即加跳；令牌进入续期提前量（有效期最后 1/4、至多提前 60 秒，复用
     `tokenSchedule` 的 `renewAt`）时调 `refreshManagerSession` 轮换令牌，其余时间
     `syncManagerAccessCookie` 免网络补写 cookie——分别覆盖空闲页、休眠标签页、长视频
     播放期，以及浏览器重启后的 cookie 蒸发与跨标签轮换滞后。
   - **直链握手**（`ensureUserPlaneAccess`）：`<a>` 直跳、`img/video/iframe` 设 src 前先发
     一笔带 `Authorization` 的 HEAD：200 则 cookie 已顺带补写成最新值；401 则单飞刷新并
     重试一次；刷新彻底失败则 `redirectToManagerLogin(true)` 跳登录页并带「登录授权已
     过期」提示（用户重登即写回新 cookie）。同 URL 在飞握手去重；瞬时网络错误放行直链
     （对齐 `prepareFileDownload` 的容错语义）。
   - **取数路由**（`userPlaneFetch`）：JS 发起的 `/file-api/*` 请求并入业务同一条凭据通道。
2. `fileDownloadHead` 改走 `userPlaneFetch`：HEAD 探测本身即握手（不新增请求），`<a>`
   直跳前 cookie 已新鲜；探测语义与 `prepareFileDownload` 的放行规则（405/5xx 放行）保持一致。
3. `gatewayFetch` 非网关/非插件资源的直落分支改走 `userPlaneFetch`：文本/Word/Excel/PPT
   四类预览组件的取数全部带凭据并自愈 401。
4. `GatewayResources` 三个直链组件（`GatewayImage/GatewayVideo/GatewayFrame`）经
   `useUserPlaneResourceGate` 先握手后设 src（非用户面 URL 同步直通，行为不变）；
   `FilePreview` 的 html 预览裸 `<iframe>` 换 `GatewayFrame`（sandbox 原样保留）。视频
   src 仍指向原始 URL，Range 渐进播放保留，仅首帧多一个握手往返。
5. `MessageItem` 下载失败弹窗：登录过期跳转已在途时不再弹「请检查网络」误导文案。
6. `authSession` 导出 `syncManagerAccessCookie`（保活免网络补写）与
   `isManagerLoginRedirectPending`（抑制误导弹窗）。

非企业版、模拟登录、外链（非同源 `/file-api/`）行为不变。

## 验证

- 本地 `npm run build`（tsc + vite）通过。
- 单测（`tests/enterpriseFiles.test.mjs`，新增同源注入/401 刷新重试/失效重登/资源级 401
  区分/续期轮换/瞬时容错/模拟登录旁路用例）与部署环境实测（下载/预览按钮、无痕对照、
  cookie 删除模拟、长视频播放期续期）在验证环境执行。

## 遗留

- 令牌非 JWT（解析不出 exp）时保活退化为纯 cookie 补写，令牌过期依赖直链握手的 401
  刷新兜底；manager 登录令牌当前为 JWT，不受影响。
- 联邦窗口（localStorage 无 manager 令牌，页面靠 X-User-Token 维持）无凭据可续可刷，
  直链 cookie 失效场景仍无解：属网关侧能力缺口（门禁不认 X-User-Token），未在本次范围。
- 视频播放期保活刷新彻底失败会跳转登录页中断播放（按「提示重新登录不算失败」口径接受）。
- `/file-api` 其余裸出口未收编（`WorkspacePanel/FileViewer` 的 file-content、`obsUpload`
  的 upload-obs、designer 资产直链）：同一坑，建议后续统一收口。
