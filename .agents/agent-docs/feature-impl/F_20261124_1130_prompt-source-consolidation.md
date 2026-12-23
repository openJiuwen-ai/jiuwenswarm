---
id: F_20261124_1130_prompt-source-consolidation
title: 普通 Code 与共享英文提示词原地精简
type: F
author: MengHan18
author_email: hanmeng22@huawei.com
modules:
- jiuwenswarm/agents/harness
- jiuwenswarm/common
files:
- jiuwenswarm/agents/harness/code/prompt
- jiuwenswarm/agents/harness/common
- jiuwenswarm/common/tool_display.py
designs: []
design_note: 依据用户明确授权的提交版整理任务及已确认的共享英文原地精简范围，无独立仓内设计编号。
path_time: '11:30'
path_time_note: 保留原文件名中的分钟精度。
path_date_note: 原稿 .agents/agent-docs/features/F_20261124_1130_prompt-source-consolidation.md
  的原日期；固定 Git 来源见 migration_revision / migration_blob。
path_topic: prompt-source-consolidation
path_date: '2026-11-24'
migration_previous_sources:
- migration_source: .agents/agent-docs/features/F_20261124_1130_prompt-source-consolidation.md
  migration_revision: d98c53bff1d3983ec52d6298dccd28b06356297e
  migration_blob: 4b3ad7d2f4900bf047ad77ed961d324b96a54517
  migration_sha256: d64f3d0c40c13e78098711e70fe8d45beba837e99ac32197cdfb1bfc1b5b0736
- migration_source: .agents/agent-docs/features/F_20261124_1130_prompt-source-consolidation.md
  migration_revision: 3d530bd0074be50fc64092c4a4d151a90be923a6
  migration_blob: 4b3ad7d2f4900bf047ad77ed961d324b96a54517
  migration_sha256: d64f3d0c40c13e78098711e70fe8d45beba837e99ac32197cdfb1bfc1b5b0736
migration_source: .agents/agent-docs/features/F_20261124_1130_prompt-source-consolidation.md
migration_revision: 693cb25fb009cad1bd39f13a52269c4ddabc2682
migration_blob: 4b3ad7d2f4900bf047ad77ed961d324b96a54517
migration_sha256: d64f3d0c40c13e78098711e70fe8d45beba837e99ac32197cdfb1bfc1b5b0736
---

# 普通 Code 与共享英文提示词原地精简

日期：2026-11-24。范围为已有英文提示词的维护方式收敛，保留工具集合、参数结构、Skills、权限及按需派生能力。

## 实施与取舍

直接在原 section、metadata provider 和宿主生成入口维护简明英文，不再复制完整英文再做条件替换。Code 专有任务规则保留在 Code builder；共享规则会同步影响 Work 等消费者的英文提示词。中文说明保留既有语言路径。

动态目录从实际配置构造，保留类型、用途、自定义说明与浏览器能力限制，不解析先前生成的长文本。UI 参数仅在既有模型视图注入点生成，不回写执行 schema。

拒绝继续维护原文指纹和第二套 brief 文案：这种方案会增加维护成本，并在原文更新后静默回退。也不全局按工具名改写第三方说明，不把冻结抓包名单当作当前注册表。

## 验证与交接

使用 Python 3.11 定向验证元数据、动态目录、恢复、授权、Code 装配及共享宿主消费路径；最终请求和候选差异另行记录。已完成最终候选的完整 AgentServer Code/TUI 真实云端请求：HTTP 200 / PONG，Skills 开启，22 个工具声明与已审视样本一致，17 个系统块保留。Code 探索建议迁移到 Code 自身工具规则；隔离路径变化单列，不修改其他规则来追求 token 数。

本地定向测试不替代 SWE-bench、Linux 平台或模型质量验证。正式集成应先合入 core，再更新宿主的官方依赖；不提交个人私仓依赖和测试构建版本。

本轮相关回归 219 项通过；一项文件投递重定向测试在 Windows 创建目录符号链接时因 WinError 1314 失败，明确排除后未计入通过数。该测试未作为产品失败修复，也未削弱其断言。

## 2026-11-30 上游同步

在最新 upstream/develop 上重放 submit 的三项功能提交。冲突按“保留上游新增能力，同时优先保留 submit 的精简结果”处理：保留 Kernel、general-purpose 公共构建入口、runtime_prewarm、回复语言归一化及可见推理语言规则；继续使用 todo_write，个人 Work 默认英文且不改变企业版语言策略。审批卡仍独立使用界面语言。

