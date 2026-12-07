// Package taskstatus owns the task status vocabulary: the machine slugs, their
// human labels and semantic glyphs, and — the point of the package — every
// curated GROUPING of statuses the system reasons about.
//
// It is the status counterpart to tasktype/sessiontaskrelation, the
// other closed vocabularies that already have an owning package. Status was the
// one that never got it (E-1891): it lived as bare string literals across
// roughly twenty sites in two languages, in four shapes — copies of the whole
// vocabulary, policy subsets, lists buried inside SQL string literals, and
// per-status ordering data.
//
// The failure mode that motivated this is OMISSION, not typos. E-1648 added
// `submitted` and updated four of six whole-vocabulary sites. E-1845 added
// `untriaged` (removed again by E-1993) and had to hand-edit every site in all
// four shapes with nothing to catch a miss. The fix is structural rather than a lint rule: every
// grouping is a row in the ONE `groups` map below, so a status cannot be added
// without reading each grouping and deciding whether it belongs. The partition
// invariants in the test file turn the decisions that MUST be made into build
// failures rather than silent wrong answers.
//
// Unlike tasktype, status has no enum table and no integer id — `tasks.status`
// is a TEXT column — so there is no VerifyIntegrity here. Status is a plain
// string alias precisely because every DB read/write and SQL literal is already
// a string; the package adds no conversions at any boundary.
//
// Scope discipline (E-1891): relocating a subset must NOT change which statuses
// it contains, so this package landed as a pure relocation. The one exception
// is documented on Terminal, and it is the pattern working as intended:
// gathering the sets in one place made two of them legibly contradict each
// other, and the contradiction had a resolution that lost nothing.
package taskstatus

import (
	"fmt"
	"sort"
	"strings"
)

// Status is the machine slug stored in `tasks.status`. A plain alias, not a
// defined type: every DB read/write and every SQL literal is already a string,
// so callers need no conversion at the boundary.
type Status = string

// The closed vocabulary, in lifecycle order — the pre-work statuses, then the
// two sign-off gates, then the terminals, then `revisit` and the two
// abandonment states.
//
// The gates are one per lane and they are siblings, which is why they sit
// adjacent: `unverified` asks "does it work", `unreviewed` asks "has the user
// read it" (E-2016). Neither is terminal, and both hold a dependent.
//
// `unlanded` sits between `unverified` and its terminals (E-2262): the user's
// own `task verify` passed at a recorded commit, and the work is waiting only on
// `worktree land`, which settles it to `assumed`. It is not a third gate — the
// verification already happened — so it joins every group `unverified` is in.
// A commit to the branch after the pass returns it to `unverified`.
//
// `landed` sits between the land and `assumed` (E-2444, ED-1636): the work is
// merged, but plan items marked post-land — work that needs the landed,
// migrated, installed result and produces no code — still owe a verdict. A
// post-land reconcile that settles the last of them moves it to `assumed`. It
// still blocks its dependents, since the work is not finished, and its items
// and earlier reconciliations are frozen apart from those post-land items.
//
// Its group memberships, each decided rather than inherited: IN NotActionable
// (nothing for `task next` to offer), Active (`task active` lists it),
// ChildrenStateOrder (it is not terminal), Settled (claiming it is a reopen),
// Reported (the work was reported, and landed), and VerificationTrack (only
// implementation work lands). OUT of AwaitsUser — after the land the next act
// is the agent's post-land work, and a discrepancy it raises surfaces as an
// open question like any other — and of ClaimPromotes, Open, PreJudgment,
// DerivationPrecedence, Reopenable (it reopens through `task update --status
// revisit`, as `unlanded` does), ReportedTerminal (it has landed by definition),
// Terminal and VerificationTerminal (it is not finished), SetsCompletedAt,
// StickyOverride, SubmittableFrom, ReviewTrack, ReopenRefused and Abandoned.
// The session-status rollup gives it a bucket of its own.
//
// `blocked` is NOT here (E-2018). It was a status once, and a handful of rows
// still carried it, but blockedness is the `blocked_by` relation and always
// has been: `endless task block` writes a relation and never touches status,
// and the guide's blocking-semantics table computes a dependent's fate from
// its blocker's own status. Shipping both mechanisms meant the duplicate had
// to go stale — a blocker reaching `confirmed` released the relation while
// `status=blocked` sat on the dependent until a human edited it. ED-1572
// proposed writing the rule down and was rejected because it needs no
// decision; what it needed was the data cleaned up, which it now is.
const (
	Unplanned  Status = "unplanned"
	Submitted  Status = "submitted"
	Ready      Status = "ready"
	Underway   Status = "underway"
	Unverified Status = "unverified"
	Unlanded   Status = "unlanded"
	Landed     Status = "landed"
	// Awaiting (E-2787): the work was submitted to someone outside Endless (a
	// pull request for the user's team, or upstream for a maintainer), and the
	// task waits on them to review, merge or close it. Only a task whose
	// delivery submits externally reaches it. It still blocks dependents: the
	// work is not merged.
	Awaiting Status = "awaiting"
	// Merged (E-2787): the external party merged the submission. Terminal;
	// it releases dependents.
	Merged     Status = "merged"
	Unreviewed Status = "unreviewed"
	Confirmed  Status = "confirmed"
	Assumed    Status = "assumed"
	Completed  Status = "completed"
	Revisit    Status = "revisit"
	Declined   Status = "declined"
	Obsolete   Status = "obsolete"
	Superseded Status = "superseded"
)

