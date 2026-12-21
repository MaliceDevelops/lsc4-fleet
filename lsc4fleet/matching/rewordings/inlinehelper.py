"""inlinehelper: a piece of the function moves into a new `static __forceinline` helper the function calls.

    inlinehelper call NAME@N    one call expression -> helper with one parameter per argument (plus the object for a
                                member or virtual call); the parameter types come from the callee's declaration
    inlinehelper call NAME all@N  every call to that callee
    inlinehelper set ARR@N      `ARR[a + b] op= x;` -> helper over the index parts (`set1` takes the index whole);
                                `all` = every store of the same shape
    inlinehelper get F@N        a field read through a typed local pointer -> free getter (`all` = every read of it)
    inlinehelper stmt@N         one expression statement -> helper over its typed free locals (by reference when assigned)
    inlinehelper init NAME@N    a declaration's initialiser -> helper returning the value
    inlinehelper block@N        an if / loop / run of 2-6 statements -> helper over its free locals (by reference when
                                assigned); never one that returns/gotos out, or breaks/continues out of itself, or
                                declares a name used after it (`blockK@N` = a run of K statements)

Built from the 28 'inline-helper' steps of the atoms study (13 of which closed a function by that edit alone): a virtual
call wrapped as GetAmount(conv, a, b, c), `g[x * 12 + v] |= 2` as SetBit2(x * 12, v), a field read through a getter.
Skipped: anything that names something we cannot find a declaration for (members used without an object, macros), locals
whose type the file does not state, `this`, lambdas, new/delete. match.py's EXACT is the judge of the rest.

Copied from the C++ repo's tools/rewordings/inlinehelper.py.
"""
from lsc4fleet.matching import rewordings

WALK = rewordings.walk
SCALARS = {"unsigned", "signed", "int", "char", "short", "long", "float", "double", "__int64", "bool", "void", "size_t"}
REJECT = {"qualified_identifier", "this", "lambda_expression", "new_expression", "delete_expression",
          "template_function", "goto_statement", "labeled_statement", "co_await_expression", "throw_expression"}
CAPS = {"call": 8, "set": 6, "get": 4, "stmt": 8, "init": 4, "block": 10}
LOOPS = ("for_statement", "while_statement", "do_statement")
JUMPS = ("return_statement", "goto_statement", "labeled_statement", "break_statement", "continue_statement")


def _inner(d):
    while d is not None and d.type not in ("identifier", "field_identifier"):
        nxt = d.child_by_field_name("declarator")
        if nxt is None and d.type == "reference_declarator" and d.named_child_count:
            nxt = d.named_children[0]
        d = nxt
    return d


def _ref_locals(src, fn):
    """{name: type without the &} for the function's local reference declarations (`T * & r = x;`)."""
    out = {}
    for n in WALK(fn):
        if n.type == "declaration" and n.child_by_field_name("type") is not None:
            for i, c in enumerate(n.children):
                if n.field_name_for_child(i) == "declarator":
                    t, x, ref = " ".join(src.text_of(n.child_by_field_name("type")).split()), c, False
                    while x is not None and x.type in ("init_declarator", "pointer_declarator", "reference_declarator"):
                        if x.type == "pointer_declarator":
                            t += "*"
                        elif x.type == "reference_declarator":
                            ref = True
                        x = x.child_by_field_name("declarator") or (x.named_children[0] if x.named_child_count and
                                                                    x.type == "reference_declarator" else None)
                    if ref and x is not None and x.type == "identifier":
                        out[src.text_of(x)] = t
    return out


def _fn_declarator(d):
    """(function_declarator, number of pointer stars on the return type) under a declarator, else (None, 0)."""
    stars = 0
    while d is not None and d.type in ("pointer_declarator", "reference_declarator"):
        stars += d.type == "pointer_declarator"
        d = d.child_by_field_name("declarator")
    if d is not None and d.type == "function_declarator":
        return d, stars
    return None, 0


