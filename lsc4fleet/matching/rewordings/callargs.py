"""callargs: a call's arguments get names before the call (REGALLOC-STUDY fixes 82248EA0, 82480010, 82417010).

  'Sub(self, &g, p->f);'  ->  'int ca2 = p->f; G* ca1 = &g; Sub(self, ca1, ca2);'

For each call that is evaluated unconditionally at the start of its statement (an expression statement, the right
side of an assignment, a declaration's initializer, a return value, the first operand of an 'if' condition), every
argument that is not a plain local, parameter or number gets one local declared directly before the statement, in
one edit. Variants (labels, likeliest first):
  all / all rtl      every such argument, declared in left-to-right / right-to-left order
  all reuse          the same, and a later '&X' passed to a call in the same block uses the named pointer too
  addr / value       only the '&x' arguments / only the others
  argN               one argument alone (when there are 2 or 3)
A type comes from the callee's prototype in the file, else from the file's own types (ctx.type_of; '&g' of 'T g' is
'T*', an array 'T g[]' decays to 'T*'). An argument of unknown type is skipped.

  globals            'T* p_g = &g;' at the top of the function for every scalar/struct global it reads or takes the
                     address of; every use goes through the pointer (821E3FB0's fix).  'globals all' also takes the
                     one-dimensional arrays ('T* p_g = g;'), 'globals gX' one global alone (2 to 4 globals).
"""
import re

from lsc4fleet.matching import rewordings


_T_OK_PARENTS = {"parenthesized_expression", "cast_expression", "unary_expression", "pointer_expression",
                 "condition_clause", "comma_expression"}
_STATEMENTS = {"expression_statement", "return_statement", "declaration", "if_statement", "switch_statement"}
_SKIP_CALLEES = {"sqrtf", "fabsf", "fabs", "sqrt", "sinf", "cosf", "tanf", "atan2f", "floorf", "ceilf", "fmodf",
                 "powf", "memcpy", "memset", "memmove", "strlen", "strcmp", "strcpy"}
_MAX = 60


# ------------------------------------------------------------------------------------------------ file tables
def _decl_type(src, node, d):
    """(name, type text, array dims) of one declarator of a declaration/parameter: the qualifiers and type before the
    declarator, then one '*' per pointer level; None name for what we cannot express."""
    T = src.text_of
    quals = [T(c) for c in node.children if c.type in ("type_qualifier",)]
    base = " ".join(" ".join(quals + [T(node.child_by_field_name("type"))]).split())
    stars, dims = "", 0
    while d is not None:
        if d.type == "init_declarator":
            d = d.child_by_field_name("declarator")
        elif d.type in ("pointer_declarator", "abstract_pointer_declarator"):
            if any(c.type == "type_qualifier" for c in d.children):
                return None, None, 0
            stars += "*"
            d = d.child_by_field_name("declarator")
        elif d.type in ("array_declarator", "abstract_array_declarator"):
            dims += 1
            d = d.child_by_field_name("declarator")
        elif d.type in ("identifier", "field_identifier"):
            return T(d), base + stars, dims
        elif d is None:
            break
        else:
            return None, None, 0
    return "", base + stars, dims                      # abstract (unnamed parameter)


def _tables(src):
    """({global name: (type, dims)} for 'extern T g;' without initializer and not volatile,
        {function/method name: [parameter type lists]})."""
    T = src.text_of
    globs, protos, bad = {}, {}, set()
    for n in rewordings.walk(src.root):
        if n.type in ("declaration", "field_declaration") and n.child_by_field_name("type") is not None:
            decls = [c for i, c in enumerate(n.children) if n.field_name_for_child(i) == "declarator"]
            for d in decls:
                fd = d
                while fd is not None and fd.type in ("pointer_declarator", "reference_declarator"):
                    fd = fd.child_by_field_name("declarator") if fd.child_by_field_name("declarator") is not None else None
                if fd is not None and fd.type == "function_declarator":
                    _add_proto(src, fd, protos)
                elif n.type == "declaration" and n.parent is not None and n.parent.type == "translation_unit":
                    name, t, dims = _decl_type(src, n, d)
                    texts = [T(c) for c in n.children if c.type in ("storage_class_specifier", "type_qualifier")]
                    if (not name or d.type == "init_declarator" or "extern" not in texts or "volatile" in texts
                            or dims > 1 or "(" in (t or "")):
                        if name:
                            bad.add(name)
                        continue
                    globs[name] = (t, dims)
        elif n.type == "function_definition":
            fd = n.child_by_field_name("declarator")
            while fd is not None and fd.type in ("pointer_declarator", "reference_declarator"):
                fd = fd.child_by_field_name("declarator")
            if fd is not None and fd.type == "function_declarator":
                _add_proto(src, fd, protos)
    for b in bad:
        globs.pop(b, None)
    return globs, protos


