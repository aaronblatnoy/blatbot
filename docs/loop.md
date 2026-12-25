# Event loop: current code map

The intended loop is: receive an event with its origin; write it to the durable
Inbox; read the event and its conversation in one deciding step; carry out the
decision with a handler or a run; write outgoing communication to the Outbox.
Results, replies, reviews, button taps and timers return as events. A transport
acknowledgment (for example, dismissing a button spinner) is not a conversation
reply.

This is a map of the current implementation, not a claim that it implements the
whole loop. “In” means that the named boundary writes or consumes a durable row.
“Outside” means the named boundary can act without that row or makes a separate
decision. A function can have both paths. Transport code is part of the Outbox
sender only when invoked by its dispatcher; another caller is a bypass.

## Verified differences from the proposed inventory

* `gate/understand.py::protocol` has all nine listed recognition results.
  `handle` returns without deciding when one matches. `after_fixed_handler`
  retries three of them after the fixed handler declines. The mode switch,
  record-build failure, guard rejection, action failure and empty action can
  also return to the old chain.
* `gate/taskpick.py::TaskPicker` defines fifteen `judge_*` methods. These are
  not fifteen judgments on every message: some judge results, carried steps,
  scope trees or group replies. `gate/router.py::Router` and
  `gate/decidegraph.py::decide` supply additional decision paths.
* `gateway.py::InkboxGateway._telegram_update` explicitly dispatches twelve
  prefixes: `offer:`, `reply:`, `follow:`, `which:`, `whichs:`, `control:`,
  `code:`, `tick:`, `set:`, `always:`, `limit:`, `im:`. All remaining parsed
  taps go to `gate/askcard.py::tap`. `external:`, `from:`, `imessage:`, `re:`
  and `sms:` are not additional button-dispatch branches in this checkout.
* The literal `telegram.*` search finds 25 calls to the seven listed methods: 12 in
  `gateway.py`, five in `gate/askcard.py`, four in `gate/imsgbrief.py`, and
  one each in `gate/stalebuttons.py`, `gate/settingcard.py`,
  `gate/replystyle.py`, and `gate/manager.py`. Eleven of the gateway calls
  implement the sender (`send_to_contact` and `_send_album`); the remaining
  one is the mode-command fallback. An aliased `tg.edit_message` in
  `gate/askcard.py::_tap` adds a sixth call there (26 total). The count alone
  does not identify bypasses.
* Button-only edits add `gate/proofreview.py::_show` (see the exact
  symbol inventory below) and the gateway transport's `edit_buttons` path.
  Provider SDK sends, legacy sessions, and `send_fn` fallbacks add other
  outgoing boundaries. They must not be hidden by a Telegram-only test.

## Entry points and origin

Paths below are relative to `inkbox_claude/`.

| Entry / symbol | Current path | Status |
| --- | --- | --- |
| `gateway.py::InkboxGateway._handle_telegram`, `_telegram_poll`, `_telegram_update` | Webhook or polling update; parses message, tap or membership change | Outside until submitted |
| `gateway.py::InkboxGateway._telegram_route`, `_telegram_dispatch` | Chat, sender, message and reply metadata passed to `_inbox_or_direct`; stale messages and overheard groups are filed separately | In when submission succeeds; outside for direct fallback, group decisions, mode handling and proof comments |
| `gateway.py::InkboxGateway._telegram_update` tap branches | Parsed tap is sent straight to its handler; some handlers create later session/review events | Outside: later events do not persist the original tap before its handler |
| `gateway.py::InkboxGateway._on_mail_received` | Email origin and attachments through `_inbox_or_direct` | Conditional In |
| `gateway.py::InkboxGateway._on_text_received_once` | SMS sender, conversation and message through `_inbox_or_direct` | Conditional In |
| `gateway.py::InkboxGateway._on_imessage_received_once`, `_on_imessage_reaction_received` | Message/reaction origin; group handling may act before message intake | Conditional In |
| `whatsapp.py::_receive_once` | WhatsApp conversation, sender, message and reply metadata | Conditional In via gateway intake |
| `console/routes.py::post_owner_message`, `gate/consolechat.py::submit` | Console owner marker, client deduplication id, optional task/workstream | Conditional In via gateway intake |
| `gateway.py::InkboxGateway._on_external_event`, `_on_a2a_event` | External source/key or A2A task update through external intake | Conditional In; direct fallback remains |
| `gateway.py::InkboxGateway._catch_up_a2a_tasks` | Requeues failed external events or runs directly | Both |
| `gateway.py::InkboxGateway._on_hosted_call_ended`, `_run_hosted_call_completion`, `_open_realtime_bridge`, `_handle_call_ws` | Live audio, tool consultation, call completion | Outside message Inbox; separate realtime/call settlement paths |
| `gateway.py::InkboxGateway._note_outbound_delivery_failure`, `_note_send_rejection`, `_run_failure_turn` | Delivery failures can start a new turn | Outside shared event intake |
| `gate/feeds.py::submit`, `Feeds.poll` | Feed source/item deduplication; `kind=external` event | In on normal submission; source-specific processing also exists |
| `gate/manager.py::GateSessionManager.queue_timer_event`, `release_followup`, `handle_timer_event` | Timer/follow-up row and source key | In if queue is available; direct fallbacks remain |
| `gate/manager.py::GateSessionManager.queue_goal_event`, `handle_goal_event` | Goal event origin and source key | In if queue is available; direct fallbacks remain |
| `gate/sessionloop.py::submit`, `report`, `sync`, `proof_sent`, `report_acted` | Session identity, proof token, report and event key | In: submit or insert durable session event |
| `gate/manager.py::GateSessionManager.execute`, `handle_ask`, `decide_request`; `gate/permhook.py` | Run result, access request, approval and continuation | Outside a single common deciding step; run lifecycle unchanged by this map |
| `console/routes.py` mutation endpoints | Settings, approvals, tasks, roles, schedules and other UI actions invoke their services | Outside general event intake; chat composer is the distinct path above |
| `sessions.py::ContactSession.handle_inbound` | Legacy non-gate session processing | Outside durable gate loop |

