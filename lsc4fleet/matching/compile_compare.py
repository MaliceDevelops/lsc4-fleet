"""Compiling a reply with tools/match.py and reading what came back: the verdict, the score, which words line
up with the game's (aligned), and the feedback the model gets next."""
import difflib, os, re, shutil, tempfile, types
from functools import lru_cache
from lsc4fleet.core import config, pinning, runner, source_rules
from lsc4fleet.matching import harness_feedback, model_calls
from lsc4fleet.batches import tools_hold


SUMMARY = re.compile(r'(\d+)/(\d+) equal, mine (\d+), theirs (\d+)')
CLERR = re.compile(r'\b(?:fatal )?error [A-Z]\d{4}\b')   # how cl names each error it stops on


class Run(str):
    """match.py's output, as the model is shown it, with its verdict (verdict()) beside it."""
    verdict = (0, 0, False)


def verdict(addr, rc, stdout):
    """(equal, total, exact) of one match.py run for addr; total 0 when it did not compile. match.py prints cl's messages
    only when cl fails, and a model's #pragma message, #line or #error can put any text there, a fake summary too: so only
    match.py's exit code says EXACT, and the score counts only from match.py's own last line, which names addr, in a run
    where cl printed no error."""
    last = (stdout.strip().splitlines() or [''])[-1]
    m = re.match(re.escape(addr.upper()) + r' \S+ [^:]*: (\d+)/(\d+) equal, mine (\d+), theirs (\d+), same order \d+% -> (NOT )?EXACT', last)
    if not m or CLERR.search(stdout):
        return 0, 0, False
    eq, _, mine, theirs = map(int, m.groups()[:4])
    return eq, max(mine, theirs), rc == 0 and not m.group(5)


def score(out):
    """(equal, total, exact) of a compile_check run; (0, 0, False) for anything else."""
    return getattr(out, 'verdict', (0, 0, False))


def compile_check(wt, path, sym, flags):
    """The file at path (in the clone, or anywhere), compiled by compile_bytes."""
    full = path if os.path.isabs(path) else wt + '/' + path
    if os.path.islink(full):
        return 'error: %s is a link: not compiled\n' % os.path.basename(path)
    return compile_bytes(wt, os.path.basename(full), open(full, 'rb').read(), sym, flags)


def compile_text(wt, src, addr, sym, flags):
    return compile_bytes(wt, addr + '.cpp', src.encode('utf-8'), sym, flags)   # match.py takes the address from the file's name


def compile_bytes(wt, name, raw, sym, flags):
    """raw compiled by match.py as the file name, alone in a fresh folder that's deleted afterwards, beside only the repo
    files it includes, as checked (repo_reach): cl looks in the file's own folder first, and the XDK's headers ask for some
    it doesn't ship (xbcrash.h for <xboxdbg.h>, d3dx9.h for "ObjBase.h"), so with src/ in reach an unchecked file of the
    repo's could put any file into the errors. INCLUDE is the XDK's headers only, and cl runs in that folder."""
    files = {}
    if (text := source_rules.plain(raw)) is None:
        return 'error: %s is not plain UTF-8 text (a NUL byte, or UTF-16): not compiled\n' % name
    bad = source_rules.repo_reach(wt, text, files=files)
    if bad:   # not compiled: its errors could quote a file from outside the repo
        return 'error: %s %s: not compiled\n' % (bad, source_rules.REPO_BAD)
    if why := tools_hold.flags_held(wt):   # match.py compiles a listed address with its matches.csv row's flags
        return 'error: not compiled: %s\n' % why
    if why := pinning.compiler_changed():
        return 'error: not compiled: %s\n' % why
    d = tempfile.mkdtemp(prefix='lsc4-try-')
    try:
        for n, b in files.items():   # (the file itself, if it includes its own name, is what cl finds there)
            if os.path.normcase(n) != os.path.normcase(name):   # in its folders, as in src/ (structs/rage/phCollider.h)
                os.makedirs(os.path.dirname(os.path.join(d, n)), exist_ok=True)
                open(os.path.join(d, n), 'wb').write(b)
        open(os.path.join(d, name), 'wb').write(raw)
        r = runner.match(wt, [os.path.join(d, name), sym, *flags.split()], runner.COMPILE_SECS, cwd=d)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    out = Run(unroot(unroot(unroot(r.stdout + r.stderr, d, ''), pinning.pins()['cl'], 'XDK/'), runner.xdk(), 'XDK/'))   # (feedback
    # blanks any other path)
    out.verdict = verdict(os.path.splitext(name)[0], r.returncode, r.stdout)
    return out


