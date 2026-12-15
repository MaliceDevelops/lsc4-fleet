"""Muse's overnight mode on the fleet's side: the routes of rows each key works through, solved, claimed and
timed (overnight.py is the control plane they report to)."""
import csv, hashlib, json, os, re, time, types
from lsc4fleet.core import config
from lsc4fleet.matching import harness
from lsc4fleet.batches import tools_hold
from lsc4fleet.fleet import overnight
from lsc4fleet.core import common
from lsc4fleet.batches import claiming, holds
from lsc4fleet.fleet import lifecycle


def recover_claims(ag):
    """Recheck the original issue before resuming a claim after restart."""
    me=config.me().lower()
    for issue in {str(b['issue']) for b in ag.batches if b['queue']}:
        since=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime(time.time()-7*86400))
        data=common.sh(['gh','api','--paginate',f'repos/{common.CPP}/issues/{issue}/comments?since={since}&per_page=100',
                 '--jq','.[]|select(.body|test("^(claim:|release)";"i"))|[.user.login,.body]|@json'])
        owners={}
        for line in data.splitlines():
            user,body=json.loads(line)
            who=user.lower()
            names={a.upper() for a in re.findall(r'\b(?:0x)?(8[0-9a-fA-F]{7})\b',body)}
            if body.lower().startswith('claim:'):
                m=re.match(r'claim:\s*[^\s/]+/([^\s(]+)',body,re.I)
                owners.update({x:(who,m[1].lower() if m else '') for x in names})
            else:
                for x in names or list(owners):
                    if owners.get(x,('',))[0]==who:
                        owners.pop(x,None)
        if not owners:
            raise RuntimeError('Cannot confirm active claims on #'+issue)
        for b in ag.batches:
            if str(b['issue'])!=issue:
                continue
            for addr in b['queue'][:]:
                if owners.get(addr)!=(me,ag.name.lower()) or addr in ag.matched:
                    b['queue'].remove(addr)
                    b['released'].append(addr)
                    overnight.event('Skipped · no live ownership or already matched',b['num'],addr)


def prepare_routes(ag, b):
    active = set(b['queue']) | set(b['running'])
    rows = [r for r in b['rows'] if r[1] in active]
    if not rows:
        return
    with tools_hold.batch_index(b['row_pin']) as f:
        index = {x['address'].upper():x for x in csv.DictReader(f) if x['address'].upper() in active}
    valid = []
    for row in rows:
        _,addr,size,_=row
        x=index.get(addr,{})
        if (0<size<=claiming.max_bytes(ag) and size%4==0 and re.fullmatch('8[0-9A-F]{7}',addr) and int(addr,16)%4==0
                and x.get('system','').strip().lower() not in ('',)+claiming.SKIP_SYSTEMS and int(x.get('size') or 0)==size
                and x.get('status','').lower()!='not code' and not x.get('status','').lower().startswith('part of')):
            valid.append(row)
        elif addr in b['queue']:
            b['queue'].remove(addr)
            b['results'][addr]=dict(n='-',addr=addr,size=size,untried=True,exact=False,score='0/0',
                key=ag.keys[0],runs=0,tokens=[0,0],diff=[],excluded=True)
    b.setdefault('tiers',{}).update(overnight.classify_batch(valid))
    b.setdefault('handoffs',{})
    b.setdefault('preferred',{})
    # Reserve one primary structural problem for the shared subscription.
    for a in sorted(b['queue'], key=lambda x:-b['tiers'][x][0]):
        if a in b.get('cleanup',{}):
            continue
        if b['tiers'][a][0]>=3 and not b['handoffs'] and not b['preferred']:
            b['preferred'][a]=time.time()
            break


def take_row(ag, claude, policy, eligible):
    """Called under LOCK. Workers reserve rows only when they can serve them."""
    if policy['mode']=='pause':
        return
    for b in ag.batches:
        for addr in b['queue'][:]:
            tier=b['tiers'][addr][0]
            carry=b['handoffs'].get(addr)
            first=b['preferred'].get(addr)
            wants=bool(carry or first)
            choice=next((m for m in (('opus','sonnet') if tier==4 else ('sonnet',)) if m in eligible),None)
            if carry and (not choice or time.time()-carry['since']>600):
                b['results'][addr]=b['handoffs'].pop(addr)['best']
                b.get('cleanup',{}).pop(addr,None)
                b['queue'].remove(addr)
                common.save()
                continue
            if claude:
                # A handoff supersedes a saved pre-pause Muse checkpoint.
                if choice and (wants or (not policy['muse'] and tier>=3)) and (carry or addr not in b.get('cleanup',{})):
                    return b,addr,choice
            elif policy['muse'] and not carry and not (first and choice and time.time()-first<30):
                return b,addr,'muse'


