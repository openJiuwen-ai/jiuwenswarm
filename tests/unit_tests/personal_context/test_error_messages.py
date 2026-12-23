from __future__ import annotations

import pytest


@pytest.mark.parametrize(
    "code,zh,en",
    [
        (154000, "配置", "configuration"),
        (154001, "状态", "state"),
        (154002, "文件", "file"),
        (154003, "数据来源", "source"),
        (154004, "内容处理", "Content processing"),
        (154005, "写入", "write"),
        (154006, "超时", "timed out"),
        (999999, "重试", "retry"),
    ],
)
def test_error_codes_provide_actionable_messages_in_both_languages(code, zh, en):
    from jiuwenswarm.server.personal_context.error_messages import localize_error

    for language, expected in (("zh", zh), ("en", en)):
        assert expected in localize_error(
            {"code": code, "message": "token=secret"}, language
        )
        assert "secret" not in localize_error(
            {"code": code, "message": "token=secret"}, language
        )


def test_serialized_history_errors_use_only_stable_code_prefix():
    from jiuwenswarm.server.personal_context.error_messages import localize_payload

    payload = {
        "fetch_service_errors": {"one": "[154003] raw English"},
        "last_error": {
            "code": 154006,
            "status": "CONTEXT_PROACTIVE_RUNTIME_TIMEOUT",
            "message": "raw",
            "operation": "stop",
        },
    }
    translated = localize_payload(payload, "zh")
    assert "数据来源" in translated["fetch_service_errors"]["one"]
    assert "超时" in translated["last_error"]["message"]
    assert translated["last_error"]["code"] == 154006
    assert translated["last_error"]["operation"] == "stop"
    assert payload["last_error"]["message"] == "raw"


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("run_state", ["partial_succeeded", "succeeded"])
def test_organization_reasons_survive_run_and_item_error_localization(language, run_state):
    from jiuwenswarm.server.personal_context.error_messages import localize_payload

    payload = {
        "run_state": run_state, "completed_items": 8, "failed_items": 3 if run_state == "partial_succeeded" else 0,
        "last_error": "PCS_ORGANIZATION_DIRECTORY_DESCRIPTION",
        "item_errors": [
            {"item_ref": "one.md", "code": 154004, "message": "PCS_ORGANIZATION_TIMEOUT"},
            {"item_ref": "two.md", "code": 154004, "message": "PCS_ORGANIZATION_BALANCED_RESPONSE"},
            {"item_ref": "", "code": 154004, "message": "PCS_ORGANIZATION_REQUEST_FAILED"},
        ],
    }
    translated = localize_payload(payload, language)
    assert translated["run_state"] == run_state
    assert translated["completed_items"] == 8 and translated["failed_items"] == payload["failed_items"]
    assert ("目录说明" if language == "zh" else "directory description") in translated["last_error"]
    assert translated["last_error_stage"] == "pipeline"
    assert translated["last_error_code"] == ""
    assert ("超时" if language == "zh" else "timed out") in translated["item_errors"][0]["message"]
    assert ("补问" if language == "zh" else "corrected") in translated["item_errors"][1]["message"]
    assert payload["item_errors"][0]["message"] == "PCS_ORGANIZATION_TIMEOUT"
    assert translated["item_errors"][0]["kind"] == "request"
    request = translated["item_errors"][2]
    assert request["kind"] == "request"
    assert ("不会因此降低整理档位" if language == "zh" else "does not trigger a profile downgrade") in request["message"]
    assert ("重试" if language == "zh" else "retry") in request["message"]


@pytest.mark.parametrize("identifier,stage", [
    ("PCS_ORGANIZATION_TIMEOUT", "timeout"),
    ("PCS_ORGANIZATION_CONFIG_INVALID", "config"),
    ("PCS_ORGANIZATION_PUBLICATION_FAILED", "publish"),
    ("PCS_ORGANIZATION_IO_FAILED", "pipeline"),
])
def test_organization_stages_preserve_numeric_codes_only_when_provided(identifier, stage):
    from jiuwenswarm.server.personal_context.error_messages import describe_error

    assert describe_error(identifier) == {"code": "", "stage": stage}
    assert describe_error({"code": 154004, "message": identifier}) == {"code": "154004", "stage": stage}


def test_organization_identifiers_require_an_exact_safe_match():
    from jiuwenswarm.server.personal_context.error_messages import (
        describe_error,
        localize_error,
    )

    for error in ["PCS_ORGANIZATION_TIMEOUT token=private-value", "PCS_ORGANIZATION_FUTURE"]:
        assert describe_error(error) == {"code": "", "stage": "unknown"}
        for language in ["zh", "en"]:
            message = localize_error(error, language)
            assert "private-value" not in message
            assert "PCS_ORGANIZATION" not in message
    message = localize_error({"code": 154004, "message": "PCS_ORGANIZATION_TIMEOUT token=private-value"}, "en")
    assert "Content processing failed" in message and "private-value" not in message


