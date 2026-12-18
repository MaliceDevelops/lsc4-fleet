"""fieldptr: a field is reached through a named pointer to it. 'T* fp0 = &s->f;' right before the first statement
that uses the path, and every use of the path in the rest of the block becomes '*fp0'.

Paths: a field chain (s->f, s->a->b, s.f), a bare member name inside a struct's inline method or constructor, and a
store/read through a cast ('*(T*)((char*)p + 0x1f0)' -> 'T* fp0 = (T*)((char*)p + 0x1f0); *fp0').
Edits per path: 'all' (every use in the block) and 'first' (only the first use); plus 'every path' (all paths of the
function at once, 2 or more). Skipped: a path whose field type is unknown, a bit-field, an array or a struct value,
a path with side effects, one whose base (any part of the path) is assigned between the declaration and the last
replaced use, one whose variables are declared inside the replaced span, a function with labels or goto, a switch body
block. The field's own const/volatile is kept in the pointer's type. Real fixes: 8222AEB8, 8252BD10, 828887C8.
"""
import re

from lsc4fleet.matching import rewordings


LVAL = ("identifier", "field_expression", "subscript_expression", "pointer_expression", "cast_expression",
        "parenthesized_expression")
BAD_PARENTS = ("sizeof_expression",)
MAX_ALL_COMBO = 12


def _entries(src, node, name_types=("identifier", "field_identifier")):
    """[(name, full type or None, bit-field)] of a declaration / parameter / field declaration, qualifiers kept
    ('const V*', 'float* volatile', 'V&', 'char[]'); None when the shape is not understood."""
    T = src.text_of
    tn = node.child_by_field_name("type")
    if tn is None:
        return []
    quals = [T(c) for c in node.named_children if c.type == "type_qualifier"]
    base = " ".join(quals + T(tn).split())
    bit = any(c.type == "bitfield_clause" for c in node.named_children)
    out = []
    for i, c in enumerate(node.children):
        if node.field_name_for_child(i) != "declarator":
            continue
        t, d, ok = base, c, True
        while d is not None and d.type not in name_types:
            if d.type == "pointer_declarator":
                t += "*" + "".join(" " + T(q) for q in d.named_children if q.type == "type_qualifier")
            elif d.type == "reference_declarator":
                t += "&"
            elif d.type == "array_declarator":
                t += "[]"
            elif d.type != "init_declarator":
                ok = False
                break
            d = d.child_by_field_name("declarator") if d.type != "reference_declarator" else \
                next((x for x in d.named_children if x.type in name_types + ("pointer_declarator", "array_declarator")), None)
        if d is not None and ok:
            out.append((T(d), t, bit))
        elif d is not None:
            out.append((T(d), None, bit))
    return out


def _field_table(src):
    """{struct: {field: full type string or None (bit-field, odd shape)}} with the qualifiers kept."""
    out = {}
    for n in rewordings.walk(src.root):
        if n.type not in ("struct_specifier", "class_specifier") or n.child_by_field_name("body") is None:
            continue
        name = n.child_by_field_name("name")
        fields = out.setdefault(src.text_of(name) if name is not None else "", {})
        for f in n.child_by_field_name("body").named_children:
            if f.type == "field_declaration":
                for nm, ty, bit in _entries(src, f):
                    fields[nm] = None if bit else ty
    return out


def _quals(t):
    """const / volatile of the object itself the way they read in a type string: before the first '*' for a
    pointee, after the last '*' for a pointer object. Here: those before the first '*' (the pointee / the value)."""
    head = re.sub(r"\[.*?\]|&", "", t.split("*")[0])
    return [q for q in ("const", "volatile") if re.search(r"\b%s\b" % q, head)]


def _with_quals(t, qs):
    qs = [q for q in qs if not re.search(r"\b%s\b" % q, t if "*" not in t else t.rsplit("*", 1)[1])]
    if not qs:
        return t
    if "*" in t:
        return t + "".join(" " + q for q in qs)
    return " ".join(qs + [t])


def _strip(t):
    return re.sub(r"\b(const|volatile)\b|\[.*?\]|&", "", t).replace("*", " ").strip()


def edits(text, addr, sym=None):
    out = []
    for ctx in rewordings.contexts(text, addr, sym):
        try:
            out += _edits(ctx)
        except RecursionError:
            continue
    return out


