"""Тесты для filters.py."""

import pytest
from filters import apply_filters, sort_courses


# ------------------------------------------------------------
# Вспомогательная функция для создания курса
# ------------------------------------------------------------
def _course(
    *,
    title="Test",
    summary="",
    owner_name="",
    is_paid=False,
    is_archived=False,
    is_favorite=False,
    with_certificate=False,
    is_public=True,
    is_enabled=True,
    certificate_link=None,
    certificate_regular_threshold=None,
    certificate_regular_link=None,
    certificate_distinction_link=None,
    language="ru",
    difficulty=None,
    is_purchased=False,
    price=None,
    percent=0.0,
    score=0.0,
    cost=0.0,
    is_passed=False,
    quizzes_count=10,
    challenges_count=5,
):
    return {
        "title": title,
        "summary": summary,
        "owner_name": owner_name,
        "is_purchased": is_purchased,
        "price": price,
        "course_data": {
            "is_paid": is_paid,
            "is_archived": is_archived,
            "is_favorite": is_favorite,
            "with_certificate": with_certificate,
            "is_public": is_public,
            "is_enabled": is_enabled,
            "certificate_link": certificate_link,
            "certificate_regular_threshold": certificate_regular_threshold,
            "certificate_regular_link": certificate_regular_link,
            "certificate_distinction_link": certificate_distinction_link,
            "language": language,
            "difficulty": difficulty,
            "readiness": 0.5,
            "learners_count": 100,
            "quizzes_count": quizzes_count,
            "challenges_count": challenges_count,
        },
        "progress": {
            "percent": percent,
            "score": score,
            "cost": cost,
            "is_passed": is_passed,
        },
    }


def _apply(**kwargs):
    """Вызывает apply_filters с дефолтными None для всех параметров."""
    defaults = dict(
        q=None, is_paid=None, is_archived=None, is_favorite=None,
        is_purchased=None, with_certificate=None, language=None,
        unbought_paid=None, difficulty=None, high_progress=None,
        draft_or_closed=None, is_open=None, passed_no_cert=None, awaiting_cert=None,
        has_certificate=None, no_certificate=None, not_completed=None,
        personally_done=None, personally_not_done=None,
        no_quizzes_no_challenges=None,
        has_regular_cert=None, has_distinction_cert=None,
        completions=set(),
    )
    defaults.update(kwargs)
    return defaults


# ------------------------------------------------------------
# Базовые случаи
# ------------------------------------------------------------
class TestApplyFiltersBasic:
    def test_no_filters_returns_all(self):
        courses = [_course(title="A"), _course(title="B")]
        result = apply_filters(courses, **_apply())
        assert len(result) == 2

    def test_empty_list(self):
        result = apply_filters([], **_apply())
        assert result == []

    def test_all_none_params(self):
        courses = [_course()]
        result = apply_filters(courses, **_apply())
        assert len(result) == 1


# ------------------------------------------------------------
# Текстовый поиск
# ------------------------------------------------------------
class TestSearchFilter:
    def test_search_by_title(self):
        courses = [_course(title="Python basics"), _course(title="Java intro")]
        result = apply_filters(courses, **_apply(q="python"))
        assert len(result) == 1
        assert result[0]["title"] == "Python basics"

    def test_search_no_match(self):
        courses = [_course(title="Python"), _course(title="Java")]
        result = apply_filters(courses, **_apply(q="ruby"))
        assert result == []


# ------------------------------------------------------------
# Булевы флаги в course_data
# ------------------------------------------------------------
class TestBoolFlags:
    def test_is_paid_true(self):
        courses = [_course(is_paid=True), _course(is_paid=False)]
        result = apply_filters(courses, **_apply(is_paid=True))
        assert all(c["course_data"]["is_paid"] for c in result)
        assert len(result) == 1

    def test_is_archived_false(self):
        courses = [_course(is_archived=True), _course(is_archived=False)]
        result = apply_filters(courses, **_apply(is_archived=False))
        assert len(result) == 1
        assert result[0]["course_data"]["is_archived"] is False

    def test_is_favorite(self):
        courses = [_course(is_favorite=True), _course(is_favorite=False)]
        result = apply_filters(courses, **_apply(is_favorite=True))
        assert len(result) == 1

    def test_is_purchased(self):
        courses = [_course(is_purchased=True), _course(is_purchased=False)]
        result = apply_filters(courses, **_apply(is_purchased=True))
        assert len(result) == 1
        assert result[0]["is_purchased"] is True

    def test_unbought_paid(self):
        courses = [
            _course(is_paid=True, is_purchased=False),
            _course(is_paid=True, is_purchased=True),
        ]
        result = apply_filters(courses, **_apply(unbought_paid=True))
        assert len(result) == 1
        assert result[0]["is_purchased"] is False


