"""No identifier on a card, ever, and a held call's card says what will happen in plain words (gate/cardids.py,
gate/heldcall.py, gate/readycard.py).

The owner, 2026-12-18, about a prepared fix's card that printed a held deploy's raw inputs (four generated
application identifiers joined with commas, "Wait: True", "Timeout seconds: 600"), a fallback source line and
plan, a Run button and the original attached although the card showed it whole: "no uuids ever." Made-up
applications, identifiers and people only; nothing is deployed, sent or read anywhere and no model is called."""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import (askcard, cardids, heldcall, hosttools, originals, prepare, readycard, schedprop,
                                writekinds)
from tests.test_prepare import check, manager  # noqa: F401

SOURCE = "coolify_issues"
DEPLOY = "mcp__coolify__deploy"
APPS = {"ujzde8gxd6ncf10epf91dhod": "orders-api", "zdoc9is0j8ht9lgmxg9edn58": "orders-web",
        "1u33xtplpft75v2seh60kvj5": "billing-api", "0ce9uvw53efr4edt2sywb3wk": "billing-web"}
IDS = list(APPS)
ITEM = {"key": f"{SOURCE}:{IDS[0]}:5d41402abc4b2a76", "title": "orders-api", "detail": "application; exited:unhealthy",
        "when": ""}
TASK = ("Read the health and deploy logs for orders-api, orders-web, billing-api and billing-web, find why all four "
        "exited unhealthy, and hold a restart or redeploy with the fix for his yes.")
HELD = {"tag_or_uuid": ",".join(IDS), "wait": True, "timeout_seconds": 600}
FOUND = "All four apps fail their health check because the shared config points at a database host that was retired."
READY = {"header": "Four orders and billing apps are ready to redeploy", "source": "",
         "plan": ["Read the deploy logs of the four apps", "Wrote the redeploy shown above"], "options": ["save"],
         "found": FOUND, "will_do": "Redeploy orders-api, orders-web, billing-api and billing-web."}
# What the run read: the hosting system's list of applications, each identifier next to its name.
LISTED = [{"type": "text", "text": json.dumps({"applications": [
    {"uuid": i, "name": n, "status": "exited:unhealthy", "fqdn": f"https://{n}.example.org"} for i, n in APPS.items()]})}]


def fix_request(m, *, ready=READY, results=True, item=ITEM, kind="fix"):
    """A fix done first for an arriving hosting report: its card's fields declared, what the run read recorded,
    its deploy held, the run finished. (the request, the card as sent)."""
    tid = m.store.create_task("Prepared actions", [])["id"]
    orig = originals.original("item", f"{item['title']}\n{item['detail']}", title=item["title"])
    req, _ = m.store.create_prepared_request(
        source=SOURCE, item=item, task=TASK, kind=kind,
        prompt=prepare.prompt_for(SOURCE, item, TASK, kind=kind, ready=True),
        scopes=prepare.standing_scopes(), task_id=tid, limit=100,
        prepare_extra={"arrive": {"ref": f"{SOURCE}:{item['key']}", "direct": True,
                                  "offer": {"title": "Bring the four orders and billing apps back up"},
                                  "origin": {"kind": "timer", "timer_id": 7, "source": SOURCE}},
                       "original": orig})
    m.store.set_state(req.id, "running")
    if results:
        assert cardids.note_result(req, "mcp__coolify__list_applications", LISTED, m) == 4
    if ready is not None:
        assert m.store.note_prepared_why(req.id, "The four apps stopped.", ready=ready)
    assert check(m, req, DEPLOY, dict(HELD))[0] == "deny"
    asyncio.run(prepare.finish(m, m.store.get_request(req.id), {"ok": True}))
    return m.store.get_request(req.id), (m.send_to_approver.call_args.args[0] if m.send_to_approver.call_args else "")


def laid_out(m, req, where="telegram"):
    shown, markup, opened, _ = askcard.render_card("", req.id, where, req=req, manager=m)
    return telegram.visible(shown), [b["text"] for row in markup or [] for b in row], telegram.visible(opened or "")


