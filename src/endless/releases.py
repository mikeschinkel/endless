"""Releases: auto-joining work to a project's open release (E-2687).

A release is a task of type `release`. The tasks that ship in it link to it
with `ships_in`, which gates the release exactly as `blocked_by` gates a
dependent: it cannot be claimed, spawned or landed until every task that ships
in it is finished. Grouping work this way avoids several releases in a row that
could have been one.

All of it is offered, not owned. Only a project whose `.endless/config.json`
says `"releases": "on"` gets any of this; anywhere else `task add` and phase
changes never create or link a release.

In an opted-in project, a `todo` or `bugfix` that is filed at `now` or
`urgent`, or later promoted there, JOINS an open release:

- `--release E-NNNN` joins the named one, which must be an open release task in
  the same project;
- `--no-release` records that the task changes nothing that ships, and it never
  joins, now or on a later promotion;
- otherwise it joins the single unfrozen open release, or creates one titled
  "Next release" when there is none, and is refused when there are several,
  naming them.

A release is FROZEN once it is claimed: an open release whose status is in the
`active` group (`underway` and later). Nothing joins a frozen release
automatically; the work goes to the next release instead, and each frozen
release that is still `underway` gets an exclusion plan item "Excludes E-NNNN"
saying so (one further along has frozen items; it is skipped all the same), and
its live session, if any, is told through the `claude -p` relay. Withdrawing
that item includes the task after all: its `ships_in` link moves to the frozen
release, and a release that auto-join created and that move left empty is
removed. Frozen is derived from status, never stored.

The version in the title (E-2689's release kinds report the last published
release) and selecting a module in a multi-module repo are not here; until a
kind can answer, the title is "Next release".
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import click

from endless import agent_help, config, db, statuses, task_types
from endless.project_path import resolved

#: Which types join a release is declared by each type (tasktype
#: ships_in_release, E-2323): research, brainstorm and plan tasks produce
#: information, an epic's children join rather than the epic (Q3), and a
#: release does not ship in a release.
def _joins(task_type: str | None) -> bool:
    return task_types.is_("ships_in_release", task_type)

#: The phases at which a task joins: work committed to now. `later` and `maybe`
#: work joins when it is promoted.
JOINING_PHASES = ("now", "urgent")

#: The title and description a release created by auto-join is filed with. The
#: description doubles as the mark of an auto-created release, which is the
#: only kind auto-join ever removes.
AUTO_TITLE = "Next release"
AUTO_DESCRIPTION = "Next release of the project, shipping the work that joins it"

_EXCLUDES = re.compile(r"^Excludes E-(\d+)$")


def _tid(n: int) -> str:
    return f"E-{n}"


def exclusion_statement(task_id: int) -> str:
    """The exclusion item a frozen release carries for work it did not get."""
    return f"Excludes {_tid(task_id)}"


def project_path(project_id: int) -> Path | None:
    rows = db.query("SELECT path FROM projects WHERE id = ?", (project_id,))
    if not rows or not rows[0]["path"]:
        return None
    return resolved(rows[0]["path"])


def enabled(project_id: int) -> bool:
    """Whether the project has `releases` on."""
    path = project_path(project_id)
    return path is not None and config.project_releases_on(path)


def open_releases(project_id: int) -> list[dict]:
    """Every open (non-terminal) release task in the project, id-ascending,
    each {id, title, status, frozen}."""
    rows = db.query(
        "SELECT t.id, t.title, t.status FROM live_tasks t "
        "JOIN task_types tt ON tt.id = t.type_id "
        "WHERE t.project_id = ? AND tt.collects_shipments = 1 "
        f"AND t.status NOT IN ({statuses.sql_list('terminal')}) "
        "ORDER BY t.id",
        (project_id,),
    )
    active = set(statuses.get("active"))
    return [{"id": r["id"], "title": r["title"], "status": r["status"],
             "frozen": r["status"] in active} for r in rows]


def releases_of(task_id: int) -> list[int]:
    """The releases a task ships in."""
    return [r["target_id"] for r in db.query(
        "SELECT target_id FROM task_deps WHERE source_type = 'task' "
        "AND source_id = ? AND target_type = 'task' AND dep_type = 'ships_in' "
        "ORDER BY target_id",
        (task_id,),
    )]


def shipped_by(release_id: int) -> list[int]:
    """The tasks that ship in a release."""
    return [r["source_id"] for r in db.query(
        "SELECT td.source_id FROM task_deps td "
        "JOIN live_tasks t ON t.id = td.source_id "
        "WHERE td.source_type = 'task' AND td.target_type = 'task' "
        "AND td.target_id = ? AND td.dep_type = 'ships_in' ORDER BY td.source_id",
        (release_id,),
    )]


@dataclass
class Join:
    """What auto-join will do for one task, decided before anything is written
    so a refusal never follows a half-made change."""
    action: str = "none"          # none | join | create
    release_id: int | None = None
    explicit: bool = False        # --release named it
    frozen: list[int] = field(default_factory=list)


def _refuse_open_choice(unfrozen: list[dict], verb: str) -> None:
    names = ", ".join(f"{_tid(r['id'])} ({r['title']})" for r in unfrozen)
    rows = "\n".join(f"  {_tid(r['id'])}  {r['status']}  {r['title']}"
                     for r in unfrozen)
    raise agent_help.no_report(
        f"Cannot {verb}: this project has {len(unfrozen)} open releases the "
        f"task could join: {names}. Nothing was written.",
        "Retry with --release E-NNNN naming the one it ships in, or "
        "--no-release if it changes nothing that ships",
        text=(
            f"Cannot {verb}: this project has {len(unfrozen)} open releases the "
            f"task could join:\n{rows}\n"
            f"Retry naming the one it ships in, or saying it ships in none:\n"
            f"    --release E-NNNN\n"
            f"    --no-release"
        ),
    )


def _require_release(release_id: int, project_id: int) -> None:
    """`--release E-NNNN` names an open release task in the same project (P12)."""
    rows = db.query(
        "SELECT t.project_id, t.status, COALESCE(tt.slug, '') AS slug "
        "FROM live_tasks t LEFT JOIN task_types tt ON tt.id = t.type_id "
        "WHERE t.id = ?",
        (release_id,),
    )
    problem = None
    if not rows:
        problem = f"there is no task {_tid(release_id)}"
    elif not task_types.is_("collects_shipments", rows[0]["slug"]):
        problem = f"{_tid(release_id)} is a {rows[0]['slug'] or 'untyped'} task, not a release"
    elif rows[0]["project_id"] != project_id:
        problem = f"{_tid(release_id)} is a release of another project"
    elif rows[0]["status"] in statuses.get("terminal"):
        problem = f"{_tid(release_id)} is {rows[0]['status']}, not an open release"
    if problem:
        raise agent_help.no_report(
            f"--release {_tid(release_id)}: {problem}. Nothing was written.",
            "Name an open release task of this project, or drop --release",
        )


def decide(project_id: int, task_type: str, phase: str, *,
           release: int | None = None, no_release: bool = False,
           task_id: int | None = None, verb: str = "add the task") -> Join:
    """Decide what auto-join does for a task, refusing before any write.

    `task_id` is the existing task on a promotion, None at `task add`. Refuses
    the two flags together, a `--release` that does not name an open release of
    this project, `--release` in a project without releases on, and — with
    neither flag — a choice between several unfrozen open releases (P11).
    """
    if release is not None and no_release:
        raise agent_help.no_report(
            "--release and --no-release contradict each other. Nothing was written.",
            "Pass one of them, or neither",
        )
    on = enabled(project_id)
    if release is not None:
        if not on:
            raise agent_help.no_report(
                f"--release {_tid(release)}: this project does not have releases "
                f"on, so nothing joins a release. Nothing was written.",
                'Drop --release, or set "releases": "on" in the project\'s '
                ".endless/config.json",
            )
        if not _joins(task_type):
            raise agent_help.no_report(
                f"--release: a {task_type} task does not ship in a release; only "
                f"{' and '.join(task_types.with_('ships_in_release', 'true'))} "
                f"tasks do. Nothing was written.",
                "Drop --release",
            )
        _require_release(release, project_id)
        return Join(action="join", release_id=release, explicit=True)
    if not on or no_release:
        return Join()
    if not _joins(task_type) or phase not in JOINING_PHASES:
        return Join()
    opens = open_releases(project_id)
    if task_id is not None:
        if _no_release(task_id):
            return Join()
        open_ids = {r["id"] for r in opens}
        if any(rid in open_ids for rid in releases_of(task_id)):
            return Join()    # it already ships in an open release
    unfrozen = [r for r in opens if not r["frozen"]]
    frozen = [r["id"] for r in opens if r["frozen"]]
    if len(unfrozen) > 1:
        _refuse_open_choice(unfrozen, verb)
    if unfrozen:
        return Join(action="join", release_id=unfrozen[0]["id"], frozen=frozen)
    return Join(action="create", frozen=frozen)


def _no_release(task_id: int) -> bool:
    return bool(db.scalar(
        "SELECT no_release FROM live_tasks WHERE id = ?", (task_id,)))


def _create_release(project_name: str) -> int:
    from endless.task_cmd import add_item
    return add_item(AUTO_TITLE, description=AUTO_DESCRIPTION, phase="now",
                    project_name=project_name, task_type="release")


def apply(task_id: int, plan: Join, project_name: str) -> None:
    """Carry out a decided join, and say what it did (P21)."""
    if plan.action == "none":
        return
    from endless.task_cmd import link_tasks
    created = plan.action == "create"
    release_id = _create_release(project_name) if created else plan.release_id
    link_tasks(task_id, release_id, "ships_in")
    how = "created it" if created else ("as named" if plan.explicit else "the open release")
    click.echo(click.style("•", fg="cyan")
               + f" {_tid(task_id)} ships in {_tid(release_id)} ({how})")
    for frozen_id in plan.frozen:
        item = _record_exclusion(frozen_id, task_id)
        _notify_frozen(frozen_id, task_id, release_id, item)


def _record_exclusion(release_id: int, task_id: int) -> str | None:
    """A frozen release did not get this task: say so on the release (P17).
    Returns the recorded item's label (`P<n>`), or None when none was.

    Only an `underway` release takes the item. From `unverified` on, plan items
    and reconciliations are frozen, and an added item would fail the release's
    reconciliation gate with no way to re-reconcile short of reopening it, so
    one unrelated `task add` would knock a release that is ready to land back
    to `revisit`. A release that far along is skipped all the same, and the
    output says no exclusion was recorded (E-2687 analysis, Q9).
    """
    from endless import plan_items
    status = db.scalar("SELECT status FROM live_tasks WHERE id = ?", (release_id,))
    if status != "underway":
        click.echo(click.style("•", fg="cyan")
                   + f" {_tid(release_id)} is frozen ({status}) and past taking "
                     f"plan items, so no exclusion was recorded for {_tid(task_id)}")
        return None
    plan_items.emit_ops(release_id, [{
        "op": "add", "kind": "exclusion",
        "statement": exclusion_statement(task_id),
    }], quiet=True)
    click.echo(click.style("•", fg="cyan")
               + f" {_tid(release_id)} is frozen (claimed), so it records "
                 f"\"{exclusion_statement(task_id)}\"; withdraw that item to "
                 f"ship {_tid(task_id)} in {_tid(release_id)} instead")
    seqs = [it["seq"] for it in plan_items.items(release_id)
            if it["statement"] == exclusion_statement(task_id)]
    return plan_items.label(max(seqs)) if seqs else None


def exclusion_message(release_id: int, task_id: int, joined_id: int,
                      item: str | None) -> str:
    """What a frozen release's live session is told about a skipped task (P20)."""
    r, t, j = _tid(release_id), _tid(task_id), _tid(joined_id)
    head = (f"**{t} was filed while {r} is frozen, so it ships in {j}, "
            f"not in {r}.** Nothing changes in {r}'s work unless you want {t} in it.\n\n")
    if item:
        return head + (
            f"{r} records it as plan item {item}, \"{exclusion_statement(task_id)}\". "
            f"To ship {t} in {r} after all, withdraw that item: "
            f"`endless task plan withdraw {r} {item} --db main`. The withdrawal "
            f"moves {t}'s link to {r}.\n")
    return head + (
        f"{r} is past taking plan items, so no exclusion was recorded. To ship "
        f"{t} in {r} after all, run `endless task update {t} --release {r} --db main`.\n")


