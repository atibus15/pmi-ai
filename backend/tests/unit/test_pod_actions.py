# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/tests/unit/test_pod_actions.py)
#   Purpose   : Pod action buttons: Pod detection, deterministic suggestion rules (permission,
#               documented function, answer mentions the step), KNX client isolation.
#   Data flow : tests for DF-2/DF-3 (Pod actions)
#   Input     : -
#   Output    : assertions
#   Used by   : pytest
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
from __future__ import annotations

import uuid

import pytest

from app.core.config import get_settings
from app.mcp.client import CMS_TOOL_NAMES, KnxMcpClient, McpToolError
from app.security.permissions import DEFAULT_ROLES, P, Principal
from app.services import pod_actions

SOURCE = {"content": "2. Reload (store, or support with the action button): ... sends reload_app ...\n"
                     "3. Restart (support, with the action button): ... sends restart_pc ..."}


def _principal(*perms: str) -> Principal:
    return Principal(user_id=uuid.uuid4(), email="u@pmij.test", display_name="u", roles=frozenset({"support"}),
                     permissions=frozenset(perms), site_ids=None)


@pytest.fixture
def knx_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "knx_mcp_enabled", True)


ALL = ["1A", "1B", "2A", "2B", "3A", "3B"]


@pytest.mark.parametrize(("texts", "pods"), [
    (["Pod 1A touchscreen is not working"], ["1A"]),
    (["pod3b frozen"], ["3B"]),
    (["still frozen", "The screen at 2a is black"], ["2A"]),        # older message names the Pod
    (["Pod 1B now", "Pod 1A earlier"], ["1B"]),                     # newest mention wins
    (["Restart 2B and 1A"], ["1A", "2B"]),                          # several Pods, canonical order
    (["Restart all pods"], ALL),
    (["reboot every pod please"], ALL),
    (["yes", "yes all of them", "Restart all pods"], ALL),          # follow-ups to "all pods"
    (["all of them", "restart 1A, 2A and 3B?"], ["1A", "2A", "3B"]),  # "all of them" = the Pods named before
    (["all of them", "the lights are off"], []),                    # no Pods to refer back to
    (["error 41A on table"], []),                                   # not a Pod token
    (["Pod 4A is broken"], []),                                     # not a Ginza Pod
    (["no pod mentioned"], []),
])
def test_detect_pods(texts: list[str], pods: list[str]) -> None:
    assert pod_actions.detect_pods(texts) == pods


def test_several_pods_share_one_button(knx_enabled: None) -> None:
    out = pod_actions.suggest_actions(answer="Use the Restart PC button below.", sources=[SOURCE], pods=ALL,
                                      principal=_principal(P.POD_CONTROL), request="Restart all pods")
    assert len(out) == 1 and out[0]["name"] == "Restart PC on all 6 Pods"
    assert out[0]["meta"]["pods"] == ALL and out[0]["meta"]["pod"] is None and out[0]["meta"]["results"] == {}
    two = pod_actions.suggest_actions(answer="restart", sources=[SOURCE], pods=["1A", "2B"],
                                      principal=_principal(P.POD_CONTROL))
    assert two[0]["name"] == "Restart PC on Pods 1A, 2B"
    note = pod_actions.action_note(sources=[SOURCE], pods=ALL, principal=_principal(P.POD_CONTROL), open_names=[])
    assert '"Restart PC on all 6 Pods"' in note and "One button covers all 6 Pods" in note
    assert "Do not tell the user to use a button per Pod" in note
    assert note.splitlines()[-1].startswith("- The Pods are settled: all 6 Pods (1A, 1B, 2A, 2B, 3A, 3B)")


def test_suggests_both_actions_when_documented_and_mentioned(knx_enabled: None) -> None:
    out = pod_actions.suggest_actions(answer="Press Reload once. If it persists, restart the station.",
                                      sources=[SOURCE], pods="1A", principal=_principal(P.POD_CONTROL))
    assert [a["meta"]["function"] for a in out] == ["reload_app", "restart_pc"]
    assert out[0]["name"] == "Reload app on Pod 1A" and out[0]["meta"]["status"] == "available"


def test_only_mentioned_step_is_offered(knx_enabled: None) -> None:
    out = pod_actions.suggest_actions(answer="First, press Reload once and retest.", sources=[SOURCE], pods="1A",
                                      principal=_principal(P.POD_CONTROL))
    assert [a["meta"]["function"] for a in out] == ["reload_app"]


