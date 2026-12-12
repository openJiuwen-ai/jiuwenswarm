"""Regression tests for additive cause arbitration across sibling failures.

Only ``public_failure_cause`` is stricter here. The legacy
``(phase, stop_class, criterion_index)`` tuple must remain byte-for-byte
compatible for every input shape.
"""

from __future__ import annotations

import pytest

from jiuwenswarm.lh.public_review import (
    public_failure_cause,
    public_failure_metadata,
)

_ABSENT = object()
_LEGACY = ("generation", "unknown", None)


def _leaf(cause=_ABSENT, *, phase="generation", stop_class="unknown", index=None):
    leaf = RuntimeError("private text")
    leaf.public_review_phase = phase
    leaf.public_review_stop_class = stop_class
    if index is not None:
        leaf.public_criterion_index = index
    if cause is not _ABSENT:
        leaf.public_review_cause = cause
    return leaf


def _group(*leaves):
    return ExceptionGroup("siblings", list(leaves))


class _CountingTuple(tuple):
    """Tuple that records every reference a walker consumes.

    Slice reads count their resulting width so the additive path cannot hide an
    eager copy behind slicing, and ``__reversed__`` covers reverse scans.
    """

    reads = 0

    def __iter__(self):
        for item in tuple.__iter__(self):
            _CountingTuple.reads += 1
            yield item

    def __reversed__(self):
        for index in range(len(self) - 1, -1, -1):
            _CountingTuple.reads += 1
            yield tuple.__getitem__(self, index)

    def __getitem__(self, key):
        value = tuple.__getitem__(self, key)
        _CountingTuple.reads += len(value) if isinstance(key, slice) else 1
        return value


class _CountingGroup(ExceptionGroup):
    """Real exception group whose child tuple is observable."""

    @property
    def exceptions(self):
        return self._children


def _counting_group(*leaves):
    group = _CountingGroup("counting", list(leaves))
    group._children = _CountingTuple(leaves)
    return group


def _reset_child_reads():
    _CountingTuple.reads = 0


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_conflicting_sibling_causes_are_order_independent(reverse):
    leaves = [
        _leaf("artifact_invalid"),
        _leaf("transport_unavailable"),
    ]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) is None


@pytest.mark.parametrize(
    "bad",
    [
        _ABSENT,
        None,
        [],
        ["artifact_invalid"],
        {"cause": "artifact_invalid"},
        True,
        "not-in-the-closed-vocabulary",
        type("StrSubclass", (str,), {})("artifact_invalid"),
    ],
    ids=[
        "absent",
        "none",
        "list",
        "true-list",
        "dict",
        "bool",
        "unknown-str",
        "str-subclass",
    ],
)
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_missing_or_malformed_sibling_cause_is_never_borrowed(bad, reverse):
    leaves = [
        _leaf("transport_unavailable"),
        _leaf(bad),
    ]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) is None


@pytest.mark.parametrize("cause", ["artifact_invalid", "transport_unavailable", "unknown"])
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_unanimous_sibling_cause_is_eligible(cause, reverse):
    leaves = [_leaf(cause), _leaf(cause), _leaf(cause)]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) == cause


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_inconsistent_legacy_tuples_omit_cause_even_when_it_agrees(reverse):
    leaves = [
        _leaf("artifact_invalid", phase="generation", stop_class="unknown"),
        _leaf("artifact_invalid", phase="review", stop_class="artifact_invalid"),
    ]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == ("unknown", "unknown", None)
    assert public_failure_cause(group) is None


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_unique_indexed_leaf_owns_its_cause(reverse):
    leaves = [
        _leaf("artifact_invalid", index=2),
        _leaf("transport_unavailable"),
    ]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == ("generation", "unknown", 2)
    assert public_failure_cause(group) == "artifact_invalid"


