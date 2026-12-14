"""The private folder: what belongs to the owner is read from outside the repository, by key."""

import logging

from inkbox_claude import instance


def test_a_value_comes_from_the_private_file(tmp_path, monkeypatch):
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "greeter.yaml").write_text("team: Acme\nplaces: [north, south]\n", encoding="utf-8")
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    instance.reset_private()
    try:
        assert instance.private("greeter", "team", "a team") == "Acme"
        assert instance.private("greeter", "places", []) == ["north", "south"]
    finally:
        instance.reset_private()


def test_the_neutral_default_when_there_is_no_private_file(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    instance.reset_private()
    try:
        with caplog.at_level(logging.WARNING):
            assert instance.private("greeter", "team", "a team") == "a team"
        assert not caplog.records
    finally:
        instance.reset_private()


def test_a_missing_key_in_an_existing_file_is_logged_once(tmp_path, monkeypatch, caplog):
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "greeter.yaml").write_text("team: Acme\n", encoding="utf-8")
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    instance.reset_private()
    try:
        with caplog.at_level(logging.WARNING):
            assert instance.private("greeter", "motto", "") == ""
            assert instance.private("greeter", "motto", "") == ""
        assert len([r for r in caplog.records if "motto" in r.getMessage()]) == 1
    finally:
        instance.reset_private()


def test_the_private_folder_follows_the_state_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("GATE_INSTANCE_DIR", raising=False)
    monkeypatch.setenv("INKBOX_CLAUDE_HOME", str(tmp_path))
    assert instance.instance_dir() == tmp_path / "instance"


def test_the_audit_names_what_a_private_folder_lacks(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    assert instance.audit()[0] == []                       # no private folder at all: nothing is lacking
    (tmp_path / "private").mkdir()
    monkeypatch.setattr(instance, "asked_for", lambda: {"greeter": ["motto", "team"], "porter": ["door"]})
    (tmp_path / "private" / "greeter.yaml").write_text("team: Acme\n", encoding="utf-8")
    lines, folder = instance.audit()
    assert folder == str(tmp_path / "private")
    assert lines == ["greeter.yaml lacks motto", "porter.yaml is missing (1 values: door)"]
    (tmp_path / "private" / "greeter.yaml").write_text("team: Acme\nmotto: onward\n", encoding="utf-8")
    (tmp_path / "private" / "porter.yaml").write_text("door: north\n", encoding="utf-8")
    assert instance.audit()[0] == []


def test_the_audit_reads_what_the_code_asks_for():
    asked = instance.asked_for()
    assert all(isinstance(k, list) and k == sorted(k) for k in asked.values())
