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
  - jiuwenswarm/extensions_v2/session_measure/context_usage.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/agents/harness/common/rails/stream_event_rail.py
  - examples/extensions_v2/session_measure/
  - tests/unit_tests/extensions_v2/test_context_usage.py
  - tests/unit_tests/extensions_v2/test_session_usage_ops.py
  - tests/unit_tests/agentserver/test_team_helpers.py
  - tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py
  - tests/unit_tests/extensions_v2/test_session_measure.py
  - tests/unit_tests/extensions_v2/management/test_local_cli.py
  - tests/unit_tests/extensions_v2/test_session_authorize.py
  - tests/unit_tests/extensions_v2/test_session_start.py
designs: []
design_note: 沿用会话用量读取和 EventBus 的现有设计，由 session.measure 统一通知上下文占用和已提交轮次变化。
---

# session.measure / ops.session.measure 特性说明

| 项 | 值 |
| --- | --- |
| 日期 | 2026-12-14 |
| 范围 | AgentServer 只读变化通知 Event＋无参异步检查 Ops |
| 主责规约 | [S_26_session-measure](../specs/jiuwenswarm/extensions_v2/S_26_session-measure.md) |
| 参考写法 | [session.append 特性文档](../../../jiuwenswarm/extensions_v2/docs/features/F_16_session-append.md) |
| 对比基线 | develop `ff6c13e7b6`，2026-12-17 同步 |
| 进度与验证 | 见第 8 节 |

## 1. 范围、状态与依据

会话用量快照提交后，平台通过 `session.measure` 通知上下文占用或轮次统计变化。读取 `ops.session.usage()` 和 `ops.session.turns()` 不会触发该通知。插件也可用无参的 `await ops.session.measure()` 主动检查本次绑定会话，平台负责读取实际数据。

复用 Deep 和 Team 主 Agent 的用量采集、主历史读取、轮次去重、Registry 和 Core EventBus。AgentServer 只登记 `session.measure`。原有 `context.usage.updated` 已移除，没有别名、转发或并行通知。主流程里的 `context.usage` 观测记录和 `chat.usage_summary` 响应保持原用途。

### 从旧事件迁移

插件在安装或重载前需要修改订阅和取值方式。直接订阅已移除事件会导致注册失败。

| 旧插件依赖 | 迁移方式 |
| --- | --- |
| 每个请求都有一次通知 | 仅在公开窗口或轮数变化时更新。不要按通知次数计算轮数。 |
| `event.event_input.session_id` | 在原生通知用 `event.event_input["session_id"]`。两个入口均可用 `ops.session_context.session_id`。 |
| `usage_percent`、`context_window_tokens` | 两种入口都用原有顶层字段。窗口已用量读 `context.tokens`，容量读 `context_window_tokens`，占用百分数读 `usage_percent`。 |
| `request_id`、逐请求输入、输出、缓存命中、总消耗和模型 | 原生通知保留同名顶层字段，属性访问改成字典取值。主动检查不附带请求明细。 |
| `accepted` 回执 | `await next_handler(event)` 继续分发，默认 CORE 回显 `changed`。 |

```python
def register(self, registrar):
    registrar.register_event_handler("session.measure", self.on_measure, {}, "user")

async def on_measure(self, event, ops, next_handler):
    data = event.event_input
    if "request_id" in data:
        print(data["request_id"], data["total_tokens"], data["cache_hit_rate"])
    if "context" in data["changed"]:
        print(ops.session_context.session_id, data["usage_percent"])
    if "turns" in data["changed"]:
        print(ops.session_context.session_id, data["turns"])
    return await next_handler(event)
```

