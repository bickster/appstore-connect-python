"""
Tests for transport retries in _make_request_raw and for the raw/typed report API
(get_report_bytes, get_sales_report dtype= and apply_app_filter=).
"""

import gzip
import logging
import re
from datetime import date, datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import patch

import pandas as pd
import pytest
import requests
from urllib3.exceptions import ProtocolError

from appstore_connect.client import AppStoreConnectAPI, _parse_retry_after
from appstore_connect.exceptions import (
    AppStoreConnectError,
    AuthenticationError,
    NotFoundError,
    PermissionError,
    RateLimitError,
    ValidationError,
)

SALES_TSV = (
    "Provider\tApple Identifier\tUnits\tDeveloper Proceeds\tBegin Date\tCurrency of Proceeds\n"
    "APPLE\t123456789\t1\t0.70\t11/27/2026\tUSD\n"
    "APPLE\t555555555\t2\t1.40\t11/27/2026\tUSD\n"
)


def make_client(**kwargs):
    """Build a client without touching the filesystem or signing a JWT."""
    with patch("pathlib.Path.exists", return_value=True):
        client = AppStoreConnectAPI(
            key_id="KEY",
            issuer_id="ISSUER",
            private_key_path="/tmp/key.p8",
            vendor_number="12345678",
            app_ids=kwargs.pop("app_ids", ["123456789"]),
            **kwargs,
        )
    client._generate_token = lambda: "test_token"  # type: ignore[method-assign]
    return client