def _declared(src, node):
    """name -> (return type, parameter_list node) for the function declarations of a node (declaration, function_definition,
    field_declaration)."""
    T = src.text_of
    out = {}
    t = node.child_by_field_name("type")
    if t is None:
        return out
    for i, c in enumerate(node.children):
        if node.field_name_for_child(i) != "declarator":
            continue
        fd, stars = _fn_declarator(c)
        if fd is None:
            continue
        name = fd.child_by_field_name("declarator")
        if name is None or name.type not in ("identifier", "field_identifier"):
            continue
        out[T(name)] = (" ".join(T(t).split()) + "*" * stars, fd.child_by_field_name("parameters"))
    return out


def _world(src, fn):
    """funcs {name: (ret, params)}, methods {(struct, name): (ret, params)}, tops (names visible everywhere)."""
    T = src.text_of
    funcs, methods, tops = {}, {}, set()
    stack = [src.root]
    while stack:
        n = stack.pop()
        if n.type in ("declaration", "function_definition"):
            funcs.update(_declared(src, n))
            for i, c in enumerate(n.children):
                if n.field_name_for_child(i) == "declarator":
                    d = _inner(c)
                    if d is not None:
                        tops.add(T(d))
        elif n.type == "enumerator":
            nm = n.child_by_field_name("name")
            if nm is not None:
                tops.add(T(nm))
        elif n.type in ("struct_specifier", "class_specifier") and n.child_by_field_name("body") is not None:
            nm = n.child_by_field_name("name")
            for f in n.child_by_field_name("body").named_children:
                if f.type in ("field_declaration", "function_definition"):
                    for k, v in _declared(src, f).items():
                        methods[(T(nm) if nm is not None else "", k)] = v
        if n.type in ("compound_statement", "parameter_list", "field_declaration_list"):
            continue
        stack.extend(n.children)
    tops |= set(funcs)
    return funcs, methods, tops


def _members(src, fn):
    """(member names, offset of the closing brace) of the struct whose method fn defines out of line, else (set(), None)."""
    T = src.text_of
    d = fn.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator"):
        d = d.child_by_field_name("declarator")
    if d is None or d.type != "function_declarator":
        return set(), None
    q = d.child_by_field_name("declarator")
    if q is None or q.type != "qualified_identifier" or q.child_by_field_name("scope") is None:
        return set(), None
    scope = T(q.child_by_field_name("scope"))
    stack = [src.root]
    while stack:
        n = stack.pop()
        if n.type in ("struct_specifier", "class_specifier") and n.child_by_field_name("body") is not None:
            nm = n.child_by_field_name("name")
            if nm is not None and T(nm) == scope:
                body = n.child_by_field_name("body")
                names = set()
                for f in body.named_children:
                    if f.type in ("field_declaration", "function_definition"):
                        for i, c in enumerate(f.children):
                            if f.field_name_for_child(i) == "declarator":
                                x = _inner(c)
                                if x is not None:
                                    names.add(T(x))
                return names, src.span(body)[1] - 1
        if n.type in ("compound_statement", "parameter_list", "field_declaration_list"):
            continue
        stack.extend(n.children)
    return set(), None


def _local_names(src, fn):
    T = src.text_of
    names = set()
    for n in WALK(fn):
        if n.type in ("declaration", "parameter_declaration", "optional_parameter_declaration"):
            for i, c in enumerate(n.children):
                if n.field_name_for_child(i) == "declarator":
                    d = _inner(c)
                    if d is not None:
                        names.add(T(d))
    return names


def _param_texts(src, params, n):
    """n declarations of the callee's first n parameters with fresh names p0.., or None if that cannot be done."""
    T = src.text_of
    ps = [p for p in params.named_children if p.type != "comment"]
    if len(ps) == 1 and T(ps[0]).strip() == "void":
        ps = []
    if n > len(ps):
        return None
    out = []
    for i, p in enumerate(ps[:n]):
        if p.type != "parameter_declaration":
            return None
        d = p.child_by_field_name("declarator")
        if d is not None and any(x.type == "function_declarator" for x in WALK(d)):
            return None
        name = _inner(d) if d is not None else None
        a, b = src.span(p)
        if name is not None:
            x, y = src.span(name)
            out.append(src.text[a:x] + "p%d" % i + src.text[y:b])
        else:
            out.append(src.text[a:b] + " p%d" % i)
    return out


