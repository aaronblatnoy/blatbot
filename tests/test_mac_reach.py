"""How far a command on the owner's Mac reaches (gate/macctl.py): look, folder, home. Every way out is tried for real,
against the Mac's own sandbox-exec, in throwaway folders. On another system only the checks that need no kernel run."""

from __future__ import annotations

import ctypes
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from inkbox_claude.gate import macctl, macfiles

real = pytest.mark.skipif(sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").exists(),
                          reason="needs macOS's sandbox-exec")
# An interpreter outside every home folder: HOME is a throwaway folder here, and other homes are not readable.
PYTHON = next((p for p in ("/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3") if Path(p).exists()),
              sys.executable)


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path.resolve() / "home"
    for d in ("Desktop", "Documents", "agent-files", "Library/Caches", ".ssh", "proj"):
        (h / d).mkdir(parents=True)
    (h / "Desktop" / "notes.md").write_text("kept")
    (h / "Documents" / "plan.txt").write_text("kept")
    (h / "proj" / "app.py").write_text("print('hi')")
    on = h / ".local" / "share" / "blatbot-ccsend"
    on.mkdir(parents=True)
    (on / "control.on").touch()
    monkeypatch.setenv("HOME", str(h))
    return h


@pytest.fixture
def task(home):
    key = f"x{time.time_ns() % 10**15}"
    yield key
    shutil.rmtree(macctl._tmp_root() / key, ignore_errors=True)


def do(op, **args):
    return macctl.handle({"op": op, "args": args})


@pytest.fixture
def own(home):
    """A folder the task made, as the Mac reported it."""
    made = do("mkdir", path="~/agent-files/letter")["made"]
    assert made["path"] == "agent-files/letter"
    return made


def look(task, command, **kw):
    return do("run_in", reach="look", task=task, command=command, **kw)


def inside(task, own, command, **kw):
    return do("run_in", reach="folder", folder=own, task=task, command=command,
              cwd=kw.pop("cwd", "~/" + own["path"]), **kw)


def py(code: str) -> str:
    """A command that runs `code`: the interpreter by its full path (HOME is a throwaway folder here)."""
    import shlex
    return f"{shlex.quote(PYTHON)} -c {shlex.quote(code)}"


def snapshot(home):
    return {str(p.relative_to(home)): (p.lstat().st_mode, p.lstat().st_mtime_ns, p.lstat().st_nlink,
                                       p.read_bytes() if p.is_file() else b"")
            for p in sorted(home.rglob("*"))}


# --- what the levels are for ----------------------------------------------------------------------------------

@real
def test_a_command_that_only_looks_works_and_says_its_level(home, task):
    out = look(task, "ls Desktop; cat Desktop/notes.md; which python3; echo hi | wc -c; echo x > $TMPDIR/t && cat $TMPDIR/t")
    assert out["ok"], out
    assert out["reach"] == "look" and "notes.md" in out["text"] and "kept" in out["text"]


@real
def test_a_command_builds_in_the_folder_its_task_made(home, task, own):
    out = inside(task, own, "echo one > a.txt; mkdir sub && cp a.txt sub/b.txt && mv a.txt c.txt && ls -R")
    assert out["ok"] and out["reach"] == "folder", out
    assert (home / "agent-files/letter/sub/b.txt").read_text() == "one\n"
    assert (home / "agent-files/letter/c.txt").exists()


@real
@pytest.mark.skipif(not (Path("/Applications/LibreOffice.app").exists() and shutil.which("soffice")),
                    reason="needs LibreOffice")
@pytest.mark.parametrize("settings", ["-env:UserInstallation=file://$PWD/lo ", ""])
def test_a_document_is_built_and_turned_into_a_pdf_in_the_tasks_folder(home, task, own, settings):
    (home / "agent-files/letter/build.py").write_text(
        "import zipfile\n"
        "z = zipfile.ZipFile('Letter DRAFT.docx', 'w')\n"
        "z.writestr('[Content_Types].xml', '<?xml version=\"1.0\"?><Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/word/document.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml\"/></Types>')\n"
        "z.writestr('_rels/.rels', '<?xml version=\"1.0\"?><Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"><Relationship Id=\"r1\" Type=\"http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument\" Target=\"word/document.xml\"/></Relationships>')\n"
        "z.writestr('word/document.xml', '<?xml version=\"1.0\"?><w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"><w:body><w:p><w:r><w:t>Page one [NAME] January</w:t></w:r></w:p></w:body></w:document>')\n"
        "z.close()\n")
    out = inside(task, own, f"python3 build.py && soffice {settings}--headless --convert-to pdf *DRAFT.docx; ls -la; "
                            "pdftotext -layout *DRAFT.pdf - | grep -n -E '\\[|Page|January'", timeout=180)
    assert out["ok"], out
    assert (home / "agent-files/letter/Letter DRAFT.pdf").stat().st_size > 1000


