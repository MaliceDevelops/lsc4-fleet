"""Compiling a reply with tools/match.py and reading what came back: the verdict, the score, which words line
up with the game's (aligned), and the feedback the model gets next."""
import ast, difflib, os, re, shutil, subprocess, tempfile, types
from functools import lru_cache
from lsc4fleet.core import config, pinning, runner, source_rules
from lsc4fleet.matching import beta_verifier, coverage_feedback, harness_feedback, model_calls, structural_feedback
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


# The C++ repo's own rule (tools/match.py since 12-15, its README's "Write the function in C++"): a source with a
# decompiler's names, any #pragma or inline asm is refused before it is compiled, but for the rows matched before the
# rule (its lists). compile_bytes applies the same rule, so such a row never counts as EXACT here and never goes out in
# a PR the team's checker then holds. The rules and lists are read as data from the match.py of the tools/ this PC OK'd
# (tools_hold.tools_seen): parsed, never run, so no repo code runs that didn't before, and they change only with an OK.
# match.py's refused() itself is copied (team_refused): its rules change, the way it applies them hasn't.
TEAM_FIX = ("Name each thing for what it is (Sub_<address>, g_<address>, field_<offset>, or what it holds), never "
            "with a decompiler's name (param_1, local_50, uVar3, iStack_10, FUN_<address>, DAT_<address>); write no "
            "#pragma of any kind and no inline asm (__asm, __emit, __gregister_get/set).")
TEAM_BAD = set()   # tools/ trees whose match.py rules could not be read (said once each)


def rules_of(text):
    """match.py's RULES ((label, regex, the rows it lets pass) each) from its text. Its top-level constants are
    evaluated as data only: strings, numbers, tuples, %, names set above them, re.compile, re's flags and
    {int(a, 16) for a in '...'.split()}. () for a match.py from before the rule; ValueError for RULES in another
    shape."""
    env, body = {}, ast.parse(text).body

    def val(n):
        if isinstance(n, ast.Constant) and type(n.value) in (str, int):
            return n.value
        if isinstance(n, ast.Name):
            return env[n.id]
        if isinstance(n, ast.Tuple):
            return tuple(map(val, n.elts))
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Mod) and isinstance(left := val(n.left), str):
            return left % val(n.right)
        if (isinstance(n, ast.Attribute) and ast.unparse(n.value) == 're'
                and isinstance(getattr(re, n.attr, None), re.RegexFlag)):
            return getattr(re, n.attr)
        if isinstance(n, ast.Call) and ast.unparse(n.func) == 're.compile' and not n.keywords:
            return re.compile(*map(val, n.args))
        if isinstance(n, ast.SetComp) and len(n.generators) == 1 and not n.generators[0].ifs:
            g = n.generators[0]
            if (ast.unparse(n.elt) == 'int(%s, 16)' % ast.unparse(g.target) and isinstance(g.iter, ast.Call)
                    and not g.iter.args and ast.unparse(g.iter.func).endswith('.split')
                    and isinstance(g.iter.func.value, ast.Constant) and isinstance(g.iter.func.value.value, str)):
                return frozenset(int(a, 16) for a in g.iter.func.value.value.split())
        raise ValueError('cannot read %s' % ast.unparse(n)[:60])
    for st in body:
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
            try:
                env[st.targets[0].id] = val(st.value)
            except (ValueError, KeyError, TypeError, re.error):
                env.pop(st.targets[0].id, None)   # (HERE = os.path..., and the like: never needed)
    if 'RULES' not in env:
        if any(isinstance(st, ast.Assign) and 'RULES' in map(ast.unparse, st.targets) for st in body):
            raise ValueError('its RULES are not plain data')
        return ()
    rules = env['RULES']
    if not (isinstance(rules, tuple) and rules and all(
            isinstance(r, tuple) and len(r) == 3 and isinstance(r[0], str) and isinstance(r[1], re.Pattern)
            and isinstance(r[2], frozenset) for r in rules)):
        raise ValueError('its RULES are not (label, regex, rows) each')
    return rules


@lru_cache(maxsize=4)
def _team_rules(wt, tree):
    r = subprocess.run([pinning.exe('git'), '-C', wt, 'cat-file', 'blob', tree + ':match.py'], capture_output=True,
                       timeout=60, creationflags=config.NOWIN)
    if r.returncode:
        raise ValueError('git could not read it: %s' % r.stderr.decode('utf-8', 'replace').strip()[:100])
    return rules_of(r.stdout.decode('utf-8'))


