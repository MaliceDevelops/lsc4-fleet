"""Matching harness: a model writes the C++ for one function; this script compiles it with tools/match.py and sends back
only the verdict and the words that differ, for up to --rounds rounds. The model gets no tools and reads no files: the
prompt carries the game's words (gx.py, call targets named) and up to two relevant matched sources. Functions run in
parallel (--jobs), and each conversation stays a few short turns, so it costs a few thousand tokens, not millions.

  python -I harness.py --rows <tsv> --worker <worker from settings> --wt <worktree> [--issue 105] [--rounds 8] [--jobs 3] [--commit] [--seed] [--passes N] [--max-tokens N]
  python -I harness.py --selftest
  python -I test_harness.py   (offline, stub worker configuration)

A poor second pass (<75% aligned) starts with the listing and prior edits, then gets the best source back.
To compare with always showing it, pass --seed-ab or place an empty seed-ab.enabled file in state/ for the fleet.
The done events include seed_trial, seed_eligible, seed_band and seed_arm. Compare eligible rows within bands
by exact share, (runs + seed_probes) per exact and repeated listings. Both arms keep the same budgets.

Rows tsv: n, address, size[, hint]. Everything goes to state/<worker>/harness/: <address>.cpp (best source), <address>.json
(the conversation), results.tsv. Only --commit touches the worktree: each EXACT source is copied to src/, its
matches.csv line inserted in address order, and the row committed alone with the worker's Agent line.
"""
import argparse, concurrent.futures as cf, difflib, glob, json, os, random, re, shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))   # -I leaves this folder off the path
import config
import harness_feedback as hf
import provider
from functools import lru_cache

TOOLS, PY, HERE = config.STATE, config.PY, config.HERE
MAPLE = os.path.dirname(HERE) + '/maple-tools/nearmiss'   # shortcut: this PC's layout (maple-tools beside the fleet
# folder, where Codex saves its near misses); make it a setting if another member keeps theirs elsewhere
BACKENDS = config.workers()   # worker -> its agent's settings, one worker per API key (settings.json, keys.json)
BANNED = re.compile(r'__asm|__declspec\s*\(\s*naked|__emit\s*\(|__gregister_(get|set)|#\s*pragma\s+optimize')


def cap(size):  # MODEL-TIERS.md compile-run caps per function: tiers 1-2 / 3 / 4
    return 10 if size <= 100 else 12 if size <= 200 else 15
SUMMARY = re.compile(r'(\d+)/(\d+) equal, mine (\d+), theirs (\d+)')
O1_FROM = 0x82A00000   # the automatic /O1 second compile: 48 of 253 matches from here on came at /O1, 4 of 1,705 below
EXTRA = 5              # rounds a conversation may run past its budget while its best keeps rising


def more(hist, extra):
    """Whether a conversation whose budget is spent gets one more round. hist: its best score after each compile.
    The first extra round needs the best to have risen over the last 3 compiles; each later one, the last compile."""
    if extra >= EXTRA:
        return False
    if extra == 0:
        return len(hist) >= 4 and hist[-1] > hist[-4]
    return len(hist) >= 2 and hist[-1] > hist[-2]

RULES = """You write C++ that the Xbox 360 XDK compiler (cl 14.00, PowerPC) turns into exactly the game's machine code
for one function. Reply with exactly one ```cpp block holding the whole source file, then two lines:
symbol: <the function's name as defined in the file>
flags: /O2        (or /O1)

Rules:
- Start the file with one comment line: // 0x<ADDRESS>: <what the function does, in plain words>
- Declare everything it uses (structs, externs, called functions) in the file. Calls and global addresses are
  relocated, so their names don't matter, only the instruction shapes. Name unknown things neutrally (Sub_<address>,
  g_<address>, field_<offset>). Game strings are `extern const char name[];`.
- Pure C++ only: never write __asm, __declspec(naked), __emit(...), __gregister_get/__gregister_set or
  #pragma optimize. Other named XDK intrinsics from <ppcintrinsics.h> (__mftb, __fsel, __lwsync and the like) are fine.
- No #pragma and no volatile unless the guide below names that idiom.
- Core library code near the end of the image (0x82A0xxxx and up) is often built /O1: where /O2 gives `cmplwi cr6`
  and the game has a record form on cr0 (clrlwi., rlwinm., rotlwi.), use flags: /O1.
- A one-bit test where the game has `rlwinm rX,rY,<k>,31,31` (extract) and yours `rlwinm rX,rY,0,<n>,<n>` (mask):
  write it through an explicit bool, e.g. `(bool)((v >> 26) & 1)`; cl folds every plain test into the mask form.
- Bitfields on this compiler are packed from the top bit down (the first field is the most significant).
- After each compile you get the verdict, then your instructions lined up with the game's: each line names an offset
  and an instruction that is extra in yours, missing from yours, or different (yours | the game's).
  Trace a swapped register from definition to use. Try the single suggested edit first, preserving matched code.
  If a listing repeats, change the source representation. Do not repeat a failed edit.
- Respect the game callee's live arguments. Relocation matching cannot verify which constant you used.
  Use the image bits shown for literal loads, even when a different value would pass the comparison.

The repo's guide, HOW-TO-MATCH.md:
"""


def parse_reply(text):
    """(source, symbol, flags) from a model reply; source or symbol None when missing."""
    text = re.sub(r'```(?:variant|json)[ \t]*\n.*?```', '', text, flags=re.S)   # search.py's edits of the block
    blocks = re.findall(r'```(?:cpp|c\+\+|c)?[ \t]*\n(.*?)```', text, re.S)
    sym = re.search(r'symbol:\s*`?([A-Za-z_][\w:~]*)`?', text)
    fl = re.search(r'flags:\s*`?(/O[12](?: /GR)?)`?', text)
    return (blocks[-1] if blocks else None), (sym.group(1) if sym else None), (fl.group(1) if fl else '/O2')


def score(out):
    """(equal, total, exact) from match.py's output; total 0 when it did not compile."""
    m = SUMMARY.search(out)
    if not m:
        return 0, 0, False
    eq, _, mine, theirs = map(int, m.groups())
    return eq, max(mine, theirs), '-> EXACT' in out


MAX_TOKENS = 24000  # --max-tokens; a reply that spends it all on reasoning comes back empty


REST = {}   # worker -> when its calls may go on after a 429: one wait for all its rows, not a retry storm
RATE, LOG_LOCK = {}, threading.Lock()  # latest x-ratelimit-* response headers per worker; one writer at a time


