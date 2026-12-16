"""Offline admission, scheduling and restart tests. No model calls or GitHub writes."""
import sys, os, subprocess, types, unittest, tempfile
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import config
from lsc4fleet.core import pinning
from lsc4fleet.batches import tools_hold
from lsc4fleet.fleet import fleet as f
from lsc4fleet.core import common
from lsc4fleet.batches import claiming, holds, pull_requests, releases


class TestClaimHolds(unittest.TestCase):
    def setUp(self):
        fake = patch.object(config, 'load', return_value={'agents': []})
        fake.start()
        self.addCleanup(fake.stop)

    def test_rust_hold_only_stops_claims(self):
        # rows run the Rust clone's files on disk, which only a claim past the hold check moves: the batch still finishes
        b=dict(num=76,final=True,settled=False,queue=[],running={},results={},pr=940,released=[],pushed=[])
        ag=types.SimpleNamespace(name='muse',batches=[b],cur=lambda:None,wait_until=0,
                                 count=432,keys=['muse'],jobs=432,busy={'muse':0})
        with patch.object(pull_requests,'settle') as settle,patch.object(claiming,'claim'),patch.object(releases,'release'),\
             patch.object(releases,'release_notes'),patch.object(claiming,'past_stop',return_value=False):
            with patch.object(holds,'on_hold',return_value=['rust']):
                f.tick(ag)
            settle.assert_called_once_with(ag,b)
            settle.reset_mock()
            with patch.object(holds,'on_hold',return_value=['cpp']):   # the C++ repo's tools run in every compile
                f.tick(ag)
            settle.assert_not_called()

    def test_rust_hold_follows_the_code_the_fleet_runs(self):
        d=tempfile.mkdtemp()
        git=lambda *a: subprocess.run([pinning.exe('git'),'-C',d,'-c','user.name=t','-c','user.email=t@example.com',*a],
                                      capture_output=True,text=True,check=True).stdout.strip()
        def commit(files):
            for p,text in files.items():
                os.makedirs(os.path.dirname(os.path.join(d,p)),exist_ok=True)
                with open(os.path.join(d,p),'w',encoding='utf-8') as fh: fh.write(text)
            git('add','-A'); git('commit','-q','-m','c')
            return git('rev-parse','HEAD')
        git('init','-q')
        ok=commit({'tools/nextbatch.py':'import os, sys\nsys.path.insert(0, "tools")\nimport attempts\n',
                   'tools/attempts.py':'import json\n','tools/xbox360-re/vmx128dis.py':'import sys\n',
                   'tools/xbox360-re/checks/specs.py':'SPEC = 1\n','tools/tmb/a.py':'X = 1\n'})
        same=lambda rev: tools_hold.rust_code(d,rev)==tools_hold.rust_code(d,ok)
        self.assertTrue(same(commit({'tools/xbox360-re/checks/specs.py':'SPEC = 2\n'})))   # a check's specs: nothing imports them
        self.assertTrue(same(commit({'tools/xbox360-re/checks/new.py':'Y = 1\n','tools/tmb/a.py':'X = 2\n'})))
        # 12-14: issuesync's git call and closed_fns' --system flag read as loaders, so every tools/ commit held the fleet
        ok=commit({'tools/attempts.py':'import json, subprocess\nv = subprocess.run(["git", "log"]).stdout.strip()\nif a.system: pass\n'})
        self.assertTrue(same(commit({'tools/xbox360-re/checks/profile.py':'import subprocess\nsubprocess.run(["cargo"])\n'})))   # named like a stdlib module, but not on the path
        self.assertFalse(same(commit({'tools/attempts.py':'import json, re\n'})))   # nextbatch imports it
        ok=git('rev-parse','HEAD')
        self.assertFalse(same(commit({'tools/xbox360-re/json.py':'X = 1\n'})))   # new on sys.path: could shadow an import
        ok=git('rev-parse','HEAD')
        self.assertFalse(same(commit({'tools/tmb/attempts.py':'X = 1\n'})))   # named like an import, anywhere
        ok=git('rev-parse','HEAD')
        self.assertFalse(same(commit({'tools/xbox360-re/vmx128dis.py':'import sys, struct\n'})))   # gx.py runs it
        ok=commit({'tools/nextbatch.py':'import importlib\n'})   # loads code some other way: all of tools/ again
        self.assertFalse(same(commit({'tools/xbox360-re/checks/specs.py':'SPEC = 3\n'})))
        ok=commit({'tools/nextbatch.py':'import attempts, runner\n','tools/runner.py':'import os\nos.system("x")\n'})   # runs a program: all of tools/ again
        self.assertFalse(same(commit({'tools/xbox360-re/checks/specs.py':'SPEC = 5\n'})))
        # tools_held: the Rust clone is held only when that code differs from the commit you OK'd
        git('update-ref','refs/remotes/origin/main','HEAD')
        seen={'rust':{'tree':'an older tree','commit':git('rev-parse','HEAD~1')}}
        with patch.object(config,'RUST_CLONE',d),patch.object(config,'CPP_CLONE',tempfile.mkdtemp()),patch.object(tools_hold,'tools_seen',lambda:seen):
            self.assertEqual(tools_hold.tools_held(),['rust'])
            ok=commit({'tools/nextbatch.py':'import attempts\n'})
            seen['rust']['commit']=ok
            commit({'tools/xbox360-re/checks/specs.py':'SPEC = 4\n'})
            git('update-ref','refs/remotes/origin/main','HEAD')
            self.assertEqual(tools_hold.tools_held(),[])
            commit({'tools/attempts.py':'import csv\n'})
            git('update-ref','refs/remotes/origin/main','HEAD')
            self.assertEqual(tools_hold.tools_held(),['rust'])

    def test_claim_before_settle(self):
        # 12-15: a published batch with no rows left claims the next one before settling: settle's near-miss push waits
        # up to 10 min on the full check of main, every slot idle
        b=dict(num=99,final=True,settled=False,queue=[],running={},results={'m':dict(addr='m',exact=False)},
               pr=1080,released=['m'],pushed=[])
        ag=types.SimpleNamespace(name='muse',batches=[b],cur=lambda:None,wait_until=0,
                                 count=432,keys=['muse'],jobs=432,busy={'muse':0})
        order=[]
        with patch.object(common,'slots',return_value=432),patch.object(holds,'on_hold',return_value=[]),\
             patch.object(claiming,'past_stop',return_value=False),patch.object(claiming,'claim',side_effect=lambda a:order.append('claim')),\
             patch.object(pull_requests,'settle',side_effect=lambda a,x:order.append('settle')):
            f.tick(ag)
        self.assertEqual(order,['claim','settle'])
