# 后端包管理协议

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 / 编号 | spec / S_02 |
| 最近修订 | 2026-12-29 |
| 所属模块 | `extensions_v2/management/adapter.py` |
| 特性依据 | [F_09](../features/F_09_backend-management-requests.md)、[F_10](../features/F_10_management-failure-recovery.md)、[F_35](../features/F_35_system-plugin-recovery.md) |

门面契约沿用 [S_01](S_01_extension-management-facade.md)。

## 1. 请求

沿用 `AgentRequest` / `AgentResponse`，由已有认证、用户路由和 E2A 链路传递。

| 方法 | params | 行为 |
| --- | --- | --- |
| `extensions.v2.query` | 可选 `package_id: str`。冲突查询传 `conflicts: true` 或 `conflict_groups: true`，可带 `locale` | 查询全部、单包、待处理冲突快照或供弹窗使用的分组结果 |
| `extensions.v2.catalog` | `scope: "catalog" \| "mine"`；接口 2.0 的过滤、搜索、排序与分页参数见 [S_21](S_21_system-plugin-list-api.md) | 列出预设包、Hub 包或已安装包 |
| `extensions.v2.show` | `package_id: str`，可选 `version: str` | 返回一个包的详情投影；指定版本时优先返回该版本的 Hub 详情 |
| `extensions.v2.install` | `paths: list[str]`，非空，每项为现有 ZIP 文件的绝对路径 | 安装 ZIP 扩展包，拒绝目录；同标识的新版本保留旧版本并切换生效，已存在的同版本（含组合包）以 FAILED Report 返回 `PACKAGE_EXISTS` |
| `extensions.v2.install` | `package_ids: list[str]`，可选 `version: str` | 按包 ID 从本地预设或 Hub 安装；目标版本已生效时幂等，换版本时保留旧副本并切换生效；Gateway 域包等待宿主加载结果，加载失败以 FAILED Report 返回并保持原版本生效 |
| `extensions.v2.import` | `path: str`，现有 ZIP 的绝对路径，可选 `inspect: bool` | 由 AgentServer 受理并按 `package.domain` 处理。设置 `inspect: true` 只检查并返回包 ID |
| `extensions.v2.uninstall` | `package_id: str`，可选 `version: str` 和 `locale`。批量传 `package_ids: list[str]`，见 [S_21](S_21_system-plugin-list-api.md) | 不带 `version` 时卸载所有版本。带 `version` 时只删除指定的独立副本，保留其他版本和同名组合包成员的文件 |
| `extensions.v2.reload` | `package_id: str`，可选 `version: str`（仅组合包） | 从安装副本热重载，不先卸载；指定版本时只处理该版本，未生效版本为空操作；独立插件携带 `version` 返回 `INVALID_PARAMS` |
| `extensions.v2.set_enabled` | `package_id: str`、`enable: bool`，可选 `version: str` 和 `locale`。批量传 `package_ids`，见 [S_21](S_21_system-plugin-list-api.md)。处理冲突时增加 `issue_id`、`conflict_action: disable \| uninstall` 且 `enable=false` | 保留副本，启用或禁用插件。冲突选择经稳定 ID 复核后关闭或卸载所选版本并重新检测 |
| `extensions.v2.set_enabled` 处理循环依赖 | `cycle_id: str`、`enable: false`、`uninstall_ids: list[str]`，可带 `locale` | 复核整组，卸载明确勾选的版本，关闭其余受影响的可操作插件。空列表只关闭，不卸载 |
| `extensions.v2.file.list` | `package_id: str`，可选 `version: str` | 列出包内可预览文件树；已安装版本读本地副本，指定版本时读该版本副本 |
| `extensions.v2.file.read` | `package_id: str`、`path: str`，可选 `version: str` | 读取一个可见文件；可预览文件返回内容，不可预览文件返回下载地址；已安装版本读本地副本，指定版本时读该版本副本 |

包标识沿用 Core 约束：1～128 个字符，首位为英文字母或数字，其余可包含英文字母、数字、点、
下划线和连字符；不含空格与 `..`，不以点结尾，也不使用 Windows 保留名。未知参数拒绝，不接受自建
Plan 或修改安装目录的参数。
外部安装请求先校验绝对路径、`.zip` 后缀和文件类型，再交给 Core 校验归档、manifest 与依赖。
此限制只在外部请求入口生效；启动通过 `load_installed()` 加载安装目录内的解压副本，不受影响。
组合包由宿主容器层安装；成员的 `requires.host` 与独立包使用同一 Core 版本规则。合法且准备启用的成员若宿主版本不符，进入待处理冲突，暂不复制副本。

启动时只接受启动快照中的安装根。运行中直接复制目录不触发加载，也不出现在查询或“我的扩展”中。合法安装先完成清单、身份、入口文件及宿主域校验，再由 Core 检测启用冲突。若发现冲突，整批候选暂存于安装目录外，请求返回 `pending_conflict` 与 `pending_package_ids`。候选此时不算已安装。处理成功后提交暂存副本并重新检测。关闭包只校验基本合法性，不导入代码，重新开启时完整检查。冲突快照提供稳定 `id`、涉及包、可关闭选项和本地化 `message`，原因不带内部错误码。前端连接和重连后主动查询，弹窗不能忽略或取消。后续新增扩展能力若涉及冲突检测，应复用 Core 检测、诊断快照和当前处理协议。

Gateway 仍汇总原始冲突。涉及多个插件时，前端再用 `conflict_groups=true` 向 AgentServer 查询。只针对已有问题，用选定版本的清单说明循环。已关闭的插件可用于解释相互依赖，单独存在时不触发检测。WebUI 与后端分开分析，AgentServer 和 Gateway 可以组成同一个循环。普通单向依赖、依赖自身和旧客户端的单项操作沿用原协议。

