"""
Apple App Store Connect API client.

This module provides a comprehensive client for interacting with the
Apple App Store Connect API, supporting both sales reporting and
metadata management operations.
"""

from __future__ import annotations

import jwt
import re
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import time
import random
import requests
from datetime import datetime, timedelta, timezone, date
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union
import gzip
import io
import zlib
from typing import TYPE_CHECKING
from ratelimit import limits, sleep_and_retry
import logging

from .exceptions import (
    AppStoreConnectError,
    AuthenticationError,
    RateLimitError,
    ValidationError,
    NotFoundError,
    PermissionError,
    ConflictError,
    BuildProcessingError,
    BuildWaitTimeout,
)
from .utils import validate_app_id
from ._optional import require_pandas

if TYPE_CHECKING:
    import pandas as pd

logger = logging.getLogger(__name__)

# Indirection so tests can skip the real waits.
_sleep = time.sleep
_monotonic = time.monotonic

# HTTP statuses worth retrying: rate limiting and transient server/gateway errors.
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

# Statuses whose Retry-After header is honoured.
RETRY_AFTER_STATUS_CODES = frozenset({429, 503})

# Transport failures worth retrying. ConnectionError covers a connection reset
# ("Connection aborted.", ConnectionResetError(54, ...)) and ConnectTimeout;
# Timeout covers ReadTimeout; ChunkedEncodingError covers a body cut off mid-read.
RETRYABLE_EXCEPTIONS = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.ChunkedEncodingError,
)

# Default report version per report type.
REPORT_VERSIONS = {
    "SALES": "1_1",
    "SUBSCRIPTION": "1_4",
    "SUBSCRIPTION_EVENT": "1_4",
    "SUBSCRIBER": "1_4",
}


def _parse_retry_after(value: Any) -> Optional[float]:
    """Parse a Retry-After header (delta-seconds or HTTP-date) into seconds."""
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0.0, float(value))
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


# Date, time to the second, optional fraction, optional offset (Z, +HH:MM or +HHMM).
_ISO_TIMESTAMP = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$"
)

# Every links.next is expected on Apple's API host; the bearer token goes with it.
_API_ORIGIN = "https://api.appstoreconnect.apple.com/"

