"""File worker tests use a fake executor and files inside the test directory only."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from inkbox_claude.gate import devwork, workers


@pytest.fixture
def worker_home(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_DEV_DIR", str(tmp_path / "devwork"))
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(workers, "available", lambda: True)
    monkeypatch.setattr(workers, "unavailable_reason", lambda: "test dependency unavailable")
    monkeypatch.setattr(workers.settings, "get", lambda name, default=None: {
        "WORKERS_MAX": 2, "WORKER_TIMEOUT_S": 3600,
    }.get(name, default))
    return tmp_path / "devwork"


def test_prepare_records_id_and_copies_only_allowed_inputs(worker_home, tmp_path):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    source = downloads / "instructions.txt"
    source.write_text("Create an illustrated guide.")
    result = workers.prepare("Make the guide", [source], allowed_roots=[downloads])
    assert result.state == "pending"
    assert workers.get(result.id).as_dict() == result.as_dict()
    directory = worker_home / "work" / result.id
    assert (directory / "in" / "001-instructions.txt").read_text() == source.read_text()
    assert (directory / "out").is_dir()
    # The worker can write its directory, but not its durable state beside it.
    assert (directory.parent / f"{result.id}.json").exists()
    assert not (directory / "state.json").exists()


@pytest.mark.parametrize("variant", ["outside", "file_link", "directory_link", "hard_link", "directory", "fifo"])
def test_reject_unsafe_inputs(worker_home, tmp_path, variant):
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    source = downloads / "brief.txt"
    source.write_text("A short brief")
    if variant == "outside":
        source = tmp_path / "outside.txt"
        source.write_text("Outside content")
    elif variant == "file_link":
        link = downloads / "link.txt"
        link.symlink_to(source)
        source = link
    elif variant == "directory_link":
        nested = downloads / "nested"
        nested.mkdir()
        (nested / "data.txt").write_text("Data")
        (downloads / "alias").symlink_to(nested, target_is_directory=True)
        source = downloads / "alias" / "data.txt"
    elif variant == "hard_link":
        os.link(source, downloads / "alias.txt")
    elif variant == "directory":
        source = downloads
    elif variant == "fifo":
        source = downloads / "pipe"
        os.mkfifo(source)
    result = workers.prepare("Use the input", [source], allowed_roots=[downloads])
    assert result.state == "failed"
    assert not result.files
    assert workers.get(result.id).error


def test_input_requires_explicit_roots(worker_home, tmp_path):
    source = tmp_path / "data.txt"
    source.write_text("Data")
    assert workers.prepare("Read the input", [source]).state == "failed"


def test_ids_cannot_traverse_or_reuse(worker_home):
    with pytest.raises(ValueError, match="id"):
        workers.prepare("A task", work_id="../escape")
    workers.prepare("A task", work_id="safe-task")
    with pytest.raises(FileExistsError):
        workers.prepare("Another task", work_id="safe-task")


def test_symlink_worker_storage_is_refused(worker_home, tmp_path):
    worker_home.mkdir()
    (worker_home / "work").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="symlink"):
        workers.prepare("A task")


@pytest.mark.asyncio
async def test_start_uses_prepared_id_and_validates_files(worker_home, monkeypatch):
    commands = []

    async def fake_run(command, *, cwd, timeout):
        commands.append(command)
        assert timeout == 3600
        (Path(cwd) / "out" / "guide.pdf").write_bytes(b"example file")
        return 0, json.dumps({"result": "Finished the work.\nCreated the illustrated guide."}), ""

    monkeypatch.setattr(devwork, "_run", fake_run)
    pending = workers.prepare("Make an illustrated guide")
    result = await workers.start(work_id=pending.id)
    assert result.ok and result.state == "done"
    assert result.files == [str(worker_home / "work" / pending.id / "out" / "guide.pdf")]
    assert result.summary == "Created the illustrated guide."
    assert workers.get(result.id).as_dict() == result.as_dict()
    command = commands[0]
    assert "--dangerously-skip-permissions" not in command
    assert command[command.index("--permission-mode") + 1] == "dontAsk"
    assert command[command.index("--setting-sources") + 1] == ""
    assert command[command.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    assert command[command.index("--ro-bind") + 1:command.index("--ro-bind") + 3] == ["/", "/"]
    assert "--die-with-parent" in command and "--unshare-pid" in command
    config = json.loads(command[command.index("--settings") + 1])
    assert config["disableAllHooks"] is True
    assert config["sandbox"]["allowUnsandboxedCommands"] is False
    assert config["sandbox"]["failIfUnavailable"] is True
    assert config["sandbox"]["network"]["allowedDomains"] == []
    config_dir = worker_home / "work" / pending.id / ".worker-claude"
    assert str(config_dir) in command
    assert json.loads((config_dir / ".claude.json").read_text()) == {"hasCompletedOnboarding": True}
    assert (config_dir / "skills").resolve() == Path.home() / ".claude" / "skills"
    prompt = command[command.index("-p") + 1]
    for fragment in ("Make an illustrated guide", "out/", "visual-deck then declaudify-ppt", "rubric-grade", "docvenv/bin/python"):
        assert fragment in prompt
    # Repeated calls for a completed id do not launch another process.
    assert (await workers.start(work_id=result.id)).ok
    assert len(commands) == 1


@pytest.mark.asyncio
async def test_private_cli_state_keeps_credentials_readonly_and_resolved_python_readable(worker_home, monkeypatch, tmp_path):
    credential = Path.home() / ".claude" / ".credentials.json"
    credential.write_text("{}")
    # A document venv can link to an interpreter elsewhere under the user's home.
    interpreter = Path.home() / "python-installation" / "bin" / "python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("not executed")
    venv_python = worker_home / "docvenv" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(interpreter)

    async def fake_run(command, *, cwd, timeout):
        config_dir = Path(cwd) / ".worker-claude"
        index = command.index(str(credential))
        assert command[index - 1] == "--ro-bind"
        assert command[index + 1] == str(config_dir / ".credentials.json")
        # Placeholder has no credential contents; bubblewrap supplies a readonly mount.
        assert (config_dir / ".credentials.json").read_text() == ""
        config = json.loads(command[command.index("--settings") + 1])
        assert str(interpreter.parent.parent) in config["sandbox"]["filesystem"]["allowRead"]
        assert str(config_dir) in config["sandbox"]["filesystem"]["denyRead"]
        assert f"Read(/{config_dir}/**)" in config["permissions"]["deny"]
        (Path(cwd) / "out" / "result.txt").write_text("Complete")
        return 0, "Created a file", ""

    monkeypatch.setattr(devwork, "_run", fake_run)
    assert (await workers.start("Create a file")).ok
    assert credential.read_text() == "{}"


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["empty", "failed_exit", "timeout", "json_error", "symlink", "directory_link", "hardlink", "fifo", "out_link"])
async def test_failed_or_unsafe_outputs_are_not_delivered(worker_home, monkeypatch, variant):
    async def fake_run(command, *, cwd, timeout):
        out = Path(cwd) / "out"
        if variant == "failed_exit":
            (out / "unfinished.txt").write_text("Not complete")
            return 1, "", "Process failed"
        if variant == "timeout":
            return 124, "", "timed out after 3600s"
        if variant == "json_error":
            (out / "unfinished.txt").write_text("Not complete")
            return 0, json.dumps({"is_error": True, "result": "No remaining budget"}), ""
        if variant == "symlink":
            (out / "alias.txt").symlink_to(Path(cwd) / "in" / "missing")
        elif variant == "directory_link":
            (out / "alias").symlink_to(Path(cwd) / "in", target_is_directory=True)
        elif variant == "hardlink":
            target = Path(cwd) / "elsewhere.txt"
            target.write_text("Unvalidated")
            os.link(target, out / "alias.txt")
        elif variant == "fifo":
            os.mkfifo(out / "pipe")
        elif variant == "out_link":
            out.rmdir()
            out.symlink_to(Path(cwd) / "in", target_is_directory=True)
        return 0, json.dumps({"result": "I wrote a file."}), ""

    monkeypatch.setattr(devwork, "_run", fake_run)
    result = await workers.start("Produce a finished file")
    assert result.state == "failed" and not result.ok and not result.files
    assert workers.get(result.id).state == "failed"
    assert result.error
    if variant == "empty":
        assert "no finished files" in result.error
    if variant == "timeout":
        assert "timed out" in result.error


@pytest.mark.asyncio
async def test_extra_starts_queue_and_slots_recover_after_failure(worker_home, monkeypatch):
    release = asyncio.Event()
    two_started = asyncio.Event()
    active = 0
    peak = 0
    launched = []

    async def fake_run(command, *, cwd, timeout):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        launched.append(Path(cwd).name)
        launch_index = len(launched)
        if active == 2:
            two_started.set()
        await release.wait()
        active -= 1
        if launch_index == 1:
            return 1, "", "Could not create the file"
        (Path(cwd) / "out" / "deliverable.txt").write_text("Complete")
        return 0, "Created the deliverable.", ""

    monkeypatch.setattr(devwork, "_run", fake_run)
    pending = [workers.prepare(f"Task {index}") for index in range(3)]
    tasks = [asyncio.create_task(workers.start(work_id=row.id)) for row in pending]
    await asyncio.wait_for(two_started.wait(), timeout=2)
    assert len(launched) == 2
    assert workers.get(pending[2].id).state == "pending"
    release.set()
    results = await asyncio.gather(*tasks)
    assert peak == 2 and len(launched) == 3
    assert [row.state for row in results] == ["failed", "done", "done"]


@pytest.mark.asyncio
async def test_timeout_uses_console_setting_and_shared_parser(worker_home, monkeypatch):
    monkeypatch.setattr(workers.settings, "get", lambda name, default=None: 17 if name == "WORKER_TIMEOUT_S" else 1)
    calls = []
    shared_timeout = devwork._timeout

    def capture_timeout(*args, **kwargs):
        calls.append((args, kwargs))
        return shared_timeout(*args, **kwargs)

    async def fake_run(command, *, cwd, timeout):
        assert timeout == 17
        return 124, "", "timed out after 17s"

    monkeypatch.setattr(devwork, "_timeout", capture_timeout)
    monkeypatch.setattr(devwork, "_run", fake_run)
    result = await workers.start("Finish the file")
    assert result.state == "failed"
    assert calls == [(("WORKER_TIMEOUT_S", 3600), {"value": 17})]


@pytest.mark.asyncio
async def test_nested_regular_deliverables_are_collected(worker_home, monkeypatch):
    async def fake_run(command, *, cwd, timeout):
        out = Path(cwd) / "out" / "resources"
        out.mkdir()
        (out / "worksheet.txt").write_text("Worksheet")
        return 0, "Created the worksheet.", ""

    monkeypatch.setattr(devwork, "_run", fake_run)
    result = await workers.start("Create a worksheet")
    assert result.ok and result.files[0].endswith("/out/resources/worksheet.txt")


@pytest.mark.asyncio
async def test_cancelled_run_persists_failure_and_frees_slot(worker_home, monkeypatch):
    running = asyncio.Event()

    async def fake_run(command, *, cwd, timeout):
        running.set()
        await asyncio.Future()

    monkeypatch.setattr(devwork, "_run", fake_run)
    pending = workers.prepare("Make a file")
    task = asyncio.create_task(workers.start(work_id=pending.id))
    await asyncio.wait_for(running.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert workers.get(pending.id).state == "failed"
    assert pending.id not in workers._active
    assert workers._queues[asyncio.get_running_loop()].running == 0


@pytest.mark.asyncio
async def test_shared_executor_cancellation_kills_and_reaps_process(monkeypatch):
    communicating = asyncio.Event()
    killed = []

    class FakeProcess:
        waited = False

        async def communicate(self):
            communicating.set()
            await asyncio.Future()

        async def wait(self):
            self.waited = True

    process = FakeProcess()

    async def fake_create(*args, **kwargs):
        assert kwargs["start_new_session"] is True
        return process

    monkeypatch.setattr(devwork.asyncio, "create_subprocess_exec", fake_create)
    monkeypatch.setattr(devwork, "_kill", lambda proc: killed.append(proc))
    task = asyncio.create_task(devwork._run(["fake-process"]))
    await asyncio.wait_for(communicating.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert killed == [process] and process.waited


@pytest.mark.asyncio
async def test_shared_executor_timeout_kills_and_reaps_process(monkeypatch):
    killed = []

    class FakeProcess:
        waited = False

        async def communicate(self):
            await asyncio.Future()

        async def wait(self):
            self.waited = True

    process = FakeProcess()

    async def fake_create(*args, **kwargs):
        return process

    monkeypatch.setattr(devwork.asyncio, "create_subprocess_exec", fake_create)
    monkeypatch.setattr(devwork, "_kill", lambda proc: killed.append(proc))
    code, out, error = await devwork._run(["fake-process"], timeout=0.001)
    assert code == 124 and not out and "timed out" in error
    assert killed == [process] and process.waited


def test_restart_recovers_pending_and_running_once(worker_home):
    queued = workers.prepare("Queued task")
    running = workers.prepare("Running task")
    row = workers._read(running.id)
    row["state"] = "running"
    workers._save(row)
    done = workers.prepare("Finished task")
    row = workers._read(done.id)
    row["state"] = "done"
    workers._save(row)
    recovered = workers.recover_interrupted()
    assert {row.id for row in recovered} == {queued.id, running.id}
    assert all(row.state == "failed" and "restarted" in row.error for row in recovered)
    assert workers.get(done.id).state == "done"
    assert workers.recover_interrupted() == []


def test_missing_dependencies_disable_worker_without_processes(tmp_path, monkeypatch):
    monkeypatch.setenv("GATE_DEV_DIR", str(tmp_path / "devwork"))
    monkeypatch.setattr(workers.sys, "platform", "linux")
    monkeypatch.setattr(devwork, "_bin", lambda name: name)
    executables = {"claude", "bwrap", "socat"}
    monkeypatch.setattr(workers.shutil, "which", lambda name: name if name in executables else None)
    assert not workers.available() and "document Python" in workers.unavailable_reason()
    python = tmp_path / "devwork" / "docvenv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("not executed")
    python.chmod(0o700)
    assert workers.available()
    for name in ("claude", "bwrap", "socat"):
        executables.remove(name)
        assert not workers.available() and name in workers.unavailable_reason()
        executables.add(name)
    monkeypatch.setattr(workers.sys, "platform", "darwin")
    assert not workers.available() and "Linux" in workers.unavailable_reason()


@pytest.mark.asyncio
async def test_missing_runtime_returns_durable_failure_without_launch(worker_home, monkeypatch):
    monkeypatch.setattr(workers, "available", lambda: False)

    async def must_not_run(*args, **kwargs):
        pytest.fail("Unavailable workers cannot launch a process")

    monkeypatch.setattr(devwork, "_run", must_not_run)
    result = await workers.start("Create a file")
    assert result.state == "failed" and result.error == "test dependency unavailable"
    assert workers.get(result.id).error == result.error
