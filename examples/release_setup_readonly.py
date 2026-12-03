#!/usr/bin/env python3
"""
Read-only look at what a release step would set up in App Store Connect.

Prints a version's state and release type, its phased release and attached build, the
build found by version and build number (with its processing state), and the app's
TestFlight beta groups. It changes nothing.

    APP_STORE_KEY_ID=... APP_STORE_ISSUER_ID=... APP_STORE_PRIVATE_KEY_PATH=... \\
        python examples/release_setup_readonly.py --app-id 1134998522 --version 4.0.4 --build 2

A PermissionError on a read means the API key's role doesn't allow it; the message
carries Apple's detail.
"""

import argparse
import os
import sys

from appstore_connect import AppStoreConnectAPI, AppStoreConnectError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--app-id", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--build", required=True)
    args = parser.parse_args()

    api = AppStoreConnectAPI(
        key_id=os.environ["APP_STORE_KEY_ID"],
        issuer_id=os.environ["APP_STORE_ISSUER_ID"],
        private_key_path=os.environ["APP_STORE_PRIVATE_KEY_PATH"],
    )

    def show(label, read):
        try:
            print(f"{label}: {read()}")
            return True
        except AppStoreConnectError as error:
            print(f"{label}: {type(error).__name__}: {error}")
            return False

    ok = True
    version = None
    try:
        version = api.find_app_store_version(args.app_id, args.version)
        print(f"Version {args.version}: {version}")
    except AppStoreConnectError as error:
        print(f"Version {args.version}: {type(error).__name__}: {error}")
        ok = False

    if version is not None:
        ok &= show("Phased release", lambda: api.get_phased_release(version["version_id"]))
        ok &= show("Attached build", lambda: api.get_version_build(version["version_id"]))
    ok &= show(
        f"Build {args.version} ({args.build})",
        lambda: api.find_build(args.app_id, args.version, args.build),
    )
    ok &= show("Beta groups", lambda: api.get_beta_groups(args.app_id))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
