"""The writes a card can start or approve, and the label each one has on a button, in one table.

The owner, 2026-12-17: "instead of yes, no, edit, have it say the kinds of writes that are going to be performed"
(earlier: "give like a list of writes that i can approve, like send, draft, skip, edit, etc"). So no card that starts
or approves a write shows Yes, No, Approve, Reject or Allow (BANNED): its action buttons are the labels of the writes a
tap performs (WRITES), and its other buttons are Edit and Skip (Skip replaces No everywhere), then More / Hide.

The legacy soft kinds remain readable, but buttons come only from record_buttons: the end write and
its outgoing channel. Internal files are work to finish, never a Save approval. Chat messages need their
exact words and offer Send; channels with drafts retain their existing email behavior. Code changes
keep Merge / Open PR, and other outgoing writes keep their own names.

Every tap on a card is recorded with the write kind chosen (record_tap).
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import channels

logger = logging.getLogger(__name__)

# kind: (label, soft). Order is the order buttons come in.
WRITES: Dict[str, Tuple[str, bool]] = {
    "draft": ("Draft", True),
    "send": ("Send", False),
    "post": ("Post", False),
    "merge": ("Merge", False),
    "open_pr": ("Open PR", False),
    "save": ("Save", True),
    "create": ("Create", False),
    "submit": ("Submit", False),
    "delete": ("Delete", False),
    "archive": ("Archive", False),
    "label": ("Label", False),
    "mark_read": ("Mark read", False),
    "pay": ("Pay", False),
    "start": ("Start", False),
}
KINDS = tuple(WRITES)
SOFT = tuple(k for k, (_, soft) in WRITES.items() if soft)
HARD = tuple(k for k, (_, soft) in WRITES.items() if not soft)
LABELS = {k: label for k, (label, _) in WRITES.items()}
# What the assistant would do with the work on his yes: the heading of a suggested task's work product
# (gate/cardspec.py), one fixed phrase per kind of write, never a model's words. The owner, 2026-12-19: "Soften the
# language for the actual work, like 'Finished work' with 'I would submit' or 'I would draft', etc." A card has one
# write, so one phrase: there is none for a further write (the owner, 2026-12-23: "wouldn't it make more sense to have
# one suggested task per message?"). The states after his answer keep their own words (cardspec.SENT, cardspec.SAVED).
WOULD: Dict[str, str] = {
    "reply": "I would reply",          # a reply by email
    "message": "I would send",         # a message on a chat or by text
    "submit": "I would submit",        # school work
    "merge": "I would merge",          # a code change
    "save": "I would save",            # a document or file
    "share": "I would share",          # a document or file, shared
    "create": "I would add",           # a calendar event
    "change": "I would change",        # a change to a record
    "post": "I would post",            # a post to a discussion or a site
    "delete": "I would delete",        # a deletion
    "pay": "I would pay",              # a payment
    "start": "I would start",          # work handed to an agent on his Start
    "archive": "I would archive",      # a change to an email itself: out of the inbox
    "label": "I would label",          # a label on an email
    "mark_read": "I would mark it read",   # an email marked read
    "run": "I would run",              # a browser step, a command or a script, held for his yes (gate/approvalcard.py)
}
# Words no button that starts or approves a write may carry.
BANNED = ("Yes", "No", "Approve", "Reject", "Allow")
# A card's other buttons.
EDIT, SKIP = "Edit", "Skip"
TAPS = "card_taps"                 # request status: every tap on any card, with the write kind chosen
DATA_PREFIX = "w_"                 # callback data of a second action button: ask:<id>:w_<kind>


# The assistant's own tools (mcp__host__, mcp__inkbox__) are named on a button by their own verb and object in plain
# words ("Cancel follow-up"), never by a write kind a word in their name happens to match ("Delete" for a cancel):
# their kind is OWN_PREFIX + the tool's short name, and its label is said by the describer (heldcall.own_action).
OWN_PREFIX = "own:"


def label(kind: str) -> str:
    kind = str(kind or "")
    if kind.startswith(OWN_PREFIX):
        from . import heldcall
        return heldcall.own_action(kind[len(OWN_PREFIX):])
    return LABELS.get(kind, "")


def is_soft(kind: str) -> bool:
    return kind in SOFT


def known(kinds: Any) -> List[str]:
    """The write kinds in `kinds` this table knows, deduplicated, in the table's order."""
    given = {str(k).strip().lower() for k in (kinds if isinstance(kinds, (list, tuple, set)) else [kinds]) if k}
    return [k for k in KINDS if k in given]


