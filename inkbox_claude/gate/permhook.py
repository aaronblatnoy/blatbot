"""One decision for every Claude Code tool call, including pre-allowed tools."""

from __future__ import annotations

from inkbox_claude.instance import ASSISTANT as _ASSISTANT, ASSISTANT_UPPER as _ASSISTANT_UPPER, ASSISTANT_EMAIL as _ASSISTANT_EMAIL, SERVER_NAME as _SERVER_NAME, OWNER_FIRST as _OWNER_FIRST  # noqa: F401
import logging
import os
import re
from typing import Any, Dict, Iterable, Optional

from .jevagent import is_destructive, is_outbound_message, recipients_of
from .scopes import blocks_requester_send, scope_for_tool
from . import hosttools
from . import outcomes
from . import alwaysrules, callclass, carry, toolclass

logger = logging.getLogger(__name__)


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
        # The Playwright MCP writes its snapshots under the run's own working directory as well
        # (<cwd>/.playwright-mcp); reading those back was refused as outside the task (2026-12-07..14).
        cwd = str(hook_input.get("cwd") or "")
        if cwd and os.path.isabs(cwd):
            dirs.append(os.path.join(cwd, ".playwright-mcp"))
    return dirs


def screenshot_file(name: str, args: Dict[str, Any], cwd: str) -> str:
    """The file a browser screenshot this run takes is written to ("" when it names none): the run's own output,
    which it may read back."""
    if callclass.short_name(name) != "browser_take_screenshot" or callclass.server_of(name) != "playwright":
        return ""
    filename = str((args or {}).get("filename") or "").strip()
    if not filename or not cwd:
        return ""
    return filename if os.path.isabs(filename) else os.path.join(cwd, filename)


def absolute_read_args(name: str, args: Dict[str, Any], cwd: str) -> Dict[str, Any]:
    """A built-in file read's path made absolute against the run's working directory, as Claude Code itself reads
    it, so a relative path to the run's own output is judged as that file."""
    if name not in FILE_READ_TOOLS or not cwd:
        return args
    out = dict(args or {})
    for key in ("file_path", "path"):
        value = str(out.get(key) or "")
        if value and not os.path.isabs(value) and not value.startswith("~"):
            out[key] = os.path.normpath(os.path.join(cwd, value))
    return out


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


# ---------------------------------------------------------------------------------------------
# Reads never ask (the owner, 2026-12-15: "any read i want you should never ask for permission, you should
# just deliver it"; of the people in a role: "any read they ask for in these should not hassle me").
#
# - The owner's own request, on any channel: a read never becomes a question, a card or an approval. A read
#   outside the scopes his run was given is granted to the run then and there (reads_granted), a server's
#   destructive mark never holds it, and his run is never told to ask him about one.
# - A request from someone in a role: a read inside a scope their roles hold never asks; a server's mark never
#   holds it. A read outside their roles stays outside, exactly as before.
# - Writes, sends, deletes, merges, payments and anything outward ask exactly as before. Owner-only scopes stay
#   the owner's. Proactive work (schedules, timers, goals, suggestions, feeds, prepared items) is unchanged.
# ---------------------------------------------------------------------------------------------

READS_GRANTED_KEY = "reads_granted"
VAULT_TOOLS = frozenset({"mcp__host__vault_search", "mcp__host__vault_read", "mcp__host__vault_list"})


def timed_run(req: Any) -> bool:
    """A run a timer started: a schedule's, or a follow-up's (gate/timerguard.py). Its message to anyone other than
    the owner or the person who asked waits for his yes: a schedule's card covered only where it reports, and a
    follow-up was never asked about at all."""
    return bool(getattr(req, "schedule_id", None) or (getattr(req, "status", None) or {}).get("followup_id"))


def owner_own(req: Any, manager: Any, from_owner: bool) -> bool:
    """The owner's own request, in his own words, on any channel: not proactive work. Any doubt: no."""
    try:
        return owner_task(req, manager, from_owner) and not proactive(req)
    except Exception:  # noqa: BLE001
        return False


OUTSIDE_WRITE_REASON = (f"Ask {_OWNER_FIRST} first: this change is outside what this task was given, so this exact call "
                        "waits for his yes. Say you are waiting for it; do not try another route.")


def asks_for_write_outside(req: Any, name: str, args: Dict[str, Any], manager: Any, from_owner: bool, *,
                           owner_handle: Any = None, protected: Any = ()) -> bool:
    """A write the run was not given, in the owner's own request, on a connection's tool: asked of him with its exact
    call, never refused in silence. Not a read (reads have their own rule), not the assistant's own host tools, not a
    tool he set to never, not a call carrying a key or password to someone else, not anyone else's request and not
    background work (a prepared run requests its writes on
    its own card, gate/blockedwrites.py). Any doubt: no, and the call is refused as before."""
    try:
        if not name.startswith("mcp__") or name.startswith(("mcp__host__", "mcp__inkbox__")):
            return False
        if manager is None or not owner_own(req, manager, from_owner):
            return False
        owner_only = _owner_only_fn(owner_handle, protected)
        from . import secretsend
        if secretsend.found(args) and secretsend.reaches_others(name, args, owner_only):
            # A key or password on its way to someone else, outside the run's access: refused as before, never
            # turned into a card whose yes would run it (tests/test_no_secrets_out.py).
            return False
        c = toolclass.class_of(name, args, owner_only=owner_only)
        if c.read:
            return False
        return toolclass.permission_of(name, args, c, owner_only=owner_only).value != toolclass.NEVER
    except Exception:  # noqa: BLE001
        return False


def unmarked_read(name: str, args: Dict[str, Any], *, owner_handle: Any = None, protected: Any = ()) -> bool:
    """The tool table says the call is a read (gate/toolclass.py); a server's mark never makes a read anything else.
    Claude Code's file tools are never this (run_read_dirs)."""
    if name in FILE_READ_TOOLS or name in HARNESS_TOOLS:
        return False
    try:
        return classify(name, args, owner_handle=owner_handle, protected=protected).read
    except Exception:  # noqa: BLE001
        return False


def role_covers(req: Any, name: str, manager: Any) -> bool:
    """A scope carrying this tool is held by the requester's roles, read now (never an owner-only scope)."""
    if manager is None:
        return False
    from .scopes import SCOPES, OWNER_ONLY_SCOPES
    carriers = {n for n, spec in SCOPES.items() if name in (spec.get("tools") or [])} - set(OWNER_ONLY_SCOPES)
    if not carriers:
        return False
    status = getattr(req, "status", None) or {}
    handles = [str(h) for h in (status.get("role_handles") or [getattr(req, "sender", "")]) if h]
    try:
        held = set(manager.store.trust_for(handles).get("scopes") or [])
    except Exception:  # noqa: BLE001 - roles unreadable: nothing is assumed
        return False
    return bool(carriers & held)


def reads_never_ask(req: Any, name: str, manager: Any, from_owner: bool) -> bool:
    """Whether a read of this tool may never ask anyone on this request: the owner's own request, or someone whose
    roles hold a scope carrying the tool."""
    return owner_own(req, manager, from_owner) or role_covers(req, name, manager)


def public_call(req: Any, name: str, args: Dict[str, Any]) -> bool:
    """A public read is in everyone's scope (2026-12-24: "any public read automatically is permitted"). A run cut off
    from the web because it reads an email someone else wrote stays cut off (gate/mailwork.py)."""
    from . import mailwork, publicread
    return publicread.is_public(name, args) and not mailwork.no_web(req)


def _granted_during_run(req: Any, name: str, manager: Any) -> bool:
    """The tool belongs to a scope granted to this request while its run was going (an access ask granted in
    the run, a system he named, a read granted here). The run's own list of tools was fixed when it started, so
    without this a grant made mid-run was refused again at the very next call (2026-12-01: a run granted
    the LMS asked him to start a fresh request). The vault tools are bounded by folders fixed at start: they
    load with the next run instead."""
    if manager is None or name in VAULT_TOOLS:
        return False
    try:
        fresh = manager.store.get_request(getattr(req, "id", None))
    except Exception:  # noqa: BLE001
        fresh = None
    if fresh is None:
        return False
    status = fresh.status or {}
    added = set(status.get("access_granted") or []) | set(status.get("owner_named_added") or []) \
        | set(status.get(READS_GRANTED_KEY) or [])
    added &= set(fresh.scopes or [])
    if not added:
        return False
    from .scopes import SCOPES
    return any(name in ((SCOPES.get(s) or {}).get("tools") or []) for s in added)


