"""Every command refuses while the project root is off its default branch (E-2684 P18)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from endless import root_branch

pytestmark = pytest.mark.root_branch_check


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, check=True)


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    _git(root, "config", "commit.gpgsign", "false")
    (root / ".endless").mkdir()
    (root / ".endless" / "keep").write_text("")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _endless(cwd, *args):
    bindir = Path(sys.executable).parent
    env = {**os.environ, "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run([str(bindir / "endless"), *args], cwd=str(cwd),
                          capture_output=True, text=True, env=env)


def test_on_default_branch_is_not_off(project):
    assert root_branch.off_default(project) is None


def test_switched_root_is_off(project):
    _git(project, "switch", "-q", "-c", "feature")
    off = root_branch.off_default(project)
    assert off is not None
    assert (off.root, off.current, off.default) == (project.resolve(), "feature", "main")


def test_detached_root_is_off(project):
    _git(project, "switch", "-q", "--detach")
    off = root_branch.off_default(project)
    assert off is not None and off.current_label == "a detached HEAD"


def test_worktree_reports_its_root(project, tmp_path):
    wt = tmp_path / "wt"
    _git(project, "worktree", "add", "-q", "-b", "task/1", str(wt))
    assert root_branch.off_default(wt) is None
    _git(project, "switch", "-q", "-c", "feature")
    off = root_branch.off_default(wt)
    assert off is not None and off.current == "feature"


def test_not_an_endless_project(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    _git(plain, "init", "-q", "-b", "main")
    _git(plain, "commit", "-q", "--allow-empty", "-m", "init")
    _git(plain, "switch", "-q", "-c", "feature")
    assert root_branch.off_default(plain) is None
    assert root_branch.off_default(tmp_path) is None


def test_command_refuses_off_default_and_changes_nothing(project):
    _git(project, "switch", "-q", "-c", "feature")
    before = _git(project, "status", "--porcelain").stdout
    res = _endless(project, "guide")
    assert res.returncode != 0
    assert "is on feature, not its default branch main" in res.stderr
    assert "switch main" in res.stderr
    assert _git(project, "status", "--porcelain").stdout == before
    assert _git(project, "branch", "--show-current").stdout.strip() == "feature"


def test_command_runs_on_default(project):
    res = _endless(project, "guide")
    assert "not its default branch" not in res.stderr


def test_help_and_git_hook_still_run_off_default(project):
    _git(project, "switch", "-q", "-c", "feature")
    assert _endless(project, "guide", "--help").returncode == 0
    msg = project / "msg"
    msg.write_text("subject\n")
    res = _endless(project, "git-hook", "commit-msg", str(msg))
    assert res.returncode == 0
    assert "not its default branch" not in res.stderr


# --- The post-checkout warning (P20) ---------------------------------------

@pytest.fixture
def hooked_project(project, monkeypatch):
    from endless import git_hook
    bindir = Path(sys.executable).parent
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    out = git_hook.setup(project, "none", interactive=False, lefthook_file="local")
    assert out.set_up
    return project


def _switch(cwd, *args):
    return subprocess.run(["git", "switch", *args], cwd=str(cwd),
                          capture_output=True, text=True, check=True)


def test_setup_installs_post_checkout(hooked_project):
    from endless import git_hook
    hook = git_hook.inspect(hooked_project).hook_file("post-checkout")
    assert "endless git-hook post-checkout" in hook.read_text()


def test_post_checkout_warns_when_root_leaves_default(hooked_project):
    res = _switch(hooked_project, "-c", "feature")
    assert "is now on feature, not its default branch main" in res.stderr


def test_post_checkout_silent_back_on_default(hooked_project):
    _switch(hooked_project, "-c", "feature")
    res = _switch(hooked_project, "main")
    assert "not its default branch" not in res.stderr


def test_post_checkout_silent_in_a_worktree(hooked_project, tmp_path):
    wt = tmp_path / "wt"
    _git(hooked_project, "worktree", "add", "-q", "-b", "task/1", str(wt))
    res = _switch(wt, "-c", "task/1-other")
    assert "not its default branch" not in res.stderr