def log_event(args, what, addr, n='', rnd=0, out='', best=(-1.0,), usage=(0, 0), flags='', **metrics):
    """Append one line to state/<worker>/harness/events.jsonl; portal/server.py reads it live.
    what: start (row begins), compile, empty / format / banned (a reply with nothing compiled), done (row ends),
    error (row abandoned: the model call failed for good)."""
    eq, tot, exact = score(out) if out else (0, 0, False)
    line = json.dumps(dict(t=round(time.time(), 1), worker=args.worker, issue=args.issue, n=n, addr=addr, what=what,
                           round=rnd, eq=eq, tot=tot, best=round(best[0], 4), exact=exact, flags=flags,
                           tok=list(usage), rl=RATE.get(args.worker), **metrics))
    with LOG_LOCK, open('%s/%s/harness/events.jsonl' % (TOOLS, args.worker), 'a', encoding='utf-8') as f:
        f.write(line + '\n')


CALLER = threading.local()   # .addr: the row this thread works on, for log_call


def log_call(worker, what, **more):
    """One line in state/<worker>/harness/calls.jsonl for the portal's Workers page. what: ask (a model call goes out),
    reply, failed (it is tried again, or the row is given up), hold (waiting for the spending limit)."""
    if getattr(CALLER, 'addr', None):
        if 'why' in more:   # an error can quote the key it was sent
            more['why'] = config.scrub(more['why'])[:200]
        line = json.dumps(dict(t=round(time.time(), 1), addr=CALLER.addr, what=what, **more))
        with LOG_LOCK, open('%s/%s/harness/calls.jsonl' % (TOOLS, worker), 'a', encoding='utf-8') as f:
            f.write(line + '\n')


def http_error(code, body):
    """A failed call's error: the body's start, plus `[reset <ms>]` when the body says when a rate limit resets
    (OpenRouter's daily free allowance), so the fleet can rest the worker until then."""
    m = re.search(r'"X-RateLimit-Reset"\s*:\s*"?(\d{10,13})', body)
    return '%s %s%s' % (code, body[:300], ' [reset %s]' % m.group(1) if m else '')


def ask(worker, messages, usage, effort=None):
    """The worker's reply, its tokens added to usage. effort: this call's reasoning effort, when the agent sets one."""
    b = BACKENDS[worker]
    if b['connect'].endswith('-cli'):
        t0, before = time.time(), list(usage)
        log_call(worker, 'ask')
        try:
            reply = ask_cli(b, messages, usage)
        except Exception as e:
            log_call(worker, 'failed', why=str(e))
            raise
        log_call(worker, 'reply', secs=round(time.time() - t0, 1), tok=[usage[0] - before[0], usage[1] - before[1]])
        return reply

    def say(*a, **k):   # wait_for_budget's one line when it holds a call
        log_call(worker, 'hold')
        print(*a, **k)
    body = {'model': b['api_model'], 'messages': messages}
    if b.get('max_tokens', MAX_TOKENS):   # some providers cap it lower (settings: max_tokens, 0 = don't send)
        body['max_tokens'] = b.get('max_tokens', MAX_TOKENS)
    if b.get('effort'):
        body['reasoning_effort'] = effort or b['effort']
    if b.get('stream'):
        body.update(stream=True, stream_options={'include_usage': True})
    key = b['key'] if b['connect'] == 'direct' else 'sk-local'   # a LiteLLM proxy holds the real key itself
    for attempt in range(4):
        while (wait := REST.get(worker, 0) - time.time()) > 0:
            time.sleep(min(wait, 5) + random.random())   # not all at once when it ends
        provider.wait_for_budget(b, say)
        t0 = time.time()
        log_call(worker, 'ask', **({'effort': body['reasoning_effort']} if body.get('reasoning_effort') else {}))
        try:
            req = urllib.request.Request(b['url'], json.dumps(body).encode(), {'Content-Type': 'application/json',
                                                                               'Authorization': 'Bearer ' + key})
            resp = urllib.request.urlopen(req, timeout=900)
            RATE[worker] = {k.lower(): v for k, v in resp.headers.items() if 'ratelimit' in k.lower()} or None
            r = provider.read_stream(resp) if b.get('stream') else json.load(resp)
            u = r.get('usage') or {}
            usage[0] += u.get('prompt_tokens', 0); usage[1] += u.get('completion_tokens', 0)
            text = r['choices'][0]['message'].get('content') or ''
            log_call(worker, 'reply', secs=round(time.time() - t0, 1), tok=[u.get('prompt_tokens', 0), u.get('completion_tokens', 0)])
            return text
        except urllib.error.HTTPError as e:
            err = http_error(e.code, e.read().decode('utf-8', 'replace'))
            log_call(worker, 'failed', code=e.code, why=' '.join(re.sub(r'<[^>]*>', ' ', err).split()))
            if e.code in (400, 422) and body.get('reasoning_effort') not in (None, b['effort']):
                body['reasoning_effort'] = b['effort']   # it doesn't know this call's effort: the agent's own
                continue
            if 400 <= e.code < 500 and e.code not in (408, 429):   # a bad request or key: retrying won't help
                break
            if e.code == 429:
                after = (e.headers or {}).get('Retry-After') or ''
                REST[worker] = max(REST.get(worker, 0), time.time() + (min(int(after), 900) if after.isdigit() else 20 * (attempt + 1)))
                continue
        except Exception as e:  # rate limits and network hiccups: back off and retry
            err = e
            log_call(worker, 'failed', why='%s: %s' % (type(e).__name__, e))
        time.sleep(20 * (attempt + 1))
    raise RuntimeError('model call failed: %s' % err)


def transcript(messages):
    """The conversation as one prompt, for a CLI that takes a single message."""
    return ('Below is a conversation. Write only the assistant\'s next reply.\n\n' +
            '\n\n'.join('=== %s ===\n%s' % (m['role'].upper(), m['content']) for m in messages) + '\n\n=== ASSISTANT ===\n')