KNX_SOURCE = {"content": "Functions: reload_app, restart_pc, shutdown_pc, volume_up / volume_down, load_aromatic, "
                         "load_tobacco, load_menthol."}


@pytest.mark.parametrize(("request_text", "answer", "functions"), [
    ("Shutdown pod 2A", 'Use the "Shut down PC" button below. The Pod stays off until powered on at the store.',
     ["shutdown_pc"]),
    ("please power off 2A", "You can shut down the Pod with the button below.", ["shutdown_pc"]),
    ("reboot every pod", "Reboot the Pods with the button below.", ["restart_pc"]),
    # Not asked for: the restart procedure's manual fallback must not produce a shutdown button.
    ("Restart pod 2A", "Use Restart PC. If it fails: Power OFF, wait for complete shutdown, then Power ON.",
     ["restart_pc"]),
    ("Pod 2A is frozen", "Shut down PC is also available.", []),
])
def test_shutdown_only_when_the_user_asks(knx_enabled: None, request_text: str, answer: str, functions: list[str]) -> None:
    out = pod_actions.suggest_actions(answer=answer, sources=[KNX_SOURCE], pods="2A", principal=_principal(P.POD_CONTROL),
                                      request=request_text)
    assert [a["meta"]["function"] for a in out] == functions
    for a in out:
        assert bool(a["meta"]["warning"]) == (a["meta"]["function"] == "shutdown_pc")


def test_action_note_lists_shutdown_only_on_request(knx_enabled: None) -> None:
    kwargs = {"sources": [KNX_SOURCE], "pods": "2A", "principal": _principal(P.POD_CONTROL), "open_names": []}
    assert '"Shut down PC on Pod 2A"' in pod_actions.action_note(**kwargs, request="shut down pod 2A")
    assert '"Shut down PC on Pod 2A"' not in pod_actions.action_note(**kwargs, request="pod 2A is frozen")


@pytest.mark.parametrize(("pod", "answer", "functions"), [
    ("2A", 'Use the "Volume up" or "Volume down" button below, one step per press.', ["volume_up", "volume_down"]),
    ("3A", "To switch Pod 3A, load aromatic with the button below.", ["load_aromatic"]),
    ("1B", 'Use the "Load tobacco" button below.', ["load_tobacco"]),
    ("1A", "Click Load regular below.", ["load_tobacco"]),  # regular is the same as tobacco
    ("2B", "Use the Load menthol button below.", ["load_menthol"]),
    ("1A", "Do regular checks and note the tobacco scent code.", []),  # plain words are not a load step
])
def test_all_knx_functions_can_be_offered(knx_enabled: None, pod: str, answer: str, functions: list[str]) -> None:
    out = pod_actions.suggest_actions(answer=answer, sources=[KNX_SOURCE], pods=pod, principal=_principal(P.POD_CONTROL))
    assert [a["meta"]["function"] for a in out] == functions
    assert all(a["meta"]["repeatable"] == a["meta"]["function"].startswith("volume_") for a in out)
    # Only the volume buttons skip the confirmation step.
    assert all(a["meta"]["confirm"] == (not a["meta"]["function"].startswith("volume_")) for a in out)


def test_only_volume_buttons_skip_confirmation() -> None:
    assert {f for f, spec in pod_actions.ACTIONS.items() if spec.get("confirm", True) is False} == {"volume_up",
                                                                                                    "volume_down"}


LOAD_ANSWER = "Use Load aromatic, Load tobacco or Load menthol below."


@pytest.mark.parametrize(("pod", "functions"), [
    ("1A", ["load_tobacco"]),   # tobacco (regular) Pods
    ("1B", ["load_tobacco"]),
    ("2A", ["load_menthol"]),   # menthol Pods
    ("2B", ["load_menthol"]),
    ("3A", ["load_aromatic"]),  # aromatic Pods
    ("3B", ["load_aromatic"]),
])
def test_load_functions_follow_the_pod_type(knx_enabled: None, pod: str, functions: list[str]) -> None:
    out = pod_actions.suggest_actions(answer=LOAD_ANSWER, sources=[KNX_SOURCE], pods=pod,
                                      principal=_principal(P.POD_CONTROL))
    assert [a["meta"]["function"] for a in out] == functions