## Inbox and decisions

`gate/inbox.py::Inbox.submit` inserts before waking a lane. `lane_for` associates
an event with a conversation/person. `_drain` claims rows, batches compatible
messages and dispatches timers, external events, goals and session events to
separate handlers. Message mode commands can be consumed by `command_handler`
before a session is built. Completion marks rows done/open; exceptions mark rows
failed. This is a durable dispatcher, but not yet one deciding step.

`gateway.py::InkboxGateway._inbox_or_direct` and `_queue_external_event` may
handle directly when the Inbox is disabled or unavailable. `GATE_INBOX` is
therefore a behavior switch, not just a storage implementation detail.

`gate/manager.py::GateSession._handle_inbound` also contains decisions before
`understand.handle`: secret capture, `runstatus.answer`, `_burst_target` and
`_maybe_stop_running`. After the optional step, it calls
`handle_approver_command`, `handle_followup_phrase`, `after_fixed_handler` and
`_route_and_act`. `_route_and_act_turn` recognizes development, admin, access,
settings and role phrases; some of those paths use additional model calls.
`GateSession.decide`, `run_preflight`, `jev_*`, `indexed_task_memory` and the
older router then select tasks, actions and scopes. These are outside the
single-owner-decision requirement even when the original message has an Inbox
row. Secret capture must preserve its existing redaction property in any move.

`gate/understand.py::decide` reads `gate/convrecord.py::build`'s record and asks
the model; `guard` checks the result; `act` carries it out. `_log` attaches the
decision to Inbox ids if present, but catches persistence failures. The supported
surfaces are currently Telegram, iMessage and console; WhatsApp owner recognition
exists in `GateSession.is_approver` but is absent from `understand.SURFACES`.
SMS and email are not authenticated owner surfaces. Live voice has a separate
trust switch and consultation path.

`gate/sessionloop.py::on_event` dispatches `_decide_proof`, `_decide_acted` and
`_decide_failed`. `gate/goalwork.py::on_event` and `run_event` decide goal work.
The owner's press on a goal's card in the console (Run on the goal or on one step,
2026-12-21) is transport only: `console/routes.py::post_goals_fire` calls
`gate/goaldrive.py::take`, which writes one `goal` event (meta `fire`) through
`queue_goal_event`; `goalwork.on_event` hands it to `goaldrive.fired`, which carries
it out once (a press id already carried out is kept in the `GOAL_PRESSES` setting)
through the heartbeat's own starts (`goalbeat.beat`, `goalbeat.start_run`,
`goalwork.start_event`), whose runs enter the inbox again as the goal's own events.
With the inbox off the press is carried out at once, as a goal's answer is.
A message typed in a goal's message box is the owner's console message
(`consolechat.submit` with `goal`): the same `post_owner_message` intake, with the
goal's own conversation task as `console_task` and `console_goal` in its meta, which
`convrecord.build` turns into the goal's section of the record.
`gate/manager.py::GateSessionManager.handle_feed_event` decides feed work.
These consume durable events, but remain separate decisions from the owner
message step. Group and other-person judgments remain outside this migration's
owner scope.

## Work and outgoing communication

`gate/understand.py::_start_work` creates a request and schedules
`GateSessionManager.execute`; `act` may answer an ask, steer/stop a run or send
a reply. The older route, approvals, follow-ups, schedules, goals, external
updates, call completion and console actions can also start or resume work.
The source inventory below lists call sites rather than treating every
`asyncio.create_task` as a user-work run: it also includes polling, typing,
maintenance and other background tasks. All are marked for review where a
durable origin is not established by that symbol alone.

`gate/manager.py::GateSessionManager.send` / `_send` create Outbox rows on their
normal path. `_deliver_outbox`, `_outbox_fallback`, `_fallback_outbox` and
`_dispatch_held` deliver rows through `send_fn`. The configured transport is
`gateway.py::InkboxGateway.send_to_contact`, with `_send_album` and
`whatsapp.py::send` helpers. `_send` still has direct-send failure paths, and
`send_schedule_notice` can call `send_fn` directly. Legacy `sessions.py` also
calls `send_fn` without gate Outbox storage. `tools.py` and `setup_wizard.py`
contain direct provider sends. Card edits outside these sender functions are
listed below. None of these sends is moved by this inventory change.

## Guard scope and remaining work

`tests/test_loop_boundaries.py` compares source call sites with explicit
`file::symbol -> callee` exceptions in `tests/fixtures/loop_allowlist.json`.
Counts catch additional calls inside an existing symbol; exact equality also
rejects removed exceptions. AST body fingerprints pin existing boundary control
flow, so moving dispatch above persistence cannot pass merely by retaining the
same call counts. Comments and line-number shifts do not change fingerprints. Import aliases and provider methods passed to
`asyncio.to_thread` are included. The two owner guards currently inventory old
judgment calls and named decision/recognition definitions conservatively,
including shared group/lifecycle code.

