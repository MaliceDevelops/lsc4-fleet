"""The Rust port of a row, as context for its C++ prompt: the items on the Rust repo's main whose doc comment cites
the address (`/// Port of ... (0x82A19E30)`, `/// Ports: 0x8250E108, 0x825109B0`). A mention elsewhere (a caller, a
const) doesn't count. Most unfinished rows and near misses have one (12-16: 2,578 of 3,651 and 1,119 of 1,485): it
shows what the function does (its types, fields and results), not how the C++ is laid out.
The files come from functions.csv's cited_in (state/rust's sparse checkout has it), then `git show` of those few only:
state/rust is a blob-less clone, so a grep of rust/crates would download every file. Read as text, never run.
"""
import csv, functools, re, subprocess
from lsc4fleet.core import config, pinning

DOC = re.compile(r'\s*(///|#\[)')
ITEM = re.compile(r'\s*(pub(\([^)]*\))?\s+)?((const|async|unsafe|extern\s+"C")\s+)*'
                  r'(fn|impl|struct|enum|trait|mod|const|static|type|union)\b')
MAX_LINES = 250   # the whole answer; a long port is cut there


def item(lines, at):
    """(start, end) of the item whose doc block holds line `at`, its docs and attributes included; None when the
    block heads no item. ponytail: braces are counted as text (one in a string or char miscounts); MAX_LINES caps it."""
    i = at
    while i < len(lines) and DOC.match(lines[i]):
        i += 1
    if i >= len(lines) or not ITEM.match(lines[i]):
        return None
    s = at
    while s > 0 and DOC.match(lines[s - 1]):
        s -= 1
    depth, opened = 0, False
    for j in range(i, len(lines)):
        depth += lines[j].count('{') - lines[j].count('}')
        opened = opened or '{' in lines[j]
        if (opened and depth <= 0) or (not opened and lines[j].rstrip().endswith(';')):
            return s, j + 1
    return s, len(lines)


@functools.lru_cache(1)
def _cited():
    """{address: the Rust files on main citing it}, from state/rust's functions.csv; {} without one."""
    try:
        f = open(config.RUST_CLONE + '/rust/docs/function-index/functions.csv', encoding='utf-8', newline='')
    except OSError:
        return {}
    with f:
        return {r['address'].upper(): [c.strip()[5:] for c in (r.get('cited_in') or '').split(';')
                                       if c.strip().startswith('main:')] for r in csv.DictReader(f)}


@functools.lru_cache(256)
def _show(path):
    return subprocess.run([pinning.exe('git'), *config.CRED, '-C', config.RUST_CLONE, 'show', 'origin/main:' + path], capture_output=True,
                          timeout=120, text=True, encoding='utf-8', errors='replace', creationflags=config.NOWIN).stdout


def port(addr, cited=_cited, show=_show):
    """The Rust items porting addr, each headed by its file and line, at most MAX_LINES lines; '' when none."""
    a = addr.upper()
    cite = re.compile(r'(?<![0-9A-Za-z_])(0x)?%s_?%s(?![0-9A-Za-z_])' % (a[:4], a[4:]), re.I)
    out = []
    for f in sorted(set(cited().get(a, ()))):
        if not (f.startswith('rust/crates/') and f.endswith('.rs')) or '/tests/' in f or \
                ('/examples/' in f and '/renderready_parts/' not in f):
            continue
        lines, done = show(f).splitlines(), set()
        for at, l in enumerate(lines):
            span = l.lstrip().startswith('///') and cite.search(l) and item(lines, at)
            if span and span not in done:
                done.add(span)
                out += ['// %s:%d' % (f, span[0] + 1)] + lines[span[0]:span[1]]
    return '\n'.join(out[:MAX_LINES] + (['// ... (cut)'] if len(out) > MAX_LINES else []))
