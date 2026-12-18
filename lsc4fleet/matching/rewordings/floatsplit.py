"""floatsplit: float sums and products regrouped or computed in named steps (REGALLOC-STUDY fixes 823F02E0, 826834B0,
824612B8, 8241D608, 8299C8B0, 82290BA0; the helpers Dot/Length are searched too, they compile into the target).

A float sum of 2 to 4 terms (a - b is a term with a minus sign; nested sums are flattened) with at least one product:
  order   every order of the terms with the grouping 'a + (b + c)' and with '(a + b) + c' (4 terms: a subset of the
          orders: reversed, one term first, one term last), the original left out
  name    one product term computed first into a local: 'float fs0 = b * b;' before the statement
  steps   an accumulator: 'float fs0 = c; fs0 = b + fs0; fs0 = a + fs0;', one edit per term order
  swap    'float v = P1; ... P2 + v' -> 'float v = P2; ... P1 + v': which product is named first changes (8241D608)
  E*m+b   the inner product of 'E * m + b' named (E = x * y), as m * E too
Other forms:
  'x = a * k;' with a a load  ->  'x = a; x *= k;'                                  (8299C8B0)
  adjacent 'v[i] = (D) * s + v[i];' -> 'float dN = D; ...; v[i] += dN * s;', the stores in either order   (82290BA0)
Only operands typed float (ctx.type_of, or a float field/local array of the file) or float literals take part. The
regrouping can change rounding: EXACT code is the judge. name, steps, swap and the split forms put code before the
statement, so they apply only where the whole statement is evaluated unconditionally (not a loop condition, not the
right side of &&, ||, ?:) and nothing else in it has effects.
"""
import itertools, re

from lsc4fleet.matching import rewordings


_MAX = 60
_FLOAT_CALLS = {"sqrtf", "fabsf", "__fsqrts", "__fabs", "__fabsf"}
_LOOPS = {"while_statement", "for_statement", "do_statement", "for_range_loop", "lambda_expression"}


def _field_tables(src):
    """{field name: set of (type, dims)} over every struct of the file."""
    out = {}
    T = src.text_of
    for n in rewordings.walk(src.root):
        if n.type in ("struct_specifier", "class_specifier") and n.child_by_field_name("body") is not None:
            for f in n.child_by_field_name("body").named_children:
                if f.type == "field_declaration" and f.child_by_field_name("type") is not None:
                    for i, c in enumerate(f.children):
                        if f.field_name_for_child(i) == "declarator":
                            d, dims, ptr = c, 0, ""
                            while d is not None and d.type in ("array_declarator", "pointer_declarator"):
                                if d.type == "array_declarator":
                                    dims += 1
                                else:
                                    ptr += "*"
                                d = d.child_by_field_name("declarator")
                            if d is not None and d.type == "field_identifier":
                                quals = [T(q) for q in f.children if q.type == "type_qualifier"]
                                t = " ".join(quals + T(f.child_by_field_name("type")).split()) + ptr
                                out.setdefault(T(d), set()).add((t, dims))
    return out


def _dims(d):
    """(declarator name node, number of array dimensions) of a declarator."""
    k = 0
    while d is not None and d.type in ("array_declarator", "init_declarator"):
        if d.type == "array_declarator":
            k += 1
        d = d.child_by_field_name("declarator")
    return d, k


def _global_floats(src):
    """{name: dims} of the file's float globals (scalars and arrays)."""
    out = {}
    for n in src.root.named_children:
        if n.type == "declaration" and n.child_by_field_name("type") is not None and src.text_of(n.child_by_field_name("type")).strip() == "float":
            if any(c.type == "type_qualifier" and src.text_of(c) == "volatile" for c in n.children):
                continue
            for i, c in enumerate(n.children):
                if n.field_name_for_child(i) == "declarator":
                    d, k = _dims(c)
                    if d is not None and d.type == "identifier":
                        out[src.text_of(d)] = k
    return out


def _local_arrays(src, fn):
    """{name: (element type, dims)} of the arrays a function declares."""
    out, T = {}, src.text_of
    for n in rewordings.walk(fn):
        if n.type in ("declaration", "parameter_declaration") and n.child_by_field_name("type") is not None:
            for i, c in enumerate(n.children):
                if n.field_name_for_child(i) == "declarator":
                    d, k = _dims(c)
                    if k and d is not None and d.type == "identifier":
                        out[T(d)] = (" ".join(T(n.child_by_field_name("type")).split()), k)
    return out


