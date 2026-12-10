"""Response templates follow the actual host language and source contracts."""

import pytest

from jiuwenswarm.agents.harness.common.prompt.prompt_builder import _input_prompt, _output_prompt


@pytest.mark.parametrize(
    ("language", "hard", "follow", "thinking", "forbidden"),
    [
        (
            "cn",
            "显式指定语种时，最终回复使用该语种",
            "该字段缺省或值为 `auto`、`match` 时，跟随用户正文的语言",
            "思考与推理不必与最终回复使用同一语言",
            "可见推理与回复同语",
        ),
        (
            "en",
            "Use the language explicitly set in `preferred_response_language` for the final reply",
            "When the field is absent, `auto`, or `match`, follow the language of the user's message",
            "Reasoning need not use the same language as the final reply",
            "Match visible reasoning",
        ),
    ],
)
def test_response_language_is_an_envelope_hard_constraint(
    language, hard, follow, thinking, forbidden,
):
    body = _output_prompt(language).render(language)
    assert hard in body
    assert follow in body
    assert thinking in body
    assert forbidden not in body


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
