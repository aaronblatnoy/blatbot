"""Mail episodes, with durable paginated backfill and graph acknowledgements.

Off unless MAIL_LEDGER=1; never runs against the team brain. Mail content is read
only through search and batch-content tools, never attachments or mailbox writes.

Each episode carries an access label (gate/brainaccess.py). A team mailbox is the team's: the owner and
the people holding the team's role (`memory:team:<team>`) read it, nobody else. Any other mailbox is owner
only. With none set, every mailbox is owner only.

Which mailboxes feed the ledger, and whose each one is, come from the private folder (mailledger.yaml):

  mailboxes:                    any number, each {server, account | account_env [, account_default], team, ledger}
    - {server: work-google, account_env: GATE_WORK_GOOGLE_ACCOUNT, team: work}
    - {server: club-drive, account_env: GATE_CLUB_GOOGLE_ACCOUNT, team: club exec, ledger: off}

  server    the connection that reads the mailbox (its search and batch-content tools only);
  account   the mailbox's address, or account_env, the environment variable holding it (account_default
            when that is unset);
  team      the team whose mailbox it is: a role's name, spaces allowed ("club exec"), whose role carries
            memory:team:<team>; empty for a mailbox that is the owner's alone;
  ledger    on (default) or off. Off: its episodes are still labelled by team should any be written, but
            the sweep does not read it.

The single-mailbox keys from before (team, server, server_prefix, account_env, account_default) still work
and describe one more mailbox. MAIL_LEDGER_ACCOUNTS (server=account pairs), when set, still names exactly
which mailboxes are read; labels come from the list above either way.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import accountledger
from .config import env_flag, state_dir
from .gate import feeds, graphmem, mailpeople
from .instance import private

logger = logging.getLogger(__name__)
# The owner's team mailbox: its team name, the connection that reads it, the connection-name prefix
# that marks a team mailbox, and where its address comes from (an environment variable, else a default).
TEAM = str(private("mailledger", "team", "") or "")
SERVER = str(private("mailledger", "server", "") or "")
SERVER_PREFIX = str(private("mailledger", "server_prefix", "") or "")


MAILBOXES = list(private("mailledger", "mailboxes", []) or [])


def team_account() -> str:
    env = str(private("mailledger", "account_env", "") or "")
    return (os.getenv(env) if env else "") or str(private("mailledger", "account_default", "") or "")


def team_name(value: Any) -> str:
    """A team's name as the access rules compare it: lower case, single spaces ("Club  Exec" -> "club exec")."""
    return ' '.join(str(value or '').lower().split())


def _on(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value if value is not None else 'on').strip().lower() not in ('off', 'false', 'no', '0', '')


def mailboxes() -> list[dict]:
    """Every ledger mailbox the private folder names: {"server", "account", "team", "ledger"}. The list's
    entries first, then the single mailbox of the older keys when it is not already listed. An entry
    with no connection or no address is left out (it can neither be read nor matched)."""
    out: list[dict] = []
    for raw in MAILBOXES:
        if not isinstance(raw, dict):
            continue
        server = str(raw.get('server') or '').strip()
        env = str(raw.get('account_env') or '').strip()
        account = str(raw.get('account') or '').strip() or (os.getenv(env) if env else '') \
            or str(raw.get('account_default') or '').strip()
        if not server or not account.strip():
            continue
        out.append({'server': server, 'account': account.strip(), 'team': team_name(raw.get('team')),
                    'ledger': _on(raw.get('ledger'))})
    if SERVER:
        account = team_account().strip()
        if account and not any(m['server'] == SERVER or m['account'].lower() == account.lower() for m in out):
            out.append({'server': SERVER, 'account': account, 'team': team_name(TEAM), 'ledger': True})
    return out


EVERY = 300
MAX_EPISODES = 40
QUERY = '-in:spam -in:trash -in:drafts -category:promotions -category:social'


def enabled() -> bool:
    return env_flag('MAIL_LEDGER') and graphmem.backend() != graphmem.TEAM_BRAIN and graphmem.enabled()


def accounts() -> list[tuple[str, str]]:
    raw = os.getenv('MAIL_LEDGER_ACCOUNTS')
    if raw is None:
        return list(dict.fromkeys((m['server'], m['account']) for m in mailboxes() if m['ledger']))
    out = []
    for pair in raw.split(','):
        server, sep, account = pair.strip().partition('=')
        if not sep or not re.fullmatch(r'[a-zA-Z0-9_-]+', server) or not account.strip():
            raise ValueError('MAIL_LEDGER_ACCOUNTS requires server=account pairs')
        if accountledger.excluded(pair):
            continue
        out.append((server, account.strip()))
    return list(dict.fromkeys(out))


