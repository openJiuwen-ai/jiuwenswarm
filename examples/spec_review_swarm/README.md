# spec_review_swarm — 公路规范合规审查多智能体蜂群示例

本目录是面向 JiuwenSwarm / WorkSwarm 蜂群协同范式的**自包含参考示例**，演示如何组织一个「确定性、可举证、带人工复核门（HITS）」的领域合规审查流程。

- `specswarm/`：纯 Python 标准库、零联网、零第三方依赖的可运行参考实现。Planner 九步编排 + `SwarmContext` 消息总线；`agents/rules.py` 的 R1–R11 确定性规则判定；`verify_citation` 引用核验（反向注入假编号会被拦截）；HIGH 严重度结论触发 HITS 人工复核工单。含 44 项断言测试、12 项自检与性能基线。
- `skill/`：按 Swarm Skill 规范沉淀的蜂群技能包（8 角色 + workflow + bind + dependencies + references + assets），可替换语料与规则迁移至建筑、市政、水利等合规审查场景。

## 运行

```bash
cd specswarm
python main.py              # 端到端出件，产物写入 output/（实时生成，不入库）
python verify.py            # 一键复现 + 12 项自检
python test_specswarm.py    # 44 项严格断言
python bench.py             # 性能基线实测
```

预生成只读样例位于 `specswarm/output/samples/`；`specswarm/output/.gitignore` 忽略运行产物，按 README 执行不会污染工作区。

## 诚实边界

本示例为**自包含参考实现**，未声明已接入 openJiuwen 平台 SDK 运行时；角色、工具与工作流结构便于后续映射到平台 SDK。
