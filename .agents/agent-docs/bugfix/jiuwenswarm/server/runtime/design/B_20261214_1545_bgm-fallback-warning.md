---
id: B_20261214_1545_bgm-fallback-warning
title: BGM 生成失败后画布静默无提示，run 仍报 completed
type: B
author: "BarakeelFanseuKamhoua"
author_email: padacobarak@gmail.com
modules:
  - jiuwenswarm/server/runtime/gateway_adapter
  - jiuwenswarm/server/runtime/design
  - jiuwenswarm/server/runtime/designer/handlers
  - jiuwenswarm/channels/web/frontend/src/features/designer
files:
  - jiuwenswarm/server/runtime/designer/music_generation.py
  - jiuwenswarm/server/runtime/gateway_adapter/designer_adapter.py
  - tests/unit_tests/design/test_music_generation.py
  - jiuwenswarm/server/runtime/designer/handlers/types.py
  - jiuwenswarm/server/runtime/designer/handlers/audio_nodes.py
  - jiuwenswarm/server/runtime/design/media_guarantee.py
  - jiuwenswarm/server/runtime/design/event_bridge.py
  - jiuwenswarm/server/runtime/design/run_coordinator.py
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerRunView.ts
  - jiuwenswarm/channels/web/frontend/src/features/designer/designerRunStore.ts
designs:
  - .agents/agent-docs/specs/jiuwenswarm/server/runtime/designer/S_01_compose-audio-edges.md
design_note: 沿用既有 run 记录与画布横幅通道，只新增可选的 warning 字段，不改动 BGM 成功路径。
---

# BGM 生成失败后画布静默无提示，run 仍报 completed

现象（Issue #8142）：设计模式点击画布上的生成按钮触发 BGM 节点时，音乐后端失败后节点退化为静音占位，run 状态仍是 completed，画布没有任何提示；用户只有播放成片才发现配乐缺失。旧实现把失败原因只写进节点文本（`music placeholder silent 8s (WARNING: ...)`），而 Web 端只在 `run.status === 'failed'` 时提示错误，占位不是失败，因此整条链路无人消费该信息。

根因：音频处理器有意把后端失败降级为静音占位（保证合成可完成），但降级事实没有结构化载体；`NodeResult` 只有 output_ref/message，运行记录里也没有 warning 字段，前端缺少可渲染的数据源。

## Manual BGM generation and automatic fallback

The reporter retested #8142 with music generation switched off. The canvas used to dispatch the request anyway. The music handler then returned a silent placeholder without a warning.

- For Generate or a cascade starting at a music node, the gateway checks the same music settings as the provider before dispatch. It returns a visible error for a disabled switch, missing provider, missing endpoint or missing credentials. The previous output stays intact.
- The check follows the registered handler and allows speech, upload nodes and reuse of a valid reference track. A full film run can still include an intentionally disabled optional soundtrack.
- An enabled but incomplete provider and a failed provider call produce a warning on fallback. The event bridge preserves the warning across subsequent nodes. A new trigger clears it and a failed run shows its error instead.

Regression coverage includes both forms of manual rerun, enabled and disabled fallback behavior, valid audio references, speech, and successful and failed provider requests.

契约：warning 的产生方目前只有 BGM 静音回退；生命周期以 trigger 为界（run_coordinator 在 trigger start 清理），节点成功后保留；前端只在 run 未 failed 时展示，failed 由 runError 单独报出。为保持兼容，`run.warning`/`warnings` 与 `NodeResult.warning` 都是可选字段，未产生 warning 的节点行为不变。

验证：`tests/unit_tests/design/{test_music_generation,test_event_bridge,test_media_guarantee,test_node_agent,test_handler_execution_dispatch}.py` 全部通过（新增「截断后去重」「member 告警传递」「failed/新 run 清空横幅」用例）；前端 `npm run test:designer-run-warning` 8/8、`npm run build` 通过。同一条画布 A/B：后端不可达时出现 `BGM generation failed: vllm-omni music request failed: ConnectError: All connection attempts failed - using a silent track` 横幅且节点回到 8s 占位，后端恢复后 12s 音轨生成、无横幅；未打补丁的版本在同样失败下画布无任何提示。

## Review follow-up

The gateway checks the registered music handler and shares the upload reuse rule with execution. The canvas translates disabled and fallback feedback while retaining provider details. The workflow fallback keeps the warning from the current trigger. Coverage includes file paths, file URIs, handler overrides and warning propagation.
