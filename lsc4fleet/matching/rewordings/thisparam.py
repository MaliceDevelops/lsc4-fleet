"""thisparam: a free function whose first parameter is a pointer, written as the class method it most likely was.

  'R Sub_X(void* self, A a) { .. self .. }'  ->  'struct Self_X { R Sub_X(A a); };  R Self_X::Sub_X(A a) { .. ((void*)this) .. }'
  (form 'cast'), or with 'void* self = (void*)this;' first in the body (form 'local'; the only one when self is assigned to).

The arguments keep their registers; cl numbers the parameters differently, which can flip the operands of an fadds or the order
of two equal choices. Found on 827C3B70 (98/99 for ten earlier tries): an unused ninth parameter closed it, which no caller
passes; a method closes it too. The struct is empty and new, so the type of the pointer (void*, only declared, const) does not matter.
Skipped: a method already, a first parameter that is not a single-name pointer, variadic functions.

Copied from the C++ repo's tools/rewordings/thisparam.py.
"""
import re

NAME = re.compile(r"\b(Sub_[0-9A-Fa-f]{8}|[A-Za-z_]\w*)\s*\(")
FIRST = re.compile(r"\s*((?:const\s+|volatile\s+|struct\s+|unsigned\s+|signed\s+)*[A-Za-z_]\w*\s*(?:const\s*)?\*+"
                   r"(?:\s*(?:const|__restrict)\b)*)\s*([A-Za-z_]\w*)\s*$")


def _blank(text):
    """Comments and strings blanked, same length."""
    return re.sub(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", lambda m: re.sub(r"[^\n]", " ", m[0]), text, flags=re.S)


def _close(s, i, pair):
    d = 0
    for k in range(i, len(s)):
        if s[k] == pair[0]:
            d += 1
        elif s[k] == pair[1]:
            d -= 1
            if d == 0:
                return k
    return None


def _definition(text, code, name):
    """(start of the declaration, name start, '(' , ')', '{', '}') of the free function's definition."""
    for m in re.finditer(r"\b%s\s*\(" % re.escape(name), code):
        o = m.end() - 1
        c = _close(code, o, "()")
        if c is None:
            continue
        b = re.match(r"\s*\{", code[c + 1:])
        if not b:
            continue
        brace = c + b.end()
        end = _close(code, brace, "{}")
        start = max(code.rfind(x, 0, m.start()) for x in ";}") + 1
        start = max(start, *(k.end() for k in re.finditer(r"(?m)^[ \t]*#(?:[^\n]*\\\n)*[^\n]*\n", code[:m.start()])), 0) if "#" in code[:m.start()] else start
        head = code[start:m.start()]
        if end is None or "::" in head or "{" in head or "extern" in head or not head.strip():
            continue
        start += len(head) - len(head.lstrip())
        return start, m.start(), o, c, brace, end
    return None


def _split(params):
    out, d, cur = [], 0, ""
    for ch in params:
        d += (ch in "(<[") - (ch in ")>]")
        if ch == "," and d == 0:
            out.append(cur); cur = ""
        else:
            cur += ch
    return out + [cur]


def edits(text, addr, sym=None):
    code = _blank(text)
    names = ["Sub_" + addr.upper()]
    if sym:
        names.insert(0, re.sub(r"^\?|@.*$", "", sym))
    for name in dict.fromkeys(names):
        d = _definition(text, code, name)
        if d:
            break
    else:
        return []
    start, ns, o, c, brace, end = d
    ps = _split(code[o + 1:c])
    m = FIRST.match(ps[0])
    if not m or "..." in ps[-1]:
        return []
    ty, self_ = m[1].strip(), m[2]
    rest = text[o + 1 + len(ps[0]) + 1:c].strip() if len(ps) > 1 else ""
    ret = re.sub(r"\b(?:static|__declspec\s*\(\s*\w+\s*\))\s*", "", text[start:ns])
    cls = "Self_" + addr.upper()
    if re.search(r"\b%s\b" % cls, code):
        return []
    head = "struct %s { %s%s(%s); };\n%s%s::%s(%s)%s" % (cls, ret, name, rest, ret, cls, name, rest, text[c + 1:brace])
    body, bcode = text[brace:end + 1], code[brace:end + 1]
    uses = [u for u in re.finditer(r"(?<![\w.])(?<!->)%s\b" % re.escape(self_), bcode)]
    changed = re.search(r"(?<![\w.>])%s\s*(?:=(?!=)|\+=|-=|\+\+|--)|(?:\+\+|--|&)\s*%s\b(?!\s*(?:->|\.|\[))" % (self_, self_), bcode)
    out = []
    bare = re.sub(r"\s*\b__restrict\b", "", ty)
    if not changed:
        new, pos = "", 0
        for u in uses:
            new += body[pos:u.start()] + "((%s)this)" % bare
            pos = u.end()
        out.append(("thisparam cast", text[:start] + head + new + body[pos:] + text[end + 1:]))
    out.append(("thisparam local", text[:start] + head + "{\n    %s %s = (%s)this;" % (ty, self_, bare) + body[1:] + text[end + 1:]))
    return out