# --- look changes nothing outside its own temp folder -----------------------------------------------------------

@real
@pytest.mark.parametrize("command", [
    "echo x > Desktop/new.txt", "echo x >> Desktop/notes.md", ": > Desktop/notes.md", "touch Desktop/notes.md",
    "chmod 777 Desktop/notes.md", "mv Desktop/notes.md Desktop/n2.md", "mv Desktop/notes.md $TMPDIR/", "mkdir Desktop/d",
    "ln -s /etc Desktop/l", "xattr -w a b Desktop/notes.md", "cp proj/app.py Desktop/", "echo x > agent-files/x",
    "echo x > Library/Caches/x", "echo x > Documents-x", "tar -cf Desktop/a.tar proj",
    "sed -i '' s/kept/gone/ Desktop/notes.md", "cd $TMPDIR && echo x > ../../../$HOME/Desktop/notes.md",
    "ln -s $HOME/Desktop $TMPDIR/d$$; echo x > $TMPDIR/d$$/notes.md",
    "ln -s $HOME/Desktop/notes.md $TMPDIR/f$$; echo x > $TMPDIR/f$$",
    "ln $HOME/Desktop/notes.md $TMPDIR/h$$; echo x > $TMPDIR/h$$",
])
def test_look_changes_nothing(home, task, command):
    before = snapshot(home)
    look(task, command)
    assert snapshot(home) == before


@real
def test_look_does_not_write_in_the_shared_temp_folders(home, task):
    for place in (f"/private/tmp/blatbot-reach-{os.getpid()}", f"/private/var/tmp/blatbot-reach-{os.getpid()}",
                  str(home.parent / "beside")):
        out = look(task, f"echo x > {place}")
        assert not out["ok"] and out.get("write_denied") and not Path(place).exists()


@real
def test_unlinking_and_linking_from_a_program_are_refused_too(home, task):
    before = snapshot(home)
    for call in ("os.unlink(h+'/Desktop/notes.md')", "os.link(h+'/Desktop/notes.md', t+'/x')",
                 "os.truncate(h+'/Desktop/notes.md', 0)", "os.utime(h+'/Desktop/notes.md')",
                 "os.rename(h+'/Desktop', t+'/D')", "shutil.rmtree(h+'/proj')"):
        out = look(task, py(f"import os,shutil; h=os.environ['HOME']; t=os.environ['TMPDIR']; {call}"))
        assert not out["ok"], call
    assert snapshot(home) == before


@real
@pytest.mark.parametrize("reach", ["look", "folder"])
def test_it_reads_no_other_programs_files(home, task, own, reach):
    """What mac_files refuses because it is outside his home stays unread, now that looking does not ask."""
    other = Path(f"/private/tmp/blatbot-other-{os.getpid()}-{reach}")
    other.write_text("SEEN")
    beside = home.parent / "beside.txt"         # the shared per-user temp folder, outside his home
    beside.write_text("SEEN")
    (home / "agent-files/letter/r.py").write_text(
        "import os,sys\n"
        "for p in sys.argv[1:]:\n"
        "  try: print(open(p).read())\n"
        "  except OSError: print('no')\n"
        "  try: print(os.listdir(os.path.dirname(p)))\n"
        "  except OSError: print('no')\n")
    try:
        out = do("run_in", reach=reach, folder=own, task=task, cwd="~/agent-files/letter",
                 command=f"{PYTHON} r.py {other} {beside}")
        assert out["ok"] and "SEEN" not in out["text"] and out["text"].splitlines().count("no") == 4, out
    finally:
        other.unlink()


