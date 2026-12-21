"""wrapval: a scalar argument is passed as a one-field class by value (82521628, 8235E6F8, 826EFF58 are the fixes this
was built from; the diffs there also changed other things, see the notes in the module's tests).

For a function, method or constructor that the file declares once (a prototype, no body) and the target (or a helper
it calls) calls, an integer parameter becomes a small struct and every call passes one:

  ctor        'struct WrapVal0 { T v; WrapVal0(T x) : v(x) {} };'  prototype 'R F(WrapVal0)', calls 'F(WrapVal0(a))'
  fill        the same struct without the constructor; each call gets 'WrapVal0 wv0; wv0.v = a;' before its
              statement and passes 'wv0'
  all         every integer parameter of one callee at once (ctor form, then fill form), one struct per type
  pair        two adjacent integer parameters become ONE struct of two 'unsigned __int64' ('{ a; b; }', 826EFF58),
              built with a constructor ('pair ctor') or filled ('pair fill')

Labels: 'wrapval NAME#i ctor|fill', 'wrapval NAME all ctor|fill', 'wrapval NAME#i pair ctor|fill' (i is the
0-based parameter). The struct is declared directly before the top-level declaration that holds the prototype
(a constructor's class).

A pointer parameter ('T *', one level, not const) is wrapped the same way: 'ptr ctor', 'ptr make' (a __forceinline
maker function, 826FC6F8) and 'ptr fill'.

Skipped: a callee whose name is used other than as a call (address taken), a variadic one, one declared more than
once or with a body in the file, a call whose argument count differs from the prototype; parameters that are not
plain integer types (const, pointers, floats, typedef names). The fill forms are only offered when every call of the
callee sits in a statement of a block, evaluated unconditionally, with no other side effect in the statement than
the calls that contain it, and the moved argument has no effects.

Copied from the C++ repo's tools/rewordings/wrapval.py.
"""
import re

from lsc4fleet.matching import rewordings


_INT_WORDS = {"int", "unsigned", "signed", "char", "short", "long", "__int64"}
_PARAM_OK = {"parameter_declaration"}
_STRUCT_PREFIX = "WrapVal"
_MAX = 60
_EFFECT_NODES = {"call_expression", "new_expression", "delete_expression", "update_expression",
                 "assignment_expression"}


def _int_type(T, p):
    """The normalised integer type of a plain parameter_declaration, else None."""
    if p.type != "parameter_declaration" or p.has_error:
        return None
    ty = p.child_by_field_name("type")
    if ty is None or any(c.type not in (ty.type, "identifier") and c.is_named for c in p.children
                         if c != ty):
        return None
    d = p.child_by_field_name("declarator")
    if d is not None and d.type != "identifier":
        return None
    words = T(ty).split()
    if not words or any(w not in _INT_WORDS for w in words):
        return None
    return " ".join(words)


def _ptr_type(T, p):
    """The type text 'Node *' of a plain one-level pointer parameter (named or not), else None."""
    if p.type != "parameter_declaration" or p.has_error:
        return None
    ty = p.child_by_field_name("type")
    d = p.child_by_field_name("declarator")
    if ty is None or d is None or d.type not in ("pointer_declarator", "abstract_pointer_declarator"):
        return None
    if any(c.type not in (ty.type, d.type) and c.is_named for c in p.children):
        return None
    if ty.type not in ("type_identifier", "primitive_type", "sized_type_specifier", "struct_specifier") or "const" in T(p):
        return None
    inner = d.child_by_field_name("declarator")
    if (inner is not None and inner.type != "identifier") or T(d).count("*") != 1:
        return None
    return " ".join(T(ty).split()) + " *"


class _Callee:
    def __init__(self, name, fd, params, top):
        self.name, self.fd, self.params, self.top = name, fd, params, top
        self.calls = []                  # [(call node, [arg nodes], first-evaluated?)]
        self.ok = True
        self.first = 10 ** 9             # position of the first call from the target


