"""Meeting links: each meeting's join link reaches the owner once, a few minutes before it starts.
Every person, meeting and link here is made up; a fake clock and a fake calendar reader stand in
for time and the calendar server, and nothing is sent anywhere."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import meetlinks, settings
from inkbox_claude.gate.manager import GateSessionManager
from inkbox_claude.gate.store import Store

ME = 'owner@example.com'
ME2 = 'owner@example.org'
ZOOM = 'https://example.zoom.us/j/12345550101?pwd=abc'
MEET = 'https://meet.google.com/abc-defg-hij'
T = datetime(2030, 3, 5, 15, 0, tzinfo=timezone.utc).timestamp()   # 10:00 AM in New York


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def ev(eid='evt1', title='Weekly sync', start=T, minutes=30, location='', description='', link='',
       me='needsAction', who=ME, organizer='host@example.net', status='', all_day=False, event_type=''):
    return dict(id=eid, title=title, start=start, end=start + minutes * 60, location=location,
                description=description, link=link, me=me, who=who, organizer=organizer, status=status,
                all_day=all_day, event_type=event_type)


def block(e):
    if e['all_day']:
        day = datetime.fromtimestamp(e['start'], timezone.utc).date()
        head = f'- "{e["title"]}" (Starts: {day.isoformat()}, Ends: {(day + timedelta(days=1)).isoformat()})'
    else:
        head = (f'- "{e["title"]}" (Starts: {iso(e["start"])} [America/New_York; weekday: Tuesday], '
                f'Ends: {iso(e["end"])} [America/New_York; weekday: Tuesday])')
    lines = [head, f'  Description: {e["description"] or "No Description"}',
             f'  Location: {e["location"] or "No Location"}', '  Color ID: None']
    if e['event_type']:
        lines.append(f'  Event Type: {e["event_type"]}')
    if e['status']:
        lines.append(f'  Status: {e["status"]}')
    lines.append(f'  Organizer: Host <{e["organizer"]}>')
    if e['link']:
        lines.append(f'  Meeting Link: {e["link"]}')
    people = [e['organizer']] + ([e['who']] if e['me'] else [])
    lines.append('  Attendees: ' + ', '.join(people))
    details = f'{e["organizer"]}: accepted (organizer)'
    if e['me']:
        details += f'\n    {e["who"]}: {e["me"]}'
    lines.append('  Attendee Details: ' + details)
    lines.append(f'  ID: {e["id"]} | Link: https://calendar.example.com/event?eid={e["id"]}')
    return '\n'.join(lines)


class FakeCalendar:
    """Calendars by (server, account, calendar id) -> events; answers like the calendar server."""

    def __init__(self, accounts=(('cal-a', ME),)):
        self.accounts_ = list(accounts)
        self.cals = {}
        self.reads = 0

    def put(self, e, server='cal-a', account=ME, cal='primary'):
        self.cals.setdefault((server, account, cal), {})[e['id']] = e

    def drop(self, eid, server='cal-a', account=ME, cal='primary'):
        self.cals.get((server, account, cal), {}).pop(eid, None)

    async def accounts(self):
        return self.accounts_

    async def calendars(self, server, account):
        return sorted({c for s, a, c in self.cals if (s, a) == (server, account)}) or ['primary']

    async def events(self, server, account, cal, tmin, tmax):
        self.reads += 1
        rows = [e for e in self.cals.get((server, account, cal), {}).values()
                if e['end'] > tmin and e['start'] < tmax and e['status'] != 'cancelled']
        if not rows:
            return f"No events found in calendar '{cal}' for {account} for the specified time range."
        return (f"Successfully retrieved {len(rows)} events from calendar '{cal}' for {account}:\n"
                + '\n'.join(block(e) for e in sorted(rows, key=lambda e: e['start'])))


@pytest.fixture
def env(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'meet.db'))
    settings.bind(store)
    settings.invalidate()
    monkeypatch.delenv('MEETING_LINKS', raising=False)
    monkeypatch.delenv('MEETING_LINK_LEAD_MIN', raising=False)
    manager = SimpleNamespace(store=store, approver_telegram_id='1001', approver_conv='',
                              send_to_approver=AsyncMock())
    cal = FakeCalendar()
    clock = {'now': T - 3600}
    ml = meetlinks.MeetLinks(manager, reader=cal, clock=lambda: clock['now'])
    yield SimpleNamespace(store=store, m=manager, cal=cal, clock=clock, ml=ml)
    settings.bind(None)
    settings.invalidate()
    store._db.close()


def run_until(env, until, step=15, ml=None):
    ml = ml or env.ml
    while env.clock['now'] <= until:
        asyncio.run(ml.step())
        env.clock['now'] += step


def sends(env):
    return [c for c in env.m.send_to_approver.call_args_list]


# -- the link ---------------------------------------------------------------------------------

def test_the_events_own_video_link_comes_first():
    e = meetlinks.parse(block(ev(link=MEET, location=ZOOM)))[0]
    assert meetlinks.join_link(e) == MEET


def test_a_join_link_in_the_location_then_the_description():
    assert meetlinks.join_link(meetlinks.parse(block(ev(location=ZOOM)))[0]) == ZOOM
    desc = ('Join the meeting<br>https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0?context=x'
            '<br>Need help? https://aka.ms/JoinTeamsMeeting<br>Dial in https://dialin.teams.microsoft.com/xyz')
    assert meetlinks.join_link(meetlinks.parse(block(ev(description=desc)))[0]).startswith(
        'https://teams.microsoft.com/l/meetup-join/19%3ameeting_abc%40thread.v2/0')


def test_a_zoom_invite_gives_the_join_link_not_the_chat_dial_in_or_instructions_pages():
    desc = ('Example is inviting you to a scheduled Zoom meeting.<br>Meeting chat link<br>'
            'https://example.zoom.us/launch/jc/12345550101<br>Join Zoom Meeting<br>'
            'https://example.zoom.us/j/12345550101<br>Find your local number: https://example.zoom.us/u/abcd<br>'
            'Join instructions<br>https://example.zoom.us/meetings/12345550101/invitations?signature=x')
    assert meetlinks.join_link(meetlinks.parse(block(ev(description=desc)))[0]) == 'https://example.zoom.us/j/12345550101'


def test_webex_whereby_and_an_html_href():
    assert meetlinks.join_in('https://example.webex.com/example/j.php?MTID=m123') .startswith('https://example.webex.com/')
    assert meetlinks.join_in('Room: https://whereby.com/example-room.') == 'https://whereby.com/example-room'
    assert meetlinks.join_in('<a href="https://meet.google.com/abc-defg-hij">Join</a>') == MEET


def test_no_link_or_only_a_help_page_means_no_link():
    assert meetlinks.join_link(meetlinks.parse(block(ev(location='Room 4, Example Hall')))[0]) == ''
    assert meetlinks.join_in('Help: https://support.zoom.us/hc/en-us and https://example.com/agenda') == ''


# -- which events -----------------------------------------------------------------------------

def test_answers_that_count_and_ones_that_do_not():
    def ok(**kw):
        return meetlinks.counts(meetlinks.parse(block(ev(location=ZOOM, **kw)))[0], [ME])
    assert ok(me='accepted') and ok(me='tentative') and ok(me='needsAction')
    assert ok(me='', organizer=ME)                      # his own meeting
    assert not ok(me='declined')
    assert not ok(me='', organizer='someone@example.net')   # a shared calendar's event he is not in
    assert not ok(all_day=True)
    assert not ok(event_type='outOfOffice')


# -- timing and once only ---------------------------------------------------------------------

def test_fires_once_five_minutes_before(env):
    env.cal.put(ev(location=ZOOM))
    run_until(env, T - 5 * 60 - 15)
    assert sends(env) == []
    run_until(env, T + 10 * 60)
    assert len(sends(env)) == 1
    call = sends(env)[0]
    text = call.args[0]
    assert telegram.visible(text) == f'Weekly sync at 10:00 AM\n\nLink: {ZOOM}'
    assert call.kwargs['buttons'] == [[{'text': 'Join Zoom', 'url': ZOOM}]]
    assert call.kwargs['exact'] is True
    sent_at = env.clock['now']
    assert sent_at > T     # the loop kept running past the start and sent nothing more


def test_sent_at_the_mark_not_before(env):
    env.cal.put(ev(location=ZOOM))
    first = None
    while env.clock['now'] <= T:
        asyncio.run(env.ml.step())
        if sends(env) and first is None:
            first = env.clock['now']
        env.clock['now'] += 15
    assert T - 5 * 60 <= first < T - 5 * 60 + 15


def test_a_moved_meeting_is_reminded_at_its_new_time(env):
    env.cal.put(ev(location=ZOOM))
    run_until(env, T - 5 * 60 - 30)     # scheduled for T
    env.cal.put(ev(location=ZOOM, start=T + 3600))   # moved an hour later, after the last refresh
    env.ml.last_refresh = env.clock['now']           # no refresh before the old mark: the re-read must catch it
    assert 'evt1' in env.ml.pending and env.ml.pending['evt1'].start == T
    run_until(env, T - 4 * 60)
    assert sends(env) == []
    run_until(env, T + 3600)
    assert len(sends(env)) == 1
    assert telegram.visible(sends(env)[0].args[0]).startswith('Weekly sync at 11:00 AM')


def test_a_meeting_moved_earlier_into_the_lead_is_sent_at_once(env):
    env.cal.put(ev(location=ZOOM, start=T + 3600))
    run_until(env, T - 6 * 60)
    env.cal.put(ev(location=ZOOM, start=T - 3 * 60))   # now starts in three minutes
    run_until(env, env.clock['now'] + meetlinks.REFRESH_S)
    assert len(sends(env)) == 1
    assert telegram.visible(sends(env)[0].args[0]).startswith('Weekly sync at 9:57 AM')


def test_a_cancelled_meeting_is_not_sent(env):
    env.cal.put(ev(location=ZOOM))
    run_until(env, T - 5 * 60 - 30)
    env.cal.put(ev(location=ZOOM, status='cancelled'))
    env.ml.last_refresh = env.clock['now']
    assert 'evt1' in env.ml.pending
    run_until(env, T + 10 * 60)
    assert sends(env) == []


def test_a_meeting_he_declined_after_scheduling_is_not_sent(env):
    env.cal.put(ev(location=ZOOM))
    run_until(env, T - 5 * 60 - 30)
    env.cal.put(ev(location=ZOOM, me='declined'))
    env.ml.last_refresh = env.clock['now']
    assert 'evt1' in env.ml.pending
    run_until(env, T + 10 * 60)
    assert sends(env) == []


def test_a_declined_meeting_is_never_scheduled(env):
    env.cal.put(ev(location=ZOOM, me='declined'))
    run_until(env, T + 10 * 60)
    assert sends(env) == []
    assert env.ml.pending == {}


def test_no_link_sends_nothing(env):
    env.cal.put(ev(location='Room 4, Example Hall', description='Agenda: https://example.com/agenda'))
    run_until(env, T + 10 * 60)
    assert sends(env) == []


def test_one_meeting_on_two_calendars_is_one_reminder(env):
    env.cal.accounts_ = [('cal-a', ME), ('cal-b', ME2)]
    env.cal.put(ev(location=ZOOM), cal='primary')
    env.cal.put(ev(location=ZOOM), cal='team@example.com')               # same event id, second calendar
    env.cal.put(ev(eid='copy9', location=ZOOM, who=ME2), server='cal-b', account=ME2)   # another id, same start and link
    run_until(env, T + 10 * 60)
    assert len(sends(env)) == 1


def test_a_meeting_created_inside_the_lead_is_sent_on_the_refresh_that_sees_it(env):
    run_until(env, T - 3 * 60)
    env.cal.put(ev(location=MEET, start=T))
    run_until(env, env.clock['now'] + meetlinks.REFRESH_S)
    assert len(sends(env)) == 1
    assert sends(env)[0].kwargs['buttons'] == [[{'text': 'Join Meet', 'url': MEET}]]


def test_restart_catch_up_sends_a_missed_mark_once(env):
    env.cal.put(ev(location=ZOOM))
    env.clock['now'] = T + 60          # down across the mark; started a minute ago
    fresh = meetlinks.MeetLinks(env.m, reader=env.cal, clock=lambda: env.clock['now'])
    asyncio.run(fresh.step())
    assert len(sends(env)) == 1
    again = meetlinks.MeetLinks(env.m, reader=env.cal, clock=lambda: env.clock['now'])   # another restart
    run_until(env, T + 3 * 60, ml=again)
    assert len(sends(env)) == 1


def test_restart_long_after_the_start_sends_nothing(env):
    env.cal.put(ev(location=ZOOM))
    env.clock['now'] = T + meetlinks.GRACE_S + 30
    fresh = meetlinks.MeetLinks(env.m, reader=env.cal, clock=lambda: env.clock['now'])
    asyncio.run(fresh.step())
    assert sends(env) == []


def test_recurring_occurrences_each_get_one(env):
    env.cal.put(ev(eid='series_20300305T150000Z', location=ZOOM, start=T))
    env.cal.put(ev(eid='series_20300306T150000Z', location=ZOOM, start=T + 86400))
    run_until(env, T + 86400 + 600, step=60)
    assert len(sends(env)) == 2


def test_lead_and_switch_are_settings(env, monkeypatch):
    env.cal.put(ev(location=ZOOM))
    monkeypatch.setenv('MEETING_LINK_LEAD_MIN', '10')
    settings.invalidate()
    run_until(env, T - 10 * 60 + 15)
    assert len(sends(env)) == 1
    env2_start = T + 7200
    env.cal.put(ev(eid='later', location=ZOOM, start=env2_start))
    monkeypatch.setenv('MEETING_LINKS', '0')
    settings.invalidate()
    run_until(env, env2_start + 60, step=60)
    assert len(sends(env)) == 1


def test_imessage_is_two_lines_and_no_buttons(env):
    env.m.approver_telegram_id = ''
    env.m.approver_conv = 'conv-1'
    env.cal.put(ev(location=ZOOM, title='Design review'))
    run_until(env, T)
    call = sends(env)[0]
    assert call.args[0] == f'Design review at 10:00 AM\n{ZOOM}'
    assert call.kwargs['buttons'] is None


def test_an_instance_with_no_calendars_reads_nothing(env):
    env.cal.accounts_ = []
    run_until(env, T + 600)
    assert sends(env) == [] and env.cal.reads == 0


def test_dry_run_counts_and_renders_without_sending(env):
    env.cal.put(ev(location=ZOOM, start=T))
    env.cal.put(ev(eid='e2', location=MEET, start=T + 7200, title='Planning'))
    env.cal.put(ev(eid='e3', location='Room 4', start=T + 3600))
    env.clock['now'] = T - 3600
    ml = meetlinks.MeetLinks(env.m, reader=env.cal, clock=lambda: env.clock['now'])
    found = asyncio.run(ml.upcoming(days=1))
    assert [m.event_id for m in found] == ['evt1', 'e2']
    text, buttons = meetlinks.render(found[0], 'telegram', found[0].start - 300)
    assert telegram.visible(text) == f'Weekly sync at 10:00 AM\n\nLink: {ZOOM}' and buttons[0][0]['url'] == ZOOM
    assert sends(env) == []


# -- delivery ---------------------------------------------------------------------------------

def test_buttons_go_to_telegram_where_asks_go(tmp_path):
    m = object.__new__(GateSessionManager)
    m.store = Store(str(tmp_path / 'g.db'))
    m.approver_conv = ''
    m.approver_telegram_id = '1001'
    m.send = AsyncMock()
    buttons = [[{'text': 'Join Zoom', 'url': ZOOM}]]
    asyncio.run(m.send_to_approver(f'Weekly sync at 10:00 AM\n{ZOOM}', exact=True, buttons=buttons))
    target, text, mode, meta = m.send.call_args.args[:4]
    assert target == 'tg:1001' and mode == 'telegram'
    assert meta['telegram_buttons'] == buttons and meta['_prepared_exact'] is True
    m.store._db.close()
