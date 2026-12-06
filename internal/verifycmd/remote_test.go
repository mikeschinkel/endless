package verifycmd

import (
	"encoding/base64"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"unicode/utf16"

	"github.com/mikeschinkel/endless/internal/verify"
)

// The remote tests (E-2756) put a stub `ssh` and `scp` first on PATH. The stub
// ssh drops its options and the destination and runs the remote command here,
// in a directory standing in for the host's login directory, with HOME pointed
// at it — so a run's probe, transfer, scripts and cleanup all execute for real,
// only on this machine. It answers `powershell` the way a Linux host does (not
// found), so the probe falls through to sh.

const stubSSH = `#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in -o) shift 2 ;; -*) shift ;; *) break ;; esac
done
shift # the destination
if [ "$STUB_SSH_UNREACHABLE" = 1 ]; then
  echo "ssh: connect to host stub port 22: Connection refused" >&2
  exit 255
fi
cd "$STUB_REMOTE_HOME" || exit 255
HOME="$STUB_REMOTE_HOME"; export HOME
case "$1" in
  powershell) echo "sh: powershell: command not found" >&2; exit 127 ;;
  sh) shift; exec sh "$@" ;;
  tar) exec "$@" ;;
  *) exec sh -c "$*" ;;
esac
`

const stubSCP = `#!/bin/sh
while [ $# -gt 0 ]; do
  case "$1" in -o) shift 2 ;; -*) shift ;; *) break ;; esac
done
cp "$STUB_REMOTE_HOME/${1#*:}" "$2"
`

// stubPytest stands in for pytest on the "host": it writes a one-test report
// wherever --json-report-file says.
const stubPytest = `#!/bin/sh
for a in "$@"; do
  case "$a" in --json-report-file=*) f="${a#--json-report-file=}" ;; esac
done
printf '%s' '` + pytestReportJSON + `' > "$f"
`

// remoteFixture is a committed project holding one suite, the stubs on PATH,
// a stand-in remote home, and a machine config mapping target "box" to it.
type remoteFixture struct {
	root       string
	remoteHome string
	verdict    string
}