class _Pass:
    def __init__(self, ctx, fields, text):
        self.ctx, self.fields, self.text, self.T = ctx, fields, text, ctx.T
        self.arrays = _local_arrays(ctx.src, ctx.fn)
        self.gfloat = _global_floats(ctx.src)
        k = ""
        while re.search(r"\bfs%s\d+\b" % k, text):
            k += "x"
        self.prefix = "fs" + k
        self.found = []

    def emit(self, prio, label, pairs):
        n = len(self.ctx.out)
        self.ctx.edit(label, pairs)
        if len(self.ctx.out) > n:
            self.found.append((prio, self.ctx.out[-1]))

    # ------------------------------------------------------------------------------------------ types
    def ft(self, n):
        """'float' (a float expression), 'lit' (a float literal expression) or None."""
        T, t = self.T, n.type
        if n.has_error:
            return None
        if t == "parenthesized_expression" and n.named_child_count == 1:
            return self.ft(n.named_children[0])
        if t == "number_literal":
            s = T(n)
            return "lit" if re.match(r"^[0-9.]+([eE][-+]?\d+)?[fF]$", s) else None
        if t == "unary_expression" and T(n.child_by_field_name("operator")) in ("-", "+"):
            return self.ft(n.child_by_field_name("argument"))
        if t == "binary_expression" and T(n.child_by_field_name("operator")) in ("+", "-", "*", "/"):
            a, b = self.ft(n.child_by_field_name("left")), self.ft(n.child_by_field_name("right"))
            if a and b:
                return "float" if "float" in (a, b) else "lit"
            return None
        if t == "cast_expression":
            return "float" if " ".join(T(n.child_by_field_name("type")).split()) == "float" else None
        if t == "call_expression":
            f = n.child_by_field_name("function")
            return "float" if f is not None and f.type == "identifier" and T(f) in _FLOAT_CALLS else None
        if t == "subscript_expression":
            depth, a = 0, n
            while a.type == "subscript_expression":
                depth, a = depth + 1, a.child_by_field_name("argument")
            if a.type == "identifier":
                if T(a) in self.arrays:
                    ty, dims = self.arrays[T(a)]
                    return "float" if ty == "float" and dims == depth else None
                if T(a) not in self.ctx.types[1] and self.gfloat.get(T(a)) == depth and depth:
                    return "float"
            if a.type == "field_expression":
                opts = self.fields.get(T(a.child_by_field_name("field")), set())
                if len(opts) == 1:
                    ty, dims = next(iter(opts))
                    if dims == depth and ty == "float":
                        return "float"
            if self.ctx.type_of(n) == "float":
                return "float"
            return None
        if self.ctx.type_of(n) == "float":
            return "float"
        if t == "identifier" and T(n) not in self.ctx.types[1] and T(n) not in self.arrays:
            if self.gfloat.get(T(n)) == 0:
                return "float"
            opts = self.fields.get(T(n), set())                    # a member used inside a method
            if len(opts) == 1 and next(iter(opts)) == ("float", 0):
                return "float"
        return None

    # ------------------------------------------------------------------------------------------ sums
    @staticmethod
    def strip(n):
        while n.type == "parenthesized_expression" and n.named_child_count == 1:
            n = n.named_children[0]
        return n

    def is_sum(self, n):
        return (n.type == "binary_expression" and self.T(n.child_by_field_name("operator")) in ("+", "-")
                and self.ft(n) == "float")

    def terms(self, n, sign=1):
        m = self.strip(n)
        if self.is_sum(m):
            op = self.T(m.child_by_field_name("operator"))
            return (self.terms(m.child_by_field_name("left"), sign)
                    + self.terms(m.child_by_field_name("right"), sign if op == "+" else -sign))
        return [(sign, n)]

    def is_product(self, n):
        m = self.strip(n)
        return m.type == "binary_expression" and self.T(m.child_by_field_name("operator")) == "*"

    def term_ok(self, n):
        m = self.strip(n)
        if m.type in ("conditional_expression", "assignment_expression", "comma_expression"):
            return False
        if m.type == "binary_expression" and self.T(m.child_by_field_name("operator")) not in ("*", "/"):
            return False
        return self.ft(n) in ("float", "lit")

    def roots(self):
        out = []
        for n in self.ctx.nodes:
            if not self.is_sum(n):
                continue
            a, c = n.parent, n
            while a is not None and a.type == "parenthesized_expression":
                a = a.parent
            if a is not None and self.is_sum(a):
                continue                                                       # not maximal
            ts = self.terms(n)
            if 2 <= len(ts) <= 4 and any(self.is_product(t) for _, t in ts) and all(self.term_ok(t) for _, t in ts):
                out.append((n, ts))
        # a sum of more than 4 terms: the inner groups of at most 4 terms
        for n in self.ctx.nodes:
            if not self.is_sum(n) or any(n == r for r, _ in out):
                continue
            ts = self.terms(n)
            if len(ts) <= 4:
                continue
            for m in rewordings.walk(n):
                if m != n and self.is_sum(m):
                    t2 = self.terms(m)
                    p = m.parent
                    while p is not None and p.type == "parenthesized_expression":
                        p = p.parent
                    if (2 <= len(t2) <= 4 and any(self.is_product(t) for _, t in t2) and all(self.term_ok(t) for _, t in t2)
                            and not any(m == r for r, _ in out) and not any(
                                self.is_sum(x) and len(self.terms(x)) <= 4 and x != m for x in self.ancestors(m, n))):
                        out.append((m, t2))
        return out

    @staticmethod
    def ancestors(m, top):
        p = m.parent
        while p is not None and p != top:
            yield p
            p = p.parent

    def text_of_term(self, t):
        return self.T(t)

    def orders(self, ts):
        idx = list(range(len(ts)))
        if len(ts) <= 3:
            perms = list(itertools.permutations(idx))
        else:
            perms = [tuple(idx), tuple(reversed(idx))]
            for i in idx:
                rest = [j for j in idx if j != i]
                perms += [tuple([i] + rest), tuple(rest + [i]), tuple([i] + rest[::-1]), tuple(rest[::-1] + [i])]
            perms = list(dict.fromkeys(perms))
        return [p for p in perms if ts[p[0]][0] > 0]

    def sumtext(self, items, grouping):
        """items: [(sign, text)], the first positive."""
        if len(items) == 1:
            return items[0][1]
        if grouping == "left":
            s = items[0][1]
            for sg, t in items[1:]:
                s = "%s %s %s" % (s, "+" if sg > 0 else "-", t)
            return s
        head, rest = items[0], items[1:]
        if len(rest) == 1:
            return "%s %s %s" % (head[1], "+" if rest[0][0] > 0 else "-", rest[0][1])
        if rest[0][0] > 0:
            return "%s + (%s)" % (head[1], self.sumtext(rest, "right"))
        flipped = [(1, rest[0][1])] + [(-sg, t) for sg, t in rest[1:]]
        return "%s - (%s)" % (head[1], self.sumtext(flipped, "right"))

    # ------------------------------------------------------------------------------------------ statements
    def stmt_of(self, e):
        """The statement that starts by evaluating e (and everything in it), else None."""
        T = self.T
        c, p = e, e.parent
        while p is not None:
            t = p.type
            if t in _LOOPS or t in ("function_definition", "compound_statement", "field_declaration"):
                return None
            if t == "binary_expression" and p.child_by_field_name("right") == c and T(p.child_by_field_name("operator")) in ("&&", "||"):
                return None
            if t == "conditional_expression" and p.child_by_field_name("condition") != c:
                return None
            if t in ("expression_statement", "return_statement", "declaration"):
                st = p
                break
            if t in ("if_statement", "switch_statement"):
                if p.child_by_field_name("condition") != c:
                    return None
                st = p
                break
            c, p = p, p.parent
        else:
            return None
        if st.type == "declaration":
            ds = [x for i, x in enumerate(st.children) if st.field_name_for_child(i) == "declarator"]
            if len(ds) != 1 or st.parent is None or st.parent.type != "compound_statement":
                return None
        if st.parent is None or st.parent.type == "for_statement":
            return None
        # nothing else with effects may be evaluated in the statement
        chain = set()
        q = e
        while q is not None and q != st.parent:
            chain.add(self.key(q))
            q = q.parent
        inside = {self.key(x) for x in self.ctx.walk(e)}
        for x in self.ctx.walk(st):
            if x.type in self.ctx.EFFECTS and self.key(x) not in chain and self.key(x) not in inside:
                return None
        return st

    @staticmethod
    def key(n):
        return (n.start_byte, n.end_byte, n.type)

    def indent_of(self, node):
        a = self.ctx.src.span(node)[0]
        ls = self.text.rfind("\n", 0, a) + 1
        return re.match(r"[ \t]*", self.text[ls:]).group(0)

    def hoist(self, st, e, decls, repl):
        """pairs that put the declaration lines `decls` before st and replace e's text by repl (e may be None)."""
        src = self.ctx.src
        pos = src.span(st)[0]
        ind = self.indent_of(st)
        body = "".join(d + ";\n" + ind for d in decls)
        pairs = [] if e is None else [(e, repl)]
        if st.parent.type == "compound_statement":
            pairs.append(((pos, pos), body))
        else:
            end = src.span(st)[1]
            pairs += [((pos, pos), "{\n" + ind + "    " + body.replace("\n" + ind, "\n" + ind + "    ")),
                      ((end, end), "\n" + ind + "}")]
        return pairs

    # ------------------------------------------------------------------------------------------ the forms
    def run_sums(self):
        ctx, T = self.ctx, self.T
        for root, ts in self.roots():
            pos = ctx.src.span(root)[0]
            at = "@%d" % pos
            n = len(ts)
            st = self.stmt_of(root)
            nm = "%s0" % self.prefix
            # name
            if st is not None:
                for k, (sg, t) in enumerate(ts):
                    if self.is_product(t):
                        m = self.strip(t)
                        self.emit((0, 0, pos), "floatsplit name %d%s" % (k, at),
                                  self.hoist(st, t, ["float %s = %s" % (nm, T(m))], nm))
            # E * m + b: the inner product of a product
            for k, (sg, t) in enumerate(ts):
                m = self.strip(t)
                if not self.is_product(t) or st is None:
                    continue
                l, r = m.child_by_field_name("left"), m.child_by_field_name("right")
                for inner, other, ileft in ((l, r, True), (r, l, False)):
                    if self.is_product(inner):
                        im = self.strip(inner)
                        e = self.hoist(st, inner, ["float %s = %s" % (nm, T(im))], nm)
                        self.emit((0, 1, pos), "floatsplit inner %d%s%s" % (k, "" if ileft else " right", at), e)
                        if ileft:
                            self.emit((0, 2, pos), "floatsplit inner swap %d%s" % (k, at),
                                      self.hoist(st, m, ["float %s = %s" % (nm, T(im))],
                                                 "%s * %s" % (self.wrap_t(other), nm)))
            # steps
            ords = self.orders(ts)
            if st is not None:
                for o in ords:
                    decls = ["float %s = %s" % (nm, T(ts[o[-1]][1]))] if ts[o[-1]][0] > 0 else None
                    # accumulate from the last of the order: init with it, then fold the others in right to left
                    seq = o[::-1]
                    if ts[seq[0]][0] < 0:
                        continue
                    decls = ["float %s = %s" % (nm, self.wrap_t(ts[seq[0]][1], plain=True))]
                    for j in seq[1:]:
                        sg, t = ts[j]
                        if sg > 0:
                            decls.append("%s = %s + %s" % (nm, self.wrap_t(t, plain=True), nm))
                        else:
                            decls.append("%s = %s - %s" % (nm, nm, self.wrap_t(t, plain=True)))
                    self.emit((1, 0, pos), "floatsplit steps %s%s" % ("".join(map(str, o)), at), self.hoist(st, root, decls, nm))
            # order
            items = [(sg, self.wrap_t(t)) for sg, t in ts]
            orig = list(range(n))
            for o in ords:
                for grouping in ("right", "left"):
                    if n == 2 and grouping == "left":
                        continue
                    if list(o) == orig and grouping == "right" and n > 2 and False:
                        continue
                    txt = self.sumtext([items[i] for i in o], grouping)
                    if self.T(root) == txt:
                        continue
                    self.emit((2, 0, pos), "floatsplit order %s %s%s" % ("".join(map(str, o)), grouping, at),
                              [(root, txt)])

    def wrap_t(self, t, plain=False):
        """A term as text safe inside a sum: parenthesised unless it binds tighter than + (or is already so)."""
        m = self.strip(t)
        if m.type == "binary_expression" and self.T(m.child_by_field_name("operator")) in ("*", "/"):
            return self.T(m) if t.type == "parenthesized_expression" or True else self.T(t)
        if m.type in ("conditional_expression", "assignment_expression", "comma_expression"):
            return "(%s)" % self.T(m)
        return self.T(t) if t.type != "parenthesized_expression" else self.T(t)

    # -------------------------------------------------------------------------------- x = a * k
    def run_scale(self):
        ctx, T = self.ctx, self.T
        loads = ("field_expression", "subscript_expression", "pointer_expression")
        for s in [n for n in ctx.nodes if n.type in ("declaration", "expression_statement")]:
            if s.parent is None or s.parent.type != "compound_statement":
                continue
            if s.type == "declaration":
                ds = [c for i, c in enumerate(s.children) if s.field_name_for_child(i) == "declarator"]
                if len(ds) != 1 or ds[0].type != "init_declarator":
                    continue
                if any(c.type in ("type_qualifier", "storage_class_specifier") for c in s.named_children):
                    continue
                d = ds[0].child_by_field_name("declarator")
                rhs = ds[0].child_by_field_name("value")
                if d is None or d.type != "identifier" or T(s.child_by_field_name("type")).strip() != "float":
                    continue
                lhs_t = T(d)
                prefix = ""
            else:
                if s.named_child_count != 1:
                    continue
                e = s.named_children[0]
                if e.type != "assignment_expression" or T(e.child_by_field_name("operator")) != "=":
                    continue
                d = e.child_by_field_name("left")
                rhs = e.child_by_field_name("right")
                if d.type != "identifier" or self.ft(d) != "float":
                    continue
                lhs_t = T(d)
            if rhs is None or self.strip(rhs) != rhs or rhs.type != "binary_expression" or rhs.has_error:
                continue
            if T(rhs.child_by_field_name("operator")) != "*" or self.ft(rhs) != "float":
                continue
            l, r = rhs.child_by_field_name("left"), rhs.child_by_field_name("right")
            for a, b in ((l, r), (r, l)):
                if a.type not in loads or self.ft(a) != "float":
                    continue
                if any(x.type in ctx.EFFECTS for x in ctx.walk(rhs)) or any(
                        x.type == "identifier" and T(x) == lhs_t for x in ctx.walk(b)):
                    continue
                ind = self.indent_of(s)
                at = ctx.src.span(s)[0]
                nb = T(b)
                if self.strip(b).type == "binary_expression":
                    nb = "(%s)" % T(self.strip(b)) if b.type != "parenthesized_expression" else T(b)
                if s.type == "declaration":
                    new = "float %s = %s;\n%s%s *= %s;" % (lhs_t, T(a), ind, lhs_t, nb)
                    self.emit((0, 3, at), "floatsplit scale%s" % ("" if a == l else " right") + "@%d" % at, [(s, new)])
                else:
                    new = "%s = %s;\n%s%s *= %s;" % (lhs_t, T(a), ind, lhs_t, nb)
                    self.emit((0, 3, at), "floatsplit scale%s" % ("" if a == l else " right") + "@%d" % at, [(s, new)])

    # -------------------------------------------------------------------------------- swap
    def run_swap(self):
        ctx, T = self.ctx, self.T
        for blk in [n for n in ctx.nodes if n.type == "compound_statement"]:
            sts = ctx.statements(blk)
            for d, nxt in zip(sts, sts[1:]):
                if d.type != "declaration":
                    continue
                ds = [c for i, c in enumerate(d.children) if d.field_name_for_child(i) == "declarator"]
                if len(ds) != 1 or ds[0].type != "init_declarator" or T(d.child_by_field_name("type")).strip() != "float":
                    continue
                v = T(ds[0].child_by_field_name("declarator"))
                init = ds[0].child_by_field_name("value")
                if not self.is_product(init) or self.strip(init) != init:
                    continue
                for root, ts in self.roots():
                    if ctx.src.span(root)[0] < ctx.src.span(nxt)[0] or ctx.src.span(root)[1] > ctx.src.span(nxt)[1]:
                        continue
                    uses = [x for x in ctx.walk(nxt) if x.type == "identifier" and T(x) == v]
                    vt = [i for i, (sg, t) in enumerate(ts) if t.type == "identifier" and T(t) == v and sg > 0]
                    if len(uses) != 1 or len(vt) != 1:
                        continue
                    for k, (sg, t) in enumerate(ts):
                        if k != vt[0] and self.is_product(t) and sg > 0 and not any(
                                x.type in ctx.EFFECTS for x in ctx.walk(t)):
                            m = self.strip(t)
                            pos = ctx.src.span(d)[0]
                            self.emit((0, 4, pos), "floatsplit swap %d@%d" % (k, pos),
                                      [(init, T(m)), (t, T(init) if t.type != "parenthesized_expression" else "(%s)" % T(init))])
                            break

    # -------------------------------------------------------------------------------- v[i] = D * s + v[i]
    def accum(self, s):
        """(statement, lhs text, product node, the named D node or None, the other addend) of 'L = P + L;'."""
        ctx, T = self.ctx, self.T
        if s.type != "expression_statement" or s.named_child_count != 1:
            return None
        e = s.named_children[0]
        if e.type != "assignment_expression" or T(e.child_by_field_name("operator")) != "=" or e.has_error:
            return None
        L, R = e.child_by_field_name("left"), e.child_by_field_name("right")
        if L.type not in ("subscript_expression", "field_expression", "pointer_expression") or self.ft(L) != "float":
            return None
        if any(x.type in ctx.EFFECTS for x in list(ctx.walk(L)) + list(ctx.walk(R))):
            return None
        ts = self.terms(R)
        if len(ts) != 2 or ts[0][0] < 0 or ts[1][0] < 0:
            return None
        for a, b in ((0, 1), (1, 0)):
            if T(ts[b][1]) == T(L) and self.is_product(ts[a][1]):
                m = self.strip(ts[a][1])
                l, r = m.child_by_field_name("left"), m.child_by_field_name("right")
                cand = [x for x in (l, r) if self.strip(x).type == "binary_expression"
                        and self.T(self.strip(x).child_by_field_name("operator")) in ("+", "-") and self.is_sum(self.strip(x))]
                return (s, L, m, cand[0] if len(cand) == 1 else None)
        return None

    def run_accum(self):
        ctx, T = self.ctx, self.T
        for blk in [n for n in ctx.nodes if n.type == "compound_statement"]:
            sts = ctx.statements(blk)
            i = 0
            while i < len(sts):
                run = []
                while i < len(sts):
                    a = self.accum(sts[i])
                    if a is None:
                        break
                    run.append(a)
                    i += 1
                if not run:
                    i += 1
                    continue
                if len(set(T(a[1]) for a in run)) != len(run):
                    continue
                pos = ctx.src.span(run[0][0])[0]
                ind = self.indent_of(run[0][0])
                for names_rev in (False, True):
                    for stores_rev in (False, True):
                        if len(run) == 1 and (names_rev or stores_rev):
                            continue
                        decls, news = [], []
                        order = list(range(len(run)))
                        nm_order = order[::-1] if names_rev else order
                        names = {}
                        for k in nm_order:
                            _, L, m, D = run[k]
                            if D is not None:
                                names[k] = "%s%d" % (self.prefix, k)
                                decls.append("float %s = %s;" % (names[k], T(self.strip(D))))
                        for k, (s, L, m, D) in enumerate(run):
                            l, r = m.child_by_field_name("left"), m.child_by_field_name("right")
                            pt = T(m)
                            if D is not None:
                                pt = "%s * %s" % (names[k], T(r)) if D == l else "%s * %s" % (T(l), names[k])
                            news.append("%s += %s;" % (T(L), pt))
                        tgt = order[::-1] if stores_rev else order
                        pairs = [(run[k][0], news[tgt[k]]) for k in order]
                        if decls:
                            pairs.append(((pos, pos), "".join(d + "\n" + ind for d in decls)))
                        if not decls and not (len(run) >= 2 and stores_rev):
                            if names_rev:
                                continue
                        self.emit((0, 5, pos), "floatsplit accum%s%s@%d" % (" names rev" if names_rev else "",
                                                                          " stores rev" if stores_rev else "", pos), pairs)


def edits(text, addr, sym=None):
    src = rewordings.Source(text)
    fields = _field_tables(src)
    out = []
    for k, ctx in enumerate(rewordings.contexts(text, addr, sym)):
        ps = _Pass(ctx, fields, text)
        ps.run_scale()
        ps.run_accum()
        ps.run_swap()
        ps.run_sums()
        out.extend((p[:2] + (k, p[2]), e) for p, e in ps.found)
    out.sort(key=lambda x: x[0])
    return [e for _, e in out][:_MAX]
