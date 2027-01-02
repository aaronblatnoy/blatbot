"""What a reference like "that email" means: the ask card he is talking about, decided by code.

2026-12-09: the owner replied under a card about an email and the run acted on an older ask on the
same topic, because it was never told which card he meant.

The rule now, on every owner channel (Telegram, iMessage), for every instance alike:

* The referent is the card he replied to, or, when his words point at something unnamed ("that
  email", "this", "it", "the draft", "the reply", "that one") and ask cards are the newest thing
  said in that chat, the newest card. Cards sent together (several cards for one job) are equally
  recent; when his words do not settle which, he is asked in one short line naming two.
* "Put it in my drafts" (save it as a draft, draft it instead, leave it in drafts, don't send just
  draft) on a held email send becomes a draft of exactly that held call: same account, same
  thread, same to, cc, bcc, subject and body, made with the draft tool of the same mail
  connection; a held call that already is that draft tool is made as held. The same words typed
  after tapping Edit on an email card do the same for that card (manager, the card_edit_at path),
  never an edit and re-run. It is his own mailbox at his own request, so no further yes is asked. The draft is
  read back and compared with the held call before anything says it exists. The ask is then
  settled as drafted (state "drafted"): the card shows it, "#N yes" or a late Approve tap no
  longer sends it, and the draft's id is kept with the ask. When the card's email was already
  saved to his drafts with the card (gate/draftcopy.py, the same held call), that draft settles
  it and no second one is made.
* "Where is the draft" is answered from that stored record, never from a model's memory.
* "send it" / "yes" approves that card, "no" rejects it, and "change the cc to ...", "make it
  shorter", "edit: ..." go through the existing edit path for that card.
* A held write that is not an email has no draft: one line says so and the ask stays open.
* Anything else he says about it still goes to a run, which is handed that held call as "the ask
  he is talking about" (GateSession.build_task_prompt), so no model picks an email from memory.
"""

from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST  # noqa: F401

import asyncio
import html as _html
import json
import logging
import re
import time
from email.utils import getaddresses
from typing import Any, Dict, List, Optional, Tuple

from . import ownertext
from . import results

logger = logging.getLogger(__name__)

SAME_JOB_S = 120.0           # cards sent this close together count as equally recent
CHOICE_TTL_S = 15 * 60       # how long "which one?" waits for his answer
RECENT_CARDS = 8

# --- his words -------------------------------------------------------------------------------

_REF_RE = re.compile(
    r"\b(that|this|it|its|that one|this one|those|these|them|the (?:draft|email|e-mail|mail|reply|"
    r"message|msg|card|ask|one|invite|text|note|response))\b", re.I)
_DRAFT_RE = re.compile(r"""(
      \b(?:put|save|leave|keep|stick|park|move|place|throw|drop|add|stash|toss)\b[^?]{0,40}?\bdrafts?\b
    | \bdraft\s+(?:it|that|this|that\s+one|this\s+one|the\s+(?:email|reply|message))\b
    | \bas\s+an?\s+draft\b
    | \b(?:don'?t|do\s+not|dont)\s+send\b[^?]{0,40}\bdraft
    | \bjust\s+(?:a\s+)?draft\b
    | \bmake\s+(?:it|that|this)\s+(?:a\s+)?draft\b
    | \b(?:in|into|to)\s+(?:my\s+)?drafts\b
    )""", re.I | re.X)
_WHERE_RE = re.compile(
    r"\b(?:where(?:'s|s| is| are| did| does)?|can'?t find|cannot find|don'?t see|do not see|not seeing|"
    r"which)\b[^.!]{0,50}\bdrafts?\b|\bdrafts?\b[^.!]{0,30}\bwhere\b", re.I)
_SEND_RE = re.compile(
    r"^(?:(?:ok|okay|yes|yeah|yep|sure|great|perfect|looks good|good)[,.!\s]+)?(?:go ahead and |please |pls )?"
    r"(?:send|ship|fire off|fire)(?: it| that| this| that one| this one| the (?:email|reply|message))?"
    r"(?: now| out| off| please| pls)*[.!\s]*$", re.I)
_DONT_SEND_RE = re.compile(
    r"^(?:no|nope|nah)?[,.\s]*(?:don'?t|do not|dont)\s+send(?: it| that| this| that one)?"
    r"(?: anymore| yet)?[.!\s]*$", re.I)
