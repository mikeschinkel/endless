"""E-2787: a task's delivery — land, pr, upstream or outcome — and what follows.

Driven against the endless-go this checkout builds: Go resolves a task's
delivery (its own, else the project's `.endless/config.json` default, else its
type's), validates it, and gates the status edges on it. gh is never called
here: the forge-facing parts are tested in Go against a fake (internal/forge),
and `pr sync`'s decisions are a pure function tested below.
"""

import json
import subprocess

import click
import pytest
from click.testing import CliRunner

from endless import db, pr_cmd, unlanded
from endless.cli import main

pytestmark = pytest.mark.real_land_gate

PLAN = ("Change the misspelled word in docs/widget.md and nothing else. This "
        "plan is long enough to pass the minimum plan length that task add "
        "enforces on a bugfix.")

_AGENT_VARS = ("CLAUDE_CODE_ENTRYPOINT", "__CFBundleIdentifier")


def _invoke(*args, ok=True):
    result = CliRunner().invoke(main, list(args))
    if ok:
        assert result.exit_code == 0, result.output
    return result


def _add(title="Fix a typo in the widget docs", *extra, ok=True):
    return _invoke("task", "add", title, "--type", "bugfix", "--description",
                   title, "--plan", PLAN, "--complexity", "low", "--risk", "low",
                   *extra, ok=ok)


def _last_id() -> int:
    return db.query("SELECT max(id) AS id FROM tasks")[0]["id"]


def _delivery_column(tid: int):
    row = db.query("SELECT (SELECT slug FROM deliveries WHERE id = t.delivery_id) AS d "
                   "FROM tasks t WHERE id = ?", (tid,))
    return row[0]["d"]


def _config(project_dir, cfg: dict):
    d = project_dir / ".endless"
    d.mkdir(exist_ok=True)
    (d / "config.json").write_text(json.dumps(cfg))


def _set_status(tid: int, status: str):
    db.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, tid))


# --- filing and updating -------------------------------------------------------


def test_add_records_a_delivery_the_type_allows(seeded_project_at_cwd):
    _add("Fix a typo in the widget docs", "--delivery", "pr")
    assert _delivery_column(_last_id()) == "pr"


def test_add_refuses_a_delivery_the_type_does_not_allow(seeded_project_at_cwd):
    res = _invoke("task", "add", "Explore widget ideas", "--type", "research",
                  "--brief", "b", "--justification", "j", "--description",
                  "Explore widget ideas", "--delivery", "pr", ok=False)
    assert res.exit_code != 0
    assert "cannot have delivery pr" in res.output


def test_a_task_with_no_delivery_stores_none(seeded_project_at_cwd):
    _add()
    assert _delivery_column(_last_id()) is None


def test_update_sets_and_inherit_clears(seeded_project_at_cwd):
    _add()
    tid = _last_id()
    _invoke("task", "update", str(tid), "--delivery", "upstream")
    assert _delivery_column(tid) == "upstream"
    _invoke("task", "update", str(tid), "--delivery", "inherit")
    assert _delivery_column(tid) is None


def test_retype_that_strands_a_delivery_is_refused(seeded_project_at_cwd):
    _add("Fix a typo in the widget docs", "--delivery", "pr")
    tid = _last_id()
    res = _invoke("task", "update", str(tid), "--type", "epic", ok=False)
    assert "cannot have delivery pr" in res.output


def test_a_plan_task_is_checked_against_what_it_becomes(seeded_project_at_cwd):
    _invoke("task", "add", "Fix the widget docs", "--type", "plan", "--brief",
            "b", "--description", "Fix the widget docs", "--becomes", "bugfix",
            "--delivery", "upstream", "--no-spawn")
    assert _delivery_column(_last_id()) == "upstream"


def test_update_records_submission_fields_and_denial(seeded_project_at_cwd):
    _add()
    tid = _last_id()
    _invoke("task", "update", str(tid), "--pr-url",
            "https://github.com/acme/widgets/pull/7", "--waiting-on",
            " alice , maintainers ,", "--denial", "Superseded by #9.")
    row = db.query("SELECT pr_url, waiting_on FROM tasks WHERE id = ?", (tid,))[0]
    assert row["pr_url"] == "https://github.com/acme/widgets/pull/7"
    assert row["waiting_on"] == "alice,maintainers"
    assert db.task_content(tid).get("denial") == "Superseded by #9."


# --- resolution ----------------------------------------------------------------


def test_project_default_applies_and_shows(seeded_project_at_cwd):
    _config(seeded_project_at_cwd, {"delivery": "pr"})
    _add()
    tid = _last_id()
    state = pr_cmd.task_state(tid)
    assert (state["delivery"], state["delivery_source"]) == ("pr", "project")
    assert "Delivery:" in _invoke("task", "show", str(tid)).output


def test_a_type_default_is_not_shown(seeded_project_at_cwd):
    _add()
    tid = _last_id()
    assert pr_cmd.task_state(tid)["delivery"] == "land"
    assert "Delivery:" not in _invoke("task", "show", str(tid)).output


