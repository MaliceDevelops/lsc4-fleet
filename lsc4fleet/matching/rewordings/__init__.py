"""Rewordings that need a syntax tree, one module each, copied from the C++ repo's tools/rewordings/ (its #1710). A rewording
says the same thing in C++ another way, so cl picks other registers or another order. There they matched 20 near
misses that the older edits (cpu_preflight.py) had not.

A module defines edits(text, addr, sym=None) -> [(label, new_text), ...], the likeliest first. Each entry is ONE complete
edit of the whole file: half of a fix usually scores worse. Helpers: contexts(text, addr, sym), one EditContext per
function with a body, the target first; image_float(addr), the float the game holds there; Source, walk.
"""
import importlib, math, os, pkgutil, re, struct
from lsc4fleet.core import runner

HERE = os.path.dirname(os.path.abspath(__file__))
NOT_STATEMENTS = {"{", "}", "comment"}
_PARSER = _IMAGE = None


def names():
    return sorted(m.name for m in pkgutil.iter_modules([HERE]) if not m.name.startswith("_"))


def missing():
    """What is missing when the parser is not installed, else None."""
    try:
        import tree_sitter, tree_sitter_cpp  # noqa: F401
    except ImportError:
        return 'tree-sitter (run start.cmd again: it installs requirements.txt)'
    return None


def _parser():
    global _PARSER
    if _PARSER is None:
        import tree_sitter as ts
        import tree_sitter_cpp as tc
        _PARSER = ts.Parser(ts.Language(tc.language()))
    return _PARSER


def edits(kind, text, addr, sym=None):
    out, seen = [], {text}
    for label, new in importlib.import_module(__name__ + "." + kind).edits(text, addr, sym):
        if new not in seen:
            seen.add(new)
            out.append((label, new))
    return out


class Source:
    def __init__(self, text):
        self.text = text
        self.b = text.encode("utf-8")
        self.tree = _parser().parse(self.b)
        self.root = self.tree.root_node
        # byte offset -> character offset, only needed when the text is not ASCII
        self._ascii = len(self.b) == len(text)
        if not self._ascii:
            self._chars = [0] * (len(self.b) + 1)
            pos = 0
            for i, ch in enumerate(text):
                n = len(ch.encode("utf-8"))
                for k in range(n):
                    self._chars[pos + k] = i
                pos += n
            self._chars[pos] = len(text)

    def char(self, byte):
        return byte if self._ascii else self._chars[byte]

    def span(self, node):
        """(start, end) of a node, in characters of self.text."""
        return self.char(node.start_byte), self.char(node.end_byte)

    def text_of(self, node):
        a, b = self.span(node)
        return self.text[a:b]

    def replace(self, target, new):
        """The text with target (a node, or a (start, end) character span) replaced by new."""
        a, b = target if isinstance(target, tuple) else self.span(target)
        return self.text[:a] + new + self.text[b:]

    def _functions(self):
        out, stack = [], [self.root]
        while stack:
            n = stack.pop()
            if n.type == "function_definition":
                out.append(n)
            stack.extend(reversed(n.children))
        return out                                   # in source order

    def _name(self, fn):
        d = fn.child_by_field_name("declarator")
        return self.text_of(d).split("(")[0] if d else ""

    def function(self, addr, symbol=None):
        """The last function definition whose name holds the address, or the symbol's plain name (a mangled
        '?name@@...' or 'name+0x..' is reduced to name). None if there is none."""
        keys = [addr.upper(), addr.lower()]
        if symbol:
            m = re.match(r"\?*([A-Za-z_]\w*)", symbol.split("+")[0])
            if m:
                keys.append(m.group(1))
        found = [f for f in self._functions() if any(k in self._name(f) for k in keys)]
        return found[-1] if found else None

    def body(self, fn):
        return fn.child_by_field_name("body")

    def statements(self, block):
        """The statements of a compound statement, in order (braces and comments left out)."""
        return [c for c in block.children if c.type not in NOT_STATEMENTS]


PRIMARY = {"identifier", "number_literal", "field_expression", "call_expression", "subscript_expression",
           "parenthesized_expression", "this", "true", "false", "string_literal", "char_literal", "qualified_identifier",
           "nullptr"}
ZERO = {"0", "0u", "0U", "0.0f", "0.0", "0.f"}
EFFECTS = {"call_expression", "update_expression", "assignment_expression", "new_expression", "delete_expression",
           "co_await_expression", "throw_expression"}
INT = re.compile(r"^(0x[0-9a-fA-F]+|\d+)([uUlL]*)$")
ARITH = {"+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>"}


def walk(node):
    stack = [node]
    while stack:
        n = stack.pop()
        yield n
        stack.extend(reversed(n.children))


def _declared_type(src, type_node, declarator):
    """'unsigned int', 'short*' ... from a declaration's type node and one declarator; None for arrays/functions."""
    t = " ".join(src.text_of(type_node).split())
    d = declarator
    while d is not None and d.type in ("pointer_declarator", "init_declarator"):
        if d.type == "pointer_declarator":
            t += "*"
        d = d.child_by_field_name("declarator")
    if d is None or d.type not in ("identifier", "field_identifier"):
        return None, None
    return src.text_of(d), t


