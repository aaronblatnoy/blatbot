"""The console's memory-graph read model, over an invented graph answered by a fake Neo4j."""
import asyncio
import re

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude.console import memgraph, routes


@pytest.fixture(autouse=True)
def graph_env(monkeypatch):
    monkeypatch.setenv('MEMORY_GRAPH_URL', 'http://neo4j.invalid:7474')
    monkeypatch.setenv('MEMORY_GRAPH_PASSWORD', 'x')
    monkeypatch.setenv('MEMORY_GRAPH_GROUP', 'g1')
    memgraph._cache.clear()


def fake(monkeypatch, answers):
    """Each query is answered by name; the parameters it was sent are kept for the asserts."""
    sent = []

    def run(statement, params, *, retry=True):
        assert statement in memgraph.ALL_QUERIES
        name = next(n for n in dir(memgraph) if n.startswith('Q_') and getattr(memgraph, n) is statement)
        sent.append((name, params))
        out = answers[name]
        return out(params) if callable(out) else out
    monkeypatch.setattr(memgraph, '_run', run)
    return sent


def test_every_query_only_reads():
    for q in memgraph.ALL_QUERIES:
        assert not re.search(r'\b(CREATE|MERGE|SET|DELETE|REMOVE|DROP|CALL|LOAD|FOREACH)\b', q, re.I), q
        assert 'BrainKey' not in q


def test_run_refuses_a_statement_that_is_not_a_known_query():
    with pytest.raises(memgraph.GraphError):
        memgraph._run('MATCH (n) DETACH DELETE n', {})


@pytest.mark.parametrize('name,hints,kind', [
    ('Dana Whitfield', None, 'person'),
    ('Acme Capital', None, 'org'),
    ('+1 555 010 0100', None, 'contact'),
    ('dana@example.org', None, 'contact'),
    ('@example_bot', None, 'agent'),
    ('Example Team Chat', None, 'chat'),
    ('quarterly planning', None, 'topic'),
    ('Dana', {'person_out': 2}, 'person'),
    ('calendar', {'person_out': 2}, 'topic'),
    ('Acme', {'org_in': 3, 'person_out': 0}, 'org'),
])
def test_classify(name, hints, kind):
    assert memgraph.classify(name, hints) == kind


def test_patient_text_is_withheld_and_credentials_masked():
    assert memgraph.clean_fact('The patient was billed twice') == (memgraph.WITHHELD, True)
    text, hidden = memgraph.clean_fact('Uses token=abcdef123456 for the export')
    assert not hidden and 'abcdef123456' not in text and '[masked]' in text
    assert memgraph.name_blocked('Example Dermatology Billing')


GRAPH = {
    'Q_TOP': [{'id': 'a', 'name': 'Dana Whitfield', 'd': 9, 'seen': '2026-12-01T00:00:00Z'},
              {'id': 'b', 'name': 'Acme Capital', 'd': 5, 'seen': '2026-11-01T00:00:00Z'},
              {'id': 'c', 'name': 'Patient Billing Desk', 'd': 2, 'seen': ''}],
    'Q_HINTS': [{'id': 'a', 'rel': 'WORKS_AT', 'out': True, 'c': 3}],
    'Q_LINKS': [{'s': 'a', 't': 'b', 'c': 3, 'rels': ['WORKS_AT'], 'live': 2, 'seen': '2026-12-01T00:00:00Z'}],
    'Q_TOTALS': [{'nodes': 40, 'facts': 90}],
}


def test_overview_has_typed_nodes_links_and_totals_and_drops_blocked_names(monkeypatch):
    sent = fake(monkeypatch, GRAPH)
    view = memgraph.overview(100)
    assert [n['name'] for n in view['nodes']] == ['Dana Whitfield', 'Acme Capital']
    assert [n['type'] for n in view['nodes']] == ['person', 'org']
    assert view['links'] == [{'s': 'a', 't': 'b', 'n': 3, 'live': 2, 'rel': ['WORKS_AT'], 'seen': '2026-12-01T00:00:00Z'}]
    assert view['total'] == {'nodes': 40, 'facts': 90}
    assert dict(sent)['Q_TOP'] == {'g': 'g1', 'limit': 100}
    memgraph.overview(100)                      # the second ask is served from the cache
    assert [n for n, _ in sent].count('Q_TOP') == 1


def test_facts_come_with_source_channel_and_hide_what_a_run_would_refuse(monkeypatch):
    fake(monkeypatch, {
        'Q_ONE': [{'id': 'a', 'name': 'Dana Whitfield'}],
        'Q_HINTS': [],
        'Q_FACTS': [
            {'id': 'f1', 'rel': 'WORKS_AT', 'fact': 'Dana works at Acme.', 'valid': '2026-12-01T00:00:00Z',
             'invalid': None, 'created': '2026-12-02T00:00:00Z', 'eps': ['e1'], 'out': True, 'other_id': 'b', 'other': 'Acme'},
            {'id': 'f2', 'rel': 'ASKED', 'fact': 'Dana asked about the patient chart.', 'valid': None, 'invalid': None,
             'created': '', 'eps': ['e1'], 'out': True, 'other_id': 'x', 'other': 'Chart'},
        ],
        'Q_EPISODES': [{'id': 'e1', 'name': 'msg-12', 'descr': 'Example conversation, chat tg:-1, over telegram', 'at': '2026-12-01'}],
    })
    out = memgraph.facts('a')
    assert out['name'] == 'Dana Whitfield' and out['withheld'] == 1
    assert len(out['facts']) == 1
    fact = out['facts'][0]
    assert fact['fact'] == 'Dana works at Acme.' and fact['source'] == {'channel': 'telegram', 'at': '2026-12-01'}
    assert 'tg:-1' not in str(out)              # chat ids stay on the server


def test_unknown_entity_is_a_key_error(monkeypatch):
    fake(monkeypatch, {'Q_ONE': []})
    with pytest.raises(KeyError):
        memgraph.facts('missing')
    with pytest.raises(KeyError):
        memgraph.neighbours('missing')


def test_neighbours_include_the_centre_first(monkeypatch):
    sent = fake(monkeypatch, {
        'Q_ONE': [{'id': 'a', 'name': 'Dana Whitfield'}],
        'Q_NEIGHBOURS': [{'id': 'b'}],
        'Q_NODES': lambda p: [{'id': i, 'name': {'a': 'Dana Whitfield', 'b': 'Acme Capital'}[i], 'd': 3, 'seen': ''} for i in p['ids']],
        'Q_HINTS': [], 'Q_LINKS': [],
    })
    view = memgraph.neighbours('a', 10)
    assert view['center'] == 'a' and [n['id'] for n in view['nodes']] == ['a', 'b']
    assert dict(sent)['Q_NODES']['ids'] == ['a', 'b']


def test_search_needs_two_characters(monkeypatch):
    fake(monkeypatch, {})
    assert memgraph.search('a') == {'results': []}


def test_routes_answer_and_a_bot_without_a_graph_is_a_503(monkeypatch):
    fake(monkeypatch, GRAPH)

    async def go():
        app = web.Application()
        app.router.add_get('/g', routes.get_memory_graph)
        app.router.add_get('/f', routes.get_memory_graph_facts)
        async with TestClient(TestServer(app)) as client:
            ok = await client.get('/g?limit=100')
            assert ok.status == 200 and len((await ok.json())['nodes']) == 2
            monkeypatch.delenv('MEMORY_GRAPH_URL')
            gone = await client.get('/g')
            assert gone.status == 503 and (await gone.json())['available'] is False
    asyncio.run(go())
