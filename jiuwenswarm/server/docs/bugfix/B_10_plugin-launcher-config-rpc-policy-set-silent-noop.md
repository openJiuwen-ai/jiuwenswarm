# 插件载体下 sandbox files/network 配置 RPC 返回成功但静默无效，与命令路径 N17 行为不一致

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-01 |
| 严重程度 | 中（P2：用户可感知的"保存成功"假象——既有远端沙箱的文件/网络安全边界实际未变；不造成数据损坏，但破坏 N17 的"明确拒绝而非静默无效"约束） |
| 范围 | `server/sandbox_config_rpc.py`、本文档 |
| 测试基线 | 边界行为曾在 `tests/unit_tests/server/test_sandbox_config_rpc.py`（4 例）验证通过并经 Codex 检视确认（ce04a5624）；为控制 MR 体量该文件随本 MR 精简移出，行为语义记录于本文档与 S_04 N17 |
| 关联 spec | `S_04_sandbox-lifecycle.md` N17（命令边界——本缺陷即 N17 约束在配置 RPC 入口的漏落实） |
| 检视来源 | lixiaofeng3 Codex 负责模块检视（MR !11367，P2 `plugin-launcher-rpc-policy-set-silent-noop`，2026-12-01 09:43 发布、11:01 复核仍在） |

## 现象

插件载体模式（`sandbox.launcher_type` 非空且非 `pre_deploy`）下，配置面板经 WS 的
`sandbox.files.set` / `sandbox.network.set` RPC 修改沙箱文件/网络策略：

- RPC 返回 ok、运行时副本写入成功（面板显示"保存成功"）；
- 但 `_trigger_apply("files"/"network")` → `_apply_sandbox_change` 走 box-server
  重启分支，插件模式下 runner 从未拉起（`owns_process=False`）→ 只记一条
  "跳过重启"日志即返回；
- agent 侧 `apply_sandbox_runtime_patch` 对插件路径也已显式跳过（policy 在创建
  沙箱时下发，不支持热更，见 F_01 N20/N22）。

结果：既有远端沙箱（E2B 微虚机等）的文件/网络安全边界**实际未变化**，也没有任何
重启/重建/回收动作，直到下次全量重建才可能读到新值。而同一语义操作在
`/sandbox files.allow` 等命令路径（`handlers/sandbox.py` 插件分支，N17）返回明确
"不支持"错误——**两个写入口行为不一致**。

## 根因

N17 的"policy 写操作明确拒绝"只落实在 `/sandbox` 命令入口（WS slash 命令处理），
`dispatch_sandbox_config_request` 的 `SANDBOX_FILES_SET` / `SANDBOX_NETWORK_SET`
分支没有插件载体守卫。两条写入口都通向同一个"policy 在创建沙箱时下发"的后端语义，
命令入口拒绝而 RPC 入口静默通过，是同一条不变量在两个入口的落实遗漏。

## 决策

在 `SANDBOX_FILES_SET` / `SANDBOX_NETWORK_SET` 分支前置
`_plugin_policy_mutation_error()` 守卫（内部判 `is_plugin_launcher()`）：

- 插件载体 → 返回明确错误，文案与 `handlers/sandbox.py` 的 `/sandbox files.*`
  拒绝同源（"当前沙箱后端（launcher_type=…）不支持运行时文件/网络策略变更：
  policy 在创建沙箱时下发，改配置后需重启并回收旧沙箱"），仅"文件/命令"按 RPC
  的操作对象换成"文件/网络"；
- 拒绝发生在写路径之前：不写运行时副本、不触发 `_apply_sandbox_change`（配置面板
  不会先出现成功态再被后续动作推翻）；
- 只读 get 与 `status` 语义保持放行（N17：只读不受影响）。

## 拒绝的方案

- **保留写入、仅在 `_apply_sandbox_change` 补告警**：检视人列出的最小改法，但
  "写成功 + 告警在日志里"仍给面板用户"保存成功"的假象——与 N17"明确拒绝"的
  语义不符。
- **一并拒绝 `SANDBOX_STARTUP_MODE_SET`**：检视人标注"可一并评估"。评估后不改：
  `startup_mode` 是基础配置（写 config.yaml），对插件路径同样持久有效（去掉
  launcher_type 后即生效），与"既有远端沙箱安全边界未变"的假象性质不同；
  `enabled` 则是 N17 明确支持"只切开关"的写操作。
- **在 RPC 分支内联硬编码文案**：与命令路径的文案重复两份会漂移——但两边文案
  语义对象不同（命令 vs 网络），暂不抽公共常量，靠 B_10 记录同源关系与差异理由。

## 验证

- 插件载体下 `files.set` / `network.set` 返回明确错误（含 launcher_type 与下发时机文案），
  且拒绝发生在写运行时副本之前（不触发 `_apply_sandbox_change`）；只读 get 放行；
  pre_deploy 载体不回归（照常写副本并触发生效）。以上边界曾在
  `test_sandbox_config_rpc.py` 4 例运行通过并经 Codex 检视逐条确认（head ce04a5624），
  该文件为控制 MR 体量随本 MR 精简移出，复现口径以本文档"决策"节为准。

## 已知遗留

- 配置面板（officeAce）侧对该错误的呈现形态（提示文案/禁用控件）归前端处理，
  本修复只保证 RPC 语义正确。
- 插件模式下改 policy 的正途仍是"改配置 → 重启实例 → 回收旧沙箱"，与文案一致；
  后续若提供"一键重建远端沙箱"的 RPC，可再评估放开写操作并触发重建。