def team_rules(wt):
    """rules_of() the match.py in the C++ repo's tools/ as OK'd on this PC (its tree in tools_seen), read from wt's git
    objects; () with none OK'd or one that can't be read (said once: then only match.py's own runs refuse such a
    source)."""
    tree = ((tools_hold.tools_seen().get('cpp') or {}).get('tree') or '').split()[:1]
    try:
        return _team_rules(wt, tree[0]) if tree else ()
    except (OSError, SyntaxError, ValueError, UnicodeDecodeError, re.error, subprocess.SubprocessError) as e:
        if tree[0] not in TEAM_BAD:
            TEAM_BAD.add(tree[0])
            print("the C++ repo's tools/match.py source rules could not be read (%s): only its own runs refuse such a "
                  "source" % e, flush=True)
        return ()


def team_refused(wt, src, addr):
    """What in src, the source of the row at addr, the C++ repo's match.py refuses before compiling it, in its words
    ('decompiler name local_58 (line 12); #pragma intrinsic(x) (line 3)'), or ''. Its refused(), on team_rules(wt)."""
    rules = team_rules(wt)
    if not rules:
        return ''
    a = int(addr, 16) if re.fullmatch(r'[0-9A-Fa-f]{8}', addr) else -1
    text = src.replace('\r\n', '\n').replace('\r', '\n')   # (match.py reads the file with universal newlines)
    code = re.sub(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'',
                  lambda m: re.sub(r'[^\n]', ' ', m.group()), text, flags=re.S)
    why = {}
    for rule, pat, old in rules:
        for m in pat.finditer(code) if a not in old else ():
            seen = text[m.start():m.start() + len(m.group().rstrip())].strip()   # as written, no trailing comment
            why.setdefault(rule + seen, code.count('\n', 0, m.start()) + 1)
    return '; '.join('%s (line %d)' % kv for kv in why.items())


def compile_check(wt, path, sym, flags):
    """The file at path (in the clone, or anywhere), compiled by compile_bytes."""
    full = path if os.path.isabs(path) else wt + '/' + path
    if os.path.islink(full):
        return 'error: %s is a link: not compiled\n' % os.path.basename(path)
    return compile_bytes(wt, os.path.basename(full), open(full, 'rb').read(), sym, flags)


def compile_text(wt, src, addr, sym, flags):
    return compile_bytes(wt, addr + '.cpp', src.encode('utf-8'), sym, flags)   # match.py takes the address from the file's name


def compile_bytes(wt, name, raw, sym, flags, *, require_sandbox=False):
    """raw compiled by match.py as the file name, alone in a fresh folder that's deleted afterwards, beside only the repo
    files it includes, as checked (repo_reach): cl looks in the file's own folder first, and the XDK's headers ask for some
    it doesn't ship (xbcrash.h for <xboxdbg.h>, d3dx9.h for "ObjBase.h"), so with src/ in reach an unchecked file of the
    repo's could put any file into the errors. INCLUDE is the XDK's headers only, and cl runs in that folder."""
    settings = config.load() if require_sandbox else None
    if require_sandbox and not runner.boxed(settings):
        return 'error: CPU preflight requires configured Docker: not compiled\n'
    files = {}
    if (text := source_rules.plain(raw)) is None:
        return 'error: %s is not plain UTF-8 text (a NUL byte, or UTF-16): not compiled\n' % name
    if why := team_refused(wt, text, os.path.splitext(name)[0]):   # as the team's match.py: not compiled, never EXACT
        return "error: REFUSED by the C++ repo's tools/match.py, not compiled: %s. %s\n" % (why, TEAM_FIX)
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
        run_kwargs = {'s': settings} if require_sandbox else {}
        r = runner.match(wt, [os.path.join(d, name), sym, *flags.split()], runner.COMPILE_SECS, cwd=d, **run_kwargs)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    out = Run(unroot(unroot(unroot(r.stdout + r.stderr, d, ''), pinning.pins()['cl'], 'XDK/'), runner.xdk(), 'XDK/'))   # (feedback
    # blanks any other path)
    out.verdict = verdict(os.path.splitext(name)[0], r.returncode, r.stdout)
    if beta_verifier.enabled() and out.verdict[1]:
        out.beta_source_id = beta_verifier.source_id(name, raw, files)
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


TABLE = re.compile(r'lwz r(1[6-9]|2[0-3]), (-?(?:0x)?[0-9a-f]+)\(r(\d+)\)$')   # an image address, read as an instruction
EMPTY = '.long 0x00000000'   # ours there: the linker fills it in


