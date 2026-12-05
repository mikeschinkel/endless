// Package docsweep keeps a project's document mirrors on main correct and in
// the right place (E-2137).
//
// # What a mirror is, and what can go wrong with it
//
// `.endless/tasks/e-NNNN/plan.md` is a projection of the task's `plan` content
// row (task_content, E-1531). The row is the source of truth; the file exists
// so a human can read the plan on github.com without a database. `endless task
// update` writes both — the row through the event pipeline, the file straight
// onto the main checkout.
//
// Two things can leave the file wrong, and this sweep fixes both:
//
//  1. **It is in the old place.** Mirrors used to live in
//     `.endless/{plans,outcomes,analyses}/E-NNNN.md`, four hundred and thirty-two
//     of them in Endless's own repository. More keep arriving: a worktree created
//     before this landed runs its own older copy of Endless, keeps writing to the
//     old path on its own branch, and delivers the file to main whenever it lands
//     — which may be weeks from now. A one-time rename could not see those. A
//     sweep collects each one on its next pass.
//
//  2. **Its content drifted from the database.** The mirror write is best-effort by
//     design: the database write has already happened and is authoritative, so a
//     failed commit warns and continues rather than reporting failure for work
//     that partly succeeded (the reasoning E-1474 settled for `land`). Something
//     has to come back for it, and this is that something.
//
// # Why this can never lose content
//
// The sweep only ever writes a file from NON-EMPTY content — monitor.TaskDocRows
// returns no row for empty content. "Regenerating a derived file is free" holds
// only when there is something to regenerate; rewriting a file from empty
// content would replace it with nothing. So a task whose outcome was cleared
// keeps its outcome.md until someone deletes it deliberately, which is the
// conservative half of the same rule.
//
// Relocation follows from that: a legacy file is moved, not deleted, whenever
// nothing sits at the new path. It is removed only once the new path holds a
// file, at which point the content exists in two places and one of them is wrong.
//
// # Why it is Go and not a subprocess
//
// The same reason internal/unlandedjob is Go: nothing here calls a model. The
// work is file reads, file writes and one `git commit`, all already in this
// binary. A subprocess would buy a fork and lose the lease's context deadline.
package docsweep

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"

	"github.com/mikeschinkel/endless/internal/docmirror"
	"github.com/mikeschinkel/endless/internal/events"
	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/taskcontent"
)

// Result reports what one project's sweep did. Counts rather than paths because
// a converged repository reports zeroes forever and a first pass reports several
// hundred of each; the interesting number is how many, not which.
type Result struct {
	// Relocated is legacy-path mirrors moved into the consolidated layout.
	Relocated int

	// Rewritten is mirrors whose bytes did not match their column.
	Rewritten int

	// Created is mirrors that did not exist on main at all. On a first pass this
	// is large and expected: every mirror for a task with a worktree used to live
	// on that worktree's branch and never reached main.
	Created int

	// Superseded is legacy files removed because the consolidated path already
	// held a file.
	Superseded int

	// Adopted is mirrors whose bytes were already correct but which git had
	// never been told about. A mirror exists to be readable on a Git host, so
	// one that is right and uncommitted is not doing its job — and content
	// comparison alone can never notice, because nothing about it differs.
	Adopted int

	// Committed is tracked mirrors whose bytes were already correct but which
	// git showed modified (E-2703). A write-time mirror commit that failed
	// leaves exactly this: the file says what the column says, git tracks it,
	// and neither the content comparison nor adoption has anything to act on,
	// so until this count existed nothing committed it and `worktree land`
	// refused every land in the project over it.
	Committed int

	// OffDefaultBranch reports a pass that did nothing because the main
	// checkout had a branch other than the default checked out (E-2684).
	OffDefaultBranch bool
}

// Total is how many paths the sweep touched.
func (r Result) Total() int {
	return r.Relocated + r.Rewritten + r.Created + r.Superseded + r.Adopted + r.Committed
}

// String renders a one-line summary for a log or a CLI.
func (r Result) String() string {
	if r.OffDefaultBranch {
		return "skipped: the main checkout is not on the default branch"
	}
	return fmt.Sprintf(
		"%d relocated, %d rewritten, %d created, %d superseded, %d adopted, %d committed",
		r.Relocated, r.Rewritten, r.Created, r.Superseded, r.Adopted, r.Committed)
}