_EDIT_VERBS = (
    "change", "make", "edit", "shorten", "lengthen", "tighten", "trim", "cut", "add", "remove", "drop",
    "swap", "replace", "rewrite", "reword", "rephrase", "fix", "use", "cc", "bcc", "include", "mention",
    "say", "sign", "address", "soften", "tone", "take", "switch", "update", "move", "put", "delete",
    "less", "more", "shorter", "longer", "warmer", "friendlier", "formal", "casual", "send it to",
    "send that to", "send this to", "reply all", "address it")
_FIELD_RE = re.compile(r"\b(cc|bcc|to|subject|body|recipient|recipients|greeting|sign[- ]?off|signature|"
                       r"wording|tone|line|sentence|paragraph|first|last|name|thread)\b", re.I)


def intent(text: str) -> str:
    """What his words ask of the card: "where", "draft", "yes", "no", "edit", or "" (unclear)."""
    t = " ".join(str(text or "").replace("’", "'").split())
    if not t:
        return ""
    low = t.lower()
    if _WHERE_RE.search(low) and ("?" in low or re.match(r"^(?:i\s+(?:still\s+)?)?(?:where|can'?t|cannot|don'?t|do not|not|which)", low)):
        return "where"
    if _DRAFT_RE.search(low):
        return "draft"
    from . import wording
    answer = wording.yes_or_no(t)
    if answer:
        return answer
    if _SEND_RE.match(low):
        return "yes"
    if _DONT_SEND_RE.match(low):
        return "no"
    if re.match(r"^edit\s*:", low):
        return "edit"
    if "?" in low:
        return ""
    first = low.split(" ", 1)[0].strip(",.:;")
    if any(low.startswith(v + " ") or low == v for v in _EDIT_VERBS if " " in v) or first in _EDIT_VERBS:
        if _REF_RE.search(low) or _FIELD_RE.search(low) or first in ("shorten", "tighten", "trim", "rewrite",
                                                                     "reword", "rephrase", "cc", "bcc", "soften"):
            return "edit"
    return ""


def refers(text: str) -> bool:
    """His words point at something without naming it."""
    return bool(_REF_RE.search(str(text or ""))) or intent(text) in ("draft", "where", "edit", "yes", "no")


# --- the cards in this chat ------------------------------------------------------------------

def chat_target(manager: Any, session: Any) -> str:
    """The outbox target of his own chat on this channel (where cards and replies go)."""
    meta = getattr(session, "reply_meta", None) or {}
    mode = str(getattr(session, "mode", "") or "")
    if mode == "telegram":
        tid = str(meta.get("telegram_chat_id") or getattr(manager, "approver_telegram_id", "") or "")
        return f"tg:{tid}" if tid else ""
    conv = str(getattr(manager, "approver_conv", "") or "")
    if mode in ("imessage", "sms") and conv:
        return f"imessage:{conv}"
    return ""


def _meta(row: Dict[str, Any]) -> Dict[str, Any]:
    try:
        return json.loads(row.get("meta_json") or "{}") or {}
    except (TypeError, ValueError):
        return {}


def newest_cards(manager: Any, target: str) -> List[int]:
    """The ask ids of the cards that are the newest thing said in this chat, newest first. Cards
    sent together (within SAME_JOB_S of the newest) are equally recent; anything said after a card
    means no card is the newest thing."""
    if not target:
        return []
    try:
        # His Telegram and iMessage chats are one conversation (ownerroute): a card that went
        # to one is the newest thing said when he answers in the other.
        from . import ownerroute
        rows = ownerroute.recent_sent(manager, target, RECENT_CARDS)
    except Exception as exc:
        logger.debug("[referent] could not read the chat's outbox: %s", exc)
        return []
    out: List[int] = []
    first_at: Optional[float] = None
    for row in rows:
        rid = int(_meta(row).get("ask_request_id") or 0)
        if not rid:
            break
        at = float(row.get("sent_at") or 0)
        if first_at is None:
            first_at = at
        elif first_at - at > SAME_JOB_S:
            break
        if rid not in out:
            out.append(rid)
    return out


def held(req: Any) -> Dict[str, Any]:
    confirm = (getattr(req, "status", None) or {}).get("confirm") or {}
    return confirm if confirm.get("tool") else {}


def is_email(req: Any) -> bool:
    c = held(req)
    if not c:
        return False
    from . import askcard
    d = askcard.describe(req, c["tool"], c.get("args") or {})
    return bool(d) and d.get("kind") == "email"


