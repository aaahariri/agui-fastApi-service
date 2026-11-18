"""
Per-request LLM token usage.

An endpoint starts a `UsageTotals` for its request; `call_llm` adds one record per completed model call
to whichever totals are active in the current context (asyncio tasks spawned by the request share them).
The endpoint logs ONE summary line when the request ends.
"""

from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any

from logger import logger


@dataclass
class UsageTotals:
    prompt: int = 0
    completion: int = 0
    total: int = 0
    calls: int = 0
    reported: int = 0  # calls whose provider returned a usage block
    models: set[str] = field(default_factory=set)


_current: ContextVar[UsageTotals | None] = ContextVar("llm_usage_totals", default=None)


def start_usage() -> tuple[UsageTotals, Token[UsageTotals | None]]:
    totals = UsageTotals()
    return totals, _current.set(totals)


def stop_usage(token: Token[UsageTotals | None]) -> None:
    _current.reset(token)


def _count(usage: dict[str, Any], key: str) -> int:
    value = usage.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def record_usage(model: str, usage: dict[str, Any] | None) -> None:
    """Add one model call to the active request totals (no-op outside a request). `usage` is the provider's usage block."""
    totals = _current.get()
    if totals is None:
        return
    totals.calls += 1
    totals.models.add(model)
    if not isinstance(usage, dict):
        return
    prompt, completion = _count(usage, "prompt_tokens"), _count(usage, "completion_tokens")
    totals.reported += 1
    totals.prompt += prompt
    totals.completion += completion
    totals.total += _count(usage, "total_tokens") or prompt + completion


def log_usage(endpoint: str, section: int | None, totals: UsageTotals) -> None:
    """The single per-request usage line."""
    logger.info(
        f"[usage] endpoint={endpoint} section={'-' if section is None else section} "
        f"model={','.join(sorted(totals.models)) or 'none'} prompt={totals.prompt} completion={totals.completion} "
        f"total={totals.total} calls={totals.calls} usage_reported={totals.reported}"
    )
