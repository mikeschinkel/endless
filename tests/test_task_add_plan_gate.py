"""E-2711: a todo or bugfix is filed with a plan; unplanned work is filed as a
plan task, with --spawn or --no-spawn stated every time."""

import click
import pytest
from click.testing import CliRunner

from endless import db, task_cmd
from endless.cli import main as cli

MIN = task_cmd.MIN_PLAN_CHARS

pytestmark = pytest.mark.do_task_plan_rule


def _count() -> int:
    return db.query("SELECT COUNT(*) AS n FROM tasks")[0]["n"]


def _add(*args):
    return CliRunner().invoke(cli, ["task", "add", *args])


@pytest.fixture
def no_spawn_calls(monkeypatch):
    spawned = []
    monkeypatch.setattr(task_cmd, "spawn_filed_plan_task", spawned.append)
    return spawned


# ── task add: the plan gate ────────────────────────────────────────────────

@pytest.mark.parametrize("type_args", [[], ["--type", "todo"], ["--type", "bugfix"]])
def test_a_do_task_without_a_plan_is_refused(seeded_project_at_cwd, type_args):
    before = _count()
    result = _add("Add a thing", "--description", "d", *type_args)
    assert result.exit_code != 0
    assert "--type plan --brief" in result.output
    assert "--plan-file" in result.output
    assert "Nothing was created" in result.output
    assert _count() == before


def test_a_short_plan_is_refused_naming_its_length(seeded_project_at_cwd):
    before = _count()
    result = _add("Add a thing", "--description", "d", "--plan", "x" * (MIN - 1))
    assert result.exit_code != 0
    assert f"at least {MIN} characters; this one is {MIN - 1}" in result.output
    assert _count() == before


def test_whitespace_does_not_count_toward_the_minimum(seeded_project_at_cwd):
    result = _add("Add a thing", "--description", "d",
                  "--plan", "   " + "x" * (MIN - 1) + "\n\n")
    assert result.exit_code != 0


def test_a_plan_at_the_minimum_files(seeded_project_at_cwd):
    result = _add("Add a thing", "--description", "d", "--plan", "x" * MIN,
                  "--complexity", "low", "--risk", "low")
    assert result.exit_code == 0, result.output


def test_the_refusal_holds_for_a_person_and_an_agent(seeded_project_at_cwd, monkeypatch):
    from endless import agent_help
    for agent in (False, True):
        monkeypatch.setattr(agent_help, "agent_facing", lambda a=agent: a)
        result = _add("Add a thing", "--description", "d", "--type", "bugfix")
        assert result.exit_code != 0
        assert "--type plan --brief" in result.output


def test_an_explicit_status_does_not_escape_the_gate(seeded_project_at_cwd):
    result = _add("Add a thing", "--description", "d", "--status", "revisit")
    assert result.exit_code != 0
    assert "--type plan --brief" in result.output


@pytest.mark.parametrize("type_args", [
    ["--type", "research", "--justification", "j", "--brief", "b"],
    ["--type", "brainstorm", "--brief", "b"],
    ["--type", "epic"],
])
def test_other_types_file_without_a_plan(seeded_project_at_cwd, type_args):
    result = _add("Explore a thing", "--description", "d", *type_args)
    assert result.exit_code == 0, result.output


def test_internal_creators_still_file_without_a_plan(seeded_project_at_cwd):
    # Session resume's container task goes through add_item, not the CLI gate.
    item_id = task_cmd.add_item("Add a container", description="d",
                                status="underway", force=True)
    assert item_id


# ── task add: --spawn / --no-spawn ─────────────────────────────────────────

def test_a_plan_task_needs_spawn_or_no_spawn(seeded_project_at_cwd, no_spawn_calls,
                                            monkeypatch):
    from endless import agent_help
    before = _count()
    args = ("Add a widget cache", "--type", "plan", "--description", "d", "--brief", "b")
    result = _add(*args)
    assert result.exit_code != 0
    assert "exactly one of --spawn or --no-spawn" in result.output
    assert "--no-spawn to start it later" in result.output
    monkeypatch.setattr(agent_help, "agent_facing", lambda: True)
    result = _add(*args)
    assert result.exit_code != 0
    assert "Ask your user" in result.output
    assert _count() == before


def test_spawn_and_no_spawn_together_are_refused(seeded_project_at_cwd, no_spawn_calls):
    before = _count()
    result = _add("Add a widget cache", "--type", "plan", "--description", "d",
                  "--brief", "b", "--spawn", "--no-spawn")
    assert result.exit_code != 0
    assert "contradict" in result.output
    assert _count() == before and not no_spawn_calls


@pytest.mark.parametrize("flag", ["--spawn", "--no-spawn"])
def test_spawn_flags_are_only_for_plan_tasks(seeded_project_at_cwd, flag):
    result = _add("Add a thing", "--description", "d", "--plan", "x" * MIN, flag)
    assert result.exit_code != 0
    assert f"{flag} applies only to --type plan" in result.output


# ── task update ────────────────────────────────────────────────────────────

def _plan_task() -> int:
    return task_cmd.add_item(title="Add a widget cache", description="d",
                             task_type="plan", brief="b")


def test_retyping_to_a_do_type_without_a_plan_is_refused(seeded_project_at_cwd):
    item_id = _plan_task()
    for target in ("todo", "bugfix"):
        with pytest.raises(click.ClickException, match="needs a plan"):
            task_cmd.update_plan(item_id, task_type=target)


def test_retyping_with_a_short_stored_plan_is_refused(seeded_project_at_cwd):
    item_id = _plan_task()
    task_cmd.update_plan(item_id, plan="short", keep_status=True)
    with pytest.raises(click.ClickException, match=f"at least {MIN}"):
        task_cmd.update_plan(item_id, task_type="todo")


def test_retyping_with_a_plan_in_the_same_call_passes(seeded_project_at_cwd):
    item_id = _plan_task()
    task_cmd.update_plan(item_id, task_type="todo", plan="x" * MIN,
                         complexity="low", risk="low")


def test_a_short_plan_written_to_a_todo_is_refused(seeded_project_at_cwd):
    item_id = task_cmd.add_item("Add a thing", description="d", plan="x" * MIN)
    with pytest.raises(click.ClickException, match=f"this one is 5"):
        task_cmd.update_plan(item_id, plan="short")


def test_clearing_a_todos_plan_stays_allowed(seeded_project_at_cwd):
    item_id = task_cmd.add_item("Add a thing", description="d", plan="x" * MIN)
    task_cmd.update_plan(item_id, plan="")
    result = CliRunner().invoke(cli, ["task", "update", f"E-{item_id}",
                                      "--plan", "x" * MIN])
    assert result.exit_code == 0, result.output
    result = CliRunner().invoke(cli, ["task", "update", f"E-{item_id}",
                                      "--clear", "plan"])
    assert result.exit_code == 0, result.output


def test_retyping_to_plan_spawns_nothing(seeded_project_at_cwd, no_spawn_calls):
    # An unplanned todo from before this rule (add_item has no CLI gate).
    item_id = task_cmd.add_item("Add a thing", description="d")
    task_cmd.update_plan(item_id, task_type="plan", brief="b")
    assert not no_spawn_calls
