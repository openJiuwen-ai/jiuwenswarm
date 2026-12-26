"""Regressions for wide logs containing many independent JSON fragments."""

import base64
import json
import logging
import re
import subprocess
import sys
import time

import pytest

from jiuwenswarm.common import utils


@pytest.mark.parametrize("prefix", ["{invalid", "{'python': 1}", "[TopLogprob", "[{'python': 1}", "[[TopLogprob"])
def test_invalid_json_prefix_skips_decoder(prefix: str, monkeypatch):
    def unexpected_decode(*args):
        raise AssertionError("Invalid prefixes must not reach the JSON decoder")

    monkeypatch.setattr(json.JSONDecoder, "raw_decode", unexpected_decode)
    assert utils._sanitize_log_text(prefix) == prefix


@pytest.mark.parametrize("depth", [1, 63, 64, 65])
def test_nested_json_prefix_preserves_values_and_secrets(depth: int):
    value = {"api_key": "nested-local-secret", "metric": 0.12345678901234568}
    text = "[ \n" * depth + json.dumps(value) + "]" * depth

    result = json.loads(utils._sanitize_log_text(text))

    for _ in range(depth):
        result = result[0]
    assert result == {"api_key": utils._masked_with_fp("nested-local-secret"), "metric": value["metric"]}


def test_prefix_lookahead_stops_after_64_containers():
    assert utils._has_possible_json_container_prefix("[" * 64 + "TopLogprob", 0) is False
    assert utils._has_possible_json_container_prefix("[" * 65 + "TopLogprob", 0) is True


@pytest.mark.parametrize("text", ["[]", "{}", "[true, false, null]", "[NaN, Infinity, -Infinity]", '[{"value": []}]'])
def test_prefix_check_preserves_decoder_supported_values(text: str):
    assert utils._sanitize_log_text(text) == json.dumps(json.loads(text), separators=(",", ":"))


@pytest.mark.parametrize("prefix", ['[true broken ', '[null broken ', '[1 broken ', '["broken" nope ', '{"broken": nope '])
def test_legal_first_token_still_uses_decoder_and_recovers(prefix: str):
    secret = "recovered-local-secret"
    sanitized = utils._sanitize_log_text(prefix + json.dumps({"api_key": secret}) + " 完整末尾")
    assert secret not in sanitized
    assert sanitized.endswith(" 完整末尾")
    assert utils._masked_with_fp(secret) in sanitized


def test_large_sdk_representation_finishes_within_deadline():
    # Measure the redaction itself after imports, and bound the child lifetime.
    script = r'''
from time import perf_counter
from jiuwenswarm.common import utils
fragment = "TopLogprob(token='piece', bytes=[65, 66], logprob=-0.12345678901234568, top_logprobs=[TopLogprob(bytes=[67, 68])]), metadata=[{'value': 1}], "
text = "content=[" + fragment * 18000 + "] complete-tail"
assert 2_400_000 < len(text) < 2_700_000
start = perf_counter()
result = utils._sanitize_log_text(text)
elapsed = perf_counter() - start
assert elapsed < 10, f"Redaction took {elapsed:.2f} seconds"
assert result.count("bytes=[65,66]") == 18000
assert result.count("bytes=[67,68]") == 18000
assert result.count("logprob=-0.12345678901234568") == 18000
assert result.endswith("] complete-tail")
'''
    subprocess.run([sys.executable, "-c", script], check=True, timeout=75, capture_output=True, text=True)


@pytest.mark.parametrize("fragment_count", [1100, 10000])
def test_shallow_json_fragments_preserve_tail_without_recursion(fragment_count: int):
    recursion_limit = sys.getrecursionlimit()
    text = "[1, 2, 3] " * fragment_count + "完整末尾: finished"

    sanitized = utils._sanitize_log_text(text)

    assert sanitized == "[1,2,3] " * fragment_count + "完整末尾: finished"
    assert sys.getrecursionlimit() == recursion_limit


@pytest.mark.parametrize("failed_candidates", [31, 32])
def test_candidate_limit_includes_the_32nd_start(failed_candidates: int):
    prefix = "[invalid " * failed_candidates
    fragment = '{"value": 42}'

    sanitized = utils._sanitize_log_text(prefix + fragment)

    expected = '{"value":42}' if failed_candidates == 31 else fragment
    assert sanitized == prefix + expected


