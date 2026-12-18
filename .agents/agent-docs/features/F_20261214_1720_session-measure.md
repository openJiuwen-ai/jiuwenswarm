---
id: F_20261214_1720_session-measure
title: session.measure / ops.session.measure 会话用量变化通知
type: F
author: 刘瑜
author_email: liuyu524@huawei.com
modules:
  - extension-runtime
files:
  - jiuwenswarm/extensions_v2/event_types/session_measure.py
  - jiuwenswarm/extensions_v2/event_handlers/session_measure.py
  - jiuwenswarm/extensions_v2/handler_ops/session_ops.py
  - jiuwenswarm/extensions_v2/session_measure/service.py
  - jiuwenswarm/extensions_v2/assembly.py
  - jiuwenswarm/extensions_v2/bootstrap.py
  - jiuwenswarm/extensions_v2/event_types/context_usage.py
  - examples/extensions_v2/session_measure/
  - tests/unit_tests/extensions_v2/test_session_measure.py
  - tests/unit_tests/extensions_v2/test_session_usage_ops.py
  - tests/unit_tests/extensions_v2/management/test_local_cli.py
  - tests/unit_tests/extensions_v2/test_session_authorize.py
  - tests/unit_tests/extensions_v2/test_session_start.py
designs: []
design_note: 沿用会话用量读取和 EventBus 的现有设计，增加快照变化通知与无参检查，保留旧事件。
---

# session.measure / ops.session.measure 特性说明

| 项 | 值 |
| --- | --- |
| 日期 | 2026-12-14 |
| 范围 | AgentServer 只读变化通知 Event＋无参异步检查 Ops |
| 主责规约 | [S_26_session-measure](../specs/jiuwenswarm/extensions_v2/S_26_session-measure.md) |
| 参考写法 | [session.append 特性文档](../../../jiuwenswarm/extensions_v2/docs/features/F_16_session-append.md) |
| 对比基线 | develop `ff6c13e7b6` |
| 进度与验证 | 见第 8 节 |

## 1. 范围、状态与依据

会话用量快照提交后，平台通过 `session.measure` 通知上下文占用或轮次统计变化。读取 `ops.session.usage()` 和 `ops.session.turns()` 不会触发该通知。插件也可用无参的 `await ops.session.measure()` 主动检查本次绑定会话，平台负责读取实际数据。

沿用普通 Deep 和 Team leader 的用量采集、主历史读取、轮次去重、Registry 和 Core EventBus。保留 `context.usage.updated`，现有 Token Weather 插件可继续订阅。新插件若只关心变化，订阅 `session.measure` 即可，避免同一轮按两个事件重复处理。

