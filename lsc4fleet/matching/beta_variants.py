"""Bounded source hypotheses for the opt-in combined matcher. No compiler, flags, ranking or verdict here.

``compositions`` accepts decoded variant blocks from ONE reply, never files from separate turns. These
are model-authored hypotheses, not a claim of C++ equivalence. The local operators below, unlike the
model edits, must prove their own narrow preconditions. Both public helpers always run the fleet source
veto and accept the caller's repository-specific veto; a caller must still compile using its usual gates.
"""
import itertools
import re
from bisect import bisect_left
from collections import namedtuple

from lsc4fleet.core import source_rules


MAX_AXES, MAX_EDITS, MAX_COMPOSITIONS = 3, 4, 2
MAX_SOURCE, MAX_ANCHOR = 128 * 1024, 2048
Edit = namedtuple('Edit', 'start stop old new')


def _ok(src, veto):
    return (isinstance(src, str) and 0 < len(src) <= MAX_SOURCE and not source_rules.banned(src)
            and source_rules.includes_ok(src) and not (veto and veto(src)))


def _unique(text, needle):
    """str.count misses overlapping occurrences (e.g. 'aa' in 'aaa')."""
    i = text.find(needle)
    return i if i >= 0 and text.find(needle, i + 1) < 0 else -1


def _apply(src, edits):
    """Apply immutable original offsets, right to left; reject any overlapping ranges."""
    end = len(src)
    for e in sorted(edits, key=lambda e: e.start, reverse=True):
        if e.stop > end:
            return None
        src = src[:e.start] + e.new + src[e.stop:]
        end = e.start
    return src


# Anchors must be ordinary code, not a string/comment, directive or a line splice. Unsupported literal
# syntax is opaque: don't try to parse raw strings. Offsets below always index the unchanged source.
OPAQUE = re.compile(r'''//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|^[ \t]*\#[^\n]*''', re.M | re.S)
OPAQUE_MARK = re.compile(r'''//|/\*|\*/|["'\#\\]''')
IDENT = re.compile(r'[A-Za-z_][A-Za-z_0-9]*', re.ASCII)
BUILTINS = frozenset('bool char short int long signed unsigned float double const static true false return'.split())


def _context(src):
    if re.search(r'\\[ \t]*\r?\n|R"', src):
        return None
    # Keep length/offsets, blanking protected text to locate statement edges outside it. A malformed
    # string/comment delimiter that could make the rest opaque invalidates the entire interpretation.
    plain = OPAQUE.sub(lambda m: ' ' * len(m[0]), src)
    if OPAQUE_MARK.search(plain):
        return None
    return plain, [m.start() for m in re.finditer(r'[;{}]', plain)]


def _axis(src, obj, ctx, veto):
    if (not isinstance(obj, dict) or obj.keys() - {'replace', 'why'} or not isinstance(obj.get('why', ''), str)
            or not isinstance(obj.get('replace'), list) or not 1 <= len(obj['replace']) <= MAX_EDITS):
        return None
    plain, edges = ctx
    edits, names, sequential = [], set(), src
    for pair in obj['replace']:
        if (not isinstance(pair, (tuple, list)) or len(pair) != 2 or
                not all(isinstance(x, str) and x.strip() and len(x) <= MAX_ANCHOR for x in pair)):
            return None
        old, new = pair
        i = _unique(src, old)
        if i < 0 or old == new or OPAQUE_MARK.search(old) or OPAQUE_MARK.search(new) or '{' in old + new or '}' in old + new:
            return None
        j = i + len(old)
        if plain[i:j] != old or _unique(sequential, old) < 0:
            return None
        # Disallow partial identifier/numeric tokens; adjacent substitutions must not fuse tokens.
        word = lambda c: c.isalnum() or c == '_'
        if ((i and word(src[i - 1]) and (word(old[0]) or word(new[0]))) or
                (j < len(src) and word(src[j]) and (word(old[-1]) or word(new[-1])))):
            return None
        edits.append(Edit(i, j, old, new))
        sequential = sequential.replace(old, new, 1)
        # Include the surrounding statement, not just the raw strings: two numeric-only edits to the
        # very same variable aren't independent axes. Reject shared names conservatively (including
        # a common receiver); this is lexical independence, not alias analysis.
        a = bisect_left(edges, i)
        b = bisect_left(edges, j - 1)
        start = edges[a - 1] + 1 if a else 0
        stop = edges[b] + 1 if b < len(edges) else len(src)
        names.update(IDENT.findall(plain[start:stop] + ' ' + new))
    single = _apply(src, edits)
    if single != sequential or single == src or not _ok(single, veto):
        return None
    return edits, names - BUILTINS, single


