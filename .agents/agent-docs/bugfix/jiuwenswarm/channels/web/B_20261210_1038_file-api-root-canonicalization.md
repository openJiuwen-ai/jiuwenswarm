---
id: B_20261210_1038_file-api-root-canonicalization
type: B
title: file-api allowlist 根未 canonical 化，数据目录非规范形态时 auto-harness/.organizations 全 403
author: gunner_heart
author_email: gunner_heart@163.com

date: 2026-12-10
designs: []
design_note: 按既定缺陷修复队列（第二轮盲区检视 A-C5，后端棒）执行，无新增设计文档。
modules:
  - jiuwenswarm/channels/web
files:
  - jiuwenswarm/channels/web/app_web.py
  - tests/unit_tests/channels/web/test_web_file_api_errors.py
---

# file-api allowlist 根未 canonical 化，非规范数据目录下全 403

## 现象与影响

web 进程的文件接口（`/file-api/list-files`、`/file-api/list-markdown`、`/file-api/raw-file`、`/file-api/file-content` 等）用 `_is_path_under_allowed_root` 做白名单检查：target 一律先 `Path.resolve()`，再与七个根做词法包含比对（`path_contains` → `relative_to`，失败即 403，fail-closed）。七个根里五个已 canonical 化（agent_teams/projectless/注册项目在各自派生函数内 resolve，workspace/logs 在 main() 显式 resolve），但 `auto_harness_root` 与 `organizations_root` 从类体未 resolve 的 `project_root` 派生，且 main() 不覆写这两者——活代码路径上保持词法形态。

当数据目录的配置形态不是 canonical 时（`JIUWENSWARM_DATA_DIR`/`JIUWENSWARM_HOME` 含符号链接段或 `..` 段；Windows 下小写盘符如 `d:/data`），target 解析后与词法根比对不上，auto-harness 与组织摘要两族文件全部 403：auto-harness 场景的产物预览打不开，团队组织附件被聊天卡片标为已过期。写入侧没有这层不对称（`group_org_bootstrap.py` 侧 `.organizations` 根自带 `.resolve()`），所以文件存在、只是检查端认不出来。默认 `Path.home()` 部署不受影响；fail-closed 只损可用性，不构成越权。

## 关联设计与当前契约

文件接口的授权边界契约：白名单 = workspace（profile/agent 子树）+ .agent_teams + logs + auto-harness + .organizations + projectless tasks + 已注册项目目录；所有越界路径一律 403。本次修复只收紧"根的形态"这一内部不变量（根必须与 target 同为 canonical），不改变白名单的成员构成，不放宽任何拒绝路径。

## 根因与修复决策

根因：`_get_user_workspace_dir()` 返回词法形态的 `Path`（环境变量原样、`Path.home()` 亦不展开），而它的三个调用方（`_profile_data_root()`、handler 类体 `project_root`、main() `project_root`）都不再 resolve，从它派生的 auto-harness/.organizations 两根以及类体默认的 workspace/logs 根于是保持词法形态；唯一先 resolve 的是请求侧 target。两侧形态不对称，词法比对在非规范配置下必然失配。

修复决策：canonical 化收敛到派生源单点——`_get_user_workspace_dir()` 两个返回分支补 `.resolve()`。传导链：类体 `project_root`（`auto-harness`/`.organizations` 两根随之 canonical）、类体默认 `workspace_root`/`logs_root`（经 `_profile_data_root()` → `_get_agent_root_dir()` 传导）、main() 的 `project_root`。已在 main() 显式 resolve 的三根与函数内自 resolve 的三根不受影响；`_resolve_project_path` 本就对 project_root 先 resolve 再用，行为不变；list 端点回给前端的相对路径串（`relative_to(project_root)`）不受影响。选派生源而非在两根定义处补 resolve 的原因：前者的不变量"凡是喂给白名单的根都是 canonical"对未来的新派生同样成立，后者只堵当前两个洞。

## 检视修正：canonical 化不得引入新的启动崩溃面

首轮检视（owen_20251203）指出：初版断言"resolve(strict=False) 不会抛"不成立——Windows 上不可访问的网络/映射盘、损坏 junction 会让 `resolve` 抛 `OSError`，符号链接循环抛 `RuntimeError`；派生源无守卫时这些环境不是 file-api 403，而是 web 通道初始化直接异常，影响面比原缺陷更大。

修正：`_get_user_workspace_dir()` 的 resolve 收进 `_canonicalized(path)` 守卫——`try: path.resolve() except (OSError, RuntimeError)` 时回退 `Path(os.path.abspath(path))`（仍消 `..` 段，堵住原缺陷的一种触发形态）并记 warning；剩余非 canonical 形态（symlink/盘符大小写）退回旧行为（fail-closed 403），退化不劣于修复前，且不再有启动崩溃面。新增用例 `test_get_user_workspace_dir_survives_resolve_failure`（monkeypatch `Path.resolve` 抛 OSError：断言不抛、`..` 段被消、warning 落日志；红证 = stash app_web.py 回基线，异常直接冒泡）。

## 回归证据与适用范围

- 新增 3 用例（`tests/unit_tests/channels/web/test_web_file_api_errors.py`），红绿双向，红证 = stash 源文件打基线：①`_get_user_workspace_dir` 对带 `..` 段的 `JIUWENSWARM_DATA_DIR` 返回 canonical（修复点直接断言；`..` 段等价替代符号链接段——对 resolve() 的效果相同且无需平台特权）；②Windows 小写盘符归一（`sys.platform == "win32"` 门控）；③端到端——按 main() 的派生方式现场推导根集合，`/file-api/list-markdown` 访问 auto-harness 与 .organizations 下的文件，修复前 403 `forbidden_dir`（复现缺陷本义），修复后 200。
- 回归：`tests/unit_tests/channels/web/` 全目录 390 passed / 1 skipped / 3 failed——3 失败为 `test_memory_portal_proxy.py` 上游既有（stash 复核基线同红，与本改动无关）。
- 适用范围：仅当 `JIUWENSWARM_DATA_DIR`/`JIUWENSWARM_HOME` 的配置形态非 canonical 时行为改变（403 → 正常放行）；默认 `Path.home()` 部署下 resolve 前后同形，零行为差异。白名单成员构成、拒绝路径与前端请求形态均不变。
