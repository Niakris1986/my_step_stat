"""FastAPI-приложение локальной статистики курсов Stepik.

Показывает список курсов пользователя с фильтрами, сортировкой
и статистикой покупок.
"""

import json
import logging
import shutil
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import BackgroundTasks, FastAPI, File, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

import stepik_debug

# ------------------------------------------------------------
# CONFIG / CONSTANTS
# ------------------------------------------------------------
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Корневая директория проекта (рядом с app.py).
# Использование __file__ вместо CWD гарантирует корректную работу
# при запуске сервера из любой рабочей директории.
BASE_DIR = Path(__file__).parent

# Папка для PDF-чеков купленных курсов. Файлы хранятся как {course_id}.pdf.
RECEIPTS_DIR = BASE_DIR / "receipts"
RECEIPTS_DIR.mkdir(exist_ok=True)

# Канонический файл с курсами. Именно в него пишет stepik_debug.save_json().
COURSES_FILE = BASE_DIR / "my_courses.json"
# Резервный файл, который save_json() использует только если не удалось
# записать основной. Читаем его лишь как fallback — с предупреждением в лог.
FALLBACK_COURSES_FILE = BASE_DIR / "my_courses.json.new"

INDEX_TEMPLATE = "index.html"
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

_TRUE_VALUES = {"true", "1", "yes"}
_FALSE_VALUES = {"false", "0", "no"}


# ------------------------------------------------------------
# APP / TEMPLATES
# ------------------------------------------------------------
app = FastAPI(title="My Stepik Courses")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.middleware("http")
async def add_no_store_header(request: Request, call_next):
    """Запрещает браузеру кэшировать HTML-страницы.

    Данные курсов меняются после синхронизации, а шаблон/фильтры — после
    правок, поэтому отдаём страницу с no-store, чтобы браузер не показывал
    устаревшую версию (и не требовал ручного Ctrl+F5).
    """
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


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
# DATA LOADING (с in-memory кэшем)
# ------------------------------------------------------------
# Файл курсов весит ~65 МБ, а его чтение + json.loads занимает ~0.7 с.
# Парсить его заново на каждый запрос (клик по фильтру, поиск, сортировка)
# слишком дорого, поэтому держим распарсенный список в памяти и
# перечитываем только когда файл на диске изменился.
_courses_cache: Optional[list] = None
_courses_cache_sig: Optional[tuple] = None
_courses_cache_lock = threading.Lock()


def invalidate_courses_cache() -> None:
    """Сбрасывает in-memory кэш курсов.

    Вызывается явно после успешной синхронизации, а также как страховка
    при внешних изменениях файла (кэш и так инвалидируется по сигнатуре).
    """
    global _courses_cache, _courses_cache_sig
    with _courses_cache_lock:
        _courses_cache = None
        _courses_cache_sig = None


def _file_signature(path: Path) -> Optional[tuple]:
    """Возвращает сигнатуру файла (mtime_ns, size) или None, если файла нет."""
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _read_courses_file(path: Path) -> list:
    """Читает и парсит JSON-файл с курсами."""
    data = path.read_text(encoding="utf-8")
    parsed = json.loads(data) if data else []
    return parsed if isinstance(parsed, list) else []


def _pick_courses_source() -> Path:
    """Выбирает актуальный файл-источник: основной, иначе резервный."""
    if COURSES_FILE.exists():
        return COURSES_FILE
    return FALLBACK_COURSES_FILE


