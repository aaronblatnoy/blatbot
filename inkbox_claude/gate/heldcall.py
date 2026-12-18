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
    return bool(operation) and str(operation).startswith(READ_PREFIXES)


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


def value_text(value: Any) -> str:
    from . import cardrules, ownertext
    if isinstance(value, (dict, list)):
        text = cardrules.plain_value(value)
    else:
        text = cardrules.unescape(str(value))
    text = ownertext.one_line(text)
    return cardrules.shorten(text, VALUE_MAX)[0]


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


# -- the card -----------------------------------------------------------------------------------------------------

def describe(tool: str, args: Optional[Dict[str, Any]], store: Any = None) -> Dict[str, Any]:
    """{"kind": "script" | "followup" | "tool", "action" (the header's action), "lines" (the body), "button"}.
    `store` lets an own follow-up be said by what it is."""
    args = args or {}
    if is_script(tool, args):
        return {"kind": "script", "action": "run 1 cloud script", "lines": script_lines(args),
                "button": SCRIPT_ACTION}
    from . import hosttools
    if tool in hosttools.OWN_FOLLOWUP_TOOLS:
        return _followup(tool, args, store)
    from . import cardtemplates
    title = title_of(tool)
    verb, obj = cardtemplates.action_and_object(tool)
    action = " ".join(x for x in (verb.lower(), obj) if x)
    if hosttools.own_tool(tool):
        named = own_action(tool.rsplit("__", 1)[-1])
        return {"kind": "tool", "action": named[:1].lower() + named[1:], "lines": [named] + arg_lines(args),
                "button": named}
    return {"kind": "tool", "action": action, "lines": [title] + arg_lines(args), "button": ""}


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
    d = describe(tool, args, store)
    room = cardrules.HEADER_MAX_WORDS - len(d["action"].split())
    title = " ".join(cardrules._fit_words(task_title(req).split(), max(2, room)))
    made = f"{title}: {d['action']}" if title else d["action"][:1].upper() + d["action"][1:]
    return cardrules.fixed_header(made, summary=title, outcome=d["action"], kind="held", where="held call")


def body(req: Any, tool: str, args: Optional[Dict[str, Any]], why: str = "", store: Any = None) -> str:
    """The card's list (one item per line), then Then:, then at most one why line."""
    from . import askcard, ownertext
    d = describe(tool, args, store)
    lines = list(d["lines"])
    then = then_line(req)
    if then:
        lines.append(then)
    first = askcard.first_sentence(ownertext.one_line(why)) if why else ""
    first = re.sub(r"\s*Nothing has happened yet\.?\s*$", "", first).strip()
    if first:
        lines.append(f"Why: {first}")
    return "\n".join(lines)


def whole_text(tool: str, args: Optional[Dict[str, Any]]) -> str:
    """What More shows: the whole script, or every argument whole (an own follow-up: nothing more than its card)."""
    args = args or {}
    if is_script(tool, args):
        return str(args.get("code") or "").strip()
    from . import hosttools
    if tool in hosttools.OWN_FOLLOWUP_TOOLS:
        return ""
    return "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=1)}"
                     for k, v in args.items() if k not in _HIDDEN_ARGS)


def files(req: Any, tool: str, args: Optional[Dict[str, Any]]) -> List[str]:
    """The whole script or arguments as an attached file when too long to open on the card."""
    from . import originals
    text = whole_text(tool, args)
    if len(text) <= WHOLE_INLINE_MAX:
        return []
    name = "Script" if is_script(tool, args) else "Arguments"
    return originals.files([{"kind": "script", "name": name, "title": "", "text": text}],
                           f"held-{int(getattr(req, 'id', 0) or 0)}")
