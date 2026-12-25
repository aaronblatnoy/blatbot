"""Which class a tool call is in, decided by code from the call itself. A model never decides it.

Three classes:

- READ: the call only looks something up. Shown to be a read from the tool's name, the
  registry's read scopes, or, for tools that run code or queries, from the content: an AWS
  script whose every operation is a read, a single SELECT, a GET to the tool's own host.
  Reads never ask, for anyone's request or for proactive work.
- STEP: anything else that is not always held: a change on the way to a result (a draft, a
  branch, a document, a note). In a task the owner started himself it runs without asking.
  For proactive work and for other people's requests the existing holds still apply.
- HELD: always held for the owner's yes, whoever asked and whatever was said before: it
  reaches another person, merges to a default branch or deploys to production, changes
  anyone's access, deletes or overwrites what cannot be restored, spends money or starts paid
  compute, or changes account and security settings.

Anything that cannot be shown to be a read is not a read. For proactive work and other
people's requests an unclassifiable call stays held as before; in the owner's own task it is
looked over for the signs of the held class and runs when none is present.
"""

from __future__ import annotations

from inkbox_claude.instance import private

import ast
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional
from urllib.parse import urlparse

READ = "read"
STEP = "step"
HELD = "held"

# The always-held kinds, in the words a card or a chat reply uses.
HELD_KINDS = {
    "reach": "reaches another person",
    "release": "merges to a default branch or deploys to production",
    "access": "changes someone's access",
    "delete": "deletes or overwrites what cannot be restored",
    "spend": "spends money or starts paid compute",
    "account": "changes account or security settings",
    "run": "runs, starts or changes something in a live system",
    "marked": "is marked destructive by the server it runs on",
    "hard": "is a hard write",
    "unclassified": "is not classified yet, so it is a hard write until it is",
}


@dataclass(frozen=True)
class Verdict:
    cls: str
    kind: str = ""          # a HELD_KINDS key for HELD; "own" or "write" for STEP; the classifier for READ
    why: str = ""           # one plain line: what in the call decided it
    sure: bool = True       # False when the content could not be read and signs were looked for instead

    @property
    def held(self) -> bool:
        return self.cls == HELD

    @property
    def read(self) -> bool:
        return self.cls == READ


# ---------------------------------------------------------------------------------------------
# names
# ---------------------------------------------------------------------------------------------

def short_name(tool: str) -> str:
    """The tool's own name without the mcp__<server>__ prefix ("aws___run_script" keeps its
    leading underscores folded: "run_script")."""
    short = str(tool or "").split("__")[-1] if str(tool).startswith("mcp__") else str(tool or "")
    return short.strip("_").lower()


def server_of(tool: str) -> str:
    parts = str(tool or "").split("__")
    return parts[1].lower() if len(parts) >= 3 and parts[0] == "mcp" else ""


def tokens(text: str) -> List[str]:
    return [t for t in re.split(r"[^a-z0-9]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", str(text or "")).lower()) if t]


# "run" as a noun: the run of a workflow, a check or a job that a read verb looks up
# (gh_get_workflow_run, gh_get_check_run, get_autopilot_run). On 2026-12-09 gh_get_workflow_run was
# taken for a change because of the word "run", held in a prepared run, and became an ask card
# whose Approve performed only a lookup.
_RUN_OWNERS = {"workflow", "check", "job", "pipeline", "build", "test", "autopilot", "schedule", "task", "flow",
               "action", "actions", "suite", "dag", "agent", "deploy", "deployment"}


def noun_runs(toks: List[str]) -> List[str]:
    """The name's tokens without a "run" that names a thing (after a workflow, check, job ...),
    only when the name's verb is a read. "rerun_workflow_run" and "stop_autopilot_run" keep it."""
    if _verb(toks) not in READ_VERBS:
        return list(toks)
    return [t for i, t in enumerate(toks) if not (t == "run" and i > 0 and toks[i - 1] in _RUN_OWNERS)]


READ_VERBS = {"get", "list", "read", "search", "fetch", "find", "check", "count", "lookup", "inspect", "describe",
              "show", "view", "query", "snapshot", "whats", "my", "history", "recall", "preview", "diagnose",
              "status", "info", "overview", "browse", "head", "explain", "estimate", "quote", "validate", "lint",
              "audit", "screenshot", "resolve", "who", "whoami", "me", "today", "tabs",
              "trace", "debug", "health", "catalog", "summary", "insights", "analytics", "report", "stats",
              "recent", "unread", "fts", "search", "lookalikes", "similar", "relevant", "suggest"}
CHANGE_VERBS = {"create", "update", "delete", "remove", "write", "send", "reply", "forward", "post", "publish",
                "submit", "accept", "decline", "cancel", "manage", "execute", "run", "rerun", "set", "add", "save",
                "upload", "mark", "modify", "sync", "install", "uninstall", "insert", "append", "import", "move",
                "copy", "rename", "replace", "merge", "deploy", "redeploy", "restart", "stop", "start", "invoke",
                "trash", "purge", "destroy", "drop", "archive", "unarchive", "grant", "revoke", "invite", "share",
                "rotate", "mint", "approve", "reject", "complete", "fail", "dismiss", "pin", "unpin", "edit",
                "revise", "build", "generate", "rent", "purchase", "buy", "order", "pay", "checkout", "connect",
                "disconnect", "attach", "detach", "enable", "disable", "reset", "clear", "restore", "retry",
                "assign", "take", "steer", "log", "capture", "remember", "ingest", "push", "fork", "rsvp",
                "respond", "dial", "call", "schedule", "queue", "provision", "enroll", "join", "participate",
                "click", "type", "fill", "press", "select", "drag", "drop", "navigate", "evaluate", "hover",
                "login", "logout", "bump", "file", "link", "unlink", "record", "apply", "draft", "stage",
                "transition", "close", "reopen", "lock", "unlock", "mute", "archive", "label", "unlabel",
                "follow", "pause", "resume", "test", "exec", "rent", "batch", "bulk", "recolor", "refresh",
                "rebuild", "transfer", "confirm", "propose", "decide", "dispatch"}

# Words in a tool name that place a changing call in a held kind.
_REACH = {"send", "reply", "forward", "post", "publish", "invite", "share", "submit", "rsvp", "respond",
          "dial", "announce", "broadcast", "notify", "tweet", "comment"}
_RELEASE = {"merge", "deploy", "redeploy", "release", "promote", "restart", "stop", "rollback"}
_ACCESS = {"grant", "revoke", "permission", "permissions", "role", "roles", "access", "admin", "member",
           "members", "collaborator", "collaborators", "sharing", "delegation", "user", "users", "seat",
           "group", "groups", "sso"}
_DELETE = {"delete", "remove", "trash", "purge", "destroy", "drop", "truncate", "wipe", "clear", "erase",
           "overwrite", "cancel", "retire", "unpublish", "uninstall", "reset", "unlink", "disconnect", "detach",
           "bulk"}
