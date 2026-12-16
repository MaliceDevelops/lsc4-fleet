"""Folder permissions: who besides you may change what the fleet runs or keeps secret (guarded), and the
machine-wide settings folders of the Codex, OpenCode and Antigravity CLIs. An open folder waits for your OK."""
import json, os, re, subprocess, sys, time
from lsc4fleet.core import config, pinning
from lsc4fleet.matching import litellm_proxies


WIDE = {'S-1-1-0': 'Everyone', 'S-1-5-32-545': 'Users', 'S-1-5-11': 'Authenticated Users', 'S-1-5-4': 'INTERACTIVE',
        'S-1-2-0': 'LOCAL'}   # by SID: any language
TRUST = {'S-1-5-18', 'S-1-5-32-544', 'S-1-3-0', 'S-1-3-4'}   # SYSTEM, Administrators, CREATOR OWNER and OWNER RIGHTS (the
# owner, who is checked as such: acl_open)
CHANGE = 0x2 | 0x4 | 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000   # write, add, delete, ACL, owner, generic
# A folder above one of them: who can rename or delete it (or a folder in it), or change its permissions or owner, can put
# a folder of their own in its place, with their own copy of everything under it. (A drive's root can't be renamed.)
ABOVE = 0x40 | 0x10000 | 0x40000 | 0x80000 | 0x10000000
MAKE = 0x2 | 0x4 | 0x10000000 | 0x40000000   # in a folder: add a file or a folder (one that isn't there yet: acl_open)
ADMIN = {'S-1-5-18', 'S-1-5-32-544', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464', 'S-1-3-0', 'S-1-3-4'}
# SYSTEM, Administrators, TrustedInstaller (and CREATOR OWNER, OWNER RIGHTS: the owner, held to these too): policy
CODEX_POLICY = (os.environ.get('ProgramData') or 'C:\\ProgramData').replace('\\', '/') + '/OpenAI/Codex'   # Codex obeys
# requirements.toml here; the folder isn't there on most PCs, and ProgramData lets every account make one
OPENCODE_POLICY = (os.environ.get('ProgramData') or 'C:\\ProgramData').replace('\\', '/') + '/opencode'   # OpenCode's
# managedConfigDir: its opencode.json there goes over every other config of OpenCode's, and any account may make the folder
AGY_POLICY = (os.environ.get('ProgramData') or 'C:\\ProgramData').replace('\\', '/') + '/Antigravity'   # the Antigravity CLI's
# admin_settings.json: over the settings the fleet gives it (cli_agents.cli_cmd), and any account may make the folder
CLAUDE_POLICY = (os.environ.get('ProgramFiles') or 'C:\\Program Files').replace('\\', '/') + '/ClaudeCode/managed-settings.json'
ACL_OK = config.STATE + '/acl_ok.json'   # you OK'd running the fleet from a folder others can change (once)


def programs():
    """Each program the fleet starts by name (git, gh, claude, codex, opencode) where Windows finds it, with every PATH
    folder searched before it: whoever can write one of those can put a program of their own in its place."""
    dirs, out = [d for d in config.FIND_PATH.split(os.pathsep) if d], []   # (where your OK finds them: find)
    key = lambda p: os.path.normcase(os.path.abspath(p))
    for p in [pinning.find(n) for n in pinning.exes() + pinning.copies()]:
        if p and os.path.exists(p):
            k = next((i for i, d in enumerate(dirs) if key(d) == key(os.path.dirname(p))), 0)
            out += dirs[:k] + [os.path.dirname(p), p]
    return out


def guarded():
    """What the fleet runs, keeps secret or goes by here: the app's folder and code, keys.json, settings.json, state/ (the
    map's lock and sign-in, the OKs, the clones whose tools/ run here, each LiteLLM config and LiteLLM itself), the Python
    it runs on, the XDK's compiler and headers, the game image, and the programs it starts from PATH."""
    import glob, sysconfig
    py = [sys.prefix, sys.prefix + '/pyvenv.cfg', os.path.dirname(config.PY), config.PY, litellm_proxies.UV, sysconfig.get_paths()['purelib'], sys.base_prefix]
    s = config.load()
    x = (s.get('xdk') or '').replace('\\', '/').rstrip('/')
    py += [x + d for d in ('', '/bin', '/bin/win32', '/include', '/include/xbox')] + sorted(
        glob.glob(x + '/bin/win32/*.exe') + glob.glob(x + '/bin/win32/*.dll')) if x else []
    py += [s['image']] if s.get('image') else []
    py += [litellm_proxies.LITELLM_VENV + d for d in ('', '/Scripts', '/Scripts/litellm.exe', '/Scripts/python.exe', '/Lib/site-packages')] + programs()
    py += [CODEX_POLICY + '/requirements.toml'] * bool(pinning.find('codex')) + [CLAUDE_POLICY] * bool(pinning.find('claude'))   # (settings they
    # obey over their own: one that isn't there counts when other accounts may make it)
    return ([config.HERE, config.HERE + '/lsc4fleet', config.HERE + '/portal', config.KEYS_FILE, config.SETTINGS_FILE, config.STATE,
             pinning.RUN]
            + [config.STATE + '/' + f for f in ('map_key.json', 'map_pc.json', 'map_wait.json', 'tools_seen.json', 'acl_ok.json')]
            + [d + s for d in (config.CPP_CLONE, config.RUST_CLONE) for s in ('', '/.git', '/.git/hooks', '/.git/config', '/tools')]
            + sorted(p.replace('\\', '/') for g in ('*.py', 'lsc4fleet/*.py', 'lsc4fleet/*/*.py', '*.cmd', '*.sh',
                                                    'scripts/*', 'sandbox/*', 'requirements.txt', 'portal/*',
                                                    'portal/css/*', 'portal/logos/*', 'portal/js/*',
                                                    'portal/js/*/*.js', 'portal-src/*', 'portal-src/*/*.ts',
                                                    # (portal-src/* holds the npm files too: what builds the pages)
                                                    'state/*/litellm.yaml') for p in glob.glob(config.HERE + '/' + g))
            + [p.replace('\\', '/') for p in dict.fromkeys(py)])


def other(sid, me):
    """An account or group that isn't you, SYSTEM, Administrators or a Windows service (NT SERVICE\\..., TrustedInstaller
    too). A path's owner is no exception: an account that owns one may change it, so that's listed as well (acl_open)."""
    return sid not in TRUST and sid != me and not sid.startswith('S-1-5-80-')


def my_sid():
    """This user's SID (the token's TokenUser), as a string."""
    import ctypes
    from ctypes import wintypes as W
    adv, k32 = ctypes.WinDLL('advapi32'), ctypes.WinDLL('kernel32')
    k32.GetCurrentProcess.restype, h, n = W.HANDLE, W.HANDLE(), W.DWORD()
    adv.OpenProcessToken.argtypes = [W.HANDLE, W.DWORD, ctypes.POINTER(W.HANDLE)]
    adv.GetTokenInformation.argtypes = [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD, ctypes.POINTER(W.DWORD)]
    adv.ConvertSidToStringSidW.argtypes, k32.LocalFree.argtypes = [ctypes.c_void_p, ctypes.POINTER(W.LPWSTR)], [ctypes.c_void_p]
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x8, ctypes.byref(h)):   # TOKEN_QUERY
        return ''
    try:
        adv.GetTokenInformation(h, 1, None, 0, ctypes.byref(n))   # TokenUser: first ask how big
        buf = ctypes.create_string_buffer(n.value)
        s = W.LPWSTR()
        if (not adv.GetTokenInformation(h, 1, buf, n, ctypes.byref(n))
                or not adv.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(buf).value, ctypes.byref(s))):
            return ''
        out = s.value
        k32.LocalFree(s)
        return out
    finally:
        k32.CloseHandle(h)


