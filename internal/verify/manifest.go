// Package verify defines the per-task verification-suite manifest (verify.toml)
// and the discovery convention Endless uses to find suites. It implements
// section A of the E-1596 epic's interface contract: the manifest is a POINTER
// to native test runners, never a re-description of the tests.
//
// A verification is a list of [[check]] entries (see Check): one ticket
// composes multiple runner invocations into one proof. A check's runner resolves
// to a RunnerDriver (see driver.go): a structured driver (gotest, pytest)
// translates a structured selection to the native filter and infers its format;
// the generic driver runs a literal command with a declared format. A
// verification suite lives in the product-controlled directory
// .endless/tasks/<id>/, beside its runner files and an optional fixtures/.
//
// This package owns the schema, discovery, and the RunnerDriver seam — each
// driver EXECUTES its check (selects, invokes via os/exec, captures, normalizes)
// rather than emitting a command string for an outer shell. Orchestrating a whole
// suite around the drivers (the isolated temp environment, setup/teardown,
// merging the per-check reports) belongs to the consumers of these manifests
// (internal/verifycmd).
package verify

import (
	"slices"
	"strings"

	"github.com/BurntSushi/toml"

	"github.com/mikeschinkel/go-dt"
)

// SchemaVersion is the only verify.toml schema version this build understands.
// A manifest declaring any other version fails validation loudly so a newer
// suite is never silently misread by an older Endless.
const SchemaVersion = 1

// Format names the native result stream a suite's runner produces. The
// normalizer reads the stream named here to build the uniform result envelope.
// It selects a parser; it does not describe the tests.
type Format string

const (
	FormatGotestJSON Format = "gotest-json"
	FormatPytestJSON Format = "pytest-json"
	FormatTAP        Format = "tap"
)

// knownFormats is the canonical set of result-stream formats, used both by
// Format.Valid and by the error metadata that lists the accepted values.
var knownFormats = []Format{
	FormatGotestJSON,
	FormatPytestJSON,
	FormatTAP,
}

// Valid reports whether f is one of the known result-stream formats.
func (f Format) Valid() (valid bool) {
	switch f {
	case FormatGotestJSON, FormatPytestJSON, FormatTAP:
		valid = true
	}
	return valid
}

// Manifest is a parsed verify.toml: what the driver runs. It holds the list of
// checks (each contributing to the proof), plus optional execution hints (setup,
// teardown, tiers, seed fixtures, isolation needs).
//
// A Manifest may be a per-task file (under .endless/tasks/<id>/) or the
// effective manifest produced by merging a project-level ProjectConfig beneath a
// per-task file (see Merge). The three precondition kinds are distinct: Needs
// provisions the substrate, Setup prepares the project (build/install/migrate/
// codegen), and Seed loads state. The runner executes them in the order
// provision -> setup -> seed -> checks -> teardown.
//
// Env is a table of environment variables the run sets for setup, every check,
// teardown and the built-in go.mod rows (see ValidateEnvKeys for the names it
// refuses). The runner expands $VAR references in each value against the run's
// environment; this package only carries the strings.
//
// TOML ordering note: because the [[check]] array is an array-of-tables, the
// top-level scalar/array fields below must appear BEFORE the first [[check]]
// block in a verify.toml file, or TOML binds them to that check table instead of
// the document root (and the unknown-key check then rejects them). An [env]
// table header may appear anywhere, since it opens a top-level table of its own.
//
// Setup and Teardown are by shell (see Steps). Targets names where the suite
// runs (E-2756): "local" is the machine running the verify, and any other name
// is a remote host the user maps to an SSH destination. Nil means "inherit the
// project's list, else local" (see EffectiveTargets).
type Manifest struct {
	Schema   int               `toml:"schema"`
	Task     string            `toml:"task"`
	Checks   []Check           `toml:"check"`
	Setup    Steps             `toml:"setup"`
	Teardown Steps             `toml:"teardown"`
	Tiers    []string          `toml:"tiers"`
	Seed     []string          `toml:"seed"`
	Needs    []string          `toml:"needs"`
	Env      map[string]string `toml:"env"`
	Targets  []string          `toml:"targets"`
}

// ParseManifest decodes a complete verify.toml document, rejects unknown keys,
// and validates the result. It returns a fully validated Manifest or an error
// that wraps ErrInvalidManifest. Use this for a standalone, self-sufficient
// manifest; the layered discovery path decodes per-task files leniently and
// validates the merged effective manifest instead.
func ParseManifest(data []byte) (m *Manifest, err error) {
	m, err = decodeManifest(data)
	if err != nil {
		goto end
	}

	err = m.Validate()
	if err != nil {
		goto end
	}

end:
	return m, err
}

