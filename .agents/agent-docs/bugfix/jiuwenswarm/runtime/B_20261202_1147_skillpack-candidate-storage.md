---
id: B_20261202_1147_skillpack-candidate-storage
title: 修复个人版 SkillPack 候选重复落盘
type: B
author: lin-xiaoyu
author_email: xiaoyu.lin.work@outlook.com
modules:
  - jiuwenswarm/runtime/symphony
files:
  - jiuwenswarm/runtime/symphony/service.py
  - jiuwenswarm/runtime/symphony/skillpack_candidates.py
  - tests/unit_tests/symphony/test_skillpack_tool.py
  - tests/unit_tests/symphony/test_skillpack_created_dedup.py
designs: []
design_note: 本次根据已确认的 SkillPack 修复计划调整宿主侧候选存储与确认回放。
---

# 修复个人版 SkillPack 候选重复落盘

## 现象与根因

`26acdadda` 按会话建立候选目录。`0a2c720fc` 让个人版 Web 的匿名会话可以读取同一工作区的执行证据，多个会话仍会分别将同一证据沉淀为草稿。临时工作区复现中，一条有效证据经四个会话查询产生四份草稿。无匹配证据时，提前构造的候选存储会留下空目录。

## 修复决策

个人版 Web 的匿名会话默认按已有的可信工作区身份查找候选目录。显式会话和轨迹过滤沿用原有范围。首次打开候选目录前先筛选证据，Core 启动时复用这次筛选结果完成初次空值检查，后续校验重新读取证据。

确认的证据范围和发起会话仍由旧身份键校验。新确认写入候选目录键，共享目录以按请求持久化的安装回执判断当前会话是否完成。升级前的确认依照原目录读写回执。已安装的等价包继续由技能库存识别，新候选从原始证据沉淀。

## 回归证据

基于 Swarm `ca15f566e` 和锁定的 Core `5eba664c4`，macOS 上两条回归在修复前分别复现重复草稿与空目录。修复后，Symphony 单元测试及 AgentServer 编排确认、SkillPack 安装与路由回归共 690 项通过。用旧数据布局另跑 7 项通过。覆盖四个会话和服务重启、达标评审、证据隔离、旧确认安装与已安装回执回放。中英文 Symphony 使用文档同步了候选与确认范围。Windows 桌面现场待验证。
