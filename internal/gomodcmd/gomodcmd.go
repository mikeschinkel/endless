// Package gomodcmd implements `endless-go gomod` (E-2445), the release checks
// for a Go module. The logic is internal/gomod; this is flags and rendering.
//
//	endless-go gomod next-version [DIR] [--json]
//	endless-go gomod floors MODULE [--root DIR] [--repo URL] [--json]
//	endless-go gomod release-check [DIR] --version vX.Y.Z [--no-test] [--json]
//
// They work on any Go repository, not only on Endless: a repository's
// justfile calls them. Results go to stdout, in text or --json; a refusal goes
// to stderr and exits 1, so a recipe can gate on the exit code alone. None of
// them tags, pushes or starts a release.
package gomodcmd

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strings"
	"text/tabwriter"

	"github.com/mikeschinkel/endless/internal/gomod"
	"github.com/mikeschinkel/endless/internal/refusal"
)

// Run dispatches the `gomod` subcommand.
func Run(args []string) {
	if len(args) == 0 {
		refusal.NoReport(
			"endless-go gomod: no command given",
			"Re-run with one of next-version, floors or release-check",
		).Command("gomod").Text(UsageText()).Exit(2)
	}
	switch args[0] {
	case "next-version":
		runNextVersion(args[1:])
	case "floors":
		runFloors(args[1:])
	case "release-check":
		runReleaseCheck(args[1:])
	case "-h", "--help", "help":
		fmt.Fprint(os.Stdout, UsageText())
	default:
		refusal.NoReport(
			fmt.Sprintf("endless-go gomod: unknown command %q", args[0]),
			"Pick one of the listed commands and retry",
		).Command("gomod").Detail(UsageText()).Exit(2)
	}
}

// UsageText is the group's usage, shared with the guide's reference.
func UsageText() string {
	return strings.Join([]string{
		"Usage: endless-go gomod <command>",
		"Commands:",
		"  next-version [DIR] [--json]",
		"      propose DIR's next version from its API diff against its previous tag",
		"  floors MODULE [--root DIR] [--repo URL] [--json]",
		"      every go.mod under DIR requiring MODULE (or a module under it): version and whether published",
		"  release-check [DIR] --version vX.Y.Z [--no-test] [--json]",
		"      refuse a release of DIR that is not ready to be tagged; runs its tests unless --no-test",
		"DIR defaults to the current directory. Exit 1 means refused; nothing here tags or pushes.",
	}, "\n") + "\n"
}

// parse parses args with fs, allowing positionals before or after flags, and
// returns the positionals. Flag's own parser stops at the first positional,
// which would make `next-version . --json` silently ignore --json.
func parse(fs *refusal.Flags, command, remedy string, args []string) (positional []string) {
	for {
		if err := fs.Parse(args); err != nil {
			fs.ExitOnHelp(err)
			refusal.NoReport(err.Error(), remedy).Command(command).Text(fs.Output()).Exit(2)
		}
		args = fs.Args()
		if len(args) == 0 {
			break
		}
		positional = append(positional, args[0])
		args = args[1:]
	}
	return positional
}

// atMostOneDir returns the optional DIR positional, refusing extras.
func atMostOneDir(command string, positional []string) string {
	switch len(positional) {
	case 0:
		return "."
	case 1:
		return positional[0]
	}
	refusal.NoReport(
		fmt.Sprintf("endless-go gomod %s: takes at most one DIR, got %d arguments", command, len(positional)),
		"Pass a single module directory and retry",
	).Command("gomod " + command).Detail(UsageText()).Exit(2)
	return ""
}

// failed refuses a command that could not run at all. Whose problem it is
// depends on the error: a bad DIR is the caller's, a module that does not load
// at its previous tag is not something a retry fixes.
func failed(command string, err error) {
	refusal.ReportIf(
		fmt.Sprintf("endless-go gomod %s: %v", command, err),
		"the error names an argument you passed (a DIR without a go.mod, a directory outside git)",
		"correct the argument and retry",
		"the module or its repository is in a state only the user can repair",
	).Command("gomod " + command).Exit(1)
}

func writeJSON(v any) {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	if err := enc.Encode(v); err != nil {
		refusal.Fault(err).Command("gomod").Exit(1)
	}
}

func runNextVersion(args []string) {
	fs := refusal.NewFlags("gomod next-version")
	asJSON := fs.Bool("json", false, "print the proposal as JSON")
	dir := atMostOneDir("next-version", parse(fs, "gomod next-version", "Only --json exists here: correct the flag and retry", args))

	p, err := gomod.NextVersion(dir)
	if err != nil {
		failed("next-version", err)
	}
	if *asJSON {
		writeJSON(p)
		return
	}
	writeProposal(os.Stdout, p)
}

func writeProposal(w io.Writer, p *gomod.Proposal) {
	if p.PreviousTag == "" {
		fmt.Fprintf(w, "%s has no previous release tag\n", p.Module)
	} else {
		fmt.Fprintf(w, "%s: %s → HEAD\n", p.Module, p.PreviousTag)
		writeList(w, "Incompatible changes", p.Incompatible)
		writeList(w, "Compatible changes", p.Compatible)
	}
	for _, c := range p.RequireWarnings {
		fmt.Fprintf(w, "warning: require %s moved %s → %s, across a 0.X boundary\n", c.Path, c.From, c.To)
	}
	if p.Uncommitted {
		fmt.Fprintln(w, "warning: the module has uncommitted changes; the diff is of HEAD and does not include them")
	}
	fmt.Fprintf(w, "Proposed: %s (%s)\n", p.Proposed, p.Bump)
}

