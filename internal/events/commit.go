// Package events: write-time auto-commit of endless-managed files (E-1206).
//
// Two entry points:
//   - CommitLedgerSegment commits the just-appended db-ledger segment after
//     every Writer.Append (E-1206). The main checkout stays on its default
//     branch (ED-1707), and the writer and this commit refuse while it is not
//     (E-2797, ledger_branch.go), so it only ever commits there.
//   - CommitChanges (commit_change.go) commits every other Endless-managed file
//     on the default branch, whatever the main checkout holds (E-2684).
//
// Both flow through commitPaths when the main checkout is on the branch they
// commit to. commitPaths decides amend-vs-new-commit based on
// HEAD's subject (must match the subject we're about to commit, or for the
// ledger, HEAD must itself be a ledger commit — E-2498), shared-ref
// status (never amend a commit reachable from any ref besides the current
// branch — a landed worktree branch, a remote-tracking ref, or a tag),
// ledger-content sharing (never amend a ledger tip whose content a task branch
// still holds, even once a history rewrite has erased the SHA that proved it —
// E-1955), and index hygiene (never bundle unrelated user-staged work into our
// amend).

package events

import (
	"fmt"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"strings"
	"time"

	"github.com/mikeschinkel/endless/internal/refusal"
)

// AutoCommitSubjectPrefix begins the subject of every commit Endless makes on
// its own behalf: the ledger, document mirrors, verify reports, verbs. Callers
// choose the rest of a document mirror's subject, so this prefix is the only
// thing this package can promise about all of them.
const AutoCommitSubjectPrefix = "Endless: "

// MayAmend reports whether a commit with this subject is one commitPaths could
// still amend while it is the tip of an unpublished branch (E-2273). canAmend
// amends only a HEAD whose subject equals the one being committed or, for the
// ledger, a HEAD that IsLedgerCommit — and every such subject carries
// AutoCommitSubjectPrefix — so a tip with any other subject is never rewritten
// here, and one with it may be.
//
// Conservative by construction: a verify report's subject is unique and so is
// never amended in practice, and a person may write a subject with this
// prefix. Either costs a caller holding the tip back only a delay.
func MayAmend(subject string) bool {
	return strings.HasPrefix(subject, AutoCommitSubjectPrefix)
}

// gitRedirectVars lists env vars that override git's repo resolution
// (E-1309). Stripped from the subprocess env so `git -C <projectRoot>`
// is authoritative. Without this, a stray GIT_DIR somewhere in the
// caller chain silently redirects auto-commits to a linked worktree's
// gitdir.
var gitRedirectVars = []string{
	"GIT_DIR",
	"GIT_WORK_TREE",
	"GIT_INDEX_FILE",
	"GIT_OBJECT_DIRECTORY",
	"GIT_COMMON_DIR",
	"GIT_NAMESPACE",
	"GIT_ALTERNATE_OBJECT_DIRECTORIES",
}

// CommitLedgerSegment commits the given ledger segment path on the
// project's git repo (E-1206). Thin wrapper around commitPaths. The message
// names the events the commit holds (E-2498): see LedgerCommitMessage.
//
// While the main checkout is off its default branch it commits nothing and
// refuses (E-2797, ED-1707): the lines stay on disk, uncommitted, and the next
// ledger commit made on the default branch takes them. This is what catches a
// branch switch between an append, which the writer already guards, and this
// commit, which runs after the ledger lock is released.
func CommitLedgerSegment(projectRoot, segmentRelPath string) error {
	if err := requireLedgerOnDefaultBranch(projectRoot); err != nil {
		return err
	}
	return commitPaths(
		projectRoot,
		[]string{segmentRelPath},
		ledgerCommit,
		".endless/db-ledger/*.jsonl",
	)
}

// commitSubject is what commitPaths titles a commit, and so which HEAD it may
// amend. A fixed subject amends only a HEAD with that exact subject. A ledger
// commit has no fixed subject (E-2498): its message is built from the events
// it holds, and it amends any HEAD that IsLedgerCommit.
type commitSubject struct {
	text   string
	ledger bool
	// body is a second paragraph for the message; empty adds none.
	body string
	// noAmend forbids amending whatever HEAD holds (E-2684): a caller that
	// never folded its commits into the previous one keeps not doing so.
	noAmend bool
}

// fixedSubject is a commit titled exactly text.
func fixedSubject(text string) commitSubject { return commitSubject{text: text} }

// ledgerCommit is a ledger segment commit.
var ledgerCommit = commitSubject{ledger: true}

