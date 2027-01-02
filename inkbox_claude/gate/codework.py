"""Code changes asked for in conversation: the work is done first, only the merge waits for the owner.

Someone asks, in any chat, for a change that lives in code: an app's member list, a page's wording,
a setting, a bug. The run calls change_code with the change and (if it knows it) the repo:

* The gateway finds the repo among everything the owner's GitHub account reaches (his own repos and every
  org he belongs to), by name, so a wrong owner guess still lands on the right repo. Patient-data
  orgs and repos are never touched.
* A coding agent (devwork.run in "pr" mode: Claude Code in a fresh worktree on the server, inside
  its own tmux session named for the request, e.g. blatbot-code-931, that the owner can attach to)
  finds where the thing lives, makes and tests the change, pushes a branch and opens a PR. It never
  merges.
* When the PR is open, the request is parked with exactly one held call, the merge, and the owner gets
  one first-person ask in his own thread: "I would merge the PR adding ... in owner/repo." with the
  link and "#N yes / no / edit: what to change". His yes merges it once (which is also the deploy
  for repos that deploy from their default branch); "edit: ..." revises the same PR and asks again.
* When the coding agent finds the change is not code (a row in a database, an entry in a member or
  access list, a role, a setting) or belongs in another repo, that finding is the next step of the
  same work, never a failure message: it is saved as a learned note on the app and carried on to
  the right repo or to a held data change on one of Blatbot's connections (handoff.py). Before a
  coding agent starts on an access or sign-in change, the app's notes are read, so a change already
  known to be data goes straight to the held data change.

Who may start one: the owner himself, anywhere; or someone whose role holds a code scope whose
`repo_owners` (scopes.yaml) cover the repo's owner. Either way the merge waits for the owner.
"""
from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME, private  # noqa: F401
import asyncio
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import devwork
from . import results

logger = logging.getLogger(__name__)

CHANGE_TOOL = "mcp__host__change_code"
MERGE_TOOL = "mcp__host__merge_pr"
ALL = ("*",)

CHANGE_DESCRIPTION = (
    f"Make a change that lives in code, in any GitHub repo {_OWNER_FIRST}'s account reaches (his own repos and every "
    "org he belongs to): an app's member or allow list, a page's text, a setting, a bug fix, a feature. A "
    "coding agent clones the repo, finds where the thing lives, makes and tests the change and opens a PR; "
    f"the merge is held for {_OWNER_FIRST}'s yes. Use it whenever someone asks for such a change (or {_OWNER_FIRST} confirms "
    "someone's ask); never answer that you lack access or that someone else should do it. Give the repo "
    "as owner/name or just its name if you know it, and the change with every detail from the "
    "conversation (names, emails, handles, exact wording).")
CHANGE_SCHEMA = {"type": "object", "required": ["change"], "properties": {
    "repo": {"type": "string", "description": "owner/name, or just the repo or app name; the gateway finds it"},
    "change": {"type": "string", "description": "the complete change with every detail from the conversation"}},
    "additionalProperties": False}

GUIDANCE = (
    f"CODE CHANGES: you can change code in any repo {_OWNER_FIRST}'s GitHub reaches with change_code. When someone asks "
    "for something that lives in an app, a website, a repo, a member or allow list, a config or a bug, gather "
    "the details from the conversation and your other tools (a person's email, their GitHub handle, the exact "
    "wording), then call change_code once. Never say you lack access to a repo or org, never tell anyone to do "
    "it themselves or that someone with repo access should, and never ask where it lives: the coding agent "
    "finds that in the repo. When the change turns out to be data (a list entry, a database row, a role), "
    "change_code still carries it on to a held data change. After change_code, end with one short line that "
    f"it is being made and {_OWNER_FIRST} will get one ask to approve it. When {_OWNER_FIRST}'s own message asks for "
    "the change, call change_code straight away: never ask him whether to make it, only the merge waits for "
    "his yes.")


def guidance(store: Any = None) -> str:
    """GUIDANCE, then what earlier coding runs found about where things are decided."""
    if store is None:
        return GUIDANCE
    from . import handoff
    known = handoff.guidance_lines(store)
    return GUIDANCE + ("\n" + known if known else "")

# Patient-data owners and repo names are never cloned, changed or merged. The generic words stay here;
# the practice's own account names and words come from the instance's private file and are added.
_PATIENT_OWNERS = set(private("codework", "patient_owners", []))
_PHI_NAME = re.compile("|".join(["derm", *private("codework", "patient_words", []), "rcm", "billing", "advancedmd",
                                 "availity", r"\bfax", "patient", "claims", "insurance", "eligib"]),
                       re.I)
# A repo whose name carries this word is changed only when the message names it (empty: none is guarded).
_GUARDED_WORD = private("codework", "guarded_word", "")

_REPO_CACHE_S = 600.0
_cache: Dict[str, Tuple[float, Any]] = {}
_tasks: Dict[int, "asyncio.Task[Any]"] = {}

# ---------------------------------------------------------------------------
# who may start one
# ---------------------------------------------------------------------------

def _registry() -> Dict[str, Dict[str, Any]]:
    from .scopes import _load_registry_scopes
    return _load_registry_scopes()


def _role_scopes(manager: Any, req: Any) -> List[str]:
    try:
        session = manager.get(req.chat_id)
        handles = session.handles() if session._sender() == req.sender else [req.sender]
    except Exception:
        handles = [req.sender]
    try:
        return list(manager.store.trust_for(handles).get("scopes") or [])
    except Exception:
        return []


def reach(manager: Any, req: Any, from_owner: bool = False) -> Optional[Tuple[str, ...]]:
    """ALL for the owner's own ask; the repo owners a role's code scope covers for anyone else; None
    when this request may not start a code change at all."""
    if req is None:
        return None
    status = req.status or {}
    if "prepare" in status or status.get("feed_source") or getattr(req, "schedule_id", None):
        return None
    if from_owner:
        return ALL
    from . import hosttools
    if manager is not None and hosttools.owner_asked_request(manager, req):
        return ALL
    if manager is None:
        return None
    reg = _registry()
    owners: set = set()
    for name in set(req.scopes or []) | set(_role_scopes(manager, req)):
        spec = reg.get(name) or {}
        if CHANGE_TOOL in (spec.get("tools") or []) and not spec.get("owner_only"):
            owners |= {str(o).lower() for o in spec.get("repo_owners") or []}
    return tuple(sorted(owners)) or None


def offered(manager: Any, req: Any, from_owner: bool = False) -> bool:
    from . import workactions
    try:
        return workactions.dev_available() and reach(manager, req, from_owner) is not None
    except Exception:
        logger.warning("[code] could not decide whether to offer change_code", exc_info=True)
        return False


# How his answer to a run's question is kept on its task (manager.decide writes it, names_guarded reads it).
ANSWER_NOTE = f"{_OWNER_FIRST} answered: "


