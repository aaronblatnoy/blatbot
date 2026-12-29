"""File work and approved agent launches attached to durable gate requests."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any
import logging

from . import devwork, outline, runguard, workfail, workfiles

logger = logging.getLogger(__name__)

START_WORK = "mcp__host__start_work"
START_AGENT = "mcp__host__start_agent"
START_WORK_DESCRIPTION = (
    "Make finished files for this prepared task internally. Give the complete brief and optional "
    "absolute paths downloaded by this run. Work runs in the background; after calling, end now "
    "with nothing_to_send. The same task returns with finished files for its ONE held final write. "
    "Never submit, send or post from the worker.")
START_WORK_SCHEMA = {"type": "object", "required": ["brief"], "properties": {
    "brief": {"type": "string"}, "files": {"type": "array", "items": {"type": "string"}}},
    "additionalProperties": False}
START_AGENT_DESCRIPTION = (
    "Propose starting an agent for a concrete task. ALWAYS held for the owner's exact yes. "
    "With repo it runs the normal dev workflow with a checked PR; without repo it makes files. "
    "After calling, end with nothing_to_send; nothing starts before approval. Give model only when the "
    "owner named one for this agent (fable, opus, sonnet, haiku, or a full id such as claude-fable-5-2); "
    "otherwise leave it out and the agent runs on the main model. Give effort only when he named one. Both are settings "
    "the agent is started with: never write them into the brief. outline is the same work as the owner reads it on the "
    "card: 3 to 5 plain lines of at most 10 words, each starting with a verb; the whole brief is behind More. "
    "An agent that makes files opens only what inputs lists: name every file its work needs there. " + workfiles.NO_CARD)
# The same tool in the owner's own ask (own_launch): it starts at once.
START_OWN_AGENT_DESCRIPTION = (
    "Start an agent for a concrete task he asked for. It starts at once: his own message is the go-ahead, so there is "
    "no card and nothing waits for his yes. With repo a coding agent makes the change and opens a PR (only the merge is "
    "held for him); without repo it makes files (a deck, a document), which are sent to him when they are ready. Give "
    "the complete brief, with everything already read that it needs, and in inputs every file it opens (it can open no "
    "other). Give model only when he named one for this agent "
    "(fable, opus, sonnet, haiku, or a full id such as claude-fable-5-2), and effort only when he named one; both are "
    "settings the agent is started with, never lines of the brief. After calling, end with one short line that "
    "you are on it.")
START_OWN_AGENT_SCHEMA = {"type": "object", "required": ["brief"], "properties": {
    "brief": {"type": "string"}, "repo": {"type": "string"}, workfiles.FIELD: workfiles.SCHEMA, "model": {"type": "string"},
    "effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", "max"]}},
    "additionalProperties": False}
# A launch that waits for his yes also says what the agent will do, as its card shows it (gate/outline.py).
START_AGENT_SCHEMA = {**START_OWN_AGENT_SCHEMA, "required": ["brief", outline.FIELD],
                      "properties": {**START_OWN_AGENT_SCHEMA["properties"], outline.FIELD: outline.SCHEMA}}


def dev_available() -> bool:
    return devwork.base_dir().is_dir() and all(
        os.access(devwork._bin(name), os.X_OK) or shutil.which(devwork._bin(name))
        for name in ("claude", "git", "gh"))


def agent_available(repo: Any = None) -> bool:
    from . import workers
    if repo is False:
        return workers.available()
    return dev_available() if repo else (dev_available() or workers.available())


def offered_tools(req: Any) -> list[str]:
    from . import workers
    tools = [START_AGENT] if agent_available() else []
    p = (getattr(req, "status", None) or {}).get("prepare") or {}
    if p and not p.get("preview") and workers.available():
        tools.append(START_WORK)
    return tools


# Request status: this work came out of proactive work (a suggestion, a timer) whose own mark it does not carry.
FROM_PROACTIVE = "from_proactive"
# Channels whose sender can be forged (a From line, a caller ID): never enough alone to start an agent.
_FORGEABLE_MODES = ("email", "voice")


def own_launch(req: Any, manager: Any, from_owner: bool) -> bool:
    """Whether the owner himself asked for this work just now, in a chat message of his own, so starting an agent for
    it needs no further yes. Never an arriving item, a schedule, a suggestion, a timer, a goal, someone else's message
    or work that came out of any of those; never an email or a call, whose sender can be forged. Read from the stored
    request as well as the run's copy. Any doubt: no, and the launch waits for his tap."""
    from . import permhook
    try:
        if req is None or manager is None:
            return False
        stored = manager.store.get_request(req.id)
        if stored is None:
            return False
        for one in (req, stored):
            if str(one.mode or "") in _FORGEABLE_MODES or (one.status or {}).get(FROM_PROACTIVE):
                return False
            if not permhook.owner_own(one, manager, from_owner):
                return False
        parent_id = (stored.status or {}).get("action_parent_id")
        if not parent_id:
            return bool(stored.inbound_id)
        parent = manager.store.get_request(int(parent_id))      # a step of work he asked for: judged by that work
        return parent is not None and bool(parent.inbound_id) and not came_from_proactive(parent)
    except Exception:  # noqa: BLE001 - who it is for unknown: it waits for his tap
        return False