def label(req: Any) -> str:
    """"#931 email to dana@example.org" (or the ask's own label when it holds no write)."""
    c = held(req)
    if c:
        from . import askcard
        d = askcard.describe(req, c["tool"], c.get("args") or {})
        if d:
            return f"#{req.id} {d['kind']} to {ownertext.one_line(ownertext.scrub(d['who']), 60)}"
    return f"#{req.id} " + ownertext.one_line(getattr(req, "summary", "") or "ask", 60)


def _words_pick(reqs: List[Any], text: str) -> List[Any]:
    """The cards his words name: a recipient, a subject word, the kind ("the invite")."""
    stop = {"the", "a", "an", "one", "that", "this", "it", "put", "in", "my", "drafts", "draft", "save",
            "as", "to", "please", "send", "just", "email", "reply", "message", "and", "of", "for", "on",
            "me", "i", "you", "your", "with", "instead", "dont", "don't", "not", "is", "where", "yes", "no"}
    words = {w for w in re.findall(r"[a-z0-9']+", (text or "").lower()) if w not in stop and len(w) > 2}
    hits = []
    for r in reqs:
        c = held(r)
        args = c.get("args") or {}
        hay = " ".join(str(args.get(k) or "") for k in ("to", "cc", "subject", "summary", "title", "chat"))
        hay += " " + label(r)
        if words & set(re.findall(r"[a-z0-9']+", hay.lower())):
            hits.append(r)
    kinds = {"invite": "calendar", "calendar": "calendar", "meeting": "calendar", "telegram": "Telegram",
             "text": "text", "merge": "merge", "pr": "merge"}
    named = {kinds[w] for w in re.findall(r"[a-z]+", (text or "").lower()) if w in kinds}
    if named and not hits:
        from . import askcard
        for r in reqs:
            c = held(r)
            d = askcard.describe(r, c.get("tool") or "", c.get("args") or {}) if c else None
            if d and d.get("kind") in named:
                hits.append(r)
    return hits


def resolve(manager: Any, session: Any, text: str, want: str) -> Tuple[List[Any], bool]:
    """(the cards he could mean, whether he replied to one). One card means it is settled."""
    pointed = manager.ask_pointed_at(getattr(session, "reply_meta", None) or {}) \
        if hasattr(manager, "ask_pointed_at") else {}
    if pointed.get("request"):
        req = manager.store.get_request(int(pointed["request"]))
        return ([req] if req is not None else []), True
    if not refers(text):
        return [], False
    ids = newest_cards(manager, chat_target(manager, session))
    reqs = [r for r in (manager.store.get_request(i) for i in ids) if r is not None]
    if len(reqs) <= 1:
        return reqs, False
    open_ = [r for r in reqs if r.state == "pending"] or reqs
    if want == "draft":
        mail = [r for r in open_ if is_email(r)]
        open_ = mail or open_
    if len(open_) > 1:
        named = _words_pick(open_, text)
        if len(named) == 1:
            return named, False
    return open_, False


# --- the run's view --------------------------------------------------------------------------

def _shown_args(args: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in (args or {}).items() if v not in (None, "", [], {})}


def prompt_section(reqs: List[Any]) -> str:
    """The held call(s) he is talking about, for the run's prompt, exactly as held."""
    if not reqs:
        return ""
    blocks = []
    for r in reqs:
        c = held(r)
        if not c:
            continue
        blocks.append(f"#{r.id} (state: {r.state}) tool {c['tool']}\n"
                      + json.dumps(_shown_args(c.get("args") or {}), ensure_ascii=False, indent=1))
    if not blocks:
        return ""
    if len(blocks) == 1:
        head = ("--- THE ASK HE IS TALKING ABOUT (decided by code: the card he replied to, or the newest card "
                "in this chat) ---\n")
        tail = ("\nWhen his words refer to an email, a reply, a draft, a message or an ask, they mean exactly "
                "this held call: these recipients, this subject, this thread, this body. Never use another "
                "ask's email, an earlier draft in the conversation, or an email from memory.\n")
    else:
        head = "--- THE ASKS HE MAY BE TALKING ABOUT (the newest cards in this chat, decided by code) ---\n"
        tail = ("\nIf his words refer to one of these and do not say which, ask him which one in one short "
                "line naming both. Never use any other email.\n")
    return head + "\n\n".join(blocks) + "\n" + tail


