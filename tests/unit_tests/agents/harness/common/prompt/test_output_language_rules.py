"""Response templates follow the actual host language and source contracts."""

import pytest

from jiuwenswarm.agents.harness.common.prompt.prompt_builder import _input_prompt, _output_prompt


@pytest.mark.parametrize(
    ("language", "hard", "follow", "thinking", "forbidden", "retired"),
    [
        (
            "cn",
            "为 `zh` / `en` 时用该语种，不要跟随 `content`",
            (
                "字段缺省等同于 `auto`",
                "本轮用户指令的语言",
                "材料不决定回复语言",
            ),
            "思考与推理不必与最终回复使用同一语言",
            "可见推理与回复同语",
            (
                "跟随用户正文的语言",
                "为 `auto` 时跟随 `content`",
            ),
        ),
        (
            "en",
            "For `zh` / `en`, use that language and do not follow `content`",
            (
                "an absent field means `auto`",
                "language of the user's instruction on this turn",
                "does not set the reply language",
            ),
            "Reasoning need not use the same language as the final reply",
            "Match visible reasoning",
            (
                "follow the language of the user's message",
                "When it is `auto`, follow `content`",
            ),
        ),
    ],
)
def test_response_language_is_an_envelope_hard_constraint(
    language, hard, follow, thinking, forbidden, retired,
):
    body = _output_prompt(language).render(language)
    assert hard in body
    assert all(piece in body for piece in follow)
    assert thinking in body
    assert forbidden not in body
    assert all(piece not in body for piece in retired)


@pytest.mark.parametrize("language", ["cn", "en"])
def test_sections_contain_one_language_and_no_sample_envelope(language):
    incoming = _input_prompt(language)
    outgoing = _output_prompt(language)
    assert incoming.name == "message_sources_and_authority"
    assert outgoing.name == "response_delivery"
    assert list(incoming.content) == list(outgoing.content) == [language]
    assert "```json" not in incoming.render(language)
    assert "content" in incoming.render(language)


@pytest.mark.parametrize("language", ["zh", "ZH", "EN", "zh-CN", "en-US", "", None])
def test_section_builders_normalize_language_before_branching(language):
    assert "# 输出\n" in _output_prompt(language).render("cn")
    assert "# 输入\n" in _input_prompt(language).render("cn")


def test_english_explicit_language_resolves_to_english():
    assert _output_prompt("en").render("en").startswith("# Output\n")
    assert _input_prompt("en").render("en").startswith("# Input\n")


@pytest.mark.parametrize("send_file_enabled", [False, True])
@pytest.mark.parametrize("render_svg", [False, True])
def test_delivery_and_display_capabilities_select_independent_clauses(send_file_enabled, render_svg):
    body = _output_prompt("en", send_file_enabled=send_file_enabled, render_svg=render_svg).render("en")
    assert ("send_file_to_user" in body) is send_file_enabled
    assert ("one complete, self-contained <svg>" in body) is render_svg
