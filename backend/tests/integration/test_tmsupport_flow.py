# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/integration/test_tmsupport_flow.py)
#   Purpose   : LINE/Telegram support tickets end to end with fake platform clients: access
#               request and approval, ticket + automatic guidance + recovery buttons, staff reply
#               and close (learned resolution), Support desk API permissions, LINE webhook
#               signature, attachments/media route, SQLite import.
#   Data flow : tests for DF-10
#   Input     : fake Telegram/LINE clients, memory storage, mock translation
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
from typing import Any

import pytest
from sqlalchemy import select, text

from tests.conftest import auth
from tests.fakes import MemoryStorage

pytestmark = pytest.mark.integration

ADMIN = "1001"
CLIENT = "5001"
LINE_USER = "U" + "ab" * 16
SECRET = "test-line-channel-secret"


class FakeTelegram:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, Any, Any]] = []
        self.media: list[tuple[str, str, dict[str, Any]]] = []
        self.answers: list[tuple[str, str | None, bool]] = []

    async def send_message(self, chat_id: str, text: str, *, keyboard: Any = None, menu: Any = None) -> None:
        self.sent.append((chat_id, text, keyboard, menu))

    async def send_media(self, chat_id: str, media_type: str, **kw: Any) -> None:
        self.media.append((chat_id, media_type, kw))

    async def answer_callback(self, callback_id: str, text: str | None = None, alert: bool = False) -> None:
        self.answers.append((callback_id, text, alert))

    async def send_typing(self, chat_id: str) -> None:
        return None

    async def download(self, file_id: str, max_bytes: int) -> bytes:
        return b"telegram-file"


class FakeLine:
    def __init__(self) -> None:
        self.replies: list[tuple[str, list[dict[str, Any]]]] = []
        self.pushes: list[tuple[str, list[dict[str, Any]]]] = []

    async def reply(self, token: str, messages: list[dict[str, Any]]) -> None:
        self.replies.append((token, messages))

    async def push(self, to: str, messages: list[dict[str, Any]]) -> None:
        self.pushes.append((to, messages))

    async def content(self, message_id: str, max_bytes: int) -> bytes:
        return b"line-file"

    async def profile_name(self, user_id: str) -> str | None:
        return "Hanako"


def texts(fake: FakeTelegram, user: str) -> list[str]:
    return [t for chat, t, _, _ in fake.sent if chat == user]


def keyboards(fake: FakeTelegram, user: str) -> list[Any]:
    return [k for chat, _, k, _ in fake.sent if chat == user and k is not None]


async def fake_assess(db: Any, req: Any, recorder: Any) -> dict[str, Any] | None:
    if "scent" not in req.report.lower():
        return None
    return {"classification": "likely_incident", "priority": None, "confidence": 0.8,
            "matched_issue": "Scent absent or delayed", "matrix_reference": "TM-SCENT-ABSENT-DELAYED",
            "customer_reply_english": "Automatic initial guidance. Vendor support will confirm the final classification.",
            "missing_information": ["Time the issue occurred"],
            "first_line_actions": ["Reload the app.", "Restart the PC.", "Share a photo of the screen."],
            "historical_matches": [], "sources": [{"ref": "TM-SCENT-ABSENT-DELAYED"}]}


