"""Role and access asks read in the thread they were said in (Aaron, 2026-12-09:
"this interaction should be better", "this needs to change").

Replays the exchange where a fixed command parser took each text on its own: it taught
him phrasing ("A role name is one to four words ... Try: ..."), answered "No one called
is in People yet." with an empty name, created a junk role named after "Make <name>
that role", and a run then said it had no create-role tool and that the task "isn't
scoped" for it. People here are fictional. No network: the model is a scripted fake that
only answers when it is shown the thread it needs.
"""

from __future__ import annotations

import asyncio
import json
import re

from inkbox_claude.gate import accesscmd, admincmd, executor, hosttools, rolework
from inkbox_claude.gate.scopes import BLATBOT_ADMIN_SCOPE, BLATBOT_ADMIN_TOOLS, OWNER_ONLY_SCOPES, SCOPES

from test_gate import approver_meta, make_manager, stranger_meta  # noqa: E402

NUMBER = "+15550100777"
GROUP_ID = "whatsapp:group-quant-1"
NOTICE = (f"Added to People\n\n{NUMBER} is in People: phone {NUMBER}, met in TAMID QUANT (WhatsApp).\n\n"
          "Nothing needed from you.")
THREAD = [
    "Answer any question that is scoped to tamid quant that Teo asks",
    "Give him a tamid quant role",
    "Do quant",
    "Create one",
    "Tamid quant\n\nTAMID Quant",
    "Make Teo that role.",
]
DIRECTIONS = re.compile(r"\bTry\b|, say:|\bsay it\b|one to four words|do it yourself|another context|"
                        r"No one called\s+is|isn't scoped|there's no .create a role. tool", re.I)


def setup(tmp_path):
    m, sent = make_manager(tmp_path)
    m.store.set_role("general", [], note="")
    m.store.set_thread(GROUP_ID, "idle", mode="whatsapp",
                       meta={"conversation_kind": "group", "group_title": "TAMID QUANT"})
    person = m.store.create_person(display=NUMBER, role="general")
    m.store.add_contact(person["id"], "phone", NUMBER)
    other = m.store.create_person(display="Teo Marsh", role="general")   # an older entry, email only
    m.store.add_contact(other["id"], "email", "teo.marsh@example.edu")
    from inkbox_claude.gate.manager import OWNER_THREAD
    m.store.add_message(OWNER_THREAD, "outbound", NOTICE, role="notice")
    return m, sent, person


def good_model(calls):
    """What a model that reads the thread returns: the person just added is "him"; the
    role he named is created with the TAMID QUANT group's memory; he calls him Teo."""
    async def model(messages, json_mode=True, **_):
        system = messages[0]["content"]
        facts = json.loads(messages[1]["content"])
        calls.append(facts)
        if system != rolework.SYSTEM:
            return "[]"
        thread = " ".join(h["text"] for h in facts["recent_thread"]) + " " + facts["message"]
        displays = {p["display"] for p in facts["people"]}
        if NUMBER in thread and NUMBER in displays:
            ref = NUMBER                    # "him": the entry the thread just added
        elif "Teo" in displays:
            ref = "Teo"                     # already named after the first ask
        else:                               # without the thread there is no "him" to resolve
            return json.dumps({"act": False, "question": None})
        scope = next(k for k, v in facts["catalogue"].items() if "TAMID QUANT" in v)
        return json.dumps({"act": True, "role": "tamid quant", "scopes": [scope],
                           "people": [{"ref": ref, "name": "Teo"}], "question": None, "choices": []})
    return model


def say(m, text, meta=None):
    asyncio.run(m.get("aaron").handle_inbound(text, "imessage", meta or approver_meta()))


def replies(sent, since):
    return [t for (_chat, t, _mode, _meta) in sent[since:]]


