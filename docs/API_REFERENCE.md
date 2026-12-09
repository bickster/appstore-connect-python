# API Reference

This document provides detailed API reference for all classes and methods in `appstore-connect-client`.

## Core Classes

### AppStoreConnectAPI

The main client class for interacting with the Apple App Store Connect API.

#### Constructor

```python
AppStoreConnectAPI(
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
)
```

**Parameters:**
- `key_id`: Your App Store Connect API key ID
- `issuer_id`: Your App Store Connect API issuer ID
- `private_key_path`: Path to your .p8 private key file. Give this or `private_key`.
- `vendor_number`: Your vendor number. Needed only by the sales, financial and
  subscription reports, which raise `ValidationError` without it (since 1.2.0).
- `private_key` (keyword only, 1.2.0): the .p8 key's PEM text instead of a file, so a CI
  job can pass a key held in a secret without writing it to disk.
- `app_ids`: Optional list of app IDs to filter reports
- `max_retries`: Retries for a GET after a connection error (including a connection
  reset), a timeout, a body cut off mid-read, or HTTP 429/500/502/503/504. `0` disables
  retries. Other methods and other 4xx statuses (401, 403, 404, ...) are never retried.
- `backoff_factor`: Base of the exponential backoff in seconds. Retry *n* waits about
  `backoff_factor * 2 ** (n - 1)` seconds plus up to 50% jitter.
- `timeout`: Per-request timeout in seconds.
- `max_retry_wait`: Longest single wait in seconds. On 429 and 503 a `Retry-After` header
  sets the wait; one longer than this is not waited out, and the error is raised at once.

Each retry is logged at WARNING on the `appstore_connect.client` logger with the retry
number, the error and the wait. When the retries run out, the same exception is raised as
without retries (`AppStoreConnectError("Request failed: ...")`, `RateLimitError`, or
`AppStoreConnectError("API Error 5xx: ...")`).

**Raises:**
- `ValidationError`: If `key_id` or `issuer_id` is missing, neither or both of
  `private_key_path` and `private_key` are given, the private key file doesn't exist, or a
  retry argument is out of range

#### Sales Reporting Methods

##### get_sales_report()

```python
get_sales_report(
    report_date: Union[datetime, date],
    report_type: str = "SALES",
    report_subtype: str = "SUMMARY",
    frequency: str = "DAILY",
    *,
    dtype: Any = None,
    apply_app_filter: bool = True,
    version: Optional[str] = None,
) -> pd.DataFrame
```

Fetch sales report for a specific date.

**Parameters:**
- `report_date`: Date for the report
- `report_type`: SALES, SUBSCRIPTION, SUBSCRIPTION_EVENT, or SUBSCRIBER
- `report_subtype`: SUMMARY or DETAILED
- `frequency`: DAILY, WEEKLY, MONTHLY, or YEARLY
- `dtype` *(keyword only)*: Passed to `pandas.read_csv`. `dtype=str` keeps every column as
  text, so money such as `"0.70"` and dates are not turned into floats. Default: pandas
  infers the types.
- `apply_app_filter` *(keyword only)*: When `True` (default) and the client has `app_ids`,
  only rows for those apps are kept. Pass `False` for every row.
- `version` *(keyword only)*: Report version; defaults to `1_1` for SALES and `1_4` for
  the subscription reports.

**Returns:** DataFrame containing the report data. A non-200 response that is not an
error status returns an empty DataFrame; use `get_report_bytes()` if that should raise.

**Example:**
```python
from datetime import date
sales_df = api.get_sales_report(date.today())

# Exact text values, every row
raw_df = api.get_sales_report(date.today(), dtype=str, apply_app_filter=False)
```

##### get_report_bytes()

```python
get_report_bytes(
    report_date: Union[datetime, date],
    report_type: str = "SALES",
    report_subtype: str = "SUMMARY",
    frequency: str = "DAILY",
    version: Optional[str] = None,
) -> bytes
```

Fetch a sales report as raw, gunzipped bytes (tab-separated text with a header row), for
callers that parse the report themselves. Nothing is filtered, no types are guessed, and
every failure raises. Supports SALES (`1_1`) and SUBSCRIPTION / SUBSCRIPTION_EVENT /
SUBSCRIBER (`1_4`); `version` overrides the default.

