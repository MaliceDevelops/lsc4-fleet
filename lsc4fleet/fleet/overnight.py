"""Shared, local-only control plane for Muse and a single Claude subscription."""
import contextlib
from collections import deque
import threading
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from lsc4fleet.core import config
from lsc4fleet.core import pinning, runner

MODELS = ('sonnet', 'opus')
ROLES = {
    'muse': 'Test independent source edits against the compile feedback. For a near match preserve the control flow.',
    'sonnet': 'Diagnose the first structural mismatch. Check signatures, lifetimes and frame layout. Give a complete repair and one control edit.',
    'opus': 'Reconstruct the difficult control flow, vector operations and data layout. Explain the compiler idiom in the try line. '
            'Supply a complete solution.',
}
TIERS = (1, 2, 3, 4)
DEFAULT = dict(mode='run', muse=True, claude=True, opus=True, revision=0, tiers=list(TIERS))


def database():
    return Path(config.STATE) / 'overnight.sqlite3'


@contextlib.contextmanager
def db(write=False, timeout=60):
    conn = sqlite3.connect(database(), timeout=timeout)
    try:
        with conn:
            if write:
                conn.execute('BEGIN IMMEDIATE')
            yield conn
    finally:
        conn.close()


_schema_lock = threading.Lock()
_initialized = None


def init(timeout=60):
    global _initialized
    path=database()
    if _initialized==path and path.exists():
        return
    if not _schema_lock.acquire(timeout=timeout):
        raise sqlite3.OperationalError('Database setup is busy')
    try:
        if _initialized!=path or not path.exists():
            _create_schema(timeout)
            _initialized=path
    finally:
        _schema_lock.release()


def _create_schema(timeout):
    with db(timeout=timeout) as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.executescript("""
        CREATE TABLE IF NOT EXISTS kv (name TEXT PRIMARY KEY, body TEXT);
        CREATE TABLE IF NOT EXISTS attempts (
          batch INT, addr TEXT, model TEXT, turns INT DEFAULT 0, builds INT DEFAULT 0,
          best TEXT, updated REAL, PRIMARY KEY(batch,addr,model));
        CREATE TABLE IF NOT EXISTS events (time REAL, batch INT, addr TEXT, model TEXT, message TEXT);
        """)


def get(c, k, default=None):
    row = c.execute('SELECT body FROM kv WHERE name=?', (k,)).fetchone()
    return json.loads(row[0]) if row else default


def put(c, k, value):
    c.execute('INSERT OR REPLACE INTO kv VALUES (?,?)', (k, json.dumps(value)))


def read(k, default=None):
    with db() as c:
        return get(c, k, default)


def setval(k, value):
    with db(True) as c:
        put(c, k, value)


_events=deque(maxlen=4096)
_telemetry_lock=threading.Lock()
_flush_lock=threading.Lock()
_buffered=False


def event(msg, batch=0, addr='', model=''):
    """Optional log. The worker process drains it from watch_night, outside fleet.LOCK."""
    with _telemetry_lock:
        _events.append((database(),(time.time(),batch,addr,model,msg[:260])))
    if not _buffered:
        flush_telemetry()


def current_policy(c):
    # Existing installations keep all four tiers until the operator changes them.
    return {**DEFAULT, **get(c, 'policy', {})}


def policy():
    with db() as c:
        return current_policy(c)


def control(body):
    init(timeout=1)
    k, value = body.get('key'), body.get('value')
    if k == 'tiers':
        if (not isinstance(value, list) or len(value)>4 or
                any(type(n) is not int or n not in TIERS for n in value) or len(set(value))!=len(value)):
            raise ValueError('Choose a subset of tiers 1 to 4')
        value=sorted(value)
    elif not ((k == 'mode' and value in ('run', 'pause', 'drain')) or
            (k in ('muse', 'claude', 'opus') and type(value) is bool)):
        raise ValueError('Unsupported control')
    with db(True, timeout=2) as c:
        old = current_policy(c)
        if body.get('revision') != old['revision']:
            return {'error': 'Controls changed. Refresh and try again.'}
        if k=='mode' and value=='drain' and not old['muse']:
            raise ValueError('Resume Muse to finish the remaining rows before draining.')
        if k=='muse' and not value and old['mode']=='drain':
            raise ValueError('Cancel the drain before pausing Muse.')
        old.update({k: value, 'revision': old['revision']+1})
        put(c, 'policy', old)
    event(f'{k.capitalize()} → {value}')
    return old


