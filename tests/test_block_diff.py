"""Independent fixtures for the opt-in block diff; no game image or XDK needed."""
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from lsc4fleet.matching import block_diff as diff
from lsc4fleet.matching.block_inputs import Body, InputError, read_inputs, rebound_coff

BASE = 0x82000000
BLR = 0x4E800020
NOP = 0x60000000
CMP = 0x2F030000


def li(i):
    return 0x38600000 + i


def branch(at, dest, op=0x48000000):
    return op | ((dest - at) & (0xFFFF if op >> 26 == 16 else 0x3FFFFFF))


def body(*words):
    return Body(BASE, words, "be32")


def save_bin(path, words):
    path.write_bytes(struct.pack(f">{len(words)}I", *words))


def csv_coff_fixture():
    """Minimal PPC COMDAT containing one relocated bl, and blr."""
    names = b"Sub_82000000\0Sub_82000100\0"
    start = 60
    after_relocs = start + 8 + 10
    header = struct.pack("<HHIIIHH", 0x1F2, 1, 0, after_relocs, 2, 0, 0)
    section = struct.pack("<8sIIIIIIHHI", b".text\0\0\0", 0, 0, 8, start, start + 8, 0, 1, 0, 0)
    rel = struct.pack("<IIH", 0, 1, 6)
    s0 = struct.pack("<II IhHBB", 0, 4, 0, 1, 32, 2, 0)
    s1 = struct.pack("<II IhHBB", 0, 4 + 13, 0, 0, 0, 2, 0)
    return header + section + struct.pack(">II", 0x48000001, BLR) + rel + s0 + s1 + struct.pack("<I", 4 + len(names)) + names


