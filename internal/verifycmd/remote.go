package verifycmd

import (
	"bufio"
	"bytes"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path"
	"strings"

	"github.com/mikeschinkel/endless/internal/verify"
	"github.com/mikeschinkel/go-dt"
)

// A remote target (E-2756) is a host the runner reaches with the system `ssh`:
// the runner stays on this machine and only commands run there. The host needs
// sshd, tar, the project's toolchain, and either PowerShell or a POSIX sh;
// nothing from Endless is installed on it.
//
// Every connection uses BatchMode, so the user's agent, keys and ssh config
// apply and a run never stops at a prompt. No command line relies on the
// host's SSH default shell to quote anything: a powershell script travels
// base64-encoded and an sh script travels on stdin.

// sshExitConnect is the status ssh itself exits with when it cannot connect,
// authenticate or verify the host's key — as distinct from any status the
// remote command returns.
const sshExitConnect = 255

// maxWindowsCommandLine is the longest command line cmd.exe, the default shell
// of Windows OpenSSH, accepts. A powershell script is encoded onto one.
const maxWindowsCommandLine = 8191

// remoteBase is the directory, under the host's login directory, that every
// remote run makes its own directory in.
const remoteBase = ".endless-remote"

// probeMarker prefixes every line the probe prints that the runner reads, so a
// login banner or profile output cannot be mistaken for an answer.
const probeMarker = "endless-probe "

// envMarker prefixes each environment line the probe prints.
const envMarker = "endless-env "

// remoteHost is one remote target as the probe found it.
type remoteHost struct {
	target string
	dest   string
	shell  verify.Shell
	env    map[string]string
}

// sshCommand is the ssh invocation for dest with the given remote argv. It is a
// variable so a test can see what would run.
var sshCommand = func(dest string, remote ...string) (cmd *exec.Cmd) {
	args := append([]string{"-o", "BatchMode=yes", dest}, remote...)
	cmd = exec.Command("ssh", args...)
	return cmd
}

// scpCommand copies a remote file to a local one.
var scpCommand = func(dest, remotePath, localPath string) (cmd *exec.Cmd) {
	cmd = exec.Command("scp", "-q", "-o", "BatchMode=yes", dest+":"+remotePath, localPath)
	return cmd
}

// runSSH runs a remote argv with stdin, capturing stdout and stderr. A remote
// non-zero exit comes back as exit with err nil; ssh's own failure to connect
// comes back as ErrRemoteUnreachable.
func runSSH(dest string, stdin io.Reader, remote ...string) (stdout, stderr []byte, exit int, err error) {
	var outBuf, errBuf bytes.Buffer
	var ee *exec.ExitError
	var cmd *exec.Cmd

	cmd = sshCommand(dest, remote...)
	cmd.Stdin = stdin
	cmd.Stdout = &outBuf
	cmd.Stderr = &errBuf
	err = cmd.Run()
	stdout = outBuf.Bytes()
	stderr = errBuf.Bytes()
	if err != nil && errors.As(err, &ee) {
		exit = ee.ExitCode()
		err = nil
	}
	if err != nil {
		err = NewErr(ErrRemoteUnreachable, err, "destination", dest)
		goto end
	}
	if exit == sshExitConnect {
		err = NewErr(ErrRemoteUnreachable, "destination", dest, "ssh", tail(stderr))
		goto end
	}
end:
	return stdout, stderr, exit, err
}

// runScript runs script on the host in its shell: base64-encoded onto a
// powershell command line, or on stdin to `sh -s`.
func (h *remoteHost) runScript(script string) (stdout, stderr []byte, exit int, err error) {
	switch h.shell {
	case verify.ShellPowerShell:
		var argv []string
		argv, err = powershellArgv(script)
		if err != nil {
			goto end
		}
		stdout, stderr, exit, err = runSSH(h.dest, nil, argv...)
	default:
		stdout, stderr, exit, err = runSSH(h.dest, strings.NewReader(script), "sh", "-s")
	}
end:
	return stdout, stderr, exit, err
}