def _record_read_grant(req: Any, scope: str, manager: Any) -> None:
    """The scope joins the request, on its stored record and on the run's own copy, and is noted."""
    fresh = manager.store.get_request(req.id) or req
    scopes = list(dict.fromkeys(list(fresh.scopes or []) + [scope]))
    manager.store.set_scopes(req.id, scopes)
    status = dict((manager.store.get_request(req.id) or fresh).status or {})
    status[READS_GRANTED_KEY] = list(dict.fromkeys(list(status.get(READS_GRANTED_KEY) or []) + [scope]))
    status["access_granted"] = list(dict.fromkeys(list(status.get("access_granted") or []) + [scope]))
    manager.store.set_state(req.id, (manager.store.get_request(req.id) or fresh).state, status=status)
    try:
        req.scopes = list(dict.fromkeys(list(getattr(req, "scopes", None) or []) + [scope]))
        req.status = {**(getattr(req, "status", None) or {}), READS_GRANTED_KEY: status[READS_GRANTED_KEY],
                      "access_granted": status["access_granted"]}
    except Exception:  # noqa: BLE001 - a frozen copy: the stored record is what counts
        pass
    try:
        from .scopes import LABELS
        manager.task_note(req, "approved", "Granted " + (LABELS.get(scope) or scope) + f" for {_OWNER_FIRST}'s read.")
    except Exception:  # noqa: BLE001
        pass


def background_read(req: Any, name: str, args: Dict[str, Any], allowed_set: set, *, from_owner: bool, manager: Any,
                    owner_handle: Any, protected: Any) -> bool:
    """A read of a connection this run has open, in the gateway's own work for him (an arriving item, a feed, a schedule,
    a timer, a goal): it runs, whichever of that connection's scopes the run was given. Never someone else's request,
    whose access is their role's, never the assistant's own host tools, and never an access he refused for this task."""
    server = callclass.server_of(name)
    if not server or server in ("host", "inkbox") or name in VAULT_TOOLS:
        return False
    status = getattr(req, "status", None) or {}
    try:
        his = "prepare" in status or bool(status.get("feed_source")) or (
            proactive(req) and (bool(from_owner) or hosttools.owner_asked_request(manager, req)))
        if not his or status.get("role_run") or scope_for_tool(name) in set(status.get("access_refused") or []):
            return False
        return any(callclass.server_of(t) == server for t in allowed_set) and unmarked_read(
            name, args, owner_handle=owner_handle, protected=protected)
    except Exception:  # noqa: BLE001 - whose work it is unknown: decided as before
        return False


def owner_read_outside_scope(req: Any, name: str, args: Dict[str, Any], allowed_set: set, *, from_owner: bool,
                             manager: Any, owner_handle: Any, protected: Any) -> Optional[tuple[str, str, str]]:
    """The owner's own read of a tool his run was not given: never asked about. Its scope is granted to the run and
    the call runs; a read of a tool in no scope runs when its server is already loaded in this run. A vault folder
    in a group is refused to the run, never asked (gate/knowledge.py); vault tools load with the next run. None
    when this is not the owner's own read."""
    if manager is None or not owner_own(req, manager, from_owner):
        return None
    if not unmarked_read(name, args, owner_handle=owner_handle, protected=protected):
        return None
    status = getattr(req, "status", None) or {}
    scope = scope_for_tool(name)
    if scope is None:
        server = callclass.server_of(name)
        loaded = bool(server) and server not in ("host", "inkbox") and any(
            callclass.server_of(t) == server for t in allowed_set)
        if not loaded:
            return None
        logger.info("[permhook] #%s %s's read of %s (in no scope, on a server this run holds): runs",
                    getattr(req, "id", "?"), _OWNER_FIRST, callclass.short_name(name))
        return "allow", "", "owner_read"
    if scope in set(status.get("access_refused") or []):
        return None
    from . import knowledge
    if knowledge.is_vault_scope(scope):
        try:
            in_group = knowledge.chat_is_group(manager.store, str(getattr(req, "chat_id", "") or ""))
        except Exception:  # noqa: BLE001
            in_group = True
        if in_group:
            return None
    _record_read_grant(req, scope, manager)
    logger.info("[permhook] #%s %s's read of %s: %s granted in the run, not asked",
                getattr(req, "id", "?"), _OWNER_FIRST, callclass.short_name(name), scope)
    if name in VAULT_TOOLS:
        return ("deny", f"Granted {scope}. Vault notes open when this run ends and the task continues with them; "
                "finish this step now without them.", "scope")
    return "allow", "", "owner_read"


def _hold_sends_to_others() -> bool:
    from .settings import get as _setting
    return bool(_setting("GATE_HOLD_SENDS_TO_OTHERS"))


def role_refusal(req: Any, name: str, manager: Any, from_owner: bool) -> str:
    """Why the requester's roles, read now, do not cover this tool, or "" when they do.

    A request someone else started runs on the strength of their roles (the manager records
    which scopes that was: status["role_run"], and the handles their roles were read from:
    status["role_handles"]). The roles are read again at every tool call, not only when the
    task was routed, so a role changed or taken away stops what it allowed from that call
    on. What the owner added himself for the task (an approved access ask) is not in role_run and
    is not re-judged. A person's permissions come from their roles only; in a group it is the
    role of the person who asked, never anything about the group."""
    status = getattr(req, "status", None) or {}
    role_run = set(status.get("role_run") or [])
    if not role_run or from_owner or manager is None:
        return ""
    from .scopes import SCOPES, free_for_anyone
    # Every scope that carries this tool and that this request holds. If one of them is not
    # something the roles alone gave (the web, or an access the owner approved), that is enough.
    held = set(getattr(req, "scopes", None) or [])
    carriers = {n for n, spec in SCOPES.items() if name in (spec.get("tools") or [])} & held
    if not carriers or any(n not in role_run or n in free_for_anyone() for n in carriers):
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
    """Return (allow, deny, or defer), a plain reason, and the hold kind. A step of a goal
    (gate/goalwork.py) gets the ordinary decision under the goal's own rule; a "carry" decision is
    passed back unchanged, for the caller to judge as for any request. Whatever the rules say, a message goes only
    where it was asked for or where the owner named (gate/destination.py)."""
    from . import destination
    if name == "mcp__host__telegram_send" and (args or {}).get("files"):
        # A file his account may not carry is refused before anything is held: he is never asked to approve a send
        # that cannot go (2026-12-29: an approved email failed on a path its mail server could not read).
        from . import tgsend
        try:
            tgsend.allowed_files(args.get("files"))
        except ValueError as exc:
            return "deny", f"{exc} Nothing was held.", "files"
    return destination.at_permission(req, name, args or {}, manager, _by_the_rules(
        req, name, args, allowed, from_owner=from_owner, protected=protected, manager=manager,
        confirm_sends=confirm_sends, owner_handle=owner_handle, read_dirs=read_dirs))