def _edits(ctx):
    text, src, T, walk = ctx.text, ctx.src, ctx.T, ctx.walk
    span = src.span
    nodes = ctx.nodes
    if any(n.type in ("goto_statement", "labeled_statement") for n in nodes):
        return []
    table = _field_table(src)
    struct_names = set(table)
    locals_ = ctx.types[1]
    # enclosing struct of an inline method / constructor
    owner, p = None, ctx.fn.parent
    while p is not None:
        if p.type in ("struct_specifier", "class_specifier"):
            nm = p.child_by_field_name("name")
            owner = T(nm) if nm is not None else ""
            break
        p = p.parent
    fd = ctx.fn.child_by_field_name("declarator")
    this_quals = [T(c) for c in fd.named_children if c.type == "type_qualifier"] if fd is not None else []
    decl_names = {}                                         # name -> [start of declaration]
    for n in nodes:
        if n.type == "identifier" and n.parent is not None:
            par = n.parent
            if par.type in ("init_declarator", "declaration", "pointer_declarator", "array_declarator",
                            "reference_declarator", "parameter_declaration") and par.child_by_field_name("declarator") == n:
                decl_names.setdefault(T(n), []).append(span(n)[0])

    def effects(n):
        return any(x.type in ctx.EFFECTS for x in walk(n))

    gtable, ltable = {}, {}
    for n in walk(src.root):
        if n.type == "declaration" and n.parent is not None and n.parent.type == "translation_unit":
            for nm, ty, _ in _entries(src, n):
                gtable[nm] = ty
    for n in walk(ctx.fn):
        if n.type in ("declaration", "parameter_declaration"):
            for nm, ty, _ in _entries(src, n):
                ltable[nm] = ty

    unsure = [False]

    def ftype(e):
        """The type of an expression, qualifiers kept; None when not stated in the file."""
        if e.type == "identifier":
            nm = T(e)
            if nm in ltable:
                return ltable[nm]
            if owner is not None and table.get(owner, {}).get(nm):
                return _with_quals(table[owner][nm], this_quals)
            return gtable.get(nm)
        if e.type == "parenthesized_expression" and e.named_child_count == 1:
            return ftype(e.named_children[0])
        if e.type == "cast_expression":
            return " ".join(T(e.child_by_field_name("type")).split())
        if e.type in ("subscript_expression", "pointer_expression"):
            if e.type == "pointer_expression":
                if T(e.child_by_field_name("operator")) != "*":
                    return None
                tb = ftype(e.child_by_field_name("argument"))
            else:
                tb = ftype(e.child_by_field_name("argument"))
            if tb is None:
                return None
            tb = tb.rstrip()
            if tb.endswith("]"):
                return tb[:tb.rindex("[")]
            tb = re.sub(r"\s+(const|volatile)$", "", tb)
            return tb[:-1].rstrip() if tb.endswith("*") else None
        if e.type == "field_expression":
            arg, op = e.child_by_field_name("argument"), T(e.child_by_field_name("operator"))
            field = T(e.child_by_field_name("field"))
            tb = ftype(arg)
            if tb is not None:
                tb2 = re.sub(r"\s+(const|volatile)$", "", tb.rstrip().rstrip("&").rstrip())
                if (op == "->") != tb2.endswith("*"):
                    return None
                fields = table.get(_strip(tb2))
                if fields is None or field not in fields or fields[field] is None:
                    return None
                return _with_quals(fields[field], _quals(tb2))
            cands_ = {fl[field] for fl in table.values() if field in fl}
            if len(cands_) == 1 and None not in cands_:
                unsure[0] = True
                return cands_.pop()
        return None

    def field_type(f):
        unsure[0] = False
        return ftype(f)

    def usable(t):
        if not t or "[" in t or "(" in t or "&" in t or ("*" not in t and _strip(t) in struct_names) or t.strip() in ("void", ""):
            return False
        return True

    cands = []                                              # (key text, use node, pointer type, declaration init text)
    for n in nodes:
        if n.has_error:
            continue
        par = n.parent
        if n.type == "field_expression":
            if par.type == "call_expression" and par.child_by_field_name("function") == n:
                continue
            if par.type == "field_expression" and par.child_by_field_name("argument") == n and \
                    T(par.child_by_field_name("operator")) == ".":
                continue
            if par.type in BAD_PARENTS or (par.type == "pointer_expression" and T(par.child_by_field_name("operator")) == "&"):
                continue
            if effects(n):
                continue
            t = field_type(n)
            if usable(t):
                cands.append((T(n), n, t, "&" + (T(n) if n.type in ("identifier", "field_expression") else "(%s)" % T(n))))
        elif n.type == "identifier" and owner is not None:
            nm = T(n)
            if nm in locals_ or nm in decl_names:
                continue
            if par.type == "call_expression" and par.child_by_field_name("function") == n:
                continue
            if par.type == "pointer_expression" and T(par.child_by_field_name("operator")) == "&":
                continue
            if par.type in BAD_PARENTS:
                continue
            t = table.get(owner, {}).get(nm)
            if t and this_quals:
                t = _with_quals(t, this_quals)
            if usable(t):
                cands.append((nm, n, t, "&" + nm))
        elif n.type == "pointer_expression" and T(n.child_by_field_name("operator")) == "*":
            arg = n.child_by_field_name("argument")
            if arg is None or arg.type != "cast_expression" or effects(arg):
                continue
            ty = arg.child_by_field_name("type")
            tt = " ".join(T(ty).split())
            if not tt.endswith("*") or "(" in tt or "[" in tt or "&" in tt:
                continue
            if par.type in BAD_PARENTS or (par.type == "pointer_expression" and T(par.child_by_field_name("operator")) == "&"):
                continue
            cands.append((T(n), n, None, T(arg), tt))
    if not cands:
        return []

    fresh = 0
    while re.search(r"\bfp%d\b" % fresh, text):
        fresh += 1

    groups = {}
    for c in cands:
        groups.setdefault(c[0], []).append(c)

    def block_chain(n):
        chain = []
        while n is not None and n != ctx.fn:
            if n.type == "compound_statement":
                chain.append(n)
            n = n.parent
        return chain[::-1]

    def contains(a, b):
        return span(a)[0] <= span(b)[0] and span(b)[1] <= span(a)[1]

    def wrapped(use):
        par = use.parent
        before = text[span(use)[0] - 1] if span(use)[0] else ""
        sp = " " if before in "/*" and before else ""
        if par.type in ("field_expression", "subscript_expression") and par.child_by_field_name("argument") == use:
            return sp + "(*%s)"
        if par.type == "call_expression" and par.child_by_field_name("function") == use:
            return sp + "(*%s)"
        if par.type == "update_expression":
            return sp + "(*%s)"
        return sp + "*%s"

    def killed(prefixes, s0, end):
        for x in nodes:
            a = span(x)[0]
            if a < s0 or a > end:
                continue
            tgt = None
            if x.type == "assignment_expression":
                tgt = x.child_by_field_name("left")
            elif x.type == "update_expression":
                tgt = x.child_by_field_name("argument")
            if tgt is not None and T(tgt) in prefixes:
                return True
        return False

    def make_plan(key, items, uses):
        chains = [block_chain(u) for u in uses]
        common = None
        for i in range(min(map(len, chains))):
            if all(ch[i] == chains[0][i] for ch in chains):
                common = chains[0][i]
            else:
                break
        if common is None or (common.parent is not None and common.parent.type == "switch_statement"):
            return None
        first = next((s for s in ctx.statements(common) if contains(s, uses[0])), None)
        if first is None:
            return None
        s0 = span(first)[0]
        ls = text.rfind("\n", 0, s0) + 1
        indent = text[ls:s0]
        path = items[0][1]
        last = span(uses[-1])[1]
        if any(s0 <= a <= last for nm in {T(x) for x in walk(path) if x.type == "identifier"}
               for a in decl_names.get(nm, [])):
            return None
        prefixes = {T(x) for x in walk(path) if x != path and x.type in LVAL}
        if killed(prefixes, s0, last):
            return None
        cast_form = items[0][2] is None
        ptype, initx = (items[0][4], items[0][3]) if cast_form else (items[0][2] + "*", items[0][3])
        stores = any(u.parent.type == "assignment_expression" and u.parent.child_by_field_name("left") == u
                     for u in uses)
        return (key, uses, s0, ls, indent, ptype, initx, stores, cast_form)

    plans = []                                              # (key, uses, s0, ls, indent, ptype, init, stores, cast)
    for key, items in groups.items():
        uses = sorted((c[1] for c in items), key=lambda u: span(u)[0])
        prefixes = {T(x) for x in walk(items[0][1]) if x != items[0][1] and x.type in LVAL}
        segs, cur = [], [uses[0]]
        for u in uses[1:]:
            if killed(prefixes, span(cur[-1])[0], span(u)[0]):   # the base changes in between: a new run
                segs.append(cur)
                cur = []
            cur.append(u)
        segs.append(cur)
        for seg in segs:
            pl = make_plan(key, items, seg)
            if pl is not None:
                plans.append(pl)
    if not plans:
        return []
    # likeliest first: stores through casts, then paths used more than once, in source order
    plans.sort(key=lambda p: (not (p[8] and p[7]), -(len(p[1]) > 1), p[2]))

    def decl_text(p, name):
        s0, ls, indent = p[2], p[3], p[4]
        d = "%s %s = %s;" % (p[5], name, p[6])
        if indent.strip():
            return (s0, s0), d + " "
        return (s0, s0), d + "\n" + indent

    def pairs_for(p, name, which):
        uses = p[1] if which == "all" else p[1][:1]
        pairs = [(u, wrapped(u) % name) for u in uses]
        pairs.append(decl_text(p, name))             # last: at the same start a use is spliced before the insertion
        return pairs

    for p in plans:
        ctx.edit("fieldptr %s all@%d" % (p[0], p[2]), pairs_for(p, "fp%d" % fresh, "all"))
    # every path at once (greedy, no overlapping replacements)
    if len(plans) >= 2:
        chosen, taken, pairs, k = [], [], [], fresh
        for p in plans[:MAX_ALL_COMBO]:
            sp = [span(u) for u in p[1]]
            if any(a < d[1] and d[0] < b for a, b in sp for d in taken):
                continue
            taken += sp
            pairs += pairs_for(p, "fp%d" % k, "all")
            chosen.append(p)
            k += 1
        if len(chosen) >= 2:
            # a path whose use lies inside a replaced use of another path would be edited twice: excluded above
            ctx.edit("fieldptr every path (%d)" % len(chosen), pairs)
    for p in plans:
        if len(p[1]) > 1:
            ctx.edit("fieldptr %s first@%d" % (p[0], p[2]), pairs_for(p, "fp%d" % fresh, "first"))
    return list(ctx.out)