// DocAmendGlob is the amend scope for a commit of document mirror files: a
// single mirror's own directory, so a re-commit of the same subject folds in
// rather than piling up (canAmend also requires the subject to match, and each
// doc's subject is ID-specific, so distinct docs never amend over each other);
// several mirrors span many directories, so the whole of Endless's own tree.
//
// E-2137 made main the ONLY place a mirror is committed. It was previously
// committed on the task BRANCH whenever the task had a worktree, where it waited
// for a land: measured over 133 worktrees, 123 of the 139 genuinely-unlanded
// commits were those mirrors. The mirror is a projection of a database column,
// and the column's own commit has always been enforced onto main; the mirror
// follows it there, and since E-2684 onto the default branch whatever the main
// checkout has checked out.
func DocAmendGlob(paths []string) string {
	if len(paths) == 1 {
		return path.Dir(paths[0]) + "/*.md"
	}
	return ".endless/**"
}

// VerifyReportSubject is the commit subject for one recorded verify run
// (E-2243): `Endless: verify E-NNNN <report filename>`. The filename carries the
// run's timestamp and the SHA it tested, so every run's subject is unique —
// which is what keeps canAmend (subject must equal HEAD's) from ever folding one
// run's record into another's. Its second word has no dot, so it never
// satisfies IsLedgerSubject (E-2498) and land's orphan-drop leaves it alone.
func VerifyReportSubject(taskID, relPath string) string {
	return fmt.Sprintf("Endless: verify %s %s", taskID, path.Base(relPath))
}

// CommitVerifyReport commits one passing verify run's CTRF report
// (`.endless/tasks/e-NNNN/verify-<timestamp>-<sha>.ctrf.json`, holding content)
// on the project's default branch, as a new commit of its own (E-2243). It goes
// through CommitChanges, so it inherits main-checkout enforcement, the
// index.lock retry, git-env stripping, leaving anything else that is staged
// alone, and reaching the default branch when the main checkout is on another
// (E-2684).
//
// A history of runs is the point, so a run never amends an earlier one.
func CommitVerifyReport(projectRoot, relPath, taskID string, content []byte) error {
	return CommitChanges(projectRoot,
		[]Change{{Path: relPath, Op: ChangeReplace, Content: string(content)}},
		CommitOptions{Subject: VerifyReportSubject(taskID, relPath)})
}

// CommitDocPaths commits several document mirror files as ONE commit, under a
// subject of the caller's choosing. The sweep that relocates mirrors into the
// consolidated layout (E-2137) uses it: relocating four hundred files as four
// hundred commits would bury every other commit on main, and the relocation is
// one act.
//
// The amend-scope glob is `.endless/**` — the whole of Endless's own tree —
// because these paths span many directories and there is no single one to name.
// That is the correct scope for this caller and the wrong one for a single-doc
// write, which is why the two are separate entry points rather than one with a
// flag.
//
// It commits paths the caller has already written into the working tree, so it
// is only correct on the default branch, and refuses (ErrNotOnDefaultBranch)
// when the main checkout has another branch checked out (E-2684).
func CommitDocPaths(projectRoot string, relPaths []string, subject string) error {
	if err := RequireDefaultBranch(projectRoot); err != nil {
		return err
	}
	stageable, err := stageablePaths(projectRoot, relPaths)
	if err != nil {
		return err
	}
	if len(stageable) == 0 {
		return nil
	}
	return commitPaths(projectRoot, stageable, fixedSubject(subject), ".endless/**")
}

