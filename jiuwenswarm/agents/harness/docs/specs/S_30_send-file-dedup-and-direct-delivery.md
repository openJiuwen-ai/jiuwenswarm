# SendFileToolkit 会话级去重与 TurnFinalizerRail 收尾直发契约（send-file-dedup-and-direct-delivery）

## 元信息

| 项 | 值 |
|---|---|
| 类型 | spec |
| 编号 / slug | S_30 / send-file-dedup-and-direct-delivery |
| 关联模块 | `jiuwenswarm/agents/harness/common/tools/send_file_to_user.py`（`_SENT_FILE_PATHS_BY_SESSION` / `_partition_sent_files` / `resolve_delivery_candidates` / `send_files_directly`）、`jiuwenswarm/agents/harness/common/rails/turn_finalizer_rail.py`（`_delivery_candidates` / `_close_delivery`）、`jiuwenswarm/agents/harness/common/tools/moved_file_lookup.py`（按回执查找已改名文件） |
| 最近一次修订日期 | 2026-12-16 |
| 关联 bugfix | [[B_21]]（文件身份去重 + 同请求单次投递闸）、[[B_25]]（已投递文件改名后补发） |

## 范围 / 边界

### 本规约管什么

- 会话级发送去重注册表（`_SENT_FILE_PATHS_BY_SESSION` 及其伴生的请求标记表）的键语义、判定顺序与生命周期。
- `resolve_delivery_candidates`（交付候选集 = 本回合产物登记 − 推送回执）的排除规则。
- TurnFinalizerRail 收尾直发经上述函数获得候选集的间接契约（rail 自身不实现第二套去重）。
- 已投递文件被改名 / 移动后的识别与按新路径补发。

### 本规约不管什么

- 推送通道本身（PushRegistry / OBS / file_transfer，见各自模块文档）。
- 云端 relay 侧的帧队列与终态聚合（平台责任，仓外）。
- 执行契约（`execution_contract`）的记账语义（skill_turbo 域 [[S_14]]）。

## 不变量

1. **去重键 = 文件身份键组，不是路径字符串**：注册、查询、版本比对统一经 `_file_keys(path)` 返回的身份键组——`rp:{realpath}`（realpath 别名键，不随 inode 漂移）+ `dev:{st_dev}:{st_ino}`（stat 可得时追加）；**任一键命中即视为同一已登记文件**。inode 单键不设防两类场景：原子替换式改写（写临时文件后 `os.replace`，inode 变化）会漏判双发；inode 复用会误吞新交付物——realpath 键补前者，闸的存活校验补后者（不变量 2）。同一物理文件经不同挂载别名（如沙箱内 `/home/service/...` 与宿主 `/data/chats/...`）访问时必须归一；纯字面 abspath 键会让两条投递通道互不可见（[[B_21]] 根因一）。
2. **同请求至多投递一次（身份粒度）**：首次成功投递时以发送时的请求 id 打伴生标记；同请求内的任何后续发送/直发尝试，只要身份命中即跳过，**与文件内容是否被改写无关**（含替换式改写）。请求 id 取可信路由，三级来源：调用方显式传参（`route.request_id`）→ 请求级 ContextVar（`send_file_request_context`）→ 会话态路由镜像（原生交互模式下回合任务读不到 ContextVar，同 `_registry_session_id` 既有事实）；仅 inode 键命中（别名访问）时，须与该 inode 键**配对登记**的原大小写 realpath 路径仍在盘上——登记时按键留存原路径（`_SENT_FILE_KEY_ORIGIN_PATHS_BY_SESSION`），不得由小写化键反推（大小写敏感文件系统上小写串恒不存在，[[B_21]] 第二轮 CR-2）；别名共存则命中，配对登记路径已删除视为 inode 复用，放行新交付物。存活校验不得取本请求其它登记路径的存活状态代替——多文件同请求下会把 inode 复用的新交付物误判成已投递。回合收尾直发（TurnFinalizerRail）与模型显式发送发生在同一请求生命周期内（适配层在流结束后的 finally 才重置请求上下文），该闸直接封死"首推后系统改写（marker/水印）→ 收尾判为改版重发"的重复投递（[[B_21]] 根因二）。
3. **跨请求按版本与目标放行**：不同请求间的重发先按文件版本比对——`(size, mtime_ns, sha256)` 三元组相等视为同版本（跳过，返回下载链接提示）；版本变化视为"改版后可以重发"（设计意图：内容真实重生成场景）。同版本跳过还需目标维度覆盖：本次显式 `target_channels` 非空时，须全部出现在该文件已投递目标中（按身份键累计，`_SENT_FILE_DELIVERY_TARGETS_BY_SESSION`），缺一即放行——同文件发往新目标必须可达，新目标端收不到文件比已投递端多收一份更不可接受（[[B_21]] 第二轮 CR-3）；未显式指定目标（默认全渠道路由）不参与比对，维持既有跳过行为。版本比对取自投递回执记录（`capture_delivery` 的 `_file_record`），比对双方按身份键匹配，禁止整 dict 相等比较（路径别名会让同文件的两个记录永远不等）。
4. **候选集与工具去重同源**：TurnFinalizerRail 的候选集经 `resolve_delivery_candidates` 计算，与 `SendFileToolkit.send_file` 的 `_partition_sent_files` 消费同一注册表与同一套判定；禁止在 rail 侧另建第二套去重（单一真相源）。
5. **`force=True` 是唯一旁路**：显式 force 重发跳过全部去重（用户/模型明确要求重发场景），其余路径不得绕过不变量 2/3。
6. **注册表生命周期随会话**：`clear_sent_files_for_session` 必须同时清理主表与请求标记表；登记对象"更换"（对象身份不同）即本次新投递（`_deliver_directly` 的 sent 判定语义不变）。

