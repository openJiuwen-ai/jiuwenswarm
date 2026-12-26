---
id: B_20261218_1600_login-models-block-model-list
title: 登录服务卡住时自定义模型列表超时
type: B
author: zhangfuzhi
author_email: zhangfuzhi2@huawei.com
modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/auth/model_catalog.py
  - jiuwenswarm/server/worker/execution_host.py
  - tests/unit_tests/common/test_available_models_merge.py
  - tests/unit_tests/agentserver/test_login_models_updated_push.py
designs: []
design_note: 局部修复，方案由用户确认后直接实施，没有独立设计；主要改动见 agent-gateway 仓同名记录。
---

# 登录服务卡住时自定义模型列表超时

## 现象与影响

登录免费模型后，设置页的自定义模型列表显示“请求超时”，退出登录后恢复（issue 8557）。

## 关联设计与当前契约

没有独立 D，契约见 `docs/zh/华为账号登录.md`。自配模型和登录模型由同一个 `models.list` 响应下发，前端总超时 15 秒。

## 根因与修复决策

`get_available_models` 合并登录模型时，会同步等待续 token（单次 15 秒，最多两次）和拉目录（10 秒）。
入口 `aigw.openjiuwen.com` 卡住时，自配模型跟着一起超时。原有的异常保护只处理报错，没处理卡住。

- 改用 agent-gateway 新增的 `list_login_model_entries_bounded`：本地有目录就立即返回，更新放到后台；一个免费模型都列不出来时最多等 3 秒。
  第一版完全不等，复查时否决：Worker 冷启动的第一次列表必然缺免费模型，页面会把会话选中的免费模型换成别的并存下来。
- Worker 登记目录变化的监听，推送已有的 `models.updated` 事件，由 Gateway 广播、页面重新拉列表，前端不用改。
- Worker 先应答 `models.list`，过 1.7～3.2 秒才登记监听（现场日志），中间的变化由 gateway 在登记时补发。
- 监听跟随登录凭据续期任务登记和注销，不给执行宿主新增状态字段。

## 回归证据与适用范围

基线为 develop 的 `b401236c8`，候选为本记录 files 对应的工作区差异；Windows、Python 3.11.9。
agent-gateway、agent-core、agent-runtime 用本地 develop 源码，部分第三方包缺失（没有联网安装），运行时数据目录隔离。

- 登录、模型列表、模型配置和 Worker 宿主相关用例：候选 780 passed，基线 776 passed。两边各有 1 个相同的收集错误：
  `test_cron_model_validation.py` 找不到 `agent_gateway.cron.models`。
- 更大范围的 83 个测试文件：候选 2565 passed、77 failed、8 errors，基线 2562 passed、76 failed、8 errors。
  候选多出的 1 个在 `test_runtime_service.py`，单独重跑通过，整文件重跑时失败项与基线相同；其余失败两边相同。
- 用真实的 `models.list` 处理函数、让每个上游请求都卡满超时：改动前在 token 将过期或已过期时耗时 18～28 秒（含约 3 秒首次加载）；
  改动后请求处理 0.016 秒（不含进程首次加载模型库），自配和免费模型都列出。
- 上面几组数据取自第一版；加上 3 秒上限和补发之后的结果见下一条。
- 登录、模型列表和 Worker 相关的 39 个文件重跑：614 passed、1 failed；失败是用例的桩没跟上内部类型变化，修正后所在文件重跑通过。
- gateway 按检视意见修改后，同样 39 个文件重跑：614 passed、1 failed；失败的 `test_shutdown_drains_an_accepted_import` 只等线程 0.5 秒，
  并行跑时偶发，单独重复 10 次，基线和候选都全部通过。
- 未验证：真实华为账号登录、Gateway 与 Worker 两个真实进程之间的推送、浏览器中的手工操作。

## 防错模式与资料同步

可选的远端数据并入本地列表时，不能让远端决定响应时间。已同步 `docs/zh/华为账号登录.md`，英文文档没有对应章节。

## 遗留与后续

依赖 agent-gateway 的新接口：先合入 gateway，再更新 `pyproject.toml` 和 `uv.lock` 的锁定提交，然后合入本改动。
登录页和推理的 504 来自服务端入口，不在本次范围。
