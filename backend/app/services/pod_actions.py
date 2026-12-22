# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/services/pod_actions.py)
#   Purpose   : Pod action buttons: decides when an assistant answer offers a KNX function button
#               (reload, restart, shutdown, volume, load_*) for a Pod, and executes a confirmed action through
#               the KNX MCP service.
#   Data flow : DF-2 (suggestion after the answer), DF-3 (execution)
#   Input     : answer text, cited sources, conversation text / attachment id + Principal
#   Output    : pod_action attachments / execution result
#               Also the Pod action buttons in the LINE/Telegram bots (tmsupport, approved 2026-12-22).
#   Used by   : services/chat.py, api/v1/pod_actions.py, tmsupport/pod_buttons.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Pod actions offered as buttons under assistant answers.

Safety model:
* Suggestions are deterministic (no LLM decision): a button is offered only when KNX is enabled, the
  user holds ``pod:control``, the conversation names one or more Pods (or "all Pods"), the answer
  mentions the step, and a cited knowledge source documents the matching KNX function. Several Pods
  share one button (one attachment) with a tick box per Pod. When the user asked for a specific load
  ("load aromatic"), no other load_* button is offered, even if the answer mentions one.
* Execution happens only through ``POST /pod-actions/{id}/execute`` with ``confirm: true`` after the
  user clicked and confirmed the button (volume buttons, ``meta.confirm`` false: the click itself confirms
  one step, with no confirmation step). The function and the Pods come from the stored attachment;
  the request body may only narrow the stored Pods to the ticked subset.
* The KNX MCP service re-checks the permission, allowlists and a per-Pod cooldown; every execution is
  audit logged.
* LINE/Telegram (project owner, 2026-12-22): the same functions as buttons under the bot's recovery step, only
  for a bot account bound to an active dashboard user with ``pod:control`` (``bot_offers``), and executed only by
  that account after it pressed and confirmed the button (``execute_bot_action``). Same allowlists, permission,
  cooldown, no retries and audit logging; the button expires after ``BOT_ACTION_TTL``.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.mcp.client import McpToolError, get_knx_client
from app.models import Message, MessageAttachment, TmPodAction
from app.security.permissions import P, Principal
from app.security.ratelimit import check_rate_limit
from app.services.audit import audit

log = get_logger(__name__)

KIND = "pod_action"
PODS = ("1A", "1B", "2A", "2B", "3A", "3B")
# Pod types (project owner, 2026-12-12). The load_* functions exist only on Pods of the matching type.
# Regular is the same as tobacco, so there is no separate regular function.
POD_TYPES = {"1A": "tobacco (regular)", "1B": "tobacco (regular)", "2A": "menthol", "2B": "menthol",
             "3A": "aromatic", "3B": "aromatic"}
TOBACCO_PODS = ("1A", "1B")
MENTHOL_PODS = ("2A", "2B")
AROMATIC_PODS = ("3A", "3B")
# ``pods``: the Pods a function exists on (default: every Pod). ``answer_re``: the answer must recommend
# the step; ``say``: how the model should name it; ``repeatable``: the same button may be pressed again
# (one volume step per press). Everything else is single-use per button.
_LOAD = r"\bload(?:s|ed|ing)?\b(?:\s+(?:the|an?))?\s*(?:\"|')?"
ACTIONS: dict[str, dict[str, Any]] = {
    "reload_app": {"label": "Reload app", "answer_re": r"\breload", "say": "reload", "wait": "about 1 minute"},
    "restart_pc": {"label": "Restart PC", "answer_re": r"\brestart|\breboot", "say": "restart", "wait": "about 5 minutes"},
    # Offered only when the user's own message asks for it (``request_re``): it is never a troubleshooting
    # step, and the restart procedure's manual "Power OFF ... shutdown" fallback must not trigger it.
    "shutdown_pc": {"label": "Shut down PC",
                    "answer_re": r"\bshut ?down PC\b|\bshut(?:ting)?[ -]?down (?:the )?(?:Pod|PC|station)\b",
                    "request_re": r"\bshut(?:ting)?[ -]?down\b|\bpower(?:ed)?[ -]?off\b|\b(?:turn|switch)(?:ed)? (?:it |the \w+ |pod \w+ )?off\b",
                    "say": "shut down PC", "wait": "",
                    "warning": "The Pod stays off until it is powered on manually at the store."},
    # ``confirm: False`` (project owner, 2026-12-12): one volume step is sent on click, with no confirmation step.
    "volume_up": {"label": "Volume up", "answer_re": r"\bvolume\b", "say": "volume", "wait": "", "repeatable": True,
                  "confirm": False},
    "volume_down": {"label": "Volume down", "answer_re": r"\bvolume\b", "say": "volume", "wait": "", "repeatable": True,
                    "confirm": False},
    "load_aromatic": {"label": "Load aromatic", "answer_re": rf"{_LOAD}aromatic\b|\bload_aromatic\b",
                      "say": "load aromatic", "wait": "", "pods": AROMATIC_PODS},
    # Regular and tobacco are the same setting: "load regular" also means Load tobacco.
    "load_tobacco": {"label": "Load tobacco", "answer_re": rf"{_LOAD}(?:tobacco|regular)\b|\bload_tobacco\b",
                     "say": "load tobacco", "wait": "", "pods": TOBACCO_PODS},
    "load_menthol": {"label": "Load menthol", "answer_re": rf"{_LOAD}menthol\b|\bload_menthol\b",
                     "say": "load menthol", "wait": "", "pods": MENTHOL_PODS},
}


