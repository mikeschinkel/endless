// Package tasktypecmd implements the `endless-go task-type` subcommand: the
// read-only seam through which the Python CLI asks what a task type declares
// (E-2323), as taskstatuscmd is for the status vocabulary.
//
// Python holds no list of types and no fact about one. It asks this command
// whether a type has a property value, which types do, or what the value is —
// so a type or property added in internal/tasktype reaches the Python side
// with no change there.
//
// Touches no database — it is a pure lookup.
//
// Exit codes are load-bearing for `has`:
//
//	0  true, or the verb succeeded
//	1  false (`has` only)
//	2  usage error — unknown verb, property, type, or wrong arity
package tasktypecmd

import (
	"fmt"
	"os"
	"strings"

	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/tasktype"
)

// Run dispatches the `task-type` subcommand's inner verbs.
func Run(args []string) {
	if len(args) == 0 {
		refusal.NoReport(
			"endless-go task-type: no verb given",
			"Pass a verb and retry",
		).Command("task-type").Text(usageText()).Exit(2)
	}
	verb, rest := args[0], args[1:]
	switch verb {
	case "-h", "--help", "help":
		fmt.Fprint(os.Stdout, usageText())
	case "slugs":
		requireArgs(verb, rest, 0)
		for _, s := range tasktype.Slugs() {
			fmt.Println(s)
		}
	case "properties":
		requireArgs(verb, rest, 0)
		for _, n := range tasktype.PropertyNames() {
			fmt.Println(n)
		}
	case "get":
		requireArgs(verb, rest, 2)
		prop := mustProperty(rest[0])
		fmt.Println(prop.Value(mustType(rest[1]).Props()))
	case "has":
		// An empty or unknown slug answers false rather than failing: the
		// caller is often holding the type of a row it read, and an untyped
		// row has no property value, which is a "no", not a fault.
		requireArgs(verb, rest, 3)
		prop := mustProperty(rest[0])
		if prop.Value(tasktype.PropsOf(rest[2])) != rest[1] {
			os.Exit(1)
		}
	case "with":
		requireArgs(verb, rest, 2)
		for _, s := range with(mustProperty(rest[0]), rest[1]) {
			fmt.Println(s)
		}
	case "sql-list":
		requireArgs(verb, rest, 2)
		slugs := with(mustProperty(rest[0]), rest[1])
		quoted := make([]string, len(slugs))
		for i, s := range slugs {
			quoted[i] = "'" + s + "'"
		}
		fmt.Println(strings.Join(quoted, ","))
	default:
		refusal.Report(
			fmt.Sprintf("endless-go task-type: unknown command %q", verb),
			"whether to reinstall endless and endless-go together as a matching pair",
		).Command("task-type").Detail(usageText()).Exit(2)
	}
}

func with(prop tasktype.Property, value string) []string {
	return tasktype.Where(func(p tasktype.Properties) bool { return prop.Value(p) == value })
}

// requireArgs exits 2 when a verb's arity is wrong: the Python wrapper builds
// this argv itself, so wrong arity is the two halves of Endless disagreeing.
func requireArgs(verb string, args []string, want int) {
	if len(args) == want {
		return
	}
	refusal.Faultf("endless-go task-type %s: expected %d argument(s), got %d",
		verb, want, len(args)).
		Command("task-type " + verb).Detail(usageText()).Exit(2)
}

// mustProperty resolves a property name or exits 2: Python asked for a
// property Go does not define, which is drift between the two halves.
func mustProperty(name string) tasktype.Property {
	p, ok := tasktype.LookupProperty(name)
	if !ok {
		refusal.Faultf("endless-go task-type: unknown property %q (known: %s)",
			name, strings.Join(tasktype.PropertyNames(), ", ")).
			Command("task-type").Exit(2)
	}
	return p
}

// mustType resolves a type slug or exits 2.
func mustType(slug string) tasktype.TaskType {
	tt, err := tasktype.Parse(slug)
	if err != nil {
		refusal.From(err).Command("task-type").Exit(2)
	}
	return tt
}

func usageText() string {
	return strings.Join([]string{
		"Usage: endless-go task-type <verb> [args...]",
		"Verbs:",
		"  slugs                          every type's slug, one per line, in id order",
		"  properties                     every property name, one per line",
		"  get <property> <type>          the type's value for the property",
		"  has <property> <value> <type>  exit 0 if the type has that value, 1 if not",
		"  with <property> <value>        the types with that value, one per line",
		"  sql-list <property> <value>    'a','b' — for a SQL IN / NOT IN clause",
		"",
		"Bool properties take the values true and false.",
		"Properties:",
		"  " + strings.Join(tasktype.PropertyNames(), ", "),
		"",
	}, "\n")
}
