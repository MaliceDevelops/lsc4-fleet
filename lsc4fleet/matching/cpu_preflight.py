"""Bounded CPU-only candidates; no matching, provider calls, or fixture knowledge here.

The edits are the C++ repo's rewordings: tools/reword.py, called trick_pass.py until its #1710. There one edit at one
place matched 17 of its 1,100 near misses (#1577, #1582) that thousands of searched variants had not, and four newer
kinds that need a syntax tree (TREE_KINDS, the rewordings/ folder) matched 20 more (#1710), and reread 9 (#1722). Each
keeps the function's meaning and changes what cl numbers, reloads or keeps in registers: a local bound to a const
reference to a cast temporary (9 of the 17), `volatile` on one global or field (3), `__restrict` on one pointer local,
unused int locals, a callee declared as matched files declare it, a callee's integer widths, a local copied through a
temporary. candidates() takes the kinds in turn in that order, each at every place it fits, then two edits of different
kinds together."""

import collections
import itertools
import random
import re
from lsc4fleet.matching import rewordings


MAX_BUILDS = 60   # compiles a row tries before its first model call (one match.py refuses counts; a source the
                  # fleet's own checks refuse, or one already built, isn't tried)
END_BUILDS = 60   # and after its last one, on its best source. Of 35 known solves, 31 came within 60 compiles, 34 within 120
KINDS = ('constref', 'volatile', 'restrict', 'dummies', 'borrow', 'functype', 'tempcopy')
# modules of rewordings/. Of the 88 near misses the C++ repo's reword.py and stack.py matches began from, these kinds
# and KINDS close 45 within 60 compiles and 56 within 120 (43 and 53 without the last four). Its barrier and calleedecl
# lower that: they take more tries than they give back, so only its stack.py has them.
TREE_KINDS = ('callargs', 'reread', 'wrapval', 'fieldptr', 'floatconst', 'calleebody', 'floatsplit', 'intdecl',
              'inlinehelper', 'thisparam', 'ifform', 'inlineblock')
TREE_EACH = 60   # of one of those kinds at most, as reword.py's --cap
PAIR_KINDS = ('constref', 'volatile', 'restrict', 'dummies', 'borrow', 'tempcopy', 'refvar', 'swapdecl')
PAIR_EACH, PAIRS = 40, 150   # reword.py's: pairs from the first 40 edits of each kind, at most 150
Edit = collections.namedtuple('Edit', 'kind label start stop new')
Line = collections.namedtuple('Line', 'start code ctx fn')   # code: without its end, comments and strings blanked
_NONCODE = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)
_DIRECTIVE = re.compile(r'(?m)^[ \t]*#(?:\\\r?\n|[^\r\n])*')   # with the lines it continues onto
_TYPE = r'(?:(?:unsigned|signed)[ \t]+)?(?:struct[ \t]+)?[A-Za-z_]\w*(?:[ \t]*\*+)?'
_GAP = r'(?:(?<=\*)[ \t]*|[ \t]+)'   # between a type and its name
_DECL = re.compile(r'(?P<ind>[ \t]+)(?P<type>%s)%s(?P<name>[A-Za-z_]\w*)[ \t]*(?:=[ \t]*(?P<init>[^;{}]*[^;{}\s])'
                   r'|(?P<array>\[[^\]]*\]))?[ \t]*(?P<semi>;)[ \t]*' % (_TYPE, _GAP))
_EXTERN = re.compile(r'[ \t]*extern[ \t]+(?P<type>%s)%s(?P<name>[A-Za-z_]\w*)[ \t]*(?:\[[^\]]*\])?[ \t]*;[ \t]*'
                     % (_TYPE, _GAP))
_READ = re.compile(r'\*\([ \t]*((?:unsigned[ \t]+|signed[ \t]+)?[A-Za-z_]\w*)[ \t]*\*[ \t]*\)')
_SKIP = frozenset('return const else delete goto case volatile typedef using throw new static extern auto register '
                  'inline friend virtual mutable __declspec'.split())
