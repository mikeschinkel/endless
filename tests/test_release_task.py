"""E-2687: the `release` task type, the `ships_in` relation, and auto-join.

A release is a task of type `release`; the tasks that ship in it link to it
with `ships_in`, which gates it exactly as `blocked_by` does. In a project with
`"releases": "on"`, a todo or bugfix filed at (or promoted to) now/urgent joins
the single unfrozen open release, creating one when there is none.
"""

import json

import click
import pytest
from click.testing import CliRunner

from endless import config, db, releases, task_cmd
from endless.cli import main


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _invoke(*args, ok=True):
    result = CliRunner().invoke(main, list(args))
    if ok:
        assert result.exit_code == 0, result.output
    return result


def _releases_on(project_dir, value="on"):
    cfg_dir = project_dir / ".endless"
    cfg_dir.mkdir(exist_ok=True)
    (cfg_dir / "config.json").write_text(json.dumps({"releases": value}))


def _last_id() -> int:
    return db.query("SELECT max(id) AS id FROM tasks")[0]["id"]


def _type(item_id: int) -> str:
    return task_cmd._task_type_slug(item_id)


def _ships_in(item_id: int) -> list[int]:
    return releases.releases_of(item_id)


def _release_ids() -> list[int]:
    return [r["id"] for r in db.query(
        "SELECT t.id FROM live_tasks t JOIN task_types tt ON tt.id = t.type_id "
        "WHERE tt.slug = 'release' ORDER BY t.id")]


def _set_status(item_id: int, status: str) -> None:
    db.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, item_id))


def _added(output: str, title: str) -> int:
    """The id `task add` printed for `title` — not max(id), since auto-join may
    create a release after it."""
    import re
    return int(re.search(rf"Added E-(\d+): {re.escape(title)}\n", output).group(1))


def _add(title="Fix the widget", *extra):
    out = _invoke("task", "add", title, "--description", title, *extra).output
    return _added(out, title)


def _release(title="Next release after v1.2.0"):
    return task_cmd.add_item(title, description=title, task_type="release")


# ---------------------------------------------------------------------------
# The type and the relation (P1-P6)
# ---------------------------------------------------------------------------

def test_release_is_a_type_add_and_update_accept(seeded_project_at_cwd):
    rid = _add("Next release after v1.2.0", "--type", "release")
    assert _type(rid) == "release"
    tid = _add("Fix the widget", "--type", "todo")
    _invoke("task", "update", str(tid), "--type", "release")
    assert _type(tid) == "release"


def test_release_title_is_exempt_from_the_verb_rule(seeded_project_at_cwd, monkeypatch):
    """"Next release" leads with no verb; a release names what it ships."""
    rid = task_cmd.add_item("Next release", description="Next release", task_type="release")
    assert _type(rid) == "release"


def test_release_finishes_through_the_implementation_lane(seeded_project_at_cwd):
    assert "completed" in task_cmd._type_forbidden_statuses("release")
    assert "unverified" not in task_cmd._type_forbidden_statuses("release")


def test_ships_in_is_registered_with_labels_on_both_ends():
    assert task_cmd.CANONICAL_DEP_TYPES["ships_in"] == ("ships_in", False)
    assert task_cmd.CANONICAL_DEP_TYPES["ships"] == ("ships_in", True)
    assert "ships_in" in task_cmd.STORED_DEP_TYPES
    assert task_cmd.RELATION_LABELS["ships_in"] == "Ships in"
    assert task_cmd.RELATION_LABELS["ships"] == "Ships"
    assert task_cmd.GATING_DEP_TYPES == ("blocks", "ships_in")
    assert set(task_cmd.GATING_INVERSE_VIEWS) == {"blocked_by", "ships"}


def test_task_link_accepts_ships_in_and_show_labels_both_ends(seeded_project_at_cwd):
    rid = _release()
    tid = task_cmd.add_item("Fix the widget", description="Fix the widget")
    _invoke("task", "link", str(tid), "--to", str(rid), "--type", "ships_in")
    assert _ships_in(tid) == [rid]
    assert "Ships in:" in _invoke("task", "show", str(tid)).output
    assert "Ships:" in _invoke("task", "show", str(rid)).output


