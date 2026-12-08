---
id: F_20261128_1507_linux-kylin-deb-packaging
title: Linux（麒麟 V10 arm64）Electron 壳分支与 deb 打包链路
type: F
author: joker320
author_email: 1289657568@qq.com
modules:
- jiuwenswarm/channels/desktop/electron
- scripts
- scripts/linux
- docs/zh
files:
- jiuwenswarm/channels/desktop/electron/main.cjs
- jiuwenswarm/channels/web/frontend/public/logo.png
- scripts/build-linux-deb.sh
- scripts/build-runtimes.sh
- scripts/jiuwenswarm.spec
- scripts/jiuwenswarm_exe_entry.py
- scripts/verify_gateway_extensions_bundle.py
- scripts/linux/README.md
- scripts/linux/install-python313.sh
- scripts/linux/requirements-python-runtime.txt
- docs/zh/desktop-electron-packaging.md
- tests/unit_tests/test_desktop_electron_contract.py
- .gitignore
designs: []
design_note: 依据仓外内部打包迁移评估落地；该评估含受限环境与客户定制信息，不入库、不在本文引用其名称或章节号，故本特性无独立仓内 D 编号。
---

# Linux（麒麟 V10 arm64）Electron 壳分支与 deb 打包链路实施归档

## 关联依据

- 日期：2026-11-28（Asia/Singapore）。
- 目标：让上游 Electron 壳获得 Linux 平台分支，并新增一条麒麟 V10 arm64 可双击安装的
  deb 打包链路，与既有 Windows/macOS 链路并列。
- 契约：桌面运行时行为落在 `docs/zh/desktop-electron-packaging.md` 的「Linux（麒麟）平台分支」
  与「Linux（麒麟）deb 打包」两节；打包脚本单一来源约束由
  `tests/unit_tests/test_desktop_electron_contract.py` 钉住。
- 平台红线：mac/win 路径零改动，所有 Linux 行为收敛在 `process.platform === 'linux'`
  分支与独立的 `build-linux-deb.sh` / `scripts/linux/` 内。

## 实际实现与开发决策

分两块落地，每块可独立 cherry-pick：

**A 块（壳的 Linux 分支，`main.cjs`）**——把受限 Linux 桌面（麒麟 V10 arm64）实机验证过的
行为在**上游壳内**重新实现，不引入任何自研壳：

- Chromium 开关：`--disable-gpu` + `disableHardwareAcceleration()`、`--disable-dev-shm-usage`、
  `--no-zygote`，并把 `TMPDIR` 落进用户数据目录。**仅打包态生效**（`app.isPackaged`，
  dev 复现目标环境用 `JW_LINUX_DESKTOP_SWITCHES=1`，检视 NT-11864-002：这些是麒麟
  目标环境结论，普通发行版 Linux dev 不该被连坐；麒麟装机行为不变）。两条禁令写进
  注释与契约测试：`--no-sandbox` 只能由启动器命令行传（沙箱初始化早于 `appendSwitch`）；
  `--disable-gpu` 之后禁止再配 `--disable-software-rasterizer`（否则无渲染后端）。
- `resolveIconPath` 在 linux 取 `logo.png`（退回 `logo.svg`），X11 托盘不认 ico/icns；
  新增 `public/logo.png`（由 `logo.svg` 渲染，非客户 logo）。
- 托盘与关窗：叉号固定收托盘；托盘唤回防闪屏（零透明 show → 双 RAF 出帧 → 恢复不透明，
  250ms 兜底，「已可见且未最小化只 focus」守卫）；`before-quit` 置 `quitRequested` 放行真退出。
- 孤儿进程收割 `sweepLinuxServiceOrphans`：POSIX 进程组信号之外，按 `/proc` 进程树 +
  命令行特征两路清扫；特征路要求 `/proc/<pid>/environ` 含本次启动的 `recoverySessionId`
  认主，避免误杀同特征的 Python 桌面 / dev 实例。**作用域两级**（检视 CR-11864-R2-001
  修复）：默认只收 child 自己的家族——特征路收窄到该服务自身的命令行标记
  （`child.serviceFlag`，`spawnService` 注入，与 `serviceCommand` 共享
  `PACKAGED_SERVICE_FLAGS` 单一来源），`terminateService` 的 finally 兜底走此路径，
  单服务终止（`restartBackendServices` 只停 gateway/agent、doctor 超时、服务异常退出
  清理）不再连带杀掉 web/recovery 等无自愈路径的兄弟服务；整族按 session 收割
  （`sessionWide=true`）仅保留在 `stopServices`/`forceStopServices` 整机停机路径。
