// Package config provides layered configuration loading for Endless using
// go-cfgstore. Configuration is loaded from two sources with project precedence:
//
//   - CLI:     ~/.config/endless/config.json
//   - Project: <project>/.endless/config.json
//
// Field-level merge semantics are documented on EndlessConfig and implemented
// in merge.go. See E-949 for the design discussion.
package config

import (
	"github.com/mikeschinkel/go-cfgstore"
)

// ConfigSlug is the directory name segment used by both CLI and project
// config locations: ~/.config/endless and <project>/.endless.
const ConfigSlug = "endless"

// ConfigFile is the filename within each config directory.
const ConfigFile = "config.json"

// EndlessConfig is the root configuration loaded from layered JSON files.
//
// Field categories:
//
//   - Global-only: Roots, ScanInterval, Ignore, Ownership, NodeID.
//     These have no project-layer analog; the project layer ignores them.
//   - Project-only: Name, Label, Description, Language, Status, Dependencies, Documents,
//     Migrations.
//     These have no CLI-layer analog; the CLI layer ignores them.
//   - Layered: Tracking, Checks, ProjectStatus. Project values override
//     CLI values.
//
// JSON tags MUST stay byte-identical to the existing on-disk schema so files
// continue to load without migration.
type EndlessConfig struct {
	// Global-only fields.
	Roots        []string            `json:"roots,omitempty"`
	ScanInterval int                 `json:"scan_interval,omitempty"`
	Ignore       []string            `json:"ignore,omitempty"`
	Ownership    map[string][]string `json:"ownership,omitempty"`
	NodeID       string              `json:"node_id,omitempty"`

	// Project-only fields.
	Name         string     `json:"name,omitempty"`
	Label        string     `json:"label,omitempty"`
	Description  string     `json:"description,omitempty"`
	Language     string     `json:"language,omitempty"`
	Status       string     `json:"status,omitempty"`
	Dependencies []string   `json:"dependencies,omitempty"`
	Documents    Documents  `json:"documents,omitzero"`
	Migrations   Migrations `json:"migrations,omitzero"`

	// Releases is the project's opt-in to Endless's release workflow (E-2687):
	// the `release` task type joined automatically by new `now` work, and the
	// guide and handoff text that describes it. Project-only, never inherited:
	// whether a project releases is that project's decision. See
	// internal/releases.
	Releases OptInText `json:"releases,omitempty"`

	// Delivery is the project's default delivery (E-2787): where a task's
	// finished work goes when the task names none, one of the
	// internal/delivery slugs. A task's type must allow it, else the type's
	// own default applies. Project-only: see internal/taskdelivery.
	Delivery string `json:"delivery,omitempty"`

	// ReceiverUsesEndless says whether the people who merge this project's
	// submitted work use Endless (E-2787): "on", "off" or unset, which keeps
	// each delivery's own default (pr: on, upstream: off). When off, a
	// submission needs a clean branch free of Endless (E-2789). Project-only.
	ReceiverUsesEndless OptInText `json:"receiver_uses_endless,omitempty"`

	// Layered fields.
	//
	// Tracking is one of "enforce", "track", "off", or "" (inherit).
	// An empty string on the project layer inherits the CLI value, which
	// is itself "" if unset. Callers map a final "" to "enforce" for
	// registered projects.
	Tracking string `json:"tracking,omitempty"`

	// Checks is a per-key opt-in map: "on", "off" or "unset". Merge is per-key
	// with optional per-key custom rules; see merge.go. Each known key's
	// default is its registered setting's (see monitor.Checks).
	Checks map[string]OptInText `json:"checks,omitempty"`

	// Tmux holds multiplexer preferences. CLI-only: see Tmux.
	Tmux Tmux `json:"tmux,omitzero"`

	// Verify holds the user's own verify settings. CLI-only: see Verify.
	Verify Verify `json:"verify,omitzero"`

	// AutoSpawn configures the auto-spawn job (E-1814). Its fields are split
	// across the layers by who decides them: whether a project takes part is
	// that project's decision, and the job's cadence is the user's, because one
	// job serves every project. See AutoSpawn.
	AutoSpawn AutoSpawn `json:"auto_spawn,omitzero"`

	// ProjectStatus holds display preferences for `project status` and
	// `project monitor`. Layered per list and per attribute.
	ProjectStatus ProjectStatus `json:"project_status,omitzero"`

	// Prime configures the prime job (E-1994): starting a task's session ahead
	// of need when a plan is attached. Project-only, for AutoSpawn.Enabled's
	// reason. Its cadence and placement are AutoSpawn's: both jobs
	// start sessions nobody asked for, and the user's one setting governs both.
	Prime Prime `json:"prime,omitzero"`

	// MainSync configures the main-sync job (E-2233): keeping the project's
	// default branch in step with its upstream. Split across the layers like
	// AutoSpawn, for the same reasons — see MainSync.
	MainSync MainSync `json:"main_sync,omitzero"`

	// FaultTriage configures the fault-triage job (E-2272): routing each new
	// incident to the session that raised it, or to a spawned bugfix session.
	// Split across the layers like AutoSpawn, for the same reasons — see
	// FaultTriage.
	FaultTriage FaultTriage `json:"fault_triage,omitzero"`

	// GitHooks configures how `endless project init` sets up the Git hook that
	// adds the Endless-Task trailer to task-branch commits (E-2490), and
	// whether a repo without it is reported. Layered: see GitHooks.
	GitHooks GitHooks `json:"git_hooks,omitzero"`
}

