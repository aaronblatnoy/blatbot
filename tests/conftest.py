"""Backend switch for the suite: with STORE_BACKEND=postgres and
BLATBOT_TEST_PG_DSN set, every `Store(path)` call in the tests is routed to
its own throwaway schema inside the test Postgres database instead of a
sqlite file, so the exact code under test is the code that runs live.

Mechanism: this module patches the `Store` name on
inkbox_claude.gate.store BEFORE any test module does its own
`from inkbox_claude.gate.store import Store` (conftest.py is imported by
pytest ahead of test collection), so every such import -- module-level or
the several inline ones inside test functions -- picks up the routed
subclass. The original sqlite `path` argument a test passes (e.g.
str(tmp_path / "gate.db")) is never opened; it is only used, via a stable
hash, to pick a schema name, so two Store(...) calls with the SAME path
string within one test share state (matching sqlite's "same file = same
data" semantics) while different tests get different schemas.

Nothing here runs, or is imported, unless STORE_BACKEND=postgres is set --
with it unset (the default), the suite runs against sqlite exactly as
before this file existed.
"""

from __future__ import annotations

import atexit
import hashlib
import os
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

# The suite runs on made-up values and reads nothing outside this repository: a made-up owner,
# server and mailbox, a made-up private folder (tests/fixtures/instance/: a registry of connections,
# its resolved tool list, the private/*.yaml settings and the deploy files the tests open) and a
# made-up notes vault (tests/fixtures/vault/), in place of an instance's own. Set here, before anything
# imports inkbox_claude.instance; a shell that names another folder, registry or profile is overridden.
FIXTURES = Path(__file__).resolve().parent / "fixtures"
os.environ["OWNER_NAME"] = "Robin Vale"
os.environ["ASSISTANT_EMAIL"] = "robin-bot@example.com"
os.environ["SERVER_NAME"] = "night-owl"
os.environ["GATE_INSTANCE_DIR"] = str(FIXTURES / "instance")
os.environ["BLATBOT_VAULT_DIR"] = str(FIXTURES / "vault")
for _name in ("OWNER_FIRST_NAME", "ASSISTANT_NAME", "GATE_SCOPES_FILE", "INSTANCE_PROFILE"):
    os.environ.pop(_name, None)

# Folders a test process writes to are its own, so runs side by side (pytest-xdist's workers, or two suites on one
# machine) never meet in one. A worker inherits its parent's environment: a folder named there is the parent's, so a
# worker always takes a new one. Removed when the process ends.
_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")


def _throwaway(prefix: str) -> str:
    folder = tempfile.mkdtemp(prefix=f"blatbot-test-{prefix}-")
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    return folder


def _own_folder(name: str, prefix: str, under: str = "") -> None:
    if _WORKER or not os.environ.get(name):
        os.environ[name] = _throwaway(prefix) + under


# The home folder too: whatever a module keeps or reads under ~ by default (state, media, sessions, ledgers) is the
# empty folder's, never the account's. The private term list tests/test_no_personal_details.py looks for is the
# machine's own, so it is named before the home folder changes.
os.environ.setdefault("BLATBOT_PERSONAL_TERMS", os.path.expanduser("~/.config/blatbot/personal-terms.txt"))
os.environ["HOME"] = _throwaway("home")

# The suite's older tests pin the behaviour from before the second approval for
# messages to other people; with GATE_HOLD_SENDS_TO_OTHERS off that behaviour must be
# exactly what they say. tests/test_hold_sends.py turns it on and tests the hold.
os.environ.setdefault("GATE_HOLD_SENDS_TO_OTHERS", "0")
# Background polling must never contact external systems in the unit suite.
os.environ["GATE_FEEDS"] = "0"
# Nor the school routine's quiz pages (gate/schoolwork.py): off unless a test turns it on with a
# fake page, and the real page driver refuses to run under pytest at all.
os.environ["SCHOOL_ROUTINE"] = "0"
# Nor the live memory graph: a suite run with the bot's own .env loaded once wrote every
# fixture message into the real graph (gate/graphmem.py also refuses under pytest).
for _name in ("GRAPHITI_URL", "TEAM_BRAIN_KEY", "TEAM_BRAIN_API_URL", "MEMORY_GRAPH_URL", "MEMORY_GRAPH_CONTAINER"):
    os.environ.pop(_name, None)