These are source boundary ratchets, **not a proof of owner-path unreachability
or write-before-dispatch control flow**. Dynamic dispatch and recognizers with
unlisted names require review. In particular, the owner allow-lists are not
empty. A complete A/B acceptance gate still needs path-sensitive checks and
behavioral tests for every owner entry, exact command, non-exact phrase,
failure/retry and decision persistence. Until those pass, C must not begin.

## Source boundary inventory

Each entry includes the containing file/symbol, callee and occurrence count.
“In” denotes a known Inbox drain or Outbox sender boundary. “Outside / review”
means that no common-loop guarantee has been established for that call site;
it is not a claim that a background maintenance task is a user-message decision.



### Event writers

| File and symbol | Call / boundary | Count | Status |
| --- | --- | ---: | --- |
| `inkbox_claude/accountledger.py::_events` | `gate.feeds.submit` | 1 | Outside / review |
| `inkbox_claude/console/routes.py::post_owner_message` | `gate.consolechat.submit` | 1 | Outside / review |
| `inkbox_claude/gate/feeds.py::Feeds.poll` | `submit` | 1 | In |
| `inkbox_claude/gate/feeds.py::submit` | `gateway._ensure_inbox().submit` | 1 | In |
| `inkbox_claude/gate/goalwork.py::enter` | `submit` | 1 | Outside / review |
| `inkbox_claude/gate/goaldrive.py::press` | `manager.queue_goal_event` | 1 | In |
| `inkbox_claude/gate/inbox.py::Inbox.submit` | `self.store.insert_inbox_event` | 1 | In |
| `inkbox_claude/gate/manager.py::GateSessionManager.queue_goal_event` | `inbox.submit` | 1 | In |
| `inkbox_claude/gate/manager.py::GateSessionManager.queue_timer` | `inbox.submit` | 1 | Outside / review |
| `inkbox_claude/gate/mcplaunch.py::Relay.run` | `pool.submit` | 1 | Outside / review |
| `inkbox_claude/gate/reporesolve.py::resolve_sync` | `pool.submit` | 1 | Outside / review |
| `inkbox_claude/gate/sessionloop.py::proof_sent` | `submit` | 1 | In |
| `inkbox_claude/gate/sessionloop.py::report` | `submit` | 1 | In |
| `inkbox_claude/gate/sessionloop.py::report_acted` | `submit` | 1 | In |
| `inkbox_claude/gate/sessionloop.py::submit` | `inbox.submit` | 1 | In |
| `inkbox_claude/gate/sessionloop.py::submit` | `store.insert_inbox_event` | 1 | In |
| `inkbox_claude/gate/sharednotes.py::_event` | `.feeds.submit` | 1 | Outside / review |
| `inkbox_claude/gate/todos.py::start` | `.consolechat.submit` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._inbox_or_direct` | `self._ensure_inbox().submit` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway._queue_external_event` | `self._ensure_inbox().submit` | 1 | In |

### Inbound dispatch

| File and symbol | Call / boundary | Count | Status |
| --- | --- | ---: | --- |
| `inkbox_claude/gate/askcard.py::tap` | `_tap` | 1 | Outside / review |
| `inkbox_claude/gate/inbox.py::Inbox._drain` | `session.handle_inbound` | 2 | In |
| `inkbox_claude/gate/manager.py::GateSession.handle_inbound` | `self._handle_inbound` | 1 | Outside / review |
| `inkbox_claude/gate/ownerdelivery.py::tap` | `session.handle_inbound` | 1 | Outside / review |
| `inkbox_claude/gate/replay/worker.py::play` | `session.handle_inbound` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._handle_call_ws` | `session.handle_inbound` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._inbox_external_event` | `self._run_a2a_turn` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._inbox_external_event` | `self._run_external_turn` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._inbox_or_direct` | `self.sessions.get().handle_inbound` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._on_external_event` | `self._run_external_turn` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._on_imessage_reaction_received` | `self.sessions.get().handle_inbound` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._on_imessage_received` | `self._on_imessage_received_once` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._on_text_received` | `self._on_text_received_once` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._run_sent_a2a_update` | `session.handle_inbound` | 2 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_dispatch` | `session.handle_inbound` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_group_maybe` | `self._telegram_dispatch` | 2 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_read_then_route` | `self._telegram_route` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_route` | `self._telegram_dispatch` | 2 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.alwaysrules.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.askcard.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.followbuttons.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.imsgbrief.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.limithold.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.ownerdelivery.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.permprompt.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.proofreview.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.replystyle.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `gate.settingcard.tap` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `self._telegram_route` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._track_a2a_job` | `self._run_a2a_turn` | 1 | Outside / review |
| `inkbox_claude/whatsapp.py::receive` | `_receive_once` | 1 | Outside / review |

### Old judgments