// GitHooks is the "git_hooks" object (E-2490). Both fields are layered: the
// project file wins, and the user's machine file is the default for every
// project that leaves a field unset.
type GitHooks struct {
	// LefthookFile is where `project init` adds Endless's lefthook commands:
	// "local" (lefthook-local.yml, uncommitted) or "committed" (lefthook.yml).
	// Empty means DefaultLefthookFile.
	LefthookFile string `json:"lefthook_file,omitempty"`

	// Report says whether a repo whose task-branch commits will not get the
	// trailer is reported: "on", "off" or "unset". Unset is on.
	Report OptInText `json:"report,omitempty"`
}

// DefaultLefthookFile is where Endless's lefthook commands go when no file
// chooses: the uncommitted lefthook-local.yml, so setting Endless up never
// edits a file the repo's other contributors share.
const DefaultLefthookFile = "local"

// FaultTriage is the "fault_triage" object.
//
// Enabled is PROJECT-ONLY and never inherited from the CLI layer: the job
// messages sessions, resumes ended ones and spawns bugfix sessions in the
// project, and starting sessions in someone's project unasked is that project's
// decision. Read it with LoadProject.
//
// Interval is CLI-ONLY: one job serves every project. Read it with Load("").
type FaultTriage struct {
	// Enabled opts the project in: "on", "off" or "unset". Absent or unset is
	// off, which is also the kill switch. Only incidents first seen after the
	// job first sees the opt-in are routed, so opting in never triages a
	// backlog.
	Enabled OptInText `json:"enabled,omitempty"`

	// Interval is the job's cadence as a Go duration ("1m"). Empty means
	// DefaultFaultTriageInterval. Messages go out on every run; at most one
	// session is started per run, and only while none it started is
	// outstanding.
	Interval string `json:"interval,omitempty"`
}

// DefaultFaultTriageInterval is the fault-triage cadence when none is
// configured. Short, because the point is that work on an error starts as soon
// as it surfaces; a run with nothing new to route reads a few rows and returns.
const DefaultFaultTriageInterval = "1m"

// MainSync is the "main_sync" object.
//
// Enabled is PROJECT-ONLY and never inherited from the CLI layer: the job
// pushes the project's main to its remote, and whether a project's unpushed
// history gets published is that project's decision. A user-level `enabled:
// true` silently publishing every project is the failure the per-project switch
// prevents. Read it with LoadProject.
//
// Interval is CLI-ONLY: one job serves every project, so a per-project cadence
// has nothing to attach to. Read it with Load("").
type MainSync struct {
	// Enabled opts the project in: "on", "off" or "unset". Absent or unset is
	// off, which is also the kill switch.
	Enabled OptInText `json:"enabled,omitempty"`

	// Interval is the job's cadence as a Go duration ("5m"). Empty means
	// DefaultMainSyncInterval.
	Interval string `json:"interval,omitempty"`
}

// DefaultMainSyncInterval is the main-sync cadence when none is configured.
const DefaultMainSyncInterval = "5m"

// Prime is the "prime" object. Both fields are PROJECT-ONLY and never
// inherited from the CLI layer: a primed session is a live process and a tmux
// window per task, so opting in is that project's decision, read with
// LoadProject.
type Prime struct {
	// Enabled opts the project in: "on", "off" or "unset". Absent or unset is
	// off — the kill switch.
	Enabled OptInText `json:"enabled,omitempty"`

	// Cap is how many primed sessions may be outstanding in the project at
	// once: live sessions bound to a task nobody has started yet. Zero means
	// DefaultPrimeCap. Each is a live process; tens are comfortable.
	Cap int `json:"cap,omitempty"`
}

// DefaultPrimeCap is the cap on outstanding primed sessions per project when
// none is configured.
const DefaultPrimeCap = 3

// ProjectStatus is the "project_status" object.
type ProjectStatus struct {
	// Colors sets each list's row colors. A list or attribute left out keeps
	// the built-in default.
	Colors ListColors `json:"colors,omitzero"`
}

// ListColors is "project_status.colors": one entry per list, in the order the
// lists render.
type ListColors struct {
	Urgent ListColor `json:"urgent,omitzero"`
	Epics  ListColor `json:"epics,omitzero"`
	Other  ListColor `json:"other,omitzero"`
}

// ListColor is one list's background and foreground as 256-color indexes
// (0–255). Absent inherits; -1 means none — the terminal's own default — which
// is how a list goes without a background.
type ListColor struct {
	BG *int `json:"bg,omitempty"`
	FG *int `json:"fg,omitempty"`
}

