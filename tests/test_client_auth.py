"""
Tests for AppStoreConnectAPI authentication and token management.
Focus on achieving 100% coverage of authentication-related code.
"""

import pytest
from datetime import date, datetime, timezone

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from unittest.mock import Mock, patch, mock_open
from pathlib import Path

from appstore_connect.client import AppStoreConnectAPI
from appstore_connect.exceptions import AuthenticationError, ValidationError


class TestTokenManagement:
    """Test JWT token generation and management."""

    def test_token_reuse_when_valid(self):
        """Test that valid tokens are reused instead of regenerating."""
        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key",
                issuer_id="test_issuer",
                private_key_path="/tmp/test.p8",
                vendor_number="12345",
            )

            # Mock time to control token expiry
            current_time = int(datetime.now(timezone.utc).timestamp())

            # Set up existing valid token
            api._token = "existing_valid_token"
            api._token_expiry = current_time + 600  # Valid for 10 more minutes

            with patch("builtins.open", mock_open(read_data="private_key")):
                with patch("jwt.encode", return_value="new_token") as mock_encode:
                    # Should reuse existing token
                    token = api._generate_token()

                    assert token == "existing_valid_token"
                    # JWT encode should not be called
                    mock_encode.assert_not_called()

    def test_token_regeneration_when_expired(self):
        """Test that expired tokens are regenerated."""
        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key",
                issuer_id="test_issuer",
                private_key_path="/tmp/test.p8",
                vendor_number="12345",
            )

            current_time = int(datetime.now(timezone.utc).timestamp())

            # Set up expired token
            api._token = "expired_token"
            api._token_expiry = current_time - 100  # Expired 100 seconds ago

            with patch("builtins.open", mock_open(read_data="private_key")):
                with patch("jwt.encode", return_value="new_token") as mock_encode:
                    token = api._generate_token()

                    assert token == "new_token"
                    # JWT encode should be called
                    mock_encode.assert_called_once()

    def test_token_generation_with_correct_claims(self):
        """Test JWT token is generated with correct claims."""
        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key_id",
                issuer_id="test_issuer_id",
                private_key_path="/tmp/test.p8",
                vendor_number="12345",
            )

            private_key = "test_private_key"

            with patch("builtins.open", mock_open(read_data=private_key)):
                with patch("jwt.encode") as mock_encode:
                    mock_encode.return_value = "generated_token"

                    token = api._generate_token()

                    # Verify the token was returned
                    assert token == "generated_token"

                    # Check the call arguments
                    call_args = mock_encode.call_args
                    payload = call_args[0][0]
                    key = call_args[0][1]
                    kwargs = call_args[1]

                    # Verify payload
                    assert payload["iss"] == "test_issuer_id"
                    assert payload["aud"] == "appstoreconnect-v1"
                    assert "exp" in payload

                    # Verify key
                    assert key == private_key

                    # Verify algorithm and headers
                    assert kwargs["algorithm"] == "ES256"
                    assert kwargs["headers"]["alg"] == "ES256"
                    assert kwargs["headers"]["kid"] == "test_key_id"
                    assert kwargs["headers"]["typ"] == "JWT"

    def test_load_private_key_io_error(self):
        """Test handling of IO errors when loading private key."""
        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key",
                issuer_id="test_issuer",
                private_key_path="/tmp/test.p8",
                vendor_number="12345",
            )

            with patch("builtins.open", side_effect=IOError("Permission denied")):
                with pytest.raises(AuthenticationError) as exc_info:
                    api._load_private_key()

                assert "Failed to load private key" in str(exc_info.value)
                assert "Permission denied" in str(exc_info.value)

    def test_token_generation_jwt_error(self):
        """Test handling of JWT encoding errors."""
        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key",
                issuer_id="test_issuer",
                private_key_path="/tmp/test.p8",
                vendor_number="12345",
            )

            with patch("builtins.open", mock_open(read_data="private_key")):
                with patch("jwt.encode", side_effect=Exception("Invalid key format")):
                    with pytest.raises(AuthenticationError) as exc_info:
                        api._generate_token()

                    assert "Failed to generate JWT token" in str(exc_info.value)
                    assert "Invalid key format" in str(exc_info.value)

    def test_token_expiry_timing(self):
        """Test that token expiry is set correctly (20 minutes minus buffer)."""
        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key",
                issuer_id="test_issuer",
                private_key_path="/tmp/test.p8",
                vendor_number="12345",
            )

            with patch("builtins.open", mock_open(read_data="private_key")):
                with patch("jwt.encode", return_value="token"):
                    # Mock the datetime inside the module
                    with patch("appstore_connect.client.datetime") as mock_datetime:
                        # Create a mock datetime instance
                        mock_now = Mock()
                        mock_now.timestamp.return_value = 1000.0
                        mock_datetime.now.return_value = mock_now

                        api._generate_token()

                        # Token should expire in 19 minutes (20 min - 1 min buffer)
                        expected_expiry = 1000 + 1200 - 60  # current + 20min - 1min
                        assert api._token_expiry == expected_expiry