def _collect(src):
    """{name: _Callee} for every name declared exactly once, with no body, not variadic."""
    T = src.text_of
    decls = {}
    for n in rewordings.walk(src.root):
        if n.type != "function_declarator":
            continue
        nm = n.child_by_field_name("declarator")
        if nm is None or nm.type not in ("identifier", "field_identifier", "qualified_identifier"):
            continue
        name = T(nm).split("::")[-1]
        if nm.type == "qualified_identifier":
            decls.setdefault(name, []).append(None)             # an out-of-class definition or declaration
            continue
        p = n.parent
        while p is not None and p.type in ("pointer_declarator", "reference_declarator"):
            p = p.parent
        body = p is not None and p.type == "function_definition"
        decls.setdefault(name, []).append((n, nm, body))
    out = {}
    for name, ds in decls.items():
        if len(ds) != 1 or ds[0] is None or ds[0][2]:
            continue
        fd, nm, _ = ds[0]
        params = fd.child_by_field_name("parameters")
        if params is None or any(c.type == "variadic_parameter" or T(c) == "..." for c in params.children):
            continue
        top = fd
        while top.parent is not None and top.parent.type != "translation_unit":
            top = top.parent
        c = _Callee(name, fd, [x for x in params.named_children if x.type != "comment"], top)
        c.nm = nm
        # a constructor: declared in a class of the same name
        p = fd.parent
        while p is not None and p.type not in ("field_declaration_list", "translation_unit"):
            p = p.parent
        c.ctor = (p is not None and p.type == "field_declaration_list" and p.parent is not None
                  and p.parent.child_by_field_name("name") is not None
                  and T(p.parent.child_by_field_name("name")) == name)
        out[name] = c
    return out


def _find_calls(src, callees):
    """Fill callee.calls; a callee used in a way we do not understand is marked not ok."""
    T = src.text_of
    for n in rewordings.walk(src.root):
        if n.type not in ("identifier", "field_identifier", "type_identifier"):
            continue
        c = callees.get(T(n))
        if c is None or n == c.nm:
            continue
        p = n.parent
        args = None
        if p is not None and p.type == "call_expression" and p.child_by_field_name("function") == n:
            args = p.child_by_field_name("arguments")
            node = p
        elif (p is not None and p.type == "field_expression" and p.child_by_field_name("field") == n
              and p.parent is not None and p.parent.type == "call_expression"
              and p.parent.child_by_field_name("function") == p):
            args = p.parent.child_by_field_name("arguments")
            node = p.parent
        elif p is not None and p.type == "new_expression" and n.type == "type_identifier":
            lists = [x for x in p.children if x.type == "argument_list"]
            if not lists:   # not a plain call to the parser
                c.ok = False
                continue
            args = lists[-1]
            node = p
        elif c.ctor and n.type == "type_identifier":
            if p is not None and p.type == "declaration":
                for ini in p.named_children:
                    if ini.type == "init_declarator" and any(
                            x.type == "argument_list" for x in ini.children):
                        c.ok = False                       # 'C x(1, 2);' direct initialisation: not handled
            continue                                       # other uses of the class name are fine
        else:
            if c.ctor and n.type == "identifier" and p is not None and p.type != "call_expression":
                c.ok = False
            elif not c.ctor:
                c.ok = False                               # address taken, assigned, used as a value
            continue
        if args is None or node.has_error:
            c.ok = False
            continue
        a = [x for x in args.named_children if x.type != "comment"]
        if len(a) != len(c.params):
            c.ok = False
            continue
        c.calls.append((node, a))


def _has_error_in(n):
    return n.has_error


