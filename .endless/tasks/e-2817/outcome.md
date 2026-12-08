# E-2817 findings: worktrees the reaper keeps

Swept on 2026-12-07 against the main database. There are 143 `e-NNN` directories under `.endless/worktrees/`. I evaluated each against the reaper's six conditions (`maybeReapWorktree` in `internal/monitor/reap_worktrees.go`, TTL 14d, so the cutoff was 2026-11-23). The inputs were:
- task_landings and session_tasks timestamps;
- the exact content verdict from `endless-go session-query worktree-unsettled`, the probe the reaper's cache uses;
- raw `git status --porcelain`, which is what the reaper reads;
- `endless-go worktree in-use`, the reaper's own C3/C6 predicate.

Nothing was removed.

## Headline

- **The reaper would remove none of the 143 today.**
- **Every keep follows the reaper's own rules. I found no case where the reaper misread a condition.** The problem is the state of the worktrees, not the reaper's logic.
- **75 worktrees look like they should be gone.** Their task is finished (assumed, confirmed, completed, declined or obsolete) or has no task row, and they are past the TTL. The other 68 are either active (45) or finished inside the TTL (24, minus overlap). They are kept correctly.

What keeps the 75. These are the primary keepers, and several worktrees have more than one:

| Keeper | Count | Cause |
|---|---|---|
| C5 dirty working tree | 29 alone, 39 in total | Mostly a single edit to `internal/monitor/db.go`, never committed (see A) |
| C3 live session | 27 | Claude processes really are still running in `tasks` tmux panes (see B) |
| C4 unlanded commits | 10 | Auto-commits and lesson commits made in the worktree and never landed (see C) |
| C6 process cwd | 8 (9 worktrees in all) | Bare zsh shells in a tmux session named `pending` on the endless-console server (see D) |
| C1 no history | 1 | Worktree of a deleted task (see E) |

## A. C5: the E-1972 compat patch pins 27 worktrees

