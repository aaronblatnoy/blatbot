"""Own correspondence in long-term memory (gate/brainaccess.correspondent, gate/mailpeople.py): a person reads the
ledger episodes that are their own correspondence with the owner or with a team mailbox: a mail message one of
their addresses is on (per message, not per thread), their one-to-one Telegram chat with the owner, a listed
group they are a member of. Unknown participants and unlinked contacts give nothing; a fact blended from their
own message and an unrelated one stays hidden. Every name, id and address here is invented."""

from __future__ import annotations

import asyncio
import json

import pytest

from inkbox_claude import mailledger
from inkbox_claude.gate import brainaccess, brainoverrides, brainreaders, episodes, graphmem, hosttools, mailpeople
from inkbox_claude.gate.store import Store

DANA, ELI, GIA, OWNER_TG = "801", "802", "803", "1"
DANA_MAIL, ELI_MAIL, GIA_MAIL = "dana@example.org", "eli@example.org", "gia@garnet.test"
HOME = ("home-google", "me@home.test")
GARNET = ("garnet-drive", "desk@garnet.test")
WA_CONV = "aaaaaaaaaaaa"


def _mail(box, mid):
    return f"gmail-{mailledger.account_key(*box)}-{mid}"


FACTS = [
    ("dana wrote to the owner", [_mail(HOME, "h1")]),
    ("the owner answered only eli, same thread", [_mail(HOME, "h2")]),
    ("unrelated mail", [_mail(HOME, "h3")]),
    ("dana wrote to the garnet desk", [_mail(GARNET, "g1")]),
    ("participants unknown", [_mail(HOME, "h4")]),
    ("dana was on bcc", [_mail(HOME, "h5")]),
    ("said in a group with dana", ["tgacct--990-1-2"]),
    ("eli's one-to-one with the owner", [f"tgacct-{ELI}-1-2"]),
    ("said in a group without dana", ["tgacct--991-1-2"]),
    ("blended dana's mail and an unrelated one", [_mail(HOME, "h1"), _mail(HOME, "h3")]),
    ("blended dana's mail and dana's group", [_mail(HOME, "h1"), "tgacct--990-1-2"]),
    ("dana's whatsapp chat", [f"wa-{WA_CONV}-1-2"]),
    ("blended dana's mail and eli's chat with the bot", [_mail(HOME, "h1"), "msg-1"]),
]


@pytest.fixture
def world(monkeypatch, tmp_path):
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setenv("GATE_GARNET_TEST_ACCOUNT", GARNET[1])
    monkeypatch.delenv("MAIL_LEDGER_ACCOUNTS", raising=False)
    monkeypatch.delenv("MEMORY_BACKEND", raising=False)
    boxes = [{"server": GARNET[0], "account_env": "GATE_GARNET_TEST_ACCOUNT", "team": "garnet exec"},
             {"server": HOME[0], "account": HOME[1], "team": ""}]
    monkeypatch.setattr(mailledger, "MAILBOXES", boxes)
    monkeypatch.setattr(brainaccess, "TEAMS", brainaccess.configured_teams(["cobalt"], boxes))
    store = Store(str(tmp_path / "gate.db"))
    owner = store.create_person(display="Robin")
    store.add_contact(owner["id"], "telegram", OWNER_TG)
    store._ensure_settings()
    with store._lock:
        store._db.execute("INSERT INTO settings(name,value,updated_at) VALUES('commander_person_id',?,0)", (owner["id"],))
        store._db.commit()
    store.set_role("garnet exec", ["memory:team:garnet exec"])
    store.set_role("plain", [])
    people = {"Robin": owner["id"]}
    for name, tg, mail, role in (("Dana", DANA, DANA_MAIL, "plain"), ("Eli", ELI, ELI_MAIL, "plain"),
                                 ("Gia", GIA, GIA_MAIL, "garnet exec")):
        people[name] = store.create_person(display=name, role=role)["id"]
        store.add_contact(people[name], "telegram", tg)
        store.add_contact(people[name], "email", mail.upper() if name == "Dana" else mail)
    store.add_contact(people["Dana"], "phone", "+1 555 010 0801")
    for chat, meta in ((f"tg:{ELI}", {"sender": f"telegram:{ELI}", "conversation_kind": "direct"}),
                       ("wa:15550100801", {"sender": "+15550100801", "conversation_kind": "direct"}),
                       ("owner", {"sender": f"telegram:{OWNER_TG}", "owner": 1})):
        store.set_thread(chat, "idle", "telegram", meta)
    (tmp_path / "account-ledger.json").write_text(json.dumps({"access": {
        "-990": {"team": "cobalt", "members": [int(DANA), 900]},
        "-991": {"team": "cobalt", "members": [900, 901]},
        ELI: {"team": "cobalt", "members": [int(ELI)]}}}))
    (tmp_path / "whatsapp-ledger.json").write_text(json.dumps({"access": {WA_CONV: {"chat": "wa:15550100801"}}}))
    mailpeople.record(_mail(HOME, "h1"), ["dana@example.org", HOME[1]])
    mailpeople.record(_mail(HOME, "h2"), [HOME[1], ELI_MAIL])
    mailpeople.record(_mail(HOME, "h3"), ["someone@example.net", HOME[1]])
    mailpeople.record(_mail(GARNET, "g1"), [DANA_MAIL, GARNET[1]])
    mailpeople.record(_mail(HOME, "h5"), [HOME[1], "x@example.net", DANA_MAIL])
    facts = [{"uuid": f"u{i}", "fact": f, "group_id": graphmem.SHARED_GROUP, "episodes": e} for i, (f, e) in enumerate(FACTS)]
    monkeypatch.setattr(graphmem, "_post", lambda path, payload, timeout: {"facts": [dict(f) for f in facts]})
    graphmem.set_chat_lookup(lambda ids: {1: f"tg:{ELI}"})
    brainaccess.clear_cache()
    brainreaders.clear_cache()
    mailpeople.clear_cache()
    yield store, people
    graphmem.set_chat_lookup(None)
    brainaccess.set_team_chats_lookup(None)
    brainaccess.clear_cache()
    brainreaders.clear_cache()
    brainoverrides.clear_cache()
    store._db.close()