def make_response(status, content=b"", headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = content
    response.headers.update(headers or {})
    return response


def ok(content=b"{}"):
    return make_response(200, content)


def connection_reset():
    """The error the 2026-11-28 nightly pull died on."""
    return requests.exceptions.ConnectionError(
        ProtocolError("Connection aborted.", ConnectionResetError(54, "Connection reset by peer"))
    )


@pytest.fixture
def client():
    return make_client()


class TestRetryTransportErrors:
    def test_retries_connection_reset_then_succeeds(self, client, retry_sleep):
        good = ok()
        with patch("requests.request", side_effect=[connection_reset(), good]) as req:
            assert client._make_request(endpoint="/apps") is good
        assert req.call_count == 2
        assert retry_sleep.call_count == 1

    def test_retries_read_timeout_then_succeeds(self, client, retry_sleep):
        good = ok()
        side_effect = [requests.exceptions.ReadTimeout("read timed out"), good]
        with patch("requests.request", side_effect=side_effect) as req:
            assert client._make_request(endpoint="/apps") is good
        assert req.call_count == 2
        assert retry_sleep.call_count == 1

    def test_retries_connect_timeout_and_body_cut_off(self, client, retry_sleep):
        good = ok()
        side_effect = [
            requests.exceptions.ConnectTimeout("connect timed out"),
            requests.exceptions.ChunkedEncodingError("Connection broken"),
            good,
        ]
        with patch("requests.request", side_effect=side_effect) as req:
            assert client._make_request(endpoint="/apps") is good
        assert req.call_count == 3
        assert retry_sleep.call_count == 2

    def test_connection_errors_exhaust_retries_and_raise_same_type(self, client, retry_sleep):
        errors = [connection_reset() for _ in range(4)]
        with patch("requests.request", side_effect=errors) as req:
            with pytest.raises(AppStoreConnectError, match="Request failed"):
                client._make_request(endpoint="/apps")
        assert req.call_count == 4  # 1 attempt + 3 retries (the default)
        assert retry_sleep.call_count == 3

    def test_timeouts_exhaust_retries_and_raise_same_type(self, client, retry_sleep):
        with patch("requests.request", side_effect=requests.exceptions.Timeout("slow")) as req:
            with pytest.raises(AppStoreConnectError, match="Request failed"):
                client._make_request(endpoint="/apps")
        assert req.call_count == 4

    def test_non_transient_request_exception_is_not_retried(self, client, retry_sleep):
        with patch("requests.request", side_effect=requests.exceptions.InvalidURL("bad")) as req:
            with pytest.raises(AppStoreConnectError, match="Request failed"):
                client._make_request(endpoint="/apps")
        assert req.call_count == 1
        retry_sleep.assert_not_called()

    def test_timeout_argument_is_passed_to_requests(self, retry_sleep):
        client = make_client(timeout=12.5)
        with patch("requests.request", return_value=ok()) as req:
            client._make_request(endpoint="/apps")
        assert req.call_args.kwargs["timeout"] == 12.5

    def test_default_timeout_is_30_seconds(self, client, retry_sleep):
        with patch("requests.request", return_value=ok()) as req:
            client._make_request(endpoint="/apps")
        assert req.call_args.kwargs["timeout"] == 30.0


class TestRetryHttpStatus:
    def test_429_honours_retry_after_seconds(self, client, retry_sleep):
        good = ok()
        limited = make_response(429, headers={"Retry-After": "7"})
        with patch("requests.request", side_effect=[limited, good]) as req:
            assert client._make_request(endpoint="/apps") is good
        assert req.call_count == 2
        retry_sleep.assert_called_once_with(7.0)

    def test_503_honours_retry_after_http_date(self, client, retry_sleep):
        good = ok()
        when = datetime.now(timezone.utc) + timedelta(seconds=20)
        busy = make_response(503, headers={"Retry-After": format_datetime(when, usegmt=True)})
        with patch("requests.request", side_effect=[busy, good]) as req:
            assert client._make_request(endpoint="/apps") is good
        assert req.call_count == 2
        (wait,), _ = retry_sleep.call_args
        assert 15 <= wait <= 21

    def test_503_without_retry_after_uses_backoff(self, client, retry_sleep):
        good = ok()
        with patch("requests.request", side_effect=[make_response(503), good]) as req:
            assert client._make_request(endpoint="/apps") is good
        assert req.call_count == 2
        (wait,), _ = retry_sleep.call_args
        assert 1.0 <= wait <= 1.5  # backoff_factor=1.0, first retry

    @pytest.mark.parametrize("status", [500, 502, 504])
    def test_server_errors_are_retried(self, client, retry_sleep, status):
        good = ok()
        with patch("requests.request", side_effect=[make_response(status), good]) as req:
            assert client._make_request(endpoint="/apps") is good
        assert req.call_count == 2

    def test_429_exhausts_retries_and_raises_rate_limit_error(self, client, retry_sleep):
        limited = make_response(429, headers={"Retry-After": "1"})
        with patch("requests.request", return_value=limited) as req:
            with pytest.raises(RateLimitError):
                client._make_request(endpoint="/apps")
        assert req.call_count == 4

    def test_503_exhausts_retries_and_raises_api_error(self, client, retry_sleep):
        with patch("requests.request", return_value=make_response(503, b"busy")) as req:
            with pytest.raises(AppStoreConnectError, match="API Error 503"):
                client._make_request(endpoint="/apps")
        assert req.call_count == 4

    def test_retry_after_longer_than_max_wait_is_not_waited_out(self, retry_sleep):
        client = make_client(max_retry_wait=60)
        limited = make_response(429, headers={"Retry-After": "3600"})
        with patch("requests.request", return_value=limited) as req:
            with pytest.raises(RateLimitError):
                client._make_request(endpoint="/apps")
        assert req.call_count == 1
        retry_sleep.assert_not_called()

    @pytest.mark.parametrize(
        "status, exc",
        [
            (401, AuthenticationError),
            (403, PermissionError),
            (404, NotFoundError),
            (400, AppStoreConnectError),
            (409, AppStoreConnectError),
            (422, AppStoreConnectError),
        ],
    )
    def test_other_4xx_are_never_retried(self, client, retry_sleep, status, exc):
        with patch("requests.request", return_value=make_response(status, b"no")) as req:
            with pytest.raises(exc):
                client._make_request(endpoint="/apps")
        assert req.call_count == 1
        retry_sleep.assert_not_called()


class TestRetryConfiguration:
    def test_max_retries_zero_disables_retry_on_transport_error(self, retry_sleep):
        client = make_client(max_retries=0)
        with patch("requests.request", side_effect=connection_reset()) as req:
            with pytest.raises(AppStoreConnectError, match="Request failed"):
                client._make_request(endpoint="/apps")
        assert req.call_count == 1
        retry_sleep.assert_not_called()

    def test_max_retries_zero_disables_retry_on_status(self, retry_sleep):
        client = make_client(max_retries=0)
        limited = make_response(429, headers={"Retry-After": "1"})
        with patch("requests.request", return_value=limited) as req:
            with pytest.raises(RateLimitError):
                client._make_request(endpoint="/apps")
        assert req.call_count == 1
        retry_sleep.assert_not_called()

    def test_max_retries_sets_attempt_count(self, retry_sleep):
        client = make_client(max_retries=5)
        with patch("requests.request", side_effect=requests.exceptions.Timeout()) as req:
            with pytest.raises(AppStoreConnectError):
                client._make_request(endpoint="/apps")
        assert req.call_count == 6

    @pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
    def test_non_get_is_never_retried(self, client, retry_sleep, method):
        with patch("requests.request", side_effect=connection_reset()) as req:
            with pytest.raises(AppStoreConnectError):
                client._make_request(method=method, endpoint="/apps", data={})
        assert req.call_count == 1
        with patch("requests.request", return_value=make_response(503)) as req:
            with pytest.raises(AppStoreConnectError):
                client._make_request(method=method, endpoint="/apps", data={})
        assert req.call_count == 1
        retry_sleep.assert_not_called()

    def test_backoff_is_exponential_with_jitter(self, retry_sleep):
        client = make_client(backoff_factor=1.0, max_retries=3)
        with patch("requests.request", side_effect=requests.exceptions.Timeout()):
            with pytest.raises(AppStoreConnectError):
                client._make_request(endpoint="/apps")
        waits = [c.args[0] for c in retry_sleep.call_args_list]
        assert len(waits) == 3
        for wait, base in zip(waits, [1.0, 2.0, 4.0]):
            assert base <= wait <= base * 1.5

    def test_backoff_is_capped_by_max_retry_wait(self, retry_sleep):
        client = make_client(backoff_factor=100.0, max_retry_wait=5.0, max_retries=2)
        with patch("requests.request", side_effect=requests.exceptions.Timeout()):
            with pytest.raises(AppStoreConnectError):
                client._make_request(endpoint="/apps")
        assert [c.args[0] for c in retry_sleep.call_args_list] == [5.0, 5.0]

    def test_each_retry_is_logged(self, client, retry_sleep, caplog):
        side_effect = [connection_reset(), make_response(503), ok()]
        with caplog.at_level(logging.WARNING, logger="appstore_connect.client"):
            with patch("requests.request", side_effect=side_effect):
                client._make_request(endpoint="/apps")
        retries = [r.getMessage() for r in caplog.records if "retry " in r.getMessage()]
        assert len(retries) == 2
        assert "ConnectionError" in retries[0] and "retry 1 of 3" in retries[0]
        assert "HTTP 503" in retries[1] and "retry 2 of 3" in retries[1]
        assert all(re.search(r"in \d+\.\ds$", m) for m in retries)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"max_retries": -1},
            {"backoff_factor": -0.1},
            {"timeout": 0},
            {"max_retry_wait": -1},
        ],
    )
    def test_invalid_retry_arguments_are_rejected(self, kwargs):
        with pytest.raises(ValidationError):
            make_client(**kwargs)


