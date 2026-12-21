"""What a goal waits on from the owner, answered on its card in the console (gate/goaldrive.py waits_on).

The owner, 2026-12-21: when a goal is blocked or waiting on him, the card shows what it needs as a control he can act
on right there, and his answer goes to the goal exactly as his typed answer on Telegram would. The page reads the
goal's open question with its answers; his press is the console's ordinary answer to that ask
(POST /console/api/requests/decide, decision "answer"), one answer event carried out once by goals.decide. Every
goal, person and number here is invented."""
import asyncio
import json

import pytest

from inkbox_claude.console import api
from inkbox_claude.gate import goalbeat, goals, goalwork
from inkbox_claude.gate.manager import GateSessionManager
from tests.test_goalbeat import goal, manager, request  # noqa: F401

QUESTION = 'Which hall should I book for the spring social (#4410)?'


@pytest.fixture
def inbox(manager, monkeypatch):    # noqa: F811
    queued = []
    monkeypatch.setattr(GateSessionManager, 'queue_goal_event',
                        lambda self, chat, sid, meta, body='': queued.append((chat, sid, meta, body)) or True)
    return queued


def asked(m, choices=('North hall', 'South hall', 'Drop this goal')):
    g = goal(m, checklist=[{'text': 'Choose the hall (North/South)', 'done': False}])
    rid = asyncio.run(goalbeat.ask_once(m, g, QUESTION, list(choices)))
    assert rid
    return goals.get(m.store, g['id']), rid


def view(m, gid):
    return next(x for x in goals.console_view(m.store)['goals'] if x['id'] == gid)


def answer(m, rid, words):
    return asyncio.run(api.answer_request(m, {'id': rid, 'decision': 'answer', 'note': words}))


def test_the_card_reads_the_open_question_with_its_answers_and_no_id(manager):
    g, rid = asked(manager)
    ask = view(manager, g['id'])['drive']['ask']
    assert ask == {'kind': 'answer', 'request_id': rid, 'question': 'Which hall should I book for the spring social?',
                   'choices': ['North hall', 'South hall'], 'drop': 'Drop this goal'}


def test_his_answer_on_the_card_goes_to_the_goal_once_as_on_telegram(manager, inbox):
    g, rid = asked(manager)
    out = answer(manager, rid, 'North hall')
    assert out['ok'] is True and out['line'] == 'North hall'
    after = goals.get(manager.store, g['id'])
    assert after['status'] == 'active' and after['ask_request_id'] is None and after['blocker'] == ''
    assert manager.store.get_request(rid).status['answer'] == 'North hall'
    assert after['notes'][-1]['text'].endswith('answered: North hall')
    # Back to the goal through the event inbox as the goal's own event (goalwork.answered), once.
    back = [q for q in inbox if q[2].get('answer')]
    assert len(back) == 1 and back[0][2]['answer'] == 'North hall' and back[0][2]['goal_id'] == g['id']
    # The same answer again is refused: the ask is no longer open, and nothing is carried out twice.
    again = answer(manager, rid, 'North hall')
    assert again['ok'] is False
    assert len([q for q in inbox if q[2].get('answer')]) == 1
    assert view(manager, g['id'])['drive']['ask'] is None


def test_his_own_words_answer_it_too(manager, inbox):
    g, rid = asked(manager)
    answer(manager, rid, 'Book the rooftop instead')
    assert manager.store.get_request(rid).status['answer'] == 'Book the rooftop instead'
    assert goals.get(manager.store, g['id'])['status'] == 'active'


def test_drop_this_goal_on_the_card_drops_it(manager, inbox):
    g, rid = asked(manager)
    answer(manager, rid, 'Drop this goal')
    assert goals.get(manager.store, g['id'])['status'] == 'dropped'
    assert not [q for q in inbox if q[2].get('answer')]


def test_a_write_held_for_his_yes_is_named_for_its_card(manager):
    g = goal(manager)
    held = request(manager, 'send Dana the booking', state='pending',
                   status={'confirm': {'tool': 'mcp__example-mail__send_email', 'kind': 'send', 'about': ['the booking'],
                                       'args': {'to': 'dana@example.org'}}})
    goals.link(manager.store, g['id'], held.id, 'check')
    goals._set(manager.store, g['id'], status='waiting', ask_request_id=held.id, blocker=f'waiting on your yes for #{held.id}')
    assert view(manager, g['id'])['drive']['ask'] == {'kind': 'yes', 'request_id': held.id}


def test_a_goal_waiting_on_nothing_from_him_shows_nothing_to_answer(manager):
    g = goal(manager)
    assert view(manager, g['id'])['drive']['ask'] is None
