"""Starting a row from earlier work: the best source a worker kept, or a near miss shared in the C++ repo's
near-misses/, with a note on how close it came."""
import glob, re, subprocess
from lsc4fleet.core import config, pinning, source_rules
from lsc4fleet.matching import compile_compare, harness, row_commit


NEAR_DIR = 'near-misses'   # in the C++ repo: the best attempt at a function nobody has matched yet (its README.md)
NEAR_NOTE = re.compile(r'[ \t]*//[ \t]*(near miss|tried|symbol):[ \t]*(.*)')


def near_shared(wt, addr):
    """The near miss the team keeps for addr on the C++ repo's main: (source, symbol or '', flags or '', what was tried),
    ('', '', '', []) when there is none. It is other people's text: compiled as any model's source is, after its checks."""
    if not wt or not re.fullmatch(r'[0-9A-F]{8}', addr):
        return '', '', '', []
    r = subprocess.run([pinning.exe('git'), '-C', wt, 'show', 'origin/main:%s/%s.cpp' % (NEAR_DIR, addr)], capture_output=True,
                       creationflags=config.NOWIN)
    text = source_rules.plain(r.stdout) if r.returncode == 0 else None
    if not text:
        return '', '', '', []
    lines, sym, flags, tried = text.replace('\r\n', '\n').split('\n'), '', '', []
    while lines and (m := NEAR_NOTE.fullmatch(lines[0])):
        if m[1] == 'tried':
            tried.append(m[2].strip()[:200])
        elif m[1] == 'symbol' and (x := re.fullmatch(r'(%s), flags: (/O[12])' % harness.SYMBOL, m[2].strip())):
            sym, flags = x[1], x[2]
        lines.pop(0)
    src = '\n'.join(lines)
    if not sym and 'Sub_' + addr not in src:   # (files from before the symbol line name their function as they like)
        sym = (re.findall(r'^[\w\s*&:]*?\b(\w+)\s*\([^;{)]*\)\s*\{', src, re.M) or [''])[-1]
    return src, sym, flags, tried[:20]


def near_text(r, who, parent_text=''):
    """The file that keeps a missed row's best source for the next person, or None when it may not be shared: the README's
    first line, the symbol and flags, the last ideas that failed, then the source as a match is committed."""
    eq, tot = map(int, r['score'].split('/'))
    src = row_commit.commit_text(r['src'], r['sym'])
    if src is None or row_commit.keyish(src):
        return None
    note = lambda t: re.sub(r'[^ -~]|[\\?]', ' ', config.scrub(config.paths(' '.join(str(t).split()))))[:200].strip()
    tried = [t for t in map(note, r.get('tried') or []) if t and not config.local(t)]
    return '\n'.join(['// near miss: %d/%d equal (%d%%), %s, not EXACT: keep out of src/' % (eq, tot, 100 * eq // tot, note(who)),
                      '// symbol: %s, flags: %s' % (r['sym'], r['flags'])] + ['// tried: ' + t for t in tried] + [src.strip('\n'), ''])


def seed(args, addr, seen=None):
    """The best earlier source for addr (any worker's, or a saved near miss: state/nearmiss/<ADDR>-*best.cpp and
    maple-tools/nearmiss/<ADDR>-*.cpp, Codex's included; or the one the team shares, near_shared), compiled now:
    (ratio, src, sym, flags, out). Each is compiled as <ADDR>.cpp, since match.py reads the address from the file name
    (a near miss under its own name never compiled)."""
    seen = {} if seen is None else seen
    files = seen.setdefault('src', {})
    best = (-1.0, None, None, None, '')
    cands = (glob.glob('%s/nearmiss/%s-*best.cpp' % (harness.STATE_DIR, addr)) + glob.glob('%s/%s-*.cpp' % (harness.MAPLE, addr))
             + glob.glob('%s/*/harness/%s.cpp' % (harness.STATE_DIR, addr)))
    shared = near_shared(args.wt, addr)
    for p in cands + [None] * bool(shared[0]):
        try:
            if p is None:
                src = shared[0]
            else:
                with open(p, encoding='utf-8', errors='replace') as f:
                    src = f.read()
        except OSError:
            continue  # a worker can move a candidate while we are collecting files
        sym = p is None and shared[1] or 'Sub_' + addr
        if source_rules.banned(src) or not source_rules.includes_ok(src) or not src.strip() or (src.strip(), sym, '/O2') in files:
            continue
        for flags in ('/O2', '/O1'):
            out = compile_compare.compile_text(args.wt, src, addr, sym, flags)   # (alone in a fresh folder, as <ADDR>.cpp)
            files[src.strip(), sym, flags] = out
            _, tot, exact = compile_compare.score(out)
            if tot and compile_compare.rank(out) > best[0]:
                best = (compile_compare.rank(out), src, sym, flags, out)
            if exact:
                return best
    return best


def seed_note(best, packet_text=''):
    if best[1] is None:
        return ''
    m = compile_compare.SUMMARY.search(best[4])
    strategy = ('Preserve the matching parts and fix one difference.' if harness.alignment(best) >= .75
                else 'Use the listing to check the structure. Replace the approach if needed.')
    return ('\n\nEarlier best: %s. %s\n'
            '```cpp\n%s\n```\nsymbol: %s\nflags: %s\nIts compare output:\n%s'
            % (m.group(0) if m else '', strategy, best[1], best[2], best[3], compile_compare.feedback(best[4], packet_text)))