_INTS = ('int', 'unsigned int', 'short', 'unsigned short', 'char', 'unsigned char', 'bool')
_SCALAR = frozenset(_INTS + ('unsigned', 'signed', 'signed int', 'long', 'unsigned long', 'float', 'double'))
# how a file declares a global or a callee, by address (C++ #428's names: g_<what>_82000A34, Sub_8250E700)
GLOBAL_DECL = re.compile(r'(?m)^[ \t]*extern[ \t]+(?!"C")([^;(){}=\n]*?)\b(g_\w*?([0-9A-Fa-f]{8}))\b([^;(){}=\n]*);')
PROTO_DECL = re.compile(r'(?m)^[ \t]*((?:extern[ \t]+"C"[ \t]+)?[A-Za-z_][^;(){}=#/\n]*?)\b(Sub_([0-9A-Fa-f]{8}))'
                        r'[ \t]*\(([^;{}\n]*)\)[ \t]*;')
_STMT = re.compile(r'\b(?:else|return|if|case|do|goto|new|delete)\b|[=+\-<>!]')
_BUILTIN = frozenset('void int unsigned signed char short long float double bool const volatile extern struct class '
                     '__int64 __vector4 __restrict __declspec align C wchar_t size_t'.split())


def _scan(source):
    """(clean, [Line], [[header, {, }]]) for a source the guards read, else None: comments and strings blanked in
    clean at the same offsets, each line's block (top, struct, body or other), and each function body's offsets."""
    if len(source) > 100_000 or 'R"' in source:
        return None
    clean = _NONCODE.sub(lambda m: re.sub(r'[^\r\n]', ' ', m[0]), source)
    # Do not guess which side of a preprocessor branch declares or uses a local: only #include, #define and #undef.
    directives = list(_DIRECTIVE.finditer(clean))
    if any(not re.match(r'[ \t]*#[ \t]*(?:include|define|undef)\b', d[0]) for d in directives):
        return None
    # A directive's own line is blanked. The lines a #define continues onto are read as a function's body, without
    # their \ (trick_pass's match of 8251E3E8 was a local in one), and their braces stay out of the blocks below.
    chars, macro = list(clean), set()
    for d in directives:
        chars[d.start():d.start() + len(d[0].split('\n', 1)[0])] = ' ' * len(d[0].split('\n', 1)[0])
        for m in re.finditer(r'\\(?=\r?\n)|\n', d[0]):
            if m[0] == '\n':
                macro.add(d.start() + m.end())
            else:
                chars[d.start() + m.start()] = ' '
    clean = ''.join(chars)
    if '\\\n' in clean or '\\\r\n' in clean:   # a line spliced outside a directive
        return None
    lines, bodies, stack, previous, start = [], [], [], '', 0
    for line in clean.splitlines(keepends=True):
        code = line.rstrip('\r\n')
        if start in macro:
            lines.append(Line(start, code, 'body', None))
            start += len(line)
            continue
        ctx, fn = stack[-1] if stack else ('top', None)
        lines.append(Line(start, code, ctx, fn))
        at = start
        for part in re.split(r'([{};])', code):
            if part == '{':
                if re.search(r'\b(?:struct|class|union)\b[^;{}()=]*$', previous):
                    stack.append(('struct', None))
                elif ctx == 'body':
                    stack.append(('body', fn))
                elif re.search(r'\)\s*(?:const\s*)?$', previous):   # a function's: its signature ends in )
                    bodies.append([previous, at, None])
                    stack.append(('body', len(bodies) - 1))
                elif ctx == 'top' and re.search(r'\b(?:namespace\b[^;{}()=]*|extern\s*)$', previous):
                    stack.append(('top', None))
                else:
                    stack.append(('other', None))
                previous = ''
            elif part == '}':
                if not stack:
                    return None
                kind, k = stack.pop()
                if kind == 'body' and (not stack or stack[-1][0] != 'body'):
                    bodies[k][2] = at
                previous = ''
            elif part == ';':
                previous = ''
            elif part.strip():
                previous = (previous + ' ' + part.strip())[-500:]
            ctx, fn = stack[-1] if stack else ('top', None)
            at += len(part)
        start += len(line)
    return (clean, lines, bodies) if not stack else None


