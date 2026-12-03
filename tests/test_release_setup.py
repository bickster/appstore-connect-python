"""
Tests for the release-setup methods: versions and release type, phased release,
build lookup and wait, attaching a build, and TestFlight beta groups.
"""

from unittest.mock import Mock, patch

import pytest

from appstore_connect.client import AppStoreConnectAPI
from appstore_connect.exceptions import (
    AppStoreConnectError,
    NotFoundError,
    ValidationError,
)

APP_ID = "1134998522"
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
    r.headers = {}
    r.json.return_value = body
    return r


def version(
    version_id,
    version_string,
    platform="IOS",
    state="PREPARE_FOR_SUBMISSION",
    release_type="AFTER_APPROVAL",
    build_id=None,
    app_version_state="use state",
):
    attributes = {
        "versionString": version_string,
        "platform": platform,
        "appStoreState": state,
        "releaseType": release_type,
        "earliestReleaseDate": None,
    }
    if app_version_state == "use state":
        attributes["appVersionState"] = state
    elif app_version_state is not None:
        attributes["appVersionState"] = app_version_state
    return {
        "type": "appStoreVersions",
        "id": version_id,
        "attributes": attributes,
        "relationships": {
            "build": {"data": {"type": "builds", "id": build_id} if build_id else None}
        },
    }


