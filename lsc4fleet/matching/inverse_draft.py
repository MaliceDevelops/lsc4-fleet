"""M14: opt-in inverse draft for cold 2 KiB+ Search rows: the checked listing translated back into C++ that compiles.

No model call. The packet's instructions are decoded (regional_assembly.extract_map's checked block map), each register
web becomes a variable, branches become if/else, do-while or goto, and the result is an ordinary whole file. Search
compiles a few renderings of it, each charged to the row's budget, and the closest one is the model's starting source.

A draft is a start, not an answer: every name it makes up begins with `dr_`, and mechanical() keeps a source that still
has one from ever counting as EXACT or being shared as a near miss. Anything it cannot translate stays in the file as a
comment; match.py alone judges what the file compiles to.
"""
from collections import defaultdict
import os
import re

from lsc4fleet.core import source_rules
from lsc4fleet.matching import compile_compare, regional_assembly

ENV = 'LSC4_INVERSE_DRAFT'
MIN_SIZE = 2048
BUILDS = 4          # renderings compiled at most, and never more than a quarter of the row's compiles
MARK = re.compile(r'\bdr_\w+')
# (folded into expressions, argument kinds read from matched callees, where the locals begin)
RENDERINGS = ((True, True, 0x50), (False, True, 0x50), (True, False, 0x50), (True, True, 0x60))

ARG_G = ['r%d' % i for i in range(3, 11)]
ARG_F = ['f%d' % i for i in range(1, 14)]
CLOBBER = (['r0'] + ['r%d' % i for i in range(3, 13)] + ['f%d' % i for i in range(14)] + ['ctr', 'ca', 'vc']
           + ['cr0', 'cr1', 'cr5', 'cr6', 'cr7'] + ['v%d' % i for i in range(32)])
LOADS = {'lwz': 'int', 'lbz': 'unsigned char', 'lhz': 'unsigned short', 'lha': 'short', 'lwa': 'int', 'ld': '__int64',
         'lfs': 'float', 'lfd': 'double'}
STORES = {'stw': 'int', 'stb': 'char', 'sth': 'short', 'std': '__int64', 'stfs': 'float', 'stfd': 'double'}
MEM = re.compile(r'(-?(?:0x)?[0-9a-f]+)\((r\d+)\)$')
NEG = {'lt': '<', 'gt': '>', 'eq': '==', 'ge': '>=', 'le': '<=', 'ne': '!='}
IMAGE = (0x82000000, 0x83400000)


class Unsupported(Exception):
    pass


class Op:
    """One statement: registers it defines and uses, and text(u, d) that writes it given their names."""
    def __init__(s, i, defs=(), uses=(), text=None, side=False, kind='', **kw):
        s.i, s.defs, s.uses, s.text, s.side, s.kind = i, list(defs), list(uses), text, side, kind
        s.__dict__.update(kw)


def imm(x):
    return int(x, 0)


def mask32(mb, me):
    m = 0
    k = mb
    while True:
        m |= 0x80000000 >> k
        if k == me:
            return m
        k = (k + 1) & 31


def rotated(x, sh, m):
    """C for rotlwi(x, sh) & m."""
    if sh == 0:
        if m == 0xff:
            return '(unsigned char)%s' % x
        if m == 0xffff:
            return '(unsigned short)%s' % x
        return x if m == 0xffffffff else '%s & 0x%x' % (x, m)
    left = (0xffffffff << sh) & 0xffffffff
    if m & ~left == 0:
        return '%s << %d' % (x, sh) if m == left else '(%s << %d) & 0x%x' % (x, sh, m)
    if m & left == 0:
        return '(unsigned int)%s >> %d' % (x, 32 - sh) if m == ~left & 0xffffffff else \
            '((unsigned int)%s >> %d) & 0x%x' % (x, 32 - sh, m)
    return '_rotl(%s, %d) & 0x%x' % (x, sh, m) if m != 0xffffffff else '_rotl(%s, %d)' % (x, sh)


