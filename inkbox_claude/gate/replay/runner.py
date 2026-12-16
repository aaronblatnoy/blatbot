"""Run every case against a checkout, check the expectations, print one table.

    python -m inkbox_claude.gate.replay snapshot            # freeze the live store (read-only pg_dump)
    python -m inkbox_claude.gate.replay run [--code DIR]    # every case, against the code in DIR
    python -m inkbox_claude.gate.replay compare A B         # two runs' tables side by side
    python -m inkbox_claude.gate.replay show RUN CASE       # one case's recorded outcome
    python -m inkbox_claude.gate.replay new EVENT_ID        # a case file to fill in, from an inbox event

The environment is the bot's own (its .env sourced), on the machine the bot runs on. The runner reads the
live database's address from GATE_DB_PATH only to make temporary databases beside it; it never connects to
the live database itself except for `snapshot`, which only dumps it. Every temporary database is named
blatbot_replay_*, and is dropped when its case is done.

A run:

1. restores the frozen dump (private/replays/base.dump) into blatbot_replay_base_<pid>;
2. for each case, copies that into blatbot_replay_c_<pid>_<n> and starts the worker on it in bubblewrap
   (the filesystem read-only, the home folder a throw-away layer, only the job folder writable), with the
   code under test first on the import path and the tool itself copied into the job folder, so a checkout
   that predates the tool can be replayed too;
3. checks the case's expectations against what the worker recorded and drops the copy;
4. stops starting cases once the spend cap (--max-usd) is reached; the cases it did not start are listed;
5. writes the outcomes, logs and the table to private/replays/results/<time>-<label>/, prints the table
   and exits 1 when any case failed or could not run, 0 when every case passed.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

from . import cases as cases_mod
from . import checks

PREFIX = "blatbot_replay_"
CASE_TIMEOUT_S = 900


# ---- where things are ------------------------------------------------------------------------------------

def private_dir() -> str:
    from inkbox_claude import instance
    return os.path.join(str(instance.instance_dir()), "private", "replays")


def _pg_env(url: str, dbname: Optional[str] = None) -> Dict[str, str]:
    """libpq's own variables for a postgresql:// address, so no address or password is ever on a command line."""
    u = urlparse(url)
    env = dict(os.environ)
    env.update({"PGHOST": u.hostname or "127.0.0.1", "PGPORT": str(u.port or 5432),
                "PGUSER": unquote(u.username or ""), "PGPASSWORD": unquote(u.password or ""),
                "PGDATABASE": dbname or u.path.lstrip("/")})
    return env


def _with_db(url: str, name: str) -> str:
    u = urlparse(url)
    return u._replace(path="/" + name).geturl()


def _live_url() -> str:
    url = os.getenv("GATE_DB_PATH") or ""
    if not url.startswith(("postgresql://", "postgres://")):
        raise SystemExit("GATE_DB_PATH must be the bot's Postgres address (source the bot's .env first)")
    return url


def _psql(url: str, sql: str, *, db: str = "postgres") -> None:
    if db != "postgres" and not db.startswith(PREFIX):
        raise RuntimeError("refusing to run SQL on a database that is not a replay copy")
    r = subprocess.run(["psql", "-v", "ON_ERROR_STOP=1", "-q", "-At", "-c", sql], env=_pg_env(url, db),
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"psql failed: {r.stderr.strip()[:300]}")


def _ident(name: str) -> str:
    if not name.startswith(PREFIX) or not name.replace("_", "").isalnum():
        raise RuntimeError(f"not a replay database name: {name}")
    return '"' + name + '"'


# ---- snapshot ------------------------------------------------------------------------------------------

def snapshot(out_dir: str) -> str:
    """pg_dump of the live store (it only reads) into the private folder, with the time it was taken."""
    url = _live_url()
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    path = os.path.join(out_dir, "base.dump")
    tmp = path + ".part"
    taken = time.time()
    r = subprocess.run(["pg_dump", "-Fc", "--no-owner", "--no-acl", "-f", tmp], env=_pg_env(url),
                       capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise SystemExit(f"pg_dump failed: {r.stderr.strip()[:300]}")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    with open(os.path.join(out_dir, "base.json"), "w") as f:
        json.dump({"taken_at": taken, "taken": time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(taken))}, f)
    return path


