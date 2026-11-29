package gomod

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"

	"golang.org/x/mod/module"
)

// State is whether a required version can be had.
type State string

const (
	// StatePublished: the Go module proxy (whatever GOPROXY names) resolves it.
	StatePublished State = "published"
	// StateTaggedUnresolvable: the repository has the tag, the proxy does not
	// resolve it — usually a tag pushed but never fetched through the proxy,
	// or a tag whose module is broken.
	StateTaggedUnresolvable State = "tagged-not-resolvable"
	// StateNeverTagged: neither the proxy nor the repository knows it.
	StateNeverTagged State = "never-tagged"
	// StateReplaced: the requiring go.mod replaces it. That decides only how
	// the requiring module builds itself; see Floor.Upstream.
	StateReplaced State = "replaced"
	// StatePlaceholder: the version is v0.0.0-00010101000000-000000000000, which
	// the go command writes for a module that only a replace provides — a test
	// module requiring the module beside it, say. It names no version and can
	// never be published, so it is not a floor anyone can raise.
	StatePlaceholder State = "placeholder"
	// StateUnknown: the proxy does not resolve it and the repository could not
	// be asked.
	StateUnknown State = "unknown"
)

// Unpublished reports whether s is a version nobody else can build against.
// StateReplaced is not an answer to that; ask Floor.Unpublished.
func (s State) Unpublished() bool {
	return s != StatePublished && s != StateReplaced && s != StatePlaceholder
}

// placeholderVersion is the zero pseudo-version; see StatePlaceholder.
const placeholderVersion = "v0.0.0-00010101000000-000000000000"

// resolve asks the go command which of mods the module proxy resolves. It is
// one `go list -m -e` for all of them, run outside any module and with
// GOWORK=off so neither the caller's module nor a workspace can satisfy a
// version the proxy does not have. GOPROXY, GOPRIVATE, GONOSUMDB and the rest
// pass through: "published" means what the go command will resolve for anyone
// configured as the caller is.
//
// The answer maps each path@version to "" when it resolves, else to the go
// command's reason.
func resolve(mods []module.Version) (missing map[string]string, err error) {
	var stdout, stderr bytes.Buffer
	var empty string
	var dec *json.Decoder

	missing = make(map[string]string)
	if len(mods) == 0 {
		goto end
	}
	empty, err = os.MkdirTemp("", "endless-gomod-resolve-*")
	if err != nil {
		goto end
	}
	defer func() { _ = os.RemoveAll(empty) }()
	{
		args := []string{"list", "-m", "-e", "-json"}
		for _, m := range mods {
			args = append(args, m.Path+"@"+m.Version)
		}
		cmd := exec.Command("go", args...)
		cmd.Dir = empty
		cmd.Env = append(os.Environ(), "GOWORK=off")
		cmd.Stdout = &stdout
		cmd.Stderr = &stderr
		err = cmd.Run()
	}
	if err != nil {
		err = fmt.Errorf("go list -m: %w: %s", err, strings.TrimSpace(stderr.String()))
		goto end
	}
	dec = json.NewDecoder(&stdout)
	for {
		var r struct {
			Path, Version string
			Error         *struct{ Err string }
		}
		err = dec.Decode(&r)
		if errors.Is(err, io.EOF) {
			err = nil
			break
		}
		if err != nil {
			goto end
		}
		reason := ""
		if r.Error != nil {
			reason = r.Error.Err
		}
		missing[r.Path+"@"+r.Version] = reason
	}
end:
	return missing, err
}

// repoTags reads a repository's tag names with git ls-remote, caching per URL
// so a scan asks each repository once.
type repoTags struct {
	cache map[string]map[string]bool
	errs  map[string]error
}

func newRepoTags() *repoTags {
	return &repoTags{cache: map[string]map[string]bool{}, errs: map[string]error{}}
}

func (t *repoTags) has(url, tag string) (found bool, err error) {
	tags, ok := t.cache[url]
	if !ok {
		err = t.errs[url]
		if err != nil {
			goto end
		}
		var refs map[string]string
		refs, err = lsRemote("", url, "--tags")
		if err != nil {
			t.errs[url] = err
			goto end
		}
		tags = make(map[string]bool, len(refs))
		for name := range refs {
			tags[strings.TrimPrefix(name, "refs/tags/")] = true
		}
		t.cache[url] = tags
	}
	found = tags[tag]
end:
	return found, err
}

// Repo says where a module path's tags live: the repository URL, and the
// module path that sits at that repository's root.
type Repo struct {
	URL      string
	RootPath string
}

// knownHosts are the hosts whose module paths map onto repositories as
// host/owner/name, with any further elements a directory inside it.
var knownHosts = map[string]bool{
	"github.com":    true,
	"gitlab.com":    true,
	"bitbucket.org": true,
	"codeberg.org":  true,
}

// RepoFor works out where modulePath's tags live. On a known host the
// repository is the first three path elements; anywhere else the module
// itself is taken as the repository root. url, when given, replaces the
// https:// URL that guess produces — for a mirror, a private host, or a
// module path whose repository lives somewhere its name does not say.
func RepoFor(modulePath, url string) Repo {
	prefix, _, ok := module.SplitPathVersion(modulePath)
	if !ok {
		prefix = modulePath
	}
	root := prefix
	parts := strings.Split(prefix, "/")
	if knownHosts[parts[0]] && len(parts) >= 3 {
		root = strings.Join(parts[:3], "/")
	}
	if url == "" {
		url = "https://" + root
	}
	return Repo{URL: url, RootPath: root}
}

// tagFor is the tag that releases path@version in repo: the directory under
// the repository root, then the version. A /vN major suffix is not a
// directory.
func (r Repo) tagFor(path, version string) string {
	prefix, _, ok := module.SplitPathVersion(path)
	if !ok {
		prefix = path
	}
	dir := strings.TrimPrefix(strings.TrimPrefix(prefix, r.RootPath), "/")
	if dir == "" {
		return version
	}
	return dir + "/" + version
}

// classify settles the state of each unresolved require by asking its
// repository for the tag. The proxy has already decided "not published";
// this only says which kind of not.
func classify(repo Repo, tags *repoTags, path, version string) (state State, detail string) {
	found, err := tags.has(repo.URL, repo.tagFor(path, version))
	switch {
	case err != nil:
		state, detail = StateUnknown, fmt.Sprintf("not resolvable, and %s could not be asked for tag %s: %v", repo.URL, repo.tagFor(path, version), err)
	case found:
		state, detail = StateTaggedUnresolvable, fmt.Sprintf("%s has tag %s", repo.URL, repo.tagFor(path, version))
	default:
		state, detail = StateNeverTagged, fmt.Sprintf("%s has no tag %s", repo.URL, repo.tagFor(path, version))
	}
	return state, detail
}
