---
id: B_20261216_1327_memory-client-mcp-bundle
title: 修复桌面包遗漏第三方 Agent 记忆 MCP 桥接模块
type: B
author: y00841611
author_email: yangweimin5@huawei.com
modules:
  - scripts
files:
  - scripts/jiuwenswarm.spec
  - scripts/memory_bundle.py
  - scripts/verify_memory_bundle.py
  - tests/unit_tests/scripts/test_memory_bundle.py
  - docs/zh/记忆Portal.md
  - docs/en/Memory-Portal.md
designs: []
design_note: 修复既有 Local MCP 接入及发布验证，不改变公共接口或自动接管已有记忆服务。
---

# 第三方 Agent 记忆 MCP 初始化失败

## 现象与根因

源码启动 Swarm 后，Codex、DSH 桌面版、Hermes、WorkBuddy 接入均报
`mcp_handshake_failed`。本地服务在源码启动前已由桌面版运行，数据目录的
`run/interpreter` 仍指向桌面版 `workswarm.exe`，服务发现会复用该服务。
同一安装记录用源码虚拟环境 Python 可以完成 MCP 初始化；换成该 exe 时退出 1，客户端收到
`Connection closed`。直接检查旧 exe，`jiuwen_memory_adapter.continuity.mcp` 的模块查找结果为空，
导入报 `ModuleNotFoundError`。

`scripts/memory_bundle.py` 收集了 Swarm adapter，却没有收集通过 `-m` 动态启动的 continuity adapter。
此前冻结验证覆盖 SDK、Portal 和 Local 配置初始化，未启动客户端 stdio 桥接，因此未能拦截缺包。
此记录补充 [此前冻结依赖修复](B_20261118_1150_memory-frozen-registration.md) 的客户端启动覆盖，
不改写当时验证结论。

## 修复

- 将 `jiuwen_memory_adapter.continuity` 纳入共用 PyInstaller hidden imports。
- `scripts/jiuwenswarm.spec` 另行收集 `skills/jiuwen-memory/SKILL.md`，收集结果为空时中止构建。
  `memory_bundle.py` 声明动态 Python 模块，spec 声明磁盘资源，两条收集路径共同支持宿主接入。
- 默认检查显式导入桥接模块、核对 Skill 资源并生成临时 Local 配置，不启动服务。
  冻结入口显式使用 `check_mcp=True`，在临时 MemoryHome 创建无自动采集的 DSH 身份，启动真实本地服务，
  通过正式 `check_bridge` 启动相同解释器的 stdio 子进程，验证 initialize、tools/list 及读写工具。
  不调用 host writer，不修改真实客户端配置；finally 停止隔离服务。
  隔离启动器同时设置平台 HOME/USERPROFILE/APPDATA/LOCALAPPDATA，使仅继承基础环境变量的
  Local 子进程启动冻结入口时，也使用临时用户目录。
- 增加模块缺失的拒绝用例、真实 MCP 握手及服务清理回归，保留原 SDK/Portal 和构建入口覆盖。
- 中英文 Portal 文档说明持久化解释器及源码/桌面混用恢复步骤。运行中服务不被自动接管，避免
  把用户已配置的共享记忆运行时默默换成另一环境。

## 验证

基线为 `179f0b5f24743c77f565260390e158c153e11ed1`，候选为上述工作区文件。
Windows，源码虚拟环境 Python 3.13.9，JiuwenMemory 0.2.0。

- `python -m pytest tests/unit_tests/scripts/test_memory_bundle.py --no-cov -q`：18 passed。
  包括真实 stdio 握手及隔离服务退出验证。
- 用更新后的 `verify_memory_bundle.py --executable <旧桌面后端>` 验证：预期退出 1，诊断明确为
  `ModuleNotFoundError: No module named 'jiuwen_memory_adapter.continuity.mcp'`。