def team_for(server: str, account: str) -> str:
    """The team whose mailbox this is, or "" (owner only): the listed mailbox with this address, else the
    one read through this connection; then the older keys (the team mailbox's address, or a connection
    whose name starts with the team's prefix)."""
    acct = str(account or '').strip().lower()
    srv = str(server or '').strip()
    boxes = mailboxes()
    for m in boxes:
        if acct and m['account'].lower() == acct:
            return m['team']
    for m in boxes:
        if srv and m['server'] == srv:
            return m['team']
    if not TEAM:
        return ''
    own = team_account().strip().lower()
    if (own and acct == own) or (SERVER_PREFIX and srv.lower().startswith(SERVER_PREFIX)):
        return team_name(TEAM)
    return ''


def state_path() -> Path:
    return state_dir() / 'mail-ledger.json'


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding='utf-8'))
        if isinstance(data, dict) and isinstance(data.get('accounts'), dict):
            return data
    except (OSError, ValueError):
        pass
    return {'accounts': {}}


def save_state(state: dict) -> None:
    accountledger.save_state(state, state_path())


def account_key(server: str, account: str) -> str:
    return hashlib.sha256(f'{server}={account.lower()}'.encode()).hexdigest()[:16]


def search_page(text: str) -> tuple[list[str], str | None]:
    if text.lstrip().startswith(('{', '[')):
        data = json.loads(text)
        messages = feeds.rows(text, 'messages')
        token = (data.get('nextPageToken') or data.get('next_page_token')) if isinstance(data, dict) else None
        ids = [str(m.get('id') or m.get('message_id') or '') for m in messages]
        if any(not mid for mid in ids):
            raise ValueError('mail search has no identifier')
        return list(dict.fromkeys(ids)), token
    if re.search(r'(?:No messages found|Found 0 messages)', text, re.I):
        return [], None
    ids = re.findall(r'(?m)^\s*(?:\d+\.\s*)?Message ID:\s*(\S+)', text)
    if not ids:
        raise ValueError('unrecognized mail search')
    token = re.search(r"page_token=['\"]([^'\"]+)['\"]", text)
    if 'PAGINATION:' in text and token is None:
        raise ValueError('unrecognized mail pagination')
    return list(dict.fromkeys(ids)), token.group(1) if token else None


def content_rows(text: str) -> list[dict]:
    if text.lstrip().startswith(('{', '[')):
        return feeds.rows(text, 'messages')
    # The installed workspace provider renders headers, body, and attachment names.
    out = []
    text = re.sub(r'^Retrieved \d+ messages:\s*', '', text)
    for block in re.split(r'(?m)(?:\A|^---\n\n)Message ID:\s*', text)[1:]:
        mid, _, rest = block.partition('\n')
        headers, marker, body = rest.partition('--- BODY ---\n')
        if not marker:
            raise ValueError('mail content missing body')
        body, _, attachments = body.partition('\n--- ATTACHMENTS ---\n')
        # The renderer separates messages with a standalone --- line.
        body = re.sub(r'\n---\s*$', '', body).rstrip()
        row = {'id': mid.strip(), 'body': body, 'attachments': re.findall(
            r'(?m)^\d+\. (.*) \([^\n]*\)(?: \[in attached message\])?$', attachments)}
        for field in ('date', 'from', 'to', 'cc', 'bcc', 'subject'):
            match = re.search(rf'(?im)^{field}:[ \t]*([^\n]*)', headers)
            row[field] = match.group(1) if match else ''
        out.append(row)
    if not out:
        raise ValueError('unrecognized mail content')
    return out


def participants(msg: dict) -> list[str]:
    """The addresses on one message's From, To, Cc and Bcc, lower case (gate/mailpeople.py keeps them beside the
    episode; Bcc is never written into the episode itself, so nobody on it is shown to the others)."""
    from .gate import mailpeople
    return mailpeople.addresses(*(msg.get(f) or '' for f in ('from', 'to', 'cc', 'bcc')))


