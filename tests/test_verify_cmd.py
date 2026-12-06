"""Tests for the `endless task verify` Python wrapper (E-1603 / E-1605).

`run_verify` is a thin shell to `endless-go verify`: it resolves the task id and
the binary, composes the argv, and propagates the child's exit code. These tests
pin that contract with the subprocess and resolvers stubbed — no real endless-go
runs — so they are the fast unit proof that the wrapper builds the command
correctly and never swallows the runner's exit status.

This module is also the reference `pytest/uv` check in E-1605's E-1603
verification suite (.endless/tasks/e-1603/verify.toml): the exemplar that
exercises the pytest first-class runner end to end.
"""

import json
import subprocess
from pathlib import Path

import click
import pytest

from endless import agent_help, config, unlanded, verify_cmd

# The real pre-flight and recording, captured before the autouse stub below
# replaces them, for the tests that pin them (E-2282).
_REAL_REQUIRE_KNOWN = unlanded.require_known
_REAL_RECORD_PASS = unlanded.record_pass


@pytest.fixture(autouse=True)
def stub_reconcile_gate(monkeypatch):
    """Take the reconciliation backstop (E-2280) out of these tests, like the
    clean-tree check: they drive made-up task ids with no database behind them
    and fake subprocess.run. The gate is pinned in test_plan_items.py and the
    Go gate tests."""
    from endless import plan_items
    monkeypatch.setattr(plan_items, "require_gate", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def stub_land_preflight(monkeypatch):
    """Take the land pre-flight (E-2222) out of these tests: they fake
    subprocess.run, and the pre-flight is git and endless-go end to end. Its
    verify path is pinned in test_worktree_land_check.py."""
    monkeypatch.setattr(verify_cmd, "_require_landable_branch", lambda *a: None)


@pytest.fixture(autouse=True)
def stub_unlanded(monkeypatch):
    """Take the `unlanded` bookkeeping (E-2262) out of these tests: they pin how
    the runner is invoked and how a pass is recorded on main, and fake
    subprocess.run in ways the verify-state call cannot answer. Its own
    behavior is pinned in test_unlanded.py. Returns the passes recorded."""
    passes: list = []
    monkeypatch.setattr(unlanded, "reconcile_quietly", lambda *a: None)
    monkeypatch.setattr(unlanded, "require_known", lambda *a: None)
    monkeypatch.setattr(unlanded, "record_pass",
                        lambda task, sha: passes.append((task, sha)))
    monkeypatch.setattr(unlanded, "record_fail",
                        lambda task, sha: passes.append(("fail", task, sha)))
    return passes


class _FakeProc:
    """Stand-in for subprocess.CompletedProcess carrying just the return code."""

    def __init__(self, returncode: int):
        self.returncode = returncode


def _without_verdict_file(cmd: list) -> list:
    """argv minus `--verdict-file <tmp path>`, whose path differs every run."""
    if "--verdict-file" not in cmd:
        return list(cmd)
    i = cmd.index("--verdict-file")
    return cmd[:i] + cmd[i + 2:]


def _stub_run(monkeypatch, returncode: int = 0, verdict: dict | None = None) -> list:
    """Stub subprocess.run to record each argv and return a fake process, and
    give the wrapper a deterministic binary. Returns the list of recorded argvs,
    each without its --verdict-file (see test_a_verdict_file_is_requested).
    With verdict, the fake runner writes it where the wrapper asked.
    """
    calls: list = []

    def fake_run(cmd, **kwargs):
        if verdict is not None and "--verdict-file" in cmd:
            Path(cmd[cmd.index("--verdict-file") + 1]).write_text(json.dumps(verdict))
        calls.append(_without_verdict_file(cmd))
        return _FakeProc(returncode)

    monkeypatch.setattr(subprocess, "run", fake_run)
    _stub_git_side(monkeypatch)
    return calls


def _stub_git_side(monkeypatch) -> None:
    """Give the wrapper a deterministic binary and take git out of the picture.

    These tests pin how the runner is invoked; the clean-tree gate and the
    recording of a passing run (E-2243) have their own tests below.
    """
    monkeypatch.setattr(verify_cmd, "_resolve_endless_go", lambda: "endless-go")
    monkeypatch.setattr(verify_cmd, "_require_clean_tree", lambda *a: None)
    monkeypatch.setattr(verify_cmd, "_head_sha", lambda *a, **k: "abc1234")
    monkeypatch.setattr(verify_cmd, "_record_passing_run", lambda *a: None)


def test_explicit_id_builds_command_and_propagates_exit(monkeypatch):
    calls = _stub_run(monkeypatch, returncode=0)
    with pytest.raises(SystemExit) as exc:
        verify_cmd.run_verify(1603, keep=False)
    assert exc.value.code == 0
    assert calls == [["endless-go", "verify", "E-1603"]]


def test_a_verdict_file_is_requested(monkeypatch):
    """E-2756: the runner reports each target's outcome in a file the wrapper
    names, so status follows the run and not only its exit code."""
    seen: list = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        return _FakeProc(1)

    monkeypatch.setattr(subprocess, "run", fake_run)
    _stub_git_side(monkeypatch)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False)
    cmd = seen[0]
    assert cmd[-1] == "E-1603"
    assert cmd[cmd.index("--verdict-file") + 1].endswith("verdict.json")


