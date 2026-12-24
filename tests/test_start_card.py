"""A plain instruction from the owner runs as his request; the start card is only for a message that may or
may not be asking for work, and it says what would start. A request is named for the work in his terms:
never a question, never a linked task's older ask."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.gate import wording
from inkbox_claude.gate.router import RouterOutput
from tests import cardcases
from tests.test_gate import make_manager, approver_meta, _jev_first

# The shape of the 2026-12-15 message: an instruction with a typo, then a closing "send update when done".
FILTERS_ASK = "for donors tab please add filters at a hgiher level of granularity than we have now. send update when doe."
# A task titled by an old first message: a question, then a teammate's ask pasted after it.
OLD_TITLE = ("is this done? Sam, build a Donors tab under My desk. The goal: type in any company or sector "
             "and get a ranked list of the donors most likely to")


async def _settle(m):
    for _ in range(50):
        await asyncio.sleep(0.01)
        if m.executor.ran:
            return


def test_a_plain_instruction_is_never_a_start_card_and_its_title_names_the_filters_work(tmp_path):
    m, sent = make_manager(tmp_path)
    picker = _jev_first(m, choice="new")
    picker.action = False      # the judgment misses it; the writer twice says it is doing the work
    picker.judge_reply = AsyncMock(return_value={"promises_action": True, "is_acknowledgement": True})
    m.router.next = RouterOutput(reply="On it, adding finer filters.", task_title="Finer Donors tab filters")

    async def go():
        await m.get("robin").handle_inbound(FILTERS_ASK, "imessage", approver_meta())
        await _settle(m)
    asyncio.run(go())
    reqs = [m.store.get_request(i) for i in m.executor.ran]
    assert len(reqs) == 1, "his instruction runs as his request"
    req = reqs[0]
    assert not (req.status or {}).get("confirm_start")
    assert not [r for r in m.store.pending() if (r.status or {}).get("confirm_start")]
    assert "filters" in req.summary.lower()
    assert not wording.is_question_title(req.summary)


def test_a_vague_message_still_gets_the_start_card_and_its_text_names_the_work(tmp_path, monkeypatch):
    m, sent = make_manager(tmp_path)
    picker = _jev_first(m, choice="new")
    picker.action = False
    picker.judge_reply = AsyncMock(return_value={"promises_action": True, "is_acknowledgement": True})
    m.router.next = RouterOutput(reply="On it. I will build the donors tab.", task_title="Donors tab build")

    async def go():
        await m.get("robin").handle_inbound("the donors tab.", "imessage", approver_meta())
    asyncio.run(go())
    reqs = m.store.pending()
    assert len(reqs) == 1 and reqs[0].status.get("confirm_start")
    assert reqs[0].summary == "Donors tab build"
    assert not m.executor.ran

    # The card as it arrives: the work's name, then what would start in words, then Go. Never a bare title.
    owner, out = cardcases.owner_manager(tmp_path / "card", monkeypatch)
    req = cardcases.request(owner, "the donors tab.", summary="Donors tab build", status={"confirm_start": True})
    asyncio.run(owner.send_approval_text(req))
    got = cardcases.read_back(owner, out, owner.store.get_request(req.id))
    head, _, words = got["telegram"].partition("\n\n")
    assert head == "Donors tab build"
    assert words.strip() and "donors tab" in words.lower()
    assert got["buttons"] == ["Start"]


def test_a_linked_tasks_old_ask_never_appears_in_the_new_requests_summary(tmp_path):
    m, sent = make_manager(tmp_path)
    old = m.store.create_task(OLD_TITLE)
    picker = _jev_first(m, choice=f"T{old['id']}")
    picker.action = True
    for writer_title in (None, "Is this done?", "Finer Donors tab filters"):
        m.executor.ran.clear()
        m.router.next = RouterOutput(reply="On it.", task=f"T{old['id']}", task_title=writer_title)

        async def go():
            await m.get("robin").handle_inbound(FILTERS_ASK, "imessage", approver_meta())
            await _settle(m)
        asyncio.run(go())
        req = m.store.get_request(m.executor.ran[-1])
        assert "sam" not in req.summary.lower() and "goal" not in req.summary.lower(), req.summary
        assert "is this done" not in req.summary.lower(), req.summary
        assert not wording.is_question_title(req.summary), req.summary
        assert "filters" in req.summary.lower(), req.summary


@pytest.mark.parametrize("message", [
    FILTERS_ASK,
    "please fix the export button. send update when done",
    "add the new column and let me know when it's done",
    "send update when done",
])
@pytest.mark.parametrize("writer_title", [None, "", "Is this done", "is this done?", "Did it finish?"])
def test_send_update_when_done_never_yields_a_question_title(message, writer_title):
    for task_title in (None, OLD_TITLE, "Is this done"):
        name = wording.request_name(writer_title, message, task_title)
        assert name and not wording.is_question_title(name), (writer_title, message, task_title, name)
        assert "is this done" not in name.lower()
        assert not wording.is_question_title(wording.work_name(name))


def test_what_counts_as_a_plain_instruction():
    for text in (FILTERS_ASK, "build the donors tab.", "can you check the venue?", "please send the deck to Sam",
                 "rename the file and send update when done"):
        assert wording.is_clear_instruction(text), text
    for text in ("the donors tab.", "donors tab?", "any update?", "status", "thanks!", "is this done?", "ok"):
        assert not wording.is_clear_instruction(text), text


def test_a_plain_instruction_that_opens_with_the_bots_name_is_still_one():
    """2026-12-24: in a group he wrote "@<bot> draft a note ..."; the @name hid the instruction and a start card went
    out for work he had plainly asked for."""
    for text in ("@thebot draft a note wishing students luck on finals.", "@thebot, build the donors tab.",
                 "@thebot @other rename the file and send update when done"):
        assert wording.is_clear_instruction(text), text
    for text in ("@thebot", "@thebot any update?", "@thebot the donors tab.", "@thebot thanks!"):
        assert not wording.is_clear_instruction(text), text
    assert wording.without_lead_mention("@thebot") == "@thebot"
    assert wording.without_lead_mention("send it to the @board group") == "send it to the @board group"
