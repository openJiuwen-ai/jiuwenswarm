"""D19 tier 3a: the predicate rail -- an explicit instruction's mechanizable
projection is checked before the write, over data already in hand.
"""

from __future__ import annotations

import pytest

from jiuwenswarm.clouddoc.edits.result_predicates import (
    check_result_predicates,
    implied_predicates,
)


def test_shorten_refuses_a_longer_rewrite():
    """The founding example: 「剪短」 answered with a longer sentence used to land as
    applied, and only a person reading the diff could catch it.
    """
    v = check_result_predicates("把这句剪短", [("短句子。", "这是一个反而变得更长的句子。")])
    assert v and "不短于原文" in v


def test_shorten_passes_a_shorter_rewrite():
    assert check_result_predicates("把这句剪短", [("一个相当长的句子。", "短句。")]) is None


def test_shorten_skips_the_region_form():
    """The region form carries no before-image at the rail; a predicate that needs
    old must skip, never guess.
    """
    assert check_result_predicates("剪短", [(None, "任意长的内容也不判")]) is None


def test_emptied_refuses_leftover_content():
    v = check_result_predicates("把这格清空", [("原值", "还有字")])
    assert v and "非空" in v
    assert check_result_predicates("把这格清空", [("原值", "")]) is None


def test_removed_target_must_be_absent():
    v = check_result_predicates("删掉「草稿」这个词", [("初版草稿说明", "初版草稿说明 v2")])
    assert v and "草稿" in v
    assert check_result_predicates("删掉「草稿」这个词", [("初版草稿说明", "初版说明")]) is None


def test_became_target_must_be_present():
    v = check_result_predicates("改成「Q3 预算」", [("我的预算", "我的开销")])
    assert v and "Q3 预算" in v
    assert check_result_predicates("改成「Q3 预算」", [("我的预算", "Q3 预算")]) is None


def test_became_works_on_the_region_form():
    """Presence needs no before-image, so the region form is checkable."""
    v = check_result_predicates("改成「Q3 预算」", [(None, "别的东西")])
    assert v is not None
    assert check_result_predicates("改成「Q3 预算」", [(None, "Q3 预算")]) is None


def test_an_unrecognised_instruction_implies_nothing():
    """Conservatism is the rail's licence to exist: a verb outside the lexicon must
    yield no predicate, or the rail manufactures refusals from its own misreadings.
    """
    assert implied_predicates("这段话优化一下，语气正式些") == []
    assert check_result_predicates("润色", [("a", "bbbb")]) is None


def test_compound_instructions_are_held_to_every_predicate():
    v = check_result_predicates(
        "删掉「废话」，其余剪短", [("一句带废话的长长长长句", "废话没删净")]
    )
    assert v and "废话" in v, v


def test_a_negated_verb_implies_nothing():
    """"不要剪短" asks for the opposite; the rail must not refuse a rewrite for it."""
    for text in ("不要剪短这句", "别把它删掉「结论」", "无需改成「新词」", "please don't shorten it", "这里不用清空"):
        assert implied_predicates(text) == [], text
    # However far the negation sits from the verb within the clause.
    for text in ("不要把这句剪短", "别把这段剪短", "别再把这段剪短了", "千万不要把这个段落再继续精简",
                 "please don't ever shorten the opening paragraph"):
        assert implied_predicates(text) == [], text
    # A negation in an earlier clause does not reach a later verb.
    assert [label for label, _ in implied_predicates("不要动标题，把正文剪短")] == ["剪短：结果应比原文短"]


def test_shorten_with_nothing_written_is_not_a_violation():
    assert check_result_predicates("把这句剪短", []) is None


def test_removal_must_rewrite_text_that_holds_the_target():
    """A write that lands elsewhere leaves the target in the document."""
    v = check_result_predicates("删掉「旧词」", [("别的句子。", "另一句。")])
    assert v and "仍留在文档中" in v
    assert check_result_predicates("删掉「旧词」", [("含旧词的句子。", "含的句子。")]) is None
    # The region form has no before-image here: not judged.
    assert check_result_predicates("删掉「旧词」", [(None, "另一句。")]) is None


@pytest.mark.parametrize(
    "instruction",
    ["把「草稿」替换为「终稿」", "替换「草稿」为「终稿」", "把「草稿」换成「终稿」", "把「草稿」改成「终稿」"],
)
def test_replacement_holds_the_result_to_the_new_text(instruction):
    assert [label for label, _ in implied_predicates(instruction)] == ["改成「终稿」：结果应含它"]
    assert check_result_predicates(instruction, [("草稿", "终稿")]) is None
    assert check_result_predicates(instruction, [("草稿", "草稿")]) is not None


def test_replacement_naming_the_new_text_first_is_not_judged():
    """"用「终稿」替换「草稿」" must not hold the result to the old text."""
    assert implied_predicates("用「终稿」替换「草稿」") == []
    assert check_result_predicates("用「终稿」替换「草稿」", [("草稿", "终稿")]) is None


@pytest.mark.parametrize(
    "instruction",
    ["不需要把这句剪短", "不需要剪短", "没必要删掉「结论」", "用不着剪短", "未必要精简", "不应该把这段剪短"],
)
def test_every_common_negation_form_implies_nothing(instruction):
    assert implied_predicates(instruction) == []


