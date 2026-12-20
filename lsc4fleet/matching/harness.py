"""Matching harness: a model writes the C++ for one function; this script compiles it with tools/match.py and sends back
only the verdict and the words that differ, for up to --rounds rounds. The model gets no tools and reads no files: the
prompt carries the game's words (gx.py, call targets named) and matched examples selected by profile. Functions run in
parallel (--jobs), and each conversation stays a few short turns, so it costs a few thousand tokens, not millions.

  python -I scripts/harness.py --rows <tsv> --worker <worker from settings> --wt <worktree>
                       [--issue 105] [--rounds 8] [--jobs 3] [--commit] [--no-seed] [--passes N] [--max-tokens N]
                       [--harness-profile auto|standard|frontier|standard-rust|frontier-rust|combined-beta]
  python -I tests/harness_checks.py   its checks
  python -I tests/test_harness.py   (offline, stub worker configuration)

This file is one row's conversation (work_row, one_round), its prompt and the command line. Its parts: source_rules
(what a reply's C++ may hold), model_calls (the model, and the logs the portal reads), cli_agents (the Codex, OpenCode
and Antigravity CLIs), compile_compare (compiles and what differs), seeds (earlier near misses as a start),
row_commit (an exact row into the worktree).

A poor second pass (<75% aligned) starts with the listing and prior edits, then gets the best source back.
To compare with always showing it, pass --seed-ab or place an empty seed-ab.enabled file in state/ for the fleet.
The done events include seed_trial, seed_eligible, seed_band and seed_arm. Compare eligible rows within bands
by exact share, (runs + seed_probes) per exact and repeated listings. Both arms keep the same budgets.

Rows tsv: n, address, size[, hint]. Everything goes to state/<worker>/harness/: <address>.cpp (best source), <address>.json
(the conversation), results.tsv. Only --commit touches the worktree: each EXACT source is copied to src/, its
matches.csv line inserted in address order, and the row committed alone with the worker's Agent line.
"""
import argparse, concurrent.futures as cf, json, os, re, subprocess, time
from lsc4fleet.core import config, runner
from lsc4fleet.matching import (beta_verifier, claude_sessions, cli_limits, compile_compare, coverage_feedback,
                                cpu_preflight)
from lsc4fleet.matching import harness_feedback, inverse_draft, model_calls, moonshot
from lsc4fleet.matching import row_commit, rust_context, seeds, siblings, stack_search, tricks
from lsc4fleet.core import source_rules
from lsc4fleet.batches import tools_hold


STATE_DIR, PY, HERE = config.STATE, config.PY, config.HERE
MAPLE = os.path.dirname(HERE) + '/maple-tools/nearmiss'   # shortcut: this PC's layout (maple-tools beside the fleet
# folder, where Codex saves its near misses); make it a setting if another member keeps theirs elsewhere
BACKENDS = config.workers()   # worker -> its agent's settings, one worker per API key (settings.json, keys.json)


def cap(size):  # MODEL-TIERS.md compile-run caps per function: tiers 1-2 / 3 / 4
    return 10 if size <= 100 else 12 if size <= 200 else 15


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
symbol: <the function's name as defined in the file; for one cl generates itself, its decorated name: ??_9C, ??_GC>
flags: /O2        (or /O1)

Rules:
- Start the file with one comment line: // 0x<ADDRESS>: <what the function does, in plain words>
- Declare everything it uses (structs, externs, called functions) in the file. Calls and global addresses are
  relocated. Check them against the target listing even when using a matched example. Name unknown callees
  Sub_<address> with the target's eight hex digits. Use g_<address> and field_<offset> for unknown data.
  Game strings are `extern const char name[];`.
- Pure C++ only: never write __asm, __declspec(naked), __emit(...), __gregister_get/__gregister_set,
  #pragma optimize, __pragma or ## (token pasting). Other named XDK intrinsics from <ppcintrinsics.h> (__mftb, __fsel, __lwsync and the like) are fine.
