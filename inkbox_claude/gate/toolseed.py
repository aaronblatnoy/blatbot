"""The seeding command for the tool table (gate/toolclass.py): `inkbox-claude tools seed`.

It lists every tool the instance has (the registry's scopes and resolved servers, the assistant's own in-process
tools, Claude Code's own) and proposes each one's class from what today's code decided, so the table behaves on
day one as the code did, except where that code was wrong by the definitions (a page visit held as a write because
its server marks it destructive). It prints every tool whose proposed class it is not sure of, and every tool on
which two of today's deciders disagree.

This module is the only place the name-guessing classifiers of before are called (callclass.guess,
jevagent.guess_*, the prepared run's old read test, the connection read-scope split): they propose, the table
decides. tests/test_toolclass.py checks that no decision point calls them.

A row the owner set himself (set_by is not "seeded") is never overwritten by a later seed.
"""

from __future__ import annotations

import functools
import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import toolclass
from .toolclass import HARD, READ, WRITE

# Claude Code's own tools a run may be given. Read, Grep and Glob are reads; which files they may touch is the
# permission hook's own rule (permhook.run_read_dirs), not their class.
BUILTINS = {"ToolSearch": "loads a tool's description", "Read": "reads a file", "Grep": "searches files",
            "Glob": "lists files", "LS": "lists a folder", "WebSearch": "searches the web",
            "WebFetch": "reads a web page", "TodoWrite": "keeps the run's own plan list; nothing outside the run"}

OWNER_PROBE = "owner@example.com"
OTHER_PROBE = "someone-else@example.com"
PROBE_VERBS = ("get", "list", "read", "search", "view", "status", "create", "add", "update", "edit", "set", "save",
               "draft", "delete", "remove", "cancel", "clear", "send", "reply", "post", "publish", "share", "invite",
               "merge", "deploy", "restart", "stop", "start", "run", "execute", "pay", "submit", "move", "copy",
               "archive")
DEFAULT_BRANCHES = ("", "main", "master", "trunk", "production", "prod", "release")
_PUSH_TOOLS = ("push_files", "create_or_update_file", "delete_file", "update_file")

Guess = Tuple[str, str, str, bool, bool]       # (class, kind, why, sure, whether it puts words in front of someone)


# ---------------------------------------------------------------------------------------------
# every tool the instance has
# ---------------------------------------------------------------------------------------------