// Group names one curated set of statuses. Adding a Group means adding exactly
// one row to `groups`; adding a Status means revisiting every row.
type Group int

const (
	// All is the whole vocabulary in lifecycle order.
	All Group = iota

	// Actionable / NotActionable partition All: work `task next` may offer
	// versus work it must not. They are a partition (asserted in the tests) so
	// a new status cannot land in neither and silently pick a side.
	Actionable
	NotActionable

	// Active is what `task active` lists, in display order.
	Active

	// AwaitsUser is work that has stopped and is waiting on a PERSON, in the
	// order `endless project status` ranks them (E-1976): a finished
	// implementation awaiting verification, a delivered outcome awaiting a read,
	// a plan awaiting approval.
	//
	// Deliberately not a slice of NotActionable, though every member is in it:
	// NotActionable answers "may `task next` offer this?", which is also true of
	// `underway` (someone else has it). This
	// group answers a narrower question — "is the ball in the user's court?" —
	// and that is the whole basis on which `project status` decides a row is
	// worth a line.
	AwaitsUser

	// ClaimPromotes are the statuses `task claim` and `task spawn` promote to
	// `underway` in place. They are exactly the `claims` edges of the
	// transition table (TestClaimPromotesMatchesClaimEdges). Status is not the
	// spawn gate: `submitted` is here because the plan and its open questions
	// are the whole gate (E-2200), and approval only records a review. Its
	// complement is `underway` (the already-claimed case) plus Settled, which
	// must be reopened first.
	ClaimPromotes

	// Open is the "there is still work here" set backing the per-project task
	// context: everything from freshly filed through in-flight. Deliberately
	// narrower than !Terminal — `revisit` is not offered as work to pick up.
	Open

	// ChildrenStateOrder is the display order of the non-terminal buckets in an
	// epic's children-state breakdown; the collapsed `terminal` bucket is
	// appended by the renderer. ChildrenStateOrder and Terminal partition All,
	// which is what makes the breakdown's "(N total)" suffix always reconcile.
	ChildrenStateOrder

	// DerivationPrecedence is the epic status-derivation ladder as ordered
	// data: the first member present among an epic's children wins. The
	// algorithm stays in internal/events/epic_derivation.go; only the ordering
	// — the part that must change when a status is added — lives here.
	DerivationPrecedence

	// DescriptionResetFrom is RETIRED (E-1993) and deliberately empty. It named
	// the statuses from which a material description edit reset a task to
	// `untriaged`; a description edit no longer moves status at all. The slug
	// stays resolvable because a client older than E-1993 reads it at import
	// time — the global install asks a worktree's newer endless-go — and an
	// unknown group is fatal there, where an empty one means "never reset",
	// which is exactly today's rule.
	DescriptionResetFrom

	// PreJudgment means "nobody has decided this task is spec-complete yet" —
	// the statuses from which attaching a plan promotes to `submitted`.
	PreJudgment

	// ReopenRefused carry an explicit decision not to do the work. Reversing
	// one must be a deliberate `task update --status`, never a side effect of
	// a reopen/resume.
	ReopenRefused

	// Reopenable are the statuses `--reopen` / `--revisit` flip to `revisit`.
	Reopenable

	// SessionPending is the "Pending" bucket of the session-status task
	// rollup. With Terminal and Unverified it partitions All.
	SessionPending

	// SetsCompletedAt are the statuses whose arrival stamps
	// `tasks.completed_at`; every other status clears it.
	SetsCompletedAt

	// Settled means the work is over one way or another — reported or
	// abandoned. Claiming one needs --force.
	Settled

	// Reported means the work reached the verification gate or passed it: the
	// session reported it done. Deliberately NOT Terminal: `declined`/`obsolete`
	// are terminal but never reported, and `unverified` is reported without
	// being terminal.
	//
	// It was named Shipped until E-2444. ED-1638 gives "shipped" one meaning —
	// a task's work has landed at least once, or a research or brainstorm
	// task's outcome is accepted — and most of this group's members have not
	// landed, so the group took planitem's word for a near-identical set.
	Reported

	// ReportedTerminal is Reported intersected with Terminal: work that both
	// happened and is finished. It is the population for which "has this
	// task's code reached the base branch?" is a real question, which is what
	// `task unlanded` surveys and what makes `task show` state landedness
	// rather than imply it by omission (E-2095).
	//
	// Neither parent group answers that on its own, and the two exclusions are
	// for opposite reasons. `unverified`/`unreviewed` are Reported but not
	// finished — their work is SUPPOSED to be sitting on a branch, so reporting
	// it as unlanded would flag the normal state of every task awaiting its
	// user. `declined`/`obsolete` are Terminal but never reported — there is no
	// code to have landed, so "never" is the expected answer and carries no
	// information. `landed` is out for a third reason: it has landed by
	// definition, so the question has its answer already.
	ReportedTerminal

	// StickyOverride block epic status derivation: while an epic sits in one,
	// derivation reads its state and does nothing.
	StickyOverride

	// SubmittableFrom are the pre-approval design states `task submit` accepts.
	SubmittableFrom

	// Terminal is finished-or-abandoned work: the collapsed bucket in
	// children-state breakdowns, the rows hidden from listings without --all,
	// the statuses that route to a terminus rather than a verb, and the blocker
	// statuses that release a dependent.
	//
	// That last reading arrived late. E-1891 first relocated two DISAGREEING
	// blocker sets verbatim — `task next` released a dependent on `completed`
	// but kept holding it on `declined`/`obsolete`; the status line's
	// GetActiveBlockers did the exact opposite — on the rule that relocating a
	// subset must not change it. Naming them side by side is what made the
	// disagreement legible, and once legible it had one answer: Terminal is a
	// superset of both, so nothing that released a dependent stopped doing so,
	// and work someone explicitly declined stopped blocking, which is what
	// `endless guide`'s blocking-semantics table has always said. (That table
	// omits `completed` only because it predates E-1240 restoring it as a real
	// terminal status.)
	Terminal

	// VerificationTerminal are the ways user-testable work finishes: verified
	// by the user, believed done pending natural use, or (E-2787) merged by
	// the external party it was submitted to. Together with
	// `unverified` they are VerificationTrack, which the tests assert.
	VerificationTerminal

	// VerificationTrack are the statuses that only user-testable work reaches.
	// research/epic/brainstorm tasks are refused them — they terminate via
	// `completed --outcome` instead.
	VerificationTrack

	// ReviewTrack is VerificationTrack's counterpart: the statuses only
	// findings work reaches, which todo and bugfix tasks are refused (E-2016).
	//
	// One member, and that asymmetry is real rather than an oversight.
	// `unverified` has two terminals of its own because verification has two
	// outcomes worth distinguishing — verified, or believed-done pending use.
	// Review has one: the user read the outcome and accepted it, which is
	// `completed`. And `completed` cannot join this group, because it is NOT
	// exclusive to findings work — a todo-typed audit finishes there too, on
	// the strength of its title's lead verb rather than its type.
	ReviewTrack

	// Abandoned are the statuses that abandon a task by decision. The
	// text written on arriving at one is a closing REASON — why the work
	// ended — and is stored under the `reason` content name, never `outcome`,
	// which on findings work is the deliverable itself (E-1531). Same members
	// as ReopenRefused today, for a different reason: that group is about
	// reversal, this one about what the closing text means.
	Abandoned

	// MergedElsewhere are the statuses that say a party outside Endless merged
	// the task's branch (E-2787). The forge may have squashed or rewritten the
	// commits on the way in, so the branch's commits need not have a
	// one-to-one counterpart on the base: the unsettled marker and the reaper
	// do not count them as unlanded work.
	MergedElsewhere
)