27 worktrees carry the same uncommitted change to `internal/monitor/db.go`. It is a block commented "E-1972 compat sweep (2026-08-26)". It makes `ProjectIDForPath` match both the absolute and the home-relative spelling of `projects.path`, so that builds from before E-2011 kept working. The patch was applied in place on 2026-08-26 and never committed or reverted, so each of those worktrees is permanently dirty. For 19 of them it is the only keeper. (E-1031 also has `db.go` modified, but that change is E-1031's own uncommitted work, not this patch.)

Other C5 sources:
- an untracked `.endless/plans/E-NNN.md`, which is Endless's own plan file, in 7 worktrees;
- ledger `.jsonl` files in E-1031 and E-1055;
- `.endless/LESSONS.md` in E-1920.

`task unsettled` labels ledger files "auto-managed". The reaper makes no such distinction, so it treats any porcelain line as dirty.

The one-off fix is a cleanup for you to decide on: discard the compat patch in the worktrees where it is the only change. I did not touch them.

## B. C3: the "live" sessions are live

All 70 non-ended sessions that hold a worktree map to an existing pane in the `tasks` tmux session. In every case the pane is running Claude Code (the version shows as the pane command). 23 of those panes still run 2.1.302, from around 2026-10-17. 27 of the 75 flagged worktrees are held this way.

The reaper is right to keep them. The gap is that a session is never closed once its task finishes. 6 of the sessions have their cwd outside their worktree, and they still hold it by design (the comment on `ReasonActiveSession`).

Closing those windows would free the worktrees. That gives the reaper something to do but does not change it.

## C. C4: unlanded commits on finished tasks

Ten finished tasks have commits whose content main does not have:
- **Endless auto-commits:**
  - `Endless: record ledger entry` (E-1483, E-1564)
  - `migrate ledger files (E-1197) - per-worktree catch-up` (E-1031, E-1055)
  - `Endless: add outcome for E-1378` (E-1378, on a detached HEAD)
- **Lesson and decision commits made in the worktree:**
  - E-1185 (2)
  - E-1944 (2, one is "Update config.json")
  - E-2011 (2 `record LESSONS entry`)
  - E-1327 (decision write-up)
  - E-2019 (a doc wording fix)

For E-1185, E-1564, E-1944, E-2011 and E-1378, this is the only keeper.

Some of these are probably real content that never reached main, such as the lesson commits from before lessons moved to `endless lesson write`. Someone has to look at each before it is discarded.

## D. C6: a `pending` tmux session holds 9 worktrees

The endless-console tmux server (socket `endless-console`) has a session named `pending`. Its 9 windows are named and cwd'd to E-1859, E-1958, E-1919, E-1952, E-1817, E-1661, E-2101, E-1834 and E-1904. Each holds a bare `zsh` started 2026-10-16 20:12:54, seconds after that server started, so this looks like a restore.

Endless's code does not create a session called `pending`; I found no reference to one. lsof correctly reports each shell as a process in the worktree. For E-1661, E-1817 and E-2101 it is the only keeper.

4 other worktrees (E-1279, E-1378, E-1708, E-1796) showed a cwd process during the sweep but none on a re-check, so they were transient.

## E. Orphans: worktrees of deleted tasks

E-1279, E-1293 and E-1361 have no task row; the ledger shows `task.deleted`.
- **E-1293** ("Test spawn flow (delete me)") has no landing and no session_tasks rows, so **C1 keeps it forever**. With no recorded activity, no TTL can ever elapse. This is the one case where the reaper's rule can never be satisfied, as opposed to being blocked by the state on disk.
- **E-1279 and E-1361** have session history, but an untracked or modified plan file keeps them (C5).

## Side observation

`task unsettled --all` skips E-967, E-1031 and E-1055. Those three have no Endless companion file, so `_classify` in `worktree_cmd.py` labels them "foreign". The reaper walks directories, not companions, and still evaluates them. As a result, three unsettled worktrees are missing from the survey that is meant to explain ◆.

## Per-worktree table

⚑ marks the 75 described above: a finished or deleted task, past the TTL, kept.

| Worktree | Status | Last activity | Kept by |
|---|---|---|---|
| e-967 | underway | 2026-09-30 | C4 unlanded commits(1) |
| e-999 **⚑** | assumed | 2026-09-29 | C5 dirty: untracked plan file |
| e-1031 **⚑** | obsolete | 2026-09-30 | C4 unlanded commits(1); C5 dirty: .claude/settings.json, .endless/focus/, cmd/endless-event/main.go, db.go (E-1972 compat patch), internal/events/event.go, internal/events/executor.go, internal/events/payload.go, internal/events/projector.go, internal/events/query.go, internal/schema/schema.sql, ledger file, src/endless/cli.py, src/endless/focus.py, src/endless/focus_cmd.py, src/endless/query_bridge.py, src/endless/session_cmd.py, untracked plan file |
| e-1055 **⚑** | obsolete | 2026-09-30 | C4 unlanded commits(1); C5 dirty: .claude/settings.json, .endless/plans/E-987.md, ledger file |
| e-1063 | ready | 2026-11-29 | C2 inside TTL; C3 live session (ES-1216 working pane %1) |
| e-1174 | underway | 2026-09-30 | C4 unlanded commits(1); C5 dirty: .endless/worktree.json |
| e-1185 **⚑** | assumed | 2026-09-30 | C4 unlanded commits(2) |
| e-1279 **⚑** | no task row | 2026-05-25 | C5 dirty: untracked plan file |
| e-1293 **⚑** | no task row | — | C1 no recorded activity |
| e-1327 **⚑** | completed | 2026-09-30 | C4 unlanded commits(1); C5 dirty: untracked plan file |
| e-1361 **⚑** | no task row | 2026-05-21 | C5 dirty: .endless/plans/E-1361.md |
| e-1378 **⚑** | assumed | 2026-09-30 | C4 unlanded commits(1) |
| e-1432 **⚑** | obsolete | 2026-09-30 | C5 dirty: untracked plan file |
| e-1451 **⚑** | declined | 2026-10-01 | C5 dirty: untracked plan file |
| e-1483 **⚑** | obsolete | 2026-09-30 | C4 unlanded commits(1); C5 dirty: untracked plan file |
| e-1564 **⚑** | completed | 2026-09-30 | C4 unlanded commits(1) |
| e-1585 **⚑** | confirmed | 2026-09-30 | C5 dirty: .endless/templates/ |
| e-1591 **⚑** | confirmed | 2026-09-30 | C5 dirty: untracked plan file |
| e-1596 | unplanned | 2026-10-24 | C4 unlanded commits(1) |
| e-1619 **⚑** | obsolete | 2026-09-30 | C5 dirty: tests/tasks/e-1619-verify.sh |
| e-1653 | unverified | 2026-09-30 | C4 unlanded commits(1) |
| e-1659 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1661 **⚑** | assumed | 2026-09-30 | C6 bare zsh in console server's `pending` session |
| e-1668 **⚑** | assumed | 2026-09-30 | C3 live session (ES-1209 working pane %2) |
| e-1708 | underway | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1710 **⚑** | completed | 2026-09-30 | C5 dirty: tests/tasks/e-1710-verify.sh |
| e-1750 **⚑** | confirmed | 2026-09-30 | C5 dirty: tests/tasks/e-1417-verify.sh |
| e-1796 | underway | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1808 **⚑** | completed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1811 **⚑** | completed | 2026-09-29 | C5 dirty: db.go (E-1972 compat patch) |
| e-1812 **⚑** | completed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1814 **⚑** | assumed | 2026-10-04 | C3 live session (ES-1259 working pane %3) |
| e-1815 **⚑** | completed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1817 **⚑** | completed | 2026-09-30 | C6 bare zsh in console server's `pending` session |
| e-1829 | submitted | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch), docs/guide/tasks.md |
| e-1834 | submitted | 2026-09-30 | C6 bare zsh in console server's `pending` session |
| e-1838 | underway | 2026-10-17 | C3 live session (ES-1228 working pane %4) |
| e-1859 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch); C6 bare zsh in console server's `pending` session |
| e-1861 | underway | 2026-10-17 | C3 live session (ES-1221 working pane %5) |
| e-1883 **⚑** | completed | 2026-10-06 | C3 live session (ES-1276 working pane %6) |
| e-1898 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1904 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch); C6 bare zsh in console server's `pending` session |
| e-1914 **⚑** | confirmed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1917 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1918 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1919 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch); C6 bare zsh in console server's `pending` session |
| e-1920 **⚑** | assumed | 2026-09-30 | C5 dirty: .endless/LESSONS.md |
| e-1941 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1942 **⚑** | confirmed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1943 **⚑** | completed | 2026-11-16 | C5 dirty: db.go (E-1972 compat patch) |
| e-1944 **⚑** | completed | 2026-09-30 | C4 unlanded commits(2) |
| e-1952 **⚑** | completed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch); C6 bare zsh in console server's `pending` session |
| e-1953 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1956 **⚑** | confirmed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1958 **⚑** | completed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch); C6 bare zsh in console server's `pending` session |
| e-1959 **⚑** | completed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1962 **⚑** | confirmed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1966 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1969 **⚑** | assumed | 2026-09-30 | C3 live session (ES-1140 working pane %7) |
| e-1973 **⚑** | assumed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1989 **⚑** | completed | 2026-09-30 | C5 dirty: db.go (E-1972 compat patch) |
| e-1991 | unplanned | 2026-10-11 | C3 live session (ES-1236 working pane %8) |
| e-2011 **⚑** | assumed | 2026-09-30 | C4 unlanded commits(2) |
| e-2019 **⚑** | assumed | 2026-09-30 | C4 unlanded commits(1); C3 live session (ES-1208 working pane %9) |
| e-2059 | underway | 2026-10-17 | C3 live session (ES-1273 working pane %10) |
| e-2063 | underway | 2026-11-09 | C4 unlanded commits(9); C3 live session (ES-1153 idle pane %11) |
| e-2101 **⚑** | declined | 2026-09-30 | C6 bare zsh in console server's `pending` session |
| e-2111 **⚑** | completed | 2026-09-30 | C3 live session (ES-1196 working pane %12) |
| e-2128 | assumed | 2026-12-04 | C2 inside TTL; C3 live session (ES-1199 idle pane %13) |
| e-2154 **⚑** | completed | 2026-10-05 | C3 live session (ES-1287 working pane %15) |
| e-2156 **⚑** | assumed | 2026-10-05 | C3 live session (ES-1283 working pane %16) |
| e-2162 | underway | 2026-12-02 | C2 inside TTL; C3 live session (ES-1274 working pane %17) |
| e-2164 **⚑** | assumed | 2026-10-27 | C3 live session (ES-1269 working pane %18) |
| e-2166 **⚑** | assumed | 2026-09-30 | C3 live session (ES-1237 working pane %19) |
| e-2186 | assumed | 2026-12-04 | C2 inside TTL |
| e-2191 | completed | 2026-12-04 | C2 inside TTL; C3 live session (ES-1256 working pane %21) |
| e-2216 | assumed | 2026-12-05 | C2 inside TTL |
| e-2222 | unverified | 2026-12-07 | C2 inside TTL; C4 unlanded commits(2); C3 live session (ES-1550 working pane %979) |
| e-2225 **⚑** | assumed | 2026-11-09 | C3 live session (ES-1289 working pane %25) |
| e-2230 **⚑** | completed | 2026-10-14 | C3 live session (ES-1334 idle pane %27) |
| e-2241 | submitted | 2026-10-17 | C3 live session (ES-1346 primed pane %137) |
| e-2257 **⚑** | completed | 2026-11-07 | C3 live session (ES-1297 working pane %287) |
| e-2276 **⚑** | completed | 2026-10-09 | C3 live session (ES-1309 working pane %32) |
| e-2279 **⚑** | completed | 2026-10-09 | C3 live session (ES-1313 idle pane %34) |
| e-2283 **⚑** | completed | 2026-10-12 | C3 live session (ES-1314 idle pane %36) |
| e-2293 **⚑** | assumed | 2026-10-11 | C3 live session (ES-1320 idle pane %40) |
| e-2294 **⚑** | assumed | 2026-10-12 | C3 live session (ES-1322 working pane %41) |
| e-2300 **⚑** | assumed | 2026-10-24 | C3 live session (ES-1352 idle pane %271) |
| e-2304 | submitted | 2026-10-17 | C3 live session (ES-1345 primed pane %43) |
| e-2308 | underway | 2026-11-08 | C4 unlanded commits(1); C3 live session (ES-1423 working pane %559) |
| e-2319 | unplanned | 2026-12-03 | C2 inside TTL; C3 live session (ES-1522 idle pane %885) |
| e-2323 | assumed | 2026-12-03 | C2 inside TTL |
| e-2325 | underway | 2026-12-03 | C2 inside TTL; C4 unlanded commits(5); C3 live session (ES-1521 working pane %880) |
| e-2328 | underway | 2026-12-07 | C2 inside TTL; C4 unlanded commits(1); C3 live session (ES-1523 idle pane %888) |
| e-2333 | unverified | 2026-11-09 | C4 unlanded commits(7); C3 live session (ES-1338 idle pane %44) |
| e-2335 | unreviewed | 2026-10-15 | C3 live session (ES-1336 working pane %45) |
| e-2336 | underway | 2026-10-15 | C3 live session (ES-1337 working pane %46) |
| e-2350 | unverified | 2026-12-06 | C2 inside TTL; C4 unlanded commits(3); C3 live session (ES-1547 working pane %970) |
| e-2369 **⚑** | assumed | 2026-11-11 | C3 live session (ES-1349 idle pane %142) |
| e-2373 **⚑** | assumed | 2026-10-19 | C3 live session (ES-1354 idle pane %263) |
| e-2385 **⚑** | assumed | 2026-10-18 | C3 live session (ES-1353 idle pane %168) |
| e-2402 | underway | 2026-10-19 | C4 unlanded commits(3); C3 live session (ES-1357 idle pane %261) |
| e-2414 | unverified | 2026-11-18 | C4 unlanded commits(6); C3 live session (ES-1362 idle pane %699) |
| e-2419 **⚑** | assumed | 2026-10-29 | C3 live session (ES-1383 idle pane %384) |
| e-2436 | underway | 2026-12-04 | C2 inside TTL; C3 live session (ES-1524 idle pane %891) |
| e-2445 | assumed | 2026-11-29 | C2 inside TTL; C3 live session (ES-1379 idle pane %363) |
| e-2463 | unverified | 2026-10-28 | C4 unlanded commits(1); C3 live session (ES-1382 idle pane %378) |
| e-2479 | underway | 2026-12-01 | C2 inside TTL; C4 unlanded commits(1); C3 live session (ES-1427 working pane %572) |
| e-2490 | landed | 2026-10-30 | C3 live session (ES-1391 working pane %417) |
| e-2498 **⚑** | assumed | 2026-11-01 | C3 live session (ES-1394 idle pane %426) |
| e-2519 **⚑** | assumed | 2026-11-17 | C3 live session (ES-1421 idle pane %551) |
| e-2523 | assumed | 2026-11-28 | C2 inside TTL |
| e-2531 | underway | 2026-11-01 | C3 live session (ES-1405 idle pane %485) |
| e-2572 | unreviewed | 2026-11-18 | C4 unlanded commits(2); C3 live session (ES-1465 idle pane %693) |
| e-2577 **⚑** | completed | 2026-11-09 | C3 live session (ES-1429 idle pane %578) |
| e-2586 | assumed | 2026-11-28 | C2 inside TTL |
| e-2588 | unverified | 2026-11-10 | C4 unlanded commits(1); C3 live session (ES-1431 idle pane %591) |
| e-2591 | underway | 2026-12-06 | C2 inside TTL |
| e-2632 | unreviewed | 2026-11-16 | C3 live session (ES-1457 idle pane %671) |
| e-2644 **⚑** | assumed | 2026-11-18 | C3 live session (ES-1466 idle pane %683) |
| e-2664 | assumed | 2026-11-29 | C2 inside TTL |
| e-2680 | completed | 2026-12-04 | C2 inside TTL; C3 live session (ES-1485 working pane %761) |
| e-2684 | assumed | 2026-12-06 | C2 inside TTL |
| e-2685 | unverified | 2026-12-07 | C2 inside TTL; C4 unlanded commits(2); C3 live session (ES-1546 idle pane %967) |
| e-2687 | assumed | 2026-12-01 | C2 inside TTL |
| e-2698 | completed | 2026-12-03 | C2 inside TTL; C3 live session (ES-1512 idle pane %853) |
| e-2703 | assumed | 2026-11-29 | C2 inside TTL |
| e-2710 | assumed | 2026-12-01 | C2 inside TTL |
| e-2711 | assumed | 2026-12-01 | C2 inside TTL |
| e-2713 | assumed | 2026-12-01 | C2 inside TTL |
| e-2714 | assumed | 2026-12-01 | C2 inside TTL |
| e-2717 | unplanned | 2026-12-01 | C2 inside TTL; C3 live session (ES-1508 idle pane %841) |
| e-2720 | completed | 2026-12-02 | C2 inside TTL |
| e-2721 | completed | 2026-12-02 | C2 inside TTL |
| e-2723 | underway | 2026-12-07 | C2 inside TTL; C4 unlanded commits(1); C5 dirty: cmd/endless-go/cgo_test.go, cmd/endless-go/main.go, docs/guide/_help/secrets.md, docs/guide/index.md, docs/guide/reference.md, docs/guide/reference/, go.mod, go.sum, internal/secretscmd/, internal/secretstore/, src/endless/cli.py, src/endless/secrets_cmd.py, tests/test_secrets_cmd.py; C3 live session (ES-1516 idle pane %865) |
| e-2737 | unverified | 2026-12-03 | C2 inside TTL; C4 unlanded commits(2); C3 live session (ES-1520 idle pane %877) |
| e-2756 | assumed | 2026-12-06 | C2 inside TTL |
| e-2768 | completed | 2026-12-05 | C2 inside TTL; C3 live session (ES-1542 idle pane %954) |
| e-2787 | assumed | 2026-12-07 | C2 inside TTL; C3 live session (?) |
| e-2789 | unplanned | 2026-12-07 | C2 inside TTL; C3 live session (ES-1556 idle pane %999) |
| e-2797 | submitted | 2026-12-07 | C2 inside TTL; C3 live session (ES-1552 working pane %986) |
| e-2798 | underway | 2026-12-07 | C2 inside TTL; C4 unlanded commits(1); C3 live session (ES-1548 working pane %973) |
| e-2799 | completed | 2026-12-06 | C2 inside TTL; C3 live session (ES-1549 idle pane %976) |
| e-2817 | underway | 2026-12-07 | C2 inside TTL; C3 live session (ES-1555 working pane %996) |

