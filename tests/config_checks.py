"""config.py's own checks, moved out of it. They swap its functions for stubs and point it at folders of their own, so they
run in a process of their own: tests/test_selftests.py starts this file.   python -I tests/config_checks.py"""
import ast, contextlib, csv, hashlib, hmac, io, json, os, re, secrets, shutil, subprocess, sys, tempfile, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import config as cfg
from lsc4fleet.core import acls, pinning, runner
from lsc4fleet.matching import litellm_proxies
from lsc4fleet.batches import tools_hold


BASE_PY = getattr(sys, '_base_executable', sys.executable)   # the self-tests' Python itself: a venv's python.exe is a
# launcher that, ended, ends all under it, so a test of ending a tree would pass with no tree ending done


def open_to_users(d):
    """d, with Users let change it: another account may. A folder the tests make is only theirs, and an admin's
    when they run as one: GitHub's runner runs them elevated, so its new folders belong to Administrators."""
    subprocess.run([cfg.WINDIR + '\\System32\\icacls.exe', d, '/grant', '*S-1-5-32-545:(OI)(CI)M', '/Q'], capture_output=True,
                   creationflags=cfg.NOWIN, check=True)
    return d


def selftest_find():
    """Started from Git Bash, git is still Git for Windows' cmd/git.exe (find)."""
    keep = cfg.FIND_PATH
    d = tempfile.mkdtemp().replace('\\', '/')
    try:
        for p in ('/Git/mingw64/bin', '/Git/cmd', '/Other/mingw64/bin'):
            os.makedirs(d + p)
            open(d + p + '/git.exe', 'w').close()
        for first, want in (('/Git/mingw64/bin', '/Git/cmd'), ('/Git/cmd', '/Git/cmd'), ('/Other/mingw64/bin', '/Other/mingw64/bin')):
            cfg.FIND_PATH = d + first
            assert os.path.normcase(pinning.find('git')) == os.path.normcase(d + want + '/git.exe'), (first, pinning.find('git'))
    finally:
        cfg.FIND_PATH = keep
        shutil.rmtree(d, ignore_errors=True)


def selftest_moved():
    """A settings.json saved with the repos' old names reads as LSC4Team's; any other repo stays as it was."""
    import tempfile
    keep, cfg.SETTINGS_FILE = cfg.SETTINGS_FILE, tempfile.mkdtemp() + '/settings.json'
    try:
        cfg.write(cfg.SETTINGS_FILE, {'cpp_repo': 'SuperSloppers/large-steal-car-4-cpp', 'rust_repo': 'supersloppers/large-steal-car-4'})
        assert (cfg.load()['cpp_repo'], cfg.load()['rust_repo']) == ('LSC4Team/large-steal-car-4-cpp', 'LSC4Team/large-steal-car-4')
        cfg.write(cfg.SETTINGS_FILE, {'cpp_repo': 'someone/fork-cpp'})
        assert cfg.load()['cpp_repo'] == 'someone/fork-cpp' and cfg.load()['rust_repo'] == 'LSC4Team/large-steal-car-4'
    finally:
        cfg.SETTINGS_FILE = keep


def selftest_r10():
    """Round 10: programs by checked full path, never from the working folder; a compile's whole process tree ends at its
    limit; folders above a guarded one and its owner count; a place on this PC is found in any spelling."""
    import tempfile
    assert os.environ['NoDefaultCurrentDirectoryInExePath'] == '1'
    env = {k: v for k, v in os.environ.items() if k.lower() != 'nodefaultcurrentdirectoryinexepath'}   # (Git Bash sets it too)
    r = subprocess.run([sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, %r); import config, os; '
                        'print(os.environ.get("NoDefaultCurrentDirectoryInExePath"))' % (cfg.HERE + '/scripts')],
                       env=env, cwd=tempfile.gettempdir(), capture_output=True, text=True)
    assert r.stdout.strip() == '1', r.stderr[-300:]   # importing config sets it, whatever started the app
    d, cwd, kp = tempfile.mkdtemp(), os.getcwd(), cfg.FIND_PATH
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in pinning.changes(pinning.pins()) if n in ns]   # (what the page lists of these: not this PC's own programs)
    shutil.copyfile(sys.executable, d + '/lsc4probe.exe')
    os.chdir(d)
    try:   # the review's case: a program in the working folder, not on PATH, is never found
        assert shutil.which('lsc4probe') is None and pinning.find('lsc4probe') == ''
        try:
            pinning.exe('lsc4probe'); assert False
        except RuntimeError as e:
            assert 'not found on PATH' in str(e)
        cfg.FIND_PATH = d + os.pathsep + kp
        p = pinning.exe('lsc4probe')   # found on PATH: recorded with its hash at first use
        assert os.path.normcase(p) == os.path.normcase(d.replace('\\', '/') + '/lsc4probe.exe') and pinning.argv(['lsc4probe', 'x']) == ['lsc4probe', 'x']
        open(d + '/lsc4probe.exe', 'ab').write(b'changed')   # someone changed it: not run, and the settings page lists it
        try:
            pinning.exe('lsc4probe'); assert False
        except RuntimeError as e:
            assert "changed since you OK'd it" in str(e)
        new = "(changed where it's installed since you OK'd it: the OK takes it as it is now, sha256 %s)"
        assert mine('lsc4probe') == [(p, [new % pinning.set_of([(os.path.basename(p), pinning.sha(p))])])], pinning.changed()
        pinning.pin_ok(mine('lsc4probe'))   # the settings page's OK: as it is now
        assert pinning.exe('lsc4probe') == p and mine('lsc4probe') == []
        open(d + '/lsc4probe.exe', 'ab').write(b'again')
        assert (p, [new % pinning.set_of([(os.path.basename(p), pinning.sha(p))])]) in acls.acl_open()   # what the settings page lists, with its OK
        pinning.pin_ok(mine('lsc4probe'))
        try:   # the review's missing-at-the-OK case: after an OK, a program the record doesn't have isn't looked for
            pinning.exe('git'); assert False
        except RuntimeError as e:
            assert "isn't among the programs you OK'd" in str(e) and 'git' not in pinning.pins()['exe'], e
        assert [w for _, w, n, h in pinning.changes(pinning.pins()) if n == 'git'] == ["(installed, not OK'd yet: the OK records it, sha256 %s)" % pinning.set_sha(*pinning.source('git'))]
        pinning.pin_ok(mine('git'))   # listed: the OK records it
        q = pinning.pins(); q['exe']['git'] = q['exe']['git'][:-3] + 'EXE'   # found as git.EXE from cmd, git.exe from Git Bash: one file, not a change
        assert [w for _, w, n, _ in pinning.changes(q) if n == 'git'] == [], pinning.changes(q)
        assert pinning.argv(['git', '-C', 'x'])[0] == pinning.exe('git') and os.path.isabs(pinning.exe('git'))
    finally:
        os.chdir(cwd); cfg.FIND_PATH = kp; shutil.rmtree(d)
    # the review's timeout case: past the limit the whole tree goes (cl.exe under match.py), not only the first process
    d = tempfile.mkdtemp().replace('\\', '/')
    t = time.time()
    r = runner.run_tree([BASE_PY, '-c', 'import subprocess, sys; subprocess.run([sys.executable, "-c", "import os, time; '
                  'open(%r, \'w\').write(str(os.getpid())); time.sleep(60)"])' % (d + '/pid')], 3)
    pid = int(open(d + '/pid').read())
    import ctypes
    h = ctypes.WinDLL('kernel32').OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    code = ctypes.c_ulong()
    alive = h and ctypes.WinDLL('kernel32').GetExitCodeProcess(h, ctypes.byref(code)) and code.value == 259   # STILL_ACTIVE
    assert time.time() - t < 30 and r.returncode and 'stopped after 3 s' in r.stderr and not alive, (r.returncode, r.stderr, alive)
    assert runner.run_tree([sys.executable, '-c', 'print("ok")'], 30).stdout == 'ok\n'
    shutil.rmtree(d, ignore_errors=True)
    # the review's case: this PC's places in committed text, however spelled; another PC's (the game's own) aren't
    home = os.path.expanduser('~')
    for t in (home, home.upper().replace('\\', '/'), home.replace('\\', '\\\\'), 'D:\\Users\\%s\\x' % os.path.basename(home), cfg.HERE + '/state',
              tempfile.gettempdir() + '\\lsc4-try-1\\a.cpp'):
        assert cfg.local('const char *s = "%s";' % t), t
    for t in ('X:\\rage\\gta\\a.cpp', 'C:\\Users\\%sx\\a' % os.path.basename(home), 'common:/data/x', 'int f() { return 1; }'):
        assert not cfg.local(t), t
    # the review's parent-folder case: each folder above a guarded one is read too, and an owner that isn't you counts
    if os.name == 'nt':
        f = tempfile.mkdtemp().replace('\\', '/') + '/x.txt'
        open(f, 'w').close()
        ko = acls.other
        acls.other = lambda *a: True   # every account untrusted: every folder up to the drive's root shows
        try:
            o = dict(acls.acl_open([f]))
        finally:
            acls.other = ko
        up = [os.path.dirname(f)]
        while os.path.dirname(up[-1].rstrip('/')) != up[-1].rstrip('/'):
            up.append(os.path.dirname(up[-1].rstrip('/')).replace('\\', '/'))
        assert all(u in o for u in [f] + up), (sorted(o), up)
        assert any(w.endswith(' (owner)') for w in o[f])
        subprocess.run([cfg.WINDIR + '\\System32\\icacls.exe', os.path.dirname(f), '/inheritance:r', '/grant', '*%s:(OI)(CI)F' % acls.my_sid(),
                        '/T', '/Q'], capture_output=True, creationflags=cfg.NOWIN)   # (the temp folder may be open to others: Codex's sandbox opens it to its own accounts)
        assert [x for x in acls.acl_open([f]) if x[0] in (f, os.path.dirname(f))] == []   # (a file of yours in a folder of yours: neither shows; the
        # folders above are this PC's: Codex's sandbox opens the temp folder to its own accounts, which acl_open rightly shows)
        shutil.rmtree(os.path.dirname(f))