| File and symbol | Call / boundary | Count | Status |
| --- | --- | ---: | --- |
| `inkbox_claude/gate/carry.py::confirm` | `picker.judge_carried_step` | 1 | Outside / review |
| `inkbox_claude/gate/claudeledger.py::ingest` | `judge_fn` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::_act_instead` | `judge_request` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::finalize` | `s.m.router.route` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::judge_action` | `s.m.task_picker.judge_action` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::write_reply` | `picker.judge_reply` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::write_reply` | `s.m.router.route` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._grounding_rewrite` | `self.m.router.route` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._group_plain_talk` | `self.m.router.plain_talk` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._owner_scopes` | `picker.judge_scopes_tree` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._plan_query_safely` | `self.m.router.plan_query` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._route_and_act_turn` | `self.m.router.route` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.decide` | `.decidegraph.decide` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.decide` | `picker.judge_action` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.decide` | `self.m.router.route` | 3 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.ground_reply` | `picker.judge_grounded` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.indexed_task_memory` | `picker.judge_ledger_tree` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.jev_action` | `picker.judge_action` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.jev_event` | `picker.judge_event` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.jev_knowledge` | `picker.judge_vault_tree` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.jev_scopes` | `picker.judge_scopes` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.jev_scopes` | `picker.judge_scopes_tree` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.phrase_result_for_call` | `self.m.router.route` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.run_preflight` | `picker.judge_action` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.run_preflight` | `picker.judge_actionable` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.run_preflight` | `picker.judge_complexity` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.run_preflight` | `picker.judge_event` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.run_preflight` | `picker.judge_ledger_tree` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.run_preflight` | `picker.judge_scopes_tree` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.run_preflight` | `picker.judge_steer_or_parallel` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.run_preflight` | `picker.judge_vault_tree` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.voice_consult` | `self.m.router.route` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._findings_answer_the_goal` | `picker.judge_grounded` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._judge_answers` | `picker.judge_answers` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._pick_model` | `picker.judge_complexity` | 1 | Outside / review |
| `inkbox_claude/gate/proofreview.py::_answers` | `picker.judge_answers` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_group_maybe` | `picker.judge_group_reply` | 1 | Outside / review |

### Decision and recognition definitions

| File and symbol | Call / boundary | Count | Status |
| --- | --- | ---: | --- |
| `inkbox_claude/console/api.py::architecture.decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/console/api.py::decide_request` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/accesscmd.py::match` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/admincmd.py::match` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/adminphrase.py::translate` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/agentmodel.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/connections.py::capture_chat_secret` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::judge_action` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::judge_actionable` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/decidegraph.py::judge_request` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/devwork.py::match` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/dream.py::plan` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/goals.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/goalwork.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/goalwork.py::decide_event` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/googleaccounts.py::matcher` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/groupnames.py::match` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::match_key` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._burst_target` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._handle_inbound` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._maybe_stop_running` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._route_and_act_turn` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._decide_held_message` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.decide_request` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.handle_approver_command` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.handle_followup_phrase` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.handle_task_command` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/ownerdeferral.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/permhook.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/permhook.py::decide_step` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/permhook.py::decide_unjudged` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/personkeys.py::plan` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/proofreview.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/replay/worker.py::instrument.decided` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/reporesolve.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/rolework.py::plan` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/router.py::Router.judge_group_reply_fallback` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/router.py::Router.judge_needs_action` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/runstatus.py::answer` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/runstatus.py::matches` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/schedcmd.py::match_fixed_phrase` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/schedules.py::ScheduleService.decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/schedules.py::ScheduleService.decide_proposal` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::answer` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/scopes.py::match_tools` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/sessionloop.py::_decide_acted` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/sessionloop.py::_decide_failed` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/sessionloop.py::_decide_proof` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/settingcard.py::match` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/settingcard.py::translate` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/stalebuttons.py::settle_offers.match` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/steplimit.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/suggestions.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_action` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_actionable` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_answers` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_carried_step` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_complexity` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_event` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_grounded` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_group_reply` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_ledger_tree` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_proof_feedback` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_public_read` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_reply` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_scopes` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_scopes_tree` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_steer_or_parallel` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_vault_tree` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/tgphoto.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/tickbox.py::matches` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/todos.py::parse_chat` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/todos.py::plan` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/understand.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/understand.py::protocol` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/gate/workscope.py::decide` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/webhook_providers/base.py::WebhookProvider.matches` | `<definition>` | 1 | Outside / review |
| `inkbox_claude/webhook_providers/base.py::match_provider` | `<definition>` | 1 | Outside / review |

### Channel calls

| File and symbol | Call / boundary | Count | Status |
| --- | --- | ---: | --- |
| `inkbox_claude/gate/askcard.py::_edit_tapped` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/askcard.py::_tap` | `.telegram.edit_message` | 2 | Outside / review |
| `inkbox_claude/gate/askcard.py::_tap_offer` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/askcard.py::rerender` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/askcard.py::settle` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/imsgbrief.py::_relabel` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/imsgbrief.py::tap` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/imsgbrief.py::tap` | `.telegram.send_message` | 2 | Outside / review |
| `inkbox_claude/gate/ledgerfiles.py::post` | `mod.send_document` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._deliver_outbox` | `self.send_fn` | 1 | In |
| `inkbox_claude/gate/manager.py::GateSessionManager._dispatch_held` | `self.send_fn` | 1 | In |
| `inkbox_claude/gate/manager.py::GateSessionManager._edit_owner_message` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._fallback_outbox` | `self.send_fn` | 1 | In |
| `inkbox_claude/gate/manager.py::GateSessionManager._outbox_fallback` | `self.send_fn` | 1 | In |
| `inkbox_claude/gate/manager.py::GateSessionManager._send` | `self.send_fn` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.send_schedule_notice` | `self.send_fn` | 2 | Outside / review |
| `inkbox_claude/gate/proofreview.py::_show` | `.telegram.edit_buttons` | 1 | Outside / review |
| `inkbox_claude/gate/replystyle.py::tap` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/settingcard.py::_replace` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gate/stalebuttons.py::_push` | `.telegram.edit_message` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._send_album` | `telegram.send_album` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway._send_telegram_mode_reply` | `telegram.send_message` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `identity.send_email` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `identity.send_imessage` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `identity.send_text` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `telegram.edit_buttons` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `telegram.edit_caption` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `telegram.edit_message` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `telegram.send_document` | 2 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `telegram.send_message` | 1 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `telegram.send_photo` | 2 | In |
| `inkbox_claude/gateway.py::InkboxGateway.send_to_contact` | `telegram.send_video` | 3 | In |
| `inkbox_claude/sessions.py::ContactSession._escalate` | `self.send_fn` | 2 | Outside / review |
| `inkbox_claude/sessions.py::ContactSession._handoff_to_approver` | `self.send_fn` | 2 | Outside / review |
| `inkbox_claude/sessions.py::ContactSession._reply` | `self.send_fn` | 1 | Outside / review |
| `inkbox_claude/setup_wizard.py::_wait_for_imessage_first_message` | `identity.send_imessage` | 1 | Outside / review |
| `inkbox_claude/telegram.py::send_album` | `send_photo` | 1 | In |
| `inkbox_claude/telegram.py::send_album` | `send_video` | 1 | In |
| `inkbox_claude/telegram.py::send_photo` | `send_message` | 2 | In |
| `inkbox_claude/tools.py::build_inkbox_mcp_server.inkbox_send_email._run` | `_identity().send_email` | 1 | Outside / review |
| `inkbox_claude/tools.py::build_inkbox_mcp_server.inkbox_send_imessage._run` | `identity.send_imessage` | 1 | Outside / review |
| `inkbox_claude/tools.py::build_inkbox_mcp_server.inkbox_send_sms._run` | `identity.send_text` | 1 | Outside / review |
| `inkbox_claude/tools.py::build_inkbox_mcp_server.inkbox_send_whatsapp._run` | `_wa.require_method(channel method)` | 1 | Outside / review |
| `inkbox_claude/whatsapp.py::send` | `require_method(channel method)` | 1 | In |

