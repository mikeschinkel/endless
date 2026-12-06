"""Tests for E-2222: `endless worktree land --check`, the agent's pre-flight.

`--check` runs every refusal a land makes about the branch — uncommitted work,
ledger commits, the migration and pre-land gate, the rebase rehearsed on a
throwaway branch, and (self_dev) the compile in the rehearsal's checkout — and
moves nothing. `--dry-run` shares the path; `task verify` runs it too.

Real git repositories laid out the way Endless lays them out (a main checkout
with the task's worktree at .endless/worktrees/e-NNN), and the endless-go built
for this test session for the land gate. Only the database-backed gates (task
type, blocker) are stubbed: these tasks exist in no database.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from endless import agent_help, config, event_bridge, unlanded, worktree_cmd
from endless.worktree_cmd import (
    LEGACY_LEDGER_COMMIT_SUBJECT,
    _branch_ledger_offenders,
    land_worktree,
)

TASK = 1
TASK_ID = f"E-{TASK}"
BRANCH = f"task/{TASK}"


def _run(cmd, cwd, check=True):
    return subprocess.run(cmd, cwd=str(cwd), check=check, capture_output=True,
                          text=True)


def _commit(repo: Path, msg: str, files: dict[str, str]) -> None:
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    _run(["git", "add", "-A"], repo)
    _run(["git", "commit", "-q", "-m", msg], repo)


def _sha(repo: Path, ref: str = "HEAD") -> str:
    return _run(["git", "rev-parse", ref], repo).stdout.strip()


@pytest.fixture
def on_path(monkeypatch):
    """Put a given endless-go first on PATH, as the installed one."""
    def put(binary: Path):
        d = binary.parent / "path-bin"
        d.mkdir(exist_ok=True)
        link = d / "endless-go"
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to(binary)
        monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    return put


@pytest.fixture
def emitted(monkeypatch):
    """Every event the code under test tried to emit: none may be."""
    calls: list = []
    monkeypatch.setattr(event_bridge, "emit_event",
                        lambda *a, **k: calls.append((a, k)))
    return calls


@pytest.fixture
def repo(tmp_path, monkeypatch, on_path, endless_go_bin, emitted):
    """main + TASK's worktree, with land pointed at them."""
    on_path(endless_go_bin)
    main = tmp_path / "proj"
    main.mkdir()
    _run(["git", "init", "-q", "-b", "main"], main)
    _run(["git", "config", "user.email", "t@t.t"], main)
    _run(["git", "config", "user.name", "t"], main)
    _run(["git", "config", "commit.gpgsign", "false"], main)
    _commit(main, "init", {
        ".gitignore": ".endless/worktrees/\n",
        ".endless/config.json": json.dumps(
            {"name": "p", "migrations": {"dirs": ["db/migrations"]}}) + "\n",
        ".endless/verbs.jsonl": '{"value": "fix"}\n',
        ".endless/db-ledger/x.jsonl": "{}\n",
        "db/migrations/00001_base.sql": "-- base\n",
        "a.txt": "one\n",
    })
    wt = main / ".endless" / "worktrees" / f"e-{TASK}"
    _run(["git", "worktree", "add", "-q", "-b", BRANCH, str(wt)], main)
    _commit(wt, f"{TASK_ID}: add b", {"b.txt": "two\n"})
    _commit(main, "E-0: add c", {"c.txt": "three\n"})

    monkeypatch.setattr(config, "default_db_to_main", lambda: None)
    monkeypatch.setattr(worktree_cmd, "_project_root", lambda: main)
    monkeypatch.setattr(worktree_cmd, "_require_unblocked", lambda *a: None)
    lands: list = []
    monkeypatch.setattr(unlanded, "require_lands",
                        lambda n: lands.append(n) or {"lands": True})
    return {"main": main, "wt": wt, "lands": lands, "emitted": emitted}


def _state(r) -> dict:
    """Everything a pre-flight must leave exactly as it found it."""
    main, wt = r["main"], r["wt"]
    return {
        "main": _sha(main, "main"),
        "branch": _sha(main, BRANCH),
        "wt_status": _run(["git", "status", "--porcelain"], wt).stdout,
        "main_status": _run(["git", "status", "--porcelain"], main).stdout,
        "branches": _run(["git", "branch", "--format=%(refname)"], main).stdout,
        "worktrees": _run(["git", "worktree", "list", "--porcelain"], main).stdout,
        "wt_files": sorted(str(p.relative_to(wt)) for p in wt.rglob("*")
                           if ".git" not in p.parts),
    }


def _check_refuses(r, capsys) -> tuple[agent_help.Refusal, str]:
    before = _state(r)
    with pytest.raises(agent_help.Refusal) as exc:
        land_worktree(TASK_ID, dry_run=False, check=True)
    assert exc.value.exit_code != 0
    assert _state(r) == before, "the pre-flight changed something"
    assert r["emitted"] == [], "the pre-flight wrote to the database"
    out = capsys.readouterr().out
    assert "Landable:" not in out
    return exc.value, out