## Follow-up done in this session

The worktrees that the findings show are pinned were unpinned by clearing what pinned them. No worktree was removed by hand; the reaper reclaims them.

- **C5, the E-1972 compat patch in internal/monitor/db.go:** discarded in all 27 worktrees, by scripts Mike ran. e-1031's db.go was separate work and was cleaned separately.
- **C5, stale leftovers:** cleared in 14 worktrees by a second guarded script Mike ran.
- **C6, the "pending" tmux session in endless-console:** Mike deleted it along with the other stale sessions there. Its cause is filed as E-2820, "Make Endless's tmux servers ignore the user's tmux.conf". endless-console sources the user's tmux.conf, so tmux-continuum restored the default server's old snapshot into it. E-2820 supersedes E-2298.
- **Stranded lessons:** 7 entries were stranded in e-1185, e-1944, e-2011 and e-1920. All were re-recorded to main with `endless lesson write`, and those worktrees were reset. The reaper has since removed e-1185 and e-2011.
- **e-1055:** its ledger lines were stale copies. cc287d5e9 had moved them, E-1173 included, to their owning projects' ledgers. The worktree was reset.
- **e-1293, a deleted task with no history (C1):** dropped by Mike.
- **e-2019's DBVersion doc fix ("recorded at", not "stamped at"):** cherry-picked to main as d2c5c8ab7, after which e-2019 can be reset.
- **C3, live Claude sessions:** left alone. Windows open on finished tasks are normal use of Endless.
