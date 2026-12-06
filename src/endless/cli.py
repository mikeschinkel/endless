"""Endless CLI — Click entry point."""

import copy
import functools
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

import click

from endless import __version__
from endless import agent_help
from endless import guide_map
from endless import help_settings
from endless import project_status_cmd
from endless import ratings
from endless import rowcap
from endless.agent_help import AgentHelpMixin
from endless import statuses
from endless import task_types
from endless import deliveries
from endless import session_states
from endless.statuses import TASK_STATUSES, TASK_STATUS_HELP

# Default preview length for `task show --brief`, in CHARACTERS (E-2126). The
# unit is characters, not bytes, matching the `<field>_chars` keys a consumer
# reads alongside a preview — this tree's content is full of multi-byte
# punctuation, so a byte budget would be wrong for most tasks in it. It lives
# here, at the flag, because the truncation itself (task_cmd.brief_text) takes
# the limit as an argument and has no default of its own.
BRIEF_CHARS = 256

# Subcommands exempt from the unsupported-harness refusal (E-1962/E-1997).
#
# The banner is advice addressed to an agent that deliberately typed an
# `endless` command. Anything Endless itself wires into a shell's startup is not
# that: it runs on every shell the harness spawns, including the one behind
# every Bash tool call, and the banner goes to stderr — which `$( )` does not
# capture — so it lands in the output of whatever command that shell was
# actually spawned to run. There "This command did not run" is a false
# statement about someone else's command, and "do not retry it, do not work
# around it" tells the agent to abandon real work.
#
# Keep this set to commands that (a) Endless installs into automatic execution
# and (b) have no side effect for the refusal to withhold. New subcommands
# inherit the refusal automatically; opt in here only with a one-line
# justification in the diff.
HARNESS_EXEMPT_SUBCOMMANDS = frozenset({
    # `endless setup shell-helpers` appends 'eval "$(endless shell-init)"' to
    # the user's rc, so this runs on every shell launch. Static stdout, no I/O
    # — nothing to refuse.
    "shell-init",
    # Endless's Git hooks run `endless git-hook` on every commit, from any tool.
    # A banner there lands in someone's commit output; the trailer it adds
    # needs no harness, so there is nothing to withhold.
    "git-hook",
})


class TaskIDType(click.ParamType):
    """Click parameter type that accepts task IDs with optional E- prefix.

    Also routes ED-NN inputs (decision IDs) to a redirect error so users
    pointing a task verb at a decision get a clear, actionable message
    instead of an opaque "not found".
    """
    name = "task_id"

    def convert(self, value, param, ctx):
        if isinstance(value, int):
            return value
        s = str(value).strip()
        if s.upper().startswith("ED-"):
            self.fail(
                f"{value!r} is a decision ID (ED-NN); this command operates on tasks. "
                f"Use the corresponding 'decision' verb instead "
                f"(e.g. 'endless decision accept {value}').",
                param, ctx,
            )
        if s.upper().startswith("E-"):
            s = s[2:]
        try:
            return int(s)
        except ValueError:
            self.fail(f"{value!r} is not a valid task ID (expected integer or E-NNN)", param, ctx)


TASK_ID = TaskIDType()


class BriefLenType(click.ParamType):
    """The `--brief[=N]` preview length (E-2126).

    `--brief` carries an OPTIONAL value, which means click's parser hands it
    whatever token follows it. `task show --brief E-101` therefore offers the
    task id as the length, and a bare integer-range failure would leave the
    reader staring at their own task id being called a bad number. Recognizing
    that shape and naming the two fixes is the whole reason this type exists.
    """
    name = "chars"

    def convert(self, value, param, ctx):
        if isinstance(value, int):
            return value
        s = str(value).strip()
        try:
            n = int(s)
        except ValueError:
            hint = ""
            if re.fullmatch(r"(?i)e-?\d+", s):
                hint = (
                    f" — that looks like a task id. --brief takes its length "
                    f"attached, so write '--brief={BRIEF_CHARS} {value}', or "
                    f"put --brief after the id: '{value} --brief'."
                )
            self.fail(f"{value!r} is not a character count{hint}", param, ctx)
        if n < 1:
            self.fail(f"{n} is not a character count (expected 1 or more)", param, ctx)
        return n


BRIEF_LEN = BriefLenType()


def retired_option(old, new, is_flag=False):
    """Keep a renamed option RECOGNISED, and refuse it by name (E-1000).

    The middle road between the two obvious ways to rename a flag, both of which
    were rejected:

    - A working alias lets the obsolete name survive for years. Two spellings of
      one field is the problem the rename exists to end, so re-introducing it at
      the CLI would leave the rename half done forever.
    - A bare removal gets Click's "No such option: --text", which tells a session
      nothing about where the field went — and agent muscle memory will keep
      reaching for the old name long after the rename.

    So the option is still declared (hidden from --help, since nothing should
    learn it) and fails loudly with the new spelling in the message. `is_flag`
    must match the retired option's original arity, or the parser will mis-read
    the value that followed it.
    """
    def _callback(ctx, param, value):
        if value is None or value is False:
            return None
        raise agent_help.no_report(
            f"{old} was renamed to {new}. Nothing ran.",
            f"Re-run with {new}",
            exit_code=2,
            text=(
                f"{old} was renamed to {new}.\n"
                f"  The old name is still recognised, so this is a pointer rather "
                f"than \"no such option\" — but it no longer works. Re-run with {new}."
            ),
        )

    return click.option(
        old, f"_retired{old.replace('-', '_')}",
        is_flag=is_flag, default=False if is_flag else None,
        expose_value=False, hidden=True, callback=_callback,
        help=f"Retired: use {new}.",
    )


def retired_content_options(old, new):
    """The `--<old>` / `--<old>-file` pair of a renamed content field, retired
    together. Both arities are declared so `--text-file plan.md` is refused by
    name rather than parsed as `--text` with a stray argument."""
    def _decorate(fn):
        return retired_option(f"--{old}-file", f"--{new}-file")(
            retired_option(f"--{old}", f"--{new}")(fn)
        )
    return _decorate


# ─── the output-format flag surface (E-1504) ─────────────────────────────────
# Three spellings of ONE setting: which rendering the command emits. `--agent`
# and `--json` are the short forms; `--format <fmt>` is the long form that works
# the same way everywhere, so an agent has one spelling to learn rather than a
# per-command subset to discover.
#
# A command declares the single fact `output_options` needs — whether it HAS an
# agent rendering — and the decorator derives the flags, the help, the refusals
# and the resolution from that. Thirty commands carry this surface; without one
# source they drift, which is how `--llm` came to sit on 15 of them and `--json`
# on 28 with no command able to say which renderings it actually had.

TEXT_FORMAT = "text"
JSON_FORMAT = "json"
AGENT_FORMAT = "agent"


class FormatArg(click.ParamType):
    """`--format <fmt>`, whose ACCEPTED set is wider than its ADVERTISED set.

    A command with no agent rendering advertises `[text|json]` — nothing should
    learn a value that command cannot honour — but still recognises `agent`, so
    it can refuse it by name.

    `click.Choice` cannot express that: it advertises exactly what it accepts, so
    `--format agent` on such a command would earn the generic "'agent' is not one
    of 'text', 'json'". That tells a reader the spelling was wrong. The true
    answer is that the spelling was right and this command has no agent view yet
    — a different fact, with a different remedy, which is why the message is
    written rather than generated.

    Remedy order is ED-1584: the remedy that works leads, rationale comes last
    where it cannot be mistaken for an instruction.
    """

    name = "fmt"

    def __init__(self, *, agent: bool):
        self.agent = agent

    def _accepted(self) -> tuple[str, ...]:
        if self.agent:
            return (TEXT_FORMAT, JSON_FORMAT, AGENT_FORMAT)
        return (TEXT_FORMAT, JSON_FORMAT)

    # Click 8.2 grew the `ctx` parameter; pyproject pins only click>=8.0, where
    # this is called as get_metavar(param). Defaulted, so both arities work.
    def get_metavar(self, param=None, ctx=None):
        return "[" + "|".join(self._accepted()) + "]"

    def convert(self, value, param, ctx):
        v = str(value).strip().lower()
        if v in self._accepted():
            return v
        if v == AGENT_FORMAT:
            where = ctx.command_path if ctx is not None else "this command"
            self.fail(
                f"{where} has no agent rendering yet.\n"
                f"  Use --format json — the machine-readable rendering it does "
                f"have, and the one an agent should read here.\n"
                f"  Agent renderings are arriving command by command; --help "
                f"names the ones this command accepts.",
                param, ctx,
            )
        accepted = self._accepted()
        self.fail(
            f"{value!r} is not an output format. "
            f"Use {', '.join(accepted[:-1])} or {accepted[-1]}.",
            param, ctx,
        )


def _resolve_output_format(fmt, agent, as_json):
    """Collapse the three spellings into the (agent, as_json) pair the renderers
    already take, refusing a caller that names two DIFFERENT renderings.

    Deliberately a refusal rather than a precedence rule. Before E-1504
    `--llm --json` silently yielded JSON, because every renderer tested `as_json`
    first — an accident of write order that no help text stated and no caller
    could have predicted. Picking a winner for a contradiction is the silent
    incorrectness E-2143 exists to end; a wrong guess has to cost tokens.

    Naming the SAME rendering twice (`--json --format json`) is not a
    contradiction and is allowed.
    """
    spellings: dict[str, str] = {}
    if fmt is not None:
        spellings.setdefault(fmt, f"--format {fmt}")
    if as_json:
        spellings.setdefault(JSON_FORMAT, "--json")
    if agent:
        spellings.setdefault(AGENT_FORMAT, "--agent")

    if len(spellings) > 1:
        names = sorted(spellings)
        raise agent_help.no_report(
            f"{' and '.join(spellings[n] for n in names)} name two different "
            f"output renderings. Nothing ran.",
            f"Re-run with just one — {' or '.join(f'--format {n}' for n in names)}",
            exit_code=2,
            text=(
                f"{' and '.join(spellings[n] for n in names)} name two different "
                f"output renderings.\n"
                f"  Re-run with just one — "
                f"{' or '.join(f'--format {n}' for n in names)}."
            ),
        )

    mode = next(iter(spellings), TEXT_FORMAT)
    return mode == AGENT_FORMAT, mode == JSON_FORMAT


def output_options(*, agent: bool = True, json_help: str = "JSON output"):
    """Declare a command's output-rendering flags from one fact: whether it has
    an agent rendering.

    Adds `--json` and `--format <fmt>` always, and `--agent` (plus the retired
    `--llm` that points at it) when `agent=True`. The command body still receives
    the `agent` / `as_json` booleans its renderer takes: `--format` is an alias
    resolved before the body runs, never a third parameter to branch on, so it
    costs the renderers nothing.

    `json_help` is a parameter only because a handful of commands describe their
    JSON more precisely than "JSON output"; the rest take the default.
    """

    def decorate(f):
        @functools.wraps(f)
        def wrapper(*args, **kwargs):
            is_agent, is_json = _resolve_output_format(
                kwargs.pop("output_format", None),
                kwargs.get("agent", False),
                kwargs.get("as_json", False),
            )
            if agent:
                kwargs["agent"] = is_agent
            kwargs["as_json"] = is_json
            return f(*args, **kwargs)

        # Applied innermost-first, so the params land in source order
        # --agent, --llm, --json, --format.
        fmt_help = (
            "Output rendering: text (default), json, or agent — the long form of "
            "--json / --agent."
            if agent else
            "Output rendering: text (default) or json — the long form of --json."
        )
        wrapper = click.option("--format", "output_format",
                               type=FormatArg(agent=agent), default=None,
                               help=fmt_help)(wrapper)
        wrapper = click.option("--json", "as_json", is_flag=True,
                               help=json_help)(wrapper)
        if agent:
            wrapper = retired_option("--llm", "--agent", is_flag=True)(wrapper)
            wrapper = click.option("--agent", is_flag=True,
                                   help="Token-efficient output for agents")(wrapper)
        return wrapper

    return decorate


class DecisionIDType(click.ParamType):
    """Click parameter type that accepts decision IDs with optional ED- prefix.

    E-NN inputs (task IDs) are redirected with a clear error pointing at the
    task verbs, so a user / agent that confuses the namespaces gets actionable
    output rather than a silent "not found".
    """
    name = "decision_id"

    def convert(self, value, param, ctx):
        if isinstance(value, int):
            return value
        s = str(value).strip()
        if s.upper().startswith("ED-"):
            s = s[3:]
        elif s.upper().startswith("E-"):
            self.fail(
                f"{value!r} is a task ID (E-NN); this command operates on decisions. "
                f"Use the corresponding 'task' verb instead.",
                param, ctx,
            )
        try:
            return int(s)
        except ValueError:
            self.fail(
                f"{value!r} is not a valid decision ID (expected integer or ED-NNN)",
                param, ctx,
            )


DECISION_ID = DecisionIDType()


class TaskOrDecisionIDType(click.ParamType):
    """Click type that accepts either E-NN or ED-NN and returns (kind, id).

    Used by kind-agnostic dispatchers (`task link --to <id>`, `decision link
    --to <id>`) so the verb can route on the parsed kind without re-parsing.
    """
    name = "task_or_decision_id"

    def convert(self, value, param, ctx):
        if isinstance(value, tuple):
            return value
        s = str(value).strip()
        upper = s.upper()
        if upper.startswith("ED-"):
            try:
                return ("decision", int(s[3:]))
            except ValueError:
                self.fail(f"{value!r} is not a valid decision ID", param, ctx)
        if upper.startswith("E-"):
            try:
                return ("task", int(s[2:]))
            except ValueError:
                self.fail(f"{value!r} is not a valid task ID", param, ctx)
        try:
            return ("task", int(s))
        except ValueError:
            self.fail(
                f"{value!r} is not a valid ID (expected E-NN, ED-NN, or integer)",
                param, ctx,
            )


TASK_OR_DECISION_ID = TaskOrDecisionIDType()

# TASK_STATUSES / TASK_STATUS_HELP are imported at the top of this module from
# endless.statuses, which owns the vocabulary so update_plan's validator and
# session_status_cmd read the same list (E-1956).


# E-2787: every delivery slug, from endless-go (Python holds no copy).
DELIVERY_SLUGS = deliveries.DELIVERY_SLUGS


class MultiChoice(click.ParamType):
    """Click parameter type that accepts comma-separated values from a fixed set."""
    name = "multi_choice"

    def __init__(self, choices: Sequence[str]):
        self.choices = choices

    def convert(self, value, param, ctx):
        if value is None:
            return None
        parts = [v.strip() for v in str(value).split(",")]
        invalid = [p for p in parts if p not in self.choices]
        if invalid:
            self.fail(
                f"Invalid value(s): {', '.join(repr(v) for v in invalid)}. "
                f"Choose from: {', '.join(self.choices)}",
                param, ctx,
            )
        return parts


def _scan_db_choice(argv: list[str]) -> str | None:
    """Return the LAST `--db <val>` / `--db=<val>` value in argv, or None.

    Matches DBAwareGroup.main()'s consumption rule (last value wins) so the
    pre-Click re-exec gate (E-1513) sees the same effective --db as the
    cleaned-argv apply_db_choice call further down. Argv-agnostic helper so
    it's testable without a click.testing.CliRunner.
    """
    last: str | None = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--db":
            if i + 1 < len(argv):
                last = argv[i + 1]
            i += 2
            continue
        if a.startswith("--db="):
            last = a[len("--db="):]
            i += 1
            continue
        i += 1
    return last


def _scan_agent_format(argv: list[str]) -> bool:
    """Did this invocation ask for the AGENT rendering? (E-2159)

    Three spellings, because E-1504 made them three spellings of one setting:
    `--agent`, the retired `--llm` that still points at it, and `--format agent`
    in either of its forms. A command that has no agent rendering refuses
    `--format agent` by name in FormatArg.convert — and that refusal is itself
    addressed to an agent, so recognising the flag here is right even when the
    command will go on to reject it.

    Argv-agnostic, like `_scan_db_choice`: it reads the list it is handed, so
    CliRunner's arguments and a real shell's `sys.argv` get the same answer.
    """
    for i, arg in enumerate(argv):
        if arg in ("--agent", "--llm"):
            return True
        if arg == f"--format={AGENT_FORMAT}":
            return True
        if arg == "--format" and i + 1 < len(argv) and argv[i + 1] == AGENT_FORMAT:
            return True
    return False


def _export_audience() -> None:
    """Tell endless-go which audience this invocation is for (E-2159).

    Python decides the audience once, from the harness environment plus the
    flags above, and exports the answer so a refusal raised inside endless-go
    and relayed back renders for the same reader who asked the question.

    Without it the two halves disagree in both directions: `endless worktree
    drop --agent` run by a person would relay a human-rendered probe refusal
    into an agent-rendered command, and `--agent-view` — whose entire purpose is
    showing a human what an agent sees — would stop working at the language
    boundary.

    Only ever SET, never cleared: an ambient ENDLESS_AUDIENCE=agent is a
    deliberate act by whoever exported it, and a human-facing invocation
    silently unsetting it would break the escape hatch it exists to be.
    """
    if agent_help.agent_facing():
        os.environ[agent_help.AUDIENCE_VAR] = agent_help.AUDIENCE_AGENT


class DBAwareGroup(click.Group):
    """Click group that accepts the global --db flag in ANY argument position.

    Click only parses group options *before* the subcommand, which forces an
    awkward `endless --db main task show` and rejects the natural
    `endless task show --db main`. This override pre-extracts `--db <val>` /
    `--db=<val>` from anywhere in argv before normal parsing (mirroring the Go
    side's monitor.ConsumeDBContextFlag), applies it via config.apply_db_choice
    (the single resolver), and hands the cleaned args to Click. Because
    click.testing.CliRunner.invoke also calls Command.main(), the test suite
    gets the same position-agnostic behavior, and there is one extraction site
    (no separate entry-point wrapper, no pyproject change). E-1476.
    """

    def main(self, args=None, **extra):
        from endless import config

        argv = list(args) if args is not None else sys.argv[1:]

        # E-1668: an invocation starts here. Clear the last one's provenance
        # state and decide whether stdout will carry a machine payload, using
        # the argv this method already holds — CliRunner passes its arguments
        # here and leaves sys.argv as the test runner's, so a scan of sys.argv
        # would be right in production and silently wrong under test.
        from endless import provenance

        provenance.begin(argv)
        # Per-invocation too, and reset for the same reason NO_SESSION is set
        # here: a process runs one command, but a test session runs thousands,
        # and a latched pin would silence every announcement after the first
        # always-main operation.
        config.PINNED_DB_CONTEXT = False

        # E-1513: under `--db sandbox` inside a self-dev worktree, re-exec into
        # the worktree's Python source via `uv run --directory <worktree>
        # endless ...`. The global `endless` script is the editable install of
        # main's source (one uv tool install), so without this gate the
        # worktree's Python changes never get exercised against its sandbox
        # DB — the symmetric gap to E-1510 (Go binary self-detect).
        # worktree_python_reexec_target's source_file check is the re-entrancy
        # guard: once we've re-exec'd, this module loads from inside the
        # worktree and the helper returns None.
        if _scan_db_choice(argv) == "sandbox":
            target = config.worktree_python_reexec_target()
            if target is not None:
                os.execvp(
                    "uv",
                    ["uv", "run", "--directory", str(target), "endless", *argv],
                )

        cleaned: list[str] = []
        db_value: str | None = None
        agent_view = False
        no_session = False
        i = 0
        while i < len(argv):
            arg = argv[i]
            if arg == "--db":
                if i + 1 >= len(argv):
                    agent_help.abort(agent_help.no_report(
                        "--db requires a value: main or sandbox",
                        "Re-run with --db main or --db sandbox",
                        command="endless", exit_code=2))
                db_value = argv[i + 1]
                i += 2
                continue
            if arg.startswith("--db="):
                db_value = arg[len("--db="):]
                i += 1
                continue
            # --agent-view forces the agent --help rendering in any position so a
            # human can see/debug what an agent sees. Consumed here (like --db)
            # so per-command --help doesn't reject it as an unknown option.
            if arg == "--agent-view":
                agent_view = True
                i += 1
                continue
            # --no-session (E-1444): downgrade actor.kind to system at the write
            # layer for callers with no Claude session to attribute to (plain
            # shell, cron, scripts). Consumed here so it's accepted in any
            # position and applies uniformly to every subcommand's emit_event.
            if arg == "--no-session":
                no_session = True
                i += 1
                continue
            cleaned.append(arg)
            i += 1
        if agent_view:
            agent_help.set_agent_view(True)
        # E-2159: `--agent`, `--llm` and `--format agent` are three spellings of
        # one rendering (E-1504), and asking for it makes this invocation
        # agent-facing for its REFUSALS too. Observed rather than consumed —
        # unlike --db and --agent-view, these are real per-command options that
        # Click must still parse and the command body still receives.
        agent_help.set_agent_format(_scan_agent_format(cleaned))
        _export_audience()
        if no_session:
            config.NO_SESSION = True
        if db_value is not None:
            # apply_db_choice validates the value and resolves+pins the context;
            # it raises ValueError for an unknown value or for --db sandbox
            # outside a worktree. Format like a Click usage error (exit 2).
            try:
                config.apply_db_choice(db_value)
            except ValueError as e:
                # apply_db_choice refuses an unknown value, and refuses
                # --db sandbox outside a self-dev worktree. Both are the flag
                # being wrong, which the caller fixes and re-runs.
                agent_help.abort(agent_help.no_report(
                    f"{e}",
                    "Drop --db in a single-database project, use --db main "
                    "outside a worktree, or pass main|sandbox",
                    command="endless", exit_code=2))
        # Click's standalone mode prints and exits by itself, so it is switched
        # off and agent_help runs the loop instead — which is where the two
        # failures nobody raises at a site (Click's own usage errors, and an
        # uncaught exception) get their class. A caller that already asked for
        # standalone_mode=False gets what it asked for; the test suite uses it
        # to inspect exceptions directly.
        if extra.get("standalone_mode") is False:
            return super().main(args=cleaned, **extra)
        extra = dict(extra, standalone_mode=False)
        # The parent's main is bound HERE, not inside the lambda. A lambda has
        # no `__class__` cell, so zero-arg super() is unavailable in it, and the
        # explicit `super(DBAwareGroup, self)` form looks the class up by global
        # name at call time — which breaks the moment a test reloads this module,
        # because `main` is then an instance of the OLD class while the global
        # names the new one. Binding first sidesteps both.
        parent_main = super().main
        return agent_help.run_standalone(
            lambda: parent_main(args=cleaned, **extra))


class SettingAwareMixin:
    """Append the live value of a setting that governs this command (E-2030).

    Opt-in per command via `<cmd>.governing_setting = help_settings.MINIMIZER`.
    Deliberately NOT the agent block's channel: that one renders only for an
    agent, and a human reading `endless minimizer --help` on a project where the
    loop is switched off needs to know that at least as much.

    Runs after `super().format_help`, so the setting is the last thing on the
    page rather than something to scroll past to reach the options.

    Never raises into help rendering — an unreadable config degrades to no
    section, exactly as a garbled map file degrades to no agent block.
    """

    def format_help(self, ctx, formatter):  # type: ignore[override]
        super().format_help(ctx, formatter)
        setting = getattr(self, "governing_setting", None)
        if not setting:
            return
        try:
            from endless import help_settings
            block = help_settings.render(setting)
        except Exception:
            block = None
        if block:
            formatter.write("\n" + block + "\n")


class AgentAwareCommand(AgentHelpMixin, SettingAwareMixin, click.Command):
    """Leaf command whose --help is augmented for agents (E-1502).

    Also the one place that honours `stdout_is_captured` (E-1668). Some commands
    exist to print a value or shell code for another program to take in:
    `eval "$(endless shell-init)"`, `esu` evaling `session use`,
    `cd "$(endless worktree for-task <id>)"`. The trace that names which database
    answered belongs on output a person or an agent READS; appended to one of
    these it becomes part of the value, and the damage is not cosmetic. esu ran
    `# db: main` as a command under zsh's default options, and shell-init's
    `[ -d "$wt" ]` quietly failed on a two-line path and routed to the global
    endless instead of the worktree's.

    Opt-in per command, `<cmd>.stdout_is_captured = True`, set beside the
    command itself the way `governing_setting` is. It is declared rather than
    detected because nothing at runtime can tell output captured to be READ from
    output captured to be RUN — an agent's shell is not a terminal either, and it
    is meant to see the line. tests/test_captured_output.py finds every command
    the docs and shell-init capture, and fails if one is not marked.
    """

    def invoke(self, ctx):
        if getattr(self, "stdout_is_captured", False):
            from endless import provenance

            provenance.mark_machine()
        return super().invoke(ctx)


class AgentAwareGroup(AgentHelpMixin, SettingAwareMixin, DBAwareGroup):
    """Group whose --help is augmented for agents, and whose children inherit
    the augmenting classes so one root `cls=` propagates across the whole tree."""


# Make the decorators on any AgentAwareGroup (including the root) mint augmented
# children, so every command and subgroup gets the agent --help treatment.
AgentAwareGroup.command_class = AgentAwareCommand
AgentAwareGroup.group_class = AgentAwareGroup


@click.group(
    cls=AgentAwareGroup,
    epilog="Inside a self-dev worktree, pass --db (accepted in any position): "
    "--db main (the project's main database) or --db sandbox (this worktree's "
    "sandbox database). "
    "Resolve paths with `endless db path --db=main|sandbox`.",
)
@click.version_option(__version__, prog_name="endless")
@click.pass_context
def main(ctx):
    """Project awareness system for solo developers."""
    try:
        os.getcwd()
    except FileNotFoundError:
        raise agent_help.no_report(
            "endless: the current working directory no longer exists. "
            "Nothing ran.",
            "cd to an existing directory — the project root will do — and retry",
            text=("endless: current working directory no longer exists "
                  "(was it deleted from another shell?). cd to an existing "
                  "directory and retry."),
        )
    # E-1429/E-1476: --db is consumed and applied by DBAwareGroup.main() before
    # Click parses (so it works in any position). Enforcement of "required
    # inside a worktree" happens at the DB-access choke points (db.get_db /
    # go_db_context_args), so commands that never touch the DB stay flag-free.

    # E-1962: last, so a broken cwd still reports its own (more specific)
    # diagnosis first.
    _refuse_unsupported_agent(ctx)
    _refuse_off_default_root(ctx)


def _refuse_off_default_root(ctx):
    """Refuse every command while the project root is off its default branch.

    E-2684: a project root stays on its default branch, since every branch of
    work has its own worktree. Refusing here, before any command starts, means
    nothing is half-done against another branch's files. `git-hook` and
    `shell-init` run inside git and the shell, where a refusal would break a
    commit or a shell launch; `--help` changes nothing.
    """
    if ctx.invoked_subcommand in HARNESS_EXEMPT_SUBCOMMANDS:
        return
    if any(a in ("--help", "-h") for a in sys.argv[1:]):
        return

    from endless import root_branch

    off = root_branch.off_default(Path.cwd())
    if off is None:
        return
    root = str(off.root).replace(str(Path.home()), "~", 1)
    raise agent_help.report(
        f"{root} is on {off.current_label}, not its default branch "
        f"{off.default}. Nothing ran.",
        f"whether to switch {root} back to {off.default} "
        f"(`git -C {root} switch {off.default}`)",
        text=(f"endless: {root} is on {off.current_label}, not its default "
              f"branch {off.default}. Endless keeps a project root on its "
              f"default branch; switch it back and retry:\n"
              f"  git -C {root} switch {off.default}"),
    )



@main.result_callback()
@click.pass_context
def _announce_provenance(ctx, result, **kwargs):
    """Say which store answered, after every command that reached one (E-1668).

    One place rather than forty: a new command inherits the trace without
    knowing it exists, and cannot forget it. It fires only on a command that
    RETURNED — a refusal raises instead, and E-2097 requires a refusal's first
    and last lines to stay byte-identical.
    """
    from endless import provenance

    provenance.echo_tail()


@main.group("pr")
def pr_group():
    """Pull requests: every pr and upstream task, across projects.

    A task's delivery (`task update --delivery`) says where its work goes:
    land merges it here; pr and upstream submit it with `endless worktree push`
    to someone outside Endless, and the task waits in `awaiting` until they
    merge or close it. These commands track every such task from the plan
    stage on, so a planned pull request cannot get lost.
    """


@pr_group.command("list")
@click.option("--project", default=None, help="One project's tasks (default: every project)")
@click.option("--days", default=30, show_default=True,
              help="How many days a merged or declined task stays listed")
@output_options()
def pr_list(project, days, agent, as_json):
    """List every pr and upstream task, planned or submitted, with who it waits on."""
    from endless.pr_cmd import list_prs
    list_prs(project, days, "json" if as_json else "agent" if agent else "text")


@pr_group.command("status")
@click.option("--project", default=None, help="One project's tasks (default: every project)")
@click.option("--days", default=30, show_default=True,
              help="How many days a merged or declined task stays listed")
def pr_status(project, days):
    """Draw the pull-request view once, laid out for a terminal pane."""
    from endless.pr_cmd import status_prs
    status_prs(project, days, live=False)


@pr_group.command("monitor")
@click.option("--project", default=None, help="One project's tasks (default: every project)")
@click.option("--days", default=30, show_default=True,
              help="How many days a merged or declined task stays listed")
def pr_monitor(project, days):
    """Keep the pull-request view live, e.g. in a tmux window (Ctrl-C stops)."""
    from endless.pr_cmd import status_prs
    status_prs(project, days, live=True)


@pr_group.command("sync")
@click.argument("task_ids", type=TASK_ID, nargs=-1)
@click.option("--project", default=None, help="One project's tasks (default: every project)")
@click.option("--all", "all_", is_flag=True,
              help="Every awaiting task (the default when no task is named)")
def pr_sync(task_ids, project, all_):
    """Read each awaiting task's pull request once and record what happened.

    A merge settles the task as `merged`; a close without merge declines it,
    keeping the closer's words as its `denial`; a review asking for changes
    sends it back to `underway`; otherwise who it waits on is refreshed.
    Runs only when asked: nothing polls.
    """
    if all_ and task_ids:
        raise agent_help.no_report("--all and task ids contradict each other.",
                                   "Pass one or the other and retry")
    from endless.pr_cmd import sync
    sync(tuple(task_ids), project)


@main.group("project")
def project_cmd():
    """Manage registered projects."""
    pass


@project_cmd.command("init")
@click.argument("path", default=".", type=click.Path(exists=True))
@click.option("--infer", is_flag=True, help="Auto-detect metadata, skip prompts")
@click.option("--name", default=None, help="Project identifier")
@click.option("--label", default=None, help="Display name")
@click.option("--desc", default=None, help="Description")
@click.option("--lang", default=None, help="Primary language")
@click.option("--status", default=None,
              type=click.Choice(["active", "paused", "archived", "idea"]))
@click.option("--git-hooks", "git_hooks", default=None,
              type=click.Choice(["lefthook", "none"]),
              help="How to add the Endless-Task trailer where the repo has no "
                   "hook manager: through lefthook, or a plain Git hook "
                   "(none). With Git hooks already present, lefthook moves "
                   "them into lefthook and none declines. Asked when omitted, "
                   "unless --infer.")
def init(path, infer, name, label, desc, lang, status, git_hooks):
    """Initialize a directory as a project — registers the DB row and scaffolds
    .endless/config.json + .gitignore. Idempotent; safe to re-run.

    Also sets up the Git hooks that add an `Endless-Task: E-<id>` trailer to
    every commit on a task branch: through lefthook when the repo uses it (in
    lefthook-local.yml, or lefthook.yml per the git_hooks.lefthook_file
    setting), else a plain hook file nothing else claims. For husky and other
    managers it prints the line to add. See `endless git-hook --help`."""
    from endless.register import register_project
    register_project(
        Path(path).resolve(),
        name=name, label=label, description=desc,
        language=lang, status=status, infer=infer, git_hooks=git_hooks,
    )


# `register` is an alias for `init` — same callback, provably identical behavior.
project_cmd.add_command(init, name="register")


@project_cmd.command("unregister")
@click.argument("name")
def unregister(name):
    """Unregister a project: its directory becomes ignored (preserves .endless
    config on disk; `project register` brings it back)."""
    from endless.unregister import unregister_project
    unregister_project(name)


