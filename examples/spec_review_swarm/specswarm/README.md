# 规审蜂群 SpecSwarm

公路设计院规范检索与合规审查的多智能体蜂群系统 · 首届 openJiuwen 智能体创新大赛参赛作品

队伍：`guzhangMVP`　｜　作品：`规审蜂群 SpecSwarm`　｜　方向：办公（主）+ 科研（辅）

---

## 一分钟复现

```bash
cd specswarm
python main.py              # 端到端出件
python test_specswarm.py    # 44 项严格断言
python verify.py            # 一键复现 + 产物自检（推荐评委使用）
python bench.py             # 性能基线实测，输出 output/bench.json
```

- **环境**：Python 3.8+，**纯标准库**，零第三方依赖、零联网、零大模型密钥。
- Windows 用户也可双击 `一键复现.bat`（如存在）。
- `python main.py` 会从一份大桥设计输入跑完整 9 步蜂群流水线，并把产物写入 `output/`。

## 目录结构

```
specswarm/
├── main.py                  # 端到端入口 + 样例设计输入（含典型易错点）
├── verify.py                # 一键复现与产物自检
├── bench.py                 # 性能基线实测
├── test_specswarm.py        # 44 项严格断言（T1–T13 覆盖）
├── agents/
│   ├── rules.py             # R1–R11 确定性规则引擎（结论 / 严重度 / 修订建议 / 条文回引）
│   └── tools.py             # 7 类 Agent 的具名工具：retrieve_norms 等
├── core/
│   └── controller.py        # SwarmContext 消息总线 + Planner + SwarmController.run 编排
├── specs/
│   └── jtg_corpus.py        # 11 条 JTG 系列结构化规范语料
└── output/                  # 运行产物（实时生成、不入库；预生成只读样例见 samples/）
    ├── 审查报告.md           # 结构化合规审查报告
    ├── transcript.txt       # Planner 分解 + ▶/◀ 具名工具调用轨迹
    ├── findings.json        # 11 条结论（level / detail / citation / severity / suggest）
    ├── hits_ticket.json     # HITS 人工复核工单
    ├── memory.json          # 项目规范偏好记忆
    ├── test_report.json     # 功能断言结果
    ├── verify_report.json   # 一键复现自检报告
    └── bench.json           # 性能基线实测数据
```

## 系统怎么工作

Planner 把任务拆成 9 步，7 类 Agent 经 `SwarmContext` 消息总线接力：

```
需求解析 → 规范检索 → 条文解读 → 合规审查 → 引用核验 → 记忆沉淀 → 报告生成 → 交互播报 → HITS 人工复核门
```

- **检索 Agent** `retrieve_norms`：按设计输入主题从 `jtg_corpus.py` 召回条文；
- **解读 Agent** `interpret_clauses`：条文 → 可执行检查项；
- **审查 Agent** `evaluate_rules`：R1–R11 逐项判定，输出 合规 / 不合规 / 建议 + 严重度 + 修订建议；
- **引用核验 Agent** `verify_citation`：逐条比对 `citation` 与真实语料编号，伪造编号会被拦截；
- **记忆 / 报告 / 交互 Agent**：持久化偏好、生成报告、自然语言播报；
- **HITS 人类在群**：高严重度结论自动生成复核工单，等工程师 / 总工签字。

判定内核为**确定性规则**，同一输入必得同一结论，便于审计与评委复核；LLM / 向量检索作为「建议通道」是既定演进路径，不参与最终判定。

## 如何扩展

1. **加一条规范**：在 `specs/jtg_corpus.py` 的 `CORPUS` 中增一条 `{id, code, name, article, clause, keywords}`；检索与引用核验自动覆盖。
2. **加一条规则**：在 `agents/rules.py` 的 `evaluate()` 中追加判定分支，用 `_finding(level, item, detail, citation, severity, suggest)` 返回，务必带上真实 `citation`。
3. **加一个 Agent**：在 `core/controller.py` 的 `_agent_tools()` 注册具名工具，并在 `run()` 的流水线中插入步骤；消息总线无需改动。
4. **回归**：每次改动后跑 `python verify.py`，断言与产物检查必须全绿。若 `cite_ok=False`，报告会标注"存在未回引条目"且 `verify.py` 的"引用核验零幻觉"断言失败；由于 `evaluate_rules` 为确定性规则引擎，重跑同输入不会改变结论，须回到第 1/2 步补齐真实语料编号（退回重试契约见 `skill/bind.md`）。

## 语料与合规

- 语料为 JTG 系列公开行业标准的**演示用节选**（D60-2015 / B01-2014 / H10-2009 / F40-2004 / JTG/T 2231-01-2020），按审查主题重新结构化编排；**工程应用以现行正式出版物与主管部门解释为准**。
- 样例设计参数为教学用虚构数据，不含真实项目信息、密钥、令牌或个人隐私。
- 代码、规则集、语料编排、引用核验机制与工单结构均为团队原创。

## 与 openJiuwen 生态的关系（如实声明）

当前版本是**可独立运行的原型**，遵循 JiuwenSwarm / WorkSwarm 的蜂群范式并做了能力映射，**尚未实际调用 openJiuwen SDK、未注册 SwarmFlow 工作流、未发布 Swarm Skill**。DEMO / 决赛阶段按「技能封装 → 工作流注册 → Agentic Hub 发布」三步迁移；集成与合规要点见本示例 `README.md` 与 `skill/` 目录，参赛包私有文档（07/17）未随仓库发布。

## 许可证

Apache License 2.0，见根目录 `LICENSE`。获奖后按赛事 Q18 要求发布到 openJiuwen 开源社区指定仓库并签署 CLA。