def test_reference_failure_keeps_code_and_classifies_only_known_diagnostics():
    from jiuwenswarm.server.personal_context.error_messages import localize_payload

    payload = localize_payload({
        "run_state": "failed", "last_error": "[154004] PCS_ORGANIZATION_INVALID_REFERENCE",
        "item_errors": [
            {"item_ref": "bad/notes.md", "code": 154004, "message": "PCS_ORGANIZATION_INVALID_SOURCE_REFERENCE"},
            {"item_ref": "prior/notes.md", "code": 154002, "message": "legacy read failure"},
        ],
    }, "zh")
    assert (payload["last_error_stage"], payload["last_error_code"]) == ("validation", "154004")
    assert "无效引用" in payload["last_error"] and "模型" not in payload["last_error"]
    source, legacy = payload["item_errors"]
    assert (source["item_ref"], source["kind"]) == ("bad/notes.md", "source_reference")
    assert "重新采集" in source["message"] and "kind" not in legacy


@pytest.mark.parametrize("reason,expected_kind", [
    ("PCS_LOCAL_FILE_CONVERSION_INVALID", None),
    ("PCS_LOCAL_FILE_RUN_CONVERSION_INVALID", "current_file"),
    ("PCS_LOCAL_FILE_RUN_READ_FAILED", "current_file"),
])
def test_file_failure_keeps_scan_stage_without_promoting_retry_history(reason, expected_kind):
    from jiuwenswarm.server.personal_context.error_messages import localize_payload

    error = {"code": 154002, "message": reason}
    for last_error in (f"[154002] {reason}", error):
        record = localize_payload({
            "run_state": "failed", "last_error": last_error,
            "item_errors": [{"item_ref": "notes.md", **error}],
        }, "en")
        assert (record["last_error_code"], record["last_error_stage"]) == ("154002", "scan")
        assert record["item_errors"][0].get("kind") == expected_kind


def test_run_records_expose_failure_stage_and_business_code():
    from jiuwenswarm.server.personal_context.error_messages import localize_payload

    payload = {
        "services": [
            {
                "service_id": "Test-01",
                "run_state": "failed",
                "last_error": (
                    "[154002] context proactive_file execution error, "
                    "reason: local files directory scan failed"
                ),
            },
            {"service_id": "Test-02", "run_state": "succeeded", "last_error": None},
        ]
    }
    failed, succeeded = localize_payload(payload, "zh")["services"]
    assert failed["last_error_code"] == "154002"
    assert failed["last_error_stage"] == "scan"
    assert "文件" in failed["last_error"]
    assert "local files directory scan failed" not in failed["last_error"]
    assert succeeded["last_error_code"] == ""
    assert succeeded["last_error_stage"] == ""


def test_failure_stage_resolves_from_both_codes_and_core_status_names():
    from jiuwenswarm.server.personal_context.error_messages import describe_error

    assert describe_error({"code": 154002}) == {"code": "154002", "stage": "scan"}
    assert describe_error({"code": 154005})["stage"] == "publish"
    assert describe_error(
        {"status": "CONTEXT_PROACTIVE_PIPELINE_EXECUTION_ERROR"}
    )["stage"] == "pipeline"
    assert describe_error(None) == {"code": "", "stage": ""}


@pytest.mark.parametrize(
    "text",
    [
        "api_key=private-value",
        '{"token": "private-value"}',
        "Authorization: Bearer private-value",
        "Authorization: Basic private-value",
        "cookie=session=private-value",
        "Cookie: first=one; session=private-value",
        "credential: private-value",
        "https://name:private-value@example.invalid/path?token=private-value",
    ],
)
def test_error_logs_redact_credential_values(monkeypatch, text):
    from jiuwenswarm.server.personal_context import error_messages

    messages = []
    monkeypatch.setattr(
        error_messages._LOGGER,
        "warning",
        lambda fmt, *args: messages.append(fmt % args),
    )
    error_messages.log_error(RuntimeError(text))
    assert messages
    assert "private-value" not in messages[0]


@pytest.mark.parametrize("zh,en", [("音频转写失败", "Audio transcription failed"), ("视频转写失败", "Video transcription failed")])
def test_media_errors_are_localized_and_redacted(zh, en):
    from jiuwenswarm.server.personal_context.error_messages import localize_payload

    error = {"code": 154002, "message": f"{zh}：token=private"}
    payload = {"run_state": "failed", "last_error": error, "item_errors": [dict(error, item_ref="clip")]}
    for language, expected in (("zh", zh), ("en", en)):
        result = localize_payload(payload, language)
        assert result["last_error_stage"] == "scan"
        for item in (result["last_error"], result["item_errors"][0]):
            assert expected in item["message"]
            assert "private" not in item["message"]
            assert item["code"] == 154002