call_goal 仍只向 bash、task_tool、subagent_spawn、subagent_send_input 的模型视图注入，其他工具不恢复该参数。注释保持单句短文案，显示值上限仍为60字符；保留上游新增的按界面语言刷新机制，不覆盖工具自带定义，不污染执行 schema。系统说明同步限定为“有该参数的工具”，避免要求所有工具填写。

清理自动合并留下的已删除 Todo 兼容模块导入；测试按上游新的路径接口、文件投递参数位置及界面语言规则更新，仍验证目录边界、四工具白名单、schema 隔离和语言切换。验证结果以下述最终候选记录为准，历史抓包不作为本轮新代码的云端验证。

本轮使用 Python 3.11、配套 agent-core 源码与最新上游声明的 Gateway，11个文件共168项定向测试通过；进一步恢复单句 call_goal 短说明后，涉及注释、四工具白名单、运行语言及目录边界的53项再次通过。前端子 Agent 活动与状态两组共51项通过。本轮未重新抓取云端请求、构建 wheel 或运行 SWE-bench；正式依赖仍需等待配套 agent-core 的 todo_write 改动合入，不改写为个人仓库依赖。


## 2026-11-30 对齐已合入的 agent-core

在 upstream/develop 的 5f10394ad 基线上重新 rebase submit 的三项功能提交，无冲突；保留上游新增的企业级 swarmflow 策略来源以及 submit 原地精简、todo_write、四工具 call_goal 白名单与 Work 默认英文规则。原分支已推送备份 backup-swarm-submit-before-core-merged-20261130。

正式依赖改为官方 agent-core 已合入的 bd670c47a83bb464632dcd55e70d8c4c790b2574：同时更新项目依赖、uv override 中普通及各 extras 声明、uv.sources 的版本，使用 uv 重新生成 uv.lock。共339个包，只有 openjiuwen 的 Git 来源发生变化，其它包的版本和来源保持不变；离线 lock --check 已通过。没有写入个人私仓地址或通过手工修改锁文件伪造解析结果。

对照 core 的 SysOperation Todo 存储契约复查发现，StreamEventRail 的待办展示与 DeepAdapter 的中断取消仍自行构造默认本地 TodoWriteTool，沙箱模式下会读取宿主机路径。两处现显式传递 deep_config.sys_operation，与主 Agent 的 TaskPlanningRail 使用同一文件系统后端。已有本地取消测试显式绑定原工具的 operation，避免 MagicMock 自动生成假后端掩盖配置事实。

在现有 test_deep_adapter_interrupt.py 中补充 stream / interrupt 两个回归参数，用提供方文件系统替身保存数据、验证实际读写路径、条件写版本及宿主路径始终不存在。修复前两项均失败，日志显示误用了 local fs；修复后验证展示读取提供方待办，取消通过相同后端提交状态更新。该用例覆盖宿主传递与消费，不等于真实远端沙箱验收。


验证环境为现有 .venv 的 Python 3.13.5，PYTHONPATH 明确指向本次 Swarm worktree 与官方已合入 core 的干净源码；路径和 SHA 已记录到仓库外 verification JSON。第一组6个文件共223项通过：中断及取消、StreamEventRail、CodeTaskPlanningRail、共享 Todo 元数据、工具发现语言和 AgentServer 模式装配。未把源码组合验证冒充为已安装 wheel 或远端容器验收。未重跑云端抓包、构建 wheel、SWE-bench 或远端 CI。


补充执行 call_goal 展示、Code 提示词契约及收敛三组回归，29项通过；两组共252项通过。文档同步工具已执行，剔除了其对未涉及历史条目的索引清理与排序变化，本次不扩大归档范围。


## 2026-12-01 静态检查排版修复

本轮按用户提供的11条静态意见处理，仅修改4个生产 Python 文件的源码排版：清理 Code builder 已移走模块留下的分隔注释及多余空行，补足 AskUser 顶层函数前的空行，将共享和运行时英文提示词拆为相邻字符串字面量。修改前后 AST 完全一致，提示词字符串内容、空格和换行保持不变，不改变工具、权限、运行时逻辑或配置。

按用户最新指示，UT修复暂停。此前尝试的测试、源码扫描及ADX部署配置改动已从工作区撤回，未包含在本次提交中；补丁和验证日志仅保存在仓库外 prompt_capture/runtime，供后续需要时恢复。原有UT失败并未因本次静态排版修改而解决，不宣称UT或远端静态检查已通过。

