"""Session command logic — history, list, search."""

import json as json_mod
import os
import re
import sys
from pathlib import Path

import click

from endless import agent_help, db, provenance, rowcap, session_states, statuses
from endless import task_types
from endless.project_path import match_project_row, resolved


def _refuse_on_stderr(refusal) -> None:
    """Print a classified refusal and exit, the way this file's shell-captured
    verbs have always printed one (E-2159).

    `session cd`, `session id`, `session goto`, `session back` and the companion
    resolver they share are wrapped by the shell — `cd "$(endless session cd)"`,
    `eval "$(endless session use)"` — so their diagnostics went to stderr by
    hand and exited, rather than being raised. Raising the refusal instead would
    hand it to Click's renderer, which prepends `Error: ` — bytes these messages
    have never carried, in commands whose output a shell is parsing.

    So the refusal is built (which is what names its class and gives an agent
    the verdict and the directive) and then rendered by hand, exactly as
    `guide_map` and `statuses` do on the paths where Click's handler is not the
    one printing. `passthrough_exit` is the right end: whatever spoke, spoke
    already.
    """
    agent_help.info(refusal.format_message(), err=True)
    agent_help.passthrough_exit(refusal.exit_code)


def _format_tool_content(content: str, tool_name: str | None = None, mode: str = "truncated") -> str:
    """Format tool_use content for display.

    mode: "truncated" (name + description), "full" (everything), "oneline" (search results)
    """
    name = tool_name or "unknown"

    # Try to parse the JSON content to extract description and command
    try:
        # Content format is "ToolName: {json}" — extract the JSON part
        json_part = content
        if ": " in content:
            _, json_part = content.split(": ", 1)
        parsed = json_mod.loads(json_part)
    except (json_mod.JSONDecodeError, ValueError):
        parsed = None

    if not parsed:
        if mode == "oneline":
            return f"{name}: {content[:80]}"
        return f"{name}: {content[:200]}"

    desc = parsed.get("description", "")
    cmd = parsed.get("command", "")
    file_path = parsed.get("file_path", "")
    pattern = parsed.get("pattern", "")

    if mode == "oneline":
        detail = desc or cmd or file_path or pattern or ""
        if detail:
            return f"{name} — {detail[:60]}"
        return name

    # truncated or full
    parts = [name]
    if desc:
        parts.append(desc)
    if cmd:
        parts.append(cmd)
    elif file_path:
        parts.append(file_path)
    elif pattern:
        parts.append(pattern)

    if mode == "truncated":
        return "\n".join(parts[:3])
    return "\n".join(parts)


def _resolve_session(value: str) -> dict:
    """Resolve a session by ES-NNN / integer ID, short UUID prefix, or full UUID."""
    # `ES-NNN` is the form `task show` prints under Created:/Sessions: and the
    # form the guide tells sessions to prefer, so accept it wherever a session
    # reference is taken. The prefix is stripped, not looked up separately — it
    # decorates the same integer id.
    if value[:3].upper() == "ES-":
        value = value[3:]
    # Try integer ID first
    try:
        int_id = int(value)
        row = db.query(
            "SELECT id, session_id, project_id, state, "
            "started_at, last_activity, hidden "
            "FROM sessions WHERE id = ?",
            (int_id,),
        )
        if row:
            return dict(row[0])
    except ValueError:
        pass

    # Try exact UUID match
    row = db.query(
        "SELECT id, session_id, project_id, state, "
        "started_at, last_activity, hidden "
        "FROM sessions WHERE session_id = ?",
        (value,),
    )
    if row:
        return dict(row[0])

    # Try UUID prefix match
    row = db.query(
        "SELECT id, session_id, project_id, state, "
        "started_at, last_activity, hidden "
        "FROM sessions WHERE session_id LIKE ?",
        (value + "%",),
    )
    if not row:
        # The ref usually comes from the user, but an unknown one is still the
        # agent's to fix: the listings are right there, and "I mistyped a ref"
        # is not a decision anybody has to make.
        raise agent_help.no_report(
            f"No session found matching '{value}'",
            "Re-check the ref with `endless session list --all` (or "
            "--all-projects) and retry with a listed id",
        )
    if len(row) > 1:
        matches = ", ".join(r["session_id"][:12] for r in row[:5])
        raise agent_help.no_report(
            f"Ambiguous session prefix '{value}' — matches: {matches}. "
            "Use more characters.",
            "Retry with a longer UUID prefix, or with the integer / ES- id of "
            "the intended match",
        )
    return dict(row[0])


def _resume_target(ref: str) -> dict:
    """Resolve a task/session ref to its resume target via Go (per E-1486).

    Returns the JSON dict from `endless-go session-query resume-target`:
    endless_id, session_id (Claude UUID), task_id, worktree_path, state.
    """
    import shutil
    import subprocess

    from endless import config

    go_bin = shutil.which("endless-go")
    if not go_bin:
        # An agent cannot install Endless's own binary into somebody else's
        # project, and nothing in the message names an install route, so there
        # is no retry to make: the user has to put endless-go on PATH.
        raise agent_help.report(
            "endless-go binary not found on PATH.",
            "how to install endless-go or get it onto PATH",
        )
    config.require_db_context()
    try:
        result = subprocess.run(
            [go_bin, *config.go_db_context_args(),
             "session-query", "resume-target", "--ref", ref],
            capture_output=True, text=True, timeout=5,
        )
    except (FileNotFoundError, subprocess.SubprocessError) as e:
        # A `fault` rather than the TSV's REPORT: the binary was found and then
        # could not be spawned, or blew the 5s timeout, which is Endless's own
        # half failing to run. `fault`'s directive is what the inventory's note
        # asked for — one retry is plausible for a TimeoutExpired, and then the
        # user hears about it.
        raise agent_help.fault(f"endless-go failed: {e}")
    if result.returncode != 0:
        # Go classified this at the site that raised it and its verdict is
        # already at both ends of the text, so there is nothing to decide here:
        # relay the bytes and pass the status on.
        raise agent_help.relay(
            result.stderr.strip() or "endless-go failed",
            exit_code=result.returncode,
        )
    try:
        return json_mod.loads(result.stdout)
    except ValueError:
        # Endless's Go side emitted non-JSON where its own contract says JSON —
        # version skew or a bug, either way Endless being broken.
        raise agent_help.fault("endless-go returned malformed output")


def _try_resume_target(ref: str) -> dict | None:
    """Best-effort variant of `_resume_target`: return the target dict, or None
    if `ref` doesn't resolve to a resumable session (unknown ref) or the resume
    tooling is unavailable. Lets `session goto`'s not-live error decide whether
    to point the user at `--resume` (E-1797) without raising on an unknown ref.
    """
    try:
        return _resume_target(ref)
    except Exception:
        return None


def claude_projects_dir() -> Path:
    """Root of Claude Code's per-project transcript directories.

    `CLAUDE_CONFIG_DIR` is Claude Code's own override for where its home lives;
    honouring it is what keeps this working for someone whose Claude home is not
    `~/.claude` — a shared machine, an XDG-tidy setup, a second install kept
    beside the first.
    """
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(override).expanduser() if override else Path.home() / ".claude"
    return base / "projects"


def transcript_path(uuid: str) -> Path | None:
    """The on-disk Claude transcript for `uuid`, or None when it is gone.

    Claude files a transcript at `<claude home>/projects/<slug>/<uuid>.jsonl`,
    where the slug encodes the directory the session was running in. So this
    GLOBS every project directory rather than deriving the slug from the task's
    worktree: a session that ran `/cd` is filed under the slug of wherever it
    ENDED, not where it started, and slug-derivation reports a confident, false
    "missing" for it. Observed live while recovering E-1934 (E-2106).

    Returns the first match. More than one is possible in principle — the same
    uuid filed under two slugs — and they are the same session's transcript
    either way, so there is nothing to choose between them.
    """
    if not uuid:
        return None
    try:
        matches = sorted(claude_projects_dir().glob(f"*/{uuid}.jsonl"))
    except OSError:
        return None
    return matches[0] if matches else None


# E-2418: set on the `claude` a `--new-transcript` launch starts, to the id of
# the task it starts on. The SessionStart auto-bind refuses a fresh `claude` in
# the worktree of a task an ended session held — that is a clean-transcript start
# by hand — and this is how it tells the one start that was asked for apart from
# a plain `claude` typed in the same place. The two are otherwise identical.
NEW_TRANSCRIPT_ENV = "ENDLESS_NEW_TRANSCRIPT_TASK"


def _require_transcript(uuid: str, label: str, verb: str) -> None:
    """Refuse a resume whose Claude transcript is gone, and route the user.

    An ERROR on every path, never a warning, and never warn-then-launch-anyway
    (E-2106). A file that is merely missing is often still recoverable — a
    backup, a snapshot, another machine — and that window closes quietly.
    Handing `claude --resume` a uuid with nothing behind it spends the recovery
    decision on the user's behalf: the process exits immediately, and on the
    `session goto --resume` path it does so inside a brand-new window that
    closes with it, so nothing is left on screen to read.

    `verb` is the caller's full command form, so the give-up route can be
    printed as a line the user can run rather than a flag they have to attach.
    """
    if transcript_path(uuid) is not None:
        return
    # REPORT, and `--new-transcript` is `human_remedy` rather than part of the
    # message an agent reads. The flag is the give-up route, and giving up is
    # the one thing here that cannot be undone: an agent handed that spelling
    # takes it, which spends the user's recovery decision on their behalf —
    # exactly the outcome the refusal exists to prevent. The human keeps the
    # sentence they have always been shown.
    raise agent_help.report(
        f"{label}'s Claude transcript is gone — {uuid}.jsonl is not under "
        f"{_short_path(str(claude_projects_dir()))}, so there is nothing to "
        f"resume. Nothing was launched.",
        "whether the transcript can still be recovered (a backup, a snapshot, "
        "another machine) or the conversation is to be abandoned, which cannot "
        "be undone",
        text=(
            f"{label}'s Claude transcript is gone — no {uuid}.jsonl under "
            f"{_short_path(str(claude_projects_dir()))}, so there is nothing "
            f"for `claude --resume` to open.\n"
            f"  It may still be recoverable: check a backup, a snapshot, or "
            f"another machine, and\n"
            f"  put the file back under that directory. Nothing here deletes "
            f"it, and once you give up\n"
            f"  on it the conversation is gone for good."
        ),
        human_remedy=(
            f"\n  To give up and start a fresh session on this task instead:\n"
            f"      {verb} --new-transcript"
        ),
    )


def _claude_resume_processes(uuid: str) -> list[tuple[int, str]]:
    """Running `claude` processes resuming `uuid`, as (pid, command line).

    The process listing is the half of the running check that liveness cannot
    see (E-2519): a `claude --resume <uuid>` typed by hand, in a plain terminal
    or a pane Endless never bound, has no session row that reads live. `ps`
    is asked for every process; a line counts when it names claude and carries
    `--resume <uuid>` (or `--resume=<uuid>`, or `-r <uuid>`).

    This process and its ancestors are left out: `endless session goto
    --resume <uuid>` has those same tokens in its own argv, and so may the
    shell function or shim that launched it.
    """
    import subprocess
    if not uuid:
        return []
    try:
        out = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,args="],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    rows: dict[int, tuple[int, str]] = {}
    for line in out.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) != 3:
            continue
        try:
            rows[int(parts[0])] = (int(parts[1]), parts[2])
        except ValueError:
            continue
    skip: set[int] = set()
    pid = os.getpid()
    while pid in rows and pid not in skip:
        skip.add(pid)
        pid = rows[pid][0]
    found: list[tuple[int, str]] = []
    for pid, (_ppid, cmd) in sorted(rows.items()):
        if pid in skip or "claude" not in cmd.lower():
            continue
        toks = cmd.split()
        resuming = f"--resume={uuid}" in toks or any(
            toks[i] in ("--resume", "-r") and toks[i + 1] == uuid
            for i in range(len(toks) - 1)
        )
        if resuming:
            found.append((pid, cmd))
    return found


def _running_session(uuid: str) -> str | None:
    """Where the Claude session `uuid` is running now, or None when nothing
    shows it running (E-2519).

    Two sources, either sufficient. A session row that reads `live` among the
    live sessions of EVERY project — a session is recorded under the project it
    started in, so the cwd's project is the wrong scope for a specific id
    (E-2358). Then the process listing, for a resume liveness never tracked.

    `unknown` and `unbound` are not running: unprovable is not the same as
    gone, but it is not the same as running either, and a session whose
    server cannot be reached is exactly what resume exists to bring back.
    """
    if not uuid:
        return None
    for c in _live_sessions(all_projects=True):
        if c.get("harness_session_id") != uuid:
            continue
        if c.get("liveness") != "live":
            continue
        eid = c.get("endless_session_id")
        pane = c.get("pane_id") or ""
        if pane:
            window = _tmux_window_of(pane)
            where = f"window {window[1]}" if window else f"pane {pane}"
            return (f"session ES-{eid} is live in {where} of Endless's "
                    f"task-session server")
        return (f"session ES-{eid} is live in a pane that is not on Endless's "
                f"task-session server")
    procs = _claude_resume_processes(uuid)
    if procs:
        pid, cmd = procs[0]
        return f"process {pid} is running `{cmd}`"
    return None


def _running_pane(uuid: str) -> str:
    """The task-session-server pane a live session `uuid` is in, or ""."""
    for c in _live_sessions(all_projects=True):
        if c.get("harness_session_id") == uuid and c.get("liveness") == "live":
            return c.get("pane_id") or ""
    return ""


def _reach_running(ref: str, uuid: str, where: str) -> tuple[str, str]:
    """(remedy, human tail) for reaching a running session: `session goto`
    when it has a pane on the task-session server — with the attach command
    for a caller outside that server — else the process or pane named in
    `where` (E-2519)."""
    goto = f"endless session goto {ref}"
    pane = _running_pane(uuid)
    if pane:
        line = "" if _in_tasks_server() else _reach_line(pane)
        tail = f"  Go to it instead:\n      {goto}"
        if line:
            tail += f"\n  or reach its window from this terminal:\n      {line}"
        return f"Run `{goto}` to go to the running session", tail
    if where.startswith("process"):
        return ("Exit or message that claude process; nothing here can focus "
                "it", "  Exit or message that process; it is not in a pane "
                "Endless can reach.")
    return ("Reach that pane on its own tmux server; nothing here can focus "
            "it", "  Reach that pane on its own tmux server.")


def _running_refusal(
    ref: str, target: dict, *, drop_resume: bool,
) -> agent_help.Refusal | None:
    """The refusal to launch `claude --resume` on a session that is already
    running, or None when it is not (E-2519). Checked before each of the three
    launches — `session resume`, `session goto --resume` and `goto --resume
    --background` — and before any of their side effects: a status flip, a
    minted container task, a rebound window, a new window. Returned rather
    than raised because the callers deliver a refusal differently: `session
    resume` raises it, the shell-captured goto prints it to stderr.

    A second Claude on a running session's transcript is never what was meant,
    and it corrupts the transcript both are writing. The way to the running
    session is `session goto <ref>`, which focuses it. `drop_resume` words the
    remedy for `goto --resume`, where the fix is the same command without the
    flag; the other two name goto outright.
    """
    uuid = target.get("session_id") or ""
    where = _running_session(uuid)
    if where is None:
        return None
    task = target.get("task_id")
    label = f"E-{task}" if task else f"session ES-{target.get('endless_id')}"
    flag = "--resume was" if drop_resume else "the resume was"
    summary = (
        f"{label} is already running ({where}), so {flag} refused: a second "
        f"`claude --resume` on one transcript corrupts it. Nothing was "
        f"launched."
    )
    remedy, tail = _reach_running(ref, uuid, where)
    if drop_resume and _running_pane(uuid):
        remedy = f"Drop --resume: {remedy[0].lower()}{remedy[1:]}"
        tail = tail.replace("  Go to it instead:", "  Drop --resume and go to it:", 1)
    # NO-REPORT: the running session is the remedy, and going to it (or
    # messaging it) needs no decision from the user.
    return agent_help.no_report(
        summary, remedy,
        text=(f"{label} is already running — {where}.\n"
              f"  Resuming it would start a second Claude on its transcript.\n"
              f"{tail}"),
    )


def _require_tasks_pane(ref: str) -> None:
    """Refuse `session resume` from a pane that is not on the task-session
    server (E-2519), naming the two routes that open the session there."""
    _require_tasks_server()
    if _in_tasks_server():
        return
    goto = f"endless session goto {ref} --resume"
    # NO-REPORT: either named route is a command the caller re-runs; nothing
    # is decided by the user.
    raise agent_help.no_report(
        f"This pane is not on Endless's task-session server, so the resume "
        f"was refused: a resumed Claude runs only there. Nothing was "
        f"launched.",
        f"Run `{goto}` to open it in a new window there, or re-run with "
        f"--new-window",
        text=(f"This pane is not on Endless's task-session server, and a "
              f"resumed Claude runs only there.\n"
              f"  Open the session in a NEW window of that server:\n"
              f"      {goto}\n"
              f"  or re-run this command with --new-window."),
    )


def _resume_in_new_window(
    ref: str, new_transcript: bool, **pane_flags: object,
) -> None:
    """`session resume --new-window` (E-2519): the resume `goto <ref> --resume`
    makes — a new window of the task-session server, then focused — for a
    caller who typed `resume` outside that server. Every flag about THIS pane
    (`pane_flags`, by name) is refused with it: there is no pane here to
    replace, rebind, lay out, or dry-run."""
    extra = [f"--{name.replace('_', '-')}" for name, on in pane_flags.items()
             if on not in (None, False)]
    if extra:
        raise agent_help.no_report(
            f"{', '.join(extra)} applies to the current pane; --new-window "
            f"opens a new one.",
            f"Retry without {', '.join(extra)}, or without --new-window",
            exit_code=2,
        )
    try:
        _require_tasks_server()
    except click.ClickException as e:
        _refuse_on_stderr(e)
    live = _live_sessions(all_projects=True)
    pane, label = _resume_new_window_pane(ref, new_transcript=new_transcript)
    _goto_pane(pane, label, live)


def _require_claude() -> str:
    """Absolute path to the `claude` binary, or a refusal if it's absent."""
    import shutil
    claude = shutil.which("claude")
    if not claude:
        # Installing Claude Code, or fixing the PATH that hides it, is the
        # user's machine to change — there is no second invocation that gets
        # past this.
        raise agent_help.report(
            "`claude` not found on PATH.",
            "how to install Claude Code or get it onto PATH",
        )
    return claude


# E-1801: `session resume --reopen` transitions the task's status as a function
# of its current status. Done tasks (confirmed/assumed/completed) flip to
# `revisit` — reopening resumes re-evaluation. Still-active (underway/
# unverified) and still-open (unplanned/submitted/ready/revisit)
# tasks keep their status; the worktree is just restored under them.
#
# E-1968 gave this set a second job: it is also the set on which `session goto
# --resume` demands an explicit `--revisit` / `--no-revisit`. That is the same
# judgment read two ways — "settled work, where reopening is a real decision" —
# so the two surfaces share one definition rather than drifting apart.
#
# E-1889 narrowed this to task_cmd's `_REOPENABLE_TERMINAL_STATUSES`.
# `declined`/`obsolete` used to be in the set, which made `--reopen` the one
# path that silently revived a deliberate decision not to do the work — the
# other two reopen routes have always refused them. Reviving one is now an
# explicit act (`task update --status revisit`), and `_resolve_resume` refuses
# loudly with that route named.
# E-1891: shares one definition with task_cmd's `_REOPENABLE_TERMINAL_STATUSES`
# by reading the same `reopenable` group, which is what E-1889 said it wanted —
# "the same judgment read two ways" was still two hand-maintained copies.
_REOPEN_TO_REVISIT: frozenset[str] = frozenset(statuses.get("reopenable"))

# Statuses `--reopen` and `--revisit` refuse outright: a decision was made not to
# do the work, so resuming into it must be a deliberate act rather than a side
# effect of recovering a worktree or navigating to a session.
_REOPEN_REFUSED: frozenset[str] = frozenset(statuses.get("reopen-refused"))


