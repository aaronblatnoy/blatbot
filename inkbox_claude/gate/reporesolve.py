"""Which repo a dev ask means, checked against what GitHub really returns.

A deployed address or a service name (a Cloudflare Worker called shop-api, a vercel.app host) is a
hint, never a repo name. Every path that starts dev work resolves its repo here first:

* the hint and any address in the ask are turned into names (``shop-api.acme.workers.dev``
  is ``shop-api``);
* the candidates are only repos GitHub lists for the owners the owner reaches (his own account and every
  org he belongs to), never a patient-data repo;
* a repo scores by its own name (all the hint's words in it), and ``repo_aliases.yaml`` can pin an
  address to its repos;
* several real repos that fit are told apart by the ask's own words (a UI bug belongs in the front
  end, an endpoint in the back end);
* when that still leaves several, or none, the answer is a short list of real repos to ask the owner
  about (the ask tool's options, which are buttons), never a guess and never an error.

Code decides; no model is involved.
"""
from __future__ import annotations
from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private as _private  # noqa: F401

import asyncio
import concurrent.futures
import difflib
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from .outcomes import ASK_TOOL_NAME as _ASK_TOOL_NAME

logger = logging.getLogger(__name__)

ALIASES_FILE = Path(__file__).with_name("repo_aliases.yaml")
MAX_CHOICES = 4

# Words in an address that say where it is hosted, not what it is.
_HOST_NOISE = {"www", "com", "dev", "org", "net", "io", "app", "workers", "pages", "vercel", "netlify",
               "herokuapp", "web", "github", "https", "http", "the", "and", "for", "repo"}
_GENERIC_HOSTS = ("github.com", "githubusercontent.com", "google.com", "docs.google.com", "t.me", "telegram.org")

# What each kind of repo is called, and the words of an ask that belong to it.
_ROLE_NAMES = {
    "frontend": {"frontend", "front", "web", "ui", "client", "site", "website", "dashboard", "portal"},
    "backend": {"backend", "back", "api", "server", "service", "worker"},
    "mcp": {"mcp"},
}
_ROLE_WORDS = {
    "frontend": {"ui", "ux", "page", "pages", "screen", "button", "buttons", "scroll", "scrolls", "layout", "dashboard",
                 "display", "displays", "click", "clicks", "tab", "tabs", "table", "modal", "form", "style", "css",
                 "label", "font", "column", "columns", "row", "rows", "sidebar", "menu", "panel", "view", "icon",
                 "text", "hover", "dropdown", "filter", "filters", "sort", "frontend", "website", "link", "links"},
    "backend": {"api", "endpoint", "endpoints", "database", "db", "query", "sql", "backend", "server", "migration",
                "route", "routes", "cron", "webhook", "schema", "auth", "permission", "permissions"},
    "mcp": {"mcp", "tool", "tools"},
}


@dataclass
class Resolution:
    slug: str = ""                                  # the one real repo, "" when not settled
    choices: List[str] = field(default_factory=list)  # real repos to ask about (up to four)

    @property
    def ok(self) -> bool:
        return bool(self.slug)


Lister = Callable[[Tuple[str, ...]], Awaitable[Dict[str, List[str]]]]


def _tokens(text: str) -> List[str]:
    return [t for t in re.split(r"[^a-z0-9]+", (text or "").lower()) if t]


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def service_names(text: str) -> List[str]:
    """Names an address stands for: the first label of each host in `text`
    (``shop-api.acme.workers.dev`` -> ``shop-api``), in order, no repeats."""
    out: List[str] = []
    for host in re.findall(r"(?:https?://)?((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?:[/:?#\s]|$)", text or ""):
        host = host.lower()
        if any(host == g or host.endswith("." + g) for g in _GENERIC_HOSTS):
            continue
        label = host.split(".")[0]
        if label and label not in _HOST_NOISE and label not in out:
            out.append(label)
    return out


