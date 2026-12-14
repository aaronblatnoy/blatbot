"""The nightly dream (gate/dream.py): it reads the day's traces, a model proposes, code checks every
operation against the evidence, and every change is recorded and can be undone. Fictional people
throughout; the memory graph is an in-memory stand-in for dreamgraph."""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import dream, dreamgraph, graphmem, settings
from inkbox_claude.gate.store import Store

NOW = time.time()


class FakeGraph:
    """Facts and episodes the way dreamgraph returns them, with soft retire and restore."""

    def __init__(self):
        self.episodes = {}
        self.facts = {}

    def episode(self, uuid, name, content, at=None, descr="Blatbot conversation, chat owner"):
        self.episodes[uuid] = {"id": uuid, "name": name, "descr": descr, "content": content,
                               "at": dreamgraph.iso(at or NOW - 600)}

    def fact(self, uuid, src, rel, dst, text, eps, created=None, src_id=None, dst_id=None):
        created = created or NOW - 500
        self.facts[uuid] = {"id": uuid, "rel": rel, "fact": text, "valid": dreamgraph.iso(created),
                            "invalid": None, "expired": None, "created": dreamgraph.iso(created), "eps": list(eps),
                            "retired": None, "src_id": src_id or "n-" + src, "src": src,
                            "dst_id": dst_id or "n-" + dst, "dst": dst, "_ts": created}

    def install(self, monkeypatch):
        g = self
        monkeypatch.setattr(dreamgraph, "available", lambda: True)
        monkeypatch.setattr(dreamgraph, "episodes_since",
                            lambda since, until, limit=3000: [e for e in g.episodes.values()
                                                              if since <= _ts(e["at"]) < until])
        monkeypatch.setattr(dreamgraph, "episodes_by_id", lambda ids: {i: g.episodes[i] for i in ids if i in g.episodes})
        monkeypatch.setattr(dreamgraph, "own_episodes",
                            lambda prefix: [e for e in g.episodes.values()
                                            if e["name"].startswith("msg-") and e["descr"].startswith(prefix)])
        monkeypatch.setattr(dreamgraph, "facts_of_episodes",
                            lambda eps, limit=1500: [dict(f) for f in g.facts.values() if set(f["eps"]) & set(eps)])
        monkeypatch.setattr(dreamgraph, "facts_created",
                            lambda since, until, limit=1500: [dict(f) for f in g.facts.values()
                                                              if since <= f["_ts"] < until])
        monkeypatch.setattr(dreamgraph, "facts_for_pairs", lambda pairs, limit=2000: [
            dict(f) for f in g.facts.values()
            if (f["src_id"], f["dst_id"]) in set(pairs) or (f["dst_id"], f["src_id"]) in set(pairs)])
        monkeypatch.setattr(dreamgraph, "facts_only_from", lambda eps, limit: [
            dict(f) for f in g.facts.values() if f["eps"] and set(f["eps"]) <= set(eps) and not f["retired"]][:limit])
        monkeypatch.setattr(dreamgraph, "entities_named", lambda names: [])
        monkeypatch.setattr(dreamgraph, "episodes_named",
                            lambda names: {e["name"]: e["id"] for e in g.episodes.values() if e["name"] in names})
        monkeypatch.setattr(dreamgraph, "retire", g.retire)
        monkeypatch.setattr(dreamgraph, "restore", g.restore)

    def retire(self, fid, mark, reason, now):
        f = self.facts.get(fid)
        if not f or f["retired"]:
            return False
        f["_prev"] = (f["invalid"], f["expired"])
        f["invalid"] = f["invalid"] or dreamgraph.iso(now)
        f["expired"] = f["expired"] or dreamgraph.iso(now)
        f["retired"] = mark
        return True

    def restore(self, fid):
        f = self.facts.get(fid)
        if not f or not f["retired"]:
            return False
        f["invalid"], f["expired"] = f.pop("_prev")
        f["retired"] = None
        return True


