"""Full-function seed pilot: synthetic retail fixtures, no game content, network, or model required."""
import hashlib
import io
import os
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
from lsc4fleet.batches import tools_hold
from lsc4fleet.core import config, runner
from lsc4fleet.matching import beta_sibling_seed as b, compile_compare, seeds


D, T, X, Y, Z = (b.BASE + n for n in (0x300, 0x400, 0x540, 0x600, 0x700))
LI, RET = 0x38600001, b.BLR
fmt = lambda a: '%08X' % a
sub = lambda a: 'Sub_' + fmt(a)
PIN = ('1' * 40, '2' * 40)
SOURCE = ('// 0x%08X: donor-specific description\n'
          'extern "C" int %s(int);\n'
          'int %s(int x) {\n'
          '    /* %s untouched */ const char* marker = "%s";\n'
          '    int %s_suffix = %s(x); return %s(%s_suffix);\n'
          '}\n') % (D, sub(X), sub(D), sub(X), sub(X), sub(X), sub(X), sub(X), sub(X))


def branch(pc, dest, lk=True):
    return (18 << 26) | ((dest - pc) & 0x03fffffc) | int(lk)


def words(*seq):
    return struct.pack('>%dI' % len(seq), *seq)


def body(a, calls):
    return words(LI, *(branch(a+4+4*i, x) for i, x in enumerate(calls)), RET)


