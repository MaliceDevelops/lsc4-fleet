"""M01 offline regression tests: `symbol:` and `flags:` lines a model put inside its final C++ fence.

No model calls and no compiler: the replies are fixtures, and "valid build" means the recovered source equals the source
the fixture's author intended (the offline stand-in for a compile). Run: python -I tests/test_metadata_recovery.py
"""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
from lsc4fleet.matching import compile_compare, harness, model_calls

BODY = 'int Sub_1(int a) {\n  return a + 1;\n}\n'
LABEL = 'int Sub_1(int a) {\n  if (a) goto done;\n  a++;\ndone:\n  return a;\n}\n'
DIGITS = "int Sub_1(int a) {\n  int x = 1'000;\n  return a + x;\n}\n"
CHARS = "int Sub_1(int a) {\n  char c = '\\'';\n  return a + c;\n}\n"

# (name, reply, intended source, intended symbol, intended flags, expected status)
# intended source None: the reply must be rejected (ambiguous) or left as it is (plain) with the metadata still in it.
FIXTURES = [
    ('symbol and flags at the end of the fence', '```cpp\n' + BODY + 'symbol: Sub_1\nflags: /O1\n```', BODY, 'Sub_1', '/O1', 'recovered'),
    ('symbol only, flags default', '```cpp\n' + BODY + 'symbol: Sub_1\n```', BODY, 'Sub_1', '/O2', 'recovered'),
    ('backticked names', '```cpp\n' + BODY + 'symbol: `Sub_1`\n```', BODY, 'Sub_1', '/O2', 'recovered'),
    ('decorated vcall thunk', '```cpp\n' + BODY + 'symbol: ??_9C@@$BIM@AA\nflags: /O2\n```', BODY, '??_9C@@$BIM@AA', '/O2', 'recovered'),
    ('blank lines and the two lines in either order', '```cpp\n' + BODY + '\nflags: /O1\n\nsymbol: Sub_1\n\n```', BODY + '\n', 'Sub_1', '/O1', 'recovered'),
    ('same symbol outside and inside', 'Symbol: no.\nsymbol: Sub_1\n```cpp\n' + BODY + 'symbol: Sub_1\n```', BODY, 'Sub_1', '/O2', 'recovered'),
    ('flags outside, symbol inside', 'flags: /O1\n```cpp\n' + BODY + 'symbol: Sub_1\n```', BODY, 'Sub_1', '/O1', 'recovered'),
    ('digit separator before the metadata', '```cpp\n' + DIGITS + 'symbol: Sub_1\n```', DIGITS, 'Sub_1', '/O2', 'recovered'),
    ('escaped quote before the metadata', '```cpp\n' + CHARS + 'symbol: Sub_1\n```', CHARS, 'Sub_1', '/O2', 'recovered'),
    ('labels in the code stay', '```cpp\n' + LABEL + 'symbol: Sub_1\n```', LABEL, 'Sub_1', '/O2', 'recovered'),
    ('symbol outside disagrees', 'symbol: Sub_2\n```cpp\n' + BODY + 'symbol: Sub_1\n```', None, None, '/O2', 'ambiguous'),
    ('flags outside disagree', 'flags: /O2\n```cpp\n' + BODY + 'symbol: Sub_1\nflags: /O1\n```', None, None, '/O2', 'ambiguous'),
    ('conflicting outside flags', 'flags: /O1\nflags: /O2\n```cpp\n' + BODY + 'symbol: Sub_1\n```', None, None, '/O2', 'ambiguous'),
    ('repeated outside symbol', 'symbol: Sub_1\nsymbol: Sub_1\n```cpp\n' + BODY + 'symbol: Sub_1\n```', None, None, '/O2', 'ambiguous'),
    ('two symbol lines', '```cpp\n' + BODY + 'symbol: Sub_1\nsymbol: Sub_1\n```', None, None, '/O2', 'ambiguous'),
    ('two flags lines', '```cpp\n' + BODY + 'symbol: Sub_1\nflags: /O1\nflags: /O2\n```', None, None, '/O2', 'ambiguous'),
    ('no code left', '```cpp\nsymbol: Sub_1\n```', None, None, '/O2', 'ambiguous'),
    ('block comment that closes before the end', '```cpp\n/* notes\nsymbol: Sub_9\n*/\n' + BODY + '```',
     '/* notes\nsymbol: Sub_9\n*/\n' + BODY, 'Sub_9', '/O2', 'plain'),
    ('unterminated block comment', '```cpp\n' + BODY + '/* notes\nsymbol: Sub_9\n```', None, None, None, 'plain'),
    ('raw string that closes after the line', '```cpp\nconst char *s = R"(\nsymbol: Sub_9\n)";\n' + BODY + '```',
     'const char *s = R"(\nsymbol: Sub_9\n)";\n' + BODY, 'Sub_9', '/O2', 'plain'),
    ('unterminated raw string', '```cpp\nconst char *s = R"(\nsymbol: Sub_9\n```', None, None, None, 'plain'),
    ('spliced line at the end', '```cpp\n' + BODY + '#define X \\\nsymbol: Sub_9\n```', None, None, None, 'plain'),
    ('a line that is only the label', '```cpp\n' + BODY + 'symbol:\n```', None, None, None, 'plain'),
    ('valid reply with metadata outside the fence', 'symbol: Sub_1\nflags: /O1\n```cpp\n' + BODY + '```', BODY, 'Sub_1', '/O1', 'plain'),
    ('valid reply, nothing to recover', '```cpp\n' + BODY + '```\nsymbol: Sub_1', BODY, 'Sub_1', '/O2', 'plain'),
    ('variant block with its own metadata', '```variant\nsymbol: Sub_7\n```\n```cpp\n' + BODY + 'symbol: Sub_1\n```', BODY, 'Sub_1', '/O2', 'recovered'),
    ('no code block', 'symbol: Sub_1', None, 'Sub_1', '/O2', 'plain'),
]