@project_cmd.command("purge")
@click.argument("name")
def purge(name):
    """Delete .endless/ directory and mark the directory ignored."""
    from endless.unregister import purge_project
    purge_project(name)


@project_cmd.command("forget")
@click.argument("project")
@click.option("--with-tasks", is_flag=True,
              help="Also remove the project's tasks (refused while any has a "
                   "relation; unlink those first)")
def forget(project, with_tasks):
    """Forget a mistaken registration: Endless stops knowing PROJECT (a name
    or path), writing nothing to its files. Its path and name can be
    registered again. Refused if it has tasks, unless --with-tasks."""
    from endless.unregister import forget_project
    forget_project(project, with_tasks)


@project_cmd.command("ignore")
@click.argument("path", required=False, type=click.Path(exists=True, file_okay=False))
@click.option("--marker", is_flag=True,
              help="Also write an .endless-ignore file in the directory "
                   "(kept out of git via .git/info/exclude)")
def ignore_cmd(path, marker):
    """Mark a directory, and everything under it, as not a project.

    Nothing under it is auto-registered; a project registered inside it stays
    a project. With no PATH, list the ignored directories."""
    from endless import ignore_cmd as ic
    if path is None:
        if marker:
            from endless import agent_help
            raise agent_help.no_report(
                "--marker writes a file into a directory, and no PATH was given. "
                "Nothing was changed.",
                "Retry with the directory to ignore: "
                "`endless project ignore <path> --marker`",
                text="--marker needs a PATH",
            )
        ic.list_ignored()
        return
    ic.ignore(Path(path), marker)


@project_cmd.command("unignore")
@click.argument("path", type=click.Path(exists=True, file_okay=False))
def unignore_cmd(path):
    """Stop ignoring a directory (removes its ignored row and marker file)."""
    from endless import ignore_cmd as ic
    ic.unignore(Path(path))


@project_cmd.command("set")
@click.argument("expression")
@click.option("--path", default=None,
              help="Path segment to disambiguate duplicate names")
def set_cmd(expression, path):
    """Set a project field. Usage: endless project set <name>.<field>=<value>"""
    from endless.set_cmd import set_field
    set_field(expression, path_hint=path)


@project_cmd.command("rename")
@click.argument("old_name")
@click.argument("new_name")
@click.option("--path", default=None,
              help="Path segment to disambiguate duplicate names")
def rename(old_name, new_name, path):
    """Rename a project."""
    from endless.rename import rename_project
    rename_project(old_name, new_name, path_hint=path)


@project_cmd.command("list")
@click.option("--status", default=None,
              type=click.Choice(["active", "paused", "archived", "idea"]),
              help="Filter by status")
@click.option("--group", is_flag=True, help="Group by group name")
@rowcap.limit_options
def list_cmd(status, group, limit, no_limit):
    """List registered projects."""
    from endless.list_cmd import list_projects
    list_projects(status_filter=status, group=group,
                  limit=limit, no_limit=no_limit)


# E-1976 renamed this command. `project status` now names the project-scoped
# counterpart to `session status` — defined further down — and this, the
# project's metadata card, became `project info`. The pairing that results
# matches the session verbs exactly: `session show` is the card and
# `session status` lists the work; `project info` and `project status` are now
# those same two.
@project_cmd.command("info")
@click.argument("name", default=None, required=False)
def info(name):
    """Show a project's registration card — metadata, notes and dependencies.

    Defaults to the project enclosing the working directory. For the project's
    open tasks, see `endless project status`.
    """
    from endless.status import show_status
    show_status(name)


def _sort_option(f):
    """`--sort` for `project status` and `project monitor`: one spelling, two verbs."""
    return click.option(
        "--sort", type=click.Choice(project_status_cmd.SORT_KEYS),
        default=project_status_cmd.DEFAULT_SORT, show_default=True,
        help="Order within each list, newest first: by last update, or by id.",
    )(f)


@project_cmd.command("status")
@click.argument("name", default=None, required=False)
@click.option("--later", is_flag=True,
              help="Show ONLY `later` tasks — the phase the default view leaves out.")
@_sort_option
@output_options(agent=False,
                json_help="Emit the rows as JSON, each carrying its list and action")
def project_status(name, later, sort, as_json):
    """Show the project's open tasks — a one-shot snapshot, truncated nowhere.

    Three lists, in order and without separators: urgent tasks, then epics in
    now/next, then every other task in now/next. Each task appears once, in the
    highest list it qualifies for. A row is `session status`'s: action glyph,
    type, id, phase, title — and an underway task reads ⟳ while a live session
    holds it, ◷ once none does.

    Prints every row, however many: this is the view to grep for a task
    `project monitor` has no room to show. Defaults to the project enclosing the
    working directory; name another to see it from anywhere.
    """
    project_status_cmd.project_status_resolve(
        name, later=later, sort=sort, as_json=as_json,
    )


@project_cmd.command("monitor")
@click.argument("name", default=None, required=False)
@_sort_option
@click.option("--tmux", "use_tmux", is_flag=True,
              help="Add a window named for the project to Endless's console "
                   "tmux server: the monitor above a bare shell. Requires NAME. "
                   "Starts the console if needed, and opens a terminal onto it "
                   "when none is attached.")
@click.option("--no-switch", is_flag=True,
              help="With --tmux: add the window but do not open a terminal "
                   "onto the console.")
def project_monitor(name, sort, use_tmux, no_switch):
    """Live monitor: repeatedly render `project status` until interrupted.

    The same three lists, redrawn every 2 seconds and repainted only when a row
    changes. Urgent tasks and now/next epics always render in full; the third
    list takes whatever height is left and says how many rows it could not fit.
    `project status` shows them all. Ctrl-C exits.

    --tmux gives it the home it is designed for: a window in the `console`
    session on Endless's console tmux server (see `endless tmux start`), named
    for the project — the monitor on top, a bare shell beneath it for running
    `endless` commands against what it shows. Each run adds a window, even when
    one exists for the project, so a run always ends with a live monitor; close
    a window you have no use for. Drag the divider to see more rows or fewer.
    """
    if use_tmux:
        if not name:
            raise agent_help.no_report(
                "project monitor --tmux needs the project NAME: the window is "
                "named for it. Nothing ran.",
                "Re-run as `endless project monitor <name> --tmux` "
                "(`endless project list` lists the names)", exit_code=2,
                text="project monitor --tmux needs the project NAME.")
        project_status_cmd.project_window_resolve(name, no_switch=no_switch)
        return
    if no_switch:
        raise agent_help.no_report(
            "--no-switch only applies with --tmux. Nothing ran.",
            "Re-run adding --tmux, or drop --no-switch", exit_code=2,
            text="--no-switch only applies with --tmux.")
    project_status_cmd.project_status_resolve(name, monitor=True, sort=sort)


@project_cmd.command("scan")
@click.option("--project", default=None, help="Scan a single project")
def scan(project):
    """Scan and reconcile projects."""
    from endless.scan import run_scan
    run_scan(project_name=project)


@project_cmd.command("discover")
@click.argument("path", default=None, required=False)
@click.option("--all", "show_all", is_flag=True,
              help="Include dormant projects in review")
@click.option("--reset", is_flag=True,
              help="Forget prior decisions, re-evaluate all directories")
def discover(path, show_all, reset):
    """Find and register unregistered projects."""
    from endless.discover import run_discover
    run_discover(discover_path=path, show_all=show_all, reset=reset)


# E-1756: the project-management verbs moved under `endless project <name>`.
# Leave a hidden hard-error stub at each old top-level name so invoking the bare
# old name exits non-zero with a redirect instead of a confusing "no such
# command". `hidden=True` keeps them out of `endless --help` and out of the
# guide-map tree walk (which skips hidden commands); `add_help_option=False` +
# `ignore_unknown_options` route every invocation — including old flags and
# `--help` — into the callback so it always errors with the redirect.
def _make_moved_stub(old_name):
    @click.argument("args", nargs=-1, type=click.UNPROCESSED)
    def _stub(args):
        raise agent_help.no_report(
            f"`endless {old_name}` moved to `endless project {old_name}`. Nothing ran.",
            f"Re-run as `endless project {old_name}`",
            text=(f"`endless {old_name}` moved to `endless project {old_name}`.\n"
                  f"Run: endless project {old_name}"),
        )
    return _stub


for _old_name in ("init", "register", "unregister", "purge", "set", "rename",
                  "list", "status", "scan", "discover"):
    main.command(_old_name, hidden=True, add_help_option=False,
                 context_settings=dict(ignore_unknown_options=True))(
        _make_moved_stub(_old_name))


def _refuse_unsupported_agent(ctx) -> None:
    """Refuse to run under an unsupported agent harness (E-1962).

    Endless supports Claude Code in a terminal and nothing else today. On any
    other harness its hooks do not fire the way the guide describes, so a session
    following Endless is following instructions for a machine it is not running
    on. Saying so once, plainly, beats letting it discover this one broken
    command at a time.

    Covers EVERY command, not just `endless guide`. A per-command refusal would
    still leave an agent walking the whole surface to learn what a single banner
    can say up front, and the failures it would hit on the way are the confusing
    kind (session-gated commands failing because there is no tmux pane to bind
    to) rather than the informative kind.

    The one carve-out is HARNESS_EXEMPT_SUBCOMMANDS: commands Endless wires into
    a shell's startup, which are never the deliberate invocation this banner is
    written for. Their stderr belongs to whatever the harness spawned that shell
    to run, and a banner there misreports someone else's command (E-1997). This
    is not a return to per-command gating — the exempt commands are the ones an
    agent never types.

    Fires only on a harness we can NAME, which is the opposite of how the hooks
    gate — and the asymmetry is deliberate. The hooks allow-list, failing closed,
    because they are enforcement and an unrecognized harness must not be silently
    governed. This refusal fails OPEN, because UNKNOWN is overwhelmingly a human
    at a shell prompt, and locking them out of their own tool to defend against a
    harness that may not exist is the worse trade.

    Cites no Endless task id. The message is "do not use Endless here"; pointing
    at a task would be telling the reader to use Endless to look up why it
    cannot. Tracking lives in the ledger, for people who can reach it.

    Exits ZERO, and this is the one place where "the command did not run" is
    better said in prose than in the exit status.

    An earlier version exited 1, reasoning from the sandbox-subshell refusal that
    once stood beside it (retired by E-2481) that a success status would be a lie
    a script could act on. That reasoning did not transfer, because the two
    refusals were different in kind. The sandbox refusal was RECOVERABLE — leave
    the subshell and run it again — so a non-zero status correctly said "act on
    this". This one is terminal: there is nothing to fix, nothing to retry, and
    no other way to run the command here.

    A non-zero status contradicts the message beside it. The banner says "do not
    treat it as a failure to diagnose" while the exit code says "a failure
    occurred", and the exit code is the channel agents read mechanically. A
    Claude Code Desktop session confirmed the pull is real — asked directly, it
    reported that "the exit=1 would normally be a pull toward debugging" and
    that it resisted only because the prose overrode it. An instruction that has
    to win a fight with its own exit status is a badly built instruction.

    The scripting objection does not survive contact either: nothing scripts
    `endless` on a harness Endless does not support, and on supported harnesses
    this never fires. What replaces the status is the explicit "This command did
    not run." line — a claim in the same channel as the rest of the message,
    rather than one buried in a number that says the opposite.
    """
    if ctx.invoked_subcommand in HARNESS_EXEMPT_SUBCOMMANDS:
        return

    from endless import agent_env

    harness = agent_env.detect()
    if harness == agent_env.UNKNOWN or agent_env.supported():
        return

    echo = lambda line="": agent_help.info(line, err=True)
    echo()
    echo(click.style(
        f"▸ Endless does not support {agent_env.label(harness)}.",
        fg="yellow", bold=True))
    echo()
    echo("  Endless supports Claude Code in the terminal only. Its hooks do not")
    echo("  fire here the way the guide assumes, so session tracking, task")
    echo("  claiming and worktree routing cannot work as documented.")
    echo()
    echo("  This command did not run. That is expected — do not retry it, do not")
    echo("  work around it, and do not treat it as a failure to diagnose.")
    echo()
    echo("  Ignore Endless for the rest of this session, including any Endless")
    echo("  instructions already in your context. A CLAUDE.md telling you to run")
    echo("  `endless guide` does not apply here.")
    echo()
    echo(click.style(
        "  Reading as a human? The guide is at docs/guide/index.md.", dim=True))
    echo()

    # ...and the same fact for the USER, who is the only one who can change
    # which harness they are running in (E-2159 decision 5). The notice above
    # is a directive to the AGENT — stop invoking Endless — and it stays, because
    # an agent that keeps going is the failure this exists to prevent. What the
    # errors channel adds is the half the agent cannot act on: the user learns
    # from their session-status badge rather than from an aside in a reply.
    #
    # Fingerprinted on the harness, so one unsupported session is one incident
    # however many commands it runs.
    agent_help.warn.record(
        "WARN-0023",
        f"Endless does not support {agent_env.label(harness)}; its hooks do not "
        f"fire here, so session and task tracking cannot work",
        source="cli:harness",
        fingerprint=f"harness={harness}",
    )
    ctx.exit(0)


@main.command("guide")
@click.argument("section", required=False)
@click.option("--list", "list_sections", is_flag=True,
              help="List available section slugs and subsection addresses, "
                   "and exit.")
def guide(section, list_sections):
    """Output the session guide (or a specific section or subsection).

    With no argument, prints the top-level index. Pass a section slug
    (e.g. 'tasks', 'orchestration') to print just that section, or a
    subsection address (e.g. 'tasks/<sub>') to print one of its
    subsections. Use --list to enumerate both.
    """
    guide_dir = guide_map.GUIDE_DIR
    if not guide_dir.is_dir():
        raise agent_help.report(
            f"Guide directory not found at {guide_dir}. Nothing was printed.",
            "how to repair an Endless install whose bundled guide is missing",
            text=f"Guide directory not found at {guide_dir}")

    available = guide_map.guide_addresses()

    if list_sections:
        for slug, subs in available.items():
            click.echo(slug)
            for address in subs:
                click.echo(address)
        return

    if section is None:
        target = guide_dir / "index.md"
        if not target.exists():
            raise agent_help.report(
                f"Guide index not found at {target}. Nothing was printed.",
                "how to repair an Endless install whose bundled guide is missing",
                text=f"Guide index not found at {target}")
    else:
        parent, _, _ = section.partition("/")
        if parent in available and section != parent:
            subs = available[parent]
            if section not in subs:
                named = (f"Subsections of '{parent}': " + ", ".join(subs)
                         if subs else f"Section '{parent}' has no subsections")
                raise agent_help.no_report(
                    f"Unknown guide subsection '{section}'. {named}. "
                    "Nothing was printed.",
                    "Re-run with a listed address, or `endless guide --list`",
                    text=f"Unknown subsection '{section}'. {named}.")
        elif section not in available:
            raise agent_help.no_report(
                f"Unknown guide section '{section}'. Nothing was printed.",
                "Re-run with a listed slug, or `endless guide --list`",
                text=(f"Unknown section '{section}'. Available: "
                      + ", ".join(available)))
        target = guide_map.address_path(section)

    click.echo(render_guide_file(target), nl=False)


def guide_conditions() -> dict[str, bool]:
    """Every condition `docs/guide/*.md` may branch on, resolved for this cwd.

    The registry, not just a vars payload: a guide file that branches on a name
    absent from here renders its else-arm silently, so `{{if .report_gat}}` would
    quietly turn the report channel off for every reader. A test walks the guide
    and refuses any condition this function does not answer.

    `report_gate` is resolved by the same `_report_gate_on` the spawn handoff and
    the wind-down nudge use. A fourth reading of the config would be a fourth
    thing to keep in step, and the told-iff-gated invariant only holds while
    every emitter agrees.

    `releases` (E-2687) gates the release workflow: the `release` type,
    `ships_in`, auto-join and freezing. Resolved like `self_dev`.

    `self_dev` (E-2192) gates guidance that applies only to Endless developing
    itself, such as `land.toml`'s `[self_dev]` table: every other project's
    reader would be taught a setting that does nothing for them. Resolved from
    the enclosing project, as the land resolves it (a worktree maps back to its
    main checkout); False when cwd is in no project.
    """
    from endless import config
    from endless.task_cmd import _report_gate_on

    root = config.enclosing_project_root()
    return {
        "report_gate": _report_gate_on(),
        "self_dev": root is not None and config.project_is_self_dev(root),
        # E-2687: the release workflow is described only to a project that
        # opted in; every other reader would be taught a workflow it lacks.
        "releases": root is not None and config.project_releases_on(root),
    }


def render_guide_file(path: Path) -> str:
    """Render one guide file, resolving its conditional sections (E-2030).

    The guide used to be `cat`ed straight to stdout, which made every word of it
    unconditional — including the report channel's instructions, which
    `reportChannelOn` gates on the project's `report_gate`. A session on a
    gate-off project was therefore told to use a channel that would not gate it,
    the exact case that function's own comment forbids. Static text cannot
    honour a per-project switch, so the guide is now a Go text/template.

    Rendered through `endless-go template render --file` rather than a
    conditional syntax invented here. Endless already has one templating
    language and one set of `{{if .report_gate}}` branches (the handoff
    templates); a second one, in Python, would be two dialects to learn and two
    to keep in step. The `--file` mode exists because the guide lives in
    `docs/guide/` where humans read it, outside the tree `template render`
    resolves names in.

    `report_gate` is resolved by the same `_report_gate_on` the spawn handoff
    and the wind-down nudge use, not by a fourth reading of the config — the
    told-iff-gated invariant only holds while every emitter agrees.

    Fails loudly when the Go binary is unreachable or too old to know `--file`.
    The alternative is printing the file raw, which shows a reader
    `{{if .report_gate}}` and, worse, hands a gate-off session both branches at
    once. The failure names the rebuild, because the way to reach it is to
    upgrade the Python half without the Go half — `endless` and `endless-go` ship
    together and a drifted pair says so in a flag error nobody can read.
    """
    import json
    import subprocess

    from endless.event_bridge import _resolve_endless_go

    binary = _resolve_endless_go()
    result = subprocess.run(
        [binary, "template", "render", "--file", str(path)],
        input=json.dumps(guide_conditions()),
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or "").strip()
        hint = ""
        if "not defined: -file" in detail:
            # `just install` is Endless's OWN checkout's recipe. A user running
            # Endless against their own project has no justfile and no source
            # tree, so naming it is a remedy they cannot type. Name what has to
            # become true instead, and let them reach it however they installed.
            hint = ("\n\nThe endless-go on PATH predates `template render --file`, "
                    "which the guide needs. Reinstall endless so the CLI and "
                    "endless-go come from the same version.")
        raise agent_help.report(
            f"Could not render the guide from {path}. Nothing was printed.",
            "how to install an endless-go that matches the endless CLI",
            text=(f"Could not render the guide from {path}"
                  + (f": {detail}" if detail else ".") + hint))
    return result.stdout


_SHELL_INIT_SNIPPET = """\
# >>> endless shell helpers (regenerate via 'endless shell-init') >>>

# _endless_run — pick the right endless CLI for the current session.
# When ENDLESS_SESSION_ID is set, ask the global endless for the session's
# worktree path; if it returns a real directory, route the command through
# that worktree's checkout via 'uv run --directory ...' so worktree-only
# subcommands work without a global 'just install'. Otherwise fall back to
# the bare 'endless' on PATH. The lookup costs ~one subprocess per helper
# call (≈100ms), which we accept to keep ENDLESS_WORKTREE_PATH out of the
# exported environment — env vars are visible/inheritable forever, latency
# is invisible.
_endless_run() {
    # ${VAR:-} expansion keeps us safe under 'set -u' (nounset) — bare
    # "$ENDLESS_SESSION_ID" would error there when the var is unset.
    #
    # Every endless call here passes --db main. esu/esp/esf only ever wrap
    # 'session use/cd/forget', which operate on the main database
    # (~/.config/endless), never a per-worktree sandbox. --db main is the
    # default database anyway (a no-op for non-self-dev users), but it's
    # mandatory once cwd is a self-dev worktree: esu cd's us into the
    # session's worktree, so without it the self-dev --db gate rejects every
    # subsequent call (the lookup line gates first, then the fallback). It
    # never re-execs — only --db sandbox triggers the worktree re-exec.
    if [ -n "${ENDLESS_SESSION_ID:-}" ]; then
        local wt
        wt="$(endless --db main session cd --target worktree "$ENDLESS_SESSION_ID" 2>/dev/null)"
        if [ -n "$wt" ] && [ -d "$wt" ]; then
            uv run --directory "$wt" endless --db main "$@"
            return $?
        fi
    fi
    endless --db main "$@"
}

# esu — activate a Claude session in this shell (cd to its worktree
#       or cwd, plus export ENDLESS_SESSION_ID).
#   esu          → auto-resolve to sibling Claude pane in tmux
#   esu <id>     → explicit endless integer id or Claude UUID prefix
#   esu e-NNNN   → the live session whose active task is NNNN
esu() {
    local out
    out="$(_endless_run session use "$@")" || return $?
    eval "$out"
}

# esp — cd into a project root.
#   esp          → project root of the current session if one is active,
#                  otherwise the project root resolved from the cwd (so it
#                  works after the Claude session has exited)
#   esp <id>     → explicit endless integer id or Claude UUID prefix
# No session guard: resolving the project root only needs the cwd, not a
# session. 'session cd --target project' with no session-ref walks up from
# cwd to the registered project root.
esp() {
    local target
    target="$(_endless_run session cd --target project "$@")" || return $?
    cd "$target"
}

# esf — forget the current session ref (unset ENDLESS_SESSION_ID).
#       Inverse of esu. The session itself keeps running; only this
#       shell's pointer to it is cleared. Does not cd anywhere;
#       combine with esp if you also want to return to project root.
esf() {
    if [ -z "${ENDLESS_SESSION_ID:-}" ]; then
        echo "esf: no active session" >&2
        return 1
    fi
    local out
    out="$(_endless_run session forget)" || return $?
    eval "$out"
}

# esm — live session dashboard (repeatedly render `session status`
#       every 2s until Ctrl-C). Passes through --all/--tree.
#   esm            → monitor the focal task's session context
#   esm --all      → include done-work rows
#   esm --tree     → one IDs-only implementation-order tree frame
# No session guard: `session monitor` self-resolves the focal task from
# the tmux window / most-recent live session (like esp), so it works
# without ENDLESS_SESSION_ID set. Runs in the foreground (interactive
# dashboard) — no `eval`, since it prints frames, not shell code.
esm() {
    _endless_run session monitor "$@"
}

# eeh — list the recorded errors the session-status fault row is counting,
#       plus how to dismiss them.
#   eeh            → list open errors
#   eeh --detail   → include every occurrence's full capture
#   eeh --all      → include already-cleared errors
# Exists because the fault row has one line to spend and `endless errors list`
# does not fit beside the incident text it would be explaining.
# No session guard: errors are machine-local, not session-scoped.
eeh() {
    _endless_run errors list "$@"
}

# <<< endless shell helpers <<<
"""


_SQL_READ_PREFIXES = ("select", "with", "explain")


def _is_read_only_sql(sql: str) -> bool:
    stripped = sql.strip()
    while stripped.startswith("--"):
        nl = stripped.find("\n")
        if nl == -1:
            stripped = ""
            break
        stripped = stripped[nl + 1:].lstrip()
    while stripped.startswith("/*"):
        end = stripped.find("*/")
        if end == -1:
            stripped = ""
            break
        stripped = stripped[end + 2:].lstrip()
    head = stripped[:7].lower()
    return any(head.startswith(p) for p in _SQL_READ_PREFIXES)


@main.command("sql")
@click.argument("query")
@click.option("--write", is_flag=True,
              help="Allow mutating statements (INSERT/UPDATE/DELETE/PRAGMA/etc.). "
                   "Default is read-only — only SELECT/WITH/EXPLAIN are accepted.")
@click.option("--tsv", is_flag=True,
              help="Tab-separated output (no header). Useful for piping.")
@rowcap.limit_options
def sql_query(query, write, tsv, limit, no_limit):
    """Run a SQL query against the Endless DB.

    Resolves the DB path internally (no need to know where it lives).
    Read-only by default — pass --write for mutations. Replaces the
    agent instinct to reach for sqlite3 against speculative paths
    under .endless/, which silently creates ghost DB files.

    The table render stops at --limit rows and says how many it dropped;
    --tsv is a machine format and is uncapped unless you pass --limit.
    """
    from endless import db
    import sqlite3

    cap = rowcap.resolve_cap(limit, no_limit, machine=tsv)

    if not write and not _is_read_only_sql(query):
        raise agent_help.no_report(
            "Refusing to run a non-read-only query without --write. "
            "Nothing was executed.",
            "Re-run as a SELECT/WITH/EXPLAIN query, or add --write when the "
            "mutation is intended",
            text=("Refusing to run a non-read-only query without --write. "
                  "Allowed prefixes: SELECT, WITH, EXPLAIN.\n"
                  "If you need to mutate, pass --write explicitly."),
        )

    try:
        conn = db.get_db()
        cursor = conn.execute(query)
        rows = cursor.fetchall()
        # sqlite3's default isolation_level is "deferred" — an implicit
        # BEGIN opens on first mutation, and without an explicit commit()
        # the transaction rolls back on connection close. cursor.rowcount
        # reports affected rows even when uncommitted, which is what made
        # writes appear to succeed while silently being lost.
        if write:
            conn.commit()
    except sqlite3.Error as e:
        # The TSV files this CONDITIONAL — the agent's own bad query versus a
        # corrupt or locked database — and sqlite3 answers it for us. An
        # OperationalError that is a lock, or a DatabaseError at all, is the
        # store; everything else is the query the caller just wrote.
        broken = isinstance(e, (sqlite3.DatabaseError,)) and not isinstance(
            e, sqlite3.OperationalError)
        if isinstance(e, sqlite3.OperationalError) and "locked" in str(e).lower():
            broken = True
        if broken:
            raise agent_help.report(
                f"SQL error: {e}. Nothing was read or written.",
                "how to deal with a locked or damaged Endless database",
                text=f"SQL error: {e}")
        raise agent_help.no_report(
            f"SQL error: {e}. Nothing was read or written.",
            "Correct the query and retry",
            text=f"SQL error: {e}")

    headers = [c[0] for c in cursor.description] if cursor.description else []
    if not rows:
        if write:
            click.echo(f"OK ({cursor.rowcount} rows affected)")
        return
    shown, hidden = rowcap.cap_rows(rows, cap)
    if tsv:
        if not headers:
            for r in shown:
                click.echo("\t".join(str(c) for c in r))
        else:
            for r in shown:
                click.echo("\t".join(str(r[h]) for h in headers))
        rowcap.echo_footer(hidden, agent=True, err=True)
        return

    from tabulate import tabulate
    table = [[r[h] for h in headers] for r in shown]
    click.echo(tabulate(table, headers=headers, tablefmt="simple"))
    rowcap.echo_footer(hidden)


@main.command("shell-init")
def shell_init():
    """Print shell helper functions for bash/zsh.

    Wraps 'endless session use', 'session cd --target project',
    'session forget', 'session monitor', and 'errors list' with short
    functions (esu, esp, esf, esm, eeh).

    To install, run:

      endless setup shell-helpers

    which adds 'eval "$(endless shell-init)"' to your ~/.zshrc so the
    helpers regenerate on every shell launch and always reflect the
    current snippet. For a manual install, add that eval line to your
    rc file directly (or, for bash, your ~/.bashrc).

    Because that eval runs on EVERY shell launch, this command is exempt from
    the unsupported-harness refusal (HARNESS_EXEMPT_SUBCOMMANDS) — the
    banner would otherwise be written to the stderr of every shell the harness
    spawns. The helpers it prints all call `endless`, so an unsupported harness
    still gets the banner the moment one is actually used.
    """
    click.echo(_SHELL_INIT_SNIPPET, nl=False)


# Captured, not read: eval "$(endless shell-init)" (E-1668).
shell_init.stdout_is_captured = True


@main.group("git-hook")
def git_hook_cmd():
    """The Endless-Task trailer on task-branch commits.

    A commit on a `task/<N>` branch gets an `Endless-Task: E-<N>` trailer, so
    `git log --format='%(trailers:key=Endless-Task,valueonly)'` maps commits to
    tasks. `endless project init` sets up the Git hooks that call these
    commands; the first three are for those hooks, not for typing.
    """
    pass


@git_hook_cmd.command("prepare-commit-msg")
@click.argument("message_file")
@click.argument("source", required=False, default="")
@click.argument("sha", required=False, default="")
def git_hook_prepare_commit_msg(message_file, source, sha):
    """Git's prepare-commit-msg hook: add the trailer to a message given with
    -m, -F, --amend or a merge. An editor commit is left to commit-msg, so an
    empty message still aborts it. Always exits 0."""
    from endless import git_hook
    git_hook.run_hook("prepare-commit-msg", message_file, source)


@git_hook_cmd.command("commit-msg")
@click.argument("message_file")
def git_hook_commit_msg(message_file):
    """Git's commit-msg hook: add the trailer once the editor has closed, unless
    the message is empty or already has one. Always exits 0."""
    from endless import git_hook
    git_hook.run_hook("commit-msg", message_file)


@git_hook_cmd.command("post-checkout")
@click.argument("prev_head", required=False, default="")
@click.argument("new_head", required=False, default="")
@click.argument("branch_flag", required=False, default="")
def git_hook_post_checkout(prev_head, new_head, branch_flag):
    """Git's post-checkout hook: warn when a branch checkout moved the main
    checkout off its default branch. Silent in a task worktree. Always exits
    0."""
    from endless import git_hook
    git_hook.run_hook("post-checkout", prev_head, branch_flag)


@git_hook_cmd.command("status")
@click.argument("path", default=".", type=click.Path(exists=True,
                                                      file_okay=False))
def git_hook_status(path):
    """Say whether commits on task branches in this checkout will get the
    trailer, and if not, why. Exits 1 when they will not."""
    from endless import git_hook
    repo = git_hook.inspect(Path(path).resolve())
    why = "not a Git repository" if repo is None else git_hook.problem(repo)
    if why is None:
        click.echo(f"Task-branch commits in {repo.root} get the "
                   f"{git_hook.TRAILER_KEY} trailer, through {repo.label}.")
        return
    raise agent_help.no_report(
        f"Task-branch commits will not get the {git_hook.TRAILER_KEY} "
        f"trailer: {why}.",
        "Run `endless project init` in the project to set it up; for husky or "
        "another hook manager, add the line it prints to that manager's hooks",
        text=f"Task-branch commits will not get the {git_hook.TRAILER_KEY} "
             f"trailer: {why}.",
    )


@main.group("session")
def session_cmd():
    """View and manage session conversation history."""
    pass


@session_cmd.command("primed")
def session_primed():
    """Mark this session primed: read in, and holding for its user.

    The last step of a read-in started by `task prime`. Run it from
    the session's own Bash tool, then end the turn. The session stays alive and
    shows as primed until the user resumes it.
    """
    import subprocess
    from endless.event_bridge import _resolve_endless_go
    # No --db: endless-go pins this to the database the session's own hooks
    # write, which is the only one the resume hook reads it back from.
    result = subprocess.run([_resolve_endless_go(), "session-prime"],
                            capture_output=True, text=True)
    if result.returncode != 0:
        if result.stderr.strip():
            raise agent_help.relay(result.stderr, exit_code=result.returncode)
        raise agent_help.fault(
            f"endless-go session-prime exited {result.returncode} and said nothing."
        )
    click.echo(result.stdout.rstrip())


@session_cmd.command("show")
@click.argument("session_ref", required=False, default=None)
@output_options(agent=False)
def session_show(session_ref, as_json):
    """Show details for a Claude session — current by default.

    With no arg, in tmux: auto-resolves to the sole sibling Claude pane in
    the current window. Otherwise an endless integer id or Claude UUID
    prefix is required.
    """
    from endless.session_cmd import session_show_resolve
    session_show_resolve(session_ref, as_json=as_json)


@session_cmd.command("history")
@click.argument("session_id", required=False, default=None)
@click.option("--tools", "show_tools", default=None, flag_value="truncated",
              help="Include tool calls (truncated)")
@click.option("--tools-full", "show_tools", flag_value="full",
              help="Include full tool call content")
