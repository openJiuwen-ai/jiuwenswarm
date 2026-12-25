---
id: D-20261123-1638-gateway-session-e2a
type: D
title: Web 会话管理与 E2A 转发
slug: gateway-session-e2a
path_topic: gateway-session-e2a
status: shipped
stage: archive
legacy_stage: proposals
legacy_status: draft
archived-date: null
author: henry hu
reviewers: []
created: '2026-11-23'
updated: '2026-11-23'
domain: protocol
modules:
- web-gateway
- channel-access
- session-management
module_note: web-gateway 是本仓 Web 会话转发集成契约的首项归属，channel-access 为其职责聚合；session-management 负责 Server 消费侧。跨两条模块父链，以首项完整父链命名，外仓源码绑定不表示在本仓实现。
tags:
- gateway
- session
- e2a
scope: Web session.list/rename/pin 的本仓 E2A 集成契约、Server 消费路径及失败边界；锁定 Gateway 源码已核实，匹配依赖环境与真实联调待验证。
legacy_scope: Web session.list/rename/pin 的本仓 E2A 集成契约、Server 消费路径及失败边界；锁定 Gateway 实现与真实联调待验证。
related: []
files:
- agent-gateway/agent_gateway/channel_manager/web/app_web_handlers.py
- agent-gateway/agent_gateway/routing/e2a_proxy.py
- agent-gateway/agent_gateway/routing/agent_request_timeout.py
- tests/unit_tests/gateway/test_app_web_handlers.py
- pyproject.toml
- uv.lock
- jiuwenswarm/server/front/router.py
- jiuwenswarm/server/control/methods.py
- jiuwenswarm/server/control/session_service.py
- jiuwenswarm/server/control/repositories/session_repository.py
- jiuwenswarm/server/runtime/gateway_adapter/session_adapter.py
- jiuwenswarm/server/agent_ws_server.py
- jiuwenswarm/server/handlers/session.py
- jiuwenswarm/server/runtime/session/session_rename.py
- jiuwenswarm/server/runtime/session/lifecycle.py
- tests/unit_tests/server/test_session_repository.py
lifecycle_history:
- date: '2026-11-23'
  action: archive
  basis: 此日记录文档资产的归档管理操作；原始归档日期未载。
source_path_date: null
source_path_date_note: 依据既有代码和实施资料补录，未发现这份设计的原始日期。
history_note: 本篇为既有专题原稿补整理，保留原 stage/status 作为当时记录。原稿缺少 reviewers、approved-date、archived-date，正式历史审批及验收仍待凭据核实。
---

# Web 会话管理与 E2A 转发

<a id="archive-scope"></a>

## 归档范围与历史边界（2026-11-23）

依据用户本轮继续处理的确认及此前“代码已实现即按交付处理”的口径，本设计按已核实实现范围由 proposals/draft 归档为 archive/shipped。范围包括锁定 Gateway 提交 cff3b1b9c2dd02bf29e0cb331dec12be989bc656 的三个会话 handler、统一代理的参数与错误边界，以及本仓当前 Front/Repository、兼容 Adapter 和 rename handler 的消费职责。

锁定版本的 Git 对象核对与本仓工作区源码核对各有明确版本边界；agent-gateway 当前较新工作区的重连等行为不自动纳入宿主固定版本。真实 Gateway→Server 往返、依赖组合、身份路由、工作区隔离和实际持久化仍待匹配版本的隔离环境验证。源码核对及隔离控制流验证不等于完整协议、认证或真实部署验收，shipped 不消除这些待验证事项。

下方补建时的完整草案、源码缺失历史摘录、章节锚点及所有原管理字段继续保留。其中“本 D 暂留草案”“待本轮正文确认”等描述各次维护当时的状态，当前生命周期以 frontmatter 与本节为准。legacy_stage/legacy_status 保存原阶段和状态，原 scope 与 legacy_scope 不改；archived-date 仅为本次设计资产归档日期，不补造原批准、开工或验收日期。对应 F 的原文件名、稳定 ID、历史原文和验证记录保留，仅修复其本仓设计链接。

## 1. 设计定位与阅读说明

本文补建本仓 Web 会话管理的 Gateway 集成契约，集中说明 session.list、session.rename、session.pin 的转发目标、数据所有权、Server 消费路径与失败边界。唯一直接实施记录为[Gateway 会话 E2A F](../../../feature-impl/F_20261031_1139_gateway-session-e2a.md)，其原时间、实施基线、验证与遗留全部保留。