def test_the_replayed_exchange_gives_teo_the_role_with_no_lessons_and_no_junk(tmp_path):
    m, sent, person = setup(tmp_path)
    calls = []
    m.router._chat = good_model(calls)
    out = []
    for text in THREAD:
        before = len(sent)
        say(m, text)
        out += replies(sent, before)
    assert out, "every ask gets a reply"
    for line in out:
        assert not DIRECTIONS.search(line), line
    names = {r["name"] for r in m.store.roles()}
    assert "tamid quant" in names
    assert not any(n.startswith(("teo", "marcos")) or n.endswith(" that") or n == "quant" for n in names), names
    role = next(r for r in m.store.roles() if r["name"] == "tamid quant")
    assert role["scopes"] == [f"memory:chat:{GROUP_ID}"], "the TAMID QUANT group only, read level"
    teo = next(p for p in m.store.list_people() if p["id"] == person["id"])
    assert "tamid quant" in accesscmd.role_names(teo["role"]) and teo["display"] == "Teo"
    assert out[-1] == ("Teo is now TAMID Quant: I answer their questions about what was said in the TAMID "
                       "QUANT group chat. To undo: remove Teo from TAMID Quant.")
    # The model saw the thread, including the notice that named the number.
    assert any(NUMBER in " ".join(h["text"] for h in c["recent_thread"]) for c in calls)
    # Asking again changes nothing and reads the same.
    assert len({line.lower() for line in out}) == 1, out
    assert [r["name"] for r in m.store.roles()].count("tamid quant") == 1


def test_the_undo_line_works_as_written(tmp_path):
    m, sent, person = setup(tmp_path)
    m.router._chat = good_model([])
    say(m, "Give him a tamid quant role")
    say(m, "remove Teo from TAMID Quant")
    teo = next(p for p in m.store.list_people() if p["id"] == person["id"])
    assert "tamid quant" not in accesscmd.role_names(teo["role"])


def test_fixed_parsers_leave_thread_references_alone(tmp_path):
    m, _sent, _person = setup(tmp_path)
    m.store.set_role("tamid quant", [], note="")
    for text in ("Make Teo that role.", "make Teo that role", "create one", "Do quant",
                 "make teo marsh role", "Give him a tamid quant role"):
        assert admincmd.match(text, m.store) is None, text
        assert accesscmd.match(text, m.store) is None, text
    # A plain command still works on its own.
    assert admincmd.match("create a role called interns", m.store)["action"] == "role_create"
    assert accesscmd.match("make Teo Marsh a tamid quant", m.store)["action"] == "add_role"


def test_without_a_model_nothing_junk_is_created(tmp_path):
    m, sent, _person = setup(tmp_path)

    async def offline(*_a, **_k):
        raise RuntimeError("offline")
    m.router._chat = offline
    for text in THREAD:
        before = len(sent)
        say(m, text)
        for line in replies(sent, before):
            assert not DIRECTIONS.search(line), line
    assert {r["name"] for r in m.store.roles()} - {"commander"} == {"general"}


def test_plan_cannot_hand_out_personal_owner_only_or_unknown_scopes(tmp_path):
    m, _sent, person = setup(tmp_path)
    owner_only = sorted(OWNER_ONLY_SCOPES)[:1]
    personal = [s for s in SCOPES if rolework._system(s) in rolework.PERSONAL_SYSTEMS][:2]
    plan = {"act": True, "role": "tamid quant",
            "scopes": owner_only + personal + ["memory:all", "memory:chat:not-a-known-chat", "made_up_scope"],
            "people": [{"ref": NUMBER, "name": "Teo"}]}
    rolework.apply(m.store, plan, said=NOTICE + " TAMID Quant")
    role = next(r for r in m.store.roles() if r["name"] == "tamid quant")
    assert role["scopes"] == []
    for s in owner_only + personal:
        assert not rolework.scope_allowed(s, m.store)
    assert all(not rolework.scope_allowed(s, m.store) for s in rolework.catalogue(m.store)
               if s in OWNER_ONLY_SCOPES)


def test_ambiguous_person_gets_one_question_with_the_choices(tmp_path):
    m, _sent, _person = setup(tmp_path)
    m.store.create_person(display="Teo Brandt", role="general")
    reply = rolework.apply(m.store, {"act": True, "role": "tamid quant", "scopes": [],
                                     "people": [{"ref": "Teo"}]}, said="")
    assert reply == "Which one: Teo Brandt or Teo Marsh?"
    assert not any(r["name"] == "tamid quant" for r in m.store.roles()), "nothing changes on a question"


def test_someone_else_cannot_create_roles_or_grant_access(tmp_path):
    m, sent, _person = setup(tmp_path)
    m.router._chat = good_model([])
    asyncio.run(m.get("cand").handle_inbound("Give him a tamid quant role", "email", stranger_meta()))
    assert {r["name"] for r in m.store.roles()} - {"commander"} == {"general"}


# -- the run path: a create-role tool, always scoped for Aaron, and no lessons ------------

