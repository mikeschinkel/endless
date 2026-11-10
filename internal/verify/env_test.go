package verify_test

import (
	"errors"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/verify"
	"github.com/mikeschinkel/go-dt"
)

// A task manifest's [env] table decodes to Manifest.Env, wherever the table
// header sits relative to the [[check]] blocks.
func TestParseManifest_Env(t *testing.T) {
	m, err := verify.ParseManifest([]byte(minimalManifest + `
[env]
GOPROXY   = "file://$HOME/proxy,https://proxy.golang.org"
GONOSUMDB = "example.com/*"
`))
	if err != nil {
		t.Fatalf("ParseManifest: %v", err)
	}
	want := map[string]string{
		"GOPROXY":   "file://$HOME/proxy,https://proxy.golang.org",
		"GONOSUMDB": "example.com/*",
	}
	if !reflect.DeepEqual(m.Env, want) {
		t.Errorf("Env = %v, want %v", m.Env, want)
	}
}

// The project-level config accepts env too.
func TestParseProjectConfig_Env(t *testing.T) {
	pc, err := verify.ParseProjectConfig([]byte("schema = 1\n[env]\nGOFLAGS = \"-mod=mod\"\n"))
	if err != nil {
		t.Fatalf("ParseProjectConfig: %v", err)
	}
	if pc.Env["GOFLAGS"] != "-mod=mod" {
		t.Errorf("Env = %v, want GOFLAGS=-mod=mod", pc.Env)
	}
}

// The project's table sits beneath the task's: a key only the project sets is
// inherited, a key both set takes the task's value, and neither input's map is
// written to.
func TestMerge_EnvTaskWins(t *testing.T) {
	pc := &verify.ProjectConfig{Schema: 1, Env: map[string]string{"A": "project", "B": "project"}}
	task := taskManifest()
	task.Env = map[string]string{"B": "task", "C": "task"}

	eff := verify.Merge(pc, task)
	want := map[string]string{"A": "project", "B": "task", "C": "task"}
	if !reflect.DeepEqual(eff.Env, want) {
		t.Errorf("Env = %v, want %v", eff.Env, want)
	}
	if len(pc.Env) != 2 || len(task.Env) != 2 || task.Env["B"] != "task" {
		t.Errorf("Merge mutated an input: project %v, task %v", pc.Env, task.Env)
	}
}

// Every key the runner owns is refused, in either file, by a sentinel naming
// why and metadata naming the key.
func TestParse_EnvRefusesRunnerKeys(t *testing.T) {
	for _, tc := range []struct {
		key  string
		want error
	}{
		{"HOME", verify.ErrEnvKeyIsolated},
		{"XDG_CONFIG_HOME", verify.ErrEnvKeyIsolated},
		{"ENDLESS_SESSION_ID", verify.ErrEnvKeyReserved},
		{"ENDLESS_VERIFY_DIR", verify.ErrEnvKeyReserved},
	} {
		t.Run(tc.key, func(t *testing.T) {
			table := "\n[env]\n" + tc.key + " = \"x\"\n"

			_, err := verify.ParseManifest([]byte(minimalManifest + table))
			if !errors.Is(err, tc.want) || !errors.Is(err, verify.ErrInvalidManifest) {
				t.Errorf("task manifest: err = %v, want %v under ErrInvalidManifest", err, tc.want)
			}
			if err != nil && !strings.Contains(err.Error(), tc.key) {
				t.Errorf("task manifest: error does not name %s: %v", tc.key, err)
			}

			_, err = verify.ParseProjectConfig([]byte("schema = 1\n" + table))
			if !errors.Is(err, tc.want) || !errors.Is(err, verify.ErrInvalidProjectConfig) {
				t.Errorf("project config: err = %v, want %v under ErrInvalidProjectConfig", err, tc.want)
			}
		})
	}
}

// Loading a suite whose env names a runner-owned key fails with an error naming
// both the key and the file it came from.
func TestLoadSuite_EnvRefusalNamesKeyAndFile(t *testing.T) {
	root := t.TempDir()
	dir := filepath.Join(root, ".endless", "tasks", "e-1234")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "verify.toml"), []byte(minimalManifest+"\n[env]\nHOME = \"/tmp\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	_, _, err := verify.LoadSuite(dt.DirPath(root), "E-1234")
	if !errors.Is(err, verify.ErrEnvKeyIsolated) {
		t.Fatalf("LoadSuite err = %v, want ErrEnvKeyIsolated", err)
	}
	for _, want := range []string{"HOME", filepath.Join("e-1234", "verify.toml")} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error lacks %q: %v", want, err)
		}
	}

	// The same key in the project-level file names that file instead.
	if err := os.WriteFile(filepath.Join(dir, "verify.toml"), []byte(minimalManifest), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, ".endless", "verify.toml"), []byte("schema = 1\n[env]\nENDLESS_X = \"1\"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	_, _, err = verify.LoadSuite(dt.DirPath(root), "E-1234")
	if !errors.Is(err, verify.ErrEnvKeyReserved) {
		t.Fatalf("LoadSuite err = %v, want ErrEnvKeyReserved", err)
	}
	for _, want := range []string{"ENDLESS_X", filepath.Join(".endless", "verify.toml")} {
		if !strings.Contains(err.Error(), want) {
			t.Errorf("error lacks %q: %v", want, err)
		}
	}
}