def _add_proto(src, fd, protos):
    T = src.text_of
    nm = fd.child_by_field_name("declarator")
    if nm is None or nm.type not in ("identifier", "field_identifier", "qualified_identifier"):
        return
    name = T(nm).split("::")[-1]
    params = fd.child_by_field_name("parameters")
    if params is None:
        return
    types = []
    for p in params.named_children:
        if p.type == "variadic_parameter":
            types.append(None)
            break
        if p.type != "parameter_declaration" or p.child_by_field_name("type") is None:
            types.append(None)
            continue
        d = p.child_by_field_name("declarator")
        if d is not None and ("&" in T(d) or "(" in T(d)):
            types.append(None)
            continue
        _, t, dims = _decl_type(src, p, d)
        types.append(t if t and not dims and t != "void" else None)
    if types == [None] and T(params).replace(" ", "") == "(void)":
        types = []
    protos.setdefault(name, []).append(types)


def _declared_names(fn):
    """Every name a declaration or parameter of fn declares."""
    out = set()
    for n in rewordings.walk(fn):
        if n.type in ("parameter_declaration", "declaration"):
            for i, c in enumerate(n.children):
                if n.field_name_for_child(i) == "declarator":
                    d = c
                    while d is not None and d.type != "identifier":
                        nd = d.child_by_field_name("declarator")
                        if nd is None:
                            nd = next((x for x in d.named_children if x.type in (
                                "identifier", "pointer_declarator", "array_declarator", "reference_declarator",
                                "parenthesized_declarator", "function_declarator")), None)
                        d = nd
                    if d is not None:
                        out.add(d.text.decode())
    return out


