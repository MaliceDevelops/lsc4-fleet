"""Fix lines from the C++ repo's issue #428, for a row that is close but has stopped gaining (search.py).

For each hard function a merged PR matched, issue #428 holds the change that turned its closest miss into EXACT.
HOW-TO-MATCH.md keeps the shapes that recur and goes to every row. Most fix lines worked for one function only, and
together they are ~300,000 characters, so none goes to every row. A row at 80% or more that has gone
search.TRICKS_AFTER compiles without a better score gets, once, the dozen or so most like it:

- a callee or global this source names that few fix lines name (one that hundreds name, the 0.0f at 0x82000A34,
  says nothing);
- a function near it in the image (siblings share a class);
- a construct this source has that a fix took out;
- an instruction that still differs here, named by a hand-written fix line.

At most three of the same kind are given (not sixteen volatile drops). The library is state/tricks.json. Whichever
fleet process asks first reads it again from the issue when it is missing or REFRESH old; until then rows go on without
it. Each row given some is a line of state/tricks-given.jsonl.

Tests: python -I tests/test_tricks.py"""
import json, os, re, subprocess, threading, time
from lsc4fleet.core import config, pinning

PATH = os.path.join(config.STATE, 'tricks.json')
GIVEN = os.path.join(config.STATE, 'tricks-given.jsonl')
ISSUE = 428
REFRESH, STALE_LOCK = 6 * 3600, 600   # seconds: the library's age before it is read again; a build that died
LIMIT, MOST, LINE_MAX = 4000, 16, 300   # characters for the whole note, fix lines in it, characters a line

# - `82449698` (31/42 -> EXACT, 25 runs): <new> in place of <old>.
# and hand-written: - 82437378 (EXACT, 24 runs): ...
FIX = re.compile(r'^- `?([0-9A-F]{8})`? \(([^)]*)\)`?: (.+)$', re.M)
FEATURES = {   # what a fix changed, by the constructs on each side of it
    'volatile': r'\bvolatile\b', 'barrier': r'_ReadWriteBarrier|_WriteBarrier|_ReadBarrier',
    'restrict': r'__restrict', 'forceinline': r'__forceinline', 'inline': r'\binline\b', 'noinline': r'noinline',
    'goto': r'\bgoto\b', 'ternary': r'\?[^?:]*:', 'and-or': r'&&|\|\|', 'bool': r'\bbool\b',
    'uchar': r'\bunsigned char\b', 'ushort': r'\bunsigned short\b', 'short': r'(?<!unsigned )\bshort\b',
    'signed char': r'\bsigned char\b', 'unsigned': r'\bunsigned( int)?\b(?! (char|short))',
    'int64': r'__int64|long long', 'double': r'\bdouble\b', 'vector': r'__vector4|__lvx|__stvx|__v\w+',
    'extern': r'\bextern\b', 'const': r'\bconst\b', 'static': r'\bstatic\b', 'union': r'\bunion\b',
    'operator': r'\boperator\b', 'virtual': r'\bvirtual\b|->vf\d', 'member': r'\w::\w', 'for': r'\bfor\s*\(',
    'while': r'\bwhile\s*\(', 'do': r'\bdo\s*\{', 'switch': r'\bswitch\b', 'mem': r'\bmem(set|cpy|move)\b',
    'tls': r'__declspec\(thread\)', 'seh': r'__try|__except|__finally', 'assume': r'__assume',
}
NAMES = re.compile(r'\b(?:Sub_|g_|0x)([0-9A-Fa-f]{8})\b')   # callees and globals by address
OPS = re.compile(r'`([a-z][a-z0-9]*\.?)[ `]')   # instructions a hand-written line names
KEYWORDS = set('if else for while do return goto switch case break continue int char short long unsigned signed float '
               'double bool void struct union const volatile static extern inline __forceinline __restrict'.split())


def features(text):
    return {name for name, pattern in FEATURES.items() if re.search(pattern, text)}


def code(text):
    """The backticked pieces of a fix line that aren't comments."""
    return ' '.join(p for p in re.findall(r'`([^`]*)`', text) if not p.strip().startswith('//'))


def skeleton(text):
    """text with every name and number alike: two sides equal here differ only by renaming."""
    text = re.sub(r'\b(0x)?[0-9A-Fa-f]+\b', 'N', text)
    return re.sub(r'\b[A-Za-z_]\w*\b', lambda m: m[0] if m[0] in KEYWORDS else 'X', text)


def parse(bodies):
    """Every fix line in the comments' bodies, the newest per address; renames and comment-only changes left out."""
    got = {}
    for body in bodies:
        for addr, how, text in FIX.findall(body):
            m = re.match(r'(\d+)/(\d+)', how)
            eq, tot = (int(m[1]), int(m[2])) if m else (0, 0)
            runs = re.search(r'(\d+) runs', how)
            new, sep, old = text.partition(' in place of ')
            prose = not sep
            if prose:
                new_code, old_code = text, ''
            else:
                new_code, old_code = code(new), code(old)
                if not new_code.strip() and not old_code.strip() or skeleton(new_code) == skeleton(old_code):
                    continue
            mine, theirs = features(new_code), features(old_code)
            names = {n.upper() for n in NAMES.findall(text)}
            got[addr] = dict(addr=addr, eq=eq, tot=tot, runs=int(runs[1]) if runs else 0, prose=prose,
                             text=text.strip(), new=sorted(mine - theirs), old=sorted(theirs - mine),
                             both=sorted(mine | theirs), names=sorted(names - {addr}),
                             ops=sorted(set(OPS.findall(text))) if prose else [])
    return sorted(got.values(), key=lambda e: e['addr'])


