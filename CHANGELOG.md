# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.4.1] - 2026-12-14

### Fixed
- Sales, subscription, subscription-event, subscriber, and financial reports
  preserve strings such as `NA` (Namibia), `N/A`, `None`, and `null` as text
  instead of converting them to NaN. Empty fields still parse as NaN, single
  spaces are preserved, and numeric columns still infer numeric types.

## [1.4.0] - 2026-12-09

### Added
- Read-only App Store review submissions via `get_review_submissions` and
  `get_app_store_version_review_submission`, including the submission date and
  version item state.

## [1.3.0] - 2026-12-06

### Added
- Customer reviews: `get_customer_reviews` (filter by rating, territory and whether a
  response is published; sort by date or rating; `max_reviews` to stop paging early),
  `get_customer_review`, `get_customer_review_response`, `respond_to_customer_review`
  (creates or overwrites your response; never retried) and
  `delete_customer_review_response`.

## [1.2.0] - 2026-12-02

### Upgrading: behavior changes
- `get_editable_version(app_id, platform="IOS")` returns only a version of that platform
  in a state Apple lets you edit (PREPARE_FOR_SUBMISSION, DEVELOPER_REJECTED, REJECTED,
  METADATA_REJECTED). It **no longer returns a version waiting for review or in review**,
  and it no longer returns another platform's version. Callers that relied on getting an
  in-review version get `None`, and `update_app_description`, `update_app_keywords` and
  `update_promotional_text` then raise `ValidationError` ("No editable version found").
- `get_app_store_versions()` returns `{"data": [...], "included": [...]}` across every
  page, newest version first. Apple's `links` and `meta` are no longer passed through.
- HTTP error messages now end with Apple's own `detail` (the old text is still the start
  of the message), and the exceptions carry `status_code` and `errors`. A 409 raises
  `ConflictError`, a subclass of `AppStoreConnectError`, where it used to raise
  `AppStoreConnectError` itself.
- `vendor_number` is optional: a client without one is created, and the sales, financial
  and subscription reports raise `ValidationError` when it is missing. An empty
  `vendor_number` used to fail at construction.

### Added
- Release setup, for a release step after a build is uploaded (no method submits or
  releases a version; writes are never retried):
  - `find_app_store_version`, `get_app_store_version`, `set_release_type`, and a
    `release_type=` keyword on `create_app_store_version`.
  - `get_phased_release`, `create_phased_release` (always INACTIVE),
    `update_phased_release` (ACTIVE, PAUSED, COMPLETE) and `delete_phased_release`.
  - `find_build` (by marketing version and build number, through `GET /builds`; a key
    refused that path gets `PermissionError`, never `None`) and `wait_for_build` (polls
    until VALID; `BuildProcessingError` on FAILED, INVALID or expired; `BuildWaitTimeout`
    saying "never listed" or "still PROCESSING").
  - `get_version_build` and `attach_build`.
  - `get_beta_groups`, `get_beta_group_build_ids` and `add_build_to_beta_group`.
- `AppStoreConnectAPI(private_key=...)`: the key's PEM text instead of a file.
- Exceptions `ConflictError`, `BuildProcessingError` and `BuildWaitTimeout`, exported from
  the package.
- A `reports` extra (`pandas>=2.0.0`). Nothing imports pandas at module load any more;
  a report without pandas raises `ImportError` naming
  `apple-appstore-connect-client[reports]`. pandas stays a default dependency in 1.x.
- `examples/release_setup_readonly.py`: a read-only look at a version, its phased release,
  a build and the beta groups.
- `get_builds(app_id)`: every build uploaded for an app (build number, upload date,
  processing state, expiry), newest upload first, from `GET /apps/{id}/builds` with all
  pages followed. It works with API keys that are refused `GET /builds`.
- `get_app_store_version_builds(app_id)`: each App Store version with the build attached
  to it (e.g. `1.3.3` -> build `10`) and its release date, newest first, from
  `GET /apps/{id}/appStoreVersions?include=build,appStoreVersionPhasedRelease`.
  `release_date` is the phased release start when there is one, else a released
  SCHEDULED version's `earliestReleaseDate`; `release_date_source` says which, and both
  are `None` when Apple's API has no date (released on approval or by hand without a
  phased release). The raw `release_type`, `earliest_release_date`,
  `phased_release_state` and `phased_release_start_date` are returned too.