一组循环只显示一次。`cycle.members` 列出环内插件，`packages` 还包括因此无法启用的直接、间接依赖方。`cycle.dependencies` 给出真实依赖方向，`versions`、`states` 和 `retained` 说明目标版本、当前状态和保留的运行版本。已关闭、正在运行和只读的副本不能出现在 `options` 中。只尝试开启一个时，只能取消本次开启或卸载该版本。切换版本失败后仍可使用旧版的插件不受影响。

关闭或卸载已安装的 Gateway 独立副本后，保留其他正在运行的副本。若无运行副本，先尝试让唯一可用的同版本副本接管。仍无生效副本时，关闭同一插件的其他备用独立版本，保留待处理、待卸载和失败记录。同版本副本接管时必须保留原副本的 `uninstalling` 标记，直到 Gateway 完成卸载。

AgentServer 持锁重新生成分组，按组 ID 拒绝过期选择，校验全部卸载对象后再执行。一次处理完毕后才复检和恢复。独立循环分开处理。卸载按组合包 ID、版本和是否为新安装去重。组合包恢复安装按实际开关计算依赖顺序，关闭成员不参与排序，未受影响的成员可以继续加载。

待处理安装同时返回 `pending_packages: [{package_id, version, operation_id}]`，操作 ID 与本批暂存副本一一对应。用户卸载暂存候选后，快照的 `cancelled_operations` 保留最近 1024 个取消标识，让其他客户端结束等待。

按 ID 批量安装时，先去掉完全相同的请求 ID，再按请求位置关联每项的来源和结果。WebUI 依赖可以改变安装顺序，返回的 `reports` 和 `bundles` 仍按原请求顺序排列。同一安装目录的不同别名保留各自的结果。如果它们请求开启同一副本且存在冲突，`pending_packages` 中对应的项共享同一个 `operation_id`。

企业版不发布 WebUI 界面扩展。启动检查和后台恢复保留 WebUI 安装记录、暂存副本和待开启请求，不设置 WebUI 启动阻塞标记。切回个人版后再检查和恢复。AgentServer 和 Gateway 的冲突检测仍生效。

前端先检查本次操作是否取消，再逐个核对安装目标。仍在 `options` 中的独立插件或 `bundles` 中 ID 和版本均匹配的组合包继续等待。仅在 `packages` 中作为依赖出现的插件不受此限制。其余目标通过本机 `show` 返回的 `versionStates` 检查指定版本。所有目标均为 `active`、`standby`、`disabled` 或 `partial` 时完成，任一目标为 `failed` 或 `uninstalling` 时报告失败。其他冲突不影响本次结果，旧版本卡片也不能证明目标版本已安装。

冲突快照可携带 `package_names` 展示名称。选项缺失、为空或不属于涉及包时拒绝该次快照并重试。较旧查询响应不得覆盖处理后的状态，断线或处理期间禁止重复提交。启动暂停期间不执行组合包恢复，不把尚未加载的成员标成失败；重放取消或异常时保留暂存，只清理本轮已处理的候选。运行期检测优先使用实际生效版本，跨宿主新增依赖从共享安装记录获取，不重新扫描目录。

启动计划中有符合版本要求的跨进程依赖时，宿主默认最多等 300 秒，让另一进程完成加载。运行中开关插件不进入这段等待。开启时先检查目标版本，发现冲突立即返回 `pending_conflict`，不提前改写启用状态，也不等待 Gateway 加载回执。正常开启 Gateway 独立插件后，等待加载回执的上限为 30 秒，配置更短时按配置执行。