# What an offer's kind of action ends in, when it did not say (suggestions.KINDS).
DEFAULT_BY_OFFER_KIND = {"reply": ["send"], "followup": ["send"], "fix": ["merge"], "retry": ["start"]}


def default_for(offer_kind: str) -> List[str]:
    return list(DEFAULT_BY_OFFER_KIND.get(str(offer_kind or "").lower(), []))


def soft_form(kind: str, *, draft_pr: bool = False) -> str:
    """Keep the named write; a code connection may offer a draft pull request for its change."""
    if kind in SOFT:
        return kind
    if kind in ("merge", "open_pr") and draft_pr:
        return "open_pr"
    return kind


def soft_actions(writes: Iterable[str], *, draft_pr: bool = False) -> List[str]:
    """Named writes only; a code connection may prepare a draft pull request for a merge."""
    kinds = [k for k in known(list(writes or [])) if k != "save"]
    return ["open_pr" if k == "merge" and draft_pr else k for k in kinds]


def outgoing_writes(record: Dict[str, Any]) -> List[str]:
    """The end writes that leave the owner's files. A stored save alone is internal work."""
    kinds = [k for k in known(record.get("writes") or []) if k != "save"]
    ch = channels.of_offer(record)
    if not ch or not ch.has_drafts:
        kinds = [k for k in kinds if k != "draft"]
    if not kinds and (record.get("kind") in ("reply", "followup") or (
            record.get("kind") == "work" and ch and ch.has_drafts and record.get("response"))):
        from . import replydraft
        if replydraft.suggests_reply(record):
            kinds = ["send"]
    return kinds


def record_buttons(record: Dict[str, Any], rid: int, *, req: Any = None,
                   confirm: Optional[Dict[str, Any]] = None, manager: Any = None) -> List[Dict[str, str]]:
    """The single derivation of suggestion actions, from the end write and its outgoing channel.

    Held calls retain their exact approval callbacks. Offers have no invented file save or draft;
    chat sends require complete words, and email keeps its existing draft and mailbox behavior.
    """
    from . import asks, readycard, replydraft
    if req is not None:
        c = confirm if confirm is not None else (getattr(req, "status", None) or {}).get("confirm") or {}
        if asks.unfilled(req, c):
            return []
        opts = readycard.options_for(req, c)
        ch = channels.of_call(c.get("tool"), c.get("args"), c.get("kind"))
        if ch and not ch.has_drafts:
            opts = [k for k in opts if k != "draft"]
            if "send" in opts:
                from . import askcard
                described = askcard.describe(req, str(c.get("tool") or ""), c.get("args") or {}) or {}
                if not str(described.get("content") or "").strip():
                    return []
        rows = [{"text": button_label(k, tool=c.get("tool") or "", args=c.get("args"), req=req),
                 "callback_data": f"ask:{int(rid)}:{readycard.CHOICE[k]}"} for k in opts]
        if not rows and c.get("tool") and not readycard.draft_card(req):
            kind, name = readycard._write_label(req, c["tool"], c.get("args") or {}, c.get("kind") or "", manager)
            rows = [{"text": name, "callback_data": f"ask:{int(rid)}:yes"}]
        if rows and readycard.work_card(req) and c.get("tool"):
            rows[0]["text"] = readycard._write_label(req, c["tool"], c.get("args") or {}, c.get("kind") or "", manager)[1]
        return rows
    if not str(record.get("task") or "").strip() or record.get("needs") == "words":
        return []
    kinds = outgoing_writes(record)
    ch = channels.of_offer(record)
    if ch and ch.has_drafts:
        # The offer prepares its email; the ready email's Send/Draft are governed by its mailbox.
        kinds = list(dict.fromkeys("draft" if k == "send" else k for k in kinds))
    else:
        kinds = [k for k in kinds if k != "draft"]
        if "send" in kinds and (not ch or replydraft.problems(record.get("response"), channel=ch)
                                or replydraft.notes_for(replydraft.clean(record.get("response")))):
            kinds.remove("send")
    if any(k in ("merge", "open_pr") for k in kinds) and can_open_draft_pr():
        kinds = list(dict.fromkeys("open_pr" if k == "merge" else k for k in kinds))
    return action_buttons(rid, kinds)


def can_open_draft_pr() -> bool:
    """Whether a coding connection here can open a draft pull request (a repo agent that opens PRs as drafts)."""
    try:
        from . import workactions
        return bool(workactions.agent_available(repo=True))
    except Exception:  # noqa: BLE001
        return False


# -- the write a held call performs ---------------------------------------------------------------------------