def test_ships_in_needs_a_release_target(seeded_project_at_cwd):
    a = task_cmd.add_item("Fix the widget", description="Fix the widget")
    b = task_cmd.add_item("Fix the gadget", description="Fix the gadget")
    with pytest.raises(click.ClickException, match="not a release task"):
        task_cmd.link_tasks(a, b, "ships_in")
    r1, r2 = _release(), _release("Next release after v2.0.0")
    with pytest.raises(click.ClickException, match="does not ship in another release"):
        task_cmd.link_tasks(r1, r2, "ships_in")


def test_an_unfinished_ships_in_task_gates_the_release(seeded_project_at_cwd):
    rid = _release()
    tid = task_cmd.add_item("Fix the widget", description="Fix the widget", plan="# Plan")
    task_cmd.link_tasks(tid, rid, "ships_in")
    task_cmd.update_plan(rid, plan="# Plan", keep_status=True)
    assert [r["id"] for r in task_cmd._live_blockers(rid)] == [tid]
    for verb in ("claim", "spawn", "prime", "land"):
        with pytest.raises(click.ClickException, match="blocked by"):
            task_cmd._require_unblocked(rid, verb)
    # The contributing task is not gated by its release.
    assert task_cmd._live_blockers(tid) == []
    _set_status(tid, "assumed")
    assert task_cmd._live_blockers(rid) == []


def test_task_next_omits_a_gated_release(seeded_project_at_cwd):
    rid = _release()
    tid = task_cmd.add_item("Fix the widget", description="Fix the widget", plan="# Plan")
    task_cmd.link_tasks(tid, rid, "ships_in")
    out = _invoke("task", "next", "--json").output
    ids = [r["id"] for r in json.loads(out[:out.rindex("}") + 1])["rows"]]
    assert f"E-{rid}" not in ids and rid not in ids


# ---------------------------------------------------------------------------
# The opt-in (P7, P8)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,on", [("on", True), ("off", False),
                                      ("unset", False), (True, False)])
def test_releases_opt_in_reader(tmp_path, value, on):
    _releases_on(tmp_path, value)
    assert config.project_releases_on(tmp_path) is on


def test_releases_reader_is_off_without_a_config(tmp_path):
    assert config.project_releases_on(tmp_path) is False


@pytest.mark.parametrize("value", [None, "off", "unset"])
def test_no_release_is_made_without_the_opt_in(seeded_project_at_cwd, value):
    if value is not None:
        _releases_on(seeded_project_at_cwd, value)
    tid = _add()
    _invoke("task", "update", str(_add("Fix the gadget", "--phase", "later")),
            "--phase", "now")
    assert _release_ids() == []
    assert _ships_in(tid) == []


# ---------------------------------------------------------------------------
# Auto-join at task add (P9-P13, P15, P21)
# ---------------------------------------------------------------------------

def test_a_now_todo_joins_the_single_open_release(seeded_project_at_cwd):
    _releases_on(seeded_project_at_cwd)
    rid = _release()
    out = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget").output
    tid = _added(out, "Fix the widget")
    assert _ships_in(tid) == [rid]
    assert f"E-{tid} ships in E-{rid}" in out


@pytest.mark.parametrize("phase", ["now", "urgent"])
def test_with_no_open_release_one_is_created(seeded_project_at_cwd, phase):
    _releases_on(seeded_project_at_cwd)
    out = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget",
                  "--type", "bugfix", "--phase", phase).output
    (rid,) = _release_ids()
    row = db.query("SELECT title, phase, parent_id FROM tasks WHERE id = ?", (rid,))[0]
    assert (row["title"], row["phase"], row["parent_id"]) == ("Next release", "now", None)
    tid = _added(out, "Fix the widget")
    assert _ships_in(tid) == [rid]
    assert f"ships in E-{rid} (created it)" in out


