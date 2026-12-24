"""A card that asks the owner's yes for a held tool call says what the call will do, built by code from the call
itself (gate/heldcall.py).

The owner, 2026-12-17, about a card for a held cloud script whose header was the trigger sentence and whose body was
one model sentence: "not actually clear on what it's gonna do." Made-up profiles, people and scripts only; nothing
runs anywhere and no model is called."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from inkbox_claude import telegram
from inkbox_claude.gate import askcard, heldcall

SCRIPT_TOOL = "mcp__example-cloud__run_script"
SIX_READS = '''
import asyncio
async def main():
    who = await call_boto3(service_name="sts", operation_name="GetCallerIdentity")
    buckets = await call_boto3(service_name="s3", operation_name="ListBuckets")
    hosts = await call_boto3(service_name="ec2", operation_name="DescribeInstances", region_name="us-east-1")
    dbs = await call_boto3(service_name="rds", operation_name="DescribeDBInstances", region_name="us-east-1")
    disks = await call_boto3(service_name="efs", operation_name="DescribeFileSystems", region_name="us-east-1")
    org = await call_boto3(service_name="organizations", operation_name="DescribeOrganization")
    result = {"who": who, "buckets": buckets}
result
'''
WHY = ("I would run a read-only check of your cloud account to list buckets, servers, databases, file systems and "
       "organization details, so the hosting plan reflects your current capacity. Nothing has happened yet.")


def held_request(code=SIX_READS, tool=SCRIPT_TOOL, args=None, status=None):
    args = args if args is not None else {"aws_profile": "harbor-sandbox", "code": code}
    confirm = {"tool": tool, "args": args, "about": ["(no recipient in the call)"], "kind": "destructive", "why": WHY}
    req = SimpleNamespace(id=31, summary="Hosting plan for the data room", sender_name="", chat_id="x",
                          original_message="", prompt="", state="pending",
                          status={"confirm": confirm, "deferred": {"kind": "confirm"},
                                  "access_request": {"plan": ["Read Dana Lee's email about the data room",
                                                              "Write the hosting plan with the current capacity"]},
                                  **(status or {})})
    return req, confirm


def card(req, confirm, where="telegram"):
    text = asyncio.run(askcard.held_card(None, req, confirm))
    shown, markup, full, _ = askcard.render_card(text, req.id, where, req=req)
    return telegram.visible(shown).strip(), [b["text"] for row in markup or [] for b in row], telegram.visible(full or "")


SIX_READS_CARD = """Approval needed: Run 1 cloud script

↩ You

I would run

What: Run 1 script in harbor-sandbox
Reads: STS: get caller identity
Reads: S3: list buckets
Reads: EC2: describe instances
Reads: RDS: describe db instances
Reads: EFS: describe file systems
Reads: Organizations: describe organization
Changes: nothing
Then: Write the hosting plan with the current capacity
Why: I would run a read-only check of your cloud account to list buckets, servers, databases, file systems and organization details, so the hosting plan reflects your current capacity."""


def test_the_six_read_script_says_each_call_and_that_it_changes_nothing():
    req, confirm = held_request()
    shown, labels, full = card(req, confirm)
    assert shown == SIX_READS_CARD
    assert labels == ["Run script", "Skip", "More"]        # a script is run or not: Edit has no words to change
    assert "Nothing has happened yet" not in shown
    # More opens the whole script.
    assert 'operation_name="DescribeOrganization"' in full


def test_a_script_with_a_changing_call_lists_it_first_under_changes():
    code = SIX_READS.replace('operation_name="ListBuckets"', 'operation_name="DeleteBucket", Bucket="old-logs"')
    lines = heldcall.script_lines({"aws_profile": "harbor-sandbox", "code": code})
    assert lines[:3] == ["Run 1 script in harbor-sandbox", "Changes:", "⚠️ S3: delete bucket"]
    assert lines[3] == "Reads:" and "Changes nothing" not in lines


def test_an_operation_chosen_while_it_runs_counts_as_a_change():
    code = "op = 'Delete' + 'Bucket'\nawait call_boto3(service_name='s3', operation_name=op)\n" \
           "await call_boto3(service_name='s3', operation_name='ListBuckets')"
    lines = heldcall.script_lines({"code": code})
    assert lines == ["Run 1 script in the cloud project", "Changes:", "⚠️ S3: an operation chosen while it runs",
                     "Reads:", "S3: list buckets"]


def test_a_generic_tool_says_what_it_does_and_only_its_plain_inputs():
    # Since 2026-12-18 ("no uuids ever"): the call's verb and thing on its system, then the inputs that change what
    # happens, never "name: value" lines of every argument (gate/heldcall.call_said).
    req, confirm = held_request(tool="mcp__example-crm__crm_update_record",
                                args={"record": "Harbor Freight", "fields": {"stage": "Diligence", "owner": "Dana Lee"},
                                      "note": "x" * 400, "wait": True, "timeout_seconds": 60})
    shown, labels, _ = card(req, confirm)
    lines = shown.split("\n")
    assert lines[0] == "Approval needed: Update Harbor Freight on Example Crm"
    assert "What: Update Harbor Freight on Example Crm" in lines
    assert any(ln.startswith("Fields: Diligence") for ln in lines)
    note = next(ln for ln in lines if ln.startswith("Note: "))
    assert note == "Note: " + "x" * 400                     # whole: nothing is cut to fit (cardspec.continued)
    assert "{" not in shown and "Wait" not in shown and "Timeout" not in shown and "record:" not in shown
    assert labels == ["Update Harbor Freight", "Edit", "Skip"]


def test_no_held_call_card_is_a_bare_model_sentence():
    req, confirm = held_request()
    shown, _, _ = card(req, confirm)
    work = shown.partition("\nI would run\n\n")[2]
    assert work.split("\n")[0] == "What: Run 1 script in harbor-sandbox"
    assert not work.startswith("I would") and "\nWhy: I would run a read-only check" in work     # labelled, and last


def test_replay_the_reported_card_names_the_step_never_the_trigger_sentence():
    # The reported card: its header was "<person> emailed an hour ago naming you" and its body one model sentence.
    req, confirm = held_request(status={"ask": {"summary": "Dana Lee emailed an hour ago naming you"}})
    shown, labels, _ = card(req, confirm)
    head = shown.split("\n")[0]
    assert head == "Approval needed: Run 1 cloud script" and "emailed" not in shown
    assert "Reads: S3: list buckets" in shown and "Changes: nothing" in shown and labels[0] == "Run script"


def test_then_falls_back_to_the_tasks_title():
    req, confirm = held_request(status={"access_request": {}})
    assert heldcall.then_line(req) == "Then: Hosting plan for the data room"


def test_a_long_script_is_attached_whole(tmp_path, monkeypatch):
    monkeypatch.setenv("BLATBOT_GENERATED_DIR", str(tmp_path / "generated"))
    code = SIX_READS + ("\n# padding line for a long script" * 200)
    req, _ = held_request(code=code)
    files = heldcall.files(req, SCRIPT_TOOL, {"aws_profile": "harbor-sandbox", "code": code})
    assert len(files) == 1 and files[0].endswith("Script.txt")
    with open(files[0], encoding="utf-8") as fh:
        assert fh.read().strip() == code.strip()
    assert heldcall.files(req, SCRIPT_TOOL, {"code": SIX_READS}) == []
