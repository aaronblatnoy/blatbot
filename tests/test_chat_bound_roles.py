"""A role bound to a group chat (gate/chatroles.py): everyone in the chat holds the role while they are in it and reads
the chat's stored contents; leaving takes the hold away at the next refresh, a hand grant stays; a refresh that keeps
failing gives nobody the hold after chatroles.STALE_S; the owner role is never bound; a member with no record gets
one; and being in a team's chat gives nothing unless the owner bound it. Every name and id here is invented."""

from __future__ import annotations

import asyncio
import json
import time

import pytest

from inkbox_claude import accountledger as al
from inkbox_claude.console import api as console_api
from inkbox_claude.gate import (admincmd, brainaccess, brainoverrides, brainreaders, chatroles, graphmem,
                                settingcard)
from inkbox_claude.gate.store import Store, held_role_names

OWNER_TG, ANA, BEN, CAL, DEV, NEW = "1", "701", "702", "703", "704", "705"
CHAT, TEAM_CHAT, OTHER = "-4400", "-4401", "-4402"
T0 = 1_800_000_000.0


class Reader(al.Reader):
    """The owner's account as a sweep sees it: one bound group and one team group. members[chat] None = a failed
    read."""

    def __init__(self):
        self.members = {CHAT: [int(ANA), int(BEN), int(NEW)], TEAM_CHAT: [int(CAL), int(DEV), int(ANA)]}
        self.names = {CHAT: {ANA: "Ana Fox", BEN: "Ben Gray", NEW: "Nell Park"}}
        self.messages = {int(CHAT): [{"id": 1, "at": T0, "sender_name": "Ana Fox", "text": "agenda for friday"},
                                     {"id": 2, "at": T0 + 86400, "sender_name": "Ben Gray", "text": "room booked"}]}

    async def dialogs(self, fresh, limit, bound=()):
        dialogs = [{"id": int(CHAT), "title": "Garnet board", "kind": "group", "top_id": 2},
                   {"id": int(TEAM_CHAT), "title": "Cobalt desk", "kind": "group", "top_id": 0}]
        members = {k: v for k, v in self.members.items() if k not in fresh or k in bound}
        names = {k: {i: {"name": n, "username": ""} for i, n in v.items()}
                 for k, v in self.names.items() if k in bound and self.members.get(k) is not None}
        return {"dialogs": dialogs, "members": members, "names": names}

    async def read(self, chat, after, limit):
        return [m for m in self.messages.get(int(chat), []) if m["id"] > after][:limit]

    def send(self, *a, **k):
        raise AssertionError("the ledger never sends")


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setenv("ACCOUNT_LEDGER_ROLES", "cobalt")
    monkeypatch.delenv("ACCOUNT_LEDGER_EXCLUDE", raising=False)
    monkeypatch.delenv("MEMORY_BACKEND", raising=False)
    monkeypatch.setattr(brainaccess, "TEAMS", ("cobalt",))
    monkeypatch.setattr(al, "TEAM", "cobalt")
    store = Store(str(tmp_path / "gate.db"))
    store.set_approver_handles(telegram_id=OWNER_TG)
    owner = store.create_person(display="Robin")
    store.add_contact(owner["id"], "telegram", OWNER_TG)
    store._ensure_settings()
    with store._lock:
        store._db.execute("INSERT INTO settings(name,value,updated_at) VALUES('commander_person_id',?,0)", (owner["id"],))
        store._db.commit()
    store.set_role("garnet board", ["memory_read"])
    store.set_role("garnet exec", ["gmail_read"])
    store.set_role("cobalt", ["memory:team:cobalt"])
    people = {"Robin": owner["id"]}
    for name, tg, role in (("Ana", ANA, ""), ("Ben", BEN, ""), ("Cal", CAL, "cobalt"), ("Dev", DEV, "garnet exec")):
        people[name] = store.create_person(display=name, role=role)["id"]
        store.add_contact(people[name], "telegram", tg)
    store.set_thread(f"tg:{CHAT}", "idle", "telegram", {"conversation_kind": "group", "group_title": "Garnet board"})
    people["msg"] = store.add_message(f"tg:{CHAT}", "inbound", "[from Ana Fox] agenda for friday", "telegram")
    posted = []
    monkeypatch.setattr(al, "_post", lambda ep: posted.append(ep) or True)
    brainaccess.clear_cache()
    brainreaders.clear_cache()
    yield store, people, tmp_path, posted
    graphmem.set_chat_lookup(None)
    brainaccess.set_team_chats_lookup(None)
    brainaccess.set_bound_lookup(None)
    brainaccess.clear_cache()
    brainreaders.clear_cache()
    brainoverrides.clear_cache()
    store._db.close()


