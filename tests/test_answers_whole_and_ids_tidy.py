"""Nothing he reads is cut, and an id taken out leaves no debris.

* A run's answers to its question are kept whole (they were kept cut at 40 characters): the card, the
  console's card, an answer by number or in words, his typed choice and the answer judgment read the whole
  answer; only a Telegram button's label is shortened, where the button is drawn, as before. A goal's
  choices are kept whole the same way.
* When the no-ids rule takes an id out of a sentence, what it leaves around that place is tidied so the
  sentence reads as a person wrote it: "(PR #12 merged today)" reads "(merged today)", brackets that held only
  the id go, no doubled space, no dangling comma or dash. Nothing else in the sentence moves; no id comes back.

Invented people, repos and words only."""
import asyncio

import pytest

from inkbox_claude.gate import askcard, ownertext, taskpick
from inkbox_claude.gate.executor import ask_options
from tests.test_ask_poll import _telegram_owner
from tests.test_card_conversation_context import ask_req

LONG = ['Start the small slice (the list and its ranked table)', 'Start the whole thing', 'Leave it for now']


# ---------------------------------------------------------------------------------------------
# answers whole
# ---------------------------------------------------------------------------------------------

def test_a_runs_answers_are_kept_whole():
    assert ask_options(LONG + ['  ', 'A fourth one', 'A fifth one past the four']) == LONG + ['A fourth one']
    assert ask_options([' ' + LONG[0] + ' ']) == [LONG[0]]
    assert ask_options(None) == [] and ask_options('one') == []


def test_the_card_buttons_shorten_only_their_labels_and_a_tap_answers_whole(tmp_path):
    m, sent = _telegram_owner(tmp_path)
    req = ask_req(m, 'is this done?', summary='is this done?',
                  status={'deferred': {'kind': 'ask', 'id': 'd1', 'input': {'question': 'Start it now?', 'options': LONG}},
                          'ask': {'question': 'Start it now?', 'kind': 'input', 'options': ask_options(LONG)}})
    asyncio.run(m.send_to_approver(m.ask_question_text(req, 'Start it now?'), kind='approval', ask=req.id))
    meta = sent[-1][3]
    labels = [b['text'] for row in meta['telegram_buttons'] for b in row if b['callback_data'].endswith(('o0', 'o1', 'o2'))]
    assert labels and all(len(x) <= 22 for x in labels)                  # a button's label, as before
    assert meta['ask_options'] == LONG                                     # what a tap answers: whole
    v = asyncio.run(askcard.card_view(m, m.store.get_request(req.id)))
    assert v['answers'] == LONG


def test_a_typed_choice_matches_the_whole_answer(tmp_path):
    from inkbox_claude.gate.manager import GateSessionManager
    m, _ = _telegram_owner(tmp_path)
    req = ask_req(m, 'is this done?', summary='is this done?',
                  status={'deferred': {'kind': 'ask', 'id': 'd2', 'input': {'question': 'Start it?', 'options': LONG}},
                          'ask': {'question': 'Start it?', 'kind': 'input', 'options': ask_options(LONG)}})
    assert GateSessionManager._typed_its_choice(m.store.get_request(req.id), LONG[0].lower() + '.')


def test_the_answer_judgment_is_given_each_answer_whole(monkeypatch):
    sent = {}

    class Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"answers": {"Q1": {"noul": 0.9}}}

    class Client:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers, json):
            sent["body"] = json
            return Resp()
    monkeypatch.setattr(taskpick.httpx, "AsyncClient", Client)
    longer = 'Start the small slice first, with the list, its ranked table and the proof behind each row'
    asyncio.run(taskpick.TaskPicker(api_key="k", model="jev-test").judge_answers(
        message="the small slice", questions=[{"key": "Q1", "question": "Start it?", "options": [longer]}]))
    assert sent["body"]["questions"]["Q1"]["instructions"]["its_answer_buttons"] == [longer]


def test_a_goals_choices_are_kept_whole(tmp_path, monkeypatch):
    from inkbox_claude.gate import goalbeat, goals
    m, _ = _telegram_owner(tmp_path)
    async def nothing(*a, **k):
        return None
    m.send_to_approver = nothing
    made = goals.create(m.store, title='Ship the tracker export', outcome='The export is live')
    g = goals.get(m.store, made if isinstance(made, int) else made['id'])
    choice = 'Ship the small slice first, then the ranked table and the proof behind each row of it'
    rid = asyncio.run(goalbeat.ask_once(m, g, 'Which first?', [choice, 'Wait']))
    assert m.store.get_request(rid).status['choices'] == [choice, 'Wait']


# ---------------------------------------------------------------------------------------------
# no ids, and no debris where they were
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize('said, reads', [
    ('The board needs a sign-in to check the stats fix (PR #1066 merged this morning). Which account?',
     'The board needs a sign-in to check the stats fix (merged this morning). Which account?'),
    ('The export (PR #12) is live.', 'The export is live.'),
    ('The export (#12) is live.', 'The export is live.'),
    ('The export [#12] is live.', 'The export is live.'),
    ('See (merged, PR #12) today.', 'See (merged) today.'),
    ('Fixed, PR #12, and deployed.', 'Fixed, and deployed.'),
    ('Fixed — #12.', 'Fixed.'),
    ('#12 - tidy the board', 'tidy the board'),
    ('Ship #12 #13 now.', 'Ship now.'),
    ('chat id 5e1c942bcec54d9bbb16bd10ffcfd9b3 said hello', 'said hello'),
])
def test_an_id_taken_out_leaves_the_sentence_as_a_person_would_write_it(said, reads):
    out = ownertext.strip_ids(said)
    assert out == reads
    for gone in ('#1066', '#12', '#13', 'PR ', '5e1c942b', '( ', ' )', '  ', '()', '[]'):
        assert gone not in out, (gone, out)


def test_nothing_else_in_the_text_moves():
    text = 'Hi Dana,\n\nThe export (PR #4) is in, and the  odd ( spacing ) here stays.\n\nBest,\nSam'
    assert ownertext.strip_ids(text) == 'Hi Dana,\n\nThe export is in, and the  odd ( spacing ) here stays.\n\nBest,\nSam'
    plain = 'Hi Dana,\n\nNothing to take out ( here ),  at all -\nBest,'
    assert ownertext.strip_ids(plain) == plain
    link = 'see https://example.org/pull/12 (PR #12) now'
    assert ownertext.strip_ids(link) == 'see https://example.org/pull/12 now'
