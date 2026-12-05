"""`endless lesson write` — record a correction, and commit it, in one step.

The lessons log is `<project>/.endless/LESSONS.md` on the MAIN checkout: a
write-only record of what the user corrected, appended newest-last. Before
E-2055 a session appended to that file by hand and the append then sat
uncommitted on main until some task's `worktree land` swept it up — so
recording a correction meant re-landing a task that was otherwise finished.

This command closes that: it appends the entry and commits that one file on
main immediately, exactly as `endless verb add` does for `.endless/verbs.jsonl`
(E-1208). Both share `main_commit.commit_path`, and both are sanctioned by
ED-1199's global-config exception to no-direct-commits-to-main.

Three things follow from routing the write through a command rather than a raw
file append:

- the entry's shape is written by endless, not retyped per session, so
  `- **Project**:` is derived instead of remembered;
- the log gets created, with a header, on the first lesson a project records —
  a project that has never recorded one has no file to explain;
- there is a single choke point for the lessons TABLE this becomes (E-2056),
  which is why the summary is a separate argument from the detail rather than
  one blob: they are that table's `summary` and `text` columns.

Deliberately still a flat Markdown file. Replacing it is the sibling task's
job, not this one's.
"""

from __future__ import annotations

from datetime import date

import click

from endless import agent_help, main_commit
from endless.project_path import project_name_for_cwd, project_root

# Repo-relative, on the main checkout. Not a worktree copy — see the module
# docstring and CLAUDE.md's "Memory is OFF here".
LESSONS_REL_PATH = ".endless/LESSONS.md"

# The summary and the commit subject are capped SEPARATELY, and the subject is
# derived from the summary rather than equal to it.
#
# The summary is the lesson's one-line rule — what E-2056's `summary` column
# holds and what a rendered memory index would show. 384 characters is about
# three lines of prose: enough for a rule with its condition, short enough that
# it cannot quietly absorb the narrative that belongs in --text.
SUMMARY_LIMIT = 384

# The subject is `git log --oneline`'s surface, and history is the thing the cap
# exists to keep scannable. Shaped per Conventional Commits v1.0.0 —
# `<type>[optional scope]: <description>` with the detail in the body.
#
# The type is a bare `lesson`, with no `Endless` marker in front of it. Nothing
# in the codebase matches on such a prefix: the only programmatic subject test
# is the ledger-commit shape `Endless: <entity>.<verb>`
# (worktree_cmd._is_ledger_subject / events.IsLedgerSubject), and a
# vendor prefix would spend 11 of the 60 characters buying a scannability the
# Conventional-Commits type already provides. Every character not spent here is
# a character of the actual lesson.
SUBJECT_PREFIX = "lesson: "
SUBJECT_LIMIT = 60
SUBJECT_ROOM = SUBJECT_LIMIT - len(SUBJECT_PREFIX)

# An ellipsis this close to the end of a word is worth backing up to the word
# boundary for; further back and the truncation loses more than it tidies.
_WORD_BOUNDARY_FLOOR = SUBJECT_ROOM * 3 // 4

# Written once, when a project records its first lesson. Says what the file is
# and how entries get here; it does NOT tell a reader whether to read it back.
# That is a per-project policy (Endless's own copy forbids it; a project that
# feeds lessons back to its agent will not), so it belongs in that project's
# own header text, not in the one endless generates.
DEFAULT_HEADER = """# Lessons Learned

A capture log of corrections, newest last. Entries are appended by
`endless lesson write`, which commits this file on the main checkout as it
writes — so recording a lesson never waits on a task landing, and never
dirties a worktree.

## Format

```
### [YYYY-MM-DD] One-line summary
<the lesson — what went wrong, why, and the rule that replaces it>
- **Project**: <project>
```

---

## Entries
"""


def _subject_for(summary: str) -> str:
    """The commit subject for a lesson: prefix + as much summary as fits.

    A summary within the remaining room is used whole — the common case, and
    the one where history reads exactly as authored. A longer one is cut to fit
    and marked with an ellipsis, backing up to a word boundary when that costs
    little. Only the subject is ever truncated; the file and the commit body
    keep the summary verbatim.
    """
    if len(summary) <= SUBJECT_ROOM:
        return SUBJECT_PREFIX + summary
    cut = summary[:SUBJECT_ROOM - 1]
    space = cut.rfind(" ")
    if space >= _WORD_BOUNDARY_FLOOR:
        cut = cut[:space]
    return SUBJECT_PREFIX + cut.rstrip() + "\u2026"


def _render_entry(summary: str, text: str, project: str | None, today: str) -> str:
    """The Markdown block appended for one lesson.

    Leading blank line so the entry separates from whatever precedes it,
    whether that is the header or an earlier entry.
    """
    lines = [f"\n### [{today}] {summary}", text.strip()]
    if project:
        lines.append(f"- **Project**: {project}")
    return "\n".join(lines) + "\n"


