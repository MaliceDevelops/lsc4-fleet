"""Which programs the fleet runs: each found once, recorded by path and hash (state/pins.json), copied where a
copy is safer, and checked again before every use (exe). A change waits for your OK on the settings page. Signers,
NTFS change numbers and the XDK compiler's own copy are checked too."""
import contextlib, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time
from lsc4fleet.core import acls, config, runner


PINS = config.STATE + '/pins.json'   # what you OK'd (or what was first used): each program's path and where it came from, every
# file's hash, and the XDK the compiler's copy came from
RUN = config.STATE + '/run'   # the copies it runs: made at your OK (or first use), where only this app's folder's accounts may write
EXES = ('git', 'gh', 'powershell', 'taskkill') if os.name == 'nt' else ('git', 'gh')   # run where they're installed (Program Files, Windows: admins only there)
DOCKER = ('docker',)   # one of EXES while compiles run in the sandbox (exes)
COPY = ('claude', 'codex', 'opencode', 'agy')   # run from a copy (copy_in): where these are installed (.local\bin, ...)
SIGNERS = {'claude': 'Anthropic, PBC', 'codex': 'OpenAI OpCo, LLC', 'opencode': 'Anomaly Innovations, Inc https://anoma.ly/',
           'agy': 'Google LLC'}   # (each
# .exe of theirs: whom Windows names as its signer, a signature it checks out; another, or none, isn't run)
if sys.platform == 'darwin':   # macOS: the Developer ID team each one's binaries are signed by (codesign checks them)
    SIGNERS = {'claude': 'Anthropic PBC (Q6L2SF6YDW)', 'codex': 'OpenAI OpCo, LLC (2DC432GLL2)', 'opencode': 'Anomaly Innovations, Inc. (5NZ4Q7NXJ4)'}
SIGNED = {}   # a file's sha256 -> its signer's name ('' for none that checks out): signers
SETTINGS = {'codex': 'codex settings', 'opencode': 'opencode settings', 'agy': 'agy settings'}   # the record's names for the files in each one's
SETTING_OF = {v: k for k, v in SETTINGS.items()}   # machine-wide settings folder, as you OK'd them (policy)
# others may write, and a program loads a DLL from its own folder first, so the program's own hash would not be enough
CL_FILES = ('cl.exe', 'cl.exe.manifest', 'c1.dll', 'c1xx.dll', 'c2.dll', 'mspdb80.dll', 'mspdbcore.dll', 'msobj80.dll', 'tlbref.dll',
            '1033/clui.dll', 'Microsoft.VC80.CRT.manifest', 'msvcr80.dll', 'msvcp80.dll', 'atl80.dll', 'Microsoft.VC80.ATL.manifest',
            'msdisXXX.dll', 'msdis150.dll', 'pgodb80.dll')   # the XDK's compiler as a compile loads it: only these go in its
# copy (copy_in 'cl'), so a DLL put beside cl.exe in the XDK (VERSION.dll) is never copied, and Windows loads its own
SEEN = {}   # (path, size, times) -> hash, for the settings page only (changed)


class LockBusy(RuntimeError):
    """Another process held the lock past the caller's deadline."""


@contextlib.contextmanager
def locked(path, secs=300, check=None):
    """One process at a time through this, by a lock file beside path, waiting up to secs for another to finish."""
    if os.name == 'nt':
        import msvcrt
        lock, unlock = (lambda f: msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)), (lambda f: msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1))
    else:
        import fcntl
        lock, unlock = (lambda f: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)), (lambda f: fcntl.flock(f, fcntl.LOCK_UN))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.lock', 'a') as f:
        end = time.time() + secs
        while True:
            if check:
                check()
            try:
                lock(f)
                break
            except OSError:
                if time.time() >= end:
                    raise LockBusy('%s: another fleet process kept it busy for %d s' % (path, secs)) from None
                time.sleep(0.2)
        try:
            yield
        finally:
            f.seek(0)
            unlock(f)


