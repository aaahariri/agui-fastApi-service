"""The request body cap counts the bytes actually read, not the Content-Length header."""

from unittest.mock import patch

import pytest
from starlette.testclient import TestClient

from generate_helpers import blk
from main import app

ROUTES = ["/generate/plan", "/generate/section"]
CHUNK = b" " * 100_000


@pytest.fixture(autouse=True)
def _no_auth():
    with patch("main.API_KEY", ""):
        yield


@pytest.mark.parametrize("route", ROUTES)
def test_chunked_body_over_the_cap_is_413_without_a_content_length(route):
    response = TestClient(app).post(route, content=(CHUNK for _ in range(11)), headers={"content-type": "application/json"})
    assert response.request.headers.get("content-length") is None
    assert response.status_code == 413
    assert response.json() == {"error": "Body too large", "retryable": False}


@pytest.mark.parametrize("route", ROUTES)
def test_understated_content_length_does_not_bypass_the_cap(route):
    response = TestClient(app).post(route, content=b" " * 1_000_001, headers={"content-type": "application/json", "content-length": "10"})
    assert response.status_code == 413


@pytest.mark.parametrize("route", ROUTES)
def test_non_numeric_content_length_is_400(route):
    response = TestClient(app).post(route, content=b"{}", headers={"content-type": "application/json", "content-length": "abc"})
    assert response.status_code == 400
    assert response.json()["retryable"] is False


def test_normal_request_still_passes():
    response = TestClient(app).post("/generate/plan", json={"source_blocks": [blk("a", "paragraph", "hello there")]})
    assert response.status_code == 200
    assert response.json()["mode"] == "short"
