"""instance.json: the private values in one file, read in place of the per-module YAML files."""

import hashlib
import json
import logging
import os
import shutil
import stat
from pathlib import Path

import pytest
import yaml

from inkbox_claude import instance

FIXTURE = Path(__file__).parent / "fixtures" / "instance"

GREETER = """\
team: Acme
motto: "onward, ünïcode ✓"
places: [north, south]
count: 3
ratio: 0.25
enabled: true
disabled: false
nothing: null
nested:
  door: {north: 1, south: [a, b]}
  flags: [true, 1, 1.0, "1"]
"""


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(instance, "_RECHECK_S", 0.0)
    instance.reset_private()
    yield
    instance.reset_private()


def _folder(tmp_path, monkeypatch, files=None):
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    (tmp_path / "private").mkdir(exist_ok=True)
    for name, text in (files or {"greeter": GREETER, "porter": "door: north\n"}).items():
        (tmp_path / "private" / f"{name}.yaml").write_text(text, encoding="utf-8")
    instance.reset_private()
    return tmp_path


def _write_json(tmp_path, private=None, **extra):
    doc = {"format": "blatbot/1", "private": private if private is not None else {}}
    doc.update(extra)
    path = tmp_path / "instance.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _bump(path, seconds=5):
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 1_000_000_000))


def _tree(folder):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.glob("*.yaml"))}


def test_values_read_from_json_equal_those_read_from_yaml_for_every_type(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch)
    from_yaml = {k: instance.private("greeter", k, "DEFAULT") for k in yaml.safe_load(GREETER)}
    assert instance.main(["to-json", "--write"]) == 0
    instance.reset_private()
    assert instance.source() == "json"
    for key, expected in from_yaml.items():
        got = instance.private("greeter", key, "DEFAULT")
        assert instance._same(got, expected), key
    assert instance.private("porter", "door", "") == "north"
    assert instance.private("greeter", "nested", None)["flags"] == [True, 1, 1.0, "1"]


def test_json_file_has_the_agreed_shape(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch)
    assert instance.main(["to-json", "--write"]) == 0
    text = (tmp_path / "instance.json").read_text(encoding="utf-8")
    doc = json.loads(text)
    assert list(doc) == ["format", "private"] and doc["format"] == "blatbot/1"
    assert list(doc["private"]) == ["greeter", "porter"]
    assert list(doc["private"]["greeter"]) == sorted(doc["private"]["greeter"])
    assert text.startswith('{\n  "format": "blatbot/1",\n  "private": {\n    "greeter": {\n')
    assert "ünïcode ✓" in text and text.endswith("}\n")


def test_when_instance_json_exists_no_yaml_file_is_read(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"greeter": "team: FromYaml\n"})
    _write_json(tmp_path, {"greeter": {"team": "FromJson"}})

    def boom(*a, **k):
        raise AssertionError("a YAML file was read")
    monkeypatch.setattr(yaml, "safe_load", boom)
    assert instance.private("greeter", "team", "") == "FromJson"
    assert instance.private("porter", "door", "neutral") == "neutral"      # not in the JSON: the default, not a YAML file
    assert instance.private("greeter", "motto", "neutral") == "neutral"


