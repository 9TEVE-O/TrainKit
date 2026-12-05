"""Property-based checks of the existing metric parser contract."""
import json

from hypothesis import given, strategies as st
import pytest

from trainkit.metrics import ParseError, parse_result_line, validate_metric_range


@given(st.text(min_size=1), st.text(min_size=1), st.floats(allow_nan=False, allow_infinity=False))
def test_finite_metric_roundtrip(identifier, metric, value):
    row = {"id": identifier, "metric": metric, "value": value}
    assert parse_result_line(json.dumps(row)) == row


@given(st.one_of(st.none(), st.booleans(), st.text(), st.lists(st.integers())))
def test_non_numeric_value_rejected(value):
    with pytest.raises(ParseError):
        parse_result_line(json.dumps({"id": "sample", "metric": "accuracy", "value": value}))


@given(st.floats(allow_nan=False, allow_infinity=False))
def test_accuracy_range_contract(value):
    assert (validate_metric_range("accuracy", value) is None) == (0 <= value <= 1)
