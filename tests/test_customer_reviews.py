"""
Tests for the customer review methods: listing and reading reviews, and reading,
writing and deleting the developer response to a review.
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


def review(review_id, rating=5, response_id=None, territory="USA"):
    item = {
        "type": "customerReviews",
        "id": review_id,
        "attributes": {
            "rating": rating,
            "title": f"Title {review_id}",
            "body": f"Body {review_id}",
            "reviewerNickname": "nick",
            "createdDate": "2026-11-30T10:00:00-08:00",
            "territory": territory,
        },
    }
    item["relationships"] = {
        "response": {
            "data": {"type": "customerReviewResponses", "id": response_id} if response_id else None
        }
    }
    return item


def review_response(response_id, review_id="r1", state="PUBLISHED"):
    return {
        "type": "customerReviewResponses",
        "id": response_id,
        "attributes": {
            "responseBody": "Thanks!",
            "lastModifiedDate": "2026-12-01T09:00:00-08:00",
            "state": state,
        },
        "relationships": {"review": {"data": {"type": "customerReviews", "id": review_id}}},
    }


RESPONSE_DICT = {
    "id": "resp1",
    "body": "Thanks!",
    "state": "PUBLISHED",
    "last_modified_date": "2026-12-01T09:00:00-08:00",
    "review_id": "r1",
}


class TestGetCustomerReviews:
    def test_defaults_newest_first_with_responses_included(self, api):
        body = {
            "data": [review("r1", response_id="resp1"), review("r2", rating=2)],
            "included": [review_response("resp1")],
        }
        with patch.object(api, "_make_request", return_value=response(body)) as req:
            reviews = api.get_customer_reviews(APP_ID)
        kwargs = req.call_args.kwargs
        assert kwargs["endpoint"] == f"/apps/{APP_ID}/customerReviews"
        assert kwargs["params"] == {"sort": "-createdDate", "include": "response", "limit": 200}
        assert reviews[0] == {
            "id": "r1",
            "rating": 5,
            "title": "Title r1",
            "body": "Body r1",
            "reviewer_nickname": "nick",
            "created_date": "2026-11-30T10:00:00-08:00",
            "territory": "USA",
            "response": RESPONSE_DICT,
        }
        assert reviews[1]["rating"] == 2
        assert reviews[1]["response"] is None

    def test_filters_and_sort_are_sent(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": []})) as req:
            api.get_customer_reviews(
                APP_ID,
                rating=[1, 2],
                territory=["usa", "GBR"],
                has_published_response=False,
                sort="rating",
            )
        params = req.call_args.kwargs["params"]
        assert params["filter[rating]"] == "1,2"
        assert params["filter[territory]"] == "USA,GBR"
        assert params["exists[publishedResponse]"] == "false"
        assert params["sort"] == "rating"

    def test_single_rating_and_territory(self, api):
        with patch.object(api, "_make_request", return_value=response({"data": []})) as req:
            api.get_customer_reviews(APP_ID, rating=1, territory="deu", has_published_response=True)
        params = req.call_args.kwargs["params"]
        assert params["filter[rating]"] == "1"
        assert params["filter[territory]"] == "DEU"
        assert params["exists[publishedResponse]"] == "true"

    def test_follows_every_page(self, api):
        first = response({"data": [review("r1")], "links": {"next": f"{BASE}/next?cursor=2"}})
        second = response({"data": [review("r2")]})
        with patch.object(api, "_make_request", side_effect=[first, second]) as req:
            reviews = api.get_customer_reviews(APP_ID)
        assert [r["id"] for r in reviews] == ["r1", "r2"]
        assert req.call_args_list[1].kwargs["url"] == f"{BASE}/next?cursor=2"

    def test_max_reviews_stops_paging_and_trims(self, api):
        first = response(
            {"data": [review("r1"), review("r2")], "links": {"next": f"{BASE}/next?c=2"}}
        )
        with patch.object(api, "_make_request", side_effect=[first]) as req:
            reviews = api.get_customer_reviews(APP_ID, max_reviews=1)
        assert [r["id"] for r in reviews] == ["r1"]
        assert req.call_count == 1
        assert req.call_args.kwargs["params"]["limit"] == 1

    def test_max_reviews_over_a_page_keeps_paging(self, api):
        first = response({"data": [review("r1")], "links": {"next": f"{BASE}/next?c=2"}})
        second = response({"data": [review("r2"), review("r3")]})
        with patch.object(api, "_make_request", side_effect=[first, second]):
            reviews = api.get_customer_reviews(APP_ID, max_reviews=2)
        assert [r["id"] for r in reviews] == ["r1", "r2"]

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"rating": 0},
            {"rating": [5, 6]},
            {"rating": True},
            {"sort": "newest"},
            {"max_reviews": 0},
            {"territory": ""},
        ],
    )
    def test_bad_arguments_send_nothing(self, api, kwargs):
        with patch.object(api, "_make_request") as req:
            with pytest.raises(ValidationError):
                api.get_customer_reviews(APP_ID, **kwargs)
        req.assert_not_called()

    def test_validates_the_app_id(self, api):
        with pytest.raises(ValidationError):
            api.get_customer_reviews("not-an-id")


class TestGetCustomerReview:
    def test_reads_one_with_its_response(self, api):
        body = {"data": review("r1", response_id="resp1"), "included": [review_response("resp1")]}
        with patch.object(api, "_make_request", return_value=response(body)) as req:
            found = api.get_customer_review("r1")
        assert req.call_args.kwargs["endpoint"] == "/customerReviews/r1"
        assert req.call_args.kwargs["params"] == {"include": "response"}
        assert found["id"] == "r1"
        assert found["response"] == RESPONSE_DICT


class TestCustomerReviewResponse:
    @pytest.mark.parametrize("answer", ["null data", "404"])
    def test_no_response_is_none(self, api, answer):
        if answer == "404":
            effect = NotFoundError("Requested resource not found", status_code=404)
            patcher = patch.object(api, "_make_request", side_effect=effect)
        else:
            patcher = patch.object(api, "_make_request", return_value=response({"data": None}))
        with patcher as req:
            assert api.get_customer_review_response("r1") is None
        assert req.call_args.kwargs["endpoint"] == "/customerReviews/r1/response"

    def test_reads_the_response(self, api):
        with patch.object(
            api, "_make_request", return_value=response({"data": review_response("resp1")})
        ):
            assert api.get_customer_review_response("r1") == RESPONSE_DICT

    def test_respond_posts_the_body_linked_to_the_review(self, api):
        created = review_response("resp1", state="PENDING_PUBLISH")
        with patch.object(
            api, "_make_request", return_value=response({"data": created}, 201)
        ) as req:
            result = api.respond_to_customer_review("r1", "Thanks!")
        kwargs = req.call_args.kwargs
        assert kwargs["method"] == "POST"
        assert kwargs["endpoint"] == "/customerReviewResponses"
        assert kwargs["data"] == {
            "data": {
                "type": "customerReviewResponses",
                "attributes": {"responseBody": "Thanks!"},
                "relationships": {"review": {"data": {"type": "customerReviews", "id": "r1"}}},
            }
        }
        assert result["state"] == "PENDING_PUBLISH"

    @pytest.mark.parametrize("text", ["", "   "])
    def test_respond_refuses_an_empty_body(self, api, text):
        with patch.object(api, "_make_request") as req:
            with pytest.raises(ValidationError):
                api.respond_to_customer_review("r1", text)
        req.assert_not_called()

    def test_respond_is_not_retried_on_500(self, api):
        with patch("requests.request", return_value=response({"errors": []}, 500)) as raw:
            with pytest.raises(AppStoreConnectError):
                api.respond_to_customer_review("r1", "Thanks!")
        assert raw.call_count == 1

    def test_delete_sends_delete_and_returns_none(self, api):
        with patch.object(api, "_make_request", return_value=response(None, 204)) as req:
            assert api.delete_customer_review_response("resp1") is None
        assert req.call_args.kwargs["method"] == "DELETE"
        assert req.call_args.kwargs["endpoint"] == "/customerReviewResponses/resp1"
