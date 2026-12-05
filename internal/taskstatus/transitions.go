package taskstatus

// Transition table for the task status lifecycle (E-2018).
//
// This table is the SOURCE. `docs/status-lifecycle.mmd` is rendered from it by
// `endless-go task-status lifecycle`, and README.md and docs/guide/index.md
// embed that file byte-identically. Drift between the rule and the picture
// stops being something a test detects and becomes something that cannot
// happen — the same inversion `just guide-index` already runs for the guide's
// command cross-reference.
//
// It was authored the other way round first, and that is why it is authored
// this way now. Parsing the hand-written diagram is genuinely deterministic —
// `A --> B: label` is a tiny regular subset — but measuring the diagram showed
// it was never complete enough to derive from: `blocked` had no node at all,
// and `completed` had no INBOUND edge, so a diagram-derived guard would have
// refused the very transition that closed E-1817, the task that filed this one.
// Both gaps were artifacts of hand-maintenance, and generating the picture is
// what retires the whole class.
//
// Two columns the diagram cannot carry, which is the other half of the
// argument:
//
//   - Actor. The diagram encodes it as prose in the edge labels — "user
//     approves", "session claims", "agent submits". Consistent enough to be a
//     grammar, but a grammar in a picture is a DSL wearing mermaid syntax.
//     Here it is a column, and the rendered label is the actor followed by the
//     transition's own predicate, so the prose CANNOT disagree with the rule.
//   - Types. `unverified → confirmed` is the implementation lane; `→ completed`
//     is the findings lane. One diagram, several lifecycles.
//
// # What this table does and does not govern
//
// It governs `task update --status`, which reaches execTaskFieldsUpdated.
// The other status writers each already encode their own single legal edge —
// `task submit`, `task approve`, `task claim`, `task confirm`, `task assume`,
// `task decline` all emit `task.status_changed` or `task.claimed`, and routing
// them through this table is a simplification, not a fix. Epic status is
// DERIVED from children (E-1541) and written directly, so it is not modelled
// here at all: an epic can arrive at any of its ladder's statuses from any
// other, and drawing that would be drawing the derivation algorithm, not a
// lifecycle.
//
// # Authoring rule
//
// Be honest, not aspirational. An edge the CLI takes today belongs here even
// when it reads oddly (declining work already reported, for instance, is
// something `task update --status declined` does and E-1956 deliberately left
// alone). The failure mode this accepts is a legal-but-unwritten edge stranding
// a caller; the mitigation is that the diagram is rendered FROM here, so a
// missing edge is visible in the picture everyone already reads rather than
// hidden in a Go literal.

import (
	"fmt"
	"slices"
	"strings"

	"github.com/mikeschinkel/endless/internal/delivery"
	"github.com/mikeschinkel/endless/internal/tasktype"
)

// Actor names who may take a transition. It is the SUBJECT of the rendered
// edge label, which is what keeps the picture's prose and the table's rule the
// same fact rather than two facts that must agree.
type Actor int

const (
	// ActorUser is a person deciding: approving, verifying, reopening.
	ActorUser Actor = iota

	// ActorAgent is a Claude session acting on its own judgment about a task —
	// submitting, believing work done. Distinct from ActorSession, which is
	// about holding the task, not judging it.
	ActorAgent

	// ActorSession is the session that HOLDS the task, moving its own work
	// along. These are the transitions the actor-reality half of the guard
	// polices (internal/events/status_transition.go).
	ActorSession

	// ActorSystem is Endless itself, transitioning a task as a consequence of
	// some other edit — the plan-edit reset. No human or agent names these
	// statuses; they are inferred.
	ActorSystem
)

// String returns the lowercase slug, which is also the word the rendered
// mermaid label opens with.
func (a Actor) String() string {
	switch a {
	case ActorUser:
		return "user"
	case ActorAgent:
		return "agent"
	case ActorSession:
		return "session"
	case ActorSystem:
		return "system"
	default:
		return fmt.Sprintf("Actor(%d)", int(a))
	}
}