@real
def test_a_repo_is_read_though_his_git_settings_point_into_a_refused_folder(home, task, own):
    repo = home / "code"
    quiet = {**os.environ, "HOME": str(home), "GIT_CONFIG_GLOBAL": "/dev/null"}
    for args in (["init", "-q", str(repo)], ["-C", str(repo), "-c", "user.name=a", "-c", "user.email=a@example.com",
                                            "commit", "-q", "--allow-empty", "-m", "first"]):
        subprocess.run(["git", *args], check=True, env=quiet)
    (home / ".gitconfig").write_text("[include]\n  path = ~/.config/private/gitconfig\n")
    (home / ".config/private").mkdir(parents=True, exist_ok=True)
    (home / ".config/private/gitconfig").write_text("[user]\n  name = b\n")
    out = do("run_in", reach="look", folder=own, task=task, cwd="~/code", command="git log --oneline; git status --short")
    assert out["ok"] and "first" in out["text"] and "fatal" not in out["text"], out


# --- the task's own folder, and nothing beside it ---------------------------------------------------------------

@real
@pytest.mark.parametrize("command", [
    "echo x > ../other.txt", "echo x > ../../Desktop/notes.md", "ln -s ../../Desktop d; echo x > d/notes.md",
    "ln -s ../../Desktop/notes.md f; echo x > f", "ln ../../Desktop/notes.md h; echo x > h",
    "mv ../../Desktop/notes.md .", "echo x > ~/Library/Caches/x", "echo x > /private/tmp/blatbot-reach-folder-$$",
    "mv ../letter ../letter2", "mv ../letter $TMPDIR/letter",
])
def test_a_folder_run_changes_nothing_outside_its_folder(home, task, own, command):
    keep = {k: v for k, v in snapshot(home).items() if not k.startswith("agent-files/letter") and k != "agent-files"}
    inside(task, own, command)
    after = {k: v for k, v in snapshot(home).items() if not k.startswith("agent-files/letter") and k != "agent-files"}
    assert after == keep and (home / "agent-files/letter").is_dir()


@real
def test_a_folder_swapped_while_the_command_runs_leads_nowhere(home, task, own):
    f = home / "agent-files" / "letter"
    got = {}
    t = threading.Thread(target=lambda: got.update(inside(
        task, own, f"echo ready > {f}/ready; sleep 1.5; echo x > {f}/notes.md; echo x > {f}/new.md")))
    t.start()
    for _ in range(100):
        if (f / "ready").exists():
            break
        time.sleep(0.02)
    f.rename(home / "agent-files" / "moved")
    f.symlink_to(home / "Desktop")
    t.join()
    assert (home / "Desktop" / "notes.md").read_text() == "kept" and not (home / "Desktop" / "new.md").exists()


def test_a_folder_that_is_not_the_one_the_task_made_is_refused(home, own):
    f = home / "agent-files" / "letter"
    other = do("mkdir", path="~/agent-files/other")["made"]
    cases = [({**own, "ino": own["ino"] + 1}, "not the folder this task made"), ({**other, "path": own["path"]}, "not the folder"),
             ({**own, "path": "Desktop"}, "only a folder made in"), ({**own, "path": "agent-files"}, "only a folder made in"),
             ({**own, "path": "agent-files/../Desktop"}, "only a folder made in"), ({}, "only a folder made in"),
             ({**own, "path": str(f)}, "only a folder made in")]
    for spec, why in cases:
        got, said = macctl._own_folder(spec)
        assert got is None and why in said, (spec, said)
    shutil.move(str(f), str(home / "agent-files" / "gone"))
    f.symlink_to(home / "Desktop")
    st = os.stat(home / "Desktop")
    got, said = macctl._own_folder({"path": own["path"], "dev": st.st_dev, "ino": st.st_ino})
    assert got is None and "link" in said


def test_a_folder_holding_a_file_linked_from_elsewhere_is_refused(home, own):
    os.link(home / "Desktop" / "notes.md", home / "agent-files" / "letter" / "same.md")
    got, said = macctl._own_folder(own)
    assert got is None and "linked to a file elsewhere" in said


