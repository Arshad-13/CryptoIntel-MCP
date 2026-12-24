"""One shared HTTP client with certificate handling, pacing, caching and careful retries."""

import asyncio
import json
import ssl
import time
from collections import defaultdict
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import httpx
import truststore

from ..errors import ProviderError
from ..models import utcnow

ATTEMPTS = 3
MAX_BACKOFF = 8.0
CACHE_LIMIT = 512
HEAD_LIMIT = 1_000_000  # bytes
# Minimum seconds between requests to a host. Hosts not listed are not paced.
PACING = {"api.coingecko.com": 1.0, "api.etherscan.io": 5.0, "api.kraken.com": 0.2,
          "api.exchange.coinbase.com": 0.12}  # fmt: skip


class HttpStatusError(ProviderError):
    def __init__(self, host: str, status: int, body: Any):
        super().__init__(f"{host} answered HTTP {status}")
        self.status, self.body = status, body


class Http:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, pacing: Mapping[str, float] = PACING):
        # The system trust store also holds the roots that antivirus software and corporate proxies install
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self._client = httpx.AsyncClient(
            verify=context, transport=transport, timeout=httpx.Timeout(10, connect=5),
            headers={"user-agent": "cryptointel-mcp"}, follow_redirects=False,
        )  # fmt: skip
        self._pacing = pacing
        self._next_slot: dict[str, float] = defaultdict(float)
        self._cache: dict[tuple, tuple[float, datetime, Any]] = {}
        self.backoff = 0.5

    async def close(self) -> None:
        await self._client.aclose()

    async def get_json(
        self, url: str, params: Mapping[str, Any] | None = None, *, ttl: float = 0,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[Any, datetime]:  # fmt: skip
        """Return the decoded body and when it was fetched. `ttl` seconds of caching keeps the original time."""
        key = (url, tuple(sorted((params or {}).items())))
        now = time.monotonic()
        if ttl and (hit := self._cache.get(key)) and hit[0] > now:
            return hit[2], hit[1]

        data = await self._fetch(url, params, headers)
        return data, self._remember(key, ttl, data)

    async def get_json_head(self, url: str, before: str, *, ttl: float = 0) -> dict[str, Any]:
        """
        Return the fields of a JSON object that come before the key `before`, then hang up.

        For APIs that put megabytes of history after the few fields we need.
        """
        key = (url, before)
        if ttl and (hit := self._cache.get(key)) and hit[0] > time.monotonic():
            return hit[2]
        host, marker, head = httpx.URL(url).host, f'"{before}":'.encode(), b""
        try:
            async with self._client.stream("GET", url) as response:
                if not response.is_success:
                    raise HttpStatusError(host, response.status_code, None)
                async for chunk in response.aiter_bytes():
                    head += chunk
                    if marker in head:
                        head = head.partition(marker)[0].rstrip().removesuffix(b",") + b"}"
                        break
                    if len(head) > HEAD_LIMIT:
                        raise ProviderError(f"{host} sent an unexpected format")
        except httpx.TransportError as exc:
            raise ProviderError(f"{host} could not be reached ({type(exc).__name__})") from None
        try:
            data = json.loads(head)
        except ValueError:
            raise ProviderError(f"{host} sent an unexpected format") from None
        self._remember(key, ttl, data)
        return data

    def _remember(self, key: tuple, ttl: float, data: Any) -> datetime:
        now, fetched_at = time.monotonic(), utcnow()
        if ttl:
            if len(self._cache) >= CACHE_LIMIT:
                self._cache = {k: v for k, v in self._cache.items() if v[0] > now}
                while len(self._cache) >= CACHE_LIMIT:
                    self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (now + ttl, fetched_at, data)
        return fetched_at

    async def post_json(self, url: str, body: Mapping[str, Any]) -> None:
        """Send once, without retries: a repeated webhook call would notify twice."""
        try:
            response = await self._client.post(url, json=body)
        except httpx.HTTPError as exc:
            raise ProviderError(f"{httpx.URL(url).host} could not be reached ({type(exc).__name__})") from None
        if not response.is_success:
            raise ProviderError(f"{httpx.URL(url).host} answered HTTP {response.status_code}")

    async def _fetch(self, url: str, params: Mapping[str, Any] | None, headers: Mapping[str, str] | None) -> Any:
        host = httpx.URL(url).host
        error: ProviderError = ProviderError(f"{host} could not be reached")
        for attempt in range(ATTEMPTS):
            await self._pace(host)
            delay = self.backoff * 2**attempt
            try:
                response = await self._client.get(url, params=params, headers=headers)
            except httpx.TransportError as exc:
                error = ProviderError(f"{host} could not be reached ({type(exc).__name__})")
            else:
                if response.is_success:
                    try:
                        return response.json()
                    except ValueError:
                        raise ProviderError(f"{host} returned something other than JSON") from None
                error = HttpStatusError(host, response.status_code, _body(response))
                if response.status_code != 429 and response.status_code < 500:
                    raise error  # a client error will fail the same way again
                if (wait := response.headers.get("retry-after", "")).isdigit():
                    if int(wait) > MAX_BACKOFF:
                        raise ProviderError(f"{host} is rate limiting this client. Try again in {wait} seconds.")
                    delay = max(delay, int(wait))
            if attempt < ATTEMPTS - 1:
                await asyncio.sleep(min(delay, MAX_BACKOFF))
        raise error

    async def _pace(self, host: str) -> None:
        """Reserve the next request slot for a host, then wait for it."""
        if gap := self._pacing.get(host):
            now = time.monotonic()
            slot = max(now, self._next_slot[host])
            self._next_slot[host] = slot + gap
            await asyncio.sleep(slot - now)


def _body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None
