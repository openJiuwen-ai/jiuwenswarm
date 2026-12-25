# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Windows shell output encoding regression tests."""

from __future__ import annotations

import codecs
import sys

import pytest

from jiuwenswarm.agents.harness.common.tools.shell_output_encoding import (
    ShellIncrementalDecoder,
    decode_shell_output,
    detect_utf16,
)


def test_detect_utf16_bom_orders() -> None:
    text = "错误"
    le = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    be = codecs.BOM_UTF16_BE + text.encode("utf-16-be")
    assert detect_utf16(le) == "utf-16-le"
    assert detect_utf16(be) == "utf-16-be"
    assert detect_utf16(text.encode("utf-8")) is None
    assert detect_utf16(b"") is None


@pytest.mark.parametrize("hint", [None, "utf-8", "cp936"])
def test_decode_bomless_utf16le_ignores_hint(hint) -> None:
    text = "Runspace initialization failed: 无法启动"
    raw = text.encode("utf-16-le")
    assert detect_utf16(raw) == "utf-16-le"
    assert decode_shell_output(raw, hint) == text


def test_decode_utf16_bom_both_orders() -> None:
    text = "错误：无法启动"
    le = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    be = codecs.BOM_UTF16_BE + text.encode("utf-16-be")
    assert decode_shell_output(le, "cp936") == text
    assert decode_shell_output(be, "cp936") == text


@pytest.mark.parametrize("hint", ["cp936", None])
def test_decode_gbk_chinese_not_misread_as_utf8(hint) -> None:
    for text in ("目录", "中文错误测试"):
        raw = text.encode("gbk")
        assert decode_shell_output(raw, hint) == text


def test_decode_clean_utf8_with_stale_gbk_hint() -> None:
    text = "目录 中文错误测试"
    raw = text.encode("utf-8")
    assert decode_shell_output(raw, "cp936") == text


def test_decode_utf8_bom() -> None:
    raw = codecs.BOM_UTF8 + "目录".encode("utf-8")
    assert detect_utf16(raw) is None
    assert decode_shell_output(raw, "cp936") == "目录"


def test_decode_empty_ascii_and_invalid_bytes() -> None:
    assert decode_shell_output(b"", "cp936") == ""
    assert decode_shell_output(b"plain ascii", "cp936") == "plain ascii"
    invalid = b"\x81\x08\xfe"
    decoded = decode_shell_output(invalid, "cp936")
    assert isinstance(decoded, str)
    assert "\ufffd" in decoded


def test_decode_truncated_utf8_keeps_text() -> None:
    raw = "南京".encode("utf-8")[:-1]
    decoded = decode_shell_output(raw, None)
    assert decoded.startswith("南")
    assert "\ufffd" in decoded


def test_incremental_utf16_bom_odd_boundary() -> None:
    text = "Runspace failed: 错误"
    raw = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    decoder = ShellIncrementalDecoder("cp936")
    parts = []
    for index in range(0, len(raw), 3):
        parts.append(decoder.feed(raw[index:index + 3]))
    parts.append(decoder.feed(b"", final=True))
    assert "".join(parts) == text


def test_incremental_gbk_chunked_and_locked() -> None:
    text = "目录" * 64 + "中文错误测试"
    raw = text.encode("gbk")
    decoder = ShellIncrementalDecoder("cp936")
    chunks = [raw[:1], raw[1:3], raw[3:256], raw[256:]]
    parts = [decoder.feed(chunk) for chunk in chunks]
    parts.append(decoder.feed(b"", final=True))
    assert "".join(parts) == text


def test_incremental_short_gbk_flushes_at_eof() -> None:
    decoder = ShellIncrementalDecoder("cp936")
    raw = "目录".encode("gbk")
    assert decoder.feed(raw) == ""
    assert decoder.feed(b"", final=True) == "目录"


def test_incremental_utf8_bom_strips_bom() -> None:
    decoder = ShellIncrementalDecoder("cp936")
    raw = codecs.BOM_UTF8 + "目录".encode("utf-8")
    parts = [
        decoder.feed(raw[:2]),
        decoder.feed(raw[2:]),
        decoder.feed(b"", final=True),
    ]
    assert "".join(parts) == "目录"


