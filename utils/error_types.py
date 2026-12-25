"""
error_types.py — Structured API error hierarchy.

Every exception that crosses the API boundary is one of these types.
Callers check the type to decide: retry, pause, abort, or ignore.

Inheritance tree:
    ApiError (base)
    ├── RecoverableError     ← safe to retry with backoff
    │   ├── NetworkError     ← timeout, connection refused, DNS
    │   └── RateLimitError   ← HTTP 429, "too many requests"
    ├── FatalError           ← do NOT retry
    │   ├── AuthError        ← bad key, bad signature, IP blocked
    │   └── InvalidPairError ← bad symbol sent to exchange
    └── DataError            ← response arrived but content is wrong
        ├── ParseError       ← JSON decode failed
        └── ValidationError  ← required fields missing or wrong type
"""


class ApiError(Exception):
    """Base class for all API layer errors."""

    def __init__(
        self,
        message:    str,
        endpoint:   str  = "",
        status_code: int = 0,
        raw:        str  = "",
        retryable:  bool = False,
    ) -> None:
        super().__init__(message)
        self.endpoint    = endpoint
        self.status_code = status_code
        self.raw         = raw          # raw response body (truncated)
        self.retryable   = retryable

    def to_dict(self) -> dict:
        return {
            "type":        type(self).__name__,
            "message":     str(self),
            "endpoint":    self.endpoint,
            "status_code": self.status_code,
            "retryable":   self.retryable,
        }


# ── Recoverable ────────────────────────────────────────────────────────
class RecoverableError(ApiError):
    """Errors that are safe to retry after a delay."""
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("retryable", True)
        super().__init__(*args, **kwargs)


class NetworkError(RecoverableError):
    """Timeout, connection refused, DNS resolution failure."""
    pass


class RateLimitError(RecoverableError):
    """
    HTTP 429 or exchange-specific rate limit response.
    Includes the suggested retry-after duration when provided by the exchange.
    """
    def __init__(self, *args, retry_after: float = 0, **kwargs):
        super().__init__(*args, **kwargs)
        self.retry_after = retry_after   # seconds to wait (0 = use backoff)


# ── Fatal ─────────────────────────────────────────────────────────────
class FatalError(ApiError):
    """Errors that indicate a structural problem. Do NOT retry."""
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("retryable", False)
        super().__init__(*args, **kwargs)


class AuthError(FatalError):
    """Bad API key, bad HMAC signature, IP not whitelisted."""
    pass


class InvalidPairError(FatalError):
    """Exchange rejected the trading pair symbol."""
    pass


# ── Data ──────────────────────────────────────────────────────────────
class DataError(ApiError):
    """HTTP 200 received but content is unusable."""
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("retryable", False)
        super().__init__(*args, **kwargs)


class ParseError(DataError):
    """JSON decoding failed entirely."""
    pass


class ValidationError(DataError):
    """Required fields missing, wrong type, or semantically invalid."""
    pass