def local_limits(home, cfg):
    """Never expose the raw account cache. Status line may not run in CLI print mode."""
    with open(cfg, encoding='utf8') as f:
        d = json.load(f)
    acct = d.get('oauthAccount')
    if not acct:
        raise FileNotFoundError(cfg)
    def stamp(v):
        return v if v is None or isinstance(v, (int, float)) else datetime.fromisoformat(v).timestamp()
    data = d.get('cachedUsageUtilization') or {}
    windows = data.get('utilization') or {}
    at = (data.get('fetchedAtMs') or 0)/1000
    out = dict(plan=(acct.get('organizationType') or '').replace('claude_', '').capitalize(), src='cache', read=at)
    pct = 'utilization'
    sl = Path(home)/'portal-statusline.json'
    if sl.is_file() and sl.stat().st_mtime > at:
        st = json.loads(sl.read_text(encoding='utf8'))
        windows = st.get('rate_limits') or {}
        pct = 'used_percentage'
        out.update(src='status line', read=sl.stat().st_mtime, model=(st.get('model') or {}).get('display_name'),
                   cost=(st.get('cost') or {}).get('total_cost_usd'))
    def win(w):
        return w and dict(pct=w.get(pct), resets=stamp(w.get('resets_at')))
    out['windows'] = [win(windows.get(k)) for k in ('five_hour', 'seven_day')]
    return out


def cli_env():
    skip = ('ANTHROPIC_', 'CLAUDE_', 'CLAUDECODE', 'AWS_', 'GOOGLE_', 'BEDROCK_', 'GH_', 'GITHUB_', 'OPENAI_', 'MUSE_')
    return dict({k: v for k,v in os.environ.items() if not k.upper().startswith(skip)}, DISABLE_AUTOUPDATER='1')


def account():
    with tempfile.TemporaryDirectory() as d:
        raw = subprocess.check_output([pinning.exe('claude'), 'auth', 'status'], cwd=d, timeout=20,
                                      env=cli_env(), stderr=subprocess.DEVNULL, creationflags=config.NOWIN)
    info = json.loads(raw)
    if not info.get('loggedIn') or info.get('authMethod') != 'claude.ai' or info.get('subscriptionType') not in ('pro','max'):
        raise ValueError('A signed-in Claude Pro or Max subscription is required')
    identity = info.get('email') or info.get('accountUuid')
    if not identity:
        raise ValueError('Unknown Claude account')
    return hashlib.sha256(identity.lower().encode()).hexdigest(), info['subscriptionType']


def confirm_account():
    """Explicit local setup after the owner confirms paid credits are disabled."""
    init()
    fingerprint, plan = account()
    setval('consent', fingerprint)
    setval('plan', plan)
    setval('account_hold', '')
    event('Subscription-only use confirmed for this account')
    return plan


def refresh_windows():
    try:
        w = local_limits(str(Path.home()/'.claude'), str(Path.home()/'.claude.json'))
    except (ValueError, OSError, TypeError, AttributeError):
        return
    with db(True, timeout=.25) as c:
        for scope, win in zip(('five_hour','seven_day'), w['windows']):
            if not win or not isinstance(win['pct'], (int,float)):
                continue
            observe(c, scope, win['pct'], win['resets'], w['read'], w['src'])


def observe(c, scope, pct, reset, at, source):
    prev = get(c, scope, {})
    if not isinstance(at,(int,float)) or at <= prev.get('at', 0) or not 0 <= pct <= 100:
        return
    if not isinstance(reset,(int,float)):
        reset=None
    put(c, scope, dict(pct=pct, reset=reset, at=at, source=source))
    if pct >= 100:
        until = reset + 30 if reset else at + 900
        if until > time.time():
            put(c, 'block:'+scope, dict(until=until, reason=scope.replace('_',' ')+' limit'))


def block(scope, reason, until):
    with db(True) as c:
        prev = get(c, 'block:'+scope, {})
        if until > prev.get('until', 0):
            put(c, 'block:'+scope, dict(reason=reason, until=until))
    event(reason, model=scope)


