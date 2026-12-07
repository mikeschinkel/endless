# Analysis

## Answered in planning (Mike, 2026-12-07)

- **Q1: one task.** Registration, the clean branch, the leak gate and
  review rounds stay together. Rejected:
  - two tasks, which would have unblocked E-2775 sooner
  - four tasks, where registration alone delivers nothing usable
- **Q2: Endless's remote is an existing remote, or Endless offers to create
  a private one.** A fork defaults to `origin`. A contractor's `origin` is
  the team's repository, so `endless-main` must never go there. Creation
  needs the `repo` scope, which gives full access to all private
  repositories. So it uses a one-time device-flow authorization whose token
  is used once and never stored. Mike accepted this handling.
- **Q2a: the credential is an OAuth App token through device flow, held by
  the broker.** Rejected:
  - GitHub App tokens, installation or user: they reach only repositories in
    accounts where the App is installed, and an upstream maintainer won't
    install Endless's App
  - fine-grained PATs: they reportedly can't open PRs outside their owner's
    repositories
  - classic PATs: Mike asked whether the API could create them. It can't:
    GitHub removed the OAuth Authorizations API from GitHub.com in November
    2020, so PATs are made by hand only. They are as broad and long-lived as
    an OAuth token, plus a manual step.
- **Q2b: all of `internal/forge` moves to REST in this task.** One transport
  and one credential path. Rejected: converting only the new calls, which
  would leave one submission using `gh` and the broker together, with the
  risk of two different accounts. E-2792 keeps polling and the multi-forge
  adapter. Follows ED-1692.
- **Q3: broad patterns plus an override.** The prompt says whether each
  matched id exists in Endless's database. Rejected: matching only ids the
  database knows (alone or with the override). An id from another machine,
  a sandbox, copied text or a typo would pass unseen, and a missed leak is
  public and permanent. A false block costs one visible override.
- **Q4: the scan reads added lines only.** Rejected: excluding lines
  upstream already has, which lets a leak that repeats an upstream line
  through.
- **Q5: no guide pointer in instruction files.** The SessionStart hook
  injects it. Rejected: `.claude/CLAUDE.md`, which conflicts on sync once
  upstream adds one.
- **Remote names: `origin` for the user's fork, `upstream` for the
  receiver's repository.** This is `gh repo fork`'s convention. A remote
  named `main` would make `main` ambiguous with the branch. Existing
  checkouts that use `fork` get renamed by registration after approval.

## Decided without asking (Mike could object)

- **Registration is `project init --upstream`.** It is idempotent, so it
  also converts an already-registered checkout.
- **The GitHub default branch changes only for a fork,** after approval.
  Never for a team's repository.
- **Ignores go in `.endless/.gitignore`,** a path Endless owns.
  `lefthook-local.yml` goes in `.git/info/exclude`. That keeps the
  excluded-path list exact, which is what makes the filtering sound.
- **The main-sync job does the one-way merge.** An aborted conflict is
  recorded as an error. Nothing is merged unattended into a dirty or
  conflicted state.
- **The profile is its own TOML file,** `.endless/upstream.toml`, like
  `verify.toml`. A headless `claude -p` drafts it from the files' text, with
  tools off.
- **The clean branch is built locally by a command any session can run,**
  `upstream prepare`. Building it is local and reversible, so the drafts
  come from the session that did the work. `worktree push` stays the user's
  one approval (ED-1703, proposed).
- **The clean branch is built with plumbing** (`merge-tree`,
  `commit-tree`, `update-ref`), as E-2684's off-default commits are. No
  checkout and no extra worktree. A conflict refuses and builds nothing.
- **The task records `clean_branch` and `clean_carried`,** so rounds append
  only new work.
- **If the agent review can't run,** the user gets a separate confirm
  instead of the push being blocked.
- **Review comments get their own table,** one row per comment. Replies
  need the forge comment id and a record of what has been answered, and
  notes prose holds neither.
- **The contractor case uses the same machinery,** keyed on
  `NeedsCleanBranch`, with `origin` as the receiver.

## Why this construction is sound

The task branch is based on `endless-main`. `endless-main` differs from
`main` only in Endless paths, plus any fork-only work that landed there.
Taking only the task's own commits since their merge-base with
`endless-main`, and dropping Endless paths, yields exactly the task's
changes. Nothing Endless-shaped is ever in the clean branch's ancestry. Only
fork-only work that touches the same lines as the task can conflict, and
that conflict is reported, not resolved silently.

## Dependencies

- **E-2723** wires the broker into Endless. The REST calls need it.
- **An OAuth App device-flow token source** (the GitHub provider, in
  go-ghutil per ED-1697) and Endless's registered OAuth App client id.
- **E-2775** (the Homepage chart PR) is the first real use.
