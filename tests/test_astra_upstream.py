"""Fixture verification for isolated upstream refreshes: no GitHub account or online calls."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import astra_upstream as u
from lsc4fleet.portal import astra_feed as feed


class Remote:
    def __init__(self):
        self.cpp = 'a' * 40
        self.rust = 'b' * 40
        self.reads, self.refs = [], []
        self.fail = False

    def head(self, repo):
        self.refs.append(repo)
        if self.fail:
            raise u.RefreshError('credential error text must not be displayed')
        return self.cpp if repo == u.CPP else self.rust

    def content(self, repo, path, rev):
        self.reads.append((repo, path, rev))
        values = {
            'matches.csv':'address,symbol,flags\n82990000,test,/O2\n',
            'sdk_supplied.csv':'address,reason\n82992000,library\n',
            u.INDEX: ('address,size,status\n82990000,32,checked\n82992000,128,noted\n82993000,5000,ported\n'
                 if rev == 'b'*40 else 'address,size,status\n82990000,36,checked\n82992000,128,noted\n82993000,5000,ported\n'),
        }
        return values[path]


class Upstream(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        self.remote = Remote()
        self.updater = u.Updater(self.state, self.remote, interval=90)

    def check(self, at):
        with mock.patch('time.time', return_value=at):
            status, wait = self.updater.once()
            v = feed.snapshot(self.state, now=at)
            self.assertEqual(v['upstream'], status)
        return v,wait

    def test_changed_and_unchanged_only_check_refs_until_relevant_blob_changes(self):
        first, wait = self.check(100)
        project = first['project']
        self.assertEqual(wait, 90)
        self.assertEqual(first['upstream']['state'], 'updated')
        self.assertEqual(project['count'], 1)
        self.assertEqual(project['total'], 3)
        self.assertEqual(project['bytes'], 32)
        self.assertEqual(sum(r['total'] for r in project['bands']), 3)
        self.assertEqual(self.remote.reads, [(u.CPP, 'matches.csv', 'a'*40), (u.CPP, 'sdk_supplied.csv', 'a'*40),
                                             (u.RUST, u.INDEX, 'b'*40)])
        events = self.state/'astra-project.jsonl'
        first_bytes = events.read_bytes()
        same, wait = self.check(190)
        self.assertEqual(same['upstream']['state'], 'unchanged')
        self.assertEqual(same['upstream']['checkedAt'], 190)
        self.assertEqual(same['project']['at'], 100)
        self.assertEqual(len(self.remote.refs), 4)
        self.assertEqual(len(self.remote.reads), 3)
        self.assertEqual(events.read_bytes(), first_bytes)
        self.remote.rust = 'c'*40
        changed, _ = self.check(280)
        self.assertEqual(len(self.remote.refs), 6)
        self.assertEqual(len(self.remote.reads), 4)
        self.assertEqual(self.remote.reads[-1], (u.RUST, u.INDEX, 'c'*40))
        self.assertEqual(changed['project']['head'], 'a'*40)
        self.assertEqual(changed['project']['index'], 'c'*40)
        self.assertEqual(changed['project']['bytes'], 36)
        self.assertEqual(changed['project']['at'], 280)
        self.assertEqual(changed['upstream']['state'], 'updated')

    def test_failure_never_advances_freshness_and_recovery_resets_backoff(self):
        self.check(100)
        self.remote.fail = True
        fail, wait = self.check(191)
        self.assertEqual(wait, 180)
        self.assertEqual(fail['upstream']['checkedAt'], 100)
        self.assertEqual(fail['upstream']['attemptAt'], 191)
        self.assertEqual(fail['upstream']['state'], 'retrying')
        self.assertEqual(fail['project']['at'], 100)
        self.assertNotIn('credential', (self.state/u.STATEFILE).read_text())
        later, wait = self.check(371)
        self.assertEqual(wait, 360)
        self.assertEqual(later['upstream']['checkedAt'], 100)
        self.remote.fail = False
        recovered, wait = self.check(731)
        self.assertEqual(wait, 90)
        self.assertEqual(recovered['project']['at'], 100)
        self.assertEqual(recovered['upstream']['checkedAt'], 731)
        self.assertEqual(recovered['upstream']['state'], 'unchanged')

    def test_invalid_pinned_csv_keeps_prior_snapshot_and_schedules_retry(self):
        self.check(100)
        self.remote.cpp = 'd'*40
        before = (self.state/'astra-project.jsonl').read_bytes()
        with mock.patch.object(self.remote, 'content', return_value='not a valid csv'):
            view,wait = self.check(190)
        self.assertEqual(view['project']['head'], 'a'*40)
        self.assertEqual(view['upstream']['state'], 'retrying')
        self.assertEqual((self.state/'astra-project.jsonl').read_bytes(), before)

    def test_cli_is_fixed_read_only_and_pins_content_to_sha(self):
        repo = u.GitHub()
        with mock.patch.object(repo, 'get', return_value=''):
            self.assertEqual(repo.content(u.RUST,u.INDEX,'f'*40),'')
            repo.get.assert_called_once_with(
                'repos/'+u.RUST+'/contents/'+u.INDEX+'?ref='+'f'*40, raw=True)
        with mock.patch.object(u.subprocess,'run', return_value=mock.Mock(returncode=0,stdout=b'123')) as run:
            self.assertEqual(repo.get('repos/test/x/git/ref/heads/main'), '123')
            self.assertEqual(run.call_args.args[0][:4], ['gh','api','--method','GET'])

    def test_status_rejects_future_success_and_arbitrary_fields(self):
        p=self.state/u.STATEFILE
        p.write_text(json.dumps({'state':'unchanged','attemptAt':100,'checkedAt':101,
                                 'head':'b'*40,'index':'a'*40,'command':'do not copy'}))
        self.assertIsNone(feed.upstream_status(self.state,110))

    def test_watch_lock_excludes_second_reader_without_unlinking_user_files(self):
        with u.one_watcher(self.state):
            with self.assertRaises(u.RefreshError), u.one_watcher(self.state):
                pass
        with u.one_watcher(self.state):
            pass


if __name__ == '__main__':
    unittest.main()