def test_load_button_for_several_pods_covers_only_matching_pods(knx_enabled: None) -> None:
    out = pod_actions.suggest_actions(answer=LOAD_ANSWER + " Then restart.", sources=[KNX_SOURCE], pods=ALL,
                                      principal=_principal(P.POD_CONTROL))
    names = {a["meta"]["function"]: a["name"] for a in out}
    assert names == {"restart_pc": "Restart PC on all 6 Pods", "load_aromatic": "Load aromatic on Pods 3A, 3B",
                     "load_tobacco": "Load tobacco on Pods 1A, 1B", "load_menthol": "Load menthol on Pods 2A, 2B"}
    one = pod_actions.suggest_actions(answer="Use Load aromatic below.", sources=[KNX_SOURCE], pods=["2A", "3B"],
                                      principal=_principal(P.POD_CONTROL))
    assert [(a["name"], a["meta"]["pod"], "pods" in a["meta"]) for a in one] == [("Load aromatic on Pod 3B", "3B", False)]
    note = pod_actions.action_note(sources=[KNX_SOURCE], pods=["2A", "3B"], principal=_principal(P.POD_CONTROL),
                                   open_names=[])
    assert '"Load aromatic on Pod 3B"' in note and "Load aromatic covers only Pod 3B (Pod type)" in note
    assert '"Load menthol on Pod 2A"' in note and '"Load tobacco on' not in note
    assert "Regular is the same as tobacco" in note
    menthol = pod_actions.action_note(sources=[KNX_SOURCE], pods="2A", principal=_principal(P.POD_CONTROL),
                                      open_names=[], request="load tobacco on 2A")
    assert '"Load tobacco on' not in menthol and "not available on that Pod" in menthol


# The model's real answer to "load aromatic on po 2A": it refuses, then mentions the other load.
REFUSAL = ('Pod 2A is a menthol Pod, not an aromatic Pod. Loading aromatic is not available on Pod 2A.\n\n'
           'If you want to load menthol on Pod 2A, you can use the "Load menthol" button. Loading tobacco (regular) '
           'is only for Pods 1A and 1B.')


@pytest.mark.parametrize(("request_text", "pods", "functions"), [
    ("load aromatic on po 2A", ["2A"], []),          # not available there: no button for another load
    ("switch 2A from menthol to aromatic", ["2A"], []),
    ("load aromatic on the menthol pod 2A", ["2A"], []),
    ("load regular on 2A", ["2A"], []),
    ("load menthol on 2A", ["2A"], ["load_menthol"]),
    ("load menthol and aromatic on 2A and 3A", ["2A", "3A"], ["load_aromatic", "load_menthol"]),
    ("pod 2A loaded aromatic by mistake", ["2A"], ["load_menthol"]),  # a symptom, not a request
    ("yes", ["2A"], ["load_menthol"]),
])
def test_only_the_requested_load_is_offered(knx_enabled: None, request_text: str, pods: list[str],
                                            functions: list[str]) -> None:
    out = pod_actions.suggest_actions(answer=REFUSAL, sources=[KNX_SOURCE], pods=pods,
                                      principal=_principal(P.POD_CONTROL), request=request_text)
    assert [a["meta"]["function"] for a in out] == functions


def test_requested_load_survives_the_which_pod_question(knx_enabled: None) -> None:
    kwargs = {"answer": REFUSAL, "sources": [KNX_SOURCE], "pods": "2A", "principal": _principal(P.POD_CONTROL)}
    assert pod_actions.suggest_actions(**kwargs, request="on pod 2A", earlier=["load aromatic"]) == []
    # A message of its own is not completed from an older request.
    out = pod_actions.suggest_actions(**kwargs, request="ok, load menthol on 2A", earlier=["load aromatic on 2A"])
    assert [a["meta"]["function"] for a in out] == ["load_menthol"]


@pytest.mark.parametrize(("text", "loads"), [
    ("load aromatic pod 2A", {"load_aromatic"}),
    ("load aromatic instead of menthol", {"load_aromatic"}),
    ("don't load menthol, load aromatic", {"load_aromatic"}),
    ("load pod 1A with regular", {"load_tobacco"}),
    ("reload 2A, the aromatic scent is weak", set()),
    ("restart 2A", set()),
])
def test_requested_loads(text: str, loads: set[str]) -> None:
    assert pod_actions.requested_loads(text) == loads


