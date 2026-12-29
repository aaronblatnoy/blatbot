"""Dev work from chat: the owner asks, Claude Code makes the change and merges the PR.

The owner types, in his own direct chat with Blatbot:

    dev <repo>: <what to change>

for example "dev blatbot: make the stop reply say which request stopped" or
"dev some-owner/some-repo: fix the typo in the README". "dev work <repo>: ..." and
"claude code <repo>: ..." work the same. A repo without an owner is taken under
GATE_DEV_OWNER (default: the owner's account, from the instance's private file).

What happens, by code, never by a model's choice:

* Only the verified approver (is_approver(): his iMessage conversation id or his
  Telegram user id) may start it, and only in a direct chat. Anyone else typing the
  phrase gets one refusal line and nothing runs.
* Blatbot answers with one "started" line naming the agent's tmux session, then runs
  Claude Code inside that session (agentmux.py; never headless, never without tmux) in
  a fresh git worktree under ~/devwork/wt/<id>, on a new branch cut from the repo's
  default branch. Claude Code runs with the user's normal Claude Code settings on
  the server (network and gh allowed) plus agentmux's guard hook, and is told to make
  the change, push, open a ready PR, wait for checks and squash-merge when green.
  The owner can attach with `tmux attach -t <name>` and type into it.
* The run has no time limit unless GATE_DEV_TIMEOUT_S sets one; at such a
  limit the agent is stopped and the run reports a failure.
* The result is checked against GitHub (gh pr view on the branch), not taken from
  the model's word: Blatbot sends the PR link and a one-line summary, or the failure.
* A session that ends without a PR never loses its work: what it changed is committed to its
  own branch and pushed before the worktree is removed (keep_work), or the worktree stays when
  the push fails; the failure line says where the work is, and Try again starts from there.
* Repos whose name carries the guarded word (the instance's private file) run only when
  his message for that task names it too (standing rule: no work on those repos on the
  server unless he asks for it then).
* One run at a time; a second ask while one runs is told so and nothing starts.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME, private  # noqa: F401
import asyncio
import json
import logging
import os
import re
import shutil
import signal
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_CMD_RE = re.compile(
    r"^\s*(?:dev(?:\s+work)?|claude\s+code)\s+(?:in\s+|on\s+)?"
    r"(?P<repo>[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)?)\s*:\s*(?P<task>\S.*)$",
    re.I | re.S)

_REPO_PART = re.compile(r"^[A-Za-z0-9_.\-]+$")

_lock = asyncio.Lock()


@dataclass
class DevAsk:
    owner: str
    name: str
    task: str
    text: str
    hint: str = ""       # the repo as the asker wrote it (a bare name, owner/name or an address)
    model: str = ""      # the model he named for this agent (gate/agentmodel.py); "" means the bot's main model
    effort: str = ""     # the effort he named for it (agentmodel.EFFORTS); "" means the agent CLI's own default

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass
class DevResult:
    ok: bool
    pr_url: str = ""
    summary: str = ""
    error: str = ""
    seconds: float = 0.0
    deploy: str = ""
    branch: str = ""
    session: str = ""
    # What the coding agent found when the change was not a code change in this repo: the data or
    # settings change that does it and where that lives (NOT_CODE), or the repo it belongs in
    # (ELSEWHERE). codework hands either on as the next step of the same work (handoff.py).
    not_code: str = ""
    where: str = ""
    elsewhere: str = ""
    finding: str = ""
    proof: dict = field(default_factory=dict)
    detail: str = ""     # the end of the agent's own report, for whoever carries a finding on
    timed_out: bool = False   # stopped at the time limit (codework offers no Try again then)
    model: str = ""      # the model the agent ran on
    limit: dict = field(default_factory=dict)   # the usage limit it hit: {model, reset, raw} (gate/agentmodel.py)
    # Where unfinished work of a session that ended without a PR was kept (keep_work): the branch it was
    # committed and pushed to, or, when that push failed, the worktree left in place. Never thrown away.
    kept: str = ""
    kept_path: str = ""
    # mode "pr": ok means the pull request is OPEN and waits for the owner's yes, never that it was merged.
    opened: bool = False

    def kept_line(self) -> str:
        if self.kept and not self.kept_path:
            return f"The work so far is kept on branch {self.kept}."
        if self.kept_path:
            return f"The work so far is kept on the server in {self.kept_path}."
        return ""

    def line(self) -> str:
        if self.ok and self.opened:
            # Only open: the session's record says what is true now; it says merged once the merge has happened
            # (codework.perform_merge, agentmux.note_result).
            return f"Ready to merge, waiting for {_OWNER_FIRST}'s yes: {self.pr_url} {self.summary}".strip()
        if self.ok:
            return f"Merged: {self.pr_url} {self.summary}".strip()
        if self.pr_url:
            return f"Not merged: {self.pr_url} {self.error} {self.kept_line()}".strip()
        return f"{plain_failure(self.error)} {self.kept_line()}".strip()


def _limited(limit: dict, model: str, started: float, session: str) -> "DevResult":
    """The result of an agent that stopped on its model's usage limit."""
    from . import agentmodel
    limit = {**limit, "model": limit.get("model") or ""}
    return DevResult(ok=False, error=agentmodel.run_line(limit), seconds=time.time() - started, session=session,
                     model=model, limit=limit)


_RAW = re.compile(r"\bfatal:|\bERROR:|git@|tmux|\.log\b|/home/|Traceback|\bexit code\b|\bblatbot-(?:dev|code)-\d+", re.I)


def plain_failure(error: str) -> str:
    """The one line the owner sees when a dev run does not finish: no git output, session name, run
    number or path. The raw detail stays in the log."""
    error = " ".join((error or "").split())
    if not error or _RAW.search(error):
        error = "it stopped before it finished"
    return f"The change did not go through: {error.rstrip('.')}."