// decodeManifest decodes a verify.toml document into a Manifest and rejects
// unknown keys, but does NOT enforce required fields. The layered discovery path
// decodes per-task files this way so a field a task omits (e.g. format) can be
// supplied by the project-level config before the effective manifest is
// validated. Errors wrap ErrInvalidManifest.
func decodeManifest(data []byte) (m *Manifest, err error) {
	var md toml.MetaData
	var undecoded []toml.Key

	m = &Manifest{}
	md, err = toml.Decode(string(data), m)
	if err != nil {
		err = NewErr(ErrInvalidManifest, ErrDecodingManifest, err)
		goto end
	}

	undecoded = md.Undecoded()
	if len(undecoded) > 0 {
		err = NewErr(ErrInvalidManifest, ErrUnknownManifestKeys,
			"keys", joinKeys(undecoded))
		goto end
	}

	err = ValidateEnvKeys(m.Env)
	if err != nil {
		err = NewErr(ErrInvalidManifest, err)
		goto end
	}

	err = ValidateTargets(m.Targets)
	if err != nil {
		err = NewErr(ErrInvalidManifest, err)
		goto end
	}

end:
	return m, err
}

// Validate checks the required top-level fields, that schema holds a known
// value, and that the manifest declares at least one check, then validates each
// check by its form (see validateCheck). Optional fields (setup, teardown,
// tiers, seed, needs) are not constrained here. Errors wrap ErrInvalidManifest.
func (m *Manifest) Validate() (err error) {
	switch {
	case m.Schema == 0:
		err = NewErr(ErrInvalidManifest, ErrMissingField, "field", "schema")
		goto end
	case m.Schema != SchemaVersion:
		err = NewErr(ErrInvalidManifest, ErrUnknownSchema,
			"schema", m.Schema, "supported", SchemaVersion)
		goto end
	case m.Task == "":
		err = NewErr(ErrInvalidManifest, ErrMissingField, "field", "task")
		goto end
	case len(m.Checks) == 0:
		err = NewErr(ErrInvalidManifest, ErrNoChecks)
		goto end
	}

	for i, c := range m.Checks {
		err = validateCheck(c, i)
		if err != nil {
			goto end
		}
	}

end:
	return err
}

// ValidateDirs checks each check's Dir against the repo root the run uses:
// inside it, symlinks resolved, and an existing directory (see
// validateCheckDir). It is separate from Validate because it reads the
// filesystem. Errors wrap ErrInvalidManifest.
func (m *Manifest) ValidateDirs(root dt.DirPath) (err error) {
	for i, c := range m.Checks {
		err = validateCheckDir(c, i, root)
		if err != nil {
			goto end
		}
	}
end:
	return err
}

// ValidateEnvKeys refuses an env key the runner owns: HOME and
// XDG_CONFIG_HOME, which it replaces to isolate the run, and every ENDLESS_*
// variable, which it uses to tell a suite about its run and to route Endless
// itself. Setting one would undo the isolation or misdirect the suite, so the
// key is an error rather than an override. Keys are checked in sorted order so
// the error names the same key on every load.
func ValidateEnvKeys(env map[string]string) (err error) {
	var keys []string

	keys = make([]string, 0, len(env))
	for k := range env {
		keys = append(keys, k)
	}
	slices.Sort(keys)
	for _, k := range keys {
		switch {
		case k == "":
			err = NewErr(ErrEnvKeyEmpty)
		case k == "HOME", k == "XDG_CONFIG_HOME":
			err = NewErr(ErrEnvKeyIsolated, "key", k)
		case strings.HasPrefix(k, "ENDLESS_"):
			err = NewErr(ErrEnvKeyReserved, "key", k)
		case strings.ContainsAny(k, "= \t\n"):
			err = NewErr(ErrEnvKeyMalformed, "key", k)
		}
		if err != nil {
			goto end
		}
	}
end:
	return err
}

// joinKeys renders decoded TOML keys as a comma-separated string for error
// metadata.
func joinKeys(keys []toml.Key) (joined string) {
	var parts []string

	parts = make([]string, len(keys))
	for i, key := range keys {
		parts[i] = key.String()
	}
	joined = strings.Join(parts, ", ")
	return joined
}

// formatList renders the known formats as a comma-separated string for error
// metadata.
func formatList() (list string) {
	var parts []string

	parts = make([]string, len(knownFormats))
	for i, f := range knownFormats {
		parts[i] = string(f)
	}
	list = strings.Join(parts, ", ")
	return list
}