# The prepared-action completion check is a model call; tests that cover it turn it on.
os.environ.setdefault("PREPARE_CHECK", "0")
# Workstreams (gate/workstreams.py) sort every new task; the suite turns them on only where it tests them.
os.environ.setdefault("WORKSTREAMS", "0")
# A planned goal's steps as events on the normal path (gate/goalwork.py): the older tests pin the
# prepared path; tests/test_goal_events.py turns it on.
os.environ.setdefault("GOAL_EVENTS", "0")
# The FYI copy is off by default since 2026-11-18; the old tests still exercise that path.
os.environ.setdefault("GATE_FYI_INBOUND", "1")
# What it texts the owner on its own is off by default since 2026-12-09 (gate/notify.py); the
# older tests check the wording and routing of those messages, so they run with all of it on.
# tests/test_notify_quiet.py clears this and tests the defaults.
os.environ.setdefault("NOTIFY_ALL", "1")
# The file store (inkbox_claude/filestore.py) is on by default; in the suite it writes only to a
# throwaway folder, never the real ~/.inkbox-claude/files.
_own_folder("FILE_STORE_DIR", "files")
# Connections the owner adds (gate/connections.py): a throwaway registry and env file, never the real ones.
_own_folder("CONNECTIONS_HOME", "connections", "/connections")
_own_folder("CONNECTIONS_ENV_FILE", "connections-env", "/.env")
# Coding sessions keep what is under way on disk, for a restart to pick up: never in the real folder, where a running
# service would pick a test's session up.
_own_folder("GATE_DEV_DIR", "dev")
# A message waits a second for the rest of a burst before its turn starts (gate/inbox.py). A test that is about that
# wait sets its own; every other test starts the turn at once.
os.environ.setdefault("INBOX_SETTLE_SECONDS", "0")

# A handful of tests build a LEGACY sqlite file by hand (raw sqlite3.connect +
# executescript with the pre-people-model trust/people/synced_people tables,
# or a pre-schedules requests table) specifically to exercise store.py's
# one-time sqlite migrations (_migrate_people_model, _migrate_person_keyed_tasks,
# the PRAGMA-table_info ALTER-column dance). Those migrations are deliberately
# sqlite-only -- see SCHEMA_PG's comment in store.py -- a Postgres Store always
# starts from the current final shape, filled by the migration script, so
# there is no equivalent "old file" to migrate in place under Postgres. These
# tests are skipped only under STORE_BACKEND=postgres; they still run (and
# must still pass) under the default sqlite backend.
_SQLITE_ONLY_LEGACY_MIGRATION_TESTS = {
    "test_migration_from_legacy_fixture_tables",
    "test_migration_groups_two_trust_rows_sharing_a_display_name_into_one_person",
    "test_existing_database_migrates_in_place",
}


def pytest_collection_modifyitems(config, items):
    if os.environ.get("STORE_BACKEND") != "postgres":
        return
    import pytest

    skip = pytest.mark.skip(
        reason="sqlite-only legacy migration path; SCHEMA_PG starts from the "
        "final shape and has no equivalent old-file-in-place migration"
    )
    for item in items:
        if item.name in _SQLITE_ONLY_LEGACY_MIGRATION_TESTS:
            item.add_marker(skip)


# -- schema naming, shared by the Store-routing below and by preseed_pg_schema
# (a test's own legacy-fixture helper needs the SAME schema name Store(path)
# will use, computed the same way, with no psycopg import required just to
# read it) -------------------------------------------------------------------

def _schema_for(path: str) -> str:
    return "test_" + hashlib.sha1(path.encode("utf-8")).hexdigest()[:16]


_seen_schemas: set[str] = set()


