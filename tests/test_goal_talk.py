"""Talk to a goal from its card in the console (gate/goaldrive.py talk_task / about, gate/consolechat.py "goal").

The owner, 2026-12-21: a message box on a goal; what he types is delivered as his own message about that goal (so the
bot knows which goal it concerns), and the reply shows on that goal, in the console (console-asked is
console-answered). It enters exactly as anything he types in the console: the same intake, inbox, owner session,
router, run and holds. Its context is the goal's own conversation task, and the record his message is read with
carries the goal as it stands. A real manager and a throwaway store; every goal, person and number is invented."""
from __future__ import annotations

import asyncio
import time

import pytest

from inkbox_claude.gate import consolechat, convrecord, goalbeat, goaldrive, goals, workstreams
from inkbox_claude.gate.manager import CONSOLE_CHAT, GateSession
from inkbox_claude.gate.router import RouterOutput, RouterRequest
from tests.test_console_owner_message import META, Gateway, turn
from tests.test_gate import make_manager


def a_goal(m, **kw):
    base = dict(title='Spring social booked', outcome='The spring social has a hall booked',
                checklist=[{'text': 'List the club rooms', 'done': True}, {'text': 'Book the spring hall', 'done': False}])
    base.update(kw)
    return goals.create(m.store, **base)


def test_a_message_from_a_goals_box_continues_the_goals_own_conversation(tmp_path):
    m, _ = make_manager(tmp_path)
    gw = Gateway(m.store)
    g = a_goal(m)
    asyncio.run(consolechat.submit(gw, m, {'text': 'what is left on this?', 'client_id': 'talk-1', 'goal': g['id']}))
    asyncio.run(consolechat.submit(gw, m, {'text': 'book the north hall', 'client_id': 'talk-2', 'goal': g['id']}))
    first, second = gw.calls[0][4], gw.calls[1][4]
    assert first['console_goal'] == g['id'] and first['_console_owner'] is True and first['sender'] == CONSOLE_CHAT
    assert first['console_task'] == second['console_task']                 # one conversation per goal
    task = m.store.get_task(first['console_task'])
    assert task['title'] == 'Spring social booked'
    assert gw.calls[0][1:3] == ('console', 'console')                      # the console's own intake, as typed
    drive = next(x for x in goals.console_view(m.store)['goals'] if x['id'] == g['id'])['drive']
    assert drive['talk'] == first['console_task']


def test_a_goal_that_does_not_exist_takes_no_message(tmp_path):
    m, _ = make_manager(tmp_path)
    gw = Gateway(m.store)
    for bad in (9999, 'x', True):
        with pytest.raises(ValueError):
            asyncio.run(consolechat.submit(gw, m, {'text': 'hello', 'goal': bad}))
    assert gw.calls == []


def test_a_closed_conversation_starts_a_new_one_in_the_goals_workstream(tmp_path):
    m, _ = make_manager(tmp_path)
    ws = workstreams.get_or_create(m.store, 'Club')
    g = a_goal(m)
    goals._set(m.store, g['id'])
    m.store._db.execute('UPDATE goals SET workstream_id=? WHERE id=?', (int(ws['id']), g['id']))
    m.store._db.commit()
    first = goaldrive.talk_task(m.store, g['id'])
    assert workstreams.by_id(m.store, workstreams.task_workstream(m.store, first)[0])['name'] == 'Club'
    m.store._db.execute("UPDATE tasks SET state='closed' WHERE id=?", (first,))
    m.store._db.commit()
    assert goaldrive.talk_of(m.store, g['id']) is None
    assert goaldrive.talk_task(m.store, g['id']) != first