// powershellArgv is the remote argv that runs script in Windows PowerShell,
// refusing one too long for the host's command line.
func powershellArgv(script string) (argv []string, err error) {
	// Progress records are off: with stderr redirected, Windows PowerShell
	// writes them there as CLIXML, burying a failing check's real stderr.
	script = "$ProgressPreference = 'SilentlyContinue'\n" + script
	argv = []string{"powershell", "-NoProfile", "-NonInteractive", "-OutputFormat", "Text",
		"-EncodedCommand", verify.EncodePowerShell(script)}
	if n := len(strings.Join(argv, " ")); n > maxWindowsCommandLine {
		err = NewErr(ErrScriptTooLong, "length", n, "limit", maxWindowsCommandLine)
		argv = nil
	}
	return argv, err
}

// psUTF8 makes PowerShell write UTF-8 without a byte-order mark. A session
// with no console can refuse the assignment, which changes nothing the run
// reads, so a refusal is ignored rather than printed into every check's
// stderr.
const psUTF8 = "try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false } catch {}"

// powershellProbe asks a host whether it runs PowerShell, whether it has tar,
// and for its environment.
const powershellProbe = psUTF8 + `
'` + probeMarker + `shell=powershell'
if (Get-Command tar -ErrorAction SilentlyContinue) { '` + probeMarker + `tar=yes' } else { '` + probeMarker + `tar=no' }
Get-ChildItem env: | ForEach-Object { '` + envMarker + `' + $_.Name + '=' + $_.Value }
`

// shProbe is the same question for a POSIX sh.
const shProbe = `echo '` + probeMarker + `shell=sh'
if command -v tar >/dev/null 2>&1; then echo '` + probeMarker + `tar=yes'; else echo '` + probeMarker + `tar=no'; fi
env | sed 's/^/` + envMarker + `/'
`

// probeHost finds a remote target's shell, checks it has tar, and reads its
// environment for [env] expansion. PowerShell is asked first: every Windows
// host has it, and a Windows host with Git Bash on PATH would otherwise be
// driven through MSYS, which E-2755 set the host up to avoid. A host that
// cannot be reached, runs neither shell, or lacks tar is refused here, before
// any target starts.
func probeHost(target, dest string) (h *remoteHost, err error) {
	var stdout []byte
	var exit int
	var argv []string
	var answers map[string]string

	h = &remoteHost{target: target, dest: dest}

	argv, err = powershellArgv(powershellProbe)
	if err != nil {
		goto end
	}
	stdout, _, exit, err = runSSH(dest, nil, argv...)
	if err != nil {
		goto end
	}
	answers, h.env = parseProbe(stdout)
	if exit == 0 && answers["shell"] == string(verify.ShellPowerShell) {
		h.shell = verify.ShellPowerShell
		goto checkTar
	}

	stdout, _, exit, err = runSSH(dest, strings.NewReader(shProbe), "sh", "-s")
	if err != nil {
		goto end
	}
	answers, h.env = parseProbe(stdout)
	if exit != 0 || answers["shell"] != string(verify.ShellSh) {
		err = NewErr(ErrRemoteNoShell, "target", target, "destination", dest)
		goto end
	}
	h.shell = verify.ShellSh

checkTar:
	if answers["tar"] != "yes" {
		err = NewErr(ErrRemoteNoTar, "target", target, "destination", dest)
		goto end
	}
end:
	if err != nil {
		err = WithErr(err, "target", target)
		h = nil
	}
	return h, err
}

// parseProbe reads the probe's marked lines: its answers, and the host's
// environment. Unmarked lines (a banner, a value's continuation) are ignored.
func parseProbe(stdout []byte) (answers, env map[string]string) {
	var sc *bufio.Scanner

	answers = map[string]string{}
	env = map[string]string{}
	sc = bufio.NewScanner(bytes.NewReader(stdout))
	sc.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	for sc.Scan() {
		line := strings.TrimRight(sc.Text(), "\r")
		switch {
		case strings.HasPrefix(line, probeMarker):
			k, v, _ := strings.Cut(strings.TrimPrefix(line, probeMarker), "=")
			answers[k] = v
		case strings.HasPrefix(line, envMarker):
			k, v, ok := strings.Cut(strings.TrimPrefix(line, envMarker), "=")
			if ok && k != "" {
				env[k] = v
			}
		}
	}
	return answers, env
}

