"""What a held tool call will do, said by code from the call's own arguments: the body of every card that asks the
owner's yes for a held call no card layout knows.

The owner, 2026-12-17, about a card for a held cloud script whose header was the trigger sentence and whose body was
one model-written sentence: "not actually clear on what it's gonna do." So, for such a card:

* the header names the task the call belongs to and the action asked ("<task title>: run 1 script in the cloud
  project"); the trigger stays the source line (header);
* the body is a list built here, by a describer per tool shape (describe):
  - a script (a run_script tool with a `code` argument): "Run 1 script in <profile>", one plain line per call the
    script makes ("S3: list buckets"), read by parsing the script (every call_boto3(...) call's service_name and
    operation_name literals), then "Changes nothing" when every call is a read, else "Changes:" with the calls that
    are not reads listed first and marked (a call whose operation is not a literal is "an operation chosen while it
    runs" and counts as a change);
  - anything else: the tool's plain title and its arguments as "name: value" lines, long values cut, never raw JSON;
* then one line "Then:" with what the run does with the result, from the run's own structured plan (its access ask's
  or its offer's steps not yet done), else the task's title; the run's own why may follow as one line;
* the button names what the yes does ("Run script", else the write's own verb); More shows the whole script or every
  argument (whole_text), and when that is long it is attached as a file (files).
"""
from __future__ import annotations

import ast
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

READ_PREFIXES = ("Describe", "List", "Get", "Head", "Search", "Lookup", "BatchGet", "Scan", "Query", "Count", "Check",
                 "Preview", "Simulate", "Validate", "Estimate")
COMPUTED = "an operation chosen while it runs"
CHANGE_MARK = "⚠️"
SCRIPT_ACTION = "Run script"
VALUE_MAX = 120
WHOLE_INLINE_MAX = 2500          # past this the whole script or arguments also go as an attached file
SERVICES = {"s3": "S3", "ec2": "EC2", "rds": "RDS", "efs": "EFS", "sts": "STS", "iam": "IAM", "organizations":
            "Organizations", "lambda": "Lambda", "dynamodb": "DynamoDB", "sqs": "SQS", "sns": "SNS", "ecs": "ECS",
            "eks": "EKS", "cloudwatch": "CloudWatch", "logs": "CloudWatch Logs", "cloudformation": "CloudFormation",
            "route53": "Route 53", "kms": "KMS", "secretsmanager": "Secrets Manager", "ssm": "Systems Manager",
            "elbv2": "Load Balancing", "apigateway": "API Gateway", "ecr": "ECR", "cloudfront": "CloudFront",
            "ce": "Cost Explorer", "budgets": "Budgets"}
_HIDDEN_ARGS = {"user_google_email", "confirm"}


# -- a script ---------------------------------------------------------------------------------------------------

def is_script(tool: str, args: Optional[Dict[str, Any]]) -> bool:
    short = str(tool or "").rsplit("__", 1)[-1].lower()
    return isinstance((args or {}).get("code"), str) and ("run_script" in short or "call_boto3" in (args or {})["code"])


