# B_25 已投递文件被改名后，旧卡片失效且新文件没有投递

| 项 | 值 |
| --- | --- |
| 类型 | bugfix |
| 编号 / slug | B_25 / delivered-file-rename-redelivery |
| 关联模块 | `common/tools/moved_file_lookup.py`（新增）、`common/tools/send_file_to_user.py`、`common/rails/turn_finalizer_rail.py`、`common/prompt/prompt_builder.py`、`code/prompt/code_prompt_builder.py` |
| 归档日期 | 2026-12-16 |
| 关联 spec | [[S_30]] 不变量 7 |

> 2026-12-17 更新：本记录中「系统识别改名后补发」的机制（`moved_file_lookup.py`、`find_moved_deliveries`、收尾直发）已随交付守卫迁移整体删除，改为只靠提示词约束模型用新路径重发。现状见 [[S_30]] 与 [F_06](../features/F_06_artifact-delivery-guard-migration.md)。

## 复现场景

安卓云端会话（flash）：第 1 轮生成 md 并经 `send_file_to_user` 投递。第 2 轮用户说"记住：所有文档要以时间戳为后缀做版本管理"，模型用 bash `mv` 改了已投递文件的名字，没有重新发送，只在回复里询问要不要再发。客户端没有新文件的卡片，点旧卡片时 runtime 按旧路径返回 404。

## 根因

1. 「文件发送」提示词只覆盖生成 / 修改文件后的发送，没有说明改名或移动已发送的文件会让旧卡片失效。
2. 收尾直发兜不住：候选集来自产物登记，flash / code 的产物检测按命令输出提取路径并以 mtime 过滤，`mv` 不更新 mtime，改名后的文件不会登记。deep 的基线 diff 能检出，但是否补发由核对模型判断，模型不可用时的兜底又不含 `.md`。

## 修复口径

1. 提示词（中 / 英 / code）：新版本用复制并保留原件；改名或移动后同回合用新路径重新发送；用户只要求记住命名规则时不改动已发送的文件。
2. 回合收尾按投递回执查一次：原路径已消失的文件，在原目录与工作区内找 size、mtime、sha256 都一致的文件，按新路径直接推送，不经核对模型。仍在原路径的文件顺带记下当前版本，因为产物 hook 会在投递之后改写文件（B_21 的 PPT）。

没有采用的做法：

- 拦截 bash 里的 `mv`：改名可以来自任意脚本，按命令文本识别不全。
- 给 flash 补产物检测基线：每次命令都要扫描工作区，且仍要经过核对模型。
- 逐次工具调用跟踪文件位置：能覆盖改名前后又被改写的情况，但要介入三条产物 hook 链路并治理并发扫描，复杂度与收益不成比例（检视结论）。

已知不覆盖：同一回合内改写和改名先后发生；大小写敏感文件系统上只改文件名大小写。这两种情况依赖提示词。

## 范围外

旧卡片打不开属于预期，由客户端参考 PC 端提示「文件不存在或已被移动」，不在本仓。

## 验证

`tests/unit_tests/agentserver/test_delivered_file_relocation.py`：`test_renamed_markdown_is_resent_without_asking_the_model` 复现线上场景，其余覆盖匹配口径、误判防护、失败回合顺延和与模型自行重发的去重。

`test_new_file_with_the_same_attributes_is_not_a_moved_file` 对应开发中 CI 发现的误判：早期实现按 inode 与 mtime 匹配，Linux 上删除已投递的空文件后新建空文件会被当成改名。
