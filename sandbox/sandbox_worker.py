"""Runs inside a sandbox container that sandbox.py keeps open: one JSON compile job a line on stdin, one JSON answer a
line on stdout. The Wine prefix and every temporary file live in RAM; the repo, the XDK and the game image are
read-only. Never run on the PC itself."""
import json, os, pathlib, re, shutil, subprocess, sys, tempfile


def main():
    if not os.path.isfile('/work/stage1/XDK/bin/win32/cl.exe'):
        raise RuntimeError('XDK not extracted')
    mounts = {l.split()[1]: l.split()[2] for l in open('/proc/mounts')}
    if mounts.get('/tmp') != 'tmpfs' or mounts.get('/wine') != 'tmpfs':
        raise RuntimeError('RAM mount unavailable')
    os.chdir('/tmp')
    # the same compiler wrapper as sandbox.sh: the XDK's own headers only
    cl, n = re.subn(r'(?m)^export INCLUDE=.*$', lambda m: "export INCLUDE='Z:\\work\\stage1\\XDK\\include\\xbox'", open('/opt/xdk/xbox-cl').read())
    if n != 1:
        raise RuntimeError('unknown compiler wrapper')
    pathlib.Path('/wine/xbox-cl').write_text(cl)
    os.chmod('/wine/xbox-cl', 0o755)
    prefix = os.environ.get('WINEPREFIX') or os.path.expanduser('~/.wine')   # the image's own, made when it was built
    # match.py reads the whole game image on every compile: from the PC's mount that is ~20 MB through Docker's file
    # share each time, which a dozen open containers saturate; a copy in this container's RAM is read in a few ms
    shutil.copyfile('/game/image.bin', '/wine/image.bin')
    os.environ.update(HOME='/tmp', WINEPREFIX='/wine/prefix', TMPDIR='/tmp', PYTHONDONTWRITEBYTECODE='1',
                      XBOX_CL='/wine/xbox-cl', GTA4_IMAGE='/wine/image.bin')
    shutil.copytree(prefix, '/wine/prefix', symlinks=True)
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    subprocess.run(['wineserver', '-p'], timeout=15, **quiet)
    subprocess.run(['wineboot', '-i'], timeout=90, **quiet)
    print(json.dumps({'ready': 1}), flush=True)
    try:
        for line in sys.stdin.buffer:
            j = json.loads(line)
            if not re.fullmatch(r'[0-9A-F]{8}', j['addr']) or any(f not in ('/O1', '/O2', '/GR') for f in j['flags']) \
                    or not j['symbol'] or j['symbol'].startswith('-') or j['addr'] + '.cpp' not in j['files'] \
                    or any(not re.fullmatch(r'(?:[A-Za-z0-9_]+/)*[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?', n) for n in j['files']):
                raise ValueError('bad job')
            with tempfile.TemporaryDirectory(dir='/tmp') as d:   # each source gets its own folder
                src = '%s/%s.cpp' % (d, j['addr'])
                for n, text in j['files'].items():   # the source, and the repo files it includes in their folders
                    os.makedirs(os.path.dirname('%s/%s' % (d, n)), exist_ok=True)
                    with open('%s/%s' % (d, n), 'wb') as f:
                        f.write(text.encode('utf-8'))
                r = subprocess.run([sys.executable, '/repo/tools/match.py', src, j['symbol'], *j['flags']], cwd=d,
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
            print(json.dumps(dict(key=j['key'], rc=r.returncode, out=r.stdout.decode('utf-8', 'replace'),
                                  err=r.stderr.decode('utf-8', 'replace'))), flush=True)
    finally:
        subprocess.run(['wineserver', '-k'], timeout=10)


if __name__ == '__main__':
    main()
