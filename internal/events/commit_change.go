package events

// Committing a change to the default branch (E-2684).
//
// Endless's auto-commits are meant for the project's default branch — the one
// `worktree land` lands onto. commitPaths commits whatever the main checkout has
// checked out, which is the default branch only by habit: with the main checkout
// on any other branch, every auto-commit landed there instead.
//
// A commit that must reach a branch the working tree does not hold cannot be
// built from the working tree, so callers describe CHANGES rather than naming
// paths they have already written: replace this file with this content, append
// these lines to it, delete it. CommitChanges then takes one of two routes:
//
//   - The main checkout is on the default branch: it writes each change into the
//     working tree and commits the paths through commitPaths, exactly as before,
//     keeping its amend rules, index.lock retry and staged-work hygiene.
//   - It is on any other branch: it applies each change to the default branch's
//     own copy of the file and builds the commit with plumbing — hash-object, a
//     temporary index, write-tree, commit-tree on the default branch's tip — then
//     moves refs/heads/<default> with update-ref against the tip it read,
//     retrying when another writer moved it first. The main checkout's working
//     tree and index are never touched, and nothing is amended.
//
// The ledger is not a caller (E-2797): its writer records byte offsets into the
// working-tree segment, so its off-default case needs a writer that reads the
// default branch's copy, and CommitLedgerSegment still commits through
// commitPaths onto whatever branch is checked out.

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/refusal"
)

// ChangeOp is what a Change does to its file.
type ChangeOp string

const (
	// ChangeReplace makes the file hold exactly Content, creating it if needed.
	ChangeReplace ChangeOp = "replace"
	// ChangeAppend adds Content to the end of the file. A file that does not
	// end in a newline gets one first; a missing file starts as Header.
	ChangeAppend ChangeOp = "append"
	// ChangeDelete removes the file. A file that is not there is not an error.
	ChangeDelete ChangeOp = "delete"
)

// Change is one file change for CommitChanges. Path is repo-relative and uses
// forward slashes.
type Change struct {
	Path    string   `json:"path"`
	Op      ChangeOp `json:"op"`
	Content string   `json:"content,omitempty"`
	// Header is what an append starts a missing file with, before Content.
	Header string `json:"header,omitempty"`
}

// CommitOptions say how CommitChanges titles the commit and whether it may
// amend.
type CommitOptions struct {
	Subject string
	Body    string
	// AmendGlob, when set, lets the on-default route amend a HEAD carrying the
	// same subject, scoped as commitPaths' excludeGlob is. Empty never amends.
	AmendGlob string
}

// ErrNotOnDefaultBranch is returned by RequireDefaultBranch when the main
// checkout has a branch other than the default checked out.
var ErrNotOnDefaultBranch = errors.New("the main checkout is not on the default branch")

// CommitChanges commits changes on the project's default branch as one commit;
// see the comment at the top of this file. A change set that leaves the
// default branch's tree as it was makes no commit.
func CommitChanges(projectRoot string, changes []Change, opts CommitOptions) error {
	if len(changes) == 0 {
		return nil
	}
	if err := validateChanges(changes); err != nil {
		return err
	}
	paths := changePaths(changes)
	if err := ensureGitRepo(projectRoot); err != nil {
		// No repository, so no branch but the files themselves: write them, as
		// the callers always did before handing the commit over, and report
		// the refusal. A project that does not use git still gets its mirrors.
		if !isGitRepo(projectRoot) {
			if werr := applyToWorkTree(projectRoot, changes); werr != nil {
				return werr
			}
		}
		return err
	}
	if err := ensureMainCheckout(projectRoot, paths); err != nil {
		return err
	}
	target, onTarget, err := commitTarget(projectRoot)
	if err != nil {
		return err
	}
	if !onTarget {
		return commitOffBranch(projectRoot, target, changes, opts)
	}
	if err := applyToWorkTree(projectRoot, changes); err != nil {
		return err
	}
	stageable, err := stageablePaths(projectRoot, paths)
	if err != nil {
		return err
	}
	if len(stageable) == 0 {
		return nil
	}
	subject := commitSubject{text: opts.Subject, body: opts.Body, noAmend: opts.AmendGlob == ""}
	glob := opts.AmendGlob
	if glob == "" {
		glob = ".endless/**"
	}
	return commitPathsChecked(projectRoot, stageable, subject, glob)
}

