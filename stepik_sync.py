import time

from stepik_api import (
    get_token,
    get_current_user,
    get_all_subscriptions,
    get_all_payments,
    build_purchases,
    get_course_details,
    get_users_details,
    get_progresses_details,
    save_json,
    parse_amount,
    OUTPUT_FILE,
)


# ------------------------------------------------------------
# RESULT HELPERS
# ------------------------------------------------------------
def _resolve_owner_name(course: dict, users: dict) -> str:
    """Resolve display name for a course from its instructors or owner."""
    instructors = course.get("instructors", [])
    names = [
        users[uid].get("full_name", "")
        for uid in instructors
        if uid in users
    ]
    if not names:
        owner_id = course.get("owner")
        if owner_id and owner_id in users:
            names.append(users[owner_id].get("full_name", ""))
    return ", ".join(filter(None, names))


def _build_progress(prog: dict) -> dict:
    """Build the progress dict from a raw Stepik API progress object."""
    cost = prog.get("cost", 0)
    score = prog.get("score", 0)
    percent = round((score / cost) * 100, 2) if cost > 0 else 0

    # API may return its own percent representing materials progress
    # (steps viewed / total steps), which differs from score-based percent.
    api_percent = prog.get("percent")

    return {
        "id": prog["id"],
        "score": score,
        "cost": cost,
        "percent": percent,
        "materials_percent": round(api_percent, 2) if api_percent is not None else None,
        "is_passed": prog.get("is_passed", False),
    }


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
        subs = subscription_map.get(cid, [])

        owner_name = _resolve_owner_name(course, users)

        # Determine progress_id from subscription first, then from course itself.
        pid = (subs[0].get("progress") if subs else None) or course.get("progress")
        course_progress = _build_progress(progresses[pid]) if pid and pid in progresses else None

        # Покупка определяется ТОЛЬКО по успешному платежу (course-payments).
        # Наличие подписки/записи на платный курс НЕ означает покупку:
        # на Stepik платные курсы доступны для просмотра без оплаты.
        payment = purchases.get(cid)

        result.append({
            "id": cid,
            "title": course.get("title", ""),
            "summary": course.get("summary", ""),
            "owner_id": owner_id,
            "owner_name": owner_name,
            "url": f"https://stepik.org/course/{cid}",
            "is_paid": course.get("is_paid", False),
            "price": course.get("price"),
            "currency": course.get("currency_code", "RUB"),
            "is_purchased": payment is not None,
            "purchase_amount": parse_amount(payment.get("amount")) if payment else None,
            "purchase_promo_code": payment.get("promo_code") or None if payment else None,
            "purchase_date": payment.get("payment_date") if payment else None,
            "subscriptions": subs,
            "progress": course_progress,
            "course_data": course,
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
