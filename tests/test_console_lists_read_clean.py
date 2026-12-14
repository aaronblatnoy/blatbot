"""The console's lists read as words: no gateway marker in a stored message, no phone number as a graph label,
no cut name, and no label the file reader wrote at the front of a file's line. Every name, number and file here
is invented; the graph is a fake answered in memory."""
import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude import filestore, telegram as tg
from inkbox_claude.console import api, brain, memgraph, routes, workstreams
from inkbox_claude.gate import episodes as E
from inkbox_claude.gate.store import Store

BOLD_ON, BOLD_OFF = tg.BOLD
QUOTE_ON, QUOTE_OFF = tg.QUOTE_START, tg.QUOTE_END


def _marked(words):
    return f"{BOLD_ON}Venue{BOLD_OFF} {QUOTE_ON}{words}{QUOTE_OFF}"


def _no_marker(text):
    return not any(c in str(text) for c in E.gateway_marks())


# ---- 1. a stored message read by the console carries no gateway marker ---------------------------------------------------
def test_the_outbox_list_and_the_whole_texts_carry_no_marker(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    out = store.add_outbox("c1", "t", "telegram", _marked("The garden room holds forty."), {}, "reply")
    row = api.outbox_view(store)["rows"][0]
    assert row["preview"] == "Venue The garden room holds forty."
    assert api.message_texts(store, [], [out])["out"][str(out)] == "Venue The garden room holds forty."
    # what is stored is not changed
    assert any(not _no_marker(r["preview"]) for r in store.console_outbox(10))


def test_an_unmarked_text_reads_exactly_as_it_did(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.add_outbox("c1", "t", "telegram", "Sure.\n\nSecond paragraph.", {}, "reply")
    assert api.outbox_view(store)["rows"][0]["preview"] == "Sure.\n\nSecond paragraph."


def test_a_sessions_thread_and_a_notice_carry_no_marker_either(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    store.add_outbox("c1", "t", "telegram", _marked("a note kept for later"), {}, "notice")
    assert _no_marker(api.outbox_view(store)["rows"][0]["preview"])
    assert _no_marker(workstreams._clean(_marked("a note in a thread")))
    assert "a note in a thread" in workstreams._clean(_marked("a note in a thread"))


def test_an_approval_asks_whole_text_carries_no_marker(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    ask = store.add_outbox("c1", "t", "telegram", _marked("Send the agenda to Dana?"), {}, "approval")
    assert api.message_texts(store, [], [ask])["out"][str(ask)] == "Venue Send the agenda to Dana?"


# ---- 2. a graph name is a name, whole; a number is the name the store knows, else nothing --------------------------------
class _Contacts:
    def name_for_phone(self, number):
        return {"+15550100001": "Dana Whitfield"}.get(number.replace(" ", ""), "")


def _graph(monkeypatch, rows):
    monkeypatch.setenv('MEMORY_GRAPH_URL', 'http://neo4j.invalid:7474')
    monkeypatch.setenv('MEMORY_GRAPH_PASSWORD', 'x')
    monkeypatch.setenv('MEMORY_GRAPH_GROUP', 'g1')
    memgraph._cache.clear()

    def run(statement, params, *, retry=True):
        name = next(n for n in dir(memgraph) if n.startswith('Q_') and getattr(memgraph, n) is statement)
        return {'Q_TOP': rows, 'Q_HINTS': [], 'Q_LINKS': [], 'Q_TOTALS': [{'nodes': len(rows), 'facts': 1}]}[name]
    monkeypatch.setattr(memgraph, '_run', run)


LONG = ("a member of the group chat who asked about the venue for the Saturday dinner and then about "
        "the parking behind the hall and the hours the kitchen stays open that evening")


def test_a_node_name_is_never_cut_and_a_phone_name_is_the_known_name_or_none(monkeypatch):
    assert len(LONG) > 120
    _graph(monkeypatch, [
        {'id': 'a', 'name': LONG, 'd': 3, 'seen': ''},
        {'id': 'b', 'name': '+1 555 010 0001', 'd': 2, 'seen': ''},
        {'id': 'c', 'name': '+15550100002', 'd': 1, 'seen': ''},
        {'id': 'd', 'name': 'Acme Capital', 'd': 1, 'seen': ''},
    ])
    raw = memgraph.overview(100)
    assert [n['name'] for n in raw['nodes']][0] == LONG                         # the read keeps the whole name
    shown = api.graph_names(_Contacts(), raw)
    assert [n['name'] for n in shown['nodes']] == [LONG, 'Dana Whitfield', '', 'Acme Capital']
    assert [n['type'] for n in shown['nodes']][1:3] == ['contact', 'contact']   # an unnamed node keeps its place
    assert raw['nodes'][1]['name'] == '+1 555 010 0001'                         # the cached read is not changed
    assert '555' not in str(shown['nodes'])


def test_search_hits_and_a_facts_other_end_follow_the_same_rule():
    store = _Contacts()
    got = api.graph_names(store, {'results': [{'id': 'a', 'name': '+15550100001', 'facts': 2, 'type': 'contact'},
                                              {'id': 'b', 'name': '+15550100002', 'facts': 1, 'type': 'contact'}]})
    assert [r['name'] for r in got['results']] == ['Dana Whitfield']             # nothing to read, nothing offered
    facts = api.graph_names(store, {'id': 'a', 'name': '+15550100001', 'type': 'contact', 'withheld': 0, 'facts': [
        {'id': 'f', 'fact': 'Dana asked.', 'other': {'id': 'b', 'name': '+15550100002'}}]})
    assert facts['name'] == 'Dana Whitfield' and facts['facts'][0]['other']['name'] == ''


def test_the_graph_routes_name_the_nodes(monkeypatch):
    _graph(monkeypatch, [{'id': 'b', 'name': '+15550100001', 'd': 2, 'seen': ''},
                         {'id': 'c', 'name': '+15550100002', 'd': 1, 'seen': ''}])
    gateway = type('G', (), {'sessions': type('M', (), {'store': _Contacts()})()})()

    async def go():
        app = web.Application()
        app['console.gateway'] = gateway
        app.router.add_get('/g', routes.get_memory_graph)
        async with TestClient(TestServer(app)) as client:
            got = await (await client.get('/g?limit=100')).json()
            assert [n['name'] for n in got['nodes']] == ['Dana Whitfield', '']
    asyncio.run(go())


def test_the_nodes_of_an_episodes_facts_are_named_the_same_way():
    facts = [{'id': 'f', 'fact': 'Dana asked.', 'nodes': [{'id': 'b', 'name': '+15550100001'}, {'id': 'c', 'name': LONG}]}]
    got = brain._fact_names(_Contacts(), facts)
    assert [n['name'] for n in got[0]['nodes']] == ['Dana Whitfield', LONG]


# ---- 3. a file row's line is what the reader read out, without the reader's label ----------------------------------------
@pytest.fixture
def stored(tmp_path, monkeypatch):
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))

    def make(words, name="photo.png"):
        path = tmp_path / name
        path.write_bytes(b"x")
        stored_name = filestore.add(path=str(path), original_name=name, channel="imessage", chat_id="im-ann", chat="Ann",
                                    sender="Ann", at=1_765_000_000.0, content_type="image/png")
        filestore.save_text(stored_name, words)
        return stored_name
    return make


@pytest.mark.parametrize("words,line", [
    ("What it shows: A network graph of nodes joined by thin lines.\nText in it: none",
     "A network graph of nodes joined by thin lines."),
    ("**What it shows:** A table set for twelve.\nText in it: Menu", "A table set for twelve."),
    ("what it shows: a lowercase description\nText in it: none", "a lowercase description"),
    ("What it shows:\nA description on the next line.\nText in it: none", "A description on the next line."),
    ("Text in it: Open at nine\n", "Open at nine"),
    ("Text in it: none\nWhat it shows: A chart.", "A chart."),
    ("Page 1:\nWhat it shows: A diagram.\nText in it: none", "A diagram."),
    ("Slide 2:\nQuarterly plan", "Quarterly plan"),
    ("Sheet Budget for the whole spring season of events:\nrow one", "row one"),
    # words a person wrote are the file's own and stay as they were
    ("Call outline: open with the venue, then the budget", "Call outline: open with the venue, then the budget"),
    ("Notes: bring the chairs", "Notes: bring the chairs"),
    ("# Description\n\nA plain paragraph.", "A plain paragraph."),
    ("A plain first line.\nWhat it shows: later", "A plain first line."),
])
def test_a_file_line_has_no_label_the_reader_wrote(stored, words, line):
    assert E.file_line(stored(words)) == line


def test_a_reader_label_with_nothing_after_it_is_still_a_line_not_blank(stored):
    assert E.file_line(stored("What it shows:")) == "What it shows:"
