"""reread: where a value sits in a named local, one use reads the original expression again.

    reread NAME@N       one use of the local becomes the expression it was last given; the other uses keep the local
    reread NAME all@N   every use does, the local stays
    reread NAME drop@N  every use does, and the local's declaration goes

Built from the one-line fixes of 2026-12-18 (828BA200: 'character->front.v' -> 'shot->character->front.v'), which
closed near misses that had survived up to 1,300 other variants. Skipped: a local whose address is taken, an
expression with calls or other effects, and a use after one of the expression's own locals was written again. A store
through a pointer in between is not checked: match.py's EXACT is the judge of that. Copied from the C++ repo's tools/rewordings/reread.py.
"""
import collections

from lsc4fleet.matching import rewordings


def _ident(decl):
    while decl is not None and decl.type in ("pointer_declarator", "init_declarator"):
        decl = decl.child_by_field_name("declarator")
    return decl if decl is not None and decl.type == "identifier" else None


def _function(ctx):
    src, T = ctx.src, ctx.T
    start, stop = (lambda n: src.span(n)[0]), (lambda n: src.span(n)[1])
    defs, addressed = [], set()
    writes, reads = collections.defaultdict(list), collections.defaultdict(list)
    for n in ctx.nodes:
        if n.type == "init_declarator":
            d, val = n.child_by_field_name("declarator"), n.child_by_field_name("value")
            name = _ident(d)
            if name is not None and d.type != "reference_declarator":
                writes[T(name)].append(start(n))
                if val is not None and val.type not in ("initializer_list", "argument_list"):
                    defs.append((T(name), val, stop(n), n.parent))
        elif n.type == "assignment_expression":
            left = n.child_by_field_name("left")
            if left.type == "identifier":
                writes[T(left)].append(start(n))
                if T(n.child_by_field_name("operator")) == "=":
                    defs.append((T(left), n.child_by_field_name("right"), stop(n), None))
                else:
                    addressed.add(T(left))       # 'x += 1' reads x too, and that read can't be replaced
        elif n.type == "update_expression":
            arg = n.child_by_field_name("argument")
            if arg.type == "identifier":
                writes[T(arg)].append(start(n))
                addressed.add(T(arg))
        elif n.type == "pointer_expression" and T(n.child_by_field_name("operator")) == "&":
            arg = n.child_by_field_name("argument")
            if arg.type == "identifier":
                addressed.add(T(arg))
        elif n.type == "identifier":
            p = n.parent
            if p.type == "assignment_expression" and p.child_by_field_name("left") == n:
                continue
            if p.type in ("pointer_declarator", "update_expression", "reference_declarator", "array_declarator"):
                continue
            if p.type == "init_declarator" and p.child_by_field_name("value") != n:
                continue
            if p.type == "declaration" or (p.type == "call_expression" and p.child_by_field_name("function") == n):
                continue
            reads[T(n)].append(n)
    one, every = [], []
    for name, val, end, decl in defs:
        if name in addressed or any(x.type in rewordings.EFFECTS for x in rewordings.walk(val)):
            continue
        inputs = {T(x) for x in rewordings.walk(val) if x.type == "identifier"}
        if name in inputs:
            continue
        until = min([w for w in writes[name] if w >= end] or [len(ctx.text)])
        uses = [r for r in reads[name] if end <= start(r) < until
                and not any(end <= w < start(r) for i in inputs for w in writes[i])]
        new = ctx.wrap(val)
        one += [("reread %s@%d" % (name, start(r)), [(r, new)]) for r in uses]
        pairs = [(r, new) for r in uses]
        if len(uses) > 1:
            every.append(("reread %s all@%d" % (name, end), pairs))
        alone = decl is not None and decl.type == "declaration" and len(writes[name]) == 1 and \
            sum(c.type.endswith("declarator") or c.type == "identifier" for c in decl.named_children) == 1 and \
            decl.parent is not None and decl.parent.type == "compound_statement"
        if alone and uses and len(uses) == len(reads[name]):
            every.append(("reread %s drop@%d" % (name, end), pairs + [(decl, "")]))
    for label, pairs in one + every:
        ctx.edit(label, pairs)


def edits(text, addr, sym=None):
    out = []
    for ctx in rewordings.contexts(text, addr, sym):
        _function(ctx)
        out += ctx.out
    return out