# ---- one case ------------------------------------------------------------------------------------------

def _tool_copy(job: str) -> str:
    """The replay package copied beside the job as `blatbot_replay`, importable whatever the code under test."""
    src = os.path.dirname(os.path.abspath(__file__))
    dest = os.path.join(job, "tool", "blatbot_replay")
    os.makedirs(dest, exist_ok=True)
    for name in os.listdir(src):
        if name.endswith(".py"):
            shutil.copy2(os.path.join(src, name), os.path.join(dest, name))
    return os.path.dirname(dest)


# ---- the Claude login ------------------------------------------------------------------------------------
#
# The bot's Claude runs use the machine's Claude login (~/.claude/.credentials.json). Its access token lasts a few
# hours; the first Claude process to find it expired refreshes it, and the refresh replaces the login's one-time
# refresh token. Inside the sandbox the home folder is a throw-away layer, so a refresh made there is lost while the
# old refresh token is already spent: the machine's login, the bot's own, stops working (2026-12-15: a long replay
# crossed an expiry and signed the bot out). So no case starts unless the login outlives it: before a run the
# login is refreshed here, outside the sandbox, where the refresh is kept as it always is, when it would expire
# within LOGIN_MARGIN_S; a case is not started when the login would expire before the case could end.

LOGIN_FILE = os.path.join(".claude", ".credentials.json")
LOGIN_MARGIN_S = 90 * 60


def login_expires_at(home: str = "") -> Optional[float]:
    """When the machine's Claude login expires (epoch seconds), read from its expiry field alone; None when there is
    no such file or field (a login from the environment, or none)."""
    path = os.path.join(home or os.path.expanduser("~"), LOGIN_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        ms = (data.get("claudeAiOauth") or {}).get("expiresAt")
        return float(ms) / 1000.0 if ms else None
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _claude_cli() -> str:
    import claude_agent_sdk
    bundled = os.path.join(os.path.dirname(claude_agent_sdk.__file__), "_bundled", "claude")
    return bundled if os.path.exists(bundled) else (shutil.which("claude") or "claude")


def refresh_login(run: Any = None) -> None:
    """One tool-less Claude turn outside the sandbox: the CLI refreshes the login and keeps it, as it always does."""
    run = run or subprocess.run
    env = {**os.environ, "JEV_NO_DISPATCH": "1"}
    run([_claude_cli(), "-p", "Reply with the single word ok.", "--model", "haiku"], env=env, capture_output=True,
        text=True, timeout=120, cwd=tempfile.gettempdir())


def ensure_login(margin_s: float = LOGIN_MARGIN_S, *, home: str = "", refresh: Any = None,
                 now: Optional[float] = None) -> Tuple[bool, str]:
    """(fine to run, why). A login that expires within margin_s is refreshed first, outside the sandbox."""
    if os.getenv("CLAUDE_CODE_OAUTH_TOKEN") or os.getenv("ANTHROPIC_API_KEY"):
        return True, "the login comes from the environment"
    at = login_expires_at(home)
    if at is None:
        return True, "no login file to keep"
    now = time.time() if now is None else now
    if at - now > margin_s:
        return True, f"the login is good for {int((at - now) // 60)} more minutes"
    try:
        (refresh or refresh_login)()
    except Exception as exc:  # noqa: BLE001
        return False, f"the Claude login could not be refreshed ({type(exc).__name__}); sign in again on this machine"
    at = login_expires_at(home)
    if at is None or at - (time.time() if now is None else now) <= margin_s:
        return False, "the Claude login could not be refreshed; sign in again on this machine before replaying"
    return True, "the login was refreshed before the run"


def _bwrap(job: str, code: str, argv: List[str]) -> List[str]:
    home = os.path.expanduser("~")
    cmd = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
           "--overlay-src", home, "--tmp-overlay", home, "--bind", job, job]
    if not os.path.realpath(code).startswith(home + os.sep):
        cmd += ["--ro-bind", code, code]
    return cmd + ["--die-with-parent", "--chdir", job] + argv