def files_of(m, req):
    return readycard.attachments(req, manager=m)


# ---------------------------------------------------------------------------------------------
# the detector
# ---------------------------------------------------------------------------------------------

MUST_FLAG = [
    "3f2b8c1e-9a4d-4e2b-8f6a-1c2d3e4f5a6b",          # a UUID
    "ujzde8gxd6ncf10epf91dhod",                      # a generated key of letters and digits
    "9f86d081884c7d659a2feaa0c55ad015",              # a long hex hash
    "a1b2-c3d4-e5f6-a7b8-c9d0",                      # hex with dashes
    "tg:5550001234",                                 # an internal handle
    "harbor_issues:hostmain:9f86d081884c",           # <source>:<server>:<hex>
]
MUST_NOT_FLAG = [
    "dana.lee@example.com", "https://example.org/apps/ujzde8gxd6ncf10epf91dhod", "quarterly-report-2026.pdf",
    "Original item - orders-api.txt", "+1 (555) 201-4477", "+15552014477", "$1,240.50", "1.240,50 EUR",
    "2026-12-18", "Dec 18, 2026 at 4:30 PM", "12:05 PM", "45%", "K7X9QZ", "INV-2041", "PR #12",
    "internationalization", "Bartholomew-Featherstonehaugh", "AnnualReport2026", "orders-api", "Dana Lee",
    "Redeploy 4 applications on Coolify",
]


@pytest.mark.parametrize("value", MUST_FLAG)
def test_the_detector_flags_identifiers(value):
    assert cardids.opaque(value)
    assert cardids.find(f"Restart {value} now") and cardids.has_ids(value)


@pytest.mark.parametrize("value", MUST_NOT_FLAG)
def test_the_detector_never_flags_what_a_person_reads(value):
    assert not cardids.opaque(value)
    assert cardids.find(f"See {value} today") == []


def test_an_argument_named_as_an_identifier_flags_its_value_unless_it_is_a_word_or_a_persons_code():
    assert cardids.opaque(134, "id") and cardids.opaque("134", "followup_id") and cardids.opaque("x7", "eventId")
    assert cardids.opaque("ab12", "tag_or_uuid")
    for value, key in (("Enter", "key"), ("orders-api", "tag_or_uuid"), ("main", "ref"), ("INV-2041", "invoice_ref"),
                       ("K7X9QZ", "booking_ref")):
        assert not cardids.opaque(value, key)
    assert [k for k in ("id", "uuid", "event_id", "app_uuid", "key", "token", "ref", "hash", "cursor",
                        "tag_or_uuid", "threadId") if not cardids.id_key(k)] == []
    assert [k for k in ("name", "title", "wait", "timeout_seconds", "keyboard", "monkey") if cardids.id_key(k)] == []


def test_a_bare_row_number_shown_as_an_id_is_flagged():
    assert [t for _, _, t in cardids.find("Close the follow-up (id: 134).")] == ["134"]
    assert cardids.find("Invoice ref: INV-2041, 3 items, $134.00") == []


# ---------------------------------------------------------------------------------------------
# the resolver and the guard
# ---------------------------------------------------------------------------------------------

def _req(status):
    return SimpleNamespace(id=5, status=status, summary="", state="pending")


def test_the_resolver_reads_the_item_then_the_task_then_what_the_run_read():
    status = {"prepare": {"item": ITEM, "task": f"Check billing-web ({IDS[3]}) first"},
              cardids.NAMES_KEY: {IDS[1]: ["orders-web", "application"], IDS[0]: ["not this one", ""]}}
    names = cardids.names_for(_req(status))
    assert names.name(IDS[0]) == "orders-api"          # the item wins over a later read
    assert names.name(IDS[3]) == "billing-web"         # the task text
    assert names.name(IDS[1]) == "orders-web" and names.kind(IDS[1]) == "application"
    got, missing, kind = cardids.resolve(",".join(IDS), names, "tag_or_uuid")
    assert got == ["orders-api", "orders-web", "billing-web"] and missing == 1 and kind == "application"


