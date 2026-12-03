import gzip
import json
import logging
from pathlib import Path

import httpx
import pytest

from biomed_mcp import _cache, _http
from biomed_mcp._cache import ResponseCache, cache_key, cacheable, ttl_from_env
from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError
from biomed_mcp.pubmed import search_pubmed
from tests.conftest import load_json

URL = "https://api.example.org/records"
EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"


@pytest.fixture
def cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "cache"
    monkeypatch.setenv(_cache.CACHE_DIR_ENV, str(directory))
    return directory


async def fetch(**kwargs):
    async with _http.new_client(5.0) as client:
        return await _http.get(client, URL, source="Example", **kwargs)


def entries(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.cache")) if directory.exists() else []


def request(url: str = URL, **params) -> httpx.Request:
    return httpx.Request("GET", url, params=params)


class FakeClock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


# --- Through _http.get -------------------------------------------------------------------------


async def test_cache_is_off_unless_configured(respx_mock):
    route = respx_mock.get(URL).respond(json={"n": 1})

    await fetch()
    await fetch()

    assert ResponseCache.from_env() is None
    assert route.call_count == 2


async def test_second_call_is_served_from_disk(respx_mock, cache_dir):
    route = respx_mock.get(URL).respond(json={"hits": [1, 2]}, headers={"X-Total-Results": "1144"})

    first = await fetch(params={"q": "insulin", "size": 3})
    second = await fetch(params={"size": 3, "q": "insulin"})  # same params, other order

    assert route.call_count == 1
    assert len(entries(cache_dir)) == 1
    assert second.status_code == 200
    assert _http.json_body(second, "Example") == _http.json_body(first, "Example")
    assert second.headers["X-Total-Results"] == "1144"
    assert second.headers["Content-Type"] == "application/json"
    assert second.url.params["q"] == first.url.params["q"] == "insulin"


async def test_cache_hits_do_not_consume_rate_limit_slots(respx_mock, cache_dir):
    class CountingLimiter:
        calls = 0

        async def acquire(self):
            self.calls += 1

    limiter = CountingLimiter()
    respx_mock.get(URL).respond(json={})

    await fetch(limiter=limiter)
    await fetch(limiter=limiter)

    assert limiter.calls == 1


async def test_entries_ignore_credentials_but_not_other_params(respx_mock, cache_dir):
    route = respx_mock.get(URL).respond(json={})

    await fetch(params={"q": "x", "api_key": "secret-1", "email": "a@example.org"})
    await fetch(params={"q": "x", "api_key": "secret-2"})
    await fetch(params={"q": "y", "api_key": "secret-1"})

    assert route.call_count == 2
    for path in entries(cache_dir):
        assert b"secret" not in path.read_bytes()


@pytest.mark.parametrize(
    ("status", "kwargs", "error", "attempts"),
    [
        (404, {}, NotFoundError, 1),
        (400, {"json": {"error": "bad query"}}, InvalidInputError, 1),
        (503, {}, UpstreamError, _http.MAX_RETRIES + 1),
    ],
)
async def test_error_responses_are_never_cached(
    respx_mock, cache_dir, status, kwargs, error, attempts
):
    route = respx_mock.get(URL).respond(status, **kwargs)

    for _ in range(2):
        with pytest.raises(error):
            await fetch()

    assert entries(cache_dir) == []
    assert route.call_count == 2 * attempts


async def test_transient_failure_then_success_caches_only_the_success(respx_mock, cache_dir):
    route = respx_mock.get(URL).mock(
        side_effect=[httpx.Response(502), httpx.Response(200, json={"ok": True})]
    )

    await fetch()
    cached = await fetch()

    assert route.call_count == 2
    assert _http.json_body(cached, "Example") == {"ok": True}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"content": b"{not json", "headers": {"Content-Type": "application/json"}},
        {"content": b"  \n"},
    ],
)
async def test_malformed_or_empty_bodies_are_not_cached(respx_mock, cache_dir, kwargs):
    route = respx_mock.get(URL).respond(200, **kwargs)

    await fetch()
    await fetch()

    assert route.call_count == 2
    assert entries(cache_dir) == []