def match(text: str) -> Optional[DevAsk]:
    """The dev-work phrase, or None. Pure text matching, no model."""
    m = _CMD_RE.match(text or "")
    if not m:
        return None
    repo = m.group("repo").strip().rstrip(".")
    task = m.group("task").strip()
    if "/" in repo:
        owner, name = repo.split("/", 1)
    else:
        owner, name = (os.getenv("GATE_DEV_OWNER") or _DEV_OWNER), repo
    if name.endswith(".git"):
        name = name[:-4]
    if not (_REPO_PART.match(owner) and _REPO_PART.match(name)) or name in (".", "..") or len(task) < 3:
        return None
    return DevAsk(owner=owner, name=name, task=task, text=text, hint=m.group("repo").strip())


_DEV_OWNER = private("devwork", "dev_owner", "")
# A repo whose name carries this word runs only when his message names it (empty: no repo is guarded).
GUARDED_WORD = private("devwork", "guarded_word", "")
# The SSH form of a GitHub repository address.
_GH_SSH = "git" + "@github.com"


def repo_guard_blocked(ask: DevAsk) -> bool:
    """A guarded repo runs on the server only when his message names the guarded word."""
    if not GUARDED_WORD or GUARDED_WORD not in ask.name.lower():
        return False
    return GUARDED_WORD not in ask.text.lower()


def busy() -> bool:
    return _lock.locked()


def base_dir() -> Path:
    return Path(os.getenv("GATE_DEV_DIR") or (Path.home() / "devwork"))


def _timeout(env_var: str = "GATE_DEV_TIMEOUT_S", default: float = float("inf"), *, value: Any = None) -> float:
    """Seconds a run may take. A code change has no limit unless GATE_DEV_TIMEOUT_S sets one: it works
    until it is done or really blocked (the owner's rule, 2026-11-26: no time limits on agents;
    2026-12-12 a finished change was killed at 45:00 while it re-ran tests, one step from its PR)."""
    try:
        import math
        seconds = float(value if value is not None else os.getenv(env_var) or default)
        return seconds if seconds > 0 and not math.isnan(seconds) else float(default)
    except (ValueError, TypeError):
        return float(default)


def _bin(name: str) -> str:
    home = Path.home()
    for cand in (home / ".local/bin" / name, home / "bin" / name, Path("/usr/local/bin") / name,
                 Path("/usr/bin") / name):
        if cand.exists():
            return str(cand)
    return shutil.which(name) or name


def _env() -> Dict[str, str]:
    """A clean environment: none of Blatbot's own secrets or settings reach the run."""
    home = str(Path.home())
    keep = {k: os.environ[k] for k in ("LANG", "LC_ALL", "USER", "LOGNAME", "SSH_AUTH_SOCK",
                                       "CLAUDE_CODE_OAUTH_TOKEN") if os.environ.get(k)}
    keep.update({
        "HOME": home,
        "PATH": f"{home}/bin:{home}/.local/bin:/usr/local/bin:/usr/bin:/bin",
        "JEV_NO_DISPATCH": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GH_PROMPT_DISABLED": "1",
        "TERM": "dumb",
    })
    return keep


def proof_env(req_id: Optional[int]) -> Dict[str, str]:
    """What a run's proof needs to come back to its own request: this gateway's local socket and the request
    (gate/localproof.py reads both, so the owner's review of that proof returns to this task)."""
    from . import localproof
    out: Dict[str, str] = {}
    sock = localproof.socket_path()
    if sock:
        out[localproof.SOCKET_ENV] = sock
    if req_id:
        out[localproof.REQUEST_ENV] = str(int(req_id))
    return out


def user_bus_env() -> Dict[str, str]:
    """Where this user's service manager listens, for a deploy step that restarts a user service
    (`systemctl --user restart ...`). _env leaves both out, so that call failed every time with
    "Failed to connect to user scope bus" (2026-12-13). Only what exists on this machine is given."""
    runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    if not os.path.isdir(runtime):
        return {}
    env = {"XDG_RUNTIME_DIR": runtime}
    bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or (
        f"unix:path={runtime}/bus" if os.path.exists(os.path.join(runtime, "bus")) else "")
    if bus:
        env["DBUS_SESSION_BUS_ADDRESS"] = bus
    return env


async def _run(cmd: list, cwd: Optional[str] = None, timeout: float = 300.0,
               extra_env: Optional[Dict[str, str]] = None) -> tuple:
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, env={**_env(), **(extra_env or {})}, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        _kill(proc)
        await proc.wait()
        return 124, "", f"timed out after {int(timeout)}s"
    except asyncio.CancelledError:
        _kill(proc)
        await proc.wait()
        raise
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def _kill(proc: Any) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


PRIVACY_RULE = (
    "If the repository is public, never commit a person's email address, phone number or other private "
    "contact detail in plain text: keep it out of the repo (a hash, an environment setting or the app's own "
    "database) and say in the PR how it gets there. Names and GitHub handles already in the repo's history are fine.")


def proof_dir(run_id: str) -> Path:
    """THE one place a coding session saves its proof: <devwork>/proof/<run id>, outside the worktree (so the
    worktree's clean-up never takes it) and kept as long as the session (agentmux sweep). Its brief names it, the
    session may write there (agentmux: --add-dir), and what is there is the build's proof when it ends."""
    return base_dir() / "proof" / str(run_id)