# --- drafts ----------------------------------------------------------------------------------

DRAFT_TOOLS = {"send_gmail_message": "draft_gmail_message"}
DRAFTED_LINE = "Status: In your drafts, not sent"      # the outcome on a card settled as drafted
_EMPTY = (None, "", [], {})
FIELDS_WAIT_S = 15.0         # how long the connection is given to say what its draft tool takes
# A field of an email in plain words, for the one line that says a draft cannot keep it. A field with no words
# here is "one of its settings": a raw field name never reaches him.
_FIELD_WORDS = {"reply_all": "reply all", "attachments": "its attachments", "bcc": "its bcc",
                "from_email": "the address it is from", "from_name": "the name it is from",
                "priority": "its priority", "direction": "its text direction",
                "forward_message_id": "the email it forwards",
                "include_forwarded_attachments": "the forwarded attachments",
                "quote_original": "the quoted original", "include_signature": "your signature"}


def field_words(keys: Any) -> str:
    """Fields of an email named in a sentence ("reply all and one of its settings"), never by raw name."""
    named = [_FIELD_WORDS[k] for k in keys if k in _FIELD_WORDS]
    rest = len([k for k in keys if k not in _FIELD_WORDS])
    if rest:
        named.append("one of its settings" if rest == 1 else f"{rest} of its settings")
    return " and ".join([", ".join(named[:-1]), named[-1]] if len(named) > 1 else named)


def email_words(args: Dict[str, Any]) -> str:
    """A held email named in a sentence, never by number: the reply on “Re: X”, “X”, or the email."""
    subject = ownertext.one_line((args or {}).get("subject") or "", 120)
    return (f"the reply on “{subject}”" if (args or {}).get("thread_id") and subject else
            f"“{subject}”" if subject else "the email")


def draft_call(tool: str, args: Dict[str, Any]) -> Tuple[str, Dict[str, Any], str]:
    """(draft tool, its args, why not). The same server's draft tool and the held call's own
    fields, unchanged; "why not" is set when no exact draft can be made on that connection.

    Every field the held send carries goes to the draft (2026-12-21: a list of fields kept here once
    refused a reply-all email, because the connection's tools had gained a field the list did not
    name). What a draft on that connection keeps is said by its own draft tool: `unkept`, asked
    before a draft is made."""
    parts = str(tool or "").split("__")
    if len(parts) < 3:
        return "", {}, "that email connection has no drafts"
    server, short = parts[1], parts[-1]
    from . import mailheaders
    if short in DRAFT_TOOLS.values():
        # The held call already is the draft (a re-run after his edit held the draft tool itself,
        # 2026-12-12): it is made exactly as held.
        return str(tool), mailheaders.clean(tool, dict(args or {})), ""
    target = DRAFT_TOOLS.get(short)
    if not target:
        return "", {}, "that email connection has no drafts"
    draft_tool = f"mcp__{server}__{target}"
    return draft_tool, mailheaders.clean(draft_tool, dict(args or {})), ""


async def unkept(conn: Any, draft_tool: str, args: Dict[str, Any]) -> List[str]:
    """The fields of a held email that the connection's draft tool does not take, by that tool's own
    definition ([] when it takes them all). A connection that cannot say gives []: the draft tool
    itself then refuses a field it does not take, and what it makes is read back as always."""
    fields = getattr(conn, "fields", None)
    if not callable(fields):
        return []
    try:
        taken = await asyncio.wait_for(fields(draft_tool), FIELDS_WAIT_S)
    except Exception as exc:
        logger.warning("[referent] could not read what %s takes: %s", draft_tool, type(exc).__name__)
        return []
    if not taken:
        return []
    return sorted(k for k, v in (args or {}).items() if k not in taken and v not in _EMPTY)


