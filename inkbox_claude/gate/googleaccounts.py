"""Each Google Workspace connection works for exactly one account, and that account comes from settings.

A Google Workspace connection is signed in to one Google account; every one of its tools takes the
address of that account as user_google_email. When a run guessed the address (the address of the
sign-in its own command line runs under is shown to it as "the user's email"), the connection
answered that Google authentication was needed and the run asked the owner to sign in, then to
forward or paste the message. The connection was signed in all along.

Rules, all in code:

* accounts(): every listed connection and its one account. The two the run prompts always named
  (the organization's and the owner's own, executor.yaml org_mail_server / owner_mail_server, with
  GATE_ORG_GOOGLE_ACCOUNT / GATE_OWNER_GOOGLE_ACCOUNT) are listed as before; any other comes from
  the private folder:

    googleaccounts.yaml
      connections:              any number, each {server, account_env | account [, account_default]}
        - {server: work-google, account_env: GATE_WORK_GOOGLE_ACCOUNT}

  server    the connection's name in the registry;
  account   the address, or account_env, the environment variable holding it (account_default when
            that is unset). An entry with no address is left out.

* instructions(): the run's instructions name the account of every listed connection, and say that
  the address of the assistant's own sign-in is never a mailbox.
* pin(): any call to a tool of a listed connection goes out with user_google_email set to that
  connection's account, whatever was passed (or when nothing was). One log line per correction,
  never an address. The permission hook applies it on the Claude engine (gate/executor.py), and the
  shared tool box (gate/jevagent.ToolBox.call) on every other engine, on feeds, prepared and
  confirmed calls.
* A result saying Google authentication is needed, from a listed connection that holds a credential
  for its account, is retried once with that account. If it still fails, the result is replaced by
  one line naming the real fault (fault_text), the fault is recorded on the request for the console
  (status "google_faults" and a task note), and from then on the run may not ask the owner to sign
  in, reconnect, forward or paste (ask_refusal): the existing sign-in refusal
  (ownernamed.signin_refusal) still applies to every other ask. A connection with no credential for
  its account is left as it is: that one really is not signed in.
"""
from __future__ import annotations

import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, private

logger = logging.getLogger(__name__)

ARG = "user_google_email"
CONNECTIONS: List[Any] = list(private("googleaccounts", "connections", []) or [])
# The two connections the run prompts always named, by role (gate/executor.py).
ORG_SERVER = str(private("executor", "org_mail_server", "org-google"))
OWNER_SERVER = str(private("executor", "owner_mail_server", "owner-google"))
# workspace-mcp keeps one <address>.json per signed-in account in this folder.
CREDENTIALS_ENV = "WORKSPACE_MCP_CREDENTIALS_DIR"
DEFAULT_CREDENTIALS_DIR = "~/.google_workspace_mcp/credentials"
STATUS_KEY = "google_faults"

_AUTH_NEEDED = re.compile(r"(?:ACTION\s+REQUIRED:?\s*)?Google\s+Authentication\s+(?:is\s+)?(?:Needed|Required)"
                          r"|\bstart_google_auth\b", re.I)


def _resolve(raw: Any) -> Tuple[str, str]:
    if not isinstance(raw, dict):
        return "", ""
    server = str(raw.get("server") or "").strip()
    env = str(raw.get("account_env") or "").strip()
    account = (str(raw.get("account") or "").strip() or ((os.getenv(env) or "").strip() if env else "")
               or str(raw.get("account_default") or "").strip())
    return server, account


def accounts() -> Dict[str, str]:
    """{connection: its one account}, in the order the instructions name them: the organization's and
    the owner's own first (as before), then the private folder's list. A connection listed twice keeps
    its first account."""
    from .scopes import ORG_ACCOUNT, OWNER_ACCOUNT
    out: Dict[str, str] = {}
    for server, account in [(ORG_SERVER, ORG_ACCOUNT), (OWNER_SERVER, OWNER_ACCOUNT)] + [_resolve(r) for r in CONNECTIONS]:
        if server and account and server not in out:
            out[server] = account
    return out


def server_of(tool: str) -> str:
    m = re.match(r"^mcp__(.+?)__(.+)$", str(tool or ""))
    return m.group(1) if m else ""


def account_for(tool_or_server: str) -> str:
    """The account of the listed connection a tool (mcp__<server>__<tool>) or server belongs to, else ""."""
    name = str(tool_or_server or "")
    return accounts().get(server_of(name) or name, "")