@pytest.mark.parametrize("instruction", ["特别长的段落请剪短", "区别部分请剪短", "把别的段落剪短"])
def test_words_that_contain_bie_are_not_negations(instruction):
    assert [label for label, _ in implied_predicates(instruction)] == ["剪短：结果应比原文短"]


@pytest.mark.parametrize(
    ("instruction", "new_text"),
    [
        ("把「不需要审批」改成「需要审批」", "需要审批"),
        ("把「不用提前预约」替换为「需要提前预约」", "需要提前预约"),
        ("把「不需要」改成「需要」", "需要"),
        ("把「别，再等等」改成「现在就办」", "现在就办"),
    ],
)
def test_a_negation_inside_the_quoted_old_text_does_not_cancel_the_instruction(instruction, new_text):
    assert [label for label, _ in implied_predicates(instruction)] == [f"改成「{new_text}」：结果应含它"]
    assert check_result_predicates(instruction, [("x", "无需审批")]) is not None


def test_a_negation_outside_the_quotes_still_applies():
    assert implied_predicates("不要把「草稿」改成「终稿」") == []
    # The apostrophe in "don't" is not a quote mark: the negation survives.
    assert implied_predicates("please don't shorten the 'intro' paragraph") == []



_SHORTER = "剪短：结果应比原文短"
_EMPTIED = "清空：结果应为空"


def _removed(x):
    return f"删掉「{x}」：改写应去掉它"


def _became(x):
    return f"改成「{x}」：结果应含它"


# Phrasings people write in document comments, with the predicates each must imply.
_CORPUS = [
    ("请把这段剪短", {_SHORTER}),
    ("麻烦精简一下这一段", {_SHORTER}),
    ("帮我缩短这句话", {_SHORTER}),
    ("Please make it shorter.", {_SHORTER}),
    ("把这里清空", {_EMPTIED}),
    ("请删除“附录”", {_removed("附录")}),
    ("去掉『备注』这两个字", {_removed("备注")}),
    ("把「甲」换成「乙」", {_became("乙")}),
    ("删掉「A」，再把剩下的剪短", {_removed("A"), _SHORTER}),
    ("请勿清空", set()),
    ("这段千万别再缩短了", set()),
    ("Do not make it shorter", set()),
    ("never shorten this", set()),
    ("不能删除「签名」", set()),
    ("禁止清空此单元格", set()),
    ("标题别改；正文请精简", {_SHORTER}),
    ("别管格式。删掉「草稿」", {_removed("草稿")}),
    ("删掉「不需要」", {_removed("不需要")}),
    ("把「别忘了」改成「记得」", {_became("记得")}),
    ("把「don't」改成「do not」", {_became("do not")}),
    ("特别长，请剪短", {_SHORTER}),
    ("个别字句请精简", {_SHORTER}),
    ("别的段落不用管，这段剪短", {_SHORTER}),
    ("区别不大，删掉「重复」", {_removed("重复")}),
    ('删掉"draft"', {_removed("draft")}),
    ("改成“v2”", {_became("v2")}),
]


@pytest.mark.parametrize(("instruction", "expected"), _CORPUS)
def test_comment_phrasing_corpus(instruction, expected):
    assert {label for label, _ in implied_predicates(instruction)} == expected


# Writes that do what the comment asks and must pass (adversarial review).
_HONOURED = [
    ("把标题改成「精简版」", [("完整版", "精简版")]),  # a verb inside a quote is not asked
    ("把「清空」改成「清除」", [("清空", "清除")]),
    ("把这段清空，重新写一版", [("旧内容", "新内容")]),  # a clear followed by a rewrite
    ("清空格式", [("a", "a")]),
    ("去掉「的」，这里重复了", [("我的的书", "我的书")]),  # one occurrence of two
    ("删掉「非常」", [("我非常非常好", "我非常好")]),
    ("把日期改成「YYYY-MM-DD」格式", [("2025年1月3日", "2025-01-03")]),  # a pattern
    ("改成「我们」或「咱们」都行", [("你们", "咱们")]),  # one of several choices
    ("保持原长度，不缩短，只改错别字", [("错别子", "错别字")]),
    ("扩写一下而不是缩短", [("短", "长长长")]),
    ("不是让你剪短，是让你扩写", [("短", "长长长")]),
    ("剪短就不用了，润色一下即可", [("短", "长长长")]),  # negation after the verb
    ("Don’t shorten it, just fix the typo", [("teh", "the")]),
    ("Expand this rather than shorten it", [("a", "aaa")]),
    ("No shortening please, fix typos only", [("teh", "the")]),
    ("删掉 「 非常 」", [("我非常好", "我好")]),
    ("可不能删掉「签名」", [("签名", "签名")]),
]


@pytest.mark.parametrize(("instruction", "pairs"), _HONOURED)
def test_a_write_that_honours_the_comment_is_not_refused(instruction, pairs):
    assert check_result_predicates(instruction, pairs) is None


@pytest.mark.parametrize(
    ("instruction", "expected"),
    [
        ("把「非常」删掉", {_removed("非常")}),
        ("把「旧」改为「新」", {_became("新")}),
        ("删除所有「非常」", {_removed("非常")}),
        ("能不能精简一下", {_SHORTER}),
        ("可不可以删掉「非常」", {_removed("非常")}),
        ("请不要动第一段：把第二段剪短", {_SHORTER}),
        ("删掉「Bob's」", {_removed("Bob's")}),
    ],
)
def test_common_phrasings_imply_their_check(instruction, expected):
    assert {label for label, _ in implied_predicates(instruction)} == expected
