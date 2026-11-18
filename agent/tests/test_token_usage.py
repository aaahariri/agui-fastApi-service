"""One token-usage log line per request (prompt, completion, total, model, endpoint, section index)."""

import logging
from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from generate_helpers import BODY_MARK, blk, callout_specs, doc_blocks, para
from main import app
import json


class _Response:
    status_code = 200

    def __init__(self, prompt: str) -> None:
        self._prompt = prompt

    def json(self) -> dict:
        content = json.dumps({"components": callout_specs(self._prompt)} if BODY_MARK in self._prompt else {"layout_type": "summary_layout"})
        return {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}


class _JevResponse:
    status_code = 200

    def raise_for_status(self) -> None: ...

    def json(self) -> dict:
        from jev_classifier import _document_types

        top = next(iter(_document_types()))
        probabilities = {top: 1.0}
        answers = {q: {"probabilities": probabilities} for q in ("document_type", "document_type_reversed")}
        return {"answers": answers, "usage": {"prompt_tokens": 50, "completion_tokens": 5, "total_tokens": 55}}


class _Client:
    def __init__(self, *a, **k) -> None: ...
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

    async def post(self, url, headers=None, json=None):
        if url.endswith("/systemone"):
            return _JevResponse()
        return _Response(json["messages"][-1]["content"])


@pytest.fixture(autouse=True)
def _env(monkeypatch, caplog):
    monkeypatch.setenv("JEV_DISABLED", "1")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GENERATE_MODEL", "test/model-x")
    monkeypatch.delenv("COMPONENT_MODEL", raising=False)
    monkeypatch.setattr(llm_orchestrator.httpx, "AsyncClient", _Client)  # no network: the model call is faked at the HTTP client
    caplog.set_level(logging.INFO, logger="agent")
    with patch("main.API_KEY", ""):
        yield


def _usage_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "[usage]" in r.getMessage()]


def _section_body(n: int, mode: str = "sections") -> dict:
    blocks = [blk(f"h{n}", "heading", f"Section {n}", 2), blk(f"p{n}", "paragraph", para(n, 1))]
    return {"mode": mode, "index": n, "title": f"Section {n}", "source_blocks": blocks}


def test_section_request_logs_one_usage_line(caplog):
    assert TestClient(app).post("/generate/section", json=_section_body(3)).status_code == 200
    (line,) = _usage_lines(caplog)
    assert "endpoint=/generate/section" in line and "section=3" in line and "model=test/model-x" in line
    assert "prompt=100" in line and "completion=20" in line and "total=120" in line and "calls=1" in line


def test_short_mode_sums_every_model_call_into_one_line(caplog):
    assert TestClient(app).post("/generate/section", json=_section_body(0, "short")).status_code == 200
    (line,) = _usage_lines(caplog)
    assert "calls=2" in line and "prompt=200" in line and "completion=40" in line and "total=240" in line


def test_plan_request_logs_one_line_with_zero_calls(caplog):
    assert TestClient(app).post("/generate/plan", json={"source_blocks": doc_blocks()}).status_code == 200
    (line,) = _usage_lines(caplog)
    assert "endpoint=/generate/plan" in line and "calls=0" in line and "total=0" in line


def test_a_rejected_request_still_logs_one_line(caplog):
    assert TestClient(app).post("/generate/section", json={"mode": "bogus"}).status_code == 422
    assert len(_usage_lines(caplog)) == 1


def test_short_mode_counts_the_jev_classifier_call(caplog, monkeypatch):
    monkeypatch.delenv("JEV_DISABLED", raising=False)
    assert TestClient(app).post("/generate/section", json=_section_body(0, "short")).status_code == 200
    (line,) = _usage_lines(caplog)
    assert "model=jev,test/model-x" in line and "calls=3" in line and "prompt=250" in line and "completion=45" in line and "total=295" in line


def test_jev_reply_that_is_not_an_object_falls_back_to_the_heuristic(caplog, monkeypatch):
    monkeypatch.delenv("JEV_DISABLED", raising=False)
    monkeypatch.setattr(_JevResponse, "json", lambda self: ["not", "an", "object"])
    response = TestClient(app).post("/generate/section", json=_section_body(0, "short"))
    assert response.status_code == 200 and response.json()["components"]
    (line,) = _usage_lines(caplog)
    assert "calls=3" in line and "usage_reported=2" in line and "prompt=200" in line and "model=jev,test/model-x" in line
