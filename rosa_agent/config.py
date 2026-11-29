"""Central configuration. Every value can be overridden with an environment variable
(or a local `.env` file, which is git-ignored and never committed)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
KNOWLEDGE_DIR = Path(__file__).resolve().parent / "knowledge"


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader (KEY=VALUE lines) so we do not need an extra dependency.
    Existing environment variables always win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(PROJECT_ROOT / ".env")


def _bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


# Claude API list prices, USD per 1M tokens (checked Nov 2026 - verify before production use).
PRICING_USD_PER_MTOK = {
    "claude-opus-5-5": {"input": 4.00, "output": 20.00, "cache_read": 0.20, "cache_write": 5.00},
    "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50},
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
}
# Gemini free tier (Google AI Studio key): no charge, rate-limited.
FREE_TIER = {"input": 0.0, "output": 0.0, "cache_read": 0.0, "cache_write": 0.0}

DEFAULT_MODELS = {"anthropic": "claude-opus-5-5", "gemini": "gemini-3-flash-preview"}


def provider() -> str:
    """anthropic (Claude, default) or gemini (free tier)."""
    return os.environ.get("ROSA_PROVIDER", "anthropic").strip().lower()


def has_api_credentials() -> bool:
    """True if a credential for the selected provider is configured."""
    if provider() == "gemini":
        return bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


MISSING_KEY_HELP = (
    "No API key found. Copy .env.example to .env and set ANTHROPIC_API_KEY=... (Claude), or "
    "ROSA_PROVIDER=gemini and GEMINI_API_KEY=... (free key from aistudio.google.com). "
    "The .env file is git-ignored."
)


@dataclass
class Settings:
    provider: str = field(default_factory=provider)
    model: str = field(default_factory=lambda: os.environ.get("ROSA_MODEL") or DEFAULT_MODELS.get(provider(), "claude-opus-5-5"))
    # Opus 5.5 always thinks adaptively; effort is the depth/cost control. Default on the API is
    # "medium" - we set it explicitly so the behaviour is documented and tunable.
    effort: str = field(default_factory=lambda: os.environ.get("ROSA_EFFORT", "medium"))
    max_tokens: int = field(default_factory=lambda: int(os.environ.get("ROSA_MAX_TOKENS", "16000")))
    # Hard ceiling on model<->tool round trips for a single incoming message.
    max_iterations: int = field(default_factory=lambda: int(os.environ.get("ROSA_MAX_ITERATIONS", "6")))
    # Server-side refusal fallbacks (beta). Turn off if your account does not have the beta.
    use_fallbacks: bool = field(default_factory=lambda: _bool("ROSA_USE_FALLBACKS", True))
    # Kill switch: set ROSA_AGENT_ENABLED=0 or create the file named below to stop the agent.
    enabled: bool = field(default_factory=lambda: _bool("ROSA_AGENT_ENABLED", True))
    kill_switch_file: Path = field(
        default_factory=lambda: Path(os.environ.get("ROSA_KILL_SWITCH_FILE", str(PROJECT_ROOT / "STOP")))
    )
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("ROSA_DATA_DIR", str(PROJECT_ROOT / "data"))))
    log_dir: Path = field(default_factory=lambda: Path(os.environ.get("ROSA_LOG_DIR", str(PROJECT_ROOT / "logs"))))
    # Assumption used only for reporting costs in EUR.
    eur_per_usd: float = field(default_factory=lambda: float(os.environ.get("ROSA_EUR_PER_USD", "0.87")))
    # Business date (for promo-code validity). Override for reproducible tests.
    today: date = field(
        default_factory=lambda: date.fromisoformat(os.environ["ROSA_TODAY"]) if os.environ.get("ROSA_TODAY") else date.today()
    )

    def kill_switch_active(self) -> bool:
        return (not self.enabled) or self.kill_switch_file.exists()

    def prices(self) -> dict[str, float]:
        if self.provider == "gemini":
            return FREE_TIER
        return PRICING_USD_PER_MTOK.get(self.model, PRICING_USD_PER_MTOK["claude-opus-5-5"])
