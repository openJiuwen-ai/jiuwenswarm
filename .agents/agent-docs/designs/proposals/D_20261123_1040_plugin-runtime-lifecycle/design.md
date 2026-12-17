---
id: D-20261123-1040-plugin-runtime-lifecycle
type: D
title: 原生插件服务注入与装备生命周期
slug: plugin-runtime-lifecycle
path_topic: plugin-runtime-lifecycle
status: draft
stage: proposals
author: henry hu
reviewers: []
created: '2026-11-23'
updated: '2026-11-23'
domain: harness
modules:
- agent-runtime
- agent-harness
- agent-plugin-runtime
module_note: 原 plugin-sdk 声明保留在来源记录；现行 agent-plugin-runtime 登记覆盖 Work/Code 的运行服务注入、Rail 装配、挂载补偿与资源释放。
tags:
- plugin
scope: 主 Code/Work 的通用原生插件运行服务、装备事务与安全关闭，TTSE 作为专节适配；不维护 TTSE 算法或外部生产制品。
related: []
files:
- jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py
- jiuwenswarm/extensions/sdk/plugin_runtime.py
- jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
- jiuwenswarm/server/runtime/agent_adapter/interface_code.py
- jiuwenswarm/agents/harness/agent_observability.py
source_path_date: null
source_path_date_note: 依据既有代码和实施资料补录，未发现这份设计的原始日期。
related_pending:
- agent-core/D-20261111-1704-ttse-plugin-lifecycle
- agent-core/D-20261113-0933-experience-bank
related_note: 这些专题原稿的身份已核实，待配套专题落地后补正式 related；本次仅保留可独立核验的当前关联。
source_modules:
- agent-runtime
- agent-harness
- plugin-sdk
---

# 原生插件服务注入与装备生命周期

## 1. 设计定位与阅读说明

本文按当前通用插件宿主及历史 F 补建设计草案，把服务注入、装备变更、失败恢复和关闭看护集中维护。TTSE 是该机制的业务适配案例，不另建专用管理器设计。

[历史 F](../../../features/F_20261027_1843_ttse-plugin-rail.md)保留从专用 TTSE runtime 到通用 plugin_runtime 的原文、版本、制品和联合验证事实。本文登记时间不代替其开发时间，不把历史通过数提升为当前锁定依赖或生产制品的验收。

## 2. 背景、目标与范围

### 2.1 背景与问题

零参文件 Rail 无法自行获得会话模型、轨迹和数据工作区；业务插件若直接操作全局配置或独占宿主业务槽位，又难以区分依赖所有者。关闭包含线程 I/O 的资源时，取消 awaiter 也不能证明实际写入者已经退出。

### 2.2 目标与关键场景

| 场景 | 当前实现依据与设计目标 |
| --- | --- |
| 运行插件挂载 | 声明服务与作用域，预检后按需要取得依赖，通过统一工厂装配资源。 |
| 配置／模型／装备变化 | 受 fresh-turn 和统一事务锁约束；失败清理候选，按旧包快照恢复受影响绑定。 |
| 资源关闭超时 | 保留绑定、依赖及 closer 看护，阻止新写入者提前接管。 |

### 2.3 本次范围与非目标

本仓负责宿主服务、SDK 接口、通用装备管理和租约；包负责业务配置、构造和资源注册，SDK 文件加载器负责实际加载。不定义 TTSE 归纳／检索算法，不复制 SDK 文件 Rail 设计，不保证任意插件副作用或业务文件全局回滚，不自动开放 Team、子 Agent 或外部 Harness 作用域。

## 3. 设计约束、假设与待决问题

本仓没有对应模块的独立架构正文，依据 [MODULES.yaml](../../../architecture/MODULES.yaml)、当前管理器与下列现行 S 确认职责：

- [原生插件通用运行 S](../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_03_native-plugin-runtime.md)维护字段、服务、预检和生命周期契约。
- [TTSE 插件 S](../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_02_ttse-plugin-runtime.md)维护业务配置、银行路径、能力与制品契约。
- 宿主调用的 SDK 必须具备相应文件 Rail 工厂和关闭能力。接口存在、夹具通过或历史 ZIP 可用，不能独立证明当前部署具备全部依赖。
- 生产 TTSE 包与测试夹具分别核实；缺少生产资源时不得默用夹具。依赖及制品的真实验证缺口继续由 F 与 S 说明，不在此补记验收。

<a id="sdk-delivery-boundary"></a>

### 已核实的 SDK 前提与剩余交付条件（2026-11-23）

当前锁定 SDK 已确认支持文件 Rail 的同步上下文工厂及 TTSERail 安全关闭，固定提交与准确实现来源统一见[通用插件 S 的版本边界](../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_03_native-plugin-runtime.md)。旧版本的工厂能力不足不再作为本 D 当前已确认的实现阻塞；原 B、F 的失败、删测和历史通过记录仍按原版本解释，不回填为当前验收。

