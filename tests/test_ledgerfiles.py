"""Sidekick's stored-file tools (inkbox_claude/gate/ledgerfiles.py) and what the ledger keeps.

Throwaway ledger folders only; every Telegram and brain call is stubbed (the env fixture from
test_teamledger), so nothing is sent anywhere."""

from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from inkbox_claude import profile, teamledger
from inkbox_claude.gate import ledgerfiles
from tests.test_teamledger import GROUP, OTHER_GROUP, DESMOND, env, gw, _run, _update  # noqa: F401

DEBRIEF = ("# Debrief: Martin Sorensen call, 2026-12-04\n\nCall: [[Desmond Pruitt]] led. Robin joined.\n\n"
           "## Top takeaways\n1. Insurance on a denial runs into the E-2 rules.\n\n" + "filler line\n" * 800 +
           "Desmond will follow up. Desmond owns the next step.\n")
TRANSCRIPT = "Martin Sorensen: hello.\nDesmond: thanks for joining.\n"


def _keep(m, name, data, sender, date, text=None):
    stored = m.save_file(name, data, "", "Lantern Crew Chat", sender, date)
    if text is not None:
        m.save_text(stored, text)
    return stored


@pytest.fixture
def files(env):
    m = env.mod
    s = SimpleNamespace(mod=m)
    s.photo = _keep(m, "photo-2392.jpg", b"\xff\xd8jpg", "Desmond Pruitt", "2026-12-05 05:32 UTC")
    s.prd = _keep(m, "Travel_Platform_PRD.md", b"x", "Robin V", "2026-11-22 06:40 UTC",
                  "Product requirements document. Owners: Robin and Desmond.")
    s.transcript = _keep(m, "2026-12-04-martin-sorensen-call-transcript.md", b"x",
                         "Tinker (@Acme_helper_bot) (a bot)", "2026-12-05 05:12 UTC", TRANSCRIPT)
    s.debrief = _keep(m, "2026-12-04-martin-sorensen-call-debrief.md", b"x",
                      "Tinker (@Acme_helper_bot) (a bot)", "2026-12-05 05:12 UTC", DEBRIEF)
    s.pdf = _keep(m, "2026-11-30-dani-rizzo-script.pdf", b"not a pdf", "Tinker (@Acme_helper_bot) (a bot)",
                  "2026-11-30 15:01 UTC")
    return s


def _stored_names(out):
    return [ln.split("stored_name: ", 1)[1] for ln in out.splitlines() if "stored_name: " in ln]


def test_stanleys_writeup_finds_the_debrief_by_its_text(files):
    out = ledgerfiles.search({"query": "circulate desmond's writeup"})
    names = _stored_names(out)
    assert names[0] == files.debrief                     # sent by Tinker; Desmond is named inside it
    assert "snippet: " in out and "Desmond" in out.split(files.debrief, 1)[1].split("stored_name", 1)[0]


def test_ranking_name_beats_sender_beats_text(files):
    idx = files.mod.load_index()
    texts = {k: files.mod.cached_text(k) or "" for k in idx}
    by_name = ledgerfiles.rank(idx, texts, "prd")
    assert by_name[0][1] == files.prd and by_name[0][0] == 4
    by_sender = ledgerfiles.rank(idx, texts, "desmond")
    assert by_sender[0][1] == files.photo                 # the sender, before files that only mention him
    assert {r[1] for r in by_sender} >= {files.debrief, files.transcript, files.prd}


def test_empty_query_lists_newest_first_and_filters_apply(files):
    names = _stored_names(ledgerfiles.search({"query": ""}))
    assert names[0] == files.photo and names[-1] == files.prd
    assert _stored_names(ledgerfiles.search({"query": "", "sender": "tinker"}))[0] in (files.debrief, files.transcript)
    assert files.photo not in _stored_names(ledgerfiles.search({"query": "", "sender": "tinker"}))
    assert _stored_names(ledgerfiles.search({"query": "", "until": "2026-11-22"})) == [files.prd]
    assert files.prd not in _stored_names(ledgerfiles.search({"query": "", "since": "2026-11-30"}))
    assert "No stored file matches" in ledgerfiles.search({"query": "zebra quantum"})


