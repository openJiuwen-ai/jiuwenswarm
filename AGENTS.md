# Repository Guidelines

## 项目结构

JiuwenSwarm 是多智能体协作系统，Python 包发布名为 `workswarm`。

- `jiuwenswarm/agents/`：智能体与 Harness；`server/`、`gateway/`：服务与接入层；`channels/`：各端入口。
- `jiuwenswarm/channels/web/frontend/`：React、TypeScript、Vite 前端；静态资源位于 `src/assets/` 和 `public/`。
- `jiuwenbox/`：沙箱；`sdks/`：Python/TypeScript SDK；`packages/jiuwenswarm-tui/`：TUI 包。
- `tests/`：单元、集成和系统测试；`scripts/`：开发与构建脚本；`docs/`、`deploy/`：文档与部署配置；`jiuwenswarm/resources/`：运行配置模板。

## 安装、运行与构建

使用 Python 3.11–3.14 和 `uv`，从仓库根目录执行：

```bash
uv sync                          # 安装依赖，默认包含测试与开发工具
source .venv/bin/activate         # Windows 使用 .venv\Scripts\activate
export PYTHONPATH=.:$PYTHONPATH    # POSIX 环境设置源码路径
make init                        # 初始化 ~/.jiuwenswarm
make start-debug-rebuild          # 构建前端并启动调试服务
make start-debug                  # 复用已有前端构建
make stop                        # 停止调试服务
make build                       # 构建 wheel/sdist
```

前端独立开发时进入前端目录，执行 `npm ci`、`npm run dev`；`npm run build` 执行 TypeScript 编译与 Vite 构建。

## 代码风格与命名

Python 使用四空格缩进、`snake_case` 函数与模块、`PascalCase` 类；参数声明类型，优先 `X | None` 和 `list[X]`。注释使用英文，docstring 遵循 Google 风格；多行参数保留尾逗号，避免海象运算符与动态扩展 `**kwargs`。

前端遵循 `.prettierrc.cjs`：两空格、单引号、分号、120 列；组件使用 `PascalCase`。仓库配置了 Ruff、Pylint、mypy、ESLint 和 Prettier，但本地协作约束禁止运行格式化与静态检查工具。保持修改处的现有风格。

## 测试要求

使用 pytest、pytest-asyncio、pytest-mock 和 pytest-cov。新增测试采用纯函数，文件命名 `test_*.py` 或 `*_test.py`，函数命名 `test_*`；覆盖正常、失败与回归路径。

- `make test-unit`：运行 `tests/unit_tests/`；`make test-integration`：运行 `tests/integration/`。
- `make test`：运行完整测试；`uv run pytest tests/路径/test_example.py`：定向验证。
- pytest 默认生成终端、`htmlcov/`、`coverage.xml` 报告；`TESTING.md` 总体目标为 80%，当前配置未设置强制阈值。
- 前端使用 Node 测试运行器，按 `package.json` 选择 `npm run test:<功能>`，例如 `npm run test:a4p-settings`。

## 提交与 Pull Request

近期历史以 `feat(scope): ...`、`fix(scope): ...`、`refactor(scope): ...` 为主。新增提交使用简洁英文 Conventional Commits，例如 `fix(gateway): preserve session order`。

PR 面向 `develop`，遵循 `.gitcode/` 模板，说明问题、变更与测试结果，关联 Issue（如 `Closes #123`）；UI 修改附截图或录屏，行为变化同步中英文文档。仅提交本次任务相关文件。提交前的本地全量 UT、证明上传与 CI 校验见[本地 UT 与 PR 提交流程](docs/zh/本地UT与PR提交流程.md)。

检视人、合并人分派及飞书通知由根目录的 `CODEREVIEWER`、`COMMITTER`、`USER.json` 配置，格式与约束见 `.claude/rules/ownership-files.md`。

## 国际化

强制范围内的终端用户可见文案须 zh+en，与实现同变更集交付。两套栈是前后端分工，不是二选一：

