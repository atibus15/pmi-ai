# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (e2e/conftest.py)
#   Purpose   : Playwright fixtures: base URL and admin credentials.
#   Data flow : tests (E2E)
#   Input     : env
#   Output    : fixtures
#   Used by   : e2e tests
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
import os

import pytest

BASE_URL = os.environ.get("E2E_BASE_URL", "http://nginx:8080")


@pytest.fixture(scope="session")
def base_url() -> str:
    return BASE_URL


@pytest.fixture(scope="session")
def admin_credentials() -> tuple[str, str]:
    return os.environ["E2E_ADMIN_EMAIL"], os.environ["E2E_ADMIN_PASSWORD"]