# The container task's title and description (E-1918). Fixed text with no ids:
# E-1993 bars task and session ids from both, and a description starts with its
# title's verb. What identifies this container — the session, and the tasks it
# had touched — goes in its context, where ids are allowed.
_TASKLESS_RESUME_TITLE = "Resume a session that never claimed a task"
_TASKLESS_RESUME_DESCRIPTION = (
    "Resume a session that never claimed a task, in a worktree of its own."
)


def _taskless_resume_context(eid: int) -> str:
    """The context of the container task minted for task-less session `eid`.

    Names the session and the tasks it had already touched, so the placeholder
    is not contentless: those ids are the only evidence on hand of what the
    session was doing, and they are what makes the container findable later.
    Long tails are elided rather than truncated mid-id.
    """
    base = (
        f"Container task auto-created so session ES-{eid} could be resumed "
        f"into a worktree."
    )
    rows = db.query(
        "SELECT task_id FROM session_tasks WHERE session_id = ? ORDER BY task_id",
        (eid,),
    )
    ids = [f"E-{r['task_id']}" for r in rows]
    if not ids:
        return base + " The session had not touched any tasks."
    shown, extra = ids[:20], max(0, len(ids) - 20)
    tail = f", and {extra} more" if extra else ""
    return base + f" The session had already touched: {', '.join(shown)}{tail}."


def _auto_task_for_taskless_session(target: dict) -> tuple[str, int]:
    """Mint + claim a task for a session that never claimed one (E-1918).

    A no-goal session has nowhere to be resumed into, even though its transcript
    is intact and it did real work. Resuming into the project root was rejected
    (that is the main checkout, which sessions must not edit, with no branch and
    nowhere to commit), and prompting for a title was rejected (someone resuming
    a task-less session is doing so *because* they do not know what it was
    about). So: create the task, claim it, resume into its worktree.

    Idempotency needs no bookkeeping — claiming sets `sessions.task_id`,
    so the next resume of this session takes the ordinary task path and mints
    nothing. .endless/tasks/e-1918/verify.sh asserts that rather than trusting it.

    Returns (worktree_path, task_id).
    """
    from endless.task_cmd import create_claimed_task_for_session

    eid = target.get("endless_id")
    uuid = target.get("session_id") or ""
    project_path = target.get("project_path") or ""
    if not project_path:
        # The by-hand route is `human_remedy`: `claude --resume` is an
        # interactive launch, so it is a route for the person sitting at the
        # terminal and not a retry an agent can make. Registering the project
        # is theirs to decide too.
        raise agent_help.report(
            f"session {eid} belongs to no registered project, so there is "
            f"nowhere to create a task or a worktree to resume it into. "
            f"Nothing was created.",
            "whether to register the session's project, or to resume the "
            "conversation by hand in a terminal",
            text=(f"session {eid} belongs to no registered project, so there "
                  f"is nowhere to create a task or a worktree for it."),
            human_remedy=(f"\nResume it by hand, without a worktree:\n"
                          f"    claude --resume {uuid}"),
        )
    root = Path(project_path)
    rows = db.query(
        "SELECT name FROM projects WHERE id = ?", (target.get("project_id"),)
    )
    if not rows:
        # `sessions.project_id` points at a projects row that is not there —
        # a broken invariant, so the inventory calls the kind a fault. Raised
        # as REPORT rather than `fault` because the user has a real choice to
        # make (repair the row, or resume the conversation by hand) and because
        # `fault` takes no `human_remedy`, which is where the interactive
        # `claude --resume` route has to live.
        raise agent_help.report(
            f"session {eid}'s project (id {target.get('project_id')}) has no "
            f"row in the database, so there is nowhere to create a task for "
            f"it. Nothing was created.",
            "whether to repair the project row this session points at, or to "
            "resume the conversation by hand in a terminal",
            text=(f"session {eid}'s project (id {target.get('project_id')}) is "
                  f"not in the database, so there is nowhere to create a task "
                  f"for it."),
            human_remedy=(f"\nResume it by hand, without a worktree:\n"
                          f"    claude --resume {uuid}"),
        )

    title = _TASKLESS_RESUME_TITLE
    agent_help.info(
        click.style("•", fg="cyan")
        + f" session ES-{eid} never claimed a task — creating one to resume into",
        err=True,
    )
    try:
        task_id, wt_path = create_claimed_task_for_session(
            title=title,
            description=_TASKLESS_RESUME_DESCRIPTION,
            context=_taskless_resume_context(eid),
            project_name=rows[0]["name"],
            project_root=root,
            session_id=eid,
        )
    except click.ClickException as e:
        # The inventory left this CONDITIONAL — the class depends on what went
        # wrong inside `create_claimed_task_for_session` — but the condition is
        # resolvable here rather than being handed to the agent as a question:
        # if the inner failure was itself classified, it already answered
        # "can an agent clear this alone?", and the only honest thing to do is
        # inherit that answer. An unclassified inner failure falls back to
        # REPORT, which is the safe direction: the title and description are
        # generated here, so nothing an agent passed can be at fault.
        inner = e if isinstance(e, agent_help.Refusal) else None
        # A classified inner failure renders its own verdict and directive from
        # `format_message`, so the HUMAN half of it (`text`) is what belongs
        # inside this message — nesting one verdict inside another would give
        # the agent two directives for one refusal.
        human = inner.text if inner is not None else e.format_message()
        summary = (
            f"could not give session {eid} a task worktree to resume into: "
            f"{' '.join(human.split())}. Nothing was resumed."
        )
        text = (f"could not give session {eid} a task worktree to resume into: "
                f"{human}")
        by_hand = (f"\nResume it by hand, without a worktree:\n"
                   f"    claude --resume {uuid}")
        if inner is not None and inner.cls == agent_help.NO_REPORT:
            raise agent_help.no_report(
                summary, inner.remedy, text=text, human_remedy=by_hand
            ) from None
        raise agent_help.report(
            summary,
            "whether the condition that stopped the worktree being created "
            "can be cleared, or the conversation is to be resumed by hand",
            text=text, human_remedy=by_hand,
        ) from None
    return str(wt_path), task_id


def _resume_decision(
    uuid: str,
    worktree: str,
    label: str,
    eid: int,
    task: int | None,
    project: int | None,
    decision_out: dict | None,
    **fields,
) -> tuple[str, str, str, int]:
    """Fill `decision_out` with what `--dry-run` prints, and return the target.

    Every resume path funnels through here so the JSON shape is the same on all
    of them (E-1918) — the plain path included, which is what makes the whole
    command testable without exec'ing `claude`. `setdefault` leaves fields an
    earlier step already decided (`_recover_dropped_worktree`'s recovery block).

    `project_id` rides along (E-2104) because the resolved target is also what
    `resume_session` re-binds the tmux window to, and the window identity spawn
    publishes is task AND project.
    """
    if decision_out is not None:
        decision_out.update({
            "uuid": uuid,
            "endless_id": eid,
            "worktree": worktree,
            "label": label,
            "task_id": task,
            "project_id": project,
        })
        decision_out.update(fields)
        decision_out.setdefault("recovered", False)
        decision_out.setdefault("created_task", False)
    return uuid, worktree, label, eid


def _resolve_resume(
    ref: str,
    *,
    intent: str | None = None,
    override: str | None = None,
    decision_out: dict | None = None,
    target: dict | None = None,
) -> tuple[str, str, str, int]:
    """Resolve + validate a resume target for `ref`.

    `target` is the ref's resume target when the caller already resolved it
    (the E-2519 running check runs first and needs the uuid); None resolves it
    here.

    Returns (uuid, worktree, label, endless_id). Raises click.ClickException
    when the ref resolves to a session that can't actually be resumed (no
    harness UUID). Shared by `session resume` (current pane) and `session goto
    --resume` (new window) so both agree on what "resumable" means and emit
    identical diagnostics (E-1797).

    A session that never claimed a task has no worktree to be resumed into, so
    one is minted for it: a container task, claimed straight to `underway`, with
    the worktree `task claim` would have built (E-1918).

    When a task's worktree is gone (dropped after landing) but the transcript
    survives, behavior depends on `intent` (E-1801):
      - intent is None → raise an error naming `--review`/`--reopen` (the shared
        diagnostic both surfaces get).
      - intent in {"review", "reopen"} → recreate the worktree from the task's
        landing/branch history and return its path. `override` is the explicit
        base ref from `--review=<ref>`/`--reopen=<ref>` (or ".landed"/None for
        the default base chain). `decision_out`, if given, is filled with the
        resolved decision for `--dry-run`.
    """
    if target is None:
        target = _resume_target(ref)
    uuid = target.get("session_id") or ""
    worktree = target.get("worktree_path") or ""
    eid = target.get("endless_id")
    task = target.get("task_id")
    project = target.get("project_id")
    label = f"E-{task}" if task else f"session {eid}"

    # E-1889: refuse `--reopen` on a decision-bearing status before anything
    # else. Checked here rather than in `_recover_dropped_worktree` so the
    # refusal is a property of the flag, not of whether the worktree happens
    # to survive. Loud-failure-with-the-route convention, same as the verb,
    # maybe-parent, and db gates.
    task_status = target.get("task_status") or ""
    if intent == "reopen" and task_status in _REOPEN_REFUSED:
        # The revive route is `human_remedy`. `endless task update E-N --status
        # revisit` is the exact command that waives the decision this refusal
        # is protecting, so naming it to an agent turns a REPORT into a
        # one-line workaround — which is how the message read before E-2159.
        raise agent_help.report(
            f"E-{task} is '{task_status}', a deliberate decision not to do the "
            f"work, so --reopen was refused. Nothing was reopened and no "
            f"worktree was rebuilt.",
            "whether to revive a task that was deliberately declined or made "
            "obsolete",
            text=(f"E-{task} is '{task_status}' — a deliberate decision, not "
                  f"dormant work."),
            human_remedy=(f"\nReviving it is an explicit act:\n"
                          f"    endless task update E-{task} --status revisit\n"
                          f"Then resume without --reopen."),
        )

    if not uuid:
        # Genuinely CONDITIONAL, and the condition is one this command cannot
        # see: whether the ref came from the user or from the agent's own
        # choice. A session with no harness UUID has nothing to resume either
        # way, so the branches differ only in who picks the next target.
        raise agent_help.report_if(
            f"session {eid} has no Claude UUID to resume "
            "(a background agent that never started?).",
            "the user named this session or task to resume",
            "pick another target from `endless session list` and retry",
            "nothing resumable exists under that ref, so the next course is "
            "theirs to choose",
        )

    if worktree and os.path.isdir(worktree):
        # E-2563: a session is about to start in an existing worktree, so the
        # worktree extensions run (the Go one writes a missing go.work). Here
        # rather than at the exec, so `session resume` and `session goto
        # --resume` agree, and `--dry-run` shows a worktree as it will be.
        from endless.worktree_ext import run_extensions as run_worktree_extensions
        run_worktree_extensions(Path(worktree))
        return _resume_decision(
            uuid, worktree, label, eid, task, project, decision_out
        )

    # No task at all: mint one, rather than refusing a session whose transcript
    # is intact (E-1918). The old refusal here blamed "a background agent that
    # never started?" — plainly wrong for a 133-message session, and a
    # parenthetical that belongs only on the no-UUID branch above.
    if task is None:
        worktree, task = _auto_task_for_taskless_session(target)
        return _resume_decision(
            uuid, worktree, f"E-{task}", eid, task, project, decision_out,
            created_task=True,
        )

    # The task's worktree is gone (dropped after landing).
    if intent is None:
        # Both routes stay in the message — neither is a bypass, they are the
        # two things recovery can mean — but which one is correct depends on
        # something only the asker knows, so the condition is named rather than
        # guessed. `--review` is read-only and always safe; `--reopen` rebuilds
        # a working branch and can flip a done task to `revisit`, which is the
        # half that is not an agent's to choose unprompted.
        raise agent_help.report_if(
            f"{label}'s worktree is gone (it was dropped after landing), so "
            f"the resume has nowhere to go. Nothing was rebuilt.",
            "continuing the landed work was not what the user asked for",
            "retry with --review to inspect it read-only, or with --reopen "
            "when continuing the work is what was asked for",
            "--reopen rebuilds a working branch and can flip a done task back "
            "to revisit",
            text=(f"{label}'s worktree is gone (dropped after landing). "
                  f"Recover it from the surviving transcript:\n"
                  f"  endless session resume {ref} --review   "
                  f"inspect the landed result (read-mostly, detached)\n"
                  f"  endless session resume {ref} --reopen   "
                  f"continue work on it (working branch)"),
        )

    worktree = _recover_dropped_worktree(target, intent, override, decision_out)
    return _resume_decision(
        uuid, worktree, label, eid, task, project, decision_out
    )


def _resolve_recovery_base(
    intent: str,
    override: str | None,
    landed_sha: str,
    task_id: int,
    project_root,
) -> str:
    """Resolve the git base a dropped worktree is rebuilt from (E-1801).

    An explicit `override` (`--review=<ref>`/`--reopen=<ref>`, anything but the
    ".landed" sentinel) wins, validated against the repo. Otherwise the default
    chain: the latest landing's `merge_commit_sha` (the `.landed` pseudo-ref),
    else the task's original branch tip if it survives, else a loud error naming
    the explicit-ref escape hatch.
    """
    from endless.worktree_cmd import _branch_exists, task_branch, _git_run

    if override and override != ".landed":
        res = _git_run(
            ["rev-parse", "--verify", "--quiet", f"{override}^{{commit}}"],
            cwd=project_root, check=False,
        )
        if res.returncode != 0:
            raise agent_help.no_report(
                f"base ref {override!r} does not resolve to a commit in this repo.",
                f"Retry with a sha or branch that exists (check `git log`), or "
                f"with a bare --{intent} for the default .landed base",
            )
        return override

    if landed_sha:
        return landed_sha

    branch = task_branch(task_id)
    if _branch_exists(branch, project_root):
        return branch

    # The inventory left this CONDITIONAL on "can the base be located?", and
    # the decision on it was to resolve that in code rather than hand the
    # question to the agent. The code CAN resolve it: the local branch is gone,
    # but a remote-tracking copy of it is a base an agent can pass without
    # anybody deciding anything. With nothing on any remote either, the work
    # may genuinely be lost, and where it lives is then something only the user
    # knows.
    #
    # Both branches print the same `text`, because which class this is says
    # nothing about what a person should read.
    text = (f"E-{task_id} never landed and its branch {branch} is gone, so "
            f"there is no base commit to rebuild from. Pass one explicitly: "
            f"`endless session resume E-{task_id} "
            f"--{intent}=<sha-or-branch>`.")
    remote = _remote_copy_of_branch(branch, project_root)
    if remote:
        raise agent_help.no_report(
            f"E-{task_id} never landed and its local branch {branch} is gone, "
            f"so no base was resolved and nothing was rebuilt. {remote} still "
            f"has it.",
            f"Retry with --{intent}={remote}",
            text=text,
        )
    raise agent_help.report(
        f"E-{task_id} never landed, its branch {branch} is gone, and no remote "
        f"has a copy of it, so there is no base to rebuild from. Nothing was "
        f"rebuilt.",
        "where this task's work survives, if anywhere — nothing reachable from "
        "this repo has it",
        text=text,
    )


def _remote_copy_of_branch(branch: str, project_root) -> str | None:
    """The first remote-tracking ref that still carries `branch`, or None.

    Used only to classify the no-base refusal above, which is why it answers
    with the ref name rather than a commit: the ref is what the caller would
    pass back as `--review=`/`--reopen=`, and resolving it to a sha here would
    be resolving it twice.

    Answers None on any failure. A git invocation that did not run is not
    evidence that the branch is gone from every remote, and the refusal that
    reads this one is the more cautious of the two.
    """
    from endless.worktree_cmd import _git_run

    try:
        res = _git_run(
            ["for-each-ref", "--format=%(refname:short)",
             f"refs/remotes/*/{branch}"],
            cwd=project_root, check=False,
        )
    except OSError:
        return None
    if res.returncode != 0:
        return None
    refs = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    return refs[0] if refs else None


def _emit_task_status_change(
    task_id: int,
    title: str,
    old_status: str,
    new_status: str,
    session_id,
) -> None:
    """Emit a task status transition on behalf of a session being resumed.

    Shared by `session resume --reopen` (E-1801) and `session goto --resume
    --revisit` (E-1968). Attributing to the RESUMED session rather than the
    current pane keeps the transition correct even when the resume runs from a
    plain recovery shell that has no Claude session of its own.
    """
    from endless.event_bridge import emit_event
    from endless.task_cmd import _resolve_project, _emit_field_changes

    _, proj_name = _resolve_project(None)
    emit_event(
        kind="task.status_changed",
        project=proj_name,
        entity_type="task",
        entity_id=str(task_id),
        payload={
            "old_status": old_status,
            "new_status": new_status,
            "cascade": False,
        },
        session_id=str(session_id) if session_id is not None else None,
    )
    _emit_field_changes(task_id, title, [("status", old_status, new_status)])


def _recover_dropped_worktree(
    target: dict,
    intent: str,
    override: str | None,
    decision_out: dict | None = None,
) -> str:
    """Rebuild a dropped worktree for `session resume --review`/`--reopen`.

    Type-gates epics (refused — a container has no worktree of its own),
    resolves the base commit, recreates the worktree (detached for `--review`,
    a working branch for `--reopen`), and applies `--reopen`'s per-status
    transition. Returns the worktree path.
    """
    from endless.task_cmd import _task_project
    from endless.worktree_cmd import recreate_dropped_worktree

    task_id = int(target["task_id"])
    task_type = target.get("task_type") or ""
    task_status = target.get("task_status") or ""
    title = target.get("task_title") or "task"
    landed_sha = target.get("landed_sha") or ""
    # E-2405: rebuilt in the task's own project's repository, not cwd's.
    _, _, project_root = _task_project(task_id, "recover the worktree of")

    if task_types.has("deliverable", "descendants", task_type):
        raise agent_help.no_report(
            f"E-{task_id} is an epic — a container with no worktree or session "
            f"of its own, so there is nothing to reopen. Pick a child task "
            f"(`endless task show E-{task_id}`) and resume that instead.",
            f"Run `endless task show E-{task_id}` and resume the child task "
            f"that holds the work",
        )

    base = _resolve_recovery_base(
        intent, override, landed_sha, task_id, project_root
    )

    detached = intent == "review"
    worktree = recreate_dropped_worktree(
        task_id, project_root, base, detached=detached
    )

    status_to = None
    if intent == "reopen" and task_status in _REOPEN_TO_REVISIT:
        status_to = "revisit"
        _emit_task_status_change(
            task_id, title, task_status, status_to,
            session_id=target.get("endless_id"),
        )

    if decision_out is not None:
        decision_out.update({
            "recovered": True,
            "intent": intent,
            "mode": "detached" if detached else "branch",
            "base": base,
            "worktree": str(worktree),
            "status_from": task_status,
            "status_to": status_to,
        })
    return str(worktree)


def _current_pane_task() -> tuple[int, int] | None:
    """(endless_session_id, task_id) for the session running in THIS pane, or
    None when this pane has no session or its session holds no task.

    Backs `session resume`'s clobber gate (E-1968). Best-effort by design: the
    gate exists to stop an accidental replacement of live work, so a pane whose
    session cannot be resolved is treated as empty rather than blocking a
    legitimate recovery from a plain shell — which is exactly where `session
    resume` is most often run.
    """
    from endless.task_cmd import _current_endless_session_id

    try:
        eid = _current_endless_session_id()
    except Exception:
        return None
    if eid is None:
        return None
    rows = db.query("SELECT task_id FROM sessions WHERE id = ?", (eid,))
    if not rows or rows[0]["task_id"] is None:
        return None
    return eid, int(rows[0]["task_id"])


