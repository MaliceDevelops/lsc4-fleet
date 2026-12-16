"""Pull requests: the fleet's open and recent PRs on both repos (the prs collector), and a desktop alert when
one is merged or closed. A comment that holds one shows on the Agents page, and as an alert only with Settings'
held_popups on."""
import json, os, re, subprocess, sys, time
from lsc4fleet.core import config, pinning
from lsc4fleet.portal import page_state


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
    reviewer's question, which the agents never read, so the Agents page shows it in full."""
    since = max((c.get('committedDate') or '' for c in p.get('commits') or []), default='')
    later = [c for c in p.get('comments') or [] if (c.get('author') or {}).get('login') != me and c['createdAt'] > since]
    if not later:
        return None
    c = later[-1]
    return {'text': c['body'].strip()[:3000], 'url': c.get('url') or p.get('url')}


TOAST = r'''
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$x = $t.GetElementsByTagName('text')
$x.Item(0).AppendChild($t.CreateTextNode($env:PORTAL_T1)) > $null
$x.Item(1).AppendChild($t.CreateTextNode($env:PORTAL_T2)) > $null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($t))
'''


def toast(title, text):  # the text goes through the environment, never into the script
    if os.name != 'nt':   # macOS: Notification Center, by osascript from the system's own folder (text as arguments, never code)
        if sys.platform == 'darwin':
            subprocess.Popen(['/usr/bin/osascript', '-e', 'on run a', '-e', 'display notification (item 2 of a) with title (item 1 of a)',
                              '-e', 'end run', title, text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    subprocess.Popen([pinning.exe('powershell'), '-NoProfile', '-NonInteractive', '-Command', TOAST], creationflags=page_state.NOWIN,
                     env=pinning.ps_env(PORTAL_T1=title, PORTAL_T2=text))


SEEN = {}
NEXT_ID = [int(time.time() * 1000)]  # alert ids keep rising across restarts; the page remembers the last it played


def alert(kind, repo, title, n=None, url=None):
    with page_state.LOCK:
        NEXT_ID[0] += 1
        page_state.LATEST['alerts'].append({'id': NEXT_ID[0], 'kind': kind, 'repo': repo, 'n': n, 'title': title, 'url': url,
                            't': time.time()})
        del page_state.LATEST['alerts'][:-30]
    head = {'merged': 'PR merged', 'closed': 'PR closed without merging', 'held': 'PR held: read the comment'}.get(kind, kind)
    toast('%s: %s #%s' % (head, repo, n) if n else head, title)


def prs():
    fields = 'number,title,state,isDraft,createdAt,mergedAt,closedAt,url,body,headRefName'
    out, ME = {}, config.me()
    for key, repo in page_state.REPOS.items():
        rows = json.loads(page_state.run(['gh', 'pr', 'list', '-R', repo, '--author', ME, '--state', 'all', '--limit', '30',
                               '--json', fields]))
        have = {r['number'] for r in rows}
        rows += [r for r in json.loads(page_state.run(['gh', 'pr', 'list', '-R', repo, '--search', '"Posted for @%s" in:body' % ME,
                                            '--state', 'all', '--limit', '10', '--json', fields]))
                 if r['number'] not in have]
        for r in rows:
            r['issues'] = pr_issues(r['title'], r.pop('body', ''))
        rows.sort(key=lambda r: r['createdAt'], reverse=True)
        for kind, p in pr_changes(SEEN, key, rows):
            alert(kind, key, p['title'], p['number'], p['url'])
        mine = {p['number']: p for p in json.loads(page_state.run(['gh', 'pr', 'list', '-R', repo, '--author', ME, '--state', 'open',
                                                        '--limit', '30', '--json', 'number,url,comments,commits']))}
        for r in rows:
            h = r['held'] = held(mine[r['number']], ME) if r['number'] in mine else None   # on the Agents page
            if h and config.load().get('held_popups') and 'held:' + h['url'] not in SEEN:   # once per comment, if asked for
                SEEN['held:' + h['url']] = 1
                alert('held', key, h['text'].split('\n')[0][:300], r['number'], h['url'])
        claims = json.loads(page_state.run(['gh', 'issue', 'list', '-R', repo, '--assignee', ME, '--state', 'open', '--limit', '20',
                                 '--json', 'number,title,updatedAt,url']))
        out[key] = {'repo': repo, 'prs': rows, 'claims': claims}
    return out
