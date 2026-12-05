// Package forge is Endless's one door to a code forge (E-2787): opening a pull
// request, reading its state, and asking who the viewer is and whether they
// can merge into a repository. Today it drives GitHub through the `gh` CLI;
// E-2792 moves it behind a pluggable adapter with brokered credentials, and
// every caller already goes through here, so that change has one place to
// land.
//
// The viewer's login and their push permission per repository are cached per
// machine for a day: `session status` and `pr monitor` ask on every redraw,
// and the answers rarely change.
package forge

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
)

// GH is the gh executable; tests point it at a fake.
var GH = "gh"

// CacheTTL is how long a cached login or permission is trusted.
var CacheTTL = 24 * time.Hour

// CachePath is the per-machine cache file; tests point it at a temp file.
var CachePath = func() string {
	dir, err := os.UserCacheDir()
	if err != nil {
		return ""
	}
	return filepath.Join(dir, "endless", "forge.json")
}

// ErrNoForge means gh is not installed or cannot run.
var ErrNoForge = errors.New("forge: gh is not available")

// MaintainersRole is the waiting_on entry meaning "whoever can merge into the
// pull request's base repository".
const MaintainersRole = "maintainers"

func run(dir string, args ...string) ([]byte, error) {
	path, err := exec.LookPath(GH)
	if err != nil {
		return nil, ErrNoForge
	}
	cmd := exec.Command(path, args...)
	cmd.Dir = dir
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		msg := strings.TrimSpace(stderr.String())
		if msg == "" {
			msg = err.Error()
		}
		return nil, fmt.Errorf("gh %s: %s", strings.Join(args[:min(2, len(args))], " "), msg)
	}
	return out, nil
}

// PR is what Endless reads from a pull request.
type PR struct {
	URL    string `json:"url"`
	Number int    `json:"number"`
	// State is OPEN, MERGED or CLOSED.
	State string `json:"state"`
	// ReviewDecision is CHANGES_REQUESTED, APPROVED, REVIEW_REQUIRED or "".
	ReviewDecision string `json:"review_decision"`
	// Reviewers are the logins whose review is requested.
	Reviewers []string `json:"reviewers"`
	// Repo is the base repository, owner/name.
	Repo string `json:"repo"`
	// Closing is the last comment by someone other than the author: on a PR
	// closed unmerged, the closer's explanation, if they left one.
	Closing string `json:"closing,omitempty"`
}

// Merged and Closed name the terminal states.
func (p PR) Merged() bool { return p.State == "MERGED" }
func (p PR) Closed() bool { return p.State == "CLOSED" }

// ChangesRequested reports whether the latest review asks for changes.
func (p PR) ChangesRequested() bool { return p.ReviewDecision == "CHANGES_REQUESTED" }

// WaitingOn is who an open PR waits on: its requested reviewers, or the
// maintainers role when nobody is named yet.
func (p PR) WaitingOn() string {
	if len(p.Reviewers) > 0 {
		return strings.Join(p.Reviewers, ",")
	}
	return MaintainersRole
}

var prURL = regexp.MustCompile(`^https?://[^/]+/([^/]+/[^/]+)/pull/(\d+)`)

// RepoOf returns owner/name from a pull request URL.
func RepoOf(url string) (string, bool) {
	m := prURL.FindStringSubmatch(url)
	if m == nil {
		return "", false
	}
	return m[1], true
}

// ViewPR reads a pull request by URL.
func ViewPR(url string) (PR, error) {
	out, err := run("", "pr", "view", url, "--json",
		"url,number,state,reviewDecision,reviewRequests,comments,author")
	if err != nil {
		return PR{}, err
	}
	var raw struct {
		URL            string `json:"url"`
		Number         int    `json:"number"`
		State          string `json:"state"`
		ReviewDecision string `json:"reviewDecision"`
		ReviewRequests []struct {
			Login string `json:"login"`
			Name  string `json:"name"`
		} `json:"reviewRequests"`
		Author struct {
			Login string `json:"login"`
		} `json:"author"`
		Comments []struct {
			Author struct {
				Login string `json:"login"`
			} `json:"author"`
			Body string `json:"body"`
		} `json:"comments"`
	}
	if err = json.Unmarshal(out, &raw); err != nil {
		return PR{}, fmt.Errorf("gh pr view %s: %w", url, err)
	}
	pr := PR{URL: raw.URL, Number: raw.Number, State: raw.State, ReviewDecision: raw.ReviewDecision}
	if pr.URL == "" {
		pr.URL = url
	}
	pr.Repo, _ = RepoOf(pr.URL)
	for _, r := range raw.ReviewRequests {
		who := r.Login
		if who == "" {
			who = r.Name // a requested team
		}
		if who != "" {
			pr.Reviewers = append(pr.Reviewers, who)
		}
	}
	for i := len(raw.Comments) - 1; i >= 0; i-- {
		if c := raw.Comments[i]; c.Author.Login != raw.Author.Login {
			pr.Closing = strings.TrimSpace(c.Body)
			break
		}
	}
	return pr, nil
}

