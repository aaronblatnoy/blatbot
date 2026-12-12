# Owner delivery second-pass validation

The checkout is `fix/template-text-2`, based on first-pass commit `8a323f8`. The original template/card/quota work is retained.

An untouched `origin/blatbot` (`5b9a12db317aa5a552d391c80d52dbe3d6fd783a`) was exported with `git archive` to a temporary directory. Its full suite returned **3,392 passed, 27 skipped, 45 failed**. All 45 failures were reproduced individually using the same Python environment as this pass. Most are sandbox socket-bind failures; the remaining assertions are listed rather than assumed unrelated.

The test interpreter uses the existing project Python 3.12 environment, with cached Pillow and Playwright available in a temporary environment. The shell's default Python lacks the Claude SDK and is not the project test environment. Tests use mocked senders and headless browser objects; no live proof was sent.

Final command: `python -m pytest -q` using the temporary project interpreter. Result: **3,449 passed, 27 skipped, 45 failed** in 101.67 seconds. The failure set is exactly the 45 reproduced on `origin/blatbot`; there are no added failures. The final focused card/delivery/proof run passed **149 tests**, and the handoff suite passed **14 tests**. `git diff --check` is clean.

The proof contract is unit-tested with mocked browser and sender objects, including headless launch, MP4 conversion, Telegram video transport, successful attachment, missing proof, and transport failure. Real Telegram delivery and live build URLs were not exercised.

The existing formatting assertions were updated to require blank-line spacing and omit internal/PR numbers. Backend codework fixtures explicitly declare their nonvisual result.

## Failures reproduced on origin/blatbot

- `tests/test_cleantext.py::test_the_response_middleware_cleans_every_json_answer`
- `tests/test_connections.py::test_secret_goes_through_a_one_time_link_and_reaches_the_server`
- `tests/test_connections.py::test_console_add_with_secret_and_remove`
- `tests/test_connections.py::test_url_connection_through_the_relay_with_a_bearer_key`
- `tests/test_console_api.py::test_tailnet_gate_blocks_loopback_and_public_peers`
- `tests/test_console_api.py::test_cors_gate_answers_preflight_for_allowed_origin`
- `tests/test_console_api.py::test_event_stream_sets_cors_header_for_allowed_origin`
- `tests/test_console_memgraph.py::test_routes_answer_and_a_bot_without_a_graph_is_a_503`
- `tests/test_console_memory_pages.py::test_page_preview_serves_the_document_sandboxed_and_only_for_live_tokens`
- `tests/test_console_overview.py::test_overview_route_serves_the_contract_shape`
- `tests/test_console_overview.py::test_overview_route_is_gated_by_the_tailnet_origin_check_like_the_others`
- `tests/test_console_overview.py::test_retry_route_is_behind_the_same_origin_gate`
- `tests/test_console_schedule_repair.py::test_get_repair_plan_returns_the_plan_shape`
- `tests/test_console_schedule_repair.py::test_get_repair_plan_404_for_unknown_schedule`
- `tests/test_console_schedule_repair.py::test_post_repair_applies_and_sends_one_proposal`
- `tests/test_console_schedule_repair.py::test_post_repair_is_behind_the_same_origin_gate`
- `tests/test_console_schedules.py::test_action_valid_pauses_an_active_schedule`
- `tests/test_console_schedules.py::test_action_invalid_for_state_returns_409`
- `tests/test_console_schedules.py::test_action_run_now_on_a_paused_schedule_resumes_then_runs`
- `tests/test_console_schedules.py::test_action_on_a_proposed_schedule_names_the_state_plainly`
- `tests/test_console_schedules.py::test_approve_activates_a_proposed_schedule`
- `tests/test_console_schedules.py::test_reject_ends_a_proposed_schedule`
- `tests/test_console_schedules.py::test_approve_is_behind_the_same_origin_gate_as_every_other_console_write`
- `tests/test_console_schedules.py::test_approve_with_no_origin_header_at_all_is_also_refused`
- `tests/test_console_terminal.py::test_ticket_endpoint_checks_origin_host_bot_and_setting`
- `tests/test_console_terminal.py::test_websocket_refuses_no_used_expired_or_foreign_ticket_and_bad_origin_or_host`
- `tests/test_console_terminal.py::test_one_session_per_bot_and_no_terminal_text_in_logs`
- `tests/test_coursework_prepare.py::test_unavailable_agent_is_never_selected`
- `tests/test_coursework_prepare.py::test_agent_cannot_use_an_unavailable_execution_mode[corgi_chat-item1-capabilities1]`
- `tests/test_coursework_prepare.py::test_agent_cannot_use_an_unavailable_execution_mode[corgi_chat-item2-capabilities2]`
- `tests/test_gate.py::test_steer_never_widens_the_runs_scopes`
- `tests/test_gate.py::test_a_run_that_calls_no_tool_is_not_done`
- `tests/test_gate.py::test_an_ask_answered_without_a_tool_is_still_insisted_on`
- `tests/test_group_followup.py::test_group_followup_proposal_and_yes_in_the_group`
- `tests/test_hosted_call_completion.py::test_failed_completion_is_recovered_after_restart`
- `tests/test_hosted_call_completion.py::test_recovery_remains_retryable_when_authoritative_transcript_fails`
- `tests/test_instances.py::test_console_routes`
- `tests/test_instances.py::test_console_trusts_the_link_socket_not_loopback`
- `tests/test_pages.py::test_page_is_stored_and_served_with_security_headers`
- `tests/test_pages.py::test_wrong_and_malformed_paths_are_404_and_nothing_lists_the_directory`
- `tests/test_profile.py::test_blatbot_profile_is_todays_environment`
- `tests/test_qa3_gateway.py::test_a_kept_photo_is_served_by_its_handle_and_a_phi_chat_never`
- `tests/test_qa3_gateway.py::test_a_bot_with_no_picture_gets_a_stand_in_image`
- `tests/test_registry.py::test_connections_api_carries_the_registry_and_keeps_its_old_keys`
- `tests/test_schedule_executor.py::test_access_continuation_uses_saved_session_and_keeps_prompt_hash`


