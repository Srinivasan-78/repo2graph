"""What each call's receiver is bound to, read off one file's parse tree.

The capture half of receiver typing (`imports.py` resolves it). Per file it
records which names a scope binds and what a binding says about the value, then
annotates every call on something other than `self`:

* `receiver_type`: a hint for the receiver's *root* name, one of
  `new:Foo` (the result of calling `Foo`), `ann:Foo` (annotated `Foo`) or
  `val:Foo` (the value of `Foo`); resolving `Foo` is the graph's job.
* `local`: True when the name is bound to something this module cannot type, so
  it must not be looked up in the file's own namespace.

Neither key means the name is free: the file's imports and definitions decide.
Flow-insensitive on purpose: two bindings that disagree cancel out to `local`.
Languages: Python and JavaScript/TypeScript.

`LocalNames` answers only `local`, for the compiled languages that call a variable the way
they call a function.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterator
from functools import cache, cached_property
from itertools import accumulate
from typing import TYPE_CHECKING, Any

from tree_sitter import Node, Parser, Tree

if TYPE_CHECKING:
    from .parse import Symbol


# --- Reference capture for `--reference-edges` (#397): reads, writes and type references per symbol (#315).


def _text(src: bytes, node: Node) -> str:
    return src[node.start_byte : node.end_byte].decode("utf8", "replace")


# The languages with receiver typing, `--reference-edges` and `--framework-edges`.
BINDING_LANGS = REF_LANGS = FRAMEWORK_LANGS = frozenset(
    {"python", "javascript", "typescript", "tsx"}
)

# Loading a parser lives here, below `parse`, so this module imports nothing from it.
# `Callable[..., Parser]`: language-pack 0.x types the argument as a Literal,
# 1.x as `str`, and no narrower signature type-checks against both.
_get_parser: Callable[..., Parser] | None
try:
    from tree_sitter_language_pack import get_parser as _get_parser
except ImportError:  # pragma: no cover
    _get_parser = None


@cache
def parser_for(lang: str) -> Parser | None:
    """The parser for `lang`, or None if one cannot be obtained for any reason.

    The except is deliberately broad: language-pack 1.x raises its own
    download/load errors from a private base class, and every failure means
    the same thing here. `parse_source` reports it as `grammar_unavailable`.
    """
    if _get_parser is None:
        return None
    try:
        return _get_parser(lang)
    except Exception:  # noqa: BLE001 - any failure means "no parser"; see docstring
        return None


_FUNCTION_VALUES = ("arrow_function", "function", "function_expression")
_VALUE_WRAPPERS = (
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
)


def _unwrap_function(node: Node | None, allow_call: bool = False, depth: int = 3) -> Node | None:
    """The function value under `(f) as T`, `f!`, and (if `allow_call`) `memo(f)`; else None."""
    while node is not None and depth > 0:
        if node.type in _FUNCTION_VALUES:
            return node
        depth -= 1
        if node.type in _VALUE_WRAPPERS:
            node = node.named_children[0] if node.named_children else None
        elif allow_call and node.type == "call_expression":
            fn, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
            if fn is None or args is None or not args.named_children:
                return None
            if fn.type != "identifier" and not (
                fn.type == "member_expression"
                and all(
                    c.type in ("identifier", "property_identifier", "member_expression")
                    for c in fn.named_children
                )
            ):
                return None
            node = args.named_children[0]
        else:
            return None
    return None


# Symbol kinds a READS / WRITES edge can point at.
VALUE_KINDS = ("variable", "constant", "field")
_PY_SELF = frozenset({"self", "cls"})
# Parents under which an identifier is a binding being introduced (a
# parameter, a definition's own name, an import), never a read of a name.
_PY_BINDING_PARENTS = frozenset(
    {
        "function_definition",
        "class_definition",
        "parameters",
        "lambda_parameters",
        "typed_parameter",
        "list_splat_pattern",
        "dictionary_splat_pattern",
        "aliased_import",
        "dotted_name",
        "import_statement",
        "import_from_statement",
        "global_statement",
        "nonlocal_statement",
    }
)
_JS_PARAM_PARENTS = frozenset(
    {"formal_parameters", "required_parameter", "optional_parameter", "rest_pattern"}
)
_JS_SKIP_PARENTS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "class_declaration",
        "method_definition",
        "import_specifier",
        "import_clause",
        "namespace_import",
        "export_specifier",
        "labeled_statement",
        "break_statement",
        "continue_statement",
    }
)


def _same(a: Node, b: Node | None) -> bool:
    return b is not None and a.start_byte == b.start_byte and a.end_byte == b.end_byte


def _value_kind(name: str, in_class: bool) -> str:
    if in_class:
        return "field"
    return "constant" if name.isupper() else "variable"


def _py_value_symbol(src: bytes, node: Node, owner: Symbol | None) -> tuple[str | None, str | None]:
    """(kind, name) when an `assignment` binds one module- or class-level name."""
    # Some grammar versions wrap the assignment in an expression_statement.
    stmt = (
        node.parent
        if node.parent is not None and node.parent.type == "expression_statement"
        else node
    )
    left = node.child_by_field_name("left")
    if left is None or left.type != "identifier":
        return None, None
    name = _text(src, left)
    home = stmt.parent
    if owner is None and home is not None and home.type == "module":
        return _value_kind(name, False), name
    if (
        owner is not None
        and owner.kind == "class"
        and home is not None
        and home.type == "block"
        and home.parent is not None
        and home.parent.type == "class_definition"
    ):
        return "field", name
    return None, None


def _js_value_kind(node: Node, owner: Symbol | None, name: str) -> str | None:
    """The value kind of a non-function JS/TS binding, if it is module- or class-level."""
    if node.type in ("field_definition", "public_field_definition"):
        return "field" if owner is not None and owner.kind == "class" else None
    name_node = node.child_by_field_name("name")
    decl = node.parent
    if (
        owner is None
        and name_node is not None
        and name_node.type == "identifier"
        and decl is not None
        and decl.parent is not None
        and decl.parent.type in ("program", "export_statement")
    ):
        return _value_kind(name, False)
    return None


class _RefState:
    """Per-file bookkeeping for reference capture: locals, globals, type ids."""

    def __init__(self) -> None:
        self.locals: dict[int, set[str]] = {}
        self.globals: dict[int, set[str]] = {}
        self.typed: set[int] = set()  # start bytes of identifiers inside a type

    def add(self, owner: Symbol, name: str, kind: str, line: int, field_ref: bool = False) -> None:
        ref = {"name": name, "kind": kind, "line": line}
        if field_ref:
            ref["field"] = True
        owner.refs.append(ref)


def _py_type_refs(src: bytes, node: Node, owner: Symbol, st: _RefState, line: int) -> None:
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "identifier":
            st.typed.add(n.start_byte)
            st.add(owner, _text(src, n), "type", line)
        stack.extend(n.named_children)


def _py_field_ref(src: bytes, node: Node, owner: Symbol, st: _RefState, line: int) -> None:
    """`self.x`: a write when it is an assignment's target, else a read."""
    obj = node.child_by_field_name("object")
    attr = node.child_by_field_name("attribute")
    if obj is None or attr is None or obj.type != "identifier" or _text(src, obj) not in _PY_SELF:
        return
    p = node.parent
    write = (
        p is not None
        and p.type in ("assignment", "augmented_assignment")
        and _same(node, p.child_by_field_name("left"))
    )
    st.add(owner, _text(src, attr), "write" if write else "read", line, field_ref=True)


def _py_name_role(node: Node, parent: Node, name: str) -> str:
    """What an identifier does where it stands: "bind", "assign", "read" or "" (neither)."""
    pt = parent.type
    if pt in _PY_BINDING_PARENTS:
        return "bind" if pt in ("parameters", "lambda_parameters", "typed_parameter") else ""
    if pt in ("default_parameter", "typed_default_parameter", "keyword_argument"):
        if _same(node, parent.child_by_field_name("name")):
            return "" if pt == "keyword_argument" else "bind"
    elif pt == "attribute":
        if not _same(node, parent.child_by_field_name("object")) or name in _PY_SELF:
            return ""
    elif pt == "call" and _same(node, parent.child_by_field_name("function")):
        return ""  # a call is a CALLS edge's business
    target = parent
    while target.type in ("pattern_list", "tuple_pattern", "list_pattern"):
        if target.parent is None:
            break
        target = target.parent
    if target.type in ("assignment", "augmented_assignment", "for_statement", "for_in_clause"):
        if target is not parent or _same(node, parent.child_by_field_name("left")):
            return "assign"
    return "bind" if pt in ("as_pattern_target", "with_item") else "read"


def _py_ref(src: bytes, node: Node, owner: Symbol, st: _RefState) -> None:
    ntype = node.type
    oid = id(owner)
    line = node.start_point[0] + 1
    if ntype in ("global_statement", "nonlocal_statement"):
        names = st.globals.setdefault(oid, set())
        names.update(_text(src, c) for c in node.named_children if c.type == "identifier")
    elif ntype == "type":
        _py_type_refs(src, node, owner, st, line)
    elif owner.kind not in ("function", "method"):
        return
    elif ntype == "attribute":
        _py_field_ref(src, node, owner, st, line)
    elif ntype == "identifier" and node.start_byte not in st.typed and node.parent is not None:
        name = _text(src, node)
        role = _py_name_role(node, node.parent, name)
        if role == "assign" and name in st.globals.get(oid, ()):
            st.add(owner, name, "write", line)
        elif role in ("assign", "bind"):
            st.locals.setdefault(oid, set()).add(name)
        elif role == "read":
            st.add(owner, name, "read", line)