def sid_name(adv, psid, sid):
    """DOMAIN\\name for a SID, else the SID."""
    import ctypes
    from ctypes import wintypes as W
    if sid in WIDE:
        return WIDE[sid]
    name, dom, nn, nd, use = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256), W.DWORD(256), W.DWORD(256), W.DWORD()
    adv.LookupAccountSidW.argtypes = [W.LPCWSTR, ctypes.c_void_p, W.LPWSTR, ctypes.POINTER(W.DWORD), W.LPWSTR, ctypes.POINTER(W.DWORD), ctypes.POINTER(W.DWORD)]
    if adv.LookupAccountSidW(None, psid, name, ctypes.byref(nn), dom, ctypes.byref(nd), ctypes.byref(use)):
        return '%s\\%s' % (dom.value, name.value) if dom.value else name.value
    return sid


def domain_joined():
    """Whether this PC is in a Windows domain (NetGetJoinInformation: NetSetupDomainName). Unknown counts as joined."""
    import ctypes
    from ctypes import wintypes as W
    if not hasattr(domain_joined, 'v'):
        net, name, kind = ctypes.WinDLL('netapi32'), W.LPWSTR(), ctypes.c_int()
        net.NetGetJoinInformation.argtypes = [W.LPCWSTR, ctypes.POINTER(W.LPWSTR), ctypes.POINTER(ctypes.c_int)]
        ok = net.NetGetJoinInformation(None, ctypes.byref(name), ctypes.byref(kind)) == 0
        if ok:
            net.NetApiBufferFree(name)
        domain_joined.v = not ok or kind.value == 3
    return domain_joined.v


