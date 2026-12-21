---
id: S_01_webui_plugin_host
title: WebUI 插件宿主契约
type: S
author: xiaoyao42
author_email: xiaoyao42@huawei.com
modules: [extension-webui, web-channel, web-ui]
files:
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/channels/web/service_requests.py
  - jiuwenswarm/channels/web/frontend/vite.config.ts
  - jiuwenswarm/channels/web/frontend/src/features/webuiExtensionsV2/
  - jiuwenswarm/extensions_v2/management/webui_package_manager.py
  - jiuwenswarm/extensions_v2/webui/
---

# WebUI 插件宿主契约

## 单次 HTTP 服务请求

WebUI 插件在 `manifest.json` 的 `frontend.services` 中按 ID 声明服务。每个服务只包含 `http` 和可选的 `requestBindings`，绑定只接受 `phase: "http"`。发布器校验协议、端口、路径前缀和绑定目标后向发布索引写入 `services`。未声明服务的插件不受影响。不接受旧字段 `nativeServices`，不声明长连接或错误映射。

个人版桌面窗口和本机浏览器中，已挂载视图的处理函数可调用 `await ops.services.request(serviceId, request)`。前端只从发布索引提取服务名，包 ID、版本、激活代次来自当前视图。公共消息不继承请求权限；处理函数结束后不能再发起请求，处理函数结束、视图卸载或调用取消后不交付迟到结果。

请求由同源的 Python Web 接口 `POST /ws/webui-service/requests` 转发，不依赖 Gateway 连接。Web 服务在发送前和交付结果前核对已提交的发布及桌面启动会话，网络访问期间不持有发布锁。只对命中路径写入本次凭据，未绑定的查询字段保持原样；不登记连接、不保存凭据、不跟随重定向、不自动重试。已到达设备的操作无法撤回。

设备状态码作为数据传递，宿主请求成功时返回 HTTP 200 和 `X-WebUI-Service-Response`，插件收到 `{ status, body }`，由插件判断业务结果。宿主拒绝或转发失败与设备状态码分开处理。同源插件共享页面信任边界。声明示例及参数限制见[插件开发指南](../../../../../../jiuwenswarm/extensions_v2/webui/README.md#单次-http-服务请求)。