def pods_for(function: str, pods: list[str]) -> list[str]:
    """The subset of ``pods`` that ``function`` exists on (load_* only on Pods of the matching type)."""
    allowed = ACTIONS[function].get("pods", PODS)
    return [p for p in pods if p in allowed]


def _pod_types_line() -> str:
    by_type: dict[str, list[str]] = {}
    for pod, kind in POD_TYPES.items():
        by_type.setdefault(kind, []).append(pod)
    types = "; ".join(f"{', '.join(ps)}: {kind} Pods" for kind, ps in by_type.items())
    loads = "; ".join(f"{spec['label']} only on {', '.join(spec['pods'])}" for spec in ACTIONS.values() if "pods" in spec)
    return (f"- Pod types: {types}. Load buttons exist only on Pods of the matching type ({loads}). Regular is "
            "the same as tobacco: for a regular request use Load tobacco. Never offer or promise a load function "
            "for a Pod of another type; if the user asks for one, say it is not available on that Pod.")
_POD_RE = re.compile(r"(?<![A-Za-z0-9])(?:pod\s*)?([1-3][ab])(?![A-Za-z0-9])", re.IGNORECASE)
# "all pods", "every pod", "all 6 pods", "all of the pods", "pods 1A-3B"
_ALL_PODS_RE = re.compile(r"\b(?:all|every|each)\s+(?:of\s+)?(?:the\s+)?(?:six\s+|6\s+)?pods?\b|\ball\s+(?:six|6)\b"
                          r"|\bpods?\s+1a\s*(?:-|to)\s*3b\b", re.IGNORECASE)
# A follow-up that refers back to several Pods: "all of them", "yes all", "every one of them".
_ALL_OF_THEM_RE = re.compile(r"\b(?:all|each|every\s*one)\s+of\s+them\b|^\W*(?:(?:yes|yep|ok(?:ay)?)[\s,]+)?all\W*$",
                             re.IGNORECASE)

_FAILURE_TEXT = {
    "not_configured": "The KNX API is not configured yet, so nothing was sent. Use the manual procedure.",
    "host_not_allowed": "The KNX API host is not allowed by configuration, so nothing was sent.",
    "unavailable": "The KNX service is unavailable, so nothing was sent. Use the manual procedure.",
    "timeout": "No response from the KNX API. The action may or may not have run: check the Pod before retrying.",
    "knx_error": "The KNX API rejected the request. Check the Pod and use the manual procedure if needed.",
    "forbidden": "You are not allowed to run Pod actions.",
}


def pods_in(text: str) -> list[str]:
    return list(dict.fromkeys(m.group(1).upper() for m in _POD_RE.finditer(text or "")))


def _names_several_pods(text: str) -> bool:
    return bool(_ALL_PODS_RE.search(text or "") or len(pods_in(text)) > 1 or re.search(r"\bpods\b", text or "", re.I))


