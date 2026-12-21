# 本地 UT 证明

本地 Docker 执行全量 `tests/unit_tests`，来源 fork 的 `ut-evidence` 独立分支保存证明，CI 只读取 Git、校验报告和摘要。信任团队成员不主动造假；Author / Committer 来自源提交，Committer 表示提交责任人，不等于认证过的实际执行人。不使用独立账号或签名服务。

## 首次准备

需要 Bash、Git >= 2.38、Docker、Linux amd64 容器支持；Windows 使用 WSL2。Apple Silicon 使用 amd64 模拟。产品工作区需干净，源提交已在本地提交；origin 指向来源 fork，upstream 指向官方仓库。发布指令会在证明上传成功后推送已测 feature 提交，禁止推送主干或证据分支作为产品分支。运行发布指令需要本仓 `.venv` 中的 Python 3.11+，只有标准库依赖，不需要本地安装产品依赖。

维护者构建一次认可镜像，记录不可变 image ID，生成策略并评审后发布。不要每次测试或 CI 时重新认可策略：

```bash
docker build --platform linux/amd64 -t swarm-ut-runner:v1 scripts/local_ut
uv venv .venv
source .venv/bin/activate
export PYTHONPATH=.:${PYTHONPATH:-}
python scripts/local_ut/proof.py policy \
  --image "$(docker image inspect swarm-ut-runner:v1 --format '{{.Id}}')" \
  --output scripts/local_ut/policy.json
```

通过 `docker save/load` 共享同一个镜像，保持 image ID 一致；若接入镜像仓库，先增加并评审 registry digest 的分发配置。基础镜像固定 digest，框架策略同时绑定 Dockerfile 和执行程序摘要。

## 原子操作

```bash
bash scripts/local_ut/local.sh run develop      # 生成本地证明
bash scripts/local_ut/local.sh publish develop  # 生成、发布证明，再推送已测代码
```

`dev-stable` 同样支持。新执行使用独立编号，不覆盖旧记录。不切换当前分支、不修改产品工作区、不新建产品代码提交、不创建 PR。测试失败保留诊断日志，不生成成功 manifest、不发布证明、不推代码。产品推送仅使用被测 SHA，普通快进推送失败则停止，不自动强推。

已有 PR 更新时采用“本地提交 → 测试 → 推证明 → 推代码”的顺序，避免 CI 早于证明启动。若已经提前推送代码且 CI 因缺少证明失败，证据分支更新不会自动重触发该 PR，需要重试对应 CI。源代码仍会在创建 PR 前进入 fork，符合 fork 开发流程。

证明保存于 `proofs/<source>/<base>/<run-id>/`，包含 manifest、JUnit、两 worker 的完整收集清单、实际安装依赖、压缩日志和 HTML。证据分支首次使用独立根提交，后续只追加；冲突最多重试三次，禁止强推。重复发布同一证明可幂等返回。

运行时从 Git bundle 克隆干净提交，构造目标基线与源提交的合并代码树；不携带 editable core、宿主机环境或未提交文件。uv 缓存只复用下载及构建产物，虚拟环境每次重建。

## 与原 swarm-ut.sh 的对应关系

测试范围是原脚本 full 模式的 `tests/unit_tests`，不启用增量选择器。保留 `-n2`、60 秒超时、禁用覆盖率、禁止 worker 重启、HTML/JUnit；develop 使用 loadfile、最慢 30 项及已有 ut_schedule，dev-stable 使用 worksteal。

保留 all-extras、SQLite 替换、旧 telemetry fixture（仅目录存在时）与初始化命令回退、fastmcp/rich/httpx2 兼容安装。不同点：uv sync 增加 `--locked` 并使用锁文件登记的源（不替换镜像源而重新解析），锁文件过期会失败；固定 Python 3.12/uv 镜像，补充记录实际依赖；取消 OBS 凭据、上传与流水线变量写入，由 fork 证据分支替代。

镜像通过 `QEMU_GUEST_BASE=0x800000000000` 避免当前 Apple Silicon Docker QEMU 的地址布局兼容问题，原生 amd64 不使用该模拟器参数。

