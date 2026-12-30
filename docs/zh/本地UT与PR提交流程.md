# 本地 UT 与 PR 提交流程

> **目标**：说明从编写代码到 PR 通过 CI 的完整流程，供向 JiuwenSwarm 提交代码的开发者使用。
>
> **英文版：** [Local UT and PR Workflow](../en/LocalUTWorkflow.md)

---

## 1. 流程总览

提交 PR 前，您需要在本地跑通全量单元测试（UT），并把测试记录（下文称"证明"）上传到自己的 fork。CI 流水线读取并校验这份证明，确认您提交的代码确实通过了全量 UT。

```mermaid
flowchart TD
    A[准备环境] --> B[开发并在本地提交]
    B --> C[本地运行全量 UT]
    C --> D{全部通过?}
    D -- 否 --> E[修复并提交]
    E --> F[回归失败的用例]
    F --> C
    D -- 是 --> G[生成证明]
    G --> H[上传证明并推送代码]
    H --> I[创建或更新 PR]
    I --> J{CI 校验证明}
    J -- 通过 --> K[代码检视与合入]
    J -- 不通过 --> C
```

需要记住三条规则：

- **先提交，再测试**：测试只读取已提交的代码，工作区有未提交改动时会拒绝运行。
- **先传证明，再推代码**：发布命令已按此顺序执行，请不要提前手动推送，否则 CI 可能在证明上传前启动。
- **代码一变，重新跑**：任何新提交都会使旧证明失效，包括修改检视意见、rebase 和 amend。

> ⚠️ **注意**：证明校验分两个阶段上线。观察阶段只在 CI 日志中输出校验结果，仍运行原有 UT；强制阶段校验不通过会直接阻止合入。当前处于哪个阶段以流水线配置为准。

## 2. 准备环境

以下准备只需做一次。

### 2.1 工具要求

| 工具 | 要求 |
|------|------|
| Git | 2.38 及以上 |
| Python | 3.11 至 3.14，使用 `uv` 管理环境 |
| Docker | 可用内存至少 7 GiB，Docker Desktop 建议配置 8 GiB 以上 |
| 磁盘 | Docker 虚拟磁盘至少留出 16 GiB |
| Windows | 在 WSL2 中执行本文全部命令 |

### 2.2 配置仓库

`origin` 指向您自己的 fork，`upstream` 指向官方仓库：

```bash
git clone https://gitcode.com/<您的账号>/<fork 仓库名>.git jiuwenswarm
cd jiuwenswarm
git remote add upstream https://gitcode.com/openJiuwen/jiuwenswarm.git
uv sync
source .venv/bin/activate
export PYTHONPATH=.:$PYTHONPATH
```

> ⚠️ **注意**：`origin` 必须使用上面这种以 `.git` 结尾的 HTTPS 地址。证明会记录 fork 地址，CI 按 HTTPS 地址逐字比对，使用 SSH 地址会校验失败。fork 还需要能被 CI 读取。

### 2.3 测试镜像

测试在 Docker 容器中运行，保证每位开发者的环境一致。您无需手动准备镜像：第一次运行测试时，脚本会用仓库中的 [`Dockerfile`](../../.agents/skills/local-ut/assets/Dockerfile) 自动构建，之后直接复用。只有 Dockerfile 更新后才会重新构建。

构建需要访问 Docker Hub、deb.debian.org 和 PyPI。网络受限时，请先为 Docker 配置镜像加速或代理。

> ❌ **禁止**：不要为了通过测试而修改 Dockerfile 或 [`policy.json`](../../scripts/local_ut/policy.json)。CI 会核对两者是否与目标分支一致，不一致的证明无效。

### 2.4 检查环境

后续命令都使用同一个脚本，先设置变量：

```bash
UT=.agents/skills/local-ut/scripts/local_ut.py
```

在 feature 分支上有了提交之后，运行检查：

```bash
python "$UT" check
```

输出中 `gate_ready` 为 `true` 表示可以开始；为 `false` 时，`problems` 会一次列出全部待解决的问题。

## 3. 开发与提交

从最新的 `develop` 创建分支：

```bash
git fetch upstream
git checkout -b feature/your-feature-name upstream/develop
```

开发过程中，直接用 pytest 快速验证相关用例：

```bash
uv run pytest tests/unit_tests/路径/test_example.py --no-cov
```

也可以在标准容器中只跑受影响的用例。这种结果只用于自查，不能生成证明：

```bash
python "$UT" run --scope affected
```

新功能和缺陷修复都应带上对应的测试用例。完成后在本地提交，**暂不推送**：

```bash
git add <本次修改的文件>
git commit -m "feat(scope): describe your change"
```

## 4. 运行全量 UT

```bash
python "$UT" run --scope full
```

一次约 25 分钟，首次运行还需构建镜像和下载依赖，会更久。测试在独立容器中进行，使用的是您的提交与最新 `develop` 合并后的代码，不受本机环境影响。

结束时查看输出：