def _groups(store, handle, chat):
    return graphmem.readable_groups(store, chat, is_approver=False, is_group=False, handles=[handle])


def _as(store, handle, chat):
    return {f["fact"] for f in graphmem.search("anything", "", False, max_facts=50, groups=_groups(store, handle, chat))}


def dana(store):
    return _as(store, f"telegram:{DANA}", f"tg:{DANA}")


def test_a_correspondent_reads_the_messages_they_are_on_and_only_those(world):
    store, _ = world
    assert dana(store) == {"dana wrote to the owner", "dana wrote to the garnet desk", "dana was on bcc",
                           "said in a group with dana", "blended dana's mail and dana's group", "dana's whatsapp chat"}


def test_the_rule_is_per_message_not_per_thread(world):
    store, _ = world
    got = dana(store)
    assert "the owner answered only eli, same thread" not in got
    assert "the owner answered only eli, same thread" in _as(store, f"telegram:{ELI}", f"tg:{ELI}")


def test_a_team_mailbox_message_they_are_on_needs_no_team_role(world):
    store, people = world
    assert "dana wrote to the garnet desk" in dana(store)
    assert not any(brainaccess.grant_team(g) for g in store.memory_grants_for_person(people["Dana"]))
    # The team's role holder reads it too, by the team rule.
    assert "dana wrote to the garnet desk" in _as(store, f"telegram:{GIA}", f"tg:{GIA}")
    assert "dana wrote to the owner" not in _as(store, f"telegram:{GIA}", f"tg:{GIA}")


def test_a_group_member_reads_the_groups_transcripts_and_a_non_member_does_not(world):
    store, _ = world
    assert "said in a group with dana" in dana(store)
    assert "said in a group with dana" not in _as(store, f"telegram:{ELI}", f"tg:{ELI}")
    assert "said in a group without dana" not in dana(store)
    assert "eli's one-to-one with the owner" in _as(store, f"telegram:{ELI}", f"tg:{ELI}")
    assert "eli's one-to-one with the owner" not in dana(store)


def test_a_fact_blended_with_anything_not_theirs_stays_hidden(world):
    store, _ = world
    got = dana(store)
    assert "blended dana's mail and an unrelated one" not in got
    assert "blended dana's mail and eli's chat with the bot" not in got
    assert "blended dana's mail and eli's chat with the bot" not in _as(store, f"telegram:{ELI}", f"tg:{ELI}")