def came_from_proactive(req: Any) -> bool:
    """Whether a request is proactive work, or was made from some."""
    from . import permhook
    return bool((getattr(req, "status", None) or {}).get(FROM_PROACTIVE)) or permhook.proactive(req)


def _brief_problem(args: dict) -> str:
    """Why a launch with no brief is refused (the run makes the call again with it), or ""."""
    if str(args.get("brief") or "").strip():
        return ""
    wrong = sorted(k for k in args if k not in ("brief", "repo", "model", "effort", outline.FIELD, workfiles.FIELD))
    return ("start_agent takes the whole brief as brief" + (f", not {', '.join(wrong)}" if wrong else "") +
            ". Make the call again with brief.")


OUTLINE_ASKED = "outline_asked"        # request status: its launch was sent back once for its outline


def outline_again(manager: Any, req: Any, args: dict) -> str:
    """Why a launch about to be held is sent back for its outline (gate/outline.py), or "". Once for a launch: the next
    one is held whatever its outline is (its card then takes its lines from the brief), so a card is never lost for it."""
    if not str((args or {}).get("brief") or "").strip():
        return ""                       # refused for its brief, or shown by what was asked
    wrong = outline.problems((args or {}).get(outline.FIELD))
    try:
        fresh = manager.store.get_request(req.id)
        asked = bool((fresh.status or {}).get(OUTLINE_ASKED))
        if wrong and not asked:
            manager.store.put_status(req.id, OUTLINE_ASKED, True)
        elif asked:
            manager.store.put_status(req.id, OUTLINE_ASKED, None)
    except Exception:  # noqa: BLE001 - not known whether it was asked before: held as it is
        logger.debug("[agent] #%s its outline could not be asked for", getattr(req, "id", 0), exc_info=True)
        return ""
    if not wrong or asked:
        return ""
    return "; ".join(wrong) + ". Make the same start_agent call again with its outline written to these rules."


_launches: set = set()      # started launches: asyncio itself keeps only a weak reference to a task


