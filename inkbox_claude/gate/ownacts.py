"""What the owner did himself on the connections other than mail, read only where an open item asks about it.

gate/outside.py settles open work from facts, one rule per kind of fact. His sent mail arrives by itself (a watched
source). For everything else the open item already names the exact thing to look at, so this source (OWN_ACTS_SOURCE, a
timer the scheduler owns) looks at that thing and nothing else: with nothing open, nothing is read.

One probe per kind of reference (PROBES), each answering with a fact or None:

* chat: the direct chat an item came from. His own message there after it, with nobody writing after him. A group is
  left out: its messages do not say which one he was answering, so that is never an exact fact.
* event: an event he was to create (held on a card): one with the same title and start on that calendar, created by that
  account. An invitation he was to answer: the answer the calendar itself records for him.
* pr: the pull request a merge card holds, or a review asked of him: GitHub says it is merged or closed.
* coursework: an assignment on his list: the course site has a submission of his on record.

A probe that cannot read raises; the poll says so and is tried again, and nothing is settled from it.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import mailthread

logger = logging.getLogger(__name__)

PR_URL = re.compile(r"^https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)$")
ANSWERED = {"accepted": "accepted", "declined": "declined", "tentative": "answered maybe to"}


class Refused(Exception):
    """The connection answered, and does not let this account see the thing (a course that is over). Trying again
    changes nothing, so it is told in an answer but is no failure of the timer."""


Call = Callable[[str, Dict[str, Any]], Awaitable[str]]


# -- what an open item names -----------------------------------------------------------------------------------------

def item_ref(source: str, item: Any, kind: str = "") -> Optional[Dict[str, Any]]:
    """The exact thing an item of a watched source names, or None: a direct chat, an invitation, a review."""
    from . import prepare
    if not isinstance(item, dict):
        return None
    key = str(item.get("key") or "")
    at = mailthread.epoch(item.get("when"))
    if source in prepare.CHAT_SOURCES:
        chat, _, last = key.rpartition(":")
        if not re.fullmatch(r"\d+", chat) or not at:        # a group's id is negative: not an exact fact
            return None
        return {"kind": "chat", "app": "telegram", "chat": chat, "after": int(last.split("-")[-1] or 0), "at": at}
    if source == "mac_messages" and key.startswith("mac:") and at:
        chat = key[len("mac:"):].rsplit(":", 1)[0]
        return {"kind": "chat", "app": "imessage", "chat": chat, "after": 0, "at": at}
    if source == "calendar" and kind == "rsvp":
        parts = key.split(":")
        if len(parts) >= 4:                                  # server:calendar:event:version
            return {"kind": "event", "do": "answer", "server": parts[0], "calendar": ":".join(parts[1:-2]),
                    "event": parts[-2], "at": at}
    if source == "github_reviews":
        m = re.search(r"repos/([\w.-]+/[\w.-]+)\D+(\d+)", str(item.get("detail") or ""))
        if m:
            return {"kind": "pr", "do": "review", "pr": f"https://github.com/{m.group(1)}/pull/{m.group(2)}", "at": at}
    return None


def held_ref(req: Any) -> Optional[Dict[str, Any]]:
    """The exact thing the write a request holds for his yes would do, when he could have done it himself."""
    from . import codework
    st = getattr(req, "status", None) or {}
    c = st.get("confirm") if isinstance(st.get("confirm"), dict) else {}
    tool, args = str(c.get("tool") or ""), c.get("args") if isinstance(c.get("args"), dict) else {}
    at = float(getattr(req, "created_at", 0) or 0)
    if tool == codework.MERGE_TOOL and PR_URL.match(str(args.get("pr") or "")):
        return {"kind": "pr", "do": "merge", "pr": str(args["pr"]), "at": at, "deploy": bool(args.get("deploy"))}
    if tool.endswith("__manage_event") and tool.count("__") == 2:
        base = {"kind": "event", "server": tool.split("__")[1], "calendar": str(args.get("calendar_id") or "primary"),
                "at": at}
        action = str(args.get("action") or "").lower()
        if action in ("rsvp", "respond") and args.get("event_id"):
            return {**base, "do": "answer", "event": str(args["event_id"])}
        start = mailthread.epoch(args.get("start_time"))
        has_zone = re.search(r"(?:Z|[+-]\d\d:?\d\d)$", str(args.get("start_time") or ""))
        if action == "create" and args.get("summary") and start and has_zone:
            return {**base, "do": "create", "title": str(args["summary"]), "start": start}
    return None


def coursework_ref(entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The assignment a coursework to-do stands for."""
    key = str(entry.get("source_key") or "")
    m = re.fullmatch(r"school:assignment:(\[.*\])", key)
    try:
        ids = json.loads(m.group(1)) if m else []
    except ValueError:
        ids = []
    return {"kind": "coursework", "course": str(ids[0]), "assignment": str(ids[1]), "row": key[len("school:"):],
            "at": float(entry.get("created_at") or 0)} if len(ids) == 2 and all(ids) else None