def test_patch_shell_output_decoder_replaces_sdk_decoders() -> None:
    from openjiuwen.core.sys_operation.local import output_encoding
    from openjiuwen.core.sys_operation.local import utils as utils_module
    from jiuwenswarm.agents.harness.common.tools.bash_tool_safety import (
        _patch_shell_output_decoder,
    )

    _patch_shell_output_decoder()
    assert utils_module.decode_command_output is decode_shell_output
    assert (
        utils_module.IncrementalCommandDecoder is ShellIncrementalDecoder
    )
    assert output_encoding.decode_command_output is decode_shell_output
    assert (
        output_encoding.IncrementalCommandDecoder is ShellIncrementalDecoder
    )
    _patch_shell_output_decoder()
    assert utils_module.decode_command_output is decode_shell_output


def _install_shell_patches() -> None:
    from jiuwenswarm.agents.harness.common.tools.bash_tool_safety import (
        _patch_shell_execution_plan,
        _patch_shell_output_decoder,
        _patch_shell_output_encoding,
    )

    _patch_shell_execution_plan()
    _patch_shell_output_encoding()
    _patch_shell_output_decoder()


async def _run_shell(shell_type: str, command: str):
    from openjiuwen.core.sys_operation import (
        OperationMode,
        SysOperation,
        SysOperationCard,
    )
    from openjiuwen.core.sys_operation.config import LocalWorkConfig

    _install_shell_patches()
    operation = SysOperation(
        SysOperationCard(
            id=f"shell-output-encoding-{shell_type}",
            mode=OperationMode.LOCAL,
            work_config=LocalWorkConfig(shell_allowlist=None),
        ),
    )
    result = await operation.shell().execute_cmd(
        command, shell_type=shell_type, timeout=60,
    )
    assert result.data is not None, result.message
    return result.data


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell encoding")
@pytest.mark.parametrize(
    "shell_type, command",
    [
        ("powershell", "echo 目录"),
        ("cmd", "echo 目录"),
        ("powershell", "cmd /c echo 目录"),
    ],
)
async def test_windows_shell_chinese_output_is_decoded(
    shell_type: str, command: str,
) -> None:
    data = await _run_shell(shell_type, command)
    assert data.stdout.strip() == "目录"


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell encoding")
async def test_powershell_param_script_is_not_rewritten() -> None:
    data = await _run_shell(
        "powershell", "param($x=1); Write-Output $x",
    )
    assert data.stdout.strip() == "1"


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell encoding")
async def test_powershell_syntax_error_is_readable() -> None:
    data = await _run_shell("powershell", "Write-Output (")
    combined = (data.stdout or "") + (data.stderr or "")
    assert data.exit_code != 0
    assert "\ufffd" not in combined
    assert any("\u4e00" <= char <= "\u9fff" for char in combined)


def _native_write_command(encoding: str) -> str:
    text = "中文错误测试"
    expression = "+".join(f"chr({ord(char)})" for char in text)
    code = (
        "import sys; sys.stdout.buffer.write("
        f"({expression}).encode('{encoding}'))"
    )
    return f'& "{sys.executable}" -c "{code}"'


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell encoding")
@pytest.mark.parametrize("encoding", ["gbk", "utf-8"])
async def test_powershell_native_program_output(
    encoding: str,
) -> None:
    data = await _run_shell(
        "powershell", _native_write_command(encoding),
    )
    assert data.stdout == "中文错误测试"


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell encoding")
async def test_powershell_does_not_rewrite_console_code_page() -> None:
    import ctypes

    kernel = ctypes.windll.kernel32
    before = int(kernel.GetConsoleOutputCP())
    data = await _run_shell(
        "powershell", "[Console]::OutputEncoding.WebName",
    )
    after = int(kernel.GetConsoleOutputCP())
    assert after == before
    if before == 936:
        assert data.stdout.strip() == "gb2312"
    cmd_data = await _run_shell("cmd", "echo 目录")
    assert cmd_data.stdout.strip() == "目录"


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell encoding")
async def test_powershell_stream_chinese_output_is_decoded() -> None:
    from openjiuwen.core.sys_operation import (
        OperationMode,
        SysOperation,
        SysOperationCard,
    )
    from openjiuwen.core.sys_operation.config import LocalWorkConfig

    _install_shell_patches()
    operation = SysOperation(
        SysOperationCard(
            id="shell-output-encoding-stream",
            mode=OperationMode.LOCAL,
            work_config=LocalWorkConfig(shell_allowlist=None),
        ),
    )
    parts = []
    async for chunk in operation.shell().execute_cmd_stream(
        "echo 目录", shell_type="powershell", timeout=60,
    ):
        if chunk.data is not None and chunk.data.text:
            parts.append(chunk.data.text)
    assert "".join(parts).strip() == "目录"
