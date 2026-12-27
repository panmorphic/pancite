"""Bounded asynchronous HTTP, per-provider pacing, retries and an in-memory cache."""

import asyncio
import functools
import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx2 as httpx

from . import __version__
from .config import Settings
from .models import ProviderIssue, now

# Published limits: seconds between request starts, and requests in flight at the source. Crossref
# answers 429 to a second simultaneous anonymous request, paces searches apart from single
# records, and raises every limit for callers that give a contact email.
LIMITS = {
    "crossref": (0.2, 1),
    "crossref search": (1.0, 1),
    "crossref polite": (0.1, 3),
    "crossref search polite": (0.34, 3),
    "arxiv": (3.0, 1),
    "dblp": (10.0, 1),
    "semantic_scholar": (1.0, 1),
}


# Seconds a source is left alone after two failures in a row.
REST = 30.0


@functools.cache
def keyed_providers() -> frozenset[str]:
    """Provider IDs whose class declares a credential, required or optional.

    Everything else (including Unpaywall, which takes only an email) sends no key, so a 401/403
    from it is never a key problem. Imported lazily: the providers import this module.
    """
    from .providers import PROVIDER_CLASSES

    return frozenset(p.id for p in PROVIDER_CLASSES if p.credential or p.optional_credential)


class ProviderError(Exception):
    def __init__(self, provider: str, code: str, message: str, retry_after: float | None = None):
        super().__init__(f"{provider}: {message}")
        self.issue = ProviderIssue(
            provider=provider, code=code, message=message, retry_after=retry_after
        )


