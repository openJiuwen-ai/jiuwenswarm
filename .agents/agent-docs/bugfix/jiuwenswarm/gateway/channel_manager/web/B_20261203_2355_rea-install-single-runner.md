---
id: B_20261203_2355_rea-install-single-runner
title: 并发 REA 安装请求为同一安装任务启动两个 runner
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/gateway/channel_manager/web
files:
  - jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py
  - tests/unit_tests/gateway/test_rea_setup_handlers_job_dedupe.py
designs: []
design_note: 安装任务去重的局部并发缺陷修复，不改变任务协议与前端交互。
---

# 并发 REA 安装请求为同一安装任务启动两个 runner 修复记录

## 现象与影响

个人版 Web 的 REA 引导安装页中，两个同类安装请求（`rea.base.install` / `rea.setup.install` 或两次 `rea.enhanced.install`）几乎同时到达时（双击、两个标签页、同一 WS 读批次中的两帧），两个响应拿到同一个 `job_id`，但后台为该 job 启动了两个 runner：

- `install_rea_base` / `install_enhanced_components` 在两个线程里对同一目录并发执行（npm 下载、写配置、MCP 校验）；
- 两个 runner 交替改写同一 job 的进度与终态。

## 根因

`jiuwenswarm/gateway/channel_manager/web/rea_setup_handlers.py`：

- `_create_job` 以同 kind 的活跃 job（`queued` / `running`）去重，去重分支直接返回该 job 的快照；
- job 只有在 runner 首次执行 `_update_job(status="running")` 后才离开 `queued`；
- `_start_job` 以 `payload["status"] == "queued"` 判断是否启动 runner，新建与去重两种情况都满足该条件，于是第一个 runner 被调度前到达的第二个请求又为同一 `job_id` 创建了 runner。

## 修复决策

- 新增模块级集合 `_JOB_RUNNER_IDS`，记录已创建 runner 任务的 job id。
- `_start_job` 在同一事件循环步内（检查与登记之间没有 `await`）检查并登记：仅当 job 为 `queued` 且尚未登记时才 `create_task`，随后登记；runner 任务结束时通过 done callback 移除登记。
- 未新增锁，未改变 `_create_job` 的签名、去重规则与返回快照，未引入 IO；响应内容与原来一致，复用请求仍收到同一 job 的快照。
- runner 结束后登记即移除：job 已进入终态时后续请求按原逻辑新建 job，行为不变。

## 回归证据与适用范围

新增 `tests/unit_tests/gateway/test_rea_setup_handlers_job_dedupe.py`（5 个用例）：

- 两个并发 `rea.base.install`、`rea.base.install` + `rea.setup.install`：同一 `job_id`，`install_rea_base` 只调用一次；
- 两个并发 `rea.enhanced.install`（让两次增强计划查询同时返回，确定性复现窗口）：同一 `job_id`，runner 只运行一次；
- runner 结束后登记被移除，job 处于终态；
- job 结束后再次请求会新建 job 并启动新 runner（正常路径）。

修复前前四个用例稳定失败，修复后全部通过；`tests/unit_tests/gateway/test_rea_setup_handlers.py` 现有用例全部通过。

覆盖范围：以 stub 的安装函数验证 runner 启动次数，未在真实 npm 下载与 MCP 校验流程中联调。
