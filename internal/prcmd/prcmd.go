package prcmd

import (
	"encoding/json"
	"fmt"
	"github.com/mikeschinkel/endless/internal/delivery"
	"io"
	"os"
	"strings"

	"github.com/mikeschinkel/endless/internal/dbprovenance"
	"github.com/mikeschinkel/endless/internal/forge"
	"github.com/mikeschinkel/endless/internal/liveview"
	"github.com/mikeschinkel/endless/internal/monitor"
	"github.com/mikeschinkel/endless/internal/monitorvis"
	"github.com/mikeschinkel/endless/internal/refusal"
	"github.com/mikeschinkel/endless/internal/taskdelivery"
	"github.com/mikeschinkel/endless/internal/taskstatus"
)

const fallbackCols = 120

// Run dispatches `endless-go pr <verb>`.
func Run(args []string) {
	if len(args) == 0 {
		refusal.NoReport("endless-go pr: no verb given", "Pass a verb and retry").
			Command("pr").Text(usageText()).Exit(2)
	}
	verb, rest := args[0], args[1:]
	switch verb {
	case "-h", "--help", "help":
		fmt.Fprint(os.Stdout, usageText())
	case "rows":
		runRows(rest)
	case "status":
		runStatus(rest)
	case "task":
		runTask(rest)
	case "ids":
		runIDs(rest)
	case "view":
		runView(rest)
	case "create":
		runCreate(rest)
	default:
		refusal.Report(fmt.Sprintf("endless-go pr: unknown command %q", verb),
			"whether to reinstall endless and endless-go together as a matching pair",
		).Command("pr").Detail(usageText()).Exit(2)
	}
}

func fail(verb string, err error) {
	refusal.From(err).Command("pr " + verb).Exit(1)
}

func parse(fs interface{ Parse([]string) error }, verb string, args []string) {
	if err := fs.Parse(args); err != nil {
		refusal.NoReport(err.Error(), "Fix the flag and retry").Command("pr " + verb).Exit(2)
	}
}

// runRows dumps the view as JSON: `pr list` renders it.
func runRows(args []string) {
	fs := refusal.NewFlags("pr rows")
	var o Options
	fs.StringVar(&o.Project, "project", "", "one project's tasks (default: every project)")
	fs.IntVar(&o.Days, "days", 30, "how many days a merged or declined task stays listed")
	fs.BoolVar(&o.Viewer, "viewer", true, "resolve who an awaiting task waits on against the forge")
	parse(fs, "rows", args)
	db, err := monitor.DB()
	if err != nil {
		fail("rows", err)
	}
	rows, err := Rows(db, o)
	if err != nil {
		fail("rows", err)
	}
	if rows == nil {
		rows = []Row{}
	}
	if err = dbprovenance.EncodeIndent(os.Stdout, rows, "  "); err != nil {
		fail("rows", err)
	}
}

// runStatus draws the view once, or live with --monitor.
func runStatus(args []string) {
	fs := refusal.NewFlags("pr status")
	var o Options
	var live bool
	var cols int
	fs.StringVar(&o.Project, "project", "", "one project's tasks (default: every project)")
	fs.IntVar(&o.Days, "days", 30, "how many days a merged or declined task stays listed")
	fs.BoolVar(&live, "monitor", false, "redraw until interrupted (Ctrl-C): `pr monitor`")
	fs.IntVar(&cols, "cols", 0, "terminal width override (0 = auto-detect)")
	parse(fs, "status", args)
	o.Viewer = true
	db, err := monitor.DB()
	if err != nil {
		fail("status", err)
	}
	frame := func(w io.Writer, width int, color bool) (int, error) {
		rows, rerr := Rows(db, o)
		if rerr != nil {
			return 0, rerr
		}
		return Render(w, rows, width, color), nil
	}
	color := liveview.ColorEnabled()
	if live && isTTY() {
		var vis liveview.Visibility
		if gate := monitorvis.NewGate(os.Getenv("TMUX_PANE")); gate != nil {
			vis = gate
		}
		liveview.Loop(liveview.LoopConfig{
			Render: frame, ColsOverride: cols, FallbackCols: fallbackCols,
			Color: color, Visibility: vis,
			Fatal: func(err error) { fail("status", err) },
		})
		return
	}
	if _, err = frame(os.Stdout, liveview.DetectCols(cols, fallbackCols), color); err != nil {
		fail("status", err)
	}
}