def gone(psid, sid):
    """An account that no longer exists here, so nobody can sign in as it: a user SID (S-1-5-21-...) Windows can't
    map to any account (ERROR_NONE_MAPPED), on a PC in no domain. A drive moved from an old PC or an old Windows keeps
    those on its folders (shown as bare S-1-5-21-... numbers). On a domain PC an offline domain looks the same, so
    there it still counts."""
    import ctypes
    from ctypes import wintypes as W
    if not sid.startswith('S-1-5-21-') or domain_joined():
        return False
    adv = ctypes.WinDLL('advapi32', use_last_error=True)
    adv.LookupAccountSidW.argtypes = [W.LPCWSTR, ctypes.c_void_p, W.LPWSTR, ctypes.POINTER(W.DWORD), W.LPWSTR, ctypes.POINTER(W.DWORD), ctypes.POINTER(W.DWORD)]
    name, dom, nn, nd, use = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256), W.DWORD(256), W.DWORD(256), W.DWORD()
    return not adv.LookupAccountSidW(None, psid, name, ctypes.byref(nn), dom, ctypes.byref(nd), ctypes.byref(use)) \
        and ctypes.get_last_error() == 1332


def who_may(p, mask, fine):
    """[name] of each account that may do any of mask to p by its permissions (an allow that applies to p itself), or that
    owns it (an owner may always change those), and isn't fine(sid); ['Everyone'] for no permissions list at all; None when
    they can't be read."""
    import ctypes
    from ctypes import wintypes as W
    adv, k32 = ctypes.WinDLL('advapi32'), ctypes.WinDLL('kernel32')
    P = ctypes.POINTER(ctypes.c_void_p)
    adv.GetNamedSecurityInfoW.argtypes = [W.LPCWSTR, ctypes.c_int, W.DWORD, P, P, P, P, P]
    adv.GetAce.argtypes, adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, W.DWORD, P], [ctypes.c_void_p, ctypes.POINTER(W.LPWSTR)]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    dacl, sd, own, who, o = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_void_p(), [], W.LPWSTR()
    if adv.GetNamedSecurityInfoW(p, 1, 1 | 4, ctypes.byref(own), None, ctypes.byref(dacl), None, ctypes.byref(sd)):   # SE_FILE_OBJECT: owner, DACL
        return None
    owner = o.value if own.value and adv.ConvertSidToStringSidW(own.value, ctypes.byref(o)) else ''
    if owner:
        k32.LocalFree(o)
        if not fine(owner) and not gone(own.value, owner):
            who.append(sid_name(adv, own.value, owner) + ' (owner)')
    try:
        if not dacl.value:   # no list at all: anyone may do anything
            return ['Everyone']
        for i in range(ctypes.c_ushort.from_address(dacl.value + 4).value):   # the ACL's AceCount
            ace, s = ctypes.c_void_p(), W.LPWSTR()
            if not adv.GetAce(dacl, i, ctypes.byref(ace)):
                continue
            kind, flags = ctypes.c_ubyte.from_address(ace.value).value, ctypes.c_ubyte.from_address(ace.value + 1).value
            if kind not in (0, 9) or flags & 0x8 or not ctypes.c_uint32.from_address(ace.value + 4).value & mask:   # an allow that applies here
                continue
            if adv.ConvertSidToStringSidW(ace.value + 8, ctypes.byref(s)):
                sid = s.value; k32.LocalFree(s)
                if not fine(sid) and not gone(ace.value + 8, sid) and (n := sid_name(adv, ace.value + 8, sid)) not in who:
                    who.append(n)
        return who
    finally:
        k32.LocalFree(sd)


