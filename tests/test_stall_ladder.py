"""Combined beta's stall steps (stall_ladder.py) and the search loop's use of them. Run python -I tests/test_stall_ladder.py.
No settings, model, compiler or Docker."""
import os, re, subprocess, tempfile, types, unittest
from unittest.mock import patch

from tests import test_search as stock
from lsc4fleet.batches import tools_hold
from lsc4fleet.matching import search, stall_ladder
from lsc4fleet.matching.stall_ladder import Ladder, residual, sections, study_note, tried

STUDY = '''# Register allocation study

## Summary table
a table

## The patterns, one by one

### A. Operand order inside one instruction (77 small pairs)
Swap the operands in the source.

### C. Two scratch registers swapped (27 small)
Declare the other local first.

### E. A load scheduled early or late (16 small)
Read the field into a local before the call.

### I. Mixed (74 small)
Fix the order first.

## Cross-cutting findings
Types and signedness matter.

## Rewrite bucket (421 pairs)
Restructure the function.

## What never worked (in this data)
Barriers.

## Suggested order of attack for an agent
1. Operand order.

## Addendum (12-18): techniques
### One instruction's operands swapped
Write `b + a`.

### Stack frame and types
A wider local.

## Optional: when to switch to a deeper reasoning mode (and back)
Not shown on a stall.
'''


def out(mine, game):
    return stock.compiled(stock.listing(mine, game))


class Residual(unittest.TestCase):
    GAME = ['lwz r11, 4(r3)', 'add r10, r11, r9', 'stw r10, 8(r3)', 'blr']

    def test_kinds(self):
        g = self.GAME
        self.assertEqual(residual(out(['lwz r10, 4(r3)', 'add r11, r10, r9', 'stw r11, 8(r3)', 'blr'], g)), 'registers')
        self.assertEqual(residual(out(['add r10, r11, r9', 'lwz r11, 4(r3)', 'stw r10, 8(r3)', 'blr'], g)), 'order')
        self.assertEqual(residual(out(['add r9, r11, r10', 'lwz r11, 4(r3)', 'stw r9, 8(r3)', 'blr'], g)), 'mixed')
        self.assertEqual(residual(out(['lwz r11, 4(r3)', 'sub r10, r11, r9', 'stw r10, 8(r3)', 'blr'], g)), 'other')
        self.assertEqual(residual(out(['lwz r11, 4(r3)', 'stw r11, 8(r3)', 'blr'], g)), 'other')   # one missing
        self.assertEqual(residual(out(g, g)), '')   # EXACT
        self.assertEqual(residual(stock.compiled('x.cpp(1) : error C2065: oops')), '')   # no listing