def _type_tables(src, fn):
    """Struct fields {struct: {field: type}} from the whole file, and the function's params and locals {name: type}."""
    structs, local = {}, {}
    for n in walk(src.root):
        if n.type in ("struct_specifier", "class_specifier") and n.child_by_field_name("body") is not None:
            name = n.child_by_field_name("name")
            fields = structs.setdefault(src.text_of(name) if name is not None else "", {})
            for f in n.child_by_field_name("body").named_children:
                if f.type == "field_declaration" and f.child_by_field_name("type") is not None:
                    for i, c in enumerate(f.children):
                        if f.field_name_for_child(i) == "declarator":
                            k, t = _declared_type(src, f.child_by_field_name("type"), c)
                            if k:
                                fields[k] = t
    for n in walk(fn):
        if n.type in ("parameter_declaration", "declaration") and n.child_by_field_name("type") is not None:
            for i, c in enumerate(n.children):
                if n.field_name_for_child(i) == "declarator":
                    k, t = _declared_type(src, n.child_by_field_name("type"), c)
                    if k:
                        local[k] = t
    return structs, local


def make_type_of(src, fn):
    """type_of(expr) -> the C type the file states for an expression (locals, params, struct fields, casts,
    subscripts, derefs, same-typed arithmetic), else None; and the tables it used."""
    T = src.text_of
    structs, local = _type_tables(src, fn)
    unique = {}
    for fields in structs.values():
        for k, t in fields.items():
            unique[k] = t if k not in unique or unique[k] == t else None
    def type_of(e):
        if e.type == "identifier":
            return local.get(T(e))
        if e.type == "parenthesized_expression" and e.named_child_count == 1:
            return type_of(e.named_children[0])
        if e.type == "cast_expression":
            return " ".join(T(e.child_by_field_name("type")).split())
        if e.type == "field_expression":
            base, op = e.child_by_field_name("argument"), T(e.child_by_field_name("operator"))
            field = T(e.child_by_field_name("field"))
            tb = type_of(base)
            if tb and (op == "->") == tb.endswith("*"):
                fields = structs.get(tb.rstrip("*").replace("const ", "").strip())
                if fields and field in fields:
                    return fields[field]
            return unique.get(field)
        if e.type == "subscript_expression":
            tb = type_of(e.child_by_field_name("argument"))
            return tb[:-1] if tb and tb.endswith("*") else None
        if e.type == "pointer_expression" and T(e.child_by_field_name("operator")) == "*":
            tb = type_of(e.child_by_field_name("argument"))
            return tb[:-1] if tb and tb.endswith("*") else None
        if e.type == "binary_expression" and T(e.child_by_field_name("operator")) in ARITH:
            l, r = e.child_by_field_name("left"), e.child_by_field_name("right")
            tl, tr = type_of(l), type_of(r)
            if tl and (tl == tr or r.type == "number_literal"):
                return tl
            return None
        return None
    return type_of, (structs, local)


class EditContext:
    """What a module sees of one function: text, src, fn, body, nodes (pre-order), T (text of a node), wrap, edit,
    walk, statements, type_of(expr) (the C type the file states, or None), types (struct fields, locals)."""
    EFFECTS, PRIMARY, ZERO, INT = EFFECTS, PRIMARY, ZERO, INT

    def __init__(self, text, src, fn, body, nodes, wrap, edit):
        self.text, self.src, self.fn, self.body, self.nodes = text, src, fn, body, nodes
        self.T, self.wrap, self.edit, self.walk, self.statements = src.text_of, wrap, edit, walk, src.statements
        self._typing = None

    def _typed(self):
        if self._typing is None:
            self._typing = make_type_of(self.src, self.fn)
        return self._typing

    def type_of(self, e):
        return self._typed()[0](e)

    @property
    def types(self):
        """(struct fields {struct: {field: type}}, locals and params {name: type})."""
        return self._typed()[1]


def contexts(text, addr, sym=None):
    src = Source(text)
    target = src.function(addr, sym)
    fns = [n for n in walk(src.root) if n.type == "function_definition" and src.body(n) is not None]
    if target is not None:
        key = src.span(target)
        fns = [target] + [f for f in fns if src.span(f) != key]
    return [_context(text, src, fn) for fn in fns]


def _context(text, src, fn):
    out, body, T = [], src.body(fn), src.text_of

    def wrap(n):
        return T(n) if n.type in PRIMARY else "(" + T(n) + ")"

    def edit(label, pairs):
        t = text
        for target, new in sorted(pairs, key=lambda p: (p[0] if isinstance(p[0], tuple) else src.span(p[0]))[0],
                                  reverse=True):
            a, b = target if isinstance(target, tuple) else src.span(target)
            t = t[:a] + new + t[b:]
        if t != text:
            out.append((label, t))
    ctx = EditContext(text, src, fn, body, list(walk(body)), wrap, edit)
    ctx.out = out
    return ctx


def image_float(addr):
    """The float the game holds at addr, or None (no image, outside it, not a finite number)."""
    global _IMAGE
    if _IMAGE is None:
        try:
            with open(runner.image(), "rb") as f:
                _IMAGE = f.read()
        except OSError:
            return None
    off = addr - 0x82000000
    if not 0 <= off <= len(_IMAGE) - 4:
        return None
    v = struct.unpack(">f", _IMAGE[off:off + 4])[0]
    return v if math.isfinite(v) else None