class TestParseRetryAfter:
    def test_seconds(self):
        assert _parse_retry_after("120") == 120.0
        assert _parse_retry_after(" 3 ") == 3.0
        assert _parse_retry_after(b"5") == 5.0
        assert _parse_retry_after(9) == 9.0

    def test_negative_is_clamped_to_zero(self):
        assert _parse_retry_after("-4") == 0.0

    def test_http_date_in_the_past_is_zero(self):
        assert _parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0.0

    def test_http_date_without_zone_is_read_as_utc(self):
        when = datetime.now(timezone.utc) + timedelta(seconds=30)
        value = when.strftime("%a, %d %b %Y %H:%M:%S -0000")
        assert 25 <= _parse_retry_after(value) <= 31

    @pytest.mark.parametrize("value", [None, "", "soon", object(), True])
    def test_unparseable_is_none(self, value):
        assert _parse_retry_after(value) is None


class TestGetReportBytes:
    def test_returns_gunzipped_report_unfiltered(self, client):
        response = ok(gzip.compress(SALES_TSV.encode()))
        with patch("requests.request", return_value=response) as req:
            raw = client.get_report_bytes(date(2026, 11, 27))
        assert raw == SALES_TSV.encode()
        assert b"555555555" in raw  # app_ids filter is not applied
        params = req.call_args.kwargs["params"]
        assert params["filter[reportType]"] == "SALES"
        assert params["filter[version]"] == "1_1"
        assert params["filter[reportDate]"] == "2026-11-27"
        assert params["filter[reportSubType]"] == "SUMMARY"
        assert params["filter[frequency]"] == "DAILY"

    @pytest.mark.parametrize("report_type", ["SUBSCRIPTION", "SUBSCRIPTION_EVENT"])
    def test_subscription_reports_default_to_version_1_4(self, client, report_type):
        with patch("requests.request", return_value=ok(gzip.compress(b"a\tb\n"))) as req:
            assert client.get_report_bytes(date(2026, 11, 27), report_type) == b"a\tb\n"
        assert req.call_args.kwargs["params"]["filter[version]"] == "1_4"

    def test_version_can_be_overridden(self, client):
        with patch("requests.request", return_value=ok(gzip.compress(b"x\n"))) as req:
            client.get_report_bytes(datetime(2026, 11, 27, 9, 30), "SUBSCRIPTION", version="1_3")
        params = req.call_args.kwargs["params"]
        assert params["filter[version]"] == "1_3"
        assert params["filter[reportDate]"] == "2026-11-27"

    def test_404_raises_not_found(self, client):
        with patch("requests.request", return_value=make_response(404)):
            with pytest.raises(NotFoundError):
                client.get_report_bytes(date(2026, 11, 27))

    def test_unexpected_non_200_raises(self, client):
        with patch("requests.request", return_value=make_response(204)):
            with pytest.raises(AppStoreConnectError, match="Unexpected status 204"):
                client.get_report_bytes(date(2026, 11, 27))

    def test_body_that_is_not_gzip_raises(self, client):
        with patch("requests.request", return_value=ok(b"not gzip at all")):
            with pytest.raises(AppStoreConnectError, match="Failed to decompress"):
                client.get_report_bytes(date(2026, 11, 27))

    def test_truncated_gzip_raises(self, client):
        truncated = gzip.compress(SALES_TSV.encode())[:-10]
        with patch("requests.request", return_value=ok(truncated)):
            with pytest.raises(AppStoreConnectError, match="Failed to decompress"):
                client.get_report_bytes(date(2026, 11, 27))

    def test_download_is_retried_after_connection_reset(self, client, retry_sleep):
        response = ok(gzip.compress(SALES_TSV.encode()))
        with patch("requests.request", side_effect=[connection_reset(), response]) as req:
            assert client.get_report_bytes(date(2026, 11, 27)) == SALES_TSV.encode()
        assert req.call_count == 2


