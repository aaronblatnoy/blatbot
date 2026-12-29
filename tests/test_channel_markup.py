"""Formatting is written the way the channel a message goes out on shows it (gate/channels.py markup, render), and the
send path converts every message. The owner, 2026-12-24, of a group that read "<b>...</b>" on iMessage: "for imessage it's
* that bolds not <b>. this should be taken into account for kinds of outputs". Made-up words and addresses only."""
from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

import pytest

from inkbox_claude import gateway, tgformat
from inkbox_claude.console import api
from inkbox_claude.gate import askcard, channels, outcomes, ownertext, replydraft, runguard
from tests.test_never_ask import SURFACES, ask_on, manager
from tests.test_origin_routing import as_run
from tests.test_stay_on_channel import _clean_settings  # noqa: F401

LINK = "https://guide.example/a_b_c?x=1&y=2"
TAGGED = f'<b>Lunch near Elm Park</b>\n\n• <b>Cafe One:</b> <i>warm</i> &amp; open, <a href="{LINK}">menu</a>\n• Two'
MARKDOWN = f"**Lunch near Elm Park**\n\n- **Cafe One:** _warm_ & open, [menu]({LINK})\n- Two"
SHOWN = {
    "email": f"Lunch near Elm Park\n\n• Cafe One: warm & open, menu ({LINK})\n• Two",
    "imessage": f"Lunch near Elm Park\n\n• Cafe One: warm & open, menu ({LINK})\n• Two",
    "whatsapp": f"*Lunch near Elm Park*\n\n• *Cafe One:* _warm_ & open, menu ({LINK})\n• Two",
    "sms": f"Lunch near Elm Park\n\n• Cafe One: warm & open, menu ({LINK})\n• Two",
    "voice": "Lunch near Elm Park\n\nCafe One: warm & open, menu\nTwo",
}
SHOWN.update(form=SHOWN["email"], console=SHOWN["sms"], chat=SHOWN["sms"], telegram=TAGGED)
OTHERS = [k for k in channels.CHANNELS if k != "telegram"]


def test_every_channel_the_system_knows_says_how_formatting_is_written_there():
    known = set(ownertext.SURFACE) | set(outcomes.SURFACE_WORDS) | set(outcomes._SURFACE_ALIASES.values()) | set(
        askcard._SURFACE) | (set(api._SURFACE_WORDS) - {"text", "session"}) | set(channels.CHANNELS)
    assert not [k for k in known if channels.get(k) is None or channels.get(k).markup is None]
    assert set(SHOWN) == set(channels.CHANNELS)


@pytest.mark.parametrize("key", channels.CHANNELS)
def test_a_message_comes_out_in_its_channels_markup(key):
    out = channels.render(key, TAGGED)
    assert out == SHOWN[key]
    assert channels.render(key, out) == out             # converted once or twice, the same
    if key not in ("telegram", "email", "form"):        # a list in an email stays as its writer wrote it
        assert channels.render(key, MARKDOWN) == SHOWN[key]


@pytest.mark.parametrize("key", OTHERS)
@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize("text", [
    "<b>a</b>", "<B >a</B>", "a</b>", "<b>a", "&lt;b&gt;a&lt;/b&gt;", "&amp;lt;b&amp;gt;a", "<strong>a</strong><br/>b",
    '<a href="https://a.example/">a</a>', "<ul><li>a</li><li>b</li></ul>", "<h2>a</h2>", "<code>a</code>", "<b><i>a</i></b>"])
def test_no_tag_and_no_entity_is_left(key, exact, text):
    out = channels.render(key, text, exact=exact)
    assert "a" in out and not re.search(r"</?\w+[^>]*>|&(?:amp|lt|gt|quot);", out), out


@pytest.mark.parametrize("key", OTHERS)
def test_what_is_no_markup_is_left_alone(key):
    for text in ("5 * 3 is 15", "a < b and c > d", "snake_case_name", "one * star", "Dana <dana@example.com>", "it's 5* rated",
                 LINK, "R&D"):
        assert channels.render(key, text) == text