def test_unknown_participants_and_unlinked_contacts_give_nothing(world, monkeypatch):
    store, _ = world
    for handle in (f"telegram:{DANA}", f"telegram:{ELI}", f"telegram:{GIA}"):
        assert "participants unknown" not in _as(store, handle, "tg:x")
    # A contact seen in traffic but linked to nobody: no person, so no addresses and nothing read.
    with store._lock:
        store._db.execute("INSERT INTO contacts(id, person_id, kind, value, created_at, updated_at) "
                          "VALUES('c-loose', NULL, 'email', 'someone@example.net', 0, 0)")
        store._db.commit()
    assert _as(store, "someone@example.net", "email:someone@example.net") == set()
    # The participants file unreadable: nobody reads by correspondence, nothing else is lost.
    mailpeople.path().write_bytes(b"not a database")
    mailpeople.clear_cache()
    got = dana(store)
    assert got == {"said in a group with dana", "dana's whatsapp chat"}


def test_whatsapp_follows_its_chat(world):
    store, _ = world
    assert "dana's whatsapp chat" in dana(store)
    assert "dana's whatsapp chat" not in _as(store, f"telegram:{ELI}", f"tg:{ELI}")


def test_the_owner_still_reads_everything(world):
    store, _ = world
    got = {f["fact"] for f in graphmem.search("anything", "owner", True, max_facts=50, groups=None)}
    assert len(got) == len(FACTS)


def test_the_episode_tool_uses_the_same_rule(world, monkeypatch):
    store, _ = world
    rows = {_mail(HOME, "h1"): "From: Dana <dana@example.org>\nTo: me@home.test\nSubject: Plan\n\nThe plan.",
            _mail(HOME, "h2"): "From: me@home.test\nTo: eli@example.org\nSubject: Re: Plan\n\nFor Eli."}

    class Graph:
        def available(self):
            return True

        def episodes_by_names(self, names):
            return [{"id": "e" + n[-2:], "name": n, "content": rows[n], "at": "2026-12-01T10:00:00+00:00"}
                    for n in names if n in rows]

    monkeypatch.setattr(episodes, "_graph", lambda: Graph())
    groups = _groups(store, f"telegram:{DANA}", f"tg:{DANA}")
    assert episodes.get(store, _mail(HOME, "h1"), groups=groups) is not None
    assert episodes.get(store, _mail(HOME, "h2"), groups=groups) is None
    text = hosttools.memory_episodes({"episode": _mail(HOME, "h1"), "around": 0}, groups, store)
    assert "The plan." in text
    assert "may read" in hosttools.memory_episodes({"episode": _mail(HOME, "h2"), "around": 0}, groups, store)


def test_the_console_shows_correspondents_and_overrides_still_narrow(world):
    store, people = world
    fact = {"uuid": "u0", "group_id": graphmem.SHARED_GROUP, "episodes": [_mail(HOME, "h1")]}
    who = brainreaders.who_reads_facts(store, [fact])["u0"]
    assert who["people"] == [people["Dana"]] and who["roles"] == [] and who["teams"] == []
    view = {f["fact"] for f in brainreaders.view_as(store, "person", people["Dana"], "anything", limit=40)["facts"]}
    assert view == dana(store)
    # Owner only: hidden from her. Named readers: she is kept though she has no chat with the bot.
    brainoverrides.set_override("fact", "u0", "owner")
    assert "dana wrote to the owner" not in dana(store)
    brainoverrides.set_override("fact", "u0", "readers", people=[people["Dana"]])
    assert "dana wrote to the owner" in dana(store)
    brainoverrides.set_override("fact", "u0", "readers", people=[people["Eli"]])
    assert "dana wrote to the owner" not in dana(store)
    assert brainreaders.who_reads_facts(store, [fact], overrides=False)["u0"]["people"] == [people["Dana"]]


def test_ingest_keeps_who_was_on_each_message_and_never_writes_bcc_into_it(world):
    class Reader(mailledger.Reader):
        async def call(self, tool, args):
            if tool.endswith("search_gmail_messages"):
                return json.dumps({"messages": [{"id": "n1"}]})
            return json.dumps({"messages": [{"id": "n1", "date": "2026-12-01T10:00:00Z",
                                             "from": "Dana Q <Dana@Example.org>", "to": GARNET[1],
                                             "cc": "eli@example.org, \"Gia\" <gia@garnet.test>",
                                             "bcc": "hidden@example.net", "subject": "Hi", "body": "Hello",
                                             "attachments": []}]})
    written = []
    asyncio.run(mailledger.sweep({"accounts": {}}, Reader(), lambda ep: written.append(ep) or True, now=10_000_000))
    names = [ep["messages"][0]["name"] for ep in written]
    assert {f"gmail-{mailledger.account_key(*box)}-n1" for box in (GARNET, HOME)} <= set(names)
    for n, ep in zip(names, written):
        assert mailpeople.of(n) == {"dana@example.org", GARNET[1], "eli@example.org", "gia@garnet.test", "hidden@example.net"}
        assert "hidden@example.net" not in ep["messages"][0]["content"]
    text = mailledger.content_rows("Message ID: m9\nFrom: a@example.org\nTo: b@example.org\nBcc: c@example.org\n"
                                   "--- BODY ---\nhi\n")
    assert mailledger.participants(text[0]) == ["a@example.org", "b@example.org", "c@example.org"]


