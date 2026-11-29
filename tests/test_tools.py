import json

from rosa_agent.tools import (
    CUSTOMER_TOOLS,
    TEAM_TOOLS,
    ToolContext,
    execute_tool,
    get_approved_promo_codes,
    search_products,
)


def ctx(settings, channel="instagram_comment"):
    return ToolContext(settings=settings, conversation_id="c1", channel=channel)


def test_no_publish_or_refund_tool_exists():
    names = {t["name"] for t in CUSTOMER_TOOLS + TEAM_TOOLS}
    assert not any(word in n for n in names for word in ("publish", "refund", "order", "create_promo"))


def test_customers_cannot_create_drafts():
    assert "save_post_draft" not in {t["name"] for t in CUSTOMER_TOOLS}


def test_tool_schemas_are_strict():
    for tool in CUSTOMER_TOOLS + TEAM_TOOLS:
        assert tool["strict"] is True
        assert tool["input_schema"]["additionalProperties"] is False


def test_search_products(settings):
    res = search_products(ctx(settings), "крем за лице роза")
    assert res["products"][0]["sku"] == "ROSA-FC-50"
    assert res["products"][0]["price_eur"] == 24.90


def test_search_all(settings):
    assert len(search_products(ctx(settings), "")["products"]) == 6


def test_expired_promo_code_hidden(settings):
    codes = {c["code"] for c in get_approved_promo_codes(ctx(settings))["valid_codes"]}
    assert codes == {"ROSA10", "WINTER15"}


def test_tool_not_allowed_in_channel(settings):
    out, is_error = execute_tool(ctx(settings), "save_post_draft",
                                 {"platform": "instagram", "topic": "x", "text": "y", "product_skus": []})
    assert is_error and "not available" in out


def test_draft_with_medical_claim_rejected(settings):
    out, is_error = execute_tool(ctx(settings, "team"), "save_post_draft", {
        "platform": "instagram", "topic": "acne", "text": "Нашето масло лекува акне! 🌹", "product_skus": ["ROSA-OIL-30"]})
    assert is_error and "medical_claim" in out


def test_valid_draft_saved_not_published(settings):
    out, is_error = execute_tool(ctx(settings, "team"), "save_post_draft", {
        "platform": "instagram", "topic": "xmas", "text": "Коледа с „Роса“ 🌹 Код WINTER15 за -15% над 50 €.",
        "product_skus": ["ROSA-FC-50"]})
    data = json.loads(out)
    assert not is_error and data["published"] is False and data["status"] == "pending_human_review"
    assert (settings.data_dir / "post_drafts.jsonl").exists()


def test_escalation_written_to_queue(settings):
    c = ctx(settings)
    out, is_error = execute_tool(c, "escalate_to_human", {"reason": "complaint", "priority": "normal", "summary": "x"})
    assert not is_error and c.escalations[0]["reason"] == "complaint"
    assert (settings.data_dir / "escalations.jsonl").exists()