def episode(server: str, account: str, msg: dict) -> dict | None:
    fields = {f: str(msg.get(f) or '') for f in ('date', 'from', 'to', 'cc', 'subject', 'body')}
    attachments = [str(a.get('filename') or a.get('name') or '') if isinstance(a, dict) else str(a)
                   for a in msg.get('attachments') or []]
    if accountledger.excluded('\n'.join([*fields.values(), *attachments])):
        return None
    # The batch tool is asked for plain text, including HTML-to-text fallback.
    body = fields.pop('body')[:6000]
    stamp = fields['date']
    try:
        at = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    except ValueError:
        try:
            at = parsedate_to_datetime(stamp)
        except (ValueError, TypeError, IndexError):
            # The provider renders some messages with "(unknown date)". One such message
            # used to stop every sweep for the whole account; file it under the read time.
            at = datetime.now(timezone.utc)
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    mid = str(msg.get('id') or msg.get('message_id') or '')
    if not mid:
        raise ValueError('mail content missing identifier')
    team = team_for(server, account)
    content = '\n'.join(f'{k.title()}: {v}' for k, v in fields.items())
    content += '\nAttachments: ' + ', '.join(attachments) + '\n\n' + body
    # The graph learns from the whole mail; the episode keeps a pointer to it in the mailbox (gate/mempointer.py).
    pointer = graphmem.mempointer.build(
        'mail', connection=server, account=account_key(server, account), ids={'message': mid},
        link=mail_link(account, mid), at=at, who=[fields['from']] if fields['from'] else [], title=fields['subject'],
        gist=graphmem.mempointer.gist_of(body, title=fields['subject']))
    return {'group_id': graphmem.SHARED_GROUP, 'messages': [graphmem.mempointer.attach({
        'name': f'gmail-{account_key(server, account)}-{mid}', 'content': content,
        'timestamp': at.astimezone(timezone.utc).isoformat(), 'role_type': 'user',
        'role': 'Owner mail', 'source_description': 'Owner mail account; ' + graphmem.brainaccess.label_text(
            f'team:{team}' if team else 'owner'),
    }, 'gmail', pointer)]}


def promise_episode(server: str, account: str, message_id: str, tag: str, text: str, *, at: float, to: str = '',
                    subject: str = '') -> dict | None:
    """One line about an email of the owner's (gate/promises.py: a promise made in it, or kept) as an episode of that
    mailbox: the same name prefix, access label and pointer to the message as the email's own, with a tag of its own.
    None when it is one the ledgers leave out."""
    ep = episode(server, account, {'id': message_id, 'date': datetime.fromtimestamp(at, timezone.utc).isoformat(),
                                   'from': account, 'to': to, 'subject': subject, 'body': text})
    if ep is not None:
        ep['messages'][0]['name'] += f'-promise-{tag}'
    return ep


# The mailbox's own web view of one message: the connection's tools are a Google mailbox's, so its messages open there.
MAIL_LINK = str(private('mailledger', 'link', 'https://mail.google.com/mail/u/{account}/#all/{message}') or '')


def mail_link(account: str, message_id: str) -> str:
    if not MAIL_LINK or not re.fullmatch(r'[0-9A-Za-z_-]{1,200}', str(message_id or '')):
        return ''
    try:
        return MAIL_LINK.format(account=str(account or '').strip(), message=message_id)
    except (KeyError, IndexError, ValueError):
        return ''


# --- who the owner corresponds with --------------------------------------------------------
# Each mail read keeps who it was from and to (address and the display name the mail gave), so
# gate/personkeys.py can put an address on the right person. Nothing else of the mail is kept here.
CORRESPONDENTS_MAX = 3000
CORR_BACKFILL_BUDGET = 200       # message headers read per sweep until the backfill window is done


def note_correspondents(state: dict, msg: dict, *, own: str = '', at: float | None = None) -> int:
    """Keep the from/to/cc addresses of one message in state['correspondents']. A mail that may
    concern patient data, an automated sender and the mailbox's own address are left out."""
    from .gate.peopleindex import is_automated_email
    heads = {f: str(msg.get(f) or '') for f in ('from', 'to', 'cc')}
    if accountledger.excluded('\n'.join([*heads.values(), str(msg.get('subject') or '')])):
        return 0
    book = state.setdefault('correspondents', {})
    now = time.time() if at is None else at
    added = 0
    for name, addr in getaddresses(list(heads.values())):
        addr = addr.strip().lower()
        if '@' not in addr or addr == own.strip().lower() or is_automated_email(addr):
            continue
        name = ' '.join(name.replace('"', '').split())
        if '@' in name:
            name = ''
        ent = book.get(addr)
        if ent is None:
            book[addr] = ent = {'name': '', 'n': 0, 'last': 0}
            added += 1
        ent['n'] = int(ent.get('n') or 0) + 1
        ent['last'] = max(float(ent.get('last') or 0), now)
        if name and len(name) > len(ent.get('name') or ''):
            ent['name'] = name
    if len(book) > CORRESPONDENTS_MAX:
        for addr in sorted(book, key=lambda a: (book[a].get('n') or 0, book[a].get('last') or 0))[:len(book) - CORRESPONDENTS_MAX]:
            del book[addr]
    return added


