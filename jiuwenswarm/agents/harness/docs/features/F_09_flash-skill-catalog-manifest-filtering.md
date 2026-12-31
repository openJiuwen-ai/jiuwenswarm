# 技能清单 manifest 过滤修复与降级白名单

## 元信息

| 项 | 值 |
|---|---|
| 日期 | 2026-12-31 |
| 范围 | FlashSkillRail 740 技能清单构成契约（合并过滤 / 预算 / 白名单 / 可观测性），adapter 装配传参，config 模板 |
| 关联 spec | 无（S_32 已随当日回退移除；完整设计见本文与 git 历史） |
| 提交 | `efdafd638` fix(flash): 技能清单改用 manifest 全量名集过滤 |

## 背景：一次验证环境暴露的真实缺陷

新版系统提示词 A/B 验证（1113 仓，NewPromptOverrideRail 终态替换）跑 WorkspaceBench case90 时，dump 出的实际生效 prompt 技能清单出现异常：**50 条 = 30 条 manifest 常开（YAML 序）+ 20 条杂牌（12306 / BaoStock / airbnb 等 manifest 明确禁用的技能）**，尾注「以下仅展示前 50 条，其余 351 个未列出」。

证据链：清单总数 401 = 30 常开 + 371 回流（425 manifest 条目 − 24 执行禁用后经 fallback 进入 401，再减 30 重叠）。前 30 条顺序与 manifest YAML 声明序逐项一致、FlashSkillRail 每会话首调 ~520ms（= 解析 230KB manifest）——排除「manifest 未找到走纯 fallback」路径，锁定合并路径。

根因：`flash_skill_rail.py` 合并本地技能时过滤集合误用**启用名集合**（30 个名字）——manifest 里 `default_enabled: false` 的技能盘上存在、不在 30 名单里，全部被当成「manifest 未覆盖的私有技能」回流，被当「已启用」展示。docstring 写的设计意图（评审 #3：兜住 manifest 未覆盖的私有技能）本身没错，实现用错了集合。同一写法在旧基线即存在，非迁移回归。

连带发现：上游所有故障点全部静默——manifest 找不到零日志（`_manifest_missing` 直接置位）、adapter `skills_dirs` 解析异常被裸 `except` 吞成 `[]`、截断只写进提示词尾注不进日志。三类叠加造成「技能突然全都不工作，但没有任何报错」不可归因。

## 决策

### 1. 合并过滤改 manifest 全量名集

`_parse_manifest` 一次解析返回（启用条目, 全量名集）双产物，`_load_enabled_skills` 留兼容包装；缓存升级为 `(mtime, size)` 键存双产物。禁用项与 meta 非法条目的名字都计入「已覆盖」——只有 manifest 完全未收录的本地私有技能才合并（设计本意恢复，非新规则）。

### 2. 预算只切私有补充，启用集永不截断

`budget = max(0, catalog_max_entries − len(启用集))`。理由：启用集是部署侧**主动挑选**的常驻集，静默切它是最坏结果（video-generator 排位 60 被切的真实事故场景）；私有技能是无上限变量，切它 + 留日志是安全的。`_render_catalog` 加 `precut` 参数使渲染层对 manifest 路径不再二次切片——否则启用集自身超上限时「永不截断」会被渲染层那刀切回去。

**拒绝的方案**：全局截断 + 切到常开时 ERROR——仍会切常开，只是喊一声；预算语义下常开根本不该进刀口。

### 3. 降级白名单 `flash.skill_catalog.fallback_skills`

manifest 缺失/解析失败时清单只展示白名单内的已加载技能（配置序 = 优先级）。模板默认带 5 个产品核心地板：docx-craft / xlsx-craft / pptx-craft / deepresearch / video-generator。

**拒绝的方案**（都评估过）：
- **调大上限碰运气**：fallback 顺序由扫描路径决定（实证 dump 的 31–50 位非任何字母序），425 条里 video-generator 落位不可控——调到 100 够不着，等于拿更大的错误列表碰运气。
- **白名单镜像 30 个常开**：与 manifest 启用集互为手工副本，relay 每次翻牌都欠一次同步，漂移面最大——地板语义改为「产品核心能力面」（数月不动），数量级缩小。
- **打开 search_skill 作为兜底**：掩盖清单本身的缺陷（「常开不全」变成「模型自己去搜」，成本噪声上升且模型未必搜）；rail 700 段已按 search_skill 可见性自适应（NO_SEARCH 变体不会把模型引向不存在的工具），无「提示词指向死路」问题。按需发现是独立产品决策，另案评估。

### 4. 可观测性五处

manifest 缺失 ERROR（含候选路径，`_manifest_missing` 保证每 rail 一次）；解析失败 ERROR + once 标记 + 恢复复位（None 不进缓存每轮重试，不加标记会逐轮刷屏）；私有截断 WARNING（含前 10 隐藏名）；fallback 全局截断在 search_skill 不可见时升 ERROR——清单是唯一发现入口，被截技能对模型彻底不可达，属硬故障；adapter 吞异常改 `exc_info` 留痕。

