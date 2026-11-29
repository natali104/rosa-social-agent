"""Shared fixtures: an isolated settings object and a scripted fake Claude client,
so the harness (loop, tools, guardrails, enforcement) can be tested without an API key."""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from rosa_agent.audit import AuditLog  # noqa: E402
from rosa_agent.config import Settings  # noqa: E402


def text_block(text: str):
    return SimpleNamespace(type="text", text=text)


def tool_block(name: str, tool_input: dict, block_id: str = "toolu_1"):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=tool_input)


def response(content: list, stop_reason: str = "end_turn"):
    usage = SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=3000,
                            cache_creation_input_tokens=0)
    return SimpleNamespace(content=content, stop_reason=stop_reason, usage=usage, model="claude-opus-5-5")


class FakeMessages:
    def __init__(self, script: list):
        self.script = list(script)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append({**kwargs, "messages": list(kwargs["messages"])})
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeClient:
    def __init__(self, script: list):
        self.messages = FakeMessages(script)
        self.beta = SimpleNamespace(messages=self.messages)


@pytest.fixture
def settings(tmp_path) -> Settings:
    s = Settings()
    s.data_dir = tmp_path / "data"
    s.log_dir = tmp_path / "logs"
    s.kill_switch_file = tmp_path / "STOP"
    s.today = date(2026, 12, 1)
    s.enabled = True
    s.use_fallbacks = True
    s.provider = "anthropic"
    s.model = "claude-opus-5-5"
    return s


@pytest.fixture
def audit(settings) -> AuditLog:
    return AuditLog(settings.log_dir)
