"""What each task type declares — a pass-through client for `endless-go task-type`.

This module holds NO list of types and NO fact about one. Every answer comes
from `internal/tasktype`, whose one table is where each type's properties are
written (E-2323). Code branches on what a type declares, never on which type it
is (ED-1623): ask ``has("deliverable", "outcome", slug)``, not whether the slug
is research or brainstorm. Adding a type or a property in Go needs no change
here.

The same shape as `statuses.py`, for the same reasons: one-line shellouts that
know verb names and nothing else, a binary resolved once per process, and a
closed failure when `endless-go` cannot answer — there is no copy to fall back
to, because a copy is the defect this module exists to delete.

Property names and values are the ones `endless-go task-type properties`
lists; a bool property's values are ``"true"`` and ``"false"`` (see
:func:`is_`).
"""

import shutil
import subprocess

from endless import agent_help, config

TaskTypeError = agent_help.Refusal

_BINARY: str | None = None


def _knows_task_type(binary: str) -> bool:
    """Whether `binary` is new enough to have the `task-type` subcommand."""
    return subprocess.run(
        [binary, "task-type", "slugs"], capture_output=True, text=True,
    ).returncode == 0


def _resolve_binary() -> str:
    """Pick the endless-go to ask — the worktree's own build when it can
    answer, else the PATH-resolved one. See `statuses._resolve_binary`, whose
    reasoning this repeats for this subcommand's probe."""
    worktree_bin = config.own_worktree_endless_go()
    if worktree_bin is not None and worktree_bin.is_file():
        if _knows_task_type(str(worktree_bin)):
            return str(worktree_bin)
    found = shutil.which("endless-go")
    if found is None:
        raise agent_help.report(
            "endless-go is not on PATH, and it owns what each task type "
            "declares, so no type could be read.",
            "installing endless-go alongside endless on their own machine — "
            "the two ship together and Endless cannot supply the missing half",
            text=("endless-go binary not found on PATH, so the task types "
                  "cannot be read.\n\n"
                  "`endless` and `endless-go` ship together — install both, "
                  "and make sure endless-go is on PATH."),
        )
    return found


def _binary() -> str:
    global _BINARY
    if _BINARY is None:
        _BINARY = _resolve_binary()
    return _BINARY


def _run(*args: str, allow_false: bool = False) -> tuple[str, int]:
    """Invoke `endless-go task-type <args>`; return (stdout, exit code).

    Exit 1 is an ANSWER (`has` saying no), tolerated only when asked for.
    Anything else non-zero is a real failure and is raised."""
    argv = [_binary(), "task-type", *args]
    result = subprocess.run(argv, capture_output=True, text=True)
    if result.returncode == 0 or (allow_false and result.returncode == 1):
        return result.stdout, result.returncode
    detail = result.stderr.strip() or f"exited {result.returncode}"
    raise agent_help.report_if(
        f"endless-go could not answer `task-type {' '.join(args)}`, so the "
        "task types are unavailable and the command did not run.",
        "endless-go is older than this endless, or cannot run at all",
        "retry with a property or type name endless-go knows",
        "reinstalling a matching pair of endless and endless-go on their own "
        "machine",
        text=(f"could not read the task types.\n\n"
              f"    {' '.join(argv)}\n"
              f"    -> {detail}\n\n"
              "If endless-go does not know `task-type`, it predates the task "
              "type table — install the endless-go that ships with this "
              "version of endless."),
    )


def slugs() -> tuple[str, ...]:
    """Every type's slug, in id order."""
    stdout, _ = _run("slugs")
    return tuple(stdout.split())


def get(prop: str, slug: str) -> str:
    """The type's value for the property. The slug must name a type."""
    stdout, _ = _run("get", prop, slug)
    return stdout.strip()


def has(prop: str, value: str, slug: str | None) -> bool:
    """Whether the type has that value for the property. An empty or unknown
    slug has no value, so the answer is False."""
    _, code = _run("has", prop, value, slug or "", allow_false=True)
    return code == 0


def is_(prop: str, slug: str | None) -> bool:
    """Whether a bool property is true for the type."""
    return has(prop, "true", slug)


def with_(prop: str, value: str) -> tuple[str, ...]:
    """The slugs of the types with that value, in id order."""
    stdout, _ = _run("with", prop, value)
    return tuple(stdout.split())


def sql_list(prop: str, value: str) -> str:
    """The types with that value, rendered for a SQL IN clause: ``'a','b'``."""
    stdout, _ = _run("sql-list", prop, value)
    return stdout.strip()


# Every type's slug, read once at import because the click decorators in cli.py
# consume it at decoration time (`click.Choice(...)`), as TASK_STATUSES is.
try:
    TASK_TYPES = slugs()
except TaskTypeError as exc:
    agent_help.info(f"endless: {exc.format_message()}", err=True)
    agent_help.passthrough_exit(exc.exit_code)
