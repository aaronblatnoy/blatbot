"""The deal-team application as watched sources (gate/feedspecs.py: deal_tasks, deal_comments, deal_asks,
deal_reviews): rows become keyed items with their facts, a changed status or a new reply makes an item new
again, his own actions are not arriving items, and nothing but reads is ever called. Made-up data only, shaped
like the application's answers."""
import asyncio
import json

import pytest

from inkbox_claude.gate import eventfacts, feeds, feedspecs
from inkbox_claude.gate.store import Store

NOW = 1_800_000_000.0
ME = 'u-owner'
OTHER = 'u-colleague'
SERVER = 'cobalt-desk'
SPECS = {n: feedspecs.by_name()[n] for n in ('deal_tasks', 'deal_comments', 'deal_asks', 'deal_reviews')}


def person(name, uid):
    return {'name': name, 'slug': name.lower().replace(' ', '-'), 'email': f'{uid}@firm.example', 'role': 'vp', 'id': uid}


TASKS = {'rows': [
    {'key': 'run-1', 'kind': 'automation', 'company': None, 'deal': {'name': 'Project Larkspur', 'slug': 'larkspur'},
     'subject': 'Weekly update agent', 'when': '2026-12-15T04:22:20Z', 'ask': 'Review changes and questions',
     'vendor': None, 'state': 'open', 'verb': 'Review', 'proposal': 'Two figures changed since Monday.',
     'preparing': False, 'worker': None},
    {'key': 'review-9', 'kind': 'review', 'deal': {'name': 'Project Larkspur'}, 'subject': 'Slide 3', 'state': 'open',
     'verb': 'Review', 'when': '2026-12-15T04:22:20Z'},
    {'key': 'run-2', 'kind': 'automation', 'deal': {'name': 'Project Larkspur'}, 'subject': 'Old run',
     'when': '2026-12-01T04:22:20Z', 'ask': 'Done', 'state': 'done', 'verb': 'Review'},
]}

COMMENTS = {'view': 'assigned', 'groups': [{'deal': {'name': 'Halden Foods sale', 'slug': 'halden'}, 'comments': [
    {'id': 'c-1', 'quote': 'Mara, the cap table we sent is the old one. Use the revised file instead and tie out the totals.',
     'author': 'Tobias Renner <tobias@halden.example>', 'author_person': None, 'author_user_id': None,
     'owner': person('Robin', ME), 'owner_user_id': ME, 'status': 'open', 'status_label': 'Open',
     'created_at': '2026-12-10T10:00:00Z', 'updated_at': '2026-12-10T10:00:00Z',
     'deal': {'name': 'Halden Foods sale', 'slug': 'halden', 'id': 'd-1'}},
    {'id': 'c-2', 'quote': 'My own note to self', 'author': 'Robin (MD)', 'author_person': person('Robin', ME),
     'author_user_id': ME, 'owner_user_id': ME, 'status': 'open', 'created_at': '2026-12-10T10:00:00Z',
     'updated_at': '2026-12-10T10:00:00Z', 'deal': {'name': 'Halden Foods sale'}},
    {'id': 'c-3', 'quote': 'Already applied', 'author': 'Tobias Renner', 'author_user_id': None,
     'owner_user_id': ME, 'status': 'applied', 'updated_at': '2026-12-10T10:00:00Z'},
    {'id': 'c-4', 'quote': 'Assigned to a colleague', 'author': 'Tobias Renner', 'author_user_id': None,
     'owner_user_id': OTHER, 'status': 'open', 'updated_at': '2026-12-10T10:00:00Z'},
]}]}

ASKS = {'items': [
    {'id': 'a-1', 'kind': 'ask', 'title': 'Which buyers have not seen the teaser yet?', 'detail': 'Needed before Friday.',
     'deal': {'name': 'Project Larkspur'}, 'author': person('Ines Calder', OTHER), 'status': 'open',
     'due': '2026-12-19', 'submission': None},
    {'id': 'a-2', 'kind': 'ask', 'title': 'His own question', 'author': person('Robin', ME), 'status': 'open',
     'deal': {'name': 'Project Larkspur'}},
], 'counts': {}, 'deals': []}