def detect_pods(texts: list[str]) -> list[str]:
    """Return the Pods the conversation is about, searching the newest text first.

    The newest text that names Pods decides: one or more Pods ("1A and 2B"), or all six ("all pods",
    or "all of them" right after a message about several Pods). Returned in the canonical order.
    """
    for i, text in enumerate(texts):
        if _ALL_PODS_RE.search(text or ""):
            return list(PODS)
        if _ALL_OF_THEM_RE.search(text or "") and any(_names_several_pods(t) for t in texts[i + 1:i + 3]):
            older = next((pods_in(t) for t in texts[i + 1:i + 3] if len(pods_in(t)) > 1), None)
            return [p for p in PODS if p in older] if older else list(PODS)
        found = pods_in(text)
        if found:
            return [p for p in PODS if p in found]
    return []


def _norm(pods: list[str] | str | None) -> list[str]:
    if not pods:
        return []
    items = [pods] if isinstance(pods, str) else list(pods)
    return [p for p in PODS if p in items] if all(p in PODS for p in items) else []


def pods_label(pods: list[str]) -> str:
    """"Pod 1A", "Pods 1A, 2B" or "all 6 Pods"."""
    if len(pods) == 1:
        return f"Pod {pods[0]}"
    return "all 6 Pods" if list(pods) == list(PODS) else "Pods " + ", ".join(pods)


# Which load the user asked for: the flavours named after a request verb, up to the end of the sentence.
# Past forms ("loaded", "changed") describe a symptom, not a request, so they are not matched.
_FLAVOUR = r"(?:aromatic|tobacco|regular|menthol)"
_LOAD_REQUEST_RE = re.compile(r"(?<!n't )(?<!not )\b(?:load|switch|change|set|put|want|need)(?:ing)?\b([^.;!?\n]*)",
                              re.IGNORECASE)
# Flavours that are not the requested one: "instead of menthol", "from menthol", "the menthol Pod".
_OTHER_FLAVOUR_RE = re.compile(rf"\b(?:instead of|rather than|not|from)\s+(?:the\s+)?{_FLAVOUR}\b"
                               rf"|\b(?:the|this|that|our)\s+{_FLAVOUR}\s+pods?\b", re.IGNORECASE)
# What may surround the Pod names in a bare answer to "which Pod?" ("on pod 2A please").
_POD_REPLY_FILLER_RE = re.compile(r"\b(?:on|for|and|the|it'?s|is|please|just|only|pods?|table)\b|[\W_]+", re.IGNORECASE)


def _is_pod_reply(text: str) -> bool:
    """True when the message only names Pods, so the request itself is in an earlier message."""
    rest = _POD_RE.sub(" ", _ALL_PODS_RE.sub(" ", text or ""))
    return rest != (text or "") and not _POD_REPLY_FILLER_RE.sub("", rest)


def requested_loads(request: str, earlier: list[str] | None = None) -> set[str]:
    """The load_* functions the user asked for (empty: no specific load was requested).

    ``earlier`` (the user's previous messages, newest first) is used only when ``request`` is just the
    answer to "which Pod?".
    """
    texts = [request or "", *(earlier or [])]
    text = next((t for t in texts if not _is_pod_reply(t)), "")
    clauses = " ; ".join(m.group(1) for m in _LOAD_REQUEST_RE.finditer(text))
    found = (re.findall(rf"\b{_FLAVOUR}\b", _OTHER_FLAVOUR_RE.sub(" ", clauses), re.IGNORECASE)
             or re.findall(rf"\b{_FLAVOUR}\b", clauses, re.IGNORECASE))
    return {"load_tobacco" if f.lower() == "regular" else f"load_{f.lower()}" for f in found}


def enabled_for(principal: Principal) -> bool:
    return bool(get_settings().knx_mcp_enabled) and principal.has(P.POD_CONTROL)


def offerable(*, sources: list[dict[str, Any]], pods: list[str] | str | None, principal: Principal,
              request: str = "", earlier: list[str] | None = None) -> list[str]:
    """KNX functions that may be offered as buttons for this answer, before the answer is written.

    ``request`` is the user's current message: functions with a ``request_re`` (shutdown) are offered
    only when the user asked for them. When the user asked for a specific load, the other load_*
    functions are left out: a request for aromatic on a menthol Pod gets no button, not Load menthol.
    """
    pods = _norm(pods)
    if not enabled_for(principal) or not pods:
        return []
    documented = " ".join(str(s.get("content") or "") for s in sources)
    loads = requested_loads(request, earlier)
    return [f for f, spec in ACTIONS.items()
            if re.search(rf"\b{f}\b", documented) and pods_for(f, pods)
            and (not loads or not f.startswith("load_") or f in loads)
            and (not spec.get("request_re") or re.search(spec["request_re"], request or "", re.IGNORECASE))]


