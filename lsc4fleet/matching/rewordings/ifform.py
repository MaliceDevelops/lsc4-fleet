"""ifform: the same if/else logic written another way.

    ifform unguard@N     'if (n > 0) { for (i = 0; i < n; ...) ... }' loses the guard
    ifform flatten@N     'if (a) { if (b) S }'                -> 'if (a && b) S'
    ifform chain@N       nested ifs that share one else       -> one && test with that else once (or '!a || !b' first)
    ifform or@N          'if (a) S  if (b) S' (S leaves)      -> 'if (a || b) S'
    ifform splitor@N     'if (a || b) S' (S leaves)           -> 'if (a) S  if (b) S'
    ifform splitand@N    'if (a && b) S'                      -> 'if (a) { if (b) S }'
    ifform unchain@N     'if (a && b) C else S' (S small)     -> 'if (a) { if (b) C else S } else S'
    ifform early@N       'if (c) { ...return } REST'          -> 'if (c) { ... } else { REST }'
    ifform late@N        'if (c) { ...return } else { B }'    -> 'if (c) { ... } B'
    ifform swap@N        'if (c) A else B'                    -> 'if (!c) B else A'
    ifform goto@N        'if (c) S'                           -> 'if (!c) goto L; { S } L: ;'

Built from the alone-closing fixes of 2026-12 (or-condition split in two branches, redundant loop guard removed, three
checks merged into one OR with a shallower else chain, nested ifs merged into one && chain). Meaning is kept: a body
is only copied when it ends in return, break, continue or goto; relational operators are flipped only on integer
operands (a float compare with NaN is not its own negation), else the test gets '!( )'.

Copied from the C++ repo's tools/rewordings/ifform.py.
"""
from lsc4fleet.matching import rewordings

CAP = 25
JUMPS = {"return_statement", "break_statement", "continue_statement", "goto_statement"}
INTS = {"int", "unsigned", "unsigned int", "short", "unsigned short", "char", "unsigned char", "long", "unsigned long",
        "signed char", "size_t", "bool"}
FLIP = {"<": ">=", ">": "<=", "<=": ">", ">=": "<", "==": "!=", "!=": "=="}


class _F:
    def __init__(self, ctx):
        self.ctx, self.T = ctx, ctx.T
        self.n = 0

    # ---- pieces of an if -------------------------------------------------------------------------------------
    def cond(self, ifs):
        c = ifs.child_by_field_name("condition")
        v = c.child_by_field_name("value") if c is not None else None
        return v if v is not None and not any(x.type in ("declaration",) for x in c.named_children) else None

    def alt(self, ifs):
        a = ifs.child_by_field_name("alternative")
        if a is None:
            return None
        return a.named_children[0] if a.named_children else None

    def block(self, st):
        """A statement as '{ ... }' text."""
        t = self.T(st)
        return t if st.type == "compound_statement" else "{ " + t + " }"

    def inner(self, st):
        """The statements of a block (or the statement itself as a one-item list)."""
        return self.ctx.statements(st) if st.type == "compound_statement" else [st]

    def leaves(self, st):
        s = self.inner(st)
        return bool(s) and s[-1].type in JUMPS

    def has_decl(self, nodes):
        return any(n.type in ("declaration", "labeled_statement", "case_statement") for n in nodes)

    # ---- conditions ------------------------------------------------------------------------------------------
    def paren(self, e, tight=False):
        """e as an operand of && (or of ||/! when tight): parentheses when the operator binds looser."""
        t = e.type
        if t == "parenthesized_expression":
            return self.T(e)
        if t == "binary_expression":
            op = self.T(e.child_by_field_name("operator"))
            if op == "&&" and not tight:
                return self.T(e)
            if op in ("&&", "||"):
                return "(" + self.T(e) + ")"
            if tight:
                return "(" + self.T(e) + ")"
            return self.T(e)
        if t in ("conditional_expression", "assignment_expression", "comma_expression"):
            return "(" + self.T(e) + ")"
        return self.T(e)

    def operands(self, e, op):
        """The operands of a chain of one operator, left to right."""
        if e.type == "binary_expression" and self.T(e.child_by_field_name("operator")) == op:
            return self.operands(e.child_by_field_name("left"), op) + self.operands(e.child_by_field_name("right"), op)
        return [e]

    def neg(self, e):
        t = e.type
        if t == "parenthesized_expression" and e.named_child_count == 1:
            inner = e.named_children[0]
            if inner.type in ("unary_expression", "binary_expression", "parenthesized_expression", "identifier"):
                return self.neg(inner)
        if t == "unary_expression" and self.T(e.child_by_field_name("operator")) == "!":
            a = e.child_by_field_name("argument")
            return self.strip(a)
        if t == "binary_expression":
            op = self.T(e.child_by_field_name("operator"))
            l, r = e.child_by_field_name("left"), e.child_by_field_name("right")
            if op in FLIP and self.intlike(l, r):
                return "%s %s %s" % (self.T(l), FLIP[op], self.T(r))
            if op == "||":
                return " && ".join(self.neg_tight(x) for x in self.operands(e, "||"))
            if op == "&&":
                return " || ".join(self.neg_tight(x) for x in self.operands(e, "&&"))
        if t in ("identifier", "field_expression", "call_expression", "subscript_expression"):
            return "!" + self.T(e)
        return "!(" + self.T(e) + ")"

    def strip(self, a):
        return self.T(a)[1:-1] if a.type == "parenthesized_expression" else self.T(a)

    def neg_tight(self, e):
        s = self.neg(e)
        return "(" + s + ")" if (" && " in s or " || " in s) else s

    def intlike(self, l, r):
        for e in (l, r):
            ty = self.ctx.type_of(e)
            if ty and ty.replace("const ", "").replace("volatile ", "").strip() in INTS:
                return True
        return False

    # ---- emit ------------------------------------------------------------------------------------------------
    def emit(self, label, span, new):
        if self.n >= CAP:
            return
        self.n += 1
        a = span[0] if isinstance(span, tuple) else self.ctx.src.span(span)[0]
        self.ctx.edit("ifform %s@%d" % (label, a), [(span, new)])


