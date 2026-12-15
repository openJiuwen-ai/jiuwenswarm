---
id: B_20261128_1100_legacy-skill-graph-migration
title: 升级后导入旧版技能图谱
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/version_source.py
  - jiuwenswarm/common/legacy_graph_migration.py
  - tests/unit_tests/symphony/test_runtime_contract_integration.py
designs: []
design_note: 恢复技能图谱的升级兼容，由现有 Core 发布流程维护新版图谱。
---

# 升级后导入旧版技能图谱

## 现象与根因

`de8b221aa` 和 `5600f8673` 引入统一 Runtime 后，默认图谱从工作区的 `symphony/graph` 改存 `symphony/runtime/graph`。旧版已发布的 `current.json` 和版本工件仍可由 Core 的 `GraphArtifactStore` 解析。直接复制到新目录时，Runtime 会拒绝已含工件、但尚未绑定技能集合的目录。

## 修复决策

工作区启动时由配置层导入图谱，并独立保存模板合并后的配置和新 `config_version`。应用版本优先排序，同发布版本再比较构建日期，带日期的构建排在无日期的版本戳之后。没有版本记录的配置须匹配旧 Symphony 配置结构。迁移同时限定旧图 `1.0`、旧来源快照 `JiuwenSwarm-symphony-graph-source-v2` 和目标 `symphony.runtime.v1`。后续存储格式迁移应声明各自的源格式和目标格式。读写中断时随配置保存单独的待重试记录，下次启动继续导入。若 Core API 缺失或集合与存储配置不兼容，则记录告警并结束本次升级的导入。图谱读取、状态查询和普通构建均沿用 Core 的既有入口。

迁移覆盖默认旧目录、自定义旧图目录和手动搬入 Runtime 的旧图。后者先移动到 Runtime 根目录旁的备份，重试可继续从备份导入。重新复制时为先前的备份保留唯一名称。图谱迁移锁被占用时延至下次启动。编排关闭时仍可保存旧图，保留原开关。单技能集合绑定由 Core 的 `RuntimeStorage` 完成，图谱由 Core 的 `GraphArtifactStore` 有条件激活，已有发布版本优先。并发发布竞争中已暂存但未激活的版本留在 Core 存储中。导入保留原始节点、边和来源快照，新鲜度继续由 Core 判断。

## 回归证据

修复前用已锁定的 Core `31171fb02` 复现默认目录、自定义目录和手动复制三种场景，对应回归用例均失败。首次修复的前端布局与轮询测试 6 项通过。升级入口调整后，Symphony 和启动配置相关扩展回归 688 项通过。补充编排关闭场景后，图谱、配置与版本定向回归 256 项通过。回归覆盖首次安装、同版本启动、降级、未知版本、同版本号的新构建、未知源或目标格式、导入中断重试和新版图优先。使用临时工作区和旧格式样例验证，桌面安装包原地升级仍待联调。产品中英文文档已同步升级行为。

回合 `releases/0.2.10` 时改用该分支的 `get_agent_workspace_dir()`。以基线 `24633ead1` 和锁定的 Core `76b5a0a6` 在 macOS arm64、Python 3.12 上重跑 Symphony、图谱 Web 路由、配置、工作区初始化及版本判断回归，689 项通过。

补提 `develop` 时使用 `get_symphony_dir()` 并保留该分支的启动配置流程。以基线 `8ee15e7e4` 和锁定的 Core `61421984`、Gateway `e4eb71be` 在 macOS arm64、Python 3.12 上重跑上述范围及启动配置快照和数据布局回归，703 项通过，2 项 Windows 目录联接用例跳过。

## 0.2.11 工作区迁入 profile 后的已绑定图谱（#8176）

0.2.10 已由 Core 发布的图谱随个人工作区迁入 `profile/agent/workspace`，`runtime.json` 仍记录旧默认技能目录。Core 按集合身份逐字段校验，即使新旧路径经兼容链接指向同一目录，全量构建也会在发布前失败。

启动迁移仅对当前个人工作区的单个默认技能源修复已知 v1 绑定。新旧目录须同时存在且指向同一文件系统对象，绑定须与旧身份完整匹配。持有 Core 的 `.runtime.lock` 后重读绑定并原子替换。同版本重启也可修复，配置版本门禁继续控制旧格式图谱导入。未获取到锁时下次启动重试。历史图谱目录及发布指针由 Core 继续管理。

在 macOS、Python 3.12 与发布分支锁定的 Core `c25cffa47` 上，验证升级、同版本补修、锁占用后重试、重复启动、异集合及未知布局。另用 0.2.10 构建一份单技能图谱，执行 0.2.11 工作区和配置迁移，在 Chrome 技能图谱面板点击全量构建。页面经测试桥接调用实际 SkillManager 和后台构建服务，使用离线模型替身。页面显示构建完成 100%，新旧版本均可读取。Windows Junction 用例随 Windows 环境运行。

### develop 回归与损坏绑定重试（!12430）

在 macOS、Python 3.12 和 develop 锁定的 Core `906bf9ec5` 上，提交 `5438f39b6` 遇到截断的 JSON 或非法 UTF-8 时，会把绑定解码失败归入存储不兼容，导致首次升级未记录导入来源，或再次启动时清除已有的重试记录。跳过首次解析也无法通过 Core 发布前的绑定校验。

将这两类解码错误归入可重试的迁移失败。绑定损坏期间保留原文件、旧图谱和待导入目录，不发布图谱。有效绑定恢复后，下次启动继续校验并完成导入。两种输入的回归用例在修复前均失败，修复后均通过，覆盖首次升级、同版本重试、恢复后导入及重复启动。

### 同版本启动时的路径解析异常

当活动配置和绑定文件可读、工作区根路径因循环链接无法解析时，旧目录的解析异常会中断配置同步。将旧路径解析纳入探测时的异常处理，无法确认目录身份时直接跳过补修。旧布局在读取绑定之前退出，探测和修复共用同一个默认技能相对路径。

新增回归分别验证路径解析失败时其余配置仍同步且绑定内容不变，以及旧布局不访问图谱存储。两条用例在修复前均失败，修复后均通过。
