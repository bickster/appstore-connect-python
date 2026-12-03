"""
Optional dependencies, imported only where they are needed.

pandas is needed only for reports. The rest of the client (metadata, builds,
versions, TestFlight) works without it, so a CI job can install the package with
``--no-deps`` and leave pandas out.
"""

from types import ModuleType


def require_pandas() -> ModuleType:
    """
    The pandas module, or ImportError naming the extra that installs it.

    Callers follow it with a local ``import pandas as pd`` so type checkers see the
    real module; this call is what turns a missing pandas into a clear message.
    """
    try:
        import pandas
    except ImportError as error:
        raise ImportError(
            "pandas is needed for reports: pip install apple-appstore-connect-client[reports]"
        ) from error
    return pandas
