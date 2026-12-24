"""Тесты для stepik_sync.py."""

import pytest
from stepik_sync import _build_progress, _resolve_owner_name


class TestBuildProgress:
    def test_basic(self):
        prog = {"id": "1-42", "score": 50.0, "cost": 100, "percent": 55.0, "is_passed": False}
        result = _build_progress(prog)
        assert result["id"] == "1-42"
        assert result["score"] == 50.0
        assert result["cost"] == 100
        assert result["percent"] == pytest.approx(50.0)  # score/cost*100
        assert result["materials_percent"] == pytest.approx(55.0)  # из API
        assert result["is_passed"] is False

    def test_zero_cost_no_division_error(self):
        """cost=0 не должен приводить к ZeroDivisionError."""
        prog = {"id": "1-1", "score": 0, "cost": 0, "percent": None, "is_passed": False}
        result = _build_progress(prog)
        assert result["percent"] == 0
        assert result["materials_percent"] is None

    def test_is_passed_true(self):
        prog = {"id": "1-2", "score": 100, "cost": 100, "percent": 100.0, "is_passed": True}
        result = _build_progress(prog)
        assert result["is_passed"] is True

    def test_materials_percent_none(self):
        prog = {"id": "1-3", "score": 10, "cost": 20, "percent": None, "is_passed": False}
        result = _build_progress(prog)
        assert result["materials_percent"] is None

    def test_percent_rounded(self):
        prog = {"id": "1-4", "score": 1, "cost": 3, "percent": 33.333, "is_passed": False}
        result = _build_progress(prog)
        assert result["percent"] == pytest.approx(33.33)


class TestResolveOwnerName:
    def test_from_instructors(self):
        course = {"instructors": [1, 2], "owner": 3}
        users = {1: {"full_name": "Alice"}, 2: {"full_name": "Bob"}, 3: {"full_name": "Charlie"}}
        assert _resolve_owner_name(course, users) == "Alice, Bob"

    def test_fallback_to_owner(self):
        course = {"instructors": [], "owner": 3}
        users = {3: {"full_name": "Charlie"}}
        assert _resolve_owner_name(course, users) == "Charlie"

    def test_missing_users(self):
        """Если пользователей нет в словаре — возвращаем пустую строку."""
        course = {"instructors": [99], "owner": 100}
        users = {}
        assert _resolve_owner_name(course, users) == ""

    def test_no_instructors_no_owner(self):
        course = {"instructors": [], "owner": None}
        users = {}
        assert _resolve_owner_name(course, users) == ""

    def test_empty_full_name_filtered(self):
        course = {"instructors": [1], "owner": None}
        users = {1: {"full_name": ""}}
        assert _resolve_owner_name(course, users) == ""