REVIEWS = {'work': [
    {'id': 'r-1', 'kind': 'comment', 'item': {'text': 'Retitle slide 12 to the new headline', 'id': 'i-1'},
     'deal': {'name': 'Project Larkspur', 'slug': 'larkspur'}, 'file': {'name': 'deck.pptx'}, 'note': None,
     'submitted_by': person('Ines Calder', OTHER), 'submitted_at': '2026-12-15T04:22:16Z',
     'status': 'in_review', 'reviewer': person('Robin', ME), 'decided_at': None},
    {'id': 'r-2', 'kind': 'comment', 'item': {'text': 'Mine, for someone else'}, 'deal': {'name': 'Project Larkspur'},
     'submitted_by': person('Robin', ME), 'submitted_at': '2026-12-15T04:22:16Z', 'status': 'in_review',
     'reviewer': person('Ines Calder', OTHER)},
    {'id': 'r-3', 'kind': 'open_item', 'item': {'text': 'Waits on the VP'}, 'deal': {'name': 'Project Larkspur'},
     'submitted_by': person('Ines Calder', OTHER), 'submitted_at': '2026-12-15T04:22:16Z', 'status': 'in_review',
     'reviewer': person('Someone Else', 'u-third')},
    {'id': 'r-4', 'kind': 'comment', 'item': {'text': 'Already decided'}, 'submitted_by': person('Ines Calder', OTHER),
     'status': 'approved', 'reviewer': person('Robin', ME)},
], 'preferences': [
    {'id': 'p-1', 'rule': 'Show net debt beside every bridge', 'creator': person('Ines Calder', OTHER),
     'reviewer': person('Robin', ME), 'status': 'proposed', 'created_at': '2026-10-25T05:07:08Z', 'person': 'Ines Calder'},
    {'id': 'p-2', 'rule': 'My own rule', 'creator': person('Robin', ME), 'reviewer': person('Robin', ME),
     'status': 'proposed', 'created_at': '2026-10-25T05:07:08Z'},
]}

IDENTITY = {'name': 'Robin', 'id': ME, 'email': 'robin@firm.example', 'permissions': {}}
ME_IDS = frozenset({ME})


def items(name, data, me=ME_IDS, now=NOW):
    return feedspecs.items_from(SPECS[name], json.dumps(data), now, me)


def test_the_four_sources_are_work_sources_looked_at_every_five_minutes_on_the_private_connection():
    assert set(SPECS) == {'deal_tasks', 'deal_comments', 'deal_asks', 'deal_reviews'}
    for spec in SPECS.values():
        assert spec.group == 'Work' and spec.interval == 300
        assert spec.server == SERVER and spec.systems == ('cobalt_desk',)          # from the private values
        assert not feedspecs.WRITE_WORD.search(spec.tool) and not feedspecs.WRITE_WORD.search(spec.identity_tool)
        assert f'mcp__{spec.server}__{spec.tool}' in feeds.READ_TOOLS
    assert f'mcp__{SERVER}__get_identity' in feeds.READ_TOOLS
    shown = {n: (g, c) for n, _t, g, _i, c in feedspecs.catalog() if n in SPECS}
    assert shown == {n: ('Work', SERVER) for n in SPECS}
    assert all(n in feeds.SOURCES for n in SPECS)
    assert not {SERVER} & set(feedspecs.NOT_SOURCES)


def test_the_connection_names_default_to_a_neutral_name_when_the_instance_names_none(monkeypatch):
    import importlib
    from inkbox_claude import instance
    monkeypatch.setattr(instance, 'private', lambda *a, **k: a[-1])        # an instance with no private values
    try:
        fresh = importlib.reload(feedspecs)
        spec = fresh.by_name()['deal_tasks']
        assert spec.server == 'deal-app' and spec.systems == ('deal_app',)
    finally:
        monkeypatch.undo()
        importlib.reload(feedspecs)


