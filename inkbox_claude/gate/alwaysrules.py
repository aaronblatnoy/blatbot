"""Steps the owner said to always allow, so he is not asked about them again.

Three kinds of rule, each made only by his tap on "Always allow" on a card (or kept from an
earlier tap), listed and removed on the console's Permissions page and from chat:

- a step: one tool and one kind of call (callclass.Verdict.kind for a STEP: "own" or "write");
- a read: one tool whose call only looks something up ("read"), so a read the classifier could
  not prove is a read never asks twice for that tool;
- a send (the owner's rule, 2026-12-12: some writes, such as sends to certain people, can be always
  allowed): this kind of message (an email from this mail connection, a text, a Telegram
  or WhatsApp message) to exactly this target. For an email the target is the full set of people
  it goes to (to, cc, bcc), compared by address: a later email is covered only when it goes to
  that set or a subset of it and to no one else. For a chat it is that one chat. A rule for one
  person never covers a group that holds them, and the reverse. A send under a rule is never
  silent: he gets the whole message as its card shows it, marked as sent under the rule, with one
  button that removes the rule (manager._send_under_rule).

A fourth, since 2026-12-29 (the owner, shown cards for two tools the table had no row for: "all these things should
generally have always allow"): a tool the table does not hold. Its card carries the button, and his tap makes the
tool's override in the table always allow, so it never asks him twice. Not when its name or its action says it
sends, merges, deploys, deletes, pays, shares or changes access (_NEVER_UNCLASSIFIED): those stay asked each time.
The same test is made again on every later call (unclassified_asked_every_time, through toolclass.never_always),
so the tap never covers a call of that tool whose own action says delete or send.

A rule never covers anything else that is always held, whatever is tapped, said or stored:
merging or deploying, opening a pull request, starting a code change or an agent, deletes,
granting or requesting access, spending, account settings (the owner: "for prs and merges no it
shouldn't ever be always allow"). `add` refuses those, `offer` never puts the button on their
cards, and `covers` / `covering_send` return nothing for them even for a rule row written by hand.

Rules apply to work the owner started and to work the assistant started on its own; a request
from anyone else gets nothing from them. A rule says who may be written to, never what may be
said: every content guard and the prepared-write check stay in front of it.

A rule for one tool's step IS that tool's permission override in the tool table (gate/toolclass.py): tapping
Always allow sets it (allow for a write), the Permissions page and chat list and remove it, and the permission hook
reads it from there; there is no second store for it. A rule for a read is never needed: a read is always allowed.
Rules for sends to exact people stay here, one JSON list in the settings table, so both bots keep their own: they
are narrower than any per-tool override (one target, one channel) and the cards keep their own button for them.
"""

from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401

import json
import re
import time
from email.utils import parseaddr
from typing import Any, Dict, List, Optional

from . import callclass

KEY = "GATE_ALWAYS_RULES"
SEND = "send"
READ = "read"
STEP_KINDS = ("own", "write")

# The kinds of message a send rule may name (askcard.describe), and how a rule's name says them.
SEND_KINDS = {"email": "emails", "text": "texts", "Telegram": "messages", "WhatsApp": "WhatsApp messages",
              "message": "messages"}
# Words in a tool's name that put it in a class a rule may never cover, even when it also sends.
_NEVER = (callclass._RELEASE | callclass._DELETE | callclass._ACCESS | callclass._ACCOUNT | callclass._SPEND |
          {"merge", "deploy", "pull", "pr", "agent", "agents", "code", "campaign", "campaigns", "sequence",
           "bulk", "broadcast", "publish", "post", "posts", "discussion", "submit", "assignment", "all"})
# Words in `to` that point at a person only through the request they are said in.
_RELATIVE = {"requester", "owner", f"{_OWNER_FIRST.lower()}", "me", "you", "them", "the person who asked", "sender"}
TAP_PREFIX = "always:off:"


def _load(store: Any) -> List[Dict[str, Any]]:
    try:
        raw = (store.settings() or {}).get(KEY) or "[]"
        rows = json.loads(raw)
    except Exception:
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("tool") and r.get("kind")]


def _save(store: Any, rows: List[Dict[str, Any]]) -> None:
    store.set_setting(KEY, json.dumps(rows))
    try:
        from . import settings
        settings.invalidate()
    except Exception:
        pass