// Transition is one legal edge of the lifecycle.
type Transition struct {
	// From and To are the statuses. Both must be in the vocabulary; the tests
	// assert it, which is what makes a renamed status a build-time failure
	// rather than a silently unreachable state.
	From, To Status

	// Actor is who may take the edge, and the subject of the rendered label.
	Actor Actor

	// Types restricts the edge to certain task types. EMPTY MEANS EVERY TYPE,
	// which is the common case — only the verification lane is type-specific.
	// A new task type therefore inherits every general edge and is excluded
	// only from the lanes that name types explicitly; TestEveryTypeCanFinish
	// is what catches a type left with no way to reach a terminal status.
	Types []tasktype.TaskType

	// Deliveries restricts the edge to tasks whose resolved delivery is one of
	// these (E-2787). EMPTY MEANS EVERY DELIVERY. Like Types, each list is
	// derived from what deliveries declare (delivery.InWhere), never written
	// as names, so a new delivery takes the edges its properties choose.
	Deliveries []delivery.Delivery

	// Label is the PREDICATE of the rendered edge label — the actor supplies
	// the subject. "approves" renders as "user approves". Never repeat the
	// actor here; TestLabelDoesNotRepeatItsActor refuses it.
	Label string
}

// implementation is the verification lane's type restriction: the two types
// whose deliverable is behavior a user can test. research, epic and brainstorm
// terminate via `completed --outcome` instead (ED-1502, ED-1516, E-1577/E-1579),
// and Python's _type_forbidden_statuses refuses them the same three statuses at
// the CLI boundary with a message that names the remedy.
//
// E-2687 added `release`: a release lands what it prepares and is settled by
// use like any other shipped work, so it travels the same lane.
//
// E-2323: each list is the types whose declared done signal and acceptance put
// them in that lane (tasktype.Lane), never a list of names, so a new type
// travels the lane its properties choose.
var implementation = tasktype.InLane(tasktype.LaneVerification)

// review and completion split the FINDINGS lane by type (E-2016). The findings lane
// is for work whose deliverable IS an outcome text; the verification lane
// (unverified → confirmed/assumed, restricted to `implementation`) is its
// complement for work whose deliverable is testable behavior. Every type
// finishes via exactly one of the two — TestEveryTypeFinishesViaExactlyOneLane.
//
// `review` is the two types whose deliverable is a written outcome that nobody
// downstream catches wrong: research and brainstorm. They route through
// `unreviewed`, so a self-declared finish is not the last word. E-1817 is why —
// a research task whose outcome changed materially through five rounds of the
// user's correction AFTER the session had marked it completed.
//
// `completion` reaches `completed` in one step, and is now epic-only. Epic status is
// DERIVED from children (E-1541) and written directly, so an epic does not
// travel this table in practice; the edge exists so the invariant test sees a
// route to `completed` for it.
//
// E-1658 removed `todo`/`bugfix` from `direct` (now `completion`). The lane used to be verb-gated
// so "an audit typed `todo`" could finish here, but E-1658 gates a task's type
// against its title verb's CATEGORY at creation: a `todo` can no longer carry an
// investigation verb, so an implementation type has no findings deliverable and
// terminates via the verification lane, never `completed`. That makes
// completed-eligibility a TYPE rule rather than a verb one — the verb is a
// creation-time nudge, not a status gate.
var (
	review     = tasktype.InLane(tasktype.LaneReview)
	completion = tasktype.InLane(tasktype.LaneCompletion)
)

// mergesLocally and submitsExternally split the end of the verification lane
// by delivery (E-2787): work that `worktree land` merges into this project,
// and work that `worktree push` submits to someone outside Endless, who merges
// or closes it while the task waits in `awaiting`.
var (
	mergesLocally     = delivery.InWhere(func(p delivery.Properties) bool { return p.MergesLocally })
	submitsExternally = delivery.InWhere(func(p delivery.Properties) bool { return p.SubmitsExternally })
)

