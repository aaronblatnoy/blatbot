"""A write he approved that fails is said to him, in the chat he is in, straight away, with the next step as buttons.

The miss (2026-12-19). He answered an open merge card with a typed yes; the held merge ran and the code host refused
it, because the branch conflicts with the default branch. The request ended failed and the card's outcome was
written into the card in place (an edit: no new message, nothing to notice), the direct-message floor had already
said "Got it. I'll come back to you on this", and nothing came back. 45 minutes later the change was still not merged
and he had been told nothing.

So, at the one place an approved held call is carried out and its outcome recorded (manager.perform_confirmed), a
call that fails is said here, once:

* `text`: a card of the "fix" kind when it has a next step, else "result" (gate/cardspec.py: a header, no quoted block,
  no file, no identifier, one message). Its header says what it is about and what happened ("The merge you approved
  did not go through"); its lines say what was tried ("Tried: merge the PR adding ... in owner/repo") and why, in
  plain words taken from the tool's own error ("Why: the change conflicts with what is now on the default branch, so
  it cannot be merged as it is"), then the pull request's address when there is one.
* `buttons`: where a next step exists. For a merge refused for a conflict: Update and merge (a code session brings
  that branch up to date with the default branch, resolves the conflicts, and the merge follows; his press is the
  approval of exactly that work, gate/codework.py update_and_merge) and Skip. Each press is an answer event in the
  inbox like any other card answer (gate/cardanswer.py, gate/followbuttons.py): nothing is carried out by the button.
* `say`: sends it once per attempt (KEY on the request), on the chat the request concerns (ownerroute, `about`), with
  the request named in the send's meta (failure_request_id), so the floor under his message knows the outcome was
  said (gate/dmfloor.py) and says nothing more.

Branches that already say their own failure keep doing so and are not doubled (`owns_its_failure`): a goal's step
(its goal speaks), the quiz and assignment submits (their result page), and an agent run (its result goes out with
its files).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

KEY = "failure_said"            # on the request's status once its failure was said (cleared when it is tried again)
CONFLICT = "merge_conflict"     # on the request's status: the merge was refused because the branch conflicts
CALL = "failed_call"            # on the request's status: the approved call that failed (its own status replaced it)
UPDATE_LABEL = "Update and merge"
SKIP_LABEL = "Skip"

_CONFLICT_RE = re.compile(r"\bnot mergeable\b|cannot be cleanly created|merge conflict|\bconflict(?:s|ing)?\b", re.I)
_TOOL_RE = re.compile(r"\bmcp__[\w-]+__[\w-]+\b")
_URL_RE = re.compile(r"https?://\S+")
_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")
REASON_MAX = 220


def _merge(call: Dict[str, Any]) -> bool:
    from . import codework
    return str((call or {}).get("tool") or "") == codework.MERGE_TOOL


def _send(call: Dict[str, Any]) -> bool:
    from . import outcomes
    return str((call or {}).get("tool") or "") == outcomes.SEND_TOOL or str((call or {}).get("kind") or "") == "send"


def conflict(call: Dict[str, Any], status: Dict[str, Any]) -> bool:
    """A merge the code host refused because the branch conflicts with its default branch."""
    if not _merge(call):
        return False
    said = " ".join(str((status or {}).get(k) or "") for k in ("error", "raw", "summary"))
    return "but the deploy failed" not in said and bool(_CONFLICT_RE.search(said))


def owns_its_failure(req: Any, call: Dict[str, Any], *, agent: bool = False) -> bool:
    """Branches of perform_confirmed that already tell him their own failure in a message of their own."""
    from . import schoolwork
    status = getattr(req, "status", None) or {}
    if agent or status.get("goal_event"):
        return True
    tool = str((call or {}).get("tool") or "")
    if tool == schoolwork.SUBMIT_TOOL:
        return True
    return bool(call.get("prepared")) and tool.endswith("__bs_submit_assignment") and \
        status.get("feed_source") == "coursework"


def header(call: Dict[str, Any]) -> str:
    """What it is about and what happened, in a short phrase (gate/cardrules.py)."""
    if _merge(call):
        return "The merge you approved did not go through"
    if _send(call):
        return "The message you approved was not sent"
    return "The change you approved did not go through"


def tried(req: Any, call: Dict[str, Any], store: Any = None) -> str:
    """What was tried, in plain words: the held call said by code from its own arguments."""
    args = (call or {}).get("args") or {}
    if _merge(call):
        slug = str(args.get("repo") or "")
        summary = " ".join(str(args.get("summary") or "").split()).rstrip(".")
        return " ".join(x for x in ("Merge", f"“{summary}”" if summary else "the PR", f"in {slug}" if slug else "") if x)
    try:
        from . import heldcall
        lines = heldcall.describe(str(call.get("tool") or ""), args, store, req).get("lines") or []
        if lines and str(lines[0]).strip():
            return " ".join(str(lines[0]).split()).rstrip(".")
    except Exception:  # noqa: BLE001 - said by the request's own name instead
        logger.debug("[failed write] #%s the call could not be described", getattr(req, "id", "?"), exc_info=True)
    from . import wording
    return wording.work_name(str(getattr(req, "summary", "") or ""), 10)


def reason(call: Dict[str, Any], status: Dict[str, Any]) -> str:
    """Why it failed, in plain words from the tool's own error; never a raw dump, a tool name or an address."""
    status = status or {}
    if conflict(call, status):
        return "the change conflicts with what is now on the default branch, so it cannot be merged as it is"
    said = str(status.get("error") or status.get("summary") or "")
    said = re.sub(r"^\s*Not merged:\s*", "", said)
    said = _URL_RE.sub("", _TOOL_RE.sub("", said))
    said = re.sub(r"^[\sXx✗×!:-]+(?=[A-Z])", "", said)            # the code host's own failure mark ("X Pull ...")
    said = re.sub(r"^\s*(?:error|failed)\s*:\s*", "", said, flags=re.I)
    said = " ".join(said.split()).strip(" .:;-")
    if said:
        kept = ""
        for sentence in _SENTENCE_RE.split(said):
            if kept and len(kept) + len(sentence) + 1 > REASON_MAX:
                break
            kept = f"{kept} {sentence}".strip()
        said = kept[:REASON_MAX].rstrip(" .,;:")
    if not said:
        from . import wording
        said = wording.failure_in_words(status)
    return said[:1].lower() + said[1:] if said[:2] != said[:2].upper() else said