def test_a_tool_result_is_recorded_as_names_without_any_new_read():
    found = cardids.pairs(LISTED, cardids.tool_kind("mcp__coolify__list_applications"))
    assert {(i, n, k) for i, n, k in found} == {(i, n, "application") for i, n in APPS.items()}


def test_the_guard_names_what_it_can_and_counts_what_it_cannot(caplog):
    req = _req({"prepare": {"item": ITEM}, "confirm": {"tool": DEPLOY, "args": HELD}})
    caplog.set_level(logging.WARNING, logger="inkbox_claude.gate.cardids")
    text = f"Tag or uuid: {','.join(IDS)}\norders-api ({IDS[0]})\n({IDS[2]})\nDone"
    out = cardids.guard(text, req)
    assert out == "orders-api and 3 more\norders-api\nDone"
    assert not cardids.find(out)
    assert "identifier kept off the card (deploy.tag_or_uuid)" in caplog.text
    assert not any(i in caplog.text for i in IDS)          # the identifier itself is never logged
    bare = cardids.guard(f"Redeploy {', '.join(IDS[1:])}", _req({"prepare": {"item": ITEM}}),
                         tool=DEPLOY, args={"tag_or_uuid": ",".join(IDS[1:])})
    assert bare == "Redeploy 3 applications"


# ---------------------------------------------------------------------------------------------
# the incident, replayed
# ---------------------------------------------------------------------------------------------

def test_the_reported_fix_card_names_the_apps_says_what_it_found_and_what_the_button_does(manager):
    req, sent = fix_request(manager)
    shown, labels, _ = laid_out(manager, req)
    # A suggested task (gate/cardspec.py task_card): the alert under its own header lines, then what I would change,
    # what was found and what the button does, each labelled; the steps are behind More.
    assert shown.split("\n\n") == [
        "Suggested task: Bring the four orders and billing apps back up",
        "↩ Coolify · application stopped",
        "Original alert\nSystem: Coolify\nWhat failed: orders-api · application stopped",
        "Description:\norders-api\napplication; exited:unhealthy",
        "I would change",
        f"Found: {FOUND}\nWhat: Redeploy 4 applications on Coolify\nDetail: orders-api\n"
        "Detail: orders-web\nDetail: billing-api\nDetail: billing-web"]
    assert labels[:3] == ["Redeploy 4 apps", "Edit", "Skip"]
    for word in IDS + ["Wait", "Timeout", "Tag or uuid", "An update", "Wrote the change", "1. ", "📎"]:
        assert word not in shown, word
    assert not cardids.find(shown) and not cardids.find(sent)
    assert files_of(manager, req) == []                     # the card shows the whole item: nothing attached


def test_the_same_card_with_nothing_read_to_name_them_counts_them(manager):
    req, _ = fix_request(manager, results=False)
    shown, labels, _ = laid_out(manager, req)
    assert "What: Redeploy 4 applications on Coolify" in shown
    assert "orders-web" not in shown.split("What:")[1]
    assert labels[0] == "Redeploy 4 apps"
    assert not cardids.find(shown) and not any(i in shown for i in IDS)


def test_a_system_item_with_no_declared_source_takes_the_systems_label_and_the_items_kind(manager):
    req, _ = fix_request(manager, results=False)
    assert readycard.code_source(req) == "Coolify · application stopped"
    assert readycard.read_step(req) == "Read what Coolify reported about orders-api"
    assert "An update" not in readycard.code_source(req)