**Raises:**
- `NotFoundError`: The report does not exist (e.g. not generated yet)
- `AuthenticationError`, `PermissionError`, `RateLimitError`: As for any request
- `AppStoreConnectError`: Any other non-200 response, a transport failure after retries,
  or a body that is not valid gzip

**Example:**
```python
import io
import pandas as pd

raw = api.get_report_bytes(date(2026, 11, 27), "SUBSCRIPTION_EVENT")
df = pd.read_csv(io.BytesIO(raw), sep="\t", dtype=str, keep_default_na=False)
```

##### get_subscription_report()

```python
get_subscription_report(report_date: Union[datetime, date]) -> pd.DataFrame
```

Fetch subscription report for a specific date.

##### get_subscription_event_report()

```python
get_subscription_event_report(report_date: Union[datetime, date]) -> pd.DataFrame
```

Fetch subscription event report for a specific date.

##### get_financial_report()

```python
get_financial_report(year: int, month: int, region: str = "ZZ") -> pd.DataFrame
```

Fetch financial report for a specific month.

##### fetch_multiple_days()

```python
fetch_multiple_days(
    days: int = 30,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None
) -> Dict[str, List[pd.DataFrame]]
```

Fetch reports for multiple days using optimized frequency selection.

**Returns:** Dictionary with keys 'sales', 'subscriptions', 'subscription_events'

#### App Metadata Methods

##### get_apps()

```python
get_apps() -> Optional[Dict]
```

Get all apps for the account.

##### get_app_info()

```python
get_app_info(app_id: str) -> Optional[Dict]
```

Get information about a specific app.

##### update_app_name()

```python
update_app_name(app_id: str, name: str, locale: str = "en-US") -> bool
```

Update app name for a specific locale (always available).

**Parameters:**
- `app_id`: App Store app ID
- `name`: New app name (max 30 characters)
- `locale`: Locale code (e.g., 'en-US')

**Returns:** True if successful, False otherwise

**Raises:**
- `ValidationError`: If name is too long
- `NotFoundError`: If app or localization not found

##### update_app_subtitle()

```python
update_app_subtitle(app_id: str, subtitle: str, locale: str = "en-US") -> bool
```

Update app subtitle for a specific locale (always available).

##### update_privacy_url()

```python
update_privacy_url(app_id: str, privacy_url: str, locale: str = "en-US") -> bool
```

Update privacy policy URL for a specific locale (always available).

##### update_app_description()

```python
update_app_description(app_id: str, description: str, locale: str = "en-US") -> bool
```

Update app description for a specific locale (requires editable version).

**Parameters:**
- `description`: New description (max 4000 characters)

**Raises:**
- `ValidationError`: If description is too long or no editable version found

##### update_app_keywords()

```python
update_app_keywords(app_id: str, keywords: str, locale: str = "en-US") -> bool
```

Update app keywords for a specific locale (requires editable version).

**Parameters:**
- `keywords`: Comma-separated keywords (max 100 characters)

##### update_promotional_text()

```python
update_promotional_text(app_id: str, promo_text: str, locale: str = "en-US") -> bool
```

Update promotional text for a specific locale (requires editable version).

**Parameters:**
- `promo_text`: Promotional text (max 170 characters)

##### create_app_store_version()

```python
create_app_store_version(
    app_id: str,
    version_string: str,
    platform: str = "IOS"
) -> Optional[Dict]
```

Create a new App Store version.

#### Build Methods

##### get_builds()

```python
get_builds(app_id: str) -> List[Dict[str, Any]]
```

Every build uploaded for an app, newest upload first, from `GET /apps/{app_id}/builds`
(all pages). Works with API keys that cannot read `/builds` directly. That endpoint takes
no `include`, so a build's marketing version (`1.3.3`) is not returned; use
`get_app_store_version_builds()` for the build behind each App Store version.

**Returns:** One dict per build with `id`, `build_number` (CFBundleVersion),
`uploaded_date`, `processing_state` (`PROCESSING`, `FAILED`, `INVALID`, `VALID`),
`expired`, `expiration_date`, `min_os_version`.

**Raises:** `PermissionError`, `NotFoundError`, `AppStoreConnectError`; `ValidationError`
for a non-numeric app ID.

```python
for b in api.get_builds("6760951765")[:5]:
    print(b["build_number"], b["uploaded_date"], b["processing_state"])
```

##### get_app_store_version_builds()

```python
get_app_store_version_builds(app_id: str) -> List[Dict[str, Any]]
```

