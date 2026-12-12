"""Durable owner deferrals and cross-chat answers, sharing the normal ask path."""
from __future__ import annotations

import re
import time

from . import wording


def clean(text):
    return re.sub('[\ue000-\uf8ff]', '', str(text))


def bold(text):
    from ..telegram import BOLD
    return BOLD[0] + clean(text) + BOLD[1]


def surface_text(text, mode):
    from ..telegram import visible
    return text if mode == 'telegram' else visible(text)


def is_deferral(text: str) -> bool:
    # Compatibility guard for older writers; the router and reply judge also emit
    # needs_owner, so approval does not depend on matching these words.
    return bool(re.search(
        r"\b(?:check|confirm|clear|discuss)\b.{0,60}\bwith (?:Aaron|the owner)\b|"
        r"\bask (?:Aaron|the owner)\b|"
        r"\b(?:approval|permission) from (?:Aaron|the owner)\b|"
        r"\b(?:Aaron|owner)['’]s (?:approval|permission)\b|"
        r"\b(?:Aaron|owner)\b.{0,45}\b(?:decide|disclose|approve|sign.off)\b|"
        r"(?:his|Aaron['’]s) to (?:decide|disclose|approve|share)", text or '', re.I))


def permissions_question(text: str) -> bool:
    return bool(re.search(r'\b(?:what|which|how)\b', text, re.I)
                and (re.search(r'\b(?:permissions?|roles?|allowed)\b', text, re.I)
                     or re.search(r'what (?:can|may) (?:I|we|you|the team).{0,40}(?:do|ask|use)\b', text, re.I)
                     or re.search(r'using you effectively', text, re.I)))


def decision_words(text: str) -> bool:
    return bool(re.fullmatch(r'\s*(?:blatbot[, ]+)?(?:you have my permission(?: to .+)?|'
                             r'(?:please )?(?:go ahead|tell them yes|answer (?:it|that)|'
                             r'(?:share|send|tell|do|approve) (?:it|that|them)(?: .+)?))\s*[.!]?\s*',
                             text, re.I))


def label(req) -> str:
    d = (req.status or {}).get('owner_deferral') or {}
    return f"{d.get('who') or req.sender_name or 'Someone'} · {d.get('chat') or 'Direct chat'}"


def card(req) -> str:
    d = req.status['owner_deferral']
    return (f"{bold(d['who'] + ' · ' + d['chat'])}\n\n"
            f"{clean(req.original_message)}\n\n{bold('If allowed')}\n{clean(d['action'])}")


async def open_ask(session, body, out=None, *, permissions=False):
    from .router import RouterOutput, RouterRequest
    m = session.m
    from . import ownerroute
    if not ownerroute.targets(m):
        raise RuntimeError("No owner route is available for this deferral")
    action = ('Share the current roles, allowed tools and what needs Aaron’s OK.' if permissions else
              (getattr(out, 'owner_action', None) or 'Answer this request with Aaron’s permission.'))
    out = out or RouterOutput()
    out.request = out.request or RouterRequest(summary=wording.work_name(body), scopes=['web'])
    session.apply_knowledge_rule(out)
    task = m.resolve_task(session, out, message=body)
    prompt = session.build_task_prompt(body, m.store.history(session.record_id, limit=20)[:-1], task)
    req, created = m.store.create_request_once(
        chat_id=session.chat_id, sender=session._sender(), sender_name=session._sender_name(),
        mode=session.mode, subject=str(session.reply_meta.get('subject') or ''),
        original_message=body, summary=out.request.summary, scopes=out.request.scopes,
        prompt=prompt, state='pending', task_id=task['id'], inbound_id=session.inbound_id)
    if created:
        m.store.set_state(req.id, 'pending', status={**(req.status or {}), 'owner_deferral': {
            'who': session._sender_name() or 'Someone',
            'chat': session.reply_meta.get('group_title') or session.reply_meta.get('subject') or session._sender_name() or 'Direct chat',
            'action': action, 'permissions': permissions, 'handles': session.handles()}})
        m.record_request_on_task(req, task, session)
        m.remember_knowledge_notes(req.id, out.request.knowledge_notes)
    req = m.store.get_request(req.id)
    if req.state != 'pending':
        return True
    # Enqueue the durable owner ask BEFORE promising anyone that Aaron will be asked.
    await m.send_approval_text(req)
    m.store.set_thread(session.chat_id, 'awaiting_aaron')
    return await session.send_to_sender('I’ll confirm that with Aaron and get back to you.', role='ack')


