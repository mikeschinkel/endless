package gomod

import (
	"archive/tar"
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// git runs git in dir and returns its trimmed stdout. GIT_TERMINAL_PROMPT=0
// keeps a remote that wants credentials from hanging on a prompt nobody sees:
// these commands run from justfiles and CI, where a hang is worse than a
// refusal.
func git(dir string, args ...string) (out string, err error) {
	var stdout, stderr bytes.Buffer

	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	cmd.Env = append(os.Environ(), "GIT_TERMINAL_PROMPT=0")
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	err = cmd.Run()
	if err != nil {
		err = fmt.Errorf("git %s: %w: %s", strings.Join(args, " "), err, strings.TrimSpace(stderr.String()))
		goto end
	}
	out = strings.TrimSpace(stdout.String())
end:
	return out, err
}

// lsRemote lists a remote's refs as name → object id, without fetching, so no
// local ref moves. remote is a remote name or a URL. Peeled tag entries
// (refs/tags/x^{}) are dropped: whether a tag exists is the question, not what
// it points at.
func lsRemote(dir, remote string, args ...string) (refs map[string]string, err error) {
	var out string

	out, err = git(dir, append([]string{"ls-remote"}, append(args, remote)...)...)
	if err != nil {
		goto end
	}
	refs = make(map[string]string)
	for line := range strings.SplitSeq(out, "\n") {
		sha, name, ok := strings.Cut(line, "\t")
		if !ok || strings.HasSuffix(name, "^{}") {
			continue
		}
		refs[name] = sha
	}
end:
	return refs, err
}

// extract writes the tree of rev into a new temporary directory and returns
// it. It reads `git archive`'s tar stream itself rather than piping to tar(1),
// so it needs nothing on PATH but git. The caller removes the directory.
func extract(repoRoot, rev string) (dir string, err error) {
	var stdout, stderr bytes.Buffer
	var tr *tar.Reader

	dir, err = os.MkdirTemp("", "endless-gomod-*")
	if err != nil {
		goto end
	}
	{
		cmd := exec.Command("git", "archive", "--format=tar", rev)
		cmd.Dir = repoRoot
		cmd.Stdout = &stdout
		cmd.Stderr = &stderr
		err = cmd.Run()
	}
	if err != nil {
		err = fmt.Errorf("git archive %s: %w: %s", rev, err, strings.TrimSpace(stderr.String()))
		goto end
	}
	tr = tar.NewReader(&stdout)
	for {
		var hdr *tar.Header
		hdr, err = tr.Next()
		if errors.Is(err, io.EOF) {
			err = nil
			break
		}
		if err != nil {
			goto end
		}
		err = extractEntry(dir, hdr, tr)
		if err != nil {
			goto end
		}
	}
end:
	if err != nil && dir != "" {
		_ = os.RemoveAll(dir)
		dir = ""
	}
	return dir, err
}

// extractEntry writes one archive entry under root. git archive emits only
// directories, regular files, symlinks and its pax global header; anything
// else is skipped rather than guessed at.
func extractEntry(root string, hdr *tar.Header, r io.Reader) (err error) {
	var f *os.File

	target := filepath.Join(root, filepath.FromSlash(hdr.Name))
	if !strings.HasPrefix(target, root+string(filepath.Separator)) && target != root {
		err = fmt.Errorf("archive entry %q escapes the extract directory", hdr.Name)
		goto end
	}
	switch hdr.Typeflag {
	case tar.TypeDir:
		err = os.MkdirAll(target, 0o755)
	case tar.TypeSymlink:
		err = os.MkdirAll(filepath.Dir(target), 0o755)
		if err == nil {
			err = os.Symlink(hdr.Linkname, target)
		}
	case tar.TypeReg:
		err = os.MkdirAll(filepath.Dir(target), 0o755)
		if err != nil {
			goto end
		}
		f, err = os.OpenFile(target, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, os.FileMode(hdr.Mode)&0o777|0o200)
		if err != nil {
			goto end
		}
		_, err = io.Copy(f, r)
		if cerr := f.Close(); err == nil {
			err = cerr
		}
	}
end:
	return err
}
