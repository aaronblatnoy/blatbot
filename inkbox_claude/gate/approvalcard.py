"""The card that asks the owner to approve a held write, as data, for the one builder of task cards (cardspec.task_card).

The owner, 2026-12-24: "for the approvals use the same format as for suggested, but obv the header would be differen.t"
and "i would also like an edit button fro approvals." So a held write's card has a suggested task's sections, in its
order (cardspec.task_sections):

    <bold>Approval needed: <what the call does, in plain words></bold>      (actions)
    ↩ <who> · <where> · <when>                                               (came_from: what set it off)

    <bold>Original email / message / event ...</bold>                        (when it rests on something that came in:
    its own header lines, then its own words, whole                           an arriving item, or the message that asked)

    <bold>I would send / merge / add / change ...</bold>                     (work: the held call itself, under the
    its header lines, then its content, whole, every piece labelled           write's own phrase, writekinds.WOULD)

    Note: ...                                                                (at most two)

    buttons: the write by its own name (an email's Send and Draft), Edit when the call has content to change
    (gate/heldedit.py), Skip, and More when the opened card shows more.

Behind More: an agent's whole brief, and any other long text the block shows as a short list (cardspec.rested), the
conversation the ask leans on, why its goal needs it and what its run did, the other write of the same
job, a script's whole text, and Always allow when it is offered. On a channel with no buttons those parts follow the card.

Everything is said by code from the held call, the request and the item: no model writes any of it, but the one sentence
that says what a short message was about (askcard.context_summary) and a browser step's phrase, both made once when the
card is first built and kept on the request."""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from . import channels, ownertext
from .writekinds import WOULD

logger = logging.getLogger(__name__)

FALLBACK_SOURCE = "Work prepared for you"
EVERYONE = "{who} and everyone on the email"
PARTIAL = "Could not be shown: the rest of the email"
REVISED = "Revised for the new messages"      # prepared again because more of the same conversation came in
Pairs = List[Tuple[str, str]]


def _one(value: Any) -> str:
    return ownertext.one_line(str(value or ""))


def _status(req: Any) -> Dict[str, Any]:
    return (getattr(req, "status", None) or {}) if req is not None else {}


def call_of(req: Any) -> Dict[str, Any]:
    """The call a request's approval card is about: its held call, else, for a message to someone else held on its way
    out (manager.hold_message), that message as the send it is. {} when it holds neither."""
    from . import outcomes
    status = _status(req)
    if (status.get("confirm") or {}).get("tool"):
        return dict(status["confirm"])
    held = status.get("held_message") or {}
    if not held:
        return {}
    args = {"to": str(held.get("label") or "someone"), "surface": str(held.get("mode") or ""),
            "text": str(held.get("text") or "")}
    if held.get("attachments"):
        args["files"] = [str(a) for a in held["attachments"]]
    return {"tool": outcomes.SEND_TOOL, "args": args, "kind": "send"}


# -- the action in the header ------------------------------------------------------------------------------------

def _about(lead: str, subject: str) -> str:
    """"<lead> about <subject>" when the whole of it keeps the header rule, "" when it does not: a subject is never cut
    in the header (it is whole in the block below), the header then names who it goes to."""
    from . import cardrules
    words = cardrules.bare_subject(subject).rstrip(".!?:;,").split()
    return f"{lead} about {' '.join(words)}" if words and len(lead.split()) + 1 + len(
        words) <= cardrules.HEADER_MAX_WORDS else ""


def _bare(headline: str) -> str:
    """A template's headline without its edit mark and its detail after the dash."""
    return headline.replace(" ✏️", "").partition(" — ")[0].strip()


def actions(req: Any, c: Dict[str, Any], d: Optional[Dict[str, Any]], manager: Any = None) -> List[str]:
    """What the held call does, in the imperative, best first: said by code from the call. The header is the first one
    that keeps the header rule (cardtemplates.task_header)."""
    from . import askcard, cardtemplates, heldcall, writekinds
    tool, args = str(c.get("tool") or ""), c.get("args") or {}
    d = d or {}
    kind = str(d.get("kind") or "")
    who = _one(askcard._unmark(d.get("who")))
    if kind == "email":
        name, subject = _one(d.get("to_name")) or who, _one(d.get("subject"))
        how = str(d.get("email_kind") or "new")
        if d.get("draft"):
            lead = f"Save a draft {'reply ' if how == 'reply' else ''}to {name}"
            return [_about(lead, subject), lead]
        if how == "reply":
            return [_about(f"Reply to {name}", subject), f"Reply to {name}"]
        if how == "forward":
            return [_about(f"Forward the email to {name}", subject), f"Forward the email to {name}"]
        new = channels.EMAIL.title.format(who=name)
        return [_about(new, subject), new]
    ch = _channel(tool, args, kind)
    said = "Post to {who}" if kind == "post" else ch.title if ch is not None else ""
    if said:
        # The second is what a send is always headed by when its recipient cannot be: never "Review this change".
        return [said.format(who=who), said.format(who="the chat it names"), said.format(who="").strip().removesuffix(" to")]
    if kind == "merge":
        repo, number = _pull(args)
        return [f"Merge pull request {number} into {repo}" if number else "", f"Merge the pull request in {repo}"]
    if not kind and _opens_pull(tool):
        repo = writekinds.pull_of(args)["repo"]
        return [f"Open a pull request in {repo}" if repo else "", "Open a pull request"]
    if kind == "agent":
        repo = _one(args.get("repo"))
        first = askcard.first_sentence(str(args.get("brief") or "")).rstrip(".")
        return [f"Start a coding agent on {repo}" if repo else "", f"Start work: {first}" if first else "",
                f"Start work: {_asked(req).rstrip('.')}", "Start a coding agent on this"]
    if kind in ("school", "submit"):
        work, course = _school(req, d)
        return [f"Submit {work} for {course}" if course else "", f"Submit {work}"]
    out: List[str] = []
    try:
        named, slots = askcard.template_slots(req, "", c, manager=manager)
        out = [_bare(x) for x in cardtemplates.fills(named, slots)] if named else []
    except Exception:  # noqa: BLE001 - the call is still named below
        logger.debug("[cards] #%s no headline for %s", getattr(req, "id", 0), tool, exc_info=True)
    if kind == "calendar" and cardtemplates.calendar_action(args, d, tool) in ("add", "invite"):
        out.append("Add an event to your calendar")
    if not kind and not cardtemplates.is_web(tool):
        told = heldcall.describe(tool, args, getattr(manager, "store", None), req, whole=True)
        first = _one(next(iter(told["lines"]), "")) if told["kind"] == "tool" else ""
        action = _one(told["action"])
        out = [first, action[:1].upper() + action[1:]] + out
        if told["kind"] == "command":
            out.append("Run a command on your Mac")
    return [x for x in out if x]