func isTTY() bool {
	fi, err := os.Stdout.Stat()
	return err == nil && fi.Mode()&os.ModeCharDevice != 0
}

// Render draws the rows as a table fitted to cols and returns the rows drawn.
func Render(w io.Writer, rows []Row, cols int, color bool) int {
	waitingOthers, waitingYou := 0, 0
	for _, r := range rows {
		if r.Status == taskstatus.Awaiting {
			if r.Waits.Viewer {
				waitingYou++
			} else {
				waitingOthers++
			}
		}
	}
	fmt.Fprintf(w, "Pull requests — %d listed, %d awaiting others, %d awaiting you\n\n",
		len(rows), waitingOthers, waitingYou)
	if len(rows) == 0 {
		fmt.Fprintln(w, "No task delivers as a pull request or upstream. Set one with `endless task update <id> --delivery pr`.")
		return 0
	}
	header := fmt.Sprintf("  %-7s %-12s %-9s %-10s %-24s %-28s %s", "TASK", "PROJECT", "DELIVERY", "STATUS", "WAITING ON", "PULL REQUEST", "TITLE")
	fmt.Fprintln(w, clip(header, cols))
	for _, r := range rows {
		id := fmt.Sprintf("E-%d", r.ID)
		title := r.Title
		if r.SplitFrom != 0 {
			title = fmt.Sprintf("↳ (split from E-%d) %s", r.SplitFrom, title)
		}
		line := fmt.Sprintf("%s %-7s %-12s %-9s %-10s %-24s %-28s %s",
			taskstatus.Glyph(r.Status), id, trunc(r.Project, 12), r.Delivery, r.Status,
			trunc(r.Waits.Label, 24), trunc(shortPR(r.PRURL), 28), title)
		line = clip(line, cols)
		if color && r.Status == taskstatus.Awaiting && !r.Waits.Viewer {
			line = "\x1b[2m" + line + "\x1b[0m"
		}
		fmt.Fprintln(w, line)
	}
	return len(rows)
}

func trunc(s string, n int) string {
	r := []rune(s)
	if len(r) <= n {
		return s
	}
	return string(r[:n-1]) + "…"
}

func clip(s string, cols int) string {
	if cols <= 0 {
		return s
	}
	return trunc(s, cols)
}

// TaskState is one task's delivery, for `task show` and `worktree push`.
type TaskState struct {
	ID               int64         `json:"id"`
	Project          string        `json:"project"`
	Root             string        `json:"root"`
	Title            string        `json:"title"`
	Description      string        `json:"description"`
	Status           string        `json:"status"`
	Delivery         string        `json:"delivery"`
	Source           string        `json:"delivery_source"`
	MergesLocally    bool          `json:"merges_locally"`
	Submits          bool          `json:"submits_externally"`
	NeedsCleanBranch bool          `json:"needs_clean_branch"`
	SettlesAs        string        `json:"settles_as"`
	PRURL            string        `json:"pr_url,omitempty"`
	WaitingOn        string        `json:"waiting_on,omitempty"`
	Waits            forge.Waiting `json:"waits"`
}

func runTask(args []string) {
	fs := refusal.NewFlags("pr task")
	id := fs.Int64("id", 0, "task id")
	viewer := fs.Bool("viewer", false, "resolve who an awaiting task waits on against the forge")
	parse(fs, "task", args)
	if *id == 0 {
		refusal.NoReport("--id is required", "Pass --id and retry").Command("pr task").Exit(2)
	}
	db, err := monitor.DB()
	if err != nil {
		fail("task", err)
	}
	td, err := taskdelivery.ForTask(db, *id)
	if err != nil {
		fail("task", err)
	}
	var status, prURL, waitingOn, project, title, description string
	if err = db.QueryRow(`SELECT t.status, COALESCE(t.pr_url, ''), COALESCE(t.waiting_on, ''),
	                             p.name, t.title, COALESCE(t.description, '')
	                        FROM tasks t JOIN projects p ON p.id = t.project_id WHERE t.id = ?`, *id).
		Scan(&status, &prURL, &waitingOn, &project, &title, &description); err != nil {
		fail("task", err)
	}
	r := td.Resolution
	p := r.Delivery.Props()
	st := TaskState{ID: *id, Project: project, Root: td.Root, Title: title,
		Description: description, Status: status,
		Delivery: r.Delivery.String(), Source: string(r.Source),
		MergesLocally: p.MergesLocally, Submits: p.SubmitsExternally,
		NeedsCleanBranch: r.NeedsCleanBranch(), SettlesAs: p.SettlesAs,
		PRURL: prURL, WaitingOn: waitingOn}
	if status == taskstatus.Awaiting {
		st.Waits = forge.Waiting{Label: waitingOn}
		if *viewer {
			st.Waits = forge.WaitsOn(waitingOn, prURL)
		}
	}
	if err = dbprovenance.EncodeIndent(os.Stdout, st, "  "); err != nil {
		fail("task", err)
	}
}

