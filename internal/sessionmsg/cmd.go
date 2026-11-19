package sessionmsg

import (
	"context"
	"fmt"
	"os"

	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/refusal"
)

// Run implements `endless-go session-send --session <id> --message-file <path>
// [--from <folder>]`: send a running Endless session a message (E-2664). The
// Python CLI's `task approve` calls it to hand a plan task's planning session
// the handoff for the type the task became.
//
// Prints the delivery word (DELIVERED, HELD, NOT_FOUND, FAILED) on stdout.
//
// Exit codes:
//
//	0  the message was delivered or queued for delivery
//	1  it was not: the session has no pane on the task-session server, no
//	   running agent is in that pane, or the sender failed
//	2  usage error
func Run(args []string) {
	fs := refusal.NewFlags("session-send")
	var (
		session = fs.Int64("session", 0, "Endless session id (ES-<n>, the number)")
		file    = fs.String("message-file", "", "File holding the message, sent verbatim")
		from    = fs.String("from", "endless", "Sender's folder name; the session sees the message come from it")
	)
	if err := fs.Parse(args); err != nil {
		// NO-REPORT: a flag the caller typed, fixed by retyping it.
		refusal.NoReport(err.Error(), "Fix the flag and retry").
			Command("session-send").Text(fs.Output()).Exit(2)
	}
	if *session <= 0 || *file == "" {
		refusal.NoReport("endless-go session-send: --session and --message-file are required",
			"Pass both and retry").Command("session-send").Exit(2)
	}
	message, err := os.ReadFile(*file)
	if err != nil {
		refusal.NoReport(fmt.Sprintf("endless-go session-send: reading %s: %v", *file, err),
			"Pass a readable --message-file and retry").Command("session-send").Exit(2)
	}
	db, err := monitor.DB()
	if err != nil {
		refusal.Faultf("endless-go session-send: opening the database: %v", err).
			Command("session-send").Exit(1)
	}
	pane, err := SessionPane(db, *session)
	if err != nil {
		refusal.Faultf("endless-go session-send: %v", err).
			Command("session-send").Exit(1)
	}
	if pane == "" {
		fmt.Println(NotFound)
		os.Exit(1)
	}
	d, err := Send(context.Background(), pane, string(message), *from)
	fmt.Println(d)
	if err != nil {
		// WARN: the caller already knows the message was not sent (the exit
		// code), and the approval it follows stands; this says why.
		refusal.Warn(err.Error(), "Tell the session to run the step the message carried").
			Command("session-send").Print()
	}
	if !d.Accepted() {
		os.Exit(1)
	}
}
