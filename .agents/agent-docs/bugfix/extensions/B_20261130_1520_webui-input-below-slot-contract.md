---
id: B_20261130_1520_webui-input-below-slot-contract
title: conversation.input.below 槽位契约漂移导致 ui.ready 无法恢复实例
type: B
author: kusanagima
author_email: kusanagima@foxmail.com
modules:
  - jiuwenswarm/extensions_v2/webui
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/extensions_v2/webui/constants.py
  - jiuwenswarm/extensions_v2/docs/features/F_07_ui-contributions.md
  - jiuwenswarm/extensions_v2/docs/features/F_08_frontend-render.md
  - docs/zh/extension/5. 【前端】前端扩展.md
  - tests/unit_tests/extensions_v2/webui/test_webui_adapter.py
  - tests/unit_tests/extensions_v2/webui/test_slot_catalog_sync.py
  - jiuwenswarm/channels/web/frontend/tests/webuiContracts.test.mjs
designs: []
design_note: 基于现有 WebUI 槽位与 ready 派发契约的缺陷修复，无独立设计文档。
---

# conversation.input.below 槽位契约漂移导致 ui.ready 无法恢复实例修复记录

## 现象与影响

页面刷新或 WebSocket 重连后，`example.webui-playground.agentserver` 在 `conversation.input.above` 的实例可以恢复，但 `conversation.input.below` 的实例不恢复；前端收到 `accepted: true`、`status: "ready"`，没有错误提示。安装或热更新后的 `extensions.v2.installed` 通知可以让下方实例短暂恢复，刷新后再次丢失，表现为时好时坏。

该问题影响所有在 `conversation.input.below` 注册 `ui.ready`、并按 `target.package_id` 过滤的插件。

## 关联设计与当前契约

- 槽位表与展示模式见 `jiuwenswarm/extensions_v2/docs/features/F_07_ui-contributions.md` 第 3.3、4.1 节。
- 前端槽位目录与挂载规则见 `jiuwenswarm/extensions_v2/docs/features/F_08_frontend-render.md` 第 3.3、4.5 节。
- 前端 `catalog/slots.ts` 自 2026-11-03 起将 `conversation.input.below` 登记为 `list`、`maxVisible: 2`；后端和文档仍为 `single`，形成契约漂移。

## 根因与修复决策

1. **前端 ready 不读取展示模式**：`WebUIHost` 挂载后调用 `notifyReady()`，`sendReady` 只发送会话、槽位、包和实例标识。`ChatPanel` 未传 `packageId`，因此首次挂载和重连时 `package_id=""`；`slots.ts` 的 `display` 不参与该请求。
2. **后端只对 list 槽位拆分 ready**：`adapter.py` 仅在 `ui.ready`、空包且 `SlotSpec.capacity == "list"` 时，按活动 `web.slot.contribution` 将目标改写为贡献包。`below` 为 `single` 时直接以空包派发。
3. **包过滤 Handler 被跳过且失败静默**：playground 的 `on_ready` 注册条件包含 `target.package_id`；空包与包名不匹配，Handler 不执行。CORE Handler 仍对 `ui.ready` 返回 `accepted=true/status=ready`，因此上层看不到失败。
4. **修复决策**：将后端 `conversation.input.below` 改为 `list`，与前端和 playground 的既有设计一致，使空包 ready 按贡献包定向派发；同步 F_07、F_08 和用户文档。前端代码无需修改。

## 回归证据与适用范围

2026-11-30，Windows 工作区，Python 3.12.14、pytest 9.2.0：

- `.venv\Scripts\python.exe -m pytest tests/unit_tests/extensions_v2/webui/test_webui_adapter.py -q --no-cov`：22 项通过。
- `.venv\Scripts\python.exe -m pytest tests/unit_tests/extensions_v2/webui/test_slot_catalog_sync.py -q --no-cov`：1 项通过。
- `.venv\Scripts\python.exe -m pytest tests/unit_tests/extensions_v2/webui/ -q --no-cov`：630 项通过，1 项跳过。
- 前端 `jiuwenswarm/channels/web/frontend/` 执行 `npm run test:webui-contracts`：179 项通过。

新增或调整的覆盖：

- 列表 ready 用例同时参数化 `conversation.input.above` 与 `conversation.input.below`，验证单包定向、多包逐包派发、部分拒绝和异常隔离。
- 新增端到端用例：空包 `ui.ready` 经真实 `WebUIRuntime` 事件链到达带 `target.package_id` 过滤的 Handler，确认目标包已被改写。
- 新增跨端槽位目录一致性用例：比较后端 `SLOT_SPECS` 与前端 `slots.ts` 的 `capacity/display`、`scope/additionalScopes` 和已声明槽位的 `max_instances/maxVisible`；Gateway 专属槽位使用显式允许列表。将 `conversation.input.below` 临时改回 `single` 时，用例会报 `display/capacity mismatch`。
- 前端契约用例显式断言 `conversation.input.below` 为 `list`、`maxVisible: 2`，固定前端侧预期。

未执行真实浏览器、Gateway 与 AgentServer 跨进程联调，也未重新加载本机已安装的 playground 副本验证实际页面恢复。

## 防错模式与资料同步

槽位的展示模式与 ready 派发策略当前由前后端两套表分别维护，且后端 `capacity` 只参与 ready 派发。`tests/unit_tests/extensions_v2/webui/test_slot_catalog_sync.py` 已对两侧目录做自动比对；新增或调整槽位时仍需同时核对：

- 后端 `SLOT_SPECS` 的 `capacity` 与 `max_instances`；
- 前端 `catalog/slots.ts` 的 `display` 与 `maxVisible`；
- F_07、F_08 与用户文档中的槽位说明；
- 至少一个覆盖该槽位空包 ready 的定向测试。

## 遗留与后续

- 检视修正：后端保留原先的实例容量，不以前端 `maxVisible: 2` 拒绝第三个实例；`list` 和按包派发 ready 保持有效。2026-11-30 Windows 定向测试覆盖三个实例送达、目录一致性与 ready 派发，11 项通过（含其他相关用例）。
- `application.entry` 仍为 `single`，`WebUIEntryHost` 也不携带 `package_id`；带包过滤的 Handler 在该槽位存在同类风险，需单独决策是否让 single 槽位也按贡献包派发 ready。
- 真实页面恢复仍需在安装 playground 的环境中刷新或重连验证；当前结论来自代码核对和受控事件链测试。