def _channel(tool: str, args: Dict[str, Any], kind: str) -> Optional[channels.Channel]:
    """The channel a held message goes out on (the one table, gate/channels.py); None for a call that is no message."""
    from . import askcard
    if kind not in askcard._MESSAGE_KINDS - {"email", "post"}:
        return None
    return channels.of_call(tool, args, kind) or channels.CHAT


def _opens_pull(tool: str) -> bool:
    from . import readycard
    return bool(readycard._OPEN_PR_RE.search(str(tool or "").rsplit("__", 1)[-1].lower()))


def _pull(args: Dict[str, Any]) -> Tuple[str, str]:
    """(the repository, the pull request's number) of a held merge."""
    from . import writekinds
    pull = writekinds.pull_of(args)
    return _one(pull["repo"]) or "the repository", pull["number"]


# A pull request's own title, words and base branch, read once when its merge card is first built and kept on the
# request, for a connection's merge whose call names only its number (request status).
PULL_KEY = "pull_read"
PULL_READ_S = 15.0


async def read_pull(manager: Any, req: Any, tool: str, args: Dict[str, Any]) -> None:
    """Read and keep what a held merge's pull request is, when its call does not say. A card is never held back for it."""
    from . import askcard, codework, writekinds
    if tool == codework.MERGE_TOOL or not writekinds.merges_pull(tool) or req is None or askcard._READ_ONLY.get():
        return
    pull, key = writekinds.pull_of(args), askcard.held_hash(tool, args)
    if not pull["number"] or pull["repo"].count("/") != 1 or (_status(req).get(PULL_KEY) or {}).get("call") == key:
        return
    import json
    try:
        code, out = await codework._gh(["pr", "view", pull["number"], "--repo", pull["repo"], "--json",
                                        "title,body,baseRefName"], timeout=PULL_READ_S)
        got = json.loads(out) if code == 0 else None
    except Exception as exc:  # noqa: BLE001 - the call's own values are still shown
        code, got = type(exc).__name__, None
    if not isinstance(got, dict):
        logger.info("[cards] #%s its pull request could not be read (%s)", getattr(req, "id", 0), code)
        return
    kept = {"call": key, "title": _one(got.get("title")), "body": str(got.get("body") or "")[:4000],
            "base": _one(got.get("baseRefName"))}
    if isinstance(getattr(req, "status", None), dict):
        req.status[PULL_KEY] = kept
    store = getattr(manager, "store", None)
    if store is not None and hasattr(store, "put_status"):
        try:
            store.put_status(int(req.id), PULL_KEY, kept)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[cards] #%s its pull request could not be kept (%s)", getattr(req, "id", 0), type(exc).__name__)


def _pull_said(text: str) -> str:
    """The first sentence of a pull request's own description, past its headings and marks."""
    from . import askcard
    for line in re.sub(r"<!--.*?-->", "", text, flags=re.S).splitlines():
        line = re.sub(r"[*_`]+", "", re.sub(r"^\s*(?:[-*+>]|\d+[.)])\s+", "", line)).strip()
        if line and not line.startswith(("#", "|", "---", "![", "```")) and len(line.split()) > 2:
            return askcard.first_sentence(line)
    return ""


def _school(req: Any, d: Dict[str, Any]) -> Tuple[str, str]:
    """(the work, its course) of a held submission."""
    item = (_status(req).get("prepare") or {}).get("item") or {}
    if d.get("kind") == "submit":
        course, _, work = str(d.get("who") or "").partition(", ")
        return _one(work) or "the assignment", _one(course)
    return _one((d.get("fields") or [""])[0]) or _one(item.get("title")) or "the assignment", _one(d.get("who"))