# ------------------------------------------------------------
# Язык и сложность
# ------------------------------------------------------------
class TestLanguageAndDifficulty:
    def test_language_filter(self):
        courses = [_course(language="ru"), _course(language="en")]
        result = apply_filters(courses, **_apply(language="ru"))
        assert len(result) == 1

    def test_difficulty_filter(self):
        courses = [_course(difficulty="easy"), _course(difficulty="hard"), _course(difficulty=None)]
        result = apply_filters(courses, **_apply(difficulty="easy"))
        assert len(result) == 1

    def test_difficulty_none(self):
        courses = [_course(difficulty=None), _course(difficulty="easy")]
        result = apply_filters(courses, **_apply(difficulty="none"))
        assert len(result) == 1
        assert result[0]["course_data"]["difficulty"] is None


# ------------------------------------------------------------
# Прогресс
# ------------------------------------------------------------
class TestProgressFilters:
    def test_high_progress(self):
        courses = [_course(percent=80.0), _course(percent=50.0)]
        result = apply_filters(courses, **_apply(high_progress=True))
        assert len(result) == 1
        assert result[0]["progress"]["percent"] == 80.0

    def test_passed_no_cert(self):
        courses = [_course(percent=100.0), _course(percent=80.0)]
        result = apply_filters(courses, **_apply(passed_no_cert=True))
        assert len(result) == 1
        assert result[0]["progress"]["percent"] == 100.0

    def test_not_completed(self):
        courses = [_course(percent=100.0), _course(percent=80.0)]
        result = apply_filters(courses, **_apply(not_completed=True))
        assert len(result) == 1
        assert result[0]["progress"]["percent"] == 80.0

    def test_passed_and_not_completed_are_antagonists(self):
        """Завершённые и незавершённые должны дополнять друг друга."""
        courses = [_course(percent=100.0), _course(percent=50.0), _course(percent=0.0)]
        passed = apply_filters(courses, **_apply(passed_no_cert=True))
        not_done = apply_filters(courses, **_apply(not_completed=True))
        assert len(passed) + len(not_done) == len(courses)


# ------------------------------------------------------------
# Сертификаты
# ------------------------------------------------------------
class TestCertificateFilters:
    def test_has_certificate(self):
        courses = [
            _course(certificate_link="/cert/123"),
            _course(certificate_link=None),
        ]
        result = apply_filters(courses, **_apply(has_certificate=True))
        assert len(result) == 1
        assert result[0]["course_data"]["certificate_link"] == "/cert/123"

    def test_no_certificate(self):
        courses = [
            _course(certificate_link="/cert/123"),
            _course(certificate_link=None),
        ]
        result = apply_filters(courses, **_apply(no_certificate=True))
        assert len(result) == 1
        assert result[0]["course_data"]["certificate_link"] is None

    def test_has_and_no_cert_are_antagonists(self):
        courses = [_course(certificate_link="/cert/1"), _course(certificate_link=None)]
        with_cert = apply_filters(courses, **_apply(has_certificate=True))
        without_cert = apply_filters(courses, **_apply(no_certificate=True))
        assert len(with_cert) + len(without_cert) == len(courses)

    def test_awaiting_cert_via_is_passed(self):
        """is_passed=True + with_certificate=True + нет cert_link → ожидает."""
        courses = [
            _course(with_certificate=True, is_passed=True, certificate_link=None),
            _course(with_certificate=True, is_passed=False, certificate_link=None),
            _course(with_certificate=True, is_passed=True, certificate_link="/cert/1"),
        ]
        result = apply_filters(courses, **_apply(awaiting_cert=True))
        assert len(result) == 1
        assert result[0]["progress"]["is_passed"] is True

    def test_awaiting_cert_via_threshold(self):
        """score >= threshold + with_certificate=True + нет cert_link → ожидает."""
        courses = [
            _course(with_certificate=True, score=80.0, certificate_regular_threshold=70.0),
            _course(with_certificate=True, score=50.0, certificate_regular_threshold=70.0),
        ]
        result = apply_filters(courses, **_apply(awaiting_cert=True))
        assert len(result) == 1