@pytest.fixture
def tm(database: None, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from app.core.config import get_settings
    from app.tmsupport import delivery, guidance, media

    s = get_settings()
    for name, value in {"tmsupport_enabled": True, "tmsupport_telegram_admin_ids": [ADMIN], "tmsupport_line_admin_ids": [],
                        "tmsupport_line_channel_access_token": "line-token", "tmsupport_line_channel_secret": SECRET,
                        "tmsupport_public_base_url": "https://support.example.test", "openai_api_key": None}.items():
        monkeypatch.setattr(s, name, value)
    telegram, line, storage = FakeTelegram(), FakeLine(), MemoryStorage()
    delivery.set_channels(delivery.Channels(telegram=telegram, line=line))  # type: ignore[arg-type]
    monkeypatch.setattr(media, "storage", lambda: storage)
    monkeypatch.setattr(guidance, "assess_report", fake_assess)
    yield {"telegram": telegram, "line": line, "storage": storage}
    delivery.set_channels(None)


async def _event(*args: Any, **kw: Any) -> None:
    from app.tmsupport.bot import handle_event
    from app.tmsupport.delivery import drain_background

    await handle_event(*args, **kw)
    await drain_background()


async def test_access_request_ticket_guidance_reply_and_close(tm: dict[str, Any], app_client, tokens) -> None:
    from app.core.db import session_scope
    from app.models import TmAccount, TmAssessment, TmRegistration, TmResolution, TmTicket
    from app.tmsupport.guidance import similar_resolutions

    tg: FakeTelegram = tm["telegram"]
    # 1. An unknown user must request access first; admins get approve/reject buttons.
    await _event(CLIENT, "Taro Yamada", text="/start")
    assert "To request access" in texts(tg, CLIENT)[-1]
    await _event(CLIENT, "Taro Yamada", text="/new scent is late")  # not approved yet
    assert "not registered" in texts(tg, CLIENT)[-1]
    await _event(CLIENT, "Taro Yamada", text="Taro Yamada")
    async with session_scope() as db:
        reg = (await db.execute(select(TmRegistration).where(TmRegistration.user_id == CLIENT))).scalar_one()
    assert reg.status == "pending" and "New support access request" in texts(tg, ADMIN)[-1]
    approve = keyboards(tg, ADMIN)[-1].rows[0][0].data
    assert approve == f"registration:approve:{reg.id}:operator"
    await _event(CLIENT, "Taro Yamada", callback=approve, callback_id="cb0")  # a client cannot approve
    assert tg.answers[-1][1] == "Only admins and operator admins can approve registrations."
    await _event(ADMIN, "Admin", callback=approve, callback_id="cb1")
    assert "approved as operator" in texts(tg, CLIENT)[-1]
    async with session_scope() as db:
        acct = (await db.execute(select(TmAccount).where(TmAccount.user_id == CLIENT))).scalar_one()
    assert acct.role == "operator"

    # 2. The first message opens a ticket; staff are notified; guidance starts a recovery workflow.
    await _event(CLIENT, "Taro Yamada", text="The scent is delayed on pod 3B")
    async with session_scope() as db:
        ticket = (await db.execute(select(TmTicket).where(TmTicket.client_id == CLIENT)
                                   .order_by(TmTicket.id.desc()))).scalars().first()
        assessment = (await db.execute(select(TmAssessment).where(TmAssessment.ticket_id == ticket.id))).scalar_one()
    tid = ticket.id
    assert any(f"Ticket #{tid} opened" in t for t in texts(tg, CLIENT))
    assert any("🆕 From Taro Yamada" in t for t in texts(tg, ADMIN))
    guidance_text = next(t for t in texts(tg, CLIENT) if "Automatic support guidance" in t)
    assert "Recovery step 1 of 2" in guidance_text and "Translation:" in guidance_text and "photo" not in guidance_text
    assert keyboards(tg, CLIENT)[-1].rows[0][0].data == f"recovery:yes:{assessment.id}"
    await _event(CLIENT, "Taro Yamada", callback=f"recovery:no:{assessment.id}", callback_id="cb2")
    assert "Recovery step 2 of 2" in texts(tg, CLIENT)[-1]
    await _event(ADMIN, "Admin", callback=f"recovery:yes:{assessment.id}", callback_id="cb3")  # not the client's
    assert tg.answers[-1][1] == "This recovery workflow is not available."
    await _event(CLIENT, "Taro Yamada", callback=f"recovery:yes:{assessment.id}", callback_id="cb4")
    assert "Resolved by client" in texts(tg, CLIENT)[-1]

    # 3. Staff reply (translated for the client), then close with the verified resolution.
    await _event(ADMIN, "Admin", text=f"/reply {tid} We are checking the unit")
    assert "We are checking the unit\n\nTranslation / 翻訳:\n[Japanese] We are checking the unit" in texts(tg, CLIENT)[-1]
    await _event(ADMIN, "Admin", text=f"/close {tid}")  # asks for the resolution first
    assert "Describe how ticket" in texts(tg, ADMIN)[-1]
    await _event(ADMIN, "Admin", text="Power cycled the ScentXP unit and waited until ready")
    assert f"Ticket #{tid} is now closed" in texts(tg, CLIENT)[-1]
    async with session_scope() as db:
        assert (await db.get(TmTicket, tid)).status == "closed"
        res = (await db.execute(select(TmResolution).where(TmResolution.ticket_id == tid))).scalar_one()
        assert res.resolution.startswith("Power cycled") and res.approved_by == ADMIN
        precedents = await similar_resolutions(db, "Scent is delayed again on pod 3B")
    assert precedents and precedents[0].ref == f"HIST-{tid}"

    # 4. Support desk API: permissions, queue, detail, reopen + reply.
    base = "/api/v1/tmsupport"
    assert (await app_client.get(f"{base}/tickets", headers=auth(tokens["viewer"]))).status_code == 403
    queue = await app_client.get(f"{base}/tickets?status=all", headers=auth(tokens["support"]))
    assert queue.status_code == 200 and any(t["id"] == tid for t in queue.json())
    detail = (await app_client.get(f"{base}/tickets/{tid}", headers=auth(tokens["support"]))).json()
    assert detail["resolution"]["resolution"].startswith("Power cycled")
    assert detail["assessments"][0]["workflow_status"] == "Resolved by client"
    assert {m["sender_role"] for m in detail["messages"]} == {"client", "assistant", "staff"}
    closed = await app_client.post(f"{base}/tickets/{tid}/reply", json={"message": "hi"}, headers=auth(tokens["support"]))
    assert closed.status_code == 409
    assert (await app_client.post(f"{base}/tickets/{tid}/reopen", headers=auth(tokens["support"]))).status_code == 200
    sent = await app_client.post(f"{base}/tickets/{tid}/reply", json={"message": "Please try again now"},
                                 headers=auth(tokens["support"]))
    assert sent.status_code == 200
    from app.tmsupport.delivery import drain_background

    await drain_background()
    assert "Please try again now" in texts(tg, CLIENT)[-1]
    assert (await app_client.get(f"{base}/accounts", headers=auth(tokens["support"]))).status_code == 403
    accounts = (await app_client.get(f"{base}/accounts", headers=auth(tokens["admin"]))).json()["accounts"]
    assert {(a["user_id"], a["role"], a["configured_admin"]) for a in accounts} >= {(CLIENT, "operator", False),
                                                                                    (ADMIN, "admin", True)}
    assert (await app_client.delete(f"{base}/accounts/telegram/{ADMIN}", headers=auth(tokens["admin"]))).status_code == 409
    bad = await app_client.post(f"{base}/accounts", json={"platform": "line", "user_id": "U123", "name": "x",
                                                          "role": "specialist"}, headers=auth(tokens["admin"]))
    assert bad.status_code == 400


async def test_attachments_and_media_route(tm: dict[str, Any], app_client, tokens) -> None:
    from app.core.db import session_scope
    from app.models import TmAttachment
    from app.tmsupport.bot import IncomingMedia
    from app.tmsupport.store import upsert_account

    async with session_scope() as db:
        await upsert_account(db, CLIENT, "Taro Yamada", "operator")
    tg: FakeTelegram = tm["telegram"]
    await _event(CLIENT, "Taro Yamada", incoming=IncomingMedia("image", b"jpeg-bytes", ".jpg", caption="Screen is black",
                                                               file_id="tg-file-1"))
    assert "Attachment saved" in texts(tg, CLIENT)[-1]
    assert any(chat == ADMIN and kind == "image" and kw.get("file_id") == "tg-file-1" for chat, kind, kw in tg.media)
    async with session_scope() as db:
        att = (await db.execute(select(TmAttachment).where(TmAttachment.file_id == "tg-file-1"))).scalar_one()
    assert att.media_token and tm["storage"].objects
    ok = await app_client.get(f"/webhooks/line/media/{att.media_token}")
    assert ok.status_code == 200 and ok.content == b"jpeg-bytes" and "sandbox" in ok.headers["content-security-policy"]
    assert (await app_client.get("/webhooks/line/media/" + "0" * 32 + ".jpg")).status_code == 404
    assert (await app_client.get("/webhooks/line/media/..%2F..%2Fetc")).status_code == 404
    desk = await app_client.get(f"/api/v1/tmsupport/attachments/{att.id}/content", headers=auth(tokens["support"]))
    assert desk.status_code == 200 and desk.content == b"jpeg-bytes"


async def test_line_webhook_signature_and_reply(tm: dict[str, Any], app_client, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.tmsupport.delivery import drain_background

    line: FakeLine = tm["line"]
    body = json.dumps({"events": [{"type": "message", "replyToken": "rt-1", "source": {"type": "user", "userId": LINE_USER},
                                   "message": {"type": "text", "id": "1", "text": "/id"}},
                                  {"type": "message", "replyToken": "rt-2", "source": {"type": "group", "groupId": "C1"},
                                   "message": {"type": "text", "id": "2", "text": "/id"}}]}).encode()
    sig = base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()
    assert (await app_client.post("/webhooks/line", content=body)).status_code == 401
    assert (await app_client.post("/webhooks/line", content=body, headers={"X-Line-Signature": "bad"})).status_code == 401
    ok = await app_client.post("/webhooks/line", content=body, headers={"X-Line-Signature": sig})
    assert ok.status_code == 200
    await drain_background()
    assert line.replies == [("rt-1", [{"type": "text", "text": LINE_USER, "quickReply": line.replies[0][1][0]["quickReply"]}])]
    assert line.replies[0][1][0]["quickReply"]["items"][0]["action"]["text"] == "📝 Request access / 利用申請"
    monkeypatch.setattr(get_settings(), "tmsupport_enabled", False)
    assert (await app_client.post("/webhooks/line", content=body, headers={"X-Line-Signature": sig})).status_code == 404


async def test_link_bot_account_to_dashboard_user(tm: dict[str, Any], app_client, tokens) -> None:
    from app.core.db import session_scope
    from app.models import User
    from app.tmsupport.store import account_role, staff_ids

    tg: FakeTelegram = tm["telegram"]
    base, staff = "/api/v1/tmsupport", "6001"
    assert (await app_client.post(f"{base}/me/link-code", json={"platform": "telegram"},
                                  headers=auth(tokens["viewer"]))).status_code == 403
    issued = (await app_client.post(f"{base}/me/link-code", json={"platform": "telegram"},
                                    headers=auth(tokens["support"]))).json()
    code = issued["code"]
    assert issued["command"] == f"/link {code}" and len(code) == 9
    line_code = (await app_client.post(f"{base}/me/link-code", json={"platform": "line"},
                                       headers=auth(tokens["support"]))).json()["code"]
    await _event(staff, "Sato", text=f"/link {line_code}")  # a LINE code does not bind a Telegram account
    assert "invalid or has expired" in texts(tg, staff)[-1]
    await _event(staff, "Sato", text=f"/link {code.lower()}")
    assert "now linked to" in texts(tg, staff)[-1] and "Your bot role: specialist" in texts(tg, staff)[-1]
    async with session_scope() as db:
        assert await account_role(db, staff) == "specialist"  # tmsupport:reply on the dashboard
        assert staff in await staff_ids(db)  # receives ticket notifications
    await _event("6002", "Other", text=f"/link {code}")  # single use
    assert "invalid or has expired" in texts(tg, "6002")[-1]
    me = (await app_client.get(f"{base}/me", headers=auth(tokens["support"]))).json()
    assert [(link["user_id"], link["effective_role"]) for link in me["links"]] == [(staff, "specialist")]
    accounts = (await app_client.get(f"{base}/accounts", headers=auth(tokens["admin"]))).json()["accounts"]
    row = next(a for a in accounts if a["user_id"] == staff)
    assert row["linked_user"]["email"] == "t.support@pmij.test" and row["role"] == "operator"

    async def set_active(value: bool) -> None:
        async with session_scope() as db:
            (await db.execute(select(User).where(User.email == "t.support@pmij.test"))).scalar_one().is_active = value

    await set_active(False)
    try:
        async with session_scope() as db:
            assert await account_role(db, staff) is None  # deactivated dashboard user -> no bot access
    finally:
        await set_active(True)
    assert (await app_client.delete(f"{base}/me/links/telegram", headers=auth(tokens["support"]))).status_code == 204
    async with session_scope() as db:
        assert await account_role(db, staff) == "operator"  # baseline role kept, staff rights gone
    await _event(staff, "Sato", text="/unlink")
    assert "not linked" in texts(tg, staff)[-1]
    assert (await app_client.delete(f"{base}/accounts/telegram/{staff}/link",
                                    headers=auth(tokens["admin"]))).status_code == 404


async def test_import_from_standalone_sqlite(tm: dict[str, Any], tmp_path) -> None:
    from app.core.db import session_scope
    from app.models import TmAccount, TmAttachment, TmResolution, TmTicket
    from app.tmsupport.import_sqlite import run

    token = "ab" * 16 + ".jpg"
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / token).write_bytes(b"old-line-image")
    con = sqlite3.connect(tmp_path / "tickets.db")
    con.executescript(f"""
        CREATE TABLE staff (platform TEXT, user_id TEXT, name TEXT, role TEXT, created_at TEXT);
        CREATE TABLE registered_users (platform TEXT, user_id TEXT, name TEXT, role TEXT, created_at TEXT);
        CREATE TABLE tickets (id INTEGER PRIMARY KEY, client_id INTEGER, client_name TEXT, platform TEXT, status TEXT,
                              assigned_to INTEGER, created_at TEXT, updated_at TEXT);
        CREATE TABLE messages (id INTEGER PRIMARY KEY, ticket_id INTEGER, sender_id INTEGER, sender_role TEXT,
                               original_text TEXT, translated_text TEXT, created_at TEXT);
        CREATE TABLE attachments (id INTEGER PRIMARY KEY, ticket_id INTEGER, sender_id INTEGER, media_type TEXT, file_id TEXT,
                                  file_unique_id TEXT, caption TEXT, original_transcript TEXT, translated_transcript TEXT,
                                  created_at TEXT);
        CREATE TABLE resolution_knowledge (id INTEGER PRIMARY KEY, ticket_id INTEGER, issue_summary TEXT, resolution TEXT,
                                           approved_by INTEGER, created_at TEXT, updated_at TEXT);
        CREATE TABLE client_state (platform TEXT, client_id TEXT, active_ticket_id INTEGER);
        INSERT INTO staff VALUES ('telegram', '77', 'Sato', 'specialist', '2026-01-01T00:00:00+00:00');
        INSERT INTO registered_users VALUES ('telegram', '77', 'Sato', 'specialist', '2026-01-01T00:00:00+00:00'),
                                            ('line', '{LINE_USER}', 'Store A', 'operator', '2026-01-01T00:00:00+00:00');
        INSERT INTO tickets VALUES (7, '{LINE_USER}', 'Store A', 'line', 'closed', 77, '2026-01-02T00:00:00+00:00',
                                    '2026-01-03T00:00:00+00:00');
        INSERT INTO messages VALUES (1, 7, 0, 'client', '香りが出ません', 'No scent', '2026-01-02T00:00:00+00:00');
        INSERT INTO attachments VALUES (1, 7, 0, 'image', 'line:{token}', '{token}', NULL, NULL, NULL, '2026-01-02T00:00:00+00:00');
        INSERT INTO resolution_knowledge VALUES (1, 7, 'No scent', 'Refilled the cartridge', 77, '2026-01-03T00:00:00+00:00',
                                                 '2026-01-03T00:00:00+00:00');
        INSERT INTO client_state VALUES ('line', '{LINE_USER}', 7);
    """)
    con.commit()
    con.close()
    async with session_scope() as db:  # the importer refuses to merge into existing tickets
        await db.execute(text("TRUNCATE tmsupport_tickets, tmsupport_accounts, tmsupport_registrations, "
                              "tmsupport_chat_state, tmsupport_outbox RESTART IDENTITY CASCADE"))
    counts = await run(tmp_path / "tickets.db", tmp_path / "media")
    assert counts["tickets"] == 1 and counts["accounts"] == 2 and counts["attachments_without_media"] == 0
    async with session_scope() as db:
        assert (await db.get(TmTicket, 7)).assigned_to == "77"
        att = (await db.execute(select(TmAttachment))).scalar_one()
        assert att.platform == "line" and att.media_token == token and att.file_id is None
        assert (await db.execute(select(TmResolution.resolution))).scalar_one() == "Refilled the cartridge"
        assert {a.role for a in (await db.execute(select(TmAccount))).scalars()} == {"specialist", "operator"}
        new = TmTicket(platform="telegram", client_id="9", client_name="n", status="open")
        db.add(new)
        await db.flush()
        assert new.id == 8  # sequences continue after the imported ticket numbers
    from app.core.config import get_settings

    assert tm["storage"].objects[(get_settings().s3_bucket_documents, f"tmsupport/media/{token}")] == b"old-line-image"
    with pytest.raises(SystemExit):
        await run(tmp_path / "tickets.db", None)
