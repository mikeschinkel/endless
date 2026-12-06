package hookcmd

import (
	"encoding/json"
	"strings"
	"testing"
)

func withRootState(t *testing.T, current, def string, off bool) {
	t.Helper()
	oldRoot, oldOff := projectRootFn, rootOffDefaultFn
	t.Cleanup(func() { projectRootFn, rootOffDefaultFn = oldRoot, oldOff })
	projectRootFn = func(int64) (string, error) { return "/p/root", nil }
	rootOffDefaultFn = func(string) (string, string, bool, error) { return current, def, off, nil }
}

func rootGateBash(cmd, cwd string) claudePayload {
	in, _ := json.Marshal(map[string]string{"command": cmd})
	return claudePayload{ToolName: "Bash", ToolInput: in, CWD: cwd}
}

func TestRootGateAllowsOnDefault(t *testing.T) {
	withRootState(t, "", "", false)
	if e := rootOffDefaultRefusal(1, rootGateBash("ls", "/p/root")); e != nil {
		t.Fatalf("on default: blocked: %v", e)
	}
}

func TestRootGateBlocksEveryToolOffDefault(t *testing.T) {
	withRootState(t, "feature", "main", true)
	for _, p := range []claudePayload{
		rootGateBash("ls", "/p/root"),
		{ToolName: "Read", ToolInput: json.RawMessage(`{"file_path":"/p/root/x"}`), CWD: "/p/root"},
		rootGateBash("git switch main", "/elsewhere"),
		rootGateBash("git -C /other switch main", "/p/root"),
		rootGateBash("git switch feature2", "/p/root"),
		rootGateBash("git switch main && rm -rf x", "/p/root"),
		rootGateBash("git --work-tree=/x switch main", "/p/root"),
	} {
		e := rootOffDefaultRefusal(1, p)
		if e == nil {
			t.Fatalf("%s %s: not blocked", p.ToolName, p.ToolInput)
		}
		if !strings.Contains(e.Error(), "is on feature, not its default branch main") {
			t.Fatalf("message: %v", e)
		}
	}
}

func TestRootGateLetsTheSwitchBackThrough(t *testing.T) {
	withRootState(t, "feature", "main", true)
	for _, p := range []claudePayload{
		rootGateBash("git switch main", "/p/root"),
		rootGateBash("git checkout main", "/p/root"),
		rootGateBash("git -C /p/root switch main", "/p/root/.endless/worktrees/e-1"),
		rootGateBash("cd /p/root && git switch main", "/somewhere"),
	} {
		if e := rootOffDefaultRefusal(1, p); e != nil {
			t.Fatalf("%s: blocked: %v", p.ToolInput, e)
		}
	}
}

func TestRootGateNamesDetachedHead(t *testing.T) {
	withRootState(t, "", "main", true)
	e := rootOffDefaultRefusal(1, rootGateBash("ls", "/p/root"))
	if e == nil || !strings.Contains(e.Error(), "a detached HEAD") {
		t.Fatalf("got %v", e)
	}
}