- `PASSED` 且 `Gate evidence: True`：已生成证明，跳到[上传证明并推送代码](#6-上传证明并推送代码)。
- `NOT PASSED`：按下一节修复。

`Directory:` 一行是本次结果目录，后面的命令会用到。

## 5. 修复失败用例

UT 报错需要在本地解决，直到全量通过，不要把失败留给 CI。

### 5.1 查看失败

结果目录中有以下文件：

| 文件 | 内容 |
|------|------|
| `failures.json` | 全部失败用例及首行错误信息 |
| `failed-files.txt` | 失败用例所在的测试文件，用于回归 |
| `execution.log` 或 `execution.log.gz` | 完整日志和错误栈 |

输出中出现 `INCOMPLETE` 表示有用例没有执行，常见原因是内存不足或测试文件导入失败。请先解决这些问题并重新运行全量。

### 5.2 判断是否由本次改动引入

在没有您改动的 `develop` 上运行同一批用例：

```bash
python "$UT" run --scope files --at-base --files-from <结果目录>/failed-files.txt
```

如果清单中有您新增的测试文件，请先删掉对应行，因为基线上没有这些文件。

- **基线通过，您的分支失败**：由本次改动引入，修复根因。
- **基线同样失败**：属于已有问题，同样会阻碍您通过。先查看 `develop` 是否已有修复；没有时用单独的提交修复，并在 PR 中说明。
- **时好时坏**：查找竞态或用例之间的相互影响，重跑通过不算修复。

> ❌ **禁止**：不要用删除或跳过用例、放宽断言、延长超时的方式换取通过。

### 5.3 提交修复并回归

先提交修复，再回归失败的用例：

```bash
git add <修复的文件>
git commit -m "fix(scope): describe the fix"
python "$UT" run --scope files --files-from <结果目录>/failed-files.txt
```

回归通过后，**重新执行第 4 节的全量 UT**。只有全量通过才会生成证明。如果出现新的失败，重复本节步骤。

## 6. 上传证明并推送代码

```bash
python "$UT" publish <通过的结果目录>
```

该命令不会重跑测试，依次完成两件事：

1. 把证明追加到您 fork 的 `ut-evidence` 分支。
2. 把测试过的提交推送到您 fork 的同名 feature 分支。

证明包含测试报告、用例清单、依赖列表和运行日志，会随 fork 对外可见。上传前请确认测试没有输出敏感信息。`ut-evidence` 分支只存放证明，请不要修改、删除它，也不要用它创建 PR。

## 7. 创建 PR

在 GitCode 上从 feature 分支向 `openJiuwen/jiuwenswarm` 的 `develop` 创建 PR，按模板填写说明，并在测试结果中写明全量 UT 的通过数、跳过数和被测提交。

目标分支是 `dev-stable` 时，请从 `upstream/dev-stable` 创建分支，并在 `check` 和 `run` 命令后加上 `--target dev-stable`。

### 7.1 更新已有 PR

处理检视意见或解决冲突后，代码已经变化，需要重新走一遍：本地提交 → 全量 UT → 上传证明并推送。

如果 rebase 或 amend 过，`publish` 推送代码时会因历史不同被拒绝，此时证明已经上传成功。确认远端没有他人的提交后，执行：

```bash
git push --force-with-lease origin <分支名>
```

## 8. CI 如何校验证明

CI 从您的 fork 读取证明，全部满足以下条件才算通过：

- 被测提交就是 PR 的最新提交，fork 地址和目标分支一致。
- 测试镜像的 Dockerfile 和测试框架与目标分支一致，运行的是全量 `tests/unit_tests`。
- 没有失败或错误，用例完整执行，报告未被改动。
- 证明在 90 天有效期内。
- 测试所用的 `develop` 基线，被后续合入取代不超过 24 小时，并且 PR 与最新 `develop` 没有冲突。

因此 `develop` 有新合入时，您不需要立刻重跑，在 24 小时内仍然有效。

修改了 `scripts/local_ut/` 的 PR 不能用证明放行，CI 会运行全量 UT。

## 9. 常见问题

| 现象 | 处理方法 |
|------|----------|
| `Working tree is not clean` | 先提交改动，再运行 |
| `ut_runner_image failed` | 镜像构建失败，多为网络问题，见 [2.3](#23-测试镜像) |
| `Runner image was not built from the approved Dockerfile` | 恢复对 Dockerfile 的修改，或 rebase 到最新 `develop` |
| `a full run needs 7`（GiB） | 停掉其他占用内存的容器，或调高 Docker 内存 |
| `HEAD changed after the full run` | 测试后又有新提交，重新运行全量 |
| `origin differs from the fork recorded in the evidence` | 测试后改过 `origin` 地址，恢复原地址，或重新运行全量 |
| CI 提示 `No evidence for this PR source` | 最新提交没有证明。运行全量并上传后，重新触发 CI |
| CI 提示 `superseded ... ago` | 基线落后超过 24 小时，重新运行全量并上传 |
| CI 提示 `no longer merges cleanly` | 与最新 `develop` 有冲突，解决后重新运行全量并上传 |
| CI 提示 `does not match the current PR inputs` | 多为 fork 地址不一致，检查 `origin` 是否符合 [2.2](#22-配置仓库) |

证明上传后不会自动重新触发 CI。如果代码早已推送、CI 因缺少证明失败，请在上传后手动重试流水线。

## 10. 相关资料

- 使用 AI 编码助手时，可以让它按 [`local-ut` 技能](../../.agents/skills/local-ut/SKILL.md)执行第 4 至 6 节的流程。
- 证明格式、Dockerfile 维护和 CI 接入见 [`scripts/local_ut/README.md`](../../scripts/local_ut/README.md)。
- 测试分层和编写约定见[测试指南](../../TESTING.md)。
- 提交规范和检视流程见[贡献指南](贡献指南.md)。

---

## 返回导航

- [返回文档首页](../README.md)
- [返回项目首页](../../README_CN.md)