def _sweep(store, reader, now, posted=None):
    state = al.load_state()
    people = store.list_people()
    al_now = now
    asyncio.run(al.sweep(people, reader, state, post=lambda ep: (posted.append(ep) if posted is not None else None) or True,
                         now=al_now, team_people=store.team_people("cobalt"), bound=store.bound_chats()))
    al.save_state(state)
    brainaccess.clear_cache()
    return state


def _clock(monkeypatch, now):
    monkeypatch.setattr(chatroles.time, "time", lambda: now)


def _holds(store, name_tg):
    return store.resolve_handles([f"telegram:{name_tg}"])


def test_a_chat_member_holds_the_bound_role_and_its_scopes_without_a_hand_grant(world, monkeypatch):
    store, people, _, _ = world
    assert store.bind_role_chat("garnet board", CHAT, "Garnet board")
    _sweep(store, Reader(), T0)
    _clock(monkeypatch, T0 + 60)
    ana = _holds(store, ANA)
    assert "memory_read" in ana["scopes"] and ana["chat_roles"] == ["garnet board"]
    assert "garnet board" in ana["role"]
    person = store.get_person(people["Ana"])
    assert person["role"] == "general"                       # nothing written into the role text
    assert held_role_names(person) == ["general", "garnet board"]
    assert "memory_read" in store.role_scopes_for_person(people["Ana"])
    # Someone not in the chat holds nothing through it.
    assert _holds(store, CAL)["chat_roles"] == [] and "memory_read" not in _holds(store, CAL)["scopes"]
    # The console: the role's members carry the chat mark, the count includes them, the chips name the chat.
    summary = next(r for r in console_api.roles_summary(store)["roles"] if r["name"] == "garnet board")
    marked = {m["name"]: m for m in summary["members"]}
    assert set(marked) >= {"Ana", "Ben"} and marked["Ana"]["chats"] == ["Garnet board"] and not marked["Ana"]["hand"]
    assert summary["member_count"] == len(summary["members"]) and [c["title"] for c in summary["chats"]] == ["Garnet board"]
    ana_model = next(p for p in console_api.people_directory(store)["people"] if p["id"] == people["Ana"])
    assert {"name": "garnet board", "locked": False, "hand": False, "chats": ["Garnet board"]} in ana_model["role_badges"]


def test_leaving_takes_the_hold_away_at_the_next_refresh_and_a_hand_grant_stays(world, monkeypatch):
    store, people, _, _ = world
    store.bind_role_chat("garnet board", CHAT, "Garnet board")
    store.update_person(people["Ben"], role="general, garnet board")      # Ben also holds it by hand
    reader = Reader()
    _sweep(store, reader, T0)
    _clock(monkeypatch, T0 + 60)
    assert _holds(store, ANA)["chat_roles"] == ["garnet board"]
    reader.members[CHAT] = [int(NEW)]                                    # Ana and Ben left
    _sweep(store, reader, T0 + 300)
    _clock(monkeypatch, T0 + 360)
    assert _holds(store, ANA)["chat_roles"] == [] and "memory_read" not in _holds(store, ANA)["scopes"]
    ben = _holds(store, BEN)
    assert ben["chat_roles"] == [] and "memory_read" in ben["scopes"]      # the hand grant is separate and stays
    assert "garnet board" in store.get_person(people["Ben"])["role"]