def table_rows(mine, theirs, base):
    """Where the game's words are a switch's jump table: {index} in theirs. A table holds addresses inside this function,
    which its listing shows as `lwz r16, 0x257c(r21)`, where ours has an empty word. Empty when ours has no such word:
    then the game's are instructions."""
    found = set()
    if base is not None and EMPTY in mine:
        for j, text in enumerate(theirs):
            if m := TABLE.match(text.partition('   <- ')[0]):   # (without match.py's reason)
                to = 0x80000000 | int(m[1]) << 21 | int(m[3]) << 16 | int(m[2], 0) & 0xffff
                if base <= to < base + 4 * len(theirs) and to % 4 == 0:
                    found.add(j)
    return found


@lru_cache(maxsize=32)
def aligned(out):
    """(instructions that line up, the longer side's count, difference lines) from match.py's listing, lined up by
    instruction rather than by position: one extra instruction near the top is one line, not every word after it.
    Local branch destinations are checked after alignment. A pair match.py marks equal counts
    as equal wherever it lines up, and so does a jump table's entry, unless match.py marks that very pair. match.py's
    reason for marking a pair (a call's target, the value a load reads: #1629) is kept out of the game's word, so it
    can't move the alignment, and is said on that pair's line: its words can be equal but for the part the linker fills
    in."""
    mine, theirs, same, marked, notes = [], [], set(), set(), {}
    base = None
    for l in out.splitlines():
        if ROW.match(l):
            if base is None:
                base = int(l[3:11], 16)
            if l.startswith('**'):
                marked.add(len(mine))
            a, b, why = harness_feedback.split_row(l)
            if why and a and b:
                notes[len(mine)] = why
            if a:
                mine.append(a)
            if b:
                theirs.append(b)
            if l[:2] == '  ' and a and b and a != b and not a.startswith('.long'):
                same.add(a)
    if not theirs:
        return 0, 0, []
    mk, ph = global_keys(mine)
    tk, tables = global_keys(theirs)[0], table_rows(mine, theirs, base)
    if tables:
        mk = [EMPTY if t == EMPTY else k for t, k in zip(mine, mk)]
        tk = [EMPTY if j in tables else k for j, k in enumerate(tk)]
    sm = difflib.SequenceMatcher(None, mk, tk, autojunk=False)
    lines, eq = [], 0
    edits = sm.get_opcodes()
    mapping = {i+k: j+k for op, i, end, j, stop in edits
               for k in range(min(end-i, stop-j))}

    def pair(i, j):
        line = '+0x%X: yours `%s` | the game\'s `%s`' % (4 * i, mine[i], theirs[j])
        why = notes.get(i) if i == j and i in marked else ''   # a reason is about the pair at one position
        if why:
            value = harness_feedback.loaded(why)
            line += (": yours loads %s, the game's %s" % value) if value else ' (match.py: %s)' % why
        return line

    for op, i1, i2, j1, j2 in edits:
        if op == 'equal':   # same key: a real difference only in a part ours doesn't leave to the linker
            for k in range(i2 - i1):
                a, b = mine[i1 + k], theirs[j1 + k]
                i, j = i1 + k, j1 + k
                jump = (harness_feedback.branch_difference(a, b, i, j, base, mapping, len(theirs))
                        if a.startswith('b') and (i != j or i in marked) else '')
                if jump:
                    lines.append(jump)
                elif i == j and i in marked and i in notes:   # before the placeholder: the linker's part is what differs
                    lines.append(pair(i, j))
                elif (branch_key(a) == branch_key(b) or ph[i] or a in same
                      or a == EMPTY and j in tables and not (i == j and i in marked)):
                    eq += 1
                else:
                    lines.append(pair(i, j))
            continue
        n = min(i2 - i1, j2 - j1)
        lines += [pair(i1 + k, j1 + k) for k in range(n)]
        lines += ['+0x%X: extra in yours: `%s`' % (4 * i, mine[i]) for i in range(i1 + n, i2)]
        lines += ['+0x%X: missing from yours (the game has): `%s`' % (4 * j, theirs[j]) for j in range(j1 + n, j2)]
    if not lines and marked and SUMMARY.search(out) and not score(out)[2]:
        # A masked key or unknown disassembly must never make a failure look perfect.
        for i in sorted(marked):
            if i < min(len(mine), len(theirs)):
                lines.append(pair(i, i))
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
    it (gx.py reads the game's words with the same file), or None. match.py printed them as .long before C++ #1673,
    and a few as other instructions (MISREAD)."""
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


# Capstone 5 reads some VMX128 words as POWER8/9 instructions the console doesn't have, and match.py before C++ #1673
# prints them as such (lvx128 v32 as vcmpequd v0, v0, v0): each mnemonic's fixed bits and the shift of each register
# it prints, in order, give the word back. Found by reading every op 4/5/6 word form with capstone and vmx128dis.py;
# tests/test_harness.py checks each one against capstone.
MISREAD = {'maddhd': (0x10000030, 4), 'maddhdu': (0x10000031, 4), 'maddld': (0x10000033, 4),
           'vaddeuqm': (0x1000003C, 4), 'vaddecuq': (0x1000003D, 4), 'vsubeuqm': (0x1000003E, 4),
           'vsubecuq': (0x1000003F, 4), 'vpermr': (0x1000003B, 4),
           'vabsdub': (0x10000403, 3), 'vabsduh': (0x10000443, 3), 'vcmpequd': (0x100000C7, 3),
           'vcmpgtsd': (0x100003C7, 3), 'vcmpgtud': (0x100002C7, 3), 'vcmpneb': (0x10000007, 3),
           'vcmpneb.': (0x10000407, 3), 'vcmpneh': (0x10000047, 3), 'vcmpneh.': (0x10000447, 3),
           'vcmpnew': (0x10000087, 3), 'vcmpnezb.': (0x10000507, 3), 'vcmpnezh.': (0x10000547, 3),
           'vcmpnezw': (0x10000187, 3), 'vpopcntb': (0x10000703, 2), 'vpopcnth': (0x10000743, 2)}
SHIFTS = {2: (21, 11), 3: (21, 16, 11), 4: (21, 16, 11, 6)}   # how many registers -> their fields
MISREAD_TEXT = re.compile(r'(?<![\w.])(%s) ([rv]\d+(?:, [rv]\d+)*)(?![\w,])'
                          % '|'.join(map(re.escape, sorted(MISREAD, key=len, reverse=True))))


def misread(m):
    """The word behind a MISREAD_TEXT match, or None."""
    fixed, n = MISREAD[m[1]]
    regs = [int(r[1:]) for r in m[2].split(', ')]
    if len(regs) != n or max(regs) > 31:
        return None
    return fixed | sum(r << s for r, s in zip(regs, SHIFTS[n]))


def decoded(out):
    """out with each .long word that is a VMX128 instruction written as one. In batches 15-38, 135 rows saw such words in
    their feedback, theirs and the game's: 33% matched, against 77% of the rest; the model could not read them.
    In listing rows, a MISREAD instruction that is one too."""
    text = re.sub(r'\.long 0x([0-9a-f]{8})\b', lambda m: vmx(int(m[1], 16)) or m[0], out)
    one = lambda m: (w := misread(m)) is not None and vmx(w) or m[0]
    text = ''.join(MISREAD_TEXT.sub(one, line) if ROW.match(line) else line for line in text.splitlines(keepends=True))
    if text == out:
        return out
    r = Run(text)
    r.verdict = score(out)
    return r


def beta_shadow(out):
    """Opt-in JSON-ready observations for one complete stock listing. Never a verdict or ranking input."""
    if beta_verifier.enabled() and (s := beta_verifier.listing(out, score(out))):
        return beta_verifier.shadow(s)
    return None


def beta_flag_note(files, src, sym, flags, *, frontier=False, repeated=False):
    """One already-built, same-source comparison, isolated to a *single row's pinned* file cache.

    Do not spend a compile. The manifest can override requested flags: require the
    *actual* recipe in both last lines, a shared retail listing and staged inputs.
    No cross-platform compiler behavior or 'best' flag is inferred.
    """
    if not frontier or repeated or not beta_verifier.enabled() or not tools_hold.FLAGS.fullmatch(flags or ''):
        return ''
    suffix = ' /GR' if flags.endswith(' /GR') else ''
    options = ['/O1' + suffix, '/O2' + suffix]
    raw = [files.get((src.strip(), sym, opt)) for opt in options]
    if (not all(raw) or score(raw[options.index(flags)])[2] or not getattr(raw[0], 'beta_source_id', None)
            or raw[0].beta_source_id != getattr(raw[1], 'beta_source_id', None)):
        return ''
    runs = [beta_verifier.listing(out, score(out)) for out in raw]
    if not all(runs) or any(s.flags != opt for s, opt in zip(runs, options)):
        return ''
    a, b = runs
    if (a.address, a.symbol, a.base, a.game) != (b.address, b.symbol, b.base, b.game):
        return ''
    if a.mine == b.mine:
        return ('\nSame-source flag check: %s and %s printed identical candidate instructions (%d words); '
                'no observed shape change, not a referent check.' % (a.flags, b.flags, len(a.mine)))
    shape = ['%s: %d words, %d decoded bl/bla, %d/%d positional' %
             (s.flags, len(s.mine), len(structural_feedback.direct_links(s.mine)),
              s.equal, max(len(s.mine), len(s.game))) for s in runs]
    return '\nSame-source flag check: ' + '; '.join(shape) + '. Hold flags fixed to isolate the next source edit.'


@lru_cache(maxsize=4)
def _diagnostic_edits(mine, game, locked):
    # This extra alignment exists only in beta feedback. The normal cache,
    # scores and acceptance never consume these keys or these edits. A run
    # of equal stock positions stays put: a repeated bl key shouldn't move
    # an already accepted prefix to a *different* retail call.
    mk, gk = global_keys(mine)[0], global_keys(game)[0]
    tail = difflib.SequenceMatcher(None, mk[locked:], gk[locked:], autojunk=False).get_opcodes()
    return ([('equal', 0, locked, 0, locked)] if locked else []) + [
        (tag, i+locked, end+locked, j+locked, stop+locked) for tag, i, end, j, stop in tail]


def coverage(out):
    """Opt-in read-only stock-listing coverage summary. Never a verdict or ranking input."""
    return coverage_feedback.analyze(decoded(out))


def feedback(out, packet_text='', repeated=False, frontier=False, coverage=None):
    """What the model is told of a compile (the only way a compile's output reaches it), with every path on this PC and
    anything shaped like a key blanked: cl quotes file names, and a model can make it print more."""
    stock = out
    out = decoded(out)
    summ = [l for l in out.splitlines() if SUMMARY.search(l)]
    if not score(out)[1] or not summ:  # compile error: cl's own messages
        text = 'It did not compile:\n' + '\n'.join(out.strip().splitlines()[-25:])
    else:
        a, at, diff = aligned(out)
        rows = [l for l in out.splitlines() if ROW.match(l)]
        eq, total, exact = score(out)
        summary = SUMMARY.search(summ[-1])
        cov_on = coverage_feedback.enabled() if coverage is None else bool(coverage)
        cov_report = coverage_feedback.analyze(out) if cov_on and not exact else None
        below_half_gate = bool(cov_report and cov_report.get('below_half_gate'))
        cov_lines = coverage_feedback.format_lines(cov_report) if cov_report else []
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
        in_place_diff = harness_feedback.in_place(diff)   # (diff stays whole: pairs use it)
        if below_half_gate:
            regs, shown = [], in_place_diff
        else:
            regs, shown = harness_feedback.renamed(in_place_diff)
            if diff and not regs and not shown:   # (only in-place pairs: better those than no difference at all)
                shown = diff
        if not exact and not below_half_gate:
            extra += harness_feedback.moved(shown, ' '.join(extra))
        if not diff and not exact:
            shown = [l for l in rows if l.startswith('**')] or ['No differing words printed. Check size and symbol.']
        limit = 96 if frontier else 40
        more = '\n(%d more not shown)' % (len(shown) - limit) if len(shown) > limit else ''
        if frontier and more:
            shown = shown[:72] + [more.strip()] + shown[-24:]
            more = ''
        else:
            shown = shown[:limit]
        if frontier and not exact and marks and not repeated:
            extra.append(harness_feedback.neighborhoods(rows, marks))
            if beta_verifier.enabled() and (s := beta_verifier.listing(stock, score(stock))):
                visible = s if out is stock else beta_verifier.listing(out, score(out))
                if visible:
                    # Lead with the verifier's first marked row before a long/truncated diff.
                    edits = _diagnostic_edits(visible.mine, visible.game, s.marks[0])
                    regs = structural_feedback.frontier(s, visible, edits, len(diff), packet_text) + regs
        values = [] if exact else [v for v in (harness_feedback.loaded_values(rows), harness_feedback.marked_targets(rows))
                                   if v]   # first, by place: a long or shifted diff can't hide them
        # The aligned count ("Lined up") is what the harness ranks by: lead with it so the model's
        # headline metric matches the ranking metric. match.py's own summary line (with mine/theirs,
        # same-order %, NOT EXACT reason and other context) stays on its own second line.
        text = 'Lined up: %d of %d lined up (by position: %d/%d equal).\n%s\nDifferences:\n%s%s' % (
            a, at, int(summary[1]), int(summary[2]), summ[-1],
            '\n'.join(values + cov_lines + regs + shown + extra), more)
    return config.scrub(config.paths(text))