7. **已投递文件改名后按新路径推送**：用户的文件卡片绑定发送时的路径，原路径消失后旧卡片打不开属于预期，由客户端提示；这里只保证改名后的文件照常推送。
   - **为什么不能只靠产物登记**：flash / code 的产物检测按命令输出提取路径并以 mtime 过滤，`mv` 不更新 mtime，天然看不到改名。
   - **只在回合收尾查一次**：`find_moved_deliveries` 逐个核对已投递文件，原路径仍在的不补发；不在每次工具调用后核对，也不介入产物 hook。
   - **收尾时记下仍在原路径的文件的当前版本**（`_SENT_FILE_LAST_VERSIONS_BY_SESSION`）：`send_file_to_user` 本身会触发产物 hook，文件可能在投递之后才被打标记（见 [[B_21]]），只比回执会漏掉此后的改名。重新投递时作废，回执本身不改写（不变量 3 的版本比对仍以投递时为准）。
   - **匹配口径**：size、mtime_ns、sha256 三者都与最后已知版本一致才算同一份文件。不使用 inode：删除后新建会复用 inode。空文件内容都相同，不匹配。同内容的投递文件仍在原处时不补发。
   - **查找范围**：文件原所在目录（目录已改名则取上一级）及其子目录，加上当前请求的工作区（路由 metadata 的 `project_dir`，会话态路由优先于 ContextVar：执行回合的任务可跨请求存活，其 ContextVar 可能停留在旧请求）；跳过隐藏目录、依赖 / 缓存目录和符号链接，上限 `MAX_SCAN_FILES`，因上限提前结束时记 warning。未找到不记状态，下次收尾重新查找。
   - **不经核对模型选择**：改名文件不进入模型的候选清单，收尾直发；只有这一类时 `delivery_source=relocated`。仍经 `resolve_delivery_candidates` 排除（不变量 4），模型已自行重发的不会重复。
   - 失败 / 中断 / 取消的回合不补发，由后续正常收尾的回合补上；契约回合不补发（同不变量 4 的既有口径）。