def _js_ref(src: bytes, node: Node, owner: Symbol, st: _RefState) -> None:
    ntype = node.type
    oid = id(owner)
    line = node.start_point[0] + 1
    if ntype == "type_identifier":
        p = node.parent
        if p is None or not _same(node, p.child_by_field_name("name")):  # not `class Box`
            st.add(owner, _text(src, node), "type", line)
        return
    if owner.kind not in ("function", "method"):
        return
    if ntype == "member_expression":
        obj = node.child_by_field_name("object")
        prop = node.child_by_field_name("property")
        if obj is None or prop is None or obj.type != "this":
            return
        p = node.parent
        write = p is not None and (
            p.type == "update_expression"
            or (
                p.type in ("assignment_expression", "augmented_assignment_expression")
                and _same(node, p.child_by_field_name("left"))
            )
        )
        st.add(owner, _text(src, prop), "write" if write else "read", line, field_ref=True)
        return
    if ntype not in ("identifier", "shorthand_property_identifier"):
        return
    p = node.parent
    if p is None:
        return
    pt = p.type
    name = _text(src, node)
    if pt in _JS_SKIP_PARENTS:
        return
    if pt in _JS_PARAM_PARENTS or pt == "catch_clause":
        # `max = LIMIT` in a TS parameter: the pattern binds, the value is read.
        if not _same(node, p.child_by_field_name("value")):
            st.locals.setdefault(oid, set()).add(name)
            return
    if pt == "arrow_function" and _same(node, p.child_by_field_name("parameter")):
        st.locals.setdefault(oid, set()).add(name)
        return
    if pt == "variable_declarator" and _same(node, p.child_by_field_name("name")):
        st.locals.setdefault(oid, set()).add(name)
        return
    if pt == "assignment_pattern" and _same(node, p.child_by_field_name("left")):
        st.locals.setdefault(oid, set()).add(name)
        return
    if pt in ("call_expression", "new_expression") and _same(
        node, p.child_by_field_name("function") or p.child_by_field_name("constructor")
    ):
        return
    if (
        pt in ("assignment_expression", "augmented_assignment_expression")
        and _same(node, p.child_by_field_name("left"))
    ) or pt == "update_expression":
        st.add(owner, name, "write", line)
        return
    st.add(owner, name, "read", line)


def _finish_refs(symbols: list[Symbol], st: _RefState) -> None:
    """Drop references to a symbol's own locals; merge repeats, keeping the first line."""
    for sym in symbols:
        if not sym.refs:
            continue
        own = st.locals.get(id(sym), set()) - st.globals.get(id(sym), set())
        merged: dict[tuple[Any, ...], dict[str, Any]] = {}
        for r in sym.refs:
            if r["kind"] != "type" and not r.get("field") and r["name"] in own:
                continue
            key = (r["kind"], r["name"], bool(r.get("field")))
            if key in merged:
                merged[key]["count"] += 1
            else:
                merged[key] = {**r, "count": 1}
        sym.refs = list(merged.values())


# What a binding says besides a hint string.
UNKNOWN = ""  # bound, type not known
FREE = "-"  # an import or a file-level definition: look the name up
NOTHING = "0"  # None/null: says nothing about the type

SELF_NAMES = frozenset({"self", "cls", "this"})
_FUNC_KINDS = frozenset({"function", "method"})
_DOTTED = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*\Z")
_SUBSCRIPTED = re.compile(r"([\w.]+)\s*\[(.*)\]\Z", re.S)
_TS_GENERIC = re.compile(r"([\w.$]+)\s*<(.*)>\Z", re.S)
# Wrappers whose first argument is the value's own type.
_TRANSPARENT = frozenset(
    {"Optional", "Annotated", "ClassVar", "Final", "Required", "NotRequired", "ReadOnly"}
)
# Annotations that name no class whose methods could be looked up.
_OPAQUE = frozenset(
    {
        "Any", "object", "None", "Type", "type", "Callable", "Literal", "Union", "TypeVar",
        "any", "unknown", "void", "never", "null", "undefined", "string", "number", "boolean",
        "bigint", "symbol", "Final",
    }
)  # fmt: skip
_NULLS = frozenset({"None", "null", "undefined"})
MAX_HINT = 120
# A name given more kinds of value than this is not looked into further.
MAX_HINTS = 8


def _split_top(text: str, sep: str) -> list[str]:
    """`text` split on `sep` wherever no bracket is open."""
    parts, depth, start = [], 0, 0
    for i, ch in enumerate(text):
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]


def annotation_type(text: str, ts: bool = False) -> str:
    """The one class an annotation names, as dotted text, or "" when there is not one.

    `Foo | None`, `Optional[Foo]`, `"Foo"`, `Foo[int]` and `Annotated[Foo, x]`
    all name `Foo`; a union of two classes, a callable or `Any` names nothing.
    """
    t = text.strip().lstrip(":").strip()
    for _ in range(6):
        t = t.strip().strip("'\"").strip()
        parts = [p for p in _split_top(t, "|") if p not in _NULLS]
        if len(parts) != 1:
            return ""
        t = parts[0]
        m = (_TS_GENERIC if ts else _SUBSCRIPTED).match(t)
        if m is None:
            break
        head = m.group(1).rsplit(".", 1)[-1]
        args = _split_top(m.group(2), ",")
        if head == "Union":
            args = [a for a in args if a not in _NULLS]
            if len(args) != 1:
                return ""
            t = args[0]
        elif head in _TRANSPARENT and args and not ts:
            t = args[0]
        else:
            t = m.group(1)
            break
    if len(t) > MAX_HINT or not _DOTTED.match(t) or t.rsplit(".", 1)[-1] in _OPAQUE:
        return ""
    return t


_JS_MODULE_NAME_RE = re.compile(
    rb"\b(?:const|let|var|import)\s+([^\s=]+)\s*=\s*require\s*\("
    rb"|\bimport\s*\*\s*as\s+([\w$\x80-\xff]+)"
)
_JS_REQUIRED_LATER_RE = re.compile(rb"(?m)^[ \t]*([^\s=]+)[ \t]*=[ \t]*require\(")


class _Scope:
    __slots__ = ("globals", "names", "nonlocals")

    def __init__(self) -> None:
        self.names: dict[str, list[str]] = {}
        self.globals: set[str] = set()
        self.nonlocals: set[str] = set()


