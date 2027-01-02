"""What an arriving message asks for: one typed list, one task for each ask, and no reply in place of the work.

The owner, 2026-12-24, after a teammate's four messages in a row (a reminder to pass on, a thank-you, a key to send, a
nickname) became one card offering a reply that talked about both asks: "the suggested task should've been to take an
actual action, not just reply. if there is a workproduct to be done this should be happening", "if the signal asks for a
work product or asks for something to be done, it should do that or at the very least ask for the hard write that would
allow it to finish it", "make sure it flows through the primitives", "and this stuff needs to be enforceable".

The one decision on arriving items (gate/arrive.py) says what each item asks for in its typed field `asks`: one row per
ask (ASK_FIELDS). What becomes of them is code, here:

* `deliver` (hand something back: a file, a document, a list, a key) and `do` (something done elsewhere: a change, a
  share, an invite, an email to others): work. Each ask of a message is a task and a run of its own (`expand`), started
  at once through the ordinary prepared run (gate/prepare.py). No card asks for leave to start it; the one card is the
  approval of the exact write it ends in;
* `remind` (tell him something, or something only he himself can do): it reaches only him, so it is told to him, or set
  for its time, with no approval (gate/arrive.py `remind`);
* `words` (only an answer): the reply path, unchanged.

A decision that says work was asked and still reads as only a reply is refused (`reply_only`) and made the work. A
held call that would only ask leave to begin is refused (`refusal`). Something only he has (`needs`: a key above all) is
never looked up: the held message carries one blank naming it, and nothing with a blank goes out (`unfilled`).

An email keeps its own shape (one task a card, 2026-12-23): its reply and each thing to do are held by one run and go
out as separate cards; what it asks to be handed is made first and carried by that reply."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

from . import ownertext

logger = logging.getLogger(__name__)

TYPES = ("deliver", "do", "remind", "words")
WORK = ("deliver", "do")
ASK = "ask"                 # prepare status (and a reading's row): the one ask this run is for
OF = "of"                   # a reading's row: the key of the item it came from, when its own key names one ask of it
ONLY = "only_asks"          # an item that waited: the asks of it still to be done, when its others went on
PARTS = "parts"             # a decision: the keys of every task made from its one item, when there is more than one
PART = "part_asks"          # a decision that is one part of its item: the asks that part is for
MARK = "#ask-"              # K#ask-2: the second ask of item K
MAX_ASKS = 6
NEEDS_HIM_WHY = "it needs him there"        # prepare.rows_from: why the work an email asks for was dropped

ASK_FIELDS: Dict[str, Dict[str, Any]] = {
    "what": {"type": "string", "filled": True},
    "type": {"type": "string", "enum": TYPES},
    "needs": {"type": "string"},
    "repo": {"type": "bool"},
    "at": {"type": "string"},
}

GUIDE = (
    "asks: what the item asks him (or you, for him) for: a list with ONE row for each separate thing asked, [] when it "
    "asks for nothing (thanks, banter, news). Several messages in a row can hold several asks: never join two in one row, "
    "and never make a row of a thank-you, a greeting or a name. Code turns each row into its own task; a reply is never a "
    "substitute for work, so say truthfully what was asked. Each row:\n"
    "  what: the thing itself as a task, one plain sentence that opens with its verb and names who it is for (\"Send Dana "
    "Lee the Q3 vendor list\"), never \"Reply to ...\" for work and never a promise.\n"
    "  type: deliver (they want to be handed something: a file, a document, a deck, a list, research, a key: made or "
    "found, then sent to them), do (they want something done: a change, a fix, a booking, a share, access, an email to "
    "other people), remind (they want HIM told or reminded of something, or it is a thing only he himself can do in "
    "person or in his own application; what is then said to him: \"Share the roadmap document from its menu so Dana's "
    "system can read it\"), words (only an answer: a question, a yes or no, a time).\n"
    "  needs: what only he can give for it, in a few words (\"the weather API key\"), '' when nothing. A key, password, "
    "token or any other secret is always his to give: never something you would look up.\n"
    "  repo: true only when the work is a change in a code repository.\n"
    "  at: for remind, the moment it is wanted as an ISO date and time with offset when the item names one, else ''.\n"
    "In a chat too, being asked to send, share, make, change or pass on something is a row of its type, also when it "
    "needs something only he has; only a question he answers himself is words. When a row is deliver or do, direct_ask is "
    "true, the outcome is card, and kind, task and offer name that work, never a reply; a card for his go-ahead to begin "
    "is never wanted. direct_ask true always comes with at least one row.\n")

_SECRET = re.compile(r"\b(?:the |a |an |his |your |my )?((?:[\w.-]+ ){0,2}?(?:api[ -]?keys?|access keys?|secret keys?|"
                     r"private keys?|passwords?|passcodes?|tokens?|credentials?|secrets?|log-?ins?|pin codes?))\b", re.I)
BLANK = re.compile(r"\[([^\[\]\n]+)\]")
_TEXT_ARGS = ("text", "body", "message", "content", "html_body", "body_html")


def is_work(ask: Any) -> bool:
    return isinstance(ask, dict) and ask.get("type") in WORK


def problems(value: Any, name: str = "asks", *, direct: bool = False) -> List[str]:
    """What breaks the declared structure of the typed field ([] when it holds)."""
    if not isinstance(value, list):
        return [f"{name} must be a list"]
    out: List[str] = []
    for i, row in enumerate(value):
        at = f"{name}[{i}]"
        if not isinstance(row, dict):
            out.append(f"{at} must be an object")
            continue
        out.extend(f"{at} has unknown field {k!r}" for k in row if k not in ASK_FIELDS)
        for k, spec in ASK_FIELDS.items():
            if k not in row:
                out.append(f"{at} lacks {k!r}")
            elif spec["type"] == "bool":
                if not isinstance(row[k], bool):
                    out.append(f"{at}.{k} must be true or false")
            elif not isinstance(row[k], str):
                out.append(f"{at}.{k} must be a string")
            elif spec.get("enum") and row[k].strip().lower() not in spec["enum"]:
                out.append(f"{at}.{k} must be one of {', '.join(spec['enum'])}")
            elif spec.get("filled") and not row[k].strip():
                out.append(f"{at}.{k} must not be empty")
    if direct and not value:
        out.append(f"{name} is empty though direct_ask is true: name what is asked")
    return out


def clean(value: Any) -> List[Dict[str, Any]]:
    """The asks as the code reads them. A secret is his to give whatever the row says of it."""
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in value if isinstance(value, list) else []:
        if problems([row]):
            continue
        ask = {"what": ownertext.one_line(row["what"], 300).rstrip("."), "type": row["type"].strip().lower(),
               "needs": ownertext.one_line(row["needs"], 100), "repo": row["repo"], "at": row["at"].strip()}
        secret = _SECRET.search(ask["what"])
        if ask["type"] == "deliver" and not ask["needs"] and secret:
            ask["needs"] = "the " + secret.group(1)
        mark = (ask["type"], ask["what"].casefold())
        if mark not in seen:
            seen.add(mark)
            out.append(ask)
    return out[:MAX_ASKS]


# -- each ask, its own task ------------------------------------------------------------------------------------

def reply_only(row: Dict[str, Any]) -> bool:
    """A reading that is only words back: a reply that carries neither work beside it nor the ask it answers."""
    return str(row.get("kind") or "").lower() in ("reply", "") and not row.get("action") and not row.get(ASK)


def _offers_reply(offer: Any) -> bool:
    from . import cardrules
    return not isinstance(offer, dict) or str(offer.get("kind") or "").lower() == "reply" or \
        cardrules.is_reply_action(offer.get("title") or "")


def _kind(d: Dict[str, Any], ask: Dict[str, Any], alone: bool) -> str:
    """The kind of prepared run an ask gets: an agent only for a change in a repository, the reading's own finishing
    write where it named one, else a run that does the work itself."""
    if ask["repo"]:
        return "fix" if d.get("kind") == "fix" else "agent"
    if alone and d.get("kind") in ("email", "rsvp", "submit", "post"):
        return str(d["kind"])
    return "other"


def _on_mail(d: Dict[str, Any], work: List[Dict[str, Any]]) -> Dict[str, Any]:
    """An email that asks for work, in the shape every email's work has: its reply, and beside it each thing to do
    (`action`, `actions`); what it asks to be handed is made first and the reply carries it (`ask`)."""
    out = {**d, "outcome": "card", "prepare": True, "direct_ask": True}
    todo = [a for a in work if a["type"] == "do"]
    give = [a for a in work if a["type"] == "deliver"]
    reads_reply = str(out.get("kind") or "").lower() in ("reply", "other", "")
    if todo and (reads_reply or len(todo) > 1):
        out["kind"] = "reply"
        named = [str(out.get("action") or "").strip()] if len(todo) == 1 and out.get("action") else []
        out["actions"] = named or [a["what"] for a in todo]
        out["action"] = out["actions"][0]
        out["action_repo"] = bool(out.get("action_repo")) or any(a["repo"] for a in todo)
        if not str(out.get("task") or "").strip():
            out["task"] = "Reply to the sender on the same thread"
    if give and reads_reply and not out.get("action"):
        out["kind"] = "reply"
        out[ASK] = {**give[0], "what": "; ".join(a["what"] for a in give),
                    "needs": ", ".join(a["needs"] for a in give if a["needs"])}
        out["task"] = out[ASK]["what"]
    elif give and reads_reply:
        # A reply beside something to do: it still carries what was asked for.
        out["task"] = "; ".join([a["what"] for a in give] + [str(out.get("task") or "")]).strip("; ")
    return out


def expand(source: str, d: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The decision on one item as the tasks its asks are: itself when nothing but words was asked, else one decision
    for each ask (its own key, record and run). The first keeps the item's own key and record. Only for what a person
    wrote (prepare.PERSON_SOURCES): his own systems ask nothing of anyone."""
    from . import prepare, replydraft
    item = d["item"]
    if isinstance(item.get(ONLY), list):
        d = {**d, "asks": item[ONLY], "item": {**{k: v for k, v in item.items() if k != ONLY},
                                                "key": str(item["key"]).split(MARK)[0]}}
        item = d["item"]
    found = clean(d.get("asks"))
    d = {**d, "asks": found}
    work = [a for a in found if is_work(a)]
    reminders = [a for a in found if a["type"] == "remind"]
    if source not in prepare.PERSON_SOURCES or not (work or reminders):
        return [d]
    mail = source in prepare.MAIL_SOURCES
    if not mail and replydraft.about_email(source, item, d.get("facts")):
        return [d]
    parts: List[Dict[str, Any]] = []
    if mail and (work or any(a["type"] == "words" for a in found)):
        parts.append(_on_mail(d, work) if work else d)
    elif work:
        for i, ask in enumerate(work):
            offer = d.get("offer") if len(work) == 1 and not _offers_reply(d.get("offer")) else None
            parts.append({**d, "outcome": "card", "prepare": True, "direct_ask": True, "work": True, "doable": True,
                          "kind": _kind(d, ask, len(found) == 1), "task": ask["what"], "action": "", ASK: ask,
                          "offer": offer, "open": d.get("open") if i == 0 else "new",
                          "todo": d["todo"] if d.get("todo") in ("owner", "bot") else "bot"})
    parts.extend({**d, "outcome": "remind", "prepare": False, "direct_ask": False, "offer": None, "todo": "none",
                  "kind": "", "task": "", "action": "", ASK: ask} for ask in reminders)
    for i, part in enumerate(parts):
        part[OF] = str(item.get("key"))
        if len(parts) > 1:
            part[PART] = [part[ASK]] if part.get(ASK) and not (mail and i == 0) else \
                [a for a in found if a["type"] != "remind"]
        if i:
            part.update(key=f"{part['key']}{MARK}{i + 1}", ref=f"{part['ref']}{MARK}{i + 1}")
    runs = [str(p["ref"]) for p in parts if p["outcome"] != "remind"]
    if len(runs) > 1:
        # Their results are one card (gate/resultjoin.py): he sent nothing twice, so he reads nothing twice.
        for part in parts:
            if part["outcome"] != "remind":
                part[PARTS] = runs
    if work and not mail and _offers_reply(d.get("offer")):
        logger.info("[arrive] %s: work was asked, so no reply stands in for it: %d task(s)", d["ref"], len(work))
    return parts


