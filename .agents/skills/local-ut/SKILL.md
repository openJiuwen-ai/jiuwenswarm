---
name: local-ut
description: 在 JiuwenSwarm 当前提交上用标准 Docker 环境跑单元测试闭环：先完整跑一遍并收集全部未通过用例，本地修复提交，回归验证，再完整跑一遍，生成绑定提交的证明并推送到 fork 的 ut-evidence 分支，供后续 PR 的 CI 门禁校验。支持全量和受影响两种范围。用户说 "/local-ut"、"本地跑全量 UT"、"跑受影响的单测"、"生成 UT 证明"、"提 PR 前过一遍单测" 时使用。不创建 PR。
---

# Local UT

用法 `/local-ut [full|affected] [develop|dev-stable] [--no-publish]`，默认 `full develop`。

容器、测试参数、证明格式和校验都由本仓 [`scripts/local_ut/`](../../../scripts/local_ut/README.md) 维护，本 skill 只编排循环，不复制也不修改框架。在用户指定或当前对话关联的 checkout 根目录执行；有多个 worktree 且无法判断时才询问。

| 范围 | 首轮和末轮跑什么 | 能否过门禁 |
|---|---|---|
| `full` | 全量 `tests/unit_tests` | 能，末轮通过即签发证明 |
| `affected` | `scripts/select_ut.py` 按已提交改动选出的用例；无法安全判断时它会自动退回全量 | **不能**，门禁策略只接受全量证明。只用于开发中快速验证 |

## 授权边界

调用本 skill 即授权：运行测试；在 feature 分支上提交修复未通过用例的改动；向 origin 的 `ut-evidence` 追加证明；把已测提交普通推送到 origin 的同名 feature 分支。`--no-publish` 时两项推送都不做。

不授权：创建 PR、合入、强推、删除分支、改动 `policy.json` 或 `assets/Dockerfile`、停止或清理别人的容器和镜像。

## 流程

```bash
UT=.agents/skills/local-ut/scripts/local_ut.py
source .venv/bin/activate
export PYTHONPATH=.:$PYTHONPATH
```

全量一次约 25 分钟，用后台任务运行。测试任务逐个执行，不并行，它们共用 Docker 内存。

### 1. 前置检查

```bash
python "$UT" check --target develop
```

一次列出全部障碍。`full` 要求 `gate_ready` 为 true，否则先解决再跑，别等 25 分钟后才发现无法签发。镜像和内存问题见 [运行环境](references/environment.md)。工作区有与任务无关的改动时停下来说明，不擅自提交或 stash。`affected` 只要求工作区干净、有提交。测试镜像在首次运行时由 `assets/Dockerfile` 自动构建，之后复用。

### 2. 首轮完整运行，收集全部失败

```bash
python "$UT" run --scope full --target develop       # 或 --scope affected
```

不加 `-x`，不提前中断。未通过时结果目录中有：

- `failures.json`：每个失败的 node ID、类型和首行信息，以及 `not_run`；`failed-files.txt`：失败文件清单。
- `execution.log`（或 `.gz`）、`junit.xml`：完整栈和报告。

`complete` 为 false 说明这轮没有跑完，失败清单不完整：`not_run` 非空通常是 worker 崩溃或 OOM，`uncollected` 非空是文件导入失败，其中的用例没有执行。先解决这些原因并重跑本步，不能拿残缺清单进入修复。

**首轮就通过**：代码没有变化，`full` 已签发证明，直接到第 5 步，不重复跑。

### 3. 归类并修复

先整体看完失败清单，按共同根因分组，再动手。用未改动的基线区分是不是本次引入的：

```bash
python "$UT" run --scope files --at-base --files-from <首轮目录>/failed-files.txt
```

基线中不存在的新测试文件会使该命令报错，从清单中去掉它们即可。

- **本次改动引入**：修根因。
- **基线已有**：同样会挡住门禁，需要修，但单独成一个提交并在汇报中注明。
- **时好时坏**：查出竞态或隔离问题再修。重跑通过不算修好。

不得删除或跳过用例、放宽断言、加长超时、加 `skip`/`xfail` 来换取通过。若判断是用例本身过时，依据产品契约改用例并说明理由；需要改变产品行为或拿不准时询问用户。

修复提交遵循根目录 `AGENTS.md` 的提交规则：英文 Conventional Commits，一个根因一个提交，不带 `pyproject.toml` / `uv.lock` 中指向本地 core 的 editable 改动。当前在 `develop` 等主干分支时，先请用户确定 feature 分支。

### 4. 回归验证

测试只读取已提交内容，所以先提交再回归：

```bash
python "$UT" run --scope files --files-from <首轮目录>/failed-files.txt
```

改到了其他源文件时，再跑一次 `--scope affected`。仍有失败就回到第 3 步。同一根因连续两次没修好时，停下来重新诊断。

### 5. 末轮完整运行

回归通过后，用与首轮相同的命令再完整跑一遍。出现新失败就回到第 3 步；通过时 `full` 在结果目录生成 `manifest.json`，即证明。

### 6. 发布证明（仅 `full`）

```bash
python "$UT" publish <末轮结果目录>
```

直接使用已签发的证明，不重跑测试；先推证明，再推被测提交，避免 CI 早于证明启动。退出码 2 表示拒绝发布，按提示处理：

- **`superseded ... ago`**：所测基线被后续合入取代已超过策略时限（`policy.json` 的 `max_base_lag_hours`，当前 24 小时），CI 会拒绝。告知用户并询问是否重跑；是否先 rebase 由用户决定。
- **`no longer merges cleanly`**：与最新目标分支有冲突，需要解决冲突形成新提交后重跑。
- **推送非快进**：说明远端分支有不同历史。证明此时已发布；按仓库 Git 规则核对后再决定是否 `--force-with-lease`。

若代码早已推送且 CI 因缺证明失败，发布后需要重试该 CI。

## 汇报

逐项给出：范围、source / base 提交；首轮失败数及根因分组；修复提交；回归结果；末轮的通过、失败、跳过数；证明目录；是否已推送证明和代码。区分“本次引入”和“基线已有”。

没有 `manifest.json` 就不能说已生成门禁证明。`affected`、`files` 的结果都只是诊断结果。源提交变化后，旧证明失效；目标分支更新后，证明在策略时限内仍有效。
