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

from . import devwork, runguard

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
    "otherwise leave it out and the agent runs on the main model.")
START_AGENT_SCHEMA = {"type": "object", "required": ["brief"], "properties": {
    "brief": {"type": "string"}, "repo": {"type": "string"}, "model": {"type": "string"}},
    "additionalProperties": False}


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
    if not str(args.get("brief") or "").strip():
        # A launch with no brief (the brief put under another name) is a card that says nothing he
        # can judge ("Build a task" over a reply line, 2026-12-14) and an agent that cannot start:
        # refused, so the run makes the call again with its brief.
        wrong = sorted(k for k in args if k not in ("brief", "repo", "model"))
        return ("Not held: start_agent takes the whole brief as brief" +
                (f", not {', '.join(wrong)}" if wrong else "") + ". Make the call again with brief.")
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


async def failed(manager: Any, req: Any, reason: str) -> None:
    from . import prepare
    status = dict(req.status or {})
    status.update(ok=False, error=reason)
    manager.store.set_state(req.id, "failed", status=status)
    manager.store.set_thread(req.chat_id, "idle")
    prepare.record(manager.store, req.id, "failed")
    from . import readycard
    if readycard.marked(req):
        # Work done first for an arriving item: the offer it would have been goes out, saying it could not be
        # prepared (no error text), so the item is never lost (gate/readycard.py).
        await readycard.fallback_offer(manager, req, "its file work failed")
        return
    from . import ownertext
    task = ownertext.one_line(status["prepare"]["task"], 150)
    await manager.send_to_approver(f"Could not finish {task}: {ownertext.fit_sentences(reason, 300)}")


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
            await failed(manager, fresh, result.error or "no deliverables were produced")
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
            await failed(manager, fresh, f"file worker failed ({type(exc).__name__})")


async def revise_work(manager: Any, req: Any, note: str) -> None:
    from . import workers
    p = dict(req.status["prepare"])
    old = p["work"]
    try:
        brief = (f"Original task and requirements: {old.get('brief') or p['task']}\n"
                 f"Revise the previous deliverables using this owner note:\n{note}")
        work = workers.prepare(brief, old.get("files") or [], allowed_roots=old.get("files") or [])
    except (ValueError, RuntimeError, OSError) as exc:
        await failed(manager, req, str(exc))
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
    model = agentmodel.normalize(args.get("model")) or agentmodel.default_model()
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
        ask.model = model
        # The generated repo prefix must not count as permission to touch that product's repos.
        original = (req.status or {}).get("prepare", {}).get("item") or {}
        owner_text = req.original_message or ""
        ask.text = owner_text if not original else ""
        if devwork.repo_guard_blocked(ask):
            return {"ok": False, "error": "That repository was not explicitly requested."}
        if devwork.busy():
            return {"ok": False, "error": "Another dev task is already running."}
        manager.store.set_state(req.id, "running", status={**(req.status or {}),
            "build_started": True, "code": {"repo": res.slug, "state": "running"}})
        result = await devwork.run(ask, req_id=req.id)
        if result.limit:
            return {"ok": False, "error": result.error, "summary": "", "files": [],
                    "limit": {**result.limit, "via": "agent"}}
        line = result.line() + (f" (tmux {result.session})" if result.session and result.ok else "")
        return {"ok": result.ok, "summary": line, "error": result.error, "files": [], "proof": getattr(result, "proof", None) or {}}
    work = workers.prepare(brief, model=model)
    saved = {**(req.status or {}), "agent_work": work.as_dict()}
    manager.store.set_state(req.id, "running", status=saved)
    result = await workers.start("", work_id=work.id)
    limit = None if result.ok else agentmodel.limit_in(result.error, model)
    if limit:
        return {"ok": False, "error": agentmodel.run_line(limit), "summary": "", "files": [],
                "limit": {**limit, "via": "agent"}}
    summary = " ".join((result.summary or "Finished the files.").split())[:350] if result.ok else ""
    return {"ok": result.ok, "summary": summary,
            "error": result.error, "files": result.files, "agent_work": result.as_dict()}
