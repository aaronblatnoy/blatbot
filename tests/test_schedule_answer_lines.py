"""What he is told when a schedule's question is answered names the schedule, in the same words every time."""
from types import SimpleNamespace

from inkbox_claude.gate import schedules


def sched(title="Remind Dana to send the newsletter", kind="once", cadence=None):
    return SimpleNamespace(title=title, timezone="America/New_York", cadence_kind=kind, cadence=cadence or {})


def test_every_answer_names_the_schedule():
    at = 1800000000.0
    for kind in schedules.ANSWER_LINES:
        s = sched(kind="daily", cadence={"time": "09:00"}) if kind == "started" else sched()
        line = schedules.answer_line(kind, s, at if kind in ("scheduled", "started", "changed") else None)
        assert '"Remind Dana to send the newsletter"' in line, (kind, line)
        assert "{" not in line and "  " not in line, line


def test_a_one_time_schedule_says_what_was_scheduled_and_when():
    line = schedules.answer_line("scheduled", sched(), 1800000000.0)
    assert line.startswith('Scheduled "Remind Dana to send the newsletter" for ') and line.endswith(".")


def test_a_title_that_carries_its_own_quotes_is_not_quoted_twice():
    assert schedules.answer_line("rejected", sched(title='"Price watch"')) == 'Rejected "Price watch".'
