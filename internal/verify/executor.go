package verify

import (
	"path/filepath"

	"github.com/mikeschinkel/go-dt"
)

// Executor runs a check's command somewhere (E-2756). A driver builds the
// command for the executor's Shell and hands it over; where the command runs —
// this machine, or a remote host over SSH — is the executor's business, so a
// driver is the same code for every target.
type Executor interface {
	// Shell is the shell Exec runs commands in.
	Shell() Shell

	// Exec runs cmd, written for Shell, in dir (relative to the tree root; ""
	// is the root). A non-zero exit is returned as exit with err nil; err
	// means the command could not be run at all.
	Exec(cmd, dir string) (stdout, stderr []byte, exit int, err error)

	// ReportFile is where a runner that writes its result stream to a file
	// (pytest) writes the stream called name, spelled as Shell sees it.
	ReportFile(name string) (path string)

	// ReadReport reads the stream a runner wrote to ReportFile(name).
	ReadReport(name string) (data []byte, err error)

	// PytestLauncher is the argv that starts pytest for variant in dir.
	PytestLauncher(variant, dir string) (launcher []string, err error)
}

// LocalExecutor runs commands on this machine with `sh -c`, under Env, in
// Root (the worktree a suite verifies). A file-stream runner writes into
// ReportsDir.
type LocalExecutor struct {
	Root       dt.DirPath
	Env        []string
	ReportsDir dt.DirPath
}

var _ Executor = LocalExecutor{}

// Shell is always sh: the local machine is posix.
func (LocalExecutor) Shell() (sh Shell) {
	return ShellSh
}

// Exec runs cmd with `sh -c` in Root joined with dir.
func (x LocalExecutor) Exec(cmd, dir string) (stdout, stderr []byte, exit int, err error) {
	stdout, stderr, exit, err = execCapture([]string{"sh", "-c", cmd}, x.dir(dir), x.Env)
	return stdout, stderr, exit, err
}

// ReportFile is name under ReportsDir.
func (x LocalExecutor) ReportFile(name string) (path string) {
	path = string(dt.FilepathJoin(x.ReportsDir, name))
	return path
}

// ReadReport reads ReportFile(name).
func (x LocalExecutor) ReadReport(name string) (data []byte, err error) {
	data, err = dt.Filepath(x.ReportFile(name)).ReadFile()
	return data, err
}

// PytestLauncher resolves the launcher against this machine's filesystem and
// PATH (see resolvePytestLauncher).
func (x LocalExecutor) PytestLauncher(variant, dir string) (launcher []string, err error) {
	launcher, err = resolvePytestLauncher(variant, x.dir(dir))
	return launcher, err
}

// dir is Root joined with a check's relative dir.
func (x LocalExecutor) dir(rel string) (dir dt.DirPath) {
	dir = x.Root
	if rel != "" {
		dir = dt.DirPath(filepath.Join(string(x.Root), rel))
	}
	return dir
}