def names_guarded(manager: Any, request: Any, word: Optional[str] = None) -> bool:
    """Whether the work this request carries names the guarded word: its own message, the title of the task
    it belongs to, a message in that task's record from this chat, or his own answer to a question this work asked
    him. On 2026-12-15 a follow-up ("add finer filters to the buyers tab") on a task titled for that app was refused
    for not naming it, and the run stopped to ask whether to do the work. On 2026-12-29 the run asked which app, he
    picked it on the card, and the work was refused again: his answer was kept as a note, not as a message, and only
    messages were read. `word`: the guarded word of another guard (devwork's, for an agent's start)."""
    word = (_GUARDED_WORD if word is None else word or "").lower()
    if not word:
        return True
    texts = [str(getattr(request, "original_message", "") or "")]
    # What he answered to this request's own questions: a worker's (workactions.WORK_ANSWERS) and a run's.
    status = getattr(request, "status", None) or {}
    texts += [str(a.get("answer") or "") for a in status.get("work_answers") or [] if isinstance(a, dict)]
    decided = status.get("deferred_decision")
    texts.append(str(decided.get("answer") or "") if isinstance(decided, dict) else "")
    try:
        store = manager.store
        tid = store.task_id_for_request(int(request.id))
        task = store.task_with_events(tid, limit=40, only_chat=str(getattr(request, "chat_id", "") or "")) if tid else None
    except Exception:  # noqa: BLE001 - the message alone still decides
        logger.debug("[code] #%s task not read for the guarded word", getattr(request, "id", "?"), exc_info=True)
        task = None
    if task:
        texts.append(str(task.get("title") or ""))
        for e in task.get("events") or []:
            text = str(e.get("text") or "")
            if e.get("kind") == "inbound":
                texts.append(text)
            elif e.get("kind") == "approved" and text.startswith(ANSWER_NOTE):
                texts.append(text[len(ANSWER_NOTE):])       # his answer only: no other note counts as his words
    return any(word in t.lower() for t in texts)


def patient_repo(slug: str) -> bool:
    owner, _, name = slug.partition("/")
    return owner.lower() in _PATIENT_OWNERS or bool(_PHI_NAME.search(name)) or bool(_PHI_NAME.search(owner))


# ---------------------------------------------------------------------------
# finding the repo
# ---------------------------------------------------------------------------

async def _gh(args: List[str], timeout: float = 60.0) -> Tuple[int, str]:
    code, out, err = await devwork._run([devwork._bin("gh"), *args], timeout=timeout)
    return code, (out if code == 0 else err)


async def _cached(key: str, fetch: Any) -> Any:
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < _REPO_CACHE_S:
        return hit[1]
    value = await fetch()
    if value:
        _cache[key] = (time.time(), value)
    return value


async def account_owners() -> List[str]:
    """The owner's login, then every org his token belongs to."""
    async def fetch() -> List[str]:
        code, login = await _gh(["api", "user", "--jq", ".login"])
        code2, orgs = await _gh(["api", "user/orgs", "--paginate", "--jq", ".[].login"])
        out = [login.strip()] if code == 0 and login.strip() else []
        out += [o.strip() for o in (orgs.splitlines() if code2 == 0 else []) if o.strip()]
        return out
    return list(await _cached("owners", fetch) or [])


async def owner_repos(owner: str) -> List[str]:
    async def fetch() -> List[str]:
        code, out = await _gh(["repo", "list", owner, "--limit", "500", "--json", "name,isArchived"], timeout=90)
        try:
            return [r["name"] for r in json.loads(out or "[]") if not r.get("isArchived")] if code == 0 else []
        except (ValueError, KeyError, TypeError):
            return []
    return list(await _cached(f"repos:{owner.lower()}", fetch) or [])


def _clean_hint(hint: str) -> str:
    hint = (hint or "").strip().strip("`'\" ")
    hint = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", hint, flags=re.I)
    hint = re.sub(r"\.git$|/+$", "", hint)
    parts = [p for p in hint.split("/") if p]
    return "/".join(parts[:2])


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


async def resolve_repo(hint: str, allowed: Tuple[str, ...], task: str = "") -> Tuple[str, str]:
    """(owner/name, "") or ("", what the run does next). Only repos GitHub returns for the owners
    this request may touch count; an address or service name is a hint (gate/reporesolve.py). When
    several fit or none does, the run is told to ask the owner with real repos as buttons."""
    from . import reporesolve
    hint = (hint or "").strip()
    if not _clean_hint(hint) and not hint:
        return "", "Name the repo (owner/name, or just its name) in repo."
    owners = [o for o in await account_owners() if o.lower() not in _PATIENT_OWNERS]
    if allowed != ALL:
        owners = [o for o in owners if o.lower() in allowed]
    if not owners:
        return "", "No GitHub account or org this request may change could be read right now."
    res = await reporesolve.resolve(hint, task, allowed=allowed)
    if res.ok:
        return res.slug, ""
    return "", reporesolve.ask_text(res, hint)


# ---------------------------------------------------------------------------
# the tool, the background run, the held merge
# ---------------------------------------------------------------------------

def busy(req_id: int) -> bool:
    task = _tasks.get(int(req_id))
    return bool(task and not task.done())


async def start(args: Dict[str, Any], manager: Any, request: Any, *, from_owner: bool = False) -> str:
    """The change_code tool body: check, find the repo, start the coding agent, return at once."""
    from . import workactions
    if manager is None or request is None:
        return "Code changes are unavailable in this run."
    allowed = reach(manager, request, from_owner)
    if allowed is None:
        return (f"A code change needs {_OWNER_FIRST}, or a role that covers this project. Say plainly that you will ask "
                f"{_OWNER_FIRST}, and end.")
    if not workactions.dev_available():
        return "The coding agent is not installed on this server, so nothing started."
    change = str(args.get("change") or "").strip()
    if len(change) < 5:
        return "Describe the change, with every detail from the conversation, in change."
    if busy(request.id):
        return f"This request already has a code change under way. End now; {_OWNER_FIRST} gets the PR to merge."
    slug, why = await resolve_repo(str(args.get("repo") or ""), allowed, change)
    if not slug:
        return why
    if patient_repo(slug):
        return "That repository may hold patient data and is never changed from here."
    owner, name = slug.split("/", 1)
    if _GUARDED_WORD and _GUARDED_WORD in name.lower() and not names_guarded(manager, request):
        word = _GUARDED_WORD.capitalize()
        return (f"{word} repos are changed only when the work names {word}, and neither this message nor the task "
                f"it belongs to does. Ask {_OWNER_FIRST} which app he means in one short question (kind \"input\", the "
                f"apps as options); never ask whether to do the work.")
    # What earlier coding runs found about where this app decides access: a change already known to
    # be data goes straight to the held data change; one known to live in another repo goes there.
    from . import handoff, learned
    known = handoff.known(manager.store, slug, change)
    if known and known["route"] == "data":
        rid = await handoff.begin(manager, request, slug, change, finding=known["note"]["text"],
                                  note_id=int(known["note"]["id"]))
        learned.strengthen(manager.store, [int(known["note"]["id"])])
        logger.info("[code] #%s %s is known to be data (note %s); handed off as #%s", request.id, slug,
                    known["note"]["id"], rid)
        return ("Not a code change: " + known["note"]["text"] + " The exact data change is being prepared now "
                f"and {_OWNER_FIRST} gets one card to approve it. Reply with one short line that it is being set up and "
                f"{_OWNER_FIRST} gets one ask to approve it; ask nobody anything. Then end.")
    if known and known["route"] == "repo":
        target, _ = await resolve_repo(known["target"], allowed)
        if target and not patient_repo(target):
            logger.info("[code] #%s %s -> %s (note %s)", request.id, slug, target, known["note"]["id"])
            learned.strengthen(manager.store, [int(known["note"]["id"])])
            slug = target
            owner, name = slug.split("/", 1)
    from . import agentmux
    session = agentmux.reserve("code", request.id)
    launch(manager, request.id, slug, change, session=session)
    return (f"Started: a coding agent is making this change in {slug} now and will open a PR. When it is ready "
            f"{_OWNER_FIRST} gets one ask to merge it. Reply with one short line that you are on it in "
            f"{name} and {_OWNER_FIRST} will get the PR to merge; ask nobody anything. Then end.")