def _bind_pane_window_options(
    pane: str, task_id: int | None, project_id: int | None, uuid: str
) -> None:
    """Publish the `@endless_*` window identity for a session being resumed.

    Shared by both resume surfaces. `session resume` execs in the CURRENT pane,
    so the window it lands in keeps whatever options it already carried — a
    spawned window's, naming a different session and a different task, or none
    at all when the pane is the plain recovery shell resume is most often run
    from. `session goto --resume` opens a brand-new window, which starts with no
    options whatsoever. Everything that asks "what is this window working?"
    reads them: `_current_pane_task`'s clobber gate, `session status` focal
    resolution, and the hook's spawn-bind. Spawn has published them since the
    launcher existed (internal/spawnlaunchcmd/tmux_driver.go); neither resume
    path did, so a resumed window's identity was stale or absent (E-2104).

    `@endless_session_uuid` is written here rather than left to the hook's
    per-event self-heal (internal/hookcmd/claude.go): the self-heal only lands
    once the resumed session's first event fires, and only if the hook is wired
    in that worktree at all — the resolved UUID is already in hand, so waiting
    on either is strictly worse.

    `@endless_spawned_by` is deliberately untouched. It records which session
    CREATED this window, and resume creates no window — it moves into one that
    already exists, whoever made it.

    Best-effort, exactly like the spawn launcher's own writes: no pane, or a
    failing set-option, must not stop a recovery. The cwd-derived bind (E-1291)
    still binds the resumed session from its worktree.
    """
    if not pane:
        return
    for key, value in (
        ("@endless_task_id", "" if task_id is None else str(task_id)),
        ("@endless_project_id", "" if not project_id else str(project_id)),
        ("@endless_session_uuid", uuid),
    ):
        if value:
            _tmux_run(["set-option", "-w", "-t", pane, key, value])