def label(tool: str, kind: str) -> str:
    """A tool rule in plain words: the system and the tool, and which kind of call."""
    server = callclass.server_of(tool) or "built in"
    short = callclass.short_name(tool).replace("_", " ").replace("-", " ")
    what = {"own": "changes in your own space", READ: "reads", "hard": "hard writes"}.get(kind, "changes")
    return f"{server.replace('-', ' ').title()} {short}: {what}"


def _and(names: List[str]) -> str:
    names = [n for n in names if n]
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def row_label(r: Dict[str, Any]) -> str:
    """Any rule's name in plain words: "emails to Dana Lee", "Vercel list deployments: reads"."""
    if r.get("kind") == SEND:
        noun = SEND_KINDS.get(str(r.get("channel") or ""), "messages")
        return f"{noun} to {_and([str(n) for n in r.get('names') or []]) or 'them'}"
    return label(str(r["tool"]), str(r["kind"]))


def _public(r: Dict[str, Any]) -> Dict[str, Any]:
    """A rule as it is shown anywhere: its name, never the addresses or chat ids it compares."""
    row = {k: v for k, v in r.items() if k not in ("target", "via")}
    row["label"] = row_label(r)
    return row


OVERRIDE_ID = "tool:"


def _override_rules(store: Any) -> List[Dict[str, Any]]:
    """The tool table's per-tool overrides that let a call run without a card, as rules."""
    from . import toolclass
    try:
        rows = toolclass.stored_overrides(store)
    except Exception:  # noqa: BLE001
        return []
    out = []
    for o in rows:
        if o.get("permission") not in (toolclass.ALLOW, toolclass.ALWAYS):
            continue
        tool = str(o["tool"])
        out.append({"id": OVERRIDE_ID + tool + (f"#{o['rule']}" if o.get("rule") else ""), "tool": tool,
                    "kind": "write" if o.get("permission") == toolclass.ALLOW else "hard", "at": o.get("set_at"),
                    "by": o.get("set_by"), "what": "step", "rule": o.get("rule") or "",
                    "label": label(tool, "write" if o.get("permission") == toolclass.ALLOW else "hard")})
    return out


def rules(store: Any) -> List[Dict[str, Any]]:
    """Every rule with its name; a send rule also says what kind of message and to whom, by name. A tool's rule is
    its override in the tool table."""
    out = _override_rules(store)
    for r in _load(store):
        row = _public(r)
        row["what"] = SEND if r.get("kind") == SEND else READ if r.get("kind") == READ else "step"
        if r.get("kind") == SEND:
            row["message"] = str(r.get("channel") or "")
            row["to"] = [str(n) for n in r.get("names") or []]
        out.append(row)
    return out


# ---------------------------------------------------------------------------------------------
# sends: who a held message goes to
# ---------------------------------------------------------------------------------------------

def _norm(value: Any, *, phone: bool = False) -> str:
    """One recipient as compared: an address in lower case; for a text or WhatsApp a phone number's
    digits; anything else (a chat) exactly as written, so a person's chat never equals a group's."""
    text = str(value or "").strip()
    name, addr = parseaddr(text)
    if "@" in addr and "." in addr.split("@")[-1]:
        return addr.strip().casefold()
    digits = re.sub(r"\D", "", text)
    if phone and re.fullmatch(r"\+?[\d\s().-]{7,}", text) and len(digits) >= 7:
        return "tel:" + (digits[-10:] if len(digits) >= 10 else digits)
    return text.casefold()


def _excluded(tool: str, args: Dict[str, Any]) -> bool:
    """A call no send rule may ever cover: one in any held class besides a plain message to people."""
    from .jevagent import is_destructive, is_outbound_message
    from . import codework, schoolwork, workactions
    if not tool or tool in (codework.MERGE_TOOL, codework.CHANGE_TOOL, workactions.START_AGENT,
                            workactions.START_WORK, schoolwork.SUBMIT_TOOL, "mcp__host__request_access"):
        return True
    if callclass.is_email_send(tool, args):
        return True                     # an email goes only on his press of Send on its card (gate/sendpress.py)
    short = callclass.short_name(tool)
    server = callclass.server_of(tool)
    toks = set(callclass.tokens(short))
    if server == callclass.LMS_SERVER or server in ("playwright", "browser-use") or "browser" in toks:
        return True
    if short in callclass.AWS_SCRIPT_TOOLS or callclass._is_sql_tool(short, args) or \
            callclass._is_graphql_tool(short, args) or callclass._is_http_tool(short, args):
        return True
    if toks & _NEVER or is_destructive(tool, args) or not is_outbound_message(tool, args):
        return True
    if any(args.get(k) for k in ("action", "operation", "method")):
        return True                     # a resource tool: what it does is chosen by an argument
    v = callclass.classify(tool, args)
    return not (v.held and v.kind == "reach")


