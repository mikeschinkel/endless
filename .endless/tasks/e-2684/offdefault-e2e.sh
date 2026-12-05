#!/bin/sh
# E-2684 end to end, with an endless-go built from this worktree:
#   1. `template render` from a task worktree commits the materialized
#      template on main, and nothing on the task branch.
#   2. With the main checkout on another branch, `event commit-changes`
#      lands on main and leaves the checkout's branch, index and files alone.
# Prints one PASS line per case; exits non-zero on the first failure.
set -eu
T=$(mktemp -d)
BIN="$T/endless-go"
go build -o "$BIN" ./cmd/endless-go
cd "$T"
git init -q -b main proj
cd proj
git config user.email t@t; git config user.name t; git config commit.gpgsign false
mkdir .endless; echo '{}' > .endless/config.json; git add -A; git commit -qm init
git worktree add -q -b task/1 ../wt

(cd ../wt && echo '{}' | "$BIN" template render handoff/todo >/dev/null)
test -z "$(git log --format=%s main..task/1)" || { echo "FAIL: task/1 got a commit"; exit 1; }
test "$(git log -1 --format=%s main)" = "Endless: materialize handoff template handoff/todo.md" \
  || { echo "FAIL: main has no materialize commit"; exit 1; }
echo "PASS template render from a worktree commits on main only"

git checkout -q -b feature
echo dirty > README.dirty
before_head=$(git rev-parse HEAD); before_status=$(git status --porcelain)
printf '%s' '{"subject":"lesson: e2e","changes":[{"path":".endless/LESSONS.md","op":"append","header":"# Lessons\n","content":"- e2e\n"}]}' \
  | "$BIN" event commit-changes --project-root "$PWD"
test "$(git rev-parse HEAD)" = "$before_head" || { echo "FAIL: feature moved"; exit 1; }
test "$(git status --porcelain)" = "$before_status" || { echo "FAIL: checkout changed"; exit 1; }
test "$(git show main:.endless/LESSONS.md)" = "$(printf '# Lessons\n- e2e')" || { echo "FAIL: main lacks the lesson"; exit 1; }
echo "PASS commit-changes off the default branch lands on main only"