async def start_agent(args: dict, manager: Any, req: Any, *, from_owner: bool = False) -> str:
    """The start_agent tool body. It starts something only for the owner's own ask, checked again here; every other
    launch was held by the permission hook and is carried out by the manager after his tap, never by this call."""
    if not own_launch(req, manager, from_owner):
        return await unconfirmed_agent(args, manager, req)
    args = dict(args or {})
    problem = _brief_problem(args)
    if problem:
        return "Not started: " + problem
    brief = str(args["brief"]).strip()
    repo = str(args.get("repo") or "").strip()
    if repo:
        # The code-change path: it opens a PR and never merges. An approved launch's own path merges when its checks
        # pass, and a merge always keeps its card.
        from . import codework
        return await codework.start({"repo": repo, "change": brief}, manager, req, from_owner=from_owner)
    if not agent_available(False):
        return "The agent system is unavailable, so nothing started. Say so plainly."
    store = manager.store
    fresh = store.get_request(req.id)
    task_id = store.task_id_for_request(req.id)
    for other in store.requests_for_task(task_id) if task_id else []:
        held = (other.status or {}).get("confirm") or {}
        if ((other.status or {}).get("action_parent_id") == int(req.id) and held.get("tool") == START_AGENT
                and other.state in ("approved", "running") and (held.get("args") or {}).get("brief") == brief):
            return "That agent is already running. End with one short line that you are on it."
    from . import agentmodel
    effort = agentmodel.effort_for(manager, fresh, args.get("effort"))
    call = {"brief": brief, "model": agentmodel.decide(manager, fresh, args.get("model")),
            **({"effort": effort} if effort else {}),
            **({workfiles.FIELD: workfiles.given(args)} if workfiles.given(args) else {})}
    # The launch is a request of its own on the same task: this run ends and answers as usual, a restart starts an
    # approved launch once (manager.recover_interrupted), and its files reach him through the approved-launch path.
    child, _ = store.create_request_once(
        chat_id=fresh.chat_id, sender=fresh.sender, sender_name=fresh.sender_name, mode=fresh.mode,
        subject=fresh.subject or "", original_message=fresh.original_message, summary=fresh.summary,
        scopes=[], prompt=brief, state="approved", task_id=task_id, bypass_dedupe=True, born_of=int(req.id))
    store.set_state(child.id, "approved", status={
        "action_parent_id": int(req.id), "silent_action": True,
        **({workfiles.GRANTED: fresh.status[workfiles.GRANTED]} if (fresh.status or {}).get(workfiles.GRANTED) else {}),
        "confirm": {"tool": START_AGENT, "args": call, "kind": "agent", "about": []}})
    task = asyncio.create_task(manager.perform_confirmed(store.get_request(child.id)), name=f"own-agent-{child.id}")
    _launches.add(task)
    task.add_done_callback(_launches.discard)
    logger.info("[agent] #%s started an agent for the owner's own ask as #%s", req.id, child.id)
    return ("Started: an agent is making it now and its files are sent to him when they are ready. Nothing waits for "
            "his yes, so never say it does. End with one short line that you are on it.")


def agent_line(args: dict) -> str:
    brief = " ".join(str(args.get("brief") or "").split())
    repo = str(args.get("repo") or "").strip()
    return f"I would start an agent to {brief}" + (f" in {repo}" if repo else "")


def hold_agent(manager: Any, req: Any, args: dict) -> str:
    """Only propose here. The tool body has no execution path."""
    if manager is None or req is None:
        return "Agent launches require an owner approval. Nothing started."
    fresh = manager.store.get_request(req.id)
    if fresh is None or fresh.state not in ("running", "approved"):
        return "This request cannot hold an agent launch. Nothing started."
    args = dict(args)
    problem = _brief_problem(args)
    if problem:
        # A launch with no brief (the brief put under another name) is a card that says nothing he
        # can judge ("Build a task" over a reply line, 2026-12-14) and an agent that cannot start:
        # refused, so the run makes the call again with its brief.
        return "Not held: " + problem
    again = outline_again(manager, req, args)
    if again:
        return "Not held: " + again
    fresh = manager.store.get_request(req.id) or fresh
    repo = str(args.get("repo") or "").strip()
    if repo:
        # The repo on the card is a real one: the name or address the run gave is looked up on GitHub
        # first. Not settled means no card, and the run asks the owner with the real repos as buttons.
        from . import reporesolve
        try:
            res = reporesolve.resolve_sync(repo, str(args.get("brief") or ""))
        except Exception:  # noqa: BLE001 -- GitHub unreadable: ask rather than guess
            logger.warning("[agent] could not look up %s on GitHub", repo, exc_info=True)
            res = reporesolve.Resolution()
        if not res.ok:
            return reporesolve.ask_text(res, repo)
        args["repo"] = res.slug
    # The model this agent runs on is decided here, in code (gate/agentmodel.py), and shown on the card.
    from . import agentmodel
    args["model"] = agentmodel.decide(manager, fresh, args.get("model"))
    effort = agentmodel.effort_for(manager, fresh, args.pop("effort", ""))
    if effort:
        args["effort"] = effort
    saved = dict(fresh.status or {})
    if not saved.get("confirm"):
        saved["confirm"] = {"tool": START_AGENT, "args": args, "kind": "agent", "about": []}
        manager.store.set_state(req.id, fresh.state, status=saved)
        req.status = saved
    return "Held for the owner's yes. Nothing started. End now with nothing_to_send."