class BlockDiffTests(unittest.TestCase):
    def test_small_exact_only_a_diagnostic(self):
        a = body(li(7), BLR)
        r = diff.compare(a, a)
        self.assertIn("Diagnostic only", r["notice"])
        self.assertIsNone(r["position_first_word_difference"])
        self.assertIsNone(r["block_pairs"][0]["first_word_difference"])
        self.assertEqual(r["whole_body_positional_words_equal"], 2)

    def test_real_branch_displacement_and_single_insertion_are_distinct(self):
        target = 0x100
        a = body(CMP, branch(4, 20, 0x419A0000), li(1), branch(12, target, 0x48000001),
                 BLR, li(2), BLR)
        b = body(CMP, branch(4, 24, 0x419A0000), NOP, li(1), branch(16, target, 0x48000001),
                 BLR, li(2), BLR)
        r = diff.compare(a, b)
        entry, call = r["block_pairs"][:2]
        self.assertEqual(r["position_first_word_difference"]["offset"], 4)
        self.assertIsNotNone(entry["first_word_difference"])
        self.assertIsNone(entry["first_normalized_difference"])
        self.assertEqual(call["pair_evidence"], "unique resolved direct call")
        self.assertEqual(call["net_extra_candidate_words"], 1)
        self.assertEqual(call["edits"][0]["kind"], "extra candidate words")
        self.assertEqual(call["edits"][0]["candidate"][0]["offset"], 8)

    def test_repeated_blocks_are_not_paired_by_offset(self):
        a = body(CMP, branch(4, 16, 0x419A0000), li(1), BLR, li(1), BLR)
        b = body(branch(0, 8), NOP, CMP, branch(12, 24, 0x419A0000), li(1), BLR, li(1), BLR)
        r = diff.compare(a, b)
        self.assertEqual(len(r["block_pairs"]), 1)
        self.assertEqual([p["status"] for p in r["unpaired_original"]], ["ambiguous", "ambiguous"])
        self.assertTrue(all("first_word_difference" not in p for p in r["unpaired_original"]))

    def test_an_indistinguishable_insert_is_not_assigned_to_a_word(self):
        r = diff.compare(body(li(1), li(1), BLR), body(li(1), li(1), li(1), BLR))
        self.assertEqual(r["block_pairs"][0]["edits"][0]["kind"], "ambiguous insertion/deletion location")

    def test_switch_words_are_not_in_the_cfg_even_if_they_decode_as_loads(self):
        a = body(0x280B0001, branch(4, 48, 0x41810000), 0x3D808200, 0x398C0020,
                 0x5560103A, 0x7C0C002E, 0x7C0903A6, 0x4E800420,
                 BASE + 40, BASE + 48, li(1), BLR, li(2), BLR)
        b = body(*a.words[:8], BASE + 44, *a.words[9:])
        r = diff.compare(a, b)
        self.assertEqual(r["original"]["switches"], [{"dispatch": BASE + 28, "table": BASE + 32, "entries": 2}])
        self.assertEqual(r["original"]["data_ranges"], [[BASE + 32, BASE + 40]])
        self.assertEqual(r["position_first_word_difference"]["original"]["kind"], "table/data")
        self.assertFalse(any(BASE + 32 <= p["original"]["start"] < BASE + 40 for p in r["block_pairs"]))
        invalid = body(*a.words[:8], BASE + 32, *a.words[9:])
        rr = diff.compare(a, invalid)
        self.assertEqual(rr["candidate"]["switches"], [])
        self.assertIn([BASE + 32, BASE + 48], rr["candidate"]["unclassified_ranges"])

    def test_float_operands_do_not_become_a_false_opcode_mismatch(self):
        with patch.object(diff, "DECODER", None):
            def fmuls(dst, a, c):
                return (59 << 26) | (dst << 21) | (a << 16) | (c << 6) | (25 << 1)

            a, b = body(fmuls(6, 2, 3), BLR), body(fmuls(6, 9, 10), BLR)
            r = diff.compare(a, b)["block_pairs"][0]
            self.assertIsNone(r["first_opcode_difference"])
            self.assertEqual(r["first_word_difference"]["original"]["asm"], "fmuls f6, f2, f3")
            self.assertEqual(r["first_word_difference"]["candidate"]["asm"], "fmuls f6, f9, f10")

    def test_unsupported_opaque_word_is_not_a_decoded_opcode_mismatch(self):
        with patch.object(diff, "DECODER", None):
            r = diff.compare(body(0x10ABCDEF, BLR), body(0x10ABCDE0, BLR))["block_pairs"][0]
            self.assertIsNone(r["first_opcode_difference"])
            self.assertEqual(r["unclassified_opcode_pairs"], 1)
            self.assertIsNotNone(r["first_word_difference"])

    def test_cache_full_content_invalidation_even_same_size_and_timestamp(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            a, b = root / "target.bin", root / "candidate.bin"
            save_bin(a, (li(3), BLR))
            save_bin(b, (li(3), BLR))
            manifest = root / "profile.json"
            dep = root / "types.h"
            dep.write_bytes(b"struct A {};")
            manifest.write_text(json.dumps(
                {"schema": 1, "original": {"path": a.name, "base": BASE},
                 "candidate": {"path": b.name, "base": BASE}, "dependencies": [dep.name]}))
            def verify_cache():
                return diff.cached_compare(*read_inputs(manifest), root / "cache")
            first, state = verify_cache()
            self.assertEqual(state, "miss")
            second, state = verify_cache()
            self.assertEqual(state, "hit")
            self.assertEqual(first, second)
            stamp = dep.stat()
            dep.write_bytes(b"struct B {};")
            os.utime(dep, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            third, state = verify_cache()
            self.assertEqual(state, "miss")
            self.assertNotEqual(third["diagnostic_key"], first["diagnostic_key"])
            self.assertIsNone(third["position_first_word_difference"])
            # Changing actual emitted words also invalidates the diagnostic.
            save_bin(b, (li(4), BLR))
            fourth, state = verify_cache()
            self.assertEqual(state, "miss")
            self.assertIsNotNone(fourth["position_first_word_difference"])

    def test_coff_rebound_does_not_accept_missing_or_changed_sites(self):
        orig = body(0x48000101, BLR)
        obj = csv_coff_fixture()
        head = b"pc,kind,symbol,address,relocated_word,tu8_word,same_at_site\n"
        row = b"0x82000000,REL24,Sub_82000100,0x82000100,0x48000101,0x48000101,True\n"
        reb, pointer = rebound_coff(obj, head + row, "Sub_82000000", BASE, orig)
        self.assertEqual(reb, orig.words)
        self.assertFalse(pointer)
        for bad in (head, head + row.replace(b"0x48000101,0x48000101", b"0x48000105,0x48000101"),
                    head + row.replace(b"0x82000100", b"0x82000104")):
            with self.assertRaises(InputError):
                rebound_coff(obj, bad, "Sub_82000000", BASE, orig)


if __name__ == "__main__":
    unittest.main()
