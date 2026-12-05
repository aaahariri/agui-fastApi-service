"""Warnings and errors log lengths, counts and keys, never document or model text."""
import asyncio
import logging

import httpx
import pytest

import llm_orchestrator as orchestrator

SENTINEL = "SENTINEL-DOCUMENT-TEXT-7731"


def test_unparseable_component_response_logs_its_length_not_its_text(monkeypatch, caplog):
    async def fake(*a, **k):
        return f"not json {SENTINEL}"
    monkeypatch.setattr(orchestrator, "call_llm", fake)
    with caplog.at_level(logging.DEBUG), pytest.raises(Exception):
        asyncio.run(orchestrator.select_components_with_llm({"title": "t"}, {}, SENTINEL))
    assert SENTINEL not in caplog.text and "No components parsed" in caplog.text


def test_llm_http_error_logs_and_raises_without_the_response_body(monkeypatch, caplog):
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    real = httpx.AsyncClient
    monkeypatch.setattr(orchestrator.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(lambda r: httpx.Response(400, text=f"bad {SENTINEL}")), **kw))
    with caplog.at_level(logging.DEBUG), pytest.raises(Exception) as err:
        asyncio.run(orchestrator.call_llm("hi"))
    assert SENTINEL not in caplog.text and SENTINEL not in str(err.value) and "400" in str(err.value)


def test_parse_log_does_not_contain_the_document_title(monkeypatch, caplog):
    async def fake(prompt, *a, **k):
        return "{}"
    monkeypatch.setattr(orchestrator, "call_llm", fake)
    monkeypatch.setenv("JEV_DISABLED", "1")
    with caplog.at_level(logging.DEBUG):
        try:
            asyncio.run(orchestrator.orchestrate_dashboard_with_llm_list(f"# {SENTINEL}\n\nA paragraph of text."))
        except Exception:
            pass
    assert SENTINEL not in caplog.text
