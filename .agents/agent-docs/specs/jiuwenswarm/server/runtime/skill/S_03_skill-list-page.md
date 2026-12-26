---
id: S_03_skill-list-page
title: 技能列表分页查询规约
type: S
author: william9200000
author_email: wangchen309@h-partners.com
modules: [jiuwenswarm/server/runtime/skill, jiuwenswarm/extensions/runtime_management_extension, jiuwenswarm/channels/web/frontend]
files: [jiuwenswarm/server/runtime/skill/skill_manager.py, jiuwenswarm/extensions/runtime_management_extension/pod_rest_map.py, jiuwenswarm/channels/web/frontend/src/services/webHttpClient.ts]
---

# 技能列表分页查询规约

## 范围 / 边界

本规约描述 `skills.list_page` 的当前契约。`skills.list` 仍返回全量 `skills`，并继续按自己的参数刷新市场仓库和附带 `plugins`。页面、TUI 和 IM 仍调用 `skills.list`。

## 不变量

1. 查询参数不合法时不扫描技能目录。
2. 参数合法时，候选集与同一次不刷新市场的 `skills.list` 相同。企业版仍不包含未安装市场技能和包内未安装内置技能。
3. 来源、类型和关键字同时生效。`total` 是筛选后的总数，`skills` 只包含当前页。
4. 同一筛选条件下，按页拼接等于排序后的完整结果。
5. 成功时的技能对象与 `skills.list` 的单项结构相同。响应不包含 `plugins`。

## 接口契约

方法名 `skills.list_page`。HTTP 为 `GET /skills/query`。`GET /skills` 仍是 `skills.list`。

`page` 从 1 开始，默认 1。`page_size` 默认 20，范围 1 到 100。两者接受整数，也接受只含数字的字符串。布尔、小数和其他类型拒绝。超过 18 位的数字字符串拒绝。

`query` 是字符串。空白表示不搜索，去掉首尾空白后最长 200。匹配 `name`、`display_name`、`description` 的大小写不敏感子串。

`skill_type` 可省略，或为 `skill`、`swarm_skill`、`multimodal_skill`、`skillpack`。`skill` 同时匹配空类型。`source` 可省略，或为 `builtin`、`prebuilt`、`local`、`user`，判定与「我的技能」页签相同。`sort` 只能省略或为 `name`。`order` 为 `asc` 或 `desc`，默认升序。排序键是非空展示名，否则 `name`，再比较 `name`、`origin`、`path`。

`session_id`、`service_id`、`agent_id`、未知字段、`refresh_marketplaces` 和 `with_installed` 被忽略。后两者不触发市场刷新，也不返回插件。

非法参数抛出 `invalid_params`。超出末页时 `skills` 为空，`total` 不变。本接口不重建 agent，也不刷新技能轨。

## 与其它 spec 的关系

内置目录的安装与升级见 `S_01_builtin-catalog`。批量卸载见 `S_02_skill-batch-uninstall`。
