# 原生 HTML 图注不可选区改写（B_23）

## 元信息

| 项 | 值 |
|---|---|
| 类型 | bugfix |
| 编号 / slug | B_23 / html-caption-unsupported-rewrite |
| 关联模块 | `jiuwenswarm/agents/harness/common/tools/deepresearch_plugin`（`conversion_utils.py`、`report_bundle.py`） |
| 关联 spec | [[S_26]]（主 Agent 报告登记与选区改写） |
| 修复日期 | 2026-12-15 |
| 关联仓库 | RelayClaw 侧配套改动：`office-claw-skills/deepresearch/SKILL.md` 图注格式规则 |

## 复现场景

深度研究交付的报告在 OfficeAce 预览中打开后，选中图片下方图注、图表标题或结论区文字，改写工具栏不弹出；同一报告的正文段落选区改写正常。RelayClaw 前端源码映射（`deepresearch-rewrite-source-map.ts`）与 JiuwenSwarm 后端改写映射（`markdown_rewrite_map.py`）都把 HTML 块整段登记为不可改写区域（unsupportedRegion / `html_block`），选区与这些区域重叠即被拒绝。

## 根因

报告生成器在每张图片下方用原生 HTML 书写图注（`<div class="figure-caption" markdown="1">…</div>`，部分整体包在 `<div style="text-align:center">` 里，历史输出还有 `<font size="2">…</font>` 加 `<sup class="citation">` 的形状）。选区改写引擎的源码映射解析器只支持纯 Markdown 结构，凡包含原生 HTML 的段落整块不可改写；图注、包在 HTML 里的标题与结论因此无法触发工具栏。

## 修复口径

- **交付正文归一化（引擎路径）**：`build_report_bundle` 在图表占位符改写后调用 `normalize_caption_blocks_to_markdown`（`conversion_utils.py`），把已知 HTML 图注形状归一化为紧跟图表的普通 Markdown 段落，`<sup class="citation">` 引用还原为 `[[N]](url)` Markdown 链接。映射两侧零改动即可获得选区改写能力。
- **幂等与保守降级**：归一化重复执行无变化；center / figure-caption 容器内若嵌套内联白名单（br/sup/a/em/strong 等）之外的任意 HTML 块级标签（table/figure/p/section/div 等），整块原样保留——宁可保持不可改写的旧行为，也不破坏正文结构（CR-12665-002：初版仅检测 div，table 等块级标签被静默剥标签破坏行列）；4 列以上深缩进、围栏代码块内的 HTML 图注样例同样原样保留。
- **HTML 产物样式保留（转换侧）**：`preprocess_markdown_text` 新增 `markdown_captions_to_figure_divs`，把紧跟图片段落的单行短段落还原为 `figure-caption` div——与归一化互逆，HTML/DOCX 转换链路的图注样式不变。误判上限是 HTML 产物里一次样式差异，不影响语义。
- **主 Agent 路径（技能指示）**：RelayClaw `deepresearch/SKILL.md` 增加图注格式规则——图注用纯 Markdown 段落书写、引用用 Markdown 链接、禁止 HTML 标签。模型偶发不遵守时该图注维持不可改写（沿旧降级，不阻断交付）。
- **快照与版本不受影响**：`final-result` 快照保留 SDK 原始输出；`content_sha256` 哈希归一化后的交付字节，登记/改写校验链自洽。主 Agent 登记路径不经 `build_report_bundle`，N2「登记保留正文精确字节」不变。

## 防错模式

选区改写的支持范围由前后端两份映射逐字节对齐决定，新增可改写结构必须同时改两侧解析器（markdown-it 与 remark）——这是高风险同步点。本修复反其道而行：把交付正文收敛进映射已支持的结构（纯 Markdown 段落 + Markdown 引用链接），而非扩映射边界。同类「交付物格式超出消费端支持范围」的问题优先考虑源侧归一化，映射扩展只作兜底。

## 验证

- `tests/unit_tests/agentserver/test_deepresearch_caption_normalization.py`：三种 HTML 图注形状归一化后无 `html_block` 残留且图注文本出现在可改写 slot；幂等；纯 Markdown 原样返回；围栏代码/嵌套 div/深缩进原样保留；空图注块移除；HTML 转换侧还原互逆。
- 回归：`test_deepresearch_report_bundle.py`（引擎发布链内容）与 S_26 边界用例（登记/改写）不回退。
