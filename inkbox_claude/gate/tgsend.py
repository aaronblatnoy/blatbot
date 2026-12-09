"""One confirmed owner-account Telegram send, using the reader's session lock."""
from __future__ import annotations

from typing import Any

from . import tgread

_SEND_SCRIPT = r'''
import sys, json, asyncio
import server

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    ent = await server._entity(c, args['chat'])
    m = await c.send_message(ent, args['text'], reply_to=args.get('reply_to'), parse_mode=None)
    print(json.dumps({'sent': True, 'message_id': m.id}))

asyncio.run(main())
'''


async def send(chat: Any, text: str, reply_to: int | None = None) -> dict:
    if chat is None or not str(chat).strip() or not isinstance(text, str) or not text.strip():
        return {'error': 'chat and text are required'}
    if reply_to is not None and (type(reply_to) is not int or reply_to <= 0):
        return {'error': 'reply_to must be a positive message id'}
    # Reusing this exact transport means reads, ledger sweeps, and sends serialize.
    transport = tgread._get_transport()
    if not isinstance(transport, tgread.SubprocessTransport):
        return {'error': 'the Telegram sender is unavailable'}
    try:
        return await transport._run(_SEND_SCRIPT, {'chat': chat, 'text': text, 'reply_to': reply_to})
    except tgread.ReaderError:
        # A send timeout can mean delivered-but-unacknowledged; never retry it here.
        return {'error': 'Telegram send could not be confirmed; check the chat before retrying'}
