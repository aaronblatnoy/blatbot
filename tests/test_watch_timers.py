"""Every watched source is a timer the scheduler owns: the scheduler's tick is the watcher's only clock,
a due watch timer runs its source's poll in code, and none of it is ever a model run, a proposal or a
notice of its own. Fakes only; no external calls."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from inkbox_claude.console import api as console_api
from inkbox_claude.gate import feeds, settings
from inkbox_claude.gate.schedules import ScheduleService
from inkbox_claude.gate.store import WATCH_TIMER, Store

NOW = 1_800_000_000.0


class Gateway:
    def __init__(self, events):
        self.events = events

    def _ensure_inbox(self):
        return self

    def submit(self, *args, **kwargs):
        self.events.append((args, kwargs))

    async def send(self, *args, **kwargs):
        pass


@pytest.fixture
def gate(tmp_path, monkeypatch):
    store = Store(str(tmp_path / 'watch.db'))
    settings.bind(store)
    settings.invalidate()
    monkeypatch.setenv('GATE_FEEDS', '1')
    monkeypatch.setenv('FEED_POLL_SECONDS', '60')
    monkeypatch.setenv('FEEDS_OFF', '')
    clock = [NOW]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    events = []
    manager = SimpleNamespace(store=store, send_fn=Gateway(events).send, send_to_approver=AsyncMock(),
                              send_schedule_notice=AsyncMock(), execute=AsyncMock(), queue_timer=None)
    manager.feeds = feeds.Feeds(manager)
    manager.schedules = ScheduleService(manager)
    manager.schedules.add_code_timer(WATCH_TIMER, manager.feeds)
    calls = {}
    items = {}

    def source(name, interval=300, fail=None, wait=None):
        items.setdefault(name, [feeds.item(f'{name}-1', 'First')])

        async def fetch(now):
            calls[name] = calls.get(name, 0) + 1
            if wait is not None:
                await wait.wait()
            if fail is not None:
                raise fail
            return list(items[name])
        return feeds.Source(name, fetch, interval)

    sources = []
    monkeypatch.setattr(feeds, 'registry', lambda: list(sources))
    yield SimpleNamespace(store=store, manager=manager, feeds=manager.feeds, schedules=manager.schedules,
                          clock=clock, events=events, calls=calls, items=items, source=source, sources=sources)
    settings.bind(None)
    settings.invalidate()
    store._db.close()


async def tick(g, at):
    g.clock[0] = at
    await g.schedules.tick(now=at)
    if g.feeds.tasks:
        await asyncio.gather(*list(g.feeds.tasks))


def timer(g, name):
    rows = [t for t in g.store.system_timers(WATCH_TIMER) if t.cadence.get('source') == name]
    assert len(rows) == 1
    return rows[0]


def test_start_up_creates_one_timer_per_source_once_seeded_from_feed_state(gate):
    g = gate
    g.sources += [g.source('mail'), g.source('calendar'), g.source('code')]
    g.feeds.save('mail', last_poll=NOW - 30, last_ok=NOW - 30)        # due again at NOW + 30
    g.feeds.save('code', last_poll=NOW - 1000, last_ok=NOW - 1000)    # overdue: the stagger holds it
    g.feeds.sync(NOW, startup=True)
    first = {t.cadence['source']: (t.id, t.state, t.next_run) for t in g.store.system_timers(WATCH_TIMER)}
    g.feeds.sync(NOW, startup=True)
    again = {t.cadence['source']: (t.id, t.state, t.next_run) for t in g.store.system_timers(WATCH_TIMER)}
    assert first == again
    assert first['mail'][2] == NOW + 30                  # nothing polled before its interval is up
    assert first['calendar'][2] == NOW + feeds.STAGGER    # never polled: waits its place in the stagger
    assert first['code'][2] == NOW + 2 * feeds.STAGGER    # a restart does not wake every connection at once
    assert {s[1] for s in first.values()} == {'active'}
    # The owner's schedules never list them.
    assert g.store.schedules() == [] and g.store.schedules(['active']) == []


def test_a_due_watch_timer_polls_its_source_once_and_reschedules(gate):
    g = gate
    g.sources.append(g.source('mail'))

    async def run():
        await tick(g, NOW)
        assert g.calls == {'mail': 1}
        t = timer(g, 'mail')
        assert (t.last_run, t.run_count, t.next_run, t.last_outcome) == (NOW, 1, NOW + 60, 'complete')
        await tick(g, NOW + 30)
        assert g.calls == {'mail': 1}
        await tick(g, NOW + 60)
        assert g.calls == {'mail': 2}
        assert timer(g, 'mail').next_run == NOW + 120
    asyncio.run(run())
    assert g.feeds.state('mail')['last_poll'] == NOW + 60


def test_a_failure_backs_off_by_the_same_rules_as_before(gate):
    g = gate
    g.sources.append(g.source('mail', fail=RuntimeError('down')))

    async def run():
        at = NOW
        for expected_failures in range(1, 8):
            await tick(g, at)
            t = timer(g, 'mail')
            state = g.feeds.state('mail')
            assert state['failures'] == expected_failures == t.consecutive_failures
            assert t.last_outcome == 'failed'
            assert t.next_run == state['last_poll'] + feeds.wait_for(60, expected_failures, state['last_error'])
            at = max(t.next_run, at + 30)       # the scheduler ticks every 30 seconds
    asyncio.run(run())
    assert g.calls['mail'] == 7
    assert timer(g, 'mail').next_run - g.feeds.state('mail')['last_poll'] == feeds.RETRY_FLOOR_S


def test_a_paused_or_disabled_source_is_not_polled(gate, monkeypatch):
    g = gate
    g.sources += [g.source('mail'), g.source('calendar')]
    g.store.set_setting('FEEDS_OFF', 'mail')
    settings.invalidate()

    async def run():
        await tick(g, NOW)
        await tick(g, NOW + 30)
        assert g.calls == {'calendar': 1}
        assert timer(g, 'mail').state == 'paused' and timer(g, 'mail').next_run is None
        # "feed mail on" is resuming its timer; "feed calendar off" is pausing it.
        assert await g.feeds.command('feed mail on')
        assert await g.feeds.command('feed calendar off')
        assert timer(g, 'mail').state == 'active' and timer(g, 'calendar').state == 'paused'
        assert timer(g, 'calendar').next_run is None
        await tick(g, NOW + 60)
        await tick(g, NOW + 200)
        assert g.calls == {'calendar': 1, 'mail': 2}
        # Watching switched off as a whole pauses every timer.
        monkeypatch.setenv('GATE_FEEDS', '0')
        settings.invalidate()
        await tick(g, NOW + 10_000)
        assert g.calls == {'calendar': 1, 'mail': 2}
        assert {t.state for t in g.store.system_timers(WATCH_TIMER)} == {'paused'}
    asyncio.run(run())
    assert [r['status'] for r in g.feeds.report() if r['source'] in ('mail', 'calendar')] == ['off', 'off']


def test_an_in_flight_poll_skips_the_next_firing(gate):
    g = gate
    release = asyncio.Event
    holder = {}

    async def run():
        holder['wait'] = release()
        g.sources.append(g.source('mail', wait=holder['wait']))
        g.clock[0] = NOW
        await g.schedules.tick(now=NOW)
        await asyncio.sleep(0)
        assert g.calls == {'mail': 1} and 'mail' in g.feeds.inflight
        g.clock[0] = NOW + 90                    # due again while the first poll still runs
        await g.schedules.tick(now=NOW + 90)
        await asyncio.sleep(0)
        assert g.calls == {'mail': 1} and timer(g, 'mail').run_count == 1
        holder['wait'].set()
        await asyncio.gather(*list(g.feeds.tasks))
        assert not g.feeds.inflight
        # The poll started at NOW: it is due again from then, so the next tick polls.
        assert timer(g, 'mail').next_run == NOW + 60
        await tick(g, NOW + 120)
        assert g.calls == {'mail': 2}
    asyncio.run(run())


def test_at_most_three_sources_fetch_at_once(gate):
    g = gate

    async def run():
        wait = asyncio.Event()
        for name in ('a1', 'a2', 'a3', 'a4', 'a5'):
            g.sources.append(g.source(name, wait=wait))
        await g.schedules.tick(now=NOW - 1000)            # start-up: all five staggered, none due yet
        for t in g.store.system_timers(WATCH_TIMER):
            g.store.update_schedule(t.id, next_run=NOW)     # then all five due at once
        g.clock[0] = NOW
        await g.schedules.tick(now=NOW)
        for _ in range(5):
            await asyncio.sleep(0)
        assert sum(g.calls.values()) == feeds.CONCURRENCY
        wait.set()
        await asyncio.gather(*list(g.feeds.tasks))
        assert sum(g.calls.values()) == 5
    asyncio.run(run())


def test_the_feeds_event_carries_the_timer_that_produced_it(gate):
    g = gate
    g.sources.append(g.source('mail'))
    g.feeds.save('mail', last_poll=NOW - 600, last_ok=NOW - 600)    # seeded before: new items are news
    asyncio.run(tick(g, NOW))
    assert len(g.events) == 1
    args, kwargs = g.events[0]
    meta = args[5]
    t = timer(g, 'mail')
    assert meta['origin'] == {'kind': 'timer', 'timer_id': t.id, 'source': 'mail'}
    assert meta['timer_id'] == t.id
    # Everything it carried before is still there.
    assert meta['event_type'] == 'feed' and meta['source'] == 'mail'
    assert meta['items'] == g.items['mail'] and meta['more_count'] == 0
    assert args[1] == 'feeds' and args[2].startswith('feed:mail:') and kwargs == {'kind': 'external'}


def test_a_watch_timer_never_makes_a_model_request_an_approval_or_a_notice(gate):
    g = gate
    g.sources += [g.source('mail'), g.source('calendar', fail=ValueError('nope'))]

    async def run():
        for at in (NOW, NOW + 30, NOW + 60, NOW + 90, NOW + 400):
            await tick(g, at)
        g.sources.pop()                                    # a source that no longer exists
        await tick(g, NOW + 1000)
    asyncio.run(run())
    with g.store._lock:
        assert g.store._db.execute('SELECT COUNT(*) AS n FROM requests').fetchone()['n'] == 0
        assert g.store._db.execute('SELECT COUNT(*) AS n FROM schedule_runs').fetchone()['n'] == 0
    g.manager.send_schedule_notice.assert_not_called()
    g.manager.send_to_approver.assert_not_called()
    g.manager.execute.assert_not_called()
    assert timer(g, 'calendar').state == 'ended'          # its timer ended, silently
    assert all(t.state != 'proposed' for t in g.store.system_timers(WATCH_TIMER))


def test_tick_with_only_model_schedules_is_unchanged(gate):
    g = gate
    s = g.store.create_schedule(chat_id='owner', task_id=g.store.create_task('Check')['id'], title='Check',
                                prompt='check something', kind='every', scopes=[], timezone='America/New_York',
                                report_mode='changed', cadence_kind='every', cadence={'minutes': 30})
    g.store.update_schedule(s.id, state='active', next_run=NOW - 1)

    async def run():
        await tick(g, NOW)
    asyncio.run(run())
    fired = g.store.get_schedule(s.id)
    assert fired.run_count == 1 and fired.last_request_id
    assert g.store.system_timers(WATCH_TIMER) == []          # no sources, no timers
    # Pausing schedules still stops model runs, and only them.
    g.sources.append(g.source('mail'))
    g.store.set_setting('GATE_SCHEDULES_PAUSED', '1')
    g.store.update_schedule(s.id, next_run=NOW + 50)
    asyncio.run(tick(g, NOW + 100))
    assert g.store.get_schedule(s.id).run_count == 1
    assert g.calls == {'mail': 1}


def test_a_watch_row_with_nothing_to_run_it_is_never_a_model_run(gate):
    g = gate
    g.sources.append(g.source('mail'))
    g.feeds.sync(NOW, startup=True)
    g.schedules.code_timers.clear()            # a gate built without its loops (the replay worker)
    asyncio.run(tick(g, NOW + 1000))
    assert g.calls == {}
    with g.store._lock:
        assert g.store._db.execute('SELECT COUNT(*) AS n FROM requests').fetchone()['n'] == 0


def test_console_lists_each_watched_source_as_a_timer(gate):
    g = gate
    g.sources.append(g.source('mail'))
    asyncio.run(tick(g, NOW))
    rows = [r for r in console_api.schedule_list(g.store, g.schedules)['schedules'] if r.get('system')]
    assert len(rows) == 1
    row = rows[0]
    assert row['source'] == 'mail' and row['title']
    assert row['cadence_text'] == 'every minute' and row['state_label'] == 'Active'
    assert row['next_run'] == NOW + 60 and row['next_run_text']
    assert row['last_run']['started_at'] == NOW and row['last_run']['outcome'] == 'complete'
    assert row['actions'] == ['pause'] and row['capabilities'] == []
    paused = asyncio.run(console_api.schedule_action(g.manager, {'id': row['id'], 'action': 'pause'}))
    assert paused['schedule']['state'] == 'paused' and paused['schedule']['actions'] == ['resume']
    assert 'mail' in feeds.disabled()
    with pytest.raises(ValueError):
        asyncio.run(g.schedules.edit(row['id'], owner=True, changes={'prompt': 'do something else'}))
    with pytest.raises(ValueError):
        asyncio.run(g.schedules.action(row['id'], 'run_now', owner=True))
    assert console_api.schedule_runs_view(g.store, row['id'])['runs'][0]['started_at'] == NOW