组合包先在临时副本中预检所有成员。弹窗根据 `bundles[成员 ID]` 的 `name`、`id`、`version` 和 `staged` 说明本次操作的范围。关闭只影响选中成员，其余成员重新检查。卸载会删除所示版本的整个组合包。若正在安装新包，则只取消该版本的本次安装。用户在同一个弹窗中做选择，点击卸载后直接执行。新用户复制工作区的状态准备规则见[冲突检测设计](../designs/system-plugin-conflict-detection.md#4-复制用户目录后如何恢复插件状态)。

`install`（路径和包 ID 两种形式）及 `import` 接受可选 `locale: "zh" | "en"`，默认中文。任一宿主的共享 `startup_pending` 为 true 时，拒绝实际安装，返回“请先处理启动时发现的插件冲突。”或对应英文，不附 `code`。参数校验后即拒绝，不下载、不改安装记录、不添加候选；上传信息预览 `inspect=true` 不执行安装。管理器和暂存提交继续复核共享状态。启动扫描不使用旧暂存候选满足依赖，处理选择也不修改同 ID 的旧候选；三域启动完成后，候选独立重新检测再恢复。启动失败或中断保留状态；普通运行期安装冲突不阻止新的合法安装。完整顺序见[冲突检测设计](../designs/system-plugin-conflict-detection.md#22-启动与新安装的先后顺序)。Web 命令收到 `pending_conflict` 时提示先在弹窗处理，不将空安装报告解释为安装失败。

选择已安装版本时，直接重新启用该版本目录，不重新导入文件。已迁移的工作区只更新安装记录中的开关，不改写 `manifest.json`。安装记录保留原内容摘要；从外部导入相同 ID、相同版本但内容不同的系统插件时，仍拒绝安装。

已迁移工作区按版本保留组合包成员的开关。整包关闭和切换版本只停止运行实例。重开时跳过明确关闭的成员，不为这些成员返回成功回执。明确启用或按 ID 切换到成员全关的版本时，返回组合包级失败并保留当前运行版本。切换失败时保留原有安装副本，冲突处理后重试也遵守这一规则。

启用组合包时，如果用户在冲突弹窗中关闭了最后一个可启用的成员，冲突处理结果仍为 `resolved: true`，同时在 `reports` 中返回该组合包的启用失败回执。宿主清理本次候选，保留原有副本和开关，后续查询不再重试这次启用。通过路径安装或导入 ZIP 时，如果所有成员都已关闭，宿主保留已安装的副本，组合包状态为 `disabled`，并返回一条组合包级失败回执说明未能启用。
切换时保留目标版本的来源和市场资源 ID。
AgentServer 域插件在禁用或卸载时仍有在途调用，管理器会返回 FAILED Report，`error.code` 为
`EXTENSION_PACKAGE_BUSY`，包状态不变、可重试；界面按该 code 展示运行中任务的提示，不直接显示 Core 的英文模板。
旧记录没有原内容摘要时，切换版本不会将安装副本当前内容记作原摘要；外部导入仍与现有安装副本比较，不能据此确认原始 ZIP 的内容。

`extensions.v2.import` 只接受已存在的绝对 ZIP 文件。Gateway 仅透传，安装形态复用
`extensions.v2.install` 的单路径请求。检查形态只解析归档并返回包 ID，不安装插件。

WebUI 域发布 `webui/current.json` 和各次发布的 `index.json`。资源 URL 沿用发布编号、包 ID、版本和
`assets/` 相对路径。版本语义由 Core 校验，浏览器保留包和依赖的版本原文，只检查版本能否作为单个非隐藏路径段。
Web 服务在发布锁内核对请求索引与当前已提交索引的包版本、激活代次、资源路径和摘要，
再从本次选中的普通或内置安装目录读取对应文件。同 ID 的普通副本不能代替内置资源。只有摘要一致的字节才可返回，资源响应要求回源。
当前仍启用且代次相同的包可继续使用旧索引中的资源 URL。停用、换版或卸载后，失效代次的资源 URL 返回 404。
发布目录保留历史索引与已有文件，HTTP 资源读取统一使用受管安装副本。

Gateway 将 V2 管理请求转发给 AgentServer，并据共享安装记录同步自己的插件运行时。独立插件支持
`agentserver`、`gateway` 和 `webui` 三个域。组合包成员支持 `agentserver` 和 `gateway`。

普通 WebUI 独立包由安装记录决定选中版本和开关。首次安装默认开启，清单中的旧 `enable` 不覆盖用户的选择。操作和恢复都不改清单。WebUI 只能依赖本域的有效版本，可以依赖只读的内置 WebUI 插件。启动、路径或 ID 安装、上传和重新开启都调用 Core 检查宿主版本、缺少依赖、依赖未开启、依赖版本不符和循环依赖。无效清单或入口按安装或加载失败处理。

启动时，WebUI 冲突和受影响的依赖者不进入发布清单，其他插件正常发布。运行时先用选中版本检查，再提交开关。冲突选择由 AgentServer 按版本处理，Gateway 汇总查询结果。混合批次统一暂存，WebUI 按依赖顺序发布。升级冲突时，旧版继续使用。卸载待安装版本取消本次安装，卸载已安装版本删除指定副本。

仅当依赖已被选中、版本满足且正在发布时，才在后台等发布结果。旧版程序留下的等待记录在下次启动时重新检查。主动关闭插件也会关闭待升级版本，冲突弹窗只关闭选中的版本。用户选择关闭后，补齐依赖不会自动开启该插件。
对仍有安装副本且已禁用的 WebUI 包执行 `reload` 时，返回成功并保持禁用，不写安装记录或重新发布。等待依赖和加载失败的包不适用此规则。
发布失败时沿用此前已提交的索引。重载、发布声明或资源内容改变时更新受影响包及其依赖者的激活代次。
工作台在首次连接、重连、本地管理操作结束或进入其他栏目时检查当前清单。浏览器加载索引中的页内包。
浏览器应用完整索引时，按依赖顺序的逆序立即注销已移除包的回调，撤销其宿主操作权限。旧回调可以收尾，不再阻塞其他包的加载。
仍在完整索引中的包正常重载时，保留原有的在途调用保护。开场阶段只加载选中包及其依赖，不能据此判定其他包已被移除。

工作台读取 `webui/current.json` 时可用 `Prefer: wait=15` 等待首次发布。Python Web 发现尚未发布时监听发布文件变更，并在发布锁内读取已提交的清单。桌面读取还须满足本轮启动标识。等待窗口结束仍未发布时返回 204，工作台可继续等待。已提交的空清单有独立的索引地址。

直接操作、处理冲突和后台重试共用发布通知。WebUI 域包提交发布并释放锁后，AgentServer 通过已有推送通道向曾上报 `ui.ready` 的 WebSocket 连接发送
`webui.publication.changed`，同一连接只发一次。浏览器收到事件后重新读取 `webui/current.json`，以已提交的清单决定挂载内容。
仅暂存、等待依赖、重载已禁用的副本或发布失败时不发送该事件。浏览器晚连接或重连时，以重新查询到的清单同步状态。

插件作者可从[页内 WebUI 插件入门](../../webui/README.md#编写页内-webui-插件)开始。

### 1.1 详情与文件投影

展示信息统一取 manifest 的 `display`，见 1.3。`readme` 分别取包根 `README.md` 与 `README_EN.md`；
两者都编码为 `{zh, en}`，单一语言缺失时回落到另一语言。
本地 `preview` 取包内固定的 `assets/preview.png`。详情响应仅返回签名下载地址，界面通过 HTTP 加载原图。
文件缺失、超过 5 MiB、文件本身为符号链接或解析后位于包目录之外时，本地预览为 `null`。
关联 SkillHub 的包缺少可用的本地预览时，可使用 Hub 返回的预览地址。
`display.events` 每项为 `{name, description: {zh, en}}`，只用于详情页展示，不参与加载校验。

文件树和文件读取复用 AgentServer 的包预览能力：只列非隐藏文件和目录，`previewable` 覆盖
`.md`、`.mdx`、`.json`、`.py`、`.pdf`，拒绝绝对路径、`..`、隐藏段和符号链接，单文件预览上限 1 MB。
可预览文件按既有方式返回脱敏文本，PDF 返回短时 `download_url`；不可预览的可见文件不返回内容，
`content` 为 `null`：文本文件按 UTF-8、UTF-16（含 BOM 及可判定的无 BOM 文本）、GB18030 等编码识别并先脱敏，
再返回 `text/plain;charset=utf-8` base64 data URL（本地文本超过 1 MB 拒绝）；无法判定为二进制且无法解码的
文本内容拒绝读取，不回退原始字节；二进制文件在本地副本返回指向该文件的短时 `download_url`，在 Hub
压缩包预览返回 `application/octet-stream` data URL（受 1 MB 上限约束）。未安装的 Hub 系统插件若 files 接口未返回
文本内容，则回落到 Hub 压缩包按同样规则读取并返回下载载荷；目录树不展示 `__pycache__` 等不可见路径。
Gateway 不实现本地读取，`files` 与 `file.read` 始终转发给 AgentServer，各域共用同一包源解析入口。
已安装副本（含 Gateway 域）优先于 Hub 预览；只有未安装的版本才回落到 Hub 资源。

### 1.2 manifest 字段

| 字段 | 必填 | 消费方 | 说明 |
| --- | --- | --- | --- |
| `schemaVersion` | 是 | Core | 固定为 1 |
| `package_type` | 是 | Core | 固定为 `extension` |
| `package.id`、`package.version` | 是 | Core | 包标识与版本 |
| `extensions[]` | 后端域 | Core | `id`、`runtime=backend`、`module`；模块文件须位于包内。WebUI 独立包省略此字段 |
| `package.domain` | 独立包、组合包成员 | Core / 宿主 | `gateway` 归 Gateway，`agentserver` 归 AgentServer。`webui` 由 WebUI 发布器处理，仅支持独立包 |
| `is_bundle`、`members[].path` | 组合包根 | Core / 宿主 | 根声明 `is_bundle: true` 和成员相对路径，不声明 `package.domain` 或 `extensions`。各成员独立声明后端运行域 |
| `frontend` | WebUI 域 | WebUI 发布器 | `entry` 指向包内 `assets/` 下的 `.js` 或 `.mjs` |
| `enable` | 否 | 宿主兼容旧清单 | 仅在首次迁移旧工作区时作为开关来源。新包不需要此字段，安装和切换不补写。用户开关保存在安装记录的 `enabled` |
| `expose` | 否 | 宿主 | 本地预设扫描用；为 `true` 才出现在本地插件广场 |
| `display` | 否 | 宿主 | 展示信息，字段见 1.3 |
| `ui` | 否 | 宿主 | 槽位贡献，见 [F_07](../features/F_07_ui-contributions.md) |
| `client` | 否 | Gateway | `requestBindings`，安装激活后随 client.declarations 下发 |

Core 解析并校验 `package.domain`；`expose`、`display`、`ui`、`client` 等宿主字段由宿主从生效记录的包根读取原始文件。

包作者的填写示例、README 写法与自检项见 [系统插件包开发指南](../designs/system-plugin-package-guide.md)。

### 1.3 display 字段

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `name` | 否 | `{zh, en}`，卡片与详情页标题；缺省回退包 ID |
| `description` | 否 | `{zh, en}`，卡片简介 |
| `tags` | 否 | 双语文本数组，渲染为卡片标签 |
| `avatar` | 否 | 包内相对路径。PNG、JPEG、WebP 最大 1 MiB，SVG 最大 64 KiB |
| `details` | 否 | `{zh, en}` Markdown，详情页“内容详情” |
| `events` | 否 | `[{name, description}]`，详情页“依赖事件” |
| `category` | 否 | 分类标签；列表分类过滤与 facet 使用，缺省为空并归入“其他” |

本地插件的列表与详情通过签名下载地址加载 PNG、JPEG 和 WebP 头像，SVG 以内联数据地址返回。
每页内联 SVG 地址合计不超过 512 KiB，按展示顺序计入，未分页时按整份列表计算。
文件超限或当前头像超过本页剩余额度时，`avatar` 为 `null`，界面显示默认头像。插件安装和列表条目数不受影响。

界面文案统一使用 `{zh, en}` 对象，单语字符串按双语同值处理；声明与消费不再有其它文案来源。

## 2. 响应

保留原 `request_id`、`channel_id`、`metadata` 和 `agent_ref`；路径编码为字符串，元组编码为数组。

| 场景 | ok | payload |
| --- | --- | --- |
| 查询完成 | true | `state`：active、installed、installed_packages、inflight、published、packages、package_ids |
| 列表完成 | true | `packages`：卡片数组 |
| 详情完成 | true | `package`：卡片字段加 `details`、`readme`、`preview`、`events` |
| 文件树 | true | `tree`：`{path, type, size?, previewable?, children?}` |
| 文件内容 | true | `{path, content, download_url?}` |
| 取得写操作结果 | true | `reports`：Core ActivationReport 数组 |
| 方法或参数错误 | false | `code=INVALID_PARAMS`、`error` |
| 本地及 SkillHub 查无该包 | false | `code=PACKAGE_NOT_FOUND`、`error` |
| 门面尚不可用 | false | `code=EXTENSION_MANAGER_NOT_INITIALIZED`、`error` |
| 调用抛错 | false | `code`、`error`，不得伪造成功 Report |

Report 字段沿用 Core，`error` 编码为 `{code, message, params}`，不发送 StatusCode 枚举对象。
正常失败 Report 不补查、不重试。写操作抛错且未取得 Report 时返回 `outcome=unknown`；
核对成功附 `state`，核对失败附 `query_error`，原始 `code` 和 `error` 保留。
查询到当前状态不表示原操作成功，不补发 Report。查询请求失败不递归核对，取消继续传播。

关闭或卸载前已确认存在运行中的依赖方时，操作直接被拒绝。单项请求按 `locale`（默认 `zh`，可选 `en`）提示用户先关闭哪个插件，省略错误码。普通操作附带当前状态或查询失败原因，不标为 `outcome=unknown`。弹窗处理请求只返回提示，保留待处理问题。

安装响应另含 `installed_packages` 数组，各项为
AgentServer 的运行记录为 `{package_id: str, version: str, install_path: str, generation: int}`。
只收录本次成功 Report 对应的生效记录，包 ID 和 generation 均须匹配。WebUI 安装成功时返回安装记录中的
`package_id`、`version` 和 `install_path`，它的浏览器激活代次通过发布索引提供。
`install_path` 是目标 AgentServer 上的实际安装绝对路径，来自记录的 `root`；不是最初的来源路径。
未取得匹配记录时不伪造目录，原始 Report 仍保留。失败 Report 不产生安装成功提示。

AgentServer 在后端插件包进入可重新就绪状态后，将本次 `SUCCESS` 包 ID 通知曾上报 `ui.ready` 的连接。
安装和成功启用由公共管理适配器发送；热重载由旧代际的视图清理回调在下发 `webui.render.clear` 后发送，避免异步 clear 擦掉新视图。
网页 `/extension install`、本机 CLI 和其它调用该适配器的入口共用安装通知，CLI 不重复通知。
前端收到 `extensions.v2.installed` 后，为仍挂载且允许 ready 的槽位重新发送 `ui.ready`，无需手动刷新页面。
单条通知中重复的包 ID 只处理一次。同一会话连续收到安装或重载通知时，每条通知都要触发对应的刷新。
安装完成、成功启用和热重载清理完成后，`extensions.v2.installed` 都表示指定包需要重新发送 `ui.ready`。
Gateway 下发该事件时保留完整结构，包括 `package_ids` 和 `session_id`（应用级通知为空字符串），
不得按聊天消息只提取 `content`；通知继续按 `metadata.ws_id` 定向发送。
安装和成功启用响应的 `ui_notified` 表示通知是否送达；未连接或通知失败时为 false，不改变成功 Report 和 `ok`，不回滚已成功的操作。
热重载的代际释放与通知在成功 Report 返回后异步执行，因此 reload 响应不承诺该通知已经送达。
失败包不加入通知；全部失败时不发送通知。通知送达不等于插件自身渲染或业务验收通过。

查询的 `state` 另含 `installed_packages`，各项为 `{package_id, version, domain, install_path}`。
按 ID 查询只展示已接纳的副本。Core 按 ID 检查目录时可能先遇到运行中手工复制的异域包。此时 Swarm 核对安装记录和共享报告，保留实际归属错误。对未接纳的目录，从已过滤的全量结果中只取目标 ID 的状态、目录、在途调用和已发布处理函数。该规则仅用于查询。
`domain` 从安装副本读取，清单不可读时为 `null`。WebUI 的 `query` 将选中副本的依赖编码到 `requires`，
以包 ID 为键，以版本范围为值。`{}` 表示没有依赖，`null` 表示选中副本的清单无法读取，该行带有错误原因。
ID 和版本从安装副本的 `manifest.json` 读取，路径取实际安装根，不执行包代码；因此未生效的副本也可以展示 ID。
组合包成员位于 `<store>/<bundle_id>/<version>/plugins/<member>`，没有独立的版本段，只能按 manifest 取得身份。
generation 保留为内部校验字段，不出现在命令结果中。目录和详情投影还提供 `enabled: bool`：
已安装但禁用的系统插件仍出现在“我的扩展”，并显示开关；只对系统插件展示该开关。
已迁移工作区用安装记录的 `enabled` 表示用户选择。后端的 `active` 反映运行时是否激活，WebUI 的状态由发布流程写回安装记录。安装来源中的历史值不能覆盖当前选择。

### 2.1 系统插件还原记录

还原记录由当前程序启动的独立本机恢复进程维护。每次启动在加载插件前追加一条 `startup` 记录；启动加载不是
逐包记录。安装、卸载、启用、禁用和还原成功后各追加一条记录，所有启动之间共最多保留最近 50 条。每条记录包括
`id`、`timestamp`、`action`、本次操作的 `package_ids` 及该时刻的系统插件启用状态。独立页以存档点时间作为
记录主标题，并以操作内容作为副标题；初始时不展开记录，一次只展开一条，再次点击已展开的记录会收起详情。展开详情时，
独立页通过本机预览接口按当前受管安装目录计算执行还原后的包 ID、版本和启用状态：快照中已有但当前目录已删除的包不展示，
快照中不存在但当前仍安装的包展示为禁用。每条记录左侧是单选还原目标；页面右上角的还原入口在未选择时禁用，选择后启用。
预览状态与实际还原结果一致。

设置内的恢复页保留当前聊天 URL。直接访问 `/system-plugin-recovery` 时，Web 服务通过同源反向代理返回独立恢复页。
恢复页、存档列表、预览和执行还原均可独立于聊天前端、扩展管理 RPC、AgentServer 和 Gateway 工作。
代理只能连接启动器登记的 `127.0.0.1` 随机端口，并由 Web 服务控制上游路径和回环 Host。子进程令牌只用于内部转发，
不出现在远程浏览器的 URL 和 HTML 中。

个人版 Web 未设置 `JIUWENSWARM_REMOTE_RECOVERY_PASSWORD` 时，远程同源 `GET` 和 `HEAD` 可读取恢复页、恢复入口、存档列表和预览。
通过 IP 地址或域名访问时，远程同源 `POST /system-plugin-recovery/api/restore` 均可执行还原。能访问恢复入口的客户端可发起还原并请求重启，
部署应限制入口的网络可达范围，或设置恢复密码。设置密码后，远程读写均须由同机 HTTPS 代理接入，并通过独立的 HTTP Basic 校验。
代理保留公网 `Host`，覆盖 `X-Forwarded-Proto` 为 `https`。用户名为 `recovery`，密码来自 Web 服务的该环境变量。
通过该 HTTPS 入口但凭证缺失或无效的请求返回 `401`，独立页在此响应中发出 HTTP Basic 认证挑战。
本机直连校验回环连接及实际服务端口。写操作还须与恢复入口同源，并使用 `application/json`。
Web 服务故障时，持有启动器登记的本机恢复地址的管理员可直连仍在运行的子进程。

还原时只处理仍在安装目录中的普通系统插件，跳过与内置 ID 冲突的副本。已迁移的工作区只更新安装记录中的选择。不会重新下载已删除的插件，也无法撤销插件已执行的外部操作。每次还原追加一条 `restore` 记录。

恢复进程不导入插件模块，只监听 `127.0.0.1`。恢复后写入一次性重启请求。父启动器重启 AgentServer 和 Gateway，正在处理的任务会中断。

Web 服务不会随这次还原重启。个人版 AgentServer 在对外服务前核对恢复历史中的启动标识，仅当本次启动后有还原记录且存在普通 WebUI 安装记录时，才重新检查并发布还原后的选择。关闭最后一个插件也要更新清单。页面在重连时获取最新内容。复制来的历史和上次启动的还原记录不会触发额外发布。

### 2.2 安装来源与版本

**持久化数据优先复用已有文件，同一项数据只在一处维护。** 确需新增文件时，说明现有文件为什么不适合、谁负责读写，以及旧用户怎样升级。

| 文件 | 用途 |
| --- | --- |
| 安装目录同级的 `extension/system_plugin_install_state.json` | 安装来源、普通插件开关和版本、待处理冲突、本次选中的内置插件及冲突原因 |
| `extension_install_report.yaml` | 后端进程实际加载的插件和依赖状态 |
| `system_plugin_recovery.json` | 最近 50 条恢复记录 |

完整启动时先核对普通目录中的解压副本。首次升级将 `system_plugin_last_active.json` 和 `extension_install_report-conflicts.json` 中仍有效的选择及待办操作合并到安装记录，读回确认后才移除成功迁移的旧文件。后端旧开关优先取清单，WebUI 优先取安装记录。

旧版的版本选择文件和冲突文件分别处理。JSON 无法解析或顶层不是对象时，记录警告，保留原文件，继续迁移另一份。主安装记录 `system_plugin_install_state.json` 无法解析时停止迁移，不覆盖原文件。迁移后，首次安装或发现的普通插件默认开启。加载失败不等于用户关闭。

每个普通插件记录 `package_id`、`version`、`origin`（`hub` / `user` / `preset`）、`asset_id`、`install_path`、`active` 和 `enabled`。各服务通过 Core 的 `InstallState.update` 更新同一份记录。

自带目录 `resources/builtin_extension_pks/` 只读取一级插件目录和 ZIP。一级插件目录的根清单是 `manifest.json`。额外目录 `EXTENSION_BUILTIN_DIR` 只读取顶层 ZIP。普通插件的页面和命令安装接口保持 ZIP 限制。

开发环境按相对路径和文件内容计算目录摘要。正式构建时将摘要按子目录名记入 `resources/build-metadata.json` 的 `builtin_extensions`，启动时缺失或格式无效则现场计算。ZIP 仍按条目路径、大小和 CRC 计算摘要。来源摘要相同且安装副本的文件信息匹配时，直接复用本次检查结果。其余情况从交付目录复制或从 ZIP 解压，更新安装记录中的 `source_digest`。

按外层包 ID 排除自带插件后，检查所有包和成员 ID。内置插件固定开启，不出现在管理查询中。重复 ID 会阻止页面操作，服务仍可启动。用户已有的同 ID 普通副本可单独卸载。安装和配置示例见[内置系统插件](../../../../docs/zh/extension/内置系统插件.md)。

Python Web 启动时先调用 `await prepare_packages()`。准备阶段把 WebUI 问题和 `startup_pending.webui` 随首次启动选择保存。`await publish_webui_packages(data)` 发布前重新读取当前安装记录，提交时复核版本和开关。关闭的普通插件、与内置 ID 冲突的副本不能进入清单。两个后端各自加载本域插件，后端之间的依赖以运行报告为准。

完成安装准备后，WebUI 与 AgentServer 按同一规则筛选普通插件。优先采用当前已启用的活动版本，没有活动版本时沿用安装记录中的上次选择。两者均不存在时，Core 先选出最高版本，再判断是否启用。选中版本已关闭时，不自动切换到其他版本。

复用已准备的安装记录时，`enabled` 缺失或不是布尔值的副本不能启用，仍参加版本选择，避免误用较低版本。`active` 缺失或不是布尔值时，不认定为当前活动版本，继续按上次选择和版本规则筛选。单条记录的这些异常不阻断其他插件发布。启动发布写回结果时保留原始 `enabled` 异常值或缺失状态，不改写其他域的安装记录。这项约束不涵盖在线管理操作或重新执行安装迁移。

已选中待启动的普通 WebUI 副本若清单读取失败、校验失败或开关异常，记录 `failed`、`active=false` 和原因，管理查询不再返回该版本已生效。未选中的待升级副本与正常等待依赖的副本不因这次校验被判为失败。

WebUI 查询按启动选版规则读取选中版本的状态和依赖，包括已关闭的版本。已安装列表仍保留所有副本。安装准备时的 `pending` 不代表已经发布。Python Web 对启动冲突涉及的副本保留开关和 `pending`，清除该副本的 `active`，查询不返回它作为生效版本。AgentServer 按冲突处理流程重新检查待升级副本。后台重试不得绕过冲突处理、抢在 Python Web 首次校验前发布或覆盖新的停用和切版选择。

WebUI 启动发布在同一份安装快照上完成版本筛选与开关读取。若提交时 WebUI 副本、版本偏好或内置来源已变化，发布器保留此前提交的索引，以最新记录重新计算启动结果。该规则也适用于发布空清单。

开场动画候选优先读取本轮已发布索引。尚未发布时，Python Web 按相同的版本和开关规则检查清单声明。候选只用于判断是否等待开场，实际加载仍以通过依赖和资源校验的发布结果为准。

目录卡片与详情页字段：

| 字段 | 说明 |
| --- | --- |
| `packageId` | 落地后的包目录名，卸载、启用、禁用均使用该值 |
| `assetId` | Hub 资源 ID；本地上传与预设为空 |
| `installedVersion` | 当前安装版本；未安装为空 |
| `versions` | Hub 已发布版本；本地包只有自身版本 |
| `versionStates` | 详情投影中各已安装版本的存储状态 `{version, status, error}`；`failed` 表示该副本加载失败，界面禁用对应版本 |
| `origin` / `source` | 安装来源；`origin` 为 `preset` / `user` / `hub`，`source` 为界面使用的 `builtin` / `local` / `hub` |

按包 ID 安装时：目标版本已生效直接返回成功；目标版本尚未安装时从 Hub 下载或使用本地副本，
先停用当前版本再启用目标版本，旧版本文件保留在工作区。用户上传与预设包记录 `origin=user` / `origin=preset`，
Hub 下载记录 `origin=hub` 与 `asset_id`。用户上传的包可在详情页发布，发布类型为 `system_plugin`。

按 ID 安装时，下载包的外层清单必须与市场返回的包 ID、版本一致。复用已安装副本时，外层清单必须与所选副本的 ID、版本一致。指定版本时还须与请求的版本一致。身份不符按 `EXTENSION_MANIFEST_INVALID` 返回中英文错误提示，整批在修改开关、暂存或安装前结束。

Gateway 域的独立包由 Gateway 进程加载，AgentServer 在界面请求（带 `extensions_v2_require_all_members`）
下等待该副本的加载结果，最多 30 秒：加载失败返回 FAILED Report，切换前生效的版本恢复生效；
失败报告仍向浏览器重发 `extensions.v2.installed`，让已恢复版本重新发送 `ui.ready`，界面不停在清除状态。
没有其他已安装版本时删除失败副本与记录，避免留下无法重载的已安装插件；已有其他版本时保留失败副本并记为 `failed`。
超时仍按 `pending` 返回，由 Gateway 的重试与后续同步收敛。

## 3. Web 命令

Web 在单 Agent 模式中解析 `/extension`，新建对话与已有会话均可使用，直接发起上述请求，不进入普通对话。
命令管理当前路由到的 AgentServer 进程内的扩展包，不只影响当前会话。

| 输入 | 请求与参数 |
| --- | --- |
| `/extension` | 显示帮助，不发请求 |
| `/extension install <ZIP 文件的绝对路径>` | `extensions.v2.install`，`paths` 为一个 ZIP 路径组成的数组 |
| `/extension query [package_id]` | `extensions.v2.query`，可选包 ID |
| `/extension uninstall <package_id>` | `extensions.v2.uninstall`，必填包 ID |
| `/extension reload <package_id>` | `extensions.v2.reload`，必填包 ID |

子命令不区分大小写，包 ID 和路径保留原文。单次命令安装一个 ZIP；install 后的完整内容作为一个路径，
允许直接粘贴含空格的路径，也兼容路径外的一对引号。反斜杠原样保留，不执行 shell 命令。
路径必须是运行服务可读取的绝对路径，最终校验由后端负责。

已有会话时 Web 携带 `session_id` 供 Gateway 路由；新建对话不携带前端占位标识 `new`，
不要求先创建聊天会话。两种情况都沿用连接认证和用户路由，不能因没有聊天会话绕过认证。
Gateway 将路由使用的会话标识移入 E2A 会话字段，不传入管理器业务参数。
Gateway 保留失败 payload。Web 按 Report.status 判断成功或失败；超时、断连或 `outcome=unknown`
显示结果未确认和查询用法，不自动重试。查询失败不展示为空列表。
安装、查询、卸载和重载结果明确标注 `package_id`。安装成功展示版本和安装目录，
提示修改安装副本后执行热重载；无参数查询按包 ID 升序显示共享报告中的 package_id、domain 和生效版本，
并将当前进程所属包的运行状态和目录合并在同一包下；指定 ID 的查询显示该包详情，不向用户显示 generation 或内部进程 ID。

WebUI 的安装结果在 `installed_packages` 中标明 `domain=webui`，不生成后端运行编号。网页命令仅在同一插件 ID 对应唯一的 WebUI 安装结果时显示该目录。查询时按共享记录的域、插件 ID 和 `active_version` 标明生效副本。

## 4. 不变量与边界

1. 只使用已装配门面，不创建第二个 Bus 或 Registry。
2. 网络方法名与 Core 事件名分开，不接收候选对象或管理事件输入。
3. 查询不触发安装、回滚或重载；失败报告与没有报告的异常分开处理。
4. Core 共享报告提供同主机跨进程管理保护；Web 仅提供命令入口，不提供管理页面。

验证入口：`tests/unit_tests/extensions_v2/management/test_management_adapter.py`。

WebUI 管理操作重新检查当前选中的安装副本。校验失败的非目标包及依赖它的页内包不进入新发布，
保留其副本和启用意图，在 V2 状态中记录 `failed`、`active=false` 和失败原因。
与故障无关的目标包仍能完成操作，操作回执只报告目标包的结果。
若启用、安装或重载的目标包本身校验失败，或依赖这些故障包，返回目标失败并保留此前发布。
目标状态与受影响包的状态在同一次安装记录写入中提交，写入失败时恢复发布指针。

## 5. 本机 CLI

特性设计见 [F_31](../features/F_31_extension-cli.md)。源码、Wheel 使用 `jiuwenswarm extension`；
EXE、DMG 使用现有后端程序的 `extension` 分发，参数与结果使用同一实现。

| 命令参数 | 语义 |
| --- | --- |
| `install <ZIP>` | 接受独立 `agentserver`、`gateway`、`webui` 插件和后端组合包。组合包传根 ZIP |
| `query [package_id]` | 无包 ID 时合并两个宿主的状态；有包 ID 时按包归属查询 |
| `reload <package_id>` | 按包归属从安装副本重载 |
| `uninstall <package_id>` | 按包归属卸载包或未生效副本 |
| `--domain agentserver/gateway/webui` | 安装时须与独立包声明或组合包选定的入口一致。`webui` 仅适用于安装独立 WebUI 插件，其余操作仍用 `agentserver` 或 `gateway` 选择宿主 |
| `--json` | 结构化输出；当前默认也输出 JSON |
| `--timeout <seconds>` | 每次本机请求的超时，缺省为配置的依赖等待上限加 30 秒，必须为正的有限数 |
| `--server-path <ZIP>` | 宿主已可读取的绝对路径；不执行上传 |

### 5.1 连接与授权

每个宿主在现有装配完成后创建回环监听，生成新的随机密钥和实例标识。
内部终端通过 `JIUWENSWARM_EXTENSION_CLI_AGENT` 或 `JIUWENSWARM_EXTENSION_CLI_GATEWAY` 继承连接记录；
Gateway 与 AgentServer 分别保存自己的记录，位置为数据目录下的
`run/extension-cli-<domain>-<实际服务端口>.json`；CLI 根据当前运行环境选择对应记录。
记录仅包含本机入口，CLI 不扫描端口，不读取浏览器登录信息。缺少当前实例的连接信息时返回 `HOST_UNAVAILABLE`。
记录在 POSIX 使用 0600 权限，Windows 沿用当前账号数据目录的访问权限。

本机入口只接受四种管理操作，校验随机密钥、实例标识与包的 domain 后，调用已装配的管理器。
该入口供当前操作系统账号使用，不提供远程用户授权；Web 请求继续使用原登录和路由规则。
关闭入口时撤销连接记录，旧连接信息不能用于重新启动的宿主。

安装独立包时，`agentserver` 和 `webui` 交给 AgentServer，`gateway` 交给 Gateway。
组合包根清单声明 `is_bundle: true`，不指定运行域。CLI 按 `members[].path` 读取各成员清单。
只含 AgentServer 成员时直接交给 AgentServer。含 Gateway 成员时通过 Gateway 转发，等待两个宿主完成各自的加载。
每次只提交一次根 ZIP。缺少所需宿主时在写入前退出。

未指定宿主时，无参数 query 汇总 Gateway 和 AgentServer 状态。带包 ID 的 query、reload 和 uninstall
先检查 Gateway 是否拥有安装副本，否则由 AgentServer 处理。

### 5.2 结果与失败

CLI 安装前查询当前状态。发现同 ID、同版本副本时返回 `PACKAGE_ALREADY_PRESENT`。只有其他版本时保留旧副本。
安装后按包类型核对宿主返回的状态。

| 类型 | 生效依据 |
| --- | --- |
| 后端独立包 | `state.active` 中的 ID、版本、激活序号和目录与本次操作一致 |
| 独立 WebUI 包 | `state.packages` 中对应记录的 `status` 为 `success`、`active_version` 为目标版本，且 `state.installed_packages` 记录了该版本的安装目录。无需后端激活序号 |
| 组合包 | `bundle` 的根 ID、版本匹配且 `overallStatus` 为 `enabled`，全部成员报告成功。按实际宿主核对每个成员的运行域、版本、所属目录和报告提供的激活序号。`install_path` 返回整包目录 |

组合包安装结果的 `before_state` 和 `state` 只返回本次涉及的成员。冲突待处理时保留 `pending_conflict` 和待处理对象，返回非零退出码。
输出保留 `reports`、`before_state`、`state`，并分别记录 `operation_status`、`verification_status` 与总体 `status`。
`business_verification` 固定为 `not_run`；有页面通知时附 `ui_notified`，不将通知送达解释为页面已验收。

| 退出码 | 语义 |
| --- | --- |
| 0 | 查询成功，或写操作与后续核对均成功 |
| 1 | 明确失败报告，或成功报告与当前状态不符 |
| 2 | 输入、运行环境或写入前检查失败 |
| 3 | 写操作结果未知，或成功报告后的状态无法确认 |

超时、断线和无法识别的写操作结果仅查询一次当前状态，不重试写请求，不补造成功 Report。
安装成功后通知已有 WebUI 连接重新发送 ui.ready；未连接或通知失败不回滚安装。
未实际触发业务或检查浏览器时，CLI 结果不能单独证明用户效果已经完成。
