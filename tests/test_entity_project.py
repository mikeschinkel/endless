"""E-2216: an event about an existing task takes its project from the task.

The Go half (endless-go event emit derives the project, ledger and repo from
the entity; the same-project parent guard) is covered in
internal/eventcmd/entity_project_test.go and internal/events/parent_project_test.go.
These cover the Python half: commands stop sending the cwd project, `task move
--children-of` records its moves as events, and the home directory is never
registered.
"""

import json
import os
from pathlib import Path

import click
import pytest

from endless import db, register, task_cmd


def _add_task(title: str, parent_id: int | None = None, phase: str = "now") -> int:
    cur = db.execute(
        "INSERT INTO tasks (project_id, title, status, type_id, phase, "
        "parent_id, created_at) "
        "VALUES ((SELECT id FROM projects WHERE name = 'test'), ?, 'ready', "
        "(SELECT id FROM task_types WHERE slug = 'todo'), ?, ?, datetime('now'))",
        (title, phase, parent_id),
    )
    return cur.lastrowid


def _parent_of(task_id: int) -> int | None:
    return db.query("SELECT parent_id FROM tasks WHERE id = ?", (task_id,))[0]["parent_id"]


def _ledger(root: Path) -> list[dict]:
    out = []
    for seg in sorted((root / ".endless" / "db-ledger").glob("*.jsonl")):
        out += [json.loads(line) for line in seg.read_text().splitlines() if line]
    return out


def test_update_from_outside_any_project_still_emits(seeded_project_at_cwd, tmp_path, monkeypatch):
    """`task update E-N` used to resolve the cwd's project just to stamp the
    event, so it refused outside a registered project and mis-stamped inside
    another one. The task now decides."""
    tid = _add_task("owned by test")
    elsewhere = tmp_path / "not-a-project"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    task_cmd.update_plan(tid, description="edited from elsewhere")

    row = db.query("SELECT description FROM tasks WHERE id = ?", (tid,))
    assert row[0]["description"] == "edited from elsewhere"
    updates = [e for e in _ledger(seeded_project_at_cwd)
               if e["kind"] == "task.fields_updated" and e["entity"]["id"] == str(tid)]
    assert updates and all(e["project"] == "test" for e in updates)


def test_children_of_moves_each_child_by_event(seeded_project_at_cwd):
    source = _add_task("source parent")
    target = _add_task("target parent")
    kids = [_add_task(f"child {i}", parent_id=source) for i in range(2)]

    task_cmd.move_task(children_of=source, parent=target)

    assert [_parent_of(k) for k in kids] == [target, target]
    moved = {e["entity"]["id"] for e in _ledger(seeded_project_at_cwd)
             if e["kind"] == "task.moved"}
    assert moved == {str(k) for k in kids}


def test_children_of_refuses_a_maybe_child_before_moving_any(seeded_project_at_cwd):
    source = _add_task("source parent")
    target = _add_task("target parent")
    first = _add_task("committed child", parent_id=source)
    # A pre-rule maybe child, inserted directly as legacy data would be.
    maybe = _add_task("maybe child", parent_id=source, phase="maybe")

    with pytest.raises(click.ClickException):
        task_cmd.move_task(children_of=source, parent=target)

    assert _parent_of(first) == source
    assert _parent_of(maybe) == source


def test_register_refuses_the_home_directory(isolated_env):
    home = Path(os.environ["HOME"])  # isolated_env points HOME at a tmp dir
    with pytest.raises(click.ClickException) as exc:
        register.register_project(home, name="home")
    assert "home directory" in exc.value.message
    assert not db.query("SELECT 1 FROM projects WHERE name = 'home'")
