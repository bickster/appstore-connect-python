"""
Tests for the build lookups: get_builds, get_app_store_version_builds and the
pagination helper they share.
"""

from unittest.mock import Mock, patch

import pytest

from appstore_connect.client import AppStoreConnectAPI, _sortable_timestamp
from appstore_connect.exceptions import AppStoreConnectError, PermissionError, ValidationError

APP_ID = "6760951765"
BASE = "https://api.appstoreconnect.apple.com/v1"


@pytest.fixture
def api():
    with patch("pathlib.Path.exists", return_value=True):
        client = AppStoreConnectAPI(
            key_id="KEY", issuer_id="ISSUER", private_key_path="/tmp/k.p8", vendor_number="1"
        )
    client._generate_token = Mock(return_value="token")
    return client


def response(body, status=200):
    r = Mock()
    r.status_code = status
    r.json.return_value = body
    return r


def build(build_id, number, uploaded, state="VALID", expired=False):
    return {
        "type": "builds",
        "id": build_id,
        "attributes": {
            "version": number,
            "uploadedDate": uploaded,
            "processingState": state,
            "expired": expired,
            "expirationDate": None,
            "minOsVersion": "17.0",
        },
    }


class TestGetBuilds:
    def test_reads_the_apps_builds_collection(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": []})) as req:
            assert api.get_builds(APP_ID) == []
        kwargs = req.call_args.kwargs
        assert kwargs["endpoint"] == f"/apps/{APP_ID}/builds"
        # /apps/{id}/builds answers 400 to include= and sort=.
        assert "include" not in kwargs["params"]
        assert "sort" not in kwargs["params"]
        assert kwargs["params"]["limit"] == 200

    def test_flattens_and_sorts_newest_upload_first_across_offsets(self, api):
        body = {
            "data": [
                build("a", "3", "2026-07-15T10:00:00-07:00"),
                # Later instant than "a" though it sorts earlier as a string.
                build("b", "1", "2026-07-15T09:30:00-08:00"),
                build("c", "10", "2026-11-10T14:02:11-08:00", expired=True),
                build("d", "9", None, state="PROCESSING"),
            ]
        }
        with patch.object(api, "_make_request", return_value=response(body)):
            builds = api.get_builds(APP_ID)
        assert [b["id"] for b in builds] == ["c", "b", "a", "d"]
        assert builds[0] == {
            "id": "c",
            "build_number": "10",
            "uploaded_date": "2026-11-10T14:02:11-08:00",
            "processing_state": "VALID",
            "expired": True,
            "expiration_date": None,
            "min_os_version": "17.0",
        }

    def test_follows_next_links_until_the_last_page(self, api):
        next_url = f"{BASE}/apps/{APP_ID}/builds?cursor=abc&limit=200"
        pages = [
            response(
                {"data": [build("a", "1", "2026-01-01T00:00:00Z")], "links": {"next": next_url}}
            ),
            response({"data": [build("b", "2", "2026-01-02T00:00:00Z")], "links": {}}),
        ]
        with patch.object(api, "_make_request", side_effect=pages) as req:
            builds = api.get_builds(APP_ID)
        assert [b["build_number"] for b in builds] == ["2", "1"]
        assert req.call_count == 2
        assert req.call_args_list[1].kwargs == {"method": "GET", "url": next_url}

    def test_permission_error_propagates(self, api):
        with patch("requests.request", return_value=response({}, status=403)):
            with pytest.raises(PermissionError):
                api.get_builds(APP_ID)

    def test_rejects_a_non_numeric_app_id_before_any_request(self, api):
        with patch.object(api, "_make_request") as req:
            with pytest.raises(ValidationError):
                api.get_builds("com.bickster.app")
        req.assert_not_called()

    def test_strips_whitespace_from_the_app_id(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": []})) as req:
            api.get_builds(f" {APP_ID} ")
        assert req.call_args.kwargs["endpoint"] == f"/apps/{APP_ID}/builds"


def version(
    version_id,
    string,
    created,
    build_id,
    state="READY_FOR_SALE",
    release_type="AFTER_APPROVAL",
    earliest=None,
    phased_id=None,
):
    return {
        "type": "appStoreVersions",
        "id": version_id,
        "attributes": {
            "versionString": string,
            "platform": "IOS",
            "appStoreState": state,
            "createdDate": created,
            "releaseType": release_type,
            "earliestReleaseDate": earliest,
        },
        "relationships": {
            "build": {"data": {"type": "builds", "id": build_id} if build_id else None},
            "appStoreVersionPhasedRelease": {
                "data": (
                    {"type": "appStoreVersionPhasedReleases", "id": phased_id}
                    if phased_id
                    else None
                )
            },
        },
    }


def phased(phased_id, start, state="COMPLETE"):
    return {
        "type": "appStoreVersionPhasedReleases",
        "id": phased_id,
        "attributes": {"phasedReleaseState": state, "startDate": start},
    }


class TestGetAppStoreVersionBuilds:
    def test_requests_versions_with_their_build(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": []})) as req:
            assert api.get_app_store_version_builds(APP_ID) == []
        kwargs = req.call_args.kwargs
        assert kwargs["endpoint"] == f"/apps/{APP_ID}/appStoreVersions"
        assert kwargs["params"]["include"] == "build,appStoreVersionPhasedRelease"
        # A relationship is only returned when the sparse fieldset names it.
        fields = kwargs["params"]["fields[appStoreVersions]"].split(",")
        assert {"build", "appStoreVersionPhasedRelease", "releaseType"} <= set(fields)
        assert {"earliestReleaseDate"} <= set(fields)
        assert kwargs["params"]["fields[builds]"] == "version,uploadedDate"
        assert (
            kwargs["params"]["fields[appStoreVersionPhasedReleases]"]
            == "phasedReleaseState,startDate"
        )

    def test_joins_each_version_to_its_build_newest_version_first(self, api):
        body = {
            "data": [
                version("v133", "1.3.3", "2026-11-07T09:00:00-08:00", "b10"),
                version("v134", "1.3.4", "2026-11-16T20:00:00-08:00", "b1"),
                version(
                    "v135", "1.3.5", "2026-11-29T08:00:00-08:00", None, "PREPARE_FOR_SUBMISSION"
                ),
            ],
            "included": [
                build("b10", "10", "2026-11-10T14:02:11-08:00"),
                build("b1", "1", "2026-11-16T20:30:00-08:00"),
            ],
        }
        with patch.object(api, "_make_request", return_value=response(body)):
            versions = api.get_app_store_version_builds(APP_ID)
        assert [(v["version_string"], v["build_number"]) for v in versions] == [
            ("1.3.5", None),
            ("1.3.4", "1"),
            ("1.3.3", "10"),
        ]
        assert versions[2] == {
            "version_id": "v133",
            "version_string": "1.3.3",
            "platform": "IOS",
            "app_store_state": "READY_FOR_SALE",
            "created_date": "2026-11-07T09:00:00-08:00",
            "build_id": "b10",
            "build_number": "10",
            "build_uploaded_date": "2026-11-10T14:02:11-08:00",
            "release_type": "AFTER_APPROVAL",
            "earliest_release_date": None,
            "phased_release_state": None,
            "phased_release_start_date": None,
            "release_date": None,
            "release_date_source": None,
        }
        assert versions[0]["build_id"] is None

    def test_collects_included_builds_from_every_page(self, api):
        next_url = f"{BASE}/apps/{APP_ID}/appStoreVersions?cursor=x"
        pages = [
            response(
                {
                    "data": [version("v1", "1.0", "2026-01-01T00:00:00Z", "b2")],
                    "links": {"next": next_url},
                }
            ),
            response(
                {
                    "data": [version("v2", "1.1", "2026-02-01T00:00:00Z", "b1")],
                    "included": [build("b2", "2", None), build("b1", "1", None)],
                }
            ),
        ]
        with patch.object(api, "_make_request", side_effect=pages):
            versions = api.get_app_store_version_builds(APP_ID)
        assert {v["version_string"]: v["build_number"] for v in versions} == {
            "1.0": "2",
            "1.1": "1",
        }


class TestSortableTimestamp:
    def test_orders_by_instant_not_by_string(self):
        assert _sortable_timestamp("2026-07-15T09:30:00-08:00") > _sortable_timestamp(
            "2026-07-15T10:00:00-07:00"
        )

    def test_accepts_z_suffix(self):
        assert _sortable_timestamp("2026-01-01T00:00:00Z") == _sortable_timestamp(
            "2026-01-01T00:00:00+00:00"
        )

    @pytest.mark.parametrize("value", [None, "", "not a date"])
    def test_missing_or_bad_values_sort_last(self, value):
        assert _sortable_timestamp(value) == float("-inf")


class TestReleaseDate:
    """release_date: phased release start, else a released SCHEDULED version's date."""

    def fetch(self, api, data, included=()):
        body = {"data": data, "included": list(included)}
        with patch.object(api, "_make_request", return_value=response(body)):
            return {v["version_string"]: v for v in api.get_app_store_version_builds(APP_ID)}

    def test_phased_release_start_wins_over_the_scheduled_date(self, api):
        versions = self.fetch(
            api,
            [
                version(
                    "v134",
                    "1.3.4",
                    "2026-11-16T19:22:08-08:00",
                    None,
                    release_type="SCHEDULED",
                    earliest="2026-11-19T16:00:00-08:00",
                    phased_id="p1",
                )
            ],
            [phased("p1", "2026-11-20T00:01:51Z")],
        )
        v = versions["1.3.4"]
        assert v["release_date"] == "2026-11-20T00:01:51Z"
        assert v["release_date_source"] == "phased_release"
        assert v["release_type"] == "SCHEDULED"
        assert v["earliest_release_date"] == "2026-11-19T16:00:00-08:00"
        assert v["phased_release_state"] == "COMPLETE"
        assert v["phased_release_start_date"] == "2026-11-20T00:01:51Z"

    def test_released_scheduled_version_without_phased_release_uses_its_date(self, api):
        versions = self.fetch(
            api,
            [
                version(
                    "v127",
                    "1.2.7",
                    "2026-09-03T10:00:00-07:00",
                    None,
                    release_type="SCHEDULED",
                    earliest="2026-09-06T17:00:00-07:00",
                )
            ],
        )
        assert versions["1.2.7"]["release_date"] == "2026-09-06T17:00:00-07:00"
        assert versions["1.2.7"]["release_date_source"] == "scheduled"

    def test_unreleased_scheduled_version_has_no_release_date(self, api):
        versions = self.fetch(
            api,
            [
                version(
                    "v135",
                    "1.3.5",
                    "2026-11-29T08:00:00-08:00",
                    None,
                    state="WAITING_FOR_REVIEW",
                    release_type="SCHEDULED",
                    earliest="2026-12-05T09:00:00-08:00",
                )
            ],
        )
        assert versions["1.3.5"]["release_date"] is None
        assert versions["1.3.5"]["release_date_source"] is None
        assert versions["1.3.5"]["earliest_release_date"] == "2026-12-05T09:00:00-08:00"

    def test_phased_release_not_started_has_no_release_date(self, api):
        versions = self.fetch(
            api,
            [
                version(
                    "v116",
                    "1.1.6",
                    "2026-06-08T10:00:00-07:00",
                    None,
                    release_type="MANUAL",
                    phased_id="p2",
                )
            ],
            [phased("p2", None)],
        )
        v = versions["1.1.6"]
        assert v["phased_release_state"] == "COMPLETE"
        assert v["release_date"] is None
        assert v["release_date_source"] is None

    def test_phased_release_and_build_with_the_same_id_do_not_collide(self, api):
        versions = self.fetch(
            api,
            [version("v1", "1.0", "2026-01-01T00:00:00Z", "same", phased_id="same")],
            [build("same", "7", None), phased("same", "2026-01-03T00:00:00Z")],
        )
        assert versions["1.0"]["build_number"] == "7"
        assert versions["1.0"]["release_date"] == "2026-01-03T00:00:00Z"


class TestGetAllPagesGuards:
    def test_a_repeated_next_link_stops_with_an_error(self, api):
        loop = f"{BASE}/apps/{APP_ID}/builds?cursor=abc"
        page = response({"data": [build("a", "1", None)], "links": {"next": loop}})
        with patch.object(api, "_make_request", return_value=page) as req:
            with pytest.raises(AppStoreConnectError, match="repeated"):
                api.get_builds(APP_ID)
        # The first page, then the next link once; the repeat is refused, not fetched.
        assert req.call_count == 2

    def test_a_next_link_to_another_host_is_refused(self, api):
        page = response({"data": [], "links": {"next": "https://example.com/v1/builds?cursor=x"}})
        with patch.object(api, "_make_request", return_value=page) as req:
            with pytest.raises(AppStoreConnectError, match="api.appstoreconnect.apple.com"):
                api.get_builds(APP_ID)
        assert req.call_count == 1


class TestSortableTimestampFormats:
    @pytest.mark.parametrize(
        "value",
        [
            "2026-12-02T17:14:30.12-08:00",
            "2026-12-02T17:14:30.1234567-08:00",
            "2026-12-02T17:14:30-0800",
            "2026-12-03T01:14:30.120Z",
        ],
    )
    def test_other_iso_forms_still_sort_by_instant(self, value):
        assert _sortable_timestamp(value) == pytest.approx(
            _sortable_timestamp("2026-12-03T01:14:30+00:00"), abs=1
        )