def script_calls(code: str) -> List[Tuple[str, Optional[str]]]:
    """(service, operation or None when it is not a literal) of every call_boto3(...) call in the script."""
    try:
        tree = ast.parse(str(code or ""))
    except SyntaxError:
        return [("", None)]
    out: List[Tuple[str, Optional[str]]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        if name != "call_boto3":
            continue
        kw = {k.arg: k.value for k in node.keywords if k.arg}
        svc = kw.get("service_name")
        op = kw.get("operation_name")
        service = svc.value if isinstance(svc, ast.Constant) and isinstance(svc.value, str) else ""
        operation = op.value if isinstance(op, ast.Constant) and isinstance(op.value, str) else None
        out.append((service, operation))
    return out


def is_read(operation: Optional[str]) -> bool:
    """Whether one AWS operation of a script only reads: the same reader the tool table's script rule uses
    (callclass.is_aws_read_op), so a card never calls an operation a read that the class did not."""
    from . import callclass
    return bool(operation) and callclass.is_aws_read_op(str(operation))


def plain_call(service: str, operation: Optional[str]) -> str:
    """"S3: list buckets" from ("s3", "ListBuckets")."""
    svc = SERVICES.get(str(service or "").lower()) or (str(service or "").upper() if len(str(service or "")) <= 4
                                                        else str(service or "").replace("-", " ").title())
    if not operation:
        return f"{svc}: {COMPUTED}" if svc else COMPUTED.capitalize()
    words = " ".join(re.findall(r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z]+|[0-9]+", operation)).lower()
    return f"{svc}: {words}" if svc else words


def script_lines(args: Dict[str, Any]) -> List[str]:
    where = str(args.get("aws_profile") or args.get("profile") or args.get("account") or args.get("project") or
                "the cloud project")
    calls = script_calls(str(args.get("code") or ""))
    lines = [f"Run 1 script in {where}"]
    changes = [c for c in calls if not is_read(c[1])]
    reads = [c for c in calls if is_read(c[1])]
    if not changes:
        lines += [plain_call(*c) for c in reads]
        lines.append("Changes nothing")
        return lines
    lines.append("Changes:")
    lines += [f"{CHANGE_MARK} {plain_call(*c)}" for c in changes]
    if reads:
        lines.append("Reads:")
        lines += [plain_call(*c) for c in reads]
    return lines


# -- anything else ------------------------------------------------------------------------------------------------

def title_of(tool: str) -> str:
    """The tool's plain title: its purpose line or description's first clause, else its own name in words."""
    try:
        from .scopes import TOOL_PURPOSE
        got = (TOOL_PURPOSE or {}).get(tool)
        if got:
            clause = re.split(r"[.:;(,]|\s[—–-]\s", str(got), 1)[0].strip()
            if 2 <= len(clause.split()) <= 12:
                return clause[:1].upper() + clause[1:].lower()
    except Exception:  # noqa: BLE001
        pass
    from . import cardtemplates
    action, obj = cardtemplates.action_and_object(tool)
    place = cardtemplates.connection_title(tool)
    return " ".join(x for x in (action, obj, f"on {place}" if place else "") if x)


def value_text(value: Any, whole: bool = False) -> str:
    from . import cardrules, ownertext
    if isinstance(value, (dict, list)):
        text = cardrules.plain_value(value)
    else:
        from . import askcard
        text = askcard.html_text(cardrules.unescape(str(value)))     # words given as HTML: the text they read as
    if whole:
        return text.strip()
    text = ownertext.one_line(text)
    return cardrules.shorten(text, VALUE_MAX)[0]


def arg_label(key: str) -> str:
    """An argument's name in words ("merge_method", "mergeMethod": "Merge method"). One that only adds that its words
    are HTML is named for the words ("body_html", "htmlBody": "Body")."""
    words = re.sub(r"[_\W]+", " ", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(key))).strip().split()
    if len(words) > 1:
        words = [w for w in words if w.lower() != "html"] or words
    return " ".join(words).capitalize() or "Detail"


def arg_lines(args: Dict[str, Any]) -> List[str]:
    return [f"{k.replace('_', ' ')}: {value_text(v)}" for k, v in (args or {}).items()
            if k not in _HIDDEN_ARGS and v not in (None, "", [], {})]


# -- the assistant's own tools -------------------------------------------------------------------------------------
# The owner, 2026-12-18, about the card for a held cancel of the assistant's own follow-up (its header "...: cancel
# followup", its list "Cancel followup on the server" and "id: 134", its buttons Delete / Edit / Skip / More):
# "wtf." and "why are my only options delete edit skip hide". An own tool is named by its own verb and object in plain
# words, and a follow-up by what it is: its note and when it is due.

_PLAIN_WORDS = {"followup": "follow-up", "followups": "follow-ups", "imessage": "iMessage", "sms": "text",
                "pr": "pull request", "prs": "pull requests"}
_OWN_NAME_WORDS = {"inkbox", "host"}


def own_action(short: str) -> str:
    """An own tool's verb and object in plain words, as a button ("Cancel follow-up")."""
    from . import cardtemplates
    verb, obj = cardtemplates.action_and_object(f"mcp__host__{short}")
    words = [_PLAIN_WORDS.get(w.lower(), w) for w in str(obj or "").split() if w.lower() not in _OWN_NAME_WORDS]
    made = " ".join([verb] + words).strip()
    return made[:1].upper() + made[1:] if made else ""


def _followup(tool: str, args: Dict[str, Any], store: Any) -> Dict[str, Any]:
    """A follow-up the assistant set itself: its note and when it is due, never its id or "on the server"."""
    from . import hosttools, ownertext
    short = tool.rsplit("__", 1)[-1]
    row: Dict[str, Any] = {}
    if short == "change_schedule":
        # A change to a schedule question still waiting for him (gate/timerguard.py): what changes, never an id.
        said = ownertext.one_line(str(args.get("add") or args.get("title") or "")).strip()
        lines = [f"Schedule question: {said}" if said else "Schedule question: a new time"]
        if args.get("when"):
            lines.append(f"Due: {args['when']}")
        action = own_action(short)
        return {"kind": "followup", "action": action[:1].lower() + action[1:], "lines": lines, "button": action}
    if short == "set_followup":
        row = {"note": args.get("note")}
        try:
            row["due_at"] = hosttools._followup_due(args)
        except Exception:  # noqa: BLE001 - a time it would refuse: shown as given
            row["when"] = args.get("when") or (f"in {args.get('in_minutes')} minutes" if args.get("in_minutes") else "")
    elif store is not None and hasattr(store, "get_followup"):
        try:
            row = dict(store.get_followup(int(args.get("id"))) or {})
        except Exception:  # noqa: BLE001
            row = {}
    lines = []
    note = ownertext.one_line(str(row.get("note") or "")).strip()
    lines.append(f"Follow-up: {note}" if note else "Follow-up: no longer pending")
    if row.get("due_at"):
        lines.append("Due: " + hosttools.followup_time(float(row["due_at"])))
    elif row.get("when"):
        lines.append(f"Due: {row['when']}")
    action = own_action(short)
    return {"kind": "followup", "action": action[:1].lower() + action[1:], "lines": lines, "button": action}


def _mac_command(args: Dict[str, Any]) -> Dict[str, Any]:
    """A command on the owner's Mac, or a file or app opened there: what it does in the run's own plain words
    (`what`), then the command once, whole, and the folder it runs in."""
    from . import cardrules, ownertext
    if str(args.get("action") or "").strip().lower() == "open":
        thing = ownertext.one_line(str(args.get("path") or args.get("app") or "")).strip()
        said = f"Open {thing.rstrip('/').rsplit('/', 1)[-1]}" if thing else "Open a file"
        lines = [f"File: {thing}"] if args.get("path") else []
        return {"kind": "command", "action": said[:1].lower() + said[1:] + " on your Mac", "lines": lines, "button": "Open"}
    said = ownertext.one_line(str(args.get("what") or "")).strip().rstrip(".")
    words = said.split()
    if not 2 <= len(words) <= cardrules.HEADER_MAX_WORDS or re.search(r"[_/`$]|mac_?shell", said, re.I):
        said = "Run a command on your Mac"
    lines = [f"Command: {cardrules.unescape(str(args.get('command') or '')).strip()}"]
    where = ownertext.one_line(str(args.get("cwd") or "")).strip()
    if where and where != "~":
        lines.append(f"Folder: {where}")
    return {"kind": "command", "action": said[:1].lower() + said[1:], "lines": lines, "button": "Run"}


# -- what a call with no describer of its own will do ------------------------------------------------------------
#
# The owner, 2026-12-18, about a card that printed a held deploy's inputs ("Tag or uuid: <four identifiers>",
# "Wait: True", "Timeout seconds: 600"): "no uuids ever"; earlier, of a card that only listed a tool's inputs, "not
# actually clear on what it's gonna do." So a call no hand-written describer knows is said as: one sentence (the
# tool's verb and thing in plain words, on the system's label from the registry: "Redeploy 4 applications on
# Coolify"), the things it acts on by name, one per line (up to cardids.LIST_MAX, then "and N more"), and only the
# inputs that change what happens to his things and read as plain words. Mechanical inputs (waits, timeouts,
# retries, page sizes, formats, flags, booleans, cursors) and identifiers are never shown.

_MECHANICAL_RE = re.compile(
    r"^(?:wait(?:_for)?(?:_\w+)?|\w*timeout\w*|retries|retry|max_retries|attempts|backoff\w*|page|page_size|per_page|"
    r"limit|offset|\w*cursor|\w*_?format|verbose|verbosity|debug|quiet|pretty|raw|poll\w*|interval|async|"
    r"stream|follow|wait_seconds|sleep\w*|include_\w+|exclude_\w+|expand|tail|lines)$", re.I)
_TARGET_KEYS = ("name", "title", "app", "application", "service", "project", "repo", "repository", "record", "target",
                "resource", "server", "database", "environment", "branch")
# A verb that reads differently on things that already exist: deploying an application that runs is a redeploy.
_AGAIN = {"Deploy": "Redeploy"}
# A noun's short form on a button ("Redeploy 4 apps").
_SHORT = {"application": "app", "repository": "repo", "database": "db"}
COMMAND_TOOLS = ("bash", "shell", "exec", "run_command", "execute_command", "terminal")


def _verb(tool: str, args: Dict[str, Any]) -> Tuple[str, str]:
    """(the verb a call performs, the rest of its name in words): its own action argument when that is a verb
    ("restart"), else its tool name's verb."""
    from . import cardtemplates
    verb, obj = cardtemplates.action_and_object(tool)
    action = str((args or {}).get("action") or "").strip().lower()
    if action in cardtemplates.VERBS:
        return cardtemplates.VERBS[action], obj
    return verb, obj


def mechanical(key: str, value: Any) -> bool:
    """An input that only says how the call runs (a wait, a timeout, a page size, a flag), never what it does."""
    return isinstance(value, bool) or bool(_MECHANICAL_RE.match(str(key or "")))


def is_command(tool: str) -> bool:
    short = str(tool or "").rsplit("__", 1)[-1].lower()
    return short in COMMAND_TOOLS or short.endswith(("_bash", "_shell", "_exec"))


def call_said(tool: str, args: Optional[Dict[str, Any]], req: Any = None, *, whole: bool = False) -> Dict[str, Any]:
    """What a call with no describer of its own will do, said by code: {"sentence", "things" (names, one per
    line), "inputs" (the plain inputs that change what happens), "button" (two or three words), "count", "noun"}.
    `whole`: every name and every input whole (what More shows), never shortened."""
    from . import cardids, cardtemplates
    args = dict(args or {})
    names = cardids.names_for(req)
    verb, obj = _verb(tool, args)
    system = cardtemplates.connection_title(tool)
    found: List[str] = []
    missing = 0
    kinds: List[str] = []
    id_key = ""
    used: set = {"action"} if str(args.get("action") or "").strip().lower() in cardtemplates.VERBS else set()
    obj_noun = cardids.singular(obj.split()[-1]) if obj.split() else ""
    # The things it acts on: an identifier argument that names no other kind of thing ("uuid", "tag_or_uuid") or
    # names the tool's own thing ("application_uuid" on restart_application), else its first identifier argument;
    # and a plain name under a target argument ("record": "Harbor Freight"). Any other identifier argument is an
    # input (shown by its name when it resolves, never as the identifier).
    related: Dict[str, List[str]] = {}
    held_ids = {k: cardids.resolve(v, names, k) for k, v in args.items()
                if k not in _HIDDEN_ARGS and v not in (None, "", [], {}) and not isinstance(v, (bool, dict))}
    held_ids = {k: r for k, r in held_ids.items() if r[0] or r[1]}
    named = [k for k, v in args.items() if k not in held_ids and k not in _HIDDEN_ARGS and
             (k in _TARGET_KEYS or (obj_noun and cardids.singular(k) == obj_noun)) and isinstance(v, str)
             and v.strip() and len(v) <= 80 and not cardids.opaque(v)]
    targets = [k for k in held_ids if cardids.key_kind(k) in ("", obj_noun) or k in _TARGET_KEYS]
    if not targets and not named and held_ids:
        targets = [next(iter(held_ids))]
    for k, (got, miss, kind) in held_ids.items():
        used.add(k)
        if k in targets:
            found += got
            missing += miss
            kinds.append(kind)
            id_key = id_key or k
        elif got:
            related[k] = got
    for k in named:
        found.append(" ".join(str(args[k]).split()))
        used.add(k)
    total = len(found) + missing
    noun = cardids.noun_for(id_key, kinds, tool, req) if total else ""
    if noun == "urn":
        noun = obj_noun or "item"               # "post_urn" names a post, never "an urn"
    if missing or id_key:
        verb = _AGAIN.get(verb, verb)
    if total >= 2:
        sentence = f"{verb} {total} {cardids.plural(noun)}"
    elif total == 1:
        sentence = f"{verb} {found[0]}" if found else f"{verb} {cardids.counted(1, noun)}"
    else:
        sentence = title_of(tool)
    if system and f" {system.casefold()}" not in f" {sentence.casefold()}":
        sentence += f" on {system}"
    things: List[str] = []
    if total >= 2 and found:
        things = list(found) if whole else found[:cardids.LIST_MAX]
        rest = total - len(things)
        if rest:
            things.append(f"and {rest} more")
    inputs: List[str] = [f"{cardids.key_kind(k).capitalize() or k.capitalize()}: {', '.join(got)}"
                         for k, got in related.items()]
    for k, v in args.items():
        if k in used or k in _HIDDEN_ARGS or v in (None, "", [], {}) or mechanical(k, v) or cardids.id_key(k):
            continue
        if not isinstance(v, (dict, list)) and cardids.opaque(v, k):
            continue
        text = value_text(v, whole)
        if text and not cardids.find(text):
            inputs.append(f"{arg_label(k)}: {text}")
    short = _SHORT.get(noun, noun)
    if is_command(tool):
        button = "Run"
    elif total >= 2:
        button = f"{verb} {total} {cardids.plural(short)}"
    elif total == 1:
        button = f"{verb} {found[0]}" if found and len(found[0]) <= 24 and len(found[0].split()) <= 2 else \
            f"{verb} {short}"
    else:
        words = [w for w in obj.split() if w not in ("a", "an", "the")][:2]
        button = " ".join([verb] + words)
    return {"sentence": sentence, "things": things, "inputs": inputs, "button": button, "count": total, "noun": noun}


def plain_lines(tool: str, args: Optional[Dict[str, Any]], req: Any = None) -> List[str]:
    d = call_said(tool, args, req, whole=True)
    return [d["sentence"]] + d["things"] + d["inputs"]


# -- the card -----------------------------------------------------------------------------------------------------

def describe(tool: str, args: Optional[Dict[str, Any]], store: Any = None, req: Any = None, *,
             whole: bool = False) -> Dict[str, Any]:
    """{"kind": "script" | "followup" | "tool", "action" (the header's action), "lines" (the body), "button"}.
    `store` lets an own follow-up be said by what it is; `req` lets identifiers be named (gate/cardids.py). `whole`:
    every name and value whole, as a suggested task's card shows them."""
    args = args or {}
    if is_script(tool, args):
        return {"kind": "script", "action": "run 1 cloud script", "lines": script_lines(args),
                "button": SCRIPT_ACTION}
    from . import hosttools, toolchat
    if tool in hosttools.OWN_FOLLOWUP_TOOLS:
        return _followup(tool, args, store)
    if tool == toolchat.CHANGE_TOOL:
        return toolchat.describe(args)
    if tool == hosttools.MAC_SHELL_TOOL:
        return _mac_command(args)
    from . import cardtemplates
    verb, obj = cardtemplates.action_and_object(tool)
    d = call_said(tool, args, req, whole=whole)
    action = " ".join(x for x in (verb.lower(), obj) if x)
    if hosttools.own_tool(tool):
        named = own_action(tool.rsplit("__", 1)[-1])
        return {"kind": "tool", "action": named[:1].lower() + named[1:],
                "lines": [named] + d["things"] + d["inputs"], "button": named}
    if d["count"]:
        action = d["sentence"].split(" on ", 1)[0]
        action = action[:1].lower() + action[1:]
    return {"kind": "tool", "action": action, "lines": [d["sentence"]] + d["things"] + d["inputs"],
            "button": d["button"]}


_PAST_RE = re.compile(r"^(?:\w+ed|read|wrote|made|found|got|sent|built|ran|took|saw|checked|looked)\b", re.I)


def then_line(req: Any) -> str:
    """What the run does with the result: its own structured plan's steps not yet done (its access ask's, else its
    offer's), else the task's title."""
    from . import ownertext, wording
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    plan = ((status.get("access_request") or {}).get("plan") or (status.get("offer") or {}).get("plan") or [])
    todo = [str(s) for s in plan if str(s).strip() and not _PAST_RE.match(str(s).strip())]
    if todo:
        return "Then: " + "; ".join(ownertext.one_line(s).rstrip(".") for s in todo[-2:])
    title = task_title(req)
    return f"Then: {title}" if title else ""


def task_title(req: Any) -> str:
    from . import askcard, ownertext, wording
    status = (getattr(req, "status", None) or {}) if req is not None else {}
    got = ownertext.one_line(str(status.get(askcard.OFFER_TITLE) or (status.get("offer") or {}).get("title") or ""))
    if got:
        return got
    summary = re.sub(r"^(?:Suggestion|Goal proposal):\s*", "", str(getattr(req, "summary", "") or ""))
    return wording.work_name(summary, 8) if summary.strip() else ""


def header(req: Any, tool: str, args: Optional[Dict[str, Any]], store: Any = None) -> str:
    """"<task title>: <the action asked>", held to the header rule (cardrules)."""
    from . import cardrules
    d = describe(tool, args, store, req)
    room = cardrules.HEADER_MAX_WORDS - len(d["action"].split())
    title = " ".join(cardrules._fit_words(task_title(req).split(), max(2, room)))
    made = f"{title}: {d['action']}" if title else d["action"][:1].upper() + d["action"][1:]
    return cardrules.fixed_header(made, summary=title, outcome=d["action"], kind="held", where="held call")


def body(req: Any, tool: str, args: Optional[Dict[str, Any]], why: str = "", store: Any = None) -> str:
    """The card's list (one item per line), then Then:, then at most one why line."""
    from . import askcard, ownertext
    d = describe(tool, args, store, req)
    lines = list(d["lines"])
    then = then_line(req)
    if then:
        lines.append(then)
    first = askcard.first_sentence(ownertext.one_line(why)) if why else ""
    first = re.sub(r"\s*Nothing has happened yet\.?\s*$", "", first).strip()
    if first:
        lines.append(f"Why: {first}")
    from . import cardids
    return cardids.guard("\n".join(lines), req, tool=tool, args=args, where="held call")


def whole_text(tool: str, args: Optional[Dict[str, Any]], req: Any = None) -> str:
    """What More shows: the whole script; an own follow-up: nothing more than its card; for any other call what it
    does with every name and every plain input whole (never its raw inputs: those stay on the request's record and
    the console)."""
    args = args or {}
    if is_script(tool, args):
        return str(args.get("code") or "").strip()
    from . import hosttools
    if tool in hosttools.OWN_FOLLOWUP_TOOLS or tool == hosttools.MAC_SHELL_TOOL:
        return ""               # the card already says it whole
    d = call_said(tool, args, req, whole=True)
    return "\n".join([d["sentence"]] + d["things"] + d["inputs"])


def files(req: Any, tool: str, args: Optional[Dict[str, Any]]) -> List[str]:
    """The whole script, or what the call does with its inputs whole, as an attached file when too long to open on
    the card."""
    from . import originals
    text = whole_text(tool, args, req)
    if len(text) <= WHOLE_INLINE_MAX:
        return []
    name = "Script" if is_script(tool, args) else "What it will do"
    return originals.files([{"kind": "script", "name": name, "title": "", "text": text}],
                           f"held-{int(getattr(req, 'id', 0) or 0)}")