# ── P1: a landable branch ──────────────────────────────────────────────────

def test_check_on_a_landable_branch_prints_one_line_and_exits_zero(repo, capsys):
    before = _state(repo)
    land_worktree(TASK_ID, dry_run=False, check=True)
    out = capsys.readouterr().out
    short = _run(["git", "rev-parse", "--short", "main"], repo["main"]).stdout.strip()
    assert out == f"Landable: {TASK_ID} onto main @{short}\n"
    assert _state(repo) == before
    assert repo["emitted"] == []


def test_check_skips_the_status_gate_but_keeps_the_type_gate(
        repo, monkeypatch, capsys):
    """An agent runs --check while the task is still underway, so the
    verified-at-this-code gate cannot apply; the type gate still does."""
    def refuse(*a):
        raise AssertionError("--check ran the status gate")
    monkeypatch.setattr(unlanded, "require_landable", refuse)
    land_worktree(TASK_ID, dry_run=False, check=True)
    assert repo["lands"] == [TASK]


def test_a_live_verbs_edit_is_not_uncommitted_work(repo, capsys):
    """Land folds the worktree's verbs.jsonl in itself at Step 3.5."""
    (repo["wt"] / ".endless" / "verbs.jsonl").write_text(
        '{"value": "fix"}\n{"value": "mend"}\n')
    land_worktree(TASK_ID, dry_run=False, check=True)
    assert capsys.readouterr().out.startswith(f"Landable: {TASK_ID} ")


# ── P2/P3: uncommitted work ────────────────────────────────────────────────

def test_check_refuses_uncommitted_user_work(repo, capsys):
    (repo["wt"] / "b.txt").write_text("edited\n")
    refusal, _ = _check_refuses(repo, capsys)
    assert refusal.cls == agent_help.NO_REPORT
    assert "uncommitted user file(s)" in refusal.summary
    assert "b.txt" in refusal.text


def test_check_refuses_uncommitted_auto_managed_ledger_files(repo, capsys):
    (repo["wt"] / ".endless" / "db-ledger" / "x.jsonl").write_text("{}\n{}\n")
    refusal, _ = _check_refuses(repo, capsys)
    assert "auto-managed file(s)" in refusal.summary


# ── P2/P4: ledger commits ──────────────────────────────────────────────────

def test_check_refuses_a_branch_commit_touching_the_ledger(repo, capsys):
    _commit(repo["wt"], f"{TASK_ID}: oops", {
        "d.txt": "x\n", ".endless/db-ledger/x.jsonl": "{}\n{}\n"})
    refusal, _ = _check_refuses(repo, capsys)
    assert refusal.cls == agent_help.REPORT
    assert "modify the database ledger" in refusal.summary


def test_orphan_ledger_commits_at_the_branch_base_are_not_offenders(tmp_path):
    """Step 3.7 drops them before Step 3.75 looks, so the pre-flight, which
    drops nothing, leaves them out instead."""
    main = tmp_path / "m"
    main.mkdir()
    _run(["git", "init", "-q", "-b", "main"], main)
    _run(["git", "config", "user.email", "t@t.t"], main)
    _run(["git", "config", "user.name", "t"], main)
    _commit(main, "init", {"a.txt": "a\n"})
    _run(["git", "checkout", "-q", "-b", "task/9"], main)
    _commit(main, LEGACY_LEDGER_COMMIT_SUBJECT,
            {".endless/db-ledger/e.jsonl": "{}\n"})
    _commit(main, "E-9: work", {"b.txt": "b\n"})
    assert _branch_ledger_offenders(main, "main") == []
    _commit(main, "E-9: oops", {".endless/db-ledger/f.jsonl": "{}\n"})
    assert [s for _, s in _branch_ledger_offenders(main, "main")] == ["E-9: oops"]


# ── P2: the migration gate and the rebase ──────────────────────────────────

def test_check_refuses_a_migration_clash(repo, capsys):
    _commit(repo["wt"], "branch mig", {"db/migrations/00002_branch.sql": "x\n"})
    _commit(repo["main"], "main mig", {"db/migrations/00002_main.sql": "x\n"})
    refusal, _ = _check_refuses(repo, capsys)
    assert refusal.summary.startswith(f"cannot land {TASK_ID}:")
    assert "00003_branch.sql" in refusal.text


def test_check_refuses_a_rebase_conflict(repo, capsys):
    _commit(repo["wt"], "branch edit", {"a.txt": "branch\n"})
    _commit(repo["main"], "main edit", {"a.txt": "main\n"})
    refusal, out = _check_refuses(repo, capsys)
    assert "it conflicts" in refusal.summary
    assert "a.txt" in out  # the classification, on stdout
    assert "endless/land-rehearsal/" not in _state(repo)["branches"]


# ── P5: the compile, in the throwaway checkout ─────────────────────────────

