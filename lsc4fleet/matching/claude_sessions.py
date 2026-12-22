"""One Claude Code session per row (the agent's `cli_session` setting, off by default).

Without it each reply starts a new `claude -p` with the whole conversation as one block of text. That block changes every
time, so it is written to the prompt cache on every reply (1.25 times the input price or more) and never read from it.
Here the row's first request opens a session, and each later one resumes it with the newest message alone: what came
before is read from the cache, at a tenth of the price. The model sees the same messages.

Both loops only add to the end of the conversation, except when they start over or fold old replies away: then the next
request isn't the last one plus a message, and it opens a new session. So does the request after a failed one.

Claude Code can only resume a session it saved, so it writes one under ~/.claude/projects/. It is deleted when the row
moves to a new session or ends, and sweep() deletes what a killed fleet left."""
import contextlib, glob, os, re, shutil, tempfile, threading, time, uuid
from pathlib import Path

PREFIX = 'lsc4-row-'
NEEDS = {'--session-id', '--resume', '--system-prompt-file'}
STALE = 2 * 86400   # seconds after which a session folder nobody deleted is a killed fleet's
LOCAL = threading.local()   # .on: this thread works on a row; .session: its open one
SWEPT, SWEEP = set(), threading.Lock()   # the accounts (config folders) this process has swept, each by its first session


def projects(home=''):
    """Where Claude Code saves sessions: one folder for each folder it was started in. home: an extra account's config
    folder (claude_accounts)."""
    return os.path.join(home or os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude'), 'projects')


def saved(folder, home=''):
    """The folders under projects() named after a working folder of ours: its path with every odd character a dash."""
    name = re.sub(r'[^A-Za-z0-9]', '-', folder)
    return [p for p in glob.glob(os.path.join(glob.escape(projects(home)), '*-' + name)) if os.path.isdir(p)]


def sweep(now=None, home=''):
    for p in glob.glob(os.path.join(glob.escape(projects(home)), '*-%s*' % PREFIX)):
        with contextlib.suppress(OSError):
            if (now or time.time()) - os.path.getmtime(p) > STALE:
                shutil.rmtree(p, ignore_errors=True)


class Session:
    def __init__(self, key, system, home=''):
        self.key, self.id, self.sent, self.home = key, str(uuid.uuid4()), [], home
        self.cwd = tempfile.mkdtemp(prefix=PREFIX)
        self.system = Path(self.cwd, 'system.txt')
        self.system.write_text(system, encoding='utf-8', newline='\n')

    def close(self):
        for p in (*saved(os.path.basename(self.cwd), self.home), self.cwd):
            shutil.rmtree(p, ignore_errors=True)


def end():
    """Close this thread's session, if one is open."""
    s, LOCAL.session = getattr(LOCAL, 'session', None), None
    if s:
        s.close()


@contextlib.contextmanager
def row():
    """Sessions are used only inside this: a call from elsewhere (the settings page's test) stays on its own."""
    before = getattr(LOCAL, 'on', False)
    end()
    LOCAL.on = True
    try:
        yield
    finally:
        end()
        LOCAL.on = before


def usable(b, caps, messages):
    return (b.get('cli_session') is True and getattr(LOCAL, 'on', False) and b.get('schema') is None and NEEDS <= caps
            and len(messages) > 1 and messages[0]['role'] == 'system' and messages[-1]['role'] == 'user')


def start(cmd, messages, transcript, home=''):
    """(cmd for a session, the text to send, the session, whether it was open already). transcript: cli_agents.transcript,
    for a new session that begins in the middle of a conversation. home: an extra account's config folder."""
    cmd, now = list(cmd), [(m['role'], m['content']) for m in messages]
    key = tuple(cmd[:1] + [home] + [x for x in cmd if x.startswith('--model=')])
    s = getattr(LOCAL, 'session', None)
    resumed = bool(s and s.key == key and len(now) == len(s.sent) + 1 and now[:-1] == s.sent)
    if not resumed:
        end()
        with SWEEP:
            fresh = home not in SWEPT
            SWEPT.add(home)
        if fresh:
            sweep(home=home)
        s = LOCAL.session = Session(key, messages[0]['content'], home)
    cmd.remove('--no-session-persistence')
    at = cmd.index('--system-prompt')
    cmd[at:at + 2] = ['--system-prompt-file', str(s.system), *(['--resume', s.id] if resumed else ['--session-id', s.id])]
    text = messages[-1]['content'] if resumed or len(messages) == 2 else transcript(messages[1:])
    return cmd, text, s, resumed


def replied(s, messages, reply):
    """The request worked: the next one can go on from here."""
    s.sent = [*((m['role'], m['content']) for m in messages), ('assistant', reply)]
