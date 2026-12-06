package verify

import (
	"regexp"
	"slices"
	"strconv"
)

// TargetLocal is the target that runs a suite on the machine running the
// verify. Every other target name is a remote host, which the user maps to an
// SSH destination in their machine settings (E-2756).
const TargetLocal = "local"

// targetPattern keeps a target name usable in a report's filename and in a
// settings key: lower case, digits, '-' and '_', starting with a letter.
var targetPattern = regexp.MustCompile(`^[a-z][a-z0-9_-]*$`)

// ValidateTargets refuses a malformed, duplicated or empty target list. A nil
// list is valid: it means the file does not set targets at all.
func ValidateTargets(targets []string) (err error) {
	var seen map[string]bool

	if targets == nil {
		goto end
	}
	if len(targets) == 0 {
		err = NewErr(ErrNoTargets)
		goto end
	}
	seen = make(map[string]bool, len(targets))
	for _, t := range targets {
		if !targetPattern.MatchString(t) {
			err = NewErr(ErrMalformedTarget, "target", t, "want", targetPattern.String())
			goto end
		}
		if seen[t] {
			err = NewErr(ErrDuplicateTarget, "target", t)
			goto end
		}
		seen[t] = true
	}
end:
	return err
}

// EffectiveTargets is where this suite runs: its own list, which Merge has
// already filled from the project's when the task sets none, else local alone.
// So a suite written before targets existed runs exactly where it always did.
func (m *Manifest) EffectiveTargets() (targets []string) {
	targets = m.Targets
	if len(targets) == 0 {
		targets = []string{TargetLocal}
	}
	targets = slices.Clone(targets)
	return targets
}

// MissingForms names every part of the suite that has no form for sh: a check
// with no command for it, and setup or teardown steps written only for another
// shell. A run in sh refuses while any is missing, so a pass means every check
// ran (E-2756, Q7-d).
func (m *Manifest) MissingForms(sh Shell) (missing []string) {
	for i, c := range m.Checks {
		if !c.HasForm(sh) {
			missing = append(missing, checkRef(i, c))
		}
	}
	if m.Setup.Missing(sh) {
		missing = append(missing, "setup")
	}
	if m.Teardown.Missing(sh) {
		missing = append(missing, "teardown")
	}
	return missing
}

// checkRef names a check for a person: its position, and its name when it has
// one.
func checkRef(i int, c Check) (ref string) {
	ref = "check " + strconv.Itoa(i+1)
	if c.Name != "" {
		ref += " (" + c.Name + ")"
	}
	return ref
}
