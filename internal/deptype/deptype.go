// Package deptype names the stored task_deps relation types that Go code
// reasons about, and holds the one list of GATING types (E-2687).
//
// A gating relation holds its target until its source is finished: the target
// cannot be claimed, spawned, primed or landed, `task next` omits it, and the
// monitor draws it blocked. `blocks` is the original one. `ships_in` gates the
// same way — a release cannot start until every task that ships in it is done —
// but is stored as its own type so "what ships in this release" is a plain
// query and release grouping is never mistaken for ordinary blocking.
//
// Every gating check reads Gating (or GatingSQL), never a bare 'blocks', so a
// new gating type is one line here. Python holds the same list as
// GATING_DEP_TYPES in src/endless/task_cmd.py; TestGatingMatchesPython keeps
// the two in step.
package deptype

import "strings"

// Stored relation types. Source is the actor: a `blocks` row's source blocks
// its target; a `ships_in` row's source ships in its target, the release.
const (
	Blocks        = "blocks"
	ShipsIn       = "ships_in"
	Precedes      = "precedes"
	ConflictsWith = "conflicts_with"
)

// Gating is every stored type whose open source holds its target.
var Gating = []string{Blocks, ShipsIn}

// GatingSQL is Gating as a quoted SQL list for an `IN (...)` clause:
// `'blocks', 'ships_in'`. The values are constants, so inlining them is safe.
var GatingSQL = quoted(Gating)

// IsGating reports whether a stored type gates its target.
func IsGating(t string) bool {
	for _, g := range Gating {
		if g == t {
			return true
		}
	}
	return false
}

func quoted(types []string) string {
	parts := make([]string, len(types))
	for i, t := range types {
		parts[i] = "'" + t + "'"
	}
	return strings.Join(parts, ", ")
}
