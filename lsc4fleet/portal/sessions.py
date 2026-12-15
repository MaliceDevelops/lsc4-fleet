"""The agents at work on this PC as the portal shows them (and the map board sends them): harness workers, Codex
and Claude Code sessions, from their processes and their own logs read live, and the `agents` collector that makes
their cards."""
import glob, json, os, re, socket, subprocess, time
from datetime import datetime, timedelta
from lsc4fleet.core import config, pinning
from lsc4fleet.portal import batch_views, page_state, usage_limits


HOME = os.path.expanduser('~').replace('\\', '/')
# One Codex home per ChatGPT account. The desktop app and the CLI share ~/.codex; a second account signs in with
CODEX_HOMES = {'Codex': HOME + '/.codex'}
CLAUDE_HOMES = {'Claude': (HOME + '/.claude', HOME + '/.claude.json')}
# Claude Code keeps a folder's sessions under projects/<the folder's path, every other character a dash>: this folder's
CLAUDE_PROJECT = '/projects/' + re.sub(r'[^A-Za-z0-9]', '-', config.HERE)
LIVE = 120  # seconds: an agent whose log moved this recently is working


def jsonl(lines):
    out = []
    for l in lines:
        try:
            out.append(json.loads(l))
        except ValueError:
            pass  # a line still being written
    return out


class Follow:
    """The whole lines appended to a file since the last read; a partial last line waits for the next one."""

    def __init__(self, path):
        self.path, self.pos, self.rest = path, 0, b''

    def read(self):
        try:
            with open(self.path, 'rb') as f:
                if os.fstat(f.fileno()).st_size < self.pos:  # the file was replaced
                    self.pos, self.rest = 0, b''
                f.seek(self.pos)
                data = f.read()
        except FileNotFoundError:
            return []
        self.pos += len(data)
        *lines, self.rest = (self.rest + data).split(b'\n')
        return [l.decode('utf-8', 'replace') for l in lines if l.strip()]


def midnight():
    return datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def processes():
    if os.name != 'nt':   # macOS/Linux: ps, as Windows' rows look (Name, CommandLine, CreationDate)
        rows = []
        for l in subprocess.run(['/bin/ps', '-axww', '-o', 'lstart=,command='], capture_output=True, text=True,
                                env={'LC_ALL': 'C', 'PATH': '/usr/bin:/bin'}).stdout.splitlines():
            parts = l.split(None, 5)
            if len(parts) < 6:
                continue
            try:
                t0 = time.mktime(time.strptime(' '.join(parts[:5]), '%a %b %d %H:%M:%S %Y'))
            except ValueError:
                continue
            base = os.path.basename(parts[5].split(' ')[0])
            name = 'python.exe' if base.startswith('python') else 'codex.exe' if base == 'codex' else 'ChatGPT.exe' if base == 'ChatGPT' else ''
            if name:
                rows.append({'Name': name, 'CommandLine': parts[5], 'CreationDate': '/Date(%d)/' % int(t0 * 1000)})
        return rows
    q = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe' or Name='codex.exe' or Name='ChatGPT.exe'\" | "
         "Select-Object Name,CommandLine,CreationDate | ConvertTo-Json -Compress")
    out = page_state.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', q], timeout=30, env=pinning.ps_env()).strip()   # (its
    # modules from Windows' own folder only: pinning.ps_env)
    rows = json.loads(out) if out else []
    return [r for r in (rows if isinstance(rows, list) else [rows])]


def harness_workers(ws=None):
    """The settings' workers, read on every call so a new agent or key shows up by itself:
    {worker: (name, lane, port or None, model, logo)}."""
    ws = config.workers() if ws is None else ws
    return {w: (i['agent'].capitalize(), 'key %d' % i['n'] if i['of'] > 1 else '', i['port'], i['model'], i['logo'])
            for w, i in ws.items()}


def port_open(port):
    if not port:
        return True   # a direct API or CLI worker: no proxy to be down
    try:
        socket.create_connection(('127.0.0.1', port), 0.3).close()
        return True
    except OSError:
        return False