def _decorated(path: Path, prefix: str) -> List[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return [prefix + m for m in re.findall(r"@tool\(\s*\"([A-Za-z0-9_\-]+)\"", text)]


def own_tools() -> List[str]:
    """The assistant's own in-process tools: the host server's and the inkbox server's."""
    here = Path(__file__).resolve().parent
    out = _decorated(here / "hosttools.py", "mcp__host__") + _decorated(here.parent / "tools.py", "mcp__inkbox__")
    from . import hosttools, jevagent
    out += [t for t in jevagent.VIRTUAL_TOOLS]
    for name in ("OWN_READ_ONLY_TOOLS", "OWN_BOOKKEEPING_TOOLS", "OWN_SEND_TOOLS", "OWN_NOT_SENDS",
                 "OWN_CHANGES_ASKED_WITH_SENDS", "OWN_CHANGES_ALWAYS_HELD", "CONNECTION_TOOLS", "MAC_CONTROL_TOOLS"):
        out += list(getattr(hosttools, name, ()) or ())
    try:
        from . import coderead, codework, outcomes, proof, schoolwork, tgdelete, tgphoto, workactions
        out += list(coderead.TOOLS) + [codework.CHANGE_TOOL, codework.MERGE_TOOL, outcomes.SEND_TOOL,
                                       outcomes.QUIET_TOOL, outcomes.REACH_TOOL, outcomes.ASK_TOOL, proof.TOOL,
                                       schoolwork.SUBMIT_TOOL, tgdelete.TOOL, tgphoto.TOOL, workactions.START_AGENT,
                                       workactions.START_WORK]
    except Exception:  # noqa: BLE001 - a module that cannot load adds nothing
        pass
    return sorted({t for t in out if t.startswith(("mcp__host__", "mcp__inkbox__"))})


def instance_tools() -> List[str]:
    """Every tool the instance can call."""
    out: set = set(BUILTINS)
    try:
        from . import scopes
        for spec in scopes.SCOPES.values():
            out.update(str(t) for t in (spec.get("tools") or []))
        for tools in scopes.load_resolved().values():
            out.update(str(t) for t in tools)
        out.update(scopes.BLATBOT_ADMIN_TOOLS + scopes.ADMIN_SCOPE_TOOLS + list(scopes.ALWAYS_TOOLS))
    except Exception:  # noqa: BLE001
        pass
    out.update(own_tools())
    return sorted(out)


# ---------------------------------------------------------------------------------------------
# what today's code decides for one call
# ---------------------------------------------------------------------------------------------

# The prepared run's read test of before made these two reads by name: they only fetch an assignment's inputs into
# the tool's own download folder (gate/prepare.py, before the table).
_DOWNLOAD_READS = ("mcp__brightspace__bs_download_assignment_files", "mcp__brightspace__bs_my_submissions")


def _unmarked_hints(tool: str) -> Dict[str, bool]:
    """The tool's recorded MCP annotations without destructiveHint: a server's mark holds a write for other people's
    and background work (permhook, unchanged) but never makes a read a write."""
    from . import callclass
    hints = callclass.tool_hints(tool)
    if hints.get("destructiveHint") is True:
        return {}               # a read-only mark beside a destructive one says nothing either way
    return dict(hints)


def _cc_map(v: Any) -> Guess:
    from . import callclass
    cls = {callclass.READ: READ, callclass.STEP: WRITE}.get(v.cls, HARD)
    return cls, v.kind, v.why, bool(v.sure)


def today(tool: str, args: Optional[Dict[str, Any]] = None,
          owner_only: Optional[Callable[[List[str]], bool]] = None) -> Guess:
    """Today's class for one call, as the permission hook's own path decided it before the table, and whether
    today's send test called it a message to someone."""
    from .jevagent import guess_outbound_message
    got = _today(tool, args, owner_only)
    send = got[0] == HARD and got[1] == "reach" and tool not in BUILTINS and guess_outbound_message(tool, dict(args or {}))
    return got[0], got[1], got[2], got[3], bool(send)


def _today(tool: str, args: Optional[Dict[str, Any]] = None,
           owner_only: Optional[Callable[[List[str]], bool]] = None) -> Tuple[str, str, str, bool]:
    from . import callclass, hosttools
    from .jevagent import guess_destructive, guess_outbound_message, recipients_of
    args = dict(args or {})
    if tool in BUILTINS:
        return READ, "builtin", BUILTINS[tool], True
    if hosttools.own_tool(tool):
        return _own_today(tool, args, owner_only)
    if tool in _DOWNLOAD_READS and not args.get("action"):
        return READ, "download", f"{callclass.short_name(tool)} fetches inputs into its own download folder", True
    if callclass.guess_browser_read_step(tool, args):
        return READ, "browser", f"{callclass.short_name(tool)} only opens or reads a page", True
    v = callclass.guess(tool, args, owner_only=owner_only, read_scope_tools=callclass.registry_read_tools(),
                        hints=_unmarked_hints(tool))
    return _cc_map(v)


def _own_today(tool: str, args: Dict[str, Any], owner_only: Optional[Callable[[List[str]], bool]]) -> Guess:
    """The assistant's own tools, by their own declarations (hosttools), as permhook.decide_step read them."""
    from . import codework, hosttools, outcomes, schoolwork, tgdelete, tgphoto, workactions
    from .jevagent import guess_destructive, guess_outbound_message, recipients_of
    short = tool.split("__")[-1]
    from . import toolchat
    if tool == toolchat.CHANGE_TOOL:
        return HARD, "account", f"{short} changes which tools are reads, writes or hard writes and their permissions", True
    from . import goaltools
    if tool in goaltools.CONFIG_TOOLS:
        return HARD, "run", f"{short} changes a goal's plan, rhythm or outcome", True
    if tool == goaltools.START_TOOL:
        # Starting a ready step is work, like his Run on its card (the owner's rule, 2026-12-21): it does not ask.
        return WRITE, "own", f"{short} starts a ready step of a goal, as his Run does", True
    if tool in hosttools.OWN_READ_ONLY_TOOLS or tool in (outcomes.QUIET_TOOL, outcomes.REACH_TOOL, toolchat.LOOKUP_TOOL):
        return READ, "own", f"{short} only reads (its own declaration)", True
    if tool in hosttools.OWN_CHANGES_ALWAYS_HELD:
        return HARD, "access", f"{short} lets a role read a kept text", True
    if tool in (codework.MERGE_TOOL,):
        return HARD, "release", f"{short} merges a pull request", True
    if tool in (workactions.START_AGENT, workactions.START_WORK, codework.CHANGE_TOOL):
        return HARD, "run", f"{short} starts work that changes things", True
    if tool == schoolwork.SUBMIT_TOOL:
        return HARD, "reach", f"{short} hands work in", True
    if tool in (tgdelete.TOOL,):
        return HARD, "delete", f"{short} deletes its own messages", True
    if tool in (tgphoto.TOOL,):
        return HARD, "reach", f"{short} changes what every member of a group sees", True
    from . import reviewsend
    if tool == reviewsend.TOOL:
        # His review, or his own words, into his own Claude Code session: his tap or his request is the consent, so
        # it runs without asking in his own request and on the event path (gate/reviewsend.py).
        return WRITE, "own", f"{short} passes his review into his own Claude Code session", True
    if tool in hosttools.OWN_BOOKKEEPING_TOOLS:
        return WRITE, "own", f"{short} is its own bookkeeping", True
    if tool in hosttools.OWN_CHANGES_ASKED_WITH_SENDS:
        return HARD, "account", f"{short} changes the owner's own settings, roles or access", True
    if tool == outcomes.ASK_TOOL:
        return WRITE, "own", f"{short} asks the owner", True
    if guess_outbound_message(tool, args):
        recips = recipients_of(args)
        if recips and owner_only is not None and owner_only(recips):
            return WRITE, "own", "a message to the owner himself", True
        return HARD, "reach", f"{short} puts words in front of someone", True
    if guess_destructive(tool, args):
        return HARD, "delete", f"{short} deletes, cancels or replaces something", True
    if tool in _OWN_REACHES:
        # Not in hosttools.OWN_SEND_TOOLS, so today they ran unasked; by the definitions they reach a person.
        return HARD, "reach", f"{short} reaches another person or agent", True
    if tool in _OWN_READS:
        return READ, "own", f"{short} only works over results the run already gathered", True
    if tool in _OWN_RUNS:
        return HARD, "run", f"{short} runs a command on a live machine", True
    from . import callclass
    if callclass.guess(tool, args).read:
        return READ, "own", f"{short} only looks something up", True
    return WRITE, "own", f"{short} changes something of its own", True


_OWN_REACHES = frozenset({"mcp__inkbox__inkbox_place_call", "mcp__inkbox__inkbox_a2a_call",
                          "mcp__inkbox__inkbox_a2a_reply", "mcp__inkbox__inkbox_a2a_ask_caller"})
_OWN_RUNS = frozenset({"mcp__host__mac_shell"})
_OWN_READS = frozenset({"mcp__host__rows_where"})

# Own tools whose class is what will really be enforced on the call, not one guess for the whole tool. A command on the
# owner's Mac carries the level the Mac's kernel holds it to (`reach`, put there by gate/macreach.py, never trusted from
# the run: the same level is what is sent). No level, or the widest, is a hard write.
_OWN_ROWS: Dict[str, Dict[str, Any]] = {
    "mcp__host__mac_shell": {
        "cls": HARD, "kind": "run", "why": "mac_shell can change files anywhere in the owner's home on his Mac",
        "rules": [
            {"id": "opens", "when": {"arg": "action", "in": ["open"]}, "class": WRITE, "kind": "own",
             "why": "opens a file or an app in the background on the owner's Mac; nothing is changed"},
            {"id": "looks_only", "when": {"arg": "reach", "in": ["look"]}, "class": READ, "kind": "",
             "why": "the Mac's kernel lets it change nothing but its own temp folder"},
            {"id": "own_folder", "when": {"arg": "reach", "in": ["folder"]}, "class": WRITE, "kind": "own",
             "why": "the Mac's kernel lets it write only in the folder this task made"},
        ]},
}


def _own_row(tool: str) -> Dict[str, Any]:
    row = _OWN_ROWS[tool]
    return {"tool": tool, "server": toolclass.server_of(tool), "cls": row["cls"], "kind": row["kind"], "send": False,
            "rules": [{**r, "when": dict(r["when"]), "send": False} for r in row["rules"]], "why": row["why"],
            "sure": True, "set_by": toolclass.SEEDED, "set_at": time.time()}


# ---------------------------------------------------------------------------------------------
# the proposal for one tool: its class, and the argument rules that reproduce today's decisions
# ---------------------------------------------------------------------------------------------

def _strictest(guesses: Iterable[Guess]) -> Guess:
    guesses = list(guesses)
    rank = {READ: 0, WRITE: 1, HARD: 2}
    return max(guesses, key=lambda g: rank[g[0]])


def _rule(rid: str, when: Dict[str, Any], g: Guess, why: str = "") -> Dict[str, Any]:
    return {"id": rid, "when": when, "class": g[0], "kind": g[1] if g[0] != READ else "", "why": why or g[2],
            "send": bool(g[4])}


def _content_kind(tool: str) -> str:
    from . import callclass
    short = callclass.short_name(tool)
    if callclass.server_of(tool).startswith("aws") and short in callclass.AWS_SCRIPT_TOOLS:
        return "aws_script"
    if callclass._is_graphql_tool(short, {"query": "query { x }"}):
        return "graphql"
    if callclass._is_sql_tool(short, {"query": "select 1"}):
        return "sql"
    if callclass._is_http_tool(short, {"url": "/x", "method": "GET"}):
        return "http"
    return ""


# Words of a tool's name that say one tool does several things chosen by an argument ("manage_event", a resource
# tool such as "application" with action get or delete). Only these get rules for their action argument.
_DISPATCH_WORDS = {"manage", "action", "actions", "control", "application", "applications", "database", "databases",
                   "service", "services", "deployment", "deployments", "environments", "storages", "tags", "teams",
                   "projects", "server", "servers", "system", "private", "keys", "github", "apps", "cloud", "tokens",
                   "hetzner", "scheduled", "tasks", "env", "vars", "pod", "tabs"}


_NOT_A_READ_ACTION = (r"^(?!(?:get|list|read|search|fetch|find|check|count|describe|show|view|status|logs?|query|"
                      r"inspect|info|overview|history)(?:_|$)).+")


# Only tools that can carry guests get a guests rule (a guess, as everything here).
_EVENT_WORDS = {"event", "events", "calendar", "calendars", "meeting", "meetings", "invite", "invites", "appointment",
                "appointments", "booking", "schedule", "focus", "time"}


def _dispatches(tool: str) -> bool:
    from . import callclass
    toks = callclass.tokens(callclass.short_name(tool))
    return bool(set(toks) & _DISPATCH_WORDS) or not callclass._verb(toks)


def propose(tool: str) -> Dict[str, Any]:
    """The table row today's code implies for one tool: its own class (no arguments), and ordered argument rules
    wherever an argument changed today's answer (an action, the recipients, guests, a branch, a script's content)."""
    from . import callclass
    tool = str(tool or "")
    if tool in _OWN_ROWS:
        return _own_row(tool)
    base = today(tool, {})
    rules: List[Dict[str, Any]] = []
    default = base
    sure = base[3]
    guessed_actions = False
    content = "" if tool in BUILTINS or tool.startswith(("mcp__host__", "mcp__inkbox__")) else _content_kind(tool)
    if content:
        rules.append({"id": f"{content}_reads", "when": {"content": content, "is": READ}, "class": READ, "kind": "",
                      "why": f"the {content.replace('_', ' ')} only reads"})
        rules.append({"id": f"{content}_hard", "when": {"content": content, "is": HARD}, "class": HARD, "kind": "",
                      "why": f"the {content.replace('_', ' ')} makes a hard write"})
        rules.append({"id": f"{content}_writes", "when": {"content": content, "is": WRITE}, "class": WRITE,
                      "kind": "write", "why": f"the {content.replace('_', ' ')} changes something"})
    else:
        # Who it reaches: the owner himself, someone else, or words with nowhere named.
        mine = today(tool, {"to": OWNER_PROBE}, owner_only=lambda r: True)
        others = today(tool, {"to": OTHER_PROBE}, owner_only=lambda r: False)
        words = today(tool, {"text": "hello"}, owner_only=lambda r: False)
        if mine[0] != others[0]:
            rules.append(_rule("to_owner", {"recipients": "owner_only"}, mine))
        reaching = _strictest([others, words])
        if reaching[0] != base[0]:
            rules.append(_rule("carries_words", {"carries": "recipients_or_words"}, reaching))
        quiet = today(tool, {"limit": 5})
        if quiet[0] != base[0] and reaching[0] == base[0]:
            rules.append(_rule("carries_nothing", {"carries": "nothing"}, quiet))
        toks = set(callclass.tokens(callclass.short_name(tool)))
        guests = today(tool, {"attendees": [OTHER_PROBE]}, owner_only=lambda r: False)
        if guests[0] != base[0] and (toks & _EVENT_WORDS or _dispatches(tool)):
            rules.append(_rule("guests", {"guests": "others"}, guests))
        if callclass.short_name(tool) in _PUSH_TOOLS:
            feature = today(tool, {"branch": "feature-x"})
            if feature[0] != base[0]:
                rules.append(_rule("default_branch", {"arg": "branch", "in": list(DEFAULT_BRANCHES)}, base))
                default = feature
        for key in ("mark_as_read", "mark_read", "delete_after_read"):
            marked = today(tool, {key: True})
            if marked[0] != base[0]:
                rules.append(_rule(key, {"arg": key, "present": True}, marked))
        from .callclass import _ENTER
        enter = today(tool, {"key": "Enter"})
        if enter[0] != base[0] and enter[0] == HARD:
            rules.append(_rule("presses_enter", {"arg": "key", "matches": _ENTER.pattern}, enter))
        submits = today(tool, {"submit": True})
        if submits[0] != base[0] and submits[0] == HARD:
            rules.append(_rule("submits", {"arg": "submit", "present": True}, submits))
        removing = today(tool, {"element": "the Delete button", "name": "Delete"})
        if removing[0] != base[0] and removing[0] == HARD and removing[1] == "delete":
            rules.append(_rule("names_a_delete", {"any_arg_matches": r"\b(delete|remove)\b"}, removing))
        signed = today(tool, {"element": "the Submit button", "name": "Submit"})
        if signed[0] != base[0] and signed[0] == HARD:
            from .callclass import _SIGNS
            rules.append(_rule("names_a_send_or_payment", {"any_arg_matches": _SIGNS.pattern}, signed))
        for key in ("action", "operation") if _dispatches(tool) and not tool.startswith(("mcp__host__", "mcp__inkbox__")) \
                else ():
            by_verb = {verb: today(tool, {key: verb}) for verb in PROBE_VERBS}
            if all(g[0] == base[0] for g in by_verb.values()):
                continue
            strict = _strictest(by_verb.values())
            guessed_actions = True
            if (base[0], base[1], base[4]) != (strict[0], strict[1], strict[4]):
                rules.append(_rule(f"no_{key}", {"arg": key, "in": [""]}, base))
            for cls in (READ, WRITE, HARD):
                vals = [v for v, g in by_verb.items() if g[0] == cls]
                if vals and cls != strict[0]:
                    first = next(g for g in by_verb.values() if g[0] == cls)
                    rules.append(_rule(f"{key}_{CLASS_ID[cls]}", {"arg": key, "in": vals}, first))
            default = strict
            break
        if base[0] == READ and not _dispatches(tool) and not tool.startswith(("mcp__host__", "mcp__inkbox__")):
            # A read called with an action that is not a read (an argument it should not take): today's code did not
            # call that a read, so neither does the table. A guard only: the tool itself still never changes anything.
            odd = _strictest(today(tool, {"action": v}) for v in ("delete", "send", "update"))
            if odd[0] != READ:
                rules.append({**_rule("action_not_a_read", {"arg": "action", "matches": _NOT_A_READ_ACTION}, odd),
                              "guard": True})
    judged = not (content or tool in BUILTINS or tool.startswith(("mcp__host__", "mcp__inkbox__")))
    disputed = _disputed(tool) if judged else ""
    hook = hook_today(tool) if judged else default
    if disputed or (hook[0] == READ) != (default[0] == READ):
        # Today's deciders disagree, or the probes would move a read across the line: the seeded class is what the
        # live permission hook decides today, so seeding changes nothing about what stops for his yes. The row is not
        # sure, with the reason kept.
        why = (f"today's deciders disagree ({disputed}); seeded as the permission hook decides today" if disputed
               else "seeded as the permission hook decides today; its arguments' rules were guessed")
        sure = False
        if hook[0] == READ and default[0] != READ:
            rules = [r for r in rules if not str(r.get("id", "")).startswith("no_")]
            if guessed_actions:
                # Its action rules stay; an action they do not name is not a read (a guard, as for any read).
                rules.append({**_rule("action_not_a_read", {"arg": "action", "matches": _NOT_A_READ_ACTION},
                                      _strictest(today(tool, {"action": v}) for v in ("delete", "send", "update"))),
                              "guard": True})
            default = (READ, "", why, False, False)
            guessed_actions = False
        elif hook[0] != READ and default[0] == READ:
            rules = [r for r in rules if not (str(r.get("id", "")).startswith("no_") and r.get("class") == READ)]
            default = (hook[0], hook[1], why, False, hook[4])
        else:
            default = (default[0], default[1], why, False, default[4])
    if default[0] == READ and not content and not guessed_actions:
        # A read whose arguments today's code was wary of (marking mail read, guests on an event, a named Submit):
        # those calls keep today's class, but the tool itself is a read (toolclass.can_change).
        rules = [{**r, "guard": True} if r.get("class") != READ else r for r in rules]
    return {"tool": tool, "server": toolclass.server_of(tool), "cls": default[0],
            "kind": default[1] if default[0] != READ else "", "send": bool(default[4]), "rules": rules,
            "why": default[2],
            # Sure: today's code had positive evidence. A write it could only call "changes something" (a record in
            # another system, a shared sheet, a filter) may be a hard write by the definitions: listed for him, and in
            # suggested work it is still requested on the card, as today, until he sets its class himself.
            "sure": bool(sure) and not guessed_actions and not (default[0] == WRITE and default[1] != "own"),
            "set_by": toolclass.SEEDED, "set_at": time.time()}


CLASS_ID = {READ: "read", WRITE: "write", HARD: "hard"}


def hook_today(tool: str) -> Guess:
    """What the live permission hook decides today for a call of this tool with no arguments: the class code with the
    server's recorded mark (callclass.guess), where a browser step that only goes to a page or reads it is a read
    (permhook.unmarked_read and prepare.is_read on the live branch). A hold that comes only from the server's mark is a
    write of kind "marked": the mark holds it in other people's and background work, and his own runs and reads his
    roles cover run it, exactly as today (permhook.decide_step)."""
    from . import callclass
    from .jevagent import guess_outbound_message
    if callclass.guess_browser_read_step(tool, {}):
        return READ, "browser", f"{callclass.short_name(tool)} only opens or reads a page", True, False
    if tool in _DOWNLOAD_READS:
        return READ, "download", f"{callclass.short_name(tool)} fetches inputs into its own download folder", True, False
    v = callclass.guess(tool, {}, read_scope_tools=callclass.registry_read_tools())
    cls, kind, why, sure = _cc_map(v)
    if cls == HARD and kind == "marked":
        return WRITE, "marked", why, False, False
    return cls, kind, why, sure, cls == HARD and kind == "reach" and guess_outbound_message(tool, {})


def _disputed(tool: str) -> str:
    """The line naming the deciders that disagree on whether the tool reads ("" when none do)."""
    said = todays_answers(tool)
    reads = {k for k, v in said.items() if v == "read"}
    quiet = {"browser read list", "registry read scope", "connection read scope split"}
    strong_not = {k for k, v in said.items() if v in ("not a read", "write", "hard write")} - quiet
    if reads and strong_not:
        return f"{', '.join(sorted(reads))} say read; {', '.join(sorted(strong_not))} say not"
    return ""


# ---------------------------------------------------------------------------------------------
# where today's deciders disagree
# ---------------------------------------------------------------------------------------------

def guess_prepare_read(tool: str, args: dict) -> bool:
    """The prepared run's read test of before (prepare.is_read), kept to report where it disagreed."""
    from .feeds import READ_TOOLS
    from .jevagent import guess_destructive, guess_outbound_message
    from .scopes import SCOPES
    from .wording import truly_read_only
    from . import callclass, prepare
    short = tool.rsplit("__", 1)[-1].lower()
    if short in ("start_agent", "start_work"):
        return False
    verdict = callclass.guess(tool, args or {}, read_scope_tools=callclass.registry_read_tools())
    if verdict.held:
        return False
    if verdict.read or callclass.guess_browser_read_step(tool, args or {}):
        return True             # a browser page read is a read (the live branch, since pull request 131)
    if guess_destructive(tool, args) or guess_outbound_message(tool, args):
        return False
    action = str(args.get("action") or args.get("operation") or "").lower()
    if action and not prepare._READ.match(action):
        return False
    if any(args.get(k) for k in ("mark_as_read", "mark_read", "delete_after_read")):
        return False
    if tool in ("mcp__brightspace__bs_download_assignment_files", "mcp__brightspace__bs_my_submissions"):
        return True
    if prepare._CHANGE.search(short):
        return False
    if tool in READ_TOOLS or tool == "WebSearch" or short == "query_freebusy":
        return True
    if prepare._READ.match(short) or prepare._READ.match(callclass.strip_server_word(short, callclass.server_of(tool))):
        return True
    return any(truly_read_only(scope) and scope not in ("web", "image_make", "browser_read")
               and tool in spec.get("tools", []) for scope, spec in SCOPES.items())


def todays_answers(tool: str) -> Dict[str, str]:
    """What each of today's deciders said about the tool with no arguments: "read", "write" or "hard write" where it
    tells those apart, "read" or "not a read" where it only tells reads, "hard write" or "not one" where it only
    tells holds."""
    from . import callclass, connections, hosttools
    from .jevagent import guess_destructive, guess_outbound_message, guess_write_tool
    out: Dict[str, str] = {}
    if tool in BUILTINS:
        return {"built in": "read"}
    marked = hook_today(tool)[0] if not hosttools.own_tool(tool) else READ
    marked = HARD if marked == WRITE and hook_today(tool)[1] == "marked" else marked
    unmarked = _cc_map(callclass.guess(tool, {}, read_scope_tools=callclass.registry_read_tools(),
                                       hints=_unmarked_hints(tool)))[0]
    word = {READ: "read", WRITE: "write", HARD: "hard write"}
    if hosttools.own_tool(tool):
        out["its own declaration"] = word[_own_today(tool, {}, None)[0]]
    else:
        out["permission hook"] = word[marked]
        if marked != unmarked:
            out["permission hook without the server's mark"] = word[unmarked]
        out["browser read list"] = "read" if callclass.guess_browser_read_step(tool, {}) else "not a read"
        server = toolclass.server_of(tool)
        out["connection read scope split"] = "read" if connections.is_read_name(callclass.short_name(tool), server) \
            else "not a read"
        out["registry read scope"] = "read" if tool in callclass.registry_read_tools() else "not a read"
    out["prepared run read test"] = "read" if guess_prepare_read(tool, {}) else "not a read"
    out["Jev engine write test"] = "not a read" if guess_write_tool(tool) else "read"
    out["confirm-first test"] = "hard write" if guess_destructive(tool, {}) else "not one"
    out["send test"] = "hard write" if guess_outbound_message(tool, {"to": OTHER_PROBE, "text": "hello"}) else "not one"
    out["replay read list"] = "read" if not guess_write_tool(tool) and not guess_outbound_message(tool, {}) \
        else "not a read"
    return out


def disagreements(tool: str, proposed: Optional[Dict[str, Any]] = None) -> List[str]:
    """Plain lines naming each pair of today's deciders that disagree on the tool, and what was proposed."""
    said = todays_answers(tool)
    reads = {k for k, v in said.items() if v == "read"}
    not_reads = {k for k, v in said.items() if v in ("not a read", "write", "hard write")}
    lines: List[str] = []
    # The browser read list and the registry read scope only ever add reads; their silence is not a "not a read".
    quiet = {"browser read list", "registry read scope", "connection read scope split"}
    strong_not = not_reads - quiet
    if reads and strong_not:
        lines.append(f"{', '.join(sorted(reads))} say read; {', '.join(sorted(strong_not))} say not")
    holds = {k for k, v in said.items() if v == "hard write"}
    if holds and proposed is not None and proposed.get("cls") != HARD and not proposed.get("rules"):
        lines.append(f"{', '.join(sorted(holds))} hold it; proposed {toolclass.CLASS_WORDS[proposed['cls']]}")
    if said.get("permission hook") and said.get("permission hook without the server's mark") and \
            said["permission hook"] != said["permission hook without the server's mark"]:
        lines.append("its server marks it destructive; proposed "
                     f"{toolclass.CLASS_WORDS[(proposed or propose(tool))['cls']]} (the mark still holds it for "
                     "other people's and background work)")
    return lines


# ---------------------------------------------------------------------------------------------
# seeding
# ---------------------------------------------------------------------------------------------

def seed(store: Any, *, tools: Optional[List[str]] = None, dry_run: bool = False,
         by: str = toolclass.SEEDED) -> Dict[str, Any]:
    """Write the proposed row for every tool the owner has not set himself. Returns the report: how many rows were
    written, kept (his own) and unchanged, every tool not sure of, and every disagreement."""
    names = list(tools if tools is not None else instance_tools())
    have = {r["tool"]: r for r in store.tool_classes()}
    report: Dict[str, Any] = {"tools": len(names), "written": 0, "kept": [], "unchanged": 0, "unsure": [],
                              "disagreements": [], "classes": {READ: 0, WRITE: 0, HARD: 0}, "dry_run": dry_run}
    for name in names:
        row = propose(name)
        old = have.get(name)
        report["classes"][row["cls"]] += 1
        lines = disagreements(name, row)
        if lines:
            report["disagreements"].append({"tool": name, "proposed": row["cls"], "lines": lines})
        if not row["sure"]:
            report["unsure"].append({"tool": name, "proposed": row["cls"], "why": row["why"],
                                     "rules": [r["id"] for r in row["rules"]]})
        if old is not None and old.get("set_by") != toolclass.SEEDED:
            report["kept"].append(name)
            continue
        if old is not None and old.get("cls") == row["cls"] and old.get("rules") == row["rules"] and \
                old.get("kind") == row["kind"]:
            report["unchanged"] += 1
            continue
        if not dry_run:
            store.upsert_tool_class({**row, "set_by": by})
            # The fill is recorded on the row itself (set_by, set_at), never in the change list: that list is for
            # changes someone made.
        report["written"] += 1
    if not dry_run:
        report["always_rules"] = migrate_always_rules(store, by=by)
        toolclass.invalidate()
        import logging
        logging.getLogger(__name__).info("[toolclass] seed: %s rows written or changed, %s unchanged, %s kept as set by the "
                                         "owner", report["written"], report["unchanged"], len(report["kept"]))
    return report


def migrate_always_rules(store: Any, *, by: str = toolclass.SEEDED) -> Dict[str, Any]:
    """His "Always allow" taps of before (gate/alwaysrules.py), folded into the one model: a rule for a tool's step
    becomes that tool's override (allow for a write, always allow for a hard write that may be), a rule for a read is
    dropped (a read is always allowed). Rules for sends to exact people stay where they are, as the narrower
    recipient rules the cards keep (alwaysrules.covering_send)."""
    from . import alwaysrules
    moved, dropped, kept = [], [], []
    rows = alwaysrules._load(store)
    left = []
    for r in rows:
        kind = r.get("kind")
        tool = str(r.get("tool") or "")
        if kind == alwaysrules.SEND:
            kept.append(tool)
            left.append(r)
            continue
        if kind == alwaysrules.READ:
            dropped.append(tool)
            continue
        c = toolclass.class_of(tool, {}, store=store)
        value = toolclass.ALLOW if c.write else toolclass.ALWAYS if c.hard and not toolclass.never_always(tool, c) \
            else None
        if value is None:
            dropped.append(tool)
            continue
        try:
            toolclass.set_override(tool, value, by=f"{by} (from an always rule)", store=store, record=False)
            moved.append(tool)
        except ValueError:
            dropped.append(tool)
    if len(left) != len(rows):
        alwaysrules._save(store, left)
    return {"moved": moved, "dropped": dropped, "kept_recipient_rules": len(kept)}


# ---------------------------------------------------------------------------------------------
# the first start: an empty table is seeded by itself
# ---------------------------------------------------------------------------------------------

SEEDING_CLAIM = "GATE_TOOL_TABLE_SEEDING"
SEEDING_STALE_S = 600.0         # a claim older than this, on a table still empty, was left by a start that died


def seed_if_empty(store: Any, *, where: str = "start") -> Optional[Dict[str, Any]]:
    """Fill the tool table with `seed` when it has no rows at all, so a first start (a new instance, the replay's
    restored copy) never treats every read as an unclassified hard write. A table with any row is never touched:
    his settings and earlier seeds stay. A tool added later stays unclassified until `tools seed` or he sets it,
    except the assistant's own tools, which get their row at the next start (seed_own_missing).
    Only one process seeds one database (a claim in its settings); a start whose registry cannot be read seeds
    nothing and says so. Never raises. Returns the seed's report, or None when nothing was written."""
    import logging
    log = logging.getLogger(__name__)
    if store is None or toolclass._seeded_stand_in is not None:
        return None             # no database, or the suite answers missing rows itself (tests/conftest.py)
    try:
        if store.tool_classes():
            return None
        tools = _registry_tools()
        if not tools:
            log.warning("[toolclass] %s: the tool table is empty and the registry could not be read; nothing seeded "
                        "(every tool is an unclassified hard write until `inkbox-claude tools seed` runs)", where)
            return None
        import uuid
        mine = f"{uuid.uuid4().hex}:{where}"
        if not store.claim_setting(SEEDING_CLAIM, mine, stale_after=SEEDING_STALE_S):
            log.info("[toolclass] %s: another start is seeding this tool table", where)
            return None
        try:
            if store.tool_classes():
                return None     # seeded between the first look and the claim
            rep = seed(store, tools=tools, by=toolclass.SEEDED)
        finally:
            try:
                store.clear_setting(SEEDING_CLAIM)
            except Exception:  # noqa: BLE001 - a claim left behind goes stale on its own
                pass
        c = rep["classes"]
        log.info("[toolclass] %s: the tool table was empty: seeded %s tools (%s read, %s write, %s hard write); "
                 "%s not sure, %s where today's deciders disagreed (inkbox-claude tools seed --dry-run lists them)",
                 where, rep["written"], c[READ], c[WRITE], c[HARD], len(rep["unsure"]), len(rep["disagreements"]))
        return rep
    except Exception as exc:  # noqa: BLE001 - a start never fails on this
        log.warning("[toolclass] %s: could not seed the empty tool table: %s", where, type(exc).__name__)
        return None


def seed_own_missing(store: Any, *, where: str = "start") -> List[str]:
    """Give each of the assistant's own tools that has no row the row `seed` would write for it, at every start.

    The owner, 2026-12-29, shown a card asking his yes to read a task and another to note what a run had done: "any
    read should always be allowed for me", "this shouldn't ask for permission". Both tools had shipped the night
    before with their class declared beside them (hosttools.OWN_READ_ONLY_TOOLS, OWN_BOOKKEEPING_TOOLS), and the suite
    read that declaration (its stand-in for a seeded table); the live table had no row for either, and a tool with no
    row is a hard write. A start is what ships a new own tool, so a start writes its row.

    Only the assistant's own tools (own_tools), only where there is no row at all, and only a row the declaration
    makes sure: an own tool whose class would be a guess stays unclassified and is named in the log. Rows that exist,
    his own or seeded, are never touched, and an empty table is left to seed_if_empty. Never raises. Returns the tools
    written."""
    import logging
    log = logging.getLogger(__name__)
    if store is None or toolclass._seeded_stand_in is not None:
        return []               # no database, or the suite answers missing rows itself (tests/conftest.py)
    try:
        have = {str(r["tool"]) for r in store.tool_classes()}
        if not have:
            return []           # an empty table is seed_if_empty's, whole or not at all
        written: List[str] = []
        unsure: List[str] = []
        for name in own_tools():
            if name in have:
                continue
            row = propose(name)
            if not row.get("sure"):
                unsure.append(name)
                continue
            store.upsert_tool_class({**row, "set_by": toolclass.SEEDED})
            written.append(name)
        if written:
            toolclass.invalidate()
            log.info("[toolclass] %s: %s of its own tools had no row and got the one declared with them: %s", where,
                     len(written), ", ".join(f"{toolclass.short_of(t)} ({toolclass.CLASS_WORDS[propose(t)['cls']]})"
                                             for t in written))
        if unsure:
            log.warning("[toolclass] %s: %s of its own tools have no row and no declared class, so each is a hard write "
                        "until it is classified: %s", where, len(unsure),
                        ", ".join(toolclass.short_of(t) for t in unsure))
        return written
    except Exception as exc:  # noqa: BLE001 - a start never fails on this
        log.warning("[toolclass] %s: could not give its own tools their rows: %s", where, type(exc).__name__)
        return []


def seed_at_start(store: Any, *, where: str = "start") -> Optional[Dict[str, Any]]:
    """What every start does to the tool table before anything is decided: an empty table is seeded whole, and in a
    table with rows each of the assistant's own tools still without one gets it. Returns seed_if_empty's report."""
    rep = seed_if_empty(store, where=where)
    seed_own_missing(store, where=where)
    return rep


def _registry_tools() -> List[str]:
    """Every tool the instance has, or [] when its registry of scopes cannot be read."""
    try:
        from . import scopes
        if not scopes.SCOPES:
            return []
    except Exception:  # noqa: BLE001
        return []
    try:
        return instance_tools()
    except Exception:  # noqa: BLE001
        return []


# ---------------------------------------------------------------------------------------------
# the suite's stand-in for a seeded table (tests/conftest.py)
# ---------------------------------------------------------------------------------------------

@functools.lru_cache(maxsize=8192)
def _cached(tool: str, key: str) -> str:
    return json.dumps(propose(tool))


def stand_in(tool: str) -> Optional[Dict[str, Any]]:
    """The row `inkbox-claude tools seed` writes for this tool, for a suite with no table of its own."""
    from . import callclass, feeds, hosttools
    key = json.dumps([callclass.tool_hints(tool), tool in callclass.registry_read_tools(),
                      tool in getattr(feeds, "READ_TOOLS", ()), tool in hosttools.OWN_READ_ONLY_TOOLS,
                      tool in hosttools.OWN_SEND_TOOLS, tool in hosttools.OWN_BOOKKEEPING_TOOLS], sort_keys=True)
    return json.loads(_cached(tool, key))


# ---------------------------------------------------------------------------------------------
# the command line
# ---------------------------------------------------------------------------------------------

def _open_store(path: str = "") -> Any:
    from .store import Store
    if not path:
        from ..config import read_config
        path = read_config().gate_db_path
    return Store(path)


def text_report(rep: Dict[str, Any]) -> str:
    c = rep["classes"]
    lines = [f"{rep['tools']} tools: {c[READ]} read, {c[WRITE]} write, {c[HARD]} hard write",
             f"{'would write' if rep['dry_run'] else 'written'}: {rep['written']}, unchanged: {rep['unchanged']}, "
             f"kept as set by the owner: {len(rep['kept'])}"]
    if rep.get("always_rules"):
        a = rep["always_rules"]
        lines.append(f"always rules: {len(a['moved'])} became overrides, {len(a['dropped'])} dropped, "
                     f"{a['kept_recipient_rules']} recipient rules kept")
    lines.append("")
    lines.append(f"not sure ({len(rep['unsure'])}):")
    for u in rep["unsure"]:
        rules = f" [rules: {', '.join(u['rules'])}]" if u["rules"] else ""
        lines.append(f"  {u['tool']}: {toolclass.CLASS_WORDS[u['proposed']]}{rules}")
    lines.append("")
    lines.append(f"deciders disagree ({len(rep['disagreements'])}):")
    for d in rep["disagreements"]:
        lines.append(f"  {d['tool']}: proposed {toolclass.CLASS_WORDS[d['proposed']]}")
        lines += [f"    {line}" for line in d["lines"]]
    return "\n".join(lines)


def cli(args: Any) -> int:
    """inkbox-claude tools seed [--dry-run] [--json] [--db PATH] | tools list [--unclassified] [--json]."""
    store = _open_store(getattr(args, "db", "") or "")
    toolclass.bind(store)
    if args.tools_command == "seed":
        rep = seed(store, dry_run=bool(getattr(args, "dry_run", False)))
        print(json.dumps(rep, indent=1, sort_keys=True) if getattr(args, "json", False) else text_report(rep))
        return 0
    rows = toolclass.listing(store=store)
    if getattr(args, "unclassified", False):
        rows = [r for r in rows if r["unclassified"]]
    if getattr(args, "json", False):
        print(json.dumps(rows, indent=1, sort_keys=True))
        return 0
    for r in rows:
        mark = "UNCLASSIFIED " if r["unclassified"] else ""
        print(f"{mark}{toolclass.CLASS_WORDS[r['class']]:10} {r['permission']:12} {r['tool']}")
    return 0