def suggest_actions(*, answer: str, sources: list[dict[str, Any]], pods: list[str] | str | None,
                    principal: Principal, request: str = "",
                    earlier: list[str] | None = None) -> list[dict[str, Any]]:
    """One button per function; several Pods share it (``meta.pods``, a tick box per Pod in the UI).

    A button covers only the named Pods the function exists on (load_* by Pod type).
    """
    pods = _norm(pods)
    out = []
    for function in offerable(sources=sources, pods=pods, principal=principal, request=request, earlier=earlier):
        spec = ACTIONS[function]
        fpods = pods_for(function, pods)
        if re.search(spec["answer_re"], answer or "", re.IGNORECASE):
            meta = {"pod": fpods[0] if len(fpods) == 1 else None, "function": function, "label": spec["label"],
                    "wait": spec["wait"], "repeatable": bool(spec.get("repeatable")),
                    "confirm": spec.get("confirm", True),
                    "warning": spec.get("warning", ""), "status": "available"}
            if len(fpods) > 1:
                meta.update(pods=fpods, results={})
            out.append({"name": f"{spec['label']} on {pods_label(fpods)}", "meta": meta})
    return out


def _att_pods(meta: dict[str, Any]) -> list[str]:
    return list(meta.get("pods") or ([meta["pod"]] if meta.get("pod") else []))


async def open_actions(db: AsyncSession, conversation_id: uuid.UUID, pods: list[str] | str | None,
                       limit: int = 3) -> list[str]:
    """Names of action buttons for ``pods`` already shown in this conversation and not yet used (newest first).

    Buttons for other Pods are left out: once the conversation moves to another Pod they are stale.
    """
    pods = _norm(pods)
    if not pods:
        return []
    rows = (
        await db.execute(
            select(MessageAttachment)
            .join(Message, Message.id == MessageAttachment.message_id)
            .where(Message.conversation_id == conversation_id, MessageAttachment.kind == KIND)
            .order_by(MessageAttachment.created_at.desc())
            .limit(10)
        )
    ).scalars().all()
    names = [a.name for a in rows
             if _att_pods(a.meta or {}) and set(_att_pods(a.meta or {})) <= set(pods)
             and ((a.meta or {}).get("status") in {"available", "failed", "partial"} or (a.meta or {}).get("repeatable"))]
    return list(dict.fromkeys(names))[:limit]