- 本机恢复：备份解释器记录及 DSH desktop patch，停止旧服务，绑定源码 Python 后重启。
  DSH 旧配置另含一个安装记录已不存在的历史 MCP 条目，备份后仅移除该条目，保留其他配置。
  正式 `connect dsh --profile desktop --capture off --no-hooks --yes` 完成；安装记录为
  `connected / verified`，再次 `verify_connection` 返回空错误。
- 启动真实已安装 DSH 桌面版，观测到其 desktop-host 子进程启动源码 Python 的记忆桥接进程，
  桌面窗口正常打开。独立按 DSH 已保存配置启动 MCP：返回 5 个工具，包括 add/search；
  `agent_memory_search` 合成测试查询返回 `isError=false`，未打印用户记忆正文。
- 桌面自动点击及键盘输入被 Windows 拒绝，报 `GetCursorPos failed (0x80070005)`；
  未执行 DSH 聊天会话中的模型调工具，不能将独立 MCP 查询描述为 DSH 聊天调用。
- 最终定向回归再次 18 passed；`git diff --check` 及 `git diff --cached --check` 通过。
  新记录已通过限定文档同步生成索引；全仓文档 `--check` 仍报告 27 项既有同步或断链问题，
  本次未修改相关历史源文档，不将全仓文档检查描述为通过。

## 范围与遗留

本次未重新生成完整 WorkSwarm 桌面安装包；补齐收集范围及新的冻结构建验证需要随下一次打包生效。
当前机器通过源码 Python 完成 DSH 接入。未执行其他系统的冻结构建，未运行格式化或静态检查。

## 检视后的迁移说明修正（2026-12-16）

解释器切换说明改为先使用原配置断开目标客户端并确认清理，再停止服务、更换解释器和重新接入。
保留同一安装记录直接更换解释器会使 Codex、Hermes 的精确配置归属检查失败，已移除安装的恢复
分支不能解决这一场景。已改过路径时先恢复备份的解释器值；有用户编辑或清理失败时先处理提示。
中英文说明同时区分正式依赖更新与本地相邻源码目录的 editable 覆盖，不要求提交本机覆盖配置。

本轮仅修正文档并阅读差异，未重新执行测试、打包或客户端接入，前述运行证据仍限定于当时验证范围。

## UT 中默认配置检查与 MCP 探测冲突的修复（2026-12-16）

CI 的 `test_local_bundle_verifier_creates_config_without_starting_a_service` 约定默认检查只生成配置，
新增真实握手逻辑却无条件启动服务，触发该测试的禁止启动断言。不能删除这一约束来掩盖职责变化。

`verify_local_memory_bundle()` 新增默认关闭的 `check_mcp` 参数：默认检查保留模块、资源与配置验证，
在创建安装令牌或启动服务前返回；正式冻结验证入口显式开启真实 MCP 探测。探测仍只使用临时目录，
成功、服务启动失败或桥接失败均进入原有服务清理路径。真实桥接回归显式开启探测；补充默认路径不启动、
不停止服务且不创建安装记录的断言，以及探测清理和冻结入口确实开启探测的定向用例。

Windows 本地运行 `uv run --no-sync python -m pytest tests/unit_tests/scripts/test_memory_bundle.py --no-cov -q`：
23 passed（20.90s），包括 CI 原失败用例、真实隔离 MCP 握手、成功及失败清理、冻结入口显式开启探测。
本轮未执行完整 UT，也未重新打包桌面程序。
当前全仓文档只读检查退出 2，阻塞于未修改的 `features/F_20261209_1122_mcp-api-v2.md`
缺少空 `designs` 对应的 `design_note`；本轮未扩展修改该历史文档。

## 探测与清理同时失败的诊断保留（2026-12-16）

四条检视意见实际对应两项问题：第二、三条重复指出默认检查启动服务的 UT 回归，已由上述
`check_mcp` 显式开关修复；第一、四条重复指出 `finally` 中的停止失败会覆盖原始探测异常，
当前代码仍存在这一诊断缺陷。

