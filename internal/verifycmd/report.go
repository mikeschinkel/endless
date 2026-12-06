package verifycmd

import (
	"bytes"
	"fmt"
	"io"
	"os"
	"strings"

	"github.com/mattn/go-runewidth"

	"github.com/mikeschinkel/endless/internal/verify"
	"github.com/mikeschinkel/go-dt"
)

// fmtCheckReport is the intermediate report filename for check i (where a
// file-emitting runner like pytest writes its native stream).
func fmtCheckReport(i int) string {
	return fmt.Sprintf("check-%d.json", i)
}

// mergeResults merges the per-check CTRF reports into one report (summary counts
// summed, tests concatenated in order) via the E-1604 writer.
func mergeResults(results []checkResult) (merged *verify.Report) {
	var reports []*verify.Report

	reports = make([]*verify.Report, len(results))
	for i, r := range results {
		reports[i] = r.report
	}
	merged = verify.MergeReports(reports...)
	return merged
}

// ReportFileSuffix ends every per-run report's filename, in the cache and
// wherever a caller moves it. The stem in front of it is the run's UTC
// timestamp (ReportTimeLayout), so names sort in run order.
const ReportFileSuffix = ".ctrf.json"

// ReportTimeLayout is the UTC timestamp that names one run's report. Microsecond
// precision, so two runs started in the same second still get two files: an
// earlier run's report is never overwritten by a later one (E-2243).
const ReportTimeLayout = "20060102T150405.000000Z"

// reportDir is the per-task directory every run's report is written into,
// under the user cache dir (~/.cache/endless/verify/<id>/ on Linux). It
// persists across runs and is independent of the ephemeral per-run temp dir.
func reportDir(id string) (dir dt.DirPath, err error) {
	var cacheDir string

	cacheDir, err = os.UserCacheDir()
	if err != nil {
		err = NewErr(ErrWritingCTRF, err)
		goto end
	}
	dir = dt.DirPath(cacheDir).Join("endless", "verify", id)
end:
	return dir, err
}

// writeCTRF writes the merged CTRF report to a new file named for this run,
// <reportDir>/<stem>.ctrf.json, and returns its path (E-2243). The stem is the
// run's UTC timestamp, followed by "-<target>" when the suite declares targets
// beyond local (E-2756), so every target of one run shares its timestamp.
//
// One file per run, never a fixed name: a failed run's report is what a person
// diagnoses from, so a later run must not overwrite it. What happens to the
// files afterwards is not the runner's business — it knows nothing about git.
// `endless task verify` moves a passing run's report onto main and clears the
// task's earlier ones; a failing run's report stays here.
func writeCTRF(id, stem string, r *verify.Report) (fp dt.Filepath, err error) {
	var dir dt.DirPath
	var buf bytes.Buffer

	dir, err = reportDir(id)
	if err != nil {
		goto end
	}
	err = dir.MkdirAll(0o755)
	if err != nil {
		err = NewErr(ErrWritingCTRF, err, "dir", dir)
		goto end
	}
	err = r.Write(&buf)
	if err != nil {
		err = NewErr(ErrWritingCTRF, err)
		goto end
	}
	fp = dt.FilepathJoin(dir, stem+ReportFileSuffix)
	err = fp.WriteFile(buf.Bytes(), 0o644)
	if err != nil {
		err = NewErr(ErrWritingCTRF, err, "filepath", fp)
		goto end
	}
end:
	return fp, err
}

// printSummary writes the human-readable pass/fail summary to stdout: one line
// per check, the merged verdict, and — on a failing run only — the CTRF report
// path.
//
// A passing run prints no `CTRF:` line because its report does not stay where
// it was written: `endless task verify` moves it and names where it landed.
// Printing the cache path too would name a file that is gone a moment later.
func printSummary(w io.Writer, title string, results []checkResult, merged *verify.Report, ctrfPath dt.Filepath) {
	var s verify.Summary
	var mark, verdict string
	var width int

	width = 8
	for _, r := range results {
		width = max(width, runewidth.StringWidth(r.label))
	}

	fmt.Fprintf(w, "verify %s — %d check(s)\n", title, len(results))
	for _, r := range results {
		cs := r.report.Results.Summary
		mark = "✓"
		if cs.Failed > 0 || cs.Tests == 0 {
			mark = "✗"
		}
		fmt.Fprintf(w, "  %s %s %s\n", mark, runewidth.FillRight(r.label, width), countsLine(cs))
		if !r.echoed {
			printFailures(w, r.report)
		}
	}

	s = merged.Results.Summary
	fmt.Fprintln(w, "  "+strings.Repeat("─", 5))
	verdict = "PASSED"
	if s.Failed > 0 || s.Tests == 0 {
		verdict = "FAILED"
	}
	fmt.Fprintf(w, "%s: %s\n", verdict, countsLine(s))
	if verdict == "FAILED" {
		fmt.Fprintf(w, "CTRF: %s\n", displayPath(string(ctrfPath)))
	}
}

// failureLines caps how much of one failed test's message the summary prints;
// the CTRF report holds all of it.
const failureLines = 20

// printFailures prints each failed test of a check under its summary line: the
// test's name, then its message indented, capped at failureLines. Without it a
// failing shell check says only that it failed, and why is in a JSON file.
func printFailures(w io.Writer, r *verify.Report) {
	var lines []string

	for _, t := range r.Results.Tests {
		if t.Status != verify.StatusFailed {
			continue
		}
		fmt.Fprintf(w, "      ✗ %s\n", t.Name)
		if t.Message == "" {
			continue
		}
		lines = strings.Split(t.Message, "\n")
		if len(lines) > failureLines {
			lines = append(lines[:failureLines], fmt.Sprintf("… %d more line(s) in the CTRF report", len(lines)-failureLines))
		}
		for _, line := range lines {
			fmt.Fprintf(w, "        %s\n", line)
		}
	}
}

// countsLine renders a summary's counts, failures first when present, always
// ending with the total test count.
func countsLine(s verify.Summary) (line string) {
	var parts []string

	if s.Failed > 0 {
		parts = append(parts, fmt.Sprintf("%d failed", s.Failed))
	}
	parts = append(parts, fmt.Sprintf("%d passed", s.Passed))
	if s.Skipped > 0 {
		parts = append(parts, fmt.Sprintf("%d skipped", s.Skipped))
	}
	if s.Pending > 0 {
		parts = append(parts, fmt.Sprintf("%d pending", s.Pending))
	}
	line = strings.Join(parts, ", ") + fmt.Sprintf(" (%d tests)", s.Tests)
	return line
}