// stageablePaths drops paths `git add` would refuse, keeping those it can act
// on: a path present in the working tree (an add or a modification), or one the
// index already knows (a deletion to record).
//
// A path that is NEITHER is a no-op by definition — there is nothing to add and
// nothing to remove — but `git add` does not treat it that way. It fails the
// whole invocation with "pathspec ... did not match any files", which fails the
// commit, which fails the sweep, on every pass, forever.
//
// The sweep produces exactly that path. Relocating a mirror records both the old
// and the new name so the move is staged as a move; when the old name was
// UNTRACKED, moving it leaves a name git has never heard of and no longer sees.
//
// That case is invisible in Endless's own repository, where every mirror is
// committed, and ordinary anywhere else: a project that has not committed its
// `.endless/` tree yet, or does not commit it at all, has untracked mirrors by
// default. WARN-0001 incident 1534 was this, on the first real sweep of a
// project that was not Endless.
func stageablePaths(projectRoot string, relPaths []string) ([]string, error) {
	tracked, err := runGitOutput(projectRoot,
		append([]string{"ls-files", "-z", "--"}, relPaths...)...)
	if err != nil {
		return nil, fmt.Errorf("list tracked paths: %w", err)
	}
	known := make(map[string]struct{})
	for _, p := range strings.Split(tracked, "\x00") {
		if p != "" {
			known[p] = struct{}{}
		}
	}

	// A path the project has told git to ignore is the other thing `git add`
	// refuses outright ("paths are ignored by one of your .gitignore files"),
	// and refusing takes the whole invocation with it exactly as an unmatched
	// pathspec does. Endless does not override that choice with -f: a project
	// that ignores its `.endless/` tree has said what it wants, and the mirror
	// still gets written for local reading.
	//
	// Only UNTRACKED paths can be ignored in the sense that matters — git
	// honours tracking over .gitignore — so this list is consulted only after
	// the tracked check below.
	ignoredOut, err := runGitOutput(projectRoot,
		append([]string{"ls-files", "-z", "--others", "--ignored",
			"--exclude-standard", "--"}, relPaths...)...)
	if err != nil {
		return nil, fmt.Errorf("list ignored paths: %w", err)
	}
	ignored := make(map[string]struct{})
	for _, p := range strings.Split(ignoredOut, "\x00") {
		if p != "" {
			ignored[p] = struct{}{}
		}
	}

	out := make([]string, 0, len(relPaths))
	for _, rel := range relPaths {
		if _, isTracked := known[rel]; isTracked {
			out = append(out, rel)
			continue
		}
		if _, isIgnored := ignored[rel]; isIgnored {
			continue
		}
		if _, serr := os.Stat(filepath.Join(projectRoot, rel)); serr == nil {
			out = append(out, rel)
		}
	}
	return out, nil
}

// commitPaths makes one commit containing exactly the named paths.
//
// Decision:
//
//	HEAD subject == subject (ledger: HEAD is a ledger commit)
//	AND HEAD not reachable from any ref besides the current branch
//	AND (ledger commits only) no task branch holds HEAD's ledger tree
//	AND index has no staged paths outside excludeGlob
//	→ git add -- <paths>...
//	  git commit -o <paths>... --amend --no-edit (ledger: -m <events>)
//	otherwise
//	→ git add -- <paths>...
//	  git commit -o <paths>... -m subject (ledger: -m <events>)
//
// The `git add` step happens in both branches because `git commit -o
// <path>` can't resolve a pathspec for an untracked file — even on amend.
// For ledger writes (E-1206) the file already exists after the first commit,
// but `git add` is still a cheap no-op for unchanged content.
//
// excludeGlob is a single pathspec glob (e.g. ".endless/db-ledger/*.jsonl")
// that scopes the index-cleanliness check — staged changes inside that glob
// don't block amend; staged changes outside it do.
//
// Fails loudly: returns a non-nil error if the project is not a git repo,
// if projectRoot resolves to a linked worktree (E-1309), or if any git
// subprocess returns non-zero. Per Mike's "fail loudly until we know what
// failure modes look like" stance.
func commitPaths(projectRoot string, paths []string, subject commitSubject, excludeGlob string) error {
	if err := ensureGitRepo(projectRoot); err != nil {
		return err
	}
	if err := ensureMainCheckout(projectRoot, paths); err != nil {
		return err
	}
	return commitPathsChecked(projectRoot, paths, subject, excludeGlob)
}

// commitPathsChecked is commitPaths after its repository checks, for a caller
// that has made them already (CommitChanges).
func commitPathsChecked(projectRoot string, paths []string, subject commitSubject, excludeGlob string) error {
	var err error
	var waited time.Duration
	for attempt := 0; ; attempt++ {
		err = commitPathsOnce(projectRoot, paths, subject, excludeGlob)
		if err == nil || !isIndexLocked(err) {
			break
		}
		delay := commitRetryDelay(attempt)
		if waited+delay > commitRetryWindow {
			break
		}
		if attempt == 0 || waited/commitRetryNoticeEvery != (waited+delay)/commitRetryNoticeEvery {
			retryNoticeFn(waited + delay)
		}
		sleepFn(delay)
		waited += delay
	}
	return err
}

// commitRetryWindow bounds how long the index.lock retry waits in all. Thirty
// seconds (E-2578): a machine running several sessions sees the index held for
// well over the two and a half seconds the loop used to allow, and a ledger
// commit given up on is a line that reaches git only with the next one. Long
// enough that ordinary contention clears; short enough that a STUCK lock — one
// left behind by a killed git — surfaces as an error rather than a hung
// command. Measured as the sum of the backoffs, not on the wall clock, so a
// test that skips the sleeps still walks the whole schedule.
const commitRetryWindow = 30 * time.Second