// lookupEnv reads one of the host's variables. Windows names are
// case-insensitive, so a powershell host is matched without case.
func (h *remoteHost) lookupEnv(name string) (v string) {
	var ok bool

	v, ok = h.env[name]
	if ok || h.shell != verify.ShellPowerShell {
		return v
	}
	for k, val := range h.env {
		if strings.EqualFold(k, name) {
			return val
		}
	}
	return ""
}

// home is the host's login directory, where every remote path is anchored.
func (h *remoteHost) home() (dir string) {
	if h.shell == verify.ShellPowerShell {
		dir = h.lookupEnv("USERPROFILE")
		return dir
	}
	dir = h.lookupEnv("HOME")
	return dir
}

// join joins path elements in the host's spelling.
func (h *remoteHost) join(elems ...string) (p string) {
	if h.shell == verify.ShellPowerShell {
		p = strings.Join(elems, `\`)
		return p
	}
	p = path.Join(elems...)
	return p
}

// sshExecutor runs a suite's commands on one remote target. runDir is the
// run's directory relative to the host's login directory; the tested tree is
// unpacked under it in "tree", and file-stream reports are written to
// "reports".
type sshExecutor struct {
	host   *remoteHost
	runDir string
	env    []string
}

var _ verify.Executor = (*sshExecutor)(nil)

// Shell is the host's shell, as the probe found it.
func (x *sshExecutor) Shell() (sh verify.Shell) {
	return x.host.shell
}

// Exec runs cmd on the host in the tree's dir with the suite's environment.
func (x *sshExecutor) Exec(cmd, dir string) (stdout, stderr []byte, exit int, err error) {
	stdout, stderr, exit, err = x.host.runScript(x.script(cmd, dir))
	return stdout, stderr, exit, err
}

// ReportFile is name in the run's reports directory, as an absolute path: the
// runner that writes it runs in the check's dir, not the login directory.
func (x *sshExecutor) ReportFile(name string) (p string) {
	p = x.host.join(x.host.home(), x.rel("reports", name))
	return p
}

// ReadReport copies the report back with scp, which reads it as bytes. Its
// path is relative to the login directory, which spares scp a Windows drive
// letter.
func (x *sshExecutor) ReadReport(name string) (data []byte, err error) {
	var tmp *os.File
	var out []byte

	tmp, err = os.CreateTemp("", "endless-remote-report-*")
	if err != nil {
		goto end
	}
	_ = tmp.Close()
	defer func() { _ = os.Remove(tmp.Name()) }()

	out, err = scpCommand(x.host.dest, path.Join(x.runDir, "reports", name), tmp.Name()).CombinedOutput()
	if err != nil {
		err = NewErr(ErrRemoteFetch, err, "destination", x.host.dest, "file", name, "scp", tail(out))
		goto end
	}
	data, err = os.ReadFile(tmp.Name())
end:
	return data, err
}

// PytestLauncher cannot look at the host's filesystem, so it takes the launcher
// the runner names: uv for pytest/uv, else pytest on the host's PATH.
func (x *sshExecutor) PytestLauncher(variant, _ string) (launcher []string, err error) {
	launcher = []string{"pytest"}
	if variant == "uv" {
		launcher = []string{"uv", "run", "--no-sync", "pytest"}
	}
	return launcher, err
}

// rel is a path under the run directory, relative to the login directory, in
// the host's spelling.
func (x *sshExecutor) rel(elems ...string) (p string) {
	parts := append([]string{}, strings.Split(x.runDir, "/")...)
	for _, e := range elems {
		if e == "" {
			continue
		}
		parts = append(parts, strings.Split(e, "/")...)
	}
	p = x.host.join(parts...)
	return p
}

// script wraps cmd for the host's shell: change into the tree's dir, set the
// suite's environment, run cmd, and exit with its status. Under sh the command
// reads /dev/null, so one that reads stdin cannot swallow the rest of the
// script it arrived in.
func (x *sshExecutor) script(cmd, dir string) (s string) {
	var b strings.Builder
	var sh verify.Shell

	sh = x.host.shell
	switch sh {
	case verify.ShellPowerShell:
		b.WriteString(psUTF8 + "\n")
		b.WriteString("Set-Location -LiteralPath " + sh.Quote(x.rel("tree", dir)) + " -ErrorAction Stop\n")
		for _, kv := range x.env {
			k, v, _ := strings.Cut(kv, "=")
			b.WriteString("$env:" + k + " = " + sh.Quote(v) + "\n")
		}
		b.WriteString("$global:LASTEXITCODE = $null\n")
		b.WriteString(cmd + "\n")
		// A native command's own exit code is the status whenever it set one:
		// Windows PowerShell can set $? false for a native command that only
		// wrote to stderr, and a test runner's stderr is not a failure. A
		// command made only of cmdlets has no code, so its status is $? — the
		// last statement's success, as an sh script's is its last command's.
		b.WriteString("$endlessOK = $?\n")
		b.WriteString("if ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }\n")
		b.WriteString("if (-not $endlessOK) { exit 1 }\n")
		b.WriteString("exit 0\n")
	default:
		b.WriteString("cd " + sh.Quote(x.rel("tree", dir)) + " || exit 125\n")
		for _, kv := range x.env {
			k, v, _ := strings.Cut(kv, "=")
			b.WriteString("export " + k + "=" + sh.Quote(v) + "\n")
		}
		b.WriteString("( " + cmd + "\n) </dev/null\n")
	}
	s = b.String()
	return s
}

// prepare makes the run directory and unpacks the tested commit into it:
// `git archive` of sha, piped into tar on the host. The tar command line holds
// nothing any SSH default shell would interpret.
func (x *sshExecutor) prepare(root dt.DirPath, sha string) (err error) {
	var stderr []byte
	var exit int
	var archive *exec.Cmd
	var pipe io.ReadCloser
	var archiveErr bytes.Buffer

	_, stderr, exit, err = x.host.runScript(x.mkdirScript())
	if err != nil {
		goto end
	}
	if exit != 0 {
		err = NewErr(ErrRemotePrepare, "step", "mkdir", "exit", exit, "stderr", tail(stderr))
		goto end
	}

	archive = exec.Command("git", "-C", string(root), "archive", "--format=tar", sha)
	archive.Stderr = &archiveErr
	pipe, err = archive.StdoutPipe()
	if err != nil {
		goto end
	}
	err = archive.Start()
	if err != nil {
		err = NewErr(ErrRemotePrepare, err, "step", "git archive")
		goto end
	}
	_, stderr, exit, err = runSSH(x.host.dest, pipe, "tar", "-xf", "-", "-C", path.Join(x.runDir, "tree"))
	if werr := archive.Wait(); werr != nil && err == nil {
		err = NewErr(ErrRemotePrepare, werr, "step", "git archive", "stderr", tail(archiveErr.Bytes()))
	}
	if err != nil {
		goto end
	}
	if exit != 0 {
		err = NewErr(ErrRemotePrepare, "step", "tar", "exit", exit, "stderr", tail(stderr))
		goto end
	}
end:
	return err
}

// mkdirScript makes the run's tree and reports directories.
func (x *sshExecutor) mkdirScript() (s string) {
	var sh verify.Shell

	sh = x.host.shell
	if sh == verify.ShellPowerShell {
		s = fmt.Sprintf("New-Item -ItemType Directory -Force -Path %s, %s | Out-Null\n",
			sh.Quote(x.rel("tree")), sh.Quote(x.rel("reports")))
		return s
	}
	s = fmt.Sprintf("mkdir -p %s %s\n", sh.Quote(x.rel("tree")), sh.Quote(x.rel("reports")))
	return s
}

// cleanup removes the run directory.
func (x *sshExecutor) cleanup() (err error) {
	var sh verify.Shell
	var script string
	var stderr []byte
	var exit int

	sh = x.host.shell
	if sh == verify.ShellPowerShell {
		script = "Remove-Item -LiteralPath " + sh.Quote(x.rel()) + " -Recurse -Force\n"
	} else {
		script = "rm -rf " + sh.Quote(x.rel()) + "\n"
	}
	_, stderr, exit, err = x.host.runScript(script)
	if err == nil && exit != 0 {
		err = NewErr(ErrRemoteCleanup, "exit", exit, "stderr", tail(stderr))
	}
	return err
}