@pytest.mark.parametrize(
    "bad",
    [_ABSENT, None, [], ["artifact_invalid"]],
    ids=["absent", "none", "list", "true-list"],
)
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_indexed_leaf_without_a_cause_never_borrows(bad, reverse):
    leaves = [
        _leaf(bad, index=2),
        _leaf("transport_unavailable"),
    ]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == ("generation", "unknown", 2)
    assert public_failure_cause(group) is None


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_multiple_indexed_leaves_omit_cause_even_when_unanimous(reverse):
    leaves = [
        _leaf("artifact_invalid", index=1),
        _leaf("artifact_invalid", index=2),
    ]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == ("unknown", "unknown", None)
    assert public_failure_cause(group) is None


def test_one_stamped_leaf_does_not_borrow_from_an_unstamped_sibling():
    unstamped = RuntimeError("plain")
    unstamped.public_review_cause = "transport_unavailable"
    stamped = _leaf("artifact_invalid")
    group = _group(unstamped, stamped)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) == "artifact_invalid"


def test_root_and_no_stamp_behavior_is_preserved():
    root = RuntimeError("root")
    root.public_review_cause = "timeout"
    assert public_failure_metadata(root) == ("unknown", "unknown", None)
    assert public_failure_cause(root) == "timeout"

    group = _group(RuntimeError("plain"), RuntimeError("plain"))
    group.public_review_cause = "cancelled"
    assert public_failure_metadata(group) == ("unknown", "unknown", None)
    assert public_failure_cause(group) == "cancelled"


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_nested_group_siblings_are_arbitrated_the_same_way(reverse):
    leaves = [
        _leaf("artifact_invalid"),
        _leaf("transport_unavailable"),
    ]
    if reverse:
        leaves.reverse()
    inner = ExceptionGroup("inner", leaves)
    outer = ExceptionGroup("outer", [inner])
    assert public_failure_metadata(outer) == _LEGACY
    assert public_failure_cause(outer) is None


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_cause_chained_siblings_are_arbitrated_the_same_way(reverse):
    first = _leaf("artifact_invalid")
    second = _leaf("transport_unavailable")
    if reverse:
        first.__cause__ = second
        group = _group(first)
    else:
        second.__cause__ = first
        group = _group(second)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) is None


def test_arbitration_reads_without_mutating_sibling_metadata():
    first = _leaf("artifact_invalid")
    second = _leaf("transport_unavailable")
    before = [
        (leaf.public_review_phase, leaf.public_review_stop_class, leaf.public_review_cause)
        for leaf in (first, second)
    ]
    assert public_failure_cause(_group(first, second)) is None
    after = [
        (leaf.public_review_phase, leaf.public_review_stop_class, leaf.public_review_cause)
        for leaf in (first, second)
    ]
    assert after == before


def test_arbitration_terminates_on_a_cyclic_cause_chain():
    leaf = _leaf("artifact_invalid")
    leaf.__cause__ = leaf
    group = _group(leaf)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) == "artifact_invalid"


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_exactly_63_children_fit_inside_the_bound(reverse):
    leaves = [_leaf("artifact_invalid") for _ in range(63)]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) == "artifact_invalid"


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_exactly_64_children_decline_even_when_the_suffix_conflicts(reverse):
    leaves = [_leaf("artifact_invalid") for _ in range(63)]
    leaves.append(_leaf("transport_unavailable"))
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) is None


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_exactly_64_unanimous_children_still_leave_pending_work(reverse):
    leaves = [_leaf("artifact_invalid") for _ in range(64)]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) is None


def test_indexed_owner_in_an_unseen_suffix_declines():
    owner = _leaf("artifact_invalid", index=7)
    leaves = [owner, *[_leaf("artifact_invalid") for _ in range(63)]]
    group = _group(*leaves)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) is None