// runIDs prints, as JSON, the ids of the tasks whose resolved delivery is
// one of --delivery's comma-separated slugs.
func runIDs(args []string) {
	fs := refusal.NewFlags("pr ids")
	project := fs.String("project", "", "one project's tasks (default: every project)")
	want := fs.String("delivery", "", "comma-separated delivery slugs")
	parse(fs, "ids", args)
	var set []delivery.Delivery
	for _, slug := range strings.Split(*want, ",") {
		if slug = strings.TrimSpace(slug); slug == "" {
			continue
		}
		d, err := delivery.Parse(slug)
		if err != nil {
			refusal.NoReport(err.Error(), "Name deliveries endless-go knows and retry").Command("pr ids").Exit(2)
		}
		set = append(set, d)
	}
	if len(set) == 0 {
		refusal.NoReport("--delivery is required", "Pass --delivery and retry").Command("pr ids").Exit(2)
	}
	db, err := monitor.DB()
	if err != nil {
		fail("ids", err)
	}
	ids, err := Matching(db, *project, set)
	if err != nil {
		fail("ids", err)
	}
	if err = dbprovenance.EncodeIndent(os.Stdout, ids, "  "); err != nil {
		fail("ids", err)
	}
}

// runView prints a pull request's state as JSON: what `pr sync` acts on.
func runView(args []string) {
	fs := refusal.NewFlags("pr view")
	url := fs.String("url", "", "the pull request's URL")
	parse(fs, "view", args)
	if *url == "" {
		refusal.NoReport("--url is required", "Pass --url and retry").Command("pr view").Exit(2)
	}
	pr, err := forge.ViewPR(*url)
	if err != nil {
		fail("view", err)
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	if err = enc.Encode(pr); err != nil {
		fail("view", err)
	}
}

// runCreate opens a pull request and prints its URL and who it waits on; or,
// when one is already open from the branch, reports that one.
func runCreate(args []string) {
	fs := refusal.NewFlags("pr create")
	dir := fs.String("dir", "", "the checkout to run in")
	base := fs.String("base", "", "the branch to merge into")
	head := fs.String("head", "", "the branch to merge")
	title := fs.String("title", "", "the pull request's title")
	bodyFile := fs.String("body-file", "", "a file holding the pull request's body")
	parse(fs, "create", args)
	if *dir == "" || *base == "" || *head == "" || *title == "" {
		refusal.NoReport("--dir, --base, --head and --title are required", "Pass them and retry").
			Command("pr create").Exit(2)
	}
	body := ""
	if *bodyFile != "" {
		b, err := os.ReadFile(*bodyFile)
		if err != nil {
			fail("create", err)
		}
		body = string(b)
	}
	url, err := forge.ExistingPR(*dir, *head)
	created := false
	if err == nil && url == "" {
		url, err = forge.CreatePR(*dir, *base, *head, *title, body)
		created = true
	}
	if err != nil {
		fail("create", err)
	}
	waiting := forge.MaintainersRole
	if pr, verr := forge.ViewPR(url); verr == nil {
		waiting = pr.WaitingOn()
	}
	out := struct {
		URL       string `json:"url"`
		Created   bool   `json:"created"`
		WaitingOn string `json:"waiting_on"`
	}{url, created, waiting}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	if err = enc.Encode(out); err != nil {
		fail("create", err)
	}
}

func usageText() string {
	return strings.Join([]string{
		"Usage: endless-go pr <verb> [flags]",
		"Verbs:",
		"  rows   [--project P] [--days N]           every pr/upstream task, as JSON",
		"  status [--project P] [--days N] [--monitor] [--cols N]   the view, drawn",
		"  task   --id N [--viewer]                  one task's delivery, as JSON",
		"  ids    --delivery a,b [--project P]       ids of tasks with those resolved deliveries",
		"  view   --url U                            a pull request's state, as JSON",
		"  create --dir D --base B --head H --title T [--body-file F]   open a pull request",
		"",
	}, "\n")
}
