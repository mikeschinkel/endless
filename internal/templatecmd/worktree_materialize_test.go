package templatecmd

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

// E-2684: a render run from a task worktree gives the PROJECT its copy of the
// template — committed on the default branch — and leaves the task branch
// alone, while rendering from the worktree's own templates.

// worktreeFixture is a consumer project on `main` with one linked worktree on
// task/1. Returns the main checkout and the worktree.
func worktreeFixture(t *testing.T) (mainRoot, wt string) {
	t.Helper()
	base := t.TempDir()
	mainRoot = filepath.Join(base, "proj")
	wt = filepath.Join(base, "wt")
	if err := os.MkdirAll(filepath.Join(mainRoot, ".endless"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(mainRoot, ".endless", "config.json"), []byte("{}\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{
		{"init", "-q", "-b", "main"},
		{"config", "user.email", "test@example.com"},
		{"config", "user.name", "Test"},
		{"config", "commit.gpgsign", "false"},
		{"add", "-A"},
		{"commit", "-q", "-m", "root"},
		{"worktree", "add", "-q", "-b", "task/1", wt},
	} {
		cmd := exec.Command("git", append([]string{"-C", mainRoot}, args...)...)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	return mainRoot, wt
}

const todoTemplateRel = ".endless/templates/handoff/todo.md.tmpl"

func TestRender_FromWorktree_CommitsTemplateOnDefaultBranchOnly(t *testing.T) {
	mainRoot, wt := worktreeFixture(t)
	taskTip := gitOut(t, mainRoot, "rev-parse", "task/1")
	mainTip := gitOut(t, mainRoot, "rev-parse", "main")

	out, errOut, err := runRenderInProject(t, wt, "handoff/todo", fullHandoffVars())
	if err != nil {
		t.Fatalf("render: %v\nstderr: %s", err, errOut)
	}
	if !strings.Contains(out, "E-9999") {
		t.Errorf("expected rendered output; got:\n%s", out)
	}
	if got := gitOut(t, mainRoot, "rev-parse", "task/1"); got != taskTip {
		t.Errorf("task/1 got a commit: %s", gitOut(t, mainRoot, "log", "--format=%s", taskTip+"..task/1"))
	}
	if got := gitOut(t, mainRoot, "rev-parse", "main~1"); got != mainTip {
		t.Fatalf("main did not get exactly one new commit")
	}
	if files := gitOut(t, mainRoot, "show", "--name-only", "--format=", "main"); files != todoTemplateRel {
		t.Errorf("main's commit carries %q, want %q", files, todoTemplateRel)
	}
	if _, err := os.Stat(filepath.Join(wt, todoTemplateRel)); err == nil {
		t.Error("the template was written into the worktree")
	}
	if status := gitOut(t, wt, "status", "--porcelain"); status != "" {
		t.Errorf("worktree dirtied:\n%s", status)
	}
	if status := gitOut(t, mainRoot, "status", "--porcelain"); status != "" {
		t.Errorf("main checkout left dirty:\n%s", status)
	}
}

func TestRender_FromWorktree_RendersTheWorktreesOwnTemplate(t *testing.T) {
	mainRoot, wt := worktreeFixture(t)
	custom := filepath.Join(wt, todoTemplateRel)
	if err := os.MkdirAll(filepath.Dir(custom), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(custom, []byte("WORKTREE COPY {{.title}}\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	out, errOut, err := runRenderInProject(t, wt, "handoff/todo", fullHandoffVars())
	if err != nil {
		t.Fatalf("render: %v\nstderr: %s", err, errOut)
	}
	if !strings.HasPrefix(out, "WORKTREE COPY") {
		t.Errorf("rendered %q, want the worktree's own template", out)
	}
	// The project still gets its committed copy of the embedded template.
	if got := gitOut(t, mainRoot, "show", "main:"+todoTemplateRel); strings.Contains(got, "WORKTREE COPY") {
		t.Error("the worktree's edit was committed to main")
	}
}
