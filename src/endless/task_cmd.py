"""Task command logic — import, show, and manage task items."""

import contextlib
import io
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, NamedTuple

import click
from tabulate import tabulate

from endless import agent_help, authority, content_names
from endless import db, config
from endless import doc_mirror
from endless import provenance
from endless import tmux_cmd
from endless import ratings
from endless import rowcap
from endless import session_states
from endless import statuses
from endless import task_types
from endless import deliveries
from endless.statuses import TASK_STATUSES
from endless.project_path import project_name_for_cwd, resolved


# Sentinel meaning "parent_id IS NULL" (root tasks only)
PARENT_NONE = 0


# Task relation vocabulary (E-957/E-958; informs dropped per E-1003;
# documents added per E-1007; duplicates added per E-1185; precedes and
# conflicts_with added per E-2164).
# display_name -> (stored_dep_type, swap_source_target)
# Stored types are active voice (source is the actor): blocks, implements,
# supersedes, duplicates, documents, cleans_up, reverses, modifies, relates_to,
# precedes, conflicts_with.
# Inverse views (blocked_by, implemented_by, etc.) resolve to the same stored
# row queried with source/target swapped. The reverses/modifies pair (E-1156)
# are decision-to-decision relations; the others are task-to-task or task-
# to-decision.
CANONICAL_DEP_TYPES: dict[str, tuple[str, bool]] = {
    "blocks":          ("blocks",     False),  # source blocks target
    "blocked_by":      ("blocks",     True),   # inverse view
    "implements":      ("implements", False),  # source implements target
    "implemented_by":  ("implements", True),
    "supersedes":      ("supersedes", False),  # source supersedes target
    "superseded_by":   ("supersedes", True),
    "duplicates":      ("duplicates", False),  # source is the redundant filing of target's concern; target is the one kept
    "duplicated_by":   ("duplicates", True),
    "documents":       ("documents",  False),  # source documents target (records rationale for)
    "documented_by":   ("documents",  True),
    "cleans_up":       ("cleans_up",  False),  # source is post-ship cleanup of target; target does not wait
    "cleaned_up_by":   ("cleans_up",  True),
    "reverses":        ("reverses",   False),  # source reverses target (decision↔decision; target no longer in effect)
    "reversed_by":     ("reverses",   True),
    "modifies":        ("modifies",   False),  # source modifies target (decision↔decision; target partially still in effect)
    "modified_by":     ("modifies",   True),
    "precedes":        ("precedes",   False),  # source should be done before target — refuses claim/spawn/prime of target unless --out-of-order (E-2270)
    "preceded_by":     ("precedes",   True),
    "conflicts_with":  ("conflicts_with", False),  # symmetric — must not run concurrently; advisory, never blocks
    "ships_in":        ("ships_in",   False),  # source ships in target, a release task — gates the release like blocks (E-2687)
    "ships":           ("ships_in",   True),   # inverse view: the release ships source
    "split_from":      ("split_from", False),  # source was split off from target, e.g. a maintainer asked for one pull request to become several (E-2787)
    "split_into":      ("split_from", True),
    "relates_to":      ("relates_to", False),  # symmetric
}

# Stored types whose one row reads the same from either end. They have no
# inverse view name, so a lookup, a duplicate check or an unlink must try both
# storage orders rather than the one the caller happened to name.
SYMMETRIC_DEP_TYPES = ("relates_to", "conflicts_with")

# The 13 canonical stored types (the values in CANONICAL_DEP_TYPES, deduplicated).
STORED_DEP_TYPES = (
    "blocks", "implements", "supersedes", "duplicates", "documents",
    "cleans_up", "reverses", "modifies", "relates_to",
    "precedes", "conflicts_with", "ships_in", "split_from",
)

# E-2687: the stored types whose unfinished source holds its target — it cannot
# be claimed, spawned, primed or landed, and `task next` omits it. `ships_in`
# gates a release exactly as `blocks` gates a dependent, but stays its own type
# so "what ships in this release" is a plain query. Every gating check reads
# this, never a bare 'blocks'. Go holds the same list as deptype.Gating;
# internal/deptype's TestGatingMatchesPython keeps the two in step.
GATING_DEP_TYPES = ("blocks", "ships_in")

# The inverse display names of the gating types: each lists, on the gated task,
# the tasks that hold it.
GATING_INVERSE_VIEWS = tuple(
    name for name, (stored, swap) in CANONICAL_DEP_TYPES.items()
    if swap and stored in GATING_DEP_TYPES
)


def gating_sql_list() -> str:
    """GATING_DEP_TYPES as a quoted SQL list for an `IN (...)` clause."""
    return ", ".join(f"'{t}'" for t in GATING_DEP_TYPES)

# Display order for `task show` — actionability descending; symmetric last.
# `duplicates` sits with `supersedes`: both say "this one is not the task to do,
# that one is", and reading them adjacently is how you tell them apart. The
# ordering pair and conflicts_with sit directly below the blocking rows
# (E-2164): they answer the same question — what to do before what — only
# without the force of a block (precedes refuses, but --out-of-order
# overrides it, E-2270).
RELATION_DISPLAY_ORDER = (
    "blocked_by", "blocks",
    "ships", "ships_in",
    "preceded_by", "precedes",
    "conflicts_with",
    "implements", "implemented_by",
    "supersedes", "superseded_by",
    "duplicates", "duplicated_by",
    "reverses",   "reversed_by",
    "modifies",   "modified_by",
    "documents",  "documented_by",
    "cleans_up",  "cleaned_up_by",
    "split_from", "split_into",
    "relates_to",
)

# Human-readable label for each display name (used in `task show` headings).
RELATION_LABELS = {
    "blocked_by":     "Blocked by",
    "blocks":         "Blocks",
    "ships_in":       "Ships in",
    "ships":          "Ships",
    "precedes":       "Should precede",
    "preceded_by":    "Should follow",
    "conflicts_with": "Conflicts with",
    "implements":     "Implements",
    "implemented_by": "Implemented by",
    "supersedes":     "Supersedes",
    "superseded_by":  "Superseded by",
    "duplicates":     "Duplicates",
    "duplicated_by":  "Duplicated by",
    "reverses":       "Reverses",
    "reversed_by":    "Reversed by",
    "modifies":       "Modifies",
    "modified_by":    "Modified by",
    "documents":      "Documents",
    "documented_by":  "Documented by",
    "cleans_up":      "Cleans up",
    "cleaned_up_by":  "Cleaned up by",
    "split_from":     "Split from",
    "split_into":     "Split into",
    "relates_to":     "Relates to",
}


def parse_parent_filter(value: str) -> int:
    """Parse a --parent value: 'none' for root tasks, or a task ID (E-NNN or NNN)."""
    s = value.strip().lower()
    if s == "none":
        return PARENT_NONE
    if s.startswith("e-"):
        s = s[2:]
    try:
        return int(s)
    except ValueError:
        # NO-REPORT: a --parent value is the invocation's own, so a mistyped one
        # is rewritten and tried again. The user never needs to hear about it.
        raise agent_help.no_report(
            f"Invalid parent '{value}'. Expected 'none' or a task ID (e.g. E-101)",
            "Pass none or a task id and retry",
        )


def normalize_waiting_on(value: str) -> str:
    """`waiting_on` as stored: comma-separated entries (forge logins, the role
    `maintainers`, or free text), each stripped, empties dropped, order kept."""
    parts = [p.strip() for p in value.split(",")]
    return ",".join(p for p in parts if p)


# Field labels for change output emitted by state-mutating commands (E-1120).
_FIELD_LABELS = {
    "status":      "Status",
    "phase":       "Phase",
    "title":       "Title",
    "description": "Description",
    "plan":        "Plan",
    "parent_id":   "Parent",
    "complexity":  "Complexity",
    "risk":        "Risk",
    "outcome":     "Outcome",
    "reason":      "Reason",
    "notes":       "Notes",
    "becomes":     "Becomes",
    "delivery":    "Delivery",
    "pr_url":      "Pull request",
    "waiting_on":  "Waiting on",
    "denial":      "Denial",
}


_CHANGE_TRUNC_LEN = 40  # max chars for title/description/outcome in change output


def _truncate(s: str, n: int = _CHANGE_TRUNC_LEN) -> str:
    """Truncate a string to n chars, adding ellipsis if needed."""
    return s if len(s) <= n else s[: n - 3] + "..."


def _format_field_value(name: str, value) -> str:
    """Format a field value for change-output display ('<old> -> <new>')."""
    if value is None:
        return "∅"
    if name == "parent_id":
        try:
            return task_id_display(int(value))
        except (TypeError, ValueError):
            return str(value)
    if name in ("plan", "notes"):
        return "<set>" if value else "<cleared>"
    if name in ("title", "description", "outcome", "reason", "denial"):
        s = str(value)
        if not s:
            return "∅"
        return _truncate(s)
    return str(value)


def _emit_field_changes(
    item_id: int,
    title: str | None,
    changes: list,
    suffix: str | None = None,
):
    """Print 'Updated E-NNN (<title>): ' header and one '• <Label>: <old> -> <new>' bullet per change.

    `changes` is a list of (field_name, old_value, new_value) tuples.
    `suffix`, if given, is appended as a parenthesized note on the header line
    before the colon (e.g., '(cascaded to 3 descendants)').
    """
    bullet = click.style("•", fg="cyan")
    header = f"Updated {_task_label(item_id, title)}"
    if suffix:
        header += f" {suffix}"
    click.echo(header + ":")
    for name, old, new in changes:
        label = _FIELD_LABELS.get(name, name)
        click.echo(f"{bullet} {label}: {_format_field_value(name, old)} -> {_format_field_value(name, new)}")


def _task_label(item_id: int, title: str | None) -> str:
    """'E-NNN (<truncated title>)', the subject every change block opens on."""
    label = task_id_display(item_id)
    return f"{label} ({_truncate(title)})" if title else label


def _echo_labeled_rows(rows: list[tuple[str, str]]) -> None:
    """Print '  • <Label>:<pad> <value>' rows, values aligned to one column.

    The output shape `task claim` and `task spawn` end on (E-1428). Alignment
    is the whole point: those blocks mix a status transition with a filesystem
    path, and ragged labels made the path — the one value a reader is scanning
    for — start at a different column on every line.

    Two spaces of indent, because the caller-specific next step E-2106 prints
    below these rows is indented the same way; the block reads as one thing
    hanging off the header rather than two lists at different depths.
    """
    if not rows:
        return
    bullet = click.style("•", fg="cyan")
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        click.echo(f"  {bullet} {label + ':':<{width + 1}} {value}")


_VERB_CHECK_PROMPT_TEMPLATE = (
    "Is '{word}' a verb? "
    "If it is say 'YES:' and then provide a definition. "
    "Your definition should be a single statement that does NOT include the "
    "verb in the statement. "
    "If not, just reply 'NO'"
)


def _check_verb_via_haiku(word: str) -> tuple[bool, str | None]:
    """Ask a model whether `word` is a verb (E-1264).

    Invokes the `claude` binary directly via PATH lookup — no shell, no alias
    expansion, so users' `claude` shell wrappers are bypassed.

    The model is resolved through `config.internal_model("verb_check")`
    (E-1859), the one resolver every internal call shares, rather than being
    hardcoded here. Its default is still `haiku`, so behavior is unchanged
    until a user configures otherwise.

    Returns (True, definition) only on a clean `YES: <text>` reply with a
    non-empty definition. Every other outcome — `NO`, malformed output,
    timeout, missing binary, non-zero exit — returns (False, None), causing
    the caller to fall through to the standard verb-rejection error.
    """
    import subprocess
    from endless import config, internal_claude
    prompt = _VERB_CHECK_PROMPT_TEMPLATE.format(word=word)
    try:
        # Hook-suppressed (E-1470): a bare `claude -p` here inherits the
        # caller's TMUX_PANE and false-ends the live caller's session.
        result = internal_claude.run_internal_claude(
            prompt, model=config.internal_model("verb_check"), timeout=30,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False, None
    if result.returncode != 0:
        return False, None
    response = result.stdout.strip()
    if not response.startswith("YES:"):
        return False, None
    definition = response[len("YES:"):].strip()
    if not definition:
        return False, None
    return True, definition


# E-1993: a title is recognizable, not descriptive; a description says WHAT the
# task is and nothing else. E-2187 rewrote every task in the corpus within these
# caps (titles p95 59, descriptions p95 202), so they are attainable, not
# aspirational. Decisions keep their own, longer description cap.
TITLE_MAX_LENGTH = 60
DESCRIPTION_MAX_LENGTH = 256
DECISION_DESCRIPTION_MAX_LENGTH = 1024

# A task, decision or session id cited in a title or description (E-1993). The
# text is read without opening anything else, and "informs E-1993's caps" cannot
# be; the relationship belongs in a task link. Ids stay allowed in every
# content row (context, analysis, plan, notes, outcome, reason).
_CITED_ID = re.compile(r"(?<![A-Za-z0-9-])(?:E|ED|ES)-\d+\b")

# The no-change half of a verdict line (E-2097). A refusal that never says
# whether it partially applied leaves the caller to find out by reading the
# record back — or, as happened, by writing a probe value to a live task.
# The verb that refused picks the precise one; NOTHING_WRITTEN is the default
# because these validators are shared (decisions call the description one), and
# a shared default that says "created" would be wrong half the time.
NOTHING_CREATED = "Nothing was created."
NOTHING_CHANGED = "Nothing was changed."
NOTHING_WRITTEN = "Nothing was written."

# Fifteen refusals in this module say "there is no such id", and every one of
# them is the same refusal: the id in the invocation is wrong, the listing says
# what the right one is, and nothing about a mistyped id needs the user. One
# constant so the fifteen cannot drift into fifteen different remedies for the
# one mistake.
_NO_SUCH_ID_REMEDY = (
    "Re-check the id (endless task list, or task search) and retry with the "
    "right one"
)

# The same for a relation type: the vocabulary is closed and the message has
# just listed it, so the next call is the fix.
_RELATION_TYPE_REMEDY = "Pick a listed relation type and retry"

# Where text that does not belong in a title or description goes instead
# (E-1993, per E-2187's survey). The error message is the teaching surface, so
# each remedy names destinations, not only the limit.
_TITLE_REMEDY = (
    f"A title names WHAT in at most {TITLE_MAX_LENGTH} characters: drop the how "
    "(\"via…\", \"by…\"), the why (\"so that…\", \"to avoid…\") and any "
    "colon, dash or parenthetical list of sub-parts; put the how in --analysis "
    "and why the task exists in --context."
)
_DESCRIPTION_REMEDY = (
    f"A description is WHAT the task is, in at most {DESCRIPTION_MAX_LENGTH} "
    "characters and one line. Why the task exists, how things work today and the "
    "evidence go in --context; the how, design, rationale, scope and open "
    "questions go in --analysis (or --plan once the work is approved); "
    "relationships go in a task link, never an id in the text."
)
_CITED_ID_REMEDY = (
    "Name the other task or decision in words and record the relationship as a "
    "task link (--blocks, --blocked-by, --relates-to, --implements, --cleans-up, "
    "--duplicates, --supersedes). Ids are fine in --context, --analysis, --plan and "
    "--notes."
)
# Decisions keep the older wording: their description is not under E-1993's
# field model.
_LONG_FORM_REMEDY = (
    "Long-form goes in --analysis (rationale) or --plan (the plan); "
    "the title names WHAT and the description is a 2-3 sentence blurb."
)


class _Refusal(NamedTuple):
    """One field problem, held rather than raised, so a call can report all of them.

    `verdict` is the dense fragment for the one-line verdict — measured
    numbers, never an adjective, because the number is what makes the
    correction computable. `remedy` says where the content belongs instead;
    identical remedies dedupe. `guidance` is the full teaching block, unchanged
    from what this refusal has always printed.

    `blank_before` reproduces the blank line the title-length refusal has
    always echoed to stderr ahead of itself. It is suppressed for an agent:
    the point of the bracket is that the verdict is the FIRST line, and a
    leading blank makes it the second.
    """
    verdict: str
    remedy: str
    guidance: str
    blank_before: bool = False


def _title_problems(title: str, force: bool) -> list[_Refusal]:
    """Everything wrong with a title, collected (E-2097).

    Reject titles that don't start with a registered actionable verb. On a
    miss, ask claude haiku whether the first word is a verb; if YES,
    auto-register it (E-1264) and let the title pass. NO / failure falls
    through to the standard refusal.

    Also reject titles longer than TITLE_MAX_LENGTH (E-1517). Length is a
    structural constraint, not a heuristic — `force` does NOT bypass it.

    Add new verbs manually with: endless verb add <new-verb> --definition "<def>"
    """
    if len(title) > TITLE_MAX_LENGTH:
        # Length short-circuits the verb check, as it always has: a title
        # 34 characters over the cap is not being refused for its first word,
        # and the verb check costs a model call to say so.
        return [_Refusal(
            verdict=f"title {len(title)}>{TITLE_MAX_LENGTH} chars",
            remedy=_TITLE_REMEDY,
            blank_before=True,
            guidance=(
                f"Title is {len(title)} characters; max is {TITLE_MAX_LENGTH}.\n"
                f"\n"
                f"A title is recognizable, not descriptive: it names WHAT. It is NOT\n"
                f"  - the how: drop \"via…\", \"by…\", \"using…\" — mechanism goes in --analysis;\n"
                f"  - the why: drop \"so that…\", \"to avoid…\" — why the task exists goes in --context;\n"
                f"  - a table of contents: no colon, dash or parenthetical listing sub-parts;\n"
                f"  - a task or decision id: name it in words and add a task link;\n"
                f"  - a qualifier that does not distinguish it from a sibling title.\n"
                f"\n"
                f"  before: Replace tasks.tier with complexity and risk rating axes proposed at submit and ratified at approve\n"
                f"  after:  Replace tasks.tier with complexity and risk rating\n"
            ),
        )]

    problems = _cited_id_problems("title", title)
    first_word = title.split()[0].lower() if title.strip() else ""
    from endless import matchers
    verbs = matchers.get_verbs()
    if first_word in verbs or force:
        return problems

    # E-1264: ask claude haiku whether the first word is a verb. If YES,
    # auto-register it and let the title pass. This removes the agent's
    # bypass option (rewriting the title with a different verb) that was
    # wasting tokens across sessions. NO / failure paths fall through to
    # the standard refusal below.
    is_verb, definition = _check_verb_via_haiku(first_word)
    if is_verb and definition:
        try:
            matchers.add_verb(value=first_word, definition=definition)
        except ValueError:
            pass
        except RuntimeError as exc:
            # `add_verb` writes verbs.jsonl and THEN commits it, so by the time
            # the commit can fail the verb is already registered on disk and the
            # file is left MODIFIED on the main checkout. That is why this
            # refusal does not say "nothing changed": the task write never
            # happened, and the verb write did, and both halves have to be said.
            #
            # The lie would be the expensive half. A plain retry now passes the
            # verb gate — the verb is registered — and files the task, so an
            # agent told "nothing changed" would conclude the retry had fixed
            # everything while verbs.jsonl sat uncommitted on main. REPORT
            # because clearing that is the user's: committing on the main
            # checkout is not something a session working in a worktree does.
            raise agent_help.report(
                f"Auto-registered the verb '{first_word}', but committing "
                f".endless/verbs.jsonl on the main checkout failed. No task was "
                f"created and no field was changed; the verb IS registered on "
                f"disk, and verbs.jsonl is left modified on the main checkout.",
                "whether to commit the newly registered verb on main or revert "
                "verbs.jsonl there",
                text=(
                    f"Could not commit .endless/verbs.jsonl on the main "
                    f"checkout:\n"
                    f"  {exc}\n"
                    f"No task was created. The verb '{first_word}' IS "
                    f"registered — verbs.jsonl was written before the commit "
                    f"was attempted — and that file is left modified on the "
                    f"main checkout."
                ),
            ) from exc
        else:
            click.echo(
                click.style("•", fg="cyan")
                + f" Auto-registered verb '{first_word}': {definition}"
            )
            return problems

    register_cmd = (
        f"endless verb add '{first_word}' --definition \"<short definition>\""
    )

    if agent_help.agent_facing():
        guidance = (
            f"Title must start with an actionable verb. '{first_word}' is not registered.\n"
            f"\n"
            f"  Decide: does '{first_word}' name an action?\n"
            f"  (Can a person DO it? 'consider' yes. 'maybe' no.)\n"
            f"\n"
            f"  IF YES:  {register_cmd}\n"
            f"  IF NO:   rewrite the title with a verb.\n"
            f"           Do not register a non-verb to bypass this gate.\n"
            f"\n"
            f"  Registering a non-verb defeats the check for everyone — including future-you."
        )
    else:
        guidance = (
            f"Title must start with an actionable verb. '{first_word}' is not registered.\n"
            f"  Register it (if it really is a verb): {register_cmd}"
        )
    return problems + [_Refusal(
        verdict=f"title's first word '{first_word}' is not a registered verb",
        remedy=(f"Register a real verb with: {register_cmd} — otherwise rewrite "
                f"the title; never register a non-verb to get past this."),
        guidance=guidance,
    )]


def _cited_id_problems(field: str, text: str) -> list[_Refusal]:
    """A task, decision or session id cited in a title or description (E-1993)."""
    ids = list(dict.fromkeys(_CITED_ID.findall(text)))
    if not ids:
        return []
    cited = ", ".join(ids)
    return [_Refusal(
        verdict=f"{field} cites {cited}",
        remedy=_CITED_ID_REMEDY,
        guidance=(
            f"The {field} cites {cited}. A {field} is read on its own, in lists,\n"
            f"  without opening anything else, so an id in it says nothing.\n"
            f"  {_CITED_ID_REMEDY}"
        ),
    )]


def _description_problems(
    description: str | None,
    max_length: int = DESCRIPTION_MAX_LENGTH,
    for_task: bool = True,
) -> list[_Refusal]:
    """Everything wrong with a description, collected (E-2097).

    Reject descriptions longer than `max_length` or with embedded newlines, and
    — for a task (E-1993) — any cited task, decision or session id. A task
    description says WHAT the task is; everything else has a named home, and
    the refusal says which. Decisions pass `for_task=False` and their own cap:
    their description is not under the task field model. Empty or None is
    allowed here; required-ness is E-963's concern.

    Every problem is reported together. They used to be sequential raises, so
    a description that was long AND multi-line cost two round trips to learn.
    """
    if not description:
        return []
    remedy = _DESCRIPTION_REMEDY if for_task else _LONG_FORM_REMEDY
    problems: list[_Refusal] = []
    if len(description) > max_length:
        if for_task:
            guidance = (
                f"Description is {len(description)} characters; max is {max_length}.\n"
                f"  A description is WHAT the task is — for a bug, the defect in one\n"
                f"  sentence. It is NOT:\n"
                f"  - the how (mechanism, files, flags, steps): --analysis, or --plan\n"
                f"    once the work is approved;\n"
                f"  - the world as it is today, the backstory or the evidence: --context;\n"
                f"  - why this approach (alternatives, tradeoffs): --analysis;\n"
                f"  - a pointer (\"see the analysis\", \"plan attached\"): drop it;\n"
                f"  - history (progress, dated updates, who said what): --notes;\n"
                f"  - a task or decision id: name it in words; the relationship is a\n"
                f"    task link (--blocks, --relates-to, …);\n"
                f"  - two tasks: if it needs \"Separately, …\", file a second task."
            )
        else:
            guidance = (
                f"Description is {len(description)} characters; max is {max_length}.\n"
                f"  Description is a 2-3 sentence blurb, not a dissertation. Long-form context\n"
                f"  belongs in a dedicated field: analysis in --analysis, plans/verification in --plan."
            )
        problems.append(_Refusal(
            verdict=f"description {len(description)}>{max_length} chars",
            remedy=remedy,
            guidance=guidance,
        ))
    if "\n" in description or "\r" in description:
        problems.append(_Refusal(
            verdict="description contains a newline; it must be one line",
            remedy=remedy,
            guidance=(
                "Description must be a single line; embedded newlines are not allowed.\n"
                + ("  Long-form text belongs in --context (why the task exists) or\n"
                   "  --analysis (how): a description is WHAT the task is."
                   if for_task else
                   "  Description is a brief blurb. Long-form context belongs in a dedicated field:\n"
                   "  analysis in --analysis, plans/verification in --plan.")
            ),
        ))
    if for_task:
        problems.extend(_cited_id_problems("description", description))
    return problems


def _refuse(problems: list[_Refusal], action: str) -> None:
    """Refuse once, for every problem found (E-2097). A no-op when there are none.

    The verdict line is assembled here so every refusal that reaches an agent
    has the same shape: sentinel, the command that produced it, the measured
    problems, where the content goes instead, and whether anything changed.
    """
    if not problems:
        return
    verdict = "; ".join(p.verdict for p in problems) + "."
    remedies: list[str] = []
    for problem in problems:
        if problem.remedy and problem.remedy not in remedies:
            remedies.append(problem.remedy)
    summary = " ".join([verdict, action])

    # A lone problem renders today's message unchanged, trailing newline and
    # all — a human must see no difference. Only a multi-problem refusal, which
    # could not happen before, normalizes the seam between guidance blocks.
    if len(problems) == 1:
        guidance = problems[0].guidance
    else:
        guidance = "\n\n".join(p.guidance.rstrip("\n") for p in problems)

    if not agent_help.agent_facing() and any(p.blank_before for p in problems):
        agent_help.info("", err=True)
    # NO-REPORT, for every field problem there is: the content the caller wrote
    # has a named home, the remedy says which, and the next call is the fix.
    # `agent_error` drops out — the factory does what it did, and additionally
    # says out loud that this refusal is the agent's to handle. The remedies
    # move out of the summary into `remedy`, which is where the factory renders
    # them; the verdict line still carries the measured problems, the remedies
    # and whether anything changed, as it did before.
    raise agent_help.no_report(summary, " ".join(remedies), text=guidance)


def _first_word(text: str) -> str:
    """The lowercased first word of `text`, trailing punctuation dropped."""
    words = text.split()
    return words[0].lower().rstrip(".,:;!?") if words else ""


def _description_verb_problems(title: str, description: str) -> list[_Refusal]:
    """A description starts with its title's verb (E-1993).

    A description that opens with why the task exists, what is broken today, or
    when something happens is measurably harder to read than one that says what
    the task will do. Starting with the title's verb makes the WHAT the first
    thing written, mechanically. Compared case-insensitively, first word to
    first word.
    """
    want, got = _first_word(title), _first_word(description)
    if not want or not description.strip() or want == got:
        return []
    return [_Refusal(
        verdict=f"description starts with '{got}', title with '{want}'",
        remedy=(f"Start the description with the title's verb ('{want.capitalize()}') "
                f"and say what the task will do; when comes after what, why it "
                f"exists goes in --context, specifics in --analysis or --plan."),
        guidance=(
            f"The description starts with '{got}'; it must start with the title's\n"
            f"  verb, '{want}'.\n"
            f"  Lead with what the task will do. Say when after what, not before;\n"
            f"  put why it exists and how things work today in --context, and\n"
            f"  specifics (hooks, tables, flags) in --analysis or --plan."
        ),
    )]


def validate_fields(
    title: str | None = None,
    description: str | None = None,
    force: bool = False,
    action: str = NOTHING_WRITTEN,
    current_title: str | None = None,
) -> None:
    """Validate every field of one write, and refuse ONCE with all the problems.

    The write boundary for `task add` and `task update`. Passing None for a
    field means "not being written", which is not the same as writing an empty
    one — `task update` clears a description with the empty string.

    Collecting first is the point (E-2097). Raising on the first failure made a
    title-and-description problem cost two refusals to discover, and each
    refusal read as the only thing wrong.
    """
    problems: list[_Refusal] = []
    if title is not None:
        problems.extend(_title_problems(title, force))
    if description is not None:
        problems.extend(_description_problems(description))
        # Checked only when the description is written, against the title it
        # will sit under: the new one if this write sets it, else the stored
        # one. A title-only edit is not refused for an older description.
        effective_title = title if title is not None else current_title
        if effective_title:
            problems.extend(_description_verb_problems(effective_title, description))
    _refuse(problems, action)


def validate_title(title: str, force: bool = False):
    """Validate a title on its own. See `_title_problems` for the rules."""
    _refuse(_title_problems(title, force), NOTHING_WRITTEN)


def validate_description(description: str | None):
    """Validate a DECISION's description. See `_description_problems`.

    Decisions are the only caller: a task description is validated with its
    title by `validate_fields`, under the task field model (E-1993)."""
    _refuse(_description_problems(
        description, max_length=DECISION_DESCRIPTION_MAX_LENGTH, for_task=False,
    ), NOTHING_WRITTEN)


def task_id_display(item_id: int) -> str:
    """Format a task ID for display: E-123"""
    return f"E-{item_id}"


def session_id_display(session_id: int) -> str:
    """Format an endless session ID for display: ES-123 (E-1261).

    Sessions and tasks are separate id spaces that both used to render as
    `E-NNN`, so a session id sitting next to a task id in the same block was
    indistinguishable. The two-letter `ES-` prefix disambiguates. Introduced
    here for `task show`'s Created:/Sessions: (E-1866); sweeping the rest of
    the session surfaces is E-1261's job.
    """
    return f"ES-{session_id}"


def _hierarchical_label_prefix(item_id: int, parent_id: int | None) -> str:
    """Hierarchical id prefix for a handoff's task line (E-1620).

    A task with a parent renders `E-<parent>/E-<id>`; a root task (standalone
    or epic) renders the bare `E-<id>`. The rule keys solely on parent
    presence, regardless of the parent's type. Introduced to label background
    agents in Agent View; it outlived them (E-2074) because every handoff
    opens with the same line.
    """
    if parent_id:
        return f"{task_id_display(parent_id)}/{task_id_display(item_id)}"
    return task_id_display(item_id)


def parse_task_id(value: str) -> int:
    """Parse a task ID from user input, stripping optional E- prefix."""
    s = value.strip()
    if s.upper().startswith("E-"):
        s = s[2:]
    return int(s)


def _main_root_for_task(task_id: int) -> Path | None:
    """Return the registered main-checkout root of the project this task belongs to."""
    row = db.query(
        "SELECT p.path FROM projects p "
        "JOIN live_tasks t ON t.project_id = p.id "
        "WHERE t.id = ? LIMIT 1",
        (task_id,),
    )
    if not row:
        return None
    return resolved(row[0]["path"])


def _worktree_for_task(task_id: int) -> Path | None:
    """Return the worktree Path for a task if one exists, else None.

    E-1216: plan files for a task live in its worktree, not in main. This is
    the canonical "where do plan-file writes go?" resolver. Lookup is by
    deterministic path (<main>/.endless/worktrees/e-<id>/), with the
    `.endless/worktree.json` companion's mere presence (not its task_id
    field) acting as the "endless-managed marker" per E-1301.
    """
    from endless.worktree_cmd import (
        _task_id_from_worktree_path,
        _warn_if_companion_disagrees,
        _read_companion,
    )
    main_root = _main_root_for_task(task_id)
    if main_root is None:
        return None
    wt_dir = main_root / ".endless" / "worktrees" / f"e-{task_id}"
    companion_path = wt_dir / ".endless" / "worktree.json"
    if not wt_dir.is_dir() or not companion_path.exists():
        return None
    if _task_id_from_worktree_path(wt_dir) != f"E-{task_id}":
        return None
    companion = _read_companion(wt_dir)
    _warn_if_companion_disagrees(wt_dir, companion)
    return wt_dir


def _display_path(p: Path) -> str:
    """Display a Path with $HOME collapsed to ~."""
    s = str(p)
    home = str(Path.home())
    return s.replace(home, "~", 1) if s.startswith(home) else s


def _mirror_task_doc(
    task_id: int, name: str, content: str, commit: bool = True,
) -> Path | None:
    """Mirror one task content row onto the project's MAIN checkout.

    Each content name (plan, outcome, reason, analysis, notes) lands at
    `.endless/tasks/e-NNNN/<name>.md` there, beside that task's suite files.
    The task_content row is the source of truth and is written separately via
    the task event payload; this writes the human-readable projection of it and
    commits that file on main.

    E-2137 moved this off the task branch. It used to write
    `<worktree>/.endless/<subdir>/E-NNN.md` and commit it on the branch whenever
    a worktree existed, where it waited for a land — 123 of 139 genuinely
    unlanded commits across the fleet were exactly that. The authoritative half
    of the same write, the ledger entry, has always been enforced onto main; the
    mirror follows it there, at the same time and by the same route.

    It follows the ledger in the other direction too: under a per-worktree
    sandbox DB, nothing is written at all. A sandbox exists so that exercising
    endless from a dev worktree cannot touch real state, and a file committed on
    the main checkout is real state — the same reason a sandbox emit skips the
    ledger auto-commit (E-1729).

    Empty content removes the mirror instead (E-1562): an emptied content has
    no row, so a file left behind would show text the database no longer has.
    `commit=False` leaves the change uncommitted, for a bulk caller that commits
    every mirror it touched as one (doc_mirror.commit_changes_on_main).

    Returns the change made (or, with `commit=False`, to make), or None when
    nothing changed.
    """
    if config.db_context_is_sandbox():
        return None
    kind = doc_mirror.kind_for(name)
    main_root = _main_root_for_task(task_id)
    if main_root is None:
        return None

    rel_path = doc_mirror.task_doc_path(task_id, kind.stem)
    if not content.strip():
        return doc_mirror.remove_from_main(
            main_root, rel_path,
            doc_mirror.task_doc_subject("remove", kind.label, task_id),
            kind.label, commit=commit,
        )
    action = "update" if (main_root / rel_path).exists() else "add"
    return doc_mirror.write_to_main(
        main_root, rel_path, content,
        doc_mirror.task_doc_subject(action, kind.label, task_id),
        kind.label, commit=commit,
    )


def _resolve_project(name: str | None) -> tuple[int, str]:
    """Resolve project name, return (id, name)."""
    if not name:
        # Under --db main inside a worktree, walk to the main checkout
        # so cwd-keyed lookups find the canonical project row instead of
        # the worktree's path. See config.resolution_cwd.
        cwd = config.resolution_cwd()
        name = project_name_for_cwd(cwd)
        if not name:
            # CONDITIONAL, and genuinely unresolvable here: this command cannot
            # see which project the caller meant. If the directory being worked
            # in is simply not registered, registering it is the user's call; if
            # the project they meant is registered under another path, naming it
            # is a retry and nothing more.
            raise agent_help.report_if(
                "Not in a registered project directory. "
                "Specify a name: endless task <command> "
                "--project <name>",
                "the project being worked in is not registered at all",
                "look the intended project up (endless project list) and retry "
                "with --project <name>",
                "registering a project is the user's choice",
            )
    row = db.query(
        "SELECT id, name FROM live_projects WHERE name = ?",
        (name,),
    )
    if not row:
        raise agent_help.no_report(
            f"No project found with name '{name}'",
            "List the registered projects (endless project list) and retry with "
            "a correct --project",
        )
    # E-1668: record what this invocation resolved, so the provenance trace can
    # say so when it is not the project enclosing cwd. Recorded at the RESOLVERS
    # rather than per command because "which project answered" is their answer,
    # and a command that resolves none has nothing to declare.
    provenance.record_project(row[0]["name"])
    return row[0]["id"], row[0]["name"]


def _agent_rating_str(row) -> str:
    """The --agent rendering of a row's ratings: ' complexity=low risk=high',
    each key present only when that axis is rated."""
    return "".join(
        f" {axis}={row[axis]}" for axis in ratings.AXES if row[axis]
    )


def _render_flat_table(rows):
    """Render rows as a flat table with ID, Phase, Status, Rating, Title columns."""
    try:
        term_width = os.get_terminal_size().columns
    except OSError:
        term_width = 80

    # The Rating column (complexity/risk, E-1813) appears only when some row is
    # rated; the columns may not exist in every query that renders here.
    has_rating = (
        rows and "complexity" in rows[0].keys()
        and any(r["complexity"] or r["risk"] for r in rows)
    )

    # E-2064: the Status cell is the BARE status here. The supersession notes
    # (E-1956 `superseded by`, E-1185 `duplicates`) belong to `task show`, which
    # has one status and unlimited width. A table has many rows sharing one
    # column, so the longest cell — 'obsolete (superseded by E-1367)', roughly
    # three times a bare status — is charged to every row's title. A handful of
    # annotated rows cannot cost the whole table its titles for a fact any
    # reader recovers by opening the task.
    id_w = max(2, max(len(task_id_display(r["id"])) for r in rows))
    ph_w = max(5, max(len(r["phase"]) for r in rows))
    st_w = max(6, max(len(r["status"]) for r in rows))
    ra_w = max(6, max(
        len(ratings.pair(r["complexity"], r["risk"])) for r in rows
    )) if has_rating else 0
    gap = "  "
    fixed_width = id_w + ph_w + st_w + len(gap) * 3
    if has_rating:
        fixed_width += ra_w + len(gap)
    title_width = max(20, term_width - fixed_width)
    display_titles = []
    for row in rows:
        title = row["title"]
        if len(title) > title_width:
            title = title[:title_width - 1] + "…"
        display_titles.append(title)
    max_title_len = max(len(t) for t in display_titles) if display_titles else 5

    header = f"{'ID':<{id_w}}{gap}{'Phase':<{ph_w}}{gap}{'Status':<{st_w}}"
    sep = f"{'─'*id_w}{gap}{'─'*ph_w}{gap}{'─'*st_w}"
    if has_rating:
        header += f"{gap}{'Rating':<{ra_w}}"
        sep += f"{gap}{'─'*ra_w}"
    header += f"{gap}Title"
    sep += f"{gap}{'─'*max_title_len}"
    click.echo(header)
    click.echo(sep)

    for row, title in zip(rows, display_titles):
        line = (
            f"{task_id_display(row['id']):<{id_w}}{gap}"
            f"{row['phase']:<{ph_w}}{gap}"
            f"{row['status']:<{st_w}}"
        )
        if has_rating:
            rating_str = ratings.pair(row["complexity"], row["risk"])
            line += f"{gap}{rating_str:<{ra_w}}"
        line += f"{gap}{title}"
        click.echo(line)


def show_plan(
    project_name: str | None = None,
    show_all: bool = False,
    status_filter: list[str] | None = None,
    phase_filter: str | None = None,
    complexity_filter: str | None = None,
    risk_filter: str | None = None,
    parent_id: int | None = None,
    related_to_id: int | None = None,
    rel_type: str | None = None,
    sort_by: str | None = None,
    agent: bool = False,
    as_json: bool = False,
    type_filter: str | None = None,
    removed_only: bool = False,
    limit: int | None = None,
    no_limit: bool = False,
    delivery_filter: list[str] | None = None,
):
    """Show tasks for a project as a flat sorted table.

    When type_filter is set (e.g. "epic"), the query joins task_types and
    keeps only rows whose type slug matches — this is the single-source
    listing path shared by `endless epic list`.

    `removed_only` (E-1929) REPLACES the live set rather than adding to it: it
    reads the raw `tasks` table filtered to removed = 1, so removed and live
    rows never interleave in one listing. It also bypasses the default
    terminal-status exclusion — a removed task keeps whatever status it had, and
    "show me what was removed" should not silently drop the obsolete ones. An
    explicit --status still narrows it.

    The row cap (E-2071) is applied AFTER the query, not pushed into it, so the
    footer can name an exact remainder and the confirmed tally below stays a
    tally of the whole set rather than of the rendered page.
    """

    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    project_id, proj_name = _resolve_project(project_name)

    # Reads go through task_tree — live_tasks plus effective_parent_id — so
    # removed rows can never leak into a listing AND a live task whose parent was
    # removed is filtered by where it renders (E-2161). --removed is the one
    # exception, and says so above: it exists to show removed rows, so it reads
    # `tasks` and filters on the literal parent_id, which is the only parentage a
    # removed row has.
    table = "tasks" if removed_only else "task_tree"
    parent_col = "parent_id" if removed_only else "effective_parent_id"
    join = ""
    where = "WHERE pi.project_id = ?"
    params: list = [project_id]
    if removed_only:
        where += " AND pi.removed = 1"
        show_all = True
    if type_filter is not None:
        join = " JOIN task_types tt ON tt.id = pi.type_id"
        where += " AND tt.slug = ?"
        params.append(type_filter)
    if status_filter:
        placeholders = ",".join("?" for _ in status_filter)
        where += f" AND pi.status IN ({placeholders})"
        params.extend(status_filter)
    elif not show_all:
        where += f" AND pi.status NOT IN ({statuses.sql_list('terminal')})"
    if phase_filter:
        where += " AND pi.phase = ?"
        params.append(phase_filter)
    for axis, value in (("complexity", complexity_filter), ("risk", risk_filter)):
        if value is not None:
            clause, clause_params = ratings.filter_sql("pi", axis, value)
            where += clause
            params.extend(clause_params)
    if parent_id is not None:
        if parent_id == PARENT_NONE:
            where += f" AND pi.{parent_col} IS NULL"
        else:
            where += f" AND pi.{parent_col} = ?"
            params.append(parent_id)
    # E-2787: a task's delivery is resolved through its project's config, which
    # only Go reads, so Go names the matching ids.
    if delivery_filter:
        from endless import pr_cmd
        matching = provenance.rows_of(pr_cmd._go(
            ["ids", "--project", proj_name, "--delivery", ",".join(delivery_filter)]))
        if not matching:
            where += " AND 0 = 1"
        else:
            where += f" AND pi.id IN ({','.join('?' for _ in matching)})"
            params.extend(matching)
    if related_to_id is not None:
        related_ids = _related_task_ids(related_to_id, rel_type)
        if not related_ids:
            # No related tasks — empty result via impossible WHERE
            where += " AND 0 = 1"
        else:
            placeholders = ",".join("?" for _ in related_ids)
            where += f" AND pi.id IN ({placeholders})"
            params.extend(related_ids)

    sort_col_map = {
        "id": "pi.id",
        "status": "pi.status",
        "phase": "CASE pi.phase WHEN 'urgent' THEN 0 WHEN 'now' THEN 1 WHEN 'next' THEN 2 WHEN 'later' THEN 3 WHEN 'maybe' THEN 4 ELSE 5 END",
        "complexity": ratings.sort_sql("pi", "complexity"),
        "risk": ratings.sort_sql("pi", "risk"),
        "created": "pi.created_at",
        "title": "pi.title",
    }
    if not sort_by:
        sort_by = "id"
    order_by = sort_col_map.get(sort_by, "pi.sort_order")

    rows = db.query(
        f"SELECT pi.id, pi.phase, COALESCE(pi.title, pi.description) as title, "
        f"pi.description, pi.status, pi.parent_id, "
        f"pi.created_at, pi.completed_at, {ratings.select_sql('pi')} "
        f"FROM {table} pi{join} {where} "
        f"ORDER BY {order_by}",
        tuple(params),
    )

    noun = "removed tasks" if removed_only else "tasks"
    if not rows:
        if as_json:
            # E-1668: a no-match render still names the store it asked. "No
            # matches" from the wrong database reads exactly like "no matches"
            # from the right one, which is the founding incident's own shape.
            click.echo(provenance.empty_rows_json())
        elif agent:
            click.echo(f"# {proj_name}\n(no {noun})")
        else:
            click.echo(
                click.style("•", fg="cyan")
                + f" No {noun} for "
                + click.style(proj_name, bold=True)
            )
        return

    # E-1956: the supersession travels with the status. E-1185: `duplicates` is
    # the second relation with that property. E-2064 narrows "every output mode"
    # to these two: the human table below renders the bare status, so it must
    # not pay for two queries it never reads.

    # Both tallies are taken BEFORE the cap: the summary line reports the whole
    # result set, and the footer says how much of it is off-screen.
    total = len(rows)
    confirmed = sum(1 for r in rows if r["status"] == "confirmed")
    rows, hidden = rowcap.cap_rows(rows, cap)

    _ids = [row["id"] for row in rows]
    superseded = superseded_by_map(_ids) if (as_json or agent) else {}
    duplicated = duplicates_map(_ids) if (as_json or agent) else {}
    # E-2444: a `landed` row names its open post-land items in every format.
    post_land = {row["id"]: _open_post_land(row) for row in rows
                 if row["status"] == "landed"}

    if as_json:
        import json
        out = [
            {
                "id": f"E-{row['id']}",
                "phase": row["phase"],
                "status": row["status"],
                # JSON is DATA, not a rendering, so the relation is emitted
                # whenever it exists — the terminal-status gate the human and
                # --agent views apply is a display rule, and a consumer is
                # entitled to the raw fact. Always present (possibly empty) so
                # an absent key never has to be read as "not replaced" /
                # "not a duplicate" (E-1185 adds `duplicates` on the same rule).
                "superseded_by": [
                    f"E-{i}" for i in superseded.get(row["id"], ())
                ],
                "duplicates": [
                    f"E-{i}" for i in duplicated.get(row["id"], ())
                ],
                "complexity": row["complexity"],
                "risk": row["risk"],
                "title": row["title"],
                "parent": f"E-{row['parent_id']}" if row["parent_id"] else None,
                "created": row["created_at"],
                "confirmed": row["completed_at"] or None,
                "open_post_land": (
                    [it["label"] for it in post_land[row["id"]]]
                    if row["id"] in post_land else None
                ),
            }
            for row in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    if agent:
        click.echo(f"# {proj_name} (removed)" if removed_only else f"# {proj_name}")
        for row in rows:
            rating_str = _agent_rating_str(row)
            # key=value rather than the human view's parenthetical, so the line
            # stays parseable — but in the same position, right after the status
            # it qualifies.
            rb_str = (
                " superseded_by=" + ",".join(
                    f"E-{i}" for i in superseded[row["id"]]
                )
            ) if superseded_by_note(row["status"], superseded.get(row["id"])) else ""
            dup_str = (
                " duplicates=" + ",".join(
                    f"E-{i}" for i in duplicated[row["id"]]
                )
            ) if duplicates_note(row["status"], duplicated.get(row["id"])) else ""
            pl_str = (
                " post_land_open=" + ",".join(it["label"] for it in post_land[row["id"]])
            ) if post_land.get(row["id"]) else ""
            click.echo(
                f"E-{row['id']} {row['phase']} "
                f"{row['status']}{rating_str}{rb_str}{dup_str}{pl_str} {row['title']}"
            )
        rowcap.echo_footer(hidden, agent=True)
        return

    # Header
    click.echo()
    click.echo(
        click.style(
            f"Removed tasks for {proj_name}" if removed_only
            else f"Tasks for {proj_name}",
            bold=True,
        )
    )

    _render_flat_table(rows)
    rowcap.echo_footer(hidden)
    for tid, open_items in post_land.items():
        if open_items:
            click.echo(f"{task_id_display(tid)} is landed; open post-land items: "
                       + ", ".join(it["label"] for it in open_items))

    click.echo()
    # The tally counts the WHOLE result set, not the rendered page — with the
    # footer above it, "20 of 1360" is legible; two numbers that both say 20
    # are the silence this task removed.
    click.echo(click.style(
        f"{total} item(s)"
        + (f", {confirmed} confirmed" if confirmed else ""),
        dim=True,
    ))


def next_tasks(
    project_name: str | None = None,
    show_all: bool = False,
    limit: int | None = None,
    no_limit: bool = False,
    agent: bool = False,
    as_json: bool = False,
    complexity: str | None = None,
    risk: str | None = None,
    phase_filter: str | None = None,
    parent_id: int | None = None,
):
    """Show top actionable leaf tasks, ranked by priority."""

    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    where = (
        f"WHERE t.status NOT IN ({statuses.sql_list('not-actionable')}) "
        # E-2161: childless is judged on the EFFECTIVE tree — the one the user
        # sees. A task whose only child was removed is a leaf again and belongs
        # here; a task whose live grandchildren were adopted up past a removed
        # child is not one, and its grandchildren are the leaves instead.
        "AND (SELECT count(*) FROM task_tree c WHERE c.effective_parent_id = t.id) = 0 "
        "AND t.id NOT IN ("
        "  SELECT td.target_id FROM task_deps td"
        f"  WHERE td.target_type = 'task' AND td.dep_type IN ({gating_sql_list()})"
        "    AND td.source_id IN ("
        "      SELECT t2.id FROM live_tasks t2 "
        f"      WHERE t2.status NOT IN ({statuses.sql_list('terminal')})"
        "    )"
        ")"
    )
    params: list = []

    for axis, value in (("complexity", complexity), ("risk", risk)):
        if value is not None:
            clause, clause_params = ratings.filter_sql("t", axis, value)
            where += clause
            params.extend(clause_params)

    if phase_filter:
        where += " AND t.phase = ?"
        params.append(phase_filter)

    if parent_id is not None:
        # E-2161: --parent selects on where a task RENDERS, so a live child of a
        # removed parent is listed under the ancestor it is shown under, and
        # `--parent none` means "shown at the root" rather than "parent_id IS
        # NULL" — which after a removal are no longer the same set.
        if parent_id == PARENT_NONE:
            where += " AND t.effective_parent_id IS NULL"
        else:
            where += " AND t.effective_parent_id = ?"
            params.append(parent_id)

    if not show_all:
        # Default: scope to current project (or explicit --project)
        project_id, proj_name = _resolve_project(project_name)
        where += " AND t.project_id = ?"
        params.append(project_id)
    elif project_name:
        # --all with --project makes no sense, but --project wins
        project_id, proj_name = _resolve_project(project_name)
        where += " AND t.project_id = ?"
        params.append(project_id)

    rows = db.query(
        f"SELECT t.id, t.phase, COALESCE(t.title, t.description) as title, "
        f"t.status, {ratings.select_sql('t')}, p.name as project_name "
        f"FROM task_tree t "
        f"JOIN projects p ON t.project_id = p.id "
        f"{where} "
        f"ORDER BY "
        f"  CASE t.phase "
        f"    WHEN 'urgent' THEN 0 WHEN 'now' THEN 1 WHEN 'next' THEN 2 "
        f"    WHEN 'later' THEN 3 WHEN 'maybe' THEN 4 ELSE 5 END, "
        f"  CASE t.status "
        f"    WHEN 'ready' THEN 0 WHEN 'unplanned' THEN 1 "
        f"    WHEN 'revisit' THEN 2 ELSE 3 END, "
        f"  t.updated_at DESC",
        tuple(params),
    )

    if not rows:
        if as_json:
            # E-1668: a no-match render still names the store it asked. "No
            # matches" from the wrong database reads exactly like "no matches"
            # from the right one, which is the founding incident's own shape.
            click.echo(provenance.empty_rows_json())
        elif agent:
            click.echo("# no actionable tasks")
        else:
            click.echo(
                click.style("•", fg="cyan") + " No actionable tasks"
            )
        return

    # Capped before grouping: the ordering that ranks these rows is global, so
    # the cap has to bite on the ranked list, not on each project's slice of it.
    rows, hidden = rowcap.cap_rows(rows, cap)

    if as_json:
        import json
        out = [
            {
                "id": f"E-{row['id']}",
                "phase": row["phase"],
                "status": row["status"],
                "complexity": row["complexity"],
                "risk": row["risk"],
                "title": row["title"],
                "project": row["project_name"],
            }
            for row in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    # Group by project
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["project_name"], []).append(row)

    for proj, items in groups.items():
        if agent:
            click.echo(f"# {proj}")
            for item in items:
                click.echo(
                    f"E-{item['id']} {item['phase']} "
                    f"{item['status']}{_agent_rating_str(item)} {item['title']}"
                )
        else:
            click.echo()
            click.echo(click.style(f"Next up ({proj}):", bold=True))
            _render_flat_table(items)
    rowcap.echo_footer(hidden, agent=agent)
    if not agent:
        click.echo()


def _format_relative(iso_ts: str | None) -> str:
    """Render a UTC ISO-8601 timestamp ('2026-05-26T12:00:00') as a coarse
    relative age: '<n>s ago' / '<n>m ago' / '<n>h ago' / '<n>d ago'."""
    if not iso_ts:
        return "an unknown time ago"
    try:
        dt = datetime.strptime(iso_ts, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return iso_ts
    delta = max(0, int((datetime.now(timezone.utc) - dt).total_seconds()))
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"


def _active_status_ranking() -> str:
    """The `WHEN <status> THEN <n>` body ordering the `task active` listing.

    Derived from taskstatus' ordered `active` group (E-1891) so the sort order
    and the WHERE clause above it can never name different statuses — they used
    to be two hand-written lists inside the same query.
    """
    return " ".join(
        f"WHEN '{status}' THEN {rank}"
        for rank, status in enumerate(statuses.get("active"))
    )


def active_tasks(
    project_name: str | None = None,
    show_all: bool = False,
    agent: bool = False,
    as_json: bool = False,
    parent_id: int | None = None,
):
    """Show tasks that are underway or awaiting verification."""

    where = f"WHERE t.status IN ({statuses.sql_list('active')})"
    params: list = []

    if parent_id is not None:
        # E-2161: --parent selects on where a task RENDERS, so a live child of a
        # removed parent is listed under the ancestor it is shown under, and
        # `--parent none` means "shown at the root" rather than "parent_id IS
        # NULL" — which after a removal are no longer the same set.
        if parent_id == PARENT_NONE:
            where += " AND t.effective_parent_id IS NULL"
        else:
            where += " AND t.effective_parent_id = ?"
            params.append(parent_id)

    if not show_all:
        project_id, proj_name = _resolve_project(project_name)
        where += " AND t.project_id = ?"
        params.append(project_id)
    elif project_name:
        project_id, proj_name = _resolve_project(project_name)
        where += " AND t.project_id = ?"
        params.append(project_id)

    rows = db.query(
        f"SELECT t.id, t.phase, COALESCE(t.title, t.description) as title, "
        f"t.status, {ratings.select_sql('t')}, p.name as project_name "
        f"FROM task_tree t "
        f"JOIN projects p ON t.project_id = p.id "
        f"{where} "
        f"ORDER BY "
        f"  CASE t.status {_active_status_ranking()} END, "
        f"  t.updated_at DESC",
        tuple(params),
    )

    if not rows:
        if as_json:
            # E-1668: a no-match render still names the store it asked. "No
            # matches" from the wrong database reads exactly like "no matches"
            # from the right one, which is the founding incident's own shape.
            click.echo(provenance.empty_rows_json())
        elif agent:
            click.echo("# no active tasks")
        else:
            click.echo(
                click.style("•", fg="cyan") + " No active tasks"
            )
        return

    if as_json:
        import json
        out = [
            {
                "id": f"E-{row['id']}",
                "phase": row["phase"],
                "status": row["status"],
                "complexity": row["complexity"],
                "risk": row["risk"],
                "title": row["title"],
                "project": row["project_name"],
            }
            for row in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    # Group by project
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["project_name"], []).append(row)

    for proj, items in groups.items():
        if agent:
            click.echo(f"# {proj}")
            for item in items:
                click.echo(
                    f"E-{item['id']} {item['phase']} "
                    f"{item['status']} {item['title']}"
                )
        else:
            click.echo()
            click.echo(click.style(f"Active ({proj}):", bold=True))
            _render_flat_table(items)
    if not agent:
        click.echo()


def recent_tasks(
    project_name: str | None = None,
    show_all: bool = False,
    limit: int | None = None,
    no_limit: bool = False,
    agent: bool = False,
    as_json: bool = False,
    parent_id: int | None = None,
):
    """Show most recently updated tasks."""

    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    where = "WHERE 1=1"
    params: list = []

    if parent_id is not None:
        # E-2161: --parent selects on where a task RENDERS, so a live child of a
        # removed parent is listed under the ancestor it is shown under, and
        # `--parent none` means "shown at the root" rather than "parent_id IS
        # NULL" — which after a removal are no longer the same set.
        if parent_id == PARENT_NONE:
            where += " AND t.effective_parent_id IS NULL"
        else:
            where += " AND t.effective_parent_id = ?"
            params.append(parent_id)

    if not show_all:
        project_id, proj_name = _resolve_project(project_name)
        where += " AND t.project_id = ?"
        params.append(project_id)
    elif project_name:
        project_id, proj_name = _resolve_project(project_name)
        where += " AND t.project_id = ?"
        params.append(project_id)

    rows = db.query(
        f"SELECT t.id, t.phase, COALESCE(t.title, t.description) as title, "
        f"t.status, {ratings.select_sql('t')}, p.name as project_name "
        f"FROM task_tree t "
        f"JOIN projects p ON t.project_id = p.id "
        f"{where} "
        f"ORDER BY t.updated_at DESC",
        tuple(params),
    )

    if not rows:
        if as_json:
            # E-1668: a no-match render still names the store it asked. "No
            # matches" from the wrong database reads exactly like "no matches"
            # from the right one, which is the founding incident's own shape.
            click.echo(provenance.empty_rows_json())
        elif agent:
            click.echo("# no recent tasks")
        else:
            click.echo(
                click.style("•", fg="cyan") + " No recent tasks"
            )
        return

    # Capped before grouping: the ordering that ranks these rows is global, so
    # the cap has to bite on the ranked list, not on each project's slice of it.
    rows, hidden = rowcap.cap_rows(rows, cap)

    if as_json:
        import json
        out = [
            {
                "id": f"E-{row['id']}",
                "phase": row["phase"],
                "status": row["status"],
                "title": row["title"],
                "project": row["project_name"],
            }
            for row in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    # Group by project
    groups: dict[str, list] = {}
    for row in rows:
        groups.setdefault(row["project_name"], []).append(row)

    for proj, items in groups.items():
        if agent:
            click.echo(f"# {proj}")
            for item in items:
                click.echo(
                    f"E-{item['id']} {item['phase']} "
                    f"{item['status']} {item['title']}"
                )
        else:
            click.echo()
            click.echo(click.style(f"Recent ({proj}):", bold=True))
            _render_flat_table(items)
    rowcap.echo_footer(hidden, agent=agent)
    if not agent:
        click.echo()


def _render_landed_table(rows):
    """Render landed-task rows: ID, Landed, Lands, Title (E-1478)."""
    try:
        term_width = os.get_terminal_size().columns
    except OSError:
        term_width = 80

    id_w = max(2, max(len(task_id_display(r["id"])) for r in rows))
    landed_strs = [_format_timestamp(r["last_landed"]) for r in rows]
    la_w = max(6, max(len(s) for s in landed_strs))
    cnt_strs = [str(r["land_count"]) for r in rows]
    cn_w = max(5, max(len(s) for s in cnt_strs))
    gap = "  "
    fixed_width = id_w + la_w + cn_w + len(gap) * 3
    title_width = max(20, term_width - fixed_width)

    display_titles = []
    for r in rows:
        title = r["title"]
        if len(title) > title_width:
            title = title[:title_width - 1] + "…"
        display_titles.append(title)
    max_title_len = max(len(t) for t in display_titles) if display_titles else 5

    header = (f"{'ID':<{id_w}}{gap}{'Landed':<{la_w}}{gap}"
              f"{'Lands':<{cn_w}}{gap}Title")
    sep = f"{'─'*id_w}{gap}{'─'*la_w}{gap}{'─'*cn_w}{gap}{'─'*max_title_len}"
    click.echo(header)
    click.echo(sep)
    for r, landed, cnt, title in zip(rows, landed_strs, cnt_strs, display_titles):
        click.echo(
            f"{task_id_display(r['id']):<{id_w}}{gap}"
            f"{landed:<{la_w}}{gap}{cnt:<{cn_w}}{gap}{title}"
        )


def landed_list(
    project_name: str | None = None,
    show_all: bool = False,
    limit: int | None = None,
    no_limit: bool = False,
    agent: bool = False,
    as_json: bool = False,
):
    """List tasks that have landed at least once, most-recent landing first (E-1478)."""

    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    where = "WHERE 1=1"
    params: list = []

    if not show_all:
        project_id, proj_name = _resolve_project(project_name)
        where += " AND t.project_id = ?"
        params.append(project_id)
    elif project_name:
        project_id, proj_name = _resolve_project(project_name)
        where += " AND t.project_id = ?"
        params.append(project_id)

    rows = db.query(
        f"SELECT t.id, t.phase, COALESCE(t.title, t.description) AS title, "
        f"t.status, {ratings.select_sql('t')}, p.name AS project_name, "
        f"MAX(l.landed_at) AS last_landed, COUNT(l.id) AS land_count "
        f"FROM task_landings l "
        f"JOIN live_tasks t ON t.id = l.task_id "
        f"JOIN projects p ON t.project_id = p.id "
        f"{where} "
        f"GROUP BY t.id "
        f"ORDER BY last_landed DESC",
        tuple(params),
    )

    if not rows:
        if as_json:
            # E-1668: a no-match render still names the store it asked. "No
            # matches" from the wrong database reads exactly like "no matches"
            # from the right one, which is the founding incident's own shape.
            click.echo(provenance.empty_rows_json())
        elif agent:
            click.echo("# no landed tasks")
        else:
            click.echo(click.style("•", fg="cyan") + " No landed tasks")
        return

    rows, hidden = rowcap.cap_rows(rows, cap)

    if as_json:
        import json
        out = [
            {
                "id": f"E-{r['id']}",
                "phase": r["phase"],
                "status": r["status"],
                "title": r["title"],
                "project": r["project_name"],
                "last_landed": r["last_landed"],
                "count": r["land_count"],
            }
            for r in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    # Group by project
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["project_name"], []).append(r)

    for proj, items in groups.items():
        if agent:
            click.echo(f"# {proj}")
            for r in items:
                suffix = f" x{r['land_count']}" if r["land_count"] > 1 else ""
                click.echo(
                    f"E-{r['id']} {_format_timestamp(r['last_landed'])}{suffix} "
                    f"{r['status']} {r['title']}"
                )
        else:
            click.echo()
            click.echo(click.style(f"Landed ({proj}):", bold=True))
            _render_landed_table(items)
    rowcap.echo_footer(hidden, agent=agent)
    if not agent:
        click.echo()


def landed_item(item_id: int, agent: bool = False, as_json: bool = False):
    """Show the full landing history for a single task, newest first (E-1478)."""

    row = db.query(
        "SELECT t.id, COALESCE(t.title, t.description) AS title, "
        "p.name AS project_name "
        "FROM live_tasks t JOIN projects p ON t.project_id = p.id "
        "WHERE t.id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY)
    item = row[0]
    landings = _task_landings(item_id)

    if as_json:
        import json
        out = {
            "id": f"E-{item['id']}",
            "title": item["title"],
            "project": item["project_name"],
            "landings": [
                {
                    "landed_at": land["landed_at"],
                    "merge_commit_sha": land["merge_commit_sha"],
                }
                for land in landings
            ],
        }
        click.echo(json.dumps(provenance.attach(out), indent=2))
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    if agent:
        click.echo(f"# E-{item['id']} {item['title']}")
        if not landings:
            click.echo("# never landed")
            return
        for land in landings:
            sha = (land["merge_commit_sha"] or "")[:7]
            click.echo(f"{land['landed_at']} {sha}")
        return

    # Human-readable
    click.echo()
    click.echo(click.style(
        f"Landings for {task_id_display(item['id'])} ({item['title']}):",
        bold=True))
    if not landings:
        click.echo(click.style("•", fg="cyan") + " Never landed")
        click.echo()
        return
    for land in landings:
        sha = (land["merge_commit_sha"] or "")[:7]
        ts = _format_timestamp(land["landed_at"])
        click.echo(f"  {ts}  {sha}")
    click.echo()


# --- task unlanded (E-2095) ------------------------------------------------
#
# The join nothing did. `task landed` answers "what reached the base branch?"
# from the task_landings table alone, so a task the table never heard of is
# indistinguishable from one that never existed. This asks the repository.
#
# Its neighbour `task unsettled` looks almost identical and asks a different
# question, which is why each command's help opens by naming the difference:
# `unsettled` asks whether a WORKTREE is modified or unlanded; `unlanded` asks
# whether a TASK claims to be done while its work has not reached the base
# branch. A task can be unlanded with no worktree at all, and a worktree can be
# unsettled on a task nobody has finished.
#
# TWO SECTIONS, because they need different actions and collapsing them would
# report a hundred-odd outstanding items when a handful are actionable.


def _unlanded_rows(project_id: int) -> tuple[list[dict], str]:
    """Every finished task in the project, with its landedness verdict.

    Returns (rows, base) where `base` is the resolved default branch the
    comparison ran against — named once per report rather than once per row,
    which is what keeps the claim falsifiable without paying for the name on
    every line.
    """
    tasks = db.query(
        f"SELECT t.id, COALESCE(t.title, t.description) AS title, t.status, "
        f"(SELECT COUNT(*) FROM task_landings l WHERE l.task_id = t.id) AS lands "
        f"FROM live_tasks t "
        f"WHERE t.project_id = ? "
        f"  AND t.status IN ({statuses.sql_list('reported-terminal')}) "
        f"ORDER BY t.id DESC",
        (project_id,),
    )
    if not tasks:
        return [], ""

    probes = _landedness_for([t["id"] for t in tasks],
                             _project_repo_root(project_id))
    rows = []
    base = ""
    for t in tasks:
        probe = probes.get(t["id"])
        if probe is None:
            continue
        base = base or probe.get("base") or ""
        rows.append({
            "id": t["id"],
            "title": t["title"],
            "status": t["status"],
            "lands": t["lands"],
            "probe": probe,
        })
    return rows, base


def _unlanded_split(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Partition the rows into (outstanding, unrecorded).

    OUTSTANDING is the list that should be driven to zero: a branch still holds
    source the base branch lacks, or the probe could not run and nobody knows.
    Both are actionable — land it, reset the branch in place, or find out why the
    probe failed — and an undetermined row belongs here rather than among the
    unrecorded ones precisely because it must never read as "nothing to land".

    UNRECORDED is the standing historical count: work that finished before
    landings were recorded, or whose branch is gone. There is nothing to land;
    what is missing is the record.
    """
    outstanding, unrecorded = [], []
    for r in rows:
        probe = r["probe"]
        if probe.get("undetermined") or (probe.get("unlanded_count") or 0) > 0:
            outstanding.append(r)
        elif not r["lands"]:
            unrecorded.append(r)
    # Undetermined first — a verdict nobody has is worse than one everybody can
    # see — then by how much is outstanding, then by id for a stable order.
    outstanding.sort(key=lambda r: (
        not r["probe"].get("undetermined"),
        -(r["probe"].get("unlanded_count") or 0),
        -r["id"],
    ))
    unrecorded.sort(key=lambda r: -r["id"])
    return outstanding, unrecorded


def _unlanded_reason(probe: dict) -> str:
    """The one-line verdict for a row, in the same vocabulary as the show line."""
    if probe.get("base_error"):
        if probe.get("interrupted"):
            return "undetermined (base resolution interrupted)"
        return "undetermined (base branch unresolved)"
    if probe.get("probe_error"):
        command = str(probe["probe_error"]).split(":", 1)[0].strip() or "the probe"
        verb = "interrupted" if probe.get("interrupted") else "failed"
        return f"undetermined ({command} {verb})"
    count = probe.get("unlanded_count") or 0
    if count:
        return f"unlanded ({count} {'commit' if count == 1 else 'commits'})"
    if not probe.get("branch_exists"):
        return "no branch"
    return "no landing recorded"


def unlanded_list(
    project_name: str | None = None,
    show_all: bool = False,
    limit: int | None = None,
    no_limit: bool = False,
    agent: bool = False,
    as_json: bool = False,
):
    """Survey finished tasks whose work has not reached the base branch (E-2095)."""

    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    reports = []
    for project_id, proj_name in _unlanded_targets(project_name, show_all):
        rows, base = _unlanded_rows(project_id)
        outstanding, unrecorded = _unlanded_split(rows)
        reports.append((proj_name, base, outstanding, unrecorded))

    if as_json:
        import json
        click.echo(json.dumps(provenance.attach([
            {
                "project": name,
                # Named once per report, never per row: `task unsettled` set the
                # precedent, and it is what keeps "not on <base>" falsifiable
                # without paying for the branch name on every line.
                "base": base,
                "outstanding": [_unlanded_json(r) for r in outstanding],
                "unrecorded": [_unlanded_json(r) for r in unrecorded],
            }
            for name, base, outstanding, unrecorded in reports
        ]), indent=2))
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    if agent:
        for name, base, outstanding, unrecorded in reports:
            click.echo(f"# {name} base={base or 'unresolved'}")
            click.echo(f"# outstanding={len(outstanding)} "
                       f"unrecorded={len(unrecorded)}")
            for r in outstanding:
                click.echo(f"{task_id_display(r['id'])} outstanding "
                           f"{_unlanded_reason(r['probe'])} {r['status']} "
                           f"{r['title']}")
            shown, hidden = rowcap.cap_rows(unrecorded, cap)
            for r in shown:
                click.echo(f"{task_id_display(r['id'])} unrecorded "
                           f"{_unlanded_reason(r['probe'])} {r['status']} "
                           f"{r['title']}")
            rowcap.echo_footer(hidden, agent=True)
        return

    for name, base, outstanding, unrecorded in reports:
        click.echo()
        if not outstanding and not unrecorded:
            click.echo(click.style("•", fg="green") +
                       f" Every finished task in {name} has landed on "
                       f"{base or 'the base branch'}.")
            click.echo()
            continue

        # Ranked and labelled. Collapsing the two into one count would report a
        # hundred-odd outstanding items when a handful are actionable.
        if outstanding:
            click.echo(click.style(
                f"Unlanded work ({name}) — {len(outstanding)} finished "
                f"{'task' if len(outstanding) == 1 else 'tasks'} whose commits "
                f"are not on {base or 'the base branch'}:", bold=True))
            _render_unlanded_rows(outstanding)
            click.echo()
            click.echo(click.style("  ", fg="cyan") +
                       "Fix: land it (endless worktree land <id>), or reset the "
                       "branch in place.")
            click.echo()

        if unrecorded:
            shown, hidden = rowcap.cap_rows(unrecorded, cap)
            click.echo(click.style(
                f"No landing record ({name}) — {len(unrecorded)} finished "
                f"{'task' if len(unrecorded) == 1 else 'tasks'} with nothing to "
                f"land and no landing on file:", bold=True))
            _render_unlanded_rows(shown)
            rowcap.echo_footer(hidden)
            click.echo()
            click.echo(click.style("  ", fg="cyan") +
                       "Not actionable by landing. Record a known one with "
                       "endless worktree land <id> --record-only --sha <sha>.")
            click.echo()


def _unlanded_targets(project_name: str | None,
                      show_all: bool) -> list[tuple[int, str]]:
    """The (project id, name) pairs this run reports on.

    `--all` means every registered project, matching what it means on `task
    landed` — the pair share an option set precisely so a flag cannot mean two
    things. The survey stays per PROJECT underneath because the probe is per
    repository: each project resolves its own root and its own base branch.
    """
    if not show_all:
        return [_resolve_project(project_name)]
    rows = db.query("SELECT id, name FROM live_projects ORDER BY name")
    return [(r["id"], r["name"]) for r in rows]


def _unlanded_json(r: dict) -> dict:
    """One row's machine shape: the task's facts plus the probe's, unflattened."""
    return {
        "id": task_id_display(r["id"]),
        "title": r["title"],
        "status": r["status"],
        "landings": r["lands"],
        "reason": _unlanded_reason(r["probe"]),
        **r["probe"],
    }


def _render_unlanded_rows(rows: list[dict]) -> None:
    """id / reason / title, one line each, padded before styling."""
    id_w = max(len(task_id_display(r["id"])) for r in rows)
    reasons = [_unlanded_reason(r["probe"]) for r in rows]
    reason_w = max(len(x) for x in reasons)
    for r, reason in zip(rows, reasons):
        title = r["title"]
        if len(title) > 44:
            title = title[:43] + "…"
        color = "red" if r["probe"].get("undetermined") else (
            "cyan" if (r["probe"].get("unlanded_count") or 0) else "yellow")
        click.echo(
            f"  {task_id_display(r['id']):<{id_w}}  "
            f"{click.style(f'{reason:<{reason_w}}', fg=color)}  {title}"
        )


# --- task unsettled (E-1865) -----------------------------------------------
#
# The inverse of `task landed`: `task landed` answers "what has reached main?",
# `task unsettled` answers "what hasn't, and why?".
#
# ED-1540 vocabulary: a worktree is SETTLED when its working tree is clean AND
# its branch is fully in main. It is UNSETTLED when it is MODIFIED (uncommitted
# changes) or UNLANDED (commits not in main). `session status` collapses both
# into one ◆; these commands expand it, because the two need opposite fixes —
# commit-or-discard vs land.
#
# The verdict is NOT computed here. It comes from the same Go probe that drives
# the ◆ (monitor.WorktreeUnsettledAt via `session-query worktree-unsettled`), so
# the marker and its explanation cannot drift apart. Python resolves tasks to
# worktree paths and renders; Go decides.
#
# "Unlanded" means the branch holds a commit whose CONTENT the base branch
# lacks, not one whose SHA it lacks (E-2087). `worktree land` rebases, so those
# are different questions, and only the first one is the one being asked.


def _unsettled_probe(paths: list[Path],
                     merged_elsewhere: frozenset[Path] = frozenset()) -> list[dict]:
    """Return the Go unsettled breakdown for each path, in the same order.

    `merged_elsewhere` names the paths whose task a party outside Endless
    merged (E-2787): the probe reads no database, so it is told, and does not
    count those branches' commits as unlanded.

    One subprocess for the whole batch: the list view inspects every active
    worktree, and a per-worktree invocation would make it visibly slow.

    Path-based (never --task-id) for E-1766's reason: inside a self-dev worktree
    a DB lookup routes to the per-worktree sandbox, which has no task row.

    The DB context is threaded through for the probe's own bookkeeping (faults),
    not for the verdict: since E-2087 the probe reads no database at all, so
    `--db main` from inside a worktree and a bare run agree by construction.
    """
    if not paths:
        return []
    binary = shutil.which("endless-go")
    if not binary:
        # REPORT: installing Endless's own Go binary, or repairing PATH, happens
        # on the user's machine. There is no second way to ask this question, so
        # there is nothing for an agent to retry.
        raise agent_help.report(
            "endless-go not found on PATH",
            "installing endless-go or fixing PATH on this machine",
        )
    from endless import config
    result = subprocess.run(
        [binary, *config.go_db_context_args(),
         "session-query", "worktree-unsettled",
         *(arg for p in paths if p in merged_elsewhere
           for arg in ("--merged-elsewhere", str(p))),
         *(str(p) for p in paths)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        # endless-go classified this at the site that raised it — every
        # session-query failure goes through internal/refusal — and its verdict
        # lines are already at both ends of its stderr. Relaying it verbatim is
        # the whole job; a Python wrapper around it would add a second,
        # contradicting directive and re-word the one diagnosis there is.
        if result.stderr.strip():
            raise agent_help.relay(result.stderr, exit_code=result.returncode)
        # An exit code and nothing else: nobody classified anything, so there is
        # nothing to relay and no retry to name.
        raise agent_help.fault(
            f"the worktree-unsettled probe exited {result.returncode} and "
            f"said nothing."
        )
    import json
    try:
        return provenance.rows_of(json.loads(result.stdout))
    except ValueError as exc:
        # The probe answered and Python could not read it, which means the two
        # halves of Endless disagree about the format. That is Endless broken
        # against itself, not a call anyone mistyped.
        raise agent_help.fault(f"unreadable probe output: {exc}") from exc


def _worktree_path_for_task(root: Path, item_id: int) -> Path | None:
    """Return the task's canonical worktree dir if it exists on disk, else None.

    E-971/ED-1515 convention: `<root>/.endless/worktrees/e-<id>`, bare form only.
    """
    path = root / ".endless" / "worktrees" / f"e-{item_id}"
    return path if path.is_dir() else None


def _unsettled_rows(project_id: int, root: Path) -> list[dict]:
    """Probe every task worktree in the project; return rows joined with task data.

    Enumerates worktrees from DISK rather than from the tasks table so a worktree
    whose task row is missing or stale still gets reported — the point of the
    command is to explain state the user can see, not state the DB believes.
    """
    from endless.worktree_cmd import _enriched_list, _task_id_from_worktree_path

    candidates: list[tuple[int, Path]] = []
    for wt in _enriched_list(root):
        if wt["state"] != "active":
            continue
        display = _task_id_from_worktree_path(Path(wt["path"]))
        if display is None:
            continue
        candidates.append((int(display.removeprefix("E-")), Path(wt["path"])))

    if not candidates:
        return []

    ids = [i for i, _ in candidates]
    # db.query yields sqlite3.Row, which has no .get() — materialize plain dicts
    # so a task id with no row falls back cleanly below.
    titles = {
        r["id"]: {"title": r["title"], "status": r["status"], "phase": r["phase"]}
        for r in db.query(
            "SELECT t.id, COALESCE(t.title, t.description) AS title, t.status, t.phase "
            "FROM live_tasks t WHERE t.project_id = ? AND t.id IN "
            f"({','.join('?' * len(ids))})",
            (project_id, *ids),
        )
    }

    from endless import statuses
    merged = statuses.get("merged-elsewhere")
    probes = _unsettled_probe(
        [p for _, p in candidates],
        frozenset(p for i, p in candidates
                  if (titles.get(i) or {}).get("status") in merged))

    rows = []
    for (item_id, path), probe in zip(candidates, probes):
        meta = titles.get(item_id) or {}
        rows.append({
            "id": item_id,
            "title": meta.get("title") or "(no task row)",
            "status": meta.get("status") or "?",
            "phase": meta.get("phase") or "?",
            "path": str(path),
            "probe": probe,
        })
    return rows


def unsettled_list(
    project_name: str | None = None,
    limit: int | None = None,
    no_limit: bool = False,
    include_settled: bool = False,
    agent: bool = False,
    as_json: bool = False,
):
    """Survey every task worktree in the project, with the reason for each (E-1865).

    Reached via `task unsettled --all`; the CLI requires an explicit target
    because this walks every worktree on disk and probes each with git.

    `include_settled` additionally lists the settled worktrees, so the command
    can answer "is anything outstanding?" with a complete picture, not silence.
    """

    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    project_id, proj_name = _resolve_project(project_name)
    from endless.worktree_cmd import _project_root
    root = _project_root()

    rows = _unsettled_rows(project_id, root)
    if not include_settled:
        rows = [r for r in rows if r["probe"]["unsettled"]]
    # Modified-and-unlanded first, then modified, then unlanded: the rows needing
    # the most work sort to the top, and ties fall back to task id.
    rows.sort(key=lambda r: (
        -(r["probe"]["modified"] + r["probe"]["unlanded"]), r["id"]))
    shown, hidden = rowcap.cap_rows(rows, cap)

    if as_json:
        import json
        click.echo(json.dumps(provenance.attach([
            {
                "id": task_id_display(r["id"]),
                "title": r["title"],
                "status": r["status"],
                "project": proj_name,
                "worktree": r["path"],
                **r["probe"],
            }
            for r in shown
        ]), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    if not shown:
        if agent:
            click.echo("# no unsettled worktrees")
        else:
            click.echo(click.style("•", fg="cyan") +
                       " No unsettled worktrees — everything is committed and landed")
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    if agent:
        click.echo(f"# {proj_name}")
        for r in shown:
            click.echo(f"{task_id_display(r['id'])} {r['probe']['reason']} "
                       f"{r['status']} {r['title']}")
        rowcap.echo_footer(hidden, agent=True)
        return

    click.echo()
    click.echo(click.style(f"Unsettled ({proj_name}):", bold=True))
    id_w = max(len(task_id_display(r["id"])) for r in shown)
    reason_w = max(len(r["probe"]["reason"]) for r in shown)
    for r in shown:
        title = r["title"]
        if len(title) > 44:
            title = title[:43] + "…"
        # Pad BEFORE styling: click.style wraps the text in ANSI escapes, which
        # would otherwise be counted by the width spec and eat the padding.
        reason = f"{r['probe']['reason']:<{reason_w}}"
        click.echo(
            f"  {task_id_display(r['id']):<{id_w}}  "
            f"{click.style(reason, fg=_unsettled_color(r['probe']))}  "
            f"{title}"
        )
    rowcap.echo_footer(hidden)
    click.echo()
    click.echo(click.style("  ", fg="cyan") +
               f"Detail for one: endless task unsettled <id>")
    click.echo()


def _unsettled_color(probe: dict) -> str:
    """Colour a reason by which fix it demands: red to investigate, yellow to
    commit, cyan to land."""
    if probe.get("undetermined"):
        return "red"
    if not probe["unsettled"]:
        return "green"
    return "yellow" if probe["modified"] else "cyan"


_PROBE_ERROR_LABELS = (
    ("lookup_error", "worktree lookup"),
    ("base_error", "default-branch resolution"),
    ("status_error", "git status"),
    ("unlanded_error", "the unlanded-commit comparison"),
)


def _probe_errors(probe: dict) -> list[tuple[str, str]]:
    """Return [(label, message)] for each probe that failed."""
    return [(label, probe[key]) for key, label in _PROBE_ERROR_LABELS if probe.get(key)]


def _echo_probe_errors(probe: dict) -> None:
    """Surface failed probes and what the verdict does about them.

    E-1940 flipped the polarity this used to apologise for. A probe that cannot
    run no longer reads as settled; it makes the verdict UNDETERMINED, marks the
    task's own ◆, and records a clearable fault. What is said here is therefore
    what to do about it, not a warning that the answer above may be a lie.
    """
    for label, msg in _probe_errors(probe):
        click.echo()
        click.echo(click.style(
            f"  {label} failed ({msg}). The verdict is undetermined, not "
            f"settled — the ◆ marks this task until the probe can run. "
            f"Recorded as an error: endless errors list", fg="red"))


def unsettled_item(item_id: int, agent: bool = False, as_json: bool = False):
    """Explain exactly why one task's worktree is unsettled (E-1865)."""

    row = db.query(
        "SELECT t.id, COALESCE(t.title, t.description) AS title, t.status, "
        "p.name AS project_name "
        "FROM live_tasks t JOIN projects p ON t.project_id = p.id WHERE t.id = ?",
        (item_id,),
    )
    # E-2405: a task's worktree is in its own project's repository, wherever
    # this is run from. Only a bare id with no task row falls back to cwd's.
    if row:
        _, _, root = _task_project(item_id, "inspect")
    else:
        from endless.worktree_cmd import _project_root
        root = _project_root()
    path = _worktree_path_for_task(root, item_id)

    if row:
        item = {"id": row[0]["id"], "title": row[0]["title"],
                "status": row[0]["status"], "project_name": row[0]["project_name"]}
    elif path is not None:
        # A worktree on disk with no task row is exactly the confusing state this
        # command exists to explain, so describe the worktree rather than
        # refusing. Only a missing task AND no worktree is a genuine bad id.
        item = {"id": item_id, "title": "(no task row)",
                "status": "?", "project_name": "?"}
    else:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY)
    from endless import statuses
    merged = (frozenset([path]) if path and item["status"] in
              statuses.get("merged-elsewhere") else frozenset())
    probe = _unsettled_probe([path], merged)[0] if path else {
        "has_worktree": False, "unsettled": False, "modified": False,
        "unlanded": False, "reason": "no worktree", "branch": "",
        "modified_files": [], "auto_managed_files": [],
        "unlanded_count": 0, "unlanded_log": [],
        "undetermined": False, "undetermined_reason": "",
        # Vacuously known (E-2128): there is no worktree, so there is nothing to
        # land and no probe to have skipped. Matching the Go literal for the same
        # case matters — this is the one probe dict Python builds itself, and a
        # missing key here would render "not yet computed" on a task that has
        # nothing to compute.
        "unlanded_known": True,
        "base": "",
    }

    if as_json:
        import json
        click.echo(json.dumps(provenance.attach({
            "id": task_id_display(item["id"]),
            "title": item["title"],
            "status": item["status"],
            "project": item["project_name"],
            **probe,
        }), indent=2))
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    if agent:
        click.echo(f"# {task_id_display(item['id'])} {item['title']}")
        click.echo(f"# {probe['reason']}")
        for f in probe["modified_files"]:
            click.echo(f"modified {f}")
        for f in probe["auto_managed_files"]:
            click.echo(f"auto-managed {f}")
        for c in probe["unlanded_log"]:
            click.echo(f"unlanded {c}")
        return

    click.echo()
    click.echo(click.style(
        f"{task_id_display(item['id'])} ({item['title']})", bold=True))
    if probe["branch"]:
        click.echo(f"  Branch:    {probe['branch']}")
    if path:
        click.echo(f"  Worktree:  {path}")
    click.echo(f"  Verdict:   " +
               click.style(probe["reason"], fg=_unsettled_color(probe)))

    if not probe["unsettled"]:
        # Every probe ran and every one came back clean: a failure would have
        # made this unsettled-because-undetermined and taken the branch below.
        click.echo()
        if not probe["has_worktree"]:
            click.echo(click.style("•", fg="cyan") +
                       " No worktree for this task — nothing to land.")
        elif not probe.get("unlanded_known", True):
            # E-2128: the working tree is clean and nothing has computed whether
            # this branch's commits reached the base. Saying "settled" here would
            # be the false all-clear ED-1589 was written about. This command
            # computes on a miss, so reaching it means the computation itself could
            # not be stored OR this output came from a cache-only caller.
            click.echo(click.style("•", fg="yellow") +
                       " Working tree is clean; whether its commits reached the "
                       "base branch is not yet computed.")
        else:
            base = probe.get("base") or "the base branch"
            click.echo(click.style("•", fg="green") +
                       f" Settled: working tree clean and every commit is on "
                       f"{base}.")
        click.echo()
        return

    if probe.get("undetermined"):
        # Not a return: `git status` may have succeeded and found modified files
        # before `rev-list` failed, and both halves are worth showing. The
        # per-probe remedy is printed by _echo_probe_errors at the end.
        click.echo()
        click.echo(click.style(
            f"  Undetermined — {probe['undetermined_reason']}. "
            f"Endless cannot say whether this worktree holds unlanded work, so "
            f"it is marked rather than reported clean.", bold=True))

    if probe["modified_files"]:
        click.echo()
        click.echo(click.style(
            f"  Modified — {len(probe['modified_files'])} uncommitted/untracked "
            f"file(s). Fix: commit or discard.", bold=True))
        for f in probe["modified_files"]:
            click.echo(f"    {f}")

    if probe["auto_managed_files"]:
        click.echo()
        click.echo(click.style(
            f"  Auto-managed — {len(probe['auto_managed_files'])} endless-owned "
            f"file(s). `worktree land` commits these for you.", bold=True))
        for f in probe["auto_managed_files"]:
            click.echo(f"    {f}")

    if probe["unlanded"]:
        click.echo()
        base = probe.get("base") or "the base branch"
        click.echo(click.style(
            f"  Unlanded — {probe['unlanded_count']} commit(s) not on {base}. "
            f"Fix: endless worktree land {task_id_display(item['id'])}", bold=True))
        for c in probe["unlanded_log"]:
            click.echo(f"    {c}")
        if len(probe["unlanded_log"]) < probe["unlanded_count"]:
            click.echo(f"    … {probe['unlanded_count'] - len(probe['unlanded_log'])} more")

    _echo_probe_errors(probe)
    click.echo()


# E-1544: research-gate helpers. ED-1504 requires `--type research` to be
# justified unless `--parent` is a type=epic, status=underway task.

_RESEARCH_GATE_MSG = (
    "--type research requires --justification explaining why the "
    "research can't be inline in a do-task."
)

# The remedy every research-gate refusal names. E-2159 made re-justifying
# possible by replacing a `## Justification` notes section; E-1562 made the
# justification its own content, so writing it again is an ordinary write.
_RESEARCH_GATE_REMEDY = (
    "Add --justification (it replaces any justification the task already "
    "carries), or file the work as a do-task, or parent it under an underway "
    "epic, and retry"
)

# E-1562, decision 2: the word exists because of the research gate. A todo
# carrying one would mean something narrower with nothing to say which, so it is
# refused on every type whose deliverable is not an outcome (E-2323: asked of
# the type's declared deliverable, not of its name). Brainstorm is ungated but
# may still say why.
def _require_justifiable_type(task_type: str | None) -> None:
    """Refuse, NO-REPORT, `--justification` on a task whose type (or the type
    it is becoming) does not deliver an outcome. Clearing one is not refused:
    that is how a task retyped away from research sheds it."""
    if not task_types.has("deliverable", "outcome", task_type):
        allowed = task_types.with_("deliverable", "outcome")
        raise agent_help.no_report(
            f"--justification applies only to {' and '.join(allowed)} tasks "
            f"(this one is {task_type or 'untyped'}): it says why the work "
            f"cannot be inline in a do-task.",
            f"Pass {' or '.join('--type ' + t for t in allowed)} with it, or "
            "drop --justification, and retry",
        )


# E-2664: the do types a plan task may become — tasktype.PlanTarget in Go,
# which the executor enforces; asked here so the refusals can say so first.
def _plan_target_types() -> tuple[str, ...]:
    return task_types.with_("plan_target", "true")


def _is_plan_task(task_type: str | None) -> bool:
    """Whether the type is planned rather than worked: approval converts it to
    the type it becomes (E-2664)."""
    return task_types.is_("converts_on_approval", task_type)


def _require_plan_task_fields(task_type: str | None, brief: str | None,
                              becomes: str | None, nothing: str) -> None:
    """Refuse, NO-REPORT, a plan task filed without a brief, and `--becomes`
    on any other type (E-2664).

    A plan task is filed so that a session of its own can plan it, and the
    brief is all that session starts from. `--becomes` proposes the do type a
    plan task turns into, so it means nothing on a task of another type.
    """
    if becomes and not _is_plan_task(task_type):
        raise agent_help.no_report(
            f"--becomes applies only to a plan task: it proposes the type the "
            f"task becomes once its plan is approved. {nothing}",
            "Drop --becomes, or pass --type plan, and retry",
        )
    if becomes and not task_types.is_("plan_target", becomes):
        targets = _plan_target_types()
        raise agent_help.no_report(
            f"A plan task can become only {' or '.join(targets)}, "
            f"not {becomes}. {nothing}",
            f"Pass --becomes {' or --becomes '.join(targets)} and retry",
        )
    if _is_plan_task(task_type) and not (brief or "").strip():
        raise agent_help.no_report(
            f"A plan task is filed with a brief: what is asked for, the context "
            f"a session needs to start, and success criteria if they were "
            f"already stated. {nothing}",
            "Pass --brief \"<the brief>\" (or --brief-file <path>) and retry; "
            "see endless guide tasks/planning",
        )


# E-2711: the shortest plan prose a todo or bugfix may carry. Every placeholder
# plan seen in practice ("verification prompt body", "Run 'endless guide' and
# then wait") was at most 65 characters, and every real one-step plan at least
# 277, so 128 refuses the first and none of the second.
MIN_PLAN_CHARS = 128


def require_do_task_plan(task_type: str | None, plan: str | None,
                         nothing: str, *, on_update: bool = False) -> None:
    """Refuse, NO-REPORT, a todo or bugfix without a usable plan (E-2711).

    Only a plan task gets a session that plans it with the user, so a todo or
    bugfix with no plan has no route to one. `plan` is the plan prose the task
    would carry; under `MIN_PLAN_CHARS` after stripping counts as none.
    `on_update` words the remedy for `task update`, where the task exists and
    can be retyped to plan instead.
    """
    if not task_types.is_("plan_target", task_type):
        return
    length = len((plan or "").strip())
    if length >= MIN_PLAN_CHARS:
        return
    if length == 0:
        what = (f"A {task_type} task {'needs' if on_update else 'is filed with'} "
                f"a plan: only a plan task gets a session that plans it.")
    else:
        what = (f"A {task_type} task's plan must be at least {MIN_PLAN_CHARS} "
                f"characters; this one is {length}.")
    remedy = (
        ("Retype it to plan instead (--type plan --brief \"<the brief>\"), or "
         f"give it a plan of at least {MIN_PLAN_CHARS} characters "
         "(--plan-file <path>) in the same call, and retry")
        if on_update else
        ("File it as a plan task: --type plan --brief \"<the brief>\" "
         "--spawn|--no-spawn. If you already hold the plan, pass "
         f"--plan-file <path> (at least {MIN_PLAN_CHARS} characters) with "
         "--complexity and --risk instead; see endless guide tasks"))
    raise agent_help.no_report(f"{what} {nothing}", remedy, human_remedy=remedy)


def _research_gate_check(parent_id: int | None, justification: str | None) -> None:
    """Refuse, NO-REPORT, when the research gate fails.

    Pass when (a) `justification` is non-empty, or (b) parent is a
    type=epic, status=underway task. Sticky-override statuses
    (revisit/blocked/declined/obsolete) do NOT exempt.

    NO-REPORT on every branch: each one names something the caller can do in
    the next call — write the justification, re-file the work as a do-task, or
    parent it under the epic it belongs to. Nothing here is the user's to
    decide, which is only true because the remedy works (see
    `_RESEARCH_GATE_REMEDY`).
    """
    if justification:
        return
    if parent_id is None:
        raise agent_help.no_report(_RESEARCH_GATE_MSG, _RESEARCH_GATE_REMEDY)
    row = db.query(
        "SELECT t.status, COALESCE(tt.slug, '') AS type_slug "
        "FROM live_tasks t LEFT JOIN task_types tt ON tt.id = t.type_id "
        "WHERE t.id = ?",
        (parent_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"Parent task E-{parent_id} not found",
            "Re-check the --parent id and retry",
        )
    if (not task_types.has("deliverable", "descendants", row[0]["type_slug"])
            or row[0]["status"] != "underway"):
        raise agent_help.no_report(_RESEARCH_GATE_MSG, _RESEARCH_GATE_REMEDY)


def move_sections(
    from_name: str,
    to_name: str,
    heading: str | None = None,
    project_name: str | None = None,
    dry_run: bool = False,
) -> None:
    """Move every `## <heading>` section out of one content into another (E-1562).

    Before a content kind exists its text gets written into another under a
    heading — every research justification lived in notes under
    `## Justification` until E-1562. This moves what is already there, for each
    task in the project, as one ordinary `task.fields_updated` per task: the
    target content, and the source with the section removed ("" when the
    section was all it held, which deletes the row).

    Go plans it (`session-query section-moves`), including the timestamp: just
    after the source's last ledger write, so the history reads as when the text
    was written and a rebuild replays the move after every write it depends on.
    This emits the plan through the one write pipeline. Repeatable: a second run
    finds nothing left to move. A task already holding target content is listed
    and left alone.
    """
    import json

    from endless.event_bridge import _child_refusal, _resolve_endless_go, emit_event

    _, proj_name = _resolve_project(project_name)
    args = ["section-moves", "--project", proj_name, "--from", from_name, "--to", to_name]
    if heading:
        args += ["--heading", heading]
    config.require_db_context()
    result = subprocess.run(
        [_resolve_endless_go(), *config.go_db_context_args(), "session-query", *args],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        # endless-go classified this where it was raised; relaying is the job,
        # as for every session-query read (see question_cmd._go).
        raise _child_refusal(result.stderr, result.returncode, "session-query section-moves")
    plan = json.loads(result.stdout)
    moves, skips = plan.get("moves") or [], plan.get("skips") or []

    # Every event first, then every mirror, then ONE mirror commit: consecutive
    # ledger commits fold into one, and the mirrors would otherwise cost a
    # commit apiece on main.
    verb = "Would move" if dry_run else "Moved"
    if not dry_run:
        for move in moves:
            emit_event(
                kind="task.fields_updated",
                project=proj_name,
                entity_type="task",
                entity_id=str(move["task_id"]),
                payload={"fields": move["fields"]},
                actor_kind="system",
                ts=move["ts"] or None,
            )
    touched: list = []
    main_root = None
    for move in moves:
        task_id = int(move["task_id"])
        fields = move["fields"]
        if not dry_run:
            main_root = main_root or _main_root_for_task(task_id)
            for name, content in fields.items():
                change = _mirror_task_doc(task_id, name, content, commit=False)
                if change is not None:
                    touched.append(change)
        left = "nothing left" if not fields[from_name].strip() else "the rest kept"
        click.echo(
            click.style("•", fg="cyan")
            + f" {verb} {task_id_display(task_id)}: {from_name} → {to_name} ({from_name}: {left})"
        )
    for skip in skips:
        click.echo(
            click.style("⚠", fg="yellow")
            + f" Skipped {task_id_display(int(skip['task_id']))}: {skip['reason']}"
        )
    if touched and main_root is not None:
        doc_mirror.commit_changes_on_main(
            main_root,
            touched,
            f"Endless: move {from_name} sections to {to_name} for {len(moves)} tasks",
        )
    click.echo(f"{verb} {len(moves)}, skipped {len(skips)}.")


def _reject_maybe_with_parent(phase: str | None, parent_id: int | None) -> None:
    """Reject a task that is both maybe-phase and parented.

    maybe = uncommitted; parent-child = scope binding. A parent with
    maybe-phase children has phantom scope — it appears done while
    uncommitted commitments linger inside. Hard rejection, no override.

    Callers pass the *effective* phase and parent_id (the values that would
    result from the write), so the same check covers create, field-update,
    and move.
    """
    if phase == "maybe" and parent_id is not None:
        # NO-REPORT: both ways out are the caller's own next call — promote the
        # phase, or record the connection as a relation instead of a parent.
        raise agent_help.no_report(
            "A maybe-phase task cannot have a parent. "
            "maybe = uncommitted; parent-child = scope binding, and mixing the "
            "two creates phantom scope. Promote it (--phase now/next/later) to "
            "place it under a parent, or link it with a relates_to relation "
            "instead.",
            "Promote the phase (--phase now/next/later), or use a relates_to "
            "link instead of --parent, and retry",
        )


def add_item(
    title: str,
    description: str | None = None,
    plan: str | None = None,
    analysis: str | None = None,
    context: str | None = None,
    phase: str = "now",
    project_name: str | None = None,
    after: int | None = None,
    parent_id: int | None = None,
    task_type: str | None = None,
    status: str | None = None,
    complexity: str | None = None,
    risk: str | None = None,
    force: bool = False,
    justification: str | None = None,
    brief: str | None = None,
    becomes: str | None = None,
    no_release: bool = False,
    release: int | None = None,
    delivery: str | None = None,
):
    """Add a single task.

    `complexity` / `risk` are rating slugs (E-1813); None or `none` files the
    task unrated. A rating never moves status.

    `brief` and `becomes` are E-2664's: a plan task is filed with a brief, and
    may name the do type it is proposed to become.

    `no_release` (E-2687) records that the task changes nothing that ships, so
    it never auto-joins a release; `release` names the one it ships in. In a
    project with releases on, a todo or bugfix at now/urgent otherwise joins
    the open release (see endless.releases).
    """
    from endless.event_bridge import emit_event

    task_type = task_type or "todo"
    # E-2687: a release is named for what it ships ("Next release"), not for an
    # action, so its title is exempt from the lead-verb rule as an epic's is from
    # the category gate. Length and cited ids are still checked.
    validate_fields(title=title, description=description,
                    force=force or not task_types.is_("title_needs_lead_verb", task_type),
                    action=NOTHING_CREATED)
    _reject_maybe_with_parent(phase, parent_id)
    proj_id, proj_name = _resolve_project(project_name)
    # E-1993: a new task is `unplanned`; the executor promotes it to
    # `submitted` when it is filed with a plan. There is no triage step: with a
    # plan required to spawn, no description is a sufficient spec to judge.
    # E-1813 removed the tier-1 exemption that filed straight to `ready`: a
    # rating does not move status.
    status = status or "unplanned"

    # E-2203: an agent filing with a plan is filing straight to `submitted`, and
    # submitting is where the agent proposes both ratings — so it must rate in
    # the same call. Refused before anything is written: a refusal after the
    # row exists would invite a re-run that files a duplicate.
    if _agent_promotion_held(task_type, status, plan):
        _refuse_unrated_promotion(None, {
            axis: (None if v == ratings.NONE else v)
            for axis, v in (("complexity", ratings.normalize(complexity)),
                            ("risk", ratings.normalize(risk)))
        })

    # E-1577/E-1579: research/epic tasks cannot be created in
    # 'unverified'/'assumed'/'confirmed'.
    _require_status_allowed_for_type(status, task_type)

    # E-2664: a plan task is filed with only a brief, and needs one.
    _require_plan_task_fields(task_type, brief, becomes, NOTHING_CREATED)

    # E-1658: gate the title's lead-verb category against the type's accepts
    # (epic exempt). Runs after validate_title so the verb is registered/known.
    _require_verb_category_for_type(title, task_type)

    # E-1544: research-gate. Justification (when present) accepted-and-stored
    # even if parent is epic+underway (gate only governs *requiring* it).
    # E-1562: stored as its own content, never composed into notes.
    if task_types.is_("requires_justification", task_type):
        _research_gate_check(parent_id, justification)
    if justification:
        _require_justifiable_type(task_type)

    # E-2687: decided before the task exists, so a refusal (several open
    # releases, a --release that names none) leaves nothing to clean up and a
    # retry files no duplicate.
    from endless import releases
    release_join = releases.decide(proj_id, task_type, phase,
                                   release=release, no_release=no_release)

    plan_content: str | None = plan

    payload = {
        "title": title,
        "description": description or "",
        "phase": phase,
        "status": status,
        "type": task_type,
    }
    if plan_content is not None:
        payload["plan"] = plan_content
    if brief is not None:
        payload["brief"] = brief
    if becomes:
        payload["becomes"] = becomes
    if context is not None:
        payload["context"] = context
    if analysis is not None:
        payload["analysis"] = analysis
    if justification:
        payload["justification"] = justification
    for axis, value in (("complexity", complexity), ("risk", risk)):
        value = ratings.normalize(value)
        if value and value != ratings.NONE:
            payload[axis] = value
    if parent_id is not None:
        payload["parent_id"] = parent_id
    if after is not None:
        payload["after_id"] = after
    if no_release:
        payload["no_release"] = True
    # E-2787: the task's own delivery; absent inherits the project's default,
    # else the type's. Go refuses one the type does not allow.
    if delivery:
        payload["delivery"] = delivery

    result = emit_event(
        kind="task.created",
        project=proj_name,
        entity_type="task",
        entity_id="0",
        payload=payload,
    )
    item_id = int(result["id"].replace("E-", ""))
    click.echo(
        click.style("•", fg="cyan")
        + f" Added {task_id_display(item_id)}: {title}"
    )
    if plan_content is not None:
        _mirror_task_doc(item_id, "plan", plan_content)
    if brief is not None and brief.strip():
        _mirror_task_doc(item_id, "brief", brief)
    if context is not None and context.strip():
        _mirror_task_doc(item_id, "context", context)
    if analysis is not None and analysis.strip():
        _mirror_task_doc(item_id, "analysis", analysis)
    if justification:
        _mirror_task_doc(item_id, "justification", justification)

    releases.apply(item_id, release_join, proj_name)
    return item_id


# ── E-1889: file-time hints ─────────────────────────────────────────────────
#
# Three advisories printed after a `task add` succeeds. Every one is a HINT and
# never a refusal: sometimes a genuinely separate task IS the right call, and
# telling the two apart needs judgment the CLI does not have. Their job is to
# put the relevant fact in front of whoever is filing at the moment the choice
# is made — not to make the choice for them.
#
# They run after the row exists and are collectively best-effort, so a hint's
# own query can never cost the caller the add it just made.

# How recently the current session must have landed a task for the reopen hint
# to fire. A day out, "you broke what you just shipped" is still the likeliest
# reading of a `--cleans-up` pointed at it; much beyond that it is not.
_HINT_LANDED_WINDOW_HOURS = 24


def _hint_recently_landed(
    cleans_up_ids: tuple[int, ...], session_id: int | None,
) -> list[str]:
    """`--cleans-up E-X` where THIS session landed E-X inside the window.

    That shape is the reflex this task exists to interrupt: a bug in work the
    session just landed is that task done wrong, not a peer beside it. Scoped
    to the session's own landings on purpose — another session's landed work
    is not something this session can claim to have broken.
    """
    if not cleans_up_ids or session_id is None:
        return []
    lines: list[str] = []
    for tid in cleans_up_ids:
        rows = db.query(
            "SELECT CAST((julianday('now') - julianday(landed_at)) * 24 AS INTEGER) "
            "AS hours_ago FROM task_landings "
            "WHERE task_id = ? AND session_id = ? "
            "AND julianday('now') - julianday(landed_at) <= ? "
            "ORDER BY landed_at DESC LIMIT 1",
            (tid, session_id, _HINT_LANDED_WINDOW_HOURS / 24.0),
        )
        if not rows:
            continue
        hours = rows[0]["hours_ago"] or 0
        lines.append(
            f"{task_id_display(tid)} was landed by this session {hours}h ago — "
            f"consider `endless task update {task_id_display(tid)} --status "
            f"revisit` and fixing it there."
        )
    return lines


def _hint_backlog_pressure(item_id: int) -> list[str]:
    """How many open tasks the project now carries.

    A filed task is a standing claim on attention: it is read, re-read, and
    triaged past on every pass, worked or not. That cost is invisible at the
    moment of filing unless something states it, so state it.
    """
    row = db.query(
        "SELECT t.project_id AS pid, p.name AS name FROM live_tasks t "
        "JOIN projects p ON p.id = t.project_id WHERE t.id = ?",
        (item_id,),
    )
    if not row:
        return []
    # "Open" here means pre-judgment: nobody has decided what these are yet,
    # which is exactly what makes them a standing cost on every pass.
    count = db.scalar(
        "SELECT count(*) FROM live_tasks WHERE project_id = ? "
        f"AND status IN ({statuses.sql_list('pre-judgment')})",
        (row[0]["pid"],),
    ) or 0
    return [
        f"{row[0]['name']} now carries {count} open task"
        f"{'' if count == 1 else 's'} "
        f"({'/'.join(statuses.get('pre-judgment'))}). Each one is read "
        f"and triaged past on every pass through the backlog."
    ]


def _hint_same_session_root_cause(
    item_id: int, session_id: int | None,
) -> list[str]:
    """Other tasks this session has already filed, and the root-cause question.

    This is the check that would have caught E-1888/E-1891 — two tasks filed
    in one session that turned out to be a single defect. Deliberately NOT the
    same check as backlog-wide semantic duplication (E-1739): those two were
    different files, different symptoms, not semantically similar. Same-session
    *common cause* and backlog-wide *similarity* are independent questions.
    """
    if session_id is None:
        return []
    rows = db.query(
        "SELECT st.task_id AS id, COALESCE(t.title, t.description) AS title "
        "FROM session_tasks st "
        "JOIN session_task_relations r ON r.id = st.relation_id "
        "JOIN live_tasks t ON t.id = st.task_id "
        "WHERE st.session_id = ? AND r.slug = 'filed' AND st.task_id != ? "
        "ORDER BY st.task_id",
        (session_id, item_id),
    )
    if not rows:
        return []
    lines = [
        f"This session has already filed {len(rows)} task"
        f"{'' if len(rows) == 1 else 's'}:"
    ]
    lines += [
        f"  {task_id_display(r['id'])}  {r['title'] or ''}".rstrip()
        for r in rows
    ]
    lines.append(
        "Does the one you just filed share a root cause with any of them? "
        "File the cause, not each symptom."
    )
    return lines


def print_add_hints(item_id: int, cleans_up_ids: tuple[int, ...] = ()) -> None:
    """Print the post-`task add` advisories (E-1889).

    Called by the CLI after the task and its relations exist. Never raises:
    the add has already succeeded, and no advisory is worth failing it for.
    """
    try:
        session_id = _current_endless_session_id()
        # Each recently-landed line stands alone (one per --cleans-up target);
        # the other two hints are one block each.
        blocks = [[ln] for ln in _hint_recently_landed(cleans_up_ids, session_id)]
        blocks.append(_hint_backlog_pressure(item_id))
        blocks.append(_hint_same_session_root_cause(item_id, session_id))
    except Exception:
        return
    blocks = [b for b in blocks if b]
    if not blocks:
        return
    bullet = click.style("▸", fg="yellow")
    click.echo("")
    for block in blocks:
        click.echo(f"{bullet} {block[0]}")
        for extra in block[1:]:
            click.echo(f"  {extra}")


def _removal_id_set(item_id: int, cascade: bool) -> list[int]:
    """Every task id a `task remove` would remove.

    Without `--cascade` that is the one task; with it, the task plus its full
    descendant set. The guard below has to check all of them: if only the root
    were checked, removing a parent would remove a child *and* orphan the
    child's relations, bypassing the guard entirely.

    Reads live_tasks (E-1929), matching the Go executor's own enumeration: an
    already-removed descendant is not re-removed, and the walk covers exactly
    the rows that would have existed back when removal was a hard delete.
    """
    if not cascade:
        return [item_id]
    rows = db.query(
        "WITH RECURSIVE tree(id) AS ("
        "  SELECT id FROM live_tasks WHERE id = ?"
        "  UNION ALL"
        "  SELECT t.id FROM live_tasks t JOIN tree ON t.parent_id = tree.id"
        ") SELECT id FROM tree",
        (item_id,),
    )
    return [r["id"] for r in rows]


def _decision_id_display(item_id: int) -> str:
    """ED-42. Local so this module need not import decision_cmd, which imports
    from here."""
    return f"ED-{item_id}"


def _endpoint_display(kind: str, item_id: int) -> str:
    return _decision_id_display(item_id) if kind == "decision" else task_id_display(item_id)


def _relations_referencing(ids: list[int]) -> list[tuple[int, str]]:
    """Relation rows holding any of `ids` as a TASK endpoint (E-1915).

    Returns (owning_task_id, clearing_command) pairs, ordered by row id within
    each table. `owning_task_id` is which of `ids` the row hangs off, so a
    `--cascade` refusal can name the descendant that is actually holding things
    up.

    Two tables, one exposure. `task_deps` carries task→task and task→decision
    rows discriminated by source_type/target_type; `decision_relations` carries
    the decision→task rows. Neither can declare a foreign key on the task
    endpoint — SQLite cannot express an FK whose target table varies by row —
    so a task removal leaves both behind.

    E-1929 closed the second half of that exposure (ids are no longer re-minted,
    so a left-behind row can never reattach to unrelated work), but this guard
    still stands on its own: a relation that survives its task is a dangling
    reference whether or not something else can inherit it.
    """
    if not ids:
        return []
    marks = ",".join("?" * len(ids))
    idset = set(ids)
    out: list[tuple[int, str]] = []

    for row in db.query(
        "SELECT source_type, source_id, target_type, target_id, dep_type "
        "FROM task_deps "
        f"WHERE (source_type = 'task' AND source_id IN ({marks})) "
        f"   OR (target_type = 'task' AND target_id IN ({marks})) "
        "ORDER BY id",
        tuple(ids) * 2,
    ):
        src = _endpoint_display(row["source_type"], row["source_id"])
        tgt = _endpoint_display(row["target_type"], row["target_id"])
        verb = "decision unlink" if row["source_type"] == "decision" else "task unlink"
        # Attribute to the source when both endpoints are being removed — the
        # command that clears the row is written from the source's side.
        owner = (
            row["source_id"]
            if row["source_type"] == "task" and row["source_id"] in idset
            else row["target_id"]
        )
        out.append((
            owner,
            f"endless {verb} {src} --to {tgt} --type {row['dep_type']}",
        ))

    for row in db.query(
        "SELECT source_decision_id, target_id, relation_type "
        "FROM decision_relations "
        f"WHERE target_kind = 'task' AND target_id IN ({marks}) "
        "ORDER BY id",
        tuple(ids),
    ):
        out.append((
            row["target_id"],
            f"endless decision unlink {_decision_id_display(row['source_decision_id'])} "
            f"--to {task_id_display(row['target_id'])} --type {row['relation_type']}",
        ))

    return out


def _orphan_refusal(
    headline: str,
    found: list[tuple[int, str]],
    group_by_task: bool,
) -> agent_help.Refusal:
    """Build the refusal every relation-orphaning delete path raises.

    One message shape wherever a task is about to be deleted, so the rule reads
    the same however the caller got here. `group_by_task` attributes each row to
    the id it hangs off — needed whenever more than one task is being deleted,
    or the operator cannot tell which one is holding up the removal.
    """
    lines = [
        headline,
        "Removing would orphan them — relation rows survive a task delete, and",
        "task ids are reused, so a later task inheriting one of these ids would",
        "inherit its relations too. Unlink them first:",
        "",
    ]
    if group_by_task:
        for owner in sorted({owner for owner, _ in found}):
            lines.append(f"  {task_id_display(owner)}:")
            lines += [f"      {cmd}" for o, cmd in found if o == owner]
    else:
        lines += [f"    {cmd}" for _, cmd in found]
    # CONDITIONAL, and the command cannot settle it. The listed unlink commands
    # ARE the retry when the relations were meant to go with the task — but a
    # severed relation cannot be reconstructed, and only the conversation that
    # asked for the removal says whether they were.
    return agent_help.report_if(
        f"{headline} Removing would orphan them. Nothing was removed.",
        "severing the listed relations was not part of what was asked for",
        "run the listed unlink commands and retry the removal",
        "unlinking cannot be undone",
        text="\n".join(lines),
    )


def _refuse_removal_with_relations(
    item_id: int, cascade: bool, ids: list[int],
) -> None:
    """Refuse to remove a task while any relation still references it (E-1915).

    Deny rather than cascade: a severed relation cannot be reconstructed, and a
    refusal costs one `unlink`. All relation types, no per-type exemption — one
    rule that always holds beats two rules with a judgment call at the boundary,
    and every "harmless" exemption is a second code path that can orphan rows
    again.

    Must run BEFORE the task.removed event is emitted, or a refusal would
    publish a removal that never happened.
    """
    found = _relations_referencing(ids)
    if not found:
        return

    subject = task_id_display(item_id)
    raise _orphan_refusal(
        f"{subject} has {len(found)} relation(s)."
        if not cascade else
        f"{subject} and its descendants have {len(found)} relation(s).",
        found,
        group_by_task=cascade,
    )


def remove_item(item_id: int, cascade: bool = False):
    """Remove a task.

    E-1929: removal marks the row `removed = 1` rather than deleting it, so the
    id is never re-minted and the FK-free rows that outlive a task can never
    reattach to unrelated work. The guards and messaging here are unchanged —
    only what the emitted event does to the row. The task disappears from every
    listing; `task show E-NNN` still renders it, marked removed, and
    `task list --removed` lists them.
    """
    from endless.event_bridge import emit_event

    row = db.query(
        "SELECT id, COALESCE(title, description) as title FROM live_tasks WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )

    # parent_id, not effective_parent_id, and deliberately (E-2161). This gate
    # protects a REMOVAL, not a render: it asks "does removing this strand live
    # children off the row I am about to hide", and only a literal child is
    # stranded. A grandchild adopted up past an already-removed task is not made
    # any worse off by this removal and must not start demanding --cascade.
    child_count = db.scalar(
        "SELECT count(*) FROM live_tasks WHERE parent_id = ?",
        (item_id,),
    ) or 0

    if child_count > 0 and not cascade:
        # CONDITIONAL on something only the caller's conversation holds:
        # `--cascade` is the retry when the subtree was meant to go, and there
        # is no task-restore verb for when it was not.
        raise agent_help.report_if(
            f"{task_id_display(item_id)} has {child_count} child(ren). "
            f"Nothing was removed.",
            "the user did not ask for the descendants to go too",
            "retry with --cascade",
            "a cascade removes the whole subtree and there is no restore verb",
            text=(
                f"Task {task_id_display(item_id)} has {child_count} child(ren). "
                f"Use --cascade to remove it and all descendants."
            ),
        )

    # The ids this removal covers: the task, plus its descendants under
    # --cascade. Computed ONCE, here, before anything is removed — both the
    # relation guard and the descendant count reported below read it.
    removal_ids = _removal_id_set(item_id, cascade)

    # E-1915: refuse while relations still point at any id being removed. There
    # is deliberately no flag to remove a task and its relations in one step —
    # `--cascade` above is about CHILDREN and predates this.
    _refuse_removal_with_relations(item_id, cascade, removal_ids)

    emit_event(
        kind="task.removed",
        entity_type="task",
        entity_id=str(item_id),
        payload={
            "cascade": cascade,
            "title": row[0]["title"],
        },
    )

    if cascade and child_count > 0:
        # E-1928: read off removal_ids, captured before the emit above. This
        # used to run its own recursive query HERE — after emit_event, which
        # executes the removal synchronously — so the CTE always seeded from an
        # already-cleared set and every cascade reported "0 descendant(s)".
        desc_count = len(removal_ids) - 1
        click.echo(
            click.style("•", fg="cyan")
            + f" Removed {task_id_display(item_id)} and {desc_count} descendant(s): {row[0]['title']}"
        )
    else:
        click.echo(
            click.style("•", fg="cyan")
            + f" Removed: {row[0]['title']}"
        )


def _next_sort_order(project_id: int, phase: str) -> int:
    val = db.scalar(
        "SELECT MAX(sort_order) FROM live_tasks "
        "WHERE project_id = ? AND phase = ?",
        (project_id, phase),
    )
    return (val or 0) + 10


# E-2175: every status that abandons a task, each mapped
# to the gerund and the remedy its refusal names. These three are the whole set:
# reported work keeps the status it earned and is not abandoned, so it
# never appears here.
#
# `superseded` is in the set even though it is separately refused without a
# `superseded_by` relation. That relation records WHAT took the work over; it does
# not record WHY it was handed on, and a later reader needs both. Leaving it out
# would have left the plainest form of the commonest abandonment —
# `task supersede <old> --by <new>` — recording no reason at all, which is the
# side door that makes the rule undefensible everywhere else.
#
# The remedies differ because the flags do: `task decline` and `task update`
# spell the reason `--reason`, and `--outcome` given with an abandonment status
# is taken as the reason too (E-1531) — it is how every route spelled it before
# the two were split, and `task supersede` still does.
_ABANDONMENT_STATUSES = {
    "declined": (
        "declining",
        "Use --reason (or --reason-file) to explain why.",
    ),
    "obsolete": (
        "obsoleting",
        "Use --reason (or --reason-file) to say why it no longer applies.",
    ),
    "superseded": (
        "superseding",
        "Use --outcome (on `task supersede`) or --reason (on `task update`) to "
        "say why the work was handed on — the superseded_by relation names the "
        "successor, not the reason.",
    ),
}


def _with_content(row) -> dict:
    """A task row as a dict, with its content rows keyed on by name (E-1531).

    plan, analysis, outcome, reason and notes are task_content rows rather than
    columns; callers that used to read them off the row keep doing so. Every
    name the vocabulary declares is present — None when the task has none.
    """
    item = dict(row)
    content = db.task_content(item["id"])
    for slug in content_names.slugs():
        item[slug] = content.get(slug)
    return item


def _require_reason_for_abandonment(status: str | None, reason: str | None):
    """ED-1022, E-2175: abandoning a task requires saying why, stored as reason.

    Keyed on the STATUS TRANSITION, never on a verb — `task decline`,
    `task update --status`, `epic update --status` and `task supersede` (with or
    without an explicit `--status`) all pass through here, so one check covers
    every route. A guard bolted to a single command leaks the moment someone
    reaches the status another way, and that leak is the measured difference
    between the two populations: since ED-1022 covered all three call sites, not
    one `declined` row has gone in without a reason, while unguarded `obsolete`
    accumulated 74 of them.

    E-2175 widened the requirement from `declined` alone to every status that
    abandons a task. Existing reasonless rows are deliberately left
    alone — inventing reasons nobody remembers would produce
    authoritative-looking fiction, and the guard is on the transition, not on
    the row.

    E-1531 split the reason out of `outcome`. `reason` here is only ever the
    text given with this command: a reason already stored on the task never
    satisfies the guard, because every closing move owes its own why.
    """
    if status in _ABANDONMENT_STATUSES and not (reason and reason.strip()):
        gerund, remedy = _ABANDONMENT_STATUSES[status]
        # CONDITIONAL on where the reason would come from, which this command
        # cannot see. When the user said why, writing it down is a retry; when
        # it would have to be invented, the invention is the harm — abandoning a
        # task is the user's call and so is its reason.
        raise agent_help.report_if(
            f"A reason is required when {gerund} a task. {remedy}",
            "the reason would have to be invented",
            "pass the reason the user gave and retry",
            "abandoning a task is the user's decision, and so is why",
        )


def _reject_status_with_keep_status(status: str | None, keep_status: bool):
    """Refuse `--status X --keep-status` — the two flags ask for opposite things.

    E-1913: `--keep-status` means "no auto-transition fires; the status you see
    is the status you keep". Naming a status in the same call is a request to
    change it. Resolving that silently (either way) would teach the caller a
    precedence rule instead of telling them the call was contradictory.
    """
    if status is not None and keep_status:
        # NO-REPORT: the invocation contradicted itself and the message names
        # both single-flag calls that do not.
        raise agent_help.no_report(
            "--status and --keep-status contradict each other: one sets the "
            "status, the other holds it. Pass --status alone to change it "
            "(an explicit status already suppresses every auto-transition), "
            "or --keep-status alone to leave it untouched.",
            "Pass only one of the two flags and retry",
        )


def _lead_verb(title: str | None) -> str:
    """Return the lowercased first whitespace-delimited word of `title`, with
    surrounding punctuation stripped. Returns '' if title is empty or missing."""
    if not title:
        return ""
    first = title.strip().split(None, 1)[0] if title.strip() else ""
    return first.strip(".,:;!?\"'()[]{}").lower()


# E-1658: per-task-type accepted verb category. Validity(verb, type) holds when
# the type's category is among the lead verb's categories. A type declaring
# `none` (an epic is a container whose title is never verb-gated, preserving the
# ED-1511 exemption; a release is named for what it ships) is exempt. E-2323:
# each type declares it (tasktype title_verb_category), so a new verb touches
# only its own `category`, a new type only its own row.
def _type_accepts(task_type: str | None) -> frozenset[str] | None:
    """The verb categories the type's title accepts; None when exempt."""
    if not task_type or task_type not in task_types.TASK_TYPES:
        return None
    category = task_types.get("title_verb_category", task_type)
    return None if category == "none" else frozenset({category})


def _require_verb_category_for_type(title: str | None, task_type: str | None):
    """E-1658 creation gate: a task's title lead verb must carry a category the
    task's `--type` accepts. A type declaring no category (epic, release) is
    exempt. Unregistered or `--force`-passed verbs default to the 'action'
    category (see `matchers.verb_categories`).

    On mismatch the error names the verb, its category, and the type's accepted
    categories. There is deliberately no bypass flag: the fix is a different
    `--type` or a title led by a verb the type accepts, and a genuinely dual verb
    should carry both categories rather than an escape hatch (bypasses get
    taken)."""
    accepts = _type_accepts(task_type)
    if accepts is None:
        return
    from endless.matchers import verb_categories
    verb = _lead_verb(title)
    cats = verb_categories(verb)
    if cats & accepts:
        return
    accepts_str = "/".join(sorted(accepts))
    cats_str = "/".join(sorted(cats))
    # NO-REPORT: a title and a --type are both the caller's to choose, and the
    # message names the two ways to make them agree. The summary is new because
    # today's message is three lines; `text` keeps those three bytes for bytes.
    raise agent_help.no_report(
        f"Title verb '{verb}' is an {cats_str} verb; a {task_type!r} task "
        f"accepts only {accepts_str} verbs. {NOTHING_WRITTEN}",
        f"Lead the title with an {accepts_str} verb, or change --type to one "
        f"that accepts {cats_str} work, and retry",
        text=(
            f"Title verb '{verb}' is an {cats_str} verb, but a {task_type!r} task "
            f"accepts only {accepts_str} verbs.\n"
            f"  Lead the title with an {accepts_str} verb, or set --type to one that "
            f"accepts {cats_str} work "
            f"(investigation → "
            f"{'/'.join(task_types.with_('title_verb_category', 'investigation'))}; "
            f"action → {'/'.join(_plan_target_types())})."
        ),
    )


# E-1658: `completed` eligibility is a TYPE rule, not a verb one. Implementation
# types (todo/bugfix) have no findings deliverable and terminate via the
# verification lane (unverified → confirmed/assumed); research/brainstorm reach
# `completed` via the review lane (unreviewed → completed); epic self-completes.
# The Go transition table (internal/taskstatus/transitions.go) is the source that
# refuses todo/bugfix → completed. The former verb-gate
# (_require_investigation_verb_for_completed, E-1240) is gone: gating a status on
# the title verb put a nice-to-have (verb sensibility) in charge of a
# non-negotiable invariant (which statuses a type may hold).


# Types whose deliverable IS the outcome text, so completing one requires
# --outcome. ED-1520: the requirement is keyed on task TYPE, not the 'completed'
# status (E-1240 had coupled it to status as a proxy for these types). Epics are
# excluded — they self-complete via child-status derivation, with no interactive
# completion step where an outcome could be supplied. Other types reaching
# 'completed' via an investigation verb are not forced to carry an outcome.
#
# E-2323: asked of the type's declared deliverable (`outcome`), not its name.


# E-2016 put `unreviewed` in front of `completed` for these same two types, and
# `unreviewed` means "outcome written, awaiting the user's read". That is the
# step where the deliverable now actually arrives, so it is where the
# requirement has to bite: an `unreviewed` task with no outcome hands the user
# an empty gate to sign off on, which is a worse failure than the one E-2016
# set out to fix. `completed` keeps the check too — a task can still arrive
# there directly on a type not routed through the gate.
_OUTCOME_REQUIRED_STATUSES = ("completed", "unreviewed")


def _require_outcome_for_completed(
    status: str | None,
    task_type: str | None,
    outcome: str | None,
):
    """ED-1520: completing a research/brainstorm task requires --outcome — the
    outcome IS the deliverable for those types. Keyed on type, not the
    'completed' status. Decline's own reason requirement is separate
    (`_require_reason_for_abandonment`, ED-1022/E-2175).

    E-2016: also required at `unreviewed`, which is where the outcome is
    written for those types."""
    if (status in _OUTCOME_REQUIRED_STATUSES
            and task_types.has("deliverable", "outcome", task_type)
            and not (outcome and outcome.strip())):
        verb = "completing" if status == "completed" else "submitting"
        # NO-REPORT: the outcome is the findings the session just produced, so
        # writing it down is this caller's own next step.
        raise agent_help.no_report(
            f"An outcome is required when {verb} a {task_type} task — "
            "the outcome IS the deliverable. Use --outcome (or --outcome-file) "
            "to provide it.",
            "Write the outcome and retry with --outcome or --outcome-file",
        )


# Per-type lookup table of statuses a task of that type may not be set to.
# E-1577 seeded this for the 'assumed'/'confirmed' terminals; E-1579 adds
# 'unverified' — research and epic never go through user-testable verification
# (epics auto-derive to 'completed' per E-1541; research ends in 'completed
# --outcome' per ED-1502). Their only type-specific terminal is 'completed';
# the universal terminals 'obsolete' and 'declined' remain allowed for all
# types and are deliberately absent here. This Python table is the single
# type→status policy gate (ED-1506 keeps the Go executor mechanical); E-1543's
# epic-only super-gate will later extend the 'epic' entry.
# E-1891: the type→policy mapping stays here (it is about types, not statuses);
# only the status set moves out, as taskstatus' `verification-track` group.
# E-2016 adds the inverse half. The gate above only ever pointed one way —
# findings types refused the verification lane — which left the review lane
# open to everyone. `unreviewed` means "the outcome is written, awaiting the
# user's read", and that is not a state implementation work has: a todo or a
# bugfix is gated by `unverified`, and routing it through a second gate would
# say the two lanes are one. Both directions are now refused, so the tracks are
# fully separated rather than half.
# The FINDINGS lane's statuses — its gate (`unreviewed`) AND its terminal
# (`completed`). The Go review-track group carries only the gate, so `completed`
# is added here to complete the lane, symmetric to verification-track (which
# already carries its gate `unverified` plus its terminals confirmed/assumed).
# E-1658: this is the type rule that refuses `todo`/`bugfix` → `completed` on the
# `task complete` path (mark_completed_item), which bypasses the Go transition
# table — transitions.go governs only `task update --status`.
_FINDINGS_LANE = (*statuses.get("review-track"), "completed")

# E-2323: keyed on the lane the type declares (tasktype.Lane), not on its name.
#   - review and completion lanes (research, brainstorm, epic): never user-testable
#     verification (E-1657/ED-1516) — they terminate via 'completed'.
#   - verification lane (todo, bugfix, release): refused the whole findings
#     lane, `completed` included (E-1658).
#   - no lane (plan): finishes in neither. Approving converts it to its do type
#     first, which then finishes through that type's lane (E-2664).
def _type_forbidden_statuses(task_type: str | None) -> tuple[str, ...]:
    if not task_type or task_type not in task_types.TASK_TYPES:
        return ()
    lane = task_types.get("lane", task_type)
    if lane == "verification":
        return _FINDINGS_LANE
    if lane in ("review", "completion"):
        return statuses.get("verification-track")
    return (*statuses.get("verification-track"), *_FINDINGS_LANE)


def _require_status_allowed_for_type(status: str | None, task_type: str | None):
    """E-1577/E-1579/E-2016: reject type-inappropriate statuses up front.

    Two directions, one table. research/epic/brainstorm reject
    'unverified'/'assumed'/'confirmed' — they terminate via 'completed' (per
    E-1537 §3) and never go through verification. todo/bugfix reject the whole
    findings lane — both 'unreviewed' and 'completed' (E-1658) — because their
    deliverable is testable behavior, gated by 'unverified'.

    This is a type-correctness invariant, not a soft policy: the fix for a
    rejected flip is to change the task type, not to override the gate (so
    there is no --force bypass, matching E-1577's hard gate)."""
    forbidden = _type_forbidden_statuses(task_type)
    if not forbidden or status not in forbidden:
        return
    if _is_plan_task(task_type):
        raise agent_help.no_report(
            f"A plan task cannot be set to status {status!r}: it is planned, "
            f"approved and converted to its do type before any work is reported. "
            f"{NOTHING_CHANGED}",
            "Attach its plan, and have the user approve it with endless task "
            "approve, which converts it",
        )
    # Both refusals name the remedy, and the remedy differs by direction: a
    # findings type is being pushed into the verification lane and belongs at
    # 'completed'; an implementation type is being pushed into the findings lane
    # (its gate 'unreviewed' or its terminal 'completed') and belongs at
    # 'unverified'. Telling either one to "use --status completed" would be wrong
    # half the time.
    # NO-REPORT both ways: a type-correctness invariant names the lane the task
    # belongs in, and taking it is the caller's own next call.
    if status in _FINDINGS_LANE:
        raise agent_help.no_report(
            f"Task type {task_type!r} cannot be set to status {status!r}. "
            f"{status!r} is for "
            f"{' and '.join(task_types.with_('deliverable', 'outcome'))} work, "
            f"whose deliverable "
            f"is an outcome someone has to read; {task_type} tasks are gated by "
            f"'unverified' instead. "
            f"Use --status unverified, or change the task type.",
            "Use --status unverified (or change --type) and retry",
        )
    raise agent_help.no_report(
        f"Task type {task_type!r} cannot be set to status {status!r}. "
        f"{task_type} tasks terminate via 'completed' (with --outcome) and "
        f"never use {'/'.join(repr(s) for s in forbidden)}. "
        f"Use --status completed, or change the task type.",
        "Use the type's own lane and retry (research/brainstorm: unreviewed "
        "with --outcome, then completed; an epic's status is derived)",
    )


# The statuses that mean the task's work was REPORTED — it reached the verification
# gate or passed it.
#
# Deliberately NOT the terminal set (_TERMINAL_STATUSES): `declined`
# and `obsolete` are terminal but never reported, and 'unverified' is reported without
# being terminal.
#
# E-1956 used this to REFUSE `obsolete` on reported work. E-2144 removed that
# gate: the axis for `obsolete` is whether anything REPLACED the work, not
# whether it was reported — the same line Endless already drew for decisions, where
# `obsolete` means "it stopped applying and nothing replaced it". Reported code
# that is being deleted rather than superseded is obsolete in the plainest
# sense, and `task supersede` had no id to name for it. What survives here is the
# one use that was always about reported-ness: `_apply_replacement` holds a
# replaced task at the status it EARNED instead of overwriting it.
_REPORTED_STATUSES = statuses.get("reported")



def _require_a_replacement_for_superseded(item_id: int, status: str | None):
    """Refuse `superseded` on a task that nothing actually replaced.

    `superseded` is the one status that asserts a FACT ABOUT ANOTHER ROW — that
    some other task took this work over. Set by hand with no `superseded_by`
    relation, it names no successor, so every reader is told to go look for one
    that does not exist. `obsolete` is the status for "no longer needed and
    nothing replaced it", and it is one word away.

    This is the mirror of the gate E-2144 removed, keyed on the thing that
    actually licenses the status instead of on whether the work was reported.
    Decisions have enforced the same shape since E-1920: `decision supersede`
    REQUIRES `--by`, because a supersession without a successor is not one.

    A hard gate with no --force, matching `_require_status_allowed_for_type`:
    the fix is to record the right fact, not to override the check.
    """
    if status != "superseded":
        return
    if superseded_by_map([item_id]).get(item_id):
        return
    # CONDITIONAL on a fact outside this row: when a successor task exists,
    # `task supersede --by <id>` is the retry that records it; when nothing
    # replaced the work, retiring it as obsolete is a judgment about the work
    # itself, which is the user's.
    raise agent_help.report_if(
        f"{task_id_display(item_id)} cannot be 'superseded': nothing replaced "
        f"it. {NOTHING_CHANGED}",
        "nothing actually replaced the work",
        f"run endless task supersede {task_id_display(item_id)} --by <new-id> "
        f"with the successor",
        "retiring work as obsolete is the user's decision",
        text=(
            f"{task_id_display(item_id)} cannot be 'superseded': nothing "
            f"replaced it.\n\n"
            f"'superseded' names a successor, so it needs one on the row:\n"
            f"    endless task supersede {task_id_display(item_id)} --by <new-id>\n"
            f"(records the relation AND sets the status in one step)\n\n"
            f"If nothing replaced it and it simply no longer needs doing, that is "
            f"'obsolete'."
        ),
    )


# E-1772: the agent-driven wind-down transitions on which we nudge the agent to
# stop composing freeform handoffs and route all further reporting through the
# `endless task report <id>` steering-prompt command (E-1771). Deliberately
# narrow: fires on underway->unverified, ->assumed, and ->completed (with an
# outcome); NOT on submitted/ready/confirmed, the claim's ->underway, or the
# revisit/declined/obsolete management transitions.
def _is_report_wind_down(old_status: str, new_status: str, outcome_present: bool) -> bool:
    """True when a status change is an agent's terminal wind-down (E-1772)."""
    if old_status == new_status:
        return False
    if new_status == "unverified":
        return old_status == "underway"
    if new_status == "assumed":
        return True
    if new_status == "completed":
        return outcome_present
    return False


def _maybe_emit_report_reminder(
    item_id: int, old_status: str, new_status: str, outcome_present: bool
) -> None:
    """Print the route-reporting-through-`task report` reminder on wind-down (E-1772).

    A no-op on every non-wind-down transition, so callers can invoke it
    unconditionally after any status change.

    The reminder steers an *agent*; a human running `task assume`/`complete`
    interactively should not see it. So it fires only when the invoker is an
    agent harness or a human explicitly asked to preview the agent's view with
    the global `--agent-view` flag — `agent_help.agent_facing`, the same gate
    the agent `--help` augmentation and the bracketed refusals use.

    And only in a project that actually runs the report channel (E-1966). The
    nudge asserts that all further reporting goes through `task report`; where
    `report_gate` is off nothing routes it and nothing enforces it, so the
    assertion is simply false — the Python twin of the PostToolUse defect
    E-1953 fixed on the Go side. An instruction may outlive its enforcement
    harmlessly; a claim about enforcement may not, because a session told it is
    being checked when it is not learns that Endless's statements about its own
    behavior cannot be relied on."""
    if not agent_help.agent_facing():
        return
    if not _is_report_wind_down(old_status, new_status, outcome_present):
        return
    if not _report_gate_on():
        return
    bullet = click.style("▸", fg="yellow")
    click.echo("")
    click.echo(
        bullet
        + " Report through the command, not prose. Route this handoff — and all"
    )
    click.echo(
        "  further status reporting for the rest of this session — through:"
    )
    click.echo(
        "      "
        + click.style(
            f"endless task report {task_id_display(item_id)} --draft-file <path>",
            bold=True)
    )
    click.echo(
        "  Write the reply you were about to send to a file, then send that"
    )
    click.echo("  command's output verbatim as your entire message.")


def _refuse_settling_landed(item_id: int, status: str, target: str) -> None:
    """A `landed` task is never confirmed or assumed by hand (E-2444): it moves
    to `assumed` by itself when the post-land reconcile or withdrawal leaves no
    post-land item open, and it has no route to `confirmed` at all."""
    if status != "landed":
        return
    raise agent_help.no_report(
        f"E-{item_id} is landed with post-land plan items open, so it is not "
        f"set to {target} by hand: it becomes assumed by itself when the last "
        "of them settles. Nothing changed.",
        f"Do the post-land work and record it with `endless task reconcile "
        f"E-{item_id}` (see `endless guide tasks/post-land`)")


def complete_item(item_id: int, outcome: str | None = None):
    """Mark a task as confirmed."""
    from endless.event_bridge import emit_event

    row = db.query(
        "SELECT t.id, COALESCE(t.title, t.description) as title, t.status, "
        "       COALESCE(tt.slug, '') AS type "
        "FROM live_tasks t "
        "LEFT JOIN task_types tt ON tt.id = t.type_id "
        "WHERE  t.id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )

    _require_status_allowed_for_type("confirmed", row[0]["type"])
    _refuse_settling_landed(item_id, row[0]["status"], "confirmed")

    if row[0]["status"] == "confirmed":
        click.echo(
            click.style("•", fg="cyan")
            + f" Item {task_id_display(item_id)} is already confirmed"
        )
        return

    payload = {
        "old_status": row[0]["status"],
        "new_status": "confirmed",
    }
    if outcome:
        payload["outcome"] = outcome
    emit_event(
        kind="task.status_changed",
        entity_type="task",
        entity_id=str(item_id),
        payload=payload,
    )

    if outcome and outcome.strip():
        _mirror_task_doc(item_id, "outcome", outcome)

    changes = [("status", row[0]["status"], "confirmed")]
    if outcome:
        changes.append(("outcome", None, outcome))
    _emit_field_changes(item_id, row[0]["title"], changes)


def assume_item(item_id: int, outcome: str | None = None):
    """Mark a task as assumed (believed complete, not yet verified)."""
    from endless.event_bridge import emit_event

    row = db.query(
        "SELECT t.id, COALESCE(t.title, t.description) as title, t.status, "
        "       COALESCE(tt.slug, '') AS type "
        "FROM live_tasks t "
        "LEFT JOIN task_types tt ON tt.id = t.type_id "
        "WHERE  t.id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )

    _require_status_allowed_for_type("assumed", row[0]["type"])
    _refuse_settling_landed(item_id, row[0]["status"], "assumed")
    if row[0]["status"] != "assumed":
        from endless import plan_items
        plan_items.require_gate(item_id, "move to assumed", to="assumed")

    if row[0]["status"] == "assumed":
        click.echo(
            click.style("•", fg="cyan")
            + f" Item {task_id_display(item_id)} is already assumed"
        )
        return

    payload = {
        "old_status": row[0]["status"],
        "new_status": "assumed",
    }
    if outcome:
        payload["outcome"] = outcome
    emit_event(
        kind="task.status_changed",
        entity_type="task",
        entity_id=str(item_id),
        payload=payload,
    )

    if outcome and outcome.strip():
        _mirror_task_doc(item_id, "outcome", outcome)

    changes = [("status", row[0]["status"], "assumed")]
    if outcome:
        changes.append(("outcome", None, outcome))
    _emit_field_changes(item_id, row[0]["title"], changes)
    _maybe_emit_report_reminder(
        item_id, row[0]["status"], "assumed", bool(outcome and outcome.strip())
    )


def mark_completed_item(item_id: int, outcome: str):
    """Mark a findings-as-deliverable task as `completed`.

    Gated by `--outcome` (required) and by the type rule (E-1658):
    `completed` is a findings-lane terminal, so only research/brainstorm/epic
    reach it — implementation types (todo/bugfix) are refused here and finish via
    `confirmed`/`assumed`. This path (`task complete`) bypasses the Go transition
    table, so the type gate is enforced explicitly below. Distinct from
    `confirmed` (behavior verified) and `assumed` (behavior believed correct,
    awaiting promotion)."""
    from endless.event_bridge import emit_event

    row = db.query(
        "SELECT id, COALESCE(title, description) as title, status, "
        "       COALESCE((SELECT slug FROM task_types WHERE id = live_tasks.type_id), '') AS type "
        "FROM live_tasks WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )

    _require_outcome_for_completed("completed", row[0]["type"], outcome)
    # E-1658: `task complete` bypasses the Go transition table, so enforce the
    # type→status rule here — todo/bugfix have no findings deliverable.
    _require_status_allowed_for_type("completed", row[0]["type"])

    if row[0]["status"] == "completed":
        click.echo(
            click.style("•", fg="cyan")
            + f" Item {task_id_display(item_id)} is already completed"
        )
        return

    payload = {
        "old_status": row[0]["status"],
        "new_status": "completed",
        "outcome": outcome,
    }
    emit_event(
        kind="task.status_changed",
        entity_type="task",
        entity_id=str(item_id),
        payload=payload,
    )

    if outcome and outcome.strip():
        _mirror_task_doc(item_id, "outcome", outcome)

    changes = [
        ("status", row[0]["status"], "completed"),
        ("outcome", None, outcome),
    ]
    _emit_field_changes(item_id, row[0]["title"], changes)
    _maybe_emit_report_reminder(
        item_id, row[0]["status"], "completed", bool(outcome and outcome.strip())
    )


def decline_item(item_id: int, reason: str):
    """Mark a task as declined; the reason is required and stored as reason."""
    from endless.event_bridge import emit_event

    _require_reason_for_abandonment("declined", reason)

    row = db.query(
        "SELECT id, COALESCE(title, description) as title, status FROM live_tasks "
        "WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )

    if row[0]["status"] == "declined":
        click.echo(
            click.style("•", fg="cyan")
            + f" Item {task_id_display(item_id)} is already declined"
        )
        return

    emit_event(
        kind="task.status_changed",
        entity_type="task",
        entity_id=str(item_id),
        payload={
            "old_status": row[0]["status"],
            "new_status": "declined",
            "cascade": False,
            "reason": reason,
        },
    )

    if reason and reason.strip():
        _mirror_task_doc(item_id, "reason", reason)

    changes = [
        ("status", row[0]["status"], "declined"),
        ("reason", None, reason),
    ]
    _emit_field_changes(item_id, row[0]["title"], changes)


# Statuses a task may be `submit`ted from: pre-approval design states.
_SUBMITTABLE_FROM = statuses.get("submittable-from")


def _read_for_rating(item_id: int):
    """The row submit/approve judge: id, title, status and both ratings."""
    row = db.query(
        "SELECT id, COALESCE(title, description) as title, status, "
        f"{ratings.select_sql('live_tasks')} "
        "FROM live_tasks WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )
    return row[0]


def _resolve_ratings(row, complexity: str | None, risk: str | None):
    """Merge rating flags onto a row's current ratings.

    Returns ({axis: effective slug or None}, {axis: new value} for the flags
    that actually change something). `none` clears.
    """
    effective = {}
    changed = {}
    for axis, flag in (("complexity", complexity), ("risk", risk)):
        flag = ratings.normalize(flag)
        current = row[axis]
        if flag is None:
            effective[axis] = current
            continue
        new = None if flag == ratings.NONE else flag
        effective[axis] = new
        if new != current:
            changed[axis] = new
    return effective, changed


def _emit_ratings(item_id: int, changed: dict):
    """Write rating changes as one task.fields_updated. No-op when empty."""
    if not changed:
        return
    from endless.event_bridge import emit_event
    emit_event(
        kind="task.fields_updated",
        entity_type="task",
        entity_id=str(item_id),
        payload={"fields": changed},
    )


def _refuse_unrated(item_id: int, verb: str, effective: dict, why: str):
    """Refuse `verb` when either rating is still unset, naming the flags."""
    unrated = ratings.missing(effective["complexity"], effective["risk"])
    if not unrated:
        return
    flags = " ".join(f"--{a} <low|medium|high>" for a in unrated)
    # No TSV row — E-1813's rating gates postdate the inventory. NO-REPORT by
    # the same rule as every other missing-flag refusal: proposing the ratings
    # is the agent's job at submit, and the message names the flags that do it.
    raise agent_help.no_report(
        f"Cannot {verb} {task_id_display(item_id)}: {' and '.join(unrated)} "
        f"{'is' if len(unrated) == 1 else 'are'} unrated. {why} Pass {flags}.",
        f"Pass {flags} and retry",
    )


def _refuse_unrated_approve(item_id: int, effective: dict):
    """Refuse an approve of a task whose ratings were never proposed (E-2203).

    Addressed to the person approving, who ratifies ratings and should never
    have to originate them: it says who proposes them first, and names the
    flags only second, as the override they are.
    """
    unrated = ratings.missing(effective["complexity"], effective["risk"])
    if not unrated:
        return
    tid = task_id_display(item_id)
    flags = " ".join(f"--{a} <low|medium|high>" for a in unrated)
    what = (f"{' and '.join(unrated)} "
            f"{'was' if len(unrated) == 1 else 'were'} never proposed")
    # no_report: an agent that meets this can clear it alone, by proposing the
    # ratings it is the one meant to know. The text is the person's.
    raise agent_help.no_report(
        f"Cannot approve {tid}: its {what}",
        f"Propose them with endless task update {tid} {flags}, then approve",
        text=(
            f"Cannot approve {tid}: its {what}, and approving ratifies "
            f"proposed ratings.\n"
            f"  The agent that planned it proposes them, or the rater job does "
            f"on its next run (`endless rater run --task {tid}` runs it now).\n"
            f"  To set them yourself instead: endless task approve {tid} {flags}"
        ),
    )


def _refuse_unrated_promotion(item_id: int | None, effective: dict):
    """Refuse an agent's plan-attach promotion while a rating is unset (E-2203).

    Attaching a plan moves a task to `submitted`, and submitting is where the
    agent proposes both ratings for the user to ratify — so an agent that
    attaches a plan must rate it in the same call. `item_id` None is a `task
    add`, which is refused before anything is filed; otherwise the plan has
    already been written and the task held at its status.
    """
    unrated = ratings.missing(effective["complexity"], effective["risk"])
    if not unrated:
        return
    flags = " ".join(f"--{a} <low|medium|high>" for a in unrated)
    what = f"{' and '.join(unrated)} {'is' if len(unrated) == 1 else 'are'} unrated"
    why = (
        "A plan moves a task to submitted, and submitting proposes both "
        "ratings for the user to ratify."
    )
    if item_id is None:
        raise agent_help.no_report(
            f"Cannot file a task with a plan while {what}. Nothing was filed",
            f"Re-run this add with {flags}",
            text=(f"Cannot file a task with a plan while {what}. {why} Nothing "
                  f"was filed — re-run this add with {flags}."),
        )
    tid = task_id_display(item_id)
    raise agent_help.no_report(
        f"Plan saved, but {tid} was not submitted: {what}",
        f"Rate and submit it: endless task submit {tid} {flags}",
        text=(f"Plan saved, but {tid} was not submitted: {what}. {why}\n"
              f"  Rate and submit it: endless task submit {tid} {flags}"),
    )


def submit_item(item_id: int, complexity: str | None = None,
                risk: str | None = None, becomes: str | None = None):
    """Mark a task as `submitted` — spec-complete, awaiting the user's review.

    Agent-set, and only on a task that has a plan (E-1993): what gets
    approved is the plan, and a description is never a sufficient spec. Usually
    unnecessary — attaching a plan moves a task here by itself (the executor's
    plan-attach promotion); this is for a plan attached with --keep-status, or
    a `revisit` task being re-submitted. A human may then run `endless task
    approve` to reach `ready`; spawn and claim do not wait for it (E-2200).

    E-1813: submitting is where the agent PROPOSES both ratings (ED-1538), so
    it is refused while either is unset — from the flags here or already on
    the task. E-2203 holds an agent's plan-attach promotion to the same rule;
    a person's is not held, and the rater job proposes ratings for it.

    E-2664: `becomes` proposes the do type a plan task becomes, as `task
    update --becomes` does; submitting is where a proposal is made.
    """
    from endless.event_bridge import emit_event

    if becomes is not None and becomes != _becomes_slug(item_id):
        update_plan(item_id, becomes=becomes)

    row = _read_for_rating(item_id)
    current = row["status"]
    effective, changed = _resolve_ratings(row, complexity, risk)

    if current == "submitted":
        # Re-proposing ratings on an already-submitted task is a rating edit,
        # not a second submission.
        _emit_ratings(item_id, changed)
        if changed:
            _emit_field_changes(item_id, row["title"], [
                (a, row[a], v) for a, v in changed.items()
            ])
            return
        click.echo(
            click.style("•", fg="cyan")
            + f" Item {task_id_display(item_id)} is already submitted"
        )
        return
    if current not in _SUBMITTABLE_FROM:
        # CONDITIONAL on where the task actually is, which only the caller's
        # conversation makes sense of: from `ready` or `underway` there is an
        # agent-legal route back round (--status revisit, then submit), and on
        # settled work reopening is user-owned.
        raise agent_help.report_if(
            f"Cannot submit a task in status '{current}'; submit applies to "
            f"{' or '.join(_SUBMITTABLE_FROM)} tasks (spec-complete, awaiting "
            "approval).",
            "the task is settled",
            "take the agent-legal route (--status revisit, then submit), or "
            "drop the submit as moot",
            "reopening settled work is the user's decision",
        )
    if not (db.task_content(item_id).get("plan") or "").strip():
        # No TSV row: E-1993's plan gate postdates the inventory. NO-REPORT —
        # writing the plan is the work the agent is here to do, and the message
        # names the one call that attaches it.
        raise agent_help.no_report(
            f"Cannot submit {task_id_display(item_id)}: it has no plan. "
            f"{NOTHING_CHANGED}",
            f"Write the plan and attach it with endless task update "
            f"{task_id_display(item_id)} --plan-file <path>, which submits the "
            f"task by itself",
            text=(
                f"Cannot submit {task_id_display(item_id)}: it has no plan. What is "
                f"approved is the plan; a description only says what the task is.\n"
                f"  Attach one — it moves the task to submitted by itself:\n"
                f"      endless task update {task_id_display(item_id)} --plan-file <path>"
            ),
        )
    _refuse_unrated(
        item_id, "submit", effective,
        "Submitting proposes both ratings for the user to ratify at approve.",
    )

    _emit_ratings(item_id, changed)
    emit_event(
        kind="task.status_changed",
        entity_type="task",
        entity_id=str(item_id),
        payload={
            "old_status": current,
            "new_status": "submitted",
            "cascade": False,
        },
    )

    _emit_field_changes(
        item_id, row["title"],
        [("status", current, "submitted")]
        + [(a, row[a], v) for a, v in changed.items()],
    )


def approve_item(item_id: int, complexity: str | None = None,
                 risk: str | None = None, include_plan_items: bool = False,
                 becomes: str | None = None, assume_yes: bool = False):
    """Approve a `submitted` task → `ready` (a record of the user's review).

    Approval gates nothing: `_require_spawnable` (plan, open questions) is the
    whole spawn and claim gate, and it never reads status (E-2200). What
    approving changes is the board, where ⚑ approve becomes ▶ do.

    Approval being a human act stays a CONVENTION, not an enforced gate. It was
    enforced against `kind=background` sessions only, and E-2074 removed that
    kind along with background agents — leaving nothing the system can tell
    apart, since it cannot distinguish a human from an agent in a tmux pane.

    E-1813: approving RATIFIES the proposed ratings (ED-1538), so an unrated
    task is refused. `--complexity` / `--risk` supply or override a rating in
    the same call; the ratings approved are reported either way.

    E-2280: a task with plan items is approved only once every item is, as it
    stands — one at a time with `task plan approve`, or all of them in this
    call with `include_plan_items`. So ▶ do on the board always means its items
    are the ones the user agreed to.

    E-2664: approving a plan task also converts it to the do type it was
    planned as — `becomes` ratifies a different one — and then offers to send
    the planning session that type's handoff (`assume_yes` sends it unasked).
    """
    from endless.event_bridge import emit_event

    from endless import plan_items

    row = _read_for_rating(item_id)
    current = row["status"]
    is_plan_task = _is_plan_task(_task_type_slug(item_id))
    target_type = None
    if becomes and not is_plan_task:
        raise agent_help.no_report(
            f"--becomes applies only to a plan task; {task_id_display(item_id)} "
            f"is not one. {NOTHING_CHANGED}",
            "Drop --becomes and retry",
        )
    if is_plan_task:
        target_type = _require_plan_target(item_id, current, becomes)
    # E-2280: on a task already under way, approving is a re-approval of its
    # items: the baseline moves to the items as they are now — a redesign
    # accepted in one place — and the status stays.
    if current in ("ready", "underway", "revisit"):
        if not plan_items.readiness(item_id)["unapproved"]:
            click.echo(
                click.style("•", fg="cyan")
                + f" {task_id_display(item_id)} is {current}, and its plan items "
                "already match what was approved"
            )
            return
        plan_items.require_deliverable(item_id, "approved")
        if not include_plan_items:
            plan_items.require_items_approved(item_id, "re-approved")
        plan_items.baseline(item_id)
        click.echo(
            click.style("•", fg="cyan")
            + f" Re-approved the plan items of {task_id_display(item_id)}"
        )
        return
    if current != "submitted":
        # CONDITIONAL: from a pre-approval status the task can be submitted and
        # then approved as asked; past approval there is nothing to approve, and
        # saying so is the only honest answer to whoever asked for it.
        raise agent_help.report_if(
            f"Cannot approve a task in status '{current}'; approve applies to "
            "'submitted' tasks (spec-complete, awaiting approval). Have the "
            "agent submit it first.",
            "the task is already past approval (underway or settled)",
            "submit it first, then approve as instructed",
            "there is nothing left to approve on work already under way",
        )
    effective, changed = _resolve_ratings(row, complexity, risk)
    _refuse_unrated_approve(item_id, effective)
    plan_items.require_deliverable(item_id, "approved")
    if target_type is not None and not plan_items.readiness(item_id)["deliverables"]:
        # The plan task is still typed `plan` here, which need not be
        # itemized; the type it becomes must be, so it is judged as that.
        raise agent_help.no_report(
            f"{task_id_display(item_id)} becomes a {target_type} task, which needs "
            f"at least one deliverable plan item before it is approved. "
            f"{NOTHING_CHANGED}",
            f"Have the planning session add its items with endless task update "
            f"{task_id_display(item_id)} --items-file <file>, then retry",
        )
    if not include_plan_items:
        plan_items.require_items_approved(item_id, "approved")

    _, proj_name = _resolve_project(None)
    if target_type is not None:
        # The conversion first, so the move to `ready` is judged on the lane of
        # the type the task now is.
        emit_event(
            kind="task.fields_updated",
            entity_type="task",
            entity_id=str(item_id),
            payload={"fields": {"type": target_type, "becomes": None}},
        )
    _emit_ratings(item_id, changed)
    emit_event(
        kind="task.status_changed",
        entity_type="task",
        entity_id=str(item_id),
        payload={
            "old_status": current,
            "new_status": "ready",
            "cascade": False,
        },
    )

    if include_plan_items:
        plan_items.baseline(item_id)

    _emit_field_changes(
        item_id, row["title"],
        [("status", current, "ready")]
        + [(a, row[a], v) for a, v in changed.items()],
    )
    click.echo(
        click.style("•", fg="cyan") + " Ratified: "
        + ", ".join(f"{a} {effective[a]}" for a in ratings.AXES)
    )
    if target_type is not None:
        click.echo(
            click.style("•", fg="cyan")
            + f" Converted {task_id_display(item_id)} from a plan task to a "
            f"{target_type}"
        )
        _offer_do_handoff(item_id, row["title"], target_type, assume_yes)


def _require_plan_target(item_id: int, current: str, becomes: str | None) -> str:
    """The do type a plan task being approved converts to (E-2664).

    The user's `--becomes` wins over the proposal; with neither, approval is
    refused, because there is nothing to ratify. Only a submitted plan task —
    one whose plan is attached — is approved.
    """
    tid = task_id_display(item_id)
    if current != "submitted":
        raise agent_help.no_report(
            f"Cannot approve {tid}: it is a plan task at '{current}', and only a "
            f"submitted one — its plan attached — is approved. {NOTHING_CHANGED}",
            f"Have its planning session attach the plan and items: endless task "
            f"update {tid} --plan-file <path> --items-file <path> --becomes "
            f"<todo|bugfix>",
        )
    target = becomes or _becomes_slug(item_id)
    if not target:
        raise agent_help.no_report(
            f"Cannot approve {tid}: nobody has proposed the type this plan task "
            f"becomes. {NOTHING_CHANGED}",
            f"Name it: endless task approve {tid} --becomes "
            f"<{'|'.join(_plan_target_types())}>",
        )
    return target


def _planning_session(item_id: int) -> int | None:
    """The live session holding task `item_id`, most recent first.

    Named for E-2664's plan task; releases (E-2687) ask the same of a release.
    """
    rows = db.query(
        "SELECT id FROM sessions WHERE task_id = ? AND state != 'ended' "
        "ORDER BY id DESC LIMIT 1",
        (item_id,),
    )
    return rows[0]["id"] if rows else None


def _do_handoff_message(item_id: int, title: str, target_type: str) -> str:
    """What a converted plan task's session is sent: claim, then the handoff
    a session spawned on the do type would have been given (E-2664)."""
    tid = task_id_display(item_id)
    wt = _worktree_for_task(item_id)
    header = (
        f"**Your plan for {tid} is approved, and {tid} is now a {target_type} "
        f"task.** Planning is over; the work starts now. First claim it — the "
        f"task is `ready`, and claiming moves it to `underway`:\n\n"
        f"    endless task claim {tid} --db main\n\n"
        f"Then follow the {target_type} handoff below from here on.\n\n---\n\n"
    )
    return header + render_handoff(
        item_id, title,
        worktree_path=str(wt) if wt else None,
        branch=_branch_for_worktree(str(wt)) if wt else None,
        task_type=target_type,
    )


def send_to_session(session_id: int, message: str,
                    sender: str) -> tuple[bool, bool, str]:
    """Send live session `session_id` a message through the `claude -p` relay
    (`endless-go session-send`, internal/sessionmsg; E-2664).

    Returns (sent, queued, reason): `sent` when it was delivered or queued for
    delivery, `queued` when it waits for the session to be free, and `reason`
    in one line when it was not sent. Never raises on a failed send — every
    caller has already done the work the message reports.
    """
    import subprocess
    import tempfile
    from endless.event_bridge import _resolve_endless_go

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", prefix="endless-message-", delete=False,
    ) as f:
        f.write(message)
        path = f.name
    try:
        result = subprocess.run(
            [_resolve_endless_go(), *config.go_db_context_args(), "session-send",
             "--session", str(session_id), "--message-file", path,
             "--from", sender],
            capture_output=True, text=True,
        )
    finally:
        os.unlink(path)
    verdict = (result.stdout.strip().splitlines() or ["FAILED"])[-1]
    if result.returncode == 0:
        return True, verdict == "HELD", ""
    sid = session_id_display(session_id)
    reason = {"NOT_FOUND": f"no running agent was found in {sid}'s pane"}.get(
        verdict, (result.stderr.strip() or "the sender failed").splitlines()[-1])
    return False, False, reason


def _offer_do_handoff(item_id: int, title: str, target_type: str,
                      assume_yes: bool) -> None:
    """Send a converted plan task's session its new type's handoff (E-2664).

    Asks first unless `assume_yes`. Delivery is a throwaway `claude -p` that
    calls SendMessage (`endless-go session-send`, internal/sessionmsg). The
    approval already stands, so nothing here refuses: a session that cannot be
    reached, a declined send or a failed one each print the one step that
    gets the session going — telling it to claim, which prints the same
    handoff to it.
    """
    tid = task_id_display(item_id)
    fallback = (f"  Tell its session to run `endless task claim {tid} --db main`; "
                f"the claim prints the {target_type} handoff to it.")
    session_id = _planning_session(item_id)
    if session_id is None:
        click.echo(f"No running session holds {tid}, so no handoff was sent.")
        click.echo(f"  Resume its planning session: endless session goto {tid} --resume")
        click.echo(fallback)
        return
    sid = session_id_display(session_id)
    if not assume_yes and not click.confirm(
        f"Send the {target_type} handoff to {sid}, which planned {tid}?",
        default=True,
    ):
        click.echo("Not sent.")
        click.echo(fallback)
        return
    click.echo(f"Sending the {target_type} handoff to {sid}…")
    sent, queued, reason = send_to_session(
        session_id, _do_handoff_message(item_id, title, target_type),
        "endless-approve")
    if sent:
        note = " (queued; it arrives when the session is free)" if queued else ""
        click.echo(click.style("•", fg="cyan")
                   + f" Sent the {target_type} handoff to {sid}{note}.")
        return
    agent_help.warn.no_report(
        f"The {target_type} handoff was not sent to {sid}: {reason}.",
        f"Tell the session to run endless task claim {tid} --db main",
        text=f"The {target_type} handoff was not sent to {sid}: {reason}.\n{fallback}",
    )


def _in_claude_session() -> bool:
    """Is the process running this command the Claude session being bound?

    The one distinction `task claim`'s outcome turns on (E-2106). A Claude
    session running `endless task claim` through its Bash tool is already here;
    all it needs is its working directory moved, and starting a SECOND Claude
    for a task the first one is about to work would be absurd. Every other
    caller is a shell, and a shell cannot become the session — one has to be
    launched.

    Two ways to be that session, and both mean "this process", not "this
    process can name a session":

      - `CLAUDECODE=1`, which Claude Code sets in the environment of the
        commands it runs (the E-1455 env-vars-as-truth path).
      - `TMUX_PANE` is itself a live Claude pane — a subprocess deeper down the
        same pane, whose env may have been stripped along the way.

    Deliberately NOT included: `ENDLESS_SESSION_ID`. `esu` exports it into a
    plain SHELL, pointing at a Claude session in some other pane or window, so
    reading it as "I am that session" would hand a shell a `/cd` line it cannot
    run.
    """
    if os.environ.get("CLAUDECODE") == "1":
        return True
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return False
    from endless.session_cmd import _live_sessions
    try:
        live = _live_sessions(all_projects=True)
    except Exception:
        return False
    return any(c.get("pane_id") == pane for c in live)


def _require_tmux_for_claim(item_id: int) -> None:
    """Refuse a shell claim with nowhere to start a Claude session (E-2106).

    A shell cannot become the session, so claiming from one means starting
    Claude, and Claude is delivered in a window on Endless's task-session
    server (E-2240) — only there (E-2385): being inside some other tmux server
    is no substitute, so `$TMUX` is not consulted.

    That is the whole gate now. It used to also refuse a window holding more
    than one pane, because the launch exec'd over the pane the claim was typed
    in and then split the window around it — so it needed the window to itself,
    and destroyed the caller's shell when it got it. Opening a window of its
    own removes both, and with them the refusal: splitting a window nothing
    else is in disturbs nothing.

    Runs BEFORE the claim, so a refusal leaves no half-claimed task behind.

    Reached only when NO session resolved, so it never touches the case where a
    live Claude session in a sibling pane picks the task up (E-1242): that
    claim binds an existing session rather than starting one.
    """
    if tmux_cmd.tasks_server() is not None:
        return
    # CONDITIONAL on what the caller wants out of the claim, which this command
    # cannot see: working the task with no bound session is a retry away, but
    # only the user starts Endless, so a claim that genuinely needs a Claude
    # session stops here.
    raise agent_help.report_if(
        f"{tmux_cmd.NOT_RUNNING} Nothing was claimed: claiming E-{item_id} "
        f"from a shell starts Claude in a window on Endless's task-session "
        f"server.",
        "a Claude session is wanted for this task",
        f"retry with endless task claim E-{item_id} --unattended and work it "
        f"by hand",
        "only the user starts Endless",
        text=(
            f"{tmux_cmd.NOT_RUNNING}\n"
            "  Claiming from a shell starts Claude on the task, in a window on "
            "Endless's task-session server. Nothing was claimed.\n"
            "  Or claim with no session at all, to work it by hand:\n"
            f"      endless task claim E-{item_id} --unattended"
        ),
    )


def _launch_claude_for_claim(
    item_id: int, project_id: int, worktree: str,
) -> None:
    """Start a Claude session on a just-claimed task, from a shell (E-2106).

    `task claim` used to end by printing a menu, and both of its options were
    wrong: option 1 was `task spawn`, which `_check_prior_claim` refuses on any
    task that has ever been claimed — which a re-claim always has — and option 2
    spelled out `/cd`, `shell-init` and a worktree-switching helper
    `endless shell-init` has never defined. So the common outcome was a claimed
    task, a built worktree, and no route into it that worked. E-1428 retired
    that helper's name everywhere else it was still written down; `esu` is the
    one that exists.

    A shell cannot become the session, so this starts one — through the same
    `spawn-window` seam `task spawn` uses, which is what keeps it from being a
    second, parallel way to launch Claude. What it does NOT do is deliver
    spawn's handoff: that is the part that re-reads a task as if it were new,
    and picking work back UP is this task's whole subject. The launcher spells
    "a bare interactive claude" as an empty handoff file, so an empty one is
    what it gets.

    In a window of its own, so the shell the claim was typed in survives.
    This first took over the caller's pane instead — exec'ing Claude over the
    shell and splitting the window around it — which cost the user their shell
    and forced a refusal for any window holding another pane. Both were
    consequences of the exec, not requirements of the claim.

    The session→task binding is not written here, and cannot be: the session
    does not exist yet. `spawn-window` publishes `@endless_spawned_by` and
    `@endless_task_id` on the new window, and SessionStart's spawn-bind reads
    them once Claude is up — the same deferred bind every spawned session gets.
    """
    import tempfile

    from endless import event_bridge

    # Resolved to an absolute path: the Go launcher execs it via syscall.Exec,
    # which does no PATH lookup, and `_claude_binary()` may return a bare name.
    claude = shutil.which(_claude_binary()) or _claude_binary()

    handoff = tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", prefix="endless-claim-", delete=False,
    )
    handoff.close()
    window_name = tmux_window_name(item_id)
    subprocess.run([
        event_bridge._resolve_endless_go(), "spawn-window",
        "--claude-bin", claude,
        "--handoff-file", handoff.name,
        "--permission-mode", "auto",
        "--task-id", str(item_id),
        "--project-id", str(project_id),
        # Spawn's own fallback for a spawner that is not a Claude session: a
        # non-empty marker is what makes SessionStart take the spawn-bind path
        # rather than the cwd fallback.
        "--spawned-by", str(_current_endless_session_id() or f"pid-{os.getpid()}"),
        "--window-name", window_name,
        # Named for its task like a spawned session (E-2181), so it is
        # addressable as `e-NNNN` without a listing.
        "--name", claude_session_name(item_id),
        "--cwd", worktree,
    ], check=True)
    # Shaped like claim's other tails (E-1428): the sentence at two spaces,
    # the command alone at six, so what you paste is one whole line. It used to
    # be a column-zero bullet with the command trailing a label on the same
    # line, which made it the one outcome of the four that did not look like
    # the others.
    click.echo("")
    click.echo(
        f"  Started Claude on {task_id_display(item_id)} in window "
        + click.style(f"'{window_name}'", bold=True)
        + ". Switch to it:"
    )
    reach = tmux_cmd.reach_window_line(window_name)
    click.echo(f"      {reach or f'tmux select-window -t {window_name}'}")


def _current_session_task_id() -> int | None:
    """The active task id of the current Endless session, if any.

    Fills the spawn handoff's "Spawning session: E-NNNN" origin line (E-1469).
    Returns None when there is no resolvable current session or it has no
    active task.
    """
    eid = _current_endless_session_id()
    if eid is None:
        return None
    rows = db.query(
        "SELECT task_id FROM sessions WHERE id = ?",
        (eid,),
    )
    if not rows or rows[0]["task_id"] is None:
        return None
    return rows[0]["task_id"]


def _current_endless_session_id() -> int | None:
    """Best-effort lookup of the current Endless session id (int PK).

    Four-layer resolution:
      1. ENDLESS_SESSION_ID env var (digit form) — explicit caller override.
      2. CLAUDECODE=1 + CLAUDE_CODE_SESSION_ID (E-1455) — env-vars-as-truth
         for current-pane identification. The current process IS the Claude
         pane; identity is in-process. Resolves (and lazy-INSERTs on first-
         event-timing race) via Go's `session-query ensure-claude-id`.
      3. TMUX_PANE-matching live session — used by shell panes whose env
         doesn't carry CLAUDECODE but whose pane id matches a DB-known
         Claude pane.
      4. Sibling Claude pane in the same tmux window, when there is
         EXACTLY ONE such sibling. Lets a shell pane in a Claude-using
         window transparently attribute commands to its sibling Claude
         session (E-1294, follow-up to E-1287). On 0 or 2+ sibling
         matches, returns None.

    For the n>1 case, callers that emit events should use
    `_resolve_session_id_with_prompt()` instead — it surfaces a list of
    candidate sessions and asks the user to pick. This entry point
    stays heuristic-free so background / non-interactive code paths
    can ask "is there an obvious session?" without ever prompting.

    Returns None when none of the layers resolve. Callers must treat
    None as "no current session".
    """
    env_id = os.environ.get("ENDLESS_SESSION_ID")
    if env_id and env_id.isdigit():
        return int(env_id)

    # Layer 2 (E-1455): env-vars-as-truth for current-pane Claude identity.
    # Avoids the first-event-timing race where the resolver runs before
    # the hook has registered the pane in the DB.
    if os.environ.get("CLAUDECODE") == "1":
        claude_session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
        if claude_session_id:
            eid = _ensure_claude_session_id(claude_session_id)
            if eid is not None:
                return eid

    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return None
    from endless.session_cmd import _live_sessions
    live = _live_sessions(all_projects=True)
    for c in live:
        if c.get("pane_id") == pane:
            eid = c.get("endless_session_id")
            if isinstance(eid, int):
                return eid

    # Sibling shell pane (no CLAUDECODE env): read the Claude session UUID
    # the sibling Claude session's hook published to the tmux window
    # (@endless_session_uuid, E-1585) and resolve/populate it in the active
    # DB context (the sandbox under --db sandbox). Unambiguous — one UUID per
    # window — so it runs before the heuristic n==1 sibling-DB lookup. process=""
    # so this shell's own pane is not recorded as the Claude session's process.
    window_uuid = _tmux_window_session_uuid()
    if window_uuid:
        eid = _ensure_claude_session_id(window_uuid, process="")
        if eid is not None:
            return eid

    # Pane-direct didn't match — try sibling Claude pane in the same
    # tmux window. Single-match only; 0 or 2+ falls through to None.
    sibling_eid, n = _find_sibling_claude_session()
    if n == 1 and sibling_eid is not None:
        return sibling_eid
    return None


def _tmux_window_session_uuid() -> str | None:
    """Read @endless_session_uuid from the current tmux window (E-1585).

    The sibling Claude session's hook publishes its CLAUDE_CODE_SESSION_ID
    to the window via this option; any pane in the window (including a plain
    shell with no Claude env) can read it. Returns the UUID string, or None
    when not in tmux or the option is unset/empty.
    """
    import subprocess

    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return None
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane,
             "#{@endless_session_uuid}"],
            capture_output=True, text=True, timeout=5,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    uuid = result.stdout.strip()
    return uuid or None


def _ensure_claude_session_id(
    claude_session_id: str, process: str | None = None
) -> int | None:
    """Resolve sessions.id for the env-identified Claude session (E-1455).

    Shells out to `endless-go session-query ensure-claude-id`, which
    composes TouchSession (idempotent INSERT-or-UPSERT with collision
    invalidation) and a follow-up id lookup. Lazy-creates the row when
    no hook event has fired yet — the first-event-timing race the env-
    var path exists to solve. Subsequent hook events upsert the same row
    idempotently, so this path produces the same row the hook would.

    `process` is the tmux pane to record for the session row. When None
    (the E-1455 env-vars-as-truth caller), the current pane is used —
    correct there because the calling process IS the Claude pane. The
    E-1585 window-option caller is a *sibling shell*, so it passes ""
    to avoid recording its own pane as the Claude session's process
    (which TouchSession's collision invalidation would then hijack); the
    row is resolved purely by UUID.

    Returns the integer id on success; None on any failure (caller falls
    through to the remaining resolver layers).
    """
    import subprocess
    from endless import config
    from endless.event_bridge import _resolve_endless_go
    from endless.session_cmd import _project_root_for_cwd

    try:
        project_root = _project_root_for_cwd()
    except Exception:
        return None
    pane = process if process is not None else os.environ.get("TMUX_PANE", "")

    # Resolve the binary the same way every other DB-opening shellout does
    # (E-1510), rather than taking whatever `endless-go` PATH happens to offer.
    # Under --db sandbox the global binary's embedded enums are a DIFFERENT
    # baseline from the sandbox DB's, and the fail-closed integrity check turns
    # that mismatch into a hard error — which this function then swallows as
    # "no session", silently disabling everything downstream of session
    # resolution. E-1901 hit exactly that: the relay checkpoint could never arm
    # in a self-dev worktree because the stale global refused the sandbox DB.
    try:
        go_bin = _resolve_endless_go()
    except Exception:
        return None

    args = [
        go_bin, *config.go_db_context_args(),
        "session-query", "ensure-claude-id",
        "--session-id", claude_session_id,
        "--project-root", str(project_root),
    ]
    if pane:
        args += ["--process", pane]

    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=5)
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    text = result.stdout.strip()
    if not text.isdigit():
        return None
    return int(text)


def _list_sibling_claude_session_eids() -> list[int]:
    """Return the live Endless session ids in sibling tmux panes
    (same window as TMUX_PANE).

    Returns [] when not in tmux, when there are no sibling panes, or
    when no sibling pane has a live companion file. This is the
    candidate set that `_resolve_session_id_with_prompt` validates the
    user's prompt input against.
    """
    from endless.session_cmd import _live_sessions, _tmux_window_pane_ids
    pane_ids = _tmux_window_pane_ids()
    if not pane_ids:
        return []
    my_pane = os.environ.get("TMUX_PANE")
    sibling_panes = {p for p in pane_ids if p != my_pane}
    if not sibling_panes:
        return []
    live = _live_sessions(all_projects=True)
    return [
        c["endless_session_id"] for c in live
        if c.get("pane_id") in sibling_panes
        and isinstance(c.get("endless_session_id"), int)
    ]


def _find_sibling_claude_session() -> tuple[int | None, int]:
    """Find a live Claude session in a sibling tmux pane (same window).

    Cross-pane lookup only — a pane cannot read another pane's process env,
    so DB query is the right (and only) mechanism here. The current pane's
    own identity short-circuits in `_current_endless_session_id` via the
    CLAUDECODE/CLAUDE_CODE_SESSION_ID env vars (E-1455) before this
    sibling search runs. Precedence: same-pane → env vars; cross-pane → DB.

    Returns (session_eid, num_matches):
      - (None, 0) — no sibling Claude session (or not in tmux)
      - (eid, 1)  — exactly one match; bind to that session
      - (None, n) — n>1 matches; ambiguous (heuristic resolution refused)
    """
    eids = _list_sibling_claude_session_eids()
    if not eids:
        return None, 0
    if len(eids) > 1:
        return None, len(eids)
    return eids[0], 1


# Per-process cache so a single command that emits multiple events only
# prompts the user once. Reset between tests via the
# `_reset_session_choice_cache` helper at the bottom of this module.
_session_choice_cache: int | None = None


def _resolve_session_id_with_prompt(
    *,
    project_name: str | None = None,
    prompt_verb: str | None = None,
) -> int | None:
    """Resolve the current Endless session id, prompting on ambiguity.

    Layered like `_current_endless_session_id`:
      1. ENDLESS_SESSION_ID env var.
      2. TMUX_PANE-direct companion match.
      3. Single sibling Claude pane → auto-pick.

    If those fail AND there are n>1 sibling Claude panes alive in the
    current tmux window:
      - On a tty: display `endless session list --project <project>`
        and prompt for a session ID. The input is validated against
        the live sibling-pane candidate set.
      - On non-tty: refuse (CONDITIONAL). Claude-spawned
        commands inherit `ENDLESS_SESSION_ID` and never reach this
        branch; only humans running interactive commands from a shell
        pane do. Errors loudly so a misfire is recognizable.

    The chosen id is cached at module scope for the lifetime of the
    process; subsequent calls return it without re-prompting. Tests
    reset the cache via `_reset_session_choice_cache()`.

    `prompt_verb` shapes the question — e.g. "claimed for" yields
    "Which session should this be claimed for? [ID]:". When None,
    falls back to "associated with".
    """
    global _session_choice_cache
    if _session_choice_cache is not None:
        return _session_choice_cache

    eid = _current_endless_session_id()
    if eid is not None:
        _session_choice_cache = eid
        return eid

    candidate_eids = _list_sibling_claude_session_eids()
    if len(candidate_eids) <= 1:
        # 0 candidates: no fallback possible. 1 candidate: already auto-
        # picked above (layer 3) — only reachable if that path returned
        # None for some other reason (defensive).
        return None

    import sys
    n = len(candidate_eids)
    if not sys.stdin.isatty():
        # CONDITIONAL on something only the caller knows: an agent that knows
        # which session the action belongs to names it and retries; one that
        # does not must not pick, because attributing the action to the wrong
        # session is a record nobody can correct afterwards.
        raise agent_help.report_if(
            f"{n} live Claude sessions in this tmux window and stdin is not a "
            f"tty, so the session id could not be resolved. Nothing was "
            f"recorded.",
            "it is not known which of them the action belongs to",
            "retry with ENDLESS_SESSION_ID=<id>, or with --no-session",
            "attributing the action to a session is the user's call",
            text=(
                f"There are {n} live Claude sessions in this tmux window "
                f"and stdin is not a tty, so the session id cannot be "
                f"resolved interactively.\n"
                f"Set ENDLESS_SESSION_ID=<id> for this command, or run it "
                f"interactively to choose."
            ),
        )

    from endless.session_cmd import list_sessions
    click.echo("There are multiple Claude sessions in this tmux window:")
    click.echo("")
    # This is a disambiguation prompt over a candidate set the resolver already
    # settled, so the listing must show EVERY candidate — a filtered-out row the
    # user is still allowed to type reads as a bug in the prompt. Hence both
    # widenings (E-1914): all_projects when unnamed, so candidates outside cwd's
    # project are not dropped (and so the current-project default cannot raise
    # when cwd is not in a registered project), and show_all, so a candidate that
    # is hidden, empty, or has not claimed a task still appears.
    list_sessions(project_name=project_name, all_projects=not project_name,
                  show_all=True)
    click.echo("")
    verb = prompt_verb or "associated with"
    question = f"Which session should this be {verb}? [ID]"
    candidate_set = set(candidate_eids)
    while True:
        choice = click.prompt(question, type=int)
        if choice in candidate_set:
            _session_choice_cache = choice
            return choice
        click.echo(
            f"Session {choice} is not in this window's candidate set "
            f"({sorted(candidate_set)}). Try again."
        )


def _reset_session_choice_cache() -> None:
    """Test helper: clear the per-process session-choice cache."""
    global _session_choice_cache
    _session_choice_cache = None


def _check_task_ownership(item_id: int, current_eid: int | None) -> bool:
    """Resolve the live claim state of `item_id` from `current_eid`'s view.

    Returns True if `current_eid` already claimed the task (caller short-
    circuits with an "already active" notice). Returns False if the task
    is free (or only stale sessions hold it). Refuses (REPORT) if a
    *different* live session has claimed the task.
    """
    # E-1807's ghost owner (a session that died without firing SessionEnd,
    # leaving a non-ended row on a now-dead pane) is handled by `_live_sessions`
    # below, which as of E-1898 omits any session whose pane was observably
    # absent. No reaper runs first: nothing is written to make the task free,
    # the ghost simply is not reported as live. A session whose tmux server
    # could not be reached is reported as `unknown` and DOES still hold the
    # task — unprovable is not the same as gone — and is refused with routes
    # that can reach it (E-2300). One whose server is provably gone (its
    # recorded socket answers as another server, or refuses) reads `dead` and
    # is omitted like a ghost.
    from endless.session_cmd import _live_sessions

    rows = db.query(
        "SELECT id AS eid FROM sessions "
        f"WHERE task_id = ? AND state IN ({session_states.sql_list('live')})",
        (item_id,),
    )
    if not rows:
        return False

    owned_by_current = current_eid is not None and any(
        r["eid"] == current_eid for r in rows
    )
    candidate_eids = [r["eid"] for r in rows if r["eid"] != current_eid]
    if not candidate_eids:
        return owned_by_current

    # Every project's (E-2358): the owner may be recorded under the project it
    # started in rather than this task's, and a lookup by task id is global.
    live = _live_sessions(all_projects=True)
    live_by_eid = {
        c["endless_session_id"]: c
        for c in live
        if isinstance(c.get("endless_session_id"), int)
    }

    for eid in candidate_eids:
        comp = live_by_eid.get(eid)
        if comp is None:
            continue
        if comp.get("liveness") == "unknown":
            raise _unreachable_owner_refusal(item_id, eid, comp)
        pane = comp.get("pane_id") or "?"
        # REPORT: both routes out are the user's. An agent cannot switch tmux
        # panes, and it cannot make another live session let go of a task —
        # `sessions.task_id` is write-once, so there is no release to run.
        raise agent_help.report(
            f"E-{item_id} is already active in session {eid} (tmux pane "
            f"{pane}). {NOTHING_CHANGED}",
            "whether to continue the work in the live session that claimed it or end "
            "that session",
            text=(
                f"E-{item_id} is already active in session {eid} "
                f"(tmux pane {pane}). Switch to it:\n"
                f"    endless session goto E-{item_id}"
            ),
        )

    return owned_by_current


def _unreachable_owner_refusal(item_id: int, eid: int, comp: dict):
    """The refusal for a task held by a session whose tmux server cannot be
    reached (E-2300).

    That session is not provably gone, so it still holds the task — but "switch
    to that session" names a pane nobody can reach. The routes are the ones that
    can work: bring its Endless server back when that is what is down, then
    resume the session to continue it — or, when it is not coming back, end it
    with `session end` (E-2394). Ending it does not free the task (E-2418): a
    task is continued only from its earlier session, and once that session is
    ended `session goto E-N --resume` reopens it in a window of its own.
    """
    routes = []
    if comp.get("endless_server_down"):
        routes.append("endless start")
    routes.append(f"endless session resume ES-{eid}")
    listed = "\n".join(f"    {r}" for r in routes)
    return agent_help.report(
        f"E-{item_id} is held by session ES-{eid}, whose tmux server cannot be "
        f"reached. {NOTHING_CHANGED}",
        "whether to bring that session back and continue the work in it, or "
        "end it and resume it in a new window",
        text=(
            f"E-{item_id} is held by session ES-{eid}, whose tmux server "
            f"cannot be reached.\n"
            f"To continue the work in that session:\n{listed}\n"
            f"Or, if its tmux server is gone for good, end it and resume it "
            f"in a new window:\n"
            f"    endless session end ES-{eid}\n"
            f"    endless session goto E-{item_id} --resume"
        ),
    )


# E-1891: `settled` — the work is over one way or another, reported or
# abandoned.
#
# E-2093 renamed this from `_CLAIM_REQUIRES_FORCE`. It no longer names a flag,
# because no flag clears it any more: re-claiming settled work goes through an
# explicit status transition, and `--force` is deprecated rather than being the
# answer. See `_settled_reopen_route`.
_CLAIM_REFUSED_STATUSES: frozenset[str] = frozenset(statuses.get("settled"))


def _settled_reopen_route(item_id: int, current_status: str) -> str:
    """The `task update --status` call that reopens a settled task, as typed.

    E-2093 removed `--force`'s settled-status demotion from `claim` and
    `spawn`. What replaces it is not another flag: it is saying what you are
    doing. `task update --status <s>` leaves an auditable transition on the
    task; a demotion riding a flag on an unrelated verb leaves nothing.

    The status has to be one the task can actually REACH, because a refusal
    that names a command the next call rejects is the defect this task exists
    to remove. Two routes, split on the `reported` group:

      - reported work (`unverified`/`unlanded`/`landed`/`unreviewed`/`confirmed`/`assumed`/
        `completed`) reopens to `revisit` — "needs re-evaluation before it can
        proceed", which is exactly what reopening means.
      - `declined`/`obsolete` were never reported; the lifecycle reverses them to
        `unplanned` ("user reconsiders"), and has no edge to `revisit` at all.

    Both land in `claim-promotes`, so the ordinary claim that follows works.
    """
    target = "revisit" if statuses.has("reported", current_status) else "unplanned"
    return f"endless task update E-{item_id} --status {target}"


def _warn_force_deprecated(verb: str, item_id: int, current_status: str) -> None:
    """Announce that `--force` is on its way out, and name what replaces it.

    E-2093. `--force` spelled two unrelated decisions on `claim` — demote a
    settled task, and claim with no Claude session to bind — and only the first
    was documented. One flag, two decisions, one of them invisible, is why it
    got reached for as the answer to "I cannot write", which is neither of
    them. `spawn --force` spelled only the first, so two verbs also disagreed
    about what the flag meant.

    Both halves are now named separately: `--unattended` for the session half,
    and an explicit status transition for the settled half. This release the
    flag still does what it did, so nobody's script breaks mid-cycle; the next
    one deletes it. It does NOT survive as an alias for either half — an alias
    that still spells two decisions is the defect.

    It takes `current_status` because the reopen route it prints is only a
    route from a settled status, and only to the status the lifecycle has an
    edge for. A deprecation notice that hands you a command your next call
    refuses is the same defect this task exists to remove, one layer out.

    stderr, not an exception: the point of the deprecation window is that the
    command still runs.
    """
    lines = [
        f"warning: `endless task {verb} --force` is deprecated and will be removed.",
    ]
    if verb == "claim":
        lines.append(
            "  Claiming with no Claude session to bind is now `--unattended`."
        )
    if current_status in _CLAIM_REFUSED_STATUSES:
        lines.append(
            f"  Re-{verb}ing settled work now means reopening it first, "
            f"then {verb}ing normally:"
        )
        lines.append(f"      {_settled_reopen_route(item_id, current_status)}")
        lines.append(f"      endless task {verb} E-{item_id}")
    else:
        lines.append(
            "  Its settled-status demotion is going away with no replacement "
            "flag; reopen a settled task explicitly instead."
        )
    # A WARNING, not a refusal: the command ran. NO-REPORT because the action
    # the notice asks for is the agent's own — stop writing `--force` on the
    # next call — and a deprecation window is not news a user has to be handed
    # mid-session. The styled text is passed through untouched, so what a person
    # reads on stderr is the same yellow block it has always been.
    agent_help.warn.no_report(
        f"`endless task {verb} --force` is deprecated and will be removed; the "
        f"command proceeded.",
        "Stop passing --force (use --unattended, or the explicit reopen route) "
        "on future calls",
        text=click.style("\n".join(lines), fg="yellow"),
    )


# E-1555: statuses a task can be reopened from. `declined`/`obsolete` carry an
# explicit "we chose not to do this" decision — reversing them is an
# intentional act that should use `task update --status` and `--reason`,
# not a generic reopen. `unverified` is not terminal: it's "implementation done,
# trust pending" — reopening it would discard pending verification rather
# than reactivate completed work.
_REOPENABLE_TERMINAL_STATUSES: frozenset[str] = frozenset(statuses.get("reopenable"))


def _task_claimants(item_id: int) -> list[dict]:
    """Every session that ever claimed `item_id`, most recently active first.

    Reads `sessions.task_id`, which per ED-1560 is write-once — set at claim,
    never cleared, never repointed — and so is the DURABLE record of who claimed
    the task. Deliberately unfiltered by `state`: an `ended` session is the whole
    point, because the session that worked a task is almost never still live by
    the time someone tries to spawn onto it again. The column carries no UNIQUE
    constraint, so several sessions may share a value and all of them are
    returned.

    NOT `session_tasks`. That table records INVOLVEMENT — how a task first
    entered a session's scope — so a session that merely read the task is in it
    and a session that bound a task reads `bound`, not `claimed`. Involvement is
    not ownership and cannot stand in for it.

    Ordered to match monitor.resumeByTask (`ORDER BY last_activity DESC`), which
    is what `session goto <task> --resume` resolves through, so the session this
    refusal names is the session that command lands in.
    """
    return db.query(
        "SELECT id AS eid FROM sessions WHERE task_id = ? "
        "ORDER BY last_activity DESC, id DESC",
        (item_id,),
    )


def _resume_holder_lines(
    item_id: int, current_status: str, claimants: list[dict], held: str,
) -> list[str]:
    """The route back to a task's earlier session, for a refusal to print.

    `held` completes "E-N <held>. Pick the work back up there:". Shared by
    spawn's `_check_prior_claim` and claim/bind's `_check_other_holder`, which
    name the same session and the same command for the same reason.
    """
    task_ref = task_id_display(item_id)
    # `--revisit` / `--no-revisit` are E-1968's flags on `session goto`, and they
    # are accepted only when the task is settled. Rendering them unconditionally
    # would teach a flag the very next command rejects. Reached with a settled
    # status only via the deprecated `--force`, which skips the settled-status
    # gate above but not this one, and by `task bind`, which binds settled work.
    settled = current_status in _REOPENABLE_TERMINAL_STATUSES
    revisit = " --revisit" if settled else ""

    lines = [
        f"{task_ref} {held}. Pick the work back up there:",
        f"    endless session goto {task_ref} --resume{revisit}",
    ]
    if settled:
        lines.append(
            "  (--no-revisit instead, to read it back without reopening "
            "the task.)"
        )
    if len(claimants) > 1:
        others = ", ".join(
            session_id_display(c["eid"]) for c in claimants[1:]
        )
        lines.append(f"  Earlier claimants: {others}")
    return lines


def _check_other_holder(
    item_id: int, current_status: str, self_eid: int | None, verb: str,
) -> None:
    """Refuse a claim or bind of a task another session holds or held (E-2418).

    A task is continued only from the session that held it before: its
    transcript is where the reasoning is. `_check_prior_claim` enforces this for
    spawn and prime; this is the same test for `task claim` and `task bind`,
    with one difference — the caller's own session is not "another" one, so a
    session claiming or binding its own task again (E-1994's primed session,
    whose claim is what starts its task) passes.

    Present or ended makes no difference. For a present holder `goto --resume`
    is a plain goto, so the one command serves both.

    A clean transcript is the user's explicit `--new-transcript`. It is the
    human's remedy only, as in `_require_transcript`: an agent handed it takes
    it, which spends the earlier session's reasoning on the user's behalf.
    """
    claimants = [c for c in _task_claimants(item_id) if c["eid"] != self_eid]
    if not claimants:
        return

    most_recent = session_id_display(claimants[0]["eid"])
    task_ref = task_id_display(item_id)
    nothing = "Nothing was claimed." if verb == "claim" else "Nothing was bound."

    lines = _resume_holder_lines(
        item_id, current_status, claimants, f"is held by session {most_recent}",
    )
    lines.append("")
    lines.append(
        f"A task is continued only from its earlier session; {verb}ing it here "
        f"would start over without {most_recent}'s reasoning."
    )
    # REPORT: the route out switches the user's tmux focus, and the alternative
    # — giving up on that transcript — is theirs alone.
    raise agent_help.report(
        f"{task_ref} is held by session {most_recent}"
        + (f" (and {len(claimants) - 1} earlier)" if len(claimants) > 1 else "")
        + f"; a task is continued only from its earlier session. {nothing}",
        f"whether to continue the work in {most_recent} with `endless session "
        f"goto {task_ref} --resume`, which switches the user's tmux focus",
        text="\n".join(lines),
        human_remedy=(
            f"\n  To start over with a fresh transcript instead:\n"
            f"      endless session goto {task_ref} --resume --new-transcript"
        ),
    )


def _check_prior_claim(item_id: int, current_status: str) -> None:
    """Refuse a spawn onto a task some session already claimed (E-1967).

    The companion to `_check_task_ownership`, which runs first and covers the
    narrower case: a session holding the task RIGHT NOW. This one covers the case
    that missed, which is the defect — the prior session is usually `ended`, so
    the live check saw a free task and let a second session start over without
    the first one's reasoning.

    There is no escape hatch and none left to offer: `--force` governed the
    status demotion, not this, and E-2093 deprecated it outright; `--new-session`
    was dropped by E-1968; and `task release` is disabled, so a claim is not
    something anyone can undo. Working a task a prior session claimed means
    resuming that session.

    No exclusion for the spawning session, matching `_check_task_ownership`'s
    `current_eid=None`: spawn never claims ownership for the spawner. Under
    ED-1560 a session holds one task for its lifetime, so a session spawning onto
    a DIFFERENT task cannot itself be the target's claimant. Re-claiming your own
    task is legitimate, but that belongs to `claim`, not here.
    """
    claimants = _task_claimants(item_id)
    if not claimants:
        return

    most_recent = session_id_display(claimants[0]["eid"])
    task_ref = task_id_display(item_id)

    lines = _resume_holder_lines(
        item_id, current_status, claimants, f"was claimed by session {most_recent}",
    )
    lines.append("")
    lines.append(
        f"Spawning a second session on it would start over without "
        f"{most_recent}'s reasoning, which is only in that session."
    )
    # REPORT: there is no escape hatch left to offer, and the one route out —
    # `session goto --resume` — switches the USER's tmux focus to a relaunched
    # window. `--revisit` on top of it reopens settled work, which is a
    # user-owned edge. Neither is something an agent performs on its own.
    raise agent_help.report(
        f"{task_ref} was claimed by session {most_recent}"
        + (f" (and {len(claimants) - 1} earlier)" if len(claimants) > 1 else "")
        + f". Nothing was spawned.",
        "whether to resume the prior session, which switches the user's tmux "
        "focus and, on settled work, reopens the task",
        text="\n".join(lines),
    )


# The statuses that mean "nobody has decided this task is spec-complete yet" —
# the ones from which attaching a plan promotes to `submitted`. The promotion
# itself lives in the Go executor; this reads the same group the executor's
# `isPreJudgmentStatus` reads (E-1891), so it can no longer be a mirror that
# drifts — `--keep-status` needs to know whether the promotion is about to fire.
_PRE_JUDGMENT_STATUSES: frozenset[str] = frozenset(statuses.get("pre-judgment"))


def _perform_claim_work(
    item_id: int,
    title: str | None,
    current_status: str,
    target_session: int | None,
    proj_name: str | None = None,
    project_root: Path | None = None,
    unattended: bool = False,
    name_project: bool = False,
):
    """Emit claim events, print status/binding/worktree lines, create the worktree.

    Returns (wt_path, created). Caller has already validated the
    done-ish-status gate and the already-claimed refusal — this helper only
    does the mutation half of a claim.

    target_session=None is the spawn pre-claim case (Claude not yet
    started); skips the task.claimed event entirely. SessionStart's
    spawn-marker auto-bind records the binding once Claude is up.

    `unattended` (E-2093) says target_session is None because there is no
    session to name — `task claim --unattended`, for manual work or cron, and
    (E-2106) a claim from a shell, whose session is about to be launched and so
    does not exist yet — rather than because the binding is merely deferred
    (spawn's pre-claim, where the spawner's own session is the right actor).
    The distinction matters at the event layer: `actor_kind="cli"` requires a
    resolvable session and refuses without one, which is why the old
    `claim --force`-with-no-session path was unreachable except by accident —
    it got past claim's own gate and then died inside `emit_event` with a
    message about a pane. A claim that deliberately has no session IS the
    `system` actor by that field's own definition ("cron / one-shot tools; no
    session expected"), so it says so.

    That is NOT this flag quietly doing the global `--no-session`'s job.
    `--no-session` downgrades attribution for EVERY event of an invocation,
    including ones that do have a session to name. This names the actor
    correctly for the one claim that genuinely has none.

    `project_root` defaults to the main checkout of the project that owns the
    task, never the cwd's (E-2216): claiming a task from another project's
    checkout must create its worktree in its own repo. `session resume`'s
    task-less auto-claim (E-1918) passes it explicitly, and so does `task
    spawn` (E-2405), whose `name_project` then prints the project above the
    worktree when it is not cwd's.
    """
    from endless.event_bridge import emit_event
    from endless.worktree_cmd import create_task_worktree, _project_root

    # E-1401: pass the resolved session explicitly so emit_event doesn't
    # re-resolve via _current_endless_session_id (which would race the
    # binding we just established, or fail outright when called from a
    # plain shell during spawn pre-claim).
    session_id_arg = str(target_session) if target_session is not None else None
    actor_kind = "system" if unattended and target_session is None else "cli"

    # E-1500: secure the worktree FIRST. If creation refuses (orphan branch
    # carrying real work, a DB/file plan mismatch, an undeletable branch),
    # the task's status is left untouched rather than stranded underway.
    if project_root is None:
        project_root = _main_root_for_task(item_id) or _project_root()
    wt_path, created = create_task_worktree(item_id, project_root)

    rows: list[tuple[str, str]] = (
        _foreign_project_rows(proj_name) if name_project else []
    )

    if current_status != "underway":
        emit_event(
            kind="task.status_changed",
            entity_type="task",
            entity_id=str(item_id),
            payload={
                "old_status": current_status,
                "new_status": "underway",
            },
            actor_kind=actor_kind,
            session_id=session_id_arg,
        )
        rows.append(("Status", f"{current_status} -> underway"))

    if target_session is not None:
        emit_event(
            kind="task.claimed",
            entity_type="task",
            entity_id=str(item_id),
            payload={"session_id": target_session},
            session_id=str(target_session),
        )
        # No "bound to session N" row (E-1428). It printed a BARE INTEGER in an
        # id space that renders as ES-N everywhere else, above the two lines
        # anyone acts on, and on the dominant path — a Claude session claiming
        # its own task — it restated the caller's own identity. The one path
        # where the binding IS news, a shell that bound a sibling in another
        # pane, names the session in the `session goto ES-N` line below.

    rows.append((
        "Git worktree",
        config.tilde(wt_path) + ("" if created else "  (already existed)"),
    ))

    click.echo(f"Updated {_task_label(item_id, title)}:")
    click.echo("")
    _echo_labeled_rows(rows)

    # Best-effort post-claim sweep of stale landed worktrees (E-1337).
    try:
        from endless.worktree_cmd import _reap_stale_worktrees
        _reap_stale_worktrees(project_root)
    except Exception:
        pass

    return wt_path, created


def create_claimed_task_for_session(
    *,
    title: str,
    description: str,
    project_name: str,
    project_root: Path,
    session_id: int,
    context: str | None = None,
) -> tuple[int, Path]:
    """Create a task already claimed by `session_id`, and give it a worktree.

    The container `session resume` mints for a session that never claimed a task
    (E-1918). Created straight at `underway` and bound in one step, skipping
    the plan gate deliberately: a human ran `session resume`, so the intent
    that gate exists to capture was already expressed interactively.

    `force=True` on the add is about the title, not the gates: the title is a
    fixed placeholder that does not open with a registered verb, and letting it
    fall through to the haiku verb-check would put a network call on the resume
    path (and mint a bogus verb if it answered YES).

    Returns (task_id, worktree_path).
    """
    item_id = add_item(
        title,
        description=description,
        context=context,
        project_name=project_name,
        status="underway",
        force=True,
    )
    wt_path, _ = _perform_claim_work(
        item_id=item_id,
        title=title,
        current_status="underway",
        target_session=session_id,
        project_root=project_root,
    )
    return item_id, wt_path


def _open_questions(item_id: int) -> list[dict]:
    """The task's `open` questions (E-2176), oldest first, read through Go."""
    from endless import provenance, question_cmd
    return provenance.rows_of(question_cmd._go(["task-questions", "--id", str(item_id)]))


def _open_questions_for_show(item_id: int) -> list[dict]:
    """`_open_questions` for a read-only render: a read that cannot answer
    (an endless-go too old to know the verb) shows nothing rather than failing
    the whole `task show`. The claim gate reads `_open_questions` directly and
    stays fail-closed."""
    try:
        return _open_questions(item_id)
    except click.ClickException:
        return []


# E-1994: the task types whose deliverable is findings rather than code, for
# which the framing in the `context` slot is enough to start from. A brainstorm
# is requester-led — the session is meant to draw the plan out of the person,
# not to arrive with one — and research is an investigation whose shape is its
# result. A todo or bugfix still needs a plan: its framing describes what is
# wanted, not how it will be built.
#
# E-2301: an epic too. It is framed by its objective and strategy, not by a
# plan; until E-2254 adds those fields and gates on them, its context stands in.
#
# E-2664: the framing is a BRIEF for every type but epic — what is asked for,
# written by whoever files the task — and a plan task joins them, since its
# deliverable is the plan itself. Context is background again and no longer
# starts a research or brainstorm task.
#
# E-2323: framing suffices for exactly the collaborative types — worked in
# discussion with the user rather than from a plan — and each type declares the
# slot that frames it, so neither is a list of names here.
def _framing_suffices(task_type: str | None) -> bool:
    return task_types.has("interaction", "collaborative", task_type)


def _framing_field(task_type: str | None) -> str:
    """The content slot whose text frames a task of this type (E-2664)."""
    if not task_type or task_type not in task_types.TASK_TYPES:
        return "context"
    return task_types.get("framing_field", task_type)


def _has_sufficient_framing(task_type: str | None, content: dict) -> bool:
    """Whether a task with no plan is still startable on its framing (E-1994)."""
    return (
        _framing_suffices(task_type)
        and bool((content.get(_framing_field(task_type)) or "").strip())
    )


def _task_type_slug(item_id: int) -> str:
    rows = db.query(
        "SELECT COALESCE(tt.slug, '') AS slug FROM live_tasks t "
        "LEFT JOIN task_types tt ON tt.id = t.type_id WHERE t.id = ?",
        (item_id,),
    )
    return rows[0]["slug"] if rows else ""


def _require_not_plan_task(item_id: int, verb: str) -> None:
    """Refuse to claim or prime a plan task (E-2664). NO-REPORT.

    A plan task is planned before it is started: claiming one would start work
    with no plan, and on a type that cannot finish. Approving its plan converts
    it to its do type, which its planning session then claims. Priming is the
    other way to start a session ahead of the work, and spawning a plan task
    already does that.
    """
    if not _is_plan_task(_task_type_slug(item_id)):
        return
    tid = task_id_display(item_id)
    if verb == "claim":
        raise agent_help.no_report(
            f"Cannot claim {tid}: it is a plan task, which is planned before it "
            f"is started. {NOTHING_CHANGED}",
            f"Attach its plan and items with --becomes and ratings, and have the "
            f"user approve it (endless task approve {tid}), which converts it; "
            f"then claim it",
        )
    raise agent_help.no_report(
        f"Cannot {verb} {tid}: it is a plan task. {NOTHING_CHANGED}",
        f"Spawn it instead — its session plans it with the user: "
        f"endless task spawn {tid}",
    )


def _unfinished_predecessors(item_id: int) -> list[dict]:
    """Every task linked as preceding this one whose status is not terminal.

    E-2270. Read through `get_all_relations` — the query `show_relations`
    renders — so the refusal and the relations view cannot disagree about what
    the links are. Each row is {id, title, status}, id-ascending.
    """
    rows = get_all_relations(item_id).get("preceded_by", [])
    return sorted(
        (r for r in rows if r["status"] not in _TERMINAL_STATUSES),
        key=lambda r: r["id"],
    )


def _require_in_order(item_id: int, verb: str, out_of_order: bool) -> None:
    """Refuse to start a task while a task that should precede it is unfinished.

    E-2270. `precedes` was advisory and surfaced only in the session-status
    graph, never at the one moment the order matters. Now it refuses, but —
    unlike `blocks`, the hard dependency — `--out-of-order` overrides it. The
    override still names each predecessor, so running out of order is never
    silent. REPORT: the order is the user's call, so an agent stops and asks
    rather than passing the flag itself.
    """
    preds = _unfinished_predecessors(item_id)
    if not preds:
        return
    tid = task_id_display(item_id)
    if out_of_order:
        # A notice, not a warning to act on: the user's call was the flag.
        for p in preds:
            agent_help.info(click.style(
                f"Starting {tid} out of order: {task_id_display(p['id'])} "
                f"[{p['status']}] should come first — {p['title']}",
                fg="yellow"), err=True)
        return
    rows = "\n".join(
        f"  {task_id_display(p['id'])}  {p['status']}  {p['title']}"
        for p in preds)
    named = ", ".join(
        f"{task_id_display(p['id'])} [{p['status']}]" for p in preds)
    raise agent_help.report(
        f"Cannot {verb} {tid}: tasks that should come first are not finished: "
        f"{named}. {NOTHING_CHANGED}",
        "whether to start this task before the tasks that should precede it",
        text=(
            f"Cannot {verb} {tid}: tasks that should come first are not finished:\n"
            f"{rows}\n"
            f"Start those first, or run it anyway:\n"
            f"    endless task {verb} {tid} --out-of-order"
        ),
    )


def _live_blockers(item_id: int) -> list[dict]:
    """Every task linked as blocking this one whose status is not terminal.

    E-2296. The release rule the session-status display uses (a blocker holds
    its dependent until it is terminal), read the way `_unfinished_predecessors`
    reads `preceded_by`. Each row is {id, title, status}, id-ascending — every
    blocker, where the status line's GetActiveBlockers stops at three.
    """
    relations = get_all_relations(item_id)
    # E-2687: every gating view, so a release is held by the tasks that ship in
    # it exactly as a dependent is held by its blockers. One task linked both
    # ways is listed once.
    seen: set[int] = set()
    rows = []
    for view in GATING_INVERSE_VIEWS:
        for r in relations.get(view, []):
            if r["id"] not in seen:
                seen.add(r["id"])
                rows.append(r)
    return sorted(
        (r for r in rows if r["status"] not in _TERMINAL_STATUSES),
        key=lambda r: r["id"],
    )


def _require_unblocked(item_id: int, verb: str) -> None:
    """Refuse to start a task while a task that blocks it is not terminal.

    E-2296. `blocks` is the hard dependency, so unlike `precedes` there is no
    override: a block that should not apply is removed with `task unblock`,
    which records that the dependency was wrong rather than ignored once.
    NO_REPORT: an agent may unblock on its own judgment (EQ-45).
    """
    blockers = _live_blockers(item_id)
    if not blockers:
        return
    tid = task_id_display(item_id)
    rows = "\n".join(
        f"  {task_id_display(b['id'])}  {b['status']}  {b['title']}"
        for b in blockers)
    named = ", ".join(
        f"{task_id_display(b['id'])} [{b['status']}]" for b in blockers)
    unblocks = "\n".join(
        f"    endless task unblock {tid} --by {task_id_display(b['id'])}"
        for b in blockers)
    raise agent_help.no_report(
        f"Cannot {verb} {tid}: it is blocked by {named}. {NOTHING_CHANGED}",
        f"Finish the blocking tasks first, or, if a block is wrong, remove it: "
        f"endless task unblock {tid} --by <blocker>",
        text=(
            f"Cannot {verb} {tid}: it is blocked by tasks that are not finished:\n"
            f"{rows}\n"
            f"Finish those first. If a block is wrong, remove it:\n"
            f"{unblocks}"
        ),
    )


def _require_spawnable(item_id: int, verb: str, require_plan: bool = True,
                       out_of_order: bool = False,
                       allow_open_questions: bool = False) -> None:
    """Refuse to claim or spawn a task that has no plan or has open questions,
    or (E-2296) a live blocker, or (E-2270) whose predecessors are unfinished
    unless `out_of_order`.

    E-2280: `allow_open_questions` (spawn's flag, the user's call) starts it
    with its questions still open; each is named, so it is never silent.

    E-1993. Filing stays cheap — a task may be filed with no plan and with
    questions nobody can answer yet — but a session works from a plan, and a
    task waiting on an answer is waiting on a person. So both park the task
    here, at the moment someone tries to start it, rather than at filing.

    There is no grandfathering: an old task meets this exactly as a new one
    does, and the refusal is how it finds out it needs a plan. That is why the
    message is the route forward, not only the refusal.
    """
    tid = task_id_display(item_id)
    problems: list[str] = []
    content = db.task_content(item_id)
    plan = (content.get("plan") or "").strip()
    # E-1994: type-aware sufficiency. A brainstorm or research task whose
    # framing is written (the `context` slot) is startable without a plan.
    task_type = _task_type_slug(item_id)
    framed = _has_sufficient_framing(task_type, content)
    # E-2301: for a type whose framing suffices, the plan is not the only way
    # in, so the refusal names the framing route too.
    framing_route = _framing_suffices(task_type)
    field = _framing_field(task_type)
    if require_plan and not plan and not framed and _is_plan_task(task_type):
        # E-2664: a plan task's plan is what its session writes; only the
        # brief can be missing, and nothing else will do.
        problems.append(
            f"{tid} is a plan task with no brief. Its session starts from the\n"
            f"  brief: what is asked for, the context it needs, and success\n"
            f"  criteria if they were already stated. Write it:\n"
            f"      endless task update {tid} --brief-file <path>"
        )
    elif require_plan and not plan and not framed:
        if framing_route:
            head = (
                f"{tid} has no plan or {field}. This {task_type} can start from its\n"
                f"  {field}; the description only says what the task is. Write the\n"
                f"  {field}:\n"
                f"      endless task update {tid} --{field}-file <path>\n"
                f"  Or write the plan and attach it:\n"
            )
        else:
            head = (
                f"{tid} has no plan. A session works from the plan; the description\n"
                f"  only says what the task is. Write the plan and attach it:\n"
            )
        problems.append(
            head
            + f"      endless task update {tid} --plan-file <path>   (→ submitted)\n"
            f"  Or have a session read the task in and draft one now, then wait for\n"
            f"  you — its plan is challenged before it is attached:\n"
            f"      endless task prime {tid}\n"
            f"  A question the plan cannot settle without the user is not a reason\n"
            f"  to guess: ask it, and the task parks until it is answered:\n"
            f"      endless question ask {tid} \"<question>\""
            # E-2291: only claim's refusal. The claimer is a session with a
            # user beside it, who can own the task while they draft the plan;
            # spawn and prime hand the task to a new session, which has nobody
            # to plan with yet.
            + (f"\n  If you and your user are working out the plan together now:\n"
               f"      endless task bind {tid}\n"
               f"  Claim once the plan is attached."
               if verb == "claim" else "")
        )
    questions = _open_questions(item_id)
    if questions and allow_open_questions:
        from endless.question_cmd import question_id_display
        for q in questions:
            agent_help.info(click.style(
                f"Starting {tid} with {question_id_display(q['id'])} open: "
                f"{q['question']}", fg="yellow"), err=True)
        questions = []
    if questions:
        from endless.question_cmd import question_id_display
        n = len(questions)
        lines = [
            f"{tid} is parked on {n} open question{'s' if n != 1 else ''}. "
            f"Each one is waiting on a person:"
        ]
        for q in questions:
            lines.append(f"      {question_id_display(q['id'])}  {q['question']}")
        lines.append(
            "  Answer each (endless question answer EQ-<n> \"<answer>\" --by user),\n"
            "  or withdraw, reject or supersede it with --reason; fold the answers\n"
            "  into the plan."
        )
        if verb == "spawn":
            lines.append(f"  Or start it with them open:\n"
                         f"      endless task spawn {tid} --allow-open-questions")
        problems.append("\n".join(lines))
    if not problems:
        # E-2296: the hard dependency before the advisory one, and outside
        # `_require_in_order`, so --out-of-order never reaches it.
        _require_unblocked(item_id, verb)
        # E-2270: after the plan and question refusals, which --out-of-order
        # does not touch — so the override never lets either through.
        _require_in_order(item_id, verb, out_of_order)
        return
    message = (
        f"Cannot {verb} {tid}: it is not ready to be worked.\n"
        + "\n".join(f"  {p}" if i == 0 else f"\n  {p}" for i, p in enumerate(problems))
        + f"\n  Then {verb} it again."
    )
    # No TSV row (E-1993 postdates the inventory), and the class differs by
    # which problem was found — so it is resolved HERE rather than handed to the
    # agent as a question, which is what the CONDITIONAL guidance asks for.
    #
    # An open question is BY DEFINITION waiting on a person: `question answer
    # --by user` records the user's answer, and an agent that answered its own
    # question would have written the guess the park exists to prevent. So a
    # parked task is REPORT, however many problems came with it.
    if questions:
        raise agent_help.report(
            f"Cannot {verb} {tid}: it is parked on {len(questions)} open "
            f"question(s)" + ("" if plan or framed or not require_plan
               else f" and has no plan or {field}" if framing_route
               else " and has no plan")
            + f". {NOTHING_CHANGED}",
            "the answers to the open questions, which are the user's to give",
            text=message,
        )
    # A missing plan is the opposite: writing it is the work, and the message
    # names the call that attaches it.
    if _is_plan_task(task_type):
        raise agent_help.no_report(
            f"Cannot {verb} {tid}: it is a plan task with no brief. "
            f"{NOTHING_CHANGED}",
            f"Write the brief and attach it with endless task update {tid} "
            f"--brief-file <path>, then {verb} it again",
            text=message,
        )
    if framing_route:
        raise agent_help.no_report(
            f"Cannot {verb} {tid}: it has no plan or {field}. {NOTHING_CHANGED}",
            f"Write the {field} and attach it with endless task update {tid} "
            f"--{field}-file <path>, or attach a plan with --plan-file <path>, "
            f"then {verb} it again — or start a session that drafts a plan and "
            f"waits: endless task prime {tid}"
            + (f" — or, if you and your user are working out the plan together "
               f"now: endless task bind {tid}, and claim once the plan is "
               f"attached" if verb == "claim" else ""),
            text=message,
        )
    raise agent_help.no_report(
        f"Cannot {verb} {tid}: it has no plan. {NOTHING_CHANGED}",
        f"Write the plan, attach it with endless task update {tid} "
        f"--plan-file <path>, then {verb} it again — or start a session that "
        f"drafts it and waits: endless task prime {tid}"
        + (f" — or, if you and your user are working out the plan together "
           f"now: endless task bind {tid}, and claim once the plan is attached"
           if verb == "claim" else ""),
        text=message,
    )


def claim_item(item_id: int, unattended: bool = False, force: bool = False,
               out_of_order: bool = False):
    """Claim ownership of a task and bind a Claude session to it.

    `unattended` (E-2093) claims with NO Claude session bound: manual work at a
    terminal, a plain shell, cron. It is one of the two decisions `--force`
    used to spell, and the one that is real; it was unreachable except by
    accident, since nothing documented that `--force` did it.

    It is NOT the global `--no-session`, and the two must not be confused.
    Traced for E-2093, because the names are close enough to be mistaken for
    each other and different enough to matter:

      - `--no-session` never reaches the session resolution below. Claim
        resolves a session and binds it exactly as it always does, so a claim
        run with `--no-session` from a Claude pane still gets a bound session.
      - What it does reach is the EVENTS claim emits: `emit_event` downgrades
        `actor.kind` to `system` and NULLs the envelope's `session_id`, so the
        claim is recorded as done by the system rather than by that pane.
      - The binding survives that, because the executor reads the session id
        out of the `task.claimed` PAYLOAD, not out of the envelope.

    That is the flag's documented meaning — attribution — applied to this verb
    like any other, not a third hidden behaviour. So the two are orthogonal:
    `--unattended` decides whether a session is BOUND, `--no-session` decides
    who the resulting events are ATTRIBUTED to, and neither silently does the
    other's job.

    `force` is DEPRECATED (E-2093) and still does what it always did for one
    release; see `_warn_force_deprecated`. Do not add callers.

    The settled-status gate no longer has a bypass. Re-claiming settled work
    means reopening it first, which is a status transition that says so; see
    `_settled_reopen_route`.

    Resolves the binding target as: (1) current Endless session via
    ENDLESS_SESSION_ID / TMUX_PANE; (2) single sibling Claude session in
    the same tmux window (auto-pick); (3) on a tty, multi-sibling case
    displays `endless session list --project <project>` and prompts for
    a session ID. Off-tty multi-sibling refuses loudly. If no session
    resolves and this is not `--unattended`: refuse.
    """
    row = db.query(
        "SELECT id, COALESCE(title, description) as title, status, "
        "project_id FROM live_tasks "
        "WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )

    current_status = row[0]["status"]
    if force:
        _warn_force_deprecated("claim", item_id, current_status)
    if not force and current_status in _CLAIM_REFUSED_STATUSES:
        # REPORT: every reopen route out of a settled status
        # (reported -> revisit, declined/obsolete/superseded -> unplanned) is a
        # user-owned transition. The refusal names them so the user can be asked
        # a specific question, not so the agent can take one.
        raise agent_help.report(
            f"E-{item_id} is '{current_status}' — settled work, and re-claiming "
            f"would demote it to 'underway'. Nothing was claimed.",
            "whether to reopen settled work, which is a user-owned transition",
            text=(
                f"E-{item_id} is in status '{current_status}'; re-claiming "
                f"would demote it to 'underway'.\n"
                "  To pick the work back up, reopen it first — then claim "
                "normally:\n"
                f"      {_settled_reopen_route(item_id, current_status)}\n"
                f"      endless task claim E-{item_id}\n"
                "  To attach this session to the task without changing its "
                "status (ownership\n  record + status bar, no worktree):\n"
                f"      endless task bind E-{item_id}"
            ),
        )

    _, proj_name = _resolve_project(None)
    # E-2405: claim binds the CALLING session, and that session belongs to the
    # project it runs in — its recorded project, its working directory and
    # permissions, the config its hooks read. Claim cannot move any of those,
    # so a task of another project is refused here, before anything changes,
    # and handed to spawn, which starts a session where the task lives. The
    # path check comes first: with no checkout to work in, spawn fails too.
    _, task_proj_name, project_root = _task_project(item_id, "claim")
    if task_proj_name != proj_name:
        tid = task_id_display(item_id)
        # REPORT: the route is a new session in a new window, which is the
        # user's to start, not the claiming agent's.
        raise agent_help.report(
            f"Cannot claim {tid}: it belongs to project {task_proj_name}, and "
            f"this claim is run in {proj_name}. A claim binds the session it "
            f"is run from, which stays in {proj_name}; endless task spawn "
            f"{tid} starts one in {task_proj_name}. {NOTHING_CHANGED}",
            f"whether to start a session in {task_proj_name} for {tid}",
            text=(
                f"Cannot claim {tid}: it belongs to project {task_proj_name}, "
                f"not {proj_name}, where this claim is run.\n"
                f"  A claim binds the session it is run from, and that session "
                f"stays in {proj_name}.\n"
                f"  Start a session in {task_proj_name} instead:\n"
                f"      endless task spawn {tid}"
            ),
        )
    # `--unattended` binds nothing, so it resolves nothing (E-2177). It used to
    # resolve and bind like any other claim, which from a Claude session's Bash
    # tool bound that session anyway — the one thing the flag exists to refuse.
    target_session = None if unattended else _resolve_session_id_with_prompt(
        project_name=proj_name,
        prompt_verb="claimed for",
    )
    # E-2106 replaced the old "No Claude session available" refusal, which fired
    # for every caller that could not NAME a session — including the most
    # ordinary one there is, a user in a shell picking a task up. A session is
    # available to that caller; it just has not been started yet, and claim now
    # starts it. What has to be refused instead is a shell claim that cannot
    # start one safely, and that is a property of the WINDOW, not of session
    # resolution. Checked here, before `_perform_claim_work`, so a refusal
    # leaves no half-claimed task behind.
    if target_session is None and not (unattended or force):
        _require_tmux_for_claim(item_id)

    # Status is not a claim gate beyond the settled refusal above: a
    # `submitted` task claims exactly as a `ready` one does (E-2200). Approval
    # records a review; `_require_spawnable` below is the whole gate. E-2074
    # removed the last status rule here, "a background session may only claim
    # `ready` work", along with background agents.

    # E-1994: a primed session already holds its task — it bound from its
    # worktree at SessionStart — but nobody started the task: it is still
    # pre-work. The resumed session's claim is what starts it, so it takes the
    # full path below (the spawnable gate, then the status flip) instead of the
    # "already claimed" report. Only `underway` is genuinely a re-claim.
    owns = _check_task_ownership(item_id, target_session)
    if owns and current_status != "underway":
        owns = False
    if owns:
        from endless.worktree_cmd import create_task_worktree
        # A re-claim by the session that already claimed the task. Nothing to
        # change, so this reports rather than updates — but it reports in the
        # same aligned shape (E-1428), and without naming the session, which on
        # this path is the caller itself.
        title = row[0]["title"]
        click.echo(
            f"{_task_label(item_id, title)} is already claimed by this session:"
        )
        wt_path, _ = create_task_worktree(item_id, project_root)
        click.echo("")
        _echo_labeled_rows([("Git worktree", config.tilde(wt_path))])
        # Best-effort post-claim sweep (E-1337).
        try:
            from endless.worktree_cmd import _reap_stale_worktrees
            _reap_stale_worktrees(project_root)
        except Exception:
            pass
        # The caller still needs the way in — a Claude session re-claiming its
        # own task is usually one whose working directory is still main.
        _echo_claim_next_step(
            item_id,
            project_id=row[0]["project_id"],
            worktree=str(wt_path),
            unattended=unattended or force,
            bound_session=target_session,
        )
        return

    # E-2418: a task another session holds or held is continued there. After
    # the live check, whose refusal is the more specific one for a running
    # holder (and names the routes for an unreachable one).
    _check_other_holder(item_id, current_status, target_session, "claim")

    # E-1993: after the re-claim branch above, deliberately — the task's
    # owner picking its own task back up is not starting it.
    _require_not_plan_task(item_id, "claim")
    _require_spawnable(item_id, "claim", out_of_order=out_of_order)

    wt_path, _created = _perform_claim_work(
        item_id=item_id,
        title=row[0]["title"],
        current_status=current_status,
        target_session=target_session,
        proj_name=proj_name,
        project_root=project_root,
        # `target_session is None` reaches here only on E-2106's shell-in-tmux
        # path — the no-tmux case raised above, and every other caller resolved
        # something. At the moment this event is emitted that claim genuinely
        # has no session: the one about to be launched does not exist yet, and
        # binds itself from its cwd at SessionStart. So it is the `system`
        # actor by that field's own definition, exactly as `--unattended` is.
        # This is the EVENT actor only; what claim then PRINTS is decided
        # separately below, where an unattended claim and a shell claim differ.
        unattended=unattended or force or target_session is None,
    )

    _echo_claim_next_step(
        item_id,
        project_id=row[0]["project_id"],
        worktree=str(wt_path) if wt_path else None,
        unattended=unattended or force,
        bound_session=target_session,
    )
    if wt_path and target_session is not None and not (unattended or force):
        _echo_claim_handoff(item_id)


def _echo_claim_handoff(item_id: int) -> None:
    """Print the claim handoff when an agent ran this claim (E-1822, E-2177).

    A session that claims a task mid-flight was not spawned for it, so it never
    received the per-type handoff a spawned session is born with. Printing it
    here puts it in the claim's own tool result.

    The PostToolUse hook used to deliver it by regex-matching the Bash command
    for a claim, which fired on any heredoc, quoted argument or commit message
    that merely NAMED one. Only this command knows a claim happened.

    Agents only, per `agent_env.present()`: a person at a shell gets the next
    step above and nothing more. Not reached by `--unattended` (no session is
    bound) nor by `task spawn`, which claims through `_perform_claim_work` and
    delivers the handoff as the new session's launch prompt instead.

    Best-effort: the claim has already succeeded, and the `/cd` line above is
    the floor. A render failure is reported on stderr, never raised.
    """
    from endless import agent_env
    from endless.event_bridge import _resolve_endless_go

    if not agent_env.present():
        return
    result = subprocess.run(
        [_resolve_endless_go(), *config.go_db_context_args(),
         "claim-handoff", f"E-{item_id}"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        # A WARNING, and NO-REPORT with no remedy worth naming: the claim
        # already succeeded, the `/cd` line above this is the way in, and the
        # handoff is readable on demand. Nothing is blocked, so nothing here is
        # worth a line of the user's attention.
        agent_help.warn.no_report(
            f"Could not render the claim handoff for E-{item_id}; the claim "
            f"itself succeeded.",
            f"Read the task instead if you need its instructions: endless task "
            f"show E-{item_id} --all-fields",
            text=(
                f"note: could not render the claim handoff for E-{item_id}: "
                f"{result.stderr.strip()}"
            ),
        )
        return
    click.echo("")
    click.echo(result.stdout.rstrip("\n"))


def _echo_claim_next_step(
    item_id: int,
    *,
    project_id: int,
    worktree: str | None,
    unattended: bool,
    bound_session: int | None,
) -> None:
    """End a claim with the ONE next step for the caller that ran it (E-2106).

    There used to be a "choose one" menu here. A menu is the right shape only
    when the caller genuinely has a choice, and this caller never did: which
    step applies is fully determined by where the claim ran from, and the two
    options offered were a command that refuses re-claims and a shell helper
    that does not exist. So this decides instead of asking.

      - inside a Claude session — it is already here, and only its working
        directory is in the wrong place. `/cd`, and nothing else.
      - `--unattended` — the caller said there is no Claude session and does not
        want one. The worktree path is the whole answer.
      - a shell that BOUND a Claude session in another pane (E-1242) — the
        session exists and is now the task's owner; what the caller needs is the way
        to it, which is `session goto`.
      - a shell that bound nothing — a shell cannot become the session, so one
        is started, in a window of its own so the caller's shell survives.

    A claim with no worktree (nothing to cd into, nothing to launch in) falls
    through silently; `_perform_claim_work` has already said what it did.
    """
    if worktree is None:
        return
    if unattended:
        return
    if _in_claude_session():
        click.echo("")
        # /cd points Claude's own working directory at the worktree, so every
        # tool (Read/Write/Edit + a fresh Bash) defaults to it instead of main.
        # Absolute path: /cd does not expand ~ or $(...). Until you run this, a
        # claimed session is refused tool use from main (E-1586).
        click.echo(
            f"  /cd {worktree}   "
            f"# point Claude's working dir at the worktree (do this first)"
        )
        return
    if bound_session is not None:
        click.echo("")
        click.echo(
            f"  E-{item_id} is bound to session "
            f"{session_id_display(bound_session)}, which is in another pane. "
            f"Go there to work it:"
        )
        click.echo(f"      endless session goto {session_id_display(bound_session)}")
        return
    _launch_claude_for_claim(item_id, project_id, worktree)


def _resolve_bind_session(item_id: int, proj_name: str | None) -> int | None:
    """The session `task bind` records as the task's owner (E-2291).

    From inside a Claude session — or with ENDLESS_SESSION_ID naming one — this
    is the usual resolution, `_resolve_session_id_with_prompt`.

    From a shell pane it is the one live Claude session in the same tmux
    window, read off the live sibling-pane set and nothing else. The general
    resolver's other layers are wrong for this verb: the window's
    @endless_session_uuid outlives the session that published it (E-1983), and
    resolving it lazily creates or revives that row, so a user's bind could land
    on a session that is gone while the Claude beside them never sees it — what
    happened in E-2206. And ownership is set once and never moved, so with two
    or more candidates it refuses instead of prompting: a wrong pick cannot be
    undone. With none it refuses too, naming who can run it and from where.
    """
    if _in_claude_session() or os.environ.get("ENDLESS_SESSION_ID", "").isdigit():
        return _resolve_session_id_with_prompt(
            project_name=proj_name, prompt_verb="bound to",
        )
    tid = task_id_display(item_id)
    eids = _list_sibling_claude_session_eids()
    if len(eids) == 1:
        return eids[0]
    where = (
        f"Run it from the Claude session that should own {tid} — ask that\n"
        f"Claude to run `endless task bind {tid}` — or from a shell pane in\n"
        f"the same tmux window as that one Claude session."
    )
    if not eids:
        raise agent_help.no_report(
            f"No live Claude session in this tmux window to bind {tid} to. "
            f"Nothing was bound.",
            f"Run endless task bind {tid} from the Claude session that should "
            f"own it, or from a shell pane beside that one session",
            text=(f"No live Claude session in this tmux window to bind {tid} "
                  f"to.\n{where}"),
        )
    ids = ", ".join(session_id_display(e) for e in sorted(eids))
    raise agent_help.no_report(
        f"{len(eids)} live Claude sessions in this tmux window ({ids}); a "
        f"bind from a shell pane needs exactly one. Nothing was bound.",
        f"Run endless task bind {tid} from the Claude session that should own "
        f"it, or set ENDLESS_SESSION_ID=<id> to name it",
        text=(f"{len(eids)} live Claude sessions in this tmux window ({ids}), "
              f"so it is not clear which should own {tid}.\n{where}\n"
              f"Or name the session: ENDLESS_SESSION_ID=<id> endless task bind "
              f"{tid}"),
    )


def bind_item(item_id: int) -> None:
    """Record this session as the owner of a task, without changing its status.

    E-2093 rewrote this description. It used to say "for status-bar display
    only", which understated the verb by a wide margin: bind sets
    `sessions.task_id`, and under ED-1560 that column IS the ownership record —
    write-once, never cleared, and the only route back to the session's
    transcript (`endless session goto E-<id> --resume` resolves through it).
    Setting ownership is not display. The understatement is why bind read as
    too small to be the answer when a session needed one.

    What it does NOT do, and what separates it from `claim`: it does not change
    the task's status, it does not create a worktree, and it does not change
    the session's STATE — the executor deliberately preserves a live state, so
    binding a task to an idle session leaves it idle. (Since E-2093 that no
    longer strands anybody: the session's next hook event wakes it, because it
    now holds a task. See monitor.WakeSession.)

    Use it in two cases (E-2291):

      - The step before a claim. A session and its user are working out a
        task's plan together, so the task cannot be claimed yet (claim refuses
        a task with no plan), but the session needs to own it now. Bind it,
        attach the plan, then claim: the same session's claim moves the task to
        `underway` and upgrades its `bound` row to `claimed`.
      - A task whose status should not move — typically one already
        `assumed` / `confirmed` / `unverified`. To resume WORKING such a task,
        reopen it and claim: `task update <id> --status revisit`, then
        `task claim <id>`.

    Target session: see _resolve_bind_session. From inside a Claude session it
    is that session; from a shell pane it is the one live Claude session in the
    same tmux window. Refuses when no session resolves — bind without a session
    is meaningless (there is no owner to record).

    FIRST-SET-ONLY (E-1968, per ED-1560). `sessions.task_id` is
    write-once: bind may fill a session that holds no task, but it may not move
    a session from one task to another. A session claims exactly one task for its
    lifetime; work on a different task is a different session. The refusal is
    here rather than only at the DB because E-1969's write-once trigger raises
    a SQLite abort, which is not an answer a user can act on.

    And the task's side of the same rule (E-2418): a task another session holds
    or held is refused, as claim refuses it — see `_check_other_holder`.

    Emits a `task.bound` event (E-2291; binds before it emitted
    `task.claimed`, which made a bind indistinguishable from a claim). The Go
    executor performs the sessions DB write and records relation `bound`.
    """
    from endless.event_bridge import emit_event

    row = db.query(
        "SELECT id, COALESCE(title, description) as title, status FROM live_tasks "
        "WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )
    current_status = row[0]["status"]

    _, proj_name = _resolve_project(None)
    target_session = _resolve_bind_session(item_id, proj_name)
    if target_session is None:
        message = (
            "No Claude session available to bind this task to "
            "(not running inside a Claude session, and no sibling "
            "Claude pane in this tmux window).\n"
            "Bind only makes sense when a session exists for the "
            "status bar to read from."
        )
        # The CONDITIONAL resolves in code: `_in_claude_session` already answers
        # the question the two branches turn on. From a plain shell there is
        # simply no session to record, and bind does not apply — NO-REPORT. From
        # INSIDE Claude Code there is one and resolution failed to find it,
        # which is Endless unable to identify the session it is running in.
        if _in_claude_session():
            raise agent_help.fault(
                f"Running inside a Claude session, but session resolution "
                f"found none to bind E-{item_id} to. Nothing was bound.",
                text=message,
            )
        raise agent_help.no_report(
            f"No Claude session to bind E-{item_id} to. Nothing was bound.",
            f"Skip the bind — there is no session to record — or claim the task "
            f"unattended: endless task claim E-{item_id} --unattended",
            text=message,
        )

    held = db.query(
        "SELECT task_id FROM sessions WHERE id = ?",
        (target_session,),
    )
    already = held[0]["task_id"] if held else None
    if already is not None and already != item_id:
        # NO-REPORT: the write-once invariant is not negotiable, and the message
        # names the one call that works — a different session for different work.
        raise agent_help.no_report(
            f"Session {session_id_display(target_session)} already holds "
            f"E-{already}; a session's task is set once and never moved. "
            f"Nothing was bound.",
            f"Run endless task spawn E-{item_id}, or leave the task for its "
            f"own session",
            text=(
                f"Session {session_id_display(target_session)} already holds "
                f"E-{already}, and a session's task is set once and never "
                f"moved.\n"
                f"To work E-{item_id}, use a different session:\n"
                f"    endless task spawn E-{item_id}"
            ),
        )
    if already == item_id:
        click.echo(
            click.style("•", fg="cyan")
            + f" E-{item_id} is already bound to session "
              f"{session_id_display(target_session)} "
              f"(task status unchanged: {current_status})"
        )
        return

    _check_other_holder(item_id, current_status, target_session, "bind")

    emit_event(
        kind="task.bound",
        entity_type="task",
        entity_id=str(item_id),
        payload={"session_id": target_session},
        # E-1401: bind_item just resolved target_session above; pass it
        # explicitly so emit_event doesn't re-resolve.
        session_id=str(target_session),
    )
    # `ES-N`, not a bare integer (E-1428, folded in). Sessions and tasks are
    # separate id spaces that both used to render as `E-NNN` (E-1261), which is
    # why `session_id_display` exists and why `session goto` refuses a bare
    # number matching both — so the bare form spelled an id in the one shape
    # the navigator rejects. `task claim` stopped doing this; `task bind` is
    # the verb claim's own refusal routes people to, so it stops too.
    click.echo(
        click.style("•", fg="cyan")
        + f" E-{item_id} bound to session "
          f"{session_id_display(target_session)} "
          f"(task status unchanged: {current_status})"
    )


# E-1968 / ED-1560: `task release` is DISABLED, not deleted. Disabled
# 2026-08-15.
#
# Release's defining act is clearing `sessions.task_id`, and that column
# is write-once — set at claim, never cleared and never repointed. Clearing to
# NULL and then setting a new value is reassignment through the back door, so
# release cannot survive as a workflow. E-1969 enforces this with a BEFORE
# UPDATE trigger that aborts on any change to a non-NULL task_id; without this
# refusal the verb would fail at the DB with a SQLite abort instead of an
# answer.
#
# The command and its CLI wiring are deliberately kept as a tombstone.
# RE-ENABLING MEANS DELETING THIS REFUSAL AND RESTORING THE BODY (see
# `git show` on the E-1968 commit) — do that only if a real use-case appears
# that the one-session-one-task invariant cannot serve. If none has appeared
# after several months, delete the verb, this function, and its CLI command
# outright.
def release_item(item_id: int | None, ignore_missing: bool = False) -> None:
    """Refuse: releasing a session's task is forbidden by the invariant.

    Kept as a tombstone so the verb answers instead of vanishing. See the
    comment above for the re-enabling criterion.
    """
    # NO-REPORT: the verb is gone on purpose and the message names both
    # replacements. An agent that reached for it rewrites the call.
    raise agent_help.no_report(
        "`endless task release` is deliberately disabled. Nothing was released.",
        "Use the named replacement: endless task update E-<id> --status "
        "revisit to hand the task back, or endless task spawn E-<other> to "
        "work something else",
        text=(
            "`endless task release` is deliberately disabled.\n"
            "A session's task is set once at claim and never cleared or "
            "moved — one session, one task, for the session's lifetime. "
            "Releasing would leave the task unowned while the session that "
            "worked it is still the only place its transcript lives.\n"
            "  To stop working and leave the task for someone else, hand it "
            "back by status:\n"
            "      endless task update E-<id> --status revisit\n"
            "  To work something else, start a session for it:\n"
            "      endless task spawn E-<other>"
        ),
    )


def _clear_revisit_gate(cleared_by: str) -> int:
    """Clear the current session's open revisit gate via the Go helper.

    Shells out to `endless-go session-query gate-clear`, which performs the
    direct session_gates write (no Python DB write, per E-1486 / E-1542).
    Returns the number of open rows cleared (0 = nothing pending). Raises if
    the current session id can't be resolved or the helper fails.
    """
    import subprocess
    from endless import config
    from endless.event_bridge import _resolve_endless_go

    current_eid = _current_endless_session_id()
    if current_eid is None:
        # CONDITIONAL on whether the caller can name its own session, which this
        # helper cannot see. If it can, the retry is one environment variable;
        # if it cannot, the revisit gate goes on blocking every tool call, and
        # that is Endless stuck rather than a call to rewrite.
        raise agent_help.report_if(
            "Cannot resolve current session id, so the revisit gate was not "
            "cleared.",
            "the session id is not knowable from here",
            "retry with ENDLESS_SESSION_ID=<id>",
            "the revisit gate keeps blocking tool use until it is cleared",
            text=(
                "Cannot resolve current session id "
                "(set ENDLESS_SESSION_ID or run inside a tmux pane with a "
                "known companion file)."
            ),
        )
    args = [
        _resolve_endless_go(), *config.go_db_context_args(),
        "session-query", "gate-clear",
        "--session-id", str(current_eid),
        "--kind", "revisit",
        "--cleared-by", cleared_by,
    ]
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode != 0:
        # A FAULT, not a relay. The gate is Endless's own mechanism: when
        # clearing it fails the session stays blocked from tool use, which is
        # Endless broken for that session however the helper worded it. The
        # "gate-clear failed:" wrapper stays rather than being replaced by Go's
        # bytes — it names which helper could not run, and it is what
        # tests/test_revisit_verbs.py reads.
        raise agent_help.fault(
            "gate-clear failed: " + (result.stderr.strip() or "unknown error")
        )
    text = result.stdout.strip()
    return int(text) if text.isdigit() else 0


def continue_item() -> None:
    """Resume under the current plan, clearing the pending revisit prompt.

    Clears the session's open revisit gate (cleared_by='revisit_continue') so
    the PreToolUse hook stops intercepting tool calls. No other side effects.
    """
    if not _clear_revisit_gate("revisit_continue"):
        click.echo("No pending revisit prompt for this session.")
        return
    click.echo(
        click.style("•", fg="cyan")
        + " continuing under the current plan; revisit prompt cleared"
    )


def _reopen_task_core(item_id: int, by: str | None = None) -> tuple[str, str, bool]:
    """Reopen a terminal-status task back to `revisit`.

    Validates eligibility and emits `task.status_changed`. Caller renders the
    result line.

    E-1968: this used to emit `task.released` for whichever session held the
    task, clearing `sessions.task_id` as a silent side effect. Under
    ED-1560 that column is write-once — set at claim, never cleared and never
    repointed — so the binding now survives a reopen untouched. The loss it
    caused was real: E-1917's reopen cleared its binding a week after landing,
    after which both resume paths reported the session had never claimed a task
    (`task_id` alone cannot tell *released* from *never claimed*).

    Returns (prev_status, new_status, plan_present).
    """
    from endless.event_bridge import emit_event

    row = db.query(
        "SELECT id, COALESCE(title, description) as title, status "
        "FROM live_tasks WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )

    current_status = row[0]["status"]

    if current_status == "landed":
        return _reopen_landed(item_id, row[0]["title"], by)
    if by is not None:
        raise agent_help.no_report(
            f"--by applies only to reopening a `landed` task; E-{item_id} is "
            f"'{current_status}'. {NOTHING_CHANGED}",
            f"Retry without --by")

    if current_status in ("declined", "obsolete"):
        # REPORT: `declined` and `obsolete` record a decision not to do the
        # work, and the edge that reverses one ("user reconsiders") belongs to
        # whoever made it. A generic reopen is not that act.
        raise agent_help.report(
            f"E-{item_id} is '{current_status}'; reversing that decision is "
            f"explicit, not a reopen. {NOTHING_CHANGED}",
            "whether to reverse a decline/obsolete decision",
            text=(
                f"E-{item_id} is '{current_status}'; reverse that decision "
                f"explicitly via `endless task update E-{item_id} --status "
                f"<status>` (and supply `--reason` if reopening a declined "
                f"task)."
            ),
        )

    if current_status not in _REOPENABLE_TERMINAL_STATUSES:
        # CONDITIONAL on where the task already is. An open task has nothing to
        # reopen, so the reopen is simply moot; an `unverified`/`unreviewed`/
        # `superseded` one has no reopen route named at all, and inventing one
        # would discard verification the user has not withdrawn.
        raise agent_help.report_if(
            f"E-{item_id} is '{current_status}'; reopen is only valid from "
            f"{', '.join(sorted(_REOPENABLE_TERMINAL_STATUSES))}. "
            f"{NOTHING_CHANGED}",
            "the task is unverified, unreviewed or superseded",
            "treat the reopen as moot — a task that is already open has "
            "nothing to reopen",
            "reopening work at the verification gate is user-owned and no "
            "route is named",
            text=(
                f"E-{item_id} is '{current_status}'; reopen is only valid from "
                f"a terminal status ({', '.join(sorted(_REOPENABLE_TERMINAL_STATUSES))})."
            ),
        )

    # E-1889: reopen always lands `revisit`, whatever the plan text says.
    # A reopened task is by definition work whose prior judgment no longer
    # holds — either the plan was wrong or what shipped under it was — and
    # `revisit` is the status that means exactly that. Routing to `ready` on
    # plan-present would have re-asserted a human approval nobody re-granted;
    # routing to `unplanned` on plan-absent would have claimed the task was
    # never planned. The other two reopen paths (`session resume --reopen`,
    # E-1801) already landed `revisit`; this closes the divergence.
    #
    # `plan_present` is still returned: callers render it as the message
    # suffix, which is the one place plan-vs-no-plan is still worth saying.
    plan_present = bool(db.task_content(item_id).get("plan"))
    new_status = "revisit"


    emit_event(
        kind="task.status_changed",
        entity_type="task",
        entity_id=str(item_id),
        payload={
            "old_status": current_status,
            "new_status": new_status,
            "cascade": False,
        },
    )

    _emit_field_changes(
        item_id,
        row[0]["title"],
        [("status", current_status, new_status)],
        suffix=f"(plan: {'present' if plan_present else 'absent'})",
    )

    return current_status, new_status, plan_present


def _reopen_landed(item_id: int, title: str, by: str | None) -> tuple[str, str, bool]:
    """Reopen a `landed` task in place for code its post-land work needs
    (E-2713): `landed → underway`, keeping its worktree, its session binding
    and its approved plan items, so it reconciles, verifies and lands again.

    plan_items.reopen_landed refuses unless the branch has code since the land
    and, from an agent, `--by user` says the user approved. The event records
    that approval and the files that prompted it. The task's type is untouched:
    a reopened bugfix is still a bugfix.
    """
    from endless import plan_items
    from endless.event_bridge import emit_event

    files = plan_items.reopen_landed(item_id, by)
    _, proj_name = _resolve_project(None)
    emit_event(
        kind="task.status_changed",
        project=proj_name,
        entity_type="task",
        entity_id=str(item_id),
        payload={
            "old_status": "landed",
            "new_status": "underway",
            "cascade": False,
            "approved_by": "user",
            "changed_files": files,
        },
    )
    _emit_field_changes(
        item_id, title, [("status", "landed", "underway")],
        suffix="(reopened for code its post-land work needs, approved by the user)",
    )
    click.echo(
        f"Continue the work in this task's worktree, then reconcile "
        f"(`endless task reconcile E-{item_id}`), set it `unverified`, and the "
        f"user verifies and lands it again. Reconcile its open post-land items "
        f"`deferred` again: they are done after that land "
        f"(`endless guide tasks/post-land`)."
    )
    return "landed", "underway", True


def reopen_item(item_id: int, by: str | None = None) -> None:
    """Flip a terminal-status task back to `revisit`.

    Task state only: it changes the status and nothing else. No worktree is
    created or touched, and an existing session→task binding is left exactly
    as it was — the session that worked the task stays reachable by
    `endless session goto E-<id> --resume` afterwards (E-1968).
    """
    _reopen_task_core(item_id, by)


def _prime_draft_window_task() -> str | None:
    """The task id on this pane's window's @endless_prime_draft option, if any."""
    import subprocess
    pane = os.environ.get("TMUX_PANE")
    if not pane:
        return None
    try:
        out = subprocess.run(
            ["tmux", "display-message", "-p", "-t", pane, "#{@endless_prime_draft}"],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = out.stdout.strip() if out.returncode == 0 else ""
    return value or None


def _drafting_session_holds(item_id: int) -> bool:
    """Whether the calling session is the one `task prime` started to draft
    `item_id`'s plan (E-1994).

    Two facts, both required. The window carries `@endless_prime_draft` set to
    this task — `task prime` marks a window that way only when it starts a
    session to draft a planless task — and the calling session is bound to the
    task. The marker is what makes it the drafter and not merely bound: `task
    bind` can attach any session to a planless task, and that session's user is
    the separation the challenge stands in for. The binding is what keeps a
    later, unrelated session in a reused window from being challenged.
    """
    if _prime_draft_window_task() != str(item_id):
        return False
    eid = _current_endless_session_id()
    if eid is None:
        return False
    rows = db.query("SELECT task_id FROM sessions WHERE id = ?", (eid,))
    return bool(rows) and rows[0]["task_id"] == item_id


def _challenge_drafted_plan(item_id: int, row: dict, plan: str) -> None:
    """Refuse a self-drafted plan the adversarial challenge does not pass (E-1994).

    The plan is attached only once a one-shot headless model call, reading it
    against the task, passes it. Without this the drafting session would author
    the plan and then execute it with only the user's approval between — and a
    self-authored plan is self-consistent, so a bad one is the kind its author
    reads straight past. See endless.plan_challenge, which fails closed.
    """
    if not _drafting_session_holds(item_id):
        return
    from endless import config, plan_challenge
    verdict = plan_challenge.challenge(
        task_id=item_id,
        title=row.get("title") or "",
        task_type=row.get("type") or "",
        description=row.get("description") or "",
        context=row.get("context") or "",
        plan=plan,
        model=config.internal_model("plan_challenge"),
    )
    if verdict.passed:
        click.echo(f"Plan challenge: passed for {task_id_display(item_id)}.")
        return
    lines = "\n".join(f"  - {o}" for o in verdict.objections)
    tid = task_id_display(item_id)
    # NO_REPORT: revising a draft is the drafting session's own work. An
    # objection only the user can settle becomes a question on the task, which
    # parks it — that is the report, made durably rather than in chat.
    raise agent_help.no_report(
        f"The plan drafted for {tid} did not pass its challenge. {NOTHING_CHANGED}",
        f"Revise the plan against the objections and attach it again; ask any "
        f"objection only the user can settle with endless question ask {tid} "
        f"\"<question>\" instead of deciding it",
        text=(f"The plan you drafted for {tid} did not pass its challenge:\n"
              f"{lines}\n{NOTHING_CHANGED}"),
    )


def _plan_update_becomes(item_id: int, row: dict, task_type: str | None,
                         brief: str | None, becomes: str | None) -> str | None:
    """The `becomes` value a `task update` writes, after E-2664's rules.

    Returns None to leave it alone, "" to clear it, or a type slug.

      - `--becomes` is accepted only on a task that is, or is becoming, a plan
        task, and only as a do type.
      - `--type plan` turns an unplanned todo or bugfix into a plan task, so a
        session can be spawned to plan it. It needs a brief — already stored or
        given in the same call — and the type it had becomes the proposal,
        unless the call proposes another. Research, brainstorm and epic tasks
        are never plan tasks.
      - Retyping a plan task to anything else clears the proposal: it named
        what the plan task would become, and it no longer is one.
    """
    tid = task_id_display(item_id)
    current = row["type"]
    effective = task_type if task_type is not None else current
    if becomes is not None:
        _require_plan_task_fields(effective, "x", becomes, NOTHING_CHANGED)
    if _is_plan_task(task_type) and not _is_plan_task(current):
        if not task_types.is_("plan_target", current) or row["status"] != "unplanned":
            raise agent_help.no_report(
                f"Only an unplanned todo or bugfix can become a plan task; "
                f"{tid} is a {current or 'untyped'} task at {row['status']}. "
                f"{NOTHING_CHANGED}",
                "Leave its type as it is, or file a new plan task",
            )
        effective_brief = brief if brief is not None else row.get("brief")
        if not (effective_brief or "").strip():
            _require_plan_task_fields(task_type, None, None, NOTHING_CHANGED)
        return becomes if becomes is not None else current
    if task_type is not None and not _is_plan_task(task_type) and _is_plan_task(current):
        return becomes if becomes is not None else ""
    return becomes


def update_plan(
    item_id: int,
    status: str | None = None,
    title: str | None = None,
    description: str | None = None,
    plan: str | None = None,
    parent_id: int | None = None,
    phase: str | None = None,
    complexity: str | None = None,
    risk: str | None = None,
    task_type: str | None = None,
    analysis: str | None = None,
    outcome: str | None = None,
    force: bool = False,
    justification: str | None = None,
    keep_status: bool = False,
    context: str | None = None,
    reason: str | None = None,
    notes: str | None = None,
    brief: str | None = None,
    becomes: str | None = None,
    release: int | None = None,
    no_release: bool = False,
    delivery: str | None = None,
    pr_url: str | None = None,
    waiting_on: str | None = None,
    denial: str | None = None,
):
    """Update fields on a task.

    `release` / `no_release` (E-2687) are `task add`'s release flags: join the
    named release, or record that the task never joins one. A move to `now` or
    `urgent` without either applies `task add`'s auto-join rules.

    `outcome` and `reason` are separate content (E-1531): the deliverable, and
    why the task ended. `--outcome` passed WITH an abandonment status is that
    status's reason — the flag every abandonment route has always spelled it
    with — so it is stored as `reason`, and a research task's findings survive
    being abandoned instead of being overwritten by why.

    `complexity` / `risk` (E-1813) set a rating slug, or clear it with `none`.
    They are editable at any status and never move status.

    `delivery` (E-2787) sets the task's own delivery, or `inherit` clears it so
    the task takes its project's default, else its type's; Go refuses one the
    type does not allow. `pr_url` and `waiting_on` record a submission by hand
    ("" clears), and `denial` is the external party's closing text.
    """
    from endless.event_bridge import emit_event

    _reject_status_with_keep_status(status, keep_status)

    row = db.query(
        "SELECT id, title, description, status, "
        "       COALESCE((SELECT slug FROM task_types WHERE id = live_tasks.type_id), '') AS type, "
        "       (SELECT slug FROM task_types WHERE id = live_tasks.becomes_type_id) AS becomes, "
        "       (SELECT slug FROM deliveries WHERE id = live_tasks.delivery_id) AS delivery, "
        "       pr_url, waiting_on, "
        f"       phase, parent_id, {ratings.select_sql('live_tasks')} "
        "FROM live_tasks WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )
    row = [_with_content(row[0])]

    # E-2664: a plan task's brief and proposed do type, and the retype to plan.
    becomes = _plan_update_becomes(item_id, row[0], task_type, brief, becomes)

    # E-2711: retyping onto a todo or bugfix needs a plan, stored or given in
    # this call, or the task has no route to one. Writing a too-short plan to
    # one is refused too; clearing a plan stays allowed.
    if task_types.is_("plan_target", task_type) and task_type != row[0]["type"]:
        require_do_task_plan(
            task_type, plan if plan is not None else row[0]["plan"],
            NOTHING_CHANGED, on_update=True)
    elif plan is not None and plan.strip():
        require_do_task_plan(
            task_type if task_type is not None else row[0]["type"], plan,
            NOTHING_CHANGED, on_update=True)
    # E-2687: decided before anything is written, so a refusal (several open
    # releases to choose between) leaves the task exactly as it was.
    release_join = _decide_release_on_update(
        item_id, row[0], phase, task_type, release, no_release)

    # E-1813: an explicit --status submitted / ready is `task submit` /
    # `task approve` under another verb, so it meets the same rating gate —
    # otherwise either gate is one `task update` away from meaningless. Ratings
    # given in this same call count. The plan-attach promotion is not explicit
    # and is not gated here; it nudges instead (below).
    #
    # Only from the status each verb itself accepts. From anywhere else the edge
    # is illegal outright, and the lifecycle guard's refusal — which names the
    # reachable statuses — is the useful one; "unrated" would misdirect.
    current_status = row[0]["status"]
    gated = (
        (status == "submitted" and current_status in _SUBMITTABLE_FROM)
        or (status == "ready" and current_status == "submitted")
    )
    if gated:
        effective, _ = _resolve_ratings(row[0], complexity, risk)
        if status == "submitted":
            _refuse_unrated(
                item_id, "submit", effective,
                "Submitting proposes both ratings for the user to ratify at "
                "approve.",
            )
        else:
            _refuse_unrated_approve(item_id, effective)
            # E-2280: and the item rules, as approve does: a deliverable, and
            # every item approved as it stands.
            from endless import plan_items
            plan_items.require_deliverable(item_id, "approved")
            plan_items.require_items_approved(item_id, "approved")

    if status in _ABANDONMENT_STATUSES and outcome is not None and reason is None:
        reason, outcome = outcome, None

    # E-1577: outcome-required check considers the merged value (incoming
    # --outcome overrides existing DB value; otherwise existing satisfies).
    # Lets the workflow "author outcome first → flip status later" work
    # without forcing a redundant --outcome re-pass.
    effective_outcome = outcome if (outcome and outcome.strip()) else row[0]["outcome"]
    # Use the incoming --type if set in this same update, else the existing type.
    effective_type_for_outcome = task_type if task_type is not None else row[0]["type"]
    _require_outcome_for_completed(status, effective_type_for_outcome, effective_outcome)
    validate_fields(title=title, description=description, force=force,
                    action=NOTHING_CHANGED, current_title=row[0]["title"])

    # E-1658: when the title or type is being changed, re-gate the effective
    # (title, type) against the verb-category accepts map. Closes the
    # create-as-todo-then-flip-to-research bypass, which would otherwise strand a
    # task in an un-terminable state (an action-verb title under an investigation
    # type: research forbids 'confirmed'/'assumed'/'unverified' and the
    # completed-gate rejects the action verb). Fires only on an explicit
    # title/type edit, so an unrelated update to a pre-existing invalid row is
    # not retroactively blocked (mirrors the maybe-phase rule below).
    if title is not None or task_type is not None:
        effective_title = title if title is not None else row[0]["title"]
        effective_type = task_type if task_type is not None else row[0]["type"]
        _require_verb_category_for_type(effective_title, effective_type)

    # Validate status if provided. E-1956: read from the shared vocabulary
    # rather than a local copy — this tuple had drifted to omit `submitted`,
    # which every other surface accepts (`task submit` sets it), so
    # `task update --status submitted` was refused for no stated reason.
    if status is not None:
        if status not in TASK_STATUSES:
            # NO-REPORT: the vocabulary is closed and the message has just
            # listed it, so the next call is the fix.
            raise agent_help.no_report(
                f"Invalid status '{status}'. "
                f"Valid: {', '.join(TASK_STATUSES)}",
                "Pick a listed status and retry",
            )
        # Use the incoming task_type if --type is also being set in this
        # update, else the existing type on the row.
        effective_type = task_type if task_type is not None else row[0]["type"]
        # E-1577/E-1579/E-1658: type→status validity. research/epic reject
        # 'unverified'/'assumed'/'confirmed'; todo/bugfix reject the review lane.
        # The Go transition table refuses todo/bugfix → completed (E-1658); a
        # `completed` flip on an implementation type is caught there.
        _require_status_allowed_for_type(status, effective_type)
        _require_a_replacement_for_superseded(item_id, status)
        # After the relation check, deliberately. When a hand-set `superseded`
        # has neither a successor nor a reason, "nothing replaced it" is the
        # refusal worth printing: it says the status is wrong for this row at
        # all, and routes to `task supersede`, which then asks for the reason.
        # Asking for the reason first would spend a round trip teaching a flag
        # for a status the caller is about to be told not to use.
        #
        # The reason must come with THIS command: one already stored on the
        # task does not count (E-1531, Mike's ruling). Every closing move is a
        # decision of its own, and says why of its own.
        _require_reason_for_abandonment(status, reason)
        # E-2280: `unverified` and `assumed` are gated on a current, settled
        # reconciliation. `worktree land`'s own move to `assumed` does not come
        # through here, and needs no gate: the verify it requires already ran it.
        if status in ("assumed", "confirmed"):
            _refuse_settling_landed(item_id, row[0]["status"], status)
        if status in ("unverified", "assumed") and status != row[0]["status"]:
            from endless import plan_items
            plan_items.require_gate(item_id, f"move to {status}", to=status)
        # E-1993: `submitted` means "planned, awaiting approval" by every route
        # to it — `task submit`, the plan-attach promotion, and this one — so it
        # needs a plan, already stored or arriving in this same update.
        if status == "submitted" and not (
            (plan if plan is not None else row[0]["plan"] or "").strip()
        ):
            # No TSV row (E-1993). NO-REPORT, like `task submit`'s twin of
            # this gate: the plan is the work, and attaching it submits the task
            # by itself.
            raise agent_help.no_report(
                f"Cannot set {task_id_display(item_id)} to submitted: it has no "
                f"plan. {NOTHING_CHANGED}",
                f"Write the plan and attach it with endless task update "
                f"{task_id_display(item_id)} --plan-file <path>, which submits "
                f"the task by itself",
                text=(
                    f"Cannot set {task_id_display(item_id)} to submitted: it has no "
                    f"plan. What is approved is the plan; a description only says "
                    f"what the task is.\n"
                    f"  Attach one — it moves the task to submitted by itself:\n"
                    f"      endless task update {task_id_display(item_id)} --plan-file <path>"
                ),
            )

    # Reject a maybe-phase task gaining (or keeping) a parent. Only evaluate
    # when this update touches phase or parent_id — an unrelated edit must not
    # be blocked just because the row already violates (the pre-rule data set
    # stays editable). Evaluate the *effective* state: the incoming flag wins,
    # else the existing row value. PARENT_NONE (0) means "make root" → None.
    # This single check covers `update <maybe> --parent X` and
    # `update <child> --phase maybe`, while the atomic `--phase next --parent Y`
    # promote+parent combo stays legal.
    if phase is not None or parent_id is not None:
        effective_phase = phase if phase is not None else row[0]["phase"]
        if parent_id is not None:
            effective_parent = None if parent_id == PARENT_NONE else parent_id
        else:
            effective_parent = row[0]["parent_id"]
        _reject_maybe_with_parent(effective_phase, effective_parent)

    # E-2120 removed the plan-edit auto-revisit (E-1762). It flipped a
    # terminal-status task to `revisit` whenever its plan text actually changed,
    # inferring "the work needs redoing" from an edit that, on a finished task,
    # usually records what shipped. That inference was calibrated when such an
    # edit was rare and therefore suspicious; the discovery rules in
    # `docs/guide/tasks.md` now REQUIRE a session to record grown scope on the
    # task it folded work into, so the common case inverted and the inference
    # became wrong more often than right.
    #
    # It also fired a user-owned edge. `{From: Assumed, To: Revisit, Actor:
    # ActorUser, "reopens — finished work found wrong"}` in
    # internal/taskstatus/transitions.go (with twins from Confirmed and
    # Completed) is the transition it drove, and `revisit` cannot reach a
    # terminal status again — so documenting what shipped destroyed the
    # verification the user had granted, recoverable only by walking the task
    # back through underway/unverified for them to re-close by hand.
    #
    # Reopening keeps its explicit spelling, `--status revisit`, and stays the
    # user's to make. The edges are untouched; only the inference is gone.

    # E-1993 dropped a `ready` task's approval on any material edit of its plan
    # prose. E-2280 moved what is approved to the plan ITEMS: a prose edit is no
    # longer material, and the reset lives in plan_items.unapprove_if_material,
    # which fires when the item set stops matching its approved baseline.
    #
    # A description edit never changes status. It used to reset a pre-work task
    # to `untriaged` (E-1845), because the description was the spec triage and
    # approval were judged against. It is not the spec any more — the plan is —
    # so that reset is gone rather than retargeted.
    plan_attached = plan is not None and plan.strip() != ""

    # E-1994: a plan a primed session drafted for its own task is challenged
    # before it lands. Refuses with the objections, writing nothing.
    if plan_attached and not (row[0]["plan"] or "").strip():
        _challenge_drafted_plan(item_id, row[0], plan)


    # E-1913: `--keep-status` holds the status across EVERY auto-transition, not
    # only the one guarded above. The plan-attach promotion (a pre-judgment task
    # + non-empty --plan → `submitted`) is the one that used to leak through: it
    # lives in the Go executor, and the flag has no field in the event payload
    # to travel in. So cross the boundary in the vocabulary the executor already
    # speaks — send the current status, and its "caller wins" branch (the same
    # one an explicit --status uses) stands down.
    #
    # Pinned ONLY when the promotion would actually fire. A status field is not
    # inert in the executor: whenever one is present it also rewrites
    # `completed_at`, so pinning
    # unconditionally would restamp the completion time of a `confirmed` task
    # whose plan text was merely typo-fixed. `status is None` is not re-checked
    # here: passing both --status and --keep-status was rejected at the top of
    # this function.
    keep_status_pin = (
        keep_status
        and plan_attached
        and row[0]["status"] in _PRE_JUDGMENT_STATUSES
    )

    # E-2203: an agent's plan-attach promotion is refused while either rating
    # is unset — given in this call or already on the task. The plan is still
    # written; the status is pinned exactly as --keep-status pins it, and the
    # refusal is raised once the write has landed.
    promotion_refused = False
    if (
        status is None and not keep_status
        and row[0]["status"] in _PRE_JUDGMENT_STATUSES
        and _agent_promotion_held(
            task_type if task_type is not None else row[0]["type"],
            row[0]["status"], plan,
        )
    ):
        held_ratings, _ = _resolve_ratings(row[0], complexity, risk)
        promotion_refused = bool(
            ratings.missing(held_ratings["complexity"], held_ratings["risk"])
        )

    # Build the fields map for the event payload, plus an ordered list of
    # (name, old, new) tuples for change-output rendering.
    fields = {}
    changes: list = []

    def _add(name: str, new_value):
        fields[name] = new_value
        changes.append((name, row[0][name], new_value))

    if status is not None:
        _add("status", status)
    elif keep_status_pin or promotion_refused:
        # Deliberately not _add(): this writes back the status the row already
        # has, purely to make the executor stand down. Nothing changed, so
        # rendering "Status: unplanned -> unplanned" would misreport the update.
        fields["status"] = row[0]["status"]

    if phase is not None:
        _add("phase", phase)

    if title is not None:
        _add("title", title)

    if description is not None:
        _add("description", description)

    if plan is not None:
        _add("plan", plan)
        _mirror_task_doc(item_id, "plan", plan)

    if parent_id is not None:
        _add("parent_id", parent_id if parent_id > 0 else None)

    # E-1813: a rating is a field edit and nothing more. The tier-1 advance to
    # `ready` that stood here is gone on purpose — status routing is the plan
    # and approve, never a rating value.
    for axis, value in (("complexity", complexity), ("risk", risk)):
        value = ratings.normalize(value)
        if value is not None:
            _add(axis, None if value == ratings.NONE else value)

    if outcome is not None:
        _add("outcome", outcome)
        _mirror_task_doc(item_id, "outcome", outcome)

    if reason is not None:
        _add("reason", reason)
        _mirror_task_doc(item_id, "reason", reason)

    if becomes is not None and (becomes or None) != row[0]["becomes"]:
        _add("becomes", becomes or None)

    if task_type is not None:
        valid_types = task_types.TASK_TYPES
        if task_type not in valid_types:
            raise agent_help.no_report(
                f"Invalid task type {task_type!r}. "
                f"Valid: {', '.join(valid_types)}",
                "Pick a listed type and retry",
            )
        # Map to the event payload key, which uses the column name
        # "type" (renamed in the row dict via the SELECT alias would
        # collide with Python's `type` builtin in the function-arg
        # signature; the wire field is "type").
        fields["type"] = task_type
        changes.append(("type", row[0]["type"], task_type))

    # E-1544: research-gate fires on update only when --type research is
    # being set in this update (regardless of the task's current type).
    # Effective parent = the new --parent if changing, else the existing
    # parent_id from the row. PARENT_NONE (0) means "make root" → None.
    #
    # E-1562: the gate reads the justification row, not prose. One given in
    # this update wins; otherwise the stored one satisfies it — so a task that
    # was research before can be retyped to research again without restating
    # why, and `--clear justification` in the same call leaves nothing to pass.
    if task_types.is_("requires_justification", task_type):
        if parent_id is not None:
            effective_parent = None if parent_id == PARENT_NONE else parent_id
        else:
            effective_parent = row[0]["parent_id"]
        effective_justification = (
            justification if justification is not None
            else row[0].get("justification")
        )
        _research_gate_check(effective_parent, effective_justification)

    # E-1562: justification is its own content. Writing it replaces the row —
    # an ordinary write, so rewording one is not a collision — and "" (from
    # `--clear justification`) deletes it, on any type.
    if justification is not None:
        if justification.strip():
            _require_justifiable_type(
                task_type if task_type is not None else row[0]["type"])
        _add("justification", justification)
        _mirror_task_doc(item_id, "justification", justification)

    if notes is not None:
        _add("notes", notes)
        _mirror_task_doc(item_id, "notes", notes)

    if brief is not None:
        _add("brief", brief)
        _mirror_task_doc(item_id, "brief", brief)

    if context is not None:
        _add("context", context)
        _mirror_task_doc(item_id, "context", context)

    if analysis is not None:
        _add("analysis", analysis)
        _mirror_task_doc(item_id, "analysis", analysis)

    if no_release:
        fields["no_release"] = True
        changes.append(("no_release", "no", "yes"))

    # E-2787: "inherit" is the CLI's word for clearing the task's own
    # delivery; the wire carries "".
    if delivery is not None:
        _add("delivery", "" if delivery == deliveries.INHERIT else delivery)
    if pr_url is not None:
        _add("pr_url", pr_url)
    if waiting_on is not None:
        _add("waiting_on", normalize_waiting_on(waiting_on))
    if denial is not None:
        _add("denial", denial)
        _mirror_task_doc(item_id, "denial", denial)

    if not fields and release_join.action == "none":
        raise agent_help.no_report(
            "Nothing to update. Specify at least one flag.",
            "Pass at least one field flag and retry",
        )

    if fields:
        emit_event(
            kind="task.fields_updated",
            entity_type="task",
            entity_id=str(item_id),
            payload={"fields": fields},
        )
    # A release this creates belongs to the task's project, the one
    # _decide_release_on_update chose it in, never cwd's (E-2216).
    from endless import releases
    releases.apply(item_id, release_join, db.scalar(
        "SELECT p.name FROM live_tasks t JOIN projects p ON p.id = t.project_id "
        "WHERE t.id = ?", (item_id,)))

    # E-2120: audience-gate the status render. An agent is shown the fields it
    # ASKED to change; a status entry it did not ask for — the E-1993
    # plan-edit reset, the plan-attach promotion — is a completed, correct
    # transition it can do nothing about, and every one of them got relayed to
    # the user as if it were news, spending the scarcest resource in the loop.
    # Rewording that output was tried (E-1859) and did not take: the stimulus is
    # the PRESENCE of agent-addressed text about a status, not its phrasing, so
    # the fix has to be the audience gate rather than a third rewrite.
    #
    # A human running the command interactively still sees all of it, unchanged
    # — there the status line and the advisory below are the useful part.
    #
    # `status is None` is the whole "did it ask for this" test: an explicit
    # --status is a field the agent named, and every other status entry in
    # `changes` was inferred from some other edit.
    #
    # The gate is `agent_help.agent_facing()` rather than a fourth spelling of
    # the same question — E-1966, E-2006 and E-2097 each folded a competing
    # spelling into that one function.
    agent_reading = agent_help.agent_facing()
    rendered = (
        [c for c in changes if c[0] != "status"]
        if agent_reading and status is None
        else changes
    )

    # Header title reflects the new title if it was changed in this update.
    header_title = fields.get("title", row[0]["title"]) or row[0]["description"]
    _emit_field_changes(item_id, header_title, rendered)

    # E-2203: the plan and every other field have landed; the promotion has
    # not. Refused as an error, not a note, so the agent cannot carry on as if
    # the task were submitted.
    if promotion_refused:
        _refuse_unrated_promotion(item_id, {
            a: fields.get(a, row[0][a]) for a in ratings.AXES
        })

    # E-1813: a task promoted to `submitted` by attaching a plan was not
    # submitted through `task submit`, which is the route that demands ratings.
    # Since E-2203 an agent is refused that promotion unrated (above), so what
    # reaches here unrated is a person's — and the rater job proposes ratings
    # for it, which the note says rather than asking them to originate any.
    promoted = (
        status is None and not keep_status and plan_attached
        and row[0]["status"] in _PRE_JUDGMENT_STATUSES
    )
    if promoted:
        _nudge_unrated(item_id, *(
            fields.get(a, row[0][a]) for a in ratings.AXES
        ))

    # E-1772: nudge toward `endless task report` on an agent's wind-down. Only
    # when this update actually set a status; effective_outcome covers the
    # "outcome authored earlier, status flipped now" workflow the same way the
    # completed-gate above does.
    if status is not None:
        _maybe_emit_report_reminder(
            item_id, row[0]["status"], status, bool(effective_outcome and effective_outcome.strip())
        )


def _decide_release_on_update(item_id: int, row: dict, phase: str | None,
                              task_type: str | None, release: int | None,
                              no_release: bool):
    """What `task update` does about releases (E-2687).

    An explicit `--release` joins whatever the phase; otherwise only a move
    INTO `now` or `urgent` from another phase runs auto-join, so re-saving a
    task that is already at `now` never joins it to anything.
    """
    from endless import releases
    project_id = db.scalar(
        "SELECT project_id FROM live_tasks WHERE id = ?", (item_id,))
    effective_type = task_type if task_type is not None else row["type"]
    effective_phase = phase if phase is not None else row["phase"]
    if release is not None:
        return releases.decide(project_id, effective_type, effective_phase,
                               release=release, no_release=no_release,
                               task_id=item_id)
    promoted = (phase is not None and phase in releases.JOINING_PHASES
                and row["phase"] not in releases.JOINING_PHASES)
    if no_release or not promoted:
        return releases.Join()
    return releases.decide(project_id, effective_type, effective_phase,
                           task_id=item_id,
                           verb=f"move {task_id_display(item_id)} to {effective_phase}")


def _nudge_unrated(item_id: int, complexity: str | None, risk: str | None):
    """One line saying a task just promoted to `submitted` is unrated, and
    who rates it. Silent when both are already set."""
    unrated = ratings.missing(complexity, risk)
    if not unrated:
        return
    flags = " ".join(f"--{a} <low|medium|high>" for a in unrated)
    click.echo(
        f"{task_id_display(item_id)} is submitted without "
        f"{' or '.join(unrated)}; the rater job proposes "
        f"{'it' if len(unrated) == 1 else 'them'} on its next run, or set "
        f"{'it' if len(unrated) == 1 else 'them'} now with "
        f"`endless task update {task_id_display(item_id)} {flags}`."
    )


def _agent_promotion_held(task_type: str | None, status: str,
                          plan: str | None) -> bool:
    """Would this plan attach promote a task an AGENT is writing (E-2203)?

    True when an agent attaches a non-empty plan to a task at a pre-judgment
    status — the promotion the rating rule holds back. Epics are exempt: their
    status is derived from their children, not approved and ratified. A person
    attaching a plan is never held; the rater job rates for them.
    """
    return (
        bool((plan or "").strip())
        and status in _PRE_JUDGMENT_STATUSES
        and not task_types.has("deliverable", "descendants", task_type)
        and agent_help.agent_facing()
    )


def _format_timestamp(ts: str) -> str:
    """Format an ISO timestamp as '2026-04-19 2:35 pm'."""
    if not ts:
        return ""
    try:
        dt = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S")
        return dt.strftime("%Y-%m-%d %-I:%M %p").lower()
    except ValueError:
        return ts


def _task_landings(item_id: int) -> list:
    """All landing rows for a task, newest first (E-1478).

    Landing is append-only — `endless worktree land` writes one
    task_landings row per land — so a task can have more than one.

    No branch column: E-2108 retired it. The task branch is `task/<id>`
    (ED-1587), so a landing that wanted to name it can construct it from the
    id the caller already has.
    """
    return db.query(
        "SELECT merge_commit_sha, landed_at "
        "FROM task_landings WHERE task_id = ? "
        "ORDER BY landed_at DESC, id DESC",
        (item_id,),
    )


# --- landedness (E-2095) ---------------------------------------------------
#
# Task status answers "what did we decide about this work". It is routinely read
# as "is this code on the base branch", and it answers neither that nor whether
# the record is still authoritative. E-2089 measured the cost: E-1115 sat
# `assumed` with its fix on an unlanded branch, so the same bug was found and
# fixed a second time fourteen days later as E-1395.
#
# The verdict is NOT computed here. It comes from monitor.TaskLandedness via
# `session-query task-landedness`, the sibling of the probe behind `task
# unsettled` — Python resolves tasks to branch names and renders; Go decides.
#
# The branch name is CONSTRUCTED from the task id (`worktree_cmd.task_branch`,
# ED-1587), never looked up. E-2108 retired `task_landings.branch` for exactly
# that reason, so a task whose worktree is long gone can still be asked about.


def _landedness_probe(root: Path, branches: list[str]) -> list[dict]:
    """Return the Go landedness verdict for each branch, in the same order.

    One subprocess for the whole batch, like `_unsettled_probe`: `task unlanded`
    asks about every finished task in the project, and a per-task invocation
    would make it visibly slow.

    Branch-based rather than path-based, which is the difference from its
    neighbour. `task unsettled` asks about a directory that exists; this asks
    whether a TASK's work reached the base branch, and the answers that matter
    most come from tasks whose worktree has been reaped.
    """
    if not branches:
        return []
    detail = ""
    for binary in _landedness_binaries():
        result = subprocess.run(
            [binary, "session-query", "task-landedness",
             "--project-root", str(root), *branches],
            capture_output=True, text=True,
        )
        if result.returncode != 0:
            detail = result.stderr.strip() or f"exited {result.returncode}"
            continue
        import json
        try:
            return provenance.rows_of(json.loads(result.stdout))
        except ValueError as exc:
            detail = f"unreadable probe output: {exc}"
    return [_landedness_failure(b, detail or "endless-go not found on PATH")
            for b in branches]


def _landedness_binaries() -> list[str]:
    """The endless-go builds to try, best first.

    The worktree's own build leads when there is one, for E-1891's reason: the
    worktree's Python is already what runs here, so the worktree's Go is its
    coherent partner, and it is what lets the branch that ADDS a session-query
    subcommand run before that subcommand lands. Outside a self-dev worktree
    there is no candidate and this is just the PATH-resolved global.

    No --db context: this probe opens no database. Its answer is entirely in the
    repository (E-1766/E-2087), which is why it needs no schema baseline to agree
    with and cannot be wrong about which one it got.
    """
    from endless import config
    out: list[str] = []
    worktree_bin = config.worktree_endless_go()
    if worktree_bin is not None and worktree_bin.is_file():
        out.append(str(worktree_bin))
    found = shutil.which("endless-go")
    if found and found not in out:
        out.append(found)
    return out


def _landedness_failure(branch: str, detail: str) -> dict:
    """The verdict for a probe that could not run at all.

    UNDETERMINED, never clean, and never raised. `task show` must not die
    because a git probe failed, and a failure that rendered as "never landed"
    would be the exact defect E-1940 removed — an answer nobody could obtain
    rendering identically to a verified one.
    """
    return {
        "branch": branch,
        "branch_exists": False,
        "base": "",
        "unlanded_count": 0,
        "unlanded_log": [],
        "undetermined": True,
        # Not interrupted: endless-go could not be reached at all, which is a
        # failure however the process ended.
        "interrupted": False,
        "probe_error": f"endless-go: {detail}",
    }


def _landedness_for(item_ids: list[int], root: Path | None) -> dict[int, dict]:
    """Probe each task's branch in `root`; return {task id: verdict}.

    A `root` of None means the repository could not be located, which is
    UNDETERMINED — the caller renders it as unknown, never as clean.
    """
    if not item_ids:
        return {}
    from endless.worktree_cmd import task_branch
    branches = [task_branch(i) for i in item_ids]
    if root is None:
        return {i: _landedness_failure(b, "the project's repository path could "
                                          "not be resolved")
                for i, b in zip(item_ids, branches)}
    return dict(zip(item_ids, _landedness_probe(root, branches)))


def _project_repo_root(project_id: int) -> Path | None:
    """The registered filesystem root of a project, or None when it has none.

    Its own lookup rather than worktree_cmd._project_root because that one
    answers for the CURRENT directory's project, and `task unlanded --all`
    surveys projects the user is not standing in.
    """
    row = db.query("SELECT path FROM projects WHERE id = ? LIMIT 1", (project_id,))
    if not row or not row[0]["path"]:
        return None
    from endless.project_path import resolved
    return resolved(row[0]["path"])


def _task_project(item_id: int, verb: str) -> tuple[int, str, Path]:
    """(project_id, name, repository root) of the project that OWNS the task.

    E-2405. A command that creates or locates one task's worktree takes the
    repository from the task, never from cwd: from cwd, a spawn of another
    project's task made its worktree and branch in the wrong repository, ran
    the wrong project's hook, and tagged its events for the wrong ledger.

    A registered path that is missing, or is not a directory on this machine
    (registered elsewhere, or the checkout moved), is refused rather than
    falling back to cwd — falling back is the bug. REPORT: which directory is
    the project is a statement only the machine's owner can make.
    """
    rows = db.query(
        "SELECT p.id, p.name, p.path FROM live_tasks t "
        "JOIN projects p ON p.id = t.project_id WHERE t.id = ?",
        (item_id,),
    )
    if not rows:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )
    project_id, name = rows[0]["id"], rows[0]["name"]
    root = _project_repo_root(project_id)
    if root is None or not root.is_dir():
        tid = task_id_display(item_id)
        where = ("has no registered path" if root is None
                 else f"is registered at {config.tilde(root)}, which is not a "
                      f"directory here")
        raise agent_help.report(
            f"Cannot {verb} {tid}: its project {name} {where}. "
            f"{NOTHING_CHANGED}",
            f"where project {name}'s checkout is on this machine, so it can be "
            f"registered there",
        )
    return project_id, name, root


def _foreign_project_rows(proj_name: str) -> list[tuple[str, str]]:
    """A `Project` row when the task's project is not cwd's (E-2405), so a
    spawn or prime run from one project that worked in another says so."""
    from endless.project_path import project_name_for_cwd
    if project_name_for_cwd(config.resolution_cwd()) == proj_name:
        return []
    return [("Project", proj_name)]


# The landing line's negative forms, and the budget they are written to.
#
# HARD 60 characters including the label, because these are read in split panes
# and a status field that wraps looks broken in a way a long TITLE does not — a
# title is user content and obviously continues, a field value is not. Any future
# case that cannot fit sheds detail to `task unlanded` rather than wrapping.
#
# `never` is the VALUE of the field and stays in BOTH negative cases; the clause
# after the dash qualifies it. A reader scanning a column of these matches one
# word to learn the verdict and only then reads the detail, and the two cases
# must not look like different verdicts when they are the same one.
#
# `unknown` is the third value and is never `never`: a probe that could not run
# has not established that the work did not land. Rendering it as `never` would
# be the failure E-1940 removed — an answer that could not be obtained rendering
# identically to a verified one.
LANDING_LINE_BUDGET = 60

# The population whose landedness `task show` states rather than implies, and
# that `task unlanded` surveys: work that both happened and is finished.
#
# From the Go registry (E-1891), not typed out here. Neither parent group answers
# the question alone, and the two exclusions are for opposite reasons —
# `unverified`/`unreviewed` are reported but not finished, so their work is
# SUPPOSED to be sitting on a branch; `declined`/`obsolete` are finished but
# abandoned, so "never" is the usual answer and says nothing.
_REPORTED_TERMINAL_STATUSES = frozenset(statuses.get("reported-terminal"))


def _open_post_land(item) -> list[dict]:
    """A `landed` task's open post-land items (E-2444); [] for any other."""
    if item["status"] != "landed":
        return []
    from endless import plan_items
    return plan_items.post_land_state(item["id"])["open"]


def _post_land_lines(item) -> list[str]:
    """One line per open post-land item of a `landed` task, for `task show`."""
    return [f"{it['label']} {it['statement']} — open; record it with "
            f"`endless task reconcile E-{item['id']}`"
            for it in _open_post_land(item)]


def _landing_line(landings: list, probe: dict | None) -> str:
    """The one-line landedness verdict for a task (E-2095).

    `landings` wins when it is non-empty: a recorded landing is a fact, and the
    probe is not consulted at all — which is also what keeps the common case free
    of a git call.
    """
    if landings:
        return _format_landed_line(landings)
    if probe is None:
        return "unknown — landedness could not be probed"
    if probe.get("base_error"):
        if probe.get("interrupted"):
            return "unknown — base resolution interrupted"
        return "unknown — base branch unresolved"
    if probe.get("probe_error"):
        # The gitProbeError's own shape is "<git command>: <detail>"; the line
        # carries the command and sheds the detail, which `--json` still has.
        command = str(probe["probe_error"]).split(":", 1)[0].strip() or "the probe"
        # Never "failed" about a git child that was killed because its parent
        # was: the verdict is the same, but the sentence would be false about a
        # healthy repository somebody pressed Ctrl-C in (E-2113).
        verb = "interrupted" if probe.get("interrupted") else "failed"
        return f"unknown — {command} {verb}"
    count = probe.get("unlanded_count") or 0
    if count:
        noun = "commit" if count == 1 else "commits"
        return f"never — {count} unlanded {noun}"
    return "never"


def _format_landed_line(landings: list) -> str:
    """Render the most recent landing as 'TS  shortsha  (landed N times)'.

    Caller guarantees `landings` is non-empty and newest-first. The
    '(landed N times)' suffix appears only when more than one landing exists.
    """
    latest = landings[0]
    sha = (latest["merge_commit_sha"] or "")[:7]
    parts = [_format_timestamp(latest["landed_at"])]
    if sha:
        parts.append(sha)
    if len(landings) > 1:
        parts.append(f"(landed {len(landings)} times)")
    return "  ".join(parts)


def brief_text(content: str | None, limit: int | None) -> str | None:
    """Truncate `content` to `limit` characters, appending a single `…` (E-2126).

    `limit is None` means "not in brief mode" and returns the content untouched.
    A field at or under the limit is returned WHOLE with no ellipsis, so the
    absence of `…` reliably means "not truncated". Truncation happens on the
    decoded string, before any serialization, so no JSON escape sequence can be
    split across the cut.
    """
    if content is None or limit is None or len(content) <= limit:
        return content
    return content[:limit] + "…"


def _children_by_type(item_id: int) -> dict[str, int]:
    """Direct children of `item_id` counted by type slug (E-2126).

    One grouped query rather than fetching every child row, so the count is
    available on every render without paying for the list. Ordered by
    descending count, ties broken alphabetically by type, so the dominant kind
    reads first and both the human line and the JSON object are deterministic.
    `task_tree`, so a removed child is not counted and a live grandchild whose
    own parent was removed IS — it renders under this task now, so it counts
    under it (E-2161). Matching the `children` list, which reads the same view
    the same way.

    A child with no `type_id` counts under `untyped` rather than under the empty
    string the join produces. Older rows really do carry a null type, and the
    empty string renders as `4 ` in the human line and as a `""` key in JSON —
    both of which read as a bug rather than as a fact about the data. `untyped`
    is not a task type slug, so it cannot collide with a real one.
    """
    rows = db.query(
        "SELECT COALESCE(tt.slug, 'untyped') AS type, COUNT(*) AS n "
        "FROM task_tree t "
        "LEFT JOIN task_types tt ON tt.id = t.type_id "
        "WHERE t.effective_parent_id = ? "
        "GROUP BY tt.slug",
        (item_id,),
    )
    return {
        r["type"]: r["n"]
        for r in sorted(rows, key=lambda r: (-r["n"], r["type"]))
    }


def _children_summary(by_type: dict[str, int]) -> str | None:
    """The `Children:` value — `3 todo` when one type, `5 tasks (3 todo, 2
    bugfix)` when mixed, None when there are none (E-2126). None means "omit the
    line", matching how a large field's placeholder behaves when it is empty."""
    if not by_type:
        return None
    total = sum(by_type.values())
    if len(by_type) == 1:
        slug, n = next(iter(by_type.items()))
        return f"{n} {slug}"
    breakdown = ", ".join(f"{n} {slug}" for slug, n in by_type.items())
    return f"{total} tasks ({breakdown})"


def _echo_field_placeholder(label, val, name, content, show, flag):
    """One-line `Name: N chars (--flag to display)` for a large field that is
    present but hidden. Rendered with the header `label`/`val` styling so it
    groups with the other single-line `Label: value` fields above Description.
    Nothing when the field is empty or is being shown in full below (E-1601)."""
    if not content or show:
        return
    click.echo(
        f"{label(name)} {val(f'{len(content)} chars')} "
        + click.style(f"({flag} to display)", dim=True)
    )


class _ColorProxy(io.TextIOBase):
    """A stdout stand-in whose `isatty()` returns a fixed value, so click.echo's
    ANSI auto-strip follows an explicit color decision instead of whether the
    real destination is a terminal (E-1746).

    Under `--paged` the real destination is a pipe to `less` (isatty() false),
    yet a terminal sits on the far side of the pager, so color must be forced
    ON — the git-pager model. Wrapping the pager pipe in a proxy that reports
    `isatty()==True` makes every downstream `click.echo` preserve its color
    without threading a `color=` argument through ~30 call sites. Conversely,
    `--no-color` on a real TTY sets the proxy's tty to False so header/label
    colors are stripped too, not just the markdown fields."""

    def __init__(self, dest, tty: bool):
        self._dest = dest
        self._tty = tty

    def write(self, s):
        return self._dest.write(s)

    def flush(self):
        try:
            self._dest.flush()
        except Exception:
            pass

    def isatty(self):
        return self._tty


def _render_markdown_field(content: str) -> str | None:
    """Colorize markdown `content` to ANSI via `endless-go markdown render`
    (E-1746). Returns the rendered ANSI, or None if the binary can't be resolved
    or the render fails — the caller then falls back to the plain text so
    `task show` never breaks on a rendering hiccup."""
    from endless.event_bridge import _resolve_endless_go
    try:
        binary = _resolve_endless_go()
    except click.ClickException:
        return None
    # Width for table layout. get_terminal_size honors COLUMNS and the
    # controlling tty even when our stdout is a pipe to `less` (E-1775).
    width = shutil.get_terminal_size().columns
    try:
        result = subprocess.run(
            [binary, "markdown", "render", "--width", str(width)],
            input=content, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def _echo_field_body(content: str, color: bool):
    """Emit a large field's body — colorized markdown when `color`, else the raw
    plain text (E-1746). Rendering failures degrade to plain text."""
    if color:
        rendered = _render_markdown_field(content)
        if rendered is not None:
            # rstrip: the renderer's trailing newline plus the caller's own
            # blank-line framing would otherwise double up.
            click.echo(rendered.rstrip("\n"))
            return
    click.echo(content)


def _echo_large_section(title: str, content: str | None, show: bool, color: bool = False):
    """Multi-line `— Title —` section carrying the full body, shown only when
    its flag is set; the hidden form is the single-line placeholder grouped with
    the header fields (see `_echo_field_placeholder`). Nothing when empty or
    gated off (E-1601). When `color`, the body is rendered as colorized markdown
    (E-1746)."""
    if not content or not show:
        return
    click.echo()
    click.echo(click.style(f"— {title} —", fg="cyan"))
    _echo_field_body(content, color)


def _delivery_for_show(item_id: int, type_slug: str) -> dict | None:
    """The task's delivery state for `task show` (E-2787), or None when Go
    cannot say: a show never fails over a line it could have left out."""
    from endless import pr_cmd
    try:
        return pr_cmd.task_state(item_id)
    except (click.ClickException, OSError, ValueError):
        return None


def _delivery_shown(d: dict | None) -> bool:
    """Whether the delivery says something the task's type does not already:
    the task or its project chose it, or the work goes outside Endless."""
    if not d:
        return False
    return d["delivery_source"] != "type" or d["submits_externally"] \
        or bool(d.get("pr_url"))


def detail_item(
    item_id: int,
    show_description: bool = True,
    show_content: Iterable[str] = (),
    show_children: bool = False,
    agent: bool = False,
    as_json: bool = False,
    paged: bool = False,
    no_color: bool = False,
    brief: int | None = None,
):
    """Show full detail for a task.

    `show_content` names the content (E-1531: plan, analysis, outcome, reason,
    notes — any task_content name) whose full body the human and agent renders
    show; every other populated one collapses to a character count. JSON is
    ungated.

    `brief` is the `--brief[=N]` preview length in characters, or None for the
    normal full-body render (E-2126). It means ONE thing in all three formats —
    previews, not bodies — so it wins over every display flag: under `--brief`
    every body field renders truncated whether or not its flag was passed, and a
    flag that would have pulled a full body yields a preview instead.

    `show_children` lists EVERY direct child, in all three render paths (JSON,
    agent, human). It used to exclude `status = 'confirmed'` — and only that one
    status, so an epic rendered its `obsolete` and `declined` children while
    dropping the ones that were verified and landed. E-1906 vanished from
    `task show E-1785 --children` that way while four obsolete children stayed,
    which inverts what an epic nearing completion needs to see: the confirmed
    children ARE the progress (E-1911).
    """
    # Raw `tasks`, NOT live_tasks (E-1929). This is the payoff for retaining a
    # removed row: `task show E-NNN` on an id that is now a hole explains itself
    # — who filed it, what it said, that it was removed — instead of erroring as
    # if the id had never existed. Every OTHER read here goes through live_tasks.

    row = db.query(
        "SELECT t.id, t.title, t.description, t.phase, t.status, "
        "COALESCE(tt.slug, '') AS type, "
        "t.parent_id, t.created_at, t.updated_at, "
        "t.completed_at, t.sort_order, t.removed, "
        f"{ratings.select_sql('t')}, "
        "t.project_id, p.name as project_name "
        "FROM tasks t "
        "JOIN projects p ON t.project_id = p.id "
        "LEFT JOIN task_types tt ON tt.id = t.type_id "
        "WHERE t.id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )

    # The task's content rows, keyed by name onto the row (E-1531). Every name
    # the vocabulary declares is present, None when the task has none of it, so
    # the renders below index any name without asking whether it exists.
    content = db.task_content(item_id)
    content_slugs = content_names.slugs()
    item = dict(row[0])
    for slug in content_slugs:
        item[slug] = content.get(slug)
    show_content = frozenset(show_content)
    if brief is not None:
        show_content = frozenset(content_slugs)
    landings = _task_landings(item_id)
    # Landedness (E-2095), resolved once for all three output modes. Only for
    # finished work, and only when no landing was recorded: a recorded landing is
    # already the answer, and probing anything else would pay a git call to say
    # something the status has not claimed. `None` means "not asked", which
    # `_landing_line` never sees, because the line is not rendered then either.
    landedness = None
    if not landings and item["status"] in _REPORTED_TERMINAL_STATUSES:
        landedness = _landedness_for(
            [item_id], _project_repo_root(item["project_id"])).get(item_id)
    # Authority (E-2095), resolved once for all three output modes: is this
    # record still the one to quote? The status line is already on screen and is
    # demonstrably not enough — it is read as provenance, not as a caveat.
    superseded_display = [f"E-{i}" for i in superseded_by_map([item_id]).get(item_id, ())]
    duplicates_display = [f"E-{i}" for i in duplicates_map([item_id]).get(item_id, ())]
    caveat = authority.for_task(item["status"], superseded_display, duplicates_display)
    caveat_line = authority.banner(caveat, task_id_display(item_id))
    # Session provenance (E-1866): who created the task and who else touched it.
    # Resolved once here so all three output modes report the same facts.
    touches = _attach_liveness(_session_touches(item_id))
    creator = _creating_session(touches)
    # One grouped query, resolved once for all three output modes (E-2126):
    # children are structure, so every render advertises how many there are and
    # of what kind, whether or not --children was passed to list them.
    children_by_type = _children_by_type(item_id)
    # Open questions park a task (E-1993): it cannot be claimed or spawned
    # until each is answered or closed, so every render says so up front.
    open_questions = _open_questions_for_show(item_id)
    # E-2787: the task's resolved delivery, asked of Go (it reads the project's
    # config). Shown when it says something beyond the type's default.
    item["_delivery"] = _delivery_for_show(item_id, item["type"])

    if as_json:
        import json
        out = {
            "id": f"E-{item['id']}",
            "title": item["title"],
            "project": item["project_name"],
            "type": item["type"],
            "phase": item["phase"],
            # E-2787: always present when it could be read; null otherwise.
            "delivery": item["_delivery"],
            "status": item["status"],
            # E-1956/E-1185: emitted ungated (a terminal status is a display
            # rule; this is data) and always present, so an absent key never has
            # to be read as "not replaced" / "not a duplicate".
            "superseded_by": superseded_display,
            "duplicates": duplicates_display,
            # E-2095: the same fact the agent banner carries, as a key rather
            # than a repeated line — nothing truncates JSON by lines. Null means
            # the record IS straightforwardly authoritative, so an absent caveat
            # never has to be inferred from silence.
            "authority": (
                caveat.as_json(task_id_display(item_id)) if caveat
                else {"authoritative": True, "kind": None, "reason": "",
                      "see": [], "summary": ""}
            ),
            "parent": f"E-{item['parent_id']}" if item["parent_id"] else None,
            "created": item["created_at"],
            # Session provenance (E-1866). `created_by` is null for a task filed
            # outside any session; `touched_by` is ordered most-recent-touch-first,
            # matching the human block.
            "created_by": _session_json(creator) if creator else None,
            "touched_by": [_session_json(t) for t in touches],
            "updated": item["updated_at"],
            "confirmed": item["completed_at"] or None,
            "landed": (
                {
                    "landed_at": landings[0]["landed_at"],
                    "merge_commit_sha": landings[0]["merge_commit_sha"],
                    "count": len(landings),
                }
                if landings else None
            ),
            # E-2095: `landed: null` means only "no landing was recorded", which
            # is why it never sufficed. This carries the probe's answer — the
            # branch, whether it exists, what it still holds, and any failure that
            # made the verdict unknown — for the same population the human line
            # renders. Null when the question was not asked (unfinished work, or
            # a landing already on record).
            "landedness": (
                {
                    "summary": _landing_line(landings, landedness),
                    **landedness,
                }
                if landedness is not None else None
            ),
            # E-2444: a `landed` task's open post-land items; null otherwise.
            "open_post_land": (
                [{"label": it["label"], "statement": it["statement"],
                  "verdict": it.get("verdict")} for it in _open_post_land(item)]
                if item["status"] == "landed" else None
            ),
            "complexity": item["complexity"],
            "risk": item["risk"],
            # Bodies are UNGATED here (E-2126). The display flags gate the human
            # renderer; a machine format that withheld populated content behind
            # a flag the consumer did not know to pass returned an empty-looking
            # task and gave `null` two meanings. `null` now means exactly one
            # thing on these keys — the field is empty — so a consumer can
            # branch on it. One key per content name (E-1531), so a name added
            # to the vocabulary appears here with no edit. `--brief` truncates rather than omits, keeping a
            # populated field a string in every mode.
            "description": brief_text(item["description"] or None, brief),
            **{slug: brief_text(item[slug] or None, brief) for slug in content_slugs},
            # `<field>_chars` is the TRUE character count of the stored value —
            # never the truncated preview's — present for every body field,
            # always an integer, and 0 when the field is empty (E-2126). Never
            # null: a nullable count would force every consumer to null-check
            # before summing, and would spend `null` on a second meaning inside
            # the very change whose purpose is to give it exactly one. The
            # invariant a consumer can rely on: `<field>_chars == 0` if and only
            # if `<field>` is null.
            "description_chars": len(item["description"] or ""),
            **{f"{slug}_chars": len(item[slug] or "") for slug in content_slugs},
            # Children are always advertised as a count; the full list stays
            # gated behind --children (E-2126). Always present, so 0 / {} says
            # "childless" rather than an absent key leaving it unsaid.
            "children_count": sum(children_by_type.values()),
            "children_by_type": children_by_type,
            # E-1993: always present, so [] says "not parked on questions".
            "open_questions": [
                {"id": f"EQ-{q['id']}", "series": q["series"],
                 "question": q["question"]}
                for q in open_questions
            ],
            # E-1929: the row is retained after `task remove`, so a consumer must
            # be able to tell a removed task from a live one. Always present, so
            # the absence of the key never reads as "live".
            "removed": bool(item["removed"]),
        }
        if show_children:
            children = db.query(
                "SELECT id, COALESCE(title, description) as title, status, phase "
                "FROM task_tree WHERE effective_parent_id = ? "
                "ORDER BY sort_order",
                (item_id,),
            )
            out["children"] = [
                {"id": f"E-{c['id']}", "title": c["title"],
                 "status": c["status"], "phase": c["phase"]}
                for c in children
            ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    if agent:
        if caveat_line:
            click.echo(caveat_line)
            click.echo()
        click.echo(f"# E-{item['id']} {item['title']}")
        if item["removed"]:
            # First line after the title, before anything else (E-1929): every
            # field below describes a task that no longer exists, and an agent
            # that skims must not act on it.
            click.echo("removed=true")
        click.echo(f"project={item['project_name']}")
        # E-1956: key=value rather than the human view's parenthetical, so the
        # line stays parseable — but on the status line, not buried in `links=`,
        # because a terminal status read without it is misleading on its own.
        superseded_ids = superseded_by_map([item_id]).get(item_id)
        rb_str = (
            " superseded_by=" + ",".join(f"E-{i}" for i in superseded_ids)
        ) if superseded_by_note(item["status"], superseded_ids) else ""
        duplicate_ids = duplicates_map([item_id]).get(item_id)
        dup_str = (
            " duplicates=" + ",".join(f"E-{i}" for i in duplicate_ids)
        ) if duplicates_note(item["status"], duplicate_ids) else ""
        # Where tier= used to sit, but ALWAYS present, `unrated` included
        # (E-1813): tier was invisible for ~98% of tasks because it rendered
        # only when set, and an agent cannot propose a rating it cannot see is
        # missing.
        rating_str = "".join(
            f" {a}={ratings.display(item[a])}" for a in ratings.AXES
        )
        click.echo(f"type={item['type']} phase={item['phase']} "
                    f"status={item['status']}{rb_str}{dup_str}{rating_str}")
        if _delivery_shown(item["_delivery"]):
            d = item["_delivery"]
            click.echo(f"delivery={d['delivery']} delivery_source={d['delivery_source']}"
                       + (f" pr={d['pr_url']}" if d.get("pr_url") else "")
                       + (f" waiting_on={d['waits']['label']}" if d["waits"].get("label") else ""))
        if open_questions:
            click.echo(f"open_questions={len(open_questions)} "
                       f"(parked: not claimable or spawnable until answered)")
        if item["parent_id"]:
            click.echo(f"parent=E-{item['parent_id']}")
        links = _flatten_relations(item_id)
        if links:
            link_str = ",".join(f"E-{r['id']} ({r['rel']})" for r in links)
            click.echo(f"links={link_str}")
        click.echo(f"created={item['created_at']}")
        # Session provenance (E-1866). Each entry mirrors the human block's row
        # order — relation, session, its active task, state — so the two read the
        # same: 'revisited ES-996 (E-1833) [idle]'. Most recent touch first.
        if creator:
            click.echo(f"created_by={_session_ref(creator)}")
        if touches:
            touch_str = ",".join(
                f"{t['rel_slug'] or 'touched'} {_session_ref(t)} [{t['state']}] "
                f"{_liveness_text(t, styled=False)}"
                for t in touches
            )
            click.echo(f"touched_by={touch_str}")
        click.echo(f"updated={item['updated_at']}")
        if item["completed_at"]:
            click.echo(f"confirmed={item['completed_at']}")
        for line in _post_land_lines(item):
            click.echo(f"post_land_open={line}")
        if landings:
            click.echo(f"landed={_format_landed_line(landings)}")
        elif landedness is not None:
            click.echo(f"landed={_landing_line(landings, landedness)}")
            for c in landedness.get("unlanded_log") or ():
                click.echo(f"unlanded {c}")
        # Large fields collapse to a char marker unless their flag is set, so
        # `task show --agent` stays token-cheap on tasks whose outcome is a large
        # deliverable; pass --<name> to pull the body (E-1601). `--brief`
        # upgrades the bare count to a readable preview (E-2126): the field
        # counts as shown, so the marker gives way to a truncated section.
        for slug in content_slugs:
            if item[slug] and slug not in show_content:
                click.echo(f"{slug}_chars={len(item[slug])}")
        # Children counted on the same rule as analysis_chars= — emitted only
        # when there are some to count (E-2126).
        if children_by_type:
            click.echo(f"children_count={sum(children_by_type.values())}")
            click.echo("children_by_type=" + ",".join(
                f"{slug}:{n}" for slug, n in children_by_type.items()))
        if (show_description or brief is not None) and item["description"] \
                and item["description"] != item["title"]:
            click.echo(f"\n## Description\n{brief_text(item['description'], brief)}")
        if open_questions:
            click.echo("\n## Open questions")
            for q in open_questions:
                click.echo(f"EQ-{q['id']} {q['question']}")
        for slug in content_slugs:
            # E-2280: the plan renders its items first, then its prose.
            if slug == "plan" and slug in show_content:
                items_text = _plan_items_text(item_id, agent=True)
                if items_text:
                    click.echo(f"\n## Plan items\n{items_text}")
            if slug in show_content and item[slug]:
                click.echo(f"\n## {content_names.label(slug)}\n{brief_text(item[slug], brief)}")
        if show_children:
            children = db.query(
                "SELECT id, COALESCE(title, description) as title, status, phase "
                "FROM task_tree WHERE effective_parent_id = ? "
                "ORDER BY id",
                (item_id,),
            )
            if children:
                click.echo("\n## Children")
                for c in children:
                    click.echo(f"E-{c['id']} {c['phase']} {c['status']} {c['title']}")
        if caveat_line:
            # Identical to the opening line, not a variation on it: whichever
            # end a truncating pipe leaves has to be sufficient alone (E-2097).
            click.echo()
            click.echo(caveat_line)
        return

    # Human-readable output. Color decision (E-1746): honor --no-color; else
    # color when stdout is a TTY, OR when we spawn the pager ourselves — a real
    # terminal sits on the far side of `less`, so the pipe's isatty()==false
    # must not disable color (the git-pager model; the trap glow falls into).
    color = (not no_color) and (sys.stdout.isatty() or paged)

    pager = None
    if paged:
        pager = subprocess.Popen(
            # -R preserve color, --mouse wheel scroll, -F quit if it fits one
            # screen. No -X (can suppress mouse-init; less 668 doesn't need it).
            ["less", "-R", "--mouse", "-F"],
            stdin=subprocess.PIPE, text=True,
        )
        dest = pager.stdin
    else:
        dest = sys.stdout

    try:
        # Route the whole render through a proxy whose isatty()==color so every
        # click.echo strips/keeps ANSI per the decision above, with no color=
        # argument threaded through the ~30 header/section call sites.
        with contextlib.redirect_stdout(_ColorProxy(dest, color)):
            _render_detail_human(
                item, landings, item_id,
                landedness=landedness,
                caveat_line=caveat_line,
                show_description=show_description,
                show_content=show_content,
                show_children=show_children,
                color=color,
                touches=touches,
                creator=creator,
                brief=brief,
                children_by_type=children_by_type,
                open_questions=open_questions,
            )
    finally:
        if pager is not None:
            try:
                pager.stdin.close()
            except BrokenPipeError:
                pass
            pager.wait()


def _render_detail_human(
    item, landings, item_id,
    landedness: dict | None,
    caveat_line: str | None,
    show_description: bool,
    show_content: frozenset[str],
    show_children: bool,
    color: bool,
    touches: list[dict],
    creator: dict | None,
    brief: int | None = None,
    children_by_type: dict[str, int] | None = None,
    open_questions: list[dict] | None = None,
):
    """Emit the human-readable `task show` detail to the current stdout. Split
    from detail_item so the whole render can run under a color/pager proxy
    (E-1746). Multiline markdown fields (description and every content name)
    are colorized when `color`. `show_content` names the content shown in full
    (detail_item has already widened it to everything under `--brief`). `touches`/`creator` are the session provenance
    detail_item already resolved for every output mode (E-1866). `brief` is the
    `--brief[=N]` preview length: it wins over every display flag, rendering all
    four bodies truncated rather than gated (E-2126). `landedness` is the probe
    verdict detail_item resolved, or None when the question does not apply to
    this task (E-2095). `caveat_line` is the agent authority banner, emitted
    identically as the first and last line, or None (E-2095)."""
    children_by_type = children_by_type or {}
    # --brief means previews, not bodies — one meaning in every format, so it
    # reveals a gated field rather than merely shortening a revealed one.
    if brief is not None:
        show_description = True
    col_w = 11  # width of label column (longest: "Confirmed:" = 10 + 1 space)
    label = lambda s: click.style(f"{s:<{col_w}}", fg="cyan")
    val = lambda s: click.style(str(s), fg="white", bold=True)

    # Both multi-line bullet blocks are measured up front so they can share one
    # label column and read as siblings rather than two ragged lists (E-1866).
    links = _flatten_relations(item_id)
    bullet_w = max(
        _bullet_label_width(r["rel_label"] for r in links),
        _bullet_label_width(t["rel_label"] for t in touches),
    )

    click.echo()
    if caveat_line:
        click.echo(caveat_line)
        click.echo()
    click.echo(click.style("Task Detail", fg="green", bold=True))
    click.echo(click.style("───────────", dim=True))

    # E-1929: `task remove` retains the row, and this command is the one place it
    # is still visible. Say so LOUDLY and FIRST — the fields below describe a task
    # that no longer exists, and reading them as current is the whole risk of
    # retaining it.
    if item["removed"]:
        click.echo(click.style("⊘ REMOVED — this task no longer exists.", fg="red", bold=True))
        click.echo(click.style(
            "  Its id is retained so nothing can be re-filed under it.", dim=True))

    click.echo(f"{label('ID:')} {val(task_id_display(item['id']))}")
    click.echo(f"{label('Title:')} {val(item['title'])}")
    click.echo(f"{label('Project:')} {val(item['project_name'])}")
    type_text = val(item['type'])
    if _is_plan_task(item["type"]):
        # E-2664: what the plan task becomes once its plan is approved.
        becomes = _becomes_slug(item["id"])
        type_text += click.style(
            f" (becomes {becomes} when approved)" if becomes
            else " (becomes: not yet proposed)", dim=True)
    click.echo(f"{label('Type:')} {type_text}")
    click.echo(f"{label('Phase:')} {val(item['phase'])}")
    # E-1956: a terminal status reads as the end of the story, so when the task
    # was superseded that fact rides along with it rather than living only in
    # the 'This task:' block below. Dim: it annotates the status, it is not a
    # second value competing with it. E-1185 adds `duplicates` on the same rule —
    # a task closed BECAUSE it duplicated another has exactly that problem.
    status_note = status_notes(
        item["status"],
        superseded_by_map([item_id]).get(item_id),
        duplicates_map([item_id]).get(item_id),
    )
    click.echo(
        f"{label('Status:')} {val(item['status'])}"
        + click.style(status_note, dim=True)
    )
    if open_questions:
        n = len(open_questions)
        click.echo(
            f"{label('Parked:')} "
            + click.style(f"{n} open question{'s' if n != 1 else ''} — not "
                          f"claimable or spawnable until answered",
                          fg="yellow", bold=True)
        )
    if _delivery_shown(item.get("_delivery")):
        d = item["_delivery"]
        src = {"task": "", "project": " (project default)", "type": " (type default)"}
        parts = [f"{val(d['delivery'])}{click.style(src.get(d['delivery_source'], ''), dim=True)}"]
        if d.get("pr_url"):
            parts.append(f"pull request {val(d['pr_url'])}")
        if d["waits"].get("label"):
            parts.append(f"waiting on {val(d['waits']['label'])}")
        click.echo(f"{label('Delivery:')} " + click.style(" · ", dim=True).join(parts))
    # Always rendered, `unrated` included (E-1813): tier's line appeared only
    # when set, which made it invisible for ~98% of tasks.
    click.echo(
        f"{label('Ratings:')} "
        + click.style(" · ", dim=True).join(
            f"{a} {val(ratings.display(item[a]))}" for a in ratings.AXES
        )
    )
    if item["parent_id"]:
        click.echo(f"{label('Parent:')} {val(task_id_display(item['parent_id']))}")
    created_line = f"{label('Created:')} {val(_format_timestamp(item['created_at']))}"
    if creator:
        created_line += click.style(" by ", dim=True) + val(_session_ref(creator))
    click.echo(created_line)
    if item["updated_at"] and item["updated_at"] != item["created_at"]:
        click.echo(f"{label('Updated:')} {val(_format_timestamp(item['updated_at']))}")
    if item["completed_at"]:
        click.echo(f"{label('Confirmed:')} {val(_format_timestamp(item['completed_at']))}")
    # E-2095: for finished work this line is ALWAYS rendered. It used to appear
    # only when a task_landings row existed, so "landed before landings were
    # recorded" and "the branch still holds the work" both rendered as nothing —
    # absence doing work it cannot do.
    if landings or landedness is not None:
        click.echo(f"{label('Landed:')} {val(_landing_line(landings, landedness))}")
    for line in _post_land_lines(item):
        click.echo(f"{label('Post-land:')} {val(line)}")
    # A hidden large field collapses to a single-line `Name: N chars` placeholder
    # grouped here with the other Label: value fields; its full body (when the
    # matching flag is set) renders as a multi-line section after Description
    # (E-1601). One per content name, in the vocabulary's display order, which
    # puts Analysis before Plan: pre-plan design content (E-999).
    for slug in content_names.slugs():
        _echo_field_placeholder(label, val, f"{content_names.label(slug)}:", item[slug],
                                slug in show_content, f"--{slug}")
    # Children are structure, so they are advertised as a count here whether or
    # not --children was passed to list them below — the same shape as a large
    # field's placeholder, and omitted entirely when there are none (E-2126).
    children_line = _children_summary(children_by_type)
    if children_line:
        click.echo(f"{label('Children:')} {val(children_line)}")
    # Links last: multi-line blocks sit below the single-line fields (E-1477).
    # 'Sessions:' follows 'This task:' as its session-side peer (E-1866).
    _echo_links_section(item_id, min_width=bullet_w, links=links)
    _echo_sessions_section(touches, min_width=bullet_w)

    # Multi-line sections after Description: Description first, then the full
    # bodies of any large field whose flag is set (otherwise its placeholder
    # showed above).
    if show_description and item["description"] and item["description"] != item["title"]:
        click.echo()
        click.echo(click.style("— Description —", fg="cyan"))
        _echo_field_body(brief_text(item["description"], brief), color)

    # Context is the description's other half — why the task exists — so when
    # it is shown (--context, --all-fields) it renders directly after it, ahead
    # of the structure below (E-1993). Every kind the vocabulary declares before
    # it renders there too, in order: Justification, on a research or
    # brainstorm task, is why the work could not be inline (E-1562).
    #
    # `.get`, not `[...]`: the item carries one key per name the vocabulary
    # declares, and the vocabulary comes from whichever endless-go answered. In
    # a worktree branched before `context` existed that is an older binary, so
    # there is no key — and no context to show.
    content_slugs = content_names.slugs()
    leading = (content_slugs[:content_slugs.index("context") + 1]
               if "context" in content_slugs else ())
    for slug in leading:
        _echo_large_section(content_names.label(slug), brief_text(item.get(slug), brief),
                            slug in show_content, color)

    if open_questions:
        from endless.question_cmd import question_id_display
        click.echo()
        click.echo(click.style("— Open questions —", fg="yellow"))
        for q in open_questions:
            click.echo(f"{question_id_display(q['id']):<8} {q['question']}")

    # Children occupy slot 2 — the position Analysis would take if it rendered —
    # whether or not any of the four surrounding sections actually render
    # (E-2126). Structure first: the flag-gated long prose goes last, where it
    # cannot push the task's shape off-screen.
    if show_children:
        children = db.query(
            "SELECT id, COALESCE(title, description) as title, status, phase "
            "FROM task_tree WHERE effective_parent_id = ? "
            "ORDER BY id",
            (item_id,),
        )
        click.echo()
        click.echo(click.style("— Children —", fg="cyan"))
        if children:
            _render_flat_table(children)
        else:
            click.echo("(none)")

    for slug in content_slugs:
        if slug in leading:
            continue  # rendered after the description, above
        # E-2280: the plan renders its items first, then its prose.
        if slug == "plan" and slug in show_content:
            items_text = _plan_items_text(item_id)
            if items_text:
                click.echo()
                click.echo(click.style("— Plan items —", fg="cyan"))
                click.echo(items_text)
        _echo_large_section(content_names.label(slug), brief_text(item[slug], brief),
                            slug in show_content, color)

    click.echo()
    if caveat_line:
        # The closing half of the bracket, byte-identical to the opening one:
        # whichever end a `head -N` or `tail -N` leaves must be sufficient alone.
        click.echo(caveat_line)
        click.echo()


def _plan_items_text(item_id: int, *, agent: bool = False) -> str:
    """A task's plan items with their latest verdicts and answers, or "":
    a wrapped table with a glyph legend for a person, states in words for an
    agent (E-2353)."""
    from endless import plan_items
    rows = plan_items.items(item_id)
    if not rows:
        return ""
    if agent:
        return plan_items.render_items_words(rows)
    return plan_items.render_items(rows)


# The spawn handoff is generated, not stored (E-1469). Per-task variables
# (id, title) plus runtime context (the spawning pane, the spawning session's
# task) are merged into the embedded `handoff` template at spawn time. The
# rendering lives in `endless-go template render` (E-1565); this module
# shells out per render.


def _branch_for_worktree(wt_path) -> str | None:
    """Current git branch of a worktree, or None if it can't be read."""
    import subprocess
    try:
        out = subprocess.run(
            ["git", "-C", str(wt_path), "branch", "--show-current"],
            capture_output=True, text=True, check=True,
        )
        return out.stdout.strip() or None
    except Exception:
        return None



# The collapsed bucket every terminal status folds into in the children-state
# breakdown (E-1567): todo/bugfix land on confirmed/assumed, research/epic on
# completed (E-1577/E-1537 §3), and obsolete/declined are universal terminals.
# A bucket label, not a status — which is why it is appended below rather than
# living in the registry.
_TERMINAL_BUCKET = "terminal"

# Finished-or-abandoned work. One set, two readers: the children-state
# breakdown collapses these into _TERMINAL_BUCKET, and relation rows colour
# them green (E-1477). E-1891 collapsed the second reader's byte-identical
# copy — `_RELATION_TERMINAL_STATUSES` — into this name.
_TERMINAL_STATUSES = frozenset(statuses.get("terminal"))

# Display order for the children-state breakdown: the non-terminal statuses in
# lifecycle progression, then the collapsed terminal bucket last.
#
# E-1891: derived, not typed. This tuple used to omit `submitted`, so a
# submitted child was counted in the "(N total)" suffix but rendered no bucket —
# the breakdown silently failed to reconcile, contradicting this very comment.
# taskstatus asserts that `children-state-order` and `terminal` partition the
# vocabulary, so every status now has exactly one bucket by construction.
_CHILDREN_STATE_ORDER = statuses.get("children-state-order") + (_TERMINAL_BUCKET,)


def _children_state(parent_id: int) -> str:
    """Return a pre-formatted children-state breakdown for an epic handoff.

    Groups the task's direct children by status, collapses all terminal
    statuses into a single ``terminal`` bucket, and renders the non-empty
    buckets in lifecycle order followed by a total, e.g.
    ``"2 unplanned, 3 ready, 1 underway, 4 terminal (10 total)"``.
    A single bucket still gets the total: ``"3 ready (3 total)"``. With no
    children it returns ``"no children yet"``. See E-1567.

    Direct children by task_tree.effective_parent_id (E-2161): the breakdown
    describes what the claiming session will find under the epic, which is where
    those tasks render, not what parent_id literally says. The Go twin
    (internal/claimhandoffcmd/claimhandoff.go) counts the same way — the two
    render the same line and must not disagree.
    """
    rows = db.query(
        "SELECT status, count(*) AS n FROM task_tree WHERE effective_parent_id = ? "
        "GROUP BY status",
        (parent_id,),
    )
    counts: dict[str, int] = {}
    total = 0
    for row in rows:
        status = row["status"]
        n = row["n"]
        total += n
        bucket = _TERMINAL_BUCKET if status in _TERMINAL_STATUSES else status
        counts[bucket] = counts.get(bucket, 0) + n
    if total == 0:
        return "no children yet"
    parts = [
        f"{counts[bucket]} {bucket}"
        for bucket in _CHILDREN_STATE_ORDER
        if counts.get(bucket)
    ]
    return f"{', '.join(parts)} ({total} total)"


def render_handoff(spawned_id: int, title: str,
                   worktree_path: str | None = None,
                   branch: str | None = None,
                   task_type: str | None = None,
                   parent_id: int | None = None,
                   primed: bool = False,
                   drafting: bool = False) -> str:
    """Render the spawn handoff for a task by invoking `endless-go template render`.

    The handoff is mostly boilerplate (orient, read the guide + plan, default
    interaction rules, closing); only the task id, title, and the task's
    worktree/branch vary. Generating it means
    agents no longer author prompts, so prompt-vs-plan drift cannot occur.
    See E-1469. E-1565 moved the rendering surface from Python's
    string.Template to Go's text/template — Python builds the var map and
    shells out per render. E-1566 split the single template into
    per-type variants under `handoff/{todo,bugfix,research,epic}.md.tmpl`;
    unknown or null `task_type` falls back to the todo variant. The child
    count is universal — per E-1552, every variant includes a conditional
    line naming the count when nonzero.

    E-2074 removed the `bg=True` variant along with background agents. It
    rendered a headless-agent preamble telling the agent to work the task, flip
    it to `unverified`, and stop, since nobody was watching the window.

    E-1968 removed the `respawn=True` variant along with `task spawn --reopen`.
    It rendered a distinct interrogative handoff for a task being reopened into
    a FRESH session, summarizing the prior session's outcome and last status
    snapshot. Reopening now resumes the prior session's actual transcript
    (`session goto <ref> --resume --revisit`), which needs no summary of itself.

    `primed` (E-1994) prepends `handoff/prime` — read in, ask, then wait — to
    the type's own handoff, which the session follows once resumed. Only
    `task prime` passes it, so a session a person started never gets the
    stop-and-wait clause. `drafting` tells that clause the task has no plan to
    read and the session is to draft one.
    """
    import json
    import subprocess
    from endless.event_bridge import _resolve_endless_go

    # Each type has its own handoff; an absent or unknown type renders todo's.
    effective_type = task_type if task_type in task_types.TASK_TYPES else "todo"
    child_rows = db.query(
        "SELECT count(*) AS n FROM task_tree WHERE effective_parent_id = ?",
        (spawned_id,),
    )
    child_count = child_rows[0]["n"] if child_rows else 0

    vars_payload = {
        "spawned_id": spawned_id,
        "label_prefix": _hierarchical_label_prefix(spawned_id, parent_id),
        "title": title,
        # E-1822: the shared handoff/_mechanics partials branch on task_type,
        # so the type must travel as a var — not only as the choice of which
        # per-type template to render. `effective_type` (not the raw arg) so an
        # unknown/absent type resolves to the same `todo` the template pick does.
        "task_type": effective_type,
        "worktree_path": worktree_path or "<task worktree>",
        "branch": branch or "<task branch>",
        "child_count": child_count,
        "children_state": _children_state(spawned_id),
        # E-1953: whether this project runs the minimizer's report channel. A
        # project that switched it off must not be handed the reporting
        # instructions at all — they would cost every spawned session a per-turn
        # model round trip that nothing enforces and nothing reads.
        "report_gate": _report_gate_on(),
        # E-2687: release guidance renders only in a project that opted in.
        "releases": _releases_on_for_task(spawned_id),
        "drafting": drafting,
        "framing_suffices": _framing_suffices(effective_type),
        # E-2664: the do type a plan task is proposed to become, or "".
        "becomes": _becomes_slug(spawned_id) or "",
    }
    binary = _resolve_endless_go()
    # Rendered for the spawned task's own project, not whichever project the
    # spawn was run from (E-2684): from another project's worktree, rendering
    # by cwd read that project's templates and materialized missing ones into
    # it, committing a file there that the spawn had nothing to do with.
    project_rows = db.query(
        "SELECT p.name FROM live_tasks t JOIN projects p ON p.id = t.project_id "
        "WHERE t.id = ?",
        (spawned_id,),
    )
    project_args = ["--project", project_rows[0]["name"]] if project_rows else []

    def _render(template_name: str) -> str:
        result = subprocess.run(
            [binary, *config.go_db_context_args(), "template", "render",
             *project_args, template_name],
            input=json.dumps(vars_payload),
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            # endless-go classified this itself (internal/templatecmd goes
            # through internal/refusal), so its stderr already carries a verdict
            # at both ends and is relayed verbatim. A missing template or a
            # Python/Go skew is Endless broken, and Go says so in its own words.
            if result.stderr.strip():
                raise agent_help.relay(result.stderr, exit_code=result.returncode)
            raise agent_help.fault(
                f"endless-go template render exited {result.returncode} and said "
                f"nothing."
            )
        return result.stdout

    body = _render(f"handoff/{effective_type}")
    if primed:
        return _render("handoff/prime") + body
    return body


def _becomes_slug(item_id: int) -> str | None:
    """The do type plan task `item_id` is proposed to become (E-2664), or None."""
    rows = db.query(
        "SELECT tt.slug FROM live_tasks t JOIN task_types tt "
        "ON tt.id = t.becomes_type_id WHERE t.id = ?",
        (item_id,),
    )
    return rows[0]["slug"] if rows else None


def _releases_on_for_task(item_id: int) -> bool:
    """Whether the task's own project has `releases` on (E-2687).

    Read from the task's project, not cwd: a spawn renders the spawned task's
    handoff, and the Go claim handoff reads the same project's config.
    """
    from endless import releases
    project_id = db.scalar(
        "SELECT project_id FROM live_tasks WHERE id = ?", (item_id,))
    return project_id is not None and releases.enabled(project_id)


def _report_gate_on() -> bool:
    """Whether the enclosing project runs the report channel (E-1953).

    Not handoff-specific: two emitters ask this now — the spawn handoff, which
    omits the reporting instructions entirely where the channel is off, and the
    wind-down nudge (E-1966). Anything that tells a session the channel is live
    asks here first.

    Defaults to False — when no project root can be resolved, and when the
    project's config declares no minimizer block — matching the Go side: the
    channel ships off since E-2373, and a project switches it on explicitly.

    Resolved from CWD, nearest-config-wins, because that is what the Stop hook
    does (E-2030). This used to read `enclosing_project_root`, which maps a
    worktree back to the main checkout — so a worktree that had switched the
    minimizer on for itself was told the channel was off by every Python emitter
    while the Go hook held its turns against it.
    """
    from endless import config
    return config.report_gate_for_cwd()


def show_handoff(item_id: int):
    """Render the spawn handoff for a task and print it."""
    row = db.query(
        "SELECT t.id, t.title, t.parent_id, COALESCE(tt.slug, '') AS type_slug "
        "FROM live_tasks t LEFT JOIN task_types tt ON tt.id = t.type_id "
        "WHERE t.id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )
    wt = _worktree_for_task(item_id)
    click.echo(render_handoff(
        item_id,
        row[0]["title"],
        worktree_path=str(wt) if wt else None,
        branch=_branch_for_worktree(wt) if wt else None,
        task_type=row[0]["type_slug"] or None,
        parent_id=row[0]["parent_id"],
    ))


def tmux_window_name(item_id: int) -> str:
    """The tmux window name for a task: the task id, and nothing else (E-2102).

    A tab is narrow and a window name is the only per-window label the user
    sees, so it spends none of that width on a project name or a title slug the
    user already knows. Both windows Endless opens for a task — `task spawn`'s
    and `session goto --resume`'s — go through here, so the two cannot drift
    into naming the same thing differently.

    Do not reintroduce a richer format without re-checking two constraints the
    bare id satisfies by construction:

      - tmux parses ':' as session:window and '.' as window.pane in `-t`
        targets, so either character in a window name breaks
        `select-window -t <name>` / `send-keys -t <name>` even within one
        session. `E-NNNN` contains neither.
      - `internal/sandboxcmd/reapguard.go` reads window names back to decide
        which DB sandboxes to spare. Change the format and that regex changes
        with it, or a sandbox gets reaped while its window is open.
    """
    return task_id_display(item_id)


def claude_session_name(item_id: int) -> str:
    """The `claude --name` for a session Endless launches on a task (E-2181).

    A session name is an address, not a label: ListAgents lists peers by it and
    SendMessage addresses them by it. Left unnamed, Claude Code falls back to
    the cwd's basename plus a two-character disambiguator (`e-1983-f2`), which
    has to be read off a listing before anyone can address it. `e-NNNN` is the
    worktree basename without that suffix, so a person or an agent can derive
    it from the task id alone. Same argument `tmux_window_name` settled for
    windows (E-2102): the task id, and nothing else.
    """
    return f"e-{item_id}"


def _claude_binary() -> str:
    """Resolve the `claude` binary path, avoiding shell function wrappers.

    Prefers `~/.local/bin/claude` if present (the canonical install location),
    else falls back to `claude` on PATH. Used by the spawn flow.
    """
    claude_bin = os.path.expanduser("~/.local/bin/claude")
    if not os.path.exists(claude_bin):
        claude_bin = "claude"
    return claude_bin


def spawn_plan(item_id: int, project_name: str | None = None,
               worktree: str | None = None, force: bool = False,
               permission_mode: str = "auto", model: str | None = None,
               name: str | None = None, auto: bool = False,
               no_refocus: bool = False, placement: str = "first",
               tmux_session: str | None = None, out_of_order: bool = False,
               allow_open_questions: bool = False):
    """Spawn a new tmux window with Claude working on a task's prompt.

    Pre-claims the task (status flip + worktree creation) BEFORE launching
    Claude, so the spawned session lands in a worktree on a task that is
    already underway. The SessionStart hook reads
    `@endless_spawned_by` from the new tmux window and records the
    session→task binding via `BindSessionToTask` (no redundant status
    flip). See E-1274.

    The foreground path launches Claude as the tmux window's *command* via the
    `endless-go spawn-window` launcher (E-1705): the handoff is delivered as
    claude's positional prompt argument, not typed in with send-keys. Spawned
    sessions default to `--permission-mode auto` (override with `permission_mode`;
    `model`/`name` are optional claude pass-throughs). There is no plan-mode step
    — a positional prompt leaves no interactive turn to type a slash-command into.

    E-2074 removed the `bg` and `attach` parameters with background agents.
    `bg` dispatched headless via `claude --bg` instead of opening a window;
    `attach` opened a window onto an already-live one. tmux is now the only
    delivery surface, so its presence is required unconditionally below.

    `force` is DEPRECATED (E-2093). It bypassed the settled-status demotion and
    nothing else — unlike claim's `--force`, which spelled a second decision as
    well — and it still does so for one release while warning. What replaces it
    is reopening the task explicitly; the refusal below names that route.

    `auto` is the auto-spawn job's (E-1814), never a person's. It opens the
    window detached, so it does not take the user's focus, and marks it so
    SessionStart flags the session auto-spawned. The window opens in the
    task-session server's tasks session, as every spawn's does (E-2385).

    `no_refocus`, `placement` and `tmux_session` are a person's (E-2234).
    `no_refocus` opens the window detached, as `auto` does, without marking it.
    `placement` is where its tab lands: first (the default), last, or left/right
    of the target session's active window. `tmux_session` names the target
    session the way a person sees it, matched exactly; a name no session has is
    refused here, before the pre-claim, so a typo costs nothing.
    """
    import shutil
    import subprocess
    import tempfile

    # tmux is the only delivery surface (E-2074 removed the headless path), so
    # the requirement is unconditional — and REPORT, because installing tmux
    # is not something an agent does on the user's machine.
    if not shutil.which("tmux"):
        raise agent_help.report(
            "tmux is not installed",
            "installing tmux — spawn's only delivery surface — or forgoing "
            "spawning",
        )
    # The window opens on Endless's task-session server whoever asks (E-2240),
    # and nowhere else (E-2385): with it down the spawn is refused, whatever
    # tmux server the spawner is in. Also REPORT: only the user starts Endless.
    tasks = tmux_cmd.tasks_server()
    if tasks is None:
        raise agent_help.report(
            f"{tmux_cmd.NOT_RUNNING} Nothing was spawned.",
            tmux_cmd.NOT_RUNNING_DECISION,
        )
    if tmux_session is not None and not tmux_cmd.session_exists(tasks[0], tmux_session):
        raise agent_help.no_report(
            f"No session on Endless's task-session server is named "
            f"{tmux_session!r}. Nothing was spawned.",
            f"Pass --tmux-session the exact name of a session there "
            f"(`tmux -S {tasks[0]} ls` lists them), or omit it to spawn in "
            f"{tasks[1]!r}, and retry",
        )

    # Get the plan item
    row = db.query(
        "SELECT p.id, p.title, p.status, p.project_id, p.parent_id, "
        "proj.path as project_path, "
        "COALESCE(tt.slug, '') AS type_slug "
        "FROM live_tasks p "
        "JOIN projects proj ON p.project_id = proj.id "
        "LEFT JOIN task_types tt ON tt.id = p.type_id "
        "WHERE p.id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )
    item = row[0]

    title = item["title"]
    current_status = item["status"]

    if force:
        _warn_force_deprecated("spawn", item_id, current_status)

    # --worktree overrides the cd target so the spawned session starts inside
    # the worktree and reads its .claude/settings.local.json (worktree.bgIsolation
    # from 'just claude-settings-init'; the hook override that used to live there
    # too is gone since E-2166 — hooks run the installed binary everywhere).
    # tmux send-keys would not surface a bad cd, so validate up front.
    if worktree is not None:
        cd_target = os.path.abspath(os.path.expanduser(worktree))
        if not os.path.isdir(cd_target):
            raise agent_help.no_report(
                f"--worktree path does not exist or is not a directory: "
                f"{cd_target}",
                "Fix or omit --worktree and retry",
            )
    else:
        cd_target = None  # default below to the spawn-created worktree

    # Mirror claim's done-ish-status gate
    if not force and current_status in _CLAIM_REFUSED_STATUSES:
        if current_status in _REOPENABLE_TERMINAL_STATUSES:
            # E-1968 rewrote this. It used to offer two routes, and both were
            # wrong: `--reopen` is retired, and `task reopen E-NNNN` first was
            # always the worse of the two — it moves the task to `revisit`,
            # outside _CLAIM_REFUSED_STATUSES, so the follow-up plain spawn
            # proceeds with no prompt at all. The message routed the user into
            # the trap it had just warned them about. The right move on settled
            # work is to pick up the session that did it, not to start a second
            # one that cannot see its reasoning.
            # REPORT: the route out resumes the prior session, which switches
            # the user's tmux focus, and `--revisit` reopens finished work.
            # Both edges are the user's.
            raise agent_help.report(
                f"E-{item_id} is '{current_status}' — settled work. Nothing "
                f"was spawned.",
                "whether to reopen finished work and resume the session that "
                "did it, which switches the user's tmux focus",
                text=(
                    f"E-{item_id} is '{current_status}' — settled work. Pick it "
                    f"back up in the session that did it:\n"
                    f"    endless session goto E-{item_id} --resume --revisit\n"
                    f"  (--no-revisit instead, to read it back without reopening "
                    f"the task.)"
                ),
            )
        # E-2093: the demotion bypass is going, so this no longer offers
        # `--force`. It names the same route claim's refusal does — reopen
        # explicitly, then spawn normally — so the two verbs stop disagreeing
        # about what settled work costs to pick back up.
        # REPORT, for the same reason claim's twin of this refusal is: every
        # reopen route out of a settled status is a user-owned transition.
        raise agent_help.report(
            f"E-{item_id} is '{current_status}' — settled work, and spawning "
            f"would demote it to 'underway'. Nothing was spawned.",
            "whether to reopen settled work, which is a user-owned transition",
            text=(
                f"E-{item_id} is in status '{current_status}'; spawning "
                f"would demote it to 'underway'.\n"
                "  Reopen it first, then spawn normally:\n"
                f"      {_settled_reopen_route(item_id, current_status)}\n"
                f"      endless task spawn E-{item_id}"
            ),
        )

    # Refuse if another live session has already claimed the task. Passing
    # current_eid=None treats any owner as "other" — spawn never claims
    # ownership for the spawning session. The reopen path already ran its own
    # liveness guard above (it navigates instead of raising), so this
    # raise-on-conflict check is for the non-reopen spawn only.
    _check_task_ownership(item_id, current_eid=None)

    # Then refuse if any session EVER claimed it, live or not (E-1967). Order
    # matters: the live check above owns the "someone is working this right now"
    # case and says so more specifically, so it runs first.
    _check_prior_claim(item_id, current_status)

    # E-1993: a task with no plan, or with open questions, is not spawnable.
    _require_spawnable(item_id, "spawn", out_of_order=out_of_order,
                       allow_open_questions=allow_open_questions)
    # E-2280: a todo or bugfix task is spawned only with an itemized plan, so the
    # session it starts can reconcile against it. Prose-only plans already
    # `ready` are refused too (Mike: dogfood it sooner). And only with the items
    # the user approved: what it is reconciled against is what they agreed to.
    from endless import plan_items
    plan_items.require_deliverable(item_id, "spawned")
    plan_items.require_approved(item_id, "spawned")

    # Pre-claim: emit status_changed, create worktree. No session binding
    # yet — Claude hasn't started. SessionStart's @endless_spawned_by
    # path will record the binding once the new session is up.
    #
    # E-2405: all of it in the TASK's project, not cwd's — the worktree, the
    # post-worktree-create hook, and the project the events are tagged with
    # (which picks the ledger they land in). The launch below already takes
    # the project id from the task and the cwd from the worktree.
    _, proj_name, project_root = _task_project(item_id, "spawn")
    if _is_plan_task(item["type_slug"]):
        # E-2664: a plan task is planned before it is started. Its session is
        # bound by its working directory, as a primed one is, and nothing is
        # claimed: the task stays unplanned until its plan is attached, and the
        # same session claims it once approval has converted its type.
        from endless.worktree_cmd import create_task_worktree
        wt_path, created = create_task_worktree(item_id, project_root)
        click.echo(
            click.style("•", fg="cyan")
            + f" {task_id_display(item_id)} is a plan task: its session plans it "
            "with you, and claims it once you approve the plan."
        )
    else:
        wt_path, created = _perform_claim_work(
            item_id=item_id,
            title=title,
            current_status=current_status,
            target_session=None,
            proj_name=proj_name,
            project_root=project_root,
            name_project=True,
        )

    if cd_target is None:
        cd_target = str(wt_path)

    # Spawner identity for the @endless_spawned_by marker. Prefer the
    # current Endless session id; fall back to a pid-prefixed value so
    # non-Claude spawners (CLI from a plain shell) still set a non-empty
    # marker that SessionStart can key off.
    #
    # An auto-spawn (E-1814) names itself instead of resolving a session: the
    # job runs in a monitor pane, and resolution from there finds the Claude
    # session sharing the monitor's window — which did not ask for this spawn.
    # The marker is display-only (the "from" row), and a non-numeric value
    # renders no parent, which is the truth: no session spawned it (E-1815).
    spawning_session = None if auto else _current_endless_session_id()
    if auto:
        spawner_id = "auto-spawn"
    else:
        spawner_id = spawning_session or f"pid-{os.getpid()}"

    # E-2405: the spawning session tracks what it spawned, in any project.
    if spawning_session is not None:
        _record_spawned(item_id, spawning_session, proj_name)

    window_name = tmux_window_name(item_id)

    # Render the handoff from the template (no stored prompt — E-1469) and
    # write it to a temp file for tmux load-buffer. cd_target is the worktree
    # the spawned session lands in.
    handoff_text = render_handoff(
        item_id, title,
        worktree_path=cd_target,
        branch=_branch_for_worktree(cd_target),
        task_type=item["type_slug"] or None,
        parent_id=item["parent_id"],
    )
    handoff_file = tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", prefix="endless-handoff-",
        delete=False,
    )
    handoff_file.write(handoff_text)
    handoff_file.close()

    # Launch Claude as the tmux window's command via the endless-go launcher
    # (E-1705). The launcher creates the window, sets the @endless_* options
    # in-process BEFORE exec (so SessionStart's option reads never race the way
    # the old send-keys/sleep timing did), reads the handoff from the temp file
    # and passes it as claude's positional prompt, then deletes the temp file.
    # No send-keys, no plan-mode paste, no readiness sleep, and the handoff text
    # never touches a command line or the session environment.
    from endless.event_bridge import _resolve_endless_go
    binary = _resolve_endless_go()
    spawn_cmd = [
        binary, "spawn-window",
        "--claude-bin", _claude_binary(),
        "--handoff-file", handoff_file.name,
        "--permission-mode", permission_mode,
        "--task-id", str(item_id),
        "--project-id", str(item["project_id"]),
        "--spawned-by", str(spawner_id),
        "--window-name", window_name,
        "--cwd", cd_target,
    ]
    if model:
        spawn_cmd += ["--model", model]
    # An explicit --name wins; otherwise the session is named for its task
    # (E-2181), never left to Claude Code's cwd-plus-disambiguator default.
    spawn_cmd += ["--name", name or claude_session_name(item_id)]
    spawn_cmd += ["--placement", placement]
    if auto:
        spawn_cmd += ["--auto"]
    if no_refocus:
        spawn_cmd += ["--no-refocus"]
    if tmux_session is not None:
        spawn_cmd += ["--tmux-session", tmux_session]
    subprocess.run(spawn_cmd, check=True)

    # E-1428: the same aligned-label discipline `task claim` prints under, and
    # for the same reason — this used to trail the window name off the end of a
    # sentence and hang `cwd:` under it at a different indent.
    #
    # The title is not repeated here: `_perform_claim_work` printed it one
    # block up, on this same task. `Session cwd` appears only when `--worktree`
    # pointed the session somewhere other than the worktree named above, which
    # is exactly when it is news rather than the same path twice.
    click.echo("")
    click.echo(f"Spawned a Claude session on {task_id_display(item_id)}:")
    click.echo("")
    rows = [("Window", window_name)]
    if str(cd_target) != str(wt_path):
        rows.append(("Session cwd", config.tilde(cd_target)))
    _echo_labeled_rows(rows)
    click.echo("")
    click.echo("  Switch to it:")
    reach = tmux_cmd.reach_window_line(window_name, tmux_session)
    click.echo(f"      {reach or f'tmux select-window -t {window_name}'}")


def _record_spawned(item_id: int, session_id: int, proj_name: str) -> None:
    """Record `item_id` on the spawning session as relation `spawned` (E-2405).

    So the spawner's `session status` lists the task it handed off, whichever
    project the task is in, until it settles. Only a spawn from a session
    records it: a plain shell or the auto-spawn job has no session to record it
    on. Tagged with the task's project, as every other event spawn emits is.

    Best-effort: the status change and the worktree are already done, and
    refusing now would strand an underway task with no session to work it.
    """
    from endless.event_bridge import emit_event
    try:
        emit_event(
            kind="session_tasks.spawned",
            project=proj_name,
            entity_type="session_tasks",
            entity_id="0",
            payload={"process": f"__session_id={session_id}",
                     "task_ids": [task_id_display(item_id)]},
            session_id=str(session_id),
        )
    except click.ClickException as e:
        agent_help.warn.no_report(
            f"Could not record {task_id_display(item_id)} as spawned by "
            f"{session_id_display(session_id)}; the spawn itself goes ahead.",
            f"Track it by hand if you need it on this session: "
            f"endless session task add {task_id_display(item_id)}",
            text=f"note: could not record the spawned relation: {e.format_message()}",
        )


def spawn_filed_plan_task(item_id: int) -> None:
    """Spawn the session that plans a just-filed plan task (E-2664).

    Filing a plan task spawns its planning session by default, in a window that
    does not take focus. The task is filed whatever happens here, so a spawn
    that cannot happen — tmux or Endless not running, say — is a warning that
    names the spawn to run later, never a failure of the filing.
    """
    tid = task_id_display(item_id)
    try:
        spawn_plan(item_id, no_refocus=True)
    except click.ClickException as e:
        agent_help.warn.no_report(
            f"{tid} is filed, but its planning session was not spawned.",
            f"Spawn it when you can: endless task spawn {tid}",
            text=(
                f"{tid} is filed, but its planning session was not spawned:\n"
                f"  {e.format_message()}\n"
                f"Spawn it when you can:\n"
                f"    endless task spawn {tid}"
            ),
        )


# Statuses a task may be primed from (E-1994): nobody has started it. A task
# already `underway` has a session, and a settled one is finished.
_PRIMEABLE_STATUSES: frozenset[str] = frozenset(
    {"unplanned", "submitted", "ready", "revisit"}
)


def prime_task(item_id: int, permission_mode: str = "auto",
               model: str | None = None, auto: bool = False,
               placement: str = "first", out_of_order: bool = False) -> None:
    """Start a session that reads a task in now and waits for its user (E-1994).

    `task spawn`'s launch path with three differences, each the point:

      - Nothing is claimed and the status does not move. The worktree is
        created and the session binds itself from it at SessionStart, as any
        session does; the user's resume and its `task claim` start the task.
      - The plan gate is relaxed: a task with no plan is primed to DRAFT one,
        which is the read-in's most useful case. The open-question gate holds —
        a task waiting on a person is already waiting.
      - The handoff opens with `handoff/prime` (read in, ask, `session primed`,
        wait), and the window opens without taking focus (`--no-refocus`):
        nobody is meant to look yet. `placement` is where its tab lands, as for
        `task spawn`; the prime job passes auto_spawn's setting.

    Reached from the `prime` job (`--auto`) when a plan is
    attached, and from a person following claim's or spawn's no-plan refusal.
    """
    import shutil
    import subprocess
    import tempfile

    # E-2664: a plan task is spawned, not primed — its session plans it with
    # the user rather than reading in and waiting. First, before any check of
    # the machine: no state of tmux makes priming one right.
    _require_not_plan_task(item_id, "prime")

    if not shutil.which("tmux"):
        raise agent_help.report(
            "tmux is not installed",
            "installing tmux — the only surface a primed session can run in — "
            "or forgoing priming",
        )
    # A primed session's window opens where every spawn's does: on Endless's
    # task-session server, and only there (E-2385).
    if tmux_cmd.tasks_server() is None:
        raise agent_help.report(
            f"{tmux_cmd.NOT_RUNNING} Nothing was primed.",
            tmux_cmd.NOT_RUNNING_DECISION,
        )

    rows = db.query(
        "SELECT p.id, p.title, p.status, p.project_id, p.parent_id, "
        "COALESCE(tt.slug, '') AS type_slug "
        "FROM live_tasks p LEFT JOIN task_types tt ON tt.id = p.type_id "
        "WHERE p.id = ?",
        (item_id,),
    )
    if not rows:
        raise agent_help.no_report(
            f"No task found with id {item_id}", _NO_SUCH_ID_REMEDY
        )
    item = rows[0]
    tid = task_id_display(item_id)
    if item["status"] not in _PRIMEABLE_STATUSES:
        # NO_REPORT: started work already has its session; priming a second
        # would read in without that session's reasoning.
        raise agent_help.no_report(
            f"{tid} is '{item['status']}' — only a task nobody has started can be "
            f"primed ({', '.join(sorted(_PRIMEABLE_STATUSES))}). Nothing was primed.",
            f"Resume the session that holds it instead: endless session goto {tid} --resume",
        )

    # The same two refusals spawn makes, for spawn's reason: a session that
    # holds or once held this task has the reasoning a new one would lack.
    _check_task_ownership(item_id, current_eid=None)
    _check_prior_claim(item_id, item["status"])
    _require_spawnable(item_id, "prime", require_plan=False,
                       out_of_order=out_of_order)

    content = db.task_content(item_id)
    drafting = (
        not (content.get("plan") or "").strip()
        and not _has_sufficient_framing(item["type_slug"] or None, content)
    )

    # E-2405: in the task's project's repository, not cwd's.
    from endless.worktree_cmd import create_task_worktree
    _, proj_name, project_root = _task_project(item_id, "prime")
    wt_path, _created = create_task_worktree(item_id, project_root)

    handoff_text = render_handoff(
        item_id, item["title"],
        worktree_path=str(wt_path),
        branch=_branch_for_worktree(str(wt_path)),
        task_type=item["type_slug"] or None,
        parent_id=item["parent_id"],
        primed=True,
        drafting=drafting,
    )
    handoff_file = tempfile.NamedTemporaryFile(
        mode="w", suffix=".md", prefix="endless-prime-", delete=False,
    )
    handoff_file.write(handoff_text)
    handoff_file.close()

    spawner_id = "prime" if auto else (
        _current_endless_session_id() or f"pid-{os.getpid()}"
    )
    window_name = tmux_window_name(item_id)
    from endless.event_bridge import _resolve_endless_go
    spawn_cmd = [
        _resolve_endless_go(), "spawn-window",
        "--claude-bin", _claude_binary(),
        "--handoff-file", handoff_file.name,
        "--permission-mode", permission_mode,
        "--task-id", str(item_id),
        "--project-id", str(item["project_id"]),
        "--spawned-by", str(spawner_id),
        "--window-name", window_name,
        "--cwd", str(wt_path),
        # Nobody is meant to look yet: the window never takes focus.
        "--no-refocus",
        "--placement", placement,
    ]
    if drafting:
        spawn_cmd += ["--prime-draft"]
    if model:
        spawn_cmd += ["--model", model]
    subprocess.run(spawn_cmd, check=True)

    click.echo(f"Priming a session on {tid}{' (drafting its plan)' if drafting else ''}:")
    click.echo("")
    _echo_labeled_rows([
        *_foreign_project_rows(proj_name),
        ("Window", window_name),
        ("Git worktree", config.tilde(wt_path)),
        ("Status", f"{item['status']} (unchanged until you resume it and it claims)"),
    ])
    click.echo("")
    click.echo("  It reads in, asks its questions, then holds as `primed`. When ready:")
    click.echo(f"      tmux select-window -t {window_name}")


def search_tasks(
    query: str,
    project_name: str | None = None,
    show_all: bool = False,
    status_filter: list[str] | None = None,
    phase_filter: str | None = None,
    parent_id: int | None = None,
    search_plan: bool = False,
    limit: int | None = None,
    no_limit: bool = False,
    agent: bool = False,
    as_json: bool = False,
):
    """Search tasks by query string across ID, title, and description.

    The cap is applied to the fetched rows rather than pushed into SQL (E-2071):
    a `LIMIT 20` query cannot tell you it matched 60, and "20 match(es)" under a
    silently truncated table is the exact sentence that produced two false
    "no existing task" conclusions.
    """

    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    project_id, proj_name = _resolve_project(project_name)

    where = "WHERE t.project_id = ?"
    params: list = [project_id]

    if status_filter:
        placeholders = ",".join("?" for _ in status_filter)
        where += f" AND t.status IN ({placeholders})"
        params.extend(status_filter)
    elif not show_all:
        where += f" AND t.status NOT IN ({statuses.sql_list('terminal')})"
    if phase_filter:
        where += " AND t.phase = ?"
        params.append(phase_filter)
    if parent_id is not None:
        # E-2161: --parent selects on where a task RENDERS, so a live child of a
        # removed parent is listed under the ancestor it is shown under, and
        # `--parent none` means "shown at the root" rather than "parent_id IS
        # NULL" — which after a removal are no longer the same set.
        if parent_id == PARENT_NONE:
            where += " AND t.effective_parent_id IS NULL"
        else:
            where += " AND t.effective_parent_id = ?"
            params.append(parent_id)

    # Build search conditions
    like_pattern = f"%{query}%"
    search_clauses = [
        "COALESCE(t.title, '') LIKE ? COLLATE NOCASE",
        "COALESCE(t.description, '') LIKE ? COLLATE NOCASE",
    ]
    search_params = [like_pattern, like_pattern]

    # Check if query looks like a task ID (E-NNN or just NNN)
    id_query = query.strip()
    if id_query.upper().startswith("E-"):
        id_query = id_query[2:]
    try:
        task_id_num = int(id_query)
        search_clauses.append("t.id = ?")
        search_params.append(task_id_num)
    except ValueError:
        pass

    if search_plan:
        search_clauses.append(
            "EXISTS (SELECT 1 FROM task_content c WHERE c.task_id = t.id "
            "AND c.name = 'plan' AND c.content LIKE ? COLLATE NOCASE)")
        search_params.append(like_pattern)

    where += " AND (" + " OR ".join(search_clauses) + ")"
    params.extend(search_params)

    rows = db.query(
        f"SELECT t.id, t.phase, COALESCE(t.title, t.description) as title, "
        f"t.status "
        f"FROM task_tree t "
        f"{where} "
        f"ORDER BY t.updated_at DESC",
        tuple(params),
    )

    if not rows:
        if as_json:
            # E-1668: a no-match render still names the store it asked. "No
            # matches" from the wrong database reads exactly like "no matches"
            # from the right one, which is the founding incident's own shape.
            click.echo(provenance.empty_rows_json())
        elif agent:
            click.echo(f"# {proj_name}\n(no matches for '{query}')")
        else:
            click.echo(
                click.style("•", fg="cyan")
                + f" No tasks matching '{query}' in "
                + click.style(proj_name, bold=True)
            )
        return

    total = len(rows)
    rows, hidden = rowcap.cap_rows(rows, cap)

    if as_json:
        import json
        out = [
            {
                "id": f"E-{row['id']}",
                "phase": row["phase"],
                "status": row["status"],
                "title": row["title"],
            }
            for row in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    if agent:
        click.echo(f"# {proj_name} search: {query}")
        for row in rows:
            click.echo(
                f"E-{row['id']} {row['phase']} "
                f"{row['status']} {row['title']}"
            )
        rowcap.echo_footer(hidden, agent=True)
        return

    click.echo()
    click.echo(
        click.style(f"Search results for '{query}' ({proj_name}):", bold=True)
    )
    _render_flat_table(rows)
    rowcap.echo_footer(hidden)
    click.echo()
    # `total`, not len(rows): the count under a capped table has to be the count
    # of MATCHES, or the reader learns only how tall the table is.
    click.echo(click.style(f"{total} match(es)", dim=True))


def move_task(
    item_id: int | None = None,
    parent: int | None = None,
    root: bool = False,
    with_children: bool = False,
    children_of: int | None = None,
):
    """Move tasks between parents, to root, or batch-move children."""
    # Validation: must specify exactly one destination
    # Five NO-REPORT usage refusals: each one says the invocation contradicted
    # itself or left a required half out, and the next call is the whole fix.
    if not parent and not root:
        raise agent_help.no_report(
            "Must specify either --parent or --root as the destination.",
            "Fix the flag combination and retry",
        )
    if parent and root:
        raise agent_help.no_report(
            "Cannot specify both --parent and --root.",
            "Fix the flag combination and retry",
        )

    # Validation: children-of vs item_id
    if children_of and item_id:
        raise agent_help.no_report(
            "Cannot specify both item_id and --children-of.",
            "Fix the flag combination and retry",
        )
    if not children_of and not item_id:
        raise agent_help.no_report(
            "Must specify either an item_id or --children-of.",
            "Fix the flag combination and retry",
        )
    if with_children and not item_id:
        raise agent_help.no_report(
            "--with-children requires an item_id.",
            "Fix the flag combination and retry",
        )

    # Resolve target parent
    target_parent_id = None
    if parent:
        row = db.query(
            "SELECT id FROM live_tasks WHERE id = ?",
            (parent,),
        )
        if not row:
            raise agent_help.no_report(
                f"Target parent {task_id_display(parent)} not found.",
                _NO_SUCH_ID_REMEDY,
            )
        target_parent_id = parent

    bullet = click.style("•", fg="cyan")

    if children_of:
        # Verify source parent exists
        row = db.query(
            "SELECT id FROM live_tasks WHERE id = ?",
            (children_of,),
        )
        if not row:
            raise agent_help.no_report(
                f"Source parent {task_id_display(children_of)} not found.",
                _NO_SUCH_ID_REMEDY,
            )

        # Children by parent_id, not effective parent (E-2161): `--children-of`
        # re-parents the rows filed under this task, not the wider set that
        # merely renders under it.
        children = db.query(
            "SELECT id, phase FROM live_tasks WHERE parent_id = ? ORDER BY id",
            (children_of,),
        )
        if not children:
            click.echo(
                bullet
                + f" {task_id_display(children_of)} has no children to move."
            )
            return

        # Refuse up front what would refuse part-way: the moves below are one
        # event each, so a maybe-phase child found third would leave two moved.
        for child in children:
            _reject_maybe_with_parent(child["phase"], target_parent_id)

        # One task.moved per child (E-2216). This used to be a raw UPDATE, which
        # recorded nothing in the ledger and skipped the executor's parent
        # guards (cycle, same project).
        from endless.event_bridge import emit_event
        for child in children:
            emit_event(
                kind="task.moved",
                entity_type="task",
                entity_id=str(child["id"]),
                payload={
                    "old_parent_id": children_of,
                    "new_parent_id": target_parent_id,
                },
            )
        dest = task_id_display(target_parent_id) if target_parent_id else "root"
        click.echo(
            bullet
            + f" Moved {len(children)} children of "
            + f"{task_id_display(children_of)} to {dest}"
        )
        return

    # Single task move (with or without children)
    from endless.event_bridge import emit_event

    # Verify task exists
    row = db.query(
        "SELECT id, parent_id, phase FROM live_tasks WHERE id = ?",
        (item_id,),
    )
    if not row:
        raise agent_help.no_report(
            f"Task {task_id_display(item_id)} not found.", _NO_SUCH_ID_REMEDY
        )

    # A maybe-phase task cannot be moved under a parent. Moving to root
    # (target_parent_id is None) is always fine.
    _reject_maybe_with_parent(row[0]["phase"], target_parent_id)

    old_parent_id = row[0]["parent_id"]

    # Go executor handles circular reference check
    emit_event(
        kind="task.moved",
        entity_type="task",
        entity_id=str(item_id),
        payload={
            "old_parent_id": old_parent_id,
            "new_parent_id": target_parent_id,
        },
    )

    dest = task_id_display(target_parent_id) if target_parent_id else "root"
    suffix = " (with children)" if with_children else ""
    click.echo(
        bullet
        + f" Moved {task_id_display(item_id)} under {dest}{suffix}"
    )


# ── Task relations (E-957) ─────────────────────────────────────────


def link_tasks(source_id: int, target_id: int, dep_type: str):
    """Create a typed relationship between two tasks.

    `dep_type` is a display name from CANONICAL_DEP_TYPES. The function resolves
    it to (stored_type, swap) and inserts; if swap, source/target are swapped
    before insert so storage stays active-voice.
    """
    if dep_type not in CANONICAL_DEP_TYPES:
        valid = ", ".join(CANONICAL_DEP_TYPES)
        raise agent_help.no_report(
            f"Invalid relation type '{dep_type}'. Valid: {valid}",
            _RELATION_TYPE_REMEDY,
        )
    if source_id == target_id:
        raise agent_help.no_report(
            "A task cannot link to itself.",
            "Link to a different task, or drop the link",
        )
    for tid in (source_id, target_id):
        if not db.exists("SELECT 1 FROM live_tasks WHERE id = ?", (tid,)):
            raise agent_help.no_report(
                f"Task {task_id_display(tid)} not found.", _NO_SUCH_ID_REMEDY)

    stored, swap = CANONICAL_DEP_TYPES[dep_type]
    src, tgt = (target_id, source_id) if swap else (source_id, target_id)
    if stored == "ships_in":
        _require_ships_in_ends(src, tgt)

    # Friendly-duplicate pre-check: the Go UNIQUE constraint is the integrity
    # backstop, but its error is a low-level SQLite string. Detect the common
    # case here where we still hold the user's display dep_type and E-NNN
    # formatting, and raise the readable message. (The constraint still guards
    # the rare TOCTOU race.)
    #
    # A symmetric relation is one fact whichever end names it, so the reverse
    # storage order is a duplicate too — otherwise `A conflicts_with B` then
    # `B conflicts_with A` would store two rows for one conflict.
    if _dep_row(src, tgt, stored) is not None:
        # NO-REPORT, and idempotent: the relation the caller asked for exists,
        # so the state they wanted is the state there is.
        raise agent_help.no_report(
            f"{task_id_display(source_id)} is already linked to {task_id_display(target_id)} as '{dep_type}'.",
            "Nothing to do — the relation already exists",
        )

    # Emit rather than writing task_deps directly: the Go executor owns the
    # write, so the relation reaches the event pipeline and enrolls both tasks
    # in session_tasks as 'revisited'. src/tgt are already storage (active-voice)
    # order after the swap above; the executor inserts them verbatim.
    from endless.event_bridge import emit_event

    _, proj_name = _resolve_project(None)
    emit_event(
        kind="task_dep.created",
        project=proj_name,
        entity_type="task_dep",
        entity_id=str(src),
        payload={"source_id": src, "target_id": tgt, "dep_type": stored},
        prompt_verb="linked for",
    )

    click.echo(
        click.style("•", fg="cyan")
        + f" Linked: {task_id_display(source_id)} {dep_type} {task_id_display(target_id)}"
    )


def _require_ships_in_ends(src: int, tgt: int) -> None:
    """A `ships_in` row links a contributing task to a release (E-2687).

    Its target must be a `release` task and its source must not be one: the
    relation means "this work ships in that release", and a release shipping
    in a release, or work shipping in a todo, is a link that gates the wrong
    thing.
    """
    if not task_types.is_("collects_shipments", _task_type_slug(tgt)):
        raise agent_help.no_report(
            f"{task_id_display(tgt)} is not a release task, so nothing can ship "
            f"in it. {NOTHING_CHANGED}",
            "Link to a task of type release, or use blocked_by for an ordinary "
            "dependency",
        )
    if task_types.is_("collects_shipments", _task_type_slug(src)):
        raise agent_help.no_report(
            f"{task_id_display(src)} is a release task; a release does not ship "
            f"in another release. {NOTHING_CHANGED}",
            "Link the release's contributing tasks instead",
        )


def _dep_row(src: int, tgt: int, stored: str) -> tuple[int, int] | None:
    """Return the storage order of the task→task `stored` row between src and
    tgt, or None when there is none.

    Directional types match (src, tgt) only. A symmetric type (E-2164) is one
    fact whichever end names it, so it matches either order and reports the
    one actually stored.
    """
    orders = [(src, tgt)]
    if stored in SYMMETRIC_DEP_TYPES:
        orders.append((tgt, src))
    for a, b in orders:
        if db.exists(
            "SELECT 1 FROM task_deps WHERE source_type = 'task' AND source_id = ? "
            "AND target_type = 'task' AND target_id = ? AND dep_type = ?",
            (a, b, stored),
        ):
            return a, b
    return None


def unlink_tasks(source_id: int, target_id: int, dep_type: str | None = None):
    """Remove a typed relationship between two tasks.

    If `dep_type` is given, removes only that specific relation. If omitted:
      0 relations  → error
      1 relation   → remove it
      2+ relations → error listing them; require --as.
    """
    if dep_type is not None:
        if dep_type not in CANONICAL_DEP_TYPES:
            valid = ", ".join(CANONICAL_DEP_TYPES)
            raise agent_help.no_report(
                f"Invalid relation type '{dep_type}'. Valid: {valid}",
                _RELATION_TYPE_REMEDY,
            )
        stored, swap = CANONICAL_DEP_TYPES[dep_type]
        src, tgt = (target_id, source_id) if swap else (source_id, target_id)
        # Friendly no-match pre-check: the Go executor errors loudly if no row
        # matches, but with a low-level message. Raise the readable one here
        # while we still hold the user's E-NNN formatting.
        found = _dep_row(src, tgt, stored)
        if found is None:
            raise agent_help.no_report(
                f"No '{dep_type}' relation: {task_id_display(source_id)} → {task_id_display(target_id)}",
                "Nothing to unlink; confirm with endless task relations if a "
                "different type was meant",
            )
        # A symmetric row may be stored in the other order; delete the one
        # that exists rather than the one the caller happened to name.
        src, tgt = found
        # The Go executor owns the delete and records the 'revisited' touch for
        # both endpoints.
        from endless.event_bridge import emit_event

        _, proj_name = _resolve_project(None)
        emit_event(
            kind="task_dep.deleted",
            project=proj_name,
            entity_type="task_dep",
            entity_id=str(src),
            payload={"source_id": src, "target_id": tgt, "dep_type": stored},
            prompt_verb="unlinked for",
        )
        click.echo(
            click.style("•", fg="cyan")
            + f" Unlinked: {task_id_display(source_id)} no longer {dep_type} {task_id_display(target_id)}"
        )
        return

    rows = db.query(
        "SELECT source_id, target_id, dep_type FROM task_deps "
        "WHERE source_type = 'task' AND target_type = 'task' "
        "AND ((source_id = ? AND target_id = ?) OR (source_id = ? AND target_id = ?))",
        (source_id, target_id, target_id, source_id),
    )
    if not rows:
        raise agent_help.no_report(
            f"No relation between {task_id_display(source_id)} and {task_id_display(target_id)}.",
            "Nothing to unlink; confirm with endless task relations",
        )
    if len(rows) > 1:
        names = []
        for r in rows:
            names.append(_relation_display_name_from(r, source_id))
        raise agent_help.no_report(
            f"Multiple relations between {task_id_display(source_id)} and "
            f"{task_id_display(target_id)} ({', '.join(names)}). Specify --type <type>.",
            "Retry with --type naming the relation to remove",
        )

    row = rows[0]
    from endless.event_bridge import emit_event

    _, proj_name = _resolve_project(None)
    emit_event(
        kind="task_dep.deleted",
        project=proj_name,
        entity_type="task_dep",
        entity_id=str(row["source_id"]),
        payload={
            "source_id": row["source_id"],
            "target_id": row["target_id"],
            "dep_type": row["dep_type"],
        },
        prompt_verb="unlinked for",
    )
    name = _relation_display_name_from(row, source_id)
    click.echo(
        click.style("•", fg="cyan")
        + f" Unlinked: {task_id_display(source_id)} ↔ {task_id_display(target_id)} ({name})"
    )


def _relation_display_name_from(row, perspective_id: int) -> str:
    """Pick the display name for a stored row from `perspective_id`'s point of view."""
    stored = row["dep_type"]
    # Symmetric: same name regardless of perspective
    if stored in SYMMETRIC_DEP_TYPES:
        return stored
    # Asymmetric: pick swap=True when perspective is the target, swap=False when source
    want_swap = (row["target_id"] == perspective_id)
    for name, (st, swap) in CANONICAL_DEP_TYPES.items():
        if st == stored and swap == want_swap:
            return name
    return stored


def supersede_task(
    old_id: int,
    new_id: int,
    status: str | None = None,
    outcome: str | None = None,
):
    """Mark old_id as superseded by new_id: record the relation, set the status.

    `status` is what the REPLACED task becomes. None means "derive it from what
    the task is now": work already REPORTED keeps the status it earned — the
    supersession is carried by the `superseded_by` relation, and overwriting a
    true terminal would throw away which terminal it reached — while everything
    else takes the 'obsolete' default. An explicit status still wins.

    The unreported default is `superseded`, not `obsolete`: `obsolete` means "no
    longer needed, and nothing replaced it", and this function's whole job is
    recording that something did. Closing it as `obsolete` made the row assert
    both at once.
    """
    from endless.event_bridge import emit_event

    if old_id == new_id:
        raise agent_help.no_report(
            "A task cannot supersede itself.",
            "Name the actual successor and retry",
        )
    for tid in (old_id, new_id):
        if not db.exists("SELECT 1 FROM live_tasks WHERE id = ?", (tid,)):
            raise agent_help.no_report(
                f"Task {task_id_display(tid)} not found.", _NO_SUCH_ID_REMEDY)

    # Read the old row BEFORE anything is written: it decides the default status
    # and feeds the guard, and both must run while the call can still be refused
    # without leaving a half-applied relation behind.
    old_row = db.query(
        "SELECT COALESCE(title, description) as title, status "
        "FROM live_tasks WHERE id = ?", (old_id,)
    )[0]
    old_status = old_row["status"]

    if status is None:
        status = old_status if old_status in _REPORTED_STATUSES else "superseded"
    # E-1531: text given while abandoning the task is WHY — its reason, not a
    # deliverable. Reported work that keeps its status has no reason to give,
    # so its --outcome stays an outcome.
    name = "reason" if status in _ABANDONMENT_STATUSES else "outcome"
    _require_reason_for_abandonment(status, outcome)

    # "old superseded_by new" → display='superseded_by' resolves to stored='supersedes' with
    # swap=True → row stored as source=new, target=old, dep_type='supersedes' (active voice).
    try:
        link_tasks(old_id, new_id, "superseded_by")
    except click.ClickException as e:
        # `link_tasks` already refused NO-REPORT; this re-words its message in
        # the vocabulary the caller used (`replace`, not `link`) and keeps the
        # class, because the fact is the same one: the state asked for is the
        # state on the row.
        if "already linked" in str(e):
            raise agent_help.no_report(
                f"{task_id_display(old_id)} is already superseded by {task_id_display(new_id)}.",
                "Nothing to do — the supersession is already recorded",
            )
        raise

    changes = []
    # A status_changed event whose old and new are the same value would write a
    # no-op transition into the ledger and misreport a held status as a change,
    # so the held case routes any outcome through fields_updated instead — the
    # outcome still lands, the status history stays honest.
    if status != old_status:
        payload = {
            "old_status": old_status,
            "new_status": status,
            "cascade": False,
        }
        if outcome:
            payload[name] = outcome
        emit_event(
            kind="task.status_changed",
            entity_type="task",
            entity_id=str(old_id),
            payload=payload,
        )
        changes.append(("status", old_status, status))
    elif outcome:
        emit_event(
            kind="task.fields_updated",
            entity_type="task",
            entity_id=str(old_id),
            payload={"fields": {name: outcome}},
        )

    if outcome and outcome.strip():
        _mirror_task_doc(old_id, name, outcome)

    if outcome:
        changes.append((name, None, outcome))
    _emit_field_changes(
        old_id,
        old_row["title"],
        changes,
        suffix=f"(superseded by {task_id_display(new_id)})",
    )
    if status == old_status:
        # The header alone would read as "nothing happened". Say what was kept
        # and why, so the held status is visibly a decision rather than a miss.
        click.echo(click.style(
            f"  status held at {old_status!r} — reported work keeps what it "
            f"earned; the supersession is the relation.", dim=True))


def get_all_relations(item_id: int) -> dict[str, list]:
    """Return all relations for a task, keyed by display-name in fixed order.

    Each value is a list of dicts {id, title, status} for the related task.
    Empty groups are omitted from the result.
    """
    rows = db.query(
        "SELECT td.source_id, td.target_id, td.dep_type, "
        "       t_src.title as src_title, t_src.status as src_status, "
        "       t_tgt.title as tgt_title, t_tgt.status as tgt_status "
        "FROM   task_deps td "
        "JOIN live_tasks t_src ON t_src.id = td.source_id "
        "JOIN live_tasks t_tgt ON t_tgt.id = td.target_id "
        "WHERE  td.source_type = 'task' AND td.target_type = 'task' "
        "AND    (td.source_id = ? OR td.target_id = ?) "
        "ORDER BY td.dep_type, td.source_id, td.target_id",
        (item_id, item_id),
    )

    groups: dict[str, list] = {}
    for row in rows:
        is_source = (row["source_id"] == item_id)
        # Pick display name: swap=True when item is the target, swap=False when item is source
        want_swap = not is_source
        display = None
        if row["dep_type"] in SYMMETRIC_DEP_TYPES:
            # One stored row, the same name from either end (E-2164).
            display = row["dep_type"]
        for name, (stored, swap) in CANONICAL_DEP_TYPES.items():
            if display is not None:
                break
            if stored == row["dep_type"] and swap == want_swap:
                display = name
                break
        if display is None:
            # Unknown stored dep_type — surface raw value
            display = row["dep_type"]

        # The "other" task in the relation
        other_id = row["target_id"] if is_source else row["source_id"]
        other_title = row["tgt_title"] if is_source else row["src_title"]
        other_status = row["tgt_status"] if is_source else row["src_status"]
        groups.setdefault(display, []).append(
            {"id": other_id, "title": other_title, "status": other_status}
        )

    # Return in fixed display order
    ordered: dict[str, list] = {}
    for name in RELATION_DISPLAY_ORDER:
        if name in groups:
            ordered[name] = groups[name]
    # Also include any unknown dep_types at the end
    for name, items in groups.items():
        if name not in ordered:
            ordered[name] = items
    return ordered




def _relation_map(item_ids, dep_type: str, note_col: str, other_col: str) -> dict[int, list[int]]:
    """Map each id in `item_ids` to the ids on the far end of a `dep_type` row.

    `note_col` is the task_deps column holding the task the annotation lands on;
    `other_col` holds the task it points at. Joined to live_tasks so a removed
    far end is never named.

    Batched over the whole id set on purpose (E-1956): this feeds table
    renderers, which would otherwise issue one query per row.

    One query shape, parameterized, rather than one spelled-out copy per
    relation: the two callers below differ ONLY in which column is which, so a
    swap is the single mistake available here, and stating the columns as
    arguments puts that swap where it can be read side by side instead of
    diffed out of two near-identical blobs. Both column names are module-local
    constants from the two call sites; nothing user-supplied reaches the SQL.
    """
    ids = list(item_ids)
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    rows = db.query(
        f"SELECT td.{note_col} AS noted_id, td.{other_col} AS other_id "
        "FROM   task_deps td "
        f"JOIN   live_tasks t ON t.id = td.{other_col} "
        "WHERE  td.source_type = 'task' AND td.target_type = 'task' "
        f"AND    td.dep_type = ? AND td.{note_col} IN ({placeholders}) "
        f"ORDER BY td.{other_col}",
        (dep_type, *ids),
    )
    out: dict[int, list[int]] = {}
    for row in rows:
        out.setdefault(row["noted_id"], []).append(row["other_id"])
    return out


def superseded_by_map(item_ids) -> dict[int, list[int]]:
    """Map each id in `item_ids` to the ids of the tasks that supersede it.

    `old superseded_by new` is stored active-voice as (source=new, target=old,
    dep_type='supersedes'), so a task's replacements are the source_ids of the
    'supersedes' rows pointing AT it — the note lands on the TARGET.
    """
    return _relation_map(item_ids, "supersedes", "target_id", "source_id")


def duplicates_map(item_ids) -> dict[int, list[int]]:
    """Map each id in `item_ids` to the ids of the tasks it duplicates.

    E-1185. The arguments are `superseded_by_map`'s, swapped, and that is the
    whole difference: both annotate the task that gets CLOSED, but that task
    sits on the opposite end of each relation. `dupe duplicates keeper` stores
    (source=dupe, target=keeper) and it is the DUPE that is closed, so the note
    lands on the SOURCE and points at the target.
    """
    return _relation_map(item_ids, "duplicates", "source_id", "target_id")


def _supersession_note(status: str | None, ids: list[int] | None, phrase: str) -> str:
    """The inline ' (<phrase> E-NNN)' annotation for a status display, or ''.

    E-1956: rendered ONLY alongside a TERMINAL status. A terminal status is the
    one that reads as the end of the story — `obsolete` as "never happened",
    `assumed` as "done, nothing follows" — so that is exactly where dropping the
    supersession loses information a reader cannot recover from the row. An open
    task's relations are still carried by `task show`'s 'This task:' block, and
    leaving them off the open rows keeps every default listing (which excludes
    terminal statuses) rendering as it did before.
    """
    if not ids or status not in _TERMINAL_STATUSES:
        return ""
    return f" ({phrase} " + ", ".join(task_id_display(i) for i in ids) + ")"


def superseded_by_note(status: str | None, ids: list[int] | None) -> str:
    """The inline ' (superseded by E-NNN)' annotation for a status display, or ''."""
    return _supersession_note(status, ids, "superseded by")


def duplicates_note(status: str | None, ids: list[int] | None) -> str:
    """The inline ' (duplicates E-NNN)' annotation for a status display, or ''.

    E-1185: one token — `duplicates` — across the human, --agent and --json
    renderings, as `superseded_by` has. It reads as a verb phrase with the row as
    its subject: "E-986  obsolete (duplicates E-1086)".
    """
    return _supersession_note(status, ids, "duplicates")


def status_notes(
    status: str | None,
    superseded_ids: list[int] | None = None,
    duplicate_ids: list[int] | None = None,
) -> str:
    """Every inline annotation a status cell carries, in one string.

    A task can be both superseded and a duplicate; the notes compose rather than
    one winning. Ordered superseded-by first because that is the relation the
    reader has been seeing since E-1956.
    """
    return (superseded_by_note(status, superseded_ids)
            + duplicates_note(status, duplicate_ids))


def _flatten_relations(item_id: int) -> list[dict]:
    """Flatten get_all_relations into one id-ascending list, each entry carrying the
    directional, lower-cased relation label, for the unified 'Links:' rendering (E-1477)."""
    flat: list[dict] = []
    for display_name, items in get_all_relations(item_id).items():
        rel_label = RELATION_LABELS.get(display_name, display_name)
        rel = rel_label.lower()
        for d in items:
            flat.append(
                {"id": d["id"], "rel": rel, "rel_label": rel_label,
                 "status": d["status"]})
    flat.sort(key=lambda r: r["id"])
    return flat


def _bullet_label_width(labels) -> int:
    """Column width for a '- <Label>:' row in the 'This task:' / 'Sessions:'
    blocks: the longest label plus ':' plus two trailing spaces. 0 for no labels.
    Shared so the two adjacent blocks can align to one column (E-1866)."""
    widths = [len(label) for label in labels]
    if not widths:
        return 0
    return max(widths) + 1 + 2  # ':' + two trailing spaces


def _echo_links_section(
    item_id: int, min_width: int = 0, links: list[dict] | None = None,
) -> bool:
    """Emit the unified multi-line links section (E-1576): a cyan 'This task:' heading,
    then one '- '-bulleted, colored row per relation (id-ascending) — '- <Relation
    phrase>:  E-NNN [status]'. The heading supplies the subject and the leading
    directional phrase (Blocks / Blocked by / Cleans up / Cleaned up by / …) carries the
    full direction, so the row reads as a sentence about the current task. Phrases are
    left-aligned in a fixed column so the ids line up. Rows lead with a '- ' marker (not
    bare indentation) so markdown viewers that collapse leading whitespace (e.g. glow)
    still render them as a list bound to the heading. Titles are intentionally omitted to
    keep every row on one line. Emits nothing and returns False when the task has no
    relations; returns True otherwise. Shared by task show/detail and relations/deps so
    both render identically.

    `min_width` floors the label column so `task show` can align this block with the
    'Sessions:' block that follows it; `links` accepts a pre-computed row set so the
    caller can measure both blocks without querying relations twice (E-1866)."""
    if links is None:
        links = _flatten_relations(item_id)
    if not links:
        return False
    width = max(_bullet_label_width(r["rel_label"] for r in links), min_width)
    click.echo(click.style("This task:", fg="cyan"))
    for r in links:
        color = "green" if r["status"] in _TERMINAL_STATUSES else "yellow"
        label = (r["rel_label"] + ":").ljust(width)
        click.echo(
            f"- {label}{task_id_display(r['id'])} "
            f"[{click.style(r['status'], fg=color)}]")
    return True


# Label for a session_tasks row whose relation_id is NULL — a pre-E-1462
# historical touch, recorded before the relation vocabulary existed. The row
# still proves the session touched the task; only the *how* is unknown. It read
# "Touched" until E-2291 made `touched` the name of a real relation.
_UNCLASSIFIED_TOUCH_LABEL = "Unclassified"

# State shown for a touch whose session row is gone. session_tasks deliberately
# carries no FK to sessions so a "session N touched task M" record outlives the
# session (see internal/schema/schema.sql); the touch is still real history.
_MISSING_SESSION_STATE = "gone"

def _finished_session_states() -> tuple[str, ...]:
    """States meaning the session is no longer in flight.

    Rendered green in the relations block, like a terminal task status;
    everything else is in flight. Derived as the complement of the `live` group
    rather than typed out (E-2105), so a state added in Go is classified once,
    there, and lands on the right side of this line without an edit here.
    `gone` belongs with them: a touch whose session record is absent can't be
    live either.
    """
    live = session_states.get("live")
    return tuple(
        state for state in session_states.all_states() if state not in live
    ) + (_MISSING_SESSION_STATE,)


# The relation a session holding `sessions.task_id = <this task>` renders as,
# whatever `session_tasks` recorded for the pair (E-1967). `sessions.task_id` is
# the OWNERSHIP record — write-once per ED-1560, never cleared — while
# `session_tasks` records INVOLVEMENT: how the task first entered the session's
# scope. The two answer different questions, and only the first one answers
# "who claimed this", which is what the `task spawn` guard refuses on.
_CLAIMED_SLUG = "claimed"
_CLAIMED_LABEL = "Claimed"
_BOUND_SLUG = "bound"
_BOUND_LABEL = "Bound"


def _owner_relation(row) -> tuple[str, str]:
    """The (slug, label) a session that owns the task displays (E-2291):
    `bound` when its session_tasks row says so, `claimed` otherwise."""
    if row["rel_slug"] == _BOUND_SLUG:
        return _BOUND_SLUG, _BOUND_LABEL
    return _CLAIMED_SLUG, _CLAIMED_LABEL


def _session_touches(item_id: int) -> list[dict]:
    """Every session that touched this task, most-recent touch first (E-1866).

    One row per session, carrying the session id, how the task entered that
    session's scope (claimed / bound / touched / filed / revisited, per
    ED-1497), the session's
    current task, and its state. Ordered by touch recency because the block
    exists for navigation — the session worth jumping to is almost always the one
    that touched the task last — which is deliberately *not* the id-ascending
    order of the 'This task:' relations block.

    Two sources, unioned (E-1967):

      - `session_tasks`, one row per (session, task) touch. LEFT JOINs
        throughout: relation_id is NULL for pre-E-1462 rows, and the sessions row
        may be gone entirely (session_tasks has no FK by design).
      - `sessions` itself, for every session bound to this task that has NO
        session_tasks row. That is not a rare corner: the touch is recorded from
        the event's ACTOR, so a claim driven from a plain shell — actor kind
        `cli`, no session id — binds the session without recording a touch. 149
        such bindings exist in this project's own database. Reading only
        session_tasks is what made "which sessions claimed this" unanswerable.

    A session bound to this task renders as its owner either way, overriding
    whatever session_tasks says for the pair: `Bound:` when its row says it
    bound the task without claiming it (E-2291), `Claimed:` otherwise.
    `sessions.task_id` is the record that cannot lie, and reading ownership off
    it is what makes this block agree with the `task spawn` guard by
    construction — both consult the same column. Since E-2291 every path that
    sets it also writes the row, so the override matters only for a row a
    pre-E-2291 binary left behind.

    `touch_slug` preserves the raw session_tasks relation underneath the
    override, because the Created: line is derived from a `filed` touch and a
    session that filed a task and then claimed it must not lose its credit for
    filing it.
    """
    rows = db.query(
        "SELECT * FROM ("
        "  SELECT st.session_id AS session_id, "
        "         st.created_at AS first_touch, "
        "         st.updated_at AS last_touch, "
        "         r.slug        AS rel_slug, "
        "         r.label       AS rel_label, "
        "         s.state       AS state, "
        "         s.task_id     AS task_id, "
        "         s.focus_task_id AS focus_task_id, "
        "         s.session_id  AS uuid "
        "  FROM session_tasks st "
        "  LEFT JOIN session_task_relations r ON r.id = st.relation_id "
        "  LEFT JOIN sessions s ON s.id = st.session_id "
        "  WHERE st.task_id = ? "
        "  UNION ALL "
        "  SELECT s.id AS session_id, "
        "         s.started_at AS first_touch, "
        "         COALESCE(s.last_activity, s.started_at) AS last_touch, "
        "         NULL AS rel_slug, "
        "         NULL AS rel_label, "
        "         s.state AS state, "
        "         s.task_id AS task_id, "
        "         s.focus_task_id AS focus_task_id, "
        "         s.session_id AS uuid "
        "  FROM sessions s "
        "  WHERE s.task_id = ? "
        "    AND NOT EXISTS (SELECT 1 FROM session_tasks st2 "
        "                    WHERE st2.session_id = s.id "
        "                      AND st2.task_id = s.task_id) "
        ") ORDER BY last_touch DESC, session_id DESC",
        (item_id, item_id),
    )
    return [
        {
            "session_id": row["session_id"],
            "first_touch": row["first_touch"],
            "last_touch": row["last_touch"],
            # The displayed relation: ownership overrides involvement.
            "rel_slug": (
                _owner_relation(row)[0] if row["task_id"] == item_id
                else row["rel_slug"]
            ),
            "rel_label": (
                _owner_relation(row)[1] if row["task_id"] == item_id
                else (row["rel_label"] or _UNCLASSIFIED_TOUCH_LABEL)
            ),
            # The raw session_tasks relation, unoverridden — see the docstring.
            "touch_slug": row["rel_slug"],
            "state": row["state"] or _MISSING_SESSION_STATE,
            "task_id": row["task_id"],
            # The task the session's conversation is on now (E-2188), as
            # opposed to task_id, the one it claimed. `task sessions` reports
            # which of the two points here (E-2294).
            "focus_task_id": row["focus_task_id"],
            # The Claude UUID, for the transcript marker (E-2106). NULL when
            # session_tasks names a session whose sessions row is gone.
            "uuid": row["uuid"],
        }
        for row in rows
    ]


def _creating_session(touches: list[dict]) -> dict | None:
    """The touch that created the task, or None (E-1866).

    A task created inside a session gets a `filed` session_tasks row (per
    ED-1497 the relation is stamped at capture time; E-1696 made it upgrade-only,
    so a later claim or edit still never rewrites it downward). Absent for a task
    filed outside any session and for pre-E-1462 rows, whose relation is NULL —
    in both cases the Created: line stays as it was. The earliest touch wins if
    more than one session ever filed the task (an import replayed in a second
    session).

    Reads `touch_slug`, the RAW session_tasks relation, not the displayed one:
    E-1967 renders a session bound to the task as `Claimed:` regardless, and
    keying off that would strip a session of the credit for filing the task it
    went on to claim.
    """
    filed = [t for t in touches if t["touch_slug"] == "filed"]
    if not filed:
        return None
    return min(filed, key=lambda t: t["first_touch"] or "")


def _session_ref(touch: dict) -> str:
    """A touch's identity as one token pair: 'ES-1020 (E-1865)' — the session and
    the task it is currently active on, or bare 'ES-1020' when it has none."""
    ref = session_id_display(touch["session_id"])
    if touch["task_id"]:
        ref += f" ({task_id_display(touch['task_id'])})"
    return ref


def _session_json(touch: dict) -> dict:
    """A touch as a JSON object for `task show --json` (E-1866). Ids render in
    their display form (ES-NNN / E-NNN) like every other id in that payload.
    `relation` is null for a pre-E-1462 row whose relation was never recorded."""
    return {
        "session": session_id_display(touch["session_id"]),
        "relation": touch["rel_slug"],
        "task": (
            task_id_display(touch["task_id"])
            if touch["task_id"] else None
        ),
        "state": touch["state"],
        # E-2294: the observed run state from `session_liveness`, raw — see
        # _attach_liveness for why it is not a yes/no.
        "liveness": touch["liveness"],
        "pane": touch["pane"],
        "touched_at": touch["last_touch"],
    }


# E-2106: what a `Sessions:` row says when the session's Claude transcript is
# no longer on disk. The row still names a real session that did real work — the
# database row and the worktree survive — but `session goto --resume` /
# `session resume` can no longer open it, so the loss is worth reading while
# reading the task rather than only when a resume refuses.
_GONE_TRANSCRIPT_MARKER = "transcript gone"


def _transcript_gone(touch: dict) -> bool:
    """Does this touch name a session whose transcript is missing from disk?

    False when there is no uuid to look for: a session_tasks row whose sessions
    row is gone has nothing to stat, and "no uuid" is not evidence of loss.

    One glob per row, which is why this is `task show` only and not
    `session list` — a listing pays it per row over the whole table.
    """
    from endless.session_cmd import transcript_path
    uuid = touch.get("uuid")
    if not uuid:
        return False
    return transcript_path(uuid) is None


def _attach_liveness(touches: list[dict]) -> list[dict]:
    """Stamp each touch with `liveness` and `pane` from Go's session_liveness
    view (E-2294), in place, and return the list.

    The raw state — `live`, `dead`, `unknown`, `unbound` — never a yes/no. The
    claim guard reads `unknown` as live and the status monitor reads only
    `live` as present (E-2293), so collapsing the four into two would disagree
    with one of them. A session bound to a tmux server that no longer exists
    reads `unknown` forever, and must say so rather than borrow either verdict.

    One `endless-go` call for every row: the observation is one tmux sweep, and
    asking per session would observe each against a different instant.
    `task show` and `task sessions` both read through here, so the two cannot
    disagree about the same session.
    """
    if not touches:
        return touches
    import json

    from endless.event_bridge import _resolve_endless_go
    result = subprocess.run(
        [_resolve_endless_go(), *config.go_db_context_args(),
         "session-query", "session-liveness",
         *(str(t["session_id"]) for t in touches)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        # endless-go classified this where it was raised; relaying is the job,
        # as for every session-query read.
        if result.stderr.strip():
            raise agent_help.relay(result.stderr, exit_code=result.returncode)
        raise agent_help.fault(
            f"the session-liveness probe exited {result.returncode} and said "
            f"nothing.")
    try:
        rows = provenance.rows_of(json.loads(result.stdout))
    except ValueError as exc:
        raise agent_help.fault(f"unreadable liveness output: {exc}") from exc
    by_id = {r["session_id"]: r for r in rows}
    for t in touches:
        row = by_id.get(t["session_id"]) or {}
        t["liveness"] = row.get("liveness") or "unbound"
        t["pane"] = row.get("pane")
    return touches


# E-2294: how each liveness state is colored wherever it is printed. Only `live`
# is good news and only `dead` is proof of loss; the other two are no opinion.
_LIVENESS_COLORS = {"live": "green", "dead": "red"}


def _liveness_text(touch: dict, styled: bool = True) -> str:
    """'tmux:live %414' / 'tmux:dead' / 'tmux:unknown' / 'tmux:unbound' — the
    session's liveness as `task show` and `task sessions` print it (E-2294).
    The pane rides along only when live; see monitor.SessionLivenessRow."""
    text = f"tmux:{touch['liveness']}"
    if touch["pane"]:
        text += f" {touch['pane']}"
    if not styled:
        return text
    color = _LIVENESS_COLORS.get(touch["liveness"])
    return click.style(text, fg=color) if color else click.style(text, dim=True)


def _echo_sessions_section(touches: list[dict], min_width: int = 0) -> bool:
    """Emit the 'Sessions:' block (E-1866; renamed by E-2291, when
    `touched` became the name of one relation) — the session-side peer of
    'This task:', laid out identically so the two read as siblings: a cyan
    heading, then one '- '-bulleted row per session, '- <Relation>:  ES-NNN
    (E-NNN) [state]', plus '(transcript gone)' when that session can no longer
    be resumed because its Claude transcript has left the disk (E-2106). The relation carries how the task entered that session's
    scope, the ES-NNN id feeds `session goto` directly, and the parenthesized
    task is what the session is bound to now. A session bound to THIS task reads
    `Claimed:` or `Bound:` (E-1967, E-2291) — see _session_touches. Emits nothing and returns False
    when no session ever touched the task."""
    if not touches:
        return False
    width = max(_bullet_label_width(t["rel_label"] for t in touches), min_width)
    finished_states = _finished_session_states()
    click.echo(click.style("Sessions:", fg="cyan"))
    for t in touches:
        color = "green" if t["state"] in finished_states else "yellow"
        label = (t["rel_label"] + ":").ljust(width)
        marker = (
            " " + click.style(f"({_GONE_TRANSCRIPT_MARKER})", fg="red")
            if _transcript_gone(t) else ""
        )
        click.echo(
            f"- {label}{_session_ref(t)} "
            f"[{click.style(t['state'], fg=color)}] {_liveness_text(t)}{marker}")
    return True


def _related_task_ids(item_id: int, rel_type: str | None = None) -> list[int]:
    """Return task IDs related to item_id, optionally narrowed by rel_type display name."""
    if rel_type is not None and rel_type not in CANONICAL_DEP_TYPES:
        valid = ", ".join(CANONICAL_DEP_TYPES)
        raise agent_help.no_report(
            f"Invalid relation type '{rel_type}'. Valid: {valid}",
            _RELATION_TYPE_REMEDY,
        )

    if rel_type is None:
        rows = db.query(
            "SELECT source_id, target_id FROM task_deps "
            "WHERE source_type = 'task' AND target_type = 'task' "
            "AND (source_id = ? OR target_id = ?)",
            (item_id, item_id),
        )
    else:
        stored, swap = CANONICAL_DEP_TYPES[rel_type]
        # When swap=False, item_id should be the source side (we want the targets).
        # When swap=True, item_id should be the target side (we want the sources).
        # A symmetric type has no side: either end is item_id (E-2164).
        if stored in SYMMETRIC_DEP_TYPES:
            rows = db.query(
                "SELECT source_id, target_id FROM task_deps "
                "WHERE source_type = 'task' AND target_type = 'task' "
                "AND (source_id = ? OR target_id = ?) AND dep_type = ?",
                (item_id, item_id, stored),
            )
        elif swap:
            rows = db.query(
                "SELECT source_id, target_id FROM task_deps "
                "WHERE source_type = 'task' AND target_type = 'task' "
                "AND target_id = ? AND dep_type = ?",
                (item_id, stored),
            )
        else:
            rows = db.query(
                "SELECT source_id, target_id FROM task_deps "
                "WHERE source_type = 'task' AND target_type = 'task' "
                "AND source_id = ? AND dep_type = ?",
                (item_id, stored),
            )

    ids: set[int] = set()
    for r in rows:
        if r["source_id"] != item_id:
            ids.add(r["source_id"])
        if r["target_id"] != item_id:
            ids.add(r["target_id"])
    return sorted(ids)


def _holds(touch: dict, item_id: int) -> str | None:
    """Whether the task is this session's own (`sessions.task_id`, the claim —
    write-once under ED-1560) or only where its conversation is now
    (`sessions.focus_task_id`, E-2188). None when it is neither: the session
    touched the task and has since moved on."""
    if touch["task_id"] == item_id:
        return "own"
    if touch["focus_task_id"] == item_id:
        return "focus"
    return None


def show_task_sessions(
    item_id: int, include_ended: bool = False,
    agent: bool = False, as_json: bool = False,
):
    """Every session holding a task, and whether anything is running there
    (E-2294).

    The rows are `task show`'s Touched-by rows — the same `_session_touches`
    query, the same relation override, the same liveness read — so the two
    commands cannot disagree about a session. What this adds is the answer
    that block only half gives: the pane a live session sits in, and whether
    the task is the session's own or only its focus. Sessions in a finished
    state are left out unless `include_ended`, because the question here is
    who holds the task now; the history is what `task show` is for.
    """
    if not db.exists("SELECT 1 FROM live_tasks WHERE id = ?", (item_id,)):
        raise agent_help.no_report(
            f"Task {task_id_display(item_id)} not found.", _NO_SUCH_ID_REMEDY)

    touches = _session_touches(item_id)
    finished = _finished_session_states()
    rows = touches if include_ended else [
        t for t in touches if t["state"] not in finished]
    _attach_liveness(rows)
    hidden = len(touches) - len(rows)

    if as_json:
        import json
        click.echo(json.dumps(provenance.attach({
            "id": task_id_display(item_id),
            # Always present, so `[]` says "no session holds it" rather than an
            # absent key leaving it unsaid.
            "sessions": [
                {**_session_json(t), "holds": _holds(t, item_id)}
                for t in rows
            ],
        }), indent=2))
        return

    provenance.echo_head()
    who = task_id_display(item_id)
    if not rows:
        none = (f"No session has touched {who}." if include_ended
                else f"No session holds {who} now.")
        if hidden:
            none += (f" {hidden} ended session{'s' if hidden != 1 else ''} "
                     f"touched it; --all lists them.")
        click.echo(none)
        return

    if agent:
        click.echo(f"# Sessions holding {who}")
        for t in rows:
            click.echo(
                f"{t['rel_slug'] or 'touched'} {_session_ref(t)} [{t['state']}] "
                f"{_liveness_text(t, styled=False)} "
                f"holds={_holds(t, item_id) or '-'}")
        return

    click.echo()
    click.echo(click.style(f"Sessions holding {who}", fg="green", bold=True))
    click.echo(click.style("─" * 30, dim=True))
    table = [
        [
            session_id_display(t["session_id"]),
            t["rel_label"].lower(),
            t["state"],
            t["liveness"],
            t["pane"] or "-",
            _holds(t, item_id) or "-",
            task_id_display(t["task_id"]) if t["task_id"] else "-",
        ]
        for t in rows
    ]
    click.echo(tabulate(
        table,
        headers=["Session", "Relation", "State", "Tmux", "Pane", "Holds", "Claimed"],
        tablefmt="simple"))
    if hidden and not include_ended:
        click.echo(click.style(
            f"\n{hidden} ended session{'s' if hidden != 1 else ''} not shown; "
            f"--all lists them.", dim=True))
    click.echo()


def show_relations(item_id: int, agent: bool = False, as_json: bool = False):
    """Show all of a task's relations under a single 'Links:' section (E-1477).

    The JSON rendering arrived with E-1504, which found `relations`/`deps` the
    only two reader commands carrying an agent view and no machine one — so the
    one question whose answer IS a graph was the one an agent could not get
    structurally. It is an OBJECT rather than a bare array because every `rel`
    here is directional and reads as a phrase about a subject ("cleans up"), so
    the payload has to name the subject the phrases are about.

    `rel` is the same lower-cased directional token the agent line prints —
    E-1185's rule that one fact wears one spelling across the human, agent and
    JSON renderings.
    """
    if not db.exists("SELECT 1 FROM live_tasks WHERE id = ?", (item_id,)):
        raise agent_help.no_report(
            f"Task {task_id_display(item_id)} not found.", _NO_SUCH_ID_REMEDY)

    if as_json:
        import json
        links = _flatten_relations(item_id)
        click.echo(json.dumps(provenance.attach({
            "id": task_id_display(item_id),
            # Always present, so `[]` says "no relations" rather than an absent
            # key leaving it unsaid (E-1956's rule for `superseded_by`).
            "links": [
                {
                    "id": task_id_display(r["id"]),
                    "rel": r["rel"],
                    "status": r["status"],
                }
                for r in links
            ],
        }), indent=2))
        return

    # E-1668: the leading copy of the provenance trace. Paired with the trailing
    # copy the root group emits at close and byte-identical to it, on E-2097's
    # rule — whichever end a truncating pipe leaves has to be sufficient alone,
    # and an agent's `| head` and `| tail` are both routine. Placed here rather
    # than at the top of the function because the trace is only true once the
    # read has happened: the store it names is the one that just answered.
    provenance.echo_head()
    if agent:
        click.echo(f"# Relations for E-{item_id}")
        links = _flatten_relations(item_id)
        if not links:
            click.echo("(none)")
            return
        link_str = ", ".join(f"E-{r['id']} ({r['rel']})" for r in links)
        click.echo(f"Links: {link_str}")
        return

    click.echo()
    click.echo(click.style(f"Relations for {task_id_display(item_id)}", fg="green", bold=True))
    click.echo(click.style("─" * 30, dim=True))
    if not _echo_links_section(item_id):
        click.echo("  (none)")
    click.echo()
