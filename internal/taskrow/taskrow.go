// Package taskrow is the task-row vocabulary `session status` and `project
// status` share (E-2156): the action glyphs and their labels, the rule mapping a
// task's status to its action, the type letter, the phase character, the fixed
// row prefix, and the legend fit.
//
// Two views drawing the same task should draw the same row. Before this package
// each view carried its own glyph table and its own type and phase columns, and
// they had already drifted — `session status` wore the should-never-happen ⁇ on
// every `unreviewed` task, while `project status` had its own glyph for it. One table
// means a glyph added for one view is a glyph the other already knows.
//
// What stays with each view is what genuinely differs: which DECORATIONS
// outrank a status (session status's ● this / ↑ parent / ↩ from describe a
// viewing session; project status has none), the extra columns each draws, and
// the order rows are listed in.
package taskrow

import (
	"fmt"
	"strings"

	"github.com/mattn/go-runewidth"

	"github.com/mikeschinkel/endless/internal/taskstatus"
	"github.com/mikeschinkel/endless/internal/tasktype"
)

// Action is a row's primary classification. Declaration order is legend order,
// and `session status` also sorts by it, so a new member goes where it should
// rank rather than at the end.
type Action int

const (
	// This, Parent and From are `session status`'s session-relative
	// decorations: the viewing session's own task, its task-tree parent, and the
	// task of the session that spawned it. No other view has a viewing session,
	// so no other view produces them.
	This Action = iota
	Parent
	From
	// Waiting: a live session on the task is blocked on a permission prompt. It
	// is Doing at a higher urgency — the same fact, needing the user — which is
	// why it ranks immediately above it.
	Waiting
	// Doing: a live session holds the task.
	Doing
	// Primed: a live session read the task in ahead of need and is holding for
	// the user (E-1994). The task itself has not started — it is still
	// `submitted`, `ready` or `unplanned` — so without this a primed task reads
	// as one more plan to approve, and the session waiting on it is invisible.
	// Ranked right after Doing: a session is there, and it wants nothing until
	// the user is ready. ◇ is U+25C7, the session state's own glyph.
	Primed
	// Do: a `ready` task — reviewed, waiting to start — with no question
	// waiting on the user.
	Do
	// Answer: a `ready` task with a question waiting on the user (E-2280). The
	// plan is approved; the answers are what stands between it and ▶ do. Spawn
	// refuses it unless told --allow-open-questions. ¿ (U+00BF) is Latin-1 and
	// one column in every font, like ».
	Answer
	// Review: a `submitted` task — a plan waiting for the user's review. Its
	// label is "approve", the act `task approve` performs, because "review"
	// belongs to Read (E-2156). Spawn
	// and claim accept it exactly as they accept `ready` (E-2200: the plan and
	// open questions are the whole gate); approval is an optional review record,
	// and this glyph is where that record shows. It gets its own ⚑ glyph rather
	// than folding into Do (▶), so a row separates "reviewed, ready to spawn" from
	// "plan not yet reviewed". Ranked right after Do so it reads "here's what's
	// been reviewed, then here's what's one review away". ⚑ is U+2691 BLACK FLAG
	// (E-1765). E-2280: only when no question is waiting on the user; with one,
	// it is ⚐ act.
	Review
	// Act: a `submitted` task with a question waiting on the user (E-2280) —
	// both acts are the user's: approve the plan and answer. ⚐ (U+2690 WHITE
	// FLAG) pairs with ⚑ approve.
	Act
	// Plan: a task with no usable plan — `unplanned` or `revisit`.
	Plan
	// Verify: an `unverified` task, implementation awaiting the user's verdict.
	Verify
	// Read: an `unreviewed` task — a research or brainstorm outcome delivered and
	// awaiting the user's review. Distinct from Verify because the act is
	// different: read a document, not run a command. » (U+00BB) is Latin-1 and
	// one column in every font; ☰ (U+2630), its first glyph, rendered wider than
	// one column in real terminals.
	Read
	// Orphan: an `underway` task with no live session on it — claimed work that
	// has stalled.
	Orphan
	// PostLand: a `landed` task (E-2444) — merged, with post-land plan items
	// still open: work that needs the landed, installed result. It outranks
	// Shipped because something is still owed. ⊡ is U+22A1 SQUARED DOT
	// OPERATOR, one column.
	PostLand
	// Awaiting: an `awaiting` task (E-2787) — its work was submitted to
	// someone outside Endless (a pull request for the user's team, or a
	// maintainer upstream), and it waits on them to merge or close it. Below
	// PostLand: nothing is owed here until they answer. ⧗ is U+29D7 BLACK
	// HOURGLASS, the status's own glyph, one column.
	Awaiting
	// Shipped: the task's work has shipped (ED-1638) — it has landed at least
	// once (E-1693), or it is a `completed` research or brainstorm task, whose
	// deliverable is outcome text that never lands. ⏚ is U+23DA EARTH GROUND,
	// "landed/grounded". E-1750 split it out of the old ⁇ catch-all; E-2444
	// relabeled it from "landed", which is now a status of its own.
	Shipped
	// Unknown: a status Classify does not recognize — a should-never-happen
	// net (every real status is handled), so ⁇ (U+2047) in a legend flags an
	// unhandled status slipping through.
	Unknown
	// Done: a terminal-status task (confirmed/assumed/declined/obsolete/
	// completed) whose work never landed — E-1871. Before it, such rows fell
	// through to Unknown, so the most ordinary rows in the database wore ⁇ and
	// drowned out its diagnostic value. ⇥ is U+21E5 RIGHTWARDS ARROW TO BAR.
	//
	// ⏚ shipped WINS over ⇥ (see Classify), so ⇥ marks only closed work that
	// never shipped — the informative case. Last in rank: an unhandled status
	// deserves more prominence than a finished task.
	Done
)

