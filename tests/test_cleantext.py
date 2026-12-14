"""One cleaner for every text the console shows (gate/cleantext.py): secrets masked, Blatbot's own
wrapper text removed, titles short and whole, failure lines plain. Every secret here is made up."""
import asyncio
import json

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from inkbox_claude.console import api, routes
from inkbox_claude.console import workstreams as console_ws
from inkbox_claude.gate import cleantext as c
from inkbox_claude.gate import ownertext, workstreams as ws
from inkbox_claude.gate.store import Store

MASK = c.MASK
PW = "Xk4tTT882!"          # made up
PW2 = "Mnop0192$x"         # made up


def test_a_password_after_the_word_is_masked_however_it_is_written():
    for text in (f"protect it with a password. {PW} (or something better)",
                 f"password-protected ({PW} or better)", f"password-gated ({PW} or better)", f"password-locked {PW2}",
                 f"the password is {PW}", f"password: {PW}", f"password = '{PW}'", f'Password "{PW}"',
                 f"pw {PW}", f"login is {PW2}", f"my passcode: {PW2}"):
        out = c.mask_secrets(text)
        assert PW not in out and PW2 not in out, text
        assert MASK in out, text


def test_key_formats_and_tokens_are_masked():
    for secret in ("sk-abcdefghijklmnopqrstuvwxyz012345", "ghp_" + "a1B2" * 8, "xoxb-1234567890-abcdefghij",
                   "AKIA" + "ABCDEFGHIJKLMNOP", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.abcDEF123",
                   "bearer abcdefghijklmnopqrstuvwx"):
        assert secret.split(" ")[-1] not in c.mask_secrets(f"use {secret} now"), secret
    assert PW2 not in c.mask_secrets(f"token={PW2}")
    assert "1234" not in c.mask_secrets("the PIN is 1234")


def test_a_sentence_that_only_mentions_the_word_is_left_alone():
    for text in ("Please reset my password", "reset my password and tell me when it is done",
                 "password-protected frontend with search", "Set a password for the site",
                 "The password is required for this page", "Confirm login works", "key points of the deck",
                 "Set/send initial password", "what is the PIN number policy", "token usage is high",
                 "Visit brain.example.us and check the key: results"):
        assert c.mask_secrets(text) == text, text


def test_reply_header_and_counter_are_removed():
    raw = "--- THE MESSAGE THIS REPLIES TO: Blatbot (@xy_blatbot, a bot), Fri 00:16 --- 1/6 Prospecting emails going out · live Contoso."
    assert c.clean_text(raw) == "Prospecting emails going out · live Contoso."
    both = ("--- THE MESSAGE THIS REPLIES TO: Dana, Mon 09:00 ---\nsee the deck\n"
            "--- END OF THE REPLIED-TO MESSAGE; the request below is about it ---\nmake it shorter")
    assert c.clean_text(both) == "make it shorter"


def test_inkbox_header_and_image_wrapper_are_removed():
    assert "inkbox" not in c.clean_text("[inkbox:group_whatsapp conversation_id=abc from=+1 group='G'] hello there")
    cut = "[photo, image file: AQAD1234.jpg automatic description (a small local model; can be wrong, the image itsel"
    assert c.clean_text(cut) == "Photo"
    whole = "[photo, image file: /x/a.jpg\nautomatic description (a small local model; can be wrong, the image itself is what counts):\nA cat.\n]\nwhat is this"
    assert c.clean_text(whole) == "Photo\nwhat is this"
    for out in (c.clean_text(cut), c.clean_text(whole)):
        assert "automatic description" not in out


def test_run_receipts_and_tool_names_are_removed():
    raw = ("The result is ready.\nDone via Jev agent in 12.2s (3 tool call(s), 1 Jev judgment(s), 0 prose call(s)).\n"
           "WRITES PERFORMED: none. Nothing was sent, created, changed or deleted.\n"
           "Done via Jev agent in 12.2s (3 tool call(s), 1 Jev judgment(s), 0 prose call(s)).")
    out = c.clean_text(raw)
    assert out == "The result is ready."
    assert "mcp__" not in c.clean_text("it called mcp__playwright__browser_click twice")


def test_failure_lines_are_one_plain_sentence():
    dump = ("locator.click: Timeout 30000ms exceeded.\nCall log:\n  - waiting for locator('#go')\n"
            "await page.locator('#go').click({ timeout: 30000 })\n    at foo (a.js:3:4)")
    assert c.failure_line(dump) == "It took too long and was stopped."
    assert c.failure_line("mcp__playwright__browser_click failed: TimeoutError") == "It took too long and was stopped."
    assert c.failure_line("await page.locator('#go').click()\nat foo (a.js:3:4)") == c.DID_NOT_FINISH
    assert c.failure_line("Failed: The calendar service was not reachable, so nothing was booked") == \
        "The calendar service was not reachable, so nothing was booked."