// Subject is what an edge's restrictions are checked against: the task's
// type and its resolved delivery. A zero Delivery matches only edges that
// name no delivery.
type Subject struct {
	Type     tasktype.TaskType
	Delivery delivery.Delivery
}

// SubjectOf is a Subject with the type's default delivery: what a task gets
// when neither it nor its project names one.
func SubjectOf(tt tasktype.TaskType) Subject {
	return Subject{Type: tt, Delivery: tt.Props().DefaultDelivery}
}

// String names the subject for messages: the type, and its delivery when it
// is not the type's default ("todo with delivery pr").
func (s Subject) String() string {
	if s.Delivery == 0 || s.Delivery == s.Type.Props().DefaultDelivery {
		return s.Type.String()
	}
	return s.Type.String() + " with delivery " + s.Delivery.String()
}

// transitionGroup is one readable band of the table. The bands, in order, ARE
// the reading order of the generated diagram — entry, happy path, reopening,
// terminal — and each renders as a `%%` comment above its edges, which is what
// keeps a forty-edge picture legible.
type transitionGroup struct {
	Name        string
	Transitions []Transition
}

// EntryStatuses are where a newly filed task starts, and the targets of the
// diagram's `[*] -->` edges. `task add` writes one directly, so they are not
// transitions: `unplanned` for a task filed without a plan, `submitted` for one
// filed with a plan attached (E-1993).
//
// There is no triage step between filing and these any more. `untriaged` held
// a task until something judged whether its description was a sufficient spec;
// with a plan required to spawn, no description ever is, so neither the
// judgment nor the status survives.
var EntryStatuses = []Status{Unplanned, Submitted}

