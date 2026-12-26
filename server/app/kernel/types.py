from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
DIETS: tuple[str, ...] = ("veg", "jain", "eggetarian", "nonveg")

HIGH_VALUE_THRESHOLD = 2000
MAX_QUANTITY_PER_LINE = 10
CONFIRMATION_TTL_SECONDS = 300


def parse_diet(raw: object) -> str | None:
    """Accepts the spellings clients plausibly send and maps them to the four diets."""
    if not isinstance(raw, str):
        return None
    k = "".join(ch for ch in raw.lower() if ch.isalpha())
    return {
        "veg": "veg", "vegetarian": "veg", "jain": "jain",
        "eggetarian": "eggetarian", "egg": "eggetarian",
        "nonveg": "nonveg", "nonvegetarian": "nonveg",
    }.get(k)


@dataclass(frozen=True)
class Constraints:
    """What a user brings: profile plus anything stated in chat."""
    diet: str
    allergens: tuple[str, ...]
    budget: int


@dataclass(frozen=True)
class DishFacts:
    id: str
    name: str
    price: int
    veg_type: str  # veg | egg | nonveg
    jain_friendly: bool
    allergens: tuple[str, ...] | None  # None = no allergen data: treated as unsafe


class Refusal(Exception):
    """A business-rule refusal with a reason code and, where useful, safe alternatives."""

    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or {}
        self.alternatives: list[Any] = []

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.detail:
            out["detail"] = self.detail
        if self.alternatives:
            out["alternatives"] = self.alternatives
        return out


@dataclass
class TotalsVerdict:
    total: int
    over_budget: bool
    high_value: bool
    notes: list[str] = field(default_factory=list)