剩余交付条件是核实生产 TTSE 制品及配套环境下的完整装卸证据，见[TTSE S 的当前交付边界](../../../specs/jiuwenswarm/server/runtime/agent_adapter/S_02_ttse-plugin-runtime.md)。测试夹具或源码存在不能代替生产制品，SDK 源码核对也不能代替完整链路验证。本 D 继续保留 proposals/draft，不补造审批或验收日期；本次只校准依赖事实，不恢复测试、安装制品或改变业务实现。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
flowchart LR
  E[装备请求] --> M[PluginRuntimeManager]
  M --> P[候选预检与包快照]
  P --> S[按声明取得宿主服务]
  S --> L[文件 Rail 工厂与资源登记]
  L --> A[活动绑定]
  A --> C[关闭与注销]
  C --> R[确认结束后释放依赖]
```

失败路径由槽位保存候选／旧绑定及关闭任务，必要时后台看护后恢复；箭头不表示业务数据可事务回滚。

### 4.2 关键决策

统一 runtime 声明和服务接口，不让宿主识别 TTSE 业务 ID、经验库结构或选项。构造前预检，旧资源确认结束后才交接写入权；恢复来源为已保存的不可变包快照，不依赖可能被升级覆盖的原目录。

### 4.3 替代方案与排除理由

历史 F 已排除全局观测开关、粘性 force、仅挂 MCP 查询工具、按类名认定业务唯一以及以原目录作为恢复源。其适用前提与原始验证仍在 F。本 D 采用资源租约、能力声明和包快照，不虚构新的候选评审或批准。

## 5. 详细设计

### 5.1 关键组件与所有权

| 组件／定义来源 | 当前职责 |
| --- | --- |
| [PluginRuntimeManager、PluginCandidate、PluginBinding、_PluginSlot](../../../../../jiuwenswarm/server/runtime/agent_adapter/plugin_runtime.py) | 适配器作用域内的候选、槽位、事务、活动／closing 绑定、资源与恢复看护。方法签名以定义为准。 |
| [插件 runtime SDK](../../../../../jiuwenswarm/extensions/sdk/plugin_runtime.py) | 提供受声明约束的 require、register_resource 等服务接缝，不内置业务算法。 |
| [宿主 Adapter](../../../../../jiuwenswarm/server/runtime/agent_adapter/interface_deep.py)及[Code Adapter](../../../../../jiuwenswarm/server/runtime/agent_adapter/interface_code.py) | 提供当前实例与服务快照，接入装备变更和会话清理。 |
| [观测服务](../../../../../jiuwenswarm/agents/harness/agent_observability.py) | 按插件需求提供轨迹租约，不让插件任意覆盖全局开关。 |

以上为当前复用实现，本轮不新增接口或更改代码。

### 5.2 声明、预检与服务注入

`metadata.plugin_runtime`版本、profiles、main 作用域、requires、capabilities、direct_tools 的精确定义由通用 S 维护。宿主拒绝旧 coding_runtime、未知服务与不支持作用域；无运行声明的普通插件继续走原路径，不能统一要求所有插件提供 runtime。

候选先解析包与配置，调用可选同步 `prepare_plugin_context(runtime)`；此时不获取 trajectory、不启动后台任务或写业务数据。随后取得所需租约及包快照，将 runtime 放入 BuildContext.extras 交给实际文件工厂。构造方登记资源，宿主检查登记实例确实成为活动 Rail。

main_model 与数据工作区等由宿主注入，插件只消费声明服务；包业务配置和默认值的解释由包负责。DIRECT 声明标记已存在工具的可见性，不创建不存在的工具或绕过权限。

### 5.3 装备事务、复用与恢复

manager 的 transition_lock 协调同批槽位变更。fingerprint 来自 manifest、宿主配置及包配置，未对 Rail 源码文件内容作散列；只有声明 main_model 服务的插件才额外比较模型对象和名称。活动绑定满足指纹及模型条件时复用，需要变化时拒绝非 fresh-turn 装备变更。已有关闭看护未完成则阻止新事务，不能仅凭候选预检成功接管。

包代码更新必须递增 manifest.version；同版本覆盖源码不能依靠上述 fingerprint 自动触发重新装配。prepare 复制包后重新核对 id 和 version，漂移则失败清理，不将这项检查解释为完整源码一致性或供应链验证。失败恢复采用已持有的旧包快照，当前安装目录不得代替旧版本恢复来源。

每个槽位保存旧绑定与 prepared 候选，旧包来自不可变快照。候选初始化失败时先收尾其已构造资源，再按事务范围恢复旧绑定。同批恢复不包括插件任意外部副作用或业务文件撤销。未完整登记的部分初始化也必须逐资源清理，不能遗留写入者再释放依赖。

### 5.4 关闭、超时与资源交接

| 条件 | 状态与处置 |
| --- | --- |
| 活动绑定请求卸载 | 标记 closing，先关闭资源，再 unload_extension；部分初始化按实例身份注销。 |
| closer 仍运行或注销失败 | 保留绑定、包快照和租约并看护；不能把取消 asyncio awaiter 当成真实线程退出。 |
| 同一个 closer 尚未结束 | 重复等待复用该任务，避免同时启动第二个关闭流程；结束并返回 TimeoutError 才按约定重试。 |
| 资源关闭且成功注销 | 释放依赖；装备失败可恢复旧绑定，会话销毁则不重新挂载旧插件。 |

等待预算及精确错误语义以通用 S 为准。租约获取或复制快照期间取消也要接管线程结果并清理；不能在线程仍访问目录时删除快照。关闭与看护状态属于进程内管理，不承诺进程崩溃后自动恢复活任务。

### 5.5 TTSE 适配专节

TTSE 采用通用服务注入，配置校验与 TTSEConfig／Rail 构造归包；宿主没有专用 TTSE 工厂或管理器。当前制品契约为 plugin_runtime v1，旧 coding_runtime v1/v2 与 1.x 制品不能混用。

code TTSE 为插件或无 owner，卸载后不恢复 code 内置实例；Work 内置 TTSE 是独立既有路径。TTSE 包的 code/main 作用域不因通用宿主支持 Work 而自动扩大。bank、选项优先级、声明服务及数据保留均引用 TTSE S，不复制另一套业务默认值。

生产包已不在本仓原 resources 路径，版本化测试夹具仅用于契约验证。包产物、已安装插件和运行进程分别判断，源码补建 D 不安装 ZIP、不重启、不迁移经验库。

## 6. 影响面与实施设计

按通用 SDK 与服务、装备槽位与失败恢复、关闭看护、TTSE 包适配四个责任单元理解同一方案；由现有一份 F 保留其演进，不新增 F 或另建 TTSE D。两份现行 S 保持各自权威范围，本轮不修改其正文。

现有计划不覆盖此特性，不新增 P。后续追加服务或作用域须重新确认宿主边界，既有服务范围内的业务插件继续通过包扩展。

## 7. 兼容与迁移

普通零参插件继续支持；旧专用 coding_runtime 明确拒绝，不能以常量探测或伪装版本绕过实际文件工厂构造。宿主与包必须配套升级；新旧 TTSE 制品和原始配置选择的历史经过保留在 F。

本次仅增加设计和双向关联，F 的文件名、稳定 ID、时间、原文和所有制品 hash 均保留；不恢复跨仓 F/D 关系，不变更安装状态。

## 8. 验证设计与通过条件

| 验证场景 | 现有验证入口 | 通过条件 |
| --- | --- | --- |
| 声明与作用域 | [宿主 runtime 测试](../../../../../tests/unit_tests/agentserver/test_ttse_plugin_runtime.py) | 未知服务、互斥能力冲突及非 main／Team 在取得依赖前失败；普通无声明插件兼容。 |
| 取消与关闭重试 | 同一测试的租约、线程、closer 与注销失败场景 | 无未回收线程结果、重复 closer 或在写入者未结束时释放依赖。 |
| 包与装备事务 | [包测试](../../../../../tests/unit_tests/server/extensions/test_ttse_plugin_package.py)、[装备入口测试](../../../../../tests/unit_tests/server/extensions/test_chat_send_extension_mount.py) | 区分真实包／夹具，候选失败清理且按原快照恢复；依赖门控／缺失用例不能算通过。 |
| 完整 TTSE 链 | 配套 SDK、生产 ZIP、首轮模型／轨迹与经验库，独立数据目录 | 挂载、工具暴露、关闭与重挂均满足当前 S；单测或旧 ZIP 不能替代此项。 |

这里只规定断言与准备，不声称本轮运行了上述业务测试；历史证据和当前缺口查阅 F 与 S。

## 9. 设计风险与已知限制

通用事务仅覆盖宿主管理的绑定和依赖。关闭看护受插件及底层模型／线程实际退出约束；等待超时不构成可立即切换写入者的证据。锁定 SDK、生产制品与测试能力不同步时，必须保持作用域和依赖限制，不能因本仓管理器存在就宣称完整 TTSE 链可交付。

## 10. 按日期记录的评审与设计修订

本次确认仅授权补建范围与关联，新 D 正文仍待评审；不追溯填写批准或验收日期。

## 11. 参考与交接

- 唯一直接实施：[F_20261027_1843_ttse-plugin-rail](../../../features/F_20261027_1843_ttse-plugin-rail.md)；历史跨仓配套记录仅作来源，不恢复为 F/D 声明。
- 通用和 TTSE 两份 S 见 §3，分别维护宿主机制与业务制品契约。
- 仅交付本草案与文档关联；安装、部署、业务测试恢复及后续开发均不在本轮范围。


## 补整理时的来源核对

下列原入口涉及后续类型或配套专题，当前保留原定位及边界，交付后补可用链接。

- `../../../specs/S_20261029_native-plugin-runtime.md#sdk-version-boundary`
- `../../../specs/S_20261029_ttse-plugin-runtime.md#delivery-evidence-boundary`