// commitRetryBase is the first backoff step; each attempt doubles it up to
// commitRetryCap, so the schedule is 10ms, 20, 40, … 1.28s, then 2s steps
// until the window is spent — about twenty attempts over thirty seconds.
const commitRetryBase = 10 * time.Millisecond

// commitRetryCap is the longest single backoff.
const commitRetryCap = 2 * time.Second

// commitRetryNoticeEvery is how often the wait says it is still waiting.
const commitRetryNoticeEvery = 5 * time.Second

// sleepFn is time.Sleep, indirected so a test can exercise the retry loop
// without spending the backoff. Tests restore it; nothing else assigns it.
var sleepFn = time.Sleep

// retryNoticeFn says that the commit is waiting for another git process: on
// the first retry, then every commitRetryNoticeEvery of waiting. Indirected so
// a test can see it was said. The default is a progress notice on stderr —
// not a refusal, nothing is being refused — which `endless` relays to a
// person when the child succeeds.
var retryNoticeFn = func(waited time.Duration) {
	refusal.Infof("waiting for another git process to release the index (%s so far, up to %s)",
		waited.Round(time.Second), commitRetryWindow).Print()
}

// commitRetryDelay returns the backoff before the attempt after this one.
func commitRetryDelay(attempt int) time.Duration {
	if attempt >= 30 {
		return commitRetryCap
	}
	d := commitRetryBase * time.Duration(1<<uint(attempt))
	if d > commitRetryCap {
		d = commitRetryCap
	}
	return d
}

// isIndexLocked reports whether a git failure is `.git/index.lock` contention —
// another process holding the index while we tried to stage or commit.
//
// This path had NO retry before E-2137, and got away with it because the only
// writer was the ledger auto-commit. That task added every document mirror to
// it: a `task update` now stages a file on main while some other session's
// `task add` is staging its ledger segment there, and two writers on one index
// is the textbook case. `land` has carried LAND_MAX_RETRIES for precisely this
// since E-987, so the discipline already existed in the codebase — it simply
// was not on this path.
//
// Matched on git's message rather than an exit code because git returns 128 for
// this and for a dozen unrelated fatals; the text is what distinguishes them.
// Both spellings are matched: the lock file's own name (every git version) and
// the advisory sentence git adds when it recognizes a concurrent process.
func isIndexLocked(err error) bool {
	if err == nil {
		return false
	}
	text := err.Error()
	return strings.Contains(text, "index.lock") ||
		strings.Contains(text, "Another git process seems to be running")
}

// commitPathsOnce is one attempt at the add+commit above. Separated from
// commitPaths so the retry wraps the whole decision — canAmend runs
// `diff-index --cached`, which refreshes the index and can itself lose the
// race, so retrying only the commit would leave that failure unprotected.
func commitPathsOnce(projectRoot string, paths []string, subject commitSubject, excludeGlob string) error {
	canAmend, err := canAmend(projectRoot, subject, excludeGlob)
	if err != nil {
		return err
	}

	addArgs := append([]string{"add", "--"}, paths...)
	if err := runGit(projectRoot, addArgs...); err != nil {
		return err
	}

	if nothingStaged(projectRoot, paths) {
		return nil
	}

	var ledgerMsg string
	if subject.ledger {
		// Rebuilt on amend too, so a folded commit's subject and body name
		// every event it now holds (E-2498).
		evts, err := ledgerEvents(projectRoot, paths, canAmend)
		if err != nil {
			return err
		}
		// A correction (E-2486) or a voiding (E-2578) is never folded: not
		// into the commit before it, and no later event into it. Its subject
		// names the entry, and `git log` is where both are read.
		if canAmend && HoldsCorrection(evts) {
			canAmend = false
			if evts, err = ledgerEvents(projectRoot, paths, false); err != nil {
				return err
			}
		}
		ledgerMsg = LedgerCommitMessage(evts)
	}

	commitArgs := append([]string{"commit"}, prefixOnly(paths)...)
	if canAmend {
		commitArgs = append(commitArgs, "--amend")
	}
	switch {
	case subject.ledger:
		commitArgs = append(commitArgs, "-m", ledgerMsg)
	case canAmend:
		commitArgs = append(commitArgs, "--no-edit")
	default:
		commitArgs = append(commitArgs, "-m", subject.text)
		if body := strings.TrimSpace(subject.body); body != "" {
			commitArgs = append(commitArgs, "-m", body)
		}
	}
	err = runGit(projectRoot, commitArgs...)
	if err != nil && isNothingToCommit(err) {
		// Lost the race between the check above and this commit: somebody
		// committed the same content in the gap. See isNothingToCommit.
		return nil
	}
	return err
}