def sha(p, seen=None):
    """p's sha256, '' when it can't be read. With seen (a dict), a hash taken before of p with the same size and times is
    reused: the settings page asks every 10 s. What runs is always hashed in full."""
    try:
        st = os.stat(p)
        k = (p, st.st_size, st.st_mtime_ns, st.st_ctime_ns, usn(p) if seen is not None else '')   # (times can be set back: usn can't)
        if seen is not None and k in seen:
            return seen[k]
        with open(p, 'rb') as f:
            h = hashlib.file_digest(f, 'sha256').hexdigest()
        if seen is not None:
            seen[k] = h
        return h
    except OSError:
        return ''


def blank():
    """A record with nothing in it: no program recorded yet, and no OK yet."""
    return {'exe': {}, 'src': {}, 'sha': {}, 'set': {}, 'usn': {}, 'xdk': '', 'cl': '', 'ok': False}


def pins():
    """The record as pin last wrote it; empty at first use (no file yet). A file that's there but can't be read stops
    whatever asked, as a changed program would, until your OK writes it again."""
    try:
        with open(PINS, encoding='utf-8') as f:
            p = json.load(f)
        return {'exe': dict(p['exe']), 'src': dict(p.get('src') or {}), 'sha': dict(p['sha']), 'set': dict(p.get('set') or {}),
                'usn': dict(p.get('usn') or {}), 'xdk': str(p.get('xdk') or ''), 'cl': str(p.get('cl') or ''), 'ok': p.get('ok') is True}
    except FileNotFoundError:
        return blank()
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise RuntimeError("%s, the record of the programs you OK'd, can't be read (%s), so the fleet runs none of them: press "
                           "OK at the top of this PC's settings page" % (PINS, type(e).__name__)) from None


def exes(s=None):
    """EXES, and docker while compiles run in the sandbox: without it the fleet never starts docker, nor asks you to OK it."""
    return EXES + (DOCKER if runner.boxed(s) else ())


def copies(s=None):
    """COPY, and the Antigravity CLI (agy) only while an agent uses it: a PC that merely has it installed is asked nothing."""
    uses = any(a.get('connect') == 'agy-cli' and a.get('enabled', True) for a in (s or config.load()).get('agents') or [])
    return tuple(n for n in COPY if n != 'agy' or uses)


def find(name):
    """Where Windows finds name on the PATH this started with (never in the working folder: see the top); opencode, else
    as the OpenCode desktop app ships it. Git for Windows' own mingw64/bin/git.exe, first on PATH in Git Bash, gives way to
    its cmd/git.exe: only that one finds Git's shell with PATH as safe_path has it, and every sign-in through gh needs it."""
    p = shutil.which(name, path=config.FIND_PATH)
    if (name == 'git' and p and (m := re.fullmatch(r'(.+)[\\/](?:mingw64|clangarm64|usr)[\\/]bin[\\/]git\.exe', p, re.I))
            and os.path.isfile(m[1] + '/cmd/git.exe')):
        p = m[1] + '/cmd/git.exe'
    # npm's .cmd uses a relative node_modules path. Pin the signed native
    # binary instead, since the launcher cannot work in an isolated copy.
    if name == 'claude' and p and p.lower().endswith(('.cmd', '.bat')):
        native = os.path.join(os.path.dirname(p), 'node_modules', '@anthropic-ai', 'claude-code', 'bin', 'claude.exe')
        return native.replace('\\', '/') if os.path.isfile(native) else ''
    oc = os.path.expandvars(r'%LOCALAPPDATA%\Programs\ai.opencode.desktop\resources\opencode-cli.exe')
    ag = os.path.expandvars(r'%LOCALAPPDATA%\agy\bin\agy.exe')   # (where its installer puts it, on PATH or not)
    return (p or next((f for n, f in (('opencode', oc), ('agy', ag)) if n == name and os.path.isfile(f)), '')).replace('\\', '/')


def files(w):
    """w if it's a file (or gone), else every file in the folder w."""
    return [os.path.join(r, f).replace('\\', '/') for r, _, fs in os.walk(w) for f in fs] if os.path.isdir(w) else [w]