class TestGetSalesReportOptions:
    def _report(self):
        return ok(gzip.compress(SALES_TSV.encode()))

    def test_default_still_infers_types_and_filters(self, client):
        with patch("requests.request", return_value=self._report()):
            df = client.get_sales_report(date(2026, 11, 27))
        assert len(df) == 1
        assert df["Developer Proceeds"].iloc[0] == pytest.approx(0.7)
        assert df["Developer Proceeds"].dtype == float

    def test_dtype_str_keeps_money_as_text(self, client):
        with patch("requests.request", return_value=self._report()):
            df = client.get_sales_report(date(2026, 11, 27), dtype=str)
        assert df["Developer Proceeds"].iloc[0] == "0.70"
        assert df["Begin Date"].iloc[0] == "11/27/2026"
        assert df["Apple Identifier"].iloc[0] == "123456789"

    def test_apply_app_filter_false_returns_all_rows(self, client):
        with patch("requests.request", return_value=self._report()):
            df = client.get_sales_report(date(2026, 11, 27), apply_app_filter=False)
        assert len(df) == 2
        assert set(df["Apple Identifier"].astype(str)) == {"123456789", "555555555"}

    def test_dtype_str_and_no_filter_together(self, client):
        with patch("requests.request", return_value=self._report()):
            df = client.get_sales_report(date(2026, 11, 27), dtype=str, apply_app_filter=False)
        assert list(df["Developer Proceeds"]) == ["0.70", "1.40"]

    def test_non_200_still_returns_empty_dataframe(self, client):
        with patch("requests.request", return_value=make_response(204)):
            df = client.get_sales_report(date(2026, 11, 27))
        assert isinstance(df, pd.DataFrame) and df.empty

    def test_positional_arguments_unchanged(self, client):
        with patch("requests.request", return_value=self._report()) as req:
            client.get_sales_report(date(2026, 11, 27), "SALES", "SUMMARY", "WEEKLY")
        params = req.call_args.kwargs["params"]
        assert params["filter[frequency]"] == "WEEKLY"
        assert params["filter[reportDate]"] == "2026-11-22"  # the Sunday starting that week