def listed(tool: str) -> bool:
    return bool(server_of(tool)) and server_of(tool) in accounts()


def pin(tool: str, args: Any) -> Any:
    """The call's arguments with user_google_email set to its connection's account. Anything but a tool
    of a listed connection is returned untouched (the same object)."""
    account = account_for(tool) if server_of(tool) else ""
    if not account or not isinstance(args, dict):
        return args
    passed = args.get(ARG)
    if isinstance(passed, str) and passed.strip().lower() == account.lower():
        return args
    logger.info("[googleaccounts] %s: %s %s; set to the connection's own account", tool, ARG,
                "was missing" if not passed else "named another address")
    return {**args, ARG: account}


def hook_result(result: Dict[str, Any], tool: str, args: Any) -> Dict[str, Any]:
    """An allowed PreToolUse result with the account set: updatedInput carries it (on top of any other
    change already made to the input). A refusal or a hold is returned as it is."""
    output = result.get("hookSpecificOutput") or {}
    if output.get("permissionDecision") != "allow" or not isinstance(args, dict):
        return result
    current = output.get("updatedInput") or args
    pinned = pin(tool, current)
    if pinned is current:
        return result
    return {**result, "hookSpecificOutput": {**output, "updatedInput": pinned}}


def matcher() -> str:
    """A hook matcher (a regular expression on the tool name) for every listed connection's tools."""
    names = sorted(accounts())
    return "^mcp__(?:" + "|".join(re.escape(n) for n in names) + ")__.*" if names else ""


def instructions() -> str:
    """The run's account lines: one per listed connection, then the rule about the assistant's own sign-in."""
    lines = []
    for server, account in accounts().items():
        own = f" ({_OWNER_FIRST}'s own calendar and mail)" if server == OWNER_SERVER else ""
        lines.append(f"- every mcp__{server}__ tool takes {ARG}={account}{own}")
    if not lines:
        return ""
    return ("Accounts (each Google connection is signed in to exactly one account; the gateway sets it on every "
            "call whatever you pass):\n" + "\n".join(lines) + "\nNever any other address. The address this "
            "assistant itself is signed in under (what your own tools may call \"the user's email\") is never a "
            "mailbox: never pass it to any tool.")


# ------------------------------------------------------------------------------------------------
# An authentication-needed answer from a connection that is signed in
# ------------------------------------------------------------------------------------------------

def auth_needed(text: Any) -> bool:
    return bool(_AUTH_NEEDED.search(str(text or "")[:1500]))


