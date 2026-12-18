# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/integration/test_reports_admin.py)
#   Purpose   : Verifies report generation/download/authorization, cancel/retry, schedules, Rails
#               assertions, admin permissions, secret protection, login, health.
#   Data flow : tests for DF-1, DF-6, DF-7, DF-8
#   Input     : API client + fakes
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import io
import time
import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest
from openpyxl import load_workbook

from tests.conftest import auth

pytestmark = pytest.mark.integration


async def test_report_generation_and_authorized_download(app_client, tokens, indexed_samples, storage) -> None:
    today = datetime.now(UTC).date()
    spec = {"report_type": "operations_weekly", "period_start": str(today - timedelta(days=7)),
            "period_end": str(today - timedelta(days=1)), "formats": ["pdf", "xlsx", "html"], "sla_target": 99.0}
    r = await app_client.post("/api/v1/reports", json=spec, headers=auth(tokens["operator"]))
    assert r.status_code == 202, r.text
    report_id = r.json()["id"]
    await app_client.drain()
    report = (await app_client.get(f"/api/v1/reports/{report_id}", headers=auth(tokens["operator"]))).json()
    assert report["status"] == "completed", report.get("error")
    assert {f["format"] for f in report["files"]} == {"pdf", "xlsx", "html"}
    snap = report["snapshots"][0]
    assert snap["record_counts"]["devices"] == 4 and len(snap["content_hash"]) == 64
    assert snap["metrics"]["incident_count"] >= 1 and snap["metrics"]["availability_pct"] is not None

    files = {f["format"]: f for f in report["files"]}
    pdf = await app_client.get(files["pdf"]["download_url"], headers=auth(tokens["operator"]))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert "attachment" in pdf.headers["content-disposition"]
    xlsx = await app_client.get(files["xlsx"]["download_url"], headers=auth(tokens["operator"]))
    wb = load_workbook(io.BytesIO(xlsx.content))
    assert "Summary" in wb.sheetnames
    html = await app_client.get(files["html"]["download_url"], headers=auth(tokens["operator"]))
    assert "sandbox" in html.headers["content-security-policy"]

    # Other users cannot see or download it; admins (reports:read_all) can.
    assert (await app_client.get(f"/api/v1/reports/{report_id}", headers=auth(tokens["north"]))).status_code == 404
    assert (await app_client.get(files["pdf"]["download_url"], headers=auth(tokens["north"]))).status_code == 404
    assert (await app_client.get(f"/api/v1/reports/{report_id}", headers=auth(tokens["admin"]))).status_code == 200


async def test_report_preview_inline_and_ticket_bound(app_client, tokens) -> None:
    today = datetime.now(UTC).date()
    spec = {"report_type": "availability", "period_start": str(today - timedelta(days=3)),
            "period_end": str(today - timedelta(days=1)), "formats": ["pdf", "xlsx", "html"]}
    rid = (await app_client.post("/api/v1/reports", json=spec, headers=auth(tokens["operator"]))).json()["id"]
    await app_client.drain()
    report = (await app_client.get(f"/api/v1/reports/{rid}", headers=auth(tokens["operator"]))).json()
    files = {f["format"]: f for f in report["files"]}
    base = f"/api/v1/reports/{rid}/files"

    # Bearer (Rails gateway): inline, framable by our own origin only.
    pdf = await app_client.get(f"{base}/{files['pdf']['file_id']}/preview", headers=auth(tokens["operator"]))
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert pdf.headers["content-disposition"].startswith("inline")
    assert pdf.headers["x-frame-options"] == "SAMEORIGIN"
    assert pdf.headers["content-security-policy"] == "frame-ancestors 'self'"

    # Ticket (iframe in the dashboard): no bearer header needed; HTML stays sandboxed.
    link = await app_client.post(f"{base}/{files['html']['file_id']}/preview-link", headers=auth(tokens["operator"]))
    assert link.status_code == 200 and link.json()["expires_in"] <= 300
    html = await app_client.get(link.json()["url"])
    assert html.status_code == 200 and html.headers["content-security-policy"].startswith("sandbox allow-scripts;")
    assert "frame-ancestors 'self'" in html.headers["content-security-policy"]

    # The ticket is bound to its file, is not an access token, and other users cannot get one.
    ticket = link.json()["url"].split("ticket=", 1)[1]
    other = await app_client.get(f"{base}/{files['pdf']['file_id']}/preview?ticket={ticket}")
    assert other.status_code == 401
    assert (await app_client.get(f"/api/v1/reports/{rid}", headers=auth(ticket))).status_code == 401
    assert (await app_client.get(f"{base}/{files['pdf']['file_id']}/preview")).status_code == 401
    assert (await app_client.post(f"{base}/{files['pdf']['file_id']}/preview-link",
                                  headers=auth(tokens["north"]))).status_code == 404
    # Spreadsheets are not previewable.
    xlsx = await app_client.post(f"{base}/{files['xlsx']['file_id']}/preview-link", headers=auth(tokens["operator"]))
    assert xlsx.status_code == 400


