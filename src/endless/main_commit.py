"""Commit endless-managed files on a project's default branch, through endless-go.

The shared half of the write-time commit pattern: an endless-managed file that
belongs to the project rather than to a task branch is committed on the
project's default branch in the same step that changes it, so it never waits on
a land and never dirties a worktree. `.endless/verbs.jsonl` established the
pattern (E-1208); `.endless/LESSONS.md` joined it (E-2055). Sanctioned by
ED-1199's global-config exception to the no-direct-commits-to-main rule.

Callers describe CHANGES — replace this file with this content, append these
lines, delete it — instead of writing the file and naming its path (E-2684).
`endless-go event commit-changes` (events.CommitChanges) does the rest: on the
default branch it writes the working tree and commits there; with the main
checkout on any other branch it commits the change onto the default branch's
own copy of the file and leaves the checkout untouched. One implementation, in
Go, decides the branch for every auto-commit Endless makes.

Deliberately knows nothing about which file it is committing: it takes the main
root, the changes, and the message. No database, no config, no project
resolution — the caller has already answered those.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path

# Git env vars that override `git -C <path>` for repo resolution. Stripped from
# the subprocess env so a stray GIT_DIR anywhere in the caller chain cannot
# silently redirect a git command to a linked worktree's gitdir (E-1309).
# Mirrors gitRedirectVars in internal/events/commit.go.
GIT_REDIRECT_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
)


def sanitized_git_env() -> dict:
    """os.environ minus the git-locating vars (E-1309)."""
    env = dict(os.environ)
    for k in GIT_REDIRECT_VARS:
        env.pop(k, None)
    return env


class CommitError(RuntimeError):
    """A commit_changes failure. `cause` names which step failed — endless-go
    not found, not startable, or the commit itself — and `detail` carries the
    underlying message, for a caller that records the two apart."""

    def __init__(self, cause: str, detail: str, message: str):
        super().__init__(message)
        self.cause = cause
        self.detail = detail


@dataclass(frozen=True)
class Change:
    """One file change, as events.Change takes it. `path` is repo-relative."""

    path: str
    op: str
    content: str = ""
    header: str = ""


def replace(path: str, content: str) -> Change:
    """The file at `path` holds exactly `content` afterwards."""
    return Change(path, "replace", content)


def append(path: str, content: str, header: str = "") -> Change:
    """`content` is added to the end of the file at `path`.

    A file not ending in a newline gets one first; a missing file starts as
    `header`. The default branch's copy is what is appended to, which is why
    the caller hands over the lines rather than the whole new file.
    """
    return Change(path, "append", content, header)


def delete(path: str) -> Change:
    """The file at `path` is gone afterwards; a missing file is no error."""
    return Change(path, "delete")


def commit_changes(
    main_root: Path, changes: list[Change], subject: str,
    body: str | None = None, doc_amend: bool = False,
) -> None:
    """Commit `changes` as one commit on main_root's default branch.

    `doc_amend` lets the commit amend a HEAD carrying the same subject, scoped
    as a document mirror's commit always was; otherwise it never amends.

    Raises CommitError (a RuntimeError) when endless-go cannot be found or
    started, or the commit fails. On the default branch the change may already be in the
    working tree when the commit fails, which is the right trade for an
    append-only record — a lost commit can be redone, a lost lesson cannot.
    """
    if not changes:
        return
    binary = shutil.which("endless-go")
    if not binary:
        raise CommitError("endless-go not on PATH",
                          f"PATH={os.environ.get('PATH', '')}",
                          "endless-go is not on PATH")
    request = {
        "subject": subject,
        "changes": [
            {k: v for k, v in asdict(c).items() if v or k in ("path", "op")}
            for c in changes
        ],
    }
    if body and body.strip():
        request["body"] = body.strip()
    if doc_amend:
        request["doc_amend"] = True
    named = ", ".join(c.path for c in changes)
    try:
        res = subprocess.run(
            [binary, "event", "commit-changes", "--project-root", str(main_root)],
            input=json.dumps(request), capture_output=True, text=True,
        )
    except OSError as e:
        raise CommitError("endless-go could not be started", str(e),
                          f"endless-go could not be started: {e}") from e
    if res.returncode != 0:
        detail = ((res.stderr or res.stdout or "").strip()
                  or f"exit status {res.returncode}")
        raise CommitError("event commit-changes failed", detail,
                          f"commit failed for {named}: {detail}")


def commit_current(
    main_root: Path, rel_paths: list[str], subject: str,
    body: str | None = None,
) -> None:
    """Commit what `rel_paths` hold in main_root's working tree right now.

    For a caller whose files are written by something else first — `project
    init`'s bring-up. Each path becomes a replacement with its current bytes,
    or a deletion when it is gone.
    """
    changes = []
    for rel in rel_paths:
        target = main_root / rel
        if target.is_file():
            changes.append(replace(rel, target.read_text()))
        else:
            changes.append(delete(rel))
    commit_changes(main_root, changes, subject, body)