# -- looking at it ---------------------------------------------------------------------------------------------------

async def _telegram(ref: Dict[str, Any]) -> List[Dict[str, Any]]:
    from .. import accountledger
    if not accountledger.enabled():
        return []
    rows = await accountledger.SubprocessReader().live(int(ref["chat"]), ref["after"], 60, since=ref["at"])
    return [{"id": str(m["id"]), "at": float(m["at"]), "mine": m.get("out") is True, "name": m.get("sender_name") or "",
             "says": str(m.get("text") or m.get("media") or "")} for m in rows]


async def _imessage(ref: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The Mac link's listing names each chat's newest message only: enough, since nobody may have written after his."""
    import asyncio
    from . import feedspecs, hosttools, macmessages
    if not hosttools.mac_messages_enabled():
        return []
    res = await asyncio.to_thread(macmessages.request, "chats", {"limit": 50})
    if not res.get("ok"):
        raise ValueError("the Mac link did not answer")
    text, me = str(res.get("text") or ""), macmessages.owner_name() + ":"
    for block in re.split(r"(?m)^(?=- )", text):
        for row in feedspecs.mac_chats(block):
            if row["id"] != ref["chat"] or re.search(r"(?m)^  with:", block):    # several people: not an exact fact
                continue
            at, last = feedspecs.epoch(row["when"]), row["last"].strip()
            return [{"id": str(int(at)), "at": at, "mine": last.startswith(me), "name": row["title"],
                     "says": last[len(me):].strip() if last.startswith(me) else last}] if at and last else []
    return []


async def chat(ref: Dict[str, Any], call: Call) -> Optional[Dict[str, Any]]:
    rows = sorted(await (_telegram if ref["app"] == "telegram" else _imessage)(ref), key=lambda r: r["at"])
    # Minutes only, on the Mac: his message must be plainly later than the one he answers.
    later = [r for r in rows if r["at"] > ref["at"] + (60 if ref["app"] == "imessage" else 0)]
    if not later or not later[-1]["mine"]:
        return None                         # nothing of his, or somebody wrote after him
    mine = [r for r in later if r["mine"]]
    last = mine[-1]
    return {"act": "chat_reply", "id": f"{ref['app']}:{ref['chat']}:{last['id']}", "app": ref["app"], "at": last["at"],
            "says": "\n".join(r["says"] for r in mine)[-3000:], "to": [], "cc": [], "subject": "", "files": [],
            "thread": [{"name": r["name"], "from": "", "says": mailthread.clip(r["says"], 3000), "at": r["at"], "draft": False}
                       for r in later if not r["mine"]]}


def _events(text: str) -> List[Dict[str, str]]:
    """Each event of a detailed calendar read: its title line and its fields."""
    out = []
    text = str(text or "")
    for block in re.split(r"(?m)^(?=- \")", text)[1:] or re.split(r"(?m)^(?=Event Details:)", text)[1:]:
        head = re.match(r'- "(?P<title>.*)" \(Starts: (?P<start>[^\s,)]+)', block)
        fields = {k.lower(): v.strip() for k, v in re.findall(r"(?m)^\s*-?\s*([A-Z][A-Za-z ]+):[ \t]*(.*)$", block)}
        out.append({"title": head.group("title") if head else fields.get("title", ""),
                    "start": head.group("start") if head else (fields.get("starts", "").split() or [""])[0], "block": block, **{
                        k: v for k, v in fields.items() if k not in ("title", "start", "block")}})
    return out


async def event(ref: Dict[str, Any], call: Call) -> Optional[Dict[str, Any]]:
    from datetime import datetime, timedelta, timezone
    from . import feeds, outside
    account = dict(feeds.accounts(calendar=True)) | dict(outside.mailboxes())
    mine = str(account.get(ref["server"]) or "").lower()
    if not mine:
        return None
    args: Dict[str, Any] = {"user_google_email": account[ref["server"]], "calendar_id": ref["calendar"],
                            "detailed": True}
    fact = {"act": "event", "server": ref["server"], "at": time.time()}
    if ref["do"] == "answer":
        got = _events(await call(f"mcp__{ref['server']}__get_events", {**args, "event_id": ref["event"]}))
        said = re.findall(re.escape(mine) + r"\s*:\s*(accepted|declined|tentative|needsAction)\b",
                          got[0]["block"], re.I) if len(got) == 1 else []
        word = ANSWERED.get(said[0].lower()) if len(said) == 1 else None
        return {**fact, "id": f"event:{ref['server']}:{ref['event']}:{word}", "event": ref["event"],
                "line": f"You already {word} this invitation."} if word else None
    start = datetime.fromtimestamp(ref["start"], timezone.utc)
    got = _events(await call(f"mcp__{ref['server']}__get_events", {
        **args, "time_min": (start - timedelta(minutes=1)).isoformat(),
        "time_max": (start + timedelta(minutes=1)).isoformat(), "max_results": 50}))
    same = [e for e in got if " ".join(e["title"].split()).casefold() == " ".join(ref["title"].split()).casefold()
            and mailthread.epoch(e["start"]) == ref["start"] and mine in str(e.get("creator") or "").lower()]
    return {**fact, "id": f"event:{ref['server']}:{same[0]['title']}:{int(ref['start'])}", "event": "",
            "title": ref["title"], "start": ref["start"], "line": "Already on your calendar."} if len(same) == 1 else None


async def pr(ref: Dict[str, Any], call: Call) -> Optional[Dict[str, Any]]:
    from . import codework
    code, out = await codework._gh(["pr", "view", ref["pr"], "--json", "state"], timeout=30)
    if code != 0:
        raise ValueError("GitHub did not answer")
    state = str(json.loads(out or "{}").get("state") or "").upper()
    if state not in ("MERGED", "CLOSED"):
        return None
    return {"act": "pr", "id": f"pr:{ref['pr']}:{state}", "pr": ref["pr"], "state": state, "at": time.time(),
            "line": f"The pull request is already {state.lower()}."}


async def coursework(ref: Dict[str, Any], call: Call) -> Optional[Dict[str, Any]]:
    from . import schoolwork
    text = await call(schoolwork.SUBMISSIONS_TOOL, {"course": ref["course"], "assignment": ref["assignment"]})
    if '"permission_denied"' in text:
        raise Refused()
    got = schoolwork.submitted_in(text)
    if got is None:
        raise ValueError("the submissions could not be read")
    return {"act": "submission", "id": f"submission:{ref['row']}", "row": ref["row"], "at": time.time(),
            "line": "Already submitted on the course site."} if got else None


PROBES = {"chat": chat, "event": event, "pr": pr, "coursework": coursework}


async def look(open_units: List[Dict[str, Any]], call: Call) -> Dict[str, Any]:
    """Every exact thing the open items name, looked at once: {"facts": [...], "failed": [kinds that could not be
    read], "broken": whether any of those could answer another time}. One failure never hides the others."""
    refs: Dict[str, Dict[str, Any]] = {}
    for u in open_units:
        for ref in u["refs"]:
            if ref["kind"] in PROBES:
                refs.setdefault(json.dumps(ref, sort_keys=True, default=str), ref)
    facts, failed, broken = [], [], False
    for ref in refs.values():
        try:
            fact = await PROBES[ref["kind"]](ref, call)
        except Exception as exc:  # noqa: BLE001 - said by the caller; nothing is settled from it
            logger.warning("[outside] a %s could not be checked (%s)", ref["kind"], type(exc).__name__)
            failed.append(ref["kind"])
            broken = broken or not isinstance(exc, Refused)
            continue
        if fact:
            facts.append({**fact, "ref": ref})
    return {"facts": facts, "failed": sorted(set(failed)), "broken": broken}
