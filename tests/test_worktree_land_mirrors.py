"""Tests for E-2703: land commits main's uncommitted mirrors that match their
database column and refuses, by name, the ones that do not.

Seen landing go-dt E-2694 on 2026-11-29: `decision update` had rewritten
ED-1679's tracked mirror on main days earlier and its commit had failed. The
file matched the database, but land counted it as user work and refused every
land in the project with "main has uncommitted user changes".

The git calls are real, over a throwaway repo. The verdict endless-go returns
is faked at `_mirror_verdicts`, whose own argv and parsing are tested below
against a fake binary; the Go comparison is covered in
internal/docsweep/compare_test.go.
"""

import json
import os
import stat
import subprocess
from pathlib import Path

import click
import pytest

from endless import worktree_cmd
from endless.worktree_cmd import land_worktree

CANON = "E-2703"
LEDGER = ".endless/db-ledger/a.jsonl"
DECISION = ".endless/decisions/ED-1679.md"
PLAN = ".endless/tasks/e-42/plan.md"
LAND_SUBJECT = "Endless: auto-record session activity"


def _git(cmd, cwd):
    return subprocess.run(
        cmd, cwd=str(cwd), check=True, capture_output=True, text=True,
    ).stdout


@pytest.fixture
def landable(tmp_path):
    """A `main` with a committed ledger and two committed mirrors, then all
    three rewritten and left uncommitted; plus a `feat` worktree to land."""
    main = tmp_path / "main"
    main.mkdir()
    _git(["git", "init", "-q", "-b", "main"], main)
    _git(["git", "config", "user.email", "t@t.t"], main)
    _git(["git", "config", "user.name", "t"], main)
    _git(["git", "config", "commit.gpgsign", "false"], main)
    for rel, text in ((LEDGER, '{"e":1}\n'), (DECISION, "dt syntax\n"),
                      (PLAN, "old plan\n")):
        (main / rel).parent.mkdir(parents=True, exist_ok=True)
        (main / rel).write_text(text)
    _git(["git", "add", "-A"], main)
    _git(["git", "commit", "-q", "-m", "init"], main)

    worktree = tmp_path / "wt"
    _git(["git", "worktree", "add", "-q", str(worktree), "-b", "feat", "main"], main)
    (worktree / "on-feat.txt").write_text("f\n")
    _git(["git", "add", "-A"], worktree)
    _git(["git", "commit", "-q", "-m", "branch work"], worktree)

    (main / LEDGER).write_text('{"e":1}\n{"e":2}\n')
    (main / DECISION).write_text("default syntax\n")
    (main / PLAN).write_text("new plan\n")
    return {"main": main, "worktree": worktree}


def _patch_land(monkeypatch, main, worktree, recorded, verdicts):
    """DB/registry-boundary mocks so land_worktree() runs on real git."""
    monkeypatch.setattr("endless.config.default_db_to_main", lambda: None)
    monkeypatch.setattr(worktree_cmd, "_project_root", lambda: main)
    monkeypatch.setattr(worktree_cmd, "_enriched_list", lambda root: [{"_": 1}])
    monkeypatch.setattr(
        worktree_cmd, "_branch_for_task",
        lambda rows, canonical: {
            "branch": "feat", "path": str(worktree),
            "companion": {"base_branch": "main"},
        },
    )
    monkeypatch.setattr(worktree_cmd, "_resolve_land_endless_go", lambda wt, root: None)
    monkeypatch.setattr(
        worktree_cmd, "_dedup_worktree_verbs_against_main", lambda wt, root: False
    )
    monkeypatch.setattr(
        worktree_cmd, "_drop_orphan_amendable_commits", lambda wt, base: (0, "")
    )
    monkeypatch.setattr(worktree_cmd, "_ledger_touching_commits", lambda wt, base: [])
    monkeypatch.setattr(
        worktree_cmd, "_guard_modified_worktree", lambda wt, branch, canon: None
    )
    monkeypatch.setattr(worktree_cmd, "_resolve_project", lambda arg: (None, "p"))
    monkeypatch.setattr(worktree_cmd, "_reap_stale_worktrees", lambda root: None)
    monkeypatch.setattr(worktree_cmd, "_lock_backoff", lambda attempt: None)

    def fake_verdicts(root, paths):
        recorded["asked"] = list(paths)
        return {p: verdicts.get(p, "other") for p in paths}

    monkeypatch.setattr(worktree_cmd, "_mirror_verdicts", fake_verdicts)

    def fake_record(item_id, proj_name, branch, base_branch, canonical,
                    merge_sha, endless_go_bin=None):
        recorded["merge_sha"] = merge_sha

    monkeypatch.setattr(worktree_cmd, "_record_landing", fake_record)