_DELETE_RE = re.compile(r"(?:^|_)(?:delete|remove|trash|destroy|purge|cancel)(?:_|$)")
_PAY_RE = re.compile(r"(?:^|_)(?:pay|charge|transfer|refund|payment)(?:_|$)")
_DRAFT_RE = re.compile(r"(?:^|_)(?:draft|create_draft|save_draft)(?:_|$)")
# A name whose own verb is a deletion ("li_delete_post", "crm_delete_email_draft"): what it deletes is never its write.
_DELETES_RE = re.compile(r"^(?:[a-z0-9]+_)?(?:delete|remove|trash|destroy|purge)_")


# -- a pull request, by whatever names a tool's arguments give it ------------------------------------------------
#
# The owner, 2026-12-24, of a card for a held merge that named no repository: "legitimately what am i supposed to do with
# this?" The assistant's own merge tool takes a pull request's link; a GitHub connection takes its owner, its repository's
# name and its number, each under its own name. Read here once, for every card.

_PULL_MERGE_RE = re.compile(r"(?:^|_)merge_(?:pull_request|pr|pull)(?:_|$)|(?:^|_)(?:pull_request|pr|pull)_merge(?:_|$)")
_PULL_URL_RE = re.compile(r"^https?://[\w.-]+/([\w.-]+/[\w.-]+)/pull/(\d+)")
_PULL_KEYS = ("pr", "url", "pr_url", "pull_request_url", "html_url", "pullNumber", "pull_number", "pr_number",
              "pull_request_number", "pull_request", "number")
_REPO_KEYS = ("repo", "repository", "repo_name", "repository_name", "full_name", "slug")
_OWNER_KEYS = ("owner", "org", "organization", "repo_owner")
_METHOD_KEYS = ("merge_method", "mergeMethod", "method", "strategy")
MERGE_METHODS = {"merge": "Merge commit", "squash": "Squash", "rebase": "Rebase"}


def merges_pull(tool: str) -> bool:
    """Whether a tool merges a pull request (never one that merges records or contacts)."""
    return bool(_PULL_MERGE_RE.search(str(tool or "").rsplit("__", 1)[-1].lower()))