def send_target(tool: str, args: Optional[Dict[str, Any]], req: Any = None,
                manager: Any = None) -> Optional[Dict[str, Any]]:
    """{"channel", "via", "target", "names"} for a held message a rule could name, or None.

    None for anything in a class a rule never covers, a draft, a reply-all whose recipients the
    mail tool fills in from the thread (no explicit recipients on the call), a recipient that is
    only a name, and a message addressed by a word that means someone only inside its request."""
    from .jevagent import recipients_of
    from . import askcard, outcomes
    args = dict(args or {})
    if _excluded(tool, args):
        return None
    try:
        d = askcard.describe(req, tool, args, manager=manager)
    except Exception:
        return None
    channel = str((d or {}).get("kind") or "")
    if channel not in SEND_KINDS or (d or {}).get("draft") or channel == "email":
        return None                     # no rule ever covers an email: each one is his press of Send on its card
    store = getattr(manager, "store", None) if manager is not None else None
    via = callclass.server_of(tool) or tool
    if tool == outcomes.SEND_TOOL:
        if str(args.get("to") or "").strip().lower() in _RELATIVE:
            return None
        via = f"{tool}:{str(args.get('surface') or '').lower()}"
    if channel == "email":
        short = callclass.short_name(tool)
        if args.get("reply_all") or args.get("replyAll") or "reply_all" in short or "replyall" in short:
            return None
        pairs = []
        for key in ("to", "recipients", "to_email", "cc", "bcc"):
            pairs += askcard._addresses(args.get(key))
        if not pairs or any("@" not in a for _n, a in pairs):
            return None
        target = sorted({_norm(a) for _n, a in pairs})
        if any(_norm(r) not in target for r in recipients_of(args)):
            return None                 # someone the call reaches through another field
        known: Dict[str, str] = {}      # address -> name, from the email being answered
        p = ((getattr(req, "status", None) or {}) if req is not None else {}).get("prepare") or {}
        for raw in (str((p.get("item") or {}).get("detail") or "").split("\n", 1)[0],
                    askcard._unmark((p.get("email") or {}).get("from") or "")):
            kn, ka = parseaddr(str(raw or ""))
            if kn and "@" not in kn and "@" in ka:
                known[ka.casefold()] = kn.strip()
        names: List[str] = []
        for name, addr in pairs:
            shown = name if name and "@" not in name else known.get(addr.casefold(), "")
            if not shown and store is not None and hasattr(store, "name_for_email"):
                try:
                    shown = store.name_for_email(addr) or ""
                except Exception:
                    shown = ""
            shown = shown or addr
            if shown not in names:
                names.append(shown)
        return {"channel": channel, "via": via, "target": target, "names": names}
    recips = recipients_of(args)
    if not recips:
        return None
    if any(str(r).strip().lower() in _RELATIVE for r in recips):
        return None
    phone = channel in ("text", "WhatsApp")
    target = sorted({_norm(r, phone=phone) for r in recips})
    who = str((d or {}).get("who") or "").strip()
    if (not who or who == "a Telegram chat") and len(recips) == 1 and store is not None \
            and hasattr(store, "group_title"):
        for key in (str(recips[0]), f"tg:{recips[0]}"):
            try:
                title = store.group_title(key)
            except Exception:
                title = ""
            if title:
                who = title
                break
    names = []
    if store is not None and hasattr(store, "name_for_phone") and channel in ("text", "WhatsApp"):
        for r in recips:
            try:
                names.append(store.name_for_phone(str(r)) or "")
            except Exception:
                names.append("")
        names = names if all(names) else []
    names = names or [who or "this chat"]
    return {"channel": channel, "via": via, "target": target, "names": names}


