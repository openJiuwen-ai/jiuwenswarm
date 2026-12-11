---
title: 设计资产
author: null
author_note: 历史作者待确认；缺少原 owner 和可靠创建署名
id: README
type: reference
legacy_type: D
modules: []
files: []
---
# 设计资产

业务模块、职责和逻辑层次以本仓 [MODULES.yaml](../architecture/MODULES.yaml) 为准；跨仓引用所属仓登记，不从代码目录反推模块。

| 入口 | 当前用途 |
|---|---|
| [D 索引](INDEX.md) | 按模块和阶段定位设计，状态以源 frontmatter 为准 |
| [模块文档索引](../architecture/INDEX.md) | M 的概览、架构与当前导航 |
| [开发计划索引](migration-references.md#ref-3102e15223e891db) | P 的主条目及执行入口 |
| [原编号查询](REGISTRY.md) | 既有稳定标识及原编号到当前文档的映射，不分配旧号 |
| [既有资料导航](legacy-documents.md) | 非标准来源资料的当前入口 |

D 保存目标、方案与验收条件，位于 `feature-designs/<stage>/D_[YYYYMMDD[_HHMM]_]<topic>/design.md`。日期只保留原记录能证明的日期至日，未知时省略；已有稳定 ID、原作者和证据不随改名重建。新建 D 使用 `D-YYYYMMDD-HHMM-<slug>`。

D 的跨仓协作以稳定标识关联。实施记录与开发计划沿用当前已交付的入口，M 不进入 D 生命周期。详细规则从 [jw-design](../../skills/jw-design/SKILL.md)、[元数据与同步规范](../../skills/jw-design/references/document-metadata.md) 进入；实施与故障证据由 [jw-dev](../../skills/jw-dev/SKILL.md) 维护。

只读复核运行 `python .agents/skills/jw-design/scripts/sync_documents.py --check`；仅在已有授权内进行必要写入同步。原文、路径变化及阶段移动须同步核对链接、映射和索引。

[旧规则记录索引](../history/README.md#source-58d850dbea5c) 仅在明确要求追溯规范沿革时读取，不作为当前新建、改名、审批或写入依据。

<a id="2026-11-05-与-agent-core-统一规则及目录"></a>
旧章节的原文来源及备份定位见 [对应来源记录](../history/README.md#source-8ca20c3629c0)，仅在明确追溯需求时读取。

## 分步迁移的入口

历史附件保留原字节。附件引用的后续文档尚未迁移时，由轻量导航页指向现有原稿，路径登记在 `attachment-entrypoints.json`。对应批次正式迁移时，同步替换导航页并移除其登记。跨仓引用的最终标识见 `peer-designs.json`，章节和来源对照见[迁移引用](migration-references.md)。