## 判定顺序（`_partition_sent_files` / `resolve_delivery_candidates` 共同语义）

```
key = 文件身份(path)
previous = 注册表[key]
previous 不存在            → 新投递
同请求标记命中             → 跳过（同请求身份至多一次）
receipt 缺失（无法验版本）  → 跳过（保守去重，沿用历史行为）
版本三元组相等且目标已覆盖  → 跳过（同版本已推送）
否则                       → 新投递（改版后可以重发 / 发往新目标）
```

## 边界 case

- 首推路径 A（沙箱别名）+ 收尾候选路径 B（宿主别名）+ 首推后文件被系统改写：身份键组命中 → 同请求闸命中 → 不直发（BUG20261212438033 场景）。
- **替换式改写**（写临时文件后 `os.replace` 覆盖同路径，inode 变化）：realpath 别名键不变 → 同请求闸仍命中（单靠 inode 键会漏判双发，[[B_21]] 检视修复）。
- **inode 复用·同路径重建**（删除已投递文件后同路径新建，复用 inode）：realpath 键命中 → 同请求闸仍命中（同请求同路径至多投递一次的语义不变）。
- **inode 复用·异路径新文件**（登记路径已删除，新路径文件复用 inode）：仅 inode 键命中且配对登记的原大小写路径已不在盘上 → 闸不命中，新交付物放行，不被静默吞掉（[[B_21]] 检视修复）。
- **大写路径 + 别名访问 + 同请求改写**：登记路径含大写字母时存活校验取原大小写登记路径（非小写化键反推）→ 命中 → 不直发；小写串在大小写敏感 FS 上恒不存在会把该场景退回双发（[[B_21]] 第二轮 CR-2）。
- **inode 复用·多文件同请求**：A、B 同请求投递后 A 删除、C 复用 A 的 inode → 只查 A 的配对登记路径（已删）→ 放行 C；不得因 B 仍在盘而误拦（[[B_21]] 第二轮 CR-2 / AIReview R2-001）。
- **跨请求同版本 + 新 target_channels**：web 已投后同版本显式发 feishu → 目标未覆盖 → 放行投递；目标已覆盖 → 跳过；目标按身份键累计并集（[[B_21]] 第二轮 CR-3）。
- 跨回合用户要求"再发一次"（同版本）：身份命中 + 版本三元组相等 → 跳过 + 下载链接提示（与既有良性跳过文案一致）。
- 跨回合文件真实重生成（同路径新内容，无论原地写还是替换式写）：身份命中 + 版本变化 → 放行重发。
- 文件已删除：`capture_delivery` 无法取记录 → 不进候选集（既有行为，不变）。
- stat 失败（文件此刻不存在但注册表有历史项）：身份键组只剩 realpath 键，按键比对。
- **同一回合内改写和改名先后发生**：收尾时与最后已知版本不一致，不按改名处理。改写发生在改名之后时，新文件 mtime 已更新，走产物登记与收尾核对；其余依赖提示词约束模型重新发送。
- **改名又改回原路径**：卡片恢复可用，不补发。
- **复制并保留原件**：原卡片仍可用，不算改名；是否发送副本由模型或既有候选集流程决定。
- **大小写敏感文件系统上只改文件名大小写**：`rp:` 键不区分大小写，去重会视为同一文件而跳过补发，依赖提示词。
- **进程重启后改名**：投递回执在内存中，重启前投递的文件查不到，同样依赖提示词。

## Flash 文件过渡路径

Flash 的 _FlashFileTransitionRail 在迁移期间仅复用文件登记、文件候选核对和已授权的原补发逻辑。旧收尾读取的任务集合为空，没有修改引擎，也不再对外发布任务列表或终态。文件发送结果仅作为适配器只读汇总的附属信息。真实交付 Rail 入表时移除过渡实例和旧后处理，不能双重发送。公共 TurnFinalizerRail 的其他调用方不变。