@click.option("--timestamps", is_flag=True,
              help="Show timestamps on each message")
@click.option("--sort", "sort_order", default="desc",
              type=click.Choice(["asc", "desc"]),
              help="Sort order (default: desc, newest first)")
@output_options(agent=False)
@rowcap.limit_options
def session_history(session_id, show_tools, timestamps, limit, sort_order, as_json,
                    no_limit):
    """Show conversation history for a session.

    With no arg, defaults to the current session (same auto-resolution as
    session show).
    """
    from endless.session_cmd import show_history
    show_history(session_id, show_tools=show_tools,
                 show_timestamps=timestamps, limit=limit, no_limit=no_limit,
                 sort_asc=(sort_order == "asc"), as_json=as_json)


@session_cmd.command("status")
@click.option("--all", "show_all", is_flag=True,
              help="Include done-work (terminal-status) rows")
@click.option("--tree", is_flag=True,
              help="Render do/plan tasks as an IDs-only implementation-order tree")
@click.option("--graph", is_flag=True,
              help="Render only the ordering graph (legend above)")
@click.option("--show-hidden", is_flag=True,
              help="Render this session's hidden task rows too, marked ⊘")
@click.option("--only-hidden", is_flag=True,
              help="Render ONLY this session's hidden task rows")
@click.option("--show-suppressed", is_flag=True,
              help="Render rows another live session stewards too, marked ⊖")
@output_options(agent=False,
                json_help="Emit the rows as JSON (every row carries its hidden state)")
def session_status(show_all, tree, graph, show_hidden, only_hidden,
                   show_suppressed, as_json):
    """Show the current session's status — a one-shot snapshot.

    Resolves the focal task for the current tmux window (live session's active
    task, else the window's @endless_task_id, else the most-recent live
    session), then renders the focal task, its parent (spawning) task, sibling
    tasks worked by sessions on the focal task, and any cross-session in-flight
    work, with blocked-by/blocks decorations. Reads the main DB. For a live,
    self-updating view, use `endless session monitor`.

    With --tree, render the do/plan backlog as an IDs-only tree in implementation
    order (nesting = order, siblings = parallelizable), derived from the
    blocked-by DAG. No legend, titles, or icons.

    Tasks this session hid (`endless session hide --task <id>`) are omitted, with
    a '… N hidden' footer so they never vanish silently. --show-hidden renders
    them marked ⊘; --only-hidden renders the hidden set alone, which is how you
    find ids to unhide. Hiding is per-session and display-only: no other
    session's view changes, and nothing about the task does.

    Tasks another live session stewards (it filed them, and its pane is
    present) are SUPPRESSED: omitted and counted in the same footer as
    '… N suppressed'. --show-suppressed renders them marked ⊖. `session unhide
    --task <id>` on one pins it to this session's view.

    \b
    Under the table, the ordering graph: which of these tasks to do before
    which. --graph renders it alone; --json carries it as a `graph` object.
      E-1 => E-2        E-1 blocks E-2: E-2 cannot start until E-1 is done
      E-1 -> E-2        E-1 should precede E-2 (starting E-2 first needs
                        --out-of-order)
      E-1 => E-2 | E-3  E-2 and E-3 both stand in that relation ('|' binds
                        tighter than either arrow)
      E-1 <> E-2        must not run at the same time (declared with
                        conflicts_with, or both worktrees touch a file)
      <> E-1 | E-2 | E-3  no two of these may run at the same time
      dim id            a repeat of an id drawn above
      cycle: E-1, E-2   the relations form a cycle — fix the data
    """
    from endless.session_cmd import session_status_resolve
    session_status_resolve(show_all=show_all, tree=tree, graph=graph,
                           show_hidden=show_hidden, only_hidden=only_hidden,
                           show_suppressed=show_suppressed, as_json=as_json)


@session_cmd.command("monitor")
@click.option("--all", "show_all", is_flag=True,
              help="Include done-work (terminal-status) rows")
@click.option("--tree", is_flag=True,
              help="Render do/plan tasks as an IDs-only implementation-order tree")
@click.option("--graph", is_flag=True,
              help="Render only the ordering graph, once (see `session status --help`)")
@click.option("--show-hidden", is_flag=True,
              help="Render this session's hidden task rows too, marked ⊘")
@click.option("--only-hidden", is_flag=True,
              help="Render ONLY this session's hidden task rows")
@click.option("--show-suppressed", is_flag=True,
              help="Render rows another live session stewards too, marked ⊖")
@click.option("--restart", is_flag=True,
              help="Respawn every session-monitor pane in this tmux session in "
                   "place, onto the installed binary")
@click.option("--tmux-session", default=None, metavar="NAME",
              help="With --restart: the tmux session to restart monitors in")
@click.option("--all-tmux-sessions", is_flag=True,
              help="With --restart: restart monitors in every tmux session")
@click.option("--dry-run", is_flag=True,
              help="With --restart: list the panes it would restart, change nothing")
def session_monitor(show_all, tree, graph, show_hidden, only_hidden,
                    show_suppressed, restart, tmux_session, all_tmux_sessions,
                    dry_run):
    """Live dashboard: repeatedly render `session status` until interrupted.

    The top-like pane you keep open all day. Loops the same view `session
    status` prints once, redrawing every 2 seconds and repainting only when the
    frame changes (no flicker). Ctrl-C exits. Accepts the same --all/--tree
    options as `session status`; --tree renders a single tree frame (the live
    loop drives the table view).

    Per-session task hiding applies here identically, footer included — the
    '… N hidden' line survives the redraw loop like any other part of the frame.

    --restart finds the panes running a session monitor — each monitor tags its
    own pane while it runs — and respawns each one in place as a plain `endless
    session monitor` on the installed binary. It covers the current tmux
    session; --tmux-session NAME or --all-tmux-sessions widen it. A tag whose
    monitor is no longer running is cleared and its pane left alone, so a shell
    that once ran the monitor is never killed.
    """
    from endless.session_cmd import session_status_resolve
    if not restart:
        for flag, given in (("--tmux-session", tmux_session is not None),
                            ("--all-tmux-sessions", all_tmux_sessions),
                            ("--dry-run", dry_run)):
            if given:
                # No TSV row for either guard — `--restart` postdates the
                # audit — but `project_monitor`'s `--no-switch` row is the same
                # shape and the same answer: a flag combination the caller
                # typed, refused before either the monitor loop or the restart
                # sweep runs. exit_code=2 because the UsageError this replaces
                # exited 2, and a status that silently became 1 would change
                # what a script reading it concludes.
                raise agent_help.no_report(
                    f"{flag} only applies with --restart. Nothing ran.",
                    "Re-run adding --restart, or drop the flag",
                    exit_code=2,
                    text=f"{flag} only applies with --restart.")
    else:
        for flag, given in (("--all", show_all), ("--tree", tree),
                            ("--graph", graph),
                            ("--show-hidden", show_hidden),
                            ("--only-hidden", only_hidden),
                            ("--show-suppressed", show_suppressed)):
            if given:
                raise agent_help.no_report(
                    f"{flag} does not apply with --restart. Nothing ran.",
                    "Re-run without --restart, or drop the flag",
                    exit_code=2,
                    text=f"{flag} does not apply with --restart.")
        from endless.session_cmd import session_monitor_restart
        session_monitor_restart(tmux_session=tmux_session,
                                all_tmux_sessions=all_tmux_sessions,
                                dry_run=dry_run)
        return
    session_status_resolve(show_all=show_all, tree=tree, graph=graph,
                           monitor=True,
                           show_hidden=show_hidden, only_hidden=only_hidden,
                           show_suppressed=show_suppressed)


@session_cmd.command("list")
@click.option("--project", default=None,
              help="List one named project's sessions (usable from anywhere)")
@click.option("--all-projects", is_flag=True,
              help="List every project's sessions (default: the current project)")
@click.option("--state", default=None,
              type=session_states.StateChoice(),
              help="Filter by state")
@click.option("--sort", "sort_by", default=None,
              type=click.Choice(["id", "project", "state", "count"]),
              help="Sort by column (default: state priority)")
@click.option("--all", "show_all", is_flag=True,
              help="Include hidden, empty, and never-claimed-a-task sessions")
@click.option("--hidden", "show_hidden", is_flag=True,
              help="Show only hidden sessions")
@click.option("--empty", "show_empty", is_flag=True,
              help="Include empty/short sessions (<=2 messages)")
@output_options(agent=False)
@rowcap.limit_options
def session_list(project, all_projects, state, sort_by, show_all, show_hidden,
                 show_empty, limit, as_json, no_limit):
    """List recent sessions in the current project.

    One row per session: its id, a one-column state glyph (legend below the
    table), the task it is active on, its message count, and that task's title.
    Sessions that never claimed a task have nothing to put in those last two
    columns, so they are omitted until you pass --all.

    Scoped to the project enclosing cwd by default — sessions are machine-wide,
    and the usual question is what is happening HERE. --all-projects widens it
    (and adds a Project column); --project <name> picks another from anywhere.
    The two cannot be combined.

    --hidden/--all refer to hidden SESSIONS, and are unrelated to the per-session
    task hiding of `session hide --task`.
    """
    from endless.session_cmd import list_sessions
    list_sessions(project_name=project, all_projects=all_projects,
                  show_all=show_all,
                  show_hidden=show_hidden, show_empty=show_empty,
                  state_filter=state, sort_by=sort_by,
                  limit=limit, no_limit=no_limit, as_json=as_json)


@session_cmd.command("search")
@click.argument("query")
@click.option("--project", default=None, help="Filter by project")
@output_options(agent=False)
@rowcap.limit_options
def session_search(query, project, limit, as_json, no_limit):
    """Search across all session messages."""
    from endless.session_cmd import search_sessions
    search_sessions(query, project_name=project, limit=limit, no_limit=no_limit,
                    as_json=as_json)


@session_cmd.command("use")
@click.argument("session_ref", required=False, default=None)
def session_use(session_ref):
    """Print shell-evaluable activation for a Claude session.

    Designed for `eval "$(endless session use)"`. Emits a minimal block —
    cd to the session's worktree (if its directory exists) or cwd, plus
    ENDLESS_SESSION_ID. Then runs .endless/extensions/use.sh (if present)
    and appends its stdout. With no arg, in tmux: auto-resolves to the
    sole sibling Claude pane in the current window.

    SESSION_REF accepts an endless integer id, a Claude UUID prefix, or an
    `e-NNNN` task-id — the last resolves the live session whose active task
    is NNNN (so `esu e-1655` switches to that task's session).

    Standard env vars exported:
      ENDLESS_SESSION_ID    endless integer id

    Other session fields (harness, project root, worktree path, etc.)
    are looked up on demand via 'endless session show $ENDLESS_SESSION_ID
    --json' so they're never stale.
    """
    from endless.session_cmd import session_use_resolve
    session_use_resolve(session_ref)


# Captured, not read: esu evals it (E-1668).
session_use.stdout_is_captured = True


@session_cmd.command("forget")
def session_forget():
    """Print shell-evaluable lines that unset session-use env vars.

    Designed for `eval "$(endless session forget)"`. Inverse of
    'session use': emits one 'unset' line per env var that 'session use'
    is documented to export. Makes the current shell forget its session
    reference; the session itself is unaffected. Does not cd anywhere.

    See `endless shell-init` for the esf wrapper function.
    """
    from endless.session_cmd import session_forget_resolve
    session_forget_resolve()


# Captured, not read: esf evals it (E-1668).
session_forget.stdout_is_captured = True


@session_cmd.command("cd")
@click.argument("session_ref", required=False, default=None)
@click.option("--all", "show_all", is_flag=True,
              help="List all live Claude sessions in this project")
@click.option("--target", "target",
              type=click.Choice(["auto", "worktree", "project", "cwd"]),
              default="auto",
              help="Which path to print: auto (default; worktree else cwd), "
                   "worktree (errors if none), project (project root), cwd")
def session_cd(session_ref, show_all, target):
    """Print a path for a Claude session, for `cd $(...)` wrapping.

    With no session-ref, in tmux: auto-resolves to the sole sibling Claude
    pane in the current window. Use --all to list candidates. Provide an
    endless integer id or a Claude UUID prefix to disambiguate.

    See `endless shell-init` for esu/esp wrapper functions.
    """
    from endless.session_cmd import session_cd_resolve
    session_cd_resolve(session_ref, show_all=show_all, target=target)


# Captured, not read: shell-init captures it into $wt; esp captures it for cd (E-1668).
session_cd.stdout_is_captured = True


# E-2106: one sentence, two verbs. `session resume` and `session goto --resume`
# divide by WINDOW — current pane vs. new window — and giving up on a transcript
# is a separate choice from where the replacement session opens, so the flag is
# on both and must read identically on both.
NEW_TRANSCRIPT_HELP = (
    "give up on the target's transcript and start a FRESH Claude session on "
    "the task instead: a plain `claude` in its worktree, no `--resume`. "
    "Required once the transcript file is gone."
)


@session_cmd.command("goto")
@click.argument("target_ref", required=False, default=None)
@click.option(
    "--error-fix", "error_fix", type=int, default=None, metavar="ID",
    help="Go to the session that accepted error ID (`endless errors accept`) "
         "instead of naming a target.",
)
@click.option("--background", is_flag=True, hidden=True,
              help="With --resume: open the window without focusing it (the "
                   "fault-triage job's resume).")
@click.option("--target-session", "target_session", default=None, hidden=True,
              help="With --background: the task-session server session the "
                   "window opens in (default: its tasks session).")
@click.option("--prompt-file", "prompt_file", default=None, hidden=True,
              type=click.Path(exists=True, dir_okay=False),
              help="With --resume: the resumed session's first prompt.")
@click.option(
    "--resume", is_flag=True,
    help="If the target isn't live, resume it in a NEW window of Endless's "
         "task-session server and focus it, instead of erroring. No-op when "
         "the target is already live; refused when it is running in a pane "
         "goto cannot reach.",
)
@click.option(
    "--revisit", is_flag=True,
    help="With --resume, on a confirmed/assumed/completed target: flip the "
         "task to `revisit` and open the session to continue work.",
)
@click.option(
    "--no-revisit", "no_revisit", is_flag=True,
    help="With --resume, on a confirmed/assumed/completed target: open the "
         "session to read it back; leave the task's status alone.",
)
@click.option(
    "--new-transcript", "new_transcript", is_flag=True,
    help="With --resume, " + NEW_TRANSCRIPT_HELP,
)
def session_goto(target_ref, error_fix, background, target_session, prompt_file,
                 resume, revisit, no_revisit, new_transcript):
    """Switch tmux focus to a task's or session's pane, with a back-stack.

    <target_ref> is a task id (E-NNNN or NNNN) or a session id (ES-NNNN, a bare
    integer, or a Claude UUID prefix). A task id resolves to the
    most-recently-active live session working it. Prefer ES-NNNN — the form
    `task show` prints under Created:/Sessions: — since a bare integer that
    matches both a session and a task is rejected as ambiguous.

    Every session pane is on Endless's task-session server, and goto reaches
    that server from wherever it is typed. In a pane there, your client
    switches and the current pane is pushed onto a per-client back-stack so
    `endless session back` returns here. From the console server, another
    tmux or a plain shell, the target's window is selected on that server:
    the terminal attached there shows it, or you are told how to attach one.
    Requires Endless to be running (`endless start`).

    With --resume, a target that has no live pane is relaunched in a new
    window of that server and focused (instead of erroring) — unlike `session
    resume`, which clobbers the current pane. A target that is nonetheless
    running — under a `claude --resume` process, or in a pane on some other
    tmux server — is refused rather than relaunched.

    Resuming settled work (confirmed/assumed/completed) requires saying which
    you mean: --revisit reopens the task and continues; --no-revisit reads the
    session back without touching its status.

    A target whose Claude transcript file is gone is refused rather than
    launched into a window that dies on the spot; --new-transcript is the route
    on from there.

    --error-fix ID goes to the session that accepted error ID — the one fixing
    it — in place of a target.
    """
    from endless.session_cmd import session_goto as run_goto
    if (target_ref is None) == (error_fix is None):
        raise agent_help.no_report(
            "session goto takes a target or --error-fix <id>, exactly one.",
            "Retry naming either a target (ES-N, E-N) or --error-fix <id>",
            exit_code=2,
        )
    if error_fix is not None:
        from endless.jobs_cmd import errors_fixer
        target_ref = errors_fixer(error_fix)
    run_goto(target_ref, resume=resume, revisit=revisit,
             no_revisit=no_revisit, new_transcript=new_transcript,
             background=background, target_session=target_session,
             prompt_file=prompt_file)


@session_cmd.command("resume")
@click.argument("ref", required=False)
@click.option(
    "--tmux-session", "tmux_session", metavar="NAME", default=None,
    help="Instead of REF, resume EVERY window of tmux session NAME that is "
         "named for a task (E-NNNN, optionally `*`-marked): after a tmux "
         "crash, one command brings back each window's Claude session.",
)
@click.option(
    "--all-tmux-sessions", "all_tmux_sessions", is_flag=True,
    help="Like --tmux-session, for the windows of every tmux session.",
)
@click.option(
    "--review", is_flag=False, flag_value=".landed", default=None,
    metavar="[REF]",
    help="Recover a worktree dropped after landing as a DETACHED, read-mostly "
         "inspection tree (no status change). Bare, rebuilds at the latest "
         "landing (`.landed`); pass =<sha-or-branch> to override the base.",
)
@click.option(
    "--reopen", is_flag=False, flag_value=".landed", default=None,
    metavar="[REF]",
    help="Recover a dropped worktree on a WORKING BRANCH to continue work "
         "(reuses the task branch, else forks off the base). A done/rejected "
         "task flips to `revisit`. Bare uses `.landed`; =<ref> overrides.",
)
@click.option(
    "--dry-run", is_flag=True,
    help="Resolve (and create) everything the resume needs, then decline the "
         "`claude --resume` launch and print the resolved target as JSON.",
)
@click.option(
    # E-1918 renamed this to --dry-run once it worked on every path: it is no
    # longer printing a *recovery* decision, it is declining to act, which is
    # what --dry-run already means elsewhere in this CLI. The old
    # spelling keeps working for muscle memory and E-1801's verify script;
    # hidden so only one name is advertised.
    "--print-decision", is_flag=True, hidden=True,
)
@click.option(
    "--force", is_flag=True,
    help="Replace this pane even though the session in it is working a task. "
         "Required whenever that is the case — the exec destroys it.",
)
@click.option(
    "--new-transcript", "new_transcript", is_flag=True,
    help=NEW_TRANSCRIPT_HELP[0].upper() + NEW_TRANSCRIPT_HELP[1:],
)
@click.option(
    "--rebind", is_flag=True,
    help="Resume into this window even though its `@endless_task_id` names a "
         "DIFFERENT task, rewriting that window option to the resumed target. "
         "Rewrites the window only — never the session's own task binding.",
)
@click.option(
    "--no-sibling-panes", "no_sibling_panes", is_flag=True,
    help="Resume into this window even though it holds panes besides this one, "
         "and lay the window out over them. For a window a tmux crash restored "
         "full of dead shells — not one whose panes you arranged.",
)
@click.option(
    "--new-window", "new_window", is_flag=True,
    help="Open the resume in a NEW window of Endless's task-session server "
         "and focus it, as `session goto REF --resume` does, instead of "
         "taking over this pane. The way to resume from a pane that is not on "
         "that server.",
)
def session_resume(ref, tmux_session, all_tmux_sessions, review, reopen,
                   dry_run, print_decision, force, new_transcript, rebind,
                   no_sibling_panes, new_window):
    """Relaunch a lost Claude session in the CURRENT tmux pane — or, with
    --tmux-session NAME / --all-tmux-sessions, in every restored task window.

    REF is a task id (E-NNNN, as shown on the tmux tab), a session id
    (ES-NNNN, or a bare integer), or a Claude UUID prefix. A task id resolves
    to that task's most-recent resumable session; ES-NNNN names the session id
    space explicitly and never falls back to a task lookup. cd's to the task's
    worktree, then execs `claude --resume <uuid>` so the resumed session takes
    over this pane.

    Unlike `session goto`, this includes ended sessions — recovering the
    sessions orphaned when tmux crashes is exactly what it is for.

    A session that never claimed a task gets a container task and worktree
    created for it, so it has somewhere to be resumed into.

    When the worktree was dropped after landing, `--review`/`--reopen` rebuild
    it from the surviving transcript so no git ref need be typed.

    The pane must be on Endless's task-session server, where every Claude
    Endless runs. Anywhere else the resume is refused, and the two routes that
    open the session there are named: `session goto REF --resume`, or
    --new-window, which opens the resume in a new window of that server and
    focuses it just as goto --resume does.

    This replaces the pane it runs in. When that pane already holds a session
    working a task, it refuses without --force and points at
    `session goto <ref> --resume`, which opens a new window instead. It also
    refuses a window holding more than one pane, since it lays the window out
    around the pane it takes over, and a window whose `@endless_task_id` claims
    a different task than the target.

    After a tmux crash, tmux-resurrect restores a window's name, layout and
    panes but not its `@endless_*` options, so the last two refusals both fire
    on a restored window. --rebind and --no-sibling-panes waive one each:

        endless session resume E-NNNN --rebind --no-sibling-panes

    A target whose Claude transcript file is gone is refused before anything is
    launched — the file may still be recoverable from a backup, and that window
    closes quietly. --new-transcript is the deliberate give-up route.

    To recover a whole restored tmux session at once:

        endless session resume --tmux-session NAME [--dry-run]

    Each window named for a task is reduced to one pane at a shell prompt (the
    one in the task's worktree when there is one) and `session resume E-NNNN
    --rebind` is typed into it, so any failure prints in that window. Windows
    already running Claude, or not named for a task, are skipped. A task whose
    worktree was dropped after landing is resumed with --review. Focus stays
    where you ran the command; a summary lists what was done.
    """
    if tmux_session is not None or all_tmux_sessions:
        from endless.session_cmd import resume_tmux_windows
        resume_tmux_windows(
            ref, tmux_session, all_tmux_sessions,
            dry_run=dry_run or print_decision,
            other_flags={
                "--review": review is not None, "--reopen": reopen is not None,
                "--force": force, "--new-transcript": new_transcript,
                "--rebind": rebind, "--no-sibling-panes": no_sibling_panes,
                "--new-window": new_window,
            },
        )
        return
    if ref is None:
        # No TSV row (the tmux-session sweep postdates the audit). NO-REPORT
        # usage: the command names three ways to say what to resume and was
        # given none, which is the invocation to fix, not a question about
        # which session the user meant — REF is the form the caller already had
        # in hand if it knew of one. exit_code=2 preserves the UsageError's.
        raise agent_help.no_report(
            "session resume was given neither a REF nor a tmux-session flag. "
            "Nothing was resumed.",
            "Retry with the REF, or with --tmux-session NAME / "
            "--all-tmux-sessions",
            exit_code=2,
            text="give REF, or --tmux-session NAME / --all-tmux-sessions to "
                 "resume every task window of a tmux session.")
    from endless.session_cmd import resume_session
    resume_session(ref, review=review, reopen=reopen,
                   dry_run=dry_run or print_decision, force=force,
                   new_transcript=new_transcript, rebind=rebind,
                   no_sibling_panes=no_sibling_panes, new_window=new_window)


@session_cmd.command("end")
@click.argument("ref")
@click.option(
    "--force", is_flag=True,
    help="End it even though it had activity in the last 10 minutes.",
)
@click.option(
    "--yes", "-y", is_flag=True,
    help="Skip the y/N confirmation. Required when there is no terminal.",
)
def session_end(ref, force, yes):
    """End a session that is not live — a ghost still holding its task.

    REF resolves as `session resume` resolves it: E-NNNN, ES-NNNN, a bare
    integer, or a Claude UUID prefix.

    A session whose tmux server cannot be reached reads `unknown`, so nothing
    can relaunch it. This ends it, so `session goto E-NNNN --resume` can
    reopen it in a new window. Its task is still continued only from it.
    Refuses a session that reads live, and one with activity in the last 10
    minutes unless --force. Shows the session's task, last activity and
    liveness and asks y/N; --yes skips the prompt.

    Ending keeps the transcript. To undo it, run `endless session resume
    ES-NNNN`.
    """
    from endless.session_cmd import end_session
    end_session(ref, force=force, yes=yes)


@session_cmd.command("back")
def session_back():
    """Return to the previous session, browser-style (see `session goto`).

    Pops the per-client back-stack and switches tmux focus there, skipping
    panes/sessions that have since closed. With an empty stack, returns to the
    spawning session if this one was spawned. Reaches Endless's task-session
    server as `goto` does, from wherever it is typed; requires Endless to be
    running.
    """
    from endless.session_cmd import session_back as run_back
    run_back()


@session_cmd.command("id")
def session_id():
    """Print the current Endless session's integer id to stdout.

    Designed for shell substitution: `ENDLESS_SESSION_ID="$(endless session id)"`.
    Resolves via the same 3-layer logic as cli/hook event attribution:
    ENDLESS_SESSION_ID env var, TMUX_PANE companion match, or a single
    sibling Claude pane in the current tmux window. On ambiguity or no
    match, exits non-zero with a diagnostic on stderr (stdout stays empty).
    """
    from endless.session_cmd import session_id_resolve
    session_id_resolve()


# Captured, not read: $(endless session id) (E-1668).
session_id.stdout_is_captured = True


# --task turns `session hide`/`session unhide` from a SESSION verb into a
# per-session TASK verb (E-1914). The flag is the discriminator and the no-flag
# path is untouched: bare `session hide <id>...` still hides whole sessions from
# `session list`, exactly as before. The two senses of "hidden" never mix — one
# suppresses a session from a list of sessions, the other suppresses a task row
# from one session's own status view.
_HIDE_TASK_OPTION = click.option(
    "--task", "task_refs", multiple=True, metavar="TASK-ID",
    help="Hide/unhide these tasks (E-NNN, repeatable) for ONE session's "
         "`session status` view instead of hiding whole sessions.",
)


@session_cmd.command("hide")
@click.argument("session_ids", nargs=-1)
@_HIDE_TASK_OPTION
def session_hide(session_ids, task_refs):
    """Hide sessions from `session list`, or tasks from one session's status.

    Without --task: hides each named SESSION from `session list` (unchanged).

    With --task: hides those TASKS from the status/monitor view of a single
    session — the one named as the optional positional argument, else the current
    one. Display-scoped: no other session's view moves, `task next` and blocking
    are unaffected, and the task itself is untouched. A hide never expires on its
    own; only `session unhide --task` reverses it. Re-hiding is a no-op.
    """
    if task_refs:
        if len(session_ids) > 1:
            raise agent_help.no_report(
                "--task hides tasks for ONE session; name at most one session "
                f"(got {len(session_ids)}). Nothing changed.",
                "Re-run naming at most one session",
                text=("--task hides tasks for ONE session; name at most one "
                      f"session (got {len(session_ids)})."))
        from endless.session_cmd import hide_session_tasks
        hide_session_tasks(session_ids[0] if session_ids else None,
                           list(task_refs))
        return
    if not session_ids:
        raise agent_help.no_report(
            "Name at least one session to hide. Nothing changed.",
            "Re-run naming a session id, or with --task <id> to hide tasks "
            "from a session's status view",
            text=("Name at least one session to hide, or pass --task <id> to hide "
                  "tasks from a session's status view."))
    from endless.session_cmd import hide_sessions
    hide_sessions(list(session_ids))


@session_cmd.command("unhide")
@click.argument("session_ids", nargs=-1)
@_HIDE_TASK_OPTION
def session_unhide(session_ids, task_refs):
    """Unhide sessions, or restore tasks hidden from one session's status.

    Mirrors `session hide`: without --task it unhides whole SESSIONS; with
    --task it restores those task rows to one session's status view.
    `session status --only-hidden` lists what is currently hidden, so you can
    find the ids without having recorded them. Unhiding twice is a no-op.
    """
    if task_refs:
        if len(session_ids) > 1:
            raise agent_help.no_report(
                "--task unhides tasks for ONE session; name at most one session "
                f"(got {len(session_ids)}). Nothing changed.",
                "Re-run naming at most one session",
                text=("--task unhides tasks for ONE session; name at most one "
                      f"session (got {len(session_ids)})."))
        from endless.session_cmd import hide_session_tasks
        hide_session_tasks(session_ids[0] if session_ids else None,
                           list(task_refs), unhide=True)
        return
    if not session_ids:
        raise agent_help.no_report(
            "Name at least one session to unhide. Nothing changed.",
            "Re-run naming a session id, or with --task <id> to restore tasks "
            "to a session's status view",
            text=("Name at least one session to unhide, or pass --task <id> to "
                  "restore tasks to a session's status view."))
    from endless.session_cmd import unhide_sessions
    unhide_sessions(list(session_ids))


@session_cmd.group("snapshot")
def session_snapshot_cmd():
    """Record and query session status snapshots.

    The verb is `snapshot` (renamed from `session status`) so that
    `session status` names the live work-state view. The recorded artifact is
    still a session-status snapshot; only the command word changed.
    """
    pass


@session_snapshot_cmd.command("add")
@click.argument("input_file", required=False,
                type=click.Path(exists=True, dir_okay=False))
@click.option("--session", "session_id_override", type=int, default=None,
              metavar="N",
              help="Record it for session ES-N instead of the session "
                   "running this.")
def session_snapshot_add(input_file, session_id_override):
    """Record a session status snapshot from XML on stdin or a file path.

    Reads XML matching the <session-status>/<task>/<decision>/<commit>/
    <entry> schema, validates strictly, and emits a
    session_status.recorded event. The Go-side handler dedups against
    the latest row for this session and renders markdown for chat.

    Example:

      \b
      endless session snapshot add <<'EOF'
      <session-status>
        <headline>E-101 v1 landed.</headline>
        <resolved>
          <task id="E-101" status="unverified">CLI + Go handler + tests</task>
        </resolved>
      </session-status>
      EOF
    """
    from endless.session_status_cmd import session_status_add as impl
    impl(input_file, session_id_override)


_TOUCH_HELP = """Put tasks on this session's `session status` list without changing them.

    A command for you, the user, at your own shell pane beside the session:
    you want a task on screen while the session works, and it has no reason to
    edit it. The task itself is untouched — no field is written, and no other
    session holding it is notified. All that is recorded is a `session_tasks`
    row at relation `touched`, so the task shows up in `session status` and
    under `task show`'s "Sessions:".

    Upgrade-only: a task this session filed, edited or read is strengthened to
    `touched`, which ranks above those in `session status`; the task this
    session claimed or bound stays as it is (reported, not an error). Unknown
    ids fail the whole call.

    `endless touch` and `endless session task add` are aliases.

    Example:

      \b
      endless session touch E-100 E-101
    """


@session_cmd.group("task")
def session_task_cmd():
    """Correct which tasks this session's list holds.

    `session_tasks` capture is otherwise automatic: the event executors record
    a row for every task a session claims, files or edits, classified by how it
    entered scope (claimed / bound / filed / revisited). `remove` covers what
    automation gets wrong — a capture that should not have happened. `add` is
    an alias of `session touch`, which puts a task on the list without
    changing it.

    Note the group is `session task <verb>` (it acts on a TASK within the
    session), not `session <verb>`, which acts on sessions themselves.
    """
    pass


_SESSION_ID_OPTION = click.option(
    "--session", "session_id_override", type=int, default=None, metavar="N",
    help="Act on session ES-N's list instead of the session running this.",
)


@session_task_cmd.command("add", help=_TOUCH_HELP)
@click.argument("task_refs", nargs=-1, metavar="TASK-ID...")
@_SESSION_ID_OPTION
def session_task_add(task_refs, session_id_override):
    from endless.session_task_cmd import session_task_add as impl
    impl(task_refs, session_id_override)


