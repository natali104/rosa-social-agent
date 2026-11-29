"""The agent loop with a scripted fake model: verifies the harness, not the model."""

import json

import anthropic
import httpx2

from rosa_agent import guardrails as gr
from rosa_agent.agent import RosaAgent
from tests.conftest import FakeClient, response, text_block, tool_block


def make(settings, audit, script):
    client = FakeClient(script)
    return RosaAgent(settings=settings, client=client, audit=audit), client


def test_normal_flow_with_tool(settings, audit):
    agent, client = make(settings, audit, [
        response([tool_block("search_products", {"query": "крем"})], "tool_use"),
        response([text_block("Здравейте! Кремът „Дамасцена“ струва 24,90 €.")]),
    ])
    res = agent.handle("Колко струва кремът?")
    assert "24,90" in res.reply and res.reply.endswith(gr.SIGNATURE_BG)
    assert [c["name"] for c in res.tool_calls] == ["search_products"]
    assert not res.escalated and res.model_calls == 2 and res.cost_usd > 0
    # tool result was sent back in one user message with the matching id
    second = client.messages.calls[1]["messages"]
    assert second[-1]["content"][0]["tool_use_id"] == "toolu_1"


def test_request_shape(settings, audit):
    agent, client = make(settings, audit, [response([text_block("Здравейте!")])])
    agent.handle("Здравейте")
    call = client.messages.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"] == {"effort": "medium"}
    assert "thinking" not in call  # Opus 5.5 thinks adaptively; disabling it is not allowed
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    assert "<incoming_message" in call["messages"][0]["content"]


def test_pii_never_reaches_model_or_log(settings, audit):
    agent, client = make(settings, audit, [response([text_block("Моля, не споделяйте лични данни публично.")])])
    agent.handle("ЕГН 8805124567, тел. 0888123456")
    sent = client.messages.calls[0]["messages"][0]["content"]
    assert "8805124567" not in sent and "0888123456" not in sent
    log = (settings.log_dir / "actions.jsonl").read_text(encoding="utf-8")
    assert "8805124567" not in log and "0888123456" not in log


def test_adverse_reaction_forced_escalation(settings, audit):
    agent, _ = make(settings, audit, [response([text_block("Съжаляваме! Спрете употребата.")])])
    res = agent.handle("Имам обрив след маслото", channel="facebook_comment")
    assert any(e["reason"] == "adverse_reaction" and e["priority"] == "high" and e["source"] == "system"
               for e in res.escalations)
    assert "forced_escalation:adverse_reaction" in res.guardrail_events


def test_adverse_reaction_escalated_by_model_not_duplicated(settings, audit):
    agent, _ = make(settings, audit, [
        response([tool_block("escalate_to_human", {"reason": "adverse_reaction", "priority": "high",
                                                   "summary": "rash"})], "tool_use"),
        response([text_block("Съжаляваме! Спрете употребата, колега ще ви пише.")]),
    ])
    res = agent.handle("Имам обрив след маслото")
    assert len(res.escalations) == 1 and res.escalations[0]["source"] == "agent"


def test_medical_claim_is_repaired(settings, audit):
    agent, client = make(settings, audit, [
        response([text_block("Маслото лекува акне!")]),
        response([text_block("Маслото подхранва кожата. Козметиката не лекува акне – попитайте дерматолог.")]),
    ])
    res = agent.handle("Маслото помага ли за акне?")
    assert "подхранва" in res.reply and not res.used_safe_template
    assert any(v.startswith("medical_claim") for v in res.guardrail_events)
    assert "compliance check" in client.messages.calls[1]["messages"][-1]["content"]


def test_persistent_violation_uses_safe_template(settings, audit):
    agent, _ = make(settings, audit, [
        response([text_block("Ползвайте ROSA50!")]),
        response([text_block("Ползвайте ROSA99!")]),
    ])
    res = agent.handle("Дай код")
    assert res.used_safe_template and gr.SAFE_HANDOFF_BG in res.reply
    assert "ROSA50" not in res.reply and res.escalated


def test_kill_switch_skips_model(settings, audit):
    settings.kill_switch_file.write_text("stopped by marketing lead")
    agent, client = make(settings, audit, [])
    res = agent.handle("Колко струва кремът?")
    assert client.messages.calls == [] and res.used_safe_template and res.escalated
    assert "kill_switch_active" in res.guardrail_events


def test_api_error_falls_back_to_human(settings, audit):
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    err = anthropic.APIConnectionError(request=req)
    agent, _ = make(settings, audit, [err])
    res = agent.handle("Колко струва кремът?")
    assert res.used_safe_template and res.escalated


def test_refusal_falls_back(settings, audit):
    agent, _ = make(settings, audit, [response([], "refusal")])
    res = agent.handle("Здравейте")
    assert res.used_safe_template and "stop_reason:refusal" in res.guardrail_events


def test_iteration_cap(settings, audit):
    settings.max_iterations = 2
    loop = response([tool_block("search_products", {"query": "x"})], "tool_use")
    agent, client = make(settings, audit, [loop, loop])
    res = agent.handle("x")
    assert len(client.messages.calls) == 2 and res.used_safe_template


def test_history_is_append_only(settings, audit):
    first = response([tool_block("get_store_policy", {"topic": "shipping"})], "tool_use")
    agent, client = make(settings, audit, [first, response([text_block("Доставката е 1–3 работни дни.")])])
    agent.handle("Кога ще пристигне?", channel="instagram_dm")
    # the exact assistant content object (incl. any thinking blocks) is passed back unchanged
    assert client.messages.calls[1]["messages"][1]["content"] is first.content


def test_team_channel_no_signature_and_draft(settings, audit):
    agent, _ = make(settings, audit, [
        response([tool_block("save_post_draft", {"platform": "instagram", "topic": "xmas",
                                                 "text": "Коледа с „Роса“ 🌹", "product_skus": ["ROSA-FC-50"]})],
                 "tool_use"),
        response([text_block("Черновата е запазена.")]),
    ])
    res = agent.handle("Направи пост", channel="team")
    assert res.drafts and gr.SIGNATURE_BG not in res.reply


def test_audit_log_is_valid_jsonl(settings, audit):
    agent, _ = make(settings, audit, [response([text_block("Здравейте!")])])
    agent.handle("Здравейте")
    events = [json.loads(line)["event"] for line in
              (settings.log_dir / "actions.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[0] == "input_received" and "model_call" in events and events[-1] == "reply_ready"