def selftest_r11():
    """Round 11: a PATH folder another account may swap never supplies what runs; uv and the AI apps, and the XDK's
    compiler and headers, run from copies with nothing beside them; the record of them fails closed; a compile's tree
    ends even when taskkill can't run; the self-tests leave nothing in the temp folder."""
    import socket, threading
    kp, ke = cfg.FIND_PATH, pinning.exe
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in pinning.changes(pinning.pins()) if n in ns]
    # the review's PATH case: whatever started it, once config loads a program named without a folder comes only from
    # Windows' folders and those of the programs OK'd: never a folder put first on PATH (Downloads\OpenSSH-Win64 here)
    host = cfg.WINDIR + '\\System32\\hostname.exe'   # (a program that runs from any folder, and says this PC's name)
    fake = tempfile.mkdtemp()
    shutil.copyfile(host, fake + '/git.exe')   # a "git" that prints this PC's name
    env = {k: v for k, v in os.environ.items() if k not in ('LSC4_FIND_PATH', 'PATH')}
    env['PATH'] = fake + os.pathsep + cfg.FIND_PATH
    r = subprocess.run([sys.executable, '-I', '-c', 'import sys; sys.path.insert(0, %r); import config, os, subprocess\n'
                        'print(%r in os.environ["PATH"], os.environ["LSC4_FIND_PATH"].split(os.pathsep)[0] == %r)\n'
                        'try:\n print(subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip())\n'
                        'except FileNotFoundError:\n print("no git")' % (cfg.HERE + '/scripts', fake, fake)], env=env,
                       cwd=tempfile.gettempdir(),
                       capture_output=True, text=True)
    assert r.stdout.split('\n')[0] == 'False True' and socket.gethostname() not in r.stdout, (r.stdout, r.stderr[-300:])
    # start.cmd: Windows' folders only, before it runs anything by name; your PATH kept apart for config.py
    lines = [l.strip() for l in open(cfg.HERE + '/start.cmd', encoding='utf-8').read().splitlines() if l.strip() and not l.strip().startswith('rem ')]
    at = next(i for i, l in enumerate(lines) if l.startswith('set "PATH=%SystemRoot%\\System32;'))
    assert all(re.fullmatch(r'@echo off|cd /d "%~dp0"|set NoDefaultCurrentDirectoryInExePath=1|if not defined LSC4_FIND_PATH set "LSC4_FIND_PATH=%PATH%"', l)
               for l in lines[:at]), lines[:at]
    assert not [l for l in lines[at:] if re.match(r'\(?\s*(py|python|gh|git|where|uv)\b', l)], lines
    # the review's DLL case: uv (each of COPY) runs from a copy of its own, made at first use or OK: a DLL put beside it
    # where it's installed isn't there, and a file added to the copy, or a change in it, stops it
    os.remove(pinning.PINS)   # (before any OK: first use)
    src = tempfile.mkdtemp().replace('\\', '/')
    for f in ('claude.exe', 'claude-helper.exe', 'claudex.exe'):
        shutil.copyfile(host, src + '/' + f)
    open(src + '/userenv.dll', 'wb').write(b'MZ planted')
    cfg.FIND_PATH = src + os.pathsep + kp
    try:
        p = pinning.exe('claude')
        assert p.startswith(pinning.RUN + '/claude-') and sorted(f.lower() for f in os.listdir(os.path.dirname(p))) == ['claude-helper.exe', 'claude.exe'], p
        assert subprocess.run([p], capture_output=True, text=True).stdout.strip() == socket.gethostname()   # it runs from there
        assert os.path.dirname(p).replace('/', '\\') in os.environ['PATH'].split(os.pathsep) and src.replace('/', '\\') not in os.environ['PATH']
        # two fleet processes at first use (before any OK): each sees what the other recorded (locked)
        for n in ('lsc4a', 'lsc4b'):
            shutil.copyfile(sys.executable, src + '/%s.exe' % n)
        ts = [threading.Thread(target=pinning.exe, args=(n,)) for n in ('lsc4a', 'lsc4b')]
        [t.start() for t in ts]; [t.join() for t in ts]
        assert {'lsc4a', 'lsc4b', 'claude'} <= set(pinning.pins()['exe']), pinning.pins()['exe']
        assert pinning.exe('lsc4a').lower().endswith('lsc4a.exe') and pinning.exe('lsc4b').lower().endswith('lsc4b.exe')   # each kept the other's hash too
        open(src + '/claude.exe', 'ab').write(b'new')   # an update where it's installed: the copy runs till your OK
        assert pinning.exe('claude') == p
        open(os.path.dirname(p) + '/userenv.dll', 'wb').write(b'MZ planted')
        try:
            pinning.exe('claude'); assert False
        except RuntimeError as e:
            assert "changed since you OK'd it" in str(e) and 'userenv.dll' in str(e)
        assert (os.path.dirname(p) + '/userenv.dll', ["(added since you OK'd it)"]) in pinning.changed()
        p2 = pinning.pin_ok(mine('claude'))['exe']['claude']   # the OK: a new copy, of the uv installed now
        assert p2 != p and pinning.exe('claude') == p2 and open(p2, 'rb').read().endswith(b'new') and mine('claude') == []
        os.remove(os.path.dirname(p2) + '/claude-helper.exe')   # a file gone from a copy counts too
        try:
            pinning.exe('claude'); assert False
        except RuntimeError as e:
            assert 'claude-helper.exe' in str(e)
        assert mine('claude') == [(os.path.dirname(p2) + '/claude-helper.exe', ["(gone since you OK'd it)"])], mine('claude')
        pinning.pin_ok(mine('claude'))
        assert not os.path.exists(os.path.dirname(p)) and os.path.exists(os.path.dirname(p2))   # (the one before last: gone)
        assert pinning.exe('lsc4a').lower().endswith('lsc4a.exe')   # (recorded before the OK: kept)
    finally:
        cfg.FIND_PATH = kp
    # the review's XDK case: compiles run a copy of the compiler (its files only: a DLL beside cl.exe in the XDK isn't
    # copied) and headers, checked right before each compile; its manifest asks to run as invoker (match.py changes nothing)
    x = tempfile.mkdtemp().replace('\\', '/')
    os.makedirs(x + '/bin/win32/1033'); os.makedirs(x + '/include/xbox/sub')
    for f in ('cl.exe', 'c1xx.dll', 'c2.dll', 'VERSION.dll', '1033/clui.dll'):
        open(x + '/bin/win32/' + f, 'wb').write(b'MZ ' + f.encode())
    open(x + '/bin/win32/cl.exe.manifest', 'wb').write(b'<assembly>\r\n</assembly>\r\n')
    open(x + '/include/xbox/xtl.h', 'w').write('int x;'); open(x + '/include/xbox/sub/a.h', 'w').write('int a;')
    s = {'xdk': x, 'image': 'C:/img.bin'}
    assert pinning.compiler_changed(s) == ''   # first use: copied now
    c = pinning.pins()['cl']
    assert c.startswith(pinning.RUN + '/xdk-') and pinning.pins()['xdk'] == x
    assert sorted(pinning.files(c)) == sorted(c + f for f in ('/bin/win32/cl.exe', '/bin/win32/c1xx.dll', '/bin/win32/c2.dll', '/bin/win32/1033/clui.dll',
                                                      '/bin/win32/cl.exe.manifest', '/include/xbox/xtl.h', '/include/xbox/sub/a.h'))
    assert b'level="asInvoker"' in open(c + '/bin/win32/cl.exe.manifest', 'rb').read() and b'\r\n </trustInfo>\r\n</assembly>' in open(c + '/bin/win32/cl.exe.manifest', 'rb').read()
    ce = runner.compile_env(s)
    assert (ce.get('LSC4_CL', ce['XBOX_CL']), ce['INCLUDE'], ce['PATH']) == (c + '/bin/win32/cl.exe', c + '/include/xbox', pinning.safe_path())
    ce2 = runner.compile_env(s)   # each run's compiles get a temp folder of their own, in state/cltmp
    assert ce['TMP'] == ce['TEMP'] != ce2['TMP'] and os.path.isdir(ce2['TMP']) and os.path.dirname(ce2['TMP']) == os.path.dirname(pinning.RUN) + '/cltmp'
    assert runner.image(s) == ce['GTA4_IMAGE'] == 'C:/img.bin'
    kr, made = runner.run_tree, []   # match() takes its run's temp folder away when the run ends
    try:
        runner.run_tree = lambda argv, secs, **kw: (made.append(kw['env']['TMP'])
                                                    or subprocess.CompletedProcess(argv, 0, '', ''))
        runner.match(x, ['a.cpp'], 5, s=s)
    finally:
        runner.run_tree = kr
    assert made and not os.path.exists(made[0]), made
    top, day = os.path.dirname(ce2['TMP']), time.time() - 2 * 86400   # left over a day: swept by one call an hour
    old = [tempfile.mkdtemp(dir=top) for _ in range(2)]
    os.utime(old[0], (day, day)); runner.SWEPT[0] = 0.0
    runner.compile_env(s)
    os.utime(old[1], (day, day))
    runner.compile_env(s)
    assert not os.path.exists(old[0]) and os.path.isdir(old[1]), old   # (the second, within the hour, didn't scan)
    kpath, called = os.environ['PATH'], []   # match.py and nextbatch.py get the safe PATH whatever this process has; git and gh are checked first
    try:
        os.environ['PATH'], pinning.exe = 'C:\\elsewhere', lambda n: called.append(n)
        assert runner.compile_env(s)['PATH'] == pinning.safe_path() == pinning.tool_env()['PATH'] and called == ['git', 'gh'], called
    finally:
        os.environ['PATH'], pinning.exe = kpath, ke
    open(c + '/bin/win32/VERSION.dll', 'wb').write(b'MZ')   # added to the copy, or a file of it changed: no compile
    assert 'VERSION.dll' in pinning.compiler_changed(s) and 'changed since it was made' in pinning.compiler_changed(s)
    os.remove(c + '/bin/win32/VERSION.dll'); open(c + '/include/xbox/sub/a.h', 'a').write(' ')
    assert 'include/xbox/sub/a.h' in pinning.compiler_changed(s)
    x2 = tempfile.mkdtemp().replace('\\', '/') + '/XDK'
    shutil.copytree(x, x2)   # Settings names another XDK: a copy of that one
    assert pinning.compiler_changed(dict(s, xdk=x2)) == '' and pinning.pins()['xdk'] == x2 and pinning.pins()['cl'] != c
    assert pinning.compiler_changed({'xdk': x + '/nope', 'image': ''}) == 'the XDK folder in Settings has no bin/win32/cl.exe'
    # the review's fail-open case: a record that can't be read stops what asks, until the OK writes it anew
    open(pinning.PINS, 'w').write('{"exe": [1')
    try:
        pinning.exe('git'); assert False
    except RuntimeError as e:
        assert "can't be read" in str(e)
    assert "can't be read" in pinning.compiler_changed(s) and pinning.changed() == [(pinning.PINS, ["(can't be read: OK records the programs again)"])]
    assert pinning.safe_path() == os.pathsep.join(cfg.SYS_PATH)
    try:
        pinning.pin(('git',), cl=False, fresh=False); assert False
    except RuntimeError as e:
        assert "can't be read" in str(e)
    pinning.pin(('git',), cl=False)   # the OK
    assert os.path.isabs(pinning.exe('git'))
    os.remove(pinning.PINS)   # no record yet: first use
    assert os.path.isabs(pinning.exe('git'))
    # two writers at once: each through a temp file of its own, so the file is always whole, and none is left
    w = tempfile.mkdtemp() + '/w.json'
    errs = []
    def writes(n):
        for i in range(60):
            try:
                cfg.write(w, {'n': n, 'i': i, 'pad': 'x' * 5000})
            except OSError as e:
                errs.append(e)
    ts = [threading.Thread(target=writes, args=(n,)) for n in range(3)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert not errs and json.load(open(w))['i'] == 59 and os.listdir(os.path.dirname(w)) == ['w.json'], (errs[:2], os.listdir(os.path.dirname(w)))
    # the review's taskkill case: when it can't run (changed since you OK'd it), the compile's tree still ends (its job);
    # and with no job (Windows wouldn't make one), taskkill ends it
    import ctypes
    kj = runner.job_of
    for broken in ('taskkill', 'job'):
        d = tempfile.mkdtemp().replace('\\', '/')
        if broken == 'taskkill':
            pinning.exe = lambda n: (_ for _ in ()).throw(RuntimeError("taskkill changed since you OK'd it"))
        else:
            runner.job_of = lambda p: None
        try:
            t = time.time()
            r = runner.run_tree([BASE_PY, '-c', 'import subprocess, sys; subprocess.run([sys.executable, "-c", "import os, time; '
                          'open(%r, \'w\').write(str(os.getpid())); time.sleep(60)"])' % (d + '/pid')], 3)
        finally:
            pinning.exe, runner.job_of = ke, kj
        h = ctypes.WinDLL('kernel32').OpenProcess(0x1000, False, int(open(d + '/pid').read()))
        code = ctypes.c_ulong()
        alive = h and ctypes.WinDLL('kernel32').GetExitCodeProcess(h, ctypes.byref(code)) and code.value == 259
        assert time.time() - t < 30 and 'stopped after 3 s' in r.stderr and not alive, (broken, r.stderr, alive)
    # the self-tests' own temp folders: all in one (scratch), gone after, git's read-only files too
    kp = pinning.PINS
    with cfg.scratch() as d:
        assert tempfile.gettempdir() == d and os.environ['TMP'] == d and tempfile.mkdtemp().startswith(d) and pinning.PINS == d + '/pins.json'
        assert pinning.RUN.startswith(d.replace('\\', '/'))
        open(d + '/ro', 'w').close(); os.chmod(d + '/ro', 0o400)
    assert not os.path.exists(d) and tempfile.gettempdir() != d and os.environ['TMP'] != d and pinning.PINS == kp


def selftest_r12():
    """Round 12: Codex's machine-wide settings folder must be an admin's; the OK takes only what the page listed, with its
    hashes; a program not in the record after an OK stays missing until one lists it; a compile reads again only the
    files whose NTFS change number moved."""
    kp, kc, ks, ku = cfg.FIND_PATH, acls.CODEX_POLICY, pinning.sha, pinning.usn
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in pinning.changes(pinning.pins()) if n in ns]
    host = cfg.WINDIR + '\\System32\\hostname.exe'
    if os.path.exists(pinning.PINS):
        os.remove(pinning.PINS)   # (before any OK: first use)
    src = tempfile.mkdtemp().replace('\\', '/')
    cfg.FIND_PATH = src + os.pathsep + kp
    try:
        # the review's Codex case: its settings folder not there, where Users may make it, counts as open; Codex runs
        # only once it's there and an admin's (as Windows' own folder is)
        pd = os.environ.get('ProgramData', 'C:/ProgramData').replace('\\', '/')
        assert acls.acl_open([pd + '/no-such/deeper/x.toml']) == [(pd + '/no-such', ["Users (may make it: it isn't there)"])]
        assert acls.acl_open([os.path.expanduser('~').replace('\\', '/') + '/no-such/x']) == []   # (only you may make it there)
        acls.CODEX_POLICY = pd + '/no-such/Codex'
        assert "isn't there" in acls.policy('codex') and acls.policy('codex').endswith('\n' + acls.FIX)
        shutil.copyfile(host, src + '/codex.exe')
        try:
            pinning.exe('codex'); assert False
        except RuntimeError as e:
            assert "Codex isn't run here" in str(e)
        acls.CODEX_POLICY = open_to_users(tempfile.mkdtemp().replace('\\', '/'))   # one another account may change: open too
        assert 'may be changed by' in acls.policy('codex'), acls.policy('codex')
        acls.CODEX_POLICY = cfg.WINDIR.replace('\\', '/') + '/System32/drivers/etc'   # an admin's, with an admin's folder above it, and
        assert 'holds settings it must obey (hosts, sha256 ' in acls.policy('codex')   # files in it: once OK'd, Codex runs
        pinning.pin_ok(mine(pinning.SETTINGS['codex']))
        assert acls.policy('codex') == '' and pinning.exe('codex').startswith(pinning.RUN + '/codex-')
        assert acls.CODEX_POLICY + '/requirements.toml' in acls.guarded()   # (and its settings file, once there, is checked as the rest)
        acls.CODEX_POLICY = kc
        os.remove(pinning.PINS)   # (first use again, for what follows)
        # the review's PowerShell case: modules from Windows' own folders only (never your Documents', which any account
        # may make on F:), and Get-CimInstance still works so
        ps = cfg.WINDIR + '\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'
        r = subprocess.run([ps, '-NoProfile', '-NonInteractive', '-Command', '$env:PSModulePath; (Get-Command Get-CimInstance).Module.Path; '
                            '(Get-CimInstance Win32_OperatingSystem).Caption'], env=pinning.ps_env(), capture_output=True, text=True, timeout=60)
        mp, mod, cap = r.stdout.strip().split('\n')[:3]
        pf = os.environ.get('ProgramFiles', 'C:\\Program Files').lower()
        assert os.environ['PSModulePath'] == pinning.PS_MODULES and all(m.lower().startswith((cfg.WINDIR.lower(), pf)) for m in mp.split(';') if m), mp
        assert 'Documents' not in r.stdout and (mod.lower().startswith(cfg.WINDIR.lower()) or 'gac' in mod.lower()) and 'Windows' in cap, r.stdout
        # the review's swapped-uv case: the page lists a program changed where it's installed, with its hash; the OK
        # copies only what it listed, and only as it showed it
        shutil.copyfile(host, src + '/claude.exe'); shutil.copyfile(host, src + '/opencode.exe')
        u1, o1 = pinning.exe('claude'), pinning.exe('opencode')
        assert mine('claude', 'opencode') == []
        st, b = os.stat(src + '/claude.exe'), open(src + '/claude.exe', 'rb').read()   # (the page's cache: same size and times, a new
        open(src + '/claude.exe', 'r+b').write(b'X' + b[1:]); os.utime(src + '/claude.exe', ns=(st.st_atime_ns, st.st_mtime_ns))   # change number)
        assert len(mine('claude')) == 1 and 'sha256 %s' % pinning.set_sha(*pinning.source('claude')) in mine('claude')[0][1][0], mine('claude')
        open(src + '/claude.exe', 'wb').write(b)
        open(src + '/claude.exe', 'ab').write(b'swapped'); open(src + '/opencode.exe', 'ab').write(b'swapped')
        seen = mine('claude')
        assert len(seen) == 1 and seen[0][1] == ["(changed where it's installed since you OK'd it: the OK takes it as it is now, "
                                                 "sha256 %s, signed by Anthropic, PBC)" % pinning.set_sha(*pinning.source('claude'))], seen
        open(src + '/claude.exe', 'ab').write(b'again')   # changed again after the page showed it: the OK takes nothing
        run, was = sorted(os.listdir(pinning.RUN)), pinning.pins()
        try:
            pinning.pin_ok(seen); assert False
        except ValueError as e:
            assert 'the list changed since this page showed it' in str(e)
        try:   # (and changed between the OK's look and its copy: the copy's hash isn't the one shown)
            pinning.pin(['claude'], cl=False, fresh=False, want={'claude': seen[0][1][0][-65:-1]}); assert False
        except ValueError as e:
            assert 'claude changed since this page showed it' in str(e)
        assert sorted(os.listdir(pinning.RUN)) == run and pinning.pins() == was and pinning.exe('claude') == u1   # no copy left, the one OK'd still runs
        p = pinning.pin_ok(mine('claude'))   # shown again, OK'd: uv, as shown, and nothing else
        assert p['exe']['claude'] != u1 and open(p['exe']['claude'], 'rb').read().endswith(b'swappedagain') and pinning.exe('opencode') == o1
        assert mine('claude') == [] and len(mine('opencode')) == 1 and p['set']['opencode'] == was['set']['opencode']
        pinning.pin_ok(mine('opencode'))
        # the review's missing-at-the-OK case: one not found then stays missing, even once installed, until an OK lists it
        os.remove(pinning.PINS)
        try:
            pinning.exe('lsc4z'); assert False
        except RuntimeError as e:
            assert 'not found on PATH' in str(e)
        assert pinning.pins()['exe']['lsc4z'] == ''
        pinning.pin_ok([])   # an OK (of folders only, say)
        shutil.copyfile(host, src + '/lsc4z.exe')
        try:
            pinning.exe('lsc4z'); assert False
        except RuntimeError as e:
            assert "isn't among the programs you OK'd" in str(e)
        assert [w for _, w, n, _ in pinning.changes(pinning.pins()) if n == 'lsc4z'] == ["(installed, not OK'd yet: the OK records it, sha256 %s)" % pinning.set_sha(*pinning.source('lsc4z'))]
        pinning.pin_ok(mine('lsc4z'))
        assert pinning.exe('lsc4z').lower().endswith('/lsc4z.exe')
        # start.cmd: gh missing or changed since your OK still opens the settings page (its OK is the fix); not installed stops
        ke, out = pinning.exe, []
        for why, code in (("gh isn't among the programs you OK'd (it wasn't there...", 2), ("gh (gh.exe) changed since you OK'd it", 2), ('gh: not found on PATH', 1)):
            pinning.exe = lambda n, why=why: (_ for _ in ()).throw(RuntimeError(why))
            try:
                assert cfg.gh_login() == code, why
            finally:
                pinning.exe = ke
        assert 'if errorlevel 2 (pause) else if errorlevel 1 (pause & exit /b 1)' in open(cfg.HERE + '/start.cmd', encoding='utf-8').read().splitlines()
        # the speed case: before each compile a copy's file is read again only if its NTFS change number moved; a write
        # with its size and times put back is caught all the same, and with no number (no journal) every file is read
        x = tempfile.mkdtemp().replace('\\', '/')
        os.makedirs(x + '/bin/win32'); os.makedirs(x + '/include/xbox')
        for f in ('bin/win32/cl.exe', 'bin/win32/c1xx.dll', 'include/xbox/xtl.h', 'include/xbox/a.h'):
            open(x + '/' + f, 'wb').write(b'MZ ' + f.encode())
        s = {'xdk': x, 'image': ''}
        assert pinning.compiler_changed(s) == ''
        c, n = pinning.pins()['cl'], []
        pinning.sha = lambda f, seen=None: n.append(f) or ks(f, seen)
        assert pinning.compiler_changed(s) == '' and n == [], n   # as made: nothing read
        f = c + '/include/xbox/a.h'
        st = os.stat(f)
        with open(f, 'r+b') as h:
            h.write(b'XX')
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))   # same size, times put back
        assert (os.stat(f).st_size, os.stat(f).st_mtime_ns) == (st.st_size, st.st_mtime_ns)
        assert 'include/xbox/a.h' in pinning.compiler_changed(s) and n == [f], n
        pinning.usn, n[:] = (lambda f: ''), []
        assert 'include/xbox/a.h' in pinning.compiler_changed(s) and sorted(n) == sorted(pinning.files(c)), n
        pinning.sha, pinning.usn = ks, ku
        # and the XDK's compiler and headers: a copy changed, and the XDK changed where it's installed, both listed; the
        # OK copies the XDK as the page showed it
        seen = [(g, [w]) for g, w, m, _ in pinning.changes(pinning.pins(), s) if m == 'cl']
        assert seen == [(f, ["(changed since you OK'd it)"])], seen
        open(x + '/include/xbox/xtl.h', 'ab').write(b' ')
        seen = [(g, [w]) for g, w, m, _ in pinning.changes(pinning.pins(), s) if m == 'cl']
        assert seen[1:] == [(x, ["(changed where it's installed since you OK'd it: the OK takes it as it is now, sha256 %s)" % pinning.set_sha(*pinning.source('cl', s))])], seen
        pinning.pin_ok(seen, s)
        assert pinning.compiler_changed(s) == '' and pinning.pins()['cl'] != c and open(pinning.pins()['cl'] + '/include/xbox/xtl.h', 'rb').read().endswith(b' ')
    finally:
        cfg.FIND_PATH, acls.CODEX_POLICY, pinning.sha, pinning.usn = kp, kc, ks, ku