def admission(c, model, now):
    p = get(c, 'policy', DEFAULT)
    if p['mode'] in ('pause','complete') or not p['claude'] or (model=='opus' and not p['opus']):
        return 'Paused', 0
    if not get(c, 'consent'):
        return 'Confirm subscription-only usage', 0
    if reason := get(c, 'account_hold'):
        return reason, 0
    waits = [get(c, 'block:'+k) for k in ('account','five_hour','seven_day',model)]
    latest = max((v for v in waits if v and v['until']>now), key=lambda v:v['until'], default=None)
    return (latest['reason'], latest['until']) if latest else ('', 0)


def available(model):
    with db() as c:
        return not admission(c, model, time.time())[0]


def quota_error(message, model, now, reset=None, scope=None):
    text = message.lower()
    if any(x in text for x in ('not logged in','authentication failed','login required','invalid api key','please run /login')):
        return 'auth', 'Claude sign-in required', 0
    if any(x in text for x in ('extra usage is now','using credits','using extra usage','billing error','credit balance')):
        return 'auth', 'Check subscription billing', 0
    if any(x in text for x in ('not have access','not available on your plan','unknown model','model is not available','model does not exist')):
        return model, model.title()+' unavailable on this plan', now + 86400
    if scope or any(x in text for x in ('limit', 'quota','resets','usage cap')):
        scope = scope or ('seven_day' if 'weekly' in text else 'five_hour' if '5-hour' in text else 'account')
        return scope, scope.replace('_',' ').title()+' limit', (reset+30 if reset and reset>now else 0)
    return 'account', 'Temporary Claude error', now + 180


class Interrupted(Exception):
    """Return a checkpoint, never count a provider outage as a compiler miss."""


def deny(kind, reason, until):
    if kind=='auth':
        setval('account_hold', reason)
    else:
        if not until:
            n = read('unknowns',0)
            until = time.time() + min(7200,900*2**min(n,3))
            setval('unknowns', n+1)
        block(kind, reason, until)
    raise Interrupted(reason)

def rate_event(rate, model):
    now = time.time()
    if rate.get('isUsingOverage') or rate.get('overageStatus') in ('allowed','allowed_warning'):
        deny('auth','Check paid usage credits',0)
    def scope(k):
        return k if k in ('five_hour','seven_day') else next((m for m in MODELS if m in str(k)), 'account')
    with db(True) as c:
        for name, win in (rate.get('unifiedWindows') or {}).items():
            if not isinstance(win, dict):
                continue
            key = scope(name)
            usage = win.get('utilization')
            if win.get('status') == 'rejected':
                usage = 1
            if isinstance(usage,(int,float)):
                observe(c,key,round(usage*100,3),win.get('resetsAt'),now,'Claude Code')
    if rate.get('status')=='rejected':
        deny(*quota_error('limit',model,now,rate.get('resetsAt'),scope(rate.get('rateLimitType'))))


def claude(model, messages, usage):
    """One serialized real turn. No external fallback, no tools, no persistence."""
    from lsc4fleet.matching import cli_agents
    assert model in MODELS
    if not available(model):
        raise Interrupted('Claude unavailable')
    try:
        if account()[0] != read('consent'):
            deny('auth','Account changed. Confirm usage credits are off',0)
        with tempfile.TemporaryDirectory(prefix='fleet-claude-') as d:
            cmd, _, _ = cli_agents.cli_cmd(dict(connect='claude-cli', api_model=model),d,d)
            cmd[cmd.index('json')] = 'stream-json'
            cmd.append('--verbose')
            raw = subprocess.run(cmd, input=cli_agents.transcript(messages), text=True, encoding='utf8', errors='replace',
                                 capture_output=True, timeout=540, creationflags=config.NOWIN, cwd=d, env=cli_env())
        result = {}
        for line in raw.stdout.splitlines():
            if not line.startswith('{'):
                continue
            obj = json.loads(line)
            if obj.get('type')=='rate_limit_event':
                rate_event(obj.get('rate_limit_info') or {},model)
            if obj.get('type')=='result':
                result = obj
        if raw.returncode or result.get('is_error') or not result:
            deny(*quota_error(str(result.get('result',''))+raw.stderr,model,time.time()))
        actual = list(result.get('modelUsage') or {})
        if actual and not any(model in name.lower() for name in actual):
            deny('auth','Unexpected model. Review Claude settings',0)
        u = result.get('usage') or {}
        usage[0] += sum(u.get(k,0) for k in ('input_tokens','cache_read_input_tokens','cache_creation_input_tokens'))
        usage[1] += u.get('output_tokens',0)
        setval('unknowns',0)
        setval('last:'+model, dict(time=time.time(), model=next((x for x in actual if model in x),model)))
        return result['result']
    except Interrupted:
        raise
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, KeyError) as exc:
        deny('account','Claude CLI unavailable · '+type(exc).__name__,time.time()+300)