if os.environ.get("STORE_BACKEND") == "postgres":
    import psycopg

    from inkbox_claude.gate import store as _store_mod

    _BASE_DSN = os.environ["BLATBOT_TEST_PG_DSN"]  # postgresql://user:pass@host:port/db
    _OrigStore = _store_mod.Store

    def _dsn_for_schema(schema: str) -> str:
        sep = "&" if "?" in _BASE_DSN else "?"
        return f"{_BASE_DSN}{sep}options=-c%20search_path%3D{schema}"

    def _reset_schema(schema: str) -> None:
        with psycopg.connect(_BASE_DSN, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
                cur.execute(f'CREATE SCHEMA "{schema}"')

    class _PgRoutedStore(_OrigStore):  # type: ignore[misc]
        def __init__(self, path: str, *a, **kw):
            schema = _schema_for(str(path))
            if schema not in _seen_schemas:
                _reset_schema(schema)
                _seen_schemas.add(schema)
            # Some tests os.remove(path) as cleanup, expecting a real sqlite
            # file to exist there; leave a harmless empty placeholder so that
            # cleanup still succeeds under Postgres routing (never read or
            # written as data -- the real data lives in `schema` above).
            try:
                Path(path).touch(exist_ok=True)
            except OSError:
                pass
            super().__init__(_dsn_for_schema(schema), *a, **kw)

    _store_mod.Store = _PgRoutedStore  # type: ignore[assignment]


def preseed_pg_schema(
    path: str,
    ddl: str,
    inserts: Sequence[tuple[str, Dict[str, Any]]] = (),
) -> Optional[List[int]]:
    """Pre-seed the Postgres schema that a later ``Store(path)`` call will
    use, with hand-written OLD-shape tables (no new columns), for proving a
    migration runs correctly against a real pre-existing Postgres database --
    the Postgres counterpart to a test's own sqlite-file legacy seeding.

    Returns None (does nothing) under the default sqlite backend, so a test
    can write one seeding helper that branches on the return value: build a
    legacy sqlite file itself when this returns None, or use the ids handed
    back here under STORE_BACKEND=postgres.

    ``ddl`` is raw old-shape CREATE TABLE statements (semicolon-separated,
    no trailing data). ``inserts`` is a list of (sql, params) pairs; each
    sql should end with ``RETURNING id`` for rows this needs the generated
    id back for (schedules rows), or omit it otherwise (tasks rows). Runs
    before Store(path) opens the schema, and marks the schema as already
    reset so Store's own open does not wipe these rows -- it only runs
    SCHEMA_PG (CREATE TABLE/INDEX IF NOT EXISTS, which leaves an existing
    old-shape table alone) and then the ALTER/migration path under test.
    """
    if os.environ.get("STORE_BACKEND") != "postgres":
        return None
    import psycopg

    schema = _schema_for(str(path))
    _reset_schema(schema)
    _seen_schemas.add(schema)
    ids: List[int] = []
    with psycopg.connect(_dsn_for_schema(schema), autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(ddl)
            for sql, params in inserts:
                cur.execute(sql, params)
                if "RETURNING" in sql.upper():
                    row = cur.fetchone()
                    if row is not None:
                        ids.append(row[0])
        conn.commit()
    return ids


# tests/ci/conftest.py, tests/contract/conftest.py and tests/live/conftest.py
# are separate modules that also happen to be named "conftest" (there is no
# tests/__init__.py, so nothing namespaces them); a bare `import conftest`
# from a test module resolves ambiguously against whichever of those sys.path
# picks first, not necessarily this file. Registering this already-imported
# module object under a private, collision-proof key lets a sibling test
# module fetch the EXACT instance pytest already loaded (the one whose
# _seen_schemas set _PgRoutedStore actually reads), instead of importing a
# second, divergent copy under the ambiguous bare name.
import sys  # noqa: E402

sys.modules["_blatbot_tests_conftest"] = sys.modules[__name__]


import pytest as _pytest


@_pytest.fixture(autouse=True)
def _no_real_model_calls(monkeypatch, request):
    """The fast tool-less model (prepare.ask_model) is never really called from a test: a message
    that needs a model rewrite (gate/blob.py, gate/grouppost.py) falls back to its code path."""
    if request.module.__name__.endswith("test_prepare"):
        return        # it tests ask_model itself
    from inkbox_claude.gate import prepare

    async def _unavailable(system, prompt):
        raise RuntimeError("no model in tests")
    monkeypatch.setattr(prepare, "ask_model", _unavailable)


# Long-term memory decides a fact's readers from the chats its items were said in, each confirmed from the item itself
# (inkbox_claude/gate/memorigin.py), never from a row number. The older memory access tests build their facts by hand
# as bare names (msg-<n>) with no graph behind them, and say where each was said with a number -> chat map registered
# through graphmem.set_chat_lookup: in those tests that pair stands for the item's confirmed origin, and they test who
# may read what given it. This bridge hands them exactly that through the rule's one seam (memorigin.set_resolver), so
# their assertions run unchanged; with no map registered the rule itself runs. tests/test_fact_origin.py tests the
# origin rule itself, with no bridge. Nothing in the gateway can register a number -> chat map.
def _memory_origin_bridge():
    from inkbox_claude.gate import graphmem, memorigin

    cache: Dict[int, str] = {}
    state: Dict[str, Any] = {"fn": None}

    def resolver(facts, timeout=None):
        numbers = sorted({int(n[4:]) for f in facts for n in memorigin._names(f)})
        missing = [i for i in numbers if i not in cache]
        if missing:
            got = state["fn"](missing) or {}
            cache.update({i: str(got[i]) for i in missing if got.get(i)})
        return [[memorigin.Origin(name=n, chat=cache.get(int(n[4:])), row=int(n[4:]) if cache.get(int(n[4:])) else None,
                                  how="stated by the test")
                 for n in dict.fromkeys(memorigin._names(f))] for f in facts]

    def set_chat_lookup(fn):
        state["fn"] = fn
        cache.clear()
        memorigin.set_resolver(resolver if fn is not None else None)

    graphmem.set_chat_lookup = set_chat_lookup
    graphmem._chat_cache = cache


_memory_origin_bridge()


@_pytest.fixture(autouse=True)
def _no_wait_for_the_rest_of_a_burst(monkeypatch):
    """A request of the owner's from a private Telegram chat waits a moment for the rest of what he is typing
    (manager.BURST_WAIT_S). Tests about that wait put it back; every other one would only sit through it."""
    from inkbox_claude.gate.manager import GateSessionManager
    monkeypatch.setattr(GateSessionManager, "BURST_WAIT_S", 0.0)


@_pytest.fixture(autouse=True)
def _no_real_session_relay(monkeypatch):
    """No test ever passes a message into a real Claude Code session: the review relay (gate/reviewsend.py) is
    replaced by one that reaches nothing, so an item is left to the machine's job as before. A test of the relay
    sets its own stand-in."""
    from inkbox_claude.gate import reviewsend

    def _unreachable(host, session_id, text):
        return {"ok": False, "skip": True, "reason": "the relay is not reachable in tests"}
    monkeypatch.setattr(reviewsend, "deliver", _unreachable)


# The tool table (inkbox_claude/gate/toolclass.py) is what every permission decision reads. A live instance holds it in
# its database, written by `inkbox-claude tools seed` (gate/toolseed.py). The suite's tests make up their own tools by
# the hundred and most never seed a table: for those, a tool with no row is answered by the very row the seeding
# command would write for it, so the older tests pin exactly the day-one table. tests/test_toolclass.py turns this off
# (the `real_tool_table` fixture) and tests the table itself: a tool with no row is an unclassified hard write.
def _seeded_tool_table() -> None:
    from inkbox_claude.gate import toolclass, toolseed
    toolclass._seeded_stand_in = toolseed.stand_in


_seeded_tool_table()


@_pytest.fixture
def real_tool_table(monkeypatch):
    """The tool table with no stand-in: only the rows a test writes exist."""
    from inkbox_claude.gate import toolclass
    monkeypatch.setattr(toolclass, "_seeded_stand_in", None)
    toolclass.invalidate()
    yield
    toolclass.bind(None)
    toolclass.invalidate()


def _forget_the_last_test():
    """What the gateway remembers in memory for one running service, by request number or for the one store it has:
    each test makes its own store, whose requests are numbered from one again, so what an earlier test left would
    answer for this test's request of the same number, and its settings would be read from that test's store. Which
    test ran before must not matter: with workers side by side it is a different one each time.

    - gate/runguard.py: which requests were stopped, and the store asked about it (2026-12-24: a card test got no
      card after the stop tests ran).
    - gate/dmfloor.py: which requests the floor already spoke for, and whose answers are owed.
    - gate/settings.py and gate/toolclass.py: the store the settings and the tool table are read from, and what was
      last read from it.
    - gate/limithold.py: the manager the usage limit is reported to."""
    from inkbox_claude.gate import dmfloor, limithold, runguard, settings, toolclass
    runguard.reset()
    runguard.set_store_check(None)
    dmfloor.reset()
    settings.bind(None)
    settings._cache.clear()
    settings.invalidate()
    toolclass.bind(None)
    limithold._manager = None
    limithold._telling.clear()


@_pytest.fixture(autouse=True)
def _nothing_left_from_another_test():
    _forget_the_last_test()
    yield
    _forget_the_last_test()
