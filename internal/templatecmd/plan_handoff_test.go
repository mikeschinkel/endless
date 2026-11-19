package templatecmd

import (
	"strings"
	"testing"
)

// TestPlanHandoff (E-2664) pins what a plan task's session is told: plan with
// the user in the chat, read the planning guide, attach the plan with a
// proposed do type, and wait for approval's handoff — never set a status.
func TestPlanHandoff(t *testing.T) {
	root := projectFixture(t)
	vars := strings.Replace(handoffVarsForType("plan"), `"bg": false`, `"bg": false, "becomes": "bugfix"`, 1)
	out, errOut, err := runRenderInProject(t, root, "handoff/plan", vars)
	if err != nil {
		t.Fatalf("render: %v\nstderr: %s", err, errOut)
	}
	for _, want := range []string{
		"to **plan** this task",
		"endless guide tasks/planning",
		"in this chat",
		"Decided without asking",
		"--becomes <todo|bugfix>",
		"The filer proposed `bugfix`",
		"endless task approve E-9999",
		"Do not claim the task",
	} {
		if !strings.Contains(out, want) {
			t.Errorf("plan handoff lacks %q:\n%s", want, out)
		}
	}
	if statusFlag.MatchString(out) {
		t.Errorf("plan handoff tells the session to set a status:\n%s", out)
	}

	out, _, err = runRenderInProject(t, root, "handoff/plan", handoffVarsForType("plan"))
	if err != nil {
		t.Fatalf("render without becomes: %v", err)
	}
	if strings.Contains(out, "The filer proposed") {
		t.Errorf("plan handoff names a proposal nobody made:\n%s", out)
	}
}
