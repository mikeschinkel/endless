"""Tests for `endless task reopen` (E-1555, E-1889, E-1968).

Exercises reopen semantics from the E-1555 plan, as amended by E-1889 and
E-1968:
  - Reopen flips assumed/confirmed/completed → revisit, whatever the plan
    says. Plan presence survives only as the message suffix.
  - Reopen refuses on declined/obsolete (steers to `task update --status`).
  - Reopen refuses on non-terminal statuses.
  - Reopen LEAVES an existing session→task binding alone (E-1968). It used to
    clear it silently; ED-1560 makes that column write-once.
  - `task spawn --reopen` is retired (E-1968) and refuses with a pointer at
    `session goto --resume --revisit`.
  - `task spawn` (no flag) on a reopenable terminal target points at that same
    route rather than at a reopen-then-spawn dance.
"""

from unittest.mock import patch

import click
import pytest

from endless import db


def _insert_session(
    *,
    pk: int,
    session_id: str,
    project_id: int,
    state: str = "working",
    task_id: int | None = None,
):
    db.execute(
        "INSERT INTO sessions (id, session_id, project_id, platform, state, "
        "started_at, task_id) "
        "VALUES (?, ?, ?, 'claude', ?, '2026-06-11T00:00:00', ?)",
        (pk, session_id, project_id, state, task_id),
    )


def _insert_task(
    *, pk: int, project_id: int, status: str = "assumed",
    plan: str | None = None,
):
    db.execute(
        "INSERT INTO tasks (id, project_id, title, status) "
        "VALUES (?, ?, 'test task', ?)",
        (pk, project_id, status),
    )
    if plan:
        # E-1531: the plan is a task_content row, not a tasks column.
        db.execute(
            "INSERT INTO task_content (task_id, name, content) VALUES (?, 'plan', ?)",
            (pk, plan),
        )


@pytest.fixture
def project_at_cwd(seeded_project_at_cwd):
    return {
        "project_root": seeded_project_at_cwd,
        "project_id": db.query(
            "SELECT id FROM projects WHERE path = ?",
            (str(seeded_project_at_cwd),),
        )[0]["id"],
    }


# ---------- reopen_item ----------


@pytest.mark.parametrize("status", ["assumed", "confirmed", "completed"])
def test_reopen_lands_revisit_from_every_reopenable_status(
    project_at_cwd, capsys, status,
):
    """E-1889: all three reopenable statuses land `revisit`, plan or no plan."""
    from endless.task_cmd import reopen_item

    _insert_task(
        pk=1000, project_id=project_at_cwd["project_id"],
        status=status, plan="# plan body\n",
    )

    reopen_item(1000)

    row = db.query("SELECT status FROM tasks WHERE id = ?", (1000,))[0]
    assert row["status"] == "revisit"

    captured = capsys.readouterr()
    assert "Updated E-1000" in captured.out
    assert f"{status} -> revisit" in captured.out


def test_reopen_without_plan_still_lands_revisit(project_at_cwd, capsys):
    """Text presence no longer branches the target status (E-1889) — it only
    survives as the message suffix, which still reports it honestly."""
    from endless.task_cmd import reopen_item

    _insert_task(
        pk=1001, project_id=project_at_cwd["project_id"],
        status="confirmed", plan=None,
    )

    reopen_item(1001)

    row = db.query("SELECT status FROM tasks WHERE id = ?", (1001,))[0]
    assert row["status"] == "revisit"

    captured = capsys.readouterr()
    assert "confirmed -> revisit" in captured.out
    assert "plan: absent" in captured.out


def test_reopen_with_plan_reports_the_plan_in_the_suffix(project_at_cwd, capsys):
    from endless.task_cmd import reopen_item

    _insert_task(
        pk=1004, project_id=project_at_cwd["project_id"],
        status="assumed", plan="# plan body\n",
    )

    reopen_item(1004)

    captured = capsys.readouterr()
    assert "plan: present" in captured.out


def test_reopen_completed_epic_does_not_cascade(project_at_cwd, capsys):
    from endless.task_cmd import reopen_item

    _insert_task(
        pk=1002, project_id=project_at_cwd["project_id"],
        status="completed", plan="plan",
    )
    # Insert a child to confirm cascade=False — child is unaffected.
    db.execute(
        "INSERT INTO tasks (id, project_id, title, status, parent_id) "
        "VALUES (1003, ?, 'child', 'confirmed', 1002)",
        (project_at_cwd["project_id"],),
    )

    reopen_item(1002)

    parent = db.query("SELECT status FROM tasks WHERE id = 1002")[0]
    child = db.query("SELECT status FROM tasks WHERE id = 1003")[0]
    assert parent["status"] == "revisit"
    assert child["status"] == "confirmed"