class Lift:
    def __init__(s, bm, protos=None, fold=False):
        s.bm, s.protos, s.fold = bm, protos or {}, fold
        s.start, s.n = bm.start, bm.word_count
        s.ops, s.globals, s.callees, s.missed = {}, set(), {}, []
        s.stack_hi, s.base = 0, 0x50
        s.texts = [re.split(r'\s{2,}', l[20:].strip())[0].strip() for l in bm.lines]

    # ---- decoding
    def decode(s):
        bm = s.bm
        skip = set()
        for sw in bm.switches:
            s.ops[sw.cmp_idx] = Op(sw.cmp_idx, kind='nop')
        dispatch = {sw.dispatch_idx: sw for sw in bm.switches}
        proto = next((i for i in range(min(80, s.n)) if re.match(r'stwux? r1,', s.texts[i])), -1)
        for b in bm.blocks:
            done = False
            for i in range(b.start_idx, b.end_idx):
                t = s.texts[i]
                op, _, rest = t.partition(' ')
                ops = [x.strip() for x in rest.split(',')] if rest else []
                if op == 'addi' and ops[:2] == ['r1', 'r1'] or op in ('lwz', 'ld') and ops[:2] == ['r1', '0(r1)']:
                    done = True
                    continue
                if i in dispatch:
                    s.ops[i] = Op(i, uses=['r%d' % dispatch[i].index_reg], kind='switch', sw=dispatch[i], side=True)
                    continue
                if done:
                    if op == 'mr' and ops[0] in ('r3',) or op in ('fmr', 'frsp') and ops[0] == 'f1':
                        pass
                    elif i == b.end_idx - 1 and (op in ('b', 'blr')):
                        tail = None
                        if op == 'b':
                            to = int(ops[0], 16)
                            if not (0x829ff000 <= to < 0x82a01800):
                                tail = '%08X' % to
                        if tail:
                            s.call(i, tail)
                        s.ops[i, 'r'] = Op(i, kind='return', side=True)
                        continue
                    else:
                        continue
                if i <= proto:
                    if op in ('mflr', 'bl', 'stwu', 'stwux') or op[:2] == 'st' and '(r1)' in t or op == 'stvx128' and ops[1] == 'r1':
                        continue
                try:
                    s.one(i, op, ops, b, i == b.end_idx - 1)
                except (Unsupported, ValueError, IndexError, KeyError) as e:
                    s.missed.append(t)
                    s.ops[i] = Op(i, kind='nop', text=lambda u, d, t=t: '// not translated: ' + t, side=True)

    def mem(s, o):
        m = MEM.match(o)
        return imm(m[1]), m[2]

    def call(s, i, name, ptr=False):
        s.ops[i] = Op(i, ['r3', 'f1', 'v1'], (['ctr'] if ptr else []), kind='call', side=True, callee=name, ptr=ptr)

    def one(s, i, op, ops, b, last):
        add = lambda defs, uses, f, **kw: s.ops.__setitem__(i, Op(i, defs, uses, f, **kw))
        rec = op.endswith('.')
        v128 = op.endswith('128') or op.endswith('128.')
        base = op.rstrip('.')
        if base.startswith('v') or re.match(r'(lv|stv)', base):
            return s.vector(i, base[:-3] if v128 else base, ops, rec)
        if rec and base not in ('stwcx',):
            s.one(i, base, ops, b, last)
            if i in s.ops:
                o, r = s.ops[i], ops[0]
                o.cmp = ('rec', r)
                o.defs.append('cr0')
            return
        if base in ('nop', 'twi', 'tw', 'dcbzl', 'sync', 'lwsync', 'eieio', 'isync'):
            return
        if base in ('dcbt', 'dcbf', 'dcbst'):
            if ops[0] in ('0', 'r0') or not ops[0].startswith('r'):
                return add([], [ops[1]], lambda u, d: '__%s(0, (void*)%s);' % (base, u(ops[1])), side=True)
            return add([], ops[:2], lambda u, d: '__%s(%s, (void*)%s);' % (base, u(ops[0]), u(ops[1])), side=True)
        # control flow
        if base == 'bl':
            return s.call(i, '%08X' % int(ops[0], 16))
        if base == 'bctrl':
            return s.call(i, 'virtual', True)
        if base == 'mtctr':
            return add(['ctr'], [ops[0]], lambda u, d: '%s = %s;' % (d('ctr'), u(ops[0])))
        if base == 'b':
            to = int(ops[0], 16)
            if s.start <= to < s.start + 4 * s.n:
                return add([], [], None, kind='goto', to=to, side=True)
            s.call(i, '%08X' % to)
            s.ops[i, 'r'] = Op(i, kind='return', side=True)
            return
        if base == 'blr':
            s.ops[i, 'r'] = Op(i, kind='return', side=True)
            return
        if base == 'bdnz':
            return add(['ctr'], ['ctr'], None, kind='bdnz', to=int(ops[-1], 16), side=True)
        if m := re.fullmatch(r'b(lt|gt|eq|ge|le|ne)(lr)?[+-]?', base):
            cr = ops[0] if ops and ops[0].startswith('cr') else 'cr0'
            return add([], [cr], None, kind='branch', cond=m[1], cr=cr, to=None if m[2] else int(ops[-1], 16), side=True)
        if base in ('cmpwi', 'cmplwi', 'cmpw', 'cmplw', 'fcmpu', 'cmpdi', 'cmpldi', 'cmpd', 'cmpld'):
            cr, a, c = ops if ops[0].startswith('cr') else ['cr0'] + ops
            return add([cr], [a] + ([c] if re.match('[rf]', c) else []), None, kind='cmp', cmp=(base, a, c))
        if base in ('mfocrf', 'mfcr') and ops[-1] == '2':
            return add([ops[0]], ['vc'], lambda u, d: '%s = %s;' % (d(ops[0]), u('vc')))
        # memory
        if base == 'stfiwx':
            r = ops[2]
            if ops[1] not in ('0', 'r0'):
                raise Unsupported
            return add([], [ops[0], r], lambda u, d: '*(int*)%s = %s;' % (u(r), u(ops[0])), side=True)
        for table, store in ((LOADS, False), (STORES, True)):
            stem = re.sub(r'(u|x|ux)$', '', base) if base not in table else base
            if stem not in table:
                continue
            ty, r = table[stem], ops[0]
            if base == stem or base == stem + 'u':
                off, a = s.mem(ops[1])
                upd = base != stem
                if a == 'r1':
                    if upd:
                        raise Unsupported
                    return s.slot(i, r, off, ty, store)
                def text(u, d):
                    to = '*(%s*)%s' % (ty, s.at(i, a, off, u, upd))
                    line = '%s = %s;' % ((to, u(r)) if store else (d(r), to))
                    return line if not upd else '%s = %s + %s; ' % (d(a), u(a), off) + line.replace(
                        s.at(i, a, off, u, upd), d(a))
                return add(([] if store else [r]) + ([a] if upd else []), [a] + ([r] if store else []), text, side=store,
                           load=not store, gaddr=(a, off))
            if base == stem + 'x':
                a, c = ops[1], ops[2]
                uses = [x for x in (a, c) if x not in ('0', 'r0', 'r1')]
                def text(u, d):
                    to = '*(%s*)(%s)' % (ty, ' + '.join(s.reg(x, u) for x in (a, c) if x not in ('0',)))
                    return '%s = %s;' % ((to, u(r)) if store else (d(r), to))
                return add([] if store else [r], uses + ([r] if store else []), text, side=store, load=not store)
            raise Unsupported
        # integers and floats: rD = f(...)
        D = ops[0]
        e = s.expr(i, base, ops)
        if e is None:
            raise Unsupported
        uses, f = e
        add([D] + (['ca'] if base in ('subfic', 'addic', 'subfc', 'addc', 'srawi', 'sraw') else []), uses,
            lambda u, d: '%s = %s;' % (d(D), f(u)), src=base, args=ops[1:])

    def reg(s, x, u):
        return s.frame(0) if x == 'r1' else u(x)

    def frame(s, off):
        s.stack_hi = max(s.stack_hi, off)
        return '((int)dr_stk + %d)' % (off - s.base)

    def slot(s, i, r, off, ty, store):
        s.stack_hi = max(s.stack_hi, off + 8)
        to = '*(%s*)(dr_stk + %d)' % (ty, off - s.base)
        if store:
            s.ops[i] = Op(i, [], [r], lambda u, d: '%s = %s;' % (to, u(r)), side=True, slot=off, reg=r, ty=ty, kind='slot_st')
        else:
            s.ops[i] = Op(i, [r], [], lambda u, d: '%s = %s;' % (d(r), to), slot=off, reg=r, ty=ty, kind='slot_ld', load=True)

    def at(s, i, a, off, u, upd=False):
        hi = s.hi(i, a)
        if hi is not None and IMAGE[0] <= hi + off < IMAGE[1]:
            g = '%08X' % (hi + off)
            s.globals.add(g)
            return 'g_' + g
        return '(%s + %s)' % (u(a), hex(off) if abs(off) > 9 else off) if off else u(a)

    def hi(s, i, a):
        """The constant a lis put in register a, when that is the only definition reaching instruction i."""
        ds = s.reach.get((i, a), ())
        if len(ds) == 1:
            o = s.ops.get(next(iter(ds)))
            if o is not None and getattr(o, 'src', '') == 'lis':
                return (imm(o.args[0]) << 16) & 0xffffffff
        return None

    def expr(s, i, op, o):
        a = o[1] if len(o) > 1 else None
        b = o[2] if len(o) > 2 else None
        bi = lambda fmt: ([a, b], lambda u: fmt % (u(a), u(b)))
        un = lambda fmt: ([a], lambda u: fmt % u(a))
        if op == 'li':
            return [], lambda u: str(imm(a))
        if op == 'lis':
            return [], lambda u: '0x%x' % ((imm(a) << 16) & 0xffffffff)
        if op in ('mr', 'fmr', 'vmr'):
            return ([a], lambda u: u(a)) if a != 'r1' else ([], lambda u: s.frame(0))
        if op in ('addi', 'addic'):
            k = imm(b)
            if a == 'r1':
                return [], lambda u: s.frame(k)
            def f(u):
                hi = s.hi(i, a)
                if hi is not None and IMAGE[0] <= hi + k < IMAGE[1]:
                    s.globals.add('%08X' % (hi + k))
                    return '(int)g_%08X' % (hi + k)
                return '%s %s %d' % (u(a), '-' if k < 0 else '+', abs(k))
            return [a], f
        if op == 'addis':
            return un('%%s + 0x%x' % ((imm(b) << 16) & 0xffffffff))
        if op in ('ori', 'oris', 'xori', 'xoris', 'andi', 'andis'):
            k = imm(b) << (16 if op.endswith('is') else 0)
            sign = {'o': '|', 'x': '^', 'a': '&'}[op[0]]
            def f(u):
                hi = s.hi(i, a)
                return '0x%x' % (hi | k) if hi is not None and op == 'ori' else '%s %s 0x%x' % (u(a), sign, k)
            return [a], f
        two = {'add': '%s + %s', 'mullw': '%s * %s', 'divw': '%s / %s', 'divwu': '(unsigned int)%s / (unsigned int)%s',
               'and': '%s & %s', 'or': '%s | %s', 'xor': '%s ^ %s', 'andc': '%s & ~%s', 'nor': '~(%s | %s)',
               'orc': '%s | ~%s', 'eqv': '~(%s ^ %s)', 'slw': '%s << %s', 'srw': '(unsigned int)%s >> %s', 'sraw': '%s >> %s',
               'mulhw': '(int)(((__int64)%s * %s) >> 32)',
               'mulhwu': '(int)(((unsigned __int64)(unsigned int)%s * (unsigned int)%s) >> 32)',
               'fadds': '%s + %s', 'fadd': '%s + %s', 'fsubs': '%s - %s', 'fsub': '%s - %s', 'fmuls': '%s * %s', 'fmul': '%s * %s',
               'fdivs': '%s / %s', 'fdiv': '%s / %s'}
        if op in two:
            if op == 'nor' and a == b:
                return un('~%s')
            return bi(two[op])
        if op in ('subf', 'subfc'):
            return [b, a], lambda u: '%s - %s' % (u(b), u(a))
        if op == 'subfic':
            return un('%d - %%s' % imm(b))
        if op == 'mulli':
            return un('%%s * %d' % imm(b))
        if op == 'srawi':
            return un('%%s >> %d' % imm(b))
        if op == 'neg':
            return un('-%s')
        if op == 'extsb':
            return un('(signed char)%s')
        if op == 'extsh':
            return un('(short)%s')
        if op == 'extsw':
            return un('%s')
        if op == 'cntlzw':
            return un('_CountLeadingZeros(%s)')
        if op == 'clrlwi':
            return [a], lambda u: rotated(u(a), 0, mask32(imm(b), 31))
        if op == 'slwi':
            return un('%%s << %d' % imm(b))
        if op == 'srwi':
            return un('(unsigned int)%%s >> %d' % imm(b))
        if op == 'rotlwi':
            return un('_rotl(%%s, %d)' % imm(b))
        if op == 'rlwinm':
            sh, mb, me = map(imm, o[2:5])
            def f(u):
                ds = s.reach.get((i, a), ())
                if (sh, mb, me) == (27, 5, 31) or (sh, mb, me) == (27, 31, 31):   # cntlzw then >> 5: a test for zero
                    if len(ds) == 1 and getattr(x := s.ops.get(next(iter(ds))), 'src', '') == 'cntlzw':
                        return '(%s == 0)' % s.name(x.i, x.args[0], 'u')
                return rotated(u(a), sh, mask32(mb, me))
            return [a], f
        if op == 'rlwimi':
            sh, mb, me = map(imm, o[2:5])
            m = mask32(mb, me)
            return [o[0], a], lambda u: '(%s & 0x%x) | (%s)' % (u(o[0]), ~m & 0xffffffff, rotated(u(a), sh, m))
        if op == 'clrldi':
            return un('(unsigned int)%s') if imm(b) == 32 else None
        if op == 'mulld':
            return bi('(__int64)%s * %s')
        if op == 'rldicl' and 32 <= imm(o[3]) == 64 - imm(b):
            return un('(int)((unsigned __int64)%%s >> %d)' % imm(o[3]))
        if op in ('subfe', 'addze', 'adde', 'subfze'):
            return s.carry(i, op, a, b)
        # floats
        c = o[3] if len(o) > 3 else None
        tri = {'fmadd': '%s * %s + %s', 'fmsub': '%s * %s - %s', 'fnmsub': '-(%s * %s - %s)', 'fnmadd': '-(%s * %s + %s)'}
        if op.rstrip('s') in tri and c:
            return [a, b, c], lambda u: tri[op.rstrip('s')] % (u(a), u(b), u(c))
        if op == 'fsel':
            return [a, b, c], lambda u: '__fsel(%s, %s, %s)' % (u(a), u(b), u(c))
        if op == 'fneg':
            return un('-%s')
        if op == 'fnabs':
            return un('-fabsf(%s)')
        if op == 'fabs':
            return un('fabsf(%s)')
        if op == 'fsqrts':
            return un('__fsqrts(%s)')
        if op == 'fsqrt':
            return un('__fsqrt(%s)')
        if op == 'frsqrte':
            return un('__frsqrte(%s)')
        if op == 'fres':
            return un('__fres(%s)')
        if op == 'frsp':
            return un('(float)%s')
        if op == 'fcfid':
            return un('(double)%s')
        if op in ('fctiwz', 'fctidz'):
            return un(('(int)%s' if op == 'fctiwz' else '(__int64)%s'))
        return None

    def carry(s, i, op, a, b):
        def f(u):
            ds = [s.ops.get(x) for x in s.reach.get((i, 'ca'), ())]
            x = ds[0] if len(ds) == 1 else None
            src = getattr(x, 'src', '')
            N = lambda r: s.name(x.i, r, 'u')
            if op == 'addze' and src == 'srawi' and x.defs[0] == a:
                return '%s / %d' % (N(x.args[0]), 1 << imm(x.args[1]))
            if op in ('subfe', 'adde', 'addze') and src:
                A = x.args
                ca = {'subfic': lambda: '((unsigned int)%s <= 0x%xu)' % (N(A[0]), imm(A[1]) & 0xffffffff),
                      'addic': lambda: '(%s != 0)' % N(A[0]) if imm(A[1]) == -1 else None,
                      'subfc': lambda: '((unsigned int)%s >= (unsigned int)%s)' % (N(A[1]), N(A[0]))}.get(src, lambda: None)()
                if ca and src == 'subfic' and imm(A[1]) == 0:
                    ca = '(%s == 0)' % N(A[0])
                if ca:
                    if op == 'addze':
                        return '%s + %s' % (u(a), ca)
                    if op == 'subfe' and a == b:
                        no = {'subfic': lambda: '(%s != 0)' % N(A[0]) if imm(A[1]) == 0 else '((unsigned int)%s > 0x%xu)' % (
                                  N(A[0]), imm(A[1]) & 0xffffffff),
                              'addic': lambda: '(%s == 0)' % N(A[0]),
                              'subfc': lambda: '((unsigned int)%s < (unsigned int)%s)' % (N(A[1]), N(A[0]))}[src]()
                        return '-%s' % no
                    if op == 'subfe' and src == 'addic' and x.defs[0] == a and A[0] == b:
                        return ca
                    if op == 'subfe':
                        return '%s - %s - 1 + %s' % (u(b), u(a), ca)
                    return '%s + %s + %s' % (u(a), u(b), ca)
            raise Unsupported
        return [x for x in (a, b) if x] + ['ca'], f

    def vector(s, i, op, o, rec):
        def put(defs, uses, f, **kw):
            s.ops[i] = Op(i, defs, uses, f, **kw)
        if re.match(r'(lv|stv)', op):
            uses = [x for x in o[1:] if x not in ('r0', '0', 'r1')]
            def place(u):
                a, b = ['0' if x in ('r0', '0') else x for x in o[1:]]
                if b == 'r1':
                    a, b = b, a
                if a == 'r1':
                    k = s.const(i, b)
                    if k is not None:
                        return '(void*)(dr_stk + %d), 0' % (k - s.base)
                    return '(void*)%s, %s' % (s.frame(0), u(b))
                return '(void*)%s, %s' % (u(b), '0' if a == '0' else u(a))
            if op.startswith('lv'):
                return put([o[0]], uses, lambda u, d: '%s = __%s(%s);' % (d(o[0]), op, place(u)), load=True)
            return put([], uses + [o[0]], lambda u, d: '__%s(%s, %s);' % (op, u(o[0]), place(u)), side=True)
        D, rest = o[0], o[1:]
        regs = [x for x in rest if x[0] == 'v']
        if op == 'vmr' or op == 'vor' and rest[0] == rest[1]:
            return put([D], rest[:1], lambda u, d: '%s = %s;' % (d(D), u(rest[0])))
        if op in ('vspltisw', 'vspltish', 'vspltisb'):
            return put([D], [], lambda u, d: '%s = __%s(%d);' % (d(D), op, ((imm(rest[-1]) + 16) & 31) - 16))
        if op == 'vxor' and rest[0] == rest[1]:
            return put([D], [], lambda u, d: '%s = __vspltisw(0);' % d(D))
        if v3 := {'vmaddfp': (0, 1, 'D'), 'vmaddcfp': (0, 'D', 1), 'vnmsubfp': (0, 1, 'D')}.get(op) if len(rest) == 2 else None:
            rest = [D if x == 'D' else rest[x] for x in v3]
            regs, op = list(rest), op.replace('cfp', 'fp')
        if op in ('vrefp', 'vrsqrtefp', 'vexptefp', 'vlogefp', 'vrfim', 'vrfin', 'vrfip', 'vrfiz'):
            rest = rest[:1]      # the 128 form lists an unused zero
        if op == 'vsel' and len(rest) == 2:      # vsel128: the mask is the register it writes
            rest, regs = rest + [D], regs + [D]
        if op == 'vupkd3d':
            return put([D], regs, lambda u, d: '%s = __vupkd3d(%s, (__VECTOR_PACK_TYPES)%d);' % (d(D), u(rest[0]), imm(rest[1]) >> 2))
        if op == 'vrlimi':
            regs = [D] + regs
            rest = [D] + rest
        args = lambda u: ', '.join(u(x) if x[0] == 'v' else str(imm(x)) for x in rest)
        if rec:
            return put([D, 'vc'], regs, lambda u, d: '%s = __%sR(%s, (unsigned int*)&%s);' % (d(D), op, args(u), d('vc')), side=True)
        put([D], regs, lambda u, d: '%s = __%s(%s);' % (d(D), op, args(u)))

    def const(s, i, r):
        ds = s.reach.get((i, r), ())
        if len(ds) == 1:
            o = s.ops.get(next(iter(ds)))
            if o is not None and getattr(o, 'src', '') == 'li':
                return imm(o.args[0])
        return None

    # ---- data flow
    def order(s, b):
        for i in range(b.start_idx, b.end_idx):
            for k in (i, (i, 'r')):
                if k in s.ops:
                    yield k, s.ops[k]

    def flow(s):
        """reach[(op key, register)] = the definitions that may supply it: an op key, ('in', r) or ('x', op key) after a call."""
        blocks = s.bm.blocks
        regs = {r for o in s.ops.values() for r in o.defs + o.uses} | set(CLOBBER)
        gen, outs = [], [dict() for _ in blocks]
        def step(state, b, note=None):
            for k, o in s.order(b):
                if note is not None:
                    note(k, o, state)
                if o.kind == 'call':
                    for r in CLOBBER:
                        state[r] = frozenset([('x', k)])
                for r in o.defs:
                    state[r] = frozenset([k])
            return state
        def entry(b):
            st = {r: frozenset([('in', r)]) for r in regs} if b.bid == 0 else {}
            for p in b.preds:
                for r, d in outs[p].items():
                    st[r] = st.get(r, frozenset()) | d
            return st
        changed = True
        while changed:
            changed = False
            for b in blocks:
                new = step(entry(b), b)
                if new != outs[b.bid]:
                    outs[b.bid], changed = new, True
        s.reach, s.before = {}, {}
        def note(k, o, state):
            for r in o.uses:
                s.reach[k, r] = state.get(r, frozenset())
            if o.kind in ('call', 'return'):
                s.before[k] = dict(state)
        for b in blocks:
            step(entry(b), b, note)

    def conversions(s):
        """Int <-> float moves go through a stack slot: rewrite store/load pairs in one block as the conversion."""
        for b in s.bm.blocks:
            last = {}
            for k, o in list(s.order(b)):
                if o.kind == 'slot_st':
                    last[o.slot] = (k, o)
                elif o.kind == 'slot_ld':
                    if o.ty == 'double' and o.slot in last and last[o.slot][1].ty == '__int64':
                        src = last[o.slot][1]
                        s.ops[k] = Op(k, [o.reg], [], None, kind='i2f', of=last[o.slot][0], src='i2f')
                        s.ops[k].text = lambda u, d, o=o, src=src: '%s = (double)%s;' % (d(o.reg), s.wide(src))
                        src.paired = True
                    elif o.ty == 'int' and o.slot - 4 in last and last[o.slot - 4][1].ty == 'double':
                        src = last[o.slot - 4][1]
                        ds = s.reach.get((src.i, src.reg), ())
                        p = s.ops.get(next(iter(ds))) if len(ds) == 1 else None
                        if getattr(p, 'src', '') in ('fctiwz', 'fctidz'):
                            cast = 'int' if p.src == 'fctiwz' else 'unsigned int'
                            s.ops[k] = Op(k, [o.reg], [], None, kind='f2i', src='f2i')
                            s.ops[k].text = lambda u, d, o=o, p=p, cast=cast: '%s = (%s)%s;' % (d(o.reg), cast, s.name(p.i, p.args[0], 'u'))
                            s.ops[k].extra = [(p.i, p.args[0])]
                            src.paired = True
        # a slot that only carried conversions needs no store
        for k, o in list(s.ops.items()):
            if o.kind == 'slot_st' and getattr(o, 'paired', False):
                del s.ops[k]
        for k, o in list(s.ops.items()):
            if o.kind == 'i2f':
                src = o.of
                r = s.kept[src]
                o.extra = [r]

    def wide(s, st):
        i, r = s.kept[st.i]
        o = s.ops.get(i) if not isinstance(i, tuple) else None
        return st.cast + s.name(i, r, 'u')

    # ---- names
    def webs(s):
        parent = {}
        def find(x):
            while parent.setdefault(x, x) != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        s.find = find
        for (k, r), ds in s.reach.items():
            ds = [(d, r) for d in ds]
            for d in ds[1:]:
                parent[find(d)] = find(ds[0])

    def name(s, i, r, how):
        if how == 'd':
            key = s.find((i, r))
        else:
            ds = s.reach.get((i, r))
            if not ds:
                raise Unsupported('no definition of %s at %s' % (r, i))
            key = s.find((next(iter(ds)), r))
        if key not in s.names:
            kind = {'f': 'dr_x', 'v': 'dr_vec'}.get(r[0], 'dr_n') if r not in ('ctr', 'vc') else 'dr_' + r
            s.count[kind] += 1
            s.names[key] = '%s%d' % (kind, s.count[kind])
            s.types[key] = 'float' if r[0] == 'f' else '__vector4' if r[0] == 'v' and r != 'vc' else 'int'
        if how == 'u':
            s.uses_at[key].append(s.now)
            if key in s.inline:
                return '(%s)' % s.inline[key]
        s.used.add(key)
        return s.names[key]