// CreatePR opens a pull request from head onto base in the repository checked
// out at dir, and returns its URL.
func CreatePR(dir, base, head, title, body string) (string, error) {
	out, err := run(dir, "pr", "create", "--base", base, "--head", head, "--title", title, "--body", body)
	if err != nil {
		return "", err
	}
	lines := strings.Fields(strings.TrimSpace(string(out)))
	if len(lines) == 0 {
		return "", fmt.Errorf("gh pr create printed no URL")
	}
	return lines[len(lines)-1], nil
}

// ExistingPR returns the URL of an open pull request from head, or "".
func ExistingPR(dir, head string) (string, error) {
	out, err := run(dir, "pr", "list", "--head", head, "--state", "open", "--json", "url", "--jq", ".[0].url // \"\"")
	if err != nil {
		return "", err
	}
	return strings.TrimSpace(string(out)), nil
}

// Login is the viewer's forge login, cached per machine.
func Login() (string, error) {
	return cached("login", func() (string, error) {
		out, err := run("", "api", "user", "--jq", ".login")
		return strings.TrimSpace(string(out)), err
	})
}

// CanPush reports whether the viewer can push to repo (owner/name), cached
// per machine: what "maintainers" means for that viewer.
func CanPush(repo string) (bool, error) {
	v, err := cached("push:"+repo, func() (string, error) {
		out, err := run("", "api", "repos/"+repo, "--jq", ".permissions.push")
		return strings.TrimSpace(string(out)), err
	})
	return v == "true", err
}

// Waiting is who an `awaiting` task waits on, for one viewer.
type Waiting struct {
	// Viewer is true when the viewer is one of them: a login matches theirs,
	// or the maintainers role is listed and they can push to the base repo.
	Viewer bool `json:"viewer"`
	// Label names who it waits on: "you", or the entries, with the
	// maintainers role spelled "maintainers of owner/name".
	Label string `json:"label"`
}

// WaitsOn resolves a waiting_on value for the viewer. A forge that cannot
// answer leaves Viewer false and the label naming the entries.
func WaitsOn(waitingOn, prURL string) Waiting {
	entries := splitEntries(waitingOn)
	repo, _ := RepoOf(prURL)
	if len(entries) == 0 {
		return Waiting{Label: "someone outside Endless"}
	}
	login, _ := Login()
	labels := make([]string, len(entries))
	viewer := false
	for i, e := range entries {
		labels[i] = e
		switch {
		case e == MaintainersRole:
			if repo != "" {
				labels[i] = "maintainers of " + repo
				if ok, _ := CanPush(repo); ok {
					viewer = true
				}
			}
		case login != "" && strings.EqualFold(strings.TrimPrefix(e, "@"), login):
			viewer = true
		}
	}
	if viewer {
		return Waiting{Viewer: true, Label: "you"}
	}
	return Waiting{Label: strings.Join(labels, ", ")}
}

func splitEntries(s string) []string {
	var out []string
	for _, p := range strings.Split(s, ",") {
		if p = strings.TrimSpace(p); p != "" {
			out = append(out, p)
		}
	}
	return out
}

type cacheEntry struct {
	Value string    `json:"value"`
	At    time.Time `json:"at"`
}

var cacheMu sync.Mutex

// cached returns a fresh cached value for key, else computes, stores and
// returns it. A failed computation is not cached.
func cached(key string, compute func() (string, error)) (string, error) {
	cacheMu.Lock()
	defer cacheMu.Unlock()
	path := CachePath()
	entries := map[string]cacheEntry{}
	if path != "" {
		if b, err := os.ReadFile(path); err == nil {
			_ = json.Unmarshal(b, &entries)
		}
	}
	if e, ok := entries[key]; ok && time.Since(e.At) < CacheTTL {
		return e.Value, nil
	}
	v, err := compute()
	if err != nil {
		return "", err
	}
	entries[key] = cacheEntry{Value: v, At: time.Now()}
	if path != "" {
		if b, merr := json.Marshal(entries); merr == nil {
			if os.MkdirAll(filepath.Dir(path), 0o755) == nil {
				_ = os.WriteFile(path, b, 0o600)
			}
		}
	}
	return v, nil
}
