"""intdecl: one integer declaration the target uses gets the other signedness.

  'intdecl field NAME'    in a struct: 'int NAME;' <-> 'unsigned int NAME;' (also short), when the target reads '->NAME' or '.NAME'
  'intdecl global NAME'   'extern int NAME;' <-> 'extern unsigned int NAME;', when the target uses NAME
  'intdecl param NAME'    the target's own parameter 'int NAME' <-> 'unsigned int NAME' (the definition only)

The game's real types are unknown to us; sign decides compare, shift and divide instructions and which register a
value is kept in. Built from past fixes that flipped a field or a parameter and nothing else. Skipped: bitfields,
arrays, pointers, a name declared twice with different types, names inside comments.
Copied from the C++ repo's tools/rewordings/intdecl.py.
"""
import re

from lsc4fleet.matching import rewordings

FLIP = {"int": "unsigned int", "unsigned int": "int", "unsigned": "int", "short": "unsigned short", "unsigned short": "short",
        "long": "unsigned long", "unsigned long": "long"}
TYPE = r"((?:unsigned\s+)?(?:int|short|long)|unsigned)"


def _norm(t):
    return " ".join(t.split())


def edits(text, addr, sym=None):
    src = rewordings.Source(text)
    fn = src.function(addr, sym)
    if fn is None:
        return []
    fa, fb = src.span(fn)
    body = text[fa:fb]
    used = lambda nm: re.search(r"(?:->|\.)\s*%s\b" % re.escape(nm), body)
    out = []
    # own parameters
    fd = fn.child_by_field_name("declarator")
    while fd is not None and fd.type != "function_declarator":
        fd = fd.child_by_field_name("declarator")
    if fd is not None:
        for p in fd.child_by_field_name("parameters").named_children:
            if p.type != "parameter_declaration":
                continue
            d, t = p.child_by_field_name("declarator"), p.child_by_field_name("type")
            if d is None or d.type != "identifier" or t is None:
                continue
            ts = _norm(src.text_of(t))
            if ts in FLIP:
                a, b = src.span(t)
                out.append(("intdecl param " + src.text_of(d), text[:a] + FLIP[ts] + text[b:]))
    # fields and globals, declaration by declaration
    for x in cst_walk(src.root):
        if x.type == "field_declaration":
            t, ds = x.child_by_field_name("type"), x.children_by_field_name("declarator")
            if t is None or len(ds) != 1 or ds[0].type != "field_identifier" or _norm(src.text_of(t)) not in FLIP:
                continue
            if x.parent is None or x.parent.type != "field_declaration_list":
                continue
            if any(c.type == "bitfield_clause" for c in x.children):
                continue
            nm = src.text_of(ds[0])
            if used(nm) and sum(1 for y in cst_walk(src.root) if y.type == "field_identifier" and src.text_of(y) == nm
                                and y.parent.type == "field_declaration") == 1:
                a, b = src.span(t)
                out.append(("intdecl field " + nm, text[:a] + FLIP[_norm(src.text_of(t))] + text[b:]))
        elif x.type == "declaration" and re.match(r"\s*extern\b", src.text_of(x)):
            t, ds = x.child_by_field_name("type"), x.children_by_field_name("declarator")
            if t is None or len(ds) != 1 or ds[0].type != "identifier" or _norm(src.text_of(t)) not in FLIP:
                continue
            nm = src.text_of(ds[0])
            if re.search(r"\b%s\b" % re.escape(nm), body):
                a, b = src.span(t)
                out.append(("intdecl global " + nm, text[:a] + FLIP[_norm(src.text_of(t))] + text[b:]))
    return out


def cst_walk(n):
    stack = [n]
    while stack:
        x = stack.pop()
        yield x
        stack.extend(reversed(x.children))