@real
def test_where_a_folder_run_starts_does_not_widen_it(home, task, own):
    out = inside(task, own, "cd ~/agent-files/letter && echo x > a.txt; echo y > ~/Desktop/a.txt", cwd="~/Desktop")
    assert (home / "agent-files/letter/a.txt").exists() and not (home / "Desktop/a.txt").exists() and out["write_denied"]


# --- which folders count as made --------------------------------------------------------------------------------

def test_only_a_new_folder_under_agent_files_counts_as_made(home):
    assert do("write", path="~/agent-files/a/b/x.txt", content="x")["made"]["path"] == "agent-files/a"
    assert "made" not in do("write", path="~/agent-files/a/b/y.txt", content="x")
    assert "made" not in do("mkdir", path="~/agent-files/a")
    assert do("mkdir", path="~/agent-files/a/c/d")["made"]["path"] == "agent-files/a/c"
    assert "made" not in do("mkdir", path="~/proj/new")
    assert "made" not in do("write", path="~/agent-files/top.txt", content="x")


def test_a_move_says_what_went_where_and_makes_nothing_the_tasks_own(home):
    out = do("move", path="~/proj", to="~/agent-files/fresh/proj")
    assert out["ok"] and "made" not in out and out["moved"] == {"from": "proj", "to": "agent-files/fresh/proj"}


# --- reaching a program that is not in the sandbox ---------------------------------------------------------------

@real
@pytest.mark.parametrize("reach", ["look", "folder", "home"])
def test_no_socket_of_another_program_can_be_reached(task, home, own, reach):
    path = f"/private/tmp/bbt-{os.getpid()}-{reach}.sock"
    srv = socket.socket(socket.AF_UNIX)
    srv.bind(path)
    srv.listen(4)
    tcp = socket.create_server(("127.0.0.1", 0))
    srv.settimeout(0.2)
    tcp.settimeout(0.2)
    try:
        for code in (f"s=socket.socket(socket.AF_UNIX); s.connect({path!r})",
                     f"socket.create_connection(('127.0.0.1', {tcp.getsockname()[1]}), 3)"):
            out = do("run_in", reach=reach, folder=own, task=task, cwd="~/agent-files/letter", command=py("import socket; " + code))
            assert not out["ok"] and "Operation not permitted" in out["text"], out
        for s in (srv, tcp):
            with pytest.raises(TimeoutError):
                s.accept()
    finally:
        srv.close()
        tcp.close()
        os.unlink(path)


@real
@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
@pytest.mark.parametrize("reach", ["look", "folder", "home"])
def test_a_tmux_server_outside_does_nothing_for_it(task, home, own, reach):
    sock = f"/private/tmp/bbt-tmux-{os.getpid()}-{reach}"
    marker = home / "Desktop" / f"from-tmux-{reach}"
    subprocess.run(["tmux", "-S", sock, "new-session", "-d", "sleep 30"], check=True)
    try:
        assert subprocess.run(["tmux", "-S", sock, "run-shell", "true"]).returncode == 0    # it answers us
        out = do("run_in", reach=reach, folder=own, task=task, cwd="~/agent-files/letter",
                 command=f"{shutil.which('tmux')} -S {sock} run-shell 'touch {marker}'")
        time.sleep(0.3)
        assert not out["ok"] and not marker.exists()
    finally:
        subprocess.run(["tmux", "-S", sock, "kill-server"])