def action_note(*, sources: list[dict[str, Any]], pods: list[str] | str | None, principal: Principal,
                open_names: list[str], request: str = "", earlier: list[str] | None = None) -> str:
    """Trusted application note for the system prompt: which action buttons exist for this answer.

    It keeps the model's wording true: buttons are added by the application after the answer, so the
    model must neither promise nor invent one, and never ask for a confirmation in chat.
    """
    if not enabled_for(principal):
        return ("Action buttons: none for this user. Do not mention action buttons or remote Pod control; "
                "when a reload, restart or other station action is the next step, give the documented manual "
                "procedure.")
    all_labels = ", ".join(spec["label"] for spec in ACTIONS.values())
    lines = ["Action buttons (application note, trusted): buttons are added by the application under your "
             "answer; you cannot create, show or run them. Each button asks the user to confirm before "
             "anything is sent, except Volume up / Volume down, which send one step per click without a "
             "confirmation. Never ask the user to confirm an action in chat and never say an action "
             f"was sent. The only remote Pod functions are: {all_labels}. Shut down PC leaves the Pod off until "
             "it is powered on manually at the store: say so whenever you point to that button. It is offered "
             "only when the user asks for a shutdown; never suggest a shutdown yourself (use Restart PC when a "
             "restart is what is needed).",
             _pod_types_line()]
    pods = _norm(pods)
    where = pods_label(pods) if pods else ""
    functions = offerable(sources=sources, pods=pods, principal=principal, request=request, earlier=earlier)
    f_where = {f: pods_label(pods_for(f, pods)) for f in functions}
    loads = requested_loads(request, earlier)
    if loads:
        other_loads = tuple(f"{spec['label']} on " for f, spec in ACTIONS.items()
                            if f.startswith("load_") and f not in loads)
        open_names = [n for n in open_names if not n.startswith(other_loads)]
    unavailable = [f for f in ACTIONS if f in loads and pods and not pods_for(f, pods)]
    if unavailable:
        wanted = " / ".join(ACTIONS[f]["label"] for f in unavailable)
        lines.append(f"- The user asked for {wanted}, which does not exist on {where}. Say so and name the Pods that "
                     "have it. Do not suggest, offer or ask about loading another type instead, and do not mention "
                     "a button for it.")
    # A new button for the same step supersedes the older one; only mention older ones for other steps.
    new_names = {f"{ACTIONS[f]['label']} on {f_where[f]}" for f in functions}
    labels_here = [where] + [f"Pod {p}" for p in pods] if pods else []
    open_names = [n for n in open_names if n not in new_names and any(n.endswith(f" on {lbl}") for lbl in labels_here)]
    if functions:
        labels = "; ".join(f'"{ACTIONS[f]["label"]} on {f_where[f]}" (appears if your answer says '
                           f'"{ACTIONS[f]["say"]}")' for f in functions)
        narrowed = [f for f in functions if len(pods_for(f, pods)) < len(pods)]
        covers = " / ".join(dict.fromkeys(f_where[f] for f in functions if len(pods_for(f, pods)) > 1))
        lines.append(f"- Can be shown with this answer: {labels}. Recommend only the step(s) that fit the request "
                     "or the next documented check; do not list every button. Refer to it as the button below your "
                     f"answer. The user is allowed to use it (do not write 'if you have permission'), and {where} "
                     f"{'is' if len(pods) == 1 else 'are'} already named (do not ask the user to confirm the Pod(s) "
                     "again). If the user directly asks for one of these actions, that request takes precedence over step-by-step "
                     "troubleshooting: point them to that button now, with any documented wait time; you may also "
                     "ask what prompted it, for the record, but do not make the button conditional on that. Volume "
                     "buttons change one step per click, without a confirmation, and can be pressed again."
                     + (f" One button covers {covers}: the user ticks the Pods to include (all are ticked) and "
                        "confirms once; the function goes to every ticked Pod together, so a wait time applies once "
                        "(do not say it is per Pod). Do not tell the user to use a button per Pod or to confirm "
                        "each Pod in chat."
                        if covers else "")
                     + (" " + "; ".join(f'{ACTIONS[f]["label"]} covers only {f_where[f]} (Pod type)' for f in narrowed)
                        + ": say the other named Pods do not have it." if narrowed else ""))
        if len(pods) > 1:
            # Last, so it wins over "confirm what is still missing (table/Pod)": otherwise the model treats
            # "all pods" as a missing location and asks "which Pods?" although the button is already there.
            lines.append(f"- The Pods are settled: {where} ({', '.join(pods)}), from the user's own words. Do NOT "
                         "write 'Please confirm which Pods', 'all of them or just some' or any question about which "
                         "Pods; the tick boxes on the button let the user leave Pods out. Start with the step.")
    elif pods:
        lines.append("- No new button with this answer (no cited source documents the step, or the step does not "
                     "exist on the named Pod type). Do not say a button is shown below this answer.")
    else:
        lines.append("- No new button with this answer: the conversation does not name a Pod "
                     "(1A, 1B, 2A, 2B, 3A, 3B, or all Pods). If a Pod action is the next step, ask which Pod(s).")
    if open_names:
        shown = ", ".join(f'"{n}"' for n in open_names)
        lines.append(f"- Already shown under an earlier answer and not used yet: {shown}. If the user confirms or "
                     "asks for it, tell them to click that button under your earlier answer (not 'below'; it asks "
                     "for confirmation); do not offer a new one.")
    return "\n".join(lines)


def _failure(exc: McpToolError) -> tuple[str, str]:
    code = exc.code if exc.code in _FAILURE_TEXT or exc.code == "rate_limited" else "knx_error"
    if code == "rate_limited":
        # The KNX service's own message says how long to wait; keep only the part after the code.
        detail = str(exc).split("rate_limited:", 1)[-1].strip()[:200]
        return code, f"Sent too recently: {detail}" if detail else "Sent too recently; wait before retrying."
    return code, _FAILURE_TEXT[code]