def compositions(src, variants, *, limit=MAX_COMPOSITIONS, veto=None):
    """Up to two stable pairwise (source, reason) alternatives; paths, flags and symbols are not inputs.

    Pass at most the ordinary variant slots actually offered in this reply, in reply order. A dict may
    contain ``why`` and a ``replace`` list of [old, new] strings. Every anchor must be unique independently
    on the immutable input. All edits in each axis are kept together. Both orders must still resolve all
    of the other axis's anchors uniquely at their shifted original offsets. Never search an edit's output
    for a new place to apply another edit, however plausible. No broader fallback; [] means abstention.
    """
    if limit <= 0 or not _ok(src, veto) or not (ctx := _context(src)):
        return []
    axes, seen, result = [], {src.strip()}, []
    for n, obj in enumerate(itertools.islice(variants, MAX_AXES), 1):
        if axis := _axis(src, obj, ctx, veto):
            edits, names, text = axis
            axes.append((n, edits, names, text))
            seen.add(text.strip())
    for (a, left, lnames, lsrc), (b, right, rnames, rsrc) in itertools.combinations(axes, 2):
        if lnames & rnames:
            continue
        text = _apply(src, left + right)
        if text is None or text.strip() in seen:
            continue
        if any(_unique(other, e.old) != e.start + sum(len(o.new) - len(o.old) for o in others if o.stop <= e.start)
               for edits, other, others in ((left, rsrc, right), (right, lsrc, left)) for e in edits):
            continue
        if _ok(text, veto):
            seen.add(text.strip())
            result.append((text, 'combined reply variants %d+%d' % (a, b)))
            if len(result) >= min(limit, MAX_COMPOSITIONS):
                break
    return result


# A proof by accepting a deliberately SMALL language, not a regex replacement in general C++. One leaf
# function, by-value int/unsigned parameters and locals, straight-line scalar declarations, simple
# assignments and return; nothing indirect can observe a local's lifetime, address or declaration order.
# A full source with a header, macro, second scope, call, alias, volatile/unknown type or uninitialized
# read is outside this grammar, so even a plausible-looking expression in it yields no local alternative.
TOKEN = re.compile(r'//[^\n]*|/\*.*?\*/|[ \t\r\n]+|<<|[A-Za-z_][A-Za-z_0-9]*|[0-9]+|[(),{}=;+]', re.S)
TYPES = {('int',): 'int', ('unsigned',): 'unsigned', ('unsigned', 'int'): 'unsigned'}
RESERVED = set(('alignas alignof and and_eq asm auto bitand bitor bool break case catch char class compl const '
                'constexpr const_cast continue decltype default delete do double dynamic_cast else enum explicit export '
                'extern false float for friend goto if inline int long mutable namespace new noexcept not not_eq '
                'nullptr operator or or_eq private protected public register reinterpret_cast return short signed sizeof '
                'static static_assert static_cast struct switch template this thread_local throw true try typedef typeid '
                'typename union unsigned using virtual void volatile wchar_t while xor xor_eq').split())


def _typed(words):
    if len(words) < 2 or words[-1] in RESERVED or not re.fullmatch(r'[a-z][a-z0-9_]*', words[-1], re.ASCII):
        return None
    typ = TYPES.get(tuple(words[:-1]))
    return (typ, words[-1]) if typ else None


