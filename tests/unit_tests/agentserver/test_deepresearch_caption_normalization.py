# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""B_23：原生 HTML 图注归一化为可改写 Markdown 段落的行为测试。

复现口径：报告生成器在图片下方用原生 HTML 书写图注（figure-caption
div / center 包裹 / legacy font 行），选区改写的前后端源码映射都把
HTML 块登记为不可改写区域，图注、图表标题与结论因此整块无法选区
改写。发布链路在 `build_report_bundle` 里调用
`normalize_caption_blocks_to_markdown` 归一化交付正文；这里验证
归一化产物的形状、幂等性与「落进改写映射支持范围」的硬约束。
"""

from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin.conversion_utils import (
    markdown_captions_to_figure_divs,
    normalize_caption_blocks_to_markdown,
)
from jiuwenswarm.agents.harness.common.tools.deepresearch_plugin.markdown_rewrite_map import (
    build_rewrite_map,
)

CAPTION_DIV_SOURCE = """# 标题

正文第一段。

![销售趋势](charts/chart-1.png)

<div class="figure-caption" markdown="1">
图 1：销售趋势 <sup class="citation"><a href="https://example.com/a" target="_blank">[1]</a></sup>
</div>

结论段落。
"""

CENTER_WRAPPED_SOURCE = """正文引入。

<div style="text-align:center">

![对比](charts/chart-2.png)

图 2：中心包裹的图注

</div>

尾部结论。
"""

LEGACY_FONT_SOURCE = """![渠道占比](charts/chart-3.png)
<font size="2">图 3：旧式图注</font><sup class="citation"><a href="https://example.com/b">[2]</a></sup>
"""


def _unit_texts(markdown: str) -> list[str]:
    return [slot.text for unit in build_rewrite_map(markdown).units for slot in unit.slots]


def _assert_no_html_block(markdown: str) -> None:
    html_regions = [
        region
        for region in build_rewrite_map(markdown).unsupported_regions
        if region.kind == "html_block"
    ]
    assert html_regions == []


def test_caption_div_becomes_rewritable_markdown_paragraph():
    normalized = normalize_caption_blocks_to_markdown(CAPTION_DIV_SOURCE)
    _assert_no_html_block(normalized)

    assert "图 1：销售趋势 [[1]](https://example.com/a)" in normalized
    assert "<div" not in normalized and "</div>" not in normalized
    assert "<sup" not in normalized

    slots = _unit_texts(normalized)
    assert any("图 1：销售趋势" in text for text in slots), slots


def test_center_wrapped_block_is_unwrapped_to_image_and_caption():
    normalized = normalize_caption_blocks_to_markdown(CENTER_WRAPPED_SOURCE)
    _assert_no_html_block(normalized)

    assert "![对比](charts/chart-2.png)" in normalized
    assert "图 2：中心包裹的图注" in _unit_texts(normalized)


def test_legacy_font_caption_line_becomes_rewritable_markdown():
    normalized = normalize_caption_blocks_to_markdown(LEGACY_FONT_SOURCE)
    _assert_no_html_block(normalized)

    assert "图 3：旧式图注[[2]](https://example.com/b)" in normalized
    assert "<font" not in normalized


def test_normalization_is_idempotent():
    for source in (
        CAPTION_DIV_SOURCE,
        CENTER_WRAPPED_SOURCE,
        LEGACY_FONT_SOURCE,
    ):
        once = normalize_caption_blocks_to_markdown(source)
        assert normalize_caption_blocks_to_markdown(once) == once


def test_plain_markdown_without_html_is_returned_unchanged():
    plain = "# 标题\n\n正文。\n\n![图](charts/c.png)\n\n图 1：纯 Markdown 图注\n"
    assert normalize_caption_blocks_to_markdown(plain) == plain


def test_fenced_code_samples_are_not_normalized():
    fenced = (
        "# 标题\n\n```html\n"
        '<div class="figure-caption" markdown="1">代码示例里的图注</div>\n'
        "```\n\n正文。\n"
    )
    normalized = normalize_caption_blocks_to_markdown(fenced)
    assert '<div class="figure-caption" markdown="1">代码示例里的图注</div>' in normalized


def test_nested_center_div_is_preserved_unchanged():
    nested = (
        '<div style="text-align:center">\n'
        '<div class="other">嵌套结构</div>\n'
        "</div>\n"
    )
    assert normalize_caption_blocks_to_markdown(nested) == nested


def test_center_wrapped_table_is_preserved_unchanged():
    """center 包裹的表格等块级结构必须原样保留，不能被剥标签破坏行列。"""
    source = (
        '<div style="text-align:center">\n'
        "<table>\n"
        "<tr><td>指标A</td><td>指标B</td></tr>\n"
        "<tr><td>100</td><td>200</td></tr>\n"
        "</table>\n"
        "</div>\n"
    )
    normalized = normalize_caption_blocks_to_markdown(source)
    assert normalized == source
    assert "<table>" in normalized and "<td>指标A</td>" in normalized


def test_caption_div_with_block_tag_is_preserved_unchanged():
    """figure-caption div 内若含块级标签同样原样保留。"""
    source = (
        '<div class="figure-caption" markdown="1">\n'
        "<table><tr><td>不应被破坏</td></tr></table>\n"
        "</div>\n"
    )
    assert normalize_caption_blocks_to_markdown(source) == source


def test_caption_div_with_only_inline_tags_is_normalized():
    """仅含白名单内联标签（sup/a/em 等）的图注正常归一化，不被误判为块级。"""
    source = (
        '![图](charts/c.png)\n\n'
        '<div class="figure-caption" markdown="1">\n'
        '图 1：<em>强调</em>说明 <sup class="citation"><a href="https://example.com/x">[1]</a></sup>\n'
        "</div>\n"
    )
    normalized = normalize_caption_blocks_to_markdown(source)
    _assert_no_html_block(normalized)
    assert "图 1：强调说明 [[1]](https://example.com/x)" in normalized


def test_deep_indent_blocks_are_preserved_unchanged():
    indented = "    <div class=\"figure-caption\" markdown=\"1\">深缩进图注</div>\n"
    assert normalize_caption_blocks_to_markdown(indented) == indented


def test_empty_caption_block_is_removed():
    source = "![图](charts/c.png)\n\n<div class=\"figure-caption\" markdown=\"1\">\n</div>\n\n正文。\n"
    normalized = normalize_caption_blocks_to_markdown(source)
    _assert_no_html_block(normalized)
    assert "<div" not in normalized


def test_markdown_caption_paragraph_is_restored_for_html_conversion():
    source = "![销售趋势](charts/chart-1.png)\n\n图 1：销售趋势\n\n正文继续。\n"
    restored = markdown_captions_to_figure_divs(source)
    assert '<div class="figure-caption" markdown="1">' in restored
    assert "图 1：销售趋势" in restored
    # 图片后的普通多行正文段落不受还原影响
    multi = "![图](charts/c.png)\n\n正文第一行\n正文第二行\n"
    assert markdown_captions_to_figure_divs(multi) == multi