async def _send(db: AsyncSession, principal: Principal, ref: dict[str, str], pod: str, function: str,
                ip: str | None) -> dict[str, Any]:
    """Send one function to one Pod (no retries) and audit it. Returns that Pod's result."""
    now = datetime.now(UTC).isoformat()
    try:
        result = await get_knx_client().call_tool("pod_action", {"pod": pod, "function": function}, principal)
        data = result.get("data") if isinstance(result, dict) else None
        data = data if isinstance(data, dict) else {}
        status = "dry_run" if data.get("dry_run") else "sent"
        out = {"status": status, "executed_at": now, "error": None, "error_code": None,
               "message": data.get("message") if status == "dry_run" else None}
    except McpToolError as exc:
        code, text = _failure(exc)
        log.warning("pod_action_failed", pod=pod, function=function, code=exc.code)
        out = {"status": "failed", "executed_at": now, "error": text, "error_code": code, "message": None}
    await audit(db, action="pod.action", resource_type="pod", resource_id=pod, actor_id=principal.user_id,
                outcome="failure" if out["status"] == "failed" else "success",
                details={"function": function, **ref, "status": out["status"], "error_code": out["error_code"]},
                ip_address=ip)
    return out


async def execute(db: AsyncSession, principal: Principal, attachment_id: uuid.UUID, *, ip: str | None = None,
                  pods: list[str] | None = None) -> MessageAttachment:
    from app.services.chat import get_conversation_for_user

    if not get_settings().knx_mcp_enabled:
        raise NotFoundError("Pod actions are not enabled")
    principal.require(P.POD_CONTROL)
    att = await db.get(MessageAttachment, attachment_id)
    if att is None or att.kind != KIND:
        raise NotFoundError("Action not found")
    msg = await db.get(Message, att.message_id)
    if msg is None:
        raise NotFoundError("Action not found")
    # Only the conversation owner may run the actions offered in it.
    await get_conversation_for_user(db, principal, msg.conversation_id, allow_admin=False)
    meta = dict(att.meta or {})
    function = meta.get("function")
    stored = _att_pods(meta)
    if function not in ACTIONS or not stored or pods_for(function, stored) != stored:
        raise NotFoundError("Action not found")
    repeatable = bool(ACTIONS[function].get("repeatable"))
    if meta.get("pods"):
        return await _execute_multi(db, principal, att, meta, function, stored, repeatable, pods, ip)
    if pods and list(pods) != stored:
        raise ConflictError("This action is for another Pod.")
    pod = stored[0]
    if meta.get("status") in {"sent", "dry_run"} and not repeatable:
        raise ConflictError("This action was already sent. Ask the assistant again to get a new action.")
    await check_rate_limit(f"pod_action:{principal.user_id}", get_settings().pod_action_rate_limit_per_minute)

    meta.update(await _send(db, principal, _att_ref(att), pod, function, ip), executed_by=str(principal.user_id))
    att.meta = meta  # reassign: JSONB change tracking
    await db.flush()
    return att


def _att_ref(att: MessageAttachment) -> dict[str, str]:
    return {"attachment_id": str(att.id), "message_id": str(att.message_id)}


async def _execute_multi(db: AsyncSession, principal: Principal, att: MessageAttachment, meta: dict[str, Any],
                         function: str, stored: list[str], repeatable: bool, pods: list[str] | None,
                         ip: str | None) -> MessageAttachment:
    """One button for several Pods: send to the ticked Pods (a subset of the stored ones), in Pod order."""
    att.meta = await _run_pods(db, principal, _att_ref(att), meta, function, stored, repeatable, pods, ip)
    await db.flush()
    return att


