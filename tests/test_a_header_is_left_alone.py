"""A header that already reads as a task goes out as it is, and no word is ever taken out of one.

2026-12: 'Settle December dues with Dana Lee' reached him as 'Settle December dues with Dana Lee is waiting on you', and
'Answer Fw: Acquisition of Northwind about their' as 'Update for you: Answer Fw Acquisition of Northwind'. Invented
people and companies."""
import pytest

from inkbox_claude.gate import cardrules, cardtemplates, wording

LEFT_ALONE = ["Settle December dues with Dana Lee", "Package your regatta notes for Sam Ortiz",
              "Brief the harbour master on the new moorings", "I'll retry weighing in on the 'spare oars' note",
              "I'll check the tide table for any clashes", "I'll try the B.B", "I'll post the short crew summary",
              "Suggested task: Settle December dues with Dana Lee", "Weigh in on the oars for the club"]


@pytest.mark.parametrize("header", LEFT_ALONE)
def test_a_header_that_reads_as_a_task_goes_out_as_it_is(header):
    assert cardrules.header_problem(header) == ""
    assert cardrules.fixed_header(header, "Some body. It says more.", kind="card") == header
    assert cardtemplates.checked(header, kind="suggestion", log=False, body="Some body.") == header


@pytest.mark.parametrize("header,want", [
    ("Answer Fw: Acquisition of Northwind about their", "Answer the email about Acquisition of Northwind"),
    ("Reply to Re: Boat shed roof", "Reply to the email about Boat shed roof"),
    ("Book the hall for the", "Book the hall"),
])
def test_one_that_is_only_badly_ended_gets_the_smallest_repair(header, want):
    assert cardrules.fixed_header(header, kind="card") == want


@pytest.mark.parametrize("header", ["Your notes on the harbour lock repair", "Chapter 4 and the knots and splices quiz",
                                    "Your boat shed call with Riley", "Vendor call"])
def test_a_name_that_is_no_task_keeps_every_word(header):
    made = cardrules.fixed_header(header, kind="card")
    assert made == f"For you: {header}" and cardrules.header_problem(header)
    assert cardrules.header_problem(made) == "" and cardrules.fixed_header(made, kind="card") == made   # said once


def test_nothing_ever_says_waiting_on_you_after_a_task():
    for header in LEFT_ALONE + ["Vendor call"]:
        assert "waiting on you" not in cardrules.fixed_header(header, kind="card")


@pytest.mark.parametrize("calls,said", [
    (["mcp__host__memory_episodes"], "looking through what we have said before"),
    (["mcp__example-google__search_gmail_messages"], "reading your email"),
    (["mcp__example-google__get_events"], "looking at your calendar"),
    (["mcp__host__code_read", "ToolSearch"], "reading the code"),
    (["mcp__host__claude_sessions"], None), (["mcp__example__frobnicate_widgets"], None), ([], None), (None, None)])
def test_a_progress_line_says_what_is_being_done_or_nothing_more(calls, said):
    got = wording.latest_step_from_tool_calls(calls)
    assert got == said and "_" not in str(got) and "now working on" not in str(got)
