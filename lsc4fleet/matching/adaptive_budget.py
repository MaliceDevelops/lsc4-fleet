"""M12: bounded extra compiles for 2 KiB+ rows whose search is still improving (off unless an agent opts in).

search.py's existing stretch gives every row up to STRETCH compiles past its budget while its best rose within the last
RISING compiles, however small the rise and however many of those compiles were known listings. For a 2 KiB+ row that
an agent opted in, this module decides instead, from three signals, within hard ceilings:
- material rank gains (MATERIAL, measured against the last gain, so a creep of single words adds up),
- anchor progress (more of the target's calls and exits covered; coverage_feedback.analyze, read-only, unknown stays unknown),
- fresh listings among the last WINDOW compiles (a known listing is no new information).

Nothing is taken from the base budget: a row always gets what it had. The policy only decides how much is added past
it, in grants of GRANT (GRANT_STRONG after two gains), and each grant has to be earned by progress made after the
previous one. It never decides EXACT, ranks, or what is compiled; match.py's verdict is untouched. Cross-visit
scheduling is M06's, not here.

Hard ceilings, all of which must hold for a grant (docs/M12-ADAPTIVE-BUDGETS.md):
- extras: at most `cap` (the agent's number, EXTRA_MAX, and EXTRA_FRAC of the base budget) per row, restarts included;
- total: builds the row has cost in all (carried across restarts, this visit's compiles with every variant, the seeds'
  recompiles and CPU probes) stay under base + cap, so side work uses the extras first;
- replies: the row's reply ceiling, and cap + EXTRA_REPLY_SLACK past the base budget;
- time: the row's 5 hours, and EXTRA_SECS after the first grant.
The numbers are untuned guesses, not fitted to any outcome.

Tests: python -I tests/test_adaptive_budget.py"""
import collections, math, os

from lsc4fleet.matching import coverage_feedback

MIN_BYTES = 2048        # rows below this keep search.py's stretch
EXTRA_MAX = 40          # most extra compiles a row can ever get
EXTRA_FRAC = 0.5        # and at most this share of its base budget
GRANT, GRANT_STRONG = 8, 12   # compiles per grant; with two or more gains in the window
WINDOW = 12             # compiles looked back over
MATERIAL = 0.005        # rank rise (0-1, a share of the aligned words) that counts as a gain
MIN_FRESH, MIN_FRESH_SHARE = 3, 0.4   # fresh listings needed in the window, and their share of it
REPEAT_STOP = 3         # this many known listings (or failed builds) at the end: no grant
EXTRA_REPLY_SLACK = 6   # replies past the base budget: one per extra compile at most, and this many that build nothing
EXTRA_SECS = 3600       # seconds from the first grant
LONGEST = 5 * 3600      # the row's whole time (search.LONGEST)


def setting(info, args=None):
    """The most extra compiles a row may get, 0 when the policy is off. Opt-in only, and not a Moonshot default: it spends
    compiles. The agent's `adaptive_budget` (true: EXTRA_MAX, or a number of compiles) or `LSC4_ADAPTIVE_BUDGET=1`;
    `LSC4_ADAPTIVE_BUDGET=0` turns it off over a setting."""
    env = os.environ.get('LSC4_ADAPTIVE_BUDGET')
    if env == '0':
        return 0
    value = getattr(args, 'adaptive_budget', None)
    if value is None:
        value = (info or {}).get('adaptive_budget')
    if value is True or (value is None and env == '1'):
        return EXTRA_MAX
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return min(value, EXTRA_MAX)
    return 0


def anchors(out):
    """Calls and exits of the target the build covers, or None when the target or its extent is unknown."""
    try:
        report = coverage_feedback.analyze(out)
    except Exception:   # an optional signal cannot take over the stock loop
        return None
    if not report.get('known_target') or not report['calls_total'] + report['exits_total']:
        return None
    return report['calls_covered'] + report['exits_covered']


def plan_for(info, args, size, base, per, rank0=None, longest=LONGEST):
    """A Plan for this row, or None: off, below MIN_BYTES, or no budget to add to (search.py then does what it always did)."""
    cap = setting(info, args)
    if not cap or size < MIN_BYTES or base < 1:
        return None
    return Plan(base, min(cap, EXTRA_MAX, max(1, math.ceil(EXTRA_FRAC * base))), per, rank0, longest)