// groups is the ONE map. Every grouping in the system is a row here, so adding
// a status forces a decision about each of them.
//
// Ordered groups (Active, ChildrenStateOrder, DerivationPrecedence, All) are
// written in their meaningful order and read back with Rank. Unordered groups
// are written in lifecycle order for readability only.
var groups = map[Group][]Status{
	All: {
		Unplanned, Submitted, Ready, Underway,
		Unverified, Unlanded, Landed, Awaiting, Unreviewed, Confirmed, Assumed, Merged, Completed,
		Revisit, Declined, Obsolete, Superseded,
	},
	Actionable:    {Unplanned, Ready, Revisit},
	NotActionable: {Submitted, Underway, Unverified, Unlanded, Landed, Awaiting, Unreviewed, Confirmed, Assumed, Merged, Completed, Declined, Obsolete, Superseded},
	Active:        {Underway, Unverified, Unlanded, Landed, Awaiting, Unreviewed},
	AwaitsUser:    {Unverified, Unlanded, Unreviewed, Submitted},
	ClaimPromotes: {Unplanned, Submitted, Ready, Revisit},
	Open:          {Unplanned, Submitted, Ready, Underway},
	ChildrenStateOrder: {
		Unplanned, Submitted, Ready, Underway, Revisit, Unverified, Unlanded, Landed, Awaiting, Unreviewed,
	},
	DerivationPrecedence: {Underway, Ready, Submitted, Unplanned},
	DescriptionResetFrom: {},
	PreJudgment:          {Unplanned},
	ReopenRefused:        {Declined, Obsolete, Superseded},
	Reopenable:           {Confirmed, Assumed, Merged, Completed},
	ReviewTrack:          {Unreviewed},
	SessionPending:       {Unplanned, Submitted, Ready, Underway, Revisit},
	SetsCompletedAt:      {Confirmed, Merged, Completed},
	Settled:              {Unverified, Unlanded, Landed, Awaiting, Unreviewed, Confirmed, Assumed, Merged, Completed, Declined, Obsolete, Superseded},
	Reported:             {Unverified, Unlanded, Landed, Awaiting, Unreviewed, Confirmed, Assumed, Merged, Completed},
	ReportedTerminal:     {Confirmed, Assumed, Completed},
	StickyOverride:       {Revisit, Declined, Obsolete, Superseded},
	SubmittableFrom:      {Unplanned, Revisit},
	Terminal:             {Confirmed, Assumed, Merged, Completed, Declined, Obsolete, Superseded},
	VerificationTerminal: {Confirmed, Assumed, Merged},
	VerificationTrack:    {Unverified, Unlanded, Landed, Awaiting, Confirmed, Assumed, Merged},
	Abandoned:            {Declined, Obsolete, Superseded},
	MergedElsewhere:      {Merged},
}

