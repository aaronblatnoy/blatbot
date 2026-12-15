"""Replay a real exchange through the gate, end to end, and check what would have happened.

The gate reads one incoming message in a chain of steps (is it an answer to something waiting, which task
it belongs to, request or reply, which scopes, the request's name, the card). Each step has its own slice
of context, so a fix to one step can break another. A replay is the check on the whole exchange: one real
message, fed through the real gate code with real model calls, against the store as it was just before the
message arrived, with the outcome a person would expect written down beside it.

What a case is (cases.py). One message the owner sent, named by its event in the event inbox (the body and
meta exactly as the gateway handed them to the gate), plus plain checks a person can read ("no card",
"the name is not a question", "scopes are the work mailbox's read scope only"). Cases hold real words and
names, so they live only in the instance's private folder (private/replays/), never in this repository.

What a replay does (worker.py), for one case, in a process of its own:

* the store: a temporary Postgres database copied from a frozen dump of the live one, wound back to the
  moment the message arrived (rewind.py): rows made later are removed, requests and proof reviews that
  changed later are put back as they were, and every guess it had to make is written down as a fidelity
  note beside the result;
* the clock: time.time(), time.localtime() and datetime.now() read the minute the message arrived;
* the walls (sandbox.py): the process runs in bubblewrap with the whole filesystem read-only and the home
  folder a throw-away layer, so nothing it writes outlives it; inside, network is allowed only to the model
  APIs, a subprocess only for a tool-less Claude turn, and every attempt past that is refused and recorded
  as a violation, which fails the case. Every message the gate sends is caught at its send function and
  recorded (text and buttons), never delivered; every Telegram API call is recorded the same way;
* the run: a request the gate starts is followed until Claude Code would begin. Its instructions, context,
  allowed tools and model are recorded and it is parked there. With `run_reads: N` on the case the run is
  started for real with every tool refused except reads, and the arguments of its first N calls recorded;
* the outcome: whether the message was taken as an answer or a comment and to what, the task it was put
  on, requests made or changed (name, scopes, state), every message to him, every run and its context,
  what the store gained, and what the model calls cost.

The runner (runner.py, `python -m inkbox_claude.gate.replay run`) copies the frozen dump into a temporary
database, runs every case in its own sandboxed worker against any checkout (`--code`), checks each case's
expectations, prints one table and exits non-zero on any failure. It stops starting cases once the run's
spend cap is reached.
"""
