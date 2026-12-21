"""Settings > Update: this copy's version against the newest on its channel, the changes in between, and Update now.

Two channels (settings.json update_channel): stable, the default, follows the repo's latest GitHub release; beta follows
main. Update now (a settings-page job) gets the new code first (git fetch, or the release's or main's zip unpacked whole
into a temp folder), then stops the workers as Stop fleet does, runs pip only when requirements.txt changed, puts the
new code in place (git: checkout of the release tag, or merge --ff-only of main; a zip: install(), all files or none),
rebuilds the pages and starts the app again, and the workers if they ran. Only from
github.com/MaliceDevelops/lsc4-fleet, and only when you press the button. settings.json, keys.json, state/, .venv/
and every file of yours that the repo doesn't have stay as they are.
"""
import filecmp, io, json, os, re, shutil, subprocess, tempfile, time, zipfile
import urllib.error, urllib.parse, urllib.request
from lsc4fleet.core import config, runner
from lsc4fleet.portal import settings_api

REPO = 'MaliceDevelops/lsc4-fleet'
API = 'https://api.github.com/repos/' + REPO
RECORD = config.STATE + '/update.json'   # what the last Update now installed: {'sha', 'tag', 'at', 'log'}
KEEP = ('settings.json', 'keys.json', 'state', '.venv', '.git')   # yours: an update never writes them
NEVER = ('node_modules', '__pycache__')   # built here, anywhere
NEW, OLD = '.lsc4-update-new', '.lsc4-update-old'   # install()'s files beside each one it replaces, while it runs
TAG = re.compile(r'[\w.+-]{1,100}')   # a release tag as this goes by (v1.0.0)
NO_RELEASE = 'No release yet; switch to Beta to follow main'
ORIGIN = re.compile(r'(https://github\.com/|git@github\.com:|ssh://git@github\.com/)%s(\.git)?/?' % REPO, re.I)


def fetch(url):
    """url's body, or RuntimeError with what to tell the page (offline, GitHub's hourly limit); LookupError on a 404."""
    req = urllib.request.Request(url, headers={'User-Agent': 'lsc4-fleet', 'Accept': 'application/vnd.github+json'})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise LookupError(url) from None
        if e.code in (403, 429) and e.headers.get('X-RateLimit-Remaining') == '0':
            at = time.strftime('%H:%M', time.localtime(int(e.headers.get('X-RateLimit-Reset') or time.time() + 3600)))
            raise RuntimeError("GitHub's limit of 60 checks an hour without a sign-in is used up: try again after %s"
                               % at) from None
        raise RuntimeError('GitHub answered %d: try again later' % e.code) from None
    except (urllib.error.URLError, OSError) as e:
        raise RuntimeError("Couldn't reach GitHub (%s): check this PC's internet connection"
                           % getattr(e, 'reason', e)) from None


def is_git():
    return os.path.isdir(config.HERE + '/.git')