def _decls(lines, *ctxs):
    """(line, match) for each one-name declaration line in those blocks that isn't a reference or volatile already."""
    for ln in lines:
        if ln.ctx in ctxs and (m := _DECL.fullmatch(ln.code)):
            ty = m['type']
            if (ty.split()[0] in _SKIP or ty in ('struct', 'class', 'union', 'enum')
                    or '&' in ln.code or 'volatile' in ln.code):
                continue
            yield ln, m


def _target(bodies, symbol):
    """The function body the row's symbol names (Sub_82000000, C::f, ?f@C@@...), or the only one, or None."""
    symbol = symbol or ''
    m = re.fullmatch(r'(?:[A-Za-z_~][\w~]*::)*([A-Za-z_~][\w~]*)', symbol) or re.match(r'\?([A-Za-z_]\w*)@', symbol)
    hits = [b for b in bodies if m and re.search(r'(?<![\w~])%s\s*\(' % re.escape(m[1]), b[0])]
    return hits[-1] if hits else bodies[0] if len(bodies) == 1 else None


def _later(clean, ln, bodies):
    """The rest of the line's function after the line."""
    end = ln.start + len(ln.code)
    return clean[end:bodies[ln.fn][2]] if ln.fn is not None and bodies[ln.fn][2] else clean[end:]


def _qualified(ty, word):
    return '%s %s' % (ty, word) if ty.endswith('*') else '%s %s' % (word, ty)


def _norm(t):
    return ' '.join(t.split())


def _shape(decl):
    """A declaration without parameter names or spacing: forms that compile the same compare equal."""
    d = re.sub(r'\b[A-Za-z_]\w*\s*(?=[,)\[])', lambda m: m[0] if m[0].strip() in _BUILTIN else '', decl)
    return re.sub(r'\s+', '', d.replace('extern', ''))


def _types_known(decl, ids):
    """Every type name in decl is a builtin or appears in the source (parameter names are skipped)."""
    body = decl.replace('{N}', '')
    for m in re.finditer(r'[A-Za-z_]\w*', body):
        if m[0] in _BUILTIN or m[0] in ids or body[m.end():].lstrip()[:1] in (',', ')', '[', ''):
            continue
        return False
    return True


def declared(source):
    """The addresses of the globals and callees source declares, for forms() to look up in matched files."""
    return sorted(forms(source))


def forms(text):
    """{ADDR: Counter((g or f, declaration with its name as {N}): lines)} of how text, matched files' lines,
    declares each global and callee."""
    out = collections.defaultdict(collections.Counter)
    for m in GLOBAL_DECL.finditer(text):
        out[m[3].upper()]['g', _norm('extern %s{N}%s;' % (m[1], m[4]))] += 1
    for m in PROTO_DECL.finditer(text):
        if 'Sub_' not in m[1] and not _STMT.search(m[1]):
            out[m[3].upper()]['f', _norm('%s{N}(%s);' % (m[1], m[4]))] += 1
    return out


