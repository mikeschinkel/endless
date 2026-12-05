package delivery_test

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/delivery"
)

// deliveryConstants are the exported enum constants a comparison could name.
var deliveryConstants = map[string]bool{"Land": true, "PR": true, "Upstream": true, "Outcome": true}

// sqlDeliverySlug catches SQL filtering on a delivery's slug.
var sqlDeliverySlug = regexp.MustCompile(`slug\s*(=|!=|<>|IN\s*\(|NOT IN\s*\()\s*'(` +
	strings.Join(delivery.Slugs(), "|") + `)'`)

// TestNoDeliveryNameBranches is ED-1623's guard for deliveries (E-2787): code
// outside internal/delivery branches on what a delivery declares
// (MergesLocally, SubmitsExternally, ...), never on which delivery it is. It
// fails on a comparison or `case` against a delivery constant or its String(),
// and on SQL filtering on a delivery slug.
//
// Bare string literals are not checked, unlike the type guard: "land" is also
// a subcommand name and "outcome" a content name, so a literal match would be
// noise.
func TestNoDeliveryNameBranches(t *testing.T) {
	root := filepath.Join("..", "..")
	for _, dir := range []string{"internal", "cmd"} {
		err := filepath.WalkDir(filepath.Join(root, dir), func(path string, d fs.DirEntry, err error) error {
			if err != nil {
				return err
			}
			rel, _ := filepath.Rel(root, path)
			rel = filepath.ToSlash(rel)
			if d.IsDir() {
				if rel == "internal/delivery" || rel == "internal/schema/migrations" {
					return filepath.SkipDir
				}
				return nil
			}
			if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
				return nil
			}
			for _, v := range deliveryViolations(t, path) {
				t.Errorf("%s:%d (%s): %s — branch on a property the delivery declares instead (ED-1623)",
					rel, v.line, v.fn, v.what)
			}
			return nil
		})
		if err != nil {
			t.Fatalf("walk %s: %v", dir, err)
		}
	}
}

// TestDeliveryViolations_Catches proves the guard sees each form it claims to.
func TestDeliveryViolations_Catches(t *testing.T) {
	src := `package x
import "github.com/mikeschinkel/endless/internal/delivery"
func a(d delivery.Delivery, s string) bool {
	switch d {
	case delivery.PR:
	}
	_ = "SELECT 1 FROM deliveries d WHERE d.slug = 'upstream'"
	return d == delivery.Land || s != delivery.Outcome.String()
}
`
	path := filepath.Join(t.TempDir(), "x.go")
	if err := os.WriteFile(path, []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	if got := deliveryViolations(t, path); len(got) != 4 {
		t.Errorf("violations found %d, want 4: %+v", len(got), got)
	}
}

type violation struct {
	line int
	fn   string
	what string
}

func deliveryViolations(t *testing.T, path string) []violation {
	t.Helper()
	fset := token.NewFileSet()
	file, err := parser.ParseFile(fset, path, nil, 0)
	if err != nil {
		t.Fatalf("parse %s: %v", path, err)
	}
	constant := func(e ast.Expr) (string, bool) {
		if call, ok := e.(*ast.CallExpr); ok {
			if sel, ok := call.Fun.(*ast.SelectorExpr); ok && sel.Sel.Name == "String" {
				e = sel.X
			}
		}
		if sel, ok := e.(*ast.SelectorExpr); ok {
			if pkg, ok := sel.X.(*ast.Ident); ok && pkg.Name == "delivery" && deliveryConstants[sel.Sel.Name] {
				return "delivery." + sel.Sel.Name, true
			}
		}
		return "", false
	}
	var out []violation
	for _, decl := range file.Decls {
		fn := "<package>"
		if f, ok := decl.(*ast.FuncDecl); ok {
			fn = f.Name.Name
		}
		ast.Inspect(decl, func(n ast.Node) bool {
			switch x := n.(type) {
			case *ast.BinaryExpr:
				if x.Op == token.EQL || x.Op == token.NEQ {
					for _, side := range []ast.Expr{x.X, x.Y} {
						if name, ok := constant(side); ok {
							out = append(out, violation{fset.Position(x.Pos()).Line, fn, "compares against " + name})
						}
					}
				}
			case *ast.CaseClause:
				for _, e := range x.List {
					if name, ok := constant(e); ok {
						out = append(out, violation{fset.Position(e.Pos()).Line, fn, "case on " + name})
					}
				}
			case *ast.BasicLit:
				if x.Kind == token.STRING && sqlDeliverySlug.MatchString(x.Value) {
					out = append(out, violation{fset.Position(x.Pos()).Line, fn, "SQL filters on a delivery slug"})
				}
			}
			return true
		})
	}
	return out
}
