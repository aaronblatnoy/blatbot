"""A text the owner asked to keep word for word is an ordinary episode of the memory graph (text-<id>, ref t-<id>,
kind "text"), read under one rule (brainaccess.text_readable):

- the owner reads every one; a person reads one, and every fact learned from it, only while a role they hold has it
  shared (a group chat: a role it is bound to); a broad memory grant (memory:all) does not open one; any error gives
  nothing;
- memory_episodes gives it back byte for byte; the console's episode list and read and View as follow the same rule;
- the separate tool that found one (saved_text_find) and the console route that listed them are gone, and nothing a
  person reads calls one a "saved text".

Every person, role, chat and text here is invented; no graph, model or network is reached."""
from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web

from inkbox_claude.console import api as console_api, brain, routes
from inkbox_claude.gate import (brainaccess, brainreaders, cardtemplates, episodes as E, graphmem, hosttools,
                                jevagent, permhook, savedtexts, scopes as sc)
from inkbox_claude.gate.store import Store

T0 = 1_765_000_000.0
ROLE = "night shift"
TITLE = "Workshop door sign-in"
TEXT = "Workshop door\r\nUser: shift-lead\n\tPassword: Qx7-lantern-plum   \nPanel key: secret_TESTONLYpanel4242xyz\n\n"
MEMBER = "pat.member@example.org"
WIDE = "wes.wide@example.org"
OTHER = "sam.other@example.org"
SAVED = re.compile(r"saved\s+texts?", re.I)


@pytest.fixture(autouse=True)
def owner_name(monkeypatch, tmp_path):
    monkeypatch.setattr("inkbox_claude.instance.OWNER_NAME", "Robin Owner")
    monkeypatch.setenv("OWNER_NAME", "Robin Owner")
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.delenv("GRAPHITI_URL", raising=False)


@pytest.fixture
def world(tmp_path):
    s = Store(str(tmp_path / "gate.db"))
    owner = s.create_person(display="Robin Owner")
    s._ensure_settings()
    with s._lock:
        s._db.execute("INSERT INTO settings(name,value,updated_at) VALUES('commander_person_id',?,0)", (owner["id"],))
        s._db.commit()
    s.set_role(ROLE, [])
    s.set_role("wide", ["memory:all"])
    people = {}
    for name, handle, role in (("Pat Member", MEMBER, ROLE), ("Wes Wide", WIDE, "wide"), ("Sam Other", OTHER, "")):
        p = s.create_person(display=name, role=role)
        s.add_contact(p["id"], "email", handle)
        s.set_thread(handle, "idle", "email", {"sender": handle})
        people[handle] = p
    row = s.save_text(TITLE, TEXT, now=T0)
    s.save_text("Unrelated bio", "A short bio about gardening.", now=T0 + 10)
    brainreaders.clear_cache()
    brainaccess.clear_cache()
    yield SimpleNamespace(store=s, row=row, ref=f"t-{row['id']}", name=f"text-{row['id']}", people=people)
    graphmem.set_chat_lookup(None)
    brainaccess.set_text_shares_lookup(None)
    brainreaders.clear_cache()


def groups(w, handle):
    return graphmem.readable_groups(w.store, handle, is_approver=False, is_group=False, handles=[handle])


def share(w, on=True):
    w.store.share_text(w.row["id"], ROLE, share=on, by="test")


# ---- the episode itself ----------------------------------------------------------------------------------------------
def test_the_owner_reads_it_whole_as_an_episode_of_its_own_kind(world):
    ep = E.get(world.store, world.ref)
    assert ep["kind"] == "text" and ep["id"] == world.ref and ep["graph"] == world.name
    assert ep["text"] == TEXT and ep["subject"] == TITLE and ep["line"] == TITLE and ep["withheld"] is False
    assert ep["who"]["role"] == "owner" and ep["at"] == T0
    assert E.get(world.store, world.name)["id"] == world.ref                    # the graph's name opens it too
    assert E.parse_ref(world.ref) == ("text", str(world.row["id"])) == E.parse_ref(world.name)
    assert not any(k.startswith("_") for k in E.public(ep))
    assert TITLE in E.brief(ep) and E.brief(ep).startswith(world.ref)
    shown = E.render(ep)
    assert TEXT in shown and TITLE in shown                                       # byte for byte, nothing masked