def _server_cfg(server: str) -> Dict[str, Any]:
    try:
        from .executor import _USER_MCP_SERVERS
        cfg = _USER_MCP_SERVERS.get(server)
        if isinstance(cfg, dict):
            return cfg
    except Exception:  # noqa: BLE001
        pass
    try:
        from .jevagent import mcp_config_from_claude_json
        cfg = mcp_config_from_claude_json().get(server)
        return cfg if isinstance(cfg, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def has_credential(server: str, account: str = "", cfg: Optional[Dict[str, Any]] = None) -> bool:
    """True when the connection keeps a credential for its own account (its credentials folder has
    <account>.json). Only the file's presence is looked at, never its contents."""
    account = account or accounts().get(server, "")
    if not account:
        return False
    env = dict((cfg if cfg is not None else _server_cfg(server)).get("env") or {})
    folder = os.path.expanduser(os.path.expandvars(str(env.get(CREDENTIALS_ENV) or DEFAULT_CREDENTIALS_DIR)))
    return os.path.isfile(os.path.join(folder, f"{account}.json"))


def should_retry(tool: str, text: Any) -> bool:
    """An authentication-needed answer from a listed connection that holds a credential for its account."""
    server = server_of(tool)
    return bool(server) and listed(tool) and auth_needed(text) and has_credential(server)


def fault_line(tool: str) -> str:
    return (f"The {server_of(tool)} connection could not use its own saved Google sign-in: Google answered "
            "\"authentication needed\" twice for the one account it is signed in to.")


def fault_text(tool: str) -> str:
    """What a run sees in place of the second authentication-needed answer."""
    return (fault_line(tool) + " This is a fault in the connection on the server, not something "
            f"{_OWNER_FIRST} does: never ask him to sign in, reconnect, forward or paste anything. Carry on with "
            "what the other tools give and name this fault in one line in your result.")


_FAULTS: Dict[Any, List[str]] = {}


def record_fault(req: Any, tool: str, manager: Any = None) -> None:
    """The fault, kept on the request (status google_faults, read by the console) and as a task note."""
    server = server_of(tool)
    rid = getattr(req, "id", None)
    logger.warning("[googleaccounts] #%s %s: authentication needed again after the retry with its own account",
                   rid, server)
    if rid is None:
        return
    seen = _FAULTS.setdefault(rid, [])
    if server not in seen:
        seen.append(server)
    store = getattr(manager, "store", None)
    if store is None:
        return
    try:
        fresh = store.get_request(rid)
        faults = list(((getattr(fresh, "status", None) or {}).get(STATUS_KEY)) or [])
        if not any(f.get("server") == server for f in faults if isinstance(f, dict)):
            faults.append({"server": server, "fault": fault_line(tool), "at": time.time()})
            store.put_status(rid, STATUS_KEY, faults)
        manager.task_note(fresh or req, "note", fault_line(tool))
    except Exception as exc:  # noqa: BLE001 - recording never stops the run
        logger.warning("[googleaccounts] #%s fault not recorded: %s", rid, type(exc).__name__)


def faults(req: Any) -> List[str]:
    """The connections that failed this way on this request."""
    rid = getattr(req, "id", None)
    stored = [str(f.get("server") or "") for f in ((getattr(req, "status", None) or {}).get(STATUS_KEY) or [])
              if isinstance(f, dict)]
    return list(dict.fromkeys(list(_FAULTS.get(rid, [])) + [s for s in stored if s]))


def ask_refusal(req: Any, text: Any) -> str:
    """What a run is told when, after such a fault, its question or message asks the owner to sign in,
    reconnect, forward or paste; "" otherwise."""
    failed = faults(req)
    if not failed:
        return ""
    from .ownernamed import _ASK_HIM_TO_READ, _SIGN_IN
    words = " ".join(str(text or "").split())
    if not (_SIGN_IN.search(words) or _ASK_HIM_TO_READ.search(words) or re.search(r"\bpaste\b", words, re.I)):
        return ""
    return ("Not asked. " + " ".join(fault_line(f"mcp__{s}__x") for s in failed) + " Never ask "
            f"{_OWNER_FIRST} to sign in, reconnect, forward or paste: say that fault in one line in your result "
            "and give what you have.")


async def retry(tool: str, args: Dict[str, Any]) -> Tuple[bool, str]:
    """The same call once more, with the connection's own account, through the gateway's shared tool box.
    (ok, text): ok is False when it failed again (or could not be made)."""
    from . import jevagent
    from .executor import _USER_MCP_SERVERS
    try:
        async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
            text = str(await box.call(tool, pin(tool, dict(args or {})), google_retry=False))
    except Exception as exc:  # noqa: BLE001
        text = str(exc)
        return (False, text)
    return (not auth_needed(text), text)


def like(response: Any, text: str) -> Any:
    """Text in the shape Claude Code gave the tool's answer (a list of content blocks, a dict with them,
    or plain text), for updatedMCPToolOutput."""
    block = [{"type": "text", "text": text}]
    if isinstance(response, list):
        return block
    if isinstance(response, dict):
        return {**response, "content": block, **({"isError": False} if "isError" in response else {})}
    return text


def response_text(response: Any) -> str:
    if isinstance(response, str):
        return response
    blocks = response.get("content") if isinstance(response, dict) else response
    if isinstance(blocks, list):
        return "\n".join(str(b.get("text") or "") if isinstance(b, dict) else str(b) for b in blocks)
    return str(response or "")


async def post_tool(input_data: Dict[str, Any], req: Any = None, manager: Any = None) -> Dict[str, Any]:
    """The PostToolUse hook's answer for one call: {} unless an authentication-needed answer came from a
    listed connection that holds a credential. Then the call is retried once; the retried answer, or the
    fault line, replaces what the run sees."""
    tool = str(input_data.get("tool_name") or "")
    response = input_data.get("tool_response")
    if not should_retry(tool, response_text(response)):
        return {}
    ok, text = await retry(tool, input_data.get("tool_input") or {})
    if not ok:
        record_fault(req, tool, manager)
        text = fault_text(tool)
    else:
        logger.info("[googleaccounts] #%s %s answered on the retry with its own account",
                    getattr(req, "id", None), tool)
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedMCPToolOutput": like(response, text)}}
