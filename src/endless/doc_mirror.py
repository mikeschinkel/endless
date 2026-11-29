"""Where a task's or a decision's document mirror lives, and how it gets there.

A mirror is a projection of database content — a task's plan, outcome, reason,
analysis or notes (one task_content row each, E-1531), a decision's body —
written to a committed `.md` file so a human can read it on github.com without a
database. The row is the source of truth; the file is derived from it and can
always be regenerated.

Mirrors the Go definition in `internal/docmirror` — keep the two in step. The
kind list is not typed in either: both derive it from the content-name
vocabulary (`internal/taskcontent`, read here through `content_names`), so a new
content kind is mirrored and recognized with no edit to either file. The
split is the same one `AUTO_COMMIT_GLOBS` already lives with: Go owns the hook
that refuses a hand-edit and the sweep that keeps main current, Python owns the
CLI that writes them.

Every write goes to the project's MAIN checkout (E-2137). It used to go to the
task's worktree branch whenever a worktree existed, where it waited for a land:
measured over 133 worktrees, 123 of the 139 genuinely-unlanded commits were
these mirrors, and 44 of 56 unlanded worktrees were unlanded only because of
them. The ledger entry — the authoritative half of the same write — has always
been enforced onto main. The mirror now follows it there, at the same time.
"""

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import click

from endless import agent_help

# internal/faults ErrCodeMirrorUncommitted (E-2703): a mirror written on main
# whose commit failed.
MIRROR_UNCOMMITTED_CODE = "WARN-0039"


@dataclass(frozen=True)
class Kind:
    """One mirrored task-document kind.

    `name` is the task_content name holding the authoritative content, `stem`
    the mirror's filename inside the task's own directory (the name's own
    token), `label` the noun used in commit subjects and CLI output, and
    `legacy_dir` the directory under `.endless/` this kind was mirrored into
    before consolidation, or "" for a kind that never was — retained because the
    sweep must still RECOGNIZE a file there in order to relocate it.
    """

    name: str
    stem: str
    label: str
    legacy_dir: str


# The pre-consolidation directories, for the three kinds that existed before it.
# Frozen: no kind added later was ever mirrored there.
_LEGACY_DIRS = {"plan": "plans", "outcome": "outcomes", "analysis": "analyses"}


def task_kinds() -> tuple[Kind, ...]:
    """Every task-scoped document kind, one per content name, in display order."""
    from endless import content_names
    return tuple(
        Kind(slug, slug, slug, _LEGACY_DIRS.get(slug, ""))
        for slug in content_names.slugs()
    )


def kind_for(name: str) -> Kind:
    """The Kind mirroring a content name. Raises ValueError for an unknown one."""
    for kind in task_kinds():
        if kind.name == name:
            return kind
    raise ValueError(f"no document mirror for content {name!r}")


TASKS_ROOT = ".endless/tasks"
DECISIONS_DIR = ".endless/decisions"


def task_dir(task_id: int) -> str:
    """A task's own directory, repo-relative.

    The casing is lowercase `e-NNNN`, matching the directory verification suites
    have always used. Spelled here exactly once so no caller has to remember —
    a hand-written path gets the case wrong silently on a case-insensitive
    filesystem and loudly on everyone else's.
    """
    return f"{TASKS_ROOT}/e-{task_id}"


def task_doc_path(task_id: int, stem: str) -> str:
    """Repo-relative path of one task document mirror."""
    return f"{task_dir(task_id)}/{stem}.md"


ITEMS_STEM = "items"


def task_items_path(task_id: int) -> str:
    """Repo-relative path of a task's plan item mirror (E-2280).

    Not a task_content kind: the items are rows of their own table, rendered as
    TOML in the `--items-file` format by endless-go, so the mirror can be copied
    and loaded back.
    """
    return f"{task_dir(task_id)}/{ITEMS_STEM}.toml"


def legacy_task_doc_path(kind: Kind, task_id: int) -> str:
    """Where this kind's mirror was written before consolidation.

    Used only to FIND a file to relocate; nothing writes here.
    """
    return f".endless/{kind.legacy_dir}/E-{task_id}.md"