// nothingStaged reports whether the named paths have nothing staged that
// differs from HEAD — in which case the state every caller here wants (these
// paths' current content is committed) already holds, and committing would
// either fail or manufacture an empty commit.
//
// A repository with no commits yet has no HEAD to diff against; there, anything
// added is by definition new, so the answer is no.
func nothingStaged(projectRoot string, paths []string) bool {
	if _, err := runGitOutput(projectRoot, "rev-parse", "--verify", "HEAD"); err != nil {
		return false
	}
	out, err := runGitOutput(projectRoot,
		append([]string{"diff", "--cached", "--name-only", "HEAD", "--"}, paths...)...)
	if err != nil {
		// Could not ask. Fall through to the commit, which is the behaviour
		// that existed before this check — never skip a commit on a failed
		// probe.
		return false
	}
	return strings.TrimSpace(out) == ""
}

// isNothingToCommit reports whether a git failure is "there was nothing to
// commit" — a refusal, not a fault.
//
// WARN-0001 incident 1535. E-2137 made events.CommitDoc the write-time route
// for a mirror AND left the doc-mirrors sweep committing the same files on its
// own cadence, with nothing coordinating the two. Three rapid `task update
// --plan-file` calls on one task, a sweep firing inside that window: the sweep
// read the mirror while it was briefly stale, saw a real byte difference, wrote
// the file and queued it — and by the time it reached `git commit`, the
// write-time path had already committed identical bytes. Clean tree, exit 1,
// job marked failed, backoff lengthening on a system that was working correctly.
//
// Both writers are deliberate and both stay. CommitDoc covers the instant of a
// write; the sweep covers everything write-time cannot — relocating legacy
// mirrors, backfilling ones that never reached main, adopting correct-but-
// uncommitted ones, and repairing content when a write-time commit failed.
// Removing either leaves a hole the other cannot fill. What was missing is that
// "the commit I wanted has already happened" is this caller's SUCCESS condition,
// not its error.
//
// Distinct from isIndexLocked: contention is worth retrying, and this is not —
// retrying would fail identically forever.
func isNothingToCommit(err error) bool {
	if err == nil {
		return false
	}
	text := err.Error()
	return strings.Contains(text, "nothing to commit") ||
		strings.Contains(text, "no changes added to commit")
}

// prefixOnly returns a flat slice of "-o", path, "-o", path, ... so the
// resulting `git commit -o A -o B ...` stages only those paths from the
// working tree and commits exactly that set.
func prefixOnly(paths []string) []string {
	out := make([]string, 0, len(paths)*2)
	for _, p := range paths {
		out = append(out, "-o", p)
	}
	return out
}

// ensureGitRepo returns nil if projectRoot is inside a git work tree,
// otherwise returns a descriptive error.
func ensureGitRepo(projectRoot string) error {
	out, err := runGitOutput(projectRoot, "rev-parse", "--is-inside-work-tree")
	if err != nil || strings.TrimSpace(out) != "true" {
		// The likeliest first-run failure in a project that is not under git at
		// all, and putting a project under version control is a choice about the
		// project, not a flag this command can be given differently.
		return refusal.Report(
			fmt.Sprintf("project root %q is not a git work tree: %s",
				projectRoot, strings.TrimSpace(out)),
			"whether to put this project under git — Endless keeps its ledger in the repository and has nowhere to write without one",
		)
	}
	return nil
}