# ------------------------------------------------------------
# Черновики и закрытые
# ------------------------------------------------------------
class TestDraftOrClosed:
    def test_not_public(self):
        courses = [_course(is_public=False), _course(is_public=True)]
        result = apply_filters(courses, **_apply(draft_or_closed=True))
        assert len(result) == 1
        assert result[0]["course_data"]["is_public"] is False

    def test_not_enabled(self):
        courses = [_course(is_enabled=False), _course(is_enabled=True)]
        result = apply_filters(courses, **_apply(draft_or_closed=True))
        assert len(result) == 1

    def test_both_conditions(self):
        courses = [
            _course(is_public=False, is_enabled=True),
            _course(is_public=True, is_enabled=False),
            _course(is_public=True, is_enabled=True),
        ]
        result = apply_filters(courses, **_apply(draft_or_closed=True))
        assert len(result) == 2


# ------------------------------------------------------------
# Открытые курсы
# ------------------------------------------------------------
class TestIsOpen:
    def test_open_returns_only_public_and_enabled(self):
        courses = [
            _course(is_public=True, is_enabled=True),
            _course(is_public=False, is_enabled=True),
            _course(is_public=True, is_enabled=False),
        ]
        result = apply_filters(courses, **_apply(is_open=True))
        assert len(result) == 1
        cd = result[0]["course_data"]
        assert cd["is_public"] is True
        assert cd["is_enabled"] is True

    def test_is_open_and_draft_or_closed_are_antagonists(self):
        courses = [
            _course(is_public=True, is_enabled=True),
            _course(is_public=False, is_enabled=True),
            _course(is_public=True, is_enabled=False),
            _course(is_public=False, is_enabled=False),
        ]
        open_c = apply_filters(courses, **_apply(is_open=True))
        closed_c = apply_filters(courses, **_apply(draft_or_closed=True))
        # Открытые и закрытые не пересекаются
        open_ids = {id(c) for c in open_c}
        closed_ids = {id(c) for c in closed_c}
        assert open_ids.isdisjoint(closed_ids)
        # Вместе покрывают все курсы
        assert len(open_c) + len(closed_c) == len(courses)


# ------------------------------------------------------------
# Сортировка
# ------------------------------------------------------------
class TestSortCourses:
    def _make_courses(self):
        return [
            _course(title="B"),
            _course(title="A"),
            _course(title="C"),
        ]

    def test_sort_by_title_asc(self):
        result = sort_courses(self._make_courses(), "title", "asc")
        titles = [c["title"] for c in result]
        assert titles == ["A", "B", "C"]

    def test_sort_by_title_desc(self):
        result = sort_courses(self._make_courses(), "title", "desc")
        titles = [c["title"] for c in result]
        assert titles == ["C", "B", "A"]

    def test_unknown_sort_key_uses_default(self):
        """Неизвестный ключ не должен падать."""
        courses = self._make_courses()
        result = sort_courses(courses, "nonexistent", "asc")
        assert len(result) == len(courses)


# ------------------------------------------------------------
# Личные отметки Done / Not Done
# ------------------------------------------------------------
class TestPersonallyDone:
    def _courses(self):
        return [
            _course(title="A"),
            _course(title="B"),
            _course(title="C"),
        ]

    def _with_ids(self):
        courses = self._courses()
        for i, c in enumerate(courses, start=1):
            c["id"] = i
        return courses

    def test_personally_done_shows_only_marked(self):
        courses = self._with_ids()
        completions = {1, 3}
        result = apply_filters(courses, **_apply(personally_done=True, completions=completions))
        assert len(result) == 2
        assert {c["id"] for c in result} == {1, 3}

    def test_personally_not_done_shows_only_unmarked(self):
        courses = self._with_ids()
        completions = {1, 3}
        result = apply_filters(courses, **_apply(personally_not_done=True, completions=completions))
        assert len(result) == 1
        assert result[0]["id"] == 2

    def test_done_and_not_done_are_antagonists(self):
        courses = self._with_ids()
        completions = {1}
        done = apply_filters(courses, **_apply(personally_done=True, completions=completions))
        not_done = apply_filters(courses, **_apply(personally_not_done=True, completions=completions))
        assert len(done) + len(not_done) == len(courses)
        done_ids = {c["id"] for c in done}
        not_done_ids = {c["id"] for c in not_done}
        assert done_ids.isdisjoint(not_done_ids)

    def test_empty_completions_all_not_done(self):
        courses = self._with_ids()
        result = apply_filters(courses, **_apply(personally_not_done=True, completions=set()))
        assert len(result) == len(courses)

    def test_empty_completions_none_done(self):
        courses = self._with_ids()
        result = apply_filters(courses, **_apply(personally_done=True, completions=set()))
        assert result == []