@pytest.mark.parametrize("status", ["ready", "unplanned", "underway",
                                    "unverified", "submitted", "revisit"])
def test_reopen_refuses_non_terminal_status(project_at_cwd, status):
    from endless.task_cmd import reopen_item

    _insert_task(
        pk=1100, project_id=project_at_cwd["project_id"],
        status=status, plan="plan",
    )

    with pytest.raises(click.ClickException) as exc:
        reopen_item(1100)
    msg = str(exc.value)
    assert f"is '{status}'" in msg
    assert "terminal" in msg

    row = db.query("SELECT status FROM tasks WHERE id = 1100")[0]
    assert row["status"] == status


@pytest.mark.parametrize("status", ["declined", "obsolete"])
def test_reopen_refuses_declined_obsolete_with_pointer(project_at_cwd, status):
    from endless.task_cmd import reopen_item

    _insert_task(
        pk=1110, project_id=project_at_cwd["project_id"],
        status=status, plan="plan",
    )

    with pytest.raises(click.ClickException) as exc:
        reopen_item(1110)
    msg = str(exc.value)
    assert f"is '{status}'" in msg
    assert "task update" in msg

    row = db.query("SELECT status FROM tasks WHERE id = 1110")[0]
    assert row["status"] == status


def test_reopen_unknown_id_errors(project_at_cwd):
    from endless.task_cmd import reopen_item

    with pytest.raises(click.ClickException) as exc:
        reopen_item(999999)
    assert "No task found" in str(exc.value)


def test_reopen_keeps_the_session_binding(project_at_cwd):
    """E-1968: reopen changes task state and nothing else.

    It used to emit `task.released` for whichever session held the task,
    clearing `task_id` with no mention in its output and a --help line
    ("no session binding") that read as "does not create one". That pointer is
    the only route back to the session's transcript — E-1917's was lost this
    way a week after landing, after which both resume paths reported the
    session had never claimed a task.
    """
    from endless.task_cmd import reopen_item

    _insert_task(
        pk=1200, project_id=project_at_cwd["project_id"],
        status="assumed", plan="plan",
    )
    _insert_session(
        pk=400, session_id="s-400",
        project_id=project_at_cwd["project_id"],
        task_id=1200,
    )

    reopen_item(1200)

    row = db.query(
        "SELECT task_id FROM sessions WHERE id = 400",
    )[0]
    assert row["task_id"] == 1200
    assert db.query(
        "SELECT status FROM tasks WHERE id = 1200"
    )[0]["status"] == "revisit"


def test_reopen_does_not_create_worktree(project_at_cwd):
    """Reopen is metadata-only. No worktree created/touched."""
    from endless.task_cmd import reopen_item

    _insert_task(
        pk=1300, project_id=project_at_cwd["project_id"],
        status="assumed", plan="plan",
    )

    with patch("endless.worktree_cmd.create_task_worktree") as wt_mock:
        reopen_item(1300)

    assert not wt_mock.called


# ---------- spawn --reopen is retired (E-1968) ----------


@pytest.mark.parametrize("flag", ["reopen", "new_session", "print_decision"])
def test_spawn_reopen_flags_are_retired_and_point_at_the_route(flag):
    """The flag still parses, and answers with where the capability went.

    Kept hidden-and-refusing (the `task start` precedent) rather than deleted so
    muscle memory gets a route instead of a click parse error. --new-session and
    --print-decision were --reopen-only modifiers and go with it.
    """
    from click.testing import CliRunner
    from endless.cli import task_cmd as task_group

    result = CliRunner().invoke(
        task_group, ["spawn", "E-1400", f"--{flag.replace('_', '-')}"]
    )
    assert result.exit_code != 0
    assert "retired" in result.output
    assert "endless session goto E-1400 --resume --revisit" in result.output


def test_spawn_plan_no_longer_accepts_reopen_kwargs():
    """The retirement reaches the callable, not just the CLI surface."""
    import inspect
    from endless.task_cmd import spawn_plan

    params = inspect.signature(spawn_plan).parameters
    for gone in ("reopen", "new_session", "print_decision"):
        assert gone not in params


def test_spawn_no_flag_terminal_target_routes_to_the_session(project_at_cwd, monkeypatch):
    """E-1968 §6: `task spawn E-X` on assumed/confirmed/completed no longer
    offers `task reopen E-X` first.

    That route was the trap: reopen moves the task to `revisit`, which is
    OUTSIDE _CLAIM_REQUIRES_FORCE, so the follow-up plain spawn proceeded with
    no prompt at all — the message walked the user around its own guard.
    """
    from endless.task_cmd import spawn_plan

    monkeypatch.setenv("TMUX", "fake")
    # E-2385: a spawn needs Endless's task-session server, not just tmux.
    monkeypatch.setattr("endless.tmux_cmd.tasks_server", lambda: ("/s/endless-tasks", "tasks"))

    _insert_task(
        pk=1600, project_id=project_at_cwd["project_id"],
        status="assumed", plan="plan",
    )

    with pytest.raises(click.ClickException) as exc:
        spawn_plan(1600)
    msg = str(exc.value)
    assert "assumed" in msg
    assert "endless session goto E-1600 --resume --revisit" in msg
    assert "--reopen" not in msg
    assert "endless task reopen" not in msg


