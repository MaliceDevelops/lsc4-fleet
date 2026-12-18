"""calleebody: a matched callee's real source replaces its prototype, as a __declspec(noinline) function above the target.

When cl has compiled a function earlier in the same file, it knows which registers that function leaves alone and whether
it keeps a pointer it was given, and allocates the caller accordingly (a value stays in r10 across the bl, a reload goes
away). The game's functions sat together in one file; our near misses declare every callee. Built from HOW-TO-MATCH's
"Put its real, matched source in the file as noinline" notes and from past fixes that gave a prototype a body.

For a callee `Sub_X` the file only declares, that src/X.cpp matches with the target's own flags:
  one   'calleebody Sub_X'        the prototype becomes X's source, every other name in it suffixed, calls cast their
                                  pointer arguments to X's own parameter types
  all   'calleebody all N'        every such callee at once
Callees that call nothing themselves come first (cl knows nothing about what an unknown callee does), nearest address first.

Skipped: a callee that is not a plain function in its src file, calls something (leaf only), is used other than in calls,
whose parameter count differs from a call's, that returns void where the result is used, or has #pragma lines.
Copied from the C++ repo's tools/rewordings/calleebody.py.
"""
import functools, os, re

from lsc4fleet.matching import rewordings

def _repo():
    """The C++ clone whose src/ and matches.csv hold the matched callees: CPP_REPO, else the fleet's clone, else none."""
    from lsc4fleet.core import common
    return os.environ.get("CPP_REPO") or common.CPP_CLONE or ""


def _load_rows():
    """matches.csv of the checkout: {ADDR: row}, or {} when it is missing."""
    import csv
    path = os.path.join(_repo(), "matches.csv")
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8", newline="") as f:
        return {r["address"].upper(): r for r in csv.DictReader(f)}


_HEADER = re.compile(r"^//\s*symbol:\s*([^,\s]+)\s*,\s*flags:\s*(/\w+(?:\s+/\w+)*)")


def _header_settings(text):
    """(symbol, flags) from a near miss's '// symbol: X, flags: /O2' line in its top comment block, else (None, None)."""
    for line in text.split("\n"):
        if not line.startswith("//"):
            break
        m = _HEADER.match(line)
        if m:
            return m.group(1), " ".join(m.group(2).split())
    return None, None



NAME = re.compile(r"^Sub_([0-9A-Fa-f]{8})$")
KEYWORDCALLS = re.compile(r"^(?:_\w+|f?abs[fl]?|sqrtf?|sizeof)$")       # intrinsics: __fsel, _ReadWriteBarrier, ...
PTR = {"pointer_declarator", "reference_declarator", "abstract_pointer_declarator", "abstract_reference_declarator"}
MAX_LINES = 220


def _declarator_name(T, n):
    """The name a declarator declares, through pointers, arrays, function and parentheses; None for a qualified one."""
    while n is not None:
        if n.type in ("identifier", "type_identifier", "field_identifier"):
            return T(n)
        if n.type == "qualified_identifier":
            return None
        c = n.child_by_field_name("declarator")
        if c is None:
            named = [x for x in n.named_children if x.type.endswith("declarator") or x.type in ("identifier", "type_identifier")]
            c = named[0] if named else None
        n = c
    return None


def _fdecl(n):
    """The function_declarator of a declaration or definition (through pointer and reference returns), else None."""
    d = n.child_by_field_name("declarator")
    while d is not None and d.type in ("pointer_declarator", "reference_declarator"):
        d = d.child_by_field_name("declarator") or (d.named_children[-1] if d.named_children else None)
    return d if d is not None and d.type == "function_declarator" else None


def _params(src, fd):
    """[(type text, name or None)] of a function declarator, or None when a parameter is variadic or unusual."""
    T, out = src.text_of, []
    ps = fd.child_by_field_name("parameters")
    for p in ps.children:
        if p.type in ("(", ")", ",", "comment"):
            continue
        if p.type != "parameter_declaration" or p.has_error:
            return None
        d = p.child_by_field_name("declarator")
        name, a, b = None, *src.span(p)
        if d is not None:
            x = d
            while x.type in PTR and x.named_children:
                y = x.child_by_field_name("declarator") or x.named_children[-1]
                if y.type in ("type_qualifier", "ms_pointer_modifier", "ms_restrict_modifier"):
                    break
                x = y
            if x.type == "identifier":
                name, b = T(x), src.span(x)[0]
            elif x.type not in PTR and not x.type.startswith("abstract_pointer") and not x.type.startswith("abstract_ref"):
                return None                                          # arrays, function pointers
        out.append((" ".join(src.text[a:b].split()), name))
    if len(out) == 1 and out[0] == ("void", None):
        return []
    return out