def test_a_fix_that_found_no_cause_says_so_in_one_line(manager):
    req = SimpleNamespace(id=1, status={"prepare": {"kind": "fix", readycard.MARK: {"ref": "x"}}})
    args = {"header": "The orders app stopped and is ready to restart", "source": "Coolify · application stopped",
            "plan": ["Read the logs", "Wrote the restart"], "options": ["save"]}
    kept, problems = hosttools.ready_inputs(args, req)
    assert kept is None and any(p.startswith("found is missing") for p in problems)
    kept, problems = hosttools.ready_inputs({**args, "found": f"It points at {IDS[0]}.", "will_do": "Restart it."}, req)
    assert kept is None and any("identifier" in p for p in problems)
    kept, problems = hosttools.ready_inputs({**args, "found": readycard.CAUSE_NOT_FOUND, "will_do": "Restart it."}, req)
    assert problems == [] and kept["found"] == readycard.CAUSE_NOT_FOUND
    assert readycard.fix_found({}) == readycard.CAUSE_NOT_FOUND
    assert "found (what you found" in prepare.prompt_for(SOURCE, ITEM, TASK, kind="fix", ready=True)
    assert "found (what you found" not in prepare.prompt_for(SOURCE, ITEM, TASK, kind="reply", ready=True)


def test_the_card_fits_one_message(manager):
    req, _ = fix_request(manager)
    rest, _ = readycard.card(req, where="telegram", manager=manager)
    assert telegram._u16(telegram.visible(rest)) <= askcard.CARD_ROOM
    assert telegram.fit_card(rest) == rest


# ---------------------------------------------------------------------------------------------
# a held call with no describer of its own
# ---------------------------------------------------------------------------------------------

def test_a_call_with_no_describer_says_its_verb_thing_and_system_never_its_mechanical_inputs():
    req = _req({"prepare": {"item": ITEM}, cardids.NAMES_KEY: {i: [n, "application"] for i, n in APPS.items()}})
    d = heldcall.call_said(DEPLOY, HELD, req)
    assert d["sentence"] == "Redeploy 4 applications on Coolify"
    assert d["things"] == list(APPS.values()) and d["inputs"] == [] and d["button"] == "Redeploy 4 apps"
    one = heldcall.call_said("mcp__coolify__restart_application", {"application_uuid": IDS[0], "timeout": 30}, req)
    assert (one["sentence"], one["things"], one["button"]) == ("Restart orders-api on Coolify", [], "Restart orders-api")
    many = {f"svc{i:02d}x7k2m9q4r8t1w6y3": f"svc-{i}" for i in range(9)}
    seven = heldcall.call_said(DEPLOY, {"tag_or_uuid": list(many)}, _req({cardids.NAMES_KEY: {
        i: [n, "service"] for i, n in many.items()}}))
    assert seven["things"] == [f"svc-{i}" for i in range(6)] + ["and 3 more"]


def test_inputs_that_change_what_happens_are_shown_by_name():
    d = heldcall.call_said("mcp__example-crm__crm_update_record",
                           {"record": "Harbor Freight", "fields": {"stage": "Diligence"}, "page_size": 50,
                            "dry_run": False, "owner_id": "u-88f3a9c2d1e0b7a6", "due": "2026-12-22"},
                           _req({cardids.NAMES_KEY: {"u-88f3a9c2d1e0b7a6": ["Dana Lee", "person"]}}))
    assert d["sentence"] == "Update Harbor Freight on Example Crm"
    assert d["inputs"] == ["Owner: Dana Lee", "Fields: Diligence", "Due: 2026-12-22"]
    assert d["button"] == "Update Harbor Freight"


def test_the_button_names_the_write_and_run_stays_only_for_a_command_or_a_script():
    assert writekinds.button_label("", "Run", tool="mcp__example-crm__crm_create_event", args={}) == "Create event"
    assert writekinds.button_label("", "Run", tool="mcp__host__bash", args={"command": "ls"}) == "Run"
    assert writekinds.button_label("send", "Run", tool=DEPLOY, args=HELD) == "Send"      # the table first
    assert heldcall.describe("mcp__example-cloud__run_script",
                             {"code": "call_boto3(service_name='s3', operation_name='ListBuckets')"})["button"] == \
        heldcall.SCRIPT_ACTION


# ---------------------------------------------------------------------------------------------
# every renderer passes the guard
# ---------------------------------------------------------------------------------------------

