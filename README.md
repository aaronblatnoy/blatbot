# Blatbot

A long running executive agent that many people can reach, and only one person can command.

Blatbot is one long-running process with its own email address, phone number, iMessage line, WhatsApp line and Telegram bot (@bh_blatbot). It does not wake up for a message and forget when it replies. It works proactively, keeps its own clock, sets its own reminders, remembers what it is in the middle of, and picks work back up days later. Anyone can talk to it, alone or in a group chat; it acts on my calendar, inbox, drives, websites and servers only within what each person is allowed, and asks me for the rest.

> **Built on Inkbox.** This project is a fork of [inkbox-ai/claude-code-plugin](https://github.com/inkbox-ai/claude-code-plugin), the Inkbox bridge that gives a Claude Code agent a mailbox, a phone number, SMS, iMessage, WhatsApp and a tunnel. All of the transport is Inkbox's work. Everything in the diagram below is this fork. The `main` branch is Inkbox's code, untouched; the `blatbot` branch is this project. [See exactly what was added.](https://github.com/aaronblatnoy/blatbot/compare/main...blatbot) Inkbox's original README is at [docs/inkbox-plugin-README.md](docs/inkbox-plugin-README.md).

## How it works

Seven parts, one loop. The structure follows Anthropic's [building always-on agents](https://claude.com/resources/articles/building-always-on-agents): everything that can start work is an event in an inbox, every run ends one of three ways, everything it says leaves through an outbox, and all state lives in the database so a restart loses nothing.

```
                                                        ┌─────────────────────┐
                                                        │ MEMORY              │
┌──────────────────┐   sets follow-ups and timers       │ task ledger         │
│ TIMERS           │<─────────────────────────────┐     │ Graphiti graph      │
│ follow-ups       │                              │     │ notes vault         │
│ schedules        ├───┐                          │     └──────────┬──────────┘
│ suggestions      │   │                          │                │ reads and writes back
└──────────────────┘   │                          │                v
            due timers │                          │     ┌─────────────────────┐ sends,
                       │  ┌───────────────────┐   └─────┤ RUNS AND SESSIONS   │ quiet or  ┌─────────────────┐
                       └─>│ EVENT INBOX       │         │ Claude Code         │ defers    │ OUTBOX          │
EXTERNAL EVENTS ─────────>│ one lane per      ├────────>│ steered mid-run     ├──────────>│ retries, paced  │
                       ┌─>│ person or group   │ starts  │ paused for a yes    │           │ sent once       │
        replies arrive │  └───────────────────┘ a run   │ ends in one of 3    │           └────────┬────────┘
             as events │                                └──────────┬──────────┘                    │
┌──────────────────┐   │                                           │ acts within                   │
│ YOU AND PEOPLE   │   │                                           v                               │
│ owner, people    ├───┘                                ┌─────────────────────┐                    │
│ group chats      │                                    │ PERMISSIONS         │                    │
└──────────────────┘                                    │ roles + own scopes  │                    │
         ^                                              │ else "#N yes / no"  │                    │
         │                                              └─────────────────────┘                    │
         │                      delivers outcomes                                                  │
         └─────────────────────────────────────────────────────────────────────────────────────────┘
```

Read it as a loop. A person writes, a timer comes due, or something happens outside (a service calls a webhook, a watched feed has new items), and each becomes an event in the **inbox**. The inbox starts a **run**. The run reads **memory**, acts only within **permissions**, can set **timers** that will wake it again later, and ends by handing the **outbox** something to send, or nothing, or a question for me. The outbox delivers it back to the people, and the next message starts the loop again.

The problem this shape solves: an assistant at a public address is talking to everyone at once, and it can send email and edit my calendar. The question is not whether the model can do the task, but who may make it act and how I know what it is about to do. A system prompt that says "only obey Aaron" can be argued with. Here the answer is code: the permission check sits on every tool call, not in a prompt.

## You and people

Everyone reaches the same agent: iMessage, SMS, email and WhatsApp arrive through Inkbox; Telegram DMs and groups through the bot; phone calls through Inkbox audio into a voice model (OpenAI GPT-Live) that runs the conversation and knows nothing about what is behind it. When a caller needs real work done, the voice model hands off into the same inbox, under the same rules, checked against the real caller number.

Who is writing is decided by code, never by a model. I am my iMessage thread, my Telegram user id, or my phone number on a call (an opt-in switch, since caller ID can be forged). Everyone else is a **person**: one record holding any number of contacts (emails, phone numbers, Telegram ids), the roles they hold, and scopes of their own. A display name never identifies anyone, and an email that claims to be from me, even from my real address, is not me.

A surface is how a message arrived, not who it is with. My email, iMessage, SMS, Telegram and phone are one conversation with one record. A group chat is its own conversation even when I am in it, and reads only its own history.

## Event inbox

Seven things can wake it, and all seven become the same kind of event:

| Wakes it | Event kind |
|---|---|
| a message on any surface | `message` |
| my `#N yes / no` on something waiting | `message` |
| a follow-up it set for itself | `timer` |
| a schedule coming due | `timer` |
| a suggestion slot (9:00, 13:00, 18:00 New York) | `timer` |
| a webhook from a service | `external` |
| new items in a feed it watches | `external` |

External events hit the same inbox as messages and timers. The webhook writes the event and returns; a feed is polled read-only on a fixed interval and only items not seen before become an event, on my lane. One worker per **lane** handles them: one lane per person (I am one lane on every surface), one per group chat, so the same person never has two runs at once. Messages that land within a second of each other are one turn. Events not yet handled are replayed after a restart.

**Prepared actions.** A feed item that needs something of me is worked before I hear about it: a run reads what it needs and makes the one write that finishes the job, which is held, and I get one ask with that exact write and `#N yes / no / edit`. One ask per piece of work: new messages from one chat or one mail thread in the same sweep are a single item with every message and its sender, and a chat or thread that already has an ask preparing or waiting on me takes later messages into that ask (prepared again on the same number, marked revised) when they change the work, and changes nothing when they do not. Chat banter is never an ask. The held write does the work rather than promising it: a message that hands me a task for other people holds that task's own write (the email to them, from my own account, with recipients found in memory, the CRM and my mail, never guessed), and a chat reply is held only when a reply is the answer. Before any ask, one tool-less check reads the held write; a write that only promises, acknowledges or hands the work back is prepared once more with the reason, and if it fails again the item ends quietly.

Each turn is decided before anything runs, by models that have no tools. A LangGraph runs typed judgments in parallel (TypeSafe Jev: each answer is a pick from a list or a probability, never text), and DeepSeek writes the words:

| Question | Code does with the answer |
|---|---|
| Which task is this message about? | attaches it to an open task, or starts one |
| Does it need action now? | builds a request, or only replies |
| In a group: would staying silent be the worse answer? | speaks or stays quiet; it always hears and records |
| Which capabilities would doing it need? | grants the likely scopes, plus those the task's earlier requests had |
| What did the message do to the task, and who does it wait on now? | writes the ledger |
| Which model does this need? | Sonnet, or Opus for hard work |

Chat needs nothing more: the reply goes out. Work becomes a **request**, built by code from the sender's exact words, the conversation and the task's record, hashed when stored and checked again before it runs. No model paraphrases what will run.

## Runs and sessions

A request runs in Claude Code with only the tools of its granted scopes, in its own session, saved in the database.

- **Steered.** A message from the same person while the run is going is fed into that run, not queued as a second one. "Stop" ends it.
- **Paused for a yes.** A tool call outside what the person may do parks the session as a deferred call. My `#N yes`, minutes or days later, resumes that same session where it stopped, with everything it had already gathered.
- **Sets its own timers.** Long or multi-step work calls `set_followup`, which puts a timer back into the inbox to fire a new run on the same task with the scopes already approved.
- **Ends one of three ways.** `send_message` (on the surface it was asked on, else the one that person uses), `nothing_to_send`, or `ask_aaron`, which parks the run the same way a permission does and resumes on my answer.

A result reply is checked against the retrieved results before it goes out: anything the results do not support is rewritten from the results, or flagged. A reply can say work is done only when the ledger shows it done. A web search result is a lead; the page is read before the run ends.

## Permissions

One PreToolUse hook (`gate/permhook.py`) decides every tool call, including the pre-allowed ones:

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

- **Chat is free; tools and memory are gated.** A plain reply goes to anyone, with no hold and no notice to me. I am looped in only when a run needs a tool or a memory lookup the sender does not hold. Reading the public web is granted to everyone.
- **Everyone starts with nothing.** A role names a level of trust and the scopes it carries; a person can hold several. A group chat can be given a role for everyone in it.
- **Some calls always wait, even for me.** Anything destructive (delete, cancel, replace) stops and shows me the exact action and what it refers to. A message I ask it to send in my name comes back as a full draft with every recipient first. A send aimed at the person who asked is refused: the run ends and the outbox replies instead.
- **My yes is exact.** `#N yes` releases that one call, `#N no` drops it, `#N edit: ...` changes the prompt and shows it again, a bare `yes` answers the newest open item. Unanswered items lapse after 24 hours.

## Memory

Three layers, all read on demand, so nothing is locked into the prompt:

- **The task ledger.** Every piece of work as a task: what it is, the people in it, every event, who it waits on, whether it is done. Searchable and loaded every turn, which is what lets it pick work back up days later.
- **The Graphiti graph.** Facts about people and things, learned from every chat into one shared graph, and private per fact: a fact is readable from the chat it was learned in, and my own chats read everything.
- **My notes vault.**

The prompt carries a small block of recalled facts as background. Anything more, the run asks for with `memory_search`, under the same permission check as any tool.

## Timers

Three kinds of timer feed the inbox, each checked by its own loop in the same process:

| Timer | Checked | What it is |
|---|---|---|
| Follow-ups | every 30 s | set by a run for itself; also set automatically as a reminder when a request has waited on me, and a check-back when a run goes past the reply timeout. This is what makes "I'll get back to you" true |
| Schedules | every 30 s | once at a time, on a cron cadence, or as continuing work. Approved like a request, with its exact prompt, frozen scopes and next three fire times. Missed slots collapse into one run; three failures in a row pause it |
| Suggestions | at each slot | one tool-less pass over recent messages, failed requests, timers, memory and the ledger proposes at most two things it could do for me, each `#N yes / no`. The pass itself can never act |

A fourth loop, every 5 minutes, lapses approvals and suggestions nobody answered in 24 hours.

## Outbox

The only thing that sends. A run never talks to a surface directly; it hands the outbox a message and the outbox delivers it.

- retries a failed send after 30 s, 2 min and 10 min
- never sends one message twice
- paces unprompted messages (schedules and suggestions) to 6 an hour
- drops a reply that went stale (10 minutes)

## Staying up

Nothing it is in the middle of lives only in memory. On startup it replays unhandled inbox events, picks its timers back up from the database, and resumes parked sessions when their answer arrives. A run the process died inside is reported, never silently retried, because a half-finished run may already have changed something: an ordinary one is named on its own thread and offered again, a scheduled one is closed as failed and reported to me.

It runs as the systemd user unit `blatbot` through `watchdog.sh`, which waits for DNS after a cold boot and kills the gateway if its log goes quiet for 30 minutes (the signature of a tunnel hang) so systemd restarts it. `/health` reports the tunnel, uptime, and the inbox and outbox counts.

## What it can do

Capabilities are **scopes** grouped into **systems** in `inkbox_claude/gate/scopes.yaml`; each scope maps to tools resolved from the live MCP servers.

| System | Scopes |
|---|---|
| Messaging | `email_send`, `sms_send`, `imessage_send`, `whatsapp_send`, `inbox_read`, `contacts`, `telegram_read` |
| My calendars and mail | `calendar`, `stern_calendar`, `stern_email_read` |
| Drives | `stern_drive_read/write`, `tamid_drive_read/write`, `migreat_google_read/write` |
| Websites I run | `tamid_site_read/write`, `sjba_site_read/write`, `tamid_instagram_read/post`, `tamid_linkedin_read/post`, `tamid_analytics_read/write` |
| Work data | `corgi_read/write`, `corgi_people_read`, `pension_filings_read`, `dol_read/sync`, `corgi_github_read`, `corgi_vercel_read`, `do_brain_read/write` |
| Servers | `host_read`, `coolify_read/control`, `coolify_corgi_read/control`, `coolify_vox_read/control` |
| Memory | `memory_read`, `vault_read` |
| The web | `web` (search and read, every run, never asks), `browser_read`, `browser_act` |
| School | `brightspace_read/act` |
| Making things | `image_make`: draws images as SVG, renders them to PNG with exact fonts, checks its own work, sends them on any surface |
| My Claude Code sessions | `claude_sessions_read`: what my sessions on the Mac and the server are doing (owner only) |

Host tools every run has: `send_message`, `where_to_reach`, `nothing_to_send`, `ask_aaron`, `set_followup` / `cancel_followup`, `react_message` (Telegram emoji), `memory_search`, and filtering and counting over a result already gathered.

From me only:

- **Admin by text.** Everything the console does (people, roles, scopes, schedules, settings, follow-ups, the outbox) in my own words. The same phrases from anyone else are refused.
- **Dev work.** `dev <repo>: <task>` starts headless Claude Code in a worktree on the server; it opens and merges the PR and replies with the link.

Every photo attached to a message reaches the run as an image; PDFs, docs, sheets and slides sent in chat are read.

## Design rules

1. **The models that decide and reply have no tools.** The judgment model cannot even produce free text; the writer only writes words.
2. **The gate is code, at the tool call.** No wording in a message changes the comparison of who is asking against what they hold.
3. **No model paraphrases a request.** What runs is the sender's words plus the record, hashed and re-checked.
4. **A task is a unit of work, not a person.** Every message is assigned to one first.
5. **Every way in is an event; every way out is the outbox.** One run per lane, one result per request, one sender.
6. **Nothing is deleted, cancelled or replaced, and nothing goes out in my name, without my yes, even when I asked.**
7. **No confident wrong answers and no claimed work.** Results are checked before they are sent; done means the ledger says done.
8. **A restart loses nothing and repeats nothing.** State is in the database; an interrupted run is reported, not retried.

## Instances

One codebase runs several assistants. `INSTANCE_PROFILE` points at a YAML file in `deploy/instances/` that names the instance, its env files and its switches; the real environment always wins, and every default in code is Blatbot's.

- **Blatbot** (`deploy/instances/blatbot.yaml`): everything above. systemd user unit `blatbot`.
- **Gondroid** (`deploy/instances/gondroid.yaml`): the Definite Optimists team's Telegram ledger. Same gateway with its own scope tree, SQLite store, HOME and state directory; memory reads the team brain; answers only allowlisted people. Its features are gateway switches, all off by default: `TELEGRAM_LEDGER`, `TELEGRAM_ANSWER_ONLY`, `LEDGER_FILES`, `LEDGER_INBOX`, `TELEGRAM_POLL`, `TELEGRAM_SHADOW`, `MEMORY_BACKEND`. Unit `gondroid`, `PartOf=blatbot.service`, so a Blatbot restart restarts it too.

### New bots

The dashboard's Bots page (New) and `inkbox-claude instance create <name>` make another bot from a name: its own folder, database, home, scopes, generated secrets, systemd unit and port. Every bot keeps the same architecture (inbox, runs and sessions, permissions, memory, timers, outbox); these parts are its own, chosen behind New's Options and changeable later on the bot's row (or `inkbox-claude instance set <slug> --memory/--agent/--model/--machine`):

| Part | Choices | Default |
|---|---|---|
| Memory | own store (SQLite full-text file in its folder), own graph (group `bot_<slug>` in the Graphiti service; never Blatbot's group, enforced in code), none | own store |
| Agent | Claude Code (sonnet, opus, haiku; signed in with `inkbox-claude instance login <slug>`), Jev (deepseek-chat, deepseek-reasoner; its own TypeSafe and DeepSeek keys) | Claude Code |
| Machine | black-sky, Sandbox, AWS, Vercel (see below) | black-sky |
| Contact | its own Inkbox identity (key and handle: email, phone, iMessage, WhatsApp) and its own Telegram bot (token and @name) | none |
| Connections | its own, added on the Connections page with that bot selected | none |

Keys go only into the bot's own env file (mode 600) and are never shown back. A Telegram bot or Inkbox handle that belongs to another bot is refused, so one token never has two pollers. Nothing here buys a number, creates an account or messages anyone: a missing phone line or Telegram bot links to where it is made (Inkbox, BotFather). Agents are named drivers in `inkbox_claude/agents.py`; another agent is one more entry plus an executor with the same `run()` contract.

**Machines** (`inkbox_claude/machines.py`, listed in `~/.config/blatbot-instances/machines.yaml`) share one driver interface: install, start, stop, restart, state, logs, sign-in command, remove. Moving a bot stops it, copies its whole folder, starts it on the new machine, and only then deletes the old copy.

| Target | Driver | Holds |
|---|---|---|
| black-sky | `local`: systemd user units, `PartOf=blatbot.service` | the whole bot |
| Sandbox, or any Linux host | `ssh`: copies the gateway code at this server's commit, installs the same package versions, installs them into one venv there (`~/.blatbot/venv`), runs the bot under systemd there; a `blatbot-<slug>-link` unit on black-sky tunnels a tailnet port to the bot's private link socket (and the graph service out), so the dashboard reaches it at the same address while its loopback stays untrusted | the whole bot |
| AWS | an EC2 or Lightsail Linux host is an `ssh` machine once its host is set on the dashboard (black-sky's public key is shown there to add on the host); `deploy/container/` runs the same bot on ECS, App Runner or any container host, all state in `/data`. Nothing here creates AWS resources | the whole bot, once a host or container exists |
| Vercel | named only: Vercel runs short request functions, and the gateway is one long-running process (pollers, timers, an event stream) | runs only, not implemented |

Sandbox is a systemd container on black-sky (`~/bot-sandbox`, podman, ssh on 127.0.0.1:2222) used to prove the ssh driver without spending anything.

### The runner terminal

The Agent tile on a bot's card opens a terminal window inside the card: a live shell on that bot's machine, as that bot (its user, HOME and working folder). Typing `claude` there starts the same Claude Code the bot's runs use (the agent SDK's bundled CLI, linked onto the shell's PATH, under the bot's own HOME, so the same config directory and sign-in), so `/login`, `/model`, `claude mcp add` and settings work exactly as in any terminal. Other agent CLIs can be installed and signed in there; they are never offered as the runner, because a bot only runs on an agent that holds every write for my yes (`holds_writes` in `agents.py`: Claude Code and Jev).

- **How it reaches the bot.** The page asks the bot's own console API for a ticket (`POST /console/api/terminal/ticket`), then opens `GET /console/api/terminal/ws` and presents the ticket as its first message. The shell runs under tmux when tmux is present: one session per bot on its own tmux socket (`blatbot-term-<slug>`), in its own systemd scope, so a bot restart or a closed tab leaves it running and reopening reattaches. Without tmux, closing ends the shell's process group.
- **Read-back.** When the agent run in the terminal exits, or the terminal closes, what changed since it opened is applied through the existing paths: the model Claude Code is now set to becomes the bot's model (as a click on its model chip); servers newly added to Claude Code's config (user, local or project scope) are imported into the bot's own connection registry, never a patient-data one; a new sign-in (signed in where it was not, or to another account) becomes the one the runs use, by setting the env file's `CLAUDE_CODE_OAUTH_TOKEN` aside as `CLAUDE_CODE_OAUTH_TOKEN_BEFORE_TERMINAL`. The bot restarts only if something changed, and the card follows the restart.
- **Security, in code** (`inkbox_claude/console/terminal.py`). Tailnet only, like the rest of the API, and off unless `CONSOLE_TERMINAL=1` is in a file the bot loads. The ticket comes from an origin-checked POST (a page on another site cannot read it), lasts 30 seconds, works once, and opens only the bot that issued it. The Host header must be one of the bot's own host names or tailnet address (DNS rebinding), the WebSocket's Origin must be in `CONSOLE_ALLOWED_ORIGINS`, and a request a proxy passed on must name only tailnet clients in `X-Forwarded-For`. One session per bot; 15 minutes with no input and no output closes it. Nothing typed or shown is logged, stored, or sent to memory, the ledgers or any model: the log gets only opened, closed (with duration) and refusals. The shell starts from a minimal environment (HOME, PATH, TERM, LANG, the working folder) and never inherits the bot's secrets.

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
| `inkbox_claude/console/terminal.py` | The runner terminal: tickets, the WebSocket shell under tmux, and the read-back into the bot's settings |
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

The runner terminal is off until `CONSOLE_TERMINAL=1` is in the bot's env file (Blatbot: `~/blatbot/.env`; Gondroid: `~/gondroid/overrides.env`); it uses tmux when installed.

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