def test_several_open_releases_refuse_naming_them(seeded_project_at_cwd):
    _releases_on(seeded_project_at_cwd)
    r1, r2 = _release(), _release("Next release after v2.0.0")
    before = _last_id()
    result = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget",
                     ok=False)
    assert result.exit_code != 0
    assert f"E-{r1}" in result.output and f"E-{r2}" in result.output
    assert "--release" in result.output and "--no-release" in result.output
    assert _last_id() == before   # refused before anything was filed


def test_release_flag_joins_the_named_release(seeded_project_at_cwd):
    _releases_on(seeded_project_at_cwd)
    _release()
    r2 = _release("Next release after v2.0.0")
    tid = _add("Fix the widget", "--release", str(r2))
    assert _ships_in(tid) == [r2]


@pytest.mark.parametrize("bad", ["todo", "closed", "other-project"])
def test_release_flag_refuses_what_is_not_an_open_release_here(seeded_project_at_cwd, bad):
    _releases_on(seeded_project_at_cwd)
    if bad == "todo":
        target = task_cmd.add_item("Fix the gadget", description="Fix the gadget")
    else:
        target = _release()
        if bad == "closed":
            _set_status(target, "assumed")
        else:
            db.execute(
                "INSERT INTO projects (name, path, status, created_at, updated_at) "
                "VALUES ('other', '/nowhere', 'active', datetime('now'), datetime('now'))")
            db.execute("UPDATE tasks SET project_id = (SELECT id FROM projects "
                       "WHERE name = 'other') WHERE id = ?", (target,))
    before = _last_id()
    result = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget",
                     "--release", str(target), ok=False)
    assert result.exit_code != 0
    assert f"--release E-{target}" in result.output
    assert _last_id() == before


def test_no_release_records_the_field_and_never_joins(seeded_project_at_cwd):
    _releases_on(seeded_project_at_cwd)
    tid = _add("Fix the widget", "--no-release", "--phase", "later")
    assert db.scalar("SELECT no_release FROM tasks WHERE id = ?", (tid,)) == 1
    _invoke("task", "update", str(tid), "--phase", "now")
    assert _ships_in(tid) == []
    assert _release_ids() == []


@pytest.mark.parametrize("extra", [
    ("--type", "research", "--justification", "Needs a separate look"),
    ("--type", "brainstorm", "--justification", "Needs a separate look"),
    ("--type", "epic"),
    ("--type", "release"),
    ("--phase", "next"), ("--phase", "later"), ("--phase", "maybe"),
])
def test_these_never_auto_join(seeded_project_at_cwd, extra):
    _releases_on(seeded_project_at_cwd)
    title = "Explore the widget" if "research" in extra or "brainstorm" in extra \
        else "Next release after v1" if "release" in extra else "Fix the widget"
    tid = _add(title, *extra)
    assert _ships_in(tid) == []
    expected = [tid] if "release" in extra else []
    assert _release_ids() == expected


# ---------------------------------------------------------------------------
# Promotion (P14)
# ---------------------------------------------------------------------------

def test_moving_to_now_joins_like_task_add(seeded_project_at_cwd):
    _releases_on(seeded_project_at_cwd)
    tid = _add("Fix the widget", "--phase", "later")
    assert _release_ids() == []
    _invoke("task", "update", str(tid), "--phase", "urgent")
    (rid,) = _release_ids()
    assert _ships_in(tid) == [rid]


def test_promotion_with_several_open_releases_refuses_and_changes_nothing(
        seeded_project_at_cwd):
    _releases_on(seeded_project_at_cwd)
    tid = _add("Fix the widget", "--phase", "later")
    r1, r2 = _release(), _release("Next release after v2.0.0")
    result = _invoke("task", "update", str(tid), "--phase", "now", ok=False)
    assert result.exit_code != 0 and f"E-{r1}" in result.output
    assert db.scalar("SELECT phase FROM tasks WHERE id = ?", (tid,)) == "later"
    _invoke("task", "update", str(tid), "--phase", "now", "--release", str(r2))
    assert _ships_in(tid) == [r2]


def test_resaving_a_now_task_does_not_join(seeded_project_at_cwd):
    tid = _add()
    _releases_on(seeded_project_at_cwd)
    _invoke("task", "update", str(tid), "--phase", "now")
    assert _ships_in(tid) == []