Each App Store version, the build attached to it and its release date, newest version
first, from `GET /apps/{app_id}/appStoreVersions?include=build,appStoreVersionPhasedRelease`
(all pages).

**Returns:** One dict per version with `version_id`, `version_string`, `platform`,
`app_store_state`, `created_date`, `build_id`, `build_number`, `build_uploaded_date`,
`release_type`, `earliest_release_date`, `phased_release_state`,
`phased_release_start_date`, `release_date` and `release_date_source`.
The build fields are `None` while no build is attached.

**Release date:** Apple's API has no "released on" field, so `release_date` comes from:

| `release_date_source` | `release_date` is | Accuracy |
|---|---|---|
| `"phased_release"` | the phased release's `startDate` | when the version went out; matches the App Store |
| `"scheduled"` | `earliestReleaseDate` of a released SCHEDULED version with no phased release | the scheduled time; later if approval came after it |
| `None` | `None` | released on approval or by hand without a phased release: no date available |

```python
shipped = {
    v["version_string"]: v["build_number"]
    for v in api.get_app_store_version_builds("6760951765")
    if v["app_store_state"] == "READY_FOR_SALE"
}
# {"1.3.4": "1", "1.3.3": "10", ...}

latest = next(
    v for v in api.get_app_store_version_builds("6760951765")
    if v["app_store_state"] == "READY_FOR_SALE"
)
print(latest["version_string"], latest["build_number"], latest["release_date"])
# 1.3.4 1 2026-11-20T00:01:51Z
```

##### get_current_metadata()

```python
get_current_metadata(app_id: str) -> Dict
```

Get comprehensive metadata for an app including both app-level and version-level info.

**Returns:** Dictionary with keys: 'app_info', 'app_localizations', 'version_info', 'version_localizations'

#### Release Setup Methods (1.2.0)

What a release step needs after a build is uploaded. Every write is a single request that
is never retried: after an ambiguous failure (a timeout, a 5xx), read the item again
before writing again. There is no method that submits for review or releases a version.

##### find_app_store_version() / get_app_store_version()

```python
find_app_store_version(app_id: str, version_string: str, platform: str = "IOS") -> Optional[Dict]
get_app_store_version(version_id: str) -> Dict
```

`GET /apps/{app_id}/appStoreVersions` filtered by `versionString` and `platform` (both
matched exactly again on the client), or `GET /appStoreVersions/{id}`. Returns
`version_id`, `version_string`, `platform`, `state` (Apple's `appVersionState`, or
`appStoreState` when only that is sent), `app_store_state`, `release_type`,
`earliest_release_date` and `build_id` (the attached build, or `None`).

##### Review submissions

```python
get_review_submissions(app_id: str, platform: Optional[str] = None, state: Optional[str] = None) -> List[Dict]
get_app_store_version_review_submission(version_id: str) -> Optional[Dict]
```

`get_review_submissions` reads every page of `GET /v1/apps/{app_id}/reviewSubmissions`
with optional platform and submission-state filters. Each dict contains `id`, `state`,
`submitted_date` and `platform`. Results are newest first, with undated entries last.

Pass the `version_id` from `find_app_store_version` to
`get_app_store_version_review_submission`. It returns the latest submitted match in
Apple's recent and current submission listing, with `item_state` for the version
itself (for example, `APPROVED` or `REJECTED`). It returns `None` if no submitted
match is available. Apple supplies the submitted date as a timestamp string and the
review state. The read endpoints have no approval or review completion timestamp.

##### set_release_type()

```python
set_release_type(version_id: str, release_type: str, earliest_release_date: Optional[str] = None) -> Dict
```

`PATCH /appStoreVersions/{id}`. `release_type` is `MANUAL`, `AFTER_APPROVAL` or
`SCHEDULED`; `earliest_release_date` is required for `SCHEDULED` and refused otherwise.
`create_app_store_version(..., release_type="MANUAL")` sets it at creation instead.

##### Phased release

```python
get_phased_release(version_id: str) -> Optional[Dict]
create_phased_release(version_id: str) -> Dict           # always INACTIVE
update_phased_release(phased_release_id: str, state: str) -> Dict   # ACTIVE, PAUSED, COMPLETE
delete_phased_release(phased_release_id: str) -> None    # only before the rollout starts
```

Each returns `id`, `state`, `start_date`, `current_day_number` and
`total_pause_duration`. `get_phased_release` returns `None` when the version has none.

