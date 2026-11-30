import os
import json
import logging
from typing import List, Optional, Any
from pathlib import Path

from fastapi import FastAPI, Request, Query, BackgroundTasks
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles

import stepik_debug

# Настройка логирования
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="My Stepik Courses")

# Попытка создать папку static если её нет
if not os.path.exists("static"):
    os.makedirs("static")

# app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")


def format_money(value):
    """Форматирует число: 3078.0 -> '3 078', 450.5 -> '450,50'."""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return value

    if num == int(num):
        s = f"{int(num):,}".replace(",", " ")
    else:
        s = f"{num:,.2f}".replace(",", " ").replace(".", ",")
    return s


templates.env.filters["money"] = format_money

COURSES_FILE = Path("my_courses.json")
NEW_COURSES_FILE = Path("my_courses.json.new")

def load_courses():
    file_to_load = COURSES_FILE
    if NEW_COURSES_FILE.exists():
        file_to_load = NEW_COURSES_FILE

    if not file_to_load.exists():
        return []
    try:
        with open(file_to_load, "r", encoding="utf-8") as f:
            data = f.read()
            if not data:
                return []
            return json.loads(data)
    except Exception as e:
        logger.error(f"Error loading courses: {e}", exc_info=True)
        return []

def get_nested_value(obj: Any, path: str) -> Any:
    """Безопасное получение значения из вложенного словаря по пути 'key1.key2'"""
    parts = path.split('.')
    val = obj
    for part in parts:
        if isinstance(val, dict):
            val = val.get(part)
        else:
            return None
    return val

@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    sort: str = "created", # По умолчанию как на stepstat
    order: str = "desc",
    is_paid: Optional[str] = None,
    is_archived: Optional[str] = None,
    is_favorite: Optional[str] = None,
    is_purchased: Optional[str] = None,
    language: Optional[str] = None,
    with_certificate: Optional[str] = None,
    q: Optional[str] = None
):
    all_courses = load_courses()
    filtered = all_courses

    # Преобразование строковых параметров в булевы
    def to_bool(val):
        if not val: return None
        v = str(val).lower()
        if v in ("true", "1", "yes"): return True
        if v in ("false", "0", "no"): return False
        return None

    b_is_paid = to_bool(is_paid)
    b_is_archived = to_bool(is_archived)
    b_is_favorite = to_bool(is_favorite)
    b_is_purchased = to_bool(is_purchased)
    b_with_certificate = to_bool(with_certificate)

    # 1. Фильтрация
    if q:
        q_lower = q.lower()
        q_words = q_lower.split()

        def matches_query(text):
            if not text:
                return False
            text_lower = text.lower()
            text_words = text_lower.split()
            # Для каждого слова из поискового запроса проверяем,
            # есть ли в тексте слово, которое начинается с этого запроса
            for qw in q_words:
                match_found = False
                for tw in text_words:
                    if tw.startswith(qw):
                        match_found = True
                        break
                if not match_found:
                    return False # Все слова запроса должны иметь совпадение по началу какого-либо слова в тексте
            return True

        filtered = [c for c in filtered if matches_query(c.get("title")) or matches_query(c.get("summary")) or matches_query(c.get("owner_name"))]

    if b_is_paid is not None:
        filtered = [c for c in filtered if c.get("course_data", {}).get("is_paid") == b_is_paid]

    if b_is_archived is not None:
        filtered = [c for c in filtered if c.get("course_data", {}).get("is_archived") == b_is_archived]

    if b_is_favorite is not None:
        filtered = [c for c in filtered if c.get("course_data", {}).get("is_favorite") == b_is_favorite]

    if b_is_purchased is not None:
        filtered = [c for c in filtered if c.get("is_purchased") == b_is_purchased]

    if b_with_certificate is not None:
        filtered = [c for c in filtered if c.get("course_data", {}).get("with_certificate") == b_with_certificate]

    if language:
        filtered = [c for c in filtered if c.get("course_data", {}).get("language") == language]

    # Статистика покупок по всем курсам (не по отфильтрованным)
    purchased_all = [c for c in all_courses if c.get("is_purchased")]

    purchase_stats = {
        "count": len(purchased_all),
        "total_amount": round(sum(
            c.get("purchase_amount") or 0 for c in purchased_all
        ), 2),
        "with_promo": sum(
            1 for c in purchased_all if c.get("purchase_promo_code")
        ),
    }

    # 2. Сортировка
    sort_map = {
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

    key_path = sort_map.get(sort, "course_data.create_date")

    def sort_key(item):
        val = get_nested_value(item, key_path)
        if val is None:
            # Для числовых полей возвращаем 0, для строк ""
            # Прогресс и готовность (readiness) - числа
            # Количество студентов (learners_count) - число
            if any(x in key_path for x in ['learners_count', 'score', 'percent', 'readiness', 'purchase_amount']):
                return 0
            return ""
        return val

    filtered.sort(key=sort_key, reverse=(order == "desc"))

    # Сбор уникальных языков для фильтра
    languages = sorted(list(set(c.get("course_data", {}).get("language") for c in all_courses if c.get("course_data", {}).get("language"))))

    return templates.TemplateResponse(
        request=request,
        name="index.html",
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
                "q": q
            }
        }
    )

@app.get("/sync")
async def sync_courses(background_tasks: BackgroundTasks):
    # Запускаем синхронизацию в фоне, так как она долгая
    def run_sync():
        logger.info("Starting sync...")
        try:
            stepik_debug.main()
            logger.info("Sync completed successfully")
        except Exception as e:
            logger.error(f"Sync failed: {e}")

    background_tasks.add_task(run_sync)
    return RedirectResponse(url="/?message=Sync+started+in+background")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8002)
