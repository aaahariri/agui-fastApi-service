"""POST /generate/plan: split source blocks into sections with no model call."""

from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

import llm_orchestrator
from generate_helpers import blk, doc_blocks
from main import app
from section_api import plan_sections, SourceBlock
from section_orchestrator import MAX_INPUT_CHARS, PSEUDO_CHUNK_CHARS


@pytest.fixture(autouse=True)
def _no_auth():
    with patch("main.API_KEY", ""):
        yield


def _plan(blocks: list[dict]) -> dict:
    return TestClient(app).post("/generate/plan", json={"source_blocks": blocks}).json()


def _long_unstructured(count: int = 40, size: int = 1000) -> list[dict]:
    return [blk(f"b{i}", "paragraph", f"{i:03d} " + "word " * (size // 5)) for i in range(count)]


def test_level_two_headings_start_sections():
    plan = _plan(doc_blocks(sections=5))
    assert plan["mode"] == "sections"
    assert [s["title"] for s in plan["sections"]] == ["", *[f"Section {n}" for n in range(1, 6)]]
    assert plan["sections"][3]["block_ids"] == ["h3-2", "p3a", "p3b"]


def test_other_heading_levels_do_not_start_sections():
    blocks = doc_blocks(sections=4)
    blocks.insert(5, blk("h3-sub", "heading", "A sub heading", 3))
    plan = _plan(blocks)
    assert len(plan["sections"]) == 5
    assert "h3-sub" in plan["sections"][1]["block_ids"]


def test_preamble_is_section_zero():
    plan = _plan(doc_blocks(sections=4))
    first = plan["sections"][0]
    assert (first["index"], first["title"], first["block_ids"]) == (0, "", ["h1", "pre"])


def test_document_starting_with_a_heading_has_no_empty_preamble():
    plan = _plan(doc_blocks(sections=4, preamble=False))
    assert [s["index"] for s in plan["sections"]] == [0, 1, 2, 3]
    assert plan["sections"][0]["title"] == "Section 1"


def test_long_text_without_headings_gets_pseudo_sections_at_block_boundaries():
    blocks = _long_unstructured()
    plan = _plan(blocks)
    assert plan["mode"] == "sections"
    sections = plan["sections"]
    assert len(sections) > 1
    assert all(s["title"] == "" for s in sections)
    sizes = {b["id"]: len(b["text"]) for b in blocks}
    for s in sections:
        # a cut falls between blocks: a section never exceeds the chunk limit by more than its last block
        assert sum(sizes[i] for i in s["block_ids"][:-1]) <= PSEUDO_CHUNK_CHARS


def test_short_document_is_one_section_in_short_mode():
    plan = _plan(doc_blocks(sections=2))
    assert plan["mode"] == "short"
    assert len(plan["sections"]) == 1
    assert plan["sections"][0]["index"] == 0


@pytest.mark.parametrize("blocks", [doc_blocks(sections=2), doc_blocks(sections=6), _long_unstructured(), doc_blocks(sections=5, preamble=False)])
def test_every_block_id_appears_in_exactly_one_section_in_order(blocks):
    plan = _plan(blocks)
    flat = [i for s in plan["sections"] for i in s["block_ids"]]
    assert flat == [b["id"] for b in blocks]
    assert [s["index"] for s in plan["sections"]] == list(range(len(plan["sections"])))


def test_plan_makes_no_model_call(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the plan must not call a model")

    monkeypatch.setattr(llm_orchestrator, "call_llm", boom)
    monkeypatch.setattr(llm_orchestrator.httpx, "AsyncClient", boom)
    monkeypatch.setattr("codex_backend.asyncio.create_subprocess_exec", boom)
    for blocks in (doc_blocks(sections=2), doc_blocks(sections=6), _long_unstructured()):
        assert TestClient(app).post("/generate/plan", json={"source_blocks": blocks}).status_code == 200


def test_plan_sections_is_pure_over_block_models():
    blocks = [SourceBlock(**b) for b in doc_blocks(sections=4)]
    assert plan_sections(blocks) == plan_sections(blocks)


@pytest.mark.parametrize("body", [
    {},
    {"source_blocks": []},
    {"source_blocks": [{"id": "a", "kind": "paragraph"}]},
    {"source_blocks": [{"id": "a", "kind": "paragraph", "text": "x"}, {"id": "a", "kind": "paragraph", "text": "y"}]},
    {"source_blocks": [{"id": "a", "kind": "heading", "text": "x", "level": 9}]},
])
def test_malformed_plan_request_is_422(body):
    response = TestClient(app).post("/generate/plan", json=body)
    assert response.status_code == 422
    assert response.json()["retryable"] is False


def test_heading_block_without_level_is_422():
    response = TestClient(app).post("/generate/plan", json={"source_blocks": [blk("h", "heading", "No level")]})
    assert response.status_code == 422
    assert response.json()["retryable"] is False


def test_oversize_body_is_413_and_not_retryable():
    response = TestClient(app).post("/generate/plan", content=b" " * 1_000_001, headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert response.json() == {"error": "Body too large", "retryable": False}


def test_invalid_json_is_400():
    response = TestClient(app).post("/generate/plan", content=b"nope", headers={"content-type": "application/json"})
    assert response.status_code == 400


def test_oversize_document_is_422():
    response = TestClient(app).post("/generate/plan", json={"source_blocks": [blk("a", "paragraph", "x" * (MAX_INPUT_CHARS + 1))]})
    assert response.status_code == 422


def test_plan_requires_the_api_key_when_one_is_set():
    with patch("main.API_KEY", "secret"):
        client = TestClient(app)
        body = {"source_blocks": doc_blocks(sections=2)}
        assert client.post("/generate/plan", json=body).status_code == 401
        assert client.post("/generate/plan", json=body, headers={"Authorization": "Bearer secret"}).status_code == 200
