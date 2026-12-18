"""floatconst: a float global read from the constant pool becomes a literal (or a static const of that value).

For each 'extern [const] float g_XXXXXXXX;' the value is the float the game's image holds at XXXXXXXX. Edits:
  all static / all literal   every eligible global at once (2 or more)
  static                     the extern line becomes 'static const float g_X = <value>;'
  literal                    every read becomes the literal and the extern line goes
  literal one                one read becomes the literal (the global has 2 or more reads, the extern stays)
Skipped: a global that is written, has its address taken, is volatile or an array/pointer, declared twice, has no
reads or no value in the image. Real fixes: 8247BA90, 826919C8, 82691CD0 (one change each).
"""
import re, struct
from decimal import Decimal

from lsc4fleet.matching import rewordings


NAME = re.compile(r"^g_([0-9A-F]{8})$")
ONE_PER_GLOBAL = 8


def literal(v):
    """Shortest decimal with '.' or exponent and an f suffix that rounds to the same 32-bit float (negatives in
    parentheses by the caller)."""
    want = struct.pack(">f", v)
    for p in range(1, 10):
        s = "%.*g" % (p, v)
        try:
            if struct.pack(">f", float(s)) == want:
                break
        except OverflowError:
            continue
    else:
        s = "%.9g" % v
    if "e" in s:
        exp = int(s.split("e")[1])
        if -5 <= exp <= 8:                                   # plain digits read better than 5e+01
            s = format(Decimal(s), "f")
    if not any(c in s for c in ".eE"):
        s += ".0"
    return s + "f"


def _written(n):
    p = n.parent
    if p is None:
        return False
    if p.type == "assignment_expression" and p.child_by_field_name("left") == n:
        return True
    if p.type == "update_expression":
        return True
    if p.type == "pointer_expression":
        op = p.child_by_field_name("operator")
        return op is not None and op.type == "&"
    if p.type == "parenthesized_expression":
        return _written(p)
    return False


def edits(text, addr, sym=None):
    src = rewordings.Source(text)
    T, span = src.text_of, src.span
    nodes = list(rewordings.walk(src.root))
    target = src.function(addr, sym)
    tspan = span(target) if target is not None else None

    # declarations of candidate globals
    decls = {}                                 # name -> [(declaration node, declarator node)]
    for d in nodes:
        if d.type != "declaration" or d.has_error:
            continue
        kids = d.named_children
        if not any(k.type == "primitive_type" and T(k) == "float" for k in kids):
            continue
        for k in kids:
            if k.type == "identifier" and NAME.match(T(k)):
                decls.setdefault(T(k), []).append((d, k))
    order, info = [], {}
    for name, ds in decls.items():
        m = NAME.match(name)
        d, k = ds[0]
        if len(ds) != 1 or d.parent is None or d.parent.type != "translation_unit":
            continue
        if any(c.type == "type_qualifier" and T(c) == "volatile" for c in d.named_children):
            continue
        if any(c.type == "storage_class_specifier" and T(c) == "static" for c in d.named_children):
            continue
        uses = [n for n in nodes if n.type == "identifier" and T(n) == name and n != k]
        if not uses or any(_written(u) for u in uses):
            continue
        v = rewordings.image_float(int(m.group(1), 16))
        if v is None:
            continue
        uses.sort(key=lambda u: span(u)[0])
        info[name] = (d, uses, v)
    if not info:
        return []

    def in_target(n):
        return tspan is not None and tspan[0] <= span(n)[0] < tspan[1]

    order = sorted(info, key=lambda g: (not any(in_target(u) for u in info[g][1]), span(info[g][0])[0]))

    def lit(v, parens=True):
        s = literal(v)
        return "(%s)" % s if parens and (s.startswith("-") or struct.pack(">f", v)[0] & 0x80) else s

    def build(statics, literals, one=None):
        """statics/literals: sets of global names; one: a single use node to replace by its literal."""
        reps = []                                           # (start, end, new)
        touched = {}
        for g in statics | literals:
            touched.setdefault(info[g][0], []).append(g)
        for d, gs in touched.items():
            a, b = span(d)
            declrs = [c for c in d.named_children if c.type != "primitive_type" and c.type not in
                      ("type_qualifier", "storage_class_specifier")]
            names = {T(c): c for c in declrs}
            keep = [T(c) for c in declrs if T(c) not in gs]
            head = text[a:span(declrs[0])[0]]
            parts = []
            if keep:
                parts.append(head + ", ".join(keep) + ";")
            for g in gs:
                if g in statics:
                    parts.append("static const float %s = %s;" % (g, lit(info[g][2], False)))
            new = "\n".join(parts)
            if not new:                                      # drop the whole line when the declaration is alone on it
                ls = text.rfind("\n", 0, a) + 1
                le = text.find("\n", b)
                le = len(text) if le < 0 else le
                if not text[ls:a].strip() and not text[b:le].strip():
                    a, b = ls, min(le + 1, len(text))
            reps.append((a, b, new))
        for g in literals:
            for u in info[g][1]:
                reps.append(span(u) + (lit(info[g][2]),))
        if one is not None:
            g = T(one)
            reps.append(span(one) + (lit(info[g][2]),))
        t = text
        for a, b, new in sorted(reps, reverse=True):
            t = t[:a] + new + t[b:]
        return t

    out = []
    allg = set(order)
    if len(order) >= 2:
        out.append(("floatconst all static", build(allg, set())))
        out.append(("floatconst all literal", build(set(), allg)))
    for g in order:
        out.append(("floatconst %s static" % g, build({g}, set())))
        out.append(("floatconst %s literal" % g, build(set(), {g})))
    for g in order:
        uses = info[g][1]
        if len(uses) < 2:
            continue
        uses = sorted(uses, key=lambda u: (not in_target(u), span(u)[0]))[:ONE_PER_GLOBAL]
        for u in uses:
            out.append(("floatconst %s literal one@%d" % (g, span(u)[0]), build(set(), set(), one=u)))
    return out
