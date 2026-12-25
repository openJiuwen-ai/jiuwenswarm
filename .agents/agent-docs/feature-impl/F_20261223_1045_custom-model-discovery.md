---
id: F_20261223_1045_custom-model-discovery
title: 自定义模型自动拉取模型列表并以手输兜底
type: F
author: huangyuzhe
author_email: huangyuzhe6@huawei.com
modules:
  - model-management
  - web-ui
files:
  - jiuwenswarm/common/config_panel/models_handlers.py
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/customModelDiscovery.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/useCustomModelDiscovery.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelNameField.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/models/ModelDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/GenerationModelConfigDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/agent/MediaModelConfigDialog.tsx
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/tests/customModelDiscovery.test.mjs
  - jiuwenswarm/channels/web/frontend/tests/modelSettings.test.mjs
  - jiuwenswarm/channels/web/frontend/package.json
  - tests/unit_tests/common/test_config_list_models.py
designs: []
design_note: 在既有 config.validate_model 上增加一种可选操作，并复用既有 ModelNameField 与下拉呈现，属局部增量，无独立设计。落点与覆盖范围两项取舍已由需求方确认，见「实际实现与开发决策」。
---

# 自定义模型自动拉取模型列表并以手输兜底：实施与决策归档

## 关联依据

- 设计：无独立设计（见 frontmatter `design_note`）。
- spec：现有 specs 未描述设置页模型对话框的模型列表拉取，也未描述 `config.validate_model` 的参数契约，本次未新增 spec；`operation="list_models"` 的契约以本文件及 `models_handlers.config_list_models_handler` 的 docstring 为准。
- 日期：2026-12-23。
- 实际实施范围：设置页三个模型配置对话框（添加/编辑模型、生成模型、多模态理解模型）在“自定义”提供商下自动拉取模型列表供下拉选择，拉取不到时保持原有手输；后端在 `config.validate_model` 上增加 `operation="list_models"`。未改动 agent-gateway、`vendors.fetch_models`、预设厂商的拉取链路及 `modelAdapters`。

## 决策归属与关系

本次为新能力，无既有维护记录。预设厂商的“拉取最新”行为由 gateway 的 `vendors.fetch_models` 及各对话框内既有逻辑承接，本次未改动，继续有效。

## 上下文与跨边界影响

- 已证实：gateway 是独立仓库 `agent-gateway`（`pyproject.toml` 按 commit 锁定），其 Web 通道只把显式白名单中的方法经 E2A 转发到 AgentServer；`config.validate_model` 与 `models.validate` 在白名单内，且二者注册同一个 handler（`config_validate_model_handler`）。
- 已证实：`vendors.fetch_models` 的实现在 agent-gateway 内，只接受预设厂商（`vendor_key` + `plan`），本仓库无法扩展。
- 跨边界数据流：前端 → gateway（原样转发）→ AgentServer `ConfigAdapter` → `config_validate_model_handler` → 目标 `{api_base}/models`。响应只包含模型 ID 列表与稳定原因串，不回传响应体；`api_key` 不写日志。
- 请求由 AgentServer 进程发出，与“测试连接”探测及实际模型调用处于同一网络位置。

## 实际实现与开发决策

