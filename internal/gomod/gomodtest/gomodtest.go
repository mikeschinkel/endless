// Package gomodtest builds the fixtures internal/gomod and internal/gomodcmd
// test against: a git repository with a bare origin reached through
// url.insteadOf, and a GOPROXY that is a directory, so no test touches the
// network.
package gomodtest

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/mod/module"
	modzip "golang.org/x/mod/zip"
)

// The module every fixture repository holds at its root. Its origin URL is
// rewritten by url.insteadOf to a bare repository on disk, so the code under
// test reads a real https URL and git never touches the network.
const LibPath = "github.com/acme/lib"

// Fixture is a work repository with a bare origin, and a file-based GOPROXY.
type Fixture struct {
	t      *testing.T
	Work   string
	Origin string
	Proxy  string
}

// New isolates git and the go command from the machine: a temp HOME
// and global git config, a private module cache, and a GOPROXY that is a
// directory. GOPRIVATE and GONOPROXY are cleared so nothing goes direct.
func New(t *testing.T) *Fixture {
	t.Helper()
	root := t.TempDir()
	f := &Fixture{
		t:      t,
		Work:   filepath.Join(root, "work"),
		Origin: filepath.Join(root, "origin.git"),
		Proxy:  filepath.Join(root, "proxy"),
	}
	Must(t, os.MkdirAll(f.Proxy, 0o755))
	gitconfig := filepath.Join(root, "gitconfig")
	Must(t, os.WriteFile(gitconfig, []byte(fmt.Sprintf(
		"[user]\n\tname = T\n\temail = t@example.com\n[init]\n\tdefaultBranch = main\n"+
			"[url %q]\n\tinsteadOf = https://%s\n[tag]\n\tgpgSign = false\n[commit]\n\tgpgSign = false\n",
		f.Origin, LibPath)), 0o644))

	t.Setenv("HOME", root)
	t.Setenv("GIT_CONFIG_GLOBAL", gitconfig)
	t.Setenv("GIT_CONFIG_NOSYSTEM", "1")
	t.Setenv("GOPROXY", "file://"+filepath.ToSlash(f.Proxy))
	t.Setenv("GOSUMDB", "off")
	t.Setenv("GOPRIVATE", "")
	t.Setenv("GONOPROXY", "")
	t.Setenv("GONOSUMDB", "")
	t.Setenv("GOFLAGS", "-modcacherw")
	t.Setenv("GOMODCACHE", filepath.Join(root, "modcache"))
	t.Setenv("GOWORK", "off")
	t.Setenv("GOTOOLCHAIN", "local")

	f.Git(root, "init", "-q", "--bare", f.Origin)
	f.Git(root, "init", "-q", f.Work)
	f.Git(f.Work, "remote", "add", "origin", "https://"+LibPath)
	return f
}

// Must fails t on err.
func Must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func (f *Fixture) Git(dir string, args ...string) string {
	f.t.Helper()
	cmd := exec.Command("git", args...)
	cmd.Dir = dir
	out, err := cmd.CombinedOutput()
	if err != nil {
		f.t.Fatalf("git %s: %v\n%s", strings.Join(args, " "), err, out)
	}
	return strings.TrimSpace(string(out))
}

func (f *Fixture) Go(dir string, args ...string) {
	f.t.Helper()
	cmd := exec.Command("go", args...)
	cmd.Dir = dir
	if out, err := cmd.CombinedOutput(); err != nil {
		f.t.Fatalf("go %s: %v\n%s", strings.Join(args, " "), err, out)
	}
}

// Write writes files (relative path → content) under dir.
func (f *Fixture) Write(dir string, files map[string]string) {
	f.t.Helper()
	for rel, body := range files {
		p := filepath.Join(dir, filepath.FromSlash(rel))
		Must(f.t, os.MkdirAll(filepath.Dir(p), 0o755))
		Must(f.t, os.WriteFile(p, []byte(body), 0o644))
	}
}

func (f *Fixture) Commit(msg string) {
	f.t.Helper()
	f.Git(f.Work, "add", "-A")
	f.Git(f.Work, "commit", "-q", "-m", msg)
}

func (f *Fixture) Tag(tag string) {
	f.t.Helper()
	f.Git(f.Work, "tag", tag)
}

func (f *Fixture) Push(refs ...string) {
	f.t.Helper()
	f.Git(f.Work, append([]string{"push", "-q", "origin", "main"}, refs...)...)
}

// Publish puts path@version on the file proxy: .info, .mod, .zip and the
// list, which is everything the go command reads from a GOPROXY.
func (f *Fixture) Publish(path, version string, files map[string]string) {
	f.t.Helper()
	escaped, err := module.EscapePath(path)
	Must(f.t, err)
	dir := filepath.Join(f.Proxy, filepath.FromSlash(escaped), "@v")
	Must(f.t, os.MkdirAll(dir, 0o755))

	src := f.t.TempDir()
	gomod := "module " + path + "\n\ngo 1.21\n"
	f.Write(src, map[string]string{"go.mod": gomod})
	f.Write(src, files)
	zf, err := os.Create(filepath.Join(dir, version+".zip"))
	Must(f.t, err)
	Must(f.t, modzip.CreateFromDir(zf, module.Version{Path: path, Version: version}, src))
	Must(f.t, zf.Close())
	Must(f.t, os.WriteFile(filepath.Join(dir, version+".mod"), []byte(gomod), 0o644))
	Must(f.t, os.WriteFile(filepath.Join(dir, version+".info"),
		[]byte(fmt.Sprintf(`{"Version":%q,"Time":"2026-01-01T00:00:00Z"}`, version)), 0o644))
	lf, err := os.OpenFile(filepath.Join(dir, "list"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	Must(f.t, err)
	_, err = lf.WriteString(version + "\n")
	Must(f.t, err)
	Must(f.t, lf.Close())
}

// LibModule writes a root module at LibPath with one exported function, an
// internal package and a passing test.
func (f *Fixture) LibModule() {
	f.t.Helper()
	f.Write(f.Work, map[string]string{
		"go.mod":           "module " + LibPath + "\n\ngo 1.21\n",
		"lib.go":           "package lib\n\nfunc A() {}\n",
		"lib_test.go":      "package lib\n\nimport \"testing\"\n\nfunc TestA(t *testing.T) { A() }\n",
		"internal/x/x.go":  "package x\n\nfunc Old() {}\n",
		"cmd/tool/main.go": "package main\n\nfunc Exported() {}\n\nfunc main() {}\n",
	})
}