class HTTP:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self._owned = client is None
        if client is None:
            # httpcore offers ALPN without TLS 1.3 post-handshake auth, a handshake that arXiv's
            # CDN answers with HTTP 406. Python's http.client enables it, and so does this client.
            tls = httpx.create_ssl_context()
            tls.post_handshake_auth = True
            client = httpx.AsyncClient(
                verify=tls,
                timeout=settings.timeout,
                follow_redirects=False,
                headers={
                    "User-Agent": f"PanCite/{__version__} (+https://github.com/panmorphic/pancite)"
                },
                limits=httpx.Limits(
                    max_connections=settings.concurrency, max_keepalive_connections=10
                ),
            )
        self.client = client
        self._semaphore = asyncio.Semaphore(settings.concurrency)
        self._locks: dict[str, asyncio.Lock] = {}
        self._flights: dict[str, asyncio.Semaphore] = {}
        self._failed: dict[str, tuple[int, float]] = {}
        self._next: dict[str, float] = {}
        self._cache: OrderedDict[str, tuple[float, bytes, str]] = OrderedDict()
        self.retrieved_at: dict[str, str] = {}

    def _fail(self, lane: str, error: ProviderError) -> ProviderError:
        """Count a failure. After two in a row the source rests, so that an outage costs a
        bibliography two timeouts and not one per entry."""
        count = self._failed.get(lane, (0, 0.0))[0] + 1
        self._failed[lane] = (count, time.monotonic() + REST if count > 1 else 0.0)
        return error

    async def close(self) -> None:
        if self._owned:
            await self.client.aclose()

    @asynccontextmanager
    async def _paced(self, lane: str, interval: float) -> AsyncIterator[None]:
        async with self._locks.setdefault(lane, asyncio.Lock()):
            delay = self._next.get(lane, 0) - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next[lane] = time.monotonic() + interval
        yield

    @staticmethod
    def _retry_delay(value: str | None, attempt: int) -> float:
        if value:
            try:
                return max(0, float(value))
            except ValueError:
                try:
                    return max(
                        0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
                    )
                except (ValueError, TypeError, OverflowError):
                    pass
        return float(2**attempt)

    async def get(
        self,
        provider: str,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        form: dict[str, str] | None = None,
    ) -> bytes:
        lane = provider
        if provider == "crossref":
            lane += " search" if params and "rows" in params else ""
            lane += " polite" if self.settings.contact_email else ""
        interval, flights = LIMITS.get(lane, (0.1, self.settings.concurrency))
        flight = self._flights.setdefault(provider, asyncio.Semaphore(flights))
        key = hashlib.sha256(
            json.dumps([url, params, headers, form], sort_keys=True).encode()
        ).hexdigest()
        cached = self._cache.get(key)
        if cached and cached[0] > time.monotonic():
            self._cache.move_to_end(key)
            self.retrieved_at[provider] = cached[2]
            return cached[1]
        if cached:
            del self._cache[key]
        if self._failed.get(lane, (0, 0.0))[1] > time.monotonic():
            raise ProviderError(
                provider, "resting", "Not asked: the last requests to this source failed.", REST
            )
        # A 429 means wait your turn, so it gets more patience than a failure.
        patience = max(3, self.settings.retries) if self.settings.retries else 0
        for attempt in range(patience + 1):
            try:
                async with (
                    flight,
                    self._paced(lane, interval),
                    self._semaphore,
                    self.client.stream(
                        "POST" if form else "GET",
                        url,
                        params=params,
                        headers=headers,
                        data=form,
                        timeout=self.settings.timeout,
                    ) as response,
                ):
                    status = response.status_code
                    if status == 429 or 500 <= status < 600:
                        delay = self._retry_delay(response.headers.get("Retry-After"), attempt)
                        # Long provider cooldowns should not occupy an MCP request.
                        tries = patience if status == 429 else self.settings.retries
                        if attempt < tries and delay <= 5:
                            self._next[lane] = max(
                                self._next.get(lane, 0), time.monotonic() + delay
                            )
                            continue
                        raise self._fail(
                            lane,
                            ProviderError(
                                provider,
                                "rate_limited" if status == 429 else "upstream_error",
                                f"Provider returned HTTP {status}; try again later.",
                                delay,
                            ),
                        )
                    if status == 404:
                        raise ProviderError(provider, "not_found", "Record was not found.")
                    if status in {401, 403}:
                        raise ProviderError(
                            provider,
                            "access_denied",
                            f"Provider refused access (HTTP {status}); it needs no API key, so "
                            "this is a block or rate limit on its side or this network."
                            if provider not in keyed_providers()
                            else "Check the API key, quota, and institutional entitlement.",
                        )
                    if status >= 300:
                        raise ProviderError(
                            provider, "http_error", f"Provider returned HTTP {status}."
                        )
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 8_000_000:
                            raise ProviderError(
                                provider,
                                "response_too_large",
                                "Response exceeded 8 MB; reduce the page size.",
                            )
                        chunks.append(chunk)
                    data = b"".join(chunks)
            except httpx.TransportError as exc:
                # A source that was too slow once is too slow twice; retry only broken connections.
                if attempt < self.settings.retries and not isinstance(exc, httpx.ReadTimeout):
                    continue
                raise self._fail(
                    lane,
                    ProviderError(
                        provider,
                        "network_error",
                        "Request timed out or the provider could not be reached.",
                    ),
                ) from None
            self._failed.pop(lane, None)
            observed = now()
            self.retrieved_at[provider] = observed
            if self.settings.cache_size and self.settings.cache_ttl:
                self._cache[key] = (time.monotonic() + self.settings.cache_ttl, data, observed)
                while len(self._cache) > self.settings.cache_size:
                    self._cache.popitem(last=False)
            return data
        raise AssertionError("unreachable")

    async def listing(self, provider: str, url: str, params: dict[str, Any]) -> list[Any]:
        """A JSON answer that is a list of records."""
        try:
            result = json.loads(await self.get(provider, url, params=params))
        except ValueError:
            result = None
        if not isinstance(result, list):
            raise ProviderError(provider, "invalid_response", "Provider returned invalid JSON.")
        return result

    async def json(self, provider: str, url: str, **kwargs: Any) -> dict[str, Any]:
        data = await self.get(provider, url, **kwargs)
        try:
            result = json.loads(data)
            if not isinstance(result, dict):
                raise ValueError
            return result
        except (ValueError, UnicodeDecodeError):
            key = hashlib.sha256(
                json.dumps(
                    [url, *(kwargs.get(k) for k in ("params", "headers", "form"))], sort_keys=True
                ).encode()
            ).hexdigest()
            self._cache.pop(key, None)
            raise ProviderError(
                provider, "invalid_response", "Provider returned invalid JSON."
            ) from None