字段参考 [Claude Code Mods 类型定义](https://github.com/anthropics/claude-code/blob/bf2323b3021c9d3db7a31e1e7d61068c3f704497/mods/types/claude-code.d.ts#L8828-L8860)。

## 2. 能力说明与 Claude 对照

| 项 | 本次行为 | 对齐 / 本地差异 |
| --- | --- | --- |
| 自动入口 | 已有 USER 或 BUILTIN 订阅时，平台接受 Deep 或 Team leader 用量快照后检查变化 | 无订阅时跳过测量，避免为统计轮数扫描主历史 |
| 窗口与变化项 | 用顶层 `context_tokens`、`context_window_tokens`、`usage_percent` 表示窗口，`changed` 列出变化项 | 窗口变化仍标记为 `context`。平台没有可靠的额度和费用来源，因此不发布这两项 |
| Ops 输入 | 无参，读取绑定会话平台数据 | 按用户确认适配；Claude 的 EventCalls.measure(input) 接受完整测量输入 |
| turns | 已提交原生用户轮数；可在 changed 中出现 turns | 本平台增加，不能把模型调用次数填入该字段 |
| 结果 | changed 列表；通知回显、无变化检查为空列表 | 不返回整个用量对象，不支持 deny/skip |
| 去重 | 同一租户、会话目录和会话 ID 共用上次读数 | 自动发布与显式检查不会因渠道或用户字段缺失而重复通知 |
| 缺失窗口 | 三个顶层窗口字段各自保留可用读数，缺失项为 `null` | 读数为 0 表示确实测得零值 |
| 查询 | usage/turns 查询只读、不进入通知服务 | 避免“为了展示查询一次，又触发新的通知”循环 |

“提交”指服务保存本次比较结果再调用插件。这个步骤只更新内存，不会向 `history.jsonl` 追加消息。上下文窗口取自当前观测或已有历史，轮次取自已提交的主历史，两次读取不构成跨数据源事务。

## 3. 事件契约

### 3.1 触发点与完整调用链

```text
Worker 启动
  → assembly._build_assembly 创建 SessionMeasurementService
  → bootstrap.register_event_types 分别登记 context.usage.updated 和 session.measure 及各自的 CORE
  → bootstrap.register_handlers 调用 register_session_ops
  → ops.build 时向 Builder 登记 session.measure → 服务的 measure 方法
  → Registry 激活插件，插件可订阅 session.measure

自动入口
  → Deep Adapter 或 Team leader 汇总用量
  → notify_context_usage 接收 ContextUsageUpdate，构造绑定会话的 SessionContext
      ├─ 逐请求通知 → _dispatch → bus.trigger(Event("context.usage.updated", update), context)
      │    → 匹配的 USER / BUILTIN → context_usage_core 校验类型，返回 accepted 和 request_id
      └─ 快照有效时 → SessionMeasurementService.publish(context, update)
           ├─ 没有 session.measure 订阅 → 返回，不创建任务
           └─ 已有 USER 或 BUILTIN 订阅 → 按会话排队，连续等待的自动上报保留最新一份
                → _notify → _measure

显式入口
  → 例如用户执行示例命令 /session_measure
  → server.run_command 的 USER Handler 获得绑定当前会话的 Ops
  → await ops.session.measure()
  → service.measure 检查当前插件调用和会话绑定，按会话排队后进入 _measure

两个入口共用 _measure
  → 等待同一会话的上一项完成，包含它的整条 Handler 链
  → read_measurement 读取默认 usage 视图和已提交 turns
  → 由租户、会话目录、会话 ID 找到比较记录
  → _effective_window 合并原生读数和查询窗口，_changed 比较本次和上次读数
      ├─ 无变化 → 不派发，显式调用得到 {"changed": []}
      └─ 有变化 → 保存变化项，_notification_input 复用比较时的窗口，自动通知额外附带本轮请求明细
          → bus.trigger(Event("session.measure", input), 当前 SessionContext)
          → 匹配的 USER Handler 观察变化，调用 next_handler(event)
          → 其余 USER → 已订阅的 BUILTIN → session_measure_core
          → CORE 回显 changed，沿原链返回
  → 显式调用收到平台计算的 changed，示例命令另外查询 usage、turns
```

自动入口可能缺少渠道或用户字段。例如同一会话先自动发布 120/1000、1 轮，再从 Web 执行命令。即使第二次带上了 `channel_id` 和 `user_id`，数值未变，仍返回 `{"changed":[]}`。比较记录只保留公开读数，每次通知使用该次入口的上下文。

### 3.2 两个事件如何选择

| 插件需求 | 订阅事件 | Handler 读取示例 |
| --- | --- | --- |
| 记录每次请求的输入、输出、缓存命中和模型 | `context.usage.updated` | `event.event_input.request_id`、`event.event_input.input_tokens`、`event.event_input.cache_tokens`。原有 `ContextUsageUpdate` 保持属性访问 |
| 在会话用量变化时查看本次请求消耗 | `session.measure` | 自动通知可用 `event.event_input.get('request_id')` 关联外层请求，用 `event.event_input.get('input_tokens')` 读取输入消耗。只统计变化时收到的请求会漏掉读数相同的请求 |
| 刷新上下文进度条或显示已提交轮数 | `session.measure` | `event.event_input["changed"]`、`event.event_input["usage_percent"]`、`event.event_input.get("turns")` |

两条事件在同一入口独立调度，不依赖另一条事件的 Handler 或返回值。逐请求以原有 Adapter 实际上报为准。一次请求可能包含多次模型调用，Team 继续汇总已配对的主 Agent 用量。缓存命中率允许为空。查询、执行 `ops.session.measure()` 都不会补发逐请求通知。

以下示例保留同一个会话的比较记录。每行代表一次符合原有发布条件的请求，窗口容量均为 1000。

| 请求 | 本次输入 Token | 窗口占用 | 已提交轮数 | context.usage.updated | session.measure 的 changed |
| --- | ---: | ---: | ---: | --- | --- |
| r0 | 320 | 120 | 1 | 收到 r0 | `["context", "turns"]` |
| r1 | 320 | 120 | 1 | 收到 r1 | 无通知 |
| r2 | 640 | 120 | 1 | 收到 r2 | 无通知 |
| r3 | 920 | 240 | 1 | 收到 r3 | `["context"]` |
| r4 | 920 | 240 | 2 | 收到 r4 | `["turns"]` |

### 3.3 session.measure 输入字段

平台按 `SessionMeasureInput` 提供只读字段。插件通过 `event.event_input["context_tokens"]` 直接读数。Python 的 `changed` 是元组，以下 JSON 示例中显示为数组。

```json
{
  "session_id": "s1",
  "request_id": "r1",
  "input_tokens": 320,
  "output_tokens": 40,
  "total_tokens": 360,
  "cache_tokens": 80,
  "cache_hit_rate": "25.0%",
  "context_tokens": 120,
  "context_window_tokens": 1000,
  "usage_percent": 12.04,
  "model": "main",
  "turns": 2,
  "changed": ["context", "turns"]
}
```

这是一次自动通知。这次请求累计输入 320 个 Token，其中 80 个命中缓存，命中率为 25.0%。最后一次观测的上下文占用为 120/1000。一次请求可能包含多次模型调用，窗口占用和累计输入可以不同。turns=2 表示主历史里已有两轮用户输入。

原生通知保留旧事件的十个同名字段。其中窗口容量和占用百分数由两个入口共用，见下方共用字段表。下列八个字段仅在 Deep 或 Team 主 Agent 自动通知时提供。显式检查省略这八项，插件可用 `if "request_id" in data` 判断是否有本次请求明细。

| 输入字段 | 类型 | 代表什么、如何使用 | 取值来源与示例 |
| --- | --- | --- | --- |
| session_id | str | 标识当前会话，可用于区分多个插件面板 | 宿主绑定值，如 s1，与 ops.session_context.session_id 相同 |
| request_id | str | 定位产生这次通知的外层请求，用于关联一次对话输入 | 如 r1，Team 使用整轮 ID，不能填最后一次模型调用 ID |
| input_tokens | number 或 null | 本次请求累计输入，含命中缓存的部分 | 如 320，不能把 cache_tokens 再加一次 |
| output_tokens | number 或 null | 本次请求累计输出 | 如 40，表示模型生成的 Token 数 |
| total_tokens | number 或 null | 汇总中报告的 Token 总量 | 如 360，按提供方读数展示，缺失时不由插件推算 |
| cache_tokens | number 或 null | 输入中命中缓存的 Token 数 | 如 80。输入为正且汇总报告零命中时为 0，缺少读数时为 null |
| cache_hit_rate | str 或 null | 用于显示输入缓存命中率 | 80 ÷ 320 得到 "25.0%"，输入为零或缺少读数时为 null |
| model | str 或 null | 产生本次观测的模型显示名 | Deep 取用量汇总，Team 取最后一次配对的主 Agent 模型，没有模型配置或凭据对象 |

下面的字段由两个入口共用。通知中的窗口指标都在顶层，独立查询 `ops.session.usage()` 仍返回 `context.tokens`、`context.window` 和 `context.percent`。平台在整理通知之前比较用量快照，两个入口的显示精度差异不会触发额外通知。

| 输入字段 | 类型 / 默认 / 必有 | 代表什么意思与作用 | 填写什么、谁填写、例子 | 用户能否改 |
| --- | --- | --- | --- | --- |
| context_tokens | 必有，非负 number 或 null | 当前窗口已占用的输入 Token 数，包含命中缓存的输入。与本次请求累计的 input_tokens 分开统计 | 如 120。平台读取权威窗口观测，实际为零时返回 0，只有估算或缺少观测时返回 null | 只读 |
| context_window_tokens | 必有，number 或 null | 当前上下文窗口总容量，单位为 Token | 例如 1000。优先使用原生入口的容量，缺失时从用量快照读取，未知时为 null | 只读 |
| usage_percent | 必有，number 或 null | 上下文占用百分数，12.04 表示 12.04%，直接加 % 显示 | 优先保留原生读数的精度和零值。缺失时使用同一容量下的快照整数百分数，例如 12。没有匹配的读数时为 null | 只读 |
| turns | 可选整数>=0 | 当前保留主历史去重后的原生用户输入轮数；供“已聊几轮”展示 | 平台复用 read_session_turns；两条不同 request_id 的 user 输入为2；未知会话省略，空历史为0 | 只读 |
| changed | 非空字符串数组；必有 | 本次哪些统计单元变化；提示插件只刷新需要的部分 | 只取 context 和 turns，有序且不重复。例如 ["turns"] 只表示轮数变化 | 只读 |

插件从 `ops.session_context.session_id` 读取绑定会话 ID。显式检查没有目标 ID 参数。`changed` 中的 `"context"` 表示窗口指标发生变化，插件用 `event.event_input["context_tokens"]` 读取当前占用量。

插件显式调用 `await ops.session.measure()` 时，宿主只检查当前会话。若首次测得同一组窗口读数和轮次，事件输入如下。若之前已经自动通知过且读数未变，Ops 返回 `{"changed":[]}`，没有新事件。

```json
{
  "context_tokens": 120,
  "context_window_tokens": 1000,
  "usage_percent": 12,
  "turns": 2,
  "changed": ["context", "turns"]
}
```

### 3.4 输出字段与消费方式

```json
{"changed": ["context", "turns"]}
```

| 输出字段 | 类型 / 出现条件 | 含义与作用 | 谁填写、如何消费、例子 | 用户能否改 |
| --- | --- | --- | --- | --- |
| changed | 字符串数组，必有 | 本次有变化的统计项 | CORE 和 Ops 各自返回独立的 Python 列表。用 `if result["changed"]` 判断本次是否有通知 | 插件的返回值不会改变宿主记录和 Ops 回执 |
| changed=[] | 仅显式 Ops 无变化/无有效读数时 | 没有派发新的通知；不能解释为会话不存在、使用量0或通知消费成功 | 调用 measure 后收到 [] 可继续读取 usage；Event 从不以空 changed 派发 | 平台决定 |

无 value、deny、accepted、session_id、snapshot_id 或新的状态码字段。需要数值时读取 Event 输入，或另外调用 usage/turns。返回成功不意味着前端已渲染；本功能只完成内部通知与返回值。

### 3.5 Handler 各层职责

| 层 | 默认实现 | 插件可以做什么 |
| --- | --- | --- |
| USER | 未安装订阅包时没有该层回调 | 日志、占用阈值告警、更新自己的缓存；调用 usage(breakdown="summary") 看分类；原样 next |
| BUILTIN | ops.build 上登记 measure 方法；session.measure 无默认业务 BUILTIN | 宿主可注册只读附加处理；普通包不能注册 CORE |
| CORE | 直接回显本次通知的 changed | 不交给插件替换，不负责计费、不触发 Agent |

USER 不能修改占用或轮次来改变平台统计，不能通过伪造结果回滚已经接受的观测。自己的通知处理失败由已有 Core 规则隔离；不要把 measure 当成允许/拒绝请求的控制事件。

## 4. Ops 使用与具体函数

```python
# 当前外层 Handler 已经由平台绑定 SessionContext。
receipt = await ops.session.measure()  # 不接受参数；检查已有真实观测
usage = await ops.session.usage()      # 只读查询，不触发新通知
turns = await ops.session.turns()      # 只读查询已提交原生用户轮数
```

普通函数可在本次 Handler 调用内接收并使用 ops。通知 Handler 需要更多数据时可直接查询 usage 或 turns，无需再次调用 measure。

平台读取入口（完整实现见 `session_measure/service.py`）：

```python
from jiuwenswarm.server.runtime.session.query_views import read_session_query


async def read_measurement(context):
    usage = await read_session_query("session.usage", {}, context)
    turns = await read_session_query("session.turns", {}, context)
    view = {"context": usage["context"]}
    if turns is not None:
        view["turns"] = turns
    return view
```

这里直接调用平台已有默认函数，没有触发 usage/turns 查询事件，所以 USER 对查询结果的展示改写不会变成平台测量事实。显式 measure 自己会在变化后触发 session.measure，不需要用户手动 bus.trigger。

## 5. 查询结果如何获得与复用范围

| 数值 | 来源 / 已有方法 | 本次新增部分 |
| --- | --- | --- |
| 主窗口容量/占用 | 已有 build_usage_snapshot 过滤普通主窗口/Team leader；query_views 的 usage 投影 | 接受后比较、冻结与派发通知；不新写 token 计算算法 |
| 没有绑定用量快照 | 已有 read_session_usage 读取已提交主历史 context.usage/chat.usage_summary | 复用读取兜底，不按 session_id 创建 Agent |
| 原生用户轮数 | 已有 read_session_turns；历史写边界后按 request_id/原记录键去重 | 只增加 turns 通知字段及差值检测 |
| 本次请求明细 | `ContextUsageUpdate` 提供外层请求 ID、模型和原生窗口，`build_usage_snapshot` 的 `turn` 提供请求计数 | 在确定有变化后才整理本次请求明细，不写入比较记录。缓存命中率由有效的缓存和输入计数计算 |
| 目标会话 | 平台事件提供 SessionContext，Core EventBus 创建当前 Handler 的 Ops | 不新增 session.context Event，不由插件采集宿主身份 |

AgentServer 通过公开的 Handler 注册和注销接口跟踪 `session.measure` 订阅。最后一个订阅移除后，后续原生快照跳过自动测量，旧事件照常派发。插件在其他 Handler 中显式调用 Ops 仍会检查用量。

即使主窗口明细缺失，Adapter 提供的比例从 12% 增至 24% 也会触发 `context`。此时通知中的 `usage_percent` 为 24，未知的 `context_tokens` 为 `null`。相同读数再次到达且轮数不变时不重复通知。

## 6. 异常与生命周期

无效插件调用报 `UNBOUND_INVOCATION`，缺少绑定会话报 `MISSING_SESSION_CONTEXT`，传入额外参数报 `TypeError`。自动任务在通知失败时记录会话 ID 和异常堆栈，原会话照常完成。显式调用由调用方等待并接收异常。通知失败不回滚已接受的读数。

每个 Worker 最多保留 256 份会话比较记录。平台从读取前开始按会话排队，直到 Handler 返回才允许下一项读取，避免较慢的旧读数覆盖新读数。事件链限时 5 秒。处理失败或取消会让出执行位置，队列排空即释放。关闭宿主时先停止自动通知任务，再卸载插件。完整语义见 [S_26](../specs/jiuwenswarm/extensions_v2/S_26_session-measure.md)。

例如，会话 A 的插件正在处理 12%，期间同一会话连续上报 24% 和 36%。平台等 12% 处理完成后，只对 36% 再检查一次。若最终读数回到 12% 且轮数未变，则不重复通知。会话 B 可以同时处理自己的用量变化。`context.usage.updated` 仍独立逐请求派发。

显式调用 `ops.session.measure()` 保留自己的排队位置和回执，前后的自动更新分别处理。在当前通知 Handler 内直接再次检查同一会话，返回 `{"changed": []}`。读取明细可直接使用 `ops.session.usage()`。

## 7. 可安装示例与验证办法

示例目录：[examples/extensions_v2/session_measure](../../../examples/extensions_v2/session_measure/)。将目录内 manifest.json、extension.py、README.md、README_EN.md 打包在 ZIP 根，使用现有扩展安装入口安装，激活后在已有会话发送 `/session_measure`。

示例订阅两条事件：session.measure 把只读数据记录到日志及有界诊断缓冲；server.run_command 匹配 session_measure，调用 measure，再查询 usage/turns，把当前会话身份、回执和已收到通知作为命令文本返回。没有新增 UI、ui.render 或传密钥。

验证场景：会话有两轮真实用户输入且平台有120/1000的占用观测；首次命令可返回 context/turns 变化（若自动通知已先到则 changed=[]）；再发送一次同命令，数据不变不新增通知。继续真实对话，下一次平台可接受用量发布会按变化触发新通知。在 measure Handler 中再查询 usage，只取明细，不导致测量循环。

## 8. 实施决策、验证与限制

2026-12-17 同步 develop，沿用其装配重试、标签、request.method 和会话身份传递。将 measure 登记并入 [session_ops.py](../../../jiuwenswarm/extensions_v2/handler_ops/session_ops.py)，由 [service.py](../../../jiuwenswarm/extensions_v2/session_measure/service.py) 直接调用 EventBus。删除原先的私有调用帧、重复字段校验、等待队列和回执校验。宿主在通知前记录比较结果，插件返回值无法改写该结果。

[最小功能测试](../../../tests/unit_tests/extensions_v2/test_session_measure.py) 使用已有用量测试的会话目录与 Registry，实际安装示例 ZIP。复现时在使用仓库固定依赖的环境中执行以下命令。

```bash
python -m pytest -o addopts= --asyncio-mode=auto tests/unit_tests/extensions_v2/test_session_measure.py tests/unit_tests/extensions_v2/management/test_local_cli.py::test_host_shutdown_drains_cli_requests_before_releasing_manager
```

| 场景 | 核对结果 |
| --- | --- |
| 插件主动调用 `ops.session.measure()` | 无读数时返回空列表。查询不会消耗首次通知。首次测量报告 context 和 turns，重复测量返回空列表，之后只报告有变化的字段。 |
| 原生快照提交后订阅 `session.measure` | 两次请求的输入消耗不同，窗口占用和轮次相同。插件只收到第一次请求的 13 个顶层字段，随后通过命令检查同一会话，返回空变化列表。 |
| 两条异步通知 | 用量查询测试按事件名读取 `context.usage.updated` 的回执，避免把后完成的 `session.measure` 回执当成查询结果。 |
| CLI 关闭 | 原测试替身遗漏 measurement 导致 AttributeError。补齐替身后，验证正在执行的请求先完成，测量服务只关闭一次。 |

2026-12-17 的历史验证在 Windows、Python 3.11.15 上，使用 develop `b36f774ba1` 固定的依赖，运行完整的 `extensions_v2` 单测目录和下列 3 个 AgentServer 测试文件。共 2,298 项通过、1 项跳过。跳过项需要当前平台不提供的命名管道测试能力。该次记录包含当时的 3 个测量用例及 CLI 关闭回归。

```bash
python -m pytest -o addopts= --asyncio-mode=auto --strict-markers tests/unit_tests/extensions_v2/ tests/unit_tests/agentserver/test_context_usage.py tests/unit_tests/agentserver/test_adapter_execution_services.py tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py
```

另用临时探针验证实际安装的示例包。原生发布 120/1000 后，命令返回 `{"changed": []}`，占用改为 240/1000 后返回 `{"changed": ["context"]}`。模拟读取异常时，宿主日志包含会话 ID 和脱敏异常堆栈，旧事件仍送达。验证范围为本地宿主、示例包和上述单测，未调用外部模型或浏览器。


### 2026-12-18 恢复逐请求通知

逐请求用量与窗口占用各自有独立的消费者。恢复原有事件和订阅入口后，Token Weather 仍可按请求 ID 维护明细。变化事件在窗口或轮次变化时通知，自动通知同时携带触发这次变化的请求明细。显式检查和自动测量使用同一比较记录。

使用本机隔离数据目录同时安装旧接口监听包和会话测量示例包。按第 3.2 节的五次输入，逐请求通知累计 5 次，变化通知累计 3 次。Deep 和 Team 适配器使用受控模型输出，核对了原事件的请求 ID、输入、输出、缓存及新事件中的窗口和轮次。未连接外部模型或浏览器。

### 2026-12-18 窗口读数与订阅验证

在与 develop `4ff9ff3ea5` 的隔离合并结果上验证了以下行为。Deep 使用受控模型输出。

- 没有主窗口明细时，占用比例依次为 12%、24%、24%，已提交轮数相同。插件收到两次通知，第二次只报告 `context`。同一窗口的 12.04% 原生读数和后续整数查询不会重复通知。
- 在含 2,000 条历史记录的会话中，未安装插件时连续上报三次，原事件派发三次，测量服务没有扫描主历史。
- 只保留 USER 或 BUILTIN 任一订阅仍可收到通知。移除最后一个订阅后自动测量停止，重新订阅后可以再次收到变化。没有订阅的插件也能通过其他 Handler 主动调用 `ops.session.measure()` 获取回执。

### 2026-12-18 串行通知验证

参考 [Claude Code Mods 的串行通知约定](https://github.com/anthropics/claude-code/blob/bf2323b3021c9d3db7a31e1e7d61068c3f704497/mods/types/claude-code.d.ts#L3528-L3538)。在同一 Worker 内安装测量示例包，分别暂停快照读取和通知 Handler。

- 暂停会话 A 的第一次读取，连续提交 20 份快照。会话 B 在 A 恢复前完成通知。A 恢复后依次收到第 1 份和第 20 份的请求 ID 及对应窗口读数。
- 在同一会话的 Handler 处理期间连续上报两次，三次上报共收到两次测量通知，Handler 最大并发数为 1。旧事件仍收到三次。
- 在自动上报之间插入显式检查，按提交顺序收到各自结果。当前 Handler 直接再次调用测量 Ops 时得到空变化回执。取消等待中的检查或首次读取失败后，后续更新仍可处理。