本次静态提交以源码语法、AST一致性及Git差异作为本地验证依据；未为静态修复安装依赖或构建环境/wheel，也未运行本地格式化/静态检查工具。常见问题的人话版笔记另放于用户指定的 docs_design/2流水线检查。修复作为99573eb16之后的新提交追加，不改写同事的提交。


## 2026-12-01 恢复并完成清单对应的 UT 迁移修复

用户重新授权按失败清单继续修复后，从已保存补丁恢复测试与配置改动；静态修复提交974e236f5保持不变，本轮在它之后追加独立提交。当前恢复状态以本节为准，上一节的暂停记录保留为当时事实。

- 提示词断言跟随现有短文案：环境/目录/媒体和浏览器规则改为检查现有表述，同时保留项目与cwd区分、实际路径、动态附件、内部目录边界、浏览器授权与恢复条件。生产提示词未修改。
- Work默认英文：输入拦截、Web工具schema、CUA禁止绕过规则及会话并发拒绝使用英文预期；继续验证输入限额、未发送事实、能力门控、workspace与并发租约。部分旧用例名称及参数ID随语言和接口迁移更新，没有删除用例来规避失败。
- Todo统一为todo_write：更新权限静态分类、终态路由与Office能力集合，ADX部署模板同步替换已移除的todo_create/todo_list许可。todo_insert/complete/remove的兼容提示仍保留；新增4个反向用例确认已移除的工具名不会获得终态自动授权。
- 配置mock在每次请求内保持稳定，在两个请求之间切换auto/manual，去掉get_config恰好调用两次的脆弱假设。原有工具不卸载、上下文和执行授权断言保留。
- Symphony导入守卫保留原facade白名单、私有模块禁令及唯一历史迁移例外。只跳过依赖/缓存目录；含symphony标识的生产源码仍做完整AST解析。以最多8个线程并发读取文件，解析与验证在主线程执行；新增3个嵌套/别名/私有导入回归。未延长60秒超时或跳过该测试。

本轮使用现有Python 3.13.5环境，显式运行清单关联节点（接口迁移后使用新参数ID，中英文目录规则一起覆盖）及新增回归，35项通过，耗时144.29秒；源码守卫单项调用36.95秒，在 --timeout=60 下通过。日志与JUnit XML保存在prompt_capture/runtime/swarm-ut-1201-resumed-targeted.*。此结果限定为相关回归；全量UT与远端CI需独立确认。

改动范围为11个测试文件、1个ADX部署模板和本记录；生产运行时/提示词源码、pyproject.toml、uv.lock均未变动。本轮未安装或升级依赖，也未构建环境或wheel。仓库未执行格式化或静态检查工具。


## 2026-12-01 分批评审边界

按用户确认，将完整提交版按语义拆开。Todo 接口及其依赖、权限、前端、配置和测试已抽取到
`prompt/todo-write-submit`；本批 `prompt/harness-brief-submit` 以其为基线，只包含剩余的
Code/共享英文精简、工具说明与 call_goal 收敛、个人 Work 默认英文及相应测试。
同文件内的 Todo 迁移段落已在第一批交付，不再把待办注册或存储实现作为本批新改动。

原完整提交分支与同事历史保持原样。两批合并后的生产代码应与原完整快照
`2e2bb36773bc53ee38c12f6af1e102ad8b65e7f2` 一致；额外保留一条迁移协议检查及本批拆分说明。
必须先将 Todo 批次合入 upstream/develop，再更新本批基线和提交正式 PR。
当前叠加到私人分支的文件数不等于目前直接对 develop 提交的文件数。

这里按 JiuwenSwarm 自身的代码拆分。官方 core 已将提示词与 Todo 一起合入，
第一批更新 core 依赖时也会带入其已合入的提示词；不能将本次分批当作 core 内部的独立消融实验。

分批验证复用现有 Python 3.13.5 与官方 core bd670c47，不安装环境、构建 wheel 或运行模型任务。
第二批主组先有443项通过；新增迁移检查曾将 Todo 说明位置写死在静态正文，
精简后已检查 Code 正文与实际运行时提醒，仍断言新协议和旧接口不再出现。
对应 Code 四文件40项全部通过。按 XML 的 classname/name 合并并以复测结果覆盖后，
468个不同用例通过，另有5项 Symphony 导入规则检查通过，共473项；无跳过或失败。
没有放宽原有 timeout 或移除断言来获得通过。本地验证不替代远端 CI、真实沙箱和 SWE-bench。