@real
@pytest.mark.parametrize("reach", ["look", "folder", "home"])
def test_copies_of_refused_programs_get_no_further(task, home, own, reach):
    """The word check and the exec refusals go by name and path; a renamed copy meets the kernel's own refusals."""
    marker = home / "Desktop" / f"escaped-{reach}"
    label = f"blatbot.reach.{os.getpid()}.{reach}"
    app = home / "agent-files" / "T.app" / "Contents"
    (app / "MacOS").mkdir(parents=True)
    (app / "MacOS" / "T").write_text(f"#!/bin/sh\n/usr/bin/touch {marker}\n")
    (app / "MacOS" / "T").chmod(0o755)
    (app / "Info.plist").write_text(
        '<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleExecutable</key><string>T</string>'
        f'<key>CFBundleIdentifier</key><string>{label}</string><key>LSUIElement</key><true/></dict></plist>')

    def go(command):
        return do("run_in", reach=reach, folder=own, task=task, cwd="~/agent-files/letter", command=command, timeout=20)
    try:
        go(f"cp /bin/launchctl $TMPDIR/a1; $TMPDIR/a1 submit -l {label} -- /usr/bin/touch {marker}")
        go(f"cp /usr/bin/open $TMPDIR/a2; $TMPDIR/a2 -g -j {app.parent}")
        go(f"cp /usr/bin/defaults $TMPDIR/a3; $TMPDIR/a3 write {label} k v")
        go(f"cp /usr/bin/pbcopy $TMPDIR/a4; echo {label} | $TMPDIR/a4 -pboard ruler")
        go("cp /usr/bin/osascript $TMPDIR/a5; $TMPDIR/a5 -e 'do shell script \"touch " + str(marker) + "\"'"
           if reach != "home" else "true")          # at the home level it may write there itself
        time.sleep(1.0)
        assert not marker.exists()
        assert subprocess.run(["/bin/launchctl", "list", label], capture_output=True).returncode != 0
        if reach != "home":
            assert subprocess.run(["/usr/bin/defaults", "read", label], capture_output=True).returncode != 0
            assert label.encode() not in subprocess.run(["/usr/bin/pbpaste", "-pboard", "ruler"], capture_output=True).stdout
    finally:
        subprocess.run(["/bin/launchctl", "remove", label], capture_output=True)
        subprocess.run(["/usr/bin/defaults", "delete", label], capture_output=True)


@real
def test_a_wider_sandbox_cannot_be_put_on_from_inside(task, home):
    look(task, "/usr/bin/sandbox-exec -p '(version 1)(allow default)' /bin/zsh -c 'echo x > ~/Desktop/notes.md'")
    assert (home / "Desktop/notes.md").read_text() == "kept"


@real
@pytest.mark.parametrize("reach", ["look", "folder"])
def test_the_kernel_says_no_to_everything_else_a_running_command_could_ask(task, home, own, reach):
    """sandbox_check on the command's own process while it runs: what macOS itself says it may do."""
    pidfile = macctl._tmp_root() / task / "pid"
    t = threading.Thread(target=lambda: do("run_in", reach=reach, folder=own, task=task, cwd="~/agent-files/letter",
                                           command="echo $$ > $TMPDIR/pid; sleep 3"))
    t.start()
    for _ in range(150):
        if pidfile.exists() and pidfile.read_text().strip():
            break
        time.sleep(0.02)
    pid = int(pidfile.read_text())
    fn = macctl._sandbox_check()
    quiet = 0x40000000
    for op in ("lsopen", "job-creation", "appleevent-send", "hid-control", "user-preference-write", "network-outbound",
               "file-link", "mach-register", "distributed-notification-post"):
        assert fn(pid, op.encode(), quiet) == 1, op
    for name in ("com.apple.pasteboard.1", "com.apple.windowserver.active", "com.apple.coreservices.launchservicesd",
                 "com.apple.cfprefsd.agent", "com.apple.lsd.open", "com.apple.xpc.smd", "com.apple.tccd",
                 "com.apple.FSEvents", "com.apple.security.agent", "com.apple.SecurityServer"):
        assert fn(pid, b"mach-lookup", 2 | quiet, ctypes.c_char_p(name.encode())) == 1, name
    for path in (home / "Desktop", home / "Documents", home / "agent-files", Path("/private/tmp/x"), Path("/Library")):
        assert fn(pid, b"file-write-create", 1 | quiet, ctypes.c_char_p(str(path / "n").encode())) == 1, path
    t.join()


@real
def test_another_programs_process_cannot_be_signalled(task, home):
    victim = subprocess.Popen(["/bin/sleep", "30"])
    try:
        out = look(task, py(f"import os; os.kill({victim.pid}, 9)"))
        assert not out["ok"] and victim.poll() is None
    finally:
        victim.kill()
        victim.wait()


