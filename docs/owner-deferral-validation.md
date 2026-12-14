# Owner deferral and cross-surface context validation

Branch: `fix/defer-to-owner`, based on `origin/blatbot` at `3a9618c2bedfcee2952447de7ff34804f77a1248`.

Final full suite: **3,481 passed, 27 skipped, 45 failed** in 108.24 seconds. The failure set exactly matches the 45 test IDs in [owner-delivery-validation.md](owner-delivery-validation.md); there are no additional failures. Command: `/tmp/blatbot-test-env/bin/python -m pytest -q`. The temporary interpreter uses the project's Python 3.12 packages plus the already-cached Pillow and Playwright dependencies.

The regressions cover semantic router and decision-graph deferrals, plain-talk sentinel and fallback wording, run-result deferrals, owner delivery before the group acknowledgement, failed delivery, cross-chat approval/ambiguity/expiry, same-request button decisions, live fake-registry permission answers, and reply association after intervening group messages. Context tests cover all five private owner surfaces, group/non-owner exclusion, count/character/time limits, original speaker attribution, and inclusion in router inputs and run prompts.

Two existing assertions were updated for the requested behavior: complete spaced deferral cards instead of a one-line ask, and configured-owner SMS recognition. Three existing same-day fixtures failed on untouched `origin/blatbot` at midnight; they now freeze at noon in New York so their relative-hour examples stay on the intended day. Their original failures were reproduced separately before changing the fixtures.

`git diff --check` and Python compilation pass. `inkbox_claude/gate/askcard.py` is unchanged. No live messages were sent and no live Postgres connection was available; both database variants use the existing additive column migration path.

The workspace's Git metadata is outside the writable sandbox. Changes are committed in `/tmp/blatbot-defer-commit` on its `fix/defer-to-owner` branch and packaged as `/tmp/blatbot-defer-to-owner.bundle`. Nothing was pushed. To fast-forward the original checkout after review:

```sh
git fetch /tmp/blatbot-defer-to-owner.bundle fix/defer-to-owner
git merge --ff-only FETCH_HEAD
```