class Plan:
    """One row's allowance. note() sees every compile, left() answers how many more the row may run."""
    def __init__(s, base, cap, per, rank0=None, longest=LONGEST, extra_secs=EXTRA_SECS):
        s.base, s.cap, s.per, s.longest, s.extra_secs = base, cap, per, longest, extra_secs
        s.mark = rank0 if rank0 is not None and rank0 >= 0 else None   # rank at the last gain (the seed's, to begin with)
        s.anchor_mark = None
        s.window = collections.deque(maxlen=WINDOW)   # whether each recent compile was a fresh listing
        s.gains = []              # run index of each gain
        s.tail = 0                # known listings in a row at the end
        s.granted = 0
        s.end = None              # runs the row may reach before the next decision
        s.last_decision = 0
        s.first_reply = s.first_secs = None
        s.grants, s.refused = [], None

    def note(s, run, rank, fresh, out=None):
        """One compile (run: its number in the visit). fresh: it compiled to a listing the row had not seen."""
        s.window.append(bool(fresh))
        s.tail = 0 if fresh else s.tail + 1
        moved = False
        if s.mark is None:
            s.mark = rank
        elif rank >= s.mark + MATERIAL:
            moved, s.mark = True, rank
        if fresh and out is not None:
            a = anchors(out)
            if a is not None:
                moved = moved or (s.anchor_mark is not None and a > s.anchor_mark)
                s.anchor_mark = a if s.anchor_mark is None else max(s.anchor_mark, a)
        if moved:
            s.gains.append(run)

    def left(s, runs, limit, *, carried=0, side=0, replies=0, most=10 ** 9, secs=0):
        """How many more compiles the row may run (0 or less: stop). limit: the base budget still open this visit. carried: builds
        before a restart, counted whole; side: seed recompiles and CPU probes, for the total ceiling."""
        if s.end is None:
            s.end = limit
        if secs >= s.longest or (s.first_secs is not None and secs - s.first_secs >= s.extra_secs):
            s.refused = 'time'
            return 0
        if replies >= most or (s.first_reply is not None and replies - s.first_reply >= s.cap + EXTRA_REPLY_SLACK):
            s.refused = 'replies' if replies >= most else 'extra_replies'
            return 0
        if runs < limit:
            # Keep the original model allowance, but never let the restart floor bypass the ceiling.
            room = s.base + s.cap - carried - side - runs
            left = min(limit - runs, max(0, s.base - carried - runs, room))
            if not left:
                s.refused = 'ceiling'
            return left
        if s.first_reply is None:
            s.first_reply = replies
        room = s.base + s.cap - (carried + runs + side)   # the total ceiling
        if runs < s.end:   # a grant still open (and the ceiling can still close it)
            return min(s.end - runs, max(0, room))
        s.refused = s._why(runs, replies, most, secs, room)
        if s.refused:
            return 0
        size = min(GRANT_STRONG if len(s._gains(runs)) >= 2 else GRANT, s.cap - s.granted, room, (most - replies) * s.per)
        s.granted += size
        s.last_decision, s.end = runs, runs + size
        s.first_secs = secs if s.first_secs is None else s.first_secs
        s.grants.append((runs, size))
        return size

    def _gains(s, runs):
        """Gains since the last decision and inside the window."""
        return [g for g in s.gains if g > s.last_decision and g > runs - WINDOW]

    def _why(s, runs, replies, most, secs, room):
        """Why no grant now, or ''."""
        if s.granted >= s.cap:
            return 'cap'
        if room < 1:
            return 'ceiling'
        if replies >= most:
            return 'replies'
        if replies - s.first_reply >= s.cap + EXTRA_REPLY_SLACK:
            return 'extra_replies'
        if secs >= s.longest or (s.first_secs is not None and secs - s.first_secs >= s.extra_secs):
            return 'time'
        if not s._gains(runs):
            return 'no_progress'
        fresh = sum(s.window)
        if s.tail >= REPEAT_STOP or fresh < min(MIN_FRESH, len(s.window)) or fresh < MIN_FRESH_SHARE * len(s.window):
            return 'repeats'
        return ''

    def summary(s, runs, limit):
        """What the row got, for its result and the portal."""
        return dict(cap=s.cap, granted=s.granted, extra=max(0, runs - limit), refused=s.refused or '', grants=list(s.grants))