def test_a_missing_key_in_a_json_module_is_logged_once(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    _write_json(tmp_path, {"greeter": {"team": "Acme"}})
    with caplog.at_level(logging.WARNING):
        assert instance.private("greeter", "motto", "") == ""
        assert instance.private("greeter", "motto", "") == ""
        assert instance.private("other", "x", "") == ""            # a module the file does not hold: silent, as with YAML
    assert len([r for r in caplog.records if "motto" in r.getMessage()]) == 1
    assert not [r for r in caplog.records if "other" in r.getMessage()]


def test_without_instance_json_the_yaml_files_work_as_before(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch)
    assert instance.source() == "yaml"
    assert instance.private("greeter", "team", "") == "Acme"
    assert instance.private("porter", "door", "") == "north"


FAULTS = {
    "not json": ("{ this is not json", "cannot be parsed"),
    "not an object": ("[1, 2]", "is not a JSON object"),
    "no format": ('{"private": {"greeter": {"team": "J"}}}', "format"),
    "wrong format": ('{"format": "blatbot/9", "private": {"greeter": {"team": "J"}}}', "format"),
    "private not a map": ('{"format": "blatbot/1", "private": [1]}', "not a map"),
    "private missing": ('{"format": "blatbot/1"}', "not a map"),
    "module not a map": ('{"format": "blatbot/1", "private": {"greeter": "oops"}}', "private.greeter"),
}


@pytest.mark.parametrize("name", sorted(FAULTS))
def test_a_faulty_file_is_logged_and_the_yaml_files_stay_in_use(name, tmp_path, monkeypatch, caplog):
    _folder(tmp_path, monkeypatch)
    monkeypatch.setattr(instance, "asked_for", lambda: {"greeter": ["team"]})
    text, words = FAULTS[name]
    (tmp_path / "instance.json").write_text(text, encoding="utf-8")
    with caplog.at_level(logging.INFO):
        assert instance.private("greeter", "team", "NEUTRAL") == "Acme"        # the real value, never the neutral default
        assert instance.private("greeter", "team", "NEUTRAL") == "Acme"
        instance.log_audit()
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1, [r.getMessage() for r in caplog.records]
    assert words in errors[0].getMessage() and "YAML files" in errors[0].getMessage()
    assert "private folder" in caplog.text and "YAML files" in caplog.text     # the audit names the source in use
    assert instance.source() == "yaml"


def test_a_file_that_is_not_utf8_is_a_fault_too(tmp_path, monkeypatch, caplog):
    _folder(tmp_path, monkeypatch)
    (tmp_path / "instance.json").write_bytes(b'{"format": "\xff"}')
    with caplog.at_level(logging.ERROR):
        assert instance.private("greeter", "team", "NEUTRAL") == "Acme"
    assert "UTF-8" in caplog.text


def test_unknown_top_level_keys_are_ignored(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    _write_json(tmp_path, {"greeter": {"team": "Acme"}}, people={"x": 1}, settings=[1, 2])
    with caplog.at_level(logging.ERROR):
        assert instance.private("greeter", "team", "") == "Acme"
    assert not caplog.records


def test_a_changed_file_takes_effect_without_a_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    path = _write_json(tmp_path, {"greeter": {"team": "One"}})
    assert instance.private("greeter", "team", "") == "One"
    _write_json(tmp_path, {"greeter": {"team": "Two"}})
    _bump(path)
    assert instance.private("greeter", "team", "") == "Two"


def test_the_file_is_looked_at_most_once_a_second(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    monkeypatch.setattr(instance, "_RECHECK_S", 1.0)
    now = [100.0]
    monkeypatch.setattr(instance, "_clock", lambda: now[0])
    path = _write_json(tmp_path, {"greeter": {"team": "One"}})
    assert instance.private("greeter", "team", "") == "One"
    _write_json(tmp_path, {"greeter": {"team": "Two"}})
    _bump(path)
    now[0] += 0.5
    assert instance.private("greeter", "team", "") == "One"          # too soon to look again
    now[0] += 0.6
    assert instance.private("greeter", "team", "") == "Two"


def test_a_faulty_change_keeps_the_last_good_content_and_logs_once(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(tmp_path))
    path = _write_json(tmp_path, {"greeter": {"team": "One"}})
    assert instance.private("greeter", "team", "") == "One"
    path.write_text("{ broken", encoding="utf-8")
    _bump(path)
    with caplog.at_level(logging.ERROR):
        for _ in range(4):
            assert instance.private("greeter", "team", "") == "One"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and "last good content" in errors[0].getMessage()
    _write_json(tmp_path, {"greeter": {"team": "Three"}})              # fixed again: picked up
    _bump(path, 10)
    assert instance.private("greeter", "team", "") == "Three"


def test_a_file_that_appears_or_goes_while_running_switches_the_source(tmp_path, monkeypatch):
    _folder(tmp_path, monkeypatch, {"greeter": "team: FromYaml\n"})
    assert instance.private("greeter", "team", "") == "FromYaml"
    path = _write_json(tmp_path, {"greeter": {"team": "FromJson"}})
    assert instance.private("greeter", "team", "") == "FromJson"
    path.unlink()
    assert instance.private("greeter", "team", "") == "FromYaml"       # switching back needs no restart


def test_to_json_without_write_writes_nothing_and_prints_no_values(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch)
    before = _tree(tmp_path / "private")
    assert instance.main(["to-json"]) == 0
    out = capsys.readouterr().out
    assert "2 modules" in out and str(tmp_path / "instance.json") in out
    assert "Acme" not in out and "north" not in out
    assert not (tmp_path / "instance.json").exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["private"]
    assert _tree(tmp_path / "private") == before


def test_to_json_write_is_owner_only_makes_a_backup_and_keeps_the_yaml(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch)
    before = _tree(tmp_path / "private")
    assert instance.main(["to-json", "--write"]) == 0
    path = tmp_path / "instance.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(tmp_path.glob("instance.json.bak-*"))                # nothing to copy the first time
    first = path.read_text(encoding="utf-8")
    path.chmod(0o644)
    (tmp_path / "private" / "porter.yaml").write_text("door: south\n", encoding="utf-8")
    before = _tree(tmp_path / "private")
    assert instance.main(["to-json", "--write"]) == 0
    backups = list(tmp_path.glob("instance.json.bak-*"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == first
    assert stat.S_IMODE(backups[0].stat().st_mode) == 0o600
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))["private"]["porter"] == {"door": "south"}
    assert _tree(tmp_path / "private") == before                         # the YAML files are never changed
    assert not list(tmp_path.glob("instance.json.tmp-*"))
    assert "identical" in capsys.readouterr().out


def test_to_json_refuses_a_value_json_cannot_hold_unchanged(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch, {"greeter": "team: Acme\nsince: 2026-12-16\nweird: .nan\n", "bad": "a: [1\n"})
    assert instance.main(["to-json", "--write"]) == 1
    out = capsys.readouterr().out
    assert "greeter.yaml since" in out and "greeter.yaml weird" in out and "bad.yaml cannot be read" in out
    assert "Acme" not in out and "nothing written" in out
    assert not (tmp_path / "instance.json").exists()


def test_check_passes_on_a_converted_folder(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch)
    monkeypatch.setattr(instance, "asked_for", lambda: {"greeter": ["team", "places"], "porter": ["door"]})
    assert instance.main(["to-json", "--write"]) == 0
    capsys.readouterr()
    assert instance.main(["check"]) == 0
    assert "identical" in capsys.readouterr().out


def test_check_fails_without_printing_values_when_one_differs(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch)
    monkeypatch.setattr(instance, "asked_for", lambda: {"greeter": ["team"], "porter": ["door"]})
    assert instance.main(["to-json", "--write"]) == 0
    path = tmp_path / "instance.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["private"]["greeter"]["team"] = "SENTINEL-DIFFERENT"
    doc["private"]["greeter"]["count"] = True                              # 3 is not true
    del doc["private"]["porter"]["door"]
    doc["private"]["porter"]["extra"] = "SENTINEL-EXTRA"
    path.write_text(json.dumps(doc), encoding="utf-8")
    capsys.readouterr()
    assert instance.main(["check"]) == 1
    out = capsys.readouterr().out
    for named in ("greeter team", "greeter count", "porter door", "porter extra"):
        assert named in out, out
    for value in ("SENTINEL", "Acme", "north", "onward"):
        assert value not in out


def test_check_fails_when_a_value_the_code_asks_for_is_missing(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch)
    monkeypatch.setattr(instance, "asked_for", lambda: {"greeter": ["team", "absent_key"]})
    assert instance.main(["to-json", "--write"]) == 0
    capsys.readouterr()
    assert instance.main(["check"]) == 1
    assert "absent_key" in capsys.readouterr().out


def test_check_fails_on_a_missing_or_faulty_file(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch)
    assert instance.main(["check"]) == 1
    (tmp_path / "instance.json").write_text("nope", encoding="utf-8")
    capsys.readouterr()
    assert instance.main(["check"]) == 1
    assert "cannot be parsed" in capsys.readouterr().out


def test_a_command_never_prints_a_private_value(tmp_path, monkeypatch, capsys):
    _folder(tmp_path, monkeypatch)
    for argv in (["to-json"], ["to-json", "--write"], ["check"], []):
        instance.main(argv)
    out = capsys.readouterr().out
    assert "Acme" not in out and "north" not in out
    with pytest.raises(SystemExit):
        instance.main(["get", "greeter", "team"])                           # there is no such command


def test_the_audit_names_the_source(tmp_path, monkeypatch, caplog):
    _folder(tmp_path, monkeypatch)
    monkeypatch.setattr(instance, "asked_for", lambda: {"greeter": ["team", "motto"], "porter": ["door", "gone"]})
    with caplog.at_level(logging.INFO):
        instance.log_audit()
    assert any("YAML files" in r.getMessage() and "porter.yaml lacks gone" in r.getMessage() for r in caplog.records)
    caplog.clear()
    assert instance.main(["to-json", "--write"]) == 0
    instance.reset_private()
    with caplog.at_level(logging.INFO):
        lines, where = instance.audit()
        instance.log_audit()
    assert where == str(tmp_path / "instance.json")
    assert lines == ["private.porter lacks gone"]
    assert any("instance.json" in r.getMessage() and "private.porter lacks gone" in r.getMessage()
               for r in caplog.records if r.levelno == logging.ERROR)
    monkeypatch.setattr(instance, "asked_for", lambda: {"greeter": ["team"], "porter": ["door"]})
    caplog.clear()
    with caplog.at_level(logging.INFO):
        instance.log_audit()
    assert any("instance.json" in r.getMessage() and "holds every value" in r.getMessage() for r in caplog.records)


def test_a_whole_instance_folder_converts_to_identical_values(tmp_path, monkeypatch, capsys):
    """The made-up instance kept for tests: every module and key reads the same from either file."""
    folder = tmp_path / "inst"
    shutil.copytree(FIXTURE / "private", folder / "private")
    monkeypatch.setenv("GATE_INSTANCE_DIR", str(folder))
    instance.reset_private()
    document, skipped, problems = instance.build_document(folder / "private")
    assert not problems
    yaml_map, _s, _u = instance.read_yaml_modules(folder / "private")
    assert instance.diff_sources(document["private"], yaml_map) == []
    assert instance.main(["to-json", "--write"]) in (0, 1)                  # the made-up folder lacks some asked-for keys
    out = capsys.readouterr().out
    assert "differ" not in out and "only in" not in out
    sample = next(iter(document["private"].items()))
    module, values = sample
    instance.reset_private()
    for key, value in values.items():
        assert instance._same(instance.private(module, key, "DEFAULT"), value)