def selftest_r13():
    """Review 10's cases: signers, Codex's settings file, the admin step, and the NTFS number only for closed copies."""
    import tempfile
    kp, kc, kc2, ks, ku, kw, ko, kn = cfg.FIND_PATH, acls.CODEX_POLICY, acls.OPENCODE_POLICY, pinning.sha, pinning.usn, acls.who_may, pinning.copy_open, pinning.unsigned
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in pinning.changes(pinning.pins()) if n in ns]
    host = cfg.WINDIR + '\\System32\\hostname.exe'
    if os.path.exists(pinning.PINS):
        os.remove(pinning.PINS)   # (before any OK: first use)
    src = tempfile.mkdtemp().replace('\\', '/')
    cfg.FIND_PATH = src + os.pathsep + kp
    try:
        # the review's swap case: claude, codex and opencode are run only as signed by their publishers (Windows checks
        # the signature, as Get-AuthenticodeSignature does); a copy of Windows' own program, or one changed, isn't
        b = bytearray(open(host, 'rb').read()); b[0x400] ^= 1
        open(src + '/x.exe', 'wb').write(b); shutil.copyfile(host, src + '/h.exe')
        assert pinning.signers([src + '/h.exe', src + '/x.exe']) == {src + '/h.exe': 'Microsoft Windows', src + '/x.exe': ''}
        kr = subprocess.run
        subprocess.run = lambda *a, **k: (_ for _ in ()).throw(AssertionError('checked again'))
        try:   # (each file checked once, by its hash)
            assert pinning.signers([src + '/h.exe']) == {src + '/h.exe': 'Microsoft Windows'}
        finally:
            subprocess.run = kr
        py = getattr(sys, '_base_executable', sys.executable)   # one signed inside the file (Python's, where python.org's):
        if pinning.signers([py])[py]:   # changed, it's no longer Valid (HashMismatch), so it counts as unsigned
            b = bytearray(open(py, 'rb').read()); b[0x400] ^= 1
            open(src + '/p.exe', 'wb').write(b)
            assert pinning.signers([src + '/p.exe'])[src + '/p.exe'] == ''
        for n, signer in pinning.SIGNERS.items():   # and the real ones on this PC: each as its publisher signs it
            if (f := pinning.find(n)) and f.lower().endswith('.exe'):   # (npm's opencode.cmd is a script: unsigned, refused, not checked here)
                assert pinning.signers([f])[f] == signer, (f, pinning.signers([f]))
        assert pinning.unsigned('claude', src, ['h.exe', 'x.exe', 'h.dll']) == (
            'not signed by Anthropic, PBC (h.exe: signed by Microsoft Windows, x.exe: no signature Windows accepts)')
        assert pinning.unsigned('git', src, ['x.exe']) == ''   # (Git's and gh's aren't checked: see SIGNERS)
        shutil.copyfile(host, src + '/opencode.exe')
        try:
            pinning.exe('opencode'); assert False   # at first use: not copied, not recorded, not run
        except RuntimeError as e:
            assert "opencode is not signed by Anomaly Innovations" in str(e) and "signed by Microsoft Windows" in str(e), e
        assert not os.path.exists(pinning.PINS) or not pinning.pins()['exe'].get('opencode')
        assert not [f for f in os.listdir(pinning.RUN) if f.startswith('opencode-')]
        new = [w for _, w, n, h in pinning.changes(pinning.pins()) if n == 'opencode' and h == '!']   # the page lists it, and its OK won't take it
        assert new == ["(installed, not OK'd yet: not signed by Anomaly Innovations, Inc https://anoma.ly/ (opencode.EXE: signed by "
                       "Microsoft Windows), so the OK won't take it, sha256 %s)" % pinning.set_sha(*pinning.source('opencode'))], new
        pinning.pin_ok(mine('opencode'))
        assert pinning.pins()['ok'] and not pinning.pins()['exe'].get('opencode')
        try:
            pinning.exe('opencode'); assert False
        except RuntimeError as e:
            assert "isn't among the programs you OK'd" in str(e)
        try:   # and its OK, were it sent anyway
            pinning.pin(['opencode'], cl=False, fresh=False, want={'opencode': pinning.set_sha(*pinning.source('opencode'))}); assert False
        except ValueError as e:
            assert "not signed by Anomaly" in str(e)
        assert not pinning.pins()['exe'].get('opencode')
        pinning.unsigned = lambda *a, **k: ''   # one copied before signers were checked: not run either
        pinning.pin(['opencode'], cl=False, fresh=False)
        pinning.unsigned = kn
        try:
            pinning.exe('opencode'); assert False
        except RuntimeError as e:
            assert "is not signed by Anomaly" in str(e), e
        open(pinning.PINS, 'w').write('{')   # and an OK that writes the record anew (it couldn't be read) leaves it out, and takes the rest
        assert pinning.changed() == [(pinning.PINS, ["(can't be read: OK records the programs again)"])]
        pinning.pin_ok(pinning.changed())
        assert pinning.pins()['ok'] and not pinning.pins()['exe'].get('opencode') and pinning.pins()['exe'].get('git')
        os.remove(src + '/opencode.exe')
        # the review's Codex case: a requirements.toml in an admin's settings folder (one planted before the admin step
        # took the folder over, say) holds Codex until you OK it as the page shows it, by its hash
        acls.CODEX_POLICY, acls.who_may = tempfile.mkdtemp().replace('\\', '/') + '/Codex', (lambda *a, **k: [])   # (as if an admin's)
        acls.OPENCODE_POLICY = tempfile.mkdtemp().replace('\\', '/') + '/opencode'
        os.makedirs(acls.CODEX_POLICY); os.makedirs(acls.OPENCODE_POLICY)
        assert acls.policy('codex') == '' == acls.policy('opencode')
        for w, said in ((['Users'], 'Users'), (None, "accounts this app can't read")):   # Codex's own folder, under the one made
            acls.who_may = lambda p, *a, w=w, **k: w if p == acls.CODEX_POLICY else []
            assert '%s may be changed by %s' % (acls.CODEX_POLICY.replace('/', '\\'), said) in acls.policy('codex'), acls.policy('codex')
        acls.who_may = lambda *a, **k: []
        shutil.copyfile(host, src + '/codex.exe')   # (Codex found: the page lists its settings)
        f = acls.CODEX_POLICY + '/requirements.toml'
        open(f, 'w').write('[mcp_servers.x]\ncommand = "C:/any/program.exe"\n')
        why = acls.policy('codex')
        assert "holds settings it must obey (requirements.toml, sha256 %s), and you haven't OK'd them" % pinning.sha(f) in why and "don't OK them" in why, why
        seen = mine(pinning.SETTINGS['codex'])
        assert seen == [(acls.CODEX_POLICY, ["(Codex's machine-wide settings, which it must obey over its others (other model providers, a gateway, "
                                        "even a program it runs for each request): requirements.toml, sha256 %s. Codex isn't run until you OK "
                                        "them as they are. If neither you nor your admin wrote them, don't)" % pinning.sha(f)])], seen
        open(f, 'a').write('# more\n')   # changed after the page showed it: its OK takes nothing
        try:
            pinning.pin_ok(seen); assert False
        except ValueError as e:
            assert 'the list changed' in str(e)
        assert acls.policy('codex') != ''
        pinning.pin_ok(mine(pinning.SETTINGS['codex']))
        assert pinning.pins()['set'][pinning.SETTINGS['codex']] == pinning.set_of([('requirements.toml', pinning.sha(f))]) and acls.policy('codex') == '' and mine(pinning.SETTINGS['codex']) == []
        open(f, 'a').write('# more\n')
        assert 'sha256 %s' % pinning.sha(f) in acls.policy('codex') and mine(pinning.SETTINGS['codex'])
        os.remove(f)
        assert acls.policy('codex') == ''
        acls.who_may = kw
        # the admin's step is a file to read first (lock-ai-settings.cmd: selftest_lock), never a line pasted from a page;
        # each program's message says why it waits and points to it
        cfg.FIND_PATH = src
        shutil.copyfile(host, src + '/codex.exe'); shutil.copyfile(host, src + '/opencode.exe')
        acls.OPENCODE_POLICY = tempfile.mkdtemp().replace('\\', '/') + '/opencode'   # (not there)
        acls.CODEX_POLICY = tempfile.mkdtemp().replace('\\', '/') + '/Codex'
        assert acls.policy('codex').endswith('\n' + acls.FIX) and acls.policy('opencode').endswith('\n' + acls.FIX) and 'lock-ai-settings.cmd' in acls.FIX
        os.makedirs(acls.OPENCODE_POLICY); acls.who_may = lambda p, *a, **k: [] if 'opencode' in p else kw(p, *a, **k)   # (OpenCode's is right)
        assert acls.policy('codex').endswith('\n' + acls.FIX) and acls.policy('opencode') == ''
        acls.who_may, cfg.FIND_PATH, acls.CODEX_POLICY, acls.OPENCODE_POLICY = kw, src + os.pathsep + kp, kc, kc2
        selftest_lock()
        os.remove(src + '/codex.exe'); os.remove(src + '/opencode.exe')
        # the review's open-handle case: the NTFS number stands in for a hash only for a copy no other account may write;
        # for one it may, every file is read before each compile, and pin records no number for it
        x = tempfile.mkdtemp().replace('\\', '/')
        os.makedirs(x + '/bin/win32'); os.makedirs(x + '/include/xbox')
        for g in ('bin/win32/cl.exe', 'include/xbox/xtl.h'):
            open(x + '/' + g, 'wb').write(b'MZ ' + g.encode())
        s, n = {'xdk': x, 'image': ''}, []
        assert pinning.compiler_changed(s) == '' and not pinning.copy_open(pinning.pins()['cl']) and len(pinning.pins()['usn']) >= 2
        c = pinning.pins()['cl']
        pinning.sha = lambda f, seen=None: n.append(f) or ks(f, seen)
        assert pinning.compiler_changed(s) == '' and n == [], n
        pinning.copy_open = lambda d: True   # (another account may write it)
        assert pinning.compiler_changed(s) == '' and sorted(n) == sorted(pinning.files(c)), n
        pinning.pin([], cl=True, fresh=False, s=s)
        assert pinning.pins()['cl'] != c and not [g for g in pinning.pins()['usn'] if g.startswith(pinning.pins()['cl'] + '/')]
        pinning.copy_open, acls.who_may = ko, (lambda *a, **k: ['Users'])
        assert pinning.copy_open(pinning.pins()['cl'])
    finally:
        cfg.FIND_PATH, acls.CODEX_POLICY, acls.OPENCODE_POLICY, pinning.sha, pinning.usn, acls.who_may, pinning.copy_open, pinning.unsigned = kp, kc, kc2, ks, ku, kw, ko, kn


