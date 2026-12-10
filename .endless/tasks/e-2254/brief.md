Plan, with Mike, the change that makes epics and groups behave as containers rather than as do-tasks, per three accepted decisions:

- ED-1610: an epic carries `objective` and `strategy` task_content rows (typically never a plan), and both are required to claim or spawn it, not to file it.
- ED-1611: groupings get their own task type, `group`. A group needs only a title and description, its completion derives from its children, epics and groups never nest in each other, and a group's session only coordinates.
- ED-1612: epic and group rows show container states instead of task actions. An epic shows unplanned (the pencil, meaning the epic itself lacks an objective or strategy), submitted, underway or complete. A group shows submitted, underway or complete. These are display names, not new statuses. project status gets four sections: urgent, epics, groups, other.

The work also covers sorting today's open epics into epics and groups (an agent proposes the split, Mike approves it, and existing epic plans move into objective and strategy case by case), and updating the guides that still describe epics as needing a plan.

Why it exists: session monitor shows an epic with the same plan pencil as a task whenever any child is unplanned, even when the epic has a plan, so Mike misses the E and asks for planning or verification that only applies to do-tasks.

The Analysis field holds a first pass at the open questions, written on 2026-10-11 by the E-2250 session before this task became a plan task. It is a starting point only: nothing in it has been decided, its recommendations and leanings are unconfirmed, and its code references predate later changes (E-2301 has since changed how the plan gate treats epics). Re-check the code and take every question to Mike before writing the plan.

Done means: a plan Mike approves, itemized for a todo, covering the type, the content rows and gate, the display, the epic sort, and the guide updates.
