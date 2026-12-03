"""FastAPI-приложение локальной статистики курсов Stepik.

Показывает список курсов пользователя с фильтрами, сортировкой
и статистикой покупок.
"""

import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import BackgroundTasks, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import stepik_debug

# ------------------------------------------------------------
# CONFIG / CONSTANTS
# ------------------------------------------------------------
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

COURSES_FILE = Path("my_courses.json")
NEW_COURSES_FILE = Path("my_courses.json.new")

INDEX_TEMPLATE = "index.html.bak"
DEFAULT_SORT = "created"
DEFAULT_ORDER = "desc"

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
}

# Ключи сортировки, для которых пустое значение трактуется как 0 (числовые).
NUMERIC_SORT_KEYS = (
    "learners_count",
    "score",
    "percent",
    "readiness",
    "purchase_amount",
)

_TRUE_VALUES = {"true", "1", "yes"}
_FALSE_VALUES = {"false", "0", "no"}


# ------------------------------------------------------------
# APP / TEMPLATES
# ------------------------------------------------------------
if not os.path.exists("static"):
    os.makedirs("static")

app = FastAPI(title="My Stepik Courses")
templates = Jinja2Templates(directory="templates")


def format_money(value: Any) -> Any:
    """Форматирует число: 3078.0 -> '3 078', 450.5 -> '450,50'."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return value

    if num == int(num):
        return f"{int(num):,}".replace(",", " ")
    return f"{num:,.2f}".replace(",", " ").replace(".", ",")


templates.env.filters["money"] = format_money


# ------------------------------------------------------------
# DATA LOADING
# ------------------------------------------------------------
def load_courses() -> list:
    """Загружает список курсов из основного или альтернативного файла."""
    file_to_load = NEW_COURSES_FILE if NEW_COURSES_FILE.exists() else COURSES_FILE

    if not file_to_load.exists():
        return []

    try:
        data = file_to_load.read_text(encoding="utf-8")
        return json.loads(data) if data else []
    except Exception as e:
        logger.error("Error loading courses: %s", e, exc_info=True)
        return []


def get_nested_value(obj: Any, path: str) -> Any:
    """Безопасно получает значение из вложенного словаря по пути 'key1.key2'."""
    val = obj
    for part in path.split("."):
        if not isinstance(val, dict):
            return None
        val = val.get(part)
    return val


# ------------------------------------------------------------
# PARAMS / FILTERING
# ------------------------------------------------------------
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

    # Комбинированный фильтр: платные И не купленные курсы.
    if unbought_paid:
        filtered = [
            c for c in filtered
            if c.get("course_data", {}).get("is_paid") is True
            and not c.get("is_purchased")
        ]

    if language:
        filtered = [
            c for c in filtered
            if c.get("course_data", {}).get("language") == language
        ]

    return filtered

# ------------------------------------------------------------
# SORTING
# ------------------------------------------------------------
def _make_sort_key(key_path: str) -> Callable[[dict], Any]:
    """Создаёт функцию-ключ сортировки для указанного пути."""
    is_numeric = any(x in key_path for x in NUMERIC_SORT_KEYS)

    def sort_key(item: dict) -> Any:
        val = get_nested_value(item, key_path)
        if val is None:
            return 0 if is_numeric else ""
        return val

    return sort_key


def sort_courses(courses: list, sort: str, order: str) -> list:
    """Сортирует курсы по выбранному полю и направлению."""
    key_path = SORT_MAP.get(sort, SORT_MAP[DEFAULT_SORT])
    return sorted(courses, key=_make_sort_key(key_path), reverse=(order == "desc"))


# ------------------------------------------------------------
# PURCHASE STATS
# ------------------------------------------------------------
def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def build_purchase_stats(all_courses: list) -> dict:
    """Считает статистику покупок по всем курсам (не по отфильтрованным)."""
    purchased = [c for c in all_courses if c.get("is_purchased")]

    # "Без промокода" = сумма текущих прайс-цен купленных курсов.
    full_price_total = round(sum(_to_float(c.get("price")) for c in purchased), 2)
    paid_total = round(sum(c.get("purchase_amount") or 0 for c in purchased), 2)

    return {
        "count": len(purchased),
        "total_amount": paid_total,
        "full_price_amount": full_price_total,
        "saved_amount": round(full_price_total - paid_total, 2),
        "with_promo": sum(1 for c in purchased if c.get("purchase_promo_code")),
    }


# ------------------------------------------------------------
# ROUTES
# ------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    sort: str = DEFAULT_SORT,
    order: str = DEFAULT_ORDER,
    is_paid: Optional[str] = None,
    is_archived: Optional[str] = None,
    is_favorite: Optional[str] = None,
    is_purchased: Optional[str] = None,
    language: Optional[str] = None,
    with_certificate: Optional[str] = None,
    unbought_paid: Optional[str] = None,
    q: Optional[str] = None,
):
    all_courses = load_courses()

    b_is_paid = to_bool(is_paid)
    b_is_archived = to_bool(is_archived)
    b_is_favorite = to_bool(is_favorite)
    b_is_purchased = to_bool(is_purchased)
    b_with_certificate = to_bool(with_certificate)
    b_unbought_paid = to_bool(unbought_paid)

    filtered = apply_filters(
        all_courses,
        q=q,
        is_paid=b_is_paid,
        is_archived=b_is_archived,
        is_favorite=b_is_favorite,
        is_purchased=b_is_purchased,
        with_certificate=b_with_certificate,
        language=language,
        unbought_paid=b_unbought_paid,
    )

    purchase_stats = build_purchase_stats(all_courses)

    filtered = sort_courses(filtered, sort, order)

    languages = sorted({
        c.get("course_data", {}).get("language")
        for c in all_courses
        if c.get("course_data", {}).get("language")
    })

    return templates.TemplateResponse(
        request=request,
        name=INDEX_TEMPLATE,
        context={
            "courses": filtered,
            "total": len(all_courses),
            "found": len(filtered),
            "languages": languages,
            "purchase_stats": purchase_stats,
            "params": {
                "sort": sort,
                "order": order,
                "is_paid": b_is_paid,
                "is_archived": b_is_archived,
                "is_favorite": b_is_favorite,
                "is_purchased": b_is_purchased,
                "language": language,
                "with_certificate": b_with_certificate,
                "unbought_paid": b_unbought_paid,
                "q": q,
            },
        },
    )


@app.get("/sync")
async def sync_courses(background_tasks: BackgroundTasks):
    """Запускает синхронизацию данных Stepik в фоне."""

    def run_sync() -> None:
        logger.info("Starting sync...")
        try:
            stepik_debug.main()
            logger.info("Sync completed successfully")
        except Exception as e:
            logger.error("Sync failed: %s", e)

    background_tasks.add_task(run_sync)
    return RedirectResponse(url="/?message=Sync+started+in+background")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8002)