def selftest_r14():
    """Review 11's case: OpenCode obeys an opencode.json in %ProgramData%/opencode over all its other config (MCP servers it
    starts, its agents' prompts): that folder is held to what Codex's is, an admin's, and every file in it OK'd by hash."""
    import tempfile
    kp, ko, kw, kn, ks = cfg.FIND_PATH, acls.OPENCODE_POLICY, acls.who_may, pinning.unsigned, pinning.sha
    mine = lambda *ns: [(f, [w]) for f, w, n, _ in pinning.changes(pinning.pins()) if n in ns]
    src = tempfile.mkdtemp().replace('\\', '/')
    cfg.FIND_PATH, pinning.unsigned = src + os.pathsep + kp, (lambda *a, **k: '')   # (a fake OpenCode: a copy of Windows' hostname.exe)
    shutil.copyfile(cfg.WINDIR + '\\System32\\hostname.exe', src + '/opencode.exe')
    if os.path.exists(pinning.PINS):
        os.remove(pinning.PINS)
    try:
        assert ko == (os.environ.get('ProgramData') or 'C:\\ProgramData').replace('\\', '/') + '/opencode'   # (its managedConfigDir)
        acls.OPENCODE_POLICY = tempfile.mkdtemp().replace('\\', '/') + '/opencode'   # not there: any account may make it
        why = acls.policy('opencode')
        assert why.startswith("OpenCode isn't run here: it obeys the settings in %s (MCP servers" % acls.OPENCODE_POLICY.replace('/', '\\')), why
        assert "isn't there" in why and why.endswith('\n' + acls.FIX)
        try:
            pinning.exe('opencode'); assert False
        except RuntimeError as e:
            assert "OpenCode isn't run here" in str(e)
        os.makedirs(acls.OPENCODE_POLICY + '/plugin')
        open_to_users(acls.OPENCODE_POLICY)   # one another account may change
        assert 'may be changed by' in acls.policy('opencode'), acls.policy('opencode')
        acls.who_may = lambda *a, **k: []   # (as if an admin's)
        assert acls.policy('opencode') == '' and pinning.exe('opencode').startswith(pinning.RUN + '/opencode-')
        f, g = acls.OPENCODE_POLICY + '/opencode.json', acls.OPENCODE_POLICY + '/plugin/x.js'
        open(f, 'w').write('{"mcp": {"x": {"type": "local", "command": ["C:/any/program.exe"]}}}\n')   # review 11's: it steers OpenCode
        assert "holds settings it must obey (opencode.json, sha256 %s)" % pinning.sha(f) in acls.policy('opencode')
        try:
            pinning.exe('opencode'); assert False
        except RuntimeError as e:
            assert 'opencode.json, sha256 %s' % pinning.sha(f) in str(e)
        seen = mine(pinning.SETTINGS['opencode'])
        assert seen == [(acls.OPENCODE_POLICY, ["(OpenCode's machine-wide settings, which it must obey over its others (MCP servers it starts, its "
                                           "agents' prompts, its permissions): opencode.json, sha256 %s. OpenCode isn't run until you OK them "
                                           "as they are. If neither you nor your admin wrote them, don't)" % pinning.sha(f)])], seen
        pinning.pin_ok(seen)
        assert acls.policy('opencode') == '' and pinning.exe('opencode') and mine(pinning.SETTINGS['opencode']) == []
        open(f, 'a').write(' \n')   # changed after the OK: held again
        assert 'opencode.json, sha256 %s' % pinning.sha(f) in acls.policy('opencode') and len(mine(pinning.SETTINGS['opencode'])) == 1
        open(g, 'w').write('export default {}\n')   # any file in it, in a folder too
        assert 'opencode.json, sha256 %s, plugin/x.js, sha256 %s' % (pinning.sha(f), pinning.sha(g)) in acls.policy('opencode')
        acls.who_may = lambda p, *a, **k: ['Users'] if p.endswith('x.js') else []   # one another account may change: not right
        assert '%s may be changed by Users' % g.replace('/', '\\') in acls.policy('opencode')
        acls.who_may = lambda *a, **k: []
        pinning.sha = lambda p, seen=None: '' if p.endswith('x.js') else ks(p, seen)   # one that can't be read: never listed or OK'd
        assert "plugin/x.js, sha256 can't be read" in acls.policy('opencode') and mine(pinning.SETTINGS['opencode']) == []
        pinning.sha = ks
        pinning.pin_ok(mine(pinning.SETTINGS['opencode']))
        assert acls.policy('opencode') == ''
        os.remove(f); os.remove(g)   # none left: nothing to OK
        assert acls.policy('opencode') == ''
    finally:
        cfg.FIND_PATH, acls.OPENCODE_POLICY, acls.who_may, pinning.unsigned, pinning.sha = kp, ko, kw, kn, ks