def decision_doc_path(decision_id: int) -> str:
    """Repo-relative path of a decision body mirror.

    Decisions do NOT move into the task tree: `ED-NNNN` belongs to no task, so
    it is not task-scoped, and E-1868 is about to renumber every decision id.
    """
    return f"{DECISIONS_DIR}/ED-{decision_id}.md"


def task_doc_subject(action: str, label: str, task_id: int) -> str:
    """Commit subject for one task document mirror.

    The id is in the subject so two different tasks' mirrors never amend over
    each other — `canAmend` requires the subject to match, and that is the only
    thing keeping them apart.
    """
    return f"Endless: {action} {label} for E-{task_id}"


def decision_doc_subject(action: str, decision_id: int) -> str:
    """Commit subject for a decision body mirror."""
    return f"Endless: {action} decision ED-{decision_id}"


def write_to_main(
    main_root: Path, rel_path: str, content: str, subject: str, label: str,
    commit: bool = True,
) -> Path | None:
    """Write one mirror into the main checkout and commit it there.

    Returns the written path, or None when there was nowhere to write.

    Best-effort on the COMMIT, never on the write: the database row was updated
    before this was called and is authoritative, so failing the command here
    would report failure for work that already succeeded (the reasoning E-1474
    settled for `land`). A commit that does not happen is repaired by the
    `doc-mirrors` sweep, which rewrites any mirror whose bytes differ from its
    column.

    `commit=False` leaves the file uncommitted, for a caller that commits many
    as one (commit_paths_on_main).
    """
    target = main_root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    click.echo(
        click.style("✓", fg="green")
        + f" Wrote {label} to {_display_path(target)}"
    )
    if commit:
        commit_on_main(main_root, rel_path, subject)
    return target


def remove_from_main(
    main_root: Path, rel_path: str, subject: str, label: str,
    commit: bool = True,
) -> Path | None:
    """Remove one mirror from the main checkout and commit the removal there.

    The counterpart of write_to_main for content that no longer exists:
    task_content holds no empty rows, so an emptied content has nothing to
    mirror, and a file left behind would show text the database no longer has.
    Returns the removed path, or None when there was no file. Best-effort on the
    commit, for write_to_main's reason; `commit=False` as there.
    """
    target = main_root / rel_path
    if not target.exists():
        return None
    target.unlink()
    click.echo(
        click.style("✓", fg="green")
        + f" Removed {label} at {_display_path(target)}"
    )
    if commit:
        commit_on_main(main_root, rel_path, subject)
    return target


def commit_on_main(project_root: Path, rel_path: str, subject: str) -> None:
    """Commit one mirror on the project's main checkout via endless-go.

    Reuses the Go `event commit-doc` path (→ events.CommitDoc → commitPaths),
    inheriting its main-checkout enforcement, its index.lock retry and its
    GIT_DIR-family env stripping instead of re-implementing them in Python.
    Warns and skips on any failure.

    All three warnings are NO-REPORT, and the reason is the same for each: the
    database column was written before this was called and is the source of
    truth, the file on disk is derived from it, and the `doc-mirrors` sweep
    commits any mirror whose bytes match its column but which git has not
    committed (E-2703). An uncommitted mirror is therefore a delay, not a loss
    — there is nothing for the user to decide and nothing for the agent to
    carry into a handoff.

    Each is also recorded as WARN-0039 in the errors channel, with the
    underlying message as detail. Printed alone, the 2026-11-26 failure behind
    E-2703 left no cause to read when it blocked a land three days later.
    """
    commit_paths_on_main(project_root, [rel_path], subject)


