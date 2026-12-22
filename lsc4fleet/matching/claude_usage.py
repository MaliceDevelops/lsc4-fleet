"""A Claude account's 5-hour and weekly use, asked of Claude Code itself: `claude -p /usage`.

Claude Code answers it without a model call, in a second or two. The answer is saved where each reply's own usage
report goes (cli_agents.save_claude_usage), so every reader of usage has it. An older Claude Code may take /usage for
a prompt: a reply that used a model is noticed, and that program isn't asked again."""
import json, os, re, subprocess, tempfile, threading, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from lsc4fleet.core import config, pinning
from lsc4fleet.matching import claude_accounts, cli_agents

FRESH = 50   # seconds a saved reading is good for (the portal looks once a minute, the fleet before each reply)
RETRY = 300   # seconds to leave an account alone after an answer without usage in it
# WAIT: account folder -> when to ask again; NO_USAGE: programs that took /usage for a prompt
LOCK, WAIT, NO_USAGE = threading.Lock(), {}, set()
LINE = re.compile(r'^Current (session|week \(all models\)): *([\d.]+)% used(?:.*?\bresets ([^\n]+))?', re.M)
RESET = re.compile(r'(?:([A-Z][a-z]{2})[a-z]* (\d{1,2})(?:,| at)? )?(\d{1,2})(?::(\d\d))? ?([ap])m'
                   r'(?: \(([\w/+-]+)\))?', re.I)
MONTHS = 'jan feb mar apr may jun jul aug sep oct nov dec'.split()


def reset_time(text, now):
    """Epoch seconds of `Dec 22, 8:40pm (Asia/Tokyo)` or `8:40pm`, the next one after now; 0 when it can't be read."""
    m = RESET.search(text or '')
    if not m:
        return 0
    month, day, hour, minute, half, zone = m.groups()
    try:
        tz = ZoneInfo(zone) if zone else None
    except (OSError, ValueError, KeyError):   # (Windows has no zone list of its own: it is this PC's zone anyway)
        tz = None
    today = datetime.fromtimestamp(now, tz)
    try:
        at = today.replace(hour=int(hour) % 12 + 12 * (half.lower() == 'p'), minute=int(minute or 0),
                           second=0, microsecond=0)
        if month:
            at = at.replace(month=MONTHS.index(month.lower()) + 1, day=int(day))
            if at < today - timedelta(days=180):
                at = at.replace(year=at.year + 1)
        elif at < today:
            at += timedelta(days=1)
    except ValueError:
        return 0
    return at.timestamp()


def parse(text, now):
    """{'five': {'used', 'resets'}, 'week': ...} from /usage's text; a window it doesn't show is left out."""
    return {'five' if name == 'session' else 'week':
            {'used': min(100.0, float(used)), 'resets': reset_time(resets, now)}
            for name, used, resets in LINE.findall(text or '')}


def refresh(folder=''):
    """Ask Claude Code for this account's usage unless the saved reading is fresh. Whether the saved one is fresh now;
    never raises, as the readings from before still stand."""
    folder = folder or ''
    with LOCK:
        now = time.time()
        if now - cli_agents.claude_saved_at(folder) < FRESH:
            return True
        if now < WAIT.get(folder, 0):
            return False
        WAIT[folder] = now + RETRY
        try:
            exe = pinning.exe('claude')
            if exe in NO_USAGE:
                return False
            with tempfile.TemporaryDirectory(prefix='lsc4-usage-', ignore_cleanup_errors=True) as work:
                r = subprocess.run([exe, '-p', '--safe-mode', '--setting-sources', '', '--no-session-persistence',
                                    '--strict-mcp-config', '--tools', '', '--output-format', 'json', '/usage'],
                                   cwd=work, env=claude_accounts.env(folder), stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
                                   creationflags=config.NOWIN)
            answer = json.loads(r.stdout)
            if answer.get('num_turns') or (answer.get('usage') or {}).get('output_tokens'):
                NO_USAGE.add(exe)
                return False
            windows = parse(answer.get('result'), now)
        except (OSError, ValueError, AttributeError, RuntimeError, subprocess.SubprocessError):
            return False
        if not windows:
            return False
        cli_agents.save_claude_usage(windows, folder)
        del WAIT[folder]
        return True