def _base_struct(t):
    return t.replace("const", "").replace("*", "").strip() if t else None


def _is_write(n):
    cur = n
    while cur.parent is not None:
        p = cur.parent
        if p.type == "assignment_expression" and p.child_by_field_name("left") == cur:
            return True
        if p.type == "update_expression":
            return True
        if p.type == "pointer_expression" and p.text[:1] == b"&":
            return True
        if p.type in ("field_expression", "subscript_expression") and p.child_by_field_name("argument") == cur:
            cur = p
        elif p.type == "parenthesized_expression":
            cur = p
        else:
            return False
    return False


NARROW = {"short", "unsigned short", "char", "unsigned char", "signed char", "bool", "signed short", "__int8", "__int16"}


def _promoted(t):
    """The type an index part has after the usual promotions: a narrow integer is an int (a `unsigned short` parameter would
    add a zero-extension the original `int` helper did not have)."""
    return "int" if t in NARROW else t


def _ancestors(n):
    n = n.parent
    while n is not None:
        yield n
        n = n.parent


def _by_value(t):
    return t.endswith("*") or all(w in SCALARS for w in t.replace("unsigned", "unsigned ").split()) or "vector" in t


class _Ctx:
    def __init__(self, ctx):
        self.c = ctx
        self.src = ctx.src
        self.T = ctx.T
        self.funcs, self.methods, self.tops = _world(ctx.src, ctx.fn)
        self.locs = _local_names(ctx.src, ctx.fn)
        self.reflocs = _ref_locals(ctx.src, ctx.fn)
        self.typed = dict(ctx.types[1], **self.reflocs)
        self.members, self.struct_end = _members(ctx.src, ctx.fn)
        self.member_ok, self.used_member = False, False
        self.at = ctx.src.span(ctx.fn)[0]
        self.out = {"call": [], "set": [], "get": [], "stmt": [], "init": [], "block": []}

    def put(self, kind, label, helper, pairs):
        self.out[kind].append((label, [((self.at, self.at), helper + "\n")] + pairs))

    # form 1 -------------------------------------------------------------------------------------------------------
    def calls(self):
        T = self.T
        sites = {}
        for n in self.c.nodes:
            if n.type != "call_expression":
                continue
            f = n.child_by_field_name("function")
            args = [a for a in n.child_by_field_name("arguments").named_children if a.type != "comment"]
            if any(a.type in REJECT for a in args):
                continue
            obj = None
            if f.type == "identifier" and T(f) not in self.locs and T(f) in self.funcs:
                key, (ret, params) = ("", T(f)), self.funcs[T(f)]
            elif f.type == "field_expression":
                base = f.child_by_field_name("argument")
                st = _base_struct(self.c.type_of(base))
                nm = T(f.child_by_field_name("field"))
                if st is None or (st, nm) not in self.methods:
                    continue
                ret, params = self.methods[(st, nm)]
                key, obj = (st, nm), (base, T(f.child_by_field_name("operator")), st)
            else:
                continue
            ps = _param_texts(self.src, params, len(args)) if params is not None else None
            if ps is None:
                continue
            sites.setdefault(key, []).append((n, f, args, obj, ret, ps))
        for key, group in sites.items():
            name = key[1]
            made = []
            for n, f, args, obj, ret, ps in group:
                hn = "IhCall_%s_%d" % (name, len(args))
                ptxt = list(ps)
                if obj is not None:
                    base, op, st = obj
                    ptxt.insert(0, "%s %so" % (st, "* " if op == "->" else "& "))
                    callee = "o%s%s" % (op, name)
                else:
                    callee = name
                call = "%s(%s)" % (callee, ", ".join("p%d" % i for i in range(len(args))))
                helper = "static __forceinline %s %s(%s) {\n%s%s;\n}" % (
                    ret, hn, ", ".join(ptxt), "" if ret == "void" else "return ", call)
                newargs = ([self.T(obj[0])] if obj else []) + [T(a) for a in args]
                made.append((n, helper, "%s(%s)" % (hn, ", ".join(newargs)), len(args)))
            by_helper = {}
            for m in made:
                by_helper.setdefault(m[1], []).append(m)
            for helper, ms in by_helper.items():
                if len(ms) > 1:
                    self.put("call", "inlinehelper call %s all@%d" % (name, self.src.span(ms[0][0])[0]), helper,
                             [(m[0], m[2]) for m in ms])
            for n, helper, new, _ in made:
                self.put("call", "inlinehelper call %s@%d" % (name, self.src.span(n)[0]), helper, [(n, new)])

    # form 2 -------------------------------------------------------------------------------------------------------
    def stores(self):
        T = self.T
        groups = {}
        for n in self.c.nodes:
            if n.type != "expression_statement" or n.named_child_count != 1:
                continue
            e = n.named_children[0]
            if e.type != "assignment_expression":
                continue
            left, rhs = e.child_by_field_name("left"), e.child_by_field_name("right")
            if left.type != "subscript_expression":
                continue
            arr = left.child_by_field_name("argument")
            idx = left.child_by_field_name("indices")
            if arr.type != "identifier" or T(arr) in self.locs or T(arr) not in self.tops:
                continue
            if idx is None or idx.named_child_count != 1 or rhs.type in REJECT:
                continue
            ix = idx.named_children[0]
            op = T(e.child_by_field_name("operator"))
            if rhs.type == "number_literal":
                rtype, rpar = None, None
            else:
                rtype = self.c.type_of(rhs)
                if rtype is None:
                    continue
                rpar = T(rhs)
            for split in (True, False):
                if split:
                    if ix.type != "binary_expression" or T(ix.child_by_field_name("operator")) != "+":
                        continue
                    parts = [ix.child_by_field_name("left"), ix.child_by_field_name("right")]
                else:
                    parts = [ix]
                ptypes = [_promoted(self.c.type_of(p) or "int") for p in parts]
                key = (T(arr), op, T(rhs) if rpar is None else None, rtype, tuple(ptypes), split)
                groups.setdefault(key, []).append((n, parts, rpar))
        count = 0
        for key, sites in sorted(groups.items(), key=lambda kv: (not kv[0][5], -len(kv[1]))):
            arr, op, lit, rtype, ptypes, split = key
            params = ["%s i%d" % (t, i) for i, t in enumerate(ptypes)]
            if lit is None:
                params.append("%s v" % rtype)
            idx = " + ".join("i%d" % i for i in range(len(ptypes)))
            hn = "IhSet%d" % count
            count += 1
            helper = "static __forceinline void %s(%s) {\n%s[%s] %s %s;\n}" % (
                hn, ", ".join(params), arr, idx, op, lit if lit is not None else "v")

            def newtext(s):
                a = [self.T(p) for p in s[1]] + ([s[2]] if s[2] is not None else [])
                return "%s(%s);" % (hn, ", ".join(a))
            tag = "set" if split else "set1"
            if len(sites) > 1:
                self.put("set", "inlinehelper %s %s all@%d" % (tag, arr, self.src.span(sites[0][0])[0]), helper,
                         [(s[0], newtext(s)) for s in sites])
            for s in sites[:2]:
                self.put("set", "inlinehelper %s %s@%d" % (tag, arr, self.src.span(s[0])[0]), helper,
                         [(s[0], newtext(s))])

    # form 3 -------------------------------------------------------------------------------------------------------
    def getters(self):
        T = self.T
        groups = {}
        for n in self.c.nodes:
            if n.type != "field_expression" or T(n.child_by_field_name("operator")) != "->":
                continue
            base = n.child_by_field_name("argument")
            if base.type != "identifier" or T(base) not in self.typed or _is_write(n):
                continue
            st, ft = self.typed[T(base)], self.c.type_of(n)
            if ft is None or not st.endswith("*") or "[" in ft:
                continue
            groups.setdefault((_base_struct(st), st, T(n.child_by_field_name("field")), ft), []).append(n)
        for (sname, st, field, ft), sites in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            hn = "IhGet_%s" % field
            helper = "static __forceinline %s %s(%s p) {\nreturn p->%s;\n}" % (ft, hn, st, field)

            def new(n):
                return "%s(%s)" % (hn, T(n.child_by_field_name("argument")))
            same = [s for s in sites if self.typed[T(s.child_by_field_name("argument"))] == st]
            if len(same) > 1:
                self.put("get", "inlinehelper get %s all@%d" % (field, self.src.span(same[0])[0]), helper,
                         [(s, new(s)) for s in same])
            for s in same[:2]:
                self.put("get", "inlinehelper get %s@%d" % (field, self.src.span(s)[0]), helper, [(s, new(s))])

    # form 4 -------------------------------------------------------------------------------------------------------
    def _free(self, node, skip=()):
        """(parameter names in order, written set) of the free locals of a node; None when something is unknown."""
        T = self.T
        names, written = [], set()
        for n in WALK(node):
            if n.type in REJECT:
                return None
            if n.type != "identifier" or T(n) in skip:
                continue
            nm = T(n)
            if nm in self.locs:
                if nm not in self.typed:
                    return None
                if nm not in names:
                    names.append(nm)
            elif self.member_ok and nm in self.members:
                self.used_member = True
                continue
            elif nm not in self.tops and not nm.startswith("__"):
                return None
            else:
                continue
            if _is_write(n):
                written.add(nm)
        return names, written

    def _params(self, names, written):
        out = []
        for nm in names:
            t = self.typed[nm]
            if nm in written or nm in self.reflocs or not _by_value(t):
                out.append("%s & %s" % (t, nm))
            else:
                out.append("%s %s" % (t, nm))
        return ", ".join(out)

    def stmts(self):
        T = self.T
        cands = []
        for n in self.c.nodes:
            if n.type == "expression_statement" and n.named_child_count == 1:
                e = n.named_children[0]
                if e.type not in ("assignment_expression", "call_expression", "update_expression"):
                    continue
                size = sum(1 for _ in WALK(e))
                fr = self._free(e)
                if size < 5 or fr is None or not fr[0]:
                    continue
                cands.append((size, "stmt", n, e, fr, None))
            elif n.type == "declaration":
                inits = [c for c in n.named_children if c.type == "init_declarator"]
                if len(inits) != 1 or n.child_by_field_name("type") is None:
                    continue
                val = inits[0].child_by_field_name("value")
                nm, t = rewordings._declared_type(self.src, n.child_by_field_name("type"),
                                                  inits[0].child_by_field_name("declarator"))
                if val is None or t is None or val.type in ("initializer_list", "argument_list", "identifier",
                                                           "number_literal") or inits[0].child_by_field_name(
                        "declarator").type == "reference_declarator":
                    continue
                size = sum(1 for _ in WALK(val))
                fr = self._free(val, skip=(nm,))
                if size < 4 or fr is None or not fr[0]:
                    continue
                cands.append((size, "init", n, val, fr, (nm, t)))
        cands.sort(key=lambda c: -c[0])
        k = 0
        for size, kind, n, e, (names, written), decl in cands:
            args = ", ".join(names)
            hn = "Ih%s%d" % ("Stmt" if kind == "stmt" else "Init", k)
            k += 1
            if kind == "stmt":
                helper = "static __forceinline void %s(%s) {\n%s\n}" % (hn, self._params(names, written), T(n))
                self.put("stmt", "inlinehelper stmt@%d" % self.src.span(n)[0], helper, [(n, "%s(%s);" % (hn, args))])
            else:
                helper = "static __forceinline %s %s(%s) {\nreturn %s;\n}" % (decl[1], hn, self._params(names, written),
                                                                              T(e))
                self.put("init", "inlinehelper init %s@%d" % (decl[0], self.src.span(n)[0]), helper,
                         [(e, "%s(%s)" % (hn, args))])

    # form 5 -------------------------------------------------------------------------------------------------------
    def _jumps_out(self, block):
        for n in WALK(block):
            if n.type in ("return_statement", "goto_statement", "labeled_statement"):
                return True
            if n.type in ("break_statement", "continue_statement"):
                p = n.parent
                while p is not None and p != block.parent:
                    if p.type in LOOPS or (p.type == "switch_statement" and n.type == "break_statement"):
                        break
                    p = p.parent
                else:
                    return True
                if p is None or p == block.parent:
                    return True
        return False

    def _used_after(self, name, b, fnend):
        T = self.T
        return any(T(n) == name and b <= self.src.span(n)[0] < fnend for n in self.c.nodes if n.type == "identifier")

    def _norm(self, run, a, b, decls, names):
        """The text of a run with its declared names and its free locals renamed by order of first appearance."""
        ren = {}
        order = []
        for k in run:
            for n in WALK(k):
                if n.type == "identifier":
                    nm = self.T(n)
                    if (nm in decls or nm in names) and nm not in order:
                        order.append(nm)
        for i, nm in enumerate(order):
            ren[nm] = "%s%d" % ("D" if nm in decls else "P", i)
        reps = sorted((self.src.span(n) + (ren[self.T(n)],) for k in run for n in WALK(k)
                       if n.type == "identifier" and self.T(n) in ren), reverse=True)
        t = self.src.text[a:b]
        for x, y, r in reps:
            t = t[:x - a] + r + t[y - a:]
        return " ".join(t.split())

    def blocks(self):
        T = self.T
        cands = []
        fnspan = self.src.span(self.c.fn)
        for comp in self.c.nodes:
            if comp.type != "compound_statement":
                continue
            kids = [k for k in comp.named_children if k.type != "comment"]
            for i in range(len(kids)):
                for j in range(i, min(len(kids), i + 6)):
                    run = kids[i:j + 1]
                    if len(kids) == len(run) and comp.parent is not None and comp.parent.type == "function_definition":
                        continue
                    if len(run) == 1 and run[0].type not in ("if_statement",) + LOOPS:
                        continue
                    if any(k.type in ("compound_statement", "switch_statement") for k in run) and len(run) > 1:
                        continue
                    cands.append((run, len(kids) == len(run)))
        scored = []
        self.member_ok = bool(self.members)
        for run, whole in cands:
            a, b = self.src.span(run[0])[0], self.src.span(run[-1])[1]
            size = sum(1 for k in run for _ in WALK(k))
            if size < 10 or size > 300:
                continue
            if size > 160 and not whole:
                continue
            decls = {}
            for k in run:
                for n in WALK(k):
                    if n.type == "declaration":
                        for i, c in enumerate(n.children):
                            if n.field_name_for_child(i) == "declarator":
                                d = _inner(c)
                                if d is not None:
                                    decls[T(d)] = (n, c, k)
            if any(self._jumps_out(k) for k in run):
                continue
            self.used_member = False
            fr = self._free_run(run, set(decls))
            if fr is None:
                continue
            member = self.used_member
            if not fr[0] and not member:
                continue
            esc = [d for d in decls if self._used_after(d, b, fnspan[1])]
            ret = None
            if esc:
                if len(esc) > 1:
                    continue
                dn, dc, dk = decls[esc[0]]
                if dn not in run or dc.type not in ("identifier", "pointer_declarator", "init_declarator"):
                    continue
                if len([c for c in dn.named_children if c.type in ("init_declarator", "identifier",
                                                                    "pointer_declarator")]) != 1:
                    continue
                nm, t = rewordings._declared_type(self.src, dn.child_by_field_name("type"), dc)
                if nm != esc[0] or t is None or "[" in t or "&" in t:
                    continue
                ret = (nm, t)
            names, written = fr
            loop = any(p.type in LOOPS for p in _ancestors(run[0]))
            dead = set() if loop else {nm for nm in written if not self._used_after(nm, b, fnspan[1])}
            scored.append(dict(size=size, n=len(run), a=a, b=b, run=run, names=names, written=written - dead,
                               decls=set(decls), ret=ret, member=member, whole=whole,
                               key=None))
        for sc in scored:
            sc["key"] = (self._norm(sc["run"], sc["a"], sc["b"], sc["decls"], sc["names"]),
                         tuple(self.typed[nm] for nm in sc["names"]), tuple(nm in sc["written"] for nm in sc["names"]),
                         sc["ret"][1] if sc["ret"] else None, sc["member"])
        groups = {}
        for sc in scored:
            groups.setdefault(sc["key"], []).append(sc)
        # likeliest first: repeated shapes, whole if/loops, then runs; small before large
        order = []
        for key, g in groups.items():
            g.sort(key=lambda c: c["a"])
            keep, end = [], -1
            for c in g:
                if c["a"] >= end:
                    keep.append(c)
                    end = c["b"]
            if len(keep) > 1:
                order.append((0, -len(keep), keep[0]["a"], keep))
        for sc in scored:
            order.append((1 if sc["n"] == 1 and sc["size"] <= 160 else 2 if sc["whole"] or sc["n"] == 1 else 3, abs(sc["size"] - 30),
                          sc["a"], [sc]))
        order.sort(key=lambda o: o[:3])
        k = 0
        for tier, _, _, sites in order:
            sc = sites[0]
            hn = "IhBlock%d" % k
            k += 1
            body = self.src.text[sc["a"]:sc["b"]]
            if sc["ret"]:
                helper = "%s %s(%s) {\n%s\nreturn %s;\n}" % (sc["ret"][1], hn, self._params(sc["names"], sc["written"]),
                                                              body, sc["ret"][0])
            else:
                helper = "void %s(%s) {\n%s\n}" % (hn, self._params(sc["names"], sc["written"]), body)
            helper = "__forceinline " + helper if sc["member"] else "static __forceinline " + helper
            pairs = []
            for st in sites:
                call = "%s(%s)" % (hn, ", ".join(st["names"]))
                if st["ret"]:
                    call = "%s %s = %s" % (st["ret"][1], st["ret"][0], call)
                pairs.append(((st["a"], st["b"]), call + ";"))
            label = "inlinehelper block%s%s@%d" % ("" if sc["n"] == 1 else str(sc["n"]), " all" if len(sites) > 1 else "",
                                                   sc["a"])
            if sc["member"]:
                if self.struct_end is None:
                    continue
                self.out["block"].append((label, [((self.struct_end, self.struct_end), helper + "\n")] + pairs))
            else:
                self.put("block", label, helper, pairs)

    def _free_run(self, run, decls):
        names, written = [], set()
        for k in run:
            r = self._free(k, skip=decls)
            if r is None:
                return None
            for nm in r[0]:
                if nm not in names:
                    names.append(nm)
            written |= r[1]
        return names, written


def _function(ctx, scale=2, kinds=("call", "set", "get", "stmt", "init")):
    top = ctx.fn.parent
    if top is None or top.type != "translation_unit" and not (top.type == "linkage_specification" or
                                                               top.type == "declaration_list"):
        return
    st = _Ctx(ctx)
    forms = [st.blocks] if kinds == ("block",) else [st.calls, st.stores, st.getters, st.stmts]
    for form in forms:
        try:
            form()
        except (AttributeError, TypeError, IndexError):
            pass
    ordered = []
    for kind in kinds:
        ordered += st.out[kind][:CAPS[kind] * scale]
    seen = set()
    for label, pairs in ordered:
        if label not in seen:
            seen.add(label)
            ctx.edit(label, pairs)


def edits(text, addr, sym=None, kinds=("call", "set", "get", "stmt", "init")):
    src = rewordings.Source(text)
    if src.function(addr, sym) is None:
        return []
    ctxs = rewordings.contexts(text, addr, sym)
    out = []
    for i, ctx in enumerate(ctxs[:4]):                   # the target first, then the helpers inlined into it
        _function(ctx, 2 if i == 0 else 1, kinds)
        out += ctx.out
    return out