def test_titles_are_short_whole_and_never_the_raw_message():
    raw = f"@xy_blatbot create brain.example.us which is basically like a visualization of our legal brain. protect it with a password. {PW} (or something better if w"
    t = c.clean_title(raw)
    assert PW not in t and len(t.split()) <= 8 and not t.endswith(("...", "…"))
    assert t == "Create brain.example.us which is basically like a visualization"
    # a generated summary is used when the first message is long
    from_summary = c.clean_title(raw, "Building a thin password-protected frontend for the legal brain. Checking now.")
    assert from_summary == "Building a thin password-protected frontend for the legal"
    assert c.clean_title("Book dentist") == "Book dentist"
    assert c.clean_title("--- THE MESSAGE THIS REPLIES TO: Blatbot (@xy_blatbot, a bot), Fri 00:16 --- 1/6 Prospecting emails going out · live Contoso.") \
        == "Prospecting emails going out · live Contoso"
    assert c.clean_title("[photo, image file: AQAD.jpg automatic description (a small local model; can be wrong, the image itsel") == "Photo"
    long = "word " * 40
    assert len(c.clean_title(long).split()) <= 8


def test_whole_sentences_never_cut_midway():
    text = "First sentence here. Second sentence follows it. Third one is the long tail of the text."
    out = c.whole_sentences(text, 50)
    assert out == "First sentence here. Second sentence follows it."
    assert c.uncut("A whole sentence that is long enough to count here. And another one that gets cut mid sentence because the lim") == \
        "A whole sentence that is long enough to count here."


def test_the_card_text_helpers_never_quote_a_secret():
    assert PW not in ownertext.one_line(f"the password is {PW}")
    assert PW not in ownertext.quote(f"use password {PW} for the site")
    assert PW not in ownertext.compose("fyi", "Heads up", facts=[("Said", f"password: {PW}")], body=f"pw {PW}")


def test_clean_data_cleans_a_whole_read_model_by_field():
    data = {"title": "x " * 30, "summary": f"the password is {PW}",
            "rows": [{"kind": "Failed", "text": "await page.click('#a')\nat f (a.js:1:2)"}], "id": 7, "count": 3,
            "note": "keep it"}
    out = c.clean_data(data)
    assert PW not in json.dumps(out) and out["id"] == 7 and out["count"] == 3 and out["note"] == "keep it"
    assert len(out["title"].split()) <= 8
    assert out["rows"][0]["text"] == c.DID_NOT_FINISH


def test_task_lists_followups_and_threads_come_back_clean(tmp_path):
    store = Store(str(tmp_path / "g.db"))
    raw = f"--- THE MESSAGE THIS REPLIES TO: Blatbot (@xy_blatbot, a bot), Fri 00:16 --- 1/6 Prospecting emails going out. Please protect the site with a password. {PW} (or better)"
    t = store.create_task(raw)
    store.set_task_summary(t["id"], f"A thin password-protected frontend, password {PW}. Checking.")
    rows = api.tasks(store)
    blob = json.dumps(c.clean_data(rows))
    assert PW not in blob and "THE MESSAGE THIS REPLIES TO" not in blob
    assert all(len(str(r["title"]).split()) <= 8 for r in rows)
    # the stored clean title is kept and reused
    again = store._db.execute("SELECT display_title FROM tasks WHERE id=?", (t["id"],)).fetchone()["display_title"]
    assert again == rows[0]["title"] and again
    # nothing stored in a title or summary holds the secret
    stored = store._db.execute("SELECT title, summary FROM tasks WHERE id=?", (t["id"],)).fetchone()
    assert PW not in stored["title"] and PW not in stored["summary"]


def test_the_response_middleware_cleans_every_json_answer():
    async def run():
        async def handler(request):
            return web.json_response({"summary": f"password: {PW}", "rows": [{"title": "t " * 20}]})

        async def plain(request):
            return web.Response(text=f"password: {PW}", content_type="text/plain")
        app = web.Application(middlewares=[routes.clean_responses])
        app.router.add_get("/console/api/x", handler)
        app.router.add_get("/other", handler)
        app.router.add_get("/console/api/plain", plain)
        async with TestClient(TestServer(app)) as client:
            body = await (await client.get("/console/api/x")).text()
            assert PW not in body and MASK in body
            assert len(json.loads(body)["rows"][0]["title"].split()) <= 8
            assert PW in await (await client.get("/other")).text()          # only the console API is cleaned
            assert PW in await (await client.get("/console/api/plain")).text()
    asyncio.run(run())
