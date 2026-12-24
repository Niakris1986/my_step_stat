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
    """Не даёт print() упасть на символах вне кодировки консоли."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue

        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if encoding in ("utf8", "utf8mb4"):
            continue

        try:
            reconfigure(encoding="utf-8", errors="replace")
            if (getattr(stream, "encoding", "") or "").lower().replace("-", "") == "utf8":
                continue
        except (ValueError, OSError):
            pass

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
PAYMENTS_CACHE_TTL = 0
# 0 = всегда перекачивать подписки (рекомендуется: новые бесплатные курсы сразу видны).
SUBSCRIPTIONS_CACHE_TTL = 0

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
    content = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        with open(filename, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception as e:
        print(f"Error saving {filename}: {e}")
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
            fetched_at = float(cached.get("fetched_at") or 0)
            age = time.time() - fetched_at

            if age < SUBSCRIPTIONS_CACHE_TTL:
                subscriptions = cached["subscriptions"]
                has_progress_data = any(item.get("progress") for item in subscriptions)

                if has_progress_data and all(
                    item.get("user") == user_id
                    for item in subscriptions
                ):
                    print(
                        f"Loaded {len(subscriptions)} subscriptions from cache "
                        f"(age {int(age)}s)"
                    )
                    return subscriptions
                else:
                    if not has_progress_data:
                        print("Subscription cache missing progress data; refreshing")
                    else:
                        print("Subscription cache user mismatch; refreshing")
            else:
                print(
                    f"Subscriptions cache is stale (age {int(age)}s); refreshing"
                )
        else:
            print("Subscription cache invalid or empty; refreshing")

    subscriptions = download_all_subscriptions(token, user_id)

    save_json(SUBSCRIPTIONS_FILE, {
        "user_id": user_id,
        "fetched_at": time.time(),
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
# BATCH HELPERS
# ------------------------------------------------------------
def _fetch_batch(token: str, endpoint: str, response_key: str, ids: list) -> list:
    """Fetch a single batch of items by IDs from a Stepik API endpoint."""
    params = [("ids[]", id_) for id_ in ids]
    return api_get(token, endpoint, params).get(response_key, [])


def _fetch_all_by_ids(
    token: str,
    endpoint: str,
    response_key: str,
    ids: list,
    label: str,
) -> dict:
    """Fetch all items by ID list using parallel batches. Returns {id: item} dict."""
    if not ids:
        return {}

    batches = [ids[i:i + BATCH_SIZE] for i in range(0, len(ids), BATCH_SIZE)]
    items: dict = {}
    total = len(batches)

    print(f"Loading {label} ({len(ids)} items)...")

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(_fetch_batch, token, endpoint, response_key, batch): batch
            for batch in batches
        }

        for i, future in enumerate(as_completed(futures), 1):
            try:
                for item in future.result():
                    items[item["id"]] = item
            except Exception as e:
                print(f"Failed {label} batch: {e}")
                raise

            if i % 10 == 0 or i == total:
                print(
                    f"{label.capitalize()} batches: {i}/{total}, "
                    f"loaded {len(items)} items"
                )

    return items


# ------------------------------------------------------------
# COURSE DETAILS
# ------------------------------------------------------------
def get_course_details(token, course_ids):
    batches = [
        course_ids[i:i + BATCH_SIZE]
        for i in range(0, len(course_ids), BATCH_SIZE)
    ]

    courses = {}
    total = len(batches)

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {
            executor.submit(_fetch_batch, token, "courses", "courses", batch): batch
            for batch in batches
        }

        for i, future in enumerate(as_completed(futures), 1):
            batch = futures[future]
            try:
                for course in future.result():
                    courses[course["id"]] = course
            except Exception as e:
                print(f"Failed courses batch: {e}")
                raise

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


def get_users_details(token, user_ids):
    return _fetch_all_by_ids(token, "users", "users", user_ids, "users")


def get_progresses_details(token, progress_ids):
    return _fetch_all_by_ids(
        token, "progresses", "progresses", progress_ids, "progress"
    )
