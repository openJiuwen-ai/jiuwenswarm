---
title: 设计资产
author: null
author_note: 历史作者待确认；缺少原 owner 和可靠创建署名
id: README
type: reference
modules: []
files: []
---

# 设计资产

本目录维护 JiuwenSwarm 的应用与跨仓接入设计。流程及模板见
[jw-design](../../skills/jw-design/SKILL.md)，实现与开发记忆见 [jw-dev](../../skills/jw-dev/SKILL.md)。

| 目录或文件 | 用途 |
|---|---|
| `proposals/` | 草稿、评审、批准待开发或否决的方案 |
| `active/` | 已批准且实际进入开发的方案 |
| `archive/` | 已交付、被取代、终止的设计及历史资料 |
| `INDEX.md` | 从标准 design.md 自动生成的模块与生命周期索引 |
| [历史 SDD 编号台账](../history/document-governance/sdd-id-registry.md) | 保存历史编号、作者和日期，不分配新编号 |
| [DOCUMENT_HISTORY_INDEX.md](../DOCUMENT_HISTORY_INDEX.md) | 本仓文档历史导航与迁移记录入口 |

新设计的稳定 ID 使用 `D-YYYYMMDD-HHMM-<slug>`，目录使用 `D_YYYYMMDD_HHMM_<topic>/design.md`；时间采用 Asia/Singapore、精确到分钟。
新 D 的 `modules` 填本仓 MODULES.yaml 中已登记的逻辑模块 ID，本仓例如 `agent-harness`、`agent-server`；跨仓使用 `<repository>/<module-id>`。D 可不关联模块，缺省、null 或 [] 只告警；已填写的错误关联必须报错。实际代码路径写入 `files`。固定 Git 来源中原样保留的历史模块声明单独告警，由 DOCUMENT_MODULE_MAP.yaml 解释，不作为新关联示例。
迁入历史文档保留编号、审批、日期、状态与正文；索引中的历史模块名称不代表本仓拥有 core 实现。
标准设计见 [INDEX.md](INDEX.md)，非标准资料见 [文档总索引](../INDEX.md)。

从仓库根目录执行：

```bash
source .venv/bin/activate
export PYTHONPATH=.:$PYTHONPATH
python .agents/skills/jw-design/scripts/generate_index.py --root .agents/agent-docs/designs
```

工具依赖 PyYAML，复用仓库环境。`validate_frontmatter.py` 作为可选文档工具保留，在本地禁止静态检查的约束下不执行。
设计只记录开发前方案；当前契约维护在 `../specs/`，实施与决策归档在 [feature-impl](../feature-impl/INDEX.md)，故障证据在 `../bugfix/`。
转测文档由 jw-testing 输出到被 Git 忽略的 `testing/`，独立于设计生命周期且不进入设计索引。
core 底层设计继续在原仓库维护，位置见 [文档历史导航](../DOCUMENT_HISTORY_INDEX.md)，不要复制为 swarm 的当前契约。
