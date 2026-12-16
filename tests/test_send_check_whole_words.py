"""The message-send check reads the words of a tool's name, never letters inside another word.

"thread" contains "read", "spreadsheet" contains "read", "target" contains "get", "account" contains "count":
any of those used to make the check skip a tool that sends a message ("reply_to_thread" was judged "not a send"
and would have gone out without the hold a send gets). A read marker now counts only as a whole word of the
short name (split on _ - . and camelCase), and every real read, draft and removal stays exactly as it was.

Each row: tool name, what is_outbound_message said on the base commit, what it must say now."""

from __future__ import annotations

import pytest

from inkbox_claude.gate import jevagent
from inkbox_claude.gate.jevagent import is_outbound_message

# (name, verdict before this change, verdict now)
TABLE = [
    ("get_thread", False, False),
    ("read_thread", False, False),
    ("list_threads", False, False),
    ("get_gmail_thread_content", False, False),
    ("get_gmail_threads_content_batch", False, False),
    ("search_messages", False, False),
    ("read_message", False, False),
    ("search_gmail_messages", False, False),
    ("list_messages", False, False),
    ("get_messages", False, False),
    ("unread_messages", False, False),
    ("mark_post_read", False, False),
    ("getMessages", False, False),
    ("readThread", False, False),
    ("listThreads", False, False),
    ("getmessages", False, False),
    ("listmessages", False, False),
    ("mcp__chat__read_thread", False, False),
    ("tg_read_chat", False, False),
    ("tg_search", False, False),
    ("get_message_count", False, False),
    ("message_history", False, False),
    ("recent_messages", False, False),
    ("delete_message", False, False),
    ("remove_message", False, False),
    ("modify_gmail_message_labels", False, False),
    ("check_message", False, False),
    ("post_message", True, True),
    ("send_dm", True, True),
    ("send_sms", True, True),
    ("send_message", True, True),
    ("send_email", True, True),
    ("send_gmail_message", True, True),
    ("reply_chat", True, True),
    ("reply_discussion", True, True),
    ("forward_message", True, True),
    ("sendMessage", True, True),
    ("imessage_send", True, True),
    ("tg_send", True, True),
    ("admin_send", True, True),
    ("adm_message", True, True),
    ("send_admin_dm", True, True),
    ("create_draft", False, False),
    ("draft_gmail_message", False, False),
    ("draft_message", False, False),
    ("stage_message", False, False),
    ("schedule_send", False, False),
    ("send_draft", False, False),
    ("claude_session_send", False, False),
    ("mac_messages", False, False),
    ("mac_messages_read", False, False),
    ("send_message_settings", False, False),
    ("spreadsheet_update", False, False),
    ("thread_archive", False, False),
    ("breadcrumb_add", False, False),
    ("mark_thread_unread", False, False),
    ("reply_to_thread", False, True),
    ("send_thread_reply", False, True),
    ("mcp__chat__reply_to_thread", False, True),
    ("mcp__mail__send_thread_reply", False, True),
    ("mcp__chat__post_thread_message", False, True),
    ("mcp__chat__reply_in_thread", False, True),
    ("mcp__chat__forward_thread", False, True),
    ("mcp__chat__publish_thread", False, True),
    ("replyToThread", False, True),
    ("threadReply", False, True),
    ("postMessageToThread", False, True),
    ("spread_message", False, True),
    ("widget_send_message", False, True),
    ("target_send", False, True),
    ("budget_send", False, True),
    ("account_send_message", False, True),
    ("account_message", False, True),
    ("thread_message", False, True),
    ("threadmessages", False, True),
]


@pytest.mark.parametrize("name,before,after", TABLE)
def test_verdict_table(name, before, after):
    assert is_outbound_message(name, {}) is after


def test_only_sends_with_a_read_word_inside_another_word_changed():
    changed = {n for n, before, after in TABLE if before != after}
    assert all(after and not before for n, before, after in TABLE if n in changed)
    for n in changed:
        words = jevagent._name_words(n.split("__")[-1])
        # Each changed name has no read marker as a whole word: the letters sat inside "thread", "spreadsheet",
        # "target", "budget", "widget" or "account".
        assert not jevagent._says_not_send(n.split("__")[-1]), n
        assert any(m in w for w in words for m in ("read", "get", "count")), n


@pytest.mark.parametrize("name", ["reply_to_thread", "mcp__chat__reply_to_thread", "mcp__mail__send_thread_reply",
                                  "replyToThread", "mcp__chat__forward_thread", "mcp__chat__publish_thread"])
def test_thread_sends_are_held_with_or_without_arguments(name):
    assert is_outbound_message(name, {})
    assert is_outbound_message(name, {"thread_id": "t1", "text": "hello"})


@pytest.mark.parametrize("name", ["get_thread", "read_thread", "list_threads", "get_gmail_thread_content",
                                  "mcp__chat__read_thread", "search_messages", "unread_messages"])
def test_thread_reads_stay_reads_with_arguments(name):
    assert not is_outbound_message(name, {"thread_id": "t1"})


@pytest.mark.parametrize("short,words", [
    ("reply_to_thread", ["reply", "to", "thread"]),
    ("getGmailThreadContent", ["get", "gmail", "thread", "content"]),
    ("sendSMS", ["send", "sms"]),
    ("list-threads.v2", ["list", "threads", "v2"]),
    ("XMLHttpRequest", ["xml", "http", "request"]),
])
def test_name_words(short, words):
    assert jevagent._name_words(short) == words


@pytest.mark.parametrize("short,expected", [
    ("thread", False), ("spreadsheet", False), ("breadcrumb", False), ("target", False), ("budget", False),
    ("account", False), ("widget", False), ("reader", False),
    ("read", True), ("reads", True), ("reading", True), ("get", True), ("list", True), ("lists", True),
    ("searches", True), ("staged", True), ("drafts", True), ("removing", True), ("counts", True),
    ("getmessages", True), ("listMessage", True),
])
def test_read_markers_are_whole_words(short, expected):
    assert jevagent._says_not_send(short) is expected