// Run sweeps every registered project. One project's failure does not abandon
// the others — the repositories are independent — so failures are collected and
// returned together.
//
// It does nothing at all from inside a self-dev worktree, and that guard is this
// job's alone rather than the runner's. The runner suppresses a worktree pinned
// to the REAL database; a worktree under `--db sandbox` runs jobs normally,
// because everything a sandbox does stays inside the sandbox. This is the one
// job whose output is a FILE IN ANOTHER TREE — it would read a sandbox's test
// content and write it into the developer's actual checkout — so it declines
// there on its own account.
//
// Returning nil rather than an error: a skip is not a failure, and a job that
// recorded a fault on every tick of an ordinary dev session would be pure noise.
func Run(ctx context.Context) error {
	if monitor.InSelfDevWorktree() {
		return nil
	}

	projects, err := monitor.ActiveProjects()
	if err != nil {
		return fmt.Errorf("enumerate projects: %w", err)
	}

	var failures []string
	for _, p := range projects {
		if _, serr := SweepProject(ctx, p); serr != nil {
			failures = append(failures, serr.Error())
		}
		if ctx.Err() != nil {
			// The lease expired or the process is going down. Stopping here is not a
			// failure: the pass is resumable by construction, because it recomputes
			// what it finds rather than continuing from a cursor.
			break
		}
	}
	if len(failures) > 0 {
		return errors.New(strings.Join(failures, "; "))
	}
	return nil
}

// SweepProject brings one project's mirrors into line and commits the result.
//
// The order is relocate-then-reconcile, and it matters: reconciling first would
// CREATE a file at the consolidated path for a task whose legacy file is still
// sitting there, turning every relocation into a supersede and losing the rename
// git would otherwise record.
//
// Everything is staged into one commit. Four hundred relocations as four hundred
// commits would bury every other commit on main, and the relocation is one act.
func SweepProject(ctx context.Context, project monitor.ProjectRef) (Result, error) {
	var result Result

	// The sweep's whole method is reading and rewriting the main checkout's
	// files. With another branch checked out those are that branch's copies, so
	// rewriting them would put the default branch's mirrors on the wrong branch
	// (E-2684). It stands down until the checkout is back; mirror writes made in
	// the meantime still reach the default branch through their own commits.
	if err := events.RequireDefaultBranch(project.Root); err != nil {
		if errors.Is(err, events.ErrNotOnDefaultBranch) {
			result.OffDefaultBranch = true
			return result, nil
		}
		return result, fmt.Errorf("%s: %w", project.Root, err)
	}

	changed := make(map[string]bool)

	relocated, err := relocateLegacy(project.Root, changed, &result)
	if err != nil {
		return result, fmt.Errorf("%s: relocate: %w", project.Root, err)
	}
	if ctx.Err() != nil {
		return result, ctx.Err()
	}

	if err = reconcile(project, changed, &result); err != nil {
		return result, fmt.Errorf("%s: reconcile: %w", project.Root, err)
	}
	if ctx.Err() != nil {
		return result, ctx.Err()
	}

	if len(changed) == 0 {
		return result, nil
	}
	paths := sortedKeys(changed)
	if err = events.CommitDocPaths(project.Root, paths, commitSubject(relocated)); err != nil {
		return result, fmt.Errorf("%s: commit: %w", project.Root, err)
	}
	return result, nil
}

// commitSubject names what the commit did in its own terms. A pass that only
// relocated says so; a mixed pass says the more consequential half first.
func commitSubject(relocated bool) string {
	if relocated {
		return "Endless: consolidate document mirrors under .endless/tasks/"
	}
	return "Endless: reconcile document mirrors"
}

// relocateLegacy moves every `.endless/{plans,outcomes,analyses}/E-NNNN.md` into
// its task's own directory. Returns whether anything moved.
func relocateLegacy(root string, changed map[string]bool, result *Result) (bool, error) {
	moved := false

	for _, kind := range docmirror.TaskKinds {
		if kind.LegacyDir == "" {
			continue
		}
		dir := filepath.Join(root, ".endless", kind.LegacyDir)
		entries, err := os.ReadDir(dir)
		if errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil {
			return moved, fmt.Errorf("read %s: %w", dir, err)
		}
		for _, e := range entries {
			if e.IsDir() {
				continue
			}
			legacyRel := ".endless/" + kind.LegacyDir + "/" + e.Name()
			src, ok := docmirror.Resolve(legacyRel)
			if !ok {
				// Something else living in the directory — a README, a stray note.
				// Not ours to move.
				continue
			}
			newRel := docmirror.TaskDocPath(src.TaskID, kind.Stem)
			did, err := relocateOne(root, legacyRel, newRel, result)
			if err != nil {
				return moved, err
			}
			if did {
				moved = true
				changed[legacyRel] = true
				changed[newRel] = true
			}
		}
	}
	return moved, nil
}