def _ts(iso):
    from datetime import datetime
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSISTANT_NAME", "Blatbot")
    monkeypatch.setenv("OWNER_NAME", "Avery Stone")
    for name in ("DREAM_MODE", "DREAM_MAX_RETIRE", "DREAM_MAX_LESSONS", "GATE_DREAM", "DREAM_TIME"):
        monkeypatch.delenv(name, raising=False)
    store = Store(str(tmp_path / "gate.db"))
    settings.bind(store)
    settings.invalidate()
    manager = SimpleNamespace(store=store, send=AsyncMock(), send_to_approver=AsyncMock(), send_fn=AsyncMock())
    graph = FakeGraph()
    graph.install(monkeypatch)
    monkeypatch.setattr(graphmem, "_retired_lookup", None)
    yield SimpleNamespace(store=store, manager=manager, graph=graph, tmp=tmp_path)
    graphmem.set_retired_lookup(None)
    settings.invalidate()


def msg(store, chat, kind, text, role=None, at=None):
    mid = store.add_message(chat, kind, text, "imessage", role=role)
    with store._lock:
        store._db.execute("UPDATE messages SET created_at=? WHERE id=?", (at or NOW - 700, mid))
        store._db.commit()
    return mid


def request(store, state="failed", summary="Reply to Dana about the venue", status=None, revision=0):
    with store._lock:
        cur = store._db.execute(
            "INSERT INTO requests(chat_id, sender, original_message, summary, scopes_json, prompt, prompt_sha256, "
            "state, revision, status_json, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ("owner", "owner", summary, summary, "[]", summary, "x", state, revision, json.dumps(status or {}),
             NOW - 900, NOW - 800))
        store._db.commit()
        return int(cur.lastrowid)


def handle(prompt_text, words):
    m = re.search(r"^(f\d+)[^\n]*" + re.escape(words), prompt_text, re.M)
    assert m, f"no fact line with {words!r}"
    return m.group(1)


def model_from(fn):
    seen = {}

    async def call(system, text):
        seen["prompt"] = text
        return json.dumps(fn(text))
    call.seen = seen
    return call


def contaminated(env):
    """A fact learned only from an episode that matches no stored message (a test run wrote it)."""
    mid = msg(env.store, "owner", "inbound", "what's on my calendar tomorrow?")
    env.graph.episode("ep-x", f"msg-{mid}", "Avery Stone: create a role called gardeners")
    env.graph.fact("f-bad", "Avery Stone", "CREATED_ROLE", "gardeners", "Avery Stone created a role called gardeners",
                   ["ep-x"])
    return mid


def sound(env):
    """A fact the owner really said."""
    mid = msg(env.store, "owner", "inbound", "Dana Whitfield runs the book club now")
    env.graph.episode("ep-ok", f"msg-{mid}", "Avery Stone: Dana Whitfield runs the book club now")
    env.graph.fact("f-ok", "Dana Whitfield", "RUNS", "book club", "Dana Whitfield runs the book club", ["ep-ok"])
    return mid


