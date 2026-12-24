"""HTTP client factory shared by every tool that calls an external API."""

import ssl
from functools import lru_cache

import httpx
import truststore


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """
    Verify certificates against the operating system's trust store.

    httpx defaults to the certifi bundle, which rejects every request on machines
    where antivirus software or a corporate proxy re-signs HTTPS traffic with a
    root certificate installed only in the system store.
    """
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)


def http_client(**kwargs) -> httpx.AsyncClient:
    """Create an AsyncClient that uses the system trust store."""
    kwargs.setdefault("timeout", 10.0)
    return httpx.AsyncClient(verify=ssl_context(), **kwargs)