def test_search_reads_a_text_layer_once_and_keeps_it(files, monkeypatch):
    m = files.mod
    stored = _keep(m, "notes.txt", b"the Mordor pricing memo", "Robin V", "2026-12-01 10:00 UTC")
    assert m.cached_text(stored) is None
    assert _stored_names(ledgerfiles.search({"query": "mordor pricing"}))[0] == stored
    assert m.cached_text(stored) == "the Mordor pricing memo"
    monkeypatch.setattr(m, "file_text", lambda *a: pytest.fail(f"extracted twice: {a[0]}"))
    ledgerfiles.search({"query": "mordor"})


def test_read_pages_long_text(files):
    first = asyncio.run(ledgerfiles.read({"stored_name": files.debrief}))
    assert "Debrief: Martin Sorensen call" in first and "continues: call read_stored_file with offset 8000" in first
    rest = asyncio.run(ledgerfiles.read({"stored_name": files.debrief, "offset": 8000}))
    assert "Desmond owns the next step" in rest and "(end of file)" in rest
    by_original = asyncio.run(ledgerfiles.read({"stored_name": "2026-12-04-martin-sorensen-call-debrief.md"}))
    assert by_original == first
    assert "No stored file" in asyncio.run(ledgerfiles.read({"stored_name": "nope"}))


def _req(chat, mode="telegram", schedule_id=None):
    return SimpleNamespace(id=7, chat_id=f"tg:{chat}", mode=mode, schedule_id=schedule_id, status={})


def test_post_goes_only_into_the_requests_own_chat(files, env, monkeypatch):
    from inkbox_claude.gate import outcomes
    monkeypatch.setattr(outcomes, "_to_requester", lambda manager, req, surface: {
        "mode": "telegram", "meta": {"telegram_chat_id": req.chat_id[3:]}})
    assert asyncio.run(files.mod.group_trusted(str(GROUP)))       # the group Robin is in (stubbed getChatMember)
    idx = files.mod.load_index()
    idx[files.debrief]["file_id"] = "FILEID"
    with open(files.mod.FILES_INDEX, "w") as f:
        json.dump(idx, f)
    out = asyncio.run(ledgerfiles.post({"stored_name": files.debrief, "chat_id": str(OTHER_GROUP)}, None, _req(GROUP)))
    assert out.startswith("Posted 2026-12-04-martin-sorensen-call-debrief.md")
    sends = [c for c in env.calls["tg"] if c[0] == "sendDocument"]
    assert sends == [("sendDocument", {"chat_id": str(GROUP), "document": "FILEID"})]
    # A chat the ledger does not trust, a schedule, or a request from another surface: nothing is posted.
    assert "not one the file can be posted in" in asyncio.run(ledgerfiles.post({"stored_name": files.debrief}, None, _req(OTHER_GROUP)))
    assert "nowhere to post" in asyncio.run(ledgerfiles.post({"stored_name": files.debrief}, None, _req(GROUP, schedule_id=3)))
    monkeypatch.setattr(outcomes, "_to_requester", lambda *a: {"mode": "imessage", "meta": {}})
    assert "nowhere to post" in asyncio.run(ledgerfiles.post({"stored_name": files.debrief}, None, _req("x", mode="imessage")))
    assert len([c for c in env.calls["tg"] if c[0] == "sendDocument"]) == 1


def test_the_ledger_is_sidekicks_and_blatbot_reads_its_own_store(monkeypatch):
    # Blatbot (no ledger) has the same tools over its channel file store (tests/test_filestore.py);
    # only the ledger flags point them at the ledger's files.
    monkeypatch.delenv("TELEGRAM_LEDGER", raising=False)
    monkeypatch.delenv("LEDGER_FILES", raising=False)
    monkeypatch.setenv("FILE_STORE", "0")
    assert not ledgerfiles.registered() and not ledgerfiles.ledger_mode()
    monkeypatch.delenv("FILE_STORE")
    assert ledgerfiles.registered() and not ledgerfiles.ledger_mode()
    monkeypatch.setenv("TELEGRAM_LEDGER", "1")
    monkeypatch.setenv("LEDGER_FILES", "1")
    assert ledgerfiles.registered() and ledgerfiles.ledger_mode()


