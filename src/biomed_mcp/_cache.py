"""Opt-in on-disk cache for successful GET responses, shared by every data source.

Set ``BIOMED_MCP_CACHE_DIR`` to a directory to enable it; ``BIOMED_MCP_CACHE_TTL`` sets how long
entries stay fresh (seconds, or a number with an ``s``/``m``/``h``/``d`` suffix; default 24 h,
``0`` disables the cache). :func:`biomed_mcp._http.get` consults the cache before sending a
request and stores the response afterwards, so source modules need no changes.

Only plain ``200 OK`` responses that were not redirected and have a non-empty, well-formed body
are stored; errors never are. Entries are keyed by a SHA-256 of the method, URL and sorted query
parameters. Credentials (``api_key``) and contact details (``email``) are left out of the key:
they do not change the response, and nothing derived from them should end up on disk. Each entry
is one file, ``<key>.cache``: a JSON metadata line followed by the raw response body. Files are
written to a temporary name and moved into place with :func:`os.replace`, so readers never see a
partial entry; corrupt, expired or unreadable entries are treated as misses. Nothing is ever
evicted: delete the directory to clear the cache.
"""

import hashlib
import json
import logging
import math
import os
import re
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Self

import httpx

logger = logging.getLogger(__name__)

CACHE_DIR_ENV = "BIOMED_MCP_CACHE_DIR"
CACHE_TTL_ENV = "BIOMED_MCP_CACHE_TTL"
DEFAULT_TTL_SECONDS = 24 * 60 * 60
FORMAT_VERSION = 1

_UNKEYED_PARAMS = frozenset({"api_key", "email"})
# The body is stored decoded, so transport-level headers would no longer be true.
_DROPPED_HEADERS = frozenset(
    {"connection", "content-encoding", "content-length", "set-cookie", "transfer-encoding"}
)
_TTL = re.compile(r"^(\d+(?:\.\d+)?)\s*([smhd]?)$", re.IGNORECASE)
_UNIT_SECONDS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}


@dataclass(frozen=True)
class ResponseCache:
    """A directory of cached responses that stay fresh for ``ttl`` seconds."""

    directory: Path
    ttl: float = DEFAULT_TTL_SECONDS
    clock: Callable[[], float] = field(default=time.time, compare=False)

    @classmethod
    def from_env(cls) -> Self | None:
        """The cache configured by the environment, or ``None`` when caching is off."""
        directory = os.environ.get(CACHE_DIR_ENV, "").strip()
        if not directory:
            return None
        ttl = ttl_from_env()
        if ttl <= 0:
            return None
        return cls(Path(directory).expanduser(), ttl)

    def load(self, request: httpx.Request) -> httpx.Response | None:
        """Return a fresh cached response for ``request``, or ``None`` on a miss."""
        path = self.path_for(request)
        try:
            raw = path.read_bytes()
        except OSError:
            return None
        header, _, body = raw.partition(b"\n")
        try:
            meta = json.loads(header)
            fresh = 0 <= self.clock() - float(meta["created"]) <= self.ttl
            valid = meta["format"] == FORMAT_VERSION and meta["size"] == len(body)
            headers = [(str(k), str(v)) for k, v in meta["headers"]]
        except (ValueError, TypeError, KeyError):
            logger.debug("Ignoring corrupt cache entry %s", path.name)
            return None
        if not (fresh and valid):
            return None
        return httpx.Response(200, headers=headers, content=body, request=request)

    def store(self, request: httpx.Request, response: httpx.Response) -> None:
        """Write ``response`` atomically. Failures are logged, never raised."""
        meta = {
            "format": FORMAT_VERSION,
            "created": self.clock(),
            "size": len(response.content),
            "headers": [
                [k, v]
                for k, v in response.headers.multi_items()
                if k.lower() not in _DROPPED_HEADERS
            ],
        }
        path = self.path_for(request)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".part")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(json.dumps(meta).encode() + b"\n" + response.content)
                os.replace(tmp, path)
            except BaseException:
                with suppress(OSError):
                    os.unlink(tmp)
                raise
        except OSError as exc:
            logger.warning(
                "Could not write to the response cache (%s); continuing without it.", exc
            )

    def path_for(self, request: httpx.Request) -> Path:
        return self.directory / f"{cache_key(request)}.cache"


def cache_key(request: httpx.Request) -> str:
    """SHA-256 of method, URL without query, and the sorted query parameters (minus credentials)."""
    url = request.url
    params = sorted((k, v) for k, v in url.params.multi_items() if k not in _UNKEYED_PARAMS)
    material = json.dumps([request.method, str(url.copy_with(query=None)), params])
    return hashlib.sha256(material.encode()).hexdigest()


def cacheable(response: httpx.Response) -> bool:
    """Only successful, unredirected responses with a non-empty, well-formed body are stored."""
    if response.status_code != 200 or response.history or not response.content.strip():
        return False
    if "json" in response.headers.get("Content-Type", "").lower():
        try:
            json.loads(response.content)
        except ValueError:
            return False
    return True


def ttl_from_env() -> float:
    """Parse ``BIOMED_MCP_CACHE_TTL``: seconds, or a number with an s/m/h/d suffix."""
    raw = os.environ.get(CACHE_TTL_ENV, "").strip()
    if not raw:
        return DEFAULT_TTL_SECONDS
    match = _TTL.match(raw)
    if match:
        seconds = float(match.group(1)) * _UNIT_SECONDS[match.group(2).lower()]
        if math.isfinite(seconds):
            return seconds
    logger.warning(
        "Ignoring invalid %s=%r (expected e.g. '3600', '90m', '24h'); using %d seconds.",
        CACHE_TTL_ENV,
        raw,
        DEFAULT_TTL_SECONDS,
    )
    return DEFAULT_TTL_SECONDS