ID_ARGS = {"tag_or_uuid": ",".join(IDS), "event_id": IDS[1], "note": f"see {IDS[2]}", "wait": True}


def _held(tool=DEPLOY, args=ID_ARGS, status=None):
    confirm = {"tool": tool, "args": dict(args), "about": [], "kind": "destructive",
               "why": f"The apps {IDS[0]} and {IDS[1]} stopped."}
    return SimpleNamespace(id=41, summary=f"Bring back {IDS[0]}", sender_name="", chat_id="x",
                           original_message="", prompt="", state="pending",
                           status={"confirm": confirm, "deferred": {"kind": "confirm"}, **(status or {})}), confirm


def _all_text(*parts):
    out = []
    for p in parts:
        if isinstance(p, str):
            out.append(telegram.visible(p))
        elif isinstance(p, list):
            out += [telegram.visible(b.get("text", "")) if isinstance(b, dict) else
                    telegram.visible(str(b)) for row in p for b in (row if isinstance(row, list) else [row])]
    return "\n".join(out)


def test_every_card_renderer_keeps_identifiers_off_the_card(monkeypatch):
    monkeypatch.setattr(schedprop, "_cadence_text", lambda s: "every 4 hours")
    monkeypatch.setattr(schedprop, "_first_run_text", lambda s: "2:30 PM today")
    req, confirm = _held()
    texts = []
    held = asyncio.run(askcard.held_card(None, req, confirm))
    texts.append(held)
    for where in ("telegram", "imessage"):
        texts.append(_all_text(*askcard.render_card(held, req.id, where, req=req)))
    texts.append(heldcall.body(req, DEPLOY, ID_ARGS, confirm["why"]))
    offer = {"title": f"Restart {IDS[0]} for the team", "plan": [f"Read the logs of {IDS[0]}", "Restart it"],
             "task": f"Restart {IDS[0]}", "sources": [{"from": "Coolify", "says": f"{IDS[1]} exited"}],
             "would_do": f"Restart {IDS[0]}"}
    texts.append(_all_text(*askcard.suggestion_card(offer, 3, "telegram", req=req)))
    texts.append(_all_text(*askcard.offers_card([offer, {**offer, "plan": []}], 3, "telegram", req=req)))
    texts.append(_all_text(*askcard.offer_card(f"Restart {IDS[0]}", 3, "telegram", req=req)))
    access = {"header": f"Access to restart {IDS[0]} is needed", "source": f"Coolify · {IDS[1]}",
              "plan": [f"Read {IDS[2]}", "Restart it"], "scopes": [],
              "write": {"action": "send", "target": "dana@example.com", "content": f"Restarting {IDS[3]}"}}
    texts.append(_all_text(*askcard.access_card(access, req=req)))
    ready_req = SimpleNamespace(id=42, state="pending", summary="", status={
        "confirm": confirm, "feed_source": SOURCE,
        "prepare": {"kind": "reply", "item": ITEM, readycard.MARK: {"offer": {"title": f"Restart {IDS[3]}"}},
                    readycard.READY: {"header": "", "source": "", "plan": [f"Read {IDS[2]}", "Wrote it"],
                                      "options": ["save"]},
                    readycard.RESULT: {}}})
    texts += list(readycard.card(ready_req, where="telegram"))
    texts += list(readycard.card(ready_req, where="imessage"))
    texts.append(readycard.result_text(ready_req, {"header": f"Status of {IDS[0]} is ready", "source": "Coolify",
                                                   "plan": [f"Read {IDS[1]}", "Wrote the result"],
                                                   "result": f"{IDS[2]} is healthy again"}))
    schedule = SimpleNamespace(title=f"Watch {IDS[0]}", cadence_kind="every", cadence={"minutes": 240},
                               timezone="America/New_York", until=None, scopes=[], report_every_time=False,
                               max_runs=20, prompt="")
    for fn in (lambda: schedprop.format_proposal(schedule),
               lambda: schedprop.format_change(schedule, {"prompt": "x"})):
        try:
            texts.append(fn())
        except Exception as exc:  # noqa: BLE001 - a fake schedule may lack a field one renderer reads
            pytest.fail(f"schedule card failed: {exc!r}")
    leaks = [t for t in texts if t and (cardids.find(telegram.visible(t)) or any(i in t for i in IDS))]
    assert leaks == []