// isGitRepo reports whether git recognizes projectRoot as inside a repository.
func isGitRepo(projectRoot string) bool {
	_, err := runGitOutput(projectRoot, "rev-parse", "--git-dir")
	return err == nil
}

// RequireDefaultBranch returns ErrNotOnDefaultBranch when projectRoot's
// checkout has a branch other than the default checked out. A caller whose work
// is reading and rewriting the working tree — the doc-mirrors sweep — uses it
// to stand down rather than rewrite another branch's files.
func RequireDefaultBranch(projectRoot string) error {
	target, onTarget, err := commitTarget(projectRoot)
	if err != nil {
		return err
	}
	if !onTarget {
		return fmt.Errorf("%w (%s)", ErrNotOnDefaultBranch, target)
	}
	return nil
}

// OffDefaultBranch reports whether the main checkout at projectRoot has a
// branch other than its default checked out, and which: current is "" for a
// detached HEAD. A default branch that cannot be resolved, or that the
// repository does not have yet, counts as on it, as it does for commits.
func OffDefaultBranch(projectRoot string) (current, defaultBranch string, off bool, err error) {
	target, onTarget, err := commitTarget(projectRoot)
	if err != nil || onTarget {
		return "", "", false, err
	}
	cur, _ := runGitOutput(projectRoot, "symbolic-ref", "--quiet", "--short", "HEAD")
	return strings.TrimSpace(cur), target, true, nil
}

// commitTarget names the branch an auto-commit belongs on and whether the main
// checkout already has it checked out.
//
// The branch is monitor.DefaultBranch, the one `worktree land` lands onto. When
// it cannot be resolved, or names a branch the repository does not have yet (a
// fresh repository, before its first commit), there is no other branch to put
// the commit on, and it goes where it always went: onto the checked-out branch.
func commitTarget(projectRoot string) (branch string, onTarget bool, err error) {
	cur, cerr := runGitOutput(projectRoot, "symbolic-ref", "--quiet", "--short", "HEAD")
	cur = strings.TrimSpace(cur)
	def, derr := defaultBranchFn(projectRoot)
	if derr != nil || def == "" {
		return cur, true, nil
	}
	if cerr == nil && cur == def {
		return def, true, nil
	}
	if _, err := runGitOutput(projectRoot, "rev-parse", "--verify", "--quiet", "refs/heads/"+def); err != nil {
		return cur, true, nil
	}
	return def, false, nil
}

// defaultBranchFn is monitor.DefaultBranch, indirected so a test can name the
// default branch without a project config.
var defaultBranchFn = func(projectRoot string) (string, error) {
	return monitor.DefaultBranch(context.Background(), projectRoot)
}

func validateChanges(changes []Change) error {
	for _, c := range changes {
		if c.Path == "" || filepath.IsAbs(c.Path) || strings.HasPrefix(cleanSlash(c.Path), "../") {
			return refusal.Faultf("events: change path %q is not repo-relative", c.Path)
		}
		switch c.Op {
		case ChangeReplace, ChangeAppend, ChangeDelete:
		default:
			return refusal.Faultf("events: change %q has unknown op %q", c.Path, c.Op)
		}
	}
	return nil
}

func cleanSlash(p string) string { return filepath.ToSlash(filepath.Clean(p)) }

func changePaths(changes []Change) []string {
	seen := make(map[string]struct{}, len(changes))
	out := make([]string, 0, len(changes))
	for _, c := range changes {
		if _, ok := seen[c.Path]; ok {
			continue
		}
		seen[c.Path] = struct{}{}
		out = append(out, c.Path)
	}
	return out
}