def test_success_resets_candidate_limit():
    segment = "[invalid " * 31 + '{"value": 42} '

    sanitized = utils._sanitize_log_text(segment * 3 + "完整末尾")

    assert sanitized == ("[invalid " * 31 + '{"value":42} ') * 3 + "完整末尾"


def test_failed_candidates_preserve_prefix_and_absolute_unicode_offsets():
    prefix = "中文前缀 {invalid [broken 继续 "
    first = {"message": "括号 [ ] { }", "nested": [{"value": 17}]}
    second = ["中文", {"value": 23}]
    text = prefix + json.dumps(first, ensure_ascii=False) + " 中间 " + json.dumps(second) + " 完整末尾"

    sanitized = utils._sanitize_log_text(text)

    expected_first = {"message": "括号 [] {}", "nested": [{"value": 17}]}
    assert sanitized == (
        prefix + json.dumps(expected_first, ensure_ascii=False, separators=(",", ":"))
        + " 中间 " + json.dumps(second, ensure_ascii=False, separators=(",", ":")) + " 完整末尾"
    )


def test_json_inside_string_keeps_nested_brackets_and_escaping():
    inner = {"message": '中文 [括号] {以及} "引号"', "nested": [{"value": 42}]}
    outer = {"message": "前缀 " + json.dumps(inner, ensure_ascii=False) + " 后缀"}

    sanitized = json.loads(utils._sanitize_log_text(json.dumps(outer, ensure_ascii=False)))

    assert sanitized == {
        "message": "前缀 " + json.dumps(inner, ensure_ascii=False, separators=(",", ":")) + " 后缀"
    }


def _sdk_completion():
    """Build the SDK response locally; no client or network is involved."""
    from openai.types.chat import ChatCompletion

    return ChatCompletion(
        id="completion-fragment-regression",
        created=1,
        model="local-model",
        object="chat.completion",
        choices=[{
            "index": 0,
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": "完整回复末尾"},
            "logprobs": {"content": [
                {
                    "token": f"piece-{index:03d}",
                    "bytes": [65, index % 256],
                    "logprob": -0.1,
                    "top_logprobs": [
                        {
                            "token": f"alternative-{index:03d}-{alternative:02d}",
                            "bytes": [66, index % 256, alternative],
                            "logprob": -0.2,
                        }
                        for alternative in range(20)
                    ],
                }
                for index in range(230)
            ]},
        }],
    )


def _assert_sdk_representation_complete(sanitized: str, original: str) -> None:
    """Token strings follow existing masking rules; bytes arrays stay complete."""
    arrays = re.findall(r"bytes=(\[[0-9, ]+\])", sanitized)
    expected_arrays = re.findall(r"bytes=(\[[0-9, ]+\])", original)
    assert len(arrays) == 230 * 21
    assert [json.loads(array) for array in arrays] == [json.loads(array) for array in expected_arrays]
    assert sanitized.count("ChatCompletionTokenLogprob(") == 230
    assert sanitized.count("TopLogprob(") == 230 * 20
    assert sanitized.count("logprob=-0.1") == original.count("logprob=-0.1") == 230
    assert sanitized.count("logprob=-0.2") == original.count("logprob=-0.2") == 230 * 20
    assert sanitized.endswith(original[original.rindex("]") + 1:])
    expected_tokens = []
    for index in range(230):
        expected_tokens.append(utils._masked_with_fp(f"piece-{index:03d}"))
        for alternative in range(20):
            token = f"alternative-{index:03d}-{alternative:02d}"
            expected_tokens.append(utils._masked_with_fp(token))
    assert re.findall(r"token=(\*{6}\(fp:[0-9a-f]{8}\))", sanitized) == expected_tokens


