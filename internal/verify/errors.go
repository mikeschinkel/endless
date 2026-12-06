package verify

import (
	"errors"
)

var (
	ErrInvalidManifest      = errors.New("invalid verify.toml manifest")
	ErrInvalidProjectConfig = errors.New("invalid project-level .endless/verify.toml")
	ErrReadingManifest      = errors.New("reading verify.toml manifest")
	ErrDecodingManifest     = errors.New("decoding verify.toml manifest")
	ErrUnknownManifestKeys  = errors.New("unknown keys in verify.toml manifest")
	ErrMissingField         = errors.New("missing required field")
	ErrUnknownSchema        = errors.New("unknown manifest schema version")
	ErrUnknownFormat        = errors.New("unknown result-stream format")
	ErrTaskIDMismatch       = errors.New("manifest task id does not match suite directory")
	ErrDiscoveringSuites    = errors.New("discovering verification suites")

	// env table validation.
	ErrEnvKeyEmpty     = errors.New("env key is empty")
	ErrEnvKeyIsolated  = errors.New("env key names a variable the runner isolates")
	ErrEnvKeyReserved  = errors.New("env key names an ENDLESS_* variable, which the runner owns")
	ErrEnvKeyMalformed = errors.New("env key contains '=' or whitespace")

	// Shells and targets (E-2756).
	ErrUnknownShell    = errors.New("unknown shell")
	ErrStepsShape      = errors.New("setup and teardown must be a list of strings or a table of them keyed by shell")
	ErrNoTargets       = errors.New("targets is empty: name at least one target, or leave it out for local")
	ErrMalformedTarget = errors.New("malformed target name")
	ErrDuplicateTarget = errors.New("target listed twice")

	// Check-level validation.
	ErrNoChecks                  = errors.New("manifest declares no [[check]] entries")
	ErrCheckMissingRunner        = errors.New("check is missing required field: runner, sh or powershell")
	ErrShConflict                = errors.New("sh and powershell are exclusive with runner, command, tests, paths and format")
	ErrMatcherRequiresSh         = errors.New("contains, not_contains and equals are only valid on an sh or powershell check")
	ErrTestsRequireFirstClass    = errors.New("tests is only valid on a runner with a structured selection")
	ErrPathsRequireFirstClass    = errors.New("paths is only valid on a runner with a structured selection")
	ErrRawCheckNeedsCommand      = errors.New("command-only runner requires command")
	ErrFirstClassNeedsSelection  = errors.New("structured runner requires tests, paths, or command")
	ErrFirstClassCommandConflict = errors.New("command and tests/paths are mutually exclusive on a structured runner")
	ErrFormatMismatch            = errors.New("declared format does not match the runner's inferred format")
	ErrMalformedRunner           = errors.New("malformed runner type: expected family or family/variant")
	ErrUnknownVariant            = errors.New("runner family does not implement the declared variant")
	ErrUnknownCheckAs            = errors.New("unknown check environment: as must be person or agent")
	ErrCheckDirAbsolute          = errors.New("check dir must be relative to the repo root, not absolute")
	ErrCheckDirOutsideRoot       = errors.New("check dir resolves outside the repo root")
	ErrCheckDirMissing           = errors.New("check dir does not name an existing directory")

	// Driver execution (a driver executes and normalizes its own run).
	ErrCheckStart     = errors.New("check command failed to start")
	ErrNoResultStream = errors.New("check produced no result stream")
	ErrPytestLauncher = errors.New("could not resolve a pytest launcher under the isolated env")

	// Result normalization (the CTRF-subset writer and native parsers).
	ErrNormalizingResults = errors.New("normalizing native result stream")
	ErrParsingGotestJSON  = errors.New("parsing go test -json stream")
	ErrParsingPytestJSON  = errors.New("parsing pytest JSON report")
	ErrParsingTAP         = errors.New("parsing TAP stream")
	ErrWritingReport      = errors.New("writing CTRF report")
)