# ------------------------------------------------------------
# Фильтр: 0 тестов и 0 задач
# ------------------------------------------------------------
class TestNoQuizzesNoChallenges:
    def test_shows_only_zero_zero(self):
        """Фильтр оставляет только курсы с quizzes=0 и challenges=0."""
        courses = [
            _course(title="Both zero", quizzes_count=0, challenges_count=0),
            _course(title="Has quizzes", quizzes_count=5, challenges_count=0),
            _course(title="Has challenges", quizzes_count=0, challenges_count=3),
            _course(title="Has both", quizzes_count=5, challenges_count=3),
        ]
        result = apply_filters(courses, **_apply(no_quizzes_no_challenges=True))
        assert len(result) == 1
        assert result[0]["title"] == "Both zero"

    def test_none_value_treated_as_zero(self):
        """None в quizzes_count / challenges_count считается нулём."""
        courses = [
            _course(title="None+None", quizzes_count=None, challenges_count=None),
            _course(title="Zero+Zero", quizzes_count=0, challenges_count=0),
            _course(title="Has quizzes", quizzes_count=1, challenges_count=0),
        ]
        result = apply_filters(courses, **_apply(no_quizzes_no_challenges=True))
        assert len(result) == 2
        titles = {c["title"] for c in result}
        assert titles == {"None+None", "Zero+Zero"}

    def test_no_filter_returns_all(self):
        """Без фильтра возвращаются все курсы."""
        courses = [
            _course(quizzes_count=0, challenges_count=0),
            _course(quizzes_count=5, challenges_count=3),
        ]
        result = apply_filters(courses, **_apply())
        assert len(result) == 2

    def test_empty_list(self):
        result = apply_filters([], **_apply(no_quizzes_no_challenges=True))
        assert result == []


# ------------------------------------------------------------
# Обычный сертификат / Сертификат с отличием
# ------------------------------------------------------------
def _cert_course(title, cert_link, score, reg_thr, dist_thr, cost=100.0):
    """Вспомогательная фабрика для курсов с порогами сертификата."""
    c = _course(
        title=title,
        certificate_link=cert_link,
        certificate_regular_threshold=reg_thr,
        score=score,
        cost=cost,
    )
    c["course_data"]["certificate_distinction_threshold"] = dist_thr
    return c


class TestCertificateTypeFilters:
    def _courses(self):
        return [
            # score=96 >= reg=95, < dist=105 → обычный
            _cert_course("Regular only",   "/cert/1", score=96,   reg_thr=95,  dist_thr=105),
            # score=2307 >= dist=2000 → с отличием
            _cert_course("Distinction",    "/cert/2", score=2307, reg_thr=1600, dist_thr=2000),
            # нет cert_link → ни один не применяется
            _cert_course("No cert",        None,      score=200,  reg_thr=100,  dist_thr=150),
            # score < reg_thr → ни один
            _cert_course("Below reg",      "/cert/4", score=50,   reg_thr=95,  dist_thr=105),
        ]

    def test_has_regular_cert(self):
        """Обычный: есть cert_link, score >= reg, score < dist."""
        result = apply_filters(self._courses(), **_apply(has_regular_cert=True))
        assert len(result) == 1
        assert result[0]["title"] == "Regular only"

    def test_has_distinction_cert(self):
        """С отличием: есть cert_link, score >= dist."""
        result = apply_filters(self._courses(), **_apply(has_distinction_cert=True))
        assert len(result) == 1
        assert result[0]["title"] == "Distinction"

    def test_no_cert_link_excluded(self):
        """Курс без cert_link не попадает ни в один фильтр."""
        courses = [_cert_course("No cert", None, score=200, reg_thr=100, dist_thr=150)]
        assert apply_filters(courses, **_apply(has_regular_cert=True)) == []
        assert apply_filters(courses, **_apply(has_distinction_cert=True)) == []

    def test_no_filter_returns_all(self):
        result = apply_filters(self._courses(), **_apply())
        assert len(result) == 4

    def test_empty_list(self):
        assert apply_filters([], **_apply(has_regular_cert=True)) == []
        assert apply_filters([], **_apply(has_distinction_cert=True)) == []

    def test_regular_and_distinction_do_not_overlap(self):
        """Обычный и с отличием не пересекаются."""
        courses = self._courses()
        reg = {c["title"] for c in apply_filters(courses, **_apply(has_regular_cert=True))}
        dist = {c["title"] for c in apply_filters(courses, **_apply(has_distinction_cert=True))}
        assert reg.isdisjoint(dist)

    def test_no_dist_threshold_treated_as_regular(self):
        """Если dist_threshold не задан — сертификат считается обычным."""
        c = _cert_course("No dist thr", "/cert/x", score=100, reg_thr=80, dist_thr=None)
        assert apply_filters([c], **_apply(has_regular_cert=True)) == [c]
        assert apply_filters([c], **_apply(has_distinction_cert=True)) == []