def test_matching_mirrors_are_committed_with_the_ledger_and_land(landable, monkeypatch):
    main, worktree = landable["main"], landable["worktree"]
    recorded = {}
    _patch_land(monkeypatch, main, worktree, recorded,
                {DECISION: "match", PLAN: "match"})

    land_worktree(CANON, dry_run=False)

    assert sorted(recorded["asked"]) == [DECISION, PLAN]
    assert recorded["merge_sha"] == _git(["git", "rev-parse", "HEAD"], main).strip()
    subjects = _git(["git", "log", "--format=%s", "-3"], main).splitlines()
    assert subjects == ["branch work", LAND_SUBJECT, "init"]
    committed = _git(["git", "show", "--name-only", "--format=", "HEAD~1"], main).split()
    assert sorted(committed) == sorted([LEDGER, DECISION, PLAN])
    assert _git(["git", "status", "--porcelain"], main) == ""


def test_a_differing_mirror_refuses_as_hand_edited_not_user_change(landable, monkeypatch):
    main, worktree = landable["main"], landable["worktree"]
    head_before = _git(["git", "rev-parse", "HEAD"], main)
    recorded = {}
    _patch_land(monkeypatch, main, worktree, recorded,
                {DECISION: "match", PLAN: "differs"})

    with pytest.raises(click.ClickException) as ei:
        land_worktree(CANON, dry_run=False)

    msg = ei.value.format_message()
    assert "hand-edited Endless mirrors" in msg
    assert "uncommitted user changes" not in msg
    assert PLAN in msg
    assert DECISION not in msg
    assert "endless jobs run doc-mirrors" in msg
    assert "merge_sha" not in recorded
    assert _git(["git", "rev-parse", "HEAD"], main) == head_before


def test_a_real_user_file_still_refuses_as_a_user_change(landable, monkeypatch):
    main, worktree = landable["main"], landable["worktree"]
    (main / "README").write_text("stray\n")
    recorded = {}
    _patch_land(monkeypatch, main, worktree, recorded,
                {DECISION: "match", PLAN: "match"})

    with pytest.raises(click.ClickException) as ei:
        land_worktree(CANON, dry_run=False)

    msg = ei.value.format_message()
    assert "uncommitted user changes" in msg
    assert "README" in msg
    assert DECISION not in msg and PLAN not in msg
    # README is outside .endless/, so it is never put to endless-go.
    assert "README" not in recorded["asked"]


def test_an_unanswerable_question_leaves_mirrors_as_user_files(landable, monkeypatch):
    # endless-go missing or failing: land must not commit what nobody vouched
    # for, so it refuses exactly as it did before E-2703.
    main, worktree = landable["main"], landable["worktree"]
    recorded = {}
    _patch_land(monkeypatch, main, worktree, recorded, {})
    monkeypatch.setattr(worktree_cmd, "_mirror_verdicts", lambda root, paths: None)

    with pytest.raises(click.ClickException) as ei:
        land_worktree(CANON, dry_run=False)

    msg = ei.value.format_message()
    assert "uncommitted user changes" in msg
    assert DECISION in msg and PLAN in msg


# --- _mirror_verdicts, against a fake endless-go -----------------------------

def _fake_endless_go(bindir: Path, body: str) -> None:
    bindir.mkdir(parents=True, exist_ok=True)
    exe = bindir / "endless-go"
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)


def test_mirror_verdicts_asks_mirror_match_and_parses_its_answer(tmp_path, monkeypatch):
    argv_file = tmp_path / "argv"
    answer = json.dumps([{"path": PLAN, "verdict": "match"},
                         {"path": DECISION, "verdict": "differs"}])
    _fake_endless_go(tmp_path / "bin",
                     f'printf "%s\\n" "$@" > {argv_file}\necho \'{answer}\'\n')
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr("endless.config.go_db_context_args", lambda: [])

    got = worktree_cmd._mirror_verdicts(tmp_path, [PLAN, DECISION])

    assert got == {PLAN: "match", DECISION: "differs"}
    assert argv_file.read_text().split() == [
        "session-query", "mirror-match", "--root", str(tmp_path), "--", PLAN, DECISION,
    ]


@pytest.mark.parametrize("body", ["exit 1\n", "echo not-json\n"])
def test_mirror_verdicts_is_none_when_the_answer_is_unusable(tmp_path, monkeypatch, body):
    _fake_endless_go(tmp_path / "bin", body)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr("endless.config.go_db_context_args", lambda: [])

    assert worktree_cmd._mirror_verdicts(tmp_path, [PLAN]) is None
