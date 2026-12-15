---
id: B_20261207_1815_file-project-rail-boundaries
title: URL 导入、项目授权根与 Rail 扩展执行边界修复
type: B
author: wudawei
author_email: wudawei6@h-partners.com
modules:
  - jiuwenswarm/server/runtime/gateway_adapter
  - jiuwenswarm/server/runtime/session
  - jiuwenswarm/channels/web
  - jiuwenswarm/agents/harness/common/plugins
  - jiuwenswarm/common
  - jiuwenbox
files:
  - jiuwenswarm/server/runtime/gateway_adapter/workspace_file_adapter.py
  - jiuwenswarm/server/runtime/gateway_adapter/project_adapter.py
  - jiuwenswarm/server/runtime/session/project_store.py
  - jiuwenswarm/channels/web/app_web.py
  - jiuwenswarm/agents/harness/common/plugins/rail_manager.py
  - jiuwenswarm/common/path_boundaries.py
  - jiuwenbox/scripts/run_docker.sh
  - jiuwenbox/README.md
  - tests/unit_tests/server/test_gateway_adapter.py
  - tests/unit_tests/server/test_project_handlers.py
  - tests/unit_tests/test_project_store.py
  - tests/unit_tests/test_app_web_raw_file.py
  - tests/unit_tests/test_rail_manager_session_scope.py
  - tests/unit_tests/common/test_path_boundaries.py
  - tests/unit_tests/server/test_archive_lifecycle.py
  - tests/unit_tests/server/test_session_metadata.py
  - tests/unit_tests/server/test_session_project_binding.py
designs: []
design_note: 本次依据外部 POC F-002、F-003、F-006、F-015、F-016 对现有文件与扩展入口作安全修复，无独立设计文档。
---

# URL 导入、项目授权根与 Rail 扩展执行边界修复

## 现象与影响

外部 POC 指出三类可达缺陷：F-002 的 `file.import_url` 未限制目标 URL 和文件名，可能请求内网地址或把下载内容写出工作区；F-016 允许把危险目录注册为项目，再经 `/file-api/raw-file` 读取文件；F-015 的 Rail 导入缺少可信来源与真实基类校验，已安装文件被修改后仍会执行。

F-003 与 F-006 所述的本地管理入口无鉴权和显式配置 Token 行为属于既有部署选择，本次不改变其协议。复核时发现 `run_docker.sh` 虽输出回环地址，实际端口映射却省略宿主 IP，因而默认发布到所有网卡；这会使上述本地接口在非预期的网络边界暴露。

## 关联设计与当前契约

无独立 D。修复保留公开 URL 附件导入、用户工作目录项目注册、会话附件/团队交付物预览以及用户显式导入 Rail 的能力，但任何输入路径或 URL 都不能自行扩大读取、写入或执行边界。

Rail 扩展配置增加导入时的 `source_digest`。缺少摘要的历史扩展不再自动执行，需重新导入以建立完整性基线；Python 运行时生成的 `__pycache__` 不属于受保护的源文件。

## 根因与修复决策

- **F-002**：原实现直接调用 `urlopen`，未校验协议、地址或重定向；原始文件名直接拼接到工作区。现要求 HTTP/HTTPS 公网地址、无 URL 凭据、逐次重定向重新验证，禁止代理继承，并将目标文件名限制为工作区直属普通文件名。默认独占创建避免覆盖；显式 ``overwrite`` 时先写工作区内临时文件、成功后原子替换，失败只清理本次创建的文件，不删除已有目标。
- **F-016**：项目写入只验证绝对路径存在，文件预览又信任持久化项目根。新增 `resolve_project_dir()`，在 `create_project`、`create_project_checked`、`save_project` 和项目适配器入口统一规范化，拒绝文件系统根、用户家目录本身、系统/凭据目录及受管扩展目录；读取旧项目列表时也重新验证。文件解析保留合法绝对附件路径，但必须继续通过 workspace、team、log、organization 或已批准项目根的包含关系检查。
- **F-015**：原 AST 检查只匹配类名和表面继承，扩展可从任意宿主目录导入，已复制代码没有完整性记录。现仅允许当前 Agent 工作区的独立子目录，禁止符号链接与特殊文件；要求从 OpenJiuwen Rail 基类模块导入真实基类并定义对应子类；启用、热加载和新实例创建前验证整棵源文件摘要。
- **F-003/F-006**：默认把 `8321`、`8322` 发布到 `127.0.0.1`，新增 `JIUWENBOX_HOST_BIND_IP` 供明确远程部署时覆盖，并在 README 要求非可信网络配置 `JIUWENBOX_API_TOKEN`。

未采用简单 URL 字符串黑名单或仅验证第一次重定向，因为 DNS 和后续跳转都能改变目标。未禁止用户家目录下全部项目，因为普通工作目录仍应可注册；禁止的是将家目录本身、凭据和系统目录扩大为授权根。未把 Rail 导入改成任意 Python 静态安全判定；扩展本身是用户显式代码执行入口，修复重点是来源、结构和导入后的完整性，而非声称能判定任意业务代码无副作用。