def opencode_reply(out, tmp, usage):
    """The reply in opencode run --format json output (one event per line). Its agent may write the file with a tool
    instead of answering in text: then the source files it left in tmp are the code."""
    text, err = [], ''
    for l in out.splitlines():
        try:
            e = json.loads(l)
        except ValueError:
            continue
        p = e.get('part') or {}
        if e.get('type') == 'text':
            text.append(p.get('text') or '')
        elif e.get('type') == 'step_finish':
            t = p.get('tokens') or {}
            usage[0] += t.get('input', 0) + (t.get('cache') or {}).get('read', 0); usage[1] += t.get('output', 0)
        elif e.get('type') == 'error':
            err = (e.get('error') or {}).get('message') or str(e.get('error'))
    reply = '\n'.join(text)
    if '```' not in reply:
        for f in sorted(glob.glob(tmp + '/**/*.cpp', recursive=True) + glob.glob(tmp + '/**/*.c', recursive=True)):
            reply += '\n```cpp\n%s\n```\n' % open(f, encoding='utf-8', errors='replace').read()
    if err or not reply.strip():   # e.g. the free daily limit: the fleet pauses this worker and retries later
        raise RuntimeError('opencode: %s' % (err or out)[-300:])
    return reply


def ask_cli(b, messages, usage):
    """One reply from your Claude or ChatGPT subscription, or OpenCode's free models, through its CLI, run in an empty folder."""
    tmp = tempfile.mkdtemp(prefix='lsc4-')
    try:
        run = lambda cmd, pre='': subprocess.run(cmd, input=pre + transcript(messages), cwd=tmp, capture_output=True, text=True,
                                                 encoding='utf-8', errors='replace', timeout=1800, creationflags=config.NOWIN)
        if b['connect'] == 'opencode-cli':
            # OpenCode serves its free models only to its stock agent, which has tools; ask it not to use them.
            r = run([config.opencode_exe(), 'run', '--format', 'json', '--archived', '-m', b['api_model'] or 'opencode/muse-ember-1.1-free'],
                    'Answer in text only. Do not use any tools, run commands, or read or write files.\n\n')
            return opencode_reply(r.stdout + r.stderr[-300:] * (not r.stdout.strip()), tmp, usage)
        if b['connect'] == 'claude-cli':
            r = run([shutil.which('claude') or 'claude', '-p', '--output-format', 'json', '--tools', '', '--no-session-persistence',
                     '--strict-mcp-config', '--system-prompt', 'You write the next assistant reply of the conversation you are given.',
                     *(['--model', b['api_model']] if b['api_model'] else [])])
            o = json.loads(r.stdout or '{}')
            if r.returncode or o.get('is_error') or 'result' not in o:
                raise RuntimeError('claude: %s' % (o.get('result') or r.stderr or r.stdout)[-300:])
            u = o.get('usage') or {}
            usage[0] += u.get('input_tokens', 0) + u.get('cache_read_input_tokens', 0) + u.get('cache_creation_input_tokens', 0)
            usage[1] += u.get('output_tokens', 0)
            return o['result']
        r = run([shutil.which('codex') or 'codex', 'exec', '--skip-git-repo-check', '--ephemeral', '-s', 'read-only', '-C', tmp,
                 '--json', '-o', tmp + '/reply.txt', *(['-m', b['api_model']] if b['api_model'] else []), '-'])
        for l in r.stdout.splitlines():   # JSONL events; the turn's usage comes on turn.completed
            try:
                u = json.loads(l).get('usage') or {}
            except (ValueError, AttributeError):
                continue
            usage[0] += u.get('input_tokens', 0); usage[1] += u.get('output_tokens', 0)
        if r.returncode or not os.path.exists(tmp + '/reply.txt'):
            raise RuntimeError('codex: %s' % (r.stderr or r.stdout)[-300:])
        return open(tmp + '/reply.txt', encoding='utf-8', errors='replace').read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def compile_check(wt, path, sym, flags):
    r = config.match(wt, [path, sym, *flags.split()])
    return r.stdout + r.stderr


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
                jump = (hf.branch_difference(a, b, i, j, base, mapping, len(theirs))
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


def feedback(out, packet_text='', repeated=False):
    summ = [l for l in out.splitlines() if SUMMARY.search(l)]
    if not summ:  # compile error: cl's own messages
        return 'It did not compile:\n' + '\n'.join(out.strip().splitlines()[-25:])
    a, at, diff = aligned(out)
    rows = [l for l in out.splitlines() if ROW.match(l)]
    eq, total, exact = score(out)
    summary = SUMMARY.search(summ[-1])
    marks = hf.positional(rows)
    extra = []
    if not exact and marks and eq >= .7 * total and summary[3] == summary[4]:
        pcs = set(re.findall(r'^([0-9A-F]{8}) loads ', packet_text, re.M))
        tag, hint = hf.symptom(rows, marks, pcs, ', direct callee) ---' in packet_text)
        if tag:
            extra.append(tag + ('. Try: ' + hint if hint and not repeated else ''))
        # Include positional pairs that alignment turns into insert/delete operations.
        pairs = ['+0x%X %s | %s' % (k, u, v) for k, u, v in marks[:8]
                 if not any(('+0x%X:' % k) in l and u in l and v in l for l in diff)]
        if pairs:
            extra.append('By position (yours | game): ' + '; '.join(pairs))
    if not diff and not exact:
        diff = [l for l in rows if l.startswith('**')] or ['No differing words printed. Check size and symbol.']
    more = '\n(%d more not shown)' % (len(diff) - 40) if len(diff) > 40 else ''
    return '%s\nLined up: %d of %d instructions match. Differences:\n%s%s' % (
        summ[-1], a, at, '\n'.join(diff[:40] + extra), more)


def packet(wt, n, addr, size, hint, matched):
    gx = subprocess.run([PY, '-I', HERE + '/gx.py', addr, '--no-ghidra'], capture_output=True, text=True,
                        creationflags=config.NOWIN).stdout
    a0, end = int(addr, 16), int(addr, 16) + size
    words = [l for l in gx.splitlines() if re.match(r'[0-9A-F]{8} ', l) and a0 <= int(l[:8], 16) < end]
    if not words:   # without the game's code the model can only guess
        raise RuntimeError('gx.py printed no listing for %s: check the game image and state/rust' % addr)
    try:
        image = open(config.compile_env()['GTA4_IMAGE'], 'rb')
    except (KeyError, OSError):
        image = None
    try:
        calls, notes = hf.image_notes(words, image)
        sib = hf.examples(wt, matched, addr, calls, words, image)
    finally:
        if image:
            image.close()
    literals = '\nImage reads (verify any literal, relocation masks can hide errors):\n' + '\n'.join(notes) if notes else ''
    return ('Function 0x%s, %d bytes (%d instructions)%s.\nThe game\'s words (address, word, instruction, note):\n%s\n'
            '%s\nMatched examples:%s\nName the function Sub_%s unless you know its real name. '
            'Base budget per pass: %d compiles.'
            % (addr, size, size // 4, '; issue name: ' + hint if hint else '', '\n'.join(words), literals, sib, addr, cap(size)))


def work(args, guide, matched, row):
    CALLER.addr = row[1]
    try:
        if BACKENDS.get(args.worker, {}).get('loop') == 'search':   # the agent's `loop` setting: several sources per reply
            import search
            return search.work_row(args, guide, matched, row)
        return work_row(args, guide, matched, row)
    except Exception:
        log_event(args, 'error', row[1], row[0])   # so the portal stops showing the row as running
        raise
    finally:
        CALLER.addr = None


def work_row(args, guide, matched, row):
    n, addr, size, hint = row
    d = '%s/%s/harness' % (TOOLS, args.worker)
    done = '%s/%s.exact.json' % (d, addr)
    if os.path.exists(done):  # matched by an earlier run that was stopped before it committed
        with open(done, encoding='utf-8') as f:
            r = json.load(f)
        if not BANNED.search(r['src']):
            return r
    usage, t0, limit = [0, 0], time.time(), cap(size)
    seen = {}
    best = seed(args, addr, seen) if args.seed else (-1.0, None, None, None, '')
    start = best[0]
    probes = len(seen.get('src', {}))
    trial = getattr(args, 'seed_ab', False) or os.path.isfile(os.path.join(TOOLS, 'seed-ab.enabled'))
    initial = alignment(best)
    band, arm = hf.experiment(addr, size, initial, trial)
    log_event(args, 'start', addr, n, best=best, out=best[4])
    rnd, total, resets, eligible = 0, 0, 0, False
    # Optional A/B. Set the marker in the deployed copy only when starting a trial.
    flat_trial = (129 <= size <= 256 and start > 0 and os.path.isfile(os.path.join(TOOLS, 'flat-ab.enabled')))
    flat_arm = flat_trial and hf.compact_arm(addr, 'flat-' + band)
    flat_stopped = False
    compact_trial = not flat_trial and os.path.isfile(os.path.join(TOOLS, 'compact-ab.enabled'))
    compact = compact_trial and hf.compact_arm(addr, band)
    replies, pass_replies = 0, []
    if not score(best[4])[2]:
        first = packet(args.wt, n, addr, size, hint, matched)
    for pass_no in range(args.passes):
        if score(best[4])[2]:
            break
        poor = bool(pass_no and best[1] and alignment(best) < .75)
        eligible |= poor
        reset = poor and arm == 'adaptive'
        resets += int(reset)
        pass_start = best[0]
        packet_text = hf.compact_retry(first) if compact and pass_no else first
        prompt = packet_text + hf.history_note(seen)
        if reset:
            prompt += '\nReconstruct from the game listing first. Your earlier best is retained for comparison.'
        else:
            prompt += seed_note(best, packet_text)
        msgs = [{'role': 'system', 'content': RULES + guide}, {'role': 'user', 'content': prompt}]
        runs, empty, hist, extra, rnd = 0, 0, [], 0, 0
        seen.update(hist=hist, pass_no=pass_no+1, previous=None if reset else best[1], pivots=0,
                    packet=packet_text, compact=bool(compact and pass_no), reset=reset)
        while True:
            rnd += 1
            if rnd > args.rounds or runs >= limit:
                if not more(hist, extra):
                    rnd -= 1
                    break
                extra += 1
            left = max(limit-runs, 1)
            remaining = max(args.rounds-rnd+1, 0)
            pivot = reserve(best, hist, seen, remaining, left)
            if pivot and seen['pivots'] == 1 and left == 2:
                left = 1  # keep a compile for the second alternative
            msgs[-1]['content'] += ('\nBase rounds left %d, base compiles left %d (including this attempt).'
                                    % (remaining, max(limit-runs, 0)))
            if extra:
                msgs[-1]['content'] += ' Extension %d/%d.' % (extra, EXTRA)
            if pivot:
                # reserve() chose the retained best. A bad last candidate can be dozens of words away.
                if seen.get('last_output') != best[4] and best[1]:
                    eq, tot, _ = score(best[4])
                    if not any(best[1].strip() in m['content'] for m in msgs):
                        msgs[-1]['content'] += seed_note(best, packet_text)
                    msgs[-1]['content'] += '\nReturn to the %d/%d best (%s) for this edit.' % (eq, tot, best[3])
                msgs[-1]['content'] += '\n' + pivot
            best, exact, used, blank = one_round(args, d, addr, msgs, usage, best, rnd, left, seen)
            runs += used
            empty = empty + 1 if blank else 0
            if exact or empty >= 2:
                break
            # Opt-in trial only. Preserve any improvement and keep all of pass one.
            if flat_arm and pass_no == 1 and rnd == 6 and best[0] <= pass_start and args.rounds > rnd and runs < limit:
                flat_stopped = True
                break
            if reset and rnd == 1:
                msgs[-1]['content'] += seed_note(best, packet_text)
        total += runs
        replies += rnd
        pass_replies.append(rnd)
        with open('%s/%s.json' % (d, addr), 'w', encoding='utf-8') as f:
            json.dump(msgs, f, indent=1)
    eq, tot, exact = score(best[4])
    r = dict(n=n, addr=addr, exact=exact, score='%d/%d' % (eq, tot), rounds=rnd, runs=total, sym=best[2],
             flags=best[3], src=best[1], tokens=usage, secs=int(time.time() - t0), start=round(start, 3),
             replies=replies, pass_replies=pass_replies, compact_trial=compact_trial, compact=compact,
             flat_trial=flat_trial, flat_arm=flat_arm, flat_stopped=flat_stopped,
             seed_probes=probes, seed_band=band, seed_arm=arm, seed_resets=resets,
             seed_trial=trial, seed_eligible=eligible, start_aligned=round(initial, 4),
             cached=seen.get('cached', 0), repeated=sum(v-1 for v in seen.get('lst', {}).values()),
             diff=[l for l in best[4].splitlines() if l.startswith('**')][:3])
    log_event(args, 'done', addr, n, rnd, best[4], best, usage, best[3] or '',
              **{k: r[k] for k in ('runs', 'replies', 'pass_replies', 'compact_trial', 'compact',
                                    'flat_trial', 'flat_arm', 'flat_stopped',
                                    'seed_probes', 'seed_band', 'seed_arm', 'seed_resets',
                                    'seed_trial', 'seed_eligible', 'start_aligned', 'cached', 'repeated')})
    if exact:
        with open(done, 'w', encoding='utf-8') as f:
            json.dump(r, f)
    return r


def alignment(best):
    eq, tot, exact = score(best[4])
    a, at, _ = aligned(best[4])
    return 1.0 if exact else a/at if at else eq/tot if tot else 0.0


def reserve(best, hist, seen, remaining, left):
    """Spend two existing attempts on distinct alternatives, never extend a flat pass."""
    if min(remaining, left) not in (1, 2) or seen['pivots'] >= 2:
        return ''
    eq, tot, _ = score(best[4])
    flat = len(hist) >= 2 and hist[-1] == hist[-2]
    if not (flat or seen.get('consecutive_repeats', 0) >= 2) or not 1 <= tot-eq <= 2:
        return ''
    diff = ' '.join(l for l in best[4].splitlines() if l.startswith('**'))
    if 'li r5,' in diff:
        family = ('For a fixed-size copy try assignment of a struct containing a byte array.',
                  'Try a typed pointer to the copied object at the call site.')
    elif 'lis ' in diff or 'addi ' in diff:
        family = ('Read the field back after assignment instead of reusing its local.',
                  'Name the base address once before the first access.')
    elif re.search(r'\bb\w* ', diff):
        family = ('Write distinct early exits for the branches.', 'Use one shared exit for the branches.')
    else:
        family = ('Replace a cached value with a direct field read.', 'Change the enclosing helper to a member function.')
    k = seen['pivots']
    seen['pivots'] += 1
    return 'Flat near match. Change representation this round. ' + family[k]


def seed(args, addr, seen=None):
    """The best earlier source for addr (any worker's, or a saved near miss: state/nearmiss/<ADDR>-*best.cpp and
    maple-tools/nearmiss/<ADDR>-*.cpp, Codex's included), compiled now: (ratio, src, sym, flags, out). Each is compiled as
    <ADDR>.cpp, since match.py reads the address from the file name (a near miss under its own name never compiled)."""
    seen = {} if seen is None else seen
    files = seen.setdefault('src', {})
    best = (-1.0, None, None, None, '')
    cands = (glob.glob('%s/nearmiss/%s-*best.cpp' % (TOOLS, addr)) + glob.glob('%s/%s-*.cpp' % (MAPLE, addr))
             + glob.glob('%s/*/harness/%s.cpp' % (TOOLS, addr)))
    tmp = '%s/%s/harness/seed/%s.cpp' % (TOOLS, args.worker, addr)
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    for p in cands:
        try:
            with open(p, encoding='utf-8', errors='replace') as f:
                src = f.read()
        except OSError:
            continue  # a worker can move a candidate while we are collecting files
        sym = 'Sub_' + addr
        if BANNED.search(src) or not src.strip() or (src.strip(), sym, '/O2') in files:
            continue
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(src)
        for flags in ('/O2', '/O1'):
            out = compile_check(args.wt, tmp, sym, flags)
            files[src.strip(), sym, flags] = out
            _, tot, exact = score(out)
            if tot and rank(out) > best[0]:
                best = (rank(out), src, sym, flags, out)
            if exact:
                return best
    return best


def seed_note(best, packet_text=''):
    if best[1] is None:
        return ''
    m = SUMMARY.search(best[4])
    strategy = ('Preserve the matching parts and fix one difference.' if alignment(best) >= .75
                else 'Use the listing to check the structure. Replace the approach if needed.')
    return ('\n\nEarlier best: %s. %s\n'
            '```cpp\n%s\n```\nsymbol: %s\nflags: %s\nIts compare output:\n%s'
            % (m.group(0) if m else '', strategy, best[1], best[2], best[3], feedback(best[4], packet_text)))


def one_round(args, d, addr, msgs, usage, best, rnd, left, seen=None):
    """Ask once, compile the reply, keep it if it beats best. Returns (best, exact, compiles used, reply was empty).
    seen: the row's files already compiled ('src': key -> out) and how often each listing came out ('lst')."""
    seen = {} if seen is None else seen
    files = seen.setdefault('src', {})
    before_tokens = usage[0]
    prompt = msgs[-1]['content'] if msgs else ''
    key, times = '', 0
    reply = ask(args.worker, msgs, usage)
    msgs.append({'role': 'assistant', 'content': reply})
    src, sym, flags = parse_reply(reply)
    used, exact, out = 0, False, ''
    if not reply.strip():  # the whole token budget went on reasoning
        note, what = 'Your reply was empty: you ran out of tokens while thinking. Think less and send the file.', 'empty'
    elif not src or not sym:
        note, what = 'I need one ```cpp block and a `symbol:` line.', 'format'
    elif BANNED.search(src):
        note, what = ('Inline asm, naked functions, __emit, __gregister_get/set and #pragma optimize are not allowed. '
                      'Write it in plain C++ only.'), 'banned'
    else:
        tmp = '%s/try/%s.cpp' % (d, addr)
        choices = [flags]
        if flags == '/O2' and int(addr, 16) >= O1_FROM:
            choices.append('/O1')
        previous = seen.get('previous')
        results = []
        for option in choices:
            key = (src.strip(), sym, option)
            if key in files:
                result = files[key]
                seen['cached'] = seen.get('cached', 0) + 1
            else:
                if used >= left:
                    break
                if not used:
                    os.makedirs(os.path.dirname(tmp), exist_ok=True)
                    with open(tmp, 'w', encoding='utf-8') as f:
                        f.write(src)
                result = compile_check(args.wt, tmp, sym, option)
                used += 1
                files[key] = result
                hf.remember(seen, [l for l in result.splitlines() if ROW.match(l)], previous, src, option,
                            'p%dr%d' % (seen.get('pass_no', 1), rnd))
                if score(result)[1] and rank(result) > best[0]:
                    best = (rank(result), src, sym, option, result)
                    with open('%s/%s.cpp' % (d, addr), 'w', encoding='utf-8') as f:
                        f.write(src)
                seen.setdefault('hist', []).append(best[0])
            results.append((rank(result), option, result))
            if score(result)[2]:
                break
        seen['previous'] = src
        _, flags, out = max(results, key=lambda item: item[0])
        what = 'compile' if used else 'repeat'
        seen['consecutive_repeats'] = 0 if used else seen.get('consecutive_repeats', 0) + 1
        exact = score(out)[2]
        key = hf.fingerprint([l for l in out.splitlines() if ROW.match(l)])
        times = seen.get('lst', {}).get(key, 0)
        note = feedback(out, seen.get('packet', ''), repeated=times >= 3)
        if not used:
            note = 'This is the exact file you sent before or a seed. Reused the result without compiling.\n' + note
        if flags != choices[0]:
            note = 'Better result with %s:\n' % flags + note
        if key and times >= 3 and not exact:
            note += ('\nYour code has now compiled to exactly this listing %d times. '
                     'Change the source representation, not just the line order.' % times)
            if times == 3 and used:
                note += hf.history_note(seen, key)
    seen['last_output'] = out
    log_event(args, what, addr, rnd=rnd, out=out, best=best, usage=usage, flags=flags if out else '',
              pass_no=seen.get('pass_no', 1), input_tokens=usage[0]-before_tokens,
              listing_id=key, listing_count=times, builds=used, compact=seen.get('compact', False),
              reset=seen.get('reset', False), had_warning='exactly this listing' in prompt,
              had_hint='. Try: ' in prompt, had_pivot='Flat near match.' in prompt)
    if not exact:
        msgs.append({'role': 'user', 'content': 'Round %d: %s\nSend the whole corrected file.' % (rnd, note)})
    return best, exact, used, not reply.strip()


def readme_insert(text, addr, src, flags):
    """README with this match's table row added in address order (JOIN.md section 14); the text is the source's first comment."""
    m = re.match(r'\s*//\s*0x[0-9A-Fa-f]+:\s*(.+)', src)
    line = '| %s | %s | %s |' % (addr, (m.group(1).strip() if m else '-').replace('|', '/'), flags)
    rows = text.split('\n')
    idx = [i for i, l in enumerate(rows) if re.match(r'\| [0-9A-F]{8} \|', l)]
    rows.insert(next((i for i in idx if int(rows[i][2:10], 16) > int(addr, 16)), idx[-1] + 1), line)
    return '\n'.join(rows)


def commit(args, results):
    wt, agent = args.wt, config.line(args.worker, BACKENDS[args.worker])
    git = lambda *a: subprocess.run(['git', '-C', wt, *a], capture_output=True, text=True)
    assert 'noreply.github.com' in git('config', 'user.email').stdout, 'set your GitHub noreply address first (Set up repos does it)'
    assert not git('status', '--porcelain').stdout.strip(), 'worktree is not clean'
    for r in sorted((r for r in results if r['exact']), key=lambda r: int(r['addr'], 16)):
        open('%s/src/%s.cpp' % (wt, r['addr']), 'w', encoding='utf-8', newline='\n').write(r['src'])
        rows = open(wt + '/matches.csv', newline='').read().splitlines()
        line = '%s,%s,%s' % (r['addr'], r['sym'], r['flags'])
        k = next((j for j in range(1, len(rows)) if int(rows[j][:8], 16) > int(r['addr'], 16)), len(rows))
        rows.insert(k, line)
        open(wt + '/matches.csv', 'w', newline='').write('\n'.join(rows) + '\n')
        readme = open(wt + '/README.md', encoding='utf-8', newline='').read()
        open(wt + '/README.md', 'w', encoding='utf-8', newline='').write(readme_insert(readme, r['addr'], r['src'], r['flags']))
        out = compile_check(wt, 'src/%s.cpp' % r['addr'], r['sym'], r['flags'])
        if not score(out)[2]:  # never commit what does not verify from src/
            git('checkout', '--', 'matches.csv', 'README.md'); os.remove('%s/src/%s.cpp' % (wt, r['addr'])); continue
        git('add', 'matches.csv', 'README.md', 'src/%s.cpp' % r['addr'])
        what = 'match %s (past the table)' % r['addr'] if r['n'] == '-' else 'match row %s (%s)' % (r['n'], r['addr'])
        git('commit', '-q', '-m', '%s: %s\n\nAgent: %s' % (args.issue, what, agent))
        print('committed row %s (%s)' % (r['n'], r['addr']))


def selftest():
    body = '{"error":{"message":"Rate limit exceeded: free-models-per-day","code":429,"metadata":{"headers":{' \
           '"X-RateLimit-Limit":"50","X-RateLimit-Remaining":"0","X-RateLimit-Reset":"1797120000000"}}}}'
    assert http_error(429, ' ' * 300 + body).endswith(' [reset 1797120000000]')   # found past the 300 characters kept
    assert http_error(500, 'oops') == '500 oops'
    s, y, f = parse_reply('x\n```cpp\nint f() { return 1; }\n```\nsymbol: `Sub_82000000`\nflags: /O1\n')
    assert s == 'int f() { return 1; }\n' and y == 'Sub_82000000' and f == '/O1'
    assert parse_reply('no code') == (None, None, '/O2')
    assert score('82A1 ?f@@YAXXZ /O2: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT') == (5, 5, True)
    assert score('x: 3/7 equal, mine 7, theirs 8, same order 50% -> NOT EXACT') == (3, 8, False)
    assert BANNED.search('__declspec( naked ) void f') and not BANNED.search('__emitted')
    assert BANNED.search('x = __gregister_get(2);') and BANNED.search('#pragma optimize("", off)')
    assert not BANNED.search('#pragma intrinsic(__mftb)')
    assert (cap(64), cap(100), cap(124), cap(200), cap(204)) == (10, 10, 12, 12, 15)
    # aligned feedback: one extra instruction near the top is one line, not every word after it
    L = lambda rows: '\n'.join('%s %08x  %-36s | %s' % (('  ' if a == b else '**'), 0x82000000 + 4 * k, a, b)
                               for k, (a, b) in enumerate(rows))
    ins = L([('li r3, 0', 'li r3, 0'), ('mr r4, r3', 'lwz r4, 8(r3)'), ('lwz r4, 8(r3)', 'stw r4, 0(r5)'),
             ('stw r4, 0(r5)', 'blr'), ('blr', '')]) + '\nx: 1/5 equal, mine 5, theirs 4, same order 80% -> NOT EXACT'
    assert aligned(ins) == (4, 5, ['+0x4: extra in yours: `mr r4, r3`'])
    assert aligned(L([('li r3, 0', 'li r3, 0'), ('', 'blr')]))[2] == ['+0x4: missing from yours (the game has): `blr`']
    assert aligned(L([('li r3, 1', 'li r3, 2')]))[2] == ['+0x0: yours `li r3, 1` | the game\'s `li r3, 2`']
    assert aligned(L([('bne cr6, 0x10', 'bne cr6, 0x82000010')]))[0] == 1   # branch targets aren't compared
    assert aligned(L([('bl 0', 'bl 0x82123450'), ('b 0x8', 'b 0x82000010')]))[0] == 2
    assert aligned(L([('beqlr cr6', 'beqlr cr7'), ('bne cr6, 0x10', 'bne cr1, 0x82000010')]))[0] == 0   # registers are
    rel = '\n'.join('%s %08x  %-36s | %s' % r for r in (   # match.py marks a relocated pair equal: so does the alignment
        ('  ', 0x82000000, 'lis r11, -0x7dff', 'lis r11, -0x7dfe'), ('**', 0x82000004, 'mr r3, r4', 'lis r11, -0x7dfe'),
        ('**', 0x82000008, 'lis r11, -0x7dff', 'blr')))
    assert aligned(rel)[:2] == (2, 3)
    assert aligned('x: 0/0 equal') == (0, 0, [])
    # a global's address: ours reads 0 until the linker fills it, the game's has the value; equal wherever it lines up
    glob_ = L([('mr r3, r4', 'lis r11, -0x7df4'), ('lis r11, 0', 'lfs f1, 0x5c(r11)'), ('lfs f1, 0(r11)', 'addi r4, r11, -0x1bd0'),
               ('addi r4, r11, 0', 'blr'), ('blr', '')])   # one extra instruction shifts every row by position
    assert aligned(glob_) == (4, 5, ['+0x0: extra in yours: `mr r3, r4`']), aligned(glob_)
    assert aligned(L([('lwz r3, 0(r31)', 'lwz r3, 8(r31)')]))[2] == ['+0x0: yours `lwz r3, 0(r31)` | the game\'s `lwz r3, 8(r31)`']
    assert aligned(L([('lis r3, 0x4000', 'lis r3, 0x3f80')]))[2] == ['+0x0: yours `lis r3, 0x4000` | the game\'s `lis r3, 0x3f80`']
    two = L([('li r3, 0', 'li r3, 0'), ('li r4, 1', 'lwz r4, 8(r3)')]) + '\nx: 1/2 equal, mine 2, theirs 2, same order 50% -> NOT EXACT'
    assert 0 < rank(two) < rank(ins) < 1.0
    assert rank('x: 5/5 equal, mine 5, theirs 5, same order 100% -> EXACT') == 1.0 and rank('error C2065') == 0.0
    f = feedback(ins).splitlines()
    assert f[:3] == ['x: 1/5 equal, mine 5, theirs 4, same order 80% -> NOT EXACT',
                     'Lined up: 4 of 5 instructions match. Differences:', '+0x4: extra in yours: `mr r4, r3`']
    many = L([('li r%d, 1' % k, 'li r%d, 2' % k) for k in range(45)]) + '\nx: 0/45 equal, mine 45, theirs 45, same order 100% -> NOT EXACT'
    assert len(feedback(many).splitlines()) == 2 + 40 + 1 and feedback(many).endswith('(5 more not shown)')
    assert feedback('error C2065: x').startswith('It did not compile:')
    # extra compiles: only when the best rose over the last 3, then only while each one raises it, at most EXTRA
    assert more([0.5, 0.6, 0.7, 0.8], 0) and not more([0.8, 0.8, 0.8, 0.8], 0) and not more([0.9], 0)
    assert more([0.5, 0.6, 0.7, 0.8, 0.85], 1) and not more([0.5, 0.6, 0.7, 0.8, 0.8], 1)
    assert not more([0.1 * k for k in range(12)], EXTRA) and EXTRA == 5
    assert O1_FROM == 0x82A00000
    t = '| Address | Function | Flags |\n|---|---|---|\n| 82000000 | a | /O2 |\n| 82000020 | b | /O2 |\n## Limits\n'
    assert readme_insert(t, '82000010', '// 0x82000010: c | d\nint x;', '/O1').split('\n')[3] == '| 82000010 | c / d | /O1 |'
    assert readme_insert(t, '82000030', 'int x;', '/O2').split('\n')[4:6] == ['| 82000030 | - | /O2 |', '## Limits']
    import tempfile, types
    global TOOLS
    keep, TOOLS = TOOLS, tempfile.mkdtemp()
    os.makedirs(TOOLS + '/w/harness')
    log_event(types.SimpleNamespace(worker='w', issue='68'), 'compile', '82000000', rnd=2, best=(0.5,), usage=[10, 5],
              out='x: 3/7 equal, mine 7, theirs 8, same order 50% -> NOT EXACT', flags='/O2')
    e = json.loads(open(TOOLS + '/w/harness/events.jsonl', encoding='utf-8').read())
    assert (e['what'], e['eq'], e['tot'], e['best'], e['tok'], e['exact'], e['round']) == ('compile', 3, 8, 0.5, [10, 5], False, 2)
    TOOLS = keep
    u, e0 = [0, 0], tempfile.mkdtemp()
    ev = '{"type":"step_start"}\n{"type":"text","part":{"text":"a"}}\n{"type":"step_finish","part":{"tokens":{"input":5,"output":2,"cache":{"read":3}}}}\n'
    assert opencode_reply(ev, e0, u) == 'a' and u == [8, 2]
    d = tempfile.mkdtemp()
    open(d + '/f.cpp', 'w').write('int f();')
    assert opencode_reply('{"type":"text","part":{"text":"symbol: f"}}', d, u) == 'symbol: f\n```cpp\nint f();\n```\n'
    for bad in ('{"type":"error","error":{"type":"provider.free-limit","message":"Free usage limit reached"}}', ''):
        try:
            opencode_reply(bad, e0, u); assert False
        except RuntimeError as e:
            assert 'opencode' in str(e)
    # the round loop: a row still climbing at round 8 gets 5 more rounds; a flat one stops at 8
    g = globals()
    keep = {k: g[k] for k in ('one_round', 'packet', 'log_event', 'TOOLS')}
    g['TOOLS'] = tempfile.mkdtemp()
    os.makedirs(g['TOOLS'] + '/w/harness')
    g['packet'], g['log_event'] = (lambda *a: 'p'), (lambda *a, **k: None)
    a = types.SimpleNamespace(worker='w', seed=False, passes=1, rounds=8, wt='', issue='105')
    try:
        for step, want in ((0.05, 13), (0.0, 8)):
            def fake_round(ar, d, addr, msgs, u, best, rnd, left, seen):
                value = min(0.9, max(best[0], 0) + step)
                seen['hist'].append(value)
                return (value, 'int x;', 'Sub_82000000', '/O2', 'x: 1/9 equal, mine 9, theirs 9'), False, 1, False
            g['one_round'] = fake_round
            r = work_row(a, '', {}, ['-', '82000000', 64, ''])
            assert (r['runs'], r['rounds']) == (want, want), (step, r['runs'], r['rounds'])
    finally:
        g.update(keep)
    # Even when a branch leaves the provided snippet, keep the positional mark.
    br = L([('li r3, 0', 'li r3, 0'), ('bgt cr6, 0x84', 'bgt cr6, 0x8200007c')]) + '\nx: 1/2 equal, mine 2, theirs 2, same order 100% -> NOT EXACT'
    assert aligned(br)[0] == 1 and "+0x4: yours `bgt cr6, 0x84` | the game's `bgt cr6, 0x8200007c`" in feedback(br), feedback(br)
    # the same file again costs no compile; the same listing a third time asks for another way to write it
    keep = {k: g[k] for k in ('ask', 'compile_check', 'log_event', 'TOOLS', 'MAPLE')}
    rep = lambda s: '```cpp\n%s\n```\nsymbol: Sub_82000000' % s
    replies, names = iter([rep('int a;'), rep('int b;'), rep('int a;'), rep('int c;')]), []
    g['ask'], g['log_event'] = (lambda w, m, u: next(replies)), (lambda *x, **k: None)
    g['compile_check'] = lambda wt, p, sym, fl: names.append(os.path.basename(p)) or two
    try:
        seen, msgs, best = {}, [], (-1.0, None, None, None, '')
        for rnd in (1, 2, 3, 4):
            best = one_round(a, d, '82000000', msgs, [0, 0], best, rnd, 9, seen)[0]
        assert len(names) == 3 and 'exact file you sent before' in msgs[5]['content'], msgs[5]
        assert 'exactly this listing 3 times' in msgs[7]['content'] and 'exactly this listing' not in msgs[3]['content'], msgs[7]
        # a retry starts from any saved near miss, Codex's included, each compiled as <ADDR>.cpp (match.py reads the address
        # from the file name)
        g['TOOLS'], g['MAPLE'], names[:] = tempfile.mkdtemp(), tempfile.mkdtemp(), []
        os.makedirs(g['TOOLS'] + '/nearmiss')
        open(g['TOOLS'] + '/nearmiss/82000000-muse-best.cpp', 'w').write('int a;')
        open(g['MAPLE'] + '/82000000-codex-tricks.cpp', 'w').write('int b;')
        g['compile_check'] = lambda wt, p, sym, fl: names.append(os.path.basename(p)) or (ins if 'int b' in open(p).read() else two)
        got = seed(types.SimpleNamespace(worker='w', wt=''), '82000000')
        assert names == ['82000000.cpp'] * 4 and got[1] == 'int b;', (names, got[1])
    finally:
        g.update(keep)
    print('selftest ok')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rows'); ap.add_argument('--worker', choices=BACKENDS); ap.add_argument('--wt')
    ap.add_argument('--issue', default='105'); ap.add_argument('--rounds', type=int, default=8)
    ap.add_argument('--jobs', type=int, default=3); ap.add_argument('--commit', action='store_true')
    ap.add_argument('--selftest', action='store_true'); ap.add_argument('--max-tokens', type=int, default=24000)
    ap.add_argument('--seed-ab', action='store_true', help='compare adaptive and always-seeded second passes')
    ap.add_argument('--seed', action='store_true')  # start each row from the best earlier source and its compare output
    ap.add_argument('--passes', type=int, default=1)  # fresh conversations, retaining the best across passes
    args = ap.parse_args()
    global MAX_TOKENS
    MAX_TOKENS = args.max_tokens
    if args.selftest:
        return selftest()
    args.wt = args.wt.replace('\\', '/')
    rows = []
    for l in open(args.rows, encoding='utf-8'):
        p = l.rstrip('\n').split('\t')
        if len(p) >= 3:
            rows.append((p[0], p[1].upper(), int(p[2]), p[3].replace('issue name: ', '') if len(p) > 3 else ''))
    matched = {l.split(',')[0]: l.split(',')[2] for l in open(args.wt + '/matches.csv').read().splitlines()[1:]}
    done = [r for r in rows if r[1] in matched]
    if done:
        print('already in matches.csv, skipped:', ' '.join(r[1] for r in done))
    rows = [r for r in rows if r[1] not in matched]
    guide = open(args.wt + '/HOW-TO-MATCH.md', encoding='utf-8').read()
    os.makedirs('%s/%s/harness' % (TOOLS, args.worker), exist_ok=True)
    results = []
    with cf.ThreadPoolExecutor(args.jobs) as ex:
        for f in cf.as_completed([ex.submit(work, args, guide, matched, r) for r in rows]):
            try:
                r = f.result()
            except Exception as e:
                print('error:', e); continue
            results.append(r)
            print('row %s %s %s %s in %d rounds (%s compiles), %ds, %d+%d tokens, started at %s' % (r['n'], r['addr'], 'EXACT' if
                  r['exact'] else 'miss', r['score'], r['rounds'], r['runs'], r['secs'], *r['tokens'], r.get('start', '-')), flush=True)
    with open('%s/%s/harness/results.tsv' % (TOOLS, args.worker), 'a', encoding='utf-8') as f:
        for r in sorted(results, key=lambda r: (int(r['n']) if r['n'].isdigit() else 1 << 30, r['addr'])):
            f.write('%s\t%s\t%s\t%s\t%d\t%d\t%d\t%d\n' % (r['n'], r['addr'], 'EXACT' if r['exact'] else 'miss',
                    r['score'], r['rounds'], r['secs'], *r['tokens']))
    print('%d of %d EXACT' % (sum(r['exact'] for r in results), len(rows)))
    if args.commit:
        commit(args, results)


if __name__ == '__main__':
    sys.modules['harness'] = sys.modules['__main__']   # search.py imports it by name: one copy, with these arguments
    main()
