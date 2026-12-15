"""Agent portal: a local page that shows what your agents are doing, and the settings page that sets them up.

  python -I server.py [--port 8787]    serve http://127.0.0.1:8787 (settings: /settings.html)
  python -I tests/server_checks.py   its checks

Collector threads fill one state dict and GET /api/state returns it; they only read (gh, the agents' own logs).
The settings API (/api/settings and the other POSTs) writes settings.json and keys.json and starts or stops the fleet.
It binds 127.0.0.1, refuses other Host headers, answers /api/* only with this start's pass (X-Portal-Token, from
config.token_file(): only this user can read it), takes POSTs only from its own page (X-Portal header, same Origin),
and never returns a key.
"""
import argparse, collections, contextlib, csv, glob, hashlib, hmac, http.server, io, json, os, re, shutil, socket, statistics, subprocess, sys, threading, time, urllib.request
from datetime import datetime, timedelta, timezone

from lsc4fleet import config
from lsc4fleet import acls, litellm_proxies, pinning, runner, tools_hold
from lsc4fleet import report, worker_view

PAGES = config.HERE + '/portal'   # what it serves; its code stays out of that folder, so no page can fetch it

HOME = os.path.expanduser('~').replace('\\', '/')
TOOLS = config.STATE   # every worker's harness logs and the fleet's state files
REPOS = {'cpp': config.load()['cpp_repo'], 'rust': config.load()['rust_repo']}
# One Codex home per ChatGPT account. The desktop app and the CLI share ~/.codex; a second account signs in with
CODEX_HOMES = {'Codex': HOME + '/.codex'}
CLAUDE_HOMES = {'Claude': (HOME + '/.claude', HOME + '/.claude.json')}
# Claude Code keeps a folder's sessions under projects/<the folder's path, every other character a dash>: this folder's
CLAUDE_PROJECT = '/projects/' + re.sub(r'[^A-Za-z0-9]', '-', config.HERE)
MUSE_FREE_UNTIL = datetime(2026, 12, 16, 7, 59, tzinfo=timezone.utc).timestamp()  # muse-ember-1.1 free until 2026-12-15 23:59 PT
MUSE_PRICE = (0.07, 0.35)  # $ per 1M tokens in / out after that (dev.meta.ai pricing, muse-ember-1.1)
LIVE = 120  # seconds: an agent whose log moved this recently is working
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

S = {'at': {}, 'err': {}, 'alerts': []}
LOCK = threading.Lock()


def run(cmd, timeout=60, env=None):
    r = subprocess.run(pinning.argv(cmd), capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
                       creationflags=NOWIN, env=env)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1][:300] if (r.stderr or r.stdout).strip()
                           else 'exit %d' % r.returncode)
    return r.stdout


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


def my_cpp_code():
    """Functions you added to C++ main that its matches.csv still lists, and their code size (sizes from the Rust repo's
    functions.csv). From the fleet's C++ clone as last fetched: git history, since a PR's file list stops at 100 files."""
    sizes, ME = {}, config.me()
    for d, name in ((config.RN, 'Rust'), (config.WT, 'C++')):
        if not os.path.exists(d + '/.git'):
            raise RuntimeError('no %s clone yet: press "Set up repos" on the settings page' % name)
    for l in run(['git', '-C', config.RN, 'show',
                  'origin/main:rust/docs/function-index/functions.csv']).splitlines()[1:]:
        p = l.split(',', 2)
        if len(p) > 1 and p[1].isdigit():
            sizes[p[0].upper()] = int(p[1])
    added = re.findall(r'^src/([0-9A-Fa-f]{8})\.cpp$', run(['git', '-C', config.WT, 'log', 'origin/main', '--author=[+<]%s@' % ME,
                                                             '--diff-filter=A', '--name-only', '--format=', '--', 'src/'], timeout=120), re.M)
    matched = {l.split(',')[0].upper() for l in run(['git', '-C', config.WT, 'show', 'origin/main:matches.csv']).splitlines()[1:]}
    addrs = {a.upper() for a in added} & matched
    return {'fns': len(addrs), 'bytes': sum(sizes.get(a, 0) for a in addrs), 'unsized': sum(a not in sizes for a in addrs)}


# ---- pull requests ---------------------------------------------------------------------------------------------

def pr_issues(title, body):
    """Issues a PR works on: its Closes/Fixes lines, else the numbers its title starts with ('105, 68: ...')."""
    found = re.findall(r'(?i)\b(?:closes|fixes|resolves)\s+(?:[\w.-]+/[\w.-]+)?#(\d+)', body or '')
    if not found:
        m = re.match(r'\s*(\d+(?:\s*,\s*\d+)*)\s*:', title or '')
        found = re.findall(r'\d+', m.group(1)) if m else []
    return sorted({int(x) for x in found})


def pr_changes(seen, key, prs):
    """[(kind, pr)] for PRs that were open last time and are merged or closed now; updates seen.
    A PR the server first sees already finished raises nothing (it ended before the server was watching)."""
    out = []
    for p in prs:
        k = '%s#%s' % (key, p['number'])
        if seen.get(k) == 'OPEN' and p['state'] in ('MERGED', 'CLOSED'):
            out.append(('merged' if p['state'] == 'MERGED' else 'closed', p))
        seen[k] = p['state']
    return out


def held(p, me):
    """The newest comment on an open PR from someone else since its last commit, or None: the checker's hold or a
    reviewer's question, which the agents never read, so the page and a toast tell you."""
    since = max((c.get('committedDate') or '' for c in p.get('commits') or []), default='')
    later = [c for c in p.get('comments') or [] if (c.get('author') or {}).get('login') != me and c['createdAt'] > since]
    if not later:
        return None
    c = later[-1]
    return {'by': c['author']['login'], 'text': c['body'].strip().split('\n')[0][:300], 'url': c.get('url') or p.get('url')}


TOAST = r'''
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$x = $t.GetElementsByTagName('text')
$x.Item(0).AppendChild($t.CreateTextNode($env:PORTAL_T1)) > $null
$x.Item(1).AppendChild($t.CreateTextNode($env:PORTAL_T2)) > $null
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show([Windows.UI.Notifications.ToastNotification]::new($t))
'''


