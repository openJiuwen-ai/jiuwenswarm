---
id: S_01_compose-experience
title: 单智能体编排经验发现与执行保护
type: S
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules: [symphony-integration]
files:
  - jiuwenswarm/common/i18n/catalog/zh.yaml
  - jiuwenswarm/common/i18n/catalog/en.yaml
  - jiuwenswarm/agents/harness/common/rails/symphony/orchestration_rail.py
  - jiuwenswarm/agents/harness/common/rails/symphony/skillpack_route.py
  - jiuwenswarm/agents/harness/common/tools/symphony_toolkits.py
  - jiuwenswarm/runtime/symphony/service.py
---

# 单智能体编排经验发现与执行保护

## 发现与路由

单智能体沿用「发现技能包」开关 symphony.orchestration.experience.enabled。没有手选时，首次主模型调用前按当前会话的用户任务在本地检索，最多取 12 个可用组合。只向 Core 传递经验 ID、描述、成员及适用、排除、输入、输出和副作用摘要。技能包根与普通技能分开，成员在会话中应可见且未禁用。无合格候选、关闭发现、没有可用的新版 SDK 或提前判断失败，均继续普通按需处理。

宿主调用当前请求的模型，用 Core 的 plan(type="auto", defer_planning=True) 同时比较六种策略。提前判断限时 60 秒。普通路由保存在当前请求，后续编排工具才按需生成图。任务、可见范围、已有输入或约束变更由 Core 重新判断。澄清中断继续使用同一个路由请求 ID，回调令牌按调用轮换。显式 skill、expert 不使用普通预判结果。

## 执行与中断

1. compose_experience 只接收一个当前候选。宿主复查版本、可见性和成员状态，建立请求级执行范围。无需询问是否复用。先通过 skill_tool 读取包根 SKILL.md，随后按根流程使用声明的成员，屏蔽构图与刷新工具。模型消息和工具参数不能签发执行许可。
2. 读取根说明前发生失效时，排除所有经验，允许一次普通重判。开始执行后，工具前后检查状态。发现异常或版本变化即停止后续步骤，不重新编排。停止信息包含已完成的调用、停止位置及可确定的错误码。只从成功的 write_file 和 edit_file 结构化回执中摘取可展示的文件路径，最多保留最近 12 个，不回显命令、原文或原始报错。
3. 权限中断沿用宿主审批与恢复，不视作成员执行失败。无法恢复已有执行范围时关闭该执行路径。新请求不继承旧请求的执行许可或停止状态。
4. 手选单个包按原有流程执行。手选多包或与普通技能混选可保留交互选择与放弃分支。未选中的包只能读取摘要。经验沉淀、创建与安装确认不在自动复用流程内。

## 图演化提交

执行结束时，计划图或执行图至少一方携带 `graph_snapshot`，宿主才向 Core 提交图观测。快照内容仍由 Core 校验。首次发布技能图之前，已安装的编排经验可直接执行。两侧均缺少快照时跳过当次观测和证据归属查询，不为写入观测补建图或读取任务结束时的版本。Flow 仍按原生命周期恢复候选。

## 语言与兼容

执行提示和失败回执按当前回合语言读取中英文资源。路由策略、技能 ID 及停止原因码不参与翻译。锁定的 Core 提供 RoutingExperience 和 PreparedRoute，旧 SDK 环境只保留手选与普通按需编排。