def _send_covers(rule: Dict[str, Any], t: Dict[str, Any]) -> bool:
    if rule.get("kind") != SEND or rule.get("channel") != t["channel"] or rule.get("via") != t["via"]:
        return False
    have = set(str(x) for x in rule.get("target") or [])
    want = set(t["target"])
    if not want or not have:
        return False
    if t["channel"] == "email":
        return want <= have            # that set or a subset of it, and no one else
    return want == have                # that one chat, never a group that holds them or the reverse


def covering_send(store: Any, tool: str, args: Optional[Dict[str, Any]], req: Any = None,
                  manager: Any = None) -> Optional[Dict[str, Any]]:
    """The send rule that lets this held message go without a card, with its name, or None."""
    if store is None:
        return None
    t = send_target(tool, args, req, manager)
    if t is None:
        return None
    for r in _load(store):
        if _send_covers(r, t):
            return {**r, "label": row_label(r)}
    return None


# ---------------------------------------------------------------------------------------------
# the button, the rule, the check
# ---------------------------------------------------------------------------------------------

# A step a tool rule never covers though the classifier lets it be a step: opening a pull request
# (the owner's rule: never an always-allow for pull requests and merges), anything named for a merge,
# a deploy or an agent.
_NEVER_STEP = {"pull", "pr", "prs", "merge", "deploy", "redeploy", "release", "promote", "rollback",
               "agent", "agents"}


def _never_step(tool: str, args: Dict[str, Any]) -> bool:
    from .jevagent import is_destructive
    toks = set(callclass.tokens(callclass.short_name(tool)))
    action = callclass.tokens(str((args or {}).get("action") or (args or {}).get("operation") or ""))
    return bool((toks | set(action)) & _NEVER_STEP) or is_destructive(tool, args or {})


# Words in the name or the action of a tool the table does not hold that keep Always allow off its card: with no row
# there is nothing else to say what it does, so anything that may reach a person, release, remove, pay or change
# access is asked every time until it is classified.
_NEVER_UNCLASSIFIED = (_NEVER | _NEVER_STEP | {
    "send", "sends", "reply", "forward", "message", "messages", "email", "emails", "mail", "sms", "dm", "dms", "text",
    "texts", "notify", "invite", "invites", "share", "shares", "pay", "pays", "payment", "charge", "transfer", "wire",
    "delete", "deletes", "remove", "removes", "destroy", "drop", "purge", "wipe", "revoke", "grant", "restart", "stop",
    "kill", "run", "exec", "execute", "shell", "replace", "replaces", "empty", "archive", "close", "disable"})


def unclassified_asked_every_time(tool: str, args: Optional[Dict[str, Any]] = None) -> bool:
    """Whether this call of a tool the table does not hold is asked every time, whatever was tapped, said or stored.

    The one test for both ends: the card (offer, add) and the use (toolclass.never_always, read by permission_of for
    every call). So an always allow tapped on one call of a tool never lets through a later call of it whose action
    says delete or send: that call asks again."""
    from . import hosttools, toolclass
    if not tool:
        return True
    if (tool in toolclass.NEVER_ALWAYS_TOOLS or tool == hosttools.MAC_SHELL_TOOL
            or tool in hosttools.OWN_CHANGES_ALWAYS_HELD or tool in hosttools.OWN_GOAL_CHANGES
            or tool in hosttools.OWN_CHANGES_ASKED_WITH_SENDS or tool in hosttools.OWN_SEND_TOOLS):
        return True
    args = args or {}
    if callclass.is_email_send(tool, args):
        return True
    toks = set(callclass.tokens(callclass.short_name(tool)))
    for key in ("action", "operation", "method"):     # method: a request-style tool (GET, then DELETE)
        toks |= set(callclass.tokens(str(args.get(key) or "")))
    return bool(toks & _NEVER_UNCLASSIFIED)


def _unclassified_kind(tool: str, verdict: callclass.Verdict, args: Optional[Dict[str, Any]] = None) -> str:
    """"hard" when this held call is of a tool the table has no row for and nothing says it must be asked every time."""
    from . import toolclass
    if not tool or verdict.kind != toolclass.UNCLASSIFIED_KIND:
        return ""
    return "" if unclassified_asked_every_time(tool, args) else "hard"


