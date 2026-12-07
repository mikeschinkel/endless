# Plan: submit a task upstream on a clean branch

One task, four parts: registration, the clean branch, the leak gate, and
review rounds. It applies to every project whose `receiver_uses_endless` is
off: a fork of a project that does not use Endless, and a contractor's clone
of a team's repository. A task needs a clean branch when its delivery submits
externally and its resolved `receiver_uses_endless` is false (E-2787's
`NeedsCleanBranch`).

## Terms

- **Endless's branch**: `endless-main`. It holds Endless's commits and
  fork-only work, and it is the project's `default_branch`.
- **Upstream branch**: the receiver's default branch, read from the
  `upstream` remote (in the contractor case, from `origin`).
- **Endless paths**: `.endless/**` and `.claude/output-styles/Endless.md`.
  Endless edits no other path in such a project.
- **Endless's remote**: the remote that holds `endless-main`, or none.
- **Clean branch**: a branch built from the upstream branch that carries
  only the task's changes outside Endless paths, in the receiver's style.

## 1. Registration: `endless project init --upstream <remote>`

This works on a new checkout or one that is already registered, and it is
idempotent. In order:

1. **Remotes.** In a fork, `origin` is the user's fork and `upstream` is
   the receiver's repository. Registration finds the two remotes by URL and,
   after the user approves, renames them (`git remote rename`, which also
   moves each branch's tracking). Existing checkouts that use `fork` are fixed
   this way. In the contractor case `origin` is the team's repository and
   there is no `upstream` remote.
2. **Config.** In `.endless/config.json` it writes `upstream_remote`,
   `upstream_branch` (the receiver's default branch), `default_branch:
   endless-main`, `receiver_uses_endless: off`, `endless_remote`, and
   `delivery` (`upstream` for a fork, `pr` for a contractor).
3. **Branch.** It creates `endless-main` from the upstream branch when it
   does not exist yet, and checks it out in the main checkout.
4. **Endless's remote.** The user names an existing remote or `none`. A fork
   defaults to `origin`; any other checkout has to name one. If none is
   named, Endless offers to create a private repository `<repo>-endless`
   through the GitHub REST API, using a one-time device-flow authorization
   with the `repo` scope. Endless uses that token once and never stores it.
5. **GitHub default branch.** For a fork only, after the user approves, it
   sets the fork's GitHub default branch to `endless-main` through REST.
6. **Files.** Ignores go in a committed `.endless/.gitignore` instead of the
   root `.gitignore`. `lefthook-local.yml` goes in `.git/info/exclude`.
   Registration writes no guide pointer to `CLAUDE.md` or `AGENTS.md`;
   Endless's SessionStart hook already injects it.
7. **Conventions profile.** A headless `claude -p` (through
   `internal_claude`) reads CONTRIBUTING and the PR template and drafts
   `.endless/upstream.toml`:
   - `commit_style` (guidance text)
   - `squash` (bool)
   - `signoff` (bool)
   - `branch_pattern`
   - `pr_template` (path)
   - `force_push` (bool)

   The user edits it. A failed draft writes the file with defaults and says
   so.

## 2. Syncing

The main-sync job, when enabled for such a project:

1. fetches the upstream remote
2. fast-forwards local `main` from the upstream branch and, in a fork,
   pushes `main` to `origin` without force
3. merges `main` into `endless-main`: a fast-forward when possible, else a
   merge commit
4. aborts a merge that conflicts and records it as an error, changing
   nothing

Nothing ever goes from `endless-main` to `main`. The rest of the job's
existing behaviour is unchanged.

## 3. The clean branch: `endless upstream prepare <id>`

Any session can run it, agents included, because it only writes local refs.
It takes `--messages-file` and `--pr-file`, which the task's session drafts
in the receiver's style.

- It takes the task branch's commits since their merge-base with
  `endless-main`, drops changes to Endless paths, and applies them onto the
  upstream branch with `git merge-tree --write-tree`, `commit-tree` and
  `update-ref`. There is no checkout and no extra worktree.
- A squash profile gives one commit per round. An atomic profile gives one
  commit per task commit that has changes outside Endless paths.
- Sign-off follows the profile.
- The branch name follows `branch_pattern` and is recorded on the task as
  `clean_branch`.
- `clean_carried` records the last task-branch commit carried over.
- A later round carries only commits after `clean_carried` and appends them.
  When the profile allows force-pushing and asks for a squashed result, it
  rebuilds instead.
- A conflict refuses, names the files, and leaves the clean branch where it
  was.
- It ends by running the leak gate and printing the result.

## 4. The leak gate

**The deterministic scan.** Its patterns:
- `E-`, `ES-`, `ED-` and `EQ-` ids
- the `Endless:` prefix
- `task/` branch names
- Endless paths

It scans:
- the added lines of the clean diff
- commit messages
- the branch name
- the PR title and body
- drafted replies

A match blocks. The user can allow a specific match for this task, and that
allowance is recorded on the task. The prompt for each matched id says
whether it names something in Endless's database ("E-1: no such task").

**The agent review.** A headless `claude -p` call reviews the same text for
judgment cases. If it cannot run, `worktree push` says so and asks for a
separate confirm.

## 5. Submitting: `worktree push`

For a task that needs a clean branch, `worktree push` replaces E-2787's
refusal:
- It refuses if the task branch moved since the last prepare, or if the
  gate has an unallowed match.
- It shows the clean diff, the commits, the PR text, the gate result and
  any drafted replies, and takes one approval.
- It pushes the clean branch to `origin`, or to the team's repository in the
  contractor case. It never force-pushes, unless the profile allows it, and
  then only with `--force-with-lease`.
- On the first push it opens the PR against the upstream repository
  (`head: <fork-owner>:<branch>`).
- It posts the drafted replies.
- It moves the task to `awaiting`.

The PR body carries no `Endless task:` line.

## 6. Review rounds

- **Fetching comments.** `endless pr sync` also fetches new review comments
  into a new `pr_comments` table, through the event pipeline. Each row holds
  the forge comment id, author, path, line, body and reply state.
- **Drafting replies.** `endless pr reply <id> <comment> --text|--text-file`
  drafts a reply that any session can write.
- **A round.** The session fixes the code on the task branch, verifies,
  prepares, and drafts replies. The user's `worktree push` is the round's
  single approval.
- **Replies only.** A round with replies and no new commits is posted by
  `worktree push` from `awaiting`, and it changes no status.

## 7. GitHub over REST

`internal/forge` moves from `gh` to GitHub's versioned REST API (ED-1692)
for every call:
- creating and viewing a PR
- finding an existing PR
- the viewer's login
- push permission
- review comments and replies
- repository creation
- the default-branch change

The credential is an OAuth App token from the broker, obtained by device
flow with the `public_repo` scope. Endless never hands it to a child
process. A missing credential refuses and names the setup command.

## Order of work

1. Move forge to REST through the broker.
2. Registration and profile.
3. Main-sync's merge.
4. prepare and the gate.
5. Push.
6. Review rounds.
7. Guide.
