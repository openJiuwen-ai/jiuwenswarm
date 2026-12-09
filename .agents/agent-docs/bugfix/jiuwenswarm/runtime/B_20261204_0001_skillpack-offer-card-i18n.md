---
id: B_20261204_0001_skillpack-offer-card-i18n
title: 修复技能包推荐确认卡片文案未国际化
type: B
author: yuanyujie1993
author_email: yuanyujie@huawei.com
modules:
  - jiuwenswarm/runtime/symphony
  - jiuwenswarm/common/i18n
files:
  - jiuwenswarm/runtime/symphony/service.py
  - jiuwenswarm/common/i18n/catalog/zh.yaml
  - jiuwenswarm/common/i18n/catalog/en.yaml
  - tests/unit_tests/symphony/test_experience_flow.py
designs: []
design_note: 按根 AGENTS.md 国际化约定把既有确认卡片文案接入 AgentServer i18n 词表，中文文案逐字不变，协议字段不变。
---

# 修复技能包推荐确认卡片文案未国际化

## 现象与根因

英文界面用户开启 SkillPack 经验沉淀后，执行结束时推送的“发现可复用的技能包”确认卡片（`chat.ask_user_question`）全部是中文：标题、正文、“创建技能包 / 暂不创建”两个选项及说明，以及评审通过后追加的“检查结果 / 风险与权限 / 执行说明”段落。前端按通用 ask_user 卡片原样渲染这些字段，不做翻译。

根因是 `jiuwenswarm/runtime/symphony/service.py` 的 `_candidate_question` 与 `_notify_candidate` 直接写死中文字面量，没有经过 `jiuwenswarm.common.i18n.t`，函数也不接收语言。

## 修复决策

- `_candidate_question` 新增 `language` 参数（缺省时调用 `resolve_preferred_language()`），所有展示文案改为 `t("symphony.skillpack_offer.*", language=language)`。
- `_notify_candidate` 调用一次 `resolve_preferred_language()`（与同文件编排语言的解析方式一致，只调用不修改企业代码），并用同一语言渲染追加段落。
- `common/i18n/catalog/zh.yaml`、`en.yaml` 同步新增 17 个键；中文值与原字面量逐字一致，中文用户看到的卡片不变。
- 选项 `value`（`install` / `defer`）、`evolution_meta`、`skillpack_candidate` 等协议字段不变，前端无需改动。预览里的 `risk` 字段不由前端渲染，且会随确认记录持久化，本次不改。

## 回归证据

新增 6 项单元测试：`en` 与无法识别的语言下卡片标题、正文、选项全部为英文且不含中日韩字符；`cn` 下兜底文案与原中文逐字一致；缺省语言跟随 `resolve_preferred_language()`；评审后追加段落在英文下为英文、在中文下与原文逐字一致。在 `96e734d91` 上，英文相关的 4 项因文案为中文而失败，`test_candidate_question_chinese_fallback_copy_is_unchanged` 因基线 `_candidate_question` 没有 `language` 参数而失败；只有 `test_reviewed_offer_sections_keep_chinese_copy` 在修复前后均通过，证明评审后追加的中文段落逐字不变。修复后 6 项全部通过。Symphony 单元测试与 `tests/unit_tests/common/test_i18n_*.py` 全部通过；N3-04 spike 修复后退出码为 0。
