# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/tmsupport/pod_buttons.py)
#   Purpose   : Pod action buttons in the LINE/Telegram bots (approved by the project owner
#               2026-12-22): offered under a recovery step to bot accounts bound to an active
#               dashboard user with pod:control; press -> confirmation -> execution through
#               app.services.pod_actions.
#   Data flow : DF-10, DF-3
#   Input     : recovery step text, ticket messages, assessment sources; button presses
#   Output    : tmsupport_pod_actions rows, keyboard rows, result messages
#   Used by   : tmsupport/guidance.py, tmsupport/bot.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Safety model (same as the dashboard buttons, see ``app.services.pod_actions``):

* No LLM decision: ``pod_actions.bot_offers`` decides from the step text, the Pods named in the ticket and the
  functions documented by the cited knowledge sources.
* A button belongs to one bot account and the dashboard user it was bound to when the button was sent. Pressing
  it re-checks that binding, that the user is active and holds ``pod:control``, and that the ticket is open.
* Every function except volume asks for a confirmation in the chat first; several Pods get "All" plus one
  "Only <Pod>" choice each, so a press can only narrow the stored Pods.
* Execution, cooldown, allowlists, no retries and audit logging stay in ``pod_actions`` / the KNX service.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.logging import get_logger
from app.models import TmAssessment, TmMessage, TmPodAction, TmTicket
from app.security.permissions import P, Principal
from app.services.auth import principal_from_user
from app.services.pod_actions import ACTIONS, PODS, bot_offers, detect_pods, execute_bot_action, pods_label
from app.tmsupport.platforms import Button, Keyboard
from app.tmsupport.store import account, linked_user

log = get_logger(__name__)

# Japanese labels for the confirmation and result messages (button labels stay short: LINE cuts them at 20).
JA_LABELS = {"reload_app": "アプリ再読み込み", "restart_pc": "PC再起動", "shutdown_pc": "PCシャットダウン",
             "volume_up": "音量アップ", "volume_down": "音量ダウン", "load_aromatic": "アロマティック読み込み",
             "load_tobacco": "タバコ読み込み", "load_menthol": "メンソール読み込み"}
CALLBACK_RE = r"pod:(?P<pod_id>\d+)(?::(?P<pod_op>go|cancel)(?::(?P<pod_sel>all|" + "|".join(PODS) + r"))?)?"


def readable_step(step: str) -> str:
    """Replace KNX function names in a recovery step with their button label ("restart_pc" -> "Restart PC")."""
    for function, spec in ACTIONS.items():
        step = re.sub(rf"\b{function}\b", spec["label"], step)
    return step


def _short(pods: list[str]) -> str:
    if len(pods) == 1:
        return pods[0]
    return "all Pods" if list(pods) == list(PODS) else f"{len(pods)} Pods"


def button_label(function: str, pods: list[str]) -> str:
    return f"{ACTIONS[function]['label']} {_short(pods)}"


async def _bound_principal(db: AsyncSession, bot_user_id: str, app_user_id: Any = None) -> Principal | None:
    """The dashboard user bound to this bot account (optionally: must be this user), if active."""
    acct = await account(db, bot_user_id)
    if acct is None or acct.app_user_id is None or (app_user_id is not None and acct.app_user_id != app_user_id):
        return None
    user = await linked_user(db, acct)
    if user is None or not user.is_active:
        return None
    return principal_from_user(user)


async def offer(db: AsyncSession, *, recipient_id: str, ticket: TmTicket, assessment: TmAssessment,
                step: str) -> list[list[Button]]:
    """Keyboard rows with Pod action buttons for ``recipient_id`` and this recovery step (often none)."""
    principal = await _bound_principal(db, recipient_id)
    if principal is None or not principal.has(P.POD_CONTROL):
        return []
    texts = [t for t in (await db.execute(
        select(TmMessage.translated_text).where(TmMessage.ticket_id == ticket.id, TmMessage.sender_role == "client")
        .order_by(TmMessage.id.desc()).limit(10))).scalars() if t]
    documented = {f for s in (assessment.sources or []) if isinstance(s, dict) for f in (s.get("pod_functions") or [])}
    offers = bot_offers(step=step, documented=documented, pods=detect_pods(texts), principal=principal,
                        request=texts[0] if texts else "", earlier=texts[1:])
    rows: list[list[Button]] = []
    for function, pods in offers:
        row = TmPodAction(ticket_id=ticket.id, assessment_id=assessment.id, bot_user_id=str(recipient_id),
                          app_user_id=principal.user_id, function=function, pods=pods, status="available", results={})
        db.add(row)
        await db.flush()
        rows.append([Button(button_label(function, pods), f"pod:{row.id}")])
    return rows


