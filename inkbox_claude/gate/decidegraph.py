"""The gateway's decision for one inbound message, as a LangGraph state graph.

Every step between "a message arrived" and "a request exists (or only a reply
goes out)" is a node. Independent judgments run in parallel:

    START -> [pick_task || judge_action] -> join
          -> [write_reply (DeepSeek)  ||  attach_task -> build_request -> [scope || vault || event] -> inherit_scopes]
          -> finalize -> END

The reply writer never gates the request: the task is attached and the request
built (with the message as the task's title if the writer has not named it yet)
while DeepSeek writes the words. finalize merges: filters the reply, applies the
writer's title and summary, and assembles the RouterOutput the session acts on.
GATE_DECIDE_GRAPH=0 runs the session's plain sequence instead.
"""

from __future__ import annotations

from inkbox_claude.instance import OWNER_FIRST as _OWNER_FIRST, SERVER_NAME as _SERVER_NAME  # noqa: F401
import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph

from . import ownertext, wording

logger = logging.getLogger(__name__)


class DecideState(TypedDict, total=False):
    # inputs
    body: str                       # the message as stored
    message: str                    # what the models are shown (voice: the transcript excerpt)
    prior: List[Dict[str, Any]]     # conversation before this message
    mode: str
    memory: str                     # the ledger in view
    found: str                      # tasks surfaced by the lookup
    preflight: Dict[str, Any]       # source-only judgments launched before ledger/query consumption
    # judgments
    task_choice: Optional[str]      # "T12" | None (Jev picked new or abstained)
    pick: str                       # raw pick: "T12" | "new" | "none" | ""
    needs_action: bool
    p_action: float
    actionable: bool                # can the request be run as it stands, or must we ask first
    p_actionable: float
    # the reply writer's outputs (DeepSeek)
    reply: Optional[str]
    needs_owner: bool
    public_read: Any
    owner_action: Optional[str]
    reply_verdict: Dict[str, Any]
    task_title: Optional[str]
    task_summary: Optional[str]
    schedule: Any
    schedule_command: Any
    access_command: Any
    # the request path's outputs (code + Jev)
    task: Optional[Dict[str, Any]]
    request: Any                    # RouterRequest or None
    # result
    out: Any                        # RouterOutput, assembled by finalize


def _s(config: RunnableConfig):
    return config["configurable"]["session"]


def _label(s: Any) -> str:
    return f"{_OWNER_FIRST}, the owner" if s.is_approver() else (s._sender_name() or s._sender())


# ----------------------------------------------------------------------------- judgments (parallel)