def proof_step(shots: Any) -> str:
    """The brief's proof step: where the pictures go, exactly, and what is collected from there."""
    from . import proof
    return (f"For a visible change, capture the actual live/local result with headless Playwright (never a visible "
            f"browser): a screenshot (PNG), and for animation, a panel opening or closing, or any interaction, also a "
            f"few seconds recorded with Playwright recordVideo and converted to MP4 with ffmpeg. Save every screenshot "
            f"and recording straight into this folder, and nowhere else: {shots}\n"
            f"   It is collected from there as the build's proof when you end (at most {proof.MAX_IMAGES} pictures and "
            f"{proof.MAX_VIDEOS} recordings; a picture of a page with a panel needs its recording too). Save them "
            f"there as soon as you have them, before the final build and push. Inspect the screenshot. For "
            f"backend-only work with no meaningful visible surface, write the specific reason in "
            f"{shots}/{proof.NONVISUAL_FILE} instead. Do not call a visible build done without proof.")


def _pr_prompt(ask: DevAsk, branch: str, default_branch: str, *, revising: bool = False, done_so_far: str = "",
               shots: Any = "") -> str:
    """The coding agent makes and tests the change and opens a PR. It never merges: the merge
    (and with it any deploy) is the one write held for the owner's yes. `done_so_far` (keep_work, a retry)
    is what an earlier session already did on this branch, which this one finishes."""
    step = (f"You are revising the open PR on branch {branch}. Apply the note below on top of what is there."
            if revising else f"Work only in this git worktree (repo {ask.slug}, branch {branch}, cut from {default_branch}).")
    if done_so_far and not revising:
        step = (f"Work only in this git worktree (repo {ask.slug}, branch {branch}, cut from {default_branch}). An "
                f"earlier session already did part of this change on this branch and ended before it finished; that "
                f"work is committed here. What it did:\n{done_so_far}\nKeep that work. Check it, finish the change, "
                f"build and test it, commit, push the branch and open the PR.")
    return f"""You are making one code change for {_OWNER_FIRST}'s assistant. {step}
Do not touch any other directory, repo or branch.

The change, with every detail you were given:
{ask.task}

Do all of this yourself, without asking anything (nobody can answer):
1. Read the repo's CLAUDE.md / README first if present. Find where the thing lives yourself
   (grep the code, read the config, the docs and the git history); never stop to ask where it is.
2. Make the change, keeping it to what was asked. {PRIVACY_RULE}
3. {proof_step(shots)}
   Run the repo's quick checks (tests, lint, type check) if there are any and fix what you broke.
4. Commit on {branch} with a clear message and `git push -u origin {branch}`.
5. {"The PR already exists; pushing updates it." if revising else f"Open a ready (not draft) PR into {default_branch} with `gh pr create`; its body says what changed and how it was checked."}
6. Wait for the PR's checks (`gh pr checks --watch`, skip if the repo has none). If one fails, read why,
   fix it and push again.
7. NEVER merge the PR, never enable auto-merge, never deploy, never restart services, never push to
   {default_branch}, never send email, SMS or chat messages. Merging is {_OWNER_FIRST}'s decision.
8. If, once you have looked, the change is not a code change at all (it is data: a row in a database
   table, an entry in a member, access or allow list, a role, a value set in a service's dashboard or
   settings), commit nothing and end with the NOT_CODE line alone. If it is code but belongs in a
   different repo (for example the API that the web app calls), commit nothing here and end with the
   ELSEWHERE line alone. Someone else carries it on from your line, so make it exact.

End your output with these two lines (or the FAILED, NOT_CODE or ELSEWHERE line alone):
DEPLOY: <the exact shell command, from this repo's own README/docs, that deploys {default_branch} once the PR is merged, run from a clean checkout of {default_branch}; or "none" if merging deploys by itself or the repo is not deployed>
RESULT: <pr url> | <what merging it does, as a phrase starting with an -ing verb, e.g. "adding Dana Lee to the member list">
NOT_CODE: <the exact data change that does it, with every value, e.g. "add Dana Lee (her email) to the app's access list"> | <where that is decided: the repo, table, list or setting, e.g. "the access_list table of owner/app-api, read by its sign-in">
ELSEWHERE: <owner/repo where the change belongs> | <one-line reason>
FAILED: <one-line reason>
"""


def _prompt(ask: DevAsk, branch: str, default_branch: str, done_so_far: str = "", shots: Any = "") -> str:
    earlier = (f"An earlier session already did part of this on this branch and ended before it finished; that work is "
               f"committed here. What it did:\n{done_so_far}\nKeep it, check it, and finish the work below.\n"
               if done_so_far else "")
    return f"""You are doing one piece of dev work {_OWNER_FIRST} asked for by chat. Work only in this
git worktree (repo {ask.slug}, branch {branch}, cut from {default_branch}). Do not touch any
other directory, repo or branch.
{earlier}
His request, in his words:
{ask.task}

Do all of this yourself, without asking anything (nobody can answer):
1. Read the repo's CLAUDE.md / README first if present, then make the change. Keep it to
   what he asked.
2. {proof_step(shots)}
   Run the repo's quick checks if there are any (tests, lint) and fix what you broke.
3. Commit on {branch} with a clear message, then `git push -u origin {branch}`.
4. Open a ready (not draft) PR into {default_branch} with `gh pr create`.
5. Wait for the PR's checks (`gh pr checks --watch`, skip if the repo has none). If a check
   fails, read why, fix it, push again. When checks pass (or there are none), merge with
   `gh pr merge --squash --delete-branch`.
6. Never send email, SMS or chat messages, never deploy or restart services, never force-push
   to {default_branch}.

Your LAST line of output must be exactly one of:
RESULT: <pr url> | <one-line summary of what changed>
FAILED: <one-line reason>
"""


async def _default_branch(mirror: Path) -> str:
    code, out, _ = await _run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd=str(mirror))
    if code == 0 and out.strip().startswith("origin/"):
        return out.strip().split("/", 1)[1]
    await _run(["git", "remote", "set-head", "origin", "--auto"], cwd=str(mirror))
    code, out, _ = await _run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], cwd=str(mirror))
    return out.strip().split("/", 1)[1] if code == 0 and "/" in out else "main"