def test_a_write_tool_is_never_a_deal_team_source():
    spec = SPECS['deal_tasks']
    for tool in ('approve_work', 'submit_work', 'save_comment', 'assign_comment', 'take_work', 'add_task'):
        bad = feedspecs.Spec('x', 'X', 'Work', 'tasks', spec.server, tool)
        assert not feedspecs.spec_available(bad, set(), {spec.server: {}})


def test_tasks_become_items_with_stable_keys_and_their_facts():
    got = items('deal_tasks', TASKS)
    assert [i['title'] for i in got] == ['Weekly update agent']                 # review rows and finished rows left out
    it = got[0]
    assert it['key'].startswith('deal_tasks:run-1:')
    assert it['from'] == 'Weekly update agent' and it['subject'] == 'Weekly update agent (Project Larkspur)'
    assert it['gist'] == 'Two figures changed since Monday.' and it['direct'] is True
    assert [i['key'] for i in items('deal_tasks', TASKS, now=NOW + 300)] == [it['key']]     # unchanged: not new
    moved = json.loads(json.dumps(TASKS))
    moved['rows'][0]['state'] = 'running'
    moved['rows'][0]['worker'] = 'Ines Calder'
    assert items('deal_tasks', moved)[0]['key'] != it['key']                  # status / who it waits on: new again


def test_tasks_need_no_identity_and_an_unrecognized_answer_is_an_error():
    assert items('deal_tasks', TASKS, me=frozenset())
    with pytest.raises(ValueError):
        items('deal_tasks', {'error': 'no'})
    with pytest.raises(ValueError):
        items('deal_tasks', {'something': []})


def test_comments_assigned_to_him_by_someone_else_are_items_with_the_commenter_and_the_words():
    got = items('deal_comments', COMMENTS)
    assert [i['key'].split(':')[1] for i in got] == ['c-1']      # his own note, an applied one, a colleague's: left out
    it = got[0]
    assert it['from'] == 'Tobias Renner' and '@' not in it['from']
    assert it['subject'].endswith('(Halden Foods sale)') and it['subject'].startswith('Mara, the cap table')
    assert it['gist'].startswith('Mara, the cap table we sent is the old one')
    assert it['when'] == '2026-12-10T10:00:00Z' and it['direct'] is True


def test_a_new_reply_makes_a_comment_thread_new_again_and_an_unchanged_one_is_not():
    first = items('deal_comments', COMMENTS)[0]['key']
    assert items('deal_comments', COMMENTS, now=NOW + 300)[0]['key'] == first
    replied = json.loads(json.dumps(COMMENTS))
    replied['groups'][0]['comments'][0]['updated_at'] = '2026-12-12T09:30:00Z'
    assert items('deal_comments', replied)[0]['key'] != first
    reopened = json.loads(json.dumps(COMMENTS))
    reopened['groups'][0]['comments'][0]['status'] = 'in_review'
    assert items('deal_comments', reopened) == []               # not open any more: nothing waits on him here


def test_an_empty_assigned_view_is_no_rows_not_an_error():
    assert items('deal_comments', {'view': 'assigned', 'groups': [], 'counts': {}}) == []


def test_asks_put_to_him_carry_the_asker_the_question_and_the_deadline_and_his_own_are_left_out():
    got = items('deal_asks', ASKS)
    assert [i['key'].split(':')[1] for i in got] == ['a-1']
    it = got[0]
    assert it['from'] == 'Ines Calder' and it['due'] == '2026-12-19'
    assert it['subject'] == 'Which buyers have not seen the teaser yet? (Project Larkspur)'
    assert it['gist'] == 'Needed before Friday.' and it['direct'] is True
    again = json.loads(json.dumps(ASKS))
    again['items'][0]['status'] = 'answered'
    assert items('deal_asks', again)[0]['key'] != it['key']
    assert items('deal_asks', {'items': [], 'counts': {}}) == []