async def test_report_site_authorization(app_client, tokens) -> None:
    today = datetime.now(UTC).date()
    spec = {"report_type": "site_performance", "period_start": str(today - timedelta(days=3)),
            "period_end": str(today - timedelta(days=1)), "site_ids": ["SITE-02"]}
    assert (await app_client.post("/api/v1/reports", json=spec, headers=auth(tokens["north"]))).status_code == 403
    assert (await app_client.post("/api/v1/reports", json=spec, headers=auth(tokens["viewer"]))).status_code == 403


async def test_report_cancel_and_retry(app_client, tokens) -> None:
    today = datetime.now(UTC).date()
    spec = {"report_type": "availability", "period_start": str(today - timedelta(days=3)),
            "period_end": str(today - timedelta(days=1)), "formats": ["xlsx"]}
    rid = (await app_client.post("/api/v1/reports", json=spec, headers=auth(tokens["operator"]))).json()["id"]
    cancelled = await app_client.post(f"/api/v1/reports/{rid}/cancel", headers=auth(tokens["operator"]))
    assert cancelled.json()["status"] == "cancelled"
    await app_client.drain()
    assert (await app_client.get(f"/api/v1/reports/{rid}", headers=auth(tokens["operator"]))).json()["status"] == "cancelled"
    retried = await app_client.post(f"/api/v1/reports/{rid}/retry", headers=auth(tokens["operator"]))
    assert retried.status_code == 202
    await app_client.drain()
    final = (await app_client.get(f"/api/v1/reports/{rid}", headers=auth(tokens["operator"]))).json()
    assert final["status"] == "completed" and len(final["runs"]) == 2


async def test_report_schedule_dispatch(app_client, tokens) -> None:
    body = {"name": "Nightly", "cron": "0 2 * * *", "report_type": "operations_daily", "period_days": 1, "formats": ["xlsx"]}
    r = await app_client.post("/api/v1/report-schedules", json=body, headers=auth(tokens["operator"]))
    assert r.status_code == 201, r.text
    sched_id = r.json()["id"]
    bad = await app_client.post("/api/v1/report-schedules", json={**body, "cron": "not a cron"}, headers=auth(tokens["operator"]))
    assert bad.status_code == 422
    from sqlalchemy import update

    from app.core.db import session_scope
    from app.models import ReportSchedule
    from app.workers.scheduling import dispatch_due_schedules

    async with session_scope() as db:
        await db.execute(update(ReportSchedule).where(ReportSchedule.id == uuid.UUID(sched_id))
                         .values(next_run_at=datetime.now(UTC) - timedelta(minutes=1)))
    async with session_scope() as db:
        created = await dispatch_due_schedules(db)
    assert len(created) == 1
    await app_client.drain()
    report = (await app_client.get(f"/api/v1/reports/{created[0]}", headers=auth(tokens["operator"]))).json()
    assert report["source"] == "schedule" and report["status"] == "completed"


async def test_chat_report_request_creates_attachment(app_client, tokens) -> None:
    r = await app_client.post("/api/v1/chat", json={"message": "Create an incident analysis report for the last 14 days as excel"},
                              headers=auth(tokens["operator"]))
    msg = r.json()["message"]
    assert msg["mode"] == "workflow" and msg["attachments"]
    assert msg["attachments"][0]["meta"]["status"] in {"queued", "completed"}
    await app_client.drain()


async def test_rails_assertion_auth_and_site_sync(app_client, database) -> None:
    from app.core.config import get_settings

    s = get_settings()
    now = int(time.time())
    token = jwt.encode({"iss": s.rails_assertion_issuer, "aud": s.jwt_audience, "sub": "rails-77", "iat": now, "exp": now + 60,
                        "jti": uuid.uuid4().hex, "email": "rails.user@cms.test", "name": "Rails User", "roles": ["operator"],
                        "site_ids": ["SITE-02"]}, s.rails_assertion_secret, algorithm="HS256")
    me = (await app_client.get("/api/v1/auth/me", headers=auth(token))).json()
    assert me["email"] == "rails.user@cms.test" and me["site_ids"] == ["SITE-02"] and me["auth_source"] == "rails"
    forged = jwt.encode({"iss": s.rails_assertion_issuer, "aud": s.jwt_audience, "sub": "x", "iat": now, "exp": now + 60,
                         "jti": "j"}, "not-the-secret-not-the-secret-0000", algorithm="HS256")
    assert (await app_client.get("/api/v1/auth/me", headers=auth(forged))).status_code == 401
    assert (await app_client.get("/api/v1/auth/me")).status_code == 401