class Bindings:
    """One file's name bindings, filled in during the parse walk.

    Inert outside BINDING_LANGS: nothing is bound and no call is annotated.
    """

    def __init__(self, src: bytes, lang: str) -> None:
        self.src = src
        self.active = lang in BINDING_LANGS
        self.python = lang == "python"
        self.handlers = _PY_HANDLERS if self.python else _JS_HANDLERS if self.active else {}
        self.scopes: dict[int, _Scope] = {0: _Scope()}
        self.parents: dict[int, Symbol | None] = {}
        self.calls: list[tuple[Symbol, dict[str, Any], Node]] = []
        # (function id, name) -> the module a function-local Python import takes it from
        self.local_imports: dict[tuple[int, str], str] = {}
        # class symbol id -> attribute -> [(hint, scope it was written in)]
        self.attrs: dict[int, dict[str, list[tuple[str, Symbol | None]]]] = {}
        self._asking: set[tuple[int, str]] = set()

    # One scan per file, not one per declaration: a generated file declares thousands.
    @cached_property
    def modules(self) -> set[bytes]:
        """Names a `const u = require(..)` or `import * as u` binds anywhere in a JS file."""
        return {a or b for a, b in _JS_MODULE_NAME_RE.findall(self.src)}

    @cached_property
    def required_later(self) -> set[bytes]:
        """Names a line of a JS file assigns a `require(..)` to, without declaring them."""
        return set(_JS_REQUIRED_LATER_RE.findall(self.src))

    # ---- capture ----
    def visit(self, ntype: str, node: Node, owner: Symbol | None) -> None:
        handler = self.handlers.get(ntype)
        if handler is not None:
            handler(self, node, owner)

    def enter(self, sym: Symbol, owner: Symbol | None) -> None:
        self.parents[id(sym)] = owner
        self.scopes[id(sym)] = _Scope()

    def call(self, owner: Symbol, detail: dict[str, Any], node: Node) -> None:
        if self.active and detail["receiver"] != "self":
            self.calls.append((owner, detail, node))

    def bind(self, owner: Symbol | None, name: str, hint: str) -> None:
        scope = self.scopes[id(owner) if owner is not None else 0]
        if name in scope.globals:
            scope = self.scopes[0]
        elif name in scope.nonlocals and owner is not None:
            self.bind(self.parents.get(id(owner)), name, UNKNOWN)
            return
        seen = scope.names.setdefault(name, [])
        # Past MAX_HINTS kinds (None aside) the answer is UNKNOWN whatever else it is given.
        if len(seen) <= MAX_HINTS + 1 and hint not in seen:
            seen.append(hint)

    def bind_all(self, owner: Symbol | None, node: Node | None, hint: str = UNKNOWN) -> None:
        """Bind every name a pattern introduces."""
        stack = [node] if node is not None else []
        while stack:
            n = stack.pop()
            if n.type in ("identifier", "shorthand_property_identifier_pattern"):
                self.bind(owner, _text(self.src, n), hint)
            elif n.type in ("attribute", "member_expression"):
                self.bind_attr(owner, n, hint)
            elif n.type not in ("subscript", "subscript_expression", "type", "type_annotation"):
                stack.extend(n.named_children)

    def bind_attr(self, owner: Symbol | None, node: Node, hint: str) -> None:
        """Bind `self.x` / `this.x`, the target of an assignment."""
        obj = node.child_by_field_name("object")
        attr = node.child_by_field_name("attribute") or node.child_by_field_name("property")
        if obj is None or attr is None or _text(self.src, obj) not in SELF_NAMES:
            return
        cls = self.class_of(owner)
        if cls is not None:
            self.add_attr(cls, _text(self.src, attr), hint, owner)

    def add_attr(self, cls: Symbol, name: str, hint: str, owner: Symbol | None) -> None:
        self.attrs.setdefault(id(cls), {}).setdefault(name, []).append((hint, owner))

    def class_of(self, owner: Symbol | None) -> Symbol | None:
        """The class whose method (or a function nested in one) `owner` is."""
        if owner is None or owner.kind not in _FUNC_KINDS:
            return None
        while owner is not None and owner.kind in _FUNC_KINDS:
            owner = self.parents.get(id(owner))
        return owner

    def dotted(self, node: Node | None) -> str:
        """`a.b.c` for a chain of plain names, else ""."""
        if node is None or node.type not in (
            "identifier",
            "attribute",
            "member_expression",
            "this",
        ):
            return ""
        text = _text(self.src, node)
        return text if len(text) <= MAX_HINT and _DOTTED.match(text) else ""

    def value(self, node: Node | None, depth: int = 0) -> str:
        """What an assigned expression says about the value."""
        while node is not None and node.type in (
            "parenthesized_expression",
            "await_expression",
            "await",
        ):
            node = node.named_children[0] if node.named_children else None
        if node is None or depth > 20:
            return UNKNOWN
        ntype = node.type
        if ntype in ("none", "null", "undefined"):
            return NOTHING
        if ntype in ("call", "call_expression", "new_expression"):
            fn = self.dotted(
                node.child_by_field_name("function") or node.child_by_field_name("constructor")
            )
            return f"new:{fn}" if fn else UNKNOWN
        if ntype == "identifier":
            return f"var:{_text(self.src, node)}"
        if ntype in ("attribute", "member_expression"):
            path = self.dotted(node)
            return f"val:{path}" if path else UNKNOWN
        if ntype in ("boolean_operator", "conditional_expression"):
            kids = node.named_children
            if ntype == "conditional_expression":  # `a if test else b`
                kids = kids[::2]
            sides = {self.value(k, depth + 1) for k in kids} - {NOTHING}
            return sides.pop() if len(sides) == 1 else UNKNOWN
        return _PY_LITERALS.get(ntype, UNKNOWN) if self.python else UNKNOWN

    # ---- resolution ----
    def _combine(self, hints: list[str], owner: Symbol | None, depth: int) -> str:
        distinct = dict.fromkeys(h for h in hints if h != NOTHING)
        if len(distinct) > MAX_HINTS:
            return UNKNOWN
        found = {self._settle(h, owner, depth) for h in distinct}
        return found.pop() if len(found) == 1 else UNKNOWN

    def _settle(self, hint: str, owner: Symbol | None, depth: int) -> str:
        """A hint whose root name is safe to look up from anywhere in the file."""
        kind, _, path = hint.partition(":")
        if kind in ("ann", "pann"):
            root = path.split(".", 1)[0]
            scope_owner = (
                self.parents.get(id(owner)) if kind == "pann" and owner is not None else owner
            )
            return f"ann:{path}" if self.lookup(scope_owner, root, depth + 1) == FREE else UNKNOWN
        if kind == "var":
            got = self.lookup(owner, path, depth + 1) if depth < 4 else UNKNOWN
            return f"val:{path}" if got == FREE else got
        if kind in ("new", "val"):
            root = path.split(".", 1)[0]
            if root not in SELF_NAMES and self.lookup(owner, root, depth + 1) != FREE:
                return UNKNOWN
        return hint

    def lookup(self, owner: Symbol | None, name: str, depth: int = 0) -> str:
        """What `name` means inside `owner`: a hint, UNKNOWN, or FREE."""
        key = (id(owner), name)
        if depth > 4 or key in self._asking:  # `x = x.step()` asks about x again
            return UNKNOWN
        self._asking.add(key)
        try:
            return self._find(owner, name, depth)
        finally:
            self._asking.discard(key)

    def _find(self, owner: Symbol | None, name: str, depth: int) -> str:
        start = owner
        while owner is not None:
            # A class body's names are invisible to the functions inside it.
            if owner is start or owner.kind in _FUNC_KINDS:
                scope = self.scopes[id(owner)]
                if name in scope.globals:
                    break
                hints = scope.names.get(name)
                if hints is not None:
                    return self._combine(hints, owner, depth)
            owner = self.parents.get(id(owner))
        hints = self.scopes[0].names.get(name)
        return FREE if hints is None else self._combine(hints, None, depth)

    def _shadows(self, owner: Symbol | None, name: str) -> bool:
        """Whether a function around the call binds `name` itself, by no import: the name is
        that value there, not the module or class of the same name."""
        start = owner
        while owner is not None:
            if owner is start or owner.kind in _FUNC_KINDS:
                scope = self.scopes[id(owner)]
                if name in scope.globals:
                    break
                if (hints := scope.names.get(name)) is not None:
                    return owner.kind in _FUNC_KINDS and any(h != FREE for h in hints)
            owner = self.parents.get(id(owner))
        return False

    def _annotate(self, owner: Symbol, detail: dict[str, Any], node: Node) -> None:
        if detail["receiver"] == "none":
            scope: Symbol | None = owner
            while scope is not None:
                if module := self.local_imports.get((id(scope), detail["name"])):
                    detail["local_import"] = module
                    break
                scope = self.parents.get(id(scope))
            if self.lookup(owner, detail["name"]) != FREE:
                detail["local"] = True
            return
        # A decorator without arguments is an attribute, not a call.
        fn = node.child_by_field_name("function") or (node if node.type == "attribute" else None)
        recv = fn.child_by_field_name("object") if fn is not None else None
        while recv is not None and recv.type in ("parenthesized_expression", "non_null_expression"):
            recv = recv.named_children[0] if recv.named_children else None
        if recv is None:
            hint = UNKNOWN
        elif path := self.dotted(recv):
            root = path.split(".", 1)[0]
            hint = FREE if root in SELF_NAMES else self.lookup(owner, root)
            if root not in SELF_NAMES and self._shadows(owner, root):
                detail["shadowed"] = True
        else:
            hint = self._settle(self.value(recv), owner, 0)
        if hint in (UNKNOWN, NOTHING):
            detail["local"] = True
        elif hint != FREE:
            detail["receiver_type"] = hint

    def finish(self, symbols: list[Symbol]) -> None:
        """Annotate every captured call, and each class with its attributes' types."""
        for owner, detail, node in self.calls:
            self._annotate(owner, detail, node)
        for sym in symbols:
            for name, seen in self.attrs.get(id(sym), {}).items():
                hints = {self._settle(h, o, 0) for h, o in seen if h != NOTHING}
                declared = {h for h in hints if h.startswith(("ann:", "pann:"))}
                # An annotation outranks an assignment nothing is known about.
                best = declared if declared and hints <= declared | {UNKNOWN} else hints
                hint = next(iter(best)) if len(best) == 1 else UNKNOWN
                # Kept when untyped: it hides a base's, and it may hold a callable.
                sym.attr_types[name] = hint


# ---------- Python ----------
_PY_LITERALS = {
    "string": "new:str",
    "concatenated_string": "new:str",
    "list": "new:list",
    "list_comprehension": "new:list",
    "dictionary": "new:dict",
    "dictionary_comprehension": "new:dict",
    "set": "new:set",
    "set_comprehension": "new:set",
    "tuple": "new:tuple",
}


def _definition(b: Bindings, node: Node, owner: Symbol | None) -> None:
    name = node.child_by_field_name("name")
    if name is not None:
        # A nested definition is not in the file's namespace.
        b.bind(owner, _text(b.src, name), FREE if owner is None else UNKNOWN)


def _bind_left(b: Bindings, node: Node, owner: Symbol | None) -> None:
    b.bind_all(owner, node.child_by_field_name("left"))


def _bind_node(b: Bindings, node: Node, owner: Symbol | None) -> None:
    b.bind_all(owner, node)


def _py_parameters(b: Bindings, node: Node, owner: Symbol | None) -> None:
    for p in node.named_children:
        typ = p.child_by_field_name("type")
        target = p.child_by_field_name("name") or p
        if p.type == "typed_parameter":
            target = p.named_children[0]
        hint = UNKNOWN
        if typ is not None and target.type == "identifier":
            ann = annotation_type(_text(b.src, typ))
            hint = f"pann:{ann}" if ann else UNKNOWN
        b.bind_all(owner, target, hint)