def test_reviews_waiting_on_him_are_items_and_what_he_submitted_or_others_review_is_not():
    got = items('deal_reviews', REVIEWS)
    assert [i['key'].split(':')[1] for i in got] == ['r-1', 'p-1']
    work, pref = got
    assert work['from'] == 'Ines Calder' and work['subject'] == 'Retitle slide 12 to the new headline (Project Larkspur)'
    assert work['gist'] == 'Retitle slide 12 to the new headline' and work['when'] == '2026-12-15T04:22:16Z'
    assert pref['from'] == 'Ines Calder' and pref['title'] == 'Show net debt beside every bridge'
    decided = json.loads(json.dumps(REVIEWS))
    decided['work'][0]['status'] = 'approved'
    assert [i['key'].split(':')[1] for i in items('deal_reviews', decided)] == ['p-1']


def test_his_own_actions_are_never_items_and_an_unknown_caller_lets_nothing_through():
    mine = {'items': [{**ASKS['items'][1]}]}
    assert items('deal_asks', mine) == []
    for name, data in (('deal_comments', COMMENTS), ('deal_asks', ASKS), ('deal_reviews', REVIEWS)):
        with pytest.raises(ValueError):
            items(name, data, me=frozenset())


def test_the_fetchers_read_the_identity_once_then_only_the_source_tool(monkeypatch):
    feedspecs._SELF.clear()
    calls = []

    async def call(tool, args):
        calls.append((tool, args))
        return json.dumps(IDENTITY if tool.endswith('get_identity') else ASKS)
    monkeypatch.setattr(feeds, 'call', call)
    spec = SPECS['deal_asks']
    got = asyncio.run(feedspecs.fetcher(spec)(NOW))
    asyncio.run(feedspecs.fetcher(spec)(NOW + 300))
    assert [i['key'].split(':')[1] for i in got] == ['a-1']
    names = [t for t, _ in calls]
    assert names == [f'mcp__{SERVER}__get_identity', f'mcp__{SERVER}__my_work', f'mcp__{SERVER}__my_work']
    assert calls[1][1] == {'kind': 'ask', 'limit': 50}
    feedspecs._SELF.clear()


def test_a_caller_that_cannot_be_told_fails_the_poll_and_reads_nothing_else(monkeypatch):
    feedspecs._SELF.clear()
    calls = []

    async def call(tool, args):
        calls.append(tool)
        return json.dumps({'name': 'no id here'})
    monkeypatch.setattr(feeds, 'call', call)
    with pytest.raises(ValueError):
        asyncio.run(feedspecs.fetcher(SPECS['deal_reviews'])(NOW))
    assert calls == [f'mcp__{SERVER}__get_identity', f'mcp__{SERVER}__list_users']     # asked, and nobody has that name
    feedspecs._SELF.clear()


def _named_only(people):
    """A connection whose identity read names the caller without an id; `people` is its list of people."""
    calls = []

    async def call(tool, args):
        calls.append(tool)
        if tool.endswith('get_identity'):
            return json.dumps({'name': 'Robin  Vale', 'role': 'md', 'permissions': {}})
        if tool.endswith('list_users'):
            return json.dumps({'users': people, 'permissions': [{'key': 'can_ask', 'label': 'Ask'}], 'pending_count': 0})
        return json.dumps(ASKS)
    return calls, call


def test_a_caller_named_without_an_id_is_found_by_name_among_the_people_of_the_connection(monkeypatch):
    feedspecs._SELF.clear()
    calls, call = _named_only([{'id': OTHER, 'name': 'Ines Calder', 'active': True},
                               {'id': ME, 'name': 'robin vale', 'active': True}])
    monkeypatch.setattr(feeds, 'call', call)
    spec = SPECS['deal_asks']
    got = asyncio.run(feedspecs.fetcher(spec)(NOW))
    asyncio.run(feedspecs.fetcher(spec)(NOW + 300))
    assert [i['key'].split(':')[1] for i in got] == ['a-1']                # his own question is still left out
    assert calls == [f'mcp__{SERVER}__get_identity', f'mcp__{SERVER}__list_users',
                     f'mcp__{SERVER}__my_work', f'mcp__{SERVER}__my_work']  # the people are read once an hour too
    assert f'mcp__{SERVER}__list_users' in feeds.READ_TOOLS
    assert all(not feedspecs.WRITE_WORD.search(s.people_tool) for s in SPECS.values())
    feedspecs._SELF.clear()


