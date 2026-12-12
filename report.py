"""Sends your fleet board to the LSC4 map's sign-in mailbox, so the live map shows it to you, and only you, once you
sign in with GitHub there.

Off unless settings.json has "report_to_map": true. Then the portal (portal/server.py) posts every 30 s while it runs.
`python -I report.py` posts once now, flag or not, and prints the mailbox's answer.

What goes: the portal's own /api/state without the team feed: agent cards, batch timeline, PR slots and usage bars.
Local file paths are blanked and it all goes through config.scrub first. Your gh token goes only in the Authorization
header, to prove which GitHub account the board belongs to; the mailbox keeps a hash of it, never the token.
"""
import json, os, re, subprocess, sys, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # -I leaves this folder off the path
import config  # noqa: E402

URL = 'https://lsc4-signin.billy-60b.workers.dev/report'
KEEP = ('me', 'at', 'err', 'now', 'agents', 'fleet', 'usage', 'prs')
DROP = {'cwd'}   # a Codex thread's working folder
PATH = re.compile(r'(?<![\w/.:])(?:[A-Za-z]:[\\/]|\\\\|/(?:Users|home|mnt|tmp|[A-Za-z])/)[^\s"\'<>|]*')


def clean(v):
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items() if k not in DROP}
    if isinstance(v, list):
        return [clean(x) for x in v]
    return PATH.sub('[path]', v) if isinstance(v, str) else v


def payload(state):
    s = {k: state.get(k) for k in KEEP}
    for R in (s.get('prs') or {}).values():   # open PRs and the 14 newest others: what the portal itself shows
        done = sorted((p for p in R['prs'] if p['state'] != 'OPEN'), key=lambda p: p.get('mergedAt') or p.get('closedAt') or '', reverse=True)
        R['prs'] = [p for p in R['prs'] if p['state'] == 'OPEN'] + done[:14]
    return config.scrub(json.dumps(clean(s), separators=(',', ':'), default=str))


def portal_state():
    with urllib.request.urlopen('http://127.0.0.1:%d/api/state' % int(config.load()['portal_port']), timeout=10) as r:
        return json.load(r)


def post(body):
    tok = subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True, creationflags=config.NOWIN).stdout.strip()
    if not tok:
        raise RuntimeError('gh is not signed in: run  gh auth login')
    req = urllib.request.Request(URL, data=body.encode(), method='POST', headers={
        'Authorization': 'Bearer ' + tok, 'Content-Type': 'application/json', 'User-Agent': 'lsc4-fleet'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError('the mailbox said %s: %s' % (e.code, e.read()[:200].decode(errors='replace'))) from None


def tick():
    """The portal calls this every 30 s; it posts only while settings.json says "report_to_map": true."""
    if not config.load().get('report_to_map'):
        return 'off'
    return post(payload(portal_state()))['login']


def selftest():
    got = clean({'cwd': 'C:\\x', 'a': ['ran F:/Users/billy/x.py ok', 'https://github.com/a/b/pull/1', '/c/Users/b/y',
                                       'C:\\Users\\b\\z', 'at \\\\pc\\share\\q', '12:30 / 3:00']})
    assert got == {'a': ['ran [path] ok', 'https://github.com/a/b/pull/1', '[path]', '[path]', 'at [path]', '12:30 / 3:00']}, got
    print('report selftest ok')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    else:
        body = payload(portal_state())
        print('posting %d bytes' % len(body))
        print(post(body))
