#!/usr/bin/env bash
# ── DO NOT EDIT ─────────────────────────────────────────────────────
# This suite belongs to E-2216 and records what was true when E-2216
# landed. Edit it only if you ARE E-2216. If your change breaks an
# assertion here, leave it alone — see .endless/tasks/CLAUDE.md.
#
# E-2216: an event about an existing task, decision or task question takes its
# project — the stamp, the ledger it is written to, the repo it is committed
# in — from the entity, never from the caller's cwd.
#
# Founding incident: `task update E-1629` run from the endless checkout stamped
# a go-tealeaves task's change "endless" and committed it into endless' ledger.
#
# What is verified here:
#   A. Fail-fast: this task's Go tests (emit derives the project through the
#      real binary; the same-project parent guard on every parent writer) and
#      its Python tests (commands stop sending the cwd project; `task move
#      --children-of` records events; the home directory is refused; land's
#      record step after its signature change).
#   B. The CLI surface: `task move` no longer offers `--project`.
#   C. The one-time ledger cleanup, against a synthetic two-project fixture:
#      the report finds the misplaced line, --apply moves it to its owner's
#      ledger with the project corrected and the ts unchanged, and a second
#      report finds nothing.
source "$(dirname "${BASH_SOURCE[0]}")/../_harness.sh"

set -u

WT="$(git rev-parse --show-toplevel)"
cd "${WT}" || setup_error "cannot cd to worktree root ${WT}"

TMP="$(mktemp -d)" || setup_error "cannot create a scratch directory"
trap 'rm -rf "${TMP}"' EXIT

# ---------------------------------------------------------------------------
section "A. This task's own tests (fail-fast)"
# ---------------------------------------------------------------------------

if out=$(go test ./internal/eventcmd ./internal/events ./internal/monitor 2>&1); then
    report_pass "go test: eventcmd, events, monitor"
else
    report_fail "go test: eventcmd, events, monitor" "exit 0" "$(printf '%s' "${out}" | tail -30)"
    summary
fi

if out=$(uv run pytest -q -p no:cacheprovider \
            tests/test_entity_project.py \
            tests/test_maybe_parent_gate.py \
            tests/test_worktree_land_record_landing.py \
            tests/test_worktree_land_post_land_script.py \
            tests/test_worktree_land_schema_apply.py 2>&1); then
    report_pass "pytest: entity project, move gates, land record step"
else
    report_fail "pytest: entity project, move gates, land record step" "exit 0" \
        "$(printf '%s' "${out}" | tail -30)"
    summary
fi

# ---------------------------------------------------------------------------
section "B. task move no longer takes --project"
# ---------------------------------------------------------------------------

help="$(uv run endless task move --help 2>&1)"
assert_contains "task move --help still lists --children-of" "--children-of" "${help}"
assert_not_contains "task move --help no longer lists --project" "--project" "${help}"

# ---------------------------------------------------------------------------
section "C. The one-time ledger cleanup moves a misplaced line to its owner"
# ---------------------------------------------------------------------------

export XDG_CONFIG_HOME="${TMP}/config"
mkdir -p "${XDG_CONFIG_HOME}/endless" "${TMP}/alpha" "${TMP}/beta"
python3 - "${XDG_CONFIG_HOME}/endless/endless.db" "${TMP}" <<'PY' || setup_error "cannot build the cleanup fixture"
import json, sqlite3, sys
from pathlib import Path
dbp, tmp = sys.argv[1], Path(sys.argv[2])
db = sqlite3.connect(dbp)
db.executescript("""
CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, path TEXT);
CREATE TABLE tasks (id INTEGER PRIMARY KEY, project_id INTEGER);
CREATE TABLE decisions (id INTEGER PRIMARY KEY, project_id INTEGER);
CREATE TABLE task_questions (id INTEGER PRIMARY KEY, task_id INTEGER);
""")
db.execute("INSERT INTO projects VALUES (1, 'alpha', ?)", (str(tmp / "alpha"),))
db.execute("INSERT INTO projects VALUES (2, 'beta', ?)", (str(tmp / "beta"),))
db.execute("INSERT INTO tasks VALUES (7, 2)")
db.execute("INSERT INTO tasks VALUES (8, 1)")
db.commit()
led = tmp / "alpha" / ".endless" / "db-ledger"
led.mkdir(parents=True)
ok = {"v": 1, "ts": "5Z0000000001", "kind": "task.fields_updated", "project": "alpha",
      "entity": {"type": "task", "id": "8"}, "actor": {"kind": "cli", "id": "t"}, "payload": {}}
bad = dict(ok, ts="5Z0000000002", entity={"type": "task", "id": "7"})
(led / "db-entries-a7f3-000001.jsonl").write_text(json.dumps(ok) + "\n" + json.dumps(bad) + "\n")
PY

script="${ENDLESS_VERIFY_DIR}/relocate_misattributed.py"
report="$(python3 "${script}" 2>&1)"
assert_contains "the report finds the one misplaced line" "1 misattributed line(s)" "${report}"
assert_contains "the report names its owner" "alpha -> beta" "${report}"

python3 "${script}" --apply >/dev/null 2>&1 || report_fail "--apply runs" "exit 0" "non-zero"
alpha="$(cat "${TMP}"/alpha/.endless/db-ledger/*.jsonl)"
beta="$(cat "${TMP}"/beta/.endless/db-ledger/*.jsonl 2>/dev/null)"
assert_not_contains "alpha's ledger no longer holds task 7's event" '"id": "7"' "${alpha}"
assert_contains "alpha's own event stays put" '"id": "8"' "${alpha}"
assert_contains "beta's ledger holds the moved event" '"id":"7"' "${beta}"
assert_contains "the moved event is stamped beta" '"project":"beta"' "${beta}"
assert_contains "the moved event keeps its ts" '"ts":"5Z0000000002"' "${beta}"
assert_contains "a second report finds nothing" "0 misattributed line(s)" "$(python3 "${script}" 2>&1)"

summary