async def test_redirected_responses_are_not_cached(respx_mock, cache_dir):
    elsewhere = "https://misuse.example.org/blocked"
    route = respx_mock.get(URL).respond(302, headers={"Location": elsewhere})
    respx_mock.get(elsewhere).respond(200, html="<html>blocked</html>")

    await fetch()
    await fetch()

    assert route.call_count == 2
    assert entries(cache_dir) == []


async def test_sources_can_veto_caching_a_response(respx_mock, cache_dir):
    route = respx_mock.get(URL).respond(json={"status": "degraded"})

    await fetch(cacheable=lambda response: "degraded" not in response.text)
    await fetch(cacheable=lambda response: "degraded" not in response.text)

    assert route.call_count == 2


async def test_decoded_bodies_are_stored_without_transport_headers(respx_mock, cache_dir):
    respx_mock.get(URL).respond(
        content=gzip.compress(b'{"compressed": true}'),
        headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
    )

    await fetch()
    cached = await fetch()

    assert cached.json() == {"compressed": True}
    assert "Content-Encoding" not in cached.headers


async def test_corrupt_entries_are_refetched_and_replaced(respx_mock, cache_dir):
    route = respx_mock.get(URL).respond(json={"fresh": True})
    await fetch()
    (entry,) = entries(cache_dir)
    entry.write_bytes(b"\x00garbage")

    refetched = await fetch()
    cached = await fetch()

    assert route.call_count == 2
    assert refetched.json() == cached.json() == {"fresh": True}


async def test_unwritable_cache_never_breaks_a_call(respx_mock, tmp_path, monkeypatch, caplog):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    monkeypatch.setenv(_cache.CACHE_DIR_ENV, str(blocker))
    respx_mock.get(URL).respond(json={"ok": True})

    with caplog.at_level(logging.WARNING, logger="biomed_mcp._cache"):
        response = await fetch()

    assert response.json() == {"ok": True}
    assert "Could not write to the response cache" in caplog.text


async def test_pubmed_searches_are_cached_but_ncbi_error_bodies_are_not(respx_mock, cache_dir):
    esearch = respx_mock.get(f"{EUTILS}/esearch.fcgi").mock(
        side_effect=[
            httpx.Response(200, json={"esearchresult": {"ERROR": "Search Backend failed"}}),
            httpx.Response(200, json=load_json("pubmed_esearch.json")),
        ]
    )
    esummary = respx_mock.get(f"{EUTILS}/esummary.fcgi").respond(
        json=load_json("pubmed_esummary.json")
    )

    with pytest.raises(InvalidInputError, match="Search Backend failed"):
        await search_pubmed("CAR-T cytokine release syndrome", max_results=3)
    first = await search_pubmed("CAR-T cytokine release syndrome", max_results=3)
    second = await search_pubmed("CAR-T cytokine release syndrome", max_results=3)

    assert (esearch.call_count, esummary.call_count) == (2, 1)
    assert second == first
    assert len(entries(cache_dir)) == 2


# --- ResponseCache -----------------------------------------------------------------------------


def stored(cache: ResponseCache, body: bytes = b'{"a": 1}', **params) -> httpx.Request:
    req = request(**params)
    response = httpx.Response(
        200, content=body, headers={"Content-Type": "application/json"}, request=req
    )
    cache.store(req, response)
    return req


def test_entries_expire_after_the_ttl(tmp_path):
    clock = FakeClock()
    cache = ResponseCache(tmp_path, ttl=60, clock=clock)
    req = stored(cache)

    clock.now += 60
    assert cache.load(req).json() == {"a": 1}
    clock.now += 1
    assert cache.load(req) is None


