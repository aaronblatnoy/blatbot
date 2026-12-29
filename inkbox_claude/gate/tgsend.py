"""One confirmed owner-account Telegram send, using the reader's session lock: his words, and any files they carry.

The owner, 2026-12-29, after a colleague asked him on Telegram for a list and the assistant drafted an email with the
file: "if someone hits me up on telegram, send them the thing on telegram", "blatbot should be able to send things from
me on telegram on my behalf", "not just from blatbot", "from me". A send from his account is a step inside a run, held
for his yes like an email from his mailbox; the assistant's own messages only tell him what was done."""
from __future__ import annotations

from pathlib import Path
from typing import Any, List

from . import tgread

FILES_MAX = 10              # what one Telegram album holds
FILE_TIMEOUT_S = 180.0      # an upload takes longer than words

_SEND_SCRIPT = r'''
import sys, json, asyncio
import server

CAPTION_MAX = 1024

async def main():
    args = json.loads(sys.argv[1])
    c = await server.client()
    ent = await server._entity(c, args['chat'])
    text = args.get('text') or ''
    files = args.get('files') or []
    reply_to = args.get('reply_to')
    what = files if len(files) > 1 else (files[0] if files else None)
    if files and len(text) <= CAPTION_MAX:
        # One call: the files together, his words as their caption.
        sent = await c.send_file(ent, what, caption=text or None, force_document=True, reply_to=reply_to, parse_mode=None)
        ids = [m.id for m in (sent if isinstance(sent, list) else [sent])]
        print(json.dumps({'sent': True, 'message_id': ids[0], 'message_ids': ids, 'files': len(files)}))
        return
    m = await c.send_message(ent, text, reply_to=reply_to, parse_mode=None)
    ids = [m.id]
    if files:
        try:
            sent = await c.send_file(ent, what, force_document=True)
            ids += [x.id for x in (sent if isinstance(sent, list) else [sent])]
        except Exception as exc:
            print(json.dumps({'sent': True, 'message_id': ids[0], 'message_ids': ids, 'files': 0,
                              'files_failed': type(exc).__name__}))
            return
    print(json.dumps({'sent': True, 'message_id': ids[0], 'message_ids': ids, 'files': len(files)}))

asyncio.run(main())
'''


def _worker_output(path: Path) -> bool:
    """A file a worker of the assistant's made: under its work folder, in that work's own out folder."""
    try:
        from . import workers
        parts = path.relative_to(workers._root()).parts
    except Exception:  # noqa: BLE001 - not under the work folder, or it cannot be read
        return False
    return len(parts) >= 3 and parts[1] == "out"


def allowed_files(entries: Any) -> List[str]:
    """The files a send from his account may carry, as real paths: ones the assistant itself holds (what it made, sent
    or was sent: replyfiles.stored_roots), a worker's own output, or ones fetched from his Mac for this work
    (workround.allowed_files). Any other path on this machine is refused by name (ValueError): a run is never a way to
    send a file it was not given."""
    from . import replyfiles, workround
    if entries in (None, "", []):
        return []
    if not isinstance(entries, list):
        raise ValueError("files must be a list of paths.")
    if len(entries) > FILES_MAX:
        raise ValueError(f"At most {FILES_MAX} files go in one message.")
    out: List[str] = []
    for entry in entries:
        raw = str((entry.get("path") if isinstance(entry, dict) else entry) or "").strip()
        if not raw:
            raise ValueError("A file was given with no path.")
        try:
            real = Path(raw).expanduser().resolve()
        except (OSError, ValueError):
            raise ValueError(f"{raw} is not a path that can be read.") from None
        if real.is_file() and (replyfiles.is_stored(real) or _worker_output(real)):
            out.append(str(real))
            continue
        try:
            out += workround.allowed_files([str(real)])
        except ValueError:
            raise ValueError(f"{raw} is not a file the assistant holds, a worker made or his Mac sent for this work; "
                             "attach only the path such a file was given with.") from None
    return out


async def send(chat: Any, text: Any, reply_to: int | None = None, files: Any = None) -> dict:
    try:
        paths = allowed_files(files)
    except ValueError as exc:
        return {'error': str(exc)}
    text = text if isinstance(text, str) else ''
    if chat is None or not str(chat).strip() or not (text.strip() or paths):
        return {'error': 'chat and text are required' if not paths else 'chat is required'}
    if reply_to is not None and (type(reply_to) is not int or reply_to <= 0):
        return {'error': 'reply_to must be a positive message id'}
    # Reusing this exact transport means reads, ledger sweeps, and sends serialize.
    transport = tgread._get_transport()
    if not isinstance(transport, tgread.SubprocessTransport):
        return {'error': 'the Telegram sender is unavailable'}
    args = {'chat': chat, 'text': text, 'reply_to': reply_to}
    try:
        if paths:
            result = await transport._run(_SEND_SCRIPT, {**args, 'files': paths}, timeout=FILE_TIMEOUT_S)
        else:
            result = await transport._run(_SEND_SCRIPT, args)
    except tgread.ReaderError:
        # A send timeout can mean delivered-but-unacknowledged; never retry it here.
        return {'error': 'Telegram send could not be confirmed; check the chat before retrying'}
    if isinstance(result, dict) and result.get('files_failed'):
        return {'error': 'his words were sent but the file was not (' + str(result['files_failed']) + '); do not send '
                         'the words again, only the file'}
    return result
