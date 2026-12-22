# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/guidance.py)
#   Purpose   : Automatic incident guidance for a client message (shared RAG assessment from
#               services/tmsupport.py + verified precedents from closed tickets), the first-line
#               recovery workflow and learning verified resolutions on close.
#   Data flow : DF-10 (uses DF-5 retrieval)
#   Input     : ticket id, client message (English)
#   Output    : tmsupport_assessments rows, guidance messages to client and staff
#   Used by   : tmsupport/bot.py, api/v1/tmsupport.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Guidance never invents: no relevant documented issue and no similar verified precedent -> no message.
The customer always sees it labelled as automatic guidance; vendor staff confirm the classification."""

from __future__ import annotations

import re
import unicodedata

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.types import UsageRecorder
from app.core.config import get_settings
from app.core.db import session_scope
from app.core.logging import get_logger
from app.models import TmAssessment, TmMessage, TmResolution, TmTicket
from app.services.audit import audit
from app.services.tmsupport import AssessRequest, HistoricalResolution, assess_report
from app.services.usage import persist_usage
from app.tmsupport import pod_buttons
from app.tmsupport.delivery import notify
from app.tmsupport.platforms import Button, Keyboard
from app.tmsupport.pod_buttons import readable_step
from app.tmsupport.store import add_message, now, ticket_header, ticket_recipients
from app.tmsupport.translation import translate_for_target

log = get_logger(__name__)

# ------------------------------------------------------------------ precedent retrieval (from the original bot)
_WORDS = re.compile(r"[a-z0-9]+")
_STOP = frozenset({
    "a", "an", "and", "are", "at", "be", "been", "but", "by", "can", "could", "do", "does", "for", "from", "has", "have",
    "help", "how", "i", "in", "is", "it", "me", "my", "not", "of", "on", "or", "our", "please", "should", "the", "this",
    "to", "us", "was", "we", "what", "with", "working", "issue", "problem", "you", "your"})
_SPELLING = {"recognised": "recognized", "recognise": "recognize", "flavour": "flavor", "colour": "color",
             "behaviour": "behavior"}
_CONCEPTS = {
    "failure": "fail failed failing failure fault broken unavailable absent missing gone",
    "response": "react reacting respond responding responsive unresponsive freeze frozen stuck touch",
    "intermittent": "intermittent unstable instability glitch glitching flicker flickering shaking",
    "slow": "slow delayed delay lag lagging performance",
    "display": "screen display monitor touchscreen black blank",
    "application": "app application software ux interface browser windows",
    "totem": "totem object recognition recognize recognized detect detected sticker",
    "scent": "scent smell fragrance aroma flavor flavour dispenser scentxp",
    "audio": "audio sound speaker volume mute silent",
    "lighting": "light lighting led illumination flower",
    "control": "control controller panel button",
    "power": "power restart reboot shutdown startup cycle off",
    "reload": "reload refresh relaunch",
    "content": "content asset media copy image video sku campaign",
    "incorrect": "wrong incorrect mismatch mismatched differs erroneous",
    "integration": "integration connectivity connection network wifi storeui server",
    "change": "change update replace revise modification configuration config select switch",
    "evidence": "evidence photo photograph screenshot video record time",
    "location": "location table pod station device",
    "procedure": "procedure steps instructions troubleshoot troubleshooting recovery fix action check",
    "damage": "damage damaged physical mechanical cracked",
    "ticket": "ticket support helpdesk escalate escalation report",
}
_ALIASES: dict[str, set[str]] = {}
for _concept, _terms in _CONCEPTS.items():
    for _alias in _terms.split():
        _ALIASES.setdefault(_alias, set()).add(_concept)


def tokens(text: str) -> set[str]:
    result: set[str] = set()
    for raw in _WORDS.findall(unicodedata.normalize("NFKC", str(text)).casefold()):
        word = _SPELLING.get(raw, raw)
        if word in _STOP:
            continue
        result.add(word)
        if word.endswith("ies") and len(word) > 4:
            result.add(word[:-3] + "y")
        elif word.endswith("ing") and len(word) > 5:
            result.add(word[:-3])
            if word[-4] == word[-5]:
                result.add(word[:-4])
        elif word.endswith("ed") and len(word) > 4:
            result.add(word[:-2])
        elif word.endswith("s") and len(word) > 3:
            result.add(word[:-1])
    for word in tuple(result):
        result.update(_ALIASES.get(word, ()))
    return result


async def similar_resolutions(db: AsyncSession, report: str, limit: int = 3) -> list[HistoricalResolution]:
    """Vendor-verified resolutions of closed tickets whose issue clearly overlaps the report."""
    query = tokens(report)
    rows = (await db.execute(select(TmResolution).order_by(TmResolution.updated_at.desc()).limit(500))).scalars()
    scored = []
    for row in rows:
        overlap = query & tokens(row.issue_summary)
        score = sum(3 if len(w) >= 7 else 1 for w in overlap)
        if score >= 4:
            scored.append((score, HistoricalResolution(ref=f"HIST-{row.ticket_id}", issue=row.issue_summary[:2000],
                                                       resolution=row.resolution[:2000])))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [item for _, item in scored[:limit]]


# ------------------------------------------------------------------ workflow helpers
_CATEGORIES = (
    ("Totem / Interaction", ("totem", "recognition", "interaction", "touch")),
    ("Screen / Application", ("screen", "display", "application", "browser", "windows", "ux")),
    ("Audio", ("audio", "volume", "sound")),
    ("Scent", ("scent", "fragrance", "smell")),
    ("Lighting", ("light", "lighting")),
    ("Content", ("content", "sku", "copy", "image", "video")),
    ("Integration", ("storeui", "integration", "network")),
    ("Hardware", ("hardware", "physical", "control panel")),
)
_EVIDENCE_REQUEST = re.compile(r"\b(record|photo|photograph|video|screenshot|share (?:a|the))\b", re.IGNORECASE)
_UNRESOLVED = re.compile(r"\b(not working|still (?:not working|broken|failing)|unresolved|did not work|didn't work|"
                         r"not fixed|same issue)\b")
_RESOLVED = re.compile(r"\b(it'?s working now|it is working now|working now|works now|resolved|fixed now|"
                       r"issue is fixed|problem is fixed|all good now)\b")


def category(matched_issue: str | None, report: str = "") -> str:
    text = f"{report} {matched_issue or ''}".casefold()
    for name, words in _CATEGORIES:
        if any(w in text for w in words):
            return name
    return "General Support"


def recovery_text_intent(text: str) -> str | None:
    """Clear client recovery confirmations ("it's working now" / "still broken") without a model."""
    value = " ".join((text or "").casefold().split())
    if _UNRESOLVED.search(value) or any(p in value for p in ("まだ直っていません", "まだ動きません", "未解決", "解決していません")):
        return "no"
    if _RESOLVED.search(value) or any(p in value for p in ("解決しました", "直りました", "復旧しました", "動いています",
                                                            "動作しています", "正常に動いています")):
        return "yes"
    return None


def recovery_steps(actions: list[str]) -> list[str]:
    """Split compound instructions into single steps and drop evidence requests (they cannot 'resolve' anything)."""
    steps: list[str] = []
    for action in actions:
        steps.extend(p.strip() for p in re.split(r";\s*|(?<=[.!?])\s+(?=[A-Z])", str(action).strip()) if p.strip())
    return [readable_step(s) for s in steps if not _EVIDENCE_REQUEST.search(s)]


def recovery_keyboard(assessment_id: int, pod_rows: list[list[Button]] | None = None) -> Keyboard:
    """Yes/No for the recovery step, after any Pod action buttons for that step (see tmsupport/pod_buttons.py)."""
    return Keyboard([*(pod_rows or []), [Button("Yes, resolved / 解決した", f"recovery:yes:{assessment_id}"),
                                         Button("No, continue / 未解決", f"recovery:no:{assessment_id}")]])


def bilingual(header: str, english: str, japanese: str) -> str:
    return f"{header}\n\nOriginal:\n{english}\n\nTranslation:\n{japanese}"


# ------------------------------------------------------------------ guidance
async def run_guidance(ticket_id: int, source_message_id: int, english_report: str) -> None:
    """Assess one client message (background task). Every failure is logged, never shown to the client."""
    try:
        await _run_guidance(ticket_id, source_message_id, english_report)
    except Exception:
        log.exception("tmsupport_guidance_failed", ticket_id=ticket_id)


async def _run_guidance(ticket_id: int, source_message_id: int, english_report: str) -> None:
    report = english_report.strip()[:8000]
    if not report:
        return
    async with session_scope() as db:
        history = await similar_resolutions(db, report)
        recorder = UsageRecorder()
        assessment = await assess_report(db, AssessRequest(report=report, ticket_ref=str(ticket_id), history=history),
                                         recorder)
        await persist_usage(db, recorder, user_id=None, request_id=f"tmsupport:{ticket_id}")
        await audit(db, action="tmsupport.assess", resource_type="tmsupport_ticket", resource_id=str(ticket_id),
                    details={"classification": assessment["classification"] if assessment else None,
                             "matrix_reference": assessment["matrix_reference"] if assessment else None,
                             "confidence": assessment["confidence"] if assessment else None,
                             "sources": [s["ref"] for s in assessment["sources"]] if assessment else []})
    if not assessment or assessment["confidence"] < get_settings().tmsupport_min_confidence:
        return
    async with session_scope() as db:
        newer = (await db.execute(select(TmMessage.original_text, TmMessage.translated_text).where(
            TmMessage.ticket_id == ticket_id, TmMessage.sender_role == "client", TmMessage.id > source_message_id))).all()
    if any(recovery_text_intent(r.translated_text) == "yes" or recovery_text_intent(r.original_text) == "yes" for r in newer):
        return  # the client already confirmed it works again
    cat = category(assessment.get("matched_issue"), report)
    actions = recovery_steps(assessment.get("first_line_actions") or [])
    missing = list(assessment.get("missing_information") or [])
    status = "First-Line Recovery" if actions else "Awaiting Information"
    lines = ["Automatic support guidance", f"Category: {cat}", f"Status: {status}"]
    if assessment["classification"] == "how_to":
        lines += ["", assessment["customer_reply_english"].strip()]
    if actions:
        lines += ["", f"Recovery step 1 of {len(actions)}:", actions[0], "", "Did this resolve the issue?"]
    elif missing:
        lines += ["", "Information needed:", *(f"- {m}" for m in missing)]
    elif assessment["classification"] != "how_to":
        lines += ["", assessment["customer_reply_english"].strip()]
    english = "\n".join(lines)
    japanese = await translate_for_target(english, "Japanese")
    async with session_scope() as db:
        ticket = await db.get(TmTicket, ticket_id)
        exists = (await db.execute(select(TmAssessment.id).where(
            TmAssessment.source_message_id == source_message_id))).scalar_one_or_none()
        if ticket is None or exists is not None or await db.get(TmMessage, source_message_id) is None:
            return
        row = TmAssessment(
            ticket_id=ticket_id, source_message_id=source_message_id, classification=assessment["classification"],
            priority=assessment.get("priority"), confidence=assessment["confidence"],
            matched_issue=assessment.get("matched_issue"), matrix_reference=assessment.get("matrix_reference"),
            response_english=english, response_japanese=japanese, category=cat, workflow_status=status,
            actions=actions, missing_information=missing, sources=assessment.get("sources") or [],
            current_step=0, recovery_complete=False, created_at=now())
        db.add(row)
        await add_message(db, ticket, sender_id="assistant", sender_role="assistant", original=english,
                          translated=japanese, sender_name="Support Assistant")
        await db.flush()
        client_text = bilingual(await ticket_header(db, ticket_id), english, japanese)
        staff_text = f"{await ticket_header(db, ticket_id, True)}\n\n{english}"
        recipients = await ticket_recipients(db, ticket)
        client_id, assessment_id = ticket.client_id, row.id
        # Pod action buttons only for recipients bound to a dashboard user with pod:control (often nobody).
        pod_rows: dict[str, list[list[Button]]] = {}
        if actions:
            for uid in [client_id, *recipients]:
                if uid and uid not in pod_rows:
                    pod_rows[uid] = await pod_buttons.offer(db, recipient_id=uid, ticket=ticket, assessment=row,
                                                            step=actions[0])
    await notify(client_id, client_text,
                 recovery_keyboard(assessment_id, pod_rows.get(client_id)) if actions else None)
    for staff_id in recipients:
        await notify(staff_id, staff_text, Keyboard(pod_rows[staff_id]) if pod_rows.get(staff_id) else None)


async def recovery_step(db: AsyncSession, assessment: TmAssessment, decision: str) -> tuple[str, bool]:
    """Advance the workflow after a Yes/No. Returns (English message, whether to ask again)."""
    if decision == "yes":
        assessment.recovery_complete, assessment.workflow_status = True, "Resolved by client"
        return (f"Category: {assessment.category}\nStatus: Resolved by client during first-line recovery\n\n"
                "Thank you. Recovery has stopped. Vendor support can review and confirm the outcome."), False
    actions = list(assessment.actions or [])
    nxt = assessment.current_step + 1
    if nxt < len(actions):
        assessment.current_step = nxt
        return (f"Category: {assessment.category}\nStatus: First-Line Recovery\n\n"
                f"Recovery step {nxt + 1} of {len(actions)}:\n{actions[nxt]}\n\nDid this resolve the issue?"), True
    assessment.recovery_complete, assessment.workflow_status = True, "Escalated to Support"
    text = (f"Category: {assessment.category}\nStatus: Escalated to Support\n\n"
            "The approved first-line recovery steps are complete and the issue remains unresolved.")
    missing = list(assessment.missing_information or [])
    if missing:
        text += "\n\nPlease provide:\n" + "\n".join(f"- {m}" for m in missing)
    return text, False


async def stop_recovery_on_confirmation(db: AsyncSession, ticket: TmTicket, english_text: str) -> str | None:
    """A client message saying it works again ends open workflows. Returns the bilingual reply, if any."""
    if recovery_text_intent(english_text) != "yes":
        return None
    open_rows = list((await db.execute(select(TmAssessment).where(
        TmAssessment.ticket_id == ticket.id, TmAssessment.recovery_complete.is_(False)))).scalars())
    for row in open_rows:
        row.recovery_complete, row.workflow_status = True, "Resolved by client"
    english = ("Status: Resolved by client during first-line recovery\n\n"
               "Thank you for confirming that it is working now. The recovery sequence has stopped. "
               "Vendor support can review the outcome.")
    japanese = await translate_for_target(english, "Japanese")
    if open_rows:
        await add_message(db, ticket, sender_id="assistant", sender_role="assistant", original=english,
                          translated=japanese, sender_name="Support Assistant")
    return bilingual(await ticket_header(db, ticket.id), english, japanese)


async def learn_resolution(db: AsyncSession, ticket: TmTicket, resolution_english: str, approved_by: str) -> None:
    """Store the verified resolution of a closed ticket (a precedent for similar future reports)."""
    rows = (await db.execute(select(TmMessage.translated_text).where(
        TmMessage.ticket_id == ticket.id, TmMessage.sender_role == "client").order_by(TmMessage.id))).scalars()
    summary = " | ".join(" ".join(t.split()) for t in rows)[:3000] or f"Ticket #{ticket.id}"
    row = (await db.execute(select(TmResolution).where(TmResolution.ticket_id == ticket.id))).scalar_one_or_none()
    if row is None:
        db.add(TmResolution(ticket_id=ticket.id, issue_summary=summary, resolution=resolution_english,
                            approved_by=approved_by[:128]))
    else:
        row.issue_summary, row.resolution, row.approved_by, row.updated_at = summary, resolution_english, approved_by[:128], now()
    await db.flush()
