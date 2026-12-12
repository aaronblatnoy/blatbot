# Template-text validation

Baseline: `origin/blatbot` at `5b9a12db317aa5a552d391c80d52dbe3d6fd783a`, exported with `git archive` into a separate temporary directory. Both runs use the existing project Python 3.12 environment and `env -u GRAPHITI_URL python -m pytest -q`. No live messages or model calls were made deliberately.

Baseline result: **3,392 passed, 27 skipped, 45 failed**. The failures below already occur on the untouched default branch in this environment. Many HTTP tests cannot bind sockets under the sandbox; the other existing assertions are recorded individually rather than assumed to be unrelated.

## Existing failures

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

## Change validation

Final result: **3,421 passed, 27 skipped, 45 failed**. The failure identifiers exactly match the untouched baseline: **zero new failures**. The 29 added regression cases cover saved Go requests, typed yes/go and no precedence, chat isolation, clean choice buttons, failure delivery and exact-request callbacks, callback ownership and replay, action verbs, concrete draft headlines, old-card prompt scrubbing, held-work replies, and quota probing across restarts. Existing rendering tests were updated to the new display contract while keeping their routing, draft-content and state assertions.

No live Telegram/account quota test was performed. The quota tests simulate exhaustion, restoration, repeated exhaustion and restart with persisted state.

## Commit delivery

The workspace's Git metadata is outside the permitted write roots. `git add` failed creating `/Users/aaron_7nh0yzm/blatbot-src/.git/worktrees/blatbot-wt-template-text/index.lock` with `Operation not permitted`. The source and tests are complete in this worktree. A matching commit is packaged in `/private/tmp/blatbot-template-text.bundle`, on branch `fix/template-text`, with the existing `origin/blatbot` commit as its parent. Nothing was pushed.

To attach that commit from an unrestricted shell while this worktree still contains these changes:

```sh
git fetch /private/tmp/blatbot-template-text.bundle fix/template-text
git reset --mixed FETCH_HEAD
```

The reset updates the current branch and index while preserving the working files.
