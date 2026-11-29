package sessionquerycmd

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

// TestMirrorMatch_BinaryReportsEachPath pins the JSON contract worktree land's
// _mirror_verdicts parses (E-2703): one {path, verdict} per argument, in order.
func TestMirrorMatch_BinaryReportsEachPath(t *testing.T) {
	cfgDir := t.TempDir()
	seedTaskDB(t, cfgDir, 42, "THE PLAN\n")
	root := t.TempDir()
	for rel, text := range map[string]string{
		".endless/tasks/e-42/plan.md":     "THE PLAN\n",
		".endless/tasks/e-42/outcome.md":  "hand written\n",
		".endless/tasks/e-42/verify.toml": "x\n",
	} {
		abs := filepath.Join(root, rel)
		if err := os.MkdirAll(filepath.Dir(abs), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(abs, []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}

	out, err := exec.Command(endlessGoBin(t), "--db-dir", cfgDir,
		"session-query", "mirror-match", "--root", root, "--",
		".endless/tasks/e-42/plan.md",
		".endless/tasks/e-42/outcome.md",
		".endless/tasks/e-42/verify.toml",
	).Output()
	if err != nil {
		t.Fatalf("binary exec failed: %v\nout: %s", err, out)
	}
	var got []struct {
		Path    string `json:"path"`
		Verdict string `json:"verdict"`
	}
	if err = json.Unmarshal(out, &got); err != nil {
		t.Fatalf("stdout is not JSON: %v\n%s", err, out)
	}
	want := []string{"match", "differs", "other"}
	if len(got) != len(want) {
		t.Fatalf("got %d rows, want %d: %s", len(got), len(want), out)
	}
	for i, w := range want {
		if got[i].Verdict != w {
			t.Errorf("row %d (%s) verdict = %q, want %q", i, got[i].Path, got[i].Verdict, w)
		}
	}
}