- Write every character plainly: no \\u or \\U escapes, trigraphs (??=) or %:. Each # line starts with # and its directive
  (#include, #define, #if, ...) at the very start of the line.
- No #pragma of any kind, and no decompiler's names (param_1, local_50, uVar3, iStack_10, FUN_/DAT_<address>):
  the team's checker refuses both. No volatile unless the guide below names that idiom.
- Core library code near the end of the image (0x82A0xxxx and up) is often built /O1: where /O2 gives `cmplwi cr6`
  and the game has a record form on cr0 (clrlwi., rlwinm., rotlwi.), use flags: /O1.
- A one-bit test where the game has `rlwinm rX,rY,<k>,31,31` (extract) and yours `rlwinm rX,rY,0,<n>,<n>` (mask):
  write it through an explicit bool, e.g. `(bool)((v >> 26) & 1)`; cl folds every plain test into the mask form.
- Bitfields on this compiler are packed from the top bit down (the first field is the most significant).
- After each compile you get the verdict, then your instructions lined up with the game's: each line names an offset
  and an instruction that is extra in yours, missing from yours, or different (yours | the game's).
  A `Register:` line stands for every line where only that register differs. Trace a swapped register from definition
  to use. When the feedback suggests an edit (`Try: ...`), test that first, preserving matched code.
  If a listing repeats, change the source representation. Do not repeat a failed edit.
- Respect the game callee's live arguments. Relocation matching cannot verify which constant you used.
  Use the image bits shown for literal loads, even when a different value would pass the comparison.

The repo's guide, HOW-TO-MATCH.md:
"""


# A symbol: a name as written in C++ (Sub_82A75784, C::Get, C::~C), or MSVC's decorated name for a function cl makes itself and
# C++ can't name: a vcall thunk ??_9C (taking &C::vfN), a scalar deleting destructor ??_GC. match.py takes the first function
# whose name holds it. The team has matched 8 ??_9 and 55 ??_G that way. With only plain names, a reply that gave one was
# turned away as having no symbol line (Muse did on 39 rows; most were the 0x82A75xxx thunks that
# harness_feedback.odd_word now leaves out, whose image words no compile matches).
SYMBOL = r'[A-Za-z_?][\w:~?@$]*'


# M01: some replies put their `symbol:` and `flags:` lines inside the final C++ fence, after the source. Those lines are not
# C++, so the reply never compiles (20 of 118 saved replies in the sample). Opt-in with LSC4_RECOVER_METADATA=1: a trailing
# symbol line, with an optional flags line, in plain code at the end of the final fence is removed and read as the reply's
# metadata. A conflict with metadata outside the fence, a repeated line, or no code left is an ambiguous reject. With the
# setting off, or with no such suffix, a reply is read exactly as before.
FENCE = re.compile(r'```(?:cpp|c\+\+|c)?[ \t]*\n(.*?)```', re.S)
SYMBOL_OUT = re.compile(r'symbol:\s*`?(%s)`?' % SYMBOL)
FLAGS_OUT = re.compile(r'flags:\s*`?(%s)`?' % tools_hold.FLAGS.pattern)
SYMBOL_LINE = re.compile(r'symbol:[ \t]*`?(%s)`?' % SYMBOL)
FLAGS_LINE = re.compile(r'flags:[ \t]*`?(%s)`?' % tools_hold.FLAGS.pattern)
_TOKEN = re.compile(r"[^\W\d]\w*|\.?\d(?:[eEpP][+-]|'?[\w.])*")   # a name or a number: 1'000 is not a char literal
_RAW_PREFIX = re.compile(r'(?<!\w)(?:u8|[uUL])?R$')
_DELIM = re.compile(r'[^ ()\\\t\r\n]{0,16}')


def recovery_on():
    return moonshot.enabled('LSC4_RECOVER_METADATA')


def _code_starts(src):
    """Offsets of the lines of src that begin in plain code: outside comments, strings, char literals and raw strings,
    and not continued from a line that ends in a backslash."""
    starts, state, closer = set(), 'code', ''
    i, n, line_start, spliced = 0, len(src), True, False
    while i < n:
        c = src[i]
        if line_start:
            line_start = False
            if state == 'code' and not spliced:
                starts.add(i)
        if c == '\n':
            j = i - 1
            if j >= 0 and src[j] == '\r':
                j -= 1
            spliced = j >= 0 and src[j] == '\\'
            if not spliced and state in ('line', 'str', 'chr'):   # these end at the line's end
                state = 'code'
            line_start = True
            i += 1
        elif state == 'code':
            if src.startswith('//', i):
                state, i = 'line', i + 2
            elif src.startswith('/*', i):
                state, i = 'block', i + 2
            elif c == '"' and _RAW_PREFIX.search(src[max(0, i - 4):i]) and (k := src.find('(', i + 1, i + 18)) >= 0 \
                    and _DELIM.fullmatch(src[i + 1:k]):
                state, closer, i = 'raw', ')' + src[i + 1:k] + '"', k + 1   # R"delim( ... )delim"
            elif c in '"\'':
                state, i = ('str' if c == '"' else 'chr'), i + 1
            else:
                m = _TOKEN.match(src, i)
                i = m.end() if m else i + 1
        elif state == 'line':
            i += 1
        elif state == 'block':
            state, i = ('code', i + 2) if src.startswith('*/', i) else ('block', i + 1)
        elif state == 'raw':
            state, i = ('code', i + len(closer)) if src.startswith(closer, i) else ('raw', i + 1)
        else:   # a string or char literal
            if c == '\\':
                i += 1 if i + 1 < n and src[i + 1] in '\r\n' else 2   # a backslash at a line's end splices, as the newline handler sees
            else:
                if c == ('"' if state == 'str' else "'"):
                    state = 'code'
                i += 1
    return starts


def _trailing(body):
    """(status, code, symbol, flags) for the metadata lines ending a fence's body. status is 'none' when there is no
    trailing symbol line, 'ambiguous' when a line repeats or no code is left, else 'recovered'."""
    lines = body.splitlines(keepends=True)
    offs = [0]
    for line in lines:
        offs.append(offs[-1] + len(line))
    starts = _code_starts(body)
    syms, flags, region, k = [], [], None, len(lines)
    while k:
        text = lines[k - 1].strip()
        if not text:
            k -= 1
            continue
        s, f = SYMBOL_LINE.fullmatch(text), FLAGS_LINE.fullmatch(text)
        if not (s or f) or offs[k - 1] not in starts:
            break
        if s:
            syms.append(s.group(1))
        else:
            flags.append(f.group(1))
        region = offs[k - 1]
        k -= 1
    if not syms:
        return 'none', None, None, None
    code = body[:region]
    if len(syms) > 1 or len(flags) > 1 or not code.strip():
        return 'ambiguous', None, None, None
    return 'recovered', code, syms[0], (flags[0] if flags else None)


def recover_reply(text):
    """(source, symbol, flags, status) from a model reply. status: 'plain' (read as before), 'recovered' (metadata lines
    were taken out of the final fence) or 'ambiguous' (rejected: source and symbol are None)."""
    text = re.sub(r'```(?:variant|json)[ \t]*\n.*?```', '', text, flags=re.S)   # search.py's edits of the block
    blocks = list(FENCE.finditer(text))
    sym = SYMBOL_OUT.search(text)
    fl = FLAGS_OUT.search(text)
    plain = (blocks[-1].group(1) if blocks else None), (sym.group(1) if sym else None), (fl.group(1) if fl else '/O2'), 'plain'
    if not blocks or not recovery_on():
        return plain
    status, code, isym, iflags = _trailing(blocks[-1].group(1))
    if status == 'none':
        return plain
    if status == 'ambiguous':
        return None, None, '/O2', 'ambiguous'
    outside = text[:blocks[-1].start()] + text[blocks[-1].end():]
    out_syms, out_flags = SYMBOL_OUT.findall(outside), FLAGS_OUT.findall(outside)
    if len(out_flags) > 1 or len(out_syms) > 1:
        return None, None, '/O2', 'ambiguous'
    if any(s != isym for s in out_syms) or (iflags and any(f != iflags for f in out_flags)):
        return None, None, '/O2', 'ambiguous'
    return code, isym, iflags or (out_flags[0] if out_flags else '/O2'), 'recovered'


def parse_reply(text):
    """(source, symbol, flags) from a model reply; source or symbol None when missing or rejected as ambiguous."""
    src, sym, flags, _ = recover_reply(text)
    return src, sym, flags


class _CapturePin(list):
    """Starts empty (pin as normal); populated only after the base listing passes validation."""


def packet(wt, n, addr, size, hint, matched, row_pin=None, frontier=False):
    pin = row_pin or tools_hold.pin_rows()
    command = [PY, '-I', HERE + '/scripts/gx.py', addr, '--no-ghidra', '--size', str(size), '--row-pin', *pin]
    gx = subprocess.run(command, capture_output=True, text=True, creationflags=config.NOWIN)
    a0, end = int(addr, 16), int(addr, 16) + size
    words = [line for line in gx.stdout.splitlines() if re.match(r'[0-9A-F]{8}  [0-9a-f]{8} ', line)]
    if (gx.returncode or not words or size != len(words) * 4
            or any(int(line[:8], 16) != pc for line, pc in zip(words, range(a0, end, 4)))):
        raise RuntimeError('Incomplete or inconsistent listing for %s (%d words, expected %d bytes). '
                           'Check the game image and batch index.' % (addr, len(words), size))
    if isinstance(row_pin, _CapturePin):
        row_pin[:] = pin
    try:
        image = open(runner.image(), 'rb')
    except (KeyError, OSError):
        image = None
    try:
        calls, notes = harness_feedback.image_notes(words, image)
        sibling = siblings.find(image, pin, matched, addr, words)
        sib = harness_feedback.examples(wt, matched, addr, calls, words, image, frontier, sibling)
    finally:
        if image:
            image.close()
    literals = '\nImage reads (verify any literal, relocation masks can hide errors):\n' + '\n'.join(notes) if notes else ''
    return ('Function 0x%s, %d bytes (%d instructions)%s.\nThe game\'s words (address, word, instruction, note):\n%s\n'
            '%s\nMatched examples:%s\nName the function Sub_%s unless you know its real name. '
            'Base budget per pass: %d compiles.'
            % (addr, size, size // 4, '; issue name: ' + hint if hint else '', '\n'.join(words), literals, sib, addr, cap(size)))


def profile_packet(wt, row, matched, row_pin, profile):
    """Common prompt for both loops and grouped helpers. Optional text never affects the listing checks."""
    n, addr, size, hint = row
    frontier = profile in config.FRONTIER_PROFILES
    beta = config.combined_beta(profile)
    if beta and not row_pin:
        row_pin = _CapturePin()  # standalone/grouped helpers: reuse packet()'s validated pin, never re-fetch it
    text = packet(wt, n, addr, size, hint, matched, row_pin, frontier)
    skipped = harness_feedback.cannot_match(text)
    if beta and not skipped:
        from lsc4fleet.matching import beta_context, beta_switch
        # Both helpers receive only the original checked packet. The optional sections never affect a skip decision.
        extra = (beta_context.format_context(wt, addr, size, matched, row_pin, text),
                 beta_switch.format_switch_notes(text))
        text += ''.join('\n\n' + part for part in extra if part)
    rust = rust_context.note(addr) if profile in config.RUST_PROFILES and not skipped else ''
    return text + rust, skipped, len(rust)


def work(args, guide, matched, row):
    model_calls.CALLER.addr = row[1]
    model_calls.CALLER.size = row[2]
    model_calls.CALLER.variants = 0   # classic harness asks for one complete file
    model_calls.CALLER.pin = (getattr(args, 'row_pin', None) or [None])[0]   # the batch's decoder, for vmx()
    try:
        with claude_sessions.row(), moonshot.row(BACKENDS.get(args.worker, {})):
            if BACKENDS.get(args.worker, {}).get('loop') == 'search':   # the agent's `loop` setting: several sources per reply
                from lsc4fleet.matching import search
                return search.work_row(args, guide, matched, row)
            return work_row(args, guide, matched, row)
    except cli_limits.Paused:
        raise   # usage hold: the fleet requeues the row, it is not an abandoned row
    except Exception:
        model_calls.log_event(args, 'error', row[1], row[0])   # so the portal stops showing the row as running
        raise
    finally:
        model_calls.CALLER.addr = model_calls.CALLER.size = model_calls.CALLER.variants = model_calls.CALLER.pin = None


def work_row(args, guide, matched, row):
    info = BACKENDS.get(args.worker, {})
    profile = config.harness_profile(info)
    beta = config.combined_beta(profile)
    cov = coverage_feedback.enabled(info, args)
    with beta_verifier.row_scope(beta), coverage_feedback.row_scope(cov):
        return _work_row(args, guide, matched, row, profile, beta, cov)


def _work_row(args, guide, matched, row, profile, beta, cov=False):
    n, addr, size, hint = row
    d = '%s/%s/harness' % (STATE_DIR, args.worker)
    done = '%s/%s.exact.json' % (d, addr)
    note = getattr(args, 'note', '')   # the fleet's: a review comment holding this row in its PR, and its source there
    if os.path.exists(done) and not note:  # matched by an earlier run that was stopped before it committed
        with open(done, encoding='utf-8') as f:
            r = json.load(f)
        if (not source_rules.banned(r['src']) and source_rules.includes_ok(r['src'])
                and not compile_compare.team_refused(args.wt, r['src'], addr)):
            return r
    usage, t0, limit = [0, 0], time.time(), cap(size)
    frontier = profile in config.FRONTIER_PROFILES
    hints = tricks.Hints(frontier)
    seen = dict(frontier=frontier, coverage=cov, t0=t0)
    row_pin = getattr(args, 'row_pin', None)
    seed_args = {}
    if beta and args.seed and args.rounds > 0 and args.passes > 0 and row_pin:
        seen['sibling_budget'] = min(args.rounds, limit)
        seed_args = {'sibling_row': (size, row_pin)}  # no network or new pin lookup solely for an optional seed
    best = seeds.seed(args, addr, seen, **seed_args) if args.seed else (-1.0, None, None, None, '')
    sibling_probes = seen.get('sibling_probes', 0)
    start = best[0]
    probes = len(seen.get('src', {}))
    trial = getattr(args, 'seed_ab', False) or os.path.isfile(os.path.join(STATE_DIR, 'seed-ab.enabled'))
    initial = alignment(best)
    band, arm = harness_feedback.experiment(addr, size, initial, trial)
    model_calls.log_event(args, 'start', addr, n, best=best, out=best[4])
    rnd, total, resets, eligible = 0, 0, 0, False
    # Optional A/B. Set the marker in the deployed copy only when starting a trial.
    flat_trial = (129 <= size <= 256 and start > 0 and os.path.isfile(os.path.join(STATE_DIR, 'flat-ab.enabled')))
    flat_arm = flat_trial and harness_feedback.compact_arm(addr, 'flat-' + band)
    flat_stopped = False
    compact_trial = not flat_trial and os.path.isfile(os.path.join(STATE_DIR, 'compact-ab.enabled'))
    compact = compact_trial and harness_feedback.compact_arm(addr, band)
    replies, pass_replies, skipped, rust_chars = 0, [], '', 0
    if not compile_compare.score(best[4])[2]:
        first, skipped, rust_chars = profile_packet(args.wt, row, matched, row_pin, profile)
    reword = BACKENDS.get(args.worker, {}).get('cpu_preflight') is True and not skipped and not note
    cpu = [False, 0, 0]   # whether any rewording was tried, tries, builds
    if reword:
        best = reworded(args, row, best, seen, cpu, cpu_preflight.MAX_BUILDS)
    for pass_no in range(args.passes):
        if compile_compare.score(best[4])[2] or skipped:
            break
        poor = bool(pass_no and best[1] and alignment(best) < .75)
        eligible |= poor
        reset = poor and arm == 'adaptive'
        resets += int(reset)
        pass_start = best[0]
        packet_text = harness_feedback.compact_retry(first) if compact and pass_no else first
        prompt = packet_text + note + seen.get('attempts', '') + harness_feedback.history_note(seen)
        if reset:
            prompt += '\nReconstruct from the game listing first. Your earlier best is retained for comparison.'
        else:
            prompt += seeds.seed_note(best, packet_text, frontier, coverage=cov)
        msgs = [{'role': 'system', 'content': RULES + guide}, {'role': 'user', 'content': prompt}]
        runs, empty, hist, extra, rnd = 0, 0, [], 0, 0
        seen.update(hist=hist, pass_no=pass_no+1, previous=None if reset else best[1], pivots=0,
                    packet=packet_text, compact=bool(compact and pass_no), reset=reset)
        # A new sibling probe is a real build. In the first pass it spends a nominal round AND a compile,
        # even under a one-round benchmark; don't create an extra model attempt at the tighter limit.
        debit = sibling_probes if pass_no == 0 else 0
        pass_rounds, pass_limit = args.rounds - debit, limit - debit
        while True:
            rnd += 1
            if rnd > pass_rounds or runs >= pass_limit:
                if debit or not more(hist, extra):
                    rnd -= 1
                    break
                extra += 1
            left = max(pass_limit-runs, 1)
            remaining = max(pass_rounds-rnd+1, 0)
            pivot = reserve(best, hist, seen, remaining, left)
            if pivot and seen['pivots'] == 1 and left == 2:
                left = 1  # keep a compile for the second alternative
            msgs[-1]['content'] += hints.before_reply(addr, best)
            msgs[-1]['content'] += ('\nBase rounds left %d, base compiles left %d (including this attempt).'
                                    % (remaining, max(pass_limit-runs, 0)))
            if extra:
                msgs[-1]['content'] += ' Extension %d/%d.' % (extra, EXTRA)
            if pivot:
                # reserve() chose the retained best. A bad last candidate can be dozens of words away.
                if seen.get('last_output') != best[4] and best[1]:
                    eq, tot, _ = compile_compare.score(best[4])
                    if not any(best[1].strip() in m['content'] for m in msgs):
                        msgs[-1]['content'] += seeds.seed_note(best, packet_text, frontier, coverage=cov)
                    msgs[-1]['content'] += '\nReturn to the %d/%d best (%s) for this edit.' % (eq, tot, best[3])
                msgs[-1]['content'] += '\n' + pivot
            best, exact, used, blank = one_round(args, d, addr, msgs, usage, best, rnd, left, seen)
            runs += used
            empty = empty + 1 if blank else 0
            if exact or empty >= 2:
                break
            # Opt-in trial only. Preserve any improvement and keep all of pass one.
            if flat_arm and pass_no == 1 and rnd == 6 and best[0] <= pass_start and pass_rounds > rnd and runs < pass_limit:
                flat_stopped = True
                break
            if reset and rnd == 1:
                msgs[-1]['content'] += seeds.seed_note(best, packet_text, frontier, coverage=cov)
        total += runs
        replies += rnd
        pass_replies.append(rnd)
        with open('%s/%s.json' % (d, addr), 'w', encoding='utf-8') as f:
            json.dump(msgs, f, indent=1)
    if reword:
        best = reworded(args, row, best, seen, cpu, cpu_preflight.END_BUILDS)
    stacked = {}
    if not skipped and not note:
        best, stacked = deep_search(args, row, best)
    eq, tot, exact = compile_compare.score(best[4])
    exact = exact and not inverse_draft.mechanical(best[1])   # a Search row's draft, read back as this one's seed
    r = dict(n=n, addr=addr, exact=exact, score='%d/%d' % (eq, tot), rounds=rnd, runs=total + cpu[2], sym=best[2],
             flags=best[3], src=best[1], tokens=usage, secs=int(time.time() - t0), start=round(start, 3),
             harness_profile=profile, related_fixes=hints.picked, rust_chars=rust_chars,
             tried=[] if exact else [entry for _, entry in seen.get('history', [])],
             replies=replies, pass_replies=pass_replies, compact_trial=compact_trial, compact=compact,
             flat_trial=flat_trial, flat_arm=flat_arm, flat_stopped=flat_stopped,
             seed_probes=probes, seed_band=band, seed_arm=arm, seed_resets=resets,
             seed_trial=trial, seed_eligible=eligible, start_aligned=round(initial, 4),
             cached=seen.get('cached', 0), repeated=sum(v-1 for v in seen.get('lst', {}).values()),
             diff=[l for l in best[4].splitlines() if l.startswith('**')][:3])
    beta_counts = {'sibling_probes': sibling_probes} if beta else {}
    r.update(beta_counts)
    if cov:
        cov80 = seen.get('cov_80')
        r.update(coverage_feedback=True, cov_80_runs=cov80[0] if cov80 else None,
                 cov_80_secs=cov80[1] if cov80 else None)
    add_stacked(r, stacked)
    names = 'cpu_preflight_started', 'cpu_preflight_attempts', 'cpu_preflight_builds'
    cpu_counts = dict(zip(names, cpu)) if cpu[0] else {}
    r.update(cpu_counts)
    if skipped:
        r['skipped'] = skipped
    else:
        seeds.save_miss(d, r)
    model_calls.log_event(args, 'done', addr, n, rnd, best[4], best, usage, best[3] or '',
              **{k: r[k] for k in ('runs', 'replies', 'harness_profile', 'related_fixes', 'rust_chars',
                                    'pass_replies', 'compact_trial', 'compact',
                                    'flat_trial', 'flat_arm', 'flat_stopped',
                                    'seed_probes', 'seed_band', 'seed_arm', 'seed_resets',
                                    'seed_trial', 'seed_eligible', 'start_aligned', 'cached', 'repeated')},
              **beta_counts, **cpu_counts)
    if exact:
        with open(done, 'w', encoding='utf-8') as f:
            json.dump(r, f)
    return r


def reworded(args, row, best, seen, cpu, most):
    """best, or a better source from search.preflight's rewordings of it; cpu's counts go up by what it tried."""
    from lsc4fleet.matching import search   # (it imports this module)
    last = best[1]
    best, began, tried, built = search.preflight(args, row, best, seen.setdefault('src', {}), most)
    cpu[:] = cpu[0] or began, cpu[1] + tried, cpu[2] + built
    if best[1] != last:
        with open('%s/%s/harness/%s.cpp' % (STATE_DIR, args.worker, row[1]), 'w', encoding='utf-8') as f:
            f.write(best[1])
    return best


def deep_search(args, row, best):
    """stack_search.last_try() for a row the model is done with, its EXACT source saved as the row's best."""
    won, stacked = stack_search.last_try(args, row, best, BACKENDS.get(args.worker, {}))
    if won[1] != best[1]:
        with open('%s/%s/harness/%s.cpp' % (STATE_DIR, args.worker, row[1]), 'w', encoding='utf-8') as f:
            f.write(won[1])
    return won, stacked


def add_stacked(r, stacked):
    """What deep_search found, into the row's result; its miss goes with the tries a shared near miss lists."""
    note = stacked.pop('stack_note', '')
    r.update(stacked)
    if note and not r['exact']:
        r['tried'] = (r['tried'] + [note])[-12:]


def alignment(best):
    eq, tot, exact = compile_compare.score(best[4])
    a, at, _ = compile_compare.aligned(best[4])
    return 1.0 if exact else a/at if at else eq/tot if tot else 0.0


def reserve(best, hist, seen, remaining, left):
    """Spend two existing attempts on distinct alternatives, never extend a flat pass."""
    if min(remaining, left) not in (1, 2) or seen['pivots'] >= 2:
        return ''
    eq, tot, _ = compile_compare.score(best[4])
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


def one_round(args, d, addr, msgs, usage, best, rnd, left, seen=None):
    """Ask once, compile the reply, keep it if it beats best. Returns (best, exact, compiles used, reply was empty).
    seen: the row's files already compiled ('src': key -> out) and how often each listing came out ('lst')."""
    seen = {} if seen is None else seen
    files = seen.setdefault('src', {})
    before_tokens = usage[0]
    best_rank_before = best[0]
    prompt = msgs[-1]['content'] if msgs else ''
    key, times = '', 0
    reply = model_calls.ask(args.worker, msgs, usage)
    msgs.append({'role': 'assistant', 'content': reply})
    src, sym, flags = parse_reply(reply)
    used, exact, out = 0, False, ''
    if not reply.strip():  # the whole token budget went on reasoning
        note, what = 'Your reply was empty: you ran out of tokens while thinking. Think less and send the file.', 'empty'
    elif not src or not sym:
        note, what = 'I need one ```cpp block and a `symbol:` line.', 'format'
    elif source_rules.banned(src):
        note, what = ('Inline asm, naked functions, __emit, __gregister_get/set, #pragma optimize, __pragma, _Pragma and ##, '
                      'and \\u or \\U escapes, trigraphs (??=) and %:, are not allowed. Write it in plain C++ only.'), 'banned'
    elif not source_rules.includes_ok(src):
        note, what = ('Only plain #include <name.h> or #include "name.h" lines, for the XDK headers and the files under src/ '
                      '(a shared struct by its path in src/: #include "structs/rage/phCollider.h"): no other paths, no #import, '
                      'and no other line that says include. Each # line starts '
                      'with # and its directive (#define, #undef, #if, #ifdef, #ifndef, #elif, #else, #endif, #include, #pragma, '
                      '#error) at the very start of the line: anything else is not allowed.'), 'banned'
    elif why := compile_compare.team_refused(args.wt, src, addr):   # no compile spent on it
        note, what = ("The team's checker (tools/match.py) refuses this source before compiling it: %s. %s"
                      % (why, compile_compare.TEAM_FIX)), 'banned'
    else:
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
                result = compile_compare.compile_text(args.wt, src, addr, sym, option)   # (alone in a fresh folder, as <ADDR>.cpp)
                used += 1
                seen['builds'] = seen.get('builds', 0) + 1
                files[key] = result
                harness_feedback.remember(seen, [l for l in result.splitlines() if compile_compare.ROW.match(l)], previous, src, option,
                            'p%dr%d' % (seen.get('pass_no', 1), rnd))
                if seen.get('coverage') and 'cov_80' not in seen and compile_compare.score(result)[1]:
                    if compile_compare.coverage(result).get('covers_80_anchors'):
                        seen['cov_80'] = (seen['builds'], round(time.time() - seen.get('t0', time.time()), 4))
                if compile_compare.score(result)[1] and compile_compare.rank(result) > best[0]:
                    best = (compile_compare.rank(result), src, sym, option, result)
                    with open('%s/%s.cpp' % (d, addr), 'w', encoding='utf-8') as f:
                        f.write(src)
                seen.setdefault('hist', []).append(best[0])
            results.append((compile_compare.rank(result), option, result))
            if compile_compare.score(result)[2]:
                break
        seen['previous'] = src
        _, flags, out = max(results, key=lambda item: item[0])
        what = 'compile' if used else 'repeat'
        seen['consecutive_repeats'] = 0 if used else seen.get('consecutive_repeats', 0) + 1
        exact = compile_compare.score(out)[2]
        key = harness_feedback.fingerprint([l for l in out.splitlines() if compile_compare.ROW.match(l)])
        times = seen.get('lst', {}).get(key, 0)
        cov = seen['coverage'] if 'coverage' in seen else coverage_feedback.enabled(BACKENDS.get(args.worker, {}), args)
        note = compile_compare.feedback(out, seen.get('packet', ''), repeated=times >= 3,
                                        frontier=seen.get('frontier', False), coverage=cov)
        if beta_verifier.enabled() and seen.get('frontier'):
            note += compile_compare.beta_flag_note(files, src, sym, flags, frontier=True, repeated=times >= 3)
        if not used:
            note = 'This is the exact file you sent before or a seed. Reused the result without compiling.\n' + note
        if flags != choices[0]:
            note = 'Better result with %s:\n' % flags + note
        if key and times >= 3 and not exact:
            note += ('\nYour code has now compiled to exactly this listing %d times. '
                     'Change the source representation, not just the line order.' % times)
            if times == 3 and used:
                note += harness_feedback.history_note(seen, key)
    seen['last_output'] = out
    model_calls.log_event(args, what, addr, rnd=rnd, out=out, best=best, usage=usage, flags=flags if out else '',
              pass_no=seen.get('pass_no', 1), input_tokens=usage[0]-before_tokens,
              listing_id=key, listing_count=times, builds=used, compact=seen.get('compact', False),
              reset=seen.get('reset', False), had_warning='exactly this listing' in prompt,
              had_hint='. Try: ' in prompt, had_pivot='Flat near match.' in prompt)
    if not exact:
        # Say explicitly whether this round became the new best, in the metric the harness ranks by.
        # Without this the model has only match.py's by-position headline to judge from and has been
        # seen reverting to older lower-ranked replies whose positional count was higher (row 823B88C0).
        # Guard on `out` not `used` so the signal still fires on cache-hit rounds (the exact scenario
        # the model reverts into), and compare `best[0]` against the captured pre-round value.
        status = ''
        if out and best[1]:
            if best[0] > best_rank_before:
                status = 'New best. '
            else:
                ba, bat, _ = compile_compare.aligned(best[4])
                this_a, this_at, _ = compile_compare.aligned(out)
                if this_a == ba and this_at == bat:
                    status = 'No better than your best so far. '
                elif ba and bat:
                    status = 'Below your best so far (%d of %d lined up). ' % (ba, bat)
                else:
                    status = 'Below your best so far. '
        msgs.append({'role': 'user', 'content': 'Round %d: %s%s\nSend the whole corrected file.' % (rnd, status, note)})
    return best, exact, used, not reply.strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--rows'); ap.add_argument('--worker', choices=BACKENDS); ap.add_argument('--wt')
    ap.add_argument('--issue', default='105'); ap.add_argument('--rounds', type=int, default=8)
    ap.add_argument('--jobs', type=int, default=3); ap.add_argument('--commit', action='store_true')
    ap.add_argument('--max-tokens', type=int, default=24000)
    ap.add_argument('--seed-ab', action='store_true', help='compare adaptive and always-seeded second passes')
    ap.add_argument('--seed', action=argparse.BooleanOptionalAction, default=True, help='recompile previous attempts (default on)')
    ap.add_argument('--harness-profile', choices=config.HARNESS_PROFILES,
                    help='override this worker for this run; frontier ids are Extended context (alpha), more input tokens')
    ap.add_argument('--coverage-feedback', action='store_true', help='enable opt-in stock-listing coverage feedback')
    ap.add_argument('--passes', type=int, default=1)  # fresh conversations, retaining the best across passes
    args = ap.parse_args()
    if args.harness_profile:
        BACKENDS[args.worker]['harness_profile'] = args.harness_profile
    if args.coverage_feedback:
        BACKENDS[args.worker]['coverage_feedback'] = True
    model_calls.MAX_TOKENS = args.max_tokens
    row_commit.image_ok()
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
    os.makedirs('%s/%s/harness' % (STATE_DIR, args.worker), exist_ok=True)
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
    with open('%s/%s/harness/results.tsv' % (STATE_DIR, args.worker), 'a', encoding='utf-8') as f:
        for r in sorted(results, key=lambda r: (int(r['n']) if r['n'].isdigit() else 1 << 30, r['addr'])):
            f.write('%s\t%s\t%s\t%s\t%d\t%d\t%d\t%d\n' % (r['n'], r['addr'], 'EXACT' if r['exact'] else 'miss',
                    r['score'], r['rounds'], r['secs'], *r['tokens']))
    print('%d of %d EXACT' % (sum(r['exact'] for r in results), len(rows)))
    if args.commit:
        row_commit.commit(args, results)


def cli():
    """The command line: scripts/harness.py runs this."""
    main()