def test_a_member_reads_the_bound_chats_stored_days_and_a_non_member_does_not(world, monkeypatch):
    store, people, tmp_path, posted = world
    store.bind_role_chat("garnet board", CHAT, "Garnet board")
    _sweep(store, Reader(), T0, posted)
    names = [ep["messages"][0]["name"] for ep in posted if ep["messages"][0]["name"].startswith(f"tgacct-{CHAT}-")]
    assert len(names) == 2                                      # two days of the chat stored, like a team's chat
    assert all("access bound chat" in ep["messages"][0]["source_description"] for ep in posted
               if ep["messages"][0]["name"] in names)
    access = json.loads((tmp_path / "account-ledger.json").read_text())["access"][CHAT]
    assert access["bound"] and access["team"] == ""
    mid = people["msg"]
    facts = [{"uuid": f"d{i}", "fact": f"day {i}", "group_id": graphmem.SHARED_GROUP, "episodes": [n]}
             for i, n in enumerate(names)] + [
        {"uuid": "m", "fact": "the bot's own record", "group_id": graphmem.SHARED_GROUP, "episodes": [f"msg-{mid}"]}]
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {"facts": [dict(f) for f in facts]})
    _clock(monkeypatch, T0 + 60)
    graphmem.set_chat_lookup(store.message_chats)   # the made-up item msg-<mid> was said in that stored row's chat

    def reads(tg):
        groups = graphmem.readable_groups(store, f"tg:{tg}", is_approver=False, is_group=False, handles=[f"telegram:{tg}"])
        return {f["fact"] for f in graphmem.search("anything", "", False, max_facts=50, groups=groups)}

    assert reads(ANA) == {"day 0", "day 1", "the bot's own record"}
    assert reads(CAL) == set()                                   # a team member not in the chat: nothing
    assert reads(DEV) == set()                                   # holds another role, not in the chat: nothing
    # A team member who is in the bound chat reads it too.
    store.update_person(people["Ana"], role="cobalt")
    brainaccess.clear_cache()
    assert {"day 0", "day 1", "the bot's own record"} <= reads(ANA)


def test_a_failed_refresh_keeps_the_last_list_only_for_the_stated_time_then_nobody(world, monkeypatch):
    store, _, tmp_path, _ = world
    store.bind_role_chat("garnet board", CHAT, "Garnet board")
    reader = Reader()
    _sweep(store, reader, T0)
    reader.members[CHAT] = None                                  # every later read of the chat fails
    _sweep(store, reader, T0 + 300)
    kept = json.loads((tmp_path / "account-ledger.json").read_text())["bound"][CHAT]
    assert kept["at"] == T0                                      # the last good read's time does not move
    _clock(monkeypatch, T0 + chatroles.STALE_S)
    assert _holds(store, ANA)["chat_roles"] == ["garnet board"]
    store.note_chat_seen(CHAT, BEN, at=T0 + chatroles.STALE_S)
    _clock(monkeypatch, T0 + chatroles.STALE_S + 1)
    assert _holds(store, ANA)["chat_roles"] == [] and _holds(store, BEN)["chat_roles"] == []
    assert store.bound_chat_members() == {CHAT: set()}
    assert all(not p.get("chat_roles") for p in store.list_people())


def test_the_bots_own_view_adds_who_spoke_after_the_last_read_and_never_removes(world, monkeypatch):
    store, _, _, _ = world
    store.bind_role_chat("garnet board", CHAT, "Garnet board")
    reader = Reader()
    reader.members[CHAT] = [int(ANA)]
    _sweep(store, reader, T0)
    store.note_chat_seen(CHAT, CAL, at=T0 + 10)                  # joined and spoke since the read
    store.note_chat_seen(CHAT, DEV, at=T0 - 10)                  # spoke before the read, not on it: left
    store.note_chat_seen(CHAT, OWNER_TG, at=T0 + 10)             # the owner never holds a role this way
    store.note_chat_seen(OTHER, BEN, at=T0 + 10)                 # an unbound chat is not kept
    _clock(monkeypatch, T0 + 60)
    assert store.bound_chat_members()[CHAT] == {ANA, CAL}
    assert _holds(store, CAL)["chat_roles"] == ["garnet board"] and _holds(store, DEV)["chat_roles"] == []
    assert _holds(store, OWNER_TG)["chat_roles"] == []


def test_the_owner_role_cannot_be_bound(world):
    store, _, _, _ = world
    with pytest.raises(PermissionError):
        store.bind_role_chat("commander", CHAT)
    with pytest.raises(console_api.ValidationError):
        console_api.bind_role_chat(store, {"name": "commander", "chat": CHAT})
    assert settingcard.binding_switch(store, "commander", CHAT) is None
    assert store.role_chat_bindings() == {}
    with pytest.raises(ValueError):
        store.bind_role_chat("garnet board", "701")              # a person's chat is not a group