def _tool_rule_kind(tool: str, verdict: callclass.Verdict, args: Optional[Dict[str, Any]] = None) -> str:
    if not tool or tool.startswith(("mcp__host__", "mcp__inkbox__")):
        return ""
    if callclass.is_email_send(tool, args or {}):
        return ""                       # never remembered: every email is his press of Send on its own card
    if verdict.cls == callclass.STEP and verdict.kind in STEP_KINDS:
        return "" if _never_step(tool, args or {}) else verdict.kind
    if verdict.cls == callclass.READ:
        return READ
    return ""


def offer(tool: str, args: Optional[Dict[str, Any]], verdict: Optional[callclass.Verdict] = None, *,
          req: Any = None, manager: Any = None) -> bool:
    """Whether a card for this held call may carry the Always allow button."""
    from . import hosttools
    if not tool or tool in hosttools.OWN_CHANGES_ALWAYS_HELD or tool in hosttools.OWN_GOAL_CHANGES:
        return False
    v = verdict or callclass.classify(tool, args or {}, read_scope_tools=callclass.registry_read_tools())
    if v.held:
        if _unclassified_kind(tool, v, args):
            return True                 # a tool the table does not hold: his tap makes it always allowed
        return send_target(tool, args, req, manager) is not None
    if v.read:
        return False                    # a read is always allowed (the tool table): nothing to remember
    return bool(_tool_rule_kind(tool, v, args))


def add(store: Any, tool: str, args: Optional[Dict[str, Any]] = None, *, by: str = "card", req: Any = None,
        manager: Any = None) -> Optional[Dict[str, Any]]:
    """Remember a held call's rule: its tool and kind (a step or a read), or for a message its kind
    and exact target. Refused (None) for everything else that is always held."""
    from . import hosttools
    if tool in hosttools.OWN_CHANGES_ALWAYS_HELD or tool in hosttools.OWN_GOAL_CHANGES:
        return None             # always asked, never remembered
    args = dict(args or {})
    v = callclass.classify(tool, args, read_scope_tools=callclass.registry_read_tools())
    rows = _load(store)
    rid = max([int(r.get("id") or 0) for r in rows] + [0]) + 1
    if v.held and _unclassified_kind(tool, v, args):
        from . import toolclass
        try:
            toolclass.set_override(tool, toolclass.ALWAYS, by=f"always allow ({by})", store=store)
        except Exception:  # noqa: BLE001 - not a tool the table can take an override for
            return None
        row = {"id": OVERRIDE_ID + tool, "tool": tool, "kind": "hard", "at": time.time(), "by": by}
        return {**row, "label": row_label(row)}
    if v.held:
        t = send_target(tool, args, req, manager)
        if t is None:
            return None
        for r in rows:
            if _send_covers(r, t) and (t["channel"] != "email" or set(r["target"]) == set(t["target"])):
                return {**r, "label": row_label(r)}
        row = {"id": rid, "tool": tool, "kind": SEND, "channel": t["channel"], "via": t["via"],
               "target": t["target"], "names": t["names"], "at": time.time(), "by": by}
        _save(store, rows + [row])
        return {**row, "label": row_label(row)}
    kind = _tool_rule_kind(tool, v, args)
    if not kind:
        return None
    row = {"id": OVERRIDE_ID + tool, "tool": tool, "kind": kind, "at": time.time(), "by": by}
    if kind == READ:
        return {**row, "label": row_label(row)}     # a read is always allowed: nothing to remember
    from . import toolclass
    try:
        toolclass.set_override(tool, toolclass.ALLOW, by=f"always allow ({by})", store=store)
    except Exception:  # noqa: BLE001 - not a tool the table can take an override for
        return None
    return {**row, "label": row_label(row)}


def remove(store: Any, rule_id: Any) -> Optional[Dict[str, Any]]:
    if str(rule_id).startswith(OVERRIDE_ID):
        from . import toolclass
        tool, _, rule = str(rule_id)[len(OVERRIDE_ID):].partition("#")
        gone = next((r for r in _override_rules(store) if r["id"] == str(rule_id)), None)
        if gone is None:
            return None
        toolclass.set_override(tool, None, rule=rule, by="always rule removed", store=store)
        return gone
    rows = _load(store)
    gone = [r for r in rows if int(r.get("id") or 0) == int(rule_id)]
    if not gone:
        return None
    _save(store, [r for r in rows if int(r.get("id") or 0) != int(rule_id)])
    return _public(gone[0])