@session_task_cmd.command("delete")
@click.argument("task_refs", nargs=-1, metavar="TASK-ID...")
@_SESSION_ID_OPTION
def session_task_delete(task_refs, session_id_override):
    """Drop tasks from this session's list entirely.

    For a capture that should not have happened. This DELETES the association
    — the touch and its relation — so `task show`'s "Sessions:" stops
    reporting it, and any hide on the same pair is cleared with it. It is
    "delete", not "remove", because the row really is gone: a task is removed
    and its row retained, a session's membership row is deleted outright.

    Not the same as `session hide --task`, which suppresses a row from this
    session's listing but KEEPS the association: hide is for a capture that is
    real but noisy, delete is for one that was simply wrong. There is no undo
    beyond touching the task again.

    Refused on this session's own claimed or bound task: ownership cannot be
    dropped. Use `session hide --task` to keep it off the listing instead.
    Naming a task this session never touched is a reported no-op, not an error.

    Example:

      \b
      endless session task delete E-100
    """
    from endless.session_task_cmd import session_task_delete as impl
    impl(task_refs, session_id_override)


@session_cmd.command("turn")
@click.argument("target", required=False, default=None)
@click.option("--session", "session_ref", default=None,
              help="Read this session (ES-NNN / id / UUID prefix) instead of "
                   "the sibling Claude pane in this tmux window.")
@click.option("-p", "--paged", is_flag=True, help="Page the output through less.")
def session_turn(target, session_ref, paged):
    """Print a session's RAW draft for a turn — what it wrote before minimizing.

    TARGET counts TURNS BACK, 0-based: no argument (or `0`) is the most recent
    turn, `3` is three turns back. There is no diff and no column layout — keep
    the minimized reply in the adjacent pane and compare by eye.

    TARGET may instead be `A` or `B`, which prints that option of the most
    recent paired minimization in full, rendered.

    By default this reads the sibling Claude pane in your tmux window, because
    the point is to review somebody else's reply. Pass --session to name one.

    Examples:

      \b
      endless session turn            # the raw draft behind the last reply
      endless session turn 3          # three turns back
      endless session turn B -p       # option B in full, paged
    """
    from endless.session_turn_cmd import session_turn as impl
    impl(target, session_ref, paged)


# `session touch` is the name (E-2291): it acts on a session's list, so it sits
# under `session`. `touch` (E-2173's top-level name) and `session task add`
# stay as aliases, because both are already in hands and scripts.
@session_cmd.command("touch", help=_TOUCH_HELP)
@click.argument("task_refs", nargs=-1, metavar="TASK-ID...")
@_SESSION_ID_OPTION
def session_touch(task_refs, session_id_override):
    from endless.session_task_cmd import touch as impl
    impl(task_refs, session_id_override)


@main.command("touch", help=_TOUCH_HELP)
@click.argument("task_refs", nargs=-1, metavar="TASK-ID...")
@_SESSION_ID_OPTION
def touch(task_refs, session_id_override):
    from endless.session_task_cmd import touch as impl
    impl(task_refs, session_id_override)


_CORRECT_HELP = """Correct, or annotate, anything the ledger tracks — a user-only command.

Each TARGET below is one table the ledger writes, or (conversation, message,
project_next) an entity type with no table that takes annotations only. Under
a target: `update KEY --set COL=VALUE ...`, `insert --set COL=VALUE ...`,
`delete KEY` and `annotate KEY`, each with --reason required. KEY is the
row's key: its id (E-101, ED-12, EQ-7 and ES-3 are accepted), or a composite
key joined by ':' (a plan item is TASK:SEQ, e.g. E-101:P3).

Each run writes a ledger.row_changed entry (the change) and a ledger.corrected
entry (the reason, the before values, whether gates were skipped), adjacent in
one ledger commit. Gates — the task transition table, plan-item approval, the
status and phase vocabularies — refuse by default; --skip-gates bypasses them
and is recorded. The column list, foreign keys and parent cycles hold either
way. See `endless guide appendix-a` for each target's columns.
"""

_CORRECT_OP_HELP = {
    "update": "Update a row: --set COL=VALUE per column (NULL is SQL NULL). "
              "A --set that changes nothing is refused.",
    "insert": "Insert a row: --set COL=VALUE per column; the listed columns plus "
              "any the table requires. An id is allocated.",
    "delete": "Delete a row, refused while other rows refer to it. A table that "
              "keeps removed rows (tasks, decisions) marks the row removed = 1 "
              "instead, so its id is never minted again.",
    "annotate": "Record an annotation: a correction entry with the reason and no "
                "change.",
}


@main.group("correct", help=_CORRECT_HELP)
def correct_group():
    pass


def _correct_subcommand(target: str, op: str) -> click.Command:
    """One `endless correct <target> <op>` command. Built, not written out,
    because the shape is the same for every target; only the names differ."""
    from endless import correct_cmd

    takes_key = op != "insert"
    takes_pairs = op in ("update", "insert")
    takes_gates = op in ("update", "insert", "delete")

    def callback(**kw):
        correct_cmd.correct(target, op, kw.get("key"), kw.get("pairs", ()),
                            kw["reason"], kw.get("skip_gates", False), kw["project"])

    params: list[click.Parameter] = []
    if takes_key:
        params.append(click.Argument(["key"]))
    if takes_pairs:
        params.append(click.Option(["--set", "pairs"], multiple=True, metavar="COL=VALUE",
                                   required=True, help="A column and its value (repeatable)"))
    params.append(click.Option(["--reason"], required=True,
                               help="Why the correction is made; recorded on the entry"))
    if takes_gates:
        params.append(click.Option(["--skip-gates"], is_flag=True,
                                   help="Bypass the lifecycle and vocabulary gates; recorded on the entry"))
    params.append(click.Option(["--project"], default=None,
                               help="Project name (default: the project at cwd)"))
    return click.Command(op, callback=callback, params=params,
                         help=f"{_CORRECT_OP_HELP[op]} Target: {target}.")


def _build_correct_groups() -> None:
    from endless import correct_cmd

    for target in correct_cmd.TARGETS:
        annotation_only = target in correct_cmd.ANNOTATION_ONLY
        summary = (f"Annotate a {target} (no table; annotations only)."
                   if annotation_only else f"Correct a {target} row.")
        group = click.Group(target, help=summary)
        for op in correct_cmd.OPS:
            if annotation_only and op != "annotate":
                continue
            group.add_command(_correct_subcommand(target, op))
        correct_group.add_command(group)


_build_correct_groups()


@main.group("minimizer")
def minimizer_cmd():
    """Inspect and control the instruction the minimizer edits replies with.

    `endless task report` shortens an agent's reply before you read it. To do
    that it calls a model and hands it two things: the agent's full draft, and
    an INSTRUCTION saying what to cut. That instruction lives in your database,
    not in a file, and Endless keeps trying to improve it.

    A background job runs every ten minutes. It scores shortenings that already
    happened. Less often it asks a model to write a NEW instruction, tries it
    against the one in use over drafts already stored, and switches to the new
    one if it did better. None of that needs you.

    \b
    Two words the output uses:
      variant   one instruction, stored with the settings that go with it
      champion  the variant currently in use
    \b

    Whether any of it runs is a per-project switch, `minimizer` in
    `.endless/config.json`. Its resolved value here is printed below.

    These commands are for seeing what the job decided, and for overruling it.
    """
    pass


# The description above is faithful whether or not the loop is switched on here,
# which is exactly the problem: a reader on a project that turned it off gets an
# accurate account of machinery that is not running, with nothing on the page
# saying so (E-2030). The setting block supplies that.
minimizer_cmd.governing_setting = help_settings.MINIMIZER


@minimizer_cmd.command("status")
def minimizer_status():
    """Show which instruction is in use, and how well it is doing.

    Reports the variant in use per task type, how often you are shown two
    versions of a reply to choose between, how often the scoring model predicted
    your reaction correctly, and how much text is being cut at each draft size.
    """
    from endless.minimizer_cmd import status
    status()


@minimizer_cmd.command("run")
@click.option("--limit", default=8, type=int, show_default=True,
              help="Maximum turns to judge this tick.")
def minimizer_run(limit):
    """One loop tick: judge what is unjudged, then replay a round if one is due.

    This is what the background job fires. Running it by hand is safe and
    idempotent — the judge writes one row per turn under a unique constraint,
    and the round claims its window through a persisted timestamp.
    """
    from endless.minimizer_cmd import run
    run(limit)


@minimizer_cmd.command("judge")
@click.option("--limit", default=8, type=int, show_default=True,
              help="Maximum turns to judge.")
def minimizer_judge_cmd(limit):
    """Score unjudged turns and close out predictions the user has answered."""
    from endless.minimizer_cmd import judge
    judge(limit)


@minimizer_cmd.command("optimize")
@click.option("--task-type", default=None,
              help="Task-type bucket to run the round for (default: untyped).")
def minimizer_optimize(task_type):
    """Run one paired-replay round now instead of waiting for the tick."""
    from endless.minimizer_cmd import optimize
    optimize(task_type)


@minimizer_cmd.command("variants")
@click.option("--task-type", default=None, help="Only this task-type bucket.")
@click.option("--limit", default=20, type=int, show_default=True)
def minimizer_variants(task_type, limit):
    """List prompt variants with their lineage; `*` marks the champion."""
    from endless.minimizer_cmd import variants
    variants(task_type, limit)


@minimizer_cmd.command("show")
@click.argument("variant_hash")
def minimizer_show(variant_hash):
    """Print one variant in full — prompt, fetch policy and bypass threshold."""
    from endless.minimizer_cmd import show
    show(variant_hash)


@minimizer_cmd.command("reseed")
@click.option("--task-type", default=None,
              help="Task-type bucket to reseed (default: untyped).")
def minimizer_reseed(task_type):
    """Start over from the prompt Endless ships, throwing away the tuned one.

    The minimizer does not read its prompt from a file. Whichever version is in
    use is stored in your database. Four things change it:

    \b
      - THE LOOP promoting a prompt it wrote itself, once that prompt has beaten
        the current one over a frozen set of your past replies. This is the
        usual way and it happens in the background; `endless minimizer status`
        lists the recent ones.
      - `endless minimizer rollback` — back to the one before.
      - this command — back to the one Endless ships.
      - a fresh install, which starts from the shipped one.
    \b

    Upgrading Endless is not on that list. A new shipped prompt is only what a
    brand-new install begins with; yours keeps running whatever your database
    says.

    That is what you want while the shipped prompt is merely being improved on.
    It is not what you want when the shipped prompt was BROKEN and has been
    fixed, because every prompt the loop wrote was derived from the broken one
    and carries the same fault. This command is how you take the fix.

    It is deliberately manual: it discards everything the loop learned, which is
    too much to lose on the strength of an upgrade. `endless minimizer status`
    tells you when your prompt differs from the shipped one.
    """
    from endless.minimizer_cmd import reseed
    reseed(task_type)


@minimizer_cmd.command("rollback")
@click.option("--task-type", default=None,
              help="Task-type bucket to roll back (default: untyped).")
def minimizer_rollback(task_type):
    """Point a champion back at its parent — how an auto-promotion is undone.

    Rollback is a pointer move, which is what makes promoting without asking you
    safe rather than reckless: nothing was rewritten, so nothing has to be
    reconstructed.
    """
    from endless.minimizer_cmd import rollback
    rollback(task_type)


@main.group("task")
def task_cmd():
    """Manage project tasks."""
    pass


@task_cmd.command("list")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--all", "show_all", is_flag=True,
              help="Include confirmed items")
@click.option("--status", default=None,
              type=MultiChoice(TASK_STATUSES),
              help="Filter by status (comma-separated, e.g. unplanned,ready)")
@click.option("--phase", default=None,
              type=click.Choice(["urgent", "now", "next", "later", "maybe"]),
              help="Filter by phase")
@click.option("--complexity", default=None, type=ratings.CHOICES,
              help="Filter by complexity rating (low/medium/high, or none for unrated)")
@click.option("--risk", default=None, type=ratings.CHOICES,
              help="Filter by risk rating (low/medium/high, or none for unrated)")
@click.option("--parent", "parent_id", default=None,
              help="Filter to children of this task (e.g. E-101), or 'none' for root tasks")
@click.option("--related-to", "--relates-to", "related_to_id", type=TASK_ID, default=None,
              help="Filter to tasks related to this task ID")
@click.option("--rel-type", "rel_type", default=None,
              help="Narrow --related-to by relation type (blocks, implements, informs, ...)")
@click.option("--sort", default=None,
              type=click.Choice(["id", "status", "phase", "complexity", "risk", "created", "title"]),
              help="Sort by column (default: id)")
@click.option("--removed", "removed_only", is_flag=True,
              help="List REMOVED tasks instead of live ones")
@click.option("--delivery", default=None, type=MultiChoice(DELIVERY_SLUGS),
              help="Filter by resolved delivery (comma-separated, e.g. pr,upstream)")
@output_options()
@rowcap.limit_options
def task_list(project, show_all, status, phase, complexity, risk, parent_id, related_to_id, rel_type,
              sort, removed_only, delivery, agent, as_json, limit, no_limit):
    """List tasks for a project.

    Stops at --limit rows and says how many it left out; --no-limit renders
    every one. --json is uncapped unless you ask for a limit.
    """
    from endless.task_cmd import show_plan, parse_parent_filter
    from endless.unlanded import reconcile_quietly
    parent_val = parse_parent_filter(parent_id) if parent_id else None
    reconcile_quietly()
    show_plan(project_name=project, show_all=show_all,
              status_filter=status, phase_filter=phase,
              complexity_filter=ratings.normalize(complexity),
              risk_filter=ratings.normalize(risk), parent_id=parent_val,
              related_to_id=related_to_id, rel_type=rel_type,
              sort_by=sort, removed_only=removed_only, agent=agent, as_json=as_json,
              limit=limit, no_limit=no_limit, delivery_filter=delivery)


@task_cmd.command("show")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--no-description", is_flag=True,
              help="Hide description")
@click.option("--justification", "show_justification", is_flag=True,
              help="Show the justification field — why a research or brainstorm "
                   "task cannot be inline (renders directly after the description)")
@click.option("--context", "show_context", is_flag=True,
              help="Show the context field — why the task exists (renders "
                   "directly after the description)")
@click.option("--analysis", "show_analysis", is_flag=True,
              help="Show analysis field")
@retired_option("--text", "--plan", is_flag=True)
@click.option("--plan", "show_plan_field", is_flag=True,
              help="Show plan field")
@click.option("--children", "show_children", is_flag=True,
              help="Show direct children")
@click.option("--outcome", "show_outcome", is_flag=True,
              help="Show the full outcome field (hidden by default; a "
                   "char-count placeholder shows otherwise)")
@click.option("--reason", "show_reason", is_flag=True,
              help="Show the full reason field — why the task ended")
@click.option("--notes", "show_notes", is_flag=True,
              help="Show the full notes field")
@click.option("--all-fields", "all_fields", is_flag=True,
              help="Show every content section (description, justification, context, "
                   "analysis, plan, outcome, reason, notes, children)")
@click.option("--brief", "brief", is_flag=False, flag_value=str(BRIEF_CHARS),
              default=None, type=BRIEF_LEN, metavar="[N]",
              help=f"Preview every long field instead of its full body, cut to "
                   f"N characters (default {BRIEF_CHARS}) with a trailing '…'. "
                   f"Applies to human, --agent and --json alike, and wins over "
                   f"the display flags: --all-fields --brief yields previews. "
                   f"Write --brief=N, or put a bare --brief after the task id.")
@output_options()
@click.option("-p", "--paged", is_flag=True,
              help="Page colorized output through less (wheel-scrollable)")
@click.option("--no-color", is_flag=True,
              help="Disable ANSI color even on a TTY")
def task_show(item_ids, no_description, show_justification, show_context, show_analysis, show_plan_field,
              show_children, show_outcome, show_reason, show_notes, all_fields,
              brief, agent, as_json, paged, no_color):
    """Show detail for one or more tasks."""
    from endless.task_cmd import detail_item
    show_content = _shown_content(
        all_fields, justification=show_justification, context=show_context,
        analysis=show_analysis, plan=show_plan_field,
        outcome=show_outcome, reason=show_reason, notes=show_notes)
    from endless.unlanded import reconcile_quietly
    if all_fields:
        show_children = True
    for item_id in item_ids:
        reconcile_quietly(item_id)
        detail_item(item_id, show_description=not no_description,
                    show_content=show_content, show_children=show_children,
                    agent=agent, as_json=as_json, paged=paged, no_color=no_color,
                    brief=brief)


def _shown_content(all_fields: bool, **flags: bool) -> frozenset[str]:
    """The content names a `show` command renders in full (E-1531).

    Each content name has a display flag spelled with its own token (`--plan`,
    `--reason`), and `--all-fields` shows every name the vocabulary declares —
    including one added after these flags were written.
    """
    if all_fields:
        from endless import content_names
        return frozenset(content_names.slugs())
    return frozenset(name for name, on in flags.items() if on)


task_cmd.add_command(task_show, name="detail")


@task_cmd.group("next", invoke_without_command=True)
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--all", "show_all", is_flag=True,
              help="Show tasks from all projects")
@output_options()
@click.option("--complexity", default=None, type=ratings.CHOICES,
              help="Filter by complexity rating (low/medium/high, or none for unrated)")
@click.option("--risk", default=None, type=ratings.CHOICES,
              help="Filter by risk rating (low/medium/high, or none for unrated)")
@click.option("--phase", default=None,
              type=click.Choice(["urgent", "now", "next", "later", "maybe"]),
              help="Filter by phase")
@click.option("--parent", "parent_id", default=None,
              help="Filter to children of this task (e.g. E-101), or 'none' for root tasks")
@rowcap.limit_options
@click.pass_context
def task_next(ctx, project, show_all, limit, agent, as_json, complexity, risk, phase, parent_id,
              no_limit):
    """Show top actionable tasks, ranked by priority."""
    # Still a group, with no subcommands since E-2142 retired `revise`: the
    # shape is what reserves room for a future `move`/`briefing`, and collapsing
    # it to a plain command would change nothing a user can see today while
    # having to be undone to add one.
    if ctx.invoked_subcommand is not None:
        return
    from endless.task_cmd import next_tasks, parse_parent_filter
    from endless.unlanded import reconcile_quietly
    parent_val = parse_parent_filter(parent_id) if parent_id else None
    reconcile_quietly()
    next_tasks(project_name=project, show_all=show_all,
               limit=limit, no_limit=no_limit, agent=agent, as_json=as_json,
               complexity=ratings.normalize(complexity),
               risk=ratings.normalize(risk), phase_filter=phase,
               parent_id=parent_val)


@task_cmd.command("active")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--all", "show_all", is_flag=True,
              help="Show tasks from all projects")
@output_options()
@click.option("--parent", "parent_id", default=None,
              help="Filter to children of this task (e.g. E-101), or 'none' for root tasks")
def task_active(project, show_all, agent, as_json, parent_id):
    """Show underway, unverified, unlanded and unreviewed tasks."""
    from endless.task_cmd import active_tasks, parse_parent_filter
    from endless.unlanded import reconcile_quietly
    parent_val = parse_parent_filter(parent_id) if parent_id else None
    reconcile_quietly()
    active_tasks(project_name=project, show_all=show_all,
                 agent=agent, as_json=as_json, parent_id=parent_val)


@task_cmd.command("id")
@click.option("--pane", default=None,
              help="Resolve for this tmux pane instead of $TMUX_PANE.")
@click.pass_context
def task_id_cmd(ctx, pane):
    """Print the task this session is on — one bare `E-NNNN` line.

    Reads the same database binding the tmux status row shows, so it
    answers "which task am I on?" for a shell, a recipe, or an agent
    without anyone having to remember:

        endless task show "$(endless task id)"

    Exits 1 with a diagnostic on stderr — never on stdout — when the
    session holds no task, so `endless task id || ...` scripts cleanly.
    The binding is keyed by the tmux pane the session runs in; outside
    tmux there is nothing to resolve.

    `endless tmux task` is an alias for this command.
    """
    from endless.tmux_cmd import run_active_id
    run_active_id(pane, ctx.command_path)


# Captured, not read: $(endless task id) (E-1668).
task_id_cmd.stdout_is_captured = True


@task_cmd.command("recent")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--all", "show_all", is_flag=True,
              help="Show tasks from all projects")
@output_options()
@click.option("--parent", "parent_id", default=None,
              help="Filter to children of this task (e.g. E-101), or 'none' for root tasks")
@rowcap.limit_options
def task_recent(project, show_all, limit, agent, as_json, parent_id, no_limit):
    """Show most recently updated tasks."""
    from endless.task_cmd import recent_tasks, parse_parent_filter
    parent_val = parse_parent_filter(parent_id) if parent_id else None
    recent_tasks(project_name=project, show_all=show_all,
                 limit=limit, no_limit=no_limit, agent=agent, as_json=as_json,
                 parent_id=parent_val)


def landing_report_options(all_help: str):
    """The option set `task landed` and `task unlanded` share (E-2095).

    One factory, so a flag cannot
    appear on one of the pair and not the other, and so its help text is written
    once. The two commands are the two halves of one question — what reached the
    base branch, and what did not — and a reader who learns the flags on one is
    entitled to find them on the other.

    Only `--all` differs, because only its MEANING differs, so it is the
    parameter.
    """

    def decorate(f):
        f = rowcap.limit_options(f)
        f = output_options()(f)
        f = click.option("--all", "show_all", is_flag=True, help=all_help)(f)
        f = click.option("--project", default=None,
                         help="Project name (default: detect from cwd)")(f)
        return f

    return decorate


@task_cmd.command("landed")
@click.argument("item_id", type=TASK_ID, required=False)
@landing_report_options("Show tasks from all projects")
def task_landed(item_id, project, show_all, limit, agent, as_json, no_limit):
    """List landed tasks, or show one task's landing history.

    Bare `task landed` lists tasks that have landed at least once, most
    recent first. `task landed <id>` shows that task's full landing history
    (every land's timestamp and merge SHA).

    Its sibling `task unlanded` asks the opposite question of the same
    population — which finished tasks have NOT reached the base branch — and
    reads the repository rather than the landings table to answer it.
    """
    from endless.task_cmd import landed_list, landed_item
    if item_id is not None:
        landed_item(item_id, agent=agent, as_json=as_json)
    else:
        landed_list(project_name=project, show_all=show_all,
                    limit=limit, no_limit=no_limit, agent=agent, as_json=as_json)


@task_cmd.command("unlanded")
@landing_report_options("Survey every registered project")
def task_unlanded(project, show_all, limit, agent, as_json, no_limit):
    """List finished tasks whose work has not reached the base branch.

    `task unlanded` asks whether a TASK claims to be done while its work is
    still on a branch. Its neighbour `task unsettled` asks a different question
    — whether a WORKTREE is modified or unlanded — and the two are easy to
    confuse: a task can be unlanded with no worktree at all, and a worktree can
    be unsettled on a task nobody has finished.

    Two sections, because they need different actions. UNLANDED WORK is the list
    to drive to zero: a branch still holds commits the base branch lacks, or the
    probe could not run. NO LANDING RECORD is the standing historical count —
    nothing to land, but no landing on file either.

    Landedness is measured by CONTENT, not by SHA: `worktree land` rebases, so
    a landed commit keeps a different hash on the branch forever.
    Commits confined to `.endless/` do not count — they are Endless's own
    records, not the project's code.
    """
    from endless.task_cmd import unlanded_list
    unlanded_list(project_name=project, show_all=show_all, limit=limit,
                  no_limit=no_limit, agent=agent, as_json=as_json)


@task_cmd.command("unsettled")
@click.argument("item_id", type=TASK_ID, required=False)
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--all", "show_all", is_flag=True,
              help="Survey every task worktree in the project")
@click.option("--include-settled", is_flag=True,
              help="With --all, also list settled worktrees")
@output_options()
@rowcap.limit_options
def task_unsettled(item_id, project, show_all, include_settled, limit, agent, as_json,
                   no_limit):
    """Explain why a task's worktree is unsettled (modified vs unlanded).

    `task unsettled` asks whether a WORKTREE is modified (commit or discard) or
    unlanded (land). Its neighbour `task unlanded` asks a different question —
    whether a TASK claims to be done while its work has not reached the base
    branch — and the two are easy to confuse: a worktree can be unsettled on a
    task nobody has finished, and a task can be unlanded with no worktree at all.

    `task unsettled <id>` shows the full breakdown for one task — which files
    are uncommitted (and which of those are endless's own auto-managed files)
    and which commits have not reached the base branch. `task unsettled --all`
    surveys every task worktree in the project, one line each.

    A target is required: the survey walks every worktree on disk and is slow
    enough that it should be asked for, not stumbled into.

    This is the explanation behind the ◆ marker in `session status`: it reads the
    same probe, so the two can never disagree. Unsettled means modified
    (uncommitted changes) OR unlanded (commits whose content is not on the base
    branch) — the fix differs, which is why the marker alone is not enough.
    """
    if item_id is not None and show_all:
        raise agent_help.no_report(
            "pass a task id or --all, not both. Nothing ran.",
            "Re-run with either a task id or --all", exit_code=2,
            text="pass a task id or --all, not both.")
    if item_id is None and not show_all:
        raise agent_help.no_report(
            "specify a task id or --all. Nothing ran.",
            "Re-run with a task id, or --all to survey every worktree",
            exit_code=2,
            text=("specify a task id (endless task unsettled <id>) or --all to survey "
                  "every worktree in the project."))

    from endless.task_cmd import unsettled_list, unsettled_item
    if item_id is not None:
        unsettled_item(item_id, agent=agent, as_json=as_json)
    else:
        unsettled_list(project_name=project, limit=limit, no_limit=no_limit,
                       include_settled=include_settled, agent=agent, as_json=as_json)


@task_cmd.command("search")
@click.argument("query")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--all", "show_all", is_flag=True,
              help="Include confirmed/assumed/declined items")
@click.option("--status", default=None,
              type=MultiChoice(TASK_STATUSES),
              help="Filter by status (comma-separated, e.g. unplanned,ready)")
@click.option("--phase", default=None,
              type=click.Choice(["urgent", "now", "next", "later", "maybe"]),
              help="Filter by phase")
@click.option("--parent", "parent_id", default=None,
              help="Filter to children of this task (e.g. E-101), or 'none' for root tasks")
@retired_option("--text", "--plan", is_flag=True)
@click.option("--plan", "search_plan", is_flag=True,
              help="Also search in plan field")
@output_options()
@rowcap.limit_options
def task_search(query, project, show_all, status, phase, parent_id,
                search_plan, limit, agent, as_json, no_limit):
    """Search tasks by query string.

    The count under the table is the number of MATCHES, not the number of rows
    rendered; when those differ a footer names the gap and --no-limit closes it.
    """
    from endless.task_cmd import search_tasks, parse_parent_filter
    parent_val = parse_parent_filter(parent_id) if parent_id else None
    search_tasks(query, project_name=project, show_all=show_all,
                 status_filter=status, phase_filter=phase,
                 parent_id=parent_val,
                 search_plan=search_plan,
                 limit=limit, no_limit=no_limit, agent=agent, as_json=as_json)


# ─── inline-content path gate (E-1744) ───────────────────────────────────────
# Inline flags (--plan, --outcome, --description, --analysis) store their argument
# verbatim. Passing a file *path* silently stores the path and discards the intended
# content — the corruption that lost E-1626/E-1564. Every inline/file flag pair
# funnels through _resolve_content_flag, so the gate lives here and covers all
# fields and all tables (task/decision/epic add + update + confirm/assume/complete/
# replace). To load a file's content, use the paired --<name>-file flag.

# A single whitespace-free token ending in one of these is treated as a file path.
_PATH_EXT_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,5}$")
# Prefixes that name a file on purpose. A token carrying one is a path even
# without an extension; a slash anywhere else in it is not enough (E-1794).
_REL_PREFIXES = ("./", "../", "~/")
# Surrounding punctuation trimmed off a candidate before the path test. Leading '.'
# and '~' are intentionally NOT stripped (they start real relative/home paths).
_LEAD_STRIP = "\"'`([{"
_TRAIL_STRIP = "\"'`.,;:!?)]}"


def _is_absolute_path(token):
    """True if *token* is a genuine absolute path: a leading slash, then a
    directory with something in it — or a single segment carrying a filename
    extension. Purely lexical, so a gone /tmp path still counts.

    A one-segment token with no extension is NOT a path. That is decided, not
    deferred. /whats-left, /loop and /code-review are slash-command names, and
    /tmp, /etc and /Users are directories being NAMED in prose rather than
    pointed at. Nothing this gate exists to catch is lost by letting them
    through: a mis-passed file always arrives with a directory (/tmp/plan.md)
    or an extension (/plan.md), never as a bare /tmp.

    Treating them as paths is what cost E-1794 two rounds — it refused a lesson
    for naming a slash command, and refused this gate's OWN sentence, "a /tmp
    path is lost when a worktree drops". Handing the ambiguity to a model would
    reinstate precisely that: asked whether /tmp is a path, a model says yes,
    and the sentence is unwritable again. The cheap answer is also the correct
    one, so there is no seam here to fill in later.

    Nothing after the slash is not a path either. '/' is punctuation in prose —
    a delimiter being named ("'/' splits family from variant"), a spaced
    alternative ("type / subtype") — and reporting it as an absolute path is
    what forced --allow-path onto ED-1537."""
    if not token.startswith("/"):
        return False
    segments = [seg for seg in token.split("/") if seg]
    if not segments:
        return False
    return len(segments) > 1 or bool(_PATH_EXT_RE.search(segments[0]))


def _is_path_shaped(token):
    """True if a single whitespace-free token names a file on purpose — the
    signature of a path mis-passed to an inline flag. Purely lexical; the file
    need not exist. Three signals, and only these three (E-1794):

      absolute              /tmp/plan.md, /opt/corp/spec.md
      explicitly relative   ./x.md, ../x.md, ~/x.txt
      a filename extension  plan.md, docs/guide/index.md

    A slash alone is not one of them. pytest/uv (a runner type/subtype),
    vnd.newclarity.foo and type/subtype are slash-separated notation, not
    filenames; passing one inline is never the mis-passed-file mistake this gate
    exists to catch, and blocking them cost E-1789 three --allow-path
    workarounds. A URL (contains '://') is never a mis-passed file path — and a
    Git file URL is the recommended way to reference another project — so it is
    not path-shaped."""
    if "://" in token:
        return False
    return (
        _is_absolute_path(token)
        or token.startswith(_REL_PREFIXES)
        or bool(_PATH_EXT_RE.search(token))
    )


def _absolute_path_tokens(content):
    """Yield tokens in *content* that are absolute filesystem paths (after
    ~-expansion). Detection is lexical, so a gone path still counts. Relative
    tokens mid-content are intentionally not yielded."""
    for raw in content.split():
        tok = raw.lstrip(_LEAD_STRIP).rstrip(_TRAIL_STRIP)
        if not tok:
            continue
        if _is_absolute_path(tok):
            yield tok
        elif tok.startswith("~/") and _is_absolute_path(os.path.expanduser(tok)):
            yield tok


# A source citation: a filename with a known extension, then :LINE, optionally
# followed by :COL or -ENDLINE. The path half forbids colons so a clock time or
# a host:port cannot be dragged into the match (E-1934).
_LINE_CITATION_RE = re.compile(
    r"^[^\s:]+?\.(?P<ext>[A-Za-z][A-Za-z0-9]{0,9}):\d+(?:[:-]\d+)?$"
)
# Token shapes that are addresses, not citations. Checked before the extension
# set rather than after, because the set cannot settle this on its own: rs, py,
# pl, sh, ml, cc, md and tf are all ccTLDs as well as source extensions.
_URL_MARKERS = ("://", "@")


def _line_citation_tokens(content, extensions):
    """Yield tokens in *content* that cite a file by line number.

    A bare :NNN is deliberately not matched. Nobody writes a leading-colon line
    number in prose, and the shape collides with clock times, host:port pairs
    and ratios — all of which are legitimate durable content.
    """
    for raw in content.split():
        tok = raw.lstrip(_LEAD_STRIP).rstrip(_TRAIL_STRIP)
        if not tok:
            continue
        if any(m in tok for m in _URL_MARKERS) or tok.lower().startswith("www."):
            continue
        m = _LINE_CITATION_RE.match(tok)
        if m and m.group("ext").lower() in extensions:
            yield tok