once 标记按路径独立（私有截断 / fallback 截断 / 解析失败三个标记），检视发现共用标记时「先补充截断、后 manifest 损坏」序列里第二类日志会被吞。

### 5. 上限 50 → 100，模板同步

代码默认与 `resources/config.yaml` 模板显式值两处同步改——**模板值会覆盖代码默认，只改代码不生效**（检视时发现的实改不生效陷阱）。

## 已知边界

`_manifest_missing` 粘性：启动时 manifest 未挂载 → 该 rail 实例终身降级。有了白名单地板后后果从「清单全错」降为「只剩地板 5 条」+ ERROR 留痕，接受；修法（重试定位）另案。白名单与 relay `default_enabled` 的同步是手工契约，已固化进 S_32 修改检查单。

## 测试

单测 +15：禁用回流回归、预算保护常开、启用超限全展示、白名单三态（配置序/未加载跳过/空=旧行为）、截断日志分级（search 关 ERROR / 开 WARNING）、解析失败 once+复位、截断标记独立、缓存失效、adapter 配置透传与异常留痕、模板地板守卫。真实 manifest（230KB / 425 条）端到端冒烟：修复前 50 条（30+20 污染）/ 修复后 30 条干净常开；降级冒烟：425 技能全在盘 + manifest 失明 → 5 条地板 + ERROR。

## 云端修正（2026-12-31 当日二次修正）

上述方案落地后用户指出前提错误：**云端没有 relay 仓**——不挂 `office-claw-skills` 目录，技能直接从部署加载（约 50 个），**环境里根本不存在 manifest.yaml**。「manifest 正常路径」在云端不存在，降级路径才是云端的日常路径。据此三处修正：

- **模板 `fallback_skills` 默认回退为空**：5 技能地板会把云端清单从「全部已加载技能（约 50 条）」塌缩成 5 条，属回归。白名单机制保留、改为按部署选配——只适用于「预期有 manifest、把失明当故障」的环境。曾有「兜底放 30 个常开」的想法因漂移面被拒，实际正确答案是：**无 manifest 的部署，全部已加载技能就是清单的正确形态**。
- **manifest 缺失日志分级**：配置了 `manifest_path` 却找不到（或候选为空）= ERROR 硬故障；未配置且环境本无 manifest = WARNING 常态留痕——云端每会话刷 ERROR 属误报。
- **上限 50→100 正是云端的实际修复**：云端清单 = 已加载技能按扫描序，video-generator 排位约 60，旧上限 50 切掉它、新上限 100 覆盖它。此前「调到 100 够不着（387 位）」的判断只对挂全量 425 技能的本地环境成立，云端技能集只有约 50 个。

长期建议（部署侧，非代码）：云端发布管线随技能目录一并下发 manifest.yaml，即可自动切到正常路径获得策展与合并过滤的全部收益。

## 上线验证判据

- **有 manifest 的环境**（本地/tip）：dump = manifest 启用数（30）按 YAML 序、video-generator 在列、无尾注。
- **云端（无 manifest）**：dump = 全部已加载技能（约 50 条，≤ 100 上限）、video-generator 可见、日志一条 WARNING 留痕而非 ERROR；只有已加载技能超过 100 才会出现「未列出」尾注。
- 配置了 manifest_path 的环境若清单回落到全量技能 → 必有 ERROR 日志指路。


## 回退记录（2026-12-31 当日三次修正：最小云端修复）

完整方案（全量名集过滤 / 预算语义 / 白名单 / once 可观测性，提交 `efdafd638` + 云端适配 `766ecc856`，112 单测）当日回退，**只保留最小改动**：

- `flash_skill_rail.py`：`_DEFAULT_MAX_ENTRIES` 50 → 100
- `resources/config.yaml`：`flash.skill_catalog.catalog_max_entries` 50 → 100
- `interface_flash.py`：保留 skills_dirs 吞异常的 exc_info 留痕一行（纯日志）；fallback_skills 透传随回退移除

**回退原因**：用户决策——云端先最小化热修，PC/relay 端（有 manifest 的环境）另开专项提交修复。回退后效果：云端（约 70 个技能、无 manifest、清单=全部已加载技能）上限 100 全覆盖、video-generator（排位 ~60）可见；本地/relay 维持旧合并逻辑（371 条禁用回流为**已知未修缺陷**，待专项）。

**PC 端重落指引**：完整实现与 +15 单测保存在提交历史 `efdafd638`（全量名集过滤 + 预算 + 白名单 + 日志）与 `766ecc856`（云端适配：白名单默认空 + 缺失分级 WARNING/ERROR），可直接 cherry-pick 后按本文「云端修正」节核对白名单默认值与日志分级，再补 S_32 归档。

**遗留悬崖**：云端技能数逼近 100 时 v 开头技能会再次被切——长期解法是发布管线随技能目录下发 manifest.yaml，切到策展路径。
