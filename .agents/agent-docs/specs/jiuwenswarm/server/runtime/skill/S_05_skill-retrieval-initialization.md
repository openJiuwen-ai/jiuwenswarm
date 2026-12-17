---
id: S_05_skill-retrieval-initialization
title: Skill 检索初始化与索引任务
type: S
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [jiuwenswarm/runtime/symphony, jiuwenswarm/server/runtime/skill, jiuwenswarm/agents/swarm]
files:
  - jiuwenswarm/agents/harness/team/team_manager.py
  - jiuwenswarm/server/runtime/agent_adapter/session_assembler.py
  - jiuwenswarm/agents/harness/common/rails/skill_retrieval_prompt_rail.py
  - jiuwenswarm/agents/harness/common/tools/skill_retrieval_toolkits.py
  - jiuwenswarm/agents/swarm/context.py
  - jiuwenswarm/agents/swarm/providers/tools.py
  - jiuwenswarm/runtime/symphony/skill_retrieval/runtime.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_code.py
  - jiuwenswarm/server/runtime/agent_adapter/interface_deep.py
  - jiuwenswarm/server/runtime/skill/skill_manager.py
---

# Skill 检索初始化与索引任务

## 初始化

团队成员在当前模型、工作区与权限上下文确定后异步准备一次检索目录。工具和提示词使用同一份成员级 Toolkit。Deep 和 Code 适配器在同步注册前完成准备。同步构造入口仅供同步调用方使用。准备失败时本次装配跳过检索，不在业务循环重试扫描。

目录绑定、清单解析、资产哈希及状态查询在工作线程执行。平铺预算和索引视图可复用本次初始化的物理扫描结果。会话保留初始预算和索引版本，实时搜索重新应用禁用及可见性规则。会话附加目录不参与全局索引发布。

## 自动构建

自动检查与构建按索引根目录共享在途任务。先按全局技能与专家的合计预算判定构建资格，再按需解析宿主模型并校验索引身份。关闭单个成员只撤回自己的检查请求，仍有其他成员或手动请求时继续检查。排队回执中的 build_id 标识宿主任务，core_build_id 标识 Core 构建。检查命中新鲜索引后跳过构建。检查期间到达的手动请求保留显式构建意图。检查失败记录任务错误，已创建的检索视图仍可使用。

取消检查须等待工作线程停止读取，随后禁止启动构建。模型调用由宿主事件循环负责。状态面板对排队、检查和收尾中的任务直接读取任务状态。Worker 心跳和流恢复规则保持原样。

进入 Core 构建后无法再升级为强制重建，调用方收到忙碌状态后可重试。取消收尾期间拒绝新请求。配置重载撤销原目录的构建权限时，先前开始的目录准备即使延迟完成，也不能在原目录发布新任务。

首次发布期间若读到未绑定目录，工作线程可等待已有的发布锁，最长 5 秒。仅在标记文件已出现时由 Core 重新校验一次，未绑定的非空目录和其他集合的索引仍然拒绝读取。