def acl_open(paths=None):
    """[(path, [who])]: those of guarded() that someone besides you may change (Everyone, Users, Authenticated Users,
    INTERACTIVE, LOCAL or any other account: other(), and an owner that's one of those), so they could change what the
    fleet runs, or read your keys; each folder above them that such an account may rename or delete (ABOVE); one that
    isn't there, where such an account may make it (MAKE: then it's theirs); and each program or compiler file whose hash
    changed since you OK'd it (changed()). It only reads the permissions: changing them is yours to do."""
    if os.name != 'nt':
        return []
    out, me, done = [], my_sid(), set()
    fine = lambda sid: not other(sid, me)
    todo = [(p, CHANGE) for p in (paths or guarded())]
    for p, _ in list(todo):   # then each folder above them, once
        while (up := os.path.dirname(p.rstrip('\\/'))) and up != p.rstrip('\\/'):
            todo.append((up, ABOVE if os.path.dirname(up.rstrip('\\/')) != up.rstrip('\\/') else ABOVE & ~0x10000))
            p = up
    for p, mask in todo:
        q, top = p, ''
        while not os.path.exists(q) and os.path.dirname(q) != q:   # not there: the highest folder of it that isn't
            top, q = q, os.path.dirname(q)
        if os.path.normcase(os.path.abspath(top or p)) in done:
            continue
        done.add(os.path.normcase(os.path.abspath(top or p)))
        who = [w + " (may make it: it isn't there)" for w in who_may(q, MAKE, fine) or []] if top else who_may(p, mask, fine) or []
        if who:
            out.append(((top or p).replace('\\', '/'), who))
    return out + (pinning.changed() if paths is None else [])



# Fix it for me (the settings page): each path's other accounts' rights taken away, inherited ones too (the path
# then keeps its own copy of the rest), and you made its owner where another account owns it. Windows PowerShell's
# own permission calls, not icacls: icacls can't name an account that's gone (an old PC's SID), and most of these
# are. Path and accounts come in the environment, never in the script's text.
FIX_PS = r"""$ErrorActionPreference = 'Stop'
$T = [Security.Principal.SecurityIdentifier]   # (PowerShell's names ignore case: not $SID beside $sid)
$sid = { param($x)
  if ($x -like 'S-1-*') { [Security.Principal.SecurityIdentifier]$x }
  else { ([Security.Principal.NTAccount]$x).Translate($T) } }
$i = Get-Item -LiteralPath $env:LSC4_PATH -Force
if ($env:LSC4_OWNER) {
  $a = $i.GetAccessControl('Owner'); $a.SetOwner([Security.Principal.SecurityIdentifier]$env:LSC4_OWNER)
  $i.SetAccessControl($a) }
if ($env:LSC4_WHO) {
  $a = $i.GetAccessControl('Access'); $a.SetAccessRuleProtection($true, $true); $i.SetAccessControl($a)
  $a = $i.GetAccessControl('Access')
  foreach ($w in $env:LSC4_WHO.Split('|')) { $s = & $sid $w
    foreach ($r in @($a.GetAccessRules($true, $false, $T))) {
      if ($r.IdentityReference -eq $s -and $r.AccessControlType -eq 'Allow') {
        [void]$a.RemoveAccessRuleSpecific($r) } } }
  $i.SetAccessControl($a) }"""


