"""Read-only access to the agent's knowledge files (catalog, policies, promo list, brand rules)."""

from __future__ import annotations

import json
from datetime import date
from functools import lru_cache
from pathlib import Path

from .config import KNOWLEDGE_DIR


@lru_cache(maxsize=None)
def _load_json(name: str) -> dict:
    return json.loads((KNOWLEDGE_DIR / name).read_text(encoding="utf-8"))


def products() -> list[dict]:
    return _load_json("products.json")["products"]


def policies() -> dict:
    data = dict(_load_json("store_policies.json"))
    data.pop("_note", None)
    return data


def all_promo_codes() -> list[dict]:
    return _load_json("promo_codes.json")["approved_codes"]


def active_promo_codes(today: date) -> list[dict]:
    return [c for c in all_promo_codes() if date.fromisoformat(c["valid_until"]) >= today]


def brand_rules() -> str:
    return (KNOWLEDGE_DIR / "brand_rules.md").read_text(encoding="utf-8")


def store_contact_email() -> str:
    return policies()["contact"]["email"]


def knowledge_path(name: str) -> Path:
    return KNOWLEDGE_DIR / name
