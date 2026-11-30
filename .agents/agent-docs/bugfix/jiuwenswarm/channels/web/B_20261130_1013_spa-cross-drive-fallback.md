---
id: B_20261130_1013_spa-cross-drive-fallback
title: Windows 跨盘符静态路径请求从 400 改为 SPA 回退到 index.html（#3764 语义定稿）
type: B
author: yuhaiquan
author_email: 384127717@qq.com
designs: []
design_note: 由 issue #3764 与 PR !5862 的回退语义移植驱动，无独立 D；400 与 SPA 回退的方案取舍及与 develop 线的有意分叉记录于本文。
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/app_web.py
  - tests/unit_tests/channels/web/test_web_file_api_errors.py
---

# Windows 跨盘符静态路径请求从 400 改为 SPA 回退到 index.html（#3764 语义定稿）

## 现象与影响

两层现象，需要分开看：

1. **崩溃（已由 !7908 修复）**：Windows 上 `_SpaStaticHandler.send_head()` 用
   `os.path.commonpath()` 校验请求路径是否在静态目录内；静态目录在 D: 盘、请求
   `/E:/outside` 时跨盘符比较抛 `ValueError`，未捕获导致请求异常结束（连接直接
   断掉、客户端收不到任何 HTTP 响应），SPA 回退也不执行。!7908（2026-10-12 合入
   develop 与各发布线）把 NUL、跨盘符等畸形路径统一转为 `400 invalid_path`，
   崩溃已消除。
2. **语义与 issue 期望不符（本文档的主题）**：issue #3764 的期望行为是"跨盘符
   或其他无法比较的路径应视为不在静态目录中，并**回退到 /index.html**"，而 400
   方案返回的是显式拒绝。本线（dev_1130b，0.2.10 工作线）按用户定稿采用回退
   语义完成 issue 的完整期望。

## 关联设计与当前契约

无独立 D。涉及的契约：

- `send_head()` 的路径判定链：NUL 前置拦截 → `commonpath` 目录逃逸严判 →
  静态资源 404（静态后缀不回退 HTML）→ SPA 回退（`/index.html`，经
  `_check_desktop_access()` 桌面 Cookie 门控）。
- `_resolve_route_relative_static` 自带 `except ValueError: continue` 防护，
  跨盘符候选不会穿透。
- 工具描述允许 ask_user…（无关）；本修复不改变任何 `/file-api` 行为。

## 根因与修复决策

**崩溃根因**：`os.path.commonpath` 在 Windows 上对跨盘符路径抛
`ValueError`（"Paths don't have the same drive"），`handle_one_request` 只捕获
`TimeoutError`，异常穿透 socketserver 直接断连。

**方案取舍（两轮决策）**：

- **!7908（develop 现状）**：捕获 `(OSError, ValueError)` → `400 invalid_path`。
  优点：显式拒绝畸形请求，reviewer（xiaoyao42/douran）认可；缺点：与 issue
  报告人期望的 SPA 回退不一致，且 400 对"挂载暂时不可用"这类暂时态不够友好。
- **!5862 / !6679（reporter 与 sync 准备的回退方案）**：跨盘符视为不在静态
  目录内 → 回退 index.html。符合 SPA 部署惯例（nginx try_files 对未命中路由
  回退应用外壳），完成 issue 的完整期望；缺点：对畸形探测请求返回应用外壳
  而非显式拒绝。
- **本线定稿**：采用回退语义。决策主体为分支负责人（用户）——与开关锁死语义
  （!10678）同属"按 issue 期望完成行为"的系列定稿。

**实现（锚点判等，异常不再发生）**：在 `commonpath` 之前增加
`target.anchor == base_dir.anchor` 判等短路——跨盘符/盘符替换请求的解析结果
锚点与静态根不同，直接判 `in_base=False` 落入既有 SPA 回退分支；锚点相同的
（同盘符、UNC 根一致）仍由 `commonpath` 严判目录逃逸，行为与 !7908 完全一致。
`NUL` 前置拦截与其余 `except (OSError, ValueError)` → 400 保持不变。
选择锚点判等而不是"捕获 ValueError 后转回退"：避免异常控制流承担业务语义，
且锚点比较不触磁盘、不依赖异常消息文本。

> **移植说明**：!5862（liuli 的 fix/windows-spa-cross-drive-path-upstream，
> 9 月陈旧 merge 分支）实现同一语义，但相对当前分支有 5986 文件 / ±123 万行
> 基线漂移，整 PR pick 等于回退三个月演进。本提交只移植其语义与回归思路。

**备选与拒绝：**

- 「捕获 ValueError 后按 !5862 直接改写 `self.path = "/index.html"`」被拒绝：
  异常消息文本匹配脆弱（跨 Python 版本），且把回退语义藏进 except 控制流；
  锚点判等在异常发生前消除了该形态。
- 「维持 400 并关闭 issue」被拒绝：本线定稿按 issue 期望完成回退语义（用户
  决策），400 方案保留在 develop 线（见下"分叉契约"）。