class MailConnection:
    """The real mail connection: the draft is made the way a confirmed held call is performed
    (same launch configs, signature applied), and read back with plain read calls."""

    def __init__(self, manager: Any):
        self.manager = manager

    async def make(self, tool: str, args: Dict[str, Any]) -> Tuple[bool, str]:
        caller = getattr(self.manager, "jev_agent", None) or getattr(self.manager, "caller", None)
        out = await caller.perform(tool, args)
        return bool(out.get("ok")), str(out.get("raw") or out.get("summary") or out.get("error") or "")

    async def read(self, tool: str, args: Dict[str, Any]) -> str:
        from . import jevagent
        from .executor import _USER_MCP_SERVERS
        async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
            return str(await box.call(tool, args))

    async def fields(self, tool: str) -> Optional[set]:
        """The field names the connection's own tool takes, from its definition; None when it gives none."""
        from . import jevagent
        from .executor import _USER_MCP_SERVERS
        async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
            definition = await box.schema(tool)
        return set(((definition or {}).get("schema") or {}).get("properties") or {}) or None

    def owns(self, server: str) -> bool:
        """Whether a mail server is one of his own connections (the ones a confirmed call reaches)."""
        from .executor import _USER_MCP_SERVERS
        from .jevagent import mcp_config_from_claude_json
        return server in _USER_MCP_SERVERS or server in mcp_config_from_claude_json()


def _addrs(value: Any) -> List[str]:
    if isinstance(value, (list, tuple)):
        value = ", ".join(str(v.get("email") if isinstance(v, dict) else v) for v in value)
    return sorted({a.lower() for _, a in getaddresses([str(value or "")]) if "@" in a})


def _norm(text: str) -> str:
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", str(text or ""))
    t = re.sub(r"(?i)<br\s*/?>|</(div|p|li|tr)>", "\n", t)
    t = _html.unescape(re.sub(r"<[^>]+>", " ", t))
    return " ".join(t.split()).lower()


def _subject(s: str) -> str:
    return " ".join(re.sub(r"^\s*((re|fwd?)\s*:\s*)+", "", str(s or ""), flags=re.I).split()).lower()


def _field(text: str, name: str) -> Optional[str]:
    m = re.search(rf"(?mi)^[ \t]*{name}:[ \t]*(.*)$", text or "")
    if not m or "[not present" in m.group(1):
        return None
    return m.group(1).strip()


def parse_search(text: str) -> List[Dict[str, str]]:
    """Message id, thread id and subject per result of a Gmail search (newest first)."""
    out: List[Dict[str, str]] = []
    for block in re.split(r"(?m)^\s*\d+\.\s+(?=Message ID:)", text or "")[1:]:
        mid = _field(block, "Message ID") or ""
        out.append({"message_id": mid.split()[0] if mid else "", "thread_id": (_field(block, "Thread ID") or "").split(" ")[0],
                    "subject": _field(block, "Subject") or "", "labels": _field(block, "Labels") or ""})
    return [r for r in out if r["message_id"]]


def compare(args: Dict[str, Any], content: str, thread_id: str = "") -> List[str]:
    """What differs between the held call and a draft as read back ([] when it matches)."""
    diffs: List[str] = []
    for key, name in (("to", "To"), ("cc", "Cc")):
        want = _addrs(args.get(key))
        if not want and args.get("thread_id"):
            continue      # a reply on a thread that names no one here: the mail tool fills it from the thread
        got = _field(content, name)
        got_list = _addrs(got) if got is not None else []
        if want != got_list:
            diffs.append(f"{key} is {', '.join(got_list) or 'empty'}, not {', '.join(want) or 'empty'}")
    want_subject = _subject(args.get("subject") or "")
    got_subject = _subject(_field(content, "Subject") or "")
    if want_subject and want_subject != got_subject:
        diffs.append(f"the subject is “{_field(content, 'Subject') or ''}”")
    if args.get("thread_id") and thread_id and str(args["thread_id"]) != str(thread_id):
        diffs.append("it is on another thread")
    body = (content or "").split("--- BODY ---", 1)
    got_body = _norm(body[1].split("--- ATTACHMENTS ---", 1)[0]) if len(body) == 2 else ""
    for line in str(args.get("body") or "").splitlines():
        if _norm(line) and _norm(line) not in got_body:
            diffs.append("the body is different")
            break
    return diffs