def test_entries_from_the_future_are_ignored(tmp_path):
    clock = FakeClock()
    cache = ResponseCache(tmp_path, ttl=60, clock=clock)
    req = stored(cache)

    clock.now -= 5  # system clock went backwards

    assert cache.load(req) is None


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda raw: b"",
        lambda raw: b"not json\n" + raw.partition(b"\n")[2],
        lambda raw: raw[:-3],  # truncated body
        lambda raw: raw.replace(b'"format": 1', b'"format": 99'),
        lambda raw: raw.replace(b'"created": ', b'"created": "soon", "x": '),
        lambda raw: b"[1, 2]\n{}",
        lambda raw: b'{"format": 1}\n{}',
    ],
)
def test_corrupt_entries_are_misses(tmp_path, corrupt):
    cache = ResponseCache(tmp_path, ttl=60, clock=FakeClock())
    req = stored(cache)
    path = cache.path_for(req)

    path.write_bytes(corrupt(path.read_bytes()))

    assert cache.load(req) is None


def test_store_is_atomic_and_cleans_up_after_failures(tmp_path, monkeypatch, caplog):
    cache = ResponseCache(tmp_path, ttl=60, clock=FakeClock())
    stored(cache, body=b'{"v": 1}')

    def broken_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(_cache.os, "replace", broken_replace)
    with caplog.at_level(logging.WARNING, logger="biomed_mcp._cache"):
        req = stored(cache, body=b'{"v": 2}')

    assert "disk full" in caplog.text
    assert [p.name for p in tmp_path.iterdir()] == [cache.path_for(req).name]  # no temp files
    assert cache.load(req).json() == {"v": 1}  # the previous entry is intact


def test_entry_format_is_a_json_header_line_then_the_raw_body(tmp_path):
    cache = ResponseCache(tmp_path, ttl=60, clock=FakeClock(1234.5))
    req = stored(cache, body=b"<xml>\n  body\n</xml>")

    header, _, body = cache.path_for(req).read_bytes().partition(b"\n")

    meta = json.loads(header)
    assert meta["format"] == _cache.FORMAT_VERSION
    assert meta["created"] == 1234.5
    assert meta["size"] == len(body)
    assert body == b"<xml>\n  body\n</xml>"


def test_cache_key_normalises_param_order_and_ignores_credentials():
    base = cache_key(request(q="x", size="3"))

    assert cache_key(request(size="3", q="x")) == base
    assert cache_key(request(q="x", size="3", api_key="k", email="a@example.org")) == base
    assert cache_key(request(q="x", size="4")) != base
    assert cache_key(request("https://api.example.org/other", q="x", size="3")) != base
    assert len(base) == 64


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(200, json={"a": 1}), True),
        (httpx.Response(200, text="<xml/>"), True),
        (httpx.Response(201, json={"a": 1}), False),
        (httpx.Response(404, json={"a": 1}), False),
        (httpx.Response(200, text=""), False),
        (httpx.Response(200, content=b"{", headers={"Content-Type": "application/json"}), False),
    ],
)
def test_cacheable(response, expected):
    assert cacheable(response) is expected


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [
        ("", 86400),
        ("3600", 3600),
        ("1.5", 1.5),
        ("90m", 5400),
        ("6H", 21600),
        ("2d", 172800),
        ("30 s", 30),
        ("0", 0),
    ],
)
def test_ttl_from_env(monkeypatch, raw, seconds):
    monkeypatch.setenv(_cache.CACHE_TTL_ENV, raw)

    assert ttl_from_env() == seconds


@pytest.mark.parametrize("raw", ["soon", "-5", "1e3", "5w"])
def test_invalid_ttl_falls_back_to_the_default(monkeypatch, caplog, raw):
    monkeypatch.setenv(_cache.CACHE_TTL_ENV, raw)

    with caplog.at_level(logging.WARNING, logger="biomed_mcp._cache"):
        assert ttl_from_env() == _cache.DEFAULT_TTL_SECONDS
    assert _cache.CACHE_TTL_ENV in caplog.text


def test_from_env_expands_home_and_honours_a_zero_ttl(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(_cache.CACHE_DIR_ENV, "~/biomed-cache")
    monkeypatch.setenv(_cache.CACHE_TTL_ENV, "12h")

    cache = ResponseCache.from_env()

    assert cache == ResponseCache(tmp_path / "biomed-cache", ttl=43200)
    monkeypatch.setenv(_cache.CACHE_TTL_ENV, "0")
    assert ResponseCache.from_env() is None