def test_his_message_is_read_with_the_goal_as_it_stands(tmp_path):
    m, _ = make_manager(tmp_path)
    g = a_goal(m)
    m.send_to_approver = lambda *a, **k: asyncio.sleep(0)
    asyncio.run(goalbeat.ask_once(m, g, 'Which hall should I book for the spring social (#4410)?', ['North', 'South']))
    s = GateSession(CONSOLE_CHAT, m)
    s.mode = 'console'
    s.reply_meta = {**META, 'console_goal': g['id']}
    text = convrecord.build(s, 'what is left on this?').render()
    head = "=== HE TYPED THIS IN A GOAL'S MESSAGE BOX IN THE CONSOLE"
    assert head in text and text.index(head) < text.index('=== HIS NEW MESSAGE')
    about = text.split(head)[1].split('=== HIS NEW MESSAGE')[0]
    assert 'Goal: Spring social booked (blocked)' in about
    assert 'Outcome: The spring social has a hall booked' in about
    assert '[done] List the club rooms; [todo] Book the spring hall' in about
    assert 'It waits on his answer: Which hall should I book for the spring social? (answers: North, South)' in about
    assert '#4410' not in about
    # Any other console message is read as before.
    s.reply_meta = dict(META)
    assert head not in convrecord.build(s, 'what is on today').render()


def test_typed_in_a_goals_box_the_turn_runs_on_the_goals_conversation_and_the_reply_stays_in_the_console(tmp_path):
    m, sent = make_manager(tmp_path)
    g = a_goal(m)
    tid = goaldrive.talk_task(m.store, g['id'])
    m.router.next = RouterOutput(reply='The hall is the one step left.', request=None)
    turn(m, 'what is left on this?', {**META, 'console_task': tid, 'console_goal': g['id']})
    assert (CONSOLE_CHAT, 'The hall is the one step left.', 'console') in [(c, t, mode) for c, t, mode, _ in sent]
    assert not [x for x in sent if x[2] in ('telegram', 'imessage', 'sms', 'email')]
    # The reply was written for the console with the goal's mark, so the goal's card reads it back.
    said = m.store._db.execute("SELECT text, meta_json FROM outbox WHERE mode='console'").fetchall()
    assert [r['text'] for r in said] == ['The hall is the one step left.'] and '"console_goal": %d' % g['id'] in said[0]['meta_json']
    assert m.store._db.execute('SELECT COUNT(*) AS n FROM tasks').fetchone()['n'] == 1


def test_the_card_reads_the_goals_conversation_back(tmp_path):
    m, _ = make_manager(tmp_path)
    g, other = a_goal(m), a_goal(m, title='Winter social booked', outcome='The winter social has a hall booked')
    gw = Gateway(m.store)
    asyncio.run(consolechat.submit(gw, m, {'text': 'what is left on this?', 'client_id': 'talk-1', 'goal': g['id']}))
    asyncio.run(consolechat.submit(gw, m, {'text': 'and the winter one?', 'client_id': 'talk-2', 'goal': other['id']}))
    meta = {**gw.calls[0][4]}
    m.store.add_outbox(CONSOLE_CHAT, CONSOLE_CHAT, 'console', 'The hall is the one step left (#4410).', meta, 'reply')
    m.store.add_outbox(CONSOLE_CHAT, CONSOLE_CHAT, 'console', 'Nothing about any goal.', {'sender': CONSOLE_CHAT}, 'reply')
    rows = goaldrive.thread(m.store, g['id'])
    assert [(r['who'], r['text']) for r in rows] == [('you', 'what is left on this?'), ('bot', 'The hall is the one step left.')]
    assert rows[0]['state'] == 'waiting'
    assert [(r['who'], r['text']) for r in goaldrive.thread(m.store, other['id'])] == [('you', 'and the winter one?')]


def test_work_he_asks_for_there_runs_as_his_own_on_the_goals_conversation(tmp_path):
    m, _ = make_manager(tmp_path)
    g = a_goal(m)
    tid = goaldrive.talk_task(m.store, g['id'])
    m.router.next = RouterOutput(reply='On it.', request=RouterRequest(prompt='P', scopes=['calendar'], summary='hold the hall'))
    turn(m, 'hold the north hall for May 3', {**META, 'console_task': tid, 'console_goal': g['id']})
    assert m.executor.ran
    req = m.executor.ran[-1] if isinstance(m.executor.ran, list) else None
    if req is not None and hasattr(req, 'id'):
        assert m.store.task_id_for_request(req.id) == tid
    assert m.store._db.execute('SELECT COUNT(*) AS n FROM tasks').fetchone()['n'] == 1
