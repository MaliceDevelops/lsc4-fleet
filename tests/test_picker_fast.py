"""Offline tests for the faster picker source and its near-miss ordering option."""
import datetime
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.batches import claiming
from lsc4fleet.core import function_sizes

STUB = """INDEX = 'rust/docs/function-index/functions.csv'
NOT_YET = {'network'}


def cpp_code(index):
    return {f['address'].upper() for f in index}


def cpp_more(me, systems, index, skip):
    rows = []
    for f in index:
        a = f['address'].upper()
        z = 1
        rows.append((z, int(f['size'] or 0), a))
    return [a for *_, a in sorted(rows)]


def cpp_pick(todo, taken, matched, prs, count):
    text = pr_text(prs)
    return [a for a in dict.fromkeys(todo) if a not in taken and a not in matched and a not in text][:count]


def main_cpp():
    index = local_csv(INDEX)
    skip = others | nothing | gone | {x for x in retry if x not in cpp_code(index)}
    near = cpp_near(names, index, skip)
    first = []
    todo = near + first + ([x for x in cpp_rows(h['body']) if x not in gone and x in cpp_code(index)] if (h.get('author') or {}).get('login') in MANAGERS else [])
    got = cpp_pick(todo, taken, matched, prs, a.count)
    if len(got) < a.count:
        got = cpp_pick(todo + cpp_more(me, systems, local_csv(INDEX), skip), taken, matched, prs, a.count)
    return got


if __name__ == '__main__':
    main_cpp()
"""


