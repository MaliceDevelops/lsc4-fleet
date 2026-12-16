"""One downloads folder (the settings page's Find files): the XDK and image.bin found in it, or image.bin made from
the disc and the TU8 update found there, as the Rust repo's JOIN.md section 3 says (stfs.py, then cargo run ...
xeximage)."""
import os, struct, subprocess
from lsc4fleet.core import config, pinning
from lsc4fleet.batches import tools_hold

STFS = (b'LIVE', b'PIRS', b'CON ')   # an Xbox 360 package's first bytes, such as the TU8 title update's
SKIP = ('.git', '$RECYCLE.BIN', 'System Volume Information')


def scan_files(top, limit=200000):
    """{'xdk', 'image', 'xex', 'xexp', 'iso', 'tu': [packages]}: the first of each in top, six folders deep at most."""
    top, got, n = top.replace('\\', '/').rstrip('/'), {'tu': []}, 0
    for d, dirs, files in os.walk(top):
        d = d.replace('\\', '/')
        dirs[:] = [] if d[len(top):].count('/') >= 6 else sorted(x for x in dirs if x not in SKIP)
        if 'xdk' not in got and os.path.isfile(d + '/bin/win32/cl.exe') and os.path.isdir(d + '/include/xbox'):
            got['xdk'] = d
        for f in sorted(files):
            n += 1
            if n > limit:   # ponytail: a folder this big is the wrong one; say so if anyone hits it
                return got
            p, low, ext = d + '/' + f, f.lower(), os.path.splitext(f)[1][1:]
            if low.endswith('.bin') and config.is_image(p):
                got.setdefault('image', p)
            elif low in ('default.xex', 'default.xexp'):
                got.setdefault(low.split('.')[1], p)
            elif low.endswith('.iso'):
                got.setdefault('iso', p)
            elif not ext or ext.isdigit():   # a package's name, such as TU_1A581VI_000000K000000.0000000000205
                try:
                    with open(p, 'rb') as h:
                        if h.read(4) in STFS:
                            got['tu'].append(p)
                except OSError:
                    pass
    return got


def iso_file(iso, name, out):
    """One file from the top folder of an Xbox 360 disc image (.iso), written to out: its XDVDFS file system, found at
    the start of the game's partition."""
    with open(iso, 'rb') as f:
        for base in (0, 0x2080000, 0xFD90000, 0x18300000):   # an extracted XISO, XGD3, XGD2, XGD1
            f.seek(base + 0x10000)
            h = f.read(28)
            if h[:20] == b'MICROSOFT*XBOX*MEDIA':
                break
        else:
            raise ValueError('%s is not an Xbox 360 disc image' % iso)
        sector, size = struct.unpack('<II', h[20:28])
        f.seek(base + sector * 2048)
        d, todo, seen = f.read(size), [0], set()
        while todo:   # the folder is a binary tree: each entry gives its left and right neighbours' offsets in 4-byte units
            o = todo.pop()
            if o in seen or o + 14 > len(d) or d[o:o + 2] == b'\xff\xff':
                continue
            seen.add(o)
            left, right, at, n, _, ln = struct.unpack('<HHIIBB', d[o:o + 14])
            if d[o + 14:o + 14 + ln].decode('latin1').lower() == name:
                f.seek(base + at * 2048)
                with open(out, 'wb') as w:
                    w.write(f.read(n))
                return out
            todo += [x * 4 for x in (left, right) if x]
    raise ValueError('%s has no %s' % (iso, name))