async def unconfirmed_agent(args: dict, *a: Any, **kw: Any) -> str:
    return "Agent launches require the owner's exact yes. Nothing started."


def read_dirs(req: Any) -> list[str]:
    """Exact files only; naming one output never grants access to its siblings."""
    status = getattr(req, "status", None) or {}
    p = status.get("prepare") or {}
    files = list(p.get("download_files") or [])
    work = p.get("work") or {}
    if work.get("state") == "done":
        files += work.get("files") or []
    if status.get("proof_capture") and status.get("action_parent_id") and status.get("proof_dir"):
        # A capture of a build's missing proof (codework.capture_proof) reads the coding session's own proof
        # folder and what is in it, and nothing wider: that one folder, set by code when the capture was started.
        from . import devwork
        folder = os.path.realpath(str(status["proof_dir"]))
        root = os.path.realpath(str(devwork.base_dir() / "proof"))
        if folder.startswith(root + os.sep) and os.path.isdir(folder):
            files.append(folder)
    return files


def download_roots() -> list[str]:
    """Resolve the local Brightspace server's download directory without loading it.

    Its config loads repo .env, then process environment, and resolves relative
    paths against the source repository. Read only its two directory variables;
    never import server code, run its command, or inspect authentication values.
    An unknown source location with relative/default paths grants no directory.
    """
    from .executor import _USER_MCP_SERVERS
    from .jevagent import mcp_config_from_claude_json

    config = {**mcp_config_from_claude_json(), **_USER_MCP_SERVERS}.get("brightspace")
    if (not isinstance(config, dict) or config.get("url")
            or not isinstance(config.get("command"), str) or not config["command"]):
        return []
    keys = ("BRIGHTSPACE_RUNTIME_DIR", "BRIGHTSPACE_DOWNLOAD_DIR")
    values: dict[str, str] = {}
    args = config.get("args") or []
    if not isinstance(args, list):
        return []
    candidates = [config.get("cwd"), config.get("command"), *args]
    repos: set[Path] = set()
    for candidate in candidates:
        if not isinstance(candidate, str):
            continue
        # uv supports both --directory DIR and --directory=DIR. Absolute
        # executable paths also identify a repo through its local .venv.
        raw = candidate.split("=", 1)[-1] if candidate.startswith(("--directory=", "--project=")) else candidate
        try:
            path = Path(raw).expanduser()
            if not path.is_absolute():
                continue
            for base in (path, *list(path.parents)[:4]):
                if (base / "src" / "brightspace_mcp" / "config.py").is_file():
                    repos.add(base.resolve())
        except (OSError, RuntimeError, ValueError):
            return []
    if len(repos) > 1:
        return []
    repo = next(iter(repos), None)
    if repo is not None:
        try:
            with (repo / ".env").open(encoding="utf-8") as stream:
                for line in stream:
                    line = line.strip()
                    if line.startswith("export "):
                        line = line[7:].lstrip()
                    name, sep, raw = line.partition("=")
                    if sep and name.strip() in keys:
                        value = raw.strip()
                        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                            value = value[1:-1]
                        values[name.strip()] = value
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError):
            return []
    values.update({key: os.environ[key] for key in keys if key in os.environ})
    env = config.get("env") or {}
    if not isinstance(env, dict):
        return []
    values.update({key: env[key] for key in keys if key in env})
    raw = values.get("BRIGHTSPACE_DOWNLOAD_DIR", values.get("BRIGHTSPACE_RUNTIME_DIR", "runtime"))
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        path = Path(raw.strip()).expanduser()
        if not path.is_absolute():
            if repo is None:
                return []
            path = repo / path
        if "BRIGHTSPACE_DOWNLOAD_DIR" not in values:
            path = path / "downloads"
        return [str(path.resolve())]
    except (OSError, RuntimeError, ValueError):
        return []