def load_aliases(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The address -> repos table: the instance's own (private/reporesolve.yaml `aliases`) and then
    repo_aliases.yaml, or only `path` when one is given. A missing or broken file means no aliases."""
    own = [] if path else list(_private("reporesolve", "aliases", []) or [])
    try:
        import yaml
        data = yaml.safe_load((path or ALIASES_FILE).read_text()) or {}
        rows = own + list(data.get("aliases") or [])
        return [r for r in rows if isinstance(r, dict) and r.get("names") and r.get("repos")]
    except Exception:  # noqa: BLE001
        logger.warning("[repo] repo_aliases.yaml could not be read", exc_info=True)
        return [r for r in own if isinstance(r, dict) and r.get("names") and r.get("repos")]


def role_of(name: str) -> str:
    toks = set(_tokens(name))
    for role, words in _ROLE_NAMES.items():
        if toks & words:
            return role
    return ""


def wanted_role(task: str) -> str:
    """The kind of repo the ask's own words point at, or "" when they do not point at one."""
    words = _tokens(task)
    scores = {role: sum(1 for w in words if w in vocab) for role, vocab in _ROLE_WORDS.items()}
    best = max(scores.values())
    top = [r for r, s in scores.items() if s == best]
    return top[0] if best >= 1 and len(top) == 1 else ""


def _score(name: str, repo: str) -> int:
    """How well a hint name fits a repo's own name: 0 is no fit."""
    a, b = _norm(name), _norm(repo)
    if not a or not b:
        return 0
    if a == b:
        return 100
    ta = [t for t in _tokens(name) if t not in _HOST_NOISE]
    tb = set(_tokens(repo))
    if len(ta) >= 1 and all(t in tb for t in ta):
        return 60 + 5 * len(ta)
    if len(b) >= 4 and b in a:
        return 40
    return 0


def _canon(slug: str, real: List[str]) -> str:
    low = slug.lower()
    return next((s for s in real if s.lower() == low), "")


def decide(hint: str, task: str, real: List[str], aliases: Optional[List[Dict[str, Any]]] = None) -> Resolution:
    """Pure decision over the real repo list. `real` holds owner/name slugs GitHub returned."""
    hint = (hint or "").strip().strip("`'\" ")
    hint = re.sub(r"^(?:https?://)?(?:www\.)?github\.com/", "", hint, flags=re.I)
    hint = re.sub(r"\.git$|/+$", "", hint)
    if re.match(r"^[\w.-]+/[\w.-]+$", hint):
        hit = _canon(hint, real)
        if hit:
            return Resolution(slug=hit)
        hint = hint.split("/", 1)[1]
    names = [hint] if hint and not service_names(hint) else []
    names += service_names(hint) + service_names(task)
    names = list(dict.fromkeys(n for n in names if n))
    if not real:
        return Resolution()
    want = wanted_role(task)

    # Pinned addresses first: the table says which repos an address is.
    pinned: List[str] = []
    for row in aliases or []:
        keys = {_norm(str(k)) for k in row["names"]}
        if any(_norm(n) in keys for n in names):
            pinned += [c for c in (_canon(str(r), real) for r in row["repos"]) if c and c not in pinned]
    scored: Dict[str, int] = {}
    for slug in real:
        repo = slug.split("/", 1)[1]
        best = max((_score(n, repo) * (3 if i == 0 else 2) // 3 for i, n in enumerate(names)), default=0)
        if best:
            scored[slug] = best
    for slug in pinned:
        scored[slug] = max(scored.get(slug, 0), 90)
    if not scored:
        # Nothing fits by name: offer the closest real names, so the question has buttons.
        probe = _norm(names[0]) if names else ""
        close = sorted(real, key=lambda s: -difflib.SequenceMatcher(None, probe, _norm(s.split("/", 1)[1])).ratio())
        close = [s for s in close if probe and difflib.SequenceMatcher(
            None, probe, _norm(s.split("/", 1)[1])).ratio() >= 0.5]
        return Resolution(choices=close[:MAX_CHOICES])
    top = max(scored.values())
    best = sorted([s for s, v in scored.items() if v == top] if top >= 100 else
                  [s for s, v in scored.items() if v >= top - 40], key=lambda s: (-scored[s], s.lower()))
    if len(best) == 1:
        return Resolution(slug=best[0])
    if want:
        fits = [s for s in best if role_of(s.split("/", 1)[1]) == want]
        if len(fits) == 1:
            return Resolution(slug=fits[0])
    return Resolution(choices=best[:MAX_CHOICES])


async def _listing(allowed: Tuple[str, ...]) -> Dict[str, List[str]]:
    """{owner: [repo names]} for the owners the owner reaches (patient-data owners left out)."""
    from . import codework
    owners = [o for o in await codework.account_owners() if o.lower() not in codework._PATIENT_OWNERS]
    if allowed != codework.ALL:
        owners = [o for o in owners if o.lower() in allowed]
    return {o: await codework.owner_repos(o) for o in owners}


async def resolve(hint: str, task: str = "", *, allowed: Tuple[str, ...] = ("*",),
                  lister: Optional[Lister] = None, aliases: Optional[List[Dict[str, Any]]] = None) -> Resolution:
    from . import codework
    by_owner = await (lister or _listing)(allowed)
    real = [f"{o}/{n}" for o, names in by_owner.items() for n in names]
    real = [s for s in real if not codework.patient_repo(s)]
    res = decide(hint, task, real, load_aliases() if aliases is None else aliases)
    logger.info("[repo] %r -> %s", hint, res.slug or (res.choices or "nothing"))
    return res


def resolve_sync(hint: str, task: str = "", **kw: Any) -> Resolution:
    """For the one synchronous caller (the permission hook): the same lookup on its own loop in a
    worker thread, so it works whether or not a loop is already running."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(resolve(hint, task, **kw))).result(timeout=180)


async def exists(slug: str) -> bool:
    """GitHub itself says this repo exists (and is readable with the owner's token)."""
    from . import codework
    code, _ = await codework._gh(["repo", "view", slug, "--json", "nameWithOwner"], timeout=45)
    return code == 0


def ask_text(res: Resolution, hint: str) -> str:
    """What the run is told when the repo is not settled: ask the owner once, with real repos as buttons."""
    if res.choices:
        return (f"Which repo is not settled. Ask {_OWNER_FIRST} once with {_ASK_TOOL_NAME} (kind input), one short line, offering "
                f"exactly these as options: {', '.join(res.choices)}. Then call again with repo set to the one he "
                "picks. Nothing started.")
    return (f"No repo {_OWNER_FIRST} can reach matches {hint or 'that'}. Ask {_OWNER_FIRST} once with {_ASK_TOOL_NAME} (kind input), one short "
            "line, which repo he means (no options), then call again with repo set to his answer. Nothing started.")