- **Web UI**：label / tip / placeholder / toast / 错误 / a11y 等走 `react-i18next`；同 PR 更新 `jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json` 与 `en.json`。细则见前端 `AGENTS.md`。
- **Web 业务 RPC / `chat.error` 等经前端渲染的报错**：异常携带 `detail_key`（可选 `detail_params`），在用户边界透传。不要在抛异常处调用 `t()`（无请求语言上下文）。`detail_params` 只作诊断，不把绝对路径或凭据拼进展示文案。前端细则见 `channels/web/frontend/AGENTS.md`。
- **`chat.notice` 等前端原样展示的 `content`**：当前由 AgentServer 按正确语种拼句后再下发；配额 / 操作反馈跟界面语（`resolve_team_notice_language`），不要在回合 memo 重绑后仍读 `resolve_preferred_language()`。长期可迁 `detail_key` + 前端 i18n，未迁前勿当 `chat.error` 处理。
- **AgentServer 工具回显 / 中断 / 团队等用户可见句**：`from jiuwenswarm.common.i18n import t`；`language=` 跟回合/会话锁（`resolved_turn_language()`），勿用 `resolve_team_notice_language`。同 PR 更新 `jiuwenswarm/common/i18n/catalog/zh.yaml` 与 `en.yaml`。
- **模型可见 prompt / rail / tool description**：个人 Work 与企业版 Work（含企业版团队）默认英语，读 `work_runtime_language`（`zh`/`cn` 切中文）；Code 固定 `en`；个人版团队与 `auto_harness` 读配置偏好。不跟界面语，也不跟回合/会话锁。catalog `t(language=)` 或模块内 cn/en 字典 + `resolved_runtime_language()`，同变更集双语。解析方与发出方同改；只约束本次触及，非全仓迁移。
- **上传头与引用块等协议展示句**：仍跟回合/会话锁，不跟界面语。
- **插件 / 市场展示字段**：双语对象含 `zh` 与 `en`，前端用既有 `localizedText`。

### 语言分轨（选错入口即串语）

- **界面语**：驱动 Web UI 与原样展示的配额 / 操作反馈 notice；来源 `ui_language` / 设置偏好（`configured_preferred_language`）。检测不出语言时，作为框架语的最后兜底。
- **回合语言 + 团队会话锁**：`resolve_turn_language_state`（模型语言偏好 → 团队锁 → query 检测 → 界面语）。`session_language` 只在团队会话落盘。非团队每轮按检测结果换框架语，不读旧锁。供 lead-in、会话正文旁白、以及仍跟回合锁的用户可见 catalog 句。模型可见 prompt / rail / 工具说明不读这项。
- **模型运行语言**：个人 Work 与企业版 Work（含企业版 `team.work.*`）读 `work_runtime_language`，缺省或非法值按 `en`。Code 固定 `en`。个人版团队与 `auto_harness` 读配置偏好。界面语、本轮检测、团队锁、模型回复偏好都不改这项。
- **模型语言偏好**（企业版 `model_response_language`，`auto` / `zh` / `en`）：AgentServer 入口（`_request_language_context`）每个请求读一次：该用户保存过的值；没有则取管理面写下的集群默认（同一张表 `user_id` 为 `__default__` 的记录）；再没有为 `auto`。生效为 `zh` / `en` 时，无团队锁则本轮框架语与信封一起变成该语种；已有团队锁则只改最终回复。`auto` 不进入该分支。请求参数里没有对应字段，发送方不需要读取或携带它。个人版不读。
- **系统类回合**（cron / heartbeat / 跨会话）：与用户回合共用决议函数和入口读取。模型语言偏好为 `zh` / `en` 时信封用该语种；否则信封跟随框架语（内容检测，检测不出用界面语）。
- **码表**：界面 / 偏好 / catalog / 回合决议用 `zh`/`en`；harness / rail / agent-core 运行时用 `cn`/`en`。跨过去必须经 `to_runtime_language()`（`zh`→`cn`），禁止混写。
- 入口重绑回合 memo 后，`resolve_preferred_language()` 读到的是回合语，**不能**再当「界面/配置偏好」用。

本仓当前强制范围是 Web UI、AgentServer catalog、插件双语字段，以及本次触及的模型可见 prompt / rail / tool 描述与协议展示句（非全仓迁移）。TUI / IM / Desktop 若新增终端用户可见句，原则同上，但不假装本批规则已覆盖其资源栈。

不强制走双语栈：品牌 / 产品专有名、协议**码**（如 `[PERMISSION_DENIED]`，码后说明句仍跟决议语）、内部日志与诊断串、测试夹具、非展示常量。上传头 / 引用块等哨兵展示句不在此列。