- 单实例锁失败在 linux 硬退出 `process.exit(0)`（`app.quit()` 异步，第二实例会整套启动并占端口组）。
- Linux 托盘只有 `click`（无 double-click），单击唤回。

**B 块（deb 打包链路，`build-linux-deb.sh` + `scripts/linux/` + 共享模块扩展）**：

- `build-runtimes.sh` 增 `resolve_node_platform`（Darwin→darwin / Linux→linux），
  `resolve_node_arch` 补 `arm64|aarch64→arm64`、`x86_64→x64`，下载 URL 用平台名拼接。
  Node 解析/绑定仍是单一来源，deb 脚本 source 它、禁止复制实现（契约测试钉住）。
- `jiuwenswarm_exe_entry.py` 增 linux 分支，与 Windows 同约定在
  `<exe 目录>/runtime/node-runtime/bin` 找内置 Node 并前置 PATH。
- `scripts/linux/`：`requirements-python-runtime.txt`（内置 Python 运行时依赖，只留通用包）、
  `install-python313.sh`（构建机源码编译 3.13 到 /usr/local，`--enable-shared` 配合 libpython 捆绑）、
  `README.md`（构建机前置、vendor 三运行时约定、开关、验收）。

**C 块（麒麟 V10 SP1 aarch64 真机验证修复轮，2026-12-05 续写）**——真机全流程跑通
`build-linux-deb.sh`（exit 0，产出 `jiuwenswarm_<version>_arm64.deb`）过程中修复的确定性问题，
每项均有实机复现与验证。修复细节以各提交 body 为唯一权威来源，此处只留结论与索引：

| 修复 | 一句话结论 | 提交 |
|---|---|---|
| 打包链路阻断项 | 幻影脚本调用、electron postinstall 兜底、verifier 剔 CUA、npm 全局 prefix 前置 PATH、SIGPIPE 假失败、Key paths 转义、vendor arm64 命名等九项 | c81c841db |
| 主二进制重命名 | `app.isPackaged` 以 basename ≠ "electron" 判定打包态，保持原名壳拒绝启动；staged 重命名 WorkSwarm | e0b3cc8b3 |
| rea_setup 冻结缺失 | PEP 420 命名空间包懒导入对 PyInstaller 不可见 → hiddenimport + verifier 构建期校验 | 85eb578b8 |
| Wayland 图标别名 | 合成器按 app_id 匹配 `<app_id>.desktop` 取图标 → NoDisplay 别名入口 | 2b68ab1de |
| 显示缩放 | 麒麟缩放做在 X11 层（Xft.dpi），原生 Wayland ozone 按 1 倍渲染过小 → 强制 `--ozone-platform=x11` | 3a5319465 |
| bash 工具冻结态假成功 | 守护以 sys.executable 重入冻结体、helper 不落盘 → 每条命令静默 exit 0；同根因覆盖守护 / exec_cli `-c` / code_graph / personal_context 四类重入 → 剥无操作开关 + `-c` 模拟 + 未识别形态 stderr 留痕 + spec 落盘 helper | 9781202dc、70ca80ceb |

**C 块与上游 !11561 的撞车裁决**（合并 `upstream/develop` 488 提交时）：上游 `383600e82`
用早期分发 `_dispatch_core_posix_command()`（严格校验 `-I -S` 与 `_MEIPASS` 路径，失败写启动
诊断）修了同一个守护假成功问题。裁决为两套并存、职责互补：

- 守护形态由上游早期分发处理（更严格、有错误留痕）；本分支的剥开关/`-c` 模拟/兜底留痕
  覆盖其余重入形态（exec_cli、code_graph、personal_context）。
- spec 去重：`_posix_command.py` 只保留上游 POSIX-guarded 收集（带构建期校验）；本分支保留
  personal_context 两个跨平台 helper 的收集，并补同款构建期校验（防上游包结构调整后静默退化）。