BRANCH = "blatbot/dev-"          # a run's branch: blatbot/dev-<run id>
BRANCH_FLAT = "blatbot-dev-"      # the same in a repo that has a branch named `blatbot`


def branch_names(run_id: str) -> list:
    """Every name a run's branch can have, the usual one first."""
    return [f"{BRANCH}{run_id}", f"{BRANCH_FLAT}{run_id}"]


async def _new_branch(mirror: Path, run_id: str) -> str:
    """The branch a new run works on: `blatbot/dev-<run id>`, or `blatbot-dev-<run id>` in a repo that has a
    branch named `blatbot`. Git keeps a branch as a file, so `blatbot` and `blatbot/dev-...` cannot both
    exist: in this bot's own repo (default branch `blatbot`) every run failed with "a working copy could
    not be made" (2026-12-12, two of the owner's requests)."""
    for ref in ("refs/heads/blatbot", "refs/remotes/origin/blatbot"):
        code, _, _ = await _run(["git", "show-ref", "--verify", "--quiet", ref], cwd=str(mirror))
        if code == 0:
            return f"{BRANCH_FLAT}{run_id}"
    return f"{BRANCH}{run_id}"


async def _prepare(ask: DevAsk, run_id: str, existing: str = "", kept: str = "", kept_path: str = "") -> tuple:
    """Mirror clone (kept between runs) + a fresh worktree on a new branch (or on `existing`, an
    open PR's branch being revised, or on `kept`, the branch an earlier session's unfinished work was
    kept on; `kept_path` is that session's own worktree when its push failed, used as it is)."""
    from . import reporesolve
    # A slug GitHub does not return never gets as far as a clone, a worktree or a session.
    if not await reporesolve.exists(ask.slug):
        logger.warning("[dev %s] %s is not a repo GitHub returns", run_id, ask.slug)
        raise RuntimeError(f"{ask.slug} is not a repo on GitHub")
    root = base_dir()
    (root / "repos").mkdir(parents=True, exist_ok=True)
    (root / "wt").mkdir(parents=True, exist_ok=True)
    mirror = root / "repos" / f"{ask.owner}__{ask.name}"
    if not (mirror / ".git").exists():
        code, _, err = await _run(["git", "clone", "-q", f"{_GH_SSH}:{ask.slug}.git", str(mirror)], timeout=600)
        if code != 0:
            logger.warning("[dev %s] clone of %s failed: %s", run_id, ask.slug, err.strip()[:300])
            raise RuntimeError(f"{ask.slug} could not be copied to the server")
    code, _, err = await _run(["git", "fetch", "-q", "--prune", "origin"], cwd=str(mirror), timeout=300)
    if code != 0:
        logger.warning("[dev %s] fetch of %s failed: %s", run_id, ask.slug, err.strip()[:300])
        raise RuntimeError(f"{ask.slug} could not be brought up to date")
    default = await _default_branch(mirror)
    wt = root / "wt" / run_id
    if kept and kept_path and Path(kept_path).is_dir():
        return mirror, Path(kept_path), kept, default
    if kept and not existing:
        branch = kept
        code, _, err = await _run(["git", "show-ref", "--verify", "--quiet", f"refs/remotes/origin/{kept}"], cwd=str(mirror))
        start = f"origin/{kept}" if code == 0 else kept
        code, _, err = await _run(["git", "worktree", "add", "-q", "-B", branch, str(wt), start], cwd=str(mirror))
        if code != 0:
            logger.warning("[dev %s] worktree on the kept branch failed: %s", run_id, err.strip()[:300])
            raise RuntimeError("a working copy of the kept work could not be made")
        return mirror, wt, branch, default
    if existing:
        branch = existing
        await _run(["git", "branch", "-D", branch], cwd=str(mirror))
        code, _, err = await _run(["git", "worktree", "add", "-q", "-B", branch, str(wt), f"origin/{branch}"],
                                  cwd=str(mirror))
    else:
        branch = await _new_branch(mirror, run_id)
        code, _, err = await _run(["git", "worktree", "add", "-q", "-b", branch, str(wt), f"origin/{default}"],
                                  cwd=str(mirror))
    if code != 0:
        logger.warning("[dev %s] worktree failed: %s", run_id, err.strip()[:300])
        raise RuntimeError("a working copy could not be made")
    return mirror, wt, branch, default


async def _cleanup(mirror: Path, wt: Path) -> None:
    await _run(["git", "worktree", "remove", "--force", str(wt)], cwd=str(mirror))
    await _run(["git", "worktree", "prune"], cwd=str(mirror))


KEPT_MESSAGE = ("Unfinished work kept from a session that ended early\n\n"
                "The coding session ended before it opened a pull request; everything it had changed is kept here.")