### Fixed
- `get_app_store_versions()` called `GET /appStoreVersions?filter[app]=...`, which Apple
  refuses for every key (403 "does not allow 'GET_COLLECTION'"), so it always raised
  `PermissionError`. It now reads `GET /apps/{id}/appStoreVersions`, follows every page
  and returns the versions newest first (`createdDate`), since callers such as
  `get_current_metadata()` take `data[0]` as the latest version. The result is
  `{"data": [...], "included": [...]}`; Apple's `links` and `meta` are no longer passed
  through.
- `get_editable_version(app_id, platform="IOS")` now picks only a version of the given
  platform in a state Apple lets you edit: PREPARE_FOR_SUBMISSION, DEVELOPER_REJECTED,
  REJECTED or METADATA_REJECTED (`EDITABLE_APP_STORE_STATES`). It used to count
  WAITING_FOR_REVIEW and IN_REVIEW, which Apple refuses to edit, and to ignore the
  platform. The description, keyword and promotional-text updates that use it follow.

### Changed
- Paged reads stop with `AppStoreConnectError` if Apple's `links.next` leaves
  `https://api.appstoreconnect.apple.com/` (the bearer token would go with it) or repeats
  a page already followed.
- Timestamps are compared as instants whatever their fraction length or offset form
  (`Z`, `+HH:MM`, `+HHMM`), on every supported Python version.

## [1.1.0] - 2026-11-28

### Added
- Transport retries in `_make_request_raw` for GET requests: connection errors (including
  `ConnectionResetError` / "Connection aborted"), connect and read timeouts, bodies cut off
  mid-read (`ChunkedEncodingError`), and HTTP 429/500/502/503/504 are retried with
  exponential backoff and jitter. `Retry-After` (seconds or HTTP-date) is honoured on 429
  and 503. 401/403/404 and other 4xx responses, and non-GET requests, are never retried.
  Each retry is logged at WARNING with the retry number, error and wait.
- New `AppStoreConnectAPI` constructor arguments: `max_retries=3` (`0` disables retries),
  `backoff_factor=1.0`, `timeout=30.0` and `max_retry_wait=60.0`.
- `get_report_bytes(report_date, report_type, report_subtype, frequency, version)`: the
  gunzipped report as bytes, unfiltered and untyped, raising on any non-200 or bad gzip.
  Supports SALES (1_1) and SUBSCRIPTION / SUBSCRIPTION_EVENT / SUBSCRIBER (1_4).
- `get_sales_report()` keyword-only options: `dtype` (passed to `pandas.read_csv`, so
  `dtype=str` keeps values like `"0.70"` as text), `apply_app_filter` (default `True`;
  `False` returns every row), and `version`.

### Changed
- When retries run out, the same exceptions are raised as in 1.0.5, so callers see no API
  change. A request that used to fail at once on a transient error may now take a few
  seconds longer before failing; pass `max_retries=0` for the old behaviour.

## [1.0.5] - 2025-01-16

### Fixed
- **CRITICAL**: Fixed package build configuration to include Python source files
- Previous versions (1.0.0-1.0.4) were missing actual code files on PyPI
- Fixed setup.py package discovery and MANIFEST.in paths
- Verified wheel and source distribution now contain all necessary Python modules

## [1.0.4] - 2025-01-16

### Fixed
- Corrected all GitHub repository URLs from chrisbick/appstore-connect-client to bickster/appstore-connect-python
- Updated PyPI package metadata to point to correct GitHub repository
- Fixed documentation links to use correct repository URL

## [1.0.3] - 2025-01-16

### Fixed
- Added proper permissions (contents: write) to GitHub Actions workflow for release creation
- Release script now correctly updates pyproject.toml python_version field

### Changed
- Test release to verify complete automated release pipeline

## [1.0.2] - 2025-01-16

### Added
- Automatic GitHub release creation in CI/CD pipeline
- Changelog validation in release script
- Support for pyproject.toml version updates

### Changed
- Updated release script to check for CHANGELOG.md entry before proceeding
- Enhanced GitHub Actions workflow to create releases with changelog notes
- Updated RELEASE_GUIDE.md to reflect automated release process

### Fixed
- GitHub Actions workflow now properly triggers on version tags