# appStoreState values in which Apple accepts edits to a version's metadata.
EDITABLE_APP_STORE_STATES = frozenset(
    {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED"}
)


# releaseType values of an App Store version.
RELEASE_TYPES = frozenset({"MANUAL", "AFTER_APPROVAL", "SCHEDULED"})

# States a phased release can be moved to with update_phased_release.
PHASED_RELEASE_UPDATE_STATES = frozenset({"ACTIVE", "PAUSED", "COMPLETE"})

# Sort orders GET /apps/{id}/customerReviews accepts (one at a time).
CUSTOMER_REVIEW_SORTS = frozenset({"rating", "-rating", "createdDate", "-createdDate"})


def _parse_ec_private_key(pem: str) -> ec.EllipticCurvePrivateKey:
    """
    An App Store Connect .p8 key (PEM text) as a key object.

    Raises ValidationError without repeating any of the text, since it is a secret.
    """
    try:
        key = serialization.load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ValidationError("private_key is not a PEM private key") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValidationError("private_key must be an EC (ES256) App Store Connect key")
    return key


def _related_id(item: Dict[str, Any], name: str) -> Optional[str]:
    """The id of a to-one relationship, or None when it is empty or absent."""
    ref = ((item.get("relationships") or {}).get(name) or {}).get("data")
    return ref.get("id") if isinstance(ref, dict) else None


def _version_dict(item: Dict[str, Any]) -> Dict[str, Any]:
    """An appStoreVersions resource as the snake_case dict the version methods return."""
    attributes = item.get("attributes") or {}
    return {
        "version_id": item.get("id"),
        "version_string": attributes.get("versionString"),
        "platform": attributes.get("platform"),
        # appVersionState replaces the deprecated appStoreState; older answers lack it.
        "state": attributes.get("appVersionState") or attributes.get("appStoreState"),
        "app_store_state": attributes.get("appStoreState"),
        "release_type": attributes.get("releaseType"),
        "earliest_release_date": attributes.get("earliestReleaseDate"),
        "build_id": _related_id(item, "build"),
    }


def _phased_release_dict(item: Dict[str, Any]) -> Dict[str, Any]:
    """An appStoreVersionPhasedReleases resource as a snake_case dict."""
    attributes = item.get("attributes") or {}
    return {
        "id": item.get("id"),
        "state": attributes.get("phasedReleaseState"),
        "start_date": attributes.get("startDate"),
        "current_day_number": attributes.get("currentDayNumber"),
        "total_pause_duration": attributes.get("totalPauseDuration"),
    }


def _review_submission_dict(item: Dict[str, Any]) -> Dict[str, Any]:
    """A reviewSubmissions resource as a snake_case dict."""
    attributes = item.get("attributes") or {}
    return {
        "id": item.get("id"),
        "state": attributes.get("state"),
        "submitted_date": attributes.get("submittedDate"),
        "platform": attributes.get("platform"),
    }


def _review_response_dict(item: Dict[str, Any]) -> Dict[str, Any]:
    """A customerReviewResponses resource as a snake_case dict."""
    attributes = item.get("attributes") or {}
    return {
        "id": item.get("id"),
        "body": attributes.get("responseBody"),
        "state": attributes.get("state"),
        "last_modified_date": attributes.get("lastModifiedDate"),
        "review_id": _related_id(item, "review"),
    }


def _review_dict(item: Dict[str, Any], included: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    A customerReviews resource as a snake_case dict, with its developer response.

    ``included`` is the answer's ``included`` list; the response is looked up there
    by the review's ``response`` relationship, and is None when there is none.
    """
    attributes = item.get("attributes") or {}
    response_id = _related_id(item, "response")
    response = next(
        (
            _review_response_dict(inc)
            for inc in included
            if inc.get("type") == "customerReviewResponses" and inc.get("id") == response_id
        ),
        None,
    )
    return {
        "id": item.get("id"),
        "rating": attributes.get("rating"),
        "title": attributes.get("title"),
        "body": attributes.get("body"),
        "reviewer_nickname": attributes.get("reviewerNickname"),
        "created_date": attributes.get("createdDate"),
        "territory": attributes.get("territory"),
        "response": response if response_id else None,
    }


def _sortable_timestamp(value: Optional[str]) -> float:
    """
    Seconds since the epoch for an App Store Connect timestamp, for sorting.

    Apple sends ISO 8601 with an offset (``2026-11-10T14:02:11-08:00``), so strings
    from different offsets do not sort by plain comparison. The value is normalised
    first (fractions to six digits, ``Z`` and ``+HHMM`` to ``+HH:MM``), because
    ``datetime.fromisoformat`` before Python 3.11 accepts only that form. A missing or
    unparseable value sorts last (oldest).
    """
    if not value:
        return float("-inf")
    match = _ISO_TIMESTAMP.match(value.strip())
    if not match:
        return float("-inf")
    base, fraction, offset = match.groups()
    if fraction:
        base += "." + fraction[:6].ljust(6, "0")
    if offset == "Z":
        offset = "+00:00"
    elif offset and ":" not in offset:
        offset = f"{offset[:3]}:{offset[3:]}"
    try:
        parsed = datetime.fromisoformat(base + (offset or ""))
    except ValueError:
        return float("-inf")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


# appStoreState values of a version that has been on the App Store.
RELEASED_APP_STORE_STATES = frozenset(
    {
        "READY_FOR_SALE",
        "REPLACED_WITH_NEW_VERSION",
        "REMOVED_FROM_SALE",
        "DEVELOPER_REMOVED_FROM_SALE",
    }
)


def _version_release_date(
    attributes: Dict[str, Any], phased_release: Dict[str, Any]
) -> Tuple[Optional[str], Optional[str]]:
    """
    ``(release_date, source)`` for an App Store version, or ``(None, None)``.

    The phased release start is when the version went out. Without one, a released
    SCHEDULED version's ``earliestReleaseDate`` is the best available (the release
    can be later if approval came after it).
    """
    if phased_release.get("startDate"):
        return phased_release["startDate"], "phased_release"
    if (
        attributes.get("releaseType") == "SCHEDULED"
        and attributes.get("earliestReleaseDate")
        and attributes.get("appStoreState") in RELEASED_APP_STORE_STATES
    ):
        return attributes["earliestReleaseDate"], "scheduled"
    return None, None


class AppStoreConnectAPI:
    """
    Apple App Store Connect API client.

    Provides comprehensive access to sales reporting and metadata management
    functionality through Apple's App Store Connect API.

    Args:
        key_id: Your App Store Connect API key ID
        issuer_id: Your App Store Connect API issuer ID
        private_key_path: Path to your .p8 private key file. Give this or
            ``private_key``, not both.
        vendor_number: Your vendor number. Needed only for sales and financial
            reports; other calls work without it.
        app_ids: Optional list of app IDs to filter reports
        max_retries: How many times a GET is retried after a connection error,
            a timeout, or an HTTP 429/500/502/503/504. ``0`` disables retries.
        backoff_factor: Base of the exponential backoff, in seconds. Retry ``n``
            waits about ``backoff_factor * 2 ** (n - 1)`` seconds, with jitter.
        timeout: Per-request timeout in seconds (connect and read).
        max_retry_wait: Longest single wait, in seconds. A ``Retry-After`` longer
            than this is not waited out: the error is raised at once.
        private_key: The .p8 key's PEM text, keyword only, instead of a file. A CI
            job can pass a key held in a secret without writing it to disk.
    """

    BASE_URL = "https://api.appstoreconnect.apple.com/v1"
    REPORT_URL = "https://api.appstoreconnect.apple.com/v1/salesReports"

    def __init__(
        self,
        key_id: str,
        issuer_id: str,
        private_key_path: Optional[Union[str, Path]] = None,
        vendor_number: Optional[str] = None,
        app_ids: Optional[List[str]] = None,
        max_retries: int = 3,
        backoff_factor: float = 1.0,
        timeout: float = 30.0,
        max_retry_wait: float = 60.0,
        *,
        private_key: Optional[str] = None,
    ):
        """Initialize the App Store Connect API client."""
        self.key_id = key_id
        self.issuer_id = issuer_id
        self.private_key_path: Optional[Path] = Path(private_key_path) if private_key_path else None
        # A PEM given as text is parsed once into a key object, so the text itself is
        # never kept on the client (vars(client) or a debugger would show it).
        self._signing_key: Optional[ec.EllipticCurvePrivateKey] = None
        if private_key and not private_key_path:
            self._signing_key = _parse_ec_private_key(private_key)
        self.vendor_number = vendor_number
        self.app_ids = app_ids or []
        self._token: Optional[str] = None
        self._token_expiry: Optional[int] = None

        if max_retries < 0:
            raise ValidationError("max_retries must be 0 or more")
        if backoff_factor < 0:
            raise ValidationError("backoff_factor must be 0 or more")
        if timeout <= 0:
            raise ValidationError("timeout must be greater than 0")
        if max_retry_wait < 0:
            raise ValidationError("max_retry_wait must be 0 or more")
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor
        self.timeout = timeout
        self.max_retry_wait = max_retry_wait

        # Validate required parameters
        if not all([key_id, issuer_id]):
            raise ValidationError("Missing required authentication parameters")
        if private_key_path and private_key:
            raise ValidationError("Give private_key_path or private_key, not both")
        if not private_key_path and not private_key:
            raise ValidationError(
                "Missing required authentication parameters: give private_key_path or private_key"
            )

        if self.private_key_path is not None and not self.private_key_path.exists():
            raise ValidationError(f"Private key file not found: {private_key_path}")

    def _require_vendor_number(self) -> str:
        """The vendor number, which sales and financial reports need."""
        if not self.vendor_number:
            raise ValidationError(
                "vendor_number is required for sales and financial reports; "
                "pass it to AppStoreConnectAPI"
            )
        return self.vendor_number

    def _load_private_key(self) -> Union[str, ec.EllipticCurvePrivateKey]:
        """The signing key: the parsed ``private_key``, or the key file's PEM text."""
        if self._signing_key is not None:
            return self._signing_key
        assert self.private_key_path is not None  # checked in __init__
        try:
            with open(self.private_key_path, "r") as f:
                return f.read()
        except IOError as e:
            raise AuthenticationError(f"Failed to load private key: {e}")

    def _generate_token(self) -> str:
        """Generate a JWT token for App Store Connect API."""
        current_time = int(datetime.now(timezone.utc).timestamp())

        if self._token and self._token_expiry and current_time < self._token_expiry:
            return self._token

        try:
            private_key = self._load_private_key()
        except Exception as e:
            raise AuthenticationError(f"Failed to load private key: {e}")

        # Token expires in 20 minutes (max allowed by Apple)
        expiry = current_time + 1200

        payload = {
            "iss": self.issuer_id,
            "exp": expiry,
            "aud": "appstoreconnect-v1",
        }

        headers = {"alg": "ES256", "kid": self.key_id, "typ": "JWT"}

        try:
            self._token = jwt.encode(payload, private_key, algorithm="ES256", headers=headers)
        except Exception as e:
            raise AuthenticationError(f"Failed to generate JWT token: {e}")

        self._token_expiry = expiry - 60  # Refresh 1 minute before expiry
        return self._token

    def _get_headers(self) -> Dict[str, str]:
        """Get headers for API requests."""
        import logging

        logger = logging.getLogger(__name__)
        logger.info("_get_headers: Generating token...")
        token = self._generate_token()
        logger.info(f"_get_headers: Token generated, " f"length={len(token) if token else 0}")
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    def _make_request_raw(
        self,
        method: str = "GET",
        url: Optional[str] = None,
        endpoint: Optional[str] = None,
        params: Optional[Dict] = None,
        data: Optional[Dict] = None,
    ) -> requests.Response:
        """
        Make a request to the API, retrying transient failures.

        A GET is retried up to ``self.max_retries`` times after a connection
        error (including a connection reset), a timeout, a body cut off
        mid-read, or an HTTP 429/500/502/503/504. Waits back off exponentially
        with jitter; on 429 and 503 a ``Retry-After`` header sets the wait.
        Other methods, and every other 4xx (401, 403, 404, ...), are never
        retried. Once the retries run out, the same exceptions are raised as
        without retries.
        """
        logger.info("_make_request: Starting request (rate limit check)")

        # Handle both direct URL and endpoint patterns for
        # backward compatibility
        if url is None and endpoint is not None:
            url = f"{self.BASE_URL}{endpoint}"
        elif url is None:
            raise ValidationError("Either url or endpoint must be provided")

        logger.info(f"_make_request: {method} {url}")
        if params:
            logger.info(f"_make_request: params={params}")

        retries_allowed = self.max_retries if method.upper() == "GET" else 0
        attempt = 0
        while True:
            attempt += 1
            headers = self._get_headers()
            try:
                response = requests.request(
                    method=method,
                    url=url,
                    headers=headers,
                    params=params,
                    json=data,
                    timeout=self.timeout,
                )
                logger.info(f"_make_request: Response received - status={response.status_code}")
            except RETRYABLE_EXCEPTIONS as e:
                if attempt <= retries_allowed:
                    wait = self._backoff_delay(attempt)
                    self._log_retry(method, url, attempt, retries_allowed, type(e).__name__, wait)
                    _sleep(wait)
                    continue
                logger.error(
                    f"_make_request: Request failed after {attempt} attempt(s): "
                    f"{type(e).__name__}: {e}"
                )
                raise AppStoreConnectError(f"Request failed: {e}") from e
            except requests.exceptions.RequestException as e:
                logger.error(f"_make_request: Request failed: {e}")
                raise AppStoreConnectError(f"Request failed: {e}") from e

            if response.status_code in RETRYABLE_STATUS_CODES and attempt <= retries_allowed:
                wait_or_none = self._status_retry_delay(response, attempt)
                if wait_or_none is not None:
                    self._log_retry(
                        method,
                        url,
                        attempt,
                        retries_allowed,
                        f"HTTP {response.status_code}",
                        wait_or_none,
                    )
                    _sleep(wait_or_none)
                    continue
            break

        if response.status_code >= 400:
            raise self._error_from_response(response)

        return response

    @staticmethod
    def _error_from_response(response: requests.Response) -> AppStoreConnectError:
        """
        The exception for an HTTP error response, carrying Apple's error detail.

        The message is the long-standing text for the status (so existing matches
        keep working) followed by Apple's first ``detail``. It never includes the
        request's headers or body.
        """
        status = response.status_code
        try:
            body = response.json()
        except Exception:
            body = None
        raw_errors = body.get("errors") if isinstance(body, dict) else None
        errors = (
            [e for e in raw_errors if isinstance(e, dict)] if isinstance(raw_errors, list) else []
        )
        detail = next(
            (e["detail"] for e in errors if isinstance(e.get("detail"), str) and e["detail"]),
            None,
        )

        mapped = {
            401: (AuthenticationError, "Authentication failed - check credentials"),
            403: (PermissionError, "Insufficient permissions for this operation"),
            404: (NotFoundError, "Requested resource not found"),
            429: (RateLimitError, "Rate limit exceeded"),
        }
        if status in mapped:
            cls, base = mapped[status]
            message = f"{base}: {detail}" if detail else base
            return cls(message, status_code=status, errors=errors)

        message = f"API Error {status}: {detail if detail else response.text}"
        logging.error(message)
        cls = ConflictError if status == 409 else AppStoreConnectError
        return cls(message, status_code=status, errors=errors)

    def _backoff_delay(self, attempt: int) -> float:
        """Exponential backoff with jitter for retry number ``attempt`` (1-based)."""
        base = self.backoff_factor * (2 ** (attempt - 1))
        return float(min(self.max_retry_wait, base + random.uniform(0, base / 2)))

    def _status_retry_delay(self, response: requests.Response, attempt: int) -> Optional[float]:
        """
        Seconds to wait before retrying a retryable HTTP status, or None to not retry.

        On 429 and 503 a parseable ``Retry-After`` header sets the wait. If it
        asks for longer than ``max_retry_wait``, the request is not retried.
        """
        if response.status_code in RETRY_AFTER_STATUS_CODES:
            headers = getattr(response, "headers", None)
            raw = headers.get("Retry-After") if headers is not None else None
            retry_after = _parse_retry_after(raw)
            if retry_after is not None:
                if retry_after > self.max_retry_wait:
                    logger.warning(
                        f"_make_request: HTTP {response.status_code} asks to retry after "
                        f"{retry_after:.0f}s, longer than max_retry_wait="
                        f"{self.max_retry_wait:.0f}s; not retrying"
                    )
                    return None
                return retry_after
        return self._backoff_delay(attempt)

    @staticmethod
    def _log_retry(
        method: str, url: str, attempt: int, retries_allowed: int, error: str, wait: float
    ) -> None:
        logger.warning(
            f"_make_request: {method} {url} failed with {error}; "
            f"retry {attempt} of {retries_allowed} in {wait:.1f}s"
        )

    @sleep_and_retry
    @limits(calls=3500, period=3600)  # Apple's rate limit
    def _make_request(self, *args: Any, **kwargs: Any) -> requests.Response:
        """Rate-limited wrapper for _make_request_raw."""
        return self._make_request_raw(*args, **kwargs)

    # ===== SALES REPORTING METHODS =====

    @staticmethod
    def _format_report_date(report_date: date, frequency: str) -> str:
        """Format a report date the way Apple expects for the given frequency."""
        if frequency == "DAILY":
            date_str = report_date.strftime("%Y-%m-%d")
        elif frequency == "WEEKLY":
            # For weekly reports, Apple expects the date of the Sunday that starts the week
            days_since_sunday = report_date.weekday() + 1 if report_date.weekday() != 6 else 0
            sunday = report_date - timedelta(days=days_since_sunday)
            date_str = sunday.strftime("%Y-%m-%d")
        elif frequency == "MONTHLY":
            date_str = report_date.strftime("%Y-%m")
        elif frequency == "YEARLY":
            date_str = report_date.strftime("%Y")
        else:
            date_str = report_date.strftime("%Y-%m-%d")
        return date_str

    def _request_sales_report(
        self,
        report_date: Union[datetime, date],
        report_type: str,
        report_subtype: str,
        frequency: str,
        version: Optional[str],
    ) -> requests.Response:
        """Request a salesReports file and return the raw response."""
        vendor_number = self._require_vendor_number()
        report_day = report_date.date() if hasattr(report_date, "date") else report_date
        params = {
            "filter[frequency]": frequency,
            "filter[reportDate]": self._format_report_date(report_day, frequency),
            "filter[reportSubType]": report_subtype,
            "filter[reportType]": report_type,
            "filter[vendorNumber]": vendor_number,
            "filter[version]": version or REPORT_VERSIONS.get(report_type, "1_1"),
        }
        return self._make_request(url=self.REPORT_URL, params=params)  # type: ignore[no-any-return]

    def get_report_bytes(
        self,
        report_date: Union[datetime, date],
        report_type: str = "SALES",
        report_subtype: str = "SUMMARY",
        frequency: str = "DAILY",
        version: Optional[str] = None,
    ) -> bytes:
        """
        Fetch a sales report as raw, decompressed bytes.

        Use this when you want to parse the report yourself: nothing is
        filtered, no column types are guessed, and every failure raises.

        Args:
            report_date: Date for the report
            report_type: SALES, SUBSCRIPTION, SUBSCRIPTION_EVENT, or SUBSCRIBER
            report_subtype: SUMMARY or DETAILED
            frequency: DAILY, WEEKLY, MONTHLY, or YEARLY
            version: Report version (e.g. "1_1" for SALES, "1_4" for
                SUBSCRIPTION / SUBSCRIPTION_EVENT). Defaults to the version
                for ``report_type``.

        Returns:
            The gunzipped report: tab-separated text with a header row.

        Raises:
            NotFoundError: The report does not exist (e.g. not generated yet).
            AuthenticationError, PermissionError, RateLimitError: As for any request.
            AppStoreConnectError: Any other non-200 response, a transport
                failure after retries, or a body that is not valid gzip.
        """
        response = self._request_sales_report(
            report_date, report_type, report_subtype, frequency, version
        )
        if response.status_code != 200:
            raise AppStoreConnectError(
                f"Unexpected status {response.status_code} for {report_type} report"
            )
        try:
            return gzip.decompress(response.content)
        except (OSError, EOFError, zlib.error) as e:
            raise AppStoreConnectError(f"Failed to decompress report data: {e}") from e

    def get_sales_report(
        self,
        report_date: Union[datetime, date],
        report_type: str = "SALES",
        report_subtype: str = "SUMMARY",
        frequency: str = "DAILY",
        *,
        dtype: Any = None,
        apply_app_filter: bool = True,
        version: Optional[str] = None,
    ) -> pd.DataFrame:
        """
        Fetch sales report for a specific date.

        Args:
            report_date: Date for the report
            report_type: SALES, SUBSCRIPTION, SUBSCRIPTION_EVENT, or SUBSCRIBER
            report_subtype: SUMMARY or DETAILED
            frequency: DAILY, WEEKLY, MONTHLY, or YEARLY
            dtype: Passed to ``pandas.read_csv``. ``dtype=str`` keeps every
                column as text, so money like ``"0.70"`` and dates are not
                turned into floats. Default: pandas infers the types.
            apply_app_filter: When True (default) and the client was built with
                ``app_ids``, keep only rows for those apps. Pass False for every row.
            version: Report version; defaults to the version for ``report_type``.

        Returns:
            DataFrame containing the report data. A non-200 response that is not
            an error status returns an empty DataFrame; use ``get_report_bytes``
            if you want that to raise.

        Note:
            Apple expects dates in YYYY-MM-DD format in UTC.
            Reports are generated based on Pacific Time but accessed via UTC dates.
        """
        require_pandas()
        import pandas as pd

        if hasattr(report_date, "date"):
            report_date = report_date.date()

        response = self._request_sales_report(
            report_date, report_type, report_subtype, frequency, version
        )

        if response.status_code != 200:
            return pd.DataFrame()

        # Apple returns gzipped TSV data
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(response.content)) as gz:
                df = pd.read_csv(  # type: ignore[call-overload]
                    gz,
                    sep="\t",
                    engine="python",
                    dtype=dtype,
                    keep_default_na=False,
                    na_values=[""],
                )
        except Exception as e:
            raise AppStoreConnectError(f"Failed to parse report data: {e}")

        # Add report_date column if not present
        if "report_date" not in df.columns:
            df["report_date"] = report_date

        # Filter by app IDs if specified
        if apply_app_filter and self.app_ids and not df.empty:
            if report_type == "SALES":
                if "Apple Identifier" in df.columns:
                    df = df[df["Apple Identifier"].astype(str).isin(self.app_ids)]
            else:  # SUBSCRIPTION, SUBSCRIPTION_EVENT, SUBSCRIBER reports
                if "App Apple ID" in df.columns:
                    df = df[df["App Apple ID"].astype(str).isin(self.app_ids)]

        return df  # type: ignore[no-any-return]

    def get_financial_report(self, year: int, month: int, region: str = "ZZ") -> pd.DataFrame:
        """
        Fetch financial report for a specific month.

        Args:
            year: Year of the report
            month: Month of the report (1-12)
            region: Region code (ZZ for all regions)

        Returns:
            DataFrame containing financial data
        """
        require_pandas()
        import pandas as pd

        params = {
            "filter[regionCode]": region,
            "filter[reportDate]": f"{year}-{month:02d}",
            "filter[reportType]": "FINANCIAL",
            "filter[vendorNumber]": self._require_vendor_number(),
        }

        response = self._make_request(url=self.REPORT_URL, params=params)

        if response.status_code != 200:
            return pd.DataFrame()

        try:
            with gzip.GzipFile(fileobj=io.BytesIO(response.content)) as gz:
                df = pd.read_csv(  # type: ignore[call-overload]
                    gz, sep="\t", engine="python", keep_default_na=False, na_values=[""]
                )
            return df  # type: ignore[no-any-return]
        except Exception as e:
            raise AppStoreConnectError(f"Failed to parse financial report: {e}")

    def get_subscription_report(self, report_date: Union[datetime, date]) -> pd.DataFrame:
        """Fetch subscription report for a specific date."""
        return self.get_sales_report(
            report_date=report_date,
            report_type="SUBSCRIPTION",
            report_subtype="SUMMARY",
            frequency="DAILY",
        )

    def get_subscription_event_report(self, report_date: Union[datetime, date]) -> pd.DataFrame:
        """Fetch subscription event report for a specific date."""
        return self.get_sales_report(
            report_date=report_date,
            report_type="SUBSCRIPTION_EVENT",
            report_subtype="SUMMARY",
            frequency="DAILY",
        )

    @staticmethod
    def _is_not_found(exc: Exception) -> bool:
        """True when an error represents an HTTP 404 (no report for that period)."""
        return isinstance(exc, NotFoundError) or "404" in str(exc)

    def fetch_multiple_days(
        self,
        days: int = 30,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        strict: bool = False,
    ) -> Dict[str, List[pd.DataFrame]]:
        """
        Fetch reports for multiple days using optimized frequency selection.

        Args:
            days: Number of days to fetch (counting backwards from today)
            start_date: Optional start date (overrides days if both dates provided)
            end_date: Optional end date (overrides days if both dates provided)
            strict: When True, re-raise non-404 errors (after retries are exhausted)
                instead of logging a warning and returning partial results.

        Returns:
            Dictionary with report types as keys and lists of DataFrames as values
        """
        if start_date and end_date:
            if strict:
                return self._fetch_date_range(start_date, end_date, strict=True)
            return self._fetch_date_range(start_date, end_date)
        if strict:
            return self._fetch_multiple_days_optimized(days, strict=True)
        return self._fetch_multiple_days_optimized(days)

    def _fetch_date_range(
        self,
        start_date: date,
        end_date: date,
        strict: bool = False,
    ) -> Dict[str, List[pd.DataFrame]]:
        """Fetch reports for a specific date range."""
        results: Dict[str, List[pd.DataFrame]] = {
            "sales": [],
            "subscriptions": [],
            "subscription_events": [],
        }

        current_date = start_date
        while current_date <= end_date:
            for report_type in ["SALES", "SUBSCRIPTION", "SUBSCRIPTION_EVENT"]:
                try:
                    df = self.get_sales_report(current_date, report_type, "SUMMARY", "DAILY")
                    if df is not None and not df.empty:
                        key = {
                            "SALES": "sales",
                            "SUBSCRIPTION": "subscriptions",
                            "SUBSCRIPTION_EVENT": "subscription_events",
                        }[report_type]
                        results[key].append(df)
                except Exception as e:
                    if not self._is_not_found(e):
                        if strict:
                            raise
                        logging.warning(f"Error fetching {report_type} for {current_date}: {e}")

            current_date += timedelta(days=1)

        return results

    def _fetch_multiple_days_optimized(
        self,
        days: int = 30,
        strict: bool = False,
    ) -> Dict[str, List[pd.DataFrame]]:
        """Fetch reports using smart frequency selection to minimize API calls."""
        results: Dict[str, List[pd.DataFrame]] = {
            "sales": [],
            "subscriptions": [],
            "subscription_events": [],
        }

        # Apple reports are available the next day at 5 AM Pacific Time
        utc_now = datetime.now(timezone.utc)
        pacific_offset = timedelta(hours=8)
        pacific_now = utc_now - pacific_offset

        end_date = pacific_now.date() - timedelta(days=1)
        start_date = end_date - timedelta(days=days - 1)

        # Use daily reports for the last 7 days
        daily_end = end_date
        daily_start = max(start_date, end_date - timedelta(days=6))

        if daily_start <= daily_end:
            current_date = daily_start
            while current_date <= daily_end:
                try:
                    for report_type, result_key in [
                        ("SALES", "sales"),
                        ("SUBSCRIPTION", "subscriptions"),
                        ("SUBSCRIPTION_EVENT", "subscription_events"),
                    ]:
                        try:
                            df = self.get_sales_report(
                                current_date, report_type=report_type, frequency="DAILY"
                            )
                        except NotFoundError:
                            continue
                        if not df.empty:
                            df["report_date"] = current_date
                            df["frequency"] = "DAILY"
                            results[result_key].append(df)
                except Exception as e:
                    if not self._is_not_found(e):
                        if strict:
                            raise
                        logging.warning(f"Error fetching daily data for {current_date}: {e}")

                current_date += timedelta(days=1)

        # Use weekly reports for older data if applicable
        if days > 7:
            weekly_end = daily_start - timedelta(days=1)
            weekly_start = max(start_date, end_date - timedelta(days=30))

            if weekly_start <= weekly_end:
                current_sunday = weekly_start - timedelta(days=(weekly_start.weekday() + 1) % 7)

                while current_sunday <= weekly_end:
                    try:
                        for report_type, result_key in [
                            ("SALES", "sales"),
                            ("SUBSCRIPTION", "subscriptions"),
                            ("SUBSCRIPTION_EVENT", "subscription_events"),
                        ]:
                            try:
                                df = self.get_sales_report(
                                    current_sunday,
                                    report_type=report_type,
                                    frequency="WEEKLY",
                                )
                            except NotFoundError:
                                continue
                            if not df.empty:
                                df["report_date"] = current_sunday
                                df["frequency"] = "WEEKLY"
                                results[result_key].append(df)
                    except Exception as e:
                        if not self._is_not_found(e):
                            if strict:
                                raise
                            logging.warning(
                                f"Error fetching weekly data for week of {current_sunday}: {e}"
                            )

                    current_sunday += timedelta(days=7)

        return results

    # ===== APP METADATA MANAGEMENT METHODS =====

    def get_apps(self) -> Optional[Dict]:
        """Get all apps for the account."""
        try:
            response = self._make_request(method="GET", endpoint="/apps")
            if response.status_code == 200:
                return response.json()  # type: ignore[no-any-return]
        except PermissionError:
            # API key doesn't have metadata permissions
            return None
        return None

    def get_app_info(self, app_id: str) -> Optional[Dict]:
        """Get information about a specific app."""
        import logging

        logger = logging.getLogger(__name__)
        logger.info(f"get_app_info: Making request for app_id={app_id}")
        response = self._make_request(method="GET", endpoint=f"/apps/{app_id}")
        logger.info(f"get_app_info: Response status={response.status_code}")
        if response.status_code == 200:
            return response.json()  # type: ignore[no-any-return]
        return None

    def get_app_infos(self, app_id: str) -> Optional[Dict]:
        """Get app info objects for an app (contains localization references)."""
        response = self._make_request(method="GET", endpoint=f"/apps/{app_id}/appInfos")
        if response.status_code == 200:
            return response.json()  # type: ignore[no-any-return]
        return None

    def get_app_info_localizations(self, app_info_id: str) -> Optional[Dict]:
        """Get app info localizations (name, subtitle, etc.)."""
        response = self._make_request(
            method="GET", endpoint=f"/appInfos/{app_info_id}/appInfoLocalizations"
        )
        if response.status_code == 200:
            return response.json()  # type: ignore[no-any-return]
        return None

    def update_app_info_localization(self, localization_id: str, data: Dict) -> bool:
        """Update app info localization (name, subtitle, privacy policy, etc.)."""
        update_data = {
            "data": {
                "type": "appInfoLocalizations",
                "id": localization_id,
                "attributes": data,
            }
        }
        response = self._make_request(
            method="PATCH",
            endpoint=f"/appInfoLocalizations/{localization_id}",
            data=update_data,
        )
        return response.status_code == 200  # type: ignore[no-any-return]

    # App Store Version Methods

    def create_app_store_version(
        self,
        app_id: str,
        version_string: str,
        platform: str = "IOS",
        *,
        release_type: Optional[str] = None,
    ) -> Optional[Dict]:
        """
        Create a new App Store version.

        ``release_type`` (``MANUAL``, ``AFTER_APPROVAL`` or ``SCHEDULED``) is set in the
        same request when given. Returns Apple's response body on 201, else ``None``.
        """
        attributes: Dict[str, Any] = {"platform": platform, "versionString": version_string}
        if release_type is not None:
            if release_type not in RELEASE_TYPES:
                raise ValidationError(
                    f"release_type must be one of {sorted(RELEASE_TYPES)}, got {release_type!r}"
                )
            attributes["releaseType"] = release_type
        data = {
            "data": {
                "type": "appStoreVersions",
                "attributes": attributes,
                "relationships": {"app": {"data": {"type": "apps", "id": app_id}}},
            }
        }
        response = self._make_request(method="POST", endpoint="/appStoreVersions", data=data)
        if response.status_code == 201:
            return response.json()  # type: ignore[no-any-return]
        return None

    def find_app_store_version(
        self, app_id: str, version_string: str, platform: str = "IOS"
    ) -> Optional[Dict[str, Any]]:
        """
        The App Store version with exactly this version string and platform, or None.

        Reads ``GET /apps/{app_id}/appStoreVersions`` filtered by ``versionString`` and
        ``platform``, all pages, and matches both again on this side in case the
        filter matches more than asked.

        Returns:
            ``{"version_id", "version_string", "platform", "state", "app_store_state",
            "release_type", "earliest_release_date", "build_id"}``. ``state`` is
            Apple's ``appVersionState``, or ``appStoreState`` when only that is sent.

        Raises:
            ValidationError: The app ID is not a valid Apple ID.
            PermissionError, NotFoundError, AppStoreConnectError: As the request fails.
        """
        app_id = validate_app_id(app_id)
        result = self._get_all_pages(
            f"/apps/{app_id}/appStoreVersions",
            params={
                "filter[versionString]": version_string,
                "filter[platform]": platform,
                "include": "build",
                "limit": 200,
            },
        )
        for item in result["data"]:
            found = _version_dict(item)
            if found["version_string"] == version_string and found["platform"] == platform:
                return found
        return None

    def get_app_store_version(self, version_id: str) -> Dict[str, Any]:
        """
        One App Store version, from ``GET /appStoreVersions/{version_id}?include=build``.

        Returns the same dict as ``find_app_store_version``.
        """
        response = self._make_request(
            method="GET",
            endpoint=f"/appStoreVersions/{version_id}",
            params={"include": "build"},
        )
        return _version_dict(response.json()["data"])

    def get_review_submissions(
        self, app_id: str, platform: Optional[str] = None, state: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """
        List an app's review submissions from ``GET /v1/apps/{app_id}/reviewSubmissions``.

        Fetches every page, with optional Apple ``filter[platform]`` and ``filter[state]``
        values. Returns dicts with ``id``, ``state``, ``submitted_date`` and ``platform``,
        sorted by submission date newest first. Missing values are None and undated
        submissions sort last. Apple supplies the submission state and submitted date,
        but no approval or review completion date on the submission.
        """
        app_id = validate_app_id(app_id)
        params: Dict[str, Any] = {"limit": 200}
        if platform is not None:
            params["filter[platform]"] = platform
        if state is not None:
            params["filter[state]"] = state
        result = self._get_all_pages(f"/apps/{app_id}/reviewSubmissions", params=params)
        submissions = [_review_submission_dict(item) for item in result["data"]]
        return sorted(
            submissions, key=lambda item: _sortable_timestamp(item["submitted_date"]), reverse=True
        )

    def get_app_store_version_review_submission(self, version_id: str) -> Optional[Dict[str, Any]]:
        """
        Return the latest review submission Apple lists for an App Store version.

        Reads ``GET /v1/appStoreVersions/{version_id}?include=app`` to find the app,
        ``GET /v1/apps/{app_id}/reviewSubmissions`` for the submissions, and
        ``GET /v1/reviewSubmissions/{id}/items`` to match the item's ``appStoreVersion``.
        Returns the same fields as ``get_review_submissions`` plus ``item_state``, the
        version item's review state. Returns None if no submitted match is available
        in Apple's listing of recent and current submissions.

        Apple supplies the submitted date and item state, but no approval or review
        completion date on the submission, item, or version. Webhook state changes
        have timestamps in their event payloads.
        """
        response = self._make_request(
            method="GET",
            endpoint=f"/appStoreVersions/{version_id}",
            params={"include": "app"},
        )
        app_id = _related_id(response.json()["data"], "app")
        if app_id is None:
            raise AppStoreConnectError("App Store version response is missing its app relationship")

        for submission in self.get_review_submissions(app_id):
            if submission["state"] == "READY_FOR_REVIEW" and submission["submitted_date"] is None:
                continue
            items = self._get_all_pages(
                f"/reviewSubmissions/{submission['id']}/items",
                params={"include": "appStoreVersion", "limit": 200},
            )
            for item in items["data"]:
                if _related_id(item, "appStoreVersion") == version_id:
                    return {**submission, "item_state": (item.get("attributes") or {}).get("state")}
        return None

    def set_release_type(
        self,
        version_id: str,
        release_type: str,
        earliest_release_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Set how a version is released once approved, with ``PATCH /appStoreVersions/{id}``.

        Args:
            version_id: The App Store version's id.
            release_type: ``MANUAL`` (release by hand), ``AFTER_APPROVAL`` or
                ``SCHEDULED``.
            earliest_release_date: ISO 8601 date and time; required for
                ``SCHEDULED`` and refused for the others.

        Returns:
            The updated version, as ``find_app_store_version`` returns it.

        Raises:
            ValidationError: Unknown release type, or the date rule above (no request
                is sent).
        """
        if release_type not in RELEASE_TYPES:
            raise ValidationError(
                f"release_type must be one of {sorted(RELEASE_TYPES)}, got {release_type!r}"
            )
        attributes: Dict[str, Any] = {"releaseType": release_type}
        if release_type == "SCHEDULED":
            if not earliest_release_date:
                raise ValidationError("SCHEDULED needs earliest_release_date")
            attributes["earliestReleaseDate"] = earliest_release_date
        elif earliest_release_date is not None:
            raise ValidationError("earliest_release_date is only for SCHEDULED")
        else:
            # Clear any date left from an earlier SCHEDULED setting.
            attributes["earliestReleaseDate"] = None
        response = self._make_request(
            method="PATCH",
            endpoint=f"/appStoreVersions/{version_id}",
            data={"data": {"type": "appStoreVersions", "id": version_id, "attributes": attributes}},
        )
        return _version_dict(response.json()["data"])

    # Phased Release Methods

    def get_phased_release(self, version_id: str) -> Optional[Dict[str, Any]]:
        """
        A version's phased release, or None when it has none.

        Reads ``GET /appStoreVersions/{version_id}/appStoreVersionPhasedRelease``.
        Apple answers ``data: null`` (or 404) when there is none. A 404 can also mean
        the version id doesn't exist, so check the id first (for example with
        ``get_app_store_version``) when it comes from outside.

        Returns:
            ``{"id", "state", "start_date", "current_day_number",
            "total_pause_duration"}``; ``state`` is INACTIVE, ACTIVE, PAUSED or COMPLETE.
        """
        try:
            response = self._make_request(
                method="GET",
                endpoint=f"/appStoreVersions/{version_id}/appStoreVersionPhasedRelease",
            )
        except NotFoundError:
            return None
        item = (response.json() or {}).get("data")
        return _phased_release_dict(item) if item else None

    def create_phased_release(self, version_id: str) -> Dict[str, Any]:
        """
        Give a version a phased release, with ``POST /appStoreVersionPhasedReleases``.

        Always created INACTIVE: the rollout starts when the version is released.
        Returns the phased release as ``get_phased_release`` does.
        """
        data = {
            "data": {
                "type": "appStoreVersionPhasedReleases",
                "attributes": {"phasedReleaseState": "INACTIVE"},
                "relationships": {
                    "appStoreVersion": {"data": {"type": "appStoreVersions", "id": version_id}}
                },
            }
        }
        response = self._make_request(
            method="POST", endpoint="/appStoreVersionPhasedReleases", data=data
        )
        return _phased_release_dict(response.json()["data"])

    def update_phased_release(self, phased_release_id: str, state: str) -> Dict[str, Any]:
        """
        Start, pause, resume or complete a rollout, with
        ``PATCH /appStoreVersionPhasedReleases/{id}``.

        ``state`` is ACTIVE (start or resume), PAUSED, or COMPLETE (release to
        everyone now). Raises ValidationError for any other state, without a request.
        """
        if state not in PHASED_RELEASE_UPDATE_STATES:
            raise ValidationError(
                f"state must be one of {sorted(PHASED_RELEASE_UPDATE_STATES)}, got {state!r}"
            )
        response = self._make_request(
            method="PATCH",
            endpoint=f"/appStoreVersionPhasedReleases/{phased_release_id}",
            data={
                "data": {
                    "type": "appStoreVersionPhasedReleases",
                    "id": phased_release_id,
                    "attributes": {"phasedReleaseState": state},
                }
            },
        )
        return _phased_release_dict(response.json()["data"])

    def delete_phased_release(self, phased_release_id: str) -> None:
        """
        Remove a phased release, with ``DELETE /appStoreVersionPhasedReleases/{id}``.

        Apple allows this only before the rollout starts.
        """
        self._make_request(
            method="DELETE", endpoint=f"/appStoreVersionPhasedReleases/{phased_release_id}"
        )

    def get_app_store_versions(self, app_id: str) -> Optional[Dict]:
        """
        Get every App Store version of an app, newest first.

        Reads ``GET /apps/{app_id}/appStoreVersions``, all pages, and sorts by
        ``createdDate`` so ``data[0]`` is the newest version. Apple does not allow
        listing ``/appStoreVersions`` itself (it answers 403 "does not allow
        'GET_COLLECTION'"), which is what this method called in 1.1.0 and earlier.

        Returns ``{"data": [...], "included": [...]}`` across all pages, or ``None``
        when the first page is not a 200.
        """
        import logging

        logger = logging.getLogger(__name__)

        params: Dict[str, Any] = {"include": "appStoreVersionLocalizations", "limit": 200}
        logger.info(f"get_app_store_versions: Getting versions for app_id={app_id}")
        logger.info(f"get_app_store_versions: Request params={params}")

        try:
            logger.info("get_app_store_versions: About to call _make_request")
            response = self._make_request(
                method="GET", endpoint=f"/apps/{app_id}/appStoreVersions", params=params
            )
            logger.info(
                f"get_app_store_versions: Received response " f"status={response.status_code}"
            )
        except PermissionError as e:
            logger.error(f"get_app_store_versions: PermissionError: {e}")
            raise  # Re-raise to be caught by caller
        except Exception as e:
            logger.error(
                f"get_app_store_versions: Exception during request: " f"{type(e).__name__}: {e}"
            )
            raise

        if response.status_code != 200:
            return None
        result = self._follow_pages(response)
        result["data"].sort(
            key=lambda v: _sortable_timestamp((v.get("attributes") or {}).get("createdDate")),
            reverse=True,
        )
        return result

    def get_app_store_version_localizations(self, version_id: str) -> Optional[Dict]:
        """Get localizations for an App Store version."""
        response = self._make_request(
            method="GET",
            endpoint=f"/appStoreVersions/{version_id}/appStoreVersionLocalizations",
        )
        if response.status_code == 200:
            return response.json()  # type: ignore[no-any-return]
        return None

    # Build Methods

    def _get_all_pages(
        self, endpoint: str, params: Optional[Dict[str, Any]] = None
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        GET a collection and follow ``links.next`` until the last page.

        Returns ``{"data": [...], "included": [...]}`` across every page. Any
        non-2xx raises, as ``_make_request`` does.
        """
        response = self._make_request(method="GET", endpoint=endpoint, params=params)
        return self._follow_pages(response)

    def _follow_pages(
        self, response: requests.Response, max_items: Optional[int] = None
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        Collect ``data`` and ``included`` from ``response`` and every ``links.next`` page.

        With ``max_items``, stops following pages once that many ``data`` items are
        collected and trims ``data`` to that many (``included`` is kept whole).

        Raises ``AppStoreConnectError`` if a next link leaves Apple's API host (the
        bearer token would go with it) or repeats one already followed (it would
        never end).
        """
        data: List[Dict[str, Any]] = []
        included: List[Dict[str, Any]] = []
        followed = set()
        while True:
            body = response.json()
            data.extend(body.get("data") or [])
            included.extend(body.get("included") or [])
            if max_items is not None and len(data) >= max_items:
                return {"data": data[:max_items], "included": included}
            next_url = (body.get("links") or {}).get("next")
            if not next_url:
                return {"data": data, "included": included}
            if not str(next_url).startswith(_API_ORIGIN):
                raise AppStoreConnectError(
                    f"Refusing a next page outside {_API_ORIGIN}: {next_url}"
                )
            if next_url in followed:
                raise AppStoreConnectError(f"App Store Connect repeated a next page: {next_url}")
            followed.add(next_url)
            # The next link carries every query parameter, the cursor included.
            response = self._make_request(method="GET", url=next_url)

    def get_builds(self, app_id: str) -> List[Dict[str, Any]]:
        """
        Every build uploaded for an app, newest upload first.

        Reads ``GET /apps/{app_id}/builds``, all pages. This endpoint is open to
        API keys that cannot read ``/builds`` itself, but it takes no ``include``
        or ``sort``: it cannot say which marketing version (``1.3.3``) a build
        belongs to. For the build behind each App Store version, use
        ``get_app_store_version_builds``.

        Args:
            app_id: The app's Apple ID (e.g. ``"6760951765"``).

        Returns:
            One dict per build::

                {
                    "id": "87be834a-...",
                    "build_number": "10",        # CFBundleVersion
                    "uploaded_date": "2026-11-10T14:02:11-08:00",
                    "processing_state": "VALID", # PROCESSING, FAILED, INVALID, VALID
                    "expired": False,
                    "expiration_date": "2027-02-08T14:02:11-08:00",
                    "min_os_version": "17.0",
                }

        Raises:
            PermissionError: The API key cannot read this app's builds.
            NotFoundError: No app with this ID.
            AppStoreConnectError: Any other failure.
        """
        app_id = validate_app_id(app_id)
        result = self._get_all_pages(
            f"/apps/{app_id}/builds",
            params={
                "limit": 200,
                "fields[builds]": (
                    "version,uploadedDate,processingState,expired,expirationDate,minOsVersion"
                ),
            },
        )
        builds = [
            {
                "id": item.get("id"),
                "build_number": attributes.get("version"),
                "uploaded_date": attributes.get("uploadedDate"),
                "processing_state": attributes.get("processingState"),
                "expired": attributes.get("expired"),
                "expiration_date": attributes.get("expirationDate"),
                "min_os_version": attributes.get("minOsVersion"),
            }
            for item in result["data"]
            for attributes in [item.get("attributes") or {}]
        ]
        builds.sort(key=lambda b: _sortable_timestamp(b["uploaded_date"]), reverse=True)
        return builds

    def get_app_store_version_builds(self, app_id: str) -> List[Dict[str, Any]]:
        """
        Each App Store version of an app, its build and its release date, newest first.

        Reads ``GET /apps/{app_id}/appStoreVersions?include=build,
        appStoreVersionPhasedRelease``, all pages. The build is the one that shipped
        (or will ship) under each version string, e.g. ``1.3.3`` -> build ``10``.

        Release date: Apple's API has no "released on" field for a version, so
        ``release_date`` is taken from the first of these that exists, and
        ``release_date_source`` says which:

        - ``"phased_release"``: the phased release's ``startDate``, when the version
          went out. This matches the App Store's own release date.
        - ``"scheduled"``: for a released version with ``releaseType`` SCHEDULED, its
          ``earliestReleaseDate``. If review finished after that time, the version
          went out on approval, so the real date can be later.

        Otherwise both are ``None``. A version released on approval or by hand with
        no phased release has no date this endpoint can give.

        Args:
            app_id: The app's Apple ID.

        Returns:
            One dict per App Store version::

                {
                    "version_id": "...",
                    "version_string": "1.3.3",
                    "platform": "IOS",
                    "app_store_state": "READY_FOR_SALE",
                    "created_date": "2026-11-07T09:12:00-08:00",
                    "build_id": "...",            # None while no build is attached
                    "build_number": "10",
                    "build_uploaded_date": "2026-11-10T14:02:11-08:00",
                    "release_type": "SCHEDULED",  # MANUAL, AFTER_APPROVAL, SCHEDULED
                    "earliest_release_date": "2026-11-19T16:00:00-08:00",
                    "phased_release_state": "COMPLETE",  # None without one
                    "phased_release_start_date": "2026-11-20T00:01:51Z",
                    "release_date": "2026-11-20T00:01:51Z",
                    "release_date_source": "phased_release",
                }

        Raises:
            PermissionError: The API key cannot read this app's versions.
            NotFoundError: No app with this ID.
            AppStoreConnectError: Any other failure.
        """
        app_id = validate_app_id(app_id)
        result = self._get_all_pages(
            f"/apps/{app_id}/appStoreVersions",
            params={
                "limit": 200,
                "include": "build,appStoreVersionPhasedRelease",
                "fields[appStoreVersions]": (
                    "versionString,platform,appStoreState,createdDate,releaseType,"
                    "earliestReleaseDate,build,appStoreVersionPhasedRelease"
                ),
                "fields[builds]": "version,uploadedDate",
                "fields[appStoreVersionPhasedReleases]": "phasedReleaseState,startDate",
            },
        )
        included = {
            (item.get("type"), item.get("id")): item.get("attributes") or {}
            for item in result["included"]
        }

        def related(item: Dict[str, Any], name: str) -> Tuple[Optional[str], Dict[str, Any]]:
            ref = ((item.get("relationships") or {}).get(name) or {}).get("data")
            if not ref:
                return None, {}
            return ref.get("id"), included.get((ref.get("type"), ref.get("id")), {})

        versions = []
        for item in result["data"]:
            attributes = item.get("attributes") or {}
            build_id, build = related(item, "build")
            _, phased = related(item, "appStoreVersionPhasedRelease")
            release_date, release_date_source = _version_release_date(attributes, phased)
            versions.append(
                {
                    "version_id": item.get("id"),
                    "version_string": attributes.get("versionString"),
                    "platform": attributes.get("platform"),
                    "app_store_state": attributes.get("appStoreState"),
                    "created_date": attributes.get("createdDate"),
                    "build_id": build_id,
                    "build_number": build.get("version"),
                    "build_uploaded_date": build.get("uploadedDate"),
                    "release_type": attributes.get("releaseType"),
                    "earliest_release_date": attributes.get("earliestReleaseDate"),
                    "phased_release_state": phased.get("phasedReleaseState"),
                    "phased_release_start_date": phased.get("startDate"),
                    "release_date": release_date,
                    "release_date_source": release_date_source,
                }
            )
        versions.sort(key=lambda v: _sortable_timestamp(v["created_date"]), reverse=True)
        return versions

    def find_build(
        self, app_id: str, version_string: str, build_number: str, platform: str = "IOS"
    ) -> Optional[Dict[str, Any]]:
        """
        The build uploaded as ``version_string (build_number)``, or None if not listed.

        Reads ``GET /builds`` filtered by app, marketing version (``preReleaseVersion``),
        build number and platform, all pages. Unlike ``get_builds``, this path needs a
        key that may read ``/builds`` itself; a key that may not gets
        ``PermissionError`` with Apple's detail, never None, so a caller waiting for an
        upload doesn't wait out a permission problem. A new upload takes a few minutes
        to be listed.

        Returns:
            ``get_builds``' dict plus ``"version_string"`` and
            ``"uses_non_exempt_encryption"``.

        Raises:
            AppStoreConnectError: More than one build matches exactly.
            ValidationError: The app ID is not a valid Apple ID.
        """
        app_id = validate_app_id(app_id)
        result = self._get_all_pages(
            "/builds",
            params={
                "filter[app]": app_id,
                "filter[preReleaseVersion.version]": version_string,
                "filter[version]": build_number,
                "filter[preReleaseVersion.platform]": platform,
                "fields[builds]": (
                    "version,uploadedDate,processingState,expired,expirationDate,"
                    "minOsVersion,usesNonExemptEncryption"
                ),
                "limit": 200,
            },
        )
        matches = [
            item
            for item in result["data"]
            if (item.get("attributes") or {}).get("version") == build_number
        ]
        if len(matches) > 1:
            raise AppStoreConnectError(
                f"App Store Connect lists more than one {version_string} ({build_number})"
            )
        if not matches:
            return None
        attributes = matches[0].get("attributes") or {}
        return {
            "id": matches[0].get("id"),
            "build_number": attributes.get("version"),
            "version_string": version_string,
            "uploaded_date": attributes.get("uploadedDate"),
            "processing_state": attributes.get("processingState"),
            "expired": attributes.get("expired"),
            "expiration_date": attributes.get("expirationDate"),
            "min_os_version": attributes.get("minOsVersion"),
            "uses_non_exempt_encryption": attributes.get("usesNonExemptEncryption"),
        }

    def wait_for_build(
        self,
        app_id: str,
        version_string: str,
        build_number: str,
        *,
        timeout: float = 2700.0,
        interval: float = 60.0,
        platform: str = "IOS",
        on_poll: Optional[Callable[[Optional[Dict[str, Any]], float], None]] = None,
    ) -> Dict[str, Any]:
        """
        Poll ``find_build`` until the build is VALID, and return it.

        Not listed yet, or PROCESSING: wait ``interval`` seconds (never past
        ``timeout``) and poll again. ``on_poll(build_or_none, elapsed_seconds)`` is
        called after each poll. Any error from ``find_build`` (403 included) is raised
        at once.

        Raises:
            BuildProcessingError: The build is FAILED or INVALID, or has expired.
            BuildWaitTimeout: Not VALID after ``timeout`` seconds; the message says
                whether it was never listed or still processing.
            ValidationError: ``interval`` is not positive or ``timeout`` is negative
                (no request is sent).
        """
        if interval <= 0:
            raise ValidationError("interval must be greater than 0 seconds")
        if timeout < 0:
            raise ValidationError("timeout must be 0 or more seconds")
        start = _monotonic()
        last_state: Optional[str] = None
        while True:
            build = self.find_build(app_id, version_string, build_number, platform)
            elapsed = _monotonic() - start
            if on_poll is not None:
                on_poll(build, elapsed)
            if build is not None:
                last_state = build.get("processing_state")
                if build.get("expired"):
                    raise BuildProcessingError(
                        f"{version_string} ({build_number}) has expired in App Store Connect"
                    )
                if last_state == "VALID":
                    return build
                if last_state in ("FAILED", "INVALID"):
                    raise BuildProcessingError(
                        f"{version_string} ({build_number}) is {last_state} in App Store Connect"
                    )
            remaining = timeout - elapsed
            if remaining <= 0:
                where = "never listed" if last_state is None else f"still {last_state}"
                raise BuildWaitTimeout(
                    f"{version_string} ({build_number}) is {where} after {elapsed:.0f}s"
                )
            _sleep(min(interval, remaining))

    def get_version_build(self, version_id: str) -> Optional[Dict[str, Any]]:
        """
        The build attached to an App Store version, or None.

        Reads ``GET /appStoreVersions/{version_id}/build``.

        Returns:
            ``{"id", "build_number", "processing_state", "uploaded_date"}``.
        """
        response = self._make_request(
            method="GET", endpoint=f"/appStoreVersions/{version_id}/build"
        )
        item = (response.json() or {}).get("data")
        if not item:
            return None
        attributes = item.get("attributes") or {}
        return {
            "id": item.get("id"),
            "build_number": attributes.get("version"),
            "processing_state": attributes.get("processingState"),
            "uploaded_date": attributes.get("uploadedDate"),
        }

    def attach_build(self, version_id: str, build_id: str) -> None:
        """
        Attach a build to an App Store version.

        Sends ``PATCH /appStoreVersions/{version_id}/relationships/build``; Apple
        answers 204. Like every write, it is not retried.
        """
        self._make_request(
            method="PATCH",
            endpoint=f"/appStoreVersions/{version_id}/relationships/build",
            data={"data": {"type": "builds", "id": build_id}},
        )

    # TestFlight Methods

    def get_beta_groups(self, app_id: str) -> List[Dict[str, Any]]:
        """
        The app's TestFlight beta groups, in Apple's order.

        Reads ``GET /apps/{app_id}/betaGroups``, all pages.

        Returns:
            ``{"id", "name", "is_internal", "has_access_to_all_builds"}`` per group.
        """
        app_id = validate_app_id(app_id)
        result = self._get_all_pages(
            f"/apps/{app_id}/betaGroups",
            params={
                "fields[betaGroups]": "name,isInternalGroup,hasAccessToAllBuilds",
                "limit": 200,
            },
        )
        return [
            {
                "id": item.get("id"),
                "name": attributes.get("name"),
                "is_internal": attributes.get("isInternalGroup"),
                "has_access_to_all_builds": attributes.get("hasAccessToAllBuilds"),
            }
            for item in result["data"]
            for attributes in [item.get("attributes") or {}]
        ]

    def get_beta_group_build_ids(self, group_id: str) -> Set[str]:
        """The ids of every build in a beta group, from its ``relationships/builds``, all pages."""
        result = self._get_all_pages(
            f"/betaGroups/{group_id}/relationships/builds", params={"limit": 200}
        )
        return {item["id"] for item in result["data"] if item.get("id")}

    def add_build_to_beta_group(self, group_id: str, build_id: str) -> None:
        """
        Add a build to a beta group.

        Sends ``POST /betaGroups/{group_id}/relationships/builds``; Apple answers 204.
        """
        self._make_request(
            method="POST",
            endpoint=f"/betaGroups/{group_id}/relationships/builds",
            data={"data": [{"type": "builds", "id": build_id}]},
        )

    # Customer Review Methods

    def get_customer_reviews(
        self,
        app_id: str,
        rating: Optional[Union[int, List[int]]] = None,
        territory: Optional[Union[str, List[str]]] = None,
        has_published_response: Optional[bool] = None,
        sort: str = "-createdDate",
        max_reviews: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        An app's customer reviews, with your response to each, newest first by default.

        Reads ``GET /apps/{app_id}/customerReviews?include=response``, following pages
        until there are none or ``max_reviews`` is reached. Only reviews with text are
        returned: star-only ratings and the average rating are not in this API.

        Args:
            app_id: The app's Apple ID (e.g. ``"6760951765"``).
            rating: Only reviews with this star rating, or any of these (1 to 5).
            territory: Only reviews from this territory, or any of these, as
                three-letter codes (``"USA"``, ``"GBR"``).
            has_published_response: True for reviews you have a published response
                to, False for reviews without one. A response still
                ``PENDING_PUBLISH`` does not count as published.
            sort: ``-createdDate`` (default), ``createdDate``, ``-rating`` or ``rating``.
            max_reviews: Stop after this many reviews. Without it every page is
                read, which for a popular app can be many requests.

        Returns:
            One dict per review::

                {
                    "id": "00000000-...",
                    "rating": 4,
                    "title": "Great app",
                    "body": "...",
                    "reviewer_nickname": "someone",
                    "created_date": "2026-11-30T10:00:00-08:00",
                    "territory": "USA",
                    "response": None,  # or the dict get_customer_review_response returns
                }

        Raises:
            ValidationError: A bad argument (no request is sent).
            PermissionError: The API key's role cannot read customer reviews.
            NotFoundError: No app with this ID.
        """
        app_id = validate_app_id(app_id)
        if sort not in CUSTOMER_REVIEW_SORTS:
            raise ValidationError(
                f"sort must be one of {sorted(CUSTOMER_REVIEW_SORTS)}, got {sort!r}"
            )
        if max_reviews is not None and max_reviews < 1:
            raise ValidationError("max_reviews must be 1 or more")

        params: Dict[str, Any] = {
            "sort": sort,
            "include": "response",
            "limit": min(200, max_reviews) if max_reviews else 200,
        }
        if rating is not None:
            ratings = [rating] if isinstance(rating, int) else list(rating)
            if not ratings or any(
                isinstance(r, bool) or not isinstance(r, int) or not 1 <= r <= 5 for r in ratings
            ):
                raise ValidationError(f"rating must be 1 to 5, or a list of them, got {rating!r}")
            params["filter[rating]"] = ",".join(str(r) for r in ratings)
        if territory is not None:
            territories = [territory] if isinstance(territory, str) else list(territory)
            if not territories or not all(isinstance(t, str) and t.strip() for t in territories):
                raise ValidationError(
                    f"territory must be a territory code or a list of them, got {territory!r}"
                )
            params["filter[territory]"] = ",".join(t.strip().upper() for t in territories)
        if has_published_response is not None:
            params["exists[publishedResponse]"] = "true" if has_published_response else "false"

        response = self._make_request(
            method="GET", endpoint=f"/apps/{app_id}/customerReviews", params=params
        )
        result = self._follow_pages(response, max_items=max_reviews)
        return [_review_dict(item, result["included"]) for item in result["data"]]

    def get_customer_review(self, review_id: str) -> Dict[str, Any]:
        """
        One customer review with your response, from
        ``GET /customerReviews/{review_id}?include=response``.

        Returns the same dict as ``get_customer_reviews``.
        """
        response = self._make_request(
            method="GET",
            endpoint=f"/customerReviews/{review_id}",
            params={"include": "response"},
        )
        body = response.json()
        return _review_dict(body["data"], body.get("included") or [])

    def get_customer_review_response(self, review_id: str) -> Optional[Dict[str, Any]]:
        """
        Your response to a customer review, or None when there is none.

        Reads ``GET /customerReviews/{review_id}/response``; ``data: null`` and 404
        both mean no response. A 404 can also mean the review id doesn't exist.

        Returns:
            ``{"id", "body", "state", "last_modified_date", "review_id"}``; ``state`` is
            ``PENDING_PUBLISH`` until the response shows on the App Store, then
            ``PUBLISHED``.
        """
        try:
            response = self._make_request(
                method="GET", endpoint=f"/customerReviews/{review_id}/response"
            )
        except NotFoundError:
            return None
        item = (response.json() or {}).get("data")
        return _review_response_dict(item) if item else None

    def respond_to_customer_review(self, review_id: str, body: str) -> Dict[str, Any]:
        """
        Publish your response to a customer review, with ``POST /customerReviewResponses``.

        A review has at most one response: if it already has one, Apple overwrites
        it. The response is ``PENDING_PUBLISH`` at first and appears on the App
        Store some time later. Not retried on failure, so a failed call never posts
        twice.

        Returns:
            The response, as ``get_customer_review_response`` returns it.

        Raises:
            ValidationError: ``body`` is empty (no request is sent).
        """
        if not body or not body.strip():
            raise ValidationError("body must not be empty")
        response = self._make_request(
            method="POST",
            endpoint="/customerReviewResponses",
            data={
                "data": {
                    "type": "customerReviewResponses",
                    "attributes": {"responseBody": body},
                    "relationships": {
                        "review": {"data": {"type": "customerReviews", "id": review_id}}
                    },
                }
            },
        )
        return _review_response_dict(response.json()["data"])

    def delete_customer_review_response(self, response_id: str) -> None:
        """
        Delete your response to a review, with ``DELETE /customerReviewResponses/{id}``.

        ``response_id`` is the response's own id (``response["id"]``), not the
        review's. The response leaves the App Store some time later.
        """
        self._make_request(method="DELETE", endpoint=f"/customerReviewResponses/{response_id}")

    def update_app_store_version_localization(self, localization_id: str, data: Dict) -> bool:
        """Update App Store version localization (description, keywords, etc.)."""
        update_data = {
            "data": {
                "type": "appStoreVersionLocalizations",
                "id": localization_id,
                "attributes": data,
            }
        }
        response = self._make_request(
            method="PATCH",
            endpoint=f"/appStoreVersionLocalizations/{localization_id}",
            data=update_data,
        )
        return response.status_code == 200  # type: ignore[no-any-return]

    # High-level helper methods

    def update_app_name(self, app_id: str, name: str, locale: str = "en-US") -> bool:
        """Update app name for a specific locale."""
        if len(name) > 30:
            raise ValidationError(
                f"App name too long ({len(name)} chars). " f"Maximum is 30 characters."
            )

        # Get app info ID
        app_infos = self.get_app_infos(app_id)
        if not app_infos or "data" not in app_infos or not app_infos["data"]:
            raise NotFoundError(f"Could not fetch app info for app {app_id}")

        app_info_id = app_infos["data"][0]["id"]

        # Get localizations
        localizations = self.get_app_info_localizations(app_info_id)
        if not localizations or "data" not in localizations:
            raise NotFoundError(f"Could not fetch localizations for app {app_id}")

        # Find the right localization
        for loc in localizations["data"]:
            if loc["attributes"]["locale"] == locale:
                return self.update_app_info_localization(loc["id"], {"name": name})

        raise NotFoundError(f"Localization {locale} not found for app {app_id}")

    def update_app_subtitle(self, app_id: str, subtitle: str, locale: str = "en-US") -> bool:
        """Update app subtitle for a specific locale."""
        if len(subtitle) > 30:
            raise ValidationError(
                f"App subtitle too long ({len(subtitle)} chars). Maximum is 30 characters."
            )

        # Get app info ID
        app_infos = self.get_app_infos(app_id)
        if not app_infos or "data" not in app_infos or not app_infos["data"]:
            raise NotFoundError(f"Could not fetch app info for app {app_id}")

        app_info_id = app_infos["data"][0]["id"]

        # Get localizations
        localizations = self.get_app_info_localizations(app_info_id)
        if not localizations or "data" not in localizations:
            raise NotFoundError(f"Could not fetch localizations for app {app_id}")

        # Find the right localization
        for loc in localizations["data"]:
            if loc["attributes"]["locale"] == locale:
                return self.update_app_info_localization(loc["id"], {"subtitle": subtitle})

        raise NotFoundError(f"Localization {locale} not found for app {app_id}")

    def update_privacy_url(self, app_id: str, privacy_url: str, locale: str = "en-US") -> bool:
        """Update privacy policy URL for a specific locale."""
        # Get app info ID
        app_infos = self.get_app_infos(app_id)
        if not app_infos or "data" not in app_infos or not app_infos["data"]:
            raise NotFoundError(f"Could not fetch app info for app {app_id}")

        app_info_id = app_infos["data"][0]["id"]

        # Get localizations
        localizations = self.get_app_info_localizations(app_info_id)
        if not localizations or "data" not in localizations:
            raise NotFoundError(f"Could not fetch localizations for app {app_id}")

        # Find the right localization
        for loc in localizations["data"]:
            if loc["attributes"]["locale"] == locale:
                return self.update_app_info_localization(
                    loc["id"], {"privacyPolicyUrl": privacy_url}
                )

        raise NotFoundError(f"Localization {locale} not found for app {app_id}")

    def get_editable_version(self, app_id: str, platform: str = "IOS") -> Optional[Dict]:
        """
        Get the newest version of ``platform`` whose metadata Apple lets you edit.

        Editable means ``appStoreState`` in ``EDITABLE_APP_STORE_STATES``
        (PREPARE_FOR_SUBMISSION, DEVELOPER_REJECTED, REJECTED, METADATA_REJECTED).
        Versions waiting for or in review are not editable. A version whose
        ``platform`` attribute is missing is treated as matching.
        """
        versions = self.get_app_store_versions(app_id)
        if not versions or "data" not in versions:
            return None

        for version in versions["data"]:
            attributes = version["attributes"]
            if attributes.get("platform", platform) != platform:
                continue
            if attributes.get("appStoreState") in EDITABLE_APP_STORE_STATES:
                return version  # type: ignore[no-any-return]

        return None

    def update_app_description(self, app_id: str, description: str, locale: str = "en-US") -> bool:
        """Update app description for a specific locale (requires editable version)."""
        if len(description) > 4000:
            raise ValidationError(
                f"Description too long ({len(description)} chars). Maximum is 4000 characters."
            )

        # Get editable version
        version = self.get_editable_version(app_id)
        if not version:
            raise ValidationError(
                f"No editable version found for app {app_id}. "
                "Versions must be in preparation or review state."
            )

        version_id = version["id"]

        # Get localizations
        localizations = self.get_app_store_version_localizations(version_id)
        if not localizations or "data" not in localizations:
            raise NotFoundError(f"Could not fetch version localizations for app {app_id}")

        # Find the right localization
        for loc in localizations["data"]:
            if loc["attributes"]["locale"] == locale:
                return self.update_app_store_version_localization(
                    loc["id"], {"description": description}
                )

        raise NotFoundError(f"Version localization {locale} not found for app {app_id}")

    def update_app_keywords(self, app_id: str, keywords: str, locale: str = "en-US") -> bool:
        """Update app keywords for a specific locale (requires editable version)."""
        if len(keywords) > 100:
            raise ValidationError(
                f"Keywords too long ({len(keywords)} chars). Maximum is 100 characters."
            )

        # Get editable version
        version = self.get_editable_version(app_id)
        if not version:
            raise ValidationError(
                f"No editable version found for app {app_id}. "
                "Versions must be in preparation or review state."
            )

        version_id = version["id"]

        # Get localizations
        localizations = self.get_app_store_version_localizations(version_id)
        if not localizations or "data" not in localizations:
            raise NotFoundError(f"Could not fetch version localizations for app {app_id}")

        # Find the right localization
        for loc in localizations["data"]:
            if loc["attributes"]["locale"] == locale:
                return self.update_app_store_version_localization(loc["id"], {"keywords": keywords})

        raise NotFoundError(f"Version localization {locale} not found for app {app_id}")

    def update_promotional_text(self, app_id: str, promo_text: str, locale: str = "en-US") -> bool:
        """Update promotional text for a specific locale (requires editable version)."""
        if len(promo_text) > 170:
            raise ValidationError(
                f"Promotional text too long ({len(promo_text)} chars). Maximum is 170 characters."
            )

        # Get editable version
        version = self.get_editable_version(app_id)
        if not version:
            raise ValidationError(
                f"No editable version found for app {app_id}. "
                "Versions must be in preparation or review state."
            )

        version_id = version["id"]

        # Get localizations
        localizations = self.get_app_store_version_localizations(version_id)
        if not localizations or "data" not in localizations:
            raise NotFoundError(f"Could not fetch version localizations for app {app_id}")

        # Find the right localization
        for loc in localizations["data"]:
            if loc["attributes"]["locale"] == locale:
                return self.update_app_store_version_localization(
                    loc["id"], {"promotionalText": promo_text}
                )

        raise NotFoundError(f"Version localization {locale} not found for app {app_id}")

    def get_current_metadata(self, app_id: str) -> Dict:
        """Get comprehensive metadata for an app including both app-level and version-level info."""  # noqa: E501

        logger = logging.getLogger(__name__)
        logger.info(f"get_current_metadata: Starting for app_id={app_id}")

        metadata: Dict[str, Any] = {
            "app_info": {},
            "app_localizations": {},
            "version_info": {},
            "version_localizations": {},
        }

        try:
            # Get basic app info
            logger.info(f"get_current_metadata: Step 1 - Getting app info for {app_id}")
            start = time.time()
            app_info = self.get_app_info(app_id)
            logger.info(f"get_current_metadata: Step 1 completed in {time.time() - start:.2f}s")
            if app_info and "data" in app_info:
                metadata["app_info"] = app_info["data"]["attributes"]
                logger.info("get_current_metadata: app_info retrieved successfully")
            else:
                logger.info("get_current_metadata: app_info is None or missing data")
        except (PermissionError, NotFoundError) as e:
            # Return empty metadata if no permissions
            logger.info(f"get_current_metadata: No permissions for app info: {e}")
            return metadata
        except Exception as e:
            logger.error(
                f"get_current_metadata: Unexpected error in step 1: {type(e).__name__}: {e}"
            )
            return metadata

        # Get app info localizations (name, subtitle, privacy policy)
        try:
            logger.info(f"get_current_metadata: Step 2 - Getting app infos for {app_id}")
            start = time.time()
            app_infos = self.get_app_infos(app_id)
            logger.info(f"get_current_metadata: Step 2 completed in {time.time() - start:.2f}s")
            if app_infos and "data" in app_infos and app_infos["data"]:
                app_info_id = app_infos["data"][0]["id"]
                logger.info(
                    f"get_current_metadata: Step 3 - Getting localizations for "
                    f"app_info_id {app_info_id}"
                )
                start = time.time()
                localizations = self.get_app_info_localizations(app_info_id)
                logger.info(f"get_current_metadata: Step 3 completed in {time.time() - start:.2f}s")
                if localizations and "data" in localizations:
                    for loc in localizations["data"]:
                        locale = loc["attributes"]["locale"]
                        metadata["app_localizations"][locale] = loc["attributes"]
                    logger.info(
                        f"get_current_metadata: Found {len(localizations['data'])} localizations"
                    )
                else:
                    logger.info("get_current_metadata: No localizations found")
            else:
                logger.info("get_current_metadata: No app_infos data found")
        except (PermissionError, NotFoundError) as e:
            logger.info(f"get_current_metadata: Error getting app localizations: {e}")
            pass
        except Exception as e:
            logger.error(
                f"get_current_metadata: Unexpected error in steps 2-3: {type(e).__name__}: {e}"
            )
            pass

        # Get version info
        try:
            logger.info(f"get_current_metadata: Step 4 - Getting app store versions for {app_id}")
            start = time.time()
            versions = self.get_app_store_versions(app_id)
            logger.info(f"get_current_metadata: Step 4 completed in {time.time() - start:.2f}s")
            if versions and "data" in versions:
                # Get the most recent version
                if versions["data"]:
                    latest_version = versions["data"][0]
                    metadata["version_info"] = latest_version["attributes"]
                    logger.info(
                        f"get_current_metadata: Found version "
                        f"{latest_version['attributes'].get('versionString', 'unknown')}"
                    )

                    # Get version localizations
                    logger.info(
                        f"get_current_metadata: Step 5 - Getting version localizations "
                        f"for {latest_version['id']}"
                    )
                    start = time.time()
                    version_localizations = self.get_app_store_version_localizations(
                        latest_version["id"]
                    )
                    logger.info(
                        f"get_current_metadata: Step 5 completed in {time.time() - start:.2f}s"
                    )
                    if version_localizations and "data" in version_localizations:
                        for loc in version_localizations["data"]:
                            locale = loc["attributes"]["locale"]
                            metadata["version_localizations"][locale] = loc["attributes"]
                        logger.info(
                            f"get_current_metadata: Found "
                            f"{len(version_localizations['data'])} version localizations"
                        )
                    else:
                        logger.info("get_current_metadata: No version localizations found")
                else:
                    logger.info("get_current_metadata: No version data found")
            else:
                logger.info("get_current_metadata: No versions response or data")
        except PermissionError as e:
            logger.info(f"get_current_metadata: PermissionError getting version info: {e}")
            # Re-raise if it's a 403 on app store versions
            if "appStoreVersions" in str(e):
                raise
        except NotFoundError as e:
            logger.info(f"get_current_metadata: NotFoundError getting version info: {e}")
            pass
        except Exception as e:
            logger.error(
                f"get_current_metadata: Unexpected error in steps 4-5: {type(e).__name__}: {e}"
            )
            pass

        logger.info("get_current_metadata: Completed successfully")
        return metadata