def write_lesson(summary: str, text: str | None) -> None:
    """Append one lesson to the project's log on main and commit it there.

    Raises a classified refusal for every condition the caller can act on: an
    empty or over-long summary, missing detail, no registered project, or a
    failed git commit. The first four are the caller's own invocation and are
    NO-REPORT; the commit failure is the one the user has to hear about,
    because the append has already happened and is left on disk — an
    append-only record must not lose content to a git error, and both ways out
    of that state are ones only the user may take.
    """
    summary = (summary or "").strip()
    if not summary:
        raise agent_help.no_report(
            "A lesson needs a one-line summary. Nothing was written.",
            "Retry with a non-empty summary argument",
            text="A lesson needs a one-line summary.",
        )

    if len(summary) > SUMMARY_LIMIT:
        raise agent_help.no_report(
            f"The summary is {len(summary)} characters, over the "
            f"{SUMMARY_LIMIT} limit. Nothing was written.",
            "Shorten the summary to the one-line rule and move the "
            "explanation into --text, then retry",
            text=(
                f"Summary is too long: {len(summary)} characters, over the "
                f"{SUMMARY_LIMIT} limit.\n"
                f"  The summary is the lesson's one-line rule. At this length it is "
                f"the lesson — move the explanation into --text, which has no cap."
            ),
        )
    subject = _subject_for(summary)

    if not text or not text.strip():
        raise agent_help.no_report(
            "A lesson needs its detail, not just a summary. Nothing was "
            "written.",
            "Retry with --text (or --text-file) carrying what went wrong, why, "
            "and the rule that replaces it",
            text=(
                "A lesson needs its detail: pass --text (or --text-file).\n"
                f"  Example: endless lesson write {summary!r} \\\n"
                f"             --text \"- **What went wrong**: ...\\n"
                f"- **Why**: ...\\n- **Rule**: ...\"\n"
                "  The summary alone is a label, not a lesson — the rule that "
                "replaces the mistake is the part worth keeping."
            ),
        )

    # strict: an unresolvable project is fatal here — there is no machine-layer
    # fallback for a lesson — and the resolver's own message ("not in a
    # registered project", "--db unset in a worktree") is the actionable one.
    root = project_root(strict=True)
    if root is None:
        # An invariant violation — a registry row with no path — but NOT a
        # fault: the message names a repair the agent can run itself, and after
        # `endless project scan` the same command succeeds. A fault would tell
        # the agent to stop and tell the user about a state it can fix in one
        # command.
        raise agent_help.no_report(
            "The resolved project has no path on record, so there is nowhere "
            f"to write {LESSONS_REL_PATH}. Nothing was written.",
            "Run `endless project scan` to repair the registry row, then retry",
            text=(
                "The project resolved but has no path on record; nowhere to write "
                f"{LESSONS_REL_PATH}.\n"
                "  Repair the registry row: endless project scan"
            ),
        )

    log_path = root / LESSONS_REL_PATH
    created = not log_path.exists()
    # Named from the project we RESOLVED, not from cwd: cwd may be a
    # subdirectory or a worktree, and `project_name_for_cwd` only reads a
    # `.endless/config.json` sitting directly in the directory it is given.
    entry = _render_entry(
        summary, text, project_name_for_cwd(root), date.today().isoformat(),
    )

    # The entry is handed over as an append rather than written here (E-2684):
    # the commit lands on the default branch, and when the main checkout has
    # another branch checked out its copy of the file is not the one to extend.
    try:
        main_commit.commit_changes(
            root,
            [main_commit.append(LESSONS_REL_PATH, entry, header=DEFAULT_HEADER)],
            subject, text,
        )
    except RuntimeError as e:
        # Not relay_foreign: git's own stderr is already inside `e`, which
        # main_commit builds from it, and attaching it a second time as detail
        # would print it twice and change what a person reads.
        #
        # On the default branch the entry reaches the file before the commit is
        # attempted, so a failed commit can leave it written; whether it did is
        # read back rather than assumed, because the two states call for
        # opposite advice.
        written = log_path.is_file() and entry.strip() in log_path.read_text()
        if not written:
            raise agent_help.report(
                f"The lesson could not be recorded, and nothing was written: {e}",
                "how to clear the failure so the lesson can be recorded — "
                "re-running records it once",
                text=f"{e}\n  Nothing was written to {log_path}.",
            )
        # Both ways out of this state are the user's. Committing on main by
        # hand is the thing ED-1199 lets THIS command do and nothing else, and
        # a re-run appends a second copy of a lesson that is already on disk —
        # so the two sentences that offer them move to human_remedy, out of
        # what the agent is handed, and the human's bytes are unchanged.
        raise agent_help.report(
            "git could not commit the lesson on main. The lesson IS written "
            f"to {log_path} and left uncommitted; nothing was lost.",
            "whether to commit .endless/LESSONS.md on main by hand, or to "
            "re-run and accept a duplicate entry",
            text=(f"{e}\n"
                  f"  The lesson IS written to {log_path} — only the commit "
                  f"failed."),
            human_remedy=("Commit that one path by hand, or re-run once git is "
                          "happy (a re-run appends a second copy)."),
        )

    click.echo(
        click.style("•", fg="cyan")
        + f" Recorded lesson: {log_path}"
        + ("  (created)" if created else "")
    )
    click.echo(f"  Committed on {root.name}'s default branch: {subject}")