def note_download(req: Any, tool: str, content: Any, manager: Any) -> None:
    """Trust paths returned by this run's actual download tool, never model arguments."""
    if tool.rsplit("__", 1)[-1] != "bs_download_assignment_files" or manager is None:
        return
    fresh = manager.store.get_request(req.id)
    if fresh is None or "prepare" not in (fresh.status or {}):
        return
    paths: list[str] = []
    roots = [Path(root).resolve() for root in download_roots()]
    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for key, val in value.items():
                if key in ("path", "file_path", "local_path", "saved_path") and isinstance(val, str):
                    path = Path(val)
                    if (path.is_absolute() and path.is_file() and not path.is_symlink()
                            and any(path.resolve().is_relative_to(root) for root in roots)):
                        paths.append(str(path.resolve()))
                elif key == "filename" and isinstance(val, str) and Path(val).name == val:
                    # The local server returns a saved filename, without a path.
                    for root in roots:
                        path = root / val
                        if (path.is_file() and not path.is_symlink()
                                and path.resolve().is_relative_to(root)):
                            paths.append(str(path.resolve()))
                elif key == "text" and isinstance(val, str):
                    try:
                        walk(json.loads(val))
                    except ValueError:
                        # Some MCP versions return plain text paths in backticks.
                        for part in re.findall(r"`(/[^`\n]+)`", val):
                            walk({"path": part})
                else:
                    walk(val)
        elif isinstance(value, list):
            for val in value:
                walk(val)
    walk(content)
    if paths:
        status = dict(fresh.status)
        p = dict(status["prepare"])
        p["download_files"] = list(dict.fromkeys([*(p.get("download_files") or []), *paths]))
        status["prepare"] = p
        manager.store.set_state(req.id, fresh.state, status=status)
        req.status = status


async def start_work(args: dict, manager: Any, request: Any, read_dirs: Any = ()) -> str:
    from . import workers
    if manager is None or request is None:
        return "File work is unavailable."
    fresh = manager.store.get_request(request.id)
    p = (fresh.status or {}).get("prepare") if fresh else None
    if not p or p.get("preview") or fresh.state not in ("running", "approved"):
        return "File work is available only inside a prepared task."
    if p.get("work") or p.get("held"):
        return "This task already has work or a held call. End now with nothing_to_send."
    brief = str(args.get("brief") or "").strip()
    files = args.get("files") or []
    if not brief or not isinstance(files, list) or any(not isinstance(f, str) for f in files):
        return "Give a brief and a list of file paths."
    try:
        work = workers.prepare(brief, files, allowed_roots=[*read_dirs, *p.get("download_files", [])])
    except (ValueError, OSError, RuntimeError) as exc:
        return f"Could not start work: {exc}"
    saved = dict(fresh.status)
    saved["prepare"] = {**p, "work": {**work.as_dict(), "brief": brief}}
    manager.store.set_state(fresh.id, "running", status=saved)
    request.status = saved
    return "The work is running. End now with nothing_to_send."


