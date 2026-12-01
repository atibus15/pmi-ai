import os

import pytest

BASE_URL = os.environ.get("E2E_BASE_URL", "http://nginx:8080")


@pytest.fixture(scope="session")
def base_url() -> str:
    return BASE_URL


@pytest.fixture(scope="session")
def admin_credentials() -> tuple[str, str]:
    return os.environ["E2E_ADMIN_EMAIL"], os.environ["E2E_ADMIN_PASSWORD"]
