# 设计与交付生命周期

设计资产根目录为 `.agents/agent-docs/designs/`。本文件统一定义字段与状态；
`jw-design` 负责方案形成和日期评审；`jw-dev` 将特性开发事实归档到 F、故障修复事实归档到 B，仅同步设计的必要管理字段。
本规则不改变用户指令或仓库的提交、PR 权限。

## 标识与文档结构

新设计的 frontmatter `id` 为 `D-YYYYMMDD-HHMM-<slug>`；展示目录为 `D_YYYYMMDD_HHMM_<topic>`，主文档仍为 design.md。稳定 id 例如
`D-YYYYMMDD-HHMM-<slug>`。已有稳定 ID 原样保留。使用 Asia/Singapore、精确到分钟，slug 为小写英文短横线主题。
同一日不同主题各自独立；完整标识重名时确认是否同一设计，不能覆盖、分配递增号或修改历史编号。
既有标识通过源元数据、INDEX、历史编号台账和 DOCUMENT_HISTORY_INDEX.md定位；不得根据编号或目录样式自行换号、改名或推断生命周期。
按完整标识引用，索引提供当前路径，不以阶段路径作为永久标识。

每个阶段目录下的设计文件夹含 `design.md` 和可选 `assets/`。
设计文件之间标识唯一。
旧格式资料保留原文和历史标识，由[文档总索引](../../../agent-docs/INDEX.md)定位；历史编号与来源见[本仓文档历史导航](../../../agent-docs/DOCUMENT_HISTORY_INDEX.md)。不扩展 designs/INDEX.md，不伪造状态或补造历史审批。

<a id="历史标识规范化"></a>
## 既有标识与迁移证据