_SPEND = {"rent", "purchase", "buy", "order", "pay", "payment", "checkout", "subscribe", "upgrade", "generate",
          "upscale", "render", "invoke", "runsync", "pod", "pods", "endpoint", "cluster", "gpu", "instance",
          "instances", "enrich", "credits", "train", "training", "outpaint", "reframe"}
_ACCOUNT = {"token", "tokens", "password", "passwords", "secret", "secrets", "key", "keys", "mfa", "sso",
            "signin", "sign", "auth", "oauth", "credential", "credentials", "privacy", "env", "logout",
            "account", "settings", "webhook", "webhooks"}

# Servers where any change spends money (compute, credits) or touches security configuration.
_SPEND_SERVERS = {"runpod", "treg", "comfy-cloud"}
_ACCOUNT_SERVERS = {"auth0"}


def _verb(toks: List[str]) -> str:
    """The first token that is a verb at all (a prefix like "bs" or "crm" is skipped)."""
    for t in toks:
        if t in READ_VERBS or t in CHANGE_VERBS:
            return t
    return ""


# ---------------------------------------------------------------------------------------------
# content classifiers for tools that run code, queries or HTTP
# ---------------------------------------------------------------------------------------------

AWS_SCRIPT_TOOLS = {"run_script"}
# AWS operations that only read. Anything else (create, change, delete, start, stop, invoke, run,
# send, publish, put, tag, attach ...) is not a read.
_AWS_READ_PREFIX = re.compile(r"^(Describe|List|Get|Search|Lookup|Head|BatchGet|Scan|Query|Select|Filter|"
                              r"Check|Validate|Simulate|Preview|Estimate|Download|Detect|Count|View|Explain|"
                              r"Verify|Decode)(?=[A-Z]|$)")
_AWS_NOT_READ = re.compile(r"(Invoke|Execute|Run|Start|Stop|Send|Publish|Put|Create|Delete|Update|Modify|"
                           r"Terminate|Reboot|Attach|Detach|Associate|Disassociate|Tag|Untag|Restore|Reset|"
                           r"Revoke|Authorize|Grant|Enable|Disable|Register|Deregister|Import|Copy|Upload|"
                           r"Purchase|Accept|Reject|Cancel|Rotate|Set|Add|Remove|Replace|Promote|Apply|"
                           r"Generate|Assume|Allocate|Release|Request|Respond|Rebuild|Resize|Retry|Signal)")
_AWS_OP_KIND = [
    (re.compile(r"^(Delete|Terminate|Remove|Purge|Drop|Disassociate|Deregister|Revoke|Detach|Cancel)"), "delete"),
    (re.compile(r"(Policy|Permission|Role|User|Group|AccessKey|LoginProfile|Grant|Authorize|Acl)"), "access"),
    (re.compile(r"(Password|Secret|Key|Token|Credential|Mfa|SAML|OIDC)"), "account"),
    (re.compile(r"^(Invoke|Execute|Start(Execution|QueryExecution|Query|Build|Pipeline|Automation))"), "run"),
    (re.compile(r"^(Run|Start|Purchase|Allocate|Request|Create.*(Instance|Cluster|Endpoint|Job))"), "spend"),
    (re.compile(r"^(Send|Publish)"), "reach"),
]


# Names a script could use to reach AWS without naming the operation where it can be read:
# building code or looking a function up at run time.
_SCRIPT_ESCAPES = frozenset({"exec", "eval", "compile", "__import__", "getattr", "setattr", "delattr",
                             "globals", "locals", "vars", "__builtins__", "breakpoint"})
# Modules that can hand a script the function without its name (the module table, frames, live
# objects, rebuilt code). Modules that only touch the sandbox's own files or processes are not here:
# the sandbox reaches AWS through call_boto3 alone.
_SCRIPT_ESCAPE_MODULES = frozenset({"importlib", "builtins", "sys", "inspect", "ctypes", "runpy", "code",
                                    "pickle", "marshal", "types", "gc"})
# Attributes that lead from an object to the namespace holding call_boto3 (frames, a function's
# globals, class internals). The few double-underscore names a plain script reads are let through.
_SCRIPT_FRAME_ATTRS = frozenset({"f_globals", "f_locals", "f_builtins", "f_back", "gi_frame", "cr_frame",
                                 "ag_frame", "tb_frame", "func_globals"})
_SCRIPT_PLAIN_DUNDERS = frozenset({"__name__", "__doc__", "__qualname__"})
_AWS_HELPER = "aws_mcp"
_AWS_HELPER_READS = frozenset({"search_functions"})


_FUNC_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)
_OPAQUE = object()      # inside a lambda or a class: a call there can be read, but cannot be a helper
_KW = "kw"              # the operation is given as the keyword operation_name


def _own_params(fn: Any) -> set:
    a = fn.args
    return {x.arg for x in (a.posonlyargs + a.args + a.kwonlyargs)}


def _stores(fn: Any, name: str) -> bool:
    """Whether the function ever rebinds `name` (then what it forwards cannot be read)."""
    return any(isinstance(n, ast.Name) and n.id == name and not isinstance(n.ctx, ast.Load)
               for n in ast.walk(fn))


def _op_argument(call: ast.Call, how: Any, defs: Dict[str, Any], callee: str) -> Any:
    """The expression that gives the operation in this call, or None when the call does not
    give it in plain sight."""
    if how == _KW:
        return next((k.value for k in call.keywords if k.arg == "operation_name"), None)
    param = how[1]
    named = next((k.value for k in call.keywords if k.arg == param), None)
    if named is not None:
        return named
    fn = defs[callee]
    order = [x.arg for x in (fn.args.posonlyargs + fn.args.args)]
    if param in order:
        i = order.index(param)
        if i < len(call.args) and not any(isinstance(x, ast.Starred) for x in call.args[:i + 1]):
            return call.args[i]
    return None


def _forwards(call: ast.Call, how: Any, fn: Any, defs: Dict[str, Any], callee: str) -> Any:
    """How `fn` hands the operation it was given on to this call: None when it does not.

    Two plain shapes only: its own **kwargs passed straight through, or one of its own
    parameters used as the operation. The parameter must never be rebound inside it."""
    if not isinstance(fn, _FUNC_DEFS) or fn.decorator_list:
        return None
    given = _op_argument(call, how, defs, callee)
    if isinstance(given, ast.Name) and given.id in _own_params(fn) and not _stores(fn, given.id):
        return ("param", given.id)
    if given is None and how == _KW and fn.args.kwarg is not None:
        spread = [k.value for k in call.keywords if k.arg is None]
        if len(spread) == 1 and isinstance(spread[0], ast.Name) and spread[0].id == fn.args.kwarg.arg \
                and not _stores(fn, fn.args.kwarg.arg):
            return _KW
    return None