def lift(bm, protos=None, fold=False, base=0x50, shape=True):
    """(source, stats) for a BlockMap."""
    s = Lift(bm, protos)
    s.base = base
    s.reach = {}
    s.decode()
    s.flow()
    # conversions need the registers behind the stores they replace
    s.kept = {}
    for k, o in s.ops.items():
        if o.kind == 'slot_st' and o.ty == '__int64':
            ds = s.reach.get((k, o.reg), ())
            p = s.ops.get(next(iter(ds))) if len(ds) == 1 else None
            o.cast = ''
            if getattr(p, 'src', '') in ('extsw', 'clrldi'):
                s.kept[k] = (p.i, p.args[0])
                o.cast = '' if p.src == 'extsw' else '(unsigned int)'
            else:
                s.kept[k] = (k, o.reg)
                o.cast = '(unsigned int)' if not getattr(p, 'src', '') else ''
    s.conversions()
    reach_kept = dict(s.reach)

    # arguments: a register set for nothing else before the call, plus every slot below it
    explicit = defaultdict(int)
    def recount():
        explicit.clear()
        for k, o in s.ops.items():
            for r in o.uses:
                for d in s.reach.get((k, r), ()):
                    explicit[d, r] += 1
            for i, r in getattr(o, 'extra', ()):
                for d in reach_kept.get((i, r), ()):
                    explicit[d, r] += 1
    recount()
    def args_at(k, known=None):
        st = s.before[k]
        good = lambda r: st.get(r) and not any(isinstance(d, tuple) and d[0] == 'x' for d in st[r])
        strong = lambda r: good(r) and any(not (isinstance(d, tuple) and d[0] == 'in') and not explicit[d, r]
                                           and s.ops.get(d) is not None and s.ops[d].kind != 'call' for d in st[r])
        if known is not None:
            out, f = [], 0
            for j, ty in enumerate(known):
                if ty in ('float', 'double'):
                    out.append(ARG_F[f]); f += 1
                elif j < 8:
                    out.append(ARG_G[j])
            return [r for r in out if good(r)] if all(good(r) for r in out) else args_at(k)
        g = max([j for j, r in enumerate(ARG_G) if strong(r)], default=-1)
        f = max([j for j, r in enumerate(ARG_F) if strong(r)], default=-1)
        floats = ARG_F[:f + 1]
        out = []
        for j in range(g + 1):
            r = ARG_G[j]
            if good(r) and (strong(r) or not floats):
                out.append(r)
            elif floats:
                out.append(floats.pop(0))
            elif good(r):
                out.append(r)
            else:
                out.append('0')
        return out + [r for r in floats if good(r)]
    calls = {}
    for k in s.before:
        o = s.ops[k]
        if o.kind == 'call':
            calls[k] = args_at(k, (s.protos.get(o.callee) or (None, None))[1])
    for k, a in calls.items():
        o = s.ops[k]
        for r in a:
            if r != '0':
                o.uses.append(r)
                s.reach[k, r] = s.before[k][r]
    recount()
    # what it returns: r3 or f1 set for nothing but the return
    ret = None
    for k, st in s.before.items():
        if s.ops[k].kind == 'return':
            for r in ('f1', 'r3'):
                if any(not isinstance(d, tuple) and not explicit[d, r] and s.ops.get(d) is not None and s.ops[d].kind != 'call'
                       for d in st.get(r, ())):
                    ret = ret or r
    if ret:
        for k, st in s.before.items():
            if s.ops[k].kind == 'return' and st.get(ret) and not all(isinstance(d, tuple) for d in st[ret]):
                s.ops[k].uses.append(ret)
                s.reach[k, ret] = frozenset(d for d in st[ret])
    # conversions keep using the registers they read
    for k, o in s.ops.items():
        for i, r in getattr(o, 'extra', ()):
            s.reach.setdefault((i, r), reach_kept.get((i, r), frozenset()))
    s.webs()
    # dead definitions go, over and over
    live = set(s.ops)
    s.dead = set()
    while True:
        used = set()
        for k in live:
            o = s.ops[k]
            for r in o.uses:
                used |= {(d, r) for d in s.reach.get((k, r), ())}
            for i, r in getattr(o, 'extra', ()):
                used |= {(d, r) for d in s.reach.get((i, r), ())}
            if getattr(o, 'src', '') == 'subfe' or 'ca' in o.uses:   # the carry's source operands are read again
                for d in s.reach.get((k, 'ca'), ()):
                    if s.ops.get(d) is not None and getattr(s.ops[d], 'args', None):
                        for r in s.ops[d].args:
                            used |= {(x, r) for x in s.reach.get((d, r), ())}
        drop = {k for k in live if not s.ops[k].side and not any((k, r) in used for r in s.ops[k].defs)}
        if not drop:
            break
        live -= drop
    s.live_used = used

    s.names, s.types, s.used = {}, {}, set()
    s.count = defaultdict(int)
    s.inline, s.uses_at, s.now = {}, defaultdict(list), None
    # parameters: argument registers read before they are set
    reads = {r for (d, r) in used if isinstance(d, tuple) and d[0] == 'in' and r in ARG_G + ARG_F}
    g = max([j for j, r in enumerate(ARG_G) if r in reads], default=-1)
    f = max([j for j, r in enumerate(ARG_F) if r in reads], default=-1)
    floats, params = ARG_F[:f + 1], []
    for j in range(g + 1):
        params.append(ARG_G[j] if ARG_G[j] in reads or not floats else floats.pop(0))
    params += floats
    for j, r in enumerate(params):
        key = s.find((('in', r), r))
        s.names[key] = 'dr_arg%d' % (j + 1)
        s.types[key] = 'float' if r[0] == 'f' else 'int'
    param_keys = {s.find((('in', r), r)) for r in params}

    # doubles
    for k in live:
        o = s.ops[k]
        for r in o.defs:
            if r[0] == 'f' and (o.kind in ('i2f',) or getattr(o, 'src', '') in (
                    'fadd', 'fsub', 'fmul', 'fdiv', 'fmadd', 'fmsub', 'fnmsub', 'fnmadd', 'fcfid', 'fsqrt') or
                    getattr(o, 'ty', '') == 'double'):
                s.name(k, r, 'd')
                s.types[s.find((k, r))] = 'double'
            if r[0] == 'f' and getattr(o, 'src', '') in ('fctiwz', 'fctidz'):
                s.name(k, r, 'd')
                s.types[s.find((k, r))] = '__int64' if o.src == 'fctidz' else 'int'
            if r[0] == 'r' and re.match(r'(ldx?|mulld)\b', s.texts[k] if isinstance(k, int) else ''):
                s.name(k, r, 'd')
                s.types[s.find((k, r))] = '__int64'

    stats = dict(missed=[], calls=0)
    retty = {'r3': 'int', 'f1': 'float', None: 'void'}[ret]
    first = render(s, live, calls, ret, {}, stats)
    fold_keys = foldable(s, live) if fold else {}
    if fold_keys:
        s.used = set()
        stats = dict(missed=[], calls=0)
        first = render(s, live, calls, ret, fold_keys, stats)
    rows_of, ends, decls = first
    stats['missed'] += s.missed
    lines = structure(s, rows_of, ends, shape)

    out = ['#include <ppcintrinsics.h>', '#include <vectorintrinsics.h>', '#include <math.h>', '#include <stdlib.h>', '']
    out += ['extern char g_%s[];' % g for g in sorted(s.globals)]
    out += ['%s Sub_%s(%s);' % (ty, c, ', '.join(tys)) for (c, tys), ty in sorted(decls.items())]
    sig = ', '.join('%s %s' % (s.types[s.find((('in', r), r))], 'dr_arg%d' % (j + 1)) for j, r in enumerate(params))
    out += ['', '%s Sub_%08X(%s)' % (retty, s.start, sig), '{']
    byty = defaultdict(list)
    for key in s.names:
        if key not in param_keys and key in s.used:
            byty[s.types[key]].append(s.names[key])
    for ty, names in sorted(byty.items()):
        for j in range(0, len(names), 12):
            out.append('    %s %s;' % (ty, ', '.join(names[j:j + 12])))
    if any('dr_stk' in x for x in lines):
        out.append('    __declspec(align(16)) char dr_stk[%d];' % max(16, (s.stack_hi - s.base + 31) & ~15))
    out += lines
    out.append('}')
    stats['lines'] = len(out)
    return '\n'.join(out) + '\n', stats