async def failed(manager: Any, req: Any, why: Any) -> None:
    """Prepared file work did not finish. `why` is the failure itself (a worker's result, an exception): its text goes on
    the record only, and what he reads is made from its reason code (gate/workfail.py)."""
    from . import prepare
    status = dict(req.status or {})
    status.update(ok=False, error=str(getattr(why, "error", "") or why))
    if workfail.reason_of(why) == "question" and await ask_him(manager, req, why):
        return
    manager.store.set_state(req.id, "failed", status=status)
    manager.store.set_thread(req.chat_id, "idle")
    prepare.record(manager.store, req.id, "failed")
    from . import readycard
    if readycard.marked(req):
        # Work done first for an arriving item: the offer it would have been goes out, saying it could not be
        # prepared (no error text), so the item is never lost (gate/readycard.py).
        await readycard.fallback_offer(manager, req, "its file work failed")
        return
    await manager.send_to_approver(workfail.line(req, why))


WORK_ASK = "work_ask"           # request status: the question a worker ended with waits on his answer
WORK_ANSWERS = "work_answers"   # request status: what he answered, each {"question", "answer"}: the next worker reads it
ASKS_MAX = 2


async def ask_him(manager: Any, req: Any, failure: Any) -> bool:
    """A worker ended with a question only he can answer: put to him as any run's question is (manager.handle_ask), and
    his answer starts the work again with it (answered). False when it asked nothing that can be shown, or too often."""
    fresh = manager.store.get_request(req.id) or req
    question = workfail.question(failure)
    if not question or len((fresh.status or {}).get(WORK_ANSWERS) or []) >= ASKS_MAX:
        return False
    from . import carryon
    await manager.handle_ask(fresh, {
        carryon.CARRYING: None, WORK_ASK: True,
        "deferred": {"kind": "ask", "id": f"work-{int(req.id)}", "session_id": "", "input": {"question": question}},
        "ask": {"question": question, "kind": "input", "options": []}}, notify_sender=False)
    return True


async def answered(manager: Any, req: Any, answer: str) -> None:
    """His answer to a worker's question: the same work starts again, told what he said."""
    status = {k: v for k, v in (req.status or {}).items() if k not in (WORK_ASK, "deferred", "deferred_decision")}
    question = str((status.pop("ask", None) or {}).get("question") or "")
    status[WORK_ANSWERS] = [*(status.get(WORK_ANSWERS) or []), {"question": question, "answer": answer}]
    if (status.get("confirm") or {}).get("tool") == START_AGENT:
        manager.store.set_state(req.id, "approved", status=status)
        task = asyncio.create_task(manager.perform_confirmed(manager.store.get_request(req.id)), name=f"work-{req.id}")
        _launches.add(task)
        task.add_done_callback(_launches.discard)
        return
    manager.store.set_state(req.id, "running", status=status)
    await start_again(manager, manager.store.get_request(req.id))


def answers_text(req: Any) -> str:
    """What he answered to this work's questions, for the worker's brief; "" when he was asked nothing."""
    given = (getattr(req, "status", None) or {}).get(WORK_ANSWERS) or []
    return "\n".join(f"Asked: {a.get('question')}\nThe owner answered: {a.get('answer')}" for a in given)


def launch_prepared(manager: Any, req: Any) -> None:
    tasks = getattr(manager, "_work_tasks", None)
    if tasks is None:
        manager._work_tasks = tasks = {}
    if req.id not in tasks or tasks[req.id].done():
        task = asyncio.create_task(run_prepared(manager, req), name=f"file-work-{req.id}")
        tasks[req.id] = task
        task.add_done_callback(lambda done: tasks.pop(req.id, None) if tasks.get(req.id) is done else None)


