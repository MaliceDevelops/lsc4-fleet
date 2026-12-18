"""A switch's jump table in match.py's listing: ours is empty words the linker fills in, the game's are addresses that the
listing shows as instructions. They are no difference for the model to fix, unless match.py says an entry is wrong."""
import unittest

from lsc4fleet.matching import compile_compare as cc

BASE = 0x82151D08
LOAD = 'lwz r16, 0x%x(r21)'   # the word 0x8215xxxx, read as an instruction


def listing(mine, theirs, marked=()):
    """match.py's rows. marked: {index: reason}."""
    rows = []
    for i in range(max(len(mine), len(theirs))):
        a, b = (x[i] if i < len(x) else '' for x in (mine, theirs))
        why = dict(marked).get(i)
        rows.append('%s %08x  %-36s | %s%s' % ('  ' if why is None else '**', BASE + 4*i, a, b, '   <- ' + why if why else ''))
    return '\n'.join(rows)


GAME = ['mtctr r0', 'bctr', LOAD % 0x1d18, LOAD % 0x1d1c, 'li r3, 1', 'blr']
OURS = ['mtctr r0', 'bctr', cc.EMPTY, cc.EMPTY, 'li r3, 1', 'blr']


class JumpTables(unittest.TestCase):
    def test_right_entries_are_no_difference(self):
        self.assertEqual(cc.aligned(listing(OURS, GAME)), (6, 6, []))

    def test_an_entry_match_py_marks_is_the_only_difference(self):
        eq, of, lines = cc.aligned(listing(OURS, GAME, {3: 'jumps to 82151D18; the original jumps to 82151D1C'}))
        self.assertEqual((eq, of, len(lines)), (5, 6, 1))
        self.assertIn('+0xC', lines[0])

    def test_a_table_still_lines_up_after_an_extra_instruction(self):
        ours = ['nop', *OURS]
        marks = {i: '' for i in range(7)}
        eq, of, lines = cc.aligned(listing(ours, GAME, marks))
        self.assertEqual((eq, of), (6, 7))
        self.assertEqual(lines, ['+0x0: extra in yours: `nop`'])

    def test_a_real_load_is_still_compared(self):
        game = ['li r3, 1', LOAD % 0x1d0c, 'blr']
        for ours in (['li r3, 1', LOAD % 0x1d08, 'blr'], ['li r3, 1', 'nop', 'blr']):
            eq, of, lines = cc.aligned(listing(ours, game, {1: ''}))
            self.assertEqual((eq, of, len(lines)), (2, 3, 1))

    def test_an_address_outside_the_function_is_no_table(self):
        game = [*GAME[:2], LOAD % 0x7000, *GAME[3:]]
        self.assertEqual(cc.aligned(listing(OURS, game, {2: ''}))[0], 5)


if __name__ == '__main__':
    unittest.main()