def render(s, live, calls, ret, fold_keys, stats):
    """Each block's statements, how it ends, and the callees' declarations."""
    rows_of, ends, decls = [], [], {}
    s.inline, s.uses_at, s.where = {}, defaultdict(list), {}

    def cond(k, o):
        """(a, operator for lt/gt/eq, b, whether the branch is taken when it holds)."""
        ds = s.reach.get((k, o.cr), ())
        if len(ds) != 1 or isinstance(next(iter(ds)), tuple) or s.ops.get(next(iter(ds))) is None:
            raise Unsupported('condition from several compares')
        c = s.ops[next(iter(ds))]
        if getattr(c, 'cmp', None) is None:
            raise Unsupported('condition')
        base, on = {'ge': ('lt', False), 'le': ('gt', False), 'ne': ('eq', False)}.get(o.cond, (o.cond, True))
        N = lambda r: s.name(c.i, r, 'u')
        if c.cmp[0] == 'rec':
            return s.name(c.i, c.cmp[1], 'd'), NEG[base], '0', on
        a, b = N(c.cmp[1]), c.cmp[2]
        un = c.cmp[0].startswith('cmpl')
        fl = c.cmp[0] == 'fcmpu'
        b = N(b) if re.match('[rf]', b) else str(imm(b))
        if un:
            a, b = '(unsigned int)' + a, ('(unsigned int)' + b if not re.match(r'\d', b) else b + 'u')
        return a, NEG[base], b, on, fl

    for b in s.bm.blocks:
        rows, end = [], ('next',)
        for k, o in s.order(b):
            if k not in live:
                continue
            s.now = (b.bid, k)
            u = lambda r: s.name(k, r, 'u')
            d = lambda r: s.name(k, r, 'd')
            try:
                if o.kind == 'cmp':
                    continue
                if o.kind == 'goto':
                    end = ('goto', o.to)
                elif o.kind == 'branch':
                    c = cond(k, o)
                    end = ('if', c, o.to) if o.to is not None else ('ifret', c)
                elif o.kind == 'bdnz':
                    name = u('ctr')
                    end = ('if', ('--' + name, '==', '0', False), o.to)
                elif o.kind == 'switch':
                    sw = o.sw
                    rows.append('switch (%s) {' % u('r%d' % sw.index_reg))
                    for t in sw.arm_targets:
                        rows.append('%s goto @%d;' % (' '.join('case %d:' % c for c, x in enumerate(sw.slot_targets) if x == t), s.start + 4 * t))
                    if sw.default_idx is not None:
                        rows.append('default: goto @%d;' % (s.start + 4 * sw.default_idx))
                    rows.append('}')
                    end = ('stop',)
                elif o.kind == 'return':
                    rows.append('return%s;' % (' ' + u(ret) if ret in o.uses else ' 0' if ret else ''))
                    end = ('stop',)
                elif o.kind == 'call':
                    stats['calls'] += 1
                    a = calls[k]
                    tys = ['int' if r == '0' or r[0] == 'r' else 'float' for r in a]
                    vals = [r if r == '0' else u(r) for r in a]
                    res = next((r for r in ('r3', 'f1', 'v1') if (k, r) in s.live_used), None)
                    ty = {'r3': 'int', 'f1': 'float', 'v1': '__vector4', None: 'void'}[res]
                    if o.ptr:
                        text = '((%s (*)(%s))%s)(%s)' % (ty, ', '.join(tys), u('ctr'), ', '.join(vals))
                    else:
                        key = o.callee, tuple(tys)
                        was = decls.get(key)
                        if was in (None, 'void'):
                            decls[key] = ty
                        elif ty not in ('void', was):
                            raise Unsupported('two return types for ' + o.callee)
                        text = 'Sub_%s(%s)' % (o.callee, ', '.join(vals))
                    rows.append(('%s = %s;' % (d(res), text)) if res else text + ';')
                elif o.text:
                    line = o.text(u, d)
                    pure = not o.side and len(o.defs) >= 1
                    key = s.find((k, o.defs[0])) if pure else None
                    if pure:
                        s.where[key] = s.where.get(key, []) + [(b.bid, k)]
                    if key in fold_keys:
                        head = s.names[key] + ' = '
                        if line.startswith(head):
                            e = line[len(head):-1]
                            s.inline[key] = e[1:-1] if re.fullmatch(r'\(\w+\)', e) else e
                            s.used.discard(key)
                            continue
                    rows.append(line)
            except Unsupported as e:
                t = s.texts[o.i] if isinstance(o.i, int) else str(o.i)
                stats['missed'].append('%s: %s' % (t, e))
                rows.append('// not translated: ' + t)
        rows_of.append(rows)
        ends.append(end)
    return rows_of, ends, decls


