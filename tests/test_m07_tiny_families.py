"""Offline tests and held-out family evaluation for M07 tiny straight-line family seeding."""
import hashlib
import io
import os
import re
import struct
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tests import test_search as stock
from lsc4fleet.batches import tools_hold
from lsc4fleet.core import config, runner, source_rules
from lsc4fleet.fleet import fleet
from lsc4fleet.matching import beta_sibling_seed as b, compile_compare, harness, search, seeds


BASE = b.BASE
BLR = b.BLR
PIN_A = ('a' * 40, 'b' * 40)
PIN_B = ('c' * 40, 'd' * 40)
REV = 'e' * 40


def _u16(v):
    return v & 0xffff


def _d(op, rd, ra, disp):
    return (op << 26) | (rd << 21) | (ra << 16) | _u16(disp)


def _branch(pc, dst, lk=True):
    return (18 << 26) | ((dst - pc) & 0x03fffffc) | int(lk)


def _words(*seq):
    return struct.pack('>%dI' % len(seq), *seq)


def _image(entries, code, total_size=8192):
    img = bytearray(total_size)
    img[:2] = b'MZ'
    struct.pack_into('<I', img, 0x3c, 64)
    img[64:68] = b'PE\0\0'
    struct.pack_into('<H12xH', img, 70, 1, 0)
    struct.pack_into('<8sII', img, 88, b'.pdata', 8 * len(entries), 128)
    for i, (a, sz) in enumerate(entries):
        struct.pack_into('>II', img, 128 + 8 * i, a, (sz // 4) << 8)
    for a, raw in code.items():
        img[a - BASE:a - BASE + len(raw)] = raw
    return bytes(img)


def _make_oracle(specs):
    """Deterministic offline match.py oracle verifying exact semantics, extent, and flags."""
    def oracle(wt, text, addr, sym, flags):
        spec = specs.get(addr)
        if not spec:
            return stock.compiled(stock.build(wt, text, addr, sym, flags).replace('-> EXACT', '-> NOT EXACT'))
        want_words = spec['words']
        n = len(want_words)
        want_flags = spec.get('flags', '/O2')
        want_sym = 'Sub_' + addr
        if sym != want_sym or flags != want_flags or source_rules.banned(text) or not source_rules.includes_ok(text):
            return stock.compiled(stock.listing(['nop'] * n, ['lwz r3, 0(r3)'] * n))
        kind = spec['kind']
        ok = False
        if kind == 'empty':
            ok = bool(re.search(r'void\s+%s\s*\(\s*(?:void)?\s*\)\s*\{\s*\}' % want_sym, text))
        elif kind == 'const':
            m = re.search(r'int\s+%s\s*\(\s*(?:void)?\s*\)\s*\{\s*return\s+(-?(?:0x[0-9A-Fa-f]+|\d+))\s*;\s*\}' % want_sym, text)
            ok = bool(m and int(m[1], 0) == spec['val'])
        elif kind == 'getter':
            tp = spec['ctype']
            off = spec['off']
            m_pad = re.search(r'char\s+pad\s*\[\s*(0x[0-9A-Fa-f]+|\d+)\s*\]\s*;\s*%s\s+(\w+)\s*;' % re.escape(tp), text)
            m_ptr = re.search(r'\*\(\s*%s\s*\*\s*\)\(\s*\w+\s*\+\s*(-?(?:0x[0-9A-Fa-f]+|\d+))\s*\)' % re.escape(tp), text)
            if m_pad and '%s %s(' % (tp, want_sym) in text and 'return s->' in text:
                ok = int(m_pad[1], 0) == off
            elif m_ptr and '%s %s(' % (tp, want_sym) in text:
                ok = int(m_ptr[1], 0) == off
        elif kind == 'addr':
            m = re.search(r'return\s+\w+\s*\+\s*(-?(?:0x[0-9A-Fa-f]+|\d+))\s*;', text)
            ok = bool(m and int(m[1], 0) == spec['off'] and want_sym in text)
        elif kind == 'const_stores':
            pairs = re.findall(r'\*\(\s*(int|unsigned int|unsigned)\s*\*\s*\)\(\s*\w+\s*\+\s*(-?(?:0x[0-9A-Fa-f]+|\d+))\s*\)\s*=\s*(-?(?:0x[0-9A-Fa-f]+|\d+))[uUlL]*\s*;', text)
            got = [(int(o, 0), int(v, 0)) for _, o, v in pairs]
            ok = got == spec['stores'] and want_sym in text
        elif kind == 'tail_field':
            c_hex = '%08X' % spec['callee']
            m_ptr = re.search(r'Sub_%s\s*\(\s*\*\(\s*void\s*\*\*\s*\)\(\s*\w+\s*\+\s*(-?(?:0x[0-9A-Fa-f]+|\d+))\s*\)\s*\)' % c_hex, text)
            ok = bool(m_ptr and int(m_ptr[1], 0) == spec['off'] and want_sym in text)
        elif kind == 'call_wrap':
            c_hex = '%08X' % spec['callee']
            m_ptr = re.search(r'Sub_%s\s*\(\s*\*\(\s*int\s*\*\s*\)\(\s*\w+\s*\+\s*(-?(?:0x[0-9A-Fa-f]+|\d+))\s*\)\s*\)' % c_hex, text)
            ok = bool(m_ptr and int(m_ptr[1], 0) == spec['off'] and want_sym in text)
        mine = ['insn_%d' % i for i in range(n)] if ok else ['diff_%d' % i for i in range(n)]
        game = ['insn_%d' % i for i in range(n)]
        lines = ['%s %08x  %-36s | %s' % ('  ' if a == g else '**', int(addr, 16) + 4 * i, a, g)
                 for i, (a, g) in enumerate(zip(mine, game))]
        verdict = '%s %s %s: %d/%d equal, mine %d, theirs %d, same order %d%% -> %s' % (
            addr, sym, flags, n if ok else 0, n, n, n, 100 if ok else 0, 'EXACT' if ok else 'NOT EXACT')
        out = compile_compare.Run('\n'.join(lines + [verdict]))
        out.verdict = (n if ok else 0, n, ok)
        return out
    return oracle


class TinyFamilyUnitTests(unittest.TestCase):
    def setUp(self):
        for fn in (b.snapshot, b.indexed, b.donors, b.family_index):
            fn.cache_clear()

    def _run_lookup(self, entries, code, index_rows, matches_rows, sources, target_addr, size, *,
                    pin=PIN_A, hash_ok=True, limit=3, exclude=(), allow_published=False):
        img = _image(entries, code)
        index_csv = 'address,size,found_by,status\n' + '\n'.join(
            '%08X,%d,%s,%s' % r for r in index_rows)
        matches_csv = 'address,symbol,flags\n' + '\n'.join(
            '%08X,%s,%s' % r for r in matches_rows)

        def fake_git(wt, *args):
            if args == ('rev-parse', '--verify', 'refs/remotes/origin/main^{commit}'):
                return REV.encode()
            if args == ('cat-file', 'blob', REV + ':matches.csv'):
                return matches_csv.encode()
            if len(args) == 3 and args[:2] == ('cat-file', 'blob') and args[2].startswith(REV + ':src/'):
                key = args[2].split('/')[-1].split('.')[0]
                if key in sources:
                    return sources[key].encode()
            raise subprocess_error()

        def subprocess_error():
            return b.subprocess.CalledProcessError(1, 'git')

        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            p = Path(tmp, 'image.bin')
            p.write_bytes(img)
            for fn in (b.snapshot, b.indexed, b.donors, b.family_index):
                fn.cache_clear()
            stack.enter_context(patch.object(runner, 'image', return_value=str(p)))
            stack.enter_context(patch.object(config, 'IMAGE_SIZE', len(img)))
            sha = hashlib.sha256(img).hexdigest() if hash_ok else '0' * 64
            stack.enter_context(patch.object(b, 'TU8_SHA256', sha))
            stack.enter_context(patch.object(tools_hold, 'batch_index',
                                             side_effect=lambda _: io.StringIO(index_csv)))
            stack.enter_context(patch.object(b, 'git', side_effect=fake_git))
            return b.candidates(tmp, '%08X' % target_addr, size, pin, limit=limit,
                                exclude=exclude, allow_published_target=allow_published)

    def test_common_family_bounds_blob_reads_even_with_duplicate_sources(self):
        donors = [BASE + 0x300 + i * 16 for i in range(20)]
        target = BASE + 0x600
        entries = [(a, 8) for a in donors + [target]]
        code = {a: _words(_d(32, 3, 3, 8), BLR) for a, _ in entries}
        index = [(a, sz, 'pdata', 'checked') for a, sz in entries]
        matches = [(a, 'Sub_%08X' % a, '/O2') for a in donors]
        sources = {'%08X' % a: 'int Sub_%08X(char* p) { return *(int*)(p + 8); }' % a for a in donors}
        with patch.object(b, 'family_rewrite', return_value=None) as rewrite:
            self.assertTrue(self._run_lookup(entries, code, index, matches, sources, target, 8))
            self.assertEqual(rewrite.call_count, 12)

    def test_binds_offsets_widths_signedness_immediates_and_callees(self):
        d1, d2, d3, d4 = (BASE + x for x in (0x300, 0x340, 0x380, 0x3C0))
        t1, t2, t3, t4 = (BASE + x for x in (0x500, 0x540, 0x580, 0x5C0))
        c1, c2 = BASE + 0x700, BASE + 0x740
        entries = [(d1, 8), (d2, 8), (d3, 12), (d4, 8), (t1, 8), (t2, 8), (t3, 12), (t4, 8), (c1, 16), (c2, 16)]
        code = {
            d1: _words(_d(42, 3, 3, 0x10), BLR),                  # lha r3, 0x10(r3) (signed 16-bit)
            t1: _words(_d(42, 3, 3, 0x24), BLR),                  # lha r3, 0x24(r3)
            d2: _words(_d(40, 3, 3, 0x10), BLR),                  # lhz r3, 0x10(r3) (unsigned 16-bit)
            t2: _words(_d(40, 3, 3, 0x0), BLR),                   # lhz r3, 0(r3) -> canonical fallback
            d3: _words(_d(34, 3, 3, 0x8), 0x7c630774, BLR),       # lbz + extsb (signed 8-bit)
            t3: _words(_d(34, 3, 3, 0x1C), 0x7c630774, BLR),
            d4: _words(_d(32, 3, 3, 0x4), _branch(d4 + 4, c1, False)),
            t4: _words(_d(32, 3, 3, 0x18), _branch(t4 + 4, c2, False)),
        }
        index = [(a, sz, 'pdata', 'checked') for a, sz in entries]
        matches = [
            (d1, 'Sub_%08X' % d1, '/O2'),
            (d2, 'Sub_%08X' % d2, '/O2'),
            (d3, 'Sub_%08X' % d3, '/O2'),
            (d4, 'Sub_%08X' % d4, '/O2'),
        ]
        sources = {
            '%08X' % d1: '// 0x%08X: signed short.\nstruct S { char pad[0x10]; short v; };\nshort Sub_%08X(S* s) { return s->v; }\n' % (d1, d1),
            '%08X' % d2: '// 0x%08X: unsigned short.\nstruct S { char pad[0x10]; unsigned short v; };\nunsigned short Sub_%08X(S* s) { return s->v; }\n' % (d2, d2),
            '%08X' % d3: '// 0x%08X: signed char.\nsigned char Sub_%08X(char* p) { return *(signed char*)(p + 0x8); }\n' % (d3, d3),
            '%08X' % d4: '// 0x%08X: tail.\nint Sub_%08X(void* p);\nint Sub_%08X(char* s) { return Sub_%08X(*(void**)(s + 0x4)); }\n' % (d4, c1, d4, c1),
        }
        res1 = self._run_lookup(entries, code, index, matches, sources, t1, 8)
        self.assertTrue(res1)
        self.assertIn('char pad[0x24]; short v;', res1[0][0])
        self.assertNotIn('unsigned short', res1[0][0])

        res2 = self._run_lookup(entries, code, index, matches, sources, t2, 8)
        self.assertTrue(res2)
        self.assertIn('*(unsigned short*)(self + 0)', res2[0][0])

        res3 = self._run_lookup(entries, code, index, matches, sources, t3, 12)
        self.assertTrue(res3)
        self.assertIn('*(signed char*)(p + 0x1C)', res3[0][0])

        res4 = self._run_lookup(entries, code, index, matches, sources, t4, 8)
        self.assertTrue(res4)
        self.assertIn('Sub_%08X(*(void**)(s + 0x18))' % c2, res4[0][0])

    def test_rejects_ambiguous_side_effects_signedness_mismatch_and_over_128_bytes(self):
        d, t = BASE + 0x300, BASE + 0x500
        # 1. Signedness mismatch: donor is lha (signed), target is lhz (unsigned) -> no match
        self.assertIsNone(b.bind_family(d, t, b.family_shape(d, _words(_d(42, 3, 3, 8), BLR)),
                                        b.family_shape(t, _words(_d(40, 3, 3, 8), BLR)), {d, t}))
        # 2. Non-bijective offset collapse (two distinct donor offsets -> same target offset)
        s_d = b.family_shape(d, _words(_d(36, 4, 3, 8), _d(36, 5, 3, 12), BLR))
        s_t = b.family_shape(t, _words(_d(36, 4, 3, 16), _d(36, 5, 3, 16), BLR))
        self.assertIsNone(b.bind_family(d, t, s_d, s_t, {d, t}))
        # 3. Overlapping intervals [0x10, 0x14) and [0x12, 0x14)
        self.assertIsNone(b.family_shape(t, _words(_d(32, 4, 3, 0x10), _d(40, 5, 3, 0x12), BLR)))
        # 4. Non-straight-line (conditional branch), lis (global), r13 (TLS), bctrl, mid-blr
        for bad in (
            _words(0x41820008, _d(14, 3, 0, 1), BLR),
            _words(_d(15, 3, 0, 0x8200), BLR),
            _words(_d(32, 3, 13, 4), BLR),
            _words(0x4e800421, BLR),
            _words(BLR, _d(14, 3, 0, 1), BLR),
        ):
            self.assertIsNone(b.family_shape(t, bad))
        # 5. Size boundary: 128B straight-line accepted, 132B rejected by family_shape
        w128 = _words(*([_d(14, 11, 0, 0)] + [_d(36, 11, 3, 4 * i) for i in range(30)] + [BLR]))
        w132 = _words(*([_d(14, 11, 0, 0)] + [_d(36, 11, 3, 4 * i) for i in range(31)] + [BLR]))
        self.assertEqual(len(w128), 128)
        self.assertIsNotNone(b.family_shape(t, w128))
        self.assertIsNone(b.family_shape(t, w132))
        # 6. Volatile / global g_ / #define rejected in family_rewrite
        sig = b.family_shape(d, _words(_d(32, 3, 3, 8), BLR))
        sig_t = b.family_shape(t, _words(_d(32, 3, 3, 12), BLR))
        binding = b.bind_family(d, t, sig, sig_t, set())
        for bad_src in (
            'int Sub_%08X(int* p) { volatile int* q = p; return *(int*)((char*)q + 8); }' % d,
            'extern int g_82AA0000;\nint Sub_%08X(char* p) { return *(int*)(p + 8) + g_82AA0000; }' % d,
            '#define OFF 8\nint Sub_%08X(char* p) { return *(int*)(p + OFF); }' % d,
        ):
            self.assertIsNone(b.family_rewrite(bad_src, d, t, sig, sig_t, binding))

    def test_wrong_target_and_changed_pin_controls_and_target_excluded(self):
        d, t, c1, c2 = (BASE + x for x in (0x300, 0x500, 0x700, 0x740))
        entries = [(d, 8), (t, 8), (c1, 16)]  # Note: c2 is NOT in starts!
        code = {
            d: _words(_d(32, 3, 3, 4), _branch(d + 4, c1, False)),
            t: _words(_d(32, 3, 3, 8), _branch(t + 4, c2, False)),
        }
        index = [(d, 8, 'pdata', 'checked'), (t, 8, 'pdata', 'checked'), (c1, 16, 'call', 'checked')]
        matches = [(d, 'Sub_%08X' % d, '/O2'), (t, 'Sub_%08X' % t, '/O2')]
        sources = {
            '%08X' % d: 'int Sub_%08X(void*);\nint Sub_%08X(char* s) { return Sub_%08X(*(void**)(s + 4)); }\n' % (c1, d, c1),
            '%08X' % t: 'int Sub_%08X(void*);\nint Sub_%08X(char* s) { return Sub_%08X(*(void**)(s + 8)); }\n' % (c2, t, c2),
        }
        # Wrong target control: c2 not in starts -> rejected (0 candidates)
        self.assertEqual(self._run_lookup(entries, code, index, matches, sources, t, 8, allow_published=True), [])
        # Target self-exclusion: when t is the ONLY matching member in matches, exclude={t} yields []
        code_ok = {t: _words(_d(32, 3, 3, 8), _branch(t + 4, c1, False))}
        self.assertEqual(self._run_lookup([(t, 8), (c1, 16)], code_ok, [(t, 8, 'pdata', 'checked'), (c1, 16, 'call', 'checked')],
                                          [(t, 'Sub_%08X' % t, '/O2')], sources, t, 8, exclude=(t,), allow_published=True), [])
        # Changed-pin control: invalid/changed pin or mismatched SHA256 yields []
        self.assertEqual(self._run_lookup(entries, code, index, matches, sources, t, 8, hash_ok=False), [])
        self.assertEqual(b.candidates('', '%08X' % t, 8, ('bad', PIN_A[1])), [])
        # Switching between PIN_A and PIN_B must not serve stale cached index
        code_get = {d: _words(_d(32, 3, 3, 4), BLR), t: _words(_d(32, 3, 3, 8), BLR)}
        src_get = {'%08X' % d: 'int Sub_%08X(char* p) { return *(int*)(p + 4); }\n' % d}
        img = _image([(d, 8), (t, 8)], code_get)
        idx_a = 'address,size,found_by,status\n%08X,8,pdata,checked\n%08X,8,pdata,checked\n' % (d, t)
        idx_b = 'address,size,found_by,status\n%08X,8,pdata,checked\n' % d  # PIN_B lacks target t!
        m_csv = 'address,symbol,flags\n%08X,Sub_%08X,/O2\n' % (d, d)
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            p = Path(tmp, 'image.bin')
            p.write_bytes(img)
            for fn in (b.snapshot, b.indexed, b.donors, b.family_index):
                fn.cache_clear()
            stack.enter_context(patch.object(runner, 'image', return_value=str(p)))
            stack.enter_context(patch.object(config, 'IMAGE_SIZE', len(img)))
            stack.enter_context(patch.object(b, 'TU8_SHA256', hashlib.sha256(img).hexdigest()))
            stack.enter_context(patch.object(tools_hold, 'batch_index',
                                             side_effect=lambda pin: io.StringIO(idx_a if pin[1] == PIN_A[1] else idx_b)))
            stack.enter_context(patch.object(b, 'git', side_effect=lambda wt, *a: (
                REV.encode() if a[0] == 'rev-parse' else
                m_csv.encode() if a[2].endswith(':matches.csv') else src_get['%08X' % d].encode())))
            self.assertEqual(len(b.candidates(tmp, '%08X' % t, 8, PIN_A)), 3)  # int, unsigned int, void* up to 3
            self.assertEqual(b.candidates(tmp, '%08X' % t, 8, PIN_B), [])

    def test_at_most_three_candidates_within_budget_and_fallback(self):
        cands = [('// 0x%08X: c%d.\nint Sub_%08X() { return %d; }\n' % (BASE + 0x500, i, BASE + 0x500, i),
                  'Sub_%08X' % (BASE + 0x500), '/O2', '%08X' % (BASE + 0x300 + 4 * i)) for i in range(5)]
        target = '%08X' % (BASE + 0x500)
        args = SimpleNamespace(wt='', prior=None)

        def run_with(budget, hit_on):
            calls = []
            seen = {'sibling_budget': budget}

            def fake_compile(wt, src, addr, sym, flags):
                calls.append((src, flags))
                exact = hit_on is not None and len(calls) == hit_on
                c = compile_compare.Run('out')
                c.verdict = (2, 2, exact) if exact else (1, 2, False)
                return c

            with (patch.dict(os.environ, LSC4_COMBINED_BETA='1'),
                  patch.object(seeds, 'near_shared', return_value=('', '', '', [])),
                  patch.object(seeds.glob, 'glob', return_value=[]),
                  patch.object(b, 'candidates', return_value=cands[:min(3, budget)]),
                  patch.object(compile_compare, 'compile_text', side_effect=fake_compile)):
                best = seeds.seed(args, target, seen, sibling_row=(8, PIN_A))
            return best, seen, len(calls)

        # Stops early on 2nd candidate hit (zero-model EXACT, only 2 probes)
        best, seen, count = run_with(budget=8, hit_on=2)
        self.assertTrue(compile_compare.score(best[4])[2])
        self.assertEqual((count, seen['sibling_probes']), (2, 2))
        # Caps at 3 when all miss, leaving rest of budget for normal fallback
        best, seen, count = run_with(budget=8, hit_on=None)
        self.assertFalse(compile_compare.score(best[4])[2])
        self.assertEqual((count, seen['sibling_probes']), (3, 3))
        # Respects tight normal budget (budget=2 -> max 2 probes)
        best, seen, count = run_with(budget=2, hit_on=None)
        self.assertEqual((count, seen['sibling_probes']), (2, 2))
        # Fleet history accumulates multi-probe sibling_probe events across restarts
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(tmp + '/muse/harness')
            with open(tmp + '/muse/harness/events.jsonl', 'w') as f:
                f.write('{"t":0,"addr":"A","what":"start","builds":0}\n'
                        '{"t":1,"addr":"A","what":"sibling_probe","builds":3,"best":0.5}\n'
                        '{"t":2,"addr":"A","what":"compile","builds":2,"best":0.7}\n')
            with patch.object(fleet.common, 'STATE_DIR', tmp):
                got = fleet.history(SimpleNamespace(keys=['muse']), {'running': {'A': 'muse'}})
            self.assertEqual(got['A']['sibling_probes'], 3)
            self.assertEqual(got['A']['used'], 5)


def evaluate_held_out():
    """Offline held-out evaluation across tiny straight-line families and negative controls."""
    # Family donors (published) + held-out targets + wrong-target / ambiguous controls
    c1, c2 = BASE + 0x1000, BASE + 0x1040
    donors_data = [
        (BASE + 0x300, 4, _words(BLR), 'void Sub_%08X() {}\n', '/O2', None),
        (BASE + 0x320, 8, _words(_d(14, 3, 0, 109), BLR), 'int Sub_%08X() { return 109; }\n', '/O2', None),
        (BASE + 0x340, 8, _words(_d(48, 1, 3, 0x4), BLR),
         'struct S { char pad[0x4]; float v; };\nfloat Sub_%08X(S* s) { return s->v; }\n', '/O2', None),
        (BASE + 0x360, 8, _words(_d(42, 3, 3, 0x10), BLR),
         'struct S { char pad[0x10]; short v; };\nshort Sub_%08X(S* s) { return s->v; }\n', '/O2', None),
        (BASE + 0x380, 8, _words(_d(40, 3, 3, 0x10), BLR),
         'struct S { char pad[0x10]; unsigned short v; };\nunsigned short Sub_%08X(S* s) { return s->v; }\n', '/O2', None),
        (BASE + 0x3A0, 8, _words(_d(14, 3, 3, 0x8), BLR),
         'char* Sub_%08X(char* p) { return p + 0x8; }\n', '/O2', None),
        (BASE + 0x3C0, 16, _words(_d(14, 11, 0, 0), _d(36, 11, 3, 0xC), _d(36, 11, 3, 0x1C), BLR),
         'void Sub_%08X(char* self) {\n    *(unsigned*)(self + 0xc) = 0x0u;\n    *(unsigned*)(self + 0x1c) = 0x0u;\n}\n', '/O2', None),
        (BASE + 0x3E0, 8, _words(_d(32, 3, 3, 0x4), _branch(BASE + 0x3E4, c1, False)),
         'int Sub_%08X(void* p);\nint Sub_%08X(char* s) { return Sub_%08X(*(void**)(s + 0x4)); }\n', '/O2', c1),
        (BASE + 0x3F0, 8, _words(_d(32, 3, 3, 0x8), BLR),
         'void* Sub_%08X(char* self) { return *(void**)(self + 0x8); }\n', '/O2', None),
    ]
    held_out = [
        (BASE + 0x400, 4, _words(BLR), {'kind': 'empty', 'words': [BLR]}),
        (BASE + 0x420, 8, _words(_d(14, 3, 0, -1), BLR), {'kind': 'const', 'val': -1, 'words': [_d(14, 3, 0, -1), BLR]}),
        (BASE + 0x440, 8, _words(_d(48, 1, 3, 0x34), BLR), {'kind': 'getter', 'ctype': 'float', 'off': 0x34, 'words': [0, 0]}),
        (BASE + 0x460, 8, _words(_d(42, 3, 3, 0x24), BLR), {'kind': 'getter', 'ctype': 'short', 'off': 0x24, 'words': [0, 0]}),
        (BASE + 0x480, 8, _words(_d(40, 3, 3, 0x0), BLR), {'kind': 'getter', 'ctype': 'unsigned short', 'off': 0, 'words': [0, 0]}),
        (BASE + 0x4A0, 8, _words(_d(14, 3, 3, 0x28), BLR), {'kind': 'addr', 'off': 0x28, 'words': [0, 0]}),
        (BASE + 0x4C0, 16, _words(_d(14, 11, 0, 0), _d(36, 11, 3, 0x10), _d(36, 11, 3, 0x20), BLR),
         {'kind': 'const_stores', 'stores': [(0x10, 0), (0x20, 0)], 'words': [0, 0, 0, 0]}),
        (BASE + 0x4E0, 8, _words(_d(32, 3, 3, 0x18), _branch(BASE + 0x4E4, c2, False)),
         {'kind': 'tail_field', 'off': 0x18, 'callee': c2, 'words': [0, 0]}),
        # Multi-probe hit: donor returns void*, oracle requires int -> 1st probe misses, 2nd probe hits EXACT
        (BASE + 0x500, 8, _words(_d(32, 3, 3, 0x14), BLR), {'kind': 'getter', 'ctype': 'int', 'off': 0x14, 'words': [0, 0]}),
        # Multi-probe miss + fallback: requires /O1, probes 3 /O2 variants then falls back
        (BASE + 0x520, 8, _words(_d(32, 3, 3, 0x20), BLR), {'kind': 'getter', 'ctype': 'int', 'off': 0x20, 'flags': '/O1', 'words': [0, 0]}),
        # Negative / unindexed / branched controls (should fall back with 0 failed sibling probes):
        (BASE + 0x600, 12, _words(0x41820008, _d(14, 3, 0, 1), BLR), {'kind': 'none', 'words': [0, 0, 0]}),
        (BASE + 0x620, 8, _words(_d(15, 3, 0, 0x8200), BLR), {'kind': 'none', 'words': [0, 0]}),
    ]
    entries = ([(a, sz) for a, sz, _, _, _, _ in donors_data]
               + [(a, sz) for a, sz, _, _ in held_out]
               + [(c1, 16), (c2, 16)])
    code = {a: raw for a, _, raw, _, _, _ in donors_data}
    code.update({a: raw for a, _, raw, _ in held_out})
    img = _image(entries, code)
    index_csv = 'address,size,found_by,status\n' + '\n'.join(
        '%08X,%d,pdata,checked' % (a, sz) for a, sz in entries)
    matches_csv = 'address,symbol,flags\n' + '\n'.join(
        '%08X,Sub_%08X,%s' % (a, a, fl) for a, _, _, _, fl, _ in donors_data)
    sources = {}
    for a, _, _, tmpl, _, cal in donors_data:
        if cal is not None:
            sources['%08X' % a] = tmpl % (cal, a, cal)
        else:
            sources['%08X' % a] = tmpl % a
    specs = {'%08X' % a: sp for a, _, _, sp in held_out}
    oracle = _make_oracle(specs)

    def run_cohort(beta_enabled, *, pin=PIN_A, hash_ok=True):
        zero_model_exact = 0
        model_exact = 0
        total_probes = 0
        failed_probes = 0
        sim_secs = 0.0
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
            p = Path(tmp, 'image.bin')
            p.write_bytes(img)
            for fn in (b.snapshot, b.indexed, b.donors, b.family_index):
                fn.cache_clear()
            stack.enter_context(patch.object(runner, 'image', return_value=str(p)))
            stack.enter_context(patch.object(config, 'IMAGE_SIZE', len(img)))
            sha = hashlib.sha256(img).hexdigest() if hash_ok else '0' * 64
            stack.enter_context(patch.object(b, 'TU8_SHA256', sha))
            stack.enter_context(patch.object(tools_hold, 'batch_index',
                                             side_effect=lambda _: io.StringIO(index_csv)))
            stack.enter_context(patch.object(b, 'git', side_effect=lambda wt, *a: (
                REV.encode() if a[0] == 'rev-parse' else
                matches_csv.encode() if a[2].endswith(':matches.csv') else
                sources[a[2].split('/')[-1].split('.')[0]].encode())))
            stack.enter_context(patch.object(seeds, 'near_shared', return_value=('', '', '', [])))
            stack.enter_context(patch.object(seeds.glob, 'glob', return_value=[]))
            stack.enter_context(patch.object(compile_compare, 'compile_text', side_effect=oracle))
            stack.enter_context(patch.object(harness, 'STATE_DIR', tmp))
            stack.enter_context(patch.object(harness, 'BACKENDS', {
                'w': {'harness_profile': 'combined-beta' if beta_enabled else 'standard', 'loop': 'search'}}))
            stack.enter_context(patch.object(search, 'STRETCH', 0))
            stack.enter_context(patch.object(search.tricks.Hints, 'before_reply', return_value=''))
            stack.enter_context(patch.object(harness, 'profile_packet', return_value=('packet', '', 0)))
            stack.enter_context(patch.object(search, 'local_tries', return_value=(0, False)))
            stack.enter_context(patch.object(harness, 'deep_search', side_effect=lambda a, r, bst: (bst, {})))
            # Baseline model solves only 3/10 rows with 2 model replies (~20s/row); sibling probe is ~0.5s
            model_wins = {'%08X' % (BASE + 0x400), '%08X' % (BASE + 0x420), '%08X' % (BASE + 0x600)}

            def fake_ask(worker, msgs, usage, **kw):
                addr = model_calls_addr[0]
                if addr in model_wins:
                    return '```cpp\nvoid Sub_%s() {}\n```\nsymbol: Sub_%s\nflags: /O2\n' % (addr, addr)
                return '```cpp\nint x();\n```\nsymbol: Sub_%s\nflags: /O2\n' % addr

            model_calls_addr = ['']

            def fake_ask_wrap(worker, msgs, usage, **kw):
                nonlocal sim_secs
                sim_secs += 10.0  # simulated LLM round latency
                return fake_ask(worker, msgs, usage, **kw)

            stack.enter_context(patch.object(harness.model_calls, 'ask', side_effect=fake_ask_wrap))
            stack.enter_context(patch.object(harness.model_calls, 'log_event'))

            for idx, (a, sz, _, sp) in enumerate(held_out, 1):
                addr_hex = '%08X' % a
                model_calls_addr[0] = addr_hex
                os.makedirs(tmp + '/w/harness', exist_ok=True)
                args = SimpleNamespace(worker='w', wt=tmp, rounds=8, passes=1, seed=True, row_pin=pin)
                r = harness.work(args, '', {}, (str(idx), addr_hex, sz, ''))
                probes = r.get('sibling_probes', 0)
                total_probes += probes
                sim_secs += probes * 0.5  # simulated match.py probe time
                if r['exact'] and r['replies'] == 0:
                    zero_model_exact += 1
                    failed_probes += max(0, probes - 1)
                else:
                    if r['exact']:
                        model_exact += 1
                    failed_probes += probes
        total_wins = zero_model_exact + model_exact
        wins_per_hour = total_wins / (sim_secs / 3600.0) if sim_secs else 0.0
        overhead = failed_probes / len(held_out)
        return {
            'rows': len(held_out),
            'zero_model_exact': zero_model_exact,
            'total_wins': total_wins,
            'wins_per_hour': round(wins_per_hour, 1),
            'total_probes': total_probes,
            'failed_probes': failed_probes,
            'failed_probe_overhead_per_row': round(overhead, 3),
        }

    baseline = run_cohort(False)
    m07 = run_cohort(True)
    changed_pin_ctrl = run_cohort(True, hash_ok=False)
    # Wrong-target control: signedness swapped (lha vs lhz) on oracle fails -> 0 false zero-model EXACT
    specs_wrong = dict(specs)
    specs_wrong['%08X' % (BASE + 0x460)] = {'kind': 'getter', 'ctype': 'unsigned short', 'off': 0x24, 'words': [0, 0]}
    return baseline, m07, changed_pin_ctrl, _make_oracle(specs_wrong)


class HeldOutEvaluationTests(unittest.TestCase):
    def test_held_out_benchmark_measures_and_controls(self):
        baseline, m07, bad_pin, wrong_oracle = evaluate_held_out()
        self.assertEqual(baseline['zero_model_exact'], 0)
        self.assertEqual(m07['zero_model_exact'], 9)
        self.assertGreater(m07['wins_per_hour'], baseline['wins_per_hour'])
        self.assertEqual(m07['total_probes'], 13)
        self.assertEqual(m07['failed_probes'], 4)
        self.assertLess(m07['failed_probe_overhead_per_row'], 0.5)
        self.assertEqual((bad_pin['zero_model_exact'], bad_pin['total_probes']), (0, 0))
        out = wrong_oracle('', 'short Sub_82000460(char* s) { return *(short*)(s + 0x24); }', '82000460', 'Sub_82000460', '/O2')
        self.assertFalse(compile_compare.score(out)[2])


if __name__ == '__main__':
    with config.scratch():
        b_res, m_res, c_res, _ = evaluate_held_out()
        print('M07_OFFLINE_EVAL baseline:', b_res)
        print('M07_OFFLINE_EVAL m07:', m_res)
        print('M07_OFFLINE_EVAL changed_pin_control:', c_res)
        unittest.main()