func newRemoteFixture(t *testing.T, id, body string, files map[string]string) (f remoteFixture) {
	t.Helper()
	f.remoteHome = t.TempDir()
	body = strings.ReplaceAll(body, "{{REMOTE_HOME}}", f.remoteHome)
	f.root = writeSuite(t, id, body)
	for rel, content := range files {
		p := filepath.Join(f.root, rel)
		must(t, os.MkdirAll(filepath.Dir(p), 0o755))
		must(t, os.WriteFile(p, []byte(content), 0o644))
	}
	for _, args := range [][]string{
		{"init", "-q", "-b", "main"},
		{"-c", "user.email=t@example.com", "-c", "user.name=T", "add", "."},
		{"-c", "user.email=t@example.com", "-c", "user.name=T", "-c", "commit.gpgsign=false",
			"commit", "-q", "-m", "init"},
	} {
		out, err := exec.Command("git", append([]string{"-C", f.root}, args...)...).CombinedOutput()
		if err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}

	bin := t.TempDir()
	for name, script := range map[string]string{"ssh": stubSSH, "scp": stubSCP, "pytest": stubPytest} {
		must(t, os.WriteFile(filepath.Join(bin, name), []byte(script), 0o755))
	}
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("STUB_REMOTE_HOME", f.remoteHome)

	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", "")
	cfgDir := filepath.Join(home, ".config", "endless")
	must(t, os.MkdirAll(cfgDir, 0o755))
	must(t, os.WriteFile(filepath.Join(cfgDir, "config.json"),
		[]byte(`{"verify": {"targets": {"box": "tester@stub"}}}`), 0o644))

	f.verdict = filepath.Join(t.TempDir(), "verdict.json")
	t.Chdir(f.root)
	return f
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func readVerdict(t *testing.T, file string) (v verdict) {
	t.Helper()
	data, err := os.ReadFile(file)
	must(t, err)
	must(t, json.Unmarshal(data, &v))
	return v
}

func statuses(v verdict) (m map[string]string) {
	m = map[string]string{}
	for _, t := range v.Targets {
		m[t.Name] = t.Status
	}
	return m
}

// remoteRuns lists the run directories left on the stand-in host.
func remoteRuns(t *testing.T, f remoteFixture) (dirs []string) {
	t.Helper()
	matches, _ := filepath.Glob(filepath.Join(f.remoteHome, remoteBase, "*", "*"))
	return matches
}

// One verify runs local and the remote target, from the tested commit, and
// both pass: the verdict names both, each with its own report, and the remote
// run directory is gone afterwards.
func TestRun_LocalAndRemoteTargetsBothPass(t *testing.T) {
	f := newRemoteFixture(t, "E-RMT", `
schema  = 1
task    = "E-RMT"
targets = ["local", "box"]

[[check]]
name = "the committed file is there"
sh   = "test -f marker.txt"
`, map[string]string{"marker.txt": "here\n"})

	code, err := run(runOpts{id: "E-RMT", verdictFile: f.verdict})
	if err != nil {
		t.Fatalf("run: %v", err)
	}
	if code != 0 {
		t.Fatalf("exit code = %d, want 0", code)
	}
	v := readVerdict(t, f.verdict)
	if got := statuses(v); got["local"] != "passed" || got["box"] != "passed" {
		t.Fatalf("statuses = %v, want both passed", got)
	}
	for _, tgt := range v.Targets {
		if !strings.HasSuffix(tgt.Report, "-"+tgt.Name+ReportFileSuffix) {
			t.Errorf("%s report = %q, want a name ending -%s%s", tgt.Name, tgt.Report, tgt.Name, ReportFileSuffix)
		}
	}
	if left := remoteRuns(t, f); len(left) != 0 {
		t.Errorf("remote run dirs left behind: %v", left)
	}
}

// A remote target tests the committed tree, not the checkout: it has no .git,
// so a check that needs one passes here and fails there, and the run fails.
func TestRun_ARemoteFailureFailsTheRun(t *testing.T) {
	f := newRemoteFixture(t, "E-RFAIL", `
schema  = 1
task    = "E-RFAIL"
targets = ["local", "box"]

[[check]]
name = "a git checkout"
sh   = "test -d .git"
`, nil)

	code, err := run(runOpts{id: "E-RFAIL", verdictFile: f.verdict})
	if err != nil {
		t.Fatalf("run: %v", err)
	}
	if code == 0 {
		t.Fatal("exit code = 0, want a failure")
	}
	if got := statuses(readVerdict(t, f.verdict)); got["local"] != "passed" || got["box"] != "failed" {
		t.Fatalf("statuses = %v, want local passed, box failed", got)
	}
}

// [env] values expand against the HOST's environment, so $HOME is the host's.
func TestRun_RemoteEnvExpandsAgainstTheHost(t *testing.T) {
	f := newRemoteFixture(t, "E-RENV", `
schema  = 1
task    = "E-RENV"
targets = ["box"]

[env]
WHERE = "$HOME/sub"

[[check]]
name   = "the host's home"
sh     = "printf %s \"$WHERE\""
equals = "{{REMOTE_HOME}}/sub"
`, nil)

	code, err := run(runOpts{id: "E-RENV", verdictFile: f.verdict})
	if err != nil {
		t.Fatalf("run: %v", err)
	}
	if code != 0 {
		t.Fatalf("exit code = %d, want 0 (WHERE should be the host's $HOME/sub)", code)
	}
}

// A check whose result stream is a file is written on the host and copied
// back with scp before it is normalized.
func TestRun_RemoteFileStreamCheck(t *testing.T) {
	f := newRemoteFixture(t, "E-RPY", `
schema  = 1
task    = "E-RPY"
targets = ["box"]

[[check]]
name   = "pytest on the host"
runner = "pytest"
paths  = ["tests"]
`, nil)

	code, err := run(runOpts{id: "E-RPY", verdictFile: f.verdict})
	if err != nil {
		t.Fatalf("run: %v", err)
	}
	if code != 0 {
		t.Fatalf("exit code = %d, want 0", code)
	}
}

// --keep leaves the remote run directory, with the tested tree in it.
func TestRun_KeepLeavesTheRemoteRunDir(t *testing.T) {
	f := newRemoteFixture(t, "E-RKEEP", `
schema  = 1
task    = "E-RKEEP"
targets = ["box"]

[[check]]
sh = "true"
`, map[string]string{"marker.txt": "here\n"})

	if _, err := run(runOpts{id: "E-RKEEP", keep: true}); err != nil {
		t.Fatalf("run: %v", err)
	}
	left := remoteRuns(t, f)
	if len(left) != 1 {
		t.Fatalf("remote run dirs = %v, want exactly one kept", left)
	}
	if _, err := os.Stat(filepath.Join(left[0], "tree", "marker.txt")); err != nil {
		t.Errorf("the kept dir does not hold the tested tree: %v", err)
	}
}

// A declared target with no destination on this machine refuses the run; a
// --bypass naming it runs the rest and records that it was bypassed.
func TestRun_UnmappedTargetRefusedUnlessBypassed(t *testing.T) {
	f := newRemoteFixture(t, "E-RMAP", `
schema  = 1
task    = "E-RMAP"
targets = ["local", "windows"]

[[check]]
sh = "true"
`, nil)

	_, err := run(runOpts{id: "E-RMAP"})
	if !errors.Is(err, ErrUnmappedTarget) {
		t.Fatalf("err = %v, want ErrUnmappedTarget", err)
	}

	code, err := run(runOpts{id: "E-RMAP", bypass: []string{"windows"}, verdictFile: f.verdict})
	if err != nil {
		t.Fatalf("bypassed run: %v", err)
	}
	if code != 0 {
		t.Fatalf("exit code = %d, want 0", code)
	}
	v := readVerdict(t, f.verdict)
	if len(v.Bypassed) != 1 || v.Bypassed[0] != "windows" || len(v.Targets) != 1 {
		t.Fatalf("verdict = %+v, want local run and windows bypassed", v)
	}
}

// A bypass naming a target the suite does not declare is refused as a typo.
func TestRun_UnknownBypassRefused(t *testing.T) {
	newRemoteFixture(t, "E-RTYPO", `
schema = 1
task   = "E-RTYPO"

[[check]]
sh = "true"
`, nil)

	_, err := run(runOpts{id: "E-RTYPO", bypass: []string{"widnows"}})
	if !errors.Is(err, ErrUnknownBypass) {
		t.Fatalf("err = %v, want ErrUnknownBypass", err)
	}
}

// A host ssh cannot reach is refused before any target runs, not reported as
// a test failure.
func TestRun_UnreachableHostRefused(t *testing.T) {
	f := newRemoteFixture(t, "E-RDOWN", `
schema  = 1
task    = "E-RDOWN"
targets = ["local", "box"]

[[check]]
sh = "true"
`, nil)
	t.Setenv("STUB_SSH_UNREACHABLE", "1")

	_, err := run(runOpts{id: "E-RDOWN", verdictFile: f.verdict})
	if !errors.Is(err, ErrRemoteUnreachable) {
		t.Fatalf("err = %v, want ErrRemoteUnreachable", err)
	}
	if _, serr := os.Stat(f.verdict); serr == nil {
		t.Error("a refused run wrote a verdict; a refusal is not a run")
	}
}

// A check with no form for a target's shell refuses the whole run: a pass
// must mean every check ran (Q7-d). The local target is sh.
func TestRun_MissingFormRefused(t *testing.T) {
	newRemoteFixture(t, "E-RFORM", `
schema = 1
task   = "E-RFORM"

[[check]]
name       = "windows only"
powershell = "Get-Item ."
`, nil)

	_, err := run(runOpts{id: "E-RFORM"})
	if !errors.Is(err, ErrMissingForms) {
		t.Fatalf("err = %v, want ErrMissingForms", err)
	}
}

// Endless-only check features cannot run on a remote target.
func TestRun_AgentCheckRefusedOnARemoteTarget(t *testing.T) {
	newRemoteFixture(t, "E-RAS", `
schema  = 1
task    = "E-RAS"
targets = ["box"]

[[check]]
sh = "true"
as = "agent"
`, nil)

	_, err := run(runOpts{id: "E-RAS"})
	if !errors.Is(err, ErrRemoteUnsupported) {
		t.Fatalf("err = %v, want ErrRemoteUnsupported", err)
	}
}

func TestPlanTargets(t *testing.T) {
	mapping := map[string]string{"win": "me@win"}

	p, err := planTargets([]string{"local", "win"}, nil, mapping)
	if err != nil || len(p.active) != 2 || p.dests["win"] != "me@win" || p.partial() || p.localOnly() {
		t.Fatalf("plan = %+v, %v", p, err)
	}
	p, err = planTargets([]string{"local", "win"}, []string{"local"}, mapping)
	if err != nil || len(p.active) != 1 || p.active[0] != "win" || !p.partial() {
		t.Fatalf("bypass local: plan = %+v, %v", p, err)
	}
	_, err = planTargets([]string{"local"}, []string{"local"}, mapping)
	if !errors.Is(err, ErrNothingToRun) {
		t.Fatalf("bypassing everything: err = %v, want ErrNothingToRun", err)
	}
	_, err = planTargets([]string{"local", "mac"}, nil, mapping)
	if !errors.Is(err, ErrUnmappedTarget) {
		t.Fatalf("unmapped: err = %v, want ErrUnmappedTarget", err)
	}
}

// A powershell script travels as UTF-16LE base64, changes into the tree's
// dir, sets [env] as $env: assignments, and exits with the last statement's
// status — a native command's own code when it has one.
func TestSSHExecutor_PowerShellScript(t *testing.T) {
	h := &remoteHost{target: "win", dest: "me@win", shell: verify.ShellPowerShell,
		env: map[string]string{"USERPROFILE": `C:\Users\me`}}
	x := &sshExecutor{host: h, runDir: ".endless-remote/p/e-1-x", env: []string{"K=it's"}}

	s := x.script("go test ./...", "nested/mod")
	for _, want := range []string{
		`Set-Location -LiteralPath '.endless-remote\p\e-1-x\tree\nested\mod' -ErrorAction Stop`,
		`$env:K = 'it''s'`,
		"go test ./...",
		"if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }",
		"if (-not $endlessOK) { exit 1 }",
	} {
		if !strings.Contains(s, want) {
			t.Errorf("script lacks %q:\n%s", want, s)
		}
	}
	if got := x.ReportFile("check-0.json"); got != `C:\Users\me\.endless-remote\p\e-1-x\reports\check-0.json` {
		t.Errorf("ReportFile = %q", got)
	}

	argv, err := powershellArgv(s)
	if err != nil {
		t.Fatalf("powershellArgv: %v", err)
	}
	raw, err := base64.StdEncoding.DecodeString(argv[len(argv)-1])
	if err != nil {
		t.Fatalf("decode: %v", err)
	}
	units := make([]uint16, len(raw)/2)
	for i := range units {
		units[i] = uint16(raw[2*i]) | uint16(raw[2*i+1])<<8
	}
	if got := string(utf16.Decode(units)); !strings.HasSuffix(got, s) {
		t.Errorf("the encoded command does not decode to the script")
	}

	_, err = powershellArgv(strings.Repeat("x", maxWindowsCommandLine))
	if !errors.Is(err, ErrScriptTooLong) {
		t.Errorf("an over-long script: err = %v, want ErrScriptTooLong", err)
	}
}

// The probe reads only its own marked lines, so a login banner is ignored,
// and a Windows host's variables match without case.
func TestParseProbe(t *testing.T) {
	answers, env := parseProbe([]byte("Welcome to the box\r\n" +
		probeMarker + "shell=powershell\r\n" + probeMarker + "tar=yes\r\n" +
		envMarker + "UserProfile=C:\\Users\\me\r\n" + "a continuation line\r\n"))
	if answers["shell"] != "powershell" || answers["tar"] != "yes" {
		t.Fatalf("answers = %v", answers)
	}
	h := &remoteHost{shell: verify.ShellPowerShell, env: env}
	if got := h.home(); got != `C:\Users\me` {
		t.Errorf("home = %q, want the USERPROFILE matched without case", got)
	}
}