不能把上游既有失败改成成功、跳过额外用例或把小样本测试当作全量证明。

## CI 接入

先以观察模式对比旧 UT，稳定后把验证器设为必需检查。正式模式下缺少、过期或无效证明直接阻止合入，不自动补跑。

CI 的 `ci.sh`、`proof.py` 和 policy 必须来自受保护的基线/固定工具制品，不从 PR 中选择，部署时把认可框架安装到独立路径。首次上线需先批准框架和策略，再启用门禁；涉及策略的 PR 继续走原 UT 或维护者审核的迁移流程，不自行认可自身。

提供来自平台 PR 事件的 `PR_SOURCE_URL`（与 origin clone URL 一致）、`PR_SOURCE_BRANCH`、`PR_SOURCE_SHA`、`PR_TARGET_BRANCH`，不能读取证明文件来决定这些值。CI checkout 的 origin 必须是受保护的官方仓库。预置空 `.venv`（只需标准库）并设置：

流水线触发规则应排除 `ut-evidence` 分支的产品构建，避免把只包含证明的独立历史当作产品代码运行 UT。

```bash
export UT_APPROVED_FRAMEWORK=/opt/approved-ut-framework
export UT_APPROVED_POLICY=/opt/approved-ut-framework/policy.json
bash "$UT_APPROVED_FRAMEWORK/ci.sh"
```

验证器核对 source/base/tree、源提交身份、uv.lock blob、策略、镜像和平台、90 天有效期、全部报告摘要、两 worker 完整一致的收集及全部 JUnit suite；失败/错误不为 0、零用例或全部跳过均拒绝。

证据拉取使用浅克隆、部分克隆和稀疏检出，只请求匹配 source/base 的目录；服务器不支持过滤时可能退化成下载整棵证据树，需要结合实际 fork 体积监测。

合入由平台执行，不由验证器操作。源或目标分支变化后必须使检查失效并重跑，在合入时要求当前最新 source/base 的成功检查，避免校验后分支变化。须在实际 GitCode 流水线和分支保护配置中落实此项；本仓只提供入口，不自动变更远端配置。

## 双容器端到端模拟

```bash
bash scripts/local_ut/e2e.sh
```

允许工作区存在本特性未提交文件：模拟器把框架和测试复制到输出目录内的开发 clone，创建专用模拟提交；不在真实产品分支提交。以当前 `upstream/develop` 为基线生成临时 upstream/fork 裸仓库。

第一个容器执行真实全量 UT、生成证明、推送模拟 fork 的证据分支；第二个全新容器不装项目依赖、不运行 UT，从模拟 PR 元数据取得输入，验证并运行负向场景，再把验明的合并树推送到模拟 upstream/develop。通过独立读取远端 ref 确认合入。产物在 `outputs/local-ut-e2e/`，`e2e-result.json` 记录合入 SHA、负向场景和 CI 用时。

如果本地 UT 失败，模拟器只在临时 fork 中注入一个无成功证明的 PR，第二个容器必须拒绝并确认主干不变；整个命令保留本地 UT 的失败退出码。

这是 Git/容器层的 PR 生命周期模拟，不模拟 GitCode 的 HTTP API、权限及平台必需检查配置。

快速检验框架正向链路时可运行 `bash scripts/local_ut/protocol_smoke.sh`：创建只有一个真实 UT 的独立夹具，用正式原子指令执行 Docker 测试、生成并推送证明，再由第二个容器通过正式 CI 入口核验、执行 11 类拒绝场景并模拟合入。此结果只验证框架协议，不能替代 swarm 全量验收；产物在 `outputs/local-ut-protocol/`。

## 保留与追溯

凭证有效期 90 天，记录默认长期保留。Git 删除当前目录不能清除历史中的大文件，第一版不自动改写证据历史或删除远端分支。日志限于容器内测试及依赖安装，不记录宿主机环境变量；发布前依然应按团队约定检查测试是否输出业务敏感内容。