# ---------------------------------------------------------------------------
# Freezing, exclusions, inclusion (P16-P19)
# ---------------------------------------------------------------------------

def _exclusions(release_id: int) -> list[str]:
    from endless import plan_items
    return [it["statement"] for it in plan_items.items(release_id)
            if it["kind"] == "exclusion"]


def test_a_frozen_release_never_gains_a_link_and_records_an_exclusion(
        seeded_project_at_cwd):
    _releases_on(seeded_project_at_cwd)
    frozen = _release()
    _set_status(frozen, "underway")
    out = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget").output
    tid = _added(out, "Fix the widget")
    (new,) = [r for r in _release_ids() if r != frozen]
    assert _ships_in(tid) == [new]
    assert releases.shipped_by(frozen) == []
    assert _exclusions(frozen) == [f"Excludes E-{tid}"]
    assert f"Excludes E-{tid}" in out


def test_frozen_and_one_unfrozen_joins_the_unfrozen(seeded_project_at_cwd):
    _releases_on(seeded_project_at_cwd)
    frozen, open_ = _release(), _release("Next release after v2.0.0")
    _set_status(frozen, "underway")
    tid = _add()
    assert _ships_in(tid) == [open_]
    assert _exclusions(frozen) == [f"Excludes E-{tid}"]


@pytest.mark.parametrize("status", ["unverified", "unlanded", "landed"])
def test_a_release_past_underway_is_skipped_without_an_exclusion(
        seeded_project_at_cwd, status):
    """Q9: its items are frozen, so it records nothing, and says so."""
    _releases_on(seeded_project_at_cwd)
    frozen = _release()
    _set_status(frozen, status)
    out = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget").output
    tid = _added(out, "Fix the widget")
    assert frozen not in _ships_in(tid) and _ships_in(tid)
    assert _exclusions(frozen) == []
    assert "no exclusion was recorded" in out


def test_withdrawing_the_exclusion_moves_the_link_and_removes_the_empty_release(
        seeded_project_at_cwd):
    from endless import plan_items
    _releases_on(seeded_project_at_cwd)
    frozen = _release()
    _set_status(frozen, "underway")
    tid = _add()
    (created,) = [r for r in _release_ids() if r != frozen]
    (item,) = [it for it in plan_items.items(frozen) if it["kind"] == "exclusion"]
    _invoke("task", "plan", "withdraw", str(frozen), item["label"])
    assert _ships_in(tid) == [frozen]
    assert _release_ids() == [frozen]
    assert db.scalar("SELECT removed FROM tasks WHERE id = ?", (created,)) == 1


def test_a_release_someone_else_uses_is_kept_after_the_move(seeded_project_at_cwd):
    from endless import plan_items
    _releases_on(seeded_project_at_cwd)
    frozen = _release()
    _set_status(frozen, "underway")
    tid = _add()
    other = _add("Fix the gadget")
    (created,) = [r for r in _release_ids() if r != frozen]
    assert _ships_in(other) == [created]
    item = [it for it in plan_items.items(frozen)
            if it["statement"] == f"Excludes E-{tid}"][0]
    _invoke("task", "plan", "withdraw", str(frozen), item["label"])
    assert _ships_in(tid) == [frozen]
    assert created in _release_ids()


# ---------------------------------------------------------------------------
# Guides and handoffs (P22)
# ---------------------------------------------------------------------------

RELEASE_TERMS = ("ships_in", "--no-release", "--release E-NNNN", "Release tasks",
                 "frozen")