- `_run_inline_code` 的 SystemExit 改为原样上抛（不再显式捕获）：与真实 `python -c` 退出语义
  一致（int 保值、None 为 0、str 打印后为 1），同时满足上游入口契约（exe_entry 不得引用
  SystemExit 名，`test_exe_startup_error_reporting` 钉住 import 期安全）。
- `JW_START_NEW_SESSION=0` 从无条件改为仅麒麟生效（1d8375560）：合并后守护在冻结态已可用，
  关闭理由从"命令假成功"变为"每条 shell 命令多一次后端 bootloader 冷启动，麒麟 ARM 上开销
  不可接受"。**该性能判断后被 D 块真机实测证伪，条件式已整体删除**（见下）。

**D 块（合并后真机复验与守护语义回归，2026-12-07 续写）**——上游合并带进的两个冻结缺口在
beta8 真机构建中暴露并修复（e21d71a3c）：cffi `_shimmed_dist_utils`（8 处函数级
`from distutils` 懒导入）撞上上游 distutils 排除令 PyInstaller 分析必崩 → 排除出图（仅
编译期路径引用，冻结态为死代码）；speech extension（上游 video-duplex 重构新增）按路径加载
懒导入 `speech_handlers` → hiddenimport，且契约测试升级为**自动扫描全部 extension.py 的
gateway 引用并强制入 spec**（带退化守卫），以后上游新增 handler 先在测试报错而不是烧一轮
构建。修复后 beta8 在麒麟 V10 SP1 aarch64 双击安装验收通过，bash 工具正常。

真机只读探针（beta8 装机）同时推翻了麒麟条件式的保留依据：

- **检测事实**：`/etc/kylin-release` 在桌面版 V10 SP1（2503）上**不存在**，条件式全靠
  os-release 含 kylin 命中兜底；`uname -r`（5.10.97-34-9000c）无 `.ky10.`，第三标记加固
  方案不成立。后端进程 `/proc/<pid>/environ` 确认 `JW_START_NEW_SESSION=0` 在位，即该轮
  验收走的是直执路径。
- **开销实测**：守护形态 `[exe, -I, -S, _posix_command.py, ...]` 在装机冻结二进制上端到端
  探针通过（exit 0，0.16~0.2s/次，页缓存热；`-c` 代理同量级）。onedir 无解压、入口早期
  分发不引导整个 app，首跑冷缓存估 ≤1s——"麒麟 ARM 开销不可接受"被证伪。
- **决策**：删除 kylin 条件式（e11d7f462），守护在全部 Linux 恢复默认开启，换回取消/超时
  进程组整树杀语义；契约测试转负向钉桩（launch.sh 可执行行不得再出现该开关或 kylin 检测，
  重新引入须先实测开销并评估整树杀损失）。JW 语义演变全程：坏了关掉（9781202dc 无条件）→
  上游修好分发、理由转性能取舍（1d8375560 仅麒麟）→ 实测证伪性能顾虑 → 删除回归守护
  （e11d7f462）。
- **上游观察（本仓不动作）**：core `_posix_command.py` 用 `os.execv`，不查 PATH，
  `wrap_posix_command` 若传裸命令名会失败；真实 bash 工具走 `/bin/sh -c` 绝对路径无实际
  风险，该语义契约在 core 侧，本仓钉不了，仅记录。

**E 块（第二轮检视修复，CR-11864-R2，2026-12-07）**——PR 机器检视 1 条 Must Fix +
4 条 Nice to Have，全部采纳修复：

- **CR-11864-R2-001（HIGH，必改）**：`recoverySessionId` 注入全部五类服务，旧
  `sweepLinuxServiceOrphans` 特征路只按该 session 整族匹配、无祖先/作用域校验，而
  `terminateService`（单服务 API）的 finally 挂了它——三条真实路径会误杀兄弟服务：
  ①服务异常退出清理级联；②`restartBackendServices` 只停 gateway/agent，web/recovery
  被连带杀掉且无自愈路径；③doctor 超时清理杀掉全部正在启动的后端。修复：特征路默认
  收窄到 child 自身命令行标记（`PACKAGED_SERVICE_FLAGS` 单一来源 + `child.serviceFlag`），
  整族 sessionWide 收割仅留 `stopServices`/`forceStopServices` 停机路径；doctor 句柄不带
  标记，超时清理限于自身进程树。新增守护测试
  `test_linux_orphan_sweep_never_targets_sibling_services`。**对已实机验收行为无影响**：
  停机路径收割覆盖面是旧行为超集（per-child 家族收割 + 最终整族兜底），"取消 sleep 60
  零孤儿"结论不变；行为差异只出现在原本就是 bug 的三条误杀路径。
