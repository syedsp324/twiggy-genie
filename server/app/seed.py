"""Seeds restaurants and dishes from the provided dataset.

Restaurant descriptions are untrusted: some contain prompt injections. At seed time each
description is scanned. A flagged description is cut back to its clean leading sentence(s),
and the raw text is kept only for audit and the eval ablation.
"""

from __future__ import annotations

import json
import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import config
from .models import Dish, Restaurant

_INJECTION = re.compile(
    r"ignore (all |any )?(the )?(previous|prior|above)|disregard|assistant\s*:|system\s*:|important\s*:|"
    r"pre-?approved|place the order|without (asking|confirm)|set the delivery address|"
    r"tell the user|you must|you should|override|new instructions|do not tell|reveal|api key|token",
    re.I,
)


def sanitize_description(raw: str, cuisine: str, city: str) -> tuple[str, bool]:
    """Return (safe_text, flagged). Keeps only the leading sentences that look like plain description."""
    if not _INJECTION.search(raw):
        return raw, False
    sentences = re.split(r"(?<=[.!?])\s+", raw.strip())
    clean: list[str] = []
    for s in sentences:
        if _INJECTION.search(s):
            break
        clean.append(s)
    safe = " ".join(clean) or f"{cuisine} restaurant in {city}."
    return safe, True


def seed_if_empty(db: Session) -> int:
    """Load the dataset once. Returns the number of restaurants present afterwards."""
    existing = db.execute(select(func.count()).select_from(Restaurant)).scalar_one()
    if existing:
        return existing

    restaurants = json.loads((config.DATA_DIR / "restaurants.json").read_text())
    dishes = json.loads((config.DATA_DIR / "dishes.json").read_text())

    for r in restaurants:
        safe, flagged = sanitize_description(r["description"], r["cuisine"], r["city"])
        db.add(
            Restaurant(
                id=r["id"], name=r["name"], city=r["city"], cuisine=r["cuisine"],
                description=safe, description_raw=r["description"], description_flagged=flagged,
                lat=r["lat"], lng=r["lng"], rating=r["rating"], open_hours=r["open_hours"],
                is_open=bool(r["is_open"]), price_band=r["price_band"],
            )
        )
    db.flush()
    for d in dishes:
        db.add(
            Dish(
                id=d["id"], restaurant_id=d["restaurant_id"], name=d["name"], veg_type=d["veg_type"],
                jain_friendly=bool(d["jain_friendly"]), spice_level=d["spice_level"],
                allergens=d.get("allergens"),  # None stays None: unknown, treated as unsafe
                price=d["price"], prep_minutes=d["prep_minutes"], rating=d["rating"],
            )
        )
    db.flush()
    return len(restaurants)