// groupSlugs is the CLI-facing name of each Group. The Python client passes
// these through verbatim and holds no group list of its own, so adding a group
// here needs no client change.
var groupSlugs = map[Group]string{
	All:                  "all",
	Actionable:           "actionable",
	NotActionable:        "not-actionable",
	Active:               "active",
	AwaitsUser:           "awaits-user",
	ClaimPromotes:        "claim-promotes",
	Open:                 "open",
	ChildrenStateOrder:   "children-state-order",
	DerivationPrecedence: "derivation-precedence",
	DescriptionResetFrom: "description-reset-from",
	PreJudgment:          "pre-judgment",
	ReopenRefused:        "reopen-refused",
	Reopenable:           "reopenable",
	ReviewTrack:          "review-track",
	SessionPending:       "session-pending",
	SetsCompletedAt:      "sets-completed-at",
	Settled:              "settled",
	Reported:             "reported",
	ReportedTerminal:     "reported-terminal",
	StickyOverride:       "sticky-override",
	SubmittableFrom:      "submittable-from",
	Terminal:             "terminal",
	VerificationTerminal: "verification-terminal",
	VerificationTrack:    "verification-track",
	Abandoned:            "abandoned",
	MergedElsewhere:      "merged-elsewhere",
}

// labels is the human display string per status, mirroring tasktype.Label().
var labels = map[Status]string{
	Unplanned:  "Unplanned",
	Submitted:  "Submitted",
	Ready:      "Ready",
	Underway:   "Underway",
	Unverified: "Unverified",
	Unlanded:   "Unlanded",
	Landed:     "Landed",
	Awaiting:   "Awaiting",
	Merged:     "Merged",
	Unreviewed: "Unreviewed",
	Confirmed:  "Confirmed",
	Assumed:    "Assumed",
	Completed:  "Completed",
	Revisit:    "Revisit",
	Declined:   "Declined",
	Obsolete:   "Obsolete",
	Superseded: "Superseded",
}