def _py_assignment(b: Bindings, node: Node, owner: Symbol | None) -> None:
    if (
        node.parent is not None
        and node.parent.type == "assignment"
        and node.parent.child_by_field_name("right") == node
    ):
        # Handled in one pass from the outermost assignment in the chain.
        return
    targets: list[tuple[Node, Node | None]] = []
    cur: Node | None = node
    while cur is not None and cur.type == "assignment":
        left = cur.child_by_field_name("left")
        typ = cur.child_by_field_name("type")
        if left is not None:
            targets.append((left, typ))
        cur = cur.child_by_field_name("right")
    if not targets:
        return
    literal = _PY_LITERALS.get(cur.type) if cur is not None else None
    val_hint = literal or b.value(cur)
    for left, typ in targets:
        if typ is not None and not literal:  # `x: dict[str, int] = {}` is exactly a dict
            ann = annotation_type(_text(b.src, typ))
            hint = f"ann:{ann}" if ann else UNKNOWN
        else:
            hint = val_hint
        if left.type == "identifier":
            name = _text(b.src, left)
            b.bind(owner, name, hint)
            if owner is not None and owner.kind == "class":
                b.add_attr(owner, name, hint, owner)
        elif left.type == "attribute":
            b.bind_attr(owner, left, hint)
        else:
            b.bind_all(owner, left)


def _py_walrus(b: Bindings, node: Node, owner: Symbol | None) -> None:
    b.bind_all(owner, node.child_by_field_name("name"), b.value(node.child_by_field_name("value")))


def _py_alias(b: Bindings, node: Node, owner: Symbol | None) -> None:
    b.bind_all(owner, node.child_by_field_name("alias"))


def _py_pattern(b: Bindings, node: Node, owner: Symbol | None) -> None:
    for c in node.named_children:
        if c.type == "dotted_name" and c.named_child_count == 1:
            b.bind_all(owner, c)


def _py_scope_statement(b: Bindings, node: Node, owner: Symbol | None) -> None:
    if owner is None:
        return
    names = {_text(b.src, c) for c in node.named_children if c.type == "identifier"}
    scope = b.scopes[id(owner)]
    (scope.globals if node.type == "global_statement" else scope.nonlocals).update(names)


def _py_import(b: Bindings, node: Node, owner: Symbol | None) -> None:
    for c in node.children_by_field_name("name"):
        alias = c.child_by_field_name("alias")
        first = alias or (c.named_children[0] if c.named_children else None)
        if first is not None:
            b.bind(owner, _text(b.src, first), FREE)
            if owner is not None and owner.kind in _FUNC_KINDS:
                module = node.child_by_field_name("module_name")
                if module is None:  # `import a.b as c`
                    module = c.child_by_field_name("name") or c
                b.local_imports[id(owner), _text(b.src, first)] = _text(b.src, module)


Handler = Callable[[Bindings, "Node", "Symbol | None"], None]

_PY_HANDLERS: dict[str, Handler] = {
    "function_definition": _definition,
    "class_definition": _definition,
    "parameters": _py_parameters,
    "lambda_parameters": _py_parameters,
    "assignment": _py_assignment,
    "augmented_assignment": _bind_left,
    "for_statement": _bind_left,
    "for_in_clause": _bind_left,
    "named_expression": _py_walrus,
    "as_pattern": _py_alias,
    "case_pattern": _py_pattern,
    "keyword_pattern": _py_pattern,
    "splat_pattern": _bind_node,
    "global_statement": _py_scope_statement,
    "nonlocal_statement": _py_scope_statement,
    "import_statement": _py_import,
    "import_from_statement": _py_import,
}


# ---------- JavaScript / TypeScript ----------
def _ts_hint(b: Bindings, node: Node) -> str:
    typ = node.child_by_field_name("type")
    ann = annotation_type(_text(b.src, typ), ts=True) if typ is not None else ""
    return f"ann:{ann}" if ann else UNKNOWN


def _js_parameters(b: Bindings, node: Node, owner: Symbol | None) -> None:
    for p in node.named_children:
        if p.type not in ("required_parameter", "optional_parameter"):
            # A plain-JS parameter; only its pattern binds, not its default.
            b.bind_all(owner, p.child_by_field_name("left") or p)
            continue
        pattern = p.child_by_field_name("pattern")
        if pattern is None or pattern.type != "identifier":
            b.bind_all(owner, pattern)
            continue
        hint = _ts_hint(b, p)
        b.bind_all(owner, pattern, hint)
        # `constructor(private svc: Foo)` declares and assigns `this.svc`.
        cls = b.class_of(owner)
        if cls is not None and any(
            c.type in ("accessibility_modifier", "readonly") for c in p.children
        ):
            b.add_attr(cls, _text(b.src, pattern), hint, owner)


def _js_bare_parameter(b: Bindings, node: Node, owner: Symbol | None) -> None:
    b.bind_all(owner, node.child_by_field_name("parameter"))


def _js_declarator(b: Bindings, node: Node, owner: Symbol | None) -> None:
    name = node.child_by_field_name("name")
    if name is None or name.type != "identifier":
        # `const { add } = require('./math')` binds imports, as `import { add }` does.
        b.bind_all(
            owner, name, FREE if _is_import_value(b, node.child_by_field_name("value")) else UNKNOWN
        )
        return
    value = node.child_by_field_name("value")
    if value is None and name is not None and name.type == "identifier":
        # `let x; x = require('./m')` declares what the next line imports.
        if b.src[name.start_byte : name.end_byte] in b.required_later:
            return
    is_fn = value is not None and value.type in (*_FUNCTION_VALUES, "class")
    # A module-level function value is the definition a call resolves to, typed
    # (`const render: Render = () => 1`) or not.
    if owner is None and not is_fn:
        # `const a = debounce(..)`, `forwardRef(..)`: a definition too, as parse.py has it.
        is_fn = _unwrap_function(value, True) is not None
    # `const m = require('./m')` is an import: `m` is looked up, not a local value.
    imported = _is_import_value(b, value)
    hint = FREE if imported or (is_fn and owner is None) else _ts_hint(b, node)
    if not hint and value is not None:
        hint = UNKNOWN if is_fn else b.value(value)
    b.bind_all(owner, name, hint)


def _is_require(b: Bindings, value: Node | None) -> bool:
    """`require('./m')` or `await import('./m')`."""
    if value is not None and value.type == "await_expression" and value.named_children:
        value = value.named_children[0]
    if value is not None and value.type == "member_expression":  # `require('./m').f`
        value = value.child_by_field_name("object")
    if value is None or value.type != "call_expression":
        return False
    fn = value.child_by_field_name("function")
    return fn is not None and (fn.type == "import" or _text(b.src, fn) == "require")


def _is_module_member(b: Bindings, value: Node | None) -> bool:
    """`u.up` or (destructured) `u`, where `u` is a required or namespace-imported module."""
    if value is not None and value.type == "member_expression":
        value = value.child_by_field_name("object")
    if value is None or value.type != "identifier":
        return False
    return b.src[value.start_byte : value.end_byte] in b.modules


def _is_import_value(b: Bindings, value: Node | None) -> bool:
    return _is_require(b, value) or _is_module_member(b, value)


def _js_assignment(b: Bindings, node: Node, owner: Symbol | None) -> None:
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    hint = FREE if _is_require(b, right) else b.value(right)  # `x = require('./m')`
    simple = left is not None and left.type in ("identifier", "member_expression")
    b.bind_all(owner, left, hint if simple else UNKNOWN)


def _js_field(b: Bindings, node: Node, owner: Symbol | None) -> None:
    name = node.child_by_field_name("name") or node.child_by_field_name("property")
    if name is not None and owner is not None and owner.kind == "class":
        hint = _ts_hint(b, node) or b.value(node.child_by_field_name("value"))
        b.add_attr(owner, _text(b.src, name), hint, owner)


def _js_import(b: Bindings, node: Node, owner: Symbol | None) -> None:
    for clause in node.named_children:
        if clause.type != "import_clause":
            continue
        for part in clause.named_children:
            if part.type != "named_imports":
                b.bind_all(owner, part, FREE)
                continue
            for spec in part.named_children:
                bound = spec.child_by_field_name("alias") or spec.child_by_field_name("name")
                b.bind_all(owner, bound, FREE)


_JS_HANDLERS: dict[str, Handler] = {
    "function_declaration": _definition,
    "generator_function_declaration": _definition,
    "class_declaration": _definition,
    "abstract_class_declaration": _definition,
    "enum_declaration": _definition,
    "interface_declaration": _definition,
    "type_alias_declaration": _definition,
    "formal_parameters": _js_parameters,
    "arrow_function": _js_bare_parameter,
    "variable_declarator": _js_declarator,
    "assignment_expression": _js_assignment,
    "augmented_assignment_expression": _bind_left,
    "for_in_statement": _bind_left,
    "catch_clause": _js_bare_parameter,
    "public_field_definition": _js_field,
    "field_definition": _js_field,
    "import_statement": _js_import,
}


# --- Framework facts read off a decorated definition: routes, DI, ORM relations.

