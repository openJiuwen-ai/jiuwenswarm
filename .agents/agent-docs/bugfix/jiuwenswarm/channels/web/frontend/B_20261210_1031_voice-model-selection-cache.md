---
id: B_20261210_1031_voice-model-selection-cache
title: 语音设置切页保留已确认的实时模型
type: B
author: yzdnh123
author_email: yzdnh123@gmail.com
modules: [jiuwenswarm/channels/web/frontend/src/features/settings]
files: [jiuwenswarm/channels/web/frontend/src/features/settings/services/useRpcSettingsSource.ts, jiuwenswarm/channels/web/frontend/src/features/settings/services/SettingsSourceProvider.tsx, jiuwenswarm/channels/web/frontend/src/features/settings/components/SettingItemRenderer.tsx, jiuwenswarm/channels/web/frontend/src/features/settings/modules/experimental/VideoDuplexModelSettings.tsx, jiuwenswarm/channels/web/frontend/tests/multimodalModelDialog.test.mjs]
designs: []
design_note: 根据用户确认的保留已确认值、后台刷新及首次加载状态方案，复用设置数据源和 Select 渲染器。
---

# 语音设置实时模型闪烁

## 现象与根因

每次进入语音设置，实时模型先显示“选择实时模型”再变成已配置模型。组件切页后重新挂载，useRpcSettingsSource 的初始 values 为空，异步读取已选模型 ID；模型列表来自另一个异步数据源，Select 找不到匹配选项时显示未配置占位。加载中与真实未配置没有区分。

## 修复与有效契约

useRpcSettingsSource 按设置页保存队列、RPC request 身份及读写方法/字段映射保存内存中的已确认值；同一作用域重新挂载时同步读取，随后后台刷新，不清空现有值或显示初次加载状态。缓存不使用持久化存储，不跨设置 Provider 或 request 身份共享。成功读取/成功保存更新缓存，本地草稿与失败保存不写缓存；保存版本使更早的读取不能回写缓存。断线重连、配置变更事件及后台失败提示继续沿用原机制。

SettingsSourceController 新增可选 loading，公共下拉渲染器复用 common.loading 文案。语音模块首次加载需同时等待模型列表与当前选择；只有读取完毕且没有选择时才显示“选择实时模型”。已有模型列表的后台读取不清空选项，现有设置行、控件及样式保持复用。

## 验证与边界

本地多模态配置与国际化 114 项通过，Vite 生产打包通过。新增实际 React 组件测试控制两份读取完成顺序，验证首次加载占位、切页返回时首帧保留已选标签、后台重命名更新；Hook 测试验证成功保存缓存、草稿/失败保存隔离、后台读取失败保留值及不同 Provider 不共享。原有重连刷新与保存队列测试继续通过。

独立 Edge 会话在运行中的 Vite 中加载实际语音配置组件，RPC 使用延迟替身：两份读取未完成时显示加载中，切页返回时读取仍挂起也直接显示已配置模型，后台返回后应用更新名称，无页面异常。没有修改真实用户配置。缓存只在当前设置服务生命周期内复用，整页刷新或新建 Provider 后重新加载；重新进入仍后台核对服务配置，并非永久跳过读取。未运行静态检查或格式化工具。

## English note

Confirmed RPC settings are retained in memory within the current settings provider and request identity. Returning to voice settings renders the last confirmed model immediately while refreshing in the background. Initial loading waits for both the catalog and selection, using the shared loading placeholder. Drafts and failed writes never populate the cache. All 114 related checks, the Vite build and a controlled Edge UI verification passed.