def test_action_note_does_not_offer_another_load(knx_enabled: None) -> None:
    note = pod_actions.action_note(sources=[KNX_SOURCE], pods="2A", principal=_principal(P.POD_CONTROL),
                                   open_names=["Load menthol on Pod 2A"], request="load aromatic on po 2A")
    assert "The user asked for Load aromatic, which does not exist on Pod 2A" in note
    assert '"Load menthol on Pod 2A"' not in note and '"Restart PC on Pod 2A"' in note


async def test_execute_rejects_a_load_function_on_another_pod_type(monkeypatch: pytest.MonkeyPatch,
                                                                    knx_enabled: None) -> None:
    from app.core.errors import NotFoundError
    from app.models import Message, MessageAttachment

    att = MessageAttachment(id=uuid.uuid4(), message_id=uuid.uuid4(), kind=pod_actions.KIND, name="x",
                            meta={"pod": "2A", "function": "load_tobacco", "status": "available"})

    class FakeDb:
        async def get(self, model: type, _id: uuid.UUID) -> object:
            return att if model is MessageAttachment else Message(id=att.message_id, conversation_id=uuid.uuid4())

    async def owner(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setattr("app.services.chat.get_conversation_for_user", owner)
    with pytest.raises(NotFoundError):
        await pod_actions.execute(FakeDb(), _principal(P.POD_CONTROL), att.id)  # type: ignore[arg-type]


@pytest.mark.parametrize("case", ["no_permission", "no_pod", "undocumented"])
def test_no_button_without_preconditions(knx_enabled: None, case: str) -> None:
    perms = () if case == "no_permission" else (P.POD_CONTROL,)
    sources = [{"content": "Escalate to support."}] if case == "undocumented" else [SOURCE]
    out = pod_actions.suggest_actions(answer="Reload, then restart.", sources=sources,
                                      pods=None if case == "no_pod" else "1A", principal=_principal(*perms))
    assert out == []


def test_no_button_when_knx_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "knx_mcp_enabled", False)
    assert pod_actions.suggest_actions(answer="Reload", sources=[SOURCE], pods="1A", principal=_principal(P.POD_CONTROL)) == []


def test_action_note_lists_the_buttons_that_can_appear(knx_enabled: None) -> None:
    note = pod_actions.action_note(sources=[SOURCE], pods="1A", principal=_principal(P.POD_CONTROL), open_names=[])
    assert '"Reload app on Pod 1A" (appears if your answer says "reload")' in note
    assert '"Restart PC on Pod 1A" (appears if your answer says "restart")' in note
    assert "Volume up" not in note.split("Can be shown")[1]  # not documented in this source
    assert "directly asks for one of these actions" in note and "never suggest a shutdown yourself" in note
    assert "never ask the user to confirm an action in chat" in note


def test_action_note_points_follow_ups_to_the_existing_button(knx_enabled: None) -> None:
    # e.g. the user answers "yes": no new sources, but a button is still waiting under the earlier answer.
    note = pod_actions.action_note(sources=[], pods="1A", principal=_principal(P.POD_CONTROL),
                                   open_names=["Restart PC on Pod 1A"])
    assert "No new button with this answer" in note and "Do not say a button is shown below this answer" in note
    assert 'not used yet: "Restart PC on Pod 1A"' in note and "click that button" in note


def test_action_note_ignores_other_pods_and_superseded_buttons(knx_enabled: None) -> None:
    note = pod_actions.action_note(sources=[SOURCE], pods="2B", principal=_principal(P.POD_CONTROL),
                                   open_names=["Restart PC on Pod 1A", "Restart PC on Pod 2B"])
    assert "Pod 1A" not in note and "not used yet" not in note
    assert '"Restart PC on Pod 2B"' in note


def test_action_note_without_pod_asks_which_pod(knx_enabled: None) -> None:
    note = pod_actions.action_note(sources=[SOURCE], pods=None, principal=_principal(P.POD_CONTROL), open_names=[])
    assert "ask which Pod" in note and "Available with this answer" not in note