def foldable(s, live):
    """Webs set once and read once in the same block, with nothing between that could change what they hold."""
    out = set()
    blocks = {b.bid: [(k, o) for k, o in s.order(b) if k in live] for b in s.bm.blocks}
    for key, at in s.where.items():
        uses = s.uses_at.get(key, [])
        if len(at) != 1 or len(uses) != 1 or uses[0][0] != at[0][0]:
            continue
        row = blocks[at[0][0]]
        pos = {k: n for n, (k, _) in enumerate(row)}
        i, j = pos[at[0][1]], pos.get(uses[0][1], -1)
        if j <= i:
            continue
        o = row[i][1]
        if len(o.defs) > 1 and any((o.i, r) in s.live_used for r in o.defs[1:]):
            continue
        between = row[i + 1:j]
        if getattr(o, 'load', False) and any(x.side for _, x in between) or o.kind in ('i2f', 'f2i'):
            continue
        # every register it reads must still hold the same web: none is set again before the use
        reads = {s.find((next(iter(s.reach[k2, r])), r)) for (k2, r) in s.reach if k2 == o.i and s.reach[k2, r]}
        if any(s.find((x.i, r)) in reads for _, x in between if not isinstance(x.i, tuple) for r in x.defs):
            continue
        out.add(key)
    # a folded load must not be carried past a store by the expression it is folded into: keep only direct chains
    changed = True
    while changed:
        changed = False
        for key in list(out):
            b, k = s.where[key][0]
            row = blocks[b]
            pos = {x: n for n, (x, _) in enumerate(row)}
            o, end = s.ops[k], pos[s.uses_at[key][0][1]]
            seen = k
            at = s.uses_at[key][0][1]
            while True:    # where the expression finally lands
                nxt = [x for x in out if s.where[x][0][1] == at]
                if not nxt:
                    break
                at = s.uses_at[nxt[0]][0][1]
            land = pos[at]
            reads = {s.find((next(iter(s.reach[k2, r])), r)) for (k2, r) in s.reach if k2 == k and s.reach[k2, r]}
            mid = [x for _, x in row[pos[k] + 1:land]]
            if getattr(o, 'load', False) and any(x.side for x in mid) or any(
                    s.find((x.i, r)) in reads for x in mid if not isinstance(x.i, tuple) for r in x.defs):
                out.discard(key)
                changed = True
    return out


