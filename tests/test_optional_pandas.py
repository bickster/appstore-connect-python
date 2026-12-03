"""
The package imports, and the non-report client works, without pandas (1.2.0).

Each test runs a fresh interpreter with pandas blocked, so the pandas this test
process already imported doesn't hide a module-level import.
"""

import subprocess
import sys

BLOCK = "import sys; sys.modules['pandas'] = None\n"

MAKE_CLIENT = """
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from appstore_connect import AppStoreConnectAPI

pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()
api = AppStoreConnectAPI("KEY", "ISSUER", vendor_number="1", private_key=pem)
"""

SALES_REPORT_WITH_STUB_TRANSPORT = (
    MAKE_CLIENT
    + """
import gzip
from datetime import date
from unittest.mock import Mock

answer = Mock(status_code=200, content=gzip.compress(b"Title\\tUnits\\nApp\\t1\\n"))
api._make_request = Mock(return_value=answer)
api.get_sales_report(date(2026, 12, 1))
"""
)


def run(code):
    return subprocess.run(
        [sys.executable, "-c", BLOCK + code], capture_output=True, text=True, timeout=60
    )


def test_package_imports_and_client_builds_without_pandas():
    result = run(MAKE_CLIENT + "print('ok', bool(api._generate_token()))")
    assert result.returncode == 0, result.stderr
    assert "ok True" in result.stdout


def test_release_setup_methods_work_without_pandas():
    code = MAKE_CLIENT + (
        "from unittest.mock import Mock\n"
        "api._make_request = Mock(return_value=Mock(status_code=200, "
        "json=Mock(return_value={'data': []})))\n"
        "print(api.find_build('1134998522', '4.0.4', '2'))\n"
    )
    result = run(code)
    assert result.returncode == 0, result.stderr
    assert "None" in result.stdout


def test_a_report_without_pandas_names_the_extra():
    result = run(SALES_REPORT_WITH_STUB_TRANSPORT)
    assert result.returncode != 0
    assert "apple-appstore-connect-client[reports]" in result.stderr


def test_reports_still_work_with_pandas():
    code = SALES_REPORT_WITH_STUB_TRANSPORT.replace(
        "api.get_sales_report(date(2026, 12, 1))",
        "print(len(api.get_sales_report(date(2026, 12, 1), apply_app_filter=False)))",
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1"