def test_bypass_passed_through(monkeypatch):
    calls = _stub_run(monkeypatch, returncode=1)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False, bypass=("windows", "linux"))
    assert calls == [["endless-go", "verify", "--bypass", "windows,linux", "E-1603"]]


def _verdict(*targets, bypassed=()) -> dict:
    return {"run": "", "declared": [t[0] for t in targets] + list(bypassed),
            "bypassed": list(bypassed),
            "targets": [{"name": n, "status": st, "report": ""} for n, st in targets]}


def test_a_full_pass_moves_the_task_to_unlanded(monkeypatch, stub_unlanded):
    _stub_run(monkeypatch, 0, _verdict(("local", "passed"), ("windows", "passed")))
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False)
    assert stub_unlanded == [(1603, "abc1234")]


def test_a_bypassed_pass_moves_nothing(monkeypatch, stub_unlanded, capsys):
    _stub_run(monkeypatch, 0, _verdict(("local", "passed"), bypassed=("windows",)))
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False, bypass=("windows",))
    assert stub_unlanded == []
    assert "bypassed windows" in capsys.readouterr().out


def test_a_failing_target_moves_the_task_back(monkeypatch, stub_unlanded):
    _stub_run(monkeypatch, 1, _verdict(("local", "passed"), ("windows", "failed")))
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False)
    assert stub_unlanded == [("fail", 1603, "abc1234")]


def test_a_bypassed_failure_moves_nothing(monkeypatch, stub_unlanded):
    _stub_run(monkeypatch, 1, _verdict(("local", "failed"), bypassed=("windows",)))
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False, bypass=("windows",))
    assert stub_unlanded == []


def test_a_target_that_could_not_finish_is_not_a_failure(monkeypatch, stub_unlanded):
    """An unreachable host or a broken setup step is a refusal, not evidence
    against the work, so it moves nothing."""
    _stub_run(monkeypatch, 1, _verdict(("local", "passed"), ("windows", "error")))
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False)
    assert stub_unlanded == []


def test_no_verdict_means_no_status_move_on_failure(monkeypatch, stub_unlanded):
    """A refusal before any target ran writes no verdict."""
    _stub_run(monkeypatch, 1)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False)
    assert stub_unlanded == []


def test_keep_flag_passed_through(monkeypatch):
    calls = _stub_run(monkeypatch, returncode=0)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=True)
    assert calls == [["endless-go", "verify", "--keep", "E-1603"]]


def test_nonzero_exit_propagates(monkeypatch):
    _stub_run(monkeypatch, returncode=2)
    with pytest.raises(SystemExit) as exc:
        verify_cmd.run_verify(1603, keep=False)
    assert exc.value.code == 2


def test_runner_env_drops_the_exported_audience(monkeypatch):
    """A suite runs as a person whoever starts it (E-2278).

    The root group exports ENDLESS_AUDIENCE=agent for an agent; handing that
    to the runner made every check render in the agent's form for an agent
    and the person's for a person, so the same suite gave them different
    verdicts. The rest of the environment passes through untouched.
    """
    monkeypatch.setenv("ENDLESS_AUDIENCE", "agent")
    monkeypatch.setenv("E2278_PROBE", "kept")
    envs: list = []

    def fake_run(cmd, **kwargs):
        envs.append(kwargs.get("env"))
        return _FakeProc(0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    _stub_git_side(monkeypatch)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1603, keep=False)
    assert len(envs) == 1
    assert "ENDLESS_AUDIENCE" not in envs[0]
    assert envs[0]["E2278_PROBE"] == "kept"