def commit_paths_on_main(project_root: Path, rel_paths: list[str], subject: str) -> None:
    """Commit several mirrors — written or removed — as ONE commit on main.

    For a bulk act (E-1562's content move): a commit apiece would bury every
    other commit on main. Same Go path and failure handling as commit_on_main.
    """
    if not rel_paths:
        return
    rel_path = ", ".join(rel_paths) if len(rel_paths) <= 3 else f"{len(rel_paths)} mirrors"

    def record(cause: str, detail: str) -> None:
        # Fingerprinted on the cause, not the paths: a machine without
        # endless-go fails every write the same way and is one incident.
        agent_help.warn.record(
            MIRROR_UNCOMMITTED_CODE,
            f"{rel_path} written on main but not committed: {cause}",
            source="doc-mirror:commit",
            detail=detail,
            fingerprint=f"root={project_root} cause={cause}",
        )

    binary = shutil.which("endless-go")
    if not binary:
        # Recording goes through endless-go too, so this one is best-effort
        # twice over; the printed warning below is what reaches anyone.
        record("endless-go not on PATH", f"PATH={os.environ.get('PATH', '')}")
        agent_help.warn.no_report(
            f"endless-go is not on PATH, so {rel_path} was not committed to "
            "main. The database row was written and is authoritative.",
            "Nothing to do here: the doc-mirrors sweep commits the file once "
            "endless-go is reachable",
            text=("  warning: endless-go not found on PATH; "
                  f"{rel_path} not committed to main."),
        )
        return
    try:
        result = subprocess.run(
            [binary, "event", "commit-doc", "--project-root", str(project_root),
             *(arg for p in rel_paths for arg in ("--path", p)),
             "--subject", subject],
            capture_output=True, text=True,
        )
    except OSError as e:
        record("endless-go could not be started", str(e))
        agent_help.warn.no_report(
            f"endless-go could not be started, so {rel_path} was not committed "
            "to main. The database row was written and is authoritative.",
            "Nothing to do here: the doc-mirrors sweep commits the file on a "
            "later run",
            text=f"  warning: endless-go event commit-doc: {e}",
        )
        return
    if result.returncode != 0:
        record("event commit-doc failed",
               (result.stderr or result.stdout or "").strip()
               or f"exit status {result.returncode}")
        agent_help.warn.no_report(
            f"{rel_path} was written but not committed to main. The database "
            "row was written and is authoritative.",
            "Nothing to do here: the doc-mirrors sweep commits the file on a "
            "later run",
            text=(f"  warning: could not commit {rel_path} to main: "
                  f"{(result.stderr or '').strip()}"),
        )


def _display_path(p: Path) -> str:
    """Display a Path with $HOME collapsed to ~."""
    s = str(p)
    home = str(Path.home())
    return s.replace(home, "~", 1) if s.startswith(home) else s


# Recognizers ---------------------------------------------------------------
#
# Mirrors of the same expressions in internal/docmirror — keep the two in step.
# Each matches an absolute or repo-relative path.

# The alternation over stems is closed on purpose: `.endless/tasks/e-NNNN/` also
# holds `verify.sh` and `verify.toml`, which are the TASK's files to write. A
# pattern that matched the whole directory would refuse a session's own
# verification suite. Closed, but built from task_kinds() rather than typed, so
# it names exactly the stems a mirror is written under.
def _task_doc_re() -> re.Pattern:
    stems = "|".join(re.escape(k.stem) for k in task_kinds())
    return re.compile(rf"(^|/)\.endless/tasks/e-\d+/({stems})\.md$")


def _legacy_task_doc_re() -> re.Pattern:
    dirs = "|".join(re.escape(k.legacy_dir) for k in task_kinds() if k.legacy_dir)
    return re.compile(rf"(^|/)\.endless/({dirs})/E-\d+\.md$")


DECISION_DOC_RE = re.compile(r"(^|/)\.endless/decisions/ED-\d+\.md$")
TASK_ITEMS_RE = re.compile(rf"(^|/)\.endless/tasks/e-\d+/{ITEMS_STEM}\.toml$")


def is_mirror_path(path: str) -> bool:
    """True for any document mirror Endless writes — consolidated, legacy, or a
    decision. The "this content belongs to the database, not to you" test.
    """
    return bool(
        _task_doc_re().search(path)
        or TASK_ITEMS_RE.search(path)
        or _legacy_task_doc_re().search(path)
        or DECISION_DOC_RE.search(path)
    )