async def keep_work(mirror: Path, wt: Path, branch: str, default: str) -> Dict[str, str]:
    """Before a worktree of a session that ended without a PR is removed: when it holds changes or commits not on
    the remote, everything is committed to the session's own branch and that branch is pushed, and only then is
    the worktree removed. {"kept": branch} then. When the commit or the push fails the worktree stays where it
    is: {"kept": branch, "kept_path": its path}. {} when there was nothing to keep (the worktree is removed as
    before). Never pushes the default branch."""
    if not (Path(wt) / ".git").exists():
        await _cleanup(mirror, wt)
        return {}
    code, changes, _ = await _run(["git", "status", "--porcelain"], cwd=str(wt))
    dirty = code != 0 or bool(changes.strip())
    code, ahead, _ = await _run(["git", "rev-list", "--count", "HEAD", "--not", "--remotes"], cwd=str(wt))
    unpushed = code != 0 or (ahead.strip().isdigit() and int(ahead.strip()) > 0)
    if not dirty and not unpushed:
        await _cleanup(mirror, wt)
        return {}
    if not branch or branch == default:
        logger.warning("[dev] work in %s is kept in place: it is not on a branch of its own", wt)
        return {"kept": branch, "kept_path": str(wt)}
    if dirty:
        await _run(["git", "add", "-A"], cwd=str(wt))
        code, _, err = await _run(["git", "commit", "-q", "-m", KEPT_MESSAGE], cwd=str(wt))
        if code != 0:
            logger.warning("[dev] the unfinished work in %s could not be committed (%s); the worktree stays", wt,
                           err.strip()[:200])
            return {"kept": branch, "kept_path": str(wt)}
    code, _, err = await _run(["git", "push", "-q", "-u", "origin", f"HEAD:refs/heads/{branch}"], cwd=str(wt),
                              timeout=300)
    if code != 0:
        logger.warning("[dev] the unfinished work on %s could not be pushed (%s); the worktree %s stays", branch,
                       err.strip()[:200], wt)
        return {"kept": branch, "kept_path": str(wt)}
    logger.info("[dev] unfinished work kept on branch %s", branch)
    await _cleanup(mirror, wt)
    return {"kept": branch}


async def _done_so_far(mirror: Path, branch: str, default: str) -> str:
    """What an earlier session left on a kept branch: its commits over the default branch and the files changed."""
    _, log, _ = await _run(["git", "log", "--oneline", "-n", "20", f"origin/{default}..{branch}"], cwd=str(mirror))
    _, stat, _ = await _run(["git", "diff", "--stat", f"origin/{default}...{branch}"], cwd=str(mirror))
    text = "\n".join(x for x in (log.strip(), stat.strip()[-2500:]) if x)
    return text or "(its commits are on this branch; read them with git log and git diff)"


def _last_line(text: str) -> str:
    for line in reversed((text or "").strip().splitlines()):
        if line.strip():
            return line.strip()
    return ""


async def _pr_state(ask: DevAsk, branch: str) -> Dict[str, Any]:
    code, out, _ = await _run([_bin("gh"), "pr", "list", "-R", ask.slug, "--head", branch, "--state", "all",
                               "--json", "url,state,title,mergedAt", "-L", "1"])
    if code != 0:
        return {}
    try:
        rows = json.loads(out or "[]")
    except ValueError:
        return {}
    return rows[0] if rows else {}


START_TRIES = 3                 # a session that does not start is started again by itself, this many times in all
START_WAITS = (15.0, 60.0)      # seconds before the second and the third start
_pause = asyncio.sleep          # (tests swap it)


