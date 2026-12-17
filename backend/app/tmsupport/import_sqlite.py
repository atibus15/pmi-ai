# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/import_sqlite.py)
#   Purpose   : One-off import of the standalone tmsupport bot's SQLite database (tickets.db) and
#               LINE media folder into PostgreSQL / object storage, keeping ticket numbers.
#   Data flow : DF-10
#   Input     : tickets.db (read-only), optional media directory
#   Output    : tmsupport_* rows, stored media
#   Used by   : operators (docker compose run --rm api python -m app.tmsupport.import_sqlite ...)
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Usage (from the repository root, with the old files in ./tmsupport):

    docker compose run --rm -v "$PWD/tmsupport:/import:ro" api \
        python -m app.tmsupport.import_sqlite /import/tickets.db --media-dir /import/media

Refuses to run when support tickets already exist. Undelivered notifications are not imported.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text

from app.core.db import worker_session
from app.models import (
    TmAccount,
    TmAssessment,
    TmAttachment,
    TmChatState,
    TmMessage,
    TmRegistration,
    TmResolution,
    TmTicket,
)
from app.tmsupport import media
from app.tmsupport.platforms import infer_platform

SEQUENCED = ("tmsupport_accounts", "tmsupport_registrations", "tmsupport_tickets", "tmsupport_messages",
             "tmsupport_attachments", "tmsupport_assessments", "tmsupport_resolutions")


