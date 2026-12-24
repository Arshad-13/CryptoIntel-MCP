"""Errors whose messages are written for the person or model using a tool."""


class CryptoIntelError(Exception):
    """Base class. The message is safe to show as a tool result."""


class InvalidInput(CryptoIntelError):
    """The request itself is wrong; retrying it unchanged cannot work."""


class ProviderError(CryptoIntelError):
    """An external API failed or could not serve this request."""


class NotListed(ProviderError):
    """The venue works but does not offer this pair or interval."""


class OrderRejected(CryptoIntelError):
    """A paper order failed validation, risk checks or matching."""