def enforce(source: str, d: Dict[str, Any], row: Dict[str, Any]) -> Dict[str, Any]:
    """The last word before a reading starts a run or a card: one that only replies, on a decision that says work was
    asked, is refused and made that work. Whatever path a reading came by, it passes here."""
    from . import prepare
    work = [a for a in clean(d.get("asks")) if is_work(a)]
    if not work or source not in prepare.PERSON_SOURCES or row.get("verdict") == "skip" or not reply_only(row):
        return row
    if row.get("action_dropped") and row.get("action_why") == NEEDS_HIM_WHY:
        return row          # it needs him in the room: his reply is all there is to prepare
    row = {k: v for k, v in row.items() if k not in ("action_dropped", "action_why")}
    logger.warning("[arrive] %s: a reply-only task was refused: %s was asked", d.get("ref"), work[0]["type"])
    return {**row, ASK: work[0], "task": work[0]["what"], "kind": "reply" if source in prepare.MAIL_SOURCES else "other"}


# -- the run of one ask ----------------------------------------------------------------------------------------

def prompt_text(ask: Dict[str, Any], *, owner: str, chat: str = "", mail: bool = False) -> str:
    """What the run of one ask is told, after everything a prepared run is told."""
    text = (
        "\nThis run is for ONE thing that was asked, the task above, and nothing else: anything else the messages ask is "
        "handled apart, so never do, cover or mention it. Do all of the work now, without asking: look up what it needs, "
        "write it, and for a file, a document or a deck call start_work (internal, it needs nobody's yes; its finished "
        "files come back to you). Then hold the ONE call that finishes it, with the finished work in it: ")
    if ask["type"] == "do":
        text += "the tool call that does exactly what was asked. "
    elif mail:
        text += "the reply on this thread carrying it, its files attached. "
    else:
        text += ("the message that hands it over" + (f", mcp__host__telegram_send with chat=\"{chat}\"" if chat else "") +
                 ". That tool carries text only: a file goes by the email tool of the same account to the person who asked, "
                 "or as the link to the document you saved. ")
    text += ("This replaces what is said above about start_agent: never hold a call that only asks leave to begin the "
             "work, offers it, or answers that it will be done. "
             "Never look up, open, fetch or print a key, a password, a token or any other secret, and never put one in a "
             "call. ")
    if ask.get("needs"):
        text += (f"Only {owner} has {ask['needs']}: unless his own change below gives it, hold the call exactly as it "
                 f"would go out with ONE blank in square brackets in its place, [{ask['needs']}], and say in state_why "
                 "that this is all it waits for.")
    return text


