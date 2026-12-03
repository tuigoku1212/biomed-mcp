"""Shared test configuration.

All HTTP is mocked with respx, so the suite runs fully offline. Fixtures in ``tests/fixtures/``
are trimmed real responses from ClinicalTrials.gov, UniProt and openFDA (personal contact
details removed). The PubMed and Europe PMC fixtures are hand-built after the documented
E-utilities, Europe PMC REST and JATS formats and contain synthetic records (PMIDs 9000000x and
9000001x, PMCIDs PMC99000xx, DOI test prefix 10.5555) rather than real articles.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from biomed_mcp import _cache, _http, pubmed
from biomed_mcp.ratelimit import RateLimiter

FIXTURES = Path(__file__).parent / "fixtures"


def load_json(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def load_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--live",
        action="store_true",
        default=False,
        help="also run tests marked 'live', which call the real public APIs",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--live"):
        return
    skip_live = pytest.mark.skip(reason="calls real APIs; run with --live")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture(autouse=True)
def _offline_defaults(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Make offline tests deterministic and fast: no ambient API keys, no real waiting.

    The response cache is switched off for every test (live ones included, so they always reach
    the real APIs); cache tests enable it explicitly.
    """
    for var in (_cache.CACHE_DIR_ENV, _cache.CACHE_TTL_ENV):
        monkeypatch.delenv(var, raising=False)
    if "live" in request.keywords:
        return
    for var in ("NCBI_API_KEY", "NCBI_EMAIL", "OPENFDA_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(_http, "BACKOFF_SECONDS", 0.0)
    monkeypatch.setattr(pubmed, "ncbi_limiter", lambda: RateLimiter(1000.0))
