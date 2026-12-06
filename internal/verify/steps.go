package verify

import (
	"fmt"
	"slices"
)

// Steps are a suite's setup or teardown commands, by the shell they are
// written for (E-2756). In verify.toml they are either the original list of
// strings, which means `sh`, or a table keyed by shell name:
//
//	setup = ["just build"]
//	setup = { sh = ["just build"], powershell = ["go build ./..."] }
//
// Both forms decode to the same value, so every suite written before shells
// existed parses unchanged under schema 1.
type Steps map[Shell][]string

// ShSteps is the Steps a plain list of sh commands decodes to.
func ShSteps(steps ...string) (s Steps) {
	if len(steps) == 0 {
		return s
	}
	s = Steps{ShellSh: steps}
	return s
}

// UnmarshalTOML decodes either form. An unknown shell key, or a value that is
// neither a list of strings nor such a table, is an error.
func (s *Steps) UnmarshalTOML(v any) (err error) {
	var out Steps
	var list []string

	switch tv := v.(type) {
	case []any:
		list, err = stringList(tv)
		if err != nil {
			goto end
		}
		out = ShSteps(list...)
	case map[string]any:
		out = make(Steps, len(tv))
		for k, raw := range tv {
			sh := Shell(k)
			if !sh.Valid() {
				err = NewErr(ErrUnknownShell, "shell", k, "known", shellList())
				goto end
			}
			items, ok := raw.([]any)
			if !ok {
				err = NewErr(ErrStepsShape, "shell", k, "got", fmt.Sprintf("%T", raw))
				goto end
			}
			list, err = stringList(items)
			if err != nil {
				err = NewErr(err, "shell", k)
				goto end
			}
			if len(list) > 0 {
				out[sh] = list
			}
		}
	default:
		err = NewErr(ErrStepsShape, "got", fmt.Sprintf("%T", v))
		goto end
	}
	*s = out
end:
	return err
}

// stringList converts a decoded TOML array to strings, refusing any element
// that is not one.
func stringList(items []any) (list []string, err error) {
	list = make([]string, 0, len(items))
	for i, it := range items {
		str, ok := it.(string)
		if !ok {
			err = NewErr(ErrStepsShape, "index", i, "got", fmt.Sprintf("%T", it))
			goto end
		}
		list = append(list, str)
	}
end:
	return list, err
}

// For returns the steps written for sh, or nil.
func (s Steps) For(sh Shell) (steps []string) {
	steps = s[sh]
	return steps
}

// Empty reports whether no shell has a step.
func (s Steps) Empty() (empty bool) {
	for _, list := range s {
		if len(list) > 0 {
			return false
		}
	}
	return true
}

// Missing reports whether the suite has steps but none written for sh: the
// steps exist to prepare the run, so running without them proves nothing.
func (s Steps) Missing(sh Shell) (missing bool) {
	missing = !s.Empty() && len(s.For(sh)) == 0
	return missing
}

// mergeSteps layers base's steps before over's, shell by shell, returning a new
// value that aliases neither input's lists.
func mergeSteps(base, over Steps) (out Steps) {
	if base.Empty() && over.Empty() {
		return over
	}
	out = make(Steps, len(base)+len(over))
	for _, sh := range knownShells {
		list := concatStrings(base.For(sh), over.For(sh))
		if len(list) > 0 {
			out[sh] = slices.Clone(list)
		}
	}
	return out
}