def test_it_is_found_by_its_words_and_its_day_and_not_outside_them(world):
    s = world.store
    assert world.ref in {e["id"] for e in E.find(s, q="lantern plum")["episodes"]}
    assert world.ref in {e["id"] for e in E.find(s, q="workshop door")["episodes"]}
    assert world.ref not in {e["id"] for e in E.find(s, q="gardening")["episodes"]}
    day = E.when_text(T0)[4:14]
    assert world.ref in {e["id"] for e in E.find(s, since=day, until=day)["episodes"]}
    assert world.ref not in {e["id"] for e in E.find(s, since="2099-01-01")["episodes"]}
    assert world.ref not in {e["id"] for e in E.find(s, chat="anything")["episodes"]}   # a text is in no chat


def test_the_owners_view_names_the_roles_it_is_shared_with_in_the_shared_field(world):
    share(world)
    ep = E.get(world.store, world.ref)
    assert [sh["role"] for sh in ep["shared"]] == [ROLE]
    assert f"Shared with the role {ROLE}" in E.render(ep)
    assert E.get(world.store, world.ref, groups=groups(world, MEMBER))["shared"] == []   # not for anyone else


# ---- one rule: the owner, a role it is shared with, nobody else ------------------------------------------------------
def test_a_role_holder_reads_it_after_a_share_and_not_before(world):
    s = world.store
    assert E.get(s, world.ref, groups=groups(world, MEMBER)) is None
    assert world.ref not in {e["id"] for e in E.find(s, q="workshop", groups=groups(world, MEMBER))["episodes"]}
    share(world)
    ep = E.get(s, world.ref, groups=groups(world, MEMBER))
    assert ep is not None and ep["text"] == TEXT                                  # whole
    assert world.ref in {e["id"] for e in E.find(s, q="workshop", groups=groups(world, MEMBER))["episodes"]}
    assert E.get(s, world.ref, groups=groups(world, OTHER)) is None
    share(world, on=False)
    assert E.get(s, world.ref, groups=groups(world, MEMBER)) is None


def test_memory_all_without_a_share_does_not_open_it(world):
    s = world.store
    share(world)
    wide = groups(world, WIDE)
    assert graphmem.ALL_CHATS in wide
    assert E.get(s, world.ref, groups=wide) is None
    assert world.ref not in {e["id"] for e in E.find(s, q="workshop", groups=wide)["episodes"]}
    for grant in ([graphmem.ALL_CHATS, "memory:groups"], [brainaccess.key("anyteam")], ["topic:anything"]):
        assert not brainaccess.text_readable(world.name, grant)


def test_a_retired_wording_is_the_owners_alone(world):
    s = world.store
    share(world)
    s.save_text(TITLE, TEXT + "new line\n", now=T0 + 99)                          # replaced: the old row is retired
    assert E.get(s, world.ref)["retired"] is True and E.get(s, world.ref)["text"] == TEXT
    assert E.get(s, world.ref, groups=groups(world, MEMBER)) is None


def test_any_error_gives_a_reader_nothing(world, monkeypatch):
    share(world)

    def boom(_text_id):
        raise RuntimeError("store unreachable")
    monkeypatch.setattr(brainaccess, "_text_shares_lookup", boom)
    assert not brainaccess.text_readable(world.name, groups(world, MEMBER))
    assert E.get(world.store, world.ref, groups=groups(world, MEMBER)) is None
    fact = {"uuid": "f1", "fact": "The door user is shift-lead.", "group_id": graphmem.SHARED_GROUP,
            "episodes": [world.name]}
    assert graphmem.readable_by([fact], groups(world, MEMBER)) == []
    monkeypatch.setattr(brainaccess, "_text_shares_lookup", None)
    assert not brainaccess.text_readable(world.name, groups(world, MEMBER))
    assert brainaccess.text_readable(world.name, None)                             # the owner, always


# ---- facts learned from it follow the same rule ----------------------------------------------------------------------
def _fact(*names):
    return {"uuid": "f-" + "-".join(names), "fact": "The workshop door user is shift-lead.",
            "group_id": graphmem.SHARED_GROUP, "episodes": list(names)}


