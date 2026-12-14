"""A document a run made is looked at before it is described, and Docs numbers in a wrong unit are refused.

The rules (2026-12-13): a run looks at the document it made before it says anything about its length or
layout, and a Docs number given in the wrong unit (line_spacing 100 meant as 100 percent) is refused.
Everything here is invented content.
"""

import asyncio
import base64
import types

import pytest

from inkbox_claude.gate import docunits, madedocs, outcomes, permhook


# -- a tiny PDF writer (invented text, Helvetica, one text block per page) ---------------------------

def make_pdf(pages):
    objs = []

    def add(body):
        objs.append(body)
        return len(objs)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id = len(objs) + 1 + 2 * len(pages)
    kids = []
    for text in pages:
        lines = [ln for ln in text.split("\n")]
        ops = ["BT", "/F1 11 Tf", "14 TL", "72 720 Td"]
        for ln in lines:
            safe = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({safe}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode()
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page = add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                   b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (pages_id, content, font))
        kids.append(page)
    assert add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))) == pages_id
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


LINE = "The quarterly plan for the invented garden club covers seeds, tools and volunteers."
FULL_PAGE = "\n".join([LINE] * 40)       # about 520 words
EXPORT_REPLY = ("Successfully exported 'Garden Plan' to PDF and saved to Drive as 'Garden Plan.pdf' "
                "(ID: 1AbCdEfGhIjKlMnOpQrStUvWxYz012345, 134,471 bytes). PDF: https://drive.google.com/file/d/"
                "1AbCdEfGhIjKlMnOpQrStUvWxYz012345/view | Original: https://docs.google.com/document/d/9Zz/edit")
PDF_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"


def one_line_pdf(n=78):
    return make_pdf([LINE] * n)


def two_page_pdf():
    return make_pdf([FULL_PAGE, FULL_PAGE])


@pytest.fixture(autouse=True)
def _clean():
    madedocs._RUNS.clear()
    yield
    madedocs._RUNS.clear()


def _export(rid=5001, server="marlow-drive"):
    return madedocs.note_result(rid, f"mcp__{server}__export_doc_to_pdf",
                                {"document_id": "9Zz", "user_google_email": "owner@example.com"}, EXPORT_REPLY)


def _stub_download(monkeypatch, pdf):
    calls = []

    async def fake(tool, args):
        calls.append((tool, dict(args)))
        return ("File downloaded successfully!\nFile: Garden Plan.pdf\nFile ID: x\nSize: 1 KB\n"
                "MIME Type: application/pdf\n\nBase64:\n" + base64.b64encode(pdf).decode())
    monkeypatch.setattr(madedocs, "_call_connection", fake)
    return calls


# -- A1: units ---------------------------------------------------------------------------------

@pytest.mark.parametrize("server", ["marlow-drive", "cobalt-google", "lakeside-drive", "brightpath-google", "a-new-google"])
def test_line_spacing_as_a_percent_is_refused_on_every_google_connection(server):
    ops = [{"type": "update_paragraph_style", "start_index": 1, "end_index": 5575, "line_spacing": 100}]
    why = docunits.refusal(f"mcp__{server}__batch_update_doc", {"document_id": "d", "operations": ops})
    assert why and "multiple of single spacing" in why and "pass 1" in why
    assert docunits.refusal(f"mcp__{server}__update_paragraph_style", {"line_spacing": 100})


@pytest.mark.parametrize("value", [1, 1.15, 1.5, 2, "1.5"])
def test_real_line_spacings_pass(value):
    ops = [{"type": "update_paragraph_style", "start_index": 1, "end_index": 9, "line_spacing": value}]
    assert docunits.refusal("mcp__marlow-drive__batch_update_doc", {"operations": ops}) == ""
    assert docunits.refusal("mcp__marlow-drive__update_paragraph_style", {"line_spacing": value}) == ""


def test_page_size_margins_and_indents_in_a_wrong_unit_are_refused_and_points_pass():
    tool = "mcp__marlow-drive__batch_update_doc"
    assert docunits.refusal(tool, {"operations": [{"type": "update_document_style", "page_width": 8.5}]})
    assert docunits.refusal(tool, {"operations": [{"type": "update_document_style", "margin_left": 1440}]})
    assert docunits.refusal(tool, {"operations": [{"type": "update_paragraph_style", "indent_start": 720,
                                                  "start_index": 1, "end_index": 2}]})
    ok = [{"type": "update_document_style", "page_width": 612, "page_height": 792, "margin_left": 72},
          {"type": "update_paragraph_style", "start_index": 1, "end_index": 2, "indent_first_line": 36,
           "space_below": 12}, {"type": "format_text", "start_index": 1, "end_index": 2, "font_size": 12}]
    assert docunits.refusal(tool, {"operations": ok}) == ""