def test_a_held_call_with_a_hand_written_describer_is_unchanged_apart_from_the_guard():
    tool = "mcp__example-google__send_gmail_message"
    args = {"user_google_email": "sam@example.com", "to": "dana@example.com", "subject": "Vendor rating",
            "body": "Hi Dana,\n\nThe scope is attached.\n\nBest,\nSam"}
    req, confirm = _held(tool, args)
    req.summary = "Reply to Dana about the vendor rating"
    confirm["why"] = "Dana asked today."
    guarded_card = asyncio.run(askcard.held_card(None, req, confirm))
    real = cardids.guard
    try:
        cardids.guard = lambda text, *a, **k: str(text or "")
        plain = asyncio.run(askcard.held_card(None, req, confirm))
    finally:
        cardids.guard = real
    assert guarded_card == plain and "Hi Dana," in plain


# ---------------------------------------------------------------------------------------------
# the original is attached only when the card does not show it whole (an email's always is)
# ---------------------------------------------------------------------------------------------

def test_an_original_shown_whole_is_not_attached_and_a_long_one_or_an_email_is():
    short = originals.original("item", "orders-api\napplication; exited:unhealthy", title="orders-api")
    long_ = originals.original("item", "orders-api\n" + "The health check failed again. " * 60, title="orders-api")
    mail = originals.original("email", "From: Dana Lee\n\nShort note.", title="Vendor rating")
    assert originals.shown_whole(short) and originals.unless_whole(short) is None
    assert not originals.shown_whole(long_) and originals.unless_whole(long_) is long_
    assert not originals.shown_whole(mail) and originals.unless_whole(mail) is mail
    assert originals.unless_whole(originals.missing("item", "no words")) is not None


def test_a_ready_card_shows_a_long_original_and_never_attaches_it_as_a_text_file(manager):
    # The owner, 2026-12-18: "these txt files are useless, stop sending them". The item is on the card, as plain lines
    # under its source line; no text file of it goes with the card.
    long_item = {**ITEM, "detail": "application; exited:unhealthy; " + "the health check failed again " * 40}
    req, _ = fix_request(manager, item=long_item)
    assert files_of(manager, req) == []
    rest, _ = readycard.card(req, where="telegram", manager=manager)
    assert "📎" not in telegram.visible(rest) and "the health check failed again" in telegram.visible(rest)


# ---------------------------------------------------------------------------------------------
# the cards kept as fixtures: none shows an identifier
# ---------------------------------------------------------------------------------------------

def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def test_no_card_kept_as_a_fixture_or_a_golden_card_shows_an_identifier():
    from pathlib import Path
    from tests import test_cards_golden as golden
    kept = json.loads((Path(__file__).parent / "fixtures" / "card_templates.json").read_text())
    cards = list(_strings(kept)) + [v for k, v in vars(golden).items() if k.isupper() and isinstance(v, str)]
    assert len(cards) > 50
    assert [c for c in cards if cardids.find(c)] == []


def test_an_email_cards_original_is_on_the_card_never_attached():
    mail = originals.original("email", "From: Dana Lee\n\nCan we talk Friday?", title="Friday")
    req = SimpleNamespace(id=9, state="pending", summary="", status={
        "feed_source": "mail", "confirm": {"tool": "mcp__example-google__send_gmail_message",
                                           "args": {"to": "dana@example.com", "body": "Yes, Friday works."}},
        "prepare": {"kind": "reply", "item": {"key": "mail:m-1", "title": "Friday"}, "original": mail,
                    readycard.MARK: {"ref": "mail:m-1"}}})
    assert readycard.card_attachments(req, content="Yes, Friday works.") == []
    assert originals.files([mail]) == []