#: Decorator names that declare a route, lowercased, mapped to the HTTP method.
#: `route`/`all`/`api_route` carry no method in the name; the method comes from
#: a `methods=[...]` argument when there is one, and otherwise defaults to GET
#: (which is Flask's own default, and the only sound guess for `@app.route`).
HTTP_METHODS: dict[str, str] = {
    "get": "GET",
    "post": "POST",
    "put": "PUT",
    "patch": "PATCH",
    "delete": "DELETE",
    "head": "HEAD",
    "options": "OPTIONS",
    "trace": "TRACE",
    "route": "",
    "api_route": "",
    "all": "",
    "websocket": "WS",
}

#: Class-level decorators that prefix every route the class declares.
#: NestJS `@Controller('users')`; Flask-Smorest / FastAPI-style `@Blueprint`
#: and `@APIRouter` are included because they are the same shape.
MOUNT_DECORATORS: frozenset[str] = frozenset(
    {"controller", "blueprint", "apirouter", "router", "resource"}
)

#: Call markers that declare an injected dependency in a parameter default.
#: FastAPI's `Depends`, and the `Security` variant that wraps it.
DI_MARKERS: frozenset[str] = frozenset({"depends", "security"})

#: ORM field constructors whose first argument names a *related model*, mapped
#: to the relation kind recorded on the edge.
ORM_RELATION_FIELDS: dict[str, str] = {
    # Django
    "foreignkey": "ForeignKey",
    "onetoonefield": "OneToOne",
    "manytomanyfield": "ManyToMany",
    # SQLAlchemy
    "relationship": "relationship",
    # Peewee
    "foreignkeyfield": "ForeignKey",
}

_ARG_LIST_TYPES = ("argument_list", "arguments")
_STRING_TYPES = ("string", "template_string")
_CALL_TYPES = ("call", "call_expression")


def _unquote(text: str) -> str:
    """A string literal's content, without its quotes or an f/r/b prefix."""
    body = text.strip()
    while body[:1].lower() in ("f", "r", "b", "u") and body[1:2] in ("'", '"'):
        body = body[1:]
    if len(body) >= 2 and body[0] == body[-1] and body[0] in ("'", '"'):
        return body[1:-1]
    return body


def _call_of(node: Node) -> Node | None:
    """The call inside a decorator, or None for a bare `@name` decorator."""
    if node.type in _CALL_TYPES:
        return node
    for child in node.named_children:
        if child.type in _CALL_TYPES:
            return child
    return None


def _arg_list(call: Node) -> Node | None:
    for child in call.named_children:
        if child.type in _ARG_LIST_TYPES:
            return child
    return None


def _first_string_arg(call: Node, src: bytes) -> str | None:
    args = _arg_list(call)
    if args is None:
        return None
    for child in args.named_children:
        if child.type in _STRING_TYPES:
            return _unquote(_text(src, child))
        if child.type in ("keyword_argument", "pair", "object"):
            return None
    return None


def _methods_kwarg(call: Node, src: bytes) -> list[str]:
    """The `methods=["POST", "PUT"]` argument of a Flask-style route."""
    args = _arg_list(call)
    if args is None:
        return []
    for child in args.named_children:
        if child.type != "keyword_argument":
            continue
        parts = child.named_children
        if len(parts) == 2 and _text(src, parts[0]) == "methods":
            return [
                _unquote(_text(src, item)).upper()
                for item in parts[1].named_children
                if item.type in _STRING_TYPES
            ]
    return []


#: Receivers that never declare a route (`mock.patch` is not HTTP PATCH).
NON_ROUTE_RECEIVERS: frozenset[str] = frozenset({"mock", "unittest.mock", "mocker", "patch"})


def _decorator_parts(src: bytes, node: Node) -> tuple[str, str]:
    """`(receiver, name)` for a decorator callee: `@app.get` -> `("app", "get")`."""
    head = _text(src, node).strip().lstrip("@").split("(")[0].strip()
    head = head.rsplit("::", 1)[-1]
    receiver, _, name = head.rpartition(".")
    return receiver, name


def _decorator_name(src: bytes, node: Node) -> str:
    """The decorator's callee, last segment only: `@app.get` -> `get`."""
    return _decorator_parts(src, node)[1]


def route_from_decorator(src: bytes, node: Node, lang: str) -> list[dict[str, Any]]:
    """Route facts for one decorator node, or `[]` if it declares no route.

    One per method (`methods=["GET", "POST"]` is two routes). The path is kept
    exactly as written, so it matches the source the edge cites.
    """
    call = _call_of(node)
    if call is None:
        return []
    receiver, name = _decorator_parts(src, node)
    method = HTTP_METHODS.get(name.lower())
    if method is None:
        return []
    # A bare lowercase method (`@patch(...)`) is not a route: Python frameworks
    # declare on an object (`@app.get`) and NestJS capitalises (`@Get`).
    if not receiver and name.islower() and name not in ("route", "api_route"):
        return []
    if receiver.lower() in NON_ROUTE_RECEIVERS:
        return []
    path = _first_string_arg(call, src)
    if path is None:
        # `@app.post()` with no path is NestJS declaring the controller's own
        # mount point; the prefix alone is the route.
        path = ""
    line = node.start_point[0] + 1
    methods = [method] if method else (_methods_kwarg(call, src) or ["GET"])
    prefix = _router_prefix(src, node, receiver)
    return [
        {
            **({"prefix": prefix} if prefix else {}),
            "kind": "route",
            "method": m,
            "path": path,
            "decorator": name,
            "line": line,
            "lang": lang,
        }
        for m in methods
    ]


#: Router constructors and the keyword each takes its path prefix in.
_ROUTER_PREFIX = {"APIRouter": "prefix", "Blueprint": "url_prefix"}


def _router_prefix(src: bytes, node: Node, receiver: str) -> str:
    """The literal prefix of the router a route is declared on, if this file says.

    `router = APIRouter(prefix="/users")`, or Flask's `Blueprint(url_prefix=)`.
    A router bound more than once in the file has no one prefix, and neither
    does one a nested scope rebinds (a factory's local `router` shadows the
    module's): the prefix is then left out rather than guessed.
    """
    if not receiver.isidentifier():
        return ""
    root = node
    while root.parent is not None:
        root = root.parent
    found = _router_bindings(src, root).get(receiver, ())
    return found[0] if len(found) == 1 and found[0] is not None else ""


# The module-level router bindings of the file last asked about: one walk of
# the top-level statements per file, however many decorators it has.
_ROUTER_BINDINGS: list[tuple[Node, dict[str, list[str | None]]]] = []


def _router_bindings(src: bytes, root: Node) -> dict[str, list[str | None]]:
    """name -> the prefix of each top-level assignment to it; None for a nested one."""
    cached = _ROUTER_BINDINGS[0] if _ROUTER_BINDINGS else None
    if cached is not None and cached[0] == root:
        return cached[1]
    bound: dict[str, list[str | None]] = {}
    stack: list[tuple[Node, bool]] = [(root, True)]
    while stack:
        cur, top = stack.pop()
        for child in cur.named_children:
            if child.type == "parameters" and not top:
                # `def make(router)`: a parameter shadows the module's router too.
                for param in child.named_children:
                    name = param.child_by_field_name("name") or param
                    while name.type in (
                        "typed_parameter",
                        "list_splat_pattern",
                        "dictionary_splat_pattern",
                    ):
                        name = name.named_children[0]
                    if name.type == "identifier":
                        bound.setdefault(_text(src, name), []).append(None)
            if child.type == "for_statement":
                # `for router in routers:` binds the name too, to nothing known.
                target = child.child_by_field_name("left")
                targets = [target] if target is not None else []
                while targets:
                    item = targets.pop()
                    if item.type == "identifier":
                        bound.setdefault(_text(src, item), []).append(None)
                    elif item.type in (
                        "pattern_list",
                        "tuple_pattern",
                        "list_pattern",
                        "list_splat_pattern",
                    ):
                        targets.extend(item.named_children)
            if child.type == "assignment":
                left = child.child_by_field_name("left")
                right = child.child_by_field_name("right")
                if left is not None and right is not None and left.type == "identifier":
                    bound.setdefault(_text(src, left), []).append(
                        _prefix_keyword(src, right) if top else None
                    )
                elif left is not None:
                    # `router, other = pair`: bound to nothing this file can name.
                    targets = [left]
                    while targets:
                        item = targets.pop()
                        if item.type == "identifier":
                            bound.setdefault(_text(src, item), []).append(None)
                        elif item.type in (
                            "pattern_list",
                            "tuple_pattern",
                            "list_pattern",
                            "list_splat_pattern",
                        ):
                            targets.extend(item.named_children)
            # Below a definition the statements are another scope's.
            nested = child.type in ("function_definition", "class_definition")
            stack.append((child, top and not nested))
    _ROUTER_BINDINGS[:] = [(root, bound)]
    return bound


def _prefix_keyword(src: bytes, call: Node) -> str:
    fn = call.child_by_field_name("function")
    args = _arg_list(call)
    keyword = _ROUTER_PREFIX.get(_text(src, fn).rsplit(".", 1)[-1]) if fn is not None else None
    for arg in args.named_children if args is not None and keyword else ():
        parts = arg.named_children
        if arg.type == "keyword_argument" and len(parts) == 2 and parts[1].type == "string":
            if _text(src, parts[0]) == keyword:
                return _unquote(_text(src, parts[1]))
    return ""


