---
id: S_03_app-hub-distribution
title: Hub 应用分发与本地安装契约
type: S
author: kdgmpw
author_email: lishuqi4@huawei.com
modules:
  - jiuwenswarm/extensions/app_market
  - jiuwenswarm/server/runtime/marketplace
  - jiuwenswarm/channels/web/frontend
files:
  - jiuwenswarm/extensions/app_market/app_icon.py
  - jiuwenswarm/server/runtime/marketplace/hub_asset_port.py
  - jiuwenswarm/server/runtime/marketplace/hub_asset_type_adapter.py
  - jiuwenswarm/server/runtime/marketplace/hub_models.py
  - jiuwenswarm/server/runtime/marketplace/hub_client.py
  - jiuwenswarm/server/runtime/marketplace/hub_package_downloader.py
  - jiuwenswarm/server/runtime/marketplace/hub_asset_installer.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_api.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_models.py
  - jiuwenswarm/server/runtime/marketplace/asset_publish_adapters.py
  - jiuwenswarm/server/runtime/marketplace/asset_package_builder.py
  - jiuwenswarm/server/runtime/marketplace/hub_publish_client.py
  - jiuwenswarm/extensions/app_market/hub_install.py
  - jiuwenswarm/extensions/app_market/app_ai_roles.py
  - jiuwenswarm/extensions/app_market/manager.py
  - jiuwenswarm/extensions/app_market/extension.py
  - jiuwenswarm/extensions/app_market/editor_sessions.py
  - jiuwenswarm/extensions/app_market/app_market/models.py
  - jiuwenswarm/extensions/app_market/app_market/market_service.py
  - jiuwenswarm/extensions/app_market/app_market/storage.py
  - jiuwenswarm/extensions/app_market/app_market/run_consent.py
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/index.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AppMarketPanel/AppMarketAiRoles.tsx
  - jiuwenswarm/channels/web/frontend/src/components/AssetPublishDrawer/index.tsx
---

# Hub 应用分发与本地安装契约

最近修订日期为 2026-12-01。

本契约以本地单用户部署为验收范围：安装、启动、编辑、更新、卸载均在同一台机器、同一所有者下完成。个人版未登录连接采用空所有者标识，企业版安装需要已认证身份；共享部署的权限配额与远程页面访问不在本期范围。

## 包身份与边界

- Hub 应用以 `plugin_type=app`、`asset_type=app`、`runtime.type=app` 发布。分发包为 `<outer>/plugin.yaml` + 可选 `outer/icon.png` + 唯一内层 `<outer>/<name>/`；内层必须含 `index.html`，可含 `README.md`、`assets/`、`scripts/app_server.py`。
- 制品身份为 `hub_url + asset_id + version + checksum_sha256`，SHA-256 始终针对 Hub 保存的原始市场包装 zip。app 永不请求或生成 `raw.zip`。
- `plugin.yaml` 的 `version` 为字符串，使用 1 至 4 段数字，可加 `-` 或 `+` 引导的后缀。后缀由 1 至 16 个英文字母、数字、点号或连字符组成，版本总长最多 32 字符。Hub 网页校验并原样提交包内版本。
- Hub 发布 HTTP 请求体上限 512 MiB（含 multipart 开销）。Swarm 制品下载上限 600 MiB，zip 内非目录条目声明大小之和（源文件）上限 512 MiB。单文件 64 MiB、1000 条目、压缩比 50:1 沿用现有检查。
- Swarm 发布时仅在私有快照中对齐各校验实际读取的 `application-version`，即首个 `<head>` 段内最后一条声明（Swarm 安装和更新）及首个 `<body>` 之前最后一条声明（Hub 发布）。只有生效且非空的声明与本地登记版本不一致时才改写。对齐后的入口超过 64 KiB 时，仍须在前 64 KiB 内结束 head 或开始 body。对齐后超出该范围会在预检时提示缩短 head。

