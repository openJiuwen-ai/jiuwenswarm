---
name: jw-dev
description: 在 JiuwenSwarm 项目中落实已确认方案，编写实现与测试，并维护 specs、features、bugfix、实现偏差和开发交接记忆。适用于开发落地阶段；新方案的设计与评审使用 jw-design。
---

# jw-dev

历史追溯优先复用已有 Git 版本与原路径，未入 Git 的原稿在授权清理前保留仓外备份；默认不把全文 history 快照、恢复 JSON 或 ZIP 备份带入提交。具体边界见 [历史证据与版本追溯](../jw-design/references/document-metadata.md#历史证据与版本追溯)。


以下边界只区分实际 M/D/F/S/B/P 文档资产与技能维护：技能说明、模板和流程规范自身按普通文档维护，不因维护技能创建资产、取号、登记业务模块、建立关联或生命周期、生成迁移映射、强制保存原文或执行资产写入同步。任务明确要求保留证据时据实保留；模板实例化的实际文档仍遵循对应资产规则。

仅维护已有文档的正文、命名、元信息、引用或索引，不因此补建业务 D/F/P 或进入业务方案设计。只读任务只检查和报告；检查失败先定位，不自动切换为写入或扩大授权。涉及产品行为时按其实际范围单独判断流程和验证。

从已确认的设计或明确的开发任务接入，阅读目标目录的 AGENTS.md、当前代码、测试及相关 spec。
先确定验收场景、实现边界与受影响契约，再按实际依赖安排开发。
普通修复无需被强制扩成完整设计流程；出现未确认的方案选择或方向级变化时，返回 `jw-design`。

## 实现与开发记忆

1. 需要拆分开发单元、依赖或跟踪交付时，读取
   [feature-development-plan-template.md](references/feature-development-plan-template.md)。
   计划中的并行机会不是自动启动多代理的授权。
2. 实现与必要测试同步推进，运行与变更相关的行为测试，记录真实结果、未执行项及限制。
   遵循现有 Python 环境与编码规范，不运行格式化工具、静态检查、`make check` 或 `make format`。
   强制范围内的终端用户可见文案（见根 `AGENTS.md`「国际化」）须与 zh+en 资源同一变更集交付；
   触及前端 locale 时可跑 `npm run test:i18n-locales`（非全仓双语证明），触及 catalog / `t()` 时跑
   `tests/unit_tests/common/test_i18n_*.py`。
3. 契约变化及时维护 `.agents/agent-docs/specs/<module>/`；写法见
   [spec-template.md](references/spec-template.md)。spec 描述当前有效约束，不积累进度日志。
4. 设计是开发前资产；features 是开发落地后的实施与决策归档。一次连贯特性在
   `.agents/agent-docs/feature-impl/` 记录实际实现、实际决策及 why / why-not、设计偏差、验证和遗留；
   引用稳定设计标识与相关 spec，不复制整篇设计，不向设计回填实际结果。
   根因涉及契约或定位过程值得复用的修复，在 `.agents/agent-docs/bugfix/<module>/` 留存现象、根因和证据。
   可复制 [feature.md](assets/templates/feature.md)；详细结构及开发文档记忆规则见 [development-memory.md](references/development-memory.md)。
   修改应用 Harness、服务或接入层时另读 [swarm-documentation.md](references/swarm-documentation.md)，按实际目录维护契约和消费方。
5. 读到文档与代码不一致时，核实后修订当前 spec / 记忆，明确设计意图、实际实现和验证结果。
   归档设计的方向不重写；偏差写在开发记录，方向变化交回设计阶段。

## 决策归属、行为证据与故障复用

- 记录实施前按 [决策归属与替代](../jw-design/references/decision-records.md) 判断续写或新建，明确旧结论的效力；不重写历史验证事实。
- 按 [行为验证与证据](references/behavior-evidence.md) 选择实际入口、模型/用户可见结果和独立副作用验证；快照不能自己生成自己的正确性依据。
- 证据写入已有实施/故障记录，注明候选、环境、覆盖及重验条件；只重验受后续变化影响的范围，不把旧版本通过直接当成新版本通过。
- 有复用价值的根因按 [防错模式提炼](references/defensive-patterns.md) 更新所属 AGENTS/spec 与回归；不为普通修复机械新增模式文档。

按 [因果流程与资料可信度](references/context-and-flows.md) 选择上下文、追踪跨边界影响，
资料缺失时直接从源码和现有证据推进，不先建设全仓知识库。验证后同步本次影响的规则、契约和已有模块/流程资料，
交接明确盘点、理解、检视与验证各自的覆盖和仍待完成部分。

## 命名

- 新 P 平铺在 `.agents/agent-docs/development-plans/P_YYYYMMDD_HHMM_<topic>.md`，用实际创建时间（Asia/Singapore）和小写短横线主题，id 与文件名去掉扩展名后相同。模块关系写在 modules。历史迁移保留原 ID、作者及时间精度，不补造日期或分钟。
- 新 F：稳定 id 为 `F_YYYYMMDD_HHMM_<slug>`；文件平铺于 `feature-impl/F_YYYYMMDD_HHMM_<design-topic>[_<implementation-topic>].md`，唯一归属一个本仓 D，并与 D 建立正文双链。
- 新 bugfix：`B_YYYYMMDD_HHMM_<slug>.md`。
- 时间使用 Asia/Singapore，精确到分钟，创建后修订不改名。
- 完整标识包含主题；同一分钟不同主题可并行建档。重名时确认是否续写同一记录，否则细化主题，禁止覆盖。
- 历史 F 保留稳定 ID、原署名、原时间精度和原文；获准迁移时只调整展示路径并保留原路径直达映射。B 和 spec 的既有编号及目录规则保持。
- 每个事实保留一个维护位置，其余文档以标识或链接引用，避免复制当前契约与进度。

## 设计交接与归档

设计生命周期和字段复用 [lifecycle.md](../jw-design/references/lifecycle.md)，不重复定义。
开始实际开发时将已批准设计移到 `designs/active/`，同步 `stage`、`status`、日期；
设计作者、评审人、状态与日期继续以设计 frontmatter 为唯一来源；计划及 features 引用该处。
随实现将版本、实现定位、实际决策、偏差、验证证据和遗留归档到 features，
不在设计中填写 `implementation` 或实际执行章节。设计中的验证计划只定义预期与通过条件。
目标方案需要变更时返回 jw-design，经确认后按日期更新设计，不把意外实现自动写成已确认方案。
根据真实测试和交付结论更新状态；仅在交付得到确认后移入 `designs/archive/`。
迁移保留设计标识和附件，更新索引；索引命令见 `jw-design`。
feature 的写法还可参考 [feature-design-template.md](../jw-design/references/feature-design-template.md)
中明确标注供开发阶段使用的证据、偏差与归档指导；设计正文唯一模板不作为实施归档模板重复复制。

完成后交给检视阶段：变更范围、设计/spec 依据、测试证据、已知风险、未完成项。
需要转测文档时，将实际实现版本、范围和测试证据交给 [jw-testing](../jw-testing/SKILL.md)；
转测资料的撰写与状态维护由该 skill 负责，开发阶段继续维护实现和测试本身。
遵循模块提交组织要求，先展示具体提交计划并取得用户确认；不自动提交或创建 PR。

## 文档元数据与索引

遵循 [作者、设计关联与索引规则](../jw-design/references/document-metadata.md)：受管文档以 frontmatter 标注 Git author，移除 owner；新 F 平铺在 feature-impl/，必须唯一归属一个本仓 D；历史 F 和 B 保留原 designs 语义。
文档收尾遵循 [只读检查与必要同步](../jw-design/references/document-metadata.md#同步与索引)：只读任务使用 `--check`；仅改既有正文或链接，检查退出 0 即可收尾，不执行无变化的写入同步。新建、改名、迁移、元数据或实际过期索引仍在既有授权范围内同步；失败先定位，不扩大写入范围。技能维护本身不以资产同步为收尾前置条件。
新故障记录可复制 [bugfix.md](assets/templates/bugfix.md)。