### Work and background starts

| File and symbol | Call / boundary | Count | Status |
| --- | --- | ---: | --- |
| `inkbox_claude/console/api.py::_phi_around` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/console/api.py::create_schedule` | `manager.store.create_task` | 1 | Outside / review |
| `inkbox_claude/console/api.py::retry_request_endpoint` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/console/api.py::retry_request_endpoint` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/console/prepared.py::queue_post` | `store.create_task` | 1 | Outside / review |
| `inkbox_claude/console/terminal.py::get_ws` | `asyncio.create_task` | 4 | Outside / review |
| `inkbox_claude/console/workstreams.py::_rows` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/filestore.py::read_later` | `loop.create_task` | 1 | Outside / review |
| `inkbox_claude/filestore.py::start` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/admincmd.py::open_hold` | `store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/agentmodel.py::rerun_on_default` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/agentmodel.py::rerun_on_default` | `manager.perform_confirmed` | 1 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::_audit` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::_current` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::_put` | `db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::all_overrides` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::entry` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::history` | `db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::latest` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::mark_undone` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/brainoverrides.py::undo_override` | `db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/brainreads.py::reads_of` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/brainreads.py::record` | `db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/brainreads.py::shown` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/chatroles.py::_stored_days` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/codework.py::launch` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/codework.py::start_from_owner` | `manager.store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/consolechat.py::_event_id` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/contactnames.py::nudge` | `loop.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/dream.py::_insert` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/dream.py::_rows` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/dream.py::_undo` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/dream.py::_write` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/dream.py::start_now` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/dryrun.py::chat_run` | `volatile.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/episodes.py::_rows` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/executor.py::Executor.run` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/feeds.py::Feeds.save` | `self.store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/feeds.py::Feeds.state` | `self.store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/feeds.py::save_snapshot` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/feeds.py::snapshot` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/feeds.py::submit` | `store._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/feeds.py::tell_due_soon` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/goalbeat.py::_task_id` | `store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/goalbeat.py::advance` | `.goalwork.start_event` | 1 | Outside / review |
| `inkbox_claude/gate/goalbeat.py::advance` | `start_run` | 2 | Outside / review |
| `inkbox_claude/gate/goalbeat.py::check_goal` | `start_run` | 1 | Outside / review |
| `inkbox_claude/gate/goals.py::_ensure` | `store._db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/goals.py::_insert` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/goals.py::_rows` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/goals.py::_write` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/goals.py::after_run` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/goals.py::before_run` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/goals.py::tell` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/goalwork.py::on_event` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/goalwork.py::on_event.go` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/goalwork.py::start_event` | `store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/groupnames.py::GroupNames.refresh_soon` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/handoff.py::begin` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/handoff.py::begin` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/handoff.py::begin` | `manager.store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/handoff.py::preview` | `volatile.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/headsup.py::start` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/heardnames.py::load` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/heardnames.py::seed` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/inbox.py::Inbox.wake` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/jevagent.py::_SessionWorker.__init__` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/learned.py::_patch_status` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/learned.py::add_note` | `store._db.execute` | 6 | Outside / review |
| `inkbox_claude/gate/learned.py::ensure` | `store._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/learned.py::spawn` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/limithold.py::probe_oldest` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/limithold.py::release` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/limithold.py::run_one` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/limithold.py::tap` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/gate/localmem.py::_db` | `conn.execute` | 4 | Outside / review |
| `inkbox_claude/gate/localmem.py::add` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/localmem.py::count` | `_db().execute` | 1 | Outside / review |
| `inkbox_claude/gate/localmem.py::search` | `_db().execute` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::Contacts.__init__` | `db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/macmessages.py::_attachments` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::_connect` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::_owner_handles` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::_recent_messages` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::_senders` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::load_conversations` | `db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/macmessages.py::op_chats` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::op_groups` | `db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/macmessages.py::op_read` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/macmessages.py::op_search` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/mailpeople.py::_progress` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/mailpeople.py::_rows` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/mailpeople.py::backfill` | `db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/mailpeople.py::record` | `db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._dev_work` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._dev_work` | `self.m.store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._handle_inbound` | `self._steer_into_run` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._route_and_act_turn` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._route_and_act_turn` | `self._dev_work` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._route_and_act_turn` | `self._steer_into_run` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._route_and_act_turn` | `self.m.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._route_and_act_turn` | `self.m.store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession._run_for_call` | `self.m.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.typing_start` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.voice_consult` | `self._run_for_call` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSession.voice_consult` | `self._steer_into_run` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.__init__` | `asyncio.get_running_loop().create_task` | 10 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._dispatch_outbox` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._execute` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._execute` | `self.execute` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._fallback_deferred` | `self.perform_confirmed` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._followup_loop` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._grant_blanket_and_retry` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._grant_blanket_and_retry` | `self.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._handle_let_it_label` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._handle_let_it_label` | `self.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._handle_try_again` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._handle_try_again` | `self.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._queue_people_notice` | `loop.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._refuse_pointless` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._refuse_pointless` | `self.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._resume_drafted` | `self.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._run_followup` | `self.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager._send` | `loop.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.decide_request` | `asyncio.create_task` | 8 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.decide_request` | `self.execute` | 5 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.decide_request` | `self.perform_confirmed` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.deliver_late_result` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.deliver_late_result` | `self.execute` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.family_moved` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.family_moved` | `self.perform_confirmed` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.handle_feed_event` | `self.execute` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.handle_feed_event` | `self.store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.handle_timer_event` | `.goalwork.run_event` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.recover_interrupted` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.recover_interrupted` | `self.perform_confirmed` | 1 | Outside / review |
| `inkbox_claude/gate/manager.py::GateSessionManager.resolve_task` | `self.store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/meetingnotes.py::_all` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/meetingnotes.py::state_set` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/meetingnotes.py::to_graph` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/meetingnotes.py::upsert` | `store._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/meetlinks.py::already` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/meetlinks.py::claim` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/meetlinks.py::mark` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/migrate_to_postgres.py::_table_exists_sqlite` | `conn.execute` | 1 | Outside / review |
| `inkbox_claude/gate/migrate_to_postgres.py::migrate` | `cur.execute` | 7 | Outside / review |
| `inkbox_claude/gate/migrate_to_postgres.py::migrate` | `src.execute` | 2 | Outside / review |
| `inkbox_claude/gate/notwanted.py::_insert` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/notwanted.py::_rows` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/notwanted.py::_write` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/ownerdeferral.py::decide` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/ownerdeferral.py::decide` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/ownerdelivery.py::_run_action` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/ownerdelivery.py::tap` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/pgdb.py::PGConnection._execute` | `cur.execute` | 1 | Outside / review |
| `inkbox_claude/gate/pgdb.py::PGConnection.executescript.run` | `cur.execute` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::_reprepare` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::_rerun` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::action_finished` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::action_finished` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::action_finished` | `manager.store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::handle` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::handle` | `manager.store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::preview` | `volatile.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::recover` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::recover` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/prepare.py::recover` | `manager.perform_confirmed` | 1 | Outside / review |
| `inkbox_claude/gate/proofreview.py::_start` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/proofreview.py::_start` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/proofreview.py::run_review` | `.sessionloop.run_owed` | 1 | Outside / review |
| `inkbox_claude/gate/proofreview.py::tap` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/proofreview.py::console_review` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/replay/rewind.py::Db.q` | `self.conn.execute` | 1 | Outside / review |
| `inkbox_claude/gate/replay/rewind.py::Db.x` | `self.conn.execute` | 1 | Outside / review |
| `inkbox_claude/gate/replay/runner.py::new_case` | `conn.execute` | 2 | Outside / review |
| `inkbox_claude/gate/results.py::approved_ids` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/results.py::finished_since` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/schedcmd.py::_captures_bare_answer` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/schedcmd.py::_message_text` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/schedcmd.py::_recent_notice_schedule` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/schedules.py::ScheduleService._fire` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/schedules.py::ScheduleService._run_fired` | `self.manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::_hold` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::_hold` | `store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::_seen` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::_spawn` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::claim` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::mark` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::owned` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/schoolwork.py::row` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/sentbrain.py::_keep_main` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/sentbrain.py::follow_proof` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/sentbrain.py::keep_message` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/sentbrain.py::outcome` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/sharednotes.py::_all` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/sharednotes.py::_reset_misread` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/sharednotes.py::_write` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/steplimit.py::decide` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/steplimit.py::decide` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.__init__` | `self._db.execute` | 50 | Outside / review |
| `inkbox_claude/gate/store.py::Store._binding_tables_locked` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store._bindings_unlocked` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._commander_person_id_locked` | `self._db.execute` | 5 | Outside / review |
| `inkbox_claude/gate/store.py::Store._commander_pin_unlocked` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._contact_rows` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._ensure_settings` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._has_table` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store._identity_tables` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store._index_name_match_locked` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._key_owner_locked` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._migrate_people_model` | `self._db.execute` | 11 | Outside / review |
| `inkbox_claude/gate/store.py::Store._migrate_person_keyed_tasks` | `self._db.execute` | 7 | Outside / review |
| `inkbox_claude/gate/store.py::Store._migrate_schedule_cadence_model` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store._name_for_handle` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._person_links_table` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._person_row` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._persons_cols` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._record_link_locked` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._resolve_person` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._role_scope_set` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._seed_contact_kinds_locked` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store._seen_unlocked` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._strip_role_locked` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store._sync_commander_role_locked` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store._thread_senders` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store._upsert_contact_locked` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.abandon_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.access_snapshot` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.active_timer_followup_ids` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.active_timer_request_ids` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.add_followup` | `self._db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/store.py::Store.add_message` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.add_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.add_participant` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.apply_contact_name` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.arm_auto_followup` | `self._db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/store.py::Store.attach_identity_key` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.backfill_schedule_runs` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.begin_prepared_call` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.bind_role_chat` | `self._db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/store.py::Store.cancel_auto_followups` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.cancel_followup` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.cancel_request` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.claim_confirmation` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.claim_for_draft` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.claim_inbox_event` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.claim_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.claim_prepared_followup` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.claim_run_message` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.clear_setting` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.console_chat_names` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.console_followups` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.console_inbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.console_memory_stats` | `self._db.execute` | 8 | Outside / review |
| `inkbox_claude/gate/store.py::Store.console_message_texts` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.console_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.console_overview` | `self._db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/store.py::Store.console_task_requests` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.contact_kinds` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.contact_name_handles` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.count_auto_followups` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.create_person` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.create_prepared_child` | `self._db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/store.py::Store.create_prepared_request` | `self._db.execute` | 7 | Outside / review |
| `inkbox_claude/gate/store.py::Store.create_request_once` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.create_schedule` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.create_schedule_run` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.create_task` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.decision_events` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.delete_person` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.delete_schedule` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.drop_role` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.drop_session` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.drop_trust` | `self._db.execute` | 6 | Outside / review |
| `inkbox_claude/gate/store.py::Store.due_followups` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.due_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.due_schedules` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.emails_for_person` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.ensure_commander_role` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.ensure_default_role` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.expire_older_than` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.fail_interrupted_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.fail_old_queued_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.fill_display_titles` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.find_contact` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.finish_followup` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.finish_inbox_event` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.finish_schedule_run` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.first_request_for_task` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_contact` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_followup` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_request` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_response_mode` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_schedule` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_session` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_task` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.get_text` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.group_title` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.has_held_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.headsup_row` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.held_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.held_recipients` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.history` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.history_rows` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.hold_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.hold_prepared_call` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.inbound_by_source_id` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.inbound_for_run` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.inbound_since` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.inbox_counts` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.inbox_event_at` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.inbox_event_by_source` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.inbox_events_since` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.inbox_kind_counts` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.index_person` | `self._db.execute` | 5 | Outside / review |
| `inkbox_claude/gate/store.py::Store.insert_inbox_event` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.interrupted_request_count` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.is_participant` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.known_contact_kind` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.known_group_chats` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.known_people` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.last_drafted` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.last_failed_for_thread` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.last_failed_for_thread_or_person` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.last_finished_for_thread` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.last_inbound_at` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.last_outbound_at` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.last_schedule_run` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.last_sent_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.ledger_index` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.link_people` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.link_request_task` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.link_thread` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.list_pending_inbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.list_people` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.list_texts` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.mark_followup_fired` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.mark_owner_thread` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.mark_person_told` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.mark_steered_message` | `self._db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/store.py::Store.memory_chats_for_person` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.memory_speaker` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.merge_queued_message` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.message_chats` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.message_row` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.message_source_id` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.message_task_marks` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.migrate_direct_scopes` | `self._db.execute` | 6 | Outside / review |
| `inkbox_claude/gate/store.py::Store.move_contact` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.newest_card` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.note_chat_seen` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.note_inbox_decision` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.note_prepared_why` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.note_telegram_identity` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.open_inbox_events` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.open_schedule_proposal` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.open_tasks` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.outbound_lines_between` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.outbox_by_provider_id` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.outbox_counts` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.owner_of_key` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.owner_threads` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.pending` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.pending_followups` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.pending_for_thread` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.pending_requests_for_schedule` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.people_to_announce` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.person_keys` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.put_status` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.query_tasks` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.queue_prepared_fold` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.recent_failed_statuses_for_thread` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.recent_headsups` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.recent_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.recent_outbox_sends` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.recent_requests` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.recent_sent_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.recent_tasks` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.reconcile_commander` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.record_inbound_arrival` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.recover_inbox_events` | `self._db.execute` | 5 | Outside / review |
| `inkbox_claude/gate/store.py::Store.reindex_all` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.reindex_task` | `self._db.execute` | 7 | Outside / review |
| `inkbox_claude/gate/store.py::Store.remember_person` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.remember_synced_people` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.remove_contact` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.rename_role` | `self._db.execute` | 7 | Outside / review |
| `inkbox_claude/gate/store.py::Store.replied_timer_refs` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.request_cancelled` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.request_for_message` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.request_running_for_schedule` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.requests_in_state` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.requeue_failed_inbox_event` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.resolve_handles` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.responses_to` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.retire_text` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.retry_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.review_items` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.review_note` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.review_resolve` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.revise_prompt` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.roles` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.run_message_gap` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.running_requests_for_thread` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.save_text` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.schedule_for_message` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.schedule_runs` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.schedules` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.scopes_for_task` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sender_burst` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_for_message` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_get` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_open_outcomes` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_outbox_by_provider_id` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_outbox_since` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_parts` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_put` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_thread` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.sent_unkept` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.session_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_display_title` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_group_title` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_outbox_meta` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_outbox_state` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_outbox_text` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_response_mode` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_role` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_scopes` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_session` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_session_outbox` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_setting` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_state` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_task_state` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_task_summary` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_task_title` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_task_waiting_on` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_thread` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.set_trust` | `self._db.execute` | 5 | Outside / review |
| `inkbox_claude/gate/store.py::Store.settings` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.snooze_followup` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.steered_into_run` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.surface_history` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.synced_people` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.task_event` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.task_for` | `self.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.task_home_chat` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.task_id_for_request` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.task_ids_for_chat` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.task_ids_for_messages` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.task_ids_for_thread` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.task_with_events` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.tasks_for_person` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.telegram_identities` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.telegram_ids_for_person` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.telegram_rows_like` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.thread_chats` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.thread_counterparts` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.thread_history` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.thread_root` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.thread_route` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.thread_routes` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.thread_state` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.title_by` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.trusted` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.unbind_role_chat` | `self._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/store.py::Store.unlink_person` | `self._db.execute` | 4 | Outside / review |
| `inkbox_claude/gate/store.py::Store.unlinked_contacts` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.update_contact` | `self._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/store.py::Store.update_person` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.update_schedule` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.whatsapp_chats` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/store.py::Store.withdraw_request` | `self._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/suggestions.py::_ensure` | `store._db.execute` | 3 | Outside / review |
| `inkbox_claude/gate/suggestions.py::_rows` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/suggestions.py::_shared_task` | `store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/suggestions.py::_write` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/suggestions.py::consider` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/suggestions.py::decide` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/suggestions.py::decide` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/suggestions.py::decide` | `store.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/taskpick.py::TaskPicker.judge_vault_tree` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/gate/todos.py::_exists` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/todos.py::_insert` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/todos.py::_rows` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/todos.py::_write` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/todos.py::begin` | `_LOOP.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/todos.py::consider` | `loop_.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/todos.py::on_item` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/understand.py::_start_work` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/understand.py::_start_work` | `m.execute` | 1 | Outside / review |
| `inkbox_claude/gate/understand.py::act` | `session._steer_into_run` | 1 | Outside / review |
| `inkbox_claude/gate/understand.py::handle` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/workactions.py::launch_prepared` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gate/workactions.py::run_prepared` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/workround.py::_continue` | `manager.execute` | 1 | Outside / review |
| `inkbox_claude/gate/workround.py::start_watch` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/gate/workscope.py::people_votes` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/workstreams.py::_has_column` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/workstreams.py::_rows` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/workstreams.py::_write` | `store._db.execute` | 1 | Outside / review |
| `inkbox_claude/gate/workstreams.py::ensure` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/workstreams.py::get_or_create` | `store._db.execute` | 2 | Outside / review |
| `inkbox_claude/gate/workstreams.py::on_new_task` | `loop.create_task` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._handle_call_ws` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._note_outbound_delivery_failure` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._on_external_event` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._open_realtime_bridge` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._schedule_hosted_call_completion` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._schedule_hosted_sms_correction_recovery` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_poll` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_route` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._telegram_update` | `asyncio.create_task` | 4 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway._track_a2a_job` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/gateway.py::InkboxGateway.run` | `asyncio.create_task` | 6 | Outside / review |
| `inkbox_claude/imagememory.py::schedule` | `asyncio.get_running_loop().create_task` | 1 | Outside / review |
| `inkbox_claude/live.py::OpenedLiveBridge.run` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/live.py::_live_to_inkbox_pump` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/live.py::_send_greeting` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/realtime.py::OpenedRealtimeBridge.run` | `asyncio.create_task` | 2 | Outside / review |
| `inkbox_claude/realtime.py::_openai_to_inkbox_pump` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/realtime.py::_openai_to_inkbox_pump._finalize_fn_call` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/sessions.py::ContactSession._begin_resume` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/sessions.py::ContactSession._run_turn` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/sessions.py::ContactSession.handle_inbound` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/sessions.py::ContactSession.run_consult` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/sessions.py::ContactSession.run_consult_detailed` | `asyncio.create_task` | 1 | Outside / review |
| `inkbox_claude/teamledger.py::_spawn` | `asyncio.create_task` | 1 | Outside / review |
