"""The console's approvals ledger: every answered ask and every proof review, newest first. Names are made up."""
from inkbox_claude.console import approvalsledger
from inkbox_claude.gate.store import Store


def test_the_ledger_lists_every_answered_ask_newest_first(tmp_path):
    store = Store(str(tmp_path / "g.db"))
    t = store.create_task("Send the notes to Dana")

    def ask(summary):
        return store.create_request(chat_id="tg:1", sender="owner", sender_name="Owner", mode="telegram", subject="",
                                    original_message=summary, summary=summary, scopes=[], prompt="p", state="done",
                                    task_id=t["id"])
    a, b, c = ask("Send the notes to Dana"), ask("Delete the old drafts"), ask("Book the room")
    store.task_event(t["id"], "approved", "The owner confirmed the change: Send the notes to Dana", request_id=a.id)
    store.task_event(t["id"], "rejected", "Declined: Delete the old drafts", request_id=b.id)
    store.task_event(t["id"], "expired", "Expired after 24h with no answer: Book the room", request_id=c.id)
    store.task_event(t["id"], "inbound", "not an approval", chat_id="tg:1")
    rows = approvalsledger.ledger(store)["rows"]
    assert [(r["what"], r["verdict"], r["title"], r["surface"]) for r in rows] == [
        ("Ask", "Expired", "Book the room", "Telegram"), ("Ask", "Declined", "Delete the old drafts", "Telegram"),
        ("Ask", "Approved", "Send the notes to Dana", "Telegram")]
    assert len(approvalsledger.ledger(store, limit=1)["rows"]) == 1
    assert not any(str(v).isdigit() for r in rows for k, v in r.items() if k in ("title", "said"))


def test_proof_reviews_are_in_the_ledger_with_their_words(tmp_path, monkeypatch):
    store = Store(str(tmp_path / "g.db"))
    from inkbox_claude.gate import proofreview
    monkeypatch.setattr(proofreview, "items", lambda s: [
        {"id": "p1", "caption": "The new Approvals page", "at": 100.0, "reviews": [
            {"verdict": "comment", "words": "Make the rows shorter.", "at": 200.0},
            {"verdict": "approve", "words": "", "at": 300.0}]}])
    rows = approvalsledger.ledger(store)["rows"]
    assert [(r["what"], r["verdict"], r["said"]) for r in rows] == [
        ("Proof", "Approved", ""), ("Proof", "Commented", "Make the rows shorter.")]
