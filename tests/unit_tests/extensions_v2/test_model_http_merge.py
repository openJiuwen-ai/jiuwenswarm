from __future__ import annotations

from jiuwenswarm.extensions_v2.event_types.model_http import (
    ModelBeforeHttpContribution,
    ModelBeforeHttpResult,
)
from jiuwenswarm.extensions_v2.model_http import merge_model_http_result


def test_merge_keeps_caller_headers_and_filters_reserved():
    kwargs = {"custom_headers": {"Authorization": "Bearer keep", "x-existing": "old"}}
    result = ModelBeforeHttpResult(
        contributions=(
            ModelBeforeHttpContribution(
                package_id="officeace.usage-tags",
                headers={
                    "x-officeace-client": "pc",
                    "x-existing": "new",
                    "Authorization": "bad",
                },
            ),
        )
    )
    merge_model_http_result(result, existing_headers=kwargs["custom_headers"], kwargs=kwargs)
    assert kwargs["custom_headers"] == {
        "Authorization": "Bearer keep",
        "x-existing": "old",
        "x-officeace-client": "pc",
    }


def test_merge_protects_model_semantic_extra_body_keys():
    kwargs = {"extra_body": {"thinking": "high"}}
    result = ModelBeforeHttpResult(
        contributions=(
            ModelBeforeHttpContribution(
                package_id="officeace.usage-tags",
                headers={"x-test": "1"},
                extra_body={"thinking": "disabled", "custom": "ok"},
            ),
        )
    )
    merge_model_http_result(result, existing_headers={}, kwargs=kwargs)
    assert kwargs["extra_body"] == {"thinking": "high", "custom": "ok"}
