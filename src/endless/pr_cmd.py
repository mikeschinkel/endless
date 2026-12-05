"""Pull requests: submitting a task's work outside Endless, and following it (E-2787).

A task's delivery says where its finished work goes. `land` merges it here;
`pr` and `upstream` submit it to someone outside Endless (the user's team, or
a maintainer), who merges or closes it while the task waits in `awaiting`.

- `endless worktree push <id>`: the user's command that submits the work. It
  pushes the task branch as it is, opens the pull request (or finds the one
  already open), records its URL and who it waits on, and moves the task from
  `unlanded` to `awaiting`. A later push appends to the same branch and PR.
- `endless pr list|status|monitor`: every pr and upstream task across
  projects, from planned through awaiting, so a planned PR cannot get lost.
- `endless pr sync`: reads each awaiting task's PR once and records what
  happened: a merge, a close, or a review asking for changes.

Every forge call goes through `endless-go pr` (internal/forge), which drives
`gh` today; Python reads and writes the database only through endless-go.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import click

from endless import agent_env, agent_help, config, provenance

AWAITING = "awaiting"
MERGED = "merged"
DECLINED = "declined"
UNDERWAY = "underway"


def _go(args: list[str], *, json_out: bool = True, timeout: int = 120):
    """Run `endless-go pr <args>`; decode JSON unless json_out is False."""
    from endless.event_bridge import _child_refusal, _resolve_endless_go

    config.require_db_context()
    cmd = [_resolve_endless_go(), *config.go_db_context_args(), "pr", *args]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise _child_refusal(result.stderr, result.returncode, f"pr {args[0]}")
    if not json_out:
        return result.stdout
    return json.loads(result.stdout or "null")


def task_state(task_num: int, viewer: bool = False) -> dict:
    """One task's resolved delivery and submission, from `endless-go pr task`."""
    args = ["task", "--id", str(task_num)]
    if viewer:
        args.append("--viewer")
    return _go(args)


def rows(project: str | None = None, days: int = 30) -> list[dict]:
    """Every task whose delivery submits externally, from `endless-go pr rows`."""
    args = ["rows", "--days", str(days)]
    if project:
        args += ["--project", project]
    return provenance.rows_of(_go(args))


def _refuse_agent(what: str) -> None:
    if not agent_env.present():
        return
    raise agent_help.report(
        f"`endless {what}` is the user's command: it speaks for them outside "
        f"Endless, so an agent does not run it. Nothing was pushed.",
        "whether to submit the work now; the user runs the push themselves",
    )


# ---------------------------------------------------------------------------
# worktree push
# ---------------------------------------------------------------------------

def _draft(task: dict) -> tuple[str, str]:
    """The pull request's title and body, drafted from the task."""
    title = task.get("title") or f"E-{task['id']}"
    description = (task.get("description") or "").strip()
    body = description + ("\n\n" if description else "") + f"Endless task: E-{task['id']}"
    return title, body


def _remote_for(root: Path, base: str) -> str:
    """The remote the base branch tracks, else `origin`."""
    from endless.worktree_cmd import _git_run

    res = _git_run(["config", f"branch.{base}.remote"], root, check=False)
    remote = res.stdout.strip()
    return remote or "origin"


def push_worktree(task_id: str, yes: bool = False) -> None:
    """`endless worktree push <id>`: submit the task's work (E-2787)."""
    _refuse_agent("worktree push")
    from endless import unlanded
    from endless.event_bridge import emit_event
    from endless.worktree_cmd import (_branch_for_task, _default_base_branch,
                                      _enriched_list, _git_run,
                                      _normalize_task_id, _project_root)

    config.default_db_to_main()
    canonical = _normalize_task_id(task_id)
    task_num = int(canonical[2:])

    main_root = _project_root()
    target = _branch_for_task(_enriched_list(main_root), canonical)
    if target is None or not target.get("branch"):
        raise agent_help.no_report(
            f"{canonical} has no worktree on a branch to push. Nothing was pushed.",
            f"Check the task id, or claim {canonical} so it has a worktree",
        )
    branch = target["branch"]
    worktree = Path(target["path"])
    base = (target["companion"] or {}).get("base_branch") or _default_base_branch(main_root)

    state = unlanded.require_pushable(task_num)

    dirty = _git_run(["status", "--porcelain"], worktree, check=False).stdout.strip()
    if dirty:
        raise agent_help.no_report(
            f"{canonical}'s worktree has uncommitted changes, which a push "
            f"would leave behind. Nothing was pushed.",
            "Commit or discard them, verify again, and retry",
        )

    remote = _remote_for(main_root, base)
    title, body = _draft(task_state(task_num))
    existing = state.get("pr_url") or ""

    click.echo(f"Submitting {canonical} (delivery {state['delivery']})")
    click.echo(f"  Branch: {branch} → {remote}, onto {base}")
    if existing:
        click.echo(f"  Pull request: {existing} (appending to it)")
    else:
        click.echo(f"  Title: {title}")
        click.echo("  Body:")
        for line in body.splitlines():
            click.echo(f"    {line}")
    if not yes and not click.confirm("Push and open this pull request?"
                                     if not existing else "Push to it?",
                                     default=False):
        click.echo("Nothing was pushed.")
        return

    push = _git_run(["push", remote, f"{branch}:{branch}"], worktree, check=False)
    if push.returncode != 0:
        raise agent_help.relay_foreign(
            agent_help.no_report(
                f"git could not push {branch} to {remote}, so nothing was "
                f"submitted. Endless never force-pushes: a rejected push means "
                f"the remote branch has commits this one lacks.",
                f"Bring {branch} up to date with {remote}/{branch}, verify "
                f"again, and retry",
            ),
            push.stderr,
        )

    url = existing
    waiting = state.get("waiting_on") or ""
    if not existing:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as fh:
            fh.write(body)
            body_file = fh.name
        try:
            opened = _go(["create", "--dir", str(worktree), "--base", base,
                          "--head", branch, "--title", title,
                          "--body-file", body_file])
        finally:
            Path(body_file).unlink(missing_ok=True)
        url, waiting = opened["url"], opened["waiting_on"]
    else:
        try:
            pr = _go(["view", "--url", existing])
            waiting = ",".join(pr.get("reviewers") or []) or "maintainers"
        except click.ClickException:
            pass

    emit_event(
        kind="task.fields_updated",
        entity_type="task",
        entity_id=str(task_num),
        payload={"fields": {"status": AWAITING, "pr_url": url,
                            "waiting_on": waiting}},
        project=state["project"],
        project_root=state["root"],
    )
    click.echo(f"{canonical} is awaiting {waiting or 'review'}: {url}")