def test_admin_create_role_tool_is_owner_only_idempotent_and_assigns(tmp_path):
    m, _sent, person = setup(tmp_path)
    args = {"role": "tamid quant", "scopes": [f"memory:chat:{GROUP_ID}"], "people": [NUMBER]}
    assert asyncio.run(hosttools.admin_create_role(args, m, is_commander=False)) == hosttools._ADMIN_REFUSAL
    first = asyncio.run(hosttools.admin_create_role(args, m, is_commander=True))
    again = asyncio.run(hosttools.admin_create_role(args, m, is_commander=True))
    assert first == again and "is now tamid quant" in first
    assert [r["name"] for r in m.store.roles()].count("tamid quant") == 1
    held = next(p for p in m.store.list_people() if p["id"] == person["id"])
    assert "tamid quant" in accesscmd.role_names(held["role"])
    junk = asyncio.run(hosttools.admin_create_role({"role": "teo that"}, m, is_commander=True))
    assert junk.startswith("ERROR") and not any(r["name"] == "teo that" for r in m.store.roles())
    some_owner_only = sorted(OWNER_ONLY_SCOPES)[0]
    refused = asyncio.run(hosttools.admin_create_role({"role": "helpers", "scopes": [some_owner_only]}, m,
                                                      is_commander=True))
    assert refused.startswith("ERROR")
    assert "mcp__host__admin_create_role" in BLATBOT_ADMIN_TOOLS


def test_owner_runs_always_carry_the_role_and_access_tools(tmp_path):
    from inkbox_claude.gate.router import RouterOutput, RouterRequest
    m, _sent, _person = setup(tmp_path)

    class Picker:
        async def judge_scopes_tree(self, **_):
            return {"scopes": ["web"], "probabilities": {}}
    m.task_picker = Picker()
    sess = m.get("aaron")
    sess.mode = "imessage"
    sess.reply_meta = approver_meta()
    out = RouterOutput(reply=None, request=RouterRequest(prompt="give him a tamid quant role", scopes=["web"],
                                                         summary="role for him"))
    assert sess.is_approver()
    asyncio.run(sess.jev_scopes(out, strict=True))
    assert BLATBOT_ADMIN_SCOPE in out.request.scopes


def test_run_prompt_forbids_lessons_and_sending_him_elsewhere():
    text = executor.EXECUTOR_SYSTEM if hasattr(executor, "EXECUTOR_SYSTEM") else ""
    text = text or next(v for k, v in vars(executor).items() if isinstance(v, str) and "Commander exception" in v)
    assert "admin_create_role" in text
    assert "Never tell him to do it himself" in text


def test_a_shorter_follow_up_name_lands_on_the_existing_role(tmp_path):
    m, _sent, person = setup(tmp_path)
    rolework.apply(m.store, {"act": True, "role": "tamid quant", "scopes": [],
                             "people": [{"ref": NUMBER, "name": "Teo"}]}, said=NOTICE)
    rolework.apply(m.store, {"act": True, "role": "quant", "scopes": [], "people": [{"ref": "Teo"}]}, said=NOTICE)
    assert "quant" not in {r["name"] for r in m.store.roles()}


def test_an_older_entry_with_the_same_first_name_gets_one_question_not_a_guess(tmp_path):
    m, _sent, person = setup(tmp_path)
    plan = {"act": True, "role": "tamid quant", "scopes": [], "people": [{"ref": "Teo Marsh", "name": "Teo"}]}
    ask = rolework.apply(m.store, plan, said=NOTICE + " Make Teo that role.", message="Make Teo that role.")
    assert ask == f"Which Teo: Teo Marsh or {NUMBER}?"
    assert not any(r["name"] == "tamid quant" for r in m.store.roles())
    # Once the thread's entry holds the role, the same ask settles on it with no question.
    rolework.apply(m.store, {"act": True, "role": "tamid quant", "scopes": [],
                             "people": [{"ref": NUMBER, "name": "Teo"}]}, said=NOTICE, message="give him the role")
    again = rolework.apply(m.store, plan, said=NOTICE + " Make Teo that role.", message="Make Teo that role.")
    assert again.startswith("Teo is now") and "Which" not in again
    marsh = next(p for p in m.store.list_people() if p["display"] == "Teo Marsh")
    assert "tamid quant" not in accesscmd.role_names(marsh["role"])