## Card context validation (fix/card-context, December 12)

Cards at rest now keep a bold headline, additional action text and their italic trigger. Group triggers name the chat when the headline does not, and plain run headlines name non-owner requesters. The regression coverage checks trigger retention, the 400-visible-character limit, action deduplication, group context, owner/non-owner wording, and button detection with bold headlines. Held outbound messages use the originating request's trigger rather than their internal hold description.

The requested focused command with `/Users/aaron_7nh0yzm/blatbot-src/.venv/bin/python` passed **128 tests**. The full-suite interpreter needs Pillow and Playwright from the cached paths in `/tmp/blatbot-test-env/lib/python3.12/site-packages/proof.pth`; these were supplied via `PYTHONPATH`, without changing the project's virtualenv.

Three date-sensitive failures also reproduce individually on untouched `origin/blatbot` (`3a9618c2bedfcee2952447de7ff34804f77a1248`) near local midnight. They assume recent events occurred today, so they are additional baseline failures at this time of day, beyond the 45 above:

- `tests/test_schedcmd_status.py::test_today_lists_finished_things_newest_first`
- `tests/test_schedcmd_status.py::test_today_normalizes_a_first_person_result_and_excludes_a_failed_run`
- `tests/test_stuck_reply_fixtures.py::test_cluster_disappears_from_stuck_after_its_reset_time_passes`

Final full-suite result: **3,450 passed, 27 skipped, 48 failed** in 101.67 seconds. Comparing the failure IDs against the 45 original baseline failures plus the three reproduced date-sensitive failures gives an exact match, with no new failures. The broader card/routing run passed 323 tests, with only the three documented gate failures plus one stale timestamp assertion subsequently corrected and covered by the final full run. `git diff --check` is clean.

The worktree's Git metadata is outside the writable sandbox. Changes were committed in a temporary repository based on the exact branch HEAD and exported as `/tmp/blatbot-card-context.bundle`; the original worktree retains the edits, and no branch was pushed.


## Status and proof validation (fix/status-and-proof, December 12)

Status questions are handled from request, late-run and detached coding-agent state
before routing or task selection. Tests cover empty, queued, running, old/late, and
multiple requests, plus current tool text, Watch links and independent Stop controls.
Typed dev work now has its own durable request ID. Code work records its provenance;
proof is checked by build completion paths and never inferred from the wording of a
chat answer or inherited prompt context.

Proof retry buttons carry the original request ID and original ask. Their requests
retain that task and its scopes, run with typing and no acknowledgement, and attach
evidence to the parent build. Successful proof retry restores a held merge approval.
Unbound legacy buttons fail closed. Local image tests verify parent evidence updates;
mocked browser/transport tests verify capture and failed-delivery handling.

The owner delivery filter drops bookkeeping lines before either the short or expanded
reply is generated. Existing status assertions were updated to the requested direct
Yes/No contract; schedule-context tests use a greeting so they still exercise routing.
The steer/burst methods, ownerdelivery.tap's edit line, and the entire replystyle.shape
function were compared with HEAD and are unchanged. Syntax and diff checks passed.

Focused feature/deferral tests: **104 passed**. Status, follow-up, schedule and wording
regressions: **200 passed**. Live Telegram and deployed build URLs were not exercised.

Final full-suite command used the existing project Python 3.12 interpreter with the
cached Pillow/Playwright paths described above: `python -m pytest -q --tb=short`.
Result: **3,513 passed, 27 skipped, 45 failed**, in 115.93 seconds. Comparing all failure
node IDs against this document gives exactly the 45 original baseline failures and
**zero unexpected failures**. All three previously documented midnight-sensitive
cases passed in this run. The final source passed `git diff --check` and compilation.

The worktree remains based on `1bb350c189200b2af8ece0d820cee30369d9c423`.
Its Git index is outside the writable sandbox: staging failed with `index.lock:
Operation not permitted`. The identical changed files are committed in a temporary
checkout and exported to `/tmp/blatbot-status-and-proof.bundle`. No branch was pushed;
the original worktree retains the edits and its branch pointer is unchanged.