def _edits(source, symbol, borrowed):
    """{kind: [Edit]} of every single edit of each kind, or None for a source the guards don't read."""
    scanned = _scan(source)
    if scanned is None:
        return None
    clean, lines, bodies = scanned
    out = collections.defaultdict(list)
    eol = '\r\n' if '\r\n' in source else '\n'
    # what the functions' code names: a qualifier or declaration nothing in it reads can't change it
    code = ''.join(ln.code + '\n' for ln in lines if ln.ctx == 'body')
    names, members = set(re.findall(r'[A-Za-z_]\w*', code)), set(re.findall(r'(?:\.|->)\s*([A-Za-z_]\w*)', code))

    def add(kind, label, start, stop, new, span=None):
        # only code: no comment or string in what it replaces, or in span when given (blanked in clean)
        a, b = span or (start, stop)
        if source[a:b] == clean[a:b]:
            out[kind].append(Edit(kind, label, start, stop, new))

    for ln, m in _decls(lines, 'body'):
        name, ty, init, at = m['name'], m['type'], m['init'], ln.start
        if init is None or ty == 'void':
            continue
        rest, n = _later(clean, ln, bodies), r'(?<!\.)(?<!->)\b%s\b' % re.escape(name)   # (not a member: q.low)
        # Leave alone a local that is never read after, is read in its own initialiser, is changed, or has its
        # address taken: a const reference doesn't compile there. A pointer's target can still change.
        member = '' if ty.endswith('*') else r'(?:\s*(?:\.\s*\w+|->\s*\w+|\[[^\]]*\]))?'
        if (not re.search(n, rest) or re.search(n, init) or re.search(r'(?:\+\+|--|&|\bsizeof\s*\(?)\s*' + n, rest)
                or re.search(n + member + r'\s*(?:\+\+|--|[+*/%&|^<>-]?=(?!=))', rest)):
            continue
        value = source[at + m.start('init'):at + m.end('init')]
        new = '%s& %s = (%s)(%s)' % (_qualified(ty, 'const'), name, ty, value)
        add('constref', 'constref %s' % name, at + m.start('type'), at + m.end('init'), new)
    # 8 of trick_pass's 9 were a float or a __vector4
    out['constref'].sort(key=lambda e: not re.match(r'(?:float|double|__vector4)\b', source[e.start:e.stop]))
    # volatile: the three trick_pass matches were a global and two fields, so those go first
    for ln in lines:
        if ln.ctx == 'top' and (m := _EXTERN.fullmatch(ln.code)) and 'volatile' not in ln.code and m['name'] in names:
            add('volatile', 'volatile %s' % m['name'], ln.start + m.start('type'), ln.start + m.end('type'),
                _qualified(m['type'], 'volatile'))
    for ln, m in sorted(_decls(lines, 'struct'), key=lambda lm: not lm[1]['type'].endswith('*')):   # (both were)
        if m['name'] in members:
            add('volatile', 'volatile %s' % m['name'], ln.start + m.start('type'), ln.start + m.end('type'),
                _qualified(m['type'], 'volatile'))
    for ln in lines:
        for m in _READ.finditer(ln.code) if ln.ctx == 'body' else ():
            if m[1] not in ('volatile', 'const'):
                add('volatile', 'volatile read *(%s*) at line %d' % (m[1], clean.count('\n', 0, ln.start) + 1),
                    ln.start + m.start(), ln.start + m.end(), '*(volatile %s*)' % m[1])
    for ln, m in _decls(lines, 'body'):
        add('volatile', 'volatile %s' % m['name'], ln.start + m.start('type'), ln.start + m.end('type'),
            _qualified(m['type'], 'volatile'))
    for ln, m in _decls(lines, 'body'):
        if m['type'].endswith('*') and m['init'] is not None:
            add('restrict', 'restrict %s' % m['name'], ln.start + m.start('type'), ln.start + m.end('type'),
                m['type'] + ' __restrict')
    for ln, m in _decls(lines, 'body'):
        name, ty, at = m['name'], m['type'], ln.start
        if m['init'] is not None and not re.search(r'\b%s_t\b' % name, clean):
            init = source[at + m.start('init'):at + m.end('init')]
            add('tempcopy', 'tempcopy %s' % name, at + m.start('type'), at + m.end('semi'),
                '%s %s_t = %s; %s %s = %s_t;' % (ty, name, init, ty, name, name))
    body = _target(bodies, symbol)
    if body and body[2] and not re.search(r'\bunused_\d', clean):
        ind = re.match(r'\r?\n([ \t]+)\S', source[body[1] + 1:])
        ind = ind[1] if ind else '    '
        for n in range(1, 7):   # (821AA810 needed three)
            add('dummies', 'dummies %d' % n, body[1] + 1, body[1] + 1,
                ''.join('%s%sint unused_%d = %d;' % (eol, ind, k, k) for k in range(n)))
    ids = set(re.findall(r'[A-Za-z_]\w*', clean))
    for rx, kind in ((GLOBAL_DECL, 'g'), (PROTO_DECL, 'f')):
        for m in rx.finditer(source):
            if (clean[m.start(2):m.end(2)] != m[2] or m[2] not in names
                    or kind == 'f' and ('Sub_' in m[1] or _STMT.search(m[1]))):
                continue
            text, name = m[0].strip(), m[2]
            seen, lead = {_shape(_norm(text).replace(name, '{N}'))}, m.start() + len(m[0]) - len(m[0].lstrip())
            for (k, decl), _ in sorted(borrowed.get(m[3].upper(), {}).items(), key=lambda kv: (-kv[1], kv[0])):
                if _shape(decl) in seen or k != kind:
                    continue
                seen.add(_shape(decl))
                if (k == 'g' and decl.count('(') > 1) or not _types_known(decl, ids):
                    continue
                add('borrow', 'borrow %s: %s' % (name, decl.replace('{N}', name)[:90]), lead, m.end(),
                    decl.replace('{N}', name), span=(m.start(2), m.end()))
    for m in PROTO_DECL.finditer(source):
        if clean[m.start(2):m.end(2)] != m[2] or m[2] not in names or 'Sub_' in m[1] or _STMT.search(m[1]):
            continue
        lead = re.match(r'(?:extern[ \t]+(?:"C"[ \t]+)?)?', m[1]).end()   # (trick_pass read only a bare type)
        ret = _norm(m[1][lead:])
        for t in _INTS if ret in _INTS else ():
            if t != ret:
                add('functype', 'functype %s returns %s' % (m[2], t), m.start(1) + lead, m.end(1), t + ' ')
        for p in re.finditer(r'(?:(?<=\()|(?<=,))\s*((?:unsigned |signed )?(?:int|short|char|bool|long))\b(?!\s*\*)',
                             '(' + m[4]):
            for t in _INTS:
                if t != p[1]:
                    at = m.start(4) + p.start(1) - 1
                    add('functype', 'functype %s parameter %s->%s' % (m[2], p[1], t), at, at + len(p[1]), t)
    # refvar and swapdecl only go in pairs, as in trick_pass
    fn = bodies.index(body) if body else None
    mine = [(ln, m) for ln, m in _decls(lines, 'body') if ln.fn == fn and not m['array']]
    for ln, m in mine:
        if _norm(m['type']) in _SCALAR or m['type'].endswith('*'):
            add('refvar', 'refvar %s' % m['name'], ln.start + m.end('semi'), ln.start + m.end('semi'),
                ' if (%s) {}' % m['name'])
    for (a, ma), (b, mb) in zip(mine, mine[1:]):
        gap = source[a.start + len(a.code):b.start]
        if gap.strip() or ma['ind'] != mb['ind'] or re.search(r'\b%s\b' % re.escape(ma['name']), mb['init'] or ''):
            continue
        add('swapdecl', 'swapdecl %s<>%s' % (ma['name'], mb['name']), a.start, b.start + len(b.code),
            source[b.start:b.start + len(b.code)] + gap + source[a.start:a.start + len(a.code)])
    return out