def build_pane_layout(pane: str, cwd: str) -> None:
    """Build the standard Endless pane layout around `pane` (E-2106).

    Delegates to `endless-go spawn-layout`, which is the same builder `task
    spawn` runs — the split geometry lives in exactly one place
    (internal/spawnlaunchcmd/layout.go) rather than being reimplemented once per
    verb that ends up with a lone Claude pane.

    Best-effort, and silent about it: every caller is on its way to starting a
    session, and a window that came up with one pane instead of three is a
    worse window, not a failed recovery.
    """
    import subprocess
    from endless.event_bridge import _resolve_endless_go

    if not pane:
        return
    try:
        go_bin = _resolve_endless_go()
    except Exception:
        return
    try:
        subprocess.run(
            [go_bin, "spawn-layout", "--pane", pane, "--cwd", cwd],
            capture_output=True, text=True, timeout=10,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return


def _window_claimed_task() -> int | None:
    """The task id THIS tmux window claims via `@endless_task_id`, or None.

    None covers every way there is no claim to disagree with: no tmux, no
    `$TMUX_PANE`, a failed query, the option unset (tmux prints an empty line
    for one), or a value that is not a task id. A window carrying no claim is
    the ordinary case `session resume` is run from — a plain recovery shell —
    and must not be gated. A caller outside the task-session server has no
    window there, so it carries no claim either (E-2644).

    Read through `display-message`, the same way `_spawner_pane` reads
    `@endless_spawned_by`: `show-options -w` needs the option to exist to print
    anything useful, while a format string renders an unset option as empty.
    """
    pane = _own_tasks_pane()
    if not pane:
        return None
    res = _tmux_run(
        ["display-message", "-p", "-t", pane, "#{@endless_task_id}"]
    )
    if not res or res.returncode != 0:
        return None
    val = res.stdout.strip()
    return int(val) if val.isdigit() else None


def _tmux_window_of(pane: str) -> tuple[str, str] | None:
    """(window_id, human label) for the tmux window holding `pane`, or None.

    The id (`@N`) is what identity comparisons use — unique and stale-proof per
    server. The label is what a refusal prints, because `@7` tells a human
    nothing about which tab to go look at and `main:3 (E-2168-…)` tells them
    exactly.
    """
    if not pane:
        return None
    res = _tmux_run([
        "display-message", "-p", "-t", pane,
        "#{window_id} #{session_name}:#{window_index} #{window_name}",
    ])
    if not res or res.returncode != 0:
        return None
    parts = res.stdout.strip().split(None, 2)
    if not parts or not parts[0].startswith("@"):
        return None
    window_id = parts[0]
    address = parts[1] if len(parts) > 1 else window_id
    name = parts[2] if len(parts) > 2 else ""
    return window_id, f"{address} ({name})" if name else address


def _live_window_claiming(task_id: int) -> tuple[str, int] | None:
    """(window label, endless session id) for a LIVE window OTHER than this one
    holding a session on `task_id` — or None when there is no such window.

    Backs `--rebind`'s own refusal (E-2168). The invariant is `tmux window ==
    Endless task == one or more Claude sessions`, in SERIES: rebinding this
    window onto a task that a live window is already working creates exactly the
    parallel state that forbids.

    Liveness is DERIVED, never read off a `state` column (E-1898), so the
    candidate set comes from `_live_sessions` — the Go `list-live` query, which
    already drops ended rows and sessions whose pane was observably absent from
    a tmux server it reached. A claim left behind by a dead session must not
    block a recovery, which is also why an unresolvable window answers None
    rather than blocking: `_tmux_window_of` fails for a pane on a server this
    process cannot reach, and unprovable is not the same as live.

    This window is excluded by window id rather than by pane id: `session
    resume` is most often run from a sibling shell pane, so the pane asking is
    routinely not the pane the live session sits in, while the WINDOW is the
    same one — and a session in this very window is not a parallel claim, it is
    the one being re-entered.
    """
    try:
        live = _live_sessions(all_projects=True)
    except Exception:
        return None
    here = _tmux_window_of(_own_tasks_pane() or "")
    here_id = here[0] if here else None
    for row in live:
        raw = row.get("task_id")
        if raw is None or int(raw) != task_id:
            continue
        window = _tmux_window_of(row.get("pane_id") or "")
        if window is None or window[0] == here_id:
            continue
        return window[1], int(row.get("endless_session_id") or 0)
    return None


def _require_window_claim(ref: str, rebind: bool) -> None:
    """Gate `session resume` on WHICH TASK this tmux window already claims.

    Two refusals from one read-only resolution of `ref` (E-2168):

    1. The window claims a DIFFERENT task than the resume target. Resume is
       about to rewrite `@endless_task_id` — `_bind_pane_window_options` has
       done that on every resume since E-2104 — and overwriting another task's
       claim without saying so is how a restored window silently changed hands.
       `--rebind` is the permission. It rewrites the WINDOW option only;
       `sessions.task_id` is write-once under ED-1560 and is not touched, which
       is why the flag cannot breach that invariant rather than merely
       happening not to.
    2. `--rebind` itself, when a LIVE window still claims the target — see
       `_live_window_claiming`. Checked on the flag's presence, not on whether a
       mismatch was found, because the parallel state comes from the resume
       landing here at all. It cannot fire in the case the flag exists for
       (after a crash there is no live window), so it costs the recovery path
       nothing and catches only misuse.

    `ref` is resolved through `_try_resume_target` — the read-only Go
    `resume-target` query — for the reason `_resume_replaces_other_work` uses it
    (E-1968/E-2112): the gate runs BEFORE `_resolve_resume`, which can mint a
    container task and a worktree, so a refusal here leaves nothing behind.

    An unresolvable `ref` is waved through: `_resolve_resume` is about to
    produce the real diagnostic, and a gate has no business guessing at one. A
    target holding NO task is not — resolution would mint one, so the window's
    claim really is about to be overwritten with a different task, and that is
    the case `--rebind` names.
    """
    claimed = _window_claimed_task()
    if claimed is None and not rebind:
        return
    target = _try_resume_target(ref)
    if target is None:
        return
    raw = target.get("task_id")
    target_task = None if raw is None else int(raw)

    if rebind and target_task is not None:
        held = _live_window_claiming(target_task)
        if held is not None:
            window, eid = held
            # No inventory row — the gate postdates it (E-2168). NO-REPORT for
            # the same reason the clobber gate is: the invariant is absolute,
            # and the route that honours it (go to the window that already has
            # the task) needs nobody's permission. Closing the other window is
            # the one route that destroys live work, so it stays human-only.
            raise agent_help.no_report(
                f"tmux window {window} is LIVE on E-{target_task} "
                f"(session {eid}), so this window was not rebound onto it — "
                f"that would leave two windows working one task.",
                f"Run `endless session goto E-{target_task}` to work in the "
                f"window that already has it",
                text=(f"tmux window {window} is LIVE on E-{target_task} "
                      f"(session {eid}). Rebinding this window onto it would "
                      f"leave two windows working one task at the same time.\n"
                      f"  Go to the window that already has it:\n"
                      f"      endless session goto E-{target_task}"),
                human_remedy="\n  Or close that window first, then rebind.",
            )

    if claimed is None or claimed == target_task or rebind:
        return
    label = (
        f"E-{target_task}" if target_task is not None
        else "the task this resume would mint"
    )
    # No inventory row — the gate postdates it (E-2168). NO-REPORT, with
    # `--rebind` moved out of what an agent reads: the docstring above calls
    # the flag "the permission", and a permission named in a refusal is a
    # permission an agent grants itself. The route that takes nothing over —
    # open a new window — is the agent's, and it is the whole remedy it needs.
    raise agent_help.no_report(
        f"This tmux window claims E-{claimed}, not {label}, so the resume was "
        f"refused. The window's claim was not rewritten and nothing was "
        f"launched.",
        f"Run `endless session goto {ref} --resume` to open the target in a "
        f"new window and leave this window's claim alone",
        text=(f"This tmux window claims E-{claimed}, not {label}. `session "
              f"resume` rewrites the window's `@endless_task_id`, and taking "
              f"a window over from the task it claims should be a decision, "
              f"not a side effect.\n"
              f"  To leave this window's claim alone, open a new window "
              f"instead:\n"
              f"      endless session goto {ref} --resume"),
        human_remedy=(
            f"\n  A tmux crash restores a window's layout and name but not "
            f"its `@endless_*` options, so a stale claim is what recovery "
            f"looks like:\n"
            f"      endless session resume {ref} --rebind"
        ),
    )


def _require_lone_pane(
    verb: str, ref: str, no_sibling_panes: bool = False
) -> None:
    """Refuse `session resume` in a tmux window that holds more than one pane.

    Resume execs in place and then builds the standard layout around the pane it
    took over, which only makes sense in a window that holds nothing else: in a
    populated window the splits land among panes the user arranged, resizing
    work they are in the middle of. `session goto --resume` is the verb that
    opens a NEW window, so that sibling verb is the route out when the panes are
    yours.

    `no_sibling_panes` (`--no-sibling-panes`, E-2168) is the route out when they
    are NOT. A tmux crash leaves tmux-resurrect's restored window crowded with
    panes holding dead shells — a layout nobody arranged and nobody is in the
    middle of — and the sibling verb abandons it for a new window, losing the
    layout and scrollback the restore just recovered. The flag says so, and
    resume proceeds. The layout is still built afterwards: a recovered window
    should come back looking like a spawned one, which is the point of
    recovering it rather than opening a new one.

    A no-op outside tmux: there is no window to be crowded, and nothing to lay
    out. Also a no-op when the pane list cannot be read — unprovable is not the
    same as crowded, and refusing a recovery on a failed tmux query would make
    the command less reliable than the thing it is recovering from.
    """
    if no_sibling_panes:
        return
    panes = _tmux_window_pane_ids()
    if panes is None or len(panes) <= 1:
        return
    # `--no-sibling-panes` is `human_remedy`: whether the panes in this window
    # are debris or work somebody is in the middle of is the one thing the
    # command cannot see and an agent cannot judge, so the flag that asserts
    # "debris" is not an agent's to pass. The NEW-window route costs nothing
    # and is always correct, which makes this NO-REPORT rather than a question.
    raise agent_help.no_report(
        f"This tmux window holds {len(panes)} panes, so `{verb}` was refused "
        f"— it takes over this pane and would resize them. Nothing was "
        f"launched.",
        f"Run `endless session goto {ref} --resume` to open the session in a "
        f"new window",
        text=(f"This tmux window holds {len(panes)} panes. `{verb}` takes "
              f"over the current pane and lays out the window around it, "
              f"which would resize the panes you arranged.\n"
              f"  If the panes are yours, open the session in a NEW window:\n"
              f"      endless session goto {ref} --resume"),
        human_remedy=(
            f"\n  If they are debris a tmux crash restored, take this window "
            f"over:\n"
            f"      endless session resume {ref} --no-sibling-panes"
        ),
    )


def _resume_replaces_other_work(ref: str, held_task: int) -> bool:
    """Would resuming `ref` in this pane replace work other than `held_task`?

    The second half of `session resume`'s clobber gate (E-1968). That gate
    protects the pane's live session from being exec'd over — but when the
    resume TARGET is the very task the pane already holds, there is no other
    work to protect, and refusing is refusing to re-enter where you already
    are (E-2112). That is not a corner case: it is what a pane looks like once
    its Claude process has died while the window still carries the task's
    `@endless_*` identity, which is the situation `session resume` exists for.
    Before this, the refusal named the same task twice and sent you to
    `session goto E-<held> --resume` — a new window for the task you were
    already sitting in.

    Read-only, which is what lets it run inside the gate rather than after
    resolution: `_try_resume_target` is the Go `resume-target` query, so it
    resolves without minting the container task and worktree `_resolve_resume`
    can create. The gate therefore still leaves nothing behind when it refuses.
    It does resolve `ref` twice on this path — once here, once in
    `_resolve_resume` — which is a millisecond on a recovery command, and
    cheaper than threading a pre-resolved target through the helper `session
    goto --resume` shares.

    Anything the comparison cannot settle answers True and the gate stands: an
    unresolvable ref, or a target session holding no task (resolution would
    mint one, which is by definition other work). Only a target whose task IS
    the held task is waved through.
    """
    target = _try_resume_target(ref)
    if target is None:
        return True
    task = target.get("task_id")
    return task is None or int(task) != held_task


def resume_session(
    ref: str,
    review: str | None = None,
    reopen: str | None = None,
    dry_run: bool = False,
    force: bool = False,
    new_transcript: bool = False,
    rebind: bool = False,
    no_sibling_panes: bool = False,
    new_window: bool = False,
) -> None:
    """Relaunch a lost Claude session in the current tmux pane.

    Resolves `ref` (a task id off the tmux tab, or a session id / Claude UUID)
    to its session UUID and task worktree, cd's into the worktree, and execs
    `claude --resume <uuid>` — replacing this process so the resumed session
    takes over the current pane. This recovers sessions whose panes died in a
    tmux crash: their transcripts and database rows survive the crash intact.

    `--review`/`--reopen` (E-1801) recover a session whose worktree was dropped
    after landing: `--review` rebuilds a detached, read-mostly inspection tree
    (no status change); `--reopen` rebuilds a working branch and, for a
    done/rejected task, flips it to `revisit`. Each accepts an optional base ref
    (`--review=<ref>`); bare, they use `.landed` (the latest landing).

    `--dry-run` stops one line short of the exec: everything the resume needs is
    resolved (and any worktree or container task it implies is created), then the
    `claude --resume` launch is declined and the resolved target is printed as
    JSON instead. E-1918 widened it from the `--review`/`--reopen` paths to
    every path, so the whole command is testable without launching Claude; it
    costs nothing, since the plain path already filled the same dict.
    `--print-decision` is its deprecated spelling, kept working.

    To resume a non-live target in a NEW window instead of clobbering the
    current pane, use `session goto <ref> --resume` (E-1797).

    A target whose transcript file is gone is REFUSED before anything is
    launched (E-2106) — see `_require_transcript`. `--new-transcript` is the
    give-up route: it starts a plain `claude` in the task's worktree instead of
    resuming, so the work carries on in a new conversation. The window choice
    and the give-up choice are independent, so the flag is on `session goto
    --resume` too.

    A target that is already RUNNING — live in any project, or resumed by a
    `claude --resume` process somewhere — is refused too (E-2519), with
    `session goto <ref>` named as the way to it: a second Claude on one
    transcript corrupts it. See `_running_refusal`. `--new-transcript` opens
    a new transcript, so it is not checked.

    Once the pane is taken over, the standard three-pane layout is built around
    it — the one `task spawn` builds, from the same builder. That is only
    coherent in a window that holds this pane alone, so a populated window is
    refused with `session goto --resume` named as the route.

    `--rebind` and `--no-sibling-panes` (E-2168) are what let resume re-enter a
    window tmux-resurrect restored after a crash. The restore brings back the
    window's name, layout, panes and cwds but NOT its `@endless_*` options, so
    the window is left crowded with dead shells while its task claim is stale or
    absent, and resume refuses on both grounds. Each flag names exactly one
    thing it permits — `--rebind` the stale claim, `--no-sibling-panes` the
    debris — so a run that needed only one does not silently waive the other:

        endless session resume E-NNNN --rebind --no-sibling-panes

    Neither implies the other and neither touches `--force`, which still governs
    replacing LIVE work in this pane. See `_require_window_claim` for why
    `--rebind` cannot breach `sessions.task_id`'s write-once invariant, and for
    the one case it refuses in.

    `--force` (E-1968) is required when the pane this runs in already holds a
    session working a task: the exec replaces that session, and doing it to live
    work should be a decision, not a side effect. `--dry-run` never needs it —
    it does not reach the exec, and neither does self-resume: re-entering the
    task the pane already holds replaces nothing worth protecting (E-2112).

    Because the exec replaces the pane's session, it also rewrites the window's
    `@endless_*` identity to match the resumed target before launching
    (E-2104) — see `_bind_pane_window_options`.

    The pane must be on Endless's task-session server (E-2519): every Claude
    Endless runs is there, and nowhere else is a place a resumed session can
    be found again. Anywhere else — the console server, a personal tmux, a
    plain shell — the resume is refused before anything is launched, and the
    two routes that DO open the session there are named: `session goto <ref>
    --resume`, or `--new-window`, which opens the resume in a new window of
    that server exactly as goto --resume does and then focuses it the same
    way (`_goto_pane`). `--dry-run` launches nothing and is not gated.
    """
    if review is not None and reopen is not None:
        raise agent_help.no_report(
            "--review and --reopen are mutually exclusive.",
            "Retry with only one of the two flags",
        )
    if new_window:
        _resume_in_new_window(ref, new_transcript, review=review, reopen=reopen,
                              dry_run=dry_run, force=force, rebind=rebind,
                              no_sibling_panes=no_sibling_panes)
        return
    if not dry_run:
        _require_tasks_pane(ref)

    # E-1968: refuse to clobber a pane that holds live work. Checked BEFORE
    # `_resolve_resume`, which can mint a container task and a worktree — a
    # refusal must not leave those behind. Skipped for --dry-run, which stops
    # short of the exec and so replaces nothing.
    if not force and not dry_run:
        held = _current_pane_task()
        if held is not None and _resume_replaces_other_work(ref, held[1]):
            _eid, held_task = held
            # `--force` is `human_remedy`. It waives the protection of a LIVE
            # session's work, which is the decision this gate exists to make
            # somebody take; an agent offered the flag takes it. Only the
            # new-window route is offered as the agent's remedy.
            raise agent_help.no_report(
                f"This pane is working E-{held_task}, so the resume was "
                f"refused — it execs in place and would replace that live "
                f"session. Nothing was launched.",
                f"Run `endless session goto {ref} --resume` to open the "
                f"target in a new window",
                text=(f"This pane is working E-{held_task}. `session resume` "
                      f"execs in place, so it would replace that session.\n"
                      f"  Open the target in a NEW window instead:\n"
                      f"      endless session goto {ref} --resume"),
                human_remedy="\n  Or pass --force to replace this pane.",
            )

    # E-2168: refuse to silently take a window over from the task it claims.
    # Beside the clobber gate and for the same reason it sits here: BEFORE
    # `_resolve_resume`, which can mint a container task and a worktree, so a
    # refusal leaves neither behind (E-1968's ordering). Skipped for --dry-run,
    # which rewrites no window option because it never reaches the exec.
    if not dry_run:
        _require_window_claim(ref, rebind)

    # E-2519: refuse a target that is already running, before `_resolve_resume`
    # for E-1968's reason — a refusal must leave no minted task or worktree
    # behind. Skipped for --dry-run, which launches nothing.
    target = _resume_target(ref)
    if not dry_run and not new_transcript:
        refusal = _running_refusal(ref, target, drop_resume=False)
        if refusal is not None:
            raise refusal

    intent = "review" if review is not None else "reopen" if reopen is not None else None
    override = review if review is not None else reopen

    decision: dict = {}
    uuid, worktree, label, eid = _resolve_resume(
        ref, intent=intent, override=override, decision_out=decision,
        target=target,
    )

    if dry_run:
        click.echo(json_mod.dumps(decision, indent=2))
        return

    # E-2106: the transcript check comes before `_require_claude`, before the
    # pane identity is bound, and before the exec — so a refusal leaves the pane
    # exactly as it found it.
    if not new_transcript:
        _require_transcript(uuid, label, f"endless session resume {ref}")

    _require_lone_pane("session resume", ref, no_sibling_panes)

    claude = _require_claude()

    pane = os.environ.get("TMUX_PANE", "")
    if new_transcript:
        # A progress notice, not a refusal: nothing is being decided and
        # nothing is being withheld, so it carries no verdict and no directive.
        agent_help.info(
            f"• Starting a FRESH session on {label} in "
            f"{_short_path(worktree)} — session {eid}'s transcript "
            f"({uuid[:8]}…) is not being resumed.",
            err=True,
        )
        argv = ["claude"]
        task = decision.get("task_id")
        if task is not None:
            os.environ[NEW_TRANSCRIPT_ENV] = str(int(task))
        # The old uuid is deliberately NOT republished as the window's
        # `@endless_session_uuid`: the pane is about to hold a DIFFERENT
        # session, and the new one's own hook publishes its uuid on its first
        # event. Task and project identity DO carry over — that is what the
        # SessionStart bind reads to attach the new session to this task.
        bind_uuid = ""
    else:
        agent_help.info(
            f"• Resuming session {eid} ({label}) in {_short_path(worktree)} "
            f"→ claude --resume {uuid[:8]}…",
            err=True,
        )
        argv = ["claude", "--resume", uuid]
        bind_uuid = uuid
        # Not a fresh start, whatever this shell inherited.
        os.environ.pop(NEW_TRANSCRIPT_ENV, None)

    # After `_require_claude`, so a resume that cannot launch leaves the pane's
    # identity as it found it.
    _bind_pane_window_options(
        pane, decision.get("task_id"), decision.get("project_id"), bind_uuid,
    )
    # Before the exec, which replaces this process and so can orchestrate
    # nothing afterward — the same reason spawn lays its window out from the
    # spawner rather than from the launched pane.
    build_pane_layout(pane, worktree)
    os.chdir(worktree)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execvp(claude, argv)


def resume_tmux_windows(
    ref: str | None,
    tmux_session: str | None,
    all_tmux_sessions: bool,
    dry_run: bool = False,
    other_flags: dict[str, bool] | None = None,
) -> None:
    """`session resume --tmux-session NAME | --all-tmux-sessions` (E-2196).

    A passthrough to `endless-go resume-windows`, which owns the whole sweep:
    enumerating windows, the live-session check, choosing and clearing panes,
    and typing `session resume E-NNNN --rebind` into each kept pane. Only the
    argument rules live here, as Click usage errors.

    Refused under `--db sandbox`: the typed commands change into each task's
    project root and run against that project's REAL database, so a sweep
    that decided from a sandbox would act on sessions it never looked at.
    """
    import shutil
    import subprocess

    from endless import config

    # No inventory rows in this function — the sweep postdates the audit
    # (E-2196). All four argument rules are the invocation being malformed,
    # which the caller rewrites and re-runs, so all four are NO-REPORT.
    # `exit_code=2` on each because the `click.UsageError` they replace exited
    # 2, and a status that silently became 1 changes what a script reading it
    # concludes.
    if tmux_session is not None and all_tmux_sessions:
        raise agent_help.no_report(
            "--tmux-session and --all-tmux-sessions are mutually exclusive.",
            "Retry with only one of the two flags",
            exit_code=2)
    if ref is not None:
        raise agent_help.no_report(
            f"REF ({ref}) resumes one session in this pane; --tmux-session / "
            f"--all-tmux-sessions resume every task window. Give one or the other.",
            "Retry with either the REF or the sweep flag, not both",
            exit_code=2)
    if tmux_session == "":
        raise agent_help.no_report(
            "--tmux-session needs a tmux session name.",
            "Retry with `--tmux-session <name>`, or with --all-tmux-sessions",
            exit_code=2)
    extra = [flag for flag, on in (other_flags or {}).items() if on]
    if extra:
        raise agent_help.no_report(
            f"{', '.join(extra)} applies to a single REF, not to "
            f"--tmux-session / --all-tmux-sessions.",
            f"Retry without {', '.join(extra)}, or resume a single REF",
            exit_code=2)
    config.require_db_context()
    if config.db_context_is_sandbox():
        # The remedy is a context change the caller can make on its own, so
        # NO-REPORT: `--db main` is already what the message says to do.
        raise agent_help.no_report(
            "--tmux-session / --all-tmux-sessions act on real tmux windows and "
            "resume real sessions, so they do not run against a sandbox "
            "database. Re-run with --db main.",
            "Re-run the sweep with --db main")

    go_bin = shutil.which("endless-go")
    if not go_bin:
        raise agent_help.report(
            "endless-go binary not found on PATH.",
            "how to install endless-go or get it onto PATH")
    argv = [go_bin, *config.go_db_context_args(), "resume-windows"]
    argv += (["--tmux-session", tmux_session] if tmux_session is not None
             else ["--all-tmux-sessions"])
    if dry_run:
        argv.append("--dry-run")
    code = subprocess.run(argv).returncode
    if code != 0:
        # The sweep inherited this process's stderr, so whatever it had to say
        # it has already said, with its own classification. Ending on its
        # status adds nothing in Endless's voice to an outcome Endless did not
        # produce.
        agent_help.passthrough_exit(code)


def show_history(
    session_value: str | None,
    show_tools: str | None = None,
    show_timestamps: bool = False,
    limit: int | None = None,
    no_limit: bool = False,
    sort_asc: bool = False,
    as_json: bool = False,
):
    """Show conversation history for a session.

    With no session_value, defaults to the current session via companion file
    auto-resolution (E-992): in tmux, the sole sibling Claude pane in the
    current window; outside tmux, an explicit id is required.

    Unlike the task listings, the cap stays in SQL here (E-2071): a session's
    messages run to tens of thousands of rows carrying full message text, so
    fetching them all to count them is the expensive part. The query takes a
    probe window and a COUNT supplies the exact remainder.
    """
    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    if session_value is None:
        live = _live_sessions(all_projects=True)
        c = _resolve_companion(None, live, list_hint="endless session list")
        session_value = str(c.get("endless_session_id"))
    session = _resolve_session(session_value)
    session_id = session["session_id"]

    # Build query
    where = "WHERE session_id = ?"
    params: list = [session_id]

    if not show_tools:
        where += " AND role != 'tool_use'"

    order = "ASC" if sort_asc else "DESC"
    probe = rowcap.probe_limit(cap)
    rows = db.query(
        f"SELECT id, role, content, tool_name, created_at "
        f"FROM session_messages {where} "
        f"ORDER BY created_at {order}, id {order} "
        + ("LIMIT ?" if probe is not None else ""),
        tuple(params + ([probe] if probe is not None else [])),
    )
    hidden = 0
    if cap is not None and len(rows) > cap:
        total = db.scalar(
            f"SELECT count(*) FROM session_messages {where}", tuple(params)) or 0
        rows, hidden = rowcap.cap_rows(rows, cap, total)

    if not rows:
        click.echo(
            click.style("•", fg="cyan")
            + f" No messages for session {session['id']}"
        )
        return

    if as_json:
        import json
        out = [
            {
                "id": r["id"],
                "role": r["role"],
                "content": r["content"],
                "tool_name": r["tool_name"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    # If reverse chron, reverse for display so newest is at bottom (natural reading)
    if not sort_asc:
        rows = list(reversed(rows))

    # The footer goes where the missing messages WOULD be. Default order takes
    # the newest N and displays them oldest-first, so what was dropped is older
    # than everything on screen — above the first line, not below the last.
    # Under --sort asc the window starts at the beginning and the tail is what
    # is missing, so the footer moves to the bottom.
    if not sort_asc:
        rowcap.echo_footer(hidden)

    for row in rows:
        role = row["role"]
        content = row["content"]

        if role == "tool_use":
            mode = "full" if show_tools == "full" else "truncated"
            formatted = _format_tool_content(content, row["tool_name"], mode)
            lines = formatted.split("\n")
            if show_timestamps:
                ts = _format_ts(row["created_at"])
                click.echo(click.style(f"  Tool: ", fg="yellow", dim=True) + click.style(lines[0], dim=True))
                for line in lines[1:]:
                    click.echo(click.style(f"  {line}", dim=True))
            else:
                click.echo(click.style(f"  Tool: ", fg="yellow", dim=True) + click.style(lines[0], dim=True))
                for line in lines[1:]:
                    click.echo(click.style(f"  {line}", dim=True))
            click.echo()
            continue

        if role == "user":
            label = "User"
            label_color = "cyan"
            label_upper = "USER"
        else:
            label = "Claude"
            label_color = "green"
            label_upper = "CLAUDE"

        if show_timestamps:
            ts = _format_ts(row["created_at"])
            click.echo(click.style(f"{label_upper} [{ts}]", fg=label_color))
            click.echo(content)
        else:
            click.echo(
                click.style(f"{label}: ", fg=label_color, dim=True)
                + content.split("\n")[0]
            )
            # Print remaining lines without label
            for line in content.split("\n")[1:]:
                click.echo(line)

        click.echo()

    if sort_asc:
        rowcap.echo_footer(hidden)


def session_monitor_restart(
    tmux_session: str | None = None,
    all_tmux_sessions: bool = False,
    dry_run: bool = False,
) -> None:
    """Respawn session-monitor panes in place (E-2194).

    Thin pass-through to `endless-go session-monitor restart`, which finds the
    panes each monitor tagged, respawns the live ones and clears stale tags. The
    scope rules (current session by default, a usage error outside tmux) live
    there, so Python only forwards the flags.
    """
    import shutil
    import subprocess

    # No inventory rows here either — the verb postdates the audit (E-2194).
    # Same answers as the sweep above: a malformed invocation the caller
    # rewrites (NO-REPORT, exit 2, the status the UsageError carried), and a
    # missing binary nobody but the user can install.
    if tmux_session is not None and all_tmux_sessions:
        raise agent_help.no_report(
            "--tmux-session and --all-tmux-sessions are mutually exclusive.",
            "Retry with only one of the two flags",
            exit_code=2,
        )

    go_bin = shutil.which("endless-go")
    if not go_bin:
        raise agent_help.report(
            "endless-go binary not found on PATH.",
            "how to install endless-go or get it onto PATH",
        )

    args = [go_bin, "session-monitor", "restart"]
    if tmux_session is not None:
        args += ["--tmux-session", tmux_session]
    if all_tmux_sessions:
        args.append("--all-tmux-sessions")
    if dry_run:
        args.append("--dry-run")
    result = subprocess.run(args)
    if result.returncode != 0:
        # The restart inherited this process's streams, so it has already said
        # whatever it had to say, classified at the Go site that said it.
        agent_help.passthrough_exit(result.returncode)


def session_status_resolve(
    show_all: bool = False,
    tree: bool = False,
    monitor: bool = False,
    show_hidden: bool = False,
    graph: bool = False,
    only_hidden: bool = False,
    as_json: bool = False,
    show_suppressed: bool = False,
) -> None:
    """Render the per-session status view (E-1465, renamed E-1688).

    Backs both `endless session status` (one-shot snapshot) and `endless session
    monitor` (the live, looping dashboard, monitor=True). Thin pass-through to
    `endless-go session-status`, which resolves the focal task for the current
    tmux window, gathers the cross-session rows, and renders the
    width/color-aware table itself. We inherit this process's stdout/stderr so
    the Go side detects the real terminal width and color profile; TMUX_PANE is
    inherited via the environment for focal resolution.

    With monitor=True (`--monitor`) the Go side redraws every 2s until
    interrupted; Ctrl-C is the intended exit, so we swallow the KeyboardInterrupt
    (the Go child already restored the cursor on its own SIGINT handler).

    --show-hidden / --only-hidden select how this session's per-session hidden
    tasks (E-1914) are rendered; they are mutually exclusive and rejected here so
    the user gets a click-shaped error rather than the Go flag parser's.
    --show-suppressed (E-2293) also renders rows another live session stewards.
    --json dumps the row set as data instead of drawing it.

    The Go subcommand pins the main DB (sessions live there regardless of cwd),
    so no --db is threaded.
    """
    import shutil
    import subprocess

    if show_hidden and only_hidden:
        raise agent_help.no_report(
            "--show-hidden and --only-hidden are mutually exclusive.",
            "Retry with only one of the two flags",
        )

    go_bin = shutil.which("endless-go")
    if not go_bin:
        raise agent_help.report(
            "endless-go binary not found on PATH.",
            "how to install endless-go or get it onto PATH",
        )

    args = [go_bin, "session-status"]
    if show_all:
        args.append("--all")
    if tree:
        args.append("--tree")
    if graph:
        args.append("--graph")
    if monitor:
        args.append("--monitor")
    if show_hidden:
        args.append("--show-hidden")
    if only_hidden:
        args.append("--only-hidden")
    if show_suppressed:
        args.append("--show-suppressed")
    if as_json:
        args.append("--json")
    try:
        result = subprocess.run(args)
    except KeyboardInterrupt:
        return
    if result.returncode != 0:
        # `session-status` draws straight to the inherited terminal — Python
        # never sees its stderr, so there is nothing here to wrap and no class
        # to choose. Whatever Go printed carries its own verdict; this passes
        # the status on and adds no second voice.
        agent_help.passthrough_exit(result.returncode)


# Fixed-width state glyphs for `session list` (E-1914), read from the registry
# that owns them rather than spelled here (E-2105). The old view printed the raw
# state word, and `needs_input` is 11 characters against `idle`'s 4 — so a single
# needs-input row shoved every following column right and the table read as
# ragged. A one-column glyph per state makes the width constant by construction.
#
# Keyed by the vocabulary, so a state added in Go arrives here with its glyph and
# needs no edit on this side. That is the whole reason this is not a literal any
# more: a fifth state landing in a hardcoded map would render as the
# should-never-happen marker below, in a view whose entire point is that the
# column is legible.
SESSION_STATE_ICONS = {
    state: session_states.glyph(state)
    for state in session_states.all_states()
}

# Glyph for a state not in the map — a should-never-happen marker, matching the
# ⁇-for-unknown idiom in internal/sessionstatuscmd. Obtained by asking the
# registry about something that is deliberately NOT a state, which is how this
# side gets the marker without holding a copy of it.
SESSION_STATE_UNKNOWN_ICON = session_states.glyph("")

# Printed under the table. Static (every state, always) rather than built from
# the rows present: the legend is short, and a stable legend line means the eye
# learns one mapping instead of re-reading a different one every invocation.
#
# Lowercased here rather than in the registry: the labels are the vocabulary's
# words, the casing is this view's own choice.
SESSION_STATE_LEGEND = "   ".join(
    f"{SESSION_STATE_ICONS[state]} {session_states.label(state).lower()}"
    for state in session_states.all_states()
)


def _session_state_icon(state: str | None) -> str:
    return SESSION_STATE_ICONS.get(state or "", SESSION_STATE_UNKNOWN_ICON)


def _state_sort_case() -> str:
    """`session list`'s state-priority ordering, as a SQL CASE.

    Built from the DisplayOrder group's rank rather than typed out, so the
    reading order lives with the vocabulary. It is deliberately NOT the
    lifecycle order: a working session is the most interesting row, a blocked
    one the next, and the dead sort last.
    """
    whens = " ".join(
        f"WHEN '{state}' THEN {position}"
        for position, state in enumerate(session_states.get("display-order"))
    )
    return f"CASE s.state {whens} END"


def _current_project_name() -> str:
    """The project `session list` defaults to — the one enclosing cwd.

    Sessions are machine-scoped, so the unfiltered list spans every project the
    user has ever worked in; defaulting to the current one is what makes the
    command answer "what is going on HERE". `--all-projects` restores the old
    machine-wide behavior and `--project <name>` picks another, so the error
    below is always recoverable without leaving the directory.
    """
    from endless.task_cmd import _resolve_project

    try:
        _project_id, name = _resolve_project(None)
    except click.ClickException:
        raise agent_help.no_report(
            "Not in a registered project directory, so `session list` had no "
            "current project to default to. Nothing was listed.",
            "Retry with --all-projects for every project, or with --project "
            "<name> for one",
            text=("Not in a registered project directory, so there is no "
                  "current project to default to.\n"
                  "Use 'endless session list --all-projects' for every "
                  "project, or '--project <name>' for one."),
        ) from None
    return name


def list_sessions(
    project_name: str | None = None,
    all_projects: bool = False,
    show_all: bool = False,
    show_hidden: bool = False,
    show_empty: bool = False,
    state_filter: str | None = None,
    sort_by: str | None = None,
    limit: int | None = None,
    no_limit: bool = False,
    as_json: bool = False,
):
    """List recent sessions, defaulting to the project enclosing cwd (E-1914).

    The cap stays in SQL (E-2071): each row pays a correlated subquery counting
    that session's messages, so fetching every session to count them is the
    expensive part. The total this view already computed for its heading doubles
    as the footer's exact remainder.
    """
    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    # Not a precedence rule: naming a project and asking for all of them are
    # contradictory requests, and silently honoring one would answer a question
    # the user did not ask.
    if project_name and all_projects:
        raise agent_help.no_report(
            "--project and --all-projects are mutually exclusive.",
            "Retry with only one of the two flags",
        )
    if not project_name and not all_projects:
        project_name = _current_project_name()

    where = "WHERE 1=1"
    params: list = []

    if show_hidden:
        where += " AND s.hidden = 1"
    elif not show_all:
        where += " AND s.hidden = 0"

    if project_name:
        where += " AND p.name = ?"
        params.append(project_name)

    if state_filter:
        where += " AND s.state = ?"
        params.append(state_filter)

    if not show_all:
        # Only show sessions from registered projects (unless --all)
        if not project_name:
            where += " AND s.project_id IS NOT NULL"

        # A session that never claimed a task (E-1914). Once the discussion
        # Summary column gave way to the active task's id and title, such a row
        # renders as two blank cells — it can no longer say anything. This is not
        # a rare edge either: on a long-lived DB they are the MAJORITY of the
        # roster (384 of 750 at the time of writing), and all but 14 of those had
        # never touched a task at all, so the listing was mostly empty rows.
        #
        # Omitted rather than dropped: --all reveals them, alongside the hidden
        # and empty sessions it already reveals — same kind of noise, same
        # switch. They stay fully addressable by id in the meantime (`session
        # show`, `session goto`), so nothing becomes unreachable.
        where += " AND s.task_id IS NOT NULL"

        if not show_empty:
            # Filter out empty sessions
            where += (
                " AND (SELECT count(*) FROM session_messages m "
                "WHERE m.session_id = s.session_id) > 0"
            )
            # Exclude the throwaway sessions the old recap generator's
            # `claude -p` calls left behind. The generator is gone (E-1906)
            # and stopped creating these before that (E-1470), so this now
            # filters historical rows only — kept because those rows are
            # still in every long-lived DB.
            where += (
                " AND NOT EXISTS (SELECT 1 FROM session_messages m "
                "WHERE m.session_id = s.session_id AND m.role = 'user' "
                "AND (m.content LIKE 'Summarize this conversation in 2-3 sentences%'"
                " OR m.content LIKE 'Write a one-line summary of this conversation%')"
                " ORDER BY m.created_at ASC LIMIT 1)"
            )
            # Exclude error/login sessions. This used to read s.summary; the
            # column went in E-2074, but the flag it set alongside itself did
            # not — monitor.hideIfErrorGreeting still marks such a row hidden,
            # and `hidden` is already excluded above unless --all. So the filter
            # is not lost, it moved to the column that always carried it.

    sort_map = {
        "id": "s.id DESC",
        "project": "project_name, s.id DESC",
        "state": (_state_sort_case() +
                  ", COALESCE(s.last_activity, s.started_at) DESC"),
        "count": "msg_count DESC",
    }
    # Default sort: state priority (working first, ended last), then recency
    order = sort_map.get(sort_by, sort_map["state"])

    probe = rowcap.probe_limit(cap)
    if probe is not None:
        params.append(probe)

    rows = db.query(
        f"SELECT s.id, s.session_id, s.state, "
        f"s.started_at, s.last_activity, s.hidden, s.task_id, "
        f"COALESCE(t.title, '') as task_title, "
        f"COALESCE(p.name, '') as project_name, "
        f"(SELECT count(*) FROM session_messages m WHERE m.session_id = s.session_id) as msg_count "
        f"FROM sessions s "
        f"LEFT JOIN projects p ON s.project_id = p.id "
        f"LEFT JOIN live_tasks t ON t.id = s.task_id "
        f"{where} "
        f"ORDER BY {order} "
        + ("LIMIT ?" if probe is not None else ""),
        tuple(params),
    )

    if not rows:
        click.echo(
            click.style("•", fg="cyan") + " No sessions found"
        )
        return

    # Counted before the split so the heading and the footer agree, and with the
    # probe row excluded from the params it was appended to.
    count_params = tuple(params[:-1]) if probe is not None else tuple(params)
    total_count = db.scalar(
        f"SELECT count(*) FROM sessions s "
        f"LEFT JOIN projects p ON s.project_id = p.id "
        f"{where}",
        count_params,
    ) or 0
    rows, hidden = rowcap.cap_rows(rows, cap, total_count)

    if as_json:
        import json
        # Shape is unchanged apart from the new task_id field. In particular
        # `state` stays the raw word: the glyph substitution is a rendering
        # decision for humans reading a fixed-width table, and encoding it here
        # would force every consumer to learn the icon vocabulary.
        out = [
            {
                "id": r["id"],
                "session_id": r["session_id"][:12],
                "project": r["project_name"],
                "state": r["state"],
                "task_id": r["task_id"],
                "messages": r["msg_count"],
                "started": r["started_at"],
            }
            for r in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    try:
        term_width = os.get_terminal_size().columns
    except OSError:
        term_width = 120

    # The Project column exists only when the output actually spans more than one
    # project; for the single-project case the project name is stated once, in the
    # header, instead of repeated on every row.
    project_names = {r["project_name"] for r in rows}
    multi_project = len(project_names) > 1

    click.echo()
    heading = "Sessions"
    if total_count > len(rows):
        heading += f" ({len(rows)} of {total_count})"
    if not multi_project:
        only = next(iter(project_names))
        if only:
            heading += f" — project: {only}"
    click.echo(click.style(heading, bold=True))

    def task_cell(row) -> str:
        return f"E-{row['task_id']}" if row["task_id"] else ""

    gap = "  "
    id_w = max(4, max(len(str(r["id"])) for r in rows))
    # The state column is exactly one column wide — that is the whole point of the
    # glyphs (see SESSION_STATE_ICONS). ◆ heads it because there is no one-letter
    # word for "state" that would not read as data.
    state_w = 1
    task_w = max(len("Task"), max(len(task_cell(r)) for r in rows))
    msg_w = max(len("Msgs"), max(len(str(r["msg_count"])) for r in rows))
    proj_w = max(len("Project"), max(len(r["project_name"]) for r in rows)) if multi_project else 0

    columns = [("ID", id_w, "<"), ("◆", state_w, "<")]
    if multi_project:
        columns.append(("Project", proj_w, "<"))
    columns += [("Task", task_w, "<"), ("Msgs", msg_w, ">")]

    fixed = sum(w for _, w, _ in columns) + len(gap) * len(columns)
    title_w = max(20, term_width - fixed)

    click.echo(gap.join(f"{name:{align}{w}}" for name, w, align in columns) + gap + "Title")
    click.echo(gap.join("─" * w for _, w, _ in columns) + gap + "─" * title_w)

    for row in rows:
        title = " ".join((row["task_title"] or "").split())
        if len(title) > title_w:
            title = title[:title_w - 1] + "…"
        cells = [f"{row['id']:<{id_w}}", f"{_session_state_icon(row['state']):<{state_w}}"]
        if multi_project:
            cells.append(f"{row['project_name']:<{proj_w}}")
        cells += [f"{task_cell(row):<{task_w}}", f"{row['msg_count']:>{msg_w}}"]
        click.echo(gap.join(cells) + gap + title)

    rowcap.echo_footer(hidden)
    click.echo()
    click.echo(click.style(SESSION_STATE_LEGEND, dim=True))
    click.echo()


def search_sessions(
    query: str,
    project_name: str | None = None,
    limit: int | None = None,
    no_limit: bool = False,
    as_json: bool = False,
):
    """Search across all session messages using FTS5.

    Same reasoning as `show_history` (E-2071): the corpus is every message ever
    recorded, so the cap stays in SQL and a COUNT over the same MATCH supplies
    the exact remainder for the footer.
    """
    cap = rowcap.resolve_cap(limit, no_limit, machine=as_json)
    where = ""
    params: list = []

    if project_name:
        where = (
            "AND sm.session_id IN ("
            "  SELECT s.session_id FROM sessions s "
            "  JOIN projects p ON s.project_id = p.id "
            "  WHERE p.name = ?"
            ")"
        )
        params.append(project_name)

    probe = rowcap.probe_limit(cap)
    if probe is not None:
        params.append(probe)

    rows = db.query(
        f"SELECT sm.id, sm.session_id, sm.role, sm.content, sm.created_at, "
        f"s.id as db_id, COALESCE(p.name, '') as project_name "
        f"FROM session_messages_fts fts "
        f"JOIN session_messages sm ON sm.id = fts.rowid "
        f"JOIN sessions s ON s.session_id = sm.session_id "
        f"LEFT JOIN projects p ON s.project_id = p.id "
        f"WHERE session_messages_fts MATCH ? {where} "
        f"ORDER BY sm.created_at DESC "
        + ("LIMIT ?" if probe is not None else ""),
        tuple([query] + params),
    )

    if not rows:
        click.echo(
            click.style("•", fg="cyan")
            + f" No messages matching '{query}'"
        )
        return

    # The COUNT runs ONLY when the probe row proved there is more to count. An
    # FTS count over the whole message corpus is not free, and a search that fit
    # inside the cap already knows its own total.
    total = len(rows)
    hidden = 0
    if cap is not None and len(rows) > cap:
        count_params = params[:-1] if probe is not None else params
        total = db.scalar(
            f"SELECT count(*) FROM session_messages_fts fts "
            f"JOIN session_messages sm ON sm.id = fts.rowid "
            f"WHERE session_messages_fts MATCH ? {where}",
            tuple([query] + count_params),
        ) or len(rows)
        rows, hidden = rowcap.cap_rows(rows, cap, total)

    if as_json:
        import json
        out = [
            {
                "session_id": r["db_id"],
                "project": r["project_name"],
                "role": r["role"],
                "content": r["content"][:200],
                "created_at": r["created_at"],
            }
            for r in rows
        ]
        click.echo(json.dumps(provenance.attach(out), indent=2))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    click.echo()
    click.echo(click.style(f"Search: '{query}'", bold=True))
    click.echo()

    for row in rows:
        role = row["role"]
        content = row["content"]

        # Session context
        meta = click.style(
            f"  [session {row['db_id']}, {row['project_name']}]",
            dim=True,
        )

        if role == "tool_use":
            formatted = _format_tool_content(content, None, "oneline")
            click.echo(
                click.style("Tool: ", fg="yellow", dim=True)
                + click.style(formatted, dim=True)
                + meta
            )
        else:
            role_color = "cyan" if role == "user" else "green"
            role_label = "User" if role == "user" else "Claude"
            # Single line preview
            preview = content.replace("\n", " ")
            if len(preview) > 200:
                preview = preview[:200] + "…"
            click.echo(
                click.style(f"{role_label}: ", fg=role_color, dim=True)
                + preview
                + meta
            )

    rowcap.echo_footer(hidden)
    click.echo()
    # `total`, not len(rows): a count that reports the height of the render is
    # the sentence E-2071 was filed against.
    click.echo(click.style(f"{total} match(es)", dim=True))


def hide_sessions(session_values: list[str]):
    """Hide sessions from the list."""
    for value in session_values:
        session = _resolve_session(value)
        db.execute(
            "UPDATE sessions SET hidden = 1 WHERE session_id = ?",
            (session["session_id"],),
        )
        click.echo(
            click.style("•", fg="cyan")
            + f" Hidden session {session['id']}"
        )


def unhide_sessions(session_values: list[str]):
    """Unhide sessions."""
    for value in session_values:
        session = _resolve_session(value)
        db.execute(
            "UPDATE sessions SET hidden = 0 WHERE session_id = ?",
            (session["session_id"],),
        )
        click.echo(
            click.style("•", fg="cyan")
            + f" Unhidden session {session['id']}"
        )


def _resolve_hide_session(session_value: str | None) -> int:
    """The session a `session hide/unhide --task` applies to (E-1914).

    An explicit positional value wins; otherwise it is the session running the
    command, resolved by the same four-layer lookup every other session-attributed
    CLI call uses. Hiding is per (session, task), so there is no sane fallback
    when no session resolves — a hide with no session to belong to would be a global
    hide, which is the one thing this feature must never be.
    """
    if session_value:
        return _resolve_session(session_value)["id"]

    from endless.task_cmd import _current_endless_session_id

    session_id = _current_endless_session_id()
    if session_id is None:
        raise agent_help.no_report(
            "No current Endless session resolved, so there was nothing to "
            "hide the task FOR. Nothing was hidden.",
            "Retry naming the session explicitly — an ES- id from `endless "
            "session list` or `endless session id`",
            text=("No current Endless session, so there is nothing to hide "
                  "the task FOR — hiding is per-session.\n"
                  "Name the session explicitly: endless session hide ES-<id> "
                  "--task <task-id>"),
        )
    return session_id


def hide_session_tasks(
    session_value: str | None,
    task_refs: list[str],
    unhide: bool = False,
):
    """Hide (or unhide) tasks in ONE session's `session status` listing (E-1914).

    Display-scoped and session-scoped: it changes nothing about the task, and no
    other session's view moves. A hide never expires on its own — no status
    transition clears it, `unverified` included.

    Unhiding a task this session has NOT hidden pins it instead (E-2293): the
    row then stays on this session's board even while another session stewards
    it, until a `session hide --task` clears the pin. Hiding the session's own
    claimed task is refused; hiding its mere focus is not.

    The write is the Go executor's (`session_tasks.hidden` /
    `session_tasks.unhidden`), on the same emit path as `session task delete`:
    it validates the ids as a set before applying any, and reports no-ops
    rather than failing on them.
    """
    from endless.session_task_cmd import emit_membership

    session_id = _resolve_hide_session(session_value)
    kind = "session_tasks.unhidden" if unhide else "session_tasks.hidden"
    # --task has always taken a bare number too; the shared validator wants E-.
    refs = tuple(f"E-{r.strip()}" if r.strip().isdigit() else r for r in task_refs)
    emit_membership(kind, refs, session_id)


def _format_ts(ts: str) -> str:
    """Format an ISO timestamp for display."""
    if not ts:
        return ""
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.strftime("%Y-%m-%d %-I:%M %p").lower()
    except (ValueError, AttributeError):
        return ts[:19]


# --- session cd (E-990) -----------------------------------------------------

def _tmux_pane_cwd_map() -> dict[str, str]:
    """Return {pane_id: pane_current_path} for every live tmux pane.

    Used to enrich live-session records with `cwd` on demand (E-1426),
    replacing the companion file's stored `cwd` field. One tmux call
    serves N sessions. Returns an empty dict when tmux is unavailable;
    callers fall back to "" for cwd on miss.

    Tmux-specific by design — non-tmux harnesses (e.g. a future Claude
    started outside tmux with a `pid:N` process value) get no entry and
    therefore an empty cwd. Their own platform helper adds the lookup
    when the time comes.
    """
    result = _tmux_run(["list-panes", "-a", "-F", "#{pane_id} #{pane_current_path}"])
    if not result or result.returncode != 0:
        return {}
    out: dict[str, str] = {}
    for line in result.stdout.splitlines():
        parts = line.split(" ", 1)
        if len(parts) == 2 and parts[0]:
            out[parts[0]] = parts[1]
    return out


def _worktree_path_for_task(project_root: Path, task_id: int | None) -> str:
    """Return the absolute worktree path for `task_id`, or "" if none.

    Mirrors the Go helper monitor.WorktreePathForTask: looks for
    <project_root>/.endless/worktrees/e-<task_id> or .../e-<task_id>-*.
    Lexicographically-first match wins; result is "" when nothing exists.
    """
    if not task_id or task_id <= 0:
        return ""
    worktrees_dir = project_root / ".endless" / "worktrees"
    if not worktrees_dir.is_dir():
        return ""
    prefix = f"e-{task_id}"
    candidates: list[Path] = []
    bare = worktrees_dir / prefix
    if bare.is_dir():
        candidates.append(bare)
    for child in worktrees_dir.iterdir():
        if child.name.startswith(prefix + "-") and child.is_dir():
            candidates.append(child)
    if not candidates:
        return ""
    candidates.sort(key=lambda p: p.name)
    return str(candidates[0])


def _live_sessions(
    project_root: Path | None = None, harness: str = "claude", *,
    all_projects: bool = False,
) -> list[dict]:
    """Return live Claude sessions, sourced from the DB: the project's at
    `project_root`, or every project's with `all_projects` (E-2358).

    Which of the two a caller wants turns on whether it has a specific id.
    Session and task ids are global, and a session working another project's
    task can be recorded under the project it started in, so a lookup by id
    scoped to the cwd's project missed a session `task show` called live —
    `session goto ES-1259` refused "No live session" from go-cfgstore while
    the pane sat there. Every resolver of one named session or task, and of
    the session in a given pane (as specific as an id), passes `all_projects`.
    Listings with no id, such as `session cd --all`, keep the cwd's scope.

    Replaces `_read_live_companions` (E-1426). Shells out to
    `endless-go session-query list-live` so this Python layer doesn't
    extend the legacy `db.query` pattern (per E-894).

    Each dict carries the fields the rest of this module expects from a
    companion record — endless_session_id, harness_session_id, harness,
    pane_id, cwd, worktree_path, started_at — plus richer DB fields
    (state, task_id, last_activity). `worktree_path` is computed from the
    session's OWN project root, which each row carries, never from the
    caller's: in all-projects mode there is no caller's project to assume,
    and even in scoped mode the two are the same project. The `pid` field of
    the old companion record is intentionally absent: liveness is decided
    Go-side, which filters out both ended rows and sessions whose pane was
    observably absent from a tmux server it actually reached (E-1898). A
    session whose server could NOT be reached is still reported, carrying
    `liveness: "unknown"` — unprovable is not the same as gone.

    The `harness` filter currently only accepts "claude"; future
    harnesses would each get their own per-platform list helper.
    """
    import subprocess

    from endless import config
    if all_projects:
        scope = ["--all-projects"]
    elif project_root is not None:
        scope = ["--project-root", str(project_root)]
    else:
        raise ValueError("_live_sessions: a project_root or all_projects is required")
    try:
        result = subprocess.run(
            ["endless-go", *config.go_db_context_args(),
             "session-query", "list-live", *scope],
            capture_output=True, text=True, timeout=5,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    try:
        raw = provenance.rows_of(json_mod.loads(result.stdout))
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []

    pane_cwds = _tmux_pane_cwd_map()
    live: list[dict] = []
    for r in raw:
        if not isinstance(r, dict):
            continue
        if r.get("platform") != harness:
            continue
        pane_id = r.get("pane_id")
        own_root = r.get("project_path") or ""
        live.append({
            "endless_session_id": r.get("endless_session_id"),
            "harness_session_id": r.get("session_id"),
            "harness": r.get("platform"),
            "pane_id": pane_id or "",
            "cwd": pane_cwds.get(pane_id or "", ""),
            "worktree_path": (
                _worktree_path_for_task(Path(own_root), r.get("task_id"))
                if own_root else ""
            ),
            "started_at": r.get("started_at") or "",
            "state": r.get("state"),
            "task_id": r.get("task_id"),
            "last_activity": r.get("last_activity") or "",
            # E-2300: the claim refusal words an `unknown` owner differently,
            # and names `endless start` only when its Endless server is down.
            "liveness": r.get("liveness") or "",
            "endless_server_down": bool(r.get("endless_server_down")),
        })
    return live


def _project_root_for_cwd() -> Path:
    """Resolve the project root for the current working directory.

    Walks up from cwd looking for a registered project path. Falls back to
    cwd itself if not registered (companion files are still per-project).

    Both sides of the comparison are normalized (E-2002): cwd on the way in,
    and each candidate row inside match_project_row, so a project reached
    through a symlink resolves to its registered root instead of falling
    through to cwd. The return is the RESOLVED form — this is a directory,
    not the `~/...` the column holds (E-2011).
    """
    from endless import config

    cwd = resolved(Path.cwd())
    candidate = cwd
    while True:
        row = match_project_row(candidate)
        if row is not None:
            # The nearest row decides (E-2251): an ignored one means cwd is in
            # no project, so the walk stops rather than reaching past it.
            if row[1] == config.IGNORED_STATUS:
                return cwd
            return resolved(row[0])
        if candidate.parent == candidate:
            break
        candidate = candidate.parent
    return cwd


def _tmux_window_pane_ids() -> list[str] | None:
    """Return pane ids in the tmux window containing TMUX_PANE, or None
    if not in a pane of the task-session server (E-2644).

    MUST scope with -t $TMUX_PANE. A bare `tmux list-panes` resolves
    against tmux's *currently active* pane in the user's client, not
    the pane of the calling process — so a subprocess spawned from
    pane %150 would see panes for whatever window the user happened to
    be focused on at that instant (E-1395). The bug silently
    misattributed claim/bind/emit_event session resolution to siblings
    in unrelated windows.
    """
    pane = _own_tasks_pane()
    if not pane:
        return None
    result = _tmux_run(["list-panes", "-t", pane, "-F", "#{pane_id}"])
    if not result or result.returncode != 0:
        return None
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def _target_path(c: dict) -> str:
    """Return the worktree_path if its directory exists, else cwd.

    The companion file's worktree_path can go stale between hook events
    (a worktree gets removed without firing a refresh). Validating at
    read time means readers fall back to cwd silently rather than
    emitting a path that no longer exists. (E-1037 / E-1038.)
    """
    wt = c.get("worktree_path") or ""
    if wt and os.path.isdir(wt):
        return wt
    return c.get("cwd") or ""


def _short_path(p: str) -> str:
    """Replace the user's home prefix with '~' for display. (E-1049.)

    Display-only; never use the result for actual cd/exec — shells don't
    expand '~' inside single-quoted strings, which is what shlex.quote
    produces for paths with metacharacters.
    """
    if not p:
        return p
    home = os.path.expanduser("~")
    if p == home:
        return "~"
    if p.startswith(home + "/"):
        return "~" + p[len(home):]
    return p


def _emit_resolution_status(c: dict, target_path: str, target: str = "auto") -> None:
    """Emit confirmation status (and warning if applicable) to stderr.

    Silence is wrong when a command produces no visible effect: the user
    can't tell if anything happened. Status goes to stderr so stdout stays
    clean for shell evaluation. (E-1047.)

    Paths are shortened with ~ for display only (E-1049); stdout's cd
    target keeps the full path so shell eval works correctly.

    The stale-worktree warning fires only for target='auto' — that's the
    only mode that silently falls back from worktree to cwd. Explicit
    targets (worktree, cwd, project) either succeed cleanly or surface
    their own error. (E-1050.)
    """
    eid = c.get("endless_session_id", "")
    if target == "auto":
        wt = c.get("worktree_path") or ""
        if wt and not os.path.isdir(wt):
            # A warning, not a refusal: the fallback already happened and the
            # path on stdout is a real directory, so nothing is blocked and
            # there is nothing to retry. It stays on this command's stderr
            # rather than going to the errors channel because it is about the
            # resolution the caller just asked for, not a condition the user
            # has to go and fix.
            agent_help.warn.no_report(
                f"! worktree {_short_path(wt)} no longer exists; falling back to cwd",
                "The path printed on stdout is the cwd; pass --target to "
                "choose one explicitly",
            )
    # A progress notice. Shell-captured commands print nothing to stdout but
    # the path, so this line is the only confirmation anything happened — and
    # it carries no verdict, because nothing was refused.
    agent_help.info(f"• Session {eid} → {_short_path(target_path)}", err=True)


def _session_project_root(c: dict) -> str:
    """Look up the project root for a companion's session via DB. (E-1050.)"""
    eid = c.get("endless_session_id")
    if not eid:
        return ""
    rows = db.query(
        "SELECT p.path FROM sessions s "
        "LEFT JOIN projects p ON s.project_id = p.id "
        "WHERE s.id = ?",
        (eid,),
    )
    if not rows:
        return ""
    # The column is STORED form; this is a cd target (E-2011).
    return str(resolved(rows[0]["path"])) if rows[0]["path"] else ""


def _resolve_target(c: dict, target: str) -> str:
    """Resolve the cd target for the given --target choice. (E-1050.)

    Every failure here is the `--target` choice being wrong for this session —
    a retry with a different one is the whole remedy, and nothing has been
    changed — so all four are NO-REPORT.

    E-2159 moved the exit here too. The message used to be printed in this
    function and the `SystemExit(1)` raised by the caller off a None return,
    which meant the one thing the exit needed to know (which refusal it was
    ending on) lived in the other function. Refusing where the refusal is
    built is the same behavior with the verdict attached.
    """
    if target == "auto":
        return _target_path(c)
    if target == "cwd":
        return c.get("cwd") or ""
    if target == "worktree":
        wt = c.get("worktree_path") or ""
        if not wt:
            _refuse_on_stderr(agent_help.no_report(
                "Session has no worktree bound.",
                "Retry `endless session cd` with --target auto, cwd or project",
            ))
        if not os.path.isdir(wt):
            _refuse_on_stderr(agent_help.no_report(
                f"Worktree {_short_path(wt)} no longer exists.",
                "Retry with --target auto, cwd or project",
            ))
        return wt
    if target == "project":
        root = _session_project_root(c)
        if not root:
            _refuse_on_stderr(agent_help.no_report(
                "Could not determine project root for session.",
                "Retry with --target auto or cwd, or with --target project "
                "and no ref for the project root enclosing cwd",
            ))
        return root
    # Unreachable from the CLI — click.Choice on --target rejects an unknown
    # value first — and kept because this helper is also called in-process.
    _refuse_on_stderr(agent_help.no_report(
        f"Unknown --target value: {target}",
        "Retry with auto, worktree, project or cwd",
    ))


def _format_companion_row(c: dict) -> str:
    eid = c.get("endless_session_id", "")
    pane = c.get("pane_id", "") or "-"
    uuid = (c.get("harness_session_id", "") or "")[:12]
    target = _target_path(c)
    return f"{eid:<5} {pane:<6} {uuid:<14} {target}"


def _resolve_companion(
    session_ref: str | None,
    live: list[dict],
    list_hint: str = "endless session list",
) -> dict:
    """Match a session-ref against live companion records, or auto-resolve
    in tmux. Refuses on stderr and exits 1 on miss/ambiguity/no-tmux-no-arg.
    Returns the matched companion dict on success.

    The refusals print through `_refuse_on_stderr` rather than being raised:
    every caller is a shell-wrapped verb (`session cd`, `session use`, `session
    history`, `session turn`), and Click's renderer would prepend `Error: ` to
    bytes these commands have never carried.
    """
    if session_ref:
        matches = _match_companions(live, session_ref)
        if len(matches) == 1:
            return matches[0]
        if not matches:
            _refuse_on_stderr(agent_help.no_report(
                f"No Claude session matches '{session_ref}'. "
                f"Run `{list_hint}` to see candidates.",
                f"Run `{list_hint}` and retry with one of the ids it lists",
            ))
        # A header plus one echo per row became one refusal carrying one
        # multi-line message. That is what lets the verdict bracket the whole
        # of it: a header and its rows written as separate echoes are separate
        # writes, and nothing can be said about where the list ends.
        _refuse_on_stderr(agent_help.no_report(
            f"'{session_ref}' matches {len(matches)} live sessions, so "
            f"nothing was resolved.",
            "Retry with the integer id, or with a longer UUID prefix, from "
            "the listed rows",
            text="\n".join(
                [f"Ambiguous: '{session_ref}' matches multiple sessions:"]
                + ["  " + _format_companion_row(c) for c in matches]
            ),
        ))

    # No arg: tmux-sibling auto-resolution.
    window_panes = _tmux_window_pane_ids()
    if window_panes is None:
        _refuse_on_stderr(agent_help.no_report(
            "Outside tmux, an explicit session id is required. "
            f"Run `{list_hint}` to see candidates.",
            f"Run `{list_hint}` and retry passing an explicit session id",
        ))

    my_pane = os.environ.get("TMUX_PANE", "")
    siblings = [
        c for c in live
        if c.get("pane_id") in window_panes and c.get("pane_id") != my_pane
    ]

    if len(siblings) == 1:
        return siblings[0]
    if not siblings:
        # An agent calling from its own Claude pane has that pane excluded, so
        # the no-arg default rarely resolves for one — which is exactly why the
        # remedy is "name the session", not "run it from somewhere else".
        _refuse_on_stderr(agent_help.no_report(
            "No sibling Claude pane in this tmux window. "
            f"Run `{list_hint}` to see all candidates project-wide.",
            f"Run `{list_hint}` and retry passing an explicit session id",
        ))
    # CONDITIONAL in the inventory, and it stays one: which pane is meant turns
    # on why the caller asked. An agent that wanted a particular session knows
    # its id and simply retries with it; a caller relaying "the other pane" for
    # the user has nothing here to choose between, and guessing would answer
    # about a session nobody named.
    _refuse_on_stderr(agent_help.report_if(
        f"{len(siblings)} sibling Claude panes in this window, so nothing was "
        f"resolved.",
        "the request was about 'the other pane' and nothing distinguishes the "
        "listed candidates",
        "retry with the id or UUID prefix of the session you want",
        "which of the listed panes is meant is theirs to say",
        text="\n".join(
            ["Multiple sibling Claude panes in this window:"]
            + ["  " + _format_companion_row(c) for c in siblings]
            + ["Specify one by id or UUID prefix."]
        ),
    ))


def session_cd_resolve(
    session_ref: str | None,
    show_all: bool = False,
    target: str = "auto",
) -> None:
    """Resolve a Claude session to a path and print it.

    --target choices (E-1050):
      auto      worktree if it exists, else cwd (default)
      worktree  worktree only; errors if not bound or missing
      project   project root from DB
      cwd       companion's cwd field as-is

    Designed for shell wrapping: `cd "$(endless session cd <id>)"`.
    Success prints just the path on stdout. Errors go to stderr with a
    non-zero exit.
    """
    project_root = _project_root_for_cwd()
    # `--all` is a listing and keeps the project's scope; a ref, or the
    # sibling pane in this window, names one session and is found in any
    # project (E-2358).
    if show_all:
        live = _live_sessions(project_root)
        if not live:
            # An empty listing, which exits 1 so a shell wrapper can tell
            # "nothing to cd to" from a path. Nothing is wrong and nothing can
            # be retried into existence, so there is nothing to report either.
            _refuse_on_stderr(agent_help.no_report(
                "No live Claude sessions in this project.",
                "There is nothing to list; continue without a live session",
            ))
        click.echo(f"{'ID':<5} {'Pane':<6} {'UUID':<14} CWD")
        for c in live:
            click.echo(_format_companion_row(c))
        return

    # --target project with no explicit session-ref: the project root is a
    # property of cwd, not of any session, so resolve it directly without
    # requiring a session to resolve. This lets `esp` return to the project
    # root even with no active session (e.g. after the Claude session has
    # exited). Equivalent to the tmux-sibling auto-resolution for the
    # in-tmux case, since siblings share the project root. An explicit
    # session-ref still flows through _resolve_companion below so a session
    # in a *different* project resolves to that project's root.
    if target == "project" and session_ref is None:
        click.echo(str(project_root))
        agent_help.info(
            f"• cwd → {_short_path(str(project_root))} (project root)",
            err=True,
        )
        return

    live = _live_sessions(all_projects=True)
    c = _resolve_companion(session_ref, live, list_hint="endless session cd --all")
    # `_resolve_target` refuses and exits on its own (E-2159), so a path
    # arriving here is a path.
    target_path = _resolve_target(c, target)
    click.echo(target_path)
    _emit_resolution_status(c, target_path, target=target)


def session_id_resolve() -> None:
    """Print the current Endless session's integer id for shell substitution.

    Designed for `ENDLESS_SESSION_ID="$(endless session id)"`. Success
    prints just the integer on stdout. Failure writes a one-line
    diagnostic to stderr and exits non-zero; stdout stays empty so the
    command substitution assigns the empty string rather than a
    diagnostic.
    """
    from endless.task_cmd import (
        _current_endless_session_id,
        _find_sibling_claude_session,
    )
    eid = _current_endless_session_id()
    if eid is not None:
        click.echo(eid)
        return

    # Four one-line refusals that used to share one echo and one exit. Each is
    # NO-REPORT and each has its own remedy, which is the reason they are built
    # separately now: the shared `msg` could carry what went wrong but not what
    # to do about it, and "export ENDLESS_SESSION_ID" is not the answer to a
    # value that is already set and malformed.
    env_id = os.environ.get("ENDLESS_SESSION_ID")
    pane = os.environ.get("TMUX_PANE")
    if env_id and not env_id.isdigit():
        refusal = agent_help.no_report(
            f"ENDLESS_SESSION_ID={env_id!r} is not an integer; "
            "the resolver only accepts digit strings.",
            "Retry with ENDLESS_SESSION_ID unset, or set to a digit id from "
            "`endless session list`",
        )
    elif not pane:
        refusal = agent_help.no_report(
            "No current Endless session: not in a tmux pane and "
            "ENDLESS_SESSION_ID is unset. Run from a Claude pane or "
            "export ENDLESS_SESSION_ID=<id>.",
            "Retry with ENDLESS_SESSION_ID=<id> on the call, taking the id "
            "from `endless session list`",
        )
    else:
        _, n = _find_sibling_claude_session()
        if n == 0:
            refusal = agent_help.no_report(
                "No current Endless session: this pane is not a Claude "
                "pane and no sibling Claude pane was found in this tmux "
                "window.",
                "Retry with ENDLESS_SESSION_ID=<id> on the call, taking the "
                "id from `endless session list`",
            )
        else:
            refusal = agent_help.no_report(
                f"Ambiguous Endless session: {n} sibling Claude panes "
                "in this tmux window. Run `endless session id` from the "
                "intended Claude pane, or export ENDLESS_SESSION_ID=<id>.",
                "Retry with ENDLESS_SESSION_ID=<id> naming the intended "
                "session",
            )
    _refuse_on_stderr(refusal)


def session_show_resolve(session_ref: str | None, as_json: bool = False) -> None:
    """Show details for a Claude session — current by default, or specified by ref.

    Sources the live session record from `_live_sessions` (the DB `sessions`
    table joined with the tmux pane map; E-1426 retired the old per-session
    JSON companion files) and joins per-session DB fields (state, started_at,
    last_activity, message count, active task) for a focused per-session view.
    """
    live = _live_sessions(all_projects=True)
    c = _resolve_companion(session_ref, live, list_hint="endless session list")

    eid = c.get("endless_session_id")
    rows = db.query(
        "SELECT s.state, s.started_at, s.last_activity, s.task_id, "
        "COALESCE(p.name, '') AS project_name, "
        "(SELECT count(*) FROM session_messages m WHERE m.session_id = s.session_id) AS msg_count "
        "FROM sessions s "
        "LEFT JOIN projects p ON s.project_id = p.id "
        "WHERE s.id = ?",
        (eid,),
    )
    if not rows:
        # A broken invariant: `list-live` just reported this session, so a
        # `sessions` row for it has to exist. The inventory's class column says
        # REPORT and its kind says fault; `fault` is the one that fits, because
        # there is nothing here for the user to decide — only something for
        # them to diagnose, which is exactly what fault's directive says.
        #
        # The `E-` prefix is wrong (a session is `ES-`) and is left wrong: the
        # bytes a person reads are not this task's to change.
        _refuse_on_stderr(agent_help.fault(
            f"Session E-{eid} not found in database."
        ))
    r = rows[0]

    task_info = None
    if r["task_id"]:
        t = db.query(
            "SELECT id, title, status FROM live_tasks WHERE id = ?",
            (r["task_id"],),
        )
        if t:
            task_info = t[0]


    if as_json:
        out = {
            "id": eid,
            "session_id": c.get("harness_session_id"),
            "harness": c.get("harness"),
            "project": r["project_name"],
            "state": r["state"],
            "started_at": r["started_at"],
            "last_activity": r["last_activity"],
            "messages": r["msg_count"],
            "pane_id": c.get("pane_id") or None,
            "cwd": c.get("cwd"),
            "worktree_path": c.get("worktree_path") or None,
            "task": (
                {"id": task_info["id"], "title": task_info["title"], "status": task_info["status"]}
                if task_info else None
            ),
        }
        click.echo(json_mod.dumps(out, indent=2))
        return

    click.echo()
    click.echo(click.style(f"Session E-{eid}", bold=True))
    click.echo(f"  UUID:          {c.get('harness_session_id', '')}")
    click.echo(f"  Harness:       {c.get('harness', '')}")
    click.echo(f"  Project:       {r['project_name']}")
    click.echo(f"  State:         {r['state']}")
    click.echo(f"  Started:       {r['started_at'] or '-'}")
    click.echo(f"  Last activity: {r['last_activity'] or '-'}")
    click.echo(f"  Messages:      {r['msg_count']}")
    click.echo(f"  Pane:          {c.get('pane_id') or '-'}")
    click.echo(f"  Cwd:           {c.get('cwd', '')}")
    if c.get("worktree_path"):
        click.echo(f"  Worktree:      {c.get('worktree_path')}")
    if task_info:
        click.echo(
            f"  Active task:   E-{task_info['id']} [{task_info['status']}] {task_info['title']}"
        )
    else:
        click.echo("  Active task:   (none)")
    click.echo()


# Module-level constant; tests patch this to a smaller value.
_USE_EXTENSION_TIMEOUT_SEC = 5

# The agent-facing remedy shared by every `use.sh` warning (E-2159). One
# constant because it is one answer: the activation block is emitted either
# way, so there is nothing to retry and nothing to report — only the
# extension's own output is missing.
_USE_EXTENSION_SKIPPED = (
    "Continue with the default activation block; the extension's output is "
    "absent"
)


def session_use_resolve(session_ref: str | None) -> None:
    """Print shell-evaluable activation for a Claude session (E-1014, E-1038).

    Designed for: eval "$(endless session use)"

    Emits a minimal block — cd to the session's worktree (if its directory
    exists) or cwd, plus ENDLESS_SESSION_ID. Other fields (harness, project
    root, etc.) are looked up on demand via 'endless session show <id>
    --json' so they're never stale.

    If a per-project extension script lives at .endless/extensions/use.sh,
    its stdout is appended after the default block. The extension runs with
    ENDLESS_SESSION_ID in its env and a hard 5s timeout. Warnings (security
    refusal, timeout, non-zero exit) go to stderr; the default block is
    always emitted regardless.
    """
    import shlex

    project_root = _project_root_for_cwd()
    live = _live_sessions(all_projects=True)
    c = _resolve_companion(session_ref, live, list_hint="endless session list")

    eid = c.get("endless_session_id", "")
    target_path = _target_path(c)  # validated: worktree if dir exists, else cwd

    lines = [
        f"cd {shlex.quote(target_path)}",
        f"export ENDLESS_SESSION_ID={shlex.quote(str(eid))}",
    ]

    extension = project_root / ".endless" / "extensions" / "use.sh"
    if extension.exists():
        ext_output = _run_use_extension(
            extension,
            {"ENDLESS_SESSION_ID": str(eid)},
        )
        if ext_output:
            lines.append(ext_output.rstrip())

    click.echo("\n".join(lines))
    _emit_resolution_status(c, target_path)


# Env vars that 'endless session use' is documented to export (E-1038
# reduced this to one). Kept as a constant so 'session forget' stays
# in lockstep — change the contract here, both ends update together.
SESSION_USE_EXPORTED_VARS = ("ENDLESS_SESSION_ID",)


def session_forget_resolve() -> None:
    """Print shell-evaluable lines that unset every var 'session use' sets.

    Designed for: eval "$(endless session forget)"

    Inverse of session_use_resolve. The session itself keeps running;
    only the current shell's pointer to it is cleared. Does not cd
    anywhere — the user can cd back manually or run esp.
    """
    for var in SESSION_USE_EXPORTED_VARS:
        click.echo(f"unset {var}")


def _run_use_extension(path: Path, extra_env: dict[str, str]) -> str | None:
    """Run a use.sh extension safely. Returns stdout on success/partial,
    None when the script is refused outright. Warnings go to stderr.
    """
    import stat
    import subprocess

    # Every warning in this function is NO-REPORT and blocks nothing: the
    # default activation block is emitted either way, so the extension's output
    # is the only thing lost. They stay on this command's stderr rather than
    # going to the errors channel because they are about the script this
    # invocation just declined to run.
    try:
        st = path.stat()
    except OSError as e:
        agent_help.warn.no_report(
            f"warning: cannot stat {path}: {e}", _USE_EXTENSION_SKIPPED)
        return None

    if not stat.S_ISREG(st.st_mode):
        agent_help.warn.no_report(
            f"warning: ignoring {path}: not a regular file", _USE_EXTENSION_SKIPPED)
        return None

    # The next two are security refusals of a project-authored script, so their
    # remedies deliberately do NOT name `chmod`/`chown`. Making an untrusted
    # script trusted enough to execute is the user's call, and an agent handed
    # the command would take it to get the output it was after.
    if st.st_mode & 0o002:
        agent_help.warn.no_report(
            f"warning: ignoring {path}: world-writable",
            _USE_EXTENSION_SKIPPED + "; whether to trust this script is not an agent's call")
        return None

    if st.st_uid != os.geteuid():
        agent_help.warn.no_report(
            f"warning: ignoring {path}: owned by different user (uid {st.st_uid})",
            _USE_EXTENSION_SKIPPED + "; whether to trust this script is not an agent's call")
        return None

    full_env = os.environ.copy()
    full_env.update(extra_env)

    try:
        result = subprocess.run(
            ["sh", str(path)],
            env=full_env,
            capture_output=True,
            text=True,
            timeout=_USE_EXTENSION_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        agent_help.warn.no_report(
            f"warning: {path} timed out after {_USE_EXTENSION_TIMEOUT_SEC}s; skipping",
            _USE_EXTENSION_SKIPPED)
        return None
    except OSError as e:
        agent_help.warn.no_report(
            f"warning: cannot run {path}: {e}", _USE_EXTENSION_SKIPPED)
        return None

    if result.stderr:
        # Pass the extension's stderr through verbatim. `info` rather than a
        # warning or a relay: the lines are a foreign, project-authored
        # script's own words, nothing here is refused, and Endless has no basis
        # for attaching a verdict to output it did not produce and cannot
        # classify. The inventory left the class CONDITIONAL for that reason;
        # an unprefixed notice is the one rendering that claims nothing.
        for line in result.stderr.rstrip().split("\n"):
            if line:
                agent_help.info(f"  [{path.name}] {line}", err=True)

    if result.returncode != 0:
        agent_help.warn.no_report(
            f"warning: {path} exited {result.returncode}; using its partial output",
            "Continue with the default activation block plus the extension's "
            "partial output")

    return result.stdout


def _match_companions(live: list[dict], ref: str) -> list[dict]:
    """Match a session-ref against live companions.

    An `ES-`/`es-` prefix is stripped first, then a numeric ref matches
    endless_session_id exactly. A `e-NNNN`/`E-NNNN` task-id form matches the
    live session whose active task is NNNN. Otherwise the ref is treated as a
    Claude UUID prefix (case-insensitive).

    Stripping the ES- prefix is what makes `session show`/`cd`/`use ES-NNN`
    work (E-1918): without it the ref skipped the isdigit() branch, fell
    through to the UUID-prefix branch, and matched nothing — so the one form
    `task show` prints and the guide tells sessions to prefer was the one form
    these three commands rejected.
    """
    if ref[:3].upper() == "ES-":
        ref = ref[3:]
    # Task-id form `e-NNNN` / `E-NNNN`: match the live session whose active
    # task is NNNN. The explicit `e-` prefix distinguishes this from a bare
    # numeric session-id ref below. (An ES- session ref was stripped above,
    # so it never reaches this branch.)
    m = re.fullmatch(r"[Ee]-(\d+)", ref.strip())
    if m is not None:
        target = int(m.group(1))
        return [c for c in live if c.get("task_id") == target]
    if ref.isdigit():
        target = int(ref)
        return [c for c in live if c.get("endless_session_id") == target]
    lo = ref.lower()
    return [
        c for c in live
        if (c.get("harness_session_id", "") or "").lower().startswith(lo)
    ]


# ---------------------------------------------------------------------------
# session goto / back — tmux session navigation with a back-stack (E-1681)
#
# `goto` switches the tmux client's focus to a target session's pane; `back`
# returns browser-style via a back-stack. The stack is ephemeral navigation
# state — its tokens resolve to tmux panes, which are only valid for the life of
# the tmux server — so it lives in a tmux server option keyed by the attached
# client (the navigator), NOT in the DB. For a single-terminal setup that one
# client == one global stack.
#
# A stack token is an endless session id (resolved to that session's *current*
# live pane at pop time, so a session that moved to a new pane still works); a
# source location that isn't a tracked session is stored as a raw "%pane" token.
# Capture is `goto`-only, so `back` predictably undoes your last `goto`.
#
# E-1682 built a durable, captures-everything navigation trail alongside this
# and E-2081 removed it; the back-stack is unrelated to that table and never
# depended on it.
# ---------------------------------------------------------------------------


# One `endless-go tmux tasks-target` answer per process (E-2519). A goto asks
# tmux several times — does the pane exist, the back-stack, the switch — and
# each would otherwise pay for a Go process to learn the same socket path.
# Tests clear it between runs (conftest).
_tasks_server_cache: list = []


def _tasks_server() -> tuple[str, str] | None:
    """Endless's task-session server as (socket, session) while it runs, else
    None. Memoized for this process; see `_tasks_server_cache`."""
    from endless import tmux_cmd
    if not _tasks_server_cache:
        _tasks_server_cache.append(tmux_cmd.tasks_server())
    return _tasks_server_cache[0]


def _require_tasks_server() -> tuple[str, str]:
    """The task-session server, or the refusal every window-opening verb makes
    while it is down: the same words as spawn's (E-2385), since the answer is
    the same — only the user starts Endless."""
    from endless import tmux_cmd
    tasks = _tasks_server()
    if tasks is None:
        raise agent_help.report(
            f"{tmux_cmd.NOT_RUNNING} Nothing was done.",
            tmux_cmd.NOT_RUNNING_DECISION,
        )
    return tasks


def _in_tasks_server() -> bool:
    """Whether this process runs in a pane of the task-session server."""
    from endless import tmux_cmd
    tasks = _tasks_server()
    return tasks is not None and tmux_cmd.in_server(tasks[0])


def _own_tasks_pane() -> str | None:
    """This process's `$TMUX_PANE` when it runs in a pane of the task-session
    server, else None — as if outside tmux.

    `_tmux_run` addresses that server, and a pane id is unique only per server
    (E-2196): typed from the console, the caller's `%5` names an unrelated task
    pane there. Every lookup that sends the caller's own pane as `-t` takes it
    from here (E-2644).
    """
    pane = os.environ.get("TMUX_PANE")
    if pane and _in_tasks_server():
        return pane
    return None


def _tmux_run(args: list[str], timeout: float = 2.0):
    """Run a tmux command on Endless's task-session server; return the
    CompletedProcess, or None on failure or while that server is not running.

    Every pane this module acts on is there (E-2519): Endless opens every task
    window on that server, so a goto, a back and a resume address it by socket
    path from wherever they are typed — `tmux -S <socket>`, as the guide says
    every Endless command reaches the two servers. Until then these ran bare
    `tmux`, which reaches whatever server the caller is in: typed into the
    console server, goto saw every task pane as unreachable, hinted `--resume`,
    and relaunched a running session into a second window.

    The caller's own `$TMUX` / `$TMUX_PANE` stay in the environment only when
    the caller IS in that server, so `-t $TMUX_PANE` and "the current client"
    resolve there as they always did. From any other server they are dropped:
    a pane id is unique per server, and the console's `%5` would otherwise
    name an unrelated task pane.
    """
    import subprocess
    tasks = _tasks_server()
    if tasks is None:
        return None
    env = dict(os.environ)
    if not _in_tasks_server():
        env.pop("TMUX", None)
        env.pop("TMUX_PANE", None)
    try:
        return subprocess.run(
            ["tmux", "-S", tasks[0], *args],
            capture_output=True, text=True, timeout=timeout, env=env,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None


def _pane_exists(pane: str) -> bool:
    """True if `pane` is a currently-existing tmux pane."""
    if not pane:
        return False
    res = _tmux_run(["display-message", "-p", "-t", pane, "#{pane_id}"])
    return bool(res and res.returncode == 0 and res.stdout.strip())


def _spawner_session_target() -> str | None:
    """The task-session server session a new window belongs in, as a
    new-window target — or None when the server is not running.

    Every window Endless creates has to say which session it belongs in
    (E-2125). tmux resolves an untargeted `new-window` against the "current"
    session, which off a command line means the most recently active session on
    the server — so a window asked for here surfaced in whichever session the
    person happened to be looking at, carrying nothing that said where it came
    from. A caller in a pane of the task-session server gets the window in that
    pane's own session (`$N:`); any other caller gets the server's tasks
    session (`=tasks:`), which is where every spawned window opens (E-2240) —
    the window never opens on the caller's own server (E-2519).

    The pane's session id is read from `$TMUX_PANE` rather than from `$TMUX`'s
    third field: `$TMUX` records the session a client was attached to when the
    process started, and goes stale as soon as the pane is moved. The trailing
    `:` is what makes tmux read the value as a session rather than as a window
    name; the leading `=` makes the name match exactly.
    """
    tasks = _tasks_server()
    if tasks is None:
        return None
    pane = _own_tasks_pane()
    if pane:
        res = _tmux_run(["display-message", "-p", "-t", pane, "#{session_id}"])
        if res and res.returncode == 0 and res.stdout.strip():
            return f"{res.stdout.strip()}:"
    return f"={tasks[1]}:"


def _tmux_switch_client(pane: str) -> bool:
    """Switch the tmux client to `pane`'s window/session. True on success."""
    res = _tmux_run(["switch-client", "-t", pane])
    return bool(res and res.returncode == 0)


def _focus_pane(pane: str) -> bool:
    """Show `pane` on the task-session server. True on success.

    A caller in that server has a client there, and it is switched. Any other
    caller — the console server, a personal tmux, a plain shell — has none, so
    the pane's window is selected on the server instead: the terminal attached
    there shows it, and `_say_where_shown` tells the caller how to reach it
    (E-2519). A `switch-client` from outside would move some other client, or
    none.
    """
    if _in_tasks_server():
        return _tmux_switch_client(pane)
    res = _tmux_run(["select-window", "-t", pane])
    if not res or res.returncode != 0:
        return False
    _tmux_run(["select-pane", "-t", pane])
    return True


def _tmux_session_name_of(pane: str) -> str:
    """The name of the tmux session holding `pane`, or "" when unknown."""
    res = _tmux_run(["display-message", "-p", "-t", pane, "#{session_name}"])
    return res.stdout.strip() if res and res.returncode == 0 else ""


def _reach_line(pane: str) -> str:
    """The command that puts `pane`'s window on a terminal, for a caller that
    is not in the task-session server: attach to the session holding it (the
    window is already selected). "" when it cannot be built."""
    import shlex
    tasks = _tasks_server()
    session = _tmux_session_name_of(pane)
    if tasks is None or not session:
        return ""
    target = shlex.quote(f"={session}")
    if target[0] != "'":  # zsh expands a bare `=word` to a command's path
        target = f"'{target}'"
    return f"tmux -S {shlex.quote(tasks[0])} attach -t {target}"


def _say_where_shown(pane: str) -> None:
    """After a focus from outside the task-session server: say the window is
    showing in the terminal attached there, or how to attach one (E-2519)."""
    res = _tmux_run(["list-clients", "-t", pane, "-F", "#{client_name}"])
    attached = bool(res and res.returncode == 0 and res.stdout.strip())
    if attached:
        agent_help.info(
            "• shown in the terminal attached to Endless's task-session server",
            err=True,
        )
        return
    line = _reach_line(pane)
    agent_help.info(
        "• no terminal is attached to Endless's task-session server"
        + (f"; attach one with:\n      {line}" if line else ""),
        err=True,
    )


def _backstack_key() -> str:
    """tmux server-option name holding the current client's back-stack.

    Scoped to the navigator = the attached tmux client (a tty path), sanitized
    to option-safe chars. An unresolvable client falls back to a shared key, so
    a single-terminal setup uses one stack either way.
    """
    res = _tmux_run(["display-message", "-p", "#{client_name}"])
    client = res.stdout.strip() if res and res.returncode == 0 else ""
    if not client:
        return "@endless_backstack"
    import re
    return "@endless_backstack_" + re.sub(r"[^A-Za-z0-9]", "_", client)


def _backstack_read(key: str) -> list[str]:
    res = _tmux_run(["show-options", "-gqv", key])
    if not res or res.returncode != 0:
        return []
    return [t for t in res.stdout.strip().split() if t]


def _backstack_write(key: str, stack: list[str]) -> None:
    _tmux_run(["set-option", "-g", key, " ".join(stack)])


def _backstack_push(key: str, token: str) -> None:
    stack = _backstack_read(key)
    stack.append(token)
    _backstack_write(key, stack)


def _backstack_pop(key: str) -> str | None:
    stack = _backstack_read(key)
    if not stack:
        return None
    top = stack.pop()
    _backstack_write(key, stack)
    return top


def _current_pane_token(live: list[dict]) -> str | None:
    """Token for the current pane to push onto the stack: its endless session id
    if the pane is a tracked session, else the raw pane id. None if no pane on
    the task-session server, where the stack's panes live (E-2644).
    """
    pane = _own_tasks_pane()
    if not pane:
        return None
    for c in live:
        if c.get("pane_id") == pane:
            eid = c.get("endless_session_id")
            if eid:
                return str(eid)
    return pane


def _resolve_session_token_to_pane(live: list[dict], token: str) -> str | None:
    """Resolve a back-stack token to a currently-live tmux pane, or None.

    A "%..." token is a raw pane id, used directly if it still exists. A numeric
    token is an endless session id, resolved to that session's current pane.
    """
    if token.startswith("%"):
        return token if _pane_exists(token) else None
    if token.isdigit():
        sid = int(token)
        for c in live:
            if c.get("endless_session_id") == sid:
                pane = c.get("pane_id") or ""
                return pane if _pane_exists(pane) else None
        return None
    return None


def _token_label(token: str, pane: str) -> str:
    if token.startswith("%"):
        return f"pane {pane}"
    return f"session {token} (pane {pane})"


class _GotoNotLive(Exception):
    """Raised by the goto resolvers when `ref` names a single target that has no
    LIVE, reachable pane (as opposed to being ambiguous or malformed). This is
    exactly the case `session goto --resume` can recover by relaunching in a new
    window, and the case whose error should point the user at `--resume` when the
    target is resumable (E-1797). Carries the ref (for the --resume hint and the
    resumable check) and the base error line (sans the trailing next-step hint,
    which `session_goto` appends based on whether the ref is resumable).
    """

    def __init__(self, ref: str, base: str):
        super().__init__(base)
        self.ref = ref
        self.base = base


def _goto_task(task_id: int, live: list[dict]) -> tuple[str, str]:
    """Resolve a task id to (pane, label): the most-recently-active live session
    working it. Raises _GotoNotLive if none is reachable.
    """
    from endless.task_cmd import task_id_display
    disp = task_id_display(task_id)
    cands = [c for c in live if c.get("task_id") == task_id]
    cands.sort(key=lambda c: c.get("last_activity") or "", reverse=True)
    for c in cands:
        pane = c.get("pane_id") or ""
        if pane and _pane_exists(pane):
            eid = c.get("endless_session_id", "")
            return pane, f"{disp} → session {eid} (pane {pane})"
    if cands:
        raise _GotoNotLive(
            disp, f"The live session on {disp} has no reachable tmux pane."
        )
    raise _GotoNotLive(disp, f"No live session on {disp}.")


def _goto_session(matches: list[dict], ref: str) -> tuple[str, str]:
    """Resolve session matches to (pane, label). Raises _GotoNotLive on
    no-match / unreachable pane; SystemExit(1) on ambiguity.
    """
    if not matches:
        raise _GotoNotLive(ref, f"No live session matches '{ref}'.")
    if len(matches) > 1:
        _refuse_on_stderr(agent_help.no_report(
            f"'{ref}' matches {len(matches)} live sessions, so goto resolved "
            f"nothing and focus did not move.",
            "Retry with the integer / ES- id, or a longer UUID prefix, from "
            "the listed rows",
            text="\n".join(
                [f"Ambiguous: '{ref}' matches multiple sessions:"]
                + ["  " + _format_companion_row(c) for c in matches]
            ),
        ))
    c = matches[0]
    eid = c.get("endless_session_id", "")
    pane = c.get("pane_id") or ""
    if not pane or not _pane_exists(pane):
        raise _GotoNotLive(ref, f"Session {eid} has no reachable tmux pane.")
    return pane, f"session {eid} (pane {pane})"


def _resolve_goto_target(ref: str, live: list[dict]) -> tuple[str, str]:
    """Resolve a goto ref to (target_pane, label).

    Forms: `ES-NNNN` -> session; `E-NNNN` -> task; bare `NNNN` -> a session id or
    a task id (errors if it matches both); `<uuid-prefix>` -> session. Raises
    _GotoNotLive when a single target resolves but has no live pane (recoverable
    by `--resume`), or SystemExit(1) with a stderr error on ambiguity.
    """
    from endless.task_cmd import task_id_display
    raw = ref.strip()

    # `ES-NNNN` (E-1261) names a session unambiguously, so it goes straight to
    # the session resolver and never hits the bare-integer ambiguity check below
    # — stating the id space is the whole point of the prefix. It is what
    # `task show`'s Created:/Sessions: block prints (E-1866). Resolution
    # continues on the bare digits so the not-live/--resume path downstream sees
    # the same ref shape a bare-integer goto produces.
    if raw.upper().startswith("ES-") and raw[3:].isdigit():
        digits = raw[3:]
        return _goto_session(_match_companions(live, digits), digits)

    if raw.upper().startswith("E-") and raw[2:].isdigit():
        return _goto_task(int(raw[2:]), live)

    if raw.isdigit():
        n = int(raw)
        sess_matches = [c for c in live if c.get("endless_session_id") == n]
        task_matches = [c for c in live if c.get("task_id") == n]
        if sess_matches and task_matches:
            _refuse_on_stderr(agent_help.no_report(
                f"'{raw}' is ambiguous: it matches both session {n} and the "
                f"live session on task {task_id_display(n)}. "
                f"Write 'E-{n}' for the task.",
                f"Retry with E-{n} for the task, or ES-{n} for the session",
            ))
        if sess_matches:
            return _goto_session(sess_matches, raw)
        if task_matches:
            return _goto_task(n, live)
        raise _GotoNotLive(
            raw, f"No live session matches '{raw}' (as a session id or a task)."
        )

    return _goto_session(_match_companions(live, raw), raw)


def _spawner_pane(live: list[dict]) -> tuple[str, str] | None:
    """Resolve this window's `@endless_spawned_by` to the spawner's current live
    pane, for `back`'s empty-stack fallback. Returns (pane, label) or None.

    None outside a pane of the task-session server (E-2644): there is no
    window there to have been spawned, and without `-t` tmux would read the
    option off whichever pane its current client shows.
    """
    pane = _own_tasks_pane()
    if not pane:
        return None
    res = _tmux_run(["display-message", "-p", "-t", pane, "#{@endless_spawned_by}"])
    if not res or res.returncode != 0:
        return None
    val = res.stdout.strip()
    if not val.isdigit():  # unset, or a "pid-NNN" fallback spawner id
        return None
    resolved = _resolve_session_token_to_pane(live, val)
    if not resolved:
        return None
    return resolved, f"spawning session {val} (pane {resolved})"


def _apply_revisit_intent(
    ref: str, revisit: bool, no_revisit: bool, target: dict | None = None,
) -> None:
    """Gate and apply `session goto --resume`'s `--revisit` / `--no-revisit`.

    `target` is the ref's resume target when the caller has it; None looks it
    up here, and a ref that resolves to nothing gates nothing.

    A target whose task is `confirmed` / `assumed` / `completed` is settled
    work. Reopening the session that did it is ambiguous — you might be picking
    the work back up, or you might just be reading it back — and the two mean
    opposite things for the task's status. So E-1968 makes the caller say which:

      --revisit      flip the task to `revisit` and open the session to continue
      --no-revisit   open the session read-only; leave the status alone

    Neither flag is required (or does anything) for a task in any other status:
    nothing about `underway`, `unverified`, `revisit` or the pre-work statuses
    is ambiguous. `declined` / `obsolete` refuse `--revisit` outright, matching
    `session resume --reopen` — reviving a deliberate decision not to do the
    work is an explicit act, not a navigation side effect.
    """
    if revisit and no_revisit:
        raise agent_help.no_report(
            "--revisit and --no-revisit are mutually exclusive: one reopens "
            "the task, the other leaves its status alone. Pick one.",
            "Retry with only one of the two flags",
        )
    if target is None:
        target = _try_resume_target(ref)
    if target is None:
        return
    task = target.get("task_id")
    status = target.get("task_status") or ""
    if task is None:
        return

    if revisit and status in _REOPEN_REFUSED:
        # Same shape, and the same `human_remedy`, as `_resolve_resume`'s
        # refusal of `--reopen`: the revive command waives the very decision
        # being protected, so it is not offered to an agent.
        raise agent_help.report(
            f"E-{task} is '{status}', a deliberate decision not to do the "
            f"work, so --revisit was refused. The task's status is unchanged "
            f"and no window was opened.",
            "whether to revive a task that was deliberately declined or made "
            "obsolete",
            text=(f"E-{task} is '{status}' — a deliberate decision, not "
                  f"dormant work."),
            human_remedy=(f"\nReviving it is an explicit act:\n"
                          f"    endless task update E-{task} --status revisit\n"
                          f"Then go there with --no-revisit."),
        )

    if status not in _REOPEN_TO_REVISIT:
        return

    if not revisit and not no_revisit:
        # The gate exists precisely because the command cannot tell reading
        # settled work from picking it back up, so the condition is named
        # rather than resolved: `--no-revisit` costs nothing and changes
        # nothing, while `--revisit` flips a done task's status.
        raise agent_help.report_if(
            f"E-{task} is '{status}', so `goto --resume` needs to be told "
            f"whether this reopens the work. Nothing was changed and no "
            f"window was opened.",
            "reopening this settled work was not what the user asked for",
            "retry with --no-revisit to read the session without touching its "
            "status, or with --revisit when continuing the work is what was "
            "asked for",
            "flipping a done task to revisit is theirs to decide",
            text=(f"E-{task} is '{status}'. Say what you intend:\n"
                  f"  --revisit      reopen it and continue work\n"
                  f"  --no-revisit   just read the session; leave the status "
                  f"alone"),
        )
    if no_revisit:
        return

    # Flipped BEFORE the window opens. If tmux then fails, the task is left in
    # `revisit` — which is right: --revisit is a declaration that this work is
    # being reopened, and that is true whether or not the window came up.
    _emit_task_status_change(
        int(task), target.get("task_title") or "task", status, "revisit",
        session_id=target.get("endless_id"),
    )


def _resume_new_window_pane(
    ref: str, revisit: bool = False, no_revisit: bool = False,
    new_transcript: bool = False, target_session: str | None = None,
    prompt: str | None = None, background: bool = False,
) -> tuple[str, str]:
    """Open a NEW tmux window running `claude --resume <uuid>` in the target's
    worktree (detached, so the caller's own push+switch does the focusing) and
    return (pane, label). Backs `session goto --resume` for a non-live target
    (E-1797). Raises click.ClickException if the ref isn't resumable,
    SystemExit(1) on tmux failure.

    The running check runs FIRST (E-2519): a target that is already running —
    live in any project, or held by a `claude --resume` process — is refused
    before the `--revisit` flip, the container task `_resolve_resume` may mint,
    and the window. `background` words that refusal for `goto --resume
    --background`, which names `session goto <ref>`; the foreground verb is
    told to drop `--resume`. `--new-transcript` opens a new transcript and is
    not checked. The `--revisit` / `--no-revisit` gate runs next (E-1968), so a
    target that needs an explicit intent is refused before any window is opened.

    The window is named for the task (E-2102). Without `-n` tmux names a window
    after its command, so every resumed window read `claude` and none of them
    said which task it held. The id comes from the resolved target rather than
    from the worktree path: `_resolve_resume` may have MINTED the task for a
    task-less session (E-1918), and `decision_out` is where it reports the one
    it settled on — which is also what the window's `@endless_*` identity is
    written from once it exists (E-2104).
    """
    import shlex
    from endless.task_cmd import tmux_window_name

    target = _resume_target(ref)
    if not new_transcript:
        refusal = _running_refusal(ref, target, drop_resume=not background)
        if refusal is not None:
            _refuse_on_stderr(refusal)
    _apply_revisit_intent(ref, revisit, no_revisit, target=target)
    decision: dict = {}
    uuid, worktree, rlabel, _eid = _resolve_resume(
        ref, decision_out=decision, target=target
    )
    # E-2106: checked in the CURRENT pane, BEFORE the window is created. This
    # is the defect the task was filed for — `tmux new-window` succeeds because
    # the window really was created, so the caller sees `(new window)` and a
    # pane id while the claude inside exits on the missing transcript and takes
    # the window down with it. Nothing reached the user at all.
    if not new_transcript:
        _require_transcript(
            uuid, rlabel, f"endless session goto {ref} --resume"
        )
    claude = _require_claude()
    if new_transcript:
        cmd = shlex.quote(claude)
    else:
        cmd = f"{shlex.quote(claude)} --resume {shlex.quote(uuid)}"
    if prompt:
        # The resumed session's first prompt (E-2272): the fault-triage job's
        # "we think this error is yours", delivered as a turn of its own.
        cmd += " " + shlex.quote(prompt)
    # Land in a named session of the task-session server, never in whichever
    # one tmux considers current (E-2125): the asking pane's own session for a
    # caller in that server, else the server's tasks session (E-2519). The
    # window never opens on the caller's own server. A caller may name a
    # session there instead (`--target-session`, checked by its caller).
    if target_session:
        target = target_session if target_session.endswith(":") else f"={target_session}:"
    else:
        target = _spawner_session_target()
    if target is None:
        # REPORT: only the user starts Endless. This summary and the tmux one
        # further down both say what has ALREADY been applied —
        # `_apply_revisit_intent`'s status flip above, and the container task
        # and worktree `_resolve_resume` may have minted — because an agent
        # that cannot tell whether those landed will run the resume again and
        # mint a second one.
        from endless import tmux_cmd
        _refuse_on_stderr(agent_help.report(
            f"{tmux_cmd.NOT_RUNNING} No window was opened — but any --revisit "
            f"status flip, container task and worktree this resume implied "
            f"have already been applied.",
            tmux_cmd.NOT_RUNNING_DECISION,
            text=(f"{tmux_cmd.NOT_RUNNING} No window was opened."),
        ))
    args = ["new-window", "-d", "-t", target, "-c", worktree]
    task = decision.get("task_id")
    if task is not None:
        args += ["-n", tmux_window_name(int(task))]
        if new_transcript:
            args += ["-e", f"{NEW_TRANSCRIPT_ENV}={int(task)}"]
    args += ["-P", "-F", "#{pane_id}", cmd]
    res = _tmux_run(args)
    if not res or res.returncode != 0 or not res.stdout.strip():
        # tmux's own stderr is captured and discarded by `_tmux_run`, so there
        # is nothing to relay and nothing a retry would change: somebody has to
        # go and look at tmux.
        _refuse_on_stderr(agent_help.report(
            "Could not open a new tmux window to resume, so nothing was "
            "launched — but any --revisit status flip, container task and "
            "worktree this resume implied have already been applied.",
            "why tmux refused to open a window; its own error was not "
            "captured",
            text="Could not open a new tmux window to resume.",
        ))
    pane = res.stdout.strip()
    # The window is brand new, so it carries no `@endless_*` identity at all
    # until we write one (E-2104) — same omission `session resume` had on the
    # current pane, and the same fix. On `--new-transcript` the uuid is left
    # out: the window holds a DIFFERENT session, which publishes its own.
    _bind_pane_window_options(
        pane, task, decision.get("project_id"),
        "" if new_transcript else uuid,
    )
    build_pane_layout(pane, worktree)
    label = "--new-transcript" if new_transcript else "--resume"
    return pane, f"{label} {rlabel} (new window)"


def _fail_not_live(nl: _GotoNotLive) -> None:
    """Print `nl`'s not-live error and exit. When the ref is resumable, point the
    user at `--resume`; otherwise fall back to the `session list` hint (E-1797)."""
    # Both branches are NO-REPORT: goto resolved a target that is not live,
    # focus did not move, and the next invocation is the whole remedy. The
    # non-resumable branch deliberately does NOT name `--resume` — there is
    # nothing to resume — which is why the two have separate remedies rather
    # than one shared one.
    target = _try_resume_target(nl.ref)
    if target is not None:
        # E-2519: a target that is running but has no pane goto can reach — a
        # bare `claude --resume` process, or a pane on some other tmux server
        # — is not sent to `--resume`: that launch would refuse it as running,
        # and the two hints would point at each other.
        uuid = target.get("session_id") or ""
        where = _running_session(uuid)
        if where is not None:
            remedy, tail = _reach_running(nl.ref, uuid, where)
            _refuse_on_stderr(agent_help.no_report(
                f"{nl.base} It is running ({where}), so --resume would start "
                f"a second Claude on its transcript. Focus did not move.",
                remedy,
                text=(f"{nl.base} It is running — {where}.\n"
                      f"  Do not --resume it: that starts a second Claude on "
                      f"its transcript.\n{tail}"),
            ))
        _refuse_on_stderr(agent_help.no_report(
            f"{nl.base} It isn't live — run "
            f"`endless session goto {nl.ref} --resume` "
            f"to resume it in a new window.",
            f"Re-run as `endless session goto {nl.ref} --resume`",
        ))
    _refuse_on_stderr(agent_help.no_report(
        f"{nl.base} Run `endless session list` to see candidates.",
        "Run `endless session list` and retry goto with a live target",
    ))


def session_goto(
    target_ref: str,
    resume: bool = False,
    revisit: bool = False,
    no_revisit: bool = False,
    new_transcript: bool = False,
    background: bool = False,
    target_session: str | None = None,
    prompt_file: str | None = None,
) -> None:
    """Switch tmux focus to a task's or session's pane, pushing the current pane
    onto the back-stack. See the module section header (E-1681).

    Every pane goto can reach is on Endless's task-session server, and goto
    addresses that server by socket from wherever it is typed (E-2519): in a
    pane there, the caller's own client is switched; from the console server,
    a personal tmux or a plain shell, the target's window is selected there and
    the caller is told it is showing in the attached terminal, or how to attach
    one. Until then goto ran bare `tmux` against the caller's own server, so
    from the console every task pane read as unreachable.

    With `resume=True` (`--resume`), a target that resolves but has no live pane
    is relaunched in a new tmux window there and focused instead of erroring —
    the manual find-in-DB/open-window/resume dance, automated (E-1797). When
    the target IS live, `--resume` is a no-op and this behaves like plain
    goto: the claim and spawn refusals name `goto <id> --resume` for a holder
    running or ended alike, and the guide says so. A target with no reachable
    pane that is nonetheless RUNNING — held by a `claude --resume` process, or
    bound on some other tmux server — is refused by `_resume_new_window_pane`'s
    running check (E-2519); until then it was relaunched, a second Claude on
    one transcript.

    `revisit` / `no_revisit` (E-1968) say what a resume of settled work is FOR;
    see `_apply_revisit_intent`. They belong to the resume path, so like
    `--resume` itself they do nothing when the target is already live — a live
    session's task status is that session's business, not a navigator's.

    `new_transcript` (E-2106) belongs to the resume path for the same reason: it
    is the give-up route out of a refused resume, and there is nothing to give
    up on when the target is live and simply being focused.
    """
    if background and not resume:
        raise agent_help.no_report(
            "--background applies only with --resume: it opens a resumed "
            "session's window without focusing it.",
            "Retry adding --resume, or drop --background",
            exit_code=2,
        )
    if new_transcript and not resume:
        raise agent_help.no_report(
            "--new-transcript applies only with --resume (it says what to do "
            "when the target's transcript cannot be opened). A live target is "
            "just focused.",
            "Retry adding --resume, or drop --new-transcript",
        )
    if revisit and not resume:
        raise agent_help.no_report(
            "--revisit applies only with --resume (it says what reopening the "
            "target session is for). A live target is just focused.",
            "Retry adding --resume, or drop --revisit",
        )
    if no_revisit and not resume:
        raise agent_help.no_report(
            "--no-revisit applies only with --resume (it says what reopening "
            "the target session is for). A live target is just focused.",
            "Retry adding --resume, or drop --no-revisit",
        )
    prompt = None
    if prompt_file:
        with open(prompt_file, encoding="utf-8") as f:
            prompt = f.read().strip() or None
    # Every pane goto can reach is on the task-session server (E-2519), so
    # that server is required and `$TMUX` is not: from the console server, a
    # personal tmux or a plain shell the target's window is selected there.
    try:
        _require_tasks_server()
    except click.ClickException as e:
        _refuse_on_stderr(e)
    if background:
        _resume_in_background(target_ref, revisit, no_revisit, target_session,
                              prompt)
        return
    live = _live_sessions(all_projects=True)
    try:
        target_pane, label = _resolve_goto_target(target_ref, live)
    except _GotoNotLive as nl:
        if not resume:
            _fail_not_live(nl)
        target_pane, label = _resume_new_window_pane(
            nl.ref, revisit=revisit, no_revisit=no_revisit,
            new_transcript=new_transcript, prompt=prompt,
        )
    _goto_pane(target_pane, label, live)


def _goto_pane(target_pane: str, label: str, live: list[dict]) -> None:
    """Focus `target_pane` on the task-session server and say so: the end of
    `session goto`, shared with `session resume --new-window` (E-2519).

    The back-stack is pushed only for a caller in that server (E-2519): its
    stack is keyed by the caller's client there, and a caller anywhere else has
    no pane on that server to come back to.
    """
    here = _in_tasks_server()
    key = _backstack_key() if here else ""
    token = _current_pane_token(live) if here else None
    if token:
        _backstack_push(key, token)
    if not _focus_pane(target_pane):
        if token:  # target closed between resolution and switch — undo the push
            _backstack_pop(key)
        # The back-stack push is undone just above, so this really does leave
        # nothing behind — which is what makes a plain re-run the remedy: goto
        # re-resolves live panes from scratch.
        _refuse_on_stderr(agent_help.no_report(
            f"Could not switch to pane {target_pane} (it may have closed).",
            "Re-run goto, which re-resolves live panes, or check `endless "
            "session list` for a target that is still there",
        ))
    agent_help.info(f"• goto {label}", err=True)
    if not here:
        _say_where_shown(target_pane)


def _resume_in_background(
    target_ref: str, revisit: bool, no_revisit: bool,
    target_session: str | None, prompt: str | None,
) -> None:
    """`goto --resume --background` (E-2272): resume a NON-live target in a new
    window without moving anyone's focus.

    The fault-triage job's resume of an ended session that raised an error. It
    runs from a background job, so there is no $TMUX and no asking pane, and
    nothing is pushed or switched. The window opens in the task-session
    server's tasks session (E-2519), or in `target_session` when the caller
    names one there — a session on any other server is not a place a window
    can open. A target that IS live is refused — a second Claude process on a
    live session's transcript is the route E-2269 rejected — so the caller
    falls back. One live in another project, or resumed by a process
    somewhere, is refused the same way by `_resume_new_window_pane`'s running
    check (E-2519).
    """
    from endless import tmux_cmd
    tasks = _require_tasks_server()
    if target_session and not tmux_cmd.session_exists(tasks[0], target_session):
        raise agent_help.no_report(
            f"No session on Endless's task-session server is named "
            f"{target_session!r}, so no window was opened.",
            f"Pass --target-session the exact name of a session there "
            f"(`tmux -S {tasks[0]} ls` lists them), or omit it to open the "
            f"window in {tasks[1]!r}, and retry",
        )
    live = _live_sessions(all_projects=True)
    try:
        pane, _label = _resolve_goto_target(target_ref, live)
    except _GotoNotLive as nl:
        pane, label = _resume_new_window_pane(
            nl.ref, revisit=revisit, no_revisit=no_revisit,
            target_session=target_session, prompt=prompt, background=True,
        )
        agent_help.info(
            f"• resumed {label} in {target_session or _tasks_server()[1]} on "
            f"Endless's task-session server", err=True)
        return
    _refuse_on_stderr(agent_help.no_report(
        f"{target_ref} is live (pane {pane}); --background resumes only a "
        f"session that has ended.",
        "Message the live session instead of resuming it",
    ))


def session_back() -> None:
    """Return to the previous session via the back-stack, browser-style. Skips
    panes/sessions that have since closed; falls back to the spawning session
    when the stack is empty. See the module section header (E-1681).
    """
    # Same requirement as `session goto`'s (E-2519): the panes are on the
    # task-session server, which is addressed by socket from wherever this is
    # typed; `$TMUX` is not needed.
    try:
        _require_tasks_server()
    except click.ClickException as e:
        _refuse_on_stderr(e)
    live = _live_sessions(all_projects=True)
    key = _backstack_key()
    here = _in_tasks_server()

    while True:
        token = _backstack_pop(key)
        if token is None:
            break
        pane = _resolve_session_token_to_pane(live, token)
        if pane and _focus_pane(pane):
            agent_help.info(f"• back → {_token_label(token, pane)}", err=True)
            if not here:
                _say_where_shown(pane)
            return
        # Stale or unswitchable token: it's already popped, so drop and retry.

    spawner = _spawner_pane(live)
    if spawner:
        pane, label = spawner
        if _focus_pane(pane):
            agent_help.info(f"• back → {label}", err=True)
            if not here:
                _say_where_shown(pane)
            return

    # Exits 1 so a keybinding can tell "went back" from "had nowhere to go",
    # but nothing is wrong: an empty back-stack is a state, not a failure.
    _refuse_on_stderr(agent_help.no_report(
        "no previous session",
        "There is nothing to go back to; continue from here",
    ))


# E-2394: `session end` refuses a session whose hooks fired this recently. A
# running Claude touches `last_activity` on every hook event, so recent
# activity is evidence the session is alive even when its tmux server cannot be
# reached to show it.
END_RECENT_ACTIVITY_SECONDS = 10 * 60


def _activity_age_seconds(last_activity: str) -> float | None:
    """Seconds since `last_activity` (a UTC sessions timestamp), or None when it
    is empty or unparseable — an unknown age is not evidence of activity."""
    from datetime import datetime, timezone

    if not last_activity:
        return None
    try:
        then = datetime.fromisoformat(last_activity.replace("Z", "+00:00"))
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds()


def _describe_age(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} h ago"
    return f"{hours // 24} days ago"


def end_session(ref: str, *, force: bool = False, yes: bool = False) -> None:
    """End a session that is not live — a ghost whose pane is gone (E-2394).

    `ref` resolves as `session resume` resolves it. Refuses a session that
    reads live, and one with activity in the last ten minutes unless `force`.
    Shows what is about to be ended and asks y/N unless `yes`; with no terminal
    to ask on, `yes` is required. The end is the same write the SessionEnd hook
    makes, so `session resume` brings the session back exactly as it brings
    back any other ended one.
    """
    import subprocess

    from endless import config
    from endless.event_bridge import _resolve_endless_go
    from endless.task_cmd import _attach_liveness

    target = _resume_target(ref)
    eid = target["endless_id"]
    task_id = target.get("task_id")
    task_label = f"E-{task_id}" if task_id else "no task"

    if target.get("state") == "ended":
        agent_help.info(f"ES-{eid} ({task_label}) is already ended. Nothing was changed.")
        return

    touch = _attach_liveness([{"session_id": eid}])[0]
    liveness = touch["liveness"]
    if liveness == "live":
        pane = touch.get("pane") or "?"
        raise agent_help.report(
            f"ES-{eid} ({task_label}) is live in tmux pane {pane}, so it was not "
            f"ended. Nothing was changed.",
            "whether to stop the session running in that pane",
            text=(f"ES-{eid} ({task_label}) is live in tmux pane {pane}.\n"
                  f"`session end` is for a session whose pane is gone. To end "
                  f"this one, exit Claude in that pane."),
        )

    age = _activity_age_seconds(target.get("last_activity") or "")
    if age is not None and age < END_RECENT_ACTIVITY_SECONDS and not force:
        raise agent_help.report(
            f"ES-{eid} ({task_label}) had activity {_describe_age(age)}, so it "
            f"may still be running. Nothing was changed.",
            "whether that session is really gone and should be ended anyway",
            text=(f"ES-{eid} ({task_label}) had activity {_describe_age(age)}, "
                  f"so it may still be running somewhere Endless cannot see.\n"
                  f"If you are sure it is gone, end it anyway with:\n"
                  f"    endless session end ES-{eid} --force"),
        )

    title = target.get("task_title") or ""
    summary = (
        f"Session ES-{eid}\n"
        f"  task:          {task_label}{f' — {title}' if title else ''}\n"
        f"  last activity: {target.get('last_activity') or 'none'} "
        f"({_describe_age(age)})\n"
        f"  tmux:          {liveness}"
    )
    if not yes:
        if not sys.stdin.isatty():
            raise agent_help.report(
                f"ES-{eid} ({task_label}) was not ended: there is no terminal to "
                f"confirm on and --yes was not given. Nothing was changed.",
                f"whether to end session ES-{eid}",
                text=(f"{summary}\n"
                      f"No terminal to confirm on. To end it, re-run with --yes:\n"
                      f"    endless session end ES-{eid} --yes"),
            )
        agent_help.info(summary)
        if not click.confirm(f"End ES-{eid}?", default=False):
            agent_help.info("Not ended. Nothing was changed.")
            return

    config.require_db_context()
    result = subprocess.run(
        [_resolve_endless_go(), *config.go_db_context_args(),
         "session-query", "end-session", "--id", str(eid)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        # Go classified this where it was raised; relay it.
        raise agent_help.relay(
            result.stderr.strip() or "endless-go session-query end-session failed",
            exit_code=result.returncode,
        )

    lines = [f"Ended ES-{eid} ({task_label}). Its transcript is kept.",
             f"To get it back, run `endless session resume ES-{eid}`."]
    if task_id:
        # E-2418: ending a session does not free its task. The task is
        # continued only from it, and now that it is ended `goto --resume`
        # reopens it in a window of its own.
        lines.append(f"E-{task_id} is continued only from it: `endless session "
                     f"goto E-{task_id} --resume`.")
    agent_help.info(" ".join(lines))