// relocateOne moves one legacy file, or removes it when the consolidated path
// already holds one.
func relocateOne(root, legacyRel, newRel string, result *Result) (bool, error) {
	legacyAbs := filepath.Join(root, legacyRel)
	newAbs := filepath.Join(root, newRel)

	if _, err := os.Stat(newAbs); err == nil {
		// Both exist. The consolidated path is where every writer puts a mirror
		// now, so it is the current one; reconcile will correct its content from
		// the column in a moment either way. The legacy copy is the duplicate.
		if err = os.Remove(legacyAbs); err != nil {
			return false, fmt.Errorf("remove superseded %s: %w", legacyRel, err)
		}
		result.Superseded++
		return true, nil
	} else if !errors.Is(err, os.ErrNotExist) {
		return false, fmt.Errorf("stat %s: %w", newRel, err)
	}

	if err := os.MkdirAll(filepath.Dir(newAbs), 0o755); err != nil {
		return false, fmt.Errorf("create %s: %w", filepath.Dir(newRel), err)
	}
	if err := os.Rename(legacyAbs, newAbs); err != nil {
		return false, fmt.Errorf("move %s to %s: %w", legacyRel, newRel, err)
	}
	result.Relocated++
	return true, nil
}

// reconcile writes every mirror whose bytes do not match its column, and stages
// every mirror git has never been told about.
//
// The second half is not a tidiness pass. The write path is best-effort by
// design — the database write has already happened, so a failed commit warns and
// continues — and the state that failure leaves behind is a file with the RIGHT
// content and no commit. Comparing content can never find it. Until E-2137's
// third pass this sweep did exactly that and reported itself clean, while a
// project that had never committed its `.endless/` tree kept a mirror nothing
// but the local filesystem could see.
func reconcile(project monitor.ProjectRef, changed map[string]bool, result *Result) error {
	state, err := mirrorGitState(project.Root)
	if err != nil {
		return err
	}

	taskRows, err := monitor.TaskDocRows(project.ID)
	if err != nil {
		return fmt.Errorf("read task documents: %w", err)
	}
	for _, row := range taskRows {
		name, err := taskcontent.Parse(row.Name)
		if err != nil {
			// A name this binary does not know — written by a newer one. Not
			// ours to mirror until this binary learns it.
			continue
		}
		kind, ok := docmirror.KindByName(name)
		if !ok {
			continue
		}
		rel := docmirror.TaskDocPath(row.ID, kind.Stem)
		if err = writeIfDifferent(project.Root, rel, row.Content, state, changed, result); err != nil {
			return err
		}
	}

	// Plan item mirrors (E-2280): rendered, not stored, so the renderer is the
	// column. A task whose items are all withdrawn renders empty and, like an
	// empty content column, is left alone.
	itemTasks, err := monitor.TasksWithPlanItems(project.ID)
	if err != nil {
		return fmt.Errorf("read plan item tasks: %w", err)
	}
	for _, id := range itemTasks {
		content, err := monitor.PlanItemsTOML(id)
		if err != nil {
			return fmt.Errorf("render plan items of E-%d: %w", id, err)
		}
		if content == "" {
			continue
		}
		if err = writeIfDifferent(project.Root, docmirror.TaskItemsPath(id), content, state, changed, result); err != nil {
			return err
		}
	}

	decisionRows, err := monitor.DecisionDocRows(project.ID)
	if err != nil {
		return fmt.Errorf("read decision bodies: %w", err)
	}
	for _, row := range decisionRows {
		rel := docmirror.DecisionDocPath(row.ID)
		if err = writeIfDifferent(project.Root, rel, row.Content, state, changed, result); err != nil {
			return err
		}
	}
	return nil
}

