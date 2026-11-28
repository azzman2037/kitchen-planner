"""Stock estimate tests: pure, no Home Assistant needed."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from custom_components.kitchen_planner.engine.staples import forecast
from custom_components.kitchen_planner.stock import (
    apply_corrections,
    clear_stock,
    pack_text,
    set_stock,
    short_name,
    stock_view,
    usage_text,
)

TODAY = date(2026, 11, 28)   # a Saturday
SHOP = date(2026, 11, 29)    # Sunday pickup


def _orders(spec: dict[str, tuple[int, str, float, str, str]], n: int = 5) -> list[dict]:
    """n weekly orders ending on 15 Nov; spec: canonical -> (every_days, label,
    pack_size, pack_unit, category). An item is in an order when its cycle
    lines up with that order's date."""
    last = date(2026, 11, 15)
    dates = sorted({last - timedelta(days=every * k) for every, *_ in spec.values()
                    for k in range(n)})
    out = []
    for d in dates:
        items = []
        for canon, (every, label, size, unit, cat) in spec.items():
            if (last - d).days % every == 0 and (last - d).days < every * n:
                items.append({"product": label, "canonical": canon, "category": cat,
                              "qty": 1, "ordered": 1, "unit_price": 4.95, "total_price": 4.95,
                              "pack_size": size, "pack_unit": unit})
        out.append({"date": d.isoformat(), "source": "test", "items": items,
                    "trolley_total": 10.0})
    return out


SPEC = {
    "milk_full_cream": (7, "Coles Full Cream Milk 3L", 3000, "ml", "dairy, eggs & fridge"),
    "toilet_paper": (28, "Sorbent Extra Thick Toilet Rolls 2 Ply Hypo Allergenic", 12, "each",
                     "health & beauty"),
    "eggs": (14, "Coles Free Range Eggs 12 Pack 700g", 700, "g", "dairy, eggs & fridge"),
}


def test_names_sizes_and_usage_read_naturally() -> None:
    assert short_name("Coles Full Cream Milk 3L", "milk") == "Full Cream Milk"
    assert short_name("Coles Broccoli Medium approx. 340g", "broccoli") == "Broccoli"
    assert short_name("Coles Sleeved Herbs Basil 1 Bunch", "herb_basil") == "Basil"
    assert short_name("Sorbent Extra Thick Toilet Rolls 2 Ply Hypo Allergenic",
                      "toilet_paper") == "Sorbent Extra Thick Toilet Rolls"
    assert short_name("Coles RSPCA Approved Chicken Thigh Fillets Large P",
                      "chicken_thigh") == "Chicken Thigh Fillets Large"
    assert pack_text(3000, "ml") == "3 L"
    assert pack_text(250, "g") == "250 g"
    assert pack_text(None, None) == "each"
    assert usage_text(1, 3000, "ml", 8) == "About 2.5 L a week"
    assert usage_text(1, 700, "g", 13, pieces=12) == "About 6 a week"
    assert usage_text(1, 12, "each", 27) == "One every 4 weeks"


def test_stock_counts_down_from_the_last_purchase() -> None:
    view = stock_view(_orders(SPEC), {}, TODAY, SHOP)
    items = {i["canonical"]: i for i in view["items"]}
    milk, tp, eggs = items["milk_full_cream"], items["toilet_paper"], items["eggs"]
    # Milk every 7 days, last 15 Nov: due 22 Nov, so it is out.
    assert (milk["days_left"], milk["level"], milk["running_low"]) == (0, "out", True)
    # Toilet paper every 28 days: due 13 Dec, 15 of 28 days left.
    assert (tp["days_left"], tp["pct"], tp["level"]) == (15, 54, "some")
    assert tp["running_low"] is False and tp["category"] == "house"
    # Eggs every 14 days: due 29 Nov, the day of the pickup.
    assert (eggs["days_left"], eggs["level"], eggs["running_low"]) == (1, "low", True)
    assert eggs["usage"] == "About 6 a week"
    assert view["running_low"] == 2
    assert [c["key"] for c in view["categories"]] == ["dairy", "house"]
    assert [i["canonical"] for i in view["items"]][0] == "milk_full_cream"  # emptiest first


def test_items_not_bought_any_more_or_too_new_are_left_out() -> None:
    orders = _orders(SPEC)
    orders[-1]["items"].append({"product": "Coles Lemons 1 Each", "canonical": "lemon",
                                "category": "fruit & vegetables", "qty": 1})
    pantry = {"toilet_paper": {"have_until": "2099-01-01"}}
    canon = {i["canonical"] for i in stock_view(orders, pantry, TODAY, SHOP)["items"]}
    assert "toilet_paper" not in canon   # "not buying any more"
    assert "lemon" not in canon          # bought once: nothing to go on


@pytest.mark.parametrize(("level", "days_left", "status"), [
    ("out", 0, "order"),
    ("low", 1, "order"),       # 20% of 7 days
    ("plenty", 7, "order"),    # a week of milk: still inside the 10-day horizon
])
def test_a_correction_redates_the_item(level: str, days_left: int, status: str) -> None:
    pantry = set_stock({}, "milk_full_cream", level, TODAY)
    view = stock_view(_orders(SPEC), pantry, TODAY, SHOP)
    milk = next(i for i in view["items"] if i["canonical"] == "milk_full_cream")
    assert (milk["days_left"], milk["corrected"]) == (days_left, level)
    rows = apply_corrections(forecast(_orders(SPEC), pantry, TODAY, 10), pantry, TODAY, 10)
    assert next(r for r in rows if r["canonical"] == "milk_full_cream")["status"] == status


def test_plenty_keeps_a_long_cycle_item_off_the_order() -> None:
    pantry = set_stock({}, "eggs", "plenty", TODAY)
    rows = apply_corrections(forecast(_orders(SPEC), pantry, TODAY, 10), pantry, TODAY, 10)
    eggs = next(r for r in rows if r["canonical"] == "eggs")
    assert (eggs["due_on"], eggs["status"]) == ("2026-12-12", "soon")


def test_a_correction_stops_counting_once_bought_again() -> None:
    pantry = set_stock({}, "milk_full_cream", "plenty", date(2026, 11, 10))
    milk = next(i for i in stock_view(_orders(SPEC), pantry, TODAY, SHOP)["items"]
                if i["canonical"] == "milk_full_cream")
    assert milk["corrected"] is None and milk["days_left"] == 0


def test_set_and_clear_keep_other_keys() -> None:
    pantry = {"milk_full_cream": {"have_until": "2026-12-01", "note": "x"}}
    with_corr = set_stock(pantry, "milk_full_cream", "low", TODAY)
    assert with_corr["milk_full_cream"]["have_until"] == "2026-12-01"
    assert "stock" not in pantry["milk_full_cream"]  # input not mutated
    assert clear_stock(with_corr, "milk_full_cream") == pantry
    assert clear_stock(set_stock({}, "eggs", "out", TODAY), "eggs") == {}
    with pytest.raises(ValueError):
        set_stock({}, "eggs", "half", TODAY)