def mount_prefix(src: bytes, node: Node) -> str | None:
    """The path prefix a class-level mount decorator contributes, or None.

    `@Controller('users')` makes every route in the class sit under `users`.
    A mount decorator with no string argument still mounts, at no prefix, so
    `""` and `None` mean different things and both are returned faithfully.
    """
    receiver, name = _decorator_parts(src, node)
    if name.lower() not in MOUNT_DECORATORS:
        return None
    if receiver.lower() in NON_ROUTE_RECEIVERS:
        return None
    call = _call_of(node)
    if call is None:
        return ""
    return _first_string_arg(call, src) or ""


def join_path(prefix: str, path: str) -> str:
    """Join a mount prefix and a route path into the path the client calls."""
    left = (prefix or "").strip("/")
    right = (path or "").strip("/")
    joined = "/".join(p for p in (left, right) if p)
    return "/" + joined


def injected_dependencies(src: bytes, node: Node) -> list[dict[str, Any]]:
    """Names this definition's parameters inject, from `Depends(...)` defaults.

    Only a plain callable name is taken: `Depends(get_db)`, not
    `Depends(Factory().build)`.
    """
    found: list[dict[str, Any]] = []
    params = None
    for child in node.named_children:
        if child.type in ("parameters", "formal_parameters"):
            params = child
            break
    if params is None:
        return found
    for param in params.named_children:
        for call in _descend_calls(param):
            if _decorator_name(src, call).lower() not in DI_MARKERS:
                continue
            args = _arg_list(call)
            if args is None:
                continue
            for arg in args.named_children:
                if arg.type in ("identifier", "attribute", "member_expression"):
                    found.append(
                        {
                            "kind": "inject",
                            "name": _text(src, arg).strip(),
                            "line": call.start_point[0] + 1,
                        }
                    )
                break
    return found


def _descend_calls(node: Node, depth: int = 0) -> list[Node]:
    """Calls inside `node`, bounded. A parameter default is a small tree."""
    if depth > 4:
        return []
    out = []
    for child in node.named_children:
        if child.type in _CALL_TYPES:
            out.append(child)
        out.extend(_descend_calls(child, depth + 1))
    return out


def model_relations(src: bytes, node: Node, lang: str) -> list[dict[str, Any]]:
    """Related-model names this class body declares, from its ORM fields.

    `ForeignKey("app.Author")`, `ForeignKey(Author)`, `relationship("Book")`:
    the first argument, string (last dotted segment) or bare identifier.
    Django's `"self"` is returned as such.
    """
    body = None
    for child in node.named_children:
        if child.type in ("block", "class_body", "declaration_list"):
            body = child
            break
    if body is None:
        return []
    out = []
    for stmt in body.named_children:
        for assign in _assignments(src, stmt):
            field_name, call = assign
            relation = ORM_RELATION_FIELDS.get(_decorator_name(src, call).lower())
            if relation is None:
                continue
            args = _arg_list(call)
            if args is None:
                continue
            target = None
            for arg in args.named_children:
                if arg.type in _STRING_TYPES:
                    target = _unquote(_text(src, arg)).rsplit(".", 1)[-1]
                    break
                if arg.type in ("identifier", "type_identifier"):
                    target = _text(src, arg).strip()
                    break
            if not target:
                continue
            out.append(
                {
                    "kind": "model",
                    "name": target,
                    "field": field_name,
                    "relation": relation,
                    "line": call.start_point[0] + 1,
                    "lang": lang,
                }
            )
    return out


def _assignments(src: bytes, stmt: Node) -> list[tuple[str, Node]]:
    """`(assigned name, the call it is assigned)` pairs inside one statement."""
    out = []
    for cand in (stmt, *stmt.named_children):
        if cand.type not in ("assignment", "public_field_definition", "field_definition"):
            continue
        name = ""
        call = None
        for part in cand.named_children:
            if part.type in ("identifier", "property_identifier"):
                if not name:
                    name = _text(src, part)
            elif part.type in _CALL_TYPES:
                call = part
        if name and call is not None:
            out.append((name, call))
    return out


def function_parameters(src: bytes, node: Node) -> list[str]:
    """Parameter names declared on a function definition, excluding self/cls/*args/**kwargs."""
    params = None
    for child in node.named_children:
        if child.type in ("parameters", "formal_parameters"):
            params = child
            break
    if params is None:
        return []
    out = []
    for param in params.named_children:
        if param.type in ("list_splat_pattern", "dictionary_splat_pattern"):
            continue
        pname = ""
        if param.type == "identifier":
            pname = _text(src, param).strip()
        elif param.type in ("default_parameter", "typed_parameter", "typed_default_parameter"):
            for sub in param.named_children:
                if sub.type == "identifier":
                    pname = _text(src, sub).strip()
                    break
        if pname and pname not in ("self", "cls"):
            out.append(pname)
    return out


def _decorators(node: Node) -> list[Node]:
    if node.parent is not None and node.parent.type == "decorated_definition":
        return [c for c in node.parent.children if c.type == "decorator"]
    return []


def _first_identifier(src: bytes, node: Node) -> str:
    for child in node.named_children:
        if child.type == "identifier":
            return _text(src, child).strip()
    return ""


def _usefixtures(src: bytes, decorators: list[Node]) -> list[str]:
    """Fixture names from `@pytest.mark.usefixtures("a", "b")` decorators."""
    names: list[str] = []
    for dec in decorators:
        receiver, name = _decorator_parts(src, dec)
        recv = receiver.lower()
        if name.lower() != "usefixtures":
            continue
        if not (recv in ("pytest.mark", "mark", "") or recv.endswith(".mark")):
            continue
        call = _call_of(dec)
        args = _arg_list(call) if call is not None else None
        if args is not None:
            names += [
                _unquote(_text(src, a)) for a in args.named_children if a.type in _STRING_TYPES
            ]
    return names


def _fixture_options(src: bytes, dec: Node) -> dict[str, Any]:
    """The `autouse=` / `name=` keywords a `@pytest.fixture(...)` decorator sets."""
    opts: dict[str, Any] = {}
    call = _call_of(dec)
    args = _arg_list(call) if call is not None else None
    for a in args.named_children if args is not None else ():
        parts = a.named_children
        if a.type != "keyword_argument" or len(parts) != 2:
            continue
        kw = _text(src, parts[0]).strip()
        if kw == "autouse":
            opts["autouse"] = _text(src, parts[1]).strip().lower() in ("true", "1")
        elif kw == "name":
            opts["name"] = _unquote(_text(src, parts[1]))
    return opts


def _function_facts(
    src: bytes,
    node: Node,
    enclosing_class: str | None,
    fixtures: list[dict[str, Any]],
    tests: list[dict[str, Any]],
    *,
    collect_tests: bool = True,
) -> None:
    """Record a function definition as a fixture or a `test_*` function."""
    fn_name = _first_identifier(src, node)
    decs = _decorators(node)
    fixture_dec: Node | None = None
    opts: dict[str, Any] = {}
    for dec in decs:
        receiver, name = _decorator_parts(src, dec)
        if name.lower() == "fixture" and receiver.lower() in ("pytest", "pytest_asyncio", ""):
            fixture_dec = dec
            opts.update(_fixture_options(src, dec))
    usefixtures_names = _usefixtures(src, decs)
    if fixture_dec is not None:
        fixtures.append(
            {
                "name": opts.get("name") or fn_name,
                "fn_name": fn_name,
                "parent": enclosing_class,
                "autouse": opts.get("autouse", False),
                "params": function_parameters(src, node),
                "usefixtures": usefixtures_names,
                "line": fixture_dec.start_point[0] + 1,
                "start_line": node.start_point[0] + 1,
            }
        )
    elif collect_tests and fn_name.startswith("test_"):
        tests.append(
            {
                "name": fn_name,
                "parent": enclosing_class,
                "params": function_parameters(src, node),
                "usefixtures": usefixtures_names,
                "line": node.start_point[0] + 1,
                "start_line": node.start_point[0] + 1,
            }
        )


def _python_tree(src: bytes) -> Tree | None:
    parser = parser_for("python")
    return parser.parse(src) if parser is not None else None


#: Django's route declarations inside `urlpatterns`.
URL_CALLS: frozenset[str] = frozenset({"path", "re_path", "url"})


def extract_url_patterns(src: bytes) -> list[dict[str, Any]]:
    """Django routes: each `path("x/", handler)` listed in a module-level `urlpatterns`.

    `handler` is the dotted name as written (`views.show`, or `views.Show` for
    `views.Show.as_view()`); for `include("app.urls")` it is "" and `include` is
    the module. A handler that is any other expression is not read.
    """
    tree = _python_tree(src)
    out: list[dict[str, Any]] = []
    for stmt in tree.root_node.named_children if tree is not None else ():
        for node in (stmt, *stmt.named_children):
            if node.type not in ("assignment", "augmented_assignment"):
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is not None and right is not None and _text(src, left) == "urlpatterns":
                out += _url_calls(src, right)
    return out


def _url_calls(src: bytes, value: Node) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    stack = [value]
    while stack:  # `[...] + [...] + ...` nests one level per term
        node = stack.pop()
        if node.type == "binary_operator":
            stack.extend(reversed(node.named_children))
        else:
            out += _url_list(src, node)
    return out