def _statement(src, call, T):
    """The statement of a block that evaluates 'call' unconditionally, with no other effect in it than the calls
    that contain 'call'; else None."""
    anc = []
    c, p = call, call.parent
    while p is not None:
        t = p.type
        if t in ("expression_statement", "declaration", "return_statement"):
            if p.parent is None or p.parent.type != "compound_statement":
                return None
            break
        if t == "binary_expression":
            if T(p.child_by_field_name("operator")) in ("&&", "||") and p.child_by_field_name("right") == c:
                return None
        elif t == "conditional_expression":
            if p.child_by_field_name("condition") != c:
                return None
        elif t in ("call_expression", "new_expression"):
            anc.append(p)
            if t == "call_expression" and p.child_by_field_name("function") == c:
                return None
        elif t in ("argument_list", "parenthesized_expression", "cast_expression", "assignment_expression",
                   "init_declarator", "field_expression", "pointer_expression", "unary_expression",
                   "comma_expression", "subscript_expression"):
            if t == "comma_expression" and p.child_by_field_name("left") != c:
                return None
        else:
            return None
        c, p = p, p.parent
    else:
        return None
    st = p
    for x in rewordings.walk(st):
        if x.type in _EFFECT_NODES and x != call and x not in anc:
            if x.type == "assignment_expression" and x.parent is not None and x.parent == st.named_children[0] \
                    and st.type == "expression_statement":
                continue                                   # the statement's own top-level assignment
            return None
    return st


def _fresh(text, pat):
    k = 0
    while re.search(pat % k, text):
        k += 1
    return k


class _Build:
    """The pieces of one edit: a list of (start, end, string) splices plus bookkeeping for fresh names."""

    def __init__(self, src, text):
        self.src, self.text, self.T = src, text, src.text_of
        self.splices = []
        self.structs = {}                 # top node start -> [struct text]
        self.nstruct = _fresh(text, r"\b" + _STRUCT_PREFIX + r"%d\b")
        self.nloc = _fresh(text, r"\bwv%d\b")
        self.n0 = self.nstruct

    def struct_name(self):
        n = "%s%d" % (_STRUCT_PREFIX, self.nstruct)
        self.nstruct += 1
        return n

    def add_struct(self, callee, text):
        a = self.src.span(callee.top)[0]
        self.structs.setdefault(a, []).append(text)

    def local_name(self):
        n = "wv%d" % self.nloc
        self.nloc += 1
        return n

    def put(self, a, b, s):
        self.splices.append((a, b, s))

    def indent(self, st):
        a = self.src.span(st)[0]
        ls = self.text.rfind("\n", 0, a) + 1
        return re.match(r"[ \t]*", self.text[ls:a + 1]).group(0)

    def result(self):
        sp = list(self.splices)
        for a, ss in self.structs.items():
            sp.append((a, a, "".join(s + "\n" for s in ss)))
        reps = [(a, b) for a, b, _ in sp if b > a]
        for a, b, _ in sp:
            for ra, rb in reps:
                if (ra, rb) != (a, b) and (ra < a < rb or ra < b < rb or (a == ra and b == rb)):
                    return None
        order = sorted(range(len(sp)), key=lambda i: (-sp[i][0], -i))
        t = self.text
        for i in order:
            a, b, s = sp[i]
            t = t[:a] + s + t[b:]
        return t


def _span(src, n):
    return src.span(n)


def _param_edit(bld, callee, i, new_ty, count=1):
    """Replace the type of parameter i (count 1), or parameters i and i+1 (count 2) by new_ty."""
    src, T = bld.src, bld.T
    p = callee.params[i]
    if count == 1:
        ty = p.child_by_field_name("type")
        bld.put(*src.span(ty), new_ty)
    else:
        q = callee.params[i + 1]
        d = p.child_by_field_name("declarator")
        bld.put(src.span(p)[0], src.span(q)[1], new_ty + (" " + T(d) if d is not None else ""))


def _param_edit_ptr(bld, callee, i, new_ty):
    """Replace a pointer parameter (type and declarator) by new_ty, keeping its name."""
    src, T = bld.src, bld.T
    p = callee.params[i]
    d = p.child_by_field_name("declarator")
    inner = d.child_by_field_name("declarator")
    bld.put(*src.span(p), new_ty + (" " + T(inner) if inner is not None else ""))