def last():
    try:
        with open(RECORD, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def channel():
    return 'beta' if config.load().get('update_channel') == 'beta' else 'stable'


def current_tag():
    """The release tag this copy runs, if any: a clone's tag at HEAD, else the one the last Update now installed."""
    if is_git():
        try:
            return config.git('describe', '--tags', '--exact-match', 'HEAD', cwd=config.HERE, timeout=30).strip()
        except (RuntimeError, OSError, subprocess.SubprocessError):
            return None
    return last().get('tag')


def current():
    """The commit this copy runs: a clone's HEAD, else what the last Update now installed; None when unknown (a zip)."""
    if is_git():
        try:
            return config.git('rev-parse', 'HEAD', cwd=config.HERE, timeout=30).strip()
        except (RuntimeError, OSError, subprocess.SubprocessError):
            return None
    return last().get('sha')


def newest():
    c = json.loads(fetch(API + '/commits/main'))
    if not re.fullmatch('[0-9a-f]{40}', c.get('sha', '')):
        raise RuntimeError('GitHub sent no version for main: try again later')
    return {'sha': c['sha'], 'date': c['commit']['committer']['date']}


def release():
    """The latest GitHub release: {'sha', 'date', 'tag', 'title', 'notes' (shortened)}, or None when there is none."""
    try:
        r = json.loads(fetch(API + '/releases/latest'))
    except LookupError:
        return None
    tag = r.get('tag_name', '')
    if not TAG.fullmatch(tag):
        raise RuntimeError('GitHub sent no tag for the latest release: try again later')
    c = json.loads(fetch(API + '/commits/' + urllib.parse.quote('refs/tags/' + tag, safe='')))
    notes = (r.get('body') or '').strip()
    return {'sha': c['sha'], 'date': r.get('published_at') or c['commit']['committer']['date'], 'tag': tag,
            'title': r.get('name') or tag, 'notes': notes[:600] + ('\u2026' if len(notes) > 600 else '')}


CACHE = {}   # check()'s last answer {'v', 'at'}: the map's board reads it (cached), at most once in 10 minutes


def cached(age=600):
    """check()'s answer from the last `age` seconds (asked again when the channel changed since), else a new one."""
    if not CACHE or time.time() - CACHE['at'] > age or CACHE['v'].get('channel') != channel():
        check()
    return CACHE['v']


def check():
    """/api/update: this copy's version, the newest on its channel (main's newest commit, or the latest release), and
    the titles of the commits in between. Kept in CACHE."""
    out = ask()
    CACHE.update(v=out, at=time.time())
    return out


def ask():
    ch = channel()
    out = {'channel': ch, 'current': current(), 'tag': current_tag(), 'git': is_git(), 'commits': [], 'more': 0,
           'last': last()}
    try:
        top = newest() if ch == 'beta' else release()
        if top is None:
            out['note'] = NO_RELEASE
            return out
        out['newest'] = top
        if out['current'] and out['current'] != out['newest']['sha']:
            try:
                c = json.loads(fetch('%s/compare/%s...%s' % (API, out['current'], out['newest']['sha'])))
                titles = [x['commit']['message'].split('\n')[0] for x in reversed(c['commits'])]
                out['commits'], out['more'] = titles[:100], c['ahead_by'] - len(titles[:100])
            except LookupError:   # a commit only this copy has: nothing to list
                pass
    except (RuntimeError, LookupError, ValueError, KeyError) as e:
        out['error'] = str(e) if isinstance(e, RuntimeError) else "GitHub's answer didn't make sense: try again later"
    return out


def kept(rel):
    """Whether the path (relative to the app's folder, with /) is yours or built here: install() leaves it alone."""
    parts = rel.split('/')
    return parts[0] in KEEP or bool(set(parts) & set(NEVER)) or rel == 'portal/js' or rel.startswith('portal/js/')


def unpack(data, into):
    """The main zip unpacked whole into the folder `into`; returns the app's folder in it."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            tops = {n.split('/')[0] for n in z.namelist()}
            if len(tops) != 1:
                raise RuntimeError("the download isn't the app's zip")
            z.extractall(into)   # (it drops '..' and drive letters from names)
            for i in z.infolist():   # start.sh and the rest keep their run bit on macOS and Linux
                if (i.external_attr >> 16) & 0o111 and not i.is_dir():
                    p = os.path.join(into, i.filename)
                    os.chmod(p, os.stat(p).st_mode | 0o111)
    except zipfile.BadZipFile:
        raise RuntimeError("the download isn't a whole zip: try again") from None
    src = os.path.join(into, tops.pop())
    if not os.path.isfile(src + '/fleet.py'):
        raise RuntimeError("the download isn't the app's zip")
    return src


def install(src, dst):
    """Every file of src that differs from dst's, put in dst: all of them or, on any error, none. kept() paths are never
    written; files only dst has stay. Each new file is copied beside its place first, then renamed in (a script running
    on macOS or Linux keeps reading its old file). Returns how many files changed."""
    todo = []
    for root, dirs, names in os.walk(src):
        rel = os.path.relpath(root, src).replace('\\', '/')
        rel = '' if rel == '.' else rel + '/'
        dirs[:] = [d for d in dirs if not kept(rel + d)]
        for n in names:
            new, old = os.path.join(src, rel + n), os.path.join(dst, rel + n)
            if not kept(rel + n) and not (os.path.isfile(old) and filecmp.cmp(new, old, False)):
                todo.append(rel + n)
    made, staged, swapped = [], [], []
    try:
        for f in todo:
            t = os.path.join(dst, f)
            missing, d = [], os.path.dirname(t)
            while not os.path.isdir(d):
                missing.append(d)
                d = os.path.dirname(d)
            for d in reversed(missing):
                os.mkdir(d)
                made.append(d)
            staged.append(t)
            shutil.copy2(os.path.join(src, f), t + NEW)
        for t in staged:
            swapped.append((t, os.path.lexists(t)))
            if swapped[-1][1]:
                os.replace(t, t + OLD)
            os.replace(t + NEW, t)
    except BaseException:
        for t, existed in reversed(swapped):
            if existed and os.path.lexists(t + OLD):
                os.replace(t + OLD, t)
            elif not existed and os.path.lexists(t):
                os.remove(t)
        for t in staged:
            if os.path.lexists(t + NEW):
                os.remove(t + NEW)
        for d in reversed(made):
            try:
                os.rmdir(d)
            except OSError:
                pass
        raise
    for t, existed in swapped:
        if existed:
            try:
                os.remove(t + OLD)
            except OSError:   # (Windows: still open somewhere) it goes at the next update
                pass
    return len(todo)


def venv_python():
    return '%s/.venv/%s/python%s' % (config.HERE, config.VBIN, config.EXT)


def pip_install(req, tmp):
    """The new requirements.txt into the app's .venv, as start.cmd installs it: wheels only, from PyPI, by hash, no pip
    config file or PIP_ variable read."""
    f = os.path.join(tmp, 'requirements.txt')
    with open(f, 'wb') as h:
        h.write(req)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('PIP_')}
    env['PIP_CONFIG_FILE'] = os.devnull
    r = subprocess.run([venv_python(), '-m', 'pip', 'install', '-q', '--isolated', '--disable-pip-version-check',
                        '--only-binary', ':all:', '--index-url', 'https://pypi.org/simple', '--require-hashes',
                        '-r', f], capture_output=True, text=True, errors='replace', env=env, timeout=1800,
                       creationflags=config.NOWIN)
    if r.returncode:
        raise RuntimeError('pip could not install the new requirements.txt: %s' % (r.stderr or r.stdout).strip()[-600:])


def git_ready(beta):
    """A clone updates with git only from the official repo, with no edits of yours to tracked files; on beta, only on
    main (stable checks out the release's tag)."""
    url = config.git('remote', 'get-url', 'origin', cwd=config.HERE, timeout=30).strip()
    if not ORIGIN.fullmatch(url):
        raise RuntimeError("this folder's git remote isn't github.com/%s: update it with git yourself" % REPO)
    branch = config.git('rev-parse', '--abbrev-ref', 'HEAD', cwd=config.HERE, timeout=30).strip()
    if beta and branch == 'HEAD':
        raise RuntimeError('this folder has a release checked out: run git checkout main, then press Update now again')
    if beta and branch != 'main':
        raise RuntimeError('this folder is on the git branch %s, not main: update it with git yourself' % branch)
    if config.git('status', '--porcelain', '--untracked-files=no', cwd=config.HERE, timeout=60).strip():
        raise RuntimeError('this folder has local edits (git status lists them): commit or undo them, then press '
                           'Update now again')


def update(say):
    """Update now (settings_api.run_job runs it). A step that fails leaves the code and the workers as they were."""
    if busy := [n for n, j in settings_api.JOBS.items() if j.get('running') and n != 'update']:
        raise RuntimeError('wait for %s to finish first' % ', '.join(busy))
    lines = []
    note = lambda x: (lines.append(x), say(x))
    with open(config.HERE + '/requirements.txt', 'rb') as f:
        req = f.read()
    beta, tag = channel() == 'beta', None
    if not beta:
        rel = release()
        if rel is None:
            raise RuntimeError(NO_RELEASE)
        tag = rel['tag']
    with tempfile.TemporaryDirectory(prefix='lsc4-update-') as tmp:
        if is_git():
            git_ready(beta)
            if beta:
                note('git fetch of main from github.com/%s' % REPO)
                config.git('fetch', '-q', 'origin', 'main', cwd=config.HERE, timeout=600)
                ref = 'FETCH_HEAD'
            else:
                note('git fetch of the release tags from github.com/%s' % REPO)
                config.git('fetch', '-q', '--tags', 'origin', cwd=config.HERE, timeout=600)
                ref = 'refs/tags/' + tag
                try:
                    config.git('merge-base', '--is-ancestor', 'HEAD', ref, cwd=config.HERE, timeout=60)
                except RuntimeError:
                    raise RuntimeError("release %s isn't a fast-forward from this folder's code: switch to Beta, or "
                                       "update it with git yourself" % tag) from None
            sha = config.git('rev-parse', ref + '^{commit}', cwd=config.HERE, timeout=30).strip()
            new_req = config.git('show', ref + ':requirements.txt', cwd=config.HERE, timeout=30).encode()
        else:
            if beta:
                sha = newest()['sha']
                note('downloading main (%s) from github.com/%s' % (sha[:7], REPO))
                url = 'https://github.com/%s/archive/%s.zip' % (REPO, sha)
            else:
                sha = rel['sha']
                note('downloading release %s from github.com/%s' % (tag, REPO))
                url = 'https://github.com/%s/archive/refs/tags/%s.zip' % (REPO, urllib.parse.quote(tag))
            src = unpack(fetch(url), tmp)
            with open(src + '/requirements.txt', 'rb') as f:
                new_req = f.read()
            note('unpacked it whole')
        if sha == current():
            note('this copy is already %s: nothing to do' % (tag or sha[:7]))
            return True
        was = settings_api.fleet_running()
        if was:
            note('stopping the workers (%s): their running rows go back in their queue' % ', '.join(was))
            note(settings_api.fleet_cmd('--stop'))
        try:
            if new_req.replace(b'\r\n', b'\n') != req.replace(b'\r\n', b'\n'):
                note('requirements.txt changed: pip installs it into .venv')
                pip_install(new_req, tmp)
            if is_git() and beta:
                config.git('merge', '--ff-only', '-q', 'FETCH_HEAD', cwd=config.HERE, timeout=300)
                note('git merge --ff-only: done')
            elif is_git():
                config.git('checkout', '-q', '--detach', ref, cwd=config.HERE, timeout=300)
                note('git checkout of %s: done' % tag)
            else:
                note('replaced %d files' % install(src, config.HERE))
        except BaseException:
            if was:
                say('starting the workers again, on the code as it was')
                say(settings_api.fleet_cmd('--up'))
            raise
    note('updated to %s' % (tag or sha[:7]))
    r = subprocess.run([config.PY, '-I', config.HERE + '/scripts/config.py', '--build-portal'], cwd=config.HERE,
                       capture_output=True, text=True, errors='replace', timeout=1200, creationflags=config.NOWIN)
    if r.returncode:
        note("the pages couldn't be rebuilt: run start.cmd (start.command on a Mac, start.sh on Linux) again. %s"
             % (r.stdout + r.stderr).strip()[-400:])
    note('restarting the app%s' % (' and the workers' if was else ''))
    config.write(RECORD, {'sha': sha, 'tag': tag, 'at': time.time(), 'log': lines})
    restart(bool(was))


RESTART = ("import socket, subprocess, sys, time\n"
           "py, port, up = sys.argv[1], int(sys.argv[2]), sys.argv[3] == 'up'\n"
           "for _ in range(240):\n"   # this portal's port free: it has ended
           "    try:\n"
           "        socket.create_connection(('127.0.0.1', port), 1).close()\n"
           "    except OSError:\n"
           "        break\n"
           "    time.sleep(0.25)\n"
           "for step in (['--up'] if up else []) + ['--portal']:\n"
           "    subprocess.run([py, '-I', 'fleet.py', step])\n")


def restart(up):
    """This portal ends; a process of its own waits until it has, then starts the workers (when up) and the portal
    again, from the new code. start.cmd's window waits for them (lifecycle.updating)."""
    port = str(int(config.load()['portal_port']))
    runner.launch([config.PY, '-I', '-c', RESTART, config.PY, port, 'up' if up else 'no'], config.HERE,
                  config.STATE + '/update.log')
    time.sleep(5)   # the page, and the map's board (map_commands.follow), read the job's last lines
    os._exit(0)
