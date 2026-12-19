"""What a run prepared from an arriving email may use beyond its mailbox: the systems the work it asks for needs, as
far as the person who sent it may use them.

The owner, 2026-12-18, about a card for an email that asked for work a tool of the assistant's does (a title changed
on a website) and that came without that write: "what happened to the suggested writes? that's a must have." A run
prepared from an arriving email had that mailbox's scopes and memory, stored files and the web (prepare.scopes_for),
so it could not hold the site's own call: the work's button was the generic hand-off to an agent at best.

An email is written by someone else, and the run reads it before the owner has seen anything (and it reads the web).
So the run's access is never widened by what an email SAYS. It is widened only by WHO sent it, under the rules that
person's requests are held to everywhere else (manager.GateSession: trust, own_access; scopes.free_for_anyone;
OWNER_ONLY_SCOPES). No second access model:

* who sent it (`sender_of`): the From address. An automated sender (peopleindex.is_automated_email) or no address is
  nobody. One of his own addresses (originals.owner_addresses: the instance's accounts and mailboxes and the email
  contacts on his own people record) is the owner. Anyone else is resolved exactly as an email to the assistant's
  own address is: a GateSession in email mode, whose trust() is store.trust_for on the address; no person, or two
  people, is nobody (not on record).
* what the work needs (`needed`): the scope decision a chat request gets (GateSession.jev_scopes, strict: the scope
  tree on the work's words), on the work the one decision on the item named (its action, else the task of work that
  is not a plain reply). A plain reply needs only the mailbox: nothing is asked. Words that may concern patient
  information are never sent to the decision (arrive._withheld's rule): nothing is added.
* what is added (`work_scopes`): the scopes the mailbox gives stay as they are. To them goes the part of what the work
  needs that the sender may use: for the owner's own address all of it; for a person with roles what their roles and
  the public set allow (own_access "inside", exactly as if they had asked in chat); for a person whose roles carry
  nothing, an unknown or automated sender, nothing at all (not even the public set). Never an owner-only,
  explicit-only or no-automatic scope, nor the assistant's own settings, for anyone, his own address included: none
  of them can be used by a prepared run anyway (permhook refuses the host's tools in prepared work, and the
  executor drops the owner-gated tools from every run he did not ask for himself).
* nothing is written: every write the run makes is held (permhook, work done first) and goes on the email's one card
  as its button; the press rule for sends (gate/sendpress.py) is untouched.
* the record: the request keeps what was needed, what was added and for whom (KEY), and one log line says it:
  "[arrive] <ref>: work scopes <list> for <who>" or "[arrive] <ref>: no work scopes: <why>".
* a later message in the same thread from anyone else takes the added scopes away again before the work is prepared
  again with it (`keep_on_fold`): a stranger's reply-all never runs on the first sender's access.
"""
from __future__ import annotations

import logging
from email.utils import parseaddr
from typing import Any, Dict, List, Optional

from . import ownertext

logger = logging.getLogger(__name__)

KEY = "work_scopes"              # prepare status: what the work needed, what was added, for whom, why not
OWNER = "the owner's own address"
NOT_ON_RECORD = "sender not on record"
AUTOMATED = "an automated sender"
NO_ADDRESS = "no sender address"
NO_JUDGMENT = "the scope decision is not available"
NOTHING_MORE = "the work needs nothing beyond the mailbox"
WITHHELD = "its words may concern patient information, so they are not sent to the scope decision"
ROLES_SHORT = "{who}'s roles do not let them {what}"
# The card's one line when the work's button is the generic hand-off because nothing could be added (cardspec
# NOTE_STARTS carries its opening).
ON_START = "The work it asks for goes to an agent on Start: {why}"
ON_START_OPENING = ON_START.split("{", 1)[0].rstrip()


def _never() -> set:
    """Scopes never added to a prepared mail run, whoever sent the email."""
    from .scopes import BLATBOT_ADMIN_SCOPE, EXPLICIT_ONLY_SCOPES, NO_AUTOMATIC_SCOPES, OWNER_ONLY_SCOPES
    return set(OWNER_ONLY_SCOPES) | set(EXPLICIT_ONLY_SCOPES) | set(NO_AUTOMATIC_SCOPES) | {BLATBOT_ADMIN_SCOPE}