def _message(args: Any) -> str:
    args = args if isinstance(args, dict) else {}
    return "\n".join(str(args[k]) for k in _TEXT_ARGS if isinstance(args.get(k), str))


def refusal(prepared: Dict[str, Any], held: Dict[str, Any]) -> str:
    """Why the call held for one ask is not its finishing write, decided by code; "" when code finds nothing wrong."""
    ask = prepared.get(ASK)
    if not is_work(ask):
        return ""
    if str(held.get("tool") or "").rsplit("__", 1)[-1] == "start_agent" and not ask.get("repo"):
        return ("the call only asks leave to start the work: do the work now, with start_work for files, and hold the "
                "write that finishes it")
    if ask.get("needs") and not prepared.get("change") and ask["type"] == "deliver" and \
            not BLANK.search(_message(held.get("args"))):
        return (f"only the owner has {ask['needs']}: hold the message with one blank in square brackets, "
                f"[{ask['needs']}], and nothing looked up in its place")
    return ""


def waits_for_him(prepared: Dict[str, Any], held: Dict[str, Any]) -> bool:
    """The held message is whole but for the one thing only he has: right as it is, and no model is asked about it."""
    ask = prepared.get(ASK)
    return is_work(ask) and bool(ask.get("needs")) and len(BLANK.findall(_message(held.get("args")))) == 1


def unfilled(req: Any, confirm: Any = None) -> str:
    """What the message held for one ask still needs from him ("" when nothing): nothing with a blank goes out."""
    status = getattr(req, "status", None) or {}
    if not is_work((status.get("prepare") or {}).get(ASK)):
        return ""
    c = confirm if isinstance(confirm, dict) else status.get("confirm") or {}
    found = BLANK.findall(_message(c.get("args")))
    return ownertext.one_line(found[0], 100) if found else ""