@pytest.mark.parametrize("outer_event", [False, True])
def test_real_sdk_logprobs_representation_preserves_all_fragments(outer_event: bool):
    representation = str(_sdk_completion())
    secret = "local-only-credential"
    message = representation + '\ncredentials=' + json.dumps({"api_key": secret})
    if outer_event:
        message = json.dumps({"event": "model_end", "output": message, "tail": "外层完整末尾"})

    sanitized = utils.mask_sensitive(message)

    if outer_event:
        event = json.loads(sanitized)
        assert event["event"] == "model_end"
        assert event["tail"] == "外层完整末尾"
        sanitized = event["output"]
    sdk_output, sensitive_json = sanitized.rsplit('\ncredentials=', 1)
    _assert_sdk_representation_complete(sdk_output, representation)
    assert json.loads(sensitive_json) == {"api_key": utils._masked_with_fp(secret)}
    assert secret not in sanitized


def test_source_record_factory_handles_shallow_fragments_and_restores_state():
    fragment_count = 1100
    secret = "source-local-only-credential"
    message = json.dumps({
        "event": "model_end",
        "output": "[1, 2, 3] " * fragment_count + '\ncredentials=' + json.dumps({"api_key": secret}),
        "tail": "外层完整末尾",
    })
    assert len(message) < 64 * 1024
    recursion_limit = sys.getrecursionlimit()
    factory = logging.getLogRecordFactory()
    installed = utils._source_record_masking_installed
    failures = utils._source_masking_failures
    try:
        logging.setLogRecordFactory(logging.LogRecord)
        utils._source_record_masking_installed = False
        utils.install_source_record_masking()

        record = logging.getLogRecordFactory()(
            "openai._base_client", logging.DEBUG, __file__, 1, "%s", (message,), None,
        )

        assert utils._source_masking_failures == failures
        assert record.jiuwen_sensitive_sanitized is True
        assert record.args == ()
        event = json.loads(record.getMessage())
        assert event["tail"] == "外层完整末尾"
        fragments, sensitive_json = event["output"].rsplit('\ncredentials=', 1)
        assert fragments == "[1,2,3] " * fragment_count
        assert json.loads(sensitive_json) == {"api_key": utils._masked_with_fp(secret)}
        assert secret not in record.getMessage()
        assert sys.getrecursionlimit() == recursion_limit
    finally:
        logging.setLogRecordFactory(factory)
        utils._source_record_masking_installed = installed
        utils._source_masking_failures = failures


def test_source_record_factory_omits_oversized_sdk_payload_and_restores_state():
    secret = "oversized-source-local-only-credential"
    message = json.dumps({
        "event": "model_end",
        "output": str(_sdk_completion()),
        "credentials": {"api_key": secret},
    })
    assert len(message) > 64 * 1024
    factory = logging.getLogRecordFactory()
    installed = utils._source_record_masking_installed
    failures = utils._source_masking_failures
    try:
        logging.setLogRecordFactory(logging.LogRecord)
        utils._source_record_masking_installed = False
        utils.install_source_record_masking()

        record = logging.getLogRecordFactory()(
            "openai._base_client", logging.DEBUG, __file__, 1, "%s", (message,), None,
        )

        assert utils._source_masking_failures == failures
        assert record.jiuwen_sensitive_sanitized is True
        assert record.args == ()
        assert json.loads(record.getMessage()) == {
            "log_payload_omitted": True,
            "original_characters": len(message),
            "character_limit": 64 * 1024,
            "byte_limit": 64 * 1024,
        }
        assert secret not in record.getMessage()
    finally:
        logging.setLogRecordFactory(factory)
        utils._source_record_masking_installed = installed
        utils._source_masking_failures = failures