def combine(prev,r,key,model,size):
    winner = r if not prev or r['exact'] or r.get('rank',-1)>prev.get('rank',-1) else prev
    out=dict(winner,key=key,size=size,solver=model if winner is r else prev['solver'])
    if prev:
        for field in ('runs','replies','seed_probes','secs'):
            out[field]=prev.get(field,0)+r.get(field,0)
        out['tokens']=[sum(x) for x in zip(prev['tokens'],r['tokens'])]
    path=(prev or {}).get('path',[])
    out['path']=path if path and path[-1]==model else path+[model]
    if out['exact'] and out['solver'] in overnight.MODELS:
        with overnight.db() as c:
            actual=overnight.get(c,'last:'+out['solver'],{}).get('model',out['solver'])
        out.update(helper=out['solver'],line=config.line(out['solver'],dict(agent=out['solver'],model=actual)))
    return out


def recover_clocks(b, view):
    # The last heartbeat only counts time worked. Never include downtime on restart.
    for row in view.get('rows', []):
        if row['batch']==b['num'] and row.get('seconds') is not None and row['addr'] in b['queue']:
            work=b.setdefault('work_seconds',{})
            work[row['addr']]=max(work.get(row['addr'],0),row['seconds'])
    b['timing']={}


def row_seconds(b, addr, r, now):
    elapsed=b.get('work_seconds',{}).get(addr,r.get('secs'))
    start=b.get('timing',{}).get(addr)
    return elapsed if start is None else (elapsed or 0)+max(0,now-start)


def solve_overnight(ag, key=None):
    """The single Claude worker and the Muse pool draw from the same persisted queues."""
    while True:
        with common.LOCK:
            # Let the Claude worker handle a queue consisting only of handoffs,
            # including expiring them. Idle Muse slots need no quota/database polls.
            if not any(b['queue'] and (not key or any(a not in b.get('handoffs',{}) for a in b['queue']))
                       for b in ag.batches):
                common.LOCK.wait(8)
                continue
        if 'cpp' in holds.on_hold():   # a Rust-only hold stops claims: rows run the clone's files, which only a claim moves
            time.sleep(5)
            continue
        try:
            with overnight.db(timeout=1) as c:
                c.execute('BEGIN')
                p=overnight.current_policy(c)
                eligible=[m for m in overnight.MODELS if not overnight.admission(c,m,time.time())[0]]
        except overnight.sqlite3.Error:
            time.sleep(1)
            continue
        with common.LOCK:
            if key and ag.busy[key]>=common.slots(ag,key):
                common.LOCK.wait(3)
                continue
            pick=take_row(ag,key is None,p,eligible)
            if not pick:
                common.LOCK.wait(3)
                continue
            b,addr,model=pick
            worker=key or model
            row=next(tuple(x) for x in b['rows'] if x[1]==addr)
            tier=b['tiers'][addr][0]
            prev=b['handoffs'].get(addr,{}).get('best') or b.get('cleanup',{}).get(addr)
            b['queue'].remove(addr)
            b['running'][addr]=worker
            b.setdefault('timing',{})[addr]=time.monotonic()
            if key:
                ag.busy[key]+=1
        messages=[]
        result=None
        paused=False
        try:
            ticket=overnight.Ticket(b['num'],addr,model,tier,spent=row_seconds(b,addr,prev or {},time.monotonic()))
            guide=holds.current_guide()
            history=ticket.previous() or '\n'.join((prev or {}).get('history',[]))
            a=types.SimpleNamespace(worker=worker,wt=common.CPP_CLONE,issue=b['issue'],rounds=8,seed=True,passes=1,ticket=ticket,history=history,
                                    row_pin=b.get('row_pin'))
            r=harness.work(a,guide,ag.matched,row)
            result=combine(prev,r,key or (prev or {}).get('key',ag.keys[0]),model,row[2])
            result.update(harness=common.HARNESS,guide=hashlib.sha1(guide.encode()).hexdigest()[:8])
            paused=ticket.interrupted=='Paused'
            if ticket.interrupted:
                messages.append(ticket.interrupted)
            common.log('%s %s %s %s (%d builds)'%(worker,addr,'EXACT' if result['exact'] else 'miss',result['score'],result['runs']))
        except Exception as e:
            messages.append(type(e).__name__+' · worker error')
            common.log('%s %s error: %s'%(worker,addr,config.scrub(str(e))[:180]))
        finally:
            with common.LOCK:
                b['running'].pop(addr,None)
                b.setdefault('work_seconds',{})[addr]=row_seconds(b,addr,prev or {},time.monotonic())
                del b['timing'][addr]
                if key:
                    ag.busy[key]-=1
                if result is None:
                    fails=b.setdefault('fails',{})
                    fails[addr]=fails.get(addr,0)+1
                    if fails[addr]<3:
                        b['queue'].append(addr)
                    else:
                        b['results'][addr]=prev or dict(n='-',addr=addr,size=row[2],exact=False,score='0/0',
                            runs=0,key=key or ag.keys[0],tokens=[0,0],diff=[],error=True)
                        b['handoffs'].pop(addr,None)
                        b['preferred'].pop(addr,None)
                elif paused and not result['exact']:
                    b['queue'].insert(0,addr)
                    if addr in b['handoffs']:
                        b['handoffs'][addr]['best']=result
                    elif model=='muse':
                        b.setdefault('cleanup',{})[addr]=result
                else:
                    b['handoffs'].pop(addr,None)
                    b['preferred'].pop(addr,None)
                    gap=result.get('aligned_gap')
                    visits=result['path']
                    pending=sum(len(x.get('handoffs',{})) for x in ag.batches)
                    spent=b['work_seconds'][addr]>=overnight.ROW_SECONDS   # its hour is up: no more visits, so the batch can settle
                    if (not spent and not result['exact'] and model=='muse' and set(visits)=={'muse'} and tier>=2 and pending<3
                        and (gap is None or gap>1) and ('sonnet' in eligible or (tier==4 and 'opus' in eligible))):
                        b.get('cleanup',{}).pop(addr,None)
                        b['handoffs'][addr]=dict(best=result,since=time.time())
                        b['queue'].insert(0,addr)
                        messages.append('Muse → Claude · diagnosis queued')
                    elif not spent and not result['exact'] and model!='muse' and 'muse' not in visits and p['muse']:
                        b.setdefault('cleanup',{})[addr]=result
                        b['queue'].insert(0,addr)
                        messages.append('Claude → Muse · continue from checkpoint')
                    else:
                        b['results'][addr]=result
                    if addr in b['results']:
                        messages.append(('EXACT · ' if result['exact'] else 'Finished · ')+result['score'])
                if addr in b['results']:
                    b.get('cleanup',{}).pop(addr,None)
                try:
                    common.save()
                finally:
                    common.LOCK.notify_all()
        for message in messages:
            try:
                overnight.event(message,b['num'],addr,model)
            except Exception as exc:
                common.log('Skipped worker event: '+type(exc).__name__)
        if result is None:
            time.sleep(30)