def unroot(text, root, short):
    """text with the folder root (either slash, any case) and the slash after it as short: cl names each file by its full
    path, and the model needs only "82000010.cpp(4) : error C2065" or "XDK/include/xbox/xtl.h(9)"."""
    if not root:
        return text
    return re.sub('(?i)' + r'[\\/]+'.join(map(re.escape, re.split(r'[\\/]+', root.rstrip('\\/')))) + r'[\\/]*', lambda m: short, text)


ROW = re.compile(r'(\*\*|  ) [0-9a-f]{8}  ')   # match.py's listing: '%s %08x  %-36s | %s', ** where a word differs
TARGET = re.compile(r'-?(0x)?[0-9a-f]+')   # a branch's last operand when it is an address, not a register


def branch_key(t):
    """A branch without its target (ours is relative, the game's absolute, and calls are relocated)."""
    op, _, rest = t.partition(' ')
    ops = [o.strip() for o in rest.split(',') if o.strip()]
    if op[:1] == 'b' and ops and TARGET.fullmatch(ops[-1]):
        ops = ops[:-1]
    return ' '.join([op] + [', '.join(ops)] if ops else [op])


MEM = re.compile(r'(-?(?:0x)?[0-9a-f]+)\((r\d+)\)$')   # a load or store's d(rA)


def global_keys(insns):
    """Each instruction's key for lining up, and whether ours holds the linker's placeholder (0) there. The part of a
    global's address the linker fills in is left out of the key: a lis's value, and the low half on an addi, load or
    store whose base register a lis set. Struct offsets on other registers stay in."""
    keys, hold, hi = [], [], set()
    for t in insns:
        op, _, rest = t.partition(' ')
        ops = [o.strip() for o in rest.split(',') if o.strip()]
        k, ph, m = branch_key(t), False, MEM.match(ops[-1]) if ops else None
        if op == 'lis' and len(ops) == 2:
            k, ph = 'lis ' + ops[0], ops[1] == '0'
        elif op == 'addi' and len(ops) == 3 and ops[1] in hi:
            k, ph = 'addi %s, %s' % (ops[0], ops[1]), ops[2] == '0'
        elif m and len(ops) == 2 and m.group(2) in hi:
            k, ph = '%s %s, (%s)' % (op, ops[0], m.group(2)), m.group(1) == '0'
        keys.append(k)
        hold.append(ph)
        if ops and not op.startswith(('st', 'b', 'cmp', 'mt')):   # its first operand is the register it writes
            if op == 'lis':
                hi.add(ops[0])
            else:
                hi.discard(ops[0])
    return keys, hold


@lru_cache(maxsize=32)
def aligned(out):
    """(instructions that line up, the longer side's count, difference lines) from match.py's listing, lined up by
    instruction rather than by position: one extra instruction near the top is one line, not every word after it.
    Local branch destinations are checked after alignment. A pair match.py marks equal counts
    as equal wherever it lines up."""
    mine, theirs, same, marked = [], [], set(), set()
    base = None
    for l in out.splitlines():
        if ROW.match(l):
            if base is None:
                base = int(l[3:11], 16)
            if l.startswith('**'):
                marked.add(len(mine))
            a, _, b = l[13:].partition(' | ')
            a, b = a.strip(), b.strip()
            if a:
                mine.append(a)
            if b:
                theirs.append(b)
            if l[:2] == '  ' and a and b and a != b and not a.startswith('.long'):
                same.add(a)
    if not theirs:
        return 0, 0, []
    mk, ph = global_keys(mine)
    sm = difflib.SequenceMatcher(None, mk, global_keys(theirs)[0], autojunk=False)
    lines, eq = [], 0
    edits = sm.get_opcodes()
    mapping = {i+k: j+k for op, i, end, j, stop in edits
               for k in range(min(end-i, stop-j))}
    for op, i1, i2, j1, j2 in edits:
        if op == 'equal':   # same key: a real difference only in a part ours doesn't leave to the linker
            for k in range(i2 - i1):
                a, b = mine[i1 + k], theirs[j1 + k]
                i, j = i1 + k, j1 + k
                jump = (harness_feedback.branch_difference(a, b, i, j, base, mapping, len(theirs))
                        if a.startswith('b') and (i != j or i in marked) else '')
                if jump:
                    lines.append(jump)
                elif branch_key(a) == branch_key(b) or ph[i] or a in same:
                    eq += 1
                else:
                    lines.append('+0x%X: yours `%s` | the game\'s `%s`' % (4 * (i1 + k), a, b))
            continue
        n = min(i2 - i1, j2 - j1)
        lines += ['+0x%X: yours `%s` | the game\'s `%s`' % (4 * (i1 + k), mine[i1 + k], theirs[j1 + k]) for k in range(n)]
        lines += ['+0x%X: extra in yours: `%s`' % (4 * i, mine[i]) for i in range(i1 + n, i2)]
        lines += ['+0x%X: missing from yours (the game has): `%s`' % (4 * j, theirs[j]) for j in range(j1 + n, j2)]
    if not lines and marked and SUMMARY.search(out) and not score(out)[2]:
        # A masked key or unknown disassembly must never make a failure look perfect.
        for i in sorted(marked):
            if i < min(len(mine), len(theirs)):
                lines.append("+0x%X: yours `%s` | the game's `%s`" % (4*i, mine[i], theirs[i]))
        eq = max(0, eq-len(lines))
    return eq, max(len(mine), len(theirs)), lines


