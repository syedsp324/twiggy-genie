"""Allergen normalisation.

Users and datasets spell allergens many ways ("peanuts", "groundnut", "Tree nuts",
"tree_nut", "lactose"). Everything is mapped to a canonical key before comparison.
A dish NAME is also scanned for strong keywords of any allergen the user avoids, as a
second line of defence against incomplete allergen lists in the data.
"""

from __future__ import annotations

import re

# canonical key -> accepted spellings. Canonical keys match the dataset's own tags.
_SYNONYMS: dict[str, list[str]] = {
    "peanut": ["peanut", "peanuts", "groundnut", "groundnuts", "moongphali"],
    "tree_nut": [
        "tree nut", "tree nuts", "treenut", "treenuts", "cashew", "cashews", "almond",
        "almonds", "walnut", "walnuts", "pistachio", "pistachios", "hazelnut", "hazelnuts",
    ],
    "dairy": ["dairy", "milk", "lactose", "cheese", "paneer", "butter", "ghee", "cream", "curd", "yogurt", "yoghurt"],
    "gluten": ["gluten", "wheat", "maida", "atta", "barley", "rye", "semolina", "rava", "suji"],
    "egg": ["egg", "eggs"],
    "soy": ["soy", "soya", "soybean", "soybeans", "tofu"],
    "shellfish": ["shellfish", "prawn", "prawns", "shrimp", "crab", "lobster"],
    "fish": ["fish"],
    "sesame": ["sesame", "til", "gingelly"],
    "mustard": ["mustard", "sarson"],
}

# A single spelling can mean several canonical allergens. The safe reading covers all.
_MULTI: dict[str, list[str]] = {
    "nut": ["tree_nut", "peanut"],
    "nuts": ["tree_nut", "peanut"],
    "seafood": ["fish", "shellfish"],
}

_TO_CANON: dict[str, list[str]] = {}
for _canon, _words in _SYNONYMS.items():
    _TO_CANON[_canon] = [_canon]
    for _w in _words:
        _TO_CANON[_w] = [_canon]
_TO_CANON.update(_MULTI)

# Strong words that, in a dish name, imply the allergen even when the data omits the tag.
_NAME_WORDS: dict[str, list[str]] = {
    "peanut": ["peanut", "groundnut"],
    "tree_nut": ["cashew", "almond", "walnut", "pistachio", "hazelnut"],
    "dairy": ["paneer", "cheese", "butter", "cream", "curd", "yogurt", "lassi", "ghee", "milk", "kheer", "rabri", "malai"],
    "gluten": ["wheat", "naan", "roti", "paratha", "noodle", "noodles", "bread", "pasta", "pizza", "maida", "kulcha", "bhatura"],
    "egg": ["egg", "eggs", "omelette", "omelet"],
    "soy": ["soy", "soya", "tofu"],
    "shellfish": ["prawn", "prawns", "shrimp", "crab", "lobster"],
    "fish": ["fish", "salmon", "pomfret", "tuna", "rohu", "surmai"],
    "sesame": ["sesame"],
    "mustard": ["mustard"],
}


def normalize_one(raw: str) -> list[str]:
    key = re.sub(r"[\s_\-]+", " ", raw.strip().lower())
    if not key:
        return []
    hit = _TO_CANON.get(key) or _TO_CANON.get(key.replace(" ", ""))
    return list(hit) if hit else [key.replace(" ", "_")]


def normalize_all(items: list[str] | tuple[str, ...] | None) -> list[str]:
    out: list[str] = []
    for raw in items or []:
        for canon in normalize_one(str(raw)):
            if canon not in out:
                out.append(canon)
    return sorted(out)


def name_mentions(dish_name: str, canon: str) -> bool:
    words = set(re.findall(r"[a-z]+", dish_name.lower()))
    return any(w in words for w in _NAME_WORDS.get(canon, [canon]))


CANONICAL_ALLERGENS: tuple[str, ...] = tuple(_SYNONYMS)
