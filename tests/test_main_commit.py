"""Tests for main_commit — the shared write-time single-file commit (E-2055).

The mechanics were `matchers._commit_project_verbs`'s private business until
`endless lesson write` needed exactly the same thing; they moved here so the two
callers cannot drift. The env sanitization test came with them from
test_matchers.py, where it guarded the same code under its old name (E-1309).
"""

import subprocess

import pytest

from endless import main_commit


def _git(args, cwd):
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, check=True, cwd=str(cwd),
    ).stdout.rstrip("\n")


@pytest.fixture
def repo(tmp_path):
    """A git repo with one commit and one tracked file."""
    _git(["init", "-q", "-b", "main"], cwd=tmp_path)
    _git(["config", "user.email", "test@example.com"], cwd=tmp_path)
    _git(["config", "user.name", "Test"], cwd=tmp_path)
    _git(["config", "commit.gpgsign", "false"], cwd=tmp_path)
    (tmp_path / "tracked.txt").write_text("one\n")
    _git(["add", "tracked.txt"], cwd=tmp_path)
    _git(["commit", "-q", "-m", "init"], cwd=tmp_path)
    return tmp_path


def test_sanitized_git_env_strips_redirect_vars(monkeypatch):
    """E-1309: the git-locating vars are dropped so a stray GIT_DIR in the
    caller chain can't silently redirect the commit to a worktree's gitdir."""
    for k in main_commit.GIT_REDIRECT_VARS:
        monkeypatch.setenv(k, f"sentinel-{k}")
    monkeypatch.setenv("HOME_E1309_PROBE", "kept")

    env = main_commit.sanitized_git_env()

    for k in main_commit.GIT_REDIRECT_VARS:
        assert k not in env, f"sanitized env leaked {k}"
    assert env.get("HOME_E1309_PROBE") == "kept"


def test_commit_changes_commits_only_that_path(repo):
    """Other dirt is left exactly as it was — staged stays staged."""
    (repo / "other.txt").write_text("user work in flight\n")
    _git(["add", "other.txt"], cwd=repo)

    main_commit.commit_changes(
        repo, [main_commit.replace("tracked.txt", "one\ntwo\n")],
        "Endless: subject", "the body")

    assert _git(["log", "-1", "--format=%s"], cwd=repo) == "Endless: subject"
    assert _git(["log", "-1", "--format=%b"], cwd=repo).strip() == "the body"
    assert _git(["show", "--name-only", "--format=", "HEAD"], cwd=repo) == "tracked.txt"
    assert _git(["status", "--porcelain", "--", "other.txt"], cwd=repo).startswith("A ")
    assert (repo / "tracked.txt").read_text() == "one\ntwo\n"


def test_commit_changes_adds_a_new_file(repo):
    main_commit.commit_changes(
        repo, [main_commit.replace("brand-new.txt", "first\n")], "Endless: new file")

    assert _git(["show", "--name-only", "--format=", "HEAD"], cwd=repo) == "brand-new.txt"


def test_commit_changes_omits_an_empty_body(repo):
    main_commit.commit_changes(
        repo, [main_commit.replace("tracked.txt", "changed\n")], "Endless: no body", "   ")

    assert _git(["log", "-1", "--format=%b"], cwd=repo).strip() == ""


def test_commit_changes_off_the_default_branch_lands_on_main(repo):
    """E-2684: with the main checkout on another branch, the commit lands on
    the default branch and the checkout is left as it was."""
    _git(["checkout", "-q", "-b", "feature"], cwd=repo)
    feature = _git(["rev-parse", "HEAD"], cwd=repo)

    main_commit.commit_changes(
        repo, [main_commit.append(".endless/LESSONS.md", "- one\n", header="# L\n")],
        "lesson: one")

    assert _git(["rev-parse", "HEAD"], cwd=repo) == feature
    assert _git(["show", "main:.endless/LESSONS.md"], cwd=repo) == "# L\n- one"
    assert not (repo / ".endless" / "LESSONS.md").exists()


def test_commit_changes_raises_on_git_failure(repo):
    """A git that refuses the commit is a failure the caller must surface."""
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho refused >&2\nexit 1\n")
    hook.chmod(0o755)
    with pytest.raises(main_commit.CommitError) as exc:
        main_commit.commit_changes(
            repo, [main_commit.replace("tracked.txt", "x\n")], "Endless: refused")
    assert exc.value.cause == "event commit-changes failed"
    assert "refused" in str(exc.value)


def test_main_commit_runs_no_git_commit_itself():
    """P7: every commit goes through endless-go, so one implementation decides
    the branch."""
    import inspect
    src = inspect.getsource(main_commit)
    assert '"git"' not in src and "'git'" not in src