- 已安装卡片和详情使用本地图标。安装和更新优先读取外层 `icon.png`，其次读取入口 HTML 的本地图标声明（未声明时尝试内层 `icon.png`）。可用图标大小上限为 256 KiB，以图片数据写入清单。旧安装清单未嵌入图片时，列表从已有安装目录解析图片，无需重新安装。缺少可用图片时显示占位图标。Hub 的签名图标 URL 用于应用广场。

## AI 角色声明与展示

- 新开发的运行时 AI 应用将 UTF-8 的 `app-ai-roles.json` 放在入口 HTML 同目录。版本 1 声明至少一个会话组，包含应用内唯一的组 ID、`agent` 或 `team`、会话简介及角色列表。单角色组有一个角色，团队组声明 leader 和 1–5 名成员。角色填写组内唯一的 ID、名称和简介。头像可省略，声明时必须指向应用目录内的 PNG、JPEG、WebP 或 GIF。字段和示例由 [AI 角色清单规范](../../../../../../jiuwenswarm/resources/agent/workspace/skills/workswarm-builtin/references/capabilities/workswarm-app-builder/references/ai-roles.md)维护。
- 本地 `app_market.publish` 和 Swarm 的 Hub 发布预检校验已提供的清单。有效清单将发布权限标记为 `ai`。Hub 根据预检快照重算并携带清单和打包范围内的头像。没有清单的登记兼容旧 HTML 标记，Hub 打包沿用本地登记中的权限。能力声明用于展示，运行授权仍按制品摘要确认。
- `app_market.ai_roles` 按当前连接所有者与 `app_id` 读取本地或已安装应用的清单，返回公开的 `session_groups`。头像以受限大小的图像数据返回，前端缺图时使用角色名生成占位头像。详情加载时发起请求，列表、运行和 Hub 安装前详情无需读取角色文件。无清单返回空列表，清单有误时返回 `app_ai_roles_invalid`。
- 应用详情将所有单角色卡片放在同一个响应式网格中，各自的会话说明写入对应卡片。每个团队的成员、队长标记和共享会话说明仍放在同一个团队分组。

## 从 Swarm 发布本地应用

- 工作目录可用的本地应用卡片提供「发布到 Hub」。发布抽屉复用 `assets.publish.*`、GitHub/GitCode 登录、制品预览和发布记录。服务端按 `app_id` 读取注册清单，校验当前 Web 连接所有者与 `source=local`。企业部署需要非空所有者。浏览器只提交资产标识和发布信息，应用入口、工作目录和权限从清单读取。
- 应用名、简介和版本预填，可设置可见范围；发布页不提供运行项目开关，包统一声明 `requires_project: true`。应用包名须以小写英文字母开头，其余字符可为小写英文字母、数字或连字符，最长 64 字符，避开系统保留名称。应用版本以本地登记为准，发布页只读；入口 HTML 的 `application-version` 在打包时规范化为登记版本。Hub 版本、续发和覆盖规则沿用其它资产的公共实现。
- 打包在独立快照完成，生成 `runtime.type=app` 的 `plugin.yaml`。根目录下旧的 HTML 入口在快照内提供 `index.html`，若与已有入口冲突则提示报错；入口声明的 `application-version` 同步为登记版本。工作目录中的 `data/`、Git 元数据、真实环境变量文件、已知凭据、日志文件和市场生成的启停脚本会从待上传制品排除。发布确认页展示包内文件及排除项。
- 提交使用预览对应的快照和 SHA-256，上传沿用 `POST /api/v1/plugins`。App 的完整 multipart 请求体校验 512 MiB 上限，包使用 ZIP 存储模式以符合 Hub 压缩比限制。