def test_a_member_with_no_person_record_gets_one_and_then_holds_the_role(world, monkeypatch):
    store, _, _, _ = world
    store.bind_role_chat("garnet board", CHAT, "Garnet board")
    reader = Reader()
    reader.members[CHAT].append(int(OWNER_TG))                    # the owner's own id never gets a record or a role
    reader.names[CHAT][OWNER_TG] = "Robin"
    state = _sweep(store, reader, T0)
    assert store.owner_of_key("telegram", NEW) == (False, None)
    _clock(monkeypatch, T0 + 60)
    assert al.people_for_members(store, state, now=T0 + 60) == 1
    held, pid = store.owner_of_key("telegram", NEW)
    assert held and pid
    person = store.get_person(pid)
    assert person["display"] == "Nell Park" and person["role"] == "general"
    assert person["chat_roles"] == ["garnet board"]
    assert al.people_for_members(store, state, now=T0 + 60) == 0   # running it again changes nothing
    assert _holds(store, OWNER_TG)["chat_roles"] == []


def test_being_in_a_teams_chat_gives_its_role_only_when_the_owner_bound_it(world, monkeypatch):
    store, people, _, _ = world
    _sweep(store, Reader(), T0)
    _clock(monkeypatch, T0 + 60)
    # Dev sits in the team's group with two team people; that gives him nothing.
    dev = _holds(store, DEV)
    assert dev["chat_roles"] == [] and "memory:team:cobalt" not in dev["memory"]
    assert people["Dev"] not in {p["id"] for p in store.team_people("cobalt")}
    store.bind_role_chat("cobalt", TEAM_CHAT, "Cobalt desk")
    _sweep(store, Reader(), T0 + 300)
    _clock(monkeypatch, T0 + 360)
    assert "memory:team:cobalt" in _holds(store, DEV)["memory"]
    assert people["Dev"] in {p["id"] for p in store.team_people("cobalt")}


def test_bindings_are_audited_follow_a_rename_and_go_with_the_role(world):
    store, _, _, _ = world
    out = console_api.bind_role_chat(store, {"name": "garnet board", "chat": CHAT})
    assert out["audit"] and [c["title"] for c in out["chats"]] == ["Garnet board"]
    row = brainoverrides.entry(out["audit"])
    assert row["action"] == "binding:role" and row["before"] == {"chats": []} and row["after"] == {"chats": [CHAT]}
    assert console_api.bind_role_chat(store, {"name": "garnet board", "chat": CHAT})["audit"] is None   # no change
    store.rename_role("garnet board", "garnet council")
    assert store.role_chat_bindings() == {"garnet council": [{"chat": CHAT, "title": "Garnet board"}]}
    out = console_api.unbind_role_chat(store, {"name": "garnet council", "chat": CHAT})
    assert brainoverrides.entry(out["audit"])["after"] == {"chats": []}
    store.bind_role_chat("garnet council", CHAT)
    store.drop_role("garnet council")
    assert store.role_chat_bindings() == {}


def test_a_binding_by_chat_is_a_confirm_card_and_changes_only_on_the_tap(world):
    store, _, _, _ = world
    cmd = admincmd.match("anyone in the garnet board group chat is automatically garnet board", store)
    assert cmd and cmd["action"] == "role_bind" and cmd["role"] == "garnet board"
    assert cmd["group"]["chat_id"] == f"tg:{CHAT}"
    ask = settingcard.for_binding(store, cmd["role"], cmd["group"]["chat_id"], cmd["group"]["title"])
    sw, raw = ask.options[0]
    card = settingcard.render(ask, tg=False)
    assert card.buttons[0][0] == "Bind" and store.role_chat_bindings() == {}
    assert settingcard.switch(sw.key, store).binding == sw.binding
    settingcard._apply(type("M", (), {"store": store, "schedules": None})(), store, sw, True)
    assert store.role_chat_bindings()["garnet board"][0]["chat"] == CHAT
    assert brainoverrides.history(5)[0]["by"] == "chat"
    assert admincmd.match("unbind the garnet board role from garnet board", store)["action"] == "role_unbind"