# ---------- the background-session gate is unaffected by the revisit target ----


def test_any_session_can_claim_a_reopened_task(project_at_cwd):
    """E-1889 put `revisit` in the claim-promotion set, so a reopened task is
    claimable rather than a dead end.

    This replaces a PAIR of tests. The other pinned a second gate: a
    `kind=background` session was refused anything that was not human-approved
    `ready` work, so a reopen could not hand unapproved work to an unattended
    loop. E-2074 removed background agents, and with them the only session kind
    that gate could ever fire on — there is no unattended claimer left to
    refuse. What remains is this: `revisit` is claimable.
    """
    from endless.task_cmd import claim_item, reopen_item

    _insert_task(
        pk=1710, project_id=project_at_cwd["project_id"],
        status="assumed", plan="plan",
    )
    reopen_item(1710)
    assert db.query(
        "SELECT status FROM tasks WHERE id = 1710"
    )[0]["status"] == "revisit"

    _insert_session(
        pk=510, session_id="s-510", project_id=project_at_cwd["project_id"],
    )

    with patch("endless.task_cmd._resolve_session_id_with_prompt",
               return_value=510):
        claim_item(1710)

    assert db.query(
        "SELECT status FROM tasks WHERE id = 1710"
    )[0]["status"] == "underway"


def test_spawn_no_flag_unverified_names_the_reopen_route(project_at_cwd, monkeypatch):
    """`task spawn` on unverified routes to a reopen, not to a flag.

    E-1968 made this point at `--force` rather than `--reopen`; E-2093 removed
    the demotion bypass from both verbs, so what a settled task costs to pick
    back up is now an explicit status transition — the same one `claim`'s
    refusal names, so the two verbs stop disagreeing.

    `--revisit` stays out: it is a `session goto` flag, and it is offered only
    on the reopenable subset. `unverified` is not in it.
    """
    from endless.task_cmd import spawn_plan

    monkeypatch.setenv("TMUX", "fake")
    # E-2385: a spawn needs Endless's task-session server, not just tmux.
    monkeypatch.setattr("endless.tmux_cmd.tasks_server", lambda: ("/s/endless-tasks", "tasks"))

    _insert_task(
        pk=1610, project_id=project_at_cwd["project_id"],
        status="unverified", plan="plan",
    )

    with pytest.raises(click.ClickException) as exc:
        spawn_plan(1610)
    msg = str(exc.value)
    assert "unverified" in msg
    assert "endless task update E-1610 --status revisit" in msg
    assert "endless task spawn E-1610" in msg
    assert "--force" not in msg
    assert "--revisit" not in msg


def test_spawn_force_still_demotes_but_warns(project_at_cwd, monkeypatch, capsys):
    """E-2093: `spawn --force` works for one release and warns as it goes.

    It only ever spelled the status demotion — unlike `claim --force`, which
    spelled a second decision too — so its warning names one replacement route,
    not two.
    """
    from endless.task_cmd import spawn_plan

    monkeypatch.setenv("TMUX", "fake")
    # E-2385: a spawn needs Endless's task-session server, not just tmux.
    monkeypatch.setattr("endless.tmux_cmd.tasks_server", lambda: ("/s/endless-tasks", "tasks"))

    _insert_task(
        pk=1611, project_id=project_at_cwd["project_id"],
        status="unverified", plan="plan",
    )

    # The spawn is made to die at the launch, so no window opens. It used to
    # die there on its own, against a fake $TMUX, and no longer does: the
    # launcher now succeeds under the suite's isolated tmux environment.
    # What is being pinned is upstream of the launch: the warning fired, and
    # the settled-status gate let the call through.
    def _no_launch():
        raise RuntimeError("launch stubbed out by the test")

    monkeypatch.setattr("endless.task_cmd._claude_binary", _no_launch)
    with pytest.raises(Exception):
        spawn_plan(1611, force=True)

    err = capsys.readouterr().err
    assert "`endless task spawn --force` is deprecated" in err
    assert "endless task update E-1611 --status revisit" in err
    assert db.query(
        "SELECT status FROM tasks WHERE id = 1611"
    )[0]["status"] == "underway"


# ---------- reopening a landed task for post-land code (E-2713) ----------

