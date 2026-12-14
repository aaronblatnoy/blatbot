"""A run's branch in a repo that has a branch named `blatbot` (this bot's own repo): git cannot hold `blatbot`
and `blatbot/dev-...` side by side, so every code change there failed with "a working copy could not be made"
(2026-12-12). Real git in a temp folder, no network."""

import asyncio
import os
import subprocess
from unittest.mock import AsyncMock

from inkbox_claude.gate import codework, devwork, reporesolve


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@example.com", "HOME": str(cwd), "PATH": os.environ["PATH"]})


def _mirror(tmp_path, monkeypatch, default):
    """A repo on "GitHub" whose default branch is `default`, already copied to the server's repos folder."""
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-q", "-b", default, cwd=seed)
    (seed / "README.md").write_text("hello\n")
    _git("add", "-A", cwd=seed)
    _git("commit", "-q", "-m", "first", cwd=seed)
    _git("clone", "-q", "--bare", str(seed), str(remote), cwd=tmp_path)
    base = tmp_path / "devwork"
    (base / "repos").mkdir(parents=True)
    _git("clone", "-q", str(remote), str(base / "repos" / "acme__thing"), cwd=tmp_path)
    monkeypatch.setenv("GATE_DEV_DIR", str(base))
    monkeypatch.setattr(reporesolve, "exists", AsyncMock(return_value=True))
    return base / "repos" / "acme__thing"


def test_a_repo_with_a_branch_named_blatbot_still_gets_a_working_copy(tmp_path, monkeypatch):
    mirror = _mirror(tmp_path, monkeypatch, "blatbot")
    ask = devwork.DevAsk(owner="acme", name="thing", task="change it", text="change it")
    _, wt, branch, default = asyncio.run(devwork._prepare(ask, "20261212-044448-r1161"))
    assert default == "blatbot" and branch == "blatbot-dev-20261212-044448-r1161"
    assert (wt / "README.md").read_text() == "hello\n"
    _git("push", "-q", "-u", "origin", branch, cwd=wt)                      # and the remote takes it
    # the old name is what git refuses there
    refused = subprocess.run(["git", "branch", "blatbot/dev-x"], cwd=str(mirror), capture_output=True, text=True)
    assert refused.returncode != 0 and "blatbot" in refused.stderr


def test_every_other_repo_keeps_the_usual_branch_name(tmp_path, monkeypatch):
    _mirror(tmp_path, monkeypatch, "main")
    ask = devwork.DevAsk(owner="acme", name="thing", task="change it", text="change it")
    _, wt, branch, default = asyncio.run(devwork._prepare(ask, "20261212-041215-r1159"))
    assert default == "main" and branch == "blatbot/dev-20261212-041215-r1159" and wt.is_dir()


def test_a_remote_only_blatbot_branch_counts_too(tmp_path, monkeypatch):
    """The push would be refused by the remote even when the server's copy has no local `blatbot`."""
    mirror = _mirror(tmp_path, monkeypatch, "blatbot")
    _git("checkout", "-q", "--detach", cwd=mirror)
    _git("branch", "-D", "blatbot", cwd=mirror)
    assert asyncio.run(devwork._new_branch(mirror, "r1")) == "blatbot-dev-r1"


def test_a_restart_finds_the_open_pr_under_either_name(monkeypatch):
    asked = []

    async def open_pr(slug, branch):
        asked.append(branch)
        return {"url": "https://github.com/acme/thing/pull/7"} if branch == "blatbot-dev-r9" else {}
    monkeypatch.setattr(codework, "_open_pr", open_pr)
    assert devwork.branch_names("r9") == ["blatbot/dev-r9", "blatbot-dev-r9"]

    async def find():
        for name in devwork.branch_names("r9"):
            if await codework._open_pr("acme/thing", name):
                return name
    assert asyncio.run(find()) == "blatbot-dev-r9" and asked == ["blatbot/dev-r9", "blatbot-dev-r9"]