// ensureMainCheckout verifies projectRoot resolves to the main checkout's
// git repo, not a linked worktree (E-1309). In a main checkout,
// `--git-dir` and `--git-common-dir` are equal; in a linked worktree
// they differ. Auto-commits must always land on main — a commit that
// lands on a linked worktree's branch creates a rogue commit that
// conflicts on rebase. Refuse loudly with the resolved values and the
// paths we were about to stage, so future occurrences are self-diagnosing.
//
// Note (E-1281 sandbox): when the per-worktree sandbox is active, sandbox
// emits route their ledger to the sandbox's own db-ledger dir and skip the
// auto-commit entirely (E-1729: the sandbox dir is disposable and not a git
// repo), so CommitLedgerSegment — and therefore this guard — is never reached
// in sandbox mode. It only fires for the real-DB path.
func ensureMainCheckout(projectRoot string, paths []string) error {
	gitDir, err := runGitOutput(projectRoot, "rev-parse", "--git-dir")
	if err != nil {
		return fmt.Errorf("rev-parse --git-dir at %q: %w", projectRoot, err)
	}
	commonDir, err := runGitOutput(projectRoot, "rev-parse", "--git-common-dir")
	if err != nil {
		return fmt.Errorf("rev-parse --git-common-dir at %q: %w", projectRoot, err)
	}
	gd := strings.TrimSpace(gitDir)
	cd := strings.TrimSpace(commonDir)
	if gd != cd {
		// The project root Endless resolved is wrong — registered at a worktree
		// path, or reached through the unregistered-project cwd fallback. The
		// ledger line is already appended when this is hit from an emit, and a
		// project registration is not something a retry reaches.
		return refusal.Report(
			fmt.Sprintf(
				"refusing auto-commit: projectRoot %q resolves to a linked worktree "+
					"(git-dir=%q, common-dir=%q, paths=%v). Auto-commits must land on "+
					"main, not on a task branch.",
				projectRoot, gd, cd, paths,
			),
			"how this project is registered — Endless resolved its root to a linked worktree, and only the user can point it at the main checkout",
		)
	}
	return nil
}

// canAmend returns true iff all four preconditions hold:
//  1. HEAD's subject equals the subject we're about to commit, or for a
//     ledger commit, HEAD IsLedgerCommit (E-2498).
//  2. HEAD is not reachable from any ref besides the current branch (a landed
//     worktree branch, a remote-tracking ref, or a tag all disqualify it).
//  3. No refs/heads/task/* tip holds a .endless/db-ledger tree byte-identical
//     to HEAD's (ledger commits only — E-1955).
//  4. Index has no staged paths outside excludeGlob.
//
// Errors only on subprocess failure; a "no" answer to any precondition
// returns (false, nil).
func canAmend(projectRoot string, subject commitSubject, excludeGlob string) (bool, error) {
	if subject.noAmend {
		return false, nil
	}
	headSubj, err := runGitOutput(projectRoot, "log", "-1", "--format=%s")
	if err != nil {
		// New repo with no commits yet: HEAD doesn't exist. Cannot amend.
		return false, nil
	}
	headSubj = strings.TrimSpace(headSubj)
	if subject.ledger {
		ok, err := IsLedgerCommit(projectRoot, "HEAD", headSubj)
		if err != nil || !ok {
			return false, err
		}
	} else if headSubj != subject.text {
		return false, nil
	}

	// Resolve the current branch's full refname (e.g. "refs/heads/main"). On a
	// detached HEAD, `symbolic-ref` exits non-zero and runGitOutput errors — we
	// treat that as "no current branch" so every containing ref counts as an
	// "other" ref (conservative: never amend a tip we can't prove is unshared).
	curRef, err := runGitOutput(projectRoot, "symbolic-ref", "--quiet", "HEAD")
	if err != nil {
		curRef = ""
	}
	curRef = strings.TrimSpace(curRef)

	// HEAD must not be reachable from any ref BESIDES the current branch. A
	// worktree branch left sitting on main's ledger tip (post-`land` rebase), a
	// remote-tracking ref (already pushed), or a tag all count: amending would
	// rewrite a commit another ref points at — the classic "never amend
	// published history" rule, applied to every shared ref, not just origin/*.
	refs, err := runGitOutput(projectRoot,
		"for-each-ref", "--contains", "HEAD", "--format=%(refname)",
	)
	if err != nil {
		return false, fmt.Errorf("check ref reachability: %w", err)
	}
	for _, r := range strings.Split(strings.TrimSpace(refs), "\n") {
		r = strings.TrimSpace(r)
		if r == "" || r == curRef {
			continue
		}
		// Some other ref contains HEAD → the tip is shared; append instead.
		return false, nil
	}

	// The reachability test above is SHA-level, so any rewrite of main's
	// history blinds it (E-1955): `git pull --rebase` reassigns every local
	// SHA, after which no task branch "contains" main's ledger tip even though
	// every one of them still carries the very ledger content that tip holds —
	// amending it diverges main from their base and conflicts on the ledger
	// segment at land. A tree hash is content-addressed, so it survives the
	// rewrite that invalidates a SHA: ask the same question ("does a task
	// branch depend on the commit I'm about to amend?") in those terms.
	//
	// This is additive, not a replacement. It scans only refs/heads/task/*, so
	// it is structurally blind to a tip already pushed to origin/main or
	// carrying a tag — exactly the cases the reachability test gets right.
	if subject.ledger {
		shared, err := ledgerTreeSharedWithTaskBranch(projectRoot, curRef)
		if err != nil {
			return false, err
		}
		if shared {
			return false, nil
		}
	}

	staged, err := runGitOutput(projectRoot,
		"diff-index", "--cached", "--name-only", "HEAD",
		"--", ":!"+excludeGlob,
	)
	if err != nil {
		return false, fmt.Errorf("check staged paths: %w", err)
	}
	if strings.TrimSpace(staged) != "" {
		return false, nil
	}

	return true, nil
}

