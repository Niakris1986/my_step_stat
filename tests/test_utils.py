"""Тесты для utils.py."""

import pytest
from utils import (
    to_bool,
    _to_float,
    format_money,
    get_nested_value,
    text_matches_query,
    course_matches_query,
)


# ------------------------------------------------------------
# to_bool
# ------------------------------------------------------------
class TestToBool:
    def test_true_values(self):
        assert to_bool("true") is True
        assert to_bool("1") is True
        assert to_bool("yes") is True

    def test_false_values(self):
        assert to_bool("false") is False
        assert to_bool("0") is False
        assert to_bool("no") is False

    def test_none_values(self):
        assert to_bool(None) is None
        assert to_bool("") is None
        assert to_bool("maybe") is None

    def test_case_insensitive(self):
        assert to_bool("TRUE") is True
        assert to_bool("False") is False


# ------------------------------------------------------------
# _to_float
# ------------------------------------------------------------
class TestToFloat:
    def test_numeric(self):
        assert _to_float(1.5) == 1.5
        assert _to_float(0) == 0.0
        assert _to_float("3.14") == pytest.approx(3.14)

    def test_bad_input(self):
        assert _to_float(None) == 0.0
        assert _to_float("bad") == 0.0
        assert _to_float([]) == 0.0


# ------------------------------------------------------------
# format_money
# ------------------------------------------------------------
class TestFormatMoney:
    def test_integer_amount(self):
        assert format_money(3078.0) == "3 078"
        assert format_money(1_000_000) == "1 000 000"
        assert format_money(0) == "0"

    def test_decimal_amount(self):
        assert format_money(450.5) == "450,50"
        assert format_money(1234.56) == "1 234,56"

    def test_bad_input(self):
        assert format_money(None) is None
        assert format_money("bad") == "bad"


# ------------------------------------------------------------
# get_nested_value
# ------------------------------------------------------------
class TestGetNestedValue:
    def test_simple(self):
        assert get_nested_value({"a": 1}, "a") == 1

    def test_nested(self):
        d = {"a": {"b": {"c": 42}}}
        assert get_nested_value(d, "a.b.c") == 42

    def test_missing_key(self):
        assert get_nested_value({"a": 1}, "b") is None
        assert get_nested_value({"a": {"b": 1}}, "a.c") is None

    def test_non_dict_intermediate(self):
        assert get_nested_value({"a": "string"}, "a.b") is None

    def test_none_obj(self):
        assert get_nested_value(None, "a") is None


# ------------------------------------------------------------
# text_matches_query
# ------------------------------------------------------------
class TestTextMatchesQuery:
    def test_prefix_match(self):
        assert text_matches_query("Python programming", ["pyth"]) is True

    def test_no_match(self):
        assert text_matches_query("Python programming", ["java"]) is False

    def test_all_words_must_match(self):
        assert text_matches_query("Python programming", ["pyth", "prog"]) is True
        assert text_matches_query("Python programming", ["pyth", "java"]) is False

    def test_empty_text(self):
        assert text_matches_query("", ["pyth"]) is False
        assert text_matches_query(None, ["pyth"]) is False


# ------------------------------------------------------------
# course_matches_query
# ------------------------------------------------------------
class TestCourseMatchesQuery:
    def _course(self):
        return {
            "title": "Python basics",
            "summary": "Learn programming",
            "owner_name": "John Doe",
        }

    def test_match_by_title(self):
        assert course_matches_query(self._course(), ["python"]) is True

    def test_match_by_summary(self):
        assert course_matches_query(self._course(), ["learn"]) is True

    def test_match_by_owner(self):
        assert course_matches_query(self._course(), ["john"]) is True

    def test_no_match(self):
        assert course_matches_query(self._course(), ["java"]) is False