1. **复用 `config.validate_model` 而非新增 RPC。** 需求方确认。新增 RPC 名须同步修改 agent-gateway 的转发白名单并升级锁定版本；复用已有方法可只改本仓库，并随当前 gateway 版本生效。不带 `operation` 的请求行为不变。
2. **失败不作为错误返回。** 拉取失败或为空时返回 `ok=True` 与 `source="unavailable"` 及稳定 `reason`，沿用 `vendors.fetch_models` 的响应形态，前端据此回退手输；原因串与 gateway 现有实现对齐，使前端既有翻译表可复用（另补 `HTTP 404 → noEndpoint`）。
3. **URL 与请求头沿用 OpenDesk 的做法**（`src/main/utils/provider-models.ts`）：`{api_base}/models`；Anthropic 且地址不以 `/v1` 结尾时补 `/v1`；无 Key 时不带鉴权头（本地推理服务常无 Key）；超时 8 秒；不跟随重定向。
4. **手输字段叠加“建议下拉”，不切换到既有 combo 模式。** 既有 combo 只在下拉选中时才提交，而自定义厂商一直是“输入即提交”（`modelStartup.test.mjs` 等依赖该行为）。因此 `ModelNameField` 的 manual 变体保持输入即提交，仅在 `showRefresh` 开启时提供下拉：输入时按输入内容过滤，展开按钮显示全部，选中才替换输入值；拉取期间用户有输入则不自动展开。该模式与 OpenDesk 的 `createModelSelect` 一致（发现结果只作建议，不覆盖已输入值）。
5. **触发时机。** 自动拉取只在“字段对自定义提供商就绪”时发生（对话框打开，或异步加载的厂商目录加载完成）且地址与 Key 均已填写。此后由离开地址/Key 输入框、进入模型输入框或点击刷新触发：离开输入框要求地址与 Key 均已填写（2026-12-23 修订，见文末）；进入模型输入框不要求 Key，以支持无 Key 的本地推理服务。逐字输入地址不触发请求。实现中发现生成模型与多模态对话框的目录为异步加载，挂载时不可用，故自动拉取改为以该就绪状态为键，而非仅挂载时。
6. **状态按连接身份隔离。** 身份 =（地址, Key, 协议）；任一变化后旧结果与旧状态不再显示，过期响应丢弃。同一身份失败后不自动重试，刷新或身份变化后再试。
7. **凭据引用在服务端解析。** 复用 `resolve_validate_api_key`，`sg://`、`exec:` 引用不会被当作 Bearer 发给提供商；编辑态透传 `model_id` 以便解析已保存的引用。
8. **覆盖三个对话框。** 需求方确认。生成模型对话框的自定义建议 = 远端列表 + 既有内置候选；仅 `openai` / `anthropic` 协议拉取，其余协议（如 modelark、dashscope）保持纯手输。
9. **文案。** 新增 3 个 key（`customModelsUnavailable`、`customModelsUnavailableWithReason`、`customModelsEmpty`），中英文同步；其余复用既有拉取文案。
10. **下拉列表的渲染位置跟随实际挂载的根节点。** 设置对话框经 `showModal()` 以模态打开，渲染到 `document.body` 的内容会被压在对话框之后。`ModelNameField` 原先只在挂载时计算一次渲染目标；手输字段是在列表到达后才切换为带下拉的形态，此前计算的结果是 `document.body`。现改为由根节点的回调引用推导（2026-12-23 修订，见文末）。

## 与设计的偏差

无独立设计。相对已确认计划的差异：计划为 2 个文案 key，实际为 3 个（增加带原因的变体，便于提示鉴权失败等原因）；`modelSettings.test.mjs` 中约束 `ModelNameField` 拉取完成后展开列表及渲染目标的源码断言，随 manual 分支与渲染目标写法的调整同步更新。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-23 / 后端新增单测及既有用例回归 | 本机 `.venv`（已 `uv sync`，agent-gateway `27ac301c` 与锁定值一致），Python 3.11.4，工作区未提交改动 | `.venv/Scripts/python.exe -m pytest tests/unit_tests/common/test_config_list_models.py tests/unit_tests/common/test_config_validate_model_mcc.py tests/unit_tests/common/test_model_error_messages.py tests/unit_tests/gateway/test_app_web_handlers.py tests/unit_tests/test_kv_cache_affinity_settings.py tests/unit_tests/test_model_resource_fixes.py -o addopts="--asyncio-mode=auto"` | 通过，404 passed（其中新增 37 个） | — |
| 2026-12-23 / 前端新增用例 | Node v22.21.1 | `npm run test:custom-model-discovery` | 通过，14 passed | 仅 jsdom，无真实网络与层叠 |
| 2026-12-23 / 前端既有用例回归 | 同上 | `npm run test:model-startup`、`test:model-reasoning`、`test:generation-model-dialog`、`test:multimodal-settings`、`test:i18n-locales` | 通过（8、19、13、25、9） | — |
| 2026-12-23 / 前端既有用例回归 | 同上 | `npm run test:kv-cache-affinity`、`npm run test:settings-panel` | 10/11、73/75 | 3 个失败断言的是本次未改动的文件（`modelReasoning.ts` 的 fixture、`settingsContract.ts` 团队字段、`settingsNavigation.ts`），为既有失败 |
| 2026-12-23 / 构建 | 同上 | `npm run build` | 通过（仅既有的大 chunk 提示） | — |
| 2026-12-23 / 差异检查 | — | `git diff --check` | 通过 | 未跟踪新文件另行检查，无行尾空白 |
| 2026-12-23 / 真实浏览器中的对话框 | headless Chrome（Playwright 1.65.2），组件与 `SettingsPage.css` 用 esbuild 打包为独立页面，提供商由桩代替（无 Key 返回 401） | 临时脚本（未入库）：选“自定义”→ 填地址 → 进入空的 Key 框 → 填 Key 并离开 → 点击下拉按钮 → 选中一项；对选项做命中测试 | 列表位于对话框内；9 个选项中可见的 6 个全部可点到，其余需滚动；选中后输入框为所选模型；整个过程仅 1 次列表请求；无页面错误 | 未连接真实提供商，未使用完整应用样式 |
| 2026-12-23 / 真实提供商手动验证 | 需求方本机 | 选“自定义”并配置真实提供商 | 修复前：状态显示“已从提供商获取 9 个模型”，点击下拉按钮无内容 | 修复后待需求方重新验证 |