def _render_guide(binary, name, releases_on):
    import subprocess
    from pathlib import Path
    path = Path(__file__).resolve().parent.parent / "docs" / "guide" / name
    result = subprocess.run(
        [str(binary), "template", "render", "--file", str(path)],
        input=json.dumps({"releases": releases_on}),
        capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_guides_describe_releases_only_when_on(endless_go_bin):
    on = _render_guide(endless_go_bin, "tasks.md", True)
    off = _render_guide(endless_go_bin, "tasks.md", False)
    for term in RELEASE_TERMS:
        assert term in on, term
    for term in ("ships_in", "--no-release", "Release tasks"):
        assert term not in off, term
    assert "ships_in" in _render_guide(endless_go_bin, "index.md", True)
    assert "ships_in" not in _render_guide(endless_go_bin, "index.md", False)


def test_guide_conditions_answer_releases(seeded_project_at_cwd, monkeypatch):
    from endless import cli
    monkeypatch.setattr(config, "enclosing_project_root",
                        lambda cwd=None: seeded_project_at_cwd)
    assert cli.guide_conditions()["releases"] is False
    _releases_on(seeded_project_at_cwd)
    assert cli.guide_conditions()["releases"] is True


def test_spawn_handoff_carries_releases_from_the_tasks_project(seeded_project_at_cwd):
    tid = task_cmd.add_item("Fix the widget", description="Fix the widget")
    assert task_cmd._releases_on_for_task(tid) is False
    _releases_on(seeded_project_at_cwd)
    assert task_cmd._releases_on_for_task(tid) is True


# ---------------------------------------------------------------------------
# Telling a frozen release's live session (P20)
# ---------------------------------------------------------------------------

@pytest.fixture
def sends(monkeypatch):
    """Record session-send calls instead of starting a `claude -p` relay; the
    frozen release's holder is ES-77 unless a test says otherwise."""
    sent = []
    monkeypatch.setattr(task_cmd, "_planning_session", lambda item_id: 77)

    def send(session_id, message, sender):
        sent.append((session_id, message, sender))
        return True, False, ""
    monkeypatch.setattr(task_cmd, "send_to_session", send)
    return sent


def test_a_frozen_release_s_live_session_is_told_which_item_to_withdraw(
        seeded_project_at_cwd, sends):
    from endless import plan_items
    _releases_on(seeded_project_at_cwd)
    frozen = _release()
    _set_status(frozen, "underway")
    out = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget").output
    tid = _added(out, "Fix the widget")
    (created,) = [r for r in _release_ids() if r != frozen]
    (item,) = [it for it in plan_items.items(frozen) if it["kind"] == "exclusion"]
    ((session_id, message, sender),) = sends
    assert (session_id, sender) == (77, "endless-release")
    assert f"E-{tid} was filed while E-{frozen} is frozen, so it ships in E-{created}" in message
    assert f"endless task plan withdraw E-{frozen} {item['label']} --db main" in message
    assert f"Told ES-77, which holds E-{frozen}" in out


def test_a_release_past_underway_is_told_how_to_include_the_task(
        seeded_project_at_cwd, sends):
    _releases_on(seeded_project_at_cwd)
    frozen = _release()
    _set_status(frozen, "unverified")
    tid = _add()
    ((_, message, _),) = sends
    assert "no exclusion was recorded" in message
    assert f"endless task update E-{tid} --release E-{frozen} --db main" in message


def test_no_live_session_means_no_message(seeded_project_at_cwd, sends, monkeypatch):
    monkeypatch.setattr(task_cmd, "_planning_session", lambda item_id: None)
    _releases_on(seeded_project_at_cwd)
    frozen = _release()
    _set_status(frozen, "underway")
    out = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget").output
    assert sends == []
    assert "Told ES-" not in out


def test_an_unfrozen_join_messages_nobody(seeded_project_at_cwd, sends):
    _releases_on(seeded_project_at_cwd)
    _release()
    _add()
    assert sends == []


def test_a_failed_send_says_so_and_keeps_the_filing(seeded_project_at_cwd, monkeypatch):
    monkeypatch.setattr(task_cmd, "_planning_session", lambda item_id: 77)
    monkeypatch.setattr(task_cmd, "send_to_session",
                        lambda *a: (False, False, "no running agent was found in ES-77's pane"))
    _releases_on(seeded_project_at_cwd)
    frozen = _release()
    _set_status(frozen, "underway")
    out = _invoke("task", "add", "Fix the widget", "--description", "Fix the widget").output
    tid = _added(out, "Fix the widget")
    assert _ships_in(tid) and frozen not in _ships_in(tid)
    assert (f"Could not tell ES-77, which holds E-{frozen}: "
            "no running agent was found in ES-77's pane") in out
