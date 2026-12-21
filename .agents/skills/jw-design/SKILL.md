---
name: jw-design
description: 在 JiuwenSwarm 项目中分析需求、制定架构或特性方案、编写与评审设计文档，形成可交给开发阶段的已确认方案。适用于设计阶段；实现、测试和开发记忆维护交给 jw-dev。
---

# jw-design

历史追溯优先复用已有 Git 版本与原路径，未入 Git 的原稿在授权清理前保留仓外备份；默认不把全文 history 快照、恢复 JSON 或 ZIP 备份带入提交。具体边界见 [历史证据与版本追溯](references/document-metadata.md#历史证据与版本追溯)。


以下边界只区分实际 M/D/F/S/B/P 文档资产与技能维护：技能说明、模板和流程规范自身按普通文档维护，不因维护技能创建资产、取号、登记业务模块、建立关联或生命周期、生成迁移映射、强制保存原文或执行资产写入同步。任务明确要求保留证据时据实保留；模板实例化的实际文档仍遵循对应资产规则。

仅维护已有文档的正文、命名、元信息、引用或索引，不因此补建业务 D/F/P 或进入业务方案设计。只读任务只检查和报告；检查失败先定位，不自动切换为写入或扩大授权。涉及产品行为时按其实际范围单独判断流程和验证。

设计资产根目录为 `.agents/agent-docs/designs/`，所有路径均相对 JiuwenSwarm 仓库根目录。
先阅读相关模块的代码、测试、spec 和已有设计，区分当前行为、目标方案与待确认假设。

## 工作流程

1. 从具体场景说明问题、目标、范围和非目标，确认影响的模块及契约。
2. 根据任务选择文档，不强制每次都写齐所有类型：
   - 整体定位与工作链路：[overview-template.md](references/overview-template.md)。
   - 模块职责、协作与系统约束：[architecture-template.md](references/architecture-template.md)。
   - 一次行为变更的详细方案与取舍：[feature-design-template.md](references/feature-design-template.md)。
3. 需要独立评审与阶段跟踪的设计，复制唯一模板 [design.md](assets/templates/design.md)。
   它整合了设计管理字段、详细方案与日期评审记录；reference 仅提供指导，不再包含第二套可复制正文。
   作者、评审人、状态、日期等元数据统一保留在设计 frontmatter。
4. 评估主要备选方案，说明选择依据、失败路径、兼容与迁移影响、验证方案及未决问题。
   成稿时按 [writing-guide.md](references/writing-guide.md) 核对表达与事实边界。
5. 根据反馈迭代；只有用户或实际评审者明确确认后才记录批准。不得自行填写审批结论或评审人。
6. 交接已确认的目标、设计标识、受影响契约、验收场景、待决问题给 `jw-dev`。
   用户只要求设计时，在交接处停止，不自动进入实现。

## 决策维护与验证交接

新建或修订方案前按 [决策归属与替代](references/decision-records.md) 查找已有决定，
说明本次是续写、独立新决定还是替代；真实备选及代价据实记录，不为套模板虚构方案。
验收条件覆盖受影响的模型/用户可见结果、实际入口与副作用；验证选择参考
[行为证据](../jw-dev/references/behavior-evidence.md)，此阶段只定义预期与通过条件，实际执行归开发记录。
设计交接同时指出旧决定仍有效的范围及需核实的消费者。

对跨边界方案按 [因果流程与资料可信度](../jw-dev/references/context-and-flows.md) 核对产生方、状态权威、载体、消费/恢复与最终结果。
既有项目地图只作导航；方案依据区分已证实、推断与待核实，明确未追通的关键关系，不以设计稿完整替代实现或验证证据。

## 命名与生命周期

- 新设计的稳定 `id` 使用 `D-YYYYMMDD-HHMM-<slug>`，例如 `D-20261021-1530-message-routing`。
  时间使用 Asia/Singapore，精确到分钟；slug 为小写英文短横线主题，属于完整标识的一部分。
  完整名称存在时，先辨认是同一设计的续写还是不同设计；不同设计使用更具体的 slug，不覆盖、不分配递增号。
- 每目录含 `design.md` 和可选 `assets/`，初始位置是 `designs/proposals/`。
- 新文档的 `modules` 可不关联（缺省、null 或 [] 只告警）；填写时必须使用已登记的逻辑模块 ID，错误关联报错，外仓使用 `<repository>/<module-id>`；
  实际代码范围填 `files`。旧目录声明随对应类型批次迁移，分类索引继续兼容原有模块与生命周期展示；
  总索引显式保留待映射及历史声明，`domain` 不代替逻辑模块。
- 已有 SDD 编号及历史文件名保持不变。[sdd-id-registry.md](../../agent-docs/history/document-governance/sdd-id-registry.md) 仅是历史台账，新设计不登记、不取号。
- 本阶段管理 `draft → in-review ⇄ changes-requested → approved / rejected`。
  评审与设计修订按实际日期追加记录并更新 `updated`，不维护递增 `version`；历史版本字段保留兼容。
- 设计文档是开发前的方案资产，仅包含设计与验证计划。实际实施、决策、偏差、验证结果和遗留
  由 [jw-dev](../jw-dev/SKILL.md) 归档至 features，不回填设计正文或 `implementation` 字段。
- 阶段、状态及字段见 [lifecycle.md](references/lifecycle.md)；开发阶段可维护设计的迁移与归档管理字段，
  目标方案变化需返回设计阶段确认后按日期修订。
- 草稿和被否决设计不是生产实现依据；已归档设计属于历史证据，当前行为仍须核对代码和 specs。
  按稳定标识引用设计，通过索引定位当前路径。

## 索引工具

从 JiuwenSwarm 根目录激活 `.venv` 并设置 `PYTHONPATH` 后执行：

```bash
python .agents/skills/jw-design/scripts/generate_index.py --root .agents/agent-docs/designs
```

工具依赖 PyYAML，复用 JiuwenSwarm 环境，不创建独立虚拟环境。迁入的 `validate_frontmatter.py` 为可选文档工具，
不作为流程门禁；仓库禁止静态检查时不执行。旧格式资料保留原格式与历史标识，由文档总索引和 DOCUMENT_HISTORY_INDEX.md 定位；原路径通过固定 Git 版本追溯。
遵循仓库的提交与权限规则，设计确认不授权提交或创建 PR。

## 文档元数据与索引

遵循 [作者、设计关联与索引规则](references/document-metadata.md)：受管文档以 frontmatter 标注 Git author，移除 owner；新 F 平铺在 feature-impl/，必须唯一归属一个本仓 D；历史 F 和 B 保留原 designs 语义。
文档收尾遵循 [只读检查与必要同步](references/document-metadata.md#同步与索引)：只读任务使用 `--check`；仅改既有正文或链接，检查退出 0 即可收尾，不执行无变化的写入同步。新建、改名、迁移、元数据或实际过期索引仍在既有授权范围内同步；失败先定位，不扩大写入范围。技能维护本身不以资产同步为收尾前置条件。

## 模块概览、架构与导航

模块登记与 M 文档以 [模块规则](references/document-metadata.md#模块登记与-m-文档) 为准。
MODULES.yaml 只定义逻辑模块名称、职责、父链及必要的跨仓 imports；代码范围在源文档 files 中维护。
overview 与 architecture 固定维护于 architecture/<模块父链>/，不进入 D 生命周期。
模块文档的 modules[0] 是本仓所属模块，其他项表达真实协作关系。
总索引每篇文档只列一次，展示逻辑模块、代码路径及来源和文档的对应关系；分类索引保留既有分组。
旧声明复用带固定 Git 来源的 DOCUMENT_MODULE_MAP.yaml，注明历史登记映射；仅未覆盖或有歧义时保留待映射。
不修改原声明，不从 files 或当前目录猜测 modules；不额外生成每模块 INDEX.md。
已核实文档可在过渡映射 documents 记录限定路径/原声明的关联或不适用结论，保留代码路径与原文指纹，不建立目录全局别名。
混合文档的企业部分可用 associations 叠加本仓企业子模块关联，保留公共模块与原声明。外仓未登记的业务范围用 external 明示来源，不伪造逻辑模块或移转实现归属；新跨仓模块按已核实的旧登记指纹兼容分步合入。
architecture/INDEX.md 仅导航实际存在的概览与架构文档。
现有 D/F/S/P/B 的未迁移目录与历史元信息继续兼容，迁移随对应类型批次交付。
模块文档写入使用 sync_documents.py --scope architecture，只读核对使用 --check。

设计命名、迁移证据与历史入口见 [展示路径与稳定标识](references/document-metadata.md#展示路径与稳定标识)，生命周期见 [lifecycle.md](references/lifecycle.md)。
