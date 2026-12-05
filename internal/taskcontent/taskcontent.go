// Package taskcontent defines the Name Go enum: the closed set of content kinds
// a task can carry, each stored as one row of the task_content table (E-1531).
//
// task_content.name is a TEXT column holding Slug(), the way tasks.status holds
// a taskstatus slug — so, like taskstatus and unlike tasktype, there is no
// mirror table and no VerifyIntegrity. The enum is the vocabulary; the column
// stores its tokens.
//
// THE CONVENTION, which is what is settled — not the list. A content kind is one
// lowercase single-token name, and that one token is used everywhere the kind
// appears: task_content.name, the CLI flag (`--plan`), the document mirror's
// file stem (`plan.md`), and the Agent Folio Format `Name` header. No mapping
// between vocabularies exists, so none can drift.
//
// Adding a kind is adding a constant here, in display order. Nothing else in
// the schema changes: a new name is an INSERT, not a migration. What does not
// follow for free is POLICY — which task types a kind is offered on, what the
// surface word is — and that is deliberately not decided here (E-1991).
//
// The package lives outside internal/events and internal/monitor so both can
// depend on it without a cycle.
package taskcontent

import (
	"fmt"
	"strings"
)

// Name is one content kind a task can carry.
type Name int

// The constants are declared in DISPLAY order, and All returns them that way:
// `task show` renders a task's content sections in this order. Justification
// comes first: only research and brainstorm tasks carry one — why the work
// cannot be inline in a do-task (E-1562) — and those deliver findings rather
// than being implemented, so it never displaces Context from its place on an
// implementation task. Context follows because it is background — why the task
// exists, how things work today, the evidence — and every kind declared up to
// and including it renders directly after the description (E-1993). Analysis
// precedes Plan because it is the pre-plan design content (E-999); Outcome is
// the deliverable and Reason why the task ended, so they follow the work they
// describe.
//
// Brief (E-2664) follows Justification: it is what the task asks for — the
// objective, the context a session needs, and success criteria where the user
// stated them — written by whoever files a plan, research or brainstorm task,
// which a session starts from in place of a plan. Context stays background.
// Appended to the iota list rather than inserted, so no existing constant's
// value moves; display order is `all`'s, not the constants'.
//
// Denial (E-2787) is what the external party wrote when they closed a
// submitted pull request without merging it: the maintainer's or team's own
// words, kept apart from Reason, which is the user's. It follows Reason.
const (
	Justification Name = iota + 1
	Context
	Analysis
	Plan
	Outcome
	Reason
	Notes
	Brief
	Denial
)

// all is the canonical set in display order.
var all = []Name{Justification, Brief, Context, Analysis, Plan, Outcome, Reason, Denial, Notes}

// slugs is the stored token per kind: task_content.name, the CLI flag, and the
// mirror file stem.
var slugs = map[Name]string{
	Justification: "justification",
	Context:       "context",
	Analysis:      "analysis",
	Plan:          "plan",
	Outcome:       "outcome",
	Reason:        "reason",
	Notes:         "notes",
	Brief:         "brief",
	Denial:        "denial",
}

// labels is the human display string per kind — the heading a task's section
// renders under.
var labels = map[Name]string{
	Justification: "Justification",
	Context:       "Context",
	Analysis:      "Analysis",
	Plan:          "Plan",
	Outcome:       "Outcome",
	Reason:        "Reason",
	Notes:         "Notes",
	Brief:         "Brief",
	Denial:        "Denial",
}

// String returns the human label ("Plan"), the heading a section renders
// under. Use Slug for the stored token.
func (n Name) String() string {
	if l, ok := labels[n]; ok {
		return l
	}
	return fmt.Sprintf("Name(%d)", int(n))
}

// Slug returns the stored token ("plan"): task_content.name, the CLI flag and
// the mirror file stem.
func (n Name) Slug() string {
	return slugs[n]
}

// Parse resolves a stored token to its Name. The error names every valid token.
func Parse(s string) (Name, error) {
	for _, n := range all {
		if slugs[n] == s {
			return n, nil
		}
	}
	return 0, fmt.Errorf("taskcontent: invalid content name %q (valid: %s)",
		s, strings.Join(Slugs(), ", "))
}

// All returns every kind in display order.
func All() []Name {
	return append([]Name(nil), all...)
}

// Slugs returns every stored token in display order.
func Slugs() []string {
	out := make([]string, len(all))
	for i, n := range all {
		out[i] = slugs[n]
	}
	return out
}