def _primitive_edits(src):
    # No line splicing, including a backslash in a comment preceding a newline. Files containing
    # includes/defines or literals are rejected below; no assumptions about header-defined macros.
    if '\\' in src or '\x00' in src:
        return []
    toks, last = [], 0
    for m in TOKEN.finditer(src):
        if m.start() != last:  # unsupported C++ token (including preprocessor, quotes, *, &, ...)
            return []
        last = m.end()
        if not (m[0].isspace() or m[0].startswith('/')):
            toks.append(m)
    if last != len(src) or not toks:
        return []
    w = [m[0] for m in toks]
    if '(' not in w or ')' not in w or w.count('{') != 1 or w.count('}') != 1 or w[-1] != '}':
        return []
    i, j = w.index('('), w.index(')')
    if (i < 2 or j <= i or w[j + 1:j + 2] != ['{'] or tuple(w[:i - 1]) not in TYPES or
            not IDENT.fullmatch(w[i - 1]) or w[i - 1] in RESERVED):
        return []
    types = {}
    params = w[i + 1:j]
    if params and params != ['void']:
        p = 0
        for end in [k for k, t in enumerate(params) if t == ','] + [len(params)]:
            decl = _typed(params[p:end])
            if not decl or decl[1] in types:
                return []
            typ, name = decl
            types[name], p = typ, end + 1
    initialized, edits = set(types), []

    def swap(kind, a, b, c, d):
        # Two delimited token spans; preserve all surrounding and intervening whitespace. Do not move
        # comments with the expression or declarations they may document.
        lo, mid1, mid2, hi = toks[a].start(), toks[b].end(), toks[c].start(), toks[d].end()
        text = src[lo:hi]
        if '/*' not in text and '//' not in text:
            edits.append((kind, lo, hi, src[mid2:hi] + src[mid1:mid2] + src[lo:mid1]))

    def expression(a, b):
        parts = w[a:b]
        if len(parts) == 1:
            return parts[0] in initialized or bool(re.fullmatch(r'0|[1-9][0-9]{0,3}', parts[0]))
        # A built-in unsigned int evaluated twice, with a constant shift valid for the 32-bit Xenon
        # type. There are no side effects, other operands, overloads, macro expansions or volatile reads.
        if len(parts) != 7:
            return False
        reverse = parts[0] == '('
        x, k = (parts[1], parts[3]) if reverse else (parts[0], parts[5])
        shape = ['(', x, '<<', k, ')', '+', x] if reverse else [x, '+', '(', x, '<<', k, ')']
        if (parts != shape or x not in initialized or types[x] != 'unsigned' or
                not re.fullmatch(r'0|[1-9][0-9]?', k) or int(k) >= 32):
            return False
        plus = a + (5 if reverse else 1)
        swap('unsigned-add-shift', a, plus - 1, plus + 1, b - 1)
        return True

    start, prev_uninit, returned = j + 2, None, False
    stmts = []   # (role, first token, ';' token, name, '=' offset) of each non-return statement, in order
    for end in [k for k in range(start, len(w) - 1) if w[k] == ';']:
        if start == end or returned:
            return []
        words = w[start:end]
        if words[0] == 'return':
            if not expression(start + 1, end):
                return []
            returned = True
        else:
            eq = words.index('=') if '=' in words else len(words)
            lhs = words[:eq]
            decl = _typed(lhs)
            if decl:
                typ, name = decl
                if name in types:
                    return []
                types[name] = typ
            elif len(lhs) == 1 and lhs[0] in types and eq < len(words):
                name = lhs[0]
            else:
                return []
            if eq == len(words):  # a new uninitialized built-in scalar, never a reference, class or array
                if prev_uninit is not None:
                    swap('declaration-order', prev_uninit, start - 1, start, end)
                prev_uninit = start
                stmts.append(('uninit', start, end, name, eq))
            else:
                if not expression(start + eq + 1, end):
                    return []
                initialized.add(name)
                prev_uninit = None
                stmts.append(('init' if decl else 'assign', start, end, name, eq))
        start = end + 1
    if not (returned and start == len(w) - 1):
        return []
    # Two operators on ADJACENT statements only, each changing one thing: where a local is declared, or whether
    # its value is set at the declaration or by a later store. Nothing here reads a name it did not see initialized.
    def idents(a, b):
        return {x for x in w[a:b] if IDENT.fullmatch(x) and x not in RESERVED}
    for p, q in zip(stmts, stmts[1:]):
        if p[0] == 'init' and q[0] == 'assign':
            # lifetime: `T t = e;` moves below the store `x = f;` when that store neither writes what e reads
            # nor reads t. The declaration then starts later, with the same value.
            t, x = p[3], q[3]
            if x != t and x not in idents(p[1] + p[4] + 1, p[2]) and t not in idents(q[1] + q[4] + 1, q[2]):
                swap('lifetime', p[1], p[2], q[1], q[2])
        elif p[0] == 'uninit' and q[0] == 'assign' and p[3] == q[3] and q[4] + 1 < q[2] - q[1]:
            # typed-init: `T t;` directly followed by `t = e;` becomes `T t = e;`, so the store happens at the
            # declaration. Its expression can't name t (t was not yet initialised when the grammar read it).
            lo, hi = toks[p[1]].start(), toks[q[2]].end()
            if '/*' not in src[lo:hi] and '//' not in src[lo:hi]:
                first, last = q[1] + q[4] + 1, q[2] - 1
                text = '%s %s = %s;' % (' '.join(w[p[1]:p[2] - 1]), p[3], src[toks[first].start():toks[last].end()])
                edits.append(('typed-init', lo, hi, text))
    return edits


def primitive_variants(src, *, kind, veto=None):
    """At most ONE local (source, reason) for an observed symptom: 'unsigned-add-shift' or 'declaration-order' (as
    before), or the opt-in 'lifetime' (move an initialised local's declaration below an independent store) and
    'typed-init' (set an uninitialised local's value at its declaration). Each changes one factor. Nothing calls
    the two new kinds unless a caller names them.

    The caller picks the family from real evidence. No arbitrary C++ permutation or store reordering.
    Require the entire TU to fit the grammar, including the part after the candidate change.
    """
    if kind not in ('unsigned-add-shift', 'declaration-order', 'lifetime', 'typed-init') or not _ok(src, veto):
        return []
    for op, lo, hi, value in _primitive_edits(src):
        if op == kind:
            text = src[:lo] + value + src[hi:]
            if _ok(text, veto):
                return [(text, 'local ' + kind)]
    return []