def load_courses() -> list:
    """Загружает список курсов, используя кэш в памяти.

    Кэш инвалидируется автоматически, когда меняется файл на диске
    (mtime или размер) — например, после синхронизации. Благодаря этому
    повторные запросы с фильтрами не перечитывают 65 МБ JSON.
    """
    global _courses_cache, _courses_cache_sig

    source = _pick_courses_source()

    if not source.exists():
        return []

    sig = _file_signature(source)
    if sig is None:
        return []

    # Быстрый путь: файл не менялся — отдаём из памяти.
    if _courses_cache is not None and _courses_cache_sig == sig:
        return _courses_cache

    # Медленный путь: читаем и парсим под блокировкой, чтобы параллельные
    # запросы не парсили файл одновременно.
    with _courses_cache_lock:
        # Повторная проверка после захвата блокировки (двойная проверка).
        sig = _file_signature(source)
        if _courses_cache is not None and _courses_cache_sig == sig:
            return _courses_cache

        if source is FALLBACK_COURSES_FILE:
            logger.warning(
                "Using fallback courses file %s "
                "(primary %s missing)",
                FALLBACK_COURSES_FILE,
                COURSES_FILE,
            )

        try:
            _courses_cache = _read_courses_file(source)
            _courses_cache_sig = sig
            logger.info("Loaded %d courses from %s", len(_courses_cache), source)
        except Exception as e:
            logger.error("Error loading %s: %s", source, e, exc_info=True)
            # Если основной файл не читается — пробуем резервный.
            if source is COURSES_FILE and FALLBACK_COURSES_FILE.exists():
                try:
                    _courses_cache = _read_courses_file(FALLBACK_COURSES_FILE)
                    _courses_cache_sig = _file_signature(FALLBACK_COURSES_FILE)
                    logger.warning(
                        "Loaded courses from fallback file %s",
                        FALLBACK_COURSES_FILE,
                    )
                except Exception as e2:
                    logger.error(
                        "Error loading %s: %s", FALLBACK_COURSES_FILE, e2,
                        exc_info=True,
                    )
                    return _courses_cache or []
            else:
                return _courses_cache or []

        return _courses_cache or []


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
    difficulty: Optional[str],
    high_progress: Optional[bool],
    draft_or_closed: Optional[bool],
    passed_no_cert: Optional[bool],
    awaiting_cert: Optional[bool],
    has_certificate: Optional[bool],
    no_certificate: Optional[bool],
    not_completed: Optional[bool],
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

    # Черновики (is_public=False) и/или закрытые (is_enabled=False).
    if draft_or_closed:
        filtered = [
            c for c in filtered
            if not c.get("course_data", {}).get("is_public", True)
            or not c.get("course_data", {}).get("is_enabled", True)
        ]

    return filtered

# ------------------------------------------------------------
# SORTING
# ------------------------------------------------------------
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

    # Платные, но не купленные — сумма их текущих цен.
    not_bought = [
        c for c in all_courses
        if c.get("course_data", {}).get("is_paid") and not c.get("is_purchased")
    ]
    not_bought_total = round(sum(_to_float(c.get("price")) for c in not_bought), 2)

    return {
        "count": len(purchased),
        "total_amount": paid_total,
        "full_price_amount": full_price_total,
        "saved_amount": round(full_price_total - paid_total, 2),
        "with_promo": sum(1 for c in purchased if c.get("purchase_promo_code")),
        "not_bought_total": not_bought_total,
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
    message: Optional[str] = None,
    difficulty: Optional[str] = None,
    high_progress: Optional[str] = None,
    draft_or_closed: Optional[str] = None,
    passed_no_cert: Optional[str] = None,
    awaiting_cert: Optional[str] = None,
    has_certificate: Optional[str] = None,
    no_certificate: Optional[str] = None,
    not_completed: Optional[str] = None,
):
    all_courses = load_courses()

    params = {
        "sort": sort,
        "order": order,
        "is_paid": to_bool(is_paid),
        "is_archived": to_bool(is_archived),
        "is_favorite": to_bool(is_favorite),
        "is_purchased": to_bool(is_purchased),
        "language": language,
        "with_certificate": to_bool(with_certificate),
        "unbought_paid": to_bool(unbought_paid),
        "high_progress": to_bool(high_progress),
        "difficulty": difficulty,
        "draft_or_closed": to_bool(draft_or_closed),
        "passed_no_cert": to_bool(passed_no_cert),
        "awaiting_cert": to_bool(awaiting_cert),
        "has_certificate": to_bool(has_certificate),
        "no_certificate": to_bool(no_certificate),
        "not_completed": to_bool(not_completed),
        "q": q,
    }

    filtered = apply_filters(
        all_courses,
        q=params["q"],
        is_paid=params["is_paid"],
        is_archived=params["is_archived"],
        is_favorite=params["is_favorite"],
        is_purchased=params["is_purchased"],
        with_certificate=params["with_certificate"],
        language=params["language"],
        unbought_paid=params["unbought_paid"],
        difficulty=params["difficulty"],
        high_progress=params["high_progress"],
        draft_or_closed=params["draft_or_closed"],
        passed_no_cert=params["passed_no_cert"],
        awaiting_cert=params["awaiting_cert"],
        has_certificate=params["has_certificate"],
        no_certificate=params["no_certificate"],
        not_completed=params["not_completed"],
    )

    purchase_stats = build_purchase_stats(all_courses)
    filtered = sort_courses(filtered, params["sort"], params["order"])

    languages = sorted({
        c.get("course_data", {}).get("language")
        for c in all_courses
        if c.get("course_data", {}).get("language")
    })

    receipts_set = {int(p.stem) for p in RECEIPTS_DIR.glob("*.pdf")}

    return templates.TemplateResponse(
        request=request,
        name=INDEX_TEMPLATE,
        context={
            "courses": filtered,
            "total": len(all_courses),
            "found": len(filtered),
            "languages": languages,
            "purchase_stats": purchase_stats,
            "message": message,
            "receipts_set": receipts_set,
            "params": params,
        },
    )