// applyChange returns what a file holding existing (exists says whether it is
// there at all) holds after c, and whether it is there afterwards. One function
// for both routes, so the working tree and the default branch's copy are
// changed by the same rule.
func applyChange(existing []byte, exists bool, c Change) (after []byte, keep bool) {
	switch c.Op {
	case ChangeReplace:
		return []byte(c.Content), true
	case ChangeDelete:
		return nil, false
	default: // ChangeAppend
		buf := append([]byte(nil), existing...)
		if !exists {
			buf = append(buf, c.Header...)
		}
		if len(buf) > 0 && buf[len(buf)-1] != '\n' {
			buf = append(buf, '\n')
		}
		return append(buf, c.Content...), true
	}
}

// applyToWorkTree writes each change into projectRoot's working tree.
func applyToWorkTree(projectRoot string, changes []Change) error {
	for _, c := range changes {
		abs := filepath.Join(projectRoot, filepath.FromSlash(c.Path))
		existing, err := os.ReadFile(abs)
		exists := err == nil
		if err != nil && !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("events: read %s: %w", c.Path, err)
		}
		after, keep := applyChange(existing, exists, c)
		if !keep {
			if err := os.Remove(abs); err != nil && !errors.Is(err, os.ErrNotExist) {
				return fmt.Errorf("events: remove %s: %w", c.Path, err)
			}
			continue
		}
		if err := os.MkdirAll(filepath.Dir(abs), 0o755); err != nil {
			return fmt.Errorf("events: create %s: %w", filepath.Dir(c.Path), err)
		}
		if err := os.WriteFile(abs, after, 0o644); err != nil {
			return fmt.Errorf("events: write %s: %w", c.Path, err)
		}
	}
	return nil
}

// offBranchMaxAttempts bounds the update-ref retry. Each attempt re-reads the
// tip and rebuilds the commit on it, so only a branch moving on every attempt
// exhausts it.
const offBranchMaxAttempts = 20

// beforeUpdateRefFn runs between building the commit and moving the branch.
// Tests use it to move the branch underneath the commit; nothing else sets it.
var beforeUpdateRefFn = func() {}

// commitOffBranch commits changes onto branch without touching the checkout.
func commitOffBranch(projectRoot, branch string, changes []Change, opts CommitOptions) error {
	ref := "refs/heads/" + branch
	// Plumbing names paths from the repository's root, and a project may sit in
	// a subdirectory of its repository; re-root the changes once, here.
	top, err := runGitOutput(projectRoot, "rev-parse", "--show-toplevel")
	if err != nil {
		return err
	}
	prefix, err := runGitOutput(projectRoot, "rev-parse", "--show-prefix")
	if err != nil {
		return err
	}
	if prefix = strings.TrimSpace(prefix); prefix != "" {
		rerooted := make([]Change, len(changes))
		for i, c := range changes {
			c.Path = prefix + c.Path
			rerooted[i] = c
		}
		changes = rerooted
	}
	projectRoot = strings.TrimSpace(top)
	for attempt := 0; attempt < offBranchMaxAttempts; attempt++ {
		var moved bool
		moved, err = commitOffBranchOnce(projectRoot, ref, changes, opts)
		if err == nil || !moved {
			return err
		}
		sleepFn(commitRetryDelay(attempt))
	}
	return refusal.Report(
		fmt.Sprintf("events: %s kept moving while Endless committed to it: %v", ref, err),
		"why the default branch moves on every attempt — another process is committing to it continuously",
	).Cause(err)
}