def _ifs(ctx):
    return [n for n in ctx.nodes if n.type == "if_statement"]


def _guard(f, ifs):
    """'if (X > 0) { for (i = 0; i < X; ..) .. }' with nothing else: the for statement."""
    if f.alt(ifs) is not None or f.cond(ifs) is None:
        return None
    body = f.inner(ifs.child_by_field_name("consequence"))
    if len(body) != 1 or body[0].type != "for_statement":
        return None
    c = f.cond(ifs)
    if c.type != "binary_expression":
        return None
    op, l, r = f.T(c.child_by_field_name("operator")), c.child_by_field_name("left"), c.child_by_field_name("right")
    if op == ">" and f.T(r) == "0":
        x = f.T(l)
    elif op == "<" and f.T(l) == "0":
        x = f.T(r)
    elif op == ">=" and f.T(r) == "1":
        x = f.T(l)
    else:
        return None
    fo = body[0]
    ini, lc = fo.child_by_field_name("initializer"), fo.child_by_field_name("condition")
    if ini is None or lc is None or lc.type != "binary_expression" or f.T(lc.child_by_field_name("operator")) != "<":
        return None
    if f.T(lc.child_by_field_name("right")) != x:
        return None
    var = f.T(lc.child_by_field_name("left"))
    txt = f.T(ini)
    if not (txt.replace(" ", "").endswith(var + "=0;") or txt.replace(" ", "").endswith(var + "=0")):
        return None
    return fo