@pytest.mark.parametrize("enabled", [True, False])
def test_action_note_hides_buttons_from_users_without_access(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setattr(get_settings(), "knx_mcp_enabled", enabled)
    perms = () if enabled else (P.POD_CONTROL,)
    note = pod_actions.action_note(sources=[SOURCE], pods="1A", principal=_principal(*perms), open_names=["x"])
    assert note.startswith("Action buttons: none for this user") and "manual procedure" in note


@pytest.mark.parametrize("promise", [
    "If you want me to provide the restart button for Pod 2B, please confirm.",
    "Please confirm you want to restart Pod 1A, and I will provide the button for you.",
    "If you have Pod control permission, I can show you a \"Restart PC\" button for Pod 1A.",
    "If you have Pod control permission, I can then advise you to use the \"Restart PC\" button for Pod 3A.",
])
def test_button_promises_are_removed(promise: str) -> None:
    from app.agents.orchestrator import strip_button_promises

    kept = 'Use the "Restart PC on Pod 2B" button below; it asks for confirmation. Allow about five minutes.'
    assert strip_button_promises(f"{kept}\n\n{promise}\n\n[S1]") == f"{kept}\n\n[S1]"
    assert strip_button_promises(kept) == kept


@pytest.mark.parametrize(("text", "expected"), [
    ('Use the "Volume up" / "Volume down" buttons if you have access. Then retest.',
     'Use the "Volume up" / "Volume down" buttons. Then retest.'),
    ("If you have permission, use the Reload app button below.", "Use the Reload app button below."),
    ("Adjust the volume on the Pod if you have access to it.", "Adjust the volume on the Pod if you have access to it."),
])
def test_access_hedges_on_buttons_are_removed(text: str, expected: str) -> None:
    from app.agents.orchestrator import strip_button_promises

    assert strip_button_promises(text) == expected


async def test_follow_up_search_reuses_the_previous_user_message(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agents import tools
    from app.agents.orchestrator import Orchestrator
    from app.ai.mock import MockLLM
    from app.ai.types import LLMMessage

    queries: list[str] = []

    async def fake_search(ctx: tools.ToolContext, args: tools.SearchKnowledgeArgs) -> dict:
        queries.append(args.query)
        if "audio" in args.query:  # only the combined query matches the audio entry
            ctx.add_source({"chunk_id": "c1", "content": "volume_up"})
        return {}

    async def emit(event: str, data: dict) -> None:
        return None

    monkeypatch.setattr(tools, "_search_knowledge", fake_search)
    ctx = tools.ToolContext(db=None, principal=_principal(), mcp=None, emit=emit)  # type: ignore[arg-type]
    orch = Orchestrator(MockLLM(), None, ctx)  # type: ignore[arg-type]
    state = {"text": "it is quiet on everything",
             "history": [LLMMessage("user", "Pod 3B audio is too quiet"), LLMMessage("assistant", "Is it constant?")]}
    await orch._search_with_followup(state, top_k=3)  # type: ignore[arg-type]
    assert queries == ["it is quiet on everything", "Pod 3B audio is too quiet it is quiet on everything"]
    assert len(ctx.sources) == 1


def test_pod_control_is_not_granted_to_viewers_or_operators() -> None:
    assert P.POD_CONTROL in DEFAULT_ROLES["support"][1]
    assert P.POD_CONTROL in DEFAULT_ROLES["admin"][1]
    assert P.POD_CONTROL not in DEFAULT_ROLES["viewer"][1] and P.POD_CONTROL not in DEFAULT_ROLES["operator"][1]


async def test_knx_client_only_allows_pod_action_and_cms_client_cannot_reach_it() -> None:
    client = KnxMcpClient(url="http://knx-mcp:8002/mcp")
    assert client.audience == "pmij-knx-mcp" and client.service_token == get_settings().knx_mcp_service_token
    with pytest.raises(McpToolError) as exc:
        await client.call_tool("list_devices", {}, _principal(P.POD_CONTROL))
    assert exc.value.code == "forbidden"
    assert "pod_action" not in CMS_TOOL_NAMES


def test_failure_messages_are_user_safe() -> None:
    code, text = pod_actions._failure(McpToolError("Error executing tool pod_action: not_configured: KNX_API_BASE_URL ...",
                                                   code="not_configured"))
    assert code == "not_configured" and "nothing was sent" in text and "KNX_API_BASE_URL" not in text
    code, text = pod_actions._failure(McpToolError("rate_limited: restart_pc was sent to Pod 1A 5s ago", code="rate_limited"))
    assert code == "rate_limited" and "5s ago" in text
    code, _ = pod_actions._failure(McpToolError("weird", code="tool_error"))
    assert code == "knx_error"