def bundle(p):
    """The .app macOS program p (or the one it links to) is inside, as Claude Code installs itself; '' when it's in none.
    Its signature covers the bundle, so a copy of the program alone is killed as it starts."""
    m = sys.platform == 'darwin' and p and re.fullmatch(r'(.+\.app)/Contents/MacOS/[^/]+', os.path.realpath(p))
    return m[1] if m else ''


def root(e):
    """The copy's own folder, from the program e in it: e's folder, or the one holding e's .app bundle."""
    m = re.fullmatch(r'(.+)/[^/]+\.app/Contents/MacOS/[^/]+', e)
    return m[1] if m else os.path.dirname(e)


def source(n, s=None):
    """(folder, [names of files in it]) that a copy of n is made from, as installed now: for 'cl' the XDK's compiler
    (CL_FILES from bin/win32) and headers (include/xbox); for a program, it (find), and for codex its helpers beside it
    (codex-*.exe): nothing else a program there could load from its own folder. ('', []) when it isn't there."""
    if n == 'cl':
        x = runner.xdk(s)
        if not os.path.isfile(x + '/bin/win32/cl.exe'):
            return '', []
        return x, ['bin/win32/' + f for f in CL_FILES if os.path.isfile(x + '/bin/win32/' + f)] + sorted(
            f[len(x) + 1:] for f in (files(x + '/include/xbox') if os.path.isdir(x + '/include/xbox') else []))
    p = find(n)
    if not p:
        return '', []
    if n in COPY and (app := bundle(p)):   # the whole bundle, the program first
        base, p = os.path.dirname(app), os.path.realpath(p)
        first = p[len(base) + 1:]
        return base, [first] + sorted(f[len(base) + 1:] for f in files(app) if f != p)
    base = os.path.dirname(p)
    return base, [os.path.basename(p)] + (sorted(f for f in os.listdir(base) if re.fullmatch(re.escape(n) + r'-[\w.-]+' + re.escape(config.EXT), f, re.I))
                                          if n in COPY else [])


def set_of(pairs):
    """One sha256 for files given as (name, hash): what the settings page shows for a program, and its OK takes."""
    return hashlib.sha256(''.join('%s\t%s\n' % (n.lower(), h) for n, h in sorted(pairs, key=lambda x: x[0].lower())).encode()).hexdigest()


def set_sha(base, names, seen=None):
    return set_of((n, sha(base + '/' + n, seen)) for n in names) if names else ''


def signers(fs, known=None):
    """{file: its signer's name} for each of fs whose signature Windows checks out (Get-AuthenticodeSignature: Valid, a
    chain to a root it trusts), '' for any other; by Windows' own PowerShell, and cached by each file's hash (known: hashes
    taken already). A file that changed while it was checked counts as unsigned."""
    hs = {f: (known or {}).get(f) or sha(f) for f in fs}
    todo = [f for f in fs if hs[f] not in SIGNED]
    if todo and os.name != 'nt':   # macOS: codesign, a Developer ID chain to Apple's root; '' anywhere it can't check
        for f in todo:
            name = ''
            if sys.platform == 'darwin':
                try:
                    ok = subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '-R=anchor apple generic', f],
                                        capture_output=True, timeout=120).returncode == 0
                    d = subprocess.run(['/usr/bin/codesign', '-dvv', f], capture_output=True, text=True, timeout=120).stderr
                    m = re.search(r'^Authority=Developer ID Application: (.+)$', d, re.M)
                    name = m[1].strip() if ok and m else ''
                except (OSError, subprocess.SubprocessError):
                    name = ''
            if sha(f) == hs[f]:
                SIGNED[hs[f]] = name
        todo = []
    if todo:
        try:
            r = subprocess.run([config.WINDIR + '\\System32\\WindowsPowerShell\\v1.0\\powershell.exe', '-NoProfile', '-NonInteractive', '-Command',
                                "foreach ($f in $env:LSC4_SIGN -split \"`n\") { $s = Get-AuthenticodeSignature -LiteralPath $f; "
                                "if ($s.Status -eq 'Valid') { 'ok ' + $s.SignerCertificate.GetNameInfo('SimpleName', $false) } else { 'no' } }"],
                               env=ps_env(LSC4_SIGN='\n'.join(f.replace('/', '\\') for f in todo)), capture_output=True, text=True,
                               timeout=120, creationflags=config.NOWIN)
            out = r.stdout.splitlines()
        except (OSError, subprocess.SubprocessError):
            out = []
        if len(out) == len(todo):
            for f, l in zip(todo, out):
                if sha(f) == hs[f]:
                    SIGNED[hs[f]] = l[3:].strip() if l.startswith('ok ') else ''
    return {f: SIGNED.get(hs[f], '') for f in fs}


