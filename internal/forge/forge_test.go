package forge_test

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/mikeschinkel/endless/internal/forge"
)

// fakeGH installs a gh stand-in that answers from a case on its arguments.
func fakeGH(t *testing.T, script string) {
	t.Helper()
	dir := t.TempDir()
	path := filepath.Join(dir, "gh")
	body := "#!/bin/sh\ncase \"$*\" in\n" + script + "\n*) echo \"unexpected: $*\" >&2; exit 1;;\nesac\n"
	if err := os.WriteFile(path, []byte(body), 0o755); err != nil {
		t.Fatal(err)
	}
	old, oldCache := forge.GH, forge.CachePath
	forge.GH = path
	cache := filepath.Join(dir, "forge.json")
	forge.CachePath = func() string { return cache }
	t.Cleanup(func() { forge.GH, forge.CachePath = old, oldCache })
}

func TestViewPR(t *testing.T) {
	fakeGH(t, `"pr view https://github.com/acme/widgets/pull/7 --json url,number,state,reviewDecision,reviewRequests,comments,author")
  echo '{"url":"https://github.com/acme/widgets/pull/7","number":7,"state":"CLOSED","reviewDecision":"CHANGES_REQUESTED","reviewRequests":[{"login":"alice"},{"name":"core-team"}],"author":{"login":"me"},"comments":[{"author":{"login":"bob"},"body":"Superseded by #9."},{"author":{"login":"me"},"body":"ok"}]}';;`)
	pr, err := forge.ViewPR("https://github.com/acme/widgets/pull/7")
	if err != nil {
		t.Fatal(err)
	}
	if !pr.Closed() || pr.Merged() || !pr.ChangesRequested() || pr.Repo != "acme/widgets" {
		t.Errorf("pr = %+v", pr)
	}
	if pr.WaitingOn() != "alice,core-team" {
		t.Errorf("WaitingOn = %q", pr.WaitingOn())
	}
	if pr.Closing != "Superseded by #9." {
		t.Errorf("Closing = %q, want the last non-author comment", pr.Closing)
	}
	if (forge.PR{}).WaitingOn() != forge.MaintainersRole {
		t.Error("a PR with no reviewers does not wait on maintainers")
	}
}

func TestWaitsOn(t *testing.T) {
	fakeGH(t, `"api user --jq .login") echo me;;
"api repos/acme/widgets --jq .permissions.push") echo true;;
"api repos/other/thing --jq .permissions.push") echo false;;`)
	cases := []struct {
		waiting, url string
		viewer       bool
		label        string
	}{
		{"alice,me", "https://github.com/acme/widgets/pull/1", true, "you"},
		{"alice", "https://github.com/acme/widgets/pull/1", false, "alice"},
		{"maintainers", "https://github.com/acme/widgets/pull/1", true, "you"},
		{"maintainers", "https://github.com/other/thing/pull/2", false, "maintainers of other/thing"},
		{"", "", false, "someone outside Endless"},
	}
	for _, c := range cases {
		got := forge.WaitsOn(c.waiting, c.url)
		if got.Viewer != c.viewer || got.Label != c.label {
			t.Errorf("WaitsOn(%q, %q) = %+v, want viewer=%t label=%q", c.waiting, c.url, got, c.viewer, c.label)
		}
	}
}

// TestLoginIsCached: a second ask is answered from the cache, not gh.
func TestLoginIsCached(t *testing.T) {
	fakeGH(t, `"api user --jq .login") echo me;;`)
	if l, err := forge.Login(); err != nil || l != "me" {
		t.Fatalf("Login = %q, %v", l, err)
	}
	forge.GH = "/nonexistent/gh"
	if l, err := forge.Login(); err != nil || l != "me" {
		t.Errorf("cached Login = %q, %v", l, err)
	}
}

func TestNoForge(t *testing.T) {
	old := forge.GH
	forge.GH = "/nonexistent/gh"
	defer func() { forge.GH = old }()
	if _, err := forge.ViewPR("https://github.com/a/b/pull/1"); err != forge.ErrNoForge {
		t.Errorf("err = %v, want ErrNoForge", err)
	}
}
