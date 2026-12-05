# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression coverage for A2UI Chart contract and semantic validation."""

from __future__ import annotations

import math

import pytest


def _validate(messages: list[dict]) -> None:
    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    get_protocol_spec().validate_messages(messages)


def _chart_messages(
    chart: dict,
    *,
    surface_id: str = "chart-surface",
    data_model: list[dict] | None = None,
) -> list[dict]:
    messages: list[dict] = [
        {"beginRendering": {"surfaceId": surface_id, "root": "root"}},
        {
            "surfaceUpdate": {
                "surfaceId": surface_id,
                "components": [{"id": "root", "component": {"Chart": chart}}],
            }
        },
    ]
    if data_model is not None:
        messages.append(
            {
                "dataModelUpdate": {
                    "surfaceId": surface_id,
                    "path": "/",
                    "contents": data_model,
                }
            }
        )
    return messages


def _base_chart(**overrides) -> dict:
    chart = {
        "type": "line",
        "categories": {"literalArray": ["Q1", "Q2", "Q3"]},
        "series": {"literalArray": [{"name": "Revenue", "data": [1, 2, 3]}]},
    }
    chart.update(overrides)
    return chart


def _expect_valid(chart: dict, **kwargs) -> None:
    _validate(_chart_messages(chart, **kwargs))


def _expect_invalid(chart: dict, marker: str, **kwargs) -> None:
    with pytest.raises(Exception) as excinfo:
        _validate(_chart_messages(chart, **kwargs))
    assert marker in str(excinfo.value)


def _string_array_map(values: list[str]) -> dict:
    return {
        "valueMap": [
            {"key": str(index), "valueString": value}
            for index, value in enumerate(values)
        ]
    }


def _number_array_map(values: list[float]) -> dict:
    return {
        "valueMap": [
            {"key": str(index), "valueNumber": value}
            for index, value in enumerate(values)
        ]
    }


def _series_map(series: list[tuple[str, list[float]]]) -> dict:
    return {
        "valueMap": [
            {
                "key": str(index),
                "valueMap": [
                    {"key": "name", "valueString": name},
                    {"key": "data", **_number_array_map(data)},
                ],
            }
            for index, (name, data) in enumerate(series)
        ]
    }


@pytest.mark.parametrize("chart_type", ["line", "bar", "column", "pie", "area"])
def test_chart_accepts_category_chart_types(chart_type):
    _expect_valid(_base_chart(type=chart_type))


def test_chart_accepts_scatter_type():
    _expect_valid(
        _base_chart(
            type="scatter",
            categories={"literalArray": []},
            series={"literalArray": [{"name": "S", "data": [[1, 2], [3, 4]]}]},
        )
    )


def test_chart_accepts_literal_multi_series_with_full_options():
    _expect_valid(
        _base_chart(
            title={"literalString": "Revenue trend"},
            series={
                "literalArray": [
                    {"name": "2025", "data": [1, 2, 3]},
                    {"name": "2026", "data": [4, 5, 6]},
                    {"name": "target", "data": [3, 3, 3]},
                ]
            },
            xAxis={"show": True, "title": {"literalString": "Quarter"}},
            yAxis={"show": False},
            legend={"show": True, "position": "bottom"},
            height=640,
        )
    )


def test_chart_accepts_legend_boolean_forms():
    _expect_valid(_base_chart(legend=True))
    _expect_valid(_base_chart(legend=False))
    _expect_valid(_base_chart(legend={}))


def test_chart_accepts_path_bindings_resolving_value_map_arrays():
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {"key": "title", "valueString": "Product comparison"},
                {"key": "categories", **_string_array_map(["A", "B", "C"])},
                {
                    "key": "series",
                    **_series_map([("Price", [199, 299, 399]), ("Rating", [4.5, 4.2, 4.8])]),
                },
                {"key": "xTitle", "valueString": "Product"},
            ],
        }
    ]
    _expect_valid(
        _base_chart(
            type="column",
            title={"path": "/chart/title"},
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
            xAxis={"title": {"path": "/chart/xTitle"}},
        ),
        data_model=data_model,
    )


def test_chart_accepts_path_bound_numeric_string_and_null_points():
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {"key": "categories", **_string_array_map(["A", "B", "C"])},
                {
                    "key": "series",
                    "valueMap": [
                        {
                            "key": "0",
                            "valueMap": [
                                {"key": "name", "valueString": "S"},
                                {
                                    "key": "data",
                                    "valueMap": [
                                        {"key": "0", "valueNumber": 1},
                                        {"key": "1", "valueString": "2.5"},
                                        {"key": "2"},
                                    ],
                                },
                            ],
                        }
                    ],
                },
            ],
        }
    ]
    _expect_valid(
        _base_chart(
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
        ),
        data_model=data_model,
    )