func writeList(w io.Writer, heading string, items []string) {
	if len(items) == 0 {
		fmt.Fprintf(w, "%s: none\n", heading)
		return
	}
	fmt.Fprintf(w, "%s:\n", heading)
	for _, it := range items {
		fmt.Fprintf(w, "  - %s\n", it)
	}
}

func runFloors(args []string) {
	fs := refusal.NewFlags("gomod floors")
	asJSON := fs.Bool("json", false, "print the floors as JSON")
	root := fs.String("root", ".", "directory scanned for go.mod files")
	repo := fs.String("repo", "", "repository URL holding MODULE's tags (default: guessed from MODULE)")
	positional := parse(fs, "gomod floors", "Only --root DIR, --repo URL and --json exist here: correct the flag and retry", args)
	if len(positional) != 1 {
		refusal.NoReport(
			fmt.Sprintf("endless-go gomod floors: takes exactly one MODULE, got %d arguments", len(positional)),
			"Pass the module path to look for, e.g. github.com/owner/repo, and retry",
		).Command("gomod floors").Detail(UsageText()).Exit(2)
	}

	floors, err := gomod.Floors(gomod.FloorsArgs{Module: positional[0], Root: *root, RepoURL: *repo})
	if err != nil {
		failed("floors", err)
	}
	if *asJSON {
		writeJSON(floors)
	} else {
		writeFloors(os.Stdout, positional[0], floors)
	}

	unpublished := 0
	for _, f := range floors {
		if f.Unpublished() {
			unpublished++
		}
	}
	if unpublished > 0 {
		refusal.Report(
			fmt.Sprintf("endless-go gomod floors: %d of %d requires of %s are not published", unpublished, len(floors), positional[0]),
			"whether to publish those versions or lower the requiring modules' floors",
		).Command("gomod floors").Exit(1)
	}
}

func writeFloors(w io.Writer, module string, floors []gomod.Floor) {
	if len(floors) == 0 {
		fmt.Fprintf(w, "No go.mod requires %s or a module under it\n", module)
		return
	}
	tw := tabwriter.NewWriter(w, 0, 0, 2, ' ', 0)
	fmt.Fprintln(tw, "REQUIRER\tGO.MOD\tREQUIRES\tVERSION\tSTATE")
	for _, f := range floors {
		state := string(f.State)
		if f.State == gomod.StateReplaced {
			state += "; " + string(f.Upstream)
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\n", f.Requirer, f.GoMod, f.Path, f.Version, state)
	}
	_ = tw.Flush()
	for _, f := range floors {
		if f.Unpublished() && f.Detail != "" {
			fmt.Fprintf(w, "%s %s@%s: %s\n", f.GoMod, f.Path, f.Version, f.Detail)
		}
	}
}

func runReleaseCheck(args []string) {
	fs := refusal.NewFlags("gomod release-check")
	asJSON := fs.Bool("json", false, "print the readiness as JSON")
	version := fs.String("version", "", "the version to release, vX.Y.Z (required)")
	noTest := fs.Bool("no-test", false, "skip go test")
	dir := atMostOneDir("release-check", parse(fs, "gomod release-check",
		"Only --version vX.Y.Z, --no-test and --json exist here: correct the flag and retry", args))
	if *version == "" {
		refusal.NoReport(
			"endless-go gomod release-check: --version is required",
			"Pass the version to release, e.g. --version v0.7.0, and retry",
		).Command("gomod release-check").Detail(fs.Defaults()).Exit(2)
	}

	r, err := gomod.ReleaseCheck(gomod.ReleaseArgs{Dir: dir, Version: *version, NoTest: *noTest})
	if err != nil {
		failed("release-check", err)
	}
	if *asJSON {
		writeJSON(r)
	} else {
		writeReadiness(os.Stdout, r)
	}
	if !r.Ready {
		refusal.Report(
			fmt.Sprintf("endless-go gomod release-check: %s is not ready to release — %d check(s) failed", r.Tag, len(r.Failures)),
			"which of the listed failures to fix before releasing",
		).Command("gomod release-check").Exit(1)
	}
}

func writeReadiness(w io.Writer, r *gomod.Readiness) {
	fmt.Fprintf(w, "%s: release %s\n", r.Module, r.Tag)
	if r.Proposal != nil {
		writeProposal(w, r.Proposal)
	}
	for _, msg := range r.Warnings {
		fmt.Fprintf(w, "warning: %s\n", msg)
	}
	for _, t := range r.Tests {
		verdict := "passed"
		if !t.Passed {
			verdict = "FAILED"
		}
		dir := t.Dir
		if dir == "" || dir == "." {
			dir = "(module root)"
		}
		fmt.Fprintf(w, "go test ./... in %s: %s\n", dir, verdict)
	}
	if r.TestsSkipped != "" {
		fmt.Fprintf(w, "Tests skipped: %s\n", r.TestsSkipped)
	}
	if r.Ready {
		fmt.Fprintf(w, "Ready: %s can be released\n", r.Tag)
		return
	}
	fmt.Fprintf(w, "Not ready — %d failure(s):\n", len(r.Failures))
	for _, f := range r.Failures {
		fmt.Fprintf(w, "  [%s] %s\n", f.Check, f.Message)
		if f.Detail != "" {
			for line := range strings.SplitSeq(f.Detail, "\n") {
				fmt.Fprintf(w, "      %s\n", line)
			}
		}
	}
}