def test_facts_learned_from_it_follow_the_rule(world):
    s = world.store
    own = s.add_message(MEMBER, "inbound", "about the door", "email")
    graphmem.set_chat_lookup(s.message_chats)       # the made-up item msg-<own> was said in that stored row's chat
    alone, blended = _fact(world.name), _fact(world.name, f"msg-{own}")
    for f in (alone, blended):
        assert graphmem.readable_by([f], groups(world, MEMBER)) == []
    share(world)
    assert [f["uuid"] for f in graphmem.readable_by([alone, blended], groups(world, MEMBER))] == [alone["uuid"], blended["uuid"]]
    assert graphmem.readable_by([alone, blended], groups(world, WIDE)) == []
    assert graphmem.readable_by([alone], groups(world, OTHER)) == []
    assert graphmem.fact_label(alone)["mark"] == "owner"


def test_memory_search_and_by_meaning_lead_a_holder_to_the_episode_and_nobody_else(world, monkeypatch):
    fact = _fact(world.name)

    def search(q, chat, approver, max_facts=12, timeout=4.0, groups=None, as_of=""):
        return [fact] if groups is None else graphmem.readable_by([fact], groups, q)
    monkeypatch.setattr(graphmem, "search", search)
    monkeypatch.setattr(graphmem, "enabled", lambda: True)
    s = world.store
    assert "No remembered facts" in hosttools.memory_search({"query": "door"}, groups(world, MEMBER))
    assert E.by_meaning(s, "door", groups=groups(world, MEMBER)) == []
    share(world)
    assert "shift-lead" in hosttools.memory_search({"query": "door"}, groups(world, MEMBER))
    assert [e["id"] for e in E.by_meaning(s, "door", groups=groups(world, MEMBER))] == [world.ref]
    assert "No remembered facts" in hosttools.memory_search({"query": "door"}, groups(world, WIDE))
    assert E.by_meaning(s, "door", groups=groups(world, WIDE)) == []
    assert [e["id"] for e in E.by_meaning(s, "door")] == [world.ref]


def test_of_fact_and_facts_of_use_the_graph_name(world, monkeypatch):
    # A fact's episodes and the episode's own id come from the memory service over HTTP
    # (tests/fake_memory_service.py); what was learned from it is still the graph store's MENTIONS links.
    from tests.fake_memory_service import serve
    service = serve(monkeypatch, {"ep-uuid-1": {"id": "ep-uuid-1", "name": world.name, "content": "", "at": None}},
                    {"f1": {"episodes": [world.name]}})
    seen = {}
    graph = SimpleNamespace(episode_facts=lambda uuid, limit: [{"id": "f1", "fact": "learned", "uuid_seen": uuid}])
    monkeypatch.setattr(E, "graph_ready", lambda: True)
    monkeypatch.setattr(E, "_graph", lambda: graph)
    assert [e["id"] for e in E.of_fact(world.store, "f1")] == [world.ref]
    assert E.of_fact(world.store, "f1", groups=groups(world, MEMBER)) == []
    share(world)
    assert [e["id"] for e in E.of_fact(world.store, "f1", groups=groups(world, MEMBER))] == [world.ref]
    assert E.facts_of(E.get(world.store, world.ref))[0]["uuid_seen"] == "ep-uuid-1"
    seen["names"] = [n for path, ns in service.calls if path == "/episodes/by-name" for n in ns]
    assert seen["names"] == [world.name]


# ---- memory_episodes: the one way a run reads it -------------------------------------------------------------------------
def test_memory_episodes_gives_it_back_byte_for_byte_under_the_rule(world):
    s = world.store
    mine = hosttools.memory_episodes({"episode": world.ref}, None, s)
    assert TEXT in mine and TITLE in mine
    listed = hosttools.memory_episodes({"query": "lantern"}, None, s)
    assert TEXT in listed
    assert "No episode" in hosttools.memory_episodes({"episode": world.ref}, groups(world, MEMBER), s)
    share(world)
    theirs = hosttools.memory_episodes({"episode": world.ref}, groups(world, MEMBER), s)
    assert TEXT in theirs
    assert TEXT in hosttools.memory_episodes({"query": "lantern"}, groups(world, MEMBER), s)
    assert "No episode" in hosttools.memory_episodes({"episode": world.ref}, groups(world, WIDE), s)
    assert TEXT not in hosttools.memory_episodes({"query": "lantern"}, groups(world, WIDE), s)