def test_post_is_a_write_that_needs_no_yes():
    from inkbox_claude.gate import jevagent
    assert jevagent.is_write_tool(ledgerfiles.POST_TOOL)
    assert not jevagent.is_outbound_message(ledgerfiles.POST_TOOL, {})
    assert not jevagent.is_destructive(ledgerfiles.POST_TOOL, {})
    assert not jevagent.is_write_tool(ledgerfiles.SEARCH_TOOL) and not jevagent.is_write_tool(ledgerfiles.READ_TOOL)


def test_sidekick_registry_grants_the_scope_to_the_team_role():
    import yaml
    here = profile.deploy_file("instances", "sidekick")             # the second instance's files, private folder
    reg = yaml.safe_load(open(os.path.join(here, "scopes.yaml")))
    assert set(reg["scopes"][ledgerfiles.SCOPE]["tools"]) == set(ledgerfiles.TOOLS)
    assert '"stored_files"' in open(os.path.join(here, "seed.py")).read()


def test_kept_text_is_written_at_ingest_and_media_is_kept_unread(env):
    m = env.mod
    out = asyncio.run(m.keep_file("memo.md", b"pricing memo text", "F1", "Desmond", "a group", "now", "Lantern Crew Chat"))
    stored = out.split("kept as ", 1)[1].split(",", 1)[0]
    assert m.cached_text(stored) == "pricing memo text"
    out = asyncio.run(m.keep_file("voice-5.ogg", b"OggS\x00\x01", "F2", "Desmond", "a group", "now", "Lantern Crew Chat",
                                  media=True))
    assert out.startswith("audio or video voice-5.ogg: kept as ")
    stored = out.split("kept as ", 1)[1].split(",", 1)[0]
    assert os.path.exists(os.path.join(m.FILES_DIR, stored)) and stored in m.load_index()
    assert any("not transcribed" in b for b in env.calls["brain"])


def test_voice_notes_and_videos_are_taken_as_files(gw, env, monkeypatch):
    m = env.mod
    got = []

    async def record_file(doc, *a, **k):
        got.append(doc)
        return "kept"

    monkeypatch.setattr(m, "record_file", record_file)
    up = _update("", uid=9)
    msg = up["message"]
    del msg["text"]
    msg["voice"] = {"file_id": "V1", "file_size": 1000, "mime_type": "audio/ogg"}
    asyncio.run(_run(gw, up))
    up = _update("", uid=10)
    del up["message"]["text"]
    up["message"]["document"] = {"file_id": "D1", "file_name": "call.mp4", "mime_type": "video/mp4"}
    asyncio.run(_run(gw, up))
    assert [(d["file_id"], d["file_name"], d.get("_media")) for d in got] == [("V1", "voice-109.ogg", True),
                                                                            ("D1", "call.mp4", True)]
    assert any('[sent the file "voice-109.ogg"]' in b for b in env.calls["brain"])


def test_standalone_sidekick_idles_without_telegram(env, monkeypatch, tmp_path):
    m = env.mod
    monkeypatch.delenv("LEDGER_STANDALONE", raising=False)
    calls = []

    async def tg(method, payload, timeout=20.0):
        calls.append(method)
        return {}

    monkeypatch.setattr(m, "tg", tg)
    monkeypatch.setattr(m, "STATE", str(tmp_path / "data" / "trust.json"))
    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(asyncio.wait_for(m.main(), 0.3))
    assert calls == []                                        # never getMe, deleteWebhook or getUpdates
    assert (tmp_path / "data" / "alive").exists()             # the container health check still passes
    monkeypatch.setenv("LEDGER_STANDALONE", "1")
    assert m.standalone_allowed()