def replay(recovery):
    """Run every fixture offline and count the three things M01 measures."""
    counts = {'recovered valid builds': 0, 'unchanged valid replies': 0, 'ambiguous rejects': 0, 'mismatches': []}
    with patch.dict(os.environ, {'LSC4_RECOVER_METADATA': '1' if recovery else '0'}):
        for name, reply, src, sym, flags, status in FIXTURES:
            got = harness.recover_reply(reply)
            if got[3] != status or (status != 'plain' and got[:3] != (src, sym, flags)):
                counts['mismatches'].append(name)
            if got[3] == 'recovered' and got[0] == src:
                counts['recovered valid builds'] += 1
            if got[3] == 'ambiguous':
                counts['ambiguous rejects'] += 1
            if got[3] == 'plain' and src is not None and got[0] == src and got[1] == sym and got[2] == flags:
                counts['unchanged valid replies'] += 1
    return counts


class Tests(unittest.TestCase):
    def test_fixtures(self):
        self.assertEqual(replay(True)['mismatches'], [])

    def test_counts(self):
        counts = replay(True)
        self.assertEqual(counts['recovered valid builds'], 11)
        self.assertEqual(counts['ambiguous rejects'], 7)
        self.assertEqual(counts['unchanged valid replies'], 4)

    def test_zero_changes_to_valid_source(self):
        # with the setting on, every reply that has no metadata inside its fence reads exactly as it does with it off
        for name, reply, *_ in FIXTURES:
            with patch.dict(os.environ, {'LSC4_RECOVER_METADATA': '0'}):
                off = harness.recover_reply(reply)[:3]
            with patch.dict(os.environ, {'LSC4_RECOVER_METADATA': '1'}):
                on = harness.recover_reply(reply)
            if on[3] == 'plain':
                self.assertEqual(on[:3], off, name)

    def test_switch_off_reads_as_before(self):
        reply = '```cpp\n' + BODY + 'symbol: Sub_1\nflags: /O1\n```'
        with patch.dict(os.environ, {'LSC4_RECOVER_METADATA': '0'}):
            self.assertEqual(harness.recover_reply(reply), (BODY + 'symbol: Sub_1\nflags: /O1\n', 'Sub_1', '/O1', 'plain'))
            self.assertEqual(harness.parse_reply(reply), (BODY + 'symbol: Sub_1\nflags: /O1\n', 'Sub_1', '/O1'))

    def test_parse_reply_rejects_ambiguous(self):
        with patch.dict(os.environ, {'LSC4_RECOVER_METADATA': '1'}):
            self.assertEqual(harness.parse_reply('```cpp\n' + BODY + 'symbol: Sub_1\nflags: /O1\nflags: /O2\n```'),
                             (None, None, '/O2'))

    def test_one_round_compiles_the_recovered_source(self):
        # loop one (harness.one_round): the recovered source is what goes to the compiler, with the recovered symbol and flags
        reply = '```cpp\n' + BODY + 'symbol: Sub_1\nflags: /O1\n```'
        args = SimpleNamespace(worker='fixture', wt='unused')
        seen_compiles = []

        def fake_compile(wt, src, addr, sym, flags):
            seen_compiles.append((src, sym, flags))
            return 'fixture'

        with patch.dict(os.environ, {'LSC4_RECOVER_METADATA': '1'}), \
                patch.object(model_calls, 'ask', return_value=reply), patch.object(model_calls, 'log_event'), \
                patch.object(compile_compare, 'team_refused', return_value=None), \
                patch.object(compile_compare, 'compile_text', side_effect=fake_compile), \
                patch.object(compile_compare, 'score', return_value=(0, False, False)), \
                patch.object(compile_compare, 'rank', return_value=0), \
                patch.object(compile_compare, 'feedback', return_value='note'):
            harness.one_round(args, str(Path(__file__).parent), '82312750', [{'role': 'user', 'content': 'p'}], [0, 0],
                              (0, '', '', '', ''), 1, 4, seen={})
        self.assertEqual(seen_compiles, [(BODY, 'Sub_1', '/O1')])


if __name__ == '__main__':
    unittest.main()