### 可见行为、副作用与证据有效范围

- 用户可见结果：选择“自定义”并填好地址与 Key 后，模型输入框下方出现拉取状态；成功时出现展开按钮，进入输入框可从列表选择；失败或为空时显示原因与“请手动填写”，输入框行为与改动前一致。
- 副作用：每次触发向目标地址发送一次 `GET {api_base}/models`。
- 命中测试的对照：把同一个列表移到 `document.body` 后，9 个选项均不可点，与需求方报告的现象一致；修复后列表渲染在对话框内。

## 验证结论

- 已证明范围：`operation="list_models"` 的 URL/请求头构造、响应解析、各类失败的原因串与不泄露 Key；三个对话框在自定义下的自动拉取、下拉选择、手输兜底、重试、不覆盖已输入文本，以及预设厂商不走新请求；在真实浏览器引擎中，下拉列表渲染于模态对话框内且可见选项可点击。
- 未覆盖或未通过的承诺：修复后尚未用真实提供商在完整应用中重新验证；完整应用样式下的明暗主题外观未检查。
- 可支持的交付判断：代码、单元验证与独立页面的真实浏览器验证完成；需求方在完整应用中用真实提供商重新确认下拉可用后，方可视为完整验收。

### 覆盖与资料同步

- 已盘点并理解：设置页三个模型对话框、`ModelNameField`、`config_validate_model_handler` 及其注册路径、gateway 的转发白名单与 `vendors.fetch_models` 实现（只读）。
- 已更新：本文件及索引；前端中英文文案。未更新 AGENTS/spec/用户文档（现有资料未描述该行为）。
- 待同步：无。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 修复后未用真实提供商重新验证 | 未执行 | 下拉列表在独立页面中已验证，完整应用中的表现待确认 | 重新构建前端后走通“自定义 → 下拉选择”与“不可达地址 → 手输”两条路径 |
| 自签名证书端点 | 有意取舍 | 拉取使用默认证书校验，失败后回退手输 | 如需支持，按条目的 `verify_ssl` 处理并补测试 |
| 企业版 gateway 本地 handler 使用旧 common 副本 | 范围外 | 该操作返回 BAD_REQUEST，前端回退手输 | gateway 侧副本更新后失效 |
| 仅支持 `/models` 形态 | 与 OpenDesk 一致 | Ollama `/api/tags` 等接口不出列表 | 需要时增加解析分支 |

## 实施演进与修订（发生时填写）

### 2026-12-23 修复下拉列表不可见，并收紧连接字段的自动拉取条件

- 原结论与适用范围：首版实现中 `ModelNameField` 的渲染目标在挂载时确定；离开地址或 Key 输入框即触发拉取。
- 新证据与原因：需求方用真实提供商验证，状态显示“已从提供商获取 9 个模型”，但点击下拉按钮没有内容。原因是手输字段在列表到达后才切换为带下拉的形态，渲染目标此前已定为 `document.body`，列表被模态对话框遮挡。在 headless Chrome 中把列表移到 `document.body` 可复现同一现象（可见选项均不可点）。jsdom 用例只检查元素存在，未能发现。
- 最终变化：渲染目标改为由实际挂载的根节点推导（回调引用），已实现并有回归用例（列表须位于 `dialog` 内）。同时发现从地址框切到空的 Key 框会发出一次无 Key 的请求，对需要 Key 的提供商会闪出鉴权失败提示；现为离开地址/Key 输入框时要求两者均已填写，进入模型输入框仍不要求 Key。均已实现。
- 旧结论的效力：上述两点已被替代；其余决策不变。
- 影响与同步：`ModelNameField`、`useCustomModelDiscovery` 及三个对话框的 `onBlur` 绑定；`modelSettings.test.mjs` 中关于渲染目标的源码断言同步更新；`test:custom-model-discovery` 增至 14 个用例。
- 验证：`npm run test:custom-model-discovery` 14 passed；受影响的既有前端脚本结果与上表一致；`npm run build` 通过；独立页面的 headless Chrome 验证见上表。依赖同步后，后端 6 个测试文件 404 passed。

### 2026-12-23 按检视意见修正 Enter、拉取状态与清空 Key 后的列表请求