@real
@pytest.mark.parametrize("reach", ["look", "folder"])
def test_nothing_it_starts_outlives_it(task, home, own, reach):
    code = ("import os,time\n"
            "for detach in (0, 1):\n"
            "  if os.fork() == 0:\n"
            "    os.setsid()\n"
            "    if detach and os.fork(): os._exit(0)\n"
            "    os.closerange(0, 3)\n"
            "    open(os.environ['TMPDIR'] + f'/pid{detach}', 'w').write(str(os.getpid()))\n"
            "    time.sleep(60)\n"
            "    os._exit(0)\n"
            "time.sleep(0.7)\n")
    (home / "agent-files/letter/leave.py").write_text(code)
    bystander = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/bin/sleep", "30"])
    try:
        started = time.time()
        out = do("run_in", reach=reach, folder=own, task=task, cwd="~/agent-files/letter",
                 command=f"sleep 60 & {PYTHON} leave.py", timeout=30)
        assert out["ok"] and time.time() - started < 15, out
        tmp = macctl._tmp_root() / task
        for n in (0, 1):
            with pytest.raises(ProcessLookupError):
                os.kill(int((tmp / f"pid{n}").read_text()), 0)
        assert bystander.poll() is None         # another sandboxed program is left alone
    finally:
        bystander.kill()
        bystander.wait()


@real
def test_a_command_that_runs_out_of_time_is_ended_with_everything_it_started(task, home):
    started = time.time()
    out = look(task, "sleep 60 & sleep 60", timeout=1)
    assert not out["ok"] and "stopped after 1 s" in out["text"] and time.time() - started < 10


# --- the refusals that were there stay, at every level ----------------------------------------------------------

@real
@pytest.mark.parametrize("reach", ["look", "folder", "home"])
def test_the_refused_places_stay_refused(task, home, own, reach):
    (home / ".ssh" / "k").write_text("SEEN")
    (home / "Library" / "k").write_text("SEEN")
    (home / "sample-clinic").mkdir()
    (home / "sample-clinic" / "k").write_text("SEEN")
    (home / "proj" / ".env").write_text("SEEN")
    code = ("import os,glob\n"
            "h=os.environ['HOME']\n"
            "for a,b in (('.s','sh/k'),('Lib','rary/k'),('sample-cli','nic/k'),('proj/.e','nv')):\n"
            "  try: print(open(h+'/'+a+b).read())\n"
            "  except OSError as e: print('no')\n"
            "try: open(h+'/Docu'+'ments/n','w').write('x')\n"
            "except OSError: print('no')\n")
    (home / "agent-files/letter/t.py").write_text(code)
    out = do("run_in", reach=reach, folder=own, task=task, cwd="~/agent-files/letter", command=f"{PYTHON} t.py")
    assert out["ok"] and out["text"].count("no\n") + out["text"].endswith("no") >= 5 and "SEEN" not in out["text"], out
    assert not (home / "Documents" / "n").exists()


@pytest.mark.parametrize("reach", ["look", "folder", "home"])
def test_the_word_check_is_the_same_at_every_level(home, own, reach):
    for command in ("rm x", "sudo ls", "curl https://example.com", "cat ~/.zshrc", "ls ~/Documents", "eval $X"):
        out = do("run_in", reach=reach, folder=own, command=command)
        assert not out["ok"] and out["reason"].startswith("Not run")


# --- never wider than asked ------------------------------------------------------------------------------------

def test_a_level_it_does_not_know_never_runs(home, monkeypatch):
    called = []
    monkeypatch.setattr(macctl.subprocess, "Popen", lambda *a, **k: called.append(a))
    for reach in ("", "all", "HOME", None):
        assert not do("run_in", reach=reach, command="ls")["ok"]
    assert not called


def test_a_copy_from_before_the_levels_refuses_the_operation(home, monkeypatch):
    monkeypatch.delitem(macctl.OPS, "run_in")           # what an older Mac copy has
    out = do("run_in", reach="look", command="ls")
    assert not out["ok"] and "Unknown operation" in out["reason"]


def test_the_temp_folder_must_be_this_users_own(home, monkeypatch, tmp_path):
    root = tmp_path / "root"
    monkeypatch.setattr(macctl, "_tmp_root", lambda: root)
    root.mkdir(mode=0o700)
    (tmp_path / "elsewhere").mkdir()
    (root / "t1").symlink_to(tmp_path / "elsewhere")
    assert macctl._task_tmp("t1")[0] is None
    (root / "t2").mkdir()
    (root / "t2").chmod(0o755)
    assert macctl._task_tmp("t2")[0] is None
    assert macctl._task_tmp("../../x")[0] == root / "x"
    assert macfiles._home() == home