def structure(s, rows_of, ends, shape):
    """Blocks in address order as nested if/else and do-while where the jumps allow it; goto for the rest."""
    blocks = s.bm.blocks
    at = {s.start + 4 * b.start_idx: b.bid for b in blocks}
    preds = {b.bid: set(b.preds) for b in blocks}
    label = lambda a: 'dr_L_%08X' % a
    addr = lambda b: s.start + 4 * blocks[b].start_idx

    def test(c, on):
        a, op, b, when = c[:4]
        if when == on:
            return '%s %s %s' % (a, op, b)
        if len(c) > 4 and c[4] and op != '==':
            return '!(%s %s %s)' % (a, op, b)
        return '%s %s %s' % (a, {'<': '>=', '>': '<=', '==': '!='}[op], b)

    def closed(i, j, entry):
        """No jump from outside [i, j) lands inside it, but at i from entry."""
        for b in range(i, j):
            for p in preds[b]:
                if not i <= p < j and not (b == i and p in entry):
                    return False
        return True

    def emit(i, j, ind, after, heads):
        """Lines for blocks [i, j); after: the block control goes to when it falls out of the end."""
        out, pad = [], '    ' * ind
        b = i
        while b < j:
            tails = [p for p in preds[b] if p >= b and p < j] if shape and b not in heads else []
            if tails and (t := max(tails)) < j and ends[t][0] in ('if', 'goto') and at.get(ends[t][-1]) == b and all(
                    p >= b and p <= t or p < b for p in preds[b]) and all(
                    b <= p <= t for x in range(b + 1, t + 1) for p in preds[x]):
                out.append('@%d:' % addr(b))
                out.append(pad + 'do {')
                was = ends[t]
                ends[t] = ('loop',)
                out += emit(b, t + 1, ind + 1, None, heads | {b})
                ends[t] = was
                out.append(pad + '} while (%s);' % (test(was[1], True) if was[0] == 'if' else '1'))
                b = t + 1
                continue
            if b not in heads or b != i:
                out.append('@%d:' % addr(b))
            out += [pad + x for x in rows_of[b]]
            e = ends[b]
            nxt = b + 1
            fall = nxt if nxt < j else after
            if e[0] == 'goto':
                if at[e[1]] != fall:
                    out.append(pad + 'goto @%d;' % e[1])
            elif e[0] == 'ifret':
                out.append(pad + 'if (%s) return;' % test(e[1], True))
            elif e[0] == 'if':
                to = at[e[2]]
                end = to if b < to <= j else j if to == after and after is not None else None
                if shape and end is not None and end > nxt and closed(nxt, end, {b}):
                    last = ends[end - 1]
                    other = at[last[1]] if last[0] == 'goto' else None
                    stop = other if other is not None and end < other <= j else j if other is not None and other == after and end < j else None
                    if stop is not None and closed(end, stop, {b}) and to == end:
                        join = stop if stop < j else after
                        out.append(pad + 'if (%s) {' % test(e[1], False))
                        out += emit(nxt, end, ind + 1, join, heads)
                        out.append(pad + '} else {')
                        out += emit(end, stop, ind + 1, join, heads)
                        out.append(pad + '}')
                        b = stop
                        continue
                    out.append(pad + 'if (%s) {' % test(e[1], False))
                    out += emit(nxt, end, ind + 1, end if end < j else after, heads)
                    out.append(pad + '}')
                    b = end
                    continue
                if to != fall:
                    out.append(pad + 'if (%s) goto @%d;' % (test(e[1], True), e[2]))
            b = nxt
        return out

    lines = emit(0, len(blocks), 1, None, frozenset())
    used = {int(m) for x in lines for m in re.findall(r'goto @(\d+);', x)}
    out = []
    for n, x in enumerate(lines):
        if m := re.fullmatch(r'@(\d+):', x):
            if int(m[1]) in used:
                out.append(label(int(m[1])) + ': ;')
        else:
            out.append(re.sub(r'goto @(\d+);', lambda m: 'goto %s;' % label(int(m[1])), x))
    return out


