"""Work mail signature transform; signature content stays outside the repository.

Which mail tools get the signature (the owner's work account) and any older variable naming the
signature file are the instance's own (private/signature.yaml: tools, env_names). MAIL_SIGNATURE_HTML
names the file on any instance."""
from __future__ import annotations

import html
import os
import re
from pathlib import Path
from typing import Any

from inkbox_claude.instance import private as _private

TOOLS = frozenset(str(t) for t in (_private('signature', 'tools', []) or []))
_ENV_NAMES = ('MAIL_SIGNATURE_HTML',) + tuple(str(n) for n in (_private('signature', 'env_names', []) or []))


def apply(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    # Every mail call performed or allowed passes here: its reply headers as Gmail needs them.
    from . import mailheaders
    args = mailheaders.clean(tool, args)
    if tool not in TOOLS or args.get('forward_message_id') or 'gmail_signature' in (args.get('body') or ''):
        return args
    path = next((os.getenv(n) for n in _ENV_NAMES if os.getenv(n)), None)
    if not path:
        return args
    try:
        signature = Path(path).read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError):
        return args
    if not signature or signature in (args.get('body') or ''):
        return args
    body = args.get('body') or ''
    if args.get('body_format') != 'html':
        body = '<div dir="ltr">' + ''.join(
            f'<div>{html.escape(line, quote=False) or "<br>"}</div>'
            for line in body.rstrip().split('\n')) + '</div>'
    body = re.sub(r'(?is)<[^>]*>\s*-*\s*CONFIDENTIALITY NOTICE.*?</[^>]+>', '', body)
    return {**args, 'body': body + '<div><br></div>' + signature,
            'body_format': 'html', 'include_signature': False}


def hook_result(result: dict, tool: str, args: dict) -> dict:
    """Add updatedInput only to an allowed PreToolUse result, after hold decisions."""
    output = result.get('hookSpecificOutput') or {}
    if output.get('permissionDecision') == 'allow':
        updated = apply(tool, args)
        if updated != args:
            return {**result, 'hookSpecificOutput': {**output, 'updatedInput': updated}}
    return result