def acl_plan(seen):
    """[(path, owner SID or '', [accounts], what it does in words)] for Fix it for me: on each path the page showed
    (acl_open). Folders that aren't there and programs whose hash changed are left out: those want your OK, not a
    fix."""
    sid, out = {v: k for k, v in WIDE.items()}, []
    for p, who in seen:
        if any(w.startswith('(') or 'may make it' in w for w in who):
            continue
        own = [w[:-8] for w in who if w.endswith(' (owner)')]
        rest = [w for w in who if not w.endswith(' (owner)')]
        why = ((['make you the owner instead of %s' % own[0]] if own else [])
               + (['take write access away from %s' % ', '.join(rest)] if rest else []))
        out.append((p, my_sid() if own else '', [sid.get(w, w) for w in rest], ' and '.join(why)))
    return out


def acl_fix(seen, apply=False):
    """Fix it for me: the plan (acl_plan) for the list as the page showed it, in words; with apply, each path's
    permissions saved to state/acl-backup first (icacls <its folder> /restore <file> undoes it), then FIX_PS on it. One
    Windows refuses (an admin's folder) is said and skipped; the page's list then shows what's left."""
    if json.loads(json.dumps(acl_open())) != seen:
        raise ValueError('the list changed since this page showed it: look at it again')
    plan = acl_plan(seen)
    if not apply:
        return ['%s: %s' % (p.replace('/', '\\'), why) for p, _, _, why in plan]
    keep = config.STATE + '/acl-backup/%d' % time.time()
    os.makedirs(keep, exist_ok=True)
    done = []
    for i, (p, owner, who, why) in enumerate(plan):
        win = p.replace('/', '\\')
        subprocess.run([config.WINDIR + '\\System32\\icacls.exe', win, '/save', '%s/%d.txt' % (keep, i)],
                       capture_output=True, creationflags=config.NOWIN)
        r = subprocess.run([pinning.exe('powershell'), '-NoProfile', '-NonInteractive', '-Command', FIX_PS],
                           capture_output=True, text=True, errors='replace', creationflags=config.NOWIN,
                           env=dict(os.environ, LSC4_PATH=win, LSC4_OWNER=owner, LSC4_WHO='|'.join(who)))
        last = (r.stderr or r.stdout).strip().splitlines()[-1:] or ['?']
        done.append('done %s: %s' % (win, why) if not r.returncode else "couldn't %s (%s): %s" % (win, why, last[0]))
    done.append('%d of %d changed; the permissions as they were are saved in %s'
                % (sum(d.startswith('done') for d in done), len(done), keep.replace('/', '\\')))
    return done


NAMES = {'codex': 'Codex', 'opencode': 'OpenCode', 'agy': 'The Antigravity CLI'}
OBEYS = {'codex': 'other model providers, a gateway, even a program it runs for each request',
         'opencode': "MCP servers it starts, its agents' prompts, its permissions",
         'agy': 'MCP servers it starts, a gateway, its permissions'}
# The admin's step: a file in this app anyone can read first, never a line to paste from a page (the way scams go)
FIX = ("Only if you use Codex, OpenCode or the Antigravity CLI: an admin runs lock-ai-settings.cmd, in this app's "
       "scripts folder, once (right-click it > Run as administrator). It renames any old folder there aside, never "
       "deletes one, and makes each anew, admins only.")


def pdir(n):
    """(n's machine-wide settings folder, the folder an admin makes for it): Codex's in OpenAI's, the others' their own."""
    return {'codex': (CODEX_POLICY, os.path.dirname(CODEX_POLICY)), 'opencode': (OPENCODE_POLICY, OPENCODE_POLICY), 'agy': (AGY_POLICY, AGY_POLICY)}[n]