def batch_view(b, now):
    queued, released, pushed = set(b['queue']), set(b['released']), set(b['pushed'])
    for _,addr,size,_ in b['rows']:
        r=(b['results'].get(addr) or b.get('handoffs',{}).get(addr,{}).get('best')
           or b.get('cleanup',{}).get(addr) or {})
        k=b['running'].get(addr,'')
        tier,why=b.get('tiers',{}).get(addr,(0,str(size)+' B'))
        status=('Exact' if r.get('exact') else 'Released' if addr in released else
                'Active' if k else 'Handoff' if addr in b.get('handoffs',{}) else
                'Queued' if addr in queued else 'Excluded' if r.get('excluded') else 'Miss')
        yield dict(batch=b['num'],addr=addr,size=size,tier=tier,why=why,status=status,
                   model=k or r.get('solver',r.get('key','')),score=r.get('score',''),runs=r.get('runs',0),
                   turns=r.get('replies',r.get('rounds',0)),seconds=row_seconds(b,addr,r,now),
                   pushed=addr in pushed,pr=b.get('pr'),path=r.get('path',[]),diff=r.get('diff',[])[:5])


def watch_night(ag):
    last=0
    while True:
        try:
            if time.time()-last>=60:
                try:
                    overnight.refresh_windows()
                    last=time.time()
                except overnight.sqlite3.Error:
                    pass  # retry on the next heartbeat
            proxies={k:lifecycle.proxy_up(k) for k in ag.keys}   # (outside the lock: a down proxy takes 2 s to answer)
            hold=holds.on_hold()
            with common.LOCK:
                active=[b for b in ag.batches if not b['settled']]
                shown=active or ag.batches[-1:]
                now=time.monotonic()
                rows=[r for b in shown for r in batch_view(b,now)]
                phases={b['num']:dict(settled=b['settled'],started=b.get('started'),draft=b.get('draft'),
                                      final=b['final'],issue=b.get('issue')) for b in shown}
                view=dict(heartbeat=time.time(),rows=rows,phases=phases,slots=sum(common.slots(ag,k) for k in ag.keys),
                     museLimits=[overnight.limits('muse',i) for i in (1,4)],
                     batches=[b['num'] for b in active],sent=sum(len(b['pushed']) for b in active),
                     note=common.ACTIVITY.get(ag.name,[''])[0],hold=hold,next=ag.wait_until,
                     workers={**{k:dict(busy=ag.busy[k],proxy=proxies[k]) for k in ag.keys},   # the page's alive check
                              **{m:dict(busy=sum(w==m for b in ag.batches for w in b['running'].values())) for m in overnight.MODELS}},
                     batch=ag.batches[-1]['num'] if ag.batches else None,prCap=common.MAX_PRS,
                     draining=os.path.exists(common.STOP),pid=os.getpid())
            overnight.flush_telemetry(view)
        except Exception as e:
            common.log('Agents view: '+str(e)[:120])
        time.sleep(4)