@pytest.mark.parametrize('people', [
    [{'id': 'u-1', 'name': 'Robin Vale'}, {'id': 'u-2', 'name': 'Robin Vale'}],      # two people with his name
    [{'id': 'u-1', 'name': 'Robin Valence'}],                                        # a longer name is not his
    [{'id': '', 'name': 'Robin Vale'}],                                              # his name, no id
    'not a list',
])
def test_a_name_that_does_not_settle_on_one_person_leaves_the_caller_unknown(monkeypatch, people):
    feedspecs._SELF.clear()
    calls, call = _named_only(people)
    monkeypatch.setattr(feeds, 'call', call)
    with pytest.raises(ValueError):
        asyncio.run(feedspecs.fetcher(SPECS['deal_comments'])(NOW))
    assert calls == [f'mcp__{SERVER}__get_identity', f'mcp__{SERVER}__list_users']   # and nothing else is read
    feedspecs._SELF.clear()


def test_a_connection_that_is_not_there_is_not_set_up_and_never_polled(monkeypatch):
    from inkbox_claude.gate import scopes
    spec = SPECS['deal_asks']
    monkeypatch.setattr(scopes, 'available_systems', lambda: list(spec.systems))
    monkeypatch.setattr(feeds, 'configured_servers', lambda: {})
    assert not set(SPECS) & {s.name for s in feeds.registry()}
    monkeypatch.setattr(feeds, 'configured_servers', lambda: {SERVER: {'type': 'http'}})
    assert set(SPECS) <= {s.name for s in feeds.registry()}
    monkeypatch.setattr(scopes, 'available_systems', lambda: [])
    assert not set(SPECS) & {s.name for s in feeds.registry()}


@pytest.mark.parametrize('name,data', [('deal_tasks', TASKS), ('deal_comments', COMMENTS),
                                       ('deal_asks', ASKS), ('deal_reviews', REVIEWS)])
def test_the_facts_the_deciding_step_reads_name_who_what_when_and_ask_him_directly(tmp_path, name, data):
    store = Store(str(tmp_path / 'facts.db'))
    try:
        got = items(name, data)
        facts = asyncio.run(eventfacts.arriving_items(store, name, got))
        assert set(facts) == {i['key'] for i in got}
        for it in got:
            f = facts[it['key']]
            assert f['source'] == name
            assert f['from'] and f['from'] != 'An update'
            assert f['subject'] and f['subject'] == (it.get('subject') or it['title']) and f['says'] and len(f['says']) <= 400
            assert f['when'] and f['asks_owner_directly'] is True
        if name == 'deal_asks':
            assert facts[got[0]['key']]['deadline'] == '2026-12-19'
    finally:
        store._db.close()


def test_what_a_comment_says_is_cut_to_the_same_limit_as_mail():
    long = json.loads(json.dumps(COMMENTS))
    long['groups'][0]['comments'][0]['quote'] = 'word ' * 500
    assert len(items('deal_comments', long)[0]['gist']) <= 400


# --- meeting notes filed in the application (deal_meetings) ----------------------------------------------------------
import time  # noqa: E402

from inkbox_claude import instance  # noqa: E402
from inkbox_claude.gate import arrive, meetingnotes, suggestions  # noqa: E402

MEET = feedspecs.by_name()['deal_meetings']
HELD = '2026-12-16T18:00:00Z'
HELD_EPOCH = feedspecs.epoch(HELD)

SUMMARY = """Discussed the revised cap table and the buyer list.

## Key points
- Cap table now ties out
- Two buyers dropped

## Next Steps
- Robin to send the revised teaser to the sponsors
- Ines to update the buyer list
- **Sam:** book the data room walkthrough

## Open questions
- Who owns the NDA tracker?
"""