def harness_view(events, now, born=0):
    """A harness worker's card from its events.jsonl: rows in progress with every compile's score, recent rows,
    today's and this week's totals. Rows started before `born` (the running process's start) belong to a run that was
    stopped, and rows that logged an error were abandoned: neither is in progress."""
    rows, recent, t0, week = {}, [], midnight(), now - 7 * 86400
    today = {'rows': 0, 'exact': 0, 'tok': [0, 0]}
    weekly = {'rows': 0, 'exact': 0, 'tok': [0, 0], 'tok_paid': [0, 0]}
    for e in events:
        a, what = e.get('addr'), e.get('what')
        if what == 'start':
            rows[a] = {'addr': a, 'n': e.get('n'), 'issue': e.get('issue'), 'started': e['t'], 'seed': e.get('best', -1),
                       'best': max(e.get('best', 0), 0), 'compiles': [], 'last': e['t'], 'tok': [0, 0]}
            continue
        r = rows.get(a)
        if r is None:
            continue  # its start is older than what we read
        if what == 'error':
            del rows[a]
            continue
        r['last'], r['tok'] = e['t'], e.get('tok') or r['tok']
        if what == 'done':
            r.update(done=e['t'], exact=e.get('exact'), score=[e.get('eq'), e.get('tot')], best=e.get('best', r['best']))
            recent.append(rows.pop(a))
            for span, since in ((today, t0), (weekly, week)):
                if e['t'] >= since:
                    span['rows'] += 1
                    span['exact'] += bool(e.get('exact'))
                    span['tok'] = [span['tok'][0] + r['tok'][0], span['tok'][1] + r['tok'][1]]
            if e['t'] >= week and e['t'] >= usage_limits.MUSE_FREE_UNTIL:
                weekly['tok_paid'] = [weekly['tok_paid'][0] + r['tok'][0], weekly['tok_paid'][1] + r['tok'][1]]
        else:
            r['compiles'].append([e.get('round'), e.get('eq'), e.get('tot'), what, e['t']])
            r['best'] = max(r['best'], e.get('best', 0))
    active = sorted((r for r in rows.values() if now - r['last'] < 1800 and r['started'] >= born), key=lambda r: r['started'])
    for r in active:  # rows in progress count toward today's tokens too
        today['tok'] = [today['tok'][0] + r['tok'][0], today['tok'][1] + r['tok'][1]]
    return {'active': active, 'recent': recent[-10:][::-1], 'last': events[-1]['t'] if events else None,
            'today': today, 'week': weekly, 'rl': next((e.get('rl') for e in reversed(events) if e.get('rl')), None)}