def _ctor_calls(bld, callee, i, wrap, count=1):
    src = bld.src
    for node, args in callee.calls:
        a = src.span(args[i])[0]
        b = src.span(args[i + count - 1])[1]
        bld.put(a, a, wrap + "(")
        bld.put(b, b, ")")


def _fill_calls(bld, callee, i, wrap, fields, count=1):
    """Each call: 'W wvN; wvN.f0 = a0; ...' before its statement, the arguments replaced by wvN."""
    src, T = bld.src, bld.T
    for node, args in callee.calls:
        st = _statement(src, node, T)
        if st is None:
            return False
        for k in range(count):
            if any(x.type in _EFFECT_NODES for x in rewordings.walk(args[i + k])):
                return False
        nm = bld.local_name()
        ind = bld.indent(st)
        s = "%s %s;\n" % (wrap, nm) + "".join(
            "%s%s.%s = %s;\n" % (ind, nm, f, T(args[i + k])) for k, f in enumerate(fields)) + ind
        at = src.span(st)[0]
        bld.put(at, at, s)
        bld.put(src.span(args[i])[0], src.span(args[i + count - 1])[1], nm)
    return True


def _fill_ok(src, callee, T):
    return bool(callee.calls) and all(_statement(src, n, T) is not None for n, _ in callee.calls)


