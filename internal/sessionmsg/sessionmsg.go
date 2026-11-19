// Package sessionmsg sends a message into a running Claude session (E-2664).
//
// Claude Code delivers a message from one session to another with its
// SendMessage tool, and only a Claude session can call it. So the sender is a
// throwaway `claude -p` (E-2269's proof of concept, first used by the error
// triage job): a headless Claude allowed only the three tools a cross-session
// message needs, which lists the running agents, finds the one in the given
// tmux pane, sends it the text verbatim, and reports what happened in one word.
//
// Lifted out of internal/triagejob when `task approve` became its second user:
// approving a plan task sends the planning session the handoff for the type
// the task became. Both callers address the session by its pane on Endless's
// task-session server, where every session pane is (E-2519).
package sessionmsg

import (
	"context"
	"database/sql"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"github.com/mikeschinkel/endless/internal/monitor"
)

// Delivery is what the sender reported.
type Delivery string

const (
	// Delivered: SendMessage accepted the message for delivery now.
	Delivered Delivery = "DELIVERED"
	// Held: SendMessage queued it for later delivery.
	Held Delivery = "HELD"
	// NotFound: no running agent is in the pane.
	NotFound Delivery = "NOT_FOUND"
	// Failed: anything else, including a sender that could not say.
	Failed Delivery = "FAILED"
)

// Accepted reports whether the message reached, or will reach, the session.
func (d Delivery) Accepted() bool { return d == Delivered || d == Held }

// Timeout bounds one sender: it lists agents, sends one message and exits.
const Timeout = 3 * time.Minute

// Prompt is the sender's whole job: find the agent in the given tmux pane and
// SendMessage it the text, then say what happened in one word ParseDelivery can
// read. Finding by pane rather than by name covers every naming scheme a
// session has ever had, and Endless already knows the pane.
func Prompt(pane, message string) string {
	var b strings.Builder
	fmt.Fprintf(&b, "You are a one-shot message relay for Endless. Do exactly this and nothing else:\n")
	fmt.Fprintf(&b, "1. Call ListAgents (load it and SendMessage with ToolSearch first if they are deferred).\n")
	fmt.Fprintf(&b, "2. Find the one agent whose tmux location ends with the pane id %s "+
		"(it is listed like `tmux <session>:@<window>.%s`).\n", pane, pane)
	fmt.Fprintf(&b, "3. Send that agent the message between the markers below, verbatim, with SendMessage.\n\n")
	fmt.Fprintf(&b, "Then end your reply with exactly one of these words on a line of its own:\n")
	fmt.Fprintf(&b, "%s - SendMessage accepted the message for delivery now\n", Delivered)
	fmt.Fprintf(&b, "%s - SendMessage said the message is held, queued, or will be delivered later\n", Held)
	fmt.Fprintf(&b, "%s - no listed agent is in pane %s\n", NotFound, pane)
	fmt.Fprintf(&b, "%s - anything else\n\n", Failed)
	fmt.Fprintf(&b, "<<<MESSAGE\n%s\nMESSAGE>>>\n", message)
	return b.String()
}

// ParseDelivery reads the sender's verdict from its last non-empty line.
// Anything unrecognised is a failure: a sender that cannot say it delivered
// did not deliver.
func ParseDelivery(out string) Delivery {
	lines := strings.Split(strings.TrimSpace(out), "\n")
	for i := len(lines) - 1; i >= 0; i-- {
		line := strings.ToUpper(strings.Trim(strings.TrimSpace(lines[i]), "*`.:!- "))
		if line == "" {
			continue
		}
		for _, d := range []Delivery{Delivered, Held, NotFound, Failed} {
			if line == string(d) || strings.HasPrefix(line, string(d)+" ") {
				return d
			}
		}
		return Failed
	}
	return Failed
}

// Send runs the sender against `pane`. `folder` names its working folder under
// Endless's config dir: Claude Code names a session after its folder, so it is
// what the messaged session sees the message come from. Hooks are off so the
// sender never registers as an Endless session.
//
// The prompt comes BEFORE --allowedTools: that flag takes several values and
// swallows a prompt that follows it.
func Send(ctx context.Context, pane, message, folder string) (d Delivery, err error) {
	var bin, dir string
	var out []byte
	var cancel context.CancelFunc

	bin, err = exec.LookPath("claude")
	if err != nil {
		return Failed, fmt.Errorf("%w: claude is not on PATH", err)
	}
	dir = filepath.Join(monitor.ConfigDir(), folder)
	if err = os.MkdirAll(dir, 0o755); err != nil {
		return Failed, fmt.Errorf("creating the sender's folder: %w", err)
	}

	ctx, cancel = context.WithTimeout(ctx, Timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, bin, "-p", Prompt(pane, message),
		"--settings", `{"disableAllHooks":true}`,
		"--allowedTools", "SendMessage,ListAgents,ToolSearch")
	cmd.Dir = dir
	cmd.Env = ChildEnv()
	out, err = cmd.Output()
	if err != nil {
		return Failed, fmt.Errorf("claude -p sender: %w: %s", err, TailOf(string(out)))
	}
	return ParseDelivery(string(out)), nil
}

// agentMarkers are the variables that mark a process as an agent's, or as one
// particular session's. A sender started by Endless is neither, so they are
// stripped: an inherited session id would credit the child's events to
// whichever session happened to run the command.
var agentMarkers = []string{"CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT",
	"AI_AGENT", "ENDLESS_AUDIENCE", "ENDLESS_SESSION_ID"}

// ChildEnv is this process's environment without the agent markers.
func ChildEnv() (env []string) {
	for _, kv := range os.Environ() {
		name, _, _ := strings.Cut(kv, "=")
		strip := false
		for _, m := range agentMarkers {
			if name == m {
				strip = true
				break
			}
		}
		if !strip {
			env = append(env, kv)
		}
	}
	return env
}

const tailLimit = 2000

// TailOf is the last tailLimit bytes of s, for an error message.
func TailOf(s string) string {
	s = strings.TrimSpace(s)
	if len(s) > tailLimit {
		s = "…" + s[len(s)-tailLimit:]
	}
	return s
}

// PaneOnTasksServer returns `address` when it is a pane id on Endless's
// task-session server, else "". A pane id means something only on the server
// that issued it, under its id or an alias of it (`server` is the uuid the
// session's process row was recorded under).
func PaneOnTasksServer(db *sql.DB, address, server string) (string, error) {
	here := monitor.TasksServerUUID()
	if !strings.HasPrefix(address, "%") || here == "" {
		return "", nil
	}
	same, err := monitor.SameTmuxServer(db, server, here)
	if err != nil || !same {
		return "", err
	}
	return address, nil
}

// SessionPane is the pane of Endless session `id` on the task-session server,
// or "" when it has none there.
func SessionPane(db *sql.DB, id int64) (string, error) {
	var address, server string
	err := db.QueryRow(`
		SELECT COALESCE(p.address, ''), COALESCE(p.server_uuid, '')
		  FROM sessions s
		  LEFT JOIN processes p ON p.id = s.process_id
		 WHERE s.id = ?`, id).Scan(&address, &server)
	if err == sql.ErrNoRows {
		return "", nil
	}
	if err != nil {
		return "", fmt.Errorf("reading ES-%d: %w", id, err)
	}
	return PaneOnTasksServer(db, address, server)
}