def short(s, n=170):
    s = ' '.join(str(s or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def codex_cmd(text):
    """Something readable from a Codex tool call: the command it runs, else its first line of code."""
    m = re.search(r'(?:cmd|command)\s*:\s*(["`\'])(.+?)\1', text or '', re.S)
    if m:
        return short(m.group(2))
    lines = [l for l in (text or '').splitlines() if l.strip() and not l.strip().startswith('//')]
    return short(lines[0]) if lines else ''


RESULT = re.compile(r'[^\n]*(?:\d+/\d+ equal|\bEXACT\b|PRECHECK (?:PASS|FAIL)|\d+ drops?|\bSURVIVED\b)[^\n]*')


def codex_view(lines, v=None):
    """Fold a Codex rollout's lines into its card: folder, busy or not, last command, last result line, tokens."""
    v = v or {'cwd': None, 'busy': False, 'last': None, 'cmd': None, 'said': None, 'result': None, 'tokens': None,
              'model': None, 'id': None}
    for o in jsonl(lines):
        p, t = o.get('payload') or {}, o.get('type')
        pt = p.get('type')
        v['last'] = o.get('timestamp') or v['last']
        if t == 'session_meta':
            v['cwd'], v['id'], v['origin'] = p.get('cwd'), p.get('id'), p.get('originator')
        elif t == 'turn_context':
            v['cwd'], v['model'] = p.get('cwd') or v['cwd'], p.get('model') or v['model']
        elif pt == 'task_started':
            v['busy'] = True
        elif pt in ('task_complete', 'turn_aborted'):
            v['busy'] = False
        elif pt == 'function_call' and p.get('name') != 'wait':
            v['cmd'] = codex_cmd(p.get('arguments'))
        elif pt == 'custom_tool_call':
            v['cmd'] = codex_cmd(p.get('input'))
        elif pt in ('function_call_output', 'custom_tool_call_output'):
            out = p.get('output')
            text = '\n'.join(x.get('text', '') for x in out) if isinstance(out, list) else str(out or '')
            hits = RESULT.findall(text.replace('\\n', '\n'))
            if hits:
                v['result'] = short(hits[-1], 140)
        elif pt == 'message' and p.get('role') == 'assistant':
            v['said'] = short(' '.join(c.get('text', '') for c in p.get('content') or []), 240)
        elif pt == 'token_count' and p.get('info'):
            u = p['info'].get('total_token_usage') or {}
            v['tokens'] = [u.get('input_tokens', 0), u.get('cached_input_tokens', 0), u.get('output_tokens', 0)]
    return v


def claude_view(lines, v=None):
    """Fold a Claude Code session's lines into a Claude card: last tool call, last words, tokens (by message id)."""
    v = v or {'last': None, 'tool': None, 'said': None, 'usage': {}, 'model': None}
    for o in jsonl(lines):
        v['last'] = o.get('timestamp') or v['last']
        m = o.get('message') or {}
        if o.get('type') != 'assistant' or not isinstance(m, dict):
            continue
        v['model'] = m.get('model') or v['model']
        if m.get('usage') and m.get('id'):
            u = m['usage']
            v['usage'][m['id']] = [u.get('input_tokens', 0) + u.get('cache_creation_input_tokens', 0),
                                   u.get('cache_read_input_tokens', 0), u.get('output_tokens', 0)]
        for c in m.get('content') or []:
            if c.get('type') == 'tool_use':
                i = c.get('input') or {}
                v['tool'] = short('%s: %s' % (c.get('name'), i.get('description') or i.get('command') or
                                  i.get('file_path') or i.get('pattern') or ''), 170)
            elif c.get('type') == 'text' and c.get('text', '').strip():
                v['said'] = short(c['text'], 240)
    return v


EVENTS, FOLLOW, VIEWS = {}, {}, {}


def follow(path):
    if path not in FOLLOW:
        FOLLOW[path] = Follow(path)
    return FOLLOW[path].read()


def codex_threads(home, now):
    names = {}
    for o in jsonl(follow(home + '/session_index.jsonl')):
        VIEWS.setdefault(home + '#names', {})[o.get('id')] = o.get('thread_name')
    names = VIEWS.get(home + '#names', {})
    days = {(datetime.now() - timedelta(days=k)).strftime('%Y/%m/%d') for k in (0, 1)}
    files = [p for d in days for p in glob.glob('%s/sessions/%s/rollout-*.jsonl' % (home, d))]
    files = sorted((p for p in files if now - os.path.getmtime(p) < 6 * 3600), key=os.path.getmtime, reverse=True)[:3]
    out = []
    for p in files:
        v = VIEWS[p] = codex_view(follow(p), VIEWS.get(p))
        age = now - os.path.getmtime(p)
        out.append(dict(v, name=names.get(v['id']), age=age, working=v['busy'] and age < 600))
    return out


def created_at(r):
    """Process start (epoch) from PowerShell 5.1's CIM date in JSON, "/Date(1765465200000)/"; 0 when missing."""
    m = re.search(r'Date\((\d+)', str(r.get('CreationDate') or ''))
    return int(m.group(1)) / 1000 if m else 0


def agents():
    now = time.time()
    procs = processes()
    cards, ws = [], config.workers()
    for w, (name, lane, port, model, logo) in harness_workers(ws).items():
        ev = EVENTS.setdefault(w, [])
        ev += jsonl(follow('%s/%s/harness/events.jsonl' % (page_state.STATE_DIR, w)))
        del ev[:-20000]
        mine = lambda r, f: (config.HERE + '/' + f) in (r.get('CommandLine') or '').replace('\\', '/')   # this folder's, not another copy's
        run_ = next((r for r in procs if mine(r, 'scripts/harness.py') and re.search(r'--worker\s+%s\b' % w,
                                                                                     r['CommandLine'])), None)
        fl = None if run_ else next((r for r in procs if mine(r, 'fleet.py') and re.search(r'[=,]%s\b' % w, r['CommandLine'])), None)
        helper = not run_ and not fl and ws[w].get('helps')
        if helper:   # a helper claims nothing: it runs inside the fleet of the agent it helps
            fl = next((r for r in procs if mine(r, 'fleet.py') and re.search(r'--fleet\s+"?%s=' % helper, r['CommandLine'])), None)
        v = harness_view(ev, now, created_at(run_ or fl) if run_ or fl else 0)
        state = 'working' if run_ or fl else 'idle' if port_open(port) else 'offline'
        claim = batch_views.claim_progress(run_['CommandLine'], created_at(run_), ev) if run_ else \
            (fl and batch_views.helper_activity(ws[w]['agent'])) if helper else fl and batch_views.fleet_progress(fl['CommandLine'], w)
        cards.append(dict(v, key=w, name=name, lane=lane, model=model, kind='harness', state=state, port=port,
                          proxy=port_open(port), claim=claim, logo=logo))
    app = any(r.get('Name') == 'ChatGPT.exe' for r in procs) or any(r.get('Name') == 'codex.exe' for r in procs)
    for name, home in CODEX_HOMES.items():
        if not os.path.exists(home + '/auth.json'):
            continue
        threads = codex_threads(home, now)
        state = 'working' if any(t['working'] for t in threads) else 'idle' if app else 'offline'
        cards.append({'key': name, 'name': name, 'kind': 'codex', 'state': state, 'threads': threads,
                      'model': next((t['model'] for t in threads if t['model']), None)})
    for name, (home, _) in CLAUDE_HOMES.items():
        for p in sorted(glob.glob(home + CLAUDE_PROJECT + '/*.jsonl'), key=os.path.getmtime, reverse=True)[:1]:
            v = VIEWS[p] = claude_view(follow(p), VIEWS.get(p))
            age = now - os.path.getmtime(p)
            tok = [sum(x[i] for x in v['usage'].values()) for i in range(3)]
            key = name
            cards.append({'key': key, 'name': key, 'kind': 'claude', 'state': 'working' if age < LIVE else 'idle',
                          'model': v['model'], 'tool': v['tool'], 'said': v['said'], 'last': v['last'], 'tokens': tok})
    return cards