// ledgerTreeSharedWithTaskBranch reports whether any `refs/heads/task/*` tip
// other than curRef holds a `.endless/<LedgerDirName>` tree byte-identical to
// the one at HEAD (E-1955). A tree OID is content-addressed, so — unlike the
// commit SHA the reachability test compares — it is unchanged by a rebase,
// amend, or any other rewrite of the history the tree hangs off.
//
// Resolves every candidate in ONE `git cat-file --batch-check` rather than a
// `rev-parse` per branch: measured on this repo (147 task branches) at 30ms
// batched vs 1.4s for 148 spawns. This runs on EVERY ledger event, so the
// per-branch form would be a visible tax on ordinary `endless` commands.
//
// A missing tree — at HEAD or on a branch — reads as "no match", never as a
// match with another missing one and never as an error: `--batch-check` prints
// `<rev> missing` and still exits 0.
func ledgerTreeSharedWithTaskBranch(projectRoot, curRef string) (bool, error) {
	refs, err := runGitOutput(projectRoot,
		"for-each-ref", "--format=%(refname)", "refs/heads/task",
	)
	if err != nil {
		return false, fmt.Errorf("list task branches: %w", err)
	}

	ledgerSuffix := ":.endless/" + LedgerDirName
	specs := []string{"HEAD" + ledgerSuffix}
	for _, r := range strings.Split(strings.TrimSpace(refs), "\n") {
		r = strings.TrimSpace(r)
		if r == "" || r == curRef {
			// Skipping curRef mirrors the reachability test's own exclusion: if
			// the main checkout happens to sit ON a task branch, that branch
			// trivially holds HEAD's tree, and counting it would refuse every
			// amend forever.
			continue
		}
		specs = append(specs, r+ledgerSuffix)
	}
	if len(specs) == 1 {
		// No task branches: nothing to be identical to.
		return false, nil
	}

	out, err := runGitInput(projectRoot, strings.Join(specs, "\n")+"\n",
		"cat-file", "--batch-check",
	)
	if err != nil {
		return false, fmt.Errorf("batch-resolve task branch ledger trees: %w", err)
	}
	lines := strings.Split(strings.TrimRight(out, "\n"), "\n")
	if len(lines) != len(specs) {
		// git documents one output line per input revision, so a mismatch is an
		// invariant broken beneath us. Nothing here can compensate for it, and
		// the amend decision this check feeds is not one to guess at.
		return false, refusal.Report(
			fmt.Sprintf(
				"cat-file --batch-check returned %d lines for %d revisions",
				len(lines), len(specs)),
			"why git's cat-file output no longer matches the revisions it was given — the ledger amend check cannot proceed on output it does not understand",
		)
	}

	headTree := batchCheckOID(lines[0])
	if headTree == "" {
		// HEAD carries no ledger tree at all — there is nothing for a task
		// branch to be holding identically. Do not suppress the amend.
		return false, nil
	}
	for _, line := range lines[1:] {
		if batchCheckOID(line) == headTree {
			return true, nil
		}
	}
	return false, nil
}

// batchCheckOID returns the object id from one `git cat-file --batch-check`
// output line ("<oid> <type> <size>"), or "" for an unresolvable revision
// (git prints "<rev> missing" — two fields — and keeps going).
func batchCheckOID(line string) string {
	fields := strings.Fields(line)
	if len(fields) != 3 {
		return ""
	}
	return fields[0]
}

// runGit runs `git -C projectRoot <args>` with a sanitized env (E-1309)
// and returns an error with stderr included if the command fails.
func runGit(projectRoot string, args ...string) error {
	full := append([]string{"-C", projectRoot}, args...)
	cmd := exec.Command("git", full...)
	cmd.Env = sanitizedGitEnv()
	debugLogGit(projectRoot, args)
	out, err := cmd.CombinedOutput()
	if err != nil {
		return gitFailure(args, err, string(out))
	}
	return nil
}