def unsigned(n, base, names, known=None):
    """'' when n isn't one of SIGNERS, or each .exe of names in base is signed by its publisher; else why not."""
    if n not in SIGNERS:
        return ''
    got = signers([base + '/' + f for f in names   # (in a .app, its programs: their signature covers the rest)
                   if (f.lower().endswith('.exe') if os.name == 'nt' else '.app/' not in f or '.app/Contents/MacOS/' in f)], known)
    bad = ['%s: %s' % (os.path.basename(f), 'signed by ' + s if s else 'no signature %s accepts' % ('Windows' if os.name == 'nt' else 'this OS'))
           for f, s in got.items() if s != SIGNERS[n]]
    return 'not signed by %s (%s)' % (SIGNERS[n], ', '.join(bad)) if bad else ''


ASINVOKER = (b'\n <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">\n  <security>\n   <requestedPrivileges>\n'
             b'    <requestedExecutionLevel level="asInvoker" uiAccess="false"/>\n   </requestedPrivileges>\n  </security>\n </trustInfo>\n')


def copy_in(n, s=None):
    """A new folder in RUN with what n is made from as installed now (source). For 'cl', cl.exe's manifest there asks to
    run as invoker, as the C++ repo's tools/xdk_asinvoker.py makes it, so match.py changes nothing in it. Returns (the
    folder, the set_sha of the files as copied, before that)."""
    base, names = source(n, s)
    d = tempfile.mkdtemp(prefix=('xdk' if n == 'cl' else n) + '-', dir=RUN).replace('\\', '/')
    for f in names:
        os.makedirs(os.path.dirname(d + '/' + f), exist_ok=True)
        shutil.copyfile(base + '/' + f, d + '/' + f)
        if os.name != 'nt':
            os.chmod(d + '/' + f, os.stat(base + '/' + f).st_mode & 0o755)
    h = set_sha(d, names)
    m = d + '/bin/win32/cl.exe.manifest'
    if n == 'cl' and os.path.isfile(m) and b'requestedExecutionLevel' not in (b := open(m, 'rb').read()) and b'</assembly>' in b:
        i = b.rindex(b'</assembly>')
        open(m, 'wb').write(b[:i] + ASINVOKER.replace(b'\n', b'\r\n' if b'\r\n' in b else b'\n') + b[i:])
    return d, h


def wheres(p):
    """What the record p runs, each as its hash check covers it: a program where it's installed (its file), a copy (its
    whole folder: a file added there counts too), the compiler's copy (its folder)."""
    return [root(e) if n in COPY else e for n, e in p['exe'].items() if e] + ([p['cl']] if p['cl'] else [])


