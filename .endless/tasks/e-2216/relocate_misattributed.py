#!/usr/bin/env python3
"""One-time cleanup for E-2216: move misattributed ledger lines to their owner.

Before E-2216, an event about an existing task or decision was stamped with the
caller's cwd project and written to that project's ledger. This finds every such
line — an event about a task, decision or task question whose stamped project is
not the project that owns the entity — and moves it: removed from the segment it
sits in, appended to the owning project's ledger with `project` corrected and
everything else (ts, actor, payload) unchanged. The ledger reader sorts by ts,
so where in the target the line lands does not matter.

Mike authorized editing the real ledgers for this, once (E-2216, EQ-6).

  relocate_misattributed.py            # report only (default)
  relocate_misattributed.py --apply    # rewrite the ledgers; commits nothing

Commit afterwards, per repo, only the ledger files this touched
(`git commit -o <paths>`): some target repos have unrelated staged files.

Reads the main database read-only. Stdlib only, so it runs with any python3.
"""

import json
import os
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path

DB = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "endless" / "endless.db"
SEG = re.compile(r"^db-entries-([0-9a-f]{4})-(\d{6})\.jsonl$")

OWNER_QUERIES = {
    "task": "SELECT t.id, p.name FROM tasks t JOIN projects p ON p.id = t.project_id",
    "decision": "SELECT d.id, p.name FROM decisions d JOIN projects p ON p.id = d.project_id",
    "task_question": (
        "SELECT q.id, p.name FROM task_questions q JOIN tasks t ON t.id = q.task_id "
        "JOIN projects p ON p.id = t.project_id"
    ),
}


def resolve(stored: str) -> Path:
    return Path(os.path.expanduser(stored)).resolve()


def load(db: sqlite3.Connection):
    owners = {
        etype: {str(i): name for i, name in db.execute(q)}
        for etype, q in OWNER_QUERIES.items()
    }
    roots = {name: resolve(path) for name, path in db.execute("SELECT name, path FROM projects")}
    return owners, roots


def scan(owners, roots):
    """Yield (source_segment, line_index, raw_line, event, owner) per misplaced line."""
    for name, root in sorted(roots.items()):
        ledger = root / ".endless" / "db-ledger"
        if not ledger.is_dir():
            continue
        for seg in sorted(ledger.iterdir()):
            if not SEG.match(seg.name):
                continue
            for i, raw in enumerate(seg.read_text().splitlines()):
                if not raw.strip():
                    continue
                evt = json.loads(raw)
                ent = evt.get("entity") or {}
                owner = owners.get(ent.get("type"), {}).get(str(ent.get("id")))
                if owner is not None and owner != name:
                    yield seg, i, raw, evt, owner


def target_segment(root: Path, node: str) -> Path:
    ledger = root / ".endless" / "db-ledger"
    ledger.mkdir(parents=True, exist_ok=True)
    mine = sorted(p for p in ledger.iterdir() if (m := SEG.match(p.name)) and m.group(1) == node)
    return mine[-1] if mine else ledger / f"db-entries-{node}-000001.jsonl"


def main(apply: bool) -> int:
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    owners, roots = load(db)
    found = list(scan(owners, roots))

    print(f"{len(found)} misattributed line(s)")
    for seg, i, _raw, evt, owner in found:
        print(f"  {evt['ts']}  {evt['kind']:<24} {evt['entity']['type']} {evt['entity']['id']:<6}"
              f"  {evt['project']} -> {owner}   ({seg})")
    if not apply or not found:
        return 0

    drop = defaultdict(set)   # source segment -> line indexes to remove
    add = defaultdict(list)   # target segment -> corrected lines
    for seg, i, _raw, evt, owner in found:
        drop[seg].add(i)
        evt["project"] = owner
        node = SEG.match(seg.name).group(1)
        add[target_segment(roots[owner], node)].append(json.dumps(evt, separators=(",", ":")))

    for seg, idxs in drop.items():
        lines = seg.read_text().splitlines(keepends=True)
        seg.write_text("".join(l for n, l in enumerate(lines) if n not in idxs))
    for seg, lines in add.items():
        with seg.open("a") as f:
            for line in lines:
                f.write(line + "\n")

    print("\nTouched:")
    for seg in sorted(set(drop) | set(add)):
        print(f"  {seg}")
    return 0


if __name__ == "__main__":
    sys.exit(main("--apply" in sys.argv[1:]))