展示目录采用 `D_[YYYYMMDD[_HHMM]_]<topic>`；文件名保留前置原日期及已有时分，原始时间及其精度同时留在历史字段，规范化登记时间不进入目录名。改名不改变稳定 id 和已有历史字段；无时间目录须有完整历史依据及固定 Git 来源，规则见 [展示路径与稳定标识](document-metadata.md#展示路径与稳定标识)。

已有文档改名保留稳定 ID、作者、原日期、状态及追溯字段。新建 D 使用分钟级 ID；迁移须保留固定 Git 来源及当前入口，原日期未知时省略日期段，不重置已有 ID。


## Frontmatter

| 字段 | 约定 |
|---|---|
| `id` | 新建 D 使用分钟级时间标识；既有 SDD/SSD 等稳定标识保持原值，已有历史别名通过 legacy_id 等字段追溯 |
| `title`、`slug` | 中文标题与英文主题；slug 对应稳定 id 的主题；展示目录可用 path_topic 声明主题；模块归属仅在 modules 中声明 |
| `stage` | 相对设计资产根目录的阶段：proposals / active / archive |
| `status` | 与阶段对应的状态，见下表 |
| `author` | 创建文档时的仓库 Git 账号，配套创建者邮箱 author_email（Git user.email）；历史未知作者须明确标注 |
| `reviewers` | 真实参与者；进入评审时填写，未知时不得冒充已评审 |
| `created`、`updated` | YYYY-MM-DD；updated 不早于 created |
| 评审日期 | 正文按 YYYY-MM-DD 记录评审主题、真实参与者、结论及修改依据；同步 updated，不再递增版本 |
| `domain` | memory / scheduler / messaging / protocol / harness / security / observability / core / tooling |
| `modules` | 可不关联：缺省、null 或 [] 仅 WARN；填写时使用已登记逻辑模块标识或 <repository>/<module-id> 跨仓引用，错误关联报 ERROR。固定 Git 来源中原样保留的历史原声明由 DOCUMENT_MODULE_MAP.yaml 解释，不推广为新关联 |
| `tags`、`related` | 可选主题标签、相关但不替代的完整设计标识 |
| `supersedes`、`superseded-by` | 可选替代关系；支持单个完整 D 标识或标识列表，确认替代后双向关联 |
| `approved-date` | 实际批准日期；不能以生成文档或开始编码推断批准 |
| `archived-date` | 设计资产归档管理日期，不作为实际交付证据 |
| `scope`、`plan` | 设计范围与可选计划入口；作者、评审人、状态及日期始终以设计为管理字段来源 |

新设计不填写 version 或 implementation，不将 PR / commit、实施结果、验证证据或交付遗留写入设计。
历史文档原有版本、日期和实现字段保留兼容，不在本次批量改写。

`supersedes` 和 `superseded-by` 接受单个完整 D 标识或标识列表，已有单值、null、空字符串和空列表继续读取。列表成员必须是有效且互不重复的设计标识。本仓替代关系须在对端用相反字段声明，允许两侧分别使用单值或列表；禁止自引用。跨仓 D 目标沿用现有格式和可读性校验，反向字段由各仓维护。多个旧设计并入同一 D 时，新 D 的 supersedes 列出各旧 D，各旧 D 的 superseded-by 指向新 D。部分章节收敛继续通过正文说明，不据此推断整份设计已被替代。

已支持的历史标识和旧目录别名先解析到同一稳定 ID，再按文档身份校验自引用、反向关联及重复目标；本仓限定名与裸标识按相同规则处理。别名不得指向多个设计，歧义必须报错；校验不改写原标识或关系字段。

## 状态与阶段

| 阶段 | 合法状态 | 维护阶段 |
|---|---|---|
| proposals | draft / in-review / changes-requested / approved / rejected | jw-design |
| active | in-development / on-hold | jw-dev |
| archive | shipped / superseded / abandoned | jw-dev；方向替代交回 jw-design |

- `draft → in-review ⇄ changes-requested`，评审后进入 approved 或 rejected。
- 用户或实际评审者明确确认后记录 approved、approved-date 和评审结论。
- 实际开工后 `approved → in-development`，移动 proposals → active，同步 stage、status 与 updated；实际开工记录留在相应 F / B 或执行计划。
- `in-development ⇄ on-hold`；交付确认后进入 shipped，移动 active → archive。
- 开发终止可进入 abandoned，移动 active → archive，说明原因和未完成部分。
- 已交付方案改变方向时创建新设计，以 supersedes / superseded-by 关联；旧设计标为 superseded。
- rejected 留在 proposals，不冒充已交付归档。

移动时同步状态、stage、日期和索引；路径移动不代表已经获准暂存或提交；未获暂存授权时使用普通移动，Git 根据内容识别重命名。附件随设计移动，标识不变。

## 日期评审与开发交接

设计文档是开发前的设计资产。每次实质评审或目标方案修订按日期追加记录，说明参与者、
主题、结论、原因与受影响章节，更新 updated；同一天可有多条不同主题记录，不分配轮次或递增版本。
作者、评审人、阶段、状态与日期保留在设计 frontmatter，计划和 F / B 只引用该来源。

设计确认后交给开发实施。features 是开发落地后实施与决策归档，记录实际实现、实际选择与取舍、
设计偏差、版本定位、验证执行、结果及遗留；故障修复的同类事实归 bugfix 的 B。F / B 引用相关稳定设计标识，不复制整篇方案，也不反向回填设计。
验证方案及通过条件属于设计；特性实际证据归 F，故障修复证据归 B；已确认与已实现、已验证分别判断。
目标方案需要改变时返回设计阶段确认，并按日期修订；实施经过保留在相应 F / B。

沿用现有 proposals / active / archive 布局维护设计资产的流转管理信息；archive 不增加 implementation 必填条件。
归档设计保留当时的目标方案及评审依据，方向变化另建设计并以替代关系关联。历史版本字段不批量移除。

## 决策关系与历史边界

记录续写、局部替代及完整替代的判据见 [决策归属与替代](decision-records.md)。
仅局部实施变化时不把整个旧设计判为无效；正式方向替代仍遵循本文件的确认、字段与状态规则。
既有 archive 保留历史方案，不引入另一套活跃/冻结生命周期；当前事实在 spec、实际结果在 feature/bugfix 维护。经授权的历史事实纠错与现行边界补注按 [历史资料校准](decision-records.md#历史资料校准) 保留历史因果、来源定位和必要锚点，不重写旧方向、回填历史验收或自动改变生命周期。

## 内容归属与工具

设计记录问题、方案和决策依据；specs 维护当前契约；features 记录特性落地过程；bugfix 留存故障证据。
开发计划维护依赖、进展与交付条件；已有计划时引用相应条目，不强制补建计划。相互引用，不复制多份状态或契约。
新 D 使用分钟级时间标识；既有稳定 ID 保持原值，原编号与路径从历史元数据、历史导航和固定 Git 版本定位。其他类型沿用各自现行命名规则。

索引生成器在 `.agents/skills/jw-design/scripts/generate_index.py`，支持显式 `--root`。
复用 JiuwenSwarm 的 `.venv` 与 PyYAML，不安装钩子或增加 CI 门禁。
可选 frontmatter 工具保留为参考，不要求自动执行；默认对既有资料未记录或为 null 的历史日期、阶段及审批等事实字段告警，不要求补造审批、评审或日期。显式 `--document <新 D 主文档>` 仅对该新 D 严格校验完整字段，包括非空文本标题、type: D 和有效作者姓名或已知平台账户；历史缺少这些字段不追补。已填写的 created、updated、approved-date、archived-date 无论所处阶段均检查日期格式，缺失或 null 仍按历史规则处理；已声明字段及可定位关联的错误仍报告。禁止静态检查时不执行该可选工具。


本生命周期适用于 D。模块概览 `architecture/<module-path>/overview.md` 和模块架构 `architecture/<module-path>/architecture.md` 按固定路径持续维护，不分配 D 编号，不使用 `stage` 或 `status`。
shipped 表示整体交付已确认，不表示设计失效；正式替代才标 superseded，保留未替代部分仍有效的范围。设计交接包含范围、确认依据、契约、实施单元、整体验收和未决问题。

阶段平铺历史 D（type: D）按原文件名与 id 进入总索引和 D 历史导航；目录迁移不改变已有 SDD/SSD 等稳定标识，原路径从历史元数据、INDEX、历史编号台账和文档历史导航查找。历史状态与日期继续保留，缺失的阶段/审批字段不补造。说明文件和附件不作为 D。

经明确授权将无可靠原日期的既有平铺 D 改为模块主题目录时，按 [历史标识与展示路径](document-metadata.md#展示路径与稳定标识) 保留原 id、原阶段及未知日期；不补造登记时间、批准或交付事实。

阶段移动时同时修复正文、附件的相对出链及其他资料指向该设计的入链，再同步索引；稳定标识不替代实际路径引用的维护。
