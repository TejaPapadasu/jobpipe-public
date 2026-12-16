"""Test setup: no live network, a synthetic profile, and the repo's real config.yaml."""

from __future__ import annotations

import socket
from pathlib import Path

import httpx
import pytest

from jobpipe.config import load_config
from jobpipe.net import safe_http
from jobpipe.profile_index import load_profile

FIXTURES = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise RuntimeError("live network access is disabled in tests; use httpx.MockTransport")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    for name in ("JSEARCH_API_KEY", "NTFY_TOPIC", "GOOGLE_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    safe_http.reset_caches()
    yield
    safe_http.reset_caches()


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config.yaml")
    c = c.model_copy(update={
        "profile": c.profile.model_copy(update={"path": str(FIXTURES / "profile.yaml")}),
        "resume": c.resume.model_copy(update={"variants_file": str(FIXTURES / "variants.yaml"), "out_dir": str(tmp_path / "out"),
                                              "condensed_file": str(tmp_path / "condensed_bullets.yaml")}),
        "http": c.http.model_copy(update={"per_host_delay_seconds": 0.0}),
        "llm": c.llm.model_copy(update={"backend": "mock", "concurrency": 2}),
    })
    c.taxonomy = load_config(ROOT / "config.yaml").taxonomy
    return c


@pytest.fixture
def profile(cfg):
    return load_profile(path=FIXTURES / "profile.yaml")


def mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def load_json(name: str):
    import json

    return json.loads((FIXTURES / name).read_text())
