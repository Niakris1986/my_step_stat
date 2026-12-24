"""Тесты для stats.py."""

import pytest
from stats import build_purchase_stats


def _course(*, is_purchased=False, price=None, purchase_amount=None,
            purchase_promo_code=None, is_paid=False):
    return {
        "is_purchased": is_purchased,
        "price": price,
        "purchase_amount": purchase_amount,
        "purchase_promo_code": purchase_promo_code,
        "course_data": {"is_paid": is_paid},
    }


class TestBuildPurchaseStats:
    def test_no_purchases(self):
        courses = [_course(), _course()]
        stats = build_purchase_stats(courses)
        assert stats["count"] == 0
        assert stats["total_amount"] == 0
        assert stats["full_price_amount"] == 0
        assert stats["saved_amount"] == 0
        assert stats["with_promo"] == 0

    def test_empty_list(self):
        stats = build_purchase_stats([])
        assert stats["count"] == 0

    def test_basic_purchase(self):
        courses = [
            _course(is_purchased=True, price=1000.0, purchase_amount=1000.0),
        ]
        stats = build_purchase_stats(courses)
        assert stats["count"] == 1
        assert stats["total_amount"] == 1000.0
        assert stats["full_price_amount"] == 1000.0
        assert stats["saved_amount"] == 0.0

    def test_promo_discount(self):
        courses = [
            _course(
                is_purchased=True,
                price=1000.0,
                purchase_amount=500.0,
                purchase_promo_code="PROMO50",
            ),
        ]
        stats = build_purchase_stats(courses)
        assert stats["total_amount"] == 500.0
        assert stats["full_price_amount"] == 1000.0
        assert stats["saved_amount"] == pytest.approx(500.0)
        assert stats["with_promo"] == 1

    def test_not_bought_total(self):
        """Платные не купленные курсы учитываются в not_bought_total."""
        courses = [
            _course(is_paid=True, is_purchased=False, price=500.0),
            _course(is_paid=True, is_purchased=False, price=300.0),
            _course(is_paid=True, is_purchased=True, price=200.0, purchase_amount=200.0),
        ]
        stats = build_purchase_stats(courses)
        assert stats["not_bought_total"] == pytest.approx(800.0)

    def test_none_price_treated_as_zero(self):
        """Курс с price=None не роняет статистику."""
        courses = [
            _course(is_purchased=True, price=None, purchase_amount=0.0),
        ]
        stats = build_purchase_stats(courses)
        assert stats["full_price_amount"] == 0.0

    def test_multiple_purchases(self):
        courses = [
            _course(is_purchased=True, price=1000.0, purchase_amount=800.0, purchase_promo_code="P1"),
            _course(is_purchased=True, price=500.0, purchase_amount=500.0),
            _course(is_purchased=False, price=200.0),
        ]
        stats = build_purchase_stats(courses)
        assert stats["count"] == 2
        assert stats["total_amount"] == pytest.approx(1300.0)
        assert stats["full_price_amount"] == pytest.approx(1500.0)
        assert stats["saved_amount"] == pytest.approx(200.0)
        assert stats["with_promo"] == 1
