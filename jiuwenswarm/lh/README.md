# `--lh`：long-horizon 控制器

本目录是 [long-horizon-controller](https://github.com/SELab-Leibniz/long-horizon-controller)
`193a46487966b6a1c0ef52f86c7b24dca2d7bbe9` 中与 agent 无关的共享控制器核心，
只保留 JiuwenSwarm 原生 worker 插件和通用插件。Harbor/Terminal-Bench、Chrys、
Chrys ACP、C7 基线和固定公共 CA overlay 仍留在控制器仓库，不随本集成发布。
候选归档、公开检查回执和交付使用的通用辅助函数随核心一起迁入；
来源与本地适配记录在 `SOURCE.json`。

suite 支持以下流程：

- 按当前 Work、输入与来源绑定的规划断点，以及独立 criterion 的并发复审和恢复。
- 隔离的可执行 Reviewer、检查方法诊断、审查准入与修复调度。
- 交付预留时间、检查生命周期、候选归档，以及基于完整需求的提前验收审计。
- 公开参考程序的多检查点比较；参考不可用、候选差异与可信回执分别记录。
- 原生事件的有界保留、内存压力证据、只读阶段的状态与日志隔离，以及 shell 进程终止保护。
- 原生公开验证在同一 criterion、同一 generation/review 阶段内最多一次定向补证：只允许读取本阶段成功 grep
  已发现、仍在冻结快照内且尚未读取的公开文件；补证复用原调查/无工具综合会话、原截止时间和既有准入，
  新证据只把增量块追加到既有综合会话并受独立上限保护；消费标志在调用前写入稳定的 Work 会话命名空间，
  UUID 变化不会重放同一不可变 criterion 阶段，绑定错误或不安全存储会 fail closed。普通
  JSON/schema/coverage 修复不会触发补证，未知异常不重试。
- 宿主 run-json 的 legacy suite 使用隐式默认澄清比例时，原生强制公开复审可在已运行任务上跨过澄清软截止：
  仅当同一绑定下出现新的、已校验且绑定公开来源的 criterion 检查点并构成严格超集时，才再推进一个切片，
  每个有进展的窗口至多一次；绝对上限仍取原 purpose/window、原 cutoff、完成预留、下游检查与发布时间和
  原预算半程锚点的最早值，控制器阶段截止不变。显式 `--clarification-budget-ratio` 退出该延续并保持原软截止。
- 强制公开复审中，一条 criterion 的复审以结构化的 `unavailable` 结果和同一冻结快照的阶段回执证明其公开证据
  确实不可得时，只挂起这一条，其它 criterion 继续各自的生成、复审和检查点保存。补证来源已封闭时，挂起记录连同
  原始要求与原因持久保存在本 Work 的规划断点中，后续调用对同一输入不再派发，输入改变才重新派发。一条
  criterion 自己的原生调用执行失败（证据目录位于该 criterion 自己的原生根下，且不是超时、预算、配置或协议错误）
  时同样只挂起这一条且不持久保存，后续调用会重新询问；同一次复审中后续的这种失败，只有在上一次之后另有原始
  criterion 新完成经复审的检查时才同样挂起（缓存命中和同一失败的再次询问不算新进展），否则不再视为局部，按共享
  失败立即结束整组，已有的各条原始执行失败一起参与终态选择，结果不取决于哪条先发生。超时、预算耗尽、停止、
  完整性与存储失败也照旧立即结束整组。只要还有 criterion 缺少已复审检查，完整契约就不算完成，各通道结束后
  复审以原始失败关闭。
- 强制公开复审未能完成并关闭时，`lh.finished` 的 `public_review` 块只携带原始 1-based criterion 序号、
  generation/review/aggregate/unknown 阶段、封闭的停止子类、已完成/必需数量和补证指标；不输出
  `criterion_id`，也不包含模型理由、路径、命令、文件内容、凭据或逐步推理。

使用 `--work-id` 与 `--expected-revision` 可以续跑已保存的原生 suite Work。
如果当前候选有符合条件的公开检查失败，控制器会把用例、检查点和复现方法交给
后续实际运行的 Worker、Planner 和独立 Reviewer。各角色沿用原 Goal Contract
和验收项 ID。新 Work 从自己的证据开始。

共享恢复逻辑支持由调用方确认旧执行器已停止并已切换会话的情况。重试前会校验
已封存的 P0 和中断的 P1 操作，并恢复原截止时间与连续停滞记录。持久会话切换由上游
external driver 管理。普通原生续跑遇到未封存的 P1 时会报告中断，供调用方检查。

## 入口

不带 `--lh` 时，`jiuwenswarm` 与 `jiuwenswarm-process` 的行为完全不变。带上
`--lh` 时，两个入口都在原有参数解析之前转到本控制器：

```bash
jiuwenswarm --lh "修复 issue #123" --cwd /path/to/repo
jiuwenswarm-process --lh --task task.md --cwd /path/to/repo --verify "pytest -q"
python -m jiuwenswarm.lh --task task.md --workdir /path/to/repo --output /tmp/lh-out
```

### 与 `--run-json` 组合（Beacon `JIUWENSWARM_EXTRA_ARGS`）

```bash
jiuwenswarm-process --run-json /tmp/jiuwenswarm_run.json --lh [控制器参数...]
```

- run JSON 提供题目（`input`）、工作区（`workspace.cwd`）和可选的 `timeout_seconds`（无显式
  `--budget-seconds` 时作为控制器/模型预算和 accepted 发布时钟，但不是 partial 发布的 hard 上限；
  有显式 CLI 模型预算且无宿主时 JSON 不改变该预算；显式宿主上限生效时，更早的 JSON timeout 仍是
  accepted 与 partial 共同的 hard 上限）；`--lh` 之后的参数配置控制器，如 `--verify`、`--control-profile`。
  不能再给 prompt、`--task`、`--cwd`；未知参数、`mode` 非 `agent.code.normal`、带
  `session_id`/`model`/`output_schema`/`host_tools` 时，输出 `failed` 的 `result` 记录并以 2 退出。
- 控制器在工作区的私有副本里运行，`.pact` 账本和角色 worktree 不进入原仓库；结束后只把导出的
  候选补丁写回原工作区，由调用方采集 diff。对已验收的候选，写回前核对工作区仍与 S0 或候选一致，
  写回后逐项核对文件内容、可执行位和符号链接目标。子模块检出按私有副本记录的文件逐项核对，调用方索引中的
  gitlink 本身不算差异。Git 检出时会转换的文件（例如 `.gitattributes` 以 `eol=crlf` 检出的文件），除与 blob
  逐字节相同外，只接受 Git 为该 blob 检出的字节；其余改动（包括只改换行）仍算差异。`lh.finished` 事件的
  `verified_workspace_tree` 字段记录核对通过的 Git 树。
  强制公开复审被关闭时，同一事件另带 `public_review` 块，包含固定基线键（schema、阶段、停止子类、
  原始序号、完成/必需数量和补证计数）并可能带有可选诊断。该块不输出 `criterion_id`。强制公开复审
  未关闭时，同一条 `lh.finished` 事件省略 `public_review`，但仍可能带有 `runtime_error_category`。
  工作区已包含相同候选时直接返回，部分候选仍可导出供外部评分，`verified_workspace_tree` 为 `null`。
- 标准输出仍是机器协议 JSONL：启动时一条 `lh.enabled` 事件（启用证据，含 workflow、预算、
  控制器输出目录），结束时一条 `lh.finished` 事件（stop_reason、应用的文件），最后一条
  `result`，其 `usage` 为全部原生 worker 调用的 `usage.json` 之和。
- 退出码：0 已应用候选；4 无可导出候选；3 控制器内部失败；1 未发布 selection；5 补丁应用失败。

### 宿主截止时间与 run JSON 预算

run JSON 的 `timeout_seconds` 是控制器/模型时限：无显式 `--budget-seconds` 时它决定模型预算，并作为
accepted 发布的截止时钟；单独使用时它不是 hard 上限，因此控制器晚返回后，已封存的 partial 仍可实际写回。
run-json 专用参数 `--host-timeout-seconds` 与可选的绝对 `JIUWENSWARM_HOST_DEADLINE_UNIX` 才是 hard 上限。
它们都从一次性入口起算；存在宿主时，更早的 JSON timeout 会与宿主上限取最早值，并作为 accepted 与 partial
共同的 hard 上限。硬截止时间取生效上限的最早值，不随 `--budget-started-at-unix` 移动，arena/资源准备耗时
也计入其中。

没有绝对计时器的宿主应把相对预算作为额外 CLI 字符串传入；例如宿主允许的墙钟预算为 10200 秒时：

```bash
jiuwenswarm-process --run-json /tmp/jiuwenswarm_run.json --lh --host-timeout-seconds 10200
```

掌握真实墙钟的宿主也可以提供绝对 Unix 时间戳：

```bash
JIUWENSWARM_HOST_DEADLINE_UNIX=1767225600 \
  jiuwenswarm-process --run-json /tmp/jiuwenswarm_run.json --lh
```

控制器/模型预算单独计算：显式 `--budget-seconds` 优先；否则在 run JSON `timeout_seconds` 是唯一提供的
时长时使用它（包括长于 benchmark 隐式默认值的情况）；否则使用既有工作流默认值。无宿主时 JSON timeout
只约束控制器和 accepted 发布时钟，不是独立 hard bound；显式 CLI 模型预算仍优先于 JSON timeout。有宿主时
真实上限仍相互约束：CLI/模型预算可以比硬上限更严格，但永远不能延长硬上限，JSON/宿主硬上限也不会因更长
的 CLI 预算而放宽。存在显式宿主上限时，控制器会在硬截止前保留一段有界
`finish_grace_seconds(hard_duration)` 供导出；若显式模型预算本来就在该保留点之前安全结束，则不再缩短。
没有显式宿主上限时，unhosted 的 JSON-only/默认预算保持原有精确值；该参数只在 run JSON 入口接受，直接的
`--lh` 不接受。

`--deadline-only-turns` 下，显式 `--turn-timeout` 必须等于原始未裁切的任务时长（显式
`--budget-seconds`，否则 JSON-only 的 `timeout_seconds`）。仅当该值匹配且宿主收紧有效预算时，入口才把
turn timeout 同步为收紧后的模型预算；不匹配会在创建 arena 前返回 `INVALID_ARGUMENTS`，未显式给出
turn timeout 时仍按原规则推导。

非法、非有限、无法表示为 UTC 时间或已过期的时间值会在准备 arena 前返回 `INVALID_ARGUMENTS` structured
result。显式存在但为空的 `JIUWENSWARM_HOST_DEADLINE_UNIX` 按非法处理（fail closed），而不是当作未设置；
非法或超出标准 Unix epoch 可表示范围的值也不会回退到其它预算来源。毫秒级 epoch 会因超出可表示范围而被
拒绝。arena/资源准备完成后、控制器启动前还会再次检查是否过期。

只有存在显式宿主上限时才增加时钟字段。此时 `lh.enabled` 与 `lh.finished` 会报告具体的有效控制器
`budget_seconds`、`budget_source`、模型截止 `deadline_unix`、最早的 `hard_deadline_unix` 及其来源、
显式 `host_deadline_unix` 和 `publish_reserve_seconds`。当控制器截止取
`min(model, hard - reserve)` 中的宿主保留点时，发布获得完整的端到端硬窗口（accepted 与 partial 一致）；
只有显式模型截止早于该保留点时，才沿用更早的模型窗口，accepted 时钟绝不会被延长。没有宿主上限时机器
输出保持原形状；此时显式 CLI 预算优先，run JSON `timeout_seconds` 仅在无显式 CLI 预算时作为控制器预算和
accepted 发布时钟，partial 发布不受该 JSON 时钟的 hard 约束，控制器晚返回后仍可写回。

截止检查是协作式的：发布在每次 Git/文件操作前后采样时钟，不会抢占已经阻塞在内核中的文件操作。该操作
返回后若已超过适用截止时间，结果会被拒绝，不能据此完成发布或验收；已经开始的 apply 也可能只留下部分
写入。只有在核对成功后才记录发布证据，失败、超时或取消时仍整键省略 `publication`。

发布函数完成对调用方工作树的真实核对后，`lh.finished` 可能增加 `publication` 诊断块：`selected_tree`
是已核对的选中树，`has_task_changes` 表示该树是否不同于 S0。该块只在核对成功时出现，绝不从
`applied_files` 推断任务是否有改动——幂等候选可能已经存在，因而返回空的 changed 路径但仍有任务改动。
partial 候选的 `verified_workspace_tree` 仍为 `null`，也不会被标记为已验收；核对失败、超时或取消时整键省略。

控制器以内部失败结束，且能导出的唯一封存候选与 S0 完全相同时，没有可交付的改动：`outcome.candidate_available`
为 false，不执行发布，`publication` 整键省略，退出码仍为 3，`selection.json` 的 `export_status` 为
`exported_without_task_changes`。已封存且不同于 S0 的候选在失败停止时照常发布；非失败停止的行为不变。

`lh.finished` 还可能带有三个其它可选诊断，均使用封闭取值，字段不适用时整键省略。顶层的
`runtime_error_category` 仅在 `internal_failure` 为 true 且最先捕获的异常仍决定最终 `runtime_error`
时出现，其六个固定标签为 `pact_state`、`pact_contract`、`timeout`、`os_error`、`subprocess` 和
`unknown`。`public_review.cause` 给出所选复审失败的原因。`public_review.supplement_decision` 记录
针对所选原始 criterion 及其 generation 或 review 阶段作出的补证决定，若没有唯一选定的 criterion
和阶段，即使汇总的 `supplement_attempts` 非零也整键省略。`supplement_attempts` 和
`supplement_new_files` 汇总所有参与复审的通道。这三个可选诊断只披露固定标签，不含原始错误、异常文本、
模型文本、地址或路径。

保存候选之前，控制器按任务容器 cgroup 的内存余量做一次准入。准入因内存压力被拒绝时，本次保存尚未封存任何内容，
控制器仍独占该角色工作树：它最多等待 10 秒，且不超过当前模型窗口的剩余时间，期间只读取 cgroup 文件、不启动进程；
等待还会在硬截止之前、原预算的正常收尾预留（`--finish-reserve-seconds` 的默认值）开始处结束，即使选了更小的预留
也是如此，因为拒绝本身仍需在硬截止前完成清理和上报。同一预算回落到同一阈值以下后，按原条件重新准入一次。
内存回落不等于可以保存：结束等待的那次采样之后，以及重新准入返回之后，控制器都会重新读取停止请求、截止时间和
该操作的归属，全部仍然允许才交给 Core 保存。最后这次复查就是边界：在它之后才到达的停止请求，面对的是一次已经
开始的保存，与未经等待的保存相同。取消、模型窗口已结束、读数无法判定、限额发生变化，或压力持续到时限，仍以
`memory_pressure` 结束，与此前相同。角色不会被再次调用，同一候选也不会保存两次。若等待期间该 Work 的操作标记
已转给其他所有者，拒绝路径只释放自己的句柄，不改动该标记。

默认工作流为 `suite`：S0 → P0 → S0 上澄清/定位 → Goal Contract / Initial Plan →
P1 → 审查与修复循环 → 验收与交付，由 PACT Core 管理公开检查与接纳。各阶段
模型调用通过 `jiuwenswarm-process --run-json -` 进入原生机器接口
（`jiuwenswarm.long_horizon.worker.JiuwenWorker`）。

| 参数 | 默认值 |
| --- | --- |
| `--cwd` / `--workdir` | 当前目录（必须是 git 仓库） |
| `--output` | `$TMPDIR/jiuwenswarm-lh/<task-id>-<trial-id>`，必须在仓库外且为新目录 |
| `--worker-bin` | 与当前 Python 同目录的 `jiuwenswarm-process`，否则取 `PATH` |
| `--config-template` | 当前激活的 `config.yaml`；必须不含明文密钥（用环境变量引用） |
| `--budget-seconds` / `--timeout` | suite 48 小时，benchmark 1 小时 |

两种模式默认按原截止时间运行，实施轮数和角色调用总数均无默认上限。
`--max-stalled-turns N`（兼容拼写 `--max-turns N`）只限制连续无效的实施轮次。
例如，原有公开检查从失败转为通过，或独立审查确认剩余缺口减少，会把停滞计数清零，
并重新开放诊断和验收审查。相同的失败重复 N 轮后，控制器以
`implementation_stalled` 停止派发 Worker。换树、重复读取同一回执和恢复会话本身都不会补充额度。
累计调用、原截止时间以及调用方显式设置的 `--max-role-calls` 总开销上限保存在原 Work 账本里。

`--finish-reserve-seconds` / `--cutoff-at-unix` 绑定交付时间边界；
`--review-diagnosis-limit` / `--review-acceptance-limit` 设置审查熔断上限；
`--clarification-max-rounds` 限制无人值守下连续未解的问题轮次。待解决问题减少或修复通过检查会清零该计数，澄清时间仍受 `--clarification-budget-ratio` 约束。
`--early-audit-max-rounds` 限制早期验收后连续无效的覆盖修复轮次。新的进展会恢复审查和修复额度，替换已验收候选仍需通过公开检查和新一轮验收。
无人值守时默认按 suite 策略处理未决问题，`--allow-user-interaction` 保留人工答复等待。
`--no-dependency-materialization` 为 hosted native suite 关闭下文所述的离线 pnpm/npm 捕获与逐角色、逐验证物化；
benchmark、unhosted 和直接 `--lh` 不受影响。
Linux root 环境下可通过 `--reviewer-uid` / `--reviewer-gid` 配置专用 Reviewer 身份。

### Hosted pnpm/npm 依赖物化

仅批准的 native hosted suite（`--run-json` 且存在真实宿主上限、`--workflow suite`）会在 P0/P1 和公开检查中保留
离线 pnpm/npm 工具，同时避免被忽略的依赖树进入 Core。Core 启动前，控制器在不跟随符号链接的前提下扫描一次性
arena 中所有外层 `node_modules`。pnpm 工程只有每个 root 都具备被跟踪的 package manifest、是根
`pnpm-lock.yaml` 中声明的 importer、与已安装的 pnpm lock/metadata 一致，并且被仓库忽略规则覆盖时，整组
才会被接受。npm 工程只接受根目录唯一的 `node_modules`：根 `package-lock.json` 或 `npm-shrinkwrap.json`
（二者只能有一个，lockfile 版本 2 及以上）被跟踪，npm 安装记录 `node_modules/.package-lock.json` 中的每个包
都在被跟踪的锁文件中且版本（及来源、完整性值，若两边都有）相同，没有其它包管理器的锁文件或标记，并且被忽略规则覆盖。
否则整组拒绝，任何角色都不会获得工具。接受的 root 会移入控制器私有存储，仅在对应 P0/P1
调用期间私有复制到该 writer checkout，并在 Core 捕获候选前删除。捕获被跳过时会保留调用方受跟踪文件；
仅角色本地的依赖副本是可选的，调用方原始 checkout 不会被修改。依赖清单以紧凑 JSON 写入，写入前就按读取上限
（16 MiB）检查；超过上限的捕获会被跳过并把 root 放回 arena，不会出现采集成功、角色却读不了的情况。

Core 每次公开验证都会从候选提交新建一次性检出，其中没有被忽略的依赖。只有当候选中被跟踪的 manifest、
锁文件与工作区配置逐个 blob 与捕获时相同，检查包装器才会在第一条检查前把私有依赖复制进该检出：目标必须空闲、
位于真实目录下且被候选自己的忽略规则覆盖，每个文件按清单的大小和摘要核对，失败时删除已复制的内容。候选改了
manifest 或锁文件时不复制，因为已安装的工具不再是锁定的版本。每条派生检查的结果带 `dependency_handoff`
（`materialized` 或 `skipped` 及原因）。复制的依赖属于被忽略文件，不会进入候选提交，Core 移除检出时随之删除。

复制完成后，包装器记下每个副本条目的 lstat 身份（内容或元数据改动会更新 ctime，替换会换 inode，增删条目会更新所在目录的
mtime）。每条派生检查结束时及下一条派生检查开始前逐项比对，只列出时间变化的目录：检查改动、删除或新增的条目写入该检查结果的
`dependency_residue`；改动或删除的条目按清单的大小和摘要从私有捕获重新复制，新增的条目（例如缓存）删除。复原不跟随
符号链接，不写依赖根以外的位置，因此每条派生检查都从捕获时的依赖开始，结论不随检查顺序变化。任务提供方的命令保持原有的
共享顺序，只在第一条派生检查开始前复原。无法复原时（例如捕获本身已与清单不符），之后的派生检查不再运行，结果为失败并带
`dependency_prerequisite`（`dependency_integrity`）；派生检查改动或删除了安装放置的条目（所声明依赖包安装位置内的文件，
或 `.bin` 项）后自身失败，也带此标记。依赖根下不由安装放置的条目（例如测试运行器每次运行都改写的结果缓存）同样记录、
同样复原，但改写它们不决定检查自身的结论：同一断言失败无论该文件捕获时是否已存在、写回的字节是否相同，都仍交回作者。
检查改动依赖后自身通过的结果保留原状，只以 `dependency_residue` 记录，由复审判断该方法。

派生检查失败时，若其命令直接或经其运行的 package 脚本点名了项目依赖提供的可执行文件（捕获清单中的
`node_modules/.bin` 项或 npm 锁文件中依赖包的 `bin`），而检查开始时和结束时该检出的各个 `node_modules/.bin`
都没有提供它（悬空链接不算提供），结果会带 `dependency_prerequisite`（`project_tool`）。退出码是 127
还是被包装成 1 都一样。命令按路径点名项目所声明依赖包安装位置内的文件时（npm 锁文件中的安装位置、根
`package.json` 的依赖或捕获清单中的包），例如 `node node_modules/<包>/bin/cli.js`，若检查开始和结束时该文件
都不存在，且候选的忽略规则把该位置排除在候选提交之外，也同样记录。同一文件写在由 shell 给出的目录之下时
（`"$PWD/node_modules/..."`、`"$(pwd)/..."`、`"$dir/..."`），按失败运行自己打印的内容判断，与目录的写法无关：
输出以绝对路径点名检出中该文件本身时，说明运行就在缺失的位置找程序，结果带同样的记录；输出点名的副本实际存在时
（例如从别处运行的工具的调用栈），不作记录；两者都没有点名时（例如检查丢弃了输出，或点名的只是别处同样不存在的副本），记录带
`"launch": "unconfirmed"`，表示工具是否启动未决，该失败同样不作为候选的证据。
带 `project_tool` 或 `dependency_integrity` 的失败按运行环境处理：不完整复审之后的反馈阶段、
完整复审之后的 P1 路由（`method_routing.method_diagnosis`）和交给后续 Worker 的回归记录（`regression_handoff`）
都用同一判断（`method_routing.recorded_environment`：只认结果为失败、退出码为整数且标记完整的行；行是否属于当前
候选与当前登记的定义，由各消费方照旧核对），不作为候选缺陷交回作者。P1 路由把它作为方法前提失败处理：先让复审修正方法并在同一候选上重验，仍只剩这类失败时以
`public_check_method_unresolved` 停止。检查自己装上了该工具，或缺失的是项目自身（根 package）应提供的可执行文件时，
都不在此列，仍是候选缺陷；已安装工具运行候选后出现的断言失败、候选漏交本地源码，也仍交回作者；
未声明的包、项目自己跟踪的依赖目录、经已安装链接解析到项目自身文件的路径同样如此。若工具确实从检出之外的副本运行、
经 shell 给出的目录到达、自身不打印任何路径，而检出又缺少该包，则记为未决，而不是候选的失败。

包管理器与环境配置（例如 `.npmrc`、`.env`）按名称排除，绝不读取、哈希或复制。全程不使用网络、不安装包、
不执行 lifecycle 脚本、不读取私有凭据。`--no-dependency-materialization` 会为 hosted suite 关闭整个特性，
包括捕获与阶段报告；`benchmark`、unhosted run-json 和普通直接 `--lh` 行为不变。

## MemGraph（默认关闭）

原 ContextGraph 集成已改名为 MemGraph，默认关闭：

- 控制器侧：只有同时提供 `--memgraph-command` 与 `--memgraph-receipt` 才启用只读
  语料查询；未配置时记录为 unavailable。
- 原生 worker 侧：只有设置 `JIUWENSWARM_MEMGRAPH_ENABLED=1` 并提供
  `MEMGRAPH_HTTP_URL`、`MEMGRAPH_EXPECTED_RECEIPT_SHA256`、`MEMGRAPH_EXPECTED_CORPUS`
  （以及调用 journal `MEMGRAPH_CALL_AUDIT_PATH`）时，才注册
  `jiuwenswarm.long_horizon.memgraph_mcp` 只读 MCP。

## 从 PR 安装

在本分支根目录使用 Python 3.11–3.13。WorkSwarm 随仓库提供 [PACT Core WorkRuntime 源码](../pact_core/)。默认的 `suite` 和原始任务 `benchmark` 都导入这份源码。快照过滤器需要的 `pathspec` 已纳入默认运行依赖；安装时无需 extra。`lh` extra 名称保留为兼容别名。完整审计范围与条件可选依赖见 [运行依赖检查](DEPENDENCIES.md)。

```bash
uv sync --frozen --no-dev --no-editable
uv run --no-sync jiuwenswarm-process --lh --help
uv run --no-sync python -I -m jiuwenswarm.lh.initialization_smoke --check-native-imports
```

初始化 smoke 使用临时 Git 仓库和非空 `.gitignore`，通过真实控制器、WorkRuntime 与原生快照实现完成 S0，在 P0 前停止，并禁止模型 worker 执行。它不需要 pytest 或开发依赖。可用 `--output /path/to/fresh-directory` 保留检查报告和 `selection.json`。该检查覆盖初始化，不代表模型执行、完整工作流或外部评测通过。

`--check-native-imports` 另在隔离子进程中用包内完整配置执行原生预检：按 Beacon seed 规则准备独立的数据目录，调用真实 `JiuwenWorker.run()`，分别验证可写、只读和禁用工具的角色配置隔离及请求 schema。检查在原生启动边界硬停止，不启动模型进程；环境变量名称保持原样。随后检查原生日志／状态目录和 Process CLI runtime 导入。全程禁止网络访问，保留配置快照、请求和 JSON 诊断；任一步失败或超时都会让整个 smoke 失败。

CI 在全新 Linux/Python 3.11 环境中按上述默认生产安装方式安装，再从源码目录之外、禁用网络的容器运行 smoke，避免开发依赖或源码路径掩盖安装缺漏。

默认配置的 `browser.decision.api_key_env` 填写环境变量名。OpenRouter 使用 `OPENROUTER_API_KEY`，TypeSafe 使用 `TYPESAFE_API_KEY`，共用主模型密钥时可填 `API_KEY`。密钥值由运行环境提供。

离线部署若使用 `--no-deps` 手动配置依赖，可用下列命令从仓库安装 `pathspec` 并核验 SHA-256。正常默认安装不需要此附加步骤。

```bash
python -m pip install -r jiuwenswarm/lh/requirements.txt
```

## 从单个 WorkSwarm wheel 安装

`uv build` 生成的 WorkSwarm wheel 和源码发行包均包含 WorkRuntime 的 Python 文件、角色配置和仪表盘资源。如果已有 JiuwenSwarm 基础依赖，下面的命令可用单个 WorkSwarm wheel 完成离线安装。解包步骤为 pip 提供内附的 `pathspec`。

```bash
python -m zipfile -e workswarm-0.2.5b1-py3-none-any.whl unpacked
python -m pip install -r unpacked/jiuwenswarm/lh/requirements.txt
python -m pip install --no-index --no-deps --force-reinstall ./workswarm-0.2.5b1-py3-none-any.whl
jiuwenswarm-process --lh --help
```

从旧的 `python -m jiuwenswarm.long_horizon` 迁移时，用 `jiuwenswarm-process --lh --workflow suite --task task.md --cwd /path/to/repo` 启动新 Work。运行原始任务流程时将 `suite` 改为 `benchmark`。[Core 版本、来源和源码校验值](SOURCE.json)

## 未变更草稿重试（可选）

`--retry-unchanged-draft` 默认关闭，仅对 `Code` 配置生效。开启后，若首次 P0 已完成并封存，
其候选树与冻结的 S0 完全一致，没有已通过或已选中的公开检查，也尚未进入澄清、审查、验收或
交付，则允许在澄清前再执行一次未变更草稿重试。该重试最多一次：第二次草稿无论是否修改树，
都不会再次触发；已有澄清尝试（包括 partial/exhausted/failed 公开证据）也会阻止重试。

重试不会购买新窗口。它复用首次 P0 准入时记录的原始绝对 purpose deadline，覆盖准备、封存和
公开检查；不会采用 bounded 阶段在原配额耗尽后回退到的 Worker deadline。若该边界已过，或剩余
时间不足 `min(60, max(1, turn_timeout_seconds))`，则跳过。原始 P0 回执、快照和原始进度保留在
重试标记中；若第二次草稿已保存但尚未封存，恢复时先封存并终结该标记，不会重放外部调用。
默认关闭时冻结输入不变，旧 Work 的配置字节保持不变。

## shell 无法读取的公开检查

每条已登记的公开检查都是一条命令行：Core 的检查运行器用 `/bin/sh -c` 启动它；用 shebang 或 `pipefail`
前导声明 Bash 的命令由 suite 交给 `/bin/bash`。原样交给 shell 的其它运行时脚本（例如 JavaScript 或 Python
源码）在任何候选上都会停在 shell 的语法错误处，到不了它要断言的内容。这样的检查不用于返修，也不用于选稿：

- 生成：每次公开验证合成（每条准则的生成与独立复审）都让登记可能选用的 shell 只读取、不执行每条命令（`-n`）。
  所有这些 shell 都无法读取的命令作为校验错误退回同一合成会话，附上 shell 自己的第一条诊断，并提示在命令行上
  启动运行该脚本的程序（例如通过 here-document 交给它）。沿用普通的修复轮次；轮次用尽时该准则不完成复审
  （`native_repair_exhausted`），此前已复审准则的检查保留，该准则保持待核。
- 执行：派生检查启动前，Core 检查运行器的包装层先让运行它的 shell 只读取同一文本（`-n`）。shell 拒绝读取、
  且检查随后以同一状态和同一诊断失败时，结果记录 `method_prerequisite`
  `{"kind": "shell_syntax", "value": <shell>, "diagnostic": ...}`。这覆盖任何途径登记的方法：P1 或 benchmark
  角色的 `<pact-checks>`，以及本版本之前复审的检查点。与其它方法前置条件一样，这一行不是候选的证据：反馈阶段
  记为 `environment`，既不交给作者，也不用于选稿；Worker 路径上交给诊断复审，由它修订或暂停该方法，未变化的候选
  在下一个 Worker 之前用修订后的方法重新验证；只剩这类失败时以 `public_check_method_unresolved` 停止；回归交接
  不纳入这一行。
- shell 能读取的命令无论其启动的进程如何结束，都保留自己的结果：断言进程自行以状态 2 退出、解释器报告的候选
  自身语法错误、普通 shell 断言、包装解释器的 shell 脚本，都照旧判定。不从输出文本猜语言，也不给命令自动套
  解释器。每一行恰好都能读作 shell 命令的脚本（例如只有 `import` 和 `assert` 语句）失败于命令查找，shell
  无法把它与候选应交付却缺失的程序区分，仍按候选失败处理。

## 公开复审未完成时的检查反馈

宿主 run-json 的 legacy suite 由原生插件执行强制的完整公开复审。只要有一项准则无法复审，复审即关闭，
Work 回到 `p0_saved`，本次调用交付已保存的首稿。此前已经完成严格复审的准则各自留下了可执行的检查，
原始预算往往还有剩余。此时控制器默认执行一个反馈阶段：

- 只使用本 Work、本次输入中仍能自证的已复审准则检查点。检查按完整复审发布时的名字
  （`suite-ac<序号>-check<n>`）注册为 Core 的待定检查，由 Core 在候选检查点的独立检出中执行，
  不生成、修补或推断任何检查，也不发起模型调用。未复审的准则保持待核，Goal Contract 和任务要求不变。
- 同一候选至多观测两次。两次都通过记为 `passed`；两次都失败且症状相同记为 `reproduced`；两次都失败
  但症状不同记为 `inconsistent`；一次通过一次失败记为 `unreliable`；检查运行器记录了缺失的前置条件
  （运行时工具、shell 选项、临时目录、shell 无法读取的命令、检出中缺少的项目依赖工具）或命令未能启动记为 `environment`；
  截止前未能跑完记为 `not_run`。
  症状按退出码和两路输出比较，比较前只屏蔽已知在同一失败的多次运行之间必然不同的文本：所有行中本次检出的目录名和
  临时目录下的目录名，以及整行可确认是测试运行器自身耗时报告的行中的时间（pytest 的 `=== 1 failed in 0.12s ===`、
  unittest 的 `Ran 1 test in 0.001s`、Node 的 `duration_ms`、Jest 的 `Time:`、Vitest 的 `Duration` 与 `Start at`、
  带状态标记和 `(12 ms)` 的用例或文件行、go test 与 cargo test 的汇总）。其余文本不论是否带引号都按原样比较：
  别处的时长、时刻或十六进制值，包括多行差异中的行（如 `+   color: 0xff2200,`），可能就是被断言的内容，产品无法
  把它与检查自己打印的文本区分，两次运行在此不同即记为 `inconsistent`，并把每次运行都给作者看。运行器在 12,000
  字符处截断的输出若含换行，只比较截断点之后的完整行；不含换行的单行按原样比较。原始输出字节不必相同，同为退出码
  1 的两条不同断言也不算同一失败。
- 本轮子集的决策点是：对本次调用将要交付的稿件，首次观测到每个已注册检查都通过——无论该稿是保存的首稿，还是
  反馈轮返修后的稿件。此时向写出这些命令的一方提问一次：仅依据公开契约和冻结基线，不看候选，判断是否存在某条
  已复审准则写明、而其任何已注册命令都未进入的义务。一条准则可以写明两个条件并承诺两者同时成立时的结果；若命令
  调用接口时其中一个条件未满足，它断言的是另一种情形，于是在遵守该承诺的实现和忽略它的实现上都会通过。提案只在
  以下全部成立时被采纳：所属准则由本次复审独立复审过；所引义务是该准则自身的措辞；命令能被注册路径接受；命令
  自身即可成立，不运行项目的测试文件；且不是该准则已注册的命令。每条准则最多一个，总计最多四个。已注册命令按
  两种形式识别——复审返回的原文，以及注册路径实际执行的形式（声明 Bash 的脚本会交给 `/bin/bash`，两者因而不同）
  ——以任一形式重复提出，都在付出审核之前被拒绝。
- 逐字引用需求、命令能运行，都不足以采纳这样一个命令：命令可以引用一条真实义务的措辞，却断言与该承诺相反的结果，
  于是在所有遵守承诺的实现上都失败。因此每个被采纳的提案都交由未提出它的一方审核——独立的阶段与会话、冻结基线、
  不看候选——对照原始要求，并沿用生成公开方法时独立复审所依据的同一套指令；该审核返回它愿意担保的命令。只有按
  注册路径读取后与被审核命令逐字节相同的回复才算核准，核准结果绑定这些确切字节记录下来。审核改写了命令、认定该
  义务无可观测的公开检查、回复不可用或无法进行时，已注册子集、交付的稿件和已取得的证据全部保持原样，也不会有
  任何内容交给作者。
- 被核准的提案成为该准则的普通派生检查，与其它检查一样被观测：只有每次运行都失败才会交给作者，后续稿仍须在不破坏
  任何通过检查的前提下修好它。它以任何生成方法都无法占用的名字注册：一次生成回复最多含 100 条检查，复审为一条
  准则发布的是 `check1` 至 `check100`，新增观测则从 `suite-ac<序号>-check101` 起命名。因此之后的复审若为该准则
  带来或发布另一条方法，该方法仍以自己的名字、自己的命令注册，与新增观测并存。
  提案被拒、回复未给出提案、以及观测结果为通过，同样让交付的稿件和结束原因保持原样。
  该提问每个 Work 只进行一次——已记录的回答、重复恢复、准入耗尽、以及没有新公开证据的回复都会结束该阶段，而不会
  再次提问。被核准的观测会带入同一 Work 的后续调用并在那里重新注册，且仅在携带的核准仍绑定其自身命令字节时有效。
- 只有 `reproduced` 和 `inconsistent` 会交给原作者一轮修复。提示保留完整的原始要求，说明检查只覆盖
  部分准则。子集中含有覆盖提问新增的观测时，提示会点名该检查，并只陈述对它实际做过的事：它在复审关闭之后由
  写出其它检查的一方提出，再由未提出它的一方单独对照原始要求审核这一条命令并原样返回。
  `reproduced` 引用一次运行的输出；`inconsistent` 逐次引用每次运行的输出，并说明其中任何
  一次都不能当作原因。`unreliable`、`environment` 只列出名称，不作为修改依据。
- 作者的一轮沿用原实现用途的准入、原绝对截止和普通的候选保存路径，并在截止前为新稿留出两次观测的时间。
  准入标记在外部调用之前落盘。
- 新稿只有在此前每次都失败的某项检查现在两次都通过、且此前通过的检查无一例外仍然通过时才被选用，
  随后针对剩余的失败继续下一轮，连续停滞计数清零。未修复、发生倒退、树未变化、无法在截止前判定或观测条件变化时，
  交付的仍是上一份稿。是否再给一轮单独判定：被拒绝的新稿若修好了本轮交给它的某项检查、仍有每次都失败的检查，
  且其观测完整、对应 Core 当前的确切候选，就从这份稿再给作者一轮，交给它这份稿自己的失败记录、它修好的检查，
  以及在交付稿上通过而在它上面未通过的检查；新一轮的稿仍与交付稿比较决定是否选用。本轮没有修好交给它的任何检查、
  失败已交过作者、剩下的失败无一可由作者处理（不稳定、环境、未运行）、树未变化、无法判定，或遇到停止、截止和
  准入拒绝时，阶段结束；交付稿必须仍可导出，其封存导出不再通过校验时从 Core 自己的检查点重新导出。
  同一棵树的同一组失败只交给作者一次；修好了交给它的检查的一轮也会把连续停滞计数清零。
  进展按检查（命令）计：一条准则的两条独立检查
  可以分两轮各自修好并各算一次进展；一条命令同时断言两项行为时，只修好其中一项的稿件退出状态仍是失败，
  报错换成另一条断言既不证明进展也不算修复（检查运行器只提供整条命令的退出码与输出，不提供逐断言结果）。
- Core 不能把较早的稿重新设为当前候选，未被选用的新稿仍是 Core 的当前候选，交付以本阶段在 Work 中的
  记录为准（`selection.json` 的 `export_status` 为 `exported_from_partial_review_feedback`）。
  同一 Work 的后续调用在开始复审之前先读取该记录：准入后未保存的一轮不重放（`not_auto_resumable`）；
  已保存但未判定的稿先判定，不再调用作者；此前保留了旧稿的 Work 直接交付旧稿，不再复审，也不进入绑定和 P1。
- 该阶段不是公开验证：`selection.json` 的 `public_verification` 保持为空，复审仍未完成，
  不产生 P1 准入、验收或交付，`stop_reason` 仍是复审关闭的原因。作者这一轮自身超时只记入该轮记录；
  只有原生配置漂移会像其它任何一轮那样把 `stop_reason` 记为 `configuration_drift`。

阶段的完整记录写入私有输出目录的 `partial-review-feedback.json` 和 `selection.json` 的
`long_horizon.partial_review_feedback`。`lh.finished` 在该阶段运行过时增加 `partial_review_feedback`
块，只含计数和封闭标签：`status`、`stop`、`reviewed_checks`、`rounds`、`rounds_selected`、
`selected`（`first_draft` 或 `later_draft`）、首稿和所选稿的六类计数——各自基于观测该稿时已注册的子集——以及
`coverage_checks`：覆盖提问新增并通过核准的观测数量，仅在确有新增时出现；不含检查名、命令、输出、路径或模型文本。
阶段未运行时整键省略。

`--no-partial-review-feedback` 关闭该阶段，行为与此前一致。关闭会写入冻结输入，默认开启时冻结输入不变，
旧 Work 的配置字节保持不变。benchmark 流程、带 `--verify` 的 suite、bounded 配置和非宿主入口没有
强制的完整公开复审，不执行该阶段。