def settings_sha(n, seen=None):
    """([(name below n's settings folder, its sha256)] for every file in it, one sha256 for them all (set_of): '' when
    there's none, None when one can't be read)."""
    d = pdir(n)[0]
    fs = sorted((f[len(d) + 1:], pinning.sha(f, seen)) for f in pinning.files(d)) if os.path.isdir(d) else []
    return fs, (None if not all(h for _, h in fs) else pinning.set_of(fs) if fs else '')


def folder_why(n):
    """'' when n's settings folder, the folder an admin makes for it, and everything in it are there and owned by an
    admin account, and no other account may change them; else why not."""
    d, top = pdir(n)
    for x in dict.fromkeys([top, d, *(os.path.join(r, e).replace('\\', '/') for r, ds, fs in os.walk(d) for e in ds + fs)]):
        if not os.path.exists(x):
            return "%s isn't there" % x.replace('/', '\\')
        if (who := who_may(x, CHANGE, lambda sid: sid in ADMIN)) is None or who:
            return '%s may be changed by %s' % (x.replace('/', '\\'), ', '.join(who or ["accounts this app can't read"]))
    return ''


def policy(n):
    """'' when n (codex, opencode or agy) may run: its machine-wide settings folder is there, an admin's, and changeable by no
    other account (folder_why), and the files in it, if any, are as you OK'd them, by their hashes (settings_sha: the
    settings page lists them, changes); else why it isn't run, and what fixes it. Each obeys what's there over all its
    other settings (OBEYS: Codex's requirements.toml, OpenCode's opencode.json). The folder isn't there on most PCs and
    any account may make it; a file put there before an admin took it over, or by an admin, still needs your OK."""
    if os.name != 'nt':
        return ''
    d = pdir(n)[0].replace('/', '\\')
    if why := folder_why(n):
        return ("%s isn't run here: it obeys the settings in %s (%s), and %s, so another account on this PC could write them.\n%s"
                % (NAMES[n], d, OBEYS[n], why, FIX))
    fs, h = settings_sha(n)
    try:
        ok = pinning.pins()['set'].get(pinning.SETTINGS[n])
    except RuntimeError:
        ok = None
    if h != '' and h != ok:
        return ("%s isn't run here: %s holds settings it must obey (%s), and you haven't OK'd them as they are. If you or your "
                "admin wrote them, OK them at the top of this page. If not, someone else did, perhaps before the folder was an "
                "admin's: don't OK them.\n%s" % (NAMES[n], d, ', '.join('%s, sha256 %s' % (f, x or "can't be read") for f, x in fs), FIX))
    return ''


def acl_ok(cur=None):
    """You OK'd running with these open (cur, else acl_open()): an OK covers only what it showed, not what opens later. Each
    account on a path counts as shown when the OK showed it there or on a folder above it, owner or "may make it" alike:
    whoever may change, rename or make a folder can put their own files anywhere in it. So a file this app makes later in a
    folder the OK showed (acl_ok.json itself, map_wait.json, the clones) doesn't take the OK back; another account, or a
    path outside, does. A program or compiler file that changed counts only as the OK showed it."""
    try:
        was = json.load(open(ACL_OK, encoding='utf-8')).get('open') or []
    except (OSError, ValueError, AttributeError):
        return False
    key, who = lambda p: os.path.normcase(os.path.abspath(p)), lambda w: re.sub(r' \((owner|may make it: .*)\)$', '', w)
    ok = {(key(p), who(w)) for p, ws in was for w in ws}

    def shown(p, w):
        p, w = key(p), w if w.startswith('(') else who(w)
        while (p, w) not in ok:
            if w.startswith('(') or os.path.dirname(p) == p:
                return False
            p = os.path.dirname(p)
        return True
    return all(shown(p, w) for p, ws in json.loads(json.dumps(acl_open() if cur is None else cur)) for w in ws)
