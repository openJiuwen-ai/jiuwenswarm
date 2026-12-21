# 规审蜂群协作流程

## Overview

```mermaid
graph TD
    U[用户提交设计输入] --> P[Planner 拆解 9 步并指派]
    P --> R1[retrieval 召回规范条文]
    R1 --> R2[interpret 转译检查项]
    R2 --> R3[reviewer R1–R11 逐项判定]
    R3 --> R4{citecheck 引用核验}
    R4 -->|有假编号| RX[拦下并报告 failing]
    R4 -->|全部命中| R5[memory 沉淀偏好]
    R5 --> R6[reporter 生成审查报告]
    R6 --> R7[interaction 自然语言播报]
    R7 --> R8{存在 HIGH 严重度?}
    R8 -->|是| R9[hits_reviewer 人工复核签字]
    R8 -->|否| OUT[交付结论]
    R9 --> OUT
    RX --> R3
```

## Detailed Steps

### 步骤 0：预检依赖
- **执行者**：Leader
- **输入**：本 Skill 目录
- **输出**：依赖检查结果
- **方式**：串行
- **质量门控**：读取 `dependencies.yaml`；本 Skill `skills: []`、`tools` 均为本地 Python 函数，无需外部安装，可直接运行。若运行环境缺少 `specswarm/` 目录，提示用户先获取完整工程。

### 步骤 1：需求解析与任务分解
- **执行者**：Planner
- **输入**：设计输入（项目、结构类型、跨径、设计基准期、安全等级、洪水频率、抗震设防类别等）
- **输出**：9 个有序子任务及负责角色
- **方式**：串行
- **质量门控**：字段缺失时向用户请求补充，不臆造默认值做判定。

### 步骤 2：规范检索
- **执行者**：retrieval
- **输入**：设计输入 + CORPUS（11 条 JTG 结构化语料）
- **输出**：召回条文列表
- **方式**：串行
- **质量门控**：召回为空则终止并报告"无适用条文"，不进入判定。

### 步骤 3：条文解读
- **执行者**：interpret
- **输入**：召回条文
- **输出**：检查项列表（每条绑定 citation）
- **方式**：串行
- **质量门控**：检查项无 citation 的丢弃并记录。

### 步骤 4：合规判定
- **执行者**：reviewer
- **工具**：`evaluate_rules`（封装 R1–R11 确定性规则）
- **输入**：设计输入
- **输出**：结论列表（level / item / detail / citation / severity / suggest）
- **方式**：串行
- **质量门控**：统计合规/不合规/建议数量与严重度分布；不允许无 citation 的结论进入下一步。

### 步骤 5：引用核验（关键质量门）
- **执行者**：citecheck
- **工具**：`verify_citation`
- **输入**：结论列表 + CORPUS
- **输出**：`cite_ok` 布尔值 + 无法回引编号
- **方式**：串行
- **质量门控**：若 `cite_ok == false`，退回步骤 4 重做，不带病进入报告。

### 步骤 6：记忆沉淀
- **执行者**：memory
- **输入**：设计输入
- **输出**：`memory.json`
- **方式**：串行
- **质量门控**：落盘非空，无真实用户数据与凭证。

### 步骤 7：报告生成与播报
- **执行者**：reporter → interaction
- **输入**：结论、统计、`cite_ok`
- **输出**：结构化审查报告 + 自然语言播报
- **方式**：串行（reporter 完成后 interaction 才开始）
- **质量门控**：报告须含统计、逐项明细、审查意见草案三部分。

### 步骤 8：HITS 人工复核门（条件触发）
- **执行者**：hits_reviewer
- **输入**：severity == HIGH 的结论
- **输出**：`hits_ticket.json`
- **方式**：串行（仅当存在 HIGH 项）
- **质量门控**：无 HIGH 项时机制保持挂载待命；有 HIGH 项时未签字不得标注为生效。

## Acceptance Criteria

- 覆盖 R1–R11 全部 11 条规则，结论六字段齐全。
- 引用核验 `cite_ok == true`，条文回引覆盖率 100%（11/11）。
- 统计与样例一致：合规 9 / 不合规 1 / 建议 1，严重度 高 1 / 中 1。
- HIGH 严重度结论均有对应 HITS 工单。
- 一键复现 `python verify.py` 输出 12/12 PASS，`python test_specswarm.py` 输出 44/44 通过。

## 最终报告格式

见 [roles/reporter.md](roles/reporter.md) 的 Output Schema 与 `specswarm/output/审查报告.md` 真实样例。
