"""QA pass 3 (2026-12-11): neutral session names, a photo as a thumbnail handle, tool results in plain words,
raw failures in plain words, a waiting line that says what it waits on, the stand-in avatar."""
import asyncio
import json
import os

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude.console import api, routes
from inkbox_claude.console import workstreams as console_ws
from inkbox_claude.gate import cleantext as c
from inkbox_claude.gate import workstreams as ws
from inkbox_claude.gate.store import Store


def test_a_tool_result_is_one_plain_sentence():
    raw = ("Respond to the invite -> WRITES PERFORMED: manage_event({\"action\": \"rsvp\", \"response\": \"accepted\"})\n"
           "- manage_event:\nSuccessfully updated RSVP for 'HVC: Startup Bootcamp IV' (ID: abc4defghij8klmno9pqrs0tuv) "
           "to 'accepted' for someone@example.edu.\nSTATUS: OK")
    assert c.clean_text(raw) == "Respond to the invite -> Accepted HVC: Startup Bootcamp IV."
    assert c.plain_write_result(raw).endswith("Accepted HVC: Startup Bootcamp IV.")
    bare = "Successfully updated RSVP for 'HVC: Startup Bootcamp IV' (ID: abc4defghij8klmno9pqrs0tuv) to 'accepted' for someone@example.edu."
    assert c.clean_text(bare) == "Accepted HVC: Startup Bootcamp IV."
    assert "abc4" not in c.clean_text("Created the event (ID: abc4defghij8klmno9pqrs0tuv) id=abc123def and token 9f3k2j8x7q1m4n5b6v7c8z")


def test_the_run_result_of_a_confirmed_call_is_stored_plain():
    from inkbox_claude.gate.manager import _clean_result
    raw = ("WRITES PERFORMED: manage_event({\"action\": \"rsvp\"})\n- manage_event:\nSuccessfully updated RSVP for "
           "'HVC: Startup Bootcamp IV' (ID: abc4defghij8klmno9pqrs0tuv) to 'accepted' for a@b.example.edu.\nSTATUS: OK")
    assert _clean_result(raw) == "Accepted HVC: Startup Bootcamp IV."


def test_raw_failure_shapes_become_plain_sentences():
    git = ("Dev work failed: could not clone owner/repo: ERROR: Repository not found.\nfatal: Could not read from remote repository.\n\n"
           "Please make sure you have the correct access rights and the repository exists.")
    assert c.failure_line(git) == "Could not open that repository."
    assert c.failure_line("Please make sure you have the correct access rights and the repository exists.") == "Could not open that repository."
    assert c.failure_line("HTTP 503 Service Unavailable") == "The service had a problem on its side."
    assert c.failure_line("request failed with status 401") == "The service refused the sign-in."
    assert c.failure_line("operation timed out after 60s") == "It took too long and was stopped."
    assert c.failure_line("I've hit a usage limit and resets 3pm") == "The usage limit was reached."
    assert c.failure_line("fatal: something odd happened here today") == c.DID_NOT_FINISH
    for out in (c.failure_line(git), c.failure_line("HTTP 503")):
        assert "fatal" not in out and "git" not in out.lower()


def test_an_attachment_line_is_a_photo_handle_never_a_file_name():
    raw = ("@blatbot, where is this?\n[Attachments received — saved locally. Use the Read tool to view images/files:]\n"
           "- /home/user/.inkbox-claude/media/whatsapp-75c20000-aaaa-4aaa-8aaa-aaaaaaaa0004-0.jpg (image/jpeg)\n"
           "- /home/user/.inkbox-claude/media/notes.pdf (application/pdf)\n")
    out = c.clean_text(raw)
    assert "whatsapp" not in out and "image/jpeg" not in out and ".jpg" not in out and "notes.pdf" not in out
    ref = c.photo_ref("/home/user/.inkbox-claude/media/whatsapp-75c20000-aaaa-4aaa-8aaa-aaaaaaaa0004-0.jpg")
    assert f"[photo {ref}]" in out and "[attachment]" in out
    # a second pass over the same text keeps the handle (the response middleware runs the cleaner again)
    assert c.clean_text(out, ids=True) == out
    # a preview cut in the middle of the block shows no half a path
    cut = c.clean_text("[Attachments received — saved locally. Use the Read tool to view images/files:]\n- /home/user/.inkbox-claude/me")
    assert "inkbox" not in cut and cut == "[attachment]"


def _index(tmp_path, monkeypatch, entries):
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "index.json").write_text(json.dumps(entries))