// writeIfDifferent writes content to rel when the file is missing or differs.
//
// Compared byte-for-byte rather than after trimming: the file IS the column, and
// a sweep that tolerated a trailing-newline difference would leave the two
// permanently, invisibly out of step.
func writeIfDifferent(
	root, rel, content string, git gitState,
	changed map[string]bool, result *Result,
) error {
	abs := filepath.Join(root, rel)
	existing, err := os.ReadFile(abs)
	switch {
	case err == nil:
		if string(existing) == content {
			// Right content, no commit. Stage it without rewriting: the bytes
			// are already what they should be, and rewriting them would churn
			// the mtime for nothing.
			switch {
			case git.adoptable(rel):
				changed[rel] = true
				result.Adopted++
			case git.modified(rel):
				changed[rel] = true
				result.Committed++
			}
			return nil
		}
		result.Rewritten++
	case errors.Is(err, os.ErrNotExist):
		result.Created++
	default:
		return fmt.Errorf("read %s: %w", rel, err)
	}

	if err = os.MkdirAll(filepath.Dir(abs), 0o755); err != nil {
		return fmt.Errorf("create %s: %w", filepath.Dir(rel), err)
	}
	if err = os.WriteFile(abs, []byte(content), 0o644); err != nil {
		return fmt.Errorf("write %s: %w", rel, err)
	}
	changed[rel] = true
	return nil
}