def day(events):
    return {'date': '2026-12-16', 'view': 'day', 'calendar': {'status': 'synced', 'events': events}, 'upcoming': []}


def event(eid='ev-1', title='Larkspur sponsor call', notes=1, **kw):
    return {'id': eid, 'title': title, 'notes_count': notes, 'start': HELD, 'private': False,
            'attendees': [{'name': 'Ines Calder'}, {'name': 'Sam Okafor'}], 'deal': {'name': 'Project Larkspur'}, **kw}


def filed(summary=SUMMARY, nid='n-100', updated='2026-12-16T19:00:00Z', title='Larkspur sponsor call'):
    return {'status': 'connected', 'note_takers': [], 'notes': [
        {'note': {'id': nid, 'title': title, 'summary': summary, 'updated_at': updated, 'source': 'granola'},
         'deal': {'name': 'Project Larkspur'}, 'people': [{'name': 'Ines Calder'}, {'name': 'Sam Okafor'}]}]}


def meet(summary=SUMMARY, **kw):
    return feedspecs.meeting_items([day([event()])], {'ev-1': filed(summary, **kw)}, NOW)


@pytest.mark.parametrize('heading', ['## Next steps', '### Action items', '**Action Items**', '__Actions__', 'Next Steps:',
                                     '## Follow ups', '# Follow-ups', '**To dos**', '## To-Dos', '## TODOs', '## NEXT STEPS!'])
def test_next_steps_are_found_under_each_heading_form_and_stop_at_the_next_heading(heading):
    text = f'Intro line\n\n{heading}\n\n- First thing\n* Second thing\n3. Third thing\n- [ ] Fourth\n\n## Notes\n- not a step'
    assert meetingnotes.next_steps(text) == ['First thing', 'Second thing', 'Third thing', 'Fourth']


def test_next_steps_stop_at_a_blank_line_gap_and_an_absent_section_is_empty():
    assert meetingnotes.next_steps('## Next steps\nCall Dana\nSend deck\n\nUnrelated closing line') == ['Call Dana', 'Send deck']
    assert meetingnotes.next_steps('## Key points\n- nothing to do here\nNext steps are unclear') == []
    assert meetingnotes.next_steps('') == []
    assert meetingnotes.next_steps('## Next steps\n') == []


def test_next_steps_lines_are_capped_in_number_and_length():
    long = '## Next steps\n' + '\n'.join(f'- step {i} ' + 'x' * 300 for i in range(20))
    got = meetingnotes.next_steps(long)
    assert len(got) == 12 and all(len(x) <= 200 for x in got) and got[0].startswith('step 0 xxx')


def test_a_filed_note_is_an_item_keyed_by_its_id_with_who_what_and_when():
    got = meet()
    assert len(got) == 1
    it = got[0]
    assert it['key'].startswith('deal_meetings:n-100:') and it['title'] == 'Larkspur sponsor call'
    assert it['when'] == HELD and it['subject'] == 'Larkspur sponsor call (Project Larkspur)'
    assert it['attendees'] == ['Ines Calder', 'Sam Okafor']
    assert it['next_steps'] == ['Robin to send the revised teaser to the sponsors', 'Ines to update the buyer list',
                                'Sam: book the data room walkthrough']
    assert it['gist'].startswith('Discussed the revised cap table')


def test_a_changed_summary_makes_the_note_new_again_and_an_unchanged_one_is_not():
    first = meet()[0]['key']
    assert meet()[0]['key'] == first
    assert meet(SUMMARY + '\n- Added later')[0]['key'] != first
    assert meet(updated='2026-12-16T21:00:00Z')[0]['key'] != first      # an updated time moves it too