本稿是 proposals/draft。正文中区分本仓当前源码事实、既有 Gateway 回归断言与锁定外仓实现待核实项；不因建立 D/F 关联就宣告外仓现状或完整部署已验证。本文创建时间不代替原特性实施、批准或验收时间。

## 2. 背景、目标与范围

### 2.1 背景与问题

Gateway 与 AgentServer 分离后，Web 会话管理若在 Server 离线时回退读取 Gateway 本地文件，可能操作与目标 Server 不同的会话数据。历史 F 针对个人版与企业版统一三项会话操作的 E2A 路径；本仓现有回归断言和中英文文档均保留该契约。

### 2.2 目标与关键场景

| 场景 | 本仓要求与边界 |
| --- | --- |
| 两版 Web 查询、重命名与置顶 | Gateway 转发至目标 AgentServer，由该 Server 按当前会话服务访问数据。 |
| Server 成功或业务失败 | 保持请求身份、method、params 和响应语义，不把业务错误改为本地成功。 |
| Server 未就绪、离线、断连或缺少客户端 | 按现有契约返回 SERVICE_UNAVAILABLE，不回退读写 Gateway 本地会话。 |
| 本仓控制面演进 | 保留外部三个 method 的契约，按当前 Front/Repository 与执行侧 handler 分工消费，不将旧 SessionAdapter 路径写成唯一入口。 |

### 2.3 本次范围与非目标

范围仅为上述三个 Web 会话 method 及本仓 Server 的消费边界。会话创建、切换、删除、Team generation、执行取消与 producer/waiter 生命周期由各自现有设计和实现维护；不将“metadata 操作走 Server”推广成“所有会话操作都走同一控制服务”。

不改变 Gateway 外仓实现，不建立跨仓 F/D 归属，不把旧单测通过视为当前锁定依赖的集成验收。

## 3. 设计约束、假设与待决问题

[MODULES.yaml](../../../architecture/MODULES.yaml)登记 web-gateway 为 channel-access 下的逻辑能力，表示本仓覆盖的 Web 会话路由与集成职责；session-management 负责 Server 会话查询和状态消费。逻辑模块不等于本仓拥有独立依赖中的全部实现。当前未找到这项契约的独立架构正文，采用登记模块、以下源码、测试与现有产品文档作为替代依据，不新增架构导航或 P。

[pyproject.toml](../../../../../pyproject.toml)与[uv.lock](../../../../../uv.lock)均锁定 agent-gateway 提交 cff3b1b9c2dd02bf29e0cb331dec12be989bc656。该提交的 handler 与代理源码现已通过独立仓 Git 对象读取核实；部署中是否加载同一版本及真实往返仍需验证。补建时的源码缺失说明保留在 §9 的历史摘录中。

### 3.1 锁定源码核对与版本边界

本轮已在用户提供的 agent-gateway 仓取得上述固定提交的 Git 对象，直接通过 git show 读取，未切换其工作区。当前工作区 HEAD 为 a70a958ac4759e3815d4e9186a0e2195a25440c2，与锁定版本不同；本节判断仅依据固定提交，不将较新分支行为混入本契约。