// commitOffBranchOnce is one attempt. moved reports that update-ref lost to
// another writer, which is the one failure worth another attempt.
func commitOffBranchOnce(projectRoot, ref string, changes []Change, opts CommitOptions) (moved bool, err error) {
	tip, err := runGitOutput(projectRoot, "rev-parse", "--verify", ref)
	if err != nil {
		return false, err
	}
	tip = strings.TrimSpace(tip)

	index, err := tempIndexPath(projectRoot)
	if err != nil {
		return false, err
	}
	defer os.Remove(index)
	env := append(sanitizedGitEnv(), "GIT_INDEX_FILE="+index)

	if _, err = runGitEnv(projectRoot, env, "", "read-tree", tip); err != nil {
		return false, err
	}
	for _, c := range changes {
		existing, exists, err := treeBlob(projectRoot, tip, c.Path)
		if err != nil {
			return false, err
		}
		after, keep := applyChange(existing, exists, c)
		if !keep {
			if exists {
				if _, err = runGitEnv(projectRoot, env, "", "update-index", "--force-remove", "--", c.Path); err != nil {
					return false, err
				}
			}
			continue
		}
		blob, err := runGitEnv(projectRoot, env, string(after), "hash-object", "-w", "--stdin")
		if err != nil {
			return false, err
		}
		if _, err = runGitEnv(projectRoot, env, "", "update-index", "--add", "--cacheinfo",
			"100644,"+strings.TrimSpace(blob)+","+c.Path); err != nil {
			return false, err
		}
	}
	tree, err := runGitEnv(projectRoot, env, "", "write-tree")
	if err != nil {
		return false, err
	}
	tree = strings.TrimSpace(tree)
	tipTree, err := runGitOutput(projectRoot, "rev-parse", tip+"^{tree}")
	if err != nil {
		return false, err
	}
	if tree == strings.TrimSpace(tipTree) {
		// The default branch already holds these changes.
		return false, nil
	}
	args := []string{"commit-tree", tree, "-p", tip, "-m", opts.Subject}
	if strings.TrimSpace(opts.Body) != "" {
		args = append(args, "-m", strings.TrimSpace(opts.Body))
	}
	commit, err := runGitEnv(projectRoot, sanitizedGitEnv(), "", args...)
	if err != nil {
		return false, err
	}
	beforeUpdateRefFn()
	if _, err = runGitEnv(projectRoot, sanitizedGitEnv(), "", "update-ref", ref, strings.TrimSpace(commit), tip); err != nil {
		// update-ref refuses when the ref no longer holds tip. Ask rather than
		// parse its message: a ref that moved is worth another attempt, and any
		// other failure is not.
		now, rerr := runGitOutput(projectRoot, "rev-parse", "--verify", ref)
		if rerr == nil && strings.TrimSpace(now) != tip {
			return true, err
		}
		return false, err
	}
	return false, nil
}

// treeBlob reads path at commit, reporting whether it exists there.
func treeBlob(projectRoot, commit, path string) ([]byte, bool, error) {
	spec := commit + ":" + path
	if _, err := runGitOutput(projectRoot, "cat-file", "-e", spec); err != nil {
		return nil, false, nil
	}
	out, err := runGitEnv(projectRoot, sanitizedGitEnv(), "", "cat-file", "blob", spec)
	if err != nil {
		return nil, false, err
	}
	return []byte(out), true, nil
}

// tempIndexPath names a fresh index file inside the repository's git dir, so a
// plumbing commit never shares the main checkout's index.
func tempIndexPath(projectRoot string) (string, error) {
	gitDir, err := runGitOutput(projectRoot, "rev-parse", "--absolute-git-dir")
	if err != nil {
		return "", err
	}
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", err
	}
	return filepath.Join(strings.TrimSpace(gitDir), "endless-commit-"+hex.EncodeToString(b[:])+".index"), nil
}

// runGitEnv runs `git -C projectRoot <args>` with env, feeding stdin, and
// returns stdout byte for byte (blob content must not be trimmed). stderr is
// folded into the error.
func runGitEnv(projectRoot string, env []string, stdin string, args ...string) (string, error) {
	cmd := exec.Command("git", append([]string{"-C", projectRoot}, args...)...)
	cmd.Env = env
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