async def run_prepared(manager: Any, req: Any) -> None:
    from . import workers
    work_id = req.status["prepare"]["work"]["id"]
    try:
        result = await workers.start("", work_id=work_id)
        fresh = manager.store.get_request(req.id)
        if (fresh is None or fresh.state not in ("running", "approved") or runguard.is_cancelled(req.id)
                or fresh.status["prepare"].get("work", {}).get("id") != work_id):
            return
        saved = dict(fresh.status)
        p = dict(saved["prepare"])
        p["work"] = {**result.as_dict(), "brief": p["work"].get("brief") or p["task"]}
        saved["prepare"] = p
        manager.store.set_state(req.id, "running", status=saved)
        fresh = manager.store.get_request(req.id)
        if not result.ok or not result.files:
            await failed(manager, fresh, result if result.reason else workers.WorkerFailed(
                "no_files", result.error or "no deliverables were produced"))
            return
        p["work"]["continued"] = True
        manager.store.set_state(req.id, "approved", status=saved)
        fresh = manager.store.get_request(req.id)
        if p.get("result_only"):
            # Work for him alone (an exam's study plan, gate/schoolwork.py): no write; its result card carries the files.
            continuation = (fresh.prompt + "\n\nThe work is done. Make no write: call deliver_result with header, "
                            "source, plan and a short result saying what the file holds; the files go with that "
                            f"card.\nOriginal task: {p['task']}\nProduced files (absolute paths):\n" +
                            "\n".join(result.files) + "\nDo not call start_work again. End with nothing_to_send.")
        else:
            continuation = (fresh.prompt + "\n\nThe work is done. Make the one write that finishes the task with these files.\n"
                            f"Original task: {p['task']}\nProduced files (absolute paths):\n" +
                            "\n".join(result.files) + "\nDo not call start_work again. End with nothing_to_send after the held write.")
        await manager.execute(fresh, notify=False, continuation=continuation, resume_session="")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        fresh = manager.store.get_request(req.id)
        if fresh and fresh.state in ("running", "approved") and not runguard.is_cancelled(req.id):
            await failed(manager, fresh, workers.WorkerFailed(
                getattr(exc, "reason", "") or "stopped", f"file worker failed ({type(exc).__name__})"))


async def start_again(manager: Any, req: Any) -> None:
    """The file work a restart stopped, from its own brief and files: it runs in its own sandbox and had handed nothing
    over, so it is simply made again (gate/carryon.py)."""
    from . import workers
    status = dict(req.status)
    p = dict(status["prepare"])
    old = p["work"]
    try:
        work = workers.again(old["id"], more=answers_text(req)) if answers_text(req) else workers.again(old["id"])
    except (ValueError, OSError, RuntimeError) as exc:
        await failed(manager, req, exc)
        return
    p["work"] = {**work.as_dict(), "brief": old.get("brief") or p["task"]}
    status["prepare"] = p
    manager.store.set_state(req.id, "running", status=status)
    launch_prepared(manager, manager.store.get_request(req.id))


async def revise_work(manager: Any, req: Any, note: str) -> None:
    from . import workers
    p = dict(req.status["prepare"])
    old = p["work"]
    try:
        brief = (f"Original task and requirements: {old.get('brief') or p['task']}\n"
                 f"Revise the previous deliverables using this owner note:\n{note}")
        work = workers.prepare(brief, old.get("files") or [], allowed_roots=old.get("files") or [])
    except (ValueError, RuntimeError, OSError) as exc:
        await failed(manager, req, exc)
        return
    status = dict(req.status)
    p["work"] = {**work.as_dict(), "brief": brief}
    p.pop("work_edit", None)
    status["prepare"] = p
    manager.store.set_state(req.id, "running", status=status)
    launch_prepared(manager, manager.store.get_request(req.id))


def attachment_info(files: list[str]) -> tuple[list[str], list[str]]:
    attach, named = [], []
    total = 0
    for name in files:
        path = Path(name)
        try:
            size = path.stat().st_size
            if path.is_symlink() or not path.is_file():
                continue
        except OSError:
            continue
        if total + size <= 10 * 1024 * 1024:
            attach.append(str(path))
            total += size
        else:
            named.append(f"{path.name} ({size / 1024 / 1024:.1f} MB)")
    return attach, named


async def send_files(manager: Any, text: str, files: list[str], **kwargs: Any) -> None:
    attach, named = attachment_info(files)
    if named:
        text += "\n\nFiles above the attachment cap: " + ", ".join(named)
    await manager.send_to_approver(text, **kwargs, **({"files": attach} if attach else {}))