def test_a_kept_photo_is_served_by_its_handle_and_a_phi_chat_never(tmp_path, monkeypatch):
    ok = tmp_path / "media" / "whatsapp-aaa-0.jpg"
    ok.parent.mkdir()
    ok.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    phi = tmp_path / "media" / "whatsapp-bbb-0.jpg"
    phi.write_bytes(b"\xff\xd8\xff\xe0fakejpeg2")
    _index(tmp_path, monkeypatch, {
        "20261210-a.jpg": {"original_name": "photo.jpg", "chat": "Book Club", "content_type": "image/jpeg", "path": str(ok)},
        "20261210-b.jpg": {"original_name": "photo.jpg", "chat": "Riverton Derm front desk", "content_type": "image/jpeg", "path": str(phi)},
    })
    got = api.media_lookup(c.photo_ref(str(ok)))
    assert got["path"] == str(ok) and got["mime"] == "image/jpeg"
    assert api.media_lookup(c.photo_ref(str(phi))) == {"phi": True}
    assert api.media_lookup(c.photo_ref("/nope/missing.jpg")) == {}
    assert api.media_lookup("../../etc/passwd") == {}

    async def run():
        class M:
            store = None
        app = web.Application()
        app.router.add_get("/console/api/media", routes.get_media)
        async with TestClient(TestServer(app)) as client:
            r = await client.get("/console/api/media", params={"ref": c.photo_ref(str(ok))})
            assert r.status == 200 and r.headers["Content-Type"] == "image/jpeg" and (await r.read()).startswith(b"\xff\xd8")
            assert (await client.get("/console/api/media", params={"ref": c.photo_ref(str(phi))})).status == 403
            assert (await client.get("/console/api/media", params={"ref": "ph-000000000000"})).status == 404
    asyncio.run(run())


def test_a_bot_with_no_picture_gets_a_stand_in_image():
    class Cfg:
        base_url = "http://127.0.0.1:1"
        identity = "none"
        api_key = "k"

    class Gw:
        cfg = Cfg()

    async def run():
        routes._avatar_cache.update(at=0.0, body=b"", type="", miss=0.0)
        app = web.Application()
        app["console.gateway"] = Gw()
        app.router.add_get("/console/api/avatar", routes.get_avatar)
        async with TestClient(TestServer(app)) as client:
            r = await client.get("/console/api/avatar")
            body = await r.text()
            assert r.status == 200 and r.headers["Content-Type"].startswith("image/svg+xml") and body.startswith("<svg")
            assert "<text" not in body
    asyncio.run(run())


def test_a_neutral_title_is_stored_once_and_a_hand_set_name_is_never_overwritten(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "g.db"))
    raw = "fucking push the Contoso prospecting email campaign live password: Xk4tTT882!"
    t = store.create_task(raw)
    calls = []

    async def fake(system, prompt):
        calls.append(prompt)
        assert "neutral title" in system
        return json.dumps({"workstream": "Contoso", "title": "Push prospecting email campaign live" if len(calls) == 1
                           else "A different later title"})
    monkeypatch.setattr("inkbox_claude.gate.prepare.ask_model", fake)
    monkeypatch.setenv("WORKSTREAMS", "1")
    asyncio.run(ws.refine(store, t["id"], raw, ""))
    rows = api.tasks(store)
    assert rows[0]["title"] == "Push prospecting email campaign live"
    assert store.title_by(t["id"]) == "model"
    # never recomputed
    asyncio.run(ws.refine(store, t["id"], raw, ""))
    assert api.tasks(store)[0]["title"] == "Push prospecting email campaign live"
    # a hand-set name wins, and a later model title cannot replace it
    assert store.set_display_title(t["id"], "My own name", "owner")
    assert not store.set_display_title(t["id"], "Something else", "model")
    assert api.tasks(store)[0]["title"] == "My own name"
    out = api.rename_task(store, {"id": t["id"], "title": "Renamed by hand again"})
    assert out["title"] == "Renamed by hand again" and api.tasks(store)[0]["title"] == "Renamed by hand again"


def test_a_model_title_that_quotes_or_swears_is_not_used():
    assert ws.neutral_title("Push the prospecting email batch live") == "Push the prospecting email batch live"
    assert ws.neutral_title("fucking push it live") == ""
    assert ws.neutral_title("Login with password Xk4tTT882!") == ""
    assert len(ws.neutral_title("one two three four five six seven eight nine").split()) <= 6
    assert ws.neutral_title("Hi") == ""


def test_a_waiting_line_says_what_it_waits_on():
    held = {"status_json": json.dumps({"confirm": {"about": ["Bruno"]}}), "summary": ""}
    assert console_ws.waiting_text(held) == "Your yes to send to Bruno"
    assert console_ws.waiting_text({"status_json": json.dumps({"hold_reason": "usage limit"}), "summary": ""}) == "The usage limit to lift"
    assert console_ws.waiting_text({"status_json": "{}", "summary": ""}, "Robin") == "Your reply"
    assert console_ws.waiting_text({"status_json": "{}", "summary": ""}, "Dana") == "Dana's reply"
    assert console_ws.waiting_text({"status_json": "{}", "summary": "Send the deck to Dana."}, "nobody") == "Send the deck to Dana."
    assert console_ws.waiting_text({"status_json": "{}", "summary": ""}, "") == ""


