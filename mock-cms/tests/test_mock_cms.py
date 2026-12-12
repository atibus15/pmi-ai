# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (mock-cms/tests/test_mock_cms.py)
#   Purpose   : Verifies API-key auth, dataset size, mock flags, error scenarios, pagination,
#               availability and determinism.
#   Data flow : tests for DF-3
#   Input     : TestClient
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import os

os.environ["MOCK_CMS_API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)
H = {"X-API-Key": "test-key"}


def test_requires_api_key() -> None:
    assert client.get("/api/v1/devices").status_code == 401
    assert client.get("/api/v1/devices", headers={"X-API-Key": "wrong"}).status_code == 401
    # Like the real PMIJ CMS API, the key may also be sent as ?api_key=
    assert client.get("/api/v1/devices?api_key=wrong").status_code == 401
    assert client.get("/api/v1/devices?api_key=test-key").status_code == 200


def test_dataset_size_and_mock_flags() -> None:
    r = client.get("/api/v1/devices?per_page=500", headers=H)
    body = r.json()
    assert r.headers["X-PMIJ-Mock-Data"] == "true" and body["_mock"] is True
    assert body["meta"]["total"] >= 50
    assert all(d["_mock"] for d in body["data"])
    sites = client.get("/api/v1/sites", headers=H).json()["data"]
    assert len(sites) == 5
    incidents = client.get("/api/v1/incidents?per_page=500&from=2000-01-01T00:00:00Z", headers=H).json()
    assert incidents["meta"]["total"] > 50


def test_error_scenarios_and_logs() -> None:
    offline = client.get("/api/v1/devices/offline", headers=H).json()["data"]
    assert offline and all(d["state"] == "offline" for d in offline)
    dev = offline[0]
    logs = client.get(f"/api/v1/devices/{dev['device_id']}/logs?hours=24", headers=H).json()["data"]
    assert any(entry["code"] == dev["last_error_code"] for entry in logs)
    status = client.get(f"/api/v1/devices/{dev['device_id']}/status", headers=H).json()["data"]
    assert status["state"] == "offline"


def test_pagination_and_filters() -> None:
    p1 = client.get("/api/v1/devices?per_page=10&page=1", headers=H).json()
    p2 = client.get("/api/v1/devices?per_page=10&page=2", headers=H).json()
    assert p1["meta"]["total_pages"] >= 5
    assert {d["device_id"] for d in p1["data"]}.isdisjoint({d["device_id"] for d in p2["data"]})
    site = client.get("/api/v1/devices?site_ids=SITE-01,SITE-02&per_page=500", headers=H).json()["data"]
    assert {d["site"]["id"] for d in site} == {"SITE-01", "SITE-02"}


def test_availability_and_metrics() -> None:
    rows = client.get("/api/v1/availability?per_page=5000", headers=H).json()
    assert rows["meta"]["total"] >= 50 * 25
    assert all(0 <= r["availability"] <= 100 for r in rows["data"])
    hist = client.get("/api/v1/metrics/historical?metric=incidents", headers=H).json()["data"]
    assert hist["points"]
    assert client.get("/api/v1/metrics/historical?metric=bogus", headers=H).status_code == 422


def test_deterministic() -> None:
    a = client.get("/api/v1/devices/DEV-0012", headers=H).json()
    b = client.get("/api/v1/devices/DEV-0012", headers=H).json()
    assert a == b
    assert client.get("/api/v1/devices/DEV-9999", headers=H).status_code == 404