def permissions_answer(store, req):
    from .scopes import LABELS
    from .store import role_names
    d = req.status['owner_deferral']
    person = store.resolve_handles(d.get('handles') or [req.sender])
    if person.get('conflict'):
        return 'I could not match your account to one person. Aaron needs to check your roles.'
    roles = role_names(person.get('role'))
    scopes = person.get('scopes') or []
    # A scope without a public label is not exposed as an internal identifier.
    allowed = [LABELS[s] for s in scopes if s in LABELS]
    text = (f"{bold('Your roles')}\n{clean(', '.join(roles) or 'No assigned roles')}\n\n"
            f"{bold('You can ask me to')}\n{clean('; '.join(allowed) or 'Answer general questions and request work for Aaron to approve.')}\n\n")
    if re.search(r'\b(?:team|us|everyone|broader)\b', req.original_message, re.I):
        lines = []
        for role in store.roles():
            if role['name'].lower() in ('commander', 'owner'):
                continue
            labels = [LABELS[s] for s in role.get('scopes', []) if s in LABELS]
            lines.append(f"{clean(role['name'])}: {clean('; '.join(labels) or 'Ask Aaron to approve work')}")
        text += bold('Team roles') + '\n' + ('\n'.join(lines) or 'No team roles are assigned.') + '\n\n'
    return text + bold('Needs Aaron’s OK') + '\nAnything outside your assigned permissions, changes to roles, and sharing private information.'


async def decide(manager, req, decision, note=''):
    """Called by decide_request: buttons and owner prose have exactly the same effect."""
    yes = decision in ('yes', 'y', 'ok', 'approve', 'run', 'go')
    no = decision in ('no', 'n', 'stop', 'drop', 'reject', 'decline')
    if not yes and not no:
        return {'ok': False, 'error': 'This ask needs an approval or Skip.', 'state': req.state}
    if not manager.store.claim_confirmation(req.id):
        return {'ok': False, 'error': 'That ask was already answered.', 'state': req.state}
    status = {**(req.status or {}), 'owner_instruction': note or decision}
    manager.store.set_state(req.id, 'approved' if yes else 'rejected', status=status)
    await manager.card_outcome(req.id, 'Approved.' if yes else 'Skipped.')
    if yes:
        fresh = manager.store.get_request(req.id)
        if status['owner_deferral'].get('permissions'):
            answer = permissions_answer(manager.store, fresh)
            session = manager.get(req.chat_id)
            route = manager.store.thread_route(req.chat_id) or {}
            async with session._lock:
                before = session.mode, session.reply_meta, session.inbound_id
                try:
                    session.mode = req.mode
                    session.reply_meta = route.get('meta') or session.reply_meta
                    session.inbound_id = req.inbound_id
                    sent = await session.send_to_sender(surface_text(answer, session.mode), role='answer',
                                                        extra_meta={'_owner_approved_reply': True})
                finally:
                    session.mode, session.reply_meta, session.inbound_id = before
            manager.store.set_state(req.id, 'done' if sent else 'failed', status={**status, 'summary': answer})
            manager.task_note(req, 'done' if sent else 'failed', 'Shared current role permissions.' if sent else 'Could not deliver role permissions.', state='done' if sent else 'failed')
        else:
            import asyncio
            manager.store.revise_prompt(req.id, req.prompt + "\n\n--- AARON'S INSTRUCTIONS ---\n" + (note or 'Approved.'))
            manager.task_note(req, 'approved', 'Aaron approved this deferral.', state='running')
            asyncio.create_task(manager.execute(manager.store.get_request(req.id)))
    if no or status['owner_deferral'].get('permissions'):
        manager.store.set_thread(req.chat_id, 'idle')
    final = manager.store.get_request(req.id)
    return {'ok': final.state != 'failed', 'state': final.state,
            'error': 'I could not deliver the permissions reply.' if final.state == 'failed' else ''}


async def resolve_owner_words(manager, session, text):
    if not decision_words(text) or session.in_group() or not session.is_approver():
        return False
    pending = [r for r in manager.store.pending() if time.time() - r.created_at <= 3 * 3600]
    pending = sorted(pending, key=lambda r: (bool((r.status or {}).get('owner_deferral')), r.created_at), reverse=True)
    if not pending:
        return False
    if len(pending) > 1:
        older = manager._which_choice
        if older:
            from . import stalebuttons
            await stalebuttons.settle_which(manager, older.get('ids') or [], older.get('schedules') or [])
        manager._which_choice = {'decision': 'yes', 'ids': [r.id for r in pending],
                                 'at': time.time(), 'chat': session.record_id, 'instruction': text}
        buttons = [[{'text': label(r)[:60], 'callback_data': f'which:{r.id}:yes'}] for r in pending]
        await session.send_to_sender('Which?' if session.mode == 'telegram' else
                                     'Which? ' + ' · '.join(label(r) for r in pending), role='answer',
                                     extra_meta={'telegram_buttons': buttons, 'owner_instruction': text})
        return True
    req = pending[0]
    result = await manager.decide_request(req.id, 'yes', actor='Aaron', source=session.mode, note=text)
    chat = ((req.status or {}).get('owner_deferral') or {}).get('chat') or manager._ask_group(req) or 'that chat'
    await session.send_to_sender(surface_text(f'Sharing with {bold(chat)}.', session.mode) if result.get('ok') else result['error'], role='answer')
    return True
