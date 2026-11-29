#!/bin/sh
# E-2703 P6: force a write-time mirror commit to fail (commit-doc against a
# directory that is not a git work tree) and print the errors channel, through
# the real endless-go this worktree built, into a database under the run's
# isolated HOME.
set -eu
db="$HOME/e2703-db"
mkdir -p "$db"
PATH="$PWD/bin:$PATH" uv run python -c '
import sys
from pathlib import Path
from endless import config, doc_mirror
config.RESOLVED_CONFIG_DIR = Path(sys.argv[1])
doc_mirror.commit_paths_on_main(
    Path(sys.argv[1]) / "no-such-repo", [".endless/decisions/ED-1.md"], "Endless: x")
' "$db" 2>/dev/null
./bin/endless-go --db-dir "$db" errors list --all
