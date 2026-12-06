package verifycmd

import (
	"errors"
)

var (
	ErrResolvingRoot       = errors.New("resolving current directory")
	ErrProjectRootNotFound = errors.New("no project root (.endless directory) found walking up from cwd")
	ErrMakingRunDir        = errors.New("creating per-run temp directory")
	ErrIsolatingEnv        = errors.New("preparing isolated HOME/XDG_CONFIG_HOME")
	ErrNoSuiteForTask      = errors.New("no verification suite found for task (looked for verify.toml and verify.sh)")
	ErrScriptStart         = errors.New("verify.sh suite failed to start")
	ErrResettingSandbox    = errors.New("resetting the worktree's sandbox before the run")
	ErrSnapshottingSuite   = errors.New("copying verify.sh into the run directory")
	ErrFixtureTmux         = errors.New("starting the fixture tmux pane on the run's private server")

	// The own-task-only refusal (E-2023). The sentinel is what callers match
	// on; the message a user reads is rendered by ForeignLandedSuite, which
	// carries the facts and the alternative.
	ErrForeignLandedSuite = errors.New("refusing to run a landed task's verification suite from outside that task")

	// Tier-0 boundary: escalation beyond a temp working dir + isolated env is
	// a later stage; seeding is E-1606. Both fail loudly rather than run
	// something weaker than the manifest asked for.
	ErrTierNotSupported = errors.New("suite declares needs; only Tier 0 (temp dir + isolated env) is supported")
	ErrSeedNotSupported = errors.New("suite declares seed; seeding is not yet supported")

	// Precondition and check execution. A driver owns its own start /
	// no-stream / normalize errors (see internal/verify); this guard is the
	// runner's exit-semantics interpretation across a driver's result.
	ErrSetupStep            = errors.New("setup step failed")
	ErrCheckFailedNoResults = errors.New("check exited non-zero but reported no test failures")

	// Reporting.
	ErrWritingCTRF    = errors.New("writing merged CTRF report")
	ErrWritingVerdict = errors.New("writing the run's verdict file")

	// Targets (E-2756): where a suite runs, and reaching the remote ones.
	ErrReadingTargets     = errors.New("reading verify.targets from the machine config")
	ErrUnmappedTarget     = errors.New("the suite declares a target this machine has no SSH destination for")
	ErrUnknownBypass      = errors.New("--bypass names a target the suite does not declare")
	ErrNothingToRun       = errors.New("--bypass leaves no target to run")
	ErrMissingForms       = errors.New("the suite has no form for a target's shell")
	ErrRemoteUnsupported  = errors.New("a check uses an Endless-only feature a remote target cannot run")
	ErrRemoteUnreachable  = errors.New("could not reach the remote target over ssh")
	ErrRemoteNoShell      = errors.New("the remote target runs neither PowerShell nor a POSIX sh")
	ErrRemoteNoTar        = errors.New("the remote target has no tar to unpack the tested commit with")
	ErrScriptTooLong      = errors.New("the PowerShell script is too long for a Windows command line")
	ErrRemotePrepare      = errors.New("could not put the tested commit on the remote target")
	ErrRemoteFetch        = errors.New("could not copy a result file back from the remote target")
	ErrRemoteCleanup      = errors.New("could not remove the run directory on the remote target")
	ErrResolvingCommit    = errors.New("resolving the commit to test")
	ErrRemoteTargetFailed = errors.New("a remote target could not finish its run")
)