func sortedKeys(m map[string]bool) []string {
	out := make([]string, 0, len(m))
	for k := range m {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

// gitState answers, for a mirror whose bytes already match its column, the
// two ways committing it would still accomplish something.
type gitState struct {
	// adoptable is true for a mirror git neither tracks nor ignores.
	adoptable func(string) bool

	// modified is true for a tracked mirror whose working-tree or staged bytes
	// differ from HEAD (E-2703).
	modified func(string) bool
}

// noGitState is for callers that judge content only and leave commit-only work
// to the sweep's periodic pass.
var noGitState = gitState{
	adoptable: func(string) bool { return false },
	modified:  func(string) bool { return false },
}

// mirrorGitState asks git, once per question per pass, which mirrors are
// adoptable and which are tracked but modified.
//
// ADOPTABLE is true only for a mirror git neither tracks nor ignores.
//
// Both halves matter, and each was a bug before it was a condition.
//
// TRACKED: a mirror already under version control needs no staging, and marking
// one changed every pass would have the job report work forever on a converged
// repository.
//
// IGNORED: a project that gitignores its `.endless/` tree has made a choice
// Endless does not override with `git add -f`. Such a path can never become
// tracked, so treating it as adoptable would ALSO report work forever — the
// sweep staging it, `events.stageablePaths` dropping it, neither making
// progress.
//
// One `git ls-files` per question per pass rather than a check per file: a
// converged repository holds a mirror for every task with content — a thousand
// here — and a subprocess each would turn a pass costing milliseconds into one
// costing minutes, on a job that runs every fifteen.
//
// MODIFIED is true for a tracked mirror that differs from HEAD, staged or not.
// It is asked only of a file whose bytes already equal its column, so a
// hand-edited mirror never reaches it: that one is rewritten first. Because the
// rewrite marks it changed too, the predicate only ever adds commits the
// sweep's own content judgement already vouches for. A tracked file in a mirror
// directory that is not a mirror is never asked about at all.
//
// A failure to ask is NOT fatal. Reporting nothing adoptable or modified leaves
// the content repair — the half that actually loses information — running.
func mirrorGitState(root string) (gitState, error) {
	dirs := []string{docmirror.TasksRoot, docmirror.DecisionsDir}
	for _, kind := range docmirror.TaskKinds {
		if kind.LegacyDir != "" {
			dirs = append(dirs, ".endless/"+kind.LegacyDir)
		}
	}

	tracked := gitPathSet(root, append([]string{"ls-files", "-z", "--"}, dirs...))
	ignored := gitPathSet(root, append([]string{"ls-files", "-z", "--others",
		"--ignored", "--exclude-standard", "--"}, dirs...))
	// `diff HEAD` rather than `status`: it names exactly the tracked paths whose
	// index or working tree differs from HEAD, one name each, with no status
	// columns or rename pairs to parse.
	modified := gitPathSet(root, append([]string{"diff", "--name-only", "-z",
		"HEAD", "--"}, dirs...))

	return gitState{
		adoptable: func(rel string) bool {
			if _, isTracked := tracked[rel]; isTracked {
				return false
			}
			if _, isIgnored := ignored[rel]; isIgnored {
				return false
			}
			return true
		},
		modified: func(rel string) bool {
			_, isModified := modified[rel]
			return isModified
		},
	}, nil
}

// gitPathSet runs one NUL-delimited path-listing git command and returns its
// results as a set. An error yields an empty set; see mirrorGitState for why
// that is the right failure.
func gitPathSet(root string, args []string) map[string]struct{} {
	set := make(map[string]struct{})
	out, err := gitOutput(root, args...)
	if err != nil {
		return set
	}
	for _, p := range strings.Split(out, "\x00") {
		if p != "" {
			set[p] = struct{}{}
		}
	}
	return set
}

// gitOutput runs one read-only git command in root and returns its stdout.
func gitOutput(root string, args ...string) (string, error) {
	cmd := exec.Command("git", append([]string{"-C", root}, args...)...)
	out, err := cmd.Output()
	if err != nil {
		return "", err
	}
	return string(out), nil
}

// RewriteMirrors brings the mirrors of the named tasks and decisions into line
// with their rows and commits what changed, in one commit (E-2486). It is the
// write-time half of a correction: `endless correct` knows which rows it
// changed, so it asks for exactly those rather than a whole-project pass, and
// the sweep's periodic pass covers anything this leaves.
//
// Same rules as the sweep: a mirror is written only from non-empty content, and
// compared byte for byte. Nothing is adopted here — a correct, untracked mirror
// is the sweep's to notice.
func RewriteMirrors(project monitor.ProjectRef, taskIDs, decisionIDs []int64) (Result, error) {
	var result Result

	mirrors, err := mirrorsFor(project, taskIDs, decisionIDs)
	if err != nil {
		return result, err
	}
	const subject = "Endless: rewrite document mirrors after a correction"

	err = events.RequireDefaultBranch(project.Root)
	if errors.Is(err, events.ErrNotOnDefaultBranch) {
		// The main checkout holds another branch, so its files are that
		// branch's copies (E-2684). Each mirror goes straight to the default
		// branch as a replacement, leaving the checkout alone; a mirror the
		// default branch already holds byte for byte adds nothing to the commit.
		changes := make([]events.Change, len(mirrors))
		for i, m := range mirrors {
			changes[i] = events.Change{Path: m.rel, Op: events.ChangeReplace, Content: m.content}
		}
		if err = events.CommitChanges(project.Root, changes, events.CommitOptions{Subject: subject}); err != nil {
			return result, fmt.Errorf("%s: commit: %w", project.Root, err)
		}
		return result, nil
	}
	if err != nil {
		return result, fmt.Errorf("%s: %w", project.Root, err)
	}

	changed := make(map[string]bool)
	for _, m := range mirrors {
		if err = writeIfDifferent(project.Root, m.rel, m.content, noGitState, changed, &result); err != nil {
			return result, err
		}
	}
	if len(changed) == 0 {
		return result, nil
	}
	paths := sortedKeys(changed)
	if err := events.CommitDocPaths(project.Root, paths, subject); err != nil {
		return result, fmt.Errorf("%s: commit: %w", project.Root, err)
	}
	return result, nil
}

// mirror is one document mirror's path and the content its row says it holds.
type mirror struct {
	rel, content string
}

// mirrorsFor reads what the named tasks' and decisions' mirrors should hold: a
// mirror only from non-empty content, as everywhere else.
func mirrorsFor(project monitor.ProjectRef, taskIDs, decisionIDs []int64) ([]mirror, error) {
	var out []mirror
	for _, id := range taskIDs {
		rows, err := monitor.TaskDocRowsFor(id)
		if err != nil {
			return nil, fmt.Errorf("%s: read task E-%d documents: %w", project.Root, id, err)
		}
		for _, row := range rows {
			name, err := taskcontent.Parse(row.Name)
			if err != nil {
				continue
			}
			kind, ok := docmirror.KindByName(name)
			if !ok {
				continue
			}
			out = append(out, mirror{docmirror.TaskDocPath(row.ID, kind.Stem), row.Content})
		}
		content, err := monitor.PlanItemsTOML(id)
		if err != nil {
			return nil, fmt.Errorf("%s: render plan items of E-%d: %w", project.Root, id, err)
		}
		if content != "" {
			out = append(out, mirror{docmirror.TaskItemsPath(id), content})
		}
	}
	for _, id := range decisionIDs {
		row, ok, err := monitor.DecisionDocRow(id)
		if err != nil {
			return nil, fmt.Errorf("%s: read decision ED-%d: %w", project.Root, id, err)
		}
		if !ok {
			continue
		}
		out = append(out, mirror{docmirror.DecisionDocPath(row.ID), row.Content})
	}
	return out, nil
}