def _addable(scope: str, base: List[str]) -> bool:
    from .scopes import SCOPES
    return scope in SCOPES and scope not in base and scope not in _never() and not scope.startswith("vault:")


def address_of(text: Any) -> str:
    _name, addr = parseaddr(str(text or ""))
    addr = addr.strip().lower()
    return addr if "@" in addr else ""


def work_words(row: Dict[str, Any]) -> str:
    """The work the one decision on the item named: its action (the work an email asks for beside the reply), else
    the task of work that is not a plain reply. "" for a plain reply: it needs only the mailbox."""
    action = " ".join(str(row.get("action") or "").split())
    if action:
        return action
    if str(row.get("kind") or "") in ("reply", ""):
        return ""
    return " ".join(str(row.get("task") or "").split())


def _session(manager: Any, address: str) -> Any:
    """The sender as an email to the assistant's own address would make them: a GateSession in email mode. Email is
    never the approver's verified channel (GateSession.is_approver), so this can only ever be held to their roles."""
    from .manager import GateSession
    s = GateSession(f"mailwork:{address}", manager)
    s.mode = "email"
    s.reply_meta = {"sender": address}
    return s


def sender_of(manager: Any, source: str, item: Dict[str, Any]) -> Dict[str, Any]:
    """Who sent an arriving email: {"kind": "owner" | "person" | "nobody", "address", "who" (what the record and the log
    say), "person", "role", "session" (a person's)}."""
    from . import originals, peopleindex
    addr = address_of(item.get("detail") or item.get("from") or item.get("sender"))
    if not addr:
        return {"kind": "nobody", "address": "", "who": NO_ADDRESS}
    if peopleindex.is_automated_email(addr):
        return {"kind": "nobody", "address": addr, "who": AUTOMATED}
    try:
        mine = originals.owner_addresses(manager.store)
    except Exception:  # noqa: BLE001 - his addresses unreadable: nobody is taken for him
        logger.warning("[arrive] his own addresses could not be read", exc_info=True)
        mine = set()
    if addr in mine:
        return {"kind": "owner", "address": addr, "who": OWNER}
    s = _session(manager, addr)
    trust = s.trust()
    person = ownertext.one_line(str(trust.get("person") or ""), 80)
    if not person:
        return {"kind": "nobody", "address": addr, "who": NOT_ON_RECORD}
    role = ownertext.one_line(str(trust.get("role") or ""), 80)
    return {"kind": "person", "address": addr, "who": f"{person} ({role})" if role else person,
            "person": person, "role": role, "session": s}


async def needed(manager: Any, session: Any, words: str, base: List[str]) -> Dict[str, Any]:
    """What the work needs, by the scope decision a chat request gets (GateSession.jev_scopes, strict), and what this
    sender may use of it (GateSession.own_access): {"judged": the scopes the decision named, "access": own_access}."""
    from .router import RouterOutput, RouterRequest
    from .scopes import SCOPES
    start = [s for s in base if s in SCOPES] or ["web"]
    out = RouterOutput(request=RouterRequest(prompt=words, summary=ownertext.one_line(words, 200), scopes=start))
    await session.jev_scopes(out, strict=True)
    judged = [s for s in (session._judged_scopes or []) if s in SCOPES]
    return {"judged": judged, "access": session.own_access(out.request.scopes)}


def _labels(scopes: List[str]) -> str:
    from .scopes import LABELS
    words = [str(LABELS.get(s) or s.replace("_", " ")) for s in scopes]
    return " or ".join(dict.fromkeys(words))


