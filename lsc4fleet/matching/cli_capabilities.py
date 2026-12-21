"""Version and help probes only, keyed by the unique directory created on each pin."""
import functools, os, re, subprocess, tempfile
from lsc4fleet.core import config, pinning


@functools.lru_cache(maxsize=32)
def probe(name, exe):
    with tempfile.TemporaryDirectory(prefix='lsc4-probe-', ignore_cleanup_errors=True) as cwd:
        env = dict(os.environ, HOME=cwd, USERPROFILE=cwd, CODEX_HOME=cwd, APPDATA=cwd, LOCALAPPDATA=cwd,
                   DISABLE_AUTOUPDATER='1', AGY_CLI_DISABLE_AUTO_UPDATE='true', OPENCODE_DISABLE_AUTOUPDATE='1')

        def run(*args):
            p = subprocess.run([exe, *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, encoding='utf8', errors='replace',
                               creationflags=config.NOWIN, timeout=15)
            return (p.stdout + '\n' + p.stderr).strip() if not p.returncode else ''

        version = re.search(r'\d+\.\d+\.\d+(?:[-.][\w.-]+)?', run('--version'))
        args = {'codex': ['exec'], 'opencode': ['run']}.get(name, [])
        help_text = run(*args, '--help')
        if not help_text:
            raise RuntimeError('%s: failed to read CLI capabilities' % name)
        flags = set(re.findall(r'--[\w-]+', help_text))
        if '--system-prompt[-file]' in help_text:   # how Claude Code's help names the two
            flags.add('--system-prompt-file')
        if 'stream-json' in help_text:
            flags.add('stream-json')
        if name == 'agy' and re.search(r'(?m)^\s*acp\s', help_text):
            acp = run('acp', '--help')
            if all(f in acp for f in ('--gemini-dir', '--app-data-dir', '--sandbox',
                                      '--disable-telemetry', '--include-default-customizations')):
                flags.add('acp')
        return version.group() if version else 'unknown', frozenset(flags)


def approved(previous, current):
    """Warm the portal's cache after a replacement. Fleet processes check their own copy on first use."""
    for name in pinning.COPY:
        path = current['exe'].get(name)
        if path and path != previous.get(name):
            try:
                version, _ = probe(name, pinning.exe(name))
                print('%s CLI version %s' % (name, version))
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print('%s capability probe failed: %s' % (name, type(exc).__name__))