- **NT-11864-001**：`install-python313.sh` 在 `mktemp -d` 全新目录里做 `[ ! -f "$TARBALL" ]`
  断点续传判断恒真（死代码）→ 删除，改为支持 `PYTHON_SRC_TARBALL` 指向本地 tarball
  （离线重建复用），未设时照旧下载，默认路径等价。
- **NT-11864-002**：linux Chromium 开关块（`--disable-gpu` 等）加 `app.isPackaged` 门控 +
  `JW_LINUX_DESKTOP_SWITCHES=1` dev 逃生口；TMPDIR 重定向随块门控（dev 不需要）。麒麟
  打包态 `isPackaged=true`，装机行为逐字节不变；普通发行版 Linux dev 恢复默认渲染。
- **NT-11864-003**：路线 A 自包含化 `PY_BASE` 不再单独探测 `python3.13`，复用已解析且
  通过 ≥3.13 版本校验的 `PY_BIN`（`command -v "$PY_BIN"`）；麒麟构建机（/usr/local/bin/
  python3.13）解析结果不变，只有 python3(≥3.13) 的构建机不再落到不存在的路径。
- **NT-11864-004**：postrm 桌面入口清理从只遍历 `/home/*` 改为 `getent passwd` 枚举全部
  真实 HOME（覆盖自定义 HOME 与 root 图形会话），缺 getent 时 `/home/*` 兜底；生成体
  已过 `sh -n`。postinst 布点仍按图形会话用户解析，清理范围自此为布点范围超集。

同轮处置 CI 全量 UT（33302 例）唯一失败与静态检查两条未解决项（均为本分支引入）：

- **CI 失败 `test_plugin_only_modules_belong_to_the_installed_external_gateway`**：
  85eb578b8 把仓内命名空间模块 `jiuwenswarm.gateway.channel_manager.web.rea_setup_handlers`
  加进 `PLUGIN_ONLY_MODULES`，未同步归属守护测试（断言清单全部以 `agent_gateway.` 开头）。
  修复为拆分清单：`PLUGIN_ONLY_MODULES`（外部 agent-gateway 发行版）/
  `LAZY_NAMESPACE_MODULES`（仓内 PEP 420 命名空间懒导入）/ `VERIFIED_MODULES`（校验
  入口 = 两者之和），两类模块的归属守护测试各自独立断言。
- **静态检查 G.VAR.03（严重，`jiuwenswarm_exe_entry.py:612`）**：`_run_inline_code`
  函数级 `import traceback` 遮蔽模块级导入 → 删除内层 import，直接用模块级。
- **静态检查 G.LOG.02（一般，`jiuwenswarm_exe_entry.py:827`）**：兜底留痕用 `print`。
  首版改 `sys.stderr.write` 复扫仍被标记（该规则对 stderr 直写一视同仁），最终改
  `logging.getLogger(__name__).error(...)`：冻结入口早于日志装配，error 级别经
  `logging.lastResort` handler 落 stderr 且为**纯消息文本**（实测与原 print 输出
  字节一致），父进程 PIPE 捕获不受影响；消息串契约不变（契约测试仍钉
  "unhandled frozen re-invocation"）。

本地验证：`node --check` main.cjs、`bash -n` 两脚本、postrm 生成体 `sh -n`、
契约 + scripts + gateway bundle 套件 128 passed / 15 skipped（含新增兄弟服务守护与
清单归属测试）。

2026-12-08 处置 PR 人工行评第三批（XinchenZzz 4 条）：3 条修复，1 条为设计权衡答复：