- 个人版确认打包后创建临时 work 项目，绑定独立输出目录。会话选择 `full_access`（不启用权限边界、不请求审批）并核对响应中的项目、目录及权限模式。工作目录绑定不提供操作系统级沙箱。任务结束时调用 `project.remove` 隐藏项目。同一应用有活动任务时拒绝重复打包。宿主未授予 `full_access`、等待人工输入、工作目录绑定失败及超时分别返回 `instruction_approval_required`、`instruction_interrupted`、`instruction_workspace_failed` 和 `instruction_timeout`。
- 个人版 `app_market.list` 默认带 `mcp_names`，安装轮询可传 `include_mcp:false` 省略该字段并复用已展示清单。聊天选择器仅列出无所有者及租户标识的本地共享应用。调用前重新核对授权及运行实例。
- 本地应用根目录有 `PACK.md` 时，首次 prepare 返回 `pack_instructions`（正文与 SHA-256 摘要）。用户确认后，`app_market.pack` 按应用、所有者和摘要复核，创建普通会话，向独立目录输出。通过 `install_status/install_cancel` 查询和取消任务。成功后以 `metadata.pack_job_id` 再次 prepare，一次性消费与应用、所有者、源目录及摘要绑定的输出。快照仍需用户确认发布。无说明直接生成快照。输出从 ready 标记写入起有效 600 秒，领取时校验时限。启动时回收过期输出，并按剩余时间恢复定时清理。

## Hub 客户端与下载

- `HubAssetKind` 含 `app`；`HubAssetQuery.version` 可固定版本，详情响应透传 `file_size`、`source_size`、`checksum_sha256`、`requires_project`、`permissions`、`has_server_script`。详情摘要来自 Hub 版本详情，不调用 artifact 接口，避免下载计量。
- `resolve_download` 对 app 使用 `is_cli_download=true` 获取原包，要求 `file_size > 0`，并校验 artifact 的资产、类型与版本一致。
- 下载器支持按类型传入下载/解压限制；app 使用 600 MiB 下载、512 MiB 解包总量、64 MiB 单文件，并跳过重复 CRC 全量读取。下载字节先做 SHA-256 校验，再解压。
- 安装器新增可选 `version`、`expected_sha256` 与包根定位器；app 通过定位唯一 `<outer>/<package_name>/index.html` 找到内层目录，`state_store` 可为空，由 app_market 自行持久化 `install.json`。

## 安装与本地注册

- App Builder 开发三方应用时必须交付 `PACK.md` 和 `INSTALL.md`。原生应用不提供 `INSTALL.md`。打包会话仍限时 600 秒，要求 `APP_OPERATION_OK` 和成功完成帧。
- 新装、重装、更新只校验内层应用根目录的 `INSTALL.md`，要求非空 UTF-8 普通文件、无 NUL 且不越出根目录。安装不执行说明。登记时有说明则在市场管理目录 `apps/<app_id>/env_check.json` 写入 `{"state":"pending"}`，无说明则清除该文件。更新失败恢复原状态。卸载随登记清理，转本地后不再使用。
- 列表和详情以 `needs_env_check` 表示是否需检测。无文件（含存量应用）或 `state=available` 可继续现有启动授权，否则包括读取失败、非法内容在内均拒绝启动，返回 `app_env_check_required`。不设过期或启动复检。
- 用户触发 `app_market.check_env(app_id)`，返回 `session`、`project_id` 和 `initial_message`。Web 跳转应用项目的普通会话（`persist_session=false`，不启用永续记忆），发送包含说明、写入边界和状态文件绝对路径的首条消息。沿用普通工具权限，不绑定编辑会话，不初始化 Git。Agent 验证通过后才写入 `{"state":"available"}` 并回读。用户返回市场刷新后手动启动。市场不等待会话、不解析回复、不维护检测任务。检测与更新不互斥，旧会话可能覆盖新状态，代装变更不回滚。