## 与 develop 线的有意分叉（同步契约）

- **develop / !7908**：跨盘符静态路径 → `400 invalid_path`。
- **本线（dev_1130b，0.2.10 工作线）**：跨盘符静态路径 → SPA 回退
  `/index.html`；跨盘符静态资源（含后缀）→ 404 不回退 HTML。
- 该分叉**有意为之**：develop→0.2.10 线同步触及 `send_head` 时，不得无声把
  锚点判等改回纯 commonpath + 400；若 develop 侧后续也采纳回退语义
  （!6679 仍 Open，可作参照），本线应随之收敛为同实现。
- 检视提示：本 PR（!11225）的 AI 检视四条 Medium 意见均为 develop 线
  !10678 检视已裁决点的重新提出（POSIX anchor 守卫第三轮定案维持、
  historyPatch 覆盖为 !10548 不采纳的 Nice-to-Have、开关锁死语义为用户
  三审定稿），与本修复无关，维持 develop 裁决。

> 移植注记（2026-11-30）：本修复已 cherry-pick 到 dev_1130 线（提交
> `6942402ee2`，索引修正 `8bf3ee54ce`）。上述"回退语义 + 分叉契约"在
> dev_1130b 与 dev_1130 两条 0.2.10 工作线上同时生效；两线 app_web.py
> 其余区域各自演进（存在 271 行周边差异），develop 同步触及 `send_head`
> 时须与两条线分别核对。

## 回归证据与适用范围

修复提交 `04a87af5b7`（2026-11-30，分支 `dev_1130b`，关联 issue #3764）。

- dev_1130 线移植提交：`6942402ee2`（同内容 cherry-pick，上下文与
  dev_1130b 一致故干净落位）；INDEX 修正 `8bf3ee54ce`；E2E 在 dev_1130
  复跑 8/8（跨盘符回退 200、普通路由不变、NUL 400），目标用例 19/19、
  web 通道 347 passed。

- 新增 `test_send_head_cross_drive_path_falls_back_to_spa`（Windows-only，
  tmp 盘 + `/D:/x` 构造真实锚点差异）：断言 `handler.path` 被改写为
  `/index.html`、响应 200（`_injected_index`）；替换原
  `test_send_head_cross_drive_path_returns_400` 断言。
- 新增 `test_send_head_cross_drive_static_asset_returns_404`：跨盘符
  `.png` 请求必须 404，不得回退 HTML。
- 测试基建补强：harness `send_response` 兼容 stdlib `send_error` 的
  `(code, message)` 双参调用；补 `client_address` / `requestline`
  （`send_error` 内部需要）。
- `test_web_file_api_errors.py` 19/19；web 通道全量单元测试 **341 passed**；
  `py_compile` 通过。
- 完整 HTTP 栈 E2E（2026-11-30，ThreadingHTTPServer + 生产 handler 配置
  `partial(handler, directory=静态目录)`，真实 socket 请求）：跨盘符
  `/D:/outside`（D: 盘存在）与 `/E:/outside`（E: 盘不存在）均 **200 回退
  index.html**，无连接断开；普通嵌套路由 `/chat/room-1`、根路径、同盘存在
  的静态资源 200 不变；同盘与跨盘符 `.png` 均 404、NUL 400 不变。8/8 通过。
  复现坑：handler 的 `directory` 必须经 `partial` 传参（`__init__` 写入的
  实例属性会遮蔽类属性），漏传时 base_dir 落到进程 CWD、全部 404——属
  脚本配置错误而非修复缺陷。
- 未验证：真实浏览器导航（Cookie/前端路由层，与静态服务行为无关）。

## 防错模式与资料同步

可复用模式：

1. **跨平台路径比较先判锚点**：Windows 上 `os.path.commonpath` 对跨盘符/
   UNC 必抛 `ValueError`，比较前先判 `Path.anchor` 是否一致，把"无法比较"
   归约为明确的业务分支，而不是依赖异常。
2. **SPA 回退的边界**：路由/未知路径回退应用外壳；带静态后缀的请求
   404——静态资源缺失永远不能拿到 200 的 HTML。

无需新增 spec：未变更对外协议；行为差异（400 → 回退）是本线对
issue #3764 期望语义的落实，契约记录于本文。

## 遗留与后续

- **两线语义分叉**：develop（400）与本线（回退）需在同步时显式收敛——
  推荐 develop 侧也采纳回退语义（!6679 可作实现参照）后两线归一。
- !6679（GitHub #5488）仍 Open：若团队决定维持 400 语义，应关闭该 PR 并
  引用本文档与本线实现；若采纳回退语义，可参照本实现。
- POSIX 上"挂载暂时不可用 → 剔除 → 旁路被覆盖"的跨平台分叉点
  （!10678 检视已定案维持）如需平台无关可达性判断，同样应回 develop
  线立项，与本修复无耦合。
