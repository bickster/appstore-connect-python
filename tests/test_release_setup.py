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


def review_submission(submission_id, submitted_date, state="COMPLETE"):
    return {
        "type": "reviewSubmissions",
        "id": submission_id,
        "attributes": {"submittedDate": submitted_date, "state": state, "platform": "IOS"},
    }


def review_item(relationship, resource_type, resource_id, state):
    return {
        "type": "reviewSubmissionItems",
        "attributes": {"state": state},
        "relationships": {relationship: {"data": {"type": resource_type, "id": resource_id}}},
    }


class TestReviewSubmissions:
    def test_list_filters_and_sorts_across_pages(self, api):
        url = f"{BASE}/apps/{APP_ID}/reviewSubmissions?cursor=2"
        earlier = "2026-12-02T03:00:00Z"
        later = "2026-12-01T22:00:00-08:00"
        pages = [
            response({"data": [review_submission("earlier", earlier)], "links": {"next": url}}),
            response({"data": [{"id": "undated"}, review_submission("later", later)]}),
        ]
        with patch.object(api, "_make_request", side_effect=pages) as req:
            submissions = api.get_review_submissions(APP_ID, platform="IOS", state="COMPLETE")
        assert submissions == [
            {"id": "later", "submitted_date": later, "state": "COMPLETE", "platform": "IOS"},
            {"id": "earlier", "submitted_date": earlier, "state": "COMPLETE", "platform": "IOS"},
            {"id": "undated", "submitted_date": None, "state": None, "platform": None},
        ]
        assert req.call_args_list[0].kwargs == {
            "method": "GET",
            "endpoint": f"/apps/{APP_ID}/reviewSubmissions",
            "params": {"limit": 200, "filter[platform]": "IOS", "filter[state]": "COMPLETE"},
        }
        req.assert_called_with(method="GET", url=url)

    def test_list_empty(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": []})):
            assert api.get_review_submissions(APP_ID) == []

    @pytest.fixture
    def version_response(self):
        item = version("v1", "4.0.4")
        item["relationships"]["app"] = {"data": {"type": "apps", "id": APP_ID}}
        return response({"data": item})

    def test_version_uses_most_recent_matching_submission(self, api, version_response):
        submitted = "2026-12-02T03:00:00Z"
        item_page = f"{BASE}/reviewSubmissions/resubmitted/items?cursor=2"
        pages = [
            version_response,
            response(
                {
                    "data": [
                        review_submission("rejected", "2026-12-01T03:00:00Z", "UNRESOLVED_ISSUES"),
                        review_submission("resubmitted", submitted, "UNRESOLVED_ISSUES"),
                        review_submission("event", "2026-12-03T03:00:00Z"),
                    ]
                }
            ),
            response({"data": [review_item("appEvent", "appEvents", "v1", "APPROVED")]}),
            response(
                {
                    "data": [
                        review_item(
                            "appCustomProductPageVersion",
                            "appCustomProductPageVersions",
                            "v1",
                            "REJECTED",
                        )
                    ],
                    "links": {"next": item_page},
                }
            ),
            response(
                {"data": [review_item("appStoreVersion", "appStoreVersions", "v1", "ACCEPTED")]}
            ),
        ]
        with patch.object(api, "_make_request", side_effect=pages) as req:
            submission = api.get_app_store_version_review_submission("v1")
        assert submission == {
            "id": "resubmitted",
            "state": "UNRESOLVED_ISSUES",
            "submitted_date": submitted,
            "platform": "IOS",
            "item_state": "ACCEPTED",
        }
        assert req.call_args_list[0].kwargs == {
            "method": "GET",
            "endpoint": "/appStoreVersions/v1",
            "params": {"include": "app"},
        }
        assert req.call_args_list[3].kwargs == {
            "method": "GET",
            "endpoint": "/reviewSubmissions/resubmitted/items",
            "params": {"include": "appStoreVersion", "limit": 200},
        }
        req.assert_called_with(method="GET", url=item_page)

    @pytest.mark.parametrize(
        "submissions",
        [
            [],
            [review_submission("draft", None, "READY_FOR_REVIEW")],
            [review_submission("other", "2026-12-02T03:00:00Z")],
        ],
    )
    def test_version_without_submitted_match(self, api, version_response, submissions):
        pages = [version_response, response({"data": submissions})]
        if submissions and submissions[0]["id"] == "other":
            pages.append(
                response(
                    {
                        "data": [
                            review_item("appStoreVersion", "appStoreVersions", "v2", "REJECTED")
                        ],
                    }
                )
            )
        with patch.object(api, "_make_request", side_effect=pages) as req:
            assert api.get_app_store_version_review_submission("v1") is None
        assert req.call_count == len(pages)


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
        # Leaving SCHEDULED must not keep a stale date, so it is cleared explicitly.
        assert kwargs["data"] == {
            "data": {
                "type": "appStoreVersions",
                "id": "v",
                "attributes": {"releaseType": "MANUAL", "earliestReleaseDate": None},
            }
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


def build_item(build_id, number, state="VALID", expired=False, encryption=False):
    return {
        "type": "builds",
        "id": build_id,
        "attributes": {
            "version": number,
            "uploadedDate": "2026-12-02T17:14:30-08:00",
            "processingState": state,
            "expired": expired,
            "expirationDate": "2027-03-02T17:14:30-08:00",
            "minOsVersion": "15.0",
            "usesNonExemptEncryption": encryption,
        },
    }


class FakeClock:
    """A monotonic clock that moves only when the code under test sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock():
    fake = FakeClock()
    with patch("appstore_connect.client._monotonic", fake.monotonic), patch(
        "appstore_connect.client._sleep", fake.sleep
    ):
        yield fake


class TestFindBuild:
    def test_find_build_filters_by_version_and_number(self, api):
        body = {"data": [build_item("b2", "2")]}
        with patch.object(api, "_make_request", return_value=response(body)) as req:
            found = api.find_build(APP_ID, "4.0.4", "2")
        kwargs = req.call_args.kwargs
        assert kwargs["endpoint"] == "/builds"
        params = kwargs["params"]
        assert params["filter[app]"] == APP_ID
        assert params["filter[preReleaseVersion.version]"] == "4.0.4"
        assert params["filter[version]"] == "2"
        assert params["filter[preReleaseVersion.platform]"] == "IOS"
        assert "usesNonExemptEncryption" in params["fields[builds]"]
        assert found == {
            "id": "b2",
            "build_number": "2",
            "version_string": "4.0.4",
            "uploaded_date": "2026-12-02T17:14:30-08:00",
            "processing_state": "VALID",
            "expired": False,
            "expiration_date": "2027-03-02T17:14:30-08:00",
            "min_os_version": "15.0",
            "uses_non_exempt_encryption": False,
        }

    def test_find_build_403_raises_with_detail(self, api):
        from appstore_connect.exceptions import PermissionError as AscPermissionError

        refused = AscPermissionError(
            "Insufficient permissions for this operation: "
            "The API key in use does not allow this request",
            status_code=403,
        )
        with patch.object(api, "_make_request", side_effect=refused):
            with pytest.raises(AscPermissionError, match="does not allow this request"):
                api.find_build(APP_ID, "4.0.4", "2")

    def test_find_build_ignores_a_non_exact_number(self, api):
        with patch.object(
            api, "_make_request", return_value=response({"data": [build_item("b20", "20")]})
        ):
            assert api.find_build(APP_ID, "4.0.4", "2") is None

    def test_two_exact_matches_is_an_error(self, api):
        body = {"data": [build_item("a", "2"), build_item("b", "2")]}
        with patch.object(api, "_make_request", return_value=response(body)):
            with pytest.raises(AppStoreConnectError, match="more than one"):
                api.find_build(APP_ID, "4.0.4", "2")


class TestWaitForBuild:
    def test_wait_returns_once_valid(self, api, clock):
        answers = [None, {"processing_state": "PROCESSING", "expired": False}]
        answers.append({"id": "b2", "processing_state": "VALID", "expired": False})
        polls = []
        with patch.object(api, "find_build", side_effect=answers):
            build = api.wait_for_build(
                APP_ID, "4.0.4", "2", on_poll=lambda b, elapsed: polls.append((b, elapsed))
            )
        assert build["id"] == "b2"
        assert clock.sleeps == [60.0, 60.0]
        assert [elapsed for _, elapsed in polls] == [0.0, 60.0, 120.0]

    @pytest.mark.parametrize(
        "answer",
        [
            {"processing_state": "FAILED", "expired": False},
            {"processing_state": "INVALID", "expired": False},
            {"processing_state": "VALID", "expired": True},
        ],
    )
    def test_wait_stops_on_failed_or_expired(self, api, clock, answer):
        from appstore_connect.exceptions import BuildProcessingError

        with patch.object(api, "find_build", return_value=answer) as find:
            with pytest.raises(BuildProcessingError):
                api.wait_for_build(APP_ID, "4.0.4", "2")
        assert find.call_count == 1
        assert clock.sleeps == []

    def test_wait_times_out_with_never_listed(self, api, clock):
        from appstore_connect.exceptions import BuildWaitTimeout

        with patch.object(api, "find_build", return_value=None) as find:
            with pytest.raises(BuildWaitTimeout, match="never listed"):
                api.wait_for_build(APP_ID, "4.0.4", "2", timeout=150.0, interval=60.0)
        # Polls at 0, 60, 120 and 150: the last sleep is cut to the time left.
        assert clock.sleeps == [60.0, 60.0, 30.0]
        assert find.call_count == 4

    def test_wait_times_out_with_still_processing(self, api, clock):
        from appstore_connect.exceptions import BuildWaitTimeout

        processing = {"processing_state": "PROCESSING", "expired": False}
        with patch.object(api, "find_build", return_value=processing):
            with pytest.raises(BuildWaitTimeout, match="still PROCESSING"):
                api.wait_for_build(APP_ID, "4.0.4", "2", timeout=60.0, interval=60.0)

    @pytest.mark.parametrize("kwargs", [{"interval": 0}, {"interval": -5}, {"timeout": -1}])
    def test_wait_refuses_a_bad_interval_or_timeout_before_any_request(self, api, clock, kwargs):
        with patch.object(api, "find_build") as find:
            with pytest.raises(ValidationError):
                api.wait_for_build(APP_ID, "4.0.4", "2", **kwargs)
        find.assert_not_called()

    def test_wait_does_not_swallow_permission_error(self, api, clock):
        from appstore_connect.exceptions import PermissionError as AscPermissionError

        with patch.object(api, "find_build", side_effect=AscPermissionError("refused")):
            with pytest.raises(AscPermissionError):
                api.wait_for_build(APP_ID, "4.0.4", "2")
        assert clock.sleeps == []


class TestAttachBuild:
    def test_attach_sends_the_relationship_patch(self, api):
        with patch.object(api, "_make_request", return_value=response(None, 204)) as req:
            assert api.attach_build("v", "b2") is None
        kwargs = req.call_args.kwargs
        assert kwargs["method"] == "PATCH"
        assert kwargs["endpoint"] == "/appStoreVersions/v/relationships/build"
        assert kwargs["data"] == {"data": {"type": "builds", "id": "b2"}}

    def test_attach_is_not_retried_on_500(self, api):
        with patch("requests.request", return_value=response({"errors": []}, 500)) as raw:
            with pytest.raises(AppStoreConnectError):
                api.attach_build("v", "b2")
        assert raw.call_count == 1

    def test_no_build_attached_is_none(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": None})) as req:
            assert api.get_version_build("v") is None
        assert req.call_args.kwargs["endpoint"] == "/appStoreVersions/v/build"

    def test_attached_build_fields(self, api):
        with patch.object(
            api, "_make_request", return_value=response({"data": build_item("b2", "2")})
        ):
            assert api.get_version_build("v") == {
                "id": "b2",
                "build_number": "2",
                "processing_state": "VALID",
                "uploaded_date": "2026-12-02T17:14:30-08:00",
            }


class TestBetaGroups:
    def test_groups_are_flattened(self, api):
        body = {
            "data": [
                {
                    "type": "betaGroups",
                    "id": "g1",
                    "attributes": {
                        "name": "Internal",
                        "isInternalGroup": True,
                        "hasAccessToAllBuilds": False,
                    },
                }
            ]
        }
        with patch.object(api, "_make_request", return_value=response(body)) as req:
            groups = api.get_beta_groups(APP_ID)
        assert groups == [
            {"id": "g1", "name": "Internal", "is_internal": True, "has_access_to_all_builds": False}
        ]
        assert req.call_args.kwargs["endpoint"] == f"/apps/{APP_ID}/betaGroups"

    def test_group_build_ids_follow_pages(self, api):
        first = response(
            {
                "data": [{"type": "builds", "id": "b1"}, {"type": "builds", "id": "b2"}],
                "links": {"next": f"{BASE}/betaGroups/g1/relationships/builds?cursor=2"},
            }
        )
        second = response({"data": [{"type": "builds", "id": "b3"}]})
        with patch.object(api, "_make_request", side_effect=[first, second]) as req:
            assert api.get_beta_group_build_ids("g1") == {"b1", "b2", "b3"}
        assert req.call_args_list[0].kwargs["endpoint"] == "/betaGroups/g1/relationships/builds"

    def test_add_build_posts_the_linkage(self, api):
        with patch.object(api, "_make_request", return_value=response(None, 204)) as req:
            assert api.add_build_to_beta_group("g1", "b2") is None
        kwargs = req.call_args.kwargs
        assert kwargs["method"] == "POST"
        assert kwargs["endpoint"] == "/betaGroups/g1/relationships/builds"
        assert kwargs["data"] == {"data": [{"type": "builds", "id": "b2"}]}