##### find_build() / wait_for_build()

```python
find_build(app_id: str, version_string: str, build_number: str, platform: str = "IOS") -> Optional[Dict]
wait_for_build(app_id, version_string, build_number, *, timeout=2700.0, interval=60.0,
               platform="IOS", on_poll=None) -> Dict
```

`find_build` reads `GET /builds` filtered by app, marketing version, build number and
platform. It needs a key allowed to read `/builds`; a key that isn't gets
`PermissionError` with Apple's detail, never `None`. It returns `get_builds()`' fields plus
`version_string` and `uses_non_exempt_encryption`. A new upload takes a few minutes to be
listed.

`wait_for_build` polls until the build is `VALID` and returns it. Not listed yet or
`PROCESSING`: it waits `interval` seconds and polls again. `FAILED`, `INVALID` or expired:
`BuildProcessingError` at once. Past `timeout`: `BuildWaitTimeout`, saying "never listed"
or "still PROCESSING". `on_poll(build_or_none, elapsed_seconds)` is called after each poll.

##### get_version_build() / attach_build()

```python
get_version_build(version_id: str) -> Optional[Dict]   # id, build_number, processing_state, uploaded_date
attach_build(version_id: str, build_id: str) -> None
```

`GET /appStoreVersions/{id}/build`, and `PATCH /appStoreVersions/{id}/relationships/build`.

##### TestFlight beta groups

```python
get_beta_groups(app_id: str) -> List[Dict]   # id, name, is_internal, has_access_to_all_builds
get_beta_group_build_ids(group_id: str) -> Set[str]
add_build_to_beta_group(group_id: str, build_id: str) -> None
```

`GET /apps/{app_id}/betaGroups`, `GET /betaGroups/{id}/relationships/builds`, and
`POST /betaGroups/{id}/relationships/builds`. A group with access to all builds gets each
build without being asked.

```python
version = api.find_app_store_version("1134998522", "4.0.4")
if version is None:
    api.create_app_store_version("1134998522", "4.0.4", release_type="MANUAL")
    version = api.find_app_store_version("1134998522", "4.0.4")
elif version["release_type"] != "MANUAL":
    api.set_release_type(version["version_id"], "MANUAL")

build = api.wait_for_build("1134998522", "4.0.4", "2", timeout=2400)
internal = [g for g in api.get_beta_groups("1134998522") if g["is_internal"]]
if len(internal) == 1 and build["id"] not in api.get_beta_group_build_ids(internal[0]["id"]):
    api.add_build_to_beta_group(internal[0]["id"], build["id"])
if api.get_version_build(version["version_id"]) is None:
    api.attach_build(version["version_id"], build["id"])
```

#### Customer Review Methods

Read an app's written reviews and reply to them. Star-only ratings and the average
rating are not in this API, and a customer's review can't be removed through it. The
API key's role must be allowed to see reviews; replying needs a role allowed to respond
to reviews (Admin, App Manager or Customer Support).

##### get_customer_reviews()

```python
get_customer_reviews(
    app_id: str,
    rating: Optional[Union[int, List[int]]] = None,     # 1 to 5
    territory: Optional[Union[str, List[str]]] = None,  # "USA", "GBR", ...
    has_published_response: Optional[bool] = None,
    sort: str = "-createdDate",                          # createdDate, -rating, rating
    max_reviews: Optional[int] = None,
) -> List[Dict]
```

`GET /apps/{app_id}/customerReviews?include=response`, following pages until there are
none or `max_reviews` is reached. Without `max_reviews` every review is read, which for a
popular app can be many requests. Each review is:

```python
{
    "id": "00000000-...",
    "rating": 4,
    "title": "Great app",
    "body": "...",
    "reviewer_nickname": "someone",
    "created_date": "2026-11-30T10:00:00-08:00",
    "territory": "USA",
    "response": None,  # or a response dict, as below
}
```

`has_published_response=False` lists reviews with no published response; a response
still `PENDING_PUBLISH` does not count as published.

##### get_customer_review()

```python
get_customer_review(review_id: str) -> Dict
```

One review, as `get_customer_reviews` returns it.

##### Responses to reviews

```python
get_customer_review_response(review_id: str) -> Optional[Dict]
respond_to_customer_review(review_id: str, body: str) -> Dict
delete_customer_review_response(response_id: str) -> None
```

