"""Corgi Gmail signature transform; signature content stays outside the repository."""
from __future__ import annotations

import html
import os
import re
from pathlib import Path
from typing import Any

TOOLS = frozenset({'mcp__corgi-google__send_gmail_message',
                   'mcp__corgi-google__draft_gmail_message'})


def apply(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    if tool not in TOOLS or args.get('forward_message_id') or 'gmail_signature' in (args.get('body') or ''):
        return args
    path = os.getenv('CORGI_SIGNATURE_HTML')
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
