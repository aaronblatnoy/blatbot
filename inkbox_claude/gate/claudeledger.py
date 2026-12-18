"""Claude ledger: what the owner did in his Claude Code sessions on his Mac, written into the bot's brain.

Before this, nothing from his Claude Code work reached long-term memory: only the bot's own chats and
the ledgers of his Telegram and mail did. This file has two halves, so one copy runs on both machines
(stdlib only on the Mac half, like ccsessions.py):

  collect / push (the Mac)  Reads the lines added to ~/.claude/projects/*/<session>.jsonl since the
                            last run. Keeps the owner's own messages and the assistant's final reply to
                            each one; tool calls, tool output, thinking and the narration between tool
                            calls are dropped. Masks secrets. One episode per session per local day,
                            clipped to EPISODE_CHARS. `push` pipes them over ssh to `ingest` and moves
                            each session's place in its file only past what the server accepted.
  ingest (the server)       Reads those lines on stdin, masks secrets again and leaves out any turn the
                            server's own patient-data pattern matches. Nothing is written as said: the
                            local model (Ollama, EXTRACT_MODEL) lists the durable facts in the session day
                            (decisions, people and their roles, commitments and deadlines, outcomes,
                            standing preferences), and Jev (TypeSafe System One, one Noul per fact) decides
                            which go in: only a fact at or above MIN_YES is kept. A session day with no kept
                            fact writes nothing. The kept facts become one owner-only episode named
                            claude-<session id>-<first line>-<last line> (gate/brainaccess.py: a name that
                            is not a message, a Telegram or a mail episode is the owner's alone).

Patient data never leaves the Mac:
  - A session is left out whole, now and in every later run, when it touches a patient-data system:
    a tool whose name, a working folder, or the input of any tool other than an agent brief matches
    the skip words. The skip words are the owner's own names for those systems and live only in the
    instance's private folder (private/claudeledger.yaml `skip_words`). Without that file nothing is
    collected at all (fails closed).
  - A turn (his message and its reply) is left out when either side matches the patient-data words:
    PHI_GENERIC below plus private/claudeledger.yaml `drop_words` and private/macfiles.yaml `phi_words`.
  - Only interactive sessions are read (entrypoint "cli"): the bot's own and headless runs are not his.

Not flooding the brain: the first run reaches back BACKFILL_DAYS only, a turn still being answered
(its file written in the last IDLE_S) waits for the next run, and one push sends at most MAX_PER_RUN
episodes and the server stops starting new ones after INGEST_BUDGET_S (its local model is shared with
the graph); the rest go next time.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo
    _TZ = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    _TZ = None

BACKFILL_DAYS = 7
IDLE_S = 600.0                  # a session written to this recently may still be answering its last ask
EPISODE_CHARS = 6000            # one extractor input: a session day is cut into runs of this size
ASK_CHARS = 700
REPLY_CHARS = 1200
MAX_PER_RUN = 25
INGEST_BUDGET_S = 1200.0         # the server stops starting new items after this long; the rest go next run
SSH_TIMEOUT = 1800
NAME = re.compile(r"claude-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}-\d+-\d+")
HEAD = "Claude Code session on {owner}'s Mac, {project}, {day} (times US Eastern):"

# Words that mark patient data in any text, whoever's they are. The owner's own practices and systems are
# added from the private folder.
PHI_GENERIC = [
    r"\bphi\b", r"patient", r"hipaa", r"\bmrn\b", r"medical record", r"date of birth", r"\bdob\b", r"\bssn\b",
    r"social security", r"diagnos", r"advancedmd", r"availity", r"\bderm", r"clinic", r"medical", r"chart[-_ ]?notes?",
    r"superbill", r"prior[-_ ]?auth", r"eligibility", r"\beob\b", r"icd[-_ ]?10", r"cpt[-_ ]?code", r"payer",
]
# Systems that hold patient data: a session that calls them or works in their folders is never read.
SKIP_GENERIC = [r"advancedmd", r"availity"]
# Tools whose input is a brief written to another agent: prose that may name a system without touching it.
BRIEF_TOOLS = {"Agent", "Task", "SendMessage"}

_NOT_AN_ASK = ("<task-notification", "<local-command", "Caveat:", "[Request interrupted", "<user-prompt-submit-hook",
               "This session is being continued", "Base directory for this skill", "<bash-", "<channel-")
_SYSTEM_BLOCK = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
_COMMAND = re.compile(r"<command-name>\s*(/?[\w:.-]+)\s*</command-name>(?:.*?<command-args>(.*?)</command-args>)?", re.S)
_PASTED = re.compile(r"<pasted_content[^>]*>(.*?)</pasted_content>", re.S)
_TAGS = re.compile(r"</?[a-z_-]+(?:\s[^<>]*)?>")

# Secrets. The server masks again with gate/cleantext.py; this pass keeps them from leaving the Mac at all.
_SECRETS = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|\b(?:sk|pk|rk)[-_](?:live|test|proj|ant)?[-_]?[A-Za-z0-9_\-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bxox[abprs]-[A-Za-z0-9\-]{10,}|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bAIza[A-Za-z0-9_\-]{30,}|\bya29\.[A-Za-z0-9_.\-]{20,}"
    r"|\bglpat-[A-Za-z0-9_\-]{16,}|\bhf_[A-Za-z0-9]{20,}|\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}(?:\.[A-Za-z0-9_\-]*)?"
    r"|\b(?i:bearer|basic)\s+[A-Za-z0-9._~+/\-]{16,}=*"
    r"|(?<=://)[^/\s:@]+:[^/\s@]+(?=@)", re.S)
_KEYWORD = re.compile(
    r"(?i)\b(password|passcode|passwd|pwd|passphrase|pin|otp|one[- ]time code|verification code|recovery codes?|"
    r"2fa code|secret|client[ _-]?secret|token|api[ _-]?key|access[ _-]?key|private[ _-]?key|auth[ _-]?code|login)s?\b"
    r"(\*{0,2}\s*(?:is|was|=|:|\||->|→)\s*\**`?\s*)([^\s`'\"|,;)]{3,})")
_LONG_TOKEN = re.compile(r"(?<![\w/.-])(?=[A-Za-z0-9_\-+/=]*\d)(?=[A-Za-z0-9_\-+/=]*[A-Za-z])[A-Za-z0-9_\-+/=]{32,}(?![\w/.-])")
MASK = "[masked]"


def mask(text: str) -> str:
    text = _SECRETS.sub(MASK, text or "")
    text = _KEYWORD.sub(lambda m: m.group(1) + m.group(2) + MASK, text)
    return _LONG_TOKEN.sub(MASK, text)


def _rx(words: Iterable[str]) -> Optional["re.Pattern[str]"]:
    parts = [str(w) for w in words if str(w or "").strip()]
    return re.compile("|".join(parts), re.I) if parts else None


# ---------------------------------------------------------------------------------------------------------
# settings (the Mac): the private folder decides what is never read
# ---------------------------------------------------------------------------------------------------------

def instance_dir() -> Path:
    return Path(os.path.expanduser(os.environ.get("GATE_INSTANCE_DIR") or "~/.config/blatbot/instance"))


def _yaml(path: Path) -> Optional[Dict[str, Any]]:
    try:
        import yaml  # the Mac's python carries it; without it the settings cannot be read and nothing runs
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return data if isinstance(data, dict) else {}


def settings() -> Dict[str, Any]:
    """The words that skip a session and drop a turn. Raises when the private file is missing."""
    priv = instance_dir() / "private"
    own = _yaml(priv / "claudeledger.yaml")
    if own is None:
        raise RuntimeError("private/claudeledger.yaml is missing: nothing is collected without it")
    phi = list((_yaml(priv / "macfiles.yaml") or {}).get("phi_words") or [])
    return {
        "skip": _rx(SKIP_GENERIC + list(own.get("skip_words") or [])),
        "drop": _rx(PHI_GENERIC + phi + list(own.get("drop_words") or [])),
        "owner": str(own.get("owner_first") or os.environ.get("OWNER_FIRST_NAME") or "the owner"),
    }


# ---------------------------------------------------------------------------------------------------------
# reading one transcript (the Mac)
# ---------------------------------------------------------------------------------------------------------

def _ts(value: Any) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, _TZ) if _TZ else datetime.fromtimestamp(ts)


def ask_text(rec: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    """(starts a turn, what he wrote). A tool result or harness note is not a turn; a task notification
    or a resumed-session summary starts one he did not write (its reply is still the assistant's)."""
    if rec.get("type") != "user" or rec.get("isMeta") or rec.get("isSidechain"):
        return False, None
    content = (rec.get("message") or {}).get("content")
    if isinstance(content, list):
        if any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return False, None
        content = "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    if not isinstance(content, str):
        return False, None
    text = _SYSTEM_BLOCK.sub("", content).strip()
    cmd = _COMMAND.search(text)
    if cmd:
        return True, (cmd.group(1) if cmd.group(1).startswith("/") else "/" + cmd.group(1)) + \
            (" " + " ".join(cmd.group(2).split()) if cmd.group(2) and cmd.group(2).strip() else "")
    if not text or text.startswith("<local-command") or text.startswith("Caveat:"):
        return False, None
    if text.startswith(_NOT_AN_ASK):
        return True, None
    text = _PASTED.sub(lambda m: m.group(1), text)
    return True, _TAGS.sub("", text).strip() or None


def reply_text(rec: Dict[str, Any]) -> Optional[str]:
    if rec.get("type") != "assistant" or rec.get("isSidechain"):
        return None
    blocks = (rec.get("message") or {}).get("content")
    if isinstance(blocks, str):
        return blocks.strip() or None
    texts = [b.get("text", "") for b in blocks or [] if isinstance(b, dict) and b.get("type") == "text"]
    return "\n".join(t for t in texts if t.strip()).strip() or None


def touches(rec: Dict[str, Any], skip: Optional["re.Pattern[str]"]) -> bool:
    """True when this record works in or calls a system the skip words name."""
    if skip is None:
        return False
    if skip.search(str(rec.get("cwd") or "")):
        return True
    if rec.get("type") != "assistant":
        return False
    for b in (rec.get("message") or {}).get("content") or []:
        if not isinstance(b, dict) or b.get("type") != "tool_use":
            continue
        name = str(b.get("name") or "")
        if skip.search(name):
            return True
        if name not in BRIEF_TOOLS and skip.search(json.dumps(b.get("input") or {}, ensure_ascii=False)):
            return True
    return False


def read_new(path: Path, offset: int, line_no: int) -> List[Tuple[int, int, int, Dict[str, Any]]]:
    """(byte start, byte end, line number, record) for every whole line from `offset` on."""
    out: List[Tuple[int, int, int, Dict[str, Any]]] = []
    with open(path, "rb") as fh:
        fh.seek(offset)
        pos = offset
        for raw in fh:
            if not raw.endswith(b"\n"):
                break               # a line still being written: next run
            start, pos = pos, pos + len(raw)
            line_no += 1
            try:
                rec = json.loads(raw)
            except ValueError:
                rec = {}
            out.append((start, pos, line_no, rec if isinstance(rec, dict) else {}))
    return out


def turns_of(records: List[Tuple[int, int, int, Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """The records cut into turns: {start, end, first, last, at, ask, reply}."""
    turns: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    for start, end, line, rec in records:
        begins, ask = ask_text(rec)
        if begins:
            cur = {"start": start, "end": end, "first": line, "last": line, "at": _ts(rec.get("timestamp")),
                   "ask": ask, "reply": None}
            turns.append(cur)
            continue
        if cur is None:
            continue
        cur["end"], cur["last"] = end, line
        reply = reply_text(rec)
        if reply:
            cur["reply"] = reply        # the last text before his next message is the final reply
    return turns


def _clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def fit(turns: List[Dict[str, Any]], budget: int = EPISODE_CHARS) -> List[List[Dict[str, Any]]]:
    """The turns clipped ({hm, ask, reply, first, last, end}) and cut into runs that each fit in `budget`."""
    runs: List[List[Dict[str, Any]]] = []
    size = budget + 1
    for t in turns:
        x = {"hm": _local(t["at"]).strftime("%H:%M"), "ask": _clip(t.get("ask") or "", ASK_CHARS),
             "reply": _clip(t.get("reply") or "", REPLY_CHARS), "first": t["first"], "last": t["last"],
             "end": t["end"], "at": t["at"]}
        n = len(x["ask"]) + len(x["reply"]) + 40
        if size + n > budget:
            runs.append([])
            size = 0
        runs[-1].append(x)
        size += n
    return runs


def _project(cwd: str) -> str:
    home = str(Path.home())
    if not cwd:
        return "home folder"
    if cwd == home:
        return "home folder"
    return "~" + cwd[len(home):] if cwd.startswith(home + "/") else cwd


def collect(state: Dict[str, Any], conf: Dict[str, Any], root: Optional[Path] = None,
            now: Optional[float] = None, limit: int = MAX_PER_RUN) -> List[Dict[str, Any]]:
    """The episodes due since `state`. Each carries "_file" and "_offset"/"_line" (where its file's place
    moves once the server has it). Sessions found touching a patient-data system are marked in `state`."""
    now = time.time() if now is None else now
    root = root or Path(os.path.expanduser(os.environ.get("CLAUDE_PROJECTS_DIR") or "~/.claude/projects"))
    files = state.setdefault("files", {})
    since = now - BACKFILL_DAYS * 86400
    out: List[Dict[str, Any]] = []
    paths = []
    for p in root.glob("*/*.jsonl"):
        if p.parent.name.startswith("-private-"):
            continue                    # temporary folders: headless runs and helpers, never his sessions
        try:
            st = p.stat()
        except OSError:
            continue
        paths.append((st.st_mtime, st.st_size, p))
    for mtime, size, p in sorted(paths):
        key = str(p)
        f = files.get(key)
        if f is None:
            if mtime < since:
                files[key] = {"offset": size, "line": None, "skip": False}    # older than the backfill: from here on
                continue
            f = files[key] = {"offset": 0, "line": 0, "skip": False}
        if f.get("skip") or size <= int(f.get("offset") or 0):
            continue
        if f.get("line") is None:     # placed at its end without counting lines: count them once
            with open(p, "rb") as fh:
                f["line"] = sum(1 for _ in fh.read(int(f["offset"])).splitlines())
        records = read_new(p, int(f["offset"]), int(f["line"]))
        if not records:
            continue
        cwd = ""
        bad = False
        for _s, _e, _l, rec in records:
            cwd = str(rec.get("cwd") or cwd)
            entry = rec.get("entrypoint")
            if (entry and entry != "cli") or touches(rec, conf["skip"]):
                bad = True
                break
        if bad:
            f["skip"] = True            # never read again, whatever comes later
            continue
        f.setdefault("cwd", cwd)
        turns = turns_of(records)
        if turns and now - mtime < IDLE_S:
            held = turns.pop()          # may still be answering: next run
            stop = (held["start"], held["first"] - 1)
        else:
            stop = (records[-1][1], records[-1][2])
        session = p.stem
        days: Dict[str, List[Dict[str, Any]]] = {}
        for t in turns:
            if t["at"] < since or not (t.get("ask") or t.get("reply")):
                continue
            if conf["drop"] is not None and conf["drop"].search((t.get("ask") or "") + "\n" + (t.get("reply") or "")):
                continue
            t["ask"], t["reply"] = mask(t.get("ask") or ""), mask(t.get("reply") or "")
            days.setdefault(_local(t["at"]).strftime("%Y-%m-%d"), []).append(t)
        eps = []
        for day, ts in sorted(days.items()):
            for run in fit(ts):
                eps.append({"name": f"claude-{session}-{run[0]['first']}-{run[-1]['last']}", "session": session,
                            "day": day, "project": _project(f.get("cwd") or cwd), "at": run[0]["at"],
                            "turns": [{"hm": x["hm"], "ask": x["ask"], "reply": x["reply"]} for x in run],
                            "_file": key, "_offset": run[-1]["end"], "_line": run[-1]["last"]})
        if eps:
            eps[-1]["_offset"], eps[-1]["_line"] = stop     # the last one also covers the dropped turns after it
        if not eps:
            f["offset"], f["line"] = stop                   # nothing to send: just move past it
            continue
        if not NAME.fullmatch(eps[0]["name"]):
            f["skip"] = True
            continue
        out.extend(eps)
    # The most recently active sessions first (what he is working on now), each file's own items in order:
    # an item is sent only after every earlier one of its file.
    latest: Dict[str, float] = {}
    for e in out:
        latest[e["_file"]] = max(latest.get(e["_file"], 0.0), float(e["at"]))
    out.sort(key=lambda e: (-latest[e["_file"]], e["_file"], e["at"]))
    out = out[:limit]
    return out


def advance(state: Dict[str, Any], sent: List[Dict[str, Any]], written: Iterable[str]) -> int:
    """Move each file's place past the episodes the server wrote, in order; stop at its first miss."""
    ok = set(written)
    files = state.setdefault("files", {})
    blocked = set()
    n = 0
    for ep in sent:
        key = ep["_file"]
        if key in blocked:
            continue
        if ep["name"] not in ok:
            blocked.add(key)
            continue
        files[key]["offset"], files[key]["line"] = int(ep["_offset"]), int(ep["_line"])
        n += 1
    return n


# ---------------------------------------------------------------------------------------------------------
# the server: extract durable facts, let Jev decide which go in, write them
# ---------------------------------------------------------------------------------------------------------

OLLAMA_URL = (os.environ.get("BLATBOT_OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")
EXTRACT_MODEL = os.environ.get("CLAUDE_LEDGER_MODEL") or "qwen2.5:7b-8k"
EXTRACT_TIMEOUT = 240.0
TYPESAFE_URL = "https://api.typesafe.ai/v1/systemone"
JEV_TIMEOUT = 30.0
MIN_YES = float(os.environ.get("CLAUDE_LEDGER_MIN_YES") or 0.6)
MAX_FACTS = 12
KINDS = ("decision", "person", "commitment", "outcome", "preference")

EXTRACT_PROMPT = """You read one day of a work session between {owner} and his coding assistant, and list only what is
worth remembering for months. Return JSON: {{"facts": [{{"kind": "...", "fact": "..."}}]}}.

Kinds:
- decision: something {owner} decided or chose.
- person: a real person named in the session and their role or relationship.
- commitment: something promised or due, with its date when known.
- outcome: something that was built, sent, published or changed, and where.
- preference: a standing rule {owner} stated about how he wants things done.

Rules: only what the session itself says; never invent a name or a fact. Each fact is one self-contained sentence with names and absolute dates (the session date is {day}); call him
{owner}, never "the user". Leave out chit-chat, debugging back-and-forth, error messages, tool details, file paths,
ids, one-off lookups and questions that were only asked. No secrets, passwords or codes. If nothing is worth
remembering, return {{"facts": []}}. At most {max_facts} facts.

Session ({project}):
{transcript}"""


def _post_json(url: str, body: Dict[str, Any], timeout: float, headers: Optional[Dict[str, str]] = None) -> Any:
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:      # noqa: S310 - fixed local and API hosts
        return json.loads(resp.read().decode())


def extract(transcript: str, ep: Dict[str, Any], owner: str, call: Any = None) -> List[Dict[str, str]]:
    """Candidate durable facts from one rendered session day, by the local model."""
    call = call or _post_json
    prompt = EXTRACT_PROMPT.format(owner=owner, day=ep.get("day"), project=ep.get("project"),
                                   transcript=transcript, max_facts=MAX_FACTS)
    out = call(f"{OLLAMA_URL}/api/generate", {"model": EXTRACT_MODEL, "prompt": prompt, "format": "json",
                                              "stream": False, "options": {"temperature": 0, "num_ctx": 8192}},
               EXTRACT_TIMEOUT)
    try:
        facts = json.loads(out.get("response") or "{}").get("facts") or []
    except (ValueError, AttributeError):
        return []
    keep = []
    for f in facts[:MAX_FACTS]:
        if not isinstance(f, dict):
            continue
        text = " ".join(str(f.get("fact") or "").split())
        kind = str(f.get("kind") or "").strip().lower()
        if 12 <= len(text) <= 400 and kind in KINDS:
            keep.append({"kind": kind, "fact": text})
    return keep


def judge(facts: List[Dict[str, str]], ep: Dict[str, Any], owner: str, call: Any = None) -> List[float]:
    """Jev's probability that each fact belongs in the owner's long-term memory (one Noul each, one call)."""
    if not facts:
        return []
    key = (os.environ.get("TYPESAFE_API_KEY") or "").strip()
    if not key:
        raise RuntimeError("TYPESAFE_API_KEY is not set")
    call = call or _post_json
    questions = {f"f{i}": {
        "type": "noul",
        "instructions": {
            "question": f"Should `facts[{i}]` be kept in {owner}'s long-term memory, the store his assistant reads "
                        "months later to know his decisions, people, commitments, finished work and standing rules?",
            "count_as_yes": ["A decision he made, a person and their role, a commitment or deadline, something "
                             "built, sent or changed, or a standing preference of his.",
                             "Still true and useful to know weeks from now."],
            "count_as_no": ["Chit-chat, a one-off lookup or question, debugging steps, an error, a tool or file "
                            "detail, a status that will be stale tomorrow, or a vague or generic statement."],
        },
        "criteria": {"true": "Durable and relevant: keep it.", "false": "Noise or short-lived: leave it out."},
    } for i in range(len(facts))}
    body = {"model": os.environ.get("TYPESAFE_MODEL") or "jev-latest",
            "state": {"owner": owner, "session_day": ep.get("day"), "session_project": ep.get("project"),
                      "facts": [f"({f['kind']}) {f['fact']}" for f in facts]},
            "questions": questions}
    out = call(TYPESAFE_URL, body, JEV_TIMEOUT, {"Authorization": f"Bearer {key}"})
    answers = out.get("answers") or {}
    return [float((answers.get(f"f{i}") or {}).get("noul") or 0.0) for i in range(len(facts))]


def render(ep: Dict[str, Any], owner: str, assistant: str = "Claude", drop: Any = None,
           masker: Any = None) -> Optional[str]:
    """The session day as a transcript for the extractor (never written as is); None when no turn is left."""
    masker = masker or mask
    lines = []
    for t in ep.get("turns") or []:
        ask, reply = masker(str(t.get("ask") or "")), masker(str(t.get("reply") or ""))
        if drop is not None and (drop(ask) or drop(reply)):
            continue
        hm = str(t.get("hm") or "")[:5]
        if ask:
            lines.append(f"[{hm}] {owner}: {' '.join(ask.split())}")
        if reply:
            lines.append(f"[{hm}] {assistant}: {' '.join(reply.split())}")
    return "\n".join(lines) or None


def episode_body(ep: Dict[str, Any], owner: str, kept: List[Dict[str, str]]) -> str:
    head = HEAD.format(owner=owner, project=" ".join(str(ep.get("project") or "home folder").split())[:120],
                       day=str(ep.get("day") or "")[:10])
    return head + "\n" + "\n".join(f"- {f['fact']}" for f in kept)


def payload(ep: Dict[str, Any], body: str, group: str, owner: str, label: str) -> Dict[str, Any]:
    msg = {
        "content": body, "role_type": "user", "role": "Claude Code session",
        "timestamp": datetime.fromtimestamp(float(ep.get("at") or time.time()), tz=timezone.utc).isoformat(),
        "name": ep["name"],
        "source_description": f"{owner}'s Claude Code session on his Mac, {ep.get('day')}; {label}",
    }
    # The graph learns from the kept facts; the episode keeps a pointer to the session file lines they came from
    # (gate/mempointer.py). Stdlib-only on the Mac: the pointer is built only where the gateway runs.
    try:
        from . import mempointer
    except ImportError:  # pragma: no cover - the Mac half never builds payloads
        return {"group_id": group, "messages": [msg]}
    m = re.fullmatch(r"claude-([0-9a-f-]{36})-(\d+)-(\d+)", str(ep["name"]))
    facts = [ln[2:] for ln in body.split("\n") if ln.startswith("- ")]
    pointer = mempointer.build(
        "sessions", connection="Mac", ids={"session": m.group(1), "first": m.group(2), "last": m.group(3)} if m else {},
        at=float(ep.get("at") or time.time()), who=[owner],
        title=f"{' '.join(str(ep.get('project') or 'home folder').split())[:120]}, {str(ep.get('day') or '')[:10]}",
        gist=mempointer.gist_of(" ".join(facts)))
    return {"group_id": group, "messages": [mempointer.attach(msg, "claude", pointer)]}


def ingest(lines: Iterable[str], post: Any = None, extract_fn: Any = None, judge_fn: Any = None,
           owner: Optional[str] = None, phi: Any = None, masker: Any = None, group: Optional[str] = None,
           label: Optional[str] = None, budget: float = INGEST_BUDGET_S) -> Dict[str, Any]:
    """Each episode line: extract facts, keep those Jev passes, write them. Returns names written, names with
    nothing durable ("skipped"), the first failure, and fact counts."""
    if post is None:
        from ..instance import OWNER_FIRST
        from . import brainaccess, cleantext, episodes, graphmem
        post, owner, phi = graphmem.write_now, OWNER_FIRST, episodes.phi
        masker = lambda s: cleantext.mask_secrets(mask(s))  # noqa: E731
        group, label = graphmem.SHARED_GROUP, brainaccess.label_text("owner")
    owner = owner or "the owner"
    extract_fn, judge_fn = extract_fn or extract, judge_fn or judge
    res: Dict[str, Any] = {"written": [], "skipped": [], "failed": [], "facts": 0, "kept": 0, "min_yes": MIN_YES}
    t0 = time.time()
    for raw in lines:
        if time.time() - t0 > budget:
            res["deferred"] = True      # the local model is shared and slow: the rest wait for the next run
            break
        raw = raw.strip()
        if not raw:
            continue
        try:
            ep = json.loads(raw)
        except ValueError:
            continue
        name = str(ep.get("name") or "")
        if not NAME.fullmatch(name):
            continue
        transcript = render(ep, owner, drop=phi, masker=masker)
        if transcript is None:
            res["skipped"].append(name)
            continue
        try:
            facts = extract_fn(transcript, ep, owner)
            facts = [f for f in facts if not (phi and phi(f["fact"]))]
            facts = [dict(f, fact=(masker or mask)(f["fact"])) for f in facts]
            probs = judge_fn(facts, ep, owner)
        except Exception as exc:  # noqa: BLE001 - the model or Jev is down: retry this one next run
            res["failed"].append(name)
            res["error"] = type(exc).__name__
            break
        kept = [f for f, p in zip(facts, probs) if p >= MIN_YES]
        res["facts"] += len(facts)
        res["kept"] += len(kept)
        if not kept:
            res["skipped"].append(name)
            continue
        ok = False
        try:
            ok = bool(post(payload(ep, episode_body(ep, owner, kept), group, owner, label)))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            res["failed"].append(name)
            break
        res["written"].append(name)
    return res


# ---------------------------------------------------------------------------------------------------------
# the Mac: one push
# ---------------------------------------------------------------------------------------------------------

def state_path() -> Path:
    return Path(os.path.expanduser(os.environ.get("CLAUDE_LEDGER_STATE") or "~/.local/share/blatbot-claudeledger/state.json"))


def load_state(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


REMOTE = ("cd ~/blatbot/app && set -a && . ~/blatbot/.env && set +a && "
          ".venv/bin/python -m inkbox_claude.gate.claudeledger ingest")


def push(host: str, dry: bool = False) -> Dict[str, Any]:
    t0 = time.time()
    conf = settings()
    path = state_path()
    state = load_state(path)
    eps = collect(state, conf)
    report: Dict[str, Any] = {"episodes": len(eps), "written": 0, "skipped_sessions": sum(
        1 for f in state.get("files", {}).values() if f.get("skip"))}
    if dry:
        report["names"] = [e["name"] for e in eps]
        report["seconds"] = round(time.time() - t0, 1)
        return report
    if eps:
        data = "".join(json.dumps({k: v for k, v in e.items() if not k.startswith("_")}, ensure_ascii=False) + "\n"
                       for e in eps)
        proc = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, REMOTE],
                              input=data.encode(), capture_output=True, timeout=SSH_TIMEOUT)
        if proc.returncode != 0:
            raise RuntimeError(f"ingest failed on the server (exit {proc.returncode}): "
                               f"{proc.stderr.decode(errors='replace')[-400:]}")
        res = json.loads(proc.stdout.decode().strip().splitlines()[-1])
        done = list(res.get("written") or []) + list(res.get("skipped") or [])
        report["written"] = len(res.get("written") or [])
        report["nothing_durable"] = len(res.get("skipped") or [])
        report["failed"] = len(res.get("failed") or [])
        report["facts"], report["kept"], report["min_yes"] = res.get("facts"), res.get("kept"), res.get("min_yes")
        report["sessions"] = len({e["session"] for e in eps})
        advance(state, eps, done)
    save_state(path, state)     # skipped sessions and files moved past are kept even when nothing was sent
    report["seconds"] = round(time.time() - t0, 1)
    return report


def _main(argv: List[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "ingest":
        print(json.dumps(ingest(sys.stdin)))
        return 0
    if cmd in ("push", "dry-run"):
        host = os.environ.get("BLATBOT_HOST") or "server"
        report = push(host, dry=cmd == "dry-run")
        print(json.dumps({"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **report}))
        return 0
    print("usage: claudeledger.py push | dry-run   (the Mac)   |   python -m inkbox_claude.gate.claudeledger ingest",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv))
