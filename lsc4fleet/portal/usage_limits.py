"""Limits and spending, once a minute (the usage collector): Codex's and Claude's limits for each signed-in
account, the AWS plan, and Muse's tokens and what they cost after its free period."""
import json, os, subprocess, threading, time
from datetime import datetime, timezone
from lsc4fleet.core import config, pinning
from lsc4fleet.portal import page_state, sessions
from lsc4fleet.matching import cli_limits


MUSE_FREE_UNTIL = datetime(2026, 12, 16, 7, 59, tzinfo=timezone.utc).timestamp()  # muse-ember-1.1 free until 2026-12-15 23:59 PT
MUSE_PRICE = (0.07, 0.35)  # $ per 1M tokens in / out after that (dev.meta.ai pricing, muse-ember-1.1)


def codex_limits(home):
    """Live limits for the account signed in at home, from `codex app-server` (JSON-RPC account/rateLimits/read)."""
    p = subprocess.Popen([pinning.exe('codex'), 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, encoding='utf-8', env=dict(os.environ, CODEX_HOME=home), creationflags=page_state.NOWIN)
    timer = threading.Timer(30, p.kill)
    timer.start()
    try:
        for o in ({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'lsc4-portal', 'version': '1'}}},
                  {'method': 'initialized'}, {'id': 2, 'method': 'account/rateLimits/read'}):
            p.stdin.write(json.dumps(dict(o, jsonrpc='2.0')) + '\n')
        p.stdin.flush()
        for line in p.stdout:
            o = json.loads(line)
            if o.get('id') == 2:
                if 'error' in o:
                    raise RuntimeError(o['error'].get('message'))
                rl = (o.get('result') or {}).get('rateLimits') or {}
                win = lambda w: w and {'pct': w.get('usedPercent'), 'resets': w.get('resetsAt'),
                                       'mins': w.get('windowDurationMins')}
                return {'plan': rl.get('planType'), 'windows': [win(rl.get('primary')), win(rl.get('secondary'))],
                        'credits': rl.get('credits'), 'reached': rl.get('rateLimitReachedType')}
        raise RuntimeError('codex app-server gave no answer')
    finally:
        timer.cancel()
        p.kill()


AWS = {'at': 0, 'v': None}


def aws_plan():
    if time.time() - AWS['at'] > 600:
        AWS['at'] = time.time()
        try:
            r = json.loads(page_state.run(['aws', 'freetier', 'get-account-plan-state', '--region', 'us-east-1', '--output', 'json'],
                               timeout=40))
            c = r.get('accountPlanRemainingCredits') or {}
            AWS['v'] = {'type': r.get('accountPlanType'), 'status': r.get('accountPlanStatus'),
                        'credits': c.get('amount'), 'unit': c.get('unit'), 'expires': r.get('accountPlanExpirationDate')}
        except Exception as e:
            AWS['v'] = {'err': str(e)}
        AWS['v']['read'] = AWS['at']
    return AWS['v']


def claude_limits(home, cfg):
    """One Claude account's 5 h / week use: its status line reading when that is newer, else the cache Claude Code writes when it starts."""
    d = json.load(open(cfg, encoding='utf-8'))
    acct = d.get('oauthAccount')
    if not acct:
        raise FileNotFoundError(cfg)
    at = lambda v: v if v is None or isinstance(v, (int, float)) else datetime.fromisoformat(v).timestamp()
    c = d.get('cachedUsageUtilization') or {}
    ut = c.get('utilization') or {}
    win = lambda w: w and {'pct': w.get('utilization'), 'resets': at(w.get('resets_at'))}
    out = {'plan': (acct.get('organizationType') or '').replace('claude_', '').capitalize(), 'src': 'cache',
           'windows': [win(ut.get('five_hour')), win(ut.get('seven_day'))], 'read': (c.get('fetchedAtMs') or 0) / 1000}
    sl = home + '/portal-statusline.json'
    if os.path.exists(sl) and os.path.getmtime(sl) > out['read']:
        st = json.load(open(sl, encoding='utf-8'))
        rl = st.get('rate_limits') or {}
        win = lambda w: w and {'pct': w.get('used_percentage'), 'resets': at(w.get('resets_at'))}
        out.update(src='status line', windows=[win(rl.get('five_hour')), win(rl.get('seven_day'))], read=os.path.getmtime(sl),
                   model=(st.get('model') or {}).get('display_name'), cost=(st.get('cost') or {}).get('total_cost_usd'))
    return out


def usage():
    now, u = time.time(), {}
    for name, home in sessions.CODEX_HOMES.items():
        if not os.path.exists(home + '/auth.json'):
            continue   # not used on this PC
        try:
            hold = cli_limits.paused({'connect': 'codex-cli'})
            u[name] = {'err': hold} if hold else codex_limits(home)
        except Exception as e:
            u[name] = {'err': str(e)}
    for name, (home, cfg) in sessions.CLAUDE_HOMES.items():
        try:
            u[name] = claude_limits(home, cfg)
        except FileNotFoundError:
            continue   # not used on this PC
        except Exception as e:
            u[name] = {'err': str(e)}
    tok = lambda ws, k: [sum(sessions.harness_view(sessions.EVENTS.get(w, []), now)[k]['tok'][i] for w in ws) for i in (0, 1)]
    ws, agents_ = config.workers(), []
    for a in dict.fromkeys(i['agent'] for i in ws.values()):
        mine = [w for w, i in ws.items() if i['agent'] == a]
        i = ws[mine[0]]
        box = {'name': a, 'model': i['model'], 'connect': i['connect'], 'logo': i['logo'], 'keys': len(mine),
               'today': tok(mine, 'today'), 'week': tok(mine, 'week'),
               'rl': {w: sessions.harness_view(sessions.EVENTS.get(w, []), now)['rl'] for w in mine}}
        if 'api.meta.ai' in (i.get('url') or ''):   # Muse: free for a while, then priced
            paid = [sum(sessions.harness_view(sessions.EVENTS.get(w, []), now)['week']['tok_paid'][k] for w in mine) for k in (0, 1)]
            box.update(free_until=MUSE_FREE_UNTIL, billing='https://dev.meta.ai/billing',
                       cost_week=round((paid[0] * MUSE_PRICE[0] + paid[1] * MUSE_PRICE[1]) / 1e6, 4))
        if 'bedrock/' in json.dumps(i['litellm']):
            box['aws'] = aws_plan()
        agents_.append(box)
    u['agents'] = agents_
    return u