def _confirmation(row: TmPodAction) -> tuple[str, list[list[Button]]]:
    spec, pods = ACTIONS[row.function], list(row.pods)
    where = pods_label(pods)
    lines = [f"{spec['label']} on {where}?", f"{JA_LABELS.get(row.function, spec['label'])}: {where}"]
    if spec.get("wait"):
        lines.append(f"Allow {spec['wait']} and do not press it again meanwhile.")
    if spec.get("warning"):
        lines.append(spec["warning"])
    if spec.get("confirm", True):
        lines.append("Nothing is sent until you confirm. / 確認するまで送信されません。")
    if len(pods) == 1:
        go = [[Button("Confirm / 実行", f"pod:{row.id}:go:all")]]
    else:
        go = [[Button(f"All {len(pods)} Pods / 全て", f"pod:{row.id}:go:all")],
              [Button(f"Only {p}", f"pod:{row.id}:go:{p}") for p in pods[:3]],
              *([[Button(f"Only {p}", f"pod:{row.id}:go:{p}") for p in pods[3:]]] if len(pods) > 3 else [])]
    return "\n".join(lines), [*go, [Button("Cancel / キャンセル", f"pod:{row.id}:cancel")]]


def _result_text(row: TmPodAction, chosen: list[str]) -> str:
    spec = ACTIONS[row.function]
    lines = [f"{spec['label']} / {JA_LABELS.get(row.function, spec['label'])}"]
    for pod in chosen:
        r = (row.results or {}).get(pod) or {}
        if r.get("status") == "sent":
            lines.append(f"Pod {pod}: sent / 送信しました")
        elif r.get("status") == "dry_run":
            lines.append(f"Pod {pod}: dry run, nothing was sent ({r.get('message') or 'KNX dry-run mode'})")
        else:
            lines.append(f"Pod {pod}: failed / 失敗 — {r.get('error') or 'unknown error'}")
    if spec.get("wait") and any(((row.results or {}).get(p) or {}).get("status") == "sent" for p in chosen):
        lines.append(f"Allow {spec['wait']} before checking the Pod.")
    return "\n".join(lines)


async def on_press(chat: Any, action_id: int, op: str | None, sel: str | None) -> None:
    """Handle ``pod:<id>`` (show confirmation), ``pod:<id>:go:<all|Pod>`` (execute) and ``pod:<id>:cancel``."""
    db: AsyncSession = chat.db
    row = await db.get(TmPodAction, action_id)
    if row is None or row.bot_user_id != str(chat.user_id) or row.function not in ACTIONS:
        await chat.answer("This action is not available.", alert=True)
        return
    ticket = await db.get(TmTicket, row.ticket_id)
    if ticket is None or ticket.status == "closed":
        await chat.answer("The ticket is closed; this action is no longer available.", alert=True)
        return
    principal = await _bound_principal(db, chat.user_id, row.app_user_id)
    if principal is None or not principal.has(P.POD_CONTROL):
        await chat.answer("You are not allowed to run Pod actions.", alert=True)
        return
    spec = ACTIONS[row.function]
    if op == "cancel":
        await chat.answer()
        await chat.reply("Cancelled. Nothing was sent. / キャンセルしました。送信していません。")
        return
    if op is None and (spec.get("confirm", True) or len(row.pods) > 1):
        await chat.answer()
        text, rows = _confirmation(row)
        await chat.reply(text, Keyboard(rows))
        return
    pods = None if sel in (None, "all") else [sel]
    try:
        await execute_bot_action(db, principal, row, bot_user_id=str(chat.user_id), pods=pods)
    except AppError as exc:
        await chat.answer(str(exc)[:190], alert=True)
        return
    await chat.answer()
    await chat.reply(_result_text(row, pods or list(row.pods)))
