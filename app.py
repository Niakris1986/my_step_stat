"""FastAPI-приложение локальной статистики курсов Stepik.

Показывает список курсов пользователя с фильтрами, сортировкой
и статистикой покупок.
"""

import json
import logging
import shutil
import threading
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

import stepik_debug
from filters import apply_filters, sort_courses, SORT_MAP
from stats import build_purchase_stats
from utils import format_money, to_bool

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

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(exist_ok=True)

# Максимальный размер загружаемого чека (10 МБ).
MAX_RECEIPT_SIZE = 10 * 1024 * 1024

# Канонический файл с курсами. Именно в него пишет stepik_debug.save_json().
COURSES_FILE = BASE_DIR / "my_courses.json"
# Резервный файл, который save_json() использует только если не удалось
# записать основной. Читаем его лишь как fallback — с предупреждением в лог.
FALLBACK_COURSES_FILE = BASE_DIR / "my_courses.json.new"

# Файл для личных отметок «курс пройден» (независимо от API Stepik).
COMPLETIONS_FILE = BASE_DIR / "my_completions.json"

INDEX_TEMPLATE = "index.html"
DEFAULT_SORT = "created"
DEFAULT_ORDER = "desc"


# ------------------------------------------------------------
# APP / TEMPLATES
# ------------------------------------------------------------
app = FastAPI(title="My Stepik Courses")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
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


# ------------------------------------------------------------
# PERSONAL COMPLETIONS
# ------------------------------------------------------------
def load_completions() -> set:
    """Загружает множество ID курсов, отмеченных пользователем как пройденные."""
    if COMPLETIONS_FILE.exists():
        try:
            data = json.loads(COMPLETIONS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return set(data)
        except Exception as e:
            logger.error("Error loading completions: %s", e)
    return set()


def save_completions(completions: set) -> None:
    """Сохраняет множество ID курсов в файл."""
    content = json.dumps(sorted(completions), ensure_ascii=False, indent=2)
    with open(COMPLETIONS_FILE, "w", encoding="utf-8") as f:
        f.write(content)


# ------------------------------------------------------------
# PARAMS / FILTERING
# ------------------------------------------------------------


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
    is_open: Optional[str] = None,
    passed_no_cert: Optional[str] = None,
    awaiting_cert: Optional[str] = None,
    has_certificate: Optional[str] = None,
    no_certificate: Optional[str] = None,
    not_completed: Optional[str] = None,
    personally_done: Optional[str] = None,
    personally_not_done: Optional[str] = None,
    no_quizzes_no_challenges: Optional[str] = None,
    has_regular_cert: Optional[str] = None,
    has_distinction_cert: Optional[str] = None,
):
    all_courses = load_courses()
    completions_set = load_completions()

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
        "is_open": to_bool(is_open),
        "passed_no_cert": to_bool(passed_no_cert),
        "awaiting_cert": to_bool(awaiting_cert),
        "has_certificate": to_bool(has_certificate),
        "no_certificate": to_bool(no_certificate),
        "not_completed": to_bool(not_completed),
        "personally_done": to_bool(personally_done),
        "personally_not_done": to_bool(personally_not_done),
        "no_quizzes_no_challenges": to_bool(no_quizzes_no_challenges),
        "has_regular_cert": to_bool(has_regular_cert),
        "has_distinction_cert": to_bool(has_distinction_cert),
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
        is_open=params["is_open"],
        passed_no_cert=params["passed_no_cert"],
        awaiting_cert=params["awaiting_cert"],
        has_certificate=params["has_certificate"],
        no_certificate=params["no_certificate"],
        not_completed=params["not_completed"],
        personally_done=params["personally_done"],
        personally_not_done=params["personally_not_done"],
        no_quizzes_no_challenges=params["no_quizzes_no_challenges"],
        has_regular_cert=params["has_regular_cert"],
        has_distinction_cert=params["has_distinction_cert"],
        completions=completions_set,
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
            "completions_set": completions_set,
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


@app.post("/sync")
async def sync_courses(background_tasks: BackgroundTasks):
    """Запускает синхронизацию данных Stepik в фоне."""

    # Флаг занимается синхронно, в момент запроса: если синхронизация
    # уже идёт, второй запуск не планируем вовсе.
    if not _try_acquire_sync():
        logger.info("Sync already running, request ignored")
        return RedirectResponse(url="/?message=Sync+already+running", status_code=303)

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
    return RedirectResponse(url="/?message=Sync+started+in+background", status_code=303)


@app.post("/courses/{course_id}/toggle-complete")
async def toggle_complete(course_id: int, request: Request):
    """Переключает личную отметку «курс пройден» для курса."""
    completions = load_completions()
    if course_id in completions:
        completions.discard(course_id)
    else:
        completions.add(course_id)
    save_completions(completions)
    # Возвращаемся на страницу с теми же параметрами
    referer = request.headers.get("referer", "/")
    return RedirectResponse(url=referer, status_code=303)


@app.post("/receipts/{course_id}/upload")
async def upload_receipt(course_id: int, file: UploadFile = File(...)):
    """Сохраняет PDF-чек для курса."""
    if file.content_type not in ("application/pdf", "application/octet-stream"):
        raise HTTPException(status_code=400, detail="Только PDF-файлы разрешены")

    content = await file.read()
    if len(content) > MAX_RECEIPT_SIZE:
        raise HTTPException(status_code=400, detail="Файл превышает 10 МБ")

    # Дополнительная проверка по сигнатуре PDF (%PDF-)
    if not content.startswith(b"%PDF-"):
        raise HTTPException(status_code=400, detail="Файл не является корректным PDF")

    receipt_path = RECEIPTS_DIR / f"{course_id}.pdf"
    with open(receipt_path, "wb") as f:
        f.write(content)
    return RedirectResponse(url="/?message=Receipt+uploaded", status_code=303)


@app.get("/receipts/{course_id}/download")
async def download_receipt(course_id: int):
    """Возвращает PDF-чек для скачивания."""
    receipt_path = RECEIPTS_DIR / f"{course_id}.pdf"
    if not receipt_path.exists():
        return RedirectResponse(url="/?message=Receipt+not+found", status_code=303)
    return FileResponse(
        path=str(receipt_path),
        media_type="application/pdf",
        filename=f"receipt_{course_id}.pdf",
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8002)
