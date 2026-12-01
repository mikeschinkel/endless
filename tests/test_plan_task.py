"""E-2664: the plan task type — filed with a brief, spawned to be planned with
the user, and converted to its do type when its plan is approved."""

import shutil
import subprocess
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from endless import db, plan_items, task_cmd


def _row(item_id: int) -> dict:
    return dict(db.query(
        "SELECT t.status, tt.slug AS type, bt.slug AS becomes FROM tasks t "
        "LEFT JOIN task_types tt ON tt.id = t.type_id "
        "LEFT JOIN task_types bt ON bt.id = t.becomes_type_id WHERE t.id = ?",
        (item_id,))[0])


def _plan_task(**kw) -> int:
    args = dict(title="Add a widget cache", description="d", task_type="plan",
                brief="Make repeated widget reads fast.")
    args.update(kw)
    return task_cmd.add_item(**args)


# ---------------------------------------------------------------------------
# Filing
# ---------------------------------------------------------------------------

def test_a_plan_task_needs_a_brief(seeded_project_at_cwd):
    with pytest.raises(click.ClickException, match="filed with a brief"):
        _plan_task(brief=None)


def test_a_plan_task_files_with_its_brief_and_proposal(seeded_project_at_cwd):
    item_id = _plan_task(becomes="bugfix")
    assert _row(item_id) == {"status": "unplanned", "type": "plan", "becomes": "bugfix"}
    assert db.task_content(item_id)["brief"] == "Make repeated widget reads fast."


def test_becomes_is_only_for_plan_tasks(seeded_project_at_cwd):
    with pytest.raises(click.ClickException, match="only to a plan task"):
        task_cmd.add_item(title="Add a thing", description="d", becomes="todo")


@pytest.mark.parametrize("target", ["research", "brainstorm", "epic", "plan"])
def test_a_plan_task_becomes_only_a_do_type(seeded_project_at_cwd, target):
    with pytest.raises(click.ClickException, match="can become only todo or bugfix"):
        _plan_task(becomes=target)


def test_no_spawn_is_only_for_plan_tasks(seeded_project_at_cwd):
    from endless.cli import main as cli
    result = CliRunner().invoke(cli, ["task", "add", "Add a thing",
                                      "--description", "d", "--no-spawn"])
    assert result.exit_code != 0
    assert "--no-spawn applies only to --type plan" in result.output


def test_filing_a_plan_task_spawns_it_only_on_spawn(seeded_project_at_cwd, monkeypatch):
    # E-2711: --spawn or --no-spawn is required; only --spawn spawns.
    from endless.cli import main as cli
    spawned = []
    monkeypatch.setattr(task_cmd, "spawn_filed_plan_task", spawned.append)
    base = ["task", "add", "Add a widget cache", "--type", "plan",
            "--description", "d", "--brief", "Make reads fast."]
    assert CliRunner().invoke(cli, base + ["--spawn"]).exit_code == 0
    assert CliRunner().invoke(cli, base + ["--no-spawn"]).exit_code == 0
    assert len(spawned) == 1


def test_a_failed_filing_spawn_keeps_the_task(seeded_project_at_cwd, monkeypatch, capsys):
    item_id = _plan_task()

    def refuse(*a, **k):
        raise click.ClickException("tmux is not running")
    monkeypatch.setattr(task_cmd, "spawn_plan", refuse)
    task_cmd.spawn_filed_plan_task(item_id)
    assert _row(item_id)["type"] == "plan"
    err = capsys.readouterr().err
    assert f"endless task spawn E-{item_id}" in err


# ---------------------------------------------------------------------------
# Starting: spawned on its brief, never claimed or primed
# ---------------------------------------------------------------------------

def test_a_briefed_plan_task_is_spawnable(seeded_project_at_cwd):
    task_cmd._require_spawnable(_plan_task(), "spawn")


def test_claim_and_prime_refuse_a_plan_task(seeded_project_at_cwd):
    item_id = _plan_task()
    with pytest.raises(click.ClickException, match="planned before it is started"):
        task_cmd.claim_item(item_id, unattended=True)
    with pytest.raises(click.ClickException, match="Cannot prime .*: it is a plan task"):
        task_cmd.prime_task(item_id)