async def run(ask: DevAsk, *, run_id: Optional[str] = None, mode: str = "merge", branch: str = "",
              session: str = "", req_id: Optional[int] = None, kept: str = "", kept_path: str = "",
              on_session: Any = None) -> DevResult:
    """Run one dev task end to end. Never raises (except a shutdown's CancelledError); a failure
    comes back as DevResult.

    mode "merge": the chat "dev <repo>: ..." command, merged when green (the owner typed it himself).
    mode "pr": a code change asked for in conversation; the agent opens a PR and stops, ok means an
    OPEN PR, and the merge is held for the owner's yes (codework.py). `branch` revises that PR's branch.

    The agent always runs inside its own tmux session (agentmux.py), never as a hidden process:
    `session` is a name from agentmux.reserve() (one is reserved here when none is given). When that
    session already ran and a gateway restart cut the wait short, the wait picks it up again. `on_session` is
    called with the new name when a session that did not start is started again under another one.

    `kept` (and `kept_path`): the branch where an earlier session's unfinished work was kept (keep_work). The new
    session starts from it, told what is already done. Every end without a PR keeps its work the same way."""
    from . import agentmux, agentmodel
    run_id = run_id or time.strftime("%Y%m%d-%H%M%S")
    started = time.time()
    # The model he named (in code, from his words and the launch call), else GATE_DEV_MODEL when the
    # instance sets one, else the bot's main model: never the CLI's own default.
    model = (agentmodel.normalize(ask.model) or agentmodel.from_words(ask.text)
             or agentmodel.normalize(os.getenv("GATE_DEV_MODEL")) or agentmodel.default_model())
    effort = agentmodel.normalize_effort(ask.effort) or agentmodel.effort_from_words(ask.text)
    async with _lock:
        log_dir = base_dir() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"{run_id}.log"
        meta = agentmux.load(session) if session else None
        if meta and agentmux.resumable(meta):
            mirror, wt = Path(meta["mirror"]), Path(meta["wt"])
            branch, default = str(meta["branch"]), str(meta["default"])
            mode = str(meta.get("mode") or mode)
            logger.info("[dev %s] picking up tmux session %s again", run_id, session)
        else:
            if meta is not None or not session:
                session = agentmux.reserve("code" if mode == "pr" else "dev", req_id if req_id else run_id)
            try:
                revise = branch
                if kept and not revise:
                    mirror, wt, branch, default = await _prepare(ask, run_id, kept=kept, kept_path=kept_path)
                else:
                    mirror, wt, branch, default = await _prepare(ask, run_id, branch)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[dev %s] prepare failed: %s", run_id, exc)
                return DevResult(ok=False, error=str(exc), seconds=time.time() - started, session=session,
                                 kept=kept, kept_path=kept_path if kept_path and Path(kept_path).is_dir() else "")
            logger.info("[dev %s] %s on %s (from %s), worktree %s, tmux %s, model %s", run_id, ask.slug, branch, default,
                        wt, session, model)
            so_far = await _done_so_far(mirror, branch, default) if kept and not revise else ""
            shots = proof_dir(run_id)
            shots.mkdir(parents=True, exist_ok=True)
            prompt = (_pr_prompt(ask, branch, default, revising=bool(revise), done_so_far=so_far, shots=shots)
                      if mode == "pr" else _prompt(ask, branch, default, so_far, shots=shots))
            from . import profilehold
            try:
                for attempt in range(START_TRIES):
                    try:
                        meta = await agentmux.start(
                            name=session, cwd=str(wt), prompt=prompt, env={**_env(), **proof_env(req_id)}, model=model,
                            mode=mode, default=default, **({"effort": effort} if effort else {}),
                            info={"repo": ask.slug, "title": " ".join(ask.task.split())[:300], "req_id": req_id,
                                  "run_id": run_id, "mirror": str(mirror), "wt": str(wt), "branch": branch,
                                  "model": model, "proof_dir": str(shots)},
                            connections=profilehold.connections_for(f"{ask.task} {ask.slug}"))
                        break
                    except agentmux.UsageLimit:
                        raise
                    except agentmux.AgentMuxError as exc:
                        # Nothing ran, so nothing can be done twice: started again by itself, in a session of its own,
                        # with a longer wait each time. He hears of it only when every start failed.
                        if attempt + 1 >= START_TRIES:
                            raise
                        wait = START_WAITS[min(attempt, len(START_WAITS) - 1)]
                        logger.warning("[dev %s] tmux %s did not start (%s); starting again in %.0f s", run_id, session,
                                       exc, wait)
                        await _pause(wait)
                        session = agentmux.reserve("code" if mode == "pr" else "dev", req_id if req_id else run_id)
                        if on_session is not None:
                            on_session(session)
            except agentmux.UsageLimit as exc:
                logger.warning("[dev %s] %s", run_id, exc)
                return _with_kept(_limited(exc.limit, model, started, session), await _keep(mirror, wt, branch, default, kept))
            except agentmux.AgentMuxError as exc:
                logger.warning("[dev %s] no tmux session, nothing ran: %s", run_id, exc)
                return _with_kept(DevResult(ok=False, error="the coding agent did not start, although it was tried "
                                                            f"{START_TRIES} times ({exc}), so nothing ran", seconds=time.time() - started,
                                            session=session), await _keep(mirror, wt, branch, default, kept))
        # A shutdown cancels this wait; the session and its worktree stay for the next start.
        outcome = await agentmux.wait(meta, timeout=_timeout())
        final = outcome["final"]
        timed_out = outcome["timed_out"]
        if outcome.get("limit"):
            # The account's limit for this model: told plainly with its reset time, never run on another
            # model without his tap (gate/agentmodel.py).
            log_path.write_text(f"tmux session {session} (usage limit)\n\n{final}\n\n--- screen ---\n"
                                f"{agentmux.capture(session, 200)}")
            result = _limited(outcome["limit"], str(meta.get("model") or model), started, session)
            _with_kept(result, await _keep(mirror, wt, branch, default, kept), meta)
            await agentmux.finish(meta, f"{result.error} {result.kept_line()}".strip())
            return result
        log_path.write_text(f"tmux session {session} ({outcome['how']})\n\n{final}\n\n--- screen ---\n"
                            f"{agentmux.capture(session, 200)}")
        last = _last_line(final)
        pr = await _pr_state(ask, branch)
        seconds = time.time() - started
        result = _conclude(ask, mode, final, last, pr, timed_out, seconds, branch, log_path)
        result.session = session
        result.model = str(meta.get("model") or model)
        if result.ok:
            result.proof = collect_proof(meta, wt, run_id)
        if mode == "pr" and not result.ok:
            result.detail = (final or "").strip()[-1500:]
        if result.ok or pr.get("state") == "MERGED":
            await agentmux.finish(meta, result.line())
            await _cleanup(mirror, wt)
            return result
        # Ended without a PR (quiet after being told to finish, a FAILED line, a time limit, an exit): whatever it
        # changed is committed and pushed to its own branch before the worktree goes, or the worktree stays.
        _with_kept(result, await _keep(mirror, wt, branch, default, kept), meta)
        await agentmux.finish(meta, result.line())
        return result


def collect_proof(meta: Dict[str, Any], wt: Path, run_id: str) -> Dict[str, Any]:
    """The build's proof, collected before the worktree goes (proof.collect): everything in the session's proof
    folder, and every file its proof.json names inside its own folders (the worktree, the proof folder, its own
    scratch folder, found by its session id). A file that does not pass is named, logged and left out; the others
    are kept."""
    from . import imagetool, proof
    shots = Path(str((meta or {}).get("proof_dir") or proof_dir(run_id)))
    listed: list = []
    nonvisual = ""
    path = Path(wt) / "proof.json"
    if path.is_file():
        try:
            given = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            logger.warning("[dev %s] proof.json could not be read (%s)", run_id, type(exc).__name__)
            given = {}
        if isinstance(given, dict):
            listed = [str(p) for key in ("images", "videos") for p in (given.get(key) or []) if isinstance(p, str)]
            nonvisual = str(given.get("nonvisual") or "")
    roots = [Path(wt), shots, *proof.scratch_roots(str((meta or {}).get("session_id") or ""))]
    try:
        return proof.collect(shots, listed=listed, roots=roots, dest=imagetool.GENERATED_DIR / "proof",
                             nonvisual=nonvisual, log_as=f"dev {run_id}")
    except Exception:  # noqa: BLE001 - logged; the card says the proof is missing and why
        logger.exception("[dev %s] the proof could not be collected", run_id)
        return {"images": [], "videos": [], "refused": [], "folder": str(shots)}


async def _keep(mirror: Path, wt: Path, branch: str, default: str, started_from: str) -> Dict[str, str]:
    """keep_work; a run that started from kept work still names that branch when it added nothing new."""
    kept = await keep_work(mirror, wt, branch, default)
    return kept or ({"kept": branch} if started_from else {})


