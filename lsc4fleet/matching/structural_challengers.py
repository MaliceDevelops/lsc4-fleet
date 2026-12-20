"""Opt-in structural challenger selection inside one Search visit (M10)."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import os
import re

from lsc4fleet.matching import beta_verifier, compile_compare, harness_feedback, structural_feedback

ENV_VAR = 'LSC4_STRUCTURAL_CHALLENGERS'
MAX_ALTERNATIVES = 3
ROUTING_CADENCE = 4
STAGNANT_LIMIT = 2

_ROW_CHALLENGERS = ContextVar('matching_row_challengers', default=None)
_FRAME_OP = re.compile(
    r'(?:(stwu|stdu|lwz|ld)\s+r1,\s*(-?(?:0x[0-9a-f]+|\d+))\(r1\)|'
    r'(addi)\s+r1,\s*r1,\s*(-?(?:0x[0-9a-f]+|\d+)))'
)
_SAVE_HELPER = re.compile(r'__(?:save|rest)(?:gprlr|fpr|vmx)_\d+')
_CALLEE_REG = re.compile(r'^([rfv])(1[4-9]|2\d|3[01])$')
_CALL_WHY = re.compile(r'calls ([^;]+);')


@contextmanager
def row_scope(active):
    """Scope structural challenger mode to one matching row without leaking across worker threads."""
    token = _ROW_CHALLENGERS.set(active)
    try:
        yield
    finally:
        _ROW_CHALLENGERS.reset(token)


def enabled(info=None, args=None):
    """Strictly opt-in via LSC4_STRUCTURAL_CHALLENGERS=1 or explicit row scope."""
    active = _ROW_CHALLENGERS.get()
    if active is not None:
        return bool(active)
    if args is not None and getattr(args, 'structural_challengers', None) is not None:
        return bool(args.structural_challengers)
    return os.environ.get(ENV_VAR, '1' if (info or {}).get('structural_challengers') is True else '0') == '1'


def _call_token(mine_insn, game_insn, marked, why):
    if m := _CALL_WHY.search(why):
        return m.group(1).strip()
    if not marked:
        g_op, _, g_rest = game_insn.partition(' ')
        if g_op.rstrip('+-') in ('bl', 'bla') and g_rest:
            return g_rest.split(',')[0].strip()
    branch = beta_verifier.direct(mine_insn)
    if branch and branch[1]:
        return '%#x' % branch[1]
    return 'bl'


def structural_signature(out):
    """Return canonical (frame_shape, call_order, branch_structure) for a compiled listing, or None."""
    if not out or not compile_compare.score(out)[1]:
        return None
    allocs, lr_saved, callee_regs, save_helpers = [], False, set(), set()
    distinct_slots, calls, branches = set(), [], []
    idx = 0
    for line in out.splitlines():
        if not compile_compare.ROW.match(line):
            continue
        marked = line.startswith('**')
        mine_insn, game_insn, why = harness_feedback.split_row(line)
        if not mine_insn:
            continue
        op, _, rest = mine_insn.partition(' ')
        op_base = op.rstrip('+-')
        if fm := _FRAME_OP.fullmatch(mine_insn):
            f_op = fm.group(1) or fm.group(3)
            disp = int(fm.group(2) or fm.group(4), 0)
            allocs.append((f_op, disp))
        if op_base in ('mflr', 'mtlr'):
            lr_saved = True
        if sa := structural_feedback.stack_access(mine_insn):
            s_op, reg, offset = sa
            if _CALLEE_REG.fullmatch(reg):
                if s_op.startswith('st'):
                    callee_regs.add(reg)
            else:
                distinct_slots.add((offset, structural_feedback.STACK_WIDTH[s_op]))
        if op_base in ('bl', 'bla'):
            target = _call_token(mine_insn, game_insn, marked, why)
            calls.append(('bl', target))
            if sh := _SAVE_HELPER.search(target):
                save_helpers.add(sh.group(0))
                if 'gprlr' in sh.group(0):
                    lr_saved = True
        elif op_base in ('bctrl', 'blrl', 'bcctrl', 'bclrl'):
            calls.append(('ind', op_base))
        elif op_base.startswith('b'):
            call_pos = len(calls)
            if op_base == 'blr':
                branches.append(('ret', 'blr', call_pos))
            elif op_base.endswith(('lr', 'lrl')):
                branches.append(('cret', op_base, call_pos))
            elif op_base.endswith(('ctr', 'ctrl')):
                branches.append(('switch', op_base, call_pos))
            else:
                direct = beta_verifier.direct(mine_insn)
                if 'calls ' in why or 'out of the function' in why:
                    direction = 'tail'
                elif direct and direct[1] == 0 and idx > 0:
                    direction = 'tail'
                else:
                    off = harness_feedback.branch_offset(mine_insn, idx * 4, None)
                    if off is None:
                        direction = 'ext'
                    elif off <= idx * 4:
                        direction = 'back'
                    else:
                        direction = 'fwd'
                branches.append((op_base, direction, call_pos))
        idx += 1
    if idx == 0:
        return None
    slot_widths = tuple(sorted(Counter(width for _, width in distinct_slots).items()))
    frame_shape = (tuple(allocs), lr_saved, len(callee_regs), tuple(sorted(save_helpers)), slot_widths)
    return frame_shape, tuple(calls), tuple(branches)


def describe_signature(sig_or_out):
    """Compact human-readable structural summary for prompts and diagnostics."""
    sig = structural_signature(sig_or_out) if isinstance(sig_or_out, str) else sig_or_out
    if not sig:
        return 'unknown structure'
    frame_shape, call_order, branch_structure = sig
    allocs, lr_saved, callee_n, _, slots = frame_shape
    frame_bytes = next((-d for op, d in allocs if op in ('stwu', 'stdu') and d < 0), 0)
    loops = sum(1 for _, direction, _ in branch_structure if direction == 'back')
    switches = sum(1 for kind, _, _ in branch_structure if kind == 'switch')
    conds = sum(1 for kind, direction, _ in branch_structure
                if direction in ('fwd', 'back') and kind not in ('b', 'ba'))
    parts = [f'frame {frame_bytes}B' if frame_bytes else 'leaf frame']
    if lr_saved or callee_n:
        parts.append(f'saved={int(lr_saved)}lr/{callee_n}nv')
    if slots:
        parts.append('slots=' + ','.join(f'{count}x{width}B' for width, count in slots))
    parts.append(f'calls={len(call_order)}')
    branch_desc = f'cond={conds},loops={loops}' + (f',switch={switches}' if switches else '')
    parts.append(branch_desc)
    return '; '.join(parts)


@dataclass
class Challenger:
    sig: tuple
    trial: object
    stagnant: int = 0
    seq: int = 0


class ChallengerPool:
    """In-memory per-visit pool keeping the champion and up to 3 distinct structural alternatives."""

    def __init__(self, max_alternatives=MAX_ALTERNATIVES, cadence=ROUTING_CADENCE,
                 stagnant_limit=STAGNANT_LIMIT):
        self.max_alternatives = max_alternatives
        self.cadence = cadence
        self.stagnant_limit = stagnant_limit
        self.champion = None
        self.champion_sig = None
        self.groups = {}
        self.retired = set()
        self.discovered_groups = set()
        self.seq = 0
        self.routed_turns = 0
        self.retirements = 0

    @staticmethod
    def _sort_key(entry):
        return (-entry.trial.rank, entry.stagnant, entry.trial.n, entry.seq, entry.sig)

    def _upsert(self, sig, trial, reset_stagnant=True):
        if sig in self.groups:
            cur = self.groups[sig]
            if trial.rank > cur.trial.rank:
                cur.trial = trial
                cur.seq = self.seq
                if reset_stagnant:
                    cur.stagnant = 0
            return
        candidate = Challenger(sig=sig, trial=trial, stagnant=0, seq=self.seq)
        if len(self.groups) < self.max_alternatives:
            self.groups[sig] = candidate
            return
        worst = max(self.groups.values(), key=self._sort_key)
        if self._sort_key(candidate) < self._sort_key(worst):
            del self.groups[worst.sig]
            self.groups[sig] = candidate

    def observe(self, trial, best_trial):
        """Record a compiled listing trial against the current champion."""
        sig = structural_signature(trial.out)
        if sig is None:
            return None
        self.discovered_groups.add(sig)
        self.seq += 1
        prev_champ = self.champion
        prev_sig = self.champion_sig
        if best_trial is not None and best_trial is not prev_champ:
            champ_sig = structural_signature(best_trial.out) if best_trial is not trial else sig
            self.champion = best_trial
            self.champion_sig = champ_sig
            if champ_sig in self.groups:
                del self.groups[champ_sig]
            if prev_champ is not None and prev_sig is not None and prev_sig != champ_sig:
                if prev_sig not in self.retired:
                    self._upsert(prev_sig, prev_champ, reset_stagnant=False)
            return sig
        if sig == self.champion_sig or sig in self.retired:
            return sig
        self._upsert(sig, trial, reset_stagnant=True)
        return sig

    def select(self, proposal_no):
        """Return the active alternative to route proposal_no to (1-indexed), or None."""
        if proposal_no <= 0 or proposal_no % self.cadence != 0 or not self.groups:
            return None
        return min(self.groups.values(), key=self._sort_key)

    def record_turn(self, sig, trials, pre_best_rank, pre_group_rank):
        """Update stagnation for a routed challenger turn; retire after stagnant_limit misses."""
        self.routed_turns += 1
        progressed = any(compile_compare.score(tr.out)[2] for tr in trials)
        if not progressed and self.champion is not None and self.champion.rank > pre_best_rank:
            progressed = True
        if not progressed and sig in self.groups and self.groups[sig].trial.rank > pre_group_rank:
            progressed = True
        if progressed:
            if sig in self.groups:
                self.groups[sig].stagnant = 0
            return False
        if sig in self.groups:
            entry = self.groups[sig]
            entry.stagnant += 1
            if entry.stagnant >= self.stagnant_limit:
                del self.groups[sig]
                self.retired.add(sig)
                self.retirements += 1
                return True
        return False

    def alternatives(self):
        """Active distinct structural alternatives in deterministic priority order."""
        return tuple(entry.trial for entry in sorted(self.groups.values(), key=self._sort_key))

    def kept(self):
        """Champion followed by up to max_alternatives distinct structural alternatives."""
        alts = self.alternatives()
        return ((self.champion,) + alts) if self.champion is not None else alts

    def stats(self):
        return {
            'structural_challengers': True,
            'challenger_turns': self.routed_turns,
            'challenger_retirements': self.retirements,
            'challenger_groups': len(self.discovered_groups),
            'challenger_pool': len(self.groups),
        }


def routing_note(entry, proposal_no, champion, shown_fn):
    """Build prompt guidance for a routed structural challenger proposal."""
    summary = describe_signature(entry.sig)
    champ_note = ' (champion is still run %d)' % champion.n if champion else ''
    body = shown_fn(entry.trial, 'Structural challenger run %d (%s; %s)' % (
        entry.trial.n, entry.trial.why, summary))
    return (
        'Proposal %d explores a distinct structural challenger%s. '
        'Improve this candidate (%s) rather than reverting to the champion\'s frame, call order, or branches.\n%s'
        % (proposal_no, champ_note, summary, body)
    )
