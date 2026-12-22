"""More than one Claude account on this PC: an agent's `claude_alias` setting.

Claude Code keeps a sign-in per config folder (CLAUDE_CONFIG_DIR), so a second account is usually a command of your own,
such as `claude-work`, that sets the folder and starts claude. Fleet never runs that command: it reads which folder it
names, and starts its own approved claude with that folder. The alias can also be the folder itself.

Saving the settings resolves the alias to `claude_dir`, and that is what runs, so a command changed later has no effect
until the settings are saved again. Without an alias nothing changes: the usual sign-in."""
import os, re

from lsc4fleet.core import config

NAME = re.compile(r'[A-Za-z0-9][\w.-]{0,63}')
SUFFIXES = ('.cmd', '.bat', '.ps1', '', '.sh')
RC_FILES = ('.bashrc', '.bash_aliases', '.bash_profile', '.profile', '.zshrc', '.zprofile')
MAX = 65536   # bytes: a command that sets a folder is a few lines, so a program is never read whole
SETS = re.compile(r'(?P<q>["\']?)(?:\$env:)?CLAUDE_CONFIG_DIR["\']?\s*=\s*(?P<value>.*)')
CYGPATH = re.compile(r'["\']?\$\(\s*cygpath\s+(?:-\w+\s+)*["\']?(?P<path>[^"\')]+)')
# These sign Claude Code in over whatever the config folder holds: never passed on to a named account
OVERRIDES = ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN')


def _expand(value):
    """A folder as a script writes it (~, $HOME, ${HOME}, $env:X, %X%, /c/...), or '' when it needs more than that."""
    home = os.path.expanduser('~')

    def var(m):
        name = next(g for g in m.groups() if g)
        return home if name.upper() in ('HOME', 'USERPROFILE') else os.environ.get(name, m.group())
    value = re.sub(r'%(\w+)%|\$\{(\w+)\}|\$env:(\w+)|\$(\w+)', var, value.strip())
    if os.name == 'nt':
        value = re.sub(r'^/([A-Za-z])/', r'\1:/', value)
    value = os.path.expanduser(value)
    return '' if re.search(r'[$%`]', value) or not os.path.isabs(value) else os.path.abspath(value).replace('\\', '/')


def folder_in(text, batch=False):
    """The folder that a script or an alias line gives CLAUDE_CONFIG_DIR, or ''. batch: cmd takes an unquoted value to
    the end of the line, where a shell stops at a space."""
    for line in text.splitlines():
        if re.match(r'\s*(#|::|@?rem\b)', line, re.I) or not (m := SETS.search(line)):
            continue
        value = m['value'].strip()
        if cyg := CYGPATH.match(value):
            value = cyg['path']
        elif value[:1] in ('"', "'"):
            value = value[1:].split(value[0], 1)[0]
        elif batch:
            value = value.split('"' if m['q'] else '&', 1)[0]
        else:
            value = re.split(r'[\s;"\']', value, maxsplit=1)[0]
        if value := _expand(value):
            return value
    return ''


def _read(path):
    try:
        with open(path, 'rb') as f:
            data = f.read(MAX + 1)
    except OSError:
        return ''
    return '' if len(data) > MAX or b'\0' in data else data.decode('utf-8-sig', 'replace')


def _command(name):
    """The folder set by the command `name`: a script on PATH, else an alias in a shell's startup file."""
    for d in config.FIND_PATH.split(os.pathsep):
        for suffix in SUFFIXES if d else ():
            if found := folder_in(_read(os.path.join(d, name + suffix)), suffix in ('.cmd', '.bat')):
                return found
    for rc in RC_FILES:
        for line in _read(os.path.join(os.path.expanduser('~'), rc)).splitlines():
            m = re.match(r'\s*alias\s+%s=(["\'])(.*)\1' % re.escape(name), line)
            if m and (found := folder_in(m[2])):
                return found
    return ''


def resolve(alias):
    """The config folder of an alias (a command's name, or a folder); '' for the usual sign-in. ValueError if none."""
    alias = str(alias or '').strip().strip('"')
    if not alias or alias.lower() == 'claude':
        return ''
    if NAME.fullmatch(alias):
        found = _command(alias)
        beside = os.path.expanduser('~/.' + alias).replace('\\', '/')   # claude-work: ~/.claude-work, as most name it
        found = found or (beside if os.path.isdir(beside) else '')
        if not found:
            raise ValueError('no command "%s" that sets CLAUDE_CONFIG_DIR was found. Enter its config folder instead, '
                             'such as ~/.claude-work' % alias)
    else:
        found = _expand(alias)
    if not found or not os.path.isdir(found):
        raise ValueError('the Claude config folder of "%s" was not found' % alias)
    same = lambda p: os.path.normcase(os.path.realpath(p))
    return '' if same(found) == same(os.path.expanduser('~/.claude')) else found


def apply(agent, before):
    """Set a saved agent's claude_dir from its claude_alias. A client that omits the alias leaves it as it was, and a
    command that has since gone keeps the folder it named."""
    if 'claude_alias' in before:
        agent.setdefault('claude_alias', before['claude_alias'])
    folder = before.get('claude_dir', '') if before.get('claude_alias') == agent.get('claude_alias') else ''
    agent.pop('claude_dir', None)
    alias = str(agent.get('claude_alias') or '').strip()
    if agent.get('connect') != 'claude-cli' or not alias:
        agent.pop('claude_alias', None)
        return
    try:
        folder = resolve(alias)
    except ValueError as e:
        if not folder:
            raise ValueError('agent %s: Claude account: %s' % (agent['name'], e)) from None
    agent['claude_alias'] = alias
    if folder:
        agent['claude_dir'] = folder
    else:
        del agent['claude_alias']


def env(folder):
    """The environment for a Claude CLI run on the account in `folder` ('': the usual sign-in)."""
    out = dict(os.environ, DISABLE_AUTOUPDATER='1')
    if folder:
        for name in OVERRIDES:
            out.pop(name, None)
        out['CLAUDE_CONFIG_DIR'] = os.path.normpath(folder)
    return out


def label(alias, folder):
    """An account's name for logs, the setup check and the map's board: never the whole path, which names your user."""
    if NAME.fullmatch(alias or ''):
        return alias
    return os.path.basename(folder.rstrip('/\\')).lstrip('.') or 'extra account'


def named(agents):
    """{folder: label} of every extra account the enabled agents use, each account once."""
    out = {}
    for a in agents:
        if a.get('connect') == 'claude-cli' and a.get('claude_dir') and a.get('enabled', True):
            if os.path.normcase(a['claude_dir']) not in map(os.path.normcase, out):
                out[a['claude_dir']] = label(a.get('claude_alias'), a['claude_dir'])
    return out
