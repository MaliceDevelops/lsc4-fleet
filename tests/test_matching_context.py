"""Offline tests for complete listings and matched examples. Uses synthetic instructions and a tiny index."""
import contextlib
import io
import runpy
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lsc4fleet.batches import tools_hold
from lsc4fleet.core import config
from lsc4fleet.matching import harness, harness_feedback, siblings


class Listings(unittest.TestCase):
    def gx(self, size, pdata=0, words=(), decoder=b'def decode(w): return None'):
        with tempfile.TemporaryDirectory() as tmp:
            image = bytearray(4096)
            struct.pack_into('<I', image, 0x3c, 64)
            if pdata:
                struct.pack_into('<H', image, 70, 1)
                struct.pack_into('<8sII', image, 88, b'.pdata', 8, 192)
                struct.pack_into('>II', image, 192, 0x82000100, pdata // 4 << 8)
            struct.pack_into('>I', image, 256, 0x48000021)
            for k, word in enumerate(words):   # the words after that first one, at 0x82000104 on
                struct.pack_into('>I', image, 260 + 4 * k, word)
            Path(tmp, 'test.bin').write_bytes(image)
            Path(tmp, 'matches.csv').write_text('address,symbol,flags\n')
            rows = 'address,name,system\n82000120,external,example\n'
            output = io.StringIO()
            argv = ['gx.py', '82000100', '--no-ghidra', '--size', str(size), '--row-pin', 'decoder', 'index']
            with (patch.object(sys, 'argv', argv), patch.object(sys, 'path', sys.path.copy()),
                  patch.object(config, 'CPP_CLONE', tmp),
                  patch.object(config, 'load', return_value={'image': str(Path(tmp, 'test.bin'))}),
                  patch.object(tools_hold, 'pinned_bytes', return_value=decoder),
                  patch.object(tools_hold, 'batch_index', return_value=io.StringIO(rows)),
                  contextlib.redirect_stdout(output)):
                runpy.run_path(str(ROOT / 'scripts/gx.py'))
            return output.getvalue().splitlines()[1:]

    def test_leaf_size_controls_tail_and_external_call(self):
        lines = self.gx(1740)
        self.assertEqual(len(lines), 435)
        self.assertTrue(lines[-1].startswith('820007C8 '))
        self.assertNotIn('external', lines[0])
        self.assertIn('external', self.gx(16)[0])
        self.assertEqual(len(self.gx(16, pdata=32)), 8)

    def test_vmx128_words_read_before_capstone(self):
        # capstone reads these two VMX128 words as POWER8/9 instructions the console doesn't have: vcmpequd, maddhd
        decoder = (b"def decode(w):\n"
                   b"    return {0x100000c7: 'lvx128 v32, r0, r0', 0x10000030: 'vsldoi128 v0, v32, v0, 0'}.get(w)\n")
        lines = self.gx(16, words=(0x100000c7, 0x10000030, 0x60000000), decoder=decoder)
        self.assertIn('lvx128 v32, r0, r0', lines[1])
        self.assertNotIn('vcmpequd', lines[1])
        self.assertIn('vsldoi128 v0, v32, v0, 0', lines[2])
        self.assertNotIn('maddhd', lines[2])
        self.assertIn('nop', lines[3])   # a word the decoder doesn't read is still capstone's

    def test_invalid_range(self):
        for size in (-4, 0, 5, 4096):
            with self.subTest(size=size), self.assertRaises(SystemExit):
                self.gx(size)

    def test_packet_rejects_short_gapped_or_failed_listing(self):
        one = '82000000  60000000  nop\n'
        two = one + '82000004  60000000  nop\n'
        for stdout, rc in ((one, 0), (one + one, 0), (two, 1), (two + one, 0)):
            run = SimpleNamespace(returncode=rc, stdout=stdout)
            with patch.object(harness.subprocess, 'run', return_value=run), self.assertRaises(RuntimeError):
                harness.packet('', 1, '82000000', 8, '', {}, ['decoder', 'index'])
        with (patch.object(harness.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout=two)) as run,
              patch.object(harness.runner, 'image', side_effect=OSError)):
            text = harness.packet('', 1, '82000000', 8, '', {}, ['decoder', 'index'])
            self.assertIn('2 instructions', text)
            self.assertEqual(run.call_args.args[0][-5:], ['--size', '8', '--row-pin', 'decoder', 'index'])


def listing(raw):
    return ['%08X %08x nop' % (0x82002000 + 4*i, w) for i, (w,) in enumerate(struct.iter_unpack('>I', raw))]


class SiblingTests(unittest.TestCase):
    def test_normalization_preserves_registers_local_branches_and_link(self):
        def key(word):
            return siblings.normalized(struct.pack('>II', word, 0x60000000))
        self.assertEqual(key(0x80630004), key(0x80630008))
        self.assertNotEqual(key(0x80630004), key(0x80830004))
        self.assertEqual(key(0x48000101), key(0x4bfffffd))
        self.assertNotEqual(key(0x48000101), key(0x48000100))
        self.assertNotEqual(key(0x48000005), key(0x48000101))

    def test_pinned_index_reuse_membership_and_unaligned_block(self):
        self.addCleanup(siblings.index.cache_clear)
        with tempfile.TemporaryDirectory() as tmp:
            # 32 matching instructions offset by different amounts on the two sides.
            body = b''.join(struct.pack('>I', 0x60000000 + i) for i in range(30))
            example = b'\0'*12 + body + struct.pack('>II', 0x80630004, 0x48000101) + b'\0'*8
            target = b'\xff'*8 + body + struct.pack('>II', 0x80630008, 0x48000201)
            path = Path(tmp, 'image')
            path.write_bytes(example)
            rows = 'address,size,status\n82000000,%s,checked\n' % len(example)
            matched = {'82000000': '/O2'}
            with (path.open('rb') as image,
                  patch.object(tools_hold, 'batch_index', side_effect=[io.StringIO(rows), io.StringIO('')]) as load):
                def find(matches, raw=target, oid='a'):
                    return siblings.find(image, ['decoder', oid], matches, '82002000', listing(raw))
                self.assertIsNone(find({'82002000': '/O2'}))
                key, note = find(matched)
                self.assertEqual(key, '82000000')
                self.assertIn('32 similar instructions at example +0xC / target +0x8', note)
                self.assertIn('0x4 -> 0x8', note)
                self.assertIn('0x82000188 -> 0x82002284', note)
                self.assertIsNone(find(matched, target[:-4]))
                self.assertEqual(load.call_count, 1)
                self.assertIsNone(find(matched, oid='b'))
                self.assertEqual(load.call_count, 2)

    def test_prompt_limits_and_missing_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp, 'src')
            src.mkdir()
            matched = {'%08X' % (0x82000000 + 4*i): '/O2' for i in range(1, 25)}
            for addr in matched:
                (src / (addr + '.cpp')).write_text('void Sub_%s() {}' % addr)
            key = '82000060'
            for frontier in (False, True):
                def prompt(sibling):
                    return harness_feedback.examples(tmp, matched, '82000000', list(matched), [], None,
                                                     frontier, sibling)
                text = prompt((key, 'long run'))
                self.assertIn('long run', text)
                self.assertEqual(text.count('src/' + key), 1)
                self.assertIn('direct callee', text)
                self.assertLessEqual(text.count('--- src/'), 6 if frontier else 2)
                self.assertEqual(prompt(('82000100', 'missing')), prompt(None))


if __name__ == '__main__':
    unittest.main()
