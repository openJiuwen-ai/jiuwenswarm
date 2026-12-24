---
id: B_20261224_1746_enterprise-file-download-cookie-dead
title: 企业版文件下载与预览纯靠登录 cookie，cookie 失效后 401
type: B
author: zmingh
author_email: sicilyzhu@foxmail.com

designs: []
design_note: 用户面门禁凭据契约沿用 S_01（agent-gateway 仓）与既有 managerAuthenticatedFetch 通道，本次为前端接线缺陷修复，未立独立 D。
modules: [jiuwenswarm/channels/web]
files:
  - jiuwenswarm/channels/web/frontend/src/services/userPlaneFetch.ts
  - jiuwenswarm/channels/web/frontend/src/services/gatewayFetch.ts
  - jiuwenswarm/channels/web/frontend/src/services/fileDownload.ts
  - jiuwenswarm/channels/web/frontend/src/features/webui/client/GatewayResources.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ArtifactsPanel/FilePreview.tsx
---

# 企业版文件下载与预览纯靠登录 cookie，cookie 失效后 401

## 现象与根因

**现象**

企业版用户面对话产物 `test1.txt`：点击下载报「"test1.txt"下载失败，请检查网络和
保存位置后重试」；点击预览报「文件预览加载失败」。同一链接换无痕窗口（等于重新
登录）下载正常。页面其余功能一切正常。

**根因（直接触发）**

企业版用户面门禁（`platform_credential`）只认 `Authorization` 头或 cookie
`openjiuwen_user_access_token`。前端业务 RPC 全部经
`buildRuntimeIdentityHeaders`/`managerAuthenticatedFetch` 带上 `Authorization`
头，所以页面"看似已登录"；而文件下载与预览是页面里唯一带不上请求头的出口：

- 下载：HEAD 探测 `fileDownloadHead` 是裸 `fetch`，下载本体是 `<a href>` 直跳
  ——都只能靠 cookie。
- 预览：`gatewayFetch` 对 `/file-api/*` 不满足网关 base path 判定，退化为裸
  `fetch`；`GatewayImage/GatewayVideo` 直链 `<img>/<video>` 同样纯 cookie。

**根因（深层缺陷）**

cookie 是会话 cookie（`syncAccessCookie` 无 Max-Age），浏览器一重启即蒸发；写它的
只有登录 `setManagerTokens` 和 `managerAuthenticatedFetch`。下载链把"页面已登录"
错误等同于"cookie 有效"，而页面登录态实际由请求头令牌维持，两者脱同步——cookie
失效后资源请求 401，业务请求 200 掩盖了故障。

## 修复方案

把 `/file-api/*` 资源请求并入业务请求同一条凭据通道，网关零改动（门禁本来就认
Authorization）：

1. 新增 `services/userPlaneFetch.ts`：`isUserPlaneResourceUrl` 判定企业版同源
   `/file-api/` 路径；有 manager 会话凭据（非模拟登录）时走
   `managerAuthenticatedFetch`——带 Authorization、401 单飞刷新重试一次，并把
   cookie 补写回来；否则保持原生 fetch。
2. `gatewayFetch` 非网关/非插件资源的直落分支改走 `userPlaneFetch`（保留测试
   注入的 `fetcher`）：文本/Word/Excel/PPT 四类预览组件全部经此路径，零改动修复。
3. `needsGatewayResource` 纳入企业版 `/file-api/` URL：chat 内嵌图片/视频、预览
   弹层 image/video/pdf/html 走既有 blob 通道（`useGatewayResourceState` →
   带凭据 GET → objectURL）；`MessageItem` 与 `ArtifactsPanel` 的下载按钮经
   `downloadGatewayResource` 变为带凭据 fetch + `downloadBlob`，替代 `<a>` 直跳。
4. `fileDownloadHead` 改走 `userPlaneFetch`（HEAD 探测恢复真实有效性判断）。
5. `FilePreview` 的 html 预览裸 `<iframe>` 换 `GatewayFrame`（sandbox 原样保留，
   取数改带凭据）。

非企业版与桌面（pywebview）分支行为不变；外链（非 `/file-api/`）保持原生 fetch。

## 验证

- 本地 `npm run build`（tsc + vite）通过。
- 部署环境实测（下载/预览按钮、无痕对照、cookie 删除模拟）待部署后执行。

## 遗留

- `/file-api` 其余裸 fetch 出口未收编（`WorkspacePanel/FileViewer` 的
  `file-content`、`obsUpload` 的 `upload-obs`、designer 资产直链）：同一坑，建议
  后续统一收口到 `userPlaneFetch`。
- blob 下载整文件进内存：产物文件大时有内存压力（个人版网关资源下载本就是此
  行为，暂按现状接受）。
- 联邦令牌（X-User-Token）窗口若 localStorage 无 manager 令牌，`userPlaneFetch`
  退化为原生 fetch：门禁本身不认 X-User-Token，属网关侧能力缺口，未在本次范围。
