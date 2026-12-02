"""The Python side of the task-type table (E-2323).

`endless.task_types` is a pass-through client for `endless-go task-type`, as
`endless.statuses` is for `task-status`. These tests pin what makes it a client
rather than a second table: every answer comes from the Go command, and the
Python code holds no list of types and compares against no type's name
(ED-1623). The table's CONTENT is asserted in internal/tasktype's tests, not
here, beyond a few facts the routed call sites depend on.
"""

import re
import subprocess
from pathlib import Path

from endless import task_types


def _go(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [task_types._binary(), "task-type", *args],
        capture_output=True, text=True,
    )


def _properties() -> list[str]:
    return _go("properties").stdout.split()


def test_slugs_match_the_go_command():
    assert task_types.TASK_TYPES == tuple(_go("slugs").stdout.split())


def test_get_and_has_agree_with_the_go_command_for_every_property():
    """Walked over the table, not a hand-listed set: a property or type added
    in Go is covered here the moment it exists."""
    for prop in _properties():
        for slug in task_types.TASK_TYPES:
            value = task_types.get(prop, slug)
            assert value == _go("get", prop, slug).stdout.strip(), (prop, slug)
            assert task_types.has(prop, value, slug), (prop, slug)
            assert slug in task_types.with_(prop, value), (prop, slug)


def test_an_untyped_task_has_no_property_value():
    for prop in _properties():
        assert not task_types.has(prop, "true", "")
        assert not task_types.has(prop, "true", None)


def test_sql_list_quotes_the_with_set():
    expected = ",".join(f"'{s}'" for s in task_types.with_("lane", "verification"))
    assert task_types.sql_list("lane", "verification") == expected


def test_routed_facts_hold():
    """The facts the routed Python checks rely on, read through the client."""
    assert task_types.with_("deliverable", "outcome") == ("research", "brainstorm")
    assert task_types.with_("plan_target", "true") == ("todo", "bugfix")
    assert task_types.with_("converts_on_approval", "true") == ("plan",)
    assert task_types.with_("collects_shipments", "true") == ("release",)
    assert task_types.with_("ships_in_release", "true") == ("todo", "bugfix")
    assert task_types.with_("interaction", "collaborative") == (
        "research", "epic", "brainstorm", "plan")


# The modules E-2323 routed. A slug compared against, or a tuple of slugs, in
# any of them is a type-name branch that should ask the table instead.
_ROUTED = ["task_cmd.py", "cli.py", "releases.py", "session_cmd.py", "worktree_cmd.py"]
_SLUGS = "todo|bugfix|research|brainstorm|epic|release|plan"
_BRANCH = re.compile(
    rf"""(==|!=|\bin\s*\(|\bnot in\s*\()\s*["']({_SLUGS})["']"""
    rf"""|["']({_SLUGS})["']\s*(==|!=)"""
    rf"""|slug\s*(=|!=)\s*'({_SLUGS})'"""
    rf"""|\(\s*["']({_SLUGS})["']\s*,\s*["']({_SLUGS})["']""")
# `plan` and `notes` are also content-field names, compared as such.
_CONTENT_FIELD = re.compile(r"""\bname in \("plan", "notes"\)|\bslug == "plan" and slug in show_content""")


def test_routed_modules_branch_on_no_type_name():
    src = Path(task_types.__file__).parent
    offenders = []
    for name in _ROUTED:
        for n, line in enumerate((src / name).read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            if _BRANCH.search(line) and not _CONTENT_FIELD.search(line):
                offenders.append(f"{name}:{n}: {line.strip()}")
    assert not offenders, "type-name branches:\n" + "\n".join(offenders)