def pull_of(args: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The pull request a call names: {"repo": "owner/name", "number", "url", "method"}, each "" when it is not given."""
    args = args or {}

    def first(keys: Tuple[str, ...]) -> str:
        return next((" ".join(str(args[k]).split()) for k in keys if isinstance(args.get(k), (str, int, float))
                     and not isinstance(args.get(k), bool) and str(args[k]).strip()), "")
    repo = number = url = ""
    for key in _PULL_KEYS:
        value = first((key,))
        m = _PULL_URL_RE.match(value)
        if m:
            repo, number, url = repo or m.group(1), number or m.group(2), url or value
        elif not number and re.fullmatch(r"#?\d+(?:\.0)?", value):
            number = value.lstrip("#").split(".")[0]
    named = re.sub(r"^https?://[\w.-]+/|\.git$", "", first(_REPO_KEYS)).strip("/")
    owner = first(_OWNER_KEYS)
    if named:
        repo = f"{owner}/{named}" if owner and "/" not in named else named
    if not url and number and repo.count("/") == 1:
        url = f"https://github.com/{repo}/pull/{number}"
    method = first(_METHOD_KEYS).lower()
    return {"repo": repo, "number": number, "url": url, "method": MERGE_METHODS.get(method, "")}


# -- a change to one email in its mailbox -----------------------------------------------------------------------
#
# What a run can hold for a mailbox item, beside a reply: move it to Trash, archive it, label it, mark it read, forward
# it. A forward is a send (it goes to someone), so it is the send kind and its button is Send: no email goes out without
# his press of Send (gate/sendpress.py). Each of the others is its own kind with its own button. Read from the call's
# own shape: the tool's verb, or the labels a label change adds or removes (Gmail's system labels).

MAILBOX_KINDS = ("delete", "archive", "label", "mark_read")
_MAIL_TOOL_RE = re.compile(r"(?:gmail|mail|message|thread|email|inbox)", re.I)
_TRASH_VERB_RE = re.compile(r"(?:^|_)trash(?:_|$)")
_ARCHIVE_VERB_RE = re.compile(r"(?:^|_)archive(?:_|$)")
_READ_VERB_RE = re.compile(r"(?:^|_)mark_(?:as_)?read(?:_|$)")
_FORWARD_VERB_RE = re.compile(r"(?:^|_)forward(?:_|$)")
_LABEL_VERB_RE = re.compile(r"(?:^|_)(?:modify|batch_modify|label|add_label|change)(?:_\w*)?_?labels?(?:_|$)|"
                            r"(?:^|_)label_(?:message|thread)s?(?:_|$)")
# Gmail's system labels: added or removed, what that change is.
LABEL_ADDED = {"TRASH": "delete"}
LABEL_REMOVED = {"INBOX": "archive", "UNREAD": "mark_read"}
_ADD_KEYS = ("add_label_ids", "addLabelIds", "add_labels", "labels_to_add", "label_ids", "labels")
_REMOVE_KEYS = ("remove_label_ids", "removeLabelIds", "remove_labels", "labels_to_remove")


def _labels(args: Dict[str, Any], keys: Tuple[str, ...]) -> List[str]:
    out: List[str] = []
    for key in keys:
        value = args.get(key)
        for v in value if isinstance(value, (list, tuple)) else [value] if value else []:
            if isinstance(v, str) and v.strip():
                out.append(v.strip().upper())
    return out


def mailbox_kind(tool: str, args: Optional[Dict[str, Any]] = None) -> str:
    """The change a call makes to an email in its mailbox, as this table names it ("delete" for a move to Trash,
    "archive", "label", "mark_read", "send" for a forward), "" when the call is not one."""
    tool = str(tool or "")
    short = tool.rsplit("__", 1)[-1].lower()
    if not _MAIL_TOOL_RE.search(short):
        return ""
    args = args or {}
    if _FORWARD_VERB_RE.search(short):
        return "send"
    if _TRASH_VERB_RE.search(short):
        return "delete"
    if _ARCHIVE_VERB_RE.search(short):
        return "archive"
    if _READ_VERB_RE.search(short):
        return "mark_read"
    if not _LABEL_VERB_RE.search(short):
        return ""
    added, removed = _labels(args, _ADD_KEYS), _labels(args, _REMOVE_KEYS)
    for label_id in added:
        if label_id in LABEL_ADDED:
            return LABEL_ADDED[label_id]
    for label_id in removed:
        if label_id in LABEL_REMOVED and not added:
            return LABEL_REMOVED[label_id]
    return "label" if added or removed else ""


MAILBOX_SAID = {"delete": "Move {what} to Trash", "archive": "Archive {what}", "label": "Label {what}",
                "mark_read": "Mark {what} read", "send": "Forward {what}"}


def mailbox_sentence(kind: str, what: str) -> str:
    """What a change to one email does, in plain words ("Move the email about Budget to Trash")."""
    return MAILBOX_SAID.get(kind, "Change {what}").format(what=what or "the email")


def _own_tool(tool: str) -> bool:
    from . import hosttools
    return bool(hosttools.own_tool(tool))


def of_call(tool: str, args: Optional[Dict[str, Any]] = None, kind: str = "") -> str:
    """The write kind a held call IS ("" when the table has none for it)."""
    from . import readycard, workactions
    tool = str(tool or "")
    args = args or {}
    short = tool.rsplit("__", 1)[-1].lower()
    if tool in (workactions.START_AGENT, workactions.START_WORK):
        return "start"
    if _DELETES_RE.search(short) and not mailbox_kind(tool, args) and not _own_tool(tool):
        return "delete"                 # its own verb, before any word of what it deletes ("post", "draft")
    if _DRAFT_RE.search(short):
        return "draft"
    mail = mailbox_kind(tool, args)
    if mail:
        return mail                     # a change to one email in its mailbox: its own kind (a forward is a send)
    from . import cardtemplates, prepare
    if kind == "send" and (cardtemplates.is_web(tool) or prepare.is_read(tool, args)):
        kind = ""                       # a read (the tool table) or a browser step is never a send, whatever it was held as
    own = readycard.option_of_call(tool, args, kind)
    if own:
        return own
    from . import hosttools, tgdelete
    if tool in hosttools.OWN_GOAL_CHANGES:
        return ""                       # a goal change: its card's own named verb ("Add step"), cardtemplates
    if tool == tgdelete.TOOL:
        return "delete"                 # its own Telegram messages, deleted: the verb is the write (gate/tgdelete.py)
    if hosttools.own_tool(tool) and (_DELETE_RE.search(short) or _PAY_RE.search(short)):
        # One of the assistant's own tools whose name only shares a word with a delete or a payment ("cancel" in
        # cancel_followup): its own verb and object ("Cancel follow-up"), never "Delete".
        return OWN_PREFIX + short
    if short == "manage_event" and str(args.get("action") or "").lower() in ("delete", "cancel"):
        return "delete"
    if _DELETE_RE.search(short):
        return "delete"
    if _PAY_RE.search(short):
        return "pay"
    return ""


# The assistant's own send (outcomes.SEND_TOOL) on a card about an email is the work's write, never the reply's Send:
# its button says the channel it goes on. An email it would send to someone else still goes out only on his press of
# Send on that button (gate/sendpress.py).
SEND_LABELS = {k: channels.CHANNELS[k].send for k in ("imessage", "sms", "telegram", "whatsapp", "email", "voice")}
CALL_TOOL = "mcp__inkbox__inkbox_place_call"      # the assistant's own phone call: its button is Call


def send_label(surface: str) -> str:
    return SEND_LABELS.get(str(surface or "").strip().lower(), "Send message")


def access_write(write: Any) -> str:
    """The write kind of an access ask's structured write (hosttools.WRITE_ACTIONS), "" for read-only access."""
    if not isinstance(write, dict):
        return ""
    action = str(write.get("action") or "").lower()
    return action if action in WRITES else ""


def button_label(kind: str, fallback: str = "", *, tool: str = "", args: Optional[Dict[str, Any]] = None,
                 req: Any = None) -> str:
    """The label of a card's action button: the write's own label from the table; else, for a held call (`tool`)
    the table has no kind for, the call's own verb and thing in two or three words ("Redeploy 4 apps", "Restart
    ledger-api", "Create event": heldcall.call_said; a browser step: its step and what it acts on); "Run" only for a
    held command; else the card's own verb, never a banned word."""
    got = label(kind)
    if got == "Save":
        from . import cardtemplates
        said = call_label(tool, args, req) if tool else ""
        return said if said and said != "Save" else "Save to " + (cardtemplates.connection_title(tool) or "connected files")
    if got:
        return got
    if tool:
        from . import heldcall
        if heldcall.is_command(tool):
            return "Run"
        said = call_label(tool, args, req)
        if said and said.split()[0] not in BANNED:
            return said
    fallback = str(fallback or "").strip()
    return fallback if fallback and fallback not in BANNED else "Run"


def call_label(tool: str, args: Optional[Dict[str, Any]] = None, req: Any = None) -> str:
    """A held call's button when the table has no write kind for it: its verb and the thing, two or three words."""
    from . import cardtemplates, heldcall
    if cardtemplates.is_web(tool):
        slots = cardtemplates.web_slots(tool, args or {})
        if cardtemplates.web_kind(tool) == "page read":
            words = [w for w in str(slots.get("read") or "").split() if w.lower() not in ("a", "an", "the")]
            return " ".join(words[:3])
        step, thing = str(slots.get("step") or ""), str(slots.get("thing") or "")
        thing = re.sub(r"^(?:the|a|an)\s+", "", thing, flags=re.I)
        return f"{step} {thing}".strip() if thing and len(thing.split()) <= 3 and len(thing) <= 24 else step
    try:
        return heldcall.describe(tool, args, None, req)["button"]
    except Exception:  # noqa: BLE001 - the card's own verb stands in
        logger.debug("[cards] no label for %s", tool, exc_info=True)
        return ""


# -- the tap ----------------------------------------------------------------------------------------------------

def record_tap(store: Any, rid: int, write: str, *, choice: str = "", by: str = "telegram card") -> None:
    """Every tap on a card, with the write kind chosen ("edit", "skip" or "more" for the other buttons), kept on the
    request (the later tuning reads them)."""
    try:
        req = store.get_request(int(rid))
        status = (getattr(req, "status", None) or {}) if req is not None else {}
        taps = list(status.get(TAPS) or [])
        taps.append({"write": str(write or ""), "choice": str(choice or ""), "at": time.time(), "by": by})
        store.put_status(int(rid), TAPS, taps[-20:])
        logger.info("[cards] #%s tapped: %s", rid, write or choice)
    except Exception as exc:  # noqa: BLE001 - the tap itself still counts
        logger.warning("[cards] #%s its tap could not be recorded (%s)", rid, type(exc).__name__)


def data_for(rid: int, kind: str, first: bool) -> str:
    """The callback data of an action button: the first action keeps "yes" (how a tap reaches a run), any other
    names its write."""
    return f"ask:{int(rid)}:yes" if first else f"ask:{int(rid)}:{DATA_PREFIX}{kind}"


def action_buttons(rid: int, kinds: List[str]) -> List[Dict[str, str]]:
    return [{"text": label(k), "callback_data": data_for(rid, k, i == 0)} for i, k in enumerate(kinds) if label(k)]