## [1.0.1] - 2025-01-16

### Fixed
- Added PYPI_API_TOKEN secret to GitHub repository for automated PyPI deployment
- Re-release to ensure proper PyPI publication through GitHub Actions

## [1.0.0] - 2025-01-16

### Added
- Production-ready release with stable API
- Complete type annotations with mypy strict mode compliance
- Full GitHub Actions CI/CD pipeline with automated PyPI deployment
- Comprehensive test coverage (80%+) with all tests passing
- Type stubs for all dependencies (types-requests, pandas-stubs)

### Changed
- Updated development workflow to use `python3 -m` for all tool execution
- Enhanced build script with `--no-upload` option for local builds
- Improved documentation with consistent command examples

### Fixed
- All mypy type checking errors resolved
- GitHub Actions configuration properly installs type stubs
- Black formatting compliance across entire codebase
- Flake8 linting issues completely resolved

### Note
This is the first stable 1.0 release, marking the library as production-ready with:
- Stable API that will follow semantic versioning
- Comprehensive test suite ensuring reliability
- Full type safety with mypy strict mode
- Automated CI/CD for quality assurance
- Complete documentation and examples

## [0.3.0] - 2025-01-15

### Changed
- **BREAKING**: Fixed Apple API rate limit from 50/hour to actual 3500/hour
- Optimized batch operations with new context manager for temporary caching
- Improved integration test handling with proper timeout management
- Enhanced error handling for permission errors (403) in tests

### Fixed
- Fixed integration test timeouts by correcting rate limiter configuration
- Fixed all flake8 linting issues across the codebase
- Fixed unused imports and variables
- Fixed f-strings without placeholders
- Fixed bare except statements
- Fixed None comparison issues
- Removed backward compatibility code from tests
- Updated test assertions to match actual implementation behavior

### Added
- Batch operation context manager for MetadataManager to optimize API calls
- Automatic cache invalidation after batch operations
- pytest-timeout for better test timeout management
- Comprehensive test coverage improvements

### Improved
- Code quality with complete flake8 compliance
- Test reliability with proper error handling
- Performance for batch metadata operations
- Documentation in CLAUDE.md with helpful commands

## [0.2.0] - 2025-01-15

### Changed
- **BREAKING**: Renamed package from `appstore-connect-client` to `apple-appstore-connect-client` for PyPI uniqueness
- Major project restructuring to use src/ directory layout
- Modernized project structure following Python best practices

### Added
- Comprehensive integration tests
- Test fixtures and conftest.py for better test organization
- Additional test coverage for edge cases

### Fixed
- StopIteration error in metadata permission tests
- Various test assertion failures
- Release script to use python3 -m for all commands

## [0.1.0] - 2025-01-15

### Added

#### Core API Client
- `AppStoreConnectAPI` class for direct App Store Connect API access
- JWT ES256 authentication with automatic token refresh
- Built-in rate limiting (50 requests/hour) with exponential backoff
- Comprehensive error handling with specific exception types

#### Sales Reporting
- `get_sales_report()` - Fetch daily, weekly, monthly, yearly sales reports
- `get_subscription_report()` - Subscription status and metrics
- `get_subscription_event_report()` - Subscription lifecycle events
- `get_financial_report()` - Financial and revenue data
- `fetch_multiple_days()` - Optimized bulk data fetching with smart frequency selection

#### App Metadata Management
- `get_apps()` - List all apps in account
- `get_current_metadata()` - Comprehensive app metadata retrieval
- `update_app_name()` - Update app store name (always available)
- `update_app_subtitle()` - Update app subtitle (always available)
- `update_privacy_url()` - Update privacy policy URL (always available)
- `update_app_description()` - Update app description (requires editable version)
- `update_app_keywords()` - Update keywords (requires editable version)
- `update_promotional_text()` - Update promotional text (requires editable version)
- `create_app_store_version()` - Create new app versions
- `get_editable_version()` - Find versions available for editing

#### Advanced Analytics (ReportProcessor)
- `get_sales_summary()` - Comprehensive sales analytics with breakdowns
- `get_subscription_analysis()` - Subscription metrics and event analysis
- `compare_periods()` - Period-over-period performance comparison
- `get_app_performance_ranking()` - App ranking by revenue, units, or countries
- `export_summary_report()` - Export analytics to CSV

