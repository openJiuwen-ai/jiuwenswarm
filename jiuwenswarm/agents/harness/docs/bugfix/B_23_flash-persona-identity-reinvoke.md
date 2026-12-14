# Flash Persona 跨 invoke 的身份段拆分

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 | B_23 |
| 日期 | 2026-12-14 |
| 关联模块 | `flash/rails/flash_persona_rail.py` |

SDK 每次进入 `ReActAgent._inner_invoke` 都会用模板写回 `identity@10`。同一会话的第二次 invoke 复用 builder，旧的 builder 判重直接跳过 Persona 拆分，导致原始身份段和上一轮派生段同时出现在模型提示词中。OA 单专家回答原生 ask_user 后的续跑会触发这条路径。

Persona 生成的开场段仍叫 `identity@0`，使用独立类型标记来源。段排序 rail 重写标题时保留该类型。同一 builder 上若仍是 Persona 生成的开场段，后续模型调用可以直接复用。SDK 写回源段后，先计算拆分结果，再替换旧派生段。

标题守卫回退时保留最新原段和当前语言的执行裁决、路径权限规则（020/210），清掉依赖旧原文的派生段。关闭 Persona 时清掉全部 Persona 产物，若 SDK 已写回源段则原样保留。热重载时快照仍绑定原 builder。

回归用真实 `SystemPromptBuilder` 模拟以优先级 0 或 10 覆写原段，经 Persona 和段排序后对比提示词。同一次 invoke 内复用段对象，下一次 invoke 写回相同源正文时渲染结果逐字一致。其余用例覆盖切换语言并写回新源段后的标题守卫回退，以及关闭 Persona 时保留最新源段。若在同一次 invoke 的模型调用之间切换语言且 SDK 未写回源段，仍会复用此前生成的开场和派生段。

评审前的提交 `9bb97ec6f` 在优先级 0 覆写、标题守卫回退和关闭 Persona 后保留优先级 0 原段这三项边界测试中失败。应用修复后，使用 agent-core `1be9f866` 运行 Persona、段排序和 Composer，76 个测试通过。OA 372 离线联验使用本地模型替身，双端修复组合的 5 次复跑中，`ask_user` 续跑前后的系统消息均逐字一致。真实模型的 `cached_tokens` 仍需在线采样。