def launch(manager: Any, req_id: int, slug: str, change: str, *, branch: str = "", note: str = "",
           previous: str = "", session: str = "", hop: int = 0, kept: str = "", kept_path: str = "") -> None:
    """Start (or start again) the change. `kept`/`kept_path`: where an earlier session's unfinished work was
    kept (devwork.keep_work); the new session starts from it instead of the default branch."""
    fresh = manager.store.get_request(req_id)
    if fresh:
        manager.store.set_state(req_id, fresh.state, status={**(fresh.status or {}),
            "code": {"repo": slug, "change": change, "state": "running", "tmux": session,
                     "started_at": time.time(), **({"kept": kept} if kept else {}),
                     **({"kept_path": kept_path} if kept_path else {})}})
    # On disk from the moment it is launched: it may wait minutes for its run to end or for another session.
    _remember(req_id, {"req_id": int(req_id), "slug": slug, "change": change, "branch": branch, "note": note,
                       "run_id": previous, "session": session, "hop": hop, "kept": kept, "kept_path": kept_path})
    task = asyncio.create_task(run_change(manager, req_id, slug, change, branch=branch, note=note,
                                          previous=previous, session=session, hop=hop, kept=kept,
                                          kept_path=kept_path),
                               name=f"code-change-{req_id}")
    _tasks[int(req_id)] = task
    task.add_done_callback(lambda done: _tasks.pop(int(req_id), None) if _tasks.get(int(req_id)) is done else None)


async def _run_finished(manager: Any, req_id: int, limit_s: float = 900.0) -> Any:
    """The run that called change_code writes its own result when it ends; the ask is parked only
    after that, so the two never overwrite each other."""
    deadline = time.time() + limit_s
    fresh = manager.store.get_request(req_id)
    while fresh is not None and fresh.state == "running" and time.time() < deadline:
        await asyncio.sleep(2)
        fresh = manager.store.get_request(req_id)
    return fresh


def _active_file(req_id: int) -> Any:
    return devwork.base_dir() / "active" / f"{int(req_id)}.json"


def _remember(req_id: int, entry: Dict[str, Any]) -> None:
    """A change under way is kept on disk, so a restart picks it up again instead of losing it."""
    path = _active_file(req_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry))


def _forget(req_id: int) -> None:
    try:
        _active_file(req_id).unlink()
    except OSError:
        pass


async def _open_pr(slug: str, branch: str) -> Dict[str, Any]:
    code, out = await _gh(["pr", "list", "-R", slug, "--head", branch, "--state", "open", "--json", "url,title", "-L", "1"])
    try:
        rows = json.loads(out or "[]") if code == 0 else []
    except ValueError:
        rows = []
    return rows[0] if rows else {}