def test_spawning_a_plan_task_claims_nothing(seeded_project_at_cwd, monkeypatch, tmp_path):
    from endless import worktree_cmd
    item_id = _plan_task()
    calls, rendered = [], {}
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which",
                        lambda name: "/usr/bin/tmux" if name == "tmux" else real_which(name))
    monkeypatch.setattr("endless.tmux_cmd.tasks_server", lambda: ("/s/endless-tasks", "tasks"))
    monkeypatch.setattr(task_cmd, "_claude_binary", lambda: "claude")
    monkeypatch.setattr(task_cmd, "_check_task_ownership", lambda *a, **k: None)
    monkeypatch.setattr(task_cmd, "_check_prior_claim", lambda *a, **k: None)
    monkeypatch.setattr(task_cmd, "_open_questions", lambda item_id: [])
    monkeypatch.setattr(task_cmd, "_current_endless_session_id", lambda: None)
    monkeypatch.setattr(task_cmd, "_branch_for_worktree", lambda p: "br")
    monkeypatch.setattr(worktree_cmd, "create_task_worktree",
                        lambda i, r: (tmp_path / "wt", True))
    monkeypatch.setattr(task_cmd, "render_handoff",
                        lambda *a, **k: rendered.update(k) or "HANDOFF")
    monkeypatch.setattr(task_cmd, "_perform_claim_work",
                        lambda **k: pytest.fail("a plan task was claimed"))
    real_run = subprocess.run

    def run(cmd, **kw):
        if "spawn-window" in cmd:
            return calls.append(list(cmd))
        return real_run(cmd, **kw)
    monkeypatch.setattr(subprocess, "run", run)
    task_cmd.spawn_plan(item_id, no_refocus=True)
    cmd = [c for c in calls if "spawn-window" in c][0]
    assert "--no-refocus" in cmd
    assert rendered["task_type"] == "plan"
    assert _row(item_id)["status"] == "unplanned"


def test_the_plan_handoff_names_the_proposal(seeded_project_at_cwd):
    item_id = _plan_task(becomes="todo")
    text = task_cmd.render_handoff(item_id, "Add a widget cache", task_type="plan")
    assert "to **plan** this task" in text
    assert "The filer proposed `todo`" in text


# ---------------------------------------------------------------------------
# Retyping
# ---------------------------------------------------------------------------

def test_an_unplanned_todo_becomes_a_plan_task(seeded_project_at_cwd):
    item_id = task_cmd.add_item(title="Add a thing", description="d")
    task_cmd.update_plan(item_id, task_type="plan", brief="What is asked.")
    assert _row(item_id) == {"status": "unplanned", "type": "plan", "becomes": "todo"}


def test_retyping_to_plan_needs_a_brief(seeded_project_at_cwd):
    item_id = task_cmd.add_item(title="Add a thing", description="d")
    with pytest.raises(click.ClickException, match="filed with a brief"):
        task_cmd.update_plan(item_id, task_type="plan")


def test_research_never_becomes_a_plan_task(seeded_project_at_cwd):
    item_id = task_cmd.add_item(title="Compare things", description="d",
                                task_type="research", justification="j",
                                brief="b")
    with pytest.raises(click.ClickException, match="Only an unplanned todo or bugfix"):
        task_cmd.update_plan(item_id, task_type="plan")


@pytest.mark.do_task_plan_rule
def test_retyping_a_plan_task_away_clears_its_proposal(seeded_project_at_cwd):
    item_id = _plan_task(becomes="bugfix")
    # E-2711: a retype onto a do type carries its plan.
    task_cmd.update_plan(item_id, task_type="todo", plan="p" * task_cmd.MIN_PLAN_CHARS,
                         complexity="low", risk="low")
    row = _row(item_id)
    assert (row["type"], row["becomes"]) == ("todo", None)


# ---------------------------------------------------------------------------
# Approval converts
# ---------------------------------------------------------------------------

def _planned(tmp_path, becomes="todo", items=True) -> int:
    item_id = _plan_task(becomes=becomes)
    if items:
        f = tmp_path / "items.toml"
        f.write_text('[[item]]\nstatement = "Repeated reads hit the cache"\n')
        plan_items.apply_items_file(item_id, str(f))
    task_cmd.update_plan(item_id, plan="# Plan\nCache it.", complexity="low", risk="low")
    assert _row(item_id)["status"] == "submitted"
    return item_id


@pytest.fixture
def no_send(monkeypatch):
    sent = []
    monkeypatch.setattr(task_cmd, "_offer_do_handoff",
                        lambda *a: sent.append(a))
    return sent


