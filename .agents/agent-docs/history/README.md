---
id: document-governance-history-index
title: 历史来源定位与已知缺口
type: reference
author: henry hu
modules: []
files: []
---

# 历史来源定位与已知缺口

这里只保留仍被现行资料引用的来源定位及重要缺口，不存逐文件全文快照或恢复载荷，也不作为现行规则加载。当前规范见 [历史证据与版本追溯](../../skills/jw-design/references/document-metadata.md#历史证据与版本追溯)。

已有可核验 Git 来源的记录优先从所列版本与原路径查阅；其余原稿及撤回前完整导航已按原字节保存在仓外备份 `history-policy-cleanup-20261204/before.zip`，条目以前缀 `swarm-final/` 加下列原路径定位。完整来源清单及指纹在同次仓外 inventory.json / before-state.json 中。备份不是仓库公开附件，协作者仅凭仓库无法取得这些未入 Git 的原稿，需另行取得备份；不把本地备份描述成已经公开发布的原文。

每项 SHA256 是撤回前历史记录文件的字节指纹，不冒充其引用原稿的指纹；原稿内部的来源、已有 ID、日期、作者及验证结论保留在 Git 或备份中。下述缺口沿用原记录当时的查证范围，不表示本轮重新验证了业务实现或历史验收。

<a id="source-58d850dbea5c"></a>

### 文档规范历史记录索引

- 原入口：`.agents/agent-docs/history/document-governance/README.md`；SHA256：`5b70590bc86275d9631c6e1fb15c8cb7ad91fd72960c4987590f5858c2daf66c`。
- 当前定位：上述仓外备份条目 `swarm-final/.agents/agent-docs/history/document-governance/README.md`；未确认可直接取得的 Git 原稿，不以此补造来源。

<a id="source-b8a0b1898791"></a>

### 规则迁出原文：.agents/agent-docs/feature-designs/legacy-documents.md

- 原入口：`.agents/agent-docs/history/document-governance/source-agents-agent-docs-feature-designs-legacy-documents.md#source-original`；SHA256：`98ec0865212a4c681aa6c95fd81f7bc72334f7ddf5879b1061b243b15e752c76`。
- 当前定位：上述仓外备份条目 `swarm-final/.agents/agent-docs/history/document-governance/source-agents-agent-docs-feature-designs-legacy-documents.md`；未确认可直接取得的 Git 原稿，不以此补造来源。

<a id="source-12a8e0c0b611"></a>

### 规则迁出原文：.agents/agent-docs/feature-designs/migration-20261026.md

- 原入口：`.agents/agent-docs/history/document-governance/source-agents-agent-docs-feature-designs-migration-20261026.md#source-original`；SHA256：`fc9e279c3ac300a554605f86e00e774bc0a08d56b5adcf3abdf650434d6831b0`。
- 当前定位：上述仓外备份条目 `swarm-final/.agents/agent-docs/history/document-governance/source-agents-agent-docs-feature-designs-migration-20261026.md`；未确认可直接取得的 Git 原稿，不以此补造来源。

<a id="source-8ca20c3629c0"></a>

### 规则迁出原文：.agents/agent-docs/feature-designs/README.md

- 原入口：`.agents/agent-docs/history/document-governance/source-agents-agent-docs-feature-designs-readme.md#source-original`；SHA256：`a34becde2b4cf4e35b1db0f11065ee0c7b92b7ad9e4359bfb446da3c54a790e5`。
- 当前定位：上述仓外备份条目 `swarm-final/.agents/agent-docs/history/document-governance/source-agents-agent-docs-feature-designs-readme.md`；未确认可直接取得的 Git 原稿，不以此补造来源。

<a id="source-cb3a8f84c83e"></a>

### 历史引用来源：tests/unit_tests/channel/test_web_channel_jiuwenmate_stream.py

- 原入口：`.agents/agent-docs/history/develop-sync-b2e37c55e/retired-2c312ba82009541000fc.md`；SHA256：`540ba9fadc9b273fd38acf4d3fda36779e1d4f7d87e493173bfd9c1ad70c5523`。
- 当前定位：上述仓外备份条目 `swarm-final/.agents/agent-docs/history/develop-sync-b2e37c55e/retired-2c312ba82009541000fc.md`；未确认可直接取得的 Git 原稿，不以此补造来源。
- 历史代码证据：当前 develop 已无此路径；原测试源文件只作历史依据，未恢复为现行业务测试，也未宣称本次通过。
- 已核实旧测试来源：[Git 原文件](https://gitcode.com/openJiuwen/jiuwenswarm/blob/f653662bfa1212037c22ab6d22ba184e8ea0f502/tests/unit_tests/channel/test_web_channel_jiuwenmate_stream.py)。