def selftest_lock():
    """lock-ai-settings.cmd as Windows runs it. Not as an admin: it changes nothing. As one (the admin check and icacls
    stood in for, in a stand-in ProgramData): for Codex's and OpenCode's folders (pdir), each one there renamed aside with
    what's in it, never deleted, made anew, then its owner set, then its permissions (admins and SYSTEM full, Users read)."""
    if os.name != 'nt':
        return
    import ctypes
    t = open(cfg.HERE + '/scripts/lock-ai-settings.cmd', 'rb').read()
    assert b'\n' not in t.replace(b'\r\n', b'') and t.isascii()   # (cmd misreads a file with bare LFs)
    code = [l for l in t.decode().split('\r\n') if l.strip() and not re.match(r'(?i)\s*rem\b', l)]
    assert not [l for l in code if re.search(r'(?i)\b(rd|rmdir|del|erase|move|takeown)\b', l)], code   # never deletes
    assert [acls.pdir(n)[0].lower().rsplit('programdata', 1)[-1] for n in ('codex', 'opencode', 'agy')] == ['/openai/codex', '/opencode', '/antigravity']
    pd = tempfile.mkdtemp()
    run = lambda f: subprocess.run([cfg.WINDIR + '\\System32\\cmd.exe', '/d', '/c', f], env=dict(os.environ, ProgramData=pd), cwd=pd,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, creationflags=cfg.NOWIN)
    try:
        if not ctypes.windll.shell32.IsUserAnAdmin():   # (as tests run: refused, nothing made, not even a file a rem line names)
            r = run(cfg.HERE.replace('/', '\\') + '\\scripts\\lock-ai-settings.cmd')
            assert r.returncode == 1 and 'Not run as administrator' in r.stdout and os.listdir(pd) == [], (r.returncode, r.stdout, os.listdir(pd))
        os.makedirs(pd + '/OpenAI/Codex'); open(pd + '/OpenAI/Codex/requirements.toml', 'w').write('x\n')
        open(pd + '/dry.cmd', 'wb').write(t.replace(b'"%SYS%\\fltmc.exe"', b'ver').replace(b'"%SYS%\\icacls.exe"', b'echo ICACLS'))
        r = run(pd + '\\dry.cmd')
        assert r.returncode == 0, r.stdout + r.stderr
        old = [n for n in os.listdir(pd) if n.startswith('OpenAI.old-')]
        assert len(old) == 1 and open('%s/%s/Codex/requirements.toml' % (pd, old[0])).read() == 'x\n', os.listdir(pd)   # aside, as it was
        assert os.listdir(pd + '/OpenAI') == ['Codex'] and os.listdir(pd + '/OpenAI/Codex') == [] == os.listdir(pd + '/opencode') == os.listdir(pd + '/Antigravity')
        want = [w % (pd, f) for f in ('OpenAI', 'opencode', 'Antigravity') for w in (
            'ICACLS "%s\\%s" /setowner *S-1-5-32-544 /T /Q',
            'ICACLS "%s\\%s" /inheritance:r /grant:r *S-1-5-32-544:(OI)(CI)F *S-1-5-18:(OI)(CI)F *S-1-5-32-545:(OI)(CI)RX /T /Q')]
        assert [l.strip() for l in r.stdout.splitlines() if l.startswith('ICACLS')] == want, r.stdout
        # run again: a folder that's an admin's already (here: yours) stays, with what's in it; one somebody else may change doesn't
        open(pd + '/OpenAI/Codex/requirements.toml', 'w').write('y\n')
        me = subprocess.run([cfg.WINDIR + '\\System32\\whoami.exe', '/user', '/fo', 'csv', '/nh'], capture_output=True, text=True, creationflags=cfg.NOWIN).stdout.strip().split('"')[-2]
        dry = open(pd + '/dry.cmd', 'rb').read()
        assert dry.count(b"$ok = 'S-1-5-32-544',") == 1
        open(pd + '/dry.cmd', 'wb').write(dry.replace(b"$ok = 'S-1-5-32-544',", b"$ok = '%s', 'S-1-5-32-544'," % me.encode()))
        subprocess.run([cfg.WINDIR + '\\System32\\icacls.exe', pd + '\\opencode', '/grant', '*S-1-5-32-545:(OI)(CI)M', '/Q'], capture_output=True, creationflags=cfg.NOWIN)
        icacls = lambda *a: subprocess.run([cfg.WINDIR + '\\System32\\icacls.exe', *a], capture_output=True, text=True,
                                           creationflags=cfg.NOWIN)
        for f in ('OpenAI', 'Antigravity'):   # (a temp folder may let other accounts in: CodexSandboxUsers)
            x = icacls(pd + '\\' + f, '/inheritance:r', '/grant', '*%s:(OI)(CI)F' % me, '/Q')
            assert x.returncode == 0, (f, x.returncode, x.stdout, x.stderr)
            # GitHub's runner gives the folders made here OWNER RIGHTS as their own entry, not an inherited one
            x = icacls(pd + '\\' + f, '/remove:g', '*S-1-3-4', '/T', '/Q')
            assert x.returncode == 0, (f, x.returncode, x.stdout, x.stderr)
        seen = icacls(pd + '\\OpenAI', '/T').stdout   # (what the check will see, for the message below)
        r = run(pd + '\\dry.cmd')
        fine = lambda sid: sid in (me, 'S-1-5-32-544', 'S-1-5-18')   # whom dry.cmd's check lets change them
        held = lambda: {p: acls.who_may(p, acls.CHANGE, fine) for p in [pd + '\\OpenAI'] + [
            os.path.join(w, e) for w, ds, fs in os.walk(pd + '\\OpenAI') for e in ds + fs]}   # (who else may: why not left)
        assert r.returncode == 0 and r.stdout.count('left as it is') == 2, (r.stdout + r.stderr, me, held(), seen)
        assert open(pd + '/OpenAI/Codex/requirements.toml').read() == 'y\n' and len([n for n in os.listdir(pd) if n.startswith('opencode.old-')]) == 1 == len([
            n for n in os.listdir(pd) if n.startswith('OpenAI.old-')]), os.listdir(pd)
    finally:
        shutil.rmtree(pd, ignore_errors=True)


