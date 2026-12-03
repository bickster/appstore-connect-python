"""
Exception classes for appstore-connect-client.
"""

from typing import Any, Dict, List, Optional


class AppStoreConnectError(Exception):
    """
    Base exception class for App Store Connect API errors.

    For an HTTP error, ``status_code`` is the response status and ``errors`` is
    Apple's ``errors`` list from the response body (empty when there was none).
    """

    def __init__(
        self,
        message: str = "",
        status_code: Optional[int] = None,
        errors: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.errors: List[Dict[str, Any]] = list(errors or [])


class AuthenticationError(AppStoreConnectError):
    """Raised when authentication fails."""

    pass


class RateLimitError(AppStoreConnectError):
    """Raised when rate limits are exceeded."""

    pass


class ValidationError(AppStoreConnectError):
    """Raised when request validation fails."""

    pass


class NotFoundError(AppStoreConnectError):
    """Raised when requested resource is not found."""

    pass


class PermissionError(AppStoreConnectError):
    """Raised when insufficient permissions for operation."""

    pass


class ServerError(AppStoreConnectError):
    """Raised when server returns 5xx error."""

    pass


class ConflictError(AppStoreConnectError):
    """Raised on HTTP 409: the request conflicts with the resource's current state."""

    pass


class BuildProcessingError(AppStoreConnectError):
    """Raised when a build App Store Connect lists has failed, is invalid, or has expired."""

    pass


class BuildWaitTimeout(AppStoreConnectError):
    """Raised when a build is not VALID before the wait's timeout."""

    pass
