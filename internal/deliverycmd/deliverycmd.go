// Package deliverycmd implements `endless-go delivery`: the read-only seam
// through which the Python CLI asks what a delivery declares (E-2787), as
// tasktypecmd is for task types. Python holds no list of deliveries and no
// fact about one.
//
// Touches no database: a pure lookup.
//
// Exit codes: 0 success, 2 usage error (unknown verb, property, delivery or
// wrong arity).
package deliverycmd

import (
	"fmt"
	"os"
	"strings"

	"github.com/mikeschinkel/endless/internal/delivery"
	"github.com/mikeschinkel/endless/internal/refusal"
)

// Run dispatches the `delivery` subcommand's verbs.
func Run(args []string) {
	if len(args) == 0 {
		refusal.NoReport("endless-go delivery: no verb given", "Pass a verb and retry").
			Command("delivery").Text(usageText()).Exit(2)
	}
	verb, rest := args[0], args[1:]
	switch verb {
	case "-h", "--help", "help":
		fmt.Fprint(os.Stdout, usageText())
	case "slugs":
		requireArgs(verb, rest, 0)
		for _, s := range delivery.Slugs() {
			fmt.Println(s)
		}
	case "properties":
		requireArgs(verb, rest, 0)
		for _, n := range delivery.PropertyNames() {
			fmt.Println(n)
		}
	case "get":
		requireArgs(verb, rest, 2)
		prop := mustProperty(rest[0])
		d, err := delivery.Parse(rest[1])
		if err != nil {
			refusal.From(err).Command("delivery").Exit(2)
		}
		fmt.Println(prop.Value(d.Props()))
	case "with":
		requireArgs(verb, rest, 2)
		prop := mustProperty(rest[0])
		for _, s := range delivery.Where(func(p delivery.Properties) bool { return prop.Value(p) == rest[1] }) {
			fmt.Println(s)
		}
	default:
		refusal.Report(
			fmt.Sprintf("endless-go delivery: unknown command %q", verb),
			"whether to reinstall endless and endless-go together as a matching pair",
		).Command("delivery").Detail(usageText()).Exit(2)
	}
}

func requireArgs(verb string, args []string, want int) {
	if len(args) == want {
		return
	}
	refusal.Faultf("endless-go delivery %s: expected %d argument(s), got %d", verb, want, len(args)).
		Command("delivery " + verb).Detail(usageText()).Exit(2)
}

func mustProperty(name string) delivery.Property {
	p, ok := delivery.LookupProperty(name)
	if !ok {
		refusal.Faultf("endless-go delivery: unknown property %q (known: %s)",
			name, strings.Join(delivery.PropertyNames(), ", ")).
			Command("delivery").Exit(2)
	}
	return p
}

func usageText() string {
	return strings.Join([]string{
		"Usage: endless-go delivery <verb> [args...]",
		"Verbs:",
		"  slugs                        every delivery's slug, one per line, in id order",
		"  properties                   every property name, one per line",
		"  get <property> <delivery>    the delivery's value for the property",
		"  with <property> <value>      the deliveries with that value, one per line",
		"",
		"Bool properties take the values true and false.",
		"Properties:",
		"  " + strings.Join(delivery.PropertyNames(), ", "),
		"",
	}, "\n")
}