class TestInitializationEdgeCases:
    """Test edge cases in API client initialization."""

    def test_init_with_path_object(self):
        """Test initialization with Path object instead of string."""
        key_path = Path("/tmp/test.p8")

        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key",
                issuer_id="test_issuer",
                private_key_path=key_path,  # Path object
                vendor_number="12345",
            )

            assert api.private_key_path == key_path
            assert isinstance(api.private_key_path, Path)

    def test_init_empty_vendor_number(self):
        """An empty vendor number is allowed until a report needs it (1.2.0)."""
        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key",
                issuer_id="test_issuer",
                private_key_path="/tmp/test.p8",
                vendor_number="",  # Empty vendor number
            )
        with pytest.raises(ValidationError, match="vendor_number"):
            api.get_report_bytes(date(2026, 12, 1), "SALES")

    def test_init_none_parameters(self):
        """Test initialization with None parameters."""
        with pytest.raises(ValidationError) as exc_info:
            AppStoreConnectAPI(
                key_id=None,
                issuer_id="test_issuer",
                private_key_path="/tmp/test.p8",
                vendor_number="12345",
            )

        assert "Missing required authentication parameters" in str(exc_info.value)


class TestHeaderGeneration:
    """Test request header generation."""

    def test_get_headers_format(self):
        """Test that headers are formatted correctly."""
        with patch("pathlib.Path.exists", return_value=True):
            api = AppStoreConnectAPI(
                key_id="test_key",
                issuer_id="test_issuer",
                private_key_path="/tmp/test.p8",
                vendor_number="12345",
            )

            with patch.object(api, "_generate_token", return_value="test_token_value"):
                headers = api._get_headers()

                assert headers["Authorization"] == "Bearer test_token_value"
                assert headers["Content-Type"] == "application/json"
                assert len(headers) == 2


@pytest.fixture
def pem():
    """A throwaway P-256 private key, PEM text, made for this test run only."""
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


@pytest.fixture
def tmp_key_file(tmp_path, pem):
    path = tmp_path / "AuthKey_TEST.p8"
    path.write_text(pem)
    return str(path)


class TestCiCredentials:
    """A CI job: the key as a PEM string, and no vendor number."""

    def test_pem_string_replaces_key_file(self, pem):
        api = AppStoreConnectAPI("KEY", "ISSUER", private_key=pem)
        assert jwt.get_unverified_header(api._generate_token())["kid"] == "KEY"

    def test_key_file_and_pem_together_is_refused(self, pem):
        with pytest.raises(ValidationError, match="private_key_path or private_key, not both"):
            AppStoreConnectAPI("KEY", "ISSUER", "/tmp/k.p8", private_key=pem)

    def test_no_key_at_all_is_refused(self):
        with pytest.raises(ValidationError, match="private_key_path or private_key"):
            AppStoreConnectAPI("KEY", "ISSUER")

    def test_vendor_number_is_optional_until_a_report_is_asked_for(self, pem):
        api = AppStoreConnectAPI("KEY", "ISSUER", private_key=pem)
        with patch.object(api, "_make_request") as request:
            with pytest.raises(ValidationError, match="vendor_number"):
                api.get_sales_report(date(2026, 12, 1))
            with pytest.raises(ValidationError, match="vendor_number"):
                api.get_financial_report(2026, 11)
            with pytest.raises(ValidationError, match="vendor_number"):
                api.get_report_bytes(date(2026, 12, 1), "SALES")
        request.assert_not_called()

    def test_positional_calls_still_work(self, tmp_key_file):
        api = AppStoreConnectAPI("KEY", "ISSUER", tmp_key_file, "123")
        assert api.vendor_number == "123"
        assert jwt.get_unverified_header(api._generate_token())["kid"] == "KEY"

    def test_the_pem_text_is_not_kept_on_the_client(self, pem):
        api = AppStoreConnectAPI("KEY", "ISSUER", private_key=pem)
        body = pem.splitlines()[1]
        dumped = repr(api) + repr(vars(api))
        assert "PRIVATE KEY" not in dumped
        assert body not in dumped

    def test_a_pem_that_is_not_a_key_is_refused_without_echoing_it(self):
        bad = "-----BEGIN PRIVATE KEY-----\nnot-a-key-secret-text\n-----END PRIVATE KEY-----"
        with pytest.raises(ValidationError) as caught:
            AppStoreConnectAPI("KEY", "ISSUER", private_key=bad)
        assert "not-a-key-secret-text" not in str(caught.value)