def test_other_tools_with_the_same_argument_are_left_alone():
    assert docunits.refusal("mcp__other__format_slide", {"line_spacing": 100}) == ""
    assert docunits.refusal("Read", {"line_spacing": 100}) == ""


def test_the_permission_hook_refuses_the_bad_number_before_it_runs():
    req = types.SimpleNamespace(id=7, status={}, schedule_id=None, chat_id="owner", scopes=[], mode="telegram",
                                sender="telegram:1", prompt="", original_message="", summary="")
    name = "mcp__marlow-drive__batch_update_doc"
    bad = {"document_id": "d", "operations": [{"type": "update_paragraph_style", "start_index": 1,
                                               "end_index": 9, "line_spacing": 100}]}
    decision, reason, kind = permhook.decide(req, name, bad, [name], from_owner=True, protected=[], manager=None,
                                             confirm_sends=False, owner_handle=lambda *a: True)
    assert (decision, kind) == ("deny", "units") and "multiple of single spacing" in reason
    good = {"document_id": "d", "operations": [{"type": "update_paragraph_style", "start_index": 1,
                                                "end_index": 9, "line_spacing": 1.5}]}
    decision, _reason, kind = permhook.decide(req, name, good, [name], from_owner=True, protected=[], manager=None,
                                              confirm_sends=False, owner_handle=lambda *a: True)
    assert kind != "units"


def test_the_unit_words_reach_the_tool_purposes_of_every_google_connection():
    from inkbox_claude.gate import scopes
    keys = [k for k in scopes.TOOL_PURPOSE if docunits.is_docs_tool(k)]
    assert keys and all("multiple of single spacing" in scopes.TOOL_PURPOSE[k] for k in keys)
    assert madedocs.LOOK_TOOL in scopes.TOOL_PURPOSE


# -- A2: what was made is recorded -----------------------------------------------------------------

def test_an_export_is_recorded_with_its_pdf_id_and_connection():
    rec = _export()
    assert rec["file_id"] == PDF_ID and rec["server"] == "marlow-drive" and rec["kind"] == "pdf"
    assert rec["email"] == "owner@example.com" and rec["name"] == "Garden Plan.pdf"
    assert [r["file_id"] for r in madedocs.made(5001)] == [PDF_ID]


def test_a_failed_export_and_ordinary_tools_record_nothing():
    assert madedocs.note_result(5002, "mcp__marlow-drive__export_doc_to_pdf", {}, "Error: Could not access document") is None
    assert madedocs.note_result(5002, "mcp__marlow-drive__get_doc_content", {}, "text") is None
    assert madedocs.note_result(5002, "mcp__host__send_message", {}, "Sent") is None
    assert madedocs.made(5002) == []


def test_a_created_doc_is_recorded_and_an_edit_after_the_look_means_looking_again():
    rec = madedocs.note_result(5003, "mcp__lakeside-drive__create_doc", {"title": "Club Notes"},
                               "Created Google Doc 'Club Notes' (ID: 1QwErTyUiOpAsDfGhJkLzXcVbNm9876)."
                               " Link: https://docs.google.com/document/d/1QwErTyUiOpAsDfGhJkLzXcVbNm9876/edit")
    assert rec["kind"] == "doc" and rec["file_id"] == "1QwErTyUiOpAsDfGhJkLzXcVbNm9876"
    rec["look"], rec["looked"] = {"pages": 1}, 1.0
    madedocs.note_result(5003, "mcp__lakeside-drive__batch_update_doc",
                         {"document_id": "1QwErTyUiOpAsDfGhJkLzXcVbNm9876", "operations": []}, "Done")
    assert madedocs.made(5003)[0]["look"] is None


def test_makes_documents_only_for_runs_holding_a_making_tool():
    assert madedocs.makes_documents(["mcp__marlow-drive__export_doc_to_pdf"])
    assert madedocs.makes_documents(["mcp__any-google__create_doc"])
    assert not madedocs.makes_documents(["mcp__marlow-drive__get_doc_content", "mcp__host__send_message"])
    assert not madedocs.makes_documents([])


# -- A2: looking at it --------------------------------------------------------------------------

def test_the_reader_measures_a_one_line_per_page_pdf():
    m = madedocs.measure(one_line_pdf())
    assert m["pages"] == 78 and m["sparse_flag"] and len(m["sparse"]) == 76
    m2 = madedocs.measure(two_page_pdf())
    assert m2["pages"] == 2 and not m2["sparse_flag"] and not m2["blank"] and m2["words"][0] > 300


