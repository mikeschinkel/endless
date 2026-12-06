package verify_test

import (
	"reflect"
	"testing"

	"github.com/mikeschinkel/endless/internal/verify"
)

// taskManifest builds a per-task Manifest for merge tests.
func taskManifest() *verify.Manifest {
	return &verify.Manifest{
		Schema: 1,
		Task:   "E-1234",
		Checks: []verify.Check{
			{Runner: "gotest", Tests: []string{"TestFoo"}},
		},
	}
}

func TestMerge_NilProjectIsIdentity(t *testing.T) {
	task := taskManifest()
	task.Setup = verify.ShSteps("task-step")
	eff := verify.Merge(nil, task)
	if !reflect.DeepEqual(eff.Setup.For(verify.ShellSh), []string{"task-step"}) {
		t.Errorf("Setup = %v, want [task-step]", eff.Setup.For(verify.ShellSh))
	}
	if eff.Task != task.Task || !reflect.DeepEqual(eff.Checks, task.Checks) {
		t.Errorf("identity merge changed a per-task field: %+v", eff)
	}
}

func TestMerge_SetupProjectFirstThenTask(t *testing.T) {
	pc := &verify.ProjectConfig{Schema: 1, Setup: verify.ShSteps("just build", "schema-init")}
	task := taskManifest()
	task.Setup = verify.ShSteps("task-setup")

	eff := verify.Merge(pc, task)
	want := []string{"just build", "schema-init", "task-setup"}
	if !reflect.DeepEqual(eff.Setup.For(verify.ShellSh), want) {
		t.Errorf("Setup = %v, want %v", eff.Setup.For(verify.ShellSh), want)
	}
}

func TestMerge_TeardownProjectFirstThenTask(t *testing.T) {
	pc := &verify.ProjectConfig{Schema: 1, Teardown: verify.ShSteps("stop-shared")}
	task := taskManifest()
	task.Teardown = verify.ShSteps("stop-task")

	eff := verify.Merge(pc, task)
	want := []string{"stop-shared", "stop-task"}
	if !reflect.DeepEqual(eff.Teardown.For(verify.ShellSh), want) {
		t.Errorf("Teardown = %v, want %v", eff.Teardown.For(verify.ShellSh), want)
	}
}

func TestMerge_SeedProjectFirstThenTask(t *testing.T) {
	pc := &verify.ProjectConfig{Schema: 1, Seed: []string{"fixtures/shared.json"}}
	task := taskManifest()
	task.Seed = []string{"fixtures/task.json"}

	eff := verify.Merge(pc, task)
	want := []string{"fixtures/shared.json", "fixtures/task.json"}
	if !reflect.DeepEqual(eff.Seed, want) {
		t.Errorf("Seed = %v, want %v", eff.Seed, want)
	}
}

func TestMerge_NeedsDefaultVsExplicitEmptyOverride(t *testing.T) {
	pc := &verify.ProjectConfig{Schema: 1, Needs: []string{"docker"}}

	// Task omits needs (nil) -> inherit project default.
	bare := taskManifest()
	bare.Needs = nil
	if eff := verify.Merge(pc, bare); !reflect.DeepEqual(eff.Needs, []string{"docker"}) {
		t.Errorf("Needs = %v, want inherited [docker]", eff.Needs)
	}

	// Task sets needs = [] (explicit empty) -> override default down to none.
	override := taskManifest()
	override.Needs = []string{}
	eff := verify.Merge(pc, override)
	if eff.Needs == nil || len(eff.Needs) != 0 {
		t.Errorf("Needs = %v, want explicit empty (override), not inherited default", eff.Needs)
	}

	// Task sets its own needs -> task wins.
	own := taskManifest()
	own.Needs = []string{"postgres"}
	if eff := verify.Merge(pc, own); !reflect.DeepEqual(eff.Needs, []string{"postgres"}) {
		t.Errorf("Needs = %v, want task value [postgres]", eff.Needs)
	}
}

// Merge must not mutate either input slice.
func TestMerge_DoesNotMutateInputs(t *testing.T) {
	pc := &verify.ProjectConfig{Schema: 1, Setup: verify.ShSteps("a"), Seed: []string{"s"}}
	task := taskManifest()
	task.Setup = verify.ShSteps("b")
	task.Seed = []string{"t"}

	_ = verify.Merge(pc, task)

	if !reflect.DeepEqual(pc.Setup.For(verify.ShellSh), []string{"a"}) || !reflect.DeepEqual(pc.Seed, []string{"s"}) {
		t.Errorf("project config mutated: setup=%v seed=%v", pc.Setup.For(verify.ShellSh), pc.Seed)
	}
	if !reflect.DeepEqual(task.Setup.For(verify.ShellSh), []string{"b"}) || !reflect.DeepEqual(task.Seed, []string{"t"}) {
		t.Errorf("task manifest mutated: setup=%v seed=%v", task.Setup.For(verify.ShellSh), task.Seed)
	}
}