def run_case(case: Dict[str, Any], *, code: str, python: str, job: str, base_db: str, url: str,
             n: int, lock: threading.Lock, sandbox: bool = True, observe: bool = False, rep: int = 0,
             understand: str = "", brain: bool = True) -> Dict[str, Any]:
    name = f"{PREFIX}c_{os.getpid()}_{n}"
    stem = case["id"] + (f".r{rep}" if rep else "")
    out = os.path.join(job, "outcomes", f"{stem}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    started = time.time()
    with lock:
        _psql(url, f"CREATE DATABASE {_ident(name)} TEMPLATE {_ident(base_db)}")
    try:
        case_file = os.path.join(job, "cases", f"{case['id']}.yaml")
        env = dict(os.environ)
        env["GATE_DB_PATH"] = _with_db(url, name)
        env.pop("GATE_PG_URL", None)
        env["PYTHONPATH"] = os.pathsep.join([code, os.path.join(job, "tool")])
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        argv = [python, "-m", "blatbot_replay.worker", "--case", case_file, "--out", out, "--code", code]
        if observe:
            argv.append("--observe")
        if understand:
            argv += ["--understand", understand]
        if not brain:
            argv.append("--no-brain")
        cmd = _bwrap(job, code, argv) if sandbox else argv
        try:
            r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=CASE_TIMEOUT_S)
            stderr, code_rc = r.stderr, r.returncode
        except subprocess.TimeoutExpired:
            stderr, code_rc = f"timed out after {CASE_TIMEOUT_S} s", -1
        with open(os.path.join(job, "outcomes", f"{stem}.stderr"), "w") as f:
            f.write(stderr or "")
        if code_rc != 0 or not os.path.exists(out):
            last = [ln for ln in (stderr or "").strip().splitlines() if ln.strip()][-1:] or ["no output"]
            return {"id": case["id"], "rep": rep, "status": "ERROR", "why": f"worker exit {code_rc}: {last[0][:200]}",
                    "checks": [], "usd": 0.0, "seconds": round(time.time() - started)}
        with open(out) as f:
            outcome = json.load(f)
        results = checks.evaluate(case, outcome)
        broken = outcome.get("violations") or outcome.get("errors")
        status = "ERROR" if broken else ("PASS" if all(r["passed"] for r in results) else "FAIL")
        failed = [r for r in results if not r["passed"]]
        why = (failed[0]["says"] + ": " + failed[0]["why"]) if failed else "all checks pass"
        steps = [u for u in outcome.get("understanding") or [] if isinstance(u, dict)]
        return {"id": case["id"], "rep": rep, "status": status, "why": why, "checks": results,
                "usd": float((outcome.get("spend") or {}).get("usd") or 0.0),
                "calls": sum(((outcome.get("spend") or {}).get("calls") or {}).values()),
                "first_seen_s": (outcome.get("timing") or {}).get("first_seen_s"),
                "first_seen": (outcome.get("timing") or {}).get("first_seen"),
                "decided_by": ("step" if any(str(u.get("action") or "").split(":")[0] not in ("", "fallback")
                                              for u in steps) else ("chain (step fell back)" if steps else "chain")),
                "step_action": next((str(u.get("action") or "") for u in reversed(steps)), ""),
                "fidelity": outcome.get("fidelity") or [], "seconds": round(time.time() - started)}
    finally:
        with lock:
            try:
                _psql(url, f"DROP DATABASE IF EXISTS {_ident(name)} WITH (FORCE)")
            except Exception as exc:  # noqa: BLE001
                print(f"warning: could not drop {name}: {exc}", file=sys.stderr)


# ---- a run ---------------------------------------------------------------------------------------------

def _median(xs: List[float]) -> Optional[float]:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    mid = len(xs) // 2
    return xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2


def tally(rows: List[Dict[str, Any]], cases: Dict[str, Dict[str, Any]], runs: int) -> str:
    """Each case's passes out of its runs, the median seconds to the first thing he would see, and the mean model
    spend per message (Claude and DeepSeek priced; TypeSafe calls counted, not priced)."""
    lines = [f"{'CASE':<28} {'GROUP':<12} {'PASS':<6} {'FIRST SEEN':<11} {'$/MSG':<7} LAST FAILURE"]
    by: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(r["id"], []).append(r)
    total_pass = 0
    for cid, rs in by.items():
        c = cases.get(cid, {})
        ok = sum(1 for r in rs if r["status"] == "PASS")
        total_pass += ok
        med = _median([r.get("first_seen_s") for r in rs])
        usd = sum(r.get("usd") or 0.0 for r in rs) / max(1, len(rs))
        fail = next((r["why"] for r in reversed(rs) if r["status"] != "PASS"), "")
        lines.append(f"{cid[:28]:<28} {c.get('group', '')[:12]:<12} {f'{ok}/{len(rs)}':<6} "
                     f"{(f'{med:.1f} s' if med is not None else '-'):<11} {f'${usd:.3f}':<7} {fail[:120]}")
    usd = sum(r.get("usd") or 0.0 for r in rows)
    lines.append(f"{total_pass}/{len(rows)} case runs passed ({len(by)} cases x {runs}); model spend about ${usd:.2f}")
    return "\n".join(lines)