def usn(f):
    """f's NTFS file id and change-journal number, as text; '' where they can't be read (a drive with no journal). NTFS
    gives a file a new number when a change to it (its data, times or permissions) is first made through a handle, and
    none can be set back: only an admin can delete a drive's journal. A second write through a handle still open, or
    through a memory map, may not move it again: so the number stands in for a hash only for a copy no other account may
    open for writing, since it was made (copy_open)."""
    if os.name != 'nt':
        return ''
    import ctypes
    from ctypes import wintypes as W
    k32 = ctypes.WinDLL('kernel32')
    k32.CreateFileW.restype, k32.CreateFileW.argtypes = W.HANDLE, [W.LPCWSTR, W.DWORD, W.DWORD, ctypes.c_void_p, W.DWORD, W.DWORD, W.HANDLE]
    k32.DeviceIoControl.argtypes = [W.HANDLE, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [W.HANDLE]
    h = k32.CreateFileW(f, 0x80, 7, None, 3, 0x02000000, None)   # read attributes only, any sharing, open what's there
    if not h or h == W.HANDLE(-1).value:
        return ''
    try:
        buf, n = ctypes.create_string_buffer(512), W.DWORD()
        if not k32.DeviceIoControl(h, 0x900EB, (ctypes.c_ushort * 2)(2, 3), 4, buf, 512, ctypes.byref(n), None):   # FSCTL_READ_FILE_USN_DATA
            return ''
        v3 = ctypes.c_ushort.from_buffer(buf, 4).value == 3   # USN_RECORD_V3: a 128-bit id at 8, the number at 40 (V2: 64-bit, 24)
        u = ctypes.c_int64.from_buffer(buf, 40 if v3 else 24).value
        return '%s:%d' % (bytes(buf[8:24 if v3 else 16]).hex(), u) if u else ''
    finally:
        k32.CloseHandle(h)


def copy_open(d):
    """Whether an account besides you may write the copy d, or the files in it (its folder's permissions, and its first
    file's, which inherit them); True when they can't be read."""
    if os.name != 'nt':   # macOS/Linux: owned by you, and no group or other write bit
        try:
            return any((st := os.stat(q)).st_uid != os.getuid() or st.st_mode & 0o022
                       for q in dict.fromkeys([d, *sorted(files(d))[:1]]))
        except OSError:
            return True
    me = acls.my_sid()
    fine = lambda sid: not acls.other(sid, me)
    return any(acls.who_may(q, acls.CHANGE, fine) != [] for q in dict.fromkeys([d, *sorted(files(d))[:1]]))


def unlike(p, w, seen=None, fast=False):
    """The files at w (one of wheres) whose hash isn't the one p has for it: changed, gone, or added to a copy since. With
    fast (before each compile, while copy_open is False), a file whose NTFS id and change number are those it had when
    hashed (usn: recorded only for a copy no other account could write) isn't read again; any other file is."""
    fs = set(files(w)) | {f for f in p['sha'] if f == w or f.startswith(w + '/')}
    return sorted(f for f in fs if not (fast and f in p['sha'] and (u := usn(f)) and u == p['usn'].get(f))
                  and sha(f, seen) != p['sha'].get(f))


def pin(names=EXES + tuple(n for n in COPY if n != 'agy'), cl=True, fresh=True, s=None, want=None):
    """Record where each named program is (find), copying those of COPY and with cl the XDK's compiler and headers
    (copy_in), with every file's hash and NTFS change number (usn): all of it anew when the record can't be read and you
    OK (fresh), else only what's named, keeping the rest as it was. At first use that's each as found then; at your OK
    (pin_ok) it's want, {name: the set_sha the settings page showed}: if what's found or copied now isn't that, or a copy
    of SIGNERS isn't signed by its publisher, nothing changes (ValueError). Each of SETTINGS records the files in that
    program's machine-wide settings folder, by their hash (settings_sha). Returns the record; PATH is safe_path of it from
    then on."""
    with locked(PINS):   # (two fleet processes at first use: each sees what the other recorded)
        try:
            old = pins()
        except RuntimeError:   # can't be read: only an OK writes it anew
            if not fresh:
                raise
            old = blank()
        p = blank() if fresh else json.loads(json.dumps(old))
        os.makedirs(RUN, exist_ok=True)
        made, new, fh = [], [], {}   # what this found or copied now (the rest keeps its hashes), the copies it made, EXES' hashes
        try:
            for n in list(names) + (['cl'] if cl else []):
                base, fs = source(n, s) if n not in SETTING_OF else ('', [])
                if n in SETTING_OF:   # a settings folder's files, as the page showed them (policy): their hashes only
                    h = acls.settings_sha(SETTING_OF[n])[1]
                elif n == 'cl':
                    if not fs:
                        continue
                    p['xdk'], (p['cl'], h) = runner.xdk(s), copy_in('cl', s)
                    new.append(p['cl'])
                elif n in COPY and fs:
                    d, h = copy_in(n, s)
                    new.append(d)
                    p['exe'][n], p['src'][n] = d + '/' + fs[0], base + '/' + fs[0]
                else:   # where it's installed (or nowhere: then it stays missing until your OK finds it)
                    p['exe'][n] = p['src'][n] = base + '/' + fs[0] if fs else ''
                    fh[n] = sha(p['exe'][n]) if fs else ''
                    h = set_of([(fs[0], fh[n])]) if fs else ''
                if want is not None and h != want.get(n):
                    raise ValueError("%s changed since this page showed it: look at it again" % ('the XDK' if n == 'cl' else n))
                if n in COPY and fs and (why := unsigned(n, root(p['exe'][n]), fs)):   # (its copy: what would run)
                    raise ValueError("%s is %s, so the fleet won't run it" % (n, why))
                p['set'][n] = h or ''
                if n not in SETTING_OF:
                    made += new[-1:] if n == 'cl' or n in COPY and fs else [p['exe'][n]] if fs else []
        except BaseException:
            for d in new:
                shutil.rmtree(d, ignore_errors=True)
            raise
        live = [w for w in wheres(p) if w not in made]
        keep = lambda f: any(f == w or f.startswith(w + '/') for w in live)
        p['sha'], p['usn'] = {f: v for f, v in p['sha'].items() if keep(f)}, {f: v for f, v in p['usn'].items() if keep(f)}
        u = {f: usn(f) for w in made if not copy_open(w) for f in files(w)}   # (taken before the hashes: a change after either
        # shows; none for a copy another account could write: a handle it opened could write again unseen, usn)
        byexe = {p['exe'][k]: v for k, v in fh.items() if v}   # (one of EXES: the hash checked against want, not one read again)
        p['sha'].update({f: byexe.get(f) or sha(f) for w in made for f in files(w)})
        p['usn'].update(u)
        p['ok'] = p['ok'] or fresh or want is not None
        config.write(PINS, p)
        os.environ['PATH'] = safe_path(p)
        keep = {os.path.normcase(w) for q in (p, old) for w in wheres(q)}   # (the copies just replaced go next time: one may run now)
        for e in os.scandir(RUN):
            if os.path.normcase(e.path) not in keep:
                shutil.rmtree(e.path, ignore_errors=True)
        return p


def exe(name):
    """name's full path as recorded (pin): the program, or its copy, once its files (all of the copy's folder) have the
    hashes they had then; else it isn't run. Once you've OK'd the programs, one the record doesn't have (not found then, or
    never run before) isn't looked for again: changes() lists it, when it's there, for your next OK."""
    p = pins()
    if not p['ok'] and not p['exe'].get(name):   # first use, before your first OK: as found now
        try:
            p = pin([name], cl=False, fresh=False)
        except ValueError as e:   # (not signed by its publisher)
            raise RuntimeError(str(e)) from None
    path = p['exe'].get(name, '')
    if not path:
        raise RuntimeError(("%s isn't among the programs you OK'd (it wasn't there, or hadn't run yet, at your last OK), so the "
                            "fleet won't run it without your OK: if you installed it, press OK at the top of this PC's settings page"
                            if p['ok'] else '%s: not found on PATH') % name)
    if bad := unlike(p, root(path) if name in COPY else path):
        raise RuntimeError("%s (%s) changed since you OK'd it, so the fleet won't run it: if you updated it yourself, press "
                           "OK at the top of this PC's settings page" % (name, ', '.join(bad)))
    d = os.path.dirname(path)
    if name in COPY and (why := unsigned(name, d, os.listdir(d), p['sha'])):   # (a copy made before signers were checked, too)
        raise RuntimeError("%s (%s) is %s, so the fleet won't run it" % (name, path, why))
    if name in SETTINGS and (why := acls.policy(name)):
        raise RuntimeError(why)
    return path


def argv(cmd):
    """cmd with a program of EXES or COPY named by its checked full path (exe)."""
    return [exe(cmd[0]), *cmd[1:]] if cmd and cmd[0] in EXES + COPY else list(cmd)


def safe_path(p=None):
    """PATH for this and all it starts: the folders of the programs it runs (their copies' for COPY), then Windows' own."""
    if p is None:
        try:
            p = pins()
        except RuntimeError:
            p = {'exe': {}}
    git, sh = (p['exe'].get('git') or '').replace('/', '\\'), []
    for up in (os.path.dirname(git), os.path.dirname(os.path.dirname(git)), os.path.dirname(os.path.dirname(os.path.dirname(git)))):
        if git and os.path.isfile(up + '\\usr\\bin\\sh.exe'):   # Git's own sh, for its `!gh auth git-credential` sign-in
            sh = [up + '\\usr\\bin']
            break
    return os.pathsep.join(dict.fromkeys([os.path.dirname(e).replace('/', os.sep) for e in p['exe'].values() if e] + config.SYS_PATH + sh))


os.environ['PATH'] = safe_path()   # (as this loads, before it runs anything)


def tool_env():
    """nextbatch.py's environment: it runs git and gh by name, so they're checked first (exe), and PATH is safe_path."""
    exe('git'), exe('gh')
    return dict(os.environ, PATH=safe_path())


PS_MODULES = config.WINDIR + '\\System32\\WindowsPowerShell\\v1.0\\Modules'
os.environ['PSModulePath'] = PS_MODULES   # (as this loads: for every PowerShell anything it starts may start, too)


def ps_env(**kw):
    """PowerShell's environment: modules from Windows' own folder only (PowerShell adds Program Files', admins only, by
    itself). Otherwise a command such as Get-CimInstance loads its module from the first folder on PSModulePath that has
    one, your Documents' first: on a drive other than C:, a folder any account there may make."""
    return dict(os.environ, PSModulePath=PS_MODULES, **kw)


def compiler_changed(s=None):
    """'' when the copy of the XDK's compiler and headers that compiles run (copy_in 'cl') is as it was made, else why not
    to compile. It's made from the XDK in Settings at your OK, or at first use, or when Settings names another XDK. While no
    other account may write the copy, a file is read only if its NTFS change number moved since it was hashed (unlike fast).
    In the sandbox nothing of that copy runs: its compiler is the one in the volume, which containers only read."""
    if runner.boxed(s):
        return ''
    try:
        p, x = pins(), runner.xdk(s)
        if p['xdk'] != x or not p['cl']:
            if not os.path.isfile(x + '/bin/win32/cl.exe'):
                return 'the XDK folder in Settings has no bin/win32/cl.exe'
            p = pin([], cl=True, fresh=False, s=s)
    except RuntimeError as e:
        return str(e)
    bad = unlike(p, p['cl'], fast=not copy_open(p['cl']))
    return ("the copy of the XDK compiler the fleet runs (%s) changed since it was made: %s. If you didn't change it, find out "
            "who did; to copy it again, press OK at the top of this PC's settings page" % (
                p['cl'], ', '.join(f[len(p['cl']) + 1:] for f in bad))) if bad else ''


def changes(p, s=None):
    """[(path, why, name, set_sha)]: what the settings page lists of the programs (changed) and its OK takes (pin_ok). Each
    file of a copy whose hash isn't as it was made (set_sha None: the OK makes the copy again from what's installed, as it
    was when you OK'd it); each program whose installed files aren't what you OK'd (set_sha: what the OK takes), one
    that's there but not in the record (missing at your OK, or never run yet), or gone since, included; the XDK's
    compiler and headers likewise; and the files in Codex's and OpenCode's settings folders (policy) until you OK them."""
    out = []
    for n, w in [(n, root(e)) for n, e in p['exe'].items() if e and n in COPY] + ([('cl', p['cl'])] if p['cl'] else []):
        out += [(f, "(gone since you OK'd it)" if not os.path.exists(f) else "(added since you OK'd it)" if f not in p['sha']
                 else "(changed since you OK'd it)", n, None) for f in unlike(p, w, SEEN)]
    for n in (list(dict.fromkeys([*(n for n in p['exe'] if n not in COPY or n in copies(s)), *exes(s), *copies(s)]))
              + (['cl'] if p['cl'] and p['xdk'] == runner.xdk(s) else [])):
        base, fs = source(n, s)
        inst = n not in COPY and n != 'cl'   # (run where it's installed, as EXES)
        if not fs:
            if inst and p['exe'].get(n):
                out.append((p['exe'][n], "(gone since you OK'd it: the OK records it as missing)", n, ''))
            continue
        here = base if n == 'cl' else base + '/' + fs[0]
        if ((h := set_sha(base, fs, SEEN)) != p['set'].get(n)
                or inst and os.path.normcase(here) != os.path.normcase(p['exe'].get(n) or '')):   # (git.EXE from cmd, git.exe from Git Bash: one file)
            new, why = n != 'cl' and not p['exe'].get(n), unsigned(n, base, fs)   # (one not signed by its publisher: h '!', never OK'd)
            out.append((here, "(%s: %s, sha256 %s%s)" % (
                "installed, not OK'd yet" if new else "changed where it's installed since you OK'd it",
                why + ", so the OK won't take it" if why else 'the OK records it' if new else 'the OK takes it as it is now',
                h, ', signed by ' + SIGNERS[n] if n in SIGNERS and not why else ''), n, '!' if why else h))
    for n, k in ((n, k) for n, k in SETTINGS.items() if n in copies(s)):   # (one that can't be read isn't listed: it can't be OK'd as it is; policy says so)
        if find(n) and (h := acls.settings_sha(n, SEEN))[1] and h[1] != p['set'].get(k):
            out.append((acls.pdir(n)[0], "(%s's machine-wide settings, which it must obey over its others (%s): %s. %s isn't run until "
                                    "you OK them as they are. If neither you nor your admin wrote them, don't)" % (
                acls.NAMES[n], acls.OBEYS[n], ', '.join('%s, sha256 %s' % f for f in h[0]), acls.NAMES[n]), k, h[1]))
    return out


def pending():
    """The settings page's (program changes, managed settings changes), each as [(path, [why])]."""
    try:
        p = pins()
    except RuntimeError:
        return [(PINS, ["(can't be read: OK records the programs again)"])], []
    programs, settings = [], []
    for f, why, name, _ in changes(p):
        (settings if name in SETTING_OF else programs).append((f, [why]))
    return programs, settings


def changed():
    """All pending approvals."""
    programs, settings = pending()
    return programs + settings


def pin_ok(seen, s=None):
    """Your OK on the settings page, for the list it showed (seen, as acl_open gave it): each program in it recorded, or
    copied again, as the page showed it (pin's want), and nothing else; a record that can't be read, written anew. From
    then on a program the record doesn't have stays missing until an OK that lists it (exe)."""
    shown = {(x[0], w) for x in seen or [] for w in x[1]}
    try:
        p = pins()
    except RuntimeError:
        return pin([n for n in exes(s) + copies(s) if not unsigned(n, *source(n, s))], s=s) if (
            PINS, "(can't be read: OK records the programs again)") in shown else None
    want, cur = {}, changes(p, s)
    if {(f, w) for f, w in shown if w.startswith('(')} - {(f, why) for f, why, _, _ in cur}:
        raise ValueError('the list changed since this page showed it: look at it again')
    for f, why, n, h in cur:
        if (f, why) in shown and h != '!':   # (not signed by its publisher: listed, never taken)
            if h is None:
                want.setdefault(n, p['set'].get(n, ''))
            else:
                want[n] = h
    return pin([n for n in want if n != 'cl'], cl='cl' in want, fresh=False, s=s, want=want)