// AutoSpawn is the "auto_spawn" object.
//
// Enabled and Cap are PROJECT-ONLY and are never inherited from the CLI layer:
// opting a project into sessions nobody asked for is a decision about that
// project, and a user-level `enabled: true` silently opting in every project
// is the failure the per-project switch exists to prevent. Read them with
// LoadProject.
//
// Interval and Placement are CLI-ONLY: there is one auto-spawn job for
// the whole database, so a per-project cadence has nothing to attach to. Read
// them with Load("").
type AutoSpawn struct {
	// Enabled opts the project in: "on", "off" or "unset". Absent or unset is
	// off, which is also the kill switch.
	Enabled OptInText `json:"enabled,omitempty"`

	// Cap is how many auto-spawned tasks may be outstanding (underway or
	// unverified) in the project at once. Zero means DefaultAutoSpawnCap.
	Cap int `json:"cap,omitempty"`

	// Interval is the job's cadence as a Go duration ("5m"). Empty means
	// DefaultAutoSpawnInterval. At most one task is spawned per interval.
	Interval string `json:"interval,omitempty"`

	// Placement is where a spawned window's tab lands in the task-session
	// server's tasks session, where every spawned window opens
	// (E-2234): "first", "last", "left" or "right", the last two relative to
	// that session's active window. Empty means DefaultAutoSpawnPlacement.
	Placement string `json:"placement,omitempty"`
}

const (
	// DefaultAutoSpawnCap is E-1815's initial cap on outstanding auto-spawned
	// work per project.
	DefaultAutoSpawnCap = 3

	// DefaultAutoSpawnInterval is the job cadence when none is configured.
	DefaultAutoSpawnInterval = "5m"

	// DefaultAutoSpawnPlacement puts an auto-spawned window after every
	// existing one, out of the way of the windows the user arranged. A manual
	// `task spawn` defaults to first instead, because its user asked for it.
	DefaultAutoSpawnPlacement = "last"
)

// Tmux is the "tmux" object: where Endless's own tmux servers live and how a
// terminal window is opened onto them (E-2240).
//
// Every field is read from the CLI layer (~/.config/endless/config.json) only,
// and none is merged from a project. The socket fields decide WHICH server
// every Endless command reaches; a project-level value would let two projects
// reach two different servers of the same name. The tasks session and the
// terminal are the user's for the same reason: one server serves every
// project, and one person sits in front of it.
//
// Empty means the built-in default, which tmuxservers.Resolve supplies.
type Tmux struct {
	// SocketDir is the directory both servers' sockets live in. Default
	// `/tmp/endless-<uid>`: short (a socket path is limited to ~104 bytes) and
	// independent of HOME. Endless creates it 0700 and refuses one it does not
	// own or that others can write.
	SocketDir string `json:"socket_dir,omitempty"`

	// ConsoleServer is the console server's socket file name inside SocketDir.
	// Default `endless-console`.
	ConsoleServer string `json:"console_server,omitempty"`

	// TasksServer is the task-session server's socket file name inside
	// SocketDir. Default `endless-tasks`.
	TasksServer string `json:"tasks_server,omitempty"`

	// TasksSession is the session on the task-session server where task
	// windows open. Default `tasks`.
	TasksSession string `json:"tasks_session,omitempty"`

	// Terminal is the command that opens a terminal window running a given
	// command, with `{cmd}` where the command goes — e.g. `ghostty -e {cmd}`
	// or `wezterm start -- {cmd}`. Run by `sh -c`, with `{cmd}` replaced by
	// the shell-quoted attach command. Empty: detect the terminal, and print
	// the attach commands when none is detected.
	Terminal string `json:"terminal,omitempty"`
}

// Documents is the per-project "documents" object. Currently holds only
// "rules" but may grow.
type Documents struct {
	Rules []string `json:"rules,omitempty"`
}

// Migrations is the per-project "migrations" object: where the project keeps
// its versioned migration files, so `endless worktree land` can refuse a land
// whose migrations would collide with ones main gained meanwhile (E-2184).
//
// Tool-agnostic by design: the land gate diffs these paths in git and knows
// nothing of goose, Alembic or Prisma.
type Migrations struct {
	// Dirs are repo-relative directories holding migration files.
	Dirs []string `json:"dirs,omitempty"`
}

// RootConfig satisfies cfgstore.RootConfig (marker method).
func (c *EndlessConfig) RootConfig() {}

// compile-time checks
var _ cfgstore.RootConfig = (*EndlessConfig)(nil)

// Verify is the "verify" object (E-2756).
//
// Targets maps a remote verify target's name (the `targets` a suite declares,
// such as "windows") to the SSH destination this user reaches it at, such as
// "tester@wintest.home". A destination is one person's machine, so it lives in
// the CLI layer (~/.config/endless/config.json) only: a committed project file
// naming one would break every other contributor's verify.
type Verify struct {
	Targets map[string]string `json:"targets,omitempty"`
}