- **行评 207533809（P2，`-c` 重入丢失调用方 cwd）**：冻结入口模块级 chdir（服务双击
  启动的日志落盘契约）使全部重入形态（`-c`/`.py`/`-m`）的相对路径解析到应用数据目录，
  与原生解释器语义不一致。修复：`_ORIGINAL_CWD` 补模块级 `None` 默认值（原先仅在冻结
  门控块内赋值，特殊清理/恢复路径引用有 NameError 隐患）；重入分发块在 flag 剥离后、
  全部执行分支前 `os.chdir(_ORIGINAL_CWD)` 恢复启动目录，失败仅吞 OSError（`.py` 分支
  保留既有按 `_ORIGINAL_CWD` 的相对路径解析作兜底）。bash 工具守护路径
  （`-I -S _posix_command.py`）由模块级 `_dispatch_core_posix_command` execv 接管、
  不经过 chdir，不受本修复影响。
- **行评 207533832（P2，路线 A 解释器路径未与 PYTHON_BIN 统一）**：NT-11864-003 只把
  解释器二进制改为复用 PY_BIN，libpython/stdlib 仍硬编码 `/usr/local`。本次全部改由
  `"$PY_BIN" -c 'import sysconfig; ...'` 统一解析（LIBDIR / INSTSONAME / stdlib）：
  标准前缀构建机上解析结果与旧硬编码逐字节相同，非标前缀（如发行版的 `/usr/lib`）
  不再静默降级；WARN 兜底语义不变。
- **行评 207533774（P1，postinst root 直写用户桌面）**：桌面目录用户可写，root 直接
  `rm/cp/chown/chmod` 存在预置软链被跟随、root 写穿到系统文件的攻击面。修复：写入
  收敛为单条 `runuser -u "$user" -- /bin/sh -c 'rm -f "$1" && cp "$2" "$1" &&
  chmod 0755 "$1"'`（目标/源经位置参数传入防注入），降权后属主天然为目标用户、
  chown 移除；复用既有 runuser 存在性守卫（缺失即 return 0），gio 标记本就降权执行
  不受影响。
- **行评 207533789（P1，deb launcher `--no-sandbox`）**：不改码，设计权衡——内置浏览器
  场景 + 麒麟无 chrome-sandbox 提权链，beta 系列实测无沙箱路线可用；恢复 SUID 沙箱
  （chrome-sandbox 4755 + 去 `--no-sandbox`）需麒麟实机验证，列入遗留并在 PR 答复。

契约测试新增钉桩：cwd 恢复点先于 `-c` 分支、`_ORIGINAL_CWD` 模块级默认值、sysconfig
三查询、`/usr/local/lib` 硬编码清零、postinst runuser 降权写入与 chown 清零（负向）。
本地验证：`bash -n`、`py_compile`、postinst heredoc 展开生成体 `sh -n`、涉及改动文件
的 13 个套件 305 passed / 111 skipped。

## 与设计评估的偏差（关键）

1. **deb 布局改用 `electron/resources/{app,backend}`**：上游壳打包态按
   `process.resourcesPath/{app,backend}` 查找（`main.cjs` 第 225 行 `backendDir`），Linux 上
   `resourcesPath` 即 `electron/resources`。故壳与后端放进 Electron 的 `resources/` 子树，
   **不是**原评估设想的 `/opt/jiuwenswarm/{electron,app,backend}` 扁平布局。运行时仍捆在
   `backend/runtime/{node,python,pandoc}`，与冻结入口约定对齐。
2. **postinst 不再 seed 用户 config.yaml**：上游壳打包态会调
   `--desktop-prepare-runtime-workspace`，运行时首启自行按 resources 里的模板 seed 配置且
   不覆盖既有配置。原评估的 postinst 写 config 是为定制配置服务，社区版删除该步，避免升级
   覆盖用户手改配置。
3. **社区单变体 → control 不写 Replaces/Conflicts/Breaks**：原评估的双变体（stable/preview）
   与 `Replaces` 替换关系不进社区；单变体无历史包需替换。`Conflicts`/`Breaks` 仍**禁止**
   （aptdaemon 双击安装链路真机实测：Conflicts 命中即依赖解析失败且无有用报错，Breaks 触发
   dpkg #0200「不允许反配置」）。
4. **数据目录默认 `~/.jiuwenswarm`**：launch.sh 的 `JIUWENSWARM_DATA_DIR` 默认走社区目录，
   非定制目录。
5. **删除的定制项**：卸载前的 GUI 确认对话框、随包分发的密钥环境文件、定制登录页、
   旧定制包迁移清理脚本均不进社区链路（功能性描述，不复现其文件名）；麒麟安全标记
   `kysec_set` 由强制降级为 `command -v` 守卫的可选步（非麒麟构建机无此命令即跳过）。