def classify(size, insns):
    calls = sum(x.startswith(('bl ', 'bctrl')) for x in insns)
    branches = sum(x.startswith(('beq','bne','blt','ble','bgt','bge','bdnz','bc ')) and not x.endswith('lr') for x in insns)
    tier = 1 + (size>64) + (size>100) + (size>200)
    reasons = [str(size)+' B']
    for hit, level, why in (
        (any(x.startswith(('v','lvx','stvx','lvlx','lvrx','.long 0x10','.long 0x14','.long 0x15')) for x in insns),4,'VMX'),
        (any(x.startswith('bctr') and not x.startswith('bctrl') for x in insns),4,'indirect branch'),
        (any('fctiwz' in x for x in insns),3,'conversion'),
        (any(int(h,16)>=112 for x in insns for h in re.findall(r'stwu r1, -0x([a-f0-9]+)',x)),3,'locals'),
        (calls>=2,3 if calls>=3 else 2,f'{calls} calls'),
        (branches>=1,3 if branches>=2 else 2,f'{branches} branches')):
        if hit:
            tier=max(tier,level)
            reasons.append(why)
    return tier, ' · '.join(reasons)


def classify_words(md, f, addr, size):
    pc = int(addr, 16)
    f.seek(pc-0x82000000)
    data=f.read(size)
    if len(data)!=size or size%4 or size<=0:
        raise ValueError('Invalid function boundary '+addr)
    insns=[]
    for n in range(0,size,4):
        word=data[n:n+4]
        x=next(md.disasm(word,pc+n),None)
        insns.append((x.mnemonic+' '+x.op_str).strip() if x else '.long 0x'+word.hex())
    return classify(size,insns)


def classify_batch(rows):
    import capstone
    md = capstone.Cs(capstone.CS_ARCH_PPC,capstone.CS_MODE_32|capstone.CS_MODE_BIG_ENDIAN)
    result = {}
    with open(runner.compile_env()['GTA4_IMAGE'],'rb') as f:
        for _, addr, size, _ in rows:
            result[addr]=classify_words(md,f,addr,size)
    return result


def limits(model,tier):
    return {'sonnet': (3,8), 'opus': (2,6), 'muse': (10,32) if tier<=2 else (16,48)}[model]


ROW_SECONDS = 3600   # a row's work in all, every visit and restart: 2 of 7,793 exacts took longer


