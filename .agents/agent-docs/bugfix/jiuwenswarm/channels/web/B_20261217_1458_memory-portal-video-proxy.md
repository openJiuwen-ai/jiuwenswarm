---
id: B_20261217_1458_memory-portal-video-proxy
title: 同源 Portal 代理漏转发视频资源接口导致视频记忆入口隐藏
type: B
author: ToNy_St4rk
author_email: dengjiahao9@huawei.com
modules: [jiuwenswarm/channels/web]
files:
  - jiuwenswarm/channels/web/memory_portal_proxy.py
  - tests/unit_tests/channels/web/test_memory_portal_proxy.py
designs: []
design_note: 对现有同源 Portal 接入契约的局部修复，沿用 Memory 视频资源 HTTP 协议，无独立设计。
---

# 同源 Portal 视频资源代理修复

## 现象与影响

个人版 Swarm 内嵌记忆仓库中，「经验记忆」后的「视频记忆」入口消失。
上游能够返回 `available=true`，但浏览器的 `GET /v1/portal-videos/capabilities`
被 Web 代理以 404 拒绝，未到达 Memory；Portal 将可选能力探测失败视为不可用并隐藏入口。
静态脚本正常加载和文本记忆正常使用不能证明视频链路可用。

## 关联设计与当前契约

沿用 [S_03_memory-portal](../../../../specs/jiuwenswarm/server/runtime/S_03_memory-portal.md)
的同源代理、身份隔离与动态端口发现规则。视频路径和方法依据依赖声明的 agent-memory
`portal/video_impl/video_http.py` 及浏览器 `video.js`、`video-preview.js` 核对；Swarm 只转发，
能力、资源权限、大小限制、持久化与解析仍归 Memory。

## 根因与修复决策

旧代理只接受单层 `/v1/<verb>` 的 POST，漏掉视频命名空间的多层路径、GET 和 PUT。
只补能力探测仍会使列表、媒体和后续操作失败；普通 JSON 的 4 MiB 缓冲上限也不能直接用于视频上传。

- 按已存在的上游协议明确列出视频路径和方法，保留未知路径、错误方法、跨源和点路径拒绝。
- 转发浏览器 Portal 会话及 Range，不转发 Swarm 登录凭据或自报身份；继续逐请求读取当前 Memory 端口。
- 视频内容 PUT 按 Content-Length 有界分块读取；Memory 继续验证上传声明和资源大小。普通 JSON 上限不变。
- 媒体响应分块交付，保留范围读取和有界重试头；响应已经开始后不追加第二个状态或错误正文。
- Portal 图片 CSP 允许本页产生的 blob 图片，满足鉴权 fetch 后展示封面/片段图的现有消费方式。

未采用强行显示视频入口：服务端未启用视频资源时应继续隐藏，不能伪造可用能力。
未采用放开整个 `/v1/` 子树：不需要把其他业务入口暴露给浏览器。
未采用整段视频缓冲或提高所有 JSON 请求上限：避免视频内存占用随文件大小增长。

## 回归证据与适用范围

修复前定向用例通过实际 `_SpaStaticHandler` 发起请求，确认上游可用但同源能力请求返回 404。
回归入口为 `tests/unit_tests/channels/web/test_memory_portal_proxy.py`，覆盖能力探测、列表/详情/管理路径、
超过 JSON 上限的分块 PUT、流式媒体、Range/Retry-After、截断响应、身份隔离和原有端点生命周期。

Windows 环境中原始基线的三个端点替换用例也失败：其断言要求锁文件释放后必须留存。
兼容不同 filelock 后端的锁文件生命周期后，仍严格要求正式记录存在且没有临时发布文件残留；
该调整不改变端点运行时代码。相关回归结果为 75 passed、1 skipped（Linux 专用进程标识用例）。

完整浏览器链路已通过：本分支构建的 Swarm Web → 新建 Gateway/AgentServer → 新建 Memory，
在真实 video_archive 配置下，「视频记忆」显示在「经验记忆」之后，点击显示 0 个视频与空列表，
没有能力探测或列表路由错误。测试机缺少 FFmpeg/ffprobe，上传按钮如实禁用，未验证真实视频解析。
浏览器证据：`C:/Users/Administrator/AppData/Local/Temp/videoportal-browser-w0AOyu`。
自检覆盖完整改动，核对上游协议、方法白名单、身份隔离、流式传输和错误边界，未发现阻塞问题。
本地原始日志位于系统临时目录，不纳入 Git。当前验证复用授权的第三方依赖，
不能扩大解释为所有锁定依赖和所有平台的验证。

## 防错模式与资料同步

同源代理新增可选业务能力时，应沿实际消费者核对能力发现、方法、后续路径、媒体头与体传输，
不能仅凭首页/文本请求成功认定接入完整。已同步 S_03 和中英文 Portal 使用说明。

## 遗留与后续

Memory 必须实际启用视频资源能力；缺少模型或工具时的上传/解析状态仍以服务端能力为准。
不在此修复中调整 agent-memory 的默认视频目录、模型配置或原生视频解析策略。

## Release 0.2.11 backport validation

Based on upstream `releases/0.2.11` at `a43db027f3d3305977ec041513b035f8827558ab`.
The proxy implementation and regression tests match the validated develop fix.
Release candidate regression: 75 passed, 1 skipped (Linux-only process identity).
Log: `C:/Users/Administrator/AppData/Local/Temp/videoportal_fix_bd8dnleh/release0211-proxy.log`.
The browser evidence above was collected on the develop fix; the full browser scenario was not rerun on this release branch.