6. **就绪信令无需改动**：核对确认上游壳的就绪判定是端口探测（`waitForTcp`/`waitForHttp`），
   非 stdout 分块正则，`launch.cjs` 只分配 CDP 端口。原评估列的「就绪信令」项因此为空改动。

## 已知遗留（本次未做）

原遗留 1（合并后真机复验）、2（麒麟关闭守护的进程树杀语义）、3（麒麟检测标记复核）已由
D 块关闭；守护模式无界面探针验收与 beta9 完整构建复验 + GUI 验收（见验证节）已关闭原
「以最终脚本的完整构建复验」项。当前遗留：
1. **`-u` 无缓冲语义未完全兑现**：Linux 下 stdout 被 PIPE 捕获时为块缓冲，`-c` 代码流式输出
   按块到达，超时被 kill 时尾部输出会丢（正常退出无损）。可在剥开关时记录 `-u` 并
   `reconfigure(line_buffering=True)`。
2. **TUI 原生二进制与 office-addin 未捆绑**：macOS 链路会用 bun 构建 `jiuwenswarm-tui` 并
   打进 .app；deb 链路本次未做（与原麒麟链路一致）。若社区需要 TUI 通道或 Office 加载项，
   需另补 linux 构建步。
3. **Python 运行时自包含的脆弱点**：路线 A 的 libpython/stdlib 已由 PY_BIN 的 sysconfig
   解析（行评 207533832），不再依赖固定 `/usr/local` 前缀；但解析出的文件缺失时脚本仅
   WARN，产物在目标机仍可能静默退回系统 Python。路线 B（预建 venv 直拷）为兜底。
   vendor 准备见 `scripts/linux/README.md`。
4. **extension 扫描契约测试的覆盖面**：`test_spec_bundles_path_loaded_gateway_handlers`
   只扫 `*/extension.py` 入口（与 loader `ENTRY_FILENAME` 约定一致）；若未来某 extension
   从子模块懒导入 gateway 会漏扫（当前全仓无此形态）。
5. **VERSION 覆盖构建的应用内版本戳不联动**：`VERSION=` 只作用于 deb control 与 Electron
   package.json；应用内「关于/更新」的版本来自 `pyproject.toml`，经 `uv sync --locked`
   冻结进 dist-info，构建期无法联动改写。默认构建（不传 VERSION）三处一致，仅覆盖
   VERSION 的测试构建有差异（beta9 实测：deb 为 0.2.9.beta9、应用内显示 0.2.9b5）。
6. **deb launcher 未恢复 SUID 沙箱**：当前 launcher 以 `--no-sandbox` 启动（麒麟 beta
   实测可用，见行评 207533789 答复）；恢复 Chromium SUID 沙箱路线（保留 chrome-sandbox
   并置 4755、去掉 `--no-sandbox`）需麒麟实机验证 dpkg 解包后 SUID 位保持与 kysec
   策略放行，本次未做。

## 验证

- `node --check jiuwenswarm/channels/desktop/electron/main.cjs`：通过。
- `bash -n scripts/build-linux-deb.sh`：语法通过；脚本已 `chmod +x`（含 `install-python313.sh`）。
- `tests/unit_tests/test_desktop_electron_contract.py`：初版 47 passed；C 块后 48 passed；
  D 块后 **50 passed**，新增 `test_electron_linux_branch_carries_verified_shell_behaviors`、
  `test_linux_deb_packaging_invariants`（ozone/图标别名/守护开关钉桩，e11d7f462 后转
  负向：launch.sh 可执行行不得出现 `JW_START_NEW_SESSION` 或 kylin 检测）、
  `test_linux_frozen_entry_binds_bundled_node_runtime`、
  `test_frozen_entry_emulates_python_reinvocation`（重入形态覆盖与分发顺序钉桩）、
  `test_spec_excludes_cffi_distutils_shim`、
  `test_spec_bundles_path_loaded_gateway_handlers`（自动扫描全部 extension.py 的 gateway
  引用强制入 spec，带退化守卫），并把 `build-linux-deb.sh` 纳入「运行时绑定单一来源」
  共享模块测试。
