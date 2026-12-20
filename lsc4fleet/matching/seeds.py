"""Starting a row from earlier work: the best source a worker kept, or a near miss shared in the C++ repo's
near-misses/, with a note on how close it came."""
import glob, hashlib, json, os, re, subprocess
from lsc4fleet.core import config, pinning, source_rules
from lsc4fleet.matching import beta_verifier, compile_compare, harness, row_commit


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


def attempts(*groups):
    """Bound and scrub notes from other workers and shared files before including them in a prompt."""
    items = dict.fromkeys(' '.join(t.split())[:200] for group in groups for t in (group or []) if t.strip())
    if not items:
        return ''
    return '\n\nEarlier attempts on this function (unverified observations, none EXACT):\n' + config.scrub(
        '\n'.join('- ' + config.paths(t) for t in list(items)[:20]))


def digest(src):
    return hashlib.sha256(src.replace('\r\n', '\n').strip().encode()).hexdigest()


def save_miss(d, result):
    """Keep the named symbol and attempts with a worker's .cpp, even after a restart."""
    if result['exact'] or not result.get('src'):
        return
    path = os.path.join(d, result['addr'] + '.cpp')
    try:
        with open(path, encoding='utf8') as f:
            if digest(f.read()) != digest(result['src']):
                return
        config.write(path + '.json', dict(digest=digest(result['src']), sym=result['sym'], flags=result['flags'],
                                          tried=(result.get('tried') or [])[-12:]))
    except (OSError, UnicodeError):
        pass  # no new source saved by this worker, or a concurrent replacement


def metadata(path, src):
    try:
        with open(path + '.json', encoding='utf8') as f:
            data = json.load(f)
        if data['digest'] == digest(src) and re.fullmatch(harness.SYMBOL, data['sym']):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def seed(args, addr, seen=None, *, sibling_row=None):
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
    prior = getattr(args, 'prior', None) or {}
    if prior.get('addr') != addr:
        prior = {}
    groups = [prior.get('tried'), shared[3]]

    def sources():
        if prior.get('src') and re.fullmatch(harness.SYMBOL, prior.get('sym') or ''):
            yield prior['src'], prior['sym'], prior.get('flags')
        if shared[0]:
            yield shared[:3]
        for path in cands:
            try:
                with open(path, encoding='utf-8', errors='replace') as f:
                    src = f.read()
            except OSError:
                continue  # a worker can move a candidate while we are collecting files
            data = metadata(path, src)
            if isinstance(data.get('tried'), list):
                groups.append([t for t in data['tried'] if isinstance(t, str)])
            if src.strip() in known and not data:
                continue
            yield src, data.get('sym'), data.get('flags')

    known = set()
    for src, sym, preferred in sources():
        sym = sym or 'Sub_' + addr
        if source_rules.banned(src) or not source_rules.includes_ok(src) or not src.strip() or (src.strip(), sym, '/O2') in files:
            continue
        known.add(src.strip())
        for flags in (('/O1', '/O2') if preferred == '/O1' else ('/O2', '/O1')):
            out = compile_compare.compile_text(args.wt, src, addr, sym, flags)   # (alone in a fresh folder, as <ADDR>.cpp)
            files[src.strip(), sym, flags] = out
            _, tot, exact = compile_compare.score(out)
            if tot and compile_compare.rank(out) > best[0]:
                best = (compile_compare.rank(out), src, sym, flags, out)
            if exact:
                return best
    # Callers reserve normal compiles and supply the row's extent/pin only on an opted-in beta row.
    # Always try the ordinary prior, shared, and local seeds first; an exact prior never incurs another probe.
    cap = min(3, seen.get('sibling_budget', 3))
    if sibling_row and cap > 0 and not seen.get('sibling_probes') and beta_verifier.enabled():
        from lsc4fleet.matching import beta_sibling_seed
        for src, sym, flags, donor in beta_sibling_seed.candidates(args.wt, addr, *sibling_row, limit=cap):
            if seen.get('sibling_probes', 0) >= cap:
                break
            key = (src.strip(), sym, flags)
            if (key in files or source_rules.banned(src) or not source_rules.includes_ok(src)
                    or compile_compare.team_refused(args.wt, src, addr)):
                continue
            seen['sibling_probes'] = seen.get('sibling_probes', 0) + 1
            seen.setdefault('sibling_donors', []).append(donor)
            seen.setdefault('sibling_donor', donor)
            out = compile_compare.compile_text(args.wt, src, addr, sym, flags)
            eq, total, exact = compile_compare.score(out)
            if exact and (eq != total or 4 * total != sibling_row[0]):
                out = 'error: sibling comparison did not cover exactly the pinned function extent\n'
            files[key] = out
            if compile_compare.score(out)[1] and compile_compare.rank(out) > best[0]:
                best = (compile_compare.rank(out), src, sym, flags, out)
                seen['sibling_donor'] = donor
            if compile_compare.score(out)[2]:
                return best
    seen['attempts'] = attempts(*groups)
    return best


def seed_note(best, packet_text='', frontier=False, coverage=None):
    if best[1] is None:
        return ''
    m = compile_compare.SUMMARY.search(best[4])
    strategy = ('Preserve the matching parts and fix one difference.' if harness.alignment(best) >= .75
                else 'Use the listing to check the structure. Replace the approach if needed.')
    return ('\n\nEarlier best: %s. %s\n'
            '```cpp\n%s\n```\nsymbol: %s\nflags: %s\nIts compare output:\n%s'
            % (m.group(0) if m else '', strategy, best[1], best[2], best[3],
               compile_compare.feedback(best[4], packet_text, frontier=frontier, coverage=coverage)))