字段参考 [Claude Code Mods 类型定义](https://github.com/anthropics/claude-code/blob/bf2323b3021c9d3db7a31e1e7d61068c3f704497/mods/types/claude-code.d.ts) 的固定版本。

## 2. 能力说明与 Claude 对照

| 项 | 本次行为 | 对齐 / 本地差异 |
| --- | --- | --- |
| 自动入口 | 已有普通 Deep/Team leader 用量发布完成筛选后，接受快照、比较变化并通知 | 复用本平台每轮可得的观测入口；不是持续向模型轮询 |
| context/rateLimits/cost/changed | 保留窗口占用、速率限制、费用及变化项 | 窗口容量和占用百分数沿用旧事件的顶层名称。当前限额数组为空、金额缺省 |
| Ops 输入 | 无参，读取绑定会话平台数据 | 按用户确认适配；Claude 的 EventCalls.measure(input) 接受完整测量输入 |
| turns | 已提交原生用户轮数；可在 changed 中出现 turns | 本平台增加，不能把模型调用次数填入该字段 |
| 结果 | changed 列表；通知回显、无变化检查为空列表 | 不返回整个用量对象，不支持 deny/skip |
| 去重 | 同一租户、会话目录和会话 ID 共用上次读数 | 自动发布与显式检查不会因渠道或用户字段缺失而重复通知 |
| 缺失窗口 | 无可靠占用时 context={}，容量和百分数未知时为 null | Claude 要求提供 window，当前宿主允许读数缺失 |
| 查询 | usage/turns 查询只读、不进入通知服务 | 避免“为了展示查询一次，又触发新的通知”循环 |

“提交”指服务保存本次比较结果再调用插件。这个步骤只更新内存，不会向 `history.jsonl` 追加消息。上下文窗口取自当前观测或已有历史，轮次取自已提交的主历史，两次读取不构成跨数据源事务。

## 3. 事件契约

### 3.1 触发点与完整调用链

```text
Worker 启动
  → assembly._build_assembly 创建 SessionMeasurementService
  → bootstrap.register_event_types 注册 session.measure 和 session_measure_core
  → bootstrap.register_handlers 调用 register_session_ops
  → ops.build 时向 Builder 登记 session.measure → 服务的 measure 方法
  → Registry 激活插件，插件可订阅 session.measure

自动入口
  → Deep Adapter 或 Team leader 汇总用量
  → notify_context_usage(session_id, request_id, usage=..., context_usage=...)
  → build_usage_snapshot 复制可用的观测，构造可信 SessionContext
  → 保留本次请求的外层 ID、已校验的用量、窗口与模型，随本次任务交给 publish
  → 没有可用快照则结束，有快照时由 service.publish 调度 _notify → _measure

显式入口
  → 例如用户执行示例命令 /session_measure
  → server.run_command 的 USER Handler 获得绑定当前会话的 Ops
  → await ops.session.measure()
  → service.measure 检查当前插件调用和会话绑定，进入 _measure

两个入口共用 _measure
  → read_measurement 读取默认 usage 视图和已提交 turns
  → _changed 按租户、会话目录、会话 ID 对比上次读数
      ├─ 无变化 → 不派发，显式调用得到 {"changed": []}
      └─ 有变化 → 先保存比较记录，再整理窗口和本次请求字段，冻结通知输入
          → bus.trigger(Event("session.measure", input), 当前 SessionContext)
          → 匹配的 USER Handler 观察变化，调用 next_handler(event)
          → 其余 USER → 已订阅的 BUILTIN → session_measure_core
          → CORE 回显 changed，沿原链返回
  → 显式调用收到平台计算的 changed，示例命令另外查询 usage、turns
```

自动入口可能缺少渠道或用户字段。例如同一会话先自动发布 120/1000、1 轮，再从 Web 执行命令。即使第二次带上了 `channel_id` 和 `user_id`，数值未变，仍返回 `{"changed":[]}`。比较记录只保留公开读数，每次通知使用该次入口的上下文。

### 3.2 输入：每个字段是什么、填什么、有什么作用

实际类型位于 `jiuwenswarm.extensions_v2.event_types.session_measure`；类型声明用 TypedDict，运行时由平台构造只读 Mapping，嵌套数组冻结为 tuple。插件读字段用 `[...]`，不需要自己实例化输入。

```json
{
  "session_id": "s1",
  "request_id": "r1",
  "input_tokens": 320,
  "output_tokens": 40,
  "total_tokens": 360,
  "cache_tokens": 80,
  "cache_hit_rate": "25.0%",
  "context_window_tokens": 1000,
  "usage_percent": 12.04,
  "model": "main",
  "context": {"tokens": 120},
  "rateLimits": [],
  "turns": 2,
  "changed": ["context", "turns"]
}
```

这次请求累计输入 320 个 Token，其中 80 个命中缓存，命中率为 25.0%。最后一次观测的上下文占用为 120/1000。一次请求可能包含多次模型调用，窗口占用和累计输入可以不同。turns=2 表示主历史里已有两轮用户输入。cost 缺省表示费用未知。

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

下面的字段由两个入口共用。通知中只提供一份窗口容量和百分数。`ops.session.usage()` 查询仍返回 `context.window` 和 `context.percent`。平台在整理通知之前比较用量快照，两个入口的显示精度差异不会触发额外通知。

| 输入字段 | 类型 / 默认 / 必有 | 代表什么意思与作用 | 填写什么、谁填写、例子 | 用户能否改 |
| --- | --- | --- | --- | --- |
| context | 必有对象，无可靠占用时为 {} | 当前主模型输入侧窗口占用 | 例如 {"tokens": 120}，窗口容量和占用百分数在顶层 | 只读 |
| context.tokens | number>=0；可省略 | 当前窗口已用输入 token，缓存命中的输入仍属于占用；不是工具/所有 Agent 累计量 | 平台仅在 authoritative_total=true 时填真实 input_tokens，如 120；估算不冒充权威量 | 只读 |
| context_window_tokens | 必有，number 或 null | 当前上下文窗口总容量，单位为 Token | 例如 1000。优先使用原生入口的容量，缺失时从用量快照读取，未知时为 null | 只读 |
| usage_percent | 必有，number 或 null | 上下文占用百分数，12.04 表示 12.04%，直接加 % 显示 | 优先保留原生读数的精度和零值。缺失时使用同一容量下的快照整数百分数，例如 12。没有匹配的读数时为 null | 只读 |
| rateLimits | 数组；必有；当前 [] | 提供商速率窗口列表，区别于上下文窗口 | 当前平台无该数据源，填 []；不能据此显示“额度无限” | 只读 |
| rateLimits[].kind | 非空字符串；元素内必有 | 哪一种速率窗口；用于区分五小时、七日等窗口 | 可信上游有读数时如 five_hour；一份快照内不得重复 | 只读 |
| rateLimits[].percentUsed | number>=0；元素内必有 | 此速率窗口已用百分比；部分限额可超过100 | 可信上游如 35.2；不参与本期变化判断 | 只读 |
| rateLimits[].resetsAt | 可选字符串 | 上游提供的窗口重置时刻；可用于倒计时 | 例如 2026-12-14T12:00:00Z；当前生产无数组元素 | 只读 |
| cost | 可选对象；当前省略 | 已观测累计金额，不是插件自行从 token 乘单价得到的估价 | 只有可信宿主实际读到时才填；生产尚无来源 | 只读 |
| cost.usd | number>=0；cost 内必有 | 累计美元金额，不参与本期变化判断 | 例如 1.25；不能把人民币数字直接放入 | 只读 |
| turns | 可选整数>=0 | 当前保留主历史去重后的原生用户输入轮数；供“已聊几轮”展示 | 平台复用 read_session_turns；两条不同 request_id 的 user 输入为2；未知会话省略，空历史为0 | 只读 |
| changed | 非空字符串数组；必有 | 本次哪些统计单元变化；提示插件只刷新需要的部分 | 只取 context 和 turns，有序且不重复。例如 ["turns"] 只表示轮数变化 | 只读 |

插件从 `ops.session_context.session_id` 读取绑定会话 ID。显式检查没有目标 ID 参数。`event.event_input["context"]` 是用量对象；`ops.session_context` 是 Core 给当前 Handler 的身份/运行资料，两者用途不同。

### 3.3 输出：每个字段与消费方式

```json
{"changed": ["context", "turns"]}
```

| 输出字段 | 类型 / 出现条件 | 含义与作用 | 谁填写、如何消费、例子 | 用户能否改 |
| --- | --- | --- | --- | --- |
| changed | 字符串数组；必有 | 本次平台接受的变化列表，不是重新查询得到的全部用量 | CORE 回显输入；Ops 返回普通独立列表。用 `if result["changed"]` 判断本次是否有通知 | 插件的返回值不会改变宿主记录和 Ops 回执 |
| changed=[] | 仅显式 Ops 无变化/无有效读数时 | 没有派发新的通知；不能解释为会话不存在、使用量0或通知消费成功 | 调用 measure 后收到 [] 可继续读取 usage；Event 从不以空 changed 派发 | 平台决定 |

无 value、deny、accepted、session_id、snapshot_id 或新的状态码字段。需要数值时读取 Event 输入，或另外调用 usage/turns。返回成功不意味着前端已渲染；本功能只完成内部通知与返回值。

### 3.4 Handler 各层职责

| 层 | 默认实现 | 插件可以做什么 |
| --- | --- | --- |
| USER | 未安装订阅包时没有该层回调 | 日志、占用阈值告警、更新自己的缓存；调用 usage(breakdown="summary") 看分类；原样 next |
| BUILTIN | ops.build 上登记 measure 方法；session.measure 无默认业务 BUILTIN | 宿主可注册只读附加处理；普通包不能注册 CORE |
| CORE | 直接回显本次通知的 changed | 不交给插件替换，不负责计费、不触发 Agent |

USER 不能修改占用、轮次或金额来改变平台统计，不能通过伪造结果回滚已经接受的观测。自己的通知处理失败由已有 Core 规则隔离；不要把 measure 当成允许/拒绝请求的控制事件。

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
async def read_measurement(context):
    view = await read_session_query("session.usage", {}, context)
    turns = await read_session_query("session.turns", {}, context)
    if turns is not None:
        view["turns"] = turns
    return view
```

这里直接调用平台已有默认函数，没有触发 usage/turns 查询事件，所以 USER 对查询结果的展示改写不会变成平台测量事实。显式 measure 自己会在变化后触发 session.measure，不需要用户手动 bus.trigger。

## 5. 查询结果如何获得与复用范围

| 数值 | 来源 / 已有方法 | 本次新增部分 |
| --- | --- | --- |
| 本次请求字段 | Deep 读取 chat.usage_summary 的单轮 usage，Team 只按模型调用 ID 配对并汇总主 Agent 的计数 | 复用 build_usage_snapshot 的 turn，按字段选取并计算缓存命中率。请求字段不参与比较，不把累计量或历史请求当成本轮数据 |
| 主窗口容量/占用 | 已有 build_usage_snapshot 过滤普通主窗口/Team leader；query_views 的 usage 投影 | 接受后比较、冻结与派发通知；不新写 token 计算算法 |
| 没有附带的窗口资料 | 已有 read_session_usage 读取已提交主历史 context.usage/chat.usage_summary | 复用读取兜底，不按 session_id 创建 Agent |
| 原生用户轮数 | 已有 read_session_turns；历史写边界后按 request_id/原记录键去重 | 只增加 turns 通知字段及差值检测 |
| 限额/费用 | 当前没有生产来源 | 保留字段，不触发通知，不主动请求提供商 |
| 目标会话 | 平台事件提供 SessionContext，Core EventBus 创建当前 Handler 的 Ops | 不新增 session.context Event，不由插件采集宿主身份 |

原生通知只在现有 Deep/Team leader 有可接受用量快照时自动进入，其他尚未提供快照的执行方式不凭空补测。没有插件仍可完成默认通知 CORE；有插件才会执行它订阅的 USER。

## 6. 异常与生命周期

无效插件调用报 `UNBOUND_INVOCATION`，缺少绑定会话报 `MISSING_SESSION_CONTEXT`，传入额外参数报 `TypeError`。自动任务在通知失败时记录会话 ID 和异常堆栈，原会话照常完成。显式调用由调用方等待并接收异常。通知失败不回滚已接受的读数。

每个 Worker 最多保留 256 份会话比较记录。服务只在读取完成后比较并更新，更新到触发事件之间没有等待。插件处理不同通知时可能重叠，调用完成顺序不代表快照时间顺序。事件链限时 5 秒，关闭宿主时先停止自动通知任务，再卸载插件。完整语义见 [S_26](../specs/jiuwenswarm/extensions_v2/S_26_session-measure.md)。

## 7. 可安装示例与验证办法

示例目录：[examples/extensions_v2/session_measure](../../../examples/extensions_v2/session_measure/)。将目录内 manifest.json、extension.py、README.md、README_EN.md 打包在 ZIP 根，使用现有扩展安装入口安装，激活后在已有会话发送 `/session_measure`。

示例订阅两条事件：session.measure 把只读数据记录到日志及有界诊断缓冲；server.run_command 匹配 session_measure，调用 measure，再查询 usage/turns，把当前会话身份、回执和已收到通知作为命令文本返回。没有新增 UI、ui.render 或传密钥。

验证场景：会话有两轮真实用户输入且平台有120/1000的占用观测；首次命令可返回 context/turns 变化（若自动通知已先到则 changed=[]）；再发送一次同命令，数据不变不新增通知。继续真实对话，下一次平台可接受用量发布会按变化触发新通知。在 measure Handler 中再查询 usage，只取明细，不导致测量循环。

## 8. 实施决策、验证与限制

2026-12-17 移除旧事件类型、旧输入和回执、旧 CORE 与独立异步任务。业务入口移至 [session_measure/context_usage.py](../../../jiuwenswarm/extensions_v2/session_measure/context_usage.py)。同步 develop，沿用其装配重试、标签、request.method 和会话身份传递。将 measure 登记并入 [session_ops.py](../../../jiuwenswarm/extensions_v2/handler_ops/session_ops.py)，由 [service.py](../../../jiuwenswarm/extensions_v2/session_measure/service.py) 直接调用 EventBus。删除原先的私有调用帧、重复字段校验、等待队列和回执校验。宿主在通知前记录比较结果，插件返回值无法改写该结果。

[最小功能测试](../../../tests/unit_tests/extensions_v2/test_session_measure.py) 使用已有用量测试的会话目录与 Registry，实际安装示例 ZIP。复现时在使用仓库固定依赖的环境中执行以下命令。

```bash
python -m pytest -o addopts= --asyncio-mode=auto tests/unit_tests/extensions_v2/test_session_measure.py tests/unit_tests/extensions_v2/management/test_local_cli.py::test_host_shutdown_drains_cli_requests_before_releasing_manager
```

| 场景 | 核对结果 |
| --- | --- |
| 已安装插件查询与检查 | 查询不通知。首次检查报告 context 和 turns，重复检查返回空列表。仅用量变化和仅轮次变化分别报告对应单元，另一个会话独立计算。 |
| 原生发布后执行命令 | 两个请求的输入消耗分别为 320 和 640，窗口和轮数相同。只收到首条通知，旧事件的 10 个字段与原生输入一致，原始费用字段未透传。带渠道和用户的命令再检查时返回空变化列表。 |
| 无历史的会话 | 命令返回空变化列表和空通知列表。 |
| CLI 关闭 | 原测试替身遗漏 measurement 导致 AttributeError。补齐替身后，验证正在执行的请求先完成，测量服务只关闭一次。 |

2026-12-18 在 Windows、Python 3.11.15 上模拟合并到 develop `801bfc8323`，使用其固定的 Core `e6a3ba71`。运行相关回归和 8 个临时用例，共 295 项通过。实际安装示例 ZIP，使用受控模型数据核对插件收到的字段。

- Deep 收到外层请求 ID、输入 320、输出 40、合计 360、缓存命中 80，命中率 25.0%，与 chat.usage_summary 一致。窗口已用量为 120，容量为 1000。通知保留原生百分数 12.04，独立查询得到整数 12。
- Team 配对两次主 Agent 调用，重复上报不重复累计。插件收到整轮请求 ID、输入 15、输出 5、合计 20、缓存命中 3，命中率 20.0%。
- 自动通知和主动检查产生的通知都只在顶层返回容量和百分数，`context` 仅含已知的占用量。实测保留原生零值，原生百分数缺失且快照容量不一致时返回 null。仅有轮数时，`context` 为空对象，容量和百分数均为 null。
- 两种原生通知均包含原有 10 个字段。已有历史明细的会话通过命令主动检查时只报告轮次变化，没有携带旧请求数据。命中为零显示 0.0%，分母为零或没有缓存读数时显示未知。

2026-12-17 使用本分支固定依赖运行完整扩展和相关 AgentServer 回归，2,623 项通过，1 项因平台不支持该测试需要的命名管道而跳过。可用下列命令复现。

```bash
python -m pytest -o addopts= --asyncio-mode=auto --strict-markers tests/unit_tests/extensions_v2/ tests/unit_tests/agentserver/test_context_usage.py tests/unit_tests/agentserver/test_adapter_execution_services.py tests/unit_tests/agentserver/test_deep_adapter_stream_end_final.py tests/unit_tests/agentserver/test_team_helpers.py
```

在真实 Registry 上安装同一插件的两个版本。订阅旧事件的版本安装失败，改为 `session.measure` 的版本安装成功。另用临时探针提交下列四份快照，每步再读取 usage、turns 并执行 `/session_measure`，均没有产生额外通知。

| 观测 | 变化项 | 累计收到 |
| --- | --- | --- |
| 首次 120/1000，已提交 1 轮 | context、turns | 1 |
| 请求 ID 和本轮计数改变，窗口和轮数不变 | 无 | 1 |
| 窗口变为 240/1000，仍为 1 轮 | context | 2 |
| 窗口不变，已提交 2 轮 | turns | 3 |

模拟读取失败时，日志包含会话 ID 和脱敏堆栈，没有提前记录读数，恢复后首次检查仍能通知。验证范围为本地宿主、示例包和单测，未调用外部模型或浏览器。