- 原结论与适用范围：第 4 条（手输字段叠加建议下拉并复用键盘处理）、第 6 条（状态按连接身份隔离）、第 7、8 条（凭据引用与三个对话框的接入）、第 9 条（文案 key）。
- 新证据与原因：
  1. 手输字段复用 combo 的 Enter 分支后，列表展开且首项高亮时按 Enter 会执行 `selectOption`，把用户手输的模型 ID 换成首个建议；改动前手输字段是纯输入框，Enter 没有动作。回归用例在修正前失败（期望手输值，实际为首个建议）。
  2. `useCustomModelDiscovery` 的 effect cleanup 递增 `requestId`，但不清 `inFlight`、也不阻止随后写入 `settled`。`active` 在请求在途时变为 false 再变回 true 后，effect 重跑因 `inFlight` 命中而不再发请求，原请求的响应又被丢弃，状态永久停在 `fetching: true`，刷新按钮同时被禁用。应用未使用 `StrictMode`，生产中该路径由切换提供商触发。
  3. topic 模型编辑时若清空 Key 输入框，保存会沿用已存 Key（后端在连接未变时保留原值），但列表请求不带凭据，需要 Key 的提供商返回 401。添加/编辑模型对话框在“Key 留空且连接未变”时语义相同。
  4. 状态行只识别 5 种后端原因串；响应体不是模型列表、空列表与其他 HTTP 码都显示通用文案。`customModelsEmpty` 只在 `source=remote` 且列表为空时显示，而后端对空列表返回 `unavailable` 加原因，该 key 对真实响应不可达。
  5. 生成模型对话框未传 `fetchStatusTone`，自定义拉取失败时状态行没有警示配色。
- 最终变化：
  1. 手输字段中，Enter 仅在用户用方向键把高亮移到某个建议之后才采纳该建议；否则保留已输入内容并收起列表。第一下方向键停在当前高亮项，之后逐项移动；输入内容把列表过滤为空时，方向键改为展开全部模型。输入法组合期间的按键不作为选择。
  2. 移除上述 cleanup。在途请求属于其连接身份，只在该身份为当前身份时显示，离开再回到同一连接时继续等待该请求，不重复发送。
  3. 多模态对话框与添加/编辑模型对话框在“Key 留空且保存会沿用已存 Key”时，列表请求使用同一 Key（取编辑态的初始值）。未采用为多模态对话框补传 `model_id`：topic 模型配置不是模型目录条目，没有 `model_id`。
  4. 前端补齐 `unexpected body shape` 与 `empty model list` 两种原因的映射，其余 HTTP 码显示状态码；`source=remote` 且列表为空的响应按空列表原因显示，删除 `customModelsEmpty`。后端原因串保持不变，未改为结构化原因码，理由见第 2 条。
  5. 生成模型对话框补传 `fetchStatusTone`。
- 旧结论的效力：第 4 条补充 Enter 与方向键规则，第 6 条补充在途请求不作废，第 9 条的 key 清单以本节为准（新增 `fetchReasons.remoteHttpError`、`unexpectedBody`、`empty`，删除 `customModelsEmpty`）；其余决策不变。
- 影响与同步：`ModelNameField.tsx`、`useCustomModelDiscovery.ts`、`customModelDiscovery.ts`、`ModelDialog.tsx`、`MediaModelConfigDialog.tsx`、`GenerationModelConfigDialog.tsx`、中英文文案；`test:custom-model-discovery` 增至 24 个用例。后端与 `tests/unit_tests/common/test_config_list_models.py` 未改动：检视提出该文件的 async 用例缺少 asyncio 标记，但仓库 `pytest.ini` 的 `addopts` 已含 `--asyncio-mode=auto`，按默认配置运行时这些用例会执行（37 passed）；在其开头加模块级标记会让 18 个同步用例在 `filterwarnings = error` 下报错。
- 验证：`npm run test:custom-model-discovery` 24 passed；`test:model-startup` 8、`test:generation-model-dialog` 13、`test:multimodal-model-dialog` 113、`test:multimodal-settings` 25、`test:i18n-locales` 9、`test:recommendation` 32、`test:model-reasoning` 19 均通过；`test:settings-panel` 73/75、`test:kv-cache-affinity` 10/11，3 个失败断言与上表所列相同，位于本次未改动的文件；`tsc --noEmit` 通过；`vite build` 输出到临时目录，通过（仅既有的大 chunk 提示）。真实浏览器：headless Chrome 159（Playwright 1.65.2），组件经 esbuild 打包为独立页面，提供商由桩代替，共 20 项检查通过，覆盖手输后按 Enter 保留输入、高亮项上按 Enter 保留输入、方向键后 Enter 采纳、Escape、输入法组合按键、鼠标点击，以及列表位于对话框内且可点到。未用真实提供商和完整应用样式复验。