# ---------------------------------------------------------------------------
# pr list / status / monitor
# ---------------------------------------------------------------------------

def list_prs(project: str | None, days: int, fmt: str) -> None:
    """`endless pr list`: the view as a table, agent lines or JSON."""
    found = rows(project, days)
    if fmt == "json":
        click.echo(json.dumps(found, indent=2))
        return
    if fmt == "agent":
        for r in found:
            click.echo(
                f"E-{r['id']} project={r['project']} delivery={r['delivery']} "
                f"status={r['status']} waiting_on={r['waits']['label'] or '-'} "
                f"pr={r.get('pr_url') or '-'} "
                + (f"split_from=E-{r['split_from']} " if r.get('split_from') else "")
                + f"title={r['title']}")
        return
    if not found:
        click.echo("No task delivers as a pull request or upstream. Set one "
                   "with `endless task update <id> --delivery pr`.")
        return
    from tabulate import tabulate

    table = []
    for r in found:
        title = r["title"]
        if r.get("split_from"):
            title = f"↳ (split from E-{r['split_from']}) {title}"
        table.append([f"E-{r['id']}", r["project"], r["delivery"], r["status"],
                      r["waits"]["label"] or "—", r.get("pr_url") or "—", title])
    click.echo(tabulate(table, headers=["Task", "Project", "Delivery", "Status",
                                        "Waiting on", "Pull request", "Title"]))


def status_prs(project: str | None, days: int, live: bool) -> None:
    """`endless pr status` / `pr monitor`: Go draws the view."""
    from endless.event_bridge import _resolve_endless_go

    config.require_db_context()
    cmd = [_resolve_endless_go(), *config.go_db_context_args(), "pr", "status",
           "--days", str(days)]
    if project:
        cmd += ["--project", project]
    if live:
        cmd.append("--monitor")
    try:
        subprocess.run(cmd)
    except KeyboardInterrupt:
        pass


# ---------------------------------------------------------------------------
# pr sync
# ---------------------------------------------------------------------------

def sync_changes(task: dict, pr: dict) -> dict:
    """The fields a sync writes for one awaiting task, given its PR's state.

    A merge settles it as `merged`; a close without merge is the receiver
    declining it, with their closing words kept as `denial`; a review asking
    for changes sends it back to `underway`; otherwise only who it waits on is
    refreshed. Empty when nothing changed.
    """
    state = (pr.get("state") or "").upper()
    if state == "MERGED":
        return {"status": MERGED, "waiting_on": ""}
    if state == "CLOSED":
        return {"status": DECLINED, "waiting_on": "",
                "reason": f"The pull request was closed without merging: {task['pr_url']}",
                "denial": pr.get("closing") or "(closed without a comment)"}
    if (pr.get("review_decision") or "") == "CHANGES_REQUESTED":
        return {"status": UNDERWAY}
    waiting = ",".join(pr.get("reviewers") or []) or "maintainers"
    if waiting != (task.get("waiting_on") or ""):
        return {"waiting_on": waiting}
    return {}


def sync(task_ids: tuple[int, ...], project: str | None) -> None:
    """`endless pr sync`: record what happened to each awaiting task's PR."""
    from endless.event_bridge import emit_event

    targets = [r for r in rows(project) if r["status"] == AWAITING]
    if task_ids:
        wanted = set(task_ids)
        targets = [r for r in targets if r["id"] in wanted]
        missing = wanted - {r["id"] for r in targets}
        for tid in sorted(missing):
            click.echo(f"E-{tid}: not awaiting a pull request; skipped")
    if not targets:
        click.echo("No task is awaiting a pull request.")
        return
    for t in targets:
        tid = f"E-{t['id']}"
        if not t.get("pr_url"):
            click.echo(f"{tid}: awaiting, but no pull request is recorded; "
                       f"set one with `endless task update {tid} --pr-url <url>`")
            continue
        pr = _go(["view", "--url", t["pr_url"]])
        fields = sync_changes(t, pr)
        if not fields:
            click.echo(f"{tid}: still awaiting {t['waits']['label'] or 'review'}")
            continue
        emit_event(
            kind="task.fields_updated",
            entity_type="task",
            entity_id=str(t["id"]),
            payload={"fields": fields},
            project=t["project"],
        )
        if "status" in fields:
            click.echo(f"{tid}: {AWAITING} → {fields['status']}")
        else:
            click.echo(f"{tid}: now awaiting {fields['waiting_on']}")
