---
id: B_20261209_1555_mcp-connect-flow-single-flight
type: B
title: MCP 连接续跑流程无并发守卫，两条 connectNext 链交错静默漏连
author: gunner_heart

date: 2026-12-09
designs: []
design_note: 按既定缺陷修复队列（第二轮盲区检视批7 首项 B-M8）执行，无新增设计文档。
modules:
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/usePendingConnectorFlow.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ConnectorMarket/McpPickerDrawer.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AgentManagementPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/ExtensionPickerPanel.tsx
  - jiuwenswarm/channels/web/frontend/tests/pendingConnectorFlow.test.mjs
---

# MCP 连接续跑流程无并发守卫

## 现象与影响

专家编辑器等处的 MCP 选择抽屉里，对未连接的 MCP 卡片点「连接」后，在连接请求在途（或停在凭据/CLI 授权弹窗）时点另一张卡的「连接」，两条连接续跑链并发交错：后发起的链把共享的 queue 与授权弹窗状态顶掉——前一条链等在弹窗里的连接器从此没人管（弹窗被换成另一张卡的）；若前一条链先收尾，`onAllConnected` 还会被提前打出，调用方据此认为"全部连完"而名单里的连接器实际没有连上。症状是部分 MCP 静默未连、授权弹窗内容漂移、收尾回调多打。

## 关联设计与当前契约

`usePendingConnectorFlow` 是「专家与插件装备-前端接口_v2.md §1.6.2 连接续跑」的前端实现：对一组 pending connector 名单串行调 `mcp.connect`，遇到 credentials_required/auth_required 弹对应弹窗，成功后继续下一个，全部连完调 `onAllConnected`；硬失败/用户取消走 `onAborted`（2026-08-31 修死循环时引入，调用方据此清驱动 effect 的 pending 名单）。该 hook 被 8 处复用：McpPickerDrawer（专家编辑器/插件创建页）、PluginDetailPage（安装/重连）、ExtensionPickerPanel、AgentManagementPanel（安装/重连）、MarketplacePage（卡片快速安装）。契约不变，本次只给 `start` 增加单飞语义：流程在跑时返回 `false` 并拒绝新链。

## 根因与修复决策

根因：`start()` 没有任何在途检查，而并发窗口真实存在——抽屉的连接按钮只 disable 自己那张卡（`connectingId === mcp.id`），await 窗口内其余卡片的连接按钮可点；hook 内部 `connectNext` 链之间共享 `queue`/`tokenTarget`/`authTarget` 状态且互相覆写，没有任何互斥。

修复决策：守卫放在 hook 内部而不是各调用点——8 个调用方里自动触发方已自带在途守卫或按钮禁用（MarketplacePage/ExtensionPickerPanel/AgentManagementPanel 的安装续跑为 effect 驱动带 `!flow.active` 守卫；PluginDetailPage 的重连按钮为 onClick 驱动但 `disabled={reconnectFlow.active}` 覆盖全部在途窗口），唯一单点收口就是 hook 自己。用 `flowBusyRef`（ref 而非 state，不依赖 React 批处理时序）标记在途：`start` 在途时返回 `false`；终结点（连完/硬失败/取消）复位 ref。McpPickerDrawer 侧配合两件事：`connectingId` 只在 `start` 返回 true 时点亮（否则被拒绝的卡片会卡在「连接中」直到别的链收尾）；一条链在途时其余卡片的连接按钮禁用（`connectFlowInFlight`），把静默拒绝变成可见的禁用态——禁用按钮文案同切「连接中」（2026-12-10 用户反馈：灰着一块「连接」没有解释，会被当成渲染故障；busy 转圈只留给真正在连的那张卡）。

检视回应（2026-12-10，两条 Medium）：①「成功收尾后守卫释放」此前只被用例 3 的硬失败分支间接覆盖，用例 1 在成功收尾断言后补一次 `start(['B'])` 断言返回 true——防止未来回归只在 abort/cancel 分支复位、成功收尾后其余卡片连接按钮永久禁用。②「拒绝分支对调用方是空转」的原结论不完整：AgentManagementPanel.handleReconnect 与 ExtensionPickerPanel.handleReconnectPlugin 这两个用户点击入口在 `start` 之前就写「本次请求归属」指针（`reconnectFlowTargetRef`/`connectingPluginIdRef`），`start` 被拒时指针残留，会被在途链的收尾回调错位消费——refreshAfterReconnect 刷错专家、loadPluginDetail 刷错插件、busy 指示漂移、AgentManagementPanel 的 busy 因 finally 的 `ref.current !== id` 判定永不释放。两个入口均改为 `start` 被接受后才写指针（被拒 = 安全空转，AgentManagementPanel 的 busy 由既有 finally 判定自动释放）。

检视回应第二轮（2026-12-10，CR-001/P2 + 3 条建议级）：①`handleReconnectPlugin` 空名单放行 `start([])` 的时序缺口——hook 的空名单路径不经过任何 await，`connectNext([])` 在 `start` 返回之前同步命中收尾分支（onAllConnected 同步触发），指针写入落在链终结之后，收尾闭包读不到本次请求（可用性回归：旧代码至少刷新一次详情）且残留指针被后续链错位消费。修复 = 对齐 AgentManagementPanel 的空名单口径，`start` 前 `pending.length === 0` 直接返回；hook 层补第 9 用例固化「空名单同步收尾」契约。②测试基建 `mountProbe` 与 `mountFlow` 复制同一段 store 播种——抽 `seedConnectorStore` 共用。③B 文档 modules 改目录级（与仓内其余 B 文档口径一致，消除索引文件级伪分节）。PluginDetailPage:283 的 onClick `start` 未消费返回值经核实不可达（按钮 `disabled={reconnectFlow.active}` 覆盖全部在途窗口）且无指针写入，维持现状不改码。

## 回归证据与适用范围

- `npm run test:pending-connector-flow`（tests/pendingConnectorFlow.test.mjs，9 用例）：原 4 用例（硬失败中止/第二连接器失败/全部成功/Hub 先装后连）全绿不回归；新增 5 用例红绿双向——红证（stash 两个源文件打基线）：并发 start 拒绝、弹窗窗口拒绝+取消重启、串行完成/硬失败后守卫释放、抽屉源码守护共 4 红；修复后 9/9 绿。检视回应后用例 1 追加成功收尾释放断言（守护未来「成功终结点漏复位」回归；对修复前代码该断言天然通过，不涉红绿翻案）、新增空名单 `start([])` 同步收尾契约用例。
- 回归：`test:agent-management` 110/111（唯一红为上游既有：teamSkillSelectionActive 守卫正则漂移，stash 复核与本改动无关）、`test:enabled-extensions` 2/3（stash 复核基线同红：快照断言未含上游企业预置功能新增的 preset_mcp_applied 字段，与本改动无涉）、`test:i18n-locales` 8/8、`npx tsc --noEmit` 0 错误。
- 适用范围：effect 驱动方（MarketplacePage / ExtensionPickerPanel / AgentManagementPanel 安装续跑）行为不变；用户点击入口 AgentManagementPanel.handleReconnect / ExtensionPickerPanel.handleReconnectPlugin 的拒绝分支从「残留请求指针」变为「安全空转」（指针只在 start 接受后写入），后者的空名单从「同步收尾顺带刷新一次详情」变为「直接返回」；PluginDetailPage 重连按钮已有 disabled 守卫，行为不变；用户可见变化在 McpPickerDrawer——一条连接链在途时其余卡片连接按钮禁用且文案显示「连接中」，连接完成/中止后恢复。