def test_backfill_fills_stored_episodes_from_their_own_words(world):
    pages = [[{"name": _mail(HOME, "old1"), "content": "Date: x\nFrom: Dana <dana@example.org>\nTo: me@home.test\n"
                                                         "Cc: \nSubject: s\nAttachments: \n\nBody mentions eli@example.org"},
              {"name": _mail(HOME, "h1"), "content": "From: other@example.net\n\nalready known"},
              {"name": _mail(HOME, "old2"), "content": "no headers at all"}]]
    calls = []

    def read(after, limit):
        calls.append(after)
        return pages.pop(0) if pages else []
    got = mailpeople.backfill(read=read)
    assert got == {"read": 3, "added": 1, "unreadable": 1, "done": 1}
    assert mailpeople.of(_mail(HOME, "old1")) == {"dana@example.org", "me@home.test"}
    assert mailpeople.of(_mail(HOME, "h1")) == {"dana@example.org", HOME[1]}     # what ingest kept stays
    assert mailpeople.of(_mail(HOME, "old2")) is None
    assert mailpeople.backfill(read=read)["done"] == 1 and calls == [""]


def test_participant_lookups_are_cached(world, monkeypatch):
    mailpeople.of(_mail(HOME, "h1"))
    opened = []
    real = mailpeople._connect
    monkeypatch.setattr(mailpeople, "_connect", lambda: opened.append(1) or real())
    for _ in range(50):
        assert mailpeople.of(_mail(HOME, "h1"))
    assert not opened
    mailpeople.record(_mail(HOME, "h9"), [ELI_MAIL])
    assert mailpeople.of(_mail(HOME, "h9")) == {ELI_MAIL}


def test_addresses_survive_values_the_strict_parser_refuses():
    assert mailpeople.addresses("Dana Q <Dana@Example.org>, eli@example.org") == ["dana@example.org", "eli@example.org"]
    # An unbalanced quote used to lose every address in the value.
    assert mailpeople.addresses('"Q, Dana <dana@example.org>, eli@example.org') == ["dana@example.org", "eli@example.org"]
    # An address written as a display name is not the person on it.
    assert mailpeople.addresses('"dana@example.org" <real@example.net>') == ["real@example.net"]
    assert mailpeople.addresses("", "undisclosed-recipients:;") == []
    # Only the header lines count: a subject or the body naming an address adds nobody.
    stored = ("Owner mail: Date: x\nFrom: A <a@example.org>\nTo: b@example.org\nCc: \nSubject: Bcc: c@example.org\n"
              "Attachments: \n\nTo: d@example.org")
    assert mailpeople.from_content(stored) == ["a@example.org", "b@example.org"]


def test_each_mailbox_gets_its_share_of_a_sweep(world, monkeypatch):
    class Reader(mailledger.Reader):
        async def call(self, tool, args):
            acct = args["user_google_email"]
            if tool.endswith("search_gmail_messages"):
                start = int(args.get("page_token") or 0)
                return json.dumps({"messages": [{"id": f"{acct}-{i}"} for i in range(start, start + 40)],
                                   "nextPageToken": str(start + 40)})
            return json.dumps({"messages": [{"id": i, "date": "2026-12-01T10:00:00Z", "from": "x@example.org",
                                             "to": acct, "cc": "", "subject": "s", "body": "b", "attachments": []}
                                            for i in args["message_ids"]]})
    monkeypatch.setenv("MAIL_LEDGER_ACCOUNTS", f"{GARNET[0]}={GARNET[1]},{HOME[0]}={HOME[1]}")
    written = []
    asyncio.run(mailledger.sweep({"accounts": {}}, Reader(), lambda ep: written.append(ep) or True, now=10_000_000))
    per = {}
    for ep in written:
        key = ep["messages"][0]["name"].split("-")[1]
        per[key] = per.get(key, 0) + 1
    # A backfill reading without end on one mailbox leaves the other its half.
    assert sorted(per.values()) == [20, 20]