def _ret(src, n, fd):
    """The return type text of a declaration or definition: what stands before the name, without storage words."""
    t = src.text[src.span(n)[0]:src.span(fd)[0]]
    t = re.sub(r'\b(?:extern\s*"C"|extern|static|inline|__forceinline|__inline|__declspec\s*\([^)]*\))', " ", t)
    return " ".join(t.split())


def _top(root):
    """Top-level nodes, looking into extern "C" { } and preprocessor-free groups."""
    for n in root.children:
        if n.type == "linkage_specification":
            b = n.child_by_field_name("body")
            if b is not None and b.type == "declaration_list":
                yield n, None                                        # a block: callers skip the file
            else:
                yield n, b
        else:
            yield n, n


class Callee:
    """What src/X.cpp gives: the pieces to paste, its parameters and return type. .why says why it can't be used."""

    def __init__(self, addr, text):
        self.addr, self.why = addr, None
        self.includes = re.findall(r"(?m)^[ \t]*#[ \t]*include[^\n]*", text)
        if re.search(r"(?m)^[ \t]*#[ \t]*(?!include|define)\w+", text) or re.search(r"\b(?:namespace|__asm|using)\b", text):
            self.why = "preprocessor, namespace or asm"
            return
        if text.count("\n") > MAX_LINES:
            self.why = "long"
            return
        src = self.src = rewordings.Source(text)
        T = src.text_of
        self.globals, self.keep, names, self.fn = [], [], set(), None
        defined, protos = set(), set()
        for outer, n in _top(src.root):
            if n is None:
                self.why = "extern C block"
                return
            if n.type in ("comment", ";", "preproc_include"):
                continue
            if n.type in ("preproc_def", "preproc_function_def"):
                names.add(T(n.child_by_field_name("name")))
                self.keep.append(T(outer).rstrip() + "\n")
                continue
            fd = _fdecl(n)
            if n.type == "function_definition":
                nm = _declarator_name(T, fd) if fd is not None else None
                if nm is not None and nm.upper() == "SUB_" + addr:
                    self.fn, self.outer, self.fd = n, outer, fd
                    continue
                if nm is not None:
                    defined.add(nm)
                    names.add(nm)
                self.keep.append(T(outer))
                continue
            if n.type == "declaration" and fd is not None:
                protos.add(_declarator_name(T, fd))
                continue                                             # a leaf needs no prototypes
            if n.type == "declaration" and re.match(r"\s*extern\b", T(outer)):
                ds = [c for c in n.named_children if c.type in
                      ("identifier", "array_declarator", "pointer_declarator", "reference_declarator")]
                ty = n.child_by_field_name("type")
                if len(ds) != 1 or ty is None:
                    self.why = "extern list"
                    return
                self.globals.append((_declarator_name(T, ds[0]), T(outer), n, ds[0]))
                continue
            for x in rewordings.walk(n):
                if x.type in ("struct_specifier", "class_specifier", "union_specifier", "enum_specifier") \
                        and x.child_by_field_name("body") is not None and x.child_by_field_name("name") is not None:
                    names.add(T(x.child_by_field_name("name")).split("<")[0])
                elif x.type == "enumerator":
                    names.add(T(x.child_by_field_name("name")))
            if n.type in ("struct_specifier", "class_specifier", "union_specifier") and n.child_by_field_name("name") is not None:
                names.add(T(n.child_by_field_name("name")).split("<")[0])
            if n.type in ("type_definition", "declaration", "template_declaration"):
                for d in n.children_by_field_name("declarator"):
                    nm = _declarator_name(T, d)
                    if nm:
                        names.add(nm)
                if n.type == "template_declaration":
                    for c in n.named_children:
                        nm = c.child_by_field_name("name") or (_fdecl(c) if c.type == "function_definition" else None)
                        if nm is not None:
                            names.add(T(nm) if nm.type != "function_declarator" else _declarator_name(T, nm) or "")
            self.keep.append(T(outer) + ("" if T(outer).rstrip().endswith((";", "}")) and n.type not in
                                         ("struct_specifier", "class_specifier", "union_specifier", "enum_specifier") else ";"))
        if self.fn is None:
            self.why = "not a plain function"
            return
        self.names = {x for x in names if x}
        self.params = _params(src, self.fd)
        if self.params is None or src.root.has_error:
            self.why = "parameters or parse error"
            return
        self.ret = _ret(src, self.outer, self.fd)
        for x in rewordings.walk(src.root):
            if x.type == "call_expression":
                f = x.child_by_field_name("function")
                if f.type == "identifier" and (T(f) in defined or KEYWORDCALLS.match(T(f))) or f.type == "template_function":
                    continue
                if f.type == "field_expression" and not re.search(r"vt|->\*", T(f)) and \
                        re.search(r"\b%s\s*\([^;]*\)\s*(?:const\s*)?\{" % re.escape(T(f.child_by_field_name("field"))), src.text):
                    continue
                if f.type == "primitive_type" or T(f) in self.names:
                    continue
                self.why = "calls " + T(f)[:30]
                return
            if x.type in ("new_expression", "delete_expression") and "new (" not in T(x) and "new(" not in T(x):
                self.why = "new"
                return

    def paste(self, text, protos_in_text, newname=None):
        """(source block, rename function for type texts): the callee's file with its own names suffixed."""
        suf, T = "_cb" + self.addr, self.src.text_of
        ren = {}
        for nm in self.names:
            ren[nm] = nm + suf
        out = []
        for nm, whole, n, d in self.globals:
            if nm is None:
                return None
            m = re.search(r"\bextern\b([^;]*?)\b%s\b([^;]*);" % re.escape(nm), text)
            if not m:
                out.append(whole)
            elif " ".join(m.group(0).split()) != " ".join(whole.split()):
                # the file declares it with another type: the callee reads it through its own
                ty = " ".join(re.sub(r"^\s*extern\s*(?:\"C\"\s*)?", "", whole).split(nm)[0].split())
                dims = whole.split(nm, 1)[1].strip().rstrip(";").strip()
                if "&" in ty or dims.count("[") > 1 or (dims and not dims.startswith("[")):
                    return None
                ty = re.sub(r"\b(%s)\b" % "|".join(map(re.escape, self.names)), lambda m: m.group(1) + suf, ty) if self.names else ty
                ren[nm] = "((%s*)&%s)" % (ty, nm) if dims else "(*(%s*)&%s)" % (ty, nm)
        rx = re.compile(r"(?<![\w#])(%s)\b" % "|".join(sorted(map(re.escape, ren), key=len, reverse=True))) if ren else None
        def rename(s):
            return rx.sub(lambda m: ren[m.group(1)], s) if rx else s       # one pass: a cast's own global name stays

        c, d = self.src.span(self.outer), self.src.span(self.fd)
        head, body = self.src.text[c[0]:d[0]], self.src.text[d[0]:c[1]]
        linkage = ""
        if newname:
            body = re.sub(r"(?i)\bsub_%s\b" % self.addr, newname, body, count=1)
        fn = "%s__declspec(noinline) %s %s" % (linkage, self.ret, body)
        pieces = [rename(x) for x in self.keep + out] + [rename(fn)]
        if "_ReadWriteBarrier" in fn:
            pieces.insert(0, 'extern "C" void _ReadWriteBarrier(void);')
        return "\n".join(x.strip("\n") for x in pieces) + "\n", rename