def make_image(got, out, say=print):
    """image.bin from the disc (default.xex, or the .iso it's in) and the TU8 update (default.xexp, or its package),
    with the Rust repo's own tools, at the commit state/rust is on: its stfs.py, then its xex reader through cargo."""
    if 'rust' in tools_hold.tools_held():
        raise ValueError("the Rust repo's tools/ changed since you OK'd them: OK them at the top of this page, then "
                         'press Find files again')
    cargo = pinning.find('cargo')
    if not cargo:
        raise ValueError('making image.bin needs Rust once: install it from https://rustup.rs, then press Find files again')
    work, rust = config.STATE + '/image', config.RUST_CLONE
    os.makedirs(work + '/tu', exist_ok=True)
    xex, xexp = got.get('xex'), got.get('xexp')
    if not xex:
        say('taking default.xex out of %s' % got['iso'])
        xex = iso_file(got['iso'], 'default.xex', work + '/default.xex')
    for tu in [] if xexp else got['tu']:
        say('unpacking %s' % tu)
        subprocess.run([config.PY, '-I', rust + '/tools/xbox360-re/stfs.py', tu, work + '/tu'], capture_output=True,
                       timeout=600, creationflags=config.NOWIN)
        if os.path.isfile(work + '/tu/default.xexp'):
            xexp = work + '/tu/default.xexp'
            break
    if not xexp:
        raise ValueError('no TU8 update here: none of the packages holds default.xexp (the Rust repo README, '
                         '"Help out", step 2, links it)')
    build, sha = config.STATE + '/imagebuild', config.git('rev-parse', 'HEAD', cwd=rust).strip()
    if not os.path.exists(build + '/.git'):
        say("getting the Rust repo's xex reader (rust/crates and the few files its build reads, once)")
        config.git('clone', '-q', '--depth', '1', '--filter=blob:none', '--no-checkout',
                   'https://github.com/%s' % config.load()['rust_repo'], build)
    config.git('sparse-checkout', 'set', 'rust/crates', 'rust/vendor', 'rust/docs/function-index',
               'tools/xbox360-re/hwvectors', cwd=build)   # (the files its build reads with include_str!)
    config.git('fetch', '-q', '--depth', '1', 'origin', sha, cwd=build)
    config.git('checkout', '-q', '--detach', sha, cwd=build)
    say('building image.bin with cargo (the first build downloads its Rust parts: a few minutes)')
    r = subprocess.run([cargo, 'run', '-q', '--release', '-p', 'gta4-data', '--example', 'xeximage', '--',
                        xex, xexp, out], cwd=build + '/rust', capture_output=True, text=True, encoding='utf-8', errors='replace',
                       timeout=3600, creationflags=config.NOWIN)
    if not config.is_image(out):
        raise RuntimeError('cargo did not make image.bin: %s' % (r.stderr or r.stdout).strip()[-400:])
    return out


def find_files(say=print):
    """Settings' Find files: sets the XDK folder and the game image from the downloads folder (making image.bin there
    when it's missing), and sets up the repos when they aren't yet."""
    s = config.load()
    top = (s.get('files') or '').strip().strip('"').replace('\\', '/').rstrip('/')
    if not top or not os.path.isdir(top):
        raise ValueError('set Downloads folder first: the folder that holds your XDK, your GTA IV disc and the TU8 update')
    say('looking through %s' % top)
    got = scan_files(top)
    say(('XDK: %s' % got['xdk']) if 'xdk' in got
        else 'no XDK here: unzip your XDK into this folder (the folder with bin\\win32\\cl.exe in it)')
    if 'xdk' in got:
        s['xdk'] = got['xdk']
        config.save(s)
    if not all(os.path.exists(d + '/.git') for d in (config.CPP_CLONE, config.RUST_CLONE)):
        config.setup_repos(say)   # (it also readies the XDK's compiler once)
    img, disc = got.get('image'), got.get('xex') or got.get('iso')
    if not img and disc and (got.get('xexp') or got['tu']):
        out = top + '/image.bin'
        img = make_image(got, out if not os.path.exists(out) else top + '/image-tu8.bin', say)
    if img:
        s = config.load()
        s['image'] = img
        config.save(s)
    say(('game image: %s' % img) if img
        else 'no GTA IV disc here: put your disc image (.iso, or its default.xex) in this folder' if not disc
        else 'no TU8 update here: download it into this folder (the Rust repo README, "Help out", step 2)')
    return bool(got.get('xdk') and img)