def _ts(value: Any) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return datetime.now(UTC)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _rows(con: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    exists = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return [dict(r) for r in con.execute(f"SELECT * FROM {table}")] if exists else []  # fixed table names


def _json_list(value: Any) -> list:
    try:
        data = json.loads(value or "[]")
        return data if isinstance(data, list) else []
    except ValueError:
        return []


async def _store_line_file(path: Path, media_type: str) -> dict[str, Any] | None:
    token = path.name
    if not media.TOKEN_RE.match(token) or not path.is_file():
        return None
    data = path.read_bytes()
    suffix = path.suffix.lower()
    ctype = media.CONTENT_TYPE.get(suffix, "application/octet-stream")
    storage = media.storage()
    await storage.aput_bytes(media.bucket(), media.key_for(token), data, ctype)
    out: dict[str, Any] = {"storage_key": media.key_for(token), "media_token": token, "content_type": ctype,
                           "size_bytes": len(data)}
    thumb = path.with_suffix(".jpg")
    if media_type in {"video", "video_note"} and suffix != ".jpg" and thumb.is_file():
        await storage.aput_bytes(media.bucket(), media.key_for(thumb.name), thumb.read_bytes(), "image/jpeg")
        out["thumbnail_token"] = thumb.name
    if media_type in {"video", "video_note", "voice", "audio"}:
        out["duration_ms"] = await media.duration_ms(data, suffix)
    return out


async def run(db_path: Path, media_dir: Path | None) -> dict[str, int]:
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    counts: dict[str, int] = {}
    async with worker_session() as db:
        if (await db.execute(select(func.count()).select_from(TmTicket))).scalar_one():
            raise SystemExit("Support tickets already exist; refusing to import over them.")
        # accounts: staff (admin/specialist) wins over registered_users for the same person
        people: dict[tuple[str, str], dict[str, Any]] = {}
        for row in _rows(con, "registered_users") + _rows(con, "staff"):
            uid = str(row["user_id"])
            key = (row.get("platform") or infer_platform(uid), uid)
            if key not in people or row["role"] in {"admin", "specialist"}:
                people[key] = row
        for (platform, uid), row in people.items():
            db.add(TmAccount(platform=platform, user_id=uid, name=str(row.get("name") or f"User {uid}")[:120],
                             role=row["role"], created_at=_ts(row.get("created_at")), updated_at=_ts(row.get("created_at"))))
        counts["accounts"] = len(people)
        regs = _rows(con, "registration_requests")
        for row in regs:
            reviewer = f"{row.get('reviewed_platform') or ''}:{row['reviewed_by']}" if row.get("reviewed_by") else None
            db.add(TmRegistration(id=row["id"], platform=row["platform"], user_id=str(row["user_id"]), name=row.get("name"),
                                  status=row["status"], assigned_role=row.get("assigned_role"),
                                  requested_at=_ts(row.get("requested_at")), reviewed_by=reviewer,
                                  reviewed_at=_ts(row["reviewed_at"]) if row.get("reviewed_at") else None))
        counts["registrations"] = len(regs)
        tickets = _rows(con, "tickets")
        for row in tickets:
            db.add(TmTicket(id=row["id"], platform=row.get("platform") or infer_platform(row["client_id"]),
                            client_id=str(row["client_id"]), client_name=str(row["client_name"])[:255],
                            status=row["status"], assigned_to=str(row["assigned_to"]) if row.get("assigned_to") else None,
                            created_at=_ts(row["created_at"]), updated_at=_ts(row["updated_at"])))
        counts["tickets"] = len(tickets)
        await db.flush()
        messages = _rows(con, "messages")
        for row in messages:
            assistant = row["sender_role"] == "assistant"
            db.add(TmMessage(id=row["id"], ticket_id=row["ticket_id"], sender_id="assistant" if assistant else str(row["sender_id"]),
                             sender_name="Support Assistant" if assistant else "", sender_role=row["sender_role"],
                             original_text=row["original_text"], translated_text=row["translated_text"],
                             created_at=_ts(row["created_at"])))
        counts["messages"] = len(messages)
        await db.flush()
        attachments, missing_media = _rows(con, "attachments"), 0
        for row in attachments:
            file_id = str(row["file_id"])
            fields: dict[str, Any] = {"platform": "telegram", "file_id": file_id}
            if file_id.startswith("line:"):
                fields = {"platform": "line", "file_id": None}
                stored = await _store_line_file(media_dir / file_id[5:], row["media_type"]) if media_dir else None
                if stored:
                    fields |= stored
                else:
                    missing_media += 1
            db.add(TmAttachment(id=row["id"], ticket_id=row["ticket_id"], sender_id=str(row["sender_id"]),
                                media_type=row["media_type"], caption=row.get("caption"),
                                original_transcript=row.get("original_transcript"),
                                translated_transcript=row.get("translated_transcript"),
                                created_at=_ts(row["created_at"]), **fields))
        counts["attachments"], counts["attachments_without_media"] = len(attachments), missing_media
        assessments = _rows(con, "incident_assessments")
        for row in assessments:
            db.add(TmAssessment(
                id=row["id"], ticket_id=row["ticket_id"], source_message_id=row["source_message_id"],
                classification=row["classification"], priority=row.get("priority"), confidence=float(row["confidence"] or 0),
                matched_issue=row.get("matched_issue"), matrix_reference=row.get("matrix_reference"),
                response_english=row["response_english"], response_japanese=row["response_japanese"],
                category=row.get("category"), workflow_status=row.get("workflow_status"),
                actions=_json_list(row.get("actions_json")), missing_information=_json_list(row.get("missing_information_json")),
                sources=[], current_step=int(row.get("current_step") or 0),
                recovery_complete=bool(row.get("recovery_complete")), created_at=_ts(row["created_at"])))
        counts["assessments"] = len(assessments)
        resolutions = _rows(con, "resolution_knowledge")
        for row in resolutions:
            db.add(TmResolution(id=row["id"], ticket_id=row["ticket_id"], issue_summary=row["issue_summary"],
                                resolution=row["resolution"], approved_by=str(row["approved_by"]),
                                created_at=_ts(row["created_at"]), updated_at=_ts(row["updated_at"])))
        counts["resolutions"] = len(resolutions)
        ticket_ids = {row["id"] for row in tickets}
        states: dict[tuple[str, str], TmChatState] = {}
        for table, id_col, attr in (("client_state", "client_id", "active_ticket_id"),
                                    ("staff_state", "staff_id", "active_staff_ticket_id")):
            for row in _rows(con, table):
                uid = str(row[id_col])
                key = (row.get("platform") or infer_platform(uid), uid)
                state = states.setdefault(key, TmChatState(platform=key[0], user_id=uid, pending={}))
                if row["active_ticket_id"] in ticket_ids:
                    setattr(state, attr, row["active_ticket_id"])
        db.add_all(states.values())
        counts["chat_states"] = len(states)
        await db.flush()
        for table in SEQUENCED:
            await db.execute(text(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                                  f"COALESCE((SELECT MAX(id) FROM {table}), 0) + 1, false)"))
    con.close()
    return counts


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Import the standalone tmsupport bot's tickets.db")
    parser.add_argument("database", type=Path)
    parser.add_argument("--media-dir", type=Path, default=None, help="the old bot's media/ folder (LINE attachments)")
    args = parser.parse_args(argv)
    if not args.database.is_file():
        sys.exit(f"Not found: {args.database}")
    counts = asyncio.run(run(args.database, args.media_dir))
    print(json.dumps(counts, indent=2))


if __name__ == "__main__":
    main()
