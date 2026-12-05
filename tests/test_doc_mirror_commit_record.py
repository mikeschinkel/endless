"""E-2703: a failed write-time mirror commit is recorded in the errors channel.

Printed alone, the 2026-11-26 failure that left ED-1679's mirror uncommitted
on main left nothing to read when it blocked a land three days later. Each of
commit_changes_on_main's three failure branches now records WARN-0039 with the
underlying message as detail, and still warns.
"""

import os
import stat
import subprocess
from pathlib import Path

import pytest

from endless import agent_help, doc_mirror, main_commit

PATH_ = ".endless/decisions/ED-1679.md"


@pytest.fixture
def records(monkeypatch):
    got = []
    monkeypatch.setattr(
        agent_help.warn, "record",
        lambda code, summary, **kw: got.append({"code": code, "summary": summary, **kw}),
    )
    return got


def _fake_endless_go(bindir: Path, body: str) -> None:
    bindir.mkdir(parents=True, exist_ok=True)
    exe = bindir / "endless-go"
    exe.write_text("#!/bin/sh\n" + body)
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)


def test_missing_endless_go_is_recorded(tmp_path, monkeypatch, records, capsys):
    monkeypatch.setattr(main_commit.shutil, "which", lambda name: None)

    doc_mirror.commit_changes_on_main(tmp_path, [main_commit.replace(PATH_, "x\n")], "s")

    assert [r["code"] for r in records] == ["WARN-0039"]
    assert "endless-go not on PATH" in records[0]["summary"]
    assert PATH_ in records[0]["summary"]
    assert "not written" in capsys.readouterr().err


def test_unstartable_endless_go_is_recorded(tmp_path, monkeypatch, records):
    monkeypatch.setattr(main_commit.shutil, "which", lambda name: "/nonexistent/endless-go")

    def boom(*a, **kw):
        raise OSError("exec format error")

    monkeypatch.setattr(main_commit.subprocess, "run", boom)

    doc_mirror.commit_changes_on_main(tmp_path, [main_commit.replace(PATH_, "x\n")], "s")

    assert [r["code"] for r in records] == ["WARN-0039"]
    assert "could not be started" in records[0]["summary"]
    assert records[0]["detail"] == "exec format error"


def test_failing_commit_is_recorded_with_its_message(tmp_path, monkeypatch, records):
    _fake_endless_go(tmp_path / "bin", "echo 'index.lock: File exists' >&2\nexit 1\n")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")

    doc_mirror.commit_changes_on_main(tmp_path, [main_commit.replace(PATH_, "x\n")], "s")

    assert [r["code"] for r in records] == ["WARN-0039"]
    assert "commit-changes failed" in records[0]["summary"]
    assert records[0]["detail"] == "index.lock: File exists"


def test_a_successful_commit_records_nothing(tmp_path, monkeypatch, records):
    _fake_endless_go(tmp_path / "bin", "exit 0\n")
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")

    doc_mirror.commit_changes_on_main(tmp_path, [main_commit.replace(PATH_, "x\n")], "s")

    assert records == []


def test_the_code_is_in_the_go_catalog():
    # `endless-go errors record` refuses an unknown code, silently here since
    # record never raises — so a typo would lose every incident.
    root = Path(__file__).resolve().parents[1]
    codes = (root / "internal/faults/codes.go").read_text()
    assert f'ID:       "{doc_mirror.MIRROR_UNCOMMITTED_CODE}"' in codes
    assert f"## {doc_mirror.MIRROR_UNCOMMITTED_CODE} — mirror-uncommitted" in (
        root / "docs/errors.md").read_text()