def test_a_run_for_a_holder_gets_the_role_keys_and_a_bound_group_its_roles(world):
    s = world.store
    req = SimpleNamespace(chat_id=MEMBER, sender=MEMBER)
    assert brainaccess.role_key(ROLE) in graphmem.groups_for_request(s, req, False)
    s.bind_role_chat(ROLE, "-1005550001", "Night room")
    s.set_thread("tg:-1005550001", "idle", "telegram", {"conversation_kind": "group", "group_title": "Night room"})
    s.set_thread("tg:-1005550002", "idle", "telegram", {"conversation_kind": "group", "group_title": "Lobby"})
    bound = graphmem.groups_for_request(s, SimpleNamespace(chat_id="tg:-1005550001", sender="telegram:4242"), True)
    lobby = graphmem.groups_for_request(s, SimpleNamespace(chat_id="tg:-1005550002", sender="telegram:4242"), True)
    share(world)
    assert TEXT in hosttools.memory_episodes({"episode": world.ref}, bound, s)
    assert "No episode" in hosttools.memory_episodes({"episode": world.ref}, lobby, s)


# ---- the per-turn block is built from the episodes, under the same rule --------------------------------------------------
def test_the_per_turn_block_comes_from_the_episodes(world):
    s = world.store
    mine = savedtexts.recall_block(s, "what is the workshop door sign-in")
    assert mine.startswith(savedtexts.HEADER) and TEXT in mine and world.ref in mine
    assert savedtexts.recall_block(s, "what is the workshop door sign-in", groups(world, MEMBER)) == ""
    share(world)
    theirs = savedtexts.recall_block(s, "what is the workshop door sign-in", groups(world, MEMBER))
    assert theirs.startswith(savedtexts.SHARED_HEADER) and TEXT in theirs
    assert savedtexts.recall_block(s, "what is the workshop door sign-in", groups(world, WIDE)) == ""


# ---- the console: episode list and read, and View as -----------------------------------------------------------------------
def test_the_console_lists_and_opens_it_and_view_as_follows_the_rule(world):
    s = world.store
    rows = brain.episodes(s, {"q": "workshop"})["episodes"]
    row = next(r for r in rows if r["id"] == world.ref)
    assert row["kind"] == "text" and row["line"] == TITLE and "text" not in row     # the words stay for the open view
    opened = brain.episode(s, world.ref, {})["episode"]
    assert opened["text"] == TEXT
    as_role = {"as_kind": "role", "as_id": ROLE}
    assert brain.episode(s, world.ref, as_role) is None
    assert world.ref not in {r["id"] for r in brain.episodes(s, dict(as_role, q="workshop"))["episodes"]}
    share(world)
    brainreaders.clear_cache()
    assert brain.episode(s, world.ref, as_role)["episode"]["text"] == TEXT
    assert world.ref in {r["id"] for r in brain.episodes(s, dict(as_role, q="workshop"))["episodes"]}
    member_id = world.people[MEMBER]["id"]
    assert E.allowed(E.get(s, world.ref), brainreaders.groups_of(s, "person", member_id))
    assert not E.allowed(E.get(s, world.ref), brainreaders.groups_of(s, "person", world.people[WIDE]["id"]))
    assert not E.allowed(E.get(s, world.ref), brainreaders.groups_of(s, "role", "wide"))
    s.bind_role_chat(ROLE, "-1005550001", "Night room")
    assert E.allowed(E.get(s, world.ref), brainreaders.groups_of(s, "chat", "tg:-1005550001"))
    assert not E.allowed(E.get(s, world.ref), brainreaders.groups_of(s, "chat", "tg:-1005550002"))
    readers = brainreaders.who_reads_episode(s, E.get(s, world.ref))
    assert ROLE in readers["roles"] and member_id in readers["people"] and "wide" not in readers["roles"]