def build():
    """Read every comment of the issue again and write the library; returns how many fix lines it holds."""
    repo = config.load()['cpp_repo']
    cmd = ['gh', 'api', '--paginate', 'repos/%s/issues/%d/comments' % (repo, ISSUE), '--jq', '.[].body']
    r = subprocess.run(pinning.argv(cmd), capture_output=True, timeout=300)
    if r.returncode:
        raise RuntimeError('gh api failed: %s' % r.stderr.decode('utf-8', 'replace')[-300:])
    fixes = parse([r.stdout.decode('utf-8', 'replace')])
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    with open(PATH + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(dict(at=int(time.time()), issue=ISSUE, repo=repo, fixes=fixes), f)
    os.replace(PATH + '.tmp', PATH)
    return len(fixes)


def rebuild():
    """One build at a time across the fleet's processes: the one that makes the lock file builds, in a thread. The
    lock stays after a failure (no gh sign-in, no network), so the next try waits STALE_LOCK."""
    lock = PATH + '.lock'
    try:
        if time.time() - os.path.getmtime(lock) > STALE_LOCK:
            os.remove(lock)
    except OSError:
        pass
    try:
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except OSError:
        return False

    def run():
        try:
            build()
            os.remove(lock)
        except Exception:   # (rows go on without fix lines, or with the old ones)
            pass
    threading.Thread(target=run, daemon=True).start()
    return True


LOADED = dict(at=0, fixes=[], uses={})
GUARD = threading.Lock()


def library():
    """(the fix lines, how many of them name each address), read again only when the file changes."""
    try:
        at = os.path.getmtime(PATH)
    except OSError:
        at = 0
    if time.time() - at > REFRESH:
        rebuild()
    with GUARD:
        if at and at != LOADED['at']:
            try:
                with open(PATH, encoding='utf-8') as f:
                    fixes = json.load(f)['fixes']
                LOADED.update(at=at, fixes=fixes, uses=name_uses(fixes))
            except (OSError, ValueError, KeyError):
                pass
        return LOADED['fixes'], LOADED['uses']


def name_uses(fixes):
    uses = {}
    for e in fixes:
        for name in e['names']:
            uses[name] = uses.get(name, 0) + 1
    return uses


def weight(uses):
    """What sharing a name says: a name few fix lines have marks a sibling."""
    return 6 if uses <= 2 else 3 if uses <= 6 else 1 if uses <= 20 else 0


def pick(addr, src, diff=(), fixes=None):
    """The fix lines most like this row (the module's docstring says how), best first."""
    if fixes is None:
        fixes, uses = library()
    else:
        uses = name_uses(fixes)
    mine, names, me = features(src), {n.upper() for n in NAMES.findall(src)}, int(addr, 16)
    ops = {w.rstrip('.') for line in diff for w in re.findall(r'`([a-z][\w.]*)', line)}
    ranked = []
    for e in fixes:
        if e['addr'] == addr:
            continue
        near = abs(int(e['addr'], 16) - me) <= 0x3000
        strong = (sum(weight(uses[n]) for n in names & set(e['names'])) + 4 * near
                  + 2 * len(mine & set(e['old'])) + 2 * len(ops & {o.rstrip('.') for o in e['ops']}))
        if strong < 3:
            continue
        close = bool(e['tot']) and e['eq'] / e['tot'] >= 0.8
        score = strong + len(mine & set(e['both'])) / 4 + e['prose'] + close + min(e['runs'], 60) / 60
        ranked.append((-score, e['addr'], e))
    out, kinds = [], {}
    for _, _, e in sorted(ranked):
        kind = (e['old'] or e['new'] or ['other'])[0]
        if kinds.get(kind, 0) < 3:
            kinds[kind] = kinds.get(kind, 0) + 1
            out.append(e)
        if len(out) >= MOST:
            break
    return out


def line(e):
    text = e['text']
    if not e['prose']:   # its comments are no part of the fix
        text = re.sub(r'`//[^`]*`( / )?', '', text).replace(' /  in place of', ' in place of')
    text = text if len(text) <= LINE_MAX else text[:LINE_MAX - 1].rstrip() + '…'
    how = '%d/%d -> EXACT' % (e['eq'], e['tot']) if e['tot'] else 'EXACT'
    return '- %s (%s%s): %s' % (e['addr'], how, ', %d runs' % e['runs'] if e['runs'] else '', text)


def note(addr, src, diff=()):
    """(the text for the row's next message, the addresses of the fix lines in it); ('', []) when none is like it."""
    lines, size = [], 0
    for e in pick(addr, src, diff):
        text = line(e)
        if size + len(text) > LIMIT:
            break
        lines.append(text)
        size += len(text) + 1
    if not lines:
        return '', []
    return ('\nYou have been close for a while without gaining. These changes turned other near misses into EXACT '
            '(fix lines from merged PRs; each worked for one function, none is a rule). Try the ones that fit what '
            'still differs here, one change at a time:\n' + '\n'.join(lines)), [text.split()[1] for text in lines]


def given(worker, addr, picked, score):
    """A line of GIVEN: which rows got which fix lines, to count later whether they matched."""
    try:
        with open(GIVEN, 'a', encoding='utf-8') as f:
            row = dict(t=round(time.time(), 1), worker=worker, addr=addr, score=score, picked=picked)
            f.write(json.dumps(row) + '\n')
    except OSError:
        pass
