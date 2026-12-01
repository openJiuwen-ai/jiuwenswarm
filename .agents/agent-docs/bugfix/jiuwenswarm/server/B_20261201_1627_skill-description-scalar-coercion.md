---
id: B_20261201_1627_skill-description-scalar-coercion
title: 技能 description 为 YAML 对象时前端渲染崩溃
type: B
author: gunner_beat
author_email: gunner_heart@163.com
modules:
  - jiuwenswarm/server/runtime/skill
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel
files:
  - jiuwenswarm/server/runtime/skill/skill_manager.py
  - jiuwenswarm/channels/web/frontend/src/components/ChatPanel/InputArea.tsx
  - tests/unit_tests/agentserver/test_skill_md_scalar_coercion.py
designs: []
design_note: 对 SKILL.md frontmatter 解析契约的坏数据防御补齐，无跨模块契约变化，无独立设计。
---

# 技能 description 为 YAML 对象时前端渲染崩溃

## 现象与影响

SKILL.md 的 frontmatter 标量字段被写成 YAML mapping（如
`description:\n  TODO: ...`）时，`yaml.safe_load` 解析成 dict 后被
`skills.list` 原样下发，前端输入栏技能选择列表直接渲染
`{item.description}`，触发 React error #31（Objects are not valid as a
React child），对话界面技能建议列表崩溃。

可达性复核（基线 785046ef9）：手动拷入 skills 目录的技能经
`_register_unmanaged_local_skills` 登记时只记 name/origin/source，不校验
frontmatter 字段类型，坏数据技能可正常进入列表；`_scan_one_skill_dir`
对 `read_metadata` 返回的 meta 仅剔除 body，标量字段原样保留。

## 根因与修复决策

`_parse_skill_md_uncached` 对 frontmatter 标量字段（name/description/
version/author/display_name）不做类型规整：str 原样，dict/list/int 等
也原样进 meta；消费端（列表下发、前端渲染与搜索过滤）均假设其为字符串。

修复分两层：

1. 解析层源头规整（主防御）：新增 `SkillManager._coerce_scalar`——str
   原样；dict/list/None 收敛为空串（mapping/list 形态的描述无单一可还原
   文本，丢弃优于下发坏数据，显示端回落到「暂无描述」）；其余标量经
   `str()`。`_parse_skill_md_uncached` 在默认字段填充处统一过规整，name
   非 str 时回落文件名 stem，全链（列表/详情/校验）受益。
2. 前端数据入口兜底（防御纵深）：`InputArea` 收到 `skills.list` 后在
   过滤前对 name/display_name/description/source 做类型规整，渲染与
   搜索过滤双重防护；先规整再过滤，保证过滤链不因非字符串字段抛
   TypeError。

拒绝的方案：仅在渲染点包 `String()`——只防崩溃不防搜索过滤链，且
skills.list 还有 SkillPickerDrawer/SkillPanel 等多个消费方，源头规整
一次覆盖全部。

## 回归证据与适用范围

环境为 Windows、Node 24、仓库 .venv（uv sync 至 pyproject 锁定依赖）、
前端目录 npm ci 后执行；pytest 按 `JIUWENSWARM_DATA_LAYOUT=legacy` 跳过
数据根迁移（本机无符号链接权限，与本次修复无关）：

```text
python -m pytest tests/unit_tests/agentserver/test_skill_md_scalar_coercion.py --no-cov -p no:cacheprovider
# 基线代码：5 failed, 1 passed（mapping/list/int 原样下发断言转红）
# 修复代码：6 passed
python -m pytest tests/unit_tests/agentserver/test_skills_import_upload_and_knowledge.py tests/unit_tests/agentserver/test_skill_manager_skill_display.py --no-cov -p no:cacheprovider
# 198 passed（既有技能回归无破坏）
npm run build  # tsc + vite 通过
```

适用范围：SKILL.md frontmatter 标量字段的坏数据防御；不改变合法
SKILL.md 的解析结果与技能列表契约。
