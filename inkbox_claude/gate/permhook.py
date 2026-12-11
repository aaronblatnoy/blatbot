"""One decision for every Claude Code tool call, including pre-allowed tools."""

from __future__ import annotations

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME  # noqa: F401
import os
from typing import Any, Dict, Iterable

from .jevagent import is_destructive, is_outbound_message, recipients_of
from .scopes import blocks_requester_send, scope_for_tool
from . import hosttools
from . import outcomes
from . import alwaysrules, callclass


# Claude Code's own bookkeeping, not an action on anything: ToolSearch only loads the
# description of a tool the run may then try to call, and that call is decided here like
# any other. Refusing it leaves a run unable to see the tools it was given.
HARNESS_TOOLS = frozenset({"ToolSearch"})

# Claude Code's built-in file readers. They are in no scope: a run may use them only on
# the files its own tools wrote for it (run_read_dirs), never anywhere else on the box.
FILE_READ_TOOLS = frozenset({"Read", "Grep", "Glob"})

# Where the Playwright MCP writes page snapshots it could not return inline (page-*.yml).
PLAYWRIGHT_OUTPUT_DIR = os.path.join(os.path.expanduser("~"), ".playwright-mcp")


def run_read_dirs(hook_input: Dict[str, Any], allowed: Iterable[str]) -> list[str]:
    """The directories holding this run's own tool output.

    Claude Code spills a tool result too large to return into
    <transcript dir>/<session id>/tool-results/ and tells the model to Read or Grep it
    there; the Playwright MCP does the same with ~/.playwright-mcp. Both are output of a
    tool the run already holds, so reading them back is part of using that tool."""
    dirs: list[str] = []
    transcript = str(hook_input.get("transcript_path") or "")
    session_id = str(hook_input.get("session_id") or "")
    if transcript and session_id and os.path.basename(transcript) == f"{session_id}.jsonl":
        dirs.append(os.path.join(os.path.dirname(transcript), session_id, "tool-results"))
    if any(str(t).startswith("mcp__playwright__") for t in allowed):
        dirs.append(PLAYWRIGHT_OUTPUT_DIR)
    return dirs


def _inside(path: str, dirs: Iterable[str]) -> bool:
    if not path or not os.path.isabs(path):
        return False
    real = os.path.realpath(path)
    for d in dirs:
        root = os.path.realpath(d)
        if real == root or real.startswith(root + os.sep):
            return True
    return False


def reads_own_output(name: str, args: Dict[str, Any], dirs: Iterable[str]) -> bool:
    """True when a built-in Read/Grep/Glob touches only the run's own tool output."""
    dirs = list(dirs)
    if name not in FILE_READ_TOOLS or not dirs:
        return False
    if name == "Read":
        return _inside(str(args.get("file_path") or ""), dirs)
    # Grep and Glob without a path search the working directory: not the run's output.
    if not _inside(str(args.get("path") or ""), dirs):
        return False
    if name == "Glob":
        pattern = str(args.get("pattern") or "")
        if pattern.startswith("/") or ".." in pattern.replace("\\", "/").split("/"):
            return False
    return True


def _hold_sends_to_others() -> bool:
    from .settings import get as _setting
    return bool(_setting("GATE_HOLD_SENDS_TO_OTHERS"))


def role_refusal(req: Any, name: str, manager: Any, from_owner: bool) -> str:
    """Why the requester's roles, read now, do not cover this tool, or "" when they do.

    A request someone else started runs on the strength of their roles (the manager records
    which scopes that was: status["role_run"], and the handles their roles were read from:
    status["role_handles"]). The roles are read again at every tool call, not only when the
    task was routed, so a role changed or taken away stops what it allowed from that call
    on. What Aaron added himself for the task (an approved access ask) is not in role_run and
    is not re-judged. A person's permissions come from their roles only; in a group it is the
    role of the person who asked, never anything about the group."""
    status = getattr(req, "status", None) or {}
    role_run = set(status.get("role_run") or [])
    if not role_run or from_owner or manager is None:
        return ""
    from .scopes import DEFAULT_SCOPES, SCOPES
    # Every scope that carries this tool and that this request holds. If one of them is not
    # something the roles alone gave (the web, or an access Aaron approved), that is enough.
    held = set(getattr(req, "scopes", None) or [])
    carriers = {n for n, spec in SCOPES.items() if name in (spec.get("tools") or [])} & held
    if not carriers or any(n not in role_run or n in DEFAULT_SCOPES for n in carriers):
        return ""
    handles = [str(h) for h in (status.get("role_handles") or [getattr(req, "sender", "")]) if h]
    try:
        now = set(manager.store.trust_for(handles).get("scopes") or [])
    except Exception:
        return "Could not read this person's roles just now. Finish with what you have."
    if carriers & now:
        return ""
    return (f"This person's roles no longer allow {sorted(carriers)[0]}. Do not try another route to it; "
            "finish with what you have and say what could not be done.")