def _aws_operations(code: str) -> tuple[List[str], bool]:
    """Every AWS operation the script names, and whether the script can be read in full.

    The sandbox reaches AWS only through call_boto3 (operation_name=...) and the aws_mcp helper
    module. The script is readable only when every way it could reach AWS is in plain sight:
    call_boto3, and any small function of the script's own that only hands its operation on to
    it, is only ever called directly with a literal operation name; none of them is stored,
    passed, wrapped, redefined or looked up; the helper module is used only to search its own
    functions; and nothing builds code or finds names at run time. Anything else cannot be read."""
    ops: List[str] = []
    readable = True
    try:
        tree = compile(code or "", "<script>", "exec", flags=ast.PyCF_ONLY_AST | ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    except (SyntaxError, ValueError):
        tree = None
    if tree is None:
        # Not parseable as Python: read what can be read, and call it unreadable.
        for m in re.finditer(r"operation_name\s*=\s*(['\"])([A-Za-z0-9_]+)\1", code or ""):
            ops.append(m.group(2)[:1].upper() + m.group(2)[1:])
        return ops, False

    # Where each call sits: the function of the script's own that contains it (None at the top).
    inside: Dict[int, Any] = {}
    calls: List[ast.Call] = []
    defs: Dict[str, Any] = {}
    defined_twice: set = set()

    def visit(node: Any, fn: Any) -> None:
        for child in ast.iter_child_nodes(node):
            inner = fn
            if isinstance(child, _FUNC_DEFS):
                if child.name in defs:
                    defined_twice.add(child.name)
                defs[child.name] = child
                inner = child if fn is None else _OPAQUE      # only top-level functions can be helpers
            elif isinstance(child, (ast.Lambda, ast.ClassDef)):
                inner = _OPAQUE
            if isinstance(child, ast.Call):
                calls.append(child)
                inside[id(child)] = fn
            visit(child, inner)

    visit(tree, None)

    # The functions that reach AWS: call_boto3, and the script's own functions that hand on to it.
    reach: Dict[str, Any] = {"call_boto3": _KW}
    grew = True
    while grew:
        grew = False
        for call in calls:
            callee = call.func.id if isinstance(call.func, ast.Name) else ""
            fn = inside[id(call)]
            if callee not in reach or not isinstance(fn, _FUNC_DEFS) or fn.name in reach:
                continue
            how = _forwards(call, reach[callee], fn, defs, callee)
            if how:
                reach[fn.name] = how
                grew = True
    if "call_boto3" in defs or defined_twice & set(reach):
        readable = False

    direct: set = set()                    # names in `reach` that are the function of a call
    helper_reads: set = set()              # aws_mcp names used as aws_mcp.<a read>(...) or help(aws_mcp)
    for call in calls:
        fn_expr = call.func
        fname = fn_expr.attr if isinstance(fn_expr, ast.Attribute) else fn_expr.id if isinstance(fn_expr, ast.Name) else ""
        owner = fn_expr.value.id if isinstance(fn_expr, ast.Attribute) and isinstance(fn_expr.value, ast.Name) else ""
        if isinstance(fn_expr, ast.Name) and fname in reach:
            direct.add(id(fn_expr))
            where = inside[id(call)]
            if isinstance(where, _FUNC_DEFS) and where.name in reach \
                    and _forwards(call, reach[fname], where, defs, fname):
                continue                   # a helper handing its own operation on: its callers name it
            given = _op_argument(call, reach[fname], defs, fname)
            if isinstance(given, ast.Constant) and isinstance(given.value, str):
                ops.append(given.value[:1].upper() + given.value[1:])
            else:
                readable = False
        elif fname == "call_boto3":
            readable = False               # reached through something else (x.call_boto3)
        elif owner == _AWS_HELPER:
            if fname in _AWS_HELPER_READS:
                helper_reads.add(id(fn_expr.value))
            else:
                readable = False
        elif fname == "help" and len(call.args) == 1 and isinstance(call.args[0], ast.Name) \
                and call.args[0].id == _AWS_HELPER:
            helper_reads.add(id(call.args[0]))

    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            if node.id in reach and id(node) not in direct:
                readable = False           # stored, passed, wrapped or rebound: later calls cannot be read
            elif node.id == _AWS_HELPER and id(node) not in helper_reads:
                readable = False
            elif node.id in _SCRIPT_ESCAPES:
                readable = False
        elif isinstance(node, ast.Attribute):
            if node.attr == "call_boto3" or node.attr in _SCRIPT_FRAME_ATTRS \
                    or (node.attr.startswith("__") and node.attr not in _SCRIPT_PLAIN_DUNDERS):
                readable = False           # a route to the function that does not name it
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                bound = alias.asname or root
                if root in _SCRIPT_ESCAPE_MODULES or bound in reach \
                        or (root == _AWS_HELPER and (alias.asname or "." in alias.name)):
                    readable = False
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root in _SCRIPT_ESCAPE_MODULES or root == _AWS_HELPER or node.level \
                    or any((a.asname or a.name) in reach or a.name == "*" for a in node.names):
                readable = False
        elif isinstance(node, (ast.Global, ast.Nonlocal)) and set(node.names) & set(reach):
            readable = False
        elif isinstance(node, ast.arg) and node.arg in reach:
            readable = False
        elif isinstance(node, ast.ExceptHandler) and node.name in reach:
            readable = False
        elif isinstance(node, ast.ClassDef) and node.name in reach:
            readable = False
    return ops, readable


def _snake_to_camel(op: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in op.split("_")) if "_" in op else op


def aws_op_kind(op: str) -> str:
    op = _snake_to_camel(op)
    for pattern, kind in _AWS_OP_KIND:
        if pattern.search(op):
            return kind
    return "run"


def is_aws_read_op(op: str) -> bool:
    op = _snake_to_camel(op)
    return bool(_AWS_READ_PREFIX.match(op)) and not (op.startswith(("GetAndDelete", "ExecuteStatement")))


_SIGN_OP = re.compile(r"\b((?:" + _AWS_NOT_READ.pattern + r")[A-Z][A-Za-z]*|(?:invoke|execute|run|start|stop|send|"
                      r"publish|put|create|delete|update|modify|terminate|reboot|attach|detach|tag|restore|"
                      r"revoke|authorize|grant|enable|disable|register|deregister|purchase|rotate|remove|"
                      r"replace)_[a-z_]+)\b")


def classify_aws_script(code: str, *, owner_task: bool) -> Verdict:
    ops, readable = _aws_operations(code)
    writes = [op for op in ops if not is_aws_read_op(op)]
    if writes:
        op = writes[0]
        return Verdict(HELD, aws_op_kind(op), f"the script calls {op}, which is not a read")
    if readable:
        if ops:
            return Verdict(READ, "aws", "every AWS operation in the script reads: " + ", ".join(sorted(set(ops))[:6]))
        return Verdict(READ, "aws", "the script calls no AWS operation")
    # Part of it cannot be read. Look for the signs of a change in the text itself.
    sign = _SIGN_OP.search(code or "")
    if sign:
        word = sign.group(1)
        return Verdict(HELD, aws_op_kind(_snake_to_camel(word)), f"the script mentions {word}", sure=False)
    if owner_task:
        return Verdict(STEP, "write", "the script's operations could not all be read and show no sign of a change",
                       sure=False)
    return Verdict(STEP, "write", "the script's operations could not all be read", sure=False)


_SQL_STRIP = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/", re.S)
_SQL_READ_START = re.compile(r"^\s*(select|with|show|explain|describe|desc|values|table)\b", re.I)
_SQL_WRITE = re.compile(r"\b(insert|update|delete|merge|upsert|drop|alter|create|truncate|grant|revoke|copy|call|"
                        r"do|lock|vacuum|refresh|reindex|cluster|comment|set|reset|into|analyze|execute|perform)\b",
                        re.I)


def classify_sql(sql: str) -> Verdict:
    text = _SQL_STRIP.sub(" ", str(sql or ""))
    body = text.strip().rstrip(";").strip()
    if not body:
        return Verdict(STEP, "write", "the query is empty", sure=False)
    if ";" in body:
        return Verdict(*_sql_write_kind(body), sure=True) if _SQL_WRITE.search(body) else \
            Verdict(STEP, "write", "the query has more than one statement")
    if re.search(r"\bfor\s+(update|share)\b", body, re.I):
        locked = re.sub(r"\bfor\s+(update|share)\b", " ", body, flags=re.I)
        if _SQL_READ_START.match(locked) and not _SQL_WRITE.search(locked):
            return Verdict(STEP, "write", "a SELECT that locks rows")
    if _SQL_READ_START.match(body) and not _SQL_WRITE.search(body):
        return Verdict(READ, "sql", "a single SELECT")
    if _SQL_WRITE.search(body):
        return Verdict(*_sql_write_kind(body))
    return Verdict(STEP, "write", "the query is not a plain SELECT", sure=False)


def _sql_write_kind(body: str) -> tuple:
    if re.search(r"\b(grant|revoke)\b|\b(create|alter|drop)\s+(role|user)\b", body, re.I):
        return HELD, "access", "the query changes database access"
    if re.search(r"\b(update|delete|merge|upsert|drop|truncate|alter)\b", body, re.I):
        return HELD, "delete", "the query changes or removes stored rows"
    return STEP, "write", "the query adds rows or objects"


def classify_graphql(query: str) -> Verdict:
    q = _SQL_STRIP.sub(" ", str(query or "")).strip()
    if re.match(r"^(query\b|\{)", q, re.I) and not re.search(r"\bmutation\b", q, re.I):
        return Verdict(READ, "graphql", "a GraphQL query with no mutation")
    m = re.search(r"\bmutation\b[^{]*\{\s*([A-Za-z_]\w*)", q)
    name = m.group(1) if m else ""
    kind = _name_kind(tokens(name), "")
    if kind:
        return Verdict(HELD, kind, f"the mutation {name} {HELD_KINDS[kind]}")
    return Verdict(STEP, "write", f"the mutation {name or '(unnamed)'}")


_HTTP_READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def classify_http(args: Dict[str, Any], *, allowed_hosts: Iterable[str] = ()) -> Verdict:
    method = str(args.get("method") or "GET").upper()
    target = str(args.get("url") or args.get("path") or args.get("endpoint") or "")
    host = urlparse(target).hostname or ""
    if method in _HTTP_READ_METHODS:
        if not host:
            return Verdict(READ, "http", f"a {method} to the tool's own host")
        if host.lower() in {h.lower() for h in allowed_hosts if h}:
            return Verdict(READ, "http", f"a {method} to {host}, a host already allowed")
        return Verdict(STEP, "write", f"a {method} to {host}, which is not an allowed host", sure=False)
    if method == "DELETE":
        return Verdict(HELD, "delete", "an HTTP DELETE")
    words = tokens(target) + tokens(json.dumps(args.get("body") or args.get("json") or args.get("data") or "",
                                              default=str))[:80]
    kind = _name_kind(words, "")
    if kind:
        return Verdict(HELD, kind, f"an HTTP {method} that {HELD_KINDS[kind]}", sure=False)
    return Verdict(STEP, "write", f"an HTTP {method}", sure=False)


def _is_sql_tool(short: str, args: Dict[str, Any]) -> bool:
    return ("sql" in tokens(short) or short in ("query", "execute_query", "run_query")) and \
        isinstance(args.get("query") or args.get("sql"), str)


def _is_graphql_tool(short: str, args: Dict[str, Any]) -> bool:
    return "graphql" in tokens(short) and isinstance(args.get("query"), str)


def _is_http_tool(short: str, args: Dict[str, Any]) -> bool:
    t = tokens(short)
    return (bool({"api", "http", "request", "fetch"} & set(t)) and
            ("url" in args or "path" in args or "endpoint" in args) and
            ("method" in args or "get" in t))


# ---------------------------------------------------------------------------------------------
# the held kinds from the name and arguments
# ---------------------------------------------------------------------------------------------

def _name_kind(toks: List[str], server: str) -> str:
    """The held kind a changing tool name points at, or ""."""
    if not toks:
        return ""
    verb = _verb(toks)
    if verb in READ_VERBS and not (set(toks) & {"delete", "send", "merge", "deploy", "revoke", "grant"}):
        return ""
    s = set(toks)
    if s & _DELETE and not (verb in ("create", "add", "save", "draft")):
        return "delete"
    if "merge" in s and s & {"records", "record", "duplicate", "duplicates", "contacts", "people"}:
        return "delete"
    if s & {"merge", "deploy", "redeploy", "release", "promote", "rollback"} or \
            (s & {"restart", "stop"} and verb in ("restart", "stop", "control", "pod", "")):
        return "release"
    if s & _REACH and not (s & {"draft", "stage", "preview", "test"} and not s & {"send", "publish"}):
        return "reach"
    if verb in CHANGE_VERBS or not verb:
        if s & _ACCESS:
            return "access"
        if s & _ACCOUNT:
            return "account"
        if s & _SPEND or server in _SPEND_SERVERS:
            return "spend"
        if server in _ACCOUNT_SERVERS:
            return "account"
    return ""


_OWN_WORDS = {"draft", "drafts", "doc", "docs", "document", "file", "files", "folder", "sheet", "spreadsheet",
              "table", "branch", "pull", "pr", "note", "notes", "task", "tasks", "memory", "remember", "capture",
              "event", "calendar", "label", "labels", "page", "comment", "fact", "issue", "issues", "todo",
              "deck", "slide", "slides", "brief"}


def _attendees_reach(args: Dict[str, Any], owner_only: Callable[[List[str]], bool]) -> bool:
    people = []
    for key in ("attendees", "guests", "invitees", "add_attendees", "participants"):
        v = args.get(key)
        for item in (v if isinstance(v, (list, tuple)) else [v] if v else []):
            if isinstance(item, dict):
                item = item.get("email") or item.get("address") or ""
            if str(item or "").strip():
                people.append(str(item).strip())
    return bool(people) and not owner_only(people)


_DEFAULT_BRANCHES = {"main", "master", "trunk", "production", "prod", "release"}


def _push_to_default(short: str, args: Dict[str, Any]) -> bool:
    if short not in ("push_files", "create_or_update_file", "delete_file", "update_file"):
        return False
    branch = str(args.get("branch") or "").strip().lower()
    return not branch or branch in _DEFAULT_BRANCHES


_SIGNS = re.compile(r"\b(send|submit|post|publish|delete|remove|pay|purchase|buy|checkout|order|invite|share|"
                    r"confirm|merge|deploy|grant|revoke|transfer|sign out|log out|unsubscribe|book|rsvp|accept|"
                    r"decline|reply|forward|place order)\b", re.I)


# ---------------------------------------------------------------------------------------------
# the LMS connection's browser tools
# ---------------------------------------------------------------------------------------------
# Navigating, reading a page and taking a screenshot are reads; clicking, selecting and typing are
# steps; pressing any Submit or confirmation control is the held submit, and only the school
# routine's approved submit (gate/schoolwork.py) presses one. A run that tries is refused outright
# (lms_refusal, enforced in permhook.decide and again at the shared connection for clicks that name
# their target only by a snapshot reference).

LMS_SERVER = "brightspace"
LMS_BROWSER_READS = frozenset({"bs_browser_navigate", "bs_browser_snapshot", "bs_browser_screenshot",
                               "bs_browser_wait_for"})
LMS_BROWSER_STEPS = frozenset({"bs_browser_click", "bs_browser_select", "bs_browser_fill", "bs_browser_type",
                               "bs_browser_press", "bs_browser_hover", "bs_browser_back"})
# A control whose name says it hands something in or confirms it.
SUBMIT_CONTROL = re.compile(r"\b(submit|submission|confirm|finish|turn\s*in|hand\s*in|send|post|publish|"
                            r"end\s+attempt|save\s+and\s+(exit|close|submit)|complete|done|grade|start\s+quiz|"
                            r"begin\s+quiz|continue\s+quiz|yes)\b", re.I)
_ENTER = re.compile(r"^\s*(enter|return|numpadenter|ctrl\+enter|control\+enter|meta\+enter)\s*$", re.I)


def lms_refusal(tool: str, args: Optional[Dict[str, Any]] = None, *, ref_name: Optional[str] = None,
                ref_known: bool = True) -> str:
    """Why a run may not make this LMS browser call ("" when it may). `ref_name` is the accessible
    name a snapshot reference points at, when the caller looked it up; `ref_known` False when it
    could not be found."""
    if server_of(tool) != LMS_SERVER:
        return ""
    short = short_name(tool)
    args = dict(args or {})
    if short in ("bs_browser_evaluate", "bs_browser_upload", "bs_browser_download"):
        return f"{short} can do anything on the page or hand in a file"
    if short not in LMS_BROWSER_STEPS:
        return ""
    if short == "bs_browser_press" and _ENTER.match(str(args.get("key") or "")):
        return "pressing Enter can submit the form"
    if short == "bs_browser_type" and args.get("submit"):
        return "typing with submit presses Enter, which can submit the form"
    if short in ("bs_browser_hover", "bs_browser_back", "bs_browser_select", "bs_browser_fill") and \
            not (short == "bs_browser_select" and SUBMIT_CONTROL.search(json.dumps(args.get("values") or ""))):
        return ""
    named = " ".join(str(v) for v in (args.get("name"), ref_name) if v)
    if SUBMIT_CONTROL.search(named):
        return f"\"{named.strip()}\" is a Submit or confirmation control"
    if args.get("ref") and not ref_known:
        return "the element behind that reference could not be named; use its role and name"
    return ""


# ---------------------------------------------------------------------------------------------
# what the tool's own server says about it (MCP tool annotations)
# ---------------------------------------------------------------------------------------------
# An MCP server may mark a tool destructiveHint or readOnlyHint (the hints are recorded at sync,
# gate/scopes.py TOOL_HINTS). They only ever add caution:
#   - destructiveHint: true holds the call for the owner, whatever its name says; the one
#     exception is a script for the cloud script tool that was read in full and only reads;
#   - readOnlyHint: true makes a call a read only when its name has no verb at all, so the name
#     cannot say either way, and nothing about it is destructive or reaches anyone.
# A hint never releases a call the name or arguments place in the held class or name as a change.

def tool_hints(tool: str) -> Dict[str, bool]:
    """The annotations the tool's server gave it ({"destructiveHint": True, ...}); {} when none."""
    try:
        from .scopes import TOOL_HINTS
        return dict(TOOL_HINTS.get(str(tool or "")) or {})
    except Exception:  # noqa: BLE001  no hints is the old behavior, never an error
        return {}


def guess(tool: str, args: Optional[Dict[str, Any]] = None, *, owner_task: bool = False,
             owner_only: Optional[Callable[[List[str]], bool]] = None,
             read_tools: Iterable[str] = (), read_scope_tools: Iterable[str] = (),
             allowed_hosts: Iterable[str] = (), hints: Optional[Dict[str, bool]] = None) -> Verdict:
    """Today's name-and-argument guess at the class of one call: used ONLY by the seeding command
    (gate/toolseed.py) to propose the tool table. Every decision reads the table (classify, below).
    `owner_only(recipients)` says whether every recipient is the owner himself; `read_tools` are tools
    known to only read (feeds); `read_scope_tools` the tools of registry scopes that are read-only
    through and through; `hints` the tool's MCP annotations (default: as recorded at sync)."""
    hints = tool_hints(tool) if hints is None else dict(hints)
    verdict = _classify(tool, args, owner_task=owner_task, owner_only=owner_only, read_tools=read_tools,
                        read_scope_tools=read_scope_tools, allowed_hosts=allowed_hosts,
                        read_only_hint=hints.get("readOnlyHint") is True and hints.get("destructiveHint") is not True)
    if hints.get("destructiveHint") is True and not verdict.held:
        if verdict.read and verdict.sure and content_was_read(tool):
            # The mark says what the tool can do; here the whole script was read and every
            # operation in it only reads. A read never waits for the owner.
            return verdict
        return Verdict(HELD, "marked", f"{short_name(tool)} is marked destructive by {server_of(tool) or 'its server'}")
    return verdict


def classify(tool: str, args: Optional[Dict[str, Any]] = None, *, owner_task: bool = False,
             owner_only: Optional[Callable[[List[str]], bool]] = None,
             read_tools: Iterable[str] = (), read_scope_tools: Iterable[str] = (),
             allowed_hosts: Iterable[str] = (), hints: Optional[Dict[str, bool]] = None) -> Verdict:
    """The class of one call, from the tool table (gate/toolclass.py) and nothing else: a read is READ, a write is
    STEP, a hard write (and any tool the table does not hold) is HELD. The other parameters are kept for the callers
    of before and decide nothing: no name, scope or server mark is read here."""
    from . import toolclass
    c = toolclass.class_of(tool, args or {}, owner_only=owner_only)
    return verdict_of(c)


def verdict_of(c: Any) -> Verdict:
    """A table answer (toolclass.CallClass) in the Verdict shape the callers read."""
    from . import toolclass
    if c.cls == toolclass.READ:
        return Verdict(READ, "table", c.why, c.sure)
    if c.cls == toolclass.WRITE:
        return Verdict(STEP, c.kind if c.kind in ("own", "write") else "write", c.why, c.sure)
    return Verdict(HELD, c.kind if c.kind in HELD_KINDS else "hard", c.why, c.sure)


def browser_read_step(tool: str, args: Optional[Dict[str, Any]] = None) -> bool:
    """A browser call the table says only reads (opening a page, a snapshot, a screenshot, its tabs)."""
    if server_of(tool) not in ("playwright", "browser-use"):
        return False
    short = short_name(tool)
    if short == "browser_close" or short == "browser_tabs" and str((args or {}).get("action") or "list").lower() not in (
            "list", "select"):
        return False            # never his to approve (toolclass.own_browser_housekeeping), but not a look at a page either
    from . import toolclass
    return toolclass.class_of(tool, args or {}).read


def content_was_read(tool: str) -> bool:
    """Whether the call's own content decides its class and can be read in full: a script for
    the cloud script tool, whose every operation is named in the script (_aws_operations).
    Queries and HTTP calls are not here: a server's mark on those still holds the call."""
    return server_of(tool).startswith("aws") and short_name(tool) in AWS_SCRIPT_TOOLS


def _classify(tool: str, args: Optional[Dict[str, Any]], *, owner_task: bool,
              owner_only: Optional[Callable[[List[str]], bool]], read_tools: Iterable[str],
              read_scope_tools: Iterable[str], allowed_hosts: Iterable[str], read_only_hint: bool) -> Verdict:
    from .jevagent import guess_destructive as is_destructive, guess_outbound_message as is_outbound_message, recipients_of
    args = dict(args or {})
    owner_only = owner_only or (lambda _r: False)
    short = short_name(tool)
    server = server_of(tool)
    toks = tokens(short)

    # The LMS's browser: reads, steps, and the submit that only the approved school routine makes.
    if server == LMS_SERVER and short.startswith("bs_browser_"):
        refused = lms_refusal(tool, args)
        if refused:
            return Verdict(HELD, "reach", refused)
        if short in LMS_BROWSER_READS:
            return Verdict(READ, "name", f"{short} only opens or looks at a page")
        if short in LMS_BROWSER_STEPS:
            sign = _SIGNS.search(" ".join(str(args.get(k) or "") for k in ("name", "values")))
            if sign:
                # A control named for a send, a delete or a payment waits for his yes like any other.
                kind = "delete" if sign.group(1).lower() in ("delete", "remove") else "reach"
                return Verdict(HELD, kind, f"the step names \"{sign.group(1)}\"", sure=False)
            return Verdict(STEP, "write", f"{short} is a step on the page with no sign of a submit")

    # Tools that run code or queries: the content decides.
    if server.startswith("aws") and short in AWS_SCRIPT_TOOLS:
        return classify_aws_script(str(args.get("code") or ""), owner_task=owner_task)
    if _is_graphql_tool(short, args):
        return classify_graphql(args["query"])
    if _is_sql_tool(short, args):
        return classify_sql(args.get("query") or args.get("sql"))
    if _is_http_tool(short, args):
        return classify_http(args, allowed_hosts=allowed_hosts)

    action = str(args.get("action") or args.get("operation") or args.get("method") or "").lower()
    if read_only_hint and not action and not _changes_by_name(toks):
        # Its server says it only reads and its name has no word for a change: a name that only names a thing ("roles",
        # "account_stages", "calendar") is not a sign of one (2026-12-23: such reads were seeded as hard writes).
        return Verdict(READ, "hint", f"{short} is marked read-only by {server or 'its server'}")

    # Reaching another person: words put in front of someone, or guests on an event.
    if is_outbound_message(tool, args):
        recips = recipients_of(args)
        if recips and owner_only(recips):
            return Verdict(STEP, "own", "a message to the owner himself")
        return Verdict(HELD, "reach", "it puts words in front of " + (", ".join(recips[:3]) or "someone"))
    if _attendees_reach(args, owner_only):
        return Verdict(HELD, "reach", "the event has other guests, who are sent an invitation")
    if _push_to_default(short, args):
        return Verdict(HELD, "release", "it writes to the default branch")

    kind = _name_kind(toks + tokens(action), server)
    if kind:
        return Verdict(HELD, kind, f"{short} {HELD_KINDS[kind]}")
    if is_destructive(tool, args) and short not in AWS_SCRIPT_TOOLS and not (
            _destructive_word_only_inside_a_noun(short, toks, args)
            and _is_read_name(tool, short, toks, action, args, read_tools, read_scope_tools)):
        return Verdict(HELD, "delete", f"{short} deletes, cancels or replaces something")

    # Reads.
    if _is_read_name(tool, short, toks, action, args, read_tools, read_scope_tools):
        return Verdict(READ, "name", f"{short} only looks something up")

    # Browser steps: what is clicked or typed may submit something.
    if server in ("playwright", "browser-use") or "browser" in toks:
        from . import toolclass
        sign = _SIGNS.search(toolclass.words_of(tool, args))
        if sign:
            return Verdict(HELD, "reach", f"the browser step mentions \"{sign.group(1)}\"", sure=False)
        return Verdict(STEP, "write", "a browser step with no sign of a send or payment", sure=False)

    if set(toks) & _OWN_WORDS or verb_is(toks, {"save", "remember", "capture", "draft", "label", "pin"}):
        return Verdict(STEP, "own", f"{short} changes something in the owner's own space")
    if not _verb(toks) and read_only_hint and not action:
        # The name says neither read nor change, and nothing above found a send, a delete or a held
        # kind: the server's own readOnlyHint decides (the only place a hint can make a read).
        return Verdict(READ, "hint", f"{short} is marked read-only by {server or 'its server'}")
    return Verdict(STEP, "write", f"{short} changes something", sure=bool(_verb(toks)))


# Words that say a change as well as a thing ("a post", "the record", "a file"): alone they decide nothing here.
_ALSO_NOUNS = frozenset({"file", "record", "log", "test", "trace", "batch", "post", "comment", "label", "draft", "note",
                         "schedule", "message", "invite", "share", "export", "download", "set", "run", "start", "stop"})


def _changes_by_name(toks: List[str]) -> bool:
    """Whether the name says a change: its verb is one, or any word in it can only be one."""
    words = set(toks)
    changing = CHANGE_VERBS | _STRONG_CHANGE | _DELETE | _RELEASE
    return _verb(toks) in changing or bool(words & (changing - _ALSO_NOUNS)) or \
        (bool(toks) and toks[0] in _STRONG_CHANGE) or bool(words & {"send", "submit", "code", "logout"})


def _destructive_word_only_inside_a_noun(short: str, toks: List[str], args: Dict[str, Any]) -> bool:
    """True when the delete-or-release pattern (jevagent.is_destructive) matched the name only inside a
    longer word that is not itself a changing word: "deploy" in "deployments", "cancel" in "cancelled".
    vercel_list_deployments (list the last deployments) was held as a delete on 2026-12-12 for this.
    A whole changing word, a phrase across words ("submit_assignment") or a changing action argument
    still counts, and the caller also needs the whole name to read as a read."""
    from .jevagent import _DESTRUCTIVE_RE
    act = str(args.get("action") or "").lower()
    if act and _DESTRUCTIVE_RE.search(act):
        return False
    changing = CHANGE_VERBS | _DELETE | _RELEASE | _STRONG_CHANGE
    hits = list(_DESTRUCTIVE_RE.finditer(short))
    if not hits:
        return False
    low = short.lower()
    for m in hits:
        start, end = m.span()
        # The word (letters and digits) the match sits in.
        a = start
        while a > 0 and low[a - 1].isalnum():
            a -= 1
        b = end
        while b < len(low) and low[b].isalnum():
            b += 1
        word = low[a:b]
        if not re.fullmatch(r"[a-z0-9]+", low[start:end]) or word == low[start:end] or word in changing:
            return False
    return True


# A tool's own server named before its verb ("vercel_list_deployments" on the vercel server,
# "qb_list_reports" on quickbooks): the server's words and their common short forms.
_SERVER_SHORT = {"quickbooks": ("qb",), "analytics": ("ga",), "telegram": ("tg",),
                 "github": ("gh",), "brightspace": ("bs",), "linkedin": ("li",), "instagram": ("ig",),
                 "google": ("ga", "gmail", "gcal"), "dropbox": ("dbx",), "runpod": ("rp",),
                 **{k: tuple(v) for k, v in private("callclass", "server_short", {}).items()}}   # the owner's own servers


def server_words(server: str) -> set:
    words = set(tokens(server))
    for w in list(words) + [server]:
        words.update(_SERVER_SHORT.get(w, ()))
    return words


def strip_server_word(short: str, server: str) -> str:
    """The tool's short name without its own server's words in front ("vercel_list_deployments" on
    vercel-work reads "list_deployments"). Nothing else is taken off."""
    words = server_words(server)
    parts = re.split(r"[_-]", short)
    i = 0
    while i < len(parts) - 1 and parts[i] in words:
        i += 1
    return "_".join(parts[i:]) if i else short


def verb_is(toks: List[str], verbs: set) -> bool:
    return _verb(toks) in verbs


_STRONG_CHANGE = {"create", "update", "delete", "remove", "write", "send", "reply", "forward", "post", "publish",
                  "submit", "set", "add", "save", "upload", "modify", "insert", "append", "move", "rename",
                  "replace", "merge", "deploy", "trash", "purge", "destroy", "drop", "grant", "revoke", "invite",
                  "share", "execute", "run", "start", "stop", "invoke", "download", "export", "mark", "manage",
                  "cancel", "accept", "decline", "pay", "purchase", "rent", "generate", "install"}

_PREFIXED_READ = re.compile(r"^(?:(?:bs|gh|inkbox|vault|code|browser|crm|iq|dol|qb|tg|li|ig|ga|fp|"
                            r"crm_ibd|crm_people|crm_tasks|crm_meetings|crm_tm)_)*(?:get|list|read|search|fetch|"
                            r"find|check|count|lookup|inspect|describe|snapshot|whats_due|my_grades|notifications|"
                            r"history|recall|show|view|query|overview|status|whoami|me|today|diagnose|health|"
                            r"overdue|unread|recent|trace)(?:_|$)")


def _is_read_name(tool: str, short: str, toks: List[str], action: str, args: Dict[str, Any],
                  read_tools: Iterable[str], read_scope_tools: Iterable[str]) -> bool:
    toks = noun_runs(toks)
    if action and not re.match(r"^(get|list|read|search|fetch|find|check|count|describe|show|view|status|logs?|"
                               r"query|inspect|info|overview|history)(?:_|$)", action):
        return False
    if any(args.get(k) for k in ("mark_as_read", "mark_read", "delete_after_read")):
        return False
    if set(toks) & _STRONG_CHANGE:
        return False            # "get_or_create_event", "list_and_send": a change anywhere in the name
    if action and _verb(toks) not in CHANGE_VERBS:
        return True             # a resource tool asked for its read action ("application", action "get")
    if set(toks) & (CHANGE_VERBS - {"download", "export", "test", "log", "file", "record", "trace", "batch"}) and \
            _verb(toks) not in READ_VERBS:
        return False
    if tool in set(read_tools) or tool == "WebSearch" or short == "query_freebusy":
        return True
    if _PREFIXED_READ.match(short) or _PREFIXED_READ.match(strip_server_word(short, server_of(tool))):
        return True
    if _verb(toks) in READ_VERBS and not set(toks) & (CHANGE_VERBS - READ_VERBS):
        return True
    return tool in set(read_scope_tools)


_REGISTRY_READ: Optional[frozenset] = None


# A browser step that only looks: it goes to a page, waits on it, or reads what is on it (its snapshot, a
# screenshot, its tabs, its console or network log). A server may mark these destructive (Playwright marks
# browser_navigate and browser_tabs), and their names carry no read verb, so the classes above call them steps.
# The permission hook reads them as reads where reads never ask (permhook.reads_never_ask). Clicking, typing,
# filling, pressing, uploading and running code are never in it.
BROWSER_READ_STEPS = frozenset({"browser_navigate", "browser_navigate_back", "browser_snapshot",
                                "browser_take_screenshot", "browser_wait_for", "browser_console_messages",
                                "browser_network_requests", "browser_network_request", "browser_find",
                                "browser_tabs"})


def guess_browser_read_step(tool: str, args: Optional[Dict[str, Any]] = None) -> bool:
    """Seeding only (gate/toolseed.py). A browser call that only goes to a page or reads it (BROWSER_READ_STEPS). A tab call only when it lists or
    picks a tab. The words of an address are never read as what the call does (toolclass.said_text)."""
    if server_of(tool) not in ("playwright", "browser-use"):
        return False
    short = short_name(tool)
    if short not in BROWSER_READ_STEPS:
        return False
    args = dict(args or {})
    if short == "browser_tabs" and str(args.get("action") or "list").lower() not in ("list", "select"):
        return False
    from . import toolclass
    return not _SIGNS.search(toolclass.said_text(args))


def registry_read_tools() -> frozenset:
    """Tools of registry scopes marked read whose tools cannot change anything, plus feed reads."""
    global _REGISTRY_READ
    if _REGISTRY_READ is None:
        out: set = set()
        try:
            from .scopes import SCOPES
            from .wording import truly_read_only
            for scope, spec in SCOPES.items():
                if truly_read_only(scope) and scope not in ("web", "image_make", "browser_read"):
                    out.update(spec.get("tools") or [])
        except Exception:
            pass
        try:
            from .feeds import READ_TOOLS
            out.update(READ_TOOLS)
        except Exception:
            pass
        _REGISTRY_READ = frozenset(out)
    return _REGISTRY_READ


def describe_kind(kind: str) -> str:
    return HELD_KINDS.get(kind, "")


# ---------------------------------------------------------------------------------------------
# an email send (the owner, 2026-12-18: "dont send without my approval ever", "like i have to hit the button",
# "and this needs to be like enforced in code")
# ---------------------------------------------------------------------------------------------
# An email send runs only after the owner pressed Send on the card that shows that exact email (gate/sendpress.py).
# Which calls are one is decided here, from the call itself:
#
# - the mail send tools the registry names (EMAIL_SEND_TOOLS), on any connection;
# - by rule, any other tool whose short name holds a send verb (SEND_VERBS) and a mail word (MAIL_WORDS), unless the
#   name says it drafts, previews or stages (NOT_SENT_WORDS) or ends in a read word ("email_send_status");
# - a mail tool (a mail word in its name) whose `action` argument is a send verb ("mail_action", action "reply");
# - the assistant's own mailbox (OWN_MAILBOX_SENDS, and send_message to an email address) when anyone it reaches is not
#   the owner himself. From any of the owner's own mailboxes there is no exception: every send is one.
# Saving a draft is never a send.

EMAIL_SEND_TOOLS = frozenset({"send_gmail_message", "reply_gmail_message", "forward_gmail_message",
                              "crm_send_email", "queue_party_email", "apollo_emailer_messages_send_now",
                              "send_email", "send_mail", "reply_email", "forward_email"})
SEND_VERBS = frozenset({"send", "reply", "forward", "resend"})
MAIL_WORDS = frozenset({"mail", "mails", "email", "emails", "gmail", "emailer", "outlook"})
NOT_SENT_WORDS = frozenset({"draft", "drafts", "preview", "stage", "staged", "template", "templates"})
OWN_MAILBOX_SENDS = frozenset({"mcp__inkbox__inkbox_send_email"})
ASSISTANT_SEND_TOOL = "mcp__host__send_message"      # the same name as gate/outcomes.py SEND_TOOL
_OWNER_TO_WORDS = frozenset({"owner", "me", "myself", "him"})


_DRAFT_WORDS = frozenset({"draft", "drafts"})
_DRAFT_SAVE_VERBS = frozenset({"draft", "create", "update", "save", "add", "write", "modify", "edit"})
_DRAFT_GONE_WORDS = frozenset({"delete", "remove", "trash", "discard", "destroy", "purge", "clear"})
DRAFT_SAVE_TOOLS = frozenset({"draft_gmail_message", "crm_create_email_draft", "crm_update_email_draft"})


def _sends(toks: List[str]) -> bool:
    """A name (or an action) whose verb sends: of mail, or of a saved draft ("send_draft", "send_gmail_draft")."""
    words = set(toks)
    if _verb(toks) not in SEND_VERBS or not words & (MAIL_WORDS | _DRAFT_WORDS):
        return False
    return not (toks[-1] in READ_VERBS and toks[-1] not in SEND_VERBS)


def _mail_tool_sends(short: str) -> bool:
    return short in EMAIL_SEND_TOOLS or _sends(tokens(short))


def email_send_tool(tool: str) -> bool:
    """Whether this tool can put an email in front of someone, by its name alone (an action tool and the assistant's
    own send tools count: what one call does is is_email_send's)."""
    tool = str(tool or "")
    if tool in OWN_MAILBOX_SENDS or tool == ASSISTANT_SEND_TOOL:
        return True
    if tool.startswith(("mcp__host__", "mcp__inkbox__")):
        return False
    short = short_name(tool)
    if _mail_tool_sends(short):
        return True
    words = set(tokens(short))
    return bool(words & MAIL_WORDS) and "action" in words


def is_email_send(tool: str, args: Optional[Dict[str, Any]] = None, *,
                  owner_only: Optional[Callable[[List[str]], bool]] = None,
                  manager: Any = None, req: Any = None) -> bool:
    """Whether this call sends an email. `owner_only(recipients)` says whether every recipient is the owner himself
    (only the assistant's own mailbox looks at it); `manager` and `req` let send_message's "to" be resolved."""
    tool = str(tool or "")
    args = dict(args or {})
    if tool in OWN_MAILBOX_SENDS:
        from .jevagent import recipients_of
        recips = recipients_of(args)
        return not (recips and owner_only is not None and owner_only(recips))
    if tool == ASSISTANT_SEND_TOOL:
        return _assistant_emails_someone(args, manager, req)
    if tool.startswith(("mcp__host__", "mcp__inkbox__")):
        return False
    short = short_name(tool)
    if _mail_tool_sends(short):
        return True
    words = set(tokens(short))
    if not words & (MAIL_WORDS | _DRAFT_WORDS) or words & (NOT_SENT_WORDS - _DRAFT_WORDS):
        return False
    action = tokens(str(args.get("action") or args.get("operation") or ""))
    return bool(action) and _verb(action) in SEND_VERBS


def is_draft_save(tool: str, args: Optional[Dict[str, Any]] = None) -> bool:
    """Whether this call only saves an email draft (creates or updates one): it sends nothing and deleting the draft
    undoes it. The draft tool of any Google connection, and by rule any mail tool whose short name or `action`
    argument is a draft save. A call that sends a draft, or deletes one, is not."""
    tool = str(tool or "")
    args = dict(args or {})
    if tool.startswith(("mcp__host__", "mcp__inkbox__")) or is_email_send(tool, args):
        return False
    short = short_name(tool)
    toks = tokens(short)
    words = set(toks)
    if words & _DRAFT_GONE_WORDS:
        return False
    if short in DRAFT_SAVE_TOOLS:
        return True
    action = tokens(str(args.get("action") or args.get("operation") or ""))
    if action:
        if not words & (MAIL_WORDS | _DRAFT_WORDS) or set(action) & (_DRAFT_GONE_WORDS | SEND_VERBS):
            return False
        return bool(set(action) & _DRAFT_WORDS) and (_verb(action) in _DRAFT_SAVE_VERBS or action == ["draft"])
    return bool(words & _DRAFT_WORDS and words & MAIL_WORDS) and _verb(toks) in _DRAFT_SAVE_VERBS


def _assistant_emails_someone(args: Dict[str, Any], manager: Any, req: Any) -> bool:
    """send_message to an email address of anyone but the owner. Resolved as the tool resolves it when the manager
    is there; else from the call alone (an email surface, or an address in "to"), any doubt a send."""
    to = " ".join(str(args.get("to") or "").split())
    surface = str(args.get("surface") or "").strip().lower()
    if manager is not None:
        try:
            from . import outcomes
            dest = outcomes.resolve(manager, req, args.get("to"), args.get("surface"))
        except Exception:  # noqa: BLE001 - it cannot go anywhere: nothing to send
            return surface == "email" or "@" in to
        if dest.get("mode") != "email":
            return False
        # An email a prepared run requests is an email send even to the owner himself: it goes out only on his press of
        # Send on its card (gate/sendpress.py), like every email that run would send.
        return not dest.get("owner") or "prepare" in ((getattr(req, "status", None) or {}) if req is not None else {})
    if to.lower() in _OWNER_TO_WORDS:
        return False
    return surface == "email" or "@" in to