class Ticket:
    def __init__(self, batch, addr, model, tier, spent=0):
        self.key=(batch,addr,model)
        self.spent=spent   # seconds this row already worked in its batch
        self.model=model
        self.tier=tier
        self.started=time.monotonic()
        self.interrupted=''
        with db(True) as c:
            c.execute('INSERT OR IGNORE INTO attempts(batch,addr,model,updated) VALUES(?,?,?,?)', (*self.key,time.time()))
            turns, runs = c.execute('SELECT turns,builds FROM attempts WHERE batch=? AND addr=? AND model=?',self.key).fetchone()
        t,b=limits(model,tier)
        self.turns=max(0,t-turns)
        self.builds=max(0,b-runs)

    def debit(self, kind):
        field={'turn':'turns','build':'builds'}[kind]
        with db(True) as c:
            c.execute('UPDATE attempts SET '+field+'='+field+'+1,updated=? WHERE batch=? AND addr=? AND model=?',(time.time(),*self.key))

    def ask(self, worker, messages, usage, **options):
        from lsc4fleet.matching import model_calls
        p=policy()
        if p['mode']=='pause' or (self.model=='muse' and not p['muse']):
            raise Interrupted('Paused')
        limit=min(2400 if self.model=='muse' else 1200, ROW_SECONDS-self.spent)
        if time.monotonic()-self.started > limit:
            raise Interrupted('Time budget')
        if self.model in MODELS and not available(self.model):
            raise Interrupted('Claude usage hold')
        self.debit('turn')
        # A contended budget write can outlast the operator's decision to pause.
        p=policy()
        if p['mode']=='pause' or (self.model=='muse' and not p['muse']):
            raise Interrupted('Paused')
        request=started_call(worker, self.key[1])
        try:
            reply=claude(self.model,messages,usage) if self.model in MODELS else model_calls.ask(
                worker,messages,usage,deadline=time.time()+limit-(time.monotonic()-self.started),**options)
        except Interrupted:
            raise
        except Exception as e:
            if time.monotonic()-self.started > limit:   # the call outlived the row's time: not the key's fault
                raise Interrupted('Time budget') from e
            heard(worker,e,request)
            raise
        else:
            heard(worker,None,request)
        finally:
            with _telemetry_lock:
                _inflight.pop(request,None)
        return reply

    def checkpoint(self, best, s):
        from lsc4fleet.matching import compile_compare
        eq,total,_=compile_compare.score(best[4])
        state=dict(score=f'{eq}/{total}', ledger=s.ledger[-5:], diff=[x[:200] for x in best[4].splitlines() if x.startswith('**')][:6])
        with db(True) as c:
            c.execute('UPDATE attempts SET best=?,updated=? WHERE batch=? AND addr=? AND model=?',(json.dumps(state),time.time(),*self.key))

    def previous(self):
        with db() as c:
            rows=c.execute('SELECT best FROM attempts WHERE batch=? AND addr=? AND best IS NOT NULL',self.key[:2])
            return '\n'.join(item for r in rows for item in json.loads(r[0]).get('ledger',[]))


HEARD = {}  # coalesced per worker, flushed together with the latest view
_inflight = {}
_dirty = set()
_published = {}


def buffer_telemetry():
    global _buffered
    _buffered=True


def started_call(worker, addr):
    token=object()
    with _telemetry_lock:
        _inflight[token]=(worker,addr,time.time())
    return token


def heard(worker, error=None, token=None):
    """No I/O under the telemetry lock. Count failures in separate waves of calls."""
    now=time.time()
    reason=None
    if error is not None:
        try:
            reason=config.scrub(str(error))[:160]
        except Exception:
            reason=type(error).__name__
    with _telemetry_lock:
        a=HEARD.setdefault(worker,{})
        started=_inflight.get(token,(None,None,now))[2]
        if error is None:
            a.update(ok=now, fails=0)
            a.pop('why',None)
        elif started>=a.get('ok',0):
            # A burst of concurrent failures is one signal. A fresh retry must fail too.
            if started>=a.get('fail',0):
                a.update(fail=now, fails=a.get('fails',0)+1, why=reason)
        _dirty.add(worker)
    if not _buffered:
        flush_telemetry()


def flush_telemetry(view=None):
    """One short write per refresh. Retry a busy writer next refresh, keeping newer samples."""
    if not _flush_lock.acquire(blocking=False):
        return False
    try:
        path=database()
        now=time.time()
        with _telemetry_lock:
            events=list(_events)
            records={k:dict(HEARD[k]) for k in _dirty if k in HEARD and
                     (not _buffered or now-_published.get(k,(0,None))[0]>=60 or
                      _published.get(k,(0,None))[1]!=HEARD[k].get('fails'))}
            if view is not None:
                for worker,addr,start in _inflight.values():
                    x=view['workers'].get(worker)
                    if x is not None:
                        x['calls']=x.get('calls',0)+1
                        if start<x.get('oldest',float('inf')):
                            x.update(oldest=start,oldestAddr=addr)
        if not events and not records and view is None:
            return True
        # Serialize the large snapshot before taking SQLite's single writer slot.
        payload=json.dumps(view) if view is not None else None
        with db(True,timeout=.15) as c:
            if events:
                c.executemany('INSERT INTO events VALUES(?,?,?,?,?)',[e for p,e in events if p==path])
            for k,a in records.items():
                put(c,'alive:'+k,a)
            if payload is not None:
                c.execute("INSERT OR REPLACE INTO kv VALUES('view',?)",(payload,))
        with _telemetry_lock:
            for item in events:
                if _events and _events[0] is item:
                    _events.popleft()
            for k,a in records.items():
                _published[k]=(now,a.get('fails'))
                if HEARD.get(k)==a:
                    _dirty.discard(k)
        return True
    except sqlite3.Error:
        return False
    finally:
        _flush_lock.release()