class Study(unittest.TestCase):
    def test_sections_by_kind_once_each(self):
        found = sections(STUDY)
        self.assertEqual(set(found), {'A', 'C', 'E', 'I', 'cross', 'rewrite', 'never', 'attack', 'swapped', 'frame'})
        self.assertTrue(found['C'].startswith('### C. Two scratch') and 'Declare the other' in found['C'])
        self.assertNotIn('Optional', ''.join(found.values()))   # the effort policy is Fleet's to apply, not the model's
        sent = set()
        first = study_note(STUDY, 'registers', sent)
        self.assertIn('register choice alone', first)
        self.assertIn('REGALLOC-STUDY.md', first)
        for part in ('Swap the operands', 'Declare the other', 'Write `b + a`'):
            self.assertIn(part, first)
        self.assertNotIn('Read the field', first)   # E is about order, not registers
        second = study_note(STUDY, 'registers', sent)
        self.assertIn('1. Operand order.', second)
        self.assertNotIn('Swap the operands', second)
        self.assertEqual(study_note(STUDY, 'registers', sent), '')   # each group once per row
        self.assertIn('Read the field', study_note(STUDY, 'order', sent))   # another kind has its own
        self.assertEqual(study_note('', 'order', set()), '')
        self.assertEqual(study_note(STUDY, '', set()), '')

    def test_size_cap(self):
        big = STUDY.replace('Swap the operands in the source.', 'x' * (stall_ladder.MOST + 10))
        note = study_note(big, 'registers', set())
        self.assertNotIn('x' * 100, note)
        self.assertIn('Declare the other', note)

    def test_read_from_main(self):
        self.assertEqual(stall_ladder.study(''), '')
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(stall_ladder.study(d), '')   # no git, no file
            with open(os.path.join(d, stall_ladder.STUDY), 'w', encoding='utf-8') as f:
                f.write('the file')
            stall_ladder.READ.clear()
            self.assertEqual(stall_ladder.study(d), 'the file')   # no origin/main: the file
            git = lambda *a: subprocess.run(['git', '-C', d, *a], capture_output=True, check=True)
            git('init', '-q')
            git('-c', 'user.name=t', '-c', 'user.email=t@t', 'add', stall_ladder.STUDY)
            git('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'study')
            git('update-ref', 'refs/remotes/origin/main', 'HEAD')
            with open(os.path.join(d, stall_ladder.STUDY), 'w', encoding='utf-8') as f:
                f.write('a checkout of an older batch')
            self.assertEqual(stall_ladder.study(d), 'the file')   # main's, as the guide is read


class Families(unittest.TestCase):
    def test_tried(self):
        ledger = ['1. /O2 first: 3 of 5 lined up', '2. /O2 reorder the two stores: 4 of 5 lined up',
                  '3. /O2 make the index unsigned: same listing as 2', '4. your best source from before: 4 of 5 lined up',
                  '5. /O2 volatile on the flag: 4 of 5 lined up', '6. no reason given: no listing (did not compile)']
        counts = tried(ledger)
        self.assertEqual(counts['statement or declaration order'], 1)
        self.assertEqual(counts['volatile'], 1)
        self.assertEqual(counts['types and signedness of locals, fields or a callee'], 1)
        self.assertEqual(counts['__restrict'], 0)
        note = stall_ladder.families_note(ledger, 9, 3)
        self.assertIn('No better score in the last 9 compiles (3 replies)', note)
        self.assertIn('Not tried yet: ', note)
        self.assertIn('__restrict', note.partition('Not tried yet: ')[2])


class Steps(unittest.TestCase):
    def search(self, runs, rose, best=True):
        return types.SimpleNamespace(runs=runs, rose=rose, best=object() if best else None)

    def test_stall_needs_compiles_and_replies(self):
        lad = Ladder('', 'high')
        self.assertEqual(lad.next(self.search(1, 1), 1), (0, None))   # the first best
        self.assertEqual(lad.next(self.search(9, 1), 2), (0, None))   # 8 compiles, but one reply
        self.assertEqual(lad.next(self.search(5, 1), 3), (0, None))   # two replies, 4 compiles
        self.assertEqual(lad.next(self.search(9, 1), 3), (1, (8, 2)))
        self.assertEqual(lad.next(self.search(17, 1), 4), (0, None))   # counted again from the step
        self.assertEqual(lad.next(self.search(17, 1), 5), (2, (8, 2)))
        self.assertEqual(lad.next(self.search(25, 1), 7), (3, (8, 2)))
        self.assertEqual(lad.next(self.search(33, 1), 9), (1, (8, 2)))   # round again
        self.assertEqual(lad.next(self.search(34, 34), 10), (0, None))   # a better score...
        self.assertEqual(lad.next(self.search(42, 34), 12), (1, (8, 2)))   # ...starts from the first step
        self.assertEqual(lad.steps, [1, 2, 3, 1, 1])
        self.assertEqual(Ladder('').next(self.search(50, 0, best=False), 9), (0, None))

    def test_streak_from_before_a_restart(self):
        lad = Ladder('')
        self.assertEqual(lad.next(self.search(2, -7), 4), (0, None))   # (9 compiles, but the replies count from here)
        self.assertEqual(lad.next(self.search(3, -7), 6), (1, (10, 2)))

    def test_deeper_effort(self):
        big = out(['add r10, r11, r9'] * 150 + ['lwz r11, 4(r3)', 'blr'], ['lwz r11, 4(r3)'] + ['add r10, r11, r9'] * 150 + ['blr'])
        regs = out(['add r9, r11, r10'] * 151 + ['blr'], ['add r10, r11, r9'] * 151 + ['blr'])
        small = out(['add r10, r11, r9', 'lwz r11, 4(r3)', 'blr'], ['lwz r11, 4(r3)', 'add r10, r11, r9', 'blr'])
        for base, o, want in (('high', big, True), ('xhigh', big, True), ('max', big, False), ('', big, False),
                              ('high', regs, False), ('high', small, False)):
            lad = Ladder('', base)
            self.assertEqual(lad.deepen(o), want, (base, want))
            self.assertEqual(lad.effort(), 'max' if want else base)
            self.assertFalse(lad.deepen(o))   # once
        self.assertEqual(Ladder('', 'high').counts(), dict(stall_steps=[], study_notes=0, deep_effort=False))


def build(wt, src, addr, sym, flags):
    """test_search's stub compiler, with constants of more than one digit: `rN = K;` is `li rN, K`."""
    return stock.listing(['li r%s, %s' % m for m in re.findall(r'r(\d) = (\d+);', src)] + ['blr'], stock.GAME)


class Loop(unittest.TestCase):
    """The search loop with the beta profile: a row whose best stops at 4 of 5 (r6 is never 4)."""
    def run_row(self, profile='combined-beta', **info):
        def answers(k):   # every file new and with a new listing (r6 = 5, 6, ...), none better than the first
            v = 5 + 4 * k
            return stock.reply(stock.code((3, 1), (4, 2), (5, 3), (6, v)), *(
                {'why': 'reorder the stores %d' % j, 'replace': [['r6 = %d;' % v, 'r6 = %d;' % (v + j)]]}
                for j in (1, 2, 3)), why='try %d' % k)
        self.rewords = []

        def preflight(args, row, best, files, most=None):
            self.rewords.append((best[1], most))
            return best, True, 3, 3
        with (patch.object(search, 'beta_extras', return_value=()), patch.object(search, 'preflight', preflight),
              patch.object(search.tricks.Hints, 'before_reply', return_value=''),
              patch.object(stall_ladder, 'study', return_value=STUDY),
              patch.object(stock.harness, 'profile_packet', return_value=('the listing packet', '', 0))):
            return stock.Tests.run_row(self, answers, compiler=build, harness_profile=profile, runs=40, local_tries=0,
                                       **info)

    def test_steps_in_the_prompts(self):
        r, sent, ev = self.run_row(effort='high', cpu_preflight=True)
        stalls = [e for e in ev if e['what'] == 'stall']
        self.assertEqual([e['step'] for e in stalls], [1, 2, 3, 1])
        self.assertEqual({e['kind'] for e in stalls}, {'other'})
        self.assertEqual(r['stall_steps'], [1, 2, 3, 1])
        self.assertEqual((r['study_notes'], r['deep_effort']), (2, False))
        # step 1: Fleet's rewordings of the best (run 1) at most REWORDINGS, then the study's sections for what is left
        self.assertEqual([m for _, m in self.rewords], [None, stall_ladder.REWORDINGS, stall_ladder.REWORDINGS,
                                                        search.cpu_preflight.END_BUILDS])   # (None: its default, before the first reply)
        first = stalls[0]['round']
        text = sent[first][-1]['content']
        self.assertIn('Fleet tried 3 rewordings of run 1 by itself', text)
        self.assertIn('Restructure the function.', text)   # 'other': the rewrite bucket first
        self.assertEqual(r['cpu_preflight_attempts'], 4 * 3)
        # step 2: the kinds of change tried
        text = sent[stalls[1]['round']][-1]['content']
        self.assertIn('statement or declaration order', text)
        self.assertIn('Not tried yet', text)
        # step 3: a new conversation from the best source, with that list
        fresh = sent[stalls[2]['round']]
        self.assertEqual(len(fresh), 2)
        self.assertIn('The best so far', fresh[1]['content'])
        self.assertIn('Not tried yet', fresh[1]['content'])
        self.assertEqual(r['restarts'], 1)
        # the effort is the agent's all along: no max every fourth reply on this close row, low after no file
        self.assertEqual(set(self.efforts), {'high'})
        self.assertEqual(r['runs'], sum(e.get('builds') or 0 for e in ev if e['what'] == 'compile') + 12)   # as preflight's

    def test_deeper_effort_on_a_big_stalled_row(self):
        with patch.object(stall_ladder, 'BIG', 1):
            r, sent, ev = self.run_row(effort='high')
        k = next(e['round'] for e in ev if e['what'] == 'deep_effort')
        self.assertEqual(set(self.efforts[:k]), {'high'})
        self.assertEqual(set(self.efforts[k:]), {'max'})
        self.assertTrue(r['deep_effort'])
        self.assertEqual(self.rewords, [])   # rewording, at a stall too, only for an agent that rewords

    def test_other_profiles_unchanged(self):
        r, sent, ev = self.run_row(profile='frontier', effort='high', cpu_preflight=True)
        self.assertFalse([e for e in ev if e['what'] in ('stall', 'deep_effort')])
        self.assertNotIn('stall_steps', r)
        self.assertIn('max', self.efforts)   # the stock loop's periodic max
        self.assertEqual([m for _, m in self.rewords], [None, search.cpu_preflight.END_BUILDS])   # before and after only



class Hold(unittest.TestCase):
    def test_study_in_the_tree_only_where_there_is_one(self):
        """A record made before the study (the Rust repo's, which has none) reads as it did; the C++ repo's changes once,
        and that change waits for an OK as the guide's does."""
        with tempfile.TemporaryDirectory() as d, patch.object(tools_hold.pinning, 'exe', return_value='git'):
            git = lambda *a: subprocess.run(['git', '-C', d, '-c', 'user.name=t', '-c', 'user.email=t@t', *a],
                                            capture_output=True, text=True, check=True).stdout.strip()
            git('init', '-q')
            os.makedirs(os.path.join(d, 'tools'))
            for name, text in (('tools/match.py', 'print()'), ('HOW-TO-MATCH.md', 'the guide')):
                with open(os.path.join(d, name), 'w', encoding='utf-8') as f:
                    f.write(text)
            git('add', '-A')
            git('commit', '-qm', 'tools')
            before = tools_hold.tools_tree(d, 'HEAD')
            self.assertEqual(before, '%s %s' % (git('rev-parse', 'HEAD:tools'), git('rev-parse', 'HEAD:HOW-TO-MATCH.md')))
            with open(os.path.join(d, stall_ladder.STUDY), 'w', encoding='utf-8') as f:
                f.write(STUDY)
            git('add', '-A')
            git('commit', '-qm', 'study')
            after = tools_hold.tools_tree(d, 'HEAD')
            self.assertEqual(after, before + ' ' + git('rev-parse', 'HEAD:' + stall_ladder.STUDY))
            self.assertEqual(tools_hold.steered(after + ' odd-0123456789abcdef never'), after.split())
            self.assertNotEqual(tools_hold.steered(after), tools_hold.steered(before))   # not a flags-only change


if __name__ == '__main__':
    unittest.main()
