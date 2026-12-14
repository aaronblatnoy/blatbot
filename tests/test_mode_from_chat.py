"""Changing a group's reply mode from chat, in the owner's own words.

accesscmd.match() reads the phrasing and accesscmd.handle() applies it, on every
channel. A phrasing only counts when the chat it names is one the store knows, so
ordinary talk that happens to end in "quiet" or "natural" is never taken for a
command. Throwaway sqlite store; nothing is sent anywhere."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from inkbox_claude.gate import accesscmd
from inkbox_claude.gate.store import Store

BOOK = "imessage:c1"
TEAM = "tg:-1"
HERE = ("tg:dm", "This chat")


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "gate.db"))
    s.set_thread(BOOK, "idle", "imessage", {"conversation_kind": "group", "group_title": "Book Club Group"})
    s.set_thread(TEAM, "idle", "telegram", {"conversation_kind": "group", "group_title": "Buy-side Recruiting"})
    return s


def say(store, text):
    m = accesscmd.match(text, store)
    return None if m is None else accesscmd.handle(store, SimpleNamespace(**m), here=HERE)


@pytest.mark.parametrize("text, mode", [
    ("set book club group to mention only", "mention"),
    ("put book club group on mention-only", "mention"),
    ("make book club group mention only", "mention"),
    ("mention only in book club group", "mention"),
    ("only reply when mentioned in book club group", "mention"),
    ("don't talk in book club group unless mentioned", "mention"),
    ("unmute book club group", "mention"),
    ("make the book club group chat silent", "silent"),
    ("mute book club group", "silent"),
    ("stop talking in book club group", "silent"),
    ("book club group: quiet", "silent"),
    ("blatbot, be quiet in book club group please", "silent"),
    ("book club group natural", "natural"),
    ("talk freely in book club group", "natural"),
    ("switch book club to normal", "natural"),
])
def test_his_phrasings_set_the_named_groups_mode(store, text, mode):
    store.set_response_mode(BOOK, "silent" if mode != "silent" else "natural")

    reply = say(store, text)

    assert reply is not None, text
    assert store.get_response_mode(BOOK) == mode
    assert reply.startswith(f"Book Club Group: {mode}, ")
    assert store.get_response_mode(TEAM) == ""          # the other room is untouched


@pytest.mark.parametrize("text", [
    "make it quiet",                 # "it" is inside "Recruiting": never a chat name
    "that's natural",
    "stop talking in riddles",
    "mute him",
    "keep quiet",
    "sounds natural",
    "he went silent",
    "the office is quiet",
])
def test_ordinary_talk_is_not_taken_for_a_mode_command(store, text):
    assert accesscmd.match(text, store) is None
    assert store.get_response_mode(BOOK) == "" and store.get_response_mode(TEAM) == ""


def test_all_groups_at_once(store):
    reply = say(store, "set all groups to silent")

    assert store.get_response_mode(BOOK) == "silent" and store.get_response_mode(TEAM) == "silent"
    assert reply == "All 2 group chats: silent, never speaks."


def test_listing_the_modes_groups_the_rooms_by_mode(store):
    store.set_response_mode(TEAM, "silent")

    reply = say(store, "what are the group modes?")

    assert reply.split("\n") == ["mention: Book Club Group", "silent: Buy-side Recruiting"]


def test_listing_one_mode(store):
    store.set_response_mode(TEAM, "silent")

    assert say(store, "which groups are on silent") == "silent: Buy-side Recruiting"
    assert say(store, "which groups are on natural") == "No group chats are on natural."


def test_an_unknown_chat_named_in_a_plain_set_still_gets_its_own_answer(store):
    assert say(store, "set chess club to silent") == "I could not find a group chat called chess club."