def test_fenced_code_in_a_message_body_is_kept_for_the_page_and_removed_from_titles_and_failures():
    body = "Here it is:\n```json\n{\"node_id\": \"MDQ6VXNlcjE=\", \"login\": \"octo\"}\n```\nand code:\n```python\nprint(1)\n```"
    assert "```json" in c.clean_text(body, code=True) and "print(1)" in c.clean_text(body, code=True)
    assert "```" not in c.clean_text(body)                       # a title or a failure line never carries it
    out = c.clean_data({"rows": [{"text": body, "summary": body}]})
    assert "```json" in out["rows"][0]["text"]                   # a message body keeps it
    assert "```" not in out["rows"][0]["summary"]
    assert "print(1)" not in c.clean_title(body)


def test_code_keeps_its_indentation_inside_a_fence():
    body = "Here:\n```python\ndef add(a, b):\n    return a + b\n```\n   done   now"
    out = c.clean_text(body, code=True)
    assert "    return a + b" in out and out.endswith("done now")
    assert "return a + b" in c.clean_data({"text": body})["text"] and "    return a + b" in c.clean_data({"text": body})["text"]
"""A failed line in a thread (QA pass 3, follow-up): one plain sentence of the run's own result, never the person's words."""
from inkbox_claude.gate import cleantext as c


def test_a_failed_ledger_line_is_the_runs_result_in_plain_words():
    assert c.failure_event_line("Interrupted by a restart: fuck bro blatbot youre selling") == "A restart stopped it."
    assert c.failure_event_line("And going forward, um... can you set it up -> I can't make this change: setting Tech & SI's WhatsApp "
                                "chat mode requires the chat-admin tool, which isn't in this task's granted access") == c.DID_NOT_FINISH
    assert c.failure_event_line("Reply to Dana -> Please make sure you have the correct access rights and the repository exists.") == \
        "Could not open that repository."
    assert c.failure_event_line("deploy -> The calendar service did not answer in time, so nothing was booked") == \
        "The calendar service did not answer in time, so nothing was booked."
    for bad in ("I can't act on this request currently.", "fuck this is not working at all today", "x " * 80):
        assert c.failure_line(bad) == c.DID_NOT_FINISH, bad


def test_a_photo_in_a_session_or_workstream_that_may_concern_patient_data_is_never_served(tmp_path, monkeypatch):
    from inkbox_claude.console import api
    from inkbox_claude.gate import workstreams as wsmod
    from inkbox_claude.gate.store import Store
    media = tmp_path / "media"
    media.mkdir()
    pic = media / "whatsapp-aaa-bbb-0.jpg"
    pic.write_bytes(b"\xff\xd8\xff\xe0x")
    monkeypatch.setenv("FILE_STORE_DIR", str(tmp_path / "files"))
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "index.json").write_text(json.dumps({
        "20261210-a.jpg": {"original_name": "photo.jpg", "chat": "Book Club", "content_type": "image/jpeg", "path": str(pic)}}))
    store = Store(str(tmp_path / "g.db"))
    wsmod.ensure(store)
    task = store.create_task("approve this")
    store.task_event(task["id"], "inbound", f"approve this\n- {pic} (image/jpeg)", chat_id="owner")
    ref = c.photo_ref(str(pic))
    wsmod.set_task(store, task["id"], "Book Club", "rule")
    assert api.media_lookup(ref, store)["path"] == str(pic)
    wsmod.set_task(store, task["id"], "Riverton Derm", "rule", force=True)
    assert api.media_lookup(ref, store) == {"phi": True}


def test_a_title_cut_inside_an_attachments_block_is_clean():
    assert c.clean_title("approve this [Attachments received \u2014 saved locally. Use the Read tool to view images/files:]\n- /x/a.jpg (image/jpeg)") == "Approve this"
    assert c.clean_title("approve this [Attachments received \u2014 saved locally") == "Approve this"
    assert c.clean_text("hi [Attachments received \u2014 saved locally. Use the Read") == "hi [attachment]"


def test_a_title_flattened_with_the_attachments_listing_is_only_the_head_of_the_message():
    raw = "approve this [Attachments received \u2014 saved locally. Use the Read tool to view images/files:] - /home/user/.inkbox-claude/media/whatsapp-756edfa5-32db"
    assert c.clean_title(raw) == "Approve this"
    assert c.clean_title("[Attachments received \u2014 saved locally. Use the Read tool:] - /x/a.jpg (image/jpeg)") == "Photo"


def test_a_waiting_line_names_the_person_not_the_words_that_came_with_them():
    held = {"status_json": json.dumps({"confirm": {"about": ["Luke Ashworth: photo / Correct / Robin did you confirm that this indeed did work for him?"]}}), "summary": ""}
    assert console_ws.waiting_text(held) == "Your yes to send to Luke Ashworth"
