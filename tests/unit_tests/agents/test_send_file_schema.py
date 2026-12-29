# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""send_file_to_user tool schema accepts both string and array paths."""

from jiuwenswarm.agents.harness.common.tools.send_file_to_user import SendFileToolkit


def _toolkit(language: str | None = None) -> SendFileToolkit:
    return SendFileToolkit(
        request_id="req-1",
        session_id="sess-1",
        channel_id="web",
        language=language,
    )


def test_abs_file_path_list_schema_declares_union_type() -> None:
    tools = _toolkit().get_tools()
    schema = next(t.card.input_params for t in tools if t.card.name == "send_file_to_user")
    param = schema["properties"]["abs_file_path_list"]
    # Provider-safe union form (repo precedent: ask_user_rail): the variants
    # live inside anyOf branches, never as a parent-level type list.
    assert "type" not in param
    assert param["anyOf"] == [
        {"type": "string"},
        {"type": "array", "items": {"type": "string"}},
    ]
    assert "abs_file_path_list" in schema["required"]


def test_union_schema_keeps_language_parity() -> None:
    """English and Chinese tool cards declare the same parameter schema."""
    english = _toolkit("en").get_tools()[0].card.input_params
    chinese = _toolkit("cn").get_tools()[0].card.input_params
    assert english["properties"]["abs_file_path_list"] == (
        chinese["properties"]["abs_file_path_list"]
    )
