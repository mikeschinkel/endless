"""Whether a project's main checkout sits on its default branch (E-2684).

Endless expects a project root to stay on its default branch: every branch of
work has its own task worktree, so the root has no reason to hold another one.
Every `endless` command checks it at startup and refuses before doing anything
while the root is elsewhere, so nothing is half-done on the wrong branch.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from endless.main_commit import sanitized_git_env


@dataclass(frozen=True)
class OffDefault:
    root: Path
    current: str  # the checked-out branch, "" for a detached HEAD
    default: str

    @property
    def current_label(self) -> str:
        return self.current or "a detached HEAD"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, env=sanitized_git_env())


def main_root(cwd: Path) -> Path | None:
    """The main checkout of the repository cwd is in, or None outside git."""
    res = _git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if res.returncode != 0:
        return None
    common = Path(res.stdout.strip())
    if common.name != ".git":
        return None  # a bare repository has no main checkout
    return common.parent


def off_default(cwd: Path) -> OffDefault | None:
    """Report the project root's branch when it is not the default.

    None when cwd is not in an Endless project, when the root is on its default
    branch, or when the default branch cannot be resolved: a check that cannot
    tell does not stop every command.
    """
    root = main_root(cwd)
    if root is None or not (root / ".endless").is_dir():
        return None
    res = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    current = res.stdout.strip() if res.returncode == 0 else ""

    from endless.worktree_cmd import _default_base_branch
    try:
        default = _default_base_branch(root)
    except Exception:
        return None
    if not default or current == default:
        return None
    return OffDefault(root=root, current=current, default=default)
