# Release Setup Endpoints Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give `apple-appstore-connect-client` what an app's release step needs after a build is uploaded: a version's
release type, its phased release, a build found by version and build number (and waited on until it is processed), a build
attached to a version, and a build added to a TestFlight beta group. Make `pandas` optional to import, so a CI install can
skip it.

**Architecture:** New methods on `AppStoreConnectAPI` in `src/appstore_connect/client.py`, next to the build lookups of PR
#3, using its `_get_all_pages` helper. Each read returns plain dicts with snake_case keys, as `get_builds` does. Each write
is a single request that is never retried. Two constructor changes let a CI job use the client without a vendor number or a
key file. Errors carry Apple's own error detail. `pandas` is imported only where reports need it.

**Tech Stack:** Python 3.8 to 3.12 (CI matrix), `requests`, `PyJWT`, pytest with `unittest.mock`, black/flake8/mypy at the
versions `.github/workflows/test.yml` pins.

**Spec:** This plan carries its own decisions (below). The first caller is MyFitnessSync's App Store Connect setup:
`Bickster-LLC/myfitnesssync`, `docs/superpowers/specs/2026-12-02-app-store-connect-setup-design.md`.

## Why

MyFitnessSync's release workflow uploads a build; everything after that in App Store Connect (version, What's New, Manually
release, phased release, attaching the build, internal TestFlight) is done by hand today. The release step will use this
package rather than a third-party tool (Chris's choice), so the package needs the endpoints. Submitting for review and
releasing stay manual, so this plan adds no method that submits or releases a version.

Chris's answers (December 2) confirm the scope: the MyFitnessSync setup automates every step above ("Do everything you
listed before"), so every method in Tasks 3 to 7 is used. The app has one internal TestFlight group, which the caller picks
from `get_beta_groups` by `is_internal`, so no lookup by name is added. The key's role is still unknown ("Tell me if you
need a different key"): Task 9's read-only live check shows which reads the key allows, and a 403 there is reported to Chris
as a key-role finding.

## Decisions

1. **Build on PR #3.** The implementation branch starts from `claude/builds-endpoint` (or from `main` once #3 is merged) and
   reuses `_get_all_pages`, `_sortable_timestamp` and `validate_app_id`. It does not change `get_builds` or
   `get_app_store_version_builds`. The worktree `~/Projects/appstore-connect-python-builds` is not touched.
2. **Build lookup uses `GET /builds` with filters.** `/apps/{id}/builds` can't filter or include the marketing version (PR
   #3), so `find_build` reads `GET /builds?filter[app]=&filter[preReleaseVersion.version]=&filter[version]=`. MyFitnessSync's
   key reads that path today (its preflight check, `check-app-store-build.sh`); the Bickster key in PR #3 is refused it with
   403. A 403 is raised with Apple's detail, never turned into "not found", because "not found" means "keep waiting".
3. **Writes are never retried**, as today (`max_retries` applies to GET only). An ambiguous failure of a POST or PATCH may
   have landed; the caller re-reads before trying again.
4. **No submit, release, or version delete methods.** `update_phased_release` exists for completeness of the phased-release
   resource (pause, resume, complete are Chris's actions in the App Store Connect UI or a future tool); the MyFitnessSync
   setup script does not call it.
5. **`vendor_number` becomes optional** and **a PEM string can replace the key file** (`private_key=`). A release job then
   needs no vendor number and never writes the key to disk. Both are keyword additions; every existing call keeps working.
   Report methods raise `ValidationError` when `vendor_number` is missing.
6. **Apple's error detail is kept.** Every `AppStoreConnectError` raised for an HTTP error gets `status_code` and `errors`
   (Apple's `errors` list), and its message ends with Apple's `detail`. A new `ConflictError` subclass is raised for 409
   (for example, a version string that already exists, or a state that refuses the change). Existing `except` clauses still
   match, since the classes are unchanged or subclasses.
7. **`pandas`: lazy import now, optional dependency in 2.0.** In 1.2.0 nothing imports `pandas` at module load; report code
   imports it when called and, if it is missing, raises `ImportError` naming `pip install
   apple-appstore-connect-client[reports]`. A new `reports` extra lists `pandas>=2.0.0`. `pandas` stays in the default
   dependencies through 1.x, because dropping it is a breaking change for anyone who relies on it coming along (bickster-hq
   pins 1.1.0 and uses the reports). A CI install that wants it light installs from a hash-locked requirements file with
   `--no-deps`, listing only `requests`, `PyJWT`, `cryptography`, `python-dateutil`, `ratelimit` and their dependencies.
   Moving `pandas` out of the defaults is a 2.0.0 decision, not part of this plan.
8. **Release as 1.2.0** with `./release.sh 1.2.0` (Chris), after PR #3 and this work are merged.

## Global Constraints

- Backward compatible: no existing method's signature, return value or exception class changes, except that error messages
  gain Apple's detail.
- Every new public method: type hints, a docstring with the endpoint it reads or writes, `Raises:` section, tests in
  `tests/`, an entry in `docs/API_REFERENCE.md`, and a line under `## [Unreleased]` in `CHANGELOG.md`.
- Returned dicts use snake_case keys, as `get_builds` does.
- App IDs go through `validate_app_id`. Other IDs are passed through as given.
- Coverage stays at or above 80% (README badge; `pytest` fails under 70).
- Checks before each commit: `python -m black --check src/appstore_connect tests`,
  `python -m flake8 src/appstore_connect tests --max-line-length=100 --extend-ignore=E203,W503`,
  `python -m mypy src/appstore_connect`, `python -m pytest`.
- No credentials, key IDs or app IDs other than placeholders in code, tests or docs. Test app ID: `"1134998522"` is
  MyFitnessSync's public Apple ID and may be used.

## Review Focus

1. **A key that can't read `/builds`**: `find_build` raises `PermissionError` carrying Apple's detail, not `None`. Otherwise
   `wait_for_build` waits its whole timeout on a permission problem. Test in Task 5.
2. **No phased release yet**: Apple answers `GET /appStoreVersions/{id}/appStoreVersionPhasedRelease` with `data: null` (or
   404 on some keys); both return `None`. Test in Task 4.
3. **Version filter matches too much**: `filter[versionString]=4.0.4` with another platform's version, or Apple ignoring the
   filter. `find_app_store_version` matches `versionString` and `platform` exactly on the client side. Test in Task 3.
4. **A write that fails with 5xx**: one request only, then the error. Test in Task 6.
5. **A build listed, then expired or failed**: `wait_for_build` stops at once on `FAILED`, `INVALID` or `expired: true` with
   `BuildProcessingError`, and its timeout message says whether the build was never listed or still processing. Test in Task 5.

---

### Task 1: Credentials for a CI job

**Files:**
- Modify: `src/appstore_connect/client.py` (`__init__`, `_load_private_key`, the report methods' entry points)
- Test: `tests/test_client_auth.py`

**Interfaces:**
- Produces: `AppStoreConnectAPI(key_id: str, issuer_id: str, private_key_path: Optional[Union[str, Path]] = None,
  vendor_number: Optional[str] = None, app_ids=None, max_retries=3, backoff_factor=1.0, timeout=30.0, max_retry_wait=60.0,
  *, private_key: Optional[str] = None)`. Exactly one of `private_key_path` and `private_key` is required.

- [ ] **Step 1: Write the failing tests**

```python
def test_pem_string_replaces_key_file(pem):          # pem: a throwaway P-256 key made in the fixture
    api = AppStoreConnectAPI("KEY", "ISSUER", private_key=pem)
    assert jwt.get_unverified_header(api._generate_token())["kid"] == "KEY"

def test_key_file_and_pem_together_is_refused(pem):
    with pytest.raises(ValidationError, match="private_key_path or private_key, not both"):
        AppStoreConnectAPI("KEY", "ISSUER", "/tmp/k.p8", private_key=pem)

def test_no_key_at_all_is_refused():
    with pytest.raises(ValidationError, match="private_key_path or private_key"):
        AppStoreConnectAPI("KEY", "ISSUER")

def test_vendor_number_is_optional_until_a_report_is_asked_for(pem):
    api = AppStoreConnectAPI("KEY", "ISSUER", private_key=pem)
    with pytest.raises(ValidationError, match="vendor_number"):
        api.get_sales_report(date(2026, 12, 1))

def test_positional_calls_still_work(tmp_key_file):
    api = AppStoreConnectAPI("KEY", "ISSUER", tmp_key_file, "123")
    assert api.vendor_number == "123"
```

- [ ] **Step 2: Run them and see them fail**

Run: `python -m pytest tests/test_client_auth.py -v -k "pem or vendor_number or positional or no_key"`
Expected: FAIL (`TypeError: unexpected keyword argument 'private_key'`, and the missing-vendor case raises at construction).

- [ ] **Step 3: Implement.** `_load_private_key` returns `private_key` when set. The vendor-number check moves to one
  private guard, `_require_vendor_number() -> str`, called first by `_request_sales_report`, `get_report_bytes` and
  `get_financial_report`. The file-exists check runs only for `private_key_path`.

- [ ] **Step 4: Run the whole suite.** Run: `python -m pytest`. Expected: PASS, including every existing auth test.

- [ ] **Step 5: Commit.** `git commit -m "Allow a PEM string instead of a key file; make vendor_number optional"`

### Task 2: Apple's error detail on every HTTP error, and `ConflictError`

**Files:**
- Modify: `src/appstore_connect/exceptions.py`, `src/appstore_connect/client.py` (`_make_request_raw`, status mapping),
  `src/appstore_connect/__init__.py` (export `ConflictError`, `BuildProcessingError`, `BuildWaitTimeout`)
- Test: `tests/test_client_errors.py`

**Interfaces:**
- Produces: `AppStoreConnectError(message: str, status_code: Optional[int] = None, errors: Optional[List[Dict]] = None)`
  with attributes `status_code` and `errors`; `class ConflictError(AppStoreConnectError)` for 409;
  `class BuildProcessingError(AppStoreConnectError)` and `class BuildWaitTimeout(AppStoreConnectError)` (used in Task 5).

- [ ] **Step 1: Write the failing tests**

```python
def test_403_keeps_apples_detail(api):
    body = {"errors": [{"status": "403", "code": "FORBIDDEN_ERROR",
                        "detail": "The API key in use does not allow this request"}]}
    with patch("requests.request", return_value=response(body, 403)):
        with pytest.raises(PermissionError) as caught:
            api._make_request_raw("GET", endpoint="/builds")
    assert "does not allow this request" in str(caught.value)
    assert caught.value.status_code == 403
    assert caught.value.errors[0]["code"] == "FORBIDDEN_ERROR"

def test_409_is_a_conflict(api):
    body = {"errors": [{"status": "409", "code": "ENTITY_ERROR.ATTRIBUTE.INVALID.DUPLICATE",
                        "detail": "You cannot create a new version of the App in the current state."}]}
    with patch("requests.request", return_value=response(body, 409)):
        with pytest.raises(ConflictError, match="current state"):
            api._make_request_raw("POST", endpoint="/appStoreVersions", data={})

def test_body_that_is_not_json_still_raises_the_mapped_class(api):   # 404 with an HTML body
```

- [ ] **Step 2: Run and see them fail.** Run: `python -m pytest tests/test_client_errors.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** One helper `_error_from_response(response) -> AppStoreConnectError` builds the class (401
  Authentication, 403 Permission, 404 NotFound, 409 Conflict, 429 RateLimit, other 4xx/5xx base class) and the message
  (`"<existing message>: <detail>"`, detail omitted when the body has none). The message never includes request headers or
  the request body.
- [ ] **Step 4: Run the whole suite.** Expected: PASS. Existing tests that match the old messages still match, because the
  old text is the message's prefix.
- [ ] **Step 5: Commit.** `git commit -m "Keep Apple's error detail on HTTP errors; add ConflictError"`

### Task 3: Find a version; set its release type

**Files:**
- Modify: `src/appstore_connect/client.py` (App Store Version Methods section)
- Test: `tests/test_release_setup.py` (new; the fixture and `response()` helper copied from `tests/test_builds.py`)

**Interfaces:**
- Produces:
  - `RELEASE_TYPES = frozenset({"MANUAL", "AFTER_APPROVAL", "SCHEDULED"})`
  - `find_app_store_version(app_id: str, version_string: str, platform: str = "IOS") -> Optional[Dict[str, Any]]`.
    Reads `GET /apps/{app_id}/appStoreVersions` with `filter[versionString]`, `filter[platform]`, `include=build`, all pages.
    Returns `{"version_id", "version_string", "platform", "state", "app_store_state", "release_type",
    "earliest_release_date", "build_id"}`. `state` is `appVersionState`, falling back to `appStoreState` when Apple sends
    only the older field.
  - `get_app_store_version(version_id: str) -> Dict[str, Any]`: `GET /appStoreVersions/{id}?include=build`, same dict.
  - `set_release_type(version_id: str, release_type: str, earliest_release_date: Optional[str] = None) -> Dict[str, Any]`:
    `PATCH /appStoreVersions/{id}` with `releaseType` (and `earliestReleaseDate` for SCHEDULED, required then and refused
    otherwise); returns the version dict from the response.
  - `create_app_store_version(app_id, version_string, platform="IOS", *, release_type: Optional[str] = None)`: the existing
    method gains a keyword that sets `releaseType` in the same POST. Its return value is unchanged.

- [ ] **Step 1: Write the failing tests**

```python
def test_find_matches_version_and_platform_exactly(api):
    body = {"data": [version("v-mac", "4.0.4", "MAC_OS"), version("v-ios", "4.0.4", "IOS"),
                     version("v-old", "4.0.40", "IOS")]}
    with patch.object(api, "_make_request", return_value=response(body)) as req:
        found = api.find_app_store_version("1134998522", "4.0.4")
    assert found["version_id"] == "v-ios"
    params = req.call_args.kwargs["params"]
    assert params["filter[versionString]"] == "4.0.4" and params["filter[platform]"] == "IOS"

def test_find_returns_none_when_absent(api): ...

def test_state_prefers_appVersionState(api):
    # attributes: appStoreState "PREPARE_FOR_SUBMISSION", appVersionState "PREPARE_FOR_SUBMISSION" -> state set;
    # only appStoreState "DEVELOPER_REJECTED" -> state == "DEVELOPER_REJECTED"

def test_set_release_type_manual_sends_one_patch(api):
    with patch.object(api, "_make_request", return_value=response({"data": version("v", "4.0.4", "IOS")})) as req:
        api.set_release_type("v", "MANUAL")
    assert req.call_args.kwargs["method"] == "PATCH"
    assert req.call_args.kwargs["data"]["data"]["attributes"] == {"releaseType": "MANUAL"}

def test_set_release_type_rejects_unknown_and_scheduled_without_date(api):   # ValidationError, no request

def test_create_with_release_type_sets_it_in_the_post(api):
    # data.attributes == {"platform": "IOS", "versionString": "4.0.5", "releaseType": "MANUAL"}
```

- [ ] **Step 2: Run and see them fail.** Run: `python -m pytest tests/test_release_setup.py -v`. Expected: FAIL (no such method).
- [ ] **Step 3: Implement** the four methods with the signatures above.
- [ ] **Step 4: Run the whole suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "Find an App Store version; read and set its release type"`

### Task 4: Phased release

**Files:**
- Modify: `src/appstore_connect/client.py` (new "Phased Release Methods" section)
- Test: `tests/test_release_setup.py`

**Interfaces:**
- Produces:
  - `get_phased_release(version_id: str) -> Optional[Dict[str, Any]]`:
    `GET /appStoreVersions/{id}/appStoreVersionPhasedRelease`. Returns `{"id", "state", "start_date",
    "current_day_number", "total_pause_duration"}`, or `None` when Apple answers `data: null` or 404.
  - `create_phased_release(version_id: str) -> Dict[str, Any]`: `POST /appStoreVersionPhasedReleases` with
    `phasedReleaseState: "INACTIVE"` and the `appStoreVersion` relationship. Always INACTIVE: it starts when the version is
    released.
  - `update_phased_release(phased_release_id: str, state: str) -> Dict[str, Any]`: `PATCH
    /appStoreVersionPhasedReleases/{id}`; `state` in `{"ACTIVE", "PAUSED", "COMPLETE"}`, else `ValidationError`.
  - `delete_phased_release(phased_release_id: str) -> None`: `DELETE /appStoreVersionPhasedReleases/{id}`, expects 204.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("answer", [response({"data": None}), NotFoundError("Requested resource not found")])
def test_no_phased_release_is_none(api, answer): ...           # returns None either way

def test_phased_release_fields(api):
    # attributes {"phasedReleaseState": "INACTIVE", "startDate": None, "currentDayNumber": None, "totalPauseDuration": 0}
    # -> {"id": "p1", "state": "INACTIVE", "start_date": None, "current_day_number": None, "total_pause_duration": 0}

def test_create_is_inactive_and_linked_to_the_version(api):
    # POST body: data.type == "appStoreVersionPhasedReleases", attributes == {"phasedReleaseState": "INACTIVE"},
    # relationships.appStoreVersion.data == {"type": "appStoreVersions", "id": "v"}

def test_update_refuses_inactive(api):                          # ValidationError, no request
def test_delete_sends_delete_and_returns_none_on_204(api): ...
```

- [ ] **Step 2: Run and see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement** the four methods.
- [ ] **Step 4: Run the whole suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "Read, create, update and delete a version's phased release"`

### Task 5: Find a build by version and build number; wait for processing

**Files:**
- Modify: `src/appstore_connect/client.py` (Build Methods section of PR #3; module-level `_monotonic = time.monotonic`
  beside `_sleep`, so tests skip real waits)
- Test: `tests/test_release_setup.py`

**Interfaces:**
- Consumes: `_get_all_pages` (PR #3), `BuildProcessingError`, `BuildWaitTimeout` (Task 2).
- Produces:
  - `find_build(app_id: str, version_string: str, build_number: str, platform: str = "IOS") -> Optional[Dict[str, Any]]`:
    `GET /builds` with `filter[app]`, `filter[preReleaseVersion.version]`, `filter[version]`,
    `filter[preReleaseVersion.platform]`, `fields[builds]=version,uploadedDate,processingState,expired,expirationDate,
    minOsVersion,usesNonExemptEncryption`, `limit=200`. Returns `get_builds`' dict plus `"version_string"` and
    `"uses_non_exempt_encryption"`; `None` when no build matches exactly; `AppStoreConnectError` if more than one does.
  - `wait_for_build(app_id: str, version_string: str, build_number: str, *, timeout: float = 2700.0, interval: float = 60.0,
    platform: str = "IOS", on_poll: Optional[Callable[[Optional[Dict[str, Any]], float], None]] = None) -> Dict[str, Any]`.
    Polls `find_build` until `processing_state == "VALID"` and `expired` is false, then returns the build. Not listed or
    `PROCESSING`: waits `interval` and polls again. `FAILED`, `INVALID` or `expired: true`: `BuildProcessingError` at once.
    Past `timeout`: `BuildWaitTimeout` whose message says "never listed" or "still PROCESSING". `on_poll(build_or_none,
    elapsed_seconds)` is called after each poll. Any other exception (403 included) propagates at once.

- [ ] **Step 1: Write the failing tests**

```python
def test_find_build_filters_by_version_and_number(api):
    with patch.object(api, "_make_request", return_value=response({"data": [build("b2", "2", T1)]})) as req:
        found = api.find_build("1134998522", "4.0.4", "2")
    params = req.call_args.kwargs["params"]
    assert params["filter[preReleaseVersion.version]"] == "4.0.4" and params["filter[version]"] == "2"
    assert found["id"] == "b2" and found["version_string"] == "4.0.4"

def test_find_build_403_raises_with_detail(api):              # PermissionError, never None
def test_find_build_ignores_a_non_exact_number(api):          # Apple returns "20" for "2" -> None

def test_wait_returns_once_valid(api, monkeypatch):
    # find_build answers None, then PROCESSING, then VALID; sleeps recorded; returns the VALID build; on_poll called 3 times

def test_wait_stops_on_failed_or_expired(api, monkeypatch):   # BuildProcessingError after one poll
def test_wait_times_out_with_never_listed(api, monkeypatch):  # fake clock; BuildWaitTimeout, "never listed" in message
def test_wait_times_out_with_still_processing(api, monkeypatch)
def test_wait_does_not_swallow_permission_error(api, monkeypatch)
```

- [ ] **Step 2: Run and see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement** both methods. `wait_for_build` measures time with `_monotonic()` and sleeps with `_sleep()`,
  never longer than the time left.
- [ ] **Step 4: Run the whole suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "Find a build by version and build number; wait for processing"`

### Task 6: Attach a build to a version

**Files:**
- Modify: `src/appstore_connect/client.py`
- Test: `tests/test_release_setup.py`

**Interfaces:**
- Produces:
  - `get_version_build(version_id: str) -> Optional[Dict[str, Any]]`: `GET /appStoreVersions/{id}/build`, returns
    `{"id", "build_number", "processing_state", "uploaded_date"}` or `None` for `data: null`.
  - `attach_build(version_id: str, build_id: str) -> None`: `PATCH /appStoreVersions/{id}/relationships/build` with
    `{"data": {"type": "builds", "id": build_id}}`; Apple answers 204.

- [ ] **Step 1: Write the failing tests**

```python
def test_attach_sends_the_relationship_patch(api):
    with patch.object(api, "_make_request", return_value=response(None, 204)) as req:
        api.attach_build("v", "b2")
    assert req.call_args.kwargs["endpoint"] == "/appStoreVersions/v/relationships/build"
    assert req.call_args.kwargs["data"] == {"data": {"type": "builds", "id": "b2"}}

def test_attach_is_not_retried_on_500(api):
    with patch("requests.request", return_value=response({"errors": []}, 500)) as raw:
        with pytest.raises(AppStoreConnectError):
            api.attach_build("v", "b2")
    assert raw.call_count == 1

def test_no_build_attached_is_none(api): ...
```

- [ ] **Step 2: Run and see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement** both methods.
- [ ] **Step 4: Run the whole suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "Read and attach a version's build"`

### Task 7: Beta groups

**Files:**
- Modify: `src/appstore_connect/client.py` (new "TestFlight Methods" section)
- Test: `tests/test_release_setup.py`

**Interfaces:**
- Produces:
  - `get_beta_groups(app_id: str) -> List[Dict[str, Any]]`: `GET /apps/{app_id}/betaGroups`, all pages, `fields[betaGroups]=
    name,isInternalGroup,hasAccessToAllBuilds`. Returns `{"id", "name", "is_internal", "has_access_to_all_builds"}` per
    group, in Apple's order. App-scoped, for the reason PR #3 found with builds.
  - `get_beta_group_build_ids(group_id: str) -> Set[str]`: `GET /betaGroups/{id}/relationships/builds`, all pages.
  - `add_build_to_beta_group(group_id: str, build_id: str) -> None`: `POST /betaGroups/{id}/relationships/builds` with
    `{"data": [{"type": "builds", "id": build_id}]}`; Apple answers 204.

- [ ] **Step 1: Write the failing tests**

```python
def test_groups_are_flattened(api):
    # data: [{"id": "g1", "attributes": {"name": "Internal", "isInternalGroup": True, "hasAccessToAllBuilds": False}}]
    # -> [{"id": "g1", "name": "Internal", "is_internal": True, "has_access_to_all_builds": False}]

def test_group_build_ids_follow_pages(api): ...               # two pages of linkage -> {"b1", "b2", "b3"}

def test_add_build_posts_the_linkage(api):
    # endpoint "/betaGroups/g1/relationships/builds", method "POST", data {"data": [{"type": "builds", "id": "b2"}]}
```

- [ ] **Step 2: Run and see them fail.** Expected: FAIL.
- [ ] **Step 3: Implement** the three methods.
- [ ] **Step 4: Run the whole suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `git commit -m "List beta groups and add a build to one"`

### Task 8: Import without `pandas`; `reports` extra

**Files:**
- Create: `src/appstore_connect/_optional.py` with `require_pandas() -> ModuleType`
- Modify: `src/appstore_connect/client.py`, `utils.py`, `reports.py`, `metadata.py` (`import pandas as pd` only under
  `TYPE_CHECKING` at module level, `pd = require_pandas()` inside each function that uses it; `from __future__ import
  annotations` where annotations name `pd.DataFrame`), `pyproject.toml` and `setup.py` (extra `reports = ["pandas>=2.0.0"]`;
  `pandas` stays in the default dependencies), `README.md` (one line under Installation)
- Test: `tests/test_optional_pandas.py`

**Interfaces:**
- Produces: `require_pandas()` raising `ImportError("pandas is needed for reports: pip install
  apple-appstore-connect-client[reports]")` when `pandas` can't be imported.

- [ ] **Step 1: Write the failing tests.** Each runs a fresh interpreter, so the test process's own `pandas` doesn't hide
  the import:

```python
BLOCK = "import sys; sys.modules['pandas'] = None; "

def run(code):
    return subprocess.run([sys.executable, "-c", BLOCK + code], capture_output=True, text=True)

def test_package_imports_and_client_builds_without_pandas():
    result = run("import appstore_connect; from appstore_connect import AppStoreConnectAPI; print('ok')")
    assert result.returncode == 0 and "ok" in result.stdout

def test_a_report_without_pandas_names_the_extra():
    # The code builds a client from a throwaway PEM string with vendor_number="1", replaces
    # _make_request with a stub returning a gzipped one-line TSV, and calls get_sales_report.
    result = run(SALES_REPORT_WITH_STUB_TRANSPORT)
    assert "apple-appstore-connect-client[reports]" in result.stderr
```

- [ ] **Step 2: Run and see them fail.** Run: `python -m pytest tests/test_optional_pandas.py -v`. Expected: FAIL
  (`ImportError` at `import appstore_connect`).
- [ ] **Step 3: Implement** as listed under Files.
- [ ] **Step 4: Run the whole suite and the lint set.** Expected: PASS; mypy clean with `pandas-stubs` installed.
- [ ] **Step 5: Commit.** `git commit -m "Import pandas only where reports need it; add the reports extra"`

### Task 9: Docs, changelog, read-only live check, PR

**Files:**
- Modify: `docs/API_REFERENCE.md` (a "Release setup" section: every method from Tasks 3 to 7, with the endpoint and a
  short example), `CHANGELOG.md` (`## [Unreleased]`: Added, Changed), `README.md` (a short "Release setup" example:
  find version, set MANUAL, wait for the build, attach, add to the internal group)
- Create: `examples/release_setup_readonly.py`: reads only. Prints the version found, its state and release type, its
  phased release, the build found and its processing state, and the beta groups. Credentials from the environment, as the
  other examples do; `--app-id`, `--version`, `--build` arguments.

- [ ] **Step 1: Write the docs and the example.**
- [ ] **Step 2: Run the full check set** (Global Constraints). Expected: all clean, coverage at or above 80%.
- [ ] **Step 3: Read-only live check (Chris's key, on the Mac).** Run `python examples/release_setup_readonly.py --app-id
  1134998522 --version 4.0.4 --build 2` with the MyFitnessSync key. Expected: version 4.0.4 found with its state; build 2
  VALID; exactly one internal beta group listed. Record what ran in the PR. A 403 on any read is a finding about the key's
  role, reported to Chris as such ("the setup needs a different key"), not a test failure. No write runs live in this plan: writes are proven by the unit tests, then by the
  MyFitnessSync setup's own dry run and first supervised apply.
- [ ] **Step 4: Commit, push, open the PR** against `main` (or against `claude/builds-endpoint` while #3 is open, saying
  so), titled "Release setup: versions, phased release, builds, beta groups; optional pandas import". The PR lists the
  methods, the decisions above, the checks run and the live check's result.
- [ ] **Step 5: Release, after merge (Chris):** update `CHANGELOG.md`'s heading to `## [1.2.0] - <date>`, then
  `./release.sh 1.2.0`. Check PyPI shows 1.2.0 and `pip install apple-appstore-connect-client==1.2.0` works in a clean venv.
