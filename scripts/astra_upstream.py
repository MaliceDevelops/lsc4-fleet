"""Read-only updater for the local Fleet project snapshot.

At each interval read only the canonical main refs. When they change, download each
changed revision's pinned CSVs, validate the original Fleet size universe, and append
one complete record. Never changes a working tree or posts to GitHub.
"""
import argparse
import csv
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lsc4fleet.portal import astra_feed, astra_sizes

CPP = 'LSC4Team/large-steal-car-4-cpp'
RUST = 'LSC4Team/large-steal-car-4'
SHA = re.compile(r'[0-9a-f]{40}')
ADDRESS = re.compile(r'[0-9a-fA-F]{8}')
INDEX = 'rust/docs/function-index/functions.csv'
STATEFILE = astra_feed.UPSTREAM_STATEFILE
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MAX_DOWNLOAD = 16 * 1024 * 1024


class RefreshError(RuntimeError):
    pass


class GitHub:
    def get(self, path, raw=False):
        args = ['gh', 'api', '--method', 'GET', path, '-H',
                'Accept: application/vnd.github.raw' if raw else 'Accept: application/vnd.github+json']
        try:
            p = subprocess.run(args, capture_output=True, timeout=35, creationflags=FLAGS)
        except subprocess.TimeoutExpired as exc:
            raise RefreshError('GitHub read timed out') from exc
        except OSError as exc:
            raise RefreshError('GitHub CLI unavailable') from exc
        if p.returncode or not p.stdout or len(p.stdout) > MAX_DOWNLOAD:
            # Do not persist raw CLI output/headers, authentication errors or URLs.
            raise RefreshError('GitHub read failed for ' + path.split('?')[0].rsplit('/', 1)[-1])
        return p.stdout.decode('utf-8-sig')

    def head(self, repo):
        endpoint = 'repos/%s/git/ref/heads/main' % repo
        data = json.loads(self.get(endpoint))
        rev = data['object']['sha']
        if not isinstance(rev, str) or not SHA.fullmatch(rev) or data['ref'] != 'refs/heads/main':
            raise RefreshError('Could not validate %s main revision' % repo.split('/')[-1])
        return rev

    def content(self, repo, path, rev):
        assert SHA.fullmatch(rev)
        return self.get('repos/%s/contents/%s?ref=%s' % (repo, path, rev), raw=True)


def addresses(content):
    rows = csv.DictReader(io.StringIO(content))
    if not rows.fieldnames or 'address' not in rows.fieldnames:
        raise RefreshError('Unexpected C++ registry format')
    addrs = set()
    for row in rows:
        addr = row['address']
        if not isinstance(addr, str) or not ADDRESS.fullmatch(addr):
            raise RefreshError('Invalid address in C++ registry')
        addrs.add(addr.upper())
    return addrs


def append_project(state, raw):
    now = time.time()
    parsed = astra_feed.project_event(raw, '', now)
    if not parsed or not parsed.get('bands'):
        raise RefreshError('Calculated bands did not reconcile with the project snapshot')
    path = Path(state) / 'astra-project.jsonl'
    if os.path.lexists(path):
        if not astra_feed._regular(path):
            raise RefreshError('Project event path is not a regular file')
        with path.open('rb') as fp:
            if fp.seek(0, 2):
                fp.seek(-1, 2)
                if fp.read(1) != b'\n':
                    raise RefreshError('Project event feed has an incomplete tail')
    payload = (json.dumps(raw, separators=(',', ':')) + '\n').encode()
    if len(payload) > astra_feed.MAX_LINE:
        raise RefreshError('Project event exceeds the local feed limit')
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(path, flags, 0o600)
    try:
        if os.write(fd, payload) != len(payload):
            raise RefreshError('Incomplete project snapshot write')
    finally:
        os.close(fd)


def check_state(state):
    return astra_feed.upstream_status(state, time.time()) or {}


def write_status(state, status):
    path = Path(state) / STATEFILE
    if os.path.lexists(path) and not astra_feed._regular(path):
        raise RefreshError('Refusing to replace non-regular upstream status file')
    fd, temp = tempfile.mkstemp(prefix='astra-ref-', suffix='.tmp', dir=state)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(status, f, separators=(',', ':'))
        os.replace(temp, path)
    finally:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass


def user_stats(repo, login, head, matched, index):
    # Equivalent to Fleet standing.my_cpp_code, only if this exact commit is
    # already available on disk. Never fetch or update a checkout for this card.
    if not repo or not login:
        return {}
    if not re.fullmatch(r'[A-Za-z0-9-]{1,39}', login):
        raise RefreshError('Invalid GitHub author login')
    def git(*args):
        p = subprocess.run(['git', '--no-optional-locks', '-C', str(repo), *args],
                           capture_output=True, text=True, timeout=20, creationflags=FLAGS)
        return p.stdout if not p.returncode else None
    try:
        if git('rev-parse', '--is-shallow-repository') != 'false\n' or git('cat-file', '-t', head) != 'commit\n':
            return {}
        raw = git('log', head, '--author=[+<]%s@' % login, '--diff-filter=A', '--name-only', '--format=', '--', 'src/')
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if raw is None:
        return {}
    addrs = set(re.findall(r'^src/([0-9A-Fa-f]{8})\.cpp$', raw, re.M)) & matched
    sizes = {r['address'].upper(): int(r['size']) for r in csv.DictReader(io.StringIO(index)) if r.get('size', '').isdigit()}
    return dict(userCount=len(addrs), userBytes=sum(sizes.get(a, 0) for a in addrs),
                unsized=sum(a not in sizes for a in addrs), userHead=head, userAt=time.time())