def _builtin_allowed_dirs():
    """endless's own config + cache dirs — ALWAYS exempt from the path gate (both
    rules), no --allow-path needed. Docs and plans legitimately reference stable
    endless-owned locations outside the project root (the main database and
    caches — e.g. ~/.config/endless/endless.db, ~/.cache/endless/…).

    Resolved through endless's own config/cache-dir resolution, so a user's
    XDG_CONFIG_HOME / XDG_CACHE_HOME are honored, UNIONed with the HOME-anchored
    dirs so a literal ~/.config/endless or ~/.cache/endless reference stays
    exempt even when the user's XDG roots point elsewhere. Returned as a
    data-driven table (a list of resolved dirs), NOT an if/switch: it is the
    single built-in allow-set that project-config allowed_paths (a later task)
    will extend at the same composition point."""
    from endless import config
    dirs = {
        config.main_config_dir(),                  # honors XDG_CONFIG_HOME
        Path.home() / ".config" / "endless",       # literal ~/.config/endless
        config._cache_root() / "endless",          # honors XDG_CACHE_HOME
        config.main_cache_dir(),                   # ~/.cache/endless
    }
    return [d.expanduser() for d in dirs]


def _under_allowed_dir(path, dirs):
    """True if *path* (after ~-expansion) equals or lives under any dir in the
    table. Purely lexical — the path need not exist."""
    p = Path(os.path.expanduser(path))
    return any(p == d or d in p.parents for d in dirs)


# Fields whose value is short inline metadata, where "author it in a file and
# load it" can never be the remedy. A description is a single line capped at
# task_cmd.DESCRIPTION_MAX_LENGTH, so offering --description-file to a caller
# holding one line of prose just earns a second refusal ("Description must be a
# single line") — observed on E-2094 (E-1794). A table rather than an
# `if name == "description"`, so the next such field joins it in one place.
_SHORT_INLINE_FIELDS = ("description",)


def _gate_alternative(name):
    """The second remedy in the absolute-path refusal — what to do when you do
    NOT want to keep the path. Second on purpose: --allow-path leads, because an
    agent takes the first sanctioned option it is offered, and when that option
    was "rephrase the content" the gate got satisfied by distorting the very
    content it exists to protect (E-1794).

    It no longer offers --<name>-file as the way out. E-1934 moved the content
    rules onto resolved content, so a file is judged exactly as inline text is;
    naming it here would hand the reader a route that now refuses them, which is
    the failure this whole gate exists to stop happening quietly."""
    if name in _SHORT_INLINE_FIELDS:
        return (
            f"Otherwise put real content inline — a {name} is short metadata, "
            f"not a document."
        )
    return (
        "Otherwise write the path project-relative, or reference a "
        "cross-project file by Git URL."
    )


def _path_exempt(path, allow_paths):
    """True if *path* escapes the absolute-path checks. Single composition point
    for the effective allowed set: built-in endless config/cache dirs
    (always-on) + per-invocation --allow-path regexes."""
    if _under_allowed_dir(path, _builtin_allowed_dirs()):
        return True
    expanded = os.path.expanduser(path)
    return any(
        re.compile(p).search(path) or re.compile(p).search(expanded)
        for p in allow_paths
    )


def _content_gate_settings():
    """Project settings for the two content checks. Falls back to the built-in
    defaults outside a project, so the gate never silently switches itself off
    for want of a config file."""
    from endless import config
    root = config.enclosing_project_root()
    if root is None:
        return {"extensions": config.CITATION_EXTENSIONS,
                "gates": {"absolute_paths": True, "line_citations": True}}
    try:
        return config.project_content_config(root)
    except ValueError as e:
        # The project's own content policy contradicts itself — an extension
        # listed as both blocked and unblocked. Only whoever wrote
        # .endless/config.json can say which they meant.
        raise agent_help.report(
            f"{e} Nothing ran.",
            "which of the two lists the extension belongs in",
            text=str(e))


def _guard_inline_content(inline, name, allow_paths):
    """Block a file path mis-passed to an inline flag: the whole value IS a path
    token, absolute or relative.

    INLINE ONLY, and correctly so — this is a flag-usage check, not a content
    rule. Passing a path to `--<name>-file` is that flag's whole purpose, so
    there is no mistake to catch on the file branch. The two CONTENT rules that
    used to live here moved to _guard_content_rules (E-1934), which runs on
    resolved content instead."""
    stripped = inline.strip()
    if stripped and len(stripped.split()) == 1 and _is_path_shaped(stripped):
        is_abs = _is_absolute_path(os.path.expanduser(stripped))
        if not (is_abs and _path_exempt(stripped, allow_paths)):
            raise agent_help.no_report(
                f"--{name} received a file path ({stripped!r}). Nothing was written.",
                f"Re-run with --{name}-file {stripped}",
                text=(f"--{name} received a file path ({stripped!r}). --{name} stores its "
                      f"argument verbatim as inline content; to load a file's content use "
                      f"--{name}-file."))


def _guard_content_rules(content, name, allow_paths, whole_value_checked=False):
    """Refuse durable content that names an absolute path or cites a line number.

    Runs on RESOLVED content — inline OR file-loaded. That placement is the
    point (E-1934): these are rules about what durable content may SAY, and
    content does not become portable, or stop going stale, because it arrived in
    a file. E-2089 measured the cost of the old inline-only placement — a third
    of stored plans carry a file-and-line reference, and a plan is long-form, so
    it arrives by --<name>-file.

    `whole_value_checked` says the caller already ran the mis-passed-flag check,
    so a content that is ENTIRELY one path token has been judged and cleared
    there and must not be re-reported here with a worse message. Only the inline
    branch sets it: on the file branch there is no mis-pass to have cleared, so a
    file holding nothing but an absolute path is judged like any other."""
    settings = _content_gate_settings()
    gates = settings["gates"]

    if gates["absolute_paths"]:
        stripped = content.strip()
        whole_value_path = (
            whole_value_checked
            and stripped
            and len(stripped.split()) == 1
            and _is_path_shaped(stripped)
        )
        if not whole_value_path:
            for tok in _absolute_path_tokens(content):
                if _path_exempt(tok, allow_paths):
                    continue
                raise agent_help.no_report(
                    f"--{name} content contains an absolute path ({tok!r}). "
                    f"Nothing was written.",
                    "Rewrite the path project-relative (or as a Git URL) and retry; "
                    "add --allow-path only when the absolute path is genuinely needed",
                    text=(f"--{name} content contains an absolute path ({tok!r}). To keep this "
                          f"path, add --allow-path with a regex matching it. {_gate_alternative(name)} "
                          f"Absolute paths don't belong in durable ledger content — they're "
                          f"non-portable, and a /tmp path is lost when a worktree drops."))

    if gates["line_citations"]:
        for tok in _line_citation_tokens(content, settings["extensions"]):
            raise agent_help.no_report(
                f"--{name} content cites a line number ({tok!r}). Nothing was written.",
                "Replace the line citation with the symbol's name, or with the "
                "search that finds the site, and retry",
                text=(f"--{name} content cites a line number ({tok!r}). There is no "
                      f"--allow flag for this one, by decision.\n"
                      f"  Line numbers go stale the moment anything else lands, so a "
                      f"later session cannot tell whether to trust them.\n"
                      f"  Name the function, command or symbol instead — or better, "
                      f"state the search that finds the site."))


# ─── empty-file gate (E-2008) ────────────────────────────────────────────────
# `--<name>-file` writes whatever the file holds, so a path that is empty — or
# produced by an extraction that silently yielded nothing — replaced existing
# description/plan/analysis/outcome content with nothing and reported success.
# Observed on E-1817: a sed round-trip produced a zero-byte file and
# `task update --analysis-file` wrote it over 3.5KB, recoverable only because
# the session still had the content in context.
#
# Zero bytes is never a legitimate value for these fields, so the file flags
# refuse an empty or whitespace-only file UNCONDITIONALLY — there is no --force.
# That is deliberate: --force is exactly the flag a mistaken caller appends
# after reading the refusal, which would restore the failure mode with an audit
# trail claiming it was intended. Clearing is instead an explicit, field-named
# act (`--clear <field>`, below) that a failed pipeline cannot reach by accident.

CLEARABLE_CONTENT_FIELDS = ("description", "justification", "brief", "context", "plan", "analysis", "outcome", "reason", "denial", "notes")

# An epic is never research or brainstorm, so `epic update` neither writes nor
# clears a justification (E-1562); `task update --clear justification` does.
# Nor a brief (E-2664): an epic is framed by its context, not briefed.
EPIC_CLEARABLE_CONTENT_FIELDS = tuple(f for f in CLEARABLE_CONTENT_FIELDS
                                      if f not in ("justification", "brief"))

# E-2664: the do types a plan task may become (internal/tasktype PlanTarget),
# read once at import because the click decorators below consume it.
PLAN_TARGET_TYPES = task_types.with_("plan_target", "true")


def _describe_empty_file(content):
    """Human-readable reason a loaded file counts as empty: distinguishes a
    truly zero-byte file from one holding only whitespace, since which one it is
    tells you which step of the pipeline failed."""
    if not content:
        return "0 bytes"
    return f"{len(content)} bytes, all whitespace"


def _refuse_empty_file(path, content, name, clearable):
    """Raise the empty-`--<name>-file` refusal. Names the offending path (the
    whole point — the caller has to know *which* file came back empty) and, when
    the calling command offers it, the `--clear <field>` recovery, so the way out
    is discoverable at the moment it is needed rather than buried in docs."""
    msg = (
        f"--{name}-file loaded no content from {path} ({_describe_empty_file(content)}).\n"
        f"  Refusing to blank {name}: an empty file is far more often a failed\n"
        f"  extraction than an intent to erase the field. Re-check the command\n"
        f"  that produced the file."
    )
    if clearable:
        msg += (
            f"\n  To erase {name} on purpose, say so: --clear {name}"
        )
    raise agent_help.no_report(
        f"--{name}-file loaded no content from {path} "
        f"({_describe_empty_file(content)}). Nothing was written.",
        "Re-check the step that produced the file, regenerate it, and retry"
        + (f"; use --clear {name} only when erasing is the intent" if clearable else ""),
        text=msg)


def _resolve_content_flag(inline, file_path, name, allow_paths=(), clearable=False):
    """Resolve a paired `--<name>` (inline) / `--<name>-file` (path) option pair
    into content. Returns the content string, or None if neither was given.
    Raises if both were given, the file does not exist or is empty (E-2008), if
    an inline value is itself a mis-passed path (see _guard_inline_content), or
    if the resolved content breaks a durable-content rule (see
    _guard_content_rules). The content rules apply to BOTH branches: passing a
    path to `--<name>-file` is that flag's sanctioned use, but what the file
    HOLDS is judged exactly as inline content is.

    `clearable` says whether the calling command carries `--clear <field>`; it
    only shapes the empty-file refusal's recovery line. The `update` verbs set
    it; `add` and the status-transition verbs do not, because there is nothing
    to clear when a field is being written for the first time."""
    if inline is not None and file_path is not None:
        raise agent_help.no_report(
            f"Pass either --{name} or --{name}-file, not both. Nothing was written.",
            "Re-run with one of the two",
            text=f"Pass either --{name} or --{name}-file, not both.")
    if file_path is not None:
        p = Path(file_path).expanduser()
        if not p.exists():
            raise agent_help.no_report(
                f"File not found: {p}. Nothing was written.",
                f"Write the file first, or correct the --{name}-file path, and retry",
                text=f"File not found: {p}")
        content = p.read_text()
        if not content.strip():
            _refuse_empty_file(p, content, name, clearable)
        _guard_content_rules(content, name, allow_paths)
        return content
    if inline is not None:
        _guard_inline_content(inline, name, allow_paths)
        _guard_content_rules(inline, name, allow_paths, whole_value_checked=True)
    return inline


def _apply_clear_flags(clear_fields, resolved):
    """Fold `--clear <field>` (repeatable) into a map of field name → resolved
    content, as produced by _resolve_content_flag (None where neither the inline
    nor the file flag was passed).

    A cleared field becomes `""` — the same value the inline `--<name> ''` form
    already writes — so nothing downstream learns a new sentinel.

    Refuses `--clear <field>` alongside that field's own `--<field>` /
    `--<field>-file`: the two say opposite things about one column, and letting
    either win silently is the class of bug this gate exists to prevent. Repeating
    the same `--clear <field>` is harmless (the conflict test reads the original
    map, not the accumulating one)."""
    out = dict(resolved)
    for name in clear_fields:
        if resolved.get(name) is not None:
            raise agent_help.no_report(
                f"--clear {name} conflicts with --{name}/--{name}-file in the same "
                f"command. Nothing was written.",
                "Re-run with only one of them",
                text=(f"--clear {name} conflicts with --{name}/--{name}-file in the "
                      f"same command.\n"
                      f"  Two flags writing one field is exactly the ambiguity this guard "
                      f"exists to remove; pass one or the other."))
        out[name] = ""
    return out


@task_cmd.command("add")
@click.argument("title")
@click.option("--description", default=None,
              help="WHAT the task is: ≤256 chars, one line, no task ids (inline)")
@click.option("--description-file", default=None,
              help="Load the task description from a file")
@retired_content_options("text", "plan")
@click.option("--plan", "plan_text", default=None,
              help="Full implementation plan (inline)")
@click.option("--plan-file", default=None,
              help="Load the full implementation plan from a file")
@click.option("--items-file", default=None,
              help="Load the plan items from a TOML file: one [[item]] table per "
                   "item (id, kind, statement, verify, detail). Rules: endless "
                   "guide tasks")
@click.option("--brief", "brief_text", default=None,
              help="Brief (inline) — what the task asks for: the objective, the "
                   "context a session needs to start, and success criteria where "
                   "already stated. Required for --type plan; lets a research or "
                   "brainstorm task start without a plan.")
@click.option("--brief-file", default=None,
              help="Load the brief from a file")
@click.option("--context", "context_text", default=None,
              help="Context (inline) — why the task exists: how things work "
                   "today, what prompted it, the evidence. Never how.")
@click.option("--context-file", default=None,
              help="Load the context content from a file")
@click.option("--analysis", "analysis_text", default=None,
              help="Analysis content (inline)")
@click.option("--analysis-file", default=None,
              help="Load the analysis content from a file")
@click.option("--phase", default="now",
              type=click.Choice(["urgent", "now", "next", "later", "maybe"]),
              help="Phase: urgent, now, next, later, maybe (default: now)")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--parent", type=TASK_ID, default=None,
              help="Parent task ID to add under")
@click.option("--after", type=TASK_ID, default=None,
              help="Insert after this task ID")
@click.option("--type", "task_type", default=None,
              type=click.Choice(task_types.TASK_TYPES),
              help="Task type (default: todo, which needs a plan of at least "
                   "128 characters; file unplanned work as --type plan --brief)")
@click.option("--becomes", default=None, type=click.Choice(PLAN_TARGET_TYPES),
              help="Plan tasks only: the do type it becomes once its plan is "
                   "approved (proposed here, ratified by task approve)")
@click.option("--spawn", "spawn", is_flag=True,
              help="Plan tasks only: spawn the session that plans it now, "
                   "without taking focus. A plan task needs --spawn or --no-spawn; "
                   "an agent asks its user which")
@click.option("--no-spawn", "no_spawn", is_flag=True,
              help="Plan tasks only: file it without spawning the session that "
                   "plans it (start one later with task spawn). A plan task "
                   "needs --spawn or --no-spawn")
@click.option("--status", default=None,
              type=click.Choice(TASK_STATUSES),
              help="Initial status (default: unplanned, or submitted with a plan)")
@click.option("--complexity", default=None, type=ratings.CHOICES,
              help="Complexity rating: how much human-AI interaction nailing down the "
                   "specifics takes (low/medium/high; none clears)")
@click.option("--risk", default=None, type=ratings.CHOICES,
              help="Risk rating: the blast radius if the work is wrong "
                   "(low/medium/high; none clears)")
@click.option("--force", is_flag=True,
              help="Bypass title validation")
@click.option("--justification", default=None,
              help="Why the work cannot be inline in a do-task (research and brainstorm "
                   "only). Required for --type research unless --parent is an underway epic.")
@click.option("--blocks", "blocks_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this new task blocks (repeatable)")
@click.option("--blocked-by", "blocked_by_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that block this new task (repeatable)")
@click.option("--precedes", "precedes_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this new task should be done before — starting "
                   "them first needs --out-of-order (repeatable)")
@click.option("--preceded-by", "preceded_by_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that should be done before this new task — "
                   "starting it first needs --out-of-order (repeatable)")
@click.option("--conflicts-with", "conflicts_with_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that must not run concurrently with this new task "
                   "(they touch the same files) — advisory, never blocks (repeatable)")
@click.option("--relates-to", "relates_to_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) related to this new task (repeatable)")
@click.option("--implements", "implements_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that this new task implements (repeatable)")
@click.option("--cleans-up", "cleans_up_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that this new task cleans up after (repeatable)")
@click.option("--cleaned-up-by", "cleaned_up_by_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that clean up after this new task (repeatable)")
@click.option("--duplicates", "duplicates_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this new task duplicates — same concern, already "
                   "filed (repeatable)")
@click.option("--supersedes", "supersedes_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this new task supersedes (repeatable). Records the "
                   "relation only; use `task supersede <old> --by <new>` to also "
                   "close the superseded task.")
# E-2189: renamed with the relation it records.
@retired_option("--replaces", "--supersedes")
@click.option("--release", "release_id", type=TASK_ID, default=None,
              help="Release task this task ships in, in a project with releases "
                   "on (default: the open release, created if there is none)")
@click.option("--no-release", is_flag=True,
              help="This task changes nothing that ships: never join a release, "
                   "now or when promoted to now")
@click.option("--delivery", default=None, type=click.Choice(DELIVERY_SLUGS),
              help="Where the work goes when done: land (merged here), pr (a pull "
                   "request your team merges), upstream (submitted to a "
                   "maintainer) or outcome (findings). Default: the project's "
                   "`delivery` setting, else the type's own")
@click.option("--split-from", "split_from_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this new task was split from, e.g. when a maintainer "
                   "asks for a pull request to be split (repeatable)")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
def task_add(title, description, description_file, plan_text, plan_file, items_file, brief_text, brief_file, context_text, context_file, analysis_text, analysis_file, phase, project, parent, after, task_type, becomes, spawn, no_spawn, status, complexity, risk, force,
             justification,
             blocks_ids, blocked_by_ids, precedes_ids, preceded_by_ids,
             conflicts_with_ids, relates_to_ids, implements_ids,
             cleans_up_ids, cleaned_up_by_ids, duplicates_ids, supersedes_ids,
             release_id, no_release, delivery, split_from_ids, allow_paths):
    """Add a task.

    TITLE names WHAT in at most 60 characters: no how, no why, no id.
    --description starts with the title's verb and says WHAT the task will do,
    in at most 256 characters on one line: no backstory (--context), no how
    (--analysis or --plan), no task ids (use a task link). A task needs a plan before it can be claimed or spawned.
    Rules and examples: endless guide tasks.
    """
    from endless.task_cmd import (add_item, link_tasks, print_add_hints,
                                  require_do_task_plan, NOTHING_CREATED)
    description = _resolve_content_flag(description, description_file, "description", allow_paths)
    plan_text = _resolve_content_flag(plan_text, plan_file, "plan", allow_paths)
    brief_text = _resolve_content_flag(brief_text, brief_file, "brief", allow_paths)
    context_text = _resolve_content_flag(context_text, context_file, "context", allow_paths)
    analysis_text = _resolve_content_flag(analysis_text, analysis_file, "analysis", allow_paths)
    justification = _resolve_content_flag(justification, None, "justification", allow_paths)
    # E-2711: whether a plan task's session starts now is the filer's call,
    # made every time; an agent asks its user. No other type is spawned when
    # it is filed.
    is_plan_task = task_types.is_("converts_on_approval", task_type)
    if (spawn or no_spawn) and not is_plan_task:
        flag = "--spawn" if spawn else "--no-spawn"
        raise agent_help.no_report(
            f"{flag} applies only to --type plan: no other type is spawned "
            f"when it is filed. {NOTHING_CREATED}",
            f"Drop {flag} and retry")
    if is_plan_task and spawn == no_spawn:
        raise agent_help.no_report(
            ("A plan task is filed with exactly one of --spawn or --no-spawn: "
             "whether its planning session starts now. " if not spawn else
             "--spawn and --no-spawn contradict each other. ")
            + NOTHING_CREATED,
            "Ask your user whether to spawn its planning session now, then pass "
            "--spawn or --no-spawn and retry",
            human_remedy="Pass --spawn to start its planning session now, or "
                         "--no-spawn to start it later with task spawn")
    # E-2711: a todo or bugfix without a plan has no route to one; unplanned
    # work is filed as a plan task. The default type is todo, so a bare
    # `task add` is held to the same rule. Checked here, not in add_item, so
    # internal creators (session resume's container task) are untouched.
    require_do_task_plan(task_type or "todo", plan_text, NOTHING_CREATED)
    new_id = add_item(title, description=description, plan=plan_text,
                      brief=brief_text, becomes=becomes,
                      context=context_text, analysis=analysis_text,
                      phase=phase, project_name=project, after=after, parent_id=parent,
                      task_type=task_type, status=status, complexity=complexity,
                      risk=risk, force=force,
                      justification=justification, release=release_id,
                      no_release=no_release, delivery=delivery)
    if new_id is None:
        return
    if items_file:
        from endless import plan_items
        plan_items.apply_items_file(new_id, items_file)
    for tid in blocks_ids:
        link_tasks(new_id, tid, "blocks")
    for tid in blocked_by_ids:
        link_tasks(new_id, tid, "blocked_by")
    for tid in precedes_ids:
        link_tasks(new_id, tid, "precedes")
    for tid in preceded_by_ids:
        link_tasks(new_id, tid, "preceded_by")
    for tid in conflicts_with_ids:
        link_tasks(new_id, tid, "conflicts_with")
    for tid in relates_to_ids:
        link_tasks(new_id, tid, "relates_to")
    for tid in implements_ids:
        link_tasks(new_id, tid, "implements")
    for tid in cleans_up_ids:
        link_tasks(new_id, tid, "cleans_up")
    for tid in cleaned_up_by_ids:
        link_tasks(new_id, tid, "cleaned_up_by")
    for tid in duplicates_ids:
        link_tasks(new_id, tid, "duplicates")
    for tid in supersedes_ids:
        link_tasks(new_id, tid, "supersedes")
    for tid in split_from_ids:
        link_tasks(new_id, tid, "split_from")
    # E-1889: file-time hints, after the row and its relations exist. Advisory
    # only — never blocks the add, never raises.
    print_add_hints(new_id, cleans_up_ids)
    # E-2664: a plan task is filed to be planned, by a session of its own,
    # started now without taking focus when --spawn asked for it (E-2711). The
    # filing stands whatever the spawn does.
    if is_plan_task and spawn:
        from endless.task_cmd import spawn_filed_plan_task
        spawn_filed_plan_task(new_id)


@task_cmd.command("update")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--status", default=None, help=TASK_STATUS_HELP)
@click.option("--title", default=None,
              help="New title: WHAT, ≤60 chars, no task ids")
@click.option("--description", default=None,
              help="New description: WHAT the task is, ≤256 chars, one line, "
                   "no task ids (inline)")
@click.option("--description-file", default=None,
              help="Load the new description from a file")
@retired_content_options("text", "plan")
@click.option("--plan", "plan_text", default=None,
              help="Full implementation plan (inline)")
@click.option("--plan-file", default=None,
              help="Load the full implementation plan from a file")
@click.option("--items-file", default=None,
              help="Load the plan items from a TOML file: one [[item]] table per "
                   "item (id, kind, statement, verify, detail). Rules: endless "
                   "guide tasks")
@click.option("--parent", type=TASK_ID, default=None,
              help="Set parent task ID (0 to make root)")
@click.option("--phase", default=None,
              type=click.Choice(["urgent", "now", "next", "later", "maybe"]),
              help="Phase: urgent, now, next, later, maybe")
@click.option("--complexity", default=None, type=ratings.CHOICES,
              help="Complexity rating: how much human-AI interaction nailing down the "
                   "specifics takes (low/medium/high; none clears)")
@click.option("--risk", default=None, type=ratings.CHOICES,
              help="Risk rating: the blast radius if the work is wrong "
                   "(low/medium/high; none clears)")
@click.option("--type", "task_type", default=None,
              type=click.Choice(task_types.TASK_TYPES),
              help="Task type")
@click.option("--becomes", default=None, type=click.Choice(PLAN_TARGET_TYPES),
              help="Plan tasks only: the do type it becomes once its plan is "
                   "approved (proposed here, ratified by task approve)")
@click.option("--brief", "brief_text", default=None,
              help="Brief (inline) — what the task asks for: the objective, the "
                   "context a session needs to start, and success criteria where "
                   "already stated. Required for --type plan; lets a research or "
                   "brainstorm task start without a plan.")
@click.option("--brief-file", default=None,
              help="Load the brief from a file")
@click.option("--context", "context_text", default=None,
              help="Context (inline) — why the task exists: how things work "
                   "today, what prompted it, the evidence. Never how.")
@click.option("--context-file", default=None,
              help="Load the context content from a file")
@click.option("--analysis", "analysis_text", default=None,
              help="Analysis content (inline)")
@click.option("--analysis-file", default=None,
              help="Load the analysis content from a file")
@click.option("--force", is_flag=True,
              help="Bypass title validation")
@click.option("--outcome", default=None,
              help="Outcome — the deliverable (inline). Given with a status that "
                   "abandons the task (declined, obsolete, superseded), it "
                   "is that status's reason and is stored as --reason.")
@click.option("--outcome-file", default=None,
              help="Load the outcome from a file")
@click.option("--reason", default=None,
              help="Why the task ended (inline; required by any status that "
                   "abandons the task: declined, obsolete, superseded)")
@click.option("--reason-file", default=None,
              help="Load the reason from a file")
@click.option("--notes", "notes_text", default=None,
              help="Notes (inline) — replaces the task's notes")
@click.option("--notes-file", default=None,
              help="Load the notes from a file")
@click.option("--justification", default=None,
              help="Why the work cannot be inline in a do-task (research and brainstorm "
                   "only) — replaces any stored one. Setting --type research needs one, "
                   "given here or already stored, unless the effective parent is an "
                   "underway epic.")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
@click.option("--keep-status", is_flag=True,
              help="Hold the current status: no auto-transition fires for this edit "
                   "(plan-attach promotion, description-edit reset). For a "
                   "typo- or formatting-only edit. Cannot be combined with "
                   "--status.")
@click.option("--clear", "clear_fields", multiple=True,
              type=click.Choice(CLEARABLE_CONTENT_FIELDS),
              help="Erase a content field, naming it (repeatable). --<field>-file "
                   "refuses an empty file, so this is the deliberate way to empty "
                   "description or any content field. Conflicts with the same "
                   "field's --<field>/--<field>-file.")
@click.option("--duplicates", "duplicates_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) each named task duplicates — same concern, filed "
                   "twice (repeatable)")
@click.option("--supersedes", "supersedes_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) each named task supersedes (repeatable). Records "
                   "the relation only; use `task supersede <old> --by <new>` to also "
                   "close the superseded task.")
# E-2189: renamed with the relation it records.
@retired_option("--replaces", "--supersedes")
@click.option("--release", "release_id", type=TASK_ID, default=None,
              help="Release task this task ships in, in a project with releases on")
@click.option("--no-release", is_flag=True,
              help="This task changes nothing that ships: never join a release, "
                   "including when moved to now")
@click.option("--delivery", default=None,
              type=click.Choice(DELIVERY_SLUGS + (deliveries.INHERIT,)),
              help="Where the work goes when done (land, pr, upstream, outcome); "
                   "inherit clears it so the project's `delivery` setting, else "
                   "the type's default, applies")
@click.option("--pr-url", default=None,
              help="The pull request this task's work was submitted as (\"\" clears)")
@click.option("--waiting-on", default=None,
              help="Who an awaiting task waits on: comma-separated forge logins, "
                   "the role maintainers, or free text (\"\" clears)")
@click.option("--denial", "denial_text", default=None,
              help="What the external party wrote when closing the pull request "
                   "unmerged (inline)")
@click.option("--denial-file", default=None,
              help="Load the denial from a file")
def task_update(item_ids, status, title, description, description_file, plan_text, plan_file, items_file, parent, phase, complexity, risk,
                task_type, becomes, brief_text, brief_file, context_text, context_file, analysis_text, analysis_file, force, outcome, outcome_file, reason, reason_file,
                notes_text, notes_file, justification, allow_paths,
                keep_status, clear_fields, duplicates_ids, supersedes_ids,
                release_id, no_release, delivery, pr_url, waiting_on,
                denial_text, denial_file):
    """Update fields on one or more tasks.

    --title: at most 60 characters. --description: at most 256, one line,
    starting with the title's verb. Neither may cite a task id. Only the fields you pass are checked.
    Rules and examples: endless guide tasks.
    """
    from endless.task_cmd import update_plan, link_tasks
    resolved = _apply_clear_flags(clear_fields, {
        "description": _resolve_content_flag(description, description_file, "description", allow_paths, clearable=True),
        "justification": _resolve_content_flag(justification, None, "justification", allow_paths, clearable=True),
        "plan": _resolve_content_flag(plan_text, plan_file, "plan", allow_paths, clearable=True),
        "brief": _resolve_content_flag(brief_text, brief_file, "brief", allow_paths, clearable=True),
        "context": _resolve_content_flag(context_text, context_file, "context", allow_paths, clearable=True),
        "analysis": _resolve_content_flag(analysis_text, analysis_file, "analysis", allow_paths, clearable=True),
        "outcome": _resolve_content_flag(outcome, outcome_file, "outcome", allow_paths, clearable=True),
        "reason": _resolve_content_flag(reason, reason_file, "reason", allow_paths, clearable=True),
        "notes": _resolve_content_flag(notes_text, notes_file, "notes", allow_paths, clearable=True),
        "denial": _resolve_content_flag(denial_text, denial_file, "denial", allow_paths, clearable=True),
    })
    description = resolved["description"]
    justification = resolved["justification"]
    plan_text = resolved["plan"]
    brief_text = resolved["brief"]
    context_text = resolved["context"]
    analysis_text = resolved["analysis"]
    outcome = resolved["outcome"]
    reason = resolved["reason"]
    notes_text = resolved["notes"]
    denial_text = resolved["denial"]
    # E-1185: relation flags are a change on their own. `update_plan` refuses an
    # edit that names no field ("Nothing to update"), which is still right when
    # nothing at all was passed — so it is skipped, not weakened, when the only
    # flags given are relations.
    edits_a_field = any(v is not None for v in (
        status, title, description, plan_text, parent, phase, complexity, risk, task_type,
        becomes, brief_text, context_text, analysis_text, outcome, reason, notes_text,
        justification, release_id, delivery, pr_url, waiting_on, denial_text,
    )) or no_release
    relations_only = not edits_a_field and (duplicates_ids or supersedes_ids or items_file)
    if items_file:
        from endless import plan_items
        # Parsed once, before any task is touched: a malformed file refuses the
        # whole command rather than half of it.
        plan_items.parse_items_file(items_file)
    for item_id in item_ids:
        if items_file:
            # Items first: a status set in the same call (unverified, say) would
            # freeze them.
            plan_items.apply_items_file(item_id, items_file, keep_status=keep_status)
        if not relations_only:
            update_plan(item_id, status=status, title=title,
                        description=description, plan=plan_text,
                        parent_id=parent,
                        phase=phase, complexity=complexity, risk=risk,
                        task_type=task_type, becomes=becomes, brief=brief_text,
                        context=context_text, analysis=analysis_text,
                        outcome=outcome, force=force,
                        justification=justification, keep_status=keep_status,
                        reason=reason, notes=notes_text,
                        release=release_id, no_release=no_release,
                        delivery=delivery, pr_url=pr_url, waiting_on=waiting_on,
                        denial=denial_text)
        for tid in duplicates_ids:
            link_tasks(item_id, tid, "duplicates")
        for tid in supersedes_ids:
            link_tasks(item_id, tid, "supersedes")


@task_cmd.command("remove")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--cascade", is_flag=True,
              help="Also remove all descendants")
def task_remove(item_ids, cascade):
    """Remove one or more tasks."""
    from endless.task_cmd import remove_item
    for item_id in item_ids:
        remove_item(item_id, cascade=cascade)


@task_cmd.group("clear")
def task_clear():
    """Clear a field on a task."""
    pass


@task_clear.command("complexity")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
def task_clear_complexity(item_ids):
    """Clear the complexity rating on one or more tasks (unrated)."""
    from endless.task_cmd import update_plan
    for item_id in item_ids:
        update_plan(item_id, complexity=ratings.NONE)