# -- what set it off ---------------------------------------------------------------------------------------------

def _surface(req: Any) -> str:
    """The surface a request was asked on, in words, for the source line of one asked outside a group."""
    from . import outcomes
    mode = str(getattr(req, "mode", "") or "").lower()
    return outcomes.SURFACE_WORDS.get(mode) or {"voice": "phone call", "console": "console"}.get(mode, "")


def came_from(req: Any, c: Dict[str, Any], manager: Any = None) -> Dict[str, Any]:
    """What set the held call off: {"source": who · where · when, "original": the thing that came in, as the card
    shows it (cardspec.ORIGINALS) or None, "rests_on": whether something came in, "missing", "notes", "talk": the
    conversation the ask leans on, opened}."""
    from .. import telegram
    from . import askcard, cardspec, channels, prepare, readycard
    status = _status(req)
    p = status.get("prepare") or {}
    item = p.get("item") or {}
    feed = str(status.get("feed_source") or "")
    try:
        trig = askcard.trigger(req, manager) or {}
    except Exception:  # noqa: BLE001 - a card is never held back for its trigger
        logger.debug("[cards] #%s no trigger", getattr(req, "id", 0), exc_info=True)
        trig = {}
    mark, who, when = askcard._trigger_source(trig) if trig else ("", "", "")
    words = str(trig.get("words") or "").strip()
    where = _one(trig.get("chat"))
    out: Dict[str, Any] = {"source": "", "original": None, "rests_on": False, "missing": "", "notes": [], "talk": ""}
    pieces = [who, where, when]
    if trig.get("exchange"):
        out["talk"] = telegram.visible(askcard._exchange_lines(trig))
        said = askcard.context_summary(req, trig)
        if said:
            out["notes"].append(_one(said))
    fact = {"from": who or prepare.item_who(item, feed) if item else who, "when": item.get("when"),
            "subject": item.get("subject") or item.get("title")}
    if feed == prepare.HANDOFF_SOURCE:
        pieces = ["Coding run", when]
        if words:
            out["original"] = {"kind": "item", "lines": [("Source", "Coding run"), ("Date", when)], "body": words, "link": ""}
    elif mark == "🎯" or feed == prepare.GOAL_SOURCE:
        pieces = ["Goal", _one(words), when]           # a goal says what it is: nothing came in
    elif mark == "⏰":
        pieces = ["Schedule", who, when]
    elif item and feed in prepare.CHAT_SOURCES:
        out["rests_on"] = True
        place = where or cardspec._system_of(feed) or "a chat"
        pieces = [who, place, when]
        if words:
            out["original"] = cardspec.chat_original(channels.of(feed, item), [{"sender": who, "when": when, "text": words}])
    elif feed in prepare.MAIL_SOURCES and (item or p.get("email")):
        out["rests_on"] = True
        pieces = [who, "email", when]
        out["original"], partial = _email(req, p, item, feed, fact)
        if partial:
            out["notes"].append(PARTIAL)
        out["missing"] = str((readycard.original_of(req) or {}).get("missing") or "it was not kept")
    elif feed == "coursework":
        due = askcard.when_text(item.get("due_date") or item.get("when") or "")
        pieces = [_one(item.get("course_name") or item.get("detail")), f"due {due}" if due else ""]
        out["original"] = cardspec.original_of(feed, item, readycard.original_of(req), fact,
                                               link_=readycard.email_link_of(item))
    elif item:
        out["rests_on"] = True
        pieces = [who, cardspec._system_of(feed) or feed.replace("_", " "), when]
        out["original"] = cardspec.original_of(feed, item, readycard.original_of(req),
                                               {**fact, "says": prepare.item_words(item, feed)})
        out["missing"] = "it was not kept"
    elif trig:
        # The message that asked for it, his own or someone else's.
        place = where or _surface(req)
        pieces = [who, place, when]
        if words:
            ch = channels.of(mode=getattr(req, "mode", ""))
            out["original"] = _asked_by_email(req, who, when, words) if ch is channels.EMAIL else \
                cardspec.chat_original(ch, [{"sender": who, "when": when, "text": words}])
    out["source"] = " · ".join(dict.fromkeys(_one(x) for x in pieces if _one(x)))
    return out


def _asked_by_email(req: Any, who: str, when: str, words: str) -> Dict[str, Any]:
    """An email sent to the assistant that asked for this, from what its request keeps of it."""
    from inkbox_claude import instance
    from . import channels
    values = {"From": who, "To": f"{instance.ASSISTANT} <{instance.ASSISTANT_EMAIL}>", "Date": when,
              "Subject": _one(getattr(req, "subject", ""))}
    return {"kind": "email", "channel": channels.EMAIL.key, "body": words, "link": "",
            "lines": [(h, values[h]) for h in channels.EMAIL.original if values.get(h)]}