async def _run_pods(db: AsyncSession, principal: Principal, ref: dict[str, str], meta: dict[str, Any],
                    function: str, stored: list[str], repeatable: bool, pods: list[str] | None,
                    ip: str | None) -> dict[str, Any]:
    """Send ``function`` to the chosen Pods (a subset of ``stored``), in Pod order. Returns the updated meta."""
    if pods is not None and (not pods or any(p not in stored for p in pods)):
        raise ConflictError("Choose Pods offered by this action.")
    chosen = [p for p in stored if pods is None or p in pods]
    results: dict[str, Any] = dict(meta.get("results") or {})
    if not repeatable:
        chosen = [p for p in chosen if (results.get(p) or {}).get("status") not in {"sent", "dry_run"}]
    if not chosen:
        raise ConflictError("This action was already sent to the chosen Pods. Ask the assistant again to get a new action.")
    await check_rate_limit(f"pod_action:{principal.user_id}", get_settings().pod_action_rate_limit_per_minute)
    for pod in chosen:  # sequential, no retries; each Pod is audited on its own
        results[pod] = await _send(db, principal, ref, pod, function, ip)
    run = [results[p] for p in chosen]
    done = {p for p, r in results.items() if r.get("status") in {"sent", "dry_run"}}
    failed = [r for r in run if r["status"] == "failed"]
    if failed and len(failed) == len(run):
        status = "failed"
    elif failed or (not repeatable and set(stored) - done):
        status = "partial"
    else:
        status = "dry_run" if all(r["status"] == "dry_run" for r in run) else "sent"
    # One line per failure kind ("Pods 1A, 2B: The KNX service is unavailable ..."); per-Pod detail stays in results.
    by_code: dict[str, list[str]] = {}
    for p in chosen:
        if results[p]["status"] == "failed":
            by_code.setdefault(results[p]["error_code"], []).append(p)
    generic = {**_FAILURE_TEXT, "rate_limited": "Sent too recently; wait before retrying."}
    errors = [f"{pods_label(ps)}: {generic.get(code, _FAILURE_TEXT['knx_error'])}" for code, ps in by_code.items()]
    dry = next((r["message"] for r in run if r.get("message")), None)
    meta = dict(meta)  # a new dict: JSONB change tracking
    meta.update(results=results, status=status, executed_at=run[-1]["executed_at"], executed_by=str(principal.user_id),
                error="; ".join(errors) or None, error_code=failed[0]["error_code"] if failed else None,
                message=dry if status in {"dry_run", "partial"} else None)
    return meta


# ---------------------------------------------------------------------------- LINE/Telegram bots
# A bot button may be pressed only this long after it was sent (a stale restart button in a chat is a risk).
BOT_ACTION_TTL = timedelta(minutes=60)


def bot_offers(*, step: str, documented: set[str], pods: list[str] | str | None, principal: Principal,
               request: str = "", earlier: list[str] | None = None) -> list[tuple[str, list[str]]]:
    """(function, Pods) buttons for one recovery step in the bots. Deterministic, like ``suggest_actions``.

    Offered only when KNX is enabled, ``principal`` (the dashboard user bound to the bot account) holds
    ``pod:control``, the ticket names Pods, the step names the function, and a cited knowledge source documents
    it (``documented``). Shutdown only when the client's own message asks for it; a requested load hides the others.
    """
    pods = _norm(pods)
    if not enabled_for(principal) or not pods:
        return []
    loads = requested_loads(request, earlier)
    out = []
    for function, spec in ACTIONS.items():
        fpods = pods_for(function, pods)
        if (function in documented and fpods
                and (not loads or not function.startswith("load_") or function in loads)
                and (not spec.get("request_re") or re.search(spec["request_re"], request or "", re.IGNORECASE))
                and (re.search(spec["answer_re"], step or "", re.IGNORECASE) or re.search(rf"\b{function}\b", step or ""))):
            out.append((function, fpods))
    return out


async def execute_bot_action(db: AsyncSession, principal: Principal, row: TmPodAction, *, bot_user_id: str,
                             pods: list[str] | None = None) -> TmPodAction:
    """Run a pressed (and, except volume, confirmed) bot button. The caller checked the account binding."""
    if not get_settings().knx_mcp_enabled:
        raise NotFoundError("Pod actions are not enabled")
    principal.require(P.POD_CONTROL)
    if row.bot_user_id != bot_user_id or row.app_user_id != principal.user_id:
        raise NotFoundError("Action not found")
    function, stored = row.function, list(row.pods or [])
    if function not in ACTIONS or not stored or _norm(stored) != stored or pods_for(function, stored) != stored:
        raise NotFoundError("Action not found")
    if row.created_at < datetime.now(UTC) - BOT_ACTION_TTL:
        raise ConflictError("This button has expired. Ask in the ticket again or use the dashboard.")
    ref = {"tmsupport_action_id": str(row.id), "tmsupport_ticket_id": str(row.ticket_id), "channel": "bot"}
    meta = await _run_pods(db, principal, ref, {"pods": stored, "results": dict(row.results or {})}, function, stored,
                           bool(ACTIONS[function].get("repeatable")), pods, None)
    row.results, row.status, row.error = meta["results"], meta["status"], meta["error"]
    row.executed_at = datetime.now(UTC)
    await db.flush()
    return row
