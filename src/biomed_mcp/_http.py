"""Shared HTTP plumbing: client construction, caching, bounded retries and error mapping.

Every source module funnels its requests through :func:`get`, so timeouts, rate-limit retries,
the optional on-disk response cache (:mod:`biomed_mcp._cache`) and HTTP status handling behave
the same way everywhere and always surface as :class:`~biomed_mcp.errors.BiomedError`
subclasses with model-readable messages. Error messages never echo request URLs, so API keys
passed as query parameters cannot leak into a transcript.
"""

import asyncio
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from biomed_mcp import __version__, _cache
from biomed_mcp.errors import InvalidInputError, NotFoundError, UpstreamError
from biomed_mcp.ratelimit import RateLimiter

USER_AGENT = f"biomed-mcp/{__version__} (+https://github.com/tuigoku1212/biomed-mcp)"

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_RETRIES = 2
BACKOFF_SECONDS = 0.5
MAX_RETRY_AFTER_SECONDS = 10.0
_DETAIL_LIMIT = 300


def new_client(timeout: float) -> httpx.AsyncClient:
    """Create a client with the project User-Agent and a per-source timeout (in seconds)."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=min(timeout, 5.0)),
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    )


async def get(
    client: httpx.AsyncClient,
    url: str,
    *,
    source: str,
    params: Mapping[str, Any] | None = None,
    limiter: RateLimiter | None = None,
    not_found: str | None = None,
    cacheable: Callable[[httpx.Response], bool] | None = None,
) -> httpx.Response:
    """GET ``url`` with retries on 429/5xx; raise a :class:`BiomedError` on failure.

    ``not_found`` is the message used when the server answers 404. When the response cache is
    enabled, a fresh cached copy is returned without touching the network (or the rate limiter),
    and successful responses are stored; ``cacheable`` lets a source veto storing a response
    whose body reports an error despite HTTP 200.
    """
    request = client.build_request("GET", url, params=params)
    cache = _cache.ResponseCache.from_env()
    if cache is not None:
        cached = await asyncio.to_thread(cache.load, request)
        if cached is not None:
            return cached

    attempt = 0
    while True:
        if limiter is not None:
            await limiter.acquire()
        try:
            response = await client.send(request)
        except httpx.TimeoutException as exc:
            raise UpstreamError(
                source,
                f"No response within {client.timeout.read or 0:g} s. The service may be busy; "
                "try again shortly or narrow the request.",
            ) from exc
        except httpx.HTTPError as exc:
            raise UpstreamError(
                source,
                f"Could not reach the service ({type(exc).__name__}). "
                "Check network access and try again.",
            ) from exc

        if response.status_code in RETRY_STATUSES and attempt < MAX_RETRIES:
            await asyncio.sleep(_retry_delay(response, attempt))
            attempt += 1
            continue

        _raise_for_status(response, source, not_found)
        if (
            cache is not None
            and _cache.cacheable(response)
            and (cacheable is None or cacheable(response))
        ):
            await asyncio.to_thread(cache.store, request, response)
        return response


def json_body(response: httpx.Response, source: str) -> Any:
    """Decode a JSON response or raise :class:`UpstreamError`."""
    try:
        return response.json()
    except ValueError as exc:
        raise UpstreamError(
            source,
            "The service returned a response that is not valid JSON; it may be degraded. "
            "Try again later.",
        ) from exc


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    retry_after = response.headers.get("Retry-After", "")
    if retry_after.strip().isdigit():
        return min(float(retry_after), MAX_RETRY_AFTER_SECONDS)
    return BACKOFF_SECONDS * (2**attempt)


def _raise_for_status(response: httpx.Response, source: str, not_found: str | None) -> None:
    status = response.status_code
    if status < 300:
        return
    if status == 404:
        raise NotFoundError(source, not_found or "The requested record was not found.")
    if status in (400, 422):
        detail = _upstream_detail(response)
        reason = f": {detail}" if detail else "."
        raise InvalidInputError(
            source, f"The request was rejected{reason} Check the arguments and try again."
        )
    if status == 429:
        raise UpstreamError(
            source,
            "Rate limit exceeded even after retrying. Wait a few seconds before calling again.",
        )
    if status >= 500:
        raise UpstreamError(
            source,
            f"The service returned HTTP {status}; it may be temporarily unavailable. "
            "Try again later.",
        )
    raise UpstreamError(source, f"Unexpected HTTP {status} response.")


def _upstream_detail(response: httpx.Response) -> str | None:
    """Pull a short, human-readable reason out of an error response, if there is one."""
    try:
        body = response.json()
    except ValueError:
        text = response.text.strip()
        if not text or "<html" in text[:500].lower():
            return None
        return text[:_DETAIL_LIMIT]

    if not isinstance(body, dict):
        return None
    messages = body.get("messages")  # UniProt
    if isinstance(messages, list) and messages:
        return "; ".join(str(m) for m in messages)[:_DETAIL_LIMIT]
    error = body.get("error")  # openFDA: {"error": {"message": ...}}; NCBI: {"error": "..."}
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])[:_DETAIL_LIMIT]
    if isinstance(error, str):
        return error[:_DETAIL_LIMIT]
    message = body.get("message")
    if isinstance(message, str):
        return message[:_DETAIL_LIMIT]
    return None