A response is `{"id", "body", "state", "last_modified_date", "review_id"}`. `state` is
`PENDING_PUBLISH` until it shows on the App Store, then `PUBLISHED`.

- `get_customer_review_response` reads `GET /customerReviews/{id}/response` and returns
  `None` when the review has no response.
- `respond_to_customer_review` sends `POST /customerReviewResponses`. A review has at
  most one response: Apple overwrites an existing one. It is never retried, so a failed
  call never posts twice. An empty `body` raises `ValidationError` without a request.
- `delete_customer_review_response` sends `DELETE /customerReviewResponses/{id}`. It
  takes the response's id (`review["response"]["id"]`), not the review's.

```python
unanswered = api.get_customer_reviews(
    "1134998522", rating=[1, 2], has_published_response=False, max_reviews=50
)
for review in unanswered:
    print(review["rating"], review["title"])

api.respond_to_customer_review(unanswered[0]["id"], "Sorry about that. Fixed in 4.0.5.")
```

---

### ReportProcessor

High-level report processor for comprehensive analytics.

#### Constructor

```python
ReportProcessor(api: AppStoreConnectAPI)
```

#### Methods

##### get_sales_summary()

```python
get_sales_summary(
    days: int = 30,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None
) -> Dict[str, Any]
```

Get a comprehensive sales summary for the specified period.

**Returns:** Dictionary containing:
- `summary`: Overall metrics (total_units, total_revenue, unique_apps, countries)
- `by_app`: Breakdown by app ID
- `by_country`: Breakdown by country
- `by_date`: Daily breakdown
- `top_performers`: Top apps and countries by various metrics

**Example:**
```python
processor = ReportProcessor(api)
summary = processor.get_sales_summary(days=30)
print(f"Total revenue: ${summary['summary']['total_revenue']:.2f}")
```

##### get_subscription_analysis()

```python
get_subscription_analysis(
    days: int = 30,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None
) -> Dict[str, Any]
```

Get subscription-specific analysis for the specified period.

##### compare_periods()

```python
compare_periods(
    current_days: int = 30,
    comparison_days: int = 30,
    gap_days: int = 0
) -> Dict[str, Any]
```

Compare two time periods for sales performance.

**Returns:** Dictionary with period definitions, changes (absolute and percentage), and full summaries

##### get_app_performance_ranking()

```python
get_app_performance_ranking(
    days: int = 30,
    metric: str = 'revenue'
) -> List[Dict[str, Any]]
```

Get apps ranked by performance metric.

**Parameters:**
- `metric`: 'revenue', 'units', or 'countries'

**Returns:** List of apps with rank, app_id, name, and metric values

##### export_summary_report()

```python
export_summary_report(
    output_path: str,
    days: int = 30,
    include_details: bool = True
) -> None
```

Export a comprehensive summary report to CSV.

---

### MetadataManager

High-level metadata manager for App Store Connect apps.

#### Constructor

```python
MetadataManager(api: AppStoreConnectAPI)
```

#### Methods

##### get_app_portfolio()

```python
get_app_portfolio(refresh_cache: bool = False) -> Dict[str, Dict[str, Any]]
```

Get comprehensive information about all apps in the account.

**Returns:** Dictionary mapping app IDs to app information including basic_info, metadata, editable_version

##### update_app_listing()

```python
update_app_listing(
    app_id: str,
    updates: Dict[str, Any],
    locale: str = "en-US",
    validate: bool = True
) -> Dict[str, bool]
```

Update app store listing with multiple fields.

**Parameters:**
- `updates`: Dictionary of field updates (name, subtitle, privacy_url, description, keywords, promotional_text)
- `validate`: Whether to validate inputs

**Returns:** Dictionary showing success/failure for each update

**Example:**
```python
manager = MetadataManager(api)
results = manager.update_app_listing(
    app_id='123456789',
    updates={
        'name': 'New App Name',
        'subtitle': 'Amazing App',
        'description': 'This app is incredible...'
    }
)
```

##### batch_update_apps()

```python
batch_update_apps(
    updates: Dict[str, Dict[str, Any]],
    locale: str = "en-US",
    continue_on_error: bool = True
) -> Dict[str, Dict[str, bool]]
```

Update multiple apps with different field updates.

##### standardize_app_names()

```python
standardize_app_names(
    app_ids: Optional[List[str]] = None,
    name_pattern: str = "{original_name}",
    locale: str = "en-US",
    dry_run: bool = True
) -> Dict[str, Dict[str, Any]]
```