def decide(req: Any, name: str, args: Dict[str, Any], allowed: Iterable[str], *,
           from_owner: bool, protected: list[str], manager: Any,
           confirm_sends: bool, owner_handle: Any,
           read_dirs: Iterable[str] = ()) -> tuple[str, str, str]:
    """Return (allow, deny, or defer), a plain reason, and the hold kind."""
    allowed_set = set(allowed)
    if name in HARNESS_TOOLS:
        return "allow", "", ""
    lms = callclass.lms_refusal(name, args)
    if lms:
        # Only the school routine's approved submit presses Submit in the LMS (gate/schoolwork.py),
        # never a run, whoever asked: refused, not held.
        return ("deny", f"Refused: {lms}. Submitting or confirming in the LMS is done only by the approved "
                "school submit, never by a run. Do not try another route; say what is ready instead.", "school")
    if name not in allowed_set and reads_own_output(name, args, read_dirs):
        return "allow", "", ""
    refusal = role_refusal(req, name, manager, from_owner)
    if refusal:
        return "deny", refusal, "role"
    if "prepare" in (req.status or {}):
        from . import prepare, workactions
        fresh = manager.store.get_request(req.id) if manager is not None else None
        prepared = ((fresh or req).status or {}).get("prepare") or {}
        work = prepared.get("work") or {}
        if work.get("state") in ("pending", "running", "done") and not work.get("continued"):
            if name != outcomes.QUIET_TOOL and not prepare.is_read(name, args):
                return "deny", "Work is already queued. End now with nothing_to_send; its completion will continue this task.", "prepare"
        blocked = {outcomes.ASK_TOOL, "mcp__host__request_access", "mcp__host__change_code", "mcp__host__set_followup",
                   "mcp__host__cancel_followup", "mcp__host__claude_session_send", "mcp__host__mac_files",
                   "mcp__host__change_mac_work", "mcp__host__get_mac_work", "mcp__host__claude_session_read",
                   "mcp__host__mac_messages", "mcp__host__texts_brief", hosttools.MAC_FILES_WRITE_TOOL,
                   hosttools.MAC_SHELL_TOOL}
        if name in blocked or name in hosttools.CONNECTION_TOOLS or name.startswith("mcp__host__admin_"):
            return "deny", "Prepared work cannot ask questions, request access, set timers or change the host.", "prepare"
        if name not in allowed_set:
            return "deny", "That tool is outside this prepared task's scope. End with nothing_to_send.", "scope"
        if req.status.get("feed_source") == prepare.GOAL_SOURCE:
            # A goal check is quiet and narrow, enforced here rather than by its prompt: it
            # messages nobody (code decides what Aaron hears), and touches no patient data.
            from . import goals
            if name == outcomes.SEND_TOOL:
                return "deny", ("A goal check messages nobody. Put what you found in your final JSON and "
                                "end with nothing_to_send."), "goal"
            import json as _json
            if goals._PATIENT.search(name + " " + _json.dumps(args, default=str)):
                return "deny", "Patient data is never touched from here. End with nothing_to_send.", "goal"
        if name == workactions.START_WORK:
            if workactions.START_WORK not in workactions.offered_tools(req):
                return "deny", "Work is unavailable for this prepared task. End with nothing_to_send.", "prepare"
            return "allow", "", ""
        if name in (outcomes.QUIET_TOOL, outcomes.REACH_TOOL, "mcp__host__rows_where", "mcp__host__state_why"):
            return "allow", "", ""
        if name == outcomes.SEND_TOOL:
            try:
                dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
            except ValueError:
                dest = {}
            if dest.get("owner") and dest.get("mode") != "email" and not args.get("images"):
                if req.status["prepare"].get("preview"):
                    return "deny", "Preview sends nothing. End with nothing_to_send.", "prepare"
                return "allow", "", ""
            if req.status.get("feed_source") in prepare.CHAT_SOURCES:
                chat = str(req.status["prepare"]["item"].get("key") or "").split(":", 1)[0]
                return ("deny", "This chat is on Aaron's own Telegram: reply as him with mcp__host__telegram_send "
                        f"chat=\"{chat}\". send_message would come from the assistant.", "prepare")
        elif prepare.is_read(name, args):
            return "allow", "", ""
        verdict = classify(name, args, owner_handle=owner_handle, protected=protected)
        if not verdict.held and alwaysrules.covers(getattr(manager, "store", None), name, verdict):
            # Aaron said "Always" for this tool and kind of call: it runs, and never for the held class.
            return "allow", "", ""
        if manager is None:
            return "deny", "Prepared work cannot persist its held call. End with nothing_to_send.", "prepare"
        limit = prepare.max_holds(prepared)
        if not manager.store.hold_prepared_call(req.id, name, args, limit=limit):
            return "deny", (f"This item already holds {limit} write{'s' if limit > 1 else ''}, the most it may. "
                            "End now with nothing_to_send."), "prepare"
        if limit > 1:
            return ("deny", "Held for Aaron's yes. If he says yes it runs exactly as written. Do not retry it. "
                    "If finishing the job needs another write too (the calendar invite after the confirming "
                    "email, or telling the person who asked), make it now with its own state_why; otherwise "
                    "end now with nothing_to_send.", "prepare")
        return ("deny", "Held for Aaron's yes. If he says yes it runs exactly as written. "
                "Do not retry it or try another route. End now with nothing_to_send.", "prepare")
    if name == "mcp__host__claude_session_send" and not (from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", "Only Aaron, as the verified commander, can pass messages into his Claude Code sessions.", "commander_only"
    if name in ("mcp__host__change_mac_work", "mcp__host__get_mac_work", "mcp__host__claude_session_read") and not (
            from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", "Only Aaron, as the verified commander, can do that with his Claude sessions.", "commander_only"
    if name == "mcp__host__mac_files" and not (from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", hosttools.MAC_FILES_REFUSAL, "commander_only"
    if name in hosttools.MAC_CONTROL_TOOLS and not (from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", hosttools.MAC_CONTROL_REFUSAL, "commander_only"
    if name in ("mcp__host__mac_messages", "mcp__host__texts_brief") and not (
            from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", hosttools.MAC_MESSAGES_REFUSAL, "commander_only"
    if name == hosttools.IMESSAGE_SEND_TOOL and not (from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", hosttools.IMESSAGE_SEND_REFUSAL, "commander_only"
    from . import codework
    if name == codework.CHANGE_TOOL:
        # The tool body re-checks who asked and which repo; the merge it leads to is always held.
        if codework.reach(manager, req, bool(from_owner)) is None:
            return "deny", "A code change needs Aaron, or a role that covers this project.", "code"
        return "allow", "", ""
    if name in hosttools.CONNECTION_TOOLS and not (from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", "Only Aaron, as the verified owner, can add, change or remove a connection.", "commander_only"
    if name.startswith("mcp__host__admin_") and not from_owner:
        return "deny", f"Only Aaron, as the verified commander, can change {_ASSISTANT}'s own settings.", "commander_only"
    if name not in allowed_set:
        scope = scope_for_tool(name)
        refused = set((req.status or {}).get("access_refused") or [])
        if scope and scope in refused:
            return "deny", "Aaron already refused that access for this task. Finish with what you have.", "scope"
        if scope and "mcp__host__request_access" in allowed_set:
            return ("deny", f'{name} needs {scope}, which is outside this task\'s scope. '
                    f'Call request_access with access ["{scope}"] and one sentence saying why. '
                    "Then stop and say you are waiting. Do not try another route to the same data.", "scope")
        return "deny", f"{name} is outside this task's scope; do not retry it.", "scope"
    from . import workactions
    if name == workactions.START_WORK:
        return "deny", "Internal prepared work is unavailable for this run.", "prepare"
    if name == hosttools.IMESSAGE_SEND_TOOL:
        # A text sent as Aaron from his own Messages: always held, whatever the send settings, the
        # schedule or the chat. He sees the exact words and who gets them; "#N yes" sends it once.
        return "defer", f"Ask Aaron before texting {args.get('chat') or '(no chat in the call)'}.", "send"
    if name == workactions.START_AGENT:
        # Every ordinary launch is held, including owner and scheduled calls.
        # A native deferred/resumed SDK call must never become a launch route.
        return "deny", workactions.hold_agent(manager, req, args), "agent"
    if (req.status or {}).get("feed_source"):
        if name == outcomes.SEND_TOOL:
            try:
                dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
            except ValueError:
                return "deny", "No owner destination is available.", "feed"
            if not dest["owner"] or dest["mode"] == "email" or args.get("images"):
                return "deny", "Feed runs may send only one short text to Aaron.", "feed"
        # Feed tools have already been restricted to reads and the two outcomes.
        return "allow", "", ""
    if name in (outcomes.QUIET_TOOL, outcomes.REACH_TOOL):
        # Ending quietly and looking up where someone can be reached touch nothing.
        return "allow", "", ""
    if name == outcomes.ASK_TOOL:
        status = req.status or {}
        if not outcomes.ask_enabled():
            return "deny", "Asking Aaron is off. Finish with what you have and say plainly what is missing.", "ask"
        # Past ASK_LIMIT the ask is still made: it stays open as a card (manager.handle_ask) and nothing
        # more is said. Each ask waits for his answer, so this cannot loop.
        if not str(args.get("question") or "").strip():
            return "deny", "Give the question in one short line.", "ask"
        from . import askwords
        kinds = askwords.found(str(args.get("question") or ""))
        if kinds:
            return "deny", askwords.refusal(kinds), "ask"
        if args.get("kind") not in ("permission", "input"):
            return "deny", 'kind must be "permission" (a yes or no) or "input" (a detail or a choice).', "ask"
        # Always deferred: the run ends here with its session saved, Aaron is texted the
        # question, and his answer resumes this exact call (manager.handle_ask).
        return "defer", "Asking Aaron.", "ask"
    if name == outcomes.SEND_TOOL:
        try:
            dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
        except ValueError:
            # The tool itself says what was wrong with the address; nothing is sent.
            return "allow", "", ""
        if dest.get("owner"):
            return "allow", "", ""
        if dest.get("requester") and not (_hold_sends_to_others() and not req.schedule_id):
            # Answering the person who asked, or telling Aaron himself, needs no sign-off.
            return "allow", "", ""
        if _hold_sends_to_others() and not req.schedule_id:
            # Let the call through: manager.send holds it as its own "#id yes / no" (or
            # sends it when it is Aaron's answer going back to the chat he asked in).
            # Deferring the call instead parked the whole run, and a second deferral in
            # a resumed session came back to the run as "blocked" (#536, 2026-11-18).
            return "allow", "", ""
        if req.schedule_id or confirm_sends:
            return "defer", f"Ask Aaron before sending to {outcomes.describe(dest)}.", "send"
        return "allow", "", ""
    if blocks_requester_send(req, name, args, protected):
        if outcomes.SEND_TOOL in allowed_set:
            # One way to answer the person who asked, so it is recorded as the answer and
            # the gateway does not answer them a second time.
            return ("deny", 'Answer the person who asked with send_message, to "requester". It goes '
                    "back on the surface they wrote from.", "requester")
        return "deny", "Do not message the requester; the gateway delivers your result. Put the answer in your final status and stop.", "requester"
    if name == "mcp__host__request_access":
        if int((req.status or {}).get("access_ask_count") or 0) >= 2:
            return "deny", "You have already asked twice; finish with what you have.", "access"
        choices = hosttools.access_choices(req, bool(from_owner) or hosttools.owner_asked_request(manager, req))
        names = args.get("access")
        if not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names):
            return "deny", "Give one or more exact access names.", "access"
        if any(n in (req.status or {}).get("access_refused", []) for n in names):
            return "deny", "Aaron already refused that access for this task. Finish with what you have.", "access"
        if any(n not in choices for n in names):
            return "deny", hosttools.NO_SUCH_ACCESS, "access"
        if not str(args.get("why") or "").strip():
            return "deny", "Say in one sentence why this task needs that access.", "access"
        # An access ask always ends the run here. What this person's role and their own
        # grants already cover is given at once and the same session continues with those
        # tools loaded; only what is left over goes to Aaron (manager.handle_access_ask).
        # Granting inside the run would hand over tools whose servers this run never loaded.
        return "defer", "Checking this access before continuing.", "access"
    return decide_step(req, name, args, from_owner=from_owner, protected=protected, manager=manager,
                       confirm_sends=confirm_sends, owner_handle=owner_handle)


def classify(name: str, args: Dict[str, Any], *, owner_handle: Any = None, protected: Any = (),
             owner_task: bool = False) -> "callclass.Verdict":
    """The call's class (callclass.py), with who counts as the owner for recipients."""
    def owner_only(recips: list) -> bool:
        return bool(recips) and owner_handle is not None and all(owner_handle(r, list(protected or [])) for r in recips)
    return callclass.classify(name, args or {}, owner_task=owner_task, owner_only=owner_only,
                              read_scope_tools=callclass.registry_read_tools())


def owner_task(req: Any, manager: Any, from_owner: bool) -> bool:
    """A task Aaron started himself, in his own words (what he means by agentic): not a schedule,
    not a feed or prepared item, not someone else's request."""
    status = getattr(req, "status", None) or {}
    if getattr(req, "schedule_id", None) or status.get("feed_source") or "prepare" in status:
        return False
    return bool(from_owner) or hosttools.owner_asked_request(manager, req)


def _legacy_step(req: Any, name: str, args: Dict[str, Any], *, protected: list, confirm_sends: bool,
                 owner_handle: Any) -> tuple[str, str, str]:
    """The rule before the three classes: sends held under the send settings, deletes held."""
    if is_outbound_message(name, args):
        recips = recipients_of(args)
        owner_only = bool(recips) and all(owner_handle(r, protected) for r in recips)
        if (req.schedule_id or confirm_sends) and not owner_only:
            who = ", ".join(recips) or "(no recipient in the call)"
            return "defer", f"Ask Aaron before sending to {who}.", "send"
    if is_destructive(name, args):
        return "defer", "Ask Aaron before deleting, cancelling or replacing anything.", "destructive"
    return "allow", "", ""


def decide_step(req: Any, name: str, args: Dict[str, Any], *, from_owner: bool, protected: list, manager: Any,
                confirm_sends: bool, owner_handle: Any) -> tuple[str, str, str]:
    """An in-scope call that no earlier rule settled, by its class (callclass.py):

    - a read runs, for anyone;
    - the always-held class waits for Aaron, whoever asked;
    - in a task Aaron started himself, every other step runs;
    - for anyone else, the rule before the classes stands (no new freedom)."""
    if name.startswith(("mcp__host__", "mcp__inkbox__")):
        # The assistant's own tools carry their own checks above; their old rule stands.
        return _legacy_step(req, name, args, protected=protected, confirm_sends=confirm_sends,
                            owner_handle=owner_handle)
    mine = owner_task(req, manager, from_owner)
    verdict = classify(name, args, owner_handle=owner_handle, protected=protected, owner_task=mine)
    refused = set((getattr(req, "status", None) or {}).get("refused_tools") or [])
    if name in refused and not verdict.read:
        # The hold stays on the real call: a no from Aaron is not routed around with another version of it.
        return ("deny", f"Aaron said no to {callclass.short_name(name)} in this task. Do not try it again in "
                "another form; finish with what you have and say what could not be done.", "refused")
    if verdict.read:
        return "allow", "", ""
    if verdict.held:
        kind = "send" if verdict.kind == "reach" and is_outbound_message(name, args) else "destructive"
        if kind == "send":
            who = ", ".join(recipients_of(args)) or "(no recipient in the call)"
            return "defer", f"Ask Aaron before sending to {who}.", "send"
        return "defer", f"Ask Aaron first: this {callclass.describe_kind(verdict.kind)}.", "destructive"
    if mine:
        return "allow", "", ""
    return _legacy_step(req, name, args, protected=protected, confirm_sends=confirm_sends,
                        owner_handle=owner_handle)


def hook_result(decision: str, reason: str) -> Dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}
