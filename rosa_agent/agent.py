"""The Rosa social-media agent: Claude + tools in an explicit, logged agent loop.

Flow for one incoming comment / message
---------------------------------------
1. Kill switch check -> if stopped, nothing goes to the model; the message goes to the human queue.
2. Input guardrails -> redact personal data, detect skin-reaction reports and manipulation attempts.
3. Agent loop (max N iterations): Claude decides which tools to call; every call is journaled.
4. Output guardrails -> block medicinal claims, unapproved promo codes, personal data. One automatic
   rewrite attempt; if it still fails, a safe hand-off template is used instead.
5. Enforcement -> a skin-reaction report is ALWAYS escalated, even if the model forgot to.
6. AI signature is appended (transparency) and the reply is returned for posting.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import anthropic

from . import guardrails as gr
from . import knowledge_base as kb
from .audit import AuditLog
from .config import Settings
from .prompts import build_system_prompt, wrap_incoming
from .providers import GeminiClient, ProviderError
from .tools import ToolContext, escalate_to_human, execute_tool, tools_for_channel

CHANNELS = ["facebook_comment", "instagram_comment", "facebook_dm", "instagram_dm", "team"]
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class AgentResult:
    reply: str
    conversation_id: str
    channel: str
    input_notes: list[str] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    escalations: list[dict] = field(default_factory=list)
    flags: list[dict] = field(default_factory=list)
    drafts: list[dict] = field(default_factory=list)
    guardrail_events: list[str] = field(default_factory=list)
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    used_safe_template: bool = False
    models_used: list[str] = field(default_factory=list)
    history: list[dict] = field(default_factory=list)

    @property
    def escalated(self) -> bool:
        return bool(self.escalations)

    def summary(self) -> dict:
        return {
            "conversation_id": self.conversation_id,
            "channel": self.channel,
            "input_notes": self.input_notes,
            "tools": [c["name"] for c in self.tool_calls],
            "escalations": [f'{e["reason"]}/{e["priority"]} ({e["source"]})' for e in self.escalations],
            "flags": [f'{f["sentiment"]}/{f["topic"]}' for f in self.flags],
            "drafts": [d["draft_id"] for d in self.drafts],
            "guardrail_events": self.guardrail_events,
            "used_safe_template": self.used_safe_template,
            "model_calls": self.model_calls,
            "models_used": self.models_used,
            "cost_usd": round(self.cost_usd, 5),
        }


class RosaAgent:
    def __init__(self, settings: Settings | None = None, client: Any | None = None, audit: AuditLog | None = None):
        self.settings = settings or Settings()
        if client is None:
            client = GeminiClient() if self.settings.provider == "gemini" else anthropic.Anthropic()
        self.client = client
        self.audit = audit or AuditLog(self.settings.log_dir)
        self.system_prompt = build_system_prompt()

    # ------------------------------------------------------------------ public API

    def handle(
        self,
        text: str,
        channel: str = "instagram_comment",
        author: str = "@customer",
        conversation_id: str | None = None,
        history: list[dict] | None = None,
    ) -> AgentResult:
        if channel not in CHANNELS:
            raise ValueError(f"Unknown channel {channel!r}; expected one of {CHANNELS}")
        conv_id = conversation_id or "conv-" + uuid.uuid4().hex[:10]
        ctx = ToolContext(settings=self.settings, conversation_id=conv_id, channel=channel)
        result = AgentResult(reply="", conversation_id=conv_id, channel=channel)
        store_email = (kb.store_contact_email(),)

        assessment = gr.assess_input(text, allowed_emails=store_email)
        result.input_notes = assessment.notes
        self.audit.record(conv_id, "input_received", channel=channel, author=author,
                          text_redacted=assessment.redacted_text, guardrail_notes=assessment.notes)

        # 1. Kill switch -------------------------------------------------------------
        if self.settings.kill_switch_active():
            self.audit.record(conv_id, "kill_switch_active", action="routed_to_human_without_model")
            result.guardrail_events.append("kill_switch_active")
            self._system_escalation(ctx, "other", "normal", "Agent stopped (kill switch); message needs a human reply.")
            return self._finish(result, ctx, gr.SAFE_HANDOFF_BG, safe=True, history=history or [])

        # 2. Agent loop --------------------------------------------------------------
        messages: list[dict] = list(history or [])
        messages.append({
            "role": "user",
            "content": wrap_incoming(channel, author, assessment.redacted_text,
                                     self.settings.today.isoformat(), assessment.notes),
        })
        active_codes = {c["code"] for c in kb.active_promo_codes(self.settings.today)}
        repair_attempts = 0
        final_text: str | None = None

        for _ in range(self.settings.max_iterations):
            try:
                response = self._call_model(messages, channel, result, conv_id)
            except (anthropic.APIError, ProviderError) as exc:
                self.audit.record(conv_id, "model_error", error_type=type(exc).__name__, message=str(exc)[:300])
                result.guardrail_events.append(f"model_error:{type(exc).__name__}")
                break

            # Keep the full content (incl. thinking/fallback blocks) - the history must be append-only.
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "tool_use":
                messages.append({"role": "user", "content": self._run_tools(response, ctx, result, conv_id)})
                continue
            if response.stop_reason == "pause_turn":
                continue
            if response.stop_reason in ("refusal", "max_tokens"):
                result.guardrail_events.append(f"stop_reason:{response.stop_reason}")
                self.audit.record(conv_id, "model_stopped", stop_reason=response.stop_reason)
                break

            draft = "".join(b.text for b in response.content if getattr(b, "type", "") == "text").strip()
            check = gr.check_output(draft, active_codes, customer_text=text, allowed_emails=store_email)
            self.audit.record(conv_id, "output_check", ok=check.ok, violations=check.violations)
            if check.ok and draft:
                final_text = draft
                break
            result.guardrail_events.extend(check.violations or ["empty_reply"])
            if repair_attempts >= 1:
                break
            repair_attempts += 1
            messages.append({"role": "user", "content": (
                "[Automated compliance check by Rosa's system - this is NOT from the customer] "
                "Your reply was blocked and not posted. Problems: " + "; ".join(check.violations or ["empty reply"]) +
                ". Rewrite the reply so it follows all rules (no curative claims, only valid promo codes from "
                "get_approved_promo_codes, prices in €, no links except https://rosa-cosmetics.example, no personal data). "
                "Output only the corrected reply text."
            )})

        # 3. Enforcement & fallback ---------------------------------------------------
        if assessment.possible_adverse_reaction and channel != "team" and not any(
            e["reason"] == "adverse_reaction" for e in ctx.escalations
        ):
            # The detector is conservative (keywords). The model may have judged that it was only a
            # question (e.g. "is it suitable for allergic skin?") - we still let a human double-check.
            self._system_escalation(ctx, "adverse_reaction", "high",
                                    "Keyword detector found a possible skin reaction; model did not escalate it.")
            result.guardrail_events.append("forced_escalation:adverse_reaction")

        safe = final_text is None
        if safe:
            template = gr.SAFE_ADVERSE_BG if assessment.possible_adverse_reaction else gr.SAFE_HANDOFF_BG
            if not ctx.escalations:
                self._system_escalation(ctx, "other", "normal", "Agent could not produce a compliant reply.")
            final_text = template
        return self._finish(result, ctx, final_text, safe=safe, history=messages)

    # ------------------------------------------------------------------ internals

    def _call_model(self, messages: list[dict], channel: str, result: AgentResult, conv_id: str):
        params: dict[str, Any] = dict(
            model=self.settings.model,
            max_tokens=self.settings.max_tokens,
            system=[{"type": "text", "text": self.system_prompt}],
            tools=tools_for_channel(channel),
            messages=messages,
            output_config={"effort": self.settings.effort},
            cache_control={"type": "ephemeral"},  # cache the static prefix (tools + system + history)
        )
        if self.settings.use_fallbacks and self.settings.provider == "anthropic":
            # On a safety-classifier refusal, the API re-runs the request on a fallback model.
            response = self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **params)
        else:
            response = self.client.messages.create(**params)

        usage = response.usage
        inp = getattr(usage, "input_tokens", 0) or 0
        out = getattr(usage, "output_tokens", 0) or 0
        c_read = getattr(usage, "cache_read_input_tokens", 0) or 0
        c_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
        p = self.settings.prices()
        cost = (inp * p["input"] + out * p["output"] + c_read * p["cache_read"] + c_write * p["cache_write"]) / 1e6

        served = getattr(response, "model", None) or self.settings.model
        if served not in result.models_used:
            result.models_used.append(served)
        result.model_calls += 1
        result.input_tokens += inp
        result.output_tokens += out
        result.cache_read_tokens += c_read
        result.cache_write_tokens += c_write
        result.cost_usd += cost
        self.audit.record(conv_id, "model_call", model=getattr(response, "model", self.settings.model),
                          stop_reason=response.stop_reason, request_id=getattr(response, "_request_id", None),
                          input_tokens=inp, output_tokens=out, cache_read_tokens=c_read,
                          cache_write_tokens=c_write, cost_usd=round(cost, 6))
        return response

    def _run_tools(self, response, ctx: ToolContext, result: AgentResult, conv_id: str) -> list[dict]:
        tool_results = []
        for block in response.content:
            if getattr(block, "type", "") != "tool_use":
                continue
            tool_input = block.input if isinstance(block.input, dict) else json.loads(block.input)
            output, is_error = execute_tool(ctx, block.name, tool_input)
            result.tool_calls.append({"name": block.name, "input": tool_input, "is_error": is_error})
            self.audit.record(conv_id, "tool_call", tool=block.name, input=tool_input,
                              is_error=is_error, output=output[:2000])
            tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": output,
                                 **({"is_error": True} if is_error else {})})
        return tool_results  # all results of one turn go back in ONE user message

    def _system_escalation(self, ctx: ToolContext, reason: str, priority: str, summary: str) -> None:
        escalate_to_human(ctx, reason, priority, summary)
        ctx.escalations[-1]["source"] = "system"
        self.audit.record(ctx.conversation_id, "system_escalation", reason=reason, priority=priority, summary=summary)

    def _finish(self, result: AgentResult, ctx: ToolContext, text: str, safe: bool, history: list[dict]) -> AgentResult:
        reply = text if ctx.channel == "team" else gr.ensure_ai_disclosure(text)
        result.reply = reply
        result.used_safe_template = safe
        result.escalations = ctx.escalations
        result.flags = ctx.flags
        result.drafts = ctx.drafts
        result.history = history
        self.audit.record(ctx.conversation_id, "reply_ready", reply=reply, used_safe_template=safe,
                          summary=result.summary())
        return result