- 安装根解析顺序：RPC `install_dir`（必须是服务端绝对路径）→ 环境变量 `APP_MARKET_INSTALL_ROOT` → `get_user_workspace_dir()/apps`。最终目录为 `<install_root>/<package_name>`；Windows 下安装路径长度超过 240 字符时预检失败。
- 同一 Hub、资产和所有者最多有一份 Hub 安装。基础 ID 为 `hub-<asset_id 安全化>-<sha256(hub_url, asset_id, owner)[:24]>`。转为本地后可重新下载，基础 ID 已被占用时，新副本在基础 ID 后追加由目标目录派生的后缀。安装任务按基础 ID 合并重复请求。从确定新副本 ID 起，安装任务只阻止该副本的并发转换、删除、启动和编辑，原本地应用仍可操作。安装任务快照的 `app_id` 是基础 ID，实际副本 ID 见 `resolved_app_id`。安装完成后的实际副本 ID 以 `result.app_id` 为准。同版本摘要发生变化时可更新。更新前校验当前 Hub 与安装凭据的来源一致。
- 安装预检和提交目录前均检查目标冲突。目标必须不存在，且不得与任何已登记的应用工作目录相同或互为祖先，即使已登记目录在磁盘上缺失。冲突返回 `install_path_conflict`。
- 新副本在项目绑定完成前已登记。`app_market.list` 对该登记返回 `installing: true`。前端隐藏这些卡片并重新查询列表，直到任务结束后该字段恢复为 `false`，届时显示卡片。
- 安装先下载并解压到暂存目录，再提交目标目录、注册清单并写入安装凭据，提交前的失败回滚本次目录和登记。注册清单不继承旧副本的 `project_id`、项目目录、来源会话和编辑会话绑定；随后市场尽力通过 Core 按当前应用目录创建或复用项目并把归属写回清单；项目解析失败不丢弃已完成的安装，应用保持已安装未绑定，由启动前补齐绑定。暂存目录和新发布目录使用同一随机发布标记。包不得携带这个标记。
- 市场应用通过 `app_market.convert_to_local` 原地转为本地应用。转换按所有者校验，与安装、更新、删除、启动和打开编辑会话按应用互斥。转换保留原目录、`app_id` 和应用权限，清除 Hub 安装关联。项目目录与当前应用目录一致时，保留项目、来源会话及编辑会话绑定。跨目录绑定一并解除，尝试为应用目录创建或复用独立项目。项目上下文变化时，先停止旧实例，再保存转换后的登记。编辑及再发布使用同一登记，Swarm 停止对该登记提供 Hub 更新和卸载；此时 `app_market.update` 与 `app_market.uninstall` 返回 `app_not_hub_installed`，本地维护走编辑和 `app_market.delete`。对于历史本地登记与安装目录重叠的情况，市场更新和卸载清理仍会保护该目录。
- 安装和更新在数据根的 `app_market/install_ops/<job_id>.json` 记录事务。只有目录归属、清单和凭据的版本及摘要相符时才确认完成。部分写入回滚，更新回滚同时恢复原目录、原清单和原凭据。恢复失败保留事务记录。无发布归属的旧记录、用户目录和备份保留。
- `install.json` 记录 `install_id`、`release_id`、所有者、安装根、工作目录、Hub 资产及制品身份、安装时间和运行能力。注册表位于数据根的 `app_market/apps/<app_id>/`。
- 包结构校验拒绝市场生成的启停脚本、`data/`、`.git` 和 `.workswarm-app-release`。包名最长 64 字符，符号链接和不安全路径由解包入口拒绝。

包条目最多 32 层。路径按大小写折叠检查整个目录树，包括文件与目录的冲突。Web 与桌面市场共用分页列表和安装目录输入框。

## 运行、授权与项目

