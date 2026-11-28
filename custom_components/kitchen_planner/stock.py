"""What's in the house: an estimate of each regular item's stock.

Nothing is counted. Each item's stock is worked out from the order history:
the last time it was bought, and how long it usually lasts (the staples
forecast's median reorder interval). Counting down from the last purchase
gives how many days are left and roughly how full the pack is.

The family can correct an estimate on the tablet (Plenty, Some left, Running
low, Out). A correction is stored in pantry-state.json as

    "milk_full_cream": {"stock": {"level": "low", "set": "2026-11-28"}}

and re-dates the item's next purchase from that day. It stops counting as
soon as the item is bought again, so a correction never outlives the pack it
was about.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from .engine.staples import build_history, forecast

NOT_BUYING_AFTER = date(2090, 1, 1)  # same marker the planner uses

# Fraction of a full cycle left at each level the family can pick.
LEVELS: dict[str, float] = {"plenty": 1.0, "some": 0.5, "low": 0.2, "out": 0.0}
LEVEL_LABELS = {"plenty": "Plenty", "some": "Some left", "low": "Running low",
                "out": "Probably out", "unknown": "Not sure"}

# Coles departments, folded into the groups the tablet shows.
CATEGORIES: dict[str, tuple[str, str]] = {
    "fruit & vegetables": ("fv", "Fruit & veg"),
    "meat & seafood": ("meat", "Meat & deli"),
    "deli": ("meat", "Meat & deli"),
    "dairy, eggs & fridge": ("dairy", "Dairy & eggs"),
    "bakery": ("bakery", "Bakery"),
    "pantry": ("pantry", "Pantry"),
    "international foods": ("pantry", "Pantry"),
    "chips, chocolates & snacks": ("snacks", "Snacks"),
    "frozen": ("frozen", "Frozen"),
    "drinks": ("drinks", "Drinks"),
    "liquorland": ("drinks", "Drinks"),
    "health & beauty": ("house", "Household"),
    "cleaning & laundry": ("house", "Household"),
    "home & garden": ("house", "Household"),
    "baby": ("house", "Household"),
}
OTHER = ("other", "Other")
CATEGORY_ORDER = ["fv", "meat", "dairy", "bakery", "pantry", "snacks", "frozen",
                  "drinks", "house", "other"]

# Statuses from the staples forecast that describe something still bought.
TRACKED = {"order", "check", "soon", "ok"}
REGULAR = 0.4  # same confidence threshold the forecast uses for "order"


# --- corrections --------------------------------------------------------

def set_stock(pantry: dict[str, Any], canonical: str, level: str,
              today: date) -> dict[str, Any]:
    """Return a copy of pantry-state with a stock correction for one item."""
    if level not in LEVELS:
        raise ValueError(f"level must be one of {sorted(LEVELS)}")
    out = dict(pantry)
    entry = dict(out.get(canonical) or {})
    entry["stock"] = {"level": level, "set": today.isoformat()}
    out[canonical] = entry
    return out


def clear_stock(pantry: dict[str, Any], canonical: str) -> dict[str, Any]:
    out = dict(pantry)
    entry = {k: v for k, v in (out.get(canonical) or {}).items() if k != "stock"}
    if entry and set(entry) - {"note"}:
        out[canonical] = entry
    else:
        out.pop(canonical, None)
    return out


def apply_corrections(rows: list[dict[str, Any]], pantry: dict[str, Any],
                      as_of: date, horizon: int) -> list[dict[str, Any]]:
    """Re-date forecast rows the family has corrected since the last purchase.

    The rest of the planner uses the result too, so saying "Out" on the
    tablet puts the item on the next order, and "Plenty" keeps it off.
    """
    out = []
    for row in rows:
        corr = (pantry.get(row["canonical"]) or {}).get("stock") \
            if isinstance(pantry.get(row["canonical"]), dict) else None
        interval = row.get("median_interval_days")
        if (not corr or not interval or row.get("status") == "insufficient-history"
                or corr.get("level") not in LEVELS):
            out.append(row)
            continue
        set_on = date.fromisoformat(corr["set"])
        if row.get("last_purchased") and date.fromisoformat(row["last_purchased"]) > set_on:
            out.append(row)  # bought again since: the correction is spent
            continue
        due_on = set_on + timedelta(days=round(interval * LEVELS[corr["level"]]))
        due_in = (due_on - as_of).days
        if due_in <= horizon:
            status = "order" if (row.get("regularity") or 0) >= REGULAR else "check"
            if corr["level"] in ("out", "low"):
                status = "order"  # someone looked: no need to "check"
        elif due_in <= horizon + 7:
            status = "soon"
        else:
            status = "ok"
        out.append({**row, "due_on": due_on.isoformat(), "due_in_days": due_in,
                    "status": status, "reason": "set on the tablet",
                    "corrected": corr["level"], "corrected_on": corr["set"]})
    return out


# --- display helpers ----------------------------------------------------

_SIZE = re.compile(
    r"\s+(?:approx\.?\s*)?(?:\d+\s*x\s*)?\d+(?:\.\d+)?\s*(?:kg|g|ml|mL|l|L|pack|pk|each)\b.*$"
    r"|\s+\d+\s*(?:pack|pk)\b.*$|\s+1\s+(?:each|bunch)\b.*$|\s+approx\.?.*$|\s+loose\b.*$"
    r"|\s+\d+\s*ply\b.*$|\s+(?:prepacked|local|medium|bunch)$",
    re.IGNORECASE)
_COLES = re.compile(
    r"^Coles\s+(?:Simply\s+|Kitchen\s+|Australian\s+|RSPCA Approved\s+|No Added Hormone\s+"
    r"|I'm Perfect\s+|Free Range\s+(?=Eggs)|Jumbo Value Pack\s+|Sleeved Herbs\s+|Herb Punnets\s+"
    r"|Wrapped\s+|Italian\s+|Finest\s+|Nature's Kitchen\s+|Graze\s+|Local\s+)*",
    re.IGNORECASE)


def short_name(label: str, canonical: str) -> str:
    """'Coles Full Cream Milk 3L' -> 'Full Cream Milk'. Brands other than
    Coles are kept, since that is how people ask for them."""
    name = _COLES.sub("", label.strip())
    for _ in range(2):  # "Broccoli Medium approx. 340g" needs two passes
        name = _SIZE.sub("", name).strip(" -,")
    words = name.split()
    # Coles truncates invoice names at about 50 characters; drop a cut-off
    # last word ("Large P") rather than show it.
    if len(label) >= 49 and len(words) > 2 and len(words[-1]) <= 2:
        words = words[:-1]
    name = " ".join(words) or canonical.replace("_", " ")
    return name[:1].upper() + name[1:]


def pack_text(size: float | None, unit: str | None) -> str:
    if not size:
        return "each"
    unit = (unit or "each").lower()
    if unit == "ml":
        return f"{size / 1000:g} L" if size >= 1000 else f"{size:g} mL"
    if unit == "g":
        return f"{size / 1000:g} kg" if size >= 1000 else f"{size:g} g"
    return f"{size:g} {unit}" if unit != "each" else f"{size:g} pack" if size > 1 else "each"


_COUNT = re.compile(r"(\d+)\s*(?:pack|pk)\b|(\d+)\s*x\s*\d", re.IGNORECASE)


def count_in(label: str) -> int | None:
    """Pieces in a pack, when the name says ('12 Pack', '8x20g')."""
    m = _COUNT.search(label)
    n = int(m.group(1) or m.group(2)) if m else 0
    return n if n > 1 else None


def usage_text(qty: float, size: float | None, unit: str | None, interval: int,
               pieces: int | None = None) -> str:
    """How much the household gets through, in words.

    Things counted in pieces (eggs, wraps, loose bananas) are given as a
    number; things poured or weighed as mL or grams.
    """
    per_week = qty * (pieces or 1) * 7 / interval
    unit = (unit or "each").lower()
    if size and unit in ("ml", "g") and not pieces:
        amount = per_week * size
        if unit == "ml":
            return ("About %s L a week" % _round(amount / 1000)) if amount >= 1000 \
                else "About %d mL a week" % _nice(amount)
        return ("About %s kg a week" % _round(amount / 1000)) if amount >= 1000 \
            else "About %d g a week" % _nice(amount)
    if per_week >= 0.9:
        return "About %s a week" % _round(per_week)
    weeks = interval / 7 / max(qty * (pieces or 1), 1)
    if weeks < 1.5:
        return "About one a week"
    return "One every %s weeks" % _round(weeks, whole=True)


def _round(v: float, whole: bool = False) -> str:
    if whole or v >= 3:
        return str(int(round(v)))
    return f"{round(v * 2) / 2:g}"


def _nice(v: float) -> int:
    step = 50 if v >= 200 else 10 if v >= 50 else 5
    return max(step, int(round(v / step) * step))


def _pieces(label: str, category: str) -> int | None:
    """Count food in pieces; household packs (toilet rolls) stay as packs.
    Loose produce priced by weight ('approx. 170g') is bought one at a time."""
    if category == "house":
        return None
    if re.search(r"\bapprox\b", label, re.IGNORECASE):
        return 1
    return count_in(label)


# --- the view -----------------------------------------------------------

def stock_view(orders: list[dict[str, Any]], pantry: dict[str, Any], today: date,
               next_shop: date, horizon: int = 10) -> dict[str, Any]:
    """Every regularly bought item with its estimated stock today.

    `next_shop` is the next pickup: an item that runs out on or before it
    is "running low", because it will be gone before the next order lands.
    """
    hist = build_history(orders)
    rows = apply_corrections(forecast(orders, pantry, today, horizon), pantry,
                             today, horizon)
    items = []
    for r in rows:
        if r.get("status") not in TRACKED:
            continue  # too little history, or no longer bought
        hu = (pantry.get(r["canonical"]) or {}).get("have_until") \
            if isinstance(pantry.get(r["canonical"]), dict) else None
        if hu and date.fromisoformat(hu) >= NOT_BUYING_AFTER:
            continue  # the household has stopped buying it
        interval = int(r["median_interval_days"]) or 1
        days_left = max(0, int(r["due_in_days"]))
        frac = min(1.0, days_left / interval)
        pct = round(100 * frac)
        # A long-cycle item at 20% can still have weeks left, so "Running
        # low" also needs it to be close in days.
        level = ("out" if days_left <= 0 else "low" if pct <= 25 and days_left <= 10
                 else "some" if pct <= 60 else "plenty")
        last = (hist.get(r["canonical"]) or {}).get("events") or [{}]
        size, unit = last[-1].get("pack_size"), last[-1].get("pack_unit")
        cat_key, cat_label = CATEGORIES.get((r.get("category") or "").lower(), OTHER)
        due_on = date.fromisoformat(r["due_on"])
        items.append({
            "canonical": r["canonical"],
            "name": short_name(r["label"], r["canonical"]),
            "product": r["label"],
            "size": pack_text(size, unit),
            "category": cat_key,
            "category_label": cat_label,
            "pct": pct,
            "level": level,
            "level_label": LEVEL_LABELS[level],
            "days_left": days_left,
            "runs_out": r["due_on"],
            "running_low": due_on <= next_shop or level in ("out", "low"),
            "usage": usage_text(r.get("typical_qty") or 1, size, unit, interval,
                                _pieces(r["label"], cat_key)),
            "every_days": interval,
            "typical_qty": r.get("typical_qty") or 1,
            "last_bought": r.get("last_purchased"),
            "est_cost": r.get("est_cost"),
            "corrected": r.get("corrected"),
        })
    items.sort(key=lambda i: (i["days_left"], i["name"]))
    present = {i["category"] for i in items}
    cats = [{"key": k, "label": next(lbl for kk, lbl in CATEGORIES.values() if kk == k)
             if k != "other" else OTHER[1],
             "count": sum(1 for i in items if i["category"] == k)}
            for k in CATEGORY_ORDER if k in present]
    return {
        "as_of": today.isoformat(),
        "next_shop": next_shop.isoformat(),
        "items": items,
        "categories": cats,
        "running_low": sum(1 for i in items if i["running_low"]),
    }
