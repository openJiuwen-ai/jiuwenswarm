---
id: B_20261208_1704_login-model-same-name
title: 登录免费模型与自配模型同名时并存
type: B
author: zhangfuzhi

modules:
  - jiuwenswarm/common
files:
  - jiuwenswarm/common/login_model_name.py
  - jiuwenswarm/common/config.py
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/runtime/cron/models.py
  - jiuwenswarm/runtime/request.py
  - jiuwenswarm/agents/harness/team/config_loader.py
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/agent_adapter/team_helpers.py
  - jiuwenswarm/server/runtime/team_binding_store.py
  - jiuwenswarm/channels/web/frontend/src/features/free-models/loginModelName.ts
  - jiuwenswarm/channels/web/frontend/src/stores/sessionStore.ts
  - jiuwenswarm/channels/web/frontend/src/components/CronPanel/CronTaskDrawer.tsx
  - tests/unit_tests/common/test_login_model_name.py
  - tests/unit_tests/common/test_available_models_merge.py
designs: []
design_note: 局部修复登录模型与自配模型的合并规则，沿用按名字选登录模型、请求级凭据的既有契约，没有独立设计。
---

# 登录免费模型与自配模型同名修复记录

## 现象与影响

用户自配了付费模型 GLM5.3 后，登录华为账号获得的免费 GLM5.3 不再出现在模型列表里。
任何与自配模型同名的免费模型都受影响；聊天、定时任务和免费模型设置共用同一份 `models.list`。

## 关联设计与当前契约

没有独立 D，契约见 `docs/zh/华为账号登录.md`：登录模型是运行时叠加层，不写 config.yaml，
没有 `model_id`，Gateway 和 AgentServer 按 `model_name` 识别并挂请求级凭据。自配模型按 `model_id` 选择。

## 根因与修复决策

`get_available_models` 按 `model_name` 去重，丢弃了同名的登录模型。这个去重掩盖着选模歧义：只删掉它，
两条的名字相同，裸名在会话恢复、集群模型池和定时任务里会命中自配模型，用户点了免费的却用自己的 Key 计费。

修复后裸名仍归自配模型；登录模型与自配模型的名字或别名相同时，发布为 `<模型名>#login`，别名保留原名。
Gateway 和 `build_login_model_entry` 原本就会剥掉 `#` 后缀，因此 agent-gateway 不用改，后缀也不会发给上游。配套处理：

- 单 Agent：显式 `#login` 优先于会话里存的自配模型选择；没有登录凭据时返回 `login_required`，不借用同名自配模型。
- 集群：模型池按名字轮转，选中登录模型时移出同名自配条目。
- 集群切换：本轮选的是免费模型时（不论是否与自配模型同名），不再恢复保存的旧 `model_selection`，并清掉会话和 Team 绑定里的
  旧值。单 Agent 的清理在 `session_assembler`，不覆盖 Team；不清的话，刷新页面或 IM 续聊会回到自配模型。
  不同名的情况是 `a27e3d13e`（集群模型组路由）引入的旧问题，一并修复。
- 是否选了免费模型由 `selects_login_model` 判断：`#login` 一定是；其他名字要带登录凭据，且不是自配模型的名字或别名。
  不能只看凭据，Gateway 按名字挂凭据，同名自配模型的请求也会带上。
- 会话保存的是 `#login`、本轮又没带模型名时，不再被默认模型组接管，没有凭据就返回 `login_required`。
- 定时任务：只有存在同名自配模型时才保留后缀，否则归一为裸名。
- IM 续聊：Gateway 回填的是裸名，按会话保存的选择恢复后缀。
- 前端：自配模型删除后免费条目变回裸名，之前保存的 `#login` 选择继续指向免费条目，不会落到自配模型；展示时去掉后缀。

没有采用给登录模型加 `model_id` 的方案：它会进入模型组、引用检查和配置回写等只面向 config.yaml 的路径，还要同时改 Gateway。

## 回归证据与适用范围

基线为 develop 的 `1f0750fe8`，候选为本记录 files 对应的工作区差异；Windows、Python 3.11.9。依赖按 uv.lock 安装，
agent-core、agent-gateway、openjiuwen-e2a 使用锁定提交的源码，agent-runtime foundation 因网络原因使用本地 `858c1ae`。

- 后端：与选模、登录模型、定时任务、集群和请求准备相关的 68 个测试文件，候选 2873 passed、1 failed，基线 2846 passed、1 failed。
  两边是同一个失败（`test_common_regressions.py` 的 Windows 路径分隔符断言）。运行时数据目录隔离，并设 `JIUWENSWARM_DATA_LAYOUT=legacy`。
- 集群切换补充修复：以本分支 `abbaec61f` 为基线，上述范围加 `test_team_helpers.py`、`test_team_binding_store.py`，
  修复后 3219 passed、1 failed，修复前 3193 passed、1 failed，仍是同一个失败。新增用例在修复前能复现残留，
  并覆盖自配模型的裸名、别名和 `名字#序号` 带登录凭据时仍走自配模型。
- 链路：用锁定版 Gateway 的代码依次执行 `models.list`、定时任务选模、凭据注入和 AgentServer 建模，登录会话与 APIG 配置为替身。
  同名两条都列出；选免费条目时使用免费接入点和裸名；未登录返回 `login_required`。
- 前端：`tsc` 通过；聊天选择、模型选择器、展示和定时任务的新增用例通过。`test:model-picker` 有 10 个失败，基线相同；
  `test:settings-panel` 有 2 个失败，基线失败数相同。
- 未验证：真实华为账号登录、真实免费模型推理，以及浏览器中的手工操作。

## 防错模式与资料同步

合并两类来源的清单时，先确认每一层用什么标识选中条目；标识会冲突时要让它可区分，不能丢条目或只删去重。
已同步 `docs/zh/华为账号登录.md`，英文文档没有对应章节。

## 遗留与后续

以裸名保存的旧选择没有来源信息。会话或定时任务先选了免费模型、之后用户才添加同名自配模型时，
裸名按规则归自配模型，需要用户重新选一次免费条目。这是修复前就有的行为。