def _email(req: Any, p: Dict[str, Any], item: Dict[str, Any], feed: str, fact: Dict[str, Any]
           ) -> Tuple[Optional[Dict[str, Any]], bool]:
    """(the email the work was prepared for, as it was kept on the request; whether only a part of it was)."""
    from . import cardspec, emailcard, originals, readycard
    link = readycard.email_link_of(item)
    kept = p.get("email") or {}
    if str(kept.get("body") or "").strip():
        msg = emailcard.message(frm=kept.get("from") or None, to=kept.get("to") or None, cc=kept.get("cc") or None,
                                date=kept.get("when") or item.get("when") or "",
                                subject=kept.get("subject") or item.get("subject") or item.get("title") or "",
                                body=kept.get("body"))
        att = {"kind": "original", "of": "email", "email": originals.with_recipient(msg, feed, item)}
        return cardspec.original_of(feed, item, att, fact, link_=link), False
    att = readycard.original_of(req)
    if att and not att.get("missing"):
        if isinstance(att.get("email"), dict):
            att = {**att, "email": originals.with_recipient(att["email"], feed, item)}
        return cardspec.original_of(feed, item, att, fact, link_=link), False
    gist = str(item.get("gist") or "").strip()
    if not gist:
        return None, False
    return cardspec.original_of(feed, item, None, {**fact, "says": gist}, link_=link), True


# -- what the held call would do ---------------------------------------------------------------------------------

def _files(req: Any, c: Dict[str, Any], manager: Any = None) -> List[str]:
    """The name of every file the call carries, one for each (gate/sentmedia.py): one kept under an identifier is named
    by what it was shown with, never by an ending alone."""
    from . import prepare, sentmedia
    entries = prepare.attachments_of(c.get("args") or {})
    return [ownertext.one_line(n) for n in sentmedia.names(entries, getattr(manager, "store", None))]


def _email_work(req: Any, c: Dict[str, Any], d: Dict[str, Any], manager: Any) -> Dict[str, Any]:
    from . import askcard, emailcard
    # The account it goes out from is on the held call; a caller may hand the call over without it.
    kept = (_status(req).get("confirm") or {}).get("args") or {}
    args = {**{k: kept[k] for k in ("user_google_email",) if kept.get(k)}, **(c.get("args") or {})}
    body = askcard.email_body(askcard._unmark(d.get("content") or ""))
    msg = emailcard.from_call(args)
    named = {a.casefold(): n for n, a in askcard._addresses(args.get("to") or args.get("recipients") or args.get(
        "to_email")) if n and a}

    def people(value: Any) -> str:
        out = []
        for name, addr in askcard._addresses(value):
            name = name or named.get(addr.casefold(), "")
            if not name and addr and manager is not None and hasattr(getattr(manager, "store", None), "name_for_email"):
                try:
                    name = manager.store.name_for_email(addr) or ""
                except Exception:  # noqa: BLE001 - the address alone is shown
                    name = ""
            out.append(f"{name} <{addr}>" if name and addr and "@" not in name else name or addr)
        return ", ".join(x for x in out if x)
    to = people(args.get("to") or args.get("recipients") or args.get("to_email"))
    if not to:
        # A reply whose recipients the mail tool fills in from the thread.
        who = _one(d.get("to_name")) or _one(d.get("who"))
        to = EVERYONE.format(who=who) if str(d.get("recipients") or "").startswith("reply all") else who
    elif "," not in to and "<" not in to and _one(d.get("to_name")) and "@" not in str(d.get("to_name")):
        to = f"{_one(d['to_name'])} <{to}>" if "@" in to else to
    lines = [("From", emailcard.people(msg.get("from") or [])), ("To", to), ("Cc", people(args.get("cc"))),
             ("Bcc", people(args.get("bcc"))), ("Subject", _one(d.get("subject")))]
    if d.get("draft"):
        return {"heading": WOULD["save"], "lines": lines, "words": "Message", "text": body or "(no text)"}
    return {"heading": WOULD["reply" if d.get("email_kind") == "reply" else "message"], "lines": lines,
            "body": body or "(no text)"}