def test_a_private_meeting_and_a_patient_note_are_left_out(monkeypatch):
    monkeypatch.setenv('ACCOUNT_LEDGER_EXCLUDE', 'patient|clinic')
    assert feedspecs.meeting_items([day([event(private=True)])], {'ev-1': filed()}, NOW) == []
    assert meet('Follow-up with the clinic about a patient chart\n\n## Next steps\n- Send it') == []
    assert len(meet()) == 1


def facts_for(store, it, first='Robin', full='Robin Marlow', mp=None):
    mp.setattr(suggestions, '_OWNER_FIRST', first)
    mp.setattr(instance, 'OWNER_NAME', full)
    return asyncio.run(eventfacts.arriving_items(store, 'deal_meetings', [it]))[it['key']]


def test_the_facts_of_a_filed_note_hold_subject_when_attendees_says_and_next_steps(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'm.db'))
    try:
        it = meet()[0]
        f = facts_for(store, it, mp=monkeypatch)
        assert f['subject'] == 'Larkspur sponsor call (Project Larkspur)' and f['when'] == HELD
        assert f['attendees'] == ['Ines Calder', 'Sam Okafor'] and f['says'].startswith('Discussed the revised cap table')
        assert f['next_steps'][0] == 'Robin to send the revised teaser to the sponsors' and len(f['next_steps']) == 3
        assert f['asks_owner_directly'] is True                     # a next step names him
        assert 'same_as' not in f
        other = meet(SUMMARY.replace('Robin to send', 'Tom to send'))[0]
        assert facts_for(store, other, mp=monkeypatch)['asks_owner_directly'] is False
        assert facts_for(store, meet('Quick sync.\n\n## Next steps\n- You to confirm the date')[0], mp=monkeypatch)[
            'asks_owner_directly'] is True
        none = facts_for(store, meet('Quick sync only')[0], mp=monkeypatch)
        assert none['next_steps'] == [] and none['asks_owner_directly'] is False
        # Changed with the own-next-steps rule: a line is his only when it starts with his name (the full name counts),
        # so "Marlow, Robin to ..." no longer names him; "Robin Marlow to ..." does.
        assert facts_for(store, meet(SUMMARY.replace('Robin to', 'Robin Marlow to'))[0], first='Robin', full='Robin Marlow',
                         mp=monkeypatch)['asks_owner_directly'] is True
        assert facts_for(store, meet(SUMMARY.replace('Robin to', 'Marlow, Robin to'))[0], first='Robin', full='Robin Marlow',
                         mp=monkeypatch)['asks_owner_directly'] is False
    finally:
        store._db.close()


def test_a_filed_note_is_routed_as_suggested_without_asking_jev():
    async def jev(*a, **k):
        raise AssertionError('Jev must not be asked about a meeting note')
    for source in ('meetings', 'deal_meetings'):
        r = asyncio.run(arrive.route_item({'source': source, 'subject': 'x', 'says': 'y'}, jev=jev, source=source))
        assert (r['route'], r['by'], r['why']) == ('suggested', 'rule', 'a meeting note')
    assert meetingnotes.is_note_source('meetings') and meetingnotes.is_note_source('deal_meetings')
    assert not meetingnotes.is_note_source('deal_tasks') and not meetingnotes.is_note_source('crm_tasks')


def store_note(store, title='Larkspur sponsor call', held=HELD_EPOCH, summary='Short summary.', first_seen=None, nid='g-1'):
    meetingnotes.upsert(store, {'note_id': nid, 'title': title, 'held_at': held, 'ends_at': None, 'attendees': ['Ines Calder'],
                                'summary': summary, 'private_notes': '', 'context': '', 'url': '', 'remote_updated': 'a',
                                'transcript': None}, time.time() if first_seen is None else first_seen)