def _url_list(src: bytes, value: Node) -> list[dict[str, Any]]:
    out = []
    for call in value.named_children if value.type == "list" else ():
        fn = call.child_by_field_name("function")
        args = _arg_list(call)
        if fn is None or args is None or _text(src, fn) not in URL_CALLS:
            continue
        route, *rest = [a for a in args.named_children if a.type != "comment"] or [args]
        if route.type != "string" or not rest:
            continue
        handler, include = _url_handler(src, rest[0])
        if handler or include:
            out.append(
                {
                    "kind": "route",
                    "method": "ANY",
                    "path": _unquote(_text(src, route)),
                    "decorator": _text(src, fn),
                    "handler": handler,
                    "include": include,
                    "line": call.start_point[0] + 1,
                }
            )
    return out


def _url_handler(src: bytes, node: Node) -> tuple[str, str]:
    """`(handler name, included module)` for the second argument of `path()`."""
    if node.type in ("identifier", "attribute"):
        return _text(src, node), ""
    fn = node.child_by_field_name("function") if node.type == "call" else None
    if fn is None:
        return "", ""
    name = _text(src, fn)
    if name == "include":
        return "", _first_string_arg(node, src) or ""
    return (name.removesuffix(".as_view"), "") if name.endswith(".as_view") else ("", "")


def extract_pytest_facts(src: bytes) -> dict[str, Any]:
    """Extract pytest fixture definitions, test functions, and test classes from Python source.

    Nothing is found when the Python grammar cannot be loaded.
    """
    fixtures: list[dict[str, Any]] = []
    tests: list[dict[str, Any]] = []
    classes: dict[str, list[str]] = {}
    tree = _python_tree(src)
    if tree is None:
        return {"fixtures": fixtures, "tests": tests, "classes": classes}
    # Explicit stack, pre-order: deeply nested source must not hit the recursion limit.
    stack: list[tuple[Node, str | None, bool]] = [(tree.root_node, None, False)]
    while stack:
        node, enclosing, in_func = stack.pop()
        if node.type == "class_definition":
            cls_name = _first_identifier(src, node)
            qualname = f"{enclosing}.{cls_name}" if enclosing else cls_name
            uf = _usefixtures(src, _decorators(node))
            if uf and qualname:
                classes[qualname] = uf
            enclosing = qualname
        elif node.type == "function_definition":
            _function_facts(src, node, enclosing, fixtures, tests, collect_tests=not in_func)
            in_func = True
        stack.extend((child, enclosing, in_func) for child in reversed(node.named_children))
    return {"fixtures": fixtures, "tests": tests, "classes": classes}


# --- Declared locals, for the languages that call a variable like a function.

# language -> (function-like nodes, other nodes that end a declaration's visibility)
_LOCAL_SCOPES = {
    lang: (frozenset(functions.split()), frozenset(blocks.split()))
    for lang, functions, blocks in (
        (
            "go",
            "function_declaration method_declaration func_literal",
            "block if_statement for_statement expression_switch_statement type_switch_statement"
            " select_statement expression_case type_case communication_case default_case",
        ),
        (
            "rust",
            "function_item closure_expression",
            "block match_arm for_expression if_expression while_expression declaration_list",
        ),
        (
            "kotlin",
            "function_declaration anonymous_function lambda_literal secondary_constructor"
            " anonymous_initializer getter setter",
            "statements control_structure_body for_statement when_expression when_entry"
            " catch_block class_body if_expression",
        ),
        (
            "swift",
            "function_declaration init_declaration deinit_declaration lambda_literal"
            " computed_property",
            "statements if_statement for_statement while_statement switch_entry catch_block"
            " class_body",
        ),
        (
            "scala",
            "function_definition lambda_expression case_block",
            "block indented_block template_body case_clause for_expression",
        ),
        (
            "c",
            "function_definition",
            "compound_statement for_statement if_statement while_statement switch_statement"
            " field_declaration_list",
        ),
        (
            "cpp",
            "function_definition lambda_expression",
            "compound_statement for_statement for_range_loop if_statement while_statement"
            " switch_statement catch_clause field_declaration_list",
        ),
        (
            # No `if_statement`: `if (!(o is X x)) return;` leaves `x` bound after it.
            "csharp",
            "method_declaration local_function_statement constructor_declaration"
            " destructor_declaration operator_declaration conversion_operator_declaration"
            " accessor_declaration lambda_expression anonymous_method_expression",
            "block for_statement foreach_statement using_statement while_statement"
            " fixed_statement catch_clause switch_section switch_expression_arm"
            " declaration_list query_expression",
        ),
    )
}
LOCAL_CALL_LANGS = frozenset(_LOCAL_SCOPES)
_Binding = tuple[Node, int]  # the declared name, and the byte it is visible from


def _fields(node: Node, field: str) -> list[Node]:
    return node.children_by_field_name(field)


def _idents(node: Node, kinds: tuple[str, ...], stop: tuple[str, ...] = ()) -> Iterator[Node]:
    """The names a pattern binds: never its `type`, its guard or a qualified constant."""
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type in kinds:
            yield n
        elif n.type not in stop:
            stack += [
                c
                for i, c in enumerate(n.children)
                if c.is_named and n.field_name_for_child(i) not in ("type", "condition")
            ]


def _go_names(node: Node) -> Iterator[_Binding]:
    t, end = node.type, node.end_byte
    if t in ("function_declaration", "method_declaration", "func_literal"):
        # Here, not at `parameter_declaration`: `f func(x T)` declares no `x`.
        for part in ("receiver", "parameters", "result"):
            for params in _fields(node, part):
                for p in params.named_children:
                    yield from ((n, node.start_byte) for n in _fields(p, "name"))
    elif t in ("var_spec", "const_spec"):
        yield from ((n, end) for n in _fields(node, "name"))
    elif t in ("short_var_declaration", "range_clause", "receive_statement"):
        left = node.child_by_field_name("left")
        if left is not None and any(c.type == ":=" for c in node.children):
            yield from ((n, end) for n in left.named_children if n.type == "identifier")
    elif t == "type_switch_statement":
        alias = node.child_by_field_name("alias")
        if alias is not None:
            yield from ((n, alias.end_byte) for n in alias.named_children)


def _rust_pattern(node: Node) -> Iterator[Node]:
    kinds = ("identifier", "shorthand_field_identifier")
    for n in _idents(node, kinds, ("scoped_identifier", "range_pattern")):
        if not (n.text or b"")[:1].isupper():  # `None`, `MAX`: a variant or a constant
            yield n


def _rust_macro_names(tree: Node) -> Iterator[_Binding]:
    """`|a, (b, c): T|` and `let x` in a macro's unparsed tokens."""
    toks, i = tree.children, 0
    while i < len(toks):
        if toks[i].type == "let":
            for tok in toks[i + 1 : i + 3]:
                if tok.type == "identifier":
                    yield tok, tok.end_byte
        elif toks[i].type == "|" and i and toks[i - 1].type in ("(", ",", "=", "=>", "move"):
            typed = False
            while (i := i + 1) < len(toks) and toks[i].type != "|":
                typed = toks[i].type == ":" or (typed and toks[i].type != ",")
                if not typed:
                    yield from ((n, n.end_byte) for n in _idents(toks[i], ("identifier",)))
        i += 1


def _rust_names(node: Node) -> Iterator[_Binding]:
    t, end = node.type, node.end_byte
    if t == "function_item":
        for params in _fields(node, "parameters"):
            for p in params.named_children:
                for arg in _fields(p, "pattern"):
                    yield from ((n, node.start_byte) for n in _rust_pattern(arg))
    elif t == "closure_parameters":
        for p in node.named_children:
            bound = p.child_by_field_name("pattern") if p.type == "parameter" else p
            if bound is not None:
                yield from ((n, end) for n in _rust_pattern(bound))
    elif t in ("let_declaration", "let_condition", "for_expression", "match_arm"):
        pattern = node.child_by_field_name("pattern")
        value = node.child_by_field_name("value")
        if pattern is None:
            return
        after = end
        if t == "match_arm":
            after = pattern.end_byte
        elif t == "for_expression" and value is not None:
            after = value.end_byte
        yield from ((n, after) for n in _rust_pattern(pattern))
    elif t == "const_item":
        yield from ((n, end) for n in _fields(node, "name"))
    elif t == "token_tree":
        yield from _rust_macro_names(node)


def _kotlin_declared(node: Node) -> Iterator[Node]:
    """The names of `x`, `x: T` or `(x, y)` under a declaration, loop or lambda head."""
    for c in node.named_children:
        if c.type == "multi_variable_declaration":
            yield from _kotlin_declared(c)
        elif c.type == "variable_declaration" and c.named_children:
            yield c.named_children[0]