async def verify(conn: Any, draft_tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """Read the drafts back and find the one that is this held call. {"ok", "message_id",
    "thread_id", "diffs", "checked"}; checked is False when nothing could be read."""
    server = draft_tool.split("__")[1]
    account = str(args.get("user_google_email") or "")
    try:
        listing = await conn.read(f"mcp__{server}__search_gmail_messages",
                                  {"query": "in:drafts", "user_google_email": account, "page_size": 25,
                                   "include_headers": True})
    except Exception as exc:
        logger.warning("[referent] could not list drafts: %s", type(exc).__name__)
        return {"ok": False, "checked": False, "diffs": []}
    rows = parse_search(listing)
    want_thread = str(args.get("thread_id") or "")
    want_subject = _subject(args.get("subject") or "")
    if want_thread:
        rows = [r for r in rows if r["thread_id"] == want_thread]
    elif want_subject:
        rows = [r for r in rows if _subject(r["subject"]) == want_subject] or rows
    first_diffs: List[str] = []
    for r in rows[:3]:
        try:
            content = await conn.read(f"mcp__{server}__get_gmail_message_content",
                                      {"message_id": r["message_id"], "user_google_email": account})
        except Exception as exc:
            logger.warning("[referent] could not read a draft back: %s", type(exc).__name__)
            continue
        diffs = compare(args, content, r["thread_id"])
        if not diffs:
            return {"ok": True, "checked": True, "message_id": r["message_id"], "thread_id": r["thread_id"],
                    "diffs": []}
        first_diffs = first_diffs or diffs
    if not rows:
        return {"ok": False, "checked": True, "diffs": ["I could not find it in your drafts"]}
    return {"ok": False, "checked": True, "diffs": first_diffs or ["I could not read it back"]}


def mailbox_name(d: Optional[Dict[str, Any]]) -> str:
    """The name of the mailbox an email card's call goes out from ("Example"), from its description's "from your
    Example email" field; "" when it names none."""
    return next((f[len("from your "):-len(" email")] for f in (d or {}).get("fields") or []
                 if str(f).startswith("from your ") and str(f).endswith(" email")), "")


def where_words(req: Any, info: Dict[str, Any]) -> str:
    """"your work email drafts, the reply on “Re: X”, to a@example.org and 2 others in cc"."""
    from . import askcard
    args = info.get("args") or held(req).get("args") or {}
    tool = info.get("tool") or held(req).get("tool") or ""
    account = mailbox_name(askcard.describe(req, tool, args))
    place = f"your {account} email drafts" if account else "your email drafts"
    to = ", ".join(_addrs(args.get("to"))) or "no one yet"
    cc = len(_addrs(args.get("cc")))
    return f"{place}: {email_words(args)}, to {to}" + (f", cc {cc} more" if cc else "")


@results.recorded
async def make_draft(manager: Any, session: Any, req: Any, *, conn: Any = None, settle_card: bool = True) -> str:
    """Put a held email send in his drafts, exactly as held; returns the one line for him. When the
    card's email is already saved in his drafts (gate/draftcopy.py) that draft settles it and no
    second one is made. settle_card=False when no card for it has gone out yet (the card then goes
    out settled: askcard.render_card)."""
    c = held(req)
    if not c or not is_email(req):
        from . import askcard
        d = askcard.describe(req, c.get("tool") or "", c.get("args") or {}) if c else None
        kind = str((d or {}).get("kind") or "")
        what = (("an " if kind[:1].lower() in "aeiou" else "a ") + kind + " ask, not an email") if kind else "not an email"
        return f"That is {what}, so there is nothing to put in drafts. It is still waiting on you."
    if req.state == "drafted":
        info = (req.status or {}).get("drafted") or {}
        return f"It is already in {where_words(req, info)}."
    if req.state != "pending":
        return manager.already_text(req)
    draft_tool, args, why_not = draft_call(c["tool"], c.get("args") or {})
    what = email_words(c.get("args") or {})
    if why_not:
        return f"I can't put {what} in drafts: {why_not}. It is still waiting on you."
    conn = conn or getattr(manager, "referent_mail", None) or MailConnection(manager)
    if draft_tool != c["tool"]:
        # A send turned into a draft: the connection's own draft tool says what a draft there keeps.
        lost = await unkept(conn, draft_tool, args)
        if lost:
            logger.warning("[referent] #%s not drafted: %s does not take %s", req.id, draft_tool, ", ".join(lost))
            return (f"I can't put {what} in drafts: a draft in that mailbox cannot keep {field_words(lost)}. "
                    "It is still waiting on you.")
    if not manager.store.claim_for_draft(req.id):
        return manager.already_text(manager.store.get_request(req.id) or req)
    from . import draftcopy
    await draftcopy.wait_pending(manager, req.id)       # a save still running with the card finishes first
    copy = draftcopy.saved(manager.store.get_request(req.id) or req)
    if copy:
        # Saved with the card, of exactly this held call, and read back as matching: that draft is
        # the one he asked for; no second one is made.
        check = {"ok": True, "checked": True, "message_id": copy["message_id"]}
        info = {"draft_id": copy.get("draft_id") or "", "tool": c["tool"], "draft_tool": draft_tool, "args": args,
                "at": float(copy.get("at") or time.time()), "verified": True, "checked": True,
                "message_id": copy["message_id"], "diffs": [], "saved_with_card": True}
    else:
        conn = conn or getattr(manager, "referent_mail", None) or MailConnection(manager)
        try:
            ok, said = await conn.make(draft_tool, args)
        except Exception as exc:
            ok, said = False, type(exc).__name__
        m = re.search(r"Draft ID:\s*([\w-]+)", said or "")
        if not ok or not m:
            manager.store.set_state(req.id, "pending")
            logger.warning("[referent] #%s draft failed: %s", req.id, ownertext.one_line(said, 200))
            return f"I couldn't make the draft of {what}; Gmail said: {ownertext.one_line(said, 160)}. It is still waiting on you."
        check = await verify(conn, draft_tool, args)
        info = {"draft_id": m.group(1), "tool": c["tool"], "draft_tool": draft_tool, "args": args, "at": time.time(),
                "verified": bool(check.get("ok")), "checked": bool(check.get("checked")),
                "message_id": check.get("message_id") or "", "diffs": check.get("diffs") or []}
    status = {**(req.status or {}), "drafted": info}
    if check.get("checked") and not check.get("ok"):
        # A draft was made but it is not what the card holds: never called done, the ask stays open.
        status["draft_attempts"] = list(status.get("draft_attempts") or []) + [info]
        status.pop("drafted", None)
        manager.store.set_state(req.id, "pending", status=status)
        return (f"I made a draft of {what}, but it does not match the card: {'; '.join(info['diffs'])}. "
                "Nothing was sent and it is still waiting on you.")
    manager.store.set_state(req.id, "drafted", status=status)
    manager.store.set_thread(req.chat_id, "idle")
    if hasattr(manager, "_cancel_auto_followups"):
        manager._cancel_auto_followups(req.id, ["remind"])
    if "prepare" in (req.status or {}):
        from . import prepare
        prepare.record(manager.store, req.id, "drafted")
    try:
        manager.task_note(req, "done", f"Saved to drafts, not sent (draft {info['draft_id']}).", state="done")
    except Exception:
        logger.debug("[referent] task note failed", exc_info=True)
    if settle_card:
        await manager.card_outcome(req.id, DRAFTED_LINE)
    fresh = manager.store.get_request(req.id) or req
    if hasattr(manager, "family_moved"):
        await manager.family_moved(fresh, False, "went to your drafts instead")
    where = where_words(req, info)
    if not check.get("checked"):
        return f"I put it in {where}, but I could not read it back to check it."
    return f"I put it in {where}. Nothing was sent."


def last_drafted(manager: Any) -> Optional[Any]:
    try:
        return manager.store.last_drafted(time.time() - 7 * 86400)
    except Exception:
        return None


# --- the turn --------------------------------------------------------------------------------

async def _say(manager: Any, session: Any, line: str) -> None:
    if hasattr(session, "send_to_sender"):
        await session.send_to_sender(line, role="answer")
    else:
        await manager.send_to_approver(line)


async def _act(manager: Any, session: Any, req: Any, want: str, text: str, *, conn: Any = None) -> bool:
    if want == "draft":
        await _say(manager, session, await make_draft(manager, session, req, conn=conn))
        return True
    if want == "where":
        if req.state == "drafted":
            info = (req.status or {}).get("drafted") or {}
            when = ""
            if info.get("at"):
                from . import askcard
                when = f" I saved it {askcard.when_text(info['at'])}."
            await _say(manager, session, f"It is in {where_words(req, info)}.{when}")
            return True
        if req.state == "pending" and is_email(req):
            # He is looking for a draft of this card and there is none made from it: make it now.
            line = await make_draft(manager, session, req, conn=conn)
            if line.startswith("I put"):
                line = "It was not in your drafts yet. " + line.replace("I put it in", "I just put it in", 1)
            await _say(manager, session, line)
            return True
        return False
    if not held(req) or req.state != "pending":
        return False
    if (req.status or {}).get("suggestion_id"):
        return False
    if want in ("yes", "no"):
        out = await manager.decide_request(req.id, want, actor=_OWNER_FIRST, source=getattr(session, "mode", "") or "imessage")
        if not out.get("ok") and out.get("error"):
            await manager.send_to_approver(out["error"])
        return True
    if want == "edit":
        note = re.sub(r"^\s*edit\s*:\s*", "", text, flags=re.I).strip()
        out = await manager.decide_request(req.id, "edit", actor=_OWNER_FIRST,
                                           source=getattr(session, "mode", "") or "imessage", note=note)
        if not out.get("ok") and out.get("error"):
            await manager.send_to_approver(out["error"])
        return True
    return False


def _choice_answer(manager: Any, session: Any, text: str) -> Optional[Tuple[Any, Dict[str, Any]]]:
    choice = getattr(manager, "_referent_choice", None)
    if not choice or time.time() - float(choice.get("at") or 0) > CHOICE_TTL_S:
        return None
    from . import ownerroute
    if chat_target(manager, session) not in ownerroute.twins(manager, str(choice.get("chat") or "")):
        return None
    reqs = [r for r in (manager.store.get_request(i) for i in choice["ids"]) if r is not None]
    t = (text or "").strip().lower()
    m = re.match(r"^#?(\d+)\b", t)
    picked = None
    if m:
        picked = next((r for r in reqs if r.id == int(m.group(1))), None)
    elif re.match(r"^(the )?(first|1st|top)( one)?\b", t):
        picked = reqs[0] if reqs else None
    elif re.match(r"^(the )?(second|2nd|other|bottom|last)( one)?\b", t):
        picked = reqs[1] if len(reqs) > 1 else None
    elif len(t.split()) <= 6:
        named = _words_pick(reqs, t)
        picked = named[0] if len(named) == 1 else None
    if picked is None:
        return None
    manager._referent_choice = None
    return picked, choice


async def handle(manager: Any, session: Any, text: str, *, conn: Any = None) -> bool:
    """His message, before anything else reads it: when it is about an ask card, the card is
    found by code and the parts code can do are done here. True when the message is handled.
    Otherwise the card (if any) is left on the session for the run's prompt."""
    session.referent_note = ""
    if not (session.is_approver() if hasattr(session, "is_approver") else True):
        return False
    if session.in_group():
        return False
    own = str(text or "").strip()
    if not own:
        return False
    answered = _choice_answer(manager, session, own)
    if answered is not None:
        req, choice = answered
        if not await _act(manager, session, req, choice["want"], choice["text"], conn=conn):
            await _say(manager, session, manager.already_text(req))
        return True
    if re.match(r"^\s*#\d+", own):
        return False                      # he named the ask himself
    want = intent(own)
    if want == "where":
        reqs, replied = resolve(manager, session, own, want)
        last = last_drafted(manager)
        card = reqs[0] if len(reqs) == 1 and reqs[0].state == "pending" else None
        target = next((r for r in reqs if r.state == "drafted"), None)
        if target is None and card is not None and (replied or last is None or last.updated_at < card.updated_at):
            target = card            # the card he is looking at has no draft yet: it gets the right one
        target = target or last or (reqs[0] if len(reqs) == 1 else None)
        if target is not None and await _act(manager, session, target, "where", own, conn=conn):
            return True
        return False
    reqs, replied = resolve(manager, session, own, want)
    if not reqs:
        return False
    if len(reqs) > 1 and want in ("draft", "yes", "no", "edit"):
        # Only cards that hold a write can be drafted, approved or edited here; a bare yes or no
        # with several of those keeps its own rule (the newest one), as it always has.
        reqs = [r for r in reqs if held(r)]
        if not reqs or (want in ("yes", "no") and not _REF_RE.search(own)):
            return False
    if len(reqs) > 1:
        if want in ("draft", "yes", "no", "edit"):
            two = reqs[:2]
            manager._referent_choice = {"ids": [r.id for r in two], "want": want, "text": own, "at": time.time(),
                                        "chat": chat_target(manager, session)}
            await _say(manager, session, f"Which one: {label(two[0])} or {label(two[1])}?")
            return True
        session.referent_note = prompt_section(reqs)
        return False
    req = reqs[0]
    if replied and want in ("yes", "no", "edit", ""):
        return False                      # a reply on the card itself keeps its own path (yes / no / edit)
    if want and await _act(manager, session, req, want, own, conn=conn):
        return True
    session.referent_note = prompt_section([req])
    return False