@pytest.mark.parametrize("multibyte", [False, True])
def test_record_size_boundary_is_utf8_bytes(multibyte):
    secret = "boundary-private-key"
    def payload(padding):
        return json.dumps({"api_key": secret, "data": padding}, ensure_ascii=False)

    space = 64 * 1024 - len(payload("").encode("utf-8"))
    padding = "x" * space if not multibyte else "中" * (space // 3) + "x" * (space % 3)
    at_limit = payload(padding)
    over_limit = payload(padding + "!")
    assert len(at_limit.encode("utf-8")) == 64 * 1024
    assert len(over_limit.encode("utf-8")) == 64 * 1024 + 1
    assert json.loads(utils._sanitize_record_text(at_limit)) == {
        "api_key": utils._masked_with_fp(secret), "data": padding,
    }
    summary = json.loads(utils._sanitize_record_text(over_limit))
    assert summary["log_payload_omitted"] and "api_key" not in summary and "data" not in summary
    assert json.loads(utils.mask_sensitive(over_limit)) == {
        "api_key": utils._masked_with_fp(secret), "data": padding + "!",
    }


def _pem_marker(kind: str, label: str) -> str:
    """Return a PEM armor marker, e.g. the BEGIN line of a private key block."""
    return f"-----{kind} {label}-----"


def _fake_private_key_block(
    label: str = "RSA PRIVATE KEY", newline: str = "\n", line_count: int = 4
) -> tuple[str, str]:
    """Build a fake PEM block and return it together with its body.

    Every body line is base64 of a filler string around a phone-shaped digit run, so
    a PII rule that ran before the block rule would alter the body. Nothing here is
    key material.
    """
    lines = []
    for index in range(line_count):
        filler = base64.urlsafe_b64encode(f"fake-private-key-line-{index}".encode()).decode()
        lines.append(filler + "13800138000" + filler)
    body = newline.join(lines)
    block = _pem_marker("BEGIN", label) + newline + body + newline + _pem_marker("END", label) + newline
    return block, body


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize(
    "label",
    [
        "PRIVATE KEY",
        "ENCRYPTED PRIVATE KEY",
        "RSA PRIVATE KEY",
        "EC PRIVATE KEY",
        "DSA PRIVATE KEY",
        "OPENSSH PRIVATE KEY",
        "PGP PRIVATE KEY BLOCK",
    ],
)
def test_private_key_block_is_masked_whole(label: str, newline: str):
    block, body = _fake_private_key_block(label, newline)
    text = "request body:\n" + block + "status=ok"

    sanitized = utils.mask_sensitive(text)

    assert sanitized == (
        "request body:\n"
        + _pem_marker("BEGIN", label)
        + newline
        + utils._masked_with_fp(body)
        + newline
        + _pem_marker("END", label)
        + newline
        + "status=ok"
    )


def test_private_key_block_on_a_single_line_is_masked():
    _, body = _fake_private_key_block(line_count=1)
    text = f"key={_pem_marker('BEGIN', 'PRIVATE KEY')}{body}{_pem_marker('END', 'PRIVATE KEY')} tail"

    assert utils.mask_sensitive(text) == (
        "key=" + _pem_marker("BEGIN", "PRIVATE KEY") + utils._masked_with_fp(body)
        + _pem_marker("END", "PRIVATE KEY") + " tail"
    )


@pytest.mark.parametrize("decodable", [False, True])
def test_private_key_block_inside_serialized_string_is_masked(decodable: bool):
    block, body = _fake_private_key_block()
    begin, end = _pem_marker("BEGIN", "RSA PRIVATE KEY"), _pem_marker("END", "RSA PRIVATE KEY")
    if decodable:
        message = json.dumps({"role": "user", "content": "prefix " + block, "tail": "suffix"})
    else:
        message = "payload=" + repr({"content": "prefix " + block})

    sanitized = utils.mask_sensitive(message)

    if decodable:
        assert json.loads(sanitized) == {
            "role": "user",
            "content": "prefix " + begin + "\n" + utils._masked_with_fp(body) + "\n" + end + "\n",
            "tail": "suffix",
        }
        return
    # The block stays escaped, so the fingerprint covers the escaped body.
    escaped_body = "\\n" + body.replace("\n", "\\n") + "\\n"
    assert sanitized == (
        "payload={'content': 'prefix " + begin + utils._masked_with_fp(escaped_body) + end + "\\n'}"
    )


def test_private_key_block_under_sensitive_key_is_masked_as_a_value():
    block, _ = _fake_private_key_block()

    sanitized = json.loads(utils.mask_sensitive(json.dumps({"private_key": block})))

    assert sanitized == {"private_key": utils._masked_with_fp(block)}


def test_private_key_block_without_end_marker_masks_remaining_text():
    block, body = _fake_private_key_block()
    truncated, _ = block.split(_pem_marker("END", "RSA PRIVATE KEY"))
    text = "request body:\n" + truncated + "trailing detail: disk full"

    sanitized = utils.mask_sensitive(text)

    assert body not in sanitized
    assert sanitized == (
        "request body:\n" + _pem_marker("BEGIN", "RSA PRIVATE KEY") + "\n"
        + utils._masked_with_fp(body + "\n" + "trailing detail: disk full")
    )


def test_private_key_header_followed_by_text_masks_remaining_text():
    # A header cannot be told apart from a truncated block once anything but
    # whitespace follows it, so the rest of the text is treated as key material.
    header = _pem_marker("BEGIN", "PRIVATE KEY")
    text = f"expected {header} at the start of the file\nnext line"

    assert utils.mask_sensitive(text) == (
        f"expected {header} " + utils._masked_with_fp("at the start of the file\nnext line")
    )


def test_bare_private_key_header_leaves_text_untouched():
    text = f"expected {_pem_marker('BEGIN', 'PRIVATE KEY')}   \n\n"

    assert utils.mask_sensitive(text) == text


def test_multiple_private_key_blocks_are_masked_independently():
    first_block, first_body = _fake_private_key_block("RSA PRIVATE KEY")
    second_block, second_body = _fake_private_key_block("EC PRIVATE KEY")
    text = first_block + "middle\n" + second_block + "end"

    sanitized = utils.mask_sensitive(text)

    assert sanitized == (
        _pem_marker("BEGIN", "RSA PRIVATE KEY") + "\n" + utils._masked_with_fp(first_body) + "\n"
        + _pem_marker("END", "RSA PRIVATE KEY") + "\nmiddle\n"
        + _pem_marker("BEGIN", "EC PRIVATE KEY") + "\n" + utils._masked_with_fp(second_body) + "\n"
        + _pem_marker("END", "EC PRIVATE KEY") + "\nend"
    )


@pytest.mark.parametrize("closed", [False, True])
def test_private_key_masking_is_idempotent(closed: bool):
    block, _ = _fake_private_key_block()
    text = "request body:\n" + (block if closed else block.split("-----END")[0] + "trailing")

    once = utils.mask_sensitive(text)

    assert utils.mask_sensitive(once) == once
    assert utils._sanitize_record_text(once) == once


def test_source_record_factory_masks_private_key_block_and_restores_state():
    block, body = _fake_private_key_block()
    factory = logging.getLogRecordFactory()
    installed = utils._source_record_masking_installed
    failures = utils._source_masking_failures
    try:
        logging.setLogRecordFactory(logging.LogRecord)
        utils._source_record_masking_installed = False
        utils.install_source_record_masking()

        # The framework LLM logger sits outside the jiuwenswarm namespace and relies
        # on the record factory alone for masking.
        record = logging.getLogRecordFactory()(
            "openjiuwen.harness.llm", logging.DEBUG, __file__, 1, "%s", ("request body:\n" + block,), None,
        )

        assert utils._source_masking_failures == failures
        assert record.jiuwen_sensitive_sanitized is True
        assert record.args == ()
        assert record.getMessage() == (
            "request body:\n" + _pem_marker("BEGIN", "RSA PRIVATE KEY") + "\n"
            + utils._masked_with_fp(body) + "\n" + _pem_marker("END", "RSA PRIVATE KEY") + "\n"
        )
    finally:
        logging.setLogRecordFactory(factory)
        utils._source_record_masking_installed = installed
        utils._source_masking_failures = failures


@pytest.mark.parametrize(
    "text",
    [
        (_pem_marker("BEGIN", "PRIVATE KEY") + " filler\n") * 20_000,
        _pem_marker("BEGIN", "PRIVATE KEY") + "\n" + "fakebody" * 40_000,
        (_pem_marker("BEGIN", "PRIVATE KEY") + "\nfakebody\n" + _pem_marker("END", "PRIVATE KEY") + "\n")
        * 20_000,
    ],
    ids=["unclosed-headers", "unclosed-body", "closed-blocks"],
)
def test_private_key_header_runs_stay_linear(text: str):
    started = time.perf_counter()

    sanitized = utils.mask_sensitive(text)

    assert time.perf_counter() - started < 2.0
    assert "filler" not in sanitized
    assert "fakebody" not in sanitized
