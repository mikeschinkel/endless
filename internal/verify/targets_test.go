package verify_test

import (
	"errors"
	"reflect"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/verify"
)

// setup and teardown take either the original list (meaning sh) or a table
// keyed by shell, and an existing suite parses unchanged (E-2756).
func TestSteps_BothFormsDecode(t *testing.T) {
	m, err := verify.ParseManifest([]byte(`
schema   = 1
task     = "E-1"
setup    = ["just build"]
teardown = { sh = ["rm -f x"], powershell = ["Remove-Item x"] }

[[check]]
sh         = "true"
powershell = "$true"
`))
	if err != nil {
		t.Fatalf("ParseManifest: %v", err)
	}
	if got := m.Setup.For(verify.ShellSh); !reflect.DeepEqual(got, []string{"just build"}) {
		t.Errorf("setup sh = %v", got)
	}
	if got := m.Setup.For(verify.ShellPowerShell); got != nil {
		t.Errorf("setup powershell = %v, want none", got)
	}
	if got := m.Teardown.For(verify.ShellPowerShell); !reflect.DeepEqual(got, []string{"Remove-Item x"}) {
		t.Errorf("teardown powershell = %v", got)
	}
}

func TestSteps_RefusesAnUnknownShellAndABadShape(t *testing.T) {
	for name, doc := range map[string]string{
		"unknown shell": `setup = { cmd = ["dir"] }`,
		"not a list":    `setup = { sh = "true" }`,
		"not strings":   `setup = [1, 2]`,
	} {
		_, err := verify.ParseManifest([]byte("schema = 1\ntask = \"E-1\"\n" + doc + "\n[[check]]\nsh = \"true\"\n"))
		if err == nil {
			t.Errorf("%s: parsed, want a refusal", name)
		}
	}
}

func TestMerge_StepsByShellAndTargets(t *testing.T) {
	pc := &verify.ProjectConfig{
		Schema:  1,
		Setup:   verify.Steps{verify.ShellSh: {"p-sh"}, verify.ShellPowerShell: {"p-ps"}},
		Targets: []string{"local", "windows"},
	}
	task := &verify.Manifest{Schema: 1, Task: "E-1", Setup: verify.ShSteps("t-sh")}

	eff := verify.Merge(pc, task)
	if got := eff.Setup.For(verify.ShellSh); !reflect.DeepEqual(got, []string{"p-sh", "t-sh"}) {
		t.Errorf("setup sh = %v, want project first", got)
	}
	if got := eff.Setup.For(verify.ShellPowerShell); !reflect.DeepEqual(got, []string{"p-ps"}) {
		t.Errorf("setup powershell = %v", got)
	}
	if got := eff.EffectiveTargets(); !reflect.DeepEqual(got, []string{"local", "windows"}) {
		t.Errorf("inherited targets = %v", got)
	}

	task.Targets = []string{"windows"}
	if got := verify.Merge(pc, task).EffectiveTargets(); !reflect.DeepEqual(got, []string{"windows"}) {
		t.Errorf("a task's targets replace the project's: got %v", got)
	}
	if got := verify.Merge(nil, &verify.Manifest{}).EffectiveTargets(); !reflect.DeepEqual(got, []string{"local"}) {
		t.Errorf("no targets anywhere = %v, want [local]", got)
	}
}

func TestValidateTargets(t *testing.T) {
	for _, tc := range []struct {
		targets []string
		want    error
	}{
		{nil, nil},
		{[]string{"local", "windows-2025", "linux_arm"}, nil},
		{[]string{}, verify.ErrNoTargets},
		{[]string{"Windows"}, verify.ErrMalformedTarget},
		{[]string{"a b"}, verify.ErrMalformedTarget},
		{[]string{"win", "win"}, verify.ErrDuplicateTarget},
	} {
		err := verify.ValidateTargets(tc.targets)
		if (tc.want == nil) != (err == nil) || (tc.want != nil && !errors.Is(err, tc.want)) {
			t.Errorf("ValidateTargets(%v) = %v, want %v", tc.targets, err, tc.want)
		}
	}
}

// A check has a form for a shell when it is written for it, or when it is a
// structured runner selection its driver renders for any shell. A literal
// command is sh syntax.
func TestHasForm(t *testing.T) {
	for name, tc := range map[string]struct {
		c      verify.Check
		sh, ps bool
	}{
		"sh only":           {verify.Check{Sh: "true"}, true, false},
		"powershell only":   {verify.Check{PowerShell: "$true"}, false, true},
		"both":              {verify.Check{Sh: "true", PowerShell: "$true"}, true, true},
		"gotest selection":  {verify.Check{Runner: "gotest", Paths: []string{"./..."}}, true, true},
		"gotest command":    {verify.Check{Runner: "gotest", Command: "go test -json ./..."}, true, false},
		"generic command":   {verify.Check{Runner: "bats", Command: "bats t"}, true, false},
		"pytest structured": {verify.Check{Runner: "pytest/uv", Paths: []string{"tests"}}, true, true},
	} {
		if got := tc.c.HasForm(verify.ShellSh); got != tc.sh {
			t.Errorf("%s: HasForm(sh) = %v, want %v", name, got, tc.sh)
		}
		if got := tc.c.HasForm(verify.ShellPowerShell); got != tc.ps {
			t.Errorf("%s: HasForm(powershell) = %v, want %v", name, got, tc.ps)
		}
	}
}