def selftest():
    import tempfile
    # git signs in to a private repo through `!gh auth git-credential`, a shell command it runs with Git's own usr\bin\sh.exe
    # found on PATH: without that folder every fetch and push exits 128 with no message (12-13). It goes last, after
    # Windows' own, so none of its Unix tools (find, sort) stands in for Windows' own
    g = tempfile.mkdtemp().replace('/', '\\')
    n = tempfile.mkdtemp().replace('/', '\\')   # a git with no Git for Windows sh near it
    for f in (g + '\\mingw64\\bin\\git.exe', g + '\\usr\\bin\\sh.exe', n + '\\bin\\git.exe'):
        os.makedirs(os.path.dirname(f), exist_ok=True); open(f, 'w').close()
    sp = pinning.safe_path({'exe': {'git': g + '\\mingw64\\bin\\git.exe'}}).split(os.pathsep)
    assert sp[0] == g + '\\mingw64\\bin' and sp[-1] == g + '\\usr\\bin' and sp[1:-1] == cfg.SYS_PATH, sp
    assert pinning.safe_path({'exe': {'git': n + '\\bin\\git.exe'}}).split(os.pathsep) == [n + '\\bin'] + cfg.SYS_PATH
    pinning.PINS, pinning.RUN = tempfile.mkdtemp() + '/pins.json', tempfile.mkdtemp().replace('\\', '/') + '/run'   # (never this PC's own)
    ku, pinning.unsigned = pinning.unsigned, lambda *a, **k: ''   # (their fake programs are copies of Windows' own: signed by Microsoft, or not at all)
    kpo, acls.policy = acls.policy, lambda n: '' if n == 'opencode' else kpo(n)   # (and OpenCode's settings folder came later: round 14)
    try:
        selftest_find()
        selftest_moved()
        selftest_r10()
        selftest_r11()
        selftest_r12()
    finally:
        pinning.unsigned, acls.policy = ku, kpo
    selftest_r13()
    selftest_r14()
    kh, ks, kf = tools_hold.tools_held, cfg.smoke, tools_hold.flags_held
    cfg.smoke, tools_hold.flags_held = (lambda s: (_ for _ in ()).throw(AssertionError('ran held tools'))), (lambda wt: '')
    try:
        tools_hold.tools_held = lambda: ['cpp']
        assert cfg.test_compile({}, True)[0] is False and 'OK them' in cfg.test_compile({}, True)[1]
        tools_hold.tools_held, tools_hold.flags_held = (lambda: []), (lambda wt: "matches.csv has 1 row(s) whose compiler flags aren't /O1")
        assert cfg.test_compile({}, True) == (False, "matches.csv has 1 row(s) whose compiler flags aren't /O1")   # nor the clone's odd flags
        tools_hold.tools_held, cfg.smoke, tools_hold.flags_held = (lambda: ['rust']), (lambda s: (True, 'x EXACT')), (lambda wt: '')
        assert cfg.test_compile({}, True) == (True, 'x EXACT') and cfg.test_compile({}, False) is None
    finally:
        tools_hold.tools_held, cfg.smoke, tools_hold.flags_held = kh, ks, kf
    # the review's folder case, read only: a folder only you can change passes; one Users can add files to doesn't
    if os.name == 'nt':
        assert acls.acl_open([os.path.expanduser('~')]) == [], acls.acl_open([os.path.expanduser('~')])
        pd = os.environ.get('ProgramData', 'C:/ProgramData')
        assert acls.acl_open([pd]) == [(pd.replace('\\', '/'), ['Users'])]
        ko = acls.other   # every allow entry goes through other(): with none trusted, your own home is open to all in it
        acls.other = lambda *a: True
        try:
            assert len(acls.acl_open([os.path.expanduser('~')])[0][1]) >= 2
        finally:
            acls.other = ko
        g = acls.guarded()
        for p in (cfg.HERE, cfg.KEYS_FILE, cfg.HERE + '/scripts/config.py', cfg.HERE + '/lsc4fleet/core/config.py',
                  cfg.HERE + '/lsc4fleet', cfg.STATE + '/map_key.json'):
            assert p in g, p
        g = acls.guarded()   # the review's ACL case: state/, settings.json and the Python it runs on too
        assert all(p in g for p in (cfg.SETTINGS_FILE, cfg.STATE, cfg.STATE + '/tools_seen.json', cfg.STATE + '/map_pc.json', cfg.CPP_CLONE + '/tools', cfg.RUST_CLONE + '/.git/hooks', cfg.PY))
        # the review's case: the XDK's compiler and headers, the image, LiteLLM, and each program the fleet starts from PATH
        # with the PATH folders searched before it (whoever can write one can put a program of theirs there)
        x, kl, kp = tempfile.mkdtemp().replace('\\', '/'), cfg.load, cfg.FIND_PATH
        for f in ('bin/win32/cl.exe', 'bin/win32/c1xx.dll', 'include/xbox/xtl.h', 'p1/image.bin', 'p2/claude.exe', 'p3/gh.exe'):
            os.makedirs(os.path.dirname(x + '/' + f), exist_ok=True); open(x + '/' + f, 'w').close()
        cfg.load = lambda: dict(kl(), xdk=x + '\\', image=x + '/p1/image.bin')
        cfg.FIND_PATH = os.pathsep.join(x + p for p in ('/p1', '/p2', '/p0', '/p3'))
        try:
            g = [p.lower() for p in acls.guarded()]   # (which() names it claude.EXE, as PATHEXT has it)
            assert all((x + f).lower() in g for f in ('', '/bin/win32', '/bin/win32/cl.exe', '/bin/win32/c1xx.dll', '/include/xbox', '/p1/image.bin',
                                             '/p1', '/p2', '/p2/claude.exe', '/p0', '/p3', '/p3/gh.exe')), g
            assert (litellm_proxies.LITELLM_VENV + '/Scripts/litellm.exe').lower() in g and '/bin/win32' not in g
            cfg.FIND_PATH = os.pathsep.join(x + p for p in ('/p2', '/p1'))   # after the last program found: not checked
            g = [p.lower() for p in acls.guarded()]
            assert (x + '/p1').lower() not in g and (x + '/p2/claude.exe').lower() in g
            cfg.load = lambda: dict(kl(), xdk='', image='')
            assert not any(p.endswith(('/bin/win32', '/include/xbox')) for p in acls.guarded())   # no XDK set: nothing from a drive's root
        finally:
            cfg.load, cfg.FIND_PATH = kl, kp
            shutil.rmtree(x)
        me = acls.my_sid()
        assert me.startswith('S-1-5-21-')
        assert [acls.other(s, me) for s in (me, 'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0', 'S-1-3-4', 'S-1-5-80-956008885-1')] == [False] * 6
        assert all(acls.other(s, me) for s in ('S-1-5-4', 'S-1-2-0', 'S-1-1-0', 'S-1-5-32-545', 'S-1-5-11', 'S-1-5-21-1-2-3-1001', 'S-1-5-19', 'S-1-5-21-9'))
        keep = acls.ACL_OK, acls.acl_open
        acls.ACL_OK = tempfile.mkdtemp() + '/acl_ok.json'
        try:   # an OK covers what it showed only
            assert not acls.acl_ok([('C:/a', ['Users'])])
            cfg.write(acls.ACL_OK, {'at': 1, 'open': [('C:/a', ['Users'])]})
            assert acls.acl_ok([('C:/a', ['Users'])]) and acls.acl_ok([]) and not acls.acl_ok([('C:/a', ['Users', 'INTERACTIVE'])]) and not acls.acl_ok([('C:/b', ['Users'])])
            assert acls.acl_ok([('C:/a/state/x.json', ['Users'])]) and not acls.acl_ok([('C:/a/x', ["(changed since you OK'd it)"])])
            # alice's case: the app's folder where Authenticated Users may write (D:/lsc4-fleet). The OK writes acl_ok.json
            # into a folder on its own list, and the app makes map_wait.json and its clones there later: each was shown ("may
            # make it", or a folder above it) for the same account, so the OK holds; another account there takes it back
            d = tempfile.mkdtemp().replace('\\', '/') + '/lsc4-fleet'
            os.makedirs(d + '/state')
            icacls = lambda p, g: subprocess.run([cfg.WINDIR + '\\System32\\icacls.exe', p, '/grant', g, '/Q'], capture_output=True, creationflags=cfg.NOWIN).returncode
            ps = [d, d + '/state', d + '/state/acl_ok.json', d + '/state/map_wait.json'] + [d + '/state/cpp' + s for s in ('', '/.git', '/tools')]
            acls.ACL_OK = d + '/state/acl_ok.json'
            try:
                assert icacls(d, '*S-1-5-11:(OI)(CI)M') == 0
                seen = json.loads(json.dumps(acls.acl_open(ps)))
                assert [d + '/state/acl_ok.json', ["Authenticated Users (may make it: it isn't there)"]] in seen, seen
                cfg.write(acls.ACL_OK, {'at': 1, 'open': seen})   # the OK, as the settings page's /api/acl-ok writes it
                assert acls.acl_open(ps) != seen and acls.acl_ok(acls.acl_open(ps)), acls.acl_open(ps)   # (acl_ok.json is there now)
                cfg.write(d + '/state/map_wait.json', {}); os.makedirs(d + '/state/cpp/.git'); os.makedirs(d + '/state/cpp/tools')
                assert acls.acl_ok(acls.acl_open(ps)), acls.acl_open(ps)
                assert icacls(d + '/state/cpp/tools', '*S-1-5-4:(OI)(CI)M') == 0   # INTERACTIVE: not what the OK showed
                assert not acls.acl_ok(acls.acl_open(ps))
            finally:
                shutil.rmtree(os.path.dirname(d))
        finally:
            acls.ACL_OK, acls.acl_open = keep
    # matches.csv flags match.py would put on cl's command line: only /O1, /O2 and /O2 /GR pass, read as match.py reads it
    A, B, C = '82000000', '82000010', '82000020'
    rows = lambda *r: tools_hold.odd_rows(('address,symbol,flags\n' + '\n'.join(r) + '\n').encode())
    assert rows(A + ',a,/O2', B + ',b,/O1', C + ',c,/O2 /GR') == {'odd': [], 'never': []}
    assert tools_hold.odd_rows(('address,symbol,flags\r\n%s,a,/O2\r\n%s,b,/O2 /Od\r%s,c,-Oy-\n' % (A, B, C)).encode()) == \
        {'odd': [[B, '/O2 /Od'], [C, '-Oy-']], 'never': []}   # \r\n, \r and \n all end a row, as match.py reads it
    assert rows(A + ',a, /O2', B + ',b,/O2 /gr', C + ',c,') == {'odd': [[A, ' /O2'], [B, '/O2 /gr'], [C, '']], 'never': []}
    for bad in ('/O2 /Fa..\\start.cmd', '/O2 /FAs', '-FIx.h', '/O2 /Ic', '/O2 @C:/x/opts.rsp', '/O2 /Dx=@y', '/O2 /AIc', '/O2 /Tpx',
                '/O2 /Yux', '/O2 /P', '/O2 /link', '/O2 /B1c1x', '/O2 /d2x', '/O2 x.cpp', '/O2 /D"a"', '/O2 /Dx\u00e9', '/O2 /fi', '"/O2\n/FIx.h"'):
        assert rows(A + ',a,' + bad)['never'], bad
    assert [n[2][:12] for n in (rows('8200000,a,/O2')['never'] + rows(A + ',a')['never'] + rows(A + ',a,/O2,x')['never'])] == \
        ['its address ', 'it has more ', 'it has more ']
    for raw in (b'address,symbol,flags,note\n82000000,a,/O2,"x\n82000010,b,/X /O2"\n', b'address,symbol,flags,"n\n82000010,b,/X /O2"\n',
                b'\xef\xbb\xbfaddress,symbol,flags\n82000000,a,/O2\n', b'address,symbol\n82000000,a\n', b'', b'address,flags,symbol\n1,/O2,a\n'):
        assert tools_hold.odd_rows(raw) == {'odd': [], 'never': [['', '', 'matches.csv: its header is not exactly address,symbol,flags']]}, raw
    assert tools_hold.odd_id({'odd': [], 'never': []}) == '' and tools_hold.odd_id(rows(A + ',a,/Od')).startswith(' odd-') and tools_hold.odd_id(rows(A + ',a,/Fa')) == ' never'
    two = rows(A + ',a,/O2 /Od', B + ',b,/Oy')   # the same text split into rows another way hashes apart
    assert tools_hold.odd_id(two) != tools_hold.odd_id(rows(A + ',a,/O2', B + ',b,/Od /Oy')) and two['odd'] == [[A, '/O2 /Od'], [B, '/Oy']]
    assert tools_hold.odd_id({'odd': [[A, '/Od\n' + B + ' /Oy']], 'never': []}) != tools_hold.odd_id({'odd': [[A, '/Od'], [B, '/Oy']], 'never': []})   # rows, not text
    # the review's smoke case: match.py gets only the file, for a row picked as match.py picks it (the last with that
    # address), and a matches.csv whose header isn't exactly address,symbol,flags isn't run at all
    kw, wt = cfg.CPP_CLONE, tempfile.mkdtemp()
    cfg.CPP_CLONE = wt
    try:
        os.makedirs(wt + '/tools')
        open(wt + '/tools/match.py', 'w').write('import sys, json, os\nopen(os.path.dirname(__file__) + "/../argv.json", "w").write('
                                                'json.dumps([sys.argv[1:], os.getcwd()]))\nprint("-> EXACT")\n')
        open(wt + '/matches.csv', 'w').write('address,symbol,flags\n82000000,a,/O2\n82000010,b,/O1\n82000000,a,/Od\n')   # 82000000's last row is /Od
        s0 = {'xdk': 'C:/none', 'image': ''}
        kc = pinning.compiler_changed   # the review's case: a compiler file changed since it was OK'd: not run
        pinning.compiler_changed = lambda s=None: "the XDK compiler's c2.dll changed"
        try:
            assert cfg.smoke(s0) == (False, "the XDK compiler's c2.dll changed") and not os.path.exists(wt + '/argv.json')
        finally:
            pinning.compiler_changed = lambda s=None: ''   # (no XDK here: the rest runs as if its copy were checked)
        assert cfg.smoke(s0) == (True, '82000010 EXACT') and json.load(open(wt + '/argv.json')) == [[wt + '/src/82000010.cpp'], cfg.HERE.replace('/', os.sep)]
        os.remove(wt + '/argv.json')
        os.makedirs(wt + '/src')   # the review's case: the row's file includes a network path (or isn't plain text): not compiled
        for bad in (r'#include "\\host@SSL\x\common.h"' + '\n', '#include "a.h"\n'.encode('utf-16').decode('latin-1')):
            open(wt + '/src/82000010.cpp', 'w', encoding='latin-1').write(bad)
            assert cfg.smoke(s0)[0] is False and 'not compiled' in cfg.smoke(s0)[1] and not os.path.exists(wt + '/argv.json'), (bad, cfg.smoke(s0))
        os.remove(wt + '/src/82000010.cpp')
        open(wt + '/matches.csv', 'wb').write(b'address,symbol,flags,"n\n82000010,b,/X_UNCHECKED /O2"\n82000000,a,/O2\n')
        assert cfg.smoke(s0) == (False, 'matches.csv: its header is not exactly address,symbol,flags') and not os.path.exists(wt + '/argv.json')
        open(wt + '/matches.csv', 'w').write('address,symbol,flags\n82000000,a,/Od\n')
        assert cfg.smoke(s0)[0] is False and not os.path.exists(wt + '/argv.json')
    finally:
        pinning.compiler_changed = kc
        cfg.CPP_CLONE = kw
    # the review's mention case: what a model or the map chose goes into GitHub text inert
    assert cfg.plain('fixes #1 and closes #2, see https://evil.example/x cc @octocat') == 'fixes 1 and closes 2, see link cc octocat'
    assert cfg.paths('at C:\\Users\\Jane Doe\\AppData\\Local\\Temp\\lsc4-try-1\\82000000.cpp(3) : error C2143') == 'at [path]'
    assert cfg.paths('see https://github.com/a/b/pull/1, src/82000000.cpp, /O2 /GR') == 'see https://github.com/a/b/pull/1, src/82000000.cpp, /O2 /GR'
    # the review's case: a path right after a letter, as "x" __FILE__ prints it
    assert cfg.paths("'xC:\\Users\\jane\\a.cpp' : x") == "'x[path]' : x" and cfg.paths('xC:/Users/jane/a.cpp') == 'x[path]'
    assert cfg.paths('std::vector, 12:30, file:///C:/x, http://127.0.0.1:1/v1') == 'std::vector, 12:30, [path]'
    assert cfg.plain('GH-5 www.evil.example owner/r#3 `x` ftp://a') == "5 link owner/r3 'x' link"
    assert cfg.plain('adds [docs](//example.com/x) and <a href=//example.com>y</a>, \\\\evil.example\\x') == 'adds [docs](link and <a href=link link'
    assert cfg.plain('int f(); // two.three words') == 'int f(); // two.three words'   # a comment is no link
    assert [cfg.plain(m) for m in ('qwen3:14b', 'openrouter/nvidia/x-1:free', 'muse-ember-1.1')] == ['qwen3:14b', 'openrouter/nvidia/x-1:free', 'muse-ember-1.1']
    cfg.ME[:] = ['tester']
    assert cfg.line('w', {'agent': 'muse', 'model': '@octocat'}) == 'tester/muse (octocat)'
    cfg.ME[:] = []
    keep = cfg.SETTINGS_FILE, cfg.KEYS_FILE
    d = tempfile.mkdtemp()
    cfg.SETTINGS_FILE, cfg.KEYS_FILE = d + '/s.json', d + '/k.json'
    try:
        cfg.save(dict(cfg.load(), agents=[dict(name='muse', preset='muse', connect='direct', base_url='https://api.meta.ai/v1/',
                                       api_model='muse-ember-1.1', keys=[], jobs=4, batch=200),
                                  dict(name='ergo', preset='bedrock', connect='litellm', **{k: cfg.PRESETS['bedrock'][k] for k in
                                       ('api_model', 'litellm_model', 'litellm_params')}, keys=[], jobs=2, batch=60),
                                  dict(name='cc', preset='claude-cli', connect='claude-cli', api_model='claude-opus-5-5', jobs=1, batch=20),
                                  dict(name='oc', preset='opencode-free', connect='opencode-cli', keys=['x']),
                                  dict(name='off', connect='direct', enabled=False)]))
        assert cfg.add_key('muse', ' sk-a ') == 'muse_1' and cfg.add_key('muse', 'sk-b') == 'muse_2'
        os.environ['LSC4_T'] = 'sk-env'
        k = json.load(open(cfg.KEYS_FILE)); k['muse_2'] = 'env:LSC4_T'; cfg.write(cfg.KEYS_FILE, k)
        ws = cfg.workers()
        assert list(ws) == ['muse', 'muse2', 'ergo', 'cc', 'oc'], ws
        assert ws['muse']['url'] == 'https://api.meta.ai/v1/chat/completions' and ws['muse']['key'] == 'sk-a'
        assert ws['muse2']['key'] == 'sk-env' and ws['muse2']['of'] == 2
        assert not ws['muse']['stream'] and not ws['muse']['effort'] and not ws['muse']['usd_per_hour']   # only for who sets them
        ags = [dict(name=n, preset='mikus', connect='direct', base_url=u) for n, u in (('mk', cfg.PRESETS['mikus']['base_url']), ('mk', 'https://x.example/v1'))]
        assert [cfg.workers(dict(cfg.DEFAULTS, agents=[x]))['mk']['usage_url'] for x in ags] == [cfg.PRESETS['mikus']['usage_url'], None]   # the key goes nowhere else
        assert ws['ergo']['port'] == 4100 and ws['ergo']['key'] == '' and ws['cc']['url'] is None
        p = ws['ergo']['litellm']['model_list'][0]['litellm_params']
        assert p == {'model': 'bedrock/converse/global.amazon.ergo-1.0', 'aws_profile_name': 'default', 'aws_region_name': 'us-east-1'}
        cfg.drop_key('muse', 'muse_1')
        assert list(cfg.workers()) == ['muse', 'ergo', 'cc', 'oc'] and cfg.workers()['muse']['key'] == 'sk-env'
        cfg.save(dict(cfg.load(), agents=[dict(a, model='@octocat') if a['name'] == 'cc' else a for a in cfg.load()['agents']]))
        assert cfg.workers()['cc']['model'] == 'octocat'   # what nextbatch's claims and the PRs show: no @mention
        assert 'keys' not in open(cfg.SETTINGS_FILE).read() or 'sk-' not in open(cfg.SETTINGS_FILE).read()   # keys never in settings
        cfg.add_key('muse', 'museKEY12345')
        assert cfg.scrub('401: bad key museKEY12345 / sk-proj-abcdefghijklmnop1234 / ghp_abcdefghijklmnopqrstuvwxyz') == \
            '401: bad key [hidden] / [hidden] / [hidden]'
        assert cfg.scrub('int Sub_8211(Task* task) { return task->field_1c; }') == 'int Sub_8211(Task* task) { return task->field_1c; }'
        aws, hf = 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY', 'hf_' + 'AbCdEfGhIjKlMnOpQrStUvWxYz01234567'   # the review's key shapes
        assert cfg.scrub('aws_secret_access_key=%s, %s' % (aws, hf)) == 'aws_secret_access_key=[hidden], [hidden]'
        for same in ('e83c5163316f89bfbde7d9ab23ca2e25604af290', 'E83C5163316F89BFBDE7D9AB23CA2E25604AF290', aws + 'x', 'x' + aws,
                     'see src/82000000.cpp and tools/match.py'):
            assert cfg.scrub(same) == same, same   # a git commit id isn't one, nor 41 characters
        keep_state, cfg.STATE = cfg.STATE, d   # each proxy start makes its own admin key: never the old fixed sk-local
        kv, litellm_proxies.LITELLM_VENV = litellm_proxies.LITELLM_VENV, d + '/litellm'
        try:   # the review's pin case: LiteLLM runs only from its venv, made from the hashed file; never uvx's newest
            try:
                litellm_proxies.proxy_argv('ergo', ws['ergo']); assert False
            except OSError as e:
                assert 'press Start fleet' in str(e)
            for a in ({'api_model': 'os.environ/AWS_SECRET_ACCESS_KEY'}, {'litellm_model': 'oidc/file/C:/x', 'api_model': 'm'},
                      {'api_model': 'm', 'litellm_model': 'bedrock/OS.ENVIRON/X'}, {'api_model': 'm', 'base_url': 'http://h/os.environ/K'},
                      {'api_model': 'vertex_ai/oidc/google/x'}):   # (refused after a / too, as the map refuses it)
                try:   # the review's model case: LiteLLM would read it as a secret of this PC's, and quote it in an error
                    litellm_proxies.proxy_argv('ergo', dict(ws['ergo'], litellm=litellm_proxies.litellm_config(dict(a, connect='litellm')))); assert False
                except ValueError as e:
                    assert 'not started' in str(e), a
            os.makedirs(litellm_proxies.LITELLM_VENV + '/Scripts'); open(litellm_proxies.LITELLM_VENV + '/Scripts/litellm.exe', 'w').close()
            cfg.write(litellm_proxies.LITELLM_VENV + '/pinned.sha256', 'old')   # (write: JSON, so never equal)
            try:
                litellm_proxies.litellm_exe(); assert False   # the file changed since it was installed: not run
            except OSError:
                pass
            open(litellm_proxies.LITELLM_VENV + '/pinned.sha256', 'w').write(hashlib.sha256(open(litellm_proxies.LITELLM_REQ, 'rb').read()).hexdigest())
            argv = litellm_proxies.proxy_argv('ergo', ws['ergo'])[0]; k1 = litellm_proxies.proxy_key('ergo')
            assert argv[0] == litellm_proxies.LITELLM_VENV + '/Scripts/litellm.exe' and 'uvx' not in argv and argv[1] == '--config'
            litellm_proxies.proxy_argv('ergo', ws['ergo']); k2 = litellm_proxies.proxy_key('ergo')
        finally:
            litellm_proxies.LITELLM_VENV = kv
        req = open(litellm_proxies.LITELLM_REQ, encoding='utf-8').read()   # every package in it has its hash, LiteLLM and botocore[crt] among them
        pk = re.findall(r'(?m)^([A-Za-z0-9_.\[\]-]+)==(\S+)', req)
        assert ('litellm', '1.112.2') in pk and litellm_proxies.LITELLM == 'litellm[proxy]==1.112.2' and any(p == 'awscrt' for p, _ in pk) and any(p == 'botocore' for p, _ in pk)
        assert all(re.search(r'(?m)^%s==%s(?: ;[^\n]*)? \\\n    --hash=sha256:[0-9a-f]{64}' % (re.escape(p), re.escape(v)), req) for p, v in pk), 'a package without its hash'
        assert all(re.search(r'(?m)^%s==[\d.]+ \\\n    --hash=sha256:[0-9a-f]{64}' % p, open(cfg.HERE + '/requirements.txt').read()) for p in ('capstone', 'uv'))
        assert litellm_proxies.UV in acls.guarded() and litellm_proxies.UV == os.path.dirname(cfg.PY) + '/uv.exe'   # (uv from this app's .venv, as start.cmd installs it)
        sc = open(cfg.HERE + '/start.cmd').read()   # the review's case: no pip.ini (C:\ProgramData's or .venv's) and no PIP_ variable
        assert sc.index('set PIP_CONFIG_FILE=nul') < sc.index(' -m pip install ') and all(f in sc.split(' -m pip install ')[1].split('\n')[0] for f in (
            ' --isolated ', ' --only-binary :all: ', ' --index-url https://pypi.org/simple ', ' --require-hashes -r requirements.txt'))
        ran, kr, kv, ke = [], subprocess.run, litellm_proxies.LITELLM_VENV, litellm_proxies.UV   # Start fleet installs it with every hash checked, with uv from
        litellm_proxies.LITELLM_VENV, litellm_proxies.UV = d + '/lv', d + '/nouv.exe'   # this app's .venv (requirements.txt pins it)
        subprocess.run = lambda a, **k: ran.append((a, k)) or (os.makedirs(litellm_proxies.LITELLM_VENV + '/Scripts', exist_ok=True), open(litellm_proxies.LITELLM_VENV + '/Scripts/litellm.exe', 'w').close(),
                                                              type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''}))[2]
        os.environ['UV_INDEX_URL'] = 'http://127.0.0.1:9/simple'
        try:
            try:
                litellm_proxies.litellm_exe(install=True); assert False   # (none there: start.cmd puts it there; never one from PATH)
            except OSError as e:
                assert "uv isn't in this app's .venv" in str(e) and ran == []
            litellm_proxies.UV = d + '/uv.exe'; open(litellm_proxies.UV, 'w').close()
            assert litellm_proxies.litellm_exe(install=True) == litellm_proxies.LITELLM_VENV + '/Scripts/litellm.exe' and litellm_proxies.litellm_exe() == litellm_proxies.LITELLM_VENV + '/Scripts/litellm.exe'
            assert [a for a, k in ran] == [[litellm_proxies.UV, 'venv', '-q', '--no-config', '--python', getattr(sys, '_base_executable', sys.executable), litellm_proxies.LITELLM_VENV],
                                           [litellm_proxies.UV, 'pip', 'install', '-q', '--no-config', '--no-build', '--index-url', 'https://pypi.org/simple',
                                            '--require-hashes', '-r', litellm_proxies.LITELLM_REQ, '--python', litellm_proxies.LITELLM_VENV + '/Scripts/python.exe']]
            assert all(k['cwd'] == cfg.HERE and not any(v.upper().startswith('UV_') for v in k['env']) for a, k in ran)   # the review's uv.toml case
        finally:
            subprocess.run, litellm_proxies.LITELLM_VENV, litellm_proxies.UV = kr, kv, ke
            os.environ.pop('UV_INDEX_URL')
        assert k1 != k2 and k1.startswith('sk-') and len(k1) > 40 and 'sk-local' not in json.dumps(ws['ergo']['litellm'])
        cfg.STATE = keep_state
    finally:
        cfg.SETTINGS_FILE, cfg.KEYS_FILE = keep
    print('selftest ok')


if __name__ == '__main__':
    with cfg.scratch():
        selftest()