WEAK = 0.4          # a saved source lined up less than this is worth trying to beat


def enabled(info):
    """Opt-in only, and never on a row of the enrolled Moonshot trial: its groups keep the treatment they were given."""
    if info and 'trial_group' in info:
        return False
    return os.environ.get(ENV, '1' if info and info.get('inverse_draft') is True else '0') == '1'


def eligible(size, best, carry=None, note='', replies=0):
    """The first visit's start on a big row that has no source yet, or only a poor one."""
    return size >= MIN_SIZE and not note and not carry and not replies and (not best[1] or best[0] < WEAK)


def mechanical(src):
    """True while a source still has a name only a draft makes up: it is nobody's finished C++, whatever it compiles to."""
    return bool(src and MARK.search(src))


def callee_kinds(wt, bm):
    """{callee: (return type, ['int' or 'float' per argument])} from the definitions of callees the team has matched."""
    out = {}
    for c in {c for b in bm.blocks for _, c in b.calls}:
        try:
            with open('%s/src/%s.cpp' % (wt, c), encoding='utf-8', errors='replace') as f:
                src = re.sub(r'//[^\n]*|/\*.*?\*/', ' ', f.read(), flags=re.S)
        except OSError:
            continue
        found = re.findall(r'^([\w\s*&:]*?)\b(?:\w+::)*\w*%s\s*\(([^;{)]*)\)\s*(?:const\s*)?\{' % c, src, re.M)
        if len(found) != 1 or '::' in found[0][0]:
            continue
        args = [p.strip() for p in found[0][1].split(',') if p.strip() and p.strip() != 'void']
        if any('...' in p or '__vector4' in p and not re.search(r'[*&]', p) for p in args):
            continue
        out[c] = found[0][0].strip(), ['float' if re.match(r'(?:const\s+)?(float|double|f32)\b(?!\s*[*&])', p) else 'int'
                                       for p in args]
    return out