def correspondents(state: dict | None = None) -> list[dict]:
    """[{address, name, n, last}] the mail ledger has seen, most frequent first."""
    book = (state if state is not None else load_state()).get('correspondents') or {}
    rows = [{'address': a, 'name': str(v.get('name') or ''), 'n': int(v.get('n') or 0),
             'last': float(v.get('last') or 0)} for a, v in book.items() if isinstance(v, dict)]
    return sorted(rows, key=lambda r: (-r['n'], -r['last'], r['address']))


def header_rows(text: str) -> list[dict]:
    """From/to/cc/subject of each message in a metadata-only batch (JSON or the rendered text)."""
    if text.lstrip().startswith(('{', '[')):
        return feeds.rows(text, 'messages')
    out = []
    for block in re.split(r'(?m)^\s*Message ID:\s*', text)[1:]:
        row = {}
        for field in ('from', 'to', 'cc', 'subject'):
            match = re.search(rf'(?im)^{field}:[ \t]*([^\n]*)', block)
            row[field] = match.group(1) if match else ''
        out.append(row)
    return out


async def backfill_correspondents(state: dict, reader: 'Reader', now: float | None = None,
                                  budget: int = CORR_BACKFILL_BUDGET) -> int:
    """Read the headers (never a body) of the mail already past the ledger's cursor, a page at a time,
    so the people written to before this existed are known too. Returns headers read this call."""
    now = time.time() if now is None else now
    try:
        days = max(0, int(os.getenv('MAIL_LEDGER_BACKFILL_DAYS') or 90))
    except ValueError:
        days = 90
    read = 0
    for server, account in accounts():
        prog = state.setdefault('corr_backfill', {}).setdefault(account_key(server, account), {})
        if prog.get('done'):
            continue
        prog.setdefault('before', int(now) + 1)
        while read < budget:
            args = {'user_google_email': account, 'page_size': 50,
                    'query': f"{QUERY} after:{int(now - days * 86400)} before:{prog['before']}"}
            if prog.get('page_token'):
                args['page_token'] = prog['page_token']
            ids, token = search_page(await reader.call(f'mcp__{server}__search_gmail_messages', args))
            for i in range(0, len(ids), 25):
                text = await reader.call(f'mcp__{server}__get_gmail_messages_content_batch',
                                         {'user_google_email': account, 'message_ids': ids[i:i + 25],
                                          'format': 'metadata'})
                for row in header_rows(text):
                    note_correspondents(state, row, own=account, at=now)
            read += len(ids)
            if not token or token == prog.get('page_token'):
                prog['done'] = True
                prog.pop('page_token', None)
                break
            prog['page_token'] = token
        if read >= budget:
            break
    return read


async def keep(server: str, account: str, msg: dict, post=graphmem.write_now) -> bool:
    """One message of a mailbox the sweep does not read, kept as the same episode the sweep would write (its name, its
    pointer, its access label, who was on it), so a later sweep of that mailbox finds it already there. False when the
    sweep reads this mailbox itself, the ledger is off, or the message is one it leaves out. Raises when the graph
    refused it: the caller tries again."""
    if not enabled() or (server, account.lower()) in {(s, a.lower()) for s, a in accounts()}:
        return False
    ep = episode(server, account, msg)
    if ep is None:
        return False
    try:
        mailpeople.record(ep['messages'][0]['name'], participants(msg), 'ingest')
    except Exception as exc:  # noqa: BLE001 - who was on it is unknown then, and nobody reads it by correspondence
        logger.warning('[mail-ledger] participants not kept (%s)', type(exc).__name__)
    if not await asyncio.to_thread(post, ep):
        raise RuntimeError('graph rejected mail episode')
    return True


class Reader:
    async def call(self, tool: str, args: dict) -> str:
        short = tool.split('__')[-1]
        if short not in {'search_gmail_messages', 'get_gmail_messages_content_batch'}:
            raise ValueError('not a mail ledger read tool')
        from .gate import jevagent
        from .gate.executor import _USER_MCP_SERVERS
        async with jevagent.ToolBox(None, _USER_MCP_SERVERS) as box:
            return str(await asyncio.wait_for(box.call(tool, args), feeds.TIMEOUT))