# Флаг "синхронизация уже идёт". Не даёт двойному клику по кнопке
# запустить второй параллельный шаг stepik_debug.main(): два прогона
# одновременно перезаписывают my_courses.json / my_subscriptions.json /
# my_payments.json / stepik_token.json и могут испортить данные.
_sync_lock = threading.Lock()
_sync_running = False


def _try_acquire_sync() -> bool:
    """Пытается занять флаг синхронизации. True — если удалось."""
    global _sync_running
    with _sync_lock:
        if _sync_running:
            return False
        _sync_running = True
        return True


def _release_sync() -> None:
    global _sync_running
    with _sync_lock:
        _sync_running = False


@app.get("/sync")
async def sync_courses(background_tasks: BackgroundTasks):
    """Запускает синхронизацию данных Stepik в фоне."""

    # Флаг занимается синхронно, в момент запроса: если синхронизация
    # уже идёт, второй запуск не планируем вовсе.
    if not _try_acquire_sync():
        logger.info("Sync already running, request ignored")
        return RedirectResponse(url="/?message=Sync+already+running")

    def run_sync() -> None:
        logger.info("Starting sync...")
        try:
            stepik_debug.main()
            # Гарантированно сбрасываем кэш сразу после успешной
            # синхронизации, не полагаясь только на сигнатуру файла.
            invalidate_courses_cache()
            logger.info("Sync completed, course cache invalidated")
        except Exception as e:
            logger.error("Sync failed: %s", e)
        finally:
            # Флаг снимаем всегда — и при ошибке, и при успехе,
            # иначе после одного сбоя синхронизация «залипнет».
            _release_sync()

    background_tasks.add_task(run_sync)
    return RedirectResponse(url="/?message=Sync+started+in+background")


@app.post("/receipts/{course_id}/upload")
async def upload_receipt(course_id: int, file: UploadFile = File(...)):
    """Сохраняет PDF-чек для курса."""
    receipt_path = RECEIPTS_DIR / f"{course_id}.pdf"
    with open(receipt_path, "wb") as f:
        shutil.copyfileobj(file.file, f)
    return RedirectResponse(url="/?message=Receipt+uploaded", status_code=303)


@app.get("/receipts/{course_id}/download")
async def download_receipt(course_id: int):
    """Возвращает PDF-чек для скачивания."""
    receipt_path = RECEIPTS_DIR / f"{course_id}.pdf"
    if not receipt_path.exists():
        return RedirectResponse(url="/?message=Receipt+not+found")
    return FileResponse(
        path=str(receipt_path),
        media_type="application/pdf",
        filename=f"receipt_{course_id}.pdf",
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8002)