Standardize app names across the portfolio.

**Parameters:**
- `name_pattern`: Pattern for new names (supports {original_name}, {bundle_id}, {app_id})
- `dry_run`: If True, only show what would be changed

##### prepare_version_releases()

```python
prepare_version_releases(
    app_versions: Dict[str, str],
    dry_run: bool = True
) -> Dict[str, Dict[str, Any]]
```

Prepare new versions for multiple apps.

##### get_localization_status()

```python
get_localization_status(
    app_ids: Optional[List[str]] = None
) -> Dict[str, Dict[str, Any]]
```

Get localization status for apps.

##### export_app_metadata()

```python
export_app_metadata(
    output_path: str,
    app_ids: Optional[List[str]] = None,
    include_versions: bool = True
) -> None
```

Export app metadata to CSV for analysis or backup.

---

## Utility Functions

### Validation Functions

All validation functions are available in the `utils` module:

```python
from appstore_connect.utils import (
    validate_app_id,
    validate_vendor_number,
    validate_locale,
    validate_version_string,
    normalize_date,
    get_date_range
)
```

### Data Processing Functions

```python
from appstore_connect.utils import (
    combine_dataframes,
    calculate_summary_metrics,
    format_currency,
    sanitize_app_name,
    chunk_list
)
```

---

## Exception Classes

### AppStoreConnectError
Base exception class for all App Store Connect API errors. For an HTTP error,
`status_code` is the response status and `errors` is Apple's `errors` list; the message
ends with Apple's `detail` when it sent one (1.2.0).

### ConflictError
Raised on 409: the request conflicts with the resource's current state (for example, a
version string that already exists, or a version that can't be edited now).

### BuildProcessingError
Raised by `wait_for_build` when the build is FAILED or INVALID, or has expired.

### BuildWaitTimeout
Raised by `wait_for_build` when the build isn't VALID before the timeout.

### AuthenticationError
Raised when authentication fails (401 status code).

### PermissionError
Raised when insufficient permissions for operation (403 status code).

### NotFoundError
Raised when requested resource is not found (404 status code).

### RateLimitError
Raised when rate limits are exceeded (429 status code).

### ValidationError
Raised when request validation fails.

---

## Convenience Functions

### create_report_processor()

```python
create_report_processor(
    key_id: str,
    issuer_id: str,
    private_key_path: str,
    vendor_number: str,
    app_ids: Optional[List[str]] = None
) -> ReportProcessor
```

Create a ReportProcessor with API client in one step.

### create_metadata_manager()

```python
create_metadata_manager(
    key_id: str,
    issuer_id: str,
    private_key_path: str,
    vendor_number: str
) -> MetadataManager
```

Create a MetadataManager with API client in one step.

---

## Constants and Enums

### Report Types
- `SALES`: Sales and download reports
- `SUBSCRIPTION`: Subscription status reports
- `SUBSCRIPTION_EVENT`: Subscription event reports
- `SUBSCRIBER`: Subscriber reports
- `FINANCIAL`: Financial reports

### Report Frequencies
- `DAILY`: Daily reports
- `WEEKLY`: Weekly reports (Sunday start)
- `MONTHLY`: Monthly reports
- `YEARLY`: Yearly reports

### Report Subtypes
- `SUMMARY`: Summary reports
- `DETAILED`: Detailed reports

### App Store States (Version)
- `PREPARE_FOR_SUBMISSION`: Version being prepared
- `WAITING_FOR_REVIEW`: Waiting for App Store review
- `IN_REVIEW`: Currently under review
- `READY_FOR_SALE`: Live on App Store
- `DEVELOPER_REJECTED`: Rejected by developer
- `REJECTED`: Rejected by Apple

States that allow editing: `PREPARE_FOR_SUBMISSION`, `WAITING_FOR_REVIEW`, `IN_REVIEW`, `DEVELOPER_REJECTED`, `REJECTED`

---

## Rate Limiting

The client automatically handles Apple's rate limiting (50 requests per hour) using exponential backoff. All API methods are decorated with rate limiting to ensure compliance.

## Error Handling

All methods include comprehensive error handling:
- Network errors are wrapped in `AppStoreConnectError`
- HTTP status codes are mapped to specific exception types
- Validation errors are caught before API calls when possible
- Detailed error messages include context and suggestions