// meta is the one glyph table, indexed by Action. Every glyph measures one
// column (asserted in TestGlyphsAreSingleWidth), which is what keeps the fixed
// row prefix aligned.
var meta = [...]struct{ icon, label string }{
	This:     {"●", "this"},
	Parent:   {"↑", "parent"},
	From:     {"↩", "from"},
	Waiting:  {"⚠", "waiting"},
	Doing:    {"⟳", "doing"},
	Primed:   {"◇", "primed"},
	Do:       {"▶", "do"},
	Answer:   {"¿", "answer"},
	Review:   {"⚑", "approve"},
	Act:      {"⚐", "act"},
	Plan:     {"✎", "plan"},
	Verify:   {"☑", "verify"},
	Read:     {"»", "review"},
	Orphan:   {"◷", "orphan"},
	PostLand: {"⊡", "post-land"},
	Awaiting: {"⧗", "awaiting"},
	Shipped:  {"⏚", "shipped"},
	Unknown:  {"⁇", "unknown"},
	Done:     {"⇥", "closed"},
}

// Count is the number of actions, for callers that keep a per-action array.
const Count = len(meta)

func (a Action) Icon() string  { return meta[a].icon }
func (a Action) Label() string { return meta[a].label }

// Actions is every action in declaration order.
func Actions() []Action {
	out := make([]Action, Count)
	for i := range out {
		out[i] = Action(i)
	}
	return out
}

// Classify maps a task's own facts to its action, below whatever decorations a
// view applies first. A `landed` status outranks everything (⊡: work is still
// owed after the land), shipped outranks a terminal status (⏚ over ⇥, so ⇥
// marks only closed work that never shipped), and a terminal status outranks
// the status switch. landed says the task has a landing record. unanswered (a
// question waiting on the user, E-2280) splits a reviewed task between ▶ do and
// ¿ answer, and one awaiting review between ⚑ approve and ⚐ act.
func Classify(status, typeSlug string, landed, unanswered bool) Action {
	if status == taskstatus.Landed {
		return PostLand
	}
	if status == taskstatus.Awaiting {
		return Awaiting
	}
	if IsShipped(status, typeSlug, landed) {
		return Shipped
	}
	if IsTerminal(status) {
		return Done
	}
	switch status {
	case "ready":
		if unanswered {
			return Answer
		}
		return Do
	case "submitted":
		if unanswered {
			return Act
		}
		return Review
	case "unplanned", "needs_plan", "revisit":
		return Plan
	case "verify", "unverified":
		return Verify
	case "unreviewed":
		return Read
	case "underway", "in_progress":
		return Orphan
	default:
		return Unknown
	}
}