def toast(title, text):  # the text goes through the environment, never into the script
    if os.name != 'nt':   # macOS: Notification Center, by osascript from the system's own folder (text as arguments, never code)
        if sys.platform == 'darwin':
            subprocess.Popen(['/usr/bin/osascript', '-e', 'on run a', '-e', 'display notification (item 2 of a) with title (item 1 of a)',
                              '-e', 'end run', title, text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    subprocess.Popen([pinning.exe('powershell'), '-NoProfile', '-NonInteractive', '-Command', TOAST], creationflags=NOWIN,
                     env=pinning.ps_env(PORTAL_T1=title, PORTAL_T2=text))


SEEN = {}
NEXT_ID = [int(time.time() * 1000)]  # alert ids keep rising across restarts; the page remembers the last it played


def alert(kind, repo, title, n=None, url=None):
    with LOCK:
        NEXT_ID[0] += 1
        S['alerts'].append({'id': NEXT_ID[0], 'kind': kind, 'repo': repo, 'n': n, 'title': title, 'url': url,
                            't': time.time()})
        del S['alerts'][:-30]
    head = {'merged': 'PR merged', 'closed': 'PR closed without merging', 'held': 'PR held: read the comment'}.get(kind, kind)
    toast('%s: %s #%s' % (head, repo, n) if n else head, title)


def prs():
    fields = 'number,title,state,isDraft,createdAt,mergedAt,closedAt,url,body,headRefName'
    out, ME = {}, config.me()
    for key, repo in REPOS.items():
        rows = json.loads(run(['gh', 'pr', 'list', '-R', repo, '--author', ME, '--state', 'all', '--limit', '30',
                               '--json', fields]))
        have = {r['number'] for r in rows}
        rows += [r for r in json.loads(run(['gh', 'pr', 'list', '-R', repo, '--search', '"Posted for @%s" in:body' % ME,
                                            '--state', 'all', '--limit', '10', '--json', fields]))
                 if r['number'] not in have]
        for r in rows:
            r['issues'] = pr_issues(r['title'], r.pop('body', ''))
        rows.sort(key=lambda r: r['createdAt'], reverse=True)
        for kind, p in pr_changes(SEEN, key, rows):
            alert(kind, key, p['title'], p['number'], p['url'])
        mine = {p['number']: p for p in json.loads(run(['gh', 'pr', 'list', '-R', repo, '--author', ME, '--state', 'open',
                                                        '--limit', '30', '--json', 'number,url,comments,commits']))}
        for r in rows:
            h = r['held'] = held(mine[r['number']], ME) if r['number'] in mine else None
            if h and 'held:' + h['url'] not in SEEN:   # once per comment (again after a restart: it still waits on you)
                SEEN['held:' + h['url']] = 1
                alert('held', key, h['text'], r['number'], h['url'])
        claims = json.loads(run(['gh', 'issue', 'list', '-R', repo, '--assignee', ME, '--state', 'open', '--limit', '20',
                                 '--json', 'number,title,updatedAt,url']))
        out[key] = {'repo': repo, 'prs': rows, 'claims': claims}
    return out


# ---- agents ----------------------------------------------------------------------------------------------------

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
    out = run(['powershell', '-NoProfile', '-NonInteractive', '-Command', q], timeout=30, env=pinning.ps_env()).strip()   # (its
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
            if e['t'] >= week and e['t'] >= MUSE_FREE_UNTIL:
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


def claim_progress(cmdline, created, events):
    """A running harness's way through its --rows file: {total, done, exact, running}, counting only events since the
    process started (an earlier pass over the same rows logged its own done lines). None without a readable rows file."""
    m = re.search(r'--rows\s+"?([^"\s]+)', cmdline)
    if not m:
        return None
    path = m.group(1) if os.path.isabs(m.group(1)) else os.path.join(TOOLS, m.group(1))  # relative to the state folder
    try:
        addrs = {l.split('\t')[1].upper() for l in open(path, encoding='utf-8') if len(l.split('\t')) >= 3}
    except OSError:
        return None
    state = {}
    for e in events:
        if e['t'] >= created and e.get('addr') in addrs and e.get('what') in ('start', 'done'):
            state[e['addr']] = 'running' if e['what'] == 'start' else 'exact' if e.get('exact') else 'done'
    # shortcut: rows harness.py skips (already in matches.csv, or a cached .exact.json) log nothing and never count as done
    n = lambda *k: sum(v in k for v in state.values())
    arg = lambda name, dflt: int((re.search(r'--%s\s+(\d+)' % name, cmdline) or [0, dflt])[1])  # harness.py's defaults
    return {'total': len(addrs), 'done': n('done', 'exact'), 'exact': n('exact'), 'running': n('running'),
            'rounds': arg('rounds', 8), 'passes': arg('passes', 1)}


def fleet_state(path=None):
    """fleet.py's state: one file per fleet process (Muse and Ergo run as two), merged. path: a file or a pattern, for tests."""
    whole = {'_activity': {}}
    for f in glob.glob(path or TOOLS + '/fleet-state-*.json'):
        one = json.load(open(f, encoding='utf-8'))   # OSError / ValueError: the caller's to handle
        whole.update((k, v) for k, v in one.items() if not k.startswith('_'))
        whole['_activity'].update(one.get('_activity') or {})
    return whole


def helper_activity(agent, path=None):
    """A helper's line, which the fleet it helps writes under the helper's agent name."""
    try:
        act = fleet_state(path)['_activity'].get(agent)
    except (OSError, ValueError):
        return None
    return {'activity': act[0], 'since': act[1]} if act else None


def fleet_progress(cmdline, w, path=None):
    """fleet.py's batch for the agent whose --fleet spec lists worker w: the open batch, else the last one."""
    m = next((m for m in re.finditer(r'--fleet\s+"?(\w+)=([\w,]+)', cmdline) if w in m.group(2).split(',')), None)
    try:
        whole = fleet_state(path) if m else {}
        st = whole.get(m.group(1)) if m else None
    except (OSError, ValueError):
        return None
    act = (whole.get('_activity') or {}).get(m.group(1)) if m else None
    b = st and (next((b for b in st if not b['final']), None) or st[-1])
    out = {'activity': act[0], 'since': act[1]} if act else {}
    if not b:
        return out or None
    res = {a: r for a, r in b['results'].items() if r.get('key') == w}  # this key's rows only, not the whole batch
    run = [a for a, k in b['running'].items() if k == w]
    cells = ''.join(('e' if res[a]['exact'] else 'm') if a in res else 'r' for a in sorted([*res, *run], key=lambda a: int(a, 16)))
    order = sorted((r[1] for r in b['rows']), key=lambda a: int(a, 16))
    return dict(out, total=len(b['rows']), done=len(res), exact=sum(r['exact'] for r in res.values()),
                running=len(run), mine=True, cells=cells, rowof={a: order.index(a) + 1 for a in run},
                rounds=8, passes=2, batch=b['num'])  # fleet.py runs harness.work with 8 rounds and 2 passes


def fleet_setup(s=None):
    """Per agent from settings.json: keys, jobs per key, claim size, stop time, and its harness workers (one per key)."""
    s = s or config.load()
    ws = config.workers(s)
    return {a['name']: dict(keys=len(a.get('keys') or []), jobs=worker_view.per_key(a), adaptive=a.get('adaptive') is True, claim=a.get('batch'), stop_at=a.get('stop_at'),
                            workers=[w for w, i in ws.items() if i.get('agent') == a['name']]) for a in s.get('agents', [])}


def fleet_timeline(path=None, setup=None):
    """One strip per fleet agent for the batch headed to its next PR, rows in address order:
    e exact, m miss, r running, q queued. Also its setup and its pace (rows finished in the last 30 min, per hour)."""
    try:
        whole = fleet_state(path)
    except (OSError, ValueError):
        return []
    setup, now = fleet_setup() if setup is None else setup, time.time()
    out = []
    for ag, st in whole.items():
        if ag.startswith('_') or not st:
            continue
        b = next((b for b in st if not b['final']), None) or st[-1]
        if b['final'] and (not b.get('pr') or b.get('settled')):
            continue   # closed out: released with no PR (Ergo's batch 9), or settled into its PR (OpenCode's #523)
        res, run = b['results'], b['running']
        rows = sorted(b['rows'], key=lambda r: int(r[1], 16))
        cells = ''.join(('e' if res[r[1]]['exact'] else 'm') if r[1] in res else 'r' if r[1] in run else 'q' for r in rows)
        tips = [[r[1], r[2], res[r[1]].get('key') if r[1] in res else run.get(r[1]),
                 res[r[1]].get('score') if r[1] in res else None] for r in rows]  # addr, bytes, key, score
        act = (whole.get('_activity') or {}).get(ag)
        # the batch's clock, from the keys' harness events: its first row starting, and once it is final, its last row ending
        # only rows begun in this batch, at their latest start: a retried row's first try (days back) is a past batch's
        here, last = set(res) | set(run), {}
        for ev in list(EVENTS.values()):
            for e in ev:
                if e.get('what') in ('start', 'done') and e.get('addr') in here:
                    last[e['addr'], e['what']] = max(last.get((e['addr'], e['what']), 0), e['t'])
        ts = [(t, w) for (a, w), t in last.items()]
        su = setup.get(ag) or {}
        done = [e for w in su.get('workers', []) for e in list(EVENTS.get(w, [])) if e.get('what') == 'done' and now - e['t'] < 1800]
        out.append({'keys': su.get('keys'), 'jobs': su.get('jobs'), 'adaptive': su.get('adaptive'), 'claim': su.get('claim'), 'stop_at': su.get('stop_at'),
                    'pace': 2 * len(done), 'pace_exact': 2 * sum(bool(e.get('exact')) for e in done),'agent': ag, 'started': min((t for t, w in ts if w == 'start'), default=None),
                    'ended': max((t for t, w in ts if w == 'done'), default=None) if b['final'] else None, 'batch': b['num'], 'issue': b.get('issue'), 'pr': b.get('pr'), 'final': b['final'],
                    'cells': cells, 'tips': tips, 'activity': act[0] if act else None, 'bytes': sum(r[2] for r in b['rows']),
                    'exact_bytes': sum(r[2] for r in b['rows'] if res.get(r[1], {}).get('exact'))})
    return out


def score_ratio(score):
    """'8/10' (equal words / target words) -> 0.8; None for '-', '' or anything else."""
    eq, _, total = str(score or '').partition('/')
    return int(eq) / int(total) if eq.isdigit() and total.isdigit() and int(total) else None


def batch_history(path=None, keep=10, near=10):
    """The Agents page's two history cards, per agent: `done`, its last `keep` settled batches (newest first) with their
    PR and numbers, and `near`, the current batch's misses that got closer than any earlier try of the same row
    (closest first, at most `near`). Reads the state file once; the collector runs it once a minute."""
    try:
        whole = fleet_state(path)
    except (OSError, ValueError):
        return {}
    out = {}
    for agent, batches in whole.items():
        if agent.startswith('_') or not batches:
            continue
        done = []
        for b in [b for b in batches if b.get('settled')][-keep:][::-1]:
            res = b['results']
            done.append(dict(num=b['num'], pr=b.get('pr'), rows=len(b['rows']),
                             exact=sum(1 for r in res.values() if r.get('exact')),
                             bytes=sum(r[2] for r in b['rows']),
                             exact_bytes=sum(r[2] for r in b['rows'] if res.get(r[1], {}).get('exact')),
                             released=len(b.get('released') or []), started=b.get('started')))
        current = next((b for b in reversed(batches) if not b.get('settled')), None)
        misses = []
        if current:
            before = {}   # each row's best score from the batches before this one
            for b in batches:
                if b is current:
                    break
                for a, r in b['results'].items():
                    ratio = score_ratio(r.get('score'))
                    if ratio is not None and (a not in before or ratio > score_ratio(before[a])):
                        before[a] = r['score']
            size = {r[1]: r[2] for r in current['rows']}
            for a, r in current['results'].items():
                now, was = score_ratio(r.get('score')), score_ratio(before.get(a))
                if r.get('exact') or not now or (was is not None and now <= was):
                    continue   # a match, no score yet, or no closer than an earlier try
                misses.append(dict(addr=a, bytes=size.get(a, 0), score=r['score'], before=before.get(a)))
            misses.sort(key=lambda m: (-score_ratio(m['score']), m['addr']))
        out[agent] = dict(repo=REPOS['cpp'], done=done, near=misses[:near])
    return out


def created_at(r):
    """Process start (epoch) from PowerShell 5.1's CIM date in JSON, "/Date(1765465200000)/"; 0 when missing."""
    m = re.search(r'Date\((\d+)', str(r.get('CreationDate') or ''))
    return int(m.group(1)) / 1000 if m else 0


def agents():
    now = time.time()
    procs = processes()
    cmdlines = [r.get('CommandLine') or '' for r in procs]
    cards, ws = [], config.workers()
    for w, (name, lane, port, model, logo) in harness_workers(ws).items():
        ev = EVENTS.setdefault(w, [])
        ev += jsonl(follow('%s/%s/harness/events.jsonl' % (TOOLS, w)))
        del ev[:-20000]
        mine = lambda r, f: (config.HERE + '/' + f) in (r.get('CommandLine') or '').replace('\\', '/')   # this folder's, not another copy's
        run_ = next((r for r in procs if mine(r, 'harness.py') and re.search(r'--worker\s+%s\b' % w, r['CommandLine'])), None)
        fl = None if run_ else next((r for r in procs if mine(r, 'fleet.py') and re.search(r'[=,]%s\b' % w, r['CommandLine'])), None)
        helper = not run_ and not fl and ws[w].get('helps')
        if helper:   # a helper claims nothing: it runs inside the fleet of the agent it helps
            fl = next((r for r in procs if mine(r, 'fleet.py') and re.search(r'--fleet\s+"?%s=' % helper, r['CommandLine'])), None)
        v = harness_view(ev, now, created_at(run_ or fl) if run_ or fl else 0)
        state = 'working' if run_ or fl else 'idle' if port_open(port) else 'offline'
        claim = claim_progress(run_['CommandLine'], created_at(run_), ev) if run_ else \
            (fl and helper_activity(ws[w]['agent'])) if helper else fl and fleet_progress(fl['CommandLine'], w)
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


def near_misses():
    """Rows any harness worker got to 85% or more without an exact match, and still unmatched on main."""
    matched = {l.split(',')[0].upper() for l in run(['gh', 'api', 'repos/%s/contents/matches.csv' % REPOS['cpp'], '-H',
                                                      'Accept: application/vnd.github.raw']).splitlines()[1:]}
    best = {}
    for w in harness_workers():
        p = '%s/%s/harness/results.tsv' % (TOOLS, w)
        for l in open(p, encoding='utf-8').read().splitlines() if os.path.exists(p) else []:
            c = l.split('\t')
            m = re.match(r'(\d+)/(\d+)$', c[3]) if len(c) > 3 else None
            if m and int(m[2]) and c[1].upper() not in matched:
                r = int(m[1]) / int(m[2])
                if r > best.get(c[1].upper(), (0,))[0]:
                    best[c[1].upper()] = (r, '%s/%s' % (m[1], m[2]), w, c[0])
    rows = sorted(([a, *v] for a, v in best.items() if 0.85 <= v[0] < 1), key=lambda x: -x[1])
    return rows[:15]


SIZES = [(0, 32, 'up to 32 B'), (33, 64, '33-64 B'), (65, 128, '65-128 B'), (129, 192, '129-192 B'), (193, 256, '193-256 B'),
         (257, 512, '257-512 B'), (513, 1024, '513 B-1 KB'), (1025, 2048, '1-2 KB'), (2049, 4096, '2-4 KB'), (4097, None, 'over 4 KB')]


def by_size(index, matched, results, spans, held=None):
    """Every function with code, by size: how many, how many matched on C++ main, and Muse's record there (each row's
    latest try: matched or not, compiles, minutes from its first event to its last). `index` is functions.csv's text,
    `results` the batches' results oldest first, `spans` address -> seconds, `held` holders.py's address -> who holds it."""
    rows = [(r['address'].upper(), int(r['size'] or 0)) for r in csv.DictReader(io.StringIO(index))
            if r['status'] != 'not code' and not r['status'].startswith('part of')]
    last = {}
    for res in results:
        last.update(res)
    out = []
    for lo, hi, label in SIZES:
        mine = [(a, n) for a, n in rows if lo <= n and (hi is None or n <= hi)]
        tried = [last[a] for a, _ in mine if a in last]
        mins = [spans[a] / 60 for a, _ in mine if a in last and a in spans]
        out.append({'label': label, 'hi': hi, 'total': len(mine), 'bytes': sum(n for _, n in mine),
                    'matched': sum(a in matched for a, _ in mine), 'matched_bytes': sum(n for a, n in mine if a in matched),
                    'held': dict(collections.Counter(held[a] for a, _ in mine if a not in matched and a in held)) if held else None,
                    'muse': {'tried': len(tried), 'exact': sum(bool(r.get('exact')) for r in tried),
                             'compiles': statistics.median(r.get('runs') or 0 for r in tried),
                             'minutes': round(statistics.median(mins), 1) if mins else None} if tried else None})
    return out


HELD = {'t': 0, 'v': None}   # holders.py reads every open issue (about 35 s): at most once every 5 min (you, 12-15)


def holders():
    """holders.py's answer, or None. It runs the Rust repo's nextbatch.py, so as Dry run: never while that repo's tools/ waits
    for your OK, never while a fleet claim checks the clone out, and with git and gh only where you OK'd them."""
    if time.time() - HELD['t'] >= 300:
        if 'rust' in tools_hold.tools_held():   # no 15-minute wait: the next refresh after your OK runs it
            HELD['v'] = None
            return None
        HELD['t'] = time.time()
        from lsc4fleet import claiming, common
        try:
            with common.RN_LOCK, common.flock('fleet-rn', claiming.CLAIM_STALE), tools_hold.rust_stage() as (root, env, _):
                HELD['v'] = json.loads(run([config.PY, '-I', config.HERE + '/holders.py', root], timeout=300, env=env))
            with LOCK:
                S['err'].pop('holders', None)
        except Exception as e:   # by size goes on without it; the page says why until a read works
            HELD['v'] = None
            with LOCK:
                S['err']['holders'] = '%s: %s' % (type(e).__name__, e)
    return HELD['v']


def sizes():
    index = run(['git', '-C', config.RN, 'show', 'origin/main:rust/docs/function-index/functions.csv'])
    matched = {l.split(',')[0].upper() for l in run(['gh', 'api', 'repos/%s/contents/matches.csv' % REPOS['cpp'], '-H',
                                                      'Accept: application/vnd.github.raw']).splitlines()[1:]}
    st = '%s/fleet-state-muse.json' % TOOLS
    results = [b['results'] for b in json.load(open(st, encoding='utf-8')).get('muse', [])] if os.path.exists(st) else []
    span = {}   # address -> (first, last) event time of its latest run on any Muse key
    for f in glob.glob('%s/muse*/harness/events.jsonl' % TOOLS):
        seen = {}
        for l in open(f, encoding='utf-8', errors='replace'):
            try:
                e = json.loads(l)
            except ValueError:
                continue
            a, t = (e.get('addr') or '').upper(), e.get('t') or 0
            if a:
                t0 = seen.get(a, (t, t))[0]
                seen[a] = (min(t0, t), max(seen.get(a, (t, t))[1], t))
        for a, v in seen.items():
            if v[1] > span.get(a, (0, 0))[1]:
                span[a] = v
    return by_size(index, matched, results, {a: v[1] - v[0] for a, v in span.items()}, holders())


# ---- usage -----------------------------------------------------------------------------------------------------

def codex_limits(home):
    """Live limits for the account signed in at home, from `codex app-server` (JSON-RPC account/rateLimits/read)."""
    p = subprocess.Popen([pinning.exe('codex'), 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, encoding='utf-8', env=dict(os.environ, CODEX_HOME=home), creationflags=NOWIN)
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
            r = json.loads(run(['aws', 'freetier', 'get-account-plan-state', '--region', 'us-east-1', '--output', 'json'],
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
    for name, home in CODEX_HOMES.items():
        if not os.path.exists(home + '/auth.json'):
            continue   # not used on this PC
        try:
            u[name] = codex_limits(home)
        except Exception as e:
            u[name] = {'err': str(e)}
    for name, (home, cfg) in CLAUDE_HOMES.items():
        try:
            u[name] = claude_limits(home, cfg)
        except FileNotFoundError:
            continue   # not used on this PC
        except Exception as e:
            u[name] = {'err': str(e)}
    tok = lambda ws, k: [sum(harness_view(EVENTS.get(w, []), now)[k]['tok'][i] for w in ws) for i in (0, 1)]
    ws, agents_ = config.workers(), []
    for a in dict.fromkeys(i['agent'] for i in ws.values()):
        mine = [w for w, i in ws.items() if i['agent'] == a]
        i = ws[mine[0]]
        box = {'name': a, 'model': i['model'], 'connect': i['connect'], 'logo': i['logo'], 'keys': len(mine),
               'today': tok(mine, 'today'), 'week': tok(mine, 'week'),
               'rl': {w: harness_view(EVENTS.get(w, []), now)['rl'] for w in mine}}
        if 'api.meta.ai' in (i.get('url') or ''):   # Muse: free for a while, then priced
            paid = [sum(harness_view(EVENTS.get(w, []), now)['week']['tok_paid'][k] for w in mine) for k in (0, 1)]
            box.update(free_until=MUSE_FREE_UNTIL, billing='https://dev.meta.ai/billing',
                       cost_week=round((paid[0] * MUSE_PRICE[0] + paid[1] * MUSE_PRICE[1]) / 1e6, 4))
        if 'bedrock/' in json.dumps(i['litellm']):
            box['aws'] = aws_plan()
        agents_.append(box)
    u['agents'] = agents_
    return u


# ---- serving ---------------------------------------------------------------------------------------------------

def every(name, secs, fn):
    def loop():
        while True:
            t0, wait = time.time(), secs
            try:
                v = fn()
                with LOCK:
                    S[name], S['at'][name] = v, time.time()
                    S['err'].pop(name, None)
            except Exception as e:
                with LOCK:
                    S['err'][name] = '%s: %s' % (type(e).__name__, e)
                wait = min(secs, 60)   # a failed read (no clone yet, gh signed out) tries again within a minute
            time.sleep(max(1.0, wait - (time.time() - t0)))
    threading.Thread(target=loop, name=name, daemon=True).start()


# ---- settings ------------------------------------------------------------------------------------------------

def check_line(r):
    """One row of config.check (item, ok or None, detail) as the job's log has it; settings.js reads these lines."""
    return '\u2026 ' + r[0] if r[1] is None else '%s %s  %s' % ('ok' if r[1] else 'NO', r[0], r[2])


HELP = {'close': (1, 50, 'close misses only'), 'close_pct': (0, 99, 'or at least matched'), 'group': (1, 10, 'functions per conversation'), 'turns': (1, 30, 'replies per conversation'),
        'keep': (0, 95, 'keep of the 5-hour limit'), 'keep_week': (0, 95, 'keep of the weekly limit')}   # an agent that `helps` another: helper.py
NAME = re.compile(r'^[a-z][a-z0-9]{0,15}$')   # agent names go into worker names, folder names and branch names
STOP = config.STATE + '/fleet.stop'   # fleet.py's: finish the batches in hand and claim no more
JOBS = {}   # long settings-page jobs (setup, check, dry run): name -> {'running', 'log', 'result'}


HIDDEN = config.STATE + '/hidden.json'   # warning boxes at the settings page's top you hid: box -> box_key of what it said


def box_key(x):
    return hashlib.sha256(json.dumps(x).encode()).hexdigest()[:16]


def hidden_now():
    try:
        with open(HIDDEN, encoding='utf-8') as f:
            h = json.load(f)
    except (OSError, ValueError):
        return {}
    return h if isinstance(h, dict) else {}


def hide(box, key, on):
    """Hide (on) a warning box at the settings page's top, or show it again, on this PC (any browser): kept with what it
    said (box_key), so it shows again by itself once that changes."""
    h = {k: v for k, v in hidden_now().items() if k != box}
    config.write(HIDDEN, dict(h, **{box: key}) if on else h)


def acl_view(s):
    """The warning boxes at the settings page's top: this app's folder, code or keys that other accounts on this PC can
    change (said plainly, with the fix), and what Codex and OpenCode each wait for (an admin's step or your OK), each
    only while an enabled agent uses it. keys: each box's box_key; hidden: the ones you hid, as they say now (the folders
    box: while your OK covers what it lists, so a file this app makes in a folder you OK'd doesn't open it again)."""
    used = {a.get('connect', '')[:-4] for a in s['agents'] if a.get('enabled', True) and a.get('connect', '').endswith('-cli')}
    v = {'open': (o := acls.acl_open()), 'ok': acls.acl_ok(o), 'home': os.path.expanduser('~'),
         'policy': {n: w for n in pinning.SETTINGS if n in used and pinning.find(n) and (w := acls.policy(n))}}
    v['keys'] = dict({n: box_key(w) for n, w in v['policy'].items()}, **({'acl': box_key(o)} if o else {}))
    h = hidden_now()
    v['hidden'] = sorted(b for b, k in v['keys'].items() if (h.get(b) == k if b != 'acl' else b in h and v['ok']))
    return v


def settings_view():
    """The settings for the page: key names only, never a key."""
    s = config.load()
    try:
        me = config.me()
    except Exception as e:
        me = None
    try:   # where the fleet pushes batch branches (common.fork): '' the C++ repo, else your fork; None: gh didn't say
        push = '' if config.can_push(s['cpp_repo']) else '%s/%s' % (me, s['cpp_repo'].split('/')[-1])
    except Exception:
        push = None
    try:   # git changed since you OK'd it (pinning.exe): the page still shows, with that OK at its top
        tools = report.tools_change(s)
    except RuntimeError:
        tools = {}
    ks = config.keys()
    for a in s['agents']:
        a['keys'] = [{'name': k, 'set': bool(ks.get(k))} for k in a.get('keys', [])]
    names, kn = {a['name'] for a in s['agents']}, {k['name'] for a in s['agents'] for k in a['keys']}
    return {'settings': s, 'presets': config.PRESETS, 'me': me, 'push': push, 'jobs': JOBS, 'running': fleet_running(),
            # the map's asks: OK them here (an agent's that is gone, nothing)
            'wait': {k: report.shown(x) for k, x in report.waits().items() if k in names or k[4:] in names and k.startswith('cli_')
                     or k[3:] in names and k.startswith('lm_') or k[6:] in names and k.startswith('model_')
                     or k.startswith(('add_', 'pair_')) or k.startswith('addkey_') and x.get('agent') in names
                     or k[5:] in kn and k.startswith('drop_') or k in ('cpp_repo', 'rust_repo', 'portal_port', 'path_xdk', 'path_image')},
            'tools': tools,   # the team's tools/ changed since you OK'd it: the fleet waits for your OK here
            'acl': acl_view(s),   # the warning boxes: folders others can change, what Codex and OpenCode wait for
            'map': report.map_state()}   # this PC's sign-in to the map (never its token), and its lock's fingerprint


def map_wait(name, ok, seen=None):
    """OK (or No) on this page for one of the map's asks (report.waits): it is done only now, as asked then. An OK
    carries the ask as the page showed it; one the map changed since is refused, so the OK can't approve what wasn't shown."""
    w, s = report.waits(), config.load()
    x = w.pop(name, None)
    if x and ok and report.shown(x) != seen:
        raise ValueError('that ask changed since this page showed it: look at it again')
    if x and name.startswith('pair_'):   # a PC paired as you after this one: OK or No goes to the map, both ways
        try:
            report.pair_ok(x['id'], ok)
        except RuntimeError as e:   # the ask stays; try again
            raise ValueError(str(e)) from None
        return report.waits(w)
    if x and ok and name in ('cpp_repo', 'rust_repo', 'portal_port'):
        save_settings({name: x['value']})
    elif x and ok and name in ('path_xdk', 'path_image'):
        save_settings({name[5:]: x['value']})
    elif x and ok and name.startswith('drop_'):   # a key removed, as the map asked
        config.drop_key(x['agent'], x['key'])
    elif x and ok and name.startswith('add_'):   # an AI app on this PC, added as the map asked
        save_settings({'agents': report.add_agent(s['agents'], config.PRESETS, x['preset'])[0]})
    elif x and ok and name.startswith('addkey_'):   # a key typed on the map, locked to this PC: opened and saved only now
        a = next((a for a in s['agents'] if a['name'] == x['agent']), None)
        if not a or report.dest(a) != x['to'] or report.model(a) != x['model']:
            raise ValueError("%s's address or model changed since the map sent that key: press No, and type it again" % x['agent'])
        o = report.unseal(x['kid'], x['ct'])
        if not isinstance(o, dict) or o.get('agent') != a['name'] or o.get('to') != x['to'] or not isinstance(o.get('key'), str):
            raise ValueError('that key did not open: press No, and type it again')
        config.add_key(a['name'], o['key'])
    elif x and ok and name.startswith('model_'):   # an agent with keys: its new model, as the map asked
        a = next((a for a in s['agents'] if a['name'] == name[6:]), None)
        if not a:
            raise ValueError('%s is gone' % name[6:])
        if report.dest(dict(a, api_model=x['api_model'])) != report.dest(a):   # where its keys go: only its card here changes that
            raise ValueError("that model would send %s's keys elsewhere now: change it in its card here" % a['name'])
        save_settings({'agents': [dict(b, api_model=x['api_model']) if b is a else b for b in s['agents']]})
    elif x and ok:   # an agent's new connection (cli_<name>), LiteLLM model (lm_<name>) or address (<name>)
        n = name.removeprefix('cli_') if name.startswith('cli_') else name.removeprefix('lm_')
        a = next((a for a in s['agents'] if a['name'] == n), None)
        if not a:
            raise ValueError('%s is gone' % n)
        if a.get('keys'):
            raise ValueError('%s has keys now: change it in its card here' % a['name'])
        new = {'connect': x['connect']} if name.startswith('cli_') else {k: x[k] for k in ('connect', 'litellm_model', 'api_model') if k in x} \
            if name.startswith('lm_') else {'base_url': x['base_url']}
        if name.startswith('lm_') and 'route' in x and report.route(dict(a, **new)) != x['route']:   # its card changed since
            raise ValueError("%s's LiteLLM route would not be %s now: look at it again" % (n, x['route'] or '(none)'))
        save_settings({'agents': [dict(b, **new) if b is a else b for b in s['agents']]})
    report.waits(w)


RUNNING = [0, [], {}]   # when read, what, and since when each runs: the settings page polls every 2 s, PowerShell takes about one


def fleet_running():
    """Agents whose fleet process runs (fleet.py --status's view, from this portal's process list)."""
    if time.time() - RUNNING[0] < 5:
        return RUNNING[1]
    try:
        procs = processes()
    except Exception:
        return []
    out, since = [], {}
    for r in procs:
        c = (r.get('CommandLine') or '').replace('\\', '/')
        m = re.search(r'--fleet\s+"?(\w+)=', c)
        if m and config.HERE + '/fleet.py' in c:
            out.append(m.group(1))
            since[m.group(1)] = max(since.get(m.group(1), 0), created_at(r))
    RUNNING[:] = [time.time(), sorted(set(out)), since]
    return RUNNING[1]


def save_settings(new):
    """Paths and agents from the page; each agent keeps the key names stored for it (keys change only through /api/key)."""
    s, old = config.load(), {a['name']: a for a in config.load()['agents']}
    for k in ('cpp_repo', 'rust_repo', 'xdk', 'image'):
        if k in new:
            s[k] = str(new[k]).strip().strip('"').replace('\\', '/')
    for k in ('portal_port', 'max_prs'):
        if str(new.get(k, '')).strip():
            s[k] = int(new[k])
    if 'report_to_map' in new:   # report.py reads it every 3 s: no restart
        s['report_to_map'] = new['report_to_map'] is True
    if 'agents' in new:
        agents, seen = [], set()
        for a in new['agents']:
            name = str(a.get('name', '')).strip().lower()
            if not NAME.match(name) or name in seen:
                raise ValueError('agent name "%s": use 1-16 lowercase letters and digits, starting with a letter, each name once' % name)
            if a.get('connect') not in ('direct', 'litellm', 'claude-cli', 'codex-cli', 'opencode-cli', 'agy-cli'):
                raise ValueError('agent %s: unknown connection %r' % (name, a.get('connect')))
            seen.add(name)
            b = {k: a[k] for k in ('preset', 'connect', 'base_url', 'api_model', 'model', 'litellm_model', 'litellm_params',
                                   'max_tokens', 'jobs', 'batch', 'enabled', 'helps', 'loop', 'runs', 'early_stop', 'max_bytes', 'pr_rows', 'ramp', 'rolling', 'share_near', 'near_pct', 'overnight', 'adaptive', 'stream', 'effort', 'usd_per_hour', *HELP) if k in a}
            if b.get('loop') != 'search':
                b.pop('loop', None)   # harness.py's own loop
            if b.get('adaptive') is not True or b['connect'].endswith('-cli'):
                b.pop('adaptive', None)   # `jobs` rows at once
            if b.get('rolling') is not True:
                b.pop('rolling', None)   # one claim and one PR per batch
            if b.get('share_near') is not True:
                b.pop('share_near', None)   # misses stay on this PC
            if b.get('overnight') is not True or name != 'muse':
                b.pop('overnight', None)   # the fleet's own loop, no Claude
            if b.get('stream') is not True:
                b.pop('stream', None)
            if b.get('effort') not in ('low', 'medium', 'high', 'max'):
                b.pop('effort', None)   # not sent
            if str(b.get('usd_per_hour', '')).strip():
                b['usd_per_hour'] = float(b['usd_per_hour'])
                if not 0 <= b['usd_per_hour'] < 1e6:
                    raise ValueError('agent %s: dollars an hour takes a number, 0 for no limit' % name)
            else:
                b.pop('usd_per_hour', None)
            b['helps'] = str(b.get('helps') or '').strip().lower()
            if b['helps'] and (b['helps'] == name or not NAME.match(b['helps'])):
                raise ValueError('agent %s: "helps" takes another agent\'s name, or nothing' % name)
            if not b['helps']:
                del b['helps']
            for k in ('jobs', 'batch', 'max_tokens', 'runs', 'early_stop', 'max_bytes', 'pr_rows', 'ramp', *HELP):
                if str(b.get(k, '')).strip():
                    b[k] = int(b[k])
                else:
                    b.pop(k, None)   # an empty box means the default
            if not 0 <= b.get('runs', 0) <= 1000:
                raise ValueError('agent %s: tries per function takes a number up to 1000, or nothing' % name)
            if not 0 <= b.get('early_stop', 0) <= 1000:
                raise ValueError('agent %s: stop early takes a number of tries up to 1000, or nothing' % name)
            if not 0 <= b.get('max_bytes', 0) <= 100000:
                raise ValueError('agent %s: biggest function takes a number of bytes up to 100000, or nothing' % name)
            if not 0 <= b.get('pr_rows', 0) <= 200:
                raise ValueError('agent %s: matches per PR takes a number up to 200, or nothing' % name)
            if not 0 <= b.get('ramp', 0) <= 60:
                raise ValueError('agent %s: ramp up on start takes a number of minutes up to 60 (0: off), or nothing for %d' % (name, config.RAMP))
            if str(b.get('near_pct', '')).strip():   # a whole percent, 1 to 100; empty: 80
                if isinstance(b['near_pct'], bool) or not re.fullmatch(r'\d{1,3}', str(b['near_pct']).strip()) or not 1 <= int(b['near_pct']) <= 100:
                    raise ValueError('agent %s: share near misses at or above takes a whole percent from 1 to 100, or nothing' % name)
                b['near_pct'] = int(b['near_pct'])
            else:
                b.pop('near_pct', None)
            for k, (lo, hi, what) in HELP.items():
                if not lo <= b.get(k, lo) <= hi:
                    raise ValueError('agent %s: %s takes a number from %d to %d, or nothing' % (name, what, lo, hi))
            b.update(name=name, keys=old.get(name, {}).get('keys', []))
            for k in ('stop_at', 'runs', 'early_stop', 'max_bytes', 'pr_rows', 'ramp', 'near_pct', 'local_tries', *HELP):   # set by hand (fleet.py past_stop, search.py), or a page from before `runs` and the ones after it: keep them
                if k in old.get(name, {}) and not (k in ('runs', 'early_stop', 'max_bytes', 'pr_rows', 'ramp', 'near_pct', *HELP) and k in a):
                    b[k] = old[name][k]
            agents.append(b)
        s['agents'] = agents
    config.save(s)


def run_job(name, fn):
    """Run fn(say) in the background; the page polls /api/settings and shows its log lines as they come."""
    if JOBS.get(name, {}).get('running'):
        return
    j = JOBS[name] = {'running': True, 'log': [], 'result': None, 'started': time.time()}

    def go():
        try:
            j['result'] = fn(lambda line: j['log'].append(config.scrub(line)))
        except Exception as e:
            j['log'].append(config.scrub('error: %s' % e))
        j['running'] = False
    threading.Thread(target=go, daemon=True).start()


def test_agent(name, say):
    """One tiny request to the agent's first worker, through the same code the fleet uses."""
    from lsc4fleet import harness
    harness.BACKENDS.clear()
    harness.BACKENDS.update(config.workers())
    w = next((w for w, i in harness.BACKENDS.items() if i['agent'] == name), None)
    if not w:
        raise RuntimeError('%s is not enabled or has no key yet' % name)
    i = harness.BACKENDS[w]
    if i['port'] and not port_open(i['port']):
        argv, d, env = litellm_proxies.proxy_argv(w, i)
        say('starting its LiteLLM proxy on :%d (the first start downloads LiteLLM, up to a few minutes)' % i['port'])
        runner.launch(argv, d, d + '/proxy.log', env)
        for _ in range(120):
            if port_open(i['port']):
                break
            time.sleep(2)
        else:
            raise RuntimeError('the proxy did not answer; read state/%s/proxy.log' % w)
    say('asking %s (%s) for one word' % (w, i['model']))
    t0, usage = time.time(), [0, 0]
    reply = harness.ask(w, [{'role': 'user', 'content': 'Reply with the single word: ok'}], usage)
    say('answered in %.1f s: %r (%d tokens in, %d out)' % (time.time() - t0, reply.strip()[:80], *usage))
    return True


def dry_run(name, say):
    """nextbatch's own pick for this agent, posting nothing: shows the rows it would claim, or why it refuses."""
    i = next((i for i in config.workers().values() if i['agent'] == name), None)
    if not i:
        raise RuntimeError('%s is not enabled' % name)
    from lsc4fleet import claiming, common   # the Rust clone is the fleets' too: a claim's fetch and checkout never run while this one does
    if os.path.exists(common.T + '/fleet-rn.lock'):
        say("waiting for the fleet's claim to finish (it holds the Rust repo's clone)")
    with common.RN_LOCK, common.flock('fleet-rn', claiming.CLAIM_STALE):
        say('git fetch of the Rust repo, then nextbatch reads every open C++ issue (about a minute)')
        config.git('fetch', '-q', 'origin', 'main', cwd=config.RN)
        if held := tools_hold.tools_held():   # the team changed tools/: none of it runs until you OK it on this page
            say("not run: the %s tools/, HOW-TO-MATCH.md or matches.csv flags changed since you OK'd them. OK them at the top of this page first." % ' and '.join(
                {'cpp': "C++ repo's", 'rust': "Rust repo's"}[w] for w in held))
            return False
        config.git('checkout', '-q', '--detach', 'origin/main', cwd=config.RN)
        r = subprocess.run([config.PY, '-I', config.RN + '/tools/nextbatch.py', '--cpp', '--count', '20', '--agent', name, '--model=' + i['model'],
                            '--dry-run'], cwd=config.HERE, capture_output=True, text=True, encoding='utf-8', errors='replace',
                           timeout=1200, creationflags=NOWIN, env=pinning.tool_env())   # (gh and git by name: see claiming.claim_rows)
    for l in (r.stdout + r.stderr).strip().splitlines()[-40:]:
        say(l)
    return r.returncode == 0


def acl_held(what):
    """Raises when others on this PC can change this app's folder, code, keys or state and this page hasn't OK'd that:
    every job (Check setup's test compile runs the clone's tools/match.py), Start and restart, from here or the map."""
    if (o := acls.acl_open()) and not acls.acl_ok(o):
        raise ValueError("%s: other accounts on this PC can change this app's folder, code, keys or state. "
                         "Fix that (the top of this PC's settings page says how), or press OK there once." % what)


def fleet_cmd(*args):
    r = subprocess.run([config.PY, '-I', config.HERE + '/fleet.py', *args], capture_output=True, text=True, encoding='utf-8',
                       errors='replace', timeout=120, creationflags=NOWIN)
    return (r.stdout + r.stderr).strip()


TOKEN = ['']   # this start's pass (main() makes it); every /api/* call carries it
NOPASS = "this page doesn't have this start's pass: open it with start.cmd (or python -I fleet.py --portal --open)"


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, '.js': 'text/javascript',
                      '.json': 'application/json', '.svg': 'image/svg+xml'}

    def __init__(self, *a, **k):
        super().__init__(*a, directory=PAGES, **k)

    def local(self):
        return (self.headers.get('Host') or '').rsplit(':', 1)[0] in ('127.0.0.1', 'localhost')

    def passed(self):
        """Any program on this PC can reach 127.0.0.1, another user's too: /api/* answers only with this start's pass."""
        return bool(TOKEN[0]) and hmac.compare_digest((self.headers.get('X-Portal-Token') or '').encode(), TOKEN[0].encode())

    def send_json(self, obj, code=200):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.local():
            return self.send_error(403)  # only this PC's own browser, never a page that rebinds a name to us
        path = self.path.split('?')[0]
        if path in ('/', '/index.html', '/workers.html'):   # the Agents page is home; old bookmarks of the removed pages land there
            self.send_response(302)
            self.send_header('Location', '/agents.html')   # (a browser keeps the #pass of the old address across the redirect)
            self.send_header('Content-Length', '0')
            return self.end_headers()
        if path == '/api/hello':   # proves to start.cmd that this is the app's own portal, with no pass sent (config.ours)
            n = self.path.partition('?n=')[2]
            return self.send_json({'proof': config.hello(TOKEN[0], n)} if TOKEN[0] and re.fullmatch(r'[0-9a-f]{32}', n) else {'error': 'no'}, 200 if TOKEN[0] else 403)
        if path.startswith('/api/') and not self.passed():
            return self.send_json({'error': NOPASS}, 403)
        if path == '/api/agents':
            from lsc4fleet import overnight
            return self.send_json(dict(overnight.snapshot(), repo=REPOS['cpp']))   # repo: the page's PR links
        if path.startswith('/api/agents/source/'):
            from lsc4fleet import overnight
            addr=path.split('/')[-1]
            if not re.fullmatch('[8][0-9A-F]{7}',addr):
                return self.send_json({'error':'Invalid address'},400)
            snap=overnight.read('view',{})
            if not any(r['addr']==addr for r in snap.get('rows',[])):
                return self.send_json({'error':'Row no longer active'},404)
            sources=[]
            root=os.path.realpath(TOOLS)
            for w in ('opus','sonnet','muse',*['muse'+str(i) for i in range(2,21)]):
                src=os.path.join(TOOLS,w,'harness',addr+'.cpp')
                if not os.path.isfile(src) or os.path.realpath(src)!=os.path.join(root,w,'harness',addr+'.cpp'):
                    continue
                with open(src,encoding='utf8',errors='replace') as f:
                    text=config.scrub(config.paths(f.read(24000)))
                sources.append(dict(model=w,source=text,at=os.path.getmtime(src)))
            return self.send_json({'sources':sorted(sources,key=lambda x:-x['at'])[:4]})
        if path == '/api/state':
            with LOCK:
                return self.send_json(dict(S, now=time.time()))
        if path == '/api/workers':
            return self.send_json(worker_view.view({a: RUNNING[2].get(a, 0) for a in fleet_running()}))
        if path == '/api/settings':
            return self.send_json(settings_view())
        if path == '/lock-ai-settings.cmd':   # the admin's step, as text to read here first (the page never runs it)
            b = open(config.HERE + '/lock-ai-settings.cmd', 'rb').read()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        return super().do_GET()

    def do_POST(self):
        # Another site's page can't send a custom header without a CORS preflight this server never answers, and a
        # rebound name fails the Host check: only this portal's own pages can change settings or start anything.
        origin = self.headers.get('Origin')
        if not self.local() or self.headers.get('X-Portal') != '1' or (origin and re.sub(r'^https?://', '', origin) != self.headers.get('Host')):
            return self.send_error(403)
        if not self.passed():
            return self.send_json({'error': NOPASS}, 403)
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 1 << 20)) or b'{}')
            path = self.path.split('?')[0]
            if path == '/api/agents/control':
                from lsc4fleet import overnight
                try:
                    result=overnight.control(body)
                except overnight.sqlite3.Error:
                    result={'error':'Control database busy. Check the current setting and retry.'}
                return self.send_json(result)
            if path == '/api/agents/confirm':   # the Agents page's OK: paid usage credits are off on this PC's Claude account
                from lsc4fleet import overnight
                try:
                    return self.send_json({'plan': overnight.confirm_account()})
                except RuntimeError as e:   # (pinning.exe: claude isn't among the programs OK'd, or changed since)
                    error = str(e)
                except overnight.sqlite3.Error:
                    error = 'Control database busy. Press it again in a moment.'
                except (OSError, ValueError, subprocess.SubprocessError) as e:
                    error = ("Claude Code isn't signed in to a Claude Pro or Max account on this PC: run claude and sign in, then press this again."
                             if type(e) is ValueError else "Couldn't ask Claude Code which account is signed in: check claude runs in a terminal, then press this again.")
                return self.send_json({'error': error})
            if path == '/api/settings':
                save_settings(body)
                return self.send_json(settings_view())
            if path == '/api/key':
                if body.get('drop'):
                    config.drop_key(body['agent'], body['drop'])
                elif str(body.get('value', '')).strip():
                    config.add_key(body['agent'], str(body['value']))
                return self.send_json(settings_view())
            if path == '/api/job':
                kind, agent = body.get('kind'), body.get('agent', '')
                fn = {'check': lambda say: config.check(lambda r: say(check_line(r))),
                      'setup': config.setup_repos,
                      'test': lambda say: test_agent(agent, say),
                      'dryrun': lambda say: dry_run(agent, say)}.get(kind)
                if not fn:
                    raise ValueError('unknown job %r' % kind)
                acl_held('not run')
                run_job('%s:%s' % (kind, agent) if agent else kind, fn)
                return self.send_json(settings_view())
            if path == '/api/fleet':
                act, agent, out = body.get('action'), body.get('agent'), ''
                if act not in ('up', 'stop', 'restart', 'drain') or (agent and not NAME.match(agent)):
                    raise ValueError('unknown action')
                if act == 'drain':   # state/fleet.stop: each fleet finishes the batches in hand, claims no more, then stops
                    open(STOP, 'w').close()
                    return self.send_json(dict(settings_view(), output='state/fleet.stop is there: each fleet finishes the batches in hand, claims no more and stops. Start fleet takes it away.'))
                if act in ('up', 'restart'):   # the map can press Start too
                    acl_held('not started')
                if act == 'up' and os.path.exists(STOP):   # Start means claim again
                    os.remove(STOP)
                    out = 'took away state/fleet.stop\n'
                if act == 'up':   # each repo's tools/ as first started with; a later change waits for an OK on this page
                    tools_hold.tools_record()   # (a repo's first tools/ only: Start never OKs a change)
                out += fleet_cmd('--' + act, *([agent] if agent else []))
                return self.send_json(dict(settings_view(), output=out))
            if path == '/api/map-wait':   # this page's OK (or No) for what the map asked for; the map can't send this
                map_wait(str(body.get('agent')), body.get('ok') is True, body.get('seen'))
                return self.send_json(settings_view())
            if path == '/api/acl-ok':   # this page's OK, once, to start from a folder others can change; the map can't send this
                seen = body.get('seen')   # the list as the page showed it: one that changed since is refused, not OK'd
                if json.loads(json.dumps(acls.acl_open())) != seen:
                    raise ValueError('the list changed since this page showed it: look at it again')
                pinning.pin_ok(seen)   # (each program it listed as the page showed it, hashes and all: pinning.pin_ok)
                config.write(acls.ACL_OK, {'at': int(time.time()), 'open': seen})
                hide('acl', box_key(seen), True)   # (OK'd: the box folds to one line, until the list changes)
                return self.send_json(settings_view())
            if path == '/api/hide':   # hide a warning box (or show it again), as the page showed it; blocks nothing less
                v, box = acl_view(config.load()), str(body.get('box'))
                if v['keys'].get(box) != body.get('key'):
                    raise ValueError('that warning changed since this page showed it: look at it again')
                if box == 'acl' and body.get('hide') and not v['ok']:
                    raise ValueError("OK it first (OK, start anyway): until then the fleet won't start")
                hide(box, body['key'], body.get('hide') is True)
                return self.send_json(settings_view())
            if path == '/api/tools-ok':   # this page's OK for the team's changed tools/ it showed; the map can't send this
                tools_hold.tools_record({k: str(v) for k, v in (body.get('trees') or {}).items() if k in ('cpp', 'rust')})
                return self.send_json(settings_view())
            if path == '/api/map-pc':   # "Sign this PC out", or "Pair" with the code the map's board showed, on this page
                if body.get('action') == 'out':
                    report.sign_out()
                elif body.get('action') == 'pair':
                    report.pair(body.get('code', ''))
                else:
                    raise ValueError('out or pair')
                return self.send_json(settings_view())
            if path == '/api/test-alert':   # what the page's Test alerts plays, raised here: a toast on this PC, then every open page
                alert('merged', 'cpp', 'Test: this is how a merged PR looks', 0)
                alert('closed', 'rust', 'Test: this is how a PR closed without merging looks', 0)
                return self.send_json({'output': 'raised a test merged and a test closed alert: a toast on this PC, the animations on its open portal page, a notification on the map board if Notifications is on there'})
            return self.send_error(404)
        except (ValueError, KeyError, StopIteration) as e:
            return self.send_json({'error': str(e) or type(e).__name__}, 400)

    def end_headers(self):
        if self.path.split('?')[0] not in ('/api/state', '/api/settings') and self.command == 'GET':  # those send no-store
            self.send_header('Cache-Control', 'no-cache')  # re-check the page's own files on every load, so edits show on reload
        super().end_headers()

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=int(config.load()['portal_port']))
    ap.add_argument('--test-alert', type=int, metavar='SECS',
                    help='raise one test "merged" alert SECS seconds after start: checks the toast and the page end to end')
    args = ap.parse_args()
    report.PORT = args.port   # report.py runs the map's commands through this portal, wherever settings.json says it should be
    TOKEN[0] = config.new_token(args.port)   # never printed: fleet.py --open reads it from there
    if args.test_alert is not None:
        threading.Timer(args.test_alert, alert, ('merged', 'cpp', 'Test alert, not a real merge', 0)).start()
    for name, secs, fn in (('me', 300, config.me), ('agents', 5, agents), ('fleet', 3, fleet_timeline), ('batches', 60, batch_history), ('prs', 60, prs), ('usage', 60, usage),
                           ('mycpp', 300, my_cpp_code), ('near', 600, near_misses),
                           ('sizes', 300, sizes), ('report', 3, report.tick)):
        every(name, secs, fn)
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    print('Agent portal on http://127.0.0.1:%d  (Ctrl+C stops it)' % args.port, flush=True)
    srv.serve_forever()


if __name__ == '__main__':
    main()