def _by_the_rules(req: Any, name: str, args: Dict[str, Any], allowed: Iterable[str], *,
             from_owner: bool, protected: list[str], manager: Any,
             confirm_sends: bool, owner_handle: Any,
             read_dirs: Iterable[str] = ()) -> tuple[str, str, str]:
    kwargs = dict(from_owner=from_owner, protected=protected, manager=manager, confirm_sends=confirm_sends,
                  owner_handle=owner_handle, read_dirs=read_dirs)
    from . import macreach
    # A command on the owner's Mac is classed by how far the Mac's kernel will let it reach (gate/macreach.py).
    args = macreach.effective(req, name, args or {}, manager)
    if name not in HARNESS_TOOLS and email_send(req, name, args, manager, owner_handle, protected):
        # An email goes out only after his press of Send on its own card (gate/sendpress.py): held here before any
        # other rule (a setting, a carried yes, an always rule, his own task, a goal, an approved proof) could let it
        # run. A refusal still refuses; prepared work keeps its own hold on the call (its card holds it).
        if (getattr(req, "status", None) or {}).get("goal_event"):
            from . import goalwork
            ordinary = goalwork.decide(req, name, args, lambda: _ordinary(req, name, args, allowed, **kwargs),
                                       manager=manager, owner_handle=owner_handle, protected=protected)
        else:
            ordinary = _ordinary(req, name, args, allowed, **kwargs)
        return email_hold(req, name, args, ordinary, recipients_of(args or {}))
    if name not in HARNESS_TOOLS and (getattr(req, "status", None) or {}).get("goal_event"):
        from . import goalwork
        return goalwork.decide(req, name, args, lambda: _ordinary(req, name, args, allowed, **kwargs),
                               manager=manager, owner_handle=owner_handle, protected=protected)
    decision = approved_call(req, name, args, manager, _ordinary(req, name, args, allowed, **kwargs))
    from . import ownchat
    if decision[0] == "defer" and ownchat.is_reaction(name) and not ownchat.asked_for_reaction(req):
        return "deny", ownchat.NO_REACTION, "reaction"      # never something for him to approve (gate/ownchat.py)
    return decision


def email_send(req: Any, name: str, args: Dict[str, Any], manager: Any, owner_handle: Any, protected: Any) -> bool:
    """Whether this call sends an email (callclass.is_email_send), with who counts as the owner for recipients."""
    def owner_only(recips: list) -> bool:
        return bool(recips) and owner_handle is not None and all(owner_handle(r, list(protected or [])) for r in recips)
    try:
        return callclass.is_email_send(name, args or {}, owner_only=owner_only, manager=manager, req=req)
    except Exception:  # noqa: BLE001 - unsure whether it sends: by its name alone
        return callclass.email_send_tool(name)


def email_hold(req: Any, name: str, args: Dict[str, Any], ordinary: tuple[str, str, str],
               recips: list) -> tuple[str, str, str]:
    """An email send's decision: never allowed. What the other rules refuse stays refused (prepared work's own hold
    is a refusal that keeps the call for its card); everything else waits for his press of Send ("defer", "send")."""
    from . import sendpress
    decision, reason, kind = ordinary
    if decision == "deny":
        return decision, reason, kind
    status = getattr(req, "status", None) or {}
    if "prepare" in status or status.get("feed_source"):
        # Work with no card of its own to hold a call on (never reached: prepared work holds every write).
        return "deny", sendpress.REFUSED, "send"
    if decision == "defer":
        return "defer", reason, "send"          # already held (a key in it is shown masked): asked as a send
    who = ", ".join(recips) or "(no recipient in the call)"
    return "defer", f"Ask {_OWNER_FIRST} before sending this email to {who}. {sendpress.BUTTON_ONLY}", "send"


def approved_call(req: Any, name: str, args: Dict[str, Any], manager: Any,
                  decision: tuple[str, str, str]) -> tuple[str, str, str]:
    """The owner's Approve on a proof, bound to one exact call on this request (gate/approvedcall.py): a call that
    would be held for his yes as a send or a change runs once, as already approved. Only a hold is lifted: a
    refusal still refuses, and a message carrying a secret is still held masked. An allowed send that matches
    uses the yes too, so the gateway's own hold on messages to others does not ask again."""
    if not isinstance((getattr(req, "status", None) or {}).get("approved_call"), dict):
        return decision
    from . import approvedcall, secretsend
    if secretsend.found(args or {}):
        return decision
    if decision[0] == "defer" and decision[2] in ("send", "destructive"):
        if approvedcall.take(req, name, args, manager):
            return "allow", "", "approved_call"
    elif decision[0] == "allow" and is_outbound_message(name, args or {}):
        approvedcall.take(req, name, args, manager)
    return decision


def _ordinary(req: Any, name: str, args: Dict[str, Any], allowed: Iterable[str], *,
              from_owner: bool, protected: list[str], manager: Any,
              confirm_sends: bool, owner_handle: Any,
              read_dirs: Iterable[str] = ()) -> tuple[str, str, str]:
    """The decision for every request (decide)."""
    allowed_set = set(allowed)
    if name in HARNESS_TOOLS:
        return "allow", "", ""
    kept = _secret_kept_out(req, name, args, owner_handle, protected, manager=manager)
    if kept and kept[0] == "deny":
        return kept         # refused before anything else could keep the call (a prepared hold stores it)
    decision = _ordinary_checks(req, name, args, allowed_set, from_owner=from_owner, protected=protected,
                                manager=manager, confirm_sends=confirm_sends, owner_handle=owner_handle,
                                read_dirs=read_dirs)
    if kept and decision[0] != "deny":
        return kept         # it would have run, or been asked plainly: asked, and shown masked (secretsend.py)
    return decision