def test_none_id_resolves_active_task(monkeypatch):
    calls = _stub_run(monkeypatch, returncode=0)
    monkeypatch.setattr(verify_cmd, "_current_session_task_id", lambda: 1758)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(None, keep=False)
    assert calls == [["endless-go", "verify", "E-1758"]]


def test_none_id_falls_back_to_the_cwd_worktree(monkeypatch):
    """The session is the primary source; the checkout is the fallback.

    It needs no database, which is what makes a bare `endless task verify`
    work in a self-dev worktree with no --db and outside tmux (E-2023).
    """
    calls = _stub_run(monkeypatch, returncode=0)
    monkeypatch.setattr(verify_cmd, "_current_session_task_id", lambda: None)
    monkeypatch.setattr(verify_cmd, "_cwd_task_id", lambda: 1889)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(None, keep=False)
    assert calls == [["endless-go", "verify", "E-1889"]]


def test_session_wins_over_cwd(monkeypatch):
    """Standing in a foreign worktree must not retarget your own verify."""
    calls = _stub_run(monkeypatch, returncode=0)
    monkeypatch.setattr(verify_cmd, "_current_session_task_id", lambda: 1758)
    monkeypatch.setattr(verify_cmd, "_cwd_task_id", lambda: 1889)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(None, keep=False)
    assert calls == [["endless-go", "verify", "E-1758"]]


def test_an_unreadable_session_is_not_the_answer(monkeypatch):
    """A refused database read falls through to the cwd rather than failing.

    Inside a self-dev worktree, reading the session's task without --db raises.
    That is a reason to try the other source, not to report no task.
    """
    calls = _stub_run(monkeypatch, returncode=0)

    def boom():
        raise click.ClickException("--db is required here")

    monkeypatch.setattr(verify_cmd, "_current_session_task_id", boom)
    monkeypatch.setattr(verify_cmd, "_cwd_task_id", lambda: 1889)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(None, keep=False)
    assert calls == [["endless-go", "verify", "E-1889"]]


def test_none_id_no_active_task_raises(monkeypatch):
    _stub_run(monkeypatch)
    monkeypatch.setattr(verify_cmd, "_current_session_task_id", lambda: None)
    monkeypatch.setattr(verify_cmd, "_cwd_task_id", lambda: None)
    with pytest.raises(click.ClickException):
        verify_cmd.run_verify(None, keep=False)


def test_cwd_task_id_reads_the_worktree_path():
    assert verify_cmd._cwd_task_id(Path("/p/.endless/worktrees/e-1889")) == 1889
    assert verify_cmd._cwd_task_id(Path("/p/.endless/worktrees/e-1889/src/x")) == 1889
    assert verify_cmd._cwd_task_id(Path("/p/src")) is None
    assert verify_cmd._cwd_task_id(Path("/p/.endless/worktrees/scratch")) is None


