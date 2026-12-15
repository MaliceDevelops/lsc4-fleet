"""Offline admission, scheduling and restart tests. No model calls or GitHub writes."""
import sys, os, subprocess, types, unittest, time, tempfile, json
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import config
from lsc4fleet.core import pinning
from lsc4fleet.batches import tools_hold
from lsc4fleet.fleet import overnight as o
from lsc4fleet.fleet import fleet as f
from lsc4fleet.core import common
from lsc4fleet.batches import claiming, holds, pull_requests, releases
from lsc4fleet.fleet import night_routes


class TestNight(unittest.TestCase):
    def test_muse_capacity(self):
        self.assertEqual([o.limits('muse',i) for i in (1,2,3,4)],[(10,32)]*2+[(16,48)]*2)
        self.assertEqual(o.limits('sonnet',3),(3,8))
        self.assertEqual(o.limits('opus',4),(2,6))

    def test_work_time_and_legacy_batch(self):
        b=dict(num=7,rows=[['-',a,128,''] for a in 'ABCD'],queue=['A','D'],released=['B'],
               pushed=['C'],running={},results={'B':dict(secs=40),'C':dict(exact=True,secs=7)})
        night_routes.recover_clocks(b,dict(rows=[dict(batch=7,addr='A',seconds=12),dict(batch=6,addr='A',seconds=200)]))
        a,released,exact,waiting=night_routes.batch_view(b,300)
        self.assertEqual((a['seconds'],released['seconds'],exact['seconds'],waiting['seconds']),(12,40,7,None))
        self.assertTrue(exact['pushed'])
        self.assertEqual(released['status'],'Released')
        b['timing']['A']=500
        b['running']['A']='muse2'
        b['queue'].remove('A')
        a=next(night_routes.batch_view(b,510))
        self.assertEqual((a['status'],a['seconds']),('Active',22))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = patch.object(config, 'STATE', tmp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        o.init()
        o.setval('consent', 'test')
        self.t = time.time()

    def test_both_windows_restart(self):
        o.rate_event(dict(status='allowed',unifiedWindows={
            'five_hour':{'utilization':1,'resetsAt':self.t+3600},
            'seven_day':{'utilization':1,'resetsAt':self.t+86400}}),'sonnet')
        o.init()
        with o.db() as c:
            for m in o.MODELS:
                self.assertEqual(o.admission(c,m,self.t+4000)[1],self.t+86430)
                self.assertEqual(o.admission(c,m,self.t+86431),('',0))

    def test_model_only(self):
        with self.assertRaises(o.Interrupted):
            o.rate_event(dict(status='rejected',rateLimitType='seven_day_opus',resetsAt=self.t+500),'opus')
        self.assertTrue(o.available('sonnet'))
        self.assertFalse(o.available('opus'))

    def test_overage(self):
        for flag in (dict(isUsingOverage=True),dict(overageStatus='allowed')):
            with self.assertRaises(o.Interrupted): o.rate_event(flag,'sonnet')
            self.assertFalse(o.available('opus'))

    def test_account_changed(self):
        with patch.object(o,'account',return_value=('other','pro')),self.assertRaises(o.Interrupted):
            o.claude('sonnet',[],[0,0])
        self.assertFalse(o.available('sonnet'))

    def test_dont_invent_limits(self):
        self.assertEqual(o.snapshot()['windows'],[None,None])
        o.rate_event({'unifiedWindows':{'five_hour':dict(utilization=.31,resetsAt=self.t+100)}},'sonnet')
        self.assertEqual(o.snapshot()['windows'][0]['pct'],31)
        self.assertIsNone(o.snapshot()['windows'][1])
        with self.assertRaises(o.Interrupted): o.deny(*o.quota_error('usage limit','sonnet',self.t))
        self.assertFalse(o.available('opus'))

    def test_expired_window(self):
        o.rate_event({'unifiedWindows':{'five_hour':dict(utilization=1,resetsAt=self.t-60)}},'sonnet')
        self.assertTrue(o.available('sonnet'))

    def test_policy_across_restart(self):
        action=dict(key='mode',value='pause',revision=0)
        self.assertEqual(o.control(action)['revision'],1)
        o.init()
        self.assertIn('error',o.control(action))
        self.assertFalse(o.available('sonnet'))
        with self.assertRaises(ValueError):o.control(dict(key='provider',value='new',revision=1))

    def test_budgets(self):
        key=(10,'82000004','sonnet',3)
        t=o.Ticket(*key)
        t.debit('turn')
        t.debit('build')
        t=o.Ticket(*key)
        self.assertEqual((t.turns,t.builds),(2,7))

    def test_a_row_stops_after_an_hour_of_work_in_all(self):
        # 12-14: two rows ran 1h37m (each restart and visit gave a new 40 min) and kept batch 77's PR a draft
        with patch('lsc4fleet.matching.model_calls.ask',return_value='reply'):
            self.assertEqual(o.Ticket(77,'82000104','muse',4,spent=o.ROW_SECONDS-60).ask('muse3',[],[0,0]),'reply')
            with self.assertRaises(o.Interrupted):
                o.Ticket(77,'82000108','muse',4,spent=o.ROW_SECONDS).ask('muse3',[],[0,0])

    def test_a_dead_call_ends_with_the_rows_time(self):
        # 12-14 12:56: a Muse request got no reply for 15 min and was asked again; the row's hour didn't cover retries
        from lsc4fleet.matching import harness, model_calls
        seen={}
        def silent(worker,messages,usage,deadline=None,**k):
            seen['left']=deadline-time.time(); time.sleep(1.2); raise TimeoutError('The read operation timed out')
        with patch('lsc4fleet.matching.model_calls.ask',side_effect=silent):
            with self.assertRaises(o.Interrupted):
                o.Ticket(79,'82A030C0','muse',4,spent=o.ROW_SECONDS-1).ask('muse5',[],[0,0])
        self.assertLessEqual(seen['left'],1)
        with patch.dict(harness.BACKENDS,{'w':dict(connect='direct',url='http://127.0.0.1:9',key='k',api_model='m')}), \
             patch('urllib.request.urlopen',side_effect=AssertionError('called past its deadline')):
            with self.assertRaises(TimeoutError):
                model_calls.ask('w',[],[0,0],deadline=time.time()-1)

    def test_tiers(self):
        for size,asm,tier in [(64,['blr'],1),(68,[],2),(100,['bctrl','bctrl'],2),(100,['bctrl']*3,3),
                              (80,['stwu r1, -0x70(r1)'],3),(128,['bctr'],4),(96,['.long 0x10010000'],4),
                              (200,[],3),(204,[],4),(32,['fctiwz f1, f2'],3)]:
            self.assertEqual(o.classify(size,asm)[0],tier)

    def test_tier_controls_and_legacy_state(self):
        o.setval('policy',dict(revision=7, mode='run', muse=True, claude=True, opus=False))
        self.assertEqual(o.policy()['tiers'],[1,2,3,4])
        for invalid in (None, [0], [1,1], [True], ['1'], [2.5], 'all', [5]):
            with self.assertRaises(ValueError):
                o.control(dict(key='tiers',value=invalid,revision=7))
        p=o.control(dict(key='tiers',value=[4,2],revision=7))
        self.assertEqual(p['tiers'],[2,4])
        self.assertFalse(p['opus'])
        self.assertIn('error',o.control(dict(key='tiers',value=[1],revision=7)))
        o.init()
        self.assertEqual(o.snapshot()['policy']['tiers'],[2,4])
        o.control(dict(key='tiers',value=[],revision=8))
        self.assertEqual(o.policy()['tiers'],[])

    def test_preclaim_tiers_and_revision(self):
        import pathlib
        # 16 bytes of straight-line code and 16 with bctr (T4 despite size).
        path=pathlib.Path(config.STATE)/'image.bin'
        path.write_bytes(bytes.fromhex('60000000')*4+bytes.fromhex('4e800420')+bytes.fromhex('60000000')*3)
        p=o.control(dict(key='tiers',value=[4],revision=0))
        src="""import re
MAX_BYTES=256
LEAST=1
def size(a): return 16
def small(a):
    return 0 < size(a) <= MAX_BYTES and size(a) % 4 == 0
def fit(rows, count):
    out=[]
    for a in rows[:count]:
        if len(out) >= LEAST: break
        out.append(a)
    return out
def post():
    run('gh', 'issue', 'comment', n, '-R', CPP, '--body', comment)
"""
        raw=claiming.tier_picker(claiming.guard_picker(src,set()),p,path,o.database(),path.parent/'stop')
        ns={}
        exec(raw,ns)
        self.assertEqual(ns['fit'](['82000000','82000010'],1),['82000010'])
        self.assertFalse(ns['small']('82000003'))
        ns['_check_control']()
        o.control(dict(key='tiers',value=[1],revision=1))
        with self.assertRaises(SystemExit): ns['_check_control']()
        ns['_reader'][1].close()
        with self.assertRaises(ValueError):
            claiming.tier_picker(src.replace('comment)','new_format)'),p,path,o.database(),path.parent/'stop')

    def test_drain_keeps_held_rows_and_requires_muse(self):
        p=o.control(dict(key='tiers',value=[],revision=0))
        p=o.control(dict(key='mode',value='drain',revision=p['revision']))
        ag=types.SimpleNamespace(batches=[dict(queue=['a'],tiers={'a':(4,'VMX')},handoffs={},preferred={})])
        self.assertEqual(night_routes.take_row(ag,False,p,[])[2],'muse')
        with self.assertRaises(ValueError):
            o.control(dict(key='muse',value=False,revision=p['revision']))
        p=o.control(dict(key='mode',value='run',revision=p['revision']))
        p=o.control(dict(key='muse',value=False,revision=p['revision']))
        with self.assertRaises(ValueError):
            o.control(dict(key='mode',value='drain',revision=p['revision']))

    def test_no_new_claims_on_drain_or_empty_tiers(self):
        ag=types.SimpleNamespace(name='muse',overnight=True,batches=[],cur=lambda:None,wait_until=0)
        with patch.object(claiming,'claim') as claim,patch.object(holds,'on_hold',return_value=[]),patch.object(claiming,'past_stop',return_value=False):
            o.control(dict(key='tiers',value=[],revision=0))
            f.tick(ag)
            o.control(dict(key='mode',value='drain',revision=1))
            o.control(dict(key='tiers',value=[3],revision=2))
            f.tick(ag)
            claim.assert_not_called()
            o.control(dict(key='mode',value='run',revision=3))
            f.tick(ag)
            claim.assert_called_once_with(ag)

    def test_rust_hold_only_stops_claims(self):
        # rows run the Rust clone's files on disk, which only a claim past the hold check moves: the batch still finishes
        b=dict(num=76,final=True,settled=False,queue=[],running={},results={},pr=940,released=[],pushed=[])
        ag=types.SimpleNamespace(name='muse',overnight=True,batches=[b],cur=lambda:None,wait_until=0,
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

    def test_a_claims_rows_starting_together_wait_for_the_database(self):
        # 12-14 04:17: 192 rows started at once and 9 failed with "database is locked" after waiting 10 s
        import threading
        fails=[]
        def row(i):
            try:
                t=o.Ticket(77,'%08X'%i,'muse',2)
                for _ in range(6):
                    o.event('Time budget',77,'%08X'%i,'muse'); t.debit('turn'); o.policy()
            except Exception as e:
                fails.append(str(e))
        ts=[threading.Thread(target=row,args=(i,)) for i in range(192)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(fails,[])

    def test_each_worker_records_its_last_reply_and_failures(self):
        o.HEARD.clear()
        t=o.Ticket(77,'82000100','muse',2)
        with patch('lsc4fleet.matching.model_calls.ask',return_value='reply'):
            t.ask('muse3',[],[0,0])
        a=o.read('alive:muse3')
        self.assertEqual(a['fails'],0)
        self.assertLess(time.time()-a['ok'],5)
        with patch('lsc4fleet.matching.model_calls.ask',
                   side_effect=RuntimeError('model call failed: 402 billing_not_configured')):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    t.ask('muse3',[],[0,0])
        a=o.read('alive:muse3')
        self.assertEqual(a['fails'],2)
        self.assertIn('402',a['why'])
        # the next reply clears it, even within the minute
        with patch('lsc4fleet.matching.model_calls.ask',return_value='reply'):
            t.ask('muse3',[],[0,0])
        self.assertEqual(o.read('alive:muse3')['fails'],0)
        with patch.object(o,'claude',side_effect=o.Interrupted('Claude unavailable')):   # a hold is not a failure
            with self.assertRaises(o.Interrupted):
                o.Ticket(77,'82000100','sonnet',3).ask('sonnet',[],[0,0])
        self.assertIsNone(o.read('alive:sonnet'))

    def test_health_names_each_worker_alive_or_dead(self):
        now=time.time()
        workers={'muse':dict(busy=3,proxy=True),'muse2':dict(busy=0,proxy=True),'muse3':dict(busy=2,proxy=True),
                 'muse4':dict(busy=1,proxy=True),'muse5':dict(busy=4,proxy=False),'muse6':dict(busy=1,proxy=True),
                 'sonnet':dict(busy=0),'opus':dict(busy=1)}
        alive={'muse':dict(ok=now-30,fails=0),'muse2':dict(ok=now-600,fails=0),'muse3':dict(ok=now-60,fails=2,why='402 billing'),
               'muse4':dict(ok=now-1200,fails=0),'muse5':dict(ok=now-30,fails=0),'muse6':dict(ok=now-60,fails=1,why='timed out'),
               'opus':dict(ok=now-90,fails=0)}
        h=o.health(workers,alive,{'sonnet':['Five Hour limit',now+600],'opus':[]},now)
        self.assertEqual({w:x['state'] for w,x in h.items()},
                         {'muse':'working','muse2':'ready','muse3':'dead','muse4':'slow','muse5':'dead','muse6':'failing',
                          'sonnet':'blocked','opus':'working'})
        self.assertEqual(h['muse3']['why'],'402 billing')
        self.assertEqual(h['muse5']['why'],'proxy down')
        self.assertEqual(h['sonnet']['why'],'Five Hour limit')
        self.assertEqual(o.health({'muse':dict(busy=0,proxy=True)},{},{},now)['muse']['state'],'unknown')
        o.setval('view',dict(workers=workers))
        o.setval('alive:muse3',alive['muse3'])
        self.assertEqual(o.snapshot()['health']['muse3']['state'],'dead')

    def test_rolling_refill(self):
        b=dict(num=75,final=True,settled=False,queue=[],running={'a':'muse'},results={},pr=933,released=[],pushed=[])
        ag=types.SimpleNamespace(name='muse',overnight=True,batches=[b],cur=lambda:None,wait_until=0,
                                 count=432,keys=['muse'],jobs=432,busy={'muse':5})
        with patch.object(common,'slots',return_value=432),patch.object(claiming,'claim') as claim,patch.object(holds,'on_hold',return_value=[]),patch.object(claiming,'past_stop',return_value=False):
            self.assertEqual(claiming.refill_capacity(ag),427)
            f.tick(ag)
            claim.assert_called_once_with(ag)
            claim.reset_mock()
            ag.busy['muse']=217
            f.tick(ag)
            ag.busy['muse']=216
            self.assertEqual(claiming.refill_capacity(ag),216)
            b['pr']=None
            f.tick(ag)
            b['pr']=933
            b['queue']=['b']
            f.tick(ag)
            b['queue']=[]
            ag.batches.append(dict(b,num=76))   # 12-14: two published batches, each PR naming its last rows: claim again
            f.tick(ag)
            claim.assert_called_once_with(ag)
            claim.reset_mock()
            ag.batches[-1]['queue']=['c']   # one not yet published: wait for it
            f.tick(ag)
            ag.batches.pop()
            b2=dict(num=77,final=False,settled=False,queue=[],running={'x':'muse'},results={},pr=None,released=[],pushed=[])
            ag.batches.append(b2); ag.cur=lambda:b2   # a new batch opens its PR while batch 75's last row still runs
            with patch.object(pull_requests,'finalize') as fin:
                f.tick(ag)
            fin.assert_called_once_with(ag,b2)
            claim.reset_mock()
            ag.batches.pop(); ag.cur=lambda:None
            o.control(dict(key='mode',value='drain',revision=0))
            f.tick(ag)
            claim.assert_not_called()
            b['results']['c']=dict(addr='c',exact=True)
            self.assertEqual(claiming.refill_capacity(ag),0)
            b['pushed'].append('c')
            b['results']['d']=dict(addr='d',exact=False)
            self.assertEqual(claiming.refill_capacity(ag),0)
            b['released'].append('d')
            self.assertEqual(claiming.refill_capacity(ag),216)

    def test_claim_before_settle(self):
        # 12-15: a published batch with no rows left claims the next one before settling: settle's near-miss push waits
        # up to 10 min on the full check of main, every slot idle
        b=dict(num=99,final=True,settled=False,queue=[],running={},results={'m':dict(addr='m',exact=False)},
               pr=1080,released=['m'],pushed=[])
        ag=types.SimpleNamespace(name='muse',overnight=True,batches=[b],cur=lambda:None,wait_until=0,
                                 count=432,keys=['muse'],jobs=432,busy={'muse':0})
        order=[]
        with patch.object(common,'slots',return_value=432),patch.object(holds,'on_hold',return_value=[]),\
             patch.object(claiming,'past_stop',return_value=False),patch.object(claiming,'claim',side_effect=lambda a:order.append('claim')),\
             patch.object(pull_requests,'settle',side_effect=lambda a,x:order.append('settle')):
            self.assertEqual(claiming.refill_capacity(ag),432)
            f.tick(ag)
        self.assertEqual(order,['claim','settle'])

    def test_routing(self):
        a='821B7A58'
        b=dict(queue=[a],handoffs={},tiers={a:(4,'VMX')},preferred={a:self.t})
        ag=types.SimpleNamespace(batches=[b])
        self.assertEqual(night_routes.take_row(ag,True,o.DEFAULT,o.MODELS)[2],'opus')
        self.assertEqual(night_routes.take_row(ag,True,o.DEFAULT,['sonnet'])[2],'sonnet')
        self.assertEqual(night_routes.take_row(ag,False,o.DEFAULT,[])[2],'muse')
        self.assertFalse(night_routes.take_row(ag,True,dict(o.DEFAULT,mode='pause'),o.MODELS))

    def test_checkpoint_cannot_block_handoff(self):
        a='82198590'
        b=dict(queue=[a],handoffs={},tiers={a:(4,'VMX')},preferred={},results={},cleanup={a:dict(path=['muse'])})
        ag=types.SimpleNamespace(batches=[b])
        self.assertFalse(night_routes.take_row(ag,True,o.DEFAULT,o.MODELS))
        b['handoffs'][a]=dict(best=dict(score='12/59'),since=time.time())
        self.assertFalse(night_routes.take_row(ag,False,o.DEFAULT,o.MODELS))
        self.assertEqual(night_routes.take_row(ag,True,o.DEFAULT,o.MODELS)[2],'opus')
        with patch.object(common,'save'):
            self.assertFalse(night_routes.take_row(ag,True,o.DEFAULT,[]))
        self.assertEqual(b['results'][a]['score'],'12/59')
        self.assertNotIn(a,b['cleanup'])

    def test_unknown_and_network(self):
        import io   # the batch's own pinned function index (row_pin), not the clone's file
        index='address,size,system,status\n82000004,128,network,ported\n82000008,128,math,ported\n82000010,128,kernel imports,noted\n'
        a=['82000004','82000008','8200000C','82000010']   # 12-14: 217 import thunks, made by the linker (0 of 246 ever matched), ran 40 builds each
        b=dict(queue=a.copy(),running={},rows=[['-',x,128,''] for x in a],results={},row_pin=['-','-'])
        with patch.object(tools_hold,'batch_index',lambda pin: io.StringIO(index)),patch.object(o,'classify_batch',return_value={a[1]:(3,'math')}):
            night_routes.prepare_routes(types.SimpleNamespace(keys=['muse']),b)
        self.assertEqual(b['queue'],[a[1]])
        self.assertTrue(b['results'][a[2]]['untried'])
        self.assertTrue(b['results'][a[0]]['excluded'])
        self.assertTrue(b['results'][a[3]]['excluded'])

if __name__ == '__main__':
    unittest.main()
