"""No credential goes out in a message to anyone else.

One check, on the outgoing path: a message to another person or a group that carries a stored secret
value (a connection's key, a sign-in token, a secret in this process's own settings) or a string shaped
like a credential (logredact's well-known key prefixes) is never sent. It is held for the owner with the
value masked on the card, and if he says yes the masked words are what go out.

Where it is applied:

- manager._send, the one place every gateway send passes (a run's send_message, a plain reply into a
  group, a held message after his yes, a send under an Always-allow rule): the message is held with
  the value masked, or, when no request is behind it, not sent and shown to him masked.
- permhook.decide, for a tool call that reaches someone else (mail, a chat post, a text as the owner):
  held for his yes whatever else would have let it run, and refused outright where nothing can be held
  (prepared work, feeds). manager.ask_confirmation shows the call masked and no Always-allow rule
  covers it; executor's hook masks it in the call that runs after his yes (updatedInput).
- Build proof to the owner himself (send_proof) is exempt only when it carries no secret.
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable, Iterable, List, Optional

from .. import logredact

MASK = "•" * 8          # cleantext.MASK: the one fixed mask the owner sees, whatever it hides

# Settings whose values are secrets by their name. Only values that look like one are taken (long, no
# spaces, letters and digits, not an address), so a setting such as a model name is never matched.
_SECRET_NAME = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|_KEY$|PRIVATE|CREDENTIAL|AUTH|COOKIE)", re.I)
_registered = False


def _secret_looking(value: str) -> bool:
    v = str(value or "")
    return (len(v) >= 16 and not re.search(r"\s", v) and not v.lower().startswith(("http://", "https://", "/"))
            and bool(re.search(r"[A-Za-z]", v)) and bool(re.search(r"\d", v)))


def register_settings() -> None:
    """The secrets this process was started with count as stored secrets (and are masked in logs)."""
    global _registered
    if _registered:
        return
    _registered = True
    for name, value in os.environ.items():
        if _SECRET_NAME.search(name) and _secret_looking(value):
            logredact.add_secret(value)


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def found(value: Any) -> bool:
    """Whether a message's text, or any text in a call's arguments, carries a secret."""
    register_settings()
    return any(logredact.has_credential(s) for s in _strings(value))


def mask(value: Any) -> Any:
    """The same text or arguments with every secret replaced by the mask."""
    register_settings()
    if isinstance(value, str):
        return logredact.mask_credentials(value).replace(logredact.CREDENTIAL_REDACTED, MASK)
    if isinstance(value, dict):
        return {k: mask(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v) for v in value]
    if isinstance(value, tuple):
        return tuple(mask(v) for v in value)
    return value


def reaches_others(tool: str, args: Any, owner_only: Optional[Callable[[List[str]], bool]] = None) -> bool:
    """A call that puts words in front of someone other than the owner (proof is never one)."""
    from .jevagent import is_outbound_message, recipients_of
    args = args if isinstance(args, dict) else {}
    if not is_outbound_message(tool, args):
        return False
    recips = recipients_of(args)
    return not (recips and owner_only is not None and owner_only(recips))


def hold_reason(owner: str) -> str:
    return (f"Ask {owner} first: the message carries a key, token or password. He sees it with the value "
            "hidden, and only the hidden version can go out.")


REFUSED = ("Not sent: the message carries a key, token or password, which never goes to anyone. Send it again "
           "without the value, or finish with what you have.")
PROOF_REFUSED = ("Not sent: the proof carries a key, token or password. Send it again without the value (take "
                 "it out of the caption and the address).")


def hook_result(result: dict, tool: str, args: Any, owner_only: Optional[Callable[[List[str]], bool]] = None) -> dict:
    """The executor's allowed call, as it runs: a call that reaches someone else carries no secret (its
    updatedInput is masked; any other change to the input is kept)."""
    output = result.get("hookSpecificOutput") or {}
    if output.get("permissionDecision") != "allow":
        return result
    current = output.get("updatedInput") or args
    if not isinstance(current, dict) or not reaches_others(tool, current, owner_only) or not found(current):
        return result
    return {**result, "hookSpecificOutput": {**output, "updatedInput": mask(current)}}
