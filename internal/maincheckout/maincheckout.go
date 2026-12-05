// Package maincheckout finds the main checkout a directory belongs to: the
// checkout whose .git is the repository's common dir, as opposed to a linked
// worktree (`git worktree add`), whose .git points at a per-worktree gitdir
// inside it.
//
// The discriminator is `git rev-parse --git-dir` against `--git-common-dir`:
// equal in a main checkout, different in a linked worktree, where the common
// dir's parent is the main checkout. The same test guards Endless's
// auto-commits (events.ensureMainCheckout) and the `install` and
// `claude-settings-init` recipes in the justfile.
package maincheckout

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// gitLocatingVars override `git -C <dir>`'s repository resolution. They are
// stripped so an inherited GIT_DIR cannot answer for a different repository.
var gitLocatingVars = map[string]struct{}{
	"GIT_DIR": {}, "GIT_WORK_TREE": {}, "GIT_INDEX_FILE": {},
	"GIT_OBJECT_DIRECTORY": {}, "GIT_COMMON_DIR": {}, "GIT_NAMESPACE": {},
	"GIT_ALTERNATE_OBJECT_DIRECTORIES": {},
}

// FromWorktree returns the main checkout of the linked worktree dir is inside.
// It refuses a dir that is itself in the main checkout, or not in a
// repository at all.
func FromWorktree(dir string) (string, error) {
	main, linked, err := resolve(dir)
	if err != nil {
		return "", err
	}
	if !linked {
		return "", fmt.Errorf("%s is the main checkout (or not a worktree); this needs a worktree", dir)
	}
	return main, nil
}

// Of returns dir's counterpart in the main checkout: the same directory
// relative to the repository's root, whether dir is inside a linked worktree or
// inside the main checkout itself; linked reports which.
func Of(dir string) (main string, linked bool, err error) {
	top, linked, err := resolve(dir)
	if err != nil {
		return "", false, err
	}
	prefix, err := runGit(dir, "rev-parse", "--show-prefix")
	if err != nil {
		return "", false, fmt.Errorf("git rev-parse --show-prefix in %s: %w", dir, err)
	}
	return filepath.Join(top, filepath.FromSlash(prefix)), linked, nil
}

func resolve(dir string) (main string, linked bool, err error) {
	gitDir, err := runGit(dir, "rev-parse", "--git-dir")
	if err != nil {
		return "", false, fmt.Errorf("git rev-parse --git-dir in %s: %w", dir, err)
	}
	commonDir, err := runGit(dir, "rev-parse", "--git-common-dir")
	if err != nil {
		return "", false, fmt.Errorf("git rev-parse --git-common-dir in %s: %w", dir, err)
	}
	gitDirAbs, err := absPath(dir, gitDir)
	if err != nil {
		return "", false, err
	}
	commonAbs, err := absPath(dir, commonDir)
	if err != nil {
		return "", false, err
	}
	if gitDirAbs == commonAbs {
		top, err := runGit(dir, "rev-parse", "--show-toplevel")
		if err != nil {
			return "", false, fmt.Errorf("git rev-parse --show-toplevel in %s: %w", dir, err)
		}
		return top, false, nil
	}
	main = filepath.Dir(commonAbs)
	if _, err := os.Stat(main); err != nil {
		return "", false, fmt.Errorf("main checkout %s: %w", main, err)
	}
	return main, true, nil
}

func runGit(dir string, args ...string) (string, error) {
	cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
	cmd.Env = sanitizedEnv()
	out, err := cmd.Output()
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(string(out)), nil
}

func sanitizedEnv() []string {
	env := os.Environ()
	out := make([]string, 0, len(env))
	for _, kv := range env {
		if eq := strings.IndexByte(kv, '='); eq > 0 {
			if _, drop := gitLocatingVars[kv[:eq]]; drop {
				continue
			}
		}
		out = append(out, kv)
	}
	return out
}

func absPath(base, p string) (string, error) {
	if filepath.IsAbs(p) {
		return filepath.Clean(p), nil
	}
	return filepath.Abs(filepath.Join(base, p))
}
