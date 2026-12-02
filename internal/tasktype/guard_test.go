package tasktype_test

import (
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"testing"

	"github.com/mikeschinkel/endless/internal/tasktype"
)

// allowedTypeNameBranches are the sites that may still compare against a type
// by name, keyed "<path from repo root>:<enclosing func>". Each identifies or
// defaults a type rather than standing in for a property it declares.
var allowedTypeNameBranches = map[string]string{
	// Replay compatibility: events recorded before a slug change are decoded
	// by which type they named, which is identity, not behavior.
	"internal/events/projector.go:projectorTypeID": "legacy-slug replay rule",
}

// sqlTypeSlug catches a SQL literal filtering on a type's slug. The legacy
// aliases ('task', 'bug') are left out: "task" is also the entity name every
// ledger row carries, and nothing current writes either alias.
var sqlTypeSlug = regexp.MustCompile(`slug\s*(=|!=|<>|IN\s*\(|NOT IN\s*\()\s*'(` +
	strings.Join(tasktype.Slugs(), "|") + `)'`)

// TestNoTypeNameBranches is ED-1623's guard (E-2323): Go code outside
// internal/tasktype branches on what a type declares, never on which type it
// is. It fails on a comparison or `case` against a tasktype.TaskType constant,
// that constant's String(), or a type slug literal, and on SQL that filters on
// a type's slug. A real need to identify a type goes in
// allowedTypeNameBranches with its reason.
func TestNoTypeNameBranches(t *testing.T) {
	root := filepath.Join("..", "..")
	slugs := map[string]bool{}
	for _, s := range tasktype.Slugs() {
		slugs[s] = true
	}

	used := map[string]bool{}
	for _, dir := range []string{"internal", "cmd"} {
		err := filepath.WalkDir(filepath.Join(root, dir), func(path string, d fs.DirEntry, err error) error {
			if err != nil {
				return err
			}
			rel, _ := filepath.Rel(root, path)
			rel = filepath.ToSlash(rel)
			if d.IsDir() {
				if rel == "internal/tasktype" || rel == "internal/schema/migrations" {
					return filepath.SkipDir
				}
				return nil
			}
			if !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
				return nil
			}
			for _, v := range violations(t, path, slugs) {
				if _, ok := allowedTypeNameBranches[rel+":"+v.fn]; ok {
					used[rel+":"+v.fn] = true
					continue
				}
				t.Errorf("%s:%d (%s): %s — branch on a property tasktype declares instead (ED-1623)",
					rel, v.line, v.fn, v.what)
			}
			return nil
		})
		if err != nil {
			t.Fatalf("walk %s: %v", dir, err)
		}
	}
	for site := range allowedTypeNameBranches {
		if !used[site] {
			t.Errorf("allowedTypeNameBranches lists %s, which no longer branches on a type name: remove it", site)
		}
	}
}

// TestViolations_Catches proves the guard sees each form it claims to.
func TestViolations_Catches(t *testing.T) {
	src := `package x
import "github.com/mikeschinkel/endless/internal/tasktype"
func a(s string, tt tasktype.TaskType) bool {
	switch s {
	case "research":
	}
	_ = "SELECT 1 FROM task_types tt WHERE tt.slug = 'epic'"
	return tt == tasktype.TaskTypeEpic || s != tasktype.TaskTypeBug.String() || s == "todo"
}
`
	path := filepath.Join(t.TempDir(), "x.go")
	if err := os.WriteFile(path, []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	slugs := map[string]bool{}
	for _, s := range tasktype.Slugs() {
		slugs[s] = true
	}
	got := violations(t, path, slugs)
	if len(got) != 5 {
		t.Errorf("violations found %d, want 5: %+v", len(got), got)
	}
}

type violation struct {
	line int
	fn   string
	what string
}

func violations(t *testing.T, path string, slugs map[string]bool) []violation {
	t.Helper()
	fset := token.NewFileSet()
	file, err := parser.ParseFile(fset, path, nil, 0)
	if err != nil {
		t.Fatalf("parse %s: %v", path, err)
	}

	// isTypeName reports whether e names a type: a tasktype.TaskType*
	// constant, its String(), or a slug literal.
	isTypeName := func(e ast.Expr) (string, bool) {
		switch x := e.(type) {
		case *ast.SelectorExpr:
			if pkg, ok := x.X.(*ast.Ident); ok && pkg.Name == "tasktype" &&
				strings.HasPrefix(x.Sel.Name, "TaskType") && x.Sel.Name != "TaskType" {
				return "tasktype." + x.Sel.Name, true
			}
		case *ast.CallExpr:
			if sel, ok := x.Fun.(*ast.SelectorExpr); ok && sel.Sel.Name == "String" {
				return isTypeNameSel(sel.X)
			}
		case *ast.BasicLit:
			if x.Kind == token.STRING {
				if s, err := strconv.Unquote(x.Value); err == nil && slugs[s] {
					return strconv.Quote(s), true
				}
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
				if x.Op != token.EQL && x.Op != token.NEQ {
					return true
				}
				for _, side := range []ast.Expr{x.X, x.Y} {
					if name, ok := isTypeName(side); ok {
						out = append(out, violation{fset.Position(x.Pos()).Line, fn, "compares against " + name})
					}
				}
			case *ast.CaseClause:
				for _, e := range x.List {
					if name, ok := isTypeName(e); ok {
						out = append(out, violation{fset.Position(e.Pos()).Line, fn, "case on " + name})
					}
				}
			case *ast.BasicLit:
				if x.Kind == token.STRING && sqlTypeSlug.MatchString(x.Value) {
					out = append(out, violation{fset.Position(x.Pos()).Line, fn, "SQL filters on a type slug"})
				}
			}
			return true
		})
	}
	return out
}

func isTypeNameSel(e ast.Expr) (string, bool) {
	if sel, ok := e.(*ast.SelectorExpr); ok {
		if pkg, ok := sel.X.(*ast.Ident); ok && pkg.Name == "tasktype" &&
			strings.HasPrefix(sel.Sel.Name, "TaskType") && sel.Sel.Name != "TaskType" {
			return "tasktype." + sel.Sel.Name + ".String()", true
		}
	}
	return "", false
}
