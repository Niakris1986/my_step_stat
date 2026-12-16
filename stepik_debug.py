
import os
import sys
import io
import json
import time
import secrets
import threading
import webbrowser
import requests

from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlencode, urlparse, parse_qs
from concurrent.futures import ThreadPoolExecutor, as_completed
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")


# ------------------------------------------------------------
# CONSOLE ENCODING
# ------------------------------------------------------------
def _make_console_utf8_safe() -> None:
    """Не даёт print() упасть на символах вне кодировки консоли.

    На Windows stdout при запуске из другого процесса (например, из
    FastAPI-сервера) часто открыт в cp1251. Названия курсов Stepik
    содержат эмодзи (например, 🐍), и print(эмодзи) роняет весь
    sync с UnicodeEncodeError. Переключаем поток в utf-8 с заменой
    непечатаемых символов вместо исключения.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue

        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if encoding in ("utf8", "utf8mb4"):
            continue

        # Попытка №1: перенастроить сам поток (обычный запуск скрипта).
        try:
            reconfigure(encoding="utf-8", errors="replace")
            if (getattr(stream, "encoding", "") or "").lower().replace("-", "") == "utf8":
                continue
        except (ValueError, OSError):
            pass

        # Попытка №2: поток обёрнут другим инструментом (uvicorn, pytest),
        # reconfigure() ему не указ — подменяем поток своей текстовой
        # обёрткой поверх бинарного буфера.
        buffer = getattr(stream, "buffer", None)
        if buffer is None:
            continue

        wrapper = io.TextIOWrapper(
            buffer, encoding="utf-8", errors="replace",
            line_buffering=True, write_through=True,
        )
        if stream is sys.stdout:
            sys.stdout = wrapper
        elif stream is sys.stderr:
            sys.stderr = wrapper


_make_console_utf8_safe()


# ------------------------------------------------------------
# CONFIG
# ------------------------------------------------------------
CLIENT_ID = os.getenv("CLIENT_ID")
CLIENT_SECRET = os.getenv("CLIENT_SECRET")

REDIRECT_URI = "http://localhost:8000/callback"
AUTH_URL = "https://stepik.org/oauth2/authorize/"
TOKEN_URL = "https://stepik.org/oauth2/token/"
API_URL = "https://stepik.org/api/"

BASE_DIR = Path(__file__).parent

TOKEN_FILE = BASE_DIR / "stepik_token.json"
SUBSCRIPTIONS_FILE = BASE_DIR / "my_subscriptions.json"
OUTPUT_FILE = BASE_DIR / "my_courses.json"
MISSING_FILE = BASE_DIR / "missing_courses.json"
PAYMENTS_FILE = BASE_DIR / "my_payments.json"

MAX_WORKERS = 8
BATCH_SIZE = 50
PAGE_GROUP_SIZE = 32
REQUEST_TIMEOUT = 60

USE_CACHE = True
# Сколько секунд считать кэш платежей актуальным. Платежи качаются
# при каждой синхронизации, если кэш старше этого TTL.
# 0 = всегда перекачивать (рекомендуется: новые покупки сразу видны).
# Пример: 3600 = не перекачивать, если кэш свежее 1 часа.
PAYMENTS_CACHE_TTL = 0

local = threading.local()


# ------------------------------------------------------------
# HTTP SESSION
# ------------------------------------------------------------
def get_session(token):
    if not hasattr(local, "session") or local.token != token:
        session = requests.Session()
        session.headers.update({
            "Authorization": f"Bearer {token}"
        })

        retry = Retry(
            total=5,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            respect_retry_after_header=True
        )

        adapter = HTTPAdapter(max_retries=retry)
        session.mount("https://", adapter)

        local.session = session
        local.token = token

    return local.session


def api_get(token, endpoint, params=None):
    response = get_session(token).get(
        API_URL + endpoint,
        params=params,
        timeout=REQUEST_TIMEOUT
    )
    response.raise_for_status()
    return response.json()


def save_json(filename, data):
    # Пишем СРАЗУ в целевой файл (перезаписываем содержимое), а не через
    # временный + rename. На этой машине rename/replace/unlink целевого
    # файла падает с WinError 5/32, даже когда файл никто не держит
    # (антивирус/SysMain/отложенное сканирование). Перезапись
    # содержимого по тому же пути работает всегда.
    content = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        with open(filename, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception as e:
        print(f"Error saving {filename}: {e}")
        # Если файл занят на запись — пробуем записать в новый файл
        alt_name = filename.with_name(filename.name + ".new")
        with open(alt_name, "w", encoding="utf-8") as f:
            f.write(content)
        print(f"Saved to alternative path: {alt_name}")


def load_json(filename):
    try:
        if filename.exists():
            return json.loads(filename.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"Error loading {filename}: {e}")

    alt_name = filename.with_name(filename.name + ".new")
    if alt_name.exists():
        print(f"Loading from alternative path: {alt_name}")
        return json.loads(alt_name.read_text(encoding="utf-8"))

    return None


# ------------------------------------------------------------
# OAUTH2 AUTHORIZATION
# ------------------------------------------------------------
def authorize():
    state = secrets.token_urlsafe(32)
    result = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)

            if parsed.path != "/callback":
                self.send_error(404)
                return

            params = parse_qs(parsed.query)

            if params.get("state", [None])[0] != state:
                self.send_error(400, "Invalid OAuth state")
                return

            result["code"] = params.get("code", [None])[0]
            result["error"] = params.get("error", [None])[0]

            success = bool(result["code"])

            self.send_response(200 if success else 400)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()

            message = (
                "Authorization successful"
                if success else "Authorization failed"
            )

            self.wfile.write(
                f"<h2>{message}</h2>You can close this tab.".encode()
            )

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("localhost", 8000), CallbackHandler)
    server.timeout = 180

    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "state": state
    }

    auth_link = AUTH_URL + "?" + urlencode(params)

    print("Opening Stepik authorization page...")

    if not webbrowser.open(auth_link):
        print(f"Open manually: {auth_link}")

    try:
        server.handle_request()
    finally:
        server.server_close()

    if result.get("error"):
        raise RuntimeError(result["error"])

    code = result.get("code")

    if not code:
        raise RuntimeError("Authorization code not received")

    response = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI
        },
        auth=(CLIENT_ID, CLIENT_SECRET),
        timeout=REQUEST_TIMEOUT
    )

    response.raise_for_status()

    token_data = response.json()
    token_data["saved_at"] = time.time()

    save_json(TOKEN_FILE, token_data)

    print("Authorization successful")
    return token_data["access_token"]


def get_token():
    if TOKEN_FILE.exists():
        data = load_json(TOKEN_FILE)

        saved_at = data.get("saved_at")
        expires_in = data.get("expires_in")

        if saved_at is not None and expires_in is not None:
            expires_at = float(saved_at) + float(expires_in)

            if time.time() < expires_at - 120:
                print("Using cached OAuth token")
                return data["access_token"]

        print("Token expired or expiration unknown")

    return authorize()


# ------------------------------------------------------------
# CURRENT USER
# ------------------------------------------------------------
def get_current_user(token):
    data = api_get(token, "stepics/1")
    users = data.get("users", [])

    if not users:
        raise RuntimeError("Could not identify authenticated user")

    user = users[0]

    print(f"User ID: {user['id']}")
    print(f"Name: {user.get('full_name', '')}")

    return user


# ------------------------------------------------------------
# COURSE SUBSCRIPTIONS
# ------------------------------------------------------------
def get_subscriptions_page(token, user_id, page):
    try:
        # Для получения progress_id в подписках иногда нужно явно указывать поля
        # или использовать эндпоинт, который их возвращает.
        # Обычно Stepik API возвращает progress в course-subscriptions, если авторизован.
        data = api_get(
            token,
            "course-subscriptions",
            {"user": user_id, "page": page}
        )

    except requests.exceptions.HTTPError as e:
        if e.response is not None and e.response.status_code == 404:
            return page, None, None
        raise

    subscriptions = data.get("course-subscriptions", [])

    for item in subscriptions:
        if item.get("user") != user_id:
            raise RuntimeError(
                f"Unexpected subscription owner: {item.get('user')}"
            )

    return page, subscriptions, data["meta"]["has_next"]


def download_all_subscriptions(token, user_id):
    results = {}
    page = 1
    last_page = None

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        while last_page is None:
            pages = range(page, page + PAGE_GROUP_SIZE)

            futures = {
                executor.submit(
                    get_subscriptions_page, token, user_id, p
                ): p
                for p in pages
            }

            for future in as_completed(futures):
                p, items, has_next = future.result()

                if items is None:
                    print(f"Page {p}: HTTP 404 (possible end)")
                    continue

                results[p] = (items, has_next)

                if not has_next:
                    if last_page is None:
                        last_page = p
                    else:
                        last_page = min(last_page, p)

            if last_page is None:
                for p in pages:
                    if p not in results:
                        raise RuntimeError(
                            f"Page {p} unavailable before pagination end"
                        )
                    if not results[p][1]:
                        raise RuntimeError(
                            f"Unexpected pagination state on page {p}"
                        )
            else:
                for p in pages:
                    if p <= last_page and p not in results:
                        raise RuntimeError(
                            f"Missing valid subscriptions page {p}"
                        )
                    if p > last_page and p in results:
                        raise RuntimeError(
                            f"Unexpected data after last page: {p}"
                        )

            count = sum(
                len(items)
                for p, (items, _) in results.items()
                if last_page is None or p <= last_page
            )

            scanned = (
                last_page if last_page is not None
                else page + PAGE_GROUP_SIZE - 1
            )

            print(
                f"Scanned pages: 1-{scanned}, "
                f"subscriptions: {count}"
            )

            page += PAGE_GROUP_SIZE

    subscriptions = []

    for p in range(1, last_page + 1):
        if p not in results:
            raise RuntimeError(f"Missing page {p}")

        subscriptions.extend(results[p][0])

    print(f"\nTotal pages: {last_page}")
    print(f"Total subscriptions: {len(subscriptions)}")

    return subscriptions


def get_all_subscriptions(token, user_id):
    if USE_CACHE and SUBSCRIPTIONS_FILE.exists():
        cached = load_json(SUBSCRIPTIONS_FILE)

        if cached and isinstance(cached, dict) and cached.get("user_id") == user_id:
            subscriptions = cached["subscriptions"]

            has_progress_data = any(item.get("progress") for item in subscriptions)

            if has_progress_data and all(
                item.get("user") == user_id
                for item in subscriptions
            ):
                print(
                    f"Loaded {len(subscriptions)} subscriptions from cache"
                )
                return subscriptions
            else:
                if not has_progress_data:
                    print("Subscription cache missing progress data; refreshing")
                else:
                    print("Subscription cache user mismatch; refreshing")
        else:
            print("Subscription cache invalid or empty; refreshing")

    subscriptions = download_all_subscriptions(token, user_id)

    save_json(SUBSCRIPTIONS_FILE, {
        "user_id": user_id,
        "subscriptions": subscriptions
    })

    print(f"Saved subscriptions to {SUBSCRIPTIONS_FILE}")
    return subscriptions


# ------------------------------------------------------------
# COURSE PAYMENTS (real purchases)
# ------------------------------------------------------------
def get_payments_page(token, user_id, page):
    data = api_get(
        token,
        "course-payments",
        {"user": user_id, "page": page}
    )

    payments = data.get("course-payments", [])

    for item in payments:
        if item.get("user") != user_id:
            raise RuntimeError(
                f"Unexpected payment owner: {item.get('user')}"
            )

    return payments, data["meta"]["has_next"]


def download_all_payments(token, user_id):
    payments = []
    page = 1

    while True:
        items, has_next = get_payments_page(token, user_id, page)

        payments.extend(items)

        print(f"Payments page {page}: {len(items)} records")

        if not has_next:
            break

        page += 1

    save_json(PAYMENTS_FILE, {
        "user_id": user_id,
        "fetched_at": time.time(),
        "payments": payments
    })

    print(f"Saved {len(payments)} payments to {PAYMENTS_FILE}")
    return payments


def get_all_payments(token, user_id):
    # Платежи меняются в любой момент (покупка), поэтому кэш платежей
    # ограничен по времени: если он старше PAYMENTS_CACHE_TTL, файл
    # перекачивается заново. Иначе новый купленный курс не получит
    # отметку is_purchased до истечения кэша.
    if USE_CACHE and PAYMENTS_FILE.exists():
        cached = load_json(PAYMENTS_FILE)

        if (
            cached
            and isinstance(cached, dict)
            and cached.get("user_id") == user_id
        ):
            fetched_at = float(cached.get("fetched_at") or 0)
            age = time.time() - fetched_at

            if age < PAYMENTS_CACHE_TTL:
                payments = cached.get("payments", [])
                print(
                    f"Loaded {len(payments)} payments from cache "
                    f"(age {int(age)}s)"
                )
                return payments

            print(
                f"Payments cache is stale (age {int(age)}s); refreshing"
            )
        else:
            print("Payments cache invalid or user mismatch; refreshing")

    return download_all_payments(token, user_id)


def build_purchases(payments):
    """Return {course_id: payment_info} for successful purchases.

    If a course has several successful payments, keep the most recent one.
    """
    purchases = {}

    for item in payments:
        if item.get("status") != "success":
            continue

        cid = item.get("course")
        if not cid:
            continue

        existing = purchases.get(cid)
        if existing is None or (
            item.get("payment_date") or ""
        ) > (existing.get("payment_date") or ""):
            purchases[cid] = item

    return purchases


def parse_amount(value):
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------
# COURSE DETAILS
# ------------------------------------------------------------
def get_courses_batch(token, course_ids):
    params = [("ids[]", cid) for cid in course_ids]
    data = api_get(token, "courses", params)

    return data.get("courses", [])


def get_course_details(token, course_ids):
    batches = [
        course_ids[i:i + BATCH_SIZE]
        for i in range(0, len(course_ids), BATCH_SIZE)
    ]

    courses = {}
    total = len(batches)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(get_courses_batch, token, batch): batch
            for batch in batches
        }

        for i, future in enumerate(as_completed(futures), 1):
            batch = futures[future]

            try:
                items = future.result()
            except Exception as e:
                print(f"Failed batch {batch}: {e}")
                raise

            for course in items:
                courses[course["id"]] = course

            if i % 10 == 0 or i == total:
                print(
                    f"Course batches: {i}/{total}, "
                    f"loaded {len(courses)} courses"
                )

    missing = sorted(set(course_ids) - set(courses))

    save_json(MISSING_FILE, missing)

    if missing:
        print(f"\nWARNING: {len(missing)} courses not returned")
        print(f"Missing course IDs saved to {MISSING_FILE}")

    return sorted(
        courses.values(),
        key=lambda c: c.get("title", "").lower()
    )


def get_users_batch(token, user_ids):
    params = [("ids[]", uid) for uid in user_ids]
    data = api_get(token, "users", params)
    return data.get("users", [])


def get_users_details(token, user_ids):
    if not user_ids:
        return {}

    batches = [
        user_ids[i:i + BATCH_SIZE]
        for i in range(0, len(user_ids), BATCH_SIZE)
    ]

    users = {}
    total = len(batches)

    print(f"Loading details for {len(user_ids)} users...")

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(get_users_batch, token, batch): batch
            for batch in batches
        }

        for i, future in enumerate(as_completed(futures), 1):
            try:
                items = future.result()
                for user in items:
                    users[user["id"]] = user
            except Exception as e:
                print(f"Failed user batch: {e}")
                raise

            if i % 10 == 0 or i == total:
                print(f"User batches: {i}/{total}, loaded {len(users)} users")

    return users


def get_progresses_batch(token, progress_ids):
    params = [("ids[]", pid) for pid in progress_ids]
    data = api_get(token, "progresses", params)
    return data.get("progresses", [])


def get_progresses_details(token, progress_ids):
    if not progress_ids:
        return {}

    batches = [
        progress_ids[i:i + BATCH_SIZE]
        for i in range(0, len(progress_ids), BATCH_SIZE)
    ]

    progresses = {}
    total = len(batches)

    print(f"Loading progress details for {len(progress_ids)} items...")

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(get_progresses_batch, token, batch): batch
            for batch in batches
        }

        for i, future in enumerate(as_completed(futures), 1):
            try:
                items = future.result()
                for prog in items:
                    progresses[prog["id"]] = prog
            except Exception as e:
                print(f"Failed progress batch: {e}")
                raise

            if i % 10 == 0 or i == total:
                print(
                    f"Progress batches: {i}/{total}, "
                    f"loaded {len(progresses)} items"
                )

    return progresses


# ------------------------------------------------------------
# RESULT
# ------------------------------------------------------------
def save_courses(courses, subscriptions, users=None, progresses=None,
                 purchases=None):
    subscription_map = {}
    users = users or {}
    progresses = progresses or {}
    purchases = purchases or {}

    for item in subscriptions:
        subscription_map.setdefault(item["course"], []).append(item)

    result = []

    for course in courses:
        cid = course["id"]

        owner_id = course.get("owner")

        # Собираем имена авторов (инструкторов)
        instructors = course.get("instructors", [])
        author_names = []
        for uid in instructors:
            if uid in users:
                author_names.append(users[uid].get("full_name", ""))

        # Если инструкторов нет, берем владельца
        if not author_names:
            if owner_id and owner_id in users:
                author_names.append(users[owner_id].get("full_name", ""))

        owner_name = ", ".join(filter(None, author_names))

        # Собираем данные о прогрессе
        course_progress = None
        # Ищем progress_id в подписке или в самом курсе
        pid = None
        subs = subscription_map.get(cid, [])
        if subs:
            pid = subs[0].get("progress")

        if not pid:
            pid = course.get("progress")

        if pid and pid in progresses:
            prog = progresses[pid]
            cost = prog.get("cost", 0)
            score = prog.get("score", 0)
            percent = 0
            if cost > 0:
                percent = round((score / cost) * 100, 2)

            # API may return its own percent representing materials progress
            # (steps viewed / total steps), which differs from score-based percent
            api_percent = prog.get("percent")
            materials_percent = round(api_percent, 2) if api_percent is not None else None

            course_progress = {
                "id": pid,
                "score": score,
                "cost": cost,
                "percent": percent,
                "materials_percent": materials_percent,
                "is_passed": prog.get("is_passed", False)
            }

        # Платный ли курс и куплен ли он
        is_paid = course.get("is_paid", False)
        price = course.get("price")
        currency = course.get("currency_code", "RUB")

        # Покупка определяется ТОЛЬКО по успешному платежу (course-payments).
        # Наличие подписки/записи на платный курс НЕ означает покупку:
        # на Stepik платные курсы доступны для просмотра без оплаты.
        payment = purchases.get(cid)

        is_purchased = payment is not None

        purchase_amount = None
        purchase_promo = None
        purchase_date = None

        if payment:
            purchase_amount = parse_amount(payment.get("amount"))
            purchase_promo = payment.get("promo_code") or None
            purchase_date = payment.get("payment_date")

        result.append({
            "id": cid,
            "title": course.get("title", ""),
            "summary": course.get("summary", ""),
            "owner_id": owner_id,
            "owner_name": owner_name,
            "url": f"https://stepik.org/course/{cid}",
            "is_paid": is_paid,
            "price": price,
            "currency": currency,
            "is_purchased": is_purchased,
            "purchase_amount": purchase_amount,
            "purchase_promo_code": purchase_promo,
            "purchase_date": purchase_date,
            "subscriptions": subs,
            "progress": course_progress,
            "course_data": course
        })

    save_json(OUTPUT_FILE, result)

    print(f"Saved {len(result)} courses to {OUTPUT_FILE}")
    return result


# ------------------------------------------------------------
# MAIN
# ------------------------------------------------------------
def main():
    start = time.perf_counter()

    token = get_token()
    user = get_current_user(token)

    print("\nLoading course subscriptions...")

    subscriptions = get_all_subscriptions(token, user["id"])

    print("\nLoading course payments...")

    payments = get_all_payments(token, user["id"])
    purchases = build_purchases(payments)

    print(f"Successful purchases: {len(purchases)}")

    course_ids = list(dict.fromkeys(
        item["course"] for item in subscriptions
    ))

    # Купленные курсы могут отсутствовать в подписках — добавляем их,
    # чтобы они не пропадали из статистики.
    missing_purchases = sorted(set(purchases) - set(course_ids))
    if missing_purchases:
        print(
            f"Purchased courses without subscription: "
            f"{len(missing_purchases)}"
        )
        course_ids.extend(missing_purchases)

    print(f"\nTotal subscriptions: {len(subscriptions)}")
    print(f"Unique course IDs: {len(course_ids)}")

    if not course_ids:
        print("No course subscriptions found")
        return

    print("\nLoading course details...")

    courses = get_course_details(token, course_ids)

    print(f"\nLoaded course objects: {len(courses)}")

    # Load owner and instructor names
    owner_ids = set(c.get("owner") for c in courses if c.get("owner"))
    for c in courses:
        for inst in c.get("instructors", []):
            owner_ids.add(inst)

    users = get_users_details(token, list(owner_ids))

    # Load progress details
    progress_ids = set()
    for sub in subscriptions:
        pid = sub.get("progress")
        if pid:
            progress_ids.add(pid)
    for course in courses:
        pid = course.get("progress")
        if pid:
            progress_ids.add(pid)

    print(f"Collected {len(progress_ids)} progress IDs")

    progresses = get_progresses_details(token, list(progress_ids))
    print(f"Loaded {len(progresses)} progress objects")

    result = save_courses(courses, subscriptions, users, progresses, purchases)

    print("\nFirst 20 courses:")

    for course in result[:20]:
        print(f"{course['id']} | {course['title']}")

    elapsed = time.perf_counter() - start

    print(f"\nTotal course IDs: {len(course_ids)}")
    print(f"Saved course objects: {len(result)}")
    print(f"Completed in {elapsed:.2f} seconds")


if __name__ == "__main__":
    main()