def test_a_blank_page_is_found():
    m = madedocs.measure(make_pdf([FULL_PAGE, "", FULL_PAGE]))
    assert m["blank"] == [2]


def test_the_file_reader_text_is_unchanged_for_a_pdf():
    from inkbox_claude import chatfiles
    reader = chatfiles._file_reader()
    data = make_pdf(["first page words", "second page words"])
    assert reader.file_text("x.pdf", data) == "\n\n".join(reader.pdf_page_texts(data))
    assert len(reader.pdf_page_images(data)) == 2 and len(reader.pdf_page_images(data, pages=[2], scale=0.5)) == 1


def test_look_reads_the_made_file_through_its_own_connection_and_shows_pages(monkeypatch):
    _export()
    calls = _stub_download(monkeypatch, one_line_pdf())
    req = types.SimpleNamespace(id=5001)
    text, images = asyncio.run(madedocs.look({"file_id": PDF_ID, "page_limit": 2}, req))
    assert calls[0][0] == "mcp__marlow-drive__get_drive_file_download_url"
    assert calls[0][1]["file_id"] == PDF_ID and calls[0][1]["user_google_email"] == "owner@example.com"
    assert "78 pages" in text and "nearly blank" in text and "over the 2-page limit" in text
    assert 1 <= len(images) <= madedocs.MAX_IMAGES and all(img[:2] == b"\xff\xd8" for img in images)


def test_look_reads_only_what_this_task_made(monkeypatch):
    calls = _stub_download(monkeypatch, two_page_pdf())
    text, images = asyncio.run(madedocs.look({"file_id": "someone-elses-file"}, types.SimpleNamespace(id=5004)))
    assert "has not made a document" in text and not images and not calls
    _export(rid=5004)
    text, images = asyncio.run(madedocs.look({"file_id": "someone-elses-file"}, types.SimpleNamespace(id=5004)))
    assert "No document this task made has that id" in text and not calls


def test_look_falls_back_to_the_saved_path_on_an_older_server(monkeypatch, tmp_path):
    _export(rid=5005)
    path = tmp_path / "Garden Plan.pdf"
    path.write_bytes(two_page_pdf())
    replies = []

    async def fake(tool, args):
        replies.append(dict(args))
        if "return_base64" in args:
            return "Error: unexpected keyword argument 'return_base64'"
        return f"File downloaded successfully!\n\nSaved to: {path}\n"
    monkeypatch.setattr(madedocs, "_call_connection", fake)
    monkeypatch.setattr(madedocs.os.path, "expanduser", lambda p: str(tmp_path) if p == "~" else p)
    text, _ = asyncio.run(madedocs.look({"file_id": PDF_ID}, types.SimpleNamespace(id=5005)))
    assert "2 pages" in text and len(replies) == 2


# -- A2: what may be said about it -----------------------------------------------------------------

REPORTED = ("It's a PDF now, built to her stated spec: single spaced, 12 pt. Runs just under two pages, inside her "
            "1.5 to 2 page limit.")


def test_a_message_about_a_document_not_looked_at_is_sent_back_once():
    _export(rid=5006)
    why = madedocs.check_message(5006, REPORTED)
    assert why.startswith("Not sent") and PDF_ID in why and "look_at_made_file" in why
    assert madedocs.check_message(5006, REPORTED) == ""      # once: a second send goes through


def test_the_78_page_pdf_is_never_reported_as_two_pages(monkeypatch):
    _export(rid=5007)
    _stub_download(monkeypatch, one_line_pdf())
    asyncio.run(madedocs.look({"file_id": PDF_ID}, types.SimpleNamespace(id=5007)))
    for _ in range(3):
        why = madedocs.check_message(5007, REPORTED, "should be in pdf format, 1.5 to 2 pages")
        assert why.startswith("Not sent") and "78 pages" in why and "2 page" in why


def test_saying_what_is_wrong_always_goes_through(monkeypatch):
    _export(rid=5008)
    _stub_download(monkeypatch, one_line_pdf())
    asyncio.run(madedocs.look({"file_id": PDF_ID}, types.SimpleNamespace(id=5008)))
    for text in ("The export came out as 78 pages, fixing it.",
                 "The PDF came out as a 78-page file with one line per page; redoing the spacing to fit two pages."):
        assert madedocs.check_message(5008, text, "1.5 to 2 pages") == ""


def test_a_good_document_described_truly_goes_through(monkeypatch):
    _export(rid=5009)
    _stub_download(monkeypatch, two_page_pdf())
    asyncio.run(madedocs.look({"file_id": PDF_ID}, types.SimpleNamespace(id=5009)))
    assert madedocs.check_message(5009, REPORTED, "1.5 to 2 pages") == ""
    assert madedocs.check_message(5009, "Here is the PDF: https://drive.google.com/file/d/x/view") == ""