def covers(store: Any, tool: str, verdict: callclass.Verdict, args: Optional[Dict[str, Any]] = None) -> bool:
    """True when a remembered tool rule lets this call run without a card. Never for the held
    class: a held message is let through only by covering_send, after its card was made."""
    if store is None or verdict.held:
        return False
    kind = _tool_rule_kind(tool, verdict, args)
    if not kind:
        return False
    from . import toolclass
    perm = toolclass.permission_of(tool, args or {}, store=store)
    return perm.source == "override" and perm.value in (toolclass.ALLOW, toolclass.ALWAYS)


def find(store: Any, words: str) -> List[Dict[str, Any]]:
    """Rules the owner's words point at: a number ("rule 2", "#2") or words of the name."""
    text = " ".join(str(words or "").lower().replace("_", " ").split())
    rows = rules(store)
    exact = [r for r in rows if str(r["id"]).lower() == str(words or "").strip().lower()]
    if exact:
        return exact
    m = re.fullmatch(r"(?:rule\s*)?#?(\d{1,4})", text)
    if m:
        # The number he sees on the list (list_text): its place, never a stored id.
        n = int(m.group(1))
        return [rows[n - 1]] if 1 <= n <= len(rows) else []
    if text in ("all", "everything", "all of them", "all rules", "them all"):
        return rows
    want = [w for w in re.split(r"[^a-z0-9]+", text)
            if w and w not in ("the", "for", "rule", "rules", "always", "to", "my", "of")]
    return [r for r in rows if want and all(w in r["label"].lower() + " " + r["tool"].lower() for w in want)]


def list_text(store: Any) -> str:
    rows = rules(store)
    if not rows:
        return "Always allowed: none."
    return "Always allowed:\n" + "\n".join(f"{i}. {r['label']}" for i, r in enumerate(rows, 1))


def remove_text(store: Any, words: str) -> str:
    hits = find(store, words)
    if not hits:
        return "No always rule matches that. " + list_text(store)
    for r in hits:
        remove(store, r["id"])
    names = "; ".join(r["label"] for r in hits)
    return f"Asking again for: {names}."


# ---------------------------------------------------------------------------------------------
# the notice's button
# ---------------------------------------------------------------------------------------------

def remove_button(rule_id: int) -> list:
    return [[{"text": "Stop always allowing", "callback_data": f"{TAP_PREFIX}{int(rule_id)}"}]]


async def tap(manager: Any, t: Dict[str, Any]) -> Dict[str, Any]:
    """The remove button on a send-under-rule notice: only the owner, in his own chat. The rule goes,
    the notice keeps its words and loses the button, and the tap's answer names what is asked again."""
    from .. import telegram
    import logging

    async def say(text: str = "") -> None:
        try:
            await telegram.answer_tap(t["id"], text)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("[always] could not acknowledge a tap: %s", type(exc).__name__)

    owner = str(getattr(manager, "approver_telegram_id", "") or "").strip()
    if not owner or str(t.get("from_id") or "") != owner or t.get("is_bot") \
            or t.get("chat_type") != "private" or str(t.get("chat_id") or "") != owner:
        await say("Only the owner can answer this.")
        return {"result": "refused"}
    data = str(t.get("data") or "")
    m = re.fullmatch(re.escape(TAP_PREFIX) + r"(\d{1,6})", data)
    if not m:
        await say("")
        return {"result": "unknown"}
    gone = remove(manager.store, int(m.group(1)))
    line = ("Asking again for: " + gone["label"]) if gone else "Already asking again."
    from . import stalebuttons
    row = manager.store.outbox_by_provider_id(f"tg:{t['chat_id']}:{t['message_id']}") \
        if hasattr(manager.store, "outbox_by_provider_id") else None
    await stalebuttons.settle(manager, row, chat_id=t["chat_id"], message_id=t["message_id"],
                              drop=lambda b: str(b.get("callback_data") or "").startswith(TAP_PREFIX), force=True)
    await say(line)
    return {"result": "removed" if gone else "already", "label": gone["label"] if gone else ""}