def test_runs_in_the_tasks_worktree(monkeypatch, tmp_path):
    """A suite proves the CANDIDATE tree, so it runs there — not in main.

    Without this, asking for a task from the main checkout would discover
    main's copy of the suite and run it against code that has not landed.
    """
    worktree = tmp_path / ".endless" / "worktrees" / "e-1889"
    worktree.mkdir(parents=True)
    monkeypatch.setattr(verify_cmd, "_main_checkout", lambda: tmp_path)

    cwds: list = []

    def fake_run(cmd, **kwargs):
        cwds.append(kwargs.get("cwd"))
        return _FakeProc(0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    _stub_git_side(monkeypatch)
    with pytest.raises(SystemExit):
        verify_cmd.run_verify(1889, keep=False)
    assert cwds == [str(worktree)]


def test_missing_worktree_inherits_cwd(monkeypatch, tmp_path):
    """A reaped worktree, or a project not using them, still verifies."""
    monkeypatch.setattr(verify_cmd, "_main_checkout", lambda: tmp_path)
    assert verify_cmd._run_dir(1889) is None


# ─── E-2243: the clean-tree gate and the record of a passing run ─────────────
#
# These run against a real git repository laid out the way Endless lays one
# out — a main checkout with the task's worktree at .endless/worktrees/e-NNN —
# and a stand-in for endless-go. The stand-in plays the runner (writing one
# report per run into a temp cache dir, then exiting with the chosen code),
# answers --report-dir, and commits the report through the same `git add` +
# `git commit -o` the real verb ends in. The real verb's own guarantees (always
# a new commit, main checkout only) are pinned in internal/events.

TASK = 77
TASK_ID = f"E-{TASK}"


def _git(cwd, *args) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True,
        text=True, env=verify_cmd.sanitized_git_env(),
    ).stdout.strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A main checkout plus TASK's worktree; cwd is the worktree."""
    main = tmp_path / "proj"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    _git(main, "config", "user.email", "t@example.com")
    _git(main, "config", "user.name", "T")
    _git(main, "config", "commit.gpgsign", "false")
    (main / ".gitignore").write_text(".endless/worktrees/\n")
    (main / "README").write_text("hi\n")
    (main / ".endless").mkdir()
    (main / ".endless" / "verbs.jsonl").write_text('{"verb": "fix"}\n')
    _git(main, "add", ".")
    _git(main, "commit", "-q", "-m", "init")
    wt = main / ".endless" / "worktrees" / f"e-{TASK}"
    _git(main, "worktree", "add", "-q", "-b", f"task/{TASK}", str(wt))
    monkeypatch.chdir(wt)
    cache = tmp_path / "cache" / TASK_ID
    return {"main": main, "wt": wt, "cache": cache}