// runGitOutput runs `git -C projectRoot <args>` with a sanitized env
// (E-1309) and returns stdout. stderr is folded into the error on
// non-zero exit.
func runGitOutput(projectRoot string, args ...string) (string, error) {
	full := append([]string{"-C", projectRoot}, args...)
	cmd := exec.Command("git", full...)
	cmd.Env = sanitizedGitEnv()
	debugLogGit(projectRoot, args)
	out, err := cmd.CombinedOutput()
	if err != nil {
		return "", gitFailure(args, err, string(out))
	}
	return string(out), nil
}

// runGitInput runs `git -C projectRoot <args>` with a sanitized env (E-1309),
// feeding stdin, and returns stdout. Separate from runGitOutput because stderr
// must stay OUT of stdout here — callers parse the output line-for-line
// against the input they fed (E-1955). stderr is folded into the error on
// non-zero exit.
func runGitInput(projectRoot, stdin string, args ...string) (string, error) {
	full := append([]string{"-C", projectRoot}, args...)
	cmd := exec.Command("git", full...)
	cmd.Env = sanitizedGitEnv()
	cmd.Stdin = strings.NewReader(stdin)
	var errBuf strings.Builder
	cmd.Stderr = &errBuf
	debugLogGit(projectRoot, args)
	out, err := cmd.Output()
	if err != nil {
		return "", gitFailure(args, err, errBuf.String())
	}
	return string(out), nil
}

// gitFailure is the one classification for every relayed git failure, and it is
// REPORT whichever way git failed.
//
// The two shapes the inventory separates — an environment problem (no commit
// identity configured, a repository hook rejecting the commit, permissions) and
// a genuine fault — land on the same answer, so there is nothing for an agent to
// branch on. Endless auto-commits the ledger on every write; a git that will not
// commit stops the ledger, no retry of the endless command changes git's mind,
// and in a foreign project the cause is usually that project's own setup. The
// underlying error is kept as the cause so errors.Is/As still reach it.
func gitFailure(args []string, err error, stderr string) error {
	return refusal.Report(
		fmt.Sprintf("git %s: %s: %s",
			strings.Join(args, " "), err, strings.TrimSpace(stderr)),
		"how to clear a git failure Endless cannot work around — a missing commit identity, a rejecting hook, or permissions on the repository",
	).Cause(err)
}

// sanitizedGitEnv returns os.Environ() with every variable in
// gitRedirectVars stripped (E-1309). Strips at the subprocess boundary
// so `git -C <projectRoot>` cannot be overridden by an inherited
// GIT_DIR or sibling var pointing at a linked worktree's gitdir.
func sanitizedGitEnv() []string {
	skip := make(map[string]struct{}, len(gitRedirectVars))
	for _, k := range gitRedirectVars {
		skip[k] = struct{}{}
	}
	env := os.Environ()
	out := make([]string, 0, len(env))
	for _, kv := range env {
		eq := strings.IndexByte(kv, '=')
		if eq <= 0 {
			out = append(out, kv)
			continue
		}
		if _, drop := skip[kv[:eq]]; drop {
			continue
		}
		out = append(out, kv)
	}
	return out
}

// debugLogGit logs the git invocation to stderr when ENDLESS_DEBUG_GIT=1
// (E-1309). Off by default. Use to capture the env+args at the moment of
// a misrouted auto-commit, so the source of misdirection becomes visible.
func debugLogGit(projectRoot string, args []string) {
	if os.Getenv("ENDLESS_DEBUG_GIT") != "1" {
		return
	}
	// A trace, not a refusal: nothing is blocked and there is nothing to decide,
	// so it carries no directive. The Python caller discards it on success and
	// embeds it in "Event write failed" when the emit fails.
	refusal.Infof(
		"[endless-debug-git] -C %s %s (parent GIT_DIR=%q GIT_WORK_TREE=%q)",
		projectRoot, strings.Join(args, " "),
		os.Getenv("GIT_DIR"), os.Getenv("GIT_WORK_TREE"),
	).Print()
}

// SanitizedGitEnv is sanitizedGitEnv for callers outside this package that
// shell out to git themselves (E-2184's land gate), so the E-1309 stripping
// has one definition rather than a copy per package.
func SanitizedGitEnv() []string {
	return sanitizedGitEnv()
}
