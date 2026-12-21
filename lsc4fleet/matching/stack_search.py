"""The last try at a row the model gave up on: the C++ repo's own tools/stack.py on its best source, with no model call.

stack.py tries hundreds of small rewordings and edits learned from past fixes, keeps the sources that came closer, and
edits those again. It closed 18 of 680 near misses that many earlier tries had left open. It runs from the batch's
approved tools/, where match.py runs: on this PC, or in the Docker sandbox. Fleet then compiles what it found the normal
way, and only that verdict counts.

One search runs at a time on this PC, at low priority, on a share of its cores (settings: `stack_cpu`). A row that comes
while another is searched goes without: waiting for its turn would keep its model worker idle."""
import difflib, hashlib, json, os, re, time
from lsc4fleet.core import config, pinning, runner, source_rules
from lsc4fleet.batches import tools_hold
from lsc4fleet.matching import compile_compare, harness_feedback, model_calls

# An agent's `stack_search`: the compiles each pass may use. Of 38 matches stack.py found, 26 came within 1,000 compiles
# and all but 1 within 3,000. A second pass in another order found 2 that the first had missed, a longer one almost none.
LEVELS = {'off': (), 'quick': (1000,), 'standard': (3000,), 'thorough': (3000, 3000)}
DEFAULT = 'standard'
CPU = ('auto', '25', '50', '75')   # `stack_cpu`: auto is a quarter of the cores, at most 8
MAX_COST = 90   # stack.py's own measure of how far off a source is; past it nothing has closed yet
SECS = 600   # one pass at most
SAID = set()   # what last_try has printed once
# An agent's `register_search`: stack.py --registers, for a source where match.py says swapped saved registers are what is
# left. It closed 6 such functions, each within 2,100 compiles (3 of them timed on 4 cores: a minute at most).
REGISTER_BUDGET, REGISTER_SECS = 4000, 240
REGISTERS = re.compile(r'(?m)^next: saved registers\b')   # match.py's advice (the C++ repo's nearcause.py)
WINDOWS = os.name == 'nt'
REG = re.compile(r'\b(?:[rfv]|vs|cr)\d+\b')


def level(info):
    """An agent's `stack_search`, DEFAULT when it has none or one this version doesn't know."""
    choice = info.get('stack_search')
    return choice if choice in LEVELS else DEFAULT


