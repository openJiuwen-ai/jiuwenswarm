---
id: B_20261207_1111_batch-shared-origin
title: 批量卸载把共享 local 来源当成唯一身份
type: B
author: william9200000
author_email: wangchen309@h-partners.com
designs:
  - D-20261204-1016-my-skills-batch-uninstall
modules:
  - jiuwenswarm/server/runtime/skill
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - tests/unit_tests/agentserver/test_skill_uninstall_batch.py
---

# 批量卸载把共享 local 来源当成唯一身份

## 现象与影响

开源版把手动放进技能目录、尚未登记的技能统一写成 `origin=local`。列表会把这个值带到卡片上，批量卸载只要 `origin` 非空就原样提交。账里有两条及以上 `origin` 为 `local` 的技能时，服务端按来源字符串要求全库唯一，于是每一条都返回 `not_found`，目录仍在。只勾选其中一条也一样。单条卸载不传 `origin`，按名称可以删除。企业版使用 `local:{目录名}`，不受影响。

## 关联设计与当前契约

这是 `D-20261204-1016-my-skills-batch-uninstall` 的定位修正。原契约把非空 `origin` 都当作安装身份。`local` 和 `project` 在现有账本里是共享占位，不是唯一身份。`S_02_skill-batch-uninstall` 已改为：这两个值与省略 `origin` 相同，只按名称删除；`local:名称` 仍按精确来源定位。

## 根因与修复决策

`_find_web_uninstall_installation` 在 `origin` 非空时先收集所有来源相同的记录，多于一条就返回找不到，不再看名称。开源未纳管技能共用 `local`，所以批量路径进不去按名称删除的分支。

批量准备、目录解析和执行都改用 `_batch_lookup_origin`：`local` 与 `project` 视为未传 `origin`，去重也与省略来源合并。结果里的 `origin` 仍回显请求原文。带前缀的来源和其他真实来源继续按名称加来源定位，定位失败不改删同名的另一条。

没有改前端组包。列表和其他调用方都会带回 `origin=local`，只在页面上省略这个字段修不掉接口。也没有把单条 `skills.uninstall` 改成同样忽略这两个值；单条页面本来就不传 `origin`。

## 回归证据与适用范围

候选是当前工作区。Windows 上用仓库 `.venv` 运行 `tests/unit_tests/agentserver/test_skill_uninstall_batch.py --no-cov`，15 项通过。覆盖两条共享 `local`、两条共享 `project`、`local` 与省略来源去重、`local:名称` 仍精确匹配，以及原有同名不同来源只删命中项。未跑前端页面，也未跑全量测试。

## 防错模式与资料同步

契约写在 `S_02_skill-batch-uninstall`。中英文调用说明同步了占位来源的语义。

## 遗留与后续

无。