def test_over_the_requested_limit_must_be_said(monkeypatch):
    _export(rid=5010)
    _stub_download(monkeypatch, make_pdf([FULL_PAGE, FULL_PAGE, FULL_PAGE]))
    asyncio.run(madedocs.look({"file_id": PDF_ID}, types.SimpleNamespace(id=5010)))
    why = madedocs.check_message(5010, "Here is the PDF.", "a two page memo please")
    assert why.startswith("Not sent") and "over the 2-page limit" in why
    assert madedocs.check_message(5010, "Here is the PDF. It is 3 pages, one over the limit.", "a two page memo") == ""


def test_nothing_changes_for_a_request_that_made_no_document():
    for text in (REPORTED, "On it.", "Here is the PDF you sent me, two pages."):
        assert madedocs.check_message(5011, text, "two pages") == ""
    assert madedocs.made(5011) == []


def test_a_message_not_about_the_document_is_not_held(monkeypatch):
    _export(rid=5012)
    assert madedocs.check_message(5012, "On it, back shortly.") == ""


def test_page_claims():
    assert madedocs.page_claims("Runs just under two pages") == [(2.0, 2.0)]
    assert madedocs.page_claims("inside her 1.5 to 2 page limit") == [(1.5, 2.0)]
    assert madedocs.page_claims("a 10-page deck") == [(10.0, 10.0)]
    assert madedocs.page_claims("see page 3 of the rubric") == []
    assert madedocs.page_claims("someone paged me") == []


def test_send_message_refuses_an_unlooked_document_and_then_the_measured_lie(monkeypatch):
    sent = []

    async def fake_send(target, text, mode, meta, **kw):
        sent.append(text)
        return {"id": "x"}

    store = types.SimpleNamespace(add_message=lambda *a, **k: None, task_event=lambda *a, **k: None,
                                  responses_to=lambda _id: [])
    mgr = types.SimpleNamespace(send=fake_send, store=store, _outbox_enabled=lambda: False)
    req = types.SimpleNamespace(id=5013, status={}, schedule_id=None, inbound_id=3, chat_id="owner", task_id=None,
                                original_message="pdf please, 1.5 to 2 pages")
    dest = {"target": "tg:42", "mode": "telegram", "meta": {"telegram_chat_id": "42"}, "record": "owner",
            "who": "Robin", "owner": True, "requester": True}
    monkeypatch.setattr(outcomes, "enabled", lambda: True)
    monkeypatch.setattr(outcomes, "resolve", lambda *a, **k: dest)
    monkeypatch.setattr(outcomes, "_task_id", lambda *a: None)
    from inkbox_claude.gate import ownerroute
    monkeypatch.setattr(ownerroute, "targets", lambda m: {})
    _export(rid=5013)
    out = asyncio.run(outcomes.send_message({"to": "requester", "text": REPORTED}, mgr, req))
    assert out.startswith("Not sent") and "look_at_made_file" in out and not sent
    _stub_download(monkeypatch, one_line_pdf())
    asyncio.run(madedocs.look({"file_id": PDF_ID}, req))
    out = asyncio.run(outcomes.send_message({"to": "requester", "text": REPORTED}, mgr, req))
    assert out.startswith("Not sent") and "78 pages" in out and not sent
    honest = "The PDF came out as 78 pages with one line on each; fixing the spacing now."
    out = asyncio.run(outcomes.send_message({"to": "requester", "text": honest}, mgr, req))
    assert out.startswith("Sent") and sent == [honest]


def test_the_end_of_the_run_reads_the_closing_turn_from_the_transcript(tmp_path):
    import json
    rows = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "x", "input": {}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Runs just under two pages."}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "STATUS: OK"}]}}]
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows))
    assert madedocs.last_assistant_text(str(path)) == "Runs just under two pages.\nSTATUS: OK"
    assert madedocs.last_assistant_text(str(tmp_path / "missing.jsonl")) == ""


def test_a_prepared_run_may_look_at_what_it_made():
    req = types.SimpleNamespace(id=8, status={"prepare": {"item": {}}}, schedule_id=None, chat_id="owner", scopes=[],
                                mode="telegram", sender="telegram:1", prompt="", original_message="", summary="")
    decision, _reason, _kind = permhook.decide(req, madedocs.LOOK_TOOL, {"file_id": "x"}, [madedocs.LOOK_TOOL],
                                               from_owner=True, protected=[], manager=None, confirm_sends=False,
                                               owner_handle=lambda *a: True)
    assert decision == "allow"