验证：触及前端 locale / 相关 UI 时可跑 `npm run test:i18n-locales`（仅重复键与少数 OWNED 前缀对称，不能证明全仓双语齐全；同 PR 改两侧 JSON 仍是义务）；触及 catalog / `t()` 时跑 `tests/unit_tests/common/test_i18n_*.py`；触及语种决议 / notice 语种时跑 `tests/unit_tests/enterprise/test_preferred_language_memo.py`（或更窄 `-k`）。

## 运行时数据位置

排查某个 session 的行为（轨迹、工具调用、团队状态）时直接到这些位置取数，不要在源码或家目录里反复搜索。

- **数据根 `<root>`**：环境变量 `JIUWENSWARM_DATA_DIR`；未设置时为 `JIUWENSWARM_HOME`（默认用户家目录）下的 `.jiuwenswarm`。数据按所有权分层：**用户业务数据收敛到 `<root>/profile/`（统一用户数据目录，企业版挂共享卷 PVC/NFS，跨 agent server 共活）**，系统数据（IPC/锁/config/缓存/本机安装物/登录态）保持数据根原位（企业版不挂私有卷：数据根本身为 Pod 本地存储，仅 profile/ 经共享卷挂载；系统态随 Pod 生命周期，不共享）。取值函数集中在 `jiuwenswarm/common/utils.py`（`get_user_workspace_dir()` / `get_profile_data_dir()` / `get_workspace_root_dir()` / `get_agent_root_dir()` / `get_agent_sessions_dir()` / `get_runtime_state_path()` 等），新增路径一律走这些函数——**用户业务数据走 `get_profile_data_dir()`（zone 级：.trace/application_plugins）或 `get_workspace_root_dir()`（工作空间根，agent 子树与 .agent_teams/.agent_history/runtime_state 隔离数据）派生（落共享卷），系统数据保持数据根原位**。归类铁律：登录态 `auth/` 属系统态（机器域凭据副本，"每台机器一把"），不因"用户登录产生"归业务。
- **会话轨迹** `<root>/profile/agent/sessions/<session_id>/`（企业版租户在 `<root>/profile/profile_{tk}/agent/sessions/`）：
  - `metadata.json`：`mode`、`team_name`、`session_team_dispatch_mode`（autonomous / scheduled）、`model_selection`、`work_mode` 等会话级事实。
  - `history.jsonl`：每行一条事件。`chat.tool_call` 带 `tool_call.arguments` 与 `reasoning_content`；`chat.tool_result` 的 `rendered_result` 就是模型实际看到的工具返回文本；另有 `team.task`（看板事件）、`context.usage`、`chat.final`。
  - 归档会话在 `<root>/profile/agent/sessions_archived/`。
- **项目会话索引** `<root>/profile/agent/sessions_index/`（企业版为 `<root>/profile/profile_{tk}/agent/sessions_index/`）：agent 子树下可重建的派生数据。跨进程锁保护分片和 `meta.json` 清单，`dirty/` 存放待刷新会话的变更令牌。
- **会话运行态** `<root>/profile/runtime_state/<session_id>.yaml`（企业版租户在 `<root>/profile/profile_{tk}/runtime_state/`，随工作空间/租户隔离；当前模型、可用模型、语言、git 上下文；自 config/ 迁出），同目录 `<session_id>.<digest>.skill-retrieval.json` 是 skill 检索预算快照。
- **团队数据** `<root>/profile/.agent_teams/`（企业版租户在 `<root>/profile/profile_{tk}/.agent_teams/`，按租户隔离）：
  - `team.db`：所有团队的成员名册、任务、消息（SQLite，由 agent-core `openjiuwen.agent_teams` 维护）。
  - `<team_name>/`（web 会话默认 `jiuwen_team_<session_id>`）：`sessions/<session_id>/tasks/task-*.md` 任务正文；`team-workspace/prompts/` 是 `build_team` 时物化的全部系统提示词与工具描述（`infra/`、`tool/<domain>/`、`tool/fragments/`、`tool/tool.param.<lang>.md`），**不按 dispatch_mode 过滤**，成员可用文件工具读到；`team-workspace/artifacts/` 交付物；`workspaces/<member>_workspace/` 成员私有工作区。