def work(req: Any, c: Dict[str, Any], d: Optional[Dict[str, Any]], manager: Any = None, *, phrase: str = ""
         ) -> Dict[str, Any]:
    """The held call as the card's work block: {"heading": the write's own phrase, "lines": its header lines, "body":
    its content under the block's label, else "items": labelled lines and "words" / "text": a value of several lines
    under its own label}."""
    from . import agentmodel, askcard, cardspec, cardtemplates, heldcall, hosttools, writekinds
    tool, args = str(c.get("tool") or ""), c.get("args") or {}
    d = d or {}
    kind = str(d.get("kind") or "")
    who = _one(askcard._unmark(d.get("who")))
    content = askcard._unmark(str(d.get("content") or "")).strip()
    fields = [_one(askcard._unmark(f)) for f in d.get("fields") or [] if str(f or "").strip()]
    if kind == "email":
        return _email_work(req, c, d, manager)
    if kind == "post":
        lines = [("To", who or "the discussion"), ("Subject", next(iter(fields), ""))]
        return {"heading": WOULD["post"], "lines": lines, "body": askcard.email_body(content) or "(no text)"}
    if kind in askcard._MESSAGE_KINDS or kind == "reaction":
        ch = _channel(tool, args, kind)
        return {"heading": WOULD["message"], "lines": [("To", who or "not named"), (
            "On", ch.shown_on if ch is not None else "")],
                "body": askcard.email_body(content) or "(no text)"}
    if kind == "merge":
        return _merge(req, tool, args)
    if kind == "agent":
        model = agentmodel.mark(args.get("model")).strip(" ·")
        return {"heading": WOULD["start"], "lines": [("Repository", _one(args.get("repo"))), ("Model", model)],
                "body": askcard.email_body(content) or _asked(req), "outline": args.get("outline")}
    if kind == "calendar":
        return _event(req, args, d, tool)
    if kind in ("school", "submit"):
        return _submission(req, args, d, content)
    if kind == "kept text":
        return {"heading": WOULD["share"], "lines": [], "items": [f"What: {_one(content)}"]}
    if kind == "goal":
        items = [f if cardspec._LABELLED_RE.match(f) else f"Detail: {f}" for f in fields]
        return {"heading": WOULD["change"], "lines": [], "items": items + ([f"What: {_one(content)}"] if content else [])}
    if kind == "message delete":
        return {"heading": WOULD["delete"], "lines": [], "items": [f"What: Delete {who}"] + [f"Message: {f}" for f in fields]}
    label = askcard.action_verb(req, held=True, call=c)
    heading = cardspec.phrase_of(writekinds.of_call(tool, args, str(c.get("kind") or "")), label)
    if cardtemplates.is_web(tool) or heldcall.is_script(tool, args) or heldcall.is_command(tool) or \
            tool == hosttools.MAC_SHELL_TOOL:
        heading = WOULD["run"]
    if cardtemplates.is_web(tool):
        step = _bare(cardtemplates.web_headline(tool, args)) or "Take the next step on the page"
        return {"heading": heading, "lines": [], "items": [f"What: {step}"] + ([f"Detail: {_one(phrase)}"]
                                                                               if _one(phrase) else [])}
    if kind and str(_status(req).get("feed_source") or "") != "handoff":
        # A change told by its own describer (a group's photo): what it changes, then the file it puts there.
        items = [f"What: Change {who}"] + [f"Detail: {f[:1].upper() + f[1:]}" for f in fields]
        return {"heading": heading, "lines": [], "items": items}
    return _by_phrase(req, c, heading, manager)


def _asked(req: Any) -> str:
    """The work a request is for, in its own words, for an agent held with no brief."""
    from . import askcard
    try:
        said = str((askcard.trigger(req) or {}).get("words") or "")
    except Exception:  # noqa: BLE001 - its name stands in
        said = ""
    return said or _one(getattr(req, "summary", "")) or "the work asked for"


def _merge_words(req: Any, args: Dict[str, Any]) -> Tuple[str, str]:
    """(what the pull request changes, what merging it does), as the merge card has always said them."""
    from . import askcard
    code = _status(req).get("code") or {}
    said = _one(args.get("summary")) or askcard.first_sentence(code.get("change")) or _one(getattr(req, "summary", ""))
    said = said[:1].upper() + said[1:]
    if said and said[-1] not in ".!?":
        said += "."
    return said, "puts this on the main branch" + (", then deploys it." if args.get("deploy")
                                                   else ". Nothing is deployed by it.")


