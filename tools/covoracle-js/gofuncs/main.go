// List Go functions and Test functions.  Usage: gofuncs REPO  (prints JSON)
package main

import (
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

type F struct {
	Path, Name, Recv          string
	Pos                       int // byte offset of first body statement
	Line, Col, End, EndCol    int
	BeginLine, BeginCol       int
}
type T struct{ Path, Name string }

func main() {
	root := os.Args[1]
	var funcs []F
	var tests []T
	filepath.WalkDir(root, func(p string, d fs.DirEntry, err error) error {
		if d.IsDir() && p != root && (strings.HasPrefix(d.Name(), ".") || d.Name() == "testdata" || d.Name() == "vendor") {
			return fs.SkipDir
		}
		if d.IsDir() || !strings.HasSuffix(p, ".go") {
			return nil
		}
		fset := token.NewFileSet()
		f, err := parser.ParseFile(fset, p, nil, 0)
		if err != nil {
			return nil
		}
		rel, _ := filepath.Rel(root, p)
		for _, dc := range f.Decls {
			fn, ok := dc.(*ast.FuncDecl)
			if !ok || fn.Body == nil {
				continue
			}
			n := fn.Name.Name
			if strings.HasSuffix(rel, "_test.go") {
				if fn.Recv == nil && n != "TestMain" && (strings.HasPrefix(n, "Test") || strings.HasPrefix(n, "Fuzz") || strings.HasPrefix(n, "Example")) {
					tests = append(tests, T{rel, n})
				}
				continue
			}
			if len(fn.Body.List) == 0 {
				continue
			}
			recv := ""
			if fn.Recv != nil {
				t := fn.Recv.List[0].Type
				if s, ok := t.(*ast.StarExpr); ok {
					t = s.X
				}
				if ix, ok := t.(*ast.IndexExpr); ok {
					t = ix.X
				}
				if id, ok := t.(*ast.Ident); ok {
					recv = id.Name
				}
			}
			a := fset.Position(fn.Body.List[0].Pos())
			b, e := fset.Position(fn.Body.Lbrace), fset.Position(fn.Body.Rbrace)
			funcs = append(funcs, F{rel, n, recv, a.Offset, a.Line, a.Column, e.Line, e.Column, b.Line, b.Column})
		}
		return nil
	})
	json.NewEncoder(os.Stdout).Encode(map[string]any{"funcs": funcs, "tests": tests})
}