第一批为37个文件，第二批相对第一批为32个文件。两批生产代码及依赖锁与原完整版逐文件一致；
额外差异限于拆分文档、索引及新增的一条 Todo 协议回归检查。

## 2026-12-01 Todo 合入后的上游对齐

Todo 批次已合入官方 develop `7b849744cdd135e57ccff2bbfa299450e7bfb253`。
本轮仅重放提示词提交180eb4337，不重复携带已合入的 Todo 提交；重放前分支已备份并推送为
`backup-harness-brief-before-upstream-20261201`。本节接续上一节的分批安排，上一节的 SHA、
逐文件一致性及473项验证属于重放前快照，不作为新基线的验证结果。

- Office 冲突保留上游 Event 控制、finally 释放和模板验证，只将并发拒绝断言适配为英文。
- Symphony 冲突保留上游 facade 规则、导入节点过滤语义及缓存的 legacy_migration 路径；
  延续并发读取和完整 AST 检查，不恢复串行扫描、不延长 timeout、不删除检查。
- 其他生产改动自动合并。Code builder、共享/浏览器/运行环境等主要精简文案与备份保持一致，
  interface_deep 等共享入口保留上游新增实现。
- pyproject.toml、uv.lock 与上游逐文件一致，继承 core 5eba664c、E2A 15146004 和 Gateway 47ffa704；
  `uv lock --check --offline` 通过。当前对官方 develop 的真实 PR 差异为32个文件。

第一轮测试在收集阶段被上游新增的 Windows 数据迁移/符号链接权限检查阻断，尚未执行用例。
随后使用独立临时数据目录及上游支持的 JIUWENSWARM_DATA_LAYOUT=legacy 启动回归；
该环境设置仅存在于仓库外测试启动脚本，没有写入产品配置或修改迁移实现，也不验证迁移功能。
复用现有 Python 3.13.5 与 core 5eba664c 的干净缓存源码，475项定向回归全部通过，
包含两处冲突、Code/工具/目录边界、语言切换及运行时附件。未重新同步已安装依赖，
本机已安装 E2A 仍为10ad4a2e，不将该组合冒充为完整锁定依赖安装后的验证或远端 CI 通过。
日志及 JUnit 为仓库外 `prompt_capture/runtime/swarm-harness-rebase-1201-isolated.*`；
本轮没有安装依赖、构建 wheel、重新抓包或运行 SWE-bench。

## 2026-12-02 提示词批次流水线修复

本轮在 `prompt/harness-brief-submit` 上接续修复，采用新提交，不合并或改写同事的历史提交。

1. 浏览器规则：采纳检视意见。英文压缩文案明确补回 code/script execution 禁止项，
   与中文的代码执行、Shell、子进程及直接启动浏览器限制一致；仍通过同步 browser_agent 完成任务。
2. 用户可见语言：采纳检视意见。个人 Work 的模型提示词继续默认英文，超长输入、会话忙、
   AskUser 交互及熔断终止消息改走用户可见语言解析；中文界面的这些提示不再跟随模型变成英文。
   权限组的 language 参数实际用于 AskUser Rail，不代表权限系统所有卡片；不改授权判定。
   维护超长输入、Office 并发拒绝断言，并增加双向语言组合及历史 Work 模式的回归覆盖。
3. 行宽：拆开 Output Rules 的长字符串字面量。比较调整前后的完整 AST，
   包括所有字符串值，确认一致；没有为了行宽改写模型实际收到的文本。
4. 分层检查：失败来自本次基线已合入的上游，而非提示词精简新增依赖。
   `model_resource_handlers.py` 与 upstream/develop `7b849744c` 一致，
   已有两处 enterprise 配置校验依赖尚未纳入燃尽清单；同时 schema.message 的旧依赖已经消失。
   本轮同步这份存量清单，移除失效条目、注明新存量来源；不关闭规则或扩大允许的依赖范围。
   这只校准上游依赖基线，没有消除企业模型选择的跨层依赖；后续解耦仍需单独完成。
5. 内置技能目录 UT：流水线实际扫描出了 te-experiment 等五个额外技能，
   但该用例只应验证 workswarm-builtin 的提示词。改为将真实发布的目录入口 SKILL.md
   复制到临时目录，仅向 SkillUseRail 传入该入口目录。保留唯一名称、两项能力简介和
   1700 字符限制，新增旁边安装五个其他技能的场景；不删除额外技能或修改生产发现逻辑。