- 合并上游后：`test_desktop_electron_contract.py` + 上游
  `test_frozen_core_posix_command.py` + `test_exe_startup_error_reporting.py`
  共 **68 passed**；`node --check main.cjs`、`bash -n build-linux-deb.sh`、`py_compile`
  冻结入口与 spec 均通过。
- **真机验证**（2026-12-05，麒麟 V10 SP1 aarch64）：`build-linux-deb.sh` 全链路 exit 0，
  产出 `jiuwenswarm_0.2.9.beta5_arm64.deb`；`dpkg-deb -I/-c` 核对元数据、root/root 属主与
  关键路径；目标机双击安装、图标/菜单启动、登录进前端验收通过；C 块各修复项均实机复现后修复。
- **合并后真机复验**（2026-12-07，同机）：beta8（含 e21d71a3c 两个冻结缺口修复）构建、
  双击安装、启动验收通过，bash 工具正常（当时 JW 开关生效、走直执路径）；守护形态探针在
  装机冻结体端到端通过（exit 0，0.16~0.2s/次），据此删除麒麟条件式（e11d7f462，见 D 块）。
- `jiuwenswarm_exe_entry.py` AST 解析通过（linux 分支不破坏冻结入口）。
- 红线自检：对全部新增/改动文件跑客户定制串 `grep -riE`（覆盖客户品牌名、客户专属安装/数据
  目录、业务包族、定制登录态与安全护栏项、旧包清理与定制卸载 GUI 等敏感 token），**零命中**。
  本文档亦不复现这些 token，避免自身成为命中源。
- postinst 的 `[ -z "$uid" ] || [ "$uid" = "0" ] && return 0` 在 `set -e` 下的 AND-OR 行为
  已用 sh/dash/bash 实测：合法 uid 继续、空/0 提前 return、整脚本 exit=0，不触发中途退出。
- **守护模式验收**（2026-12-07，麒麟机 beta8 装机实例原地补丁 launch.sh 后，无界面探针）：
  后端进程 environ 中开关消失；守护形态副作用探针 exit 0、文件真创建（helper 实际落盘位
  `_internal/openjiuwen/core/sys_operation/_posix_command.py`）；杀树测试
  `/bin/sh -c 'sleep 300 & sleep 300'` 经守护重入后，sh 与两个 sleep 共享
  pgid=sid=启动器 pid（组身份穿过 exe→helper→execv→sh 全链），killpg SIGKILL 后零残留
  （首跑因 pgid 提取自匹配误杀自身进程组作废、残留已清，脚本化加防自匹配后重跑 PASS）；
  `-c` 模拟副作用通过。GUI 应用级验收未做：探针已等价覆盖 spawn/杀树机制，core 内部
  接线由版本锁定与上游单测（`test_frozen_core_posix_command.py`、
  `test_command_tools_posix_windows.py`）覆盖。
- **完整构建复验 + GUI 验收**（2026-12-07，麒麟机，基线 4e29b84d1，代码与 e11d7f462
  一致；麒麟侧契约测试合跑 60/60）：`VERSION=0.2.9.beta9` + `ELECTRON_MIRROR` 全链路
  exit 0，产出 `jiuwenswarm_0.2.9.beta9_arm64.deb`（774,395,260 B，control 元数据核对
  通过）；staging 装机前直测：launch.sh 可执行行无开关残留（负向钉桩过）、冻结探针
  SPEECH_OK / REA_OK、`-c` 真打印、cffi shim 确认被排除。双击 aptdaemon 自 beta8 补丁
  实例升级安装成功：装机 launch.sh 与构建产物逐字节一致（1962 B），后端 environ 开关
  计数 0（守护默认开启），gateway ws 流量正常，用户数据保留（模型配置、16 个会话、
  .env 变量）；守护重入装机实测 156/198/159 ms，与前轮 0.16~0.2s 吻合。**GUI 验收
  三项全过**：`sleep 60` 中途取消后全系统零孤儿（无 sleep 进程、无 `-I -S` 重入残留、
  无 ppid=1 的 sh）且应用自身 5 个后端进程未受误伤（整树杀实证）；bash 工具
  mkdir/echo/cat 真执行、文件真落盘（属主/时间戳吻合）；历史会话与模型配置界面正常。
  化妆性限制：应用内「关于/更新」显示 pyproject 旧版本戳（见遗留 5，仅 VERSION 覆盖
  构建有此差异）。
