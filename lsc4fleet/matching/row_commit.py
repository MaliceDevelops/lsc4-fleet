"""An exact row into the worktree: its source to src/ (comments it doesn't need stripped, never a key), its
matches.csv line in address order, the README line, one commit with the worker's Agent line. Also the check that
the game image is the TU8 one, before any compile."""
import os, re, subprocess
from lsc4fleet.core import config, pinning, source_rules
from lsc4fleet.matching import compile_compare, fix_record, harness


def strip_comments(src):
    """The source with every comment gone but its first line (// 0x<address>: ...), so a model can't leave notes, or
    anything it read, in a committed file. Strings and character literals stay as they are."""
    first, _, rest = src.partition('\n')   # (a first line that a splice joins to the next isn't kept: the next is comment too)
    head = first + '\n' if re.match(r'\s*//\s*0x[0-9A-Fa-f]+:', first) and not re.search(r'\\|\?\?/', first) else ''
    body = rest if head else src
    rest = source_rules.uncomment(body)
    if source_rules.spliced(rest) != source_rules.uncomment(source_rules.spliced(body)):   # a line splice or trigraph moves where a comment starts or ends:
        rest = source_rules.uncomment(source_rules.spliced(body))             # cut them as cl reads them (the lines join)
    while any(m.group(0)[0] == '/' for m in source_rules.CMT.finditer(source_rules.spliced(rest))):
        rest = source_rules.uncomment(source_rules.spliced(rest))
    return head + re.sub(r'[ \t]+$', '', rest, flags=re.M)


def readme_insert(text, addr, src, flags):
    """README with this match's table row added in address order (JOIN.md section 14); the text is the source's first comment."""
    m = re.match(r'\s*//\s*0x[0-9A-Fa-f]+:\s*(.+)', src)
    line = '| %s | %s | %s |' % (addr, (m.group(1).strip() if m else '-').replace('|', '/'), flags)
    rows = text.split('\n')
    idx = [i for i, l in enumerate(rows) if re.match(r'\| [0-9A-F]{8} \|', l)]
    rows.insert(next((i for i in idx if int(rows[i][2:10], 16) > int(addr, 16)), idx[-1] + 1), line)
    return '\n'.join(rows)


def commit_text(src, line=''):
    """src as it's committed: every comment cut but the first line (strip_comments), and a path in that line blanked (a
    comment: that changes no code); None when what's left, or the matches.csv line, names a place on this PC, as
    blanking a string would change the code. None as well for a NUL (plain): git would take the file for binary."""
    if '\0' in src:
        return None
    src = strip_comments(src)
    first, nl, rest = src.partition('\n')
    if re.match(r'\s*//', first):
        src = config.paths(first) + nl + rest
    return None if config.local(src) or config.local(line) else src


def keyish(src):
    """A saved key, or anything shaped like a key or token, in a model's source (config.scrub would blank it)."""
    return config.scrub(src) != src


def image_ok():
    """The game image the compiles read: the TU8 image.bin (config.is_image), or the harness stops."""
    if not config.is_image(config.load()['image']):
        raise SystemExit("the game image in Settings is not the TU8 image.bin (%d bytes, starting MZ): fix it there" % config.IMAGE_SIZE)


def commit(args, results):
    wt, agent = args.wt, config.line(args.worker, harness.BACKENDS[args.worker])
    git = lambda *a: subprocess.run([pinning.exe('git'), '-C', wt, *a], capture_output=True, text=True)
    assert 'noreply.github.com' in git('config', 'user.email').stdout, 'set your GitHub noreply address first (Set up repos does it)'
    assert not git('status', '--porcelain').stdout.strip(), 'worktree is not clean'
    for r in sorted((r for r in results if r['exact']), key=lambda r: int(r['addr'], 16)):
        if keyish(r['src']):   # a model that read a key on this PC could hide it in a comment: never committed
            print('row %s (%s): its source holds a saved key or something shaped like one: not committed' % (r['n'], r['addr'])); continue
        line = '%s,%s,%s' % (r['addr'], r['sym'], r['flags'])
        if (src := commit_text(r['src'], line)) is None:   # (the README row's text is its first line; the compile below checks the rest)
            print('row %s (%s): its source names a place on this PC (your home or user name, this app, the XDK or the image): '
                  'not committed' % (r['n'], r['addr'])); continue
        r['src'] = src
        open('%s/src/%s.cpp' % (wt, r['addr']), 'w', encoding='utf-8', newline='\n').write(r['src'])
        rows = open(wt + '/matches.csv', newline='').read().splitlines()
        k = next((j for j in range(1, len(rows)) if int(rows[j][:8], 16) > int(r['addr'], 16)), len(rows))
        rows.insert(k, line)
        open(wt + '/matches.csv', 'w', newline='').write('\n'.join(rows) + '\n')
        readme = open(wt + '/README.md', encoding='utf-8', newline='').read()
        open(wt + '/README.md', 'w', encoding='utf-8', newline='').write(readme_insert(readme, r['addr'], r['src'], r['flags']))
        out = compile_compare.compile_check(wt, 'src/%s.cpp' % r['addr'], r['sym'], r['flags'])
        if not compile_compare.score(out)[2]:  # never commit what does not verify from src/
            git('checkout', '--', 'matches.csv', 'README.md'); os.remove('%s/src/%s.cpp' % (wt, r['addr'])); continue
        if r.get('fix'):
            os.makedirs(wt + '/fixes', exist_ok=True)
            open('%s/fixes/%s.json' % (wt, r['addr']), 'w', encoding='utf-8', newline='\n').write(fix_record.text(r['fix']))
            git('add', 'fixes/%s.json' % r['addr'])
        git('add', 'matches.csv', 'README.md', 'src/%s.cpp' % r['addr'])
        what = 'match %s (past the table)' % r['addr'] if r['n'] == '-' else 'match row %s (%s)' % (r['n'], r['addr'])
        git('commit', '-q', '-m', '%s: %s\n\nAgent: %s' % (args.issue, what, agent))
        print('committed row %s (%s)' % (r['n'], r['addr']))