- Hub 应用清单使用包声明的权限。HTML 内容推断仅用于本地来源。
- Hub 应用首次启动（以及每次更新后）需要按 `owner_id + app_id + artifact_sha256` 授权；未授权返回 `app_run_consent_required` 并携带当前摘要，客户端确认后以 `run_consent.artifact_sha256` 重试。摘要不匹配返回 `app_artifact_changed`。
- Hub 进程仅继承启动所需的系统环境变量，由市场另外注入运行上下文。随包服务脚本默认仅在 WebChannel 绑定回环地址时可启动。共享部署可设置 `APP_MARKET_ALLOW_HUB_CODE=0` 显式关闭，受信部署可设为 `1` 启用。
- 启停脚本与 `/_workswarm/shutdown`、端口、进程回收、`*.localhost` 来源隔离沿用本地应用模型。
- 清单新增可选字段 `source`（`local`/`hub`）、`hub_asset_id`、`hub_url`、`artifact_sha256`、`requires_project`、`project_id`、`project_dir`、`project_work_mode`；旧清单缺省 `source=local`。
- 所有市场应用在启动前都须绑定可用项目。Hub 应用安装时按当前应用目录尽力创建或绑定项目，绑定失败或本地登记、旧安装缺少绑定时在启动前补齐。启动时注入 `WORKSWARM_APP_PROJECT_ID`、`WORKSWARM_APP_PROJECT_DIR`、`WORKSWARM_APP_WORK_MODE`，工作模式采用项目实际值。绑定不可用时返回 `app_project_unavailable`。转为本地应用只沿用与当前目录一致的项目绑定，跨目录绑定在转换时解除并为当前目录重建。
- 发布页不提供运行项目开关。Swarm 打包统一写入 `metadata.app.requires_project: true`，旧发布请求仍可传入该布尔字段。旧 Hub 包与安装记录保留原字段用于兼容，Swarm 启动规则对所有应用生效。
- 安装、启动补绑和打开编辑会话共用项目解析。清单已有 `project_id` 时，通过 `project.info` 验证该项目并跳过会话统计。清单没有绑定时优先查找来源会话项目。已绑定的项目被删除或找不到来源会话项目时，按应用 `work_dir` 复用项目或新建 `code` 项目。隐藏项目会恢复。新建时遇到同名项目，在项目名称后附加应用 ID 短后缀，后缀仍重名时追加序号。打开编辑会话时，Git 可用且未初始化则初始化 `main` 并写最小 `.gitignore`，不自动提交。Git 不可用时继续编辑。

## 生命周期 RPC

- 在开启 HTTP 的网关上，插件绑定时将本阶段接口登记到现有 REST 路由表。以 `POST /api/v1/app-market/` 为前缀，支持 `list`、`instances`、`market-list`、`market-detail`、`install-dir-default`、`pack`、`install`、`install-status`、`check-env`、`install-cancel`。请求体使用同名 RPC 的参数，身份沿用网关连接。安装说明无效返回 `install_instructions_invalid`，界面按错误码翻译。