def _merge(req: Any, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """A held merge: the repository, the pull request by its number and title, how it is merged and what it changes."""
    from . import askcard, codework, writekinds
    repo, number = _pull(args)
    said, does = _merge_words(req, args)
    out = {"heading": WOULD["merge"], "lines": [("Repository", repo), ("Pull request", number)], "body": said,
           "items": [f"Merging it: {does}"], "link": str(args.get("pr") or "") if number else ""}
    if tool == codework.MERGE_TOOL:
        return out
    pull = writekinds.pull_of(args)
    kept = _status(req).get(PULL_KEY) or {}
    kept = kept if kept.get("call") == askcard.held_hash(tool, args) else {}
    title = kept.get("title") or _one(args.get("commit_title"))
    what = _one(_pull_said(str(kept.get("body") or "")) or args.get("commit_message")) or title or said
    what = what[:1].upper() + what[1:] or "Not said by the pull request"
    into = f"puts this on the {kept['base']} branch." if kept.get("base") else "puts this on the branch it was opened against."
    return {**out, "lines": [("Repository", repo), ("Pull request", number), ("Title", title), ("Method", pull["method"])],
            "body": what if what[-1] in ".!?" else what + ".", "items": [f"Merging it: {into}"], "link": pull["url"]}


# The names a send's or a post's arguments give who it goes to and its words, for a tool no layout knows.
_TO_KEYS = ("to", "recipients", "recipient", "to_email", "emails", "email", "phone", "phone_number", "to_number", "chat",
            "channel", "conversation", "person", "name")
_WORDS_KEYS = ("text", "message", "body", "content", "comment", "comment_content", "caption", "commentary", "question",
               "reply")


def _said_to_someone(tool: str, args: Dict[str, Any], heading: str) -> Optional[Dict[str, Any]]:
    """A send or a post by a tool no layout knows, from its own arguments; None when they do not say who it goes to (a
    post: the site it goes on) or its words."""
    from . import askcard, cardids, cardtemplates
    words = next((str(args[k]) for k in _WORDS_KEYS if isinstance(args.get(k), str) and args[k].strip()), "")
    ch = channels.of_call(tool, args) if heading == WOULD["message"] else None
    place = (ch.shown_on if ch is not None else "") or cardtemplates.connection_title(tool)
    to = ""
    for key in _TO_KEYS:
        value = args.get(key)
        if value and isinstance(value, (str, list)) and not cardids.opaque(value, key):
            to = _one(askcard._names(value))
            if to and not cardids.find(to):
                break
            to = ""
    if heading == WOULD["post"]:
        to = to or place
    if not to or not words:
        return None
    lines = [("To", to), ("On", place if place != to else ""), ("Subject", _one(args.get("subject") or args.get("title")))]
    return {"heading": heading, "lines": lines, "body": askcard.email_body(words)}


def _by_phrase(req: Any, c: Dict[str, Any], heading: str, manager: Any) -> Dict[str, Any]:
    """A call no layout knows, under its write's phrase when its arguments carry what that phrase's block always shows
    (cardspec.PRODUCTS), else as a change said in labelled lines: never a block without its own lines."""
    from . import agentmodel, askcard, cardspec, cardtemplates, writekinds
    tool, args = str(c.get("tool") or ""), c.get("args") or {}
    spec = cardspec.PRODUCTS.get(heading) or {}
    if _opens_pull(tool):
        repo = writekinds.pull_of(args)["repo"]
        branch, base = _one(args.get("head")), _one(args.get("base"))
        pairs = [("What", f"Open a pull request in {repo}" if repo else "Open a pull request"), ("Title", _one(args.get("title"))),
                 ("Branch", f"{branch} → {base}" if branch and base else branch), ("Description", _one(args.get("body")))]
        return {"heading": WOULD["change"], "lines": [], "items": [f"{n}: {v}" for n, v in pairs if v]}
    if heading in (WOULD["message"], WOULD["post"]):
        made = _said_to_someone(tool, args, heading)
        if made is not None:
            return made
    if heading == WOULD["start"]:
        brief = next((str(args[k]) for k in ("brief", "task", "prompt", "instructions", "work", "description")
                      if isinstance(args.get(k), str) and args[k].strip()), "")
        if brief:
            return {"heading": heading, "lines": [("Repository", _one(args.get("repo"))),
                                                  ("Model", agentmodel.mark(args.get("model")).strip(" ·"))],
                    "body": askcard.email_body(brief), "outline": args.get("outline")}
    if heading == WOULD["submit"]:
        return {**_listed(req, c, heading, manager), "lines": [("On", cardtemplates.connection_title(tool) or "the site")]}
    return _listed(req, c, WOULD["change"] if spec.get("must") or spec.get("words") else heading, manager)


def _event(req: Any, args: Dict[str, Any], d: Dict[str, Any], tool: str) -> Dict[str, Any]:
    from . import askcard, cardtemplates
    title = _one(d.get("title"))
    does = cardtemplates.calendar_action(args, d, tool)
    known = _one(next(iter(d.get("when") or []), ""))
    if does == "cancel":
        return {"heading": WOULD["delete"], "lines": [], "items": [f"Event: {title or 'an event on your calendar'}"] +
                ([f"When: {known}"] if known else [])}
    if does == "answer":
        word = next((f.partition(": ")[2] for f in d.get("fields") or [] if str(f).startswith("answer: ")), "answer")
        items = [f"Event: {title or 'the invite'}", f"Your answer: {word}"]
        return {"heading": WOULD["change"], "lines": [], "items": items + ([f"From: {_one(d['person'])}"] if d.get("person")
                                                                           else [])}
    when = askcard._span(args.get("start_time") or args.get("startTime") or args.get("start"),
                         args.get("end_time") or args.get("endTime") or args.get("end")) or known
    meet = next((f.partition(": ")[2] for f in d.get("fields") or [] if str(f).startswith("Meet: ")), "")
    guests = ", ".join(f"{n} <{a}>" if n and a and n != a else n or a for n, a in askcard._addresses(
        args.get("attendees") or args.get("attendee_emails")))
    lines = [("Event", title or "(no title)"), ("When", when), ("Where", _one(args.get("location"))), ("Guests", guests),
             ("Meet", meet)]
    note = str(d.get("content") or "").strip()
    if does == "change":
        # Only what the call sets: the event as it will be, never a claim about what it was.
        return {"heading": WOULD["change"], "lines": [], "items": [f"{n}: {v}" for n, v in lines if v],
                "words": "Description", "text": note}
    return {"heading": WOULD["create"], "lines": lines, "body": note}


def _submission(req: Any, args: Dict[str, Any], d: Dict[str, Any], content: str) -> Dict[str, Any]:
    from . import askcard
    work_, course = _school(req, d)
    fields = [str(f) for f in d.get("fields") or []]
    due = next((f[4:] for f in fields if f.startswith("due ")), "")
    item = (_status(req).get("prepare") or {}).get("item") or {}
    due = due or askcard.when_text(item.get("due_date") or "")
    rest = [f[:1].upper() + f[1:] for f in fields[1:] if not re.match(r"^(?:due |files?:)", f)]
    items = [f"Detail: {_one(f)}" for f in rest] if d.get("kind") == "school" else []
    words = "Answers" if args.get("answers") else "Comment"
    if not items and not content and not _files(req, {"args": args}):
        items = ["Files: none named by the call"]
    out = {"heading": WOULD["submit"], "lines": [("Course", course), ("Assignment", work_), ("Due", _one(due)),
                                                 ("On", "the course site")], "items": items}
    if content:
        out.update(words=words, text=content)
    return out


def _words_left_out(args: Dict[str, Any], lines: List[str]) -> List[str]:
    """The words of a call that its plain inputs leave out because an identifier stands inside them, as labelled lines
    (the identifier is said in words where the card is made): he never approves words the card does not show."""
    from . import cardids, heldcall
    return [f"{heldcall.arg_label(k)}: {_one(v)}" for k, v in args.items() if isinstance(v, str) and " " in v.strip()
            and k not in heldcall._HIDDEN_ARGS and cardids.find(_one(v))
            and not any(x.startswith(f"{heldcall.arg_label(k)}: ") for x in lines)]


def _listed(req: Any, c: Dict[str, Any], heading: str, manager: Any) -> Dict[str, Any]:
    """A call no layout knows: what it does, what it acts on by name and the inputs that change what happens, said by
    code from the call (gate/heldcall.py), what the run does next, then the run's own why in one sentence."""
    from . import askcard, cardspec, heldcall
    tool, args = str(c.get("tool") or ""), c.get("args") or {}
    d = heldcall.describe(tool, args, getattr(manager, "store", None), req, whole=True)
    lines = [str(x).strip() for x in d["lines"] if str(x or "").strip()]
    out: Dict[str, Any] = {"heading": heading, "lines": []}
    if d["kind"] in ("followup", "command") and lines and cardspec._LABELLED_RE.match(lines[0]):
        items = [x if cardspec._LABELLED_RE.match(x) else f"Detail: {x}" for x in lines]
    elif d["kind"] == "script":
        items, section = [f"What: {_one(lines[0])}"], "Reads"
        for x in lines[1:]:
            if x.endswith(":"):
                section = x[:-1]
            else:
                items.append(f"{section}: {_one(x)}" if x != "Changes nothing" else "Changes: nothing")
    else:
        items = cardspec.write_lines([_one(x) for x in lines])
        items += _words_left_out(args, items)
    then = heldcall.then_line(req)
    why = askcard.first_sentence(_one(c.get("why")))
    why = re.sub(r"\s*Nothing has happened yet\.?\s*$", "", why).strip()
    out["items"] = items + [x for x in (then, f"Why: {why}" if why else "") if x]
    return out


def _product(req: Any, made: Dict[str, Any]) -> Dict[str, Any]:
    """The work block as cardspec.task_card takes it."""
    out = {"heading": made["heading"], "lines": [(n, v) for n, v in made.get("lines") or [] if str(v or "").strip()],
           "body": str(made.get("body") or ""), "items": [x for x in made.get("items") or [] if x]}
    if str(made.get("text") or "").strip():
        out["words"], out["text"] = made.get("words") or "Text", str(made["text"])
    for key in ("link", "outline"):
        if made.get(key):
            out[key] = made[key]
    return out


def product(req: Any, c: Dict[str, Any], d: Optional[Dict[str, Any]], manager: Any = None) -> Dict[str, Any]:
    return _product(req, work(req, c, d, manager))


# -- the call itself, when no layout of it keeps the rules ---------------------------------------------------------

def plain_call(req: Any, c: Dict[str, Any], manager: Any = None) -> Dict[str, Any]:
    """What a held call does, read from the call alone: {"actions": what names it, best first, "lines": what it does and
    its arguments as labelled lines (never an identifier, a hash or JSON), "files": the names of the files it carries}.
    Each part is worked out on its own, so one that cannot be read never takes the others with it."""
    from . import askcard, cardspec, heldcall, prepare, writekinds
    tool, args = str(c.get("tool") or ""), c.get("args") or {}
    said: Dict[str, Any] = {}
    try:
        said = heldcall.call_said(tool, args, req, whole=True)
    except Exception:  # noqa: BLE001 - the tool's own name is still said
        logger.warning("[cards] #%s its held call could not be read", getattr(req, "id", 0), exc_info=True)
    try:
        title = heldcall.title_of(tool)
    except Exception:  # noqa: BLE001
        title = ""
    does = _one(said.get("sentence")) or _one(title) or "Make the change this request asked for"
    try:
        named = [a for a in actions(req, c, askcard.describe(req, tool, args, manager=manager, about=c.get("about")),
                                    manager) if a]
    except Exception:  # noqa: BLE001 - the tool's own name says it
        named = []
    does = next(iter(named), does)
    lines, actions_ = [f"What: {does}"], named + [does]
    ch = channels.of_call(tool, args) if writekinds.of_call(tool, args, str(c.get("kind") or "")) == "send" else None
    if ch is not None and ch.shown_on:
        lines.append(f"On: {ch.shown_on}")
        args = {k: v for k, v in args.items() if k != "surface"}
        said = {**said, "inputs": [x for x in said.get("inputs") or [] if not str(x).startswith("Surface: ")]}
    if writekinds.merges_pull(tool):
        pull = writekinds.pull_of(args)
        actions_ = [f"Merge pull request {pull['number']} into {pull['repo']}"] * bool(pull["number"] and pull["repo"]) + \
            actions_
        lines = [f"{n}: {v}" for n, v in (("What", "Merge a pull request"), ("Repository", pull["repo"]),
                                          ("Pull request", f"Number {pull['number']}" if pull["number"] else ""),
                                          ("Method", pull["method"]), ("Summary", _one(args.get("commit_title") or args.get(
                                              "summary")))) if v]
    else:
        lines += [f"Item: {_one(x)}" for x in said.get("things") or []]
        lines += [x if cardspec._LABELLED_RE.match(x) else f"Detail: {x}" for x in map(_one, said.get("inputs") or []) if x]
        lines += _words_left_out(args, lines)
    try:
        files = [ownertext.one_line(n) for n in prepare.attachment_names(args)]
    except Exception:  # noqa: BLE001
        files = []
    return {"actions": actions_, "lines": lines, "files": files}


# -- the card ----------------------------------------------------------------------------------------------------

def _writes(req: Any, rid: int, c: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The write's own buttons: the write by its name, an email's Draft beside its Send, and on a merge what stands in
    its way (Update and merge, Capture proof: askcard.merge_buttons)."""
    from . import askcard, cardtemplates
    row = [{"text": askcard.action_verb(req, held=True, call=c), "callback_data": f"ask:{rid}:yes"}]
    if askcard.offers_draft(req) and row[0]["text"] != cardtemplates.DRAFT:
        row.append({"text": cardtemplates.DRAFT, "callback_data": f"ask:{rid}:draft"})
    return [{"label": b["text"], "data": b["callback_data"], "own": True}
            for r in askcard.merge_buttons(req, rid, [row]) for b in r]


def _behind(req: Any, c: Dict[str, Any], came: Dict[str, Any], manager: Any, extra_why: str) -> Pairs:
    """What only the opened card shows, each under its label."""
    from .. import telegram
    from . import askcard, heldcall
    out: Pairs = []
    if came["talk"]:
        out.append(("Conversation", came["talk"]))
    if heldcall.is_script(str(c.get("tool") or ""), c.get("args") or {}):
        out.append(("Script", heldcall.whole_text(str(c["tool"]), c.get("args") or {}, req)))
    out += [(n, telegram.visible(v)) for n, v in askcard.goal_parts(req, manager)]
    if extra_why:
        out.append(("Related", _one(askcard._unmark(ownertext.scrub(extra_why)))))
    return [(n, v) for n, v in out if v.strip()]


def data(req: Any, confirm: Optional[Dict[str, Any]] = None, manager: Any = None, where: str = "telegram", *,
         phrase: str = "", extra_why: str = "") -> Dict[str, Any]:
    """The record of a held write's card, for the one builder (cardspec.task_card). `confirm`: the held call when it is
    not the request's own (a preview); `phrase`: a browser step's sentence; `extra_why`: the other write of one job."""
    from . import askcard, cardspec, cardtemplates, draftcopy, heldedit
    status = _status(req)
    c = dict(confirm or call_of(req))
    tool, args = str(c.get("tool") or ""), c.get("args") or {}
    d = askcard.describe(req, tool, args, manager=manager, about=c.get("about"))
    rid = int(getattr(req, "id", 0) or 0)
    came = came_from(req, c, manager)
    if not phrase and cardtemplates.is_web(tool):
        phrase = askcard.stored_summary(req, askcard.PHRASE_SLOT, askcard.held_hash(tool, args))
        phrase = askcard.would_sentence(phrase)
    made = work(req, c, d, manager, phrase=phrase)
    notes: List[str] = []
    if str((d or {}).get("kind") or "") == "merge":
        notes += askcard.merge_lines(req)
    change = heldedit.last_change(req)
    if change:
        notes.append(cardspec.YOUR_CHANGE.format(words=change))
    elif isinstance(status.get("prepare"), dict) and status["prepare"].get("revised"):
        notes.append(REVISED)
    notes += came["notes"]
    if draftcopy.saved(req):
        notes.append(draftcopy.MARK)
    source = came["source"]
    if not source:
        # Nothing that can be shown set it off: the run's own reason says why.
        why = _one(askcard.whole_sentences(askcard._unmark(ownertext.scrub(c.get("why") or "")), askcard.WHY_LIMIT))
        if why and d is not None:
            notes.append(why)
        source = FALLBACK_SOURCE
    edit = heldedit.can_edit(req, tool, args, d)
    from . import ownchat
    return {"to_himself": ownchat.held_message_to_him(manager, req) if status.get("held_message")
            else ownchat.only_him(manager, req, tool, args),
            "unasked_reaction": ownchat.is_reaction(tool) and not ownchat.asked_for_reaction(req),
            "kind": cardspec.HELD, "rid": rid, "actions": actions(req, c, d, manager), "source": source,
            "original": came["original"], "rests_on": came["rests_on"] or came["original"] is not None,
            "missing": came["missing"], "done": False, "product": _product(req, made), "will_do": [],
            "notes": notes, "files": _files(req, c, manager), "writes": _writes(req, rid, c),
            "edit": edit, "behind": _behind(req, c, came, manager, extra_why or str(
                (status.get("prepare") or {}).get("sibling_why") or "")),
            "settled": str(getattr(req, "state", "") or "") == "drafted" and bool(status.get("drafted")),
            "call": {"tool": tool, "args": args}, "quiet": askcard._READ_ONLY.get()}