# ---- what was removed -------------------------------------------------------------------------------------------------------
def test_the_find_tool_is_gone_everywhere():
    gone = "mcp__host__saved_text_find"
    assert gone not in jevagent.VIRTUAL_TOOLS and gone not in hosttools.OWN_READ_ONLY_TOOLS
    assert gone not in sc.TOOL_PURPOSE and all(gone not in v["tools"] for v in sc.SCOPES.values())
    assert "saved_texts_read" not in sc.SCOPES and sc.registry_problems() == []
    assert not hasattr(savedtexts, "tool_find") and not hasattr(savedtexts, "FIND_DESCRIPTION")
    root = Path(savedtexts.__file__).resolve().parents[1]
    for path in root.rglob("*.py"):
        assert "saved_text_find" not in path.read_text("utf-8"), path
    fixture = Path(__file__).with_name("fixtures") / "instance"
    for name in ("scopes.yaml", "scopes.resolved.json"):
        assert "saved_text_find" not in (fixture / name).read_text("utf-8")


def test_the_console_route_and_its_function_are_gone():
    app = web.Application()
    routes.register(app, gateway=type("Gateway", (), {})())
    paths = {r.resource.canonical for r in app.router.routes() if r.resource is not None}
    assert "/console/api/memory/saved-texts" not in paths
    assert "/console/api/memory/episodes" in paths and "/console/api/memory/episode" in paths
    assert not hasattr(console_api, "saved_texts") and not hasattr(routes, "get_memory_saved_texts")


# ---- words a person reads -------------------------------------------------------------------------------------------------
def test_nothing_a_person_reads_says_saved_text(world, monkeypatch):
    monkeypatch.setattr(graphmem, "write_now", lambda payload: False)
    s = world.store
    said = [savedtexts.OWNER_ONLY_MESSAGE, savedtexts.SHARE_REFUSAL, savedtexts.HEADER, savedtexts.SHARED_HEADER]
    for kind in cardtemplates.SAVED_TEXT_KINDS:
        t = cardtemplates.TEMPLATES[kind]
        said += list(t.headline) + list(t.slots.values()) + [t.words, t.verb, t.note] + list(t.buttons)
    card = savedtexts.share_card(s, {"id": world.row["id"], "role": ROLE})
    said += [card["title"], card["sentence"]]
    assert card["title"] == f'"{TITLE}"'
    said += [savedtexts.tool_save({"title": "Another", "text": "words"}, s, True),
             savedtexts.tool_save({"title": "Another", "text": "words"}, s, True),
             savedtexts.tool_save({"title": "Another", "text": "new words"}, s, True),
             savedtexts.tool_save({"title": "", "text": "words"}, s, True),
             savedtexts.tool_save({"title": "x", "text": " "}, s, True),
             savedtexts.tool_save({"title": "x", "text": "y"}, s, False),
             savedtexts.tool_share({"id": world.row["id"], "role": ROLE}, s, True),
             savedtexts.tool_share({"id": world.row["id"], "role": ROLE}, s, True),
             savedtexts.tool_share({"id": world.row["id"], "role": ROLE, "take_back": True}, s, True),
             savedtexts.tool_share({"id": 999999, "role": ROLE}, s, True),
             savedtexts.tool_share({"id": world.row["id"], "role": "no such role"}, s, True),
             savedtexts.tool_share({"id": world.row["id"], "role": ROLE}, s, False)]
    s.save_text(TITLE, "replaced wording")
    said.append(savedtexts.tool_share({"id": world.row["id"], "role": ROLE}, s, True))
    req = SimpleNamespace(id=9, status={}, schedule_id=None, chat_id="owner", scopes=[sc.BLATBOT_ADMIN_SCOPE],
                          mode="telegram", sender="telegram:1", prompt="", original_message="", summary="")
    manager = SimpleNamespace(store=SimpleNamespace(settings=lambda: {}, get_request=lambda _r: None,
                                                    thread_route=lambda _c: {"meta": {}}, trust_for=lambda _h: {"scopes": []}),
                              _asked_by_owner=lambda _r: True)
    held = permhook.decide(req, savedtexts.SHARE_TOOL, {"id": 1, "role": ROLE}, [savedtexts.SHARE_TOOL], from_owner=True,
                           protected=[], manager=manager, confirm_sends=False, owner_handle=lambda v, p: False)
    said.append(held[1])
    said.append(savedtexts.recall_block(s, "workshop door sign-in"))
    for words in said:
        assert not SAVED.search(str(words or "")), words
    assert SAVED.search("one saved text")                                         # the check itself works