@pytest.mark.parametrize("index_key", ["00", "9" * 5000, "１"])
def test_chart_rejects_noncanonical_path_array_indices_without_crashing(index_key):
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {
                    "key": "categories",
                    "valueMap": [{"key": index_key, "valueString": "A"}],
                }
            ],
        }
    ]
    _expect_invalid(
        _base_chart(categories={"path": "/chart/categories"}),
        "string array",
        data_model=data_model,
    )


def test_chart_rejects_path_that_does_not_resolve_in_current_response():
    _expect_invalid(
        _base_chart(series={"path": "/chart/series"}),
        "does not resolve",
    )


def test_chart_rejects_path_resolving_to_wrong_shape():
    data_model = [{"key": "chart", "valueMap": [{"key": "categories", "valueString": "oops"}]}]
    _expect_invalid(
        _base_chart(categories={"path": "/chart/categories"}),
        "string array",
        data_model=data_model,
    )


def test_chart_path_binding_is_isolated_per_surface():
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {"key": "categories", **_string_array_map(["A", "B", "C"])},
                {"key": "series", **_series_map([("S", [1, 2, 3])])},
            ],
        }
    ]
    messages = _chart_messages(
        _base_chart(
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
        ),
        surface_id="surface-a",
    )
    messages.append(
        {
            "dataModelUpdate": {
                "surfaceId": "surface-b",
                "path": "/",
                "contents": data_model,
            }
        }
    )
    with pytest.raises(Exception, match="does not resolve"):
        _validate(messages)


def test_chart_accepts_multi_surface_with_independent_bindings():
    def bound_messages(surface: str, label: str) -> list[dict]:
        return [
            {"beginRendering": {"surfaceId": surface, "root": "root"}},
            {
                "surfaceUpdate": {
                    "surfaceId": surface,
                    "components": [
                        {
                            "id": "root",
                            "component": {
                                "Chart": _base_chart(
                                    categories={"path": "/chart/categories"},
                                    series={"path": "/chart/series"},
                                )
                            },
                        }
                    ],
                }
            },
            {
                "dataModelUpdate": {
                    "surfaceId": surface,
                    "path": "/",
                    "contents": [
                        {
                            "key": "chart",
                            "valueMap": [
                                {"key": "categories", **_string_array_map([label] * 3)},
                                {"key": "series", **_series_map([("S", [1, 2, 3])])},
                            ],
                        }
                    ],
                }
            },
        ]

    _validate(bound_messages("surface-a", "A") + bound_messages("surface-b", "B"))


def test_chart_value_spec_requires_exactly_one_source():
    _expect_invalid(
        _base_chart(
            categories={
                "literalArray": ["Q1", "Q2", "Q3"],
                "path": "/chart/categories",
            }
        ),
        "exactly one",
    )
    _expect_invalid(_base_chart(categories={}), "exactly one")


def test_chart_rejects_missing_required_fields():
    _expect_invalid({"type": "line", "series": {"literalArray": []}}, "required")
    _expect_invalid({"type": "line", "categories": {"literalArray": []}}, "required")
    _expect_invalid({"categories": {"literalArray": []}, "series": {"literalArray": []}}, "type")


def test_chart_rejects_unknown_type():
    _expect_invalid(_base_chart(type="radar"), "not one of")


def test_chart_rejects_raw_option_and_executable_fields():
    for field in ("option", "formatter", "renderItem", "html", "script", "onClick"):
        _expect_invalid(_base_chart(**{field: {}}), "unsupported fields")


def test_chart_rejects_extra_series_keys():
    _expect_invalid(
        _base_chart(
            series={"literalArray": [{"name": "S", "data": [1, 2, 3], "color": "#fff"}]}
        ),
        "unsupported keys",
    )


def test_chart_accepts_empty_categories_with_empty_series():
    _expect_valid(
        _base_chart(categories={"literalArray": []}, series={"literalArray": []})
    )


def test_chart_accepts_empty_categories_with_empty_series_data():
    _expect_valid(
        _base_chart(
            categories={"literalArray": []},
            series={"literalArray": [{"name": "S", "data": []}]},
        )
    )


def test_chart_rejects_series_data_longer_than_empty_categories():
    _expect_invalid(
        _base_chart(
            categories={"literalArray": []},
            series={"literalArray": [{"name": "S", "data": [1]}]},
        ),
        "lengths must match",
    )