#### Portfolio Management (MetadataManager)
- `get_app_portfolio()` - Complete portfolio overview with caching
- `update_app_listing()` - Multi-field app store listing updates
- `batch_update_apps()` - Update multiple apps simultaneously
- `standardize_app_names()` - Bulk app name standardization
- `prepare_version_releases()` - Batch version creation
- `get_localization_status()` - Localization analysis across portfolio
- `export_app_metadata()` - Portfolio data export to CSV

#### Utility Functions
- Comprehensive validation functions for all input types
- Date handling and normalization utilities
- String sanitization and formatting helpers
- DataFrame combination and processing utilities
- Currency formatting and display functions

#### Exception Handling
- `AppStoreConnectError` - Base exception for all API errors
- `AuthenticationError` - Authentication failures (401)
- `PermissionError` - Insufficient permissions (403)
- `NotFoundError` - Resource not found (404)
- `RateLimitError` - Rate limit exceeded (429)
- `ValidationError` - Input validation failures

#### Testing & Quality
- Comprehensive test suite with 80%+ coverage
- Unit tests for all major components
- Mock-based testing for API interactions
- Validation and error handling tests
- pytest configuration with coverage reporting

#### Documentation
- Complete API reference documentation
- Getting started guide with examples
- Troubleshooting guide for common issues
- Multiple usage examples covering all features
- Integration examples showing migration paths

#### Developer Experience
- Convenient factory functions (`create_report_processor`, `create_metadata_manager`)
- Type hints throughout the codebase
- Detailed docstrings for all public methods
- Clear error messages with actionable suggestions
- Consistent naming conventions and patterns

### Features by Use Case

#### For App Store Analytics Teams
- Period comparison and trend analysis
- App performance ranking and benchmarking
- Revenue and subscription analytics
- Top performer identification
- Export capabilities for further analysis

#### For App Store Optimization Teams
- Batch metadata management across portfolios
- Localization status tracking
- App store listing optimization workflows
- Version management and release preparation
- Portfolio analysis and optimization insights

#### For Development Teams
- Direct API access with comprehensive error handling
- Backward compatibility with existing implementations
- Smart data fetching with optimized API usage
- Extensible architecture for custom workflows
- Integration examples and migration guides

### Technical Specifications

#### Requirements
- Python 3.7+
- pandas >= 2.0.0
- requests >= 2.31.0
- PyJWT >= 2.8.0
- cryptography >= 41.0.0
- python-dateutil >= 2.8.0
- ratelimit >= 2.2.1

#### API Compatibility
- App Store Connect API v1
- Sales Reports API versions 1_1 and 1_4
- Subscription Events API version 1_4
- Financial Reports API
- App Metadata Management API

#### Rate Limiting
- Automatic handling of Apple's 50 requests/hour limit
- Exponential backoff for rate limit errors
- Smart frequency selection to minimize API calls
- Bulk operations to reduce request count

### Installation Methods

#### Standard Installation
```bash
pip install appstore-connect-client
```

#### Development Installation
```bash
pip install appstore-connect-client[dev]
```

#### From Source
```bash
git clone https://github.com/bickster/appstore-connect-python.git
cd appstore-connect-client
pip install -e .[dev]
```

### Migration Support

#### From BicksterAppStoreSales
- Drop-in replacement for existing `AppStoreConnectAPI` usage
- Same method signatures for core reporting functions
- Enhanced functionality with additional features
- Migration guide and compatibility examples

#### From Custom Implementations
- Standard REST API patterns
- Comprehensive documentation for method mapping
- Examples showing equivalent functionality
- Gradual migration path with coexistence support

### Backward Compatibility

- All core sales reporting methods maintain same signatures
- Enhanced methods are additive, not breaking
- Optional parameters with sensible defaults
- Clear deprecation path for any future changes

### Performance Optimizations

- Smart frequency selection for date ranges
- Automatic DataFrame filtering and processing
- Memory-efficient data handling for large datasets
- Caching for metadata operations
- Batch operations to minimize API calls

### Security Features

- Secure JWT token handling with automatic refresh
- No credential storage in memory longer than necessary
- Input validation to prevent injection attacks
- HTTPS-only communication with Apple APIs
- Comprehensive error handling without credential leakage