def test_a_note_already_stored_from_his_own_notes_is_the_same_meeting_and_passes_as_seen(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'd.db'))
    try:
        store_note(store, title='larkspur  SPONSOR call!', held=HELD_EPOCH + 600, summary='## Next steps\n- Send teaser')
        it = meet()[0]
        f = facts_for(store, it, mp=monkeypatch)
        assert f['same_as'] == 'meetings:meetings:g-1' and f['same_as_had_next_steps'] is True
        r = asyncio.run(arrive.route_item(f, source='deal_meetings'))
        assert (r['route'], r['by']) == ('ignore', 'rule')
        # this copy has next steps and the stored one had none: it is not passed as seen
        store._db.execute('DELETE FROM meeting_notes')
        store._db.commit()
        store_note(store, held=HELD_EPOCH + 600, summary='A summary with no steps.')
        f = facts_for(store, it, mp=monkeypatch)
        assert f['same_as'] and f['same_as_had_next_steps'] is False and f['next_steps']
        assert asyncio.run(arrive.route_item(f, source='deal_meetings'))['route'] == 'suggested'
        # neither copy has next steps: passed as seen
        f = facts_for(store, meet('Quick sync only')[0], mp=monkeypatch)
        assert f['same_as'] and asyncio.run(arrive.route_item(f, source='deal_meetings'))['route'] == 'ignore'
    finally:
        store._db.close()


def test_a_different_title_a_different_time_or_an_old_stored_note_is_not_the_same_meeting(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'e.db'))
    try:
        it = meet()[0]
        meetingnotes.ensure(store)
        for kw in ({'title': 'Another meeting entirely'}, {'held': HELD_EPOCH + 3 * 3600},
                   {'first_seen': time.time() - 2 * 86400}):
            store._db.execute('DELETE FROM meeting_notes')
            store._db.commit()
            store_note(store, **kw)
            assert 'same_as' not in facts_for(store, it, mp=monkeypatch)
    finally:
        store._db.close()


def test_the_fetcher_reads_three_calendar_days_then_only_meetings_that_have_notes(monkeypatch):
    calls = []
    now = feedspecs.epoch('2026-12-17T20:00:00Z')

    async def call(tool, args):
        calls.append((tool.rsplit('__', 1)[-1], args))
        if tool.endswith('calendar_day'):
            if args['date'] == '2026-12-16':
                return json.dumps(day([event('ev-1'), event('ev-2', notes=0), event('ev-3', notes=2, private=True),
                                       event('ev-4', title='Unreadable')]))
            return json.dumps(day([]))
        if args['event'] == 'ev-4':
            raise ValueError('source reported an error')
        return json.dumps(filed())
    monkeypatch.setattr(feeds, 'call', call)
    got = asyncio.run(feedspecs.fetcher(MEET)(now))
    assert [c for c in calls if c[0] == 'calendar_day'] == [
        ('calendar_day', {'date': d}) for d in ('2026-12-17', '2026-12-16', '2026-12-15')]
    assert [c for c in calls if c[0] == 'meeting_notes'] == [('meeting_notes', {'event': 'ev-1'}), ('meeting_notes', {'event': 'ev-4'})]
    assert [i['key'].split(':')[1] for i in got] == ['n-100']


def test_a_calendar_answer_that_is_not_a_calendar_fails_the_poll(monkeypatch):
    async def call(tool, args):
        return json.dumps({'error': 'no'})
    monkeypatch.setattr(feeds, 'call', call)
    with pytest.raises(ValueError):
        asyncio.run(feedspecs.fetcher(MEET)(NOW))


def test_the_meeting_source_is_a_read_only_meetings_source_on_the_private_connection():
    assert MEET.group == 'Meetings' and MEET.interval == 600 and MEET.server == SERVER and MEET.systems == ('cobalt_desk',)
    for tool in (MEET.tool, *MEET.extra_tools):
        assert not feedspecs.WRITE_WORD.search(tool) and f'mcp__{SERVER}__{tool}' in feeds.READ_TOOLS
    assert ('deal_meetings', 'Deal-team meeting notes', 'Meetings', 'notes', SERVER) in feedspecs.catalog()
    assert 'deal_meetings' in feeds.SOURCES
    bad = feedspecs.Spec('x', 'X', 'Meetings', 'notes', SERVER, 'calendar_day', extra_tools=('save_note',))
    assert not feedspecs.spec_available(bad, set(), {SERVER: {}})