- [锁定 handler 源码](https://gitcode.com/openJiuwen/agent-gateway/blob/cff3b1b9c2dd02bf29e0cb331dec12be989bc656/agent_gateway/channel_manager/web/app_web_handlers.py)的 _session_list、_session_rename、_session_pin 均解析当前 agent_client，携带原方法、会话上下文和用户身份调用 proxy_unary_request；函数体内没有本地会话数据访问或企业版回退分支。
- [锁定代理源码](https://gitcode.com/openJiuwen/agent-gateway/blob/cff3b1b9c2dd02bf29e0cb331dec12be989bc656/agent_gateway/routing/e2a_proxy.py)负责可用性判断、参数副本、非流式 envelope 构造、请求等待及响应回写。参数中的重复身份、失败 payload 与超时有明确例外，见 §5.1、§5.3。
- [锁定等待策略](https://gitcode.com/openJiuwen/agent-gateway/blob/cff3b1b9c2dd02bf29e0cb331dec12be989bc656/agent_gateway/routing/agent_request_timeout.py)对 Web 请求不套用 TUI 的 unary 等待上限；未显式传 timeout_seconds 时沿用客户端等待行为。

源码核对解决了固定版本控制流的证据缺口，不证明协议包组合、真实连接、认证、用户工作区隔离和实际持久化已经联调。当前文档校验环境缺少 Gateway 与锁定协议依赖，尚未找到可直接用于本次联调的本机服务实例；本 D 暂留草案以待本轮正文校准确认。按用户此前“代码已实现即按交付处理”的口径，源码已核实范围可独立判断是否归档；真实联调与部署环境另列待验证，不据其缺失将代码范围判为未实现。

## 4. 总体方案与设计取舍

### 4.1 方案概览

~~~mermaid
flowchart LR
    A[Web 三项会话操作] --> B[Gateway E2A 薄代理契约]
    B --> C[目标 AgentServer]
    C --> D[list 与 pin 的控制服务及 Repository]
    C --> E[rename 的执行侧 handler]
    D --> F[Server 会话元数据]
    E --> F
    B --> G[成功或错误响应返回 Web]
~~~

Gateway 薄代理节点现由 §3.1 的锁定源码佐证；Server 分支按当前本仓主路径区分，兼容 Adapter 另见 §5.2。响应由目标 Server 返回后经代理回写 Web，图示不表示 Gateway 自行产生会话业务结果。补建时尚未读取外仓源码的说明保留在 §9。

### 4.2 关键决策

- 数据访问归目标 Server：避免 Gateway 与 Server 各维护一套权威会话文件；代价是离线时不再提供这三项本地会话管理能力。
- 保持 method 和请求上下文：E2A 转发沿用 channel、user_id、session_id 与 params；不能通过猜测本地目录代替目标服务。
- 控制面与执行面分工：list/pin 可由现有控制服务处理，rename 保留现有执行侧入口；该内部差异不改变对 Gateway 的三个方法契约。
- 失败不触发本地管理：业务失败透传既有错误，断连和不可用按代理契约处理；不新增自动重试或离线补偿队列。

### 4.3 替代方案与排除理由

历史 F 已说明“可选兼容模块保留本地管理”被统一 E2A 路径替代。本文沿用该历史决定，不补造新的方案评审；外仓固定版本是否完整实现这一取舍仍须按 §3 核对。

## 5. 详细设计

### 5.1 身份、方法与数据所有权

本仓 Gateway 测试要求转发 envelope 保留 method、channel=web、user_id、session_id、params，并使用非流式请求。params 内目标 session_id 与外层上下文 session_id 均按已有协议传递，不由本设计擅自合并或重写。

锁定代理复制 params 后，外层 user_id 非空时会删除参数中同名的 user_id，以 envelope.user_id 承载该身份；外层为空时保留原参数字段，envelope.user_id 为 None。这是参数原样转发要求的明确例外，不改变其他业务参数，也不证明参数内身份已获授权。三个会话 handler 没有额外提供 extra_params 或 drop_params；会话目标仍由 Server 按原协议解析。

Server 使用自身注入的工作区和现有会话元数据门面。当前 Front 控制路径在 bind_control_tenant 下执行；这说明租户上下文的接线位置，不单凭 user_id 字段存在宣称所有认证与授权场景均已验证。

### 5.2 本仓当前消费路径

| 路径与准确入口 | 已核实职责与边界 |
| --- | --- |
| [控制方法集合](../../../../../jiuwenswarm/server/control/methods.py)与[MethodRouter](../../../../../jiuwenswarm/server/front/router.py) | CONTROL_SESSION_METHODS 包含 list/pin，不含 rename；Front 将这些控制请求交给 Session Control Service。 |
| [Session Control Service](../../../../../jiuwenswarm/server/control/session_service.py)与[Session Repository](../../../../../jiuwenswarm/server/control/repositories/session_repository.py) | Service 复用 Repository 的 handle_session_request；handle_list 查询元数据并按 Web 输出 to_session_info 投影，handle_pin 校验参数并调用 set_session_pinned。 |
| [AgentWebSocketServer](../../../../../jiuwenswarm/server/agent_ws_server.py)与[session handler](../../../../../jiuwenswarm/server/handlers/session.py) | 在线兼容分派对 SESSION_RENAME 保留原 handler；handle_session_rename 调用 apply_session_rename，由 Server 处理会话元数据。 |
| [SessionAdapter](../../../../../jiuwenswarm/server/runtime/gateway_adapter/session_adapter.py) | 兼容入口对 list/pin 等委托同一 Session Repository；虽有 rename 实现，在线 AgentServer 的 legacy 方法排除集合会跳过该适配器。不能据其方法定义推断所有 rename 请求都经 Adapter。 |

源码中个别旧注释仍提及 Gateway 本地回退；本设计按实际分派与调用代码判断职责，不将旧注释作为当前 Gateway 回退存在的证据，也不在本轮修改业务源码。

### 5.3 返回与异常边界

list 的 Web 路径对 Server 元数据进行投影，保留分页参数和结果；pin 校验目标 session_id 和布尔 pinned，缺少会话返回既有 NOT_FOUND。rename 沿现有 apply_session_rename 处理查询、设置或清除语义，不由 Gateway 另实现重命名。

Server 业务失败与传输不可用是不同结果：现有 Gateway 回归断言要求保留 Server 的 NOT_FOUND 示例错误，断连按 SERVICE_UNAVAILABLE 返回。不能概括为“所有失败都返回 SERVICE_UNAVAILABLE”。不承诺断连时已经发出的写请求绝无副作用，也不新增自动重试、幂等事务或最终一致补偿。

锁定代理的可用性规则为：客户端缺失或 server_ready 显式为 False 时立即返回 SERVICE_UNAVAILABLE；未提供该属性的兼容客户端默认仍可调用。较新工作区中的请求触发重连逻辑不属于该固定提交，不用它解释锁定版本。

代理捕获 AgentRequestTimeoutError 时返回独立的 AGENT_SERVER_TIMEOUT；其他请求异常走 SERVICE_UNAVAILABLE。三个 Web handler 未显式传入等待时限，锁定等待策略对 Web 返回 None、沿用客户端行为，不能套用 TUI 的默认值或上限，也不能把所有 TimeoutError 都等同于已转换的 AgentRequestTimeoutError。

成功响应返回业务 payload；失败响应提取 error 与 code，缺省 code 为 BAD_REQUEST。这三个 handler 沿用 preserve_error_payload=False，不保证失败 payload 中的其他结构化字段整体透传。上述规则描述代理返回语义，不证明超时前的写操作没有提交。

本轮复核补充：上述业务错误示例只说明代理应保留 Server 响应。[apply_session_rename](../../../../../jiuwenswarm/server/runtime/session/session_rename.py) 的实际目标优先取 params.session_id，缺省才取连接上下文；title 为 None 时查询，元数据不存在也可成功返回空标题；title 非 None 且元数据不存在时，设置分支会尝试初始化元数据，再按去除首尾空白且截取至 200 字符的标题设置或清除。该 helper 并非以“缺少元数据一律 NOT_FOUND”为规则，是否可初始化及写入仍受既有存储路径和生命周期约束。

pin 在 handle_pin 前由 Repository 的 handle_session_request 调用 [lifecycle.guard](../../../../../jiuwenswarm/server/runtime/session/lifecycle.py)，可能返回 OPERATION_IN_PROGRESS、SESSION_ARCHIVED 或 NOT_FOUND；通过该准入后，参数错误、目标元数据缺失和存储异常仍分别按 BAD_REQUEST、NOT_FOUND、INTERNAL_ERROR 处理。不能把这些业务状态都归为代理不可用，也不能把 pin 的缺失处理外推到 rename。

现有 Gateway 错误透传用例为三个方法统一注入 NOT_FOUND，证明的是代理没有改写替身给出的错误；它不验证真实 rename helper 的缺失元数据语义。Server 消费路径与代理边界应分别核对，历史 F 的通过记录仍按原环境解释。

### 5.4 不可用、回退与恢复

本仓测试以 legacy、remote、缺失客户端和两种版本配置检查不可用分支，并以拒绝本地访问的替身约束禁止回退。该断言范围限于三项 Web 会话操作，不能推广到任意渠道、离线维护工具或所有本仓会话入口。

服务恢复后由调用方按既有协议再次发起请求。本设计不规定恢复位置或补发队列，不与 Team 执行生命周期、冷恢复或任务完成信号混为一谈。

## 6. 影响面与实施设计

### 6.1 实施单元与必要依赖

三项 Web 操作共享同一代理与数据所有权决定，现有 Gateway F 作为唯一直接实施记录，不按 method 另拆 F。Server 的控制服务演进是当前契约的消费依据，不将历史 F 追溯改写为这些后续内部重构的实施记录。

具体 Gateway handler 位于独立 agent-gateway 依赖，源码读取与版本核对继续作为前提。F 的本仓逻辑模块归属与外仓 files 历史绑定均保留，不恢复外仓 F/D 关联。

### 6.2 文档同步

D 与 Gateway F 正文互链，F.designs 唯一指向本仓 D。当前产品说明入口为[中文项目与会话管理](../../../../../docs/zh/%E9%A1%B9%E7%9B%AE%E4%B8%8E%E4%BC%9A%E8%AF%9D%E7%AE%A1%E7%90%86.md)及[英文项目与会话管理](../../../../../docs/en/Project-Session-Management.md)，其三项操作统一 Server 的契约继续沿用；本轮不改这些文档或其他 F 的归属。

本设计没有对应的既有专项计划主条目，不新增 P、不补造 plan 字段。

## 7. 兼容与迁移

保留 F 的原稳定 ID、文件名、历史时间、原文、旧锚点、作者及全部验证记录。原 design_note 的“无独立设计编号”仅描述当时状态，正文增加当前 D 入口予以区分。本文不是旧 D 的替代或路径迁移，不新增迁移映射。

## 8. 验证设计与通过条件

以下均为验证入口与预期，不是本次业务测试通过记录。历史 31 passed 及更早的依赖失败继续按原 F 的时间、环境和版本解释。

| 场景 | 入口与预期 |
| --- | --- |
| 锁定 Gateway 实现核对 | 固定提交的三个 handler、代理和等待策略已按 §3.1 核对；实际环境还须确认装载版本一致，并验证请求与响应。升级依赖时重新核对相同入口。 |
| 正常转发与请求身份 | [Gateway 回归测试](../../../../../tests/unit_tests/gateway/test_app_web_handlers.py)中的 session_list_forwards 与 session_management_forwards_to_server：保留完整方法、身份、参数及响应。 |
| 离线、无客户端 | 同文件 session_management_unavailable_without_server：两版、三方法和各客户端情况返回不可用，禁止访问本地会话数据。 |
| 业务失败与断连 | 同文件 enterprise_session_management_preserves_e2a_failures：保留 Server 业务错误与断连语义，不误报本地成功。 |
| Server 消费与真实往返 | 按 §5.2 的当前分派入口观察 list/pin/rename；真实 Gateway 与 Server 往返、工作区隔离及实际持久化结果仍需环境验证。 |
| Server 参数与缺失元数据边界 | [Repository 测试](../../../../../tests/unit_tests/server/test_session_repository.py)可验证 Web 列表投影；真实 rename 的查询、设置、清除及 pin 生命周期错误需结合上述 helper 和实际 Server 验证，不能由 Gateway 的业务错误替身用例代替。 |
| 文档收尾 | sync_documents.py --check 检查唯一本仓 D 归属、正文双链、引用、锚点及索引。 |

## 9. 设计风险与已知限制

固定版本源码缺口已解决。当前剩余事项是准备匹配宿主锁定版本的 Gateway/协议/Server 环境，并使用隔离会话数据验证真实往返、身份路由、错误和持久化结果。本仓现有测试和隔离控制流验证使用替身，不能代替这些集成条件。当前草案待本轮正文确认；后续按代码已实现范围归档时，仍须保留真实部署待验证事项，不把 shipped 解释为联调或平台验收通过。

<details>
<summary>补建时的源码缺失及风险说明（完整历史摘录）</summary>

~~~~markdown
[pyproject.toml](../../../../../pyproject.toml)与[uv.lock](../../../../../uv.lock)均锁定 agent-gateway 提交 cff3b1b9c2dd02bf29e0cb331dec12be989bc656。当前环境没有该独立仓检出或对应缓存；原始文件与 API 读取未取得可解析源码。因此“三个 Gateway handler 在该固定版本中的具体实现”仍是待核实依赖，不能以本仓测试的导入与断言替代。后续需要在该固定版本核对 handler、proxy_unary_request 及其错误转换路径，再按实际环境验证。

Gateway 薄代理节点表达本仓依赖契约及现有回归断言，不代表本次已读取锁定外仓源码。图中两个 Server 分支按当前本仓主路径区分，兼容 Adapter 另见 §5.2。

| 锁定 Gateway 实现核对 | 在 §3 指定提交读取三个 handler 和代理：确认两版均转发、无三项本地会话回退及准确错误转换。目前待核实。 |

本仓测试使用代理客户端或传输替身，不能代替真实网络、固定依赖版本和部署隔离验证。固定外仓源码尚未读取是明确的证据缺口，当前设计保留草案，不按完整依赖已交付归档。建立关联只解决文档设计归属，不消除这些待核实事项。
~~~~

</details>

## 10. 按日期记录的评审与设计修订

本稿按用户继续补建本仓设计关联的指令创建，尚无本稿独立正文确认或完整链路验收。reviewers 留空，不填造批准、验收或历史开工日期。

## 11. 参考与交接

- 唯一直接实施：[Gateway 会话 E2A F](../../../feature-impl/F_20261031_1139_gateway-session-e2a.md)。
- 当前实现边界见 §5.2；锁定外仓源码与真实往返的核实条件见 §3、§8。
- 本轮仅补建 D 与关联，不安装依赖、不恢复或修改测试、不改业务代码。后续复核本稿正文及外仓版本后，再决定生命周期。