def resume(manager: Any) -> int:
    """On startup: every code change a restart interrupted runs again (or, when its PR was already
    open, goes straight to the ask). Returns how many were picked up."""
    folder = devwork.base_dir() / "active"
    count = 0
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        try:
            entry = json.loads(path.read_text())
            req_id = int(entry["req_id"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        fresh = manager.store.get_request(req_id)
        if fresh is None or fresh.state in ("pending", "rejected", "cancelled", "stopped") or busy(req_id):
            continue
        logger.info("[code] #%s resuming the interrupted change in %s (tmux %s)", req_id, entry.get("slug"),
                    entry.get("session") or "-")
        launch(manager, req_id, str(entry["slug"]), str(entry["change"]), branch=str(entry.get("branch") or ""),
               note=str(entry.get("note") or ""), previous=str(entry.get("run_id") or ""),
               session=str(entry.get("session") or ""), hop=int(entry.get("hop") or 0),
               kept=str(entry.get("kept") or ""), kept_path=str(entry.get("kept_path") or ""))
        count += 1
    return count


def whole(text: str, limit: int = 600) -> str:
    """Whole sentences of `text` up to about `limit` characters: never cut off mid-sentence."""
    from .handoff import _sentence
    return _sentence(text, limit)


async def run_change(manager: Any, req_id: int, slug: str, change: str, *, branch: str = "", note: str = "",
                     previous: str = "", session: str = "", hop: int = 0, kept: str = "", kept_path: str = "") -> None:
    from . import agentmux
    owner, name = slug.split("/", 1)
    picked_up = agentmux.resumable(agentmux.load(session)) if session else False
    if not session:
        session = agentmux.reserve("code", req_id)
    # The run that called change_code writes its own result when it ends; wait for it first so the
    # two never overwrite each other.
    fresh = (await _run_finished(manager, req_id)) if not branch and not picked_up else manager.store.get_request(req_id)
    if fresh is None:
        return
    task = change if not note else f"{change}\n\nRevise the open PR with this note from {_OWNER_FIRST}:\n{note}"
    from . import agentmodel
    ask = devwork.DevAsk(owner=owner, name=name, task=task, text=(fresh.original_message or ""),
                         model=agentmodel.decide(manager, fresh), effort=agentmodel.effort_for(manager, fresh))
    run_id = time.strftime("%Y%m%d-%H%M%S") + f"-r{req_id}"
    _remember(req_id, {"req_id": req_id, "slug": slug, "change": change, "branch": branch, "note": note,
                       "run_id": run_id, "session": session, "hop": hop, "kept": kept, "kept_path": kept_path})
    already, was = {}, ""
    if previous and not branch and not picked_up:
        for was in devwork.branch_names(previous):
            already = await _open_pr(slug, was)
            if already:
                break
    if already:
        result = devwork.DevResult(ok=True, pr_url=already.get("url", ""), branch=was)
    else:
        try:
            def moved(name: str) -> None:
                # Its session did not start and another took its place: the record a restart reads names that one.
                _remember(req_id, {"req_id": req_id, "slug": slug, "change": change, "branch": branch, "note": note,
                                   "run_id": run_id, "session": name, "hop": hop, "kept": kept,
                                   "kept_path": kept_path})
                now = manager.store.get_request(req_id)
                if now is not None:
                    manager.store.put_status(req_id, "code", {**((now.status or {}).get("code") or {}), "tmux": name})
            result = await devwork.run(ask, run_id=run_id, mode="pr", branch=branch, session=session, req_id=req_id,
                                       on_session=moved,
                                       **({"kept": kept, "kept_path": kept_path} if kept else {}))
        except asyncio.CancelledError:
            raise   # a shutdown: the active file stays, so the next start picks it up
        except Exception as exc:   # devwork.run never raises; this is the last guard
            result = devwork.DevResult(ok=False, error=f"the coding agent failed ({type(exc).__name__})")
    _forget(req_id)
    fresh = manager.store.get_request(req_id)
    if fresh is None:
        return
    from . import runguard
    if runguard.is_cancelled(req_id) or fresh.state in ("rejected", "cancelled", "stopped"):
        return
    before = (fresh.status or {}).get(BEFORE_CARD_KEY) or {}
    if not result.ok and before.get("pr") and not getattr(result, "limit", None):
        # The session that was to bring a conflicting branch up to date before its card did not finish: the card
        # goes out anyway, for the pull request as it is, saying it conflicts and offering Update and merge.
        from . import failedwrite
        logger.warning("[code] #%s the branch could not be brought up to date (%s); asking with the conflict said",
                       req_id, result.error)
        status = {k: v for k, v in (fresh.status or {}).items() if k != BEFORE_CARD_KEY}
        summary = str(before.get("summary") or "")
        status["code"] = {**(status.get("code") or {}), "repo": slug, "change": change, "pr": before["pr"],
                          "branch": str(before.get("branch") or branch), "summary": summary, "state": "ready"}
        status["confirm"] = {"tool": MERGE_TOOL, "kind": "merge", "about": [summary] if summary else [],
                             "args": {"repo": slug, "pr": before["pr"], "summary": summary,
                                      **({"deploy": before["deploy"]} if before.get("deploy") else {})}}
        status[failedwrite.CONFLICT] = True
        await ask_merge(manager, req_id, status)
        return
    if not result.ok:
        status = {**(fresh.status or {}), "code": {**((fresh.status or {}).get("code") or {}), "state": "failed"}}
        manager.store.set_state(req_id, fresh.state, status=status)
        logger.warning("[code] #%s %s: %s", req_id, slug, result.error)
        if not branch and not result.pr_url and not getattr(result, "limit", None):
            # Not a code change here (data, or another repo): the finding is the next step of the
            # same work, carried on and held for the owner's yes, never a failure message.
            from . import handoff
            try:
                if await handoff.after_finding(manager, fresh, slug, change, result,
                                               allowed=reach(manager, fresh), hop=hop):
                    return
            except Exception:
                logger.warning("[code] #%s could not carry the finding on", req_id, exc_info=True)
        manager.task_note(fresh, "failed", f"Code change in {slug} did not reach a PR: {result.error}")
        # Everything Try again needs to start this same change again is kept on the request, so the
        # button still works after a restart (retry below).
        fresh = manager.store.get_request(req_id) or fresh
        code = {**((fresh.status or {}).get("code") or {}), "repo": slug, "change": change, "state": "failed",
                "error": result.error, "failed_at": time.time(), "branch": branch, "note": note, "hop": hop,
                "timed_out": bool(getattr(result, "timed_out", False))}
        # Where its unfinished work was kept (devwork.keep_work): Try again starts from there, never from nothing.
        code.pop("kept", None)
        code.pop("kept_path", None)
        if getattr(result, "kept", ""):
            code["kept"] = result.kept
        if getattr(result, "kept_path", ""):
            code["kept_path"] = result.kept_path
        manager.store.set_state(req_id, fresh.state, status={**(fresh.status or {}), "code": code})
        if getattr(result, "limit", None):
            # The account hit this model's usage limit: said plainly with its reset time, one button to run
            # the same change on the main model (gate/agentmodel.py); never started on it silently.
            await agentmodel.tell_limit(manager, fresh, {**result.limit, "via": "code"})
            return
        tail = f" {result.pr_url}" if result.pr_url else ""
        reason = whole(result.error).rstrip(".")
        kept_line = result.kept_line() if hasattr(result, "kept_line") else ""
        if kept_line:
            # One plain line on where the work is: kept, never lost.
            tail = f" {kept_line}{tail}"
        from . import ownerroute, wording
        # Named by its request, like every other failure line, so two of them are never the same line.
        title = wording.plain_title(manager.store, fresh)
        # In the chat he asked for it in when that is one of his own (ownerroute.request_channel), on
        # his updates chat when it came from a group or from someone else.
        round_ = int((fresh.status or {}).get("code_round") or 0) + 1
        manager.store.put_status(req_id, "code_round", round_)
        await manager.send_to_approver(f"{title} didn't reach a PR{wording.another_time(round_)} — {reason}.{tail}",
                                       unprompted=ownerroute.unprompted(manager, fresh), about=fresh,
                                       buttons=retry_buttons(req_id, code), card_kind="build")
        return
    summary = " ".join((result.summary or "").split()).rstrip(".")
    then = (fresh.status or {}).get(UPDATE_KEY) or {}
    if then and str(then.get("pr") or "") != str(result.pr_url or ""):
        # Not the pull request his press was about: never merged on that press; it gets its own card below.
        logger.warning("[code] #%s the updated branch is on another PR (%s); asking again", req_id, result.pr_url)
        then = {}
        fresh = manager.store.get_request(req_id) or fresh
        manager.store.set_state(req_id, fresh.state, status={k: v for k, v in (fresh.status or {}).items()
                                                             if k != UPDATE_KEY})
        fresh = manager.store.get_request(req_id) or fresh
    before = (fresh.status or {}).get(BEFORE_CARD_KEY) or {}
    if then and not summary:
        summary = str(then.get("summary") or "")        # the merge he approved, as its card named it
    if before and not summary:
        summary = str(before.get("summary") or "")
    deploy = result.deploy or str(before.get("deploy") or "")
    status = {**{k: v for k, v in (fresh.status or {}).items() if k != BEFORE_CARD_KEY},
              "code": {"repo": slug, "change": change, "pr": result.pr_url, "branch": result.branch or branch,
                       "summary": summary, "state": "ready", "tmux": result.session or session,
                       "files": await changed_files(result.pr_url)},
              "confirm": {"tool": MERGE_TOOL, "kind": "merge", "about": [summary] if summary else [],
                          "args": {"repo": slug, "pr": result.pr_url, "summary": summary,
                                   **({"deploy": deploy} if deploy else {})}}}
    status["proof"] = with_proof((fresh.status or {}).get("proof") or {}, getattr(result, "proof", None) or {},
                                 change)
    if then:
        # The branch is up to date with the default branch: his press of Update and merge approved exactly this
        # merge, so it is carried out now, once, through the same path as any approved held call; no second card.
        status.pop(UPDATE_KEY, None)
        status[UPDATED_KEY] = True
        manager.store.set_state(req_id, "approved", status=status)
        manager.task_note(fresh, "approved", f"Brought the branch up to date in {slug}; merging it as approved")
        await manager.perform_confirmed(manager.store.get_request(req_id) or fresh)
        return
    from . import failedwrite
    status.pop(failedwrite.CONFLICT, None)
    if await conflicts(result.pr_url):
        if not before and (result.branch or branch):
            # A merge that cannot work is never offered: the branch is brought up to date with the default branch
            # first (the Update and merge session, without the merge), and the card goes out for that result.
            status[BEFORE_CARD_KEY] = {"pr": result.pr_url, "summary": summary, "branch": result.branch or branch,
                                       **({"deploy": deploy} if deploy else {})}
            status.pop("confirm", None)
            manager.store.set_state(req_id, "approved", status=status)
            manager.task_note(fresh, "approved", f"The pull request in {slug} conflicts with the default branch; "
                                                 "bringing it up to date before asking to merge it")
            logger.warning("[code] #%s %s conflicts with the default branch; updating it before the card",
                           req_id, result.pr_url)
            from . import agentmux
            launch(manager, req_id, slug, change, branch=result.branch or branch, note=UPDATE_NOTE,
                   session=agentmux.reserve("code", req_id))
            return
        status[failedwrite.CONFLICT] = True       # the card says so and offers Update and merge
    await ask_merge(manager, req_id, status)


async def ask_merge(manager: Any, req_id: int, status: Dict[str, Any]) -> None:
    """THE one way a finished, ready pull request reaches him: its merge card (manager.ask_confirmation), always,
    whatever its proof. Missing proof is a line on that same card with Capture proof beside Merge and Skip
    (askcard), never a message of its own and never a reason to hold the card back."""
    manager.store.set_state(req_id, "pending", status=status)
    fresh = manager.store.get_request(req_id)
    await manager.ask_confirmation(fresh, status)


def with_proof(old: Dict[str, Any], new: Dict[str, Any], change: str) -> Dict[str, Any]:
    """The request's proof after a session ended: what this session left (proof.collect), on top of what was
    already there (an update session usually makes none). A backend-only change keeps only its reason."""
    old, new = dict(old or {}), dict(new or {})
    if new.get("nonvisual") and not re.search(
            r"\b(UI|frontend|page|website|dashboard|panel|animation|button|layout|screen)\b", change, re.I):
        return {"nonvisual": new["nonvisual"]}
    out = dict(old)
    for key in ("images", "videos"):
        out[key] = list(dict.fromkeys(list(old.get(key) or []) + list(new.get(key) or [])))
    if new.get("refused") is not None or "refused" not in out:
        out["refused"] = list(new.get("refused") or [])
    if new.get("folder"):
        out["folder"] = new["folder"]
    if new.get("nonvisual"):
        out["nonvisual"] = new["nonvisual"]
    return out


async def changed_files(pr_url: str) -> List[str]:
    """The files this pull request changes ([] when they cannot be read): what says whether it has a screen to show
    (proof.shows_a_screen)."""
    if not re.match(r"^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+$", str(pr_url or "")):
        return []
    code, out = await _gh(["pr", "view", str(pr_url), "--json", "files", "--jq", ".files[].path"])
    return [ln.strip() for ln in (out or "").splitlines() if re.match(r"^[^\s{}\[\]\"]+$", ln.strip())][:500] if code == 0 else []


async def conflicts(pr_url: str) -> bool:
    """Whether the code host says this pull request cannot merge because it conflicts with its base branch (read
    now: `gh pr view --json mergeable,mergeStateStatus`). Unknown (still being worked out, or unreadable) is not a
    conflict: the card goes out as it is."""
    if not re.match(r"^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+$", str(pr_url or "")):
        return False
    for attempt in range(2):
        code, out = await _gh(["pr", "view", str(pr_url), "--json", "mergeable,mergeStateStatus"])
        try:
            view = json.loads(out or "{}") if code == 0 else {}
        except ValueError:
            view = {}
        mergeable = str(view.get("mergeable") or "").upper() if isinstance(view, dict) else ""
        if mergeable == "CONFLICTING" or str((view or {}).get("mergeStateStatus") or "").upper() == "DIRTY":
            return True
        if mergeable != "UNKNOWN" or attempt:
            return False
        await asyncio.sleep(3)           # the code host is still working it out
    return False


RETRY_DATA = "code:{}:retry"
# The buttons under an approved merge the code host refused because the branch conflicts (gate/failedwrite.py).
UPDATE_DATA = "code:{}:update"
SKIP_DATA = "code:{}:skip"
UPDATE_KEY = "merge_after_update"    # on the request while a session brings its branch up to date: merge when done
UPDATED_KEY = "merged_after_update"  # on the request once that merge is being carried out
BEFORE_CARD_KEY = "update_before_card"  # on the request while its conflicting branch is updated before its card
PROOF_DATA = "code:{}:proof"         # Capture proof, on a merge card whose proof is missing (askcard, followbuttons)
PROOF_LABEL = "Capture proof"
UPDATE_NOTE = ("The pull request cannot be merged: this branch conflicts with the default branch. Bring the branch "
               "up to date: fetch, merge the default branch from origin into this branch, resolve every conflict so "
               "both the change in this PR and what is now on the default branch keep working, build and run the "
               "repo's checks, commit the merge and push to this same branch. Change nothing beyond what resolving "
               "the conflicts needs. Do not open a new PR and do not merge.")


def retry_buttons(req_id: int, code: Dict[str, Any]) -> list:
    """Try again on a code change that did not reach a PR: the same change, started again by a tap
    (followbuttons, owner only, in his private chat). None after a timeout, as for any failure
    (wording.failure_buttons); a coding agent asks nobody, so there is no refusal to respect."""
    if (code or {}).get("timed_out"):
        return []
    return [[{"text": "Try again", "callback_data": RETRY_DATA.format(int(req_id))}]]


def can_retry(req: Any, windowed: bool = True) -> bool:
    """The code change of `req` failed, is not running again already, and is recent enough to retry
    (`windowed` False: any age, for the button after a usage limit, which never depended on the reset)."""
    from . import wording
    if req is None or getattr(req, "state", "") in ("rejected", "cancelled", "stopped") or busy(req.id):
        return False
    code = (req.status or {}).get("code") or {}
    return (code.get("state") == "failed" and bool(code.get("repo")) and bool(code.get("change"))
            and not patient_repo(str(code["repo"]))
            and (not windowed or wording.within_retry_window(code.get("failed_at"), time.time())))


def retry(manager: Any, req: Any, windowed: bool = True) -> bool:
    """Try again: the same change in the same repo (and, for a revision, the same branch and note),
    started again exactly as it was. False when there is nothing it could still start."""
    if not can_retry(req, windowed):
        return False
    code = (req.status or {}).get("code") or {}
    from . import agentmux
    session = agentmux.reserve("code", req.id)
    # An earlier session's unfinished work kept on its branch is where the new one starts (devwork.keep_work).
    kept, kept_path = str(code.get("kept") or ""), str(code.get("kept_path") or "")
    launch(manager, req.id, str(code["repo"]), str(code["change"]), branch=str(code.get("branch") or ""),
           note=str(code.get("note") or ""), session=session, hop=int(code.get("hop") or 0),
           **({"kept": kept, "kept_path": kept_path} if kept else {}))
    logger.info("[code] #%s trying the change in %s again (tmux %s%s)", req.id, code["repo"], session,
                f", from the kept branch {kept}" if kept else "")
    return True


def can_update(req: Any) -> bool:
    """An approved merge of `req` was refused for a conflict, said to him with Update and merge (gate/failedwrite.py),
    and nothing has moved it on since: no session is working on it and it was not skipped."""
    from . import failedwrite, ignoretask
    if req is None or getattr(req, "state", "") not in ("failed", "pending") or busy(req.id):
        return False
    status = req.status or {}
    if getattr(req, "state", "") == "pending" and not (status.get("confirm") or {}).get("tool") == MERGE_TOOL:
        return False     # pending: only a merge card that says its branch conflicts (run_change)
    call = status.get(failedwrite.CALL) or status.get("confirm") or {}
    args = call.get("args") or {}
    return (call.get("tool") == MERGE_TOOL and bool(status.get(failedwrite.CONFLICT))
            and not status.get(ignoretask.MARK) and not status.get(UPDATE_KEY)
            and bool(re.match(r"^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+$", str(args.get("pr") or "")))
            and "/" in str(args.get("repo") or "") and not patient_repo(str(args.get("repo") or "")))


async def update_and_merge(manager: Any, req: Any) -> bool:
    """Update and merge, pressed under a merge refused for a conflict (an answer event, gate/cardanswer.py): a code
    session brings the PR's own branch up to date with the default branch and resolves the conflicts (the revision
    path, devwork's open-PR branch), and when it is done the merge is carried out (run_change), his press being the
    approval of exactly that. False when there is nothing it could still start."""
    if not can_update(req):
        return False
    from . import failedwrite, ignoretask
    code = (req.status or {}).get("code") or {}
    args = ((req.status or {}).get(failedwrite.CALL) or (req.status or {}).get("confirm") or {}).get("args") or {}
    slug = str(args.get("repo") or code.get("repo") or "")
    branch = str(code.get("branch") or "")
    if not branch:
        _, out = await _gh(["pr", "view", str(args.get("pr") or ""), "--json", "headRefName", "--jq", ".headRefName"])
        branch = (out or "").strip()
    if not branch:
        logger.warning("[code] #%s the PR's branch could not be found to bring it up to date", req.id)
        return False
    on_card = getattr(req, "state", "") == "pending"       # pressed on the merge card that said it conflicts
    status = dict(req.status or {})
    for key in ("confirm", failedwrite.KEY, failedwrite.CONFLICT, failedwrite.CALL, UPDATED_KEY):
        status.pop(key, None)
    status[UPDATE_KEY] = {"pr": str(args.get("pr") or ""), "summary": str(args.get("summary") or ""), "at": time.time()}
    status[ignoretask.APPROVAL] = ignoretask.approval_of(req, _OWNER_FIRST, "telegram card")
    status["code"] = {**code, "repo": slug, "branch": branch, "state": "revising"}
    manager.store.set_state(req.id, "approved", status=status)
    manager.task_note(req, "approved", f"{_OWNER_FIRST} asked to bring the branch up to date and merge it")
    from . import agentmux
    session = agentmux.reserve("code", req.id)
    launch(manager, req.id, slug, str(code.get("change") or args.get("summary") or ""), branch=branch,
           note=UPDATE_NOTE, session=session)
    logger.info("[code] #%s bringing %s up to date in %s, then merging (tmux %s)", req.id, branch, slug, session)
    line = f"Bringing the branch up to date in {slug}; it merges when that is done."
    if on_card:
        # The card he pressed it on says so in place, and its buttons go: one message, not a second one.
        from . import askcard
        await askcard.settle(manager, int(req.id), line)
        return True
    from . import ownerroute
    await manager.send_to_approver(line, about=req, card_kind="build",
                                   unprompted=ownerroute.unprompted(manager, req))
    return True


def can_capture(req: Any) -> bool:
    """Capture proof, pressed on a merge card: the card still waits on him, its proof is still missing, and no
    capture for it is running."""
    from . import proof
    if req is None or getattr(req, "state", "") != "pending":
        return False
    status = req.status or {}
    return ((status.get("confirm") or {}).get("tool") == MERGE_TOOL and bool(proof.missing(req))
            and not busy(req.id) and not status.get(CAPTURING_KEY))


CAPTURING_KEY = "proof_capture_running"   # on the merge request while the capture its card's button started runs


def capture_proof(manager: Any, req: Any) -> bool:
    """Capture proof, pressed on a merge card (an answer event, gate/cardanswer.py): a run of the assistant's own
    captures the missing piece and sends it as the build's proof, reading the session's own proof folder (and only
    that folder: workactions.read_dirs), then the merge card comes again. The card's Merge still works meanwhile.
    False when there is nothing it could still start."""
    if not can_capture(req):
        return False
    from . import ownerdelivery, proof
    store = manager.store
    task_id = store.task_id_for_request(req.id)
    what = proof.missing(req)
    folder = str(((req.status or {}).get("proof") or {}).get("folder") or "")
    action = f"Capture and send the missing {what} of {proof.build_name(req, store)}"
    where = (f"\nThe coding session's proof folder is {folder}: look there first (Glob, then Read) and send what is "
             "there with send_proof; capture anew only what is not there." if folder else "")
    child, created = store.create_request_once(
        chat_id=req.chat_id, sender=req.sender, sender_name=req.sender_name, mode=req.mode, subject=req.subject,
        original_message=action, summary=action, scopes=list(req.scopes),
        prompt=(action + where + "\nOriginal request: " + str(req.original_message or "") +
                "\nExecute this accepted action now. No acknowledgement or progress messages; deliver only its "
                "result. Do not start unrelated work and never merge."),
        state="approved", task_id=task_id, bypass_dedupe=True, born_of=int(req.id))
    store.set_state(child.id, "approved", status={"action_parent_id": int(req.id), "silent_action": True,
                                                  "proof_capture": True, **({"proof_dir": folder} if folder else {})})
    store.put_status(int(req.id), CAPTURING_KEY, int(child.id))
    if created:
        async def run() -> None:
            try:
                await ownerdelivery._run_action(manager, store.get_request(child.id))
            finally:
                store.put_status(int(req.id), CAPTURING_KEY, None)
        asyncio.create_task(run(), name=f"proof-capture-{child.id}")
    logger.info("[code] #%s capturing its missing %s as #%s", req.id, what, child.id)
    return True


def skip_update(manager: Any, req: Any) -> bool:
    """Skip, pressed under a merge refused for a conflict: nothing more is done; the task is closed as one he asked to
    ignore (ignoretask.record), and the buttons go."""
    if not can_update(req):
        return False
    from . import ignoretask
    ignoretask.record(manager, req, actor=_OWNER_FIRST, source="telegram card")
    return True


def would_line(args: Dict[str, Any]) -> str:
    slug = str(args.get("repo") or "")
    summary = " ".join(str(args.get("summary") or "").split()).rstrip(".")
    then = " and deploy it" if args.get("deploy") else ""
    if summary:
        return f"I would merge the PR {summary} in {slug}{then}."
    return f"I would merge the PR in {slug}{then}."


def ask_text(manager: Any, req: Any, confirm: Dict[str, Any]) -> str:
    from . import ownertext
    args = confirm.get("args") or {}
    handle = ownertext.reply_handle(req.id, edit=True)
    would = would_line(args)
    url = str(args.get("pr") or "")
    own = False
    try:
        own = bool(manager._asked_by_owner(req))
    except Exception:
        own = False
    if own:
        return "\n\n".join(x for x in (would, url, handle) if x)
    return ownertext.ask(manager._ask_who(req), manager._ask_words(req), group=manager._ask_group(req),
                         would=would, note=url, handle=handle)


RESTART_LINE = "; it restarts as soon as nothing is running"


async def deploy_safely(slug: str, command: str) -> Tuple[bool, str, str]:
    """Run an approved deploy command; (ok, plain tail, restart mark). A command that ends by restarting
    this instance's own service never restarts it from inside (that would stop this run, any other
    running request and the result line to the owner): the rest runs here, and the restart waits in its
    own unit for release() and an idle instance (gate/selfrestart.py). A command that restarts or stops
    this service anywhere but at its end is not run."""
    import os
    import time as _time
    from . import selfrestart
    owner, _, name = slug.partition("/")
    ask = devwork.DevAsk(owner=owner, name=name, task="", text="")
    unit = selfrestart.own_unit()
    rest, ends, elsewhere = selfrestart.split(command, unit)
    if elsewhere:
        return False, "its command restarts this assistant before it ends, so it was not run", ""
    if not ends:
        ok, tail = await devwork.deploy(ask, command)
        return ok, tail, ""
    ok, tail = await devwork.deploy(ask, rest) if rest.strip() else (True, "")
    if not ok:
        return False, tail, ""
    mark = selfrestart.mark_path(devwork.base_dir(), unit, _time.strftime("%Y%m%d%H%M%S"))
    from inkbox_claude.config import DEFAULT_PORT
    port = int(os.getenv("INKBOX_BRIDGE_PORT") or DEFAULT_PORT)
    started, why = selfrestart.schedule(unit, mark, port, devwork.user_bus_env())
    if not started:
        return False, f"{why}, so the new code is not running yet", ""
    return True, tail, str(mark)


async def perform_merge(manager: Any, req: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """Called only after the owner's yes was claimed: merge exactly that PR, once, and check GitHub."""
    url = str(args.get("pr") or "")
    if not re.match(r"^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+$", url) or patient_repo(str(args.get("repo") or "")):
        return {"ok": False, "error": "No mergeable PR on record.", "tool_calls": [MERGE_TOOL]}
    code, out = await _gh(["pr", "merge", url, "--squash", "--delete-branch"], timeout=180)
    vcode, view = await _gh(["pr", "view", url, "--json", "state,mergedAt"])
    try:
        state = json.loads(view or "{}").get("state") if vcode == 0 else ""
    except ValueError:
        state = ""
    if state == "MERGED":
        _merged_record(req, url)
        command = str(args.get("deploy") or "")
        if not command:
            return {"ok": True, "summary": f"Merged {url}", "raw": out, "tool_calls": [MERGE_TOOL]}
        deployed, tail, mark = await deploy_safely(str(args.get("repo") or ""), command)
        if deployed:
            done = f"Merged and deployed {url}" + (RESTART_LINE if mark else "")
            return {"ok": True, "summary": done, "raw": tail, "tool_calls": [MERGE_TOOL],
                    **({"restart_mark": mark} if mark else {})}
        from . import deployfail
        return {"ok": False, "error": f"Merged {url}, but the deploy failed: {tail}", "raw": tail,
                "not_deployed": deployfail.record(tail),
                "tool_calls": [MERGE_TOOL]}
    reason = " ".join((out or "").split())[:240] or f"the PR is {str(state).lower() or 'not merged'}"
    return {"ok": False, "error": f"Not merged: {reason} {url}", "raw": out, "tool_calls": [MERGE_TOOL]}


def _merged_record(req: Any, url: str) -> None:
    """The merge happened: the coding session's record line now says so (it said ready and waiting until now)."""
    session = str((((getattr(req, "status", None) or {}).get("code") or {}).get("tmux")) or "")
    if not session:
        return
    try:
        from . import agentmux
        summary = str(((getattr(req, "status", None) or {}).get("code") or {}).get("summary") or "")
        agentmux.note_result(session, f"Merged: {url} {summary}".strip())
    except Exception:  # noqa: BLE001 - the request's own record still says merged
        logger.warning("[code] #%s the session record could not be marked merged", getattr(req, "id", "?"),
                       exc_info=True)


async def revise(manager: Any, req: Any, note: str) -> None:
    """'#N edit: ...' on a held merge: the same PR is revised with his note, then asked again."""
    code = (req.status or {}).get("code") or {}
    args = ((req.status or {}).get("confirm") or {}).get("args") or {}
    slug = str(code.get("repo") or args.get("repo") or "")
    branch = str(code.get("branch") or "")
    if not branch:
        _, out = await _gh(["pr", "view", str(args.get("pr") or ""), "--json", "headRefName", "--jq", ".headRefName"])
        branch = (out or "").strip()
    if not slug or not branch:
        await manager.send_to_approver("I could not find that PR's branch to revise it.")
        return
    status = dict(req.status or {})
    status.pop("confirm", None)
    status["code"] = {**code, "branch": branch, "state": "revising"}
    manager.store.set_state(req.id, "approved", status=status)
    from . import agentmux
    session = agentmux.reserve("code", req.id)
    launch(manager, req.id, slug, str(code.get("change") or args.get("summary") or ""), branch=branch, note=note,
           session=session)
    await manager.send_to_approver(f"Revising the PR in {slug}. You will get it again to merge.")


async def start_from_owner(manager: Any, repo: str, change: str) -> Dict[str, Any]:
    """The owner starts a code change himself (the dashboard's API): a request in his own thread, the
    same coding agent and the same held merge as a change asked for in chat."""
    from .manager import OWNER_THREAD
    change = str(change or "").strip()
    if len(change) < 5:
        return {"ok": False, "error": "describe the change"}
    slug, why = await resolve_repo(repo, ALL)
    if not slug:
        return {"ok": False, "error": why}
    if patient_repo(slug):
        return {"ok": False, "error": "that repository may hold patient data"}
    summary = " ".join(change.split())[:150]
    task = manager.store.create_task(f"Code change in {slug}: {summary}", [])
    req, _ = manager.store.create_request_once(
        chat_id=OWNER_THREAD, sender="owner", sender_name="", mode="console", subject="",
        original_message=change, summary=summary, scopes=[], prompt=change, state="done",
        task_id=int(task["id"]), bypass_dedupe=True)
    from . import agentmux
    session = agentmux.reserve("code", req.id)
    launch(manager, req.id, slug, change, session=session)
    return {"ok": True, "request": req.id, "repo": slug, "tmux": session}


NOT_DEPLOYED = "not_deployed"       # request status: its merge went through and its deploy did not, and why
DEPLOY_ASK = "deploy_ask"           # request status: the question which part to deploy waits on his answer


async def say_not_deployed(manager: Any, req: Any, call: Dict[str, Any], status: Dict[str, Any]) -> None:
    """A merge that went through whose deploy did not: said once, as exactly that. When the deploy only wants to know
    which part, that is asked (his answer deploys it, deploy_answered). Otherwise the card he pressed says it in place,
    and a message goes only when he pressed no card of it (a yes in words), so he never reads it twice."""
    from . import deployfail
    kept = status.get(NOT_DEPLOYED) or {}
    why = deployfail.Why(str(kept.get("why") or ""), str(kept.get("class") or deployfail.OTHER), tuple(kept.get("names") or ()))
    question, options = deployfail.question(why)
    if question and deployfail.with_answer(str((call.get("args") or {}).get("deploy") or ""), why.names, deployfail.ALL):
        await manager.card_outcome(req.id, "Merged.")
        await manager.handle_ask(manager.store.get_request(req.id) or req, {
            "confirm": dict(call), DEPLOY_ASK: True,
            "deferred": {"kind": "ask", "id": f"deploy-{int(req.id)}", "session_id": "", "input": {"question": question}},
            "ask": {"question": question, "kind": "input", "options": options}}, notify_sender=False)
        return
    line = deployfail.line(why)
    if (getattr(req, "status", None) or {}).get("card_taps"):
        await manager.card_outcome(req.id, line, text_if_no_card=line)
        return
    await manager.card_outcome(req.id, "Merged, not deployed.")
    await manager.send_to_approver(line, kind="reply", about=req)


async def deploy_answered(manager: Any, req: Any, answer: str) -> None:
    """His answer to which part to deploy: the deploy he approved with the merge runs with that part named, once."""
    from . import deployfail
    status = {k: v for k, v in (req.status or {}).items() if k not in (DEPLOY_ASK, "deferred", "deferred_decision", "ask")}
    call = dict(status.get("confirm") or {})
    args = dict(call.get("args") or {})
    names = tuple((status.get(NOT_DEPLOYED) or {}).get("names") or ())
    if " ".join(answer.casefold().split()).strip(" .") in (deployfail.LEAVE.casefold(), "no", "none", "skip", "nothing"):
        manager.store.set_state(req.id, "done", status={**status, "ok": True, "error": "", "summary": f"Merged {args.get('pr') or ''}".strip()})
        await manager.send_to_approver("Left as it is: merged, not deployed.", kind="reply", about=req)
        return
    command = deployfail.with_answer(str(args.get("deploy") or ""), names, answer)
    if not command:
        manager.store.set_state(req.id, "failed", status=status)
        await say_not_deployed(manager, manager.store.get_request(req.id), call, status)
        return
    status["confirm"] = {**call, "args": {**args, "deploy": command}}
    manager.store.set_state(req.id, "running", status=status)
    fresh = manager.store.get_request(req.id)
    ok, tail = await redeploy(manager, fresh)
    if ok:
        done = manager.store.get_request(req.id)
        await manager.send_to_approver("Deployed." if not (done.status or {}).get("restart_mark") else
                                       f"Deployed{RESTART_LINE}.", kind="reply", about=req)
        from . import selfrestart
        selfrestart.release(str((done.status or {}).get("restart_mark") or ""))
        return
    kept = deployfail.record(tail)
    if kept["class"] == deployfail.WHICH:
        kept["names"] = []          # asked once; a second refusal is said, never asked again
    status.update({NOT_DEPLOYED: kept, "error": f"Merged {args.get('pr')}, but the deploy failed: {tail}"})
    manager.store.set_state(req.id, "failed", status=status)
    await manager.send_to_approver(deployfail.line(deployfail.Why(kept["why"], kept["class"])), kind="reply", about=req)


def deploy_blocker(command: str) -> str:
    """What would stop an approved deploy command from running here, read now, or ""."""
    if "vercel" in str(command or "").lower():
        from . import goals
        if not goals.env_value("VERCEL_TOKEN"):
            from inkbox_claude.instance import SERVER_NAME
            return f"the deploy needs a Vercel token on {SERVER_NAME}"
    if "wrangler" in str(command or "").lower():
        if not devwork.cloudflare_token():
            from inkbox_claude.instance import SERVER_NAME
            return f"the deploy needs a Cloudflare token on {SERVER_NAME}"
    return ""


def preflight(confirm: Dict[str, Any]) -> str:
    """For a held merge: what would block the step after the owner's yes (the deploy), or ""."""
    if (confirm or {}).get("tool") != MERGE_TOOL:
        return ""
    return deploy_blocker(str(((confirm or {}).get("args") or {}).get("deploy") or ""))


@results.recorded
async def redeploy(manager: Any, req: Any) -> Tuple[bool, str]:
    """Run the deploy the owner already said yes to with this merge, once its blocker has cleared.
    Exactly the approved command, from a clean checkout of the merged default branch."""
    import os
    args = ((req.status or {}).get("confirm") or {}).get("args") or {}
    command = str(args.get("deploy") or "")
    slug = str(args.get("repo") or "")
    if not command or "/" not in slug or patient_repo(slug):
        return False, "no approved deploy on record"
    if deploy_blocker(command):
        return False, deploy_blocker(command)
    if "vercel" in command.lower() and not os.getenv("VERCEL_TOKEN"):
        from . import goals
        os.environ["VERCEL_TOKEN"] = goals.env_value("VERCEL_TOKEN")   # added to the env file since start
    ok, tail, mark = await deploy_safely(slug, command)
    if ok:
        url = str(args.get("pr") or "")
        manager.store.set_state(req.id, "done", status={**(req.status or {}), "ok": True, "error": "",
                                                        "summary": (f"Merged and deployed {url}".strip()
                                                                    + (RESTART_LINE if mark else "")),
                                                        **({"restart_mark": mark} if mark else {})})
    return ok, tail


def blocker_of(req: Any, status: Dict[str, Any]) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    """After an approved merge: the exact blocker in plain words, the read that shows it has
    cleared, and the already-approved step to finish then. ("", {}, {}) when nothing is known."""
    said = " ".join(str(status.get("error") or status.get("summary") or "").split())
    args = ((req.status or {}).get("confirm") or {}).get("args") or {}
    if "but the deploy failed" not in said:
        return ("", {}, {}) if status.get("ok") else (said[:300], {}, {})
    resume = {"kind": "redeploy", "request_id": int(req.id)}
    blocked = deploy_blocker(str(args.get("deploy") or ""))
    if "no Cloudflare token" in said or "Cloudflare token" in blocked:
        from inkbox_claude.instance import SERVER_NAME
        return (f"the deploy needs a Cloudflare token on {SERVER_NAME}",
                {"kind": "env", "name": devwork.CLOUDFLARE_TOKEN}, resume)
    if "no Vercel token" in said or blocked:
        from inkbox_claude.instance import SERVER_NAME
        return (f"the deploy needs a Vercel token on {SERVER_NAME}", {"kind": "env", "name": "VERCEL_TOKEN"}, resume)
    tail = said.split("but the deploy failed:", 1)[-1].strip()
    return (f"the deploy failed: {tail}"[:300], {}, {})
