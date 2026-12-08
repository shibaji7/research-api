"""Shared pieces for every research-api service.

- ``provenance(...)``: the block every response carries (package, version, commit, function,
  data source, paper to cite). Same rule as the website: real code, real data, traceable.
- ``store``: Redis when ``REDIS_URL`` is set and reachable, otherwise an in-process dict
  (tests, local runs). Used for the response cache and the rate limiter.
- ``install(app, ...)``: rate limit per client IP, CORS, JSON errors, ``/<service>/health``.
"""

from __future__ import annotations

import json
import math
import os
import time
from importlib import metadata
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# ── storage (Redis or memory) ────────────────────────────────────────────────


class _Memory:
    def __init__(self) -> None:
        self._d: dict[str, tuple[float, str]] = {}

    def get(self, k: str) -> str | None:
        v = self._d.get(k)
        if not v or v[0] < time.time():
            self._d.pop(k, None)
            return None
        return v[1]

    def set(self, k: str, v: str, ttl: int) -> None:
        self._d[k] = (time.time() + ttl, v)

    def incr(self, k: str, ttl: int) -> int:
        cur = self.get(k)
        n = int(cur) + 1 if cur else 1
        exp = self._d[k][0] if cur else time.time() + ttl
        self._d[k] = (exp, str(n))
        return n

    def clear(self) -> None:
        self._d.clear()


class _Redis:
    def __init__(self, url: str) -> None:
        import redis

        self.r = redis.Redis.from_url(url, socket_timeout=1, socket_connect_timeout=1, decode_responses=True)
        self.r.ping()

    def get(self, k: str) -> str | None:
        return self.r.get(k)

    def set(self, k: str, v: str, ttl: int) -> None:
        self.r.set(k, v, ex=ttl)

    def incr(self, k: str, ttl: int) -> int:
        p = self.r.pipeline()
        p.incr(k)
        p.expire(k, ttl, nx=True)
        return int(p.execute()[0])

    def clear(self) -> None:
        self.r.flushdb()


def _make_store():
    url = os.environ.get("REDIS_URL")
    if url:
        try:
            return _Redis(url)
        except Exception as e:  # Redis down: keep serving, without a shared cache
            print(f"[research-api] Redis unavailable ({e}); using in-memory store")
    return _Memory()


store = _make_store()


def cached(key: str, ttl: int, fn: Callable[[], Any]) -> Any:
    """Return the cached JSON value for ``key``, or compute it with ``fn()`` and cache it."""
    hit = store.get(key)
    if hit is not None:
        return json.loads(hit)
    val = fn()
    store.set(key, json.dumps(val, separators=(",", ":")), ttl)
    return val


def clean(x: Any) -> Any:
    """NaN/inf -> None so responses are valid JSON."""
    if isinstance(x, float):
        return None if not math.isfinite(x) else x
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    return x


# ── provenance ───────────────────────────────────────────────────────────────


def provenance(package: str, function: str, data_source: str | None, cite: str, *, repo: str) -> dict:
    try:
        version = metadata.version(package)
    except metadata.PackageNotFoundError:
        version = "unknown"
    return {
        "package": package,
        "version": version,
        "commit": os.environ.get(f"{package.upper()}_COMMIT", "unknown"),
        "repository": repo,
        "function": function,
        "data_source": data_source,
        "cite": cite,
        "service": "research-api " + os.environ.get("GIT_SHA", "dev"),
    }


# ── app wiring ───────────────────────────────────────────────────────────────


def client_ip(request: Request) -> str:
    # Caddy sets X-Forwarded-For; the first address is the client.
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def install(app: FastAPI, service: str, *, per_minute: int | None = None) -> None:
    limit = per_minute or int(os.environ.get("RATE_LIMIT_PER_MIN", "60"))

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # open, read-only API; no cookies or credentials
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
        max_age=3600,
    )

    @app.middleware("http")
    async def rate_limit(request: Request, call_next):
        path = request.url.path
        if path.endswith(("/health", "/docs", "/openapi.json")):
            return await call_next(request)
        window = int(time.time() // 60)
        n = store.incr(f"rl:{service}:{client_ip(request)}:{window}", 70)
        if n > limit:
            return JSONResponse(
                {"error": "rate_limited", "detail": f"Limit is {limit} requests per minute per address. Try again shortly."},
                status_code=429,
                headers={"Retry-After": str(60 - int(time.time()) % 60)},
            )
        resp = await call_next(request)
        resp.headers["X-RateLimit-Limit"] = str(limit)
        resp.headers["X-RateLimit-Remaining"] = str(max(0, limit - n))
        return resp

    @app.exception_handler(UpstreamError)
    async def upstream(_: Request, e: UpstreamError):
        return JSONResponse({"error": e.code, "detail": str(e)}, status_code=e.status)

    @app.get(f"/{service}/health", include_in_schema=False)
    def health():
        return {"status": "ok", "service": service, "store": type(store).__name__.strip("_").lower()}


class UpstreamError(Exception):
    """A data source is unavailable or has no data for the request (-> 404 / 502)."""

    def __init__(self, msg: str, *, status: int = 502, code: str = "upstream_unavailable") -> None:
        super().__init__(msg)
        self.status, self.code = status, code