def test_indexed_owner_seen_at_the_bound_still_declines_for_an_unseen_suffix():
    owner = _leaf("artifact_invalid", index=7)
    leaves = [*[_leaf("artifact_invalid") for _ in range(63)], owner]
    group = _group(*leaves)
    assert public_failure_metadata(group) == ("generation", "unknown", 7)
    assert public_failure_cause(group) is None


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reversed"])
def test_unique_indexed_owner_in_a_complete_boundary_group_is_unchanged(reverse):
    owner = _leaf("artifact_invalid", index=3)
    leaves = [owner, *[_leaf("transport_unavailable") for _ in range(62)]]
    if reverse:
        leaves.reverse()
    group = _group(*leaves)
    assert public_failure_metadata(group) == ("generation", "unknown", 3)
    assert public_failure_cause(group) == "artifact_invalid"


# The additive walk must account for a whole child tuple before copying it. A
# wide group, a duplicate-heavy group, and a group one node over the boundary
# all decline without reading the unseen suffix. The legacy metadata walk is
# deliberately still the historical eager collection.
def test_additive_cause_does_not_read_wide_group_children():
    group = _counting_group(*[_leaf("artifact_invalid") for _ in range(256)])
    _reset_child_reads()
    assert public_failure_cause(group) is None
    assert _CountingTuple.reads <= 64


def test_additive_cause_does_not_drain_duplicate_heavy_children():
    shared = _leaf("artifact_invalid")
    group = _counting_group(*([shared] * 256))
    _reset_child_reads()
    assert public_failure_cause(group) is None
    assert _CountingTuple.reads <= 64


def test_additive_cause_bounds_repeated_aliases_across_nested_groups():
    shared = _leaf("artifact_invalid")
    children = [_counting_group(*([shared] * 39)) for _ in range(5)]
    group = _counting_group(*children)
    _reset_child_reads()
    assert public_failure_cause(group) is None
    assert _CountingTuple.reads <= 128


def test_additive_cause_declines_sixty_five_children_without_reading_the_suffix():
    group = _counting_group(*[_leaf("artifact_invalid") for _ in range(65)])
    _reset_child_reads()
    assert public_failure_cause(group) is None
    assert _CountingTuple.reads <= 64


@pytest.mark.parametrize(("count", "expected"), [(63, "artifact_invalid"), (64, None)])
def test_additive_cause_boundary_stays_bounded(count, expected):
    group = _counting_group(*[_leaf("artifact_invalid") for _ in range(count)])
    _reset_child_reads()
    assert public_failure_cause(group) == expected
    assert _CountingTuple.reads <= 64


def test_legacy_metadata_still_reads_a_wide_group():
    group = _counting_group(*[_leaf("artifact_invalid") for _ in range(256)])
    _reset_child_reads()
    assert public_failure_metadata(group) == _LEGACY
    assert _CountingTuple.reads == 256


def test_legacy_metadata_still_drains_duplicate_heavy_children():
    shared = _leaf("artifact_invalid")
    group = _counting_group(*([shared] * 256))
    _reset_child_reads()
    assert public_failure_metadata(group) == _LEGACY
    assert _CountingTuple.reads == 256


def test_nested_group_at_the_boundary_keeps_a_unanimous_cause():
    inner = _group(*[_leaf("artifact_invalid") for _ in range(62)])
    outer = _group(inner)
    assert public_failure_metadata(outer) == _LEGACY
    assert public_failure_cause(outer) == "artifact_invalid"


def test_nested_group_over_the_boundary_declines():
    inner = _group(*[_leaf("artifact_invalid") for _ in range(63)])
    outer = _group(inner)
    assert public_failure_metadata(outer) == _LEGACY
    assert public_failure_cause(outer) is None


def test_small_mutual_cause_cycle_is_complete_and_unanimous():
    first = _leaf("artifact_invalid")
    second = _leaf("artifact_invalid")
    first.__cause__ = second
    second.__cause__ = first
    group = _group(first)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) == "artifact_invalid"


def test_small_cycle_with_disagreeing_causes_is_omitted():
    first = _leaf("artifact_invalid")
    second = _leaf("transport_unavailable")
    first.__cause__ = second
    second.__cause__ = first
    group = _group(first)
    assert public_failure_metadata(group) == _LEGACY
    assert public_failure_cause(group) is None