def _with_kept(result: DevResult, kept: Dict[str, str], meta: Optional[Dict[str, Any]] = None) -> DevResult:
    """The result, with where its unfinished work was kept (keep_work), also noted on the session so its
    clean-up later never removes a worktree that was kept in place."""
    result.kept = str(kept.get("kept") or "")
    result.kept_path = str(kept.get("kept_path") or "")
    if meta is not None and kept:
        meta.update({"kept": result.kept, **({"kept_path": result.kept_path} if result.kept_path else {})})
    return result


_SLUG = re.compile(r"\b([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\b")


def finding_line(text: str) -> Dict[str, str]:
    """The agent's NOT_CODE or ELSEWHERE line, as {"not_code", "where"} or {"elsewhere", "why"}; {}
    when it wrote neither. The last such line counts."""
    for line in reversed((text or "").splitlines()):
        line = line.strip().strip("`*").strip()
        head, _, rest = line.partition(":")
        key = head.strip().upper().replace(" ", "_")
        if key not in ("NOT_CODE", "ELSEWHERE") or not rest.strip():
            continue
        first, _, second = rest.partition("|")
        first, second = " ".join(first.split()).strip(" .`"), " ".join(second.split()).strip(" `")
        if key == "NOT_CODE":
            return {"not_code": first, "where": second.rstrip(".")}
        slug = _SLUG.search(first)
        if slug:
            return {"elsewhere": slug.group(1).rstrip("."), "why": second.rstrip(".")}
    return {}


def _conclude(ask: DevAsk, mode: str, final: str, last: str, pr: Dict[str, Any], timed_out: bool, seconds: float,
              branch: str, log_path: Path) -> DevResult:
    summary = ""
    if last.upper().startswith("RESULT:"):
        summary = last.split("|", 1)[1].strip() if "|" in last else ""
    if mode == "pr":
        if pr.get("state") == "OPEN" and not last.upper().startswith("FAILED:"):
            logger.info("[dev] PR ready %s in %ds", pr.get("url"), seconds)
            return DevResult(ok=True, pr_url=pr.get("url", ""), summary=summary or pr.get("title", ""),
                             seconds=seconds, deploy=deploy_line(final), branch=branch, opened=True)
        if pr.get("state") == "MERGED":
            # The agent was told never to merge; report it plainly rather than as success.
            return DevResult(ok=False, pr_url=pr.get("url", ""), error="the agent merged the PR itself",
                             seconds=seconds)
    elif pr.get("state") == "MERGED":
        logger.info("[dev] merged %s in %ds", pr.get("url"), seconds)
        return DevResult(ok=True, pr_url=pr.get("url", ""), summary=summary or pr.get("title", ""),
                         seconds=seconds)
    found = finding_line(final) if mode == "pr" and not timed_out and pr.get("state") != "OPEN" else {}
    if found.get("not_code"):
        what, where = found["not_code"], found.get("where", "")
        logger.info("[dev] not a code change in %s: %s (%s)", ask.slug, what, where)
        return DevResult(ok=False, pr_url=pr.get("url", ""), seconds=seconds, not_code=what, where=where,
                         finding=f"{what} ({where})" if where else what,
                         error=f"not a code change in {ask.slug}: {what}" + (f" ({where})" if where else ""))
    if found.get("elsewhere") and found["elsewhere"].lower() != ask.slug.lower():
        logger.info("[dev] %s belongs in %s: %s", ask.slug, found["elsewhere"], found.get("why"))
        return DevResult(ok=False, pr_url=pr.get("url", ""), seconds=seconds, elsewhere=found["elsewhere"],
                         finding=found.get("why", ""),
                         error=f"the change belongs in {found['elsewhere']}, not {ask.slug}")
    if timed_out:
        err = f"stopped at the {int(min(_timeout(), 10**9) // 60)} minute limit"
    elif last.upper().startswith("FAILED:"):
        err = last.split(":", 1)[1].strip()
    elif pr:
        err = f"the PR is {str(pr.get('state', '')).lower()}, not merged"
    else:
        logger.warning("[dev] no PR; log %s", log_path)
        err = "it ended without opening a PR"
    logger.warning("[dev] not merged: %s", err)
    return DevResult(ok=False, pr_url=pr.get("url", ""), error=err, seconds=seconds, timed_out=bool(timed_out))


def deploy_line(text: str) -> str:
    """The DEPLOY: command the agent read from the repo's docs, or "" (none, or not safe to run)."""
    for line in reversed((text or "").splitlines()):
        line = line.strip().strip("`")
        if line.upper().startswith("DEPLOY:"):
            cmd = line.split(":", 1)[1].strip().strip("`").strip()
            if (not cmd or cmd.lower() in ("none", "n/a", "-") or len(cmd) > 300 or "\n" in cmd
                    or re.search(r"\brm\s+-|\bsudo\b|curl[^|]*\|\s*(?:ba)?sh|git\s+push|>\s*/", cmd)):
                return ""
            return cmd
    return ""


CLOUDFLARE_TOKEN = "CLOUDFLARE_API_TOKEN"
NO_CLOUDFLARE = f"no Cloudflare token on this server ({CLOUDFLARE_TOKEN} in ~/blatbot/.env), so it was not deployed"
CLOUDFLARE_TOKEN_FILE = "~/.config/cloudflare/token.env"


