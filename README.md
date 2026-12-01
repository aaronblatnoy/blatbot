# Blatbot

A personal AI assistant that many people can reach, and only one person can command.

Blatbot has its own email address, phone number, iMessage line, WhatsApp line and Telegram bot (@bh_blatbot). Anyone can write to it or call it, alone or in a group chat. It answers on my behalf, keeps a ledger of what each person asked for, remembers what it has learned, and can act on my calendar, inbox, drives, websites and servers. The rule that makes this safe: chatting is free, but every tool call and every memory lookup is checked in code against what the person asking is allowed to do. Anything outside that waits for my yes.

> **Built on Inkbox.** This project is a fork of [inkbox-ai/claude-code-plugin](https://github.com/inkbox-ai/claude-code-plugin), the Inkbox bridge that gives a Claude Code agent a mailbox, a phone number, SMS, iMessage, WhatsApp and a tunnel. All of the transport is Inkbox's work. This fork adds the layer on top: a durable inbox, typed judgments that decide each turn, a reply writer, a task ledger, a permission hook on every tool call, an outbox, long-term memory, schedules, and the Telegram and phone surfaces. The `main` branch is Inkbox's code, untouched. The `blatbot` branch is this project. [See exactly what was added.](https://github.com/aaronblatnoy/blatbot/compare/main...blatbot) Inkbox's original README is kept at [docs/inkbox-plugin-README.md](docs/inkbox-plugin-README.md).

## The problem

Most assistant demos have one user. The interesting case is an assistant that lives at a public address. Candidates email it to book time with me. Colleagues text it. Teammates talk to it in group chats. I call it while walking down the street. They are all talking to the same agent, and that agent can send email, edit my calendar and read my files.

So the question is not "can the model do the task." It is "who is allowed to make it act, and how do I know what it is about to do." A system prompt that says "only obey Aaron" is not an answer, because prompts can be argued with. Blatbot answers it in code, at the tool call.

## How it works

```
  iMessage · SMS · email · WhatsApp          Telegram (DMs + groups)        phone call
          (Inkbox webhooks)                      (bot webhook)          (Inkbox audio -> GPT-Live,
                 │                                    │                   which only delegates)
                 └──────────────────┬─────────────────┴──────────────────────────┘
                                    v
 ┌──────────────────────────────────────────────────────────────────────────────────┐
 │ INBOX   code. The webhook writes an event and returns. One worker per person     │
 │         (per chat for groups), bursts batched, replayed after a restart.         │
 │         Timers (follow-ups, schedules, suggestions) arrive the same way.         │
 └──────────────────────────────────────┬───────────────────────────────────────────┘
                                        v
 ┌──────────────────────────────────────────────────────────────────────────────────┐
 │ WHO IS IT   code, no model                                                        │
 │   owner:  my iMessage thread, my Telegram user id, or my phone (voice opt-in)    │
 │   person: a record with contacts (email, phone, Telegram id) + roles + own scopes │
 │   anyone else: no permissions. A display name never identifies anyone.           │
 │ context: the task ledger, the chat's recent messages and any replied-to message, │
 │   attached images and files, standing instructions, New York date and time       │
 └──────────────────────────────────────┬───────────────────────────────────────────┘
                                        v
 ┌──────────────────────────────────────────────────────────────────────────────────┐
 │ DECIDE   a LangGraph; typed judgments (TypeSafe Jev) in parallel, no tools        │
 │   which task is this?  does it need action?  in a group: should it speak?        │
 │   which scopes would carrying it out need?  what did it do to the task?          │
 │ REPLY WRITER (DeepSeek, no tools) writes the words; it cannot start work         │
 └───────────────┬──────────────────────────────────────────┬───────────────────────┘
          chat only│                                needs work│
                   v                                          v
        reply goes out, no approval         ┌────────────────────────────────────────┐
                                            │ REQUEST  code: sender's exact words +   │
                                            │ conversation + task record, hashed     │
                                            └───────────────────┬────────────────────┘
                                                                v
 ┌──────────────────────────────────────────────────────────────────────────────────┐
 │ RUN   Claude Code (Sonnet by default, Opus when a judgment says the request is   │
 │       hard), only the tools of the granted scopes, one session per request       │
 │                                                                                  │
 │   every tool call -> PERMISSION HOOK (code, permhook.py)                         │
 │      inside the person's role scopes ∪ own scopes ∪ the approved request ─> runs │
 │      outside it ─> deferred: I get "#N yes / no" with the exact call             │
 │      destructive (delete, cancel, replace) ─> always deferred, even for me       │
 │      a send I asked for ─> the draft comes back to me first                      │
 │      a send to the person who asked ─> refused; the run ends instead             │
 │   a message arriving mid-run is steered into the same session                    │
 │                                                                                  │
 │   a run ends one of three ways:                                                  │
 │      send_message   (picks the surface: the one it was asked on, else theirs)    │
 │      nothing_to_send                                                             │
 │      ask_aaron      (a question or a permission; "#N <answer>" resumes it)       │
 └──────────────────────────────────────┬───────────────────────────────────────────┘
                                        v
 ┌──────────────────────────────────────────────────────────────────────────────────┐
 │ OUTBOX   the only sender. Retries with backoff, paces proactive messages,        │
 │          never sends a retried message twice. Result written to the ledger.      │
 └──────────────────────────────────────────────────────────────────────────────────┘
```

The phone is a surface, not a second brain. The voice model runs the conversation and knows nothing about the system behind it; when real work is needed it hands off into the same gateway, under the same rules, checked against the real caller number.

## An always-on agent

The diagram above is one turn. Blatbot is not a chatbot that wakes when a message arrives and forgets when it replies. It is a long-running agent: one process that stays up, keeps its own clock, and remembers what it is in the middle of. Its structure follows Anthropic's [building always-on agents](https://claude.com/resources/articles/building-always-on-agents): **everything that can start work is an event in an inbox, everything it says leaves through an outbox, every run ends one of three ways, and every piece of state lives in the database so a restart loses nothing.**

```
   WHAT CAN WAKE IT                                 WHAT IT REMEMBERS (Postgres)
 ┌──────────────────────────────┐                 ┌──────────────────────────────────┐
 │ a message   (any surface)    │──┐              │ inbox_events   not yet handled   │
 │ a follow-up it set itself    │──┤              │ tasks + events the ledger        │
 │ a schedule coming due        │──┤  kind:       │ requests       what was approved │
 │ a suggestion slot (9/13/18)  │──┼─ message     │ sessions       Claude Code       │
 │ an approval: "#N yes / no"   │──┤  timer       │                sessions to resume│
 │ a webhook from a service     │──┘  external    │ followups · schedules ·          │
 └──────────────────────────────┘     │           │ suggestions    its own clock     │
                                      v           │ outbox         not yet delivered │
 ┌──────────────────────────────────────────┐     │ + the Graphiti memory graph      │
 │ INBOX   written first, handled after.    │     └──────────────────────────────────┘
 │ One lane per person (I am one lane on    │
 │ every surface), one per group chat.      │
 │ One worker per lane: never two runs for  │
 │ the same person at once. Messages that   │
 │ arrive within a second are one turn.     │
 └───────────────────┬──────────────────────┘
                     v
        decide (judgments + reply writer)
                     │ needs work
                     v
 ┌──────────────────────────────────────────┐   a new message from the same person
 │ RUN   one Claude Code session per        │<── while it runs is STEERED into it,
 │       request, saved in `sessions`       │    "stop" ends it
 │                                          │
 │  tool call outside permissions ──> the   │   my "#N yes" days later resumes the
 │  session is PARKED (a deferred call) ────┼──> same session where it stopped, with
 │                                          │    everything it had already gathered
 │  long or multi-step work ──> it calls    │
 │  set_followup: a timer back into the ────┼──> inbox, firing a new run on the same
 │  inbox                                   │    task with the scopes already approved
 │                                          │
 │  ends exactly one way:                   │
 │    send_message · nothing_to_send ·      │
 │    ask_aaron (parks it, like above)      │
 └───────────────────┬──────────────────────┘
                     v
 ┌──────────────────────────────────────────┐
 │ OUTBOX   the only sender. Retries a      │
 │ failed send after 30 s, 2 min, 10 min;   │
 │ never sends one message twice; paces     │
 │ unprompted messages (6 an hour); drops   │
 │ a reply that went stale (10 min).        │
 └──────────────────────────────────────────┘
```

**Loops that run beside the inbox**, all in the one process:

| Loop | Every | Does |
|---|---|---|
| Follow-ups | 30 s | fires due timers into the inbox |
| Schedules | 30 s | fires due schedules; skips an overlap; pauses one after three failures |
| Suggestions | each slot | one tool-less pass proposes at most two things for me to approve |
| Expiry | 5 min | lapses approvals and suggestions nobody answered in 24 h |
| Outbox | continuous | delivers, retries, paces |

On its own it sets **two kinds of follow-up**: a reminder when a request has been waiting on me, and a check-back when a run goes past the reply timeout. That is what lets it say "I'll get back to you" and actually do it.

**Surviving restarts.** Nothing it is doing lives only in memory. On startup it replays the inbox events it had not finished, picks the timers back up from the database, resumes parked sessions when their answer arrives, and reports any run the process died inside: an ordinary one is named on its own thread and offered again, a scheduled one is closed as failed and reported to me. Neither is retried on its own, because a half-finished run may already have changed something.

**Staying up.** It runs as the systemd user unit `blatbot` through `watchdog.sh`, which waits for DNS after a cold boot and kills the gateway if its log goes quiet for 30 minutes (the signature of a tunnel hang), so systemd restarts it. A dropped tunnel makes the gateway exit for a fresh one. `/health` reports the tunnel, uptime and the inbox and outbox counts.

**What it keeps across conversations.** Three layers, all read on demand: the task ledger (what each piece of work is, who it waits on, what happened), the Graphiti graph (facts about people and things, learned from every chat, readable per fact by where it was learned), and my notes vault. The prompt carries a small block of recalled facts as background; anything more, the run asks for with `memory_search`, under the same permission check as any tool.

### The judgments

Jev (TypeSafe's System One model) never writes text. Each call is a question over a JSON state and returns a pick from a list or a probability. Code owns every threshold and every consequence. The ones that run on a turn:

| Question | Answers | Code does |
|---|---|---|
| Which task is this message about? | an open task / new task / no task | attaches it; low confidence starts a new task |
| Does it need action now? | probability | builds a request, or replies only |
| In a group: would staying silent be the worse answer? | probability | speaks or stays quiet (it always hears and records) |
| Which capabilities would carrying it out need? | probability per scope, over a tree of systems | grants the likely scopes plus those the task's earlier requests had |
| What did the message do to the task, who does it wait on, is it done? | event kind / owner, other, nobody / probability | writes the ledger |
| Is every claim in a result reply supported by the results? | probability | rewrites from the results only, else adds a caveat |
| Which model does this request need? | fast / strong | Sonnet or Opus |

DeepSeek writes the words: the reply, a new task's title, and nothing else. When TypeSafe is unavailable, the writer model makes those decisions and the gate still applies.

## What it can do

Capabilities are **scopes** grouped into **systems** in `inkbox_claude/gate/scopes.yaml`; each scope maps to a list of tools resolved from the live MCP servers. The tree today:

| System | Scopes |
|---|---|
| Messaging | `email_send`, `sms_send`, `imessage_send`, `whatsapp_send`, `inbox_read`, `contacts`, `telegram_read` |
| My calendars and mail | `calendar`, `stern_calendar`, `stern_email_read` |
| Drives | `stern_drive_read/write`, `tamid_drive_read/write`, `migreat_google_read/write` |
| Websites I run | `tamid_site_read/write`, `sjba_site_read/write`, `tamid_instagram_read/post`, `tamid_linkedin_read/post`, `tamid_analytics_read/write` |
| Work data | `corgi_read/write`, `corgi_people_read`, `pension_filings_read`, `dol_read/sync`, `corgi_github_read`, `corgi_vercel_read`, `do_brain_read/write` |
| Servers | `host_read`, `coolify_read/control`, `coolify_corgi_read/control`, `coolify_vox_read/control` |
| Memory | `memory_read` (long-term graph), `vault_read` (notes vault) |
| The web | `web` (search and read, granted to every run, never asks), `browser_read`, `browser_act` |
| School | `brightspace_read/act` |
| Making things | `image_make`: draws images as SVG, renders them to PNG with exact fonts, checks its own work, sends them on any surface |
| My Claude Code sessions | `claude_sessions_read`: what my sessions on this Mac and on the server are doing (owner only) |

Host tools every run has: `send_message`, `where_to_reach`, `nothing_to_send`, `ask_aaron`, `set_followup` / `cancel_followup`, `react_message` (Telegram emoji), `memory_search`, filtering and counting over a result already gathered.

Beyond single requests:

- **Follow-ups.** A run can set its own timer: a reminder on something waiting on me, a check-back on long work. The timer fires a new run on the same task with the scopes already approved.
- **Schedules.** Once at a time, on a cron cadence, or as continuing work. Creating one does not run it: it enters the approval queue with its exact prompt, frozen scopes and next three fire times. Missed slots collapse into one run; three failures in a row pause it.
- **Suggestions.** A few times a day (9:00, 13:00, 18:00 New York), one tool-less pass over recent messages, failed requests, timers, memory and the ledger proposes at most two things it could do for me, each answerable with `#N yes / no`. The pass itself can never act.
- **Steer and stop.** A message I send while a request is running goes into that run. "Stop" stops it.
- **Admin by text.** Everything the console can do (people, roles, scopes, schedules, settings, follow-ups, the outbox) I can also do by texting it in my own words. The same phrases from anyone else are refused.
- **Dev work.** `dev <repo>: <task>` from me starts headless Claude Code in a worktree on the server; it opens and merges the PR and replies with the link.
- **Images and files in.** Every photo attached to a message reaches the run as an image; PDFs, docs, sheets and slides sent in chat are read.

## Permissions

```
 a message arrives carrying handles          telegram:7000000001      "Sam Parker"
            │                                        │                     │
            ▼                                        ▼                     ▼
 each handle becomes (kind, value)          (telegram, 7000000001)    a name: dropped
            │
            ▼
 ┌───────────────────────────┐        ┌─────────────────────────────────────────┐
 │ contacts                  │        │ persons                                 │
 │ (telegram, 7000000001) ───┼──────> │ Sam Parker                              │
 │ (phone,    5550100001) ───┼──────> │   roles: partner, board member          │
 │ (email,    sam@example…) ─┼──────> │   own scopes: (none)                    │
 └───────────────────────────┘        └───────────────────┬─────────────────────┘
                                                          ▼
  matched 0 people ──> no permissions        roles:  partner       ──> [filings_read]
  matched 2 people ──> no permissions                board member  ──> []
  matched 1 person ──> their own scopes  ∪  the scopes of every role they hold
                                                          ▼
                       a tool call inside that set?  ──> runs now
                       anything outside it?          ──> waits for my yes
```

- **Chat is free; tools and memory are gated.** A plain reply goes to anyone with no hold and no notice to me. I am looped in only when a run needs a tool or a memory lookup the sender does not hold. Reading the public web is granted to everyone.
- **Everyone starts with nothing.** A role names a level of trust and the scopes it carries; a person can hold several, plus scopes of their own. A group chat can be given a role for everyone in it.
- **Memory is one shared graph, private per fact.** What it learns from a chat is readable from that chat; my own chats read everything. Nobody else reads a fact learned somewhere they were not.
- **My yes is exact.** `#N yes` releases that one call, `#N no` drops it, `#N edit: ...` changes the prompt and shows it again, a bare `yes` answers the newest open item. Unanswered items expire after 24 hours.

## Design rules

1. **The models that decide and reply have no tools.** The judgment model cannot even produce free text; the writer can only write words. Neither can start work or call anything.
2. **The gate is code, at the tool call.** One PreToolUse hook decides every Claude Code tool call, including pre-allowed ones, from the requester's roles and scopes and the request's approved scopes. Waiting is Claude Code's own deferred tool call, resumed in the same session on my answer. No wording in a message changes that comparison. An email claiming to be from me, even from my real address, is not me.
3. **No model paraphrases a request.** What runs is built by code from the sender's exact words, the conversation and the task's record, hashed when stored and checked again before it runs.
4. **A task is a unit of work, not a person.** Every inbound message is assigned to a task first; every request is written to one. The ledger is searchable and loaded every turn, which is what lets it pick work back up days later.
5. **A surface is how a message arrived, not who it is with.** My email, iMessage, SMS, Telegram and phone are one conversation with one record. A group chat is its own conversation even when I am in it, and reads only its own task history.
6. **In a group it decides whether to speak.** A direct message is always answered; so is a group message that names or @-mentions it, or replies to it. Anything else goes to one judgment, and an undecided judgment stays quiet. A question asked in a group is answered in that group.
7. **Nothing is deleted, cancelled or replaced without my yes, even when I asked.** The run stops before the call and shows me the exact action and what it refers to.
8. **Nothing goes out to another person in my name without me seeing it.** A message I ask to have sent comes back as a full draft with every recipient; only my yes releases it. A reply to someone's own request was already within what they or I approved.
9. **No confident wrong answers, and no claimed work.** A result reply is checked against the retrieved results before it is sent. A reply can report an action done only when the ledger shows it done. A web search result is a lead; the page is read before the run ends.
10. **One run per thread, one result per request, one sender.** A message mid-run is steered into it, not queued as a second run. The outbox is the only thing that sends. A run the process died inside is reported on startup and offered again, never silently retried.

## Instances

One codebase runs several assistants. `INSTANCE_PROFILE` points at a YAML file in `deploy/instances/` that names the instance, its env files and its switches; the real environment always wins, and every default in code is Blatbot's.

- **Blatbot** (`deploy/instances/blatbot.yaml`): everything above. systemd user unit `blatbot`.
- **Gondroid** (`deploy/instances/gondroid.yaml`): the Definite Optimists team's Telegram ledger. Same gateway with its own scope tree, SQLite store, HOME and state directory; memory reads the team brain; answers only allowlisted people. Its features are gateway switches, all off by default: `TELEGRAM_LEDGER`, `TELEGRAM_ANSWER_ONLY`, `LEDGER_FILES`, `LEDGER_INBOX`, `TELEGRAM_POLL`, `TELEGRAM_SHADOW`, `MEMORY_BACKEND`. Unit `gondroid`, `PartOf=blatbot.service`, so a Blatbot restart restarts it too.

Two small standalone services also live here: `deploy/dj-khaled/` and `deploy/migreat-mail/`.

## The console

A private web console, reachable only over the tailnet. It exists so permissions are something I can see rather than something I remember. The page lives in a separate repo, [`blatbot-console`](https://github.com/aaronblatnoy/blatbot-console) (plain HTML/CSS/JS, no build step); this repo serves only `/console/api/*` and `/console/events`, on the gateway's Tailscale address, never the public tunnel.

| Page | Shows | Can change |
|---|---|---|
| Home | waiting, running, recent | nothing |
| Requests | sender, surface, scopes, full message | approve, reject, edit |
| People | persons and their contacts; unassigned contacts from traffic and the Inkbox sync | create, rename, roles, move or remove a contact, merge |
| Roles | scopes per role, members | scopes, members |
| Scopes | the decision tree: system, question, scopes, tools | nothing |
| Tasks | ledger and events | nothing |
| Schedules, Timers | schedules, follow-ups, suggestions | pause, resume, edit, cancel |
| Health | tunnel, uptime, inbox and outbox counts, errors | nothing |
| Settings | every knob, each with its range | one value at a time |

Every change goes through the same commands the messaging surfaces use and publishes an event that redraws open pages. `access.py` returns 404 to any peer outside `100.64.0.0/10`, and refuses a mutation whose Origin is not in `CONSOLE_ALLOWED_ORIGINS`.

## Where the data lives

One Postgres database holds every table: threads and messages, tasks and their events, requests, sessions, people, contacts and roles, schedules, follow-ups, suggestions, inbox and outbox events, settings. Mine is a Coolify-managed Postgres on a loopback-only port. Leave `GATE_DB_PATH` unset (or point it at a file) and the same store runs on SQLite, which is what the tests and Gondroid use. `python -m inkbox_claude.gate.migrate_to_postgres --sqlite <gate.db> --pg-dsn <url>` copies a SQLite store across with ids preserved and prints per-table counts and checksums.

Long-term memory is a separate Graphiti service (`GRAPHITI_URL`), one graph for everything, read through `memory_search`. Still files on the host: the scope registry (`gate/scopes.yaml` and its resolved tool lists), standing instructions (`standing.md`), media, and logs.

## Code map

| Path | What it is |
|---|---|
| `inkbox_claude/gate/manager.py` | The core: one session per person or chat, trust, approvals, the run loop, the phone surface |
| `inkbox_claude/gate/inbox.py` | The durable inbox: events in, one worker per lane, replay on startup |
| `inkbox_claude/gate/decidegraph.py`, `taskpick.py` | The turn as a LangGraph, and the typed judgments |
| `inkbox_claude/gate/router.py` | The reply writer (DeepSeek, zero tools) and the ledger search planner |
| `inkbox_claude/gate/executor.py` | Claude Code runs: hash-checked prompt, scoped tools, steering, deferred calls |
| `inkbox_claude/gate/permhook.py` | The one permission decision for every tool call |
| `inkbox_claude/gate/outcomes.py` | `send_message`, `nothing_to_send`, `ask_aaron`, and which surface a message goes out on |
| `inkbox_claude/gate/hosttools.py`, `imagetool.py`, `ccsessions.py` | In-process tools: follow-ups, memory search, reactions, drawing images, Claude Code sessions |
| `inkbox_claude/gate/scopes.yaml`, `scopes.py`, `../scopes_cli.py` | The scope registry, scope-to-tool mapping, safety classes, and the CLI that checks and re-syncs it |
| `inkbox_claude/gate/store.py`, `pgdb.py` | All state, on Postgres or SQLite |
| `inkbox_claude/gate/graphmem.py`, `knowledge.py` | Long-term memory reads and writes, and who may read which fact |
| `inkbox_claude/gate/schedules.py`, `cron.py`, `suggestions.py` | Schedules, cron maths, proactive suggestions |
| `inkbox_claude/gate/admincmd.py`, `adminphrase.py`, `accesscmd.py` | Admin and access commands by text |
| `inkbox_claude/gate/devwork.py` | `dev <repo>: <task>` |
| `inkbox_claude/gate/rooms.py`, `roommode.py` | Group chats on any channel |
| `inkbox_claude/gate/jevagent.py`, `jevgraph.py` | The alternative executor (see below) |
| `inkbox_claude/gate/settings.py` | The knobs, database first, environment second |
| `inkbox_claude/console/` | The console API |
| `inkbox_claude/telegram.py`, `whatsapp.py`, `live.py` | Telegram, WhatsApp, and the GPT-Live phone bridge |
| `inkbox_claude/instance.py`, `profile.py`, `teamledger.py` | Instance profiles and Gondroid's ledger switches |
| `docs/blatbot-architecture.md` | Longer design notes, timings, Live versus Realtime |

The remaining edits are small hooks inside Inkbox's `gateway.py`, `realtime.py`, `config.py`, `tools.py` and `sessions.py`.

### The other executor

`GATE_EXECUTOR=jev` swaps Claude Code for a loop of typed judgments that picks each tool and fills each argument from values already in play (dates from the clock, ids from earlier results), with a text model only for text that must be composed. On fifteen read-only requests it was right on thirteen at about 7.6 s each, against Claude Code's eleven at about 17 s and $0.17. Claude Code is more reliable on anything new, so it is the engine in use; the safety rules are the same in both.

## Running it

Start with Inkbox's own setup, which creates the agent identity and installs the bridge: [docs/inkbox-plugin-README.md](docs/inkbox-plugin-README.md). Then add to the bridge's `.env`:

```
# Turn on the gate
INKBOX_MODE=gate

# Reply writer (DeepSeek's OpenAI-compatible API; DEEPSEEK_BASE_URL points it elsewhere)
DEEPSEEK_API_KEY=

# Typed judgments (TypeSafe Jev). Without it, the writer model decides.
TYPESAFE_API_KEY=

# Claude Code runs
CLAUDE_CODE_OAUTH_TOKEN=
GATE_EXECUTOR=claude
GATE_SEARCH_URL=http://127.0.0.1:8888/search   # a local SearXNG for web search

# State and memory
GATE_DB_PATH=postgresql://blatbot:<password>@127.0.0.1:5433/blatbot   # or a file path for SQLite
GRAPHITI_URL=http://127.0.0.1:8009

# Who the owner is. These values are the entire trust boundary.
INKBOX_APPROVER_PHONE=+15550100001
INKBOX_APPROVER_IMESSAGE_CONVERSATION_ID=
GATE_APPROVER_TELEGRAM_ID=

# Telegram. Turn privacy mode off in BotFather for groups, then remove and re-add the bot.
TELEGRAM_BOT_TOKEN=
TELEGRAM_WEBHOOK_SECRET=

# Phone voice
OPENAI_API_KEY=
INKBOX_REALTIME_ENABLED=1
INKBOX_VOICE_API=live
GATE_VOICE_TRUST_APPROVER=1   # trust my caller ID (spoofable; off by default)
```

Standing instructions (tone, signature, house rules) go in `standing.md` next to the `.env`; it is read fresh every turn. Most other knobs are in the console's Settings and the database wins over the environment for them. Permissions live only in the console (or by text from me): everyone starts with none.

Tests: `env -u GRAPHITI_URL pytest tests` (unset it so tests never write to a live graph).

### Deploying

There is no auto-deploy. Merge to `blatbot` on GitHub, then on the server:

```
cd ~/blatbot/app && git pull --ff-only github blatbot && systemctl --user restart blatbot
```

That restarts Gondroid too. `/health` on the console port reports the inbox and outbox.

## Honest caveats

- **The scope map is wired to my setup.** `scopes.yaml` names the MCP servers I run. To use this yourself, replace it with your own.
- **Some prompts still say "Blatbot" and "Aaron."** Instance profiles carry the name, but some rules are written for me.
- **The safety classes are name-based.** Whether a tool is destructive or sends to a person is decided by its name and arguments against a maintained pattern. A new tool with an unfamiliar name can slip past the hold until the pattern is updated.
- **A contact is only as strong as its channel.** A Telegram id is stamped by Telegram; an email sender and a caller ID can be forged. That is why my email is never treated as me, and trusting my caller ID is a separate switch.
- **It is a single-owner design.** One person approves. Others can be given roles, but only the owner grants them.
- **The console has no auth of its own.** It is safe because it is only reachable on a private network.
- **Gate mode needs the source tree.** `gate/scopes.yaml` is not in the package manifest, so a built wheel will not start in gate mode.

## Credits and license

The bridge this is built on is [inkbox-ai/claude-code-plugin](https://github.com/inkbox-ai/claude-code-plugin) by [Inkbox](https://inkbox.ai). Their code is included here as a fork so the project runs as a whole, and all credit for the email, SMS, iMessage, WhatsApp, voice transport and tunnel belongs to them. The upstream repository does not currently state a license, so their code remains theirs and this fork makes no claim over it.

The gate, the judgments, the permission hook, the agent, the reply writer, the ledger, the scopes, the memory layer and the GPT-Live bridge were written by [Aaron Blatnoy](https://github.com/aaronblatnoy).
