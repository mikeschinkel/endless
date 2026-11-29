package templatecmd

import (
	"strings"
	"testing"
)

// withReleases sets the `releases` variable on handoffVarsForType's JSON.
func withReleases(vars string, on bool) string {
	v := "false"
	if on {
		v = "true"
	}
	return strings.Replace(vars, `"bg": false`, `"bg": false, "releases": `+v, 1)
}

// TestRender_ReleaseHandoff is E-2687's release template: it explains
// ships_in and freezing, needs no verify suite, and does not name
// `endless project release`, which E-2689 adds with the command.
func TestRender_ReleaseHandoff(t *testing.T) {
	for _, tmpl := range []string{"handoff/release", "handoff/claim"} {
		root := projectFixture(t)
		out, errOut, err := runRenderInProject(t, root, tmpl, handoffVarsForType("release"))
		if err != nil {
			t.Fatalf("%s: render: %v\nstderr: %s", tmpl, err, errOut)
		}
		if !strings.Contains(out, "A release task needs no verify suite") {
			t.Errorf("%s: missing the no-suite close\n%s", tmpl, out)
		}
		if strings.Contains(out, "Hand me exactly ONE command to verify this") {
			t.Errorf("%s: demands a verify suite\n%s", tmpl, out)
		}
		if strings.Contains(out, "project release") {
			t.Errorf("%s: names `endless project release`\n%s", tmpl, out)
		}
	}
	root := projectFixture(t)
	out, _, err := runRenderInProject(t, root, "handoff/release", handoffVarsForType("release"))
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"ships_in", "Excludes E-NNNN", "froze when it was claimed"} {
		if !strings.Contains(out, want) {
			t.Errorf("release handoff missing %q", want)
		}
	}
}

// TestRender_ContributingHandoffs_ReleasesGated: the todo, bugfix and claim
// handoffs describe releases only when `releases` is on.
func TestRender_ContributingHandoffs_ReleasesGated(t *testing.T) {
	const marker = "This project releases."
	cases := []struct{ tmpl, typ string }{
		{"handoff/todo", "todo"}, {"handoff/bugfix", "bugfix"}, {"handoff/claim", "todo"},
	}
	for _, c := range cases {
		for _, on := range []bool{true, false} {
			root := projectFixture(t)
			out, errOut, err := runRenderInProject(t, root, c.tmpl, withReleases(handoffVarsForType(c.typ), on))
			if err != nil {
				t.Fatalf("%s: render: %v\nstderr: %s", c.tmpl, err, errOut)
			}
			if got := strings.Contains(out, marker); got != on {
				t.Errorf("%s releases=%t: release text present=%t\n%s", c.tmpl, on, got, out)
			}
			if on {
				for _, want := range []string{"--release E-NNNN", "--no-release", "Ships in:", "frozen"} {
					if !strings.Contains(out, want) {
						t.Errorf("%s: missing %q", c.tmpl, want)
					}
				}
			}
		}
	}
}