def test_chart_accepts_path_bound_empty_value_map_arrays():
    """An empty A2UI valueMap encodes the legal empty categories/series state."""
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {"key": "categories", "valueMap": []},
                {"key": "series", "valueMap": []},
            ],
        }
    ]
    _expect_valid(
        _base_chart(
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
        ),
        data_model=data_model,
    )


def test_chart_accepts_path_bound_empty_series_data_map():
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {"key": "categories", "valueMap": []},
                {
                    "key": "series",
                    "valueMap": [
                        {
                            "key": "0",
                            "valueMap": [
                                {"key": "name", "valueString": "S"},
                                {"key": "data", "valueMap": []},
                            ],
                        }
                    ],
                },
            ],
        }
    ]
    _expect_valid(
        _base_chart(
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
        ),
        data_model=data_model,
    )


def test_chart_rejects_path_bound_plain_object_for_array_fields():
    """A non-empty map with non-numeric keys is not an array and must be rejected."""
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {
                    "key": "categories",
                    "valueMap": [{"key": "label", "valueString": "a"}],
                },
                {"key": "series", **_series_map([("S", [1])])},
            ],
        }
    ]
    _expect_invalid(
        _base_chart(
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
        ),
        "string array",
        data_model=data_model,
    )


def test_chart_rejects_series_data_length_mismatch():
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1, 2]}]}),
        "lengths must match",
    )
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1, 2, 3, 4]}]}),
        "lengths must match",
    )


def test_chart_rejects_duplicate_and_empty_series_names():
    _expect_invalid(
        _base_chart(
            series={
                "literalArray": [
                    {"name": "S", "data": [1, 2, 3]},
                    {"name": "S", "data": [4, 5, 6]},
                ]
            }
        ),
        "duplicate series name",
    )
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "", "data": [1, 2, 3]}]}),
        "non-empty",
    )
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "   ", "data": [1, 2, 3]}]}),
        "non-empty",
    )


def test_chart_rejects_whitespace_only_path_bound_series_name():
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {"key": "categories", **_string_array_map(["a", "b", "c"])},
                {"key": "series", **_series_map([("  ", [1, 2, 3])])},
            ],
        }
    ]
    _expect_invalid(
        _base_chart(
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
        ),
        "non-empty",
        data_model=data_model,
    )


@pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf])
def test_chart_rejects_non_finite_numbers(bad_value):
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1, bad_value, 3]}]}),
        "finite",
    )


def test_chart_rejects_boolean_points():
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1, True, 3]}]}),
        "number",
    )


@pytest.mark.parametrize(
    "value",
    ["123", "-1.5", ".5", "1e3", "+2.5E-2", "0", "-0.0"],
)
def test_chart_accepts_numeric_string_points(value):
    _expect_valid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1, value, 3]}]})
    )


@pytest.mark.parametrize(
    "value",
    [
        "",
        " ",
        " 42 ",
        "1 ",
        "1\n",
        "0x10",
        "0o17",
        "1_000",
        "1,000",
        "Infinity",
        "-inf",
        "NaN",
        "nan",
        "１２３",
        "123abc",
        "5.",
        ".",
        "1e999",
    ],
)
def test_chart_rejects_non_numeric_string_points(value):
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1, value, 3]}]}),
        "number",
    )


def test_chart_rejects_overlong_numeric_string():
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1, "1" * 40, 3]}]}),
        "exceeds",
    )


def test_chart_rejects_numeric_string_beyond_magnitude():
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1, "2e15", 3]}]}),
        "magnitude",
    )


@pytest.mark.parametrize("chart_type", ["line", "bar", "column", "area"])
def test_chart_accepts_null_points_for_cartesian_types(chart_type):
    _expect_valid(
        _base_chart(
            type=chart_type,
            series={"literalArray": [{"name": "S", "data": [1, None, 3]}]},
        )
    )


@pytest.mark.parametrize("chart_type", ["pie", "scatter"])
def test_chart_rejects_null_points_for_pie_and_scatter(chart_type):
    if chart_type == "pie":
        chart = _base_chart(
            type="pie",
            series={"literalArray": [{"name": "S", "data": [1, None, 3]}]},
        )
    else:
        chart = _base_chart(
            type="scatter",
            categories={"literalArray": []},
            series={"literalArray": [{"name": "S", "data": [[1, None]]}]},
        )
    _expect_invalid(chart, "number")


def test_chart_pie_requires_at_most_one_series():
    _expect_invalid(
        _base_chart(
            type="pie",
            series={
                "literalArray": [
                    {"name": "A", "data": [1, 2, 3]},
                    {"name": "B", "data": [4, 5, 6]},
                ]
            },
        ),
        "exactly one series",
    )


