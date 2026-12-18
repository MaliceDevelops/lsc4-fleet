"""Synthetic mapped image, immutable index and address-tagged declarations. No game content or network."""
import csv
import hashlib
import io
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lsc4fleet.core import config
from lsc4fleet.matching import beta_context as bc, beta_switch, harness

BASE = bc.BASE
CALLER, DEAD, TARGET, CALLEE, LEFT, RIGHT = [BASE+n for n in (0x1000, 0x1040, 0x1100, 0x1140, 0x1180, 0x11c0)]
BLR = 0x4e800020
SIZE = 24


def bl(pc, dst):
    return 0x48000001 | ((dst - pc) & 0x03fffffc)


def oid(data):
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def packet(img, a=TARGET, size=SIZE):
    lines = [f'Function 0x{a:08X}, {size} bytes ({size//4} instructions).', beta_switch.TITLE]
    for pc in range(a, a+size, 4):
        lines.append(f'{pc:08X}  {bc.word(img, pc):08x}  nop')  # notes use words, not the printed mnemonic
    return '\n'.join(lines) + '\n\nMatched examples:\n'


class Context(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.img = bytearray(0x2000)
        self.img[:2] = b'MZ'
        struct.pack_into('<I', self.img, 60, 0x40)
        self.img[0x40:0x44] = b'PE\0\0'
        struct.pack_into('<HH12xH', self.img, 0x44, 0x1f2, 3, 64)
        struct.pack_into('<I', self.img, 0x40+52, BASE)
        sections = [(b'.rdata', 0x200, 0x200, 0x40000040), (b'.pdata', 48, 0x500, 0x40000040),
                    (b'.text', 0x500, 0x1000, 0x60000020)]
        for i, (name, sz, off, flags) in enumerate(sections):
            h = 0x40+24+64+i*40
            struct.pack_into('<8sII20xI', self.img, h, name, sz, off, flags)
        seqs = {CALLER: (0x38600007, bl(CALLER+4, TARGET), BLR),
                DEAD: (BLR, bl(DEAD+4, TARGET), BLR),  # bl-shaped data after unconditional return isn't a caller
                TARGET: (0x81630000, 0x818b000c, 0x7d8903a6, 0x4e800421, bl(TARGET+16, CALLEE), BLR),
                CALLEE: (0x38630001, BLR), LEFT: (BLR,), RIGHT: (BLR,)}
        self.rows = []
        labels = {LEFT: 2, TARGET: 3, RIGHT: 4}
        for i, (a, words) in enumerate(seqs.items()):
            struct.pack_into('>%dI' % len(words), self.img, a-BASE, *words)
            struct.pack_into('>II', self.img, 0x500+8*i, a, len(words) << 8)
            self.rows.append((f'{a:08X}', 4*len(words), 'Example' if a in labels else '', labels.get(a, ''), 'checked'))
        struct.pack_into('>III', self.img, 0x240+8, LEFT, TARGET, RIGHT)
        self.path = self.tmp/'image'
        self.enterContext(patch.object(bc.runner, 'image', return_value=str(self.path)))
        self.enterContext(patch.object(config, 'STATE', str(self.tmp)))
        (self.tmp/'row-snapshots').mkdir()
        self.cpp = self.tmp/'repo'
        (self.cpp/'src').mkdir(parents=True)
        self.key = f'{CALLEE:08X}'
        self.manifest = f'address,symbol,flags\n{self.key},Sub_{self.key},/O2\n'.encode()
        self.src = f'// 0x{self.key}: example\nint Sub_{self.key}(int x)\n{{ return x; }}\n'.encode()
        self.rel = f'src/{self.key}.cpp'
        (self.cpp/'matches.csv').write_bytes(self.manifest)
        (self.cpp/self.rel).write_bytes(self.src)
        self.oids = {'matches.csv': oid(self.manifest), self.rel: oid(self.src)}
        self.enterContext(patch.object(bc, 'tree_oids', return_value=self.oids))
        self.addCleanup(bc.catalog.cache_clear)
        self.addCleanup(bc.symbols.cache_clear)
        self.addCleanup(bc.committed_symbols.cache_clear)

    def pin(self, rows=None):
        file = io.StringIO(newline='')
        writer = csv.writer(file)
        writer.writerow(('address', 'size', 'class', 'slot', 'status'))
        writer.writerows(self.rows if rows is None else rows)
        data = file.getvalue().encode()
        key = oid(data)
        (self.tmp/'row-snapshots'/key).write_bytes(data)
        return ['f'*40, key]

    def note(self, rows=None, img=None, txt=None, digest=None, matched=None):
        img = bytes(self.img if img is None else img)
        self.path.write_bytes(img)
        with patch.object(bc, 'TU8_SHA256', digest or hashlib.sha256(img).hexdigest()):
            return bc.format_context(str(self.cpp), f'{TARGET:08X}', SIZE,
                                     {self.key: '/O2'} if matched is None else matched, self.pin(rows),
                                     packet(img) if txt is None else txt)

    def test_independent_evidence_and_bounds(self):
        txt = self.note()
        for needle in ['index + retail table', 'Example slot 3', '2 nearby indexed slots', '.pdata + index',
                       f'caller {CALLER:08X}', 'li r3,7', 'Vtable-shaped; owner and destination unknown',
                       f'`int Sub_{self.key}(int x)`', self.oids[self.rel][:12], 'retail entry']:
            self.assertIn(needle, txt)
        self.assertNotIn(f'caller {DEAD:08X}', txt)
        self.assertLessEqual(len(txt.encode()), bc.MAX_CHARS)
        with patch.object(bc, 'MAX_CHARS', 300), patch.object(bc, 'MAX_FACTS', 2):
            short = self.note()
        self.assertTrue(short.endswith('.'))
        self.assertLessEqual(len(short.encode()), 300)
        self.assertLessEqual(len(short.splitlines()), 3)

    def test_reordered_duplicate_or_conflicting_slot_omitted(self):
        for off, words in [(0x240+8, (RIGHT, TARGET, LEFT)), (0x2a0+8, (LEFT, TARGET, RIGHT))]:
            changed = self.img.copy()
            struct.pack_into('>III', changed, off, *words)
            self.assertNotIn('index + retail table', self.note(img=changed))
        rows = [(*r[:2], 'Example', 3, r[4]) if r[0] == self.key else r for r in self.rows]
        self.assertNotIn('index + retail table', self.note(rows))

    def test_stale_image_index_span_source_and_bad_tag(self):
        self.assertEqual(self.note(digest='0'*64), '')
        self.assertEqual(self.note(txt=packet(self.img).replace('81630000', '81630004')), '')
        self.assertEqual(self.note(txt=packet(self.img).replace(f'{TARGET+4:08X}  ', f'{TARGET:08X}  ')), '')
        rows = [(a, sz+4 if a == f'{TARGET:08X}' else sz, cls, s, st) for a, sz, cls, s, st in self.rows]
        self.assertEqual(self.note(rows), '')
        self.assertEqual(self.note(self.rows + [self.rows[0]]), '')
        self.assertNotIn('matched source', self.note(matched={}))
        changed = self.src.replace(b'int x', b'char x')
        (self.cpp/self.rel).write_bytes(changed)
        self.assertNotIn('matched source', self.note())
        invalid = self.src.replace(b'// 0x', b'// 0xDEAD')
        (self.cpp/self.rel).write_bytes(invalid)
        self.oids[self.rel] = oid(invalid)
        self.assertNotIn('matched source', self.note())

    def test_replay_manifest_allows_unrelated_holds_but_not_changed_binding(self):
        with patch.object(bc, 'committed_symbols', return_value={self.key: (f'Sub_{self.key}', '/O2')}):
            (self.cpp/'matches.csv').write_bytes(self.manifest + b'8200FFE0,hold,/O2\n')
            self.assertIn('matched source', self.note())
            (self.cpp/'matches.csv').write_bytes(self.manifest.replace(b'/O2', b'/O1'))
            self.assertNotIn('matched source', self.note(matched={self.key: '/O1'}))

    def test_leaf_estimate_not_called_verified_and_clobbers_are_not_fields(self):
        changed = self.img.copy()
        struct.pack_into('>II', changed, 0x500+8*2, BASE+0x1200, 1 << 8)
        self.assertIn('index estimate only; no .pdata extent', self.note(img=changed))
        struct.pack_into('>II', changed, 0x500+8*2, TARGET-4, 8 << 8)
        self.assertEqual(self.note(img=changed), '')  # estimated leaf is actually inside another .pdata range
        for first in (0x38600000, 0x48000005, 0x4e800420, 0):
            self.assertEqual(bc.entry_fact(TARGET, [first, 0x81630004]), '')
        self.assertEqual(bc.dispatch_fact(TARGET, [0x81630000, 0x818b000c, 0x7d6903a6, 0x4e800421], {TARGET}), '')

    def test_profile_gate_and_validation_precede_optional_readers(self):
        row = ('-', f'{TARGET:08X}', SIZE, '')
        p = self.pin()
        with (patch.object(bc, 'format_context', return_value='sample') as notes,
              patch.object(beta_switch, 'format_switch_notes', return_value='switch') as switches,
              patch.object(harness, 'packet', return_value='base') as base,
              patch.dict(os.environ, {'LSC4_COMBINED_BETA': '0'})):
            self.assertEqual(harness.profile_packet('', row, {}, p, 'frontier'), ('base', '', 0))
            os.environ['LSC4_COMBINED_BETA'] = '1'
            self.assertEqual(harness.profile_packet('', row, {}, p, 'standard'), ('base', '', 0))
            with patch.object(harness.harness_feedback, 'cannot_match', return_value='skip'):
                self.assertEqual(harness.profile_packet('', row, {}, p, 'frontier'), ('base', 'skip', 0))
            base.side_effect = RuntimeError('Incomplete listing')
            with self.assertRaises(RuntimeError):
                harness.profile_packet('', row, {}, p, 'frontier')
            notes.assert_not_called()
            switches.assert_not_called()
            base.side_effect = None
            self.assertEqual(harness.profile_packet('', row, {}, p, 'frontier'), ('base\n\nsample\n\nswitch', '', 0))
            self.assertEqual(notes.call_args.args[-1], 'base')
            switches.assert_called_once_with('base')

    def test_dropdown_adds_context_without_env_or_rust_retrieval(self):
        row = ('-', f'{TARGET:08X}', SIZE, '')
        with (patch.dict(os.environ, {'LSC4_COMBINED_BETA': '0'}),
              patch.object(bc, 'format_context', return_value='beta evidence') as notes,
              patch.object(beta_switch, 'format_switch_notes', return_value=''),
              patch.object(harness.rust_context, 'note') as rust,
              patch.object(harness, 'packet', return_value='base') as packet):
            self.assertEqual(harness.profile_packet('', row, {}, self.pin(), 'combined-beta'),
                             ('base\n\nbeta evidence', '', 0))
            self.assertIs(packet.call_args.args[-1], True)
            self.assertEqual(harness.profile_packet('', row, {}, self.pin(), 'frontier'), ('base', '', 0))
            notes.assert_called_once()
            rust.assert_not_called()
            self.assertEqual(os.environ['LSC4_COMBINED_BETA'], '0')

    def test_standalone_reuses_only_the_single_pin_from_the_checked_listing(self):
        pin = self.pin()
        rows = packet(self.img).splitlines()[2:2+SIZE//4]
        with (patch.dict(os.environ, {'LSC4_COMBINED_BETA': '1'}),
              patch.object(harness.tools_hold, 'pin_rows', return_value=pin) as get,
              patch.object(harness.subprocess, 'run', return_value=SimpleNamespace(stdout='\n'.join(rows), returncode=0)),
              patch.object(harness.runner, 'image', side_effect=OSError),
              patch.object(bc, 'format_context', return_value='') as note):
            row = ('-', f'{TARGET:08X}', SIZE, '')
            harness.profile_packet('', row, {}, None, 'frontier')
            get.assert_called_once_with()
            self.assertEqual(note.call_args.args[-2], pin)


class SiblingBudget(unittest.TestCase):
    def test_probe_spends_one_round_and_compile_even_at_tight_or_zero_limit(self):
        row = ('1', '82001100', 24, '')
        for rounds, cap, probes, expected in [(1, 4, 1, 0), (4, 1, 1, 0), (2, 4, 1, 1), (1, 4, 0, 1), (0, 4, 0, 0)]:
            with self.subTest(rounds=rounds, cap=cap, probes=probes), tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp, 'worker', 'harness')
                d.mkdir(parents=True)
                args = SimpleNamespace(worker='worker', seed=True, seed_ab=False, row_pin=['x', 'y'],
                                       wt=tmp, rounds=rounds, passes=1)

                def seed(args, addr, seen, **kw):
                    self.assertTrue(harness.beta_verifier.enabled())
                    if probes:
                        self.assertEqual(kw['sibling_row'], (row[2], args.row_pin))
                        self.assertGreaterEqual(seen['sibling_budget'], probes)
                        seen.update(sibling_probes=probes, src={'probe': 'miss'})
                    if not rounds:
                        self.assertNotIn('sibling_row', kw)
                    return -1., None, None, None, ''

                def one(args, d, addr, msgs, usage, best, rnd, left, seen):
                    self.assertGreater(left, 0)
                    return best, False, 1, False

                with (patch.dict(os.environ, {'LSC4_COMBINED_BETA': '0'}), patch.object(harness, 'STATE_DIR', tmp),
                      patch.object(harness, 'BACKENDS', {'worker': {'harness_profile': 'combined-beta'}}),
                      patch.object(harness, 'cap', return_value=cap), patch.object(harness.seeds, 'seed', side_effect=seed),
                      patch.object(harness, 'profile_packet', return_value=('base', '', 0)),
                      patch.object(harness.tricks.Hints, 'before_reply', return_value=''),
                      patch.object(harness, 'one_round', side_effect=one) as model,
                      patch.object(harness.model_calls, 'log_event')):
                    result = harness.work_row(args, '', {}, row)
                    self.assertFalse(harness.beta_verifier.enabled())
                self.assertEqual(model.call_count, expected)
                self.assertEqual((result['runs'], result['sibling_probes'], result['seed_probes']),
                                 (expected, probes, probes))


if __name__ == '__main__':
    unittest.main()
