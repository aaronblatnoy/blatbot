"""Subject grants on long-term memory (gate/memtopics.py): a person granted `memory:topic:riverton_derm`
reads what Blatbot knows about Riverton Derm and AdvancedMD from any chat, and nothing else beyond their
own chats; patient-looking and credential-looking facts never reach them; the owner is unchanged.

The fact shapes below are modelled on real facts in Blatbot's graph, with every name, number and
address replaced by an invented one."""

import asyncio

from inkbox_claude.gate import accesscmd, graphmem, hosttools, memtopics
from tests.test_graphmem import _people_store

GRANT = "memory:topic:riverton_derm"

# Message id -> chat it was said in. Chat "owner" is Robin's own; "im-ann" is Ann's.
CHATS = {1: "owner", 2: "owner", 3: "owner", 4: "owner", 5: "owner", 6: "owner", 7: "owner",
         8: "owner", 9: "owner", 10: "im-ann", 11: "owner", 12: "owner"}

FACTS = [
    {"fact": "The AdvancedMD gateway on night-owl has been intermittently unreachable, most recently on December 4.",
     "episodes": ["msg-1"]},
    {"fact": "advancedmd-gateway is part of the riverton-derm GitHub organization.", "episodes": ["msg-2"]},
    {"fact": "Elmwood has 3 patients confirmed with future scheduled appointments in AdvancedMD.",
     "episodes": ["msg-3"]},
    {"fact": "The Riverton Derm fax tagger labels incoming faxes in the practice inbox.", "episodes": ["msg-4"]},
    # On the subject but withheld: patient information.
    {"fact": "Patient Jane Roe was checked against AdvancedMD for the Elmwood office.", "episodes": ["msg-5"]},
    {"fact": "In AdvancedMD, Lee Dunn's appointment on 03/14/1961 had no phone.", "episodes": ["msg-6"]},
    {"fact": "AdvancedMD member id 448812931 failed the eligibility check.", "episodes": ["msg-7"]},
    # On the subject but withheld: credentials and sign-in.
    {"fact": "The Riverton Derm ChatGPT app has both a Client ID and Client Secret.", "episodes": ["msg-8"]},
    {"fact": "To log in to the AdvancedMD portal use the office username and the emailed code.",
     "episodes": ["msg-9"]},
    # Ann's own chat: hers whatever the subject.
    {"fact": "Ann asked for the dinner booking on Friday.", "episodes": ["msg-10"]},
    # Off the subject.
    {"fact": "Cobalt Command ranks pension funds by transition probability.", "episodes": ["msg-11"]},
    {"fact": "Robin is from Riverton and likes The Glass Knife on Riverton Ave.", "episodes": ["msg-12"]},
]


def _graph(monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {
        "facts": [dict(f, group_id="blatbot") for f in FACTS]})
    graphmem.set_chat_lookup(lambda ids: {i: CHATS[i] for i in ids if i in CHATS})
    graphmem.set_retired_lookup(None)


def _facts(query, groups, approver=False):
    return [f["fact"] for f in graphmem.search(query, "im-ann", approver, max_facts=40, groups=groups)]


def _ann_groups(store, grant=True):
    if grant:
        store.set_role("riverton derm memory", [GRANT])
        store.update_person(store.resolve_handles(["+12015550111"])["person_id"], role="riverton derm memory")
    return graphmem.readable_groups(store, "im-ann", is_approver=False, is_group=False, handles=["+12015550111"])


def test_grant_is_a_well_formed_memory_entry_held_on_the_person(tmp_path):
    assert graphmem.valid_memory_grant(GRANT)
    assert not graphmem.valid_memory_grant("memory:topic:cobalt")
    assert not graphmem.valid_memory_grant("memory:topic:")
    store, _, _ = _people_store(tmp_path)
    groups = _ann_groups(store)
    who = store.resolve_handles(["+12015550111"])
    assert who["memory"] == [GRANT] and who["scopes"] == []   # never a tool scope
    assert "topic:riverton_derm" in groups and "blatbot_owner" not in groups
    assert memtopics.subjects_in(groups) == ["riverton_derm"]


def test_granted_person_inside_the_subject(monkeypatch, tmp_path):
    store, _, _ = _people_store(tmp_path)
    _graph(monkeypatch)      # after the store, which registers its own message lookup
    got = _facts("how is the AdvancedMD gateway doing", _ann_groups(store))
    assert FACTS[0]["fact"] in got and FACTS[1]["fact"] in got
    assert FACTS[2]["fact"] in got and FACTS[3]["fact"] in got
    assert FACTS[9]["fact"] in got                      # her own chat, as before
    graphmem.set_chat_lookup(None)