def drafts(wt, packet, most):
    """(up to `most` different sources, why there are none)."""
    bm = regional_assembly.extract_map(packet)
    if bm.ambiguous and not bm.blocks:       # an irreducible or one-region function still has its blocks: enough here
        return [], 'control flow: ' + bm.ambiguous
    known, out, why = callee_kinds(wt, bm), [], ''
    for fold, kinds, base in RENDERINGS:
        if len(out) >= most:
            break
        try:
            src, stats = lift(bm, known if kinds else None, fold=fold, base=base)
        except Exception as e:      # a listing it has no rule for: the row goes on as if the option were off
            why = why or 'translation: %s: %s' % (type(e).__name__, str(e)[:120])
            continue
        if src not in [x for x, _ in out]:
            out.append((src, stats))
    return out, '' if out else why


def settled(out, src):
    """EXACT, and written by someone: what a row may end on."""
    return compile_compare.score(out)[2] and not mechanical(src)


def start(args, addr, packet, s, limit):
    """Compile a row's drafts into Search s, each charged: (the best as Search keeps it, or None; what to record)."""
    most = min(BUILDS, max(1, limit // 4), limit - s.runs)
    made, why = drafts(args.wt, packet, most) if most > 0 else ([], 'no compiles left')
    sym, best, builds = 'Sub_' + addr, None, 0
    for src, stats in made:
        if (source_rules.banned(src) or not source_rules.includes_ok(src) or source_rules.repo_reach(args.wt, src)
                or compile_compare.team_refused(args.wt, src, addr)):
            why = 'source rules'
            continue
        if (src.strip(), sym, '/O2') in s.files:      # an earlier visit's draft came back as the seed
            continue
        out = compile_compare.compile_text(args.wt, src, addr, sym, '/O2')
        builds += 1
        t, _ = s.add(src, sym, '/O2', 'Fleet\'s mechanical draft from the listing', out)
        if compile_compare.score(out)[1] and (best is None or t.rank > best.rank):
            best = t
    s.flat = s.repeats = 0      # the model's streaks start with the model
    if made and not best:
        why = why or 'no draft compiled'
    a, total, _ = compile_compare.aligned(best.out) if best else (0, 0, None)
    return best, dict(inverse_draft=bool(best), inverse_draft_builds=builds, inverse_draft_reason=why,
                      inverse_draft_start=round(a / total, 4) if total else 0.0)


NOTE = """

The source above is a draft Fleet made by translating the game's listing instruction by instruction: no one has read it.
Its calls, constants, offsets and branches follow the listing, so trust those over a fresh guess, but its types, argument
lists and variable lifetimes are guesses, and `// not translated:` lines are gaps to fill. Work from it: keep what
lines up and fix the regions that don't. Turn its casts into structs, its gotos into loops and its single-use temporaries
into expressions as you go; that is also what moves register choice. Every name that begins with `dr_` is made up. A file
that still has one is never accepted, even when it compiles EXACT, so name things for what they are before the end."""
RENAME = ('This compiles to the game\'s exact listing, but it still has the draft\'s made-up `dr_` names, so it is not accepted. '
          'Send the same file with every `dr_` name replaced by one that says what the thing is, and change nothing else.')
