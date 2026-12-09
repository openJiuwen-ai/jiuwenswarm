---
id: B_20261209_1655_my-expert-todo-display-name
title: 我的专家出现 agent-creator TODO 骨架展示名
type: B
author: whds5279
author_email: 2755136018@qq.com
modules:
  - jiuwenswarm/server/runtime
files:
  - jiuwenswarm/server/runtime/extension_package_manager.py
  - tests/unit_tests/server/extensions/test_extension_package_hub.py
designs: []
design_note: 产品确认「我的专家」与「我的插件」同边界（仅已安装）；无独立 D，依据现有市场列表契约与 B_20261116_1701。
---

# 我的专家出现 agent-creator TODO 骨架展示名

## 现象与影响

企业版用户面「专家 → 我的专家 → 专家」出现卡片展示名 / 标签 / 描述均为
`[TODO: 中文展示名]` 等 agent-creator 骨架占位。
包身份示例：`id=industry-research-analyst`，`source=local`，`installed=true`，
manifest / persona 仍为 `init_template.py` 未填完状态。前端仅透传 `displayName`，无硬编码 TODO。

## 关联设计与当前契约

无独立 D。对齐 `B_20261116_1701_my-plugin-installed-only`：当时仅收紧插件 `mine`，
明确「专家、专家团原不在范围内」；本次把专家与专家团纳入同一「我的 = 已安装」边界。
agent-creator 规范（`manifest-spec.md` / `register_template.py`）要求填充后不得残留 `[TODO]`。

## 根因与修复决策

1. `_apply_list_source_filter` 对 `filter=mine`：插件仅 `installed`；专家 / 专家团额外把
   `source == "local"` 未安装草稿混入「我的」。
2. 存在不经 `register_template.py` 的 install / marketplace upsert 路径，可把仍含 `[TODO`
   的包标成 `installed=true`。

采纳：

- **A**：专家与专家团 `mine` 与插件一致，仅返回 `installed`。
- **B**：`install_agent_template` 与 `upsert_agent_template_marketplace_entry(..., installed=True)`
  读取目标包 `manifest.json`，序列化文本含 `[TODO` 则拒绝（文案与 `register_template.py` 对齐）。

拒绝：前端按展示名隐藏 TODO（掩盖脏数据）。

## 回归证据与适用范围

分支：`fix/issue-8007-my-expert-todo-display-name`（自 `origin/develop`）。

```bash
JIUWENSWARM_DATA_LAYOUT=legacy ./.venv/Scripts/python.exe -m pytest \
  tests/unit_tests/server/extensions/test_extension_package_hub.py \
  -k "mine or rejects_agent_template_manifest_with_todo" -o addopts='' -q
```

结果：**12 passed**（含插件 mine 回归、全 kind mine 仅 installed、专家未安装 TODO 草稿不进 mine、
含 TODO 无法 upsert/install 为 installed）。未跑节点联调。

## 防错模式与资料同步

「我的」列表归属一律以 marketplace 安装记录为准，发现 local 目录不等于已安装可用资产。
安装登记与 creator 脚本共用同一 `[TODO` 子串门禁。本记录为实施归档；索引由
`sync_documents.py` 刷新。

## 遗留与后续

节点 / 目标命名空间联调：仅 init 未 register 的草稿不可见；补全 register 后可见真名；
install 含 TODO 失败文案可读（未在本机验证）。