def test_chart_pie_zero_series_is_valid_empty_state():
    _expect_valid(
        _base_chart(type="pie", series={"literalArray": []}, categories={"literalArray": []})
    )


def test_chart_scatter_requires_empty_categories():
    _expect_invalid(
        _base_chart(
            type="scatter",
            series={"literalArray": [{"name": "S", "data": [[1, 2], [3, 4], [5, 6]]}]},
        ),
        "empty categories",
    )


@pytest.mark.parametrize(
    ("point", "marker"),
    [
        ([1], "too short"),
        ([1, 2, 3], "too long"),
        ("12", "[x, y]"),
        (5, "[x, y]"),
        ({"x": 1, "y": 2}, "array"),
    ],
)
def test_chart_scatter_rejects_malformed_points(point, marker):
    _expect_invalid(
        _base_chart(
            type="scatter",
            categories={"literalArray": []},
            series={"literalArray": [{"name": "S", "data": [point]}]},
        ),
        marker,
    )


def test_chart_scatter_allows_independent_series_lengths():
    _expect_valid(
        _base_chart(
            type="scatter",
            categories={"literalArray": []},
            series={
                "literalArray": [
                    {"name": "A", "data": [[1, 2]]},
                    {"name": "B", "data": [[1, 2], [3, 4], [5, 6]]},
                ]
            },
        )
    )


def test_chart_scatter_accepts_numeric_string_coordinates():
    _expect_valid(
        _base_chart(
            type="scatter",
            categories={"literalArray": []},
            series={"literalArray": [{"name": "S", "data": [["1.5", 2], [3, "4e1"]]}]},
        )
    )


@pytest.mark.parametrize("chart_type", ["bar", "column", "area"])
def test_chart_accepts_stacked_for_supported_types(chart_type):
    _expect_valid(_base_chart(type=chart_type, stacked=True))


@pytest.mark.parametrize("chart_type", ["line", "pie", "scatter"])
def test_chart_rejects_stacked_for_unsupported_types(chart_type):
    if chart_type == "scatter":
        chart = _base_chart(
            type="scatter",
            categories={"literalArray": []},
            series={"literalArray": [{"name": "S", "data": [[1, 2]]}]},
            stacked=True,
        )
    else:
        chart = _base_chart(type=chart_type, stacked=True)
    _expect_invalid(chart, "stacked is not supported")


def test_chart_allows_explicit_stacked_false_on_any_type():
    _expect_valid(_base_chart(type="pie", stacked=False))


def test_chart_rejects_non_boolean_stacked():
    _expect_invalid(_base_chart(stacked="yes"), "boolean")


def test_chart_accepts_values_at_magnitude_boundary():
    _expect_valid(
        _base_chart(
            series={"literalArray": [{"name": "S", "data": [1e15, -1e15, 0]}]}
        )
    )


def test_chart_rejects_values_beyond_magnitude_boundary():
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "S", "data": [1e15 + 1, 0, 0]}]}),
        "magnitude",
    )


def test_chart_series_count_boundary():
    eight = [{"name": f"S{index}", "data": [1, 2, 3]} for index in range(8)]
    _expect_valid(_base_chart(series={"literalArray": eight}))
    nine = eight + [{"name": "S8", "data": [1, 2, 3]}]
    _expect_invalid(_base_chart(series={"literalArray": nine}), "8")


def test_chart_categories_count_boundary():
    categories = [f"C{index}" for index in range(2000)]
    series = [{"name": "S", "data": [0] * 2000}]
    _expect_valid(
        _base_chart(
            categories={"literalArray": categories},
            series={"literalArray": series},
        )
    )
    _expect_invalid(
        _base_chart(
            categories={"literalArray": categories + ["C2000"]},
            series={"literalArray": [{"name": "S", "data": [0] * 2001}]},
        ),
        "2000",
    )


def test_chart_points_per_series_boundary():
    categories = [f"C{index}" for index in range(2000)]
    _expect_valid(
        _base_chart(
            categories={"literalArray": categories},
            series={"literalArray": [{"name": "S", "data": [0] * 2000}]},
        )
    )


def test_chart_total_points_boundary():
    categories = [f"C{index}" for index in range(2000)]
    five_full = [
        {"name": f"S{index}", "data": [0] * 2000} for index in range(5)
    ]
    _expect_valid(
        _base_chart(
            categories={"literalArray": categories},
            series={"literalArray": five_full},
        )
    )
    six_full = five_full + [{"name": "S5", "data": [0] * 2000}]
    _expect_invalid(
        _base_chart(
            categories={"literalArray": categories},
            series={"literalArray": six_full},
        ),
        "10000",
    )