def _self_dev(r, recipe: str) -> None:
    """Make the project self_dev with a `just go` that leaves a marker."""
    if shutil.which("just") is None:
        pytest.skip("just is not on PATH")
    cfg = {"name": "p", "self_dev": True,
           "migrations": {"dirs": ["db/migrations"]}}
    files = {".endless/config.json": json.dumps(cfg) + "\n",
             "justfile": f"go:\n    touch built-here\n    {recipe}\n"}
    _commit(r["main"], "self_dev", files)


def test_check_refuses_a_rebased_branch_that_does_not_build(repo, capsys):
    _self_dev(repo, "exit 1")
    refusal, _ = _check_refuses(repo, capsys)
    assert "does not build" in refusal.summary
    assert not (repo["wt"] / "built-here").exists()
    assert not (repo["main"] / "built-here").exists()


def test_check_compiles_in_the_rehearsal_checkout_never_the_worktree(
        repo, capsys):
    _self_dev(repo, "true")
    land_worktree(TASK_ID, dry_run=False, check=True)
    out = capsys.readouterr().out
    assert out.startswith(f"Landable: {TASK_ID} ") and out.count("\n") == 1
    assert not (repo["wt"] / "built-here").exists()
    assert "endless/land-rehearsal/" not in _state(repo)["branches"]


# ── P6: order ──────────────────────────────────────────────────────────────

def test_check_stops_at_the_first_failure(repo, capsys):
    """Uncommitted work outranks a ledger commit, which outranks a conflict."""
    _commit(repo["wt"], "branch edit", {"a.txt": "branch\n"})
    _commit(repo["main"], "main edit", {"a.txt": "main\n"})
    _commit(repo["wt"], f"{TASK_ID}: oops", {".endless/db-ledger/x.jsonl": "{}\n{}\n"})
    (repo["wt"] / "b.txt").write_text("edited\n")
    refusal, _ = _check_refuses(repo, capsys)
    assert "uncommitted user file(s)" in refusal.summary
    _run(["git", "checkout", "--", "b.txt"], repo["wt"])
    refusal, _ = _check_refuses(repo, capsys)
    assert "modify the database ledger" in refusal.summary


# ── P7: --dry-run ──────────────────────────────────────────────────────────

def test_dry_run_output_is_unchanged_on_a_clean_branch(repo, capsys):
    land_worktree(TASK_ID, dry_run=True)
    out = click_unstyle(capsys.readouterr().out)
    assert out == (
        f"Would land: {TASK_ID}\n"
        f"  Worktree: {repo['wt']}\n"
        f"  Branch:   {BRANCH}\n"
        f"  Base:     main\n"
        f"  Main:     {repo['main']}\n"
        f"\n"
        f"✓ Rehearsed the rebase onto main on a throwaway branch: no conflict.\n"
    )


def test_dry_run_gains_the_uncommitted_work_refusal(repo, capsys):
    (repo["wt"] / "b.txt").write_text("edited\n")
    with pytest.raises(agent_help.Refusal) as exc:
        land_worktree(TASK_ID, dry_run=True)
    assert "uncommitted user file(s)" in exc.value.summary


def click_unstyle(text: str) -> str:
    import click
    return click.unstyle(text)


def test_check_does_not_combine_with_dry_run():
    from endless.cli import main
    res = CliRunner().invoke(main, ["worktree", "land", TASK_ID, "--check",
                                    "--dry-run"])
    assert res.exit_code == 2
    assert "--check does not combine with --dry-run" in res.output


# ── P10: task verify runs the same pre-flight ──────────────────────────────

def test_verify_refuses_a_branch_that_would_not_land_before_the_suite(
        repo, monkeypatch, capsys):
    from endless import plan_items, verify_cmd

    monkeypatch.setattr(unlanded, "reconcile_quietly", lambda *a: None)
    monkeypatch.setattr(unlanded, "require_known", lambda *a: None)
    monkeypatch.setattr(plan_items, "require_gate", lambda *a, **k: None)
    monkeypatch.setattr(verify_cmd, "_resolve_endless_go",
                        lambda: "/nonexistent/endless-go")
    monkeypatch.chdir(repo["wt"])
    _commit(repo["wt"], "branch edit", {"a.txt": "branch\n"})
    _commit(repo["main"], "main edit", {"a.txt": "main\n"})
    before = _state(repo)

    with pytest.raises(agent_help.Refusal) as exc:
        verify_cmd.run_verify(TASK, keep=False)

    assert "it conflicts" in exc.value.summary
    assert _state(repo) == before
    assert repo["emitted"] == []
    # No suite ran: a run would have recorded its report under main.
    assert not (repo["main"] / ".endless" / "tasks").exists()


def test_verify_skips_the_pre_flight_without_a_worktree(monkeypatch, tmp_path):
    from endless import verify_cmd
    called: list = []
    monkeypatch.setattr(worktree_cmd, "land_preflight_for_task",
                        lambda *a, **k: called.append(a))
    monkeypatch.setattr(verify_cmd, "_main_checkout", lambda: None)
    verify_cmd._require_landable_branch(TASK_ID)
    assert called == []