def cloudflare_token() -> str:
    """The server's Cloudflare credential, read where it is kept current. Cloudflare lets a command-line login
    deploy but not create a lasting API token, so the credential may be that login's access token: it lasts an hour
    and its file is rewritten each time the login renews. The file is therefore read first, on every use; the value
    this process started with (its environment) can be an hour old and refused. A server with a lasting token and no
    such file reads it as before."""
    try:
        with open(os.path.expanduser(os.getenv("CLOUDFLARE_TOKEN_FILE") or CLOUDFLARE_TOKEN_FILE)) as fh:
            for line in fh:
                key, _, val = line.strip().partition("=")
                if key.strip().removeprefix("export ").strip() == CLOUDFLARE_TOKEN and val.strip().strip("'\""):
                    return val.strip().strip("'\"")
    except OSError:
        pass
    from . import goals
    return goals.env_value(CLOUDFLARE_TOKEN)


def _cloudflare_env(command: str, wt: Path) -> tuple:
    """(env, why not) for a project that publishes to Cloudflare: its command runs wrangler, or the checkout has a
    wrangler config (a publish script of its own). The miss (2026-12-25): a merge he approved went through, wrangler
    was refused because the server held no token, and the site kept its old words until he noticed."""
    from . import goals
    named = "wrangler" in command
    if not named and not any((wt / f"wrangler.{ext}").exists() for ext in ("jsonc", "json", "toml")):
        return {}, ""
    token = cloudflare_token()
    if not token:
        return {}, (NO_CLOUDFLARE if named else "")
    return {CLOUDFLARE_TOKEN: token}, ""


async def _deploy_env(ask: DevAsk, command: str, wt: Path) -> tuple:
    """Only the deploy step gets a deploy credential (never the coding agent). A Vercel deploy from a
    clean checkout is pointed at the existing project named like the repo, so it can never create a
    new one: VERCEL_TOKEN from Blatbot's env, the team from the command's --scope."""
    if "vercel" not in command:
        return _cloudflare_env(command, wt)
    token = (os.getenv("VERCEL_TOKEN") or "").strip()
    if not token:
        return {}, "no Vercel token on this server (VERCEL_TOKEN in ~/blatbot/.env), so it was not deployed"
    env = {"VERCEL_TOKEN": token}
    if (wt / ".vercel" / "project.json").exists():
        return env, ""
    scope = re.search(r"--scope[= ]+(\S+)", command)
    team = scope.group(1) if scope else (os.getenv("VERCEL_TEAM_ID") or "")
    import urllib.request
    url = f"https://api.vercel.com/v9/projects/{ask.name}" + (f"?teamId={team}" if team else "")
    try:
        def fetch() -> Dict[str, Any]:
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode())
        project = await asyncio.to_thread(fetch)
    except Exception as exc:  # noqa: BLE001
        return {}, f"no Vercel project named {ask.name} could be read ({type(exc).__name__}), so it was not deployed"
    env.update(VERCEL_PROJECT_ID=str(project.get("id") or ""), VERCEL_ORG_ID=str(project.get("accountId") or team))
    if not env["VERCEL_PROJECT_ID"]:
        return {}, f"no Vercel project named {ask.name}, so it was not deployed"
    return env, ""


async def deploy(ask: DevAsk, command: str, *, run_id: Optional[str] = None) -> tuple:
    """Run the approved deploy command from a clean checkout of the default branch. (ok, tail)."""
    run_id = run_id or time.strftime("%Y%m%d-%H%M%S") + "-deploy"
    async with _lock:
        root = base_dir()
        mirror = root / "repos" / f"{ask.owner}__{ask.name}"
        try:
            if not (mirror / ".git").exists():
                code, _, err = await _run(["git", "clone", "-q", f"{_GH_SSH}:{ask.slug}.git", str(mirror)], timeout=600)
                if code != 0:
                    return False, f"could not clone: {err.strip()[:200]}"
            await _run(["git", "fetch", "-q", "--prune", "origin"], cwd=str(mirror), timeout=300)
            default = await _default_branch(mirror)
            wt = root / "wt" / run_id
            code, _, err = await _run(["git", "worktree", "add", "-q", "--detach", str(wt), f"origin/{default}"],
                                      cwd=str(mirror))
            if code != 0:
                return False, f"could not check out {default}: {err.strip()[:200]}"
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        try:
            env, why = await _deploy_env(ask, command, wt)
            if why:
                return False, why
            code, out, err = await _run(["bash", "-lc", command], cwd=str(wt),
                                        timeout=_timeout("GATE_DEPLOY_TIMEOUT_S", 20 * 60),
                                        extra_env={**user_bus_env(), **env})
            (root / "logs").mkdir(parents=True, exist_ok=True)
            (root / "logs" / f"{run_id}.log").write_text(f"$ {command}\n{out}\n{err}")
            if code == 0:
                return True, " ".join((out + " " + err).split())[-240:]
            # What the owner reads is one plain sentence made from the output's class (gate/deployfail.py); the
            # output itself stays in the log (the owner, 2026-12-13, was shown git and systemctl output as the reason).
            from . import deployfail
            why = deployfail.classify(f"{out}\n{err}", code)
            logger.warning("[dev %s] the deploy failed (%s)", run_id, why.cls)
            return False, why
        finally:
            await _cleanup(mirror, wt)


def started_line(ask: DevAsk, session: str = "") -> str:
    return f"Started dev work on {ask.slug}. I will send the PR link when it is merged."


def _cli() -> None:
    """Direct executor test: python -m inkbox_claude.gate.devwork 'dev owner/repo: task'"""
    import sys
    logging.basicConfig(level=logging.INFO)
    ask = match(" ".join(sys.argv[1:]))
    if ask is None:
        raise SystemExit("usage: devwork 'dev <owner/repo>: <task>'")
    if repo_guard_blocked(ask):
        raise SystemExit(f"{GUARDED_WORD.capitalize()} repo not named in the message; refused")
    result = asyncio.run(run(ask))
    print(result.line())
    raise SystemExit(0 if result.ok else 1)


if __name__ == "__main__":
    _cli()