// IsShipped is ED-1638's definition: a task's work has landed at least once, or
// it is a research or brainstorm task whose outcome was accepted (`completed`).
func IsShipped(status, typeSlug string, landed bool) bool {
	if landed {
		return true
	}
	// E-2787: merged work shipped into the receiver's branch, not this one,
	// so it has no landing record of its own.
	if status == taskstatus.Merged {
		return true
	}
	return status == taskstatus.Completed && tasktype.PropsOf(typeSlug).Deliverable == tasktype.DeliverableOutcome
}

// IsTerminal reports whether a status is a terminus rather than a verb.
func IsTerminal(status string) bool {
	return taskstatus.Has(taskstatus.Terminal, status)
}

// TypeLetter is the single-column task-type indicator: the type's own Letter
// (E-2710), or T for an empty or unknown slug.
func TypeLetter(slug string) string {
	tt, err := tasktype.Parse(slug)
	if err != nil {
		return "T"
	}
	return tt.Letter()
}

// PhaseChar is the single-column phase indicator: ✓ for a terminal task, else
// one character per phase.
func PhaseChar(phase string, terminal bool) string {
	if terminal {
		return "✓"
	}
	switch phase {
	case "urgent":
		return "!"
	case "now":
		return "1"
	case "next":
		return "2"
	case "later":
		return "3"
	case "maybe":
		return "?"
	default:
		return " "
	}
}

// PrefixWidth is the fixed left block's width: action glyph, space, type
// letter, a one-column mark, a six-wide id, space, phase character, space.
const PrefixWidth = 13

// Prefix renders the fixed left block. mark is the one-column slot between the
// type letter and the id — `session status` puts its unsettled marker there; a
// view with nothing to say passes a space, which also keeps the letter from
// abutting the id. id is already padded to six columns (it may carry color
// escapes outside the padding, which is why it is not padded here).
func Prefix(a Action, typeSlug, mark, id, phase string) string {
	return fmt.Sprintf("%s %s%s%s %s ", a.Icon(), TypeLetter(typeSlug), mark, id, phase)
}

// PadID renders a task id as `E-NNN` padded to its six-column slot.
func PadID(id int64) string {
	return fmt.Sprintf("%-6s", fmt.Sprintf("E-%d", id))
}

// LegendEntry is one glyph and its label in a legend line.
type LegendEntry struct{ Icon, Label string }

// JoinLegend renders entries as icon+sep+label, separated by between.
func JoinLegend(entries []LegendEntry, sep, between string) string {
	parts := make([]string, 0, len(entries))
	for _, e := range entries {
		parts = append(parts, e.Icon+sep+e.Label)
	}
	return strings.Join(parts, between)
}

// FitLegend fits a legend to cols (E-2188) rather than leaving it to
// soft-wrap: the NORMAL form (`<icon> <label>`, two spaces apart) when it fits,
// the COMPACT form (`<icon><label>`, one space apart) when only that fits, and
// the normal form again — wrapping — when neither does, since a legend that
// must wrap anyway should wrap in the easier-to-read form. prefix is text that
// leads the line (a project name, say) and counts toward the width.
//
// Never truncated: cutting the legend off drops the meaning of glyphs that are
// on screen.
func FitLegend(prefix string, entries []LegendEntry, cols int) string {
	normal := prefix + JoinLegend(entries, " ", "  ")
	if runewidth.StringWidth(normal) <= cols {
		return normal
	}
	if compact := prefix + JoinLegend(entries, "", " "); runewidth.StringWidth(compact) <= cols {
		return compact
	}
	return normal
}
