---
title: 实施与决策 F索引
author: huangyuzhe
author_email: huangyuzhe6@huawei.com
generated: true
---

# 实施与决策 F索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [model-management](#module-model-management) |
| [observability](#module-observability) |
| [ptc-runtime](#module-ptc-runtime) |
| [web-ui](#module-web-ui) |

<a id="module-model-management"></a>

## model-management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_1045_custom-model-discovery](F_20261223_1045_custom-model-discovery.md) | F | 自定义模型自动拉取模型列表并以手输兜底 | huangyuzhe | 无独立 D：在既有 config.validate_model 上增加一种可选操作，并复用既有 ModelNameField 与下拉呈现，属局部增量，无独立设计。落点与覆盖范围两项取舍已由需求方确认，见「实际实现与开发决策」。 |
| [F_20261229_1823_custom-model-reasoning](F_20261229_1823_custom-model-reasoning.md) | F | 自定义模型推理参数的预览与发送 | lizhiyuan | [D-20261229-1823-custom-model-reasoning](../designs/active/D_20261229_1823_custom-model-reasoning/design.md) |

<a id="module-observability"></a>

## observability

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_1037_trajectory-always-record](F_20261223_1037_trajectory-always-record.md) | F | 轨迹数据面恒记录与导出默认关闭实施记录 | zhanglongmin | 无独立 D：配置语义收敛型变更（开关职责拆分），方案与取舍在 2026-12-23 会话中与用户确认，无独立 D。 |

<a id="module-ptc-runtime"></a>

## ptc-runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_1658_ptc-wheel-obs-distribution](F_20261223_1658_ptc-wheel-obs-distribution.md) | F | WorkSwarm 通用 WHL 与 PTC V8 独立分发实施 | yangzequ | D-20261202-1105-ptc-mode |

<a id="module-web-ui"></a>

## web-ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_1045_custom-model-discovery](F_20261223_1045_custom-model-discovery.md) | F | 自定义模型自动拉取模型列表并以手输兜底 | huangyuzhe | 无独立 D：在既有 config.validate_model 上增加一种可选操作，并复用既有 ModelNameField 与下拉呈现，属局部增量，无独立设计。落点与覆盖范围两项取舍已由需求方确认，见「实际实现与开发决策」。 |
| [F_20261223_1037_trajectory-always-record](F_20261223_1037_trajectory-always-record.md) | F | 轨迹数据面恒记录与导出默认关闭实施记录 | zhanglongmin | 无独立 D：配置语义收敛型变更（开关职责拆分），方案与取舍在 2026-12-23 会话中与用户确认，无独立 D。 |
| [F_20261229_1823_custom-model-reasoning](F_20261229_1823_custom-model-reasoning.md) | F | 自定义模型推理参数的预览与发送 | lizhiyuan | [D-20261229-1823-custom-model-reasoning](../designs/active/D_20261229_1823_custom-model-reasoning/design.md) |