def test_retire_with_evidence_is_applied_recorded_and_kept_out_of_recall(env, monkeypatch):
    contaminated(env)
    call = model_from(lambda p: {"retire": [{"fact": handle(p, "created a role called gardeners"),
                                             "reason": "unsourced", "why": "No stored message says it."}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["outcome"] == "done" and out["applied"] == 1
    assert "flags: unsourced" in call.seen["prompt"]
    assert env.graph.facts["f-bad"]["retired"] == f"dream:{out['id']}"
    view = dream.console_changes(env.store, out["id"])
    [c] = view["changes"]
    assert c["kind"] == "retire" and c["status"] == "applied" and c["reason"] == "unsourced"
    assert c["before"]["fact"] == "Avery Stone created a role called gardeners" and c["evidence"]["messages"]
    # recall leaves it out
    dream.register(env.store)
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setattr(graphmem, "_post", lambda *a, **k: {"facts": [
        {"uuid": "f-bad", "fact": "Avery Stone created a role called gardeners", "group_id": graphmem.SHARED_GROUP},
        {"uuid": "f-ok", "fact": "Dana Whitfield runs the book club", "group_id": graphmem.SHARED_GROUP}]})
    got = graphmem.search("roles", "owner", is_approver=True)
    assert [f["uuid"] for f in got] == ["f-ok"]


def test_retirement_without_trace_evidence_is_refused(env):
    sound(env)
    mid = msg(env.store, "owner", "outbound", "Done, set a reminder on your calendar for 2036 about the bet with Sam.",
              role="answer")
    env.graph.episode("ep-r", f"msg-{mid}", "Blatbot: Done, set a reminder on your calendar for 2036 about the bet with Sam.")
    env.graph.fact("f-2036", "Avery Stone", "HAS_REMINDER", "Sam", "Avery Stone has a reminder in 2036 about a bet with Sam",
                   ["ep-r"])
    call = model_from(lambda p: {"retire": [
        {"fact": handle(p, "runs the book club"), "reason": "unsourced", "why": "looks odd"},
        {"fact": handle(p, "reminder in 2036"), "reason": "self_words", "why": "the year looks wrong"},
        {"fact": handle(p, "reminder in 2036"), "reason": "stale", "by": handle(p, "runs the book club")},
        {"fact": "f999", "reason": "duplicate"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 0 and out["refused"] == 4
    assert not any(f["retired"] for f in env.graph.facts.values())
    assert dream.console_changes(env.store, out["id"])["changes"] == []


def test_self_words_from_an_ask_are_retired_but_a_report_of_work_is_not(env):
    ask = msg(env.store, "owner", "outbound", "Needs your yes (#7)\n\nLet the gardeners role read the club Drive?\n\n#7 yes / no",
              role="answer")
    env.graph.episode("ep-ask", f"msg-{ask}", "Blatbot: Needs your yes (#7) Let the gardeners role read the club Drive? #7 yes / no")
    env.graph.fact("f-ask", "Avery Stone", "ALLOWS", "gardeners", "Avery Stone allows the gardeners role to read the club Drive",
                   ["ep-ask"])
    env.graph.fact("f-me", "Blatbot", "ASKS_ABOUT", "gardeners", "Blatbot asks about the gardeners role", ["ep-ask"])
    call = model_from(lambda p: {"retire": [{"fact": handle(p, "allows the gardeners role"), "reason": "self_words"},
                                            {"fact": handle(p, "Blatbot asks about"), "reason": "self_words"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 1
    assert env.graph.facts["f-ask"]["retired"] and not env.graph.facts["f-me"]["retired"]


def test_undo_restores_the_fact_exactly_and_it_can_be_applied_again(env):
    contaminated(env)
    env.graph.facts["f-bad"]["invalid"] = "2026-11-26T06:50:27.474086Z"
    call = model_from(lambda p: {"retire": [{"fact": handle(p, "gardeners"), "reason": "unsourced"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    [c] = dream.console_changes(env.store, out["id"])["changes"]
    f = env.graph.facts["f-bad"]
    assert f["invalid"] == "2026-11-26T06:50:27.474086Z" and f["expired"] and f["retired"]
    assert "f-bad" in dream.retired_fact_ids(env.store)
    undone = dream.undo_change(env.store, c["id"])
    assert undone["ok"] and undone["change"]["status"] == "undone"
    assert f["invalid"] == "2026-11-26T06:50:27.474086Z" and f["expired"] is None and f["retired"] is None
    assert "f-bad" not in dream.retired_fact_ids(env.store)
    assert not dream.undo_change(env.store, c["id"])["ok"]          # only an applied change undoes
    again = dream.apply_change(env.store, c["id"])
    assert again["ok"] and again["change"]["status"] == "applied" and f["retired"]


def test_each_night_is_claimed_once(env, monkeypatch):
    call = model_from(lambda p: {})
    first = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    second = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert first["outcome"] == "done" and second["outcome"] == "skipped"
    assert len(dream.dreams(env.store)) == 1
    monkeypatch.setenv("DREAM_TIME", "3:30")
    settings.invalidate()
    from datetime import datetime
    before = datetime(2026, 12, 10, 3, 0, tzinfo=dream.TZ).timestamp()
    after = datetime(2026, 12, 10, 14, 0, tzinfo=dream.TZ).timestamp()
    assert dream.night_key(before) is None and dream.night_key(after) == "2026-12-10"
    # a dream cut off by a restart is marked, not re-run
    with env.store._lock:
        env.store._db.execute("UPDATE dreams SET outcome='running', started_at=? WHERE id=?",
                              (NOW - 3 * 3600, first["id"]))
        env.store._db.commit()
    assert dream.recover(env.store) == 1
    assert dream.get_dream(env.store, first["id"])["outcome"] == "interrupted"
    assert asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))["outcome"] == "skipped"


def test_caps_stop_the_night_early(env, monkeypatch):
    for i in range(3):
        mid = msg(env.store, "owner", "inbound", f"note number {i} about lunch")
        env.graph.episode(f"ep-{i}", f"msg-{mid}", f"Avery Stone: a fixture line {i} about orchards")
        env.graph.fact(f"f-{i}", "Avery Stone", "PLANTED", f"orchard {i}", f"Avery Stone planted orchard number {i}", [f"ep-{i}"])
    rid = request(env.store, state="failed", status={"error": "the venue list was not reachable"})
    monkeypatch.setenv("DREAM_MAX_RETIRE", "1")
    monkeypatch.setenv("DREAM_MAX_LESSONS", "1")
    settings.invalidate()
    learned = _fake_learned(monkeypatch)
    call = model_from(lambda p: {
        "retire": [{"fact": handle(p, f"orchard number {i}"), "reason": "unsourced"} for i in range(3)],
        "lessons": [{"text": "Check the venue list is reachable before drafting a venue reply.", "requests": [rid]},
                    {"text": "Ask before booking a second venue.", "requests": [rid]}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert sum(1 for f in env.graph.facts.values() if f["retired"]) == 1
    assert len(learned.notes) == 1
    kinds = [c["kind"] for c in dream.console_changes(env.store, out["id"])["changes"]]
    assert kinds.count("retire") == 1 and kinds.count("lesson") == 1
    assert dream.get_dream(env.store, out["id"])  # the refusals are on record
    assert out["refused"] == 3      # two retirements and one lesson past the caps


def _fake_learned(monkeypatch):
    """The learned-notes store's public calls (gate/learned.py), recorded in memory."""
    mod = types.ModuleType("inkbox_claude.gate.learned")
    mod.notes = {}
    mod.consolidated = []
    mod.VOICE = "voice"
    mod.motion_scope = lambda source, kind: f"motion:{source}:{kind}"
    mod.person_scope = lambda name: f"person:{name.lower()}"
    mod.clean_text = lambda text: "" if "cc" in text.split() else text

    def add_note(store, scope, text, evidence=(), source="edit", strength=1, now=None):
        nid = len(mod.notes) + 1
        mod.notes[nid] = {"id": nid, "text": text, "scope": scope, "state": "active", "source": source,
                          "evidence": list(evidence)}
        return {"id": nid}

    def retire_note(store, nid, reason="removed", now=None):
        mod.notes[nid]["state"] = "retired"
        return True

    def list_notes(store, state="active", scope=""):
        return [n for n in mod.notes.values() if n["state"] == state]

    async def consolidate_ai(store, now=None, ask=None):
        mod.consolidated.append(True)
        return {"merged": 0}

    mod.add_note, mod.retire_note, mod.list_notes, mod.consolidate_ai = add_note, retire_note, list_notes, consolidate_ai
    mod.consolidate = lambda store, now=None: {"merged": 0}
    monkeypatch.setitem(sys.modules, "inkbox_claude.gate.learned", mod)
    return mod


def test_propose_only_mode_lists_retirements_for_a_click_and_still_keeps_lessons(env, monkeypatch):
    contaminated(env)
    owner_said = msg(env.store, "owner", "inbound", "no, never cc the whole club on venue mail")
    rid = request(env.store, state="done", summary="Venue reply to Dana", revision=1,
                  status={"prepare": {"revised": True, "change": "don't cc the club"}})
    monkeypatch.setenv("DREAM_MODE", "propose")
    settings.invalidate()
    learned = _fake_learned(monkeypatch)
    call = model_from(lambda p: {
        "retire": [{"fact": handle(p, "gardeners"), "reason": "unsourced"}],
        "lessons": [{"text": "Keep venue replies to two short lines.", "scope": "motion", "source": "mail",
                     "kind": "reply", "requests": [rid], "messages": [f"m{owner_said}"]},
                    {"text": "Never cc the club on venue mail.", "requests": [rid]}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert not env.graph.facts["f-bad"]["retired"]
    view = {c["kind"]: c for c in dream.console_changes(env.store, out["id"])["changes"]}
    assert view["retire"]["status"] == "proposed" and view["lesson"]["status"] == "applied"
    [note] = learned.notes.values()            # the second lesson is one the notes store refuses
    assert note["source"] == "dream" and note["scope"] == "motion:mail:reply" and note["evidence"] == [rid]
    assert learned.consolidated
    clicked = dream.apply_change(env.store, view["retire"]["id"])
    assert clicked["ok"] and env.graph.facts["f-bad"]["retired"]
    # the lesson's undo goes through the learned-notes store
    assert dream.undo_change(env.store, view["lesson"]["id"])["ok"]
    assert list(learned.notes.values())[0]["state"] == "retired"


def test_auto_mode_proposes_for_a_shared_team_brain(env, monkeypatch):
    assert dream.mode() == "apply"
    monkeypatch.setenv("MEMORY_BACKEND", "team_brain")
    assert dream.mode() == "propose"


def test_lessons_wait_for_a_learned_notes_store(env, monkeypatch):
    monkeypatch.setattr(dream, "learned_module", lambda: None)
    rid = request(env.store, state="failed", summary="Venue reply")
    call = model_from(lambda p: {"lessons": [{"text": "Keep venue replies short.", "requests": [rid]}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 0 and out["refused"] == 1


def test_a_lesson_needs_a_failure_or_a_correction_behind_it(env, monkeypatch):
    _fake_learned(monkeypatch)
    rid = request(env.store, state="done", summary="Lunch order for the team")
    call = model_from(lambda p: {"lessons": [{"text": "Always order pizza.", "requests": [rid]},
                                             {"text": "Email dana@example.org first.", "requests": [rid]}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 0 and out["refused"] == 2


def test_a_corrected_fact_needs_the_owner_to_say_it(env, monkeypatch):
    said = msg(env.store, "owner", "inbound", "Dana Whitfield moved to the Lisbon office")
    posted = []
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    monkeypatch.setattr(graphmem, "write_now", lambda payload: posted.append(payload) or True)
    call = model_from(lambda p: {"add": [
        {"subject": "Dana Whitfield", "relation": "WORKS_IN", "object": "Lisbon office",
         "fact": "Dana Whitfield works in the Lisbon office.", "message": f"m{said}"},
        {"subject": "Dana Whitfield", "relation": "WORKS_IN", "object": "Oslo office",
         "fact": "Dana Whitfield works in the Oslo office.", "message": f"m{said}"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 1 and len(posted) == 1
    assert posted[0]["messages"][0]["content"] == "Dana Whitfield works in the Lisbon office."
    assert posted[0]["messages"][0]["name"].startswith("dream-")


def test_merges_are_only_ever_proposed_and_a_click_applies_and_undoes_them(env):
    keep = env.store.create_person(display="Dana Whitfield")
    other = env.store.create_person(display="Dana")
    env.store.add_contact(other["id"], "email", "dana.w@example.org")
    call = model_from(lambda p: {"merges": [{"pair": "pair1", "keep": "a" if "a=Dana Whitfield" in p else "b",
                                             "why": "same person"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    [c] = dream.console_changes(env.store, out["id"])["changes"]
    assert c["kind"] == "merge" and c["status"] == "proposed"
    assert env.store.get_person(other["id"])["merged_into"] in (None, "")
    def merged_into():
        with env.store._lock:
            return env.store._db.execute("SELECT merged_into FROM persons WHERE id=?", (other["id"],)).fetchone()[0]
    assert dream.apply_change(env.store, c["id"])["ok"]
    assert merged_into() == keep["id"]
    assert [x["value"] for x in env.store.get_person(keep["id"])["contacts"]] == ["dana.w@example.org"]
    assert dream.undo_change(env.store, c["id"])["ok"]
    assert not merged_into()
    assert [x["value"] for x in env.store.get_person(other["id"])["contacts"]] == ["dana.w@example.org"]


def test_dry_run_records_nothing_changes_nothing_and_sends_nothing(env):
    contaminated(env)
    call = model_from(lambda p: {"retire": [{"fact": handle(p, "gardeners"), "reason": "unsourced"}]})
    out = asyncio.run(dream.run(env.manager, dry=True, now=NOW, model=call))
    assert out["outcome"] == "dry" and out["would"][0]["verdict"] == "apply"
    assert not env.graph.facts["f-bad"]["retired"] and dream.dreams(env.store) == []
    asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    env.manager.send.assert_not_called()
    env.manager.send_to_approver.assert_not_called()
    env.manager.send_fn.assert_not_called()
    with env.store._lock:
        assert env.store._db.execute("SELECT COUNT(*) AS n FROM outbox").fetchone()["n"] == 0


def test_chat_ids_never_reach_the_model_or_the_console(env):
    secret_chat = "imessage:7c1f0d2e-1234-4abc-9def-000000000001"
    mid = msg(env.store, secret_chat, "inbound", "Dana Whitfield: the club meets Thursday")
    env.graph.episode("ep-c", f"msg-{mid}", "a member: Dana Whitfield: the club meets Thursday")
    env.graph.fact("f-c", "book club", "MEETS_ON", "Thursday", "The book club meets on Thursday", ["ep-c"])
    call = model_from(lambda p: {"retire": [{"fact": handle(p, "meets on Thursday"), "reason": "unsourced"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert secret_chat not in call.seen["prompt"] and "7c1f0d2e" not in call.seen["prompt"]
    listing = json.dumps(dream.console_view(env.store)) + json.dumps(dream.console_changes(env.store, out["id"]))
    assert "7c1f0d2e" not in listing


def test_the_assistants_own_asks_hints_and_acks_are_not_remembered(monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://graph.test")
    queued = []
    monkeypatch.setattr(graphmem._queue, "put_nowait", lambda item: queued.append(item))
    monkeypatch.setattr(graphmem, "_ensure_worker", lambda: None)
    graphmem.record("owner", "outbound", "A role name is one to four words. Try: create a role called gardeners", role="answer")
    graphmem.record("owner", "outbound", "Dana Whitfield, Book Club\n\n“send the notes?”\n\nI would send this reply.\n\n#12 yes / no")
    graphmem.record("owner", "outbound", "Needs your yes (#3)\n\nLet the gardeners role read the Drive?")
    graphmem.record("owner", "outbound", "On it.", role="ack")
    assert queued == []
    graphmem.record("owner", "outbound", "Done. Dana's bio is updated on the club site.", role="answer")
    graphmem.record("owner", "inbound", "create a role called gardeners")
    assert len(queued) == 2


def test_a_test_run_never_reaches_a_live_memory_service(monkeypatch):
    monkeypatch.setenv("GRAPHITI_URL", "http://127.0.0.1:9")
    monkeypatch.delenv("GRAPHMEM_TESTS_MAY_CONNECT", raising=False)
    with pytest.raises(RuntimeError, match="during tests"):
        graphmem._post("/messages", {"group_id": "x", "messages": []}, 1)
    assert graphmem.write_now({"group_id": graphmem.SHARED_GROUP, "messages": []}) is False
    with pytest.raises(RuntimeError, match="during tests"):
        graphmem._brain_request("/api/recent", None, 1)


def test_console_view_shape(env):
    call = model_from(lambda p: {})
    asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    view = dream.console_view(env.store)
    assert view["available"] and view["mode"] == "apply" and view["time"] == "3:30"
    [d] = view["dreams"]
    assert d["outcome"] == "done" and d["chips"] == {} and "requests" in d["read"]


def test_the_prompt_stays_within_its_budget(env, monkeypatch):
    monkeypatch.setattr(dream, "PROMPT_BUDGET", 6000)
    for i in range(60):
        mid = msg(env.store, "owner", "inbound", f"line {i} " + "about the garden plans " * 4)
        env.graph.episode(f"ep-{i}", f"msg-{mid}", f"Avery Stone: line {i} " + "about the garden plans " * 4)
        env.graph.fact(f"f-{i}", "Avery Stone", "PLANS", f"bed {i}", f"Avery Stone plans garden bed {i} " + "x" * 120, [f"ep-{i}"])
    t = dream.gather(env.store, NOW - 86400, NOW)
    text, handles = dream.prompt(t)
    assert len(text) <= 6000 and 0 < len(handles) < 60
    assert all(re.search(rf"^{h}\b", text, re.M) for h in handles)


def _fake_goals(monkeypatch, *, with_events=True):
    mod = types.ModuleType("inkbox_claude.gate.goals")
    mod.goal = {"id": 4, "title": "Book club venue booked", "outcome": "A venue is confirmed for the spring meeting",
                "checklist": [{"text": "Ask three venues", "done": True}, {"text": "Pick one", "done": False}],
                "notes": [{"kind": "worked", "text": "Venues answer faster by phone", "at": 1.0}]}
    mod.active = lambda store: [dict(mod.goal)]
    mod.events = lambda store, gid, limit=50, since=0.0: (
        [{"kind": "progress", "text": "Two venues answered", "request_id": None}] if with_events else [])

    def set_checklist(store, gid, items):
        mod.goal["checklist"] = [it if isinstance(it, dict) else {"text": it, "done": False} for it in items]

    def add_note(store, gid, text, *, kind="worked"):
        mod.goal["notes"] = mod.goal["notes"] + [{"kind": kind, "text": text, "at": 2.0}]

    def _set(store, gid, **values):
        mod.goal.update(values)

    mod.set_checklist, mod.add_note, mod._set = set_checklist, add_note, _set
    monkeypatch.setitem(sys.modules, "inkbox_claude.gate.goals", mod)
    return mod


def test_a_goal_checklist_is_refreshed_from_its_events_and_undone_exactly(env, monkeypatch):
    goals = _fake_goals(monkeypatch)
    before = [dict(x) for x in goals.goal["checklist"]], list(goals.goal["notes"])
    call = model_from(lambda p: {"goals": [{"goal": 4, "checklist": ["[x] Ask three venues", "[x] Two answered",
                                                                     "Pick one by Friday"],
                                            "note": "Two of three venues answered within a day."}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert "event progress: Two venues answered" in call.seen["prompt"]
    assert out["applied"] == 1
    assert goals.goal["checklist"][1] == {"text": "Two answered", "done": True}
    assert goals.goal["notes"][-1]["text"] == "Two of three venues answered within a day."
    [c] = dream.console_changes(env.store, out["id"])["changes"]
    assert c["kind"] == "goal" and c["status"] == "applied"
    assert dream.undo_change(env.store, c["id"])["ok"]
    assert goals.goal["checklist"] == before[0] and goals.goal["notes"] == before[1]


def test_a_goal_with_no_events_and_no_cited_trace_is_left_alone(env, monkeypatch):
    goals = _fake_goals(monkeypatch, with_events=False)
    call = model_from(lambda p: {"goals": [{"goal": 4, "checklist": ["Start over"]}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 0 and goals.goal["checklist"][0]["text"] == "Ask three venues"


def test_a_renumbered_or_channel_tagged_episode_is_not_unsourced(env):
    said = msg(env.store, "owner", "inbound", "the club moved the meeting to the library")
    env.graph.episode("ep-r1", "msg-999", "Avery Stone: the club moved the meeting to the library")
    env.graph.fact("f-r1", "book club", "MEETS_AT", "library", "The book club meets at the library", ["ep-r1"])
    env.graph.episode("ep-r2", "msg-998", "a member: [telegram group: Garden Club | from: Dana] the beds open in May")
    env.graph.fact("f-r2", "beds", "OPEN_IN", "May", "The garden beds open in May", ["ep-r2"])
    assert said
    call = model_from(lambda p: {"retire": [{"fact": handle(p, "meets at the library"), "reason": "unsourced"},
                                            {"fact": handle(p, "open in May"), "reason": "unsourced"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 0 and out["refused"] == 2


def test_an_ask_that_quotes_the_persons_own_words_is_not_self_words(env):
    ask = msg(env.store, "owner", "outbound", "Avery Stone needs your yes (#5)\\n\\nWants: remind us in ten years about "
              "the chess bet with Sam\\n\\n#5 yes / no", role="notice")
    env.graph.episode("ep-q", f"msg-{ask}", "Blatbot: Avery Stone needs your yes (#5) Wants: remind us in ten years about the chess bet with Sam #5 yes / no")
    env.graph.fact("f-q", "Avery Stone", "WANTS_REMINDER", "Sam", "Avery Stone wants a reminder in ten years about the chess bet with Sam", ["ep-q"])
    env.graph.fact("f-ci", "main branch", "FAILING", "ui check", "The main branch has been failing the ui check", ["ep-q"])
    call = model_from(lambda p: {"retire": [{"fact": handle(p, "chess bet"), "reason": "self_words"},
                                            {"fact": handle(p, "failing the ui check"), "reason": "self_words"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 0 and out["refused"] == 2


def test_tonights_facts_come_before_the_backlog_under_the_cap(env, monkeypatch):
    contaminated(env)                                   # an old backlog fact
    env.graph.facts["f-bad"]["_ts"] = NOW - 40 * 86400
    env.graph.episodes["ep-x"]["at"] = dreamgraph.iso(NOW - 40 * 86400)
    ask = msg(env.store, "owner", "outbound", "A role name is one or two words. Try: create a role called orchardists",
              role="answer")
    env.graph.episode("ep-h", f"msg-{ask}", "Blatbot: A role name is one or two words. Try: create a role called orchardists")
    env.graph.fact("f-h", "Avery Stone", "CREATED_ROLE", "Blatbot", "Avery Stone made a role called orchardists for Blatbot", ["ep-h"])
    monkeypatch.setenv("DREAM_MAX_RETIRE", "1")
    settings.invalidate()
    call = model_from(lambda p: {"retire": [{"fact": handle(p, "created a role called gardeners"), "reason": "unsourced"},
                                            {"fact": handle(p, "orchardists for Blatbot"), "reason": "self_words"}]})
    out = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    assert out["applied"] == 1
    assert env.graph.facts["f-h"]["retired"] and not env.graph.facts["f-bad"]["retired"]


def test_a_dream_left_running_by_a_restart_is_marked_at_start(env):
    call = model_from(lambda p: {})
    first = asyncio.run(dream.run(env.manager, night="2026-12-10", now=NOW, model=call))
    with env.store._lock:
        env.store._db.execute("UPDATE dreams SET outcome='running' WHERE id=?", (first["id"],))
        env.store._db.commit()
    assert dream.running(env.store)
    assert dream.recover(env.store, older_than=0) == 1 and not dream.running(env.store)
