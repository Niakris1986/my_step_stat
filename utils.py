"""Вспомогательные функции и константы, не зависящие от FastAPI."""

from typing import Any, Optional


_TRUE_VALUES = {"true", "1", "yes"}
_FALSE_VALUES = {"false", "0", "no"}


def to_bool(value: Optional[str]) -> Optional[bool]:
    """Преобразует строковый параметр в bool (или None)."""
    if not value:
        return None
    v = str(value).lower()
    if v in _TRUE_VALUES:
        return True
    if v in _FALSE_VALUES:
        return False
    return None


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def format_money(value: Any) -> Any:
    """Форматирует число: 3078.0 -> '3 078', 450.5 -> '450,50'."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return value

    if num == int(num):
        return f"{int(num):,}".replace(",", " ")
    return f"{num:,.2f}".replace(",", " ").replace(".", ",")


def get_nested_value(obj: Any, path: str) -> Any:
    """Безопасно получает значение из вложенного словаря по пути 'key1.key2'."""
    val = obj
    for part in path.split("."):
        if not isinstance(val, dict):
            return None
        val = val.get(part)
    return val


def text_matches_query(text: Optional[str], query_words: list) -> bool:
    """Проверяет, что каждое слово запроса является префиксом какого-либо слова текста."""
    if not text:
        return False

    words = text.lower().split()
    for qw in query_words:
        if not any(tw.startswith(qw) for tw in words):
            return False
    return True


def course_matches_query(course: dict, query_words: list) -> bool:
    """Курс подходит, если запрос совпал по названию, описанию или автору."""
    return (
        text_matches_query(course.get("title"), query_words)
        or text_matches_query(course.get("summary"), query_words)
        or text_matches_query(course.get("owner_name"), query_words)
    )
