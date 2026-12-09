"""Response templates follow the actual host language and source contracts."""

import pytest

from jiuwenswarm.agents.harness.common.prompt.prompt_builder import _input_prompt, _output_prompt


@pytest.mark.parametrize(
    ("language", "requested", "fallback", "reasoning"),
    [
        ("cn", "优先使用用户明确指定的回复语言", "未指定时，跟随用户本轮用语", "可见推理与回复同语"),
        (
            "en",
            "Use the reply language explicitly requested by the user",
            "Otherwise, match the language of the user's current message",
            "Match visible reasoning to the reply",
        ),
    ],
)
def test_response_prioritizes_requested_language_then_user_message(language, requested, fallback, reasoning):
    body = _output_prompt(language).render(language)
    assert body.index(requested) < body.index(fallback) < body.index("`preferred_response_language`")
    assert "`content`" in body
    assert reasoning in body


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