def buttons(req: Any, call: Dict[str, Any], status: Dict[str, Any]) -> List[List[Dict[str, str]]]:
    """The next step, when one exists, as buttons: for a merge refused for a conflict, Update and merge and Skip."""
    from . import codework
    if conflict(call, status):
        return [[{"text": UPDATE_LABEL, "callback_data": codework.UPDATE_DATA.format(int(req.id))},
                 {"text": SKIP_LABEL, "callback_data": codework.SKIP_DATA.format(int(req.id))}]]
    return []


def text(req: Any, call: Dict[str, Any], status: Dict[str, Any], store: Any = None) -> str:
    from . import ownertext
    facts = [("Tried", tried(req, call, store)), ("Why", reason(call, status))]
    link = str(((call or {}).get("args") or {}).get("pr") or "") if _merge(call) else ""
    return ownertext.compose("failed", header(call), facts=facts + [("Link", link)])


async def say(manager: Any, req: Any, call: Dict[str, Any], status: Dict[str, Any]) -> bool:
    """Tell him the approved write failed: once per attempt, on the chat the request concerns. True when said."""
    try:
        fresh = manager.store.get_request(int(req.id)) or req
        record = dict(fresh.status or {})
        if record.get(KEY):
            return False
        message = text(fresh, call, status, manager.store)
        rows = buttons(fresh, call, status)
        record[KEY] = True
        # The call's own result replaced the request's status (perform_confirmed): what failed, and the change it
        # belongs to, are kept beside it, so its next step (Update and merge) knows exactly what to work on.
        record[CALL] = {"tool": str(call.get("tool") or ""), "kind": str(call.get("kind") or ""),
                        "args": dict(call.get("args") or {})}
        original = getattr(req, "status", None) or {}
        if original.get("code") and not record.get("code"):
            record["code"] = dict(original["code"])
        if rows:
            record[CONFLICT] = True
        manager.store.set_state(int(req.id), fresh.state, status=record)
        logger.warning("[failed write] #%s the approved %s failed; telling him", req.id,
                       str(call.get("kind") or call.get("tool") or "call"))
        # A reply to what he approved, on the chat it concerns, with a sound; laid out here, so sent as built.
        await manager.send_to_approver(message, kind="reply", exact=True, about=fresh, buttons=rows or None, card_kind="write failed",
                                       quiet=False, extra_meta={"failure_request_id": int(req.id)})
        return True
    except Exception:  # noqa: BLE001 - the request's own record still says it failed
        logger.exception("[failed write] #%s the failure could not be said", getattr(req, "id", "?"))
        return False
