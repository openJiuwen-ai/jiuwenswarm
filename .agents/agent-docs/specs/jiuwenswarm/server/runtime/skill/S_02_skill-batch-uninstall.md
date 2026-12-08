---
id: S_02_skill-batch-uninstall
title: 技能批量卸载规约
type: S
author: william9200000
author_email: wangchen309@h-partners.com
modules: [jiuwenswarm/server/runtime/skill, jiuwenswarm/channels/web/frontend, jiuwenswarm/extensions/runtime_management_extension]
files: [jiuwenswarm/server/runtime/skill/skill_manager.py, jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py, jiuwenswarm/channels/web/frontend/src/components/SkillPanel/index.tsx]
---

# 技能批量卸载规约

## 范围 / 边界

本规约描述 `skills.uninstall_batch` 的当前契约。单条 `skills.uninstall` 的路径、参数和成功条件不在这里改变。详情页、技能广场和 TUI 不提供批量卸载。

## 不变量

1. 请求结构、字段类型或去重后的数量不合法时，不删除任何技能。
2. 合法请求按项调用现有卸载。某一项只有在现有卸载成功，或满足下面的「随包消失」条件时，才记为成功。
3. 目录删除失败时，该项账本保留，同批其他项继续。
4. 内置技能和预置技能在批量中仍然不可卸载。
5. 一次请求去重后最多 50 项。重复的 `(name, origin)` 只处理一次。`local` 和 `project` 与省略 `origin` 算同一身份。`local` 和 `project` 与省略 `origin` 算同一身份。

## 接口契约

方法名 `skills.uninstall_batch`。企业与开源 HTTP 都是 `POST /skills/actions/uninstall-batch`，名称在正文 `items` 中，不放进 URL 路径。

`items` 必须是对象数组。每项 `name` 是非空字符串。`origin` 可省略；出现时必须是字符串，空白视为省略。去重后为空返回 `invalid_params`，超过 50 项返回 `batch_too_large`。这两种结果的 `results` 为空。

`origin` 为 `local` 或 `project` 时与省略相同，只按名称删除。这两个值是共享占位，不是唯一安装身份；`local:名称` 这类带前缀的值仍是精确来源。其余非空 `origin` 按名称加 origin 定位，定位不到则该项为 `not_found`，不改按名称删除另一条同名技能。

处理顺序是先卸载技能包，再卸载其余项。结果数组保持去重后的请求顺序。整单 `success` 仅在每一项都成功时为 true。部分失败仍返回全部 `results`。

「随包消失」：删除前解析到的目录位于某个技能包目录之内，该包在同一次请求中卸载成功，并且该项随后返回未找到。这时该项改为成功，`removed_with_pack` 为 true。只被包点名、目录在包外面的成员不走这条改写，而是在包卸掉后按普通卸载删除。

至少一项成功时，服务端按单条卸载成功的方式轻量刷新技能轨，不因此重建整个 agent。

## 与其它 spec 的关系

内置目录的安装与升级见 `S_01_builtin-catalog`。本规约不改变内置目录的补齐和迁移。