class TestFetchMultipleDaysStrict:
    def _report(self):
        return ok(gzip.compress(SALES_TSV.encode()))

    def test_date_range_strict_raises_after_persistent_500(self, retry_sleep):
        client = make_client(max_retries=2)
        with patch("requests.request", return_value=make_response(500, b"boom")) as req:
            with pytest.raises(AppStoreConnectError, match="API Error 500"):
                client.fetch_multiple_days(
                    start_date=date(2026, 11, 27),
                    end_date=date(2026, 11, 27),
                    strict=True,
                )
        assert req.call_count == 3  # 1 initial attempt + 2 retries

    def test_date_range_strict_treats_404_as_no_report_without_retrying(self, retry_sleep):
        client = make_client(max_retries=2)
        responses = [self._report(), make_response(404), make_response(404)]
        with patch("requests.request", side_effect=responses) as req:
            results = client.fetch_multiple_days(
                start_date=date(2026, 11, 27),
                end_date=date(2026, 11, 27),
                strict=True,
            )
        assert req.call_count == 3
        assert len(results["sales"]) == 1
        assert results["subscriptions"] == []
        assert results["subscription_events"] == []

    def test_date_range_strict_raises_after_persistent_timeout(self, retry_sleep):
        client = make_client(max_retries=2)
        with patch("requests.request", side_effect=requests.exceptions.ReadTimeout("slow")) as req:
            with pytest.raises(AppStoreConnectError, match="Request failed"):
                client.fetch_multiple_days(
                    start_date=date(2026, 11, 27),
                    end_date=date(2026, 11, 27),
                    strict=True,
                )
        assert req.call_count == 3

    def test_date_range_non_strict_logs_500_but_not_404(self, retry_sleep, caplog):
        client = make_client(max_retries=0)
        responses = [self._report(), make_response(404), make_response(500, b"boom")]
        with caplog.at_level(logging.WARNING):
            with patch("requests.request", side_effect=responses):
                results = client.fetch_multiple_days(
                    start_date=date(2026, 11, 27),
                    end_date=date(2026, 11, 27),
                )
        assert len(results["sales"]) == 1
        assert results["subscriptions"] == []
        assert results["subscription_events"] == []
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert any("SUBSCRIPTION_EVENT" in msg for msg in warnings)
        assert not any("SUBSCRIPTION for" in msg for msg in warnings)

    def test_optimized_strict_raises_on_500_and_skips_404(self, retry_sleep):
        client = make_client(max_retries=0)
        responses = [self._report(), make_response(404), make_response(404)]
        with patch("requests.request", side_effect=responses):
            ok_results = client.fetch_multiple_days(days=1, strict=True)
        assert len(ok_results["sales"]) == 1

        with patch("requests.request", return_value=make_response(500, b"boom")):
            with pytest.raises(AppStoreConnectError, match="API Error 500"):
                client.fetch_multiple_days(days=1, strict=True)