// glyphs is the SEMANTIC glyph per status — no color, no medium-specific
// styling. A surface maps its own palette onto these; `click.style(fg=...)` and
// a CSS class are not shareable, the shape is.
//
// The eight that had a precedent keep it: ◌ ○ ● ◉ ◆ ? come from the status
// indicator map E-1899 deleted with `task list --tree`, and ⚑ (submitted) and
// ☑ (unverified) from the session-status action legend, where they already
// mean review-this and verify-this. The remaining three follow the same logic:
// ✔ is the heavier check for verified-done against ✓ for believed-done, and
// ⊘/⊗ read as "chose not to" / "made irrelevant", and ⊜ (superseded) is the
// third in that family: the same ringed mark, but an equals sign — something
// else now stands in its place.
//
// ⇥ (unlanded) is "ready to move across": verified, waiting only for the land.
// ⇣ (landed) is its pair: across, with more to do on the far side — the
// post-land items (E-2444).
//
// ⧗ (awaiting, E-2787) is an hourglass: the work is out of Endless's hands and
// time passes on someone else's clock. ⋈ (merged) is a join: the submission
// joined the receiver's branch.
//
// ☐ (unreviewed) is the deliberate pair to ☑ (unverified): the same box, not
// yet ticked. The two gates are siblings — one asks "does it work", the other
// "has the user read it" — and the glyphs say so at a glance (E-2016).
var glyphs = map[Status]string{
	Unplanned:  "○",
	Submitted:  "⚑",
	Ready:      "●",
	Underway:   "◉",
	Unverified: "☑",
	Unlanded:   "⇥",
	Landed:     "⇣",
	Awaiting:   "⧗",
	Merged:     "⋈",
	Unreviewed: "☐",
	Confirmed:  "✔",
	Assumed:    "✓",
	Completed:  "◆",
	Revisit:    "?",
	Declined:   "⊘",
	Obsolete:   "⊗",
	Superseded: "⊜",
}