async def work_scopes(manager: Any, source: str, item: Dict[str, Any], row: Dict[str, Any], base: List[str], *,
                      ref: str = "") -> Dict[str, Any]:
    """The scopes added to the run prepared from an arriving email, and the record of why: {"sender", "who",
    "needed", "added", "left_out", "not_added"}. {} when the email asks only for a reply."""
    words = work_words(row)
    if not words:
        return {}
    ref = ref or str(item.get("key") or "")
    who = sender_of(manager, source, item)
    rec: Dict[str, Any] = {"sender": who["address"], "who": who["who"], "needed": [], "added": [], "left_out": [],
                           "not_added": ""}

    def nothing(why: str) -> Dict[str, Any]:
        rec["not_added"] = why
        logger.info("[arrive] %s: no work scopes: %s", ref, why)
        return rec

    if who["kind"] == "nobody":
        return nothing(who["who"])
    if getattr(manager, "task_picker", None) is None:
        return nothing(NO_JUDGMENT)
    from . import episodes
    if episodes.phi(" ".join([words] + [str(item.get(k) or "") for k in ("title", "subject", "gist", "detail")])):
        # The rule every Jev call that reads his material follows (arrive._withheld): never sent to the decision.
        return nothing(WITHHELD)
    session = who.get("session") or _session(manager, who["address"] or "owner")
    try:
        got = await needed(manager, session, words, list(base))
    except Exception as exc:  # noqa: BLE001 - no decision: the run is as it was
        logger.warning("[arrive] %s: the scope decision failed (%s)", ref, type(exc).__name__)
        return nothing(NO_JUDGMENT)
    want = [s for s in got["judged"] if _addable(s, list(base))]
    rec["needed"] = want
    if not want:
        return nothing(NOTHING_MORE)
    if who["kind"] == "owner":
        added = list(want)
    else:
        access = got["access"]
        inside = set(access.get("inside") or []) if access.get("allowed") else set()
        added = [s for s in want if s in inside]
    rec["added"] = added
    rec["left_out"] = [s for s in want if s not in added]
    if not added:
        return nothing(ROLES_SHORT.format(who=who.get("person") or who["who"], what=_labels(rec["left_out"])))
    logger.info("[arrive] %s: work scopes %s for %s%s", ref, ", ".join(added), who["who"],
                f" (left out: {', '.join(rec['left_out'])})" if rec["left_out"] else "")
    return rec


# -- the card ----------------------------------------------------------------------------------------------------

def card_note(prepared: Dict[str, Any], tools: List[str]) -> str:
    """The card's one line when the work's write on it is the generic hand-off (start_agent) because nothing could be
    added for its sender; "" otherwise."""
    from .workactions import START_AGENT
    rec = (prepared or {}).get(KEY)
    rec = rec if isinstance(rec, dict) else {}
    why = str(rec.get("not_added") or "")
    if rec.get("added") or not why or why in (NOTHING_MORE, NO_JUDGMENT, WITHHELD):
        return ""
    if START_AGENT not in [str(t or "") for t in tools or []]:
        return ""
    return ON_START.format(why=ownertext.one_line(why, 140).rstrip("."))


# -- a later message in the same thread ------------------------------------------------------------------------

def senders(source: str, item: Dict[str, Any]) -> List[str]:
    """Every address among the item's messages (a thread's later messages fold into one item, prepare.merge_items)."""
    from . import prepare
    out = [address_of(m.get("sender")) for m in prepare._messages(source, item)]
    first = address_of(item.get("detail") or item.get("from") or item.get("sender"))
    return list(dict.fromkeys([a for a in [first] + out if a] or [""]))


def keep_on_fold(manager: Any, req: Any, p: Dict[str, Any], source: str) -> bool:
    """Before the work is prepared again with later messages (prepare.fold, prepare.finish): the scopes added for the
    first sender stay only while every message in it is from that same address; otherwise they are taken off the
    request and the record says why. Returns whether they were taken off."""
    rec = p.get(KEY) if isinstance(p.get(KEY), dict) else {}
    added = list(rec.get("added") or [])
    if not added:
        return False
    found = senders(source, p.get("item") or {})
    if found == [str(rec.get("sender") or "")]:
        return False
    fresh = manager.store.get_request(int(req.id)) or req
    kept = [s for s in (fresh.scopes or []) if s not in added]
    manager.store.set_scopes(int(req.id), kept)
    req.scopes = kept
    p[KEY] = {**rec, "added": [], "withdrawn": added, "not_added": "a later message in the thread is from someone else"}
    ref = str((p.get("arrive") or {}).get("ref") or (p.get("item") or {}).get("key") or req.id)
    logger.info("[arrive] %s: work scopes withdrawn (%s): a later message in the thread is from someone else", ref,
                ", ".join(added))
    return True