async def sweep(state: dict, reader: Reader, post=graphmem.write_now,
                now: float | None = None, checkpoint=None) -> dict:
    now = time.time() if now is None else now
    counts = {'episodes': 0, 'excluded': 0, 'errors': 0, 'at': now}
    state['last'] = counts
    if graphmem.backend() == graphmem.TEAM_BRAIN:
        return state
    try:
        days = max(0, int(os.getenv('MAIL_LEDGER_BACKFILL_DAYS') or 90))
    except ValueError:
        days = 90
    pairs = accounts()
    # Each mailbox gets its share of a sweep's episodes, so one mailbox's backfill (a newly listed one reading
    # its first 90 days) never holds back another's new mail.
    share = -(-MAX_EPISODES // max(1, len(pairs)))
    total = MAX_EPISODES
    for server, account in pairs:
        if total <= 0:
            break
        budget = min(share, total)
        progress = state.setdefault('accounts', {}).setdefault(account_key(server, account), {})
        try:
            window = progress.setdefault('window', {'after': int(progress.get('cursor', now - days * 86400)),
                                                     'before': int(now) + 1, 'done': []})
            # Freeze the search interval while paging, so new arrivals cannot shift pages.
            while budget > 0:
                query = f"{QUERY} after:{max(0, window['after'] - 1)} before:{window['before']}"
                args = {'user_google_email': account, 'query': query, 'page_size': 40}
                if window.get('page_token'):
                    args['page_token'] = window['page_token']
                ids, token = search_page(await reader.call(f'mcp__{server}__search_gmail_messages', args))
                seen = set(window['done']) | set(progress.get('recent') or [])
                pending = [mid for mid in ids if mid not in seen]
                while pending and budget > 0:
                    batch = pending[:min(25, budget)]
                    rows = content_rows(await reader.call(f'mcp__{server}__get_gmail_messages_content_batch',
                        {'user_google_email': account, 'message_ids': batch, 'format': 'full', 'body_format': 'text'}))
                    by_id = {str(m.get('id') or m.get('message_id')): m for m in rows}
                    for mid in batch:
                        if mid not in by_id or by_id[mid].get('error'):
                            raise ValueError('mail content batch incomplete')
                        ep = episode(server, account, by_id[mid])
                        if ep is not None:
                            note_correspondents(state, by_id[mid], own=account, at=now)
                            # Who was on it is kept first, so every episode the graph holds has its people
                            # (a failure leaves them unknown: nobody reads it by correspondence).
                            try:
                                mailpeople.record(ep['messages'][0]['name'], participants(by_id[mid]), 'ingest')
                            except Exception as exc:  # noqa: BLE001
                                logger.warning('[mail-ledger] participants not kept (%s)', type(exc).__name__)
                            if not await asyncio.to_thread(post, ep):
                                raise RuntimeError('graph rejected mail episode')
                            counts['episodes'] += 1
                        else:
                            counts['excluded'] += 1
                        window['done'].append(mid)
                        budget -= 1
                        total -= 1
                        if checkpoint:
                            checkpoint(state)
                    pending = pending[len(batch):]
                if pending:
                    break
                if token:
                    if token == window.get('page_token'):
                        raise ValueError('mail pagination did not advance')
                    window['page_token'] = token
                    if checkpoint:
                        checkpoint(state)
                else:
                    # Queries overlap by one second to avoid losing boundary arrivals.
                    # Carry the previous window's accepted ids across that overlap.
                    progress['recent'] = window['done']
                    progress['cursor'] = window['before'] - 1
                    del progress['window']
                    if checkpoint:
                        checkpoint(state)
                    break
        except Exception as exc:
            counts['errors'] += 1
            logger.warning('[mail-ledger] sweep failed (%s)', type(exc).__name__)
    return state


async def run(reader: Reader | None = None) -> None:
    reader = reader or Reader()
    await asyncio.sleep(accountledger.FIRST_DELAY)
    while True:
        try:
            if enabled():
                state = load_state()
                await sweep(state, reader, checkpoint=save_state)
                try:
                    await backfill_correspondents(state, reader)
                except Exception as exc:
                    logger.warning('[mail-ledger] correspondents backfill failed (%s)', type(exc).__name__)
                save_state(state)
                # Episodes written before their people were kept get them from their own stored words.
                got = await asyncio.to_thread(mailpeople.backfill)
                if got.get('added'):
                    logger.info('[mail-ledger] participants filled for %d stored message(s)', got['added'])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning('[mail-ledger] sweep failed (%s)', type(exc).__name__)
        await asyncio.sleep(EVERY)