func TestMissingForms(t *testing.T) {
	m := &verify.Manifest{
		Checks: []verify.Check{
			{Name: "portable", Runner: "gotest", Paths: []string{"./..."}},
			{Name: "posix", Sh: "true"},
		},
		Setup: verify.ShSteps("just build"),
	}
	if got := m.MissingForms(verify.ShellSh); got != nil {
		t.Errorf("sh: missing %v, want none", got)
	}
	got := strings.Join(m.MissingForms(verify.ShellPowerShell), "; ")
	if got != "check 2 (posix); setup" {
		t.Errorf("powershell: missing %q", got)
	}
}

func TestShell_Quote(t *testing.T) {
	if got := verify.ShellSh.Quote("it's"); got != `'it'\''s'` {
		t.Errorf("sh quote = %s", got)
	}
	if got := verify.ShellPowerShell.Quote("it's"); got != `'it''s'` {
		t.Errorf("powershell quote = %s", got)
	}
	if got := verify.ShellPowerShell.Command([]string{"uv", "run"}); got != `& 'uv' 'run'` {
		t.Errorf("powershell command = %s", got)
	}
}

// The powershell key, targets and a shell-keyed project setup are accepted
// keys, not "unknown keys".
func TestParseProjectConfig_TargetsAndShellSteps(t *testing.T) {
	pc, err := verify.ParseProjectConfig([]byte(`
schema  = 1
targets = ["local", "windows"]
setup   = { powershell = ["go version"] }
`))
	if err != nil {
		t.Fatalf("ParseProjectConfig: %v", err)
	}
	if !reflect.DeepEqual(pc.Targets, []string{"local", "windows"}) {
		t.Errorf("targets = %v", pc.Targets)
	}
	if _, err = verify.ParseProjectConfig([]byte("schema = 1\ntargets = [\"Bad\"]\n")); err == nil {
		t.Error("a malformed target parsed")
	}
}

// captureExecutor records the command a driver builds for its shell, and
// answers with a stream the driver can normalize.
type captureExecutor struct {
	shell  verify.Shell
	cmd    string
	stdout string
}

func (c *captureExecutor) Shell() verify.Shell { return c.shell }
func (c *captureExecutor) Exec(cmd, _ string) ([]byte, []byte, int, error) {
	c.cmd = cmd
	return []byte(c.stdout), nil, 0, nil
}
func (c *captureExecutor) ReportFile(name string) string { return `C:\r\` + name }
func (c *captureExecutor) ReadReport(string) ([]byte, error) {
	return []byte(`{"created": 1, "duration": 0.1, "tests": []}`), nil
}
func (c *captureExecutor) PytestLauncher(string, string) ([]string, error) {
	return []string{"uv", "run", "--no-sync", "pytest"}, nil
}

// Each driver renders its command for the executor's shell: a gotest
// selection is the same text in both, and a pytest argv is quoted and called
// with PowerShell's call operator.
func TestDrivers_RenderForPowerShell(t *testing.T) {
	x := &captureExecutor{shell: verify.ShellPowerShell}
	d, _ := verify.LookupDriver("gotest")
	_, _ = d.Run(verify.Check{Runner: "gotest", Tests: []string{"TestA"}, Paths: []string{"./..."}}, x, "r.json")
	if x.cmd != "go test -json -run '^(TestA)$' ./..." {
		t.Errorf("gotest for powershell = %q", x.cmd)
	}

	d, _ = verify.LookupDriver("pytest/uv")
	if _, err := d.Run(verify.Check{Runner: "pytest/uv", Paths: []string{"tests"}}, x, "check-0.json"); err != nil {
		t.Fatalf("pytest Run: %v", err)
	}
	want := `& 'uv' 'run' '--no-sync' 'pytest' 'tests' '--json-report' '--json-report-file=C:\r\check-0.json'`
	if x.cmd != want {
		t.Errorf("pytest for powershell = %q, want %q", x.cmd, want)
	}

	x.stdout = "line\r\n"
	d, _ = verify.DriverFor(verify.Check{PowerShell: "Write-Output line"})
	res, err := d.Run(verify.Check{PowerShell: "Write-Output line", Equals: strptr("line")}, x, "")
	if err != nil || res.Report.Results.Summary.Failed != 0 {
		t.Errorf("a CRLF line should equal its LF form: %+v, %v", res.Report.Results.Summary, err)
	}
}