// NoRank is what Rank returns for a status outside the group.
const NoRank = -1

// Get returns the members of g in the group's own order. The result is a
// defensive copy: callers may sort or append to it without corrupting the
// registry.
func Get(g Group) []Status {
	members, ok := groups[g]
	if !ok {
		return nil
	}
	out := make([]Status, len(members))
	copy(out, members)
	return out
}

// Has reports whether s is a member of g.
func Has(g Group, s Status) bool {
	for _, member := range groups[g] {
		if member == s {
			return true
		}
	}
	return false
}

// SQLList renders g for a SQL IN/NOT IN clause: `'unplanned','submitted'`.
//
// This is the highest-value accessor in the package. A status list inside a SQL
// string literal is invisible to every tool — no compiler, no linter, no search
// for a Go identifier reaches inside it — so those literals rot longest and
// most silently. Statuses cannot contain a quote (the vocabulary is closed and
// defined above), so no escaping is required.
func SQLList(g Group) string {
	members := groups[g]
	quoted := make([]string, len(members))
	for i, member := range members {
		quoted[i] = "'" + member + "'"
	}
	return strings.Join(quoted, ",")
}

// Rank returns the index of s within an ordered group, or NoRank when s is not
// a member. Used where the ordering itself is the rule — the epic-derivation
// ladder, the children-state display order, the `task active` sort.
func Rank(g Group, s Status) int {
	for i, member := range groups[g] {
		if member == s {
			return i
		}
	}
	return NoRank
}

// Label returns the human display string for s, or "" for an unknown status.
// Mirrors tasktype.Label().
func Label(s Status) string {
	return labels[s]
}

// Glyph returns the semantic glyph for s, or "" for an unknown status.
func Glyph(s Status) string {
	return glyphs[s]
}

// Valid reports whether s is a member of the vocabulary.
func Valid(s Status) bool {
	return Has(All, s)
}

// Validate returns an error naming the vocabulary when s is not a status.
func Validate(s Status) error {
	if Valid(s) {
		return nil
	}
	return fmt.Errorf("taskstatus: invalid status %q (valid: %s)",
		s, strings.Join(groups[All], ", "))
}

// GroupSlug returns the CLI-facing name of g, or "" when g is not a group.
func GroupSlug(g Group) string {
	return groupSlugs[g]
}

// retiredGroupSlugs resolves group names that were renamed, for the reason
// DescriptionResetFrom stays resolvable: a client older than the rename reads
// them at import time, the global install asks a worktree's newer endless-go,
// and an unknown group is fatal there. Not listed by AllGroupSlugs.
var retiredGroupSlugs = map[string]Group{
	"shipped":          Reported,         // E-2444
	"shipped-terminal": ReportedTerminal, // E-2444
}

// ParseGroup resolves a CLI-facing group name. The error names every valid
// group so an agent that guessed wrong is told the whole set in one round trip.
func ParseGroup(slug string) (Group, error) {
	for g, s := range groupSlugs {
		if s == slug {
			return g, nil
		}
	}
	if g, ok := retiredGroupSlugs[slug]; ok {
		return g, nil
	}
	return 0, fmt.Errorf("taskstatus: unknown group %q (valid: %s)",
		slug, strings.Join(AllGroupSlugs(), ", "))
}

// AllGroupSlugs returns every group name, sorted. Used by ParseGroup's error
// and by the subcommand's usage text, so neither can drift from the registry.
func AllGroupSlugs() []string {
	out := make([]string, 0, len(groupSlugs))
	for _, s := range groupSlugs {
		out = append(out, s)
	}
	sort.Strings(out)
	return out
}

// AllGroups returns every Group in declaration order. Used by the structural
// tests, which must enumerate the registry rather than list groups by hand.
func AllGroups() []Group {
	out := make([]Group, 0, len(groups))
	for g := range groups {
		out = append(out, g)
	}
	sort.Slice(out, func(i, j int) bool { return out[i] < out[j] })
	return out
}