- **日志**默认按服务保存在 `<root>/logs/` 下。AgentServer 的运行日志与权限检查结果位于 `server/`，Worker 的框架日志位于 `worker/`，网关日志位于 `gateway/`。业务代码通过 `jiuwenswarm/common/paths.py` 的日志路径函数获取目录。日志位置由 `config.yaml` 的 `logging` 段配置。企业版容器的控制台日志由部署方采集，文件副本保存在 Pod 本地。完整目录和配置方法见[日志指南](docs/zh/日志.md)。
- **观测轨迹库**（恒记录，`trajectory_ui` 开关只控制诊断入口展示）：`<root>/.trace/sessions/` 下每 session 一个 SQLite（+WAL/SHM，文件名 = 会话 ID 哈希；SQLite WAL 不上共享卷 → 留在数据根 Pod 本地存储，不迁移），路径解析见 `jiuwenswarm/observability/config.py`。

快速定位一个 session 的全部落点：

```bash
grep -rl "<session_id>" "<root>/profile/agent/sessions" "<root>/profile/runtime_state" "<root>/logs"
```

## 配置与智能体协作

始终使用中文交流。修改子目录前阅读其中的 `AGENTS.md`；同时遵守 `AGENTS.local.md` 的本地约束。不要提交 API 密钥、真实 `.env`、运行日志或覆盖率产物；配置模板放入 `resources/`。涉及文件与进程操作时兼顾 Windows、macOS 和 Linux。


## AI coding 流程与文档资产