def _function(ctx):
    f = _F(ctx)
    T = f.T
    ifs = _ifs(ctx)

    for n in ifs:
        fo = _guard(f, n)
        if fo is not None:
            f.emit("unguard", n, T(fo))

    for n in ifs:                                                      # flatten
        c, cons = f.cond(n), n.child_by_field_name("consequence")
        if c is None or f.alt(n) is not None:
            continue
        body = f.inner(cons)
        if len(body) == 1 and body[0].type == "if_statement":
            m = body[0]
            if f.alt(m) is None and f.cond(m) is not None:
                f.emit("flatten", n, "if (%s && %s) %s" % (f.paren(c), f.paren(f.cond(m)),
                                                           T(m.child_by_field_name("consequence"))))

    for n in ifs:                                                      # chain: nested ifs sharing one else
        c, cons, alt = f.cond(n), n.child_by_field_name("consequence"), f.alt(n)
        if c is None or alt is None:
            continue
        conds, cur = [c], cons
        while True:
            body = f.inner(cur)
            if len(body) == 1 and body[0].type == "if_statement" and f.cond(body[0]) is not None and \
                    f.alt(body[0]) is not None and T(f.alt(body[0])) == T(alt):
                conds.append(f.cond(body[0]))
                cur = body[0].child_by_field_name("consequence")
            else:
                break
        if len(conds) < 2:
            continue
        both = " && ".join(f.paren(x) for x in conds)
        f.emit("chain", n, "if (%s) %s else %s" % (both, T(cur), T(alt)))
        negs = " || ".join(f.neg_tight(x) if len(conds) > 1 else f.neg(x) for x in conds)
        f.emit("chain", n, "if (%s) %s else %s" % (negs, f.block(alt), T(cur)))

    for blk in [x for x in ctx.nodes if x.type == "compound_statement"] + [ctx.body]:   # or: two ifs, one body
        st = ctx.statements(blk)
        for a, b in zip(st, st[1:]):
            if a.type == b.type == "if_statement" and f.alt(a) is None and f.cond(a) is not None and \
                    f.cond(b) is not None:
                ca, cb = a.child_by_field_name("consequence"), b.child_by_field_name("consequence")
                if T(ca) == T(cb) and f.leaves(ca):
                    new = "if (%s || %s) %s" % (f.paren(f.cond(a), True), f.paren(f.cond(b), True), T(ca))
                    if f.alt(b) is not None:
                        new += " " + T(b.child_by_field_name("alternative"))
                    f.emit("or", (ctx.src.span(a)[0], ctx.src.span(b)[1]), new)

    for n in ifs:                                                      # splitor
        c, cons, alt = f.cond(n), n.child_by_field_name("consequence"), f.alt(n)
        if c is None or not f.leaves(cons) or c.type != "binary_expression":
            continue
        ops = f.operands(c, "||")
        for k in range(1, len(ops))[:2]:
            left = " || ".join(T(x) for x in ops[:k])
            right = " || ".join(T(x) for x in ops[k:])
            new = "if (%s) %s if (%s) %s" % (left, T(cons), right, T(cons))
            if alt is not None:
                new += " " + T(n.child_by_field_name("alternative"))
            f.emit("splitor", n, new)

    for n in ifs:                                                      # splitand
        c, cons = f.cond(n), n.child_by_field_name("consequence")
        if c is None or f.alt(n) is not None or c.type != "binary_expression":
            continue
        ops = f.operands(c, "&&")
        for k in range(1, len(ops))[:2]:
            left = " && ".join(f.paren(x) for x in ops[:k])
            right = " && ".join(f.paren(x) for x in ops[k:])
            f.emit("splitand", n, "if (%s) { if (%s) %s }" % (left, right, T(cons)))

    for n in ifs:                                                      # unchain
        c, cons, alt = f.cond(n), n.child_by_field_name("consequence"), f.alt(n)
        if c is None or alt is None or c.type != "binary_expression" or len(T(alt)) > 60:
            continue
        if f.has_decl(f.inner(alt)):
            continue
        ops = f.operands(c, "&&")
        if len(ops) < 2:
            continue
        left, right = f.paren(ops[0]), " && ".join(f.paren(x) for x in ops[1:])
        f.emit("unchain", n, "if (%s) { if (%s) %s else %s } else %s" % (left, right, T(cons), T(alt), T(alt)))

    for blk in [x for x in ctx.nodes if x.type == "compound_statement"] + [ctx.body]:   # early / late
        if blk.parent is not None and blk.parent.type in ("switch_statement", "case_statement"):
            continue
        st = ctx.statements(blk)
        for i, n in enumerate(st):
            if n.type != "if_statement" or f.cond(n) is None:
                continue
            cons, alt = n.child_by_field_name("consequence"), f.alt(n)
            if not f.leaves(cons):
                continue
            rest = st[i + 1:]
            if alt is None and rest and not f.has_decl(rest) and not any(
                    x.type in ("labeled_statement", "case_statement") for r in rest for x in rewordings.walk(r)):
                a, b = ctx.src.span(rest[0])[0], ctx.src.span(rest[-1])[1]
                f.emit("early", (ctx.src.span(n)[0], b), "%s else { %s }" % (T(n), ctx.text[a:b]))
            elif alt is not None and not (alt.type == "compound_statement" and f.has_decl(f.inner(alt))):
                f.emit("late", n, "if (%s) %s %s" % (T(f.cond(n)), T(cons),
                                                     " ".join(T(x) for x in f.inner(alt))))

    for n in ifs:                                                      # swap
        c, cons, alt = f.cond(n), n.child_by_field_name("consequence"), f.alt(n)
        if c is None or alt is None:
            continue
        f.emit("swap", n, "if (%s) %s else %s" % (f.neg(c), f.block(alt), f.block(cons)))

    for n in ifs:                                                      # goto
        c, cons, alt = f.cond(n), n.child_by_field_name("consequence"), f.alt(n)
        if c is None or n.parent is None or n.parent.type != "compound_statement":
            continue
        k = ctx.src.span(n)[0]
        if alt is None:
            f.emit("goto", n, "if (%s) goto skip_%d; %s skip_%d: ;" % (f.neg(c), k, f.block(cons), k))
        else:
            f.emit("goto", n, "if (%s) goto else_%d; %s goto end_%d; else_%d: %s end_%d: ;" % (
                f.neg(c), k, f.block(cons), k, k, f.block(alt), k))


def edits(text, addr, sym=None):
    out = []
    for ctx in rewordings.contexts(text, addr, sym):
        _function(ctx)
        out += ctx.out
    return out