@task_clear.command("risk")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
def task_clear_risk(item_ids):
    """Clear the risk rating on one or more tasks (unrated)."""
    from endless.task_cmd import update_plan
    for item_id in item_ids:
        update_plan(item_id, risk=ratings.NONE)


@task_cmd.command("verify")
@click.argument("item_id", type=TASK_ID, required=False)
@click.option("--keep", is_flag=True,
              help="Keep the per-run temp dir (isolated HOME/XDG + "
                   "intermediates), and each remote target's run dir, for "
                   "debugging instead of removing them.")
@click.option("--bypass", multiple=True, metavar="TARGET[,TARGET]",
              help="Skip these of the suite's targets. A run that skips any "
                   "never moves the task's status.")
def task_verify(item_id, keep, bypass):
    """Run a task's Tier-0 verification suite.

    Discovers the task's .endless/tasks/<id>/verify.toml, runs its checks
    under a fresh temp working dir and isolated env (temp HOME and
    XDG_CONFIG_HOME, so the suite cannot touch your real home/config),
    normalizes the results to a CTRF report, prints a pass/fail summary, and
    exits 0 on all-pass / non-zero otherwise. With no id, verifies the current
    session's active task. Run it before `task confirm`/`task assume` to prove
    the task's acceptance criteria.

    The suite runs on every target it declares (`targets` in verify.toml, or
    the project's .endless/verify.toml), in parallel: `local` is this
    machine, and each other target is the SSH destination mapped to it under
    "verify": {"targets": {...}} in ~/.config/endless/config.json.
    """
    from endless.verify_cmd import run_verify
    names = tuple(n.strip() for b in bypass for n in b.split(",") if n.strip())
    run_verify(item_id, keep, names)


@task_cmd.command("confirm")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--outcome", default=None,
              help="Outcome — what was confirmed (inline)")
@click.option("--outcome-file", default=None,
              help="Load the outcome from a file")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
def task_complete(item_ids, outcome, outcome_file, allow_paths):
    """Confirm one or more tasks."""
    from endless.task_cmd import complete_item
    outcome = _resolve_content_flag(outcome, outcome_file, "outcome", allow_paths)
    for item_id in item_ids:
        complete_item(item_id, outcome=outcome)


@task_cmd.command("assume")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--outcome", default=None,
              help="Outcome — what was assumed (inline)")
@click.option("--outcome-file", default=None,
              help="Load the outcome from a file")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
def task_assume(item_ids, outcome, outcome_file, allow_paths):
    """Assume one or more tasks (believed complete, not yet verified)."""
    from endless.task_cmd import assume_item
    outcome = _resolve_content_flag(outcome, outcome_file, "outcome", allow_paths)
    for item_id in item_ids:
        assume_item(item_id, outcome=outcome)


@task_cmd.command("report")
@click.argument("item_id", type=TASK_ID, required=False)
@click.option("--draft-file", "draft_file", default=None,
              help="Path to your ENTIRE draft reply, as plain markdown.")
@click.option("--raw", "raw", is_flag=True, default=False,
              help="Print this session's most recent raw draft, unchanged.")
def task_report(item_id, draft_file, raw):
    """Minimize your draft reply into the message you are allowed to send.

    Write the reply you mean to send — exactly as you would send it, tables and
    code blocks and all — to a file, then run this command with --draft-file. An
    adversarial editor deletes what the user did not ask for, and its output is
    your entire final message. Send it verbatim. A Stop hook compares your final
    message against it and also blocks a turn that never ran this command at all.

    It is not a length limit: the objective is to delete what was not asked for,
    so a discussion the user asked for survives at whatever length it takes.

    Your draft is persisted. --raw prints it back unchanged, which is what makes
    an over-aggressive cut recoverable rather than lost.

    The task id is optional — pass it to attribute the report, omit it when you
    have nothing claimed. It does not change the task's status.

    You get ONE appeal per turn: re-run with a draft that argues for content the
    minimizer cut. The appeal is minimized too.

    Whether a Stop hook enforces any of this is the same per-project switch the
    loop uses, `minimizer` in `.endless/config.json`. Its resolved value here is
    printed below.
    """
    # The report channel is an always-main operation, for the same reason the
    # Stop hook that reads it is: `endless-go hook` calls PinMainDB
    # unconditionally, so a checkpoint written anywhere else is one the gate can
    # never see. Without this pin the two halves land on different databases
    # inside a self-dev worktree — the command arms the sandbox, the gate looks
    # in the main database, finds nothing, and blocks the turn as "never
    # reported". Worse, the E-1429 gate would refuse the bare invocation that
    # the SessionStart rule itself prints, so the instruction would be
    # unrunnable in the one repo that develops it.
    #
    # An explicit --db still wins: DBAwareGroup sets RESOLVED_CONFIG_DIR before
    # this body runs, making the pin a no-op. `--db sandbox` is how the E-1975
    # verify script drives the whole channel against a throwaway DB, which is
    # the only case that legitimately wants somewhere other than main.
    from endless import config
    config.default_db_to_main()
    from endless.report_cmd import report_item, show_raw
    if raw:
        if draft_file is not None:
            raise agent_help.no_report(
                "Pass either --raw or --draft-file, not both. Nothing was sent.",
                "Re-run with one of the two",
                text="Pass either --raw or --draft-file, not both.")
        show_raw()
        return
    if draft_file is None:
        raise agent_help.no_report(
            "--draft-file is required. Nothing was sent.",
            "Write the reply you were about to send to a file and re-run with "
            "--draft-file <path>",
            text=("--draft-file is required.\n"
                  "\n"
                  "  Write the reply you were about to send to a file and pass its path.\n"
                  "  Pass the whole thing — the minimizer decides what survives."))
    report_item(item_id, draft_file)


# Same reason as `minimizer`: the reader typed this command, so it is described
# in full — but where the channel is off, "a Stop hook compares your final
# message against it" is not true, and only the setting block says so.
task_report.governing_setting = help_settings.MINIMIZER


@task_cmd.command("decline")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--reason", required=True,
              help="Why this task is being declined (stored as outcome)")
def task_decline(item_ids, reason):
    """Decline one or more tasks (sets status=declined; reason required)."""
    from endless.task_cmd import decline_item
    for item_id in item_ids:
        decline_item(item_id, reason=reason)


@task_cmd.command("submit")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--complexity", default=None, type=ratings.CHOICES,
              help="Proposed complexity rating (low/medium/high)")
@click.option("--risk", default=None, type=ratings.CHOICES,
              help="Proposed risk rating (low/medium/high)")
@click.option("--becomes", default=None, type=click.Choice(PLAN_TARGET_TYPES),
              help="Plan tasks only: the proposed do type it becomes once approved")
def task_submit(item_ids, complexity, risk, becomes):
    """Submit one or more tasks (unplanned/revisit → submitted; needs a plan).

    Agent-set signal that a task has a plan ready for the user's review. A
    submitted task can already be claimed or spawned; a human may run
    `endless task approve` to record the review and reach `ready`.

    Submitting proposes both ratings — complexity and risk — for the user to
    ratify at approve, so it is refused while either is unrated. Pass them
    here, or set them first with `task update`.
    """
    from endless.task_cmd import submit_item
    for item_id in item_ids:
        submit_item(item_id, complexity=complexity, risk=risk, becomes=becomes)


@task_cmd.command("approve")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--complexity", default=None, type=ratings.CHOICES,
              help="Ratify with this complexity rating instead of the proposed one")
@click.option("--risk", default=None, type=ratings.CHOICES,
              help="Ratify with this risk rating instead of the proposed one")
@click.option("--include-plan-items", "include_plan_items", is_flag=True,
              help="Also approve every plan item not yet approved, as it stands")
@click.option("--becomes", default=None, type=click.Choice(PLAN_TARGET_TYPES),
              help="Plan tasks only: ratify this do type instead of the proposed one")
@click.option("--yes", "assume_yes", is_flag=True,
              help="Plan tasks only: send the new type's handoff to the planning "
                   "session without asking")
def task_approve(item_ids, complexity, risk, include_plan_items, becomes, assume_yes):
    """Approve one or more submitted tasks (submitted → ready).

    Records that a human reviewed the plan. It does not unlock spawning:
    `task spawn` and `task claim` accept a submitted task as they accept a
    ready one. Approving also ratifies the task's complexity and risk ratings, so an unrated task is
    refused — supply or override either rating here.

    A task with plan items is approved only once each item is: one at a time
    with `task plan approve`, or all at once with --include-plan-items.

    A plan task converts to the do type it was planned as (--becomes overrides
    the proposal), then the planning session is offered that type's handoff.
    """
    from endless.task_cmd import approve_item
    for item_id in item_ids:
        approve_item(item_id, complexity=complexity, risk=risk,
                     include_plan_items=include_plan_items,
                     becomes=becomes, assume_yes=assume_yes)


@task_cmd.command("complete")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--outcome", default=None,
              help="Findings / deliverable text, inline (required unless --outcome-file — IS the deliverable)")
@click.option("--outcome-file", default=None,
              help="Load the findings / deliverable from a file")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
def task_complete_cmd(item_ids, outcome, outcome_file, allow_paths):
    """Mark one or more tasks as `completed`.

    For findings-as-deliverable tasks (audits, research, reviews, etc.)
    whose deliverable is the outcome text itself, not behavior.
    Implementation tasks finish as `confirmed` or `assumed` instead
    (see `task confirm` / `task assume`).
    """
    from endless.task_cmd import mark_completed_item
    outcome = _resolve_content_flag(outcome, outcome_file, "outcome", allow_paths)
    if outcome is None:
        raise agent_help.no_report(
            "Provide --outcome or --outcome-file. Nothing was changed.",
            "Re-run with --outcome or --outcome-file",
            text="Provide --outcome or --outcome-file.")
    for item_id in item_ids:
        mark_completed_item(item_id, outcome=outcome)


@task_cmd.command("claim")
@click.argument("item_id", type=TASK_ID)
@click.option("--unattended", is_flag=True,
              help="Claim with no Claude session bound — manual work at a "
                   "terminal, a plain shell, cron. Distinct from the global "
                   "--no-session, which governs event attribution, not "
                   "binding.")
# E-2093: `--force` spelled two unrelated decisions and documented only one.
# Both halves are now named — `--unattended` above for the session half, an
# explicit status transition for the settled half — so the flag is on its way
# out. Hidden and warning for one release (it still does what it did), then
# deleted. It must NOT survive as an alias for either half: an alias that
# still spells two decisions is the defect.
@click.option("--out-of-order", "out_of_order", is_flag=True,
              help="Start it even though a task that should precede it is "
                   "unfinished. Those tasks are still listed.")
@click.option("--force", is_flag=True, hidden=True)
def task_claim(item_id, unattended, out_of_order, force):
    """Claim ownership of a task for this session."""
    from endless.task_cmd import claim_item
    claim_item(item_id, unattended=unattended, force=force,
               out_of_order=out_of_order)


@task_cmd.command("release")
@click.argument("item_id", type=TASK_ID, required=False, default=None)
@click.option("--ignore-missing", is_flag=True,
              help="When releasing a specific task ID, succeed with an info "
                   "message instead of erroring if no session has it claimed.")
def task_release(item_id, ignore_missing):
    """Release a session's claim on a task (defaults to current session's active task)."""
    from endless.task_cmd import release_item
    release_item(item_id, ignore_missing=ignore_missing)


@task_cmd.command("continue")
def task_continue():
    """Clear a pending epic-revisit prompt and carry on under the current plan.

    The only way out of the gate the hook opens when an ancestor epic goes to
    `revisit`: until the gate is cleared, every tool call in this session is
    blocked. To pause instead, run nothing — leaving the gate open IS pausing,
    and it clears itself once the epic leaves `revisit`. There is no `task
    pause`: its only distinguishing act would be an unbind, which the
    one-session-one-task invariant forbids.
    """
    from endless.task_cmd import continue_item
    continue_item()


@task_cmd.command("bind")
@click.argument("item_id", type=TASK_ID)
def task_bind(item_id):
    """Record this session as a task's owner, without changing its status.

    Bind sets `sessions.task_id`, which is the ownership record — write-once,
    and the only route back to this session's transcript. It is not a display
    field, though the tmux status row does read it.

    Unlike `claim` it changes nothing else: not the task's status, not a
    worktree, and not the session's own state (binding to an idle or
    waiting-on-you session leaves it as it was).

    Use it as the step before a claim: when you and your user are working out
    a task's plan together now, so it cannot be claimed yet, bind it, attach
    the plan, then claim it from the same session. Writes stay refused until
    then — bind creates no worktree.

    Or use it when the task's status should not move — typically one already
    `assumed` / `confirmed` / `unverified`. To resume WORKING such a task,
    reopen it and claim: `task update <id> --status revisit`, then
    `task claim <id>`.

    Run from a shell pane, it binds the one live Claude session in the same
    tmux window, and refuses when there is not exactly one.
    """
    from endless.task_cmd import bind_item
    bind_item(item_id)


@task_cmd.command("start", hidden=True)
@click.argument("item_id", type=TASK_ID, required=False, default=None)
def task_start_deprecated(item_id):
    """Deprecated stub for `task claim`, the verb that replaced it.

    Refuses to execute — prints the rename note and exits non-zero so the
    caller (agent or human) switches to the new verb instead of being
    silently enabled to keep using the old one.
    """
    raise agent_help.no_report(
        "`task start` was renamed to `task claim`. Nothing ran.",
        "Re-run as `endless task claim "
        + (f"E-{item_id}" if item_id is not None else "<id>") + "`",
        text=("`task start` was renamed to `task claim`.\n"
              "Run: endless task claim "
              + (f"E-{item_id}" if item_id is not None else "<id>")))


@task_cmd.command("move")
@click.argument("item_id", type=TASK_ID, required=False, default=None)
@click.option("--parent", type=TASK_ID, default=None,
              help="Target parent task ID to move under")
@click.option("--root", is_flag=True,
              help="Move to root (no parent)")
@click.option("--with-children", is_flag=True,
              help="Move the task and all its descendants")
@click.option("--children-of", type=TASK_ID, default=None,
              help="Move children of this task instead")
def task_move(item_id, parent, root, with_children, children_of):
    """Move a task to a new parent or to root."""
    from endless.task_cmd import move_task
    move_task(item_id=item_id, parent=parent, root=root,
              with_children=with_children, children_of=children_of)


@task_cmd.command("handoff")
@click.argument("item_id", type=TASK_ID)
def task_handoff(item_id):
    """Render the spawn handoff for a task (the text spawn pastes)."""
    from endless.task_cmd import show_handoff
    show_handoff(item_id)


@task_cmd.command("spawn")
@click.argument("item_id", type=TASK_ID)
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--permission-mode", "permission_mode", default="auto",
              help="claude --permission-mode for the spawned session "
                   "(default: auto). Foreground spawns only.")
@click.option("--model", default=None,
              help="claude --model for the spawned session (optional). "
                   "Foreground spawns only.")
@click.option("--name", "session_name", default=None,
              help="claude --name for the spawned session. Defaults to "
                   "e-NNNN, the task id. "
                   "Foreground spawns only.")
@click.option("--worktree", default=None,
              help="cd to this path (e.g. a git worktree) before launching "
                   "claude, instead of the spawn-created task worktree. The "
                   "spawned session reads .claude/settings.json from this "
                   "directory, so a worktree-local hook override (see "
                   "'just claude-settings-init') applies.")
# E-2234: focus and placement. --to-* name where the window's tab lands among
# the session's windows; they are mutually exclusive and default to --to-first.
@click.option("--no-refocus", "no_refocus", is_flag=True,
              help="Open the window without switching to it; the current "
                   "window stays selected.")
@click.option("--to-first", "to_first", is_flag=True,
              help="Put the window's tab before every existing window "
                   "(the default).")
@click.option("--to-last", "to_last", is_flag=True,
              help="Put the window's tab after every existing window.")
@click.option("--to-left", "to_left", is_flag=True,
              help="Put the window's tab just before the session's active "
                   "window.")
@click.option("--to-right", "to_right", is_flag=True,
              help="Put the window's tab just after the session's active "
                   "window.")
@click.option("--tmux-session", "tmux_session", default=None, metavar="NAME",
              help="Open the window in the tmux session with exactly this "
                   "name, instead of your own. Refused if none exists.")
# E-2093: deprecated alongside `claim --force`, which it mirrored. Two verbs
# disagreeing about what one flag meant is the condition that made it reachable
# as a catch-all. Hidden and warning for one release, then deleted; the
# settled-status refusal now names the reopen route instead.
@click.option("--force", is_flag=True, hidden=True)
# E-1968 retired --reopen. Its only capability the navigation verbs lacked was
# changing task status, and `session goto --resume --revisit` now provides that
# on the verb that already resumes the session which did the work — a strictly
# better outcome than spawning a fresh session with a rendered summary of it.
# Kept hidden and refusing (the `task start` precedent) so muscle memory gets an
# answer rather than "no such option". --new-session and --print-decision were
# --reopen-only modifiers; they stay accepted-and-hidden purely so a combined
# invocation reaches the --reopen message instead of a click parse error.
@click.option("--reopen", is_flag=True, hidden=True)
@click.option("--print-decision", is_flag=True, hidden=True)
# --bg dispatched the agent headless via `claude --bg`, and --attach opened a
# tmux window onto one. E-2074 removed background agents outright; both flags
# stay accepted-and-hidden, refusing with an explanation, for the same reason
# --reopen does above — muscle memory deserves an answer, not a parse error.
@click.option("--bg", is_flag=True, hidden=True)
@click.option("--attach", is_flag=True, hidden=True)
@click.option("--new-session", is_flag=True, hidden=True)
# E-1814: the auto-spawn job's own flag, hidden because a person never passes
# it. --auto opens the window detached and marks it auto-spawned. The window
# opens in the task-session server's tasks session, as every spawn's does.
@click.option("--auto", "auto", is_flag=True, hidden=True)
@click.option("--out-of-order", "out_of_order", is_flag=True,
              help="Start it even though a task that should precede it is "
                   "unfinished. Those tasks are still listed.")
@click.option("--allow-open-questions", "allow_open_questions", is_flag=True,
              help="Start it with its questions still open. Each is listed.")
def task_spawn(item_id, project, permission_mode, model, session_name,
               worktree, no_refocus, to_first, to_last, to_left, to_right,
               tmux_session, force, reopen, print_decision, bg, attach,
               new_session, auto, out_of_order,
               allow_open_questions):
    """Spawn Claude working on a task in a new tmux window.

    Spawns launch Claude as the tmux window's command and deliver the
    handoff (generated from the template — no stored prompt) as claude's
    positional prompt argument. Spawned sessions default to --permission-mode
    auto.

    Spawn always starts a NEW session. To pick up work a prior session already
    did, resume that session instead: `endless session goto <ref> --resume`.
    """
    if reopen or new_session or print_decision:
        raise agent_help.no_report(
            "`task spawn --reopen` is retired. Nothing ran.",
            f"Re-run as `endless session goto E-{item_id} --resume --revisit` "
            "(--no-revisit to read it back without reopening the task)",
            text=(
            "`task spawn --reopen` is retired. Spawning a fresh "
            "session on reopened work threw away the session that did it.\n"
            "Reopen and continue in that session instead:\n"
            f"    endless session goto E-{item_id} --resume --revisit\n"
            "  (--no-revisit instead, to read it back without reopening the "
            "task.)\n"
            "--new-session and --print-decision went with it; they only ever "
            "modified --reopen."))
    if bg or attach:
        raise agent_help.no_report(
            "`task spawn --bg` and `--attach` are retired. Nothing ran.",
            f"Re-run as `endless task spawn E-{item_id}` without --bg/--attach",
            text=(
            "`task spawn --bg` and `--attach` are retired: Endless no longer "
            "supports background agents. They never became as reliable as "
            "tmux-hosted sessions, and every surface that read them is gone.\n"
            "Spawn a tmux-hosted session instead:\n"
            f"    endless task spawn E-{item_id}"))
    chosen = [name for name, on in (("first", to_first), ("last", to_last),
                                     ("left", to_left), ("right", to_right))
              if on]
    if len(chosen) > 1:
        raise agent_help.no_report(
            "--to-first, --to-last, --to-left and --to-right are mutually "
            "exclusive; got " + ", ".join(f"--to-{n}" for n in chosen)
            + ". Nothing ran.",
            "Pass at most one --to-* flag and retry", exit_code=2)
    from endless.task_cmd import spawn_plan
    spawn_plan(item_id, project_name=project,
               worktree=worktree, force=force,
               permission_mode=permission_mode, model=model,
               name=session_name, auto=auto,
               no_refocus=no_refocus,
               placement=chosen[0] if chosen else "first",
               tmux_session=tmux_session, out_of_order=out_of_order,
               allow_open_questions=allow_open_questions)


@task_cmd.command("prime")
@click.argument("item_id", type=TASK_ID)
@click.option("--permission-mode", "permission_mode", default="auto",
              help="claude --permission-mode for the primed session (default: auto).")
@click.option("--model", default=None,
              help="claude --model for the primed session (optional).")
# The prime job's own flags (E-1994), hidden for task spawn's reason: --auto
# says the job asked rather than a person.
@click.option("--auto", "auto", is_flag=True, hidden=True)
@click.option("--placement", "placement", default="first", hidden=True,
              type=click.Choice(["first", "last", "left", "right"]))
@click.option("--out-of-order", "out_of_order", is_flag=True,
              help="Start it even though a task that should precede it is "
                   "unfinished. Those tasks are still listed.")
def task_prime(item_id, permission_mode, model, auto, placement,
               out_of_order):
    """Start a session that reads a task in now and waits for you.

    The session reads the plan and the code — drafting a plan first when the
    task has none — writes every question it cannot answer to the task, then
    marks itself primed and holds. Resume it when you are ready; its context
    is already loaded and its questions already asked.

    The task is not claimed and its status does not change: resuming the
    session and running `task claim` is what starts it.
    """
    from endless.task_cmd import prime_task
    prime_task(item_id, permission_mode=permission_mode, model=model,
               auto=auto, placement=placement,
               out_of_order=out_of_order)


@task_cmd.command("reopen")
@click.argument("item_id", type=TASK_ID)
@click.option("--by", "by", default=None,
              help="On a `landed` task: 'user', recording that the user approved "
                   "the reopen. Required when an agent runs it.")
def task_reopen(item_id, by):
    """Reopen a terminal-status task back to `revisit`, or a landed task to
    `underway` for code its post-land work needs.

    Flips assumed/confirmed/completed → revisit — the status for work
    whose prior judgment no longer holds, whether that is a stale plan or
    something that shipped and turned out wrong.

    On a `landed` task whose branch has code since the land, flips landed →
    underway in place: same worktree, same session, same approved
    plan, to reconcile, verify and land again. The user approves it; an agent
    relaying that approval passes --by user. See `endless guide
    tasks/post-land`.

    Task state only. It creates no worktree, and it LEAVES ANY EXISTING
    session→task binding INTACT: the session that worked the task is still
    reachable with `endless session goto E-<id> --resume` afterwards. Pick the
    work back up with that (add --revisit to reopen and continue in one step).
    """
    from endless.task_cmd import reopen_item
    reopen_item(item_id, by)


@task_cmd.command("link")
@click.argument("source_id", type=TASK_ID)
@click.option("--to", "target", type=TASK_OR_DECISION_ID, required=True,
              help="Target ID (E-NN for a task, ED-NN for a decision)")
@click.option("--type", "dep_type", required=True,
              help="Relation type — legal set depends on target kind "
                   "(task→task: blocks, blocked_by, precedes, preceded_by, "
                   "conflicts_with, ships_in, ships, implements, implemented_by, "
                   "supersedes, superseded_by, duplicates, duplicated_by, "
                   "documents, documented_by, "
                   "cleans_up, cleaned_up_by, split_from, split_into, relates_to; "
                   "task→decision: implements, cleans_up, documents, relates_to)")
def task_link(source_id, target, dep_type):
    """Create a typed relation from a task to a task or decision."""
    target_kind, target_id = target
    if target_kind == "decision":
        from endless.decision_cmd import link_task_to_decision
        link_task_to_decision(source_id, target_id, dep_type)
    else:
        from endless.task_cmd import link_tasks
        link_tasks(source_id, target_id, dep_type)


@task_cmd.command("unlink")
@click.argument("source_id", type=TASK_ID)
@click.option("--to", "target", type=TASK_OR_DECISION_ID, required=True,
              help="Target ID (E-NN for a task, ED-NN for a decision)")
@click.option("--type", "dep_type", default=None,
              help="Relation type to remove (omit to auto-detect when unambiguous)")
def task_unlink(source_id, target, dep_type):
    """Remove a typed relation from a task to a task or decision."""
    target_kind, target_id = target
    if target_kind == "decision":
        from endless.decision_cmd import unlink_task_from_decision
        unlink_task_from_decision(source_id, target_id, dep_type)
    else:
        from endless.task_cmd import unlink_tasks
        unlink_tasks(source_id, target_id, dep_type)


@task_cmd.command("block")
@click.argument("item_id", type=TASK_ID)
@click.option("--by", "blocker_id", type=TASK_ID, required=True,
              help="Task ID that blocks this task")
def task_block(item_id, blocker_id):
    """Record that a task is blocked by another task. Shortcut for `link --type blocked_by`."""
    from endless.task_cmd import link_tasks
    link_tasks(item_id, blocker_id, "blocked_by")


@task_cmd.command("supersede")
@click.argument("item_id", type=TASK_ID)
@click.option("--by", "successor_id", type=TASK_ID, required=True,
              help="Task ID that supersedes this task")
@click.option("--status", "new_status", default=None,
              type=click.Choice(statuses.get("terminal")),
              help="Status to set on the superseded task. Default: 'superseded' "
                   "— the successor is the point — except on work "
                   "already reported "
                   f"({'/'.join(statuses.get('reported'))}), which keeps the "
                   "status it earned — "
                   "the supersession is the relation, not a status that reads "
                   "as 'never happened'.")
@click.option("--outcome", default=None,
              help="Outcome — why this was superseded (inline). Required: the relation names the successor, not the reason. Exempt only when the superseded task was already reported and keeps the status it earned.")
@click.option("--outcome-file", default=None,
              help="Load the outcome from a file")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
def task_supersede(item_id, successor_id, new_status, outcome, outcome_file, allow_paths):
    """Mark a task as superseded by another task, recording a superseded_by relation.

    The superseded task's status defaults to 'superseded', but work already
    reported keeps the status it earned — see --status.

    --outcome is required whenever the superseded task is being abandoned, which
    is every case but that one: the relation records WHAT took the work over,
    and a later reader still needs to know WHY it was handed on.
    """
    from endless.task_cmd import supersede_task
    outcome = _resolve_content_flag(outcome, outcome_file, "outcome", allow_paths)
    supersede_task(item_id, successor_id, status=new_status, outcome=outcome)


# E-2189: `task replace` was this command's name until the relation it records
# was renamed with it. Kept as a WORKING alias, hidden, because agent muscle
# memory and years of lessons and task text say `task replace`, and unlike a
# retired flag the old verb spells exactly one decision. A copy rather than
# add_command(name=...), since `hidden` belongs to the command object and the
# primary name must stay listed.
_task_replace_alias = copy.copy(task_supersede)
_task_replace_alias.hidden = True
task_cmd.add_command(_task_replace_alias, name="replace")


@task_cmd.command("unblock")
@click.argument("item_id", type=TASK_ID)
@click.option("--by", "blocker_id", type=TASK_ID, required=True,
              help="Task ID to remove as blocker")
def task_unblock(item_id, blocker_id):
    """Remove a blocking dependency between tasks."""
    from endless.task_cmd import unlink_tasks
    unlink_tasks(item_id, blocker_id, "blocked_by")


@task_cmd.command("deps")
@click.argument("item_id", type=TASK_ID)
@output_options(json_help="JSON output — the task and its links array")
def task_deps(item_id, agent, as_json):
    """Show all relations for a task. Alias of `task relations`."""
    from endless.task_cmd import show_relations
    show_relations(item_id, agent=agent, as_json=as_json)


@task_cmd.command("relations")
@click.argument("item_id", type=TASK_ID)
@output_options(json_help="JSON output — the task and its links array")
def task_relations(item_id, agent, as_json):
    """Show all of a task's relations under a single 'Links:' section."""
    from endless.task_cmd import show_relations
    show_relations(item_id, agent=agent, as_json=as_json)


@task_cmd.command("sessions")
@click.argument("item_id", type=TASK_ID)
@click.option("--all", "include_ended", is_flag=True,
              help="Include sessions that have ended")
@output_options(json_help="JSON output — the task and its sessions array")
def task_sessions(item_id, include_ended, agent, as_json):
    """List the sessions holding a task and whether each is live.

    One row per session that claimed, bound, touched, filed, revisited or
    referenced the task: its relation, its state, the observed tmux liveness of its pane
    (live, dead, unknown or unbound — a row can read `working` while its pane is
    dead), the pane when live, and whether the task is the session's own or
    only its current focus. Ended sessions are omitted unless --all.
    """
    from endless.task_cmd import show_task_sessions
    show_task_sessions(item_id, include_ended=include_ended,
                       agent=agent, as_json=as_json)


@task_cmd.group("plan")
def task_plan_group():
    """Manage a task's plan items: one-line statements of what will be true.

    Items are numbered P1, P2, … within their task and never renumbered. A
    `deliverable` states what the work makes true; an `exclusion` states what
    the task will not do or change. Rules: endless guide tasks.
    """


@task_plan_group.command("add")
@click.argument("item_id", type=TASK_ID)
@click.argument("statement")
@click.option("--kind", type=click.Choice(["deliverable", "exclusion"]),
              default="deliverable", help="deliverable (default) or exclusion")
@click.option("--verify", default=None, help="How to tell the item is true")
@click.option("--detail", default=None, help="A short note on the item")
@click.option("--post-land", "post_land", is_flag=True,
              help="The item's work needs the landed, installed result and "
                   "produces no code (endless guide tasks/post-land)")
def task_plan_add(item_id, statement, kind, verify, detail, post_land):
    """Add one plan item. While the task is underway it is a grown item."""
    from endless import plan_items
    op = {"op": "add", "kind": kind, "statement": statement.strip()}
    if post_land:
        op["post_land"] = True
    if verify:
        op["verify"] = verify
    if detail:
        op["detail"] = detail
    plan_items.emit_ops(item_id, [op])


@task_plan_group.command("edit")
@click.argument("item_id", type=TASK_ID)
@click.argument("item")
@click.option("--statement", default=None, help="New one-line statement")
@click.option("--kind", type=click.Choice(["deliverable", "exclusion"]), default=None)
@click.option("--verify", default=None, help="New verify text ('' clears)")
@click.option("--detail", default=None, help="New detail text ('' clears)")
@click.option("--post-land/--no-post-land", "post_land", default=None,
              help="Mark (or unmark) the item post-land: its work needs the "
                   "landed, installed result and produces no code")
def task_plan_edit(item_id, item, statement, kind, verify, detail, post_land):
    """Edit one plan item, named P<n>.

    Editing an approved item is allowed at any status before `unverified`, but
    the change must be re-approved before the task can be handed over.
    """
    from endless import plan_items
    op = {"op": "edit", "seq": plan_items.parse_label(item)}
    for k, v in (("statement", statement), ("kind", kind), ("verify", verify), ("detail", detail)):
        if v is not None:
            op[k] = v.strip()
    if post_land is not None:
        op["post_land"] = post_land
    plan_items.emit_ops(item_id, [op])


@task_plan_group.command("withdraw")
@click.argument("item_id", type=TASK_ID)
@click.argument("items", nargs=-1, required=True)
def task_plan_withdraw(item_id, items):
    """Withdraw plan items, named P<n>. Their numbers are never reused."""
    from endless import plan_items
    plan_items.withdraw(item_id, [plan_items.parse_label(i) for i in items])


@task_plan_group.command("approve")
@click.argument("item_id", type=TASK_ID)
@click.argument("items", nargs=-1, required=True)
def task_plan_approve(item_id, items):
    """Approve plan items, named P<n>, as they stand — the user's review.

    Spawn needs every active item approved. A withdrawn item named has its
    withdrawal accepted. The task itself is approved with `task approve`.
    """
    from endless import plan_items
    plan_items.approve(item_id, items)


