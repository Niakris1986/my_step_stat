"""Фильтрация и сортировка курсов."""

from typing import Any, Callable, Optional

from utils import course_matches_query, get_nested_value


# Поля курса (в course_data), доступные для сортировки.
SORT_MAP = {
    "created": "course_data.create_date",
    "updated": "course_data.update_date",
    "published": "course_data.became_published_at",
    "learners": "course_data.learners_count",
    "title": "title",
    "score": "course_data.readiness",
    "progress": "progress.percent",
    "purchase_amount": "purchase_amount",
    "purchase_date": "purchase_date",
    "difficulty": "course_data.difficulty",
    "quizzes": "course_data.quizzes_count",
    "challenges": "course_data.challenges_count",
}

# Порядок значений сложности для сортировки (None → 0, easy → 1, ...).
_DIFFICULTY_ORDER = {"easy": 1, "normal": 2, "hard": 3}

# Ключи сортировки, для которых пустое значение трактуется как 0 (числовые).
NUMERIC_SORT_KEYS = (
    "learners_count",
    "score",
    "percent",
    "readiness",
    "purchase_amount",
    "quizzes_count",
    "challenges_count",
)


def apply_filters(
    courses: list,
    *,
    q: Optional[str],
    is_paid: Optional[bool],
    is_archived: Optional[bool],
    is_favorite: Optional[bool],
    is_purchased: Optional[bool],
    with_certificate: Optional[bool],
    language: Optional[str],
    unbought_paid: Optional[bool],
    difficulty: Optional[str],
    high_progress: Optional[bool],
    draft_or_closed: Optional[bool],
    is_open: Optional[bool],
    passed_no_cert: Optional[bool],
    awaiting_cert: Optional[bool],
    has_certificate: Optional[bool],
    no_certificate: Optional[bool],
    not_completed: Optional[bool],
    personally_done: Optional[bool],
    personally_not_done: Optional[bool],
    no_quizzes_no_challenges: Optional[bool],
    has_regular_cert: Optional[bool],
    has_distinction_cert: Optional[bool],
    completions: set,
) -> list:
    """Применяет все фильтры к списку курсов."""
    filtered = courses

    if q:
        query_words = q.lower().split()
        filtered = [c for c in filtered if course_matches_query(c, query_words)]

    # Булевы фильтры по course_data.
    data_flags = (
        ("is_paid", is_paid),
        ("is_archived", is_archived),
        ("is_favorite", is_favorite),
        ("with_certificate", with_certificate),
    )
    for flag_name, flag_value in data_flags:
        if flag_value is not None:
            filtered = [
                c for c in filtered
                if c.get("course_data", {}).get(flag_name) == flag_value
            ]

    # Флаг покупки лежит в корне записи курса.
    if is_purchased is not None:
        filtered = [c for c in filtered if c.get("is_purchased") == is_purchased]

    # Фильтр: не купленные курсы (любые — платные и бесплатные).
    if unbought_paid:
        filtered = [
            c for c in filtered
            if not c.get("is_purchased")
        ]

    if language:
        filtered = [
            c for c in filtered
            if c.get("course_data", {}).get("language") == language
        ]

    # Фильтр: курсы с прогрессом прохождения от 70%.
    if high_progress:
        filtered = [
            c for c in filtered
            if (c.get("progress") or {}).get("percent", 0) >= 70
        ]

    # "none" в URL соответствует курсам без уровня сложности (difficulty=None).
    if difficulty is not None:
        target = None if difficulty == "none" else difficulty
        filtered = [
            c for c in filtered
            if c.get("course_data", {}).get("difficulty") == target
        ]

    # Ожидают сертификата: порог достигнут, курс выдаёт сертификаты, но cert_link пуст.
    if awaiting_cert:
        def _awaiting(c: dict) -> bool:
            cd = c.get("course_data", {})
            if not cd.get("with_certificate") or cd.get("certificate_link"):
                return False
            prog = c.get("progress") or {}
            if prog.get("is_passed"):
                return True
            threshold = cd.get("certificate_regular_threshold")
            score = prog.get("score") or 0
            return bool(threshold and score >= threshold)
        filtered = [c for c in filtered if _awaiting(c)]

    # Сертификат не получен: certificate_link пустой.
    if no_certificate:
        filtered = [
            c for c in filtered
            if not c.get("course_data", {}).get("certificate_link")
        ]

    # Сертификат получен: certificate_link заполнен (данные последней синхронизации).
    if has_certificate:
        filtered = [
            c for c in filtered
            if c.get("course_data", {}).get("certificate_link")
        ]

    # Не завершённые: прогресс менее 100%.
    if not_completed:
        filtered = [
            c for c in filtered
            if (c.get("progress") or {}).get("percent", 0) < 100
        ]

    # Завершённые: курсы, пройденные на 100%.
    if passed_no_cert:
        filtered = [
            c for c in filtered
            if (c.get("progress") or {}).get("percent", 0) >= 100
        ]

    # Открытые: is_public=True И is_enabled=True (антагонист draft_or_closed).
    if is_open:
        filtered = [
            c for c in filtered
            if c.get("course_data", {}).get("is_public", True)
            and c.get("course_data", {}).get("is_enabled", True)
        ]

    # Done: лично отмеченные как пройденные.
    if personally_done:
        filtered = [c for c in filtered if c.get("id") in completions]

    # Not Done: лично не отмеченные.
    if personally_not_done:
        filtered = [c for c in filtered if c.get("id") not in completions]

    # Получен обычный сертификат: есть cert_link, score >= reg_threshold,
    # но score < dist_threshold (или dist_threshold не задан).
    if has_regular_cert:
        def _has_regular(c: dict) -> bool:
            cd = c.get("course_data", {})
            if not cd.get("certificate_link"):
                return False
            score = (c.get("progress") or {}).get("score") or 0
            reg = cd.get("certificate_regular_threshold")
            dist = cd.get("certificate_distinction_threshold")
            if reg is None or score < reg:
                return False
            return dist is None or score < dist
        filtered = [c for c in filtered if _has_regular(c)]

    # Получен сертификат с отличием: есть cert_link, score >= dist_threshold.
    if has_distinction_cert:
        def _has_distinction(c: dict) -> bool:
            cd = c.get("course_data", {})
            if not cd.get("certificate_link"):
                return False
            score = (c.get("progress") or {}).get("score") or 0
            dist = cd.get("certificate_distinction_threshold")
            return dist is not None and score >= dist
        filtered = [c for c in filtered if _has_distinction(c)]

    # 0 тестов и 0 задач: quizzes_count == 0 и challenges_count == 0.
    if no_quizzes_no_challenges:
        filtered = [
            c for c in filtered
            if (c.get("course_data", {}).get("quizzes_count") or 0) == 0
            and (c.get("course_data", {}).get("challenges_count") or 0) == 0
        ]

    # Черновики (is_public=False) и/или закрытые (is_enabled=False).
    if draft_or_closed:
        filtered = [
            c for c in filtered
            if not c.get("course_data", {}).get("is_public", True)
            or not c.get("course_data", {}).get("is_enabled", True)
        ]

    return filtered


def _make_sort_key(key_path: str) -> Callable[[dict], Any]:
    """Создаёт функцию-ключ сортировки для указанного пути."""
    is_numeric = any(x in key_path for x in NUMERIC_SORT_KEYS)
    is_difficulty = key_path == "course_data.difficulty"

    def sort_key(item: dict) -> Any:
        val = get_nested_value(item, key_path)
        if is_difficulty:
            return _DIFFICULTY_ORDER.get(val, 0)
        if val is None:
            return 0 if is_numeric else ""
        return val

    return sort_key


def sort_courses(courses: list, sort: str, order: str) -> list:
    """Сортирует курсы по выбранному полю и направлению."""
    key_path = SORT_MAP.get(sort, SORT_MAP["created"])
    return sorted(courses, key=_make_sort_key(key_path), reverse=(order == "desc"))