def _kotlin_names(node: Node) -> Iterator[_Binding]:
    t, end = node.type, node.end_byte
    if t in ("property_declaration", "when_subject", "lambda_parameters"):
        yield from ((n, end) for n in _kotlin_declared(node))
    elif t == "for_statement":  # `for (x in x())` calls the outer `x`
        parts = node.children
        head = next((i for i, c in enumerate(parts) if c.type == ")"), 0)
        after = parts[head].end_byte if head else node.start_byte
        yield from ((n, after) for n in _kotlin_declared(node))
    elif t in ("function_declaration", "anonymous_function", "secondary_constructor"):
        for params in node.named_children:
            if params.type == "function_value_parameters":
                for p in params.named_children:
                    if p.type == "parameter" and p.named_children:
                        yield p.named_children[0], node.start_byte
    elif t in ("catch_block", "parameter_with_optional_type"):
        for c in node.named_children:
            if c.type == "simple_identifier":
                yield c, c.end_byte
                break
    elif t == "lambda_literal":  # `{ (a, b): Pair<A, B> -> }` does not parse
        for c in node.named_children:
            if c.type == "ERROR":
                yield from ((n, c.end_byte) for n in _kotlin_declared(c))


def _swift_pattern(node: Node, binding: bool) -> Iterator[Node]:
    kids = node.named_children
    binding = binding or any(k.type == "value_binding_pattern" for k in kids)
    patterns = [i for i, k in enumerate(kids) if k.type == "pattern"]
    last = patterns[-1] if patterns else -1
    named = [(node.field_name_for_child(i), c) for i, c in enumerate(node.children) if c.is_named]
    for i, (field, k) in enumerate(named):
        if field == "bound_identifier":
            yield k
        elif k.type == "pattern":
            yield from _swift_pattern(k, binding)
        elif k.type == "simple_identifier" and binding and i > last:  # not `.some(..)`
            yield k


def _swift_names(node: Node) -> Iterator[_Binding]:
    t, end = node.type, node.end_byte
    if t in ("parameter", "lambda_parameter"):
        names = [c for c in node.named_children if c.type == "simple_identifier"]
        if names:
            yield names[-1], node.start_byte
    elif t == "capture_list_item":
        yield from ((n, end) for n in _fields(node, "name"))
    elif t in ("property_declaration", "for_statement", "switch_pattern", "catch_block"):
        binding = t in ("property_declaration", "for_statement")
        for c in node.named_children:
            if c.type == "pattern":
                after = end if t == "property_declaration" else c.end_byte
                if t == "for_statement":  # `for x in x()` calls the outer `x`
                    of = node.child_by_field_name("collection")
                    after = (of or c).end_byte
                yield from ((n, after) for n in _swift_pattern(c, binding))
    elif t in ("if_statement", "guard_statement", "while_statement"):
        binding = value_next = False
        waiting: list[Node] = []  # bound names whose `= value` has not been passed
        for i, c in enumerate(node.children):
            binding = binding or c.type == "value_binding_pattern"
            if c.type == "=":
                value_next = True
            elif value_next and c.is_named:  # `if let x = x()` calls the outer `x`
                yield from ((n, end if t == "guard_statement" else c.end_byte) for n in waiting)
                waiting, value_next = [], False
            elif node.field_name_for_child(i) == "bound_identifier" and c.is_named:
                waiting.append(c)
            elif c.type == "pattern":
                waiting += _swift_pattern(c, binding)
            elif c.type in (",", "{") and waiting:  # `if let x {`: no value
                yield from ((n, end if t == "guard_statement" else c.start_byte) for n in waiting)
                waiting = []


def _scala_pattern(node: Node, constants: bool) -> Iterator[Node]:
    stop = ("field_expression", "stable_identifier", "stable_type_identifier")
    for n in _idents(node, ("identifier",), stop):
        text = n.text or b""
        # In a pattern, `Red` and `` `x` `` compare against a value already there.
        if not (constants and (text[:1].isupper() or text[:1] == b"`")):
            yield n


def _scala_names(node: Node) -> Iterator[_Binding]:
    t, end = node.type, node.end_byte
    if t in ("function_definition", "lambda_expression"):
        for params in _fields(node, "parameters"):
            if params.type == "identifier":
                yield params, params.end_byte
            for p in params.named_children:
                yield from ((n, node.start_byte) for n in _fields(p, "name"))
    elif t in ("val_definition", "var_definition"):
        for pattern in _fields(node, "pattern"):
            yield from ((n, end) for n in _scala_pattern(pattern, pattern.type != "identifier"))
    elif t == "case_clause":
        for pattern in _fields(node, "pattern"):
            yield from ((n, pattern.end_byte) for n in _scala_pattern(pattern, True))
    elif t == "enumerator" and any(c.type in ("<-", "=") for c in node.children):
        yield from ((n, end) for n in _scala_pattern(node.named_children[0], False))


def _c_declared(node: Node | None) -> Iterator[Node]:
    """The variable a C/C++ declarator declares; none for a prototype `void f(void);`."""
    called = pointer = False
    while node is not None:
        if node.type == "identifier":
            if pointer or not called:
                yield node
            return
        if node.type == "structured_binding_declarator":
            yield from node.named_children
            return
        called = called or node.type == "function_declarator"
        pointer = pointer or node.type == "parenthesized_declarator"
        inner = node.child_by_field_name("declarator")
        if inner is None and node.named_child_count:
            inner = node.named_children[-1]
        node = inner


def _c_names(node: Node) -> Iterator[_Binding]:
    t, end = node.type, node.end_byte
    if t in ("function_definition", "lambda_expression"):
        decl = node.child_by_field_name("declarator")
        while decl is not None and decl.child_by_field_name("parameters") is None:
            decl = decl.child_by_field_name("declarator") or next(
                (c for c in decl.named_children if c.type.endswith("declarator")), None
            )
        params = None if decl is None else decl.child_by_field_name("parameters")
        for p in [] if params is None else params.named_children:
            for d in _fields(p, "declarator"):
                yield from ((n, node.start_byte) for n in _c_declared(d))
    elif t == "declaration":
        waits = node.child_by_field_name("value") is not None  # `while (T* x = f())`
        for d in _fields(node, "declarator"):
            yield from ((n, end if waits else d.end_byte) for n in _c_declared(d))
    elif t == "for_range_loop":
        right = node.child_by_field_name("right")
        for d in _fields(node, "declarator"):
            yield from ((n, (right or d).end_byte) for n in _c_declared(d))
    elif t == "catch_clause":
        for params in _fields(node, "parameters"):
            for p in params.named_children:
                for d in _fields(p, "declarator"):
                    yield from ((n, d.end_byte) for n in _c_declared(d))
    elif t == "lambda_capture_initializer":
        yield from ((n, end) for n in _fields(node, "left"))


def _csharp_names(node: Node) -> Iterator[_Binding]:
    t, end = node.type, node.end_byte
    for params in _fields(node, "parameters"):
        if params.type == "implicit_parameter":
            yield params, node.start_byte
        yield from ((n, node.start_byte) for n in _fields(params, "name"))  # `params int[] x`
        for p in params.named_children:
            yield from ((n, node.start_byte) for n in _fields(p, "name"))
    if t == "variable_declarator" and node.named_children:
        first = node.child_by_field_name("name") or node.named_children[0]
        if first.type in ("identifier", "tuple_pattern"):
            yield from ((n, end) for n in _idents(first, ("identifier",)))
    elif t in ("declaration_expression", "declaration_pattern", "var_pattern"):
        yield from ((n, end) for n in _fields(node, "name"))
    elif t == "parenthesized_variable_designation":  # `var (a, b) = f();`
        yield from ((n, end) for n in _idents(node, ("identifier",)))
    elif t in ("recursive_pattern", "catch_declaration", "from_clause"):
        yield from ((n, end) for n in _fields(node, "name"))
    elif t == "let_clause" and node.named_children:
        yield node.named_children[0], end
    elif t == "foreach_statement":
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left is not None and right is not None:
            yield from ((n, right.end_byte) for n in _idents(left, ("identifier",)))


_LOCAL_NAMES: dict[str, Callable[[Node], Iterator[_Binding]]] = {
    "go": _go_names,
    "rust": _rust_names,
    "kotlin": _kotlin_names,
    "swift": _swift_names,
    "scala": _scala_names,
    "c": _c_names,
    "cpp": _c_names,
    "csharp": _csharp_names,
}


class LocalNames:
    """Where each name a function declares is visible, read off the tree in one pass."""

    def __init__(self, root: Node, lang: str) -> None:
        ranges: dict[str, list[tuple[int, int]]] = {}
        if lang in LOCAL_CALL_LANGS:
            functions, blocks = _LOCAL_SCOPES[lang]
            names = _LOCAL_NAMES[lang]
            # (node, where a declaration in it stops being visible; None outside functions)
            stack: list[tuple[Node, int | None]] = [(root, None)]
            while stack:
                node, until = stack.pop()
                if node.type in functions or (until is not None and node.type in blocks):
                    until = node.end_byte
                if until is not None:
                    for name, start in names(node):
                        text = (name.text or b"").decode("utf8", "replace")
                        ranges.setdefault(text, []).append((start, until))
                stack += [(c, until) for c in node.named_children]
        self._at = {
            name: ([a for a, _ in sorted(r)], list(accumulate((b for _, b in sorted(r)), max)))
            for name, r in ranges.items()
        }

    def covers(self, name: str, pos: int) -> bool:
        """Whether a declaration of `name` is visible at byte `pos`."""
        starts, ends = self._at.get(name, ([], []))
        i = bisect_right(starts, pos)
        return bool(i) and ends[i - 1] > pos
