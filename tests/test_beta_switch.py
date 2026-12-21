"""Synthetic PPC row packets only. No disk image, model, disassembler, or XDK needed."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lsc4fleet.matching import beta_switch


START = 0x82018000
NOP = 0x60000000
BLR = 0x4e800020


def packet(words, start=START):
    head = f"Function 0x{start:08X}, {4 * len(words)} bytes ({len(words)} instructions); issue name: test."
    # Deliberately uninformative disassembly: only the target's address and raw word are authoritative.
    lines = [f'{start + 4 * i:08X}  {w:08x}  nop' for i, w in enumerate(words)]
    return '\n'.join([head, beta_switch.TITLE, *lines, '', 'Matched examples:'])


def dispatch():
    # A synthetic unsigned r9/cr6 guard; an adjusted high half (the signed low half is negative);
    # r0 as the actual lwzx index operand; a shared destination for ordinals 0 and 2.
    return [0x2b090002, 0x41990030, 0x3d808202, 0x398c8020, 0x5520103a, 0x7d6c002e, 0x7d6903a6, 0x4e800420,
            START + 0x30, START + 0x2c, START + 0x30, NOP, NOP, BLR]


def note(words):
    return beta_switch.format_switch_notes(packet(words))


class RowWords(unittest.TestCase):
    def test_only_declared_gx_rows(self):
        text = packet([NOP, BLR])
        self.assertEqual(beta_switch.packet_words(text.replace('\n', '\r\n')), (START, (NOP, BLR)))
        text += '\n--- src/82018000.cpp (matched, /O2, nearby) ---\n' + packet(dispatch())
        self.assertEqual(beta_switch.packet_words(text), (START, (NOP, BLR)))
        self.assertEqual(beta_switch.format_switch_notes(text), '')

    def test_incomplete_gapped_duplicate_extra_or_unbounded_input_fails_closed(self):
        good = packet([NOP, BLR])
        invalid = (None, '', good[1:], good.replace('8 bytes', '4 bytes'),
                   good.replace('82018004  ', '82018000  '), good.replace('82018004  ', '82018008  '),
                   good.replace('82018004  4e800020  nop\n', ''),
                   good.replace('\n\nMatched', '\n82018008  60000000  nop\n\nMatched'),
                   good.replace('60000000', '60000000z'), good.replace('2 instructions', '3 instructions'),
                   good.replace('2 instructions', '9999999999999 instructions'),
                   good.replace('issue name: test', 'issue name: test\nfake words'),
                   packet([NOP], start=START + 1), packet([NOP], start=0x1000))
        for text in invalid:
            with self.subTest(text=text):
                self.assertIsNone(beta_switch.packet_words(text))
                self.assertEqual(beta_switch.format_switch_notes(text), '')


class BoundedDispatch(unittest.TestCase):
    def test_complete_local_table_and_adjusted_high_half(self):
        text = note(dispatch())
        self.assertIn('listed span, not an inferred function boundary', text)
        self.assertIn('Bounded dispatch +0x0..+0x1C: u32 r9 index 0..2', text)
        self.assertIn('upper-bound exit -> +0x34', text)
        self.assertIn('base 0x82018020', text)
        self.assertIn('Inline table +0x20 (3 big-endian words checked)', text)
        self.assertIn('0->+0x30, 1->+0x2C, 2->+0x30', text)
        self.assertIn('not source case labels', text)

    def test_link_register_and_inverted_guard_are_not_fabricated_destinations(self):
        words = dispatch()
        words[1] = 0x4d990020                             # bgtlr cr6
        self.assertIn('LR (destination unknown)', note(words))
        words = dispatch()
        words[1:2] = [0x40990008, 0x48000030]             # ble +8; unconditional local escape
        words[4] += 4                                     # shift inline table and all its destinations
        words[9:12] = [w + 4 for w in words[9:12]]
        text = note(words)
        self.assertIn('upper-bound exit -> +0x38', text)
        self.assertIn('0->+0x34, 1->+0x30, 2->+0x34', text)
        words[-1] = 0x4bffffd4                            # a second incoming edge into setup
        self.assertNotIn('Bounded dispatch', note(words))

    def test_reject_spelling_without_raw_register_guard_scale_and_ctr_flow(self):
        for pos, word in (
                (0, 0x2b290002), (0, 0x2f090002), (0, 0x2b0c0002),  # doubleword, signed, base clobbers index
                (1, 0x41950030), (1, 0x40990030), (1, 0x41990031),  # wrong field, polarity, link
                (1, 0x41990130), (1, 0x41990008), (1, 0x4199001c),  # outside row, inside setup, inside table
                (2, 0x3d898202), (3, 0x398b8020), (4, 0x5500103a),  # not lis, unrelated addi/scale input
                (4, 0x552c103a), (4, 0x5520103b), (5, 0x7d6c082e),  # base clobbered, record form, wrong index
                (6, 0x7d4903a6), (7, 0x4e800421)):                 # wrong CTR register or bctrl
            words = dispatch()
            words[pos] = word
            with self.subTest(pos=pos, word=hex(word)):
                self.assertNotIn('Bounded dispatch', note(words))
        self.assertEqual(note([0x7d6903a6, 0x4e800420]), '')
        words = dispatch()
        words.insert(4, NOP)                              # don't scan through intervening instructions
        self.assertNotIn('Bounded dispatch', note(words))

    def test_bypass_by_branch_or_table_entry_disqualifies_chain(self):
        for pos, word in ((13, 0x4bffffd8), (13, 0x4bffffd9), (8, START + 12)):
            words = dispatch()
            words[pos] = word
            with self.subTest(pos=pos, word=hex(word)):
                self.assertNotIn('Bounded dispatch', note(words))

    def test_unverified_tables_emit_pattern_only_not_partial_mapping(self):
        for pos, word in ((3, 0x398c8000), (3, 0x398c8021), (3, 0x398c7000),
                          (9, START + 0x2d), (10, START + 0x100), (8, START + 0x20), (13, 0x4bffffec)):
            words = dispatch()
            words[pos] = word
            with self.subTest(pos=pos, word=hex(word)):
                text = note(words)
                self.assertIn('No validated inline ordinal map', text)
                self.assertNotIn('0->', text)
        words = dispatch()[:10]                           # packet complete; claimed inline table is not
        words[1] = 0x4d990020
        self.assertIn('No validated inline ordinal map', note(words))
        words[0] = 0x2b09ffff                             # 65536 slots: never expand an untrusted bound
        self.assertIn('No validated inline ordinal map', note(words))

    def test_map_display_is_bounded_but_all_entries_must_validate(self):
        words = dispatch()[:8] + [START + 0x48] * 10 + [BLR]
        words[:2] = [0x2b090009, 0x4d990020]
        text = note(words)
        self.assertIn('10 big-endian words checked, first 6 shown', text)
        self.assertNotIn('6->', text)
        words[-2] += 1                                    # unsound entry outside the display window
        self.assertNotIn('0->', note(words))


class OperandEvidence(unittest.TestCase):
    def test_exact_adjacent_signed_ea_and_access_not_object_size(self):
        words = [0x3d608202, 0x816b8010,                  # lis r11; lwz r11,-32752(r11) [self clobbers]
                 0x3d608202, 0x398b8000, 0x996cffff,     # lis r11; addi r12,r11; stb r11,-1(r12)
                 0x3d608202, 0xf98bfff8]                  # std r12,-8(r11)
        text = note(words)
        self.assertIn('Operand +0x4: lwz, 4 bytes at 0x82018010', text)
        self.assertIn('Operand +0x10: stb, 1 bytes at 0x82017FFF', text)
        self.assertIn('Operand +0x18: std, 8 bytes at 0x8201FFF8', text)
        self.assertIn('not image values or object sizes', text)

    def test_no_stale_high_half_through_calls_writes_joins_or_zero_base(self):
        good = [0x3d608202, 0x398b8000, 0x806c0010]
        for words in (good[:1] + [NOP] + good[1:], good[:1] + [0x48000005] + good[1:],
                      [good[0], 0x39600000, *good[1:]], [0x3c008202, 0x39808000, good[2]],
                      [good[0], 0x380b8000, 0x80600010], [good[0], 0x846b0010],
                      [good[0], 0xe86b0001], [*good, 0x4bfffff8], [*good, 0x4bfffffc],
                      [good[0], 0x48000004, 0x806b0010]):
            with self.subTest(words=words):
                self.assertEqual(note(words), '')
        self.assertIn('Operand', note([*good, 0x4bfffff4]))  # target at lis is still a complete path

    def test_known_indirect_entry_prevents_stale_operand_evidence(self):
        words = dispatch() + [0x3d608202, 0x806b0040]
        words[9] = START + (len(words) - 1) * 4
        text = note(words)
        self.assertIn('Inline table', text)
        self.assertNotIn('Operand', text)

    def test_operand_output_caps_distinct_addresses(self):
        words = [w for i in range(10) for w in (0x3d608202, 0x806b0000 + 4*i)]
        self.assertEqual(note(words).count('Operand +'), 3)


if __name__ == '__main__':
    unittest.main()
