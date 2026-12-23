"""Статистика покупок курсов."""

from utils import _to_float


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