def test_chart_title_length_boundary():
    _expect_valid(_base_chart(title={"literalString": "t" * 256}))
    _expect_invalid(_base_chart(title={"literalString": "t" * 257}), "too long")


def test_chart_path_bound_title_length_boundary():
    data_model = [{"key": "chart", "valueMap": [{"key": "title", "valueString": "t" * 257}]}]
    _expect_invalid(
        _base_chart(title={"path": "/chart/title"}),
        "256",
        data_model=data_model,
    )


def test_chart_label_length_boundaries():
    _expect_valid(_base_chart(categories={"literalArray": ["c" * 128, "b", "c"]}))
    _expect_invalid(
        _base_chart(categories={"literalArray": ["c" * 129, "b", "c"]}), "too long"
    )
    _expect_valid(
        _base_chart(series={"literalArray": [{"name": "n" * 128, "data": [1, 2, 3]}]})
    )
    _expect_invalid(
        _base_chart(series={"literalArray": [{"name": "n" * 129, "data": [1, 2, 3]}]}),
        "too long",
    )
    _expect_valid(
        _base_chart(xAxis={"title": {"literalString": "a" * 128}})
    )
    _expect_invalid(
        _base_chart(xAxis={"title": {"literalString": "a" * 129}}), "too long"
    )


def test_chart_path_bound_label_length_boundaries():
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {"key": "categories", **_string_array_map(["c" * 129, "b", "c"])},
                {"key": "series", **_series_map([("S", [1, 2, 3])])},
            ],
        }
    ]
    _expect_invalid(
        _base_chart(
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
        ),
        "128",
        data_model=data_model,
    )
    data_model = [
        {
            "key": "chart",
            "valueMap": [
                {"key": "categories", **_string_array_map(["a", "b", "c"])},
                {"key": "series", **_series_map([("n" * 129, [1, 2, 3])])},
            ],
        }
    ]
    _expect_invalid(
        _base_chart(
            categories={"path": "/chart/categories"},
            series={"path": "/chart/series"},
        ),
        "128",
        data_model=data_model,
    )


def test_chart_height_boundary_and_type():
    _expect_valid(_base_chart(height=200))
    _expect_valid(_base_chart(height=640))
    _expect_invalid(_base_chart(height=199), "minimum")
    _expect_invalid(_base_chart(height=641), "maximum")
    _expect_invalid(_base_chart(height=320.5), "integer")
    _expect_invalid(_base_chart(height="320"), "integer")
    _expect_invalid(_base_chart(height=True), "integer")


def test_chart_axis_and_legend_shape_validation():
    _expect_invalid(_base_chart(xAxis="horizontal"), "object")
    _expect_invalid(_base_chart(xAxis={"show": "yes"}), "boolean")
    _expect_invalid(_base_chart(yAxis={"label": "bad"}), "unsupported keys")
    _expect_invalid(_base_chart(legend="yes"), "not valid under any")
    _expect_invalid(_base_chart(legend={"position": "left"}), "position")
    _expect_invalid(_base_chart(legend={"show": 1}), "boolean")


def test_validate_response_reports_chart_semantic_error():
    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    response = """<a2ui-json>
[
  {"beginRendering": {"surfaceId": "s", "root": "root"}},
  {"surfaceUpdate": {"surfaceId": "s", "components": [
    {"id": "root", "component": {"Chart": {
      "type": "line",
      "categories": {"literalArray": ["a", "b"]},
      "series": {"literalArray": [{"name": "S", "data": [1]}]}
    }}}
  ]}}
]
</a2ui-json>"""
    result = get_protocol_spec().validate_response(response)

    assert result.valid is False
    assert "Chart component 'root'" in result.error
    assert "lengths must match" in result.error


def test_validate_response_accepts_chart_in_multiple_blocks():
    from jiuwenswarm.server.runtime.a2ui.protocol import get_protocol_spec

    block = """[
  {"beginRendering": {"surfaceId": "SURFACE", "root": "root"}},
  {"surfaceUpdate": {"surfaceId": "SURFACE", "components": [
    {"id": "root", "component": {"Chart": {
      "type": "bar",
      "categories": {"literalArray": ["a", "b"]},
      "series": {"literalArray": [{"name": "S", "data": [1, 2]}]}
    }}}
  ]}}
]"""
    response = (
        "<a2ui-json>\n" + block.replace("SURFACE", "first") + "\n</a2ui-json>\n"
        "middle text\n"
        "<a2ui-json>\n" + block.replace("SURFACE", "second") + "\n</a2ui-json>"
    )
    assert get_protocol_spec().validate_response(response).valid is True
