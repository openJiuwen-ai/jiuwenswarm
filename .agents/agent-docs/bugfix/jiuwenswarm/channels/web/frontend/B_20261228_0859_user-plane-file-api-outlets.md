---
id: B_20261228_0859_user-plane-file-api-outlets
title: 企业版 /file-api 其余裸出口未走用户面凭据通道
type: B
author: xiaozouwyx
author_email: 552408653@qq.com
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/WorkspacePanel/FileViewer.tsx
  - jiuwenswarm/channels/web/frontend/src/services/obsUpload.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerUserPlaneMedia.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/nodes/designerNodes.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/DesignerMaterialViewer.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerChatPanel.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/controls/DesignerMaterialStrip.tsx
  - jiuwenswarm/channels/web/frontend/src/features/designer/components/DesignerAssetsPanel.tsx
  - jiuwenswarm/channels/web/frontend/tests/enterpriseFiles.test.mjs
designs: []
design_note: 沿用 B_20261224_1746 已落地的 user-plane 凭据通道（userPlaneFetch / ensureUserPlaneAccess / useUserPlaneResourceGate），仅把其余裸出口接线，不改直链与流式契约。
---

# 企业版 /file-api 其余裸出口未走用户面凭据通道

## 现象与影响

B_20261224_1746 只收编了下载/预览与 `gatewayFetch` 通道，`/file-api` 仍有三个裸出口在 cookie 失效（浏览器重启后会话 cookie 蒸发、跨标签未刷新）时直接 401：

- `WorkspacePanel/FileViewer` 的文件读取（GET）与保存（POST `/file-api/file-content`）用裸 `fetch`，同目录的 `AgentPanel/FileViewer` 已改走 `gatewayFetch`；
- `obsUpload.persistEnterpriseAttachments` 的 `upload-obs` 上传与清理（POST/DELETE）用裸 `fetch`，企业版聊天附件上传失败或清理静默失败；
- designer 预览直链（`designerAssetPreviewUrl` 输出的 `/file-api/raw-file`、`/file-api/file-content`）直接塞进 `<img>/<video>/<audio>/<a>`，没有先握手。

## 关联设计与当前契约

沿用既有契约（`services/userPlaneAccess.ts`）：JS 发起的 `/file-api` 走 `userPlaneFetch`（带 `Authorization`、401 单飞刷新重试、顺带补写 cookie）；原生直链走 `ensureUserPlaneAccess` 预握手后再设 src（`GatewayResources` 的 `useUserPlaneResourceGate`）。本次不新增契约，也不改直链与流式 Range 播放。

## 根因与修复决策

- `WorkspacePanel/FileViewer.tsx`：GET/POST 改走 `gatewayFetch`（与 `AgentPanel/FileViewer`、`ReadOnlyFileModal` 一致；`gatewayFetch` 对 `/file-api` 直落 `userPlaneFetch`）。
- `services/obsUpload.ts`：`upload-obs` 的 POST/DELETE 改走 `gatewayFetch`。
- designer：新增 `components/DesignerUserPlaneMedia.tsx`（仅 `DesignerUserPlaneImage`，内部用 `useUserPlaneResourceGate`，pending 或被拒时不渲染）；`DesignerMediaNode` 在节点层用 hook 计算 gated src，保持 `hasPreview` 原语义（`Boolean(previewSrc)`，已有输出不回落 `PlaceholderBody`、不改写布局尺寸），另以 `waitingPreview` 在握手未完成或被拒时渲染中性空占位（`aria-busy`）；`DesignerMaterialViewer` 用 hook 统一给 img/video/audio/`<a href>` 换 gated src，pending 时不渲染内容而非落 `placeholderHint`；`DesignerChatPanel`、`DesignerMaterialStrip`、`DesignerAssetsPanel` 的预览 `<img>` 换成 `DesignerUserPlaneImage`。
- 非企业版、无 manager 凭据（含模拟登录）时 gate 同步放行，行为不变。

## 回归证据与适用范围

- `node --test tests/enterpriseFiles.test.mjs`：新增 `enterprise attachment upload and cleanup ride the credentialed user-plane channel`，断言 upload-obs 的 POST/DELETE 都带 `Bearer token`（修复前无 `Authorization`）；另加 `designer preview image waits for the user-plane handshake before rendering`，断言 `DesignerUserPlaneImage` pending 期间不渲染 `<img>`、握手 200 后渲染、404 被拒后不渲染空 `src`。同时把 `setup()` 的 `globalThis.crypto = webcrypto` 改为 `Object.defineProperty`（Node 26 下 `crypto` 为只读 getter，原写法令整套用例在 setup 抛错），44/44 通过。
- 设计器相关脚本：`test:designer-materials` 11/11、`test:designer-canvas-nodes` 23/23、`test:designer-canvas-preview` 10/10、`test:designer-toolbar-visibility` 5/5、`test:designer-mentions` 10/10。
- `WorkspacePanel/FileViewer` 单独 esbuild 打包通过；未做真实企业部署下的 cookie 失效端到端复测。

## 防错模式与资料同步

新增 `/file-api` 出口必须走 `userPlaneFetch`/`gatewayFetch`（JS）或 `useUserPlaneResourceGate`（直链），不得裸 `fetch` 或直接设 src；`tests/enterpriseFiles.test.mjs` 可覆盖 JS 通道断言。

## 遗留与后续

- 其余 `/file-api` 裸直链（聊天/技能面板的 `raw-file` 图片、`/file-api/skills/upload-temp` 的 XHR 上传等）仍是同类缺口，未在本次收编。