历史追溯优先复用已有 Git 版本与原路径，未入 Git 的原稿在授权清理前保留仓外备份；默认不把全文 history 快照、恢复 JSON 或 ZIP 备份带入提交。具体边界见 [历史证据与版本追溯](.agents/skills/jw-design/references/document-metadata.md#历史证据与版本追溯)。

以下边界只区分实际 M/D/F/S/B/P 文档资产与技能维护：技能说明、模板和流程规范自身按普通文档维护，不因维护技能创建资产、取号、登记业务模块、建立关联或生命周期、生成迁移映射、强制保存原文或执行资产写入同步。任务明确要求保留证据时据实保留；模板实例化的实际文档仍遵循对应资产规则。

仅维护已有文档的正文、命名、元信息、引用或索引，不因此补建业务 D/F/P 或进入业务方案设计。只读任务只检查和报告；检查失败先定位，不自动切换为写入或扩大授权。涉及产品行为时按其实际范围单独判断流程和验证。

项目级技能位于 `.agents/skills/`，按当前任务阶段读取：

- `jw-coding-flow`：需求、设计、开发、检视与交付的流程入口。
- `jw-design`：需求分析、架构/特性方案、日期评审及设计生命周期。
- `jw-diagnose`：本地默认 `jiuwenswarm-start` 单实例多进程的观测准备、运行异常定位、证据分析及中英文报告。
- `jw-dev`：实现、行为测试、契约同步及 feature / bugfix 开发记忆。
- `jw-review`：统一代码检视入口，按 JiuwenSwarm 技术方向、模块 AGENTS/spec 与协议依据，重点审视工作区、提交或分支的行为差异及跨端影响，执行证据核对与复查交接，不限定 PR 场景。
- `jw-testing`：独立撰写转测资料，本地输出 `designs/testing/`，不进入设计索引。
- `local-ut`：提交 PR 前在标准 Docker 环境跑单测闭环，收集失败、修复回归，全量通过后生成并发布供 CI 门禁校验的证明；受影响范围仅用于快速验证。
- `project-maintainer`：按需维护项目知识库。

实际资产位于 `.agents/agent-docs/` 的 `designs/`、`specs/`、`feature-impl/`、`bugfix/`。
新设计使用 `D-YYYYMMDD-HHMM-<slug>`，feature / bugfix 使用 `F_` / `B_` 加 `YYYYMMDD_HHMM` 和主题。
时间采用 Asia/Singapore、精确到分钟，历史编号不调整。新模块关联使用已登记的逻辑模块 ID，代码范围填 files；旧路径声明随对应类型批次迁移。
流程、模板和索引工具见各技能；现有与迁入设计从 `.agents/agent-docs/designs/README.md` 进入。
core 的底层设计/spec 继续在 core 维护，不因依赖关系复制到本仓。提交、推送和 PR 遵循既有授权规则。


## D / F / B / S 文档约定

文档根目录为 `.agents/agent-docs/`；元数据、作者与索引规则见 `.agents/skills/jw-design/references/document-metadata.md`。

| 类型 | 用途 | 位置 |
|---|---|---|
| D | 开发前方案、取舍与真实评审/确认 | `designs/proposals/` → `active/` → `archive/`，保留 D/SDD 标识 |
| F | 实际实施、开发决策、设计偏差、验证与遗留 | 新文件直接放 `feature-impl/F_YYYYMMDD_HHMM_<design-topic>[_<implementation-topic>].md`，不再分模块子目录 |
| B | 故障现象、根因、修复决策与回归证据 | `bugfix/<module>/B_YYYYMMDD_HHMM_<slug>.md` |
| S | 当前有效契约、接口、状态与不变量 | `specs/<module>/S_NN_<slug>.md`，沿用已有编号 |

受管文档（含说明与生成索引）必须有 YAML frontmatter。新建时用当前仓库有效的 Git user.name 和 user.email 填写 author 和 author_email。新模板以 `author_pending: true` 标识待署名资料，首次同步可用 `--document` 或限定范围的 `--scope`。工具确认署名后移除标记。后续维护保留原署名，历史缺失邮箱留待核实。
不再使用 owner 字段；历史 owner 就是 author，迁移时优先将原值保留为 author，不丢失或用 Git 推断值覆盖。只有原 owner/author 均不存在且无法可靠追溯时才以 null 和 author_note 明示；模板占位在创建时由工具填入。
新 F 的 designs 只填一个本仓 D 的稳定标识，正文与该 D 相互链接，并声明实际业务模块和涉及文件。外仓协作注明仓库和版本。历史 F 与 B 保留原有的多关联、空列表及未知语义。
modules/files 记录实际模块和代码范围，不能用作者表示长期维护权或把历史设计当成当前实现事实。
文档收尾按 [只读检查与必要同步](.agents/skills/jw-design/references/document-metadata.md#同步与索引)：只读任务只运行 `python -B .agents/skills/jw-design/scripts/sync_documents.py --check`；仅改正文或链接时检查通过即可。新建、改名、迁移、元数据或必要索引更新才在已有授权内执行下述写入同步，检查失败不自动扩大写入范围：

```bash
python .agents/skills/jw-design/scripts/sync_documents.py --document <本次新建文档路径>
```

执行 Python 前按本仓要求初始化环境；--document 只处理指定文档；批量维护用可重复的 --scope 指明文档根内的实际文件或子目录。省略两者时仅刷新索引，不清理或重署源文档作者。写入前阻断选中资料/实际输出的错误及本次新造成的引用问题；无关未改资料的既有断链仍由全仓 --check 报告。工具维护根总索引及 D/F/B/S 分类索引，F 平铺后通过作者、模块、文件和关联 D 定位，不手工改索引。
这项同步是写作收尾，不安装 watcher/Git hook，不授权提交；检视阶段保持候选只读。转测资料继续由 jw-testing 独立管理，不进入正式索引。

## 模块概览与架构

业务模块登记在 `.agents/agent-docs/architecture/MODULES.yaml`，各仓独立维护。
MODULES.yaml 只定义模块标识、名称、职责、parent 与必要的跨仓 imports。
逻辑关联和代码范围在源文档 modules/files 中维护，不从目录推断所属模块。
M 固定使用 `architecture/<模块父链>/overview.md` 和 `architecture.md`，不进入 D 生命周期。
总索引每篇文档只列一次，展示逻辑模块、代码路径及来源和文档的映射；分类索引保留原有分组。
旧声明优先复用带固定 Git 来源的 DOCUMENT_MODULE_MAP.yaml，明确标注历史登记映射；未覆盖或有歧义时保留待映射。
源文档原声明不改，不补造当前代码归属；不额外生成每模块 INDEX.md。
已核实的文档级关联和辅助/治理范围的不适用结论写入过渡映射的 documents，限定具体路径与原声明，保留代码路径；源文档指纹变化后重新核对。
企业专属职责统一关联 enterprise 下的逻辑子模块；混合文档通过 documents.associations 叠加企业关联，保留原公共关联。
外仓业务范围明确标为“外仓引用”，保留来源仓库和原路径，不标为辅助、不编造未提供的外仓模块 ID。跨仓新模块仅兼容已核实指纹的旧登记；损坏、身份错误或未核实的对端登记仍报错。
architecture/INDEX.md 仅导航实际存在的模块概览与架构文档，不为无文档模块生成空页面。
生成与只读校验复用 `sync_documents.py`，保留 develop 的作者与邮箱规则。
未迁移类型继续通过现有路径查阅，跨仓 imports 仅在实际引用外仓模块时读取。

受管 F 只写入 `.agents/agent-docs/feature-impl/`。旧目录及分类索引已退役，历史来源按迁移映射和固定 Git 版本追溯。业务模块已有的 `docs/features/` 原稿及入口保留。