def _apply(source, edits):
    for e in sorted(edits, key=lambda e: -e.start):
        source = source[:e.start] + e.new + source[e.stop:]
    return source


def _tree_edits(kind, source, addr, symbol):
    """[(source, label)] from one module of rewordings/. One that fails on a source takes nothing from the others."""
    try:
        return [(text, label) for label, text in rewordings.edits(kind, source, addr, symbol)[:TREE_EACH]]
    except Exception:
        return []


def candidates(source, symbol='', borrowed=None, addr=''):
    """(source, label) for each single edit, the kinds in turn (each one's first place, then each one's second...),
    then pairs of KINDS' edits that don't overlap. borrowed: forms() of matched files' declarations. addr: the row's,
    for TREE_KINDS; without it, or without the parser, only KINDS."""
    edits = _edits(source, symbol, borrowed or {})
    if edits is None:
        return
    seen = {source}
    tree = [] if not addr or rewordings.missing() else [_tree_edits(k, source, addr, symbol) for k in TREE_KINDS]
    for group in itertools.zip_longest(*tree, *([(_apply(source, [e]), e.label) for e in edits[k]] for k in KINDS)):
        for text, label in filter(None, group):
            if text not in seen:
                seen.add(text)
                yield text, label
    pool = [e for k in PAIR_KINDS for e in edits[k][:PAIR_EACH]]
    pairs = [(a, b) for a, b in itertools.combinations(pool, 2)
             if a.kind != b.kind and (a.stop <= b.start or b.stop <= a.start)]
    random.Random(len(source)).shuffle(pairs)
    for a, b in pairs[:PAIRS]:
        if (text := _apply(source, [a, b])) not in seen:
            seen.add(text)
            yield text, '%s + %s' % (a.label, b.label)