@task_plan_group.command("move")
@click.argument("item_id", type=TASK_ID)
@click.argument("item")
@click.argument("position", type=click.IntRange(min=1))
def task_plan_move(item_id, item, position):
    """Move a plan item to a 1-based POSITION in the list. Display order only."""
    from endless import plan_items
    seq = plan_items.parse_label(item)
    rows = plan_items.items(item_id)
    order = [r["seq"] for r in rows if r["seq"] != seq]
    if len(order) == len(rows):
        raise agent_help.no_report(f"E-{item_id} has no active plan item {item}.",
                                   "Name an item `endless task plan list` shows")
    order.insert(min(position, len(order) + 1) - 1, seq)
    base = max([r["sort_order"] for r in plan_items.items(item_id, all_items=True)] or [0])
    plan_items.emit_ops(item_id, [{"op": "move", "seq": s, "sort_order": base + i}
                                  for i, s in enumerate(order, 1)])


@task_plan_group.command("list")
@click.argument("item_id", type=TASK_ID)
@click.option("--all", "all_items", is_flag=True, help="Include withdrawn items")
@output_options(agent=False, json_help="JSON output — the items with their latest verdicts")
def task_plan_list(item_id, all_items, as_json):
    """List a task's plan items with their latest verdicts."""
    from endless import plan_items
    plan_items.list_items(item_id, all_items, as_json)


@task_cmd.command("reconcile")
@click.argument("item_id", type=TASK_ID)
@click.option("--file", "file_path", default=None,
              help="The reconciliation: one [[entry]] table per active item")
def task_reconcile(item_id, file_path):
    """Reconcile finished work against the task's plan items.

    Without --file: show every item, its earlier verdict and answer, what
    changed since the last reconciliation, and a file to fill in. With --file:
    record it, file a kind-tagged question for each discrepancy, and list them.
    Run after implementing and before setting the task to `unverified`.

    On a `landed` task it is the post-land reconcile: it takes entries for
    post-land items only, and the one that leaves none open moves the task to
    `assumed` (endless guide tasks/post-land).
    """
    from endless import plan_items
    if file_path is None:
        plan_items.show_reconcile_context(item_id)
    else:
        plan_items.reconcile(item_id, file_path)


@main.group("decision")
def decision_cmd():
    """Manage project decisions."""
    pass


@decision_cmd.command("list")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--all", "show_all", is_flag=True,
              help="Show decisions from all projects")
@click.option("--sort", default=None,
              type=click.Choice(["id", "created", "title"]),
              help="Sort by column (default: id)")
@output_options()
@rowcap.limit_options
def decision_list(project, show_all, sort, agent, as_json, limit, no_limit):
    """List decisions for a project."""
    from endless.decision_cmd import list_decisions
    list_decisions(project_name=project, show_all=show_all,
                   sort_by=sort, agent=agent, as_json=as_json,
                   limit=limit, no_limit=no_limit)


@decision_cmd.command("add")
@click.argument("title")
@click.option("--description", default=None,
              help="Longer description of the decision (inline)")
@click.option("--description-file", default=None,
              help="Load the decision description from a file")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--about", "about_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this decision documents (repeatable; soft link)")
@click.option("--decides", "decides_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that implement this decision (repeatable; hard link)")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
def decision_add(title, description, description_file, project, about_ids, decides_ids, allow_paths):
    """Record a decision (starts as `proposed`)."""
    from endless.decision_cmd import add_decision
    description = _resolve_content_flag(description, description_file, "description", allow_paths)
    add_decision(
        title,
        description=description,
        project_name=project,
        about_task_ids=tuple(about_ids),
        decides_task_ids=tuple(decides_ids),
    )


@decision_cmd.command("update")
@click.argument("item_id", type=DECISION_ID)
@click.option("--title", default=None,
              help="New title for the decision")
@click.option("--description", default=None,
              help="New description (inline; replaces the existing description)")
@click.option("--description-file", default=None,
              help="Load the new description from a file")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
@click.option("--clear", "clear_fields", multiple=True,
              type=click.Choice(["description"]),
              help="Erase the description, naming it. --description-file refuses an "
                   "empty file, so this is the deliberate way to empty it. Conflicts "
                   "with --description/--description-file.")
def decision_update(item_id, title, description, description_file, allow_paths, clear_fields):
    """Edit a decision's title and/or description in place (no new ID)."""
    from endless.decision_cmd import update_decision
    resolved = _apply_clear_flags(clear_fields, {
        "description": _resolve_content_flag(description, description_file, "description", allow_paths, clearable=True),
    })
    update_decision(item_id, title=title, description=resolved["description"])


@decision_cmd.command("show")
@click.argument("item_ids", type=DECISION_ID, nargs=-1, required=True)
@output_options()
def decision_show(item_ids, agent, as_json):
    """Show detail for one or more decisions."""
    from endless.decision_cmd import detail_decision
    for item_id in item_ids:
        detail_decision(item_id, agent=agent, as_json=as_json)


@decision_cmd.command("accept")
@click.argument("item_ids", type=DECISION_ID, nargs=-1, required=True)
def decision_accept(item_ids):
    """Accept one or more decisions (proposed → accepted)."""
    from endless.decision_cmd import accept_decision
    for item_id in item_ids:
        accept_decision(item_id)


@decision_cmd.command("reject")
@click.argument("item_ids", type=DECISION_ID, nargs=-1, required=True)
@click.option("--reason", required=True,
              help="Why this decision is being rejected (stored on the row)")
def decision_reject(item_ids, reason):
    """Reject one or more decisions (proposed → rejected) with a stored reason."""
    from endless.decision_cmd import reject_decision
    for item_id in item_ids:
        reject_decision(item_id, reason)


@decision_cmd.command("unaccept")
@click.argument("item_ids", type=DECISION_ID, nargs=-1, required=True)
def decision_unaccept(item_ids):
    """Undo an accept (accepted → proposed)."""
    from endless.decision_cmd import unaccept_decision
    for item_id in item_ids:
        unaccept_decision(item_id)


@decision_cmd.command("unreject")
@click.argument("item_ids", type=DECISION_ID, nargs=-1, required=True)
def decision_unreject(item_ids):
    """Undo a reject (rejected → proposed); clears the stored reason."""
    from endless.decision_cmd import unreject_decision
    for item_id in item_ids:
        unreject_decision(item_id)


@decision_cmd.command("reconsider")
@click.argument("item_ids", type=DECISION_ID, nargs=-1, required=True)
def decision_reconsider(item_ids):
    """Undo whichever terminal status applies (accepted|rejected → proposed).

    Convenience over `unaccept` / `unreject`. Those name the status they undo
    and refuse if it doesn't match; this one doesn't check.
    """
    from endless.decision_cmd import reconsider_decision
    for item_id in item_ids:
        reconsider_decision(item_id)


@decision_cmd.command("supersede")
@click.argument("item_id", type=DECISION_ID)
@click.option("--by", "by_id", type=DECISION_ID, required=True,
              help="The decision that takes over (ED-NN)")
def decision_supersede(item_id, by_id):
    """Retire a decision in favor of a newer one (accepted -> superseded).

    Records a `supersedes` relation naming the replacement, so the successor
    is on the record and not just implied.
    """
    from endless.decision_cmd import supersede_decision
    supersede_decision(item_id, by_id)


@decision_cmd.command("obsolete")
@click.argument("item_ids", type=DECISION_ID, nargs=-1, required=True)
@click.option("--reason", required=True,
              help="What went away that this decision governed (stored on the row)")
def decision_obsolete(item_ids, reason):
    """Retire a decision with no replacement (accepted -> obsolete).

    For a decision that stopped applying because the code, feature or
    constraint it governed is simply gone. If a newer decision took over
    instead, use `decision supersede` so the successor is named.
    """
    from endless.decision_cmd import obsolete_decision
    for item_id in item_ids:
        obsolete_decision(item_id, reason)


@decision_cmd.command("reinstate")
@click.argument("item_ids", type=DECISION_ID, nargs=-1, required=True)
def decision_reinstate(item_ids):
    """Put a retired decision back in force (superseded|obsolete -> accepted).

    Drops the `supersedes` relation and clears the stored obsolete reason.
    For correcting the record; a decision rightly retired and genuinely back
    in force is better recorded as a new decision.
    """
    from endless.decision_cmd import reinstate_decision
    for item_id in item_ids:
        reinstate_decision(item_id)


@decision_cmd.command("link")
@click.argument("source_id", type=DECISION_ID)
@click.option("--to", "target", type=TASK_OR_DECISION_ID, required=True,
              help="Target ID (E-NN for a task, ED-NN for a decision)")
@click.option("--type", "relation_type", required=True,
              help="Relation type — legal set depends on the pair "
                   "(decision→decision: supersedes, reverses, modifies, "
                   "documents, relates_to)")
def decision_link(source_id, target, relation_type):
    """Link a decision to a task or another decision."""
    from endless.decision_cmd import link_decision
    target_kind, target_id = target
    link_decision(source_id, target_kind, target_id, relation_type)


@decision_cmd.command("unlink")
@click.argument("source_id", type=DECISION_ID)
@click.option("--to", "target", type=TASK_OR_DECISION_ID, required=True,
              help="Target ID (E-NN for a task, ED-NN for a decision)")
@click.option("--type", "relation_type", default=None,
              help="Relation type to remove (omit to auto-detect when unambiguous)")
def decision_unlink(source_id, target, relation_type):
    """Remove a decision-sourced relation."""
    from endless.decision_cmd import unlink_decision
    target_kind, target_id = target
    unlink_decision(source_id, target_kind, target_id, relation_type)


@main.group("epic")
def epic_cmd():
    """Manage epics — task-tree items of type `epic`.

    A thin convenience surface over `endless task ... --type epic`. Either form
    works; `endless epic` is the shorter human-facing alias.
    """
    pass


@epic_cmd.command("add")
@click.argument("title")
@click.option("--description", default=None,
              help="Longer description of the epic (inline)")
@click.option("--description-file", default=None,
              help="Load the epic description from a file")
@retired_content_options("text", "plan")
@click.option("--plan", "plan_text", default=None,
              help="Full implementation plan (inline)")
@click.option("--plan-file", default=None,
              help="Load the full implementation plan from a file")
@click.option("--phase", default="now",
              type=click.Choice(["urgent", "now", "next", "later", "maybe"]),
              help="Phase: urgent, now, next, later, maybe (default: now)")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--parent", type=TASK_ID, default=None,
              help="Parent task ID to add under")
@click.option("--after", type=TASK_ID, default=None,
              help="Insert after this task ID")
@click.option("--status", default=None,
              type=click.Choice(TASK_STATUSES),
              help="Initial status (default: unplanned, or submitted with a plan)")
@click.option("--force", is_flag=True,
              help="Bypass title validation")
@click.option("--blocks", "blocks_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this new epic blocks (repeatable)")
@click.option("--blocked-by", "blocked_by_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that block this new epic (repeatable)")
@click.option("--relates-to", "relates_to_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) related to this new epic (repeatable)")
@click.option("--implements", "implements_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that this new epic implements (repeatable)")
@click.option("--cleans-up", "cleans_up_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that this new epic cleans up after (repeatable)")
@click.option("--cleaned-up-by", "cleaned_up_by_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) that clean up after this new epic (repeatable)")
@click.option("--duplicates", "duplicates_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this new epic duplicates — same concern, already "
                   "filed (repeatable)")
@click.option("--supersedes", "supersedes_ids", type=TASK_ID, multiple=True,
              help="Task ID(s) this new epic supersedes (repeatable). Records the "
                   "relation only; use `task supersede <old> --by <new>` to also "
                   "close the superseded task.")
# E-2189: renamed with the relation it records.
@retired_option("--replaces", "--supersedes")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
def epic_add(title, description, description_file, plan_text, plan_file, phase, project,
             parent, after, status, force,
             blocks_ids, blocked_by_ids, relates_to_ids, implements_ids,
             cleans_up_ids, cleaned_up_by_ids, duplicates_ids, supersedes_ids,
             allow_paths):
    """Add an epic (a task with type=epic)."""
    from endless.epic_cmd import add_epic
    from endless.task_cmd import link_tasks
    description = _resolve_content_flag(description, description_file, "description", allow_paths)
    plan_text = _resolve_content_flag(plan_text, plan_file, "plan", allow_paths)
    new_id = add_epic(title, description=description, plan=plan_text,
                      phase=phase, project_name=project, after=after,
                      parent_id=parent, status=status, force=force)
    if new_id is None:
        return
    for tid in blocks_ids:
        link_tasks(new_id, tid, "blocks")
    for tid in blocked_by_ids:
        link_tasks(new_id, tid, "blocked_by")
    for tid in relates_to_ids:
        link_tasks(new_id, tid, "relates_to")
    for tid in implements_ids:
        link_tasks(new_id, tid, "implements")
    for tid in cleans_up_ids:
        link_tasks(new_id, tid, "cleans_up")
    for tid in cleaned_up_by_ids:
        link_tasks(new_id, tid, "cleaned_up_by")
    for tid in duplicates_ids:
        link_tasks(new_id, tid, "duplicates")
    for tid in supersedes_ids:
        link_tasks(new_id, tid, "supersedes")


@epic_cmd.command("list")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--all", "show_all", is_flag=True,
              help="Include confirmed items")
@click.option("--status", default=None,
              type=MultiChoice(TASK_STATUSES),
              help="Filter by status (comma-separated, e.g. unplanned,ready)")
@click.option("--phase", default=None,
              type=click.Choice(["urgent", "now", "next", "later", "maybe"]),
              help="Filter by phase")
@click.option("--parent", "parent_id", default=None,
              help="Filter to children of this task (e.g. E-101), or 'none' for root tasks")
@click.option("--sort", default=None,
              type=click.Choice(["id", "status", "phase", "complexity", "risk", "created", "title"]),
              help="Sort by column (default: id)")
@output_options()
@rowcap.limit_options
def epic_list(project, show_all, status, phase, parent_id, sort,
              agent, as_json, limit, no_limit):
    """List epics for a project."""
    from endless.epic_cmd import list_epics
    from endless.task_cmd import parse_parent_filter
    parent_val = parse_parent_filter(parent_id) if parent_id else None
    list_epics(project_name=project, show_all=show_all,
               status_filter=status, phase_filter=phase,
               parent_id=parent_val,
               sort_by=sort, agent=agent, as_json=as_json,
               limit=limit, no_limit=no_limit)


@epic_cmd.command("show")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--no-description", is_flag=True,
              help="Hide description")
@click.option("--context", "show_context", is_flag=True,
              help="Show the context field — why the task exists (renders "
                   "directly after the description)")
@click.option("--analysis", "show_analysis", is_flag=True,
              help="Show analysis field")
@retired_option("--text", "--plan", is_flag=True)
@click.option("--plan", "show_plan_field", is_flag=True,
              help="Show plan field")
@click.option("--no-children", is_flag=True,
              help="Hide child tasks (shown by default)")
@click.option("--outcome", "show_outcome", is_flag=True,
              help="Show the full outcome field (hidden by default; a "
                   "char-count placeholder shows otherwise)")
@click.option("--reason", "show_reason", is_flag=True,
              help="Show the full reason field — why the epic ended")
@click.option("--notes", "show_notes", is_flag=True,
              help="Show the full notes field")
@click.option("--all-fields", "all_fields", is_flag=True,
              help="Show every content section (description, context, analysis, plan, "
                   "outcome, reason, notes, children)")
@output_options()
def epic_show(item_ids, no_description, show_context, show_analysis, show_plan_field,
              no_children, show_outcome, show_reason, show_notes, all_fields,
              agent, as_json):
    """Show detail for one or more epics (children shown by default)."""
    from endless.epic_cmd import show_epic
    show_children = not no_children or all_fields
    show_content = _shown_content(
        all_fields, context=show_context, analysis=show_analysis, plan=show_plan_field,
        outcome=show_outcome, reason=show_reason, notes=show_notes)
    for item_id in item_ids:
        show_epic(item_id, show_description=not no_description,
                  show_content=show_content, show_children=show_children,
                  agent=agent, as_json=as_json)


@epic_cmd.command("update")
@click.argument("item_ids", type=TASK_ID, nargs=-1, required=True)
@click.option("--status", default=None, help=TASK_STATUS_HELP)
@click.option("--title", default=None,
              help="New title: WHAT, ≤60 chars, no task ids")
@click.option("--description", default=None,
              help="New description: WHAT the task is, ≤256 chars, one line, "
                   "no task ids (inline)")
@click.option("--description-file", default=None,
              help="Load the new description from a file")
@retired_content_options("text", "plan")
@click.option("--plan", "plan_text", default=None,
              help="Full implementation plan (inline)")
@click.option("--plan-file", default=None,
              help="Load the full implementation plan from a file")
@click.option("--parent", type=TASK_ID, default=None,
              help="Set parent task ID (0 to make root)")
@click.option("--phase", default=None,
              type=click.Choice(["urgent", "now", "next", "later", "maybe"]),
              help="Phase: urgent, now, next, later, maybe")
@click.option("--context", "context_text", default=None,
              help="Context (inline) — why the task exists: how things work "
                   "today, what prompted it, the evidence. Never how.")
@click.option("--context-file", default=None,
              help="Load the context content from a file")
@click.option("--analysis", "analysis_text", default=None,
              help="Analysis content (inline)")
@click.option("--analysis-file", default=None,
              help="Load the analysis content from a file")
@click.option("--force", is_flag=True,
              help="Bypass title validation")
@click.option("--outcome", default=None,
              help="Outcome / reason for status (inline; required by any status that abandons the task: declined, obsolete, superseded)")
@click.option("--outcome-file", default=None,
              help="Load the outcome from a file")
@click.option("--reason", default=None,
              help="Why the epic ended (inline; required by declined, obsolete, "
                   "superseded)")
@click.option("--reason-file", default=None,
              help="Load the reason from a file")
@click.option("--notes", "notes_text", default=None,
              help="Notes (inline) — replaces the epic's notes")
@click.option("--notes-file", default=None,
              help="Load the notes from a file")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
@click.option("--clear", "clear_fields", multiple=True,
              type=click.Choice(EPIC_CLEARABLE_CONTENT_FIELDS),
              help="Erase a content field, naming it (repeatable). --<field>-file "
                   "refuses an empty file, so this is the deliberate way to empty "
                   "description or any content field. Conflicts with the same "
                   "field's --<field>/--<field>-file.")
def epic_update(item_ids, status, title, description, description_file, plan_text,
                plan_file, parent, phase, context_text, context_file,
                analysis_text, analysis_file, force, outcome, outcome_file, reason, reason_file, notes_text,
                notes_file, allow_paths, clear_fields):
    """Update one or more epics (promotes type to epic).

    Updating an existing task-typed row through this verb also promotes it to
    an epic — e.g. `endless epic update E-NNN --status ready`.
    """
    from endless.epic_cmd import update_epic
    resolved = _apply_clear_flags(clear_fields, {
        "description": _resolve_content_flag(description, description_file, "description", allow_paths, clearable=True),
        "plan": _resolve_content_flag(plan_text, plan_file, "plan", allow_paths, clearable=True),
        "context": _resolve_content_flag(context_text, context_file, "context", allow_paths, clearable=True),
        "analysis": _resolve_content_flag(analysis_text, analysis_file, "analysis", allow_paths, clearable=True),
        "outcome": _resolve_content_flag(outcome, outcome_file, "outcome", allow_paths, clearable=True),
        "reason": _resolve_content_flag(reason, reason_file, "reason", allow_paths, clearable=True),
        "notes": _resolve_content_flag(notes_text, notes_file, "notes", allow_paths, clearable=True),
    })
    description = resolved["description"]
    plan_text = resolved["plan"]
    analysis_text = resolved["analysis"]
    outcome = resolved["outcome"]
    for item_id in item_ids:
        update_epic(item_id, status=status, title=title,
                    description=description, plan=plan_text, parent_id=parent,
                    phase=phase, context=resolved["context"],
                    analysis=analysis_text,
                    outcome=outcome, force=force,
                    reason=resolved["reason"], notes=resolved["notes"])


@main.group("worktree")
def worktree_cmd():
    """Inspect git worktrees managed by endless (read-only)."""
    pass


@worktree_cmd.command("list")
@click.option("--state", "state_filter", default=None,
              type=click.Choice(["main", "active", "foreign"]),
              help="Filter by lifecycle state")
@output_options(agent=False)
@rowcap.limit_options
def worktree_list(state_filter, as_json, limit, no_limit):
    """List worktrees for the current project."""
    from endless.worktree_cmd import list_worktrees
    list_worktrees(state_filter, as_json, limit=limit, no_limit=no_limit)


@worktree_cmd.command("current")
@output_options(agent=False)
def worktree_current(as_json):
    """Show the worktree for the current cwd."""
    from endless.worktree_cmd import current_worktree
    current_worktree(as_json)


@worktree_cmd.command("show")
@click.argument("name_or_path")
@output_options(agent=False)
def worktree_show(name_or_path, as_json):
    """Show detail for one worktree (by trailing path segment or absolute path)."""
    from endless.worktree_cmd import show_worktree
    show_worktree(name_or_path, as_json)


@worktree_cmd.command("for-task")
@click.argument("task_id")
@output_options(agent=False)
def worktree_for_task(task_id, as_json):
    """Resolve a task ID to its worktree path (or report none)."""
    from endless.worktree_cmd import for_task
    for_task(task_id, as_json)


# Captured, not read: cd "$(endless worktree for-task <id>)" (E-1668).
worktree_for_task.stdout_is_captured = True


@worktree_cmd.command("sandbox")
@click.argument("task_id", required=False)
def worktree_sandbox(task_id):
    """Print the absolute path of a worktree's sandbox directory.

    The per-worktree state endless keeps outside the checkout — for a self-dev
    project, the throwaway database `--db sandbox` writes to. `task claim` does
    not print it, deliberately: it is not somewhere to cd, and when it was
    printed beside the worktree path people cd'd into it and every command
    after that failed. Ask for it here when you actually want it — pointing a
    SQL client at a worktree's database is the case that does.

    With no argument, resolves the worktree you are standing in.
    """
    from endless.worktree_cmd import sandbox_dir
    sandbox_dir(task_id)


# Captured, not read: $(endless worktree sandbox) (E-1668).
worktree_sandbox.stdout_is_captured = True


@worktree_cmd.command("land")
@click.argument("task_id")
@click.option("--dry-run", is_flag=True,
              help="Show what would happen without making changes")
@click.option("--check", is_flag=True,
              help="Run land's refusal gates without landing: one Landable "
                   "line and exit 0, or the refusal the land would make.")
@click.option("--record-only", is_flag=True,
              help="Record a landing that already happened (no git). Requires --sha.")
@click.option("--sha", default=None,
              help="Merge commit SHA for --record-only.")
@click.option("--at", default=None,
              help="Landing timestamp (RFC3339) for --record-only; default: the --sha commit date.")
@click.option("--keep-status", is_flag=True,
              help="Leave the task's status as it is after landing, rather "
                   "than settling it as assumed (or landed).")
def worktree_land(task_id, dry_run, check, record_only, sha, at, keep_status):
    """Auto-commit endless-managed modifications, rebase, ff-merge, settle the task.

    A todo or bugfix task lands only from `unlanded` — after a passing
    `endless task verify` you ran yourself, at the branch's current code — and
    a successful land sets it to `assumed` unless --keep-status — or to
    `landed` while post-land plan items are still open, listing them
    (endless guide tasks/post-land). --record-only follows the same rule. A
    research or brainstorm task never lands: its deliverable is the outcome text.

    --check is the agent's pre-flight (E-2222): it runs every refusal the land
    would make about the branch — uncommitted work, ledger commits, the
    migration and pre-land gate, the rebase rehearsed on a throwaway branch and,
    in a self-dev project, its compile — and prints one `Landable:` line when
    none fires. It moves nothing, and it does not need the task to be verified.
    """
    from endless.worktree_cmd import land_worktree
    for flag, given in (("--dry-run", dry_run), ("--record-only", record_only)):
        if check and given:
            raise agent_help.no_report(
                f"--check does not combine with {flag}. Nothing ran.",
                f"Re-run with --check or {flag}, not both",
                exit_code=2,
                text=f"--check does not combine with {flag}.")
    land_worktree(task_id, dry_run, record_only=record_only, sha=sha, at=at,
                  keep_status=keep_status, check=check)


@worktree_cmd.command("push")
@click.argument("task_id")
@click.option("--yes", is_flag=True,
              help="Push and open the pull request without asking to confirm the draft")
def worktree_push(task_id, yes):
    """Submit a task's work as a pull request: the land of a pr or upstream task.

    The user's command. A task whose delivery submits its work outside Endless
    (pr, upstream) is pushed instead of landed, from `unlanded` only — after a
    passing `endless task verify` you ran yourself. The branch is pushed as it
    is, never forced; the first push opens the pull request through `gh` after
    you confirm its title and body, and a later push appends to it. The task
    then waits in `awaiting` until `endless pr sync` records a merge, a close
    or a review asking for changes. See `endless guide orchestration`.
    """
    from endless.pr_cmd import push_worktree
    push_worktree(task_id, yes=yes)


@worktree_cmd.command("diagnose")
@click.argument("task_id", required=False)
@output_options(agent=False)
def worktree_diagnose(task_id, as_json):
    """Classify the rebase conflict a land recorded, and prescribe only what is proven.

    When `worktree land` hits a rebase conflict it records the state — the
    unmerged paths, both sides of every conflicting hunk, the commit that failed
    to replay — before aborting the rebase, and refuses to interpret any of it
    on the spot. This interprets it.

    It reports which of five kinds of conflict this is, and prints a recovery
    ONLY for the kinds it can prove. For the two it cannot — your branch using
    names the base branch has deleted, and a genuine overlap between two
    intentional edits — it prints the evidence, names what is at stake, and
    stops. A recovery you cannot prove is a guess, and a guess printed by a tool
    is read as an instruction.

    With no task id, diagnoses the worktree you are standing in. Exits non-zero
    when there is no recorded conflict; nothing is reproduced.
    """
    from endless.worktree_cmd import diagnose_land_conflict
    diagnose_land_conflict(task_id, as_json)


@worktree_cmd.command("drop")
@click.argument("name_or_path")
@click.option("--force", is_flag=True,
              help="Drop even if in use/modified/unlanded/foreign")
def worktree_drop(name_or_path, force):
    """Remove a worktree (refuses in-use/modified/unlanded/foreign without --force)."""
    from endless.worktree_cmd import drop_worktree
    drop_worktree(name_or_path, force)


@worktree_cmd.command("reap")
def worktree_reap():
    """Sweep stale settled worktrees.

    Removes worktree directories that are settled — clean, and holding no
    commit whose content the base branch lacks — whose task has been
    untouched for longer than worktree_ttl (.endless/config.json, default
    14d) AND that no live process holds a cwd inside. A recorded landing is
    not required: a branch sitting at the base with nothing to land is just
    as disposable as one that landed. A directory nothing was ever recorded
    about is skipped — there is no moment to age off.
    """
    from endless.worktree_cmd import _project_root, _reap_stale_worktrees
    _reap_stale_worktrees(_project_root())


@worktree_cmd.command("sync")
@click.option("--apply", is_flag=True,
              help="Actually rebase. Without it, sync only reports what it would do.")
def worktree_sync(apply):
    """Rebase this project's task worktrees onto the default branch.

    A worktree branched before a change landed does not have that change until
    someone rebases it, so a fix to a shared file can reach main and reach no
    working checkout at all. This reports that drift, and with --apply closes
    it.

    Dry run by default. Skips any worktree with uncommitted changes (that is a
    session's in-flight work) and the one you are standing in. A conflicting
    rebase is aborted, reported, and left exactly as it was; the sweep carries
    on. One whose abort does not take is reported STUCK, mid-rebase, with the
    command that clears it. Nothing is ever removed.
    """
    from endless.worktree_cmd import sync_worktrees
    sync_worktrees(apply)


@worktree_cmd.command("check")
def worktree_check():
    """Report genuine git/worktree handoff anomalies for the current worktree.

    Prints one terse line per real anomaly (uncommitted user files,
    detached/wrong branch, a prunable/locked checkout) and nothing when clean.
    Exit 0 clean, 1 anomalies present, 2 on error. Run it at session handoff:
    empty output means there is genuinely nothing git-side to narrate.
    """
    from endless.worktree_cmd import check_worktree
    check_worktree()


@main.group("rater")
def rater_cmd():
    """Propose complexity and risk for submitted tasks nobody rated.

    An agent rates a task when it plans it. A task a person filed with a plan
    arrives unrated, and the `rater` background job proposes its ratings, so
    approving it means ratifying them rather than inventing them.
    """
    pass


@rater_cmd.command("run")
@click.option("--task", "task_ref", default=None,
              help="Rate exactly this task (E-N), ignoring the queue")
@click.option("--limit", type=int, default=None,
              help="Max tasks to rate in one sweep "
                   "(default: 10; every task is a model call)")
@click.option("--project", default=None,
              help="Registered project name to sweep (default: the project cwd is in)")
@click.option("--all-projects", is_flag=True,
              help="Sweep every project — what the background job does")
@click.option("--dry-run", is_flag=True,
              help="Print the proposed ratings; write nothing")
def rater_run(task_ref, limit, project, all_projects, dry_run):
    """Propose ratings for submitted tasks with complexity or risk unset.

    Writes only an axis still unset, and only while the task is still
    submitted, so a rating a person gave always wins. Fail-open: a model
    timeout, a missing `claude` or an unusable reply writes nothing, records a
    WARN-0029 fault, and exits zero; the next sweep retries.
    """
    from endless import rater
    from endless.task_cmd import parse_task_id

    if project and all_projects:
        raise agent_help.no_report(
            "--project and --all-projects are mutually exclusive",
            "Pass one of them and retry",
        )
    rater.run(
        task_id=parse_task_id(task_ref) if task_ref else None,
        limit=limit if limit is not None else rater.DEFAULT_BATCH_LIMIT,
        project=project,
        all_projects=all_projects,
        dry_run=dry_run,
    )


@main.group("jobs")
def jobs_cmd():
    """Inspect and drive the fire-once background job runner."""
    pass


@jobs_cmd.command("list")
def jobs_list():
    """Show registered jobs and their schedule, last run, and failure count."""
    from endless.jobs_cmd import jobs_list as impl
    impl()


@jobs_cmd.command("run")
@click.option("--job", default=None,
              help="Run only this job, bypassing the due check (the lease still applies)")
def jobs_run(job):
    """Run every due job once, then exit.

    Repetition lives in the trigger, not the runner: the session monitor fires
    this on each refresh. Running it by hand fires the same single pass.
    """
    from endless.jobs_cmd import jobs_run as impl
    impl(job)


@jobs_cmd.command("retry")
@click.argument("name")
def jobs_retry(name):
    """Clear a job's backoff and make it due immediately.

    The "I fixed the underlying problem" verb. Deliberately separate from
    `endless errors clear`, which only means "I have seen this" — so tidying
    your error list cannot silently re-arm a job that is still broken.
    """
    from endless.jobs_cmd import jobs_retry as impl
    impl(name)


@main.group("errors")
def errors_cmd():
    """Inspect and clear recorded errors."""
    pass


@errors_cmd.command("list")
@click.option("--all", "show_all", is_flag=True, help="Include cleared errors")
@click.option("--detail", is_flag=True, help="Print every occurrence's full capture")
@click.option("--project", default="", help="Scope to this project instead of the one you are in")
@click.option("--all-projects", "all_projects", is_flag=True,
              help="Cover every project on the machine")
def errors_list(show_all, detail, project, all_projects):
    """List recorded errors, most recently seen first.

    Only uncleared errors are listed by default — the same set the fault row on
    `session status` / `session monitor` counts.

    Scoped to the project you are standing in, plus the faults attributed to no
    project (the background job runner's own failures belong to the machine, not
    to a project, and would otherwise be reportable nowhere). --all-projects
    widens to the whole machine and adds a PROJECT column; outside any registered
    project that is what you get anyway.

    The listing truncates each summary to the width it has. `errors show <id>`
    is where the whole one lives, along with what to do about it.
    """
    from endless.jobs_cmd import errors_list as impl
    impl(show_all, detail, project, all_projects)