async def test_admin_permissions_and_no_secret_exposure(app_client, tokens) -> None:
    assert (await app_client.get("/api/v1/admin/users", headers=auth(tokens["operator"]))).status_code == 403
    body = {"name": "openai-main", "provider": "openai", "model": "gpt-4.1-mini", "api_key_env_var": "OPENAI_API_KEY"}
    created = await app_client.post("/api/v1/admin/providers", json=body, headers=auth(tokens["admin"]))
    assert created.status_code == 201
    assert "api_key" not in created.json() and created.json()["api_key_env_var"] == "OPENAI_API_KEY"
    exfil = await app_client.post("/api/v1/admin/providers", json={**body, "name": "x", "api_key_env_var": "JWT_SECRET"},
                                  headers=auth(tokens["admin"]))
    assert exfil.status_code == 422
    providers = (await app_client.get("/api/v1/admin/providers", headers=auth(tokens["admin"]))).text
    from app.core.config import get_settings

    assert get_settings().jwt_secret not in providers
    cms = {"name": "evil", "base_url": "http://169.254.169.254", "secret_env_var": "MCP_SERVICE_TOKEN", "endpoints": []}
    assert (await app_client.put("/api/v1/admin/cms/connections/evil", json=cms, headers=auth(tokens["admin"]))).status_code == 422


async def test_local_login_and_dev_token(app_client, database) -> None:
    from app.core.config import get_settings

    s = get_settings()
    ok = await app_client.post("/api/v1/auth/login", json={"email": s.bootstrap_admin_email, "password": s.bootstrap_admin_password})
    assert ok.status_code == 200 and ok.json()["access_token"]
    bad = await app_client.post("/api/v1/auth/login", json={"email": s.bootstrap_admin_email, "password": "nope"})
    assert bad.status_code == 401
    # Dev token endpoint is disabled unless ENABLE_DEV_AUTH=true.
    assert (await app_client.post("/api/v1/auth/dev-token", json={"persona": "admin"})).status_code == 404


async def test_chart_options_and_scheduled_charts(app_client, tokens) -> None:
    from app.workers.scheduling import spec_from_template

    opts = (await app_client.get("/api/v1/report-chart-options", headers=auth(tokens["viewer"]))).json()
    assert len(opts["types"]) == 13 and opts["families"]["scentxp_sessions"] == "sessions"
    assert {"flavours", "day_hour"} <= {d["key"] for d in opts["datasets"]["sessions"]}
    body = {"name": "Weekly flavours", "cron": "0 6 * * 1", "report_type": "scentxp_sessions",
            "charts": [{"type": "donut", "data": "flavours"}, {"type": "heatmap", "data": None}]}
    created = await app_client.post("/api/v1/report-schedules", json=body, headers=auth(tokens["admin"]))
    assert created.status_code == 201, created.text
    template = created.json()["spec_template"]
    assert [c.type for c in spec_from_template(template).charts] == ["doughnut", "heatmap"]
    bad = await app_client.post("/api/v1/report-schedules", json={**body, "charts": [{"type": "hologram"}]},
                                headers=auth(tokens["admin"]))
    assert bad.status_code == 422


async def test_session_renewal(app_client, tokens) -> None:
    from app.core.config import get_settings
    from app.security.tokens import create_access_token, decode_access_token

    s = get_settings()
    old = decode_access_token(tokens["viewer"])
    short = create_access_token(uuid.UUID(old["sub"]), ttl=60)
    r = await app_client.post("/api/v1/auth/refresh", headers=auth(short))
    assert r.status_code == 200 and r.json()["expires_in"] == 2 * 24 * 3600
    new = decode_access_token(r.json()["access_token"])
    assert new["sub"] == old["sub"] and abs(new["exp"] - time.time() - 2 * 24 * 3600) < 30
    # An expired session cannot be renewed.
    expired = create_access_token(uuid.UUID(old["sub"]), ttl=-10)
    assert (await app_client.post("/api/v1/auth/refresh", headers=auth(expired))).status_code == 401
    assert (await app_client.post("/api/v1/auth/refresh")).status_code == 401
    # A short-lived Rails assertion is valid, but must not become a long-lived session.
    now = int(time.time())
    rails = jwt.encode({"iss": s.rails_assertion_issuer, "aud": s.jwt_audience, "sub": "renew-1", "iat": now,
                        "exp": now + 60, "jti": uuid.uuid4().hex, "email": "renew@rails.test", "name": "R",
                        "roles": ["viewer"], "site_ids": []}, s.rails_assertion_secret, algorithm="HS256")
    assert (await app_client.get("/api/v1/auth/me", headers=auth(rails))).status_code == 200
    assert (await app_client.post("/api/v1/auth/refresh", headers=auth(rails))).status_code == 403


async def test_health_endpoints(app_client, database) -> None:
    assert (await app_client.get("/health/live")).json()["status"] == "alive"
    ready = (await app_client.get("/health/ready")).json()
    assert ready["checks"]["database"]["status"] == "ok"
    assert ready["checks"]["database"]["migration"] == "0003_tmsupport_links"