## 回归证据与适用范围

在当前 Windows 工作区、Python 3.14.2、隔离测试环境及 `PYTHONPATH=.` 下执行：

```powershell
python -m pytest tests/unit_tests/server/test_gateway_adapter.py tests/unit_tests/test_app_web_raw_file.py tests/unit_tests/server/test_project_handlers.py tests/unit_tests/test_rail_manager_session_scope.py tests/unit_tests/test_project_store.py -q --no-cov
```

最终结果为 **234 passed in 41.49s**。覆盖正常公开 URL 下载、私网/本地 URL 与路径穿越拒绝、重定向复验和失败文件清理；危险项目根拒绝、正常项目/会话附件/团队交付物读取；伪造 Rail 基类、工作区外导入拒绝、已安装源修改后启用拒绝，以及多 Agent 注册/热更新既有行为。

此前并发上传测试曾有一次偶发失败；单独复验与本次全量相关测试均通过，未复现错误响应，因此不将其归因于本次安全修复，也不虚构并发实现改动。Windows 路径测试夹具使用真实临时目录替代不存在的模拟盘符，避免严格路径校验误拒绝合法测试输入。

未运行全仓测试、真实公网下载、Linux/macOS 实机或 Docker 容器行为验证。部署到远程环境后仍需以实际端口监听、Token 配置和平台重定向行为重验。没有以这些未执行项宣称全仓或跨平台全部通过。

## 2026-12-07 复核修正

复核上述修复时发现两处实现与决策不一致，已修正并补充回归测试：

- **F-016 家目录判断**：`resolve_project_dir()` 原先对 `Path.home()` 使用包含判断，导致家目录下的正常项目（例如 `~/projects/demo`）也被拒绝，与“禁止将家目录本身扩大为授权根”的决策不符。现改为只拒绝家目录本身，并新增“宽根”保护：拒绝 `/home`、`C:\Users`、`/opt`、`/srv`、`/mnt`、`/media` 这些按账号或应用划分的根及其直接子目录（例如其他账号的家目录），更深层级的项目目录仍可注册；系统目录、`get_user_workspace_dir()` 与受管扩展目录保持完整包含拒绝。新增 `tests/unit_tests/common/test_path_boundaries.py`，覆盖家目录内项目可注册、家目录本身与账号容器拒绝、家目录外项目可注册、受管工作区与系统目录拒绝。
- **F-002 覆盖写与失败清理**：`_import_url_file()` 原先用 `open(target, "xb")` 独占创建，`overwrite=True` 且同名文件已存在时抛出 `FileExistsError`，异常分支随后执行 `target.unlink()`，会删除用户原有文件。现改为：`overwrite=True` 时先写入工作区内临时文件，成功后用 `os.replace()` 原子替换，失败只清理临时文件；`overwrite=False` 仍独占创建，并仅在本次调用确实创建了目标文件时才在失败路径删除。补充同名文件覆盖成功、下载失败保留原文件、非覆盖模式保留原文件三类回归测试。

本轮修正后未重新运行完整测试套件：本地环境缺少 `pytest` 等依赖，无法执行 pytest，仅通过直接调用 `resolve_project_dir()` 与抽取执行 `_import_url_file()` 做行为探测。上文“234 passed”是本轮修正前的历史结果，不作为本轮修正的回归证据。

### 2026-12-08 全量回归夹具适配

全量 Linux 测试报告中的 12 个失败均发生在项目注册入口：9 个归档生命周期场景、1 个遗留会话项目归属场景、2 个缓存刷新场景。它们分别使用尚未创建的临时目录、`/bound` 或 Linux 下的 Windows 路径，与“注册项目必须是已存在的绝对目录”安全契约不符；未发现失败由归档、迁移或绑定业务断言触发。

保留 `resolve_project_dir()` 的严格校验，仅调整夹具：归档 fixture 创建真实 `work` 目录；遗留会话使用当前平台真实目录；项目绑定测试创建并使用真实 `bound` / `bound2` 路径。Windows、Python 3.14.2 下运行归档生命周期全文件及这两个会话测试，结果为 **126 passed in 46.74s**，覆盖报告中的所有失败场景；仍需由 Linux 全量测试确认平台结果。

### 2026-12-10 复核修正：默认项目目录被整体拒绝（issue #8087）

Web 端「新建空白项目」只输入项目名时创建失败，报 `project_dir must not be a home, system, credential, or application data directory`。这是上文 F-016 修复引入的回归，`releases/0.2.11` 与 `develop` 均受影响。