探测过程现在显式记录并原样重抛自己的异常。清理返回非零或抛出异常时，若探测已失败，
清理原因作为异常注记及 warning 保留，顶层异常仍为原始探测错误；若探测成功，则正常抛出
清理失败，防止停止失败被误报为验证成功。该判断只使用当前探测的结果，不将调用方正在处理的
无关异常误认为探测失败。

将探测生命周期用例扩为九种组合：正常、启动失败和桥接失败分别与正常停止、停止返回非零和
停止抛错配对；核对清理调用、原始异常对象、附加诊断和仅清理失败时的报错，并覆盖调用方处于
其他异常处理过程的情况。

本轮 Windows 定向回归 `uv run --no-sync python -m pytest tests/unit_tests/scripts/test_memory_bundle.py --no-cov -q`：
29 passed（15.46s）。默认不启动服务用例及真实隔离 MCP 握手仍通过；未运行完整 UT 或重新打包。

## 文件清单与索引同步的附带范围（2026-12-16）

本记录的 `files` 覆盖本次 MCP 修复涉及的六个实现、测试及用户文档文件，包含此前漏列的
`scripts/jiuwenswarm.spec`。与当前候选相对合入基线的文件差异核对时，生成的根总索引、
bugfix 分类索引及本记录自身单独计为文档产物，不用它们替代实际代码范围。

此前「限定文档同步生成索引」仅指选择本 B 文档准备元数据，并不表示生成索引只增加本条记录。
根索引与 bugfix 索引的刷新还带入以下历史条目的登记、模块锚点或重复行调整；这些是索引同步的
附带范围，不属于 MCP 桥接修复的业务实现，也不据此将 designer 相关修改或验收归入本次修复。

| 历史条目 | 索引同步涉及范围 | 本次核对结果 |
|---|---|---|
| `B_20261214_1545_bgm-fallback-warning` | design、designer/handlers、前端 designer 的三处登记及 handlers 模块锚点 | 原开发基线的 Git 文档可核对到这三个 modules 声明；当前候选已无该源文件，现有索引引用属于过期条目，不能宣称当前路径有效。 |
| `B_20261215_1021_design-audio-preview-rerun-playback` | 前端 designer 模块补登 | 当前源文档存在，frontmatter 声明 `jiuwenswarm/channels/web/frontend/src/features/designer`。 |
| `B_20261215_1150_audio-output-label-node-name` | 后端 designer 模块补登 | 当前源文档存在，frontmatter 声明 `jiuwenswarm/server/runtime/designer`。 |
| `B_20261210_2036_portal-local-operator-session` | runtime 模块重复行调整 | 当前源文档存在，模块声明为 `jiuwenswarm/server/runtime`；换入当前基线后，旧模块表仍有重复行，不能沿用原开发基线的去重完成结论。 |
| `B_20261215_1230_electron-locked-dependencies` | scripts 模块既有打包记录补登 | 当前源文档存在；这是既有构建依赖修复的索引登记，不是本次新增的实现记录。 |

逐行核对上述旧模块表的数据行均为五列；表格结构正确不代表目标路径有效或索引已去重。
本轮以补充上述声明解决附带同步范围未说明的问题；生成索引的清理须由文档同步工具按当前源集合
生成，不能手工编辑生成视图。下次刷新应清除缺失源文件的旧条目与重复行，并保留有效源文档的登记。

本轮限定同步曾成功生成候选，但当前生成器同时移除总索引中两千多行旧格式视图。为避免将整库索引
迁移混入本次范围声明修正，已撤回本轮生成的两个索引文件改动；保留源文档清单与范围声明修正，
不将当前索引的过期引用或去重描述为已完成清理。

本轮核对通过：六个 files 条目与候选相对合入基线的实现、测试及用户文档差异一致，且文件均存在；
涉及历史条目的 17 条旧格式索引数据行均为五列。全仓只读检查仍退出 2，阻塞于前述既有
`F_20261209_1122_mcp-api-v2.md` 的 `design_note` 缺失；本轮未执行代码测试。