def _fake_go(monkeypatch, project, *, exit_codes, commit_ok=True):
    """Stand in for endless-go; each runner call pops the next exit code."""
    real_run = subprocess.run
    codes = list(exit_codes)
    clock = iter(range(100, 200))

    def fake_run(cmd, **kwargs):
        if cmd[0] != "endless-go":
            return real_run(cmd, **kwargs)
        if cmd[1:3] == ["verify", "--report-dir"]:
            return subprocess.CompletedProcess(cmd, 0, f"{project['cache']}\n", "")
        if cmd[1] == "verify":
            project["cache"].mkdir(parents=True, exist_ok=True)
            name = f"20261006T120{next(clock)}.000000Z.ctrf.json"
            (project["cache"] / name).write_text('{"results": {}}\n')
            return subprocess.CompletedProcess(cmd, codes.pop(0))
        if cmd[1:3] == ["event", "commit-verify-report"]:
            if not commit_ok:
                return subprocess.CompletedProcess(cmd, 1, "", "git commit: refused\n")
            root = cmd[cmd.index("--project-root") + 1]
            rel = cmd[cmd.index("--path") + 1]
            src = Path(cmd[cmd.index("--from") + 1])
            task = cmd[cmd.index("--task") + 1]
            (Path(root) / rel).parent.mkdir(parents=True, exist_ok=True)
            (Path(root) / rel).write_bytes(src.read_bytes())
            _git(root, "add", "--", rel)
            _git(root, "commit", "-q", "-o", rel, "-m",
                 f"Endless: verify {task} {Path(rel).name}")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        raise AssertionError(f"unexpected endless-go call: {cmd}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(verify_cmd, "_resolve_endless_go", lambda: "endless-go")


def _verify() -> int:
    with pytest.raises(SystemExit) as exc:
        verify_cmd.run_verify(TASK, keep=False)
    return exc.value.code


def _recorded(main) -> list[str]:
    return sorted(p.name for p in (main / ".endless" / "tasks" / f"e-{TASK}")
                  .glob("verify-*.ctrf.json")) if (main / ".endless" / "tasks").exists() else []


def test_dirty_worktree_is_refused_before_anything_runs(project, monkeypatch):
    (project["wt"] / "new.py").write_text("x = 1\n")
    _fake_go(monkeypatch, project, exit_codes=[])  # any runner call would fail
    with pytest.raises(click.ClickException) as exc:
        verify_cmd.run_verify(TASK, keep=False)
    assert "new.py" in exc.value.format_message() + str(getattr(exc.value, "detail", ""))
    assert not project["cache"].exists()


def test_endless_managed_change_is_not_refused(project, monkeypatch):
    with (project["wt"] / ".endless" / "verbs.jsonl").open("a") as f:
        f.write('{"verb": "add"}\n')
    _fake_go(monkeypatch, project, exit_codes=[1])
    assert _verify() == 1


def test_failing_runs_commit_nothing_and_accumulate_in_cache(project, monkeypatch, capsys):
    head = _git(project["main"], "rev-parse", "HEAD")
    _fake_go(monkeypatch, project, exit_codes=[1, 1])
    assert _verify() == 1
    assert _verify() == 1
    assert _git(project["main"], "rev-parse", "HEAD") == head
    assert len(list(project["cache"].glob("*.ctrf.json"))) == 2
    assert "CTRF:" not in capsys.readouterr().out  # the runner prints its own


def test_passing_run_commits_one_report_and_empties_the_cache(project, monkeypatch, capsys):
    sha = _git(project["wt"], "rev-parse", "--short", "HEAD")
    head = _git(project["main"], "rev-parse", "HEAD")
    _fake_go(monkeypatch, project, exit_codes=[1, 1, 0])
    _verify(), _verify()
    capsys.readouterr()

    assert _verify() == 0

    recorded = _recorded(project["main"])
    assert len(recorded) == 1
    name = recorded[0]
    assert name.startswith("verify-20261006T") and name.endswith(f"Z-{sha}.ctrf.json")
    rel = f".endless/tasks/e-{TASK}/{name}"
    assert _git(project["main"], "rev-parse", "HEAD~1") == head
    assert _git(project["main"], "show", "--name-only", "--format=", "HEAD") == rel
    assert _git(project["main"], "log", "-1", "--format=%s") == f"Endless: verify {TASK_ID} {name}"
    assert list(project["cache"].iterdir()) == []
    out = capsys.readouterr().out
    assert out.count("CTRF:") == 1
    assert out.strip().endswith(rel)


def test_only_a_recorded_pass_reaches_unlanded_with_the_full_commit(
        project, monkeypatch, stub_unlanded):
    """E-2262: a failing run marks nothing; a passing run hands `unlanded` the
    FULL commit it tested — what `worktree land` compares the branch against."""
    full = _git(project["wt"], "rev-parse", "HEAD")
    _fake_go(monkeypatch, project, exit_codes=[1, 0])

    _verify()
    assert stub_unlanded == []

    assert _verify() == 0
    assert stub_unlanded == [(TASK, full)]


def test_a_run_with_targets_records_one_report_per_target(project, monkeypatch, capsys):
    """E-2756: each target's report is recorded under its own name, the
    target last, from the reports the runner's verdict names."""
    sha = _git(project["wt"], "rev-parse", "--short", "HEAD")
    _fake_go(monkeypatch, project, exit_codes=[])
    fake_go = subprocess.run

    def fake_run(cmd, **kwargs):
        """The runner itself: two targets' reports and a verdict naming them.
        Everything else goes to the stand-in endless-go."""
        if cmd[:2] != ["endless-go", "verify"] or "--report-dir" in cmd:
            return fake_go(cmd, **kwargs)
        project["cache"].mkdir(parents=True, exist_ok=True)
        targets = []
        for t in ("local", "windows"):
            report = project["cache"] / f"20261206T101010.000000Z-{t}.ctrf.json"
            report.write_text('{"results": {}}\n')
            targets.append({"name": t, "status": "passed", "report": str(report)})
        Path(cmd[cmd.index("--verdict-file") + 1]).write_text(json.dumps(
            {"run": "", "declared": ["local", "windows"], "bypassed": [],
             "targets": targets}))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert _verify() == 0
    assert _recorded(project["main"]) == [
        f"verify-20261206T101010.000000Z-{sha}-local.ctrf.json",
        f"verify-20261206T101010.000000Z-{sha}-windows.ctrf.json",
    ]
    assert list(project["cache"].iterdir()) == []
    assert capsys.readouterr().out.count("CTRF:") == 2


def test_commit_failure_fails_the_command_and_keeps_the_cache(project, monkeypatch):
    _fake_go(monkeypatch, project, exit_codes=[1, 0], commit_ok=False)
    _verify()
    with pytest.raises(click.ClickException) as exc:
        verify_cmd.run_verify(TASK, keep=False)
    assert exc.value.exit_code != 0
    # Both reports stay in the cache, the passing one where the refusal says
    # it is; nothing reached the main checkout (E-2684: the report goes to the
    # default branch only through the commit).
    cached = sorted(project["cache"].glob("*.ctrf.json"))
    assert len(cached) == 2
    assert cached[-1].name in exc.value.format_message()
    assert _recorded(project["main"]) == []
    assert not _git(project["main"], "status", "--porcelain", "--", ".endless/tasks")


# E-2282: a pass is recorded in the pinned database; `worktree land` reads main.
# A database that does not know the task can only lose the pass, so the verify
# is refused before its suite runs, and the recording backstop says so loudly.

_STATE = {"task_id": TASK, "project": "p", "root": "/r", "type": "bugfix",
          "status": "unverified", "unlanded_lane": True}


@pytest.fixture
def sandbox_pin(tmp_path, monkeypatch):
    """Pin this process to a database that is not main, the way `--db sandbox`
    does, and restore the module globals afterwards."""
    for name in ("CONFIG_DIR", "CONFIG_FILE", "DB_PATH", "RESOLVED_CONFIG_DIR"):
        monkeypatch.setattr(config, name, getattr(config, name))
    pinned = tmp_path / "sandbox" / "endless"
    config.set_db_context(pinned)
    return pinned


def _preflight_with(monkeypatch, read) -> list:
    """Restore the real pre-flight over `read`, and record any runner call."""
    monkeypatch.setattr(unlanded, "require_known", _REAL_REQUIRE_KNOWN)
    monkeypatch.setattr(unlanded, "verify_states", read)
    return _stub_run(monkeypatch, returncode=0)


def test_a_pinned_database_without_the_task_is_refused_before_the_suite(
        sandbox_pin, monkeypatch):
    calls = _preflight_with(monkeypatch, lambda task: [])
    with pytest.raises(click.ClickException) as exc:
        verify_cmd.run_verify(TASK, keep=False)
    assert exc.value.exit_code != 0
    assert calls == []  # the runner never ran


def test_the_refusal_names_the_database_and_an_invocation_that_records(
        sandbox_pin, monkeypatch):
    _preflight_with(monkeypatch, lambda task: [])
    with pytest.raises(click.ClickException) as exc:
        verify_cmd.run_verify(TASK, keep=False)
    msg = exc.value.summary + " " + exc.value.remedy
    assert config.tilde(sandbox_pin) in msg
    assert f"`endless task verify {TASK_ID}`" in msg
    assert "--db sandbox" not in msg


def test_a_task_missing_from_main_is_an_id_problem(monkeypatch):
    for name in ("CONFIG_DIR", "CONFIG_FILE", "DB_PATH", "RESOLVED_CONFIG_DIR"):
        monkeypatch.setattr(config, name, getattr(config, name))
    config.set_db_context(config.main_config_dir())
    calls = _preflight_with(monkeypatch, lambda task: [])
    with pytest.raises(click.ClickException) as exc:
        verify_cmd.run_verify(TASK, keep=False)
    assert "main database" in exc.value.summary
    assert "task id" in exc.value.remedy
    assert calls == []


def test_a_pre_flight_that_cannot_answer_lets_the_suite_run(
        sandbox_pin, monkeypatch):
    def unreachable(task):
        raise agent_help.relay("endless-go: cannot open database\n")
    calls = _preflight_with(monkeypatch, unreachable)
    with pytest.raises(SystemExit) as exc:
        verify_cmd.run_verify(TASK, keep=False)
    assert exc.value.code == 0
    assert calls == [["endless-go", "verify", TASK_ID]]


def test_a_pre_flight_that_finds_the_task_lets_the_suite_run(
        sandbox_pin, monkeypatch):
    calls = _preflight_with(monkeypatch, lambda task: [dict(_STATE)])
    with pytest.raises(SystemExit) as exc:
        verify_cmd.run_verify(TASK, keep=False)
    assert exc.value.code == 0
    assert calls == [["endless-go", "verify", TASK_ID]]


def test_record_pass_on_an_empty_read_says_so_and_fails(
        sandbox_pin, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDECODE", raising=False)
    from endless import agent_env
    monkeypatch.setattr(agent_env, "present", lambda: False)
    monkeypatch.setattr(unlanded, "verify_states", lambda task: [])
    emitted: list = []
    monkeypatch.setattr(unlanded, "_emit_status",
                        lambda *a, **k: emitted.append(a))
    with pytest.raises(click.ClickException) as exc:
        _REAL_RECORD_PASS(TASK, "f" * 40)
    assert exc.value.exit_code != 0
    assert "was not recorded" in exc.value.summary
    assert config.tilde(sandbox_pin) in exc.value.summary
    assert emitted == []