CODE = {"fingerprint": "fp1", "head": "abc", "files": ["src/x.py", "internal/y.go"]}
NO_CODE = {"fingerprint": "empty", "head": "abc", "files": []}


@pytest.fixture
def branch(monkeypatch):
    """Stub the task branch's code since the land; default: two files."""
    from endless import plan_items
    state = {"fp": CODE}
    monkeypatch.setattr(plan_items, "branch_code", lambda task_id: state["fp"])
    return state


@pytest.fixture
def as_agent(monkeypatch):
    from endless import agent_env
    monkeypatch.setattr(agent_env, "present", lambda env=None: True)


def _landed(project_at_cwd, pk=1500, type_slug="todo"):
    _insert_task(pk=pk, project_id=project_at_cwd["project_id"],
                 status="landed", plan="# plan\n")
    db.execute(
        "UPDATE tasks SET type_id = (SELECT id FROM task_types WHERE slug = ?) "
        "WHERE id = ?", (type_slug, pk))
    return pk


def _ledger_payloads(kind):
    import json
    from pathlib import Path
    out = []
    for f in Path(".endless/db-ledger").glob("*.jsonl"):
        for line in f.read_text().splitlines():
            evt = json.loads(line)
            if evt.get("kind") == kind:
                out.append(evt["payload"])
    return out


def test_reopen_landed_with_code_goes_to_underway_keeping_binding(
        project_at_cwd, branch, capsys):
    from endless.task_cmd import reopen_item
    tid = _landed(project_at_cwd)
    _insert_session(pk=500, session_id="s-500",
                    project_id=project_at_cwd["project_id"], task_id=tid)

    reopen_item(tid)

    assert db.query("SELECT status FROM tasks WHERE id = ?", (tid,))[0]["status"] == "underway"
    assert db.query("SELECT task_id FROM sessions WHERE id = 500")[0]["task_id"] == tid
    out = capsys.readouterr().out
    assert "landed -> underway" in out
    assert "lands it again" in out


def test_reopen_landed_records_the_approval_and_the_files(project_at_cwd, branch):
    from endless.task_cmd import reopen_item
    tid = _landed(project_at_cwd)
    reopen_item(tid, "user")
    rows = [p for p in _ledger_payloads("task.status_changed")
            if p.get("new_status") == "underway"]
    assert rows, "no landed → underway event in the ledger"
    assert rows[-1]["approved_by"] == "user"
    assert rows[-1]["changed_files"] == ["src/x.py", "internal/y.go"]


def test_reopen_landed_keeps_a_bugfix_a_bugfix(project_at_cwd, branch):
    from endless.task_cmd import reopen_item
    tid = _landed(project_at_cwd, type_slug="bugfix")
    reopen_item(tid)
    row = db.query(
        "SELECT t.status, tt.slug FROM tasks t JOIN task_types tt ON tt.id = t.type_id "
        "WHERE t.id = ?", (tid,))[0]
    assert (row["status"], row["slug"]) == ("underway", "bugfix")


def test_agent_reopen_of_landed_needs_by_user(project_at_cwd, branch, as_agent):
    from endless.task_cmd import reopen_item
    tid = _landed(project_at_cwd)
    with pytest.raises(click.ClickException) as exc:
        reopen_item(tid)
    msg = str(exc.value)
    assert "--by user" in msg and "src/x.py" in exc.value.detail
    assert db.query("SELECT status FROM tasks WHERE id = ?", (tid,))[0]["status"] == "landed"

    with pytest.raises(click.ClickException):
        reopen_item(tid, "ES-12")
    assert db.query("SELECT status FROM tasks WHERE id = ?", (tid,))[0]["status"] == "landed"

    reopen_item(tid, "user")
    assert db.query("SELECT status FROM tasks WHERE id = ?", (tid,))[0]["status"] == "underway"


def test_reopen_landed_without_code_is_refused(project_at_cwd, branch):
    from endless.task_cmd import reopen_item
    branch["fp"] = NO_CODE
    tid = _landed(project_at_cwd)
    with pytest.raises(click.ClickException) as exc:
        reopen_item(tid, "user")
    assert "--status revisit" in str(exc.value)
    assert db.query("SELECT status FROM tasks WHERE id = ?", (tid,))[0]["status"] == "landed"


def test_by_is_refused_off_a_landed_task(project_at_cwd):
    from endless.task_cmd import reopen_item
    _insert_task(pk=1600, project_id=project_at_cwd["project_id"],
                 status="assumed", plan="plan")
    with pytest.raises(click.ClickException) as exc:
        reopen_item(1600, "user")
    assert "only to reopening a `landed` task" in str(exc.value)
    assert db.query("SELECT status FROM tasks WHERE id = 1600")[0]["status"] == "assumed"