- 新增 `app_market.market_list/market_detail/install_dir_default/install/install_status/check_env/install_cancel/update/uninstall`；安装与更新共用 `job_id`、`state`（`queued/running/done/failed/cancelled`）与 `phase`（`resolving/downloading/verifying/extracting/committing/registering/done`）。`app_market.pin` 按所有者切换应用的 `pinned` 状态并持久化到清单。
- 同一 Hub 副本存在进行中的安装或更新任务时，重复 `install/update` 返回现有 `job_id`。`install` 按基础 ID 查找安装任务，并按已安装副本的实际 ID 查找更新任务。启动安装或更新中的副本返回 `app_operation_conflict`。
- 所有写操作按连接所有者校验；任务查询、取消、更新、卸载均拒绝跨所有者访问。提交点之后不再接受安装取消请求。安装任务在后续项目绑定期间被取消时，状态仍为 `done`，结果保留已提交的安装信息。
- `app_market.list` 为每个应用返回 `work_dir_missing` 和 `pinned`；列表先展示置顶应用，再按 `created_at` 从新到旧排列。目录缺失时前端禁用启动/编辑，并为 Hub 来源提供“重新安装”（删除失效登记后回到市场）。本地应用保留登记，恢复原目录后可继续使用。
- 更新与启动、编辑入口和卸载按应用互斥。更新只替换程序文件和版本、名称、简介、图标等描述字段，保留 `app_id`、市场登记、`pinned`、创建时间、项目绑定和编辑会话绑定。更新检查应用绑定的全部编辑会话，任一会话忙碌时拒绝替换目录。更新会停止实例并复制 `data/` 和 `.git` 到新目录。确认更新时提示未提交修改和未跟踪文件可能丢失。原工作树临时移至安装根的 `.app-archive/` 供失败回滚。提交后仅清理标记为 `temporary_backup` 且路径和目录身份匹配的旧目录，成功响应不再返回 `backup_dir`。启动恢复也按提交状态执行清理或回滚。清理前持久化 `cleanup_only`，清理失败保留事务供重试，不回滚后续版本。历史归档保留。
- 移除分为两种显式操作。**下架并保留文件**停止实例并移除市场登记，保留程序目录和数据。**删除并清理文件**先停止实例并移除市场登记，再尝试永久删除整个应用目录（包括 `data/` 和 `.git`），不生成归档。两种操作均保留 Project 和编辑会话记录；Hub 应用删除并清理文件后，若项目绑定指向被移除的安装目录，则通过 `project.remove` 隐藏该项目（记录保留、可恢复），避免悬空项目继续被探测。本地应用的目录可能就是项目目录，此时项目文件会随目录一并删除。删除结果中的 `project_files_removed` 表示这一情况。
- Hub 应用通过 `app_market.uninstall` 的 `remove_files` 选择模式，并以安装记录和发布标记核验清理目标。本地应用通过 `app_market.delete` 的 `remove_files` 选择模式，并在 `confirm_work_dir` 中回显应用目录（按规范路径比较，Windows 不区分大小写）。未回显或不匹配时返回 `app_delete_confirm_required`，并保留登记。本地应用可清理安装根外的目录。文件系统根、用户主目录、JiuwenSwarm 数据目录、当前工作目录以及包含这些受保护位置的目录保留。市场安装根及其上级、归档目录、其他登记仍使用的目录、无法核验身份的目录也保留。清理不跟随目录联接或符号链接。
- 删除和卸载直接按清理结果反馈，编辑会话忙碌不影响下架。归属核验或文件清理失败时，登记移除仍成功，响应通过 `cleanup_warning`、`cleanup_code` 和 `work_dir` 返回原因。`cleanup_code` 可取 `unverified_directory`、`protected_directory`、`directory_in_use`、`filesystem_busy` 或 `filesystem_error`。文件系统明确报告占用时，前端提示应用已下架、目标目录被占用且未能完全清理；其他文件系统错误展示原始原因。为兼容旧客户端，`preserved_dir` 返回空字符串。

## 兼容性

- 本地命令行、Python 桌面和 Electron 开发版/打包版启动共用 Swarm 的 Gateway 配置准备逻辑。本地 Gateway 默认读取实例的 `config/config-gateway.yaml`。该文件缺失时使用 Swarm 实例的配置目录与扩展环境设置。初始化生成的 Gateway 默认配置先扫描 `EXTENSION_DIRS` 中的自定义目录，再扫描包内 `jiuwenswarm/extensions`。共享配置中的旧默认值 `${EXTENSION_DIRS:-}`、`${EXTENSION_DIRS:-jiuwenswarm/extensions}` 迁移为 `${EXTENSION_DIRS:-};jiuwenswarm/extensions`。Gateway 实际读取的 `${EXTENSION_DIRS:-}`、`${EXTENSION_DIRS:-agent_gateway/extensions}` 保留原表达式并追加包内目录；`${EXTENSION_DIRS:-jiuwenswarm/extensions}` 规范化为 `${EXTENSION_DIRS:-};jiuwenswarm/extensions`，避免环境变量为空时重复扫描。显式的 Gateway 配置、扩展目录设置及 AgentOS 部署配置沿用各自规则。
- 本地应用 `app_market.publish/list/start/stop/delete/edit_session` 入口保持不变；个人版空所有者重复 `start` 复用同一运行实例（避免重复静态服务），同一应用按所有者各保留一份运行实例；`publish_app` 重新登记本地应用时保留来源、摘要、项目绑定字段，以及置顶状态与原始注册时间 `created_at`，Hub 来源登记不继承旧副本的项目和编辑会话绑定。打包到 Hub 的 `plugin.yaml` 不包含本地项目或编辑会话信息。
- 个人版允许空身份启动已有所有者的本地应用，清单中已记录的所有者在启动成功或失败时均保留。企业版和 Hub 应用继续按原所有者校验。
- 既有插件/MCP/Agent 资产的 Hub 客户端、下载器与安装器调用默认参数不变。