def _notify_frozen(release_id: int, task_id: int, joined_id: int,
                   item: str | None) -> None:
    """Tell a frozen release's live session that a new task skipped it (P20).

    Sent through the `claude -p` relay without asking: the filing already
    happened, and the message only reports it. No live session means nobody to
    tell, and a failed send says so in one line; neither refuses the filing.
    """
    from endless.task_cmd import (
        _planning_session, send_to_session, session_id_display)
    session_id = _planning_session(release_id)
    if session_id is None:
        return
    sid = session_id_display(session_id)
    sent, queued, reason = send_to_session(
        session_id, exclusion_message(release_id, task_id, joined_id, item),
        "endless-release")
    if sent:
        note = " (queued until it is free)" if queued else ""
        click.echo(click.style("•", fg="cyan")
                   + f" Told {sid}, which holds {_tid(release_id)}{note}")
        return
    click.echo(click.style("•", fg="cyan")
               + f" Could not tell {sid}, which holds {_tid(release_id)}: {reason}")


def on_items_withdrawn(release_id: int, statements: list[str]) -> None:
    """Withdrawing "Excludes E-NNNN" from a release includes that task (P18).

    The task's `ships_in` link moves from whatever open release it joined to
    this one, in the same operation. A release auto-join created that the move
    leaves with nothing shipping in it is removed (P19): it existed only to
    hold that task.
    """
    from endless.task_cmd import _task_type_slug, link_tasks, unlink_tasks
    if not task_types.is_("collects_shipments", _task_type_slug(release_id)):
        return
    for statement in statements:
        m = _EXCLUDES.match(statement.strip())
        if not m:
            continue
        task_id = int(m.group(1))
        if not db.exists("SELECT 1 FROM live_tasks WHERE id = ?", (task_id,)):
            continue
        left = [r for r in releases_of(task_id) if r != release_id]
        for other in left:
            unlink_tasks(task_id, other, "ships_in")
        if release_id not in releases_of(task_id):
            link_tasks(task_id, release_id, "ships_in")
        for other in left:
            _remove_if_emptied(other)


def _remove_if_emptied(release_id: int) -> None:
    """Remove a release auto-join created, once nothing ships in it and no one
    has picked it up. A release a person filed, planned or claimed is theirs and
    is never removed here."""
    rows = db.query(
        "SELECT description, status FROM live_tasks WHERE id = ?", (release_id,))
    if not rows or rows[0]["description"] != AUTO_DESCRIPTION:
        return
    if rows[0]["status"] not in ("unplanned", "submitted", "ready"):
        return
    if shipped_by(release_id):
        return
    from endless.task_cmd import remove_item
    remove_item(release_id)