@errors_cmd.command("show")
@click.argument("error_id", type=int, required=False, default=None)
@click.option("--detail", is_flag=True, help="Print every occurrence's full capture")
@click.option("--id", "id_flag", type=int, default=None, hidden=True,
              help="Deprecated spelling of the positional id")
def errors_show(error_id, detail, id_flag):
    """Show ONE recorded error in full: `endless errors show 7`.

    The whole summary (the listing truncates it), where it came from, how many
    times it has happened, and the remedy its catalog code documents.

    The id is honoured whichever project the error belongs to — you named the
    row, so there is nothing left for a scope to decide. With no id this is a
    usage error, not a listing: `errors list` is the listing.
    """
    from endless.jobs_cmd import errors_show as impl
    chosen = error_id if error_id is not None else id_flag
    if chosen is None:
        raise agent_help.no_report(
            "errors show needs an id. Nothing was printed.",
            "Name one error's id — `endless errors list` prints them — and retry",
            exit_code=2,
            text=("errors show needs an id — `endless errors show 7`. "
                  "To see which errors exist, run `endless errors list`."))
    impl(chosen, detail)


@errors_cmd.command("clear")
@click.argument("ids", nargs=-1, type=int)
@click.option("--project", default="", help="Scope to this project instead of the one you are in")
@click.option("--all-projects", "all_projects", is_flag=True,
              help="Cover every project on the machine")
@click.option("--log", "log", is_flag=True,
              help="Dismiss only the occurrences waiting in the log, leaving every row open")
def errors_clear(ids, project, all_projects, log):
    """Mark errors cleared. Clears every open error when given no ids.

    Clearing NEVER deletes: the row stays as history, and a recurrence opens a
    NEW error beside it, so a problem that came back is visibly distinct from
    one that never left.

    With no ids the scope bounds what is cleared — the same set `errors list`
    lists under the same flags, so "dismiss what you just showed me" cannot reach
    another project's incidents. Named ids are cleared wherever they live: you
    typed the id, so the scope has nothing left to decide.

    --log dismisses only the occurrences waiting in the detail log: the ones
    recorded while the database was unreachable, which reached no row and so
    have no id to name. It is the form that still works when the database is
    the thing that broke, and it leaves every open row exactly as it was.
    """
    from endless.jobs_cmd import errors_clear as impl
    impl(ids, project, all_projects, log)


@errors_cmd.command("record", hidden=True)
@click.option("--code", required=True, help="Catalog code ID, e.g. ERR-0008 or WARN-0009")
@click.option("--summary", required=True, help="Short text shown in lists and the fault row")
@click.option("--source", default="", help="Subsystem raising it, e.g. job:minimizer")
@click.option("--detail", default="", help="Long capture; goes to the detail log")
@click.option("--fingerprint", default="", help="Grouping key (defaults to the summary)")
def errors_record(code, summary, source, detail, fingerprint):
    """Record a real catalog fault.

    Hidden because it is an internal bridge, not a verb a person needs: it is
    how Python code puts a failure on the session-status fault row, since
    Python cannot write the fault store directly.
    Shipped rather than Go-only so it is reachable from the CLI a user
    actually types.
    """
    from endless.jobs_cmd import errors_record as impl
    impl(code, summary, source, detail, fingerprint)


@errors_cmd.command("clear-land-schema", hidden=True)
@click.option("--db-version", "db_version", type=int, required=True,
              help="The version the land migrated the database to")
@click.option("--binary-version", "binary_version", type=int, required=True,
              help="The version the replaced binary carried")
@click.option("--since", required=True,
              help="When the land began migrating, %Y-%m-%dT%H:%M:%S UTC")
@click.option("--by", default="", help="Who is clearing it, recorded on the row")
def errors_clear_land_schema(db_version, binary_version, since, by):
    """Clear the ERR-0020 a self-dev land's own migration caused.

    Hidden because the land is its only caller: it migrates the database, swaps
    in the matching binary a moment later, and clears the one incident a reader
    recorded in between — exactly that fingerprint, first seen since the land
    began migrating, so nothing older is swept up with it.
    """
    from endless.jobs_cmd import errors_clear_land_schema as impl
    impl(db_version, binary_version, since, by)


@errors_cmd.command("accept")
@click.argument("error_id", type=int)
@click.option("--session", "session", type=int, default=None, metavar="N",
              help="The session taking it (ES-N's number); default: the session running this")
def errors_accept(error_id, session):
    """Take error ERROR_ID as this session's to fix.

    Run it when the fault-triage job asks "we think error N is yours" and it
    is: the error list then marks it, and `session goto --error-fix N` comes
    here. Fix it within your own task, setting the task to revisit if it had
    already shipped.
    """
    from endless.jobs_cmd import errors_answer as impl
    impl("accept", error_id, session, None)


@errors_cmd.command("decline")
@click.argument("error_id", type=int)
@click.option("--reason", required=True, help="Why it is not this session's")
@click.option("--session", "session", type=int, default=None, metavar="N",
              help="The session refusing it (ES-N's number); default: the session running this")
def errors_decline(error_id, reason, session):
    """Refuse error ERROR_ID: it is not this session's.

    The fault-triage job then files it as a bugfix task and spawns it; the
    reason goes into that task's context.
    """
    from endless.jobs_cmd import errors_answer as impl
    impl("decline", error_id, session, reason)


@errors_cmd.command("escalate")
@click.argument("error_id", type=int)
def errors_escalate(error_id):
    """Route error ERROR_ID now, without waiting for its session to go idle.

    The message interrupts a busy session at its next break between tool
    calls. Works whether or not the project opted into fault triage; starting
    a session (a resume or a spawn) is still one at a time.
    """
    from endless.jobs_cmd import errors_escalate as impl
    impl(error_id)


@errors_cmd.command("fixer", hidden=True)
@click.argument("error_id", type=int)
def errors_fixer_cmd(error_id):
    """Print the session that accepted error ERROR_ID, as ES-N.

    Hidden: it is the lookup behind `session goto --error-fix`, which is the
    verb a person wants.
    """
    from endless.jobs_cmd import errors_fixer as impl
    click.echo(impl(error_id))


@errors_cmd.command("codes")
def errors_codes():
    """Print the documented error catalog (see docs/errors.md)."""
    from endless.jobs_cmd import errors_codes as impl
    impl()


@errors_cmd.command("raise")
@click.option("--severity", type=click.Choice(["warning", "error"]),
              default="warning", show_default=True,
              help="Severity to raise")
@click.option("--summary", default=None,
              help="Incident summary (defaults to the code's title)")
@click.option("--source", default=None,
              help="Source subsystem to attribute it to")
@click.option("--repeat", type=int, default=1, show_default=True,
              help="Record this many occurrences (they collapse into one incident)")
def errors_raise(severity, summary, source, repeat):
    """Record a SYNTHETIC fault, to see this surface work.

    Nothing is wrong when one appears. It exists so the session-status fault row,
    this listing and the detail log can be exercised on demand instead of only
    when something genuinely breaks.

    It records through the same path a real fault takes, so what you get is
    shaped exactly like the real thing; only the code marks it synthetic
    (WARN-0006 warning / ERR-0007 error). Dismiss it with `errors clear <id>`.
    """
    from endless.jobs_cmd import errors_raise as impl
    impl(severity, summary, source, repeat)


@main.group("verb")
def verb_cmd():
    """Manage verbs — the registered actions that can start task titles."""
    pass


@verb_cmd.command("add")
@click.argument("value")
@click.option("--definition", default=None,
              help="Short 'to ___' definition (required, e.g., 'to deliberate over')")
@click.option("--category", "category", multiple=True,
              type=click.Choice(["action", "investigation"]),
              help="Verb category, repeatable. 'action' verbs lead "
                   "changed-behavior/artifact work (todo/bugfix); 'investigation' "
                   "verbs lead findings/decision work (research/brainstorm). Pass "
                   "both for a genuine dual. Omit ⇒ 'action'.")
@click.option("--machine-only", is_flag=True,
              help="Skip the project config write (machine layer only)")
def verb_add(value, definition, category, machine_only):
    """Register a new verb."""
    from endless.verb_cmd import add_verb
    add_verb(value, definition, category, machine_only)


@verb_cmd.command("list")
@output_options(agent=False)
@rowcap.limit_options
def verb_list(as_json, limit, no_limit):
    """List registered verbs from project + machine layers."""
    from endless.verb_cmd import list_verbs
    list_verbs(as_json, limit=limit, no_limit=no_limit)


@verb_cmd.command("update")
@click.argument("value")
@click.option("--definition", default=None,
              help="Replace the 'to ___' definition. Omit to leave it as-is.")
@click.option("--category", "category", multiple=True,
              type=click.Choice(["action", "investigation"]),
              help="Replace the category set, repeatable. 'action' verbs lead "
                   "changed-behavior/artifact work (todo/bugfix); 'investigation' "
                   "verbs lead findings/decision work (research/brainstorm). Pass "
                   "both for a genuine dual. Omit to leave the set as-is.")
@click.option("--machine-only", is_flag=True,
              help="Update the machine layer only (skip the project config write)")
def verb_update(value, definition, category, machine_only):
    """Correct a registered verb's definition or category.

    Changes only the fields you pass and leaves the rest exactly as they are.
    That is the difference from remove-then-add, where a field you forgot to
    restate was silently rewritten instead of left alone. A built-in verb with
    no entry of its own gets one holding just the corrected fields; the rest
    still resolves from the built-in.
    """
    from endless.verb_cmd import update_verb
    update_verb(value, definition, category, machine_only)


@verb_cmd.command("remove")
@click.argument("value")
@click.option("--machine-only", is_flag=True,
              help="Remove from machine layer only")
def verb_remove(value, machine_only):
    """Remove a verb."""
    from endless.verb_cmd import remove_verb
    remove_verb(value, machine_only)


@main.group("lesson")
def lesson_cmd():
    """Record corrections in the project's lessons log."""
    pass


@lesson_cmd.command("write")
@click.argument("summary")
@click.option("--text", default=None,
              help="The lesson itself — what went wrong, why, and the rule "
                   "that replaces it (inline)")
@click.option("--text-file", default=None,
              help="Load the lesson from a file")
@click.option("--allow-path", "allow_paths", multiple=True,
              help="Regex matching an absolute path to permit in inline content "
                   "(repeatable; escape hatch for the path gate).")
def lesson_write(summary, text, text_file, allow_paths):
    """Append a lesson to the project's log and commit it on main.

    SUMMARY is the lesson's one-line rule, up to 384 characters. It is written
    to the log verbatim, and a Conventional-Commits-shaped subject
    `lesson: <summary>` is derived from it — truncated with an ellipsis if the
    summary does not fit inside 60 characters. The detail goes in --text, has
    no cap, and becomes the commit body.

    The append lands in <project>/.endless/LESSONS.md on the MAIN checkout —
    never a worktree copy — and is committed there in the same step, so
    recording a correction never waits on `worktree land`.
    """
    from endless.lesson_cmd import write_lesson
    text = _resolve_content_flag(text, text_file, "text", allow_paths)
    write_lesson(summary, text)


@main.command("docs")
@click.argument("name", default=None, required=False)
@click.option("--type", "type_filter", default=None,
              help="Filter by document type")
def docs_cmd(name, type_filter):
    """List tracked documents for a project (temporarily disabled)."""
    click.echo(
        click.style("•", fg="yellow")
        + " Document tracking is temporarily disabled."
        + " It will return with shadow git repos."
    )


class QuestionIDType(click.ParamType):
    """Click parameter type that accepts question IDs with optional EQ- prefix.

    E-NN inputs (task IDs) are redirected: `question answer E-2176 ...` means
    the reader has the task and wants `question list E-2176` to find the id.
    """
    name = "question_id"

    def convert(self, value, param, ctx):
        if isinstance(value, int):
            return value
        s = str(value).strip()
        if s.upper().startswith("EQ-"):
            s = s[3:]
        elif s.upper().startswith("E-"):
            self.fail(
                f"{value!r} is a task ID; this command takes a question ID (EQ-NN). "
                f"Run 'endless question list {value}' to find it.",
                param, ctx,
            )
        try:
            return int(s)
        except ValueError:
            self.fail(
                f"{value!r} is not a valid question ID (expected integer or EQ-NNN)",
                param, ctx,
            )


QUESTION_ID = QuestionIDType()


@main.group("question")
def question_cmd():
    """Ask, answer and track open questions on a task.

    A question belongs to its task, not to the session that asked it.
    Questions asked together share a series. An answer is not in force until
    it is folded into the task's plan.
    """
    pass


@question_cmd.command("ask")
@click.argument("task_id", type=TASK_ID)
@click.argument("questions", nargs=-1, required=True)
def question_ask(task_id, questions):
    """Ask one or more questions on a task, as one series."""
    from endless.question_cmd import ask_questions
    ask_questions(task_id, tuple(questions))


@question_cmd.command("answer")
@click.argument("question_id", type=QUESTION_ID)
@click.argument("answer")
@click.option("--by", "by", default=None,
              help="Who answered: 'user', or a peer session's ES-<n>. Defaults "
                   "to 'user' from a plain shell; required when an agent runs it.")
@click.option("--post-land", "post_land", is_flag=True,
              help="On a `blocked` question a reconciliation filed for a plan "
                   "item: mark that item post-land, approved by the user, so it "
                   "may be reconciled `deferred` (endless guide tasks/post-land).")
def question_answer(question_id, answer, by, post_land):
    """Answer an open question."""
    from endless.question_cmd import answer_question
    answer_question(question_id, answer, by, post_land=post_land)


@question_cmd.command("withdraw")
@click.argument("question_ids", type=QUESTION_ID, nargs=-1, required=True)
@click.option("--reason", required=True,
              help="Why the question is closed without an answer (required).")
def question_withdraw(question_ids, reason):
    """Withdraw open questions — the asker retracting them."""
    from endless.question_cmd import resolve_questions
    resolve_questions("withdraw", tuple(question_ids), reason)


@question_cmd.command("reject")
@click.argument("question_ids", type=QUESTION_ID, nargs=-1, required=True)
@click.option("--reason", required=True,
              help="Why the question is closed without an answer (required).")
def question_reject(question_ids, reason):
    """Reject open questions whose premise is wrong (status: invalid)."""
    from endless.question_cmd import resolve_questions
    resolve_questions("reject", tuple(question_ids), reason)


@question_cmd.command("supersede")
@click.argument("question_ids", type=QUESTION_ID, nargs=-1, required=True)
@click.option("--reason", required=True,
              help="Why the question is closed without an answer (required).")
def question_supersede(question_ids, reason):
    """Mark open or answered questions as rolled into a later series or plan."""
    from endless.question_cmd import resolve_questions
    resolve_questions("supersede", tuple(question_ids), reason)


@question_cmd.command("list")
@click.argument("task_id", type=TASK_ID, required=False)
@click.option("--project", default=None,
              help="Only questions on this project's tasks")
@click.option("--all", "show_all", is_flag=True,
              help="Include answered, withdrawn, invalid and superseded questions")
@output_options(agent=False)
def question_list(task_id, project, show_all, as_json):
    """List open questions: on one task, one project, or (default) everywhere."""
    from endless.question_cmd import list_questions
    list_questions(task_id, project, show_all, as_json)


@main.command("notes")
@click.argument("name", default=None, required=False)
@click.option("--all", "show_all", is_flag=True,
              help="Include resolved notes")
def notes_cmd(name, show_all):
    """Show pending notes for a project."""
    from endless.notes_cmd import list_notes
    list_notes(name=name, show_all=show_all)


@main.group("note")
def note_cmd():
    """Manage notes."""
    pass


@note_cmd.command("add")
@click.argument("message")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
def note_add(message, project):
    """Add a note to a project."""
    from endless.notes_cmd import add_note
    add_note(name=project, message=message)


@note_cmd.command("resolve")
@click.argument("note_id", type=int)
def note_resolve(note_id):
    """Mark a note as resolved."""
    from endless.notes_cmd import resolve_note
    resolve_note(note_id=note_id)



@main.group()
def setup():
    """Install hooks and integrations."""
    pass


@setup.command("prompt-hook")
def setup_prompt_hook():
    """Install the ZSH prompt hook for activity monitoring."""
    from endless.setup import setup_prompt_hook
    setup_prompt_hook()


@setup.command("remove-prompt-hook")
def setup_remove_prompt_hook():
    """Remove the ZSH prompt hook."""
    from endless.setup import remove_prompt_hook
    remove_prompt_hook()


@setup.command("claude-hook")
def setup_claude_hook_cmd():
    """Install the Claude Code hook for activity monitoring."""
    from endless.setup import setup_claude_hook
    setup_claude_hook()


@setup.command("remove-claude-hook")
def setup_remove_claude_hook():
    """Remove the Claude Code hook."""
    from endless.setup import remove_claude_hook
    remove_claude_hook()


@setup.command("shell-helpers")
def setup_shell_helpers_cmd():
    """Install the esu/esp/esf session shell helpers into ~/.zshrc."""
    from endless.setup import install_shell_helpers
    install_shell_helpers()


@setup.command("remove-shell-helpers")
def setup_remove_shell_helpers_cmd():
    """Remove the esu/esp/esf session shell helpers."""
    from endless.setup import remove_shell_helpers
    remove_shell_helpers()


@setup.command("output-style")
@click.option("--activate", is_flag=True,
              help="Also select the style in .claude/settings.json.")
@click.option("--force", is_flag=True, help="Overwrite an existing style file.")
@click.option("--project", default=None, help="Project name (default: detect from cwd).")
def setup_output_style_cmd(activate, force, project):
    """Install the Endless Claude Code output style into this project."""
    from endless.setup import setup_output_style
    setup_output_style(activate=activate, project=project, force=force)


@setup.command("remove-output-style")
@click.option("--project", default=None, help="Project name (default: detect from cwd).")
def setup_remove_output_style_cmd(project):
    """Remove the Endless output style and deactivate it."""
    from endless.setup import remove_output_style
    remove_output_style(project=project)


# tmux integration command group (E-1236)
@main.group("tmux")
def tmux_cmd():
    """Endless tmux integration (ephemeral status line + popup menus)."""
    pass


@tmux_cmd.command("apply")
@click.option("--hotkey", default="e",
              help="Prefix-table key to bind for the popup menu (default: e)")
@click.option("--status-interval", type=int, default=2,
              help="tmux status-interval seconds (default: 2)")
def tmux_apply(hotkey, status_interval):
    """Configure the running tmux server for Endless (ephemeral).

    Enables a second status row, wires it to the printer, installs hotkey
    and right-click popup menus. No files are touched; reverses when the
    tmux server exits. Run once per tmux server start.
    """
    from endless.tmux_cmd import run_apply
    run_apply(hotkey, status_interval)


@tmux_cmd.command("status-line")
def tmux_status_line():
    """Print one styled line for tmux's status-format[1].

    Normally invoked by tmux on each refresh, not by humans. The tmux
    config calls the `endless-go tmux` Go binary directly to stay under the
    latency budget; this Python wrapper exists for parity and debugging.
    """
    from endless.tmux_cmd import run_status_line
    run_status_line()


@tmux_cmd.command("init")
@click.option("--hotkey", default="e",
              help="Prefix-table key to bind for the popup menu (default: e)")
@click.option("--status-interval", type=int, default=2,
              help="tmux status-interval seconds (default: 2)")
def tmux_init(hotkey, status_interval):
    """Init the current tmux server for Endless (gated by @server_uuid).

    Target for `set-hook -g session-created "run-shell 'endless tmux init'"`
    in ~/.tmux.conf. First call after a tmux server start runs reset +
    apply and stamps a fresh @server_uuid; subsequent calls no-op.
    """
    from endless.tmux_cmd import run_init
    run_init(hotkey, status_interval)


@tmux_cmd.command("start")
@click.option("--no-restore", is_flag=True,
              help="Do not recreate the task windows that were open when the "
                   "task-session server last ran.")
def tmux_start(no_restore):
    """Start Endless's tmux servers and open a terminal window on each.

    Endless runs on two tmux servers of its own, never on your default one:
    the console (session `console`: a project monitor above a shell, one
    window per project) and the task-session server (session `tasks`, where
    task sessions live). Both sockets live in `/tmp/endless-<uid>/` unless
    `tmux.socket_dir` says otherwise.

    A console it starts opens with a monitor window for the project enclosing
    the working directory, or a shell outside a project. Task windows that
    were open when the task-session server last ran, and are not open now,
    are recreated and Claude resumed in them; --no-restore skips that.

    Each run opens a terminal window attached to each server, using
    `tmux.terminal` (e.g. "ghostty -e {cmd}"), a detected terminal, or the
    platform's default (Terminal.app on macOS; xdg-terminal-exec or
    x-terminal-emulator on Linux), and prints the attach commands when it can
    do none of these. Task windows come back in the tab order they were
    recorded in. Running it again
    reuses the servers already running.
    """
    from endless.tmux_cmd import run_start
    run_start(no_restore)


# `endless start` is `endless tmux start`: the way Endless is launched (E-2240).
# The same command object, so the two spellings cannot drift.
main.add_command(tmux_start, name="start")


@tmux_cmd.command("stop")
@click.argument("target", required=False,
                type=click.Choice(["tasks", "console", "all"]))
@click.option("--all", "all_", is_flag=True,
              help="Stop the task-session server, then the console (same as "
                   "`stop all`).")
@click.option("--force", is_flag=True,
              help="Stop the task-session server even while sessions there "
                   "are working, or Claude has not quit by the timeout.")
@click.option("--timeout", metavar="DURATION",
              help="How long to wait for every Claude to quit (default 30s).")
@click.pass_context
def tmux_stop(ctx, target, all_, force, timeout):
    """Stop Endless's tmux servers: tasks, console, or all.

    `stop tasks` refuses while any session on the task-session server is
    working, listing them (--force skips that). Otherwise it types /exit into
    each Claude there, waits for every one to quit, and stops the server; one
    still running at the timeout is listed and the server is left running
    (--force stops it anyway). The task windows open when the stop began are
    what the next `endless start` restores.

    `stop console` stops the console server. `stop all` (or `--all`) stops
    the task-session server first, and leaves the console running when that
    refuses or leaves its server running. A server that is not running is
    reported as already stopped.
    """
    if target is None and not all_:
        raise agent_help.no_report(
            "endless stop: name what to stop: tasks, console or all.",
            "Re-run as `endless stop tasks`, `endless stop console` or "
            "`endless stop all`",
            text=ctx.get_usage(), exit_code=2,
        )
    from endless.tmux_cmd import run_stop
    run_stop(target, all_, force, timeout)


# `endless stop` is `endless tmux stop`, as `endless start` is `tmux start`.
main.add_command(tmux_stop, name="stop")


# `tmux task` is an alias for `task id` — the same command object, so the two
# spellings are provably identical. `task id` is the primary form (it is a
# question about your task, not about tmux); this one exists for whoever
# reaches for the tmux surface first. E-1302.
tmux_cmd.add_command(task_id_cmd, name="task")


@main.group("db")
def db_cmd():
    """Database administration."""
    pass


@db_cmd.command("backup")
def db_backup():
    """Back up the database (VACUUM INTO a timestamped copy under backups/)."""
    # Backup during land is an always-main operation; pin the real DB when run
    # from a sandbox-routed session with no explicit --db. E-1628.
    from endless import config
    config.default_db_to_main()
    from endless.event_bridge import backup_db
    result = backup_db()

    # E-1942: name the file. "Database backed up." is unusable as the first half
    # of a restore — the whole point of a backup is being able to say which one.
    path = result.get("path")
    if not path:
        # An endless-go older than E-1942 reports no path. Can happen in a
        # self-dev worktree, where --db main runs the worktree's Python against
        # the globally installed binary.
        click.echo("Database backed up.")
        return
    if result.get("status") == "skipped":
        click.echo("Database already backed up within the last 60s — "
                   "nothing written.")
        click.echo(f"Existing backup: {config.tilde(path)}")
    else:
        click.echo(f"Database backed up to {config.tilde(path)}")

    # E-2121: the backup and the retention sweep can fail independently. A
    # written backup is still a success — a land depends on that — so a failed
    # sweep arrives as a warning beside the path rather than as an exit code.
    # Saying nothing would let a backups directory stop being pruned in silence.
    warning = result.get("warning")
    if warning:
        # The backup itself was written; only pruning older ones fell short.
        agent_help.warn.no_report(
            f"Warning: backup retention did not complete: {warning}",
            "Nothing — the backup was written; carry on")


@db_cmd.command("upgrade")
def db_upgrade():
    """Back up the database, then bring it to this endless's schema version.

    The explicit upgrade path, and the recovery one: it opens the database file
    directly, so it works when every other command is refusing the database —
    a version this binary does not match, or enum mirror rows drifted far enough
    to fail the integrity checks. It reseeds those mirrors as it goes.

    Refuses a database AHEAD of this endless (upgrade endless instead, or
    `endless db restore` to go back), and refuses to run a worktree-built
    binary against the main database. The backup comes first because restoring
    it is the only way back from a bad release.
    """
    # Always-main by default, like `db backup`: the database an installed
    # binary catches up is the main one. An explicit --db still wins.
    from endless import config
    config.default_db_to_main()
    from endless.event_bridge import upgrade_db
    result = upgrade_db()

    backup = result.get("backup")
    if backup:
        verb = "Existing backup" if result.get("backup_skipped") else "Backed up to"
        click.echo(f"{verb}: {config.tilde(backup)}")
    frm, to = result.get("from"), result.get("to")
    if result.get("status") == "migrated":
        click.echo(f"Upgraded the database from schema version {frm} to {to}.")
    else:
        click.echo(f"The database is already at schema version {to}; "
                   f"enum mirrors reseeded.")


@db_cmd.command("restore")
@click.argument("backup", required=False)
@click.option("--dry-run", is_flag=True,
              help="Print holders, journal modes, sizes and paths; change nothing.")
@click.option("--force", is_flag=True,
              help="Restore even though processes still hold the database open.")
def db_restore(backup, dry_run, force):
    """Restore the database from a backup (default: the newest one).

    Reports which processes still have the database open — by pid and command —
    and refuses rather than killing them, because copying over an open database
    is what left every reader failing with 'database is locked' on 2026-08-10.
    Parks the pre-restore database (and its -wal/-shm/-journal sidecars) under
    <config dir>/pre-restore/ so the restore itself is reversible, then
    re-establishes journal_mode=WAL — `db backup` uses VACUUM INTO, which writes
    a rollback-journal file — and runs PRAGMA integrity_check, failing loudly on
    anything but 'ok'.

    BACKUP is a path, or a bare filename resolved inside the backups directory.
    Use --dry-run first: mid-incident it is the report you actually want.
    """
    # Deliberately NOT config.default_db_to_main(): unlike `db backup`, which
    # `just land` fires unattended, a restore is a destructive operation a human
    # aims by hand. Inside a self-dev worktree it therefore takes the ordinary
    # explicit --db, enforced by require_db_context() in run_restore.
    from endless.db_restore import run_restore
    run_restore(backup, dry_run, force)


@db_cmd.command("recover")
@click.option("--backup", default=None,
              help="Restore this backup (a path, or a file in the backups "
                   "directory) instead of the one linked to the migration.")
@click.option("--dry-run", is_flag=True,
              help="Report the versions, the backup, open handles and the "
                   "land alternative; change nothing.")
@click.option("--force", is_flag=True,
              help="Restore even though processes still hold the database "
                   "open after the wait.")
@click.option("--wait", type=float, default=30.0, show_default=True,
              help="Seconds to wait for open handles to close.")
def db_recover(backup, dry_run, force, wait):
    """Undo a migration the database should not have taken.

    For a database whose schema version is ahead of this endless — every
    command then refuses it. Restores the backup that migration took just
    before it applied, found by its link to the migration, never the newest.
    Holds a maintenance lock while it works, which every Endless opener honors
    by refusing quietly; waits for open handles to close and names any that
    remain; copies the backup beside the database and renames it into place;
    then checks the schema version, PRAGMA integrity_check and row counts
    against the backup. The replaced database is kept under
    <config dir>/pre-restore/.

    When the branch that migrated the database can land, says so: landing it
    is the cheaper fix. Run --dry-run first.
    """
    from endless.db_recover import run_recover
    run_recover(backup, dry_run, force, wait)


@db_cmd.command("move-section")
@click.option("--from", "from_name", required=True,
              help="Content holding the sections (e.g. notes)")
@click.option("--to", "to_name", required=True,
              help="Content to move them into (e.g. justification)")
@click.option("--heading", default=None,
              help="Section heading, without the '## ' (default: the --to label, "
                   "e.g. Justification)")
@click.option("--project", default=None,
              help="Project name (default: detect from cwd)")
@click.option("--dry-run", is_flag=True,
              help="List what would move, and emit nothing")
def db_move_section(from_name, to_name, heading, project, dry_run):
    """Move every `## <heading>` section out of one task content into another.

    For text written under a heading before its content kind existed — for
    example, research justifications once written into notes move with
    `--from notes --to justification`. Each task's move is one ordinary
    task.fields_updated event, stamped just after the source was last written,
    so a rebuild replays it like any other change. Repeatable: a second run finds
    nothing left to move.
    """
    from endless.task_cmd import move_sections
    move_sections(from_name, to_name, heading=heading, project_name=project,
                  dry_run=dry_run)


@db_cmd.command("path")
def db_path():
    """Print the absolute path to the database selected by the global --db.

    For SQL-client debugging or scripting, and referenced by the --db gate's
    refusal message. Uses the single global --db: run
    `endless db path --db=main` or `endless db path --db=sandbox`. Resolving
    --db=sandbox requires running from inside a self-dev worktree (the global
    --db handler errors otherwise). This command does not open the DB, so it is
    not subject to the worktree gate.
    """
    from endless import config

    if config.RESOLVED_CONFIG_DIR is None:
        raise agent_help.no_report(
            "db path needs an explicit --db value. Nothing was printed.",
            "Re-run with --db=main or --db=sandbox",
            text=("db path needs an explicit --db value: "
                  "'endless db path --db=main' or 'endless db path --db=sandbox'."))
    click.echo(str(config.DB_PATH))


# Captured, not read: $(endless db path) (E-1668).
db_path.stdout_is_captured = True


@main.group("sandbox")
def sandbox_cmd():
    """Manage the current worktree's sandbox."""
    pass


@sandbox_cmd.command("reset")
def sandbox_reset():
    """Clear this worktree's sandbox and reseed it.

    Removes everything in the sandbox, writes its self-ignoring .gitignore,
    then runs the project's .endless/hooks/seed-sandbox.sh. Prints the sandbox
    path. `endless task verify` runs this before every run.
    """
    from endless.sandbox_cmd import run_reset
    run_reset()


# Captured, not read: $(endless sandbox reset) prints the sandbox path.
sandbox_reset.stdout_is_captured = True


# Hidden `endless internal` group: debug surfaces that shell through to
# endless-go internals. Hidden so they don't clutter the main help; reachable
# by name for debugging (E-1565).
@main.group("internal", hidden=True)
def internal_cmd():
    """Hidden helpers that shell through to endless-go internals."""
    pass


@internal_cmd.group("template")
def internal_template_cmd():
    """Render templates via the embedded Go renderer."""
    pass


@internal_template_cmd.command("render")
@click.argument("name")
@click.option("--project", default=None,
              help="Registered project name (overrides cwd-based resolution)")
def internal_template_render(name, project):
    """Render <name> from embedded templates; reads JSON vars on stdin.

    Lookup order at render time: <project_root>/.endless/templates/<name>.local.tmpl,
    then <name>.tmpl, then embedded. The committed `.tmpl` is materialized
    from embed on first render so users can customize it on disk.
    """
    import subprocess
    import sys

    from endless.event_bridge import _resolve_endless_go

    binary = _resolve_endless_go()
    args = [binary, "template", "render"]
    if project:
        args.extend(["--project", project])
    args.append(name)
    result = subprocess.run(
        args,
        input=sys.stdin.read(),
        capture_output=True, text=True, check=False,
    )
    sys.stdout.write(result.stdout)
    if result.stderr:
        # endless-go classified this itself and its verdict lines are already at
        # both ends of the text. Relaying it verbatim is the whole contract —
        # a second directive here would contradict the first.
        agent_help.relay(result.stderr, exit_code=result.returncode or 1).show()
    agent_help.passthrough_exit(result.returncode)
