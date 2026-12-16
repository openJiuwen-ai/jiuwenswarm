---
id: B_20261216_1506_skill-detail-limit
title: Skill 发布时缺少 SkillHub 具体上传错误的中英文提示
type: B
author: waunlee
author_email: wangli143@huawei.com
modules:
  - jiuwenswarm/server/runtime/marketplace
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/server/runtime/marketplace/hub_publish_client.py
  - jiuwenswarm/server/runtime/marketplace/hub_publish_errors.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_service.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_store.py
  - jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx
  - jiuwenswarm/channels/web/frontend/src/features/assetPublishErrors.ts
  - jiuwenswarm/channels/web/frontend/src/types/assetPublish.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - tests/unit_tests/server/marketplace/test_hub_publish_client.py
  - tests/unit_tests/server/marketplace/test_asset_publish_keycloak.py
  - tests/unit_tests/server/marketplace/test_asset_publish_store.py
  - jiuwenswarm/channels/web/frontend/tests/assetPublishDrawer.test.mjs
designs: []
design_note: 发布记录新增可选的错误原因和参数，复用现有发布流程与网页语言包。
---

# Skill 发布时缺少 SkillHub 具体上传错误的中英文提示

## 现象与根因

当 `SKILL.md` 正文超过 65535 个 UTF-8 字节时，SkillHub 返回 HTTP 400 和 `invalid_plugin_config`。配置缺少必填项、标签格式错误等也使用这个错误码。AgentServer 只记录错误码，网页无法区分具体原因，误提示用户重试或重新登录。

## 修复边界

- 对照 SkillHub develop 的 `0d1034c`，解析上传响应的 `detail.message`，兼容顶层格式和 `error_message`。已知错误按错误码本地化，同码多义时从公开校验规则提取 `detail_key` 和 `detail_params`。兼容只提供错误消息的校验响应。
- 发布记录沿用原错误 JSON，只增加可选字段。只允许已知字段名、下标和数字限制作为参数。401 沿用对应登录方式的登录提示。403 优先显示已识别的业务原因，如资源类型禁止发布。普通权限拒绝、未知错误码或响应无法解析时，按登录方式显示权限不足。5xx 仍按提交结果未确认处理，不保存服务器异常正文。
- 个人版和企业版共用 `assetPublish.hubErrors`。打开历史记录或切换语言时，网页按当前语言渲染。旧记录缺少的具体原因无法恢复。未识别的 Keycloak 错误使用本地化兜底，原有自定义 OAuth Hub 的简短提示仅在与页面语言相符时展示。
- 新增 Hub 错误时，同步检查 `HUB_ERRORS`、`_RULES` 与中英文资源。成功发布、审核与重试逻辑保持原样。

## 验证

发布客户端覆盖配置、正文、角色、压缩包、配额、可见性和凭据异常。Keycloak 测试经过发布入口、模拟 Hub 拒绝、重启和状态查询。前端测试覆盖两种认证模式、同一记录中英文切换和敏感文本过滤。

关联 [Issue #8527](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8527)。

基于 `releases/enterprise_0.0.17g` 的 `8571eed94` 回合 [!12672](https://gitcode.com/openJiuwen/jiuwenswarm/pull/12672)，在 Windows 复测。发布客户端、Keycloak、存储、服务和发布 API 共 208 项通过。前端发布状态 13 项、发布抽屉 44 项、语言包 7 项、发布安全 21 项均通过，生产构建成功。

本地浏览器使用模拟 SkillHub 响应验证 400 正文超限和 403 资源类型停用的中英文提示。未连接 OCP 实测。