def test_approve_converts_to_the_proposed_type(seeded_project_at_cwd, tmp_path, no_send):
    item_id = _planned(tmp_path, becomes="bugfix")
    task_cmd.approve_item(item_id, include_plan_items=True)
    assert _row(item_id) == {"status": "ready", "type": "bugfix", "becomes": None}
    assert no_send[0][2] == "bugfix"


def test_approve_ratifies_another_type(seeded_project_at_cwd, tmp_path, no_send):
    item_id = _planned(tmp_path, becomes="bugfix")
    task_cmd.approve_item(item_id, include_plan_items=True, becomes="todo")
    assert _row(item_id)["type"] == "todo"


def test_approve_refuses_with_nothing_proposed(seeded_project_at_cwd, tmp_path, no_send):
    item_id = _planned(tmp_path, becomes=None)
    with pytest.raises(click.ClickException, match="nobody has proposed"):
        task_cmd.approve_item(item_id, include_plan_items=True)
    assert _row(item_id)["type"] == "plan"


def test_approve_refuses_a_plan_with_no_items(seeded_project_at_cwd, tmp_path, no_send):
    item_id = _planned(tmp_path, items=False)
    with pytest.raises(click.ClickException, match="needs at least one deliverable"):
        task_cmd.approve_item(item_id, include_plan_items=True)
    assert _row(item_id) == {"status": "submitted", "type": "plan", "becomes": "todo"}


def test_becomes_on_approve_is_only_for_plan_tasks(seeded_project_at_cwd):
    item_id = task_cmd.add_item(title="Add a thing", description="d")
    with pytest.raises(click.ClickException, match="only to a plan task"):
        task_cmd.approve_item(item_id, becomes="todo")


# ---------------------------------------------------------------------------
# The handoff sent at approval
# ---------------------------------------------------------------------------

@pytest.fixture
def handoff_env(seeded_project_at_cwd, monkeypatch):
    monkeypatch.setattr(task_cmd, "_planning_session", lambda i: 42)
    monkeypatch.setattr(task_cmd, "_do_handoff_message", lambda *a: "THE HANDOFF")
    runs = []

    def run(verdict, code):
        def fake(cmd, **kw):
            runs.append(list(cmd))
            return SimpleNamespace(returncode=code, stdout=verdict + "\n", stderr="")
        monkeypatch.setattr(subprocess, "run", fake)
    return runs, run


def test_yes_sends_the_handoff_unasked(handoff_env, capsys):
    runs, run = handoff_env
    run("DELIVERED", 0)
    task_cmd._offer_do_handoff(7, "t", "todo", assume_yes=True)
    cmd = runs[0]
    assert "session-send" in cmd
    assert cmd[cmd.index("--session") + 1] == "42"
    assert "Sent the todo handoff to ES-42" in capsys.readouterr().out


def test_declining_the_send_says_how_to_start_the_session(handoff_env, monkeypatch, capsys):
    runs, run = handoff_env
    run("DELIVERED", 0)
    monkeypatch.setattr(click, "confirm", lambda *a, **k: False)
    task_cmd._offer_do_handoff(7, "t", "todo", assume_yes=False)
    assert runs == []
    assert "endless task claim E-7" in capsys.readouterr().out


def test_a_failed_send_warns_and_the_approval_stands(handoff_env, capsys):
    _, run = handoff_env
    run("NOT_FOUND", 1)
    task_cmd._offer_do_handoff(7, "t", "todo", assume_yes=True)
    err = capsys.readouterr().err
    assert "was not sent to ES-42" in err
    assert "endless task claim E-7" in err


def test_the_sent_handoff_says_to_claim_first(seeded_project_at_cwd, monkeypatch):
    monkeypatch.setattr(task_cmd, "_worktree_for_task", lambda i: None)
    item_id = task_cmd.add_item(title="Add a thing", description="d")
    text = task_cmd._do_handoff_message(item_id, "Add a thing", "todo")
    head, _, body = text.partition("\n---\n")
    assert f"endless task claim E-{item_id} --db main" in head
    assert "is now a todo task" in head
    assert "take this task end to end" in body


def test_submit_proposes_the_type(seeded_project_at_cwd):
    item_id = _plan_task()
    task_cmd.update_plan(item_id, plan="# Plan", complexity="low", risk="low",
                         keep_status=True)
    task_cmd.submit_item(item_id, becomes="bugfix")
    assert _row(item_id) == {"status": "submitted", "type": "plan", "becomes": "bugfix"}
