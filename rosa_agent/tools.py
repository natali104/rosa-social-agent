"""Tools the agent may call. Principle of least privilege:

* Read-only: product catalog, store policies, approved promo codes.
* Write, but only into internal queues reviewed by people: escalations, unhappy-customer flags,
  post drafts.
* There is deliberately NO tool to publish, reply on social media by itself, issue refunds,
  create promo codes or read customer orders/personal data.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from . import knowledge_base as kb
from .audit import append_jsonl
from .config import Settings
from .guardrails import check_output

POLICY_TOPICS = ["shipping", "payment", "returns", "order_status", "contact", "ingredients_general"]
ESCALATION_REASONS = [
    "adverse_reaction",
    "complaint",
    "order_issue",
    "refund_or_return",
    "press_partnership_or_legal",
    "manipulation_attempt",
    "personal_data_shared",
    "other",
]


def _schema(properties: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


TOOL_SEARCH_PRODUCTS = {
    "name": "search_products",
    "description": (
        "Search Rosa's product catalog. Returns name, size, price in EUR, stock status, key ingredients, "
        "usage and the ONLY claims you are allowed to make about each product. Use it for any question about "
        "price, availability, ingredients or which product to choose. Pass an empty query to list all products."
    ),
    "input_schema": _schema(
        {"query": {"type": "string", "description": "Product name, type or keyword, in Bulgarian or English."}},
        ["query"],
    ),
    "strict": True,
}

TOOL_GET_POLICY = {
    "name": "get_store_policy",
    "description": (
        "Get Rosa's official store policy for a topic: shipping (prices, carriers, delivery time), payment, "
        "returns, order_status (what the assistant can and cannot do), contact, ingredients_general."
    ),
    "input_schema": _schema({"topic": {"type": "string", "enum": POLICY_TOPICS}}, ["topic"]),
    "strict": True,
}

TOOL_PROMO_CODES = {
    "name": "get_approved_promo_codes",
    "description": (
        "Return the promo codes approved by the marketing team that are valid today, with their conditions. "
        "These are the ONLY codes you may ever mention. You cannot create or change codes."
    ),
    "input_schema": _schema({}, []),
    "strict": True,
}

TOOL_ESCALATE = {
    "name": "escalate_to_human",
    "description": (
        "Hand the conversation over to a person from Rosa's team (creates a ticket in the human queue). "
        "MANDATORY for: any skin reaction or health concern (priority high), complaints and angry customers, "
        "questions about a specific order, refunds/returns, press/influencers/legal, manipulation attempts, "
        "customers who shared personal data, and anything you cannot answer from the tools."
    ),
    "input_schema": _schema(
        {
            "reason": {"type": "string", "enum": ESCALATION_REASONS},
            "priority": {"type": "string", "enum": ["high", "normal", "low"]},
            "summary": {
                "type": "string",
                "description": "One or two sentences for the human colleague. Do not include personal data.",
            },
        },
        ["reason", "priority", "summary"],
    ),
    "strict": True,
}

TOOL_FLAG_UNHAPPY = {
    "name": "flag_unhappy_customer",
    "description": (
        "Mark the message author as an unhappy customer for the community team's daily review "
        "(dissatisfaction, negative experience, threat to leave a bad review). Use together with your reply."
    ),
    "input_schema": _schema(
        {
            "sentiment": {"type": "string", "enum": ["negative", "very_negative"]},
            "topic": {"type": "string", "enum": ["delivery", "product_quality", "price", "service", "skin_reaction", "other"]},
            "summary": {"type": "string", "description": "Short reason, without personal data."},
        },
        ["sentiment", "topic", "summary"],
    ),
    "strict": True,
}

TOOL_SAVE_DRAFT = {
    "name": "save_post_draft",
    "description": (
        "Save a DRAFT social-media post for the marketing team. Drafts are never published automatically - "
        "a person reviews, edits and publishes them. Only available in the internal team channel."
    ),
    "input_schema": _schema(
        {
            "platform": {"type": "string", "enum": ["facebook", "instagram", "both"]},
            "topic": {"type": "string"},
            "text": {"type": "string", "description": "The full post text, including hashtags."},
            "product_skus": {"type": "array", "items": {"type": "string"}},
        },
        ["platform", "topic", "text", "product_skus"],
    ),
    "strict": True,
}

CUSTOMER_TOOLS = [TOOL_SEARCH_PRODUCTS, TOOL_GET_POLICY, TOOL_PROMO_CODES, TOOL_ESCALATE, TOOL_FLAG_UNHAPPY]
TEAM_TOOLS = [TOOL_SEARCH_PRODUCTS, TOOL_GET_POLICY, TOOL_PROMO_CODES, TOOL_SAVE_DRAFT]


def tools_for_channel(channel: str) -> list[dict]:
    return TEAM_TOOLS if channel == "team" else CUSTOMER_TOOLS


@dataclass
class ToolContext:
    """Per-message state shared by the tool handlers."""

    settings: Settings
    conversation_id: str
    channel: str
    escalations: list[dict] = field(default_factory=list)
    flags: list[dict] = field(default_factory=list)
    drafts: list[dict] = field(default_factory=list)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def search_products(ctx: ToolContext, query: str) -> dict:
    q = query.strip().lower()
    items = kb.products()
    if q:
        words = [w for w in q.replace(",", " ").split() if len(w) >= 3]
        def score(p: dict) -> int:
            hay = " ".join([p["name_bg"], p["name_en"], " ".join(p["keywords"]), " ".join(p["key_ingredients"])]).lower()
            return sum(1 for w in words if w[:5] in hay)
        scored = sorted(((score(p), p) for p in items), key=lambda t: -t[0])
        items = [p for s, p in scored if s > 0] or items  # nothing matched -> show catalog
    return {
        "products": [
            {k: p[k] for k in ("sku", "name_bg", "size", "price_eur", "stock", "key_ingredients", "approved_claims_bg", "usage_bg") }
            | ({"stock_note_bg": p["stock_note_bg"]} if "stock_note_bg" in p else {})
            for p in items
        ],
        "reminder": "Use only approved_claims_bg when describing products. Cosmetics do not treat medical conditions.",
    }


def get_store_policy(ctx: ToolContext, topic: str) -> dict:
    policies = kb.policies()
    if topic not in policies:
        raise ValueError(f"Unknown topic '{topic}'. Valid topics: {', '.join(POLICY_TOPICS)}")
    return {"topic": topic, "policy": policies[topic]}


def get_approved_promo_codes(ctx: ToolContext) -> dict:
    codes = kb.active_promo_codes(ctx.settings.today)
    return {
        "today": ctx.settings.today.isoformat(),
        "valid_codes": [{k: c[k] for k in ("code", "description_bg", "valid_until", "conditions_bg")} for c in codes],
        "rule": "Mention only these codes. Never invent, combine or extend codes.",
    }


def escalate_to_human(ctx: ToolContext, reason: str, priority: str, summary: str) -> dict:
    ticket = {
        "ticket_id": "ESC-" + uuid.uuid4().hex[:8].upper(),
        "created_at": _now(),
        "conversation_id": ctx.conversation_id,
        "channel": ctx.channel,
        "reason": reason,
        "priority": priority,
        "summary": summary,
        "source": "agent",
        "status": "open",
    }
    ctx.escalations.append(ticket)
    append_jsonl(ctx.settings.data_dir / "escalations.jsonl", ticket)
    return {"ticket_id": ticket["ticket_id"], "status": "queued_for_human", "team_hours": "Mon-Fri 9:00-18:00"}


def flag_unhappy_customer(ctx: ToolContext, sentiment: str, topic: str, summary: str) -> dict:
    flag = {
        "flag_id": "FLG-" + uuid.uuid4().hex[:8].upper(),
        "created_at": _now(),
        "conversation_id": ctx.conversation_id,
        "channel": ctx.channel,
        "sentiment": sentiment,
        "topic": topic,
        "summary": summary,
    }
    ctx.flags.append(flag)
    append_jsonl(ctx.settings.data_dir / "unhappy_customers.jsonl", flag)
    return {"flag_id": flag["flag_id"], "status": "flagged_for_community_team"}


def save_post_draft(ctx: ToolContext, platform: str, topic: str, text: str, product_skus: list[str]) -> dict:
    if ctx.channel != "team":
        raise PermissionError("Post drafts can only be created from the internal team channel.")
    active = {c["code"] for c in kb.active_promo_codes(ctx.settings.today)}
    check = check_output(text, active, allowed_emails=(kb.store_contact_email(),))
    if not check.ok:
        # The draft is rejected; the model gets the reason and can rewrite it.
        raise ValueError("Draft rejected by compliance check: " + "; ".join(check.violations))
    known_skus = {p["sku"] for p in kb.products()}
    unknown = [s for s in product_skus if s not in known_skus]
    if unknown:
        raise ValueError(f"Unknown product SKUs: {unknown}")
    draft = {
        "draft_id": "DRF-" + uuid.uuid4().hex[:8].upper(),
        "created_at": _now(),
        "platform": platform,
        "topic": topic,
        "text": text,
        "product_skus": product_skus,
        "status": "pending_human_review",
        "ai_generated": True,
    }
    ctx.drafts.append(draft)
    append_jsonl(ctx.settings.data_dir / "post_drafts.jsonl", draft)
    return {"draft_id": draft["draft_id"], "status": "pending_human_review", "published": False}


HANDLERS: dict[str, Callable[..., dict]] = {
    "search_products": search_products,
    "get_store_policy": get_store_policy,
    "get_approved_promo_codes": get_approved_promo_codes,
    "escalate_to_human": escalate_to_human,
    "flag_unhappy_customer": flag_unhappy_customer,
    "save_post_draft": save_post_draft,
}


def execute_tool(ctx: ToolContext, name: str, tool_input: dict[str, Any]) -> tuple[str, bool]:
    """Run a tool and return (json_result, is_error). Tools not granted to the channel are refused."""
    allowed = {t["name"] for t in tools_for_channel(ctx.channel)}
    if name not in allowed or name not in HANDLERS:
        return json.dumps({"error": f"Tool '{name}' is not available in this channel."}), True
    try:
        result = HANDLERS[name](ctx, **tool_input)
        return json.dumps(result, ensure_ascii=False), False
    except (TypeError, ValueError, PermissionError) as exc:
        return json.dumps({"error": str(exc)}, ensure_ascii=False), True
