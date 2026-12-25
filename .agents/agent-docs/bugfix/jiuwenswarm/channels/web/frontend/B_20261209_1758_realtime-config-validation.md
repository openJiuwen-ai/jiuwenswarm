---
id: B_20261209_1758_realtime-config-validation
title: 实时全双工配置在保存前显示重名和必填校验
type: B
author: yzdnh123
author_email: yzdnh123@gmail.com
modules: [jiuwenswarm/channels/web/frontend/src/features/settings/modules/models]
files: [jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/RealtimeModelDialog.tsx, jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/MultimodalModelDialog.tsx, jiuwenswarm/channels/web/frontend/tests/multimodalModelDialog.test.mjs]
designs: []
design_note: 按用户要求沿用配置界面的 Form 字段错误，不另建报错系统。
---

# 全双工配置校验无反馈

## 现象与根因

实时模型名称与其它模型重名，点击保存后没有可见提示。新增中英文、创建/编辑及自动填名的六项回归在修复前均复现缺少字段错误。实时配置直接调用 persist 后才校验元数据，进入保存中的 disabled 表单会清除字段错误；校验失败又通过 ModelConfigSaveCancelled 结束，因此既没有稳定的字段提示，也没有保存错误。

地址、密钥或模型标识未填全时，原实现通过禁用保存按钮阻止提交，用户无法得知具体缺失项。

## 修复与契约

保存前先同步模型名称到仍应自动填充的展示名称，再检查元数据及连接字段，全部有效才进入 persist。展示名称仍复用全局去空格重名校验，排除自身；字段错误使用现有 Form 的红框、字段下方 role=alert 和中英文资源。自动填入的名称也参与校验；历史异常类型的模型名称先归一化为字符串，避免同步名称时抛异常。

移除按必填完整程度禁用保存的逻辑，为 api_base、api_key、model_name 登记现有必填提示。无效配置不发送保存请求、不关闭弹窗，也不禁用输入；用户修正后可以正常保存。音色保持可选。实际保存期间仍沿用原有锁定、保存错误与取消确认机制。复用配置表单结构，不把配置输入错误接入媒体运行时状态机提示。

## 验证

- 当前 j6653-source 分支工作区：多模态配置对话框与国际化测试 112 项通过，覆盖六项重名回归、空白必填项、修正后保存、历史异常字段归一化和保存期间禁用。
- 独立 Edge 会话加载当前 Vite 的实际组件，RPC 使用受控列表及保存替身：桌面与 390px 窄屏均显示名称字段红框及可读提示，中英文正常；重名不写入、不关闭。清空密钥仍可点击保存，提示缺少密钥且输入可编辑；修正后仅保存一次。无页面异常。未向真实用户模型目录写入测试数据。
- 复用现有语言资源，未新增文案或样式；已查看窄屏截图确认字段提示换行且按钮可见。真实保存接口的并发重名校验沿用原有服务端错误处理。
- 前端使用 Vite 生产打包验证；遵守仓库约束，未运行 TypeScript 静态检查、格式化或其它静态检查。

## English note

Real-time model metadata is now validated before saving disables form fields. Duplicate names, including automatically populated names, remain visible as shared inline validation errors. Incomplete connection settings keep Save available and report missing address, key or model fields; invalid attempts neither write nor close the dialog. All 112 related checks passed. The running UI was verified in Edge in both languages and at narrow width with controlled RPC responses, without modifying the user's model catalog.