def test_telegram_is_unchanged():
    assert channels.render("telegram", TAGGED) is TAGGED or channels.render("telegram", TAGGED) == TAGGED
    text, ents = tgformat.format_text(channels.render("telegram", "<b>Lunch</b> &amp; <i>tea</i>"))
    assert text == "Lunch & tea" and [e["type"] for e in ents] == ["bold", "italic"]


# -- the send path -------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("surface", SURFACES)
async def test_a_runs_answer_leaves_the_outbox_in_its_channels_markup(tmp_path, monkeypatch, surface):
    m, channel = manager(tmp_path, monkeypatch)
    req = ask_on(m, surface)
    await as_run(req, outcomes.send_message({"to": "requester", "text": TAGGED}, m, req))
    assert channel.sent
    for _, text, mode, _ in channel.sent:
        if mode == "telegram":
            assert "<b>" in text
        elif "group" in surface:
            assert text == SHOWN[mode]
        else:           # his own chat: the house rules for a reply to him lay it out first
            assert not channels.has_tags(text) and "&amp;" not in text and "Cafe One:" in text and LINK in text, text
    await m.close_all()


class Line:
    """The connection's own identity: records what each channel is handed."""
    id, agent_handle = "i", "h"

    def __init__(self):
        self.got = {}

    def __getattr__(self, name):
        if not name.startswith("send_"):
            raise AttributeError(name)
        return lambda **kw: self.got.setdefault(name, []).append(kw) or SimpleNamespace(id="1")


@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.parametrize("mode,call", [("imessage", "send_imessage"), ("sms", "send_text"), ("email", "send_email"),
                                       ("whatsapp", "send_whatsapp")])
def test_the_channel_itself_is_never_handed_a_tag(mode, call, exact):
    """Past the Outbox too (a fallback, a send with the Outbox off): the last function before the provider converts."""
    line = Line()
    g = SimpleNamespace(_identity=line, _inkbox=SimpleNamespace(get_identity=lambda name: line), cfg=SimpleNamespace(identity="x"),
                        _active_call_ws={})
    meta = {"conversation_id": "c", "to": "dana@example.com", **({"_prepared_exact": True} if exact else {})}
    asyncio.run(gateway.InkboxGateway.send_to_contact(g, "c", TAGGED, mode, meta))
    sent = line.got[call][0]
    assert (sent.get("text") or sent.get("body_text")) == SHOWN[mode]


def test_the_writer_is_told_its_channels_markup():
    for ch in channels.CHANNELS.values():
        assert ch.markup.said in channels.form(ch)
        assert ch.markup.said in replydraft.direct_system(ch) or channels.form(ch) in replydraft.direct_system(ch)
    # iMessage shows an asterisk as an asterisk (2026-12-29: "i want those gone"): its writer is told to use none.
    said = channels.form(channels.get("imessage"))
    assert "no asterisks" in said and "*bold*" not in said and "<b>" not in said
    assert "*" not in channels.render("imessage", "*Yes, it does*\n\n• *Works with your stack:* it does.")
    assert channels.markup_line("imessage") == f"Formatting on iMessage: {channels.get('imessage').markup.said}."


def test_a_run_is_told_the_markup_of_the_chat_it_answers(tmp_path, monkeypatch):
    from inkbox_claude.gate import executor
    from inkbox_claude.gate.store import Request, sha256
    seen = {}

    async def query(prompt, options):
        seen["prompt"] = prompt
        if not isinstance(prompt, str):
            async for first in prompt:          # a stream that stays open for his later messages
                seen["prompt"] = str(first)
                break
        return
        yield
    monkeypatch.setattr(executor, "query", query)
    req = Request(id=5, chat_id="c", sender="s", sender_name="", mode="imessage", subject="", original_message="m", summary="m",
                  scopes=["web"], prompt="m", prompt_sha256=sha256("m"), state="approved", revision=0, status=None,
                  raw_output=None, created_at=0, updated_at=0)
    asyncio.run(executor.Executor(mcp_server=None, cwd=str(tmp_path)).run(req, context="", prior_work=""))
    assert "Formatting on iMessage: plain words only" in seen["prompt"]
