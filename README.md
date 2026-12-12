# Blatbot

A long running executive agent that many people can reach, and only one person can command.

Blatbot is one long-running process with its own email address, phone number, iMessage line, WhatsApp line and Telegram bot (@bh_blatbot). It does not wake up for a message and forget when it replies. It works proactively, keeps its own clock, sets its own reminders, remembers what it is in the middle of, and picks work back up days later. Anyone can talk to it, alone or in a group chat; it acts on my calendar, inbox, drives, websites and servers only within what each person is allowed, and asks me for the rest.

It also does work nobody asked for. It watches every connection that can hold something for me (mail, calendar, chats on Telegram and on my Mac, tasks, meeting notes, coursework, code reviews, failed deploys, website contact forms, running GPU pods, signature requests), does the reading and drafting for whatever needs me, and holds the one final write for my yes. It keeps a goal open until the real system shows it is true, and each night it reads its own day and tidies its memory.

> **Built on Inkbox.** This project is a fork of [inkbox-ai/claude-code-plugin](https://github.com/inkbox-ai/claude-code-plugin), the Inkbox bridge that gives a Claude Code agent a mailbox, a phone number, SMS, iMessage, WhatsApp and a tunnel. All of the transport is Inkbox's work. Everything in the diagram below is this fork. The `main` branch is Inkbox's code, untouched; the `blatbot` branch is this project. [See exactly what was added.](https://github.com/aaronblatnoy/blatbot/compare/main...blatbot) Inkbox's original README is at [docs/inkbox-plugin-README.md](docs/inkbox-plugin-README.md).

## How it works

Seven parts, one loop. The structure follows Anthropic's [building always-on agents](https://claude.com/resources/articles/building-always-on-agents): everything that can start work is an event in an inbox, every run ends one of three ways, everything it says leaves through an outbox, and all state lives in the database so a restart loses nothing.

![How everything fits together: external events, timers and people feed one event inbox; the inbox starts runs; runs read and write memory, act within permissions and hand the outbox what to send; prepared actions hold one write for the owner's yes; goals start checks on a heartbeat; a nightly dream tidies memory.](docs/architecture.svg)

Read it as a loop. A person writes, a timer comes due, or something happens outside (a service calls a webhook, a watched feed has new items), and each becomes an event in the **inbox**. The inbox starts a **run**. The run reads **memory**, acts only within **permissions**, can set **timers** that will wake it again later, and ends by handing the **outbox** something to send, or nothing, or a question for me. The outbox delivers it back to the people, and the next message starts the loop again.

Three parts sit on that loop and use the same inbox, runs, permission hook and outbox; none has a way around the hook. **Prepared actions** turn feed items into finished drafts with one write held for my yes. **Goals** keep an outcome open between runs and start a quiet check on a heartbeat. The **dream** reads the day's traces each night and tidies memory.

The problem this shape solves: an assistant at a public address is talking to everyone at once, and it can send email and edit my calendar. The question is not whether the model can do the task, but who may make it act and how I know what it is about to do. A system prompt that says "only obey Aaron" can be argued with. Here the answer is code: the permission check sits on every tool call, not in a prompt.

## You and people

Everyone reaches the same agent: iMessage, SMS, email and WhatsApp arrive through Inkbox; Telegram DMs and groups through the bot; phone calls through Inkbox audio into a voice model (OpenAI GPT-Live) that runs the conversation and knows nothing about what is behind it. When a caller needs real work done, the voice model hands off into the same inbox, under the same rules, checked against the real caller number.

Who is writing is decided by code, never by a model. I am my iMessage thread, my Telegram user id, or my phone number on a call (an opt-in switch, since caller ID can be forged). Everyone else is a **person**: one record holding any number of contacts (emails, phone numbers, Telegram ids), the roles they hold, and scopes of their own. A display name never identifies anyone, and an email that claims to be from me, even from my real address, is not me.

A surface is how a message arrived, not who it is with. My email, iMessage, SMS, Telegram and phone are one conversation with one record. A group chat is its own conversation even when I am in it, and reads only its own history.

## Event inbox

Seven things can wake it, and each becomes an event in the same inbox:

| Wakes it | Event kind |
|---|---|
| a message on any surface | `message` |
| my yes / no on something waiting (a card's button, a tapback, a reply, or a typed `#N yes`) | `message` |
| a follow-up it set for itself | `timer` |
| a schedule coming due | `timer` |
| a suggestion slot (9:00, 13:00, 18:00 New York) | `timer` |
| a webhook from a service | `external` |
| new items in a feed it watches | `external` |

External events hit the same inbox as messages and timers. The webhook writes the event and returns; a feed is polled read-only on a fixed interval and only items not seen before become an event, on my lane. One worker per **lane** handles them: one lane per person (I am one lane on every surface), one per group chat, so the same person never has two runs at once. Messages that land within a second of each other are one turn. Events not yet handled are replayed after a restart.

Two more loops start work without an event: the [goal heartbeat](#goals) and the nightly [dream](#learning-and-dreaming).

Each turn is decided before anything runs, by models that have no tools. A LangGraph runs typed judgments in parallel (TypeSafe Jev: each answer is a pick from a list or a probability, never text), and DeepSeek writes the quick words (the short "checking now" line, a chat reply that needs no run). The answer to work I asked for is never DeepSeek's: it is the run's own words (see [Replies to me](#replies-to-me)).

| Question | Code does with the answer |
|---|---|
| Which task is this message about? | attaches it to an open task, or starts one |
| Does it need action now? | builds a request, or only replies |
| In a group: would staying silent be the worse answer? | speaks or stays quiet; it always hears and records |
| Which capabilities would doing it need? | grants the likely scopes, plus those the task's earlier requests had |
| What did the message do to the task, and who does it wait on now? | writes the ledger |
| Which model does this need? | Sonnet, or Opus for hard work |

A group's reply mode is checked before any of these run. In a mention-only room (the default) only a message that names it, replies to one of its messages or @mentions it reaches the models; a silent room passes nothing on; either way the message is still recorded. Tapbacks obey the same mode: none is passed on in a mention-only or silent room, and a natural room passes on only a tapback placed on a message it sent. The owner changes a room's mode from his own chat with it in plain words, naming the room ("set <chat> to mention only", "mute <chat>", "talk freely in <chat>", "set all groups to silent"), asks "what are the group modes" to see every room by mode, or uses the console's Group chats page. A phrasing counts only when it names a room the store knows.

Chat needs nothing more: the reply goes out. Work becomes a **request**, built by code from the sender's exact words, the conversation and the task's record, hashed when stored and checked again before it runs. No model paraphrases what will run.

**Coursework due soon is always told.** Every coursework poll looks at everything it read: an item due within 36 hours with no record of being submitted is sent to me once, by code, on my updates channel (the item, its course and its due time), whatever triage said (`feeds.tell_due_soon`; what was told is kept in `feed_items` under `due_told`, so a later poll or a restart does not repeat it). On 2026-12-08 a quiz due the next night was triaged quiet twice ("days of lead time", then "already noted"). An item the [school routine](#school) has on a card, has submitted, found already done or is preparing right now is never also told; a quiz it left alone is told with the reason ("Not started by me: it has a time limit (30 minutes).").

### One copy of a browser profile

A connection that drives a browser with one profile (the LMS server, or any server whose environment names a profile directory) can be open in only one process at a time. Inside the gateway there is exactly one copy of each: the warm-pool worker the feeds read through (`gate/jevagent.py` `pool()`). A chat run never starts a second copy. It gets an in-process server with the same name and tools (`gate/profilehold.py` `shared_server`), and every call it makes goes through that same worker, one call at a time (`shared_call`), so the run's first call answers as fast as the feed's do. Before this, each run started its own copy, which could never open the profile the feed's long-lived copy held: on 2026-12-09 every LMS call of a question asked in a group answered `profile_in_use` after about 25 seconds, five in a row, until the run hit its time limit.

- **Which connections.** Local command servers only. A browser server started with `--isolated` (the web browser tools) gives each copy its own throw-away profile, so copies never lock each other out and are left alone; a remote URL server (the accounting site, the cloud browser) is already one process for everyone.
- **A real conflict is waited out.** A coding session in tmux that needs the profile is lent it (above); calls wait for it rather than fail. A `profile_in_use` answer from the server itself (some process outside the gateway) is retried inside the same wait.
- **When the live read still does not answer** (the wait ran out, the server errored, or the call took longer than `GATE_PROFILE_CALL_S` past its wait), the run's tool result carries what the feed itself last read from that connection, with when and how long ago, due items first with their due dates and overdue ones marked (`gate/feeds.py` `snapshot_text`; each poll keeps its items in `feed_snapshots`). The run answers from it, saying how fresh it is, and may not set a follow-up to retry: `set_followup` refuses for a run that was handed the stored read. A stored read older than two days is not offered.

### Feeds

A feed is one read-only look at a system I own, made on a fixed interval (`FEED_POLL_SECONDS`, 300 by default, never below 60; a source that fails five times in a row is polled hourly until it recovers). A feed only reads: it has no write tool. The first successful poll of a source records what is already there and starts nothing. After that, each item not seen before is remembered (for 60 days) and joins one `external` event, up to 15 items to an event (a chat event takes up to 10 per chat), with the rest counted.

| Source | What it reads | A new item is |
|---|---|---|
| `mail` | each of my own mail accounts | a message |
| `calendar` | the next 7 days on my calendars | a new or changed event |
| `coursework` | assignments due in 7 days, notices, released grades, announcements | each new one, and an assignment again when it comes within 4 days of its deadline |
| `code` | pull requests and CI runs of the work repos pushed to in the last 3 days | a pull request whose state or requested reviewers changed (my own, with no reviewer requested, are skipped), and a failed run that is still the newest of its workflow and under 3 days old |
| `corgi_mail` | the work mail account | a message |
| `corgi_chat` | my own Telegram chats with the work team, read through my account | a message from someone else, no older than 2 hours |
| `telegram` | every other direct chat and group on my own Telegram account (not bots, channels, Saved Messages or archived chats, not groups the assistant's own bot is in since it already hears those, and never a chat whose title matches the patient-data pattern) | a message from someone else (not a bot), no older than 2 hours |
| `crm_tasks` | tasks in the work CRM recommended to me, held by me, or with others waiting on me | a new task, or one whose state, holder, priority, due date, blocked or overdue flag changed |
| `mac_messages` | Messages (iMessage and SMS) on my Mac, through the Mac link's read-only recent-chats listing; chats that may concern patient data never leave the Mac | a chat whose newest message is someone else's, no older than 2 hours |
| `linear_issues` | Linear issues assigned to me, not done or canceled | a new one, or a changed due date or priority |
| `meetings` | meeting notes (Granola) from the last 3 days for meetings I attended | a new meeting note; the prepared run reads it for action items that are mine |
| `github_reviews` | open pull requests on my own GitHub account waiting on my review | a new request, or one updated since |
| `work_deploys` | failed deployments on the work Vercel team in the last 3 days | each failed deployment |
| `coolify_issues`, `coolify_vox_issues`, `coolify_work_issues` | what each Coolify instance reports unhealthy | a new problem, or a changed status |
| `tamid_contacts`, `sjba_contacts` | messages sent through the two club websites' contact forms | each new message |
| `runpod_pods` | GPU pods that are running (there is a small spend cap) | a pod running, once per start |
| `signatures` | Dropbox Sign signature requests that are not complete | each new request |
| `overdue` | coursework Brightspace records as overdue (`coursework` covers what is due soon, notices, grades and announcements) | each overdue item |

**Sources are data.** Those first six each have a poller of their own in `gate/feeds.py`, and their item keys never change (a changed key would make every old item look new). Every later source is a row in `gate/feedspecs.py` instead of a new function: which connection and which read tool to call with which arguments, where the rows are in the answer, which fields name a row, which fields make a known row new again when they change, how often to look (a floor `FEED_POLL_SECONDS` cannot go under), and which accounts a prepared run for one of its items loads. Rules that hold for every source:

- **Read only.** A source's tool may not carry a write word in its name, and it joins the fixed list of read tools that is the only thing a poll can call. Tests check every source.
- **Set up or not.** A source whose connection this bot does not have, or whose account it cannot reach, is shown as not set up and is never polled. Gondroid, with its own smaller set of connections, runs the same code.
- **Seeded quietly.** The first successful poll of any source, old or new, records what is already there and asks nothing.
- **Cheap.** At most three sources fetch at once, and after a restart each source waits its turn (12 s apart) before its first poll.
- **No patient data, no Bullpen.** No source reads a medical practice's mail, charts or billing (the connection registry refuses those servers, and a source naming one is refused again), and no source reads Bullpen.
- **Not set up, not failing.** A source whose connection exists but cannot read yet (the Mac link without Full Disk Access, or a service that refuses the connection's sign-in for that read) is shown as not set up and tried again later; one that answers with an error is failing.

**Connections that are not sources.** Every other connection is listed in `NOT_SOURCES` in `gate/feedspecs.py` with one line saying why, and the Proactive page shows that list behind a click, so the count of sources is explainable: reference data (pension and filing data, legal and immigration text, research databases, documentation), memory stores, tools that make or drive something (browsers, design, image generation, paid data), publishing accounts, analytics and bookkeeping reports, firm administration, Bullpen (deliberately not watched), and the connections whose sign-in has lapsed on the server so their tools cannot be read (DocuSign, the personal Vercel account, Supabase). WhatsApp messages and webhook events are not polled because they already arrive in the inbox as they happen.

The `telegram` source counts as a chat like `corgi_chat`: banter is skipped, several messages in a row are one item, and a reply is held as a message from my own account in the same chat.

`feed <source> on|off` and `feeds` by text, the Proactive page and the `FEEDS_OFF` setting all use the same switch. Every source is on by default. `corgi_chat` comes from the work-team ledger (see [Memory](#memory)), and `telegram` reads through the same reader: both need `ACCOUNT_LEDGER` on and run on Blatbot only.

### Meeting links

A few minutes before each of my meetings starts (5 by default), I get its join link, and nobody else does. This is code with no model in it (`gate/meetlinks.py`); it needs no yes because the message only reaches me.

- **Which meetings.** Every timed event on my calendars (the same accounts and read tools as the `calendar` feed) that I accepted, tentatively accepted, have not answered or organised, and that has a way to join online. All-day events, cancelled events, events I declined, out-of-office, focus time and working-location blocks, and events on a shared calendar I am not invited to are left out. A meeting on two of my calendars is one reminder: the copies share the event id, or, failing that, the start and the link.
- **The link.** The event's own video link first (the calendar's conference entry point or Meet link), then a join link found in the location, then in the description. Only joinable shapes count (Zoom, Microsoft Teams, Google Meet, Webex, Whereby, GoTo, Jitsi, Chime, BlueJeans, Around, Skype), so a meeting-chat, dial-in, help or "join instructions" page is never picked. No link, no message.
- **When.** The calendars are read every 2 minutes; due reminders are looked at every 15 seconds. Right before sending, the event is read again from its own calendar: a cancelled or declined meeting is dropped, a moved one waits for its new time, and one moved or created to start inside the lead is sent on the read that first sees it. After a restart the first read runs at once, and a reminder whose mark passed while the gateway was down still goes out if the meeting started at most 3 minutes ago.
- **Once.** Each reminder is claimed in the `meeting_reminders` table (event id and start) before it is sent, so it can never go twice, across restarts or calendars; each occurrence of a recurring meeting is its own reminder. A crash between the claim and the send loses that one reminder rather than repeating it.
- **The message.** Where my updates arrive (`UPDATES_CHANNEL`, see [Which chat](#which-chat)): on Telegram, `<title> at <time>` and the raw link on the next line, with one button that opens the link; on iMessage the same two lines. Times are New York time, with the day added when it is not today.
- **Settings.** `MEETING_LINKS` (on) and `MEETING_LINK_LEAD_MIN` (5, 1 to 60), changeable by asking in chat or in the console's Proactive settings. An instance with no calendars of its own (Gondroid) reads nothing.
- **Checking it.** `GET /console/api/meeting-links` lists what the running loop has scheduled (times and providers only), and `POST /console/api/meeting-links/preview` (`{"days": 7}`) reads the calendars now and returns how many upcoming meetings will get a link and the exact message for the next one, recording and sending nothing.

What happens to an event is decided in [Prepared actions](#prepared-actions). If prepared actions are off, or the triage call fails, the old path runs instead: one run reads the items and sends me at most one short text, or nothing.

## Runs and sessions

A request runs in Claude Code with only the tools of its granted scopes, in its own session, saved in the database.

- **Steered.** A message from the same person while the run is going is fed into that run, not queued as a second one. "Stop" ends it. A short follow-up inside the 90-second burst is taken in silently; any other steer (judged later in a long run, or from someone other than me) is acknowledged with `Got it, adding that.` A steer the run accepted belongs to that request's answer even if the run then fails: **Try again** (button or typed), `let it …` and the permission grant re-create the request with the steered words in its prompt (once, never repeated on a second retry), and **Send what you have** sends them after the findings.
- **Paused for a yes.** A tool call outside what the person may do parks the session as a deferred call. My `#N yes`, minutes or days later, resumes that same session where it stopped, with everything it had already gathered.
- **Sets its own timers.** Long or multi-step work calls `set_followup`, which puts a timer back into the inbox to fire a new run on the same task with the scopes already approved.
- **Ends one of three ways.** `send_message` (on the surface it was asked on, else the one that person uses), `nothing_to_send`, or `ask_aaron`, which parks the run the same way a permission does and resumes on my answer.

### Replies to me

The run writes its answer to me itself, and nothing rewrites it: no second model phrases, summarises or "grounds" it (2026-12-10: "blobs of text are unacceptable. write well and concisely. maybe cut deepseek out of the equation and let runs type in the words"). When a run of mine ends without calling `send_message`, its own closing text is what I get, not a DeepSeek rewrite of it. Only a live phone call still has the answer phrased for speech.

Every run is told how a reply to me reads (`gate/replystyle.py`, `RULE`): a short bold header for a multi-part answer, the answer line, then at most five short bullets. Every header, paragraph, section and bullet has a blank line around it. Names and key values are bold; internal IDs and PR numbers stay out of owner messages. Quotes are at most a dozen words, paragraphs at most two phone lines, with no restated question or closing wrap-up. `replystyle.shape` preserves the spacing and sends a reply **whole unless it is egregiously long** (past about 1,000 visible characters or 14 nonblank lines). Only then is it folded behind a **More** button on the same message (Less folds it back), and what shows at rest is a summary of the whole reply, not its opening: the bold header when there is one, then one or two sentences written by one fast tool-less model turn (`replystyle.summarize`, `prepare.ask_model`, `GATE_FAST_MODEL`) that is given the entire reply (2026-12-12: "the collapsed should be more of a summary rather than a truncation"). The summary is one or two short sentences (the prompt asks for 35 words; past 45 it is sent back) and may use only figures that are written in the reply (`replystyle.summary_problem`: a total the model added up is a new fact, and a wrong one would be the first thing he reads); one that breaks a rule gets a second turn that is told why. If no usable summary comes back within 20 seconds in all (a failure, a list, an ellipsis, an unfinished sentence, a blob, a figure that is not in the reply), the reply's opening sentences are shown instead; the reply is never held back for it, and a reply that is not folded costs no model turn. Nothing is ever cut mid-sentence, no ellipsis is added, and a list is never shown in part; a reply with no clearly shorter summary (one long sentence, a long quote) goes whole (2026-12-12: "if you're cutting off like one line it doesn't make sense", "there shouldn't be any 'cutoffs' when it's 'less'. just like a very executive summary", "don't be too aggressive with it"). Runs are told that a long answer's first paragraph must stand alone as the whole answer. On Telegram `<b>`, `<i>` and `<blockquote>` become message entities. On iMessage, SMS and email there is no More button, so nothing is folded: the tags are removed and the whole reply goes out.

**When something is missing that only I can give, the message is the question** (2026-12-10, of "I can't draft the reply to Tyler without knowing who's actually recording tomorrow ... I've already asked twice ... so I'll stop here": "i don't like the wording of i can't do x, it would be better if it j asked me for the thing"). The rule travels with the reply rule into every run (`gate/askwords.py`, `RULE`): a fact, a choice, a file or a permission only I can supply is asked for in one short line in the ask format, the chat or subject in bold first (`**Judea and Samaria Podcast.** Who is recording tomorrow?`), with answer buttons when the answers are knowable (`ask_aaron` takes `options`, up to four; a tap on one is my answer, `askcard.option_rows`). Never "I can't ... without ...", "I'm unable to", "I don't have", "I won't", "I'll stop here", or an account of what it tried; spoken to me as "you", never "Aaron" or "his"; never that my answer "didn't resolve it" or that it "asked twice". An answer that did not settle it is asked again in fewer words or with choices; past `outcomes.ASK_LIMIT` the ask is still made and simply stays open as a card (no reminder, nothing said about it), since each ask waits for me. A real limit is a request for the one thing I can do ("Connect LinkedIn to let me read those"); with nothing I can do, one plain line of what happened. Code holds the line where every run message to me passes: `askwords.found` detects the wording (words inside a quoted blockquote are other people's and are not read); `send_message` and `ask_aaron` send the run back to rewrite it (twice at most), and a message that still gets through, such as a run's closing text, is rewritten into the ask in `manager.send` by one tool-less Claude turn held to the same detector (never stripped silently; if no clean rewrite comes back the message goes as written and the log says so). `tests/test_ask_not_cant.py` holds the exact message above.

```html
<b>Buyers tab</b>

The first version is ready.

• <b>Dana Ruiz</b> owns review.

• Due <b>Dec 14, 9pm</b>.
```

A reply to someone else that DeepSeek writes is checked against the retrieved results before it goes out: anything the results do not support is rewritten from the results, or flagged. A reply can say work is done only when the ledger shows it done. A web search result is a lead; the page is read before the run ends.

### Fixed messages and controls

Owner-facing templates use short names and values, without reply wrappers, request numbers, quoted prompts, or instructions to type a command. A gate confirmation is a saved request, displayed as `Buyers tab build` with **Go**. Go and the next typed **yes/go** in that chat run that exact saved prompt. Bare yes/no answers the newest question posted in that chat; a card in another chat cannot claim it. When something waits only in other chats, a bare yes/no there gets `Nothing waiting here.`; when nothing is pending anywhere and no tracked question was asked in this chat, the yes/no goes on to the router (it may be answering a free-text question). If a choice is still needed, **Yes to which?** has a short named button for each item; typed names continue to work.

Failures use one line, for example `Screenshots didn't go through — Mac link timed out.`, with **Try again**, **Send what you have** when findings exist, and **Let it …** for a refused tool. A run that stopped on its own and said why (no exception, no refused tool, no limit) is the exception: its own closing words are the message, with **Try again** only, never the generic line (restored 2026-12-12 after a run that had explained itself reached a group as "… didn't go through, hit an error"). These buttons use the same retry, partial-result and permission handlers as typed replies, bound to the request on the message. Telegram callbacks are owner-only, private-chat-only and checked against the delivered keyboard. iMessage/SMS receive one short line without typing instructions. The buttons go to my private chat only: in a group the same line is sent without them, since a tap is accepted in a private chat only. A request a restart interrupted is reported the same way at startup, `Start that build now didn't go through — interrupted by a restart.`, with **Try again** in my private chat like any other failure of mine (2026-12-12: it came without one, because the session rebuilt for my private Telegram chat after a restart did not count as mine; the stored route keeps no Telegram user id, so it is restored from the chat's own id when the stored sender is me). `tests/test_restart_failure_buttons.py`.

Ask cards show the recipient and the real draft's subject and first concrete line (about 90 characters). Their affirmative button names the action: **Send**, **Build**, **Book**, **Post**, **Run**, etc.; **Skip**, supported **Edit**, and existing **Always allow** complete the controls. Existing `ask:` callback data remains valid. More opens the whole card: the draft/action detail and the whole trigger (who asked, where, all their words), each once; an older card whose trigger was an internal prompt opens without it. A stranger's plain ask keeps its "I would ..." line (what he would allow) at rest even when the card is too long: the action's words go first and the trigger's words are cut (`askcard.with_headline`). After an edit the re-sent card says so: `✏️` after the recipient on a held draft, `, revised` after the requester plus a `With your change: ...` line at rest on a plain ask. A run's question about someone else's request names whose ask it is and the chat, then the question, with their words behind More (under it on iMessage). When an ask is named inside a sentence ("Dropped …", "… was already dropped", "That one isn't waiting on you. … is.") it is whose ask it is and their words, never a clipped work name.

### Owner delivery safeguards and build proof

The December 11 delivery pass keeps the earlier short templates, card verbs and quota probe. Every owner delivery goes through the same spacing and identity guards. A third-party “I'll check with Aaron” note never goes to Aaron himself. A completion report that only repeats the message he received is omitted from his chat; its task record remains available.

Runs propose next actions through `ask_aaron` options, with whole-word labels of at most **22 characters**. At send time, a trailing “Say the word and I'll …” or “Want me to …?” is also converted into an action button plus **Not now**, and removed from the text. Tapping the action submits the complete action as a new owner request in that chat, through normal routing and permissions. The callback verifies the owner, private chat, delivered keyboard and unused message. More/Less preserves action buttons. An offer that names nothing to do ("Want me to check anything?") is small talk and stays as written; only a named action becomes a button. The offer line is removed whole, bullet mark included, also when part of it is bold. A quick reply with no run behind it gets the same button in my private Telegram chat; its tap is sent as my own words, since there is no request to attach the action to.

**An action button dies with the action it offered** (2026-12-12, of tapping Start and then More: "once start that build now button gets clicked that button shouldn't be there" and "buttons that are obviously no longer relevant shouldn't be there"). The action buttons are `offer:` (an offer, a listed choice), `follow:` (Try again / Send what you have / Let it ...), `which:` / `whichs:` ("Yes to which?"), `limit:` (the usage-limit notice) and `control:` (Stop / Keep running) and `code:` (Try again on a code change that did not reach a PR); More / Less, links and an ask card's own buttons (`ask:`, settled by `askcard.settle`) are not. When an action is taken, by its button or by typing the same thing, `gate/stalebuttons.py` takes that message's action buttons off Telegram and out of the stored copy on its outbox row (`telegram_buttons`) in the same step, so More / Less (which redraws the keyboard from that copy) can never bring them back; More stays for as long as something is folded, and an opened reply stays opened (`reply_open`). Typed equivalents settle the earlier message: "try again", "send what you have", "let it ..." and the console's retry (the failure's buttons), a typed name for "Yes to which?" (the whole question, and a newer "which?" replaces the older), a stop by any route (its Stop controls and offers), the usage-limit notice once its held requests have run or been dropped (and a newer window's notice replaces the older), and typing the words of a listed choice. Where a handler cannot cheaply find the message, a later tap is answered ("Already handled." / "This action is no longer available.") and takes the dead button off the message and its stored copy then; a button that others on the message can still outlive (one option of "Yes to which?") goes alone. A Telegram edit that fails is logged at WARNING and never stops the action. `tests/test_stale_buttons.py`.

**Choices and approvals are buttons, never numbered text** (2026-12-12, of "Approve a browser probe of ... 1. Probe it now 2. Not now" arriving as plain text: "if it asks for approval i want the damn button"). The text came from a goal's one question (`goalbeat.ask_once`), which wrote its answers into the message and kept them where the card code never looked. Now every way an ask or reply can offer answers ends in Telegram buttons: a goal's `choices` are the card's answers (`askcard.options_of`), and a tap answers the goal where his typed answer would (`goals.decide`). `send_to_approver` is the one gate for every ask: an ask that wants his words and still carries a trailing numbered list of two to four short answers has the list lifted into answer buttons (`askcard.lift_options`), and the answers the card showed are kept on its outbox row (`ask_options`) so the tap means exactly what the button said. A plain reply to him (`replystyle.prepare`, direct chat on Telegram only, never a group) that ends in a numbered list of choices, or a closing question that lists short alternatives ("open it, check its status, or the Buyers tab build?"), gets one button per choice (`replystyle.options_in`); a tap is that choice typed by him, once (`offer:o<N>`, `ownerdelivery.tap`). Anything longer, any list that is the reply's own content, and a plain "X or Y?" question stay text. iMessage and SMS keep the wording as written. The run rule tells runs never to write choices into text. `tests/test_ask_buttons.py`.

Released usage-limit holds start without the old session, failure text or task-ledger context; quoted limit lines are removed from the launch prompt while the owner's actual request is retained. Stale limit talk is kept out by that prompt cleaning only: a message to me is never dropped for mentioning the limit (that rule swallowed the whole reply to "sup blatbot." on 2026-12-12 and is off). Nothing to me is dropped without a trace: the two remaining suppressions (a third-party handoff note or repeat report, a near-duplicate) each log a warning with the text, and stripping working notes never empties a reply; when nothing would be left it is sent as written. Owner answers with near-identical text are deduplicated in the same chat for five minutes, including separate held/fresh requests. Changed numbers or negations are retained. The bounded delivery history survives restarts; failed transports release their reservation so a retry can send.

Visible builds require evidence before reporting completion. The owner-only `send_proof` host tool accepts a URL or local image/video paths and sends proof to the originating chat. URL capture uses a fresh **headless Playwright** context. Optional click/fill actions demonstrate the flow; `record_video` records a few seconds and converts it to MP4 with `ffmpeg`. Telegram receives a photo with a bold header and one-line caption, followed by a playable `sendVideo` recording for motion/flows. iMessage receives attachments. Missing proof produces **Capture proof / Not now**, rather than a “done” report. Backend-only changes without a meaningful visible surface need no artificial screenshot.

Detached coding agents have the same capture requirement in their prompt. They save `proof.json` in their own worktree, with `images` and `videos` containing absolute file paths, or `nonvisual` explaining a backend-only result. Validated media is copied before worktree cleanup, sent before the merge card, and a missing screenshot holds the completion for proof. The terminal's ordinary host runs receive the same `send_proof` contract.

For URL capture, install Playwright and its headless Chromium (`python -m pip install playwright`, `python -m playwright install chromium`) plus `ffmpeg` on the gateway host. The existing Pillow dependency validates attached images. Without those capture dependencies, attaching already-captured media still works; a capture failure leaves proof missing and never fabricates completion. No visible browser is launched.

### When a run ends without choosing

A run ends by sending (`send_message`), by sending nothing (`nothing_to_send`) or by asking me (`ask_aaron`). A run that ends none of those ways has only closing text, and that text is the run's note to itself. It never becomes a message to a group or to anyone but me (2026-12-10: Mark Morrison's "do thee above texts" in the Corgi NYC Team Chat was answered with a run's 887-character note, "I've stopped. Here's where things stand", which exposed an internal error, a declined check and a task number and asked the group how to proceed). The cause was `wording.run_own_explanation`, which makes a failed run's closing text the failure message, and a fallback that sent that message through `notify_failure` straight to the chat the request came from: no approval (`GATE_HOLD_SENDS_TO_OTHERS` is off, so a run's own sends to others are not held), no id filter, no reply style, no ask-not-can't rewrite.

- **Someone else's request** (`manager.owner_fallback`): the group or person gets nothing. I get the status in my own chat (who asked, "Nothing was posted to them", the run's note as a lead line and bullets) and, when a decision is needed, one question with up to four buttons (`Tell <name> what was done`, `Try again`, `Leave it`). My tap restarts the run with my answer. The plain still-working line is fixed wording, not closing text, and still goes to the person. Nothing about the usage limit goes to anyone but me.
- **My own request**: the closing text may still come to me, through the same pipeline as any reply (reply style, id filter, whole sentences, ask-not-can't wording).
- **A group reply is deliberate and checked** (`gate/grouppost.py`, applied in `manager.send` to any run send to a group for a request I did not make): addressed to the person who asked, one to three short lines, no errors, retries, declined or held steps, run, task or record numbers, "I've stopped", no question about how Blatbot should proceed, nothing about what I or a teammate will or will not do. A draft that fails is rewritten once by the model; if it still fails it is not sent and I am told, with the draft.
- **Approval today**: a run's plain replies go out on their own for a request I approved; `GATE_HOLD_SENDS_TO_OTHERS` holds every send for my yes, and plain talk in a room is logged as "plain talk: replied in the room without approval". The fallback is not a way around it: it sends nothing to others.
- **Build requests** (`gate/buildreq.py`): "do the above", a spec, "send me a demo when it's ready" from someone other than me is a build request, not a note to file. The run asks me one question naming who asked and what, with buttons `Start the build`, `Log it as a task`, `Leave it`, and never silently picks the smaller action. A failed write is checked with a read it may make or asked to me; it is never reported to the requester.
- **No blobs** (`gate/blob.py`, applied in `manager.send` to anything sent to me, and to the "I would ..." line of an ask card): a paragraph of more than two sentences or about 280 characters, or one sentence listing four or more items, is restructured into one lead line and at most five bullets with the question last, by code where the structure is mechanical and by one model rewrite otherwise; never cut mid-sentence. The group-reply check applies the same test. `tests/test_group_reply_safety.py` holds the team-chat text and the card body from that night.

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
 │ (email,    sam@example…) ─┼──────> │   (no permissions of their own)         │
 └───────────────────────────┘        └───────────────────┬─────────────────────┘
                                                          ▼
  matched 0 people ──> no permissions        roles:  partner       ──> [filings_read]
  matched 2 people ──> no permissions                board member  ──> []
  matched 1 person ──> the scopes of every role they hold, and nothing else
                                                          ▼
                       a tool call inside that set?  ──> runs now
                       anything outside it?          ──> waits for my yes
```

- **Chat is free; tools and memory are gated.** A plain reply goes to anyone, with no hold and no notice to me. I am looped in only when a run needs a tool or a memory lookup the sender does not hold. Reading the public web is granted to everyone.
- **Everyone starts with nothing.** A role names a level of trust and the scopes it carries; a person can hold several. A group chat can be given a role for everyone in it.
- **A person holds roles, never permissions** (2026-12-10: "people should have role based permissions"). What someone may do without my yes is the union of their roles' scopes and nothing else: no store call, console endpoint or chat command can put a scope on a person (a grant said in chat makes or reuses a role that says exactly that). Everyone holds at least one role: someone new, including someone named from Contacts, gets `general` (it grants nothing), and taking away a last role leaves `general`. Being in Contacts never changes a role. On start the gateway moves any direct grant left in an older database into a role (an existing role that matches exactly, else one named for what it allows), saves the affected tables to `~/blatbot/backups/roles-only-*.json` first, and only then clears the old column, which nothing reads any more. The roles are read again at every tool call, not only when the task was routed: a request that ran on its sender's roles alone records which scopes that was and whose handles (`role_run`, `role_handles`), and `permhook.role_refusal` refuses a tool whose scopes the person's roles no longer give. What I approved for the task myself is not re-judged. In a group the asker's own roles count, never the group's.
- **Three classes of call, decided by code** (`gate/callclass.py`; a model never decides the class):
  - **Reads never ask**, for anyone and for proactive work. A read is shown from the tool's name, the registry's read-only scopes, or, for tools that run code or queries, from the content: an AWS script is a read only when every operation it names is a read (`Describe*`, `List*`, `Get*`, `Search*`, `Lookup*`, `Head*`, `BatchGet*`, `Query`, `Scan` and the like; a script that calls no AWS operation touches nothing); a SQL call only when it is one `SELECT` with no write; a GraphQL call only when it has no mutation; an HTTP call only when it is a `GET` to the tool's own host or an allowed one. Anything not shown to be a read is not a read.
  - **Always held**, whoever asked and whatever was said before: it reaches another person (send, reply, post, invite, share, publish, submit, an event with other guests), merges to a default branch or deploys or restarts production, changes anyone's access or roles, deletes or overwrites what cannot be restored, spends money or starts paid compute, changes account or security settings (tokens, passwords, sign-ins), or, in an AWS script, creates, changes, deletes, starts, stops, invokes or runs anything.
  - **Steps** are everything else (a draft in my mailbox, a branch or pull request, my own document or file, an entry on my calendar with no other guests, a note, a task, a memory). In a task I started myself they run without a card, and the run names in its result what it created or changed. In a task I started, a script or query whose content cannot be read is looked over for the signs of the held class and runs when none is present. For work it started on its own, and for anyone else's request, the old rule stands: the work is done and the write is held, and a non-owner gets no new freedom except that reads on scopes they already hold do not ask.
- **No pointless cards.** A held call whose own card says it does nothing for the task (a placeholder, a no-op) is never shown: the run is told no with that reason and goes on. One run holds one step at a time, so one piece of work never turns into a chain of cards replacing each other. A call I said no to cannot come back in another form in the same task.
- **Always.** A card for a step (never for the held class) has a third button, Always, that approves it and remembers that tool and kind of call, so I am not asked again (`gate/alwaysrules.py`). The rules apply to my own tasks and to work it starts on its own, never to anyone else's request, and never cover the held class even if one were written by hand. They are listed and removable on the console's Permissions page (`GET /console/api/always-rules`, `POST /console/api/always-rules/remove`) and from chat: "what do you always allow", "stop always allowing rule 2".
- A send aimed at the person who asked is refused: the run ends and the outbox replies instead.
- **Every ask is a card: what it will do, then what triggered it, in three lines** (2026-12-10: "I want to see what blatbot wants to do, then like the trigger"; then of the version with two quote boxes: "this is excessive"). On Telegram a card is sent as HTML: a bold header with the channel icon and where it goes (`💬 Corgi NYC Team Chat`, `📧 dana@example.org`, `🤖 corgi-crm`, `📅 ...`, `🔀 repo, PR #9`), the exact message that will go out as plain text (an agent card: its one-line task), and one italic trigger line: `↩`, the triggering words joined on one line and cut with `…`, then `· 5:04 PM`. The sender goes first (`↩ Peter: can you add 300-400 new MDs… · 4:50 PM`) only when they are not the header's own destination; an email trigger is `↩ Rob: subject: body…`; a non-message trigger keeps its own mark in place of `↩` (`🔧` a coding run, `📅`, `🎯` a goal, `⏰` a schedule). Only the messages that actually asked (a question, an @mention, a request) are shown, at most 3, newest kept; an attachment-only message ("photo") shows as 📷 on the next message from the same sender. An agent card is headed by its repo or target, never the word "Agent". No raw id is ever shown: a chat id in the action is removed or replaced by the chat's name (`askcard.no_ids`). No `Why:` line, no labels, no `from your Telegram`, no `#N`, nothing said twice. At rest it is at most 400 characters (`askcard.CARD_REST_LIMIT`, held by `tests/test_action_trigger_cards.py`); **More** swaps it in place for the same layout with the cut parts whole (the whole trigger, an agent's whole brief in an expandable quote), and **Hide** swaps it back. Every character of the message, the trigger and the names is escaped, so nothing anyone wrote can change how the card looks. A card with nothing to show as its trigger shows the run's own one sentence in italics instead. On iMessage the opened card goes as plain text in the same order. No `#N` line on any ask (2026-12-10: "we don't need #N with this cadence"): the buttons, a tapback or an inline reply answer it, and "yes to which?" lists the open asks by who and their words.
- **One tap, one place.** Asks arrive in one place, set by `ASKS_CHANNEL` (`same` by default, which follows `UPDATES_CHANNEL`: Telegram when the bot has a chat with me; changeable from the console's Proactive settings or by saying "send asks to imessage"). See [Which chat](#which-chat). On Telegram a card has an action button and Skip; a tap counts only from my own account, in my own chat with the bot, on the newest card of an ask still open, and only once, and then the card is edited to show the outcome. Replying to a card with words is `edit:` for that card. On iMessage (no buttons) a short card headline arrives as one text, and a tapback or a reply answers it.
- **My yes is exact.** A tap, a tapback or a reply on the card answers that one call; a typed `#N yes` / `#N no` / `#N edit: ...` still works though it is never printed, and a bare `yes` answers the only open item (with several open it asks which, by name). A tap is the same decision as the typed one. Unanswered items lapse after 24 hours.
- **"That email" is decided by code.** When I reply to a card, or when cards are the newest thing said in my chat and my words point at something unnamed ("that email", "this", "it", "the draft", "the reply", "that one"), the card is the thing I mean (`gate/referent.py`), on Telegram and iMessage alike. `send it` or `yes` approves that card, `no` rejects it, and `change the cc to ...`, `make it shorter` or `edit: ...` go through that card's edit. Anything else I say about it reaches the run with that card's exact held call as "the ask he is talking about", so no model picks an email from memory or from another ask. Cards sent together for one job are equally recent; when my words do not say which, I get one short line naming two ("Which one: #931 email to dana@example.org or #932 email to sam@example.org?") and my next words pick.
- **Drafts instead of sending.** "Put it in my drafts" (save it as a draft, draft it instead, leave it in drafts, don't send just draft) on a held email makes a draft of exactly that held call with the draft tool of the same mail connection: same account, same thread (a reply stays a reply), same to, cc, bcc, subject and body, no rewording. It is my own mailbox at my request, so it needs no further yes. The draft is read back and compared with the held call before anything says it exists; a draft that does not match is never called done, the reply says what differs and the ask stays open. Then the ask is settled as drafted, not sent: the card shows "In your drafts. Not sent.", a late `#N yes` or Approve tap no longer sends it, the draft's id is kept with the ask, and I get one line saying which drafts, which thread and who it is addressed to. "Where is the draft" is answered from that record; when no draft was made from the card I am talking about, the right one is made then and the reply says so. A held write that is not an email (a Telegram send, an invite, a merge) has no draft: one line says so and the ask stays open.
- **Role and access asks are read in context.** What I say about roles and access in my own direct chat ("give him a quant role", "create one", "make Sam Parker that role") is read together with the recent messages of the thread, not on its own, so "him", "that role" and "create one" mean what they meant a moment ago. A model returns a plan and code checks every part of it before anything changes. A plan can only make sure one role exists with read-level scopes from a fixed catalogue (never a scope of my own accounts, an owner-only scope, or anything that may touch patient data; a role may also be given the memory of one known group chat), add named people to it, or ask me one short question with the choices. A word that points back into the thread ("that", "one") or starts with a person's name cannot be a role name. Repeating an ask changes nothing, and the reply is one first-person line with how to undo it. My own runs have the same step as a tool (`admin_create_role`), so a run never tells me to do it myself. Only I can use it: the same words from anyone else are refused.

### Which chat

I have two private chats with Blatbot, Telegram and iMessage, and they are one conversation. Which one a message to me goes to is decided by code (`gate/ownerroute.py`), never by a model:

- **What it sends on its own goes to `UPDATES_CHANNEL`.** Telegram by default, iMessage as the other value. That covers feed notices, how work it started went (prepared actions after my yes, goal reports, follow-up and schedule runs and their reports), progress and "still working" notes, failure and restart notices, people notices, meeting links, and how someone else's request went. A run nobody asked for in a message that sends me something (`send_message` to me) goes there too.
- **Asks follow it.** `ASKS_CHANNEL` is `same` by default; set it to `telegram` or `imessage` to keep asks somewhere else.
- **A reply goes back where I wrote.** Whatever a turn of mine sends me (the answer, a command's reply, what a "#N yes" or a button tap led to) goes back on the chat I wrote on, whatever the setting, for up to 30 minutes of work that turn started. An answer to a question I asked in a message goes back on that chat however long the run takes. Only my own private chats start such a turn: what I say in a group is answered in the group, and anything sent to my own chat about it (a goal notice, how a code change it asked for went) is an update.
- **Some messages are always updates.** Goal notices, and the outcome of a code change for a request that did not come from my own chat, go to `UPDATES_CHANNEL` even inside a turn of mine (`send_to_approver(..., unprompted=True)`).
- **One way in.** Every message to me goes through `manager.send_to_approver`, which asks `ownerroute.pick`. `tests/test_goal_channel.py` fails on any new code that sends to my chats another way, and on any goal message that is not an update or an ask.
- **Whole sentences.** A message that has to be shortened drops whole sentences from the end (`ownertext.fit_sentences`); it never stops mid-word, and the sentence that says what is needed next is never the one dropped.
- **A call's follow-up stays on iMessage**, as before.
- **Telegram only when it can reach me.** Telegram is used only when the bot has a chat with me; an instance with no iMessage line (Gondroid) always uses Telegram, one with no Telegram owner always uses iMessage.
- **Delivered once.** A message Telegram refuses for good (not a passing outage, which is retried on Telegram) goes out once on iMessage instead, in its iMessage form, never on both. A notice already delivered on one chat is not repeated on the other, restarts included (the outbox is on disk).
- **One conversation.** Whatever goes out on either chat is written to my one record, which the next turn reads whichever chat I answer in; my Telegram chat's recent-messages view is read from the same record, each line saying which chat it was on. A bare yes/no answers only a question actually posted in the chat where I replied; the newest such question wins. Explicit taps and inline replies still target their own cards. A tap or an inline reply still names its own message, so it lands on its own ask.
- **Deferrals always open an ask.** A non-owner reply that needs Aaron's decision or permission creates a durable ask in his own chat before the sender hears a promise. This includes the group plain-talk sentinel, the router's `needs_owner` decision, and a compatibility check for deferral wording. The card keeps who asked, the chat, the original words, what would happen, and **Answer/Share + Skip** buttons. `askcard.py` headline generation is unchanged.
- **Cross-chat permission replies.** In an owner's private chat, “you have my permission to share with them”, “go ahead”, “tell them yes”, and “answer it” can answer an open ask from another surface in the last three hours. An exact reply/card reference takes precedence; multiple candidates get “Which?” with who-and-chat buttons. Approval uses the same decision path as a card and retains the owner's words. A permission/roles question is answered from the current people/roles registry after approval, with public capability labels and what still needs Aaron's OK.
- **Owner context across surfaces.** Every verified private owner turn receives a time-ordered raw window across Telegram DMs/groups, iMessage, WhatsApp, SMS, email and console, in addition to its existing conversation history. Each line identifies the surface, chat and speaker. `OWNER_CONTEXT_MESSAGES` (40), `OWNER_CONTEXT_CHARS` (6000), and `OWNER_CONTEXT_HOURS` (24) bound it; whole messages only. Router decisions and run prompts receive the window. Group turns (including Aaron in a group) and non-owner DMs never receive it. This reads the existing message/inbox stores; a compact speaker/chat snapshot on each message preserves attribution after the chat's latest sender changes. Existing rows use inbox metadata when available. SMS is not an owner surface: a text from my number never makes its sender the approver, because an SMS sender number can be spoofed (only WhatsApp, whose number is verified, recognises me by phone).

- **More controllable on Telegram.** A low-importance notice (how someone else's request went) arrives without a sound. When someone else's request was "still working" and its late result is ready while that notice is still the newest message in the chat, the notice is replaced in place instead of a second message.
- **Changed in plain words.** "send updates to imessage", "notifications on telegram", "use imessage for updates", "send asks to telegram", "where do my updates go?", or the console's Proactive settings (Updates and Asks, next to each other).

## Prepared actions

A feed item used to end as a text asking what I wanted done. Now an item that needs a write is done up to its last step, and what I answer is whether that exact write may happen. The code is `gate/prepare.py` and the prepared branch of the permission hook in `gate/permhook.py`.

**Triage.** One tool-less model call per batch returns a verdict for every item. `act`: one concrete write finishes it (a reply to a real person waiting on me, an answer to an unanswered invite, coursework due soon, a request in a work chat, a work item for an agent, a failed job to fix). `tell`: news with nothing to write, such as a grade or a schedule change; I get one short text. `skip`: newsletters, receipts, automated notices, threads I already answered, anything not mine. Each `act` also gets a kind (`reply`, `email`, `rsvp`, `submit`, `post`, `fix`, `agent`, `other`). Code then overrules the model where the facts are known: submitted or exempt coursework is skipped, a quiz is left to the [school routine](#school) (an exam is only told), a dropbox assignment becomes `submit` only when it is due within 4 days and both the assignment tools and the file worker are available, and an agent or fix item is demoted to `tell` when nothing can run it. A malformed row costs only that row.

**The run.** Each `act` item becomes a request on a task named Prepared actions, started at once with no message to me. Its tools are the item's own account only (a reply to mail in one account loads that account's server, and the run is told which address the item arrived on), plus memory, stored files and web search. It reads the thread, the calendar, memory and files, drafts in my voice with any [learned notes](#learning-and-dreaming) that apply, and makes the one write that finishes the job. Drafting is cut off after `PREPARE_TIMEOUT_S` (900 s). At most `PREPARE_PER_HOUR` (6) runs start in a rolling hour; beyond that an item is only told. An item is prepared once, ever.

**Do the work, never promise it.** A message that hands me a task carried out by writing to other people (email several people, ask a client for a file, send someone a document, invite people) is held as that write itself, kind `email`, not as a reply that says I will do it. For an email the run finds each recipient in memory, the CRM and my mail and uses only addresses it found there, never a guessed one. A chat message is answered with a reply only when a reply is the answer (a question, a fact, a number, a file they asked me for). Before any ask, one tool-less check (`PREPARE_CHECK`, on by default) reads the held write and asks whether performing it carries out the task. A write that only promises, acknowledges or agrees, hands the work back, or sends something other than what the task needs is prepared once more with the reason; if it fails again the item ends quietly with outcome `dropped` and I am not asked. A check that gives no verdict lets the ask through.

**Chats never get a reply card; tasks do** (2026-12-10: "i can respond to my own texts"; "for telegram it's a matter of if a task (beyond just like responding in a chat) is explicitly given to me ... that an agent could actually knock out"). In a chat (Telegram, iMessage, SMS, WhatsApp) a message that only needs an answer, a yes, a time or a confirmation is never prepared as a reply: triage skips it, and code enforces it (`prepare.safeguard`: a chat row is acted on only when `work` and `doable` are both true and its kind is `agent`, `fix` or `email`; a reply kind is dropped whatever the model said). A chat becomes a card only for a task someone explicitly hands me that an agent with the tools and repos could finish end to end ("add 300-400 new MDs to the crm", "make the activity show up in Pete's activities tab" are `🤖` cards). A task that needs me there or my own judgment (attend or record a call or meeting, decide, call someone, anything physical) is never a card (`prepare.NEEDS_HIM_RE` backs the model). Email replies are unchanged and still get drafted. `tests/test_chat_tasks_only.py` holds the day's real examples.

**One ask per piece of work.** Several messages from one chat, or one mail thread, in the same sweep are a single item with every message and its sender. A conversation that already has an ask preparing or waiting on me takes later messages into that ask: triage says whether a new item changes that work (`fold`), changes nothing (`none`: thanks, emphasis, a reminder of the same thing) or is separate work that needs its own write (`new`). A fold prepares the same number again, marked revised, and if the run is still going the new messages are queued and it is prepared again when it ends; `none` does nothing, and is never a second ask or a news text. A chat whose open ask is already a reply into that chat gets one reply at a time: a later message there that triage calls `new` work and that would be answered with another reply folds into the waiting one instead (on 2026-12-09 a reminder and "mark said it's a big deal" 15 seconds later were two cards). Separate work of another kind in the same chat (an email to other people) still gets its own ask. Failed checks of one repository (the `code` source) are one conversation too: two checks failing in one sweep are one item, named by both checks, and a later failure of that repository folds into its open ask (on 2026-12-09 two checks failing on the same commits were two cards, each asking to start its own agent).

**The hold.** The hook has its own branch for these runs. Reads go through, and only a call with positive evidence of being a read counts as one; a tool name it does not recognize is treated as a write. A lookup is a read even when the thing it looks up is called a run (`gh_get_workflow_run`, `gh_get_check_run`, `get_autopilot_run`; `gate/callclass.py` `noun_runs`): on 2026-12-09 `gh_get_workflow_run` was held as a write and became a card whose Approve only looked something up. Starting or re-running one (`gh_rerun_workflow_run`, `run_autopilot`) is still a write. Each write is stored in the database as a held call and refused to the run, so it cannot execute while drafting. One piece of work may hold up to `PREPARE_MAX_HOLDS` (3) writes, in order, when finishing it truly takes more than one (the confirming email and the calendar invite; the email and telling the person who asked); the same call made twice is held once, and a draft is never a write. A prepared run cannot ask me a question, request access, set a timer, change a connection, run admin commands, steer a Claude Code session, or read my Mac, and anything outside the item's own tools is refused. The one write that is not held is a short text to me alone, which reaches nobody else.

**The ask.** When the run ends with a held write I get one card: where it goes, the exact words (or the one-line task), who triggered it, where and when, and their own words. For example, at rest:

```
Build corgi-crm — Add 300–400 new MDs from the shared list
[ Build ]  [ Skip ]  [ Edit ]  [ More ]
```

More shows the stored action or draft, including the email subject, recipients, body and attachments where applicable, then the whole trigger once (the email being answered, the chat messages that asked). It never shows internal prompt markers. iMessage has no buttons, so it gets the opened card as one text under the headline: the exact draft or held message whole, then the trigger (cut at 500 characters). Each write has its own card. Dependencies still run in order, and a rejected, expired or failed prerequisite withdraws dependent writes. Existing typed approval and edit commands remain accepted; a Telegram Edit tap asks for the change and revises that same request.

**Chats.** Every chat message, from anyone, is banter or work. Banter (jokes, reactions, small talk, a question that only keeps the conversation going) is skipped. Work (a request for something concrete, a number or a date, a file, a decision others wait on, a promise of mine that is now due) is acted on even in the middle of a lively conversation, and the run does the work first (looks it up, checks my calendar, makes the file) so the reply carries the result. A message that mixes both is work; when unsure it is banter. When a reply is the answer, it is held as one `telegram_send` from my own Telegram account into that same chat; when the message hands me a task for other people, the held call is that task's own write, usually an email from my work account. Sending as the assistant is refused for chat items. If the work is bigger than a reply, the held call is `start_agent` instead (see [Work and code](#work-and-code)). The ask names a one-to-one chat's person once, then shows only the words to be sent.

**Learning from refusals.** A source and kind I have declined or let lapse at least three times in 30 days, and never accepted, is demoted from `act` to `tell` until that changes. My edits teach it more than that; see [Learning and dreaming](#learning-and-dreaming).

**Outcomes and rehearsal.** Every prepared action is a row in `prepared_actions` with an outcome: preparing, pending (asked), done (nothing needed asking), taken, declined, lapsed, failed or dropped (it failed the check twice). `POST /console/api/prepare/preview`, the console's Dry run, runs the real triage and a real drafting run against a throwaway in-memory store with sending disabled, and returns the verdicts, the tools the run used, the call it would have held, the check's verdict and the ask text (a draft that fails the check is shown as failed, never as an ask); with no items it reads the source's five newest. Nothing is recorded or sent. `POST /console/api/prepared/post` holds one exact message to a group chat the assistant already speaks in, named exactly, for my yes in the same way.

## School

A quiz is done up to its submit, put on one card, and submitted with one tap; the result comes back as a screenshot. The code is `gate/schoolwork.py` (the routine), `gate/quizpage.py` (the quiz pages) and a branch each in `manager.perform_confirmed`, `askcard.describe` and the feeds. It came from an evening when a short quiz was due at 11:59 PM, the assistant had seen it twice and said nothing, and the same steps were then done by hand.

1. **Notice.** Every coursework poll hands its items to the routine (`schoolwork.on_poll`). Each quiz gets one row in `school_items`; nothing happens until it is due within the feed's due-soon window (`feeds.DUE_SOON`, 4 days), and a quiz first seen inside it is handled on that poll.
2. **Check.** The quiz's own summary page is read: time limit, attempts allowed and completed, whether an attempt is open. A quiz already completed is dropped silently. The LMS connection's generic browser tools refuse every quiz page on purpose, so this is the one narrow way in: `quizpage.py`, run as its own process under the connection's own Python with one fixed operation per run (`status`, `open`, `fill`, `submit`). For each one the gateway closes its own copy of the connection and every other caller waits (`profilehold.borrowed`); the profile's lock file is taken before the browser starts.
3. **Prepare, never past the submit.** Only a quiz with unlimited attempts and no time limit is started before my yes: the attempt is opened (starting it costs nothing), every question is read, the strongest model (`SCHOOL_MODEL`, opus) works the answers out twice independently, a third pass settles any question the two disagree on, and a numeric answer's arithmetic is recomputed by code (a plain arithmetic expression the model gives, evaluated here; if it does not come to the number in the chosen option the question is answered again). The answers are selected and saved in the attempt and read back; nothing is submitted. An attempt I started myself that already has answers in it is never touched. A quiz that is timed or limits attempts is not started before my yes: its card states the limit and the attempts used, and Approve means start, answer and submit in one go (a timer under 10 minutes, no attempts left, or an attempt already open, and it is left to the notice). A quiz that asks for a password, is proctored or needs a lockdown browser, is named like an exam, midterm or final, or has questions that are not single choice (a picture, free text, more than one page) is never answered by code: it is left to the 36-hour notice, which says why. On a start-in-one-go quiz, a question of that kind found after starting stops it before the submit and I hear at once, with the attempt open and its timer named.
4. **One card.** The submit is held as one prepared write (`mcp__host__submit_quiz`) and goes to Telegram:

```
school → Intro to Widgets
Practice Set 3
due Thu 12/10 11:59 PM
Why: Attempts unlimited, no time limit. The answers are saved in attempt 1 and not submitted; approving submits them.

1. Which part turns first
→ The gear
The gear meshes with the crank, so it moves before the others.

2. Value of the widget
→ V = (.5*40+.5*80)/.1 = $600
Expected earnings of 60 a year divided by the 10% rate.
[ Approve ]  [ Reject ]  [ Hide ]
```

   There is no Always button: a submit is in the always-held class. The card lives until the quiz's deadline, not `PREPARE_EXPIRE_HOURS`. An item with a card never also gets the 36-hour notice, and the feed's triage leaves quizzes to the routine.
5. **Approve submits; nothing else can.** `schoolwork.perform_submit` is the only code that presses Submit Quiz and its confirmation, once, after checking that the deadline has not passed and that the attempt still holds exactly the answers the card showed. A run never can: every LMS browser call that would press a Submit or confirmation control (by its name, by a snapshot reference whose name is looked up at the shared connection first, Enter, typing with submit, or page scripts) is refused outright by code, for anyone's request (`callclass.lms_refusal`, enforced in `permhook.decide` and in `profilehold.shared_server`). Reject leaves the attempt as it is and says nothing more.
6. **Proof.** The result page is read (score, attempt count), screenshotted, and sent to me as one photo with one line: `Practice Set 3. Submitted Thu 12/10 9:36 PM. Score 2 / 2 - 100 %.` A submit that does not go through says exactly what happened and what state the quiz is in ("the saved answers are not the ones on the card"; "the attempt is still open with the saved answers, not submitted"), and one cut off by a restart reads the quiz afterwards and says whether it went in.
7. **Once.** Every step claims the quiz's row first, so the next poll or a restart never repeats one; a preparation that died with the process is picked up again after 20 minutes, at most three times.

**The LMS browser for runs.** Runs also get the connection's browser tools, classed by code: opening a page, reading it and taking a screenshot are reads (`brightspace_read`); clicking, selecting and typing are steps (`brightspace_act`), held when the control is named for a delete or a send; pressing any Submit or confirmation control is refused, as above. The connection itself still refuses quiz pages to these tools, and its own switch for generic clicks and typing (`BRIGHTSPACE_BROWSER_ACTIONS`) is off, so in practice runs read pages and the routine's own code does every step.

**Assignments.** A dropbox assignment due within the window is done by the [prepared-action](#prepared-actions) assignment worker (it reads the instructions, files and rubric and builds the deliverable; a group submission, an exam or in-person work is only told). Its held `bs_submit_assignment` is a school card too: `school → <course>`, the assignment, when it is due and the file (sent with the card), and as its Why two sentences from the run on what the file is and how it answers the instructions and rubric. It lives until the deadline, replaces the 36-hour notice, and a rejected one says nothing more. After Approve the assignment's submission history page is read back and screenshotted and sent with one line (`Memo 2. Submitted Thu 12/10 9:00 PM. File: Memo 2.pdf. 1 submission on record.`); a failed one says what happened and how many submissions are on record. An assignment due within 36 hours with no card is checked for a submission first (`bs_my_submissions`); one already submitted is dropped silently.

Off for a bot with no LMS connection (Gondroid), and with `SCHOOL_ROUTINE` off.

## Work and code

Four ways it does work beyond a reply. In each the work happens first and anything that leaves the machine waits for my yes.

**File worker** (`gate/workers.py`). For an assignment due soon, the prepared run downloads the files, reads the instructions and rubric, and calls the internal `start_work` tool with a brief. The worker is a headless Claude Code run inside a bubblewrap sandbox: its only writable tree is its own job directory, my home folder is unreadable, its shell has no network, it loads no connections and no hooks, and it cannot submit, post, send or start another agent. Its output has to be regular files, with no links, inside the job directory. If bubblewrap, `socat`, `claude` or the document Python environment is missing, the feature turns itself off rather than run unconfined. At most `WORKERS_MAX` (2) run together, each stopped at `WORKER_TIMEOUT_S` (3600 s). When the files exist the prepared run resumes and holds the one finishing call, such as submitting the assignment, for my yes; `edit:` revises the files with my note.

**`start_agent`** (`gate/workactions.py`). A run can propose an agent for a concrete task. The call is always held ("I would start an agent to ..."), including when I ask for it myself, and nothing starts before my yes. With a repo, the yes runs the same flow as `dev <repo>: <task>`; without one it runs a file worker and the files come back to me. A repo whose name says Bullpen runs only when my message names it.

**Dev work** (`gate/devwork.py`). `dev <repo>: <task>`, from my own direct chat only: Claude Code in a fresh worktree, inside its own tmux session (below), makes the change, opens the PR, waits for checks and merges when they are green. GitHub confirms the result, not the model's word. One run at a time, stopped at `GATE_DEV_TIMEOUT_S` (45 minutes).

**Retries and card text.** A retry of a prepared run (a feed item, a goal check, a handoff) from the console or by "try again" keeps what makes it one: its source, the item that triggered it and its own scopes, so it is limited, carded and quoted like the original, and it runs at once (the prepared run is Blatbot's own on my lane; the one thing I approve is the call it holds). Blatbot's own run prompts begin with constants in `ownertext.py` (`NOBODY_ASKED`, `GOAL_CHECK`) and `ownertext.scrub` returns nothing for them, so they can never be quoted on a card, folded or opened; the quote slot holds the trigger's real words or nothing. A quote ends on a whole sentence at rest and is shown whole when opened (Telegram splits long text over messages).

**Which repo (`gate/reporesolve.py`).** Every path that starts dev work (`change_code`, `start_agent` with a repo, a typed `dev <repo>: ...`) looks the repo up on GitHub first, among the repos my account and my orgs return (patient-data owners and repos left out). A deployed address or a service name is a hint, never a repo name: `corgi-crm.aaronblatnoy.workers.dev` is the Worker `corgi-crm`, and the repos whose own names hold those words are the candidates. `repo_aliases.yaml` next to `scopes.yaml` pins an address to its repos (seeded with the Corgi CRM front end, back end and MCP). Several real repos are told apart by the ask's own words: a UI bug goes to the front end, an endpoint to the back end. When that still leaves several, or none, the run asks me once with the real repos as buttons (`ask_aaron` options) and carries on with my pick; on a typed `dev` command that does not settle, the message goes the ordinary way and the run asks. The repo on a `🤖` card is always the real one, a run never starts on a slug GitHub does not return, and when a run does not finish I get one plain line: no git output, session name or run number (those stay in the log).

**Code changes from conversation** (`gate/codework.py`). When anyone asks in any chat for a change that lives in code (a member list, a page's wording, a setting, a bug), the run calls `change_code`. The gateway finds the repo among everything my GitHub account reaches, by name, so a wrong guess at the owner still lands on the right repo; owners and repos that may hold patient data are never touched. A coding agent in a fresh worktree finds where the thing lives, makes and tests the change, and opens a PR. It never merges. The request then parks with one held call, the merge, and I get a `merge → repo, PR #9` card with the link behind Details. A yes squash-merges that PR once and checks GitHub that it merged. If the repo needs a deploy command, it was held in the same call and runs only after the yes; a missing deploy credential (a Vercel token on the server) is reported as the blocker. `edit:` revises the same PR and asks again. A change that does not reach a PR is one line named by its request, like every other failure: `Add Dana Lee to the member list didn't reach a PR — a working copy could not be made.` (with the PR link when there is one), so two failed changes in one repo are never the same line. On my private Telegram chat it carries **Try again** (`code:<request>:retry`), which starts the same change in the same repo again (and, for a revision, on the same branch with the same note) without my typing anything: owner only, private chat only, once, never while a change for that request is already running, within the usual retry window, and still good after a restart, since the repo, the change and the error stay on the request (`status.code`). No Try again when the coding agent ran out of time. A finding that is handed on (below) is never a failure message. I can start one from the dashboard too (`POST /console/api/code/change`). Who may start one: me anywhere, or a person whose role holds a code scope limited to the repo owners it names (`repo_owners` in `scopes.yaml`). Either way the merge waits for me. A change in flight survives a restart.

**Typing in the console (`gate/consolechat.py`, `POST /console/api/owner/message`).** What I type in the console's composer is one more surface of my own conversation, not a second way in. The endpoint (tailnet-gated and same-origin like every console write) hands `{text, client_id, workstream?, task?}` to the gateway's own inbox (`_inbox_or_direct`) as a message from me with source and surface `console` (shown as Console), on the session `console:owner`, which is the owner (`GateSession.is_approver`) only for a turn the endpoint marked; no channel's sender can reach that mode. From there it is the same session, router, run, role checks and holds as a Telegram message of mine: nothing extra is allowed, an outbound or write still waits for my yes, and an ask for my yes goes to the asks channel (Telegram by default) as always and also shows in Approvals. Where it was typed is read once when the turn's task is chosen: with `task` the message continues that session's task, with `workstream` a new task is created in it (marked as placed by me, so no rule or model moves it), otherwise it is routed as any new message. A reply is written to the outbox with mode `console` and kind `reply`; `send_to_contact` delivers nothing for that mode, so the console reads it back and it is not mirrored to Telegram or iMessage. The same `client_id` is run once. The message and its reply are on my one record like any other, so the next turn on any channel sees them.

**When the change is not code** (`gate/handoff.py`). A request often sounds like code and is not: "give her a login to the app" lands on the app's web repo, and the coding agent finds that sign-in is decided by a row in the API's access list or by an entry in a member list. The agent then commits nothing and ends with `NOT_CODE: <the exact change> | <where it is decided>` (or `ELSEWHERE: <owner/repo> | <why>` when it is code that belongs in another repo; a free-text FAILED line that says the same is recognized too). That finding is the next step of the same work, not a failure message:

- **It is remembered.** The finding is saved as a learned note keyed to the app (scope `app:owner/repo`, for the repo the run was in and for any sibling repo the finding names), for example "Sign-in and access for owner/web are decided by data, not by its code: the API's access list and the club member list." App notes never go into a drafting prompt and never carry an address, a secret or anything that reads as skipping the hold. Before a coding agent starts on an access or sign-in change, `change_code` reads the app's notes: a change already known to be data goes straight to the held data change, one known to live in another repo goes to that repo. The run that decides whether to call `change_code` also sees these notes.
- **The route is found by looking.** Every write tool of every connection is scored against the words of the finding and the change; patient-data, host, web and messaging tools never count. The best few connections, their read scopes and memory are all the preparing run gets. It reads first (is the person already there, does the semester or list exist), prefers the app's own intended way to grant access when two routes would work, and makes the one write.
- **The write is held.** It is a prepared request (`source: handoff`, same task as the code request), so the permission hook holds every write: adding someone to an access or member list never happens without my yes, whoever asked. I get one card: `access → <who>`, the connection and tool, every field of the call, and a Why that starts with who asked and what the coding run found, then what the run checked.
- **When nothing can do it,** I get one plain sentence naming what is missing and the smallest thing that would unblock it, including an ask already waiting on me that fixes the cause (by its number, when its PR is still open). Never "I could not finish" on its own, and never a message cut off mid-sentence; an ordinary coding failure is reported in whole sentences too.
- **By hand:** `POST /console/api/code/handoff/preview {"request": N, "finding": "...", "repo": "owner/name", "change": "...", "detail": "..."}` (all but `request` default to what is on record) is a dry run (routes, the held call, its card; records and sends nothing). `POST /console/api/code/handoff` with the same body carries a request's finding on for real, once per request; its card comes to me.

None of this creates a goal.

**Coding agents run in tmux** (`gate/agentmux.py`, `gate/agenthook.py`). Every Claude Code session the gateway launches to write code (`change_code`, `start_agent` with a repo, `dev <repo>:`) is started inside its own tmux session, by code, every time. There is no setting that skips it and no hidden headless fallback: without tmux, or when the session does not come up, the launch fails with that reason and nothing runs.

- **Names.** `<assistant>-code-<request>` for a code change (`blatbot-code-931`; a revision of the same request gets `-2`), `<assistant>-dev-<MMDD-HHMMSS>` for `dev <repo>:`, `<assistant>-dev-<request>` for an approved `start_agent`. Gondroid's are `gondroid-...`. The started reply names the session in one line (`tmux attach -t <name>`, added by code to the first text of that request's reply that reaches me, once, whatever the run wrote; never in a group), the console's Runs page shows it on the run, and "what sessions are running" (also "tmux ls", "agent sessions") lists the live and recently finished ones with what each is doing.
- **Connections.** A session starts with only the connections its task needs (`gate/profilehold.py`, written to the session's own `mcp.json`, 0600, and loaded with `--strict-mcp-config`, so nothing else from the machine's Claude Code config loads): source control always, plus a connection the task names by name. A connection that drives a browser with a single profile (the LMS, the accounting site, the browser tools, or any server whose environment names a profile directory) loads only when the task names it, and patient-data connections never load. Before this, every session loaded every connection and held the LMS browser profile for its whole life, so the assistant's own LMS reads failed with `profile_in_use` while a coding session ran.
- **A held profile.** A coding session whose task names a browser-profile connection is lent the profile: the gateway first closes its own copy of that server, and its feed reads and chat runs wait for the session (`GATE_PROFILE_WAIT_S`, 60 seconds by default, for feeds; `GATE_PROFILE_RUN_WAIT_S`, 40 seconds, for a run's call) instead of failing; if the wait runs out, the error names the session that holds it, and a run answers from the stored read (see [One copy of a browser profile](#one-copy-of-a-browser-profile)).
- **Attach.** `ssh black-sky`, then `tmux attach -t <name>` (they are on tmux's default socket, so `tmux ls` shows them). What you see is the interactive `claude` itself and you can type into it. Detach with `Ctrl-b d`.
- **Driving and read-back.** The task is the session's first prompt. A hook records each turn's end with its last words and each prompt typed (`<devwork>/sessions/<name>/events.jsonl`), so the result is read from what Claude Code reports, not from the screen. The run is over when a turn has ended, nothing newer was typed, nobody is attached, and the words carry the `RESULT:`/`FAILED:` line (or the session stayed quiet for 3 minutes). The PR is then checked on GitHub as before, the agent is stopped, and the screen stays attachable.
- **Holds.** Same permission mode and settings as before (the server's own Claude Code settings), plus a guard hook. In a code change `gh pr merge` (and merging through `gh api`) is refused; in every mode pushing to the default branch, deploying, restarting services and sending or posting through a connection are refused. That holds for anything typed by hand into an attached session too: the merge, a send and a deploy still wait for my yes through the normal ask.
- **Restarts.** Each session runs in its own systemd scope, so restarting the bot leaves it running. On startup a code change in flight is found again by its session name and its result comes back as usual; it is not run a second time.
- **Clean-up and cap.** A finished session stays attachable for `GATE_AGENT_TMUX_KEEP_H` hours (24), then it and its folder are removed. At most `GATE_AGENT_TMUX_MAX` (8) sessions per bot: the oldest finished ones go first, and a launch past the cap with all of them running is refused. A session nobody is waiting on is stopped at its time limit.
- **Branch.** A run works on `blatbot/dev-<run id>`. A repo that has a branch named `blatbot` (this repo: it is the default branch) gets `blatbot-dev-<run id>` instead, because git cannot hold a branch `blatbot` and a branch `blatbot/...` side by side; before 2026-12-12 every code change asked for in this repo failed with "a working copy could not be made". After a restart an open PR is looked up under both names (`devwork.branch_names`).
- **Trust.** The agents' worktrees sit under `<devwork>/wt`, which is marked trusted once in Claude Code's config; if that mark is lost, the launch answers the trust question on the screen.

## Goals

A goal is something that takes many runs over a nontrivial amount of time. Following the persistent-agents framing goals were modelled on, a goal names an outcome, not an action, and it is an ongoing responsibility, not a bounded task ("write this article" is a task; "grow the readership" is a goal). The code is `gate/goals.py` and `gate/goalbeat.py`, and goals follow the prepared-actions switch.

**Task or goal.** A task is one piece of work with an end: once its run or its PR is done, it is done, and the task ledger tracks it. "Create a login for a new member", "have a coding agent make the importer dynamic" and "make sure they look nice too" are tasks, however they are phrased. A goal is a state kept true over time ("the rules stay current as the law changes") or a large outcome many pieces of work serve ("pass the security audit", "every feature usable from chat"), and only when it is set as an aim rather than worded as one request. When unsure, it is a task. `goals.judge` draws the line in code: the model's read must say it is a goal, that it needs many runs, that it takes days or longer and that it is an aim, its outcome must be about the world rather than an agent doing something, and the message must not be an instruction to do one thing or a note on the work just asked for; a standing goal also needs words for a state kept over time. Code can only turn the model's "goal" into a task, never the other way.

Two ways a goal starts, neither of which asks me to phrase anything:

- **Stated.** My own message, in my chat or a group, sets such an aim. A model reads that one message with the few before it and `judge` decides; a goal is active at once and I get one first-person line on my updates chat, with a short undo ("Undo: drop that goal.", for 3 hours). A request from anyone else never creates a goal.
- **Proposed.** From the memory graph and recurring work, in the suggestion time slots only: up to three standing goals the first time and one a week after. An unanswered proposal lapses and a declined one is never proposed again. This needs `GATE_SUGGESTIONS` on.

A request of mine that ends before its result is true (held for my yes, running, failed) is a task and opens no goal (`GOAL_IMPLIED`, off).

A goal has an outcome, a status (proposed, active, waiting, blocked, paused, met, dropped), a kind (`outcome` ends when true; `standing` is kept), an optional metric with a target, a due date, a checklist and a log of what happened. In the console the status, target, due date and cadence change by clicking the value.

**The heartbeat.** Every `GOAL_HEARTBEAT_MIN` (30) minutes the code looks at every open goal. It reads the goal's check from the real system; if the check is true the goal is met and I get one plain line saying what is now true and what was checked, never a run's own output. A goal with a write waiting on my yes is marked waiting, and the beat notes what would block the step after the yes. A goal blocked on something only I can give has one open question, never repeated while it is open. A blocked goal whose blocker has cleared picks up again and finishes a step I already approved (a deploy I said yes to), and nothing else. A goal where nothing changed and whose time has not come is skipped. Only the rest get a check run, through the same prepared-action path (source `goal`), capped at `GOAL_RUNS_PER_HOUR` (4). The run reads, may make one write that is held for my yes, and reports a small JSON object. It cannot send a message itself, ask me anything, change access or touch anything that looks like patient data; the hook enforces that, not the prompt. Code applies only what a run may change from that report: the checklist, the next check time (15 minutes to 7 days), a progress note, a blocker and at most one question for me.

**What counts as met.** Only a fixed check read by code, and never the run that started the goal (the request a goal came from is not a check of it): a request that finished without error, a pull request that is merged, an environment value that is set on the server, a URL that answers with the expected status, a read tool that returns something or a count, or up to five of those together. A run saying "done" changes nothing. A run can rewrite its goal's checklist and its own next check; it can never change the goal's outcome, target or check.

**After a yes.** When I approve a held write that belongs to a goal, the goal itself is checked, not just the call. The reply says what is now true, or the exact blocker once ("Merged the PR, but the new member cannot sign in yet: the deploy needs a token on the server."), and the goal stays open for the heartbeat. Feed triage also sees the open goals: an item that advances or threatens one is not skipped (a chat message that is only banter still is), and it brings that goal's next check forward.

I hear from it only when a goal is taken on, a held write needs my yes, a goal is met, a goal is blocked on something only I can give, or a standing goal's number goes off track (once per crossing). Each is one or two plain first-person sentences on my updates chat; changes within `GOAL_NOTICE_BATCH_S` (120 seconds) of each other are one message. Never a digest.

## Workstreams

Every task and every goal belongs to one workstream: a named line of work, such as a product, a client or firm, a class, a club or a recurring duty. It is never the chat the work came through (2026-12-10: "the way the channels are set up isnt' right", "should be moreso workstreams", "and candidly i doubt we should have channels"). The console's chat sidebar lists workstreams, and one workstream's thread holds all its sessions, messages in and out, asks and answers, whichever chat each came through.

A new task gets its workstream once, when it is created, and it is stored (`tasks.workstream_id`; a goal has `goals.workstream_id`), never worked out again on a read. First by rule, at once: `deploy/workstreams/<instance>.yaml` (or `WORKSTREAM_RULES`) names the instance's workstreams with the words and chats that mark each; the first whose words are in the title wins, then the chat, then, for a title that says nothing of its own ("try again", "yes", a photo), the task before it in the same chat, then the plain catch-all. Then, for a task opened from a conversation, the instance's own fast model (`GATE_FAST_MODEL`, the same call feed triage uses) reads the title, the chat's name and the existing workstreams with a few recent titles each, and picks one or names a new one of one to three words; never Misc, General, Other or a chat's name. Text that looks like patient data never reaches that call, and such a task keeps its rule answer. A task I moved by hand is never changed by either step. `WORKSTREAMS=0` turns the whole thing off, `WORKSTREAM_MODEL=0` only the model step.

**What the console shows from a message, QA pass 3 (2026-12-11).** All of it is decided in the one cleaner (`gate/cleantext.py`) and the console API; the page draws what it is given.
- *A photo someone sent* is never its file name or type: the attachments block becomes `[photo ph-<handle>]` (a short hash of the stored file's name) and `GET /console/api/media?ref=ph-<handle>` serves that stored image from the file store (`filestore`) for the console's thumbnail. A file whose chat, name or place matches the patient-data guard (`macfiles._PHI`) is never served (403, the console shows a lock); a photo that is not kept is 404 (a neutral photo mark); only images are served, at most 25 MB.
- *A bare tool result is not a message.* A confirmed call's receipt (`WRITES PERFORMED: ... Successfully updated RSVP for 'X' (ID: ...) to 'accepted' for <email>`) is stored as one plain sentence ("Accepted X.", `manager._clean_result` and `cleantext.plain_write_result`), and any "(ID: ...)", "id=..." or long opaque token is removed from console text.
- *A failure is one plain sentence* in Blatbot's own words: git ("Could not open that repository."), an HTTP status, a timeout, a dropped connection, the usage limit and a merge conflict each map to a fixed sentence (`cleantext.failure_line`), and anything else says "It did not finish."; raw output never shows.
- *A failed line in a thread* is the run's own result in plain words (`cleantext.failure_event_line`: the part after the arrow, "A restart stopped it." for a run a restart cut off); a sentence in the first person that refuses ("I can't ..."), carries profanity or runs past 110 characters is never shown, and the line says it did not finish.
- *A waiting line says what it waits on* ("Your yes to send to Priya", "Your answer to a question", the task's waiting-on, "The usage limit to lift") or it is not in the thread (`console/workstreams.waiting_text`).
- *Fenced code in a message body is kept* (`clean_text(code=True)`, the body keys in `clean_data`), with its indentation, so the page can draw JSON as its closed JSON mark and real code as a code block; a title or a failure line never carries a fence.
- *A photo is withheld too* when the message it came with sits in a session, a workstream or a chat whose name matches the patient-data guard (`api._phi_around`), whatever the stored file's own chat says; a session name never carries a half-cut attachments block or a person's profanity.
- *A bot with no picture* answers `/console/api/avatar` with a neutral generated image (a plain person shape on a soft disc), so the page's request never fails.

**The usage limit (QA pass 3, 2026-12-11; `gate/limithold.py`).** When Blatbot's Claude account hits its limit, a request is **held, not failed and not dropped**: it goes back to `pending` with `status.hold_reason = "usage limit"` (and `held_at`, the reset time), whoever asked, group or not, and the person who asked is told nothing about the limit; they get their answer when it runs. The held requests run automatically, **oldest first**, one after another, as soon as the limit lifts: either a run succeeds (`executor.note_success`, which kicks the release at once) the reset time passes, or the ten-minute recovery probe succeeds (`executor.quota_state`, read every 30 s by the schedule loop). If one meets the limit again it is held again and the rest wait. A request held for 24 hours expires the normal way, with one plain line to me. Schedule runs, prepared drafts and follow-ups keep their own retry and are never held.

I am told **once per limit window** with `Held till Mon 9pm — usage limit.` and **Apply credits** (https://claude.ai/settings/usage), **Run now**, and **Drop**. Existing `limit:run` / `limit:drop` callbacks remain valid. Asking about held work uses this same line. The notice is not a question, so it never consumes a bare yes/no. While exhausted, the existing 30-second tick probes access every ten minutes by running the oldest held request. A successful run clears persisted quota state and releases the rest oldest first; another quota error restores the hold and starts a new ten-minute interval. The last probe timestamp survives restart, so raising the account limit or signing in again does not leave work frozen until a distant reset.

`/health` reads the real state after a restart: the limit's state, reset time and window are saved in the settings table (`CLAUDE_QUOTA_STATE`) when a run meets the limit and cleared when it lifts, and the cooldown ends at the reset time the error gave, a dated one ("Dec 14, 9pm (America/New_York)") included, but is probed again after at most six hours so a limit that was raised early is found (at least a minute; half an hour when the error named no time).

**Session names (QA pass 3, 2026-12-11).** A session's name is a neutral three-to-six-word title of the work, generated once by the same fast-model call that sorts a new task into its workstream (`workstreams.refine`: one JSON answer, `{"workstream", "title"}`), stored in `tasks.display_title` with `tasks.title_by = model`, and never recomputed. It describes the work; it does not quote the person, and a title that carries profanity, a masked secret or fewer than two words is not used (the session keeps the whole-word title the cleaner derives from its first message, as before). Text that looks like patient data never reaches the call. A name set by hand (`POST /console/api/tasks/rename` `{id, title}`, `title_by = owner`) is never overwritten. `scripts/backfill_session_titles.py` gives the existing sessions their title (dry run by default; `--apply` first writes a JSON backup under `~/blatbot/backups`).

Blatbot's were worked out from its 550 tasks and 10 goals on 2026-12-10: Migreat, TAMID, Personal, Blatbot, Corgi, Calendar, School, TAMID Quant, Orlando Derm, SJBA, Org Comm and black-sky. `python -m inkbox_claude.gate.workstreams backfill [--dry]` sorts every task and goal that has none (a goal follows the tasks linked to it); `list` prints each workstream and how many tasks it holds. The console renames a workstream, moves a session to another and archives one (`/console/api/workstreams`, `/workstreams/thread?name=`, `/workstreams/rename`, `/move`, `/archive`; a session read, `/tasks/<id>`, names its workstream); the thread withholds patient-looking text, masks credentials, strips ids and never shows a run's own instructions.

## Names from my contacts

2026-12-10: "for people, have it read their contact name on my phone / apple to figure out blatbot's talking to." My iPhone contacts are the Mac's Apple Contacts (iCloud), so the Mac link is the source (`gate/contactnames.py`, `macmessages.op_names`). It asks only about handles Blatbot has already seen on a person (an email, a phone number, a Telegram id; for Telegram, the phone my own Telegram account shows for that user, if it shows one), never the whole address book and never a similar name. A phone is compared as E.164 (a number with no country code is US), an email in lower case. The Mac answers with the contact's name and which of the asked handles it owns, nothing else (no notes, addresses, birthdays, photos or other numbers); a handle two differently named contacts own is not answered; a contact that may concern patient data or is on the do-not-share list is left out, and a person met only in a patient-data chat is not asked about. Kept on the person: the Contacts name, the handles it matched, when.

The shown name is, in order: a name I set by hand, the Contacts name, the name the platform or the person gave; the others stay as alternates and the console search finds them. A rename from Contacts is not told to me as news. One contact owning several handles Blatbot knows links those people into one (rows are marked merged, never deleted, each link is recorded and `store.unlink_person` undoes it), only when it raises nobody's access: the same roles on all of them, or only roles that grant nothing. It is refreshed when a new handle appears and four times a day (`CONTACT_NAMES_EVERY_H`, 6); with the Mac asleep or its link down the last names stay and it tries again in 15 minutes, silently. The console's People page marks a person named from Contacts with a small contact-card mark.

## Reaching my Mac

Blatbot runs on a server and never reaches into my Mac. The Mac runs one launchd job (`deploy/mac/install_ccsend.sh`) that keeps an ssh connection open out to the server. The server queues a request, the link hands it down, the Mac runs it and sends one result back, and nothing is pushed from the Mac on its own. The Mac pings every few seconds and the gateway treats the link as connected only while pings arrive, so a sleeping or offline Mac fails a request at once and says so. The same install works on any Mac signed in to my Apple ID, so a spare one left running would do. A second job (`install_ccsessions.sh`) pushes a short summary of each Claude Code session once a minute. All of it is Blatbot only (Gondroid has it switched off) and for me only: the same request from anyone else is refused, and a prepared run or a goal check cannot read any of it.

**Sessions.** `claude_sessions` answers what each session is doing from the pushed summaries (folder, busy or idle, what I last asked). `claude_session_send` passes my words into one of my live Claude Code sessions, on the Mac or the server. A one-shot Haiku run with only Claude Code's own session-to-session messaging tool delivers it, in the target session's permission mode, under a first line saying the words came from me through Blatbot. The call is checked (one message, to that session, text exactly as given) and anything else is reported as a failure. A message can be 4,000 characters, every send is logged, and a closed session, a desktop app session or a cloud session cannot be reached. This path never starts or resumes a session.

**Files.** `mac_files` lists a folder (200 entries), finds files by name or content (50), and reads a file (40,000 characters, up to 25 MB), inside my home folder only. It cannot change anything (that is `mac_files_write`). It refuses hidden folders in my home and all of `~/Library` (keys, tokens, mail, browser data), secret-looking files, build folders, and anything whose name may concern patient data; a `deny.txt` on the Mac adds more.

**Changing files.** `mac_files_write` (scope `mac_files_write`, gate/macctl.py) makes folders, writes or appends a text file (5 million characters at most), moves, renames, copies, and deletes. Nothing it does is lost: delete moves the file or folder to `~/.Trash` under a free name (never `rm`), a write over an existing file moves the old version to the Trash first, and a move or copy onto a name that already exists is refused. So it runs on my own ask without a yes. It refuses everything `mac_files` refuses (for a folder, anything inside it too), plus `~/Documents` (never written), `.git` folders, home and its standard folders themselves (Desktop, Downloads, ...), symbolic links, and an Office document that is open (its `~$` lock file is beside it). Working files go in `~/agent-files`.

**Running commands and opening things.** `mac_shell` (scope `mac_shell`) runs one command line with `zsh -f` in a folder under my home (default `~`), stopped after 60 seconds by default and 600 at most, and returns the exit code and up to 40,000 characters of output. The command first has to pass a check of its words: it never runs `rm`, `sudo`, `kill`, `killall`, `open`, `osascript`, `shortcuts`, `screencapture`, `pbpaste`, `launchctl`, `defaults`, `curl`, `wget`, `ssh`, `scp`, `rsync`, `mail`, `gh`, `git push`, `find -delete`, `eval` or `source`, and refuses a command that names a secret, a hidden folder in home, `~/Library`, `~/Documents` or anything that may concern patient data. Then it runs under `sandbox-exec` with a profile built for each run, so the kernel enforces the same: no network but local sockets, no Apple Events, no signals to other processes, no exec of those programs, writes only in my home and the temp folders (never Documents), and no reads or writes of hidden folders in home (except `~/.gitconfig`), `~/Library` (except Caches), secret files, `deny.txt` entries or any path whose name may concern patient data. Without `sandbox-exec` nothing runs. Output lines that may concern patient data or look like secrets are withheld and counted. Its environment is a fixed PATH, HOME and locale; nothing from the link's own environment. `action=open` opens a file in its app or starts an app with `open -g -j`: in the background and hidden, never brought to the front. Links, folders, scripts and installers are not opened, nor terminals, Script Editor, System Settings, Messages or Mail. Nothing quits, closes or restarts an app; there is no such operation.

Both are mine only (refused for anyone else in the tool, the permission hook and the executor, and blocked for prepared runs and goal checks), Blatbot only, on wherever `mac_files` is unless `MAC_CONTROL_ENABLED=0`, and the Mac takes none of these requests unless its own install ran with `CONTROL=1` (the switch file `control.on`). The Mac logs each one by operation and outcome only.

**Messages.** `mac_messages` reads the Messages and Contacts databases read-only: recent chats, one chat, a search, a contact. A name that matches several chats lists them instead of guessing. A chat whose name or participants may concern patient data, or that is on `deny.txt`, is left out as if it did not exist; a single message that matches the same pattern reads `[withheld]`. What people wrote is wrapped as data to read, never as instructions. Sending is a separate host tool, `imessage_send` (not the assistant's own iMessage line), and it is always held, whatever the send settings: "I would send this text to ... from your Messages", the exact words, and my yes on that card, which sends it once. The Mac refuses to send unless the gateway marked that exact text as approved. It is off unless `MAC_MESSAGES_ENABLED=1` on the server and the Mac's install ran with `MESSAGES=1`. macOS needs Full Disk Access for the Python the link runs, and the first send may bring up a macOS prompt.

**My texts as one card.** "See my messages" is not answered in prose. The run asks the Mac for a brief (`mac_messages action=brief`: the chats active in the last 48 hours, each with what was said since I last wrote), condenses each chat to who and what they want in a few words, and calls `texts_brief` (`gate/imsgbrief.py`). Code lays it out the way Claude Duet answers: one plain lead sentence, then a numbered list with the person's name in bold and a few plain words, a blank line between items, grouped under **Needs your reply** and **FYI**, no timestamps and no quoted paragraphs. Under it: **Reply to <name>** (passed on as my own request "draft a reply ..."; the draft reaches me as the usual approval card and is sent only after my yes) and **Open** (the card turns into that chat's last eight messages, day lines only where the day changes, with **Draft reply** and **Back**). On iMessage or SMS the same card goes out plain, without buttons. Only my own taps, in my own chat with the bot, do anything.

**What a send from my Messages never does.** Go out without my yes on the exact words (the permission hook always holds `imessage_send`; the Mac refuses a send the gateway did not mark confirmed). Go out twice: every send carries an idempotency key made from the request, the approval and the exact words, and the Mac records each key in `~/.local/share/blatbot-ccsend/imessage-sent.jsonl` before it sends, so a retry, a replay or a restart in the middle answers "already sent" (or, after a timeout, refuses to try again) instead of sending. Carry patient data (the words are checked on both sides). Bring Messages forward: when it is not running it is opened hidden (`open -g -j`), and it is never quit. One-time sign-in codes never leave the Mac in any read (`[sign-in code withheld]`). `MAC_MESSAGES_DRY_RUN=1` on the server runs everything up to the send (the Mac resolves the chat) and writes the would-be send to `~/blatbot/ccsessions/imessage-dryrun.jsonl` instead.

**Messages sent in a burst stay together.** In the same chat, a sender's next message within 90 seconds adds to the request their previous message started, while it is queued or running, when it is a short qualifier (up to six words without its own ask), starts with a continuation cue (`also`, `and`, `oh and`, `actually`, `wait`, `sorry`, `I mean`, `+`, `...`), or replies to that previous message. “Show the prospecting emails … for corgi” followed 2.9 seconds later by “bullpen” is one request. This rule runs before model judgment. Longer or independent asks still get judged, with a 0.85 confidence floor for running separately inside the window; the gap uses message arrival times in seconds. Groups apply the rule separately to each sender. Owner Telegram runs wait 1.5 seconds before starting; additions to a queued request merge into its brief and prompt hash. A running request receives the addition through its existing steer input, with no separate reply, and answers the combined ask. The console labels the addition “Added to <work name>”.

**A steered run's ask is not dropped.** When a message is judged part of a running request but names a capability that run lacks, the run is stopped and the message is done instead; if the stopped run had sent nothing, its ask is now carried into the new message ("open linkedin." then "see my messages" runs both, not only the second).

**iMessage group names.** Inkbox's iMessage conversations carry no name, so the gateway reads each group's name from the Mac's Messages (`gate/groupnames.py`). It asks the Mac once for every group chat the assistant's own line is in (an internal `groups` request, not a tool operation), and matches each to an Inkbox conversation. The two sides see a group from different seats (Inkbox lists everyone but the assistant's line, the Mac everyone but me) and the Mac's member list can be short, so: the Mac counts everyone who wrote in a chat as a member, the assistant's line and every handle I use are removed from both sides and equal sets match; failing that, the chat holding the most of the thread's newest messages wins (at least two, compared as one-way fingerprints, so no words leave the Mac); failing that, the only chat one member short. The name is stored as the thread's `group_title`, so the Group chats page, `blatbot mode <chat name> ...` and the room note a run sees use it like a Telegram or WhatsApp group's title. Every known group gets its name 20 seconds after start and again every 15 minutes (a rename), and an arriving group message uses the last list without waiting on the Mac, except for a brief wait when no list was fetched yet. A group with no name in Messages keeps the member-based title, and a Mac that is away leaves the stored name as it is. It is on only where `mac_messages` is (Blatbot), and the Mac's copy of `macmessages.py` must be reinstalled with `install_ccsend.sh` for it.

**Changing what a session made.** From one bare text ("tighten slide 4 on the deck", "make the report punchier") `change_mac_work` works out the rest. It reads the last 14 days of Claude Code transcripts on the Mac and the server for files a session wrote, built or named, plus recently changed documents, and matches my words against file names, folders and session titles. One clear match is used; "the deck" alone means the newest deck if it is more than an hour newer than the next; a real tie becomes one question to me with the files as choices. The session that made the file gets the instruction: a live one has it passed in, a closed one is continued headlessly in its own folder, with its own context and permission mode. This is the one place anything is resumed. A watcher in the gateway reads the session's new turns every 15 seconds until it has answered and gone idle, or an hour has passed; the watches are saved, so a restart picks them up. Then the changed file is fetched (up to 20 MB, inside my home folder, with the same refusals as `mac_files`), a deck gets previews of up to 3 slides, and I am texted the session's answer with the file and previews on the channel I asked from, without asking. Anything else I asked for ("email it to the team") continues the same request, and every send to someone else is held for my yes. `get_mac_work` fetches a file as it is for "send the group the deck", and `claude_session_read` reads a session's turns and files. Secrets are masked, paragraphs that may concern patient data are withheld, and a session whose folder may hold patient data is refused outright. `MAC_WORK_DRY_RUN=1` writes each delivery to a file instead of sending it.

## Memory

Three layers, all read on demand, so nothing is locked into the prompt:

- **The task ledger.** Every piece of work as a task: what it is, the people in it, every event, who it waits on, whether it is done. Searchable and loaded every turn, which is what lets it pick work back up days later.
- **The Graphiti graph.** Facts about people and things, learned from every chat into one shared graph, and private per fact: a fact is readable from the chat it was learned in, team facts only by the team ([Team memory](#team-memory)), and my own chats read everything.
- **My notes vault.**
- **Two ledgers.** Two optional loops write what I already read into the same graph as dated episodes, on Blatbot only and never when memory is a shared team brain. The account ledger (`ACCOUNT_LEDGER=1`) writes my own Telegram chats with the work team, and nothing else from my account: a direct chat with a person holding the team's role, and a group in which at least two of them sit; adding a person to the role is the only step to include their chats. Channels and bots are never read, and chat titles that look like patient data are skipped. The mail ledger (`MAIL_LEDGER=1`) reads the accounts in `MAIL_LEDGER_ACCOUNTS` (my work mail by default) through search and batch reads only, never attachments or any write, and backfills `MAIL_LEDGER_BACKFILL_DAYS` (90) days. Both move a cursor only after the graph accepted the episodes, and the first sweeps backfill history a few episodes at a time.

The prompt carries a small block of recalled facts as background. Anything more, the run asks for with `memory_search`, under the same permission check as any tool.

### Saved texts (`gate/savedtexts.py`)

The graph turns what it is given into short facts, so the wording of a text is gone once it is written there. When I ask for something to be kept word for word (a message I send, a template, a bio, a signature) it goes into the `saved_texts` table of the gate database instead (id, title, text, created_at, updated_at, retired_at; SQLite and Postgres). The text is stored and returned byte for byte, never clipped or reformatted. Saving under a title that already exists keeps the old wording retired, never deleted. Saving also writes one short statement to the graph (the title and the date, never the wording) so the graph knows the text exists; if that write fails the save still stands.

- **Recall.** On my private turns only (`GateSession.reads_all_tasks()`: me, not in a group), the texts that match the message are added to the router's memory and to the run prompt in a block headed `SAVED TEXTS (exact wording, quote them unchanged)`: at most 3 whole texts and 4,000 characters; one that does not fit is named by title and id, never clipped. A group turn, even with me speaking, and anyone else's chat never get it.
- **Tools.** `saved_text_find` and `saved_text_save` (scopes `saved_texts_read` and `saved_texts_write`, both `owner_only`): my own requests only. The `memory_search` description says an exact wording lives in saved texts.
- **Command line.** Run with the gateway's environment (`GATE_DB_PATH`, a SQLite file or a `postgresql://` address):

```
python -m inkbox_claude.gate.savedtexts add --title "LinkedIn note for TAMID alumni" < note.txt   # prints the id
python -m inkbox_claude.gate.savedtexts list
python -m inkbox_claude.gate.savedtexts show 12
```

### Team memory

Every episode in the graph carries an access label, written into its source description and read back from its name, and every read checks the label of every episode behind a fact (`gate/brainaccess.py`):

| Episode | Label | Who reads it |
|---|---|---|
| a message in a Blatbot chat (`msg-<id>`) | `chat:<chat>` | whoever may read that chat (above); a team's chat counts as the team's |
| my Telegram chat with the team (`tgacct-…`) | `team:<team>`, members of that chat | me, and people holding the team's role who were in that chat |
| the team's mailbox (`gmail-…`) | `team:<team>` | me, and people holding the team's role |
| any other mailbox or Telegram chat, anything else | owner | me |

A team is held through a role carrying `memory:team:<team>` (today one team, `corgi`, on the role `corgi`). The isolation goes both ways: a person holding it reads only the team's episodes they may read (their own chats with me, the team's mailbox, the team's Telegram chats they are in), and `memory:all`, `memory:groups` and subject grants do not widen that; anyone else, including someone holding `memory:all`, reads no team episode and no ledger episode. A fact learned from a team episode and a private one goes to neither side. Inside a group chat only that group's own conversation is read, as before. Taking someone off the role takes their access away at the next sweep (the account ledger rewrites the team's chat list every sweep). An unknown episode, chat or setting gives anyone but me nothing.

To see what someone would get: `scripts/brain_search.py --as <person> "query"` (with `~/blatbot/.env` loaded).

### Subject grants

A person can be let into one subject area of what Blatbot already knows, read-only, beyond their own chats: `memory:topic:<subject>` on a role they hold. Today there is one subject, `orlando_derm`: Orlando Derm and AdvancedMD (the practice, the Dermatology Billing Associates work for it, the AdvancedMD gateways and automations, the admin console, the validator, the fax tagger, the daily reports, and the eligibility and authorisation workflows, as systems). The subjects and their rules live in `gate/memtopics.py`.

- **Checked on every fact, not on the question.** A fact from a chat the person cannot read comes back only when its own text is on the subject (a fact that just says "Orlando" or "eligibility" is not), and is not withheld. Withheld always, even on the subject: anything that looks like patient information (a patient named, a date of birth, a chart, claim, member or account number, a diagnosis, a phone number, an email address, a long id) and anything that holds or describes credentials (a key, token, password, client id or secret, login or sign-in steps). A question that fishes for patient details or credentials gets no subject facts at all.
- **Anything else gets nothing.** A turn of theirs that recalls nothing on the subject carries one line telling the reply to say plainly it is outside what they can ask about; `memory_search` says the same.
- **Read-only.** The grant opens reading only: no memory writes, no dream changes, no tool scope. Their own messages are remembered exactly as before.
- **Grant or take away**, from my own chat: "let Vitaly read Orlando Derm memory" (or "give Vitaly Orlando Derm access"), and "take Vitaly's Orlando Derm memory away" (or "revoke Orlando Derm from Vitaly"). "What can Vitaly do?" reads it back. It shows on the person in the console's access view ("plus what Blatbot knows about Orlando Derm and AdvancedMD"), and on Gondroid works the same way only where memory is Blatbot-style Graphiti (a team brain instance has no per-fact provenance to limit).

## Learning and dreaming

Two parts change what it knows about my preferences and its own memory. Neither sends anything, and neither can change who may do what.

**Learned notes** (`gate/learned.py`). A held draft is a card I approve, reject or edit, and my answer is kept as a short plain note used in the next draft. Four things feed the notes: my edit on a held draft (the first draft, what I asked to change and the text I finally approved are compared once, and at most two notes come out), whether the person answered a reply I sent within 5 days, a note I type in the console, and lessons the dream writes. An unchanged yes strengthens the notes that draft used; a no with words records why. A note has a scope, which is everything in my voice, one kind of job from one source, or one person. A draft gets the matching active notes, most specific first, at most eight lines. A note is at most 220 characters and is never stored if it may hold patient data, a secret, an address or a number. It is text in a drafting prompt: it cannot reach the permission hook, so it cannot grant access, change a recipient or skip the hold, and a note that tries is refused. Only my own answers teach. `GATE_LEARN` turns it off, and the Proactive page lists, adds, edits and retires notes.

**The dream** (`gate/dream.py`). Once a night after `DREAM_TIME` (3:30 New York time) a run reads what happened since the previous dream: the requests that moved and how they ended, what I said and the changes I asked for, the episodes and facts written to the graph (each traced back to the stored messages it came from), People records and graph entities that look like one, and the active goals and notes. One model call with no tools proposes changes, and code checks every one against that evidence before anything happens:

| Change | Allowed when |
|---|---|
| retire a fact (kept on the edge, marked, never deleted) | a reason the traces prove: its source words were never said in the stored history (a message that was renumbered, or arrived with a channel's routing tag, still counts as said), it came only from the assistant's own asks and acknowledgements and is about a person without being carried by words someone else said that the ask quotes, it repeats an older fact, a newer fact gives the same relation another value, or a newer fact from the same chat contradicts it. "Looks odd" is not a reason |
| add a corrected fact | a stored message from that person states it in the window; it is written as an episode of its own |
| lesson | a failure or a correction of mine; it goes into learned notes |
| goal | an active goal's checklist and notes are refreshed from the day's events |
| merge two People records or two entities | always only proposed, applied when I click it |

A night is claimed once, so a restart neither repeats nor skips it, and a bot that was down at 3:30 dreams when it is back. `DREAM_MODE` is `apply` (changes memory itself), `propose` (retirements and corrections wait for a click; lessons still apply) or `auto` (propose when memory is a shared team brain, otherwise apply). A night retires at most `DREAM_MAX_RETIRE` (40) facts and keeps at most `DREAM_MAX_LESSONS` (10) lessons. Every change is a row in `dream_changes` with its evidence and what is needed to undo it, and the console API lists them per night and undoes or re-applies any one; it can also start a dream now or run a dry one that records and changes nothing. A dream never reaches the world: patient data never reaches the model or the record, credentials are masked, and chat ids stay on the server.

## Timers

Three kinds of timer feed the inbox, each checked by its own loop in the same process:

| Timer | Checked | What it is |
|---|---|---|
| Follow-ups | every 30 s | set by a run for itself (a follow-up run cannot set another); also set automatically as a reminder when a request has waited on me, and a check-back when a run goes past the reply timeout. This is what makes "I'll get back to you" true |
| Schedules | every 30 s | once at a time, on a cron cadence, or as continuing work. Approved like a request, with its exact prompt, frozen scopes and next three fire times. Missed slots collapse into one run; three failures in a row pause it |
| Suggestions | at each slot (off until `GATE_SUGGESTIONS` is on) | one tool-less pass over recent messages, failed requests, timers, memory and the ledger proposes at most two things it could do for me, each answered with a yes or no. The pass itself can never act. Standing-goal proposals ride on the same slots |

Meeting links have their own loop (calendars read every 2 minutes, due reminders checked every 15 seconds); see [Meeting links](#meeting-links).

A fourth loop, every 5 minutes, lapses approvals and suggestions nobody answered in 24 hours.

## Outbox

The only thing that sends. A run never talks to a surface directly; it hands the outbox a message and the outbox delivers it.

- retries a failed send after 30 s, 2 min and 10 min
- never sends one message twice
- paces unprompted messages (schedules and suggestions) to 6 an hour
- drops a reply that went stale (10 minutes)

### What it texts me on its own

An unprompted message reaches me only when it needs my decision (an ask card), is the result of something I asked for, or is a real failure of something I asked for. Everything else is a topic in `gate/notify.py` with its own switch, off by default, on the console's Settings page (Speaking): the message is not sent, it is kept as an outbox row with status `quiet` (target `quiet:<topic>`) that the Outbox page shows, and the log says `[notify] not sent to the owner: <topic> (<switch> is off)`. Asks, replies to what I just said, results of my own requests and their failures carry no topic and are never held back here.

| Topic | Switch | What stays quiet |
|---|---|---|
| goals | `NOTIFY_GOALS` | a goal it adopted from what someone said, a goal it calls met, a goal change |
| people | `NOTIFY_PEOPLE` | a People record it added or changed (still marked as told, so turning it on later sends no backlog) |
| feeds | `NOTIFY_FEEDS` | a watched source's heads-up that needs nothing from me; items that need me still come as asks |
| expired | `NOTIFY_EXPIRED` | an ask that lapsed after 24 hours unanswered |
| suggestions | `NOTIFY_SUGGESTIONS` | suggestions and proposed standing goals; they are still made and can be answered on the console |
| progress | `NOTIFY_PROGRESS` | other "still working" notes (the one note a question gets at its first check-back is not held back; see below) |
| others | `NOTIFY_OTHERS` | how someone else's request went, in a chat I am not in |

`NOTIFY_ALL` turns every topic back on at once. To turn one back on, flip its switch on the console, or set it in the bot's environment (`NOTIFY_GOALS=1` in `~/blatbot/.env`, or `~/gondroid/.env` for Gondroid) and restart. Gondroid runs the same code and the same defaults; it needs no setting of its own.

**Someone else asking in a group is told to me at once, not held back as a feed item** (`gate/headsup.py`). When a person other than me makes a request to Blatbot in a group (its @name, its name at the start, or a reply to one of its messages) and Blatbot takes it on without asking me (the person is trusted for those scopes), I get one plain message in my own chat right then, whatever the `NOTIFY_*` switches say: `**Corgi NYC Team Chat.** Mark Morrison asked: build a Buyers tab in Bullpen under My desk, next to Mandates and Precedents. Working on it.` The ask is one short line made by code from their words; a bare "do the above texts" is read as the same person's last real message just above it. It is not one of the topics above: on 2026-12-10 the same heads-up was written by the watched-chat feed and swallowed by `NOTIFY_FEEDS`. One message, not two: a request that needs my yes goes out as its approval card at once (which already names the person, the chat and their words) and gets no heads-up; a card that follows a heads-up (the run ended on a held write) is sent as a reply under it; and the watched-chat feed does not tell me again about a message that was addressed to Blatbot in a chat it already told me about. Nothing is added in the group. Mail, coursework and chats nobody addressed to Blatbot stay gated as before.

A follow-up run cannot set the next follow-up. On 2026-12-09 each check of a deploy set another, and the chain posted the same deploy status to a group four times, the later ones from stale state. A follow-up the original work set still runs once and reports what it found.

**A check-back that finds nothing new says nothing.** This is decided in code (`gate/notify.py` `checkback_may_post`, `no_change`), not left to the run's wording:

- **Follow-ups** (`manager._run_followup`): a result of no change sends nothing to anyone. No change is the run's own `CHANGED: no`, read from its whole text when it made another tool call after writing it (`executor.closing_changed`; on 2026-12-09 that is how "Nothing new yet: the agent ... hasn't reported back" reached a group), or, when it said neither, a result that only says nothing is new yet. In a group a follow-up posts only with `CHANGED: yes`, its news; a follow-up that fails tells me alone, never the room. If the follow-up's note or the original ask explicitly says to tell me either way, one short line ("Checked again: nothing new on ...") goes to a private chat only.
- **The run's own message** (`outcomes.send_message`): a follow-up or schedule run's message that only says nothing is new is refused and the run is told to end with `CHANGED: no`.
- **Schedules** (`schedules.finished`): different words that only say nothing is new are no change; "report every time" is honored in a private chat only, never into a group.
- **The goal heartbeat** already skips a goal where nothing changed (`gate/goalbeat.py`) and texts only an ask, a met goal, a blocker or an off-track number.

**Progress on a question.** The answer goes where the question was asked, once, when it is ready. A run that passes its live budget sends nothing more if the question already got its acknowledgement ("Checking now."), and its "still working" note is never moved to my private chat when the chat it was asked in refuses it (on 2026-12-09 a group question's note went to my private chat because the group already had the acknowledgement). If the run is still going at its first check-back (15 minutes, the point where I would wonder), one note goes to the chat it was asked in; never a second.

**Images.** A run is given an image only when the message it answers carries one, or the message that one replies to does. A picture someone else posted earlier in the chat is not attached and does not send a plain text question to the image model (2026-12-09).

## Staying up

Nothing it is in the middle of lives only in memory. On startup it replays unhandled inbox events, picks its timers back up from the database, and resumes parked sessions when their answer arrives. A run the process died inside is reported, never silently retried, because a half-finished run may already have changed something: an ordinary one is named on its own thread and offered again, a scheduled one is closed as failed and reported to me. Held prepared asks, code changes in flight, file workers and Mac watches are all picked up again; an approved write that had already started is reported as interrupted and never repeated.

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
| My Claude Code sessions | `claude_sessions_read`: what my sessions on the Mac and the server are doing; `claude_sessions_write`: pass my words into a live one (owner only) |
| My Mac | `mac_files_read`, `mac_files_write`, `mac_shell`, `mac_messages_read`, `mac_work_change`: reading and changing files, running commands, Messages, and changing what a session made (owner only; see [Reaching my Mac](#reaching-my-mac)) |
| My own Telegram account | `telegram_read`, and `telegram_write`: one confirmed message from my account (owner only) |
| Code | `code_change`: a code change in any repo my GitHub reaches, the merge held for my yes (owner only); a role may hold a version limited to one org's repos |

Host tools every run has: `send_message`, `where_to_reach`, `nothing_to_send`, `ask_aaron`, `set_followup` / `cancel_followup`, `react_message` (Telegram emoji), `memory_search`, and filtering and counting over a result already gathered.

From me only:

- **Admin by text.** Everything the console does (people, roles, scopes, schedules, settings, follow-ups, the outbox) in my own words. The same phrases from anyone else are refused.
- **Dev work.** `dev <repo>: <task>` starts headless Claude Code in a worktree on the server; it opens and merges the PR and replies with the link. See [Work and code](#work-and-code) for the version where the merge waits for my yes.
- **Roles by conversation.** Role and access asks are read in the thread they were said in, and a run can create a missing role itself; see [Permissions](#permissions).

Every photo attached to a message reaches the run as an image; PDFs, docs, sheets and slides sent in chat are read.

Without being asked it also does what [Prepared actions](#prepared-actions), [Goals](#goals) and [Learning and dreaming](#learning-and-dreaming) describe.

## Design rules

1. **The models that decide and reply have no tools.** The judgment model cannot even produce free text; the writer only writes words.
2. **The gate is code, at the tool call.** No wording in a message changes the comparison of who is asking against what they hold.
3. **No model paraphrases a request.** What runs is the sender's words plus the record, hashed and re-checked.
4. **A task is a unit of work, not a person.** Every message is assigned to one first.
5. **Every way in is an event; every way out is the outbox.** One run per lane, one result per request, one sender.
6. **Nothing is deleted, cancelled or replaced, and nothing goes out in my name, without my yes, even when I asked.**
7. **No confident wrong answers and no claimed work.** Results are checked before they are sent; done means the ledger says done.
8. **A restart loses nothing and repeats nothing.** State is in the database; an interrupted run is reported, not retried (the report carries **Try again** in my private chat).
9. **Work nobody asked for is done first and held last.** A prepared run does the reading and drafting, and its one write is stored, shown whole, and performed once, only on my yes.
10. **A goal is met when its check reads true from the real system.** A run saying it is done changes nothing.
11. **Learning changes words, never permissions.** Notes and dreams cannot reach the hook, and the owner's own answers are the only teacher.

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

Blatbot and Gondroid are built in and are never created over or removed. Their agent, model, memory and owner change from the dashboard: the change is written to the bot's env file (Blatbot) or its overrides file (Gondroid, listed under `overrides:` in its profile, which beats the profile's `env`), and the bot restarts a few seconds later. Their machine and secrets are managed by hand.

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

### Connections

Each bot keeps its own list of the MCP servers it can reach in its own folder (`<INKBOX_CLAUDE_HOME>/connections/`), not in one harness's config file. `servers.json` says how each server starts (a command with its arguments and environment, or a URL with headers), with its title and logo, and holds no secret value: anything credential-shaped is a `{"secret": "..."}` reference, and `secrets.json` (mode 0600, never logged) holds the values. A harness adapter turns the registry into what that harness launches (`registry.harness_config("claude_code")` for Claude Code, whose configuration is generated from it, and the Jev agent reads the same shape); another harness adds an adapter and the registry does not change. Servers that may hold patient data are never imported or loaded, even if written into the file by hand. With no `servers.json` a bot runs from Claude Code's own configuration as before, and `CONNECTION_REGISTRY=claude_json` goes back to that in one line. `inkbox-claude connections list`, `import` and `check` manage and verify it, and a server added to Claude Code's configuration by hand no longer reaches a bot that has a registry until it is imported. The console's Connections page and the connection rows on each bot's card read the same registry through each bot's own API. Details are in [docs/connection-registry.md](docs/connection-registry.md).

### Skills and servers from my Mac

What I add on my Mac reaches Blatbot with no step of mine. A launchd agent on the Mac (`deploy/mac/blatbot-sync/`, installed with `install.sh`, label `com.aaron.blatbot-sync`) runs at login, when `~/.claude/skills` gains or loses an entry, and every 30 seconds; it does nothing unless something changed. If black-sky is unreachable the change stays pending and the next run sends it, so a Mac that was offline catches up when it reconnects. Everything below is mine only.

- **Skills.** `~/.claude/skills/<name>/` is mirrored to `~/.claude/skills/<name>/` on black-sky with rsync over ssh. Deleting a skill on the Mac deletes it there, but only what the sync put there (its manifest, `.mac-sync-manifest.json`): a skill that exists only on black-sky is never touched, and one run never removes more than 30% of what was synced. Per-account and hidden folders, build folders, `.env` files, keys, and any file whose text looks like a credential are left out. Blatbot reads the folder at call time, so a new skill needs no registry edit: the host tools `skill_list` and `skill_read` (scope `skills_read`, system `skills`) list each skill with its description and read a skill or one file inside it, confined to the folder, and the file worker (`gate/workers.py`) loads the same folder as Claude Code skills. A skill is instructions: a run follows it with the tools it was granted, and never gets a tool from it.
- **MCP servers.** The user-scope `mcpServers` of `~/.claude.json` and of `~/.claude/settings*.json` are sent over the ssh session itself (never through a file, a log or git) to `inkbox-claude connections mac-sync` (`gate/macsync.py`). Each server is mapped to this machine (`/Users/<me>` becomes `/home/aaron`; a Mac app, an ssh back to black-sky, or a program or file that is not here is skipped with the reason), split into a definition and secret references (the same rule as `connections import`), and started here. It becomes a connection only when it answers with its tools, with the default scopes of any connection: `conn_<name>_read` (offered with its system in the scope tree) and `conn_<name>_write` (asked for; deletes still wait for my yes). A server the bot already has (set up by hand, or added from the console) is never replaced, a patient-data server is never taken in, a server removed on the Mac is removed here on the next sync, and a changed definition replaces the warm copy. `inkbox-claude connections mac-sync --status` shows each server, connected, failed or skipped, with why. Definitions and secrets are in `<connections>/mac/servers.json` and `secrets.json` (0600).
- **Only me.** The scopes of a synced server and `skills_read` are `owner_only`: no role can hold them, nobody else is offered or asked for them (`access_choices`), a request I did not write is refused them when scopes are chosen, stripped of their tools when the run is built (`executor`, `scopes.owner_gated_tools`), and refused again when a tool is called (`ToolBox.call`, `skill_list`, `skill_read`).
- **Where it runs.** `~/.local/share/blatbot-sync/` on the Mac holds the script, its state and `sync.log` (what was sent and why a server was skipped, never a value). `blatbot_sync.py --status`, `--dry-run` and `--force` are there to look and to resend everything.

## The console

A private web console, reachable only over the tailnet. It exists so permissions are something I can see rather than something I remember. The page lives in a separate repo, [`blatbot-console`](https://github.com/aaronblatnoy/blatbot-console) (plain HTML/CSS/JS, no build step); this repo serves only `/console/api/*` and `/console/events`, on the gateway's Tailscale address, never the public tunnel. Every bot runs its own console API, and the page talks to whichever bot is selected in its sidebar.

| Page | Shows | Can change |
|---|---|---|
| Overview | the architecture drawn with live counts, its parts read from this API: timers, surfaces, watched sources, the event inbox, the decide step, runs, memory, permissions, tools, asks, the speaking switches, the outbox, goals and the dream | nothing; a node opens its parts and the way to its page |
| Approvals | everything waiting on a yes: deferred tool calls, access asks, schedules | approve, decline, edit |
| Runs | every task and run and how it ended; a task opens its ledger | nothing |
| Proactive | each prepared action with its source, sender, the exact held write and its outcome; every watched source, grouped (mail, calendar, chats, work, school, code, ...), with its state (live, off, failing, not set up), a switch and a dry run, and the connections that are not sources with the reason behind a click; the learned notes; the source and kind pairs demoted to `tell` | feeds on and off, the prepare settings, meeting links and their lead time, learned notes (add, edit, retire) |
| Goals | each goal with its meter, status, next step, last check and due date; a side panel with the metric history, checklist, log and linked asks and runs; the heartbeat | status, target, due date, cadence, the goal settings, a new goal |
| Inbox, Outbox | lanes and events in; what was sent, queued, held or failed | nothing |
| Timers | schedules, follow-ups, suggestions | pause, resume, edit, cancel |
| Memory | what is kept, the notes vault, and the long-term memory drawn as a graph of entities and dated facts (zoom, search, a node opens its facts and where each was learned, double click brings in its neighbours) | nothing |
| Permissions | roles and grants, and every permission as a tree | scopes, members, send and memory access per role |
| People, Group chats | persons and contacts; unassigned contacts from traffic and the Inkbox sync; each group's reply mode | create, rename, roles, move or remove a contact, merge; reply mode |
| Connections | the selected bot's connections, from its registry | add, test, set a key, remove |
| Bots | every bot as a card: machine, agent, model, memory, owner, contact lines, keys and connections | create, remove, and change those values by clicking them |
| Pages | the formatted pages it has sent, each with a live preview | nothing |
| Settings | every knob, each with its range, and system status | one value at a time |

Every change goes through the same commands the messaging surfaces use and publishes an event that redraws open pages. `access.py` returns 404 to any peer outside `100.64.0.0/10`, and refuses a mutation whose Origin is not in `CONSOLE_ALLOWED_ORIGINS`.

Behind those pages the console API also serves the parts of the architecture no other read lists (`GET /console/api/architecture`, read only: the decide graph's nodes as `decidegraph` compiles them, the run engines, the memory layers with the saved-text count, and the `notify.TOPICS` switches, each with whether it is active now; a part that cannot be read is left out and the rest still answer), the dream history and its undo (`/console/api/dreams`), the read-only memory graph (`/console/api/memory/graph`: fixed read-only queries against the graph store, patient-looking facts withheld and credential-shaped text masked), and the dry run and group post described under [Prepared actions](#prepared-actions).

The inbox and outbox lists carry a 240 character preview (its line breaks kept, so a card stays a header, a body and a reply line) and the message's length (`chars`). `GET /console/api/messages/text?in=<ids>&out=<ids>` (read only, owner only like every console read, at most 200 ids per side) returns the whole text of those rows, `{"in": {id: text}, "out": {id: text}}`; text that may hold patient data comes back as `[withheld]` and credential-shaped text is masked. The page draws the whole message, folded at a sentence end when it is long.

## Where the data lives

One Postgres database holds every table: threads and messages, tasks and their events, requests, sessions, people, contacts and roles, schedules, follow-ups, suggestions, inbox and outbox events, settings, and for the unprompted work `feed_state` and `feed_items` (each source's health and the items already seen), `prepared_actions` (one row per prepared item and its outcome), `goals`, `goal_events`, `goal_links` and `goal_passes`, `workstreams`, `learned_notes`, and `dreams` and `dream_changes`. Mine is a Coolify-managed Postgres on a loopback-only port. Leave `GATE_DB_PATH` unset (or point it at a file) and the same store runs on SQLite, which is what the tests and Gondroid use. `python -m inkbox_claude.gate.migrate_to_postgres --sqlite <gate.db> --pg-dsn <url>` copies a SQLite store across with ids preserved and prints per-table counts and checksums.

Long-term memory is a separate Graphiti service (`GRAPHITI_URL`), one graph for everything, read through `memory_search`. Still files on the host: the scope registry (`gate/scopes.yaml` and its resolved tool lists), standing instructions (`standing.md`), media, and logs. Each bot's connection registry (`connections/servers.json` and `secrets.json`), the ledgers' cursors (`account-ledger.json`, `mail-ledger.json` in the state directory), file workers' job directories under the dev directory (`work/`), the Mac link's queue, heartbeat and `sends.jsonl` log, and the Mac watches (`work/watches.json`) are files too.

### Clean text (`gate/cleantext.py`)

Every text the console API returns passes one cleaner, the `clean_responses` middleware in `console/routes.py`, on its way out; nothing stored is changed. It masks a secret (a value after a word like password, passcode, pin, token, api key or secret, with or without a colon, quotes or brackets, and recognisable key formats such as `sk-`, `ghp_`, `xox`, AWS keys, bearer tokens and JWTs) as eight dots, extending the credential masker in `logredact.py`; a sentence that only mentions the word ("reset my password") is untouched. It takes out Blatbot's own plumbing: the reply header and its `n/m` counter, `[inkbox:...]` headers, the image-description wrapper (a plain "Photo" stays), run receipts ("Done via ... in 12.2s", `WRITES PERFORMED`), raw tool names (the scopes registry's plain phrase, else nothing) and its own prompts. A failure line is one plain sentence; stack traces, code and error dumps stay in the log, and when nothing plain is left it says "It did not finish." Titles are at most eight whole words with no ellipsis. A task's clean title is worked out once from its first message and summary and kept (`tasks.display_title`); every task and session list shows it, and the raw first message stays in the ledger, cleaned and masked. `ownertext.clean` masks too, so a card, a trigger line or a heads-up can never quote a typed secret back. Titles and summaries are also masked and cut at a word when they are stored. `scripts/backfill_clean_text.py` (dry run by default, `--apply` to write) fills the clean titles for existing tasks and masks secrets in the derived fields only (task title and summary, follow-up note and result, run summary), saving the rows it changes to `~/blatbot/backups` first; stored message bodies are never rewritten.

## Code map

| Path | What it is |
|---|---|
| `inkbox_claude/gate/manager.py` | The core: one session per person or chat, trust, approvals, the run loop, the phone surface |
| `inkbox_claude/gate/inbox.py` | The durable inbox: events in, one worker per lane, replay on startup |
| `inkbox_claude/gate/decidegraph.py`, `taskpick.py` | The turn as a LangGraph, and the typed judgments |
| `inkbox_claude/gate/router.py` | The reply writer (DeepSeek, zero tools) and the ledger search planner |
| `inkbox_claude/gate/replystyle.py` | How a reply to me reads: the rule every run gets, the cut to essentials at send, Telegram formatting and the More button |
| `inkbox_claude/gate/stalebuttons.py` | Takes an action button off a message (Telegram and its stored copy) once the action is taken or dead; keeps More / Less |
| `inkbox_claude/gate/executor.py` | Claude Code runs: hash-checked prompt, scoped tools, steering, deferred calls |
| `inkbox_claude/gate/permhook.py` | The one permission decision for every tool call |
| `inkbox_claude/gate/outcomes.py` | `send_message`, `nothing_to_send`, `ask_aaron`, and which surface a message goes out on |
| `inkbox_claude/gate/hosttools.py`, `imagetool.py`, `ccsessions.py` | In-process tools: follow-ups, memory search, reactions, drawing images, Claude Code sessions |
| `inkbox_claude/gate/scopes.yaml`, `scopes.py`, `../scopes_cli.py` | The scope registry, scope-to-tool mapping, safety classes, and the CLI that checks and re-syncs it |
| `inkbox_claude/gate/store.py`, `pgdb.py` | All state, on Postgres or SQLite |
| `inkbox_claude/gate/graphmem.py`, `knowledge.py` | Long-term memory reads and writes, and who may read which fact |
| `inkbox_claude/gate/schedules.py`, `cron.py`, `suggestions.py` | Schedules, cron maths, proactive suggestions |
| `inkbox_claude/gate/admincmd.py`, `adminphrase.py`, `accesscmd.py` | Admin and access commands by text |
| `inkbox_claude/gate/devwork.py`, `codework.py` | `dev <repo>: <task>`, and code changes asked for in conversation with the merge held |
| `inkbox_claude/gate/handoff.py` | a coding run's finding that the change is data (or in another repo) carried on as a held data change, and remembered per app |
| `inkbox_claude/gate/agentmux.py`, `agenthook.py` | Coding agents inside named tmux sessions: start, read-back, guard hook, restart pick-up, clean-up |
| `inkbox_claude/gate/prepare.py`, `feeds.py`, `feedspecs.py` | Prepared actions: triage, the drafting run, the held write and its ask; the polled feeds; sources defined as data |
| `inkbox_claude/gate/schoolwork.py`, `quizpage.py` | School: a quiz checked, answered and saved, put on one card, submitted on Approve, and the result's screenshot back; the quiz pages, driven in their own process |
| `inkbox_claude/gate/referent.py` | Which ask card my words are about (the card I replied to, or the newest card in my chat), drafts of a held email, and "where is the draft" |
| `inkbox_claude/accountledger.py`, `mailledger.py`, `gate/tgsend.py`, `gate/signature.py` | The work-team chat and mail ledgers, the owner-account Telegram send, the work mail signature |
| `inkbox_claude/gate/brainaccess.py` | Access labels on memory episodes and team isolation (who reads the team's chats and mailbox) |
| `inkbox_claude/gate/workers.py`, `workactions.py` | The sandboxed file worker and `start_agent` |
| `inkbox_claude/gate/ccsend.py`, `ccsessions.py`, `macfiles.py`, `macctl.py`, `macmessages.py`, `groupnames.py`, `ccwork.py`, `workround.py` | The Mac link: Claude Code sessions, files (reading and changing), commands, Messages, iMessage group names, and changing what a session made |
| `inkbox_claude/gate/goals.py`, `goalbeat.py` | Goals and their heartbeat |
| `inkbox_claude/gate/workstreams.py`, `deploy/workstreams/` | Workstreams: the line of work each task and goal belongs to, its rules and the model sort |
| `inkbox_claude/gate/meetlinks.py` | Meeting links: each meeting's join link to me before it starts |
| `inkbox_claude/gate/ownerroute.py` | Which of my two chats a message to me goes to; the two as one conversation |
| `inkbox_claude/gate/learned.py`, `dream.py`, `dreamgraph.py` | Learned notes, and the nightly dream with its soft retirements |
| `inkbox_claude/gate/registry.py`, `connections_cli.py` | Each bot's connection registry and its harness adapters |
| `inkbox_claude/gate/rolework.py`, `chatreply.py` | Role and access asks read in context, and the one shape of every reply to me |
| `inkbox_claude/gate/rooms.py`, `roommode.py` | Group chats on any channel |
| `inkbox_claude/gate/jevagent.py`, `jevgraph.py` | The alternative executor (see below) |
| `inkbox_claude/gate/settings.py` | The knobs, database first, environment second |
| `inkbox_claude/console/` | The console API, including `prepared.py` (prepared actions and learned notes), `memgraph.py` (the memory graph) and `workstreams.py` (the workstream list and thread) |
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

Tests: `env -u GRAPHITI_URL python -m pytest -q` (unset it so tests never write to a live graph). The template-text change is checked against an isolated `origin/blatbot` checkout; see [first-pass validation](docs/template-text-validation.md) and [owner-delivery validation and baseline failures](docs/owner-delivery-validation.md).

### Settings for the unprompted work

These are in the console's Settings (the database wins over the environment, and a change applies on the next turn). Defaults are from `gate/settings.py`.

| Setting | Default | What it does |
|---|---|---|
| `GATE_FEEDS` | on | watch the feeds at all |
| `FEED_POLL_SECONDS` | 300 (minimum 60) | seconds between polls of a source |
| `FEEDS_OFF` | none | comma-separated sources to leave off, for example `code` |
| `GATE_PREPARE` | on | prepared actions; off falls back to a text about each batch of items |
| `PREPARE_PER_HOUR` | 6 (0 to 100) | prepared actions started per rolling hour; more are only told |
| `PREPARE_TIMEOUT_S` | 900 (120 to 3600) | seconds a drafting run may take |
| `PREPARE_CHECK` | on | check each draft does the work before asking |
| `PREPARE_EXPIRE_HOURS` | 24 (1 to 168) | hours before an unanswered ask lapses |
| `GATE_LEARN` | on | keep and use learned notes |
| `UPDATES_CHANNEL` | telegram | where what it sends me on its own arrives: `telegram` or `imessage` (see [Which chat](#which-chat)) |
| `ASKS_CHANNEL` | same | where asks for my yes arrive: `same` (follows `UPDATES_CHANNEL`), `telegram` or `imessage` |
| `MEETING_LINKS` | on | send me each meeting's join link before it starts |
| `MEETING_LINK_LEAD_MIN` | 5 (1 to 60) | minutes before the start the link arrives |
| `GATE_GOALS` | on | goals (also needs `GATE_PREPARE`) |
| `GOAL_HEARTBEAT_MIN` | 30 (5 to 1440) | minutes between goal heartbeats |
| `GOAL_RUNS_PER_HOUR` | 4 (0 to 30) | goal check runs per rolling hour |
| `GOAL_PROPOSALS` | on | propose standing goals in the suggestion slots (also needs `GATE_SUGGESTIONS`) |
| `GOAL_NOTICE_BATCH_S` | 120 (environment) | goal changes this close together are one message |
| `GOAL_IMPLIED` | off (environment) | an unfinished request of mine opens an outcome goal (off: it stays a task) |
| `GATE_SUGGESTIONS` | off | the suggestion pass |
| `NOTIFY_GOALS`, `NOTIFY_PEOPLE`, `NOTIFY_FEEDS`, `NOTIFY_EXPIRED`, `NOTIFY_SUGGESTIONS`, `NOTIFY_PROGRESS`, `NOTIFY_OTHERS` | off | text me that kind of unprompted message; off keeps it on the Outbox page (see [What it texts me on its own](#what-it-texts-me-on-its-own)) |
| `NOTIFY_ALL` | off | all of the switches above at once |
| `SUGGESTION_TIMES` | `9:00, 13:00, 18:00` | New York time |
| `WORKERS_MAX` | 2 (1 to 16) | file workers at once |
| `WORKER_TIMEOUT_S` | 3600 | seconds before a file worker is stopped |
| `GATE_DREAM` | on | the nightly dream |
| `DREAM_TIME` | `3:30` | New York time |
| `DREAM_MODE` | `auto` | `apply`, `propose` or `auto` |
| `DREAM_MAX_RETIRE` | 40 (0 to 500) | facts a dream may retire in a night |
| `DREAM_MAX_LESSONS` | 10 (0 to 50) | lessons a dream may keep in a night |

Environment only, in the bot's `.env` (or its instance profile):

| Variable | Default | What it does |
|---|---|---|
| `ACCOUNT_LEDGER` | off | write my Telegram chats with the work team into memory (people holding the `corgi` role, see [Team memory](#team-memory)), and read them as the `corgi_chat` feed; Blatbot only, refused when memory is a team brain |
| `ACCOUNT_LEDGER_ROLES`, `ACCOUNT_LEDGER_EVERY`, `ACCOUNT_LEDGER_EXCLUDE` | one team role, 300 s, patient-data words | who counts as the team for the `corgi_chat` feed, seconds between sweeps (minimum 60), chat titles never read |
| `MAIL_LEDGER` | off | write mail into memory; `MAIL_LEDGER_ACCOUNTS` (`server=account` pairs) and `MAIL_LEDGER_BACKFILL_DAYS` (90) |
| `CORGI_SIGNATURE_HTML` | none | path of the HTML signature added to work mail |
| `GATE_CORGI_GOOGLE_ACCOUNT` | a placeholder address | the work mail account the `corgi_mail` feed reads |
| `CLAUDE_SESSIONS_ENABLED` | off in code, on in Blatbot's profile | my Claude Code sessions; the Mac link features need it |
| `MAC_FILES_ENABLED`, `MAC_WORK_ENABLED` | on wherever sessions are on | set to `0` to turn off reading Mac files, or changing what a session made |
| `MAC_MESSAGES_ENABLED` | off | read Messages and hold sends; Blatbot's profile turns it on, Gondroid's turns it off |
| `MAC_WORK_DRY_RUN` | off | write deliveries to a file instead of sending them |
| `GATE_DEV_DIR`, `GATE_DEV_OWNER`, `GATE_DEV_MODEL` | `~/devwork`, the owner's GitHub login, none | where dev and file work run, the owner a bare `dev <repo>` is tried under after the GitHub lookup, the model they use |
| `GATE_DEV_TIMEOUT_S`, `GATE_DEPLOY_TIMEOUT_S` | none, 1200 | seconds before a dev run or a deploy is stopped; a dev run has no limit unless one is set |
| `GATE_AGENT_TMUX_KEEP_H`, `GATE_AGENT_TMUX_MAX` | 24, 8 | hours a finished coding agent's tmux session stays attachable; most sessions kept per bot |
| `VERCEL_TOKEN`, `VERCEL_TEAM_ID` | none | deploy credentials a held merge's deploy step needs |
| `CONNECTION_REGISTRY`, `CONNECTIONS_HOME` | `registry`, `<INKBOX_CLAUDE_HOME>/connections` | where a bot's connections come from, and where they live |
| `MEMORY_GRAPH_URL`, `MEMORY_GRAPH_USER`, `MEMORY_GRAPH_PASSWORD` or `MEMORY_GRAPH_CONTAINER`, and `MEMORY_GRAPH_GROUP` | none | how the console's memory graph reaches the graph store, and which group it shows |
| `CONSOLE_ALLOWED_ORIGINS` | none, so no page origin is allowed | origins allowed to use the console API from a browser and post changes; list every page address that will be used |

On the Mac, `MESSAGES=1 CONTROL=1 bash deploy/mac/install_ccsend.sh` installs the link with Messages and changes (files, commands) on, and `bash deploy/mac/install_ccsessions.sh` the session summaries.

### Deploying

There is no auto-deploy. Merge to `blatbot` on GitHub, then on the server:

```
cd ~/blatbot/app && git pull --ff-only github blatbot && systemctl --user restart blatbot
```

That restarts Gondroid too. `/health` on the console port reports the inbox and outbox. The console page is its own repo and its own deploy; see its README.

## Honest caveats

- **The scope map is wired to my setup.** `scopes.yaml` names the MCP servers I run. To use this yourself, replace it with your own.
- **Some prompts still say "Blatbot" and "Aaron."** Instance profiles carry the name, but some rules are written for me.
- **The safety classes are name-based.** Whether a tool is destructive or sends to a person is decided by its name and arguments against a maintained pattern. A new tool with an unfamiliar name can slip past the hold until the pattern is updated.
- **A contact is only as strong as its channel.** A Telegram id is stamped by Telegram; an email sender and a caller ID can be forged. That is why my email is never treated as me, and trusting my caller ID is a separate switch.
- **It is a single-owner design.** One person approves. Others can be given roles, but only the owner grants them.
- **The console has no auth of its own.** It is safe because it is only reachable on a private network.
- **Gate mode needs the source tree.** `gate/scopes.yaml` is not in the package manifest, so a built wheel will not start in gate mode.
- **Triage is a model's judgment.** One call decides act, tell or skip, banter or work, and whether a message folds into an open ask, and a second reads each draft, so each can be wrong in both directions. A missed item is only missed, since nothing waits on it; a wrongly prepared one still stops at my yes. A repeated decline demotes a kind, but only after three.
- **The hold depends on telling a read from a write.** The prepared hook allows a call only with positive evidence that it is a read, so an unfamiliar tool name errs toward being held. But a tool that reads and writes through one name, or a write that arrives as a read, is judged by name and arguments like the rest of the safety classes.
- **A goal's check can only read what its kinds read.** A request that finished, a merged pull request, a set environment value, a URL's status, or a read tool returning something or a count. For a goal I state in conversation the default check is that the request which set it finished, so "met" can mean the run ended well rather than that the world changed. A standing goal has no end check and is never met by code. A read tool's "present" check is a text test for phrases such as "no results", not an understanding of the result. A goal with no check code can read stays open until I close it.
- **A goal heartbeat is slow on purpose.** It looks every 30 minutes by default, runs at most 4 checks an hour, and a goal's own next check is between 15 minutes and 7 days away.
- **The Mac link needs the Mac awake and connected.** Messages need Full Disk Access for the link's Python. Steering reaches only live sessions that registered a messaging socket (not closed sessions, the desktop app or cloud sessions), and a text sent from my Messages may bring up a macOS prompt the first time. Finding "the deck" depends on a session having written or named it in the last 14 days. Slide previews need LibreOffice installed.
- **A code change is only as checked as its tests.** The agent tests what the repo can test, and a PR it opens may fail checks that were already failing. Merging runs only after my yes, and a deploy needs the right credential on the server or it reports being blocked.
- **The Telegram send cannot always confirm delivery.** A send that times out may have arrived, so it is never retried; I am told to check the chat.
- **A dream can only prove some things.** A fact can be shown to have no source, or to be the assistant's own words, only when it was learned in its own conversations, where each episode is named after a stored message. Facts from mail and the ledgers have no stored message to compare with, so they are not retired for those two reasons. Merges are only ever proposed.
- **Learned notes are short and few.** At most eight lines go into a draft. Duplicates merge, a newer note beats a contradicting one, a note whose drafts were never answered is retired, and each scope keeps at most 10, so an old preference can be lost.
- **Some sources are named for my setup.** `corgi_mail`, `corgi_chat` and the signature setting are written for the work accounts I use.

## Credits and license

The bridge this is built on is [inkbox-ai/claude-code-plugin](https://github.com/inkbox-ai/claude-code-plugin) by [Inkbox](https://inkbox.ai). Their code is included here as a fork so the project runs as a whole, and all credit for the email, SMS, iMessage, WhatsApp, voice transport and tunnel belongs to them. The upstream repository does not currently state a license, so their code remains theirs and this fork makes no claim over it.

The gate, the judgments, the permission hook, the agent, the reply writer, the ledger, the scopes, the memory layer and the GPT-Live bridge were written by [Aaron Blatnoy](https://github.com/aaronblatnoy).

### Owner status and build proof

In the owner's direct chat, short questions such as “are you working on this?”, “status?”,
“is it running?”, “did you start?”, and “eta?” read gateway state before routing. They do
not start a request or return a run's working notes. The reply shows queued/running work,
elapsed time, a short current tool line when available, and Stop controls. Watch appears
when a terminal/console URL is recorded. Detached coding agents and late runs remain
visible. The answer starts with Yes or No. With no active work it says `No — nothing running.` and names the last
finished request: `Last finished: <name>.` after a success, and after a failure `Last one failed: <name> — <cause>.`
(the run's own explanation when it gave one, else the short cause), with the same **Try again** / **Send what you
have** / **Let it …** buttons the failure message carried on Telegram.

Build proof belongs to the request that actually executed code work. Chat answers,
permission messages, and proof-capture continuations do not create proof obligations.
The coding run captures proof automatically before finishing; a retry button appears
only when that completed build has missing or undelivered evidence. The button carries
the original request ID and original ask. Accepted offers and proof retries bypass chat
routing, retain the original task and scopes, and use typing without an acknowledgement.
Legacy buttons without an original request cannot launch an unrelated task.

Owner delivery removes internal reports such as “Told Aaron”, follow-up scheduling,
and ledger notes, including from expanded replies. The writing rule requires the answer
to the question first: Yes/No for yes/no questions, or the requested value.
