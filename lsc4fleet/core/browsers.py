"""The browser start.cmd's window opens a page in when you press the page's number: the settings page's "Open pages in"
(settings.json "browser"), one of the popular browsers found on this PC, or '' for the system's default one. Ctrl+click
on a link in that window is the terminal's own: it always goes to the default browser."""
import os, shutil, subprocess, sys, webbrowser
from lsc4fleet.core import config

# what the setting may hold, in the list's order
NAMES = {'firefox': 'Firefox', 'chrome': 'Google Chrome', 'edge': 'Microsoft Edge', 'brave': 'Brave', 'opera': 'Opera',
         'vivaldi': 'Vivaldi', 'chromium': 'Chromium', 'safari': 'Safari'}
# Windows: each one's .exe below Program Files or, for an install just for you, AppData\Local. Only where its installer
# puts it, not your PATH: the link it gets carries the portal's pass
WINDOWS = {'firefox': [r'Mozilla Firefox\firefox.exe'], 'chrome': [r'Google\Chrome\Application\chrome.exe'],
           'edge': [r'Microsoft\Edge\Application\msedge.exe'],
           'brave': [r'BraveSoftware\Brave-Browser\Application\brave.exe'],
           'opera': [r'Programs\Opera\opera.exe', r'Opera\opera.exe'], 'vivaldi': [r'Vivaldi\Application\vivaldi.exe'],
           'chromium': [r'Chromium\Application\chrome.exe']}
WINDOWS_ROOTS = ('ProgramFiles', 'ProgramW6432', 'ProgramFiles(x86)', 'LOCALAPPDATA')   # Program Files (admins) first
MAC = {'firefox': 'Firefox', 'chrome': 'Google Chrome', 'edge': 'Microsoft Edge', 'brave': 'Brave Browser',
       'opera': 'Opera', 'vivaldi': 'Vivaldi', 'chromium': 'Chromium', 'safari': 'Safari'}   # the .app's name
LINUX = {'firefox': ['firefox'], 'chrome': ['google-chrome', 'google-chrome-stable'],
         'edge': ['microsoft-edge', 'microsoft-edge-stable'], 'brave': ['brave-browser', 'brave'], 'opera': ['opera'],
         'vivaldi': ['vivaldi', 'vivaldi-stable'], 'chromium': ['chromium', 'chromium-browser']}
LINUX_DIRS = ('/usr/bin', '/usr/local/bin', '/snap/bin')   # the system's own folders, not your PATH (as above)


def command(name, platform=sys.platform, env=None, isfile=os.path.isfile, isdir=os.path.isdir):
    """What opens a page in the browser `name` on this PC, the page's address to go after it; None when it isn't
    installed where its installer puts it (or name is '', the default browser)."""
    env = os.environ if env is None else env
    if platform == 'win32':
        roots = [r for r in dict.fromkeys(env.get(k, '') for k in WINDOWS_ROOTS) if r]   # each folder once, in order
        for root in roots:
            for rel in WINDOWS.get(name, ()):
                if isfile(os.path.join(root, rel)):
                    return [os.path.join(root, rel)]
    elif platform == 'darwin':
        for folder in ('/Applications', env.get('HOME', '/nonexistent') + '/Applications'):   # all of them, then yours
            if name in MAC and isdir('%s/%s.app' % (folder, MAC[name])):
                return ['/usr/bin/open', '-a', '%s/%s.app' % (folder, MAC[name])]
    else:
        for exe in LINUX.get(name, ()):
            if found := shutil.which(exe, path=os.pathsep.join(LINUX_DIRS)):
                return [found]
    return None


def found():
    """The browsers command finds on this PC, as the settings page lists them: [{'name', 'label'}]."""
    return [{'name': n, 'label': label} for n, label in NAMES.items() if command(n)]


def open_page(url, name=None):
    """Opens url in the browser the settings name (read now, so a change needs no restart), else in the default one:
    also when the one chosen isn't installed any more."""
    name = config.load().get('browser', '') if name is None else name
    cmd = command(name) if name in NAMES else None
    if not cmd:
        return webbrowser.open(url)
    # (its own session: Ctrl+C in a Mac or Linux terminal reaches the window's process group, never the browser)
    subprocess.Popen(cmd + [url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=os.name != 'nt')
    return True
