"""The card contract cannot be bypassed by new code (gate/cardcontract.py).

Only the renderer builds a card: no other module builds an inline keyboard, uses the card marks, writes the
keyboard onto an Outbox row, or calls a Telegram send or edit with buttons without handing over the card's data.
A module that does fails this test, so it cannot be merged.

Two modules this work may not change read the marks or the stored keyboard to strip or record them (they never
build a card); they are named here, each for what it reads.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "inkbox_claude"

# The renderer, the transport that enforces it, and the module that defines the marks.
OWNERS = {"gate/cardcontract.py", "telegram.py", "gate/ownertext.py"}
# Readers only: they strip the marks from stored text (episodes) or list a stored message's buttons (convrecord).
READERS = {"gate/episodes.py": {"marks"}, "gate/convrecord.py": {"keyboard"},
           # the replay's stand-in for the Bot API records the keyboards the transport handed it
           "gate/replay/sandbox.py": {"keyboard"}}

MARKS = {"BOLD", "ITALIC", "BLOCK", "QUOTE_START", "QUOTE_END", "CARD_FULL", "TRIGGER", "EMAIL", "CARD_MARKS", "_HIDDEN"}
KEYBOARD_WORDS = {"callback_data", "inline_keyboard", "telegram_buttons", "reply_markup"}
SENDS = {"send_message", "send_photo", "send_video", "edit_message", "edit_caption", "edit_buttons"}
RAW_METHODS = ("sendMessage", "editMessage", "sendPhoto", "sendVideo", "sendMediaGroup")


def _docstrings(tree: ast.AST) -> set:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                out.add(id(body[0].value))
    return out


def problems_in(rel: str, source: str) -> list:
    tree = ast.parse(source)
    docs = _docstrings(tree)
    allowed = READERS.get(rel, set())
    out = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, ast.Attribute) and node.attr in MARKS and "marks" not in allowed:
            base = node.value
            name = getattr(base, "id", "") or getattr(base, "attr", "")
            if name in ("telegram", "tg", "_tg", "ownertext", "telegram_", "t") or rel.startswith("gate/"):
                out.append(f"{rel}:{line} uses the card mark {node.attr}")
        if isinstance(node, ast.ImportFrom) and any(a.name in MARKS for a in node.names) and "marks" not in allowed:
            out.append(f"{rel}:{line} imports a card mark")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            text = node.value
            if any(w in text for w in KEYBOARD_WORDS) and "keyboard" not in allowed:
                out.append(f"{rel}:{line} builds or reads a keyboard by hand ({text[:30]!r})")
            if any("" <= c <= "" for c in text) and "marks" not in allowed:
                out.append(f"{rel}:{line} writes a private-use card mark")
            if text.startswith(RAW_METHODS):
                out.append(f"{rel}:{line} calls the Telegram API itself ({text})")
        if isinstance(node, ast.Call):
            fn = node.func
            name = getattr(fn, "attr", "") or getattr(fn, "id", "")
            base = getattr(getattr(fn, "value", None), "id", "")
            if name in SENDS and base in ("telegram", "tg", "_tg"):
                kws = {k.arg for k in node.keywords}
                empty = [k for k in node.keywords if k.arg == "buttons" and isinstance(k.value, (ast.List, ast.Constant))
                         and not getattr(k.value, "elts", None) and not getattr(k.value, "value", None)]
                if empty and len(empty) == len([k for k in node.keywords if k.arg == "buttons"]):
                    kws.discard("buttons")
                has_buttons = "buttons" in kws or (name in ("send_message", "edit_caption") and len(node.args) >= 3) \
                    or (name in ("edit_message",) and len(node.args) >= 4) or (name == "edit_buttons" and len(node.args) >= 3)
                if has_buttons and "card" not in kws:
                    out.append(f"{rel}:{line} sends buttons with {name} without the card's data")
            if isinstance(fn, ast.Name) and fn.id == "dict":
                for k in node.keywords:
                    if k.arg in KEYBOARD_WORDS and "keyboard" not in allowed:
                        out.append(f"{rel}:{line} writes a keyboard by hand")
    return out


def test_no_module_but_the_renderer_builds_a_card():
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel in OWNERS or "/__pycache__/" in rel:
            continue
        found += problems_in(rel, path.read_text())
    assert not found, "\n".join(found)


def test_the_guard_catches_each_way_around_the_contract():
    """Each way of building a card outside the renderer is caught (so the guard itself cannot silently rot)."""
    cases = {
        "keyboard": 'meta = {"telegram_buttons": [[{"text": "Go", "callback_data": "x"}]]}',
        "keyword keyboard": 'meta = dict(telegram_buttons=rows)',
        "bold mark": 'from .. import telegram\nhead = telegram.BOLD[0] + "x" + telegram.BOLD[1]',
        "trigger mark": 'from . import ownertext\nline = ownertext.TRIGGER + "x"',
        "raw mark": 'head = "\\ue003x\\ue004"',
        "send with buttons": 'await telegram.send_message(chat, text, buttons=rows)',
        "edit with buttons": 'await telegram.edit_message(chat, mid, text, rows)',
        "raw api": 'await telegram._call("sendMessage", payload)',
    }
    for what, code in cases.items():
        assert problems_in("gate/newmodule.py", code), what
    # What the renderer hands out is fine.
    ok = ('from . import cardcontract\nr = cardcontract.render(card)\n'
          'await telegram.send_message(chat, r.text, buttons=r.keyboard, card=card)\n'
          'cardcontract.put(meta, r)')
    assert problems_in("gate/newmodule.py", ok) == []