def test_granted_person_outside_the_subject(monkeypatch, tmp_path):
    store, _, _ = _people_store(tmp_path)
    _graph(monkeypatch)      # after the store, which registers its own message lookup
    got = _facts("what is Cobalt working on", _ann_groups(store))
    assert FACTS[10]["fact"] not in got and FACTS[11]["fact"] not in got
    # A fact that only says "Riverton" is not on the subject.
    assert not memtopics.subject_fact(FACTS[11]["fact"], "riverton_derm")
    # Nothing on the subject recalled: the turn says plainly it is outside what she may ask.
    block = graphmem.block([], ["blatbot_im-ann", "topic:riverton_derm"])
    assert "outside what they can ask you about" in block
    # The graph answers a Cobalt question with Cobalt facts: none of them reach her, and she is told why.
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {
        "facts": [dict(f, group_id="blatbot") for f in FACTS[10:]]})
    out = hosttools.memory_search({"query": "Cobalt pension funds"}, ["blatbot_im-ann", "topic:riverton_derm"])
    assert "Cobalt" not in out.split("Outside")[0].replace("'Cobalt pension funds'", "")
    assert "Outside what this person may ask about" in out
    graphmem.set_chat_lookup(None)


def test_ungranted_person_gets_only_their_own_chat(monkeypatch, tmp_path):
    store, _, _ = _people_store(tmp_path)
    _graph(monkeypatch)      # after the store, which registers its own message lookup
    groups = _ann_groups(store, grant=False)
    assert memtopics.subjects_in(groups) == []
    assert _facts("AdvancedMD gateway", groups) == [FACTS[9]["fact"]]
    assert "outside what" not in graphmem.block([], groups)
    graphmem.set_chat_lookup(None)


def test_patient_looking_facts_are_withheld_even_on_the_subject(monkeypatch, tmp_path):
    store, _, _ = _people_store(tmp_path)
    _graph(monkeypatch)      # after the store, which registers its own message lookup
    got = _facts("AdvancedMD Elmwood check", _ann_groups(store))
    for f in FACTS[4:7]:
        assert memtopics.subject_fact(f["fact"], "riverton_derm") and f["fact"] not in got
    # A question fishing for a patient gets no subject facts at all.
    assert set(_facts("which patients did AdvancedMD show", _ann_groups(store))) == {FACTS[9]["fact"]}
    graphmem.set_chat_lookup(None)


def test_credential_looking_facts_are_withheld(monkeypatch, tmp_path):
    store, _, _ = _people_store(tmp_path)
    _graph(monkeypatch)      # after the store, which registers its own message lookup
    got = _facts("Riverton Derm ChatGPT app", _ann_groups(store))
    assert FACTS[7]["fact"] not in got and FACTS[8]["fact"] not in got
    assert set(_facts("what is the AdvancedMD password", _ann_groups(store))) == {FACTS[9]["fact"]}
    assert memtopics.withheld("key sk-ant-abcdefghijklmnop1234 for the AdvancedMD gateway")
    graphmem.set_chat_lookup(None)


def test_owner_unchanged(monkeypatch, tmp_path):
    _graph(monkeypatch)
    assert len(_facts("anything", None, approver=True)) == len(FACTS)
    assert graphmem.block([], None) == ""
    graphmem.set_chat_lookup(None)


def test_subject_facts_need_a_confirmed_origin(monkeypatch, tmp_path):
    # Where an item was said cannot be confirmed (gate/memorigin.py): a fact whose only sources are such items is the
    # owner's alone, whatever the reader holds, a subject grant included.
    _graph(monkeypatch)
    graphmem.set_chat_lookup(None)
    assert _facts("AdvancedMD gateway", ["blatbot_im-ann", "topic:riverton_derm"]) == []
    assert _facts("AdvancedMD gateway", ["blatbot_im-ann"]) == []
    assert FACTS[0]["fact"] in _facts("AdvancedMD gateway", None, approver=True)


def test_owner_grants_and_takes_it_away_from_chat(tmp_path):
    store, _, _ = _people_store(tmp_path)
    m = accesscmd.match("let Ann read Riverton Derm memory", store)
    assert m and m["action"] == "grant"
    line = accesscmd.change_abilities(store, "Ann", m["abilities"], True)
    assert "Riverton Derm and AdvancedMD" in line
    assert store.resolve_handles(["+12015550111"])["memory"] == [GRANT]
    assert store.resolve_handles(["+12015550111"])["scopes"] == []     # no tool scope came with it
    m = accesscmd.match("take Ann's Riverton Derm memory away", store)
    assert m and m["action"] == "revoke"
    accesscmd.change_abilities(store, "Ann", m["abilities"], False)
    assert store.resolve_handles(["+12015550111"])["memory"] == []


def test_recall_block_for_a_subject_reader(monkeypatch, tmp_path):
    _graph(monkeypatch)
    groups = ["blatbot_im-ann", "topic:riverton_derm"]
    facts = asyncio.run(graphmem.recall_facts("AdvancedMD gateway", "im-ann", False, groups))
    block = graphmem.block(facts, groups)
    assert "AdvancedMD gateway" in block and "outside what" not in block
    graphmem.set_chat_lookup(None)