验证：第一轮509项中508项通过，剩余一项是输入超限提示的第二处英文断言，已同步为中文。
随后针对完整语言/输入拦截测试文件及两个技能目录场景复测，121项全部通过；按 classname/name
合并并以复测覆盖后，共509个不同用例通过，无失败或跳过。分层检查及浏览器、Office 并发、
Code 提示词等检查均在该范围内。记录为仓库外 prompt_capture/runtime/swarm-harness-ci-1202*.log/xml。
文档同步工具已运行；未保留其与本次正文变更无关的旧索引清理。
测试使用现有 Python 3.13.5、core 5eba664c 缓存源码和隔离数据目录；
没有安装依赖、构建环境、出包或请求模型。Linux/Python 3.11 的流水线仍需以新提交实际运行确认。

## 2026-12-02 再次对齐 upstream/develop

从官方拉取 develop 至 `9b3768bb2610753cdd1f5025ead0d9ab16e67bec`，
将本分支的两个提交依次 rebase，保留原提交划分与作者。
重放前快照 `6750dd6c5e63cc0563b065d5786f86560948ad4e` 已保存为
`backup-harness-brief-before-rebase-20261202-6750dd6c5`。

- 分层检查冲突采用上游：上游已把企业模型选择校验从 common 移至宿主注入，
  两处跨层依赖已消除，不再需要上一节针对旧基线记录的存量条目。
  scripts/check_layering.py 与新上游完全一致，未放宽规则。
- 技能目录测试合并双方意图：保留临时目录和额外五个技能的回归覆盖，
  同时采用上游 enabled_skills=[BUILTIN_CATALOG_NAME]，从目录中显式选择目标入口。
  继续检查唯一名称、能力简介和长度限制。
- 上游原生图片传递使用 multimodal_image_files_for_context(ctx) 的修复保留；
  运行环境提示词继续使用本分支的精简文案。
- Code builder、共享/浏览器提示词、工具检索及 call_goal 展示与重放前快照逐文件一致。
  浏览器禁止代码执行的规则、Work 模型语言与界面语言的分离均保留。
- pyproject.toml、uv.lock 采用上游：core 仍为5eba664c，Gateway更新为e59a7ee0；
  未同步本机安装环境，不把现有旧版 Gateway 的测试组合当成完整锁定依赖验证。

本轮主回归共收集509项，前508项均通过；最后的分层扫描被仓库外启动脚本额外设置的
pytest 60秒上限中断，因进程退出未生成主组XML。未修改仓内测试或延长其超时，
改为按原用例的subprocess timeout=300独立复测。原生图片上下文、图片状态及SwarmFlow
回复另有73项通过。分层按原设置独立复测通过，pytest报告耗时198.19秒，
本轮合计582个不同用例通过。
记录位于仓库外 prompt_capture/runtime/swarm-harness-rebase-1202*；主组通过数按中断前
控制台的508个通过标记核对，另外的73项和分层单项各有独立JUnit XML。
本轮未安装依赖或构建wheel。

## 2026-12-02 媒体提示断言与文件投递回显补漏

继续修复同一提示词 PR 的两条机器人意见，均采纳：

- 英文媒体 UT 与第一条意见是同一个问题：测试仍断言精简前的文案。
  同步为新文案的短前缀，并明确检查恢复图片时没有 runtime.current_media 附件、
  新请求没有图片时存在该附件；保留中英文场景与图片恢复语义，不改生产媒体逻辑。
- 个人 Work 的 send_file 回显仍消费模型语言，中文界面会收到英文发送结果。
  首次注册改用用户可见语言；复用工具的 update_runtime_context 也传入语言，
  覆盖会话中途切换界面语言。工具说明/schema 继续使用模型运行语言，授权规则不变。
- 新增双向 UI/runtime 组合测试：通过真实 send_file 流程发送临时文件，仅模拟推送和历史落盘，
  断言成功文案跟随界面语言；再切换界面语言，断言同一个工具实例的下一次回显跟随更新，
  同时检查模型运行语言及工具 schema 不被界面语言带偏。

本轮105项定向回归全部通过，耗时57.43秒，覆盖完整的runtime_prompt_model_identity、
send_file_activation、tool_discovery_language、send_file_execution_consumer和发送去重测试文件。
上轮582项的范围未包含runtime_prompt_model_identity，本轮补充该文件整体回归，未将上轮结果
视为已经覆盖这一场景。使用现有 Python 3.13.5 与 core 5eba664c 缓存源码，
没有安装依赖、构建环境或出包。记录在仓库外 prompt_capture/runtime/swarm-harness-review-1202-sendfile.*。