def rank(out):
    """How close a compile is, for keeping the best attempt: 1.0 when EXACT, 0.0 when it did not compile, else mostly
    the aligned share with match.py's positional share as the tie-break (both 0-1, so the portal's percent holds)."""
    eq, tot, exact = score(out)
    if exact or not tot:
        return 1.0 if exact else 0.0
    a, at, _ = aligned(out)
    return min(0.999999, 0.999 * (a / at if at else eq / tot) + 0.001 * eq / tot)


VMX = {}   # a decoder's blob id -> its decode(word), or None when it can't be read


def vmx(word):
    """The VMX128 instruction a word holds (lvx128 v0, r0, r11), read by the Rust repo's vmx128dis.py as the row's batch pinned
    it (gx.py reads the game's words with the same file), or None. capstone, and so match.py, prints these words as .long."""
    pin = getattr(model_calls.CALLER, 'pin', None)
    if not pin:
        return None
    if pin not in VMX:
        try:
            mod = types.ModuleType('vmx128dis')
            exec(compile(tools_hold.pinned_bytes(pin), 'vmx128dis.py', 'exec'), mod.__dict__)
            VMX[pin] = mod.decode
        except Exception:
            VMX[pin] = None
    try:
        return VMX[pin](word) if VMX[pin] else None
    except Exception:
        return None


def decoded(out):
    """out with each .long word that is a VMX128 instruction written as one. In batches 15-38, 135 rows saw such words in
    their feedback, theirs and the game's: 33% matched, against 77% of the rest; the model could not read them."""
    text = re.sub(r'\.long 0x([0-9a-f]{8})\b', lambda m: vmx(int(m[1], 16)) or m[0], out)
    if text == out:
        return out
    r = Run(text)
    r.verdict = score(out)
    return r


def feedback(out, packet_text='', repeated=False):
    """What the model is told of a compile (the only way a compile's output reaches it), with every path on this PC and
    anything shaped like a key blanked: cl quotes file names, and a model can make it print more."""
    out = decoded(out)
    summ = [l for l in out.splitlines() if SUMMARY.search(l)]
    if not score(out)[1] or not summ:  # compile error: cl's own messages
        text = 'It did not compile:\n' + '\n'.join(out.strip().splitlines()[-25:])
    else:
        a, at, diff = aligned(out)
        rows = [l for l in out.splitlines() if ROW.match(l)]
        eq, total, exact = score(out)
        summary = SUMMARY.search(summ[-1])
        marks = harness_feedback.positional(rows)
        extra = []
        if not exact and marks and eq >= .7 * total and summary[3] == summary[4]:
            pcs = set(re.findall(r'^([0-9A-F]{8}) loads ', packet_text, re.M))
            tag, hint = harness_feedback.symptom(rows, marks, pcs, ', direct callee) ---' in packet_text)
            if tag:
                extra.append(tag + ('. Try: ' + hint if hint and not repeated else ''))
            # Include positional pairs that alignment turns into insert/delete operations.
            pairs = ['+0x%X %s | %s' % (k, u, v) for k, u, v in marks[:8]
                     if not any(('+0x%X:' % k) in l and u in l and v in l for l in diff)]
            if pairs:
                extra.append('By position (yours | game): ' + '; '.join(pairs))
        regs, shown = harness_feedback.renamed(harness_feedback.in_place(diff))   # (diff stays whole: pairs use it)
        if diff and not regs and not shown:   # (only in-place pairs: better those than no difference at all)
            shown = diff
        if not exact:
            extra += harness_feedback.moved(shown, ' '.join(extra))
        if not diff and not exact:
            shown = [l for l in rows if l.startswith('**')] or ['No differing words printed. Check size and symbol.']
        more = '\n(%d more not shown)' % (len(shown) - 40) if len(shown) > 40 else ''
        text = '%s\nLined up: %d of %d instructions match. Differences:\n%s%s' % (
            summ[-1], a, at, '\n'.join(regs + shown[:40] + extra), more)
    return config.scrub(config.paths(text))