class PickerFast(unittest.TestCase):
    def patched(self, near_priority='near'):
        src, ok = claiming.picker_source(STUB, ranges=((0, 32),), near_priority=near_priority)
        self.assertTrue(ok)
        return src

    def namespace(self, near_priority='near'):
        ns = {'__name__': 'nextbatch_fleet', '__file__': 'nextbatch.py'}
        exec(compile(self.patched(near_priority), 'nextbatch_fleet', 'exec'), ns)
        return ns

    def test_source_patches_fast_reads_and_three_way_near_priority(self):
        src = self.patched()
        self.assertIn('def recent_cpp_issues(now):', src)
        self.assertIn('def refuse_bare_releases(me):', src)
        self.assertIn('    code = cpp_code(index)\n', src)
        self.assertIn('x not in gone and x in code]', src)
        self.assertIn('todo = near + first', src)
        self.assertNotIn('by_near(todo', src)
        normal = self.patched(near_priority='normal')
        self.assertNotIn('todo = near + first', normal)
        self.assertIn('todo = first', normal)
        self.assertNotIn('by_near(todo', normal)
        no_near = self.patched(near_priority='no_near')
        self.assertIn('    got = cpp_pick(without_near(todo, near), taken, matched, prs, a.count)', no_near)
        self.assertIn('cpp_pick(by_near(todo + _FIRST + cpp_more(', no_near)
        self.assertIn(', near), taken, matched, prs, a.count)', no_near)
        self.assertEqual(claiming.picker_source(STUB, near_priority='bad')[1], False)
        self.assertEqual(claiming.picker_source(STUB.replace('todo = near + first', 'todo = first'),
                                                near_priority='normal')[1], False)
        self.assertEqual(claiming.picker_source(STUB.replace(
            '    got = cpp_pick(todo, taken, matched, prs, a.count)\n', ''),
            near_priority='no_near')[1], False)
        ns = self.namespace()
        self.assertEqual(ns['without_near'](['A', 'B', 'C', 'D'], ['B', 'D']), ['A', 'C'])
        self.assertEqual(ns['by_near'](['A', 'B', 'C', 'D'], ['B', 'D']), ['A', 'C', 'B', 'D'])

    def test_no_near_priority_pulls_ordinary_rows_before_filling_with_near_misses(self):
        index = [dict(address='820000%02X' % i, size='32', system='x', status='not started') for i in range(1, 7)]
        near = ['82000003', '82000004', '82000005']   # enough near misses to fill a batch of 2 by themselves
        for mode, want_near in (('no_near', False), ('near', True)):
            ns = self.namespace(mode)
            ns.update(local_csv=lambda path: index, cpp_code=lambda rows: {r['address'].upper() for r in rows},
                      cpp_near=lambda names, rows, skip: near, prs=[], pr_text=lambda prs: '',
                      taken=set(), matched=set(), retry={}, others=set(), nothing=set(), gone=set(),
                      names=[], systems={}, me='me', MANAGERS={'PVCPC'},
                      h={'body': '', 'author': {'login': 'other'}},
                      a=type('A', (), {'count': 2})())
            got = ns['main_cpp']()
            self.assertEqual(len(got), 2, (mode, got))
            self.assertEqual(any(x in near for x in got), want_near, (mode, got))

    def test_full_comments_fetches_only_the_pages_past_ghs_first_hundred(self):
        ns = self.namespace()
        calls = []

        def fake_gh_json(*a):
            self.assertIn('graphql', a)
            return {'data': {'repository': {'i250': {'comments': {'totalCount': 250}},
                                             'i120': {'comments': {'totalCount': 120}}}}}

        def fake_run(*a):
            calls.append(a)
            n, page = map(int, re.search(r'issues/(\d+)/comments\?per_page=100&page=(\d+)', a[2]).groups())
            count = 50 if (n, page) == (250, 3) else 20 if n == 120 else 100
            rows = [{'created_at': f'2026-12-0{page}T00:{i:02d}:00Z', 'body': f'{n}-{page}-{i}',
                     'user': {'login': 'ann'}} for i in range(count)]
            return json.dumps(rows)

        ns.update(run=fake_run, gh_json=fake_gh_json, json=json)
        issues = [{'number': 1, 'comments': [{'body': 'old'}]},
                  {'number': 250, 'comments': [{'body': 'x'}] * 100},
                  {'number': 120, 'comments': [{'body': 'y'}] * 100}]
        got = ns['full_comments']('o/r', issues)
        self.assertIs(got, issues)
        self.assertEqual([len(i['comments']) for i in issues], [1, 250, 120])
        self.assertEqual(issues[1]['comments'][100], {
            'body': '250-2-0', 'createdAt': '2026-12-02T00:00:00Z', 'author': {'login': 'ann'}})
        self.assertEqual(sorted((c[2].split('issues/')[1].split('/')[0], c[2].rsplit('=', 1)[1]) for c in calls),
                         [('120', '2'), ('250', '2'), ('250', '3')])

    def test_recent_cpp_issues_keeps_only_open_issues_within_the_claim_window(self):
        ns = self.namespace()
        seen = []
        now = datetime.datetime(2026, 12, 16, 12, tzinfo=datetime.timezone.utc)

        def fake_gh_json(*a):
            self.assertIn('list', a)
            return [{'number': 7}, {'number': 8}]

        def fake_run(*a):
            seen.append(a)
            lines = [
                ['https://api.github.com/repos/o/r/issues/7', '2026-12-16T11:00:00Z', 'ann', 'claim: ann/x 82000000'],
                ['https://api.github.com/repos/o/r/issues/9', '2026-12-16T11:30:00Z', 'bob', 'claim: bob/y 82000004'],
                ['https://api.github.com/repos/o/r/issues/8', '2026-12-16T10:00:00Z', None, None],
            ]
            return '\n'.join(json.dumps(x) for x in lines)

        ns.update(run=fake_run, gh_json=fake_gh_json, CPP='o/r', CPP_STALE_HOURS=12, json=json, re=re,
                  datetime=datetime)
        out = ns['recent_cpp_issues'](now)
        self.assertEqual([i['number'] for i in out], [7, 8])
        self.assertEqual(out[0]['comments'], [{'createdAt': '2026-12-16T11:00:00Z',
                                               'author': {'login': 'ann'}, 'body': 'claim: ann/x 82000000'}])
        self.assertEqual(out[1]['comments'], [{'createdAt': '2026-12-16T10:00:00Z',
                                               'author': {'login': ''}, 'body': ''}])
        self.assertTrue(any('since=2026-12-16T00:00:00Z' in x for x in seen[0]))

    def test_refuse_bare_releases_reads_pages_in_parallel(self):
        ns = self.namespace()
        seen = []
        head = ('HTTP/2.0 200 OK\n'
                'Link: <https://api.github.com/repos/o/r/issues/comments?per_page=100&page=2>; rel="next", '
                '<https://api.github.com/repos/o/r/issues/comments?per_page=100&page=2>; rel="last"\n\n')

        def fake_run(*a, **k):
            seen.append(a)
            if '-i' in a:
                repo = 'rust' if '/o/rust/' in a[3] else 'cpp'
                rows = [{'created_at': '2026-12-12T00:00:00Z', 'issue_url': 'u', 'body': 'release',
                         'html_url': f'{repo}-1', 'user': {'login': 'me'}},
                        {'created_at': '2026-12-12T00:01:00Z', 'issue_url': 'u', 'body': 'other',
                         'html_url': 'x', 'user': {'login': 'someone'}}]
                return head + json.dumps(rows)
            repo = 'rust' if '/o/rust/' in a[2] else 'cpp'
            return json.dumps([f'{repo}-2', 'u', 'release', 'url']) + '\n'

        ns.update(run=fake_run, json=json, re=re, REPO='o/rust', CPP='o/cpp',
                  BARE_SINCE='2026-12-11T00:00:00Z', datetime=datetime)
        rows = []

        def fake_bare(items):
            rows.extend(items)
            return []

        ns['bare'] = fake_bare
        ns['refuse_bare_releases']('me')
        self.assertEqual(len(rows), 4)   # one from page 1 and one from page 2, per repo; someone else's left out
        pages = sorted(a[2] for a in seen if '--jq' in a)
        self.assertEqual(len(pages), 2)
        self.assertTrue(all('page=2' in u for u in pages))
        self.assertTrue(any('/o/rust/' in u for u in pages) and any('/o/cpp/' in u for u in pages))

    def test_sent_back_reads_pr_details_in_parallel(self):
        ns = self.namespace()
        listed, shown = [], []

        def fake_gh_json(*a):
            if a[:2] == ('pr', 'list'):
                repo = a[a.index('-R') + 1]
                listed.append(repo)
                if repo == 'o/cpp':
                    return [{'number': 3, 'author': {'login': 'me'}, 'isDraft': False},
                            {'number': 4, 'author': {'login': 'me'}, 'isDraft': True},
                            {'number': 5, 'author': {'login': 'other'}, 'isDraft': False}]
                return []
            self.assertEqual(a[:2], ('pr', 'view'))
            shown.append(a[2])
            return {'commits': [{'committedDate': '2026-12-10T10:00:00Z', 'messageHeadline': 'fix',
                                 'authors': [{'login': 'me'}]}],
                    'comments': [{'createdAt': '2026-12-10T11:00:00Z', 'author': {'login': 'PVCPC'},
                                  'body': 'fix it'}],
                    'reviews': []}

        ns.update(gh_json=fake_gh_json, REPO='o/rust', CPP='o/cpp',
                  waiting_on_you=lambda commits, words: bool(words))
        back, total = ns['sent_back']('me')
        self.assertEqual((back, total, shown), (['C++ #3'], 1, ['3']))
        self.assertEqual(sorted(listed), ['o/cpp', 'o/rust'])

    def test_cpp_inputs_reads_the_three_files_together(self):
        ns = self.namespace()
        ns.update(raw=lambda p: {'matches.csv': '82000100', 'sdk_supplied.csv': '82000104',
                                 'README.md': 'x\n## Not here yet\n- 82000108\n'}[p],
                  HEX=re.compile(r'\b(?:0x)?(8[0-9A-Fa-f]{7})\b'),
                  not_here_yet=lambda readme: {'82000108'})
        self.assertEqual(ns['cpp_inputs'](), ({'82000100'}, {'82000104', '82000108'}))

    def test_near_priority_choices(self):
        self.assertEqual(function_sizes.near_priority({}), 'near')
        for choice in function_sizes.NEAR_PRIORITY:
            self.assertEqual(function_sizes.near_priority({'near_priority': choice}), choice)
        self.assertEqual(function_sizes.near_priority({'near_first': True}), 'near')
        self.assertEqual(function_sizes.near_priority({'near_first': False}), 'normal')


if __name__ == '__main__':
    unittest.main()