def edits(text, addr, sym=None):
    src = rewordings.Source(text)
    T = src.text_of
    target = src.function(addr, sym)
    if target is None:
        return []
    callees = _collect(src)
    _find_calls(src, callees)
    fns = {}
    for n in rewordings.walk(src.root):
        if n.type == "function_definition" and src.body(n) is not None:
            d = n.child_by_field_name("declarator")
            while d is not None and d.type in ("pointer_declarator", "reference_declarator"):
                d = d.child_by_field_name("declarator")
            if d is not None and d.type == "function_declarator":
                nm = d.child_by_field_name("declarator")
                if nm is not None:
                    fns[T(nm).split("::")[-1]] = n
    tspan = src.span(target)

    def inside(call, fn):
        a, b = src.span(fn)
        s = src.span(call)[0]
        return a <= s < b

    # helpers the target calls (one level), then the callees called from the target or those helpers
    names_in_target = {T(x) for x in rewordings.walk(target) if x.type in ("identifier", "field_identifier")}
    scope = [target] + [f for nm, f in fns.items() if nm in names_in_target and src.span(f) != tspan]
    rel = []
    for c in callees.values():
        if not c.ok or not c.calls:
            continue
        pos = [src.span(n)[0] for n, _ in c.calls if any(inside(n, f) for f in scope)]
        if pos:
            c.first = min(pos) if any(inside(n, target) for n, _ in c.calls) else 10 ** 8 + min(pos)
            rel.append(c)
    rel.sort(key=lambda c: c.first)

    out = []                            # (priority tuple, label, text)

    def emit(prio, label, bld):
        t = bld.result()
        if t is not None and t != text:
            out.append((prio, label, t))

    for k, c in enumerate(rel):
        types = [_int_type(T, p) for p in c.params]
        idx = [i for i, t in enumerate(types) if t]
        fill_ok = _fill_ok(src, c, T)
        # singles
        for i in idx:
            ty = types[i]
            b = _Build(src, text)
            w = b.struct_name()
            b.add_struct(c, "struct %s { %s v; %s(%s x) : v(x) {} };" % (w, ty, w, ty))
            _param_edit(b, c, i, w)
            _ctor_calls(b, c, i, w)
            emit((0, k, i), "wrapval %s#%d ctor" % (c.name, i), b)
        if len(idx) >= 2:
            b = _Build(src, text)
            names = {}
            for i in idx:
                ty = types[i]
                if ty not in names:
                    names[ty] = b.struct_name()
                    w = names[ty]
                    b.add_struct(c, "struct %s { %s v; %s(%s x) : v(x) {} };" % (w, ty, w, ty))
                _param_edit(b, c, i, names[ty])
                _ctor_calls(b, c, i, names[ty])
            emit((1, k, 0), "wrapval %s all ctor" % c.name, b)
        for i in idx[:-1] if idx else []:
            if i + 1 not in idx:
                continue
            if fill_ok:
                b = _Build(src, text)
                w = b.struct_name()
                b.add_struct(c, "struct %s { unsigned __int64 a; unsigned __int64 b; };" % w)
                _param_edit(b, c, i, w, 2)
                if _fill_calls(b, c, i, w, ("a", "b"), 2):
                    emit((2, k, i), "wrapval %s#%d pair fill" % (c.name, i), b)
        for i in idx:
            if fill_ok:
                ty = types[i]
                b = _Build(src, text)
                w = b.struct_name()
                b.add_struct(c, "struct %s { %s v; };" % (w, ty))
                _param_edit(b, c, i, w)
                if _fill_calls(b, c, i, w, ("v",)):
                    emit((3, k, i), "wrapval %s#%d fill" % (c.name, i), b)
        for i in idx[:-1] if idx else []:
            if i + 1 not in idx:
                continue
            b = _Build(src, text)
            w = b.struct_name()
            b.add_struct(c, "struct %s { unsigned __int64 a; unsigned __int64 b; %s(unsigned __int64 x, "
                            "unsigned __int64 y) : a(x), b(y) {} };" % (w, w))
            _param_edit(b, c, i, w, 2)
            _ctor_calls(b, c, i, w, 2)
            emit((4, k, i), "wrapval %s#%d pair ctor" % (c.name, i), b)
        if len(idx) >= 2 and fill_ok:
            b = _Build(src, text)
            names = {}
            ok = True
            for i in idx:
                ty = types[i]
                if ty not in names:
                    names[ty] = b.struct_name()
                    b.add_struct(c, "struct %s { %s v; };" % (names[ty], ty))
                _param_edit(b, c, i, names[ty])
            # one fill per call and parameter
            for i in idx:
                ok = ok and _fill_calls(b, c, i, names[types[i]], ("v",))
            if ok:
                emit((5, k, 0), "wrapval %s all fill" % c.name, b)
    for k, c in enumerate(rel):
        ptypes = [_ptr_type(T, p) for p in c.params]
        for i in [i for i, t in enumerate(ptypes) if t]:
            ty = ptypes[i]
            b = _Build(src, text)
            w = b.struct_name()
            b.add_struct(c, "struct %s { %s v; %s(%s x) : v(x) {} };" % (w, ty, w, ty))
            _param_edit_ptr(b, c, i, w)
            _ctor_calls(b, c, i, w)
            emit((6, k, i), "wrapval %s#%d ptr ctor" % (c.name, i), b)
            b = _Build(src, text)
            w = b.struct_name()
            mk = "Make" + w
            b.add_struct(c, "struct %s { %s v; };\n__forceinline %s %s(%s x) { %s r; r.v = x; return r; }"
                         % (w, ty, w, mk, ty, w))
            _param_edit_ptr(b, c, i, w)
            _ctor_calls(b, c, i, mk)
            emit((7, k, i), "wrapval %s#%d ptr make" % (c.name, i), b)
            if _fill_ok(src, c, T):
                b = _Build(src, text)
                w = b.struct_name()
                b.add_struct(c, "struct %s { %s v; };" % (w, ty))
                _param_edit_ptr(b, c, i, w)
                if _fill_calls(b, c, i, w, ("v",)):
                    emit((8, k, i), "wrapval %s#%d ptr fill" % (c.name, i), b)
    out.sort(key=lambda x: x[0])
    return [(l, t) for _, l, t in out[:_MAX]]