- **根因**：空白项目目录由 `resolve_default_project_dir()` 生成在 `<agent 根>/workspace/<work_mode>/<项目名>`，位于数据目录内，被“`get_user_workspace_dir()` 完整包含拒绝”的规则一并拒绝；!12134 只为应用市场目录开了豁免。`_create_project()` 先 `mkdir` 再注册，注册被拒时还会在数据目录内残留空目录。已建在默认位置的项目，置顶保存经 `save_project()` 走同一校验，同样失败。
- **为何未被发现**：`test_project_handlers.py` 的 `project_store_dir` 夹具把 agent 根指向数据目录外的临时目录，默认目录不落在数据目录内，`test_create_without_project_dir` 始终通过。
- **修正**：`resolve_project_dir()` 把应用市场目录与默认项目目录统一为“受管项目根”，只放行其严格子目录；各模式桶根（一次暴露全部空白项目）、agent 工作区本身及数据目录内其余状态继续拒绝，敏感目录名只检查受管根以下部分。模式集合取 `SUPPORTED_WORK_MODES`，与默认目录生成规则同源。`_create_project()` 在注册失败时回收本次新建的空目录，已存在的目录不删除。
- **未采用外移默认位置**：企业版只有 `profile/` 落共享卷、跨 Pod 存活，外移会在 Pod 重建后丢失目录，并使既有的默认位置项目成为孤儿，且属于产品行为变更。
- **回归用例**：`test_path_boundaries.py` 按真实安装布局覆盖三种模式的默认项目目录及其子目录可注册，桶根、agent 工作区、memory、extensions、会话轨迹、config、auth 仍拒绝，指向桶外的符号链接与桶内敏感目录名仍拒绝。`test_project_handlers.py` 改用真实路径解析复现默认目录位于数据目录内的创建与置顶，并覆盖注册被拒时只回收本次生成的目录。

Windows、Python 3.11、仓库 `.venv` 下执行：

```text
.venv/Scripts/python.exe -m pytest tests/unit_tests/common/test_path_boundaries.py tests/unit_tests/server/test_project_handlers.py tests/unit_tests/test_project_store.py tests/unit_tests/test_app_web_raw_file.py tests/unit_tests/server/test_gateway_adapter.py tests/unit_tests/server/test_session_project_binding.py tests/unit_tests/server/test_archive_lifecycle.py -q -o addopts="" --asyncio-mode=auto
```

候选为 `fix0.2.11/8087-blank-project-default-dir`（基于 `09faca6b11`）与 `fix-dev/8087-blank-project-default-dir`（基于 `993de1370e`），结果分别为 **374 passed, 1 skipped, 1 failed** 与 **392 passed, 1 skipped**。跳过项是仅 POSIX 适用的系统目录用例。失败项 `test_upload_chunk_concurrent_same_name_does_not_clobber` 是并发上传用例，不经过 `resolve_project_dir()`，在未修改的基线上单独重跑同样时过时不过（基线 3 次中 1 次失败，修复后 3 次中 2 次失败），不计入本次修复。未修复时，两个分支上均有 5 条用例（4 条边界放行用例加 1 条 handler 复现用例）以原文报错失败。

未运行全仓测试，未在 Linux/macOS 实机、企业版多租户部署或 Web 界面上实际操作验证；界面链路仅由 AgentServer 侧 handler 用例覆盖。

## 防错模式与资料同步

路径授权必须在注册写入和后续读取两侧执行，不能只信任持久化配置；外部 URL 的验证范围必须包含每次重定向；动态执行入口必须在实际执行前验证已安装内容，而不是只在初次导入时检查；调整路径授权边界时必须按生产布局验证默认项目目录仍可注册，把受管目录移到数据目录外的夹具会掩盖这类回归。

本记录和索引由文档同步工具维护。现有产品文档仅 `jiuwenbox/README.md` 的部署绑定配置发生变化，已同步；其他变更属于服务端安全约束，无前端 UI 或新增终端用户文案。

## 遗留与后续

F-003/F-006 的本地鉴权产品语义按 POC 标记保留，需要远程访问时必须显式配置监听地址和 Token。Rail 静态基类检查不构成任意扩展代码沙箱，用户导入的合法扩展仍以宿主 Python 权限运行。

### F-015 残余风险接受（2026-12-07）

- **决定**：接受 F-015 的残余风险，不再追加签名校验或沙箱加固。
- **残余风险**：具备合法外观的 Rail 扩展（导入真实 `DeepAgentRail` / `AgentRail` 并定义对应子类）的顶层代码仍以宿主 Python 权限执行；`extensions_config.json` 与扩展源码位于同一目录，拥有同权限的攻击者可同时改写源码与 `source_digest`。
- **边界与补偿控制**：扩展源目录限定在当前 Agent 工作区的独立子目录，导入时校验真实 OpenJiuwen Rail 基类与整棵源文件摘要，并在启用、热加载和新实例创建前复验摘要；控制面写权限本身等价于代码执行权限，摘要校验用于发现导入后的意外篡改，不构成对控制面持有者的隔离。
- **复评触发条件**：扩展来源改为外部或市场分发、控制面暴露到非可信网络，或需要多租户隔离时，重新评估签名校验与执行隔离。