def table(rows: List[Dict[str, Any]], cases: Dict[str, Dict[str, Any]]) -> str:
    lines = [f"{'CASE':<28} {'GROUP':<12} {'RESULT':<7} {'CHECKS':<7} REASON"]
    for r in rows:
        c = cases.get(r["id"], {})
        n = len(r.get("checks") or [])
        ok = sum(1 for x in r.get("checks") or [] if x["passed"])
        lines.append(f"{r['id'][:28]:<28} {c.get('group', '')[:12]:<12} {r['status']:<7} "
                     f"{(f'{ok}/{n}' if n else '-'):<7} {r['why'][:150]}")
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in ("PASS", "FAIL", "ERROR", "SKIPPED")}
    usd = sum(r.get("usd") or 0.0 for r in rows)
    calls = sum(r.get("calls") or 0 for r in rows)
    lines.append(f"{counts['PASS']} passed, {counts['FAIL']} failed, {counts['ERROR']} could not run, "
                 f"{counts['SKIPPED']} not started; model spend about ${usd:.2f} ({calls} model calls)")
    return "\n".join(lines)


def run(args: argparse.Namespace) -> int:
    base_dir = args.dir or private_dir()
    cases = cases_mod.load_dir(os.path.join(base_dir, "cases"), args.case or [])
    if not cases:
        print("no cases")
        return 1
    dump = os.path.join(base_dir, "base.dump")
    if not os.path.exists(dump):
        raise SystemExit(f"no frozen store at {dump}: run `snapshot` first")
    with open(os.path.join(base_dir, "base.json")) as f:
        taken = float(json.load(f)["taken_at"])
    url = _live_url()
    code = os.path.realpath(args.code or os.getcwd())
    if not os.path.isdir(os.path.join(code, "inkbox_claude", "gate")):
        raise SystemExit(f"{code} is not a checkout of the bot")
    if not args.no_sandbox:
        ok, why = ensure_login()
        print(f"claude login: {why}", file=sys.stderr, flush=True)
        if not ok:
            raise SystemExit(why)
    label = args.label or os.path.basename(code)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    results_dir = os.path.join(base_dir, "results", f"{stamp}-{label}")
    job = tempfile.mkdtemp(prefix="blatbot-replay-")
    os.chmod(job, 0o700)
    _tool_copy(job)
    os.makedirs(os.path.join(job, "cases"))
    import yaml
    for c in cases:
        with open(os.path.join(job, "cases", f"{c['id']}.yaml"), "w") as f:
            yaml.safe_dump({k: v for k, v in c.items() if k != "expect"} | {
                "expect": [{"says": e["says"], "check": {e["check"]: e["arg"]}} for e in c["expect"]]}, f,
                allow_unicode=True, sort_keys=False)
    base_db = f"{PREFIX}base_{os.getpid()}"
    lock = threading.Lock()
    rows: List[Dict[str, Any]] = []
    spent = [0.0]
    try:
        _psql(url, f"CREATE DATABASE {_ident(base_db)}")
        r = subprocess.run(["pg_restore", "--no-owner", "--no-acl", "-j", "4", "-d", base_db, dump],
                           env=_pg_env(url, base_db), capture_output=True, text=True, timeout=1800)
        real_errors = [ln for ln in (r.stderr or "").splitlines() if "ERROR:" in ln
                       and "transaction_timeout" not in ln]   # a newer pg_dump's setting an older server lacks
        if r.returncode != 0 and real_errors:
            raise SystemExit(f"pg_restore failed: {real_errors[0][:300]}")
        python = args.python or sys.executable

        runs = max(1, int(getattr(args, "runs", 1) or 1))
        understand = str(getattr(args, "understand", "") or "")
        brain = not bool(getattr(args, "no_brain", False))

        def one(i_case: Tuple[int, Tuple[int, Dict[str, Any]]]) -> Dict[str, Any]:
            i, (rep, c) = i_case
            if spent[0] >= args.max_usd:
                return {"id": c["id"], "rep": rep, "status": "SKIPPED",
                        "why": f"spend cap ${args.max_usd:.2f} reached", "checks": [], "usd": 0.0}
            at = login_expires_at() if not args.no_sandbox and not os.getenv("CLAUDE_CODE_OAUTH_TOKEN") else None
            if at is not None and at - time.time() <= CASE_TIMEOUT_S:
                # A refresh inside the sandbox would sign the machine out: this case waits for a later run.
                return {"id": c["id"], "rep": rep, "status": "SKIPPED", "checks": [], "usd": 0.0,
                        "why": "the Claude login expires before this case could end; run again to refresh it first"}
            try:
                got = run_case(c, code=code, python=python, job=job, base_db=base_db, url=url, n=i, lock=lock,
                               sandbox=not args.no_sandbox, observe=args.observe, rep=rep if runs > 1 else 0,
                               understand=understand, brain=brain)
            except Exception as exc:  # noqa: BLE001
                got = {"id": c["id"], "rep": rep, "status": "ERROR", "why": f"{type(exc).__name__}: {exc}"[:200],
                       "checks": [], "usd": 0.0}
            spent[0] += got.get("usd") or 0.0
            print(f"{got['status']:<7} {c['id']}{f' run {rep}' if runs > 1 else ''} ({got.get('seconds', 0)} s, "
                  f"${got.get('usd') or 0:.3f}, first seen {got.get('first_seen_s')} s)", file=sys.stderr, flush=True)
            return got

        # Every case once, then every case again: a run that stops at the spend cap still covers every case.
        order = [(rep, c) for rep in range(1, runs + 1) for c in cases]
        with cf.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            rows = list(pool.map(one, list(enumerate(order))))
    finally:
        try:
            _psql(url, f"DROP DATABASE IF EXISTS {_ident(base_db)} WITH (FORCE)")
        except Exception as exc:  # noqa: BLE001
            print(f"warning: could not drop {base_db}: {exc}", file=sys.stderr)
        os.makedirs(results_dir, mode=0o700, exist_ok=True)
        if os.path.isdir(os.path.join(job, "outcomes")):
            shutil.copytree(os.path.join(job, "outcomes"), os.path.join(results_dir, "outcomes"), dirs_exist_ok=True)
        if not args.keep:
            shutil.rmtree(job, ignore_errors=True)
    by_id = {c["id"]: c for c in cases}
    runs = max(1, int(getattr(args, "runs", 1) or 1))
    text = tally(rows, by_id, runs) if runs > 1 else table(rows, by_id)
    late = [c["id"] for c in cases if float(c.get("at") or 0) > taken]
    with open(os.path.join(results_dir, "summary.json"), "w") as f:
        json.dump({"code": code, "label": label, "base_taken_at": taken, "runs": runs,
                   "understand": str(getattr(args, "understand", "") or ""),
                   "brain": not bool(getattr(args, "no_brain", False)), "rows": rows}, f, indent=1, default=str)
    with open(os.path.join(results_dir, "table.txt"), "w") as f:
        f.write(text + "\n")
    print(text)
    print(f"results: {results_dir}")
    if late:
        print(f"note: the frozen store predates {', '.join(late)}; take a new snapshot")
    return 0 if rows and all(r["status"] == "PASS" for r in rows) else 1


