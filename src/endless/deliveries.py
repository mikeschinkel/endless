"""What each delivery declares: a pass-through client for `endless-go delivery`.

A delivery (E-2787) is where a task's finished work goes: merged here, a pull
request the user's team merges, a submission to an upstream maintainer, or
findings read in Endless. This module holds NO list of deliveries and NO fact
about one; `internal/delivery` does. Code branches on what a delivery declares
(``get("submits_externally", slug) == "true"``), never on which one it is
(ED-1623).

It shares `task_types`' binary resolution: the same endless-go answers both.
"""

import subprocess

from endless import agent_help, task_types


def _run(*args: str) -> str:
    argv = [task_types._binary(), "delivery", *args]
    result = subprocess.run(argv, capture_output=True, text=True)
    if result.returncode == 0:
        return result.stdout
    detail = result.stderr.strip() or f"exited {result.returncode}"
    raise agent_help.report_if(
        f"endless-go could not answer `delivery {' '.join(args)}`, so the "
        "deliveries are unavailable and the command did not run.",
        "endless-go is older than this endless, or cannot run at all",
        "retry with a property or delivery name endless-go knows",
        "reinstalling a matching pair of endless and endless-go on their own "
        "machine",
        text=(f"could not read the deliveries.\n\n"
              f"    {' '.join(argv)}\n"
              f"    -> {detail}\n"),
    )


def slugs() -> tuple[str, ...]:
    """Every delivery's slug, in id order."""
    return tuple(_run("slugs").split())


def get(prop: str, slug: str) -> str:
    """The delivery's value for the property."""
    return _run("get", prop, slug).strip()


def is_(prop: str, slug: str | None) -> bool:
    """Whether a bool property is true for the delivery; False for none."""
    return bool(slug) and get(prop, slug) == "true"


def with_(prop: str, value: str) -> tuple[str, ...]:
    """The slugs of the deliveries with that value, in id order."""
    return tuple(_run("with", prop, value).split())


# The CLI's word for clearing a task's own delivery, so it inherits again.
INHERIT = "inherit"


# Read once at import: click decorators in cli.py consume it at decoration
# time, as task_types.TASK_TYPES is.
DELIVERY_SLUGS: tuple[str, ...] = slugs()
