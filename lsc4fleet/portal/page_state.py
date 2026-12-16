"""What the portal's parts share: the state dict GET /api/state returns (LATEST, changed only under LOCK), the
collector threads that fill it (every), the fleet's state folder and repos, and run() for gh, git and the rest."""
import json, os, subprocess, threading, time
from lsc4fleet.core import config, pinning


STATE_DIR = config.STATE   # every worker's harness logs and the fleet's state files
REPOS = {'cpp': config.load()['cpp_repo'], 'rust': config.load()['rust_repo']}
NOWIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

LATEST = {'at': {}, 'err': {}, 'alerts': []}
LOCK = threading.Lock()


def run(cmd, timeout=60, env=None):
    r = subprocess.run(pinning.argv(cmd), capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
                       creationflags=NOWIN, env=env)
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout).strip().splitlines()[-1][:300] if (r.stderr or r.stdout).strip()
                           else 'exit %d' % r.returncode)
    return r.stdout


PARSED = {}   # path -> ((mtime_ns, size), what json.load gave): read_json's last parse of each file
PARSED_LOCK = threading.Lock()


def read_json(path):
    """json.load of the file, parsed again only when it changed (its time or size). The fleet's state file grows past
    100 MB and the views read it every few seconds: parsing each time kept the portal's CPU core full, so the pages' own
    files came too slowly. Every caller gets the one parse: read it, never change it. OSError / ValueError: the caller's."""
    key = os.path.normcase(os.path.abspath(path))   # (one file, one parse, spelled with / or \ alike)
    with PARSED_LOCK:   # one parse at a time: a second view waits for it instead of parsing the same file too
        st = os.stat(path)
        seen = PARSED.get(key)
        if seen and seen[0] == (st.st_mtime_ns, st.st_size):
            return seen[1]
        with open(path, encoding='utf-8') as f:   # (closed at once: the fleet can't replace a file the portal holds open)
            data = json.load(f)
        PARSED[key] = (st.st_mtime_ns, st.st_size), data
        return data


def every(name, secs, fn):
    def loop():
        while True:
            t0, wait = time.time(), secs
            try:
                v = fn()
                with LOCK:
                    LATEST[name], LATEST['at'][name] = v, time.time()
                    LATEST['err'].pop(name, None)
            except Exception as e:
                with LOCK:
                    LATEST['err'][name] = '%s: %s' % (type(e).__name__, e)
                wait = min(secs, 60)   # a failed read (no clone yet, gh signed out) tries again within a minute
            time.sleep(max(1.0, wait - (time.time() - t0)))
    threading.Thread(target=loop, name=name, daemon=True).start()