def test_receiver_without_endless_needs_a_clean_branch(seeded_project_at_cwd):
    _config(seeded_project_at_cwd, {"receiver_uses_endless": "off"})
    _add("Fix a typo in the widget docs", "--delivery", "pr")
    assert pr_cmd.task_state(_last_id())["needs_clean_branch"] is True


def test_list_filters_by_resolved_delivery(seeded_project_at_cwd):
    _add("Fix a typo in the widget docs", "--delivery", "pr")
    pr_id = _last_id()
    _add("Fix a second typo in the docs")
    land_id = _last_id()
    out = _invoke("task", "list", "--delivery", "pr", "--agent").output
    assert f"E-{pr_id}" in out and f"E-{land_id}" not in out


# --- lifecycle -----------------------------------------------------------------


def test_awaiting_is_reachable_only_for_a_submitting_delivery(seeded_project_at_cwd):
    _add()
    land_id = _last_id()
    _add("Fix a second typo in the docs", "--delivery", "pr")
    pr_id = _last_id()
    for tid in (land_id, pr_id):
        _set_status(tid, "unlanded")
    refused = _invoke("task", "update", str(land_id), "--status", "awaiting", ok=False)
    assert "not a legal status change" in refused.output
    _invoke("task", "update", str(pr_id), "--status", "awaiting")
    _invoke("task", "update", str(pr_id), "--status", "merged")
    assert db.query("SELECT status FROM tasks WHERE id = ?", (pr_id,))[0]["status"] == "merged"


def test_split_from_links_both_ends(seeded_project_at_cwd):
    _add("Fix a typo in the widget docs", "--delivery", "pr")
    origin = _last_id()
    _add("Fix the other half of the docs", "--delivery", "pr",
         "--split-from", str(origin))
    piece = _last_id()
    assert "Split from:" in _invoke("task", "show", str(piece)).output
    assert "Split into:" in _invoke("task", "show", str(origin)).output
    found = {r["id"]: r for r in pr_cmd.rows()}
    assert found[piece]["split_from"] == origin


def test_pr_list_shows_planned_pull_requests(seeded_project_at_cwd):
    _add("Fix a typo in the widget docs", "--delivery", "pr")
    pr_id = _last_id()
    _add("Fix a second typo in the docs")
    land_id = _last_id()
    out = _invoke("pr", "list", "--agent").output
    assert f"E-{pr_id} " in out and f"E-{land_id} " not in out


# --- land and push gates -------------------------------------------------------


@pytest.fixture
def as_user(monkeypatch):
    for var in _AGENT_VARS:
        monkeypatch.delenv(var, raising=False)


def test_land_refuses_a_task_that_submits(seeded_project_at_cwd, tmp_path):
    _add("Fix a typo in the widget docs", "--delivery", "pr")
    tid = _last_id()
    _set_status(tid, "unlanded")
    with pytest.raises(click.ClickException) as exc:
        unlanded.require_landable(tid, tmp_path)
    assert "worktree push" in exc.value.message


def test_push_refuses_a_task_that_lands(seeded_project_at_cwd):
    _add()
    tid = _last_id()
    _set_status(tid, "unlanded")
    with pytest.raises(click.ClickException) as exc:
        unlanded.require_pushable(tid)
    assert "worktree land" in exc.value.message


def test_push_refuses_a_task_that_needs_a_clean_branch(seeded_project_at_cwd):
    _add("Fix a typo in the widget docs", "--delivery", "upstream")
    tid = _last_id()
    _set_status(tid, "unlanded")
    with pytest.raises(click.ClickException) as exc:
        unlanded.require_pushable(tid)
    assert "clean branch" in exc.value.message and "E-2789" in exc.value.message


def test_push_refuses_a_task_that_is_not_unlanded(seeded_project_at_cwd):
    _add("Fix a typo in the widget docs", "--delivery", "pr")
    tid = _last_id()
    with pytest.raises(click.ClickException) as exc:
        unlanded.require_pushable(tid)
    assert "not unlanded" in exc.value.message


def test_push_refuses_an_agent(seeded_project_at_cwd, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    with pytest.raises(click.ClickException) as exc:
        pr_cmd.push_worktree("E-1")
    assert "user's command" in exc.value.message


# --- pr sync's decisions -------------------------------------------------------


_TASK = {"id": 7, "pr_url": "https://github.com/acme/widgets/pull/7",
         "waiting_on": "maintainers"}


@pytest.mark.parametrize("pr, want", [
    ({"state": "MERGED"}, {"status": "merged", "waiting_on": ""}),
    ({"state": "OPEN", "review_decision": "CHANGES_REQUESTED"}, {"status": "underway"}),
    ({"state": "OPEN", "reviewers": ["alice"]}, {"waiting_on": "alice"}),
    ({"state": "OPEN"}, {}),
])
def test_sync_changes(pr, want):
    assert pr_cmd.sync_changes(_TASK, pr) == want


def test_sync_records_a_close_as_a_denial():
    got = pr_cmd.sync_changes(_TASK, {"state": "CLOSED", "closing": "Not needed."})
    assert got["status"] == "declined"
    assert got["denial"] == "Not needed."
    assert _TASK["pr_url"] in got["reason"]