def _ordinary_checks(req: Any, name: str, args: Dict[str, Any], allowed_set: set, *,
                     from_owner: bool, protected: list[str], manager: Any,
                     confirm_sends: bool, owner_handle: Any,
                     read_dirs: Iterable[str] = ()) -> tuple[str, str, str]:
    """_ordinary's rules, in order, before the outgoing secret check."""
    lms = callclass.lms_refusal(name, args)
    if lms:
        # Only the school routine's approved submit presses Submit in the LMS (gate/schoolwork.py),
        # never a run, whoever asked: refused, not held.
        return ("deny", f"Refused: {lms}. Submitting or confirming in the LMS is done only by the approved "
                "school submit, never by a run. Do not try another route; say what is ready instead.", "school")
    from . import docunits
    units = docunits.refusal(name, args)
    if units:
        # A number in a unit the model got wrong (line spacing as a percent): refused before it runs,
        # whoever asked, with what the number means and what to pass (gate/docunits.py).
        return "deny", units, "units"
    if name in (outcomes.SEND_TOOL, outcomes.ASK_TOOL):
        from . import googleaccounts
        # After a Google connection signed in to its account still answered "authentication needed", the run
        # never asks him to sign in, reconnect, forward or paste; it names the fault (gate/googleaccounts.py).
        # The sign-in refusal for every other ask (ownernamed.signin_refusal) is unchanged.
        fault = googleaccounts.ask_refusal(req, " ".join(str(args.get(k) or "") for k in ("question", "text")))
        if fault:
            return "deny", fault, ("ask" if name == outcomes.ASK_TOOL else "google_fault")
    if name not in allowed_set and reads_own_output(name, args, read_dirs):
        return "allow", "", ""
    from . import publicread
    if publicread.url_of(name, args) and others_request(req, manager, from_owner) \
            and publicread.private_address(publicread.url_of(name, args)):
        # Reading a page is anyone's; a page on the owner's own network is not (gate/publicread.py).
        return "deny", publicread.PRIVATE_ADDRESS, "private_address"
    refusal = role_refusal(req, name, manager, from_owner)
    if refusal:
        return "deny", refusal, "role"
    from . import toolchat
    if name in toolchat.TOOLS:
        # The tool table and its permissions: the owner only, in his own direct chat, never a group, someone else's
        # message, a schedule, a feed or prepared item. A change that loosens a limit is a hard write: held for his
        # press on a card naming the exact change. One that tightens is made at once.
        if not toolchat.owner_direct(req, manager, from_owner):
            return "deny", toolchat.REFUSAL, "commander_only"
        if name == toolchat.CHANGE_TOOL and name in allowed_set:
            change, problem = toolchat.change_of(args or {})
            if change is None:
                return "deny", problem, "tool_class"
            if toolclass.change_loosens(change):
                return ("defer", f"Ask {_OWNER_FIRST} first: this loosens a limit ({toolchat.change_words(change)}).",
                        "destructive")
            return "allow", "", ""
        if name in allowed_set:
            return "allow", "", ""
    from . import goaltools
    if name in goaltools.TOOLS:
        # A goal's plan, rhythm or outcome (gate/goaltools.py): the owner's own request only, never a schedule, a goal's
        # own run, a timer, a feed, prepared work or anyone else's request. A change is a hard write: held for his
        # press on a card built from the call's own arguments, every time, in or outside the run's access (the owner,
        # 2026-12-21: "it shouldn't give up for a hard write. it should request the hard write. always."). Reading
        # the plan and starting a ready step (his Run) are decided below, by the tool table, as any call.
        if not owner_own(req, manager, from_owner) or proactive(req):
            return "deny", goaltools.REFUSAL, "commander_only"
        if name in goaltools.CONFIG_TOOLS:
            return "defer", goaltools.hold_reason(name), "destructive"
    if name in hosttools.OWN_CHANGES_ALWAYS_HELD and not owner_own(req, manager, from_owner):
        # Letting a role read a text he asked to keep: his own request only, never a schedule, a goal, a timer,
        # prepared work or anyone else's request (refused, not held: nothing else may ask him for it).
        from . import savedtexts
        return "deny", savedtexts.SHARE_REFUSAL, "commander_only"
    from . import ownchat
    if ownchat.is_reaction(name) and proactive(req) and not ownchat.asked_for_reaction(req):
        return "deny", ownchat.NO_REACTION, "reaction"      # work he did not ask for proposes no reaction
    if "prepare" in (req.status or {}):
        from . import prepare, workactions
        fresh = manager.store.get_request(req.id) if manager is not None else None
        prepared = ((fresh or req).status or {}).get("prepare") or {}
        work = prepared.get("work") or {}
        if work.get("state") in ("pending", "running", "done") and not work.get("continued"):
            if name != outcomes.QUIET_TOOL and not prepare.is_read(name, args):
                return "deny", "Work is already queued. End now with nothing_to_send; its completion will continue this task.", "prepare"
        from . import blockedwrites, readycard
        # Work done first for an arriving item (gate/readycard.py): he hears of it once, from its one card, and
        # nothing it holds leaves before his tap on that card. A hard write it attempts is never refused in silence
        # (gate/blockedwrites.py): it is held, asked for, or shown on the card as not prepared.
        done_first = readycard.marked(req) or bool(prepared.get(readycard.MARK))
        blocked = {outcomes.ASK_TOOL, "mcp__host__request_access", "mcp__host__change_code", "mcp__host__set_followup",
                   "mcp__host__cancel_followup", "mcp__host__change_schedule", "mcp__host__wait_for", "mcp__host__claude_session_send",
                   "mcp__host__session_review_send", "mcp__host__mac_files",
                   "mcp__host__change_mac_work", "mcp__host__get_mac_work", "mcp__host__claude_session_read",
                   "mcp__host__mac_messages", "mcp__host__texts_brief", hosttools.MAC_FILES_WRITE_TOOL,
                   hosttools.MAC_SHELL_TOOL}
        if done_first:
            blocked.discard(blockedwrites.ACCESS_TOOL)    # its one way to ask for a connection it cannot see
        if name in blocked or name in hosttools.CONNECTION_TOOLS or name.startswith("mcp__host__admin_"):
            if done_first and name != outcomes.ASK_TOOL and blockedwrites.hard_write(
                    name, args, owner_handle=owner_handle, protected=protected):
                # Never held (the assistant's own host, settings and connections), but never silent: the card says it.
                blockedwrites.note_not_prepared(manager, req, name, args, blockedwrites.WHY_NOT_CARDED)
            return "deny", "Prepared work cannot ask questions, request access, set timers or change the host.", "prepare"
        if name == workactions.START_AGENT and manager is not None and name in allowed_set:
            # Its card says what the agent will do in a few lines: the run writes them with the brief (gate/outline.py).
            again = workactions.outline_again(manager, req, args)
            if again:
                return "deny", "Not held yet: " + again, "prepare"
        if done_first:
            requested = _requested_in_work_done_first(req, name, args, allowed_set, prepared, manager=manager,
                                                      owner_handle=owner_handle, protected=protected)
            if requested is not None:
                return requested
        if name not in allowed_set and not background_read(req, name, args, allowed_set, from_owner=from_owner,
                                                           manager=manager, owner_handle=owner_handle, protected=protected):
            return "deny", "That tool is outside this prepared task's scope. End with nothing_to_send.", "scope"
        if req.status.get("feed_source") == prepare.GOAL_SOURCE:
            # A goal check is quiet and narrow, enforced here rather than by its prompt: it
            # messages nobody (code decides what the owner hears), and touches no patient data.
            from . import goals
            if name == outcomes.SEND_TOOL:
                return "deny", ("A goal check messages nobody. Put what you found in your final JSON and "
                                "end with nothing_to_send."), "goal"
            import json as _json
            if goals._PATIENT.search(name + " " + _json.dumps(args, default=str)):
                return "deny", "Patient data is never touched from here. End with nothing_to_send.", "goal"
            if (prepared.get("item") or {}).get("planning") and not prepare.is_read(name, args) \
                    and name not in (outcomes.QUIET_TOOL, outcomes.REACH_TOOL, "mcp__host__rows_where",
                                     "mcp__host__state_why"):
                return "deny", ("A planning run only plans: every change is an activity of its own. Give it in "
                                "the plan and end with nothing_to_send."), "goal"
        if name == workactions.START_WORK:
            if workactions.START_WORK not in workactions.offered_tools(req):
                return "deny", "Work is unavailable for this prepared task. End with nothing_to_send.", "prepare"
            return "allow", "", ""
        from . import coursefiles, madedocs
        if name in (outcomes.QUIET_TOOL, outcomes.REACH_TOOL, "mcp__host__rows_where", "mcp__host__state_why",
                    "mcp__host__deliver_result", coursefiles.TOOL, madedocs.LOOK_TOOL):
            return "allow", "", ""
        if name == outcomes.SEND_TOOL:
            try:
                dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
            except ValueError:
                dest = {}
            if dest.get("owner") and done_first:
                if not requested_delivery(manager, req, args, dest):
                    return "deny", (f"Work done first tells {_OWNER_FIRST} nothing while it runs: he gets one card "
                                    "when it ends. Make the held write (with state_why first), or deliver_result when "
                                    "nothing goes out, then end with nothing_to_send."), "prepare"
                # The send IS the work the item asks for (the owner, 2026-12-18, of files asked for on his own chat
                # that were refused twice and never offered): kept below like every other write of a prepared run. It
                # reaches only him, so no card asks him about it: it is carried out when the run ends
                # (2026-12-24, manager.ask_confirmation, gate/ownchat.py). An email waits for his press as before.
            elif dest.get("owner") and dest.get("mode") != "email" and not args.get("images"):
                if req.status["prepare"].get("preview"):
                    return "deny", "Preview sends nothing. End with nothing_to_send.", "prepare"
                return "allow", "", ""
            elif req.status.get("feed_source") in prepare.CHAT_SOURCES:
                chat = str(req.status["prepare"]["item"].get("key") or "").split(":", 1)[0]
                return ("deny", f"This chat is on {_OWNER_FIRST}'s own Telegram: reply as him with mcp__host__telegram_send "
                        f"chat=\"{chat}\". send_message would come from the assistant.", "prepare")
        elif prepare.is_read(name, args):
            return "allow", "", ""
        verdict = classify(name, args, owner_handle=owner_handle, protected=protected)
        by_table = _prepared_by_table(req, name, args, verdict, owner_handle=owner_handle, protected=protected,
                                      work_first=done_first)
        if by_table is not None:
            return by_table
        if not done_first and not verdict.held and alwaysrules.covers(getattr(manager, "store", None), name,
                                                                      verdict, args):
            # The owner said "Always" for this tool and kind of call: it runs, and never for the held class. Never in
            # work done first for an arriving item: its write waits for his tap on its card (gate/readycard.py).
            return "allow", "", ""
        if manager is None:
            return "deny", "Prepared work cannot persist its held call. End with nothing_to_send.", "prepare"
        limit = prepare.max_holds(prepared)
        extra = {blockedwrites.RUN_ACCESS: blockedwrites.INSIDE} if done_first else None
        if not manager.store.hold_prepared_call(req.id, name, args, limit=limit, extra=extra):
            why = _why_unheld(manager, req, limit)
            if done_first:
                # What was wanted is kept on the request; its card says one more change was not prepared.
                blockedwrites.note_not_prepared(manager, req, name, args, why)
            if why == blockedwrites.WHY_UNSTORED:
                return "deny", "This write could not be kept for his tap. End now with nothing_to_send.", "prepare"
            return "deny", (f"This item already holds {limit} write{'s' if limit > 1 else ''}, the most it may. "
                            "End now with nothing_to_send."), "prepare"
        if limit > 1:
            return ("deny", f"{HELD_PREFIX} If he says yes it runs exactly as written. Do not retry it. "
                    "If finishing the job needs another write too (the calendar invite after the confirming "
                    "email, or telling the person who asked), make it now with its own state_why; otherwise "
                    "end now with nothing_to_send.", "prepare")
        return ("deny", f"{HELD_PREFIX} If he says yes it runs exactly as written. "
                "Do not retry it or try another route. End now with nothing_to_send.", "prepare")
    if name == "mcp__host__claude_session_send" and not (from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", f"Only {_OWNER_FIRST}, as the verified commander, can pass messages into his Claude Code sessions.", "commander_only"
    if name == "mcp__host__session_review_send" and not (from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", f"Only {_OWNER_FIRST}, in his own request, can pass words into the session that sent a proof.", "commander_only"
    if name in ("mcp__host__change_mac_work", "mcp__host__get_mac_work", "mcp__host__claude_session_read") and not (
            from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", f"Only {_OWNER_FIRST}, as the verified commander, can do that with his Claude sessions.", "commander_only"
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
            return "deny", f"A code change needs {_OWNER_FIRST}, or a role that covers this project.", "code"
        return "allow", "", ""
    if name in hosttools.CONNECTION_TOOLS and not (from_owner or hosttools.owner_asked_request(manager, req)):
        return "deny", f"Only {_OWNER_FIRST}, as the verified owner, can add, change or remove a connection.", "commander_only"
    if name.startswith("mcp__host__admin_") and not from_owner:
        return "deny", f"Only {_OWNER_FIRST}, as the verified commander, can change {_ASSISTANT}'s own settings.", "commander_only"
    if name not in allowed_set and _granted_during_run(req, name, manager):
        # Granted to this request since the run started: decided below as any call in its scope.
        allowed_set = allowed_set | {name}
    if name not in allowed_set and public_call(req, name, args):
        return "allow", "", ""
    if name not in allowed_set:
        if publicread.marked(req):
            return "deny", f"{name} is not public information. Answer from public sources.", "scope"
        owner_read = owner_read_outside_scope(req, name, args, allowed_set, from_owner=from_owner, manager=manager,
                                              owner_handle=owner_handle, protected=protected)
        if owner_read is not None:
            return owner_read
        if background_read(req, name, args, allowed_set, from_owner=from_owner, manager=manager,
                           owner_handle=owner_handle, protected=protected):
            return "allow", "", ""
        scope = scope_for_tool(name)
        refused = set((req.status or {}).get("access_refused") or [])
        if scope and scope in refused:
            return "deny", f"{_OWNER_FIRST} already refused that access for this task. Finish with what you have.", "scope"
        if scope and "mcp__host__request_access" in allowed_set:
            return ("deny", f'{name} needs {scope}, which is outside this task\'s scope. '
                    f'Call request_access with access ["{scope}"] and one sentence saying why. '
                    "Then stop and say you are waiting. Do not try another route to the same data.", "scope")
        if asks_for_write_outside(req, name, args, manager, from_owner, owner_handle=owner_handle, protected=protected):
            # No access to ask for carries this tool (it is in none, or asking is not offered in this run): his own
            # request never gives up on a write. The exact call waits for his yes on its card (the owner, 2026-12-21:
            # "it shouldn't give up for a hard write. it should request the hard write. always.").
            return "defer", OUTSIDE_WRITE_REASON, "destructive"
        return "deny", f"{name} is outside this task's scope; do not retry it.", "scope"
    if ownchat.only_him(manager, req, name, args, owner_handle=owner_handle, protected=protected):
        # A message, a file or a reaction for him alone, in a chat of his: it just goes (gate/ownchat.py).
        return "allow", "", ""
    if name in hosttools.OWN_CHANGES_ALWAYS_HELD:
        # Always held for his yes on a card, in every chat and for every kind of run (askcard lays it out).
        return "defer", f"Ask {_OWNER_FIRST} first: this lets a role read a text he asked to keep word for word.", "destructive"
    from . import tgphoto
    if name == tgphoto.TOOL:
        # A group's photo is a change every member sees: his yes first, unless his own request just now named
        # the group and the image (gate/tgphoto.py). Never at once for proactive or background work.
        return tgphoto.decide(req, args, manager=manager, from_owner=from_owner)
    from . import tgdelete
    if name == tgdelete.TOOL:
        # Deleting its own Telegram messages, like every other held hard write: a listing touches nothing and runs;
        # his own request in his direct chat runs at once; anything else waits for his yes on its card (Delete).
        if tgdelete.is_listing(args) or tgdelete.owner_direct(req, manager, from_owner=from_owner):
            return "allow", "", ""
        return "defer", tgdelete.hold_reason(args), "destructive"
    from . import workactions
    if name == workactions.START_WORK:
        return "deny", "Internal prepared work is unavailable for this run.", "prepare"
    if name == hosttools.IMESSAGE_SEND_TOOL:
        # A text sent as the owner from his own Messages: always held, whatever the send settings, the
        # schedule or the chat. He sees the exact words and who gets them; "#N yes" sends it once.
        return "defer", f"Ask {_OWNER_FIRST} before texting {args.get('chat') or '(no chat in the call)'}.", "send"
    if name == workactions.START_AGENT:
        # His own message asking for the work is his yes to it: it starts (the tool body checks whose ask it is again,
        # and a repo launch stops at an open PR). Every other launch, a scheduled one included, is held for his tap;
        # a native deferred/resumed SDK call must never become a launch route.
        if workactions.own_launch(req, manager, from_owner):
            perm = toolclass.permission_of(name, args, toolclass.class_of(name, args))
            if perm.value == toolclass.NEVER:
                return "deny", never_reason(name, perm), "never"
            return "allow", "", ""
        return "deny", workactions.hold_agent(manager, req, args), "agent"
    if (req.status or {}).get("feed_source"):
        if name == outcomes.SEND_TOOL:
            try:
                dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
            except ValueError:
                return "deny", "No owner destination is available.", "feed"
            if not dest["owner"] or dest["mode"] == "email" or args.get("images"):
                return "deny", f"Feed runs may send only one short text to {_OWNER_FIRST}.", "feed"
        elif callclass.tool_hints(name).get("destructiveHint") is True and not callclass.classify(name, args or {}).read:
            # Background work: a tool its server marks destructive never runs from a feed, which has no card
            # to hold it on (marks_apply). A script read in full that only reads is a read (callclass.classify).
            return "deny", f"{callclass.short_name(name)} is marked destructive by its server; a feed only reads.", "feed"
        # Feed tools have already been restricted to reads and the two outcomes.
        return "allow", "", ""
    if name in (outcomes.QUIET_TOOL, outcomes.REACH_TOOL):
        # Ending quietly and looking up where someone can be reached touch nothing.
        return "allow", "", ""
    if name == outcomes.ASK_TOOL:
        status = req.status or {}
        if publicread.marked(req):
            return "deny", publicread.ASK_REFUSAL, "ask"
        if not outcomes.ask_enabled():
            return "deny", f"Asking {_OWNER_FIRST} is off. Finish with what you have and say plainly what is missing.", "ask"
        # Past ASK_LIMIT the ask is still made: it stays open as a card (manager.handle_ask) and nothing
        # more is said. Each ask waits for his answer, so this cannot loop.
        if not str(args.get("question") or "").strip():
            wrong = outcomes.misnamed_question(args)
            if wrong:
                # The question came under another name (text, message): say which parameter to use.
                return "deny", wrong, "ask"
            return "deny", "Give the question in one short line.", "ask"
        from . import askwords
        kinds = askwords.found(str(args.get("question") or ""))
        if kinds:
            return "deny", askwords.refusal(kinds), "ask"
        from . import ownernamed
        signin = ownernamed.signin_refusal(str(args.get("question") or ""))
        if signin:
            # Never ask him to sign in to or connect something this bot already has a connection for.
            return "deny", signin, "ask"
        if owner_own(req, manager, from_owner) or status.get("role_run"):
            # Never ask him whether to read something, or to look something up in a system this bot is
            # connected to: the run reads it (gate/ownernamed.read_ask_refusal).
            reading = ownernamed.read_ask_refusal(str(args.get("question") or ""))
            if reading:
                return "deny", reading, "ask"
        # A question he reads is a sentence a person would say (askwords.not_a_sentence): sent back once
        # with the reason; a second one from the same run goes through as written, so he is still asked.
        clipped = askwords.not_a_sentence(str(args.get("question") or ""), args.get("options"))
        if clipped:
            if askwords.sentence_sent_back(getattr(req, "id", None)):
                return "deny", askwords.sentence_refusal(clipped), "ask"
            logger.warning(f"[permhook] #%s asks {_OWNER_FIRST} a question that is not a sentence after one rewording; "
                           "it goes as written (%s)", getattr(req, "id", "?"), clipped.split(":")[0])
        if args.get("kind") not in ("permission", "input"):
            return "deny", 'kind must be "permission" (a yes or no) or "input" (a detail or a choice).', "ask"
        if askwords.asks_whether_to_do_it(str(args.get("question") or ""), args.get("kind")) and (
                from_owner or hosttools.owner_asked_request(manager, req)) and \
                not askwords.asked_to_check_first(str(getattr(req, "original_message", "") or "")):
            # His own message asking for the work is his yes to it: the run is sent back once to do it.
            # A second ask from the same run goes through, so a step that truly needs his yes still reaches him.
            if askwords.own_work_sent_back(getattr(req, "id", None)):
                return "deny", askwords.own_work_refusal(), "ask"
            logger.warning(f"[permhook] #%s asks {_OWNER_FIRST} again whether to do the work his message asked for; "
                           "it goes as written", getattr(req, "id", "?"))
        # Always deferred: the run ends here with its session saved, the owner is texted the
        # question, and his answer resumes this exact call (manager.handle_ask).
        return "defer", f"Asking {_OWNER_FIRST}.", "ask"
    if name == outcomes.SEND_TOOL:
        try:
            dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
        except ValueError:
            # The tool itself says what was wrong with the address; nothing is sent.
            return "allow", "", ""
        if dest.get("owner"):
            return "allow", "", ""
        if owner_own(req, manager, from_owner):
            from . import runguard, sentmedia
            together = sentmedia.send_together(req, args, runguard.sent(getattr(req, "id", 0) or 0))
            if together:
                return "deny", together, "together"     # several files for one place are one send, one card, one yes
        if dest.get("requester") and not (_hold_sends_to_others() and not req.schedule_id):
            # Answering the person who asked, or telling the owner himself, needs no sign-off.
            return "allow", "", ""
        if _hold_sends_to_others() and not req.schedule_id:
            # Let the call through: manager.send holds it as its own "#id yes / no" (or
            # sends it when it is the owner's answer going back to the chat he asked in).
            # Deferring the call instead parked the whole run, and a second deferral in
            # a resumed session came back to the run as "blocked" (#536, 2026-11-18).
            return "allow", "", ""
        if timed_run(req) or confirm_sends:
            return "defer", f"Ask {_OWNER_FIRST} before sending to {outcomes.describe(dest)}.", "send"
        return "allow", "", ""
    if blocks_requester_send(req, name, args, protected):
        if outcomes.SEND_TOOL in allowed_set:
            # One way to answer the person who asked, so it is recorded as the answer and
            # the gateway does not answer them a second time.
            return ("deny", 'Answer the person who asked with send_message, to "requester". It goes '
                    "back on the surface they wrote from.", "requester")
        return "deny", "Do not message the requester; the gateway delivers your result. Put the answer in your final status and stop.", "requester"
    if name == "mcp__host__request_access":
        if publicread.marked(req):
            return "deny", publicread.ASK_REFUSAL, "access"
        if int((req.status or {}).get("access_ask_count") or 0) >= 2 and not owner_own(req, manager, from_owner):
            return "deny", "You have already asked twice; finish with what you have.", "access"
        choices = hosttools.access_choices(req, bool(from_owner) or hosttools.owner_asked_request(manager, req))
        names = args.get("access")
        if not isinstance(names, list) or not names or any(not isinstance(n, str) for n in names):
            return "deny", "Give one or more exact access names.", "access"
        if any(n in (req.status or {}).get("access_refused", []) for n in names):
            return "deny", f"{_OWNER_FIRST} already refused that access for this task. Finish with what you have.", "access"
        if any(n not in choices for n in names):
            return "deny", hosttools.NO_SUCH_ACCESS, "access"
        if not str(args.get("why") or "").strip():
            return "deny", "Say in one sentence why this task needs that access.", "access"
        if owner_own(req, manager, from_owner):
            from .knowledge import chat_is_group, is_vault_scope
            if not any(is_vault_scope(n) and chat_is_group(manager.store, req.chat_id) for n in names):
                return "allow", "", ""
        return "defer", "Checking this access before continuing.", "access"
    return decide_step(req, name, args, from_owner=from_owner, protected=protected, manager=manager,
                       confirm_sends=confirm_sends, owner_handle=owner_handle)


HELD_PREFIX = f"Held for {_OWNER_FIRST}'s yes."


def _why_unheld(manager: Any, req: Any, limit: int) -> str:
    """Why hold_prepared_call kept nothing: the item's hold limit, or the hold could not be stored."""
    from . import blockedwrites, prepare
    try:
        fresh = manager.store.get_request(req.id)
        held = prepare.holds_of(((fresh.status or {}).get("prepare") or {}) if fresh is not None else {})
    except Exception:  # noqa: BLE001
        return blockedwrites.WHY_UNSTORED
    return blockedwrites.WHY_LIMIT if len(held) >= max(1, int(limit or 1)) else blockedwrites.WHY_UNSTORED


def _requested_in_work_done_first(req: Any, name: str, args: Dict[str, Any], allowed_set: set,
                                  prepared: Dict[str, Any], *, manager: Any, owner_handle: Any,
                                  protected: Any) -> Optional[tuple[str, str, str]]:
    """Work done first for an arriving item (gate/blockedwrites.py): an access ask is decided by code, never asked of
    him; a write tool outside the run's access is held with its exact call, or shown on the card as not prepared.
    None for every other call: decided below as before. Nothing here lets a write run."""
    from . import blockedwrites
    if name == blockedwrites.ACCESS_TOOL:
        if blockedwrites.authored_by_person(req) and not blockedwrites.sender_confirmed(req):
            blockedwrites.note_not_prepared(manager, req, name, args, blockedwrites.WHY_SENDER)
            return ("deny", f"No connection is added: {blockedwrites.WHY_SENDER}. The card says what was asked. "
                    "End with nothing_to_send.", "not_prepared")
        problem = blockedwrites.ask_problem(req, args)
        if problem:
            return "deny", problem, "access"
        if manager is None:
            return "deny", "Prepared work cannot persist its held call. End with nothing_to_send.", "prepare"
        verdict, said = blockedwrites.rule_on_access_ask(manager, req, args)
        if verdict == "granted":
            from .scopes import LABELS
            return "deny", blockedwrites.GRANTED.format(connection=LABELS.get(said) or said), "access_granted"
        blockedwrites.note_not_prepared(manager, req, name, args, said)
        return "deny", f"No connection is added: {said}. The card says what was asked. End with nothing_to_send.", \
            "not_prepared"
    if name in allowed_set or _granted_during_run(req, name, manager):
        return None
    why = blockedwrites.outside_why(req, name, args, owner_handle=owner_handle, protected=protected)
    if why is None:
        return None
    if why:
        blockedwrites.note_not_prepared(manager, req, name, args, why)
        return "deny", blockedwrites.refusal(why), "not_prepared"
    return _hold_requested(req, name, args, prepared, manager=manager, kind="prepare_outside",
                           extra={blockedwrites.RUN_ACCESS: blockedwrites.OUTSIDE},
                           told=("This tool is outside this run's access: his tap on the card is the grant for "
                                 "exactly this one call, as written. Do not retry it or try another route. End now "
                                 "with nothing_to_send."))


def _hold_requested(req: Any, name: str, args: Dict[str, Any], prepared: Dict[str, Any], *, manager: Any, kind: str,
                    extra: Dict[str, Any], told: str) -> tuple[str, str, str]:
    """Hold a requested write on the card (store.hold_prepared_call); when it cannot be held, what was wanted is kept on
    the request and the card says it was not prepared."""
    from . import blockedwrites, prepare
    if manager is None:
        return "deny", "Prepared work cannot persist its held call. End with nothing_to_send.", "prepare"
    limit = prepare.max_holds(prepared)
    if not manager.store.hold_prepared_call(req.id, name, args, limit=limit, extra=extra):
        why = _why_unheld(manager, req, limit)
        blockedwrites.note_not_prepared(manager, req, name, args, why)
        return "deny", f"Not prepared: {why}. The card says so. End now with nothing_to_send.", "not_prepared"
    return "deny", f"{HELD_PREFIX} {told}", kind


def requested_delivery(manager: Any, req: Any, args: Dict[str, Any], dest: Dict[str, Any]) -> bool:
    """Whether the assistant's own send to the owner in work done first is a write the run requests, decided by the
    call's own shape only, never by its words or the task's: it names its channel (`surface`) and that channel is not
    the one his cards arrive on (ownerroute.pick for an ask on a held write). Every channel counts, email included.
    A send to him with no channel named, or on the cards' own channel, is progress chatter while the work runs: he
    hears of the work once, from its card."""
    if not str((args or {}).get("surface") or "").strip() or not dest.get("owner"):
        return False
    from . import ownerroute
    try:
        cards = ownerroute.pick(manager, ask=True, req=req, card=True)
    except Exception:  # noqa: BLE001 - the cards' channel unknown: not told apart from chatter
        return False
    mode = str(dest.get("mode") or "")
    return bool(mode) and mode != str(cards or "")


def _secret_kept_out(req: Any, name: str, args: Dict[str, Any], owner_handle: Any,
                     protected: Any, manager: Any = None) -> Optional[tuple[str, str, str]]:
    """A message to someone else that carries a key, token or password (gate/secretsend.py): held for
    the owner, shown masked, whatever else would have let it run (a refusal still refuses it); refused
    where nothing can be held. Build proof to the owner is refused only when it carries one.
    send_message is held masked where it is sent (manager._send). None for every other call."""
    from . import proof, secretsend
    if name == proof.TOOL:
        return ("deny", secretsend.PROOF_REFUSED, "secret") if secretsend.found(args) else None
    if name == outcomes.SEND_TOOL or not secretsend.found(args):
        return None

    def owner_only(recips: list) -> bool:
        return bool(recips) and owner_handle is not None and all(owner_handle(r, list(protected or [])) for r in recips)
    if not secretsend.reaches_others(name, args, owner_only):
        return None
    if secret_readable(manager, args, owner_handle, protected):
        return None         # every recipient may read where each key came from: it goes out whole
    status = getattr(req, "status", None) or {}
    logger.warning("[permhook] #%s %s carries a secret", getattr(req, "id", "?"), callclass.short_name(name))
    if "prepare" in status or status.get("feed_source"):
        return "deny", secretsend.REFUSED, "secret"
    return "defer", secretsend.hold_reason(_OWNER_FIRST), "send"


def secret_readable(manager: Any, args: Dict[str, Any], owner_handle: Any, protected: Any) -> bool:
    """Every key in this call comes from an item every recipient may read (gate/secretreaders.py): a text the owner
    kept and shared with a role they hold, or a message their memory rule lets them read. The owner among them reads all."""
    from . import secretreaders
    from .jevagent import recipients_of
    store = getattr(manager, "store", None) if manager is not None else None
    is_owner = (lambda r: owner_handle(r, list(protected or []))) if owner_handle is not None else None
    return secretreaders.released_to(store, args or {}, recipients_of(args or {}), is_owner=is_owner)


def decide_unjudged(*args: Any, **kwargs: Any) -> tuple[str, str, str]:
    """decide() for a caller that does not run carry.confirm (the judgment and the record). A step the
    owner's yes would carry is refused here, never allowed unjudged and unrecorded: only the executor's
    permission hook, which awaits carry.confirm, may let a "carry" decision through
    (tests/test_one_yes_carries.py walks every call site of decide)."""
    decision, reason, kind = decide(*args, **kwargs)
    if kind == "carry":
        return "deny", carry.UNJUDGED_REASON, "carry_unjudged"
    return decision, reason, kind


def classify(name: str, args: Dict[str, Any], *, owner_handle: Any = None, protected: Any = (),
             owner_task: bool = False, hints: Optional[Dict[str, bool]] = None) -> "callclass.Verdict":
    """The call's class (callclass.py), with who counts as the owner for recipients. `hints` as callclass.classify
    takes them: None for the tool's recorded MCP marks, {} for none (marks_apply decides which)."""
    def owner_only(recips: list) -> bool:
        return bool(recips) and owner_handle is not None and all(owner_handle(r, list(protected or [])) for r in recips)
    return callclass.classify(name, args or {}, owner_task=owner_task, owner_only=owner_only,
                              read_scope_tools=callclass.registry_read_tools(), hints=hints)


# Status keys of work nobody asked for just now: a suggestion taken, a timer, a goal's check or step.
_PROACTIVE_KEYS = ("suggestion_id", "followup_id", "goal_id", "goal_proposal", "goal_event")


def _asked_in_group(req: Any, manager: Any) -> bool:
    """Whether the request's chat is a group chat. Raises when it cannot be told."""
    route = manager.store.thread_route(str(getattr(req, "chat_id", "") or "")) or {}
    meta = route.get("meta") or {}
    return meta.get("conversation_kind") == "group" or bool(meta.get("group_title"))


def proactive(req: Any) -> bool:
    """Work nobody asked for just now: a schedule, a feed or prepared item, a suggestion taken, a timer, a goal's
    check or step. Read from the request alone."""
    status = getattr(req, "status", None) or {}
    if getattr(req, "schedule_id", None) or status.get("feed_source") or "prepare" in status:
        return True
    from . import goalwork
    return any(status.get(k) for k in _PROACTIVE_KEYS) or goalwork.from_goal(req)


def marks_apply(req: Any, manager: Any, from_owner: bool) -> bool:
    """Whether the tools' own MCP marks (destructiveHint, readOnlyHint, recorded at sync: scopes.TOOL_HINTS) count
    for this run. The owner (2026-12-14: "Only others' and background"): a server's destructive mark holds a call
    only in work done for other people (someone else's request) and in proactive or background work (schedules,
    timers, goals, suggestions, feeds and prepared items); the owner's own request runs exactly as it did before marks
    were read, in his own chat and in a group alike (2026-12-23: work he asked for goes ahead, and a card is for a hard
    write only; the tool table says which those are). Any doubt counts as others' work (marks apply)."""
    try:
        if not owner_task(req, manager, from_owner) or proactive(req):
            return True
        _asked_in_group(req, manager)       # where he asked decides nothing, but it must be readable
        return False
    except Exception:  # noqa: BLE001 - who it is for unknown: the marks hold
        return True


def hints_for(req: Any, manager: Any, from_owner: bool) -> Optional[Dict[str, bool]]:
    """classify's `hints` for this run: the recorded marks (None) where marks_apply, none ({}) otherwise."""
    return None if marks_apply(req, manager, from_owner) else {}


def owner_task(req: Any, manager: Any, from_owner: bool) -> bool:
    """A task the owner started himself, in his own words (what he means by agentic): not a schedule,
    not a feed or prepared item, not someone else's request."""
    status = getattr(req, "status", None) or {}
    if getattr(req, "schedule_id", None) or status.get("feed_source") or "prepare" in status:
        return False
    from . import goalwork
    if goalwork.from_goal(req):
        # A goal's work is the goal's, never a task he started just now (gate/goalwork.py), even in his thread.
        return False
    return bool(from_owner) or hosttools.owner_asked_request(manager, req)


def _owner_only_fn(owner_handle: Any, protected: Any) -> Any:
    def owner_only(recips: list) -> bool:
        return bool(recips) and owner_handle is not None and all(owner_handle(r, list(protected or [])) for r in recips)
    return owner_only


def others_request(req: Any, manager: Any, from_owner: bool) -> bool:
    """Someone else's request: not the owner's own, and not work the assistant started on its own. The owner's
    permissions (always allow) never reach these: they get no more than they always got."""
    try:
        return not owner_task(req, manager, from_owner) and not proactive(req)
    except Exception:  # noqa: BLE001 - who it is for unknown: someone else's
        return True


def marked_destructive(name: str) -> bool:
    """The tool's own server marks it destructive (recorded at sync: scopes.TOOL_HINTS)."""
    return callclass.tool_hints(name).get("destructiveHint") is True


def never_reason(name: str, perm: Any) -> str:
    what = "this tool" if perm.source == "override" else f"every {toolclass.CLASS_WORDS[perm.cls]}"
    return (f"{_OWNER_FIRST} set {what} never to run ({callclass.short_name(name)}). Do not try another route; "
            "finish with what you have and say what could not be done.")


def _prepared_by_table(req: Any, name: str, args: Dict[str, Any], verdict: Any, *, owner_handle: Any,
                       protected: Any, work_first: bool) -> Optional[tuple[str, str, str]]:
    """A prepared run's call by its class and permission (gate/toolclass.py): in a suggested, work-first run a write
    the owner allows runs, as in his own runs (it stays in his own workspace and can be undone), when its class is
    sure (seeded with positive evidence, or set by him); a write or hard write he set to never is refused in any
    prepared run. None for everything else: held for his tap as before. A hard
    write is never carried out here: it is requested on the card."""
    c = toolclass.class_of(name, args, owner_only=_owner_only_fn(owner_handle, protected))
    if c.read:
        return "allow", "", ""
    perm = toolclass.permission_of(name, args, c)
    if perm.value == toolclass.NEVER:
        return "deny", never_reason(name, perm), "never"
    if work_first and c.write and c.sure and perm.value == toolclass.ALLOW and not marked_destructive(name) \
            and not name.startswith(("mcp__host__", "mcp__inkbox__")):
        from . import writekinds
        card_write = writekinds.of_call(name, args)
        if card_write and not writekinds.is_soft(card_write):
            return None         # the card's own write (Open PR, Create): requested on the card, as the card table says
        if writekinds.mailbox_kind(name, args) in writekinds.MAILBOX_KINDS:
            return None         # a change to an email in its mailbox (a label, archive, read, Trash): waits for his press
        return "allow", "", ""
    return None


def _own_hard(req: Any, name: str, args: Dict[str, Any], c: Any, *, protected: list, confirm_sends: bool,
              owner_handle: Any) -> tuple[str, str, str]:
    """A hard write of the assistant's own tools (host, inkbox), which carry their own checks above: a message to
    someone, and a change to his own settings, roles or access, ask under the send settings as always; anything
    else asks."""
    if c.send:
        if timed_run(req) or confirm_sends:
            who = ", ".join(recipients_of(args)) or "(no recipient in the call)"
            return "defer", f"Ask {_OWNER_FIRST} before sending to {who}.", "send"
        return "allow", "", ""
    if c.kind == "account" and name in hosttools.OWN_CHANGES_ASKED_WITH_SENDS:
        if req.schedule_id or confirm_sends:
            return "defer", f"Ask {_OWNER_FIRST} before changing this.", "destructive"
        return "allow", "", ""
    return "defer", f"Ask {_OWNER_FIRST} before deleting, cancelling or replacing anything.", "destructive"


def decide_step(req: Any, name: str, args: Dict[str, Any], *, from_owner: bool, protected: list, manager: Any,
                confirm_sends: bool, owner_handle: Any) -> tuple[str, str, str]:
    """An in-scope call that no earlier rule settled, by its class in the tool table (gate/toolclass.py) and the
    permission the owner set for it:

    - a read runs, for anyone, in every kind of run;
    - a write runs unless he set writes (or this tool) to ask or never; a tool its server marks destructive still
      asks in other people's and background work, as before;
    - a hard write asks (his yes on its card), runs when he set it to always allow (never for someone else's
      request, never a merge, a deploy, a pull request or an agent), or never runs."""
    owner_only = _owner_only_fn(owner_handle, protected)
    c = toolclass.class_of(name, args, owner_only=owner_only)
    own = name.startswith(("mcp__host__", "mcp__inkbox__"))
    mark_holds = (c.write and not own and marked_destructive(name) and marks_apply(req, manager, from_owner)
                  and not (callclass.is_draft_save(name, args) and owner_own(req, manager, from_owner))
                  # A write only because of its server's mark (the table's kind "marked"): his own request and a
                  # request his roles cover run it, as before (reads never ask), anywhere.
                  and not (c.kind == "marked" and reads_never_ask(req, name, manager, from_owner)))
    # Its server marks a write destructive: held in other people's and background work, as before (2026-12-14:
    # "Only others' and background"). Saving an email draft in a task he started himself is never held.
    verdict = callclass.Verdict(callclass.HELD, "marked", c.why) if mark_holds else callclass.verdict_of(c)
    # One yes covers this request's browser steps; every page a step goes to is noted, reads included.
    from . import macreach
    carried = False if own and not macreach.asks_home(name, args) else carry.check(manager, req, name, args, verdict)
    if c.read:
        return "allow", "", ""
    perm = toolclass.permission_of(name, args, c, owner_only=owner_only)
    if perm.value == toolclass.NEVER:
        return "deny", never_reason(name, perm), "never"
    refused = set((getattr(req, "status", None) or {}).get("refused_tools") or [])
    if name in refused:
        # The hold stays on the real call: a no from the owner is not routed around with another version of it.
        return ("deny", f"{_OWNER_FIRST} said no to {callclass.short_name(name)} in this task. Do not try it again in "
                "another form; finish with what you have and say what could not be done.", "refused")
    if c.write:
        if perm.value == toolclass.ASK:
            return "defer", f"Ask {_OWNER_FIRST} first: he asks to see this change before it is made.", "destructive"
        if carried:
            return "allow", "", "carry"     # runs once carry.confirm's judgment says a clear yes (executor)
        if name == macreach.TOOL and (not owner_task(req, manager, from_owner) or proactive(req)):
            # Building in the task's own folder on his Mac, or opening something there: unasked only in a task he
            # started himself. A timer's, a suggestion's or a schedule's asks, as every command did before.
            return "defer", f"Ask {_OWNER_FIRST} first: this runs something on his Mac.", "destructive"
        if mark_holds:
            return "defer", f"Ask {_OWNER_FIRST} first: this {callclass.describe_kind('marked')}.", "destructive"
        if c.unread and not owner_task(req, manager, from_owner):
            # A script whose operations could not all be read: only his own task runs it unasked, as before.
            return "defer", f"Ask {_OWNER_FIRST} first: what this changes could not be read in full.", "destructive"
        return "allow", "", ""
    # A hard write.
    if perm.value == toolclass.ALWAYS and not others_request(req, manager, from_owner):
        return "allow", "", ""
    if carried:
        return "allow", "", "carry"     # runs once carry.confirm's judgment says a clear yes (executor)
    if name == macreach.TOOL:
        return "defer", f"Ask {_OWNER_FIRST} first: this can change files anywhere in his home on his Mac.", "destructive"
    if own:
        return _own_hard(req, name, args, c, protected=protected, confirm_sends=confirm_sends,
                         owner_handle=owner_handle)
    if c.kind == "reach" and is_outbound_message(name, args):
        who = ", ".join(recipients_of(args)) or "(no recipient in the call)"
        return "defer", f"Ask {_OWNER_FIRST} before sending to {who}.", "send"
    return "defer", f"Ask {_OWNER_FIRST} first: this {callclass.describe_kind(verdict.kind)}.", "destructive"


def hook_result(decision: str, reason: str) -> Dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}