class Updater:
    def __init__(self, state, remote=None, repo=None, author=None, interval=90):
        self.state = Path(state)
        self.remote = remote or GitHub()
        self.local_cpp = repo
        self.author = author
        self.interval = interval
        self.cpp = self.rust = None
        self.failures = 0

    def pinned(self, head, index, previous):
        if self.cpp is None or self.cpp[0] != head:
            matched = addresses(self.remote.content(CPP, 'matches.csv', head))
            sdk = addresses(self.remote.content(CPP, 'sdk_supplied.csv', head))
            if not matched:
                raise RefreshError('No C++ matches in pinned registry')
            self.cpp = head, matched, sdk
        if self.rust is None or self.rust[0] != index:
            text = self.remote.content(RUST, INDEX, index)
            header = next(csv.reader(io.StringIO(text)), [])
            if not {'address', 'status', 'size'} <= set(header):
                raise RefreshError('Unexpected Rust function index format')
            self.rust = index, text
        _, matched, sdk = self.cpp
        _, text = self.rust
        sizes = astra_sizes.bands(text, matched, sdk)
        if not sizes or sum(r['total'] for r in sizes) < len(matched) // 2:
            raise RefreshError('Unexpectedly incomplete pinned index')
        attrib = user_stats(self.local_cpp, self.author, head, matched, text)
        if not attrib and previous.get('userCount') is not None and previous.get('userBytes') is not None:
            # Retain clearly labeled historical user totals if this checkout has
            # not fetched the newly published SHA. Do not imply these are current.
            attrib = {k: previous[k] for k in ('userCount','userBytes','unsized') if k in previous}
            attrib.update(userHead=previous.get('userHead', previous['head']), userAt=previous.get('userAt', previous['at']))
        return dict(kind='project',at=time.time(),head=head,index=index,count=sum(r['matched'] for r in sizes),
                    total=sum(r['total'] for r in sizes),bytes=sum(r['matched_bytes'] for r in sizes),
                    totalBytes=sum(r['bytes'] for r in sizes),raw=len(matched),bands=sizes,**attrib)

    def once(self):
        last = check_state(self.state)
        try:
            head, index = self.remote.head(CPP), self.remote.head(RUST)
            p = astra_feed.project_history(self.state,time.time())[0].get('project') or {}
            changed = head != p.get('head') or index != p.get('index') or not p.get('bands')
            if changed:
                p = self.pinned(head,index,p)
                append_project(self.state,p)
            self.failures = 0
            now = time.time()
            status = dict(state='updated' if changed else 'unchanged', checkedAt=now, attemptAt=now,
                          nextAt=now+self.interval, head=head,index=index)
            write_status(self.state,status)
            return status,self.interval
        except (RefreshError,ValueError,KeyError,TypeError,OSError):
            self.failures += 1
            wait = min(max(300, self.interval*8), self.interval*(2**min(self.failures, 10)))
            now = time.time()
            status = {k:last[k] for k in ('checkedAt','head','index') if k in last}
            status.update(state='retrying',attemptAt=now,nextAt=now+wait)
            write_status(self.state,status)
            return status,wait


@contextmanager
def one_watcher(state):
    path = Path(state) / 'astra-upstream.lock'
    if os.path.lexists(path) and not astra_feed._regular(path):
        raise RefreshError('Upstream watcher lock is not a regular file')
    with path.open('a+b') as f:
        if os.name == 'nt':
            import msvcrt
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RefreshError('An upstream updater is already running') from exc
        else:
            import fcntl
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RefreshError('An upstream updater is already running') from exc
        yield


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--watch', action='store_true', help='check main refs continuously until stopped')
    ap.add_argument('--interval', type=int, default=90, help='normal seconds between checks (60 to 900)')
    ap.add_argument('--local-cpp', type=Path, help='optional local clone for pinned author totals; never writes it')
    ap.add_argument('--author', help='optional GitHub author login for the existing Fleet author metric')
    args = ap.parse_args()
    if not 60 <= args.interval <= 900:
        ap.error('Use an interval from 60 to 900 seconds.')
    if args.author and not re.fullmatch(r'[A-Za-z0-9-]{1,39}', args.author):
        ap.error('Invalid GitHub author login.')
    updater = Updater(ROOT/'state', repo=args.local_cpp, author=args.author, interval=args.interval)
    previous_state = None
    try:
        with one_watcher(updater.state):
            while True:
                status,wait = updater.once()
                # Check timestamps are kept in the status file. Log only transitions.
                if not args.watch or status['state'] == 'updated' or status['state'] != previous_state:
                    print(json.dumps(status), flush=True)
                previous_state = status['state']
                if not args.watch:
                    return int(status['state'] == 'retrying')
                time.sleep(wait)
    except KeyboardInterrupt:
        return 0
    except RefreshError as error:
        ap.exit(1, str(error)+'\n')


if __name__ == '__main__':
    sys.exit(main())