// transitionGroups is the table. Ordered by hand to read well, NOT
// alphabetically: a Go map's iteration order is randomized and the generated
// file must be byte-stable, so an ordered structure is the requirement and a
// slice is the smallest thing that meets it.
var transitionGroups = []transitionGroup{
	{
		// Approval is a review RECORD, not a permission: spawn and claim accept
		// `submitted` exactly as they accept `ready` (E-2200). What approving
		// changes is what the board shows — ⚑ approve becomes ▶ do.
		Name: "Planning and review — approval records that the user reviewed the plan",
		Transitions: []Transition{
			{From: Unplanned, To: Submitted, Actor: ActorAgent, Label: "submits — plan attached"},
			{From: Submitted, To: Ready, Actor: ActorUser, Label: "approves"},
			{From: Submitted, To: Unplanned, Actor: ActorUser, Label: "sends back — the plan is not sufficient"},
			{From: Revisit, To: Submitted, Actor: ActorAgent, Label: "re-submits"},
		},
	},
	{
		// The plan is what was approved, so changing it materially takes the
		// approval back (E-1993). A description edit never moves status: the
		// description describes the task, it is not the spec.
		Name: "Re-plan — a material plan edit on a reviewed task drops its approval",
		Transitions: []Transition{
			{From: Ready, To: Submitted, Actor: ActorSystem, Label: "resets on a material plan edit"},
		},
	},
	{
		// The plan and its open questions are the claim gate, not status
		// (E-2200), so `submitted` claims as `ready` does. These edges and the
		// ClaimPromotes group are the same fact; a test holds them equal.
		Name: "Claiming — `task claim` and `task spawn` promote any of these in place",
		Transitions: []Transition{
			{From: Ready, To: Underway, Actor: ActorSession, Label: "claims"},
			{From: Submitted, To: Underway, Actor: ActorSession, Label: "claims"},
			{From: Unplanned, To: Underway, Actor: ActorSession, Label: "claims"},
			{From: Revisit, To: Underway, Actor: ActorSession, Label: "claims"},
		},
	},
	{
		// `unverified` is the gate, not a toll booth: `task confirm` and `task
		// assume` are both accepted on a task still `underway`, so the direct
		// edges are drawn rather than pretended away. What stays refused is
		// reaching any of the three from a status where no work happened —
		// which is the reported defect.
		Name: "Implementation lane — work whose deliverable is testable behavior",
		Transitions: []Transition{
			{From: Underway, To: Unverified, Actor: ActorSession, Types: implementation, Label: "reports implementation done"},
			{From: Unverified, To: Confirmed, Actor: ActorUser, Types: implementation, Label: "verifies"},
			{From: Unverified, To: Assumed, Actor: ActorAgent, Types: implementation, Label: "believes done, verify on use"},
			{From: Underway, To: Confirmed, Actor: ActorUser, Types: implementation, Label: "verifies work still in flight"},
			{From: Underway, To: Assumed, Actor: ActorAgent, Types: implementation, Label: "believes done, verify on use"},
		},
	},
	{
		// E-2262. `task verify` sets `unlanded` only on a pass the user ran in
		// their own context, never an agent's (agentenv.Present), and records
		// the commit it passed at. `worktree land` is allowed only from here, and
		// settles the task as `assumed`. Any change to the branch past the
		// passed commit, other than Endless's own ledger files, sends it back,
		// and so does a user's later verify whose suite fails on any target
		// (E-2756): the latest run the user makes decides.
		Name: "Landing — a passing user verify unlocks the land, and the land settles it",
		Transitions: []Transition{
			{From: Unverified, To: Unlanded, Actor: ActorUser, Types: implementation, Label: "passes verify in their own context"},
			{From: Unlanded, To: Assumed, Actor: ActorUser, Types: implementation, Deliveries: mergesLocally, Label: "lands the work"},
			{From: Unlanded, To: Unverified, Actor: ActorSystem, Types: implementation, Label: "resets when the branch moves past the passed commit, or a later user verify fails"},
		},
	},
	{
		// E-2444 (ED-1636). A land with post-land items still open — plan
		// items whose work needs the landed, migrated, installed result and
		// produces no code — sets `landed` instead of `assumed`. The post-land
		// reconcile (or the user's withdrawal) that leaves none open moves it on.
		// There is no edge to `confirmed`, and none an agent takes: the move to
		// `assumed` is Endless's, made when the items settle.
		//
		// E-2713: when the post-land work needs code, the task goes back to
		// `underway` in place — same worktree, same session, same approved plan —
		// and lands again, rather than handing the code to a follow-up task.
		// The user approves that reopen; `task reopen --by user` records it, and
		// `task update --status` is refused the edge (ValidateLandedReopen).
		Name: "Post-land — a land with post-land items open holds the task until they settle",
		Transitions: []Transition{
			{From: Unlanded, To: Landed, Actor: ActorUser, Types: implementation, Deliveries: mergesLocally, Label: "lands the work with post-land items open"},
			{From: Landed, To: Assumed, Actor: ActorSystem, Types: implementation, Label: "settles when no post-land item is open"},
			{From: Landed, To: Underway, Actor: ActorUser, Types: implementation, Label: "approves a reopen for code the post-land work needs"},
		},
	},
	{
		// E-2787. A task whose delivery submits externally does not land: the
		// user's `worktree push` sends it from `unlanded` (so the user's own
		// verify passed first) to `awaiting`, where it waits on the external
		// party. A review that asks for changes sends it back to `underway`,
		// and the next round runs the same lane again and appends to the same
		// pull request. A merge settles it as `merged`; a close without merge
		// is the external party declining it, with their closing text kept as
		// `close_comment`.
		Name: "Submitting — work delivered outside Endless waits on whoever merges it",
		Transitions: []Transition{
			{From: Unlanded, To: Awaiting, Actor: ActorUser, Types: implementation, Deliveries: submitsExternally, Label: "submits the work"},
			{From: Awaiting, To: Underway, Actor: ActorSystem, Types: implementation, Deliveries: submitsExternally, Label: "records a review asking for changes"},
			{From: Awaiting, To: Merged, Actor: ActorSystem, Types: implementation, Deliveries: submitsExternally, Label: "records the merge"},
			{From: Awaiting, To: Declined, Actor: ActorSystem, Types: implementation, Deliveries: submitsExternally, Label: "records a close without merge"},
		},
	},
	{
		// Reachable from `ready` as well as `underway` because findings work
		// needs no worktree to produce.
		//
		// The split is E-2016: research and brainstorm stop at `unreviewed`
		// first, every other type still reaches `completed` in one step. Note
		// that the agent delivers the outcome and the USER accepts it — the
		// actor change across the gate IS the gate, exactly as `unverified` →
		// `confirmed` works one lane over.
		Name: "Findings lane — work whose deliverable IS the outcome text",
		Transitions: []Transition{
			{From: Underway, To: Unreviewed, Actor: ActorAgent, Types: review, Label: "delivers the findings as an outcome"},
			{From: Ready, To: Unreviewed, Actor: ActorAgent, Types: review, Label: "delivers the findings as an outcome"},
			{From: Unreviewed, To: Completed, Actor: ActorUser, Types: review, Label: "reads the outcome and accepts it"},
			{From: Underway, To: Completed, Actor: ActorAgent, Types: completion, Label: "delivers the findings as an outcome"},
			{From: Ready, To: Completed, Actor: ActorAgent, Types: completion, Label: "delivers the findings as an outcome"},
		},
	},
	{
		Name: "Reopening — the work is not settled after all",
		Transitions: []Transition{
			{From: Unplanned, To: Revisit, Actor: ActorAgent, Label: "reopens — needs re-evaluation"},
			{From: Submitted, To: Revisit, Actor: ActorAgent, Label: "reopens — needs re-evaluation"},
			{From: Ready, To: Revisit, Actor: ActorAgent, Label: "reopens — needs re-evaluation"},
			{From: Underway, To: Revisit, Actor: ActorSession, Label: "hands the task back"},
			{From: Unverified, To: Revisit, Actor: ActorUser, Label: "reopens — verification failed"},
			{From: Unlanded, To: Revisit, Actor: ActorUser, Label: "reopens — the verified work is wrong after all"},
			{From: Landed, To: Revisit, Actor: ActorUser, Label: "reopens — landed work found wrong"},
			{From: Awaiting, To: Revisit, Actor: ActorUser, Label: "reopens — the submitted work is wrong after all"},
			{From: Unreviewed, To: Revisit, Actor: ActorUser, Label: "reopens — the outcome needs more work"},
			{From: Confirmed, To: Revisit, Actor: ActorUser, Label: "reopens — finished work found wrong"},
			{From: Assumed, To: Revisit, Actor: ActorUser, Label: "reopens — finished work found wrong"},
			{From: Merged, To: Revisit, Actor: ActorUser, Label: "reopens — finished work found wrong"},
			{From: Completed, To: Revisit, Actor: ActorUser, Label: "reopens — finished work found wrong"},
		},
	},
	{
		// Declining reported work reads oddly and is nonetheless real: E-1956
		// refused `obsolete` on reported work and deliberately left `declined`
		// alone, because backing out work that ran is a decision someone can
		// legitimately make. Honesty over tidiness — see the authoring rule.
		Name: "Declining — an active decision not to do (or not to keep) the work",
		Transitions: []Transition{
			{From: Unplanned, To: Declined, Actor: ActorUser, Label: "declines"},
			{From: Submitted, To: Declined, Actor: ActorUser, Label: "declines"},
			{From: Ready, To: Declined, Actor: ActorUser, Label: "declines"},
			{From: Underway, To: Declined, Actor: ActorUser, Label: "declines"},
			{From: Revisit, To: Declined, Actor: ActorUser, Label: "declines"},
			{From: Unverified, To: Declined, Actor: ActorUser, Label: "declines — the reported work is not being kept"},
			{From: Unlanded, To: Declined, Actor: ActorUser, Label: "declines — the reported work is not being kept"},
			{From: Landed, To: Declined, Actor: ActorUser, Label: "declines — the reported work is not being kept"},
			{From: Unreviewed, To: Declined, Actor: ActorUser, Label: "declines — the reported work is not being kept"},
			{From: Confirmed, To: Declined, Actor: ActorUser, Label: "declines — the reported work is not being kept"},
			{From: Assumed, To: Declined, Actor: ActorUser, Label: "declines — the reported work is not being kept"},
			{From: Merged, To: Declined, Actor: ActorUser, Label: "declines — the reported work is not being kept"},
			{From: Completed, To: Declined, Actor: ActorUser, Label: "declines — the reported work is not being kept"},
		},
	},
	{
		// `obsolete` is the ordinary English word: no longer needed, out of
		// date, overtaken. So the commonest case it covers is work that WAS
		// worth doing when it was filed and has since been overtaken — not
		// only work that was never worth doing. The old label said
		// "it never needed doing", which excluded that case and sent it
		// toward `declined` — a different fact: an active decision not to do
		// work that would still be worth doing (E-2144).
		//
		// The axis is WHETHER ANYTHING REPLACED IT, never whether it was reported.
		// Endless already draws exactly that line for decisions, and the two
		// record kinds now agree: `decision supersede --by` when there IS a
		// successor, `decision obsolete --reason` when "it stopped applying
		// and nothing replaced it". For tasks the successor is the
		// `superseded_by` relation (`task supersede <old> --by <new>`), and
		// `obsolete` is the no-replacement terminal.
		//
		// E-1956 keyed this on the wrong column: it refused `obsolete` from
		// every Reported status, reasoning that the word "reads as never
		// happened". That reading was an artifact of the gloss above, and it
		// is gone with it. Reported work that is being REMOVED — not replaced
		// — is obsolete in the plainest sense of the word: no longer in use.
		// The rule also never held. Epic status is derived in Go and never
		// passed the Python gate, so E-1421 has been a shipped-and-obsolete
		// epic (landed twice, 18fe0f0) the whole time. And the fact that the
		// work shipped is not lost by saying so: it lives in task_landings,
		// which is where `task show` reads the `Landed:` line from.
		Name: "Obsoleting — no longer needed, and nothing replaced it",
		Transitions: []Transition{
			{From: Unplanned, To: Obsolete, Actor: ActorUser, Label: "retires — it no longer needs doing"},
			{From: Submitted, To: Obsolete, Actor: ActorUser, Label: "retires — it no longer needs doing"},
			{From: Ready, To: Obsolete, Actor: ActorUser, Label: "retires — it no longer needs doing"},
			{From: Underway, To: Obsolete, Actor: ActorUser, Label: "retires — it no longer needs doing"},
			{From: Revisit, To: Obsolete, Actor: ActorUser, Label: "retires — it no longer needs doing"},
			{From: Unverified, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
			{From: Unlanded, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
			{From: Landed, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
			{From: Awaiting, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
			{From: Unreviewed, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
			{From: Confirmed, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
			{From: Assumed, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
			{From: Merged, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
			{From: Completed, To: Obsolete, Actor: ActorUser, Label: "retires — the reported work is no longer in use"},
		},
	},
	{
		// The other half of the axis. `obsolete` is "nothing replaced it";
		// this is "something did", and the successor is named by the
		// `superseded_by` relation that `task supersede <old> --by <new>` writes.
		// Decisions have had exactly this pair since E-1920 — `decision
		// supersede --by` against `decision obsolete --reason` — and tasks
		// had only the second, which is why `task supersede` (then `task
		// replace`) used to close an
		// unreported task as `obsolete` while recording a replacement: a row
		// asserting in one column that nothing replaced it and in another
		// that something did.
		//
		// Pre-report statuses only, and that is not an oversight. A task that
		// was REPORTED earned its status — `confirmed`, `assumed`, `completed` —
		// and that terminal is still true after something supersedes it, so
		// `task supersede` holds it and the relation rides alongside
		// ("assumed (superseded by E-101)"). There is no earned terminal to
		// protect before the work is reported, which is where this one goes.
		//
		// The STATUS and the RELATION share one vocabulary, and it is the one
		// decisions use: `superseded` / `superseded_by`, set by `task
		// supersede` as by `decision supersede` (E-2189).
		//
		// `landed` is the one exception (E-2444): its work shipped, but it has
		// not earned a terminal yet — its post-land items are still open — so
		// there is no earned status for the relation to ride alongside.
		Name: "Superseding — something else took the work over",
		Transitions: []Transition{
			{From: Unplanned, To: Superseded, Actor: ActorUser, Label: "supersedes — another task took it over"},
			{From: Submitted, To: Superseded, Actor: ActorUser, Label: "supersedes — another task took it over"},
			{From: Ready, To: Superseded, Actor: ActorUser, Label: "supersedes — another task took it over"},
			{From: Underway, To: Superseded, Actor: ActorUser, Label: "supersedes — another task took it over"},
			{From: Revisit, To: Superseded, Actor: ActorUser, Label: "supersedes — another task took it over"},
			{From: Landed, To: Superseded, Actor: ActorUser, Label: "supersedes — another task took it over"},
			{From: Awaiting, To: Superseded, Actor: ActorUser, Label: "supersedes — another task took it over"},
		},
	},
	{
		// The three abandonment states carry an explicit decision, so reversing
		// one has to be an explicit act — never a side effect of a reopen or a
		// resume, which is what taskstatus.ReopenRefused exists to say. All
		// land back at an entry status rather than teleporting to `ready`: a
		// reconsidered task is exactly a task filed again — `unplanned`, or
		// `submitted` when it already carries a plan, whose approval is gone
		// with the decision that abandoned it.
		Name: "Reversal — reconsidering an abandonment decision",
		Transitions: []Transition{
			{From: Declined, To: Unplanned, Actor: ActorUser, Label: "reconsiders"},
			{From: Obsolete, To: Unplanned, Actor: ActorUser, Label: "reconsiders"},
			{From: Superseded, To: Unplanned, Actor: ActorUser, Label: "reconsiders"},
			{From: Declined, To: Submitted, Actor: ActorUser, Label: "reconsiders a task that has a plan"},
			{From: Obsolete, To: Submitted, Actor: ActorUser, Label: "reconsiders a task that has a plan"},
			{From: Superseded, To: Submitted, Actor: ActorUser, Label: "reconsiders a task that has a plan"},
		},
	},
}

// Transitions returns every edge in table order. The result is a defensive
// copy, matching Get's contract — though note that a Transition's Types slice
// is shared, so callers must not write through it.
func Transitions() []Transition {
	var out []Transition
	for _, g := range transitionGroups {
		out = append(out, g.Transitions...)
	}
	return out
}

// AppliesTo reports whether t governs the subject: its type is in Types and
// its delivery in Deliveries, an empty list meaning every one.
func (t Transition) AppliesTo(sub Subject) bool {
	if len(t.Types) > 0 && !slices.Contains(t.Types, sub.Type) {
		return false
	}
	return len(t.Deliveries) == 0 || slices.Contains(t.Deliveries, sub.Delivery)
}

// TransitionAllowed reports whether from → to is an edge of the lifecycle for a
// task of the subject's type and delivery.
//
// A self-transition is always allowed: it changes nothing, and `task update`
// genuinely writes one — --keep-status pins the current status into the payload
// precisely so the executor's plan-attach promotion stands down (E-1913).
//
// A `from` outside the vocabulary is also allowed OUT of. That is not a hole,
// it is the escape hatch: a row holding a status the vocabulary no longer has
// (a pre-E-2018 `blocked`, a hand-edited value) is not IN the lifecycle, so
// there is no edge to check — and refusing would strand the row permanently,
// with no command able to move it back to a status the system knows. `to` is
// still checked, so the escape leads somewhere real.
func TransitionAllowed(from, to Status, sub Subject) bool {
	if from == to {
		return true
	}
	if !Valid(from) {
		return Valid(to)
	}
	for _, t := range Transitions() {
		if t.From == from && t.To == to && t.AppliesTo(sub) {
			return true
		}
	}
	return false
}

// ReachableFrom returns the statuses a task of the subject may legally move to
// from `from`, in vocabulary order. It backs the refusal message: the caller's
// next move belongs in the refusal, not in the docs.
func ReachableFrom(from Status, sub Subject) []Status {
	reachable := map[Status]bool{}
	for _, t := range Transitions() {
		if t.From == from && t.AppliesTo(sub) {
			reachable[t.To] = true
		}
	}
	var out []Status
	for _, s := range groups[All] {
		if reachable[s] {
			out = append(out, s)
		}
	}
	return out
}

// ---------------------------------------------------------------------------
// Rendering
// ---------------------------------------------------------------------------

// mermaidIndent is the four spaces every generated diagram line carries, which
// is the indentation the hand-written file already used.
const mermaidIndent = "    "

// RenderMermaid returns the generated body of docs/status-lifecycle.mmd: the
// `stateDiagram-v2` declaration, the entry edge, every transition grouped and
// commented, and the terminal edges. The hand-written editorial preamble is NOT
// here — it lives in the file, above the generated markers, exactly as
// `just guide-index` leaves index.md's prose alone.
//
// Byte-stable by construction: everything it walks is an ordered slice, and it
// consults no map iteration.
func RenderMermaid() string {
	var b strings.Builder
	b.WriteString("stateDiagram-v2\n")
	for _, s := range EntryStatuses {
		b.WriteString(mermaidIndent + "[*] --> " + s + "\n")
	}

	for _, g := range transitionGroups {
		b.WriteString("\n")
		b.WriteString(mermaidIndent + "%% " + g.Name + "\n")
		for _, t := range g.Transitions {
			b.WriteString(mermaidIndent + t.From + " --> " + t.To + ": " + t.EdgeLabel() + "\n")
		}
	}

	b.WriteString("\n")
	b.WriteString(mermaidIndent + "%% Terminal — the work is over, one way or another\n")
	for _, s := range groups[Terminal] {
		b.WriteString(mermaidIndent + s + " --> [*]\n")
	}
	return b.String()
}

// EdgeLabel renders the label the diagram carries: the actor as subject, the
// transition's predicate, and the type restriction when there is one. This is
// the whole point of the Actor column — the prose is DERIVED from the rule, so
// a label claiming "user approves" on an edge only a session may take is not a
// thing that can be written.
func (t Transition) EdgeLabel() string {
	label := t.Actor.String() + " " + t.Label
	var scope []string
	if len(t.Types) > 0 {
		slugs := make([]string, len(t.Types))
		for i, tt := range t.Types {
			slugs[i] = tt.String()
		}
		scope = append(scope, strings.Join(slugs, "/"))
	}
	if len(t.Deliveries) > 0 {
		slugs := make([]string, len(t.Deliveries))
		for i, d := range t.Deliveries {
			slugs[i] = d.String()
		}
		scope = append(scope, "delivery "+strings.Join(slugs, "/"))
	}
	if len(scope) == 0 {
		return label
	}
	return label + " (" + strings.Join(scope, "; ") + ")"
}