async def pick_task(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    s = _s(config)
    fast_id = getattr(s, "_ledger_fast_id", None)
    if fast_id is not None:
        return {"pick": f"T{fast_id}", "task_choice": f"T{fast_id}"}
    pick = state.get("preflight", {}).get("pick")
    if pick is None:
        pick = await s.m.task_picker.pick(message=state["message"], history=state["prior"],
                                          candidates=s.candidate_tasks(state["message"]), sender_label=_label(s),
                                          router_hint=None, proposed_title="")
    elif isinstance(pick, BaseException):
        pick = {}
    choice = pick.get("choice")
    return {"pick": choice or "", "task_choice": None if choice in (None, "none", "new") else choice}


async def judge_action(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    """Runs alongside pick_task, so it is shown this thread's most recent task as the
    likely one rather than the pick, which is not known yet."""
    s = _s(config)
    recent = s.candidate_tasks(state["message"])[:1]
    act = state.get("preflight", {}).get("action")
    if act is None:
        act = await s.m.task_picker.judge_action(message=state["message"], history=state["prior"],
                                                 task=recent[0] if recent else None, sender_label=_label(s),
                                                 router_said_action=None)
    elif isinstance(act, BaseException):
        act = {"reason": f"error: {act}"}
    needs = act.get("needs_action")
    p = float(act.get("p") or 0.0)
    if needs is None and _judgment_unavailable(act):
        # The typed judgment did not answer (its service failed), so p is not a reading and
        # must not count as "no". The writer model gives the yes/no instead. Who may act is
        # unchanged: for anyone but the owner a request still goes to the owner for approval.
        fallback = getattr(s.m.router, "judge_needs_action", None)
        if fallback is not None:
            needs = await fallback(history=state["prior"], message=state["message"],
                                   task_memory=state.get("memory") or "")
            logger.info("[gate %s] action judgment unavailable (%s); writer model says needs_action=%s",
                        s.chat_id, str(act.get("reason") or "")[:80], needs)
    if needs is None:
        # Grey band. For the owner, acting costs seconds and not acting costs a re-ask,
        # so lean to action; for anyone else a request means an approval text to the owner,
        # so the tie goes the other way. p==0.5 is the single most uncertain value the
        # judgment can return, so it must not be the one value that tips a stranger's
        # plain question into an approval request that can never be answered in words
        # again: the exact midpoint stays "no" for anyone but the owner.
        needs = p >= 0.4 if s.is_approver() else p > 0.5
    return {"needs_action": bool(needs), "p_action": p}


def _judgment_unavailable(act: Dict[str, Any]) -> bool:
    """True when the judgment returned no reading at all (service error, no key), as
    opposed to a real but undecided one."""
    reason = str(act.get("reason") or "")
    return reason.startswith("error") or reason == "disabled"


# A reply that offers to go and find something out instead of doing it: "say the word and
# I'll look it up", "I can look it up and report back", "want me to check?".
_OFFERS_LOOKUP = re.compile(
    r"\b(say the word|want me to|shall i|should i|i can|i could|happy to|i'?ll|i will|let me)"
    r"\s+(go\s+)?(look|check|find|search|dig|pull|research)", re.I)


def offers_lookup(text: str) -> bool:
    return bool(_OFFERS_LOOKUP.search(text or ""))


async def judge_actionable(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    """Runs beside the others: if this turns out to want action, could someone actually go
    and do it? When the answer is no, asking beats a run that fails and asks anyway."""
    s = _s(config)
    judge = getattr(s.m.task_picker, "judge_actionable", None)
    if judge is None:
        return {"actionable": True, "p_actionable": 0.0}
    recent = s.candidate_tasks(state["message"])[:1]
    out = state.get("preflight", {}).get("actionable")
    if out is None:
        out = await judge(message=state["message"], history=state["prior"],
                          task=recent[0] if recent else None)
    elif isinstance(out, BaseException):
        out = {}
    clear = out.get("actionable")
    return {"actionable": True if clear is None else bool(clear), "p_actionable": float(out.get("p") or 0.0)}


async def join_judgments(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    s = _s(config)
    forced: Dict[str, Any] = {}
    image_turn = getattr(s, "image_turn", None)
    if (s.is_approver() and state["mode"] != "voice" and callable(image_turn) and image_turn(state["body"])
            and not (state["needs_action"] and state["actionable"])):
        # The words-only writer cannot see an image. A turn about one runs Claude, which is
        # given the image itself (executor.py attaches every "image file:" in the prompt).
        logger.info("[gate %s] image turn: answered by a run that sees the image", s.chat_id)
        forced = {"needs_action": True, "actionable": True}
        state = {**state, **forced}  # type: ignore[assignment]
    logger.info("[gate %s] jev-first: task=%s action=%s (p=%.2f) actionable=%s (p=%.2f)", s.chat_id,
                state["task_choice"] or ("new" if state["pick"] == "new" else None), state["needs_action"],
                state["p_action"], state["actionable"], state["p_actionable"])
    return forced


def after_join(state: DecideState, config: RunnableConfig) -> List[str]:
    from . import manager as gm
    s = _s(config)
    branches: List[str] = []
    # With a request on the way, the owner gets no written acknowledgement: on a call the
    # voice model holds the line, on iMessage the typing indicator shows the work, and a
    # short line goes out only if the run takes long (see GateSessionManager.execute).
    # Anyone else still hears that the owner will be asked.
    # The writer still runs (it names the task and writes where it stands); only its
    # acknowledgement is dropped in finalize for the owner's call or iMessage requests.
    if state["needs_action"] and not state["actionable"]:
        # Nobody could obviously carry this out as it stands, so the writer is told to ask.
        # The request is built anyway and held: if the writer, reading the whole thread,
        # commits to doing it instead, finalize keeps the request so the words are true.
        logger.info("[gate %s] asking before acting (p=%.2f)", s.chat_id, state["p_actionable"])
    # On a call the writer is normally skipped, because the voice model holds the line and
    # the result is spoken. When the request cannot be run as it stands, the question is the
    # whole point, so the writer runs and asks it.
    if not (state["needs_action"] and state["mode"] == "voice") or not state["actionable"]:
        branches.append("write_reply")
    if state["needs_action"] or gm._names_a_task(state["task_choice"]):
        branches.append("attach_task")
    return branches or ["finalize"]


# ----------------------------------------------------------------------------- the words (DeepSeek)


async def write_reply(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    s = _s(config)
    from .router import RouterOutput
    peek = s._peek_task(RouterOutput(task=state["task_choice"]))
    out = await s.m.router.route(history=state["prior"], message=state["message"], mode=state["mode"],
                                 sender=s._sender(), contact_notes=s._contact_notes(), is_approver=s.is_approver(),
                                 task_memory=state["memory"], found_tasks=state["found"],
                                 action=state["needs_action"] and state["actionable"],
                                 action_task=(peek or {}).get("title") or "",
                                 ask=bool(state["needs_action"] and not state["actionable"]),
                                 schedules_context=s._schedules_context())
    picker = s.m.task_picker
    verdict = (await picker.judge_reply(reply=out.reply, message=state["message"])
               if out.reply and hasattr(picker, "judge_reply") else {})
    return {"needs_owner": out.needs_owner or bool(verdict.get("needs_owner")),
            "public_read": out.public_read,
            "owner_action": out.owner_action, "reply_verdict": verdict, "reply": out.reply, "task_title": out.task_title, "task_summary": out.task_summary,
            "schedule": out.schedule, "schedule_command": out.schedule_command,
            "access_command": out.access_command}


# ----------------------------------------------------------------------------- the request (code + Jev)


async def attach_task(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    """Load the picked task or create one. The title is the message for now; the
    reply writer's title, if any, is applied in finalize."""
    s = _s(config)
    from .router import RouterOutput
    out = RouterOutput(task=state["task_choice"] or ("new" if state["pick"] == "new" else None), request=None)
    task = s.m.resolve_task(s, out, message=state["body"])
    body = state["body"] if state["mode"] != "voice" else f"(phone) {state['body']}"
    s._ensure_inbound_on_task(task, body)
    return {"task": task}


def after_attach(state: DecideState, config: RunnableConfig) -> str:
    return "build_request" if state["needs_action"] else "record_event"


async def build_request(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    """Code builds the request from the record: prompt from the source message and
    ledger, summary from the task title. No model paraphrases it."""
    s = _s(config)
    from . import manager as gm
    from .router import RouterRequest
    task = state["task"]
    emails = [e for e in gm._EMAIL.findall(state["message"]) if e.lower() != s._sender().lower()]
    req = RouterRequest(
        prompt=s.build_task_prompt(state["body"], state["prior"], task),
        scopes=["web"],
        summary=(ownertext.strip_group_tag(task.get("title") or "") or wording.fallback_title_from_message(state["message"])),
        counterpart=emails[0] if (s.is_approver() and emails) else None)
    return {"request": req}


async def judge_request(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    """Independent judgments share immutable inputs; merge their separate request copies."""
    s = _s(config)
    from .router import RouterOutput
    scope_out = RouterOutput(request=state["request"].model_copy(deep=True))
    vault_out = RouterOutput(request=state["request"].model_copy(deep=True))
    preflight = state.get("preflight", {})
    scope_result = preflight.get("scopes")
    if isinstance(scope_result, BaseException):
        scope_result = None
    vault_result = preflight.get("vault")
    if isinstance(vault_result, BaseException):
        vault_result = None
    event_result = preflight.get("event")
    if (isinstance(event_result, BaseException)
            or preflight.get("event_task_id") != state["task"].get("id")):
        event_result = None
    # His own words, for the scopes they name (manager.jev_scopes, gate/ownernamed.py).
    s._owner_words = str(state.get("body") or state.get("message") or "")
    s._scope_task_id = (state.get("task") or {}).get("id")   # the task it continues (gate/workscope.py)
    scope_call = (s.jev_scopes(scope_out, strict=True, result=scope_result)
                  if scope_result is not None else s.jev_scopes(scope_out, strict=True))
    vault_call = (s.jev_knowledge(vault_out, result=vault_result)
                  if vault_result is not None else s.jev_knowledge(vault_out))
    event_out = RouterOutput(request=state["request"])
    event_call = (s.jev_event(state["task"], state["body"], state["prior"], event_out,
                              result=event_result)
                  if event_result is not None else
                  s.jev_event(state["task"], state["body"], state["prior"], event_out))
    await asyncio.gather(scope_call, vault_call, event_call)
    req = scope_out.request
    # Vault selection contributes only vault scopes; the seed request's web scope is not a verdict.
    req.scopes = list(dict.fromkeys(list(req.scopes) +
                                   [sc for sc in vault_out.request.scopes if sc.startswith("vault:")]))
    req.knowledge_notes = vault_out.request.knowledge_notes
    return {"request": req}


async def inherit_scopes(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    """A follow-up on a task keeps the tools its earlier requests had."""
    s = _s(config)
    from .scopes import SCOPES
    req, task = state["request"], state["task"]
    # Only grants made in this same conversation: a group never inherits another chat's.
    inherited = [sc for sc in s.m.store.scopes_for_task(task["id"], chat_id=s.history_chat()) if sc in SCOPES]
    # The owner's request keeps to the workstream and the reads-only rule its scopes were chosen by.
    inheritable = getattr(s, "inheritable", None)
    if callable(inheritable):
        inherited = inheritable(inherited)
    if inherited:
        merged = list(req.scopes) + [sc for sc in inherited if sc not in req.scopes]
        if merged != req.scopes:
            logger.info("[gate %s] scopes: +%s inherited from T%s", s.chat_id,
                        [sc for sc in inherited if sc not in req.scopes], task["id"])
        req.scopes = merged
    return {"request": req}


async def record_event(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    s = _s(config)
    from .router import RouterOutput
    # jev_event only reads whether a request exists and the writer's summary (applied later).
    out = RouterOutput(request=state.get("request"), task_summary=None)
    preflight = state.get("preflight", {})
    event_result = preflight.get("event")
    if (isinstance(event_result, BaseException)
            or preflight.get("event_task_id") != state["task"].get("id")):
        event_result = None
    if event_result is not None:
        await s.jev_event(state["task"], state["body"], state["prior"], out, result=event_result)
    else:
        await s.jev_event(state["task"], state["body"], state["prior"], out)
    return {}


# ----------------------------------------------------------------------------- merge


async def finalize(state: DecideState, config: RunnableConfig) -> Dict[str, Any]:
    """Assemble the RouterOutput: filtered reply, request, the writer's title and summary."""
    s = _s(config)
    from . import manager as gm
    from .router import RouterOutput
    if (not state["needs_action"] and state.get("reply") and offers_lookup(state["reply"])
            and s.is_approver() and state["mode"] != "voice" and not state.get("schedule")
            and not state.get("schedule_command") and not state.get("access_command")):
        # The owner asked something the writer could not answer and it offered to look it up.
        # He has every tool, so the offer is taken up at once: the request is built and runs,
        # and the offer is not sent (the typing indicator shows the work).
        logger.info("[gate %s] reply offered to look it up; doing it instead", s.chat_id)
        state = await _act_instead(state, config)
    out = RouterOutput(needs_owner=state.get("needs_owner", False), public_read=state.get("public_read"),
                       owner_action=state.get("owner_action"),
                       reply=state.get("reply"), task=state["task_choice"], task_title=state.get("task_title"),
                       task_summary=state.get("task_summary"), schedule=state.get("schedule"),
                       schedule_command=state.get("schedule_command"),
                       access_command=state.get("access_command"),
                       # A schedule proposal or a schedule command is its own path through
                       # the session (manager.py routes on out.schedule / out.schedule_command
                       # before ever looking at out.request); an ordinary request built
                       # alongside one by the parallel request branch must not also fire.
                       request=(state.get("request")
                                if state["needs_action"] and not state.get("schedule")
                                and not state.get("schedule_command")
                                and not state.get("access_command") else None))
    asking = bool(state["needs_action"] and not state["actionable"])
    picker = s.m.task_picker
    verdict = state.get("reply_verdict", {})
    promises = verdict.get("promises_action")
    if promises is None:
        promises = gm._promises_action(out.reply or "")
    is_ack = verdict.get("is_acknowledgement")
    if is_ack is None:
        is_ack = gm._is_acknowledgement(out.reply or "")
    if asking and out.reply is not None:
        # The two have to agree. A reply that says it is doing something keeps its request
        # and runs; a reply that asks drops it, so nothing runs behind a question.
        if promises:
            logger.info("[gate %s] the reply commits to the work, so it runs", s.chat_id)
        else:
            out.request = None
    if not state["needs_action"] and out.reply and promises:
        logger.info("[gate %s] reply promised an action but none was decided; rewriting", s.chat_id)
        out2 = await s.m.router.route(history=state["prior"], message=state["message"], mode=state["mode"],
                                      sender=s._sender(), contact_notes=s._contact_notes(), is_approver=s.is_approver(),
                                      task_memory=state["memory"], found_tasks=state["found"], action=False,
                                      action_task="(NOTE: no request has been created and none will run for this "
                                                  "message; do not say you are doing, submitting or checking anything. "
                                                  "Answer from what is known, or ask what is needed.)")
        out.needs_owner = out.needs_owner or out2.needs_owner
        out.owner_action = out.owner_action or out2.owner_action
        if out2.reply and not gm._promises_action(out2.reply):
            out.reply = out2.reply
        else:
            # The writer insists the sender wants something done while the judgment said no.
            state = await _act_instead(state, config)
            out.request = state["request"]
            if s.is_approver() and wording.is_clear_instruction(state["body"]):
                # His plain instruction ("please add X ... send update when done") is his request:
                # it runs like any other, with no start card (2026-12-15). The card is only for a
                # message that may or may not be asking for work.
                logger.info("[gate %s] writer promised the work and the owner plainly asked for it; it runs",
                            s.chat_id)
            else:
                # Silence reads as being ignored; ask the one question that resolves it.
                logger.info("[gate %s] writer still promised an action; asking instead of going silent", s.chat_id)
                out.confirm_start = True
                out.reply = wording.work_name(wording.request_name(out.task_title, state["body"]))
    # Both suppressions below exist because a result is coming. They key on the request
    # itself, not on the intent to act: when the gate asked instead of acting there is no
    # run behind the silence, and swallowing the question leaves the sender with nothing.
    running = out.request is not None and not out.confirm_start
    if running and out.reply and s.is_approver() and state["mode"] in ("imessage", "telegram"):
        # The typing indicator shows the work. The writer's acknowledgement is kept aside and
        # sent only if the run turns out to be slow (GateSessionManager._ack_if_slow).
        s.deferred_ack = out.reply if is_ack else None
        out.reply = None
    if running and out.reply and not is_ack:
        logger.info("[gate %s] dropped a %d-word reply written alongside a request; result will follow",
                    s.chat_id, len(out.reply.split()))
        out.reply = None
    task = state.get("task")
    if task is not None:
        out.task = f"T{task['id']}"
        title = " ".join((out.task_title or "").split())
        if (title and title != task.get("title") and not wording.is_question_title(title)
                and wording.looks_like_fallback_title(task.get("title"), state["body"])):
            s.m.store.set_task_title(task["id"], title)
            task = {**task, "title": title}
        if out.task_summary:
            s.m.store.set_task_summary(task["id"], out.task_summary)
    elif state["pick"] == "none" and not state["needs_action"]:
        out.task = None
    if out.needs_owner and not s.is_approver() and out.request is None:
        out.request = state.get("request")
    if out.request is not None:
        # The request (and its card) is named for the work THIS message asks for, in the sender's
        # terms: the task's own short title, else the writer's title for this turn, else a name from
        # the message. Never a question, and never a linked task's older ask (2026-12-15: a task
        # titled by an old "is this done? <teammate's ask>" message named a new request "Is this done").
        out.request.summary = wording.request_name(
            out.task_title, state["body"],
            ownertext.strip_group_tag((task or {}).get("title") or "") if task is not None else None)
    # _act_instead may attach a task late; hand it back so the caller does not crash.
    return {"out": out, "task": task}


async def _act_instead(state: DecideState, config: RunnableConfig) -> DecideState:
    """The request path (attach, build, scopes, inheritance) run after the fact, for a turn
    first decided as words only."""
    state = dict(state)  # type: ignore[assignment]
    state["needs_action"] = True
    state["actionable"] = True
    if state.get("task") is None:
        state.update(await attach_task(state, config))
    state.update(await build_request(state, config))
    state.update(await judge_request(state, config))
    state.update(await inherit_scopes(state, config))
    return state


# ----------------------------------------------------------------------------- graph


# What every step does, in one plain line, and what does it: "jev" (a typed judgment), "writer"
# (the reply writer, router.py), "claude" (the fast Claude model) or "code" (no model). The
# console's Overview shows these when a step's mark is opened (console/api.architecture); a node
# added to the graph below without a line here fails tests/test_console_architecture.py.
# workstream_sort is not a graph node: it files a new task right after the graph has run
# (workstreams.py), and the Overview draws it with the steps. Nor is goal_events: a goal's work that the
# inbox reaches is decided in code (goalwork.decide_event), drawn with the steps. Nor is proof_events: a
# review of a proof back from the follow-up queue is decided in code (proofreview.decide).
STEPS: Dict[str, Dict[str, str]] = {
    "pick_task": {"does": "Picks the open task the message belongs to, or a new one", "by": "jev"},
    "judge_action": {"does": "Decides whether the message asks for something to be done", "by": "jev"},
    "judge_actionable": {"does": "Decides whether the work can be done as asked or needs a question first", "by": "jev"},
    "join_judgments": {"does": "Brings the three answers together and chooses what runs next", "by": "code"},
    "write_reply": {"does": "Writes the reply and names and sums up the task", "by": "writer"},
    "attach_task": {"does": "Opens the picked task, or starts one, and adds the message to it", "by": "code"},
    "build_request": {"does": "Writes the run's instructions from the message and the task's record", "by": "code"},
    "judge_request": {"does": "Chooses the tools and notes the run gets and logs what the message changed", "by": "jev"},
    "inherit_scopes": {"does": "Gives a follow-up the tools its task already had in this chat", "by": "code"},
    "record_event": {"does": "Logs what the message changed on its task and updates the task's state", "by": "jev"},
    "finalize": {"does": "Checks the reply agrees with the decision and puts the answer together", "by": "code"},
    "workstream_sort": {"does": "Files a new task under its line of work, by rule and then by model", "by": "claude"},
    "goal_events": {"does": "Checks a goal's work from the inbox and runs it as the goal's, never the owner's",
                    "by": "code"},
    "proof_events": {"does": "Routes a proof's review to the task that sent it, or keeps it open for an outside sender",
                     "by": "code"},
}


def build_graph():
    g = StateGraph(DecideState)
    for name, fn in (("pick_task", pick_task), ("judge_action", judge_action),
                     ("judge_actionable", judge_actionable), ("join_judgments", join_judgments),
                     ("write_reply", write_reply), ("attach_task", attach_task), ("build_request", build_request),
                     ("judge_request", judge_request),
                     ("inherit_scopes", inherit_scopes), ("record_event", record_event),
                     ("finalize", finalize)):
        g.add_node(name, fn)
    g.add_edge(START, "pick_task")
    g.add_edge(START, "judge_action")
    g.add_edge(START, "judge_actionable")
    g.add_edge(["pick_task", "judge_action", "judge_actionable"], "join_judgments")
    g.add_conditional_edges("join_judgments", after_join, ["write_reply", "attach_task", "finalize"])
    g.add_conditional_edges("attach_task", after_attach, {"build_request": "build_request", "record_event": "record_event"})
    g.add_edge("build_request", "judge_request")
    g.add_edge("judge_request", "inherit_scopes")
    # finalize waits for every branch that ran (LangGraph defers a node until all its
    # active predecessors in the superstep have finished).
    g.add_edge("write_reply", "finalize")
    g.add_edge("inherit_scopes", "finalize")
    g.add_edge("record_event", "finalize")
    g.add_edge("finalize", END)
    return g.compile()


_GRAPH = None


def graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_graph()
    return _GRAPH


async def decide(session: Any, *, body: str, message: str, prior: List[Dict[str, Any]], mode: str,
                 memory: str, found: str, preflight: Optional[Dict[str, Any]] = None):
    """Run one message through the graph. Returns (RouterOutput, task or None)."""
    initial: DecideState = {"body": body, "message": message, "prior": prior, "mode": mode, "memory": memory,
                            "preflight": preflight or {},
                            "found": found, "task_choice": None, "pick": "", "needs_action": False, "p_action": 0.0,
                            "reply": None, "task_title": None, "task_summary": None, "schedule": None,
                            "schedule_command": None, "access_command": None,
                            "task": None, "request": None,
                            "out": None}
    final = await graph().ainvoke(initial, config={"configurable": {"session": session}})
    return final["out"], final.get("task")