class TestFindAppStoreVersion:
    def test_find_matches_version_and_platform_exactly(self, api):
        body = {
            "data": [
                version("v-mac", "4.0.4", "MAC_OS"),
                version("v-ios", "4.0.4", "IOS", build_id="b2"),
                version("v-old", "4.0.40", "IOS"),
            ]
        }
        with patch.object(api, "_make_request", return_value=response(body)) as req:
            found = api.find_app_store_version(APP_ID, "4.0.4")
        assert found == {
            "version_id": "v-ios",
            "version_string": "4.0.4",
            "platform": "IOS",
            "state": "PREPARE_FOR_SUBMISSION",
            "app_store_state": "PREPARE_FOR_SUBMISSION",
            "release_type": "AFTER_APPROVAL",
            "earliest_release_date": None,
            "build_id": "b2",
        }
        kwargs = req.call_args.kwargs
        assert kwargs["endpoint"] == f"/apps/{APP_ID}/appStoreVersions"
        assert kwargs["params"]["filter[versionString]"] == "4.0.4"
        assert kwargs["params"]["filter[platform]"] == "IOS"

    def test_find_returns_none_when_absent(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": []})):
            assert api.find_app_store_version(APP_ID, "4.0.5") is None

    def test_state_prefers_appVersionState(self, api):
        newer = version("v", "4.0.4", state="PREPARE_FOR_SUBMISSION", app_version_state="ACCEPTED")
        older = version("v", "4.0.4", state="DEVELOPER_REJECTED", app_version_state=None)
        with patch.object(api, "_make_request", return_value=response({"data": [newer]})):
            assert api.find_app_store_version(APP_ID, "4.0.4")["state"] == "ACCEPTED"
        with patch.object(api, "_make_request", return_value=response({"data": [older]})):
            assert api.find_app_store_version(APP_ID, "4.0.4")["state"] == "DEVELOPER_REJECTED"

    def test_find_validates_the_app_id(self, api):
        with pytest.raises(ValidationError):
            api.find_app_store_version("not-an-id", "4.0.4")

    def test_get_app_store_version_reads_one(self, api):
        with patch.object(
            api, "_make_request", return_value=response({"data": version("v", "4.0.4")})
        ) as req:
            assert api.get_app_store_version("v")["version_id"] == "v"
        assert req.call_args.kwargs["endpoint"] == "/appStoreVersions/v"


class TestReleaseType:
    def test_set_release_type_manual_sends_one_patch(self, api):
        answer = response({"data": version("v", "4.0.4", release_type="MANUAL")})
        with patch.object(api, "_make_request", return_value=answer) as req:
            result = api.set_release_type("v", "MANUAL")
        assert req.call_count == 1
        kwargs = req.call_args.kwargs
        assert kwargs["method"] == "PATCH"
        assert kwargs["endpoint"] == "/appStoreVersions/v"
        assert kwargs["data"] == {
            "data": {"type": "appStoreVersions", "id": "v", "attributes": {"releaseType": "MANUAL"}}
        }
        assert result["release_type"] == "MANUAL"

    def test_scheduled_sends_the_date(self, api):
        answer = response({"data": version("v", "4.0.4", release_type="SCHEDULED")})
        with patch.object(api, "_make_request", return_value=answer) as req:
            api.set_release_type("v", "SCHEDULED", "2026-12-10T08:00:00-08:00")
        assert req.call_args.kwargs["data"]["data"]["attributes"] == {
            "releaseType": "SCHEDULED",
            "earliestReleaseDate": "2026-12-10T08:00:00-08:00",
        }

    @pytest.mark.parametrize(
        "args",
        [("LATER",), ("SCHEDULED",), ("MANUAL", "2026-12-10T08:00:00-08:00")],
    )
    def test_set_release_type_rejects_bad_input_without_a_request(self, api, args):
        with patch.object(api, "_make_request") as req:
            with pytest.raises(ValidationError):
                api.set_release_type("v", *args)
        req.assert_not_called()

    def test_create_with_release_type_sets_it_in_the_post(self, api):
        created = response({"data": version("v", "4.0.5", release_type="MANUAL")}, 201)
        with patch.object(api, "_make_request", return_value=created) as req:
            api.create_app_store_version(APP_ID, "4.0.5", release_type="MANUAL")
        assert req.call_args.kwargs["data"]["data"]["attributes"] == {
            "platform": "IOS",
            "versionString": "4.0.5",
            "releaseType": "MANUAL",
        }

    def test_create_without_release_type_is_unchanged(self, api):
        created = response({"data": version("v", "4.0.5")}, 201)
        with patch.object(api, "_make_request", return_value=created) as req:
            api.create_app_store_version(APP_ID, "4.0.5")
        assert "releaseType" not in req.call_args.kwargs["data"]["data"]["attributes"]

    def test_create_rejects_an_unknown_release_type(self, api):
        with patch.object(api, "_make_request") as req:
            with pytest.raises(ValidationError):
                api.create_app_store_version(APP_ID, "4.0.5", release_type="SOON")
        req.assert_not_called()


def phased(phased_id="p1", state="INACTIVE"):
    return {
        "type": "appStoreVersionPhasedReleases",
        "id": phased_id,
        "attributes": {
            "phasedReleaseState": state,
            "startDate": None,
            "currentDayNumber": None,
            "totalPauseDuration": 0,
        },
    }


class TestPhasedRelease:
    @pytest.mark.parametrize("answer", ["null data", "404"])
    def test_no_phased_release_is_none(self, api, answer):
        if answer == "404":
            effect = NotFoundError("Requested resource not found", status_code=404)
            patcher = patch.object(api, "_make_request", side_effect=effect)
        else:
            patcher = patch.object(api, "_make_request", return_value=response({"data": None}))
        with patcher as req:
            assert api.get_phased_release("v") is None
        assert (
            req.call_args.kwargs["endpoint"] == "/appStoreVersions/v/appStoreVersionPhasedRelease"
        )

    def test_phased_release_fields(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": phased()})):
            assert api.get_phased_release("v") == {
                "id": "p1",
                "state": "INACTIVE",
                "start_date": None,
                "current_day_number": None,
                "total_pause_duration": 0,
            }

    def test_create_is_inactive_and_linked_to_the_version(self, api):
        with patch.object(
            api, "_make_request", return_value=response({"data": phased()}, 201)
        ) as req:
            created = api.create_phased_release("v")
        kwargs = req.call_args.kwargs
        assert kwargs["method"] == "POST"
        assert kwargs["endpoint"] == "/appStoreVersionPhasedReleases"
        assert kwargs["data"] == {
            "data": {
                "type": "appStoreVersionPhasedReleases",
                "attributes": {"phasedReleaseState": "INACTIVE"},
                "relationships": {
                    "appStoreVersion": {"data": {"type": "appStoreVersions", "id": "v"}}
                },
            }
        }
        assert created["state"] == "INACTIVE"

    def test_update_sends_the_state(self, api):
        with patch.object(
            api, "_make_request", return_value=response({"data": phased(state="PAUSED")})
        ) as req:
            assert api.update_phased_release("p1", "PAUSED")["state"] == "PAUSED"
        assert req.call_args.kwargs["method"] == "PATCH"
        assert req.call_args.kwargs["endpoint"] == "/appStoreVersionPhasedReleases/p1"

    def test_update_refuses_inactive(self, api):
        with patch.object(api, "_make_request") as req:
            with pytest.raises(ValidationError):
                api.update_phased_release("p1", "INACTIVE")
        req.assert_not_called()

    def test_delete_sends_delete_and_returns_none_on_204(self, api):
        with patch.object(api, "_make_request", return_value=response(None, 204)) as req:
            assert api.delete_phased_release("p1") is None
        assert req.call_args.kwargs["method"] == "DELETE"
        assert req.call_args.kwargs["endpoint"] == "/appStoreVersionPhasedReleases/p1"

    def test_a_write_is_not_retried_on_500(self, api):
        with patch("requests.request", return_value=response({"errors": []}, 500)) as raw:
            with pytest.raises(AppStoreConnectError):
                api.create_phased_release("v")
        assert raw.call_count == 1