def image_fixture(entries, code):
    img = bytearray(2048)
    img[:2] = b'MZ'
    struct.pack_into('<I', img, 0x3c, 64)
    img[64:68] = b'PE\0\0'
    struct.pack_into('<H12xH', img, 70, 1, 0)
    struct.pack_into('<8sII', img, 88, b'.pdata', 8*len(entries), 128)
    for i, (a, size) in enumerate(entries):
        struct.pack_into('>II', img, 128+8*i, a, (size//4) << 8)
    for a, raw in code.items():
        img[a-b.BASE:a-b.BASE+len(raw)] = raw
    return bytes(img)


class Proof(unittest.TestCase):
    def test_pdata_unique_nonoverlap_and_image_bounds(self):
        self.assertEqual(b.pdata(image_fixture([(D, 16), (T, 20)], {})), {D: 16, T: 20})
        for entries in ([(D, 16), (D, 16)], [(D, 16), (D+4, 8)], [(D, 0)], [(b.BASE+2044, 8)]):
            with self.subTest(entries=entries):
                self.assertFalse(b.pdata(image_fixture(entries, {})))

    def test_calls_bijective_including_identities_and_negative_displacement(self):
        def check(left, right, starts=(X, Y, Z)):
            return b.substitutions(D, T, b.shape(D, body(D, left)), b.shape(T, body(T, right)), starts)
        self.assertEqual(check([X, X], [Y, Y]), {X: Y})
        self.assertEqual(check([X, Z], [Y, Z]), {X: Y})
        self.assertEqual(check([X, Y], [Z, X]), {X: Z, Y: X})
        self.assertIsNone(check([X, X], [Y, Z]))
        self.assertIsNone(check([X, Y], [Y, Y]))
        self.assertIsNone(check([X], [Y], [X]))
        self.assertIsNone(check([X], [X]))
        self.assertIsNone(check([T], [Y]))
        self.assertIsNone(check([X], [D]))
        self.assertEqual(b.shape(X, body(X, [D]))[1], (D,))

    def test_whole_extent_and_literal_or_edge_difference(self):
        # Same external RID displacement at different PCs is not evidence of equal *referents*.
        self.assertEqual(b.shape(D, body(D, [X]))[1], (X,))
        self.assertNotEqual(b.shape(T, body(D, [X]))[1], (X,))
        src = words(branch(D, X), 0x41820008, LI, RET)
        anchor = b.shape(D, src)
        for raw in (words(branch(T, Y), 0x41820004, LI, RET), words(branch(T, Y), 0x41820008, LI+1, RET),
                    words(branch(T, Y), 0x41820008, LI, RET, LI), words(branch(T, T+4), 0x41820008, LI, RET)):
            with self.subTest(raw=raw.hex()):
                self.assertFalse(b.substitutions(D, T, anchor, b.shape(T, raw), {X, Y}))
        for w in (0x4e800420, 0x4e800421, 0x48000003, 0x100, 0x4182ff00):
            self.assertIsNone(b.shape(D, words(branch(D, X), w, RET)))
        self.assertFalse(b.shape(D, b'\x48'))
        self.assertFalse(b.decoded(words(LI, 0x7c000002, RET), D))  # reserved XO under an otherwise ordinary major

    def test_external_tail_never_substituted_or_compared_as_relative(self):
        donor = b.shape(D, words(branch(D, X), branch(D+4, Z, False)))
        right = lambda dst: b.shape(T, words(branch(T, Y), branch(T+4, dst, False)))
        self.assertEqual(b.substitutions(D, T, donor, right(Z), {X, Y}), {X: Y})
        self.assertFalse(b.substitutions(D, T, donor, right(Z+T-D), {X, Y}))

    def test_lexical_renames_only_plain_declared_calls(self):
        edit = lambda s: b.rewrite(s, D, T, [X, X], {X: Y})
        src = edit(SOURCE)
        self.assertIn('int %s(int x)' % sub(T), src)
        self.assertIn('/* %s untouched */' % sub(X), src)
        self.assertIn('"%s";' % sub(X), src)
        self.assertIn('%s_suffix = %s(x); return %s(%s_suffix)' % (sub(X), sub(Y), sub(Y), sub(X)), src)
        self.assertTrue(src.startswith('// 0x%08X:' % T))
        for bad in (SOURCE.replace(sub(X)+'(x)', 'obj.'+sub(X)+'(x)'),
                    SOURCE.replace(sub(X)+'(x)', 'not_tagged(x)'),
                    SOURCE.replace(sub(X)+'(x)', '(&'+sub(X)+')(x)'),
                    SOURCE.replace('int x)', 'int '+sub(Y)+')'), SOURCE.replace('int x)', 'int '+sub(T)+')'),
                    SOURCE.replace('extern "C" int', '#define NOPE(x) x\nextern "C" int'),
                    SOURCE.replace('extern "C" ', 'void extra() {}\nextern "C" '),
                    SOURCE.replace('extern "C" int '+sub(X)+'(int);', ''),
                    SOURCE.replace(sub(X)+'(x)', 'x'), SOURCE.replace('/*', '/*unterminated\n').replace('*/',''),
                    SOURCE.replace('extern "C"', 'extern "C\\"'), SOURCE.replace('return ', '__asm; return ')):
            with self.subTest(bad=bad):
                self.assertIsNone(edit(bad))


class Eligibility(unittest.TestCase):
    def test_index_and_immutable_donor_provenance_and_all_rejection_paths(self):
        def exercise(*, size=16, donor_size=16, status='checked', other=False, approved=True,
                     hash_ok=True, source=SOURCE, published_target=False):
            sibling = D-64
            entries = [(D, donor_size), (T, 16)] + ([(sibling, 16)] if other else [])
            image = image_fixture(entries, {D: body(D,[X,X]), T: body(T,[Y,Y]), sibling: body(sibling,[X,X])})
            index = 'address,size,found_by,status\n' + '\n'.join(
                '%08X,%d,%s,%s' % (a, n, found, state) for a, n, found, state in (
                    (D, 16, 'pdata', status), (T, 16, 'pdata', 'checked'),
                    (X, 16, 'call', 'checked'), (Y, 16, 'call', 'checked'), (sibling, 16, 'pdata','checked')))
            published = [(D, sub(D) if approved else 'another_symbol', '/O1')]
            if other:
                published.append((sibling, sub(sibling), '/O2'))
            if published_target:
                published.append((T, sub(T), '/O2'))
            manifest = 'address,symbol,flags\n' + ''.join('%08X,%s,%s\n' % p for p in published)
            rev = 'a'*40
            def local_object(wt, *args):
                if args == ('rev-parse','--verify','refs/remotes/origin/main^{commit}'):
                    return rev.encode()
                if args == ('cat-file','blob',rev+':matches.csv'):
                    return manifest.encode()
                if args == ('cat-file','blob',rev+':src/%08X.cpp' % D):
                    return source.encode()
                self.fail('read unknown or target source: %r' % (args,))
            with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
                path = Path(tmp, 'image.bin')
                path.write_bytes(image)
                for fn in (b.snapshot, b.indexed, b.donors):
                    fn.cache_clear()
                stack.enter_context(patch.object(runner,'image',return_value=str(path)))
                stack.enter_context(patch.object(config,'IMAGE_SIZE',len(image)))
                sha = hashlib.sha256(image).hexdigest() if hash_ok else '0'*64
                stack.enter_context(patch.object(b,'TU8_SHA256',sha))
                stack.enter_context(patch.object(tools_hold,'batch_index',side_effect=lambda _: io.StringIO(index)))
                stack.enter_context(patch.object(b,'git',side_effect=local_object))
                return b.candidate(tmp,fmt(T),size,PIN)
        res = exercise()
        self.assertIsNotNone(res)
        self.assertEqual(res[1:], (sub(T), '/O1', fmt(D)))
        for args in (dict(size=12), dict(donor_size=12), dict(status='part of another'), dict(other=True),
                     dict(approved=False), dict(hash_ok=False), dict(published_target=True)):
            with self.subTest(args=args):
                self.assertIsNone(exercise(**args))
        self.assertIsNone(b.candidate('', fmt(T), 16, None))


class SeedGates(unittest.TestCase):
    def trial(self, verdict, *, env='1', seen=None, row=(16, PIN), prior=False, shared=False):
        c = compile_compare.Run('the comparator output')
        c.verdict = verdict
        s = {} if seen is None else seen
        sample = 'int %s(int x) { return x; }' % sub(T)
        args = SimpleNamespace(wt='', prior=dict(addr=fmt(T),src=sample,sym=sub(T),flags='/O2') if prior else None)
        shared_src = (sample,sub(T),'/O2',[]) if shared else ('','','',[])
        with (patch.dict(os.environ, LSC4_COMBINED_BETA=env), patch.object(seeds,'near_shared',return_value=shared_src),
              patch.object(seeds.glob,'glob',return_value=[]),
              patch.object(b,'candidate',return_value=(sample,sub(T),'/O1',fmt(D))) as lookup,
              patch.object(compile_compare,'compile_text',return_value=c) as compiler):
            best = seeds.seed(args,fmt(T),s,sibling_row=row)
            return best, s, lookup.call_count, compiler.call_count

    def test_default_standard_missing_or_no_remaining_budget_skips(self):
        for kwargs in (dict(env='0'), dict(env=''), dict(row=None), dict(seen={'sibling_budget':0}),
                       dict(seen={'sibling_probes':1})):
            self.assertEqual(self.trial((4,4,True),**kwargs)[2:],(0,0))
        self.assertEqual(self.trial((4,4,True), prior=True)[2:],(0,1))
        self.assertEqual(self.trial((4,4,True), shared=True)[2:],(0,1))

    def test_only_normal_compiler_run_verdict_and_exact_extent_can_win(self):
        for verdict, wanted in (((4,4,True),True), ((3,4,False),False), ((3,3,True),False), ((0,0,False),False)):
            best, seen, lookups, trials = self.trial(verdict)
            self.assertEqual((lookups,trials,seen['sibling_probes'],seen['sibling_donor']), (1,1,1,fmt(D)))
            self.assertIs(compile_compare.score(best[4])[2],wanted)
            if verdict==(3,4,False):
                self.assertIsNotNone(best[1])  # legal partial can be the best, never a match
        _, s, _, _ = self.trial((3,4,False))
        self.assertEqual(self.trial((4,4,True),seen=s)[2:],(0,0))


if __name__ == '__main__':
    unittest.main()
