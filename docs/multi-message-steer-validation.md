# Multi-message steering validation

Branch: `fix/multi-message-steer`.

## Behavior

- In the same chat, a sender's next message within 90 seconds is attached to the live request their previous message started or extended when it is a short qualifier, starts with a continuation cue, or quotes that message.
- This check precedes preflight judgments. Remaining messages carry the actual inbound gap in seconds to the judgment; a parallel choice inside the window needs 0.85 confidence.
- Approved requests merge additions into both the original ask and executable prompt, updating the prompt hash before the executor reads it. Owner Telegram requests wait 1.5 seconds before execution.
- Running requests receive the existing steer input. Accepted additions have no separate acknowledgement or question, remain claimed by the request, preserve its typing pulse, and are not replayed as independent asks if the request fails.
- The console marks the inbound event `Added to <work name>`. Inbox batches never combine different senders. Unaddressed Telegram group fragments reach the burst check before group-reply judgment.

## Regression coverage

`tests/test_multi_message_steer.py` covers the exact trace of the original case at a 2.9-second gap, continuation variants, an independent calendar question at 20 seconds, group sender isolation, reply quotes, pre-start prompt/hash merging, the parallel threshold, expiry, console labels, one combined final answer, debounce, group ingress, inbox batching, request-age versus message-age, and failure handling. Existing steer and gate acknowledgement assertions now require silence. Existing multi-run targeting coverage uses a gap outside the deterministic burst window.

No live Telegram messages were sent and no deployed service was changed. Database queries use the existing tables; no schema migration is needed.

## Test results

The expanded focused command (`test_gate.py`, `test_multi_message_steer.py`, `test_steer_judgment.py`, `test_parallel_runs.py`, `test_ask_poll.py`, and `test_stop_running.py`) finished with **237 passed, 3 failed**. All three failures are listed in `docs/owner-delivery-validation.md`: the existing scope-widening assertion and the two existing tool-use assertions. The targeted hash-tampering regression passes. The Telegram ingress/routing command also passed **80 tests**.

The final full suite finished with **45 failed, 3516 passed, 27 skipped, 23 warnings in 154.01s (0:02:34)**. Every failure matches `docs/owner-delivery-validation.md`; there are no new failures. The three optional after-midnight baseline failures did not occur in this run. `git diff --check` passed.

The worktree’s Git metadata is outside the writable sandbox, so staging there was refused. The changes were committed in a temporary clone based on the exact branch HEAD and exported to `/tmp/blatbot-multi-message-steer.bundle`. The original worktree retains the edits; no push was made.
