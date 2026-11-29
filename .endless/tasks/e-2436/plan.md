Everything below — each question, option, pro, con, recommendation and working assumption — is a starting point for discussion and open to reconsideration. The session that picks this up should add questions, drop ones that don't matter, invent options, and argue with the recommendations. Nothing here is settled until Mike says so, in this task or in a decision record.

## New evidence (2026-11-29)

- **Fourteen release workflows.** Fourteen go-pkgs repos each have a `release.yml` and a `test.yml`, and the files differ from repo to repo. Changing how releases gate on tests touches all fourteen. Filing one task per repo would run against ED-1550, and no single repo is the natural owner. While planning E-2689, Mike floated a shared reusable-workflow repo (probably `mikeschinkel/github-actions`). That repo would be one more Endless project, and the work that uses it would span every caller.
- **gomion already generates workflows.** gomion renders each repo's workflows from templates (E-2695 edits `test.yml.tmpl` and the Release template; go-dt E-2471 adopts the generated files, which must not be hand-edited). Some cross-repo changes therefore already have a single source. The edit happens in one project, and the spread is a regeneration in each repo.
- **Moving a task to its rightful project.** E-2459 (move a task to another project) exists because go-dt E-2441 turned out to belong in endless and had to be superseded (see Notes).

## Questions

**Q1. Where does a topic that spans projects live?**
- **A. A project group** (e.g. `go-pkgs`): a new kind of entity with its own tasks and members.
  - Pros: the topic has an explicit home, and membership is first-class.
  - Cons: a new entity and storage for it. Under E-2215 it needs its own ledger, or a place in the machine database.
- **B. An umbrella project**: an ordinary Endless project with its own repo (it could be the shared-workflow repo itself, or a `go-pkgs` meta repo).
  - Pros: no new entity, and the existing ledger, worktrees and tasks all work.
  - Cons: it needs a repo even when nothing of its own lives there. Membership is implicit.
- **C. The endless project.**
  - Pros: nothing new.
  - Cons: go-pkgs topics would mix with Endless's own work. For other users, their cross-project topics would have to live in a project that isn't theirs (PRODUCT).
- **D. One parent task in one member project, with cross-project children.**
  - Pros: it reuses the existing cross-project links (E-2247, E-2249).
  - Cons: which member owns the parent is arbitrary, which is the problem this task exists to solve.

First lean: B.

**Q2. How does one task carry work in several repos?**
- **A. One task, one worktree per affected repo**, created at claim time.
  - Pros: one task and one plan, with items per repo.
  - Cons: claim, land and the worktree checks all assume one repo per task.
- **B. One parent plus a generated child per repo**, created and closed in bulk.
  - Pros: each child lands with the existing machinery.
  - Cons: N tasks in the backlog, though generated rather than hand-filed.
- **C. One task in the source project** (the generator or shared-workflow repo), and the rollout to each repo is a command, not a task.
  - Pros: no per-repo tasks for mechanical spread.
  - Cons: it works only where a generator or shared source exists.

First lean: C where a single source exists, A otherwise.

**Q3. How is a group's membership defined?**
- **A. An explicit list.**
  - Pros: exact.
  - Cons: it has to be kept current by hand.
- **B. A parent directory** (e.g. every project in the directory that holds the go-pkgs repos).
  - Pros: zero upkeep.
  - Cons: it depends on one machine's layout (PRODUCT: another user's directories differ).
- **C. Derived from dependencies** (go.mod requires).
  - Pros: it follows the real coupling.
  - Cons: it's language-specific, and misses repos that are related without a dependency.

First lean: A.

**Q4. Does landing across repos need ordering or atomicity?**
- **A. Each repo lands on its own**, with order expressed by `blocked_by`.
  - Pros: uses existing machinery.
  - Cons: a half-landed change is visible between lands.
- **B. One coordinated land** in dependency order, refusing if any repo would fail.
  - Pros: all or nothing.
  - Cons: it needs a cross-repo land that doesn't exist yet.

First lean: A.

**Q5. Is moving a task between projects (E-2459) part of this decision?**
- **A. No.** E-2459 stays separate.
  - Pros: each task stays focused.
  - Cons: the home chosen here may need moves to populate it.
- **B. Yes**, decided together.
  - Pros: the home and the way to reach it are designed at once.
  - Cons: a larger brainstorm.

First lean: A.

## Working assumptions, open to reconsideration

Mike can reopen any of these:
- Every task still belongs to exactly one project. The question is which project, not whether a task can belong to several.
- E-2215's split into a machine database plus per-project databases goes ahead, so a group's storage has to fit that split.
- The answer has to work for a user whose projects are not go-pkgs and not on this machine (PRODUCT).
