package deptype_test

import (
	"os"
	"regexp"
	"sort"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/deptype"
)

func TestGatingHoldsBlocksAndShipsIn(t *testing.T) {
	if got := deptype.GatingSQL; got != "'blocks', 'ships_in'" {
		t.Errorf("GatingSQL = %q", got)
	}
	for _, typ := range []string{"blocks", "ships_in"} {
		if !deptype.IsGating(typ) {
			t.Errorf("IsGating(%q) = false", typ)
		}
	}
	for _, typ := range []string{"precedes", "relates_to", "cleans_up"} {
		if deptype.IsGating(typ) {
			t.Errorf("IsGating(%q) = true", typ)
		}
	}
}

// TestGatingMatchesPython keeps the Go list and Python's GATING_DEP_TYPES the
// same set: a gating type known to one half only would gate a task in one
// surface and release it in another.
func TestGatingMatchesPython(t *testing.T) {
	src, err := os.ReadFile("../../src/endless/task_cmd.py")
	if err != nil {
		t.Fatalf("read task_cmd.py: %v", err)
	}
	m := regexp.MustCompile(`(?m)^GATING_DEP_TYPES = \(([^)]*)\)`).FindSubmatch(src)
	if m == nil {
		t.Fatal("GATING_DEP_TYPES not found in task_cmd.py")
	}
	var py []string
	for _, q := range regexp.MustCompile(`"([a-z_]+)"`).FindAllSubmatch(m[1], -1) {
		py = append(py, string(q[1]))
	}
	goList := append([]string(nil), deptype.Gating...)
	sort.Strings(py)
	sort.Strings(goList)
	if strings.Join(py, ",") != strings.Join(goList, ",") {
		t.Errorf("Python GATING_DEP_TYPES %v != Go Gating %v", py, goList)
	}
}