def health(workers, alive, gates, now):
    out={}
    for w,x in workers.items():
        a,gate=alive.get(w) or {},(gates.get(w) or [None])[0]
        start=x.get('oldest')
        quiet=now-(start or a.get('ok',now)) > (1800 if w in MODELS else 900)
        stalled=bool(x.get('busy') and quiet)
        calls=x.get('calls',0)
        state,why=(('dead','proxy down') if x.get('proxy') is False else ('blocked',gate) if gate else
                   ('slow','Waiting on '+str(x.get('oldestAddr',w))) if stalled else
                   ('dead',a.get('why')) if a.get('fails',0)>=2 and not calls else
                   ('failing',a.get('why')) if a.get('fails') else
                   ('unknown',None) if not a.get('ok') else
                   ('working',None) if x.get('busy') else ('ready',None))
        out[w]=dict(state=state,why=why,ok=a.get('ok'),busy=x.get('busy',0),calls=calls,oldest=start)
    return out


def process_alive(pid):
    if not isinstance(pid,int) or pid<=0:
        return False
    if os.name!='nt':
        try:
            os.kill(pid,0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return None
    import ctypes
    from ctypes import wintypes as wt
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenProcess.restype=wt.HANDLE
    handle=kernel.OpenProcess(0x100000,False,pid)  # SYNCHRONIZE
    if not handle:
        return False if ctypes.get_last_error()==87 else None
    try:
        result=kernel.WaitForSingleObject(wt.HANDLE(handle),0)
        return {0:False,258:True}.get(result)
    finally:
        kernel.CloseHandle(wt.HANDLE(handle))


_last_snapshot=None


def snapshot():
    global _last_snapshot
    path=database()
    try:
        init(timeout=.25)
        view=_snapshot()
        _last_snapshot=(path,view)
    except sqlite3.Error:
        cached=_last_snapshot
        if not cached or cached[0]!=path:
            return {'error':'Database busy. Retrying the dashboard shortly.'}
        view=dict(cached[1],now=time.time(),delayed=True)
    stale=view['now']-view.get('heartbeat',0)>=25
    if stale and process_alive(view.get('pid')) is not False:
        view=dict(view,delayed=True)
    return view


def _snapshot():
    now=time.time()
    with db(timeout=.25) as c:
        c.execute('BEGIN')
        view=get(c,'view',{})
        windows=[get(c,k) for k in ('five_hour','seven_day')]
        solvers={m:dict(gate=admission(c,m,now),last=get(c,'last:'+m)) for m in MODELS}
        events=c.execute('SELECT * FROM events ORDER BY rowid DESC LIMIT 30').fetchall()
        since=now-12*3600
        wins=c.execute("SELECT count(DISTINCT addr) FROM events WHERE time>? AND message LIKE 'EXACT%'",(since,)).fetchone()[0]
        totals=c.execute('SELECT model, sum(turns),sum(builds) FROM attempts WHERE updated>? GROUP BY model',(since,)).fetchall()
        view['summary']=dict(wins=wins,counts=totals)
        attempts=c.execute('SELECT batch,addr,model,turns,builds,best FROM attempts ORDER BY updated DESC LIMIT 900').fetchall()
        workers=view.get('workers',{})
        view['health']=health(workers,{w:get(c,'alive:'+w) for w in workers},{m:s['gate'] for m,s in solvers.items()},now)
        view.update(now=now,policy=current_policy(c),plan=get(c,'plan',''),windows=windows,solvers=solvers,events=events,
                    attempts=[[b,a,m,t,n,json.loads(x) if x else {}] for b,a,m,t,n,x in attempts])
        return view
