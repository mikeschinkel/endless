# Using Endless in forks of non-Endless projects: synthesis

## The principle

**My fork is my fork and follows my rules; what I submit as a PR follows the maintainer's rules.**
Endless runs openly on the fork, like on any project. Only the branch sent
upstream has to be free of Endless. A visible `.endless/` in a public fork is
acceptable, and it may even make people curious about Endless.

The rejected alternatives were keeping Endless state outside the checkout
(a sidecar store, or a host project owning tasks that write into an
"external checkout") and keeping it inside the checkout but hidden
(`.git/info/exclude` plus an orphan ledger branch). Both fight Endless at
every step, and the host-project version limits how a developer can work
on the PR. → **ED-1702**

## How Endless leaks into upstream

- files: `.endless/`, plus Endless's edits to shared files such as CLAUDE.md,
  `.claude/` settings and justfile
- auto-commits on main, which stop the fork's main from fast-forwarding
  from upstream
- `E-NNNN:` commit prefixes, `task/NNNN` branch names, ES- session ids
- the land model: Endless assumes work finishes by merging into the
  project's main, but upstream work finishes when a stranger merges it,
  possibly weeks later

## Branch shape in a fork

- `main` mirrors upstream exactly. GitHub's "Sync fork" keeps it current.
- `endless-main` is Endless's default branch (where its auto-commits go,
  building on the default-branch work in E-2684) and the fork's GitHub
  default branch.
- Sync runs one way, `main` → `endless-main`, never the reverse.
- The clean branch bases on `main`, which *is* upstream.
- Endless never edits a file that upstream also owns. Its rules go in files
  of its own, so the list of paths to exclude is exact.

## The clean branch: build it, don't scrub it

Scrubbing is fragile when it rewrites a branch's history to filter Endless
out. It is safe when the clean branch is **built**: start from `main`, apply
only the task's changes outside Endless's paths, and write commits in the
maintainer's style. Nothing Endless-shaped is ever in the branch's ancestry.
Review rounds **append** clean commits instead of rebuilding and
force-pushing, so the clean branch lives as long as the PR.

Every push goes through a **leak gate** first: a deterministic scan
(Endless paths, `E-`/`ES-` ids, `Endless:` prefixes, `task/` branch names)
that blocks the push, followed by an agent review for judgment cases.

A per-fork **upstream-conventions profile** records the maintainer's rules:
commit style, squash vs. atomic commits, sign-off, branch naming, PR
template, and whether force-pushing is OK. An agent drafts it from
CONTRIBUTING at registration.

## Delivery is an attribute, not a task type

A `pr` task type was considered and rejected. Type answers *what kind of
work* a task is (todo, bugfix, docs). What differs here is *where the work
goes and who merges it*, a separate axis. An upstream fix is still a bugfix.
Tasks get a **delivery** attribute:

- `land`: today's behavior and the default.
- `pr`: merged by the user's team or client. The branch is pushed as it is,
  with review and merge status tracked.
- `upstream`: arm's-length submission to a maintainer. It gets the clean
  branch, leak gate, conventions profile and the long wait.

A project sets the default (a fork defaults to `upstream`) and a task can
override it. Fork-only work stays `land`. The user made this call, but it is
recorded in the implementing task, not as a decision: it is that task's
design. It also means the task-type lifecycle work (E-2330) should treat the
land process as its own axis, not as a property of each type.

One plan task carries the whole lifecycle. No epic is required. A maintainer
asking for a split becomes a new linked plan task, with an epic only if the
user wants one.

## Waiting, review rounds and the PR manager

- **Waiting on someone outside the system** is new for Endless. It is a
  useful case for working out external blocking in general.
- **Polling** through a forge adapter, using the forge's API (not `gh`, per
  the secrets work), GitHub first, with Codeberg and GitLab later. The
  interval is set per task, from 1 to 30 days, and there is an on-demand
  refresh. A review moves the task back to underway; a merge or close
  settles it.
- **Human in the loop** for every outward step for now: pushes, opening the
  PR, and replies, which speak as the user in someone else's project.
  Automation is deferred. → **ED-1703**
- **Streamlining** is what makes it compelling: one command fetches a review
  round, the agent drafts the commits and replies, and the user approves the
  diff, the leak-gate result and the drafts at once.
- **A cross-project PR list** makes Endless the user's PR manager. A planned
  PR that hasn't been submitted yet is tracked, so it can't get lost (which
  had just happened).

The user sees this as a likely killer feature: "Endless keeps track of your
upstream contributions" asks very little of someone who would never adopt a
whole task tracker.

## Follow-ups

Decisions: ED-1702, ED-1703.

Tasks (plan → todo, phase next, cleaning up after E-2768). Seven were
filed at first, then consolidated to three under ED-1550, which says
several parts of one cause belong in one task:

- E-2787 Add a delivery attribute to tasks: land, pr or upstream. It
  covers the lifecycle and the waiting state, plus the cross-project PR
  list (folded in from E-2790). It precedes the other two.
- E-2789 Submit a task upstream on a clean branch from a fork. It covers
  fork registration, the clean branch, the leak gate and review rounds
  (folded in from E-2788, E-2791 and E-2793).
- E-2792 Sync PR status from forges through a pluggable adapter. It stays
  separate because it alone waits on the secrets broker work.

## Open threads

- The link verb for a split-off PR task ("split from"?) gets decided when
  E-2787 is built.
- E-2789 may need splitting into smaller tasks when its plan is written.
  Decide that during planning; it doesn't need separate tasks today.
- A public fork carries its ledger publicly. E-2603 (secure Endless use in
  public repositories) and E-2605 (filter secrets from committed text)
  apply to every fork registered this way.
- E-2220 (forks of Endless-using projects) is a separate case. Delivery
  `pr` may cover its submission side.
