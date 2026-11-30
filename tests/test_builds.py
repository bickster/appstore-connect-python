"""
Tests for the build lookups: get_builds, get_app_store_version_builds and the
pagination helper they share.
"""

from unittest.mock import Mock, patch

import pytest

from appstore_connect.client import AppStoreConnectAPI, _sortable_timestamp
from appstore_connect.exceptions import PermissionError, ValidationError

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


def version(version_id, string, created, build_id, state="READY_FOR_SALE"):
    return {
        "type": "appStoreVersions",
        "id": version_id,
        "attributes": {
            "versionString": string,
            "platform": "IOS",
            "appStoreState": state,
            "createdDate": created,
        },
        "relationships": {
            "build": {"data": {"type": "builds", "id": build_id} if build_id else None}
        },
    }


class TestGetAppStoreVersionBuilds:
    def test_requests_versions_with_their_build(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": []})) as req:
            assert api.get_app_store_version_builds(APP_ID) == []
        kwargs = req.call_args.kwargs
        assert kwargs["endpoint"] == f"/apps/{APP_ID}/appStoreVersions"
        assert kwargs["params"]["include"] == "build"
        assert "build" in kwargs["params"]["fields[appStoreVersions]"].split(",")
        assert kwargs["params"]["fields[builds]"] == "version,uploadedDate"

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