# ------------------------------------------------------------------------------------------------ the pass
class _Pass:
    def __init__(self, ctx, globs, protos, text):
        self.ctx, self.globs, self.protos, self.text = ctx, globs, protos, text
        self.T = ctx.T
        self.locals = _declared_names(ctx.fn)
        k = ""
        while re.search(r"\bca%s\d+\b|\bp_" % k, text) and k.count("x") < 3:
            k += "x"
        self.prefix = "ca" + k
        self.found = []                                  # (priority, label, text)
        self.cands = []                                  # (statement, eligible args, builder) for 'same'
        self.stmts = []                                  # (statement, pairs of its 'all' edit) for 'every'

    def emit(self, prio, label, pairs):
        n = len(self.ctx.out)
        self.ctx.edit(label, pairs)
        if len(self.ctx.out) > n:
            self.found.append((prio, self.ctx.out[-1]))

    # -------------------------------------------------------------------------- helpers
    def effects(self, n):
        return any(x.type in self.ctx.EFFECTS for x in self.ctx.walk(n))

    def indent_of(self, node):
        a = self.ctx.src.span(node)[0]
        ls = self.text.rfind("\n", 0, a) + 1
        m = re.match(r"[ \t]*", self.text[ls:])
        return m.group(0)

    def derive(self, n):
        """The type the file gives an argument expression, else None."""
        T, ctx = self.T, self.ctx
        if n.type == "identifier":
            g = self.globs.get(T(n)) if T(n) not in self.locals else None
            if g is None:
                return None
            t, dims = g
            return t + "*" if dims else t
        if n.type == "pointer_expression" and T(n.child_by_field_name("operator")) == "&":
            o = n.child_by_field_name("argument")
            if o.type == "identifier":
                if T(o) in self.locals:
                    t = ctx.type_of(o)
                    return t + "*" if t else None
                g = self.globs.get(T(o))
                return g[0] + "*" if g and not g[1] else None
            t = ctx.type_of(o)
            return t + "*" if t else None
        return ctx.type_of(n)

    def callee_name(self, call):
        f = call.child_by_field_name("function")
        if f.type == "identifier":
            return self.T(f)
        if f.type == "field_expression":
            return self.T(f.child_by_field_name("field"))
        return None

    def proto(self, call):
        name = self.callee_name(call)
        sigs = self.protos.get(name) or []
        uniq = {tuple(s) for s in sigs}
        return list(next(iter(uniq))) if len(uniq) == 1 else None

    def statement_of(self, call):
        """The statement whose start evaluates call first, else None."""
        T = self.T
        c, p = call, call.parent
        while p is not None:
            t = p.type
            if t == "binary_expression":
                if p.child_by_field_name("right") == c:
                    left = p.child_by_field_name("left")
                    if T(p.child_by_field_name("operator")) in ("&&", "||") or self.effects(left):
                        return None
            elif t == "conditional_expression":
                if p.child_by_field_name("condition") != c:
                    return None
            elif t == "argument_list":
                if any(self.effects(x) for x in p.named_children if x != c):
                    return None
            elif t == "call_expression":
                if p.child_by_field_name("function") == c or self.effects(p.child_by_field_name("function")):
                    return None
            elif t == "assignment_expression":
                if p.child_by_field_name("right") != c or self.effects(p.child_by_field_name("left")):
                    return None
            elif t == "init_declarator":
                if p.child_by_field_name("value") != c:
                    return None
            elif t in _T_OK_PARENTS:
                if t == "comma_expression" and p.child_by_field_name("left") != c:
                    return None
                if t == "unary_expression" and T(p.child_by_field_name("operator")) in ("++", "--"):
                    return None
                if t == "pointer_expression" and T(p.child_by_field_name("operator")) == "&":
                    return None
            elif t in ("expression_statement", "return_statement", "declaration", "switch_statement"):
                return self._stmt_ok(p, c)
            elif t == "if_statement":
                return self._stmt_ok(p, c) if p.child_by_field_name("condition") == c else None
            else:
                return None
            c, p = p, p.parent
        return None

    def _stmt_ok(self, st, child):
        if st.type == "declaration":
            ds = [c for i, c in enumerate(st.children) if st.field_name_for_child(i) == "declarator"]
            if len(ds) != 1 or st.parent is None or st.parent.type != "compound_statement":
                return None
        if st.type == "switch_statement" and st.child_by_field_name("condition") != child:
            return None
        if st.parent is not None and st.parent.type == "for_statement":
            return None
        return st

    # -------------------------------------------------------------------------- argument naming
    def eligible(self, call, i, a, proto):
        """(type) when argument a of call is one we name, else None."""
        T = self.T
        if a.type in ("number_literal", "char_literal", "string_literal", "true", "false", "this", "nullptr",
                      "null", "sizeof_expression", "concatenated_string"):
            return None
        s = a
        while s.type in ("parenthesized_expression", "unary_expression") and s.named_child_count:
            s = s.named_children[-1]
        if s.type in ("number_literal", "char_literal", "string_literal", "true", "false", "nullptr"):
            return None
        if a.type == "identifier" and T(a) in self.locals:
            return None
        if a.has_error or self.effects(a):
            return None
        mine = self.derive(a)
        pt = proto[i] if proto is not None and i < len(proto) else None
        if proto is not None and i >= len(proto) and not (proto and proto[-1] is None):
            return None
        t = pt if pt and pt not in ("void*",) else (mine or pt)
        if not t or any(ch in t for ch in "([&") or t in ("void", "auto"):
            return None
        return t

    def run_calls(self):
        ctx, T = self.ctx, self.T
        for call in [n for n in ctx.nodes if n.type == "call_expression"]:
            f = call.child_by_field_name("function")
            args = call.child_by_field_name("arguments")
            if f is None or args is None or call.has_error or self.effects(f) and not (
                    f.type == "field_expression" and not self.effects(f.child_by_field_name("argument"))):
                continue
            name = self.callee_name(call)
            if name is None or name.startswith("__") or name in _SKIP_CALLEES:
                continue
            if f.type not in ("identifier", "field_expression"):
                continue
            if any(x.type in ctx.EFFECTS for x in ctx.walk(f)):
                continue
            st = self.statement_of(call)
            if st is None:
                continue
            argn = args.named_children
            proto = self.proto(call)
            elig = []
            for i, a in enumerate(argn):
                t = self.eligible(call, i, a, proto)
                if t:
                    elig.append((i, a, t))
            if not elig:
                continue
            # an argument with effects makes the order of everything else matter: then only constant addresses
            if any(self.effects(a) for a in argn):
                elig = [e for e in elig if e[1].type == "pointer_expression" and e[1].named_children[-1].type == "identifier"]
                if not elig:
                    continue
            if st.type == "declaration":
                dn = [c for i, c in enumerate(st.children) if st.field_name_for_child(i) == "declarator"][0]
                dnames = _declared_names(st)
                elig = [e for e in elig if not any(x.type == "identifier" and T(x) in dnames for x in ctx.walk(e[1]))]
                if not elig:
                    continue
            self.offer(st, call, elig)

    def offer(self, st, call, elig):
        ctx, T = self.ctx, self.T
        pos = ctx.src.span(st)[0]
        ind = self.indent_of(st)
        braces = st.parent is None or st.parent.type != "compound_statement"
        def names_for(tag):
            return {i: "%s%s%d" % (self.prefix, tag, i) for i, _, _ in elig}
        names = names_for("")
        isaddr = lambda a: a.type == "pointer_expression" and T(a.child_by_field_name("operator")) == "&"

        def build(sel, order, reuse=False, names=names):
            sel = [e for e in elig if e[0] in sel]
            decls = "".join("%s %s = %s;\n%s" % (t, names[i], T(a), ind) for i, a, t in
                            (sel if order == "ltr" else sel[::-1]))
            pairs = [(a, names[i]) for i, a, _ in sel]
            if braces:
                inner = decls.replace("\n" + ind, "\n" + ind + "    ")
                end = ctx.src.span(st)[1]
                pairs += [((pos, pos), "{\n" + ind + "    " + inner), ((end, end), "\n" + ind + "}")]
            else:
                pairs.append(((pos, pos), decls))
            if reuse:
                extra = self.reuse_pairs(st, [e for e in sel if isaddr(e[1])], names)
                if not extra:
                    return None
                pairs += extra
            return pairs

        allk = {i for i, _, _ in elig}
        n = len(elig)
        if st not in [x[0] for x in self.stmts]:
            self.stmts.append((st, lambda tag: build(allk, "ltr", names=names_for(tag))))
            self.cands.append((st, elig, lambda sel, tag: build(sel, "ltr", names=names_for(tag))))
        rank = 0 if n >= 2 else 1
        base = (rank, -n, pos)
        at = "@%d" % pos
        for variant, order, reuse in (("all reuse", "ltr", True), ("all rtl reuse", "rtl", True),
                                      ("all", "ltr", False), ("all rtl", "rtl", False)):
            if order == "rtl" and n < 2:
                continue
            if reuse and (braces or not any(isaddr(a) for _, a, _ in elig)):
                continue
            p = build(allk, order, reuse)
            if p:
                self.emit(base + (0 if not reuse else -1,), "callargs %s%s" % (variant, at), p)
        addrs = {i for i, a, _ in elig if isaddr(a)}
        vals = allk - addrs
        if addrs and vals:
            self.emit((2, -n, pos), "callargs addr" + at, build(addrs, "ltr"))
            self.emit((2, -n, pos), "callargs value" + at, build(vals, "ltr"))
        if 2 <= n <= 3:
            for i, _, _ in elig:
                self.emit((3, -n, pos), "callargs arg%d%s" % (i, at), build({i}, "ltr"))

    def run_every(self):
        """'every': the 'all' edit of every statement at once (2 or more, not nested in each other)."""
        chosen, pairs = [], []
        for st, mk in sorted(self.stmts, key=lambda x: self.ctx.src.span(x[0])):
            a, b = self.ctx.src.span(st)
            p = mk("s%d_" % len(chosen))
            if p and not any(a < y and x < b for x, y in chosen):
                chosen.append((a, b))
                pairs += p
        if len(chosen) >= 2:
            pos = chosen[0][0]
            self.emit((0, -len(chosen), pos), "callargs every@%d" % pos, pairs)

    def run_same(self):
        """'same': one argument expression passed in several statements is named in each of them."""
        T, groups = self.T, {}
        for st, elig, mk in self.cands:
            for i, a, t in elig:
                groups.setdefault((T(a), t), {}).setdefault(st.start_byte, (st, mk, set()))[2].add(i)
        for (key, _), g in sorted(groups.items(), key=lambda kv: min(self.ctx.src.span(x[0])[0] for x in kv[1].values())):
            if len(g) < 2:
                continue
            chosen, pairs = [], []
            for st, mk, sel in sorted(g.values(), key=lambda x: self.ctx.src.span(x[0])):
                a, b = self.ctx.src.span(st)
                p = mk(sel, "s%d_" % len(chosen))
                if p and not any(a < y and x < b for x, y in chosen):
                    chosen.append((a, b))
                    pairs += p
            if len(chosen) >= 2:
                self.emit((1, -len(chosen), chosen[0][0]), "callargs same@%d" % chosen[0][0], pairs)

    def reuse_pairs(self, st, addrs, names):
        """Later '&X' arguments in the same block become the named pointer too."""
        ctx, T = self.ctx, self.T
        blk = st.parent
        end = ctx.src.span(st)[1]
        pairs = []
        for i, a, t in addrs:
            key = T(a)
            for n in ctx.walk(blk):
                if (n.type == "pointer_expression" and ctx.src.span(n)[0] >= end and T(n) == key
                        and n.parent is not None and n.parent.type == "argument_list"
                        and self.derive(n) == self.derive(a)):
                    pairs.append((n, names[i]))
        return pairs

    # -------------------------------------------------------------------------- globals
    def run_globals(self):
        ctx, T = self.ctx, self.T
        uses = {}
        for n in ctx.nodes:
            if n.type != "identifier" or T(n) in self.locals or T(n) not in self.globs or n.has_error:
                continue
            p = n.parent
            if p is not None and p.type == "call_expression" and p.child_by_field_name("function") == n:
                continue
            if p is not None and p.type in ("sizeof_expression", "declaration", "init_declarator"):
                if p.type == "sizeof_expression":
                    continue
            uses.setdefault(T(n), []).append(n)
        if not uses:
            return
        st = ctx.statements(ctx.body)
        if not st:
            return
        ind = self.indent_of(st[0])
        at = ctx.src.span(st[0])[0]

        def pairs_for(names):
            decls, pairs = "", []
            for g in names:
                t, dims = self.globs[g]
                pn = "p_" + g
                decls += "%s* %s = %s%s;\n%s" % (t, pn, "" if dims else "&", g, ind)
                for n in uses[g]:
                    pairs.extend(self.rewrite_use(n, pn, dims))
            return [((at, at), decls)] + pairs

        order = sorted(uses, key=lambda g: ctx.src.span(uses[g][0])[0])
        scal = [g for g in order if not self.globs[g][1]]
        arrs = [g for g in order if self.globs[g][1]]
        pos = ctx.src.span(ctx.fn)[0]
        if scal:
            self.emit((1, -len(scal), pos), "globals@%d" % pos, pairs_for(scal))
        if scal and arrs:
            self.emit((1, -len(order), pos), "globals all@%d" % pos, pairs_for(order))
        elif arrs and not scal:
            self.emit((1, -len(arrs), pos), "globals all@%d" % pos, pairs_for(arrs))
        if 3 <= len(scal) <= 8:
            for g in scal:
                self.emit((3, -2, pos), "globals not %s@%d" % (g, pos), pairs_for([x for x in scal if x != g]))
        if 2 <= len(order) <= 4:
            for g in order:
                self.emit((3, -1, pos), "globals %s@%d" % (g, pos), pairs_for([g]))

    def rewrite_use(self, n, pn, dims):
        ctx, T = self.ctx, self.T
        p = n.parent
        if dims:
            return [(n, pn)]
        if p.type == "pointer_expression" and T(p.child_by_field_name("operator")) == "&":
            return [(p, pn)]
        if p.type == "field_expression" and p.child_by_field_name("argument") == n \
                and T(p.child_by_field_name("operator")) == ".":
            op = p.child_by_field_name("operator")
            return [((ctx.src.span(n)[0], ctx.src.span(op)[1]), pn + "->")]
        bare = {"binary_expression", "argument_list", "init_declarator", "return_statement", "parenthesized_expression",
                "assignment_expression", "expression_statement", "condition_clause"}
        if p.type in bare or (p.type == "subscript_expression" and p.child_by_field_name("argument") != n):
            return [(n, "*" + pn)]
        return [(n, "(*%s)" % pn)]


def edits(text, addr, sym=None):
    src = rewordings.Source(text)
    globs, protos = _tables(src)
    out, k = [], 0
    for ctx in rewordings.contexts(text, addr, sym):
        ps = _Pass(ctx, globs, protos, text)
        ps.run_calls()
        ps.run_every()
        ps.run_same()
        ps.run_globals()
        # target first: its edits come before the helpers' at the same priority
        out.extend((p + (k,), e) for p, e in ps.found)
        k += 1
    out.sort(key=lambda x: (x[0][0], x[0][-1], x[0][1:-1]))
    return [e for _, e in out][:_MAX]
