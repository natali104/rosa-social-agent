"""Gemini adapter: Anthropic-format conversation <-> OpenAI-compatible format (offline)."""

from types import SimpleNamespace

from rosa_agent.providers import GeminiClient, _to_openai_messages, _to_openai_tools
from rosa_agent.tools import CUSTOMER_TOOLS


def test_conversation_conversion_keeps_tool_call_and_signature():
    raw_call = {"id": "c1", "type": "function", "function": {"name": "search_products", "arguments": "{\"query\": \"крем\"}"},
                "extra_content": {"google": {"thought_signature": "sig"}}}
    messages = [
        {"role": "user", "content": "Колко струва кремът?"},
        {"role": "assistant", "content": [SimpleNamespace(type="tool_use", id="c1", name="search_products",
                                                          input={"query": "крем"}, raw=raw_call)]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "{}"}]},
    ]
    out = _to_openai_messages([{"type": "text", "text": "SYSTEM"}], messages)
    assert out[0] == {"role": "system", "content": "SYSTEM"}
    assert out[2]["tool_calls"][0] is raw_call  # thought signature echoed unchanged
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": "{}"}


def test_tools_conversion():
    tools = {t["function"]["name"]: t["function"] for t in _to_openai_tools(CUSTOMER_TOOLS)}
    assert "parameters" not in tools["get_approved_promo_codes"]  # empty schema omitted
    assert "additionalProperties" not in tools["escalate_to_human"]["parameters"]


def test_response_mapping(monkeypatch):
    client = GeminiClient(api_key="x")
    monkeypatch.setattr(client, "post", lambda body: {
        "id": "r1", "model": "gemini-test",
        "choices": [{"finish_reason": "tool_calls", "message": {"content": None, "tool_calls": [
            {"id": "c9", "type": "function", "function": {"name": "get_store_policy", "arguments": "{\"topic\": \"shipping\"}"}}]}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5}})
    res = client.messages.create(model="m", max_tokens=100, messages=[{"role": "user", "content": "x"}],
                                 tools=CUSTOMER_TOOLS, betas=["ignored"], fallbacks="default")
    assert res.stop_reason == "tool_use"
    assert res.content[0].name == "get_store_policy" and res.content[0].input == {"topic": "shipping"}
    assert res.usage.input_tokens == 10


def test_fallback_to_next_model_on_quota(monkeypatch):
    from rosa_agent.providers import ProviderError

    client = GeminiClient(api_key="x", fallback_models=["m1", "m2"])
    tried = []

    def post(body):
        tried.append(body["model"])
        if body["model"] == "m1":
            raise ProviderError("Gemini HTTP 429: quota", retryable=True)
        return {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}], "model": body["model"]}

    monkeypatch.setattr(client, "post", post)
    res = client.messages.create(model="m1", max_tokens=10, messages=[{"role": "user", "content": "x"}])
    assert tried == ["m1", "m2"] and res.model == "m2" and res.content[0].text == "ok"


def test_non_retryable_error_is_not_masked(monkeypatch):
    import pytest

    from rosa_agent.providers import ProviderError

    client = GeminiClient(api_key="x", fallback_models=["m1", "m2"])
    monkeypatch.setattr(client, "post", lambda body: (_ for _ in ()).throw(ProviderError("HTTP 400", retryable=False)))
    with pytest.raises(ProviderError):
        client.messages.create(model="m1", max_tokens=10, messages=[{"role": "user", "content": "x"}])
