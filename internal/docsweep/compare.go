package docsweep

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"

	"github.com/mikeschinkel/endless/internal/docmirror"
	"github.com/mikeschinkel/endless/internal/monitor"
)

// MirrorVerdict is what CompareMirror found for one path.
type MirrorVerdict string

const (
	// MirrorMatches is a mirror whose bytes equal its column. Committing it
	// records nothing but what the database already says.
	MirrorMatches MirrorVerdict = "match"

	// MirrorDiffers is a mirror whose bytes, or whose absence, disagree with its
	// column: a hand edit, or a write the sweep has not yet repaired.
	MirrorDiffers MirrorVerdict = "differs"

	// NotAMirror is a path no column owns.
	NotAMirror MirrorVerdict = "other"
)

var itemsCapture = regexp.MustCompile(`(?:^|/)\.endless/tasks/e-(\d+)/` + docmirror.ItemsStem + `\.toml$`)

// CompareMirror reports whether the file at rel under root says exactly what
// its column says (E-2703). It is the sweep's own content judgement, asked of
// one path, so that `worktree land` can commit an uncommitted mirror the
// database vouches for and refuse one it does not, without a second copy of
// the path resolver.
//
// The comparison is byte for byte, as writeIfDifferent's is. An empty column
// matches only an empty file: the sweep never writes from empty content, so a
// file that disagrees with an empty column is not one it would produce.
func CompareMirror(root, rel string) (verdict MirrorVerdict, err error) {
	var want string

	switch {
	case itemsCapture.MatchString(rel):
		m := itemsCapture.FindStringSubmatch(rel)
		var id int64
		id, err = strconv.ParseInt(m[1], 10, 64)
		if err != nil {
			return NotAMirror, nil
		}
		want, err = monitor.PlanItemsTOML(id)
	default:
		src, ok := docmirror.Resolve(rel)
		if !ok {
			return NotAMirror, nil
		}
		if src.DecisionID != 0 {
			want, err = monitor.DecisionBody(src.DecisionID)
		} else {
			want, err = monitor.TaskContent(src.TaskID, src.Name)
		}
	}
	if err != nil {
		return "", fmt.Errorf("read the column behind %s: %w", rel, err)
	}

	got, err := os.ReadFile(filepath.Join(root, rel))
	switch {
	case errors.Is(err, os.ErrNotExist):
		return MirrorDiffers, nil
	case err != nil:
		return "", fmt.Errorf("read %s: %w", rel, err)
	}
	if string(got) == want {
		return MirrorMatches, nil
	}
	return MirrorDiffers, nil
}
