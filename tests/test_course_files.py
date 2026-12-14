"""A run can read a file the course site downloaded; ask_owner says which parameter the question goes in.

The rules (2026-12-13): a file the course site downloaded is readable by the run that downloaded it, and
when ask_owner gets its question under the wrong parameter, the answer names the right one. Invented content
only.
"""

import asyncio
import os
import types

import pytest

from inkbox_claude.gate import coursefiles, outcomes, permhook


def make_pdf(pages):
    objs = []

    def add(body):
        objs.append(body)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id = len(objs) + 1 + 2 * len(pages)
    kids = []
    for text in pages:
        ops = ["BT", "/F1 11 Tf", "14 TL", "72 720 Td"]
        for ln in text.split("\n"):
            ops.append("(%s) Tj T*" % ln.replace("(", "\\(").replace(")", "\\)"))
        ops.append("ET")
        stream = "\n".join(ops).encode()
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                        b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (pages_id, content, font)))
    add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids)))
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, catalog, xref)
    return bytes(out)


RUBRIC = ["Directions: write a memo of 1.5 to 2 pages, single spaced, 12 point font.",
          "Grading: argument 40 percent, evidence 40 percent, format 20 percent."]


@pytest.fixture
def folder(tmp_path, monkeypatch):
    down = tmp_path / "runtime" / "downloads"
    (down / "course-1").mkdir(parents=True)
    (down / "course-1" / "Memo Rubric.pdf").write_bytes(make_pdf(RUBRIC))
    (down / "notes.txt").write_text("Bring the invented reading to class.")
    monkeypatch.setattr(coursefiles, "roots", lambda: [str(down)])
    return down


def test_offered_only_to_runs_that_can_download_from_the_course_site():
    assert coursefiles.offered(["mcp__brightspace__bs_download_topic"])
    assert coursefiles.offered(["mcp__brightspace__bs_download_assignment_files", "mcp__host__send_message"])
    assert not coursefiles.offered(["mcp__brightspace__bs_whats_due", "mcp__brightspace__bs_submit_assignment"])
    assert not coursefiles.offered(["mcp__other__bs_download_topic"])


def test_reads_a_downloaded_pdf_by_path_with_its_text_and_pages(folder):
    text, images = asyncio.run(coursefiles.read({"file": str(folder / "course-1" / "Memo Rubric.pdf")}))
    assert "1.5 to 2 pages" in text and "Grading" in text and "(end of file)" in text
    assert len(images) == 2 and all(img[:2] == b"\xff\xd8" for img in images)


def test_reads_by_the_file_name_the_download_tool_returned(folder):
    text, _ = asyncio.run(coursefiles.read({"file": "Memo Rubric.pdf"}))
    assert "single spaced" in text
    text, images = asyncio.run(coursefiles.read({"file": "notes.txt"}))
    assert "invented reading" in text and not images


def test_nothing_outside_the_download_folder(folder, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("not a course file")
    for name in (str(secret), str(folder / ".." / ".." / "secret.txt"), "~/.ssh/id_rsa", "/etc/passwd"):
        text, images = asyncio.run(coursefiles.read({"file": name}))
        assert "not a course file" not in text and not images
    (folder / "link.txt").symlink_to(secret)
    text, _ = asyncio.run(coursefiles.read({"file": str(folder / "link.txt")}))
    assert "not a course file" not in text
    text, _ = asyncio.run(coursefiles.read({"file": "link.txt"}))
    assert "not a course file" not in text


def test_no_folder_known_reads_nothing(monkeypatch):
    monkeypatch.setattr(coursefiles, "roots", lambda: [])
    text, images = asyncio.run(coursefiles.read({"file": "/tmp/anything.pdf"}))
    assert "download folder is not known" in text and not images


def test_a_long_file_is_read_in_parts(folder):
    (folder / "long.txt").write_text("word " * 5000)
    text, _ = asyncio.run(coursefiles.read({"file": "long.txt"}))
    assert "continues: call read_course_file with offset" in text
    text, _ = asyncio.run(coursefiles.read({"file": "long.txt", "offset": 24000}))
    assert "(end of file)" in text


def test_the_tool_is_a_read_in_a_prepared_run_and_never_touches_the_course_site():
    req = types.SimpleNamespace(id=8, status={"prepare": {"item": {}}}, schedule_id=None, chat_id="owner",
                                scopes=[], mode="telegram", sender="telegram:1", prompt="", original_message="",
                                summary="")
    decision, _reason, _kind = permhook.decide(req, coursefiles.TOOL, {"file": "x.pdf"}, [coursefiles.TOOL],
                                               from_owner=True, protected=[], manager=None, confirm_sends=False,
                                               owner_handle=lambda *a: True)
    assert decision == "allow"
    import inspect
    src = inspect.getsource(coursefiles)
    assert "bs_browser" not in src.split('"""', 2)[2] and "submit" not in src.split('"""', 2)[2]


def test_the_purpose_line_and_rule_say_what_it_is_for():
    from inkbox_claude.gate import scopes
    assert "COURSE SITE DOWNLOADED" in scopes.TOOL_PURPOSE[coursefiles.TOOL]
    assert "read_course_file" in coursefiles.RULE


# -- ask_owner with the question under a wrong name --------------------------------------------

class _Mgr:
    store = None


def _ask(args):
    req = types.SimpleNamespace(id=77, status={}, schedule_id=None, chat_id="owner", scopes=[], mode="telegram",
                                sender="telegram:1", prompt="", original_message="", summary="")
    return permhook.decide(req, outcomes.ASK_TOOL, args, [outcomes.ASK_TOOL], from_owner=True, protected=[],
                           manager=None, confirm_sends=False, owner_handle=lambda *a: True)


def test_a_question_under_text_is_told_the_parameter_to_use(monkeypatch):
    monkeypatch.setattr(outcomes, "ask_enabled", lambda: True)
    decision, reason, kind = _ask({"text": "Which memo template should I use for the class?", "kind": "input"})
    assert decision == "deny" and kind == "ask"
    assert "parameter named question, not text" in reason and "kind input" in reason
    assert reason != "Give the question in one short line."
    decision, reason, _ = _ask({"message": "Should I send the draft to the professor?"})
    assert "not message" in reason and '"input" or "permission"' in reason


def test_an_empty_question_keeps_its_old_answer(monkeypatch):
    monkeypatch.setattr(outcomes, "ask_enabled", lambda: True)
    assert _ask({"kind": "input"})[1] == "Give the question in one short line."
    assert _ask({"question": "  ", "kind": "input"})[1] == "Give the question in one short line."