@functools.lru_cache(maxsize=None)
def load(addr):
    if not _repo():
        return None
    path = os.path.join(_repo(), "src", addr + ".cpp")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8", errors="replace") as f:
        return Callee(addr, f.read().replace("\r\n", "\n"))


@functools.lru_cache(maxsize=None)
def _rows():
    return _load_rows()


def _flags(text, addr):
    """The near miss's flags: its header, else its matches.csv row (a past near miss), else /O2."""
    _, f = _header_settings(text)
    r = _rows().get(addr.upper())
    return set((f or (r["flags"] if r else "") or "/O2").split())


def _cast(want, have, arg):
    w, h = want.endswith("&"), (have or "").endswith("&")
    if want.endswith("*"):
        return "(%s)(%s)" % (want, arg) if not h else "(%s)&(%s)" % (want, arg)
    if w:
        base = want[:-1].strip()
        return "*(%s*)(%s)" % (base, arg) if (have or "").endswith("*") else "(%s)(%s)" % (want, arg)
    if (have or "").endswith("*") and not want.endswith("*"):
        return "(%s)(%s)" % (want, arg)                              # a pointer passed where the callee takes an integer
    return arg


def _plans(text, addr, sym=None, reasons=None):
    """[(callee, name, [(start, end, new)], includes)] for each callee that can be pasted."""
    src = rewordings.Source(text)
    T, target = src.text_of, src.function(addr, sym)
    if target is None:
        return []
    why = reasons if reasons is not None else {}
    decls, bodies = {}, set()
    for outer, n in _top(src.root):
        if n is None:
            continue
        fd = _fdecl(n)
        nm = _declarator_name(T, fd) if fd is not None else None
        if not nm:
            continue
        if n.type == "function_definition":
            bodies.add(nm)
        elif n.type == "declaration" and NAME.match(nm):
            decls.setdefault(nm, []).append((outer, n, fd))
    uses = {}
    for x in rewordings.walk(src.root):
        if x.type == "identifier" and T(x) in decls:
            uses.setdefault(T(x), []).append(x)
    mine, out = _flags(text, addr), []
    for nm, ds in decls.items():
        a = NAME.match(nm).group(1).upper()
        if a == addr.upper() or nm in bodies or len(ds) != 1:
            continue
        outer, n, fd = ds[0]
        if sum(1 for c in n.children if c.type.endswith("declarator")) != 1:
            continue
        c = load(a)
        if c is None:
            why[nm] = "no source"
            continue
        row = _rows().get(a)
        if c.why or row is None or set((row["flags"] or "/O2").split()) != mine:
            why[nm] = c.why or "other flags"
            continue
        # The nodes of fd's own name and the calls
        calls, ok = [], True
        for u in uses.get(nm, []):
            p = u.parent
            if p == fd:
                continue
            if p is None or p.type != "call_expression" or p.child_by_field_name("function") != u:
                ok = False
                break
            calls.append(p)
        have = _params(src, fd)
        if not ok or not calls or have is None:
            why[nm] = "used other than in calls"
            continue
        pasted = c.paste(text, decls, nm)
        if pasted is None:
            why[nm] = "global declared differently"
            continue
        block, ren = pasted
        ret0, ret1 = _ret(src, outer, fd), ren(c.ret)
        pairs = [(src.span(outer), block)]
        for k in calls:
            args = [x for x in k.child_by_field_name("arguments").named_children if x.type != "comment"]
            if len(args) != len(c.params):
                why[nm] = "argument count"
                ok = False
                break
            if any(x.type == "call_expression" and T(x.child_by_field_name("function")) in decls
                   for g in args for x in rewordings.walk(g)):
                why[nm] = "nested call"
                ok = False
                break
            for i, g in enumerate(args):
                want = ren(c.params[i][0])
                h = have[i][0] if i < len(have) else None
                if want != h:
                    new = _cast(want, h, T(g))
                    if new != T(g):
                        pairs.append((src.span(g), new))
            if ret0 != ret1 and k.parent.type != "expression_statement":
                if ret1 == "void" or ret0.endswith("&") != ret1.endswith("&"):
                    why[nm] = "return type"
                    ok = False
                    break
                if not ret0.endswith("&"):
                    s, e = src.span(k)
                    pairs += [((s, s), "((%s)" % ret0), ((e, e), ")")]
        if ok:
            out.append((abs(int(a, 16) - int(addr, 16)), nm, pairs, c.includes))
    return [(nm, p, i) for _, nm, p, i in sorted(out, key=lambda x: x[0])]


def _apply(text, pairs, includes):
    for (a, b), new in sorted(pairs, key=lambda p: p[0], reverse=True):
        text = text[:a] + new + text[b:]
    have = {" ".join(x.split()) for x in re.findall(r"(?m)^[ \t]*#[ \t]*include[^\n]*", text)}
    add = [x.strip() for x in dict.fromkeys(includes) if " ".join(x.split()) not in have]
    if add:
        # above everything but the header comment, which match.py and reword.py read the settings from
        lines, k = text.split("\n"), 0
        while k < len(lines) and lines[k].startswith("//"):
            k += 1
        text = "\n".join(lines[:k] + add + lines[k:])
    return text


def edits(text, addr, sym=None):
    plans = _plans(text, addr, sym)
    out = [("calleebody " + nm, _apply(text, p, i)) for nm, p, i in plans]
    if len(plans) > 1:
        allp = [x for _, p, _ in plans for x in p]
        out.insert(0, ("calleebody all %d" % len(plans), _apply(text, allp, [x for _, _, i in plans for x in i])))
    return out