def compare(a: str, b: str, base_dir: str) -> int:
    def load(x: str) -> Dict[str, Any]:
        path = x if os.path.isabs(x) else os.path.join(base_dir, "results", x)
        with open(os.path.join(path, "summary.json")) as f:
            return json.load(f)
    ra, rb = load(a), load(b)

    def grouped(rows: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
        out: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(r["id"], []).append(r)
        return out

    def cell(rs: List[Dict[str, Any]]) -> str:
        if not rs:
            return "-"
        if len(rs) == 1:
            return rs[0].get("status", "-")
        med = _median([r.get("first_seen_s") for r in rs])
        usd = sum(r.get("usd") or 0.0 for r in rs) / len(rs)
        ok = sum(1 for r in rs if r.get("status") == "PASS")
        return f"{ok}/{len(rs)} {f'{med:.1f}s' if med is not None else '-'} ${usd:.3f}"

    left, right = grouped(ra["rows"]), grouped(rb["rows"])
    print(f"{'CASE':<28} {ra['label'][:24]:<24} {rb['label'][:24]:<24} LAST FAILURE ({rb['label'][:18]})")
    for cid in list(dict.fromkeys(list(left) + list(right))):
        x, y = left.get(cid, []), right.get(cid, [])
        why = next((r.get("why") for r in reversed(y) if r.get("status") != "PASS"), "") or ""
        print(f"{cid[:28]:<28} {cell(x):<24} {cell(y):<24} {str(why)[:120]}")
    return 0


def show(run_name: str, case_id: str, base_dir: str, lines: int = 25) -> int:
    path = run_name if os.path.isabs(run_name) else os.path.join(base_dir, "results", run_name)
    with open(os.path.join(path, "outcomes", f"{case_id}.json")) as f:
        o = json.load(f)
    def head(text: Any) -> str:
        return "\n    ".join(str(text or "").splitlines()[:lines])
    print(f"message ({o['message']['mode']}, {o['message']['chat_id']}): {head(o['message']['body'])}")
    print(f"path: {json.dumps(o.get('path'), default=str)[:800]}")
    print(f"task: {o.get('task')}")
    for r in o.get("requests") or []:
        print(f"request #{r['id']} {'new' if r.get('new') else 'changed'} [{r.get('was_state')} -> {r.get('state')}]: "
              f"{r.get('name')} | scopes: {', '.join(r.get('scopes') or [])}")
    for s in o.get("sent") or []:
        flag = "" if not s.get("after_freeze") else " (after the turn)"
        print(f"sent to {s['target']}{flag}{' CARD' if s.get('card') else ''}: {head(s['text'])}"
              + (f"\n    buttons: {s['buttons']}" if s.get("buttons") else ""))
    for run in o.get("runs") or []:
        print(f"run #{run.get('request_id')} model={run.get('model')} tools={len(run.get('allowed_tools') or [])} "
              f"servers={run.get('servers')}")
        print(f"  instructions:\n    {head(run.get('system'))}")
        print(f"  prompt:\n    {head(run.get('prompt'))}")
        for c in run.get("tool_calls") or []:
            print(f"  call {c['tool']} read={c['read']} {json.dumps(c.get('args'), default=str)[:300]}")
    for note in o.get("fidelity") or []:
        print(f"fidelity: {note}")
    for v in o.get("violations") or []:
        print(f"VIOLATION: {v}")
    for e in o.get("errors") or []:
        print(f"ERROR: {e}")
    for u in o.get("understanding") or []:
        print(f"understanding ({u.get('mode')}, {u.get('model')}, {u.get('seconds')} s, ${u.get('usd')}, "
              f"{u.get('facts')} memory facts): {u.get('action')}")
        print(f"  decision: {json.dumps(u.get('decision'), ensure_ascii=False, default=str)[:1500]}")
        if u.get("guard"):
            print(f"  guard: {json.dumps(u.get('guard'), ensure_ascii=False, default=str)[:400]}")
        if u.get("error"):
            print(f"  error: {u.get('error')}")
    print(f"timing: {o.get('timing')}")
    print(f"spend: {o.get('spend')}")
    return 0


def new_case(event_id: int, base_dir: str) -> int:
    """Print a case file to fill in for one inbox event (read from the live store, read-only)."""
    url = _live_url()
    import psycopg
    with psycopg.connect(url) as conn:
        conn.execute("SET default_transaction_read_only = on")
        row = conn.execute("SELECT id, chat_id, mode, body, created_at FROM inbox_events WHERE id=%s",
                           (event_id,)).fetchone()
    if row is None:
        raise SystemExit(f"no inbox event {event_id}")
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(row[4])))
    print(f"# {when} {row[1]} ({row[2]})")
    print("# " + "\n# ".join(str(row[3]).splitlines()[-6:]))
    print(f"id: \ntitle: \ngroup: works\nevents: [{row[0]}]\nexpect:\n  - says: \n    check: ")
    return 0