async def perform_agent(manager: Any, req: Any, args: dict) -> dict:
    """Called only after an atomic claim of an owner-confirmed exact call."""
    from . import workers
    from . import agentmodel
    brief = str(args.get("brief") or "").strip()
    repo = str(args.get("repo") or "").strip()
    # The model decided when the call was held; a call held before models were chosen runs on the main model.
    model = agentmodel.exact(manager, req, agentmodel.normalize(args.get("model")) or agentmodel.default_model())
    effort = agentmodel.normalize_effort(args.get("effort")) or agentmodel.effort_for(manager, req)
    if not brief or not agent_available(repo or False):
        return {"ok": False, "error": "The agent system is unavailable."}
    if repo:
        # Checked again here: only a repo GitHub returns is ever started on.
        from . import reporesolve
        res = await reporesolve.resolve(repo, brief)
        if not res.ok:
            logger.warning("[agent] #%s repo %r did not resolve (%s)", req.id, repo, res.choices)
            return {"ok": False, "error": f"I could not tell which repo {repo} is, so nothing started"}
        ask = devwork.match(f"dev {res.slug}: {brief}")
        if ask is None:
            return {"ok": False, "error": "Invalid repository or task."}
        ask.model, ask.effort = model, effort
        # The generated repo prefix must not count as permission to touch that product's repos.
        original = (req.status or {}).get("prepare", {}).get("item") or {}
        owner_text = req.original_message or ""
        ask.text = owner_text if not original else ""
        if devwork.repo_guard_blocked(ask):
            # His message does not name the app. His own request still does when its task, an earlier message of his
            # in it, or his answer to "which app?" names it (codework.names_guarded): the question the refusal
            # tells a run to ask must be able to clear it. Work prepared for an arriving item is never his words.
            from . import codework
            if original or not codework.names_guarded(manager, req, devwork.GUARDED_WORD):
                return {"ok": False, "error": "That repository was not explicitly requested."}
        manager.store.set_state(req.id, "running", status={**(req.status or {}),
            "build_started": True, "code": {"repo": res.slug, "state": "running"}})
        # A session of this request that a restart left running is picked up, never started a second time; with another
        # task under way this one waits its turn (devwork.run takes them one at a time).
        from . import agentmux
        session = agentmux.running_for(req.id)
        result = await devwork.run(ask, req_id=req.id, **({"session": session} if session else {}))
        if result.limit:
            return {"ok": False, "error": result.error, "summary": "", "files": [],
                    "limit": {**result.limit, "via": "agent"}}
        return {"ok": result.ok, "summary": result.line(), "error": result.error, "files": [], "proof": getattr(result, "proof", None) or {}}
    # Every file it opens is fetched and put in its folder first: it starts with them or not at all (gate/workfiles.py).
    paths, missing = await workfiles.gather(args, manager, req, read_dirs(req))
    if missing:
        return {"ok": False, "error": "an input could not be opened", "summary": "", "files": [], "reason": "missing",
                "asks": ", ".join(dict.fromkeys(workfiles.name_of(m) for m in missing))}
    said = answers_text(req)
    work = workers.prepare(brief + (f"\n\n{said}" if said else ""), model=model, **({"effort": effort} if effort else {}),
                           **({"files": paths, "allowed_roots": paths} if paths else {}))
    saved = {**(req.status or {}), "agent_work": work.as_dict()}
    manager.store.set_state(req.id, "running", status=saved)
    result = await workers.start("", work_id=work.id)
    limit = None if result.ok else agentmodel.limit_in(result.error, model)
    if limit:
        return {"ok": False, "error": agentmodel.run_line(limit), "summary": "", "files": [],
                "limit": {**limit, "via": "agent"}}
    summary = " ".join((result.summary or "Finished the files.").split())[:350] if result.ok else ""
    return {"ok": result.ok, "summary": summary,
            "error": result.error, "files": result.files, "agent_work": result.as_dict(),
            **({} if result.ok else {"reason": result.reason, "asks": result.asks})}