def cores(choice, have=None):
    """How many cores a search uses for this `stack_cpu`."""
    have = have or os.cpu_count() or 4
    if choice in ('25', '50', '75'):
        return max(1, min(60, have * int(choice) // 100))   # (60: what stack.py's process pool can run on Windows)
    return max(1, min(8, have // 4))


def tool(wt):
    """The batch's tools/stack.py, or '' when it can't print its result yet (before C++ #1875) or isn't there."""
    try:
        with open(wt + '/tools/stack.py', encoding='utf-8') as f:
            text = f.read()
        return text if '"--json"' in text else ''
    except OSError:
        return ''


def registers_off(s=None):
    """Why this PC can't run a register search, or ''. It watches cl choose registers with a Windows debugger."""
    if not WINDOWS:
        return 'It needs Windows.'
    return 'It can\'t run in the Docker sandbox.' if runner.boxed(s) else ''


def _registers(wt, info, was, s):
    """Whether this source gets a register search."""
    return (info.get('register_search') is True and bool(REGISTERS.search(was)) and '"--registers"' in tool(wt)
            and os.path.isfile(wt + '/tools/stack_registers.py') and not registers_off(s))


def _word(text):
    """One instruction as (opcode, operands), a branch's target left out: it moves with every insertion."""
    op, _, rest = text.partition(' ')
    if op.startswith('b') and not op.endswith(('lr', 'ctr')):
        rest = re.sub(r'-?(0x)?[0-9a-fA-F]+$', 'T', rest)   # 0xc and a call's 0xfffffffffffffff4 too
    return op, rest


def cost(out):
    """How far off match.py's listing says a source is, counted as stack.py's cost() does, which Fleet can't import: 3 for a
    missing or extra instruction, 2 for a different one, 1 for other registers only, and 2 for each of match.py's reasons."""
    rows = [harness_feedback.split_row(line) for line in out.splitlines() if compile_compare.ROW.match(line)]
    mine, game = [_word(r[0]) for r in rows if r[0]], [_word(r[1]) for r in rows if r[1]]
    total = 2 * sum(bool(r[2]) for r in rows)
    for op, a, b, c, d in difflib.SequenceMatcher(None, [x[0] for x in mine], [x[0] for x in game], autojunk=False).get_opcodes():
        if op != 'equal':
            total += 2 * min(b - a, d - c) + 3 * abs((b - a) - (d - c))
            continue
        for (_, x), (_, y) in zip(mine[a:b], game[c:d]):
            total += REG.findall(x) != REG.findall(y)
            x, y = REG.sub('R', x), REG.sub('R', y)
            total += 2 * (x != y and not re.search(r'(^|[ ,])0x?0*(\(|$)', x))   # (a 0 of ours: what the linker fills in)
    return total


def _searcher(wt, registers=False):
    """What a pass's result depends on besides the source: stack.py, reword.py and the kinds and rules in rewordings/.
    When one of them changes, a source that had its passes is worth another."""
    kinds = wt + '/tools/rewordings'
    names = sorted(n for n in os.listdir(kinds) if n.endswith(('.py', '.json'))) if os.path.isdir(kinds) else []
    digest = hashlib.sha256()
    more = ('stack_registers.py', 'register_priorities.py', 'cl_debugger.py') if registers else ()
    for path in [*(wt + '/tools/' + n for n in ('stack.py', 'reword.py', *more)), *(kinds + '/' + n for n in names)]:
        if os.path.isfile(path):
            with open(path, 'rb') as f:
                data = f.read()
            digest.update(('%s %d\0' % (os.path.basename(path), len(data))).encode('utf-8') + data)
    return digest.hexdigest()


def _passes(wt, addr, src, done=None, registers=False):
    """How many passes this source has had on this PC with this stack.py and its rewordings (another agent's or an earlier batch's too);
    done: record it."""
    path = '%s/stack/%s%s.json' % (config.STATE, addr, '-registers' if registers else '')
    digest = hashlib.sha256((src.strip() + '\0' + _searcher(wt, registers)).encode('utf-8')).hexdigest()
    if done is not None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        config.write(path, dict(source=digest, passes=done))
        return done
    try:
        with open(path, encoding='utf-8') as f:
            saved = json.load(f)
        return int(saved['passes']) if saved['source'] == digest else 0
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def _run(args, addr, best, budget, seed, settings, registers=False):
    """stack.py's result for best, or None when it gave none."""
    _, src, sym, flags, _ = best
    secs = REGISTER_SECS if registers else SECS
    out = runner.stack(args.wt, addr, src, ['--sym', sym, '--flags', flags, '--budget', str(budget), '--seed', str(seed),
                                            '--maxcost', str(MAX_COST), '--secs', str(secs), *(['--registers'] * registers)],
                       max(cores(settings.get('stack_cpu')), 2 if registers else 1), secs + 60, settings)
    for line in reversed(out.stdout.splitlines()):
        if line.startswith('{'):
            try:
                found = json.loads(line)
            except ValueError:
                continue
            if found.get('addr') == addr and found.get('status') and isinstance(found.get('text'), str):
                return found
    why = (out.stderr or out.stdout).strip().splitlines()
    print('%s %s: stack.py gave no result (%s)' % (time.strftime('%H:%M:%S'), addr, config.scrub(why[-1] if why else 'no output')[:160]),
          flush=True)
    return None


def _checked(args, addr, best, text):
    """The source stack.py calls EXACT as Fleet's own checks and compile see it: the row's new best, or None."""
    _, _, sym, flags, _ = best
    if source_rules.banned(text) or not source_rules.includes_ok(text) or compile_compare.team_refused(args.wt, text, addr):
        return None
    out = compile_compare.compile_text(args.wt, text, addr, sym, flags)
    return (compile_compare.rank(out), text, sym, flags, out) if compile_compare.score(out)[2] else None


def last_try(args, row, best, info):
    """(best, what to add to the row's result). Only an EXACT source replaces best: a closer one can be odd code that
    says something else, and the next person is better off with the model's own."""
    n, addr = row[0], row[1]
    _, src, sym, flags, was = best
    _, tot, exact = compile_compare.score(was)
    budgets = LEVELS[level(info)]
    registers = _registers(args.wt, info, was, config.load())
    if (not (budgets or registers) or exact or not tot or not src or not sym or not tools_hold.FLAGS.fullmatch(flags or '')
            or not tool(args.wt) or tools_hold.flags_held(args.wt) or pinning.compiler_changed()):
        return best, {}
    if budgets and cost(was) > MAX_COST:   # stack.py would only say so too, after taking the slot from a row it could help
        model_calls.log_event(args, 'stack_far', addr, n, best=best)
        budgets = ()
        if not registers:
            return best, {}
    from lsc4fleet.matching import sandbox
    if why := sandbox.no_parser(config.load()):   # (stack.py would end at once, for every miss)
        model_calls.log_event(args, 'stack_no_parser', addr, n, best=best)
        if why not in SAID:
            SAID.add(why)
            print('%s error: no deep search runs: %s' % (time.strftime('%H:%M:%S'), why), flush=True)
        return best, {}
    used, notes = 0, {}
    try:
        with pinning.locked(config.STATE + '/stack-search', 0):   # (0: a try, no wait)
            done = _passes(args.wt, addr, src)
            registers = registers and not _passes(args.wt, addr, src, registers=True)
            passes = [(seed, budgets[seed], False) for seed in range(done, len(budgets))] + [(0, REGISTER_BUDGET, True)] * registers
            if not passes:   # (this source had all its passes on this PC already, here or in another batch)
                model_calls.log_event(args, 'stack_skip', addr, n, best=best)
            stop = False
            for seed, budget, regs in passes:
                if stop and not regs:
                    continue
                model_calls.log_event(args, 'stack_start', addr, n, best=best)
                found = _run(args, addr, best, budget, seed, config.load(), regs)
                if not found:
                    stop = True
                    continue
                used += int(found.get('compiles') or 0)
                won = _checked(args, addr, best, found['text']) if found['status'] == 'EXACT' else None
                model_calls.log_event(args, 'stack_result', addr, n, out=won[4] if won else '', best=won or best, flags=flags,
                                      status=found['status'], compiles=found.get('compiles'), start=found.get('start'),
                                      closest=found.get('best'))
                if won:
                    steps = [str(s[0])[:90] for s in found.get('steps') or []]
                    return won, dict(stack=steps or ['unknown'], stack_compiles=used)
                _passes(args.wt, addr, src, done=seed + 1, registers=regs)
                tried = 'stack.py --registers' if regs else 'stack.py, %d pass%s' % (seed + 1, 'es' if seed else '')
                notes[regs] = '%s: not EXACT (its cost went from %s to %s)' % (tried, found.get('start'), found.get('best'))
                stop = found['status'] != 'no'   # too far off, or the source did not compile there: another order won't help
    except pinning.LockBusy:
        model_calls.log_event(args, 'stack_busy', addr, n, best=best)
    except (OSError, RuntimeError, ValueError) as e:   # this optional pass never costs the row its result
        print('%s %s: stack.py did not run (%s)' % (time.strftime('%H:%M:%S'), addr, config.scrub(str(e))[:160]), flush=True)
    note = '; '.join(notes.values())
    return best, dict(stack_compiles=used, **({'stack_note': note} if note else {})) if used else {